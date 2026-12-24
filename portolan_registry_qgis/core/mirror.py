"""Find the COG or GeoParquet files of a collection from its stac-geoparquet mirror."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any
from urllib.parse import urljoin, urlsplit

from portolan_registry_qgis.core import parquet_query
from portolan_registry_qgis.core import scope as scopes
from portolan_registry_qgis.core.credits import terms_of
from portolan_registry_qgis.core.dates import DASH, from_epoch, years_label
from portolan_registry_qgis.core.geoparquet import (
    column_path,
    implicit_covering,
    parse_json,
    quote,
    shape,
)
from portolan_registry_qgis.core.hrefs import asset_href, glob_matches
from portolan_registry_qgis.core.i18n import _
from portolan_registry_qgis.core.provenance import source_files
from portolan_registry_qgis.core.stac import (
    MIRROR_ROLE,
    asset_format,
    assets_of,
    only_data,
    read_document,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping

    from portolan_registry_qgis.core.credits import Terms
    from portolan_registry_qgis.core.dates import DateRange
    from portolan_registry_qgis.core.geoparquet import Covering, ReadPlan
    from portolan_registry_qgis.core.provenance import SourceFile
    from portolan_registry_qgis.core.scope import Scope, Wanted
    from portolan_registry_qgis.core.stac import Asset, Bbox, Document

# A source that stacks one file per band joins the file URLs with a tab, in
# the order red, green, blue. A URL holds no tab.
BAND_SEPARATOR = "\t"
RGB = ("red", "green", "blue")
# The column that names the file of each row in a query over many files.
SOURCE_COLUMN = "portolan_source_file"  # i18n: skip - a column name
# The rel of a link to the same file. Only a Parquet link counts, because a
# STAC API uses the rel for its GeoJSON items endpoint.
ITEMS_REL = "items"
# The decimals of a bbox that identify a footprint across dates.
_FOOTPRINT_DECIMALS = 6
# The smallest share of footprints that repeat across dates for a time stack.
# Below it, as for drone scenes, the plugin drops the older repeats without a notice.
STACK_SHARE = 0.5
# The rows of a mirror that Python holds at once. A row can hold several KB of JSON.
_BATCH_ROWS = 1024
# Keeps the rows whose ID is in a list.
_ID_TEST = 'CAST("id" AS VARCHAR) IN (SELECT unnest(?::VARCHAR[]))'  # i18n: skip - SQL


# GDAL BuildVRT reports a file it cannot open with only this message. GDAL
# writes it in English, so it stays English here.
_SKIP_START = "Can't open "  # i18n: skip - a GDAL message
_SKIP_END = ". Skipping it"  # i18n: skip - a GDAL message


def skipped_path(message: str) -> str | None:
    """Return the path in GDAL's "Can't open <path>. Skipping it" message.

    Returns:
        The path, or None for any other message.
    """
    if message.startswith(_SKIP_START) and message.endswith(_SKIP_END):
        return message[len(_SKIP_START) : -len(_SKIP_END)]
    return None


class UnresolvedHrefError(ValueError):
    """A nested mirror row gives a relative file href and no item URL to resolve it."""


class NestedIndexError(ValueError):
    """A row of a sub-catalog's items holds an index of more items, which only a walk follows."""


@dataclass(frozen=True)
class IndexContext:
    """What resolves the rows of an index: item URLs by ID, the nesting, band names, and schemes."""

    items: Mapping[str, str] = field(default_factory=dict)
    # True when the index document links sub-catalogs, so a row needs an item URL.
    nested: bool = False
    # The band names of each asset key.
    names: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    # The ``storage:schemes`` that resolve the ``s3://`` hrefs of the rows.
    schemes: Mapping[str, Any] = field(default_factory=dict)
    # True when only the rows of ``items`` count, because the index lists other items too.
    only_items: bool = False
    # The path of the local copy of each index URL that has one.
    copies: Mapping[str, str] = field(default_factory=dict)
    # The globs of the collection that mark an index file, as in ``loadable.index_globs``.
    globs: tuple[str, ...] = ()

    @property
    def ids(self) -> list[str] | None:
        """The IDs of the rows that count, or None for every row."""
        return list(self.items) if self.only_items else None

    def sources(self, urls: Iterable[str]) -> list[str]:
        """Return what DuckDB reads for ``urls``: the local copy of each, else the URL."""
        return [self.copies.get(url, url) for url in urls]

    def url_of(self, source: str) -> str:
        """Return the URL of a file that ``sources`` gave, against which its hrefs resolve."""
        return next((url for url, path in self.copies.items() if path == source), source)


@dataclass(frozen=True)
class ItemFile:
    """The file that "Add as one layer" reads from one item, with the item's extent and dates."""

    href: str
    bbox: Bbox | None
    start: datetime | None
    end: datetime | None
    # A record of the file, or of each band file of a stack.
    sources: tuple[SourceFile, ...] = field(default=(), compare=False)
    # A GeoParquet file, as its media type or its URL says. Other files are COGs.
    table: bool = field(default=False, compare=False)
    # The makers and the license that the item states, or None.
    terms: Terms | None = field(default=None, compare=False)


@dataclass(frozen=True)
class Period:
    """The item files that "Add as one layer" keeps, and the dates of the repeated footprints.

    ``dates`` is 1 when no footprint repeats across dates. ``label`` names the kept dates.
    """

    files: tuple[ItemFile, ...]
    dates: int
    label: str


def mirror_hrefs(document: Document) -> tuple[str, ...]:
    """Return the hrefs of the document's stac-geoparquet files of items, once each.

    The files are ``collection-mirror`` assets, then other single item indexes,
    then ``rel: items`` links to a Parquet file.
    """
    mirrors = [asset.href for asset in document.assets if MIRROR_ROLE in asset.roles]
    mirrors += [asset.href for asset in document.assets if asset.index and asset.glob is None]
    mirrors += [
        link.href
        for link in document.links
        if link.rel == ITEMS_REL and asset_format(link.href, link.type) == "parquet"
    ]
    return tuple(dict.fromkeys(mirrors))


def mirror_href(document: Document) -> str | None:
    """Return the href of the document's first stac-geoparquet file of items, or None."""
    return next(iter(mirror_hrefs(document)), None)


def band_files(source: str) -> list[str]:
    """Return the file URLs of an item source: one file, or one file per band of a stack."""
    return source.split(BAND_SEPARATOR)


def band_names(document: Document | None) -> dict[str, tuple[str, ...]]:
    """Return the band names of the ``item_assets`` of ``document``, by asset key."""
    return dict(document.item_bands) if document is not None else {}


def item_documents(collection: Document) -> dict[str, str]:
    """Map each item ID to the URL of its document, from the collection's item links.

    A link names no ID, so the ID is the file name of the item document
    without ``.json``. This fits the usual layouts ``<id>/<id>.json`` and
    ``<id>.json``.
    """
    found: dict[str, str] = {}
    for node in collection.children:
        if node.kind != "item":
            continue
        name = urlsplit(node.href).path.rsplit("/", 1)[-1]
        found.setdefault(name.removesuffix(".json"), node.href)
    return found


def cog_href(assets: Iterable[Asset]) -> str | None:
    """Return the href of the first COG data asset, or None when there is none."""
    return next((asset.href for asset in only_data(assets) if asset.format == "cog"), None)


def rgb_source(cogs: Iterable[Asset], names: Mapping[str, tuple[str, ...]]) -> str | None:
    """Return the stack of the red, green, and blue one-band COGs in ``cogs``, or None.

    A COG's band name comes from its own ``bands``, else from ``names`` by asset key.
    """
    by_name: dict[str, str] = {}
    for asset in cogs:
        bands = asset.bands or names.get(asset.key, ())
        if len(bands) == 1 and bands[0] in RGB:
            by_name.setdefault(bands[0], asset.href)
    if len(by_name) < len(RGB):
        return None
    return BAND_SEPARATOR.join(by_name[name] for name in RGB)


def item_href(
    assets: Iterable[Asset],
    names: Mapping[str, tuple[str, ...]] | None = None,
    *,
    tables: bool = False,
) -> str | None:
    """Return the source "Add as one layer" reads from an item.

    A ``visual`` COG comes first, then a red, green, and blue stack, then the
    first COG, then a single GeoParquet file. ``names`` maps asset keys to band names.
    ``tables`` leaves out the COGs.
    """
    data = only_data(assets)
    cogs = [asset for asset in data if asset.format == "cog" and not tables]
    visual = next((asset.href for asset in cogs if "visual" in asset.roles), None)
    found = visual or rgb_source(cogs, names or {}) or cog_href(cogs)
    if found is not None:
        return found
    return next(
        (asset.href for asset in data if asset.format == "parquet" and asset.glob is None), None
    )


def is_table(href: str, assets: Iterable[Asset]) -> bool:
    """Return whether the source ``href`` of an item is a GeoParquet file of its ``assets``."""
    return any(asset.href == href and asset.format == "parquet" for asset in assets)


def _covering(plan: ReadPlan) -> Covering | None:
    """Return the struct fields of the ``bbox`` column, or None for a list.

    A plan for a table does not look for a covering, so the function looks
    in the attribute columns too.
    """
    if plan.covering is not None:
        return plan.covering
    return implicit_covering([(column.name, column.duckdb_type) for column in plan.columns])


def _bbox_columns(plan: ReadPlan) -> tuple[str, str, str, str]:
    """Return the SQL that reads xmin, ymin, xmax, and ymax from the bbox column.

    Raises:
        ValueError: The file has no ``bbox`` or ``assets`` column.
    """
    names = {column.name for column in plan.columns}
    covering = _covering(plan)
    if "assets" not in names or (covering is None and "bbox" not in names):
        raise ValueError(_("The file has no bbox or assets column"))
    if covering is not None:
        return (
            column_path(covering.xmin),
            column_path(covering.ymin),
            column_path(covering.xmax),
            column_path(covering.ymax),
        )
    half = "len(bbox) // 2"
    return ("bbox[1]", "bbox[2]", f"bbox[{half} + 1]", f"bbox[{half} + 2]")


def _date_columns(plan: ReadPlan) -> tuple[str, str] | None:
    """Return the SQL for the start and end of each item, or None without dates."""
    names = {column.name for column in plan.columns}
    moment = quote("datetime") if "datetime" in names else None
    ends = []
    for name in ("start_datetime", "end_datetime"):
        parts = [part for part in (quote(name) if name in names else None, moment) if part]
        ends.append(f"COALESCE({', '.join(parts)})" if parts else None)
    if ends[0] is None or ends[1] is None:
        return None
    return f"epoch({ends[0]})", f"epoch({ends[1]})"


def _updated_column(plan: ReadPlan) -> str:
    """Return the SQL for the update time of each item: seconds since 1970, or the stored text."""
    kind = next((c.duckdb_type.upper() for c in plan.columns if c.name == "updated"), None)
    if kind is None:
        return "NULL"
    column = quote("updated")
    # The files of one listing can store the column in different types.
    if kind.startswith("TIMESTAMP") and "[" not in kind:
        return f"epoch(TRY_CAST({column} AS {kind}))"
    return f"TRY_CAST({column} AS VARCHAR)"


def updated_text(value: object) -> str | None:
    """Return an update time from the ``updated`` column as ISO 8601 text, or None."""
    if isinstance(value, str):
        return value or None
    moment = from_epoch(value)
    return moment.isoformat().replace("+00:00", "Z") if moment is not None else None


def date_filter(plan: ReadPlan, dates: DateRange | None) -> tuple[str, list[Any]] | None:
    """Return the WHERE clause that keeps the items in ``dates``, or None for no clause.

    The bounds are seconds since 1970, so the clause works for any time zone type.
    """
    columns = _date_columns(plan)
    if dates is None or not dates.active:
        return None
    if columns is None:
        # Every item is undated, as in_range sees an item without dates.
        return ("TRUE" if dates.keep_undated else "FALSE"), []
    start, end = columns
    tests = ["TRUE"]
    params: list[Any] = []
    if dates.start_year is not None:
        tests.append(f"({end} IS NULL OR {end} >= ?)")
        params.append(datetime(dates.start_year, 1, 1, tzinfo=UTC).timestamp())
    if dates.end_year is not None:
        tests.append(f"({start} IS NULL OR {start} < ?)")
        params.append(datetime(dates.end_year + 1, 1, 1, tzinfo=UTC).timestamp())
    undated = f"{start} IS NULL AND {end} IS NULL"
    keep = "TRUE" if dates.keep_undated else "FALSE"
    dated = " AND ".join(tests)
    return f"(({undated} AND {keep}) OR (NOT ({undated}) AND {dated}))", params


def _wrapped(column: str) -> str:
    """Return SQL that moves the longitude ``column`` into -180..180, as ``scope.spans`` does."""
    return (
        f"(CASE WHEN {column} BETWEEN -180 AND 180 THEN {column} "
        f"ELSE (({column} + 180) % 360 + 360) % 360 - 180 END)"
    )


def _longitude_test(
    xmin: str, xmax: str, sides: tuple[tuple[float, float], ...]
) -> tuple[str, list[Any]]:
    """Return SQL that keeps a row whose longitudes meet one of ``sides``, and its parameters."""
    row_west, row_east = _wrapped(xmin), _wrapped(xmax)
    tests: list[str] = []
    params: list[Any] = []
    for start, end in sides:
        # A row with its west past its east crosses 180°: it covers west to 180 and -180 to east.
        tests.append(
            f"(CASE WHEN {xmin} <= {xmax} AND {xmax} - {xmin} >= 360 THEN TRUE "
            f"WHEN {row_west} > {row_east} THEN ({row_west} <= ? OR {row_east} >= ?) "
            f"ELSE ({row_east} >= ? AND {row_west} <= ?) END)"
        )
        params += [end, start, start, end]
    return f"({' OR '.join(tests)})", params


def _scope_filter(plan: ReadPlan, scope: Scope) -> tuple[list[str], list[Any]]:
    """Return the WHERE tests and parameters that keep the items in ``scope``.

    The tests keep the rows that ``scope.intersects`` keeps, also across 180°
    and for a row without a bbox. A row with only some corners can differ.
    """
    box = scopes.bbox_of(scope)
    if box is None:
        return [], []
    xmin, ymin, xmax, ymax = _bbox_columns(plan)
    west, south, east, north = box
    sides = scopes.spans(west, east)
    longitudes, params = _longitude_test(xmin, xmax, sides)
    # Each latitude test stays a term of its own, so DuckDB can skip row groups with it.
    where = [
        f"({xmin} IS NULL OR {xmax} IS NULL OR {longitudes})",
        f"({ymax} >= ? OR {ymax} IS NULL)",
        f"({ymin} <= ? OR {ymin} IS NULL)",
    ]
    params += [south, north]
    if isinstance(scope, scopes.Area) and plan.has_geometry and sides == ((west, east),):
        # The geometry test needs a row in -180..180 that does not cross 180°.
        plain = f"{xmin} <= {xmax} AND {xmin} >= -180 AND {xmax} <= 180"
        where.append(
            f"({xmin} IS NULL OR {xmax} IS NULL OR NOT ({plain}) "
            f"OR ST_Intersects({shape(plan)}, ST_GeomFromText(?)))"
        )
        params.append(scope.wkt)
    return where, params


def _credit_columns(names: set[str]) -> tuple[str, str, str]:
    """Return SQL for the license, the providers, and the attribution, or NULL for a missing column."""
    return (
        f"TRY_CAST({quote('license')} AS VARCHAR)" if "license" in names else "NULL",
        f"to_json({quote('providers')})" if "providers" in names else "NULL",
        f"TRY_CAST({quote('attribution')} AS VARCHAR)" if "attribution" in names else "NULL",
    )


def row_credit(links: object, credit: tuple[Any, ...]) -> dict[str, Any]:
    """Return the credit of a row as raw STAC JSON, or an empty dict when the row gives none.

    ``credit`` holds the license, the providers, and the attribution of the row.
    """
    license_id, providers, attribution = credit or (None, None, None)
    parsed = row_json(links)
    terms = [
        link
        for link in (parsed if isinstance(parsed, list) else [])
        if isinstance(link, dict) and link.get("rel") == "license"
    ]
    if not terms and license_id is None and providers is None and attribution is None:
        return {}
    properties = {
        "license": license_id,
        "providers": row_json(providers),
        "attribution": attribution,
    }
    return {"properties": properties, "links": terms}


def mirror_query(
    plan: ReadPlan,
    scope: Scope,
    dates: DateRange | None = None,
    *,
    listed: bool = False,
    extra: tuple[str, ...] = (),
) -> tuple[str, list[Any]]:
    """Build the DuckDB query for the items of a stac-geoparquet file in ``scope`` and ``dates``.

    The file URL is the first ``?``. A row holds the bbox, the start and end in
    seconds since 1970, the assets, the links, the ID, the update time, the license, the
    providers, the attribution, and the ``extra`` SQL columns. With ``listed``, the first ``?`` is a list of URLs, and each row ends with its file URL.
    """
    xmin, ymin, xmax, ymax = _bbox_columns(plan)
    names = {column.name for column in plan.columns}
    links = "to_json(links)" if "links" in names else "NULL"
    ids = quote("id") if "id" in names else "NULL"
    start, end = _date_columns(plan) or ("NULL", "NULL")
    source = (
        f", {quote(SOURCE_COLUMN)} FROM "
        f"read_parquet(?, union_by_name = true, filename = '{SOURCE_COLUMN}')"  # i18n: skip - SQL
        if listed
        else " FROM read_parquet(?)"
    )
    sql = (
        f"SELECT {xmin}, {ymin}, {xmax}, {ymax}, {start}, {end}, "  # nosec B608 - the SQL holds column names only
        f"to_json(assets), {links}, {ids}, {_updated_column(plan)}{''.join(', ' + column for column in (*_credit_columns(names), *extra))}{source}"
    )
    where, params = _scope_filter(plan, scope)
    in_dates = date_filter(plan, dates)
    if in_dates is not None:
        where.append(in_dates[0])
        params += in_dates[1]
    if not where:
        return sql, params
    return f"{sql} WHERE {' AND '.join(where)}", params


def wanted_query(
    plan: ReadPlan, wanted: Wanted, ids: list[str] | None = None, extra: tuple[str, ...] = ()
) -> tuple[str, list[Any]]:
    """Build the ``listed`` query of ``mirror_query`` for the ``wanted`` items.

    ``ids`` keeps the items with those IDs only.
    """
    sql, params = mirror_query(plan, wanted.scope, wanted.dates, listed=True, extra=extra)
    if ids is None:
        return sql, params
    # Only the tests of the area and the dates give parameters or a WHERE.
    filtered = bool(params) or (wanted.dates is not None and wanted.dates.active)
    return f"{sql} {'AND' if filtered else 'WHERE'} {_ID_TEST}", [*params, ids]


def nested_items(document: Document) -> bool:
    """Return whether the document links a catalog or collection, whose items a mirror can list."""
    return any(node.kind in ("catalog", "collection") for node in document.children)


def index_context(
    document: Document | None, names: Mapping[str, tuple[str, ...]] | None = None
) -> IndexContext:
    """Return what resolves the rows of an index that ``document`` links.

    ``names`` maps asset keys to band names. Without it, ``item_assets`` give them.
    """
    if document is None:
        return IndexContext(names=names or {})
    bands = names if names is not None else band_names(document)
    return IndexContext(item_documents(document), nested_items(document), bands, document.storage)


def mirror_files(
    con: parquet_query.Connection,
    url: str,
    wanted: Wanted,
    cancelled: Callable[[], bool] | None = None,
    document: Document | None = None,
) -> list[ItemFile]:
    """Return the files of the ``wanted`` items of a stac-geoparquet file, once each.

    A relative href resolves against the item's ``self`` link, else the item
    link of ``document``, else the file. Below a sub-catalog of ``document``,
    a relative href raises UnresolvedHrefError.
    """
    return listed_files(con, [url], wanted, cancelled, index_context(document))


def listed_files(
    con: parquet_query.Connection,
    urls: list[str],
    wanted: Wanted,
    cancelled: Callable[[], bool] | None = None,
    context: IndexContext | None = None,
) -> list[ItemFile]:
    """Return the files of the ``wanted`` items of the stac-geoparquet files at ``urls``, once each.

    One query reads all the files. The columns of the first file set the query.
    A relative href resolves as in ``mirror_files``, against the file of its row.
    """
    context = context or IndexContext()
    sources = context.sources(urls)
    plan = parquet_query.read_plan(con, sources[0], cancelled)
    sql, params = wanted_query(plan, wanted, context.ids)
    found: dict[str, ItemFile] = {}
    # The cursor stops the running query when ``cancelled`` returns True.
    with parquet_query.cursor(con, cancelled) as cursor:
        result = cursor.execute(sql, [sources, *params])
        while rows := result.fetchmany(_BATCH_ROWS):
            for *row, source in rows:
                file = row_file(tuple(row), context.url_of(source), wanted, context)
                if file is not None:
                    found.setdefault(file.href, file)
    return list(found.values())


def lists_once(
    con: parquet_query.Connection,
    urls: list[str],
    context: IndexContext,
    cancelled: Callable[[], bool] | None = None,
) -> bool:
    """Return whether the stac-geoparquet files at ``urls`` list each item of ``context`` once."""
    ids = list(context.items)
    sql = (
        'SELECT count(*), count(DISTINCT "id") '  # noqa: S608  # nosec B608 - the SQL holds no input
        f"FROM read_parquet(?, union_by_name = true) WHERE {_ID_TEST}"
    )
    with parquet_query.cursor(con, cancelled) as cursor:
        return bool(
            cursor.execute(sql, [context.sources(urls), ids]).fetchone() == (len(ids), len(ids))
        )


def row_json(value: object) -> object:
    """Parse JSON text, twice when a column stores the JSON as a string value."""
    parsed = parse_json(value)
    return parse_json(parsed) if isinstance(parsed, str) else parsed


def row_bbox(corners: list[Any]) -> Bbox | None:
    """Return the bbox of a row from its four corner values, or None when one is missing."""
    if not all(isinstance(value, (int, float)) for value in corners):
        return None
    xmin, ymin, xmax, ymax = (float(value) for value in corners)
    return (xmin, ymin, xmax, ymax)


def row_file(
    row: tuple[Any, ...], url: str, wanted: Wanted, context: IndexContext | None = None
) -> ItemFile | None:
    """Return the file of one row of ``mirror_query``, or None to skip the row.

    Raises:
        UnresolvedHrefError: The context is nested, and a relative href has no item URL.
        NestedIndexError: The context is a sub-catalog, and the item holds an index of items.
    """
    context = context or IndexContext()
    *corners, start, end, assets, links, item_id, updated = row[:10]
    box = row_bbox(corners)
    if not scopes.intersects(box, wanted.scope):
        return None
    base, raw = row_item(assets, links, item_id, url, context)
    found = assets_of(raw, base or url)
    if context.only_items and any(
        asset.index or marked_index(asset, context.globs) for asset in found
    ):
        raise NestedIndexError(base or url)
    href = item_href(found, context.names, tables=wanted.tables)
    if href is None:
        return None
    # A nested item can sit in any folder, so the mirror file is no safe base.
    moved = item_href(assets_of(raw, urljoin(url, "nested/")), context.names, tables=wanted.tables)
    if base is None and context.nested and moved != href:
        raise UnresolvedHrefError(_("The mirror gives no item URL for its relative file hrefs"))
    sources = source_files(
        band_files(href),
        found,
        str(item_id) if item_id is not None else None,
        updated_text(updated),
    )
    return ItemFile(
        href,
        box,
        from_epoch(start),
        from_epoch(end),
        sources,
        is_table(href, found),
        _row_terms(links, row[10:], base or url),
    )


def marked_index(asset: Asset, globs: Iterable[str]) -> bool:
    """Return whether ``asset`` is an undescribed GeoParquet file that one of ``globs`` names."""
    unknown = asset.format == "parquet" and not asset.described
    return unknown and any(glob_matches(asset.href, glob) for glob in globs)


def _row_terms(links: object, credit: tuple[Any, ...], url: str) -> Terms | None:
    """Return the makers and the license of a row, or None when it gives none."""
    stated = row_credit(links, credit)
    if not stated:
        return None
    item = {"type": "Feature", **stated}  # i18n: skip - a GeoJSON type
    return terms_of(read_document(item, url))


def row_item(
    assets: object, links: object, item_id: object, url: str, context: IndexContext
) -> tuple[str | None, dict[str, Any]]:
    """Return the URL of a row's item document, or None, and the raw JSON of its assets and storage schemes.

    The URL comes from the row's ``self`` link, else from the item link of its ID.
    """
    base = self_href(row_json(links), url)
    if base is None and item_id is not None:
        base = context.items.get(str(item_id))
    raw = {
        "assets": row_json(assets),
        "storage:schemes": dict(context.schemes),
    }  # i18n: skip - STAC keys
    return base, raw


def _footprint(bbox: Bbox) -> tuple[float, ...]:
    return tuple(round(value, _FOOTPRINT_DECIMALS) for value in bbox)


def _period(file: ItemFile) -> tuple[datetime | None, datetime | None]:
    """Return the start and end of an item, each filled from the other when one is missing."""
    return (file.start or file.end, file.end or file.start)


def _newness(period: tuple[datetime | None, datetime | None]) -> tuple[int, float, float]:
    """Return a sort key that puts an undated period first and the latest end last."""
    start, end = period
    if start is None or end is None:
        return (0, 0.0, 0.0)
    return (1, end.timestamp(), start.timestamp())


def latest_period(files: list[ItemFile]) -> Period:
    """Keep the latest date of each footprint that repeats across dates.

    A footprint is a bbox. Files whose footprint has one date only, and files
    without a bbox, all stay. The result is a time stack, with dates and a
    label, only when ``STACK_SHARE`` of the footprints repeat.
    """
    by_footprint: defaultdict[tuple[float, ...], set[tuple[Any, Any]]] = defaultdict(set)
    for file in files:
        if file.bbox is not None:
            by_footprint[_footprint(file.bbox)].add(_period(file))
    latest = {
        footprint: max(periods, key=_newness)
        for footprint, periods in by_footprint.items()
        if len(periods) > 1
    }
    if not latest:
        return Period(tuple(files), 1, "")
    kept = tuple(
        file
        for file in files
        if file.bbox is None or latest.get(_footprint(file.bbox), _period(file)) == _period(file)
    )
    if len(latest) < STACK_SHARE * len(by_footprint):
        return Period(kept, 1, "")
    dates = set().union(*(by_footprint[footprint] for footprint in latest))
    chosen = set(latest.values())
    first = min(start for start, _end in chosen)
    last = max(end for _start, end in chosen)
    return Period(kept, len(dates), period_label(first, last))


def _at_new_year(moment: datetime) -> bool:
    return (moment.month, moment.day, moment.hour, moment.minute, moment.second) == (1, 1, 0, 0, 0)


def period_label(start: datetime | None, end: datetime | None) -> str:
    """Return a period as whole years, such as ``2022``, else as one date or two dates."""
    first = start or end
    last = end or start
    if first is None or last is None:
        return ""
    end_year = last.year - 1 if _at_new_year(last) and last > first else last.year
    whole_end = end_year < last.year or (last.month, last.day) == (12, 31)
    if _at_new_year(first) and whole_end and end_year >= first.year:
        return years_label(first.year, end_year)
    if first.date() == last.date():
        return first.date().isoformat()
    return f"{first.date().isoformat()}{DASH}{last.date().isoformat()}"


def self_href(links: object, base: str) -> str | None:
    """Return the item's ``self`` link resolved against ``base``, or None without one."""
    if not isinstance(links, list):
        return None
    hrefs = [
        link.get("href") for link in links if isinstance(link, dict) and link.get("rel") == "self"
    ]
    href = next((href for href in hrefs if isinstance(href, str) and href), None)
    if href is None:
        return None
    try:
        return asset_href(href, base)
    except ValueError:
        return None
