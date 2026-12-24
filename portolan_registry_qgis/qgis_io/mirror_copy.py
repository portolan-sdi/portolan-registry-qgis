"""Keep a local copy of each small stac-geoparquet mirror for the session.

A query of a mirror over HTTP takes hundreds of range requests, because each item has many
nested fields. One download, and queries of the copy, take a fraction of that time.
"""

from __future__ import annotations

import threading
from typing import TYPE_CHECKING

from portolan_registry_qgis.core import mirror as mirrors
from portolan_registry_qgis.core.i18n import _
from portolan_registry_qgis.core.parts import linked_items, part_context
from portolan_registry_qgis.qgis_io import parquet_layer
from portolan_registry_qgis.qgis_io.log import log
from portolan_registry_qgis.qgis_io.network import fetch_bytes

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from concurrent.futures import Executor
    from pathlib import Path

    from portolan_registry_qgis.core.download import FetchJson
    from portolan_registry_qgis.core.parquet_query import Connection
    from portolan_registry_qgis.core.stac import Document

    # What changes when the publisher writes a new mirror: its checksum, size, and update time.
    Version = tuple[str | None, int | None, str | None]

# The largest mirror, in bytes, that the plugin copies.
MAX_COPY = 16_000_000
# The bytes at the start and at the end of each Parquet file.
_MAGIC = b"PAR1"

_lock = threading.Lock()
# One lock for each URL, so two searches share one download.
_downloads: dict[str, threading.Lock] = {}
_copies: dict[str, tuple[Version, Path]] = {}
# Every copy of the session, with those that a new version replaced.
_paths: list[Path] = []
# The item links below each sub-catalog, with the versions of the mirrors that list them.
_links: dict[str, tuple[tuple[Version, ...], Mapping[str, str]]] = {}


def _versions(document: Document | None) -> dict[str, Version]:
    """Return the version of each asset of ``document`` that is small enough to copy."""
    return {
        asset.href: (asset.checksum, asset.size, asset.updated)
        for asset in (document.assets if document is not None else ())
        if asset.size is not None and asset.size <= MAX_COPY
    }


def local_copies(
    document: Document | None, urls: list[str], cancelled: Callable[[], bool] | None = None
) -> dict[str, str]:
    """Map each of ``urls`` that ``document`` declares as a small asset to the path of its copy.

    A file that cannot be copied stays out, so DuckDB reads it over HTTP.
    """
    versions = _versions(document)
    found = {}
    for url in urls:
        if cancelled is not None and cancelled():
            break
        if url in versions:
            try:
                found[url] = _copy(url, versions[url]).as_posix()
            except OSError as error:
                log(_("Could not read {url}: {error}").format(url=url, error=error))
    return found


def _copy(url: str, version: Version) -> Path:
    """Return the copy of ``url``. Download it when the session has no copy of ``version``."""
    with _lock:
        download = _downloads.setdefault(url, threading.Lock())
    with download:
        kept = _copies.get(url)
        if kept is not None and kept[0] == version and kept[1].is_file():
            return kept[1]
        # The HTTP cache of QGIS can hold an older version.
        body = fetch_bytes(url, refresh=True)
        if not (body.startswith(_MAGIC) and body.endswith(_MAGIC)):
            raise OSError(_("The file is not a Parquet file"))
        path = parquet_layer.new_path(".parquet")
        try:
            path.write_bytes(body)
        except OSError:
            parquet_layer.discard_path(path)
            raise
        # A search can still read an older copy, so the older copy stays until ``clear``.
        with _lock:
            _paths.append(path)
            _copies[url] = (version, path)
        return path


def part_rows(
    con: Connection,
    document: Document,
    fetch_json: FetchJson,
    executor: Executor | None = None,
    cancelled: Callable[[], bool] | None = None,
) -> tuple[list[str], mirrors.IndexContext] | None:
    """Return the mirror of the collection that holds ``document``, and the context of its rows.

    Return None when the mirror does not list each item below ``document`` once.
    """
    collection = document.part_of
    urls = list(mirrors.mirror_hrefs(collection)) if collection is not None else []
    if not urls:
        return None
    # The mirror downloads while the catalogs give their item links.
    download = (
        executor.submit(local_copies, collection, urls, cancelled) if executor is not None else None
    )
    items = _item_links(document, urls, fetch_json, executor, cancelled)
    if not items:
        return None
    if download is not None:
        copies = download.result()
    else:
        copies = local_copies(collection, urls, cancelled)
    context = part_context(document, items, copies)
    if not mirrors.lists_once(con, urls, context, cancelled):
        return None
    return urls, context


def _item_links(
    document: Document,
    urls: list[str],
    fetch_json: FetchJson,
    executor: Executor | None,
    cancelled: Callable[[], bool] | None,
) -> Mapping[str, str] | None:
    """Return ``linked_items`` of ``document``, kept until one of the mirrors ``urls`` changes."""
    known = _versions(document.part_of)
    versions = tuple(known[url] for url in urls if url in known)
    kept = _links.get(document.href)
    if kept is not None and kept[0] == versions:
        return kept[1]
    items = linked_items(document, fetch_json, executor, cancelled)
    if items and len(versions) == len(urls):
        _links[document.href] = (versions, items)
    return items


def clear() -> None:
    """Forget the copies and delete their files. The plugin calls this on unload."""
    with _lock:
        paths = list(_paths)
        _paths.clear()
        _copies.clear()
        _links.clear()
    for path in paths:
        parquet_layer.discard_path(path)
