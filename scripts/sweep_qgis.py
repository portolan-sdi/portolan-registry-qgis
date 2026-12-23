#!/usr/bin/env python3
"""Add each registered collection's view and load targets as QGIS layers, and report what fails.

Run it with the Python that has PyQGIS. The walk reuses ``sweep_registry``.
"""

from __future__ import annotations

import argparse
import json
import math
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from pathlib import Path
from typing import TYPE_CHECKING, cast

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from qgis.core import (
    QgsApplication,
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsMapRendererParallelJob,
    QgsMapSettings,
    QgsPointXY,
    QgsProject,
    QgsRectangle,
)
from qgis.PyQt.QtCore import QSize
from qgis.PyQt.QtGui import QColor, QImage

from portolan_registry_qgis.core.loadable import pick_targets
from portolan_registry_qgis.core.stac import Document, read_document
from portolan_registry_qgis.core.style import archive_urls
from portolan_registry_qgis.qgis_io import layers
from portolan_registry_qgis.qgis_io.crs import wgs84
from portolan_registry_qgis.qgis_io.network import fetch_bytes, fetch_json
from portolan_registry_qgis.qgis_io.tileserver import Archive, TileServer
from scripts.sweep_registry import Result, Sweep, registry_entries, write_report

if TYPE_CHECKING:
    from qgis.core import QgsMapLayer, QgsVectorTileLayer

    from portolan_registry_qgis.core import registry
    from portolan_registry_qgis.core.stac import Asset

WORLD = 40_075_016.686
MERCATOR = "EPSG:3857"
# The most stored PMTiles bytes that the sweep lets QGIS fetch for one render.
MAX_TILE_BYTES = 100 * 2**20


def collections(entry: registry.CatalogEntry, max_documents: int) -> list[str]:
    """Return the collection URLs of one catalog, walked without QGIS."""
    sweep = Sweep(entry.id, max_documents, None)
    return [doc.href for doc, _raw in sweep.walk(entry.url) if doc.kind == "collection"]


def map_settings(layer: QgsMapLayer, extent: QgsRectangle) -> QgsMapSettings:
    """Return the settings that draw ``layer`` over ``extent`` in Web Mercator at 256 pixels."""
    settings = QgsMapSettings()
    settings.setLayers([layer])
    settings.setDestinationCrs(QgsCoordinateReferenceSystem(MERCATOR))
    settings.setOutputSize(QSize(256, 256))
    settings.setBackgroundColor(QColor(255, 255, 255))
    settings.setExtent(extent)
    return settings


def render(layer: QgsMapLayer, extent: QgsRectangle) -> int:
    """Render ``layer`` over ``extent`` in Web Mercator and count the sampled non-white pixels."""
    job = QgsMapRendererParallelJob(map_settings(layer, extent))
    job.start()
    job.waitForFinished()
    image: QImage = job.renderedImage()
    return sum(
        1
        for x in range(0, 256, 4)
        for y in range(0, 256, 4)
        if image.pixelColor(x, y).name() != "#ffffff"
    )


def fetched_tiles(layer: QgsVectorTileLayer, extent: QgsRectangle) -> list[tuple[int, int, int]]:
    """Return the tiles that QGIS fetches to draw ``layer`` over ``extent``, as (z, x, y)."""
    settings = map_settings(layer, extent)
    visible = settings.visibleExtent()
    matrices = layer.tileMatrixSet()
    scale = matrices.calculateTileScaleForMap(
        settings.scale(),
        settings.destinationCrs(),
        visible,
        settings.outputSize(),
        settings.outputDpi(),
    )
    zoom = matrices.scaleToZoomLevel(scale)
    tiles = matrices.tileMatrix(zoom).tileRangeFromExtent(visible)
    return [
        (zoom, x, y)
        for x in range(tiles.startColumn(), tiles.endColumn() + 1)
        for y in range(tiles.startRow(), tiles.endRow() + 1)
    ]


def oversized(layer: QgsVectorTileLayer, archive: Archive, extent: QgsRectangle) -> str:
    """Describe the tiles for ``extent`` when their stored size exceeds ``MAX_TILE_BYTES``.

    The sizes come from the archive directories, so no tile is fetched.
    Return an empty string when the tiles are within the limit.
    """
    sizes = {tile: archive.reader.tile_length(*tile) for tile in fetched_tiles(layer, extent)}
    total = sum(sizes.values())
    if total <= MAX_TILE_BYTES:
        return ""
    zoom, x, y = max(sizes, key=lambda tile: sizes[tile])
    return f"z{zoom} tiles total {total / 2**20:.0f} MiB, largest z{zoom}/{x}/{y}"


def fit_zoom(bounds: tuple[float, float, float, float]) -> int:
    """Return the zoom at which ``bounds`` fills about one 256-pixel tile."""
    span = max(bounds[2] - bounds[0], bounds[3] - bounds[1], 1e-6)
    return max(0, min(16, int(math.log2(360 / span))))


def view_extent(bounds: tuple[float, float, float, float], zoom: int) -> QgsRectangle:
    """Return the Web Mercator extent of ``bounds``, or one tile around its centre at ``zoom``."""
    transform = QgsCoordinateTransform(
        wgs84(), QgsCoordinateReferenceSystem(MERCATOR), QgsProject.instance()
    )
    south, north = max(bounds[1], -85.0), min(bounds[3], 85.0)
    if zoom <= fit_zoom(bounds):
        low = transform.transform(QgsPointXY(bounds[0], south))
        high = transform.transform(QgsPointXY(bounds[2], north))
        return QgsRectangle(low.x(), low.y(), high.x(), high.y())
    centre = transform.transform(QgsPointXY((bounds[0] + bounds[2]) / 2, (south + north) / 2))
    half = WORLD / 2 ** (zoom + 1)
    return QgsRectangle(centre.x() - half, centre.y() - half, centre.x() + half, centre.y() + half)


class QgisSweep(Sweep):
    """Collect QGIS layer results for one collection."""

    def __init__(self, catalog: str, server: TileServer) -> None:
        super().__init__(catalog, 0, None)
        self.server = server

    def collection(self, url: str) -> None:
        """Read one collection through the plugin's network code and add its targets."""
        holder: dict[str, Document] = {}

        def read() -> str:
            holder["doc"] = read_document(fetch_json(url), url)
            return ""

        self.record(url, "qgis read", read)
        document = holder.get("doc")
        if document is None:
            return
        view, load = pick_targets(document.loadable(), duckdb_ok=True)
        if view is not None and view.format == "pmtiles":
            self.record(url, "qgis pmtiles", lambda: self.pmtiles(document))
        elif view is not None and view.asset is not None:
            self.record(
                url,
                f"qgis view {view.format}",
                lambda: self.asset(cast("Asset", view.asset), document),
            )
        if load is not None and load.asset is not None and load.format != "parquet":
            self.record(
                url,
                f"qgis load {load.format}",
                lambda: self.asset(cast("Asset", load.asset), document),
            )

    def pmtiles(self, document: Document) -> str:
        """Build the PMTiles layers with their styles, and render one tile of each."""
        prepared = layers.prepare_pmtiles(document, archive_urls(document), fetch_bytes)
        try:
            built, warnings = layers.build_pmtiles(self.server, prepared, QImage.fromData)
        except layers.LayerError as error:
            raise ValueError(str(error)) from error
        notes = []
        for layer, part in zip(built, prepared.parts, strict=True):
            if not layer.isValid():
                msg = f"invalid layer {part.title}"
                raise ValueError(msg)
            styles = len(layer.styleManager().styles()) - 1
            if document.styles and styles == 0:
                self.flag(
                    document.href, "qgis style", f"{part.archive.url}: no catalog style applied"
                )
            bounds = part.archive.bounds or (-180.0, -85.0, 180.0, 85.0)
            zoom = max(part.archive.min_zoom, min(part.archive.max_zoom, fit_zoom(bounds)))
            extent = view_extent(bounds, zoom)
            # The sweep reads each archive itself, so a part is never served tiles.
            archive = part.archive
            big = (
                oversized(cast("QgsVectorTileLayer", layer), archive, extent)
                if isinstance(archive, Archive)
                else ""
            )
            if big:
                limit = MAX_TILE_BYTES // 2**20
                message = f"{part.archive.url}: {big}, over the {limit} MiB limit"
                self.flag(document.href, "qgis tile size", message)
            elif render(layer, extent) == 0:
                self.flag(document.href, "qgis blank", f"{part.archive.url} at z{zoom}")
            notes.append(f"{part.title}: {styles} styles")
        for warning in warnings:
            self.flag(document.href, "qgis warning", warning[:300])
        return "; ".join(notes)

    def asset(self, asset: Asset, document: Document) -> str:
        """Open one data asset in place and render its centre."""
        layer = layers.asset_layer(asset)
        if not layer.isValid():
            raise ValueError(layer.error().summary() or "invalid layer")
        bbox = document.bbox or (-180.0, -85.0, 180.0, 85.0)
        zoom = fit_zoom(bbox)
        if render(layer, view_extent(bbox, zoom)) == 0:
            self.flag(document.href, "qgis blank", f"{asset.href} at z{zoom}")
        return str(layer.providerType())


def sweep(entries: list[registry.CatalogEntry], out: Path, max_documents: int) -> None:
    """Sweep each catalog in QGIS, and save its results as soon as it ends.

    A catalog that already has a result file is skipped, so a stopped run resumes.
    """
    app = QgsApplication([], False)
    app.initQgis()
    todo = [entry for entry in entries if not (out / f"{entry.id}.json").exists()]
    with ThreadPoolExecutor(8) as pool:
        walked = list(pool.map(lambda e: collections(e, max_documents), todo))
    server = TileServer()
    try:
        for entry, urls in zip(todo, walked, strict=True):
            found = QgisSweep(entry.id, server)
            for url in urls:
                found.collection(url)
            rows = [asdict(r) for r in found.results]
            (out / f"{entry.id}.json").write_text(json.dumps(rows, indent=1))
            failed = sum(not r.ok for r in found.results)
            print(f"{entry.id}: {len(urls)} collections, {failed} failures", flush=True)
    finally:
        server.stop()
        QgsProject.instance().clear()
        app.exitQgis()


def spawn(entries: list[registry.CatalogEntry], out: Path, jobs: int, max_documents: int) -> None:
    """Sweep the catalogs in ``jobs`` QGIS processes at the same time."""
    groups = [entries[i::jobs] for i in range(jobs)]
    procs = [
        subprocess.Popen(  # noqa: S603 - this script, with catalog ids from the registry
            [
                sys.executable,
                __file__,
                "--out",
                str(out.parent),
                "--max-documents",
                str(max_documents),
                "--catalog-warnings",
                "--only",
                *[entry.id for entry in group],
            ]
        )
        for group in groups
        if group
    ]
    for proc, status in zip(procs, [proc.wait() for proc in procs], strict=True):
        if status:
            raise subprocess.CalledProcessError(status, proc.args)


def main(argv: list[str] | None = None) -> int:
    """Walk the registry, then add each collection's targets in QGIS."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=Path("sweep-qgis"))
    parser.add_argument("--only", nargs="*", default=None, help="catalog ids to sweep")
    parser.add_argument("--max-documents", type=int, default=300)
    parser.add_argument("--jobs", type=int, default=1, help="QGIS processes to run at once")
    parser.add_argument(
        "--shard",
        nargs=2,
        type=int,
        metavar=("INDEX", "COUNT"),
        help="select a 1-based shard of the catalogs sorted by ID",
    )
    parser.add_argument(
        "--catalog-warnings", action="store_true", help="report downstream catalog findings"
    )
    args = parser.parse_args(argv)
    if args.shard is not None:
        index, count = args.shard
        if not 1 <= index <= count:
            parser.error("--shard requires 1 <= INDEX <= COUNT")
    entries = registry_entries(args.only)
    if args.shard is not None:
        index, count = args.shard
        entries = sorted(entries, key=lambda entry: entry.id)[index - 1 :: count]
    catalogs = args.out / "catalogs"
    catalogs.mkdir(parents=True, exist_ok=True)
    if args.jobs > 1:
        spawn(entries, catalogs, args.jobs, args.max_documents)
    else:
        sweep(entries, catalogs, args.max_documents)
    results = [
        Result(**row)
        for path in sorted(catalogs.glob("*.json"))
        for row in json.loads(path.read_text())
    ]
    return write_report(args.out, results, catalog_warnings=args.catalog_warnings)


if __name__ == "__main__":
    sys.exit(main())
