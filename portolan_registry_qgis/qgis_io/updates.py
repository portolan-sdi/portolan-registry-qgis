"""Compare a download folder with the catalog, and download what changed."""

from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from functools import partial
from itertools import groupby
from typing import TYPE_CHECKING

from portolan_registry_qgis.core import download, manifest
from portolan_registry_qgis.core.i18n import _
from portolan_registry_qgis.core.loadable import parquet_to_clip, split_plan
from portolan_registry_qgis.core.manifest import Status
from portolan_registry_qgis.core.scope import Wanted, clip_wkt
from portolan_registry_qgis.core.stac import StacError, read_fetched, with_schemes
from portolan_registry_qgis.qgis_io import clipped, parquet_layer
from portolan_registry_qgis.qgis_io.downloader import (
    DownloadReport,
    download_files,
    record_report,
    target_path,
)
from portolan_registry_qgis.qgis_io.network import fetch_document

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from concurrent.futures import Executor
    from pathlib import Path

    from qgis.core import QgsCoordinateTransformContext

    from portolan_registry_qgis.core.download import PlannedFile
    from portolan_registry_qgis.core.manifest import Manifest, Record, Request
    from portolan_registry_qgis.core.parquet_query import Watch
    from portolan_registry_qgis.core.query import Query
    from portolan_registry_qgis.core.stac import Asset

# What Update downloads.
STALE = (Status.CHANGED, Status.NEW, Status.MISSING)
_fetch = partial(fetch_document, refresh=True)


@dataclass(frozen=True)
class Row:
    """One file of a download folder, and how it compares with the catalog."""

    path: str
    status: Status
    request: Request
    planned: PlannedFile | None = None
    record: Record | None = None
    # The GeoParquet file that a new clipped GeoPackage comes from.
    asset: Asset | None = None
    # The local file is not the one that the plugin wrote.
    edited: bool = False

    @property
    def size(self) -> int | None:
        """Return the size that the catalog gives, or None."""
        return self.planned.size if self.planned is not None else None


@dataclass(frozen=True)
class Check:
    """The files of a folder, and the parts of the catalog that could not be read."""

    rows: tuple[Row, ...]
    failures: tuple[tuple[str, str], ...] = ()

    def stale(self) -> list[Row]:
        """Return the files that Update downloads."""
        return [row for row in self.rows if row.status in STALE]


@dataclass(frozen=True)
class _Listing:
    """What the catalog lists for a request now."""

    files: list[PlannedFile]
    clip: dict[str, Asset]
    failures: list[tuple[str, str]]
    complete: bool


def check(
    folder: Path, known: Manifest, cancelled: Callable[[], bool], executor: Executor
) -> Check:
    """Compare ``folder`` with the catalog. It opens no local file but the record."""
    rows: dict[str, Row] = {}
    failures: list[tuple[str, str]] = []

    def exists(path: str) -> bool:
        return (folder / path).exists()

    for request in known.requests.values():
        if request.selected is None:
            listing = _list_all(request, known, cancelled, executor)
        else:
            listing = _list_selected(request, cancelled)
        failures += listing.failures
        found = manifest.compare(known, request, listing.files, exists, complete=listing.complete)
        for path, (status, planned) in found.items():
            record = known.files.get(path)
            local = folder / path
            edited = record.edited(local) if record is not None else local.exists()
            rows[path] = Row(path, status, request, planned, record, listing.clip.get(path), edited)
    return Check(tuple(rows[path] for path in sorted(rows)), tuple(failures))


def _list_all(
    request: Request, known: Manifest, cancelled: Callable[[], bool], executor: Executor
) -> _Listing:
    """List everything below the start of ``request``, as the download did."""
    try:
        document = read_fetched(_fetch(request.start), request.start)
    except (OSError, ValueError, StacError) as error:
        return _Listing([], {}, [(request.start, str(error))], complete=False)
    document = with_schemes(document, request.schemes)

    def is_whole(asset: Asset) -> bool:
        record = known.files.get(download.local_path(asset.href, request.root))
        return record is not None and record.request == request.id

    # A file that this request took whole stays whole, whatever its kind.
    clip = [
        asset
        for asset in parquet_to_clip(document, request.scope, request.queried)
        if not is_whole(asset)
    ]
    how = download.Walk(
        cancelled=cancelled,
        executor=executor,
        list_glob=clipped.glob_lister(clip),
        schemes=request.schemes,
    )
    wanted = Wanted(request.scope, request.dates)
    plan = download.plan(_fetch, request.start, request.root, how, wanted)
    files = split_plan(plan, clip).files
    copies: dict[str, Asset] = {}
    for asset in clip:
        path = download.clipped_path(asset.glob or asset.href, request.root)
        copies.setdefault(path, asset)
        files.append(replace(download.planned_asset(asset, request.root), path=path))
    failures = [*plan.failures, *plan.unlisted]
    complete = not (failures or plan.truncated or cancelled())
    # The download keeps the first of the files that share a local path.
    files, _clashes = download.split_collisions(files)
    return _Listing(files, copies, failures, complete=complete)


def _list_selected(request: Request, cancelled: Callable[[], bool]) -> _Listing:
    """Describe the files that the user selected, from the documents that hold them."""
    chosen = set(request.selected or ())
    files: list[PlannedFile] = []
    failures: list[tuple[str, str]] = []
    for href in request.documents or (request.start,):
        if cancelled():
            break
        try:
            document = with_schemes(read_fetched(_fetch(href), href), request.schemes)
        except (OSError, ValueError, StacError) as error:
            failures.append((href, str(error)))
            continue
        files += [f for f in download.files_of(document, request.root) if f.url in chosen]
        for asset in document.assets:
            if asset.glob in chosen:
                listed, reason = download.partition_files(
                    asset, request.root, clipped.glob_lister()
                )
                files += listed
                failures += [(str(asset.glob), reason)] if reason else []
    return _Listing(files, {}, failures, complete=False)


def saved_copies(rows: list[Row]) -> dict[str, parquet_layer.SavedCopy]:
    """Return how to write each clipped GeoPackage in ``rows`` again, by its path."""
    return {
        row.path: parquet_layer.SavedCopy(**row.record.clip)
        for row in rows
        if row.record is not None and row.record.clip is not None
    }


def update(
    folder: Path,
    rows: list[Row],
    queries: Mapping[str, Query],
    context: QgsCoordinateTransformContext,
    watch: Watch,
) -> DownloadReport:
    """Download ``rows`` into ``folder`` again. An old file stays until the new one is complete.

    ``queries`` holds the query of each path in ``saved_copies``. Call it off the main thread.
    """
    total = DownloadReport()
    saved = saved_copies(rows)
    whole = [row for row in rows if row.path not in saved and row.asset is None]
    for _id, group in groupby(sorted(whole, key=_request_id), key=_request_id):
        members = list(group)
        files = [replace(row.planned, replace=True) for row in members if row.planned is not None]
        report = download_files(folder, files, watch)
        record_report(folder, members[0].request, report)
        total.downloaded += report.downloaded
        total.failed += report.failed
        total.complete += report.complete
        total.cancelled = total.cancelled or report.cancelled
    for row in rows:
        if row.path not in saved and row.asset is None:
            continue
        if total.cancelled or (watch.cancelled is not None and watch.cancelled()):
            total.cancelled = True
            break
        if row.path in saved and row.path not in queries:
            # The user did not let its SQL run.
            continue
        try:
            prepared = _copy(row, saved.get(row.path), queries.get(row.path), context, watch)
            _place(folder, row, prepared)
        except Exception as error:  # noqa: BLE001 - DuckDB raises its own error types
            if parquet_layer.is_interrupt(error):
                total.cancelled = True
                break
            total.failed.append((row.path, str(error)))
        else:
            total.downloaded.append(row.path)
    return total


def _request_id(row: Row) -> str:
    return row.request.id


def _copy(
    row: Row,
    saved: parquet_layer.SavedCopy | None,
    query: Query | None,
    context: QgsCoordinateTransformContext,
    watch: Watch,
) -> parquet_layer.Prepared:
    """Copy the features of one clipped GeoPackage from the source again."""
    if saved is not None and query is not None:
        extension_dir = parquet_layer.extension_directory()
        return parquet_layer.restore(saved, query, extension_dir, watch.cancelled)
    if row.asset is None:
        raise ValueError(_("The catalog does not list {path}").format(path=row.path))
    limits = parquet_layer.Limits(area=clip_wkt(row.request.scope))
    source = row.asset.read_url or row.asset.href
    extension_dir = parquet_layer.extension_directory()
    planned = parquet_layer.plan_uncounted(source, context, limits, extension_dir, watch)
    return parquet_layer.prepare(planned, extension_dir, watch)


def _place(folder: Path, row: Row, prepared: parquet_layer.Prepared) -> None:
    """Move a new copy into the folder, and record it."""
    if row.planned is None:
        parquet_layer.discard_path(prepared.path)
        raise ValueError(_("The catalog does not list {path}").format(path=row.path))
    target = target_path(folder, row.planned)
    clipped.place(prepared, target)
    clip = asdict(parquet_layer.copy_of(prepared))
    clipped.record_copy(folder, target, row.request, row.planned, clip)
