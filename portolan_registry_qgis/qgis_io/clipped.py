"""Download GeoParquet as a GeoPackage of the features in an area, and list the files of a glob."""

from __future__ import annotations

import contextlib
import os
import shutil
from dataclasses import asdict, replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from portolan_registry_qgis.core import download, parquet_query
from portolan_registry_qgis.core.manifest import record_of
from portolan_registry_qgis.core.query import DEFAULT_QUERY
from portolan_registry_qgis.qgis_io import parquet_layer
from portolan_registry_qgis.qgis_io.downloader import part_path, record_download
from portolan_registry_qgis.qgis_io.log import log

if TYPE_CHECKING:
    from pathlib import Path

    from qgis.core import QgsCoordinateTransformContext

    from portolan_registry_qgis.core.download import PlannedFile
    from portolan_registry_qgis.core.manifest import Request
    from portolan_registry_qgis.core.stac import Asset


def glob_lister(clip: list[Asset] | None = None) -> download.ListGlob | None:
    """Return a function that lists the files of a bucket glob with DuckDB, or None without it.

    The function returns no file for a glob in ``clip``, which downloads clipped instead.
    """
    if not parquet_query.duckdb_status()[0]:
        return None
    skip = {asset.read_url for asset in clip or [] if asset.read_url is not None}
    extension_dir = parquet_layer.extension_directory()

    def list_glob(url: str) -> list[str]:
        if url in skip:
            return []
        return parquet_query.list_files(parquet_query.connection(extension_dir), url)

    return list_glob


class TargetError(OSError):
    """The GeoPackage could not go to its place on the disk."""


def clipped_target(folder: Path, asset: Asset, root: str) -> Path:
    """Return where the GeoPackage of ``asset`` goes in ``folder``, for a catalog at ``root``."""
    return folder / download.clipped_path(asset.glob or asset.href, root)


def write_clipped(
    asset: Asset,
    target: Path,
    limits: parquet_layer.Limits,
    context: QgsCoordinateTransformContext,
    watch: parquet_query.Watch,
) -> parquet_layer.Prepared:
    """Write the features of ``asset`` within ``limits`` to ``target``. Safe off the main thread.

    The query of ``limits`` applies to ``limits.queried`` only. A file with
    no geometry column has nothing to clip, so the copy holds every row.
    """
    if asset.href != limits.queried:
        limits = replace(limits, query=DEFAULT_QUERY)
    extension_dir = parquet_layer.extension_directory()
    source = asset.read_url or asset.href
    planned = parquet_layer.plan_uncounted(source, context, limits, extension_dir, watch)
    prepared = parquet_layer.prepare(planned, extension_dir, watch)
    place(prepared, target)
    return prepared


def place(prepared: parquet_layer.Prepared, target: Path) -> None:
    """Move the GeoPackage of ``prepared`` to ``target``. An old file there stays until the end.

    Raises:
        TargetError: The file cannot go there.
    """
    part = part_path(target)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        # The scratch folder can be on another disk, so this can be a slow copy.
        shutil.move(str(prepared.path), str(part))
        os.utime(part)
        part.replace(target)
    except OSError as error:
        raise TargetError(str(error)) from error
    finally:
        with contextlib.suppress(OSError):
            part.unlink()
        parquet_layer.discard_path(prepared.path)


def record_clipped(
    folder: Path, target: Path, request: Request, asset: Asset, prepared: parquet_layer.Prepared
) -> None:
    """Add the GeoPackage at ``target`` to the download record of ``folder``."""
    path = target.relative_to(folder).as_posix()
    planned = replace(download.planned_asset(asset, request.root), path=path)
    record_copy(folder, target, request, planned, asdict(parquet_layer.copy_of(prepared)))


def record_copy(
    folder: Path, target: Path, request: Request, planned: PlannedFile, clip: dict[str, str]
) -> None:
    """Record the GeoPackage at ``target``, which ``clip`` tells how to write again."""
    now = datetime.now(UTC).isoformat(timespec="seconds")
    try:
        record = record_of(planned, request, target, now)
    except OSError as error:
        log(f"{planned.path}: {error}")
        return
    record_download(folder, request, {planned.path: replace(record, clip=clip)})
