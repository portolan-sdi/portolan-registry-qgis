"""Read and search a STAC-GeoParquet catalog index.

The layout is the incubating Portolan catalog index: one row for each
catalog and each collection of a catalog tree. QGIS does not ship DuckDB,
so ``read_index`` imports it through ``parquet_query`` inside the call.
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from portolan_registry_qgis.core import parquet_query
from portolan_registry_qgis.core import scope as scopes
from portolan_registry_qgis.core.dates import from_epoch, in_range, years_label
from portolan_registry_qgis.core.hrefs import absolute_href, href_key
from portolan_registry_qgis.core.i18n import _

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping
    from datetime import datetime

    from portolan_registry_qgis.core.dates import DateRange
    from portolan_registry_qgis.core.stac import Bbox, Link

INDEX_REL = "data"
INDEX_TYPE = "application/vnd.apache.parquet"  # i18n: skip - a media type
# The columns that ``read_index`` needs. The spec marks each of them MUST,
# except ``parents``, which the search needs to place a row.
REQUIRED = frozenset(
    {
        "type",
        "id",
        "href",
        "parents",
        "bbox",
        "start_datetime",
        "end_datetime",
        "description",
        "license",
    }
)
# The SHOULD columns that the search reads when the file has them.
OPTIONAL = ("title", "keywords", "producers")
_QUERY = """
SELECT
    id,
    href,
    {title},
    description,
    {keywords},
    license,
    list_transform(parents, lambda p: p.href),
    bbox.xmin, bbox.ymin, bbox.xmax, bbox.ymax,
    epoch(start_datetime),
    epoch(end_datetime),
    {producers}
FROM read_parquet(?)
WHERE type = 'Collection'
"""  # i18n: skip - SQL


class IndexLayoutError(ValueError):
    """The file does not have the columns of a catalog index."""


def fold(text: str) -> str:
    """Return ``text`` in lower case with its accents removed."""
    decomposed = unicodedata.normalize("NFKD", text.casefold())
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


@dataclass(frozen=True)
class IndexRow:
    """One collection of the index.

    ``parents`` holds the hrefs of the ancestors, from the root down.
    """

    id: str
    href: str
    title: str
    description: str
    keywords: tuple[str, ...]
    license: str | None
    parents: tuple[str, ...]
    bbox: Bbox | None
    start: datetime | None
    end: datetime | None
    # The organizations that made the data. An older index does not give them.
    producers: tuple[str, ...] = ()
    folded_title: str = field(init=False, repr=False, compare=False)
    folded_keywords: str = field(init=False, repr=False, compare=False)
    folded_description: str = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        """Fold the search text once, so each keystroke compares plain strings."""
        object.__setattr__(self, "folded_title", fold(f"{self.title} {self.id}"))
        object.__setattr__(self, "folded_keywords", fold(" ".join(self.keywords)))
        object.__setattr__(self, "folded_description", fold(self.description))

    @property
    def catalog_href(self) -> str:
        """The href of the root catalog of the row."""
        return self.parents[0] if self.parents else self.href

    @property
    def path(self) -> tuple[str, ...]:
        """The hrefs from the child of the root down to the collection."""
        return (*self.parents[1:], self.href)

    @property
    def years(self) -> str:
        """The years of the temporal extent, such as ``2019-2024``, or empty."""
        return years_label(
            None if self.start is None else self.start.year,
            None if self.end is None else self.end.year,
        )


def index_link(links: Iterable[Link]) -> str | None:
    """Return the href of the first ``rel: data`` link to a Parquet catalog index."""
    for link in links:
        if link.rel == INDEX_REL and (link.type or "").strip().lower() == INDEX_TYPE:
            return link.href
    return None


def _strings(value: object) -> tuple[str, ...]:
    if not isinstance(value, (list, tuple)):
        return ()
    return tuple(item for item in value if isinstance(item, str) and item)


def _bbox(values: tuple[object, ...]) -> Bbox | None:
    if not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in values):
        return None
    west, south, east, north = (float(v) for v in values)  # type: ignore[arg-type]
    return west, south, east, north


def row_of(values: tuple[object, ...], base: str = "") -> IndexRow | None:
    """Return one result row of the index query as an ``IndexRow``, or None without an href.

    The hrefs resolve against ``base``, the URL of the index, as registry links do.
    """
    (
        row_id,
        href,
        title,
        description,
        keywords,
        license_value,
        parents,
        *box,
        start,
        end,
        producers,
    ) = values
    if not isinstance(href, str) or not href:
        return None
    href = absolute_href(href, base)
    ident = row_id if isinstance(row_id, str) and row_id else href
    return IndexRow(
        id=ident,
        href=href,
        title=title if isinstance(title, str) and title else ident,
        description=description if isinstance(description, str) else "",
        keywords=_strings(keywords),
        license=license_value if isinstance(license_value, str) and license_value else None,
        parents=tuple(absolute_href(parent, base) for parent in _strings(parents)),
        bbox=_bbox(tuple(box)),
        start=from_epoch(start),
        end=from_epoch(end),
        producers=_strings(producers),
    )


def check_layout(columns: Iterable[str]) -> None:
    """Raise ``IndexLayoutError`` when a column that the search reads is missing."""
    missing = sorted(REQUIRED - set(columns))
    if missing:
        raise IndexLayoutError(
            _("The collection index has an unknown layout. It has no {columns} column.").format(
                columns=", ".join(missing)
            )
        )


def read_index(
    con: parquet_query.Connection, url: str, cancelled: Callable[[], bool] | None = None
) -> list[IndexRow]:
    """Read the collection rows of the index at ``url``.

    Raises:
        IndexLayoutError: The file lacks a column in ``REQUIRED``.
    """
    parquet_query.use_bucket(con, url)
    with parquet_query.cursor(con, cancelled) as cur:
        schema = cur.execute("DESCRIBE SELECT * FROM read_parquet(?)", [url]).fetchall()
        columns = {str(row[0]) for row in schema}
        check_layout(columns)
        present = {name: name if name in columns else "NULL" for name in OPTIONAL}
        rows = cur.execute(_QUERY.format(**present), [url]).fetchall()
    found = (row_of(tuple(values), url) for values in rows)
    return [row for row in found if row is not None]


def catalog_titles(rows: Iterable[IndexRow], catalogs: Iterable[tuple[str, str]]) -> dict[str, str]:
    """Map the catalog href of each row to the title of the matching ``(url, title)`` catalog."""
    by_key = {href_key(url): title for url, title in catalogs}
    hrefs = {row.catalog_href for row in rows}
    return {href: by_key[href_key(href)] for href in hrefs if href_key(href) in by_key}


def _rank(row: IndexRow, words: list[str], catalog: str) -> int | None:
    """Return the rank of a row that holds every word, lowest first, else None."""
    best = 0
    for word in words:
        if word in row.folded_title:
            continue
        if word in row.folded_keywords:
            best = max(best, 1)
        elif word in catalog:
            best = max(best, 2)
        elif word in row.folded_description:
            best = max(best, 3)
        else:
            return None
    return best


def search(
    rows: Iterable[IndexRow],
    text: str,
    catalog_titles: Mapping[str, str],
    view: Bbox | None = None,
    dates: DateRange | None = None,
) -> list[IndexRow]:
    """Return the rows that hold every word of ``text`` and pass the filters.

    A title match ranks first, then keywords, the catalog title, and the
    description. ``catalog_titles`` maps a root catalog href to its title.
    """
    words = fold(text).split()
    folded = {href: fold(title) for href, title in catalog_titles.items()}
    area = None if view is None else scopes.MapView(view)
    ranked: list[tuple[int, str, IndexRow]] = []
    for row in rows:
        if area is not None and not scopes.intersects(row.bbox, area):
            continue
        if not in_range(row.start, row.end, dates):
            continue
        rank = _rank(row, words, folded.get(row.catalog_href, ""))
        if rank is not None:
            ranked.append((rank, row.folded_title, row))
    ranked.sort(key=lambda item: (item[0], item[1]))
    return [row for _rank_value, _title, row in ranked]
