"""Choose the files of a document that the window offers, and describe them."""

from __future__ import annotations

import html
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Literal, NamedTuple
from urllib.parse import urlsplit

from portolan_registry_qgis.core.dates import in_range
from portolan_registry_qgis.core.format import format_label, human_size
from portolan_registry_qgis.core.hrefs import (
    folder_name,
    glob_matches,
    glob_root,
    plain_vsicurl_path,
    vsicurl_path,
)
from portolan_registry_qgis.core.i18n import N_, _, count, ngettext, number
from portolan_registry_qgis.core.mirror import mirror_href
from portolan_registry_qgis.core.scope import Everything
from portolan_registry_qgis.core.stac import PREFERRED_FORMATS, with_schemes

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from portolan_registry_qgis.core.dates import DateRange
    from portolan_registry_qgis.core.download import Plan
    from portolan_registry_qgis.core.scope import Scope
    from portolan_registry_qgis.core.stac import Asset, Document, Loadable, ParquetKind

# The two primary buttons. Each adds the first file of its formats, in order.
VIEW_TIP = N_("Fast. Draws with the publisher's style.")
LOAD_TIP = N_("All features and attributes, for analysis.")
TABLE_TIP = N_("All rows and columns, as a table with no geometry.")
# What each button adds, by format. The tooltip leads with it.
VIEW_KINDS = {
    "pmtiles": N_("Adds the vector tiles (PMTiles). They read only the tiles on screen."),
    "cog": N_("Adds the raster (Cloud Optimized GeoTIFF), read in place over HTTP."),
}
LOAD_KINDS = {
    "parquet": N_("Loads the GeoParquet. DuckDB copies the features in the area of interest."),
    "flatgeobuf": N_("Loads the FlatGeobuf, read in place over HTTP."),
    "geojson": N_("Loads the GeoJSON, read in place over HTTP."),
    "csv": N_("Loads the CSV, read in place over HTTP."),
}
VIEW_FORMATS = ("pmtiles", "cog")
LOAD_FORMATS = ("parquet", "flatgeobuf", "geojson", "csv")
# The most GeoParquet files of one document that the window reads for a
# geometry column.
MAX_PROBES = 8
# View on map adds full detail in place of the preview when one preview
# pixel covers more than this many screen pixels.
PREVIEW_ZOOM = 2.0


@dataclass(frozen=True)
class ItemFiles:
    """The tree row that stands for every item of a collection."""

    href: str
    title: str
    count: int


class Targets(NamedTuple):
    """The files that the two primary buttons add. None hides a button."""

    view: Loadable | None
    load: Loadable | None


@dataclass(frozen=True)
class ButtonState:
    """Which buttons of the window are enabled."""

    add: bool
    view: bool
    load: bool
    mosaic: bool
    download_selected: bool
    download_all: bool


def only_items(document: Document) -> bool:
    """Return whether every child of ``document`` is an item."""
    return bool(document.children) and all(node.kind == "item" for node in document.children)


def has_item_files(document: Document) -> bool:
    """Return whether "Add as one layer" can find the items of ``document``.

    It can when every child is an item, when a stac-geoparquet mirror lists the items at any
    depth below the document, or when the document is a sub-catalog of a collection.
    """
    return only_items(document) or mirror_href(document) is not None or is_part(document)


def is_part(document: Document) -> bool:
    """Return whether ``document`` is a sub-catalog that holds a part of a collection's items."""
    return (
        document.part_of is not None
        and bool(document.children)
        and all(node.kind != "collection" for node in document.children)
    )


def uses_preview(document: Document | None, target: Loadable | None) -> bool:
    """Return whether View on map picks between the preview and full detail by zoom.

    It does when ``target`` is an overview and the items of ``document`` give full detail.
    """
    return (
        document is not None
        and target is not None
        and target.asset is not None
        and target.asset.is_overview
        and has_item_files(document)
    )


def preview_fits(preview_pixel: float, view_pixel: float) -> bool:
    """Return whether a preview pixel is at most ``PREVIEW_ZOOM`` screen pixels wide.

    Both sizes are in the units of the preview's CRS.
    """
    return preview_pixel <= view_pixel * PREVIEW_ZOOM


def preview_in_dates(asset: Asset, dates: DateRange | None) -> bool:
    """Return whether the dates of a preview overlap the chosen dates ``dates``."""
    return in_range(asset.start, asset.end, dates)


def preview_name(title: str) -> str:
    """Return the layer name of the preview of ``title``."""
    # Translators: The layer name of a quick, low-resolution view of a whole dataset.
    return _("{title} (preview)").format(title=title)


def detail_name(title: str, period: str = "") -> str:
    """Return the layer name of the full-detail files of ``title``, with their ``period``."""
    named = f"{title} {period}" if period else title
    # Translators: The layer name of the full-resolution files of a dataset.
    return _("{title} (full detail)").format(title=named)


def first(loadable: tuple[Loadable, ...], formats: tuple[str, ...]) -> Loadable | None:
    """Return the first file of the first format in ``formats`` that has one."""
    for wanted in formats:
        for candidate in loadable:
            if candidate.format == wanted:
                return candidate
    return None


def item_cog(item: Document) -> Asset | None:
    """Return the first COG data asset of an item."""
    return next((asset for asset in item.data_assets if asset.format == "cog"), None)


def item_file(item: Document) -> Loadable | None:
    """Return the file an item row adds: its first data file, in ``PREFERRED_FORMATS`` order.

    An item whose data is an index of items gives its overview COG instead.
    """
    files = tuple(found for found in item.loadable() if found.asset is not None)
    data = tuple(
        found for found in files if found.asset is not None and not found.asset.is_overview
    )
    indexed = any(asset.index for asset in item.assets)
    picked = first(data if data or not indexed else files, PREFERRED_FORMATS)
    return replace(picked, title=item.title) if picked is not None else None


def reads_items(document: Document | None, target: Loadable) -> bool:
    """Return whether "Load full data" reads the GeoParquet files of the items below ``document``.

    It does so for a glob that DuckDB cannot list, because HTTPS has no listing.
    """
    asset = target.asset
    return (
        document is not None
        and bool(document.children)
        and target.format == "parquet"
        and asset is not None
        and asset.read_url is None
    )


def is_readable(target: Loadable, document: Document | None = None) -> bool:
    """Return whether DuckDB can read a GeoParquet target, from its URL or from the items."""
    if target.format != "parquet" or target.asset is None or target.asset.read_url is not None:
        return True
    return reads_items(document, target)


def is_table(item: Loadable) -> bool:
    """Return whether ``item`` is a Parquet file with no geometry column."""
    return item.asset is not None and item.asset.tabular


def format_name(item: Loadable) -> str:
    """Return the format of a file in plain words, such as "GeoParquet"."""
    asset = item.asset
    if asset is None:
        return "PMTiles"
    return format_label(asset.format, asset.type, asset.href, tabular=asset.tabular)


def parquet_name(asset: Asset) -> str:
    """Return the layer name of a GeoParquet file, or of the folder that holds its partitions."""
    if asset.title:
        return asset.title
    if asset.glob is not None:
        return folder_name(glob_root(asset.glob))
    return urlsplit(asset.href).path.rsplit("/", 1)[-1].removesuffix(".parquet")


def pick_targets(loadable: tuple[Loadable, ...], *, duckdb_ok: bool) -> Targets:
    """Return the files that "View on map" and "Load full data" add.

    GeoParquet needs DuckDB. Without it, another format loads in its place.
    A document with GeoParquet alone keeps it, and the button shows how to
    install DuckDB.
    """
    formats = LOAD_FORMATS if duckdb_ok else LOAD_FORMATS[1:]
    # A stable sort keeps the order of the files, with the tables last.
    spatial_first = tuple(sorted(loadable, key=is_table))
    load = first(spatial_first, formats) or first(spatial_first, ("parquet",))
    return Targets(first(loadable, VIEW_FORMATS), load)


def readable_targets(document: Document, *, duckdb_ok: bool, wanted: str | None = None) -> Targets:
    """Return the targets of ``document`` that QGIS can read, among the files in the format ``wanted``.

    A glob that nothing can list gives way to another file, and stays when there is none.
    """
    loadable = document.loadable()
    if wanted is not None:
        loadable = tuple(item for item in loadable if item.format == wanted)
    readable = tuple(item for item in loadable if is_readable(item, document))
    targets = pick_targets(readable or loadable, duckdb_ok=duckdb_ok)
    if targets == Targets(None, None):
        # Another format that QGIS opens, such as a point cloud.
        return Targets(None, first(loadable, PREFERRED_FORMATS))
    return targets


def pick_file(document: Document, wanted: str | None, *, duckdb_ok: bool) -> Loadable | None:
    """Return the file that a load in the format ``wanted`` reads, or None for the files of the items.

    Without ``wanted``, the full data comes first, then the file of View on
    map. The items replace a preview, because they hold its full detail.
    """
    view, load = readable_targets(document, duckdb_ok=duckdb_ok, wanted=wanted)
    found = load or view
    return None if uses_preview(document, found) else found


def needs_probe(document: Document) -> tuple[str, ...]:
    """Return the GeoParquet files of ``document`` to read for their kind.

    Two or more single files need the read, because a collection's
    ``table:columns`` can describe one file only. So does one file that no
    ``table:columns`` describe, because it can be an index of items.
    """
    files = [
        item.asset
        for item in document.loadable()
        if item.asset is not None and item.format == "parquet" and item.asset.glob is None
    ]
    hrefs = tuple(dict.fromkeys(asset.href for asset in files))
    unknown = any(not asset.described for asset in files)
    return hrefs[:MAX_PROBES] if len(hrefs) > 1 or unknown else ()


def index_globs(document: Document) -> tuple[str, ...]:
    """Return the ``partition:glob`` URLs of ``document`` whose files are indexes of items."""
    return tuple(asset.glob for asset in document.assets if asset.index and asset.glob)


def with_index_globs(item: Document, globs: Iterable[str]) -> Document:
    """Return ``item`` with each undescribed GeoParquet file that one of ``globs`` names marked as an index.

    The collection's ``table:columns`` describe each partition that its glob names.
    """
    patterns = tuple(globs)
    kinds: dict[str, ParquetKind] = {
        asset.href: "index"
        for asset in item.assets
        if asset.format == "parquet"
        and not asset.described
        and any(glob_matches(asset.href, glob) for glob in patterns)
    }
    return with_kinds(item, kinds)


def in_collection(item: Document, collection: Document) -> Document:
    """Return ``item`` with the storage schemes of ``collection``, then its index globs marked.

    The globs match the hrefs that the schemes give.
    """
    return with_index_globs(with_schemes(item, collection.storage), index_globs(collection))


def with_kinds(document: Document, kinds: Mapping[str, ParquetKind]) -> Document:
    """Return ``document`` with each GeoParquet file in ``kinds`` marked as a table, an index, or features."""
    assets = tuple(
        replace(asset, tabular=kinds[asset.href] == "table", index=kinds[asset.href] == "index")
        if asset.format == "parquet" and asset.href in kinds
        else asset
        for asset in document.assets
    )
    return document if assets == document.assets else replace(document, assets=assets)


def button_tip(target: Loadable, *, view: bool, document: Document | None = None) -> str:
    """Return the tooltip of a primary button that adds ``target``, a file of ``document``.

    The tooltip says what the button adds, what it is for, and which file it
    reads. A table has no geometry, so it loads whole and says so.
    """
    glob = None if view or target.asset is None else target.asset.glob
    if glob is not None and not is_readable(target, document):
        return _(
            "The catalog splits this data into many files at {glob}. "
            "QGIS cannot list files over HTTPS, and the catalog gives no s3:// or gs:// address "
            "and no items. Add single files from Files instead."
        ).format(glob=glob)
    lead, tip = _lead_and_tip(target, view=view)
    # Translators: {title} names a file, and {format} its format, such as GeoParquet.
    file_line = _("File: {title} ({format})")
    lines = [lead, _(tip), file_line.format(title=target.title, format=format_name(target))]
    if uses_preview(document, target):
        lines.append(
            _(
                "A quick preview of the whole dataset. Zoomed in, the button adds full "
                "detail for the area on screen."
            )
        )
    elif target.asset is not None and target.asset.is_overview:
        lines.append(_("A quick preview of the whole dataset."))
    if glob is not None and reads_items(document, target):
        lines.append(_("Reads the GeoParquet file of each item in the area."))
    elif glob is not None:
        lines.append(_("Reads every file that matches {glob}.").format(glob=glob))
    return "\n".join(line for line in lines if line)


def _lead_and_tip(target: Loadable, *, view: bool) -> tuple[str, str]:
    """Return what a primary button adds, translated, and the untranslated note on its use."""
    if not view and is_table(target):
        return _("Loads the Parquet table. It has no geometry, so it loads whole."), TABLE_TIP
    kind = (VIEW_KINDS if view else LOAD_KINDS).get(target.format)
    return (_(kind) if kind else ""), (VIEW_TIP if view else LOAD_TIP)


def has_parquet(loadable: tuple[Loadable, ...]) -> bool:
    """Return whether ``loadable`` holds a GeoParquet file, which the scope limits."""
    return any(item.format == "parquet" and not is_table(item) for item in loadable)


def is_on_map(item: Loadable, urls: set[str], sources: list[str]) -> bool:
    """Return whether a project layer reads ``item``.

    ``urls`` holds the file URLs that the layers keep in their properties.
    ``sources`` holds the layer sources. The path form in a source depends
    on the GDAL settings of the session, so both forms count.
    """
    paths = (vsicurl_path(item.href), plain_vsicurl_path(item.href))
    read_url = item.asset.read_url if item.asset is not None else None
    if read_url is not None and read_url in urls:
        return True
    return item.href in urls or any(
        item.href == source or any(path in source for path in paths) for source in sources
    )


def button_state(
    document: Document | None,
    targets: Targets,
    *,
    selected: bool,
    ready: bool,
    busy: bool,
) -> ButtonState:
    """Return which buttons the window enables.

    ``busy`` disables the actions that share the progress bar. The buttons
    of Files do not wait for the scope.
    """
    load = targets.load
    return ButtonState(
        add=selected,
        view=targets.view is not None,
        load=load is not None
        and is_readable(load, document)
        and (load.format != "parquet" or ready),
        mosaic=document is not None and has_item_files(document) and ready and not busy,
        download_selected=selected and not busy,
        download_all=document is not None and not busy and ready,
    )


def main_action(
    document: Document | None, targets: Targets, *, area: bool, query: bool
) -> Literal["view", "load", "mosaic", "download"]:
    """Return the action of the main button.

    A chosen ``area`` or ``query`` picks the action that uses it. Else the fastest one comes first.
    """
    view, load = targets
    clips = load is not None and load.format == "parquet" and not is_table(load)
    items = document is not None and has_item_files(document)
    if load is not None and (query or (area and clips)):
        return "load"
    if items and area and load is None:
        return "mosaic"
    if view is not None:
        return "view"
    if load is not None:
        return "load"
    return "mosaic" if items else "download"


def files_hint(document: Document | None, rows: int) -> str:
    """Return the note of a document that shows no file, or "" when it needs none.

    ``rows`` is the number of rows in the file list.
    """
    if document is None or rows or document.children or has_item_files(document):
        return ""
    return _("This entry lists no files QGIS can open.")


def parquet_to_clip(document: Document, scope: Scope, queried: str | None = None) -> list[Asset]:
    """Return the GeoParquet files that a download of ``scope`` clips.

    With a map view or an area, each GeoParquet file of the document
    downloads as a GeoPackage of the features in the area. A table has no
    geometry, so it downloads whole. The file at ``queried`` always clips.
    """
    return [
        item.asset
        for item in document.loadable()
        if item.asset is not None
        and item.format == "parquet"
        and item.asset.read_url is not None
        and (
            item.asset.href == queried
            or (not isinstance(scope, Everything) and not item.asset.tabular)
        )
    ]


def split_plan(plan: Plan, clip: list[Asset]) -> Plan:
    """Return ``plan`` without the files in ``clip``, which download clipped instead."""
    clipped = {asset.href for asset in clip}
    return replace(plan, files=[entry for entry in plan.files if entry.url not in clipped])


def plan_summary(plan: Plan, clipped: int = 0) -> str:
    """Return the lines that describe a download, before the user confirms it.

    ``clipped`` is the number of GeoParquet files that download clipped.
    """
    files = len(plan.files)
    lines = [
        ngettext("{n} file, at least {size}.", "{n} files, at least {size}.", files).format(
            n=number(files), size=human_size(plan.known_bytes)
        )
    ]
    if clipped:
        lines.append(
            count(
                "{n} GeoParquet file downloads as GeoPackage, with the features in the area only.",
                "{n} GeoParquet files download as GeoPackage, with the features in the area only.",
                clipped,
            )
        )
    if plan.unknown_sizes:
        lines.append(
            count(
                "{n} file does not declare a size.",
                "{n} files do not declare a size.",
                plan.unknown_sizes,
            )
        )
    if plan.failures:
        lines.append(
            count(
                "{n} document could not be read and is left out.",
                "{n} documents could not be read and are left out.",
                len(plan.failures),
            )
        )
    if plan.unlisted:
        lines.append(
            count(
                "The files of {n} partitioned dataset could not be listed and are left out.",
                "The files of {n} partitioned datasets could not be listed and are left out.",
                len(plan.unlisted),
            )
        )
    if plan.truncated:
        lines.append(_("The listing stopped at its document limit."))
    if plan.outside:
        lines.append(
            count(
                "{n} item outside the chosen area is left out.",
                "{n} items outside the chosen area are left out.",
                plan.outside,
            )
        )
    if plan.other_dates:
        lines.append(
            count(
                "{n} item outside the chosen dates is left out.",
                "{n} items outside the chosen dates are left out.",
                plan.other_dates,
            )
        )
    return "\n".join(lines)


def loadable_tip(item: Loadable, *, on_map: bool = False) -> str:
    """Return the tooltip of a file row.

    ``on_map`` adds the note that a layer in the project reads the file.
    """
    lines = [html.escape(item.href)]
    if item.layers:
        lines.append(_("Layers: {layers}").format(layers=html.escape(", ".join(item.layers))))
    if item.asset is not None and item.asset.roles:
        lines.append(_("Roles: {roles}").format(roles=html.escape(", ".join(item.asset.roles))))
    if on_map:
        lines.append(_("A layer in the project already reads this file."))
    return "<br>".join(lines)
