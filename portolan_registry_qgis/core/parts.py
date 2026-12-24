"""Find the collection that holds a sub-catalog, and the items of the sub-catalog in its mirror.

A collection can split its items into sub-catalogs, such as one for each year.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from portolan_registry_qgis.core import mirror as mirrors
from portolan_registry_qgis.core import parquet_query
from portolan_registry_qgis.core.loadable import index_globs
from portolan_registry_qgis.core.stac import parent_href, read_fetched

if TYPE_CHECKING:
    from collections.abc import Callable
    from concurrent.futures import Executor

    from portolan_registry_qgis.core.download import FetchJson
    from portolan_registry_qgis.core.stac import Document

# The most parents that a search for the collection reads.
MAX_PARENTS = 8
# The largest mirror, in bytes, that DuckDB downloads in one request.
MAX_WHOLE = 16_000_000


def holding_collection(document: Document, fetch_json: FetchJson) -> Document | None:
    """Return the collection that holds the catalog ``document``, at any depth, or None.

    Raises:
        OSError: A parent cannot be fetched.
        ValueError: A parent is not a STAC document.
    """
    for _step in range(MAX_PARENTS):
        href = parent_href(document)
        if href is None:
            return None
        document = read_fetched(fetch_json(href), href)
        if document.kind == "collection":
            return document
    return None


def linked_items(
    document: Document,
    fetch_json: FetchJson,
    executor: Executor | None = None,
    cancelled: Callable[[], bool] | None = None,
) -> dict[str, str] | None:
    """Map the ID of each item below ``document`` to its URL, from the catalogs alone.

    Return None when two items share a file name, or when the search stops. Raise OSError or
    ValueError when a catalog cannot be read.
    """

    def read(href: str) -> Document | None:
        if cancelled is not None and cancelled():
            return None
        return read_fetched(fetch_json(href), href)

    found: dict[str, str] = {}
    links: set[str] = set()
    seen = {document.href}
    level: list[Document] = [document]
    while level:
        hrefs: list[str] = []
        for catalog in level:
            found.update(mirrors.item_documents(catalog))
            links.update(node.href for node in catalog.children if node.kind == "item")
            hrefs += [node.href for node in catalog.children if node.kind != "item"]
        fresh = [href for href in dict.fromkeys(hrefs) if href not in seen]
        seen.update(fresh)
        reads = list(executor.map(read, fresh) if executor is not None else map(read, fresh))
        level = [catalog for catalog in reads if catalog is not None]
        if len(level) < len(reads):
            return None
    return found if len(found) == len(links) else None


def part_context(
    con: parquet_query.Connection,
    document: Document,
    fetch_json: FetchJson,
    executor: Executor | None = None,
    cancelled: Callable[[], bool] | None = None,
) -> tuple[list[str], mirrors.IndexContext] | None:
    """Return the mirror of the collection that holds ``document``, and the context of its rows.

    Return None when the mirror does not list each item below ``document`` once.
    """
    urls = list(mirrors.mirror_hrefs(document.part_of)) if document.part_of is not None else []
    if not urls:
        return None
    items = linked_items(document, fetch_json, executor, cancelled)
    if not items:
        return None
    context = mirrors.IndexContext(
        items,
        nested=True,
        names=mirrors.band_names(document),
        schemes=document.storage,
        only_items=True,
        whole=_is_small(document.part_of, urls),
        globs=index_globs(document.part_of) if document.part_of is not None else (),
    )
    return (urls, context) if mirrors.lists_once(con, urls, context, cancelled) else None


def _is_small(collection: Document | None, urls: list[str]) -> bool:
    """Return whether ``collection`` declares a size up to ``MAX_WHOLE`` for each of ``urls``."""
    assets = collection.assets if collection is not None else ()
    sizes = {asset.href: asset.size for asset in assets if asset.size is not None}
    return all(url in sizes and sizes[url] <= MAX_WHOLE for url in urls)
