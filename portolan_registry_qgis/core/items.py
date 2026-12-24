"""List the items of a document in an area of interest, newest first, with their counts."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from urllib.parse import urljoin

from portolan_registry_qgis.core import scope as scopes
from portolan_registry_qgis.core.dates import from_epoch, in_range
from portolan_registry_qgis.core.geoparquet import quote
from portolan_registry_qgis.core.i18n import _, count, decimal, number
from portolan_registry_qgis.core.loadable import item_file, with_index_globs
from portolan_registry_qgis.core.mirror import (
    IndexContext,
    UnresolvedHrefError,
    period_label,
    row_bbox,
    row_credit,
    row_item,
    updated_text,
    wanted_query,
)
from portolan_registry_qgis.core.stac import read_document

if TYPE_CHECKING:
    from collections.abc import Iterable
    from datetime import datetime

    from portolan_registry_qgis.core.geoparquet import ReadPlan
    from portolan_registry_qgis.core.scope import Wanted
    from portolan_registry_qgis.core.stac import Bbox, Document, Loadable

# The most rows the list reads from an index. The newest items come first.
MAX_LISTED = 10_000
# Counts the rows of the index files, whatever the area and the dates.
TOTAL_QUERY = "SELECT count(*) FROM read_parquet(?, union_by_name = true)"  # i18n: skip - SQL


@dataclass(frozen=True)
class ListedItem:
    """One item of the list: its name, the file its row adds, its extent, its dates, and its gsd."""

    title: str
    file: Loadable
    bbox: Bbox | None
    start: datetime | None
    end: datetime | None
    gsd: float | None = None
    # The item, for its license and its makers.
    document: Document | None = None


@dataclass(frozen=True)
class ItemList:
    """The items that a search found, newest first, the count that matched, and the count of all.

    ``stopped_after`` is the number of documents that a walk read before it
    stopped at its limit, or None when the walk read every document.
    """

    items: tuple[ListedItem, ...]
    matching: int
    total: int
    stopped_after: int | None = None

    @property
    def capped(self) -> bool:
        """Whether the list holds some of the matched items, but not all."""
        return 0 < len(self.items) < self.matching


def list_query(
    plan: ReadPlan, wanted: Wanted, ids: list[str] | None = None
) -> tuple[str, list[Any]]:
    """Build the query for the ``wanted`` rows of the index files, newest first.

    The first ``?`` is the list of file URLs. Each row of ``wanted_query`` gets
    the title and the gsd, or NULL, before the file URL. ``ids`` keeps those items only.
    """
    names = {column.name for column in plan.columns}
    extra = (
        f"TRY_CAST({quote('title')} AS VARCHAR)" if "title" in names else "NULL",
        f"TRY_CAST({quote('gsd')} AS DOUBLE)" if "gsd" in names else "NULL",
    )
    sql, params = wanted_query(plan, wanted, ids, extra)
    # Columns 6 and 5 hold the end and the start in seconds since 1970, and
    # column 9 the ID, which keeps the order of equal dates.
    order = (
        f" ORDER BY 6 DESC NULLS LAST, 5 DESC NULLS LAST, 9 LIMIT {MAX_LISTED}"  # i18n: skip - SQL
    )
    return sql + order, params


def count_query(
    plan: ReadPlan, wanted: Wanted, ids: list[str] | None = None
) -> tuple[str, list[Any]]:
    """Build the query that counts the ``wanted`` rows of the index files."""
    sql, params = wanted_query(plan, wanted, ids)
    return f"SELECT count(*) FROM ({sql})", params  # noqa: S608  # nosec B608 - the SQL holds column names only


def _row_document(
    row: tuple[Any, ...], url: str, context: IndexContext
) -> tuple[str | None, dict[str, Any]]:
    """Return the URL of the item of one row of ``list_query``, or None, and the item as raw JSON."""
    assets, links, item_id, updated, *credit, title, gsd = row
    base, raw = row_item(assets, links, item_id, url, context)
    stated = row_credit(links, tuple(credit))
    properties = {"title": title, "gsd": gsd, "updated": updated_text(updated)}
    return base, {
        "type": "Feature",  # i18n: skip - a GeoJSON type
        "id": str(item_id) if item_id is not None else "",
        "geometry": None,
        "properties": {**stated.get("properties", {}), **properties},
        "assets": raw["assets"],
        "links": stated.get("links", []),
        "storage:schemes": raw["storage:schemes"],  # i18n: skip - a STAC key
    }


def listed_item(row: tuple[Any, ...], url: str, context: IndexContext) -> ListedItem | None:
    """Return the item of one row of ``list_query`` from the file at ``url``, or None without a file.

    Raises:
        UnresolvedHrefError: The context is nested, and a relative href has no item URL.
    """
    *corners, start, end = row[:6]
    base, item = _row_document(row[6:], url, context)
    document = with_index_globs(read_document(item, base or url), context.globs)
    found = item_file(document)
    if found is None:
        return None
    if base is None and context.nested:
        # A nested item can sit in any folder, so the index file is no safe base.
        moved = item_file(read_document(item, urljoin(url, "nested/")))
        if moved is None or moved.href != found.href:
            raise UnresolvedHrefError(_("The mirror gives no item URL for its relative file hrefs"))
    return ListedItem(
        found.title,
        found,
        row_bbox(corners),
        from_epoch(start),
        from_epoch(end),
        document.gsd,
        document,
    )


def item_entry(document: Document, globs: Iterable[str] = ()) -> ListedItem | None:
    """Return the list entry of an item document, or None when it has no file to add.

    ``globs`` are the index globs of its collection, which mark an index file.
    """
    item = with_index_globs(document, globs)
    found = item_file(item)
    if found is None:
        return None
    return ListedItem(item.title, found, item.bbox, item.start, item.end, item.gsd, item)


def is_wanted(entry: ListedItem, wanted: Wanted) -> bool:
    """Return whether an entry lies in the area and the dates of ``wanted``."""
    return scopes.intersects(entry.bbox, wanted.scope) and in_range(
        entry.start, entry.end, wanted.dates
    )


def newest_first(entries: Iterable[ListedItem]) -> tuple[ListedItem, ...]:
    """Return ``entries`` with the latest end first, and the undated entries last."""

    def key(entry: ListedItem) -> tuple[bool, float]:
        moment = entry.end or entry.start
        return (moment is not None, moment.timestamp() if moment is not None else 0.0)

    return tuple(sorted(entries, key=key, reverse=True))


def gsd_label(meters: float) -> str:
    """Return a ground sample distance in centimeters below 1 meter, else in meters."""
    if meters < 1:
        # Translators: a ground sample distance in centimeters, such as "5 cm".
        return _("{value} cm").format(value=number(max(1, round(meters * 100))))
    digits = 0 if float(meters).is_integer() or meters >= 10 else 1
    # Translators: a ground sample distance in meters, such as "10 m".
    return _("{value} m").format(value=decimal(meters, digits))


def row_detail(entry: ListedItem) -> str:
    """Return the second line of an item row: its dates and its gsd, when known."""
    parts = [period_label(entry.start, entry.end)]
    if entry.gsd is not None:
        parts.append(gsd_label(entry.gsd))
    return ", ".join(part for part in parts if part)


def count_text(found: ItemList) -> str:
    """Return how many items a filter keeps, of all items."""
    # Translators: {n} files pass the filter, of {total} in the collection.
    return _("{n} of {total}").format(n=number(found.matching), total=number(found.total))


def limit_note(found: ItemList) -> str:
    """Return why the item list is not complete, or "" when it is."""
    notes = []
    if found.capped:
        notes.append(_("The list shows the newest {n}.").format(n=number(len(found.items))))
    if found.stopped_after is not None:
        notes.append(
            count(
                "The plugin stopped after {n} document. The collection can hold more items.",
                "The plugin stopped after {n} documents. The collection can hold more items.",
                found.stopped_after,
            )
        )
    return " ".join(notes)
