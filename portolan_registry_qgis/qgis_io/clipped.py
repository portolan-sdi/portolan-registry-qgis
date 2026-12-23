"""Download GeoParquet as a GeoPackage of the features in an area, and list the files of a glob."""

from __future__ import annotations

import shutil
from dataclasses import replace
from typing import TYPE_CHECKING

from portolan_registry_qgis.core import download, parquet_query
from portolan_registry_qgis.core.query import DEFAULT_QUERY
from portolan_registry_qgis.qgis_io import parquet_layer

if TYPE_CHECKING:
    from pathlib import Path

    from qgis.core import QgsCoordinateTransformContext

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
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(prepared.path), str(target))
    except OSError as error:
        raise TargetError(str(error)) from error
    finally:
        parquet_layer.discard_path(prepared.path)
    return prepared
