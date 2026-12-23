"""STAC document reading.

Tree, bbox, and format cases are ported from GeoLibre's
tests/stac-api.test.ts (MIT). The ANNCSU fixtures are real documents from a
registered catalog, saved on 2026-10-07.
"""

from __future__ import annotations

import json
import math
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from portolan_registry_qgis.core import stac
from portolan_registry_qgis.core.stac import (
    Column,
    Fetched,
    Grid,
    Loadable,
    StacError,
    asset_format,
    collection_bbox,
    horizontal_bbox,
    int_or_none,
    is_image,
    is_tabular,
    links_of,
    read_document,
    read_fetched,
    str_or_none,
)
from tests.stac_builders import make_catalog, make_collection, make_item

FIXTURES = Path(__file__).parent.parent / "fixtures" / "anncsu"
ANNCSU = "https://pub-1e760dc850cb4a5aa5f8afb77713f8cd.r2.dev"


def load(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def test_children_are_named_and_classified():
    children = [
        "./100%_coverage/catalog.json",
        "./UPPER/CATALOG.JSON",
        "./quads/",
        "/standalone.json",
        "javascript:alert(1)",
    ]
    other_links = [
        {"rel": "self", "href": "./catalog.json"},
        {"rel": "root", "href": "./catalog.json"},
        {"rel": "parent", "href": "../catalog.json"},
        {"rel": "child", "href": "./maps/collection.json", "title": "Geologic Maps"},
    ]
    document = read_document(
        make_catalog("warehouse", children, other_links),
        "https://example.com/stac/catalog.json",
    )
    assert [(n.title, n.kind) for n in document.children] == [
        ("Geologic Maps", "collection"),
        ("100%_coverage", "catalog"),
        ("UPPER", "catalog"),
        ("quads", "catalog"),
        ("standalone", "catalog"),
    ]


def test_items_are_children_too():
    document = read_document(
        {
            "type": "Catalog",
            "id": "scenes",
            "links": [
                {"rel": "item", "href": "./a.json"},
                {"rel": "item", "href": "./b.json", "title": "B"},
                {"rel": "self", "href": "./scenes.json"},
            ],
        },
        "https://example.com/stac/scenes.json",
    )
    assert [(n.title, n.kind) for n in document.children] == [("stac", "item"), ("B", "item")]
    assert document.children[0].href == "https://example.com/stac/a.json"


@pytest.mark.parametrize(
    ("href", "kind"),
    [
        ("./a/collection.json?version=2", "collection"),
        ("./b/collection.json#section", "collection"),
        ("./c/COLLECTION.JSON", "collection"),
        ("./d/catalog.json", "catalog"),
    ],
)
def test_collection_links_however_written(href, kind):
    document = read_document(make_catalog("x", [href]), "https://example.com/stac/catalog.json")
    assert document.children[0].kind == kind


@pytest.mark.parametrize(
    ("value", "message"),
    [
        (None, "did not return a STAC document"),
        ([1, 2], "did not return a STAC document"),
        ("text", "did not return a STAC document"),
        ({"type": "FeatureCollection"}, "Not a STAC catalog, collection, or item"),
        ({}, "Not a STAC catalog, collection, or item"),
    ],
)
def test_non_stac_documents_are_refused(value, message):
    with pytest.raises(StacError, match=message):
        read_document(value, "https://example.com/x.json")


@pytest.mark.parametrize(
    ("extent", "bbox"),
    [
        ({"spatial": {"bbox": [[-114, 37, -109, 42]]}}, (-114, 37, -109, 42)),
        ({"spatial": {"bbox": [[-114, 37, 0, -109, 42, 2000]]}}, (-114, 37, -109, 42)),
        ({"spatial": {"bbox": []}}, None),
        ({"spatial": {"bbox": [["west", "south", "east", "north"]]}}, None),
        ({"spatial": {"bbox": [[-114, 37]]}}, None),
        ({"spatial": {"bbox": [[-114, 37, 0, -109, 42]]}}, None),
        ({"spatial": {"bbox": [[-114, 37, math.inf, 42]]}}, None),
        # JSON reads an integer of any size, and a float cannot hold this one.
        ({"spatial": {"bbox": [[-114, 37, 10**400, 42]]}}, None),
        ({"spatial": {"bbox": [[True, 37, 0, 42]]}}, None),
        ({"temporal": {"interval": [["2024-01-01T00:00:00Z", None]]}}, None),
        ("everywhere", None),
    ],
)
def test_collection_extent(extent, bbox):
    assert collection_bbox({"extent": extent}) == bbox
    document = read_document(
        make_collection("c", extent=extent), "https://example.com/c/collection.json"
    )
    assert document.bbox == bbox


def test_item_bbox_drops_elevation():
    assert horizontal_bbox([1, 2, 10, 3, 4, 20]) == (1, 2, 3, 4)
    document = read_document(make_item("i", [1, 2, 10, 3, 4, 20]), "https://example.com/i.json")
    assert document.kind == "item"
    assert document.bbox == (1, 2, 3, 4)


@pytest.mark.parametrize(
    ("href", "media", "expected"),
    [
        ("https://example.com/a.pmtiles", "application/vnd.pmtiles", "pmtiles"),
        ("https://example.com/a.PMTILES", None, "pmtiles"),
        ("https://example.com/a.pmtiles?token=1", None, "pmtiles"),
        ("https://example.com/tiles?id=7&f=pmtiles", None, None),
        ("https://example.com/a.tif", "image/tiff; application=geotiff", "cog"),
        ("https://example.com/a.TIF?download=1", None, "cog"),
        ("https://example.com/a.json", "application/geo+json", "geojson"),
        ("https://example.com/data.bin", None, None),
        ("https://example.com/data.bin", "application/vnd.apache.parquet", "parquet"),
        ("https://example.com/data.parquet", None, "parquet"),
        ("https://example.com/geotiff/a.pmtiles", None, "pmtiles"),
        # A declared media type wins over the extension.
        ("https://example.com/a.pmtiles", "application/geo+json", "geojson"),
        ("https://example.com/a.geojson", "application/vnd.pmtiles", "pmtiles"),
        ("https://example.com/a.fgb", None, "flatgeobuf"),
        ("https://example.com/a.copc.laz", "application/vnd.laszip+copc", "copc"),
        ("https://example.com/a.csv", None, "csv"),
        ("https://example.com/a.CSV?raw=1", None, "csv"),
        ("https://example.com/export", "text/csv; charset=utf-8", "csv"),
        ("https://example.com/a.csv", "application/vnd.apache.parquet", "parquet"),
        ("https://example.com/a.csv.zip", None, None),
        # Unresolved object-store URIs are named by no reader.
        ("abfs://us-census/2020/x.parquet", "application/x-parquet", None),
    ],
)
def test_asset_format(href, media, expected):
    assert asset_format(href, media) == expected


def test_links_of_skips_malformed_entries():
    links = links_of(
        [None, {"rel": 1, "href": "x"}, {"rel": "a"}, {"rel": "b", "href": "./b", "title": 3}],
        "https://example.com/c/",
    )
    assert [(link.rel, link.href, link.title) for link in links] == [
        ("b", "https://example.com/c/b", None)
    ]
    assert links_of("nope", "https://example.com/") == ()


def test_real_portolan_collection():
    href = f"{ANNCSU}/indirizzi/collection.json"
    document = read_document(load("indirizzi/collection.json"), href)
    assert document.kind == "collection"
    assert document.id == "indirizzi"
    assert document.license == "CC-BY-4.0"
    assert document.bbox == (6.7003259, 35.5017421, 18.660009, 47.0805336)
    (tiles,) = document.pmtiles
    assert tiles.href == f"{ANNCSU}/anncsu-indirizzi.pmtiles"
    assert tiles.layers == ("addresses",)
    style = document.default_style
    assert style is not None
    assert (style.key, style.href) == (
        "style-indirizzi",
        f"{ANNCSU}/indirizzi/styles/indirizzi.json",
    )
    assert [a.key for a in document.data_assets] == ["data", "visual"]
    data = document.data_assets[0]
    assert data.format == "parquet"
    assert data.size == 1059267903
    assert data.checksum is not None
    assert data.checksum.startswith("1220")
    assert document.children == ()


def test_real_portolan_catalog():
    document = read_document(load("catalog.json"), f"{ANNCSU}/catalog.json")
    assert document.kind == "catalog"
    assert [n.href for n in document.children] == [
        f"{ANNCSU}/indirizzi/collection.json",
        f"{ANNCSU}/indirizzi-h3/collection.json",
        f"{ANNCSU}/rilasci/collection.json",
    ]
    assert all(n.kind == "collection" for n in document.children)


def _with_styles(*roles):
    assets = {
        f"style-{i}": {"href": f"./styles/{i}.json", "roles": list(r)} for i, r in enumerate(roles)
    }
    return read_document(
        make_collection("c", assets=assets), "https://example.com/c/collection.json"
    )


def test_default_style_selection():
    assert _with_styles(["style"], ["style", "default"]).default_style.key == "style-1"
    assert _with_styles(["style"]).default_style.key == "style-0"
    # Two styles and no default marker: nothing to pick for the user.
    assert _with_styles(["style"], ["style"]).default_style is None
    assert _with_styles().default_style is None


def test_assets_resolve_storage_options():
    document = read_document(
        make_item(
            "i",
            properties={"table:storage_options": {"account_name": "acct"}},
            assets={
                "a": {"href": "abfs://box/a.parquet"},
                "b": {
                    "href": "abfs://box/b.parquet",
                    "table:storage_options": {"account_name": "x"},
                },
                "bad": {"title": "no href"},
                "list": ["not", "a", "dict"],
            },
        ),
        "https://example.com/i.json",
    )
    assert [(a.key, a.href, a.format) for a in document.assets] == [
        ("a", "https://acct.blob.core.windows.net/box/a.parquet", "parquet"),
        ("b", "https://x.blob.core.windows.net/box/b.parquet", "parquet"),
    ]


# Zoning Descriptions in the Philadelphia catalog: a lookup table that a
# spatial catalog publishes as plain Parquet.
_TABLE_COLUMNS = [
    {"name": "objectid", "type": "int32"},
    {"name": "new_code", "type": "string"},
    {"name": "code_description", "type": "string"},
]


@pytest.mark.parametrize(
    ("columns", "tabular"),
    [
        (_TABLE_COLUMNS, True),
        ([*_TABLE_COLUMNS, {"name": "geometry", "type": "binary"}], False),
        ([{"name": "id"}, {"name": "geom"}], False),
        ([{"name": "id"}, {"name": "footprint", "type": "geometry"}], False),
        ([{"name": "id"}, {"name": "where", "type": "MultiPolygon"}], False),
        ([{"name": "id"}, {"name": "raw", "type": "WKB"}], False),
        ([], False),
        (None, False),
        ("not a list", False),
        (["not a dict"], True),
    ],
)
def test_is_tabular(columns, tabular):
    assert is_tabular(columns) is tabular


def test_parquet_without_a_geometry_column_is_tabular():
    def collection(columns, asset_columns=None):
        asset = {"href": "data.parquet", "type": "application/vnd.apache.parquet"}
        if asset_columns is not None:
            asset["table:columns"] = asset_columns
        raw = make_collection("c", assets={"data": asset, "csv": {"href": "data.csv"}})
        if columns is not None:
            raw["table:columns"] = columns
        return read_document(raw, "https://example.com/c/collection.json")

    def flags(document):
        return {asset.key: asset.tabular for asset in document.assets}

    assert flags(collection(_TABLE_COLUMNS)) == {"data": True, "csv": False}
    spatial = [*_TABLE_COLUMNS, {"name": "geometry", "type": "binary"}]
    assert flags(collection(spatial)) == {"data": False, "csv": False}
    # Without columns, nothing says the file is a table, so it stays GeoParquet.
    assert flags(collection(None)) == {"data": False, "csv": False}
    # The asset's own columns win over the collection's.
    assert flags(collection(spatial, _TABLE_COLUMNS))["data"] is True
    # An item lists its columns in its properties.
    item = read_document(
        make_item(
            "i",
            properties={"table:columns": _TABLE_COLUMNS},
            assets={"data": {"href": "data.parquet"}},
        ),
        "https://example.com/i.json",
    )
    assert flags(item) == {"data": True}


def test_asset_label_and_style_detection():
    assets = {
        "s": {"href": "./s.json", "type": "application/vnd.mapbox.style+json"},
        "t": {"href": "./t.png", "title": "Preview", "roles": ["thumbnail"]},
    }
    document = read_document(
        make_collection("c", assets=assets), "https://example.com/c/collection.json"
    )
    style, thumb = document.assets
    assert style.is_style
    assert style.label == "s"
    assert thumb.label == "Preview"
    assert document.data_assets == ()


def test_icon_and_thumbnail():
    icons = [
        {"rel": "icon", "href": "s3://bucket/icon.png"},
        {"rel": "icon", "href": "../icons/leaf.svg", "type": "image/svg+xml"},
    ]
    assets = {
        "cog": {"href": "./o.tif", "type": "image/tiff", "roles": ["overview"]},
        "o": {"href": "./o.jpg", "roles": ["overview"]},
        "t": {"href": "./t.png", "type": "image/png", "roles": ["thumbnail"]},
    }
    document = read_document(
        make_collection("c", other_links=icons, assets=assets),
        "https://example.com/c/collection.json",
    )
    assert document.icon == "https://example.com/icons/leaf.svg"
    thumbnail = document.thumbnail
    assert thumbnail is not None
    assert (thumbnail.key, thumbnail.href) == ("t", "https://example.com/c/t.png")


def test_overview_stands_in_for_a_missing_thumbnail():
    document = read_document(
        make_item(
            "i",
            other_links=[{"rel": "icon", "href": "./readme.txt"}],
            assets={"o": {"href": "./o.webp?v=2", "roles": ["overview"]}},
        ),
        "https://example.com/i.json",
    )
    assert document.icon is None
    thumbnail = document.thumbnail
    assert thumbnail is not None
    assert (thumbnail.key, thumbnail.href) == ("o", "https://example.com/o.webp?v=2")


@pytest.mark.parametrize(
    ("href", "media", "expected"),
    [
        ("https://x/a.png", None, True),
        ("https://x/a", "image/jpeg", True),
        ("https://x/a.tif", "image/tiff; application=geotiff", False),
        ("https://x/a.json", None, False),
        ("file:///a.png", None, False),
    ],
)
def test_is_image(href, media, expected):
    assert is_image(href, media) is expected


def _with_assets(assets, links=()):
    return read_document(
        make_collection("c", other_links=links, assets=assets),
        "https://example.com/c/collection.json",
    )


def _asset(name, *roles):
    return {"href": f"./{name}", "roles": list(roles) or ["data"]}


def test_preferred_href_takes_the_first_pmtiles_link():
    links = [
        {"rel": "pmtiles", "href": "./main.pmtiles"},
        {"rel": "pmtiles", "href": "./other.pmtiles"},
    ]
    document = _with_assets({"data": _asset("d.parquet")}, links)
    assert document.preferred_href() == "https://example.com/c/main.pmtiles"


def test_preferred_href_falls_back_by_format():
    base = "https://example.com/c/"
    assets = {
        "upstream": _asset("u.tif", "source"),
        "geojson": _asset("d.geojson"),
        "data": _asset("d.parquet"),
        "visual": _asset("v.pmtiles", "visual"),
        "thumbnail": _asset("t.png", "thumbnail"),
    }
    assert _with_assets(assets).preferred_href() == f"{base}v.pmtiles"
    del assets["visual"]
    assert _with_assets(assets).preferred_href() == f"{base}d.parquet"
    # Without DuckDB, GeoParquet cannot load, and an upstream source never counts.
    assert _with_assets(assets).preferred_href(parquet=False) == f"{base}d.geojson"
    assert _with_assets({"upstream": assets["upstream"]}).preferred_href() is None
    assert _with_assets({"thumbnail": assets["thumbnail"]}).preferred_href() is None


def test_preferred_href_skips_a_collection_mirror():
    assets = {"mirror": _asset("items.parquet", "collection-mirror"), "t": _asset("t.csv")}
    assert _with_assets(assets).preferred_href() == "https://example.com/c/t.csv"


def test_loadable_lists_the_real_archive_once():
    href = f"{ANNCSU}/indirizzi/collection.json"
    document = read_document(load("indirizzi/collection.json"), href)
    tiles, data = document.loadable()
    # The visual asset names the archive that the pmtiles link names, so only the link stays.
    assert tiles == Loadable(
        f"{ANNCSU}/anncsu-indirizzi.pmtiles",
        "Tile vettoriali per la mappa",
        "pmtiles",
        layers=("addresses",),
    )
    assert (data.href, data.title, data.format) == (
        f"{ANNCSU}/anncsu-indirizzi.parquet",
        "Indirizzi ANNCSU (GeoParquet)",
        "parquet",
    )
    assert data.asset is document.data_assets[0]
    assert document.pmtiles_duplicates == {f"{ANNCSU}/anncsu-indirizzi.pmtiles"}


def test_loadable_keeps_only_files_the_plugin_adds():
    base = "https://example.com/c/"
    assets = {
        "upstream": _asset("u.csv", "source"),
        "mirror": _asset("items.parquet", "collection-mirror"),
        # Philadelphia keeps earlier extracts as archive assets.
        "old": _asset("data-2026-08-26.parquet", "archive"),
        "table": {"href": "./t.csv", "type": "text/csv", "title": "Table", "roles": ["data"]},
        "readme": {"href": "./README.md", "type": "text/markdown", "roles": ["data"]},
        "style": {"href": "./s.json", "roles": ["style"]},
        "thumbnail": _asset("t.png", "thumbnail"),
        "cog": _asset("d.tif"),
        "archive": _asset("other.pmtiles"),
    }
    links = [{"rel": "pmtiles", "href": "./main.pmtiles"}]
    document = _with_assets(assets, links)
    loadable = document.loadable()
    assert [(item.href, item.title, item.format) for item in loadable] == [
        (f"{base}main.pmtiles", "Vector tiles", "pmtiles"),
        (f"{base}t.csv", "Table", "csv"),
        (f"{base}d.tif", "cog", "cog"),
        (f"{base}other.pmtiles", "archive", "pmtiles"),
    ]
    assert loadable[0].asset is None
    table = next(asset for asset in document.assets if asset.key == "table")
    assert loadable[1].asset is table
    assert document.pmtiles_duplicates == frozenset()
    assert _with_assets({}).loadable() == ()


OVERVIEW_COG = {
    "href": "./overview.tif",
    "type": "image/tiff; application=geotiff; profile=cloud-optimized",
    "title": "Whole world",
    "roles": ["visual", "overview"],
}


def test_loadable_adds_an_overview_cog_after_the_data():
    base = "https://example.com/c/"
    assets = {
        "overview": OVERVIEW_COG,
        "data": _asset("d.parquet"),
        "mirror": _asset("items.parquet", "collection-mirror"),
        "thumbnail": {"href": "./t.png", "type": "image/png", "roles": ["thumbnail"]},
        "preview": {"href": "./p.png", "type": "image/png", "roles": ["overview"]},
        "upstream": _asset("u.tif", "source", "overview"),
        "small": _asset("s.tif", "thumbnail", "overview"),
    }
    document = _with_assets(assets)
    loadable = document.loadable()
    assert [(item.href, item.title, item.format) for item in loadable] == [
        (f"{base}d.parquet", "data", "parquet"),
        (f"{base}overview.tif", "Whole world", "cog"),
    ]
    overview = next(asset for asset in document.assets if asset.key == "overview")
    assert loadable[1].asset is overview
    assert overview.is_overview
    assert document.overviews == (overview,)
    # The overview and the mirror are no data assets, so item mosaics skip them.
    assert [asset.key for asset in document.data_assets] == ["data"]
    assert document.thumbnail is not None
    assert document.thumbnail.key == "thumbnail"


def test_an_overview_cog_is_no_thumbnail():
    document = _with_assets({"overview": OVERVIEW_COG})
    assert document.thumbnail is None
    assert [item.format for item in document.loadable()] == ["cog"]


def test_an_overview_listed_as_data_too_shows_once():
    assets = {"data": {**OVERVIEW_COG, "roles": ["data"]}, "overview": OVERVIEW_COG}
    document = _with_assets(assets)
    (only,) = document.loadable()
    assert only.asset is not None
    assert only.asset.key == "data"


def test_preferred_href_takes_data_before_an_overview():
    base = "https://example.com/c/"
    assets = {"overview": OVERVIEW_COG, "data": _asset("d.parquet")}
    assert _with_assets(assets).preferred_href() == f"{base}d.parquet"
    assert _with_assets(assets).preferred_href(parquet=False) == f"{base}overview.tif"
    assert _with_assets({"overview": OVERVIEW_COG}).preferred_href() == f"{base}overview.tif"


def test_an_asset_reads_its_pixel_grid():
    transform = [0.25, 0, -180, 0, -0.25, 90]
    assets = {
        "code": {**OVERVIEW_COG, "proj:transform": transform, "proj:code": "EPSG:4326"},
        "epsg": {
            **OVERVIEW_COG,
            "href": "./e.tif",
            "proj:transform": [-30, 0, 0, 0, 30, 0, 0, 0, 1],
            "proj:epsg": 3857,
        },
        "wkt": {
            **OVERVIEW_COG,
            "href": "./w.tif",
            "proj:transform": transform,
            "proj:wkt2": "GEOGCRS[]",
        },
        "no_crs": {**OVERVIEW_COG, "href": "./n.tif", "proj:transform": transform},
        "no_transform": {**OVERVIEW_COG, "href": "./t.tif", "proj:code": "EPSG:4326"},
        "short": {**OVERVIEW_COG, "href": "./s.tif", "proj:transform": [1, 0], "proj:epsg": 4326},
        "zero": {
            **OVERVIEW_COG,
            "href": "./z.tif",
            "proj:transform": [0, 0, 0, 0, 0, 0],
            "proj:epsg": 4326,
        },
        "text": {
            **OVERVIEW_COG,
            "href": "./x.tif",
            "proj:transform": ["a", 0, 0, 0, 0, 0],
            "proj:epsg": 4326,
        },
    }
    grids = {asset.key: asset.grid for asset in _with_assets(assets).assets}
    assert grids["code"] == Grid(0.25, "EPSG:4326")
    assert grids["epsg"] == Grid(30.0, "EPSG:3857")
    assert grids["wkt"] == Grid(0.25, "GEOGCRS[]")
    for key in ("no_crs", "no_transform", "short", "zero", "text"):
        assert grids[key] is None, key


def test_an_asset_reads_its_dates():
    assets = {
        "range": {
            **OVERVIEW_COG,
            "start_datetime": "2022-01-01T00:00:00Z",
            "end_datetime": "2022-12-31T23:59:59Z",
        },
        "moment": {**OVERVIEW_COG, "href": "./m.tif", "datetime": "2020-06-01T00:00:00Z"},
        "none": {**OVERVIEW_COG, "href": "./n.tif"},
    }
    found = {asset.key: (asset.start, asset.end) for asset in _with_assets(assets).assets}
    assert found["range"] == (
        datetime(2022, 1, 1, tzinfo=UTC),
        datetime(2022, 12, 31, 23, 59, 59, tzinfo=UTC),
    )
    june = datetime(2020, 6, 1, tzinfo=UTC)
    assert found["moment"] == (june, june)
    assert found["none"] == (None, None)


def test_json_value_helpers():
    assert int_or_none(3) == 3
    assert int_or_none(True) is None
    assert int_or_none(3.0) is None
    assert int_or_none("3") is None
    assert str_or_none("a") == "a"
    assert str_or_none("") == ""
    assert str_or_none("", empty_ok=False) is None
    assert str_or_none("a", empty_ok=False) == "a"
    assert str_or_none(1) is None


COLLECTION = "https://bucket.s3.amazonaws.com/acct/repo/col/collection.json"
PARQUET = "application/vnd.apache.parquet"


def _partitioned(**fields):
    return read_document(make_collection("col", **fields), COLLECTION)


def test_a_glob_href_marks_the_asset_partitioned():
    document = _partitioned(
        assets={"data": {"href": "./zone=*/a*.parquet", "type": PARQUET, "roles": ["data"]}}
    )
    (asset,) = document.assets
    assert asset.glob == "https://bucket.s3.amazonaws.com/acct/repo/col/zone=*/a*.parquet"
    assert asset.read_url == "s3://bucket/acct/repo/col/zone=*/a*.parquet"


def test_a_glob_on_another_https_host_has_no_read_url():
    document = read_document(
        make_collection(
            "col", assets={"data": {"href": "./*.parquet", "type": PARQUET, "roles": ["data"]}}
        ),
        "https://data.source.coop/acct/repo/col/collection.json",
    )
    assert document.assets[0].read_url is None


def test_an_asset_partition_glob_names_its_bucket():
    raw = {
        "href": "./h3=*/*.parquet",
        "type": PARQUET,
        "roles": ["data"],
        "partition:glob": "s3://bucket/col/h3=*/*.parquet",
    }
    (asset,) = _partitioned(assets={"data": raw}).assets
    assert asset.read_url == "s3://bucket/col/h3=*/*.parquet"


def test_a_collection_glob_replaces_an_asset_glob_that_https_cannot_list():
    fields: dict[str, Any] = {"partition:glob": "gs://bucket/col/*.parquet"}
    document = read_document(
        make_collection(
            "col",
            assets={"data": {"href": "./*.parquet", "type": PARQUET, "roles": ["data"]}},
            **fields,
        ),
        "https://cdn.test/col/collection.json",
    )
    (asset,) = document.assets
    assert asset.read_url == "gs://bucket/col/*.parquet"


def test_a_collection_glob_without_parquet_data_adds_one_asset():
    document = _partitioned(**{"partition:glob": "./state=*/*.parquet"})
    (loadable,) = document.loadable()
    assert loadable.format == "parquet"
    assert loadable.asset is not None
    assert loadable.asset.key == "partition:glob"
    assert loadable.asset.read_url is not None


def test_a_collection_glob_beside_a_whole_file_adds_nothing():
    document = _partitioned(
        assets={"data": {"href": "./all.parquet", "type": PARQUET, "roles": ["data"]}},
        **{"partition:glob": "s3://bucket/col/state=*/*.parquet"},
    )
    assert [asset.key for asset in document.assets] == ["data"]
    assert document.assets[0].glob is None


def test_a_glob_only_https_serves_has_no_read_url():
    fields: dict[str, Any] = {"partition:glob": "./h3=*/*.parquet"}
    document = read_document(
        make_collection("col", **fields),
        "https://pub-1.r2.dev/col/collection.json",
    )
    assert document.assets[0].read_url is None


SOURCE_COOP_SCHEMES = {
    "source-coop": {
        "type": "custom-s3",
        "platform": "https://data.source.coop",
        "bucket": "tge-labs",
        "region": "us-west-2",
    }
}


def test_a_storage_scheme_resolves_the_collection_glob():
    # The Sentinel-2 quarterly mosaics give an s3:// glob on the Source
    # Cooperative endpoint. The AWS host of that bucket answers 404.
    fields: dict[str, Any] = {
        "partition:glob": "s3://tge-labs/s2/mosaics/quarter=*/items.parquet",
        "storage:schemes": SOURCE_COOP_SCHEMES,
        "table:columns": [{"name": "assets"}, {"name": "links"}],
    }
    document = read_document(
        make_collection("mosaics", **fields),
        "https://data.source.coop/tge-labs/s2/mosaics/collection.json",
    )
    (asset,) = document.assets
    assert asset.glob == "https://data.source.coop/tge-labs/s2/mosaics/quarter=*/items.parquet"
    assert asset.index


def _storage_item(**properties):
    return make_item(
        "a",
        properties={"datetime": None, **properties},
        assets={
            "image": {
                "href": "s3://tge-labs/s2/a.tif",
                "type": "image/tiff; application=geotiff",
                "roles": ["data"],
                "storage:refs": ["source-coop"],
            },
            "table": {
                "href": "./t/*.parquet",
                "type": PARQUET,
                "roles": ["data"],
                "partition:glob": "s3://tge-labs/s2/t/*.parquet",
            },
        },
    )


def test_a_storage_scheme_resolves_an_asset_href_and_glob():
    item = _storage_item(**{"storage:schemes": SOURCE_COOP_SCHEMES})
    document = read_document(item, "https://data.source.coop/tge-labs/s2/a.json")
    image, table = document.assets
    assert image.href == "https://data.source.coop/tge-labs/s2/a.tif"
    assert image.format == "cog"
    assert table.glob == "https://data.source.coop/tge-labs/s2/t/*.parquet"


def test_an_item_takes_the_storage_schemes_of_its_collection():
    # The schemes sit on the collection, and the item's assets refer to them.
    href = "https://data.source.coop/tge-labs/s2/a.json"
    bare = read_document(_storage_item(), href)
    assert bare.assets[0].href == "https://tge-labs.s3.amazonaws.com/s2/a.tif"
    inherited = stac.with_schemes(bare, SOURCE_COOP_SCHEMES)
    own = read_document(_storage_item(**{"storage:schemes": SOURCE_COOP_SCHEMES}), href)
    assert inherited.assets == own.assets
    assert inherited.assets[0].href == "https://data.source.coop/tge-labs/s2/a.tif"
    assert inherited.storage == SOURCE_COOP_SCHEMES
    assert stac.with_schemes(bare, {}) is bare


def test_collection_href_names_the_collection_of_an_item():
    href = "https://data.source.coop/tge-labs/s2/a.json"
    collection = {"rel": "collection", "href": "./collection.json"}
    parent = {"rel": "parent", "href": "../catalog.json"}
    item = read_document({**_storage_item(), "links": [parent, collection]}, href)
    assert stac.collection_href(item) == "https://data.source.coop/tge-labs/s2/collection.json"
    orphan = read_document({**_storage_item(), "links": [parent]}, href)
    assert stac.collection_href(orphan) == "https://data.source.coop/tge-labs/catalog.json"
    assert stac.collection_href(read_document({**_storage_item(), "links": []}, href)) is None
    plain = make_item("p", assets={"a": {"href": "./a.tif", "roles": ["data"]}})
    plain_href = stac.collection_href(read_document({**plain, "links": [collection]}, href))
    assert plain_href == "https://data.source.coop/tge-labs/s2/collection.json"
    folder = read_document({**make_collection("c"), "storage:schemes": SOURCE_COOP_SCHEMES}, href)
    assert stac.collection_href(folder) is None
    assert folder.storage == SOURCE_COOP_SCHEMES


def test_the_own_storage_schemes_of_an_item_come_first():
    own = {"source-coop": {**SOURCE_COOP_SCHEMES["source-coop"], "platform": "https://own.test"}}
    href = "https://data.source.coop/tge-labs/s2/a.json"
    item = read_document(_storage_item(**{"storage:schemes": own}), href)
    kept = stac.with_schemes(item, SOURCE_COOP_SCHEMES)
    assert kept.assets[0].href == "https://own.test/tge-labs/s2/a.tif"


def test_inherited_storage_schemes_resolve_an_s3_glob_href():
    item = make_item(
        "g",
        properties={"datetime": None},
        assets={
            "table": {
                "href": "s3://tge-labs/s2/t/*.parquet",
                "type": PARQUET,
                "roles": ["data"],
                "storage:refs": ["source-coop"],
            },
            "broken": {
                "href": "./b/*.parquet",
                "type": PARQUET,
                "roles": ["data"],
                "partition:glob": "s3://[bad/*.parquet",
            },
        },
    )
    href = "https://data.source.coop/tge-labs/s2/g.json"
    table, broken = stac.with_schemes(read_document(item, href), SOURCE_COOP_SCHEMES).assets
    expected = "https://data.source.coop/tge-labs/s2/t/*.parquet"
    assert (table.href, table.glob) == (expected, expected)
    assert broken.source_glob is None


def test_a_collection_glob_takes_inherited_storage_schemes():
    fields: dict[str, Any] = {
        "partition:glob": "s3://tge-labs/s2/mosaics/quarter=*/items.parquet",
        "table:columns": [{"name": "assets"}, {"name": "links"}],
    }
    href = "https://data.source.coop/tge-labs/s2/mosaics/collection.json"
    bare = read_document(make_collection("mosaics", **fields), href)
    (asset,) = stac.with_schemes(bare, SOURCE_COOP_SCHEMES).assets
    expected = "https://data.source.coop/tge-labs/s2/mosaics/quarter=*/items.parquet"
    assert (asset.href, asset.glob) == (expected, expected)


def test_hrefs_resolve_against_the_url_after_a_redirect():
    collection = make_collection(
        "col", assets={"data": {"href": "./a.parquet", "type": PARQUET, "roles": ["data"]}}
    )
    fetched = Fetched(collection, "https://bucket.test/real/col/collection.json")
    document = read_fetched(fetched, "https://short.test/abc")
    assert document.href == "https://short.test/abc"
    assert document.assets[0].href == "https://bucket.test/real/col/a.parquet"
    assert read_fetched(collection, COLLECTION).assets[0].href.startswith("https://bucket.s3.")


def test_a_collection_keeps_its_interval_and_columns():
    document = read_document(
        {
            "type": "Collection",
            "id": "c",
            "extent": {"temporal": {"interval": [["2019-01-01T00:00:00Z", None]]}},
            "table:columns": [
                {"name": "id", "type": "int64", "description": "The key"},
                {"name": "geometry", "type": "binary"},
                {"name": ""},
                {"type": "string"},
                "name",
            ],
        },
        "https://x.test/c/collection.json",
    )
    assert document.start == datetime(2019, 1, 1, tzinfo=UTC)
    assert document.end is None
    assert document.columns == (
        Column("id", "int64", "The key"),
        Column("geometry", "binary", None),
    )


def test_an_item_keeps_its_datetime_and_property_columns():
    document = read_document(
        {
            "type": "Feature",
            "id": "i",
            "properties": {
                "datetime": "2021-05-01T00:00:00Z",
                "table:columns": [{"name": "height", "type": "double"}],
            },
        },
        "https://x.test/c/i.json",
    )
    moment = datetime(2021, 5, 1, tzinfo=UTC)
    assert (document.start, document.end) == (moment, moment)
    assert document.columns == (Column("height", "double", None),)


def test_a_catalog_has_no_dates_or_columns():
    document = read_document({"type": "Catalog", "id": "c"}, "https://x.test/catalog.json")
    assert (document.start, document.end, document.columns) == (None, None, ())


def test_band_names_come_from_bands_or_eo_bands():
    assert stac.common_names({"bands": [{"name": "B04", "eo:common_name": "red"}]}) == ("red",)
    assert stac.common_names({"eo:bands": [{"common_name": "nir"}, {}]}) == ("nir", "")
    assert stac.common_names({"bands": [{"name": "elevation"}]}) == ()
    raw = {
        "type": "Collection",
        "id": "mosaics",
        "links": [],
        "item_assets": {
            "B02": {"bands": [{"name": "B02", "eo:common_name": "blue"}]},
            "thumbnail": {"roles": ["thumbnail"]},
        },
        "assets": {"red": {"href": "./r.tif", "bands": [{"eo:common_name": "red"}]}},
    }
    document = read_document(raw, "https://x.test/collection.json")
    assert document.item_bands == (("B02", ("blue",)),)
    assert document.assets[0].bands == ("red",)


def test_is_item_index():
    assert stac.is_item_index([{"name": "assets"}, {"name": "links"}, {"name": "bbox"}])
    assert not stac.is_item_index([{"name": "assets"}, {"name": "geometry"}])
    assert not stac.is_item_index(None)


@pytest.mark.parametrize(
    ("properties", "top", "expected"),
    [
        ({"gsd": 0.3}, {}, 0.3),
        ({"gsd": 10}, {}, 10.0),
        ({}, {"gsd": 30}, 30.0),
        ({"gsd": 0}, {}, None),
        ({"gsd": -1}, {}, None),
        ({"gsd": True}, {}, None),
        ({"gsd": "5"}, {}, None),
        ({}, {}, None),
    ],
)
def test_gsd_reads_a_positive_number(properties, top, expected):
    raw = make_item("i", [1, 2, 3, 4], properties={"datetime": None, **properties})
    document = read_document({**raw, **top}, "https://example.com/i.json")
    assert document.gsd == expected
