"""Find the items of a document in an area: from its index of items with DuckDB, else by a walk."""

from __future__ import annotations

from typing import TYPE_CHECKING

from portolan_registry_qgis.core import items as entries
from portolan_registry_qgis.core import mirror as mirrors
from portolan_registry_qgis.core import parquet_query
from portolan_registry_qgis.core.download import Walk, walk
from portolan_registry_qgis.core.i18n import _, ngettext, number
from portolan_registry_qgis.core.items import ItemList
from portolan_registry_qgis.core.loadable import index_globs
from portolan_registry_qgis.core.parts import part_context
from portolan_registry_qgis.core.scope import Everything
from portolan_registry_qgis.qgis_io import parquet_layer
from portolan_registry_qgis.qgis_io.log import log

if TYPE_CHECKING:
    from collections.abc import Callable
    from concurrent.futures import Executor

    from portolan_registry_qgis.core.download import FetchJson
    from portolan_registry_qgis.core.scope import Wanted
    from portolan_registry_qgis.core.stac import Document

# The most documents a walk for the item list reads.
MAX_WALKED = 5000


def find_items(
    document: Document,
    wanted: Wanted,
    fetch_json: FetchJson,
    executor: Executor | None = None,
    cancelled: Callable[[], bool] | None = None,
) -> ItemList:
    """Return the ``wanted`` items below ``document``, newest first, and the counts.

    The stac-geoparquet files of items answer through DuckDB when they can, for a sub-catalog
    those of its collection. Else the function reads the item documents. Safe off the main thread.
    """
    urls = list(mirrors.mirror_hrefs(document))
    context = mirrors.index_context(document)
    part = not urls
    if document.part_of is not None and part:
        urls = list(mirrors.mirror_hrefs(document.part_of))
    if urls and parquet_query.duckdb_status()[0]:
        import duckdb

        try:
            con = parquet_query.connection(parquet_layer.extension_directory())
            found = part_context(con, document, fetch_json, executor, cancelled) if part else None
            if found is not None:
                urls, context = found
            if found is not None or not part:
                listed = _indexed(con, urls, wanted, cancelled, context)
                # Only the walk knows whether a GeoParquet file is an index of more items.
                if not part or all(entry.file.format != "parquet" for entry in listed.items):
                    return listed
        except (duckdb.Error, OSError, ValueError) as error:
            if cancelled is not None and cancelled():
                return ItemList((), 0, 0)
            log(
                _("Could not read {url}, so the plugin reads each item: {error}").format(
                    url=urls[0], error=error
                )
            )
    return _walked(document, wanted, fetch_json, executor, cancelled)


def _indexed(
    con: parquet_query.Connection,
    urls: list[str],
    wanted: Wanted,
    cancelled: Callable[[], bool] | None,
    context: mirrors.IndexContext,
) -> ItemList:
    """Return the ``wanted`` items that the index files at ``urls`` list, in three queries."""
    ids = context.ids
    plan = parquet_query.read_plan(con, urls[0], cancelled)
    listed_sql, listed_params = entries.list_query(plan, wanted, ids)
    filtered = not isinstance(wanted.scope, Everything) or (
        wanted.dates is not None and wanted.dates.active
    )
    with parquet_query.cursor(con, cancelled) as cursor:
        if context.whole:
            parquet_query.read_whole_files(cursor)
        if ids is None:
            total = _count(cursor.execute(entries.TOTAL_QUERY, [urls]).fetchone())
        else:
            total = len(ids)
        matching = total
        if filtered:
            counted_sql, counted_params = entries.count_query(plan, wanted, ids)
            matching = _count(cursor.execute(counted_sql, [urls, *counted_params]).fetchone())
        rows = cursor.execute(listed_sql, [urls, *listed_params]).fetchall()
    found: dict[str, entries.ListedItem] = {}
    for *row, source in rows:
        entry = entries.listed_item(tuple(row), source, context)
        if entry is not None:
            found.setdefault(entry.file.href, entry)
    # A row without a file to add leaves the count of matches.
    skipped = len(rows) - len(found)
    return ItemList(tuple(found.values()), max(len(found), matching - skipped), total)


def _count(row: tuple[object, ...] | None) -> int:
    """Return the number in a ``count(*)`` row."""
    value = row[0] if row else 0
    return value if isinstance(value, int) else 0


def _walked(
    document: Document,
    wanted: Wanted,
    fetch_json: FetchJson,
    executor: Executor | None,
    cancelled: Callable[[], bool] | None,
) -> ItemList:
    """Return the ``wanted`` items from a read of every item document below ``document``."""
    failures: list[tuple[str, str]] = []
    globs = dict.fromkeys(index_globs(document.part_of) if document.part_of is not None else ())
    kept: list[entries.ListedItem] = []
    total = reads = 0
    how = Walk(MAX_WALKED, cancelled, executor, schemes=document.storage)
    for read in walk(fetch_json, document.href, failures, how):
        reads += 1
        globs.update(dict.fromkeys(index_globs(read)))
        if read.kind != "item":
            continue
        total += 1
        entry = entries.item_entry(read, globs)
        if entry is not None and entries.is_wanted(entry, wanted):
            kept.append(entry)
    if failures:
        log(
            ngettext(
                "Could not read {n} document below {start}, first {first}",
                "Could not read {n} documents below {start}, first {first}",
                len(failures),
            ).format(n=number(len(failures)), start=document.href, first=failures[0][0])
        )
    listed = entries.newest_first(kept)
    # A walk that read MAX_WALKED documents stopped at its limit.
    walked = reads + len(failures)
    stopped = walked if walked >= MAX_WALKED else None
    return ItemList(listed[: entries.MAX_LISTED], len(listed), total, stopped)
