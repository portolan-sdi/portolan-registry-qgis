"""Tests for the lookup of PMTiles archives on the Portolan tile service."""

from __future__ import annotations

import hashlib

import pytest

from portolan_registry_qgis.core import tile_service
from portolan_registry_qgis.core.tile_service import ServedTiles

SERVICE = "https://tiles.test/"
ARCHIVE = "https://data.test/roads.pmtiles"
TILES = "https://tiles.test/vector/cat/roads/abc123/{z}/{x}/{y}.mvt"


def _tilejson(**extra):
    document = {
        "tilejson": "3.0.0",
        "tiles": [TILES],
        "minzoom": 2,
        "maxzoom": 12,
        "bounds": [6.5, 35.5, 18.5, 47.0],
        "vector_layers": [{"id": "roads"}, {"id": "labels"}],
        "portolan:source": ARCHIVE,
    }
    document.update(extra)
    return document


def test_the_shard_is_the_first_byte_of_the_sha256_of_the_url():
    expected = hashlib.sha256(ARCHIVE.encode("utf-8")).hexdigest()[:2]
    assert tile_service.shard_prefix(ARCHIVE) == expected
    assert tile_service.shard_url(SERVICE, ARCHIVE) == f"https://tiles.test/lookup/{expected}.json"


def test_tilejson_url_names_the_tileset():
    assert (
        tile_service.tilejson_url(SERVICE, "cat/roads")
        == "https://tiles.test/vector/cat/roads/tilejson.json"
    )


@pytest.mark.parametrize(
    ("shard", "expected"),
    [
        pytest.param(
            {"by_href": {ARCHIVE: ["cat/roads", "cat/roads-h3"]}}, "cat/roads", id="first"
        ),
        pytest.param({"by_href": {"https://other.test/a.pmtiles": ["x/y"]}}, None, id="absent"),
        pytest.param({"by_href": {ARCHIVE: []}}, None, id="no-ids"),
        pytest.param({"by_href": {ARCHIVE: [3]}}, None, id="not-text"),
        pytest.param({"by_href": []}, None, id="not-a-map"),
        pytest.param(None, None, id="unread"),
    ],
)
def test_tileset_of(shard, expected):
    assert tile_service.tileset_of(shard, ARCHIVE) == expected


def test_served_tiles_reads_a_vector_tilejson():
    assert tile_service.served_tiles(_tilejson(), ARCHIVE) == ServedTiles(
        url=ARCHIVE,
        tiles=TILES,
        min_zoom=2,
        max_zoom=12,
        bounds=(6.5, 35.5, 18.5, 47.0),
        vector_layers=("roads", "labels"),
    )


def test_served_tiles_fills_what_the_tilejson_leaves_out():
    document = _tilejson()
    for key in ("minzoom", "maxzoom", "bounds", "portolan:source"):
        del document[key]
    served = tile_service.served_tiles(document, ARCHIVE)
    assert served is not None
    assert (served.min_zoom, served.max_zoom, served.bounds) == (0, 14, None)


@pytest.mark.parametrize(
    "document",
    [
        pytest.param(
            _tilejson(**{"portolan:source": "https://data.test/other.pmtiles"}), id="other"
        ),
        pytest.param(_tilejson(vector_layers=[]), id="raster"),
        pytest.param(_tilejson(vector_layers={"id": "roads"}), id="layers-not-a-list"),
        pytest.param(_tilejson(vector_layers=[{"description": "no id"}]), id="no-layer-id"),
        pytest.param(_tilejson(tiles=[]), id="no-tiles"),
        pytest.param(_tilejson(tiles="not a list"), id="tiles-not-a-list"),
        pytest.param([], id="not-an-object"),
    ],
)
def test_served_tiles_refuses_what_the_plugin_cannot_draw(document):
    assert tile_service.served_tiles(document, ARCHIVE) is None


@pytest.mark.parametrize(
    "bounds",
    [
        pytest.param([6.5, 35.5, 18.5], id="three-numbers"),
        pytest.param([6.5, 35.5, 18.5, "47"], id="text"),
        pytest.param("6.5,35.5,18.5,47", id="not-a-list"),
        pytest.param([True, 35.5, 18.5, 47.0], id="boolean"),
    ],
)
def test_served_tiles_drops_bounds_it_cannot_read(bounds):
    served = tile_service.served_tiles(_tilejson(bounds=bounds), ARCHIVE)
    assert served is not None
    assert served.bounds is None
