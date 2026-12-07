#!/usr/bin/env python3
"""Time a pan across a remote PMTiles archive through the plugin's tile server.

With ``--service``, the tiles come from the tile service when it serves the archive.
Run it with the Python that has PyQGIS: ``/usr/bin/python3 scripts/bench_tiles.py``.
"""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from portolan_registry_qgis.core.tile_service import ServedTiles
    from portolan_registry_qgis.qgis_io.tileserver import Archive

DEFAULT_URL = (
    "https://data.source.coop/nlebovits/phl-housing-demo/"
    "li_building_footprints/li_building_footprints.pmtiles"
)


def main() -> int:
    """Run the benchmark and print one line per step and a total."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("url", nargs="?", default=DEFAULT_URL, help="PMTiles archive URL")
    parser.add_argument("--baseline", action="store_true", help="use HTTP/1.0 and no caching")
    parser.add_argument("--steps", type=int, default=6, help="screens in one pass")
    parser.add_argument(
        "--service", help="tile service URL, such as https://tiles.portolan-sdi.org"
    )
    parser.add_argument(
        "--start",
        default="-75.20,39.945",
        help="longitude and latitude of the south-west corner of the first screen",
    )
    args = parser.parse_args()

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    # A fresh cache directory, so tiles from an earlier run do not count.
    os.environ["XDG_CACHE_HOME"] = tempfile.mkdtemp(prefix="bench-tiles-")
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

    from qgis.core import QgsApplication

    app = QgsApplication([], False)
    app.initQgis()
    try:
        west, south = (float(part) for part in args.start.split(","))
        _run(args.url, Pan(west, south, args.steps), baseline=args.baseline, service=args.service)
    finally:
        app.exitQgis()
    return 0


@dataclass(frozen=True)
class Pan:
    """The screens of one pass: ``steps`` screens east from ``west`` and ``south``."""

    west: float
    south: float
    steps: int


def _run(url: str, pan: Pan, *, baseline: bool, service: str | None) -> None:
    from qgis.core import (
        QgsCoordinateReferenceSystem,
        QgsCoordinateTransform,
        QgsMapSettings,
        QgsProject,
        QgsRectangle,
    )
    from qgis.PyQt.QtCore import QSize

    from portolan_registry_qgis.qgis_io import layers, network, tileserver

    if baseline:
        tileserver.TileHandler.protocol_version = "HTTP/1.0"
        tileserver.CACHE_CONTROL = "no-store"

    counts = {"reads": 0, "bytes": 0, "connections": 0}
    lock = threading.Lock()
    fetch = network._range
    setup = tileserver.TileHandler.setup

    def counted_fetch(url: str, offset: int, length: int) -> tuple[bytes, bytes]:
        body, cache_control = fetch(url, offset, length)
        with lock:
            counts["reads"] += 1
            counts["bytes"] += len(body)
        return body, cache_control

    def counted_setup(handler: tileserver.TileHandler) -> None:
        with lock:
            counts["connections"] += 1
        setup(handler)

    network._range = counted_fetch
    tileserver.TileHandler.setup = counted_setup  # type: ignore[method-assign,assignment]

    server = tileserver.TileServer()
    source = _source(url, service)
    layer = layers.vector_tile_layer(server, source, "bench")
    merc = QgsCoordinateReferenceSystem("EPSG:3857")
    to_merc = QgsCoordinateTransform(
        QgsCoordinateReferenceSystem("EPSG:4326"), merc, QgsProject.instance()
    )
    if not isinstance(source, tileserver.Archive):
        mode = "service"
    else:
        mode = "baseline" if baseline else "current"
    totals = {1: 0.0, 2: 0.0}
    for sweep in (1, 2):
        for step in range(pan.steps):
            west = pan.west + step * 0.015
            settings = QgsMapSettings()
            settings.setLayers([layer])
            settings.setDestinationCrs(merc)
            settings.setExtent(
                to_merc.transformBoundingBox(
                    QgsRectangle(west, pan.south, west + 0.015, pan.south + 0.01)
                )
            )
            settings.setOutputSize(QSize(1600, 1000))
            for key in counts:
                counts[key] = 0
            took = _render(settings)
            totals[sweep] += took
            print(
                f"{mode} pass {sweep} step {step}: {took:5.2f} s, "
                f"{counts['reads']:2} remote reads, {counts['bytes'] // 1000:5} kB, "
                f"{counts['connections']:2} new loopback connections"
            )
    print(
        f"{mode} first visit: {totals[1]:.2f} s, revisit: {totals[2]:.2f} s, "
        f"total: {totals[1] + totals[2]:.2f} s"
    )
    server.stop()


def _source(url: str, service: str | None) -> Archive | ServedTiles:
    """Return the tiles of ``url`` on ``service``, else the archive, and print the seconds it took."""
    from portolan_registry_qgis.qgis_io import layers, network, tileserver

    tile_service = tileserver.TileService(service) if service else None
    start = time.perf_counter()
    source = layers.tile_source(url, network.fetch_bytes, tile_service)
    print(f"setup: {time.perf_counter() - start:.2f} s")
    return source


def _render(settings: object) -> float:
    """Render one screen and return the seconds it took."""
    from qgis.core import QgsMapRendererParallelJob

    job = QgsMapRendererParallelJob(settings)
    start = time.perf_counter()
    job.start()
    job.waitForFinished()
    return time.perf_counter() - start


if __name__ == "__main__":
    sys.exit(main())
