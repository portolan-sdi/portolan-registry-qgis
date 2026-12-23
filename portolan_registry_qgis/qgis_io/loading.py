"""Turn the files of a dataset into layers that keep its credit.

The window, the Browser panel, and the Processing tools build their layers here.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from qgis.PyQt.QtGui import QImage

from portolan_registry_qgis.core.credits import credit_of_items
from portolan_registry_qgis.core.provenance import asset_files, document_files
from portolan_registry_qgis.qgis_io import layers as layer_io
from portolan_registry_qgis.qgis_io import mosaic, parquet_layer
from portolan_registry_qgis.qgis_io.credit import describe_layer

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from qgis.core import QgsCoordinateTransformContext, QgsMapLayer, QgsRasterLayer, QgsVectorLayer

    from portolan_registry_qgis.core import mirror, parquet_query
    from portolan_registry_qgis.core.credits import Credit, Dataset
    from portolan_registry_qgis.core.provenance import SourceFile
    from portolan_registry_qgis.core.stac import Asset
    from portolan_registry_qgis.qgis_io.tileserver import TileServer


@dataclass(frozen=True)
class ParquetSource:
    """The GeoParquet that DuckDB reads for one layer, the layer name, and a record of the files."""

    source: parquet_query.Source
    name: str
    files: tuple[SourceFile, ...]


def split_items(
    files: list[mirror.ItemFile],
) -> tuple[list[mirror.ItemFile], list[mirror.ItemFile]]:
    """Split item files into COGs, with band stacks, and GeoParquet files."""
    return [file for file in files if not file.table], [file for file in files if file.table]


def _sources(files: list[mirror.ItemFile]) -> tuple[SourceFile, ...]:
    """Return the record of each file that a layer of ``files`` reads."""
    return tuple(source for file in files for source in file.sources)


def items_source(files: list[mirror.ItemFile], name: str) -> ParquetSource:
    """Return the GeoParquet ``files`` of many items as the source of one layer named ``name``."""
    return ParquetSource([file.href for file in files], name, _sources(files))


def items_dataset(dataset: Dataset, files: list[mirror.ItemFile]) -> Dataset:
    """Return ``dataset`` with the makers and the licenses of the items of ``files``."""
    return replace(dataset, credit=_items_credit(dataset.credit, files))


def _items_credit(credit: Credit, files: list[mirror.ItemFile]) -> Credit:
    return credit_of_items(credit, (file.terms for file in files))


def tile_layers(
    server: TileServer,
    prepared: layer_io.PreparedTiles,
    dataset: Dataset,
    listed: tuple[Asset, ...] = (),
    context: QgsCoordinateTransformContext | None = None,
) -> tuple[list[QgsMapLayer], list[str]]:
    """Return the styled layers of the PMTiles in ``prepared``, and the style warnings.

    ``listed`` holds the assets of the archives that belong to items. Off the
    main thread, give the transform ``context``.
    """
    by_item = {asset.href: asset for asset in listed}

    def describe(layer: QgsMapLayer, url: str) -> None:
        known = by_item.get(url)
        files = asset_files(known) if known else document_files(dataset.document, [url])
        describe_layer(layer, dataset.credit, files)

    return layer_io.build_pmtiles(server, prepared, QImage.fromData, describe, context)


def file_layer(
    dataset: Dataset,
    asset: Asset,
    name: str | None = None,
    header: Callable[[str], bytes] = layer_io.csv_header,
) -> QgsMapLayer:
    """Open ``asset`` of ``dataset`` whole, read in place over HTTP.

    ``header`` reads the first bytes of a CSV.
    """
    layer = layer_io.asset_layer(asset, name, header=header)
    describe_layer(layer, dataset.credit, asset_files(asset))
    return layer


def copy_layer(
    credit: Credit, read_from: ParquetSource, prepared: parquet_layer.Prepared
) -> tuple[QgsVectorLayer, int]:
    """Open the GeoPackage that DuckDB wrote from ``read_from``.

    Return the layer and the count of features whose geometry type did not fit.
    """
    layer, refused = parquet_layer.build(prepared, read_from.name)
    describe_layer(layer, credit, read_from.files)
    return layer, refused


def mosaic_layer(
    credit: Credit, files: list[mirror.ItemFile], path: Path, name: str, clip: str | None
) -> QgsRasterLayer:
    """Open the VRT at ``path`` that ``mosaic.write_vrt`` wrote over ``files``."""
    layer = mosaic.open_mosaic(path, [file.href for file in files], name, clip)
    describe_layer(layer, _items_credit(credit, files), _sources(files))
    return layer
