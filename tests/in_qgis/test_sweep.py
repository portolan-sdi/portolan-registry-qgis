from __future__ import annotations

import re
import subprocess
import sys

import pytest
from qgis.core import QgsVectorTileLayer

from portolan_registry_qgis.core import registry
from portolan_registry_qgis.qgis_io import layers, tileserver
from scripts import sweep_qgis

WORLD = (-180.0, -85.0, 180.0, 85.0)


def test_parallel_sweep_propagates_worker_exit(tmp_path, monkeypatch):
    worker = tmp_path / "worker.py"
    worker.write_text("raise SystemExit(7)\n")
    monkeypatch.setattr(sweep_qgis, "__file__", str(worker))
    entries = registry.parse_registry(
        {
            "type": "Catalog",
            "links": [{"rel": "child", "href": "https://example.test/catalog.json"}],
        }
    )

    with pytest.raises(subprocess.CalledProcessError) as error:
        sweep_qgis.spawn(entries, tmp_path / "catalogs", jobs=2, max_documents=1)

    assert error.value.returncode == 7
    assert error.value.cmd[0] == sys.executable


def test_matrix_shards_cover_each_catalog_once(tmp_path, monkeypatch):
    entries = registry.parse_registry(
        {
            "type": "Catalog",
            "links": [
                {
                    "rel": "child",
                    "portolan_registry:id": name,
                    "href": f"https://example.test/{name}/catalog.json",
                }
                for name in ("echo", "alpha", "delta", "bravo", "charlie")
            ],
        }
    )
    monkeypatch.setattr(sweep_qgis, "registry_entries", lambda _: entries)
    swept = []
    monkeypatch.setattr(
        sweep_qgis, "sweep", lambda batch, *_: swept.append([entry.id for entry in batch])
    )

    for index in range(1, 5):
        assert sweep_qgis.main(["--out", str(tmp_path), "--shard", str(index), "4"]) == 0

    assert swept == [["alpha", "echo"], ["bravo"], ["charlie"], ["delta"]]


def test_fetched_tiles_are_the_tiles_that_qgis_fetches(catalog, server, monkeypatch):
    archive = tileserver.open_archive(f"{catalog['base']}/points.pmtiles")
    layer = layers.vector_tile_layer(server, archive, "points")
    assert archive.bounds is not None
    assert sweep_qgis.oversized(layer, archive, sweep_qgis.view_extent(WORLD, 0)) == ""
    requested: set[tuple[int, int, int]] = set()
    read_tile = tileserver.read_tile

    def logged(served, z, x, y):
        requested.add((z, x, y))
        return read_tile(served, z, x, y)

    monkeypatch.setattr(tileserver, "read_tile", logged)
    for extent in (
        sweep_qgis.view_extent(WORLD, 0),
        sweep_qgis.view_extent(archive.bounds, 0),
    ):
        requested.clear()
        sweep_qgis.render(layer, extent)
        assert set(sweep_qgis.fetched_tiles(layer, extent)) == requested


def test_sweep_reports_an_oversized_tile_instead_of_drawing_it(catalog, server, monkeypatch):
    drawn: list[object] = []

    def render(layer, _extent):
        drawn.append(layer)
        return 1

    monkeypatch.setattr(sweep_qgis, "render", render)
    url = f"{catalog['base']}/points/collection.json"
    within = sweep_qgis.QgisSweep("test", server)
    within.collection(url)
    assert not [r for r in within.results if r.check == "qgis tile size"]
    assert any(isinstance(layer, QgsVectorTileLayer) for layer in drawn)

    drawn.clear()
    monkeypatch.setattr(sweep_qgis, "MAX_TILE_BYTES", 0)
    over = sweep_qgis.QgisSweep("test", server)
    over.collection(url)
    sizes = [r for r in over.results if r.check == "qgis tile size"]
    assert len(sizes) == 1
    assert not sizes[0].ok
    assert re.fullmatch(
        rf"{re.escape(catalog['base'])}/points\.pmtiles: z(\d+) tiles total \d+ MiB, "
        r"largest z\1/\d+/\d+, over the 0 MiB limit",
        sizes[0].detail,
    )
    assert next(r for r in over.results if r.check == "qgis pmtiles").ok
    assert not any(isinstance(layer, QgsVectorTileLayer) for layer in drawn)
