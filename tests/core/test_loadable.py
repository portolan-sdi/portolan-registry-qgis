from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from portolan_registry_qgis.core import loadable
from portolan_registry_qgis.core.dates import DateRange
from portolan_registry_qgis.core.download import Plan, PlannedFile
from portolan_registry_qgis.core.loadable import (
    ButtonState,
    Targets,
    button_state,
    button_tip,
    detail_name,
    files_hint,
    first,
    format_name,
    has_item_files,
    has_parquet,
    in_collection,
    index_globs,
    is_on_map,
    is_readable,
    is_table,
    item_cog,
    item_file,
    loadable_tip,
    main_action,
    needs_probe,
    only_items,
    parquet_name,
    parquet_to_clip,
    pick_file,
    pick_targets,
    plan_summary,
    preview_fits,
    preview_in_dates,
    preview_name,
    reads_items,
    split_plan,
    uses_preview,
    with_index_globs,
    with_kinds,
)
from portolan_registry_qgis.core.scope import Area, Everything, MapView
from portolan_registry_qgis.core.stac import Asset, Loadable, ParquetKind, read_document

BASE = "https://data.test/points"
COG = "image/tiff; application=geotiff; profile=cloud-optimized"
PARQUET = "application/vnd.apache.parquet"
AREA = Area("POLYGON ((0 0, 1 0, 1 1, 0 1, 0 0))", (0, 0, 1, 1))


def _asset(href, fmt, **extra):
    fields: dict[str, Any] = {
        "title": None,
        "type": None,
        "roles": ("data",),
        "size": None,
        "checksum": None,
    }
    fields.update(extra)
    return Asset("key", href, format=fmt, **fields)


def _file(fmt, title="file", **extra) -> Loadable:
    if fmt == "pmtiles":
        return Loadable(f"{BASE}/{title}.pmtiles", title, "pmtiles")
    href = f"{BASE}/{title}.{fmt}"
    return Loadable(href, title, fmt, asset=_asset(href, fmt, **extra))


def _collection(*, links=(), assets=None, columns=None, **extra):
    raw: dict[str, Any] = {
        "type": "Collection",
        "id": "points",
        "title": "Points",
        "links": list(links),
    }
    raw["assets"] = assets or {}
    if columns is not None:
        raw["table:columns"] = columns
    raw.update(extra)
    return read_document(raw, f"{BASE}/collection.json")


def _children(*kinds):
    links = [
        {"rel": "item" if kind == "item" else "child", "href": f"./{i}/{kind}.json"}
        for i, kind in enumerate(kinds)
    ]
    return _collection(links=links)


def test_only_items():
    assert only_items(_children("item", "item"))
    assert not only_items(_children("item", "collection"))
    assert not only_items(_children())


def test_first_follows_the_order_of_the_formats():
    files = (_file("geojson"), _file("pmtiles"), _file("cog"))
    assert first(files, ("pmtiles", "cog")) is files[1]
    assert first(files, ("cog", "pmtiles")) is files[2]
    assert first(files, ("csv",)) is None


def test_item_cog():
    item = read_document(
        {
            "type": "Feature",
            "id": "a",
            "links": [],
            "assets": {
                "meta": {"href": "./a.json", "type": "application/json", "roles": ["metadata"]},
                "image": {"href": "./a.tif", "type": COG, "roles": ["data"]},
            },
        },
        f"{BASE}/a/a.json",
    )
    cog = item_cog(item)
    assert cog is not None
    assert cog.href == f"{BASE}/a/a.tif"
    assert item_cog(_collection()) is None


def test_is_table_and_format_name():
    table = _file("parquet", tabular=True)
    assert is_table(table)
    assert not is_table(_file("parquet"))
    assert not is_table(_file("pmtiles"))
    assert format_name(_file("pmtiles")) == "PMTiles"
    assert format_name(table) == "Parquet"
    assert format_name(_file("parquet")) == "GeoParquet"


def test_parquet_name():
    assert parquet_name(_asset(f"{BASE}/roads.parquet", "parquet")) == "roads"
    assert parquet_name(_asset(f"{BASE}/roads.parquet", "parquet", title="Roads")) == "Roads"


@pytest.mark.parametrize(
    ("formats", "duckdb_ok", "view", "load"),
    [
        (("pmtiles", "cog", "parquet", "geojson"), True, "pmtiles", "parquet"),
        # Without DuckDB, another format loads in place of the GeoParquet.
        (("cog", "parquet", "geojson"), False, "cog", "geojson"),
        # A document with GeoParquet alone keeps it, so the button can say
        # how to install DuckDB.
        (("parquet",), False, None, "parquet"),
        ((), True, None, None),
    ],
)
def test_pick_targets(formats, duckdb_ok, view, load):
    files = tuple(_file(fmt) for fmt in formats)
    targets = pick_targets(files, duckdb_ok=duckdb_ok)
    assert (targets.view.format if targets.view else None) == view
    assert (targets.load.format if targets.load else None) == load


def test_button_tip_leads_with_what_the_button_adds():
    view = button_tip(_file("pmtiles", "Point tiles"), view=True)
    assert view.split("\n") == [
        "Adds the vector tiles (PMTiles). They read only the tiles on screen.",
        loadable.VIEW_TIP,
        "File: Point tiles (PMTiles)",
    ]
    load = button_tip(_file("parquet", "data"), view=False)
    assert load.startswith("Loads the GeoParquet.")
    assert loadable.LOAD_TIP in load
    assert load.endswith("File: data (GeoParquet)")


def test_button_tip_of_a_table_and_of_an_unknown_format():
    table = button_tip(_file("parquet", "plain", tabular=True), view=False)
    assert table.split("\n") == [
        "Loads the Parquet table. It has no geometry, so it loads whole.",
        loadable.TABLE_TIP,
        "File: plain (Parquet)",
    ]
    # A format with no description leaves out the first line.
    other = button_tip(_file("geojson", "roads"), view=True)
    assert other.split("\n")[0] == loadable.VIEW_TIP


def test_has_parquet_skips_tables():
    assert has_parquet((_file("geojson"), _file("parquet")))
    assert not has_parquet((_file("parquet", tabular=True),))
    assert not has_parquet(())


def test_is_on_map():
    item = _file("cog", "relief")
    assert is_on_map(item, {item.href}, [])
    assert is_on_map(item, set(), [item.href])
    assert is_on_map(item, set(), [f"/vsicurl/{item.href}"])
    assert not is_on_map(item, {"https://data.test/other.tif"}, ["/tmp/other.gpkg"])


def test_button_state_of_a_document_with_both_buttons():
    document = _collection()
    targets = Targets(_file("pmtiles"), _file("parquet"))
    assert button_state(document, targets, selected=True, ready=True, busy=False) == ButtonState(
        add=True,
        view=True,
        load=True,
        mosaic=False,
        download_selected=True,
        download_all=True,
    )
    # An incomplete scope holds back GeoParquet and the download of the area.
    held = button_state(document, targets, selected=False, ready=False, busy=False)
    assert (held.add, held.load, held.download_all, held.view) == (False, False, False, True)
    # Another format does not read the scope.
    geojson = Targets(None, _file("geojson"))
    assert button_state(document, geojson, selected=False, ready=False, busy=False).load


def test_button_state_of_items_while_busy():
    items = _children("item", "item")
    targets = Targets(None, None)
    assert button_state(items, targets, selected=True, ready=True, busy=False).mosaic
    busy = button_state(items, targets, selected=True, ready=True, busy=True)
    assert busy == ButtonState(
        add=True,
        view=False,
        load=False,
        mosaic=False,
        download_selected=False,
        download_all=False,
    )
    nothing = button_state(None, targets, selected=False, ready=True, busy=False)
    assert not nothing.mosaic
    assert not nothing.download_all


def test_files_hint():
    assert files_hint(None, 0) == ""
    assert files_hint(_collection(), 2) == ""
    assert files_hint(_children("item"), 0) == ""
    assert files_hint(_children("collection"), 0) == ""
    assert files_hint(_collection(), 0) == "This entry lists no files QGIS can open."


@pytest.mark.parametrize(
    ("formats", "area", "query", "expected"),
    [
        (("pmtiles", "parquet"), False, False, "view"),
        (("pmtiles", "parquet"), True, False, "load"),
        (("pmtiles", "parquet"), False, True, "load"),
        # The area limits GeoParquet only.
        (("pmtiles", "geojson"), True, False, "view"),
        (("geojson",), False, False, "load"),
        ((), False, False, "download"),
    ],
)
def test_main_action(formats, area, query, expected):
    types = {
        "pmtiles": "application/vnd.pmtiles",
        "parquet": PARQUET,
        "geojson": "application/geo+json",
    }
    assets = {name: {"href": f"./a.{name}", "type": types[name]} for name in formats}
    document = _collection(assets=assets)
    targets = pick_targets(document.loadable(), duckdb_ok=True)
    assert main_action(document, targets, area=area, query=query) == expected


def test_main_action_of_items():
    nothing = Targets(None, None)
    images = _children("item")
    assert main_action(images, nothing, area=False, query=False) == "mosaic"
    preview = Targets(_file("cog"), None)
    assert main_action(images, preview, area=False, query=False) == "view"
    assert main_action(images, preview, area=True, query=False) == "mosaic"
    assert main_action(None, nothing, area=False, query=False) == "download"


MIRROR_ASSET = {"href": "./items.parquet", "type": PARQUET, "roles": ["collection-mirror"]}
ITEMS_LINK = {"rel": "items", "href": "./items.parquet", "type": PARQUET}


def _mirrored(*, link=False):
    """Return a collection of yearly sub-catalogs whose mirror lists the items below them."""
    links = [{"rel": "child", "href": f"./{year}/catalog.json"} for year in (1985, 1990)]
    if link:
        return _collection(links=[*links, ITEMS_LINK])
    return _collection(links=links, assets={"mirror": MIRROR_ASSET})


def test_has_item_files():
    assert has_item_files(_children("item", "item"))
    assert has_item_files(_mirrored())
    assert has_item_files(_mirrored(link=True))
    assert not has_item_files(_children("catalog", "catalog"))
    assert not has_item_files(_collection())


def test_button_state_of_a_mirror_over_sub_catalogs():
    targets = Targets(None, None)
    for document in (_mirrored(), _mirrored(link=True)):
        assert button_state(document, targets, selected=False, ready=True, busy=False).mosaic
        assert not button_state(document, targets, selected=False, ready=False, busy=False).mosaic
    plain = _children("catalog", "catalog")
    assert not button_state(plain, targets, selected=False, ready=True, busy=False).mosaic


def test_parquet_to_clip_keeps_the_geoparquet_files():
    columns = [{"name": "id", "type": "int64"}]
    document = _collection(
        assets={
            "data": {"href": "./data.parquet", "type": PARQUET, "roles": ["data"]},
            "roads": {"href": "./roads.geojson", "type": "application/geo+json"},
        }
    )
    assert [asset.key for asset in parquet_to_clip(document, AREA)] == ["data"]
    assert [asset.key for asset in parquet_to_clip(document, MapView((0, 0, 1, 1)))] == ["data"]
    assert parquet_to_clip(document, Everything()) == []
    table = _collection(
        assets={"plain": {"href": "./plain.parquet", "type": PARQUET, "roles": ["data"]}},
        columns=columns,
    )
    assert parquet_to_clip(table, AREA) == []


def test_split_plan_leaves_out_the_clipped_files():
    clipped = _asset(f"{BASE}/data.parquet", "parquet")
    files = [PlannedFile(clipped.href, "data.parquet"), PlannedFile(f"{BASE}/a.json", "a.json")]
    original = Plan(files, [("x", "gone")], truncated=True, outside=2)
    whole = split_plan(original, [clipped])
    assert [entry.path for entry in whole.files] == ["a.json"]
    assert (whole.failures, whole.truncated, whole.outside) == ([("x", "gone")], True, 2)
    assert len(original.files) == 2


def test_plan_summary_of_a_plain_plan():
    plan = Plan([PlannedFile(f"{BASE}/a.json", "a.json", 2048)], [])
    assert plan_summary(plan) == "1 file, at least 2.0 KB."


def test_plan_summary_names_each_gap():
    files = [PlannedFile(f"{BASE}/{n}", n, 1000) for n in ("a", "b")]
    files.append(PlannedFile(f"{BASE}/c", "c"))
    plan = Plan(
        files,
        [("x", "gone"), ("y", "gone")],
        truncated=True,
        outside=1,
        other_dates=3,
        unlisted=[("g", "why")],
    )
    assert plan_summary(plan, clipped=2).split("\n") == [
        "3 files, at least 2.0 KB.",
        "2 GeoParquet files download as GeoPackage, with the features in the area only.",
        "1 file does not declare a size.",
        "2 documents could not be read and are left out.",
        "The files of 1 partitioned dataset could not be listed and are left out.",
        "The listing stopped at its document limit.",
        "1 item outside the chosen area is left out.",
        "3 items outside the chosen dates are left out.",
    ]


def test_loadable_tip():
    tiles = Loadable(f"{BASE}/a&b.pmtiles", "tiles", "pmtiles", layers=("roads", "<water>"))
    assert loadable_tip(tiles) == f"{BASE}/a&amp;b.pmtiles<br>Layers: roads, &lt;water&gt;"
    data = _file("parquet", roles=("data", "visual"))
    tip = loadable_tip(data, on_map=True)
    assert tip.split("<br>") == [
        data.href,
        "Roles: data, visual",
        "A layer in the project already reads this file.",
    ]
    assert loadable_tip(_file("geojson", roles=())) == f"{BASE}/file.geojson"


GLOB_BASE = "https://pub.test/points/collection.json"


def _glob_collection(href, links=()):
    raw = {
        "type": "Collection",
        "id": "points",
        "title": "Points",
        "links": list(links),
        "assets": {"data": {"href": "./zone=*/a*.parquet", "roles": ["data"]}},
    }
    return read_document(raw, href)


def test_an_https_glob_with_items_loads_the_items():
    document = _glob_collection(GLOB_BASE, [{"rel": "item", "href": "./zone=a/a.json"}])
    targets = pick_targets(document.loadable(), duckdb_ok=True)
    assert targets.load is not None
    assert reads_items(document, targets.load)
    assert is_readable(targets.load, document)
    assert not is_readable(targets.load)
    assert button_state(document, targets, selected=False, ready=True, busy=False).load
    tip = button_tip(targets.load, view=False, document=document)
    assert "each item" in tip
    assert "zone=*" not in tip


def test_an_https_glob_disables_load_full_data_and_says_why():
    document = _glob_collection(GLOB_BASE)
    targets = pick_targets(document.loadable(), duckdb_ok=True)
    assert targets.load is not None
    assert not is_readable(targets.load)
    state = button_state(document, targets, selected=False, ready=True, busy=False)
    assert not state.load
    tip = button_tip(targets.load, view=False)
    assert "https://pub.test/points/zone=*/a*.parquet" in tip
    assert "s3://" in tip
    assert parquet_to_clip(document, MapView((0, 0, 1, 1))) == []


def test_a_bucket_glob_loads_and_names_its_folder():
    document = _glob_collection("https://bucket.s3.amazonaws.com/acct/points/collection.json")
    targets = pick_targets(document.loadable(), duckdb_ok=True)
    assert targets.load is not None
    assert is_readable(targets.load)
    assert button_state(document, targets, selected=False, ready=True, busy=False).load
    assert "zone=*/a*.parquet" in button_tip(targets.load, view=False)
    asset = targets.load.asset
    assert asset is not None
    assert parquet_name(asset) == "points"
    assert asset.read_url is not None
    assert is_on_map(targets.load, {asset.read_url}, [])
    assert parquet_to_clip(document, MapView((0, 0, 1, 1))) == [asset]


def test_item_file_takes_any_data_format():
    item = read_document(
        make_item_doc({"data": {"href": "./a.parquet", "roles": ["data"]}}),
        f"{BASE}/a/a.json",
    )
    found = item_file(item)
    assert found is not None
    assert found.format == "parquet"
    assert found.title == "Item a"
    tif = read_document(
        make_item_doc(
            {
                "data": {"href": "./a.parquet", "roles": ["data"]},
                "image": {"href": "./a.tif", "roles": ["data"]},
            }
        ),
        f"{BASE}/a/a.json",
    )
    tif_file = item_file(tif)
    assert tif_file is not None
    assert tif_file.format == "cog"
    assert item_file(read_document(make_item_doc({}), f"{BASE}/a/a.json")) is None


OVERVIEW = {
    "href": "./overview.tif",
    "type": COG,
    "title": "Hillshade",
    "roles": ["visual", "overview"],
}


def test_view_on_map_adds_the_overview_of_a_collection_of_items():
    links = [{"rel": "item", "href": "./a/a.json"}]
    assets = {
        "items": {"href": "./items.parquet", "type": PARQUET, "roles": ["collection-mirror"]},
        "thumbnail": {"href": "./t.png", "type": "image/png", "roles": ["thumbnail"]},
        "overview": OVERVIEW,
    }
    document = _collection(links=links, assets=assets)
    targets = pick_targets(document.loadable(), duckdb_ok=True)
    assert targets.view is not None
    assert targets.view.href == f"{BASE}/overview.tif"
    assert targets.load is None
    state = button_state(document, targets, selected=False, ready=True, busy=False)
    assert (state.view, state.mosaic) == (True, True)
    tip = button_tip(targets.view, view=True, document=document).split("\n")
    assert tip == [
        "Adds the raster (Cloud Optimized GeoTIFF), read in place over HTTP.",
        loadable.VIEW_TIP,
        "File: Hillshade (COG)",
        (
            "A quick preview of the whole dataset. Zoomed in, the button adds full detail "
            "for the area on screen."
        ),
    ]
    assert uses_preview(document, targets.view)
    # Without items, the overview is the whole dataset, so no zoom applies.
    alone = _collection(assets={"overview": OVERVIEW})
    view = pick_targets(alone.loadable(), duckdb_ok=True).view
    assert view is not None
    assert not uses_preview(alone, view)
    assert button_tip(view, view=True, document=alone).endswith(
        "\nA quick preview of the whole dataset."
    )


def test_uses_preview_needs_an_overview_target_and_items():
    links = [{"rel": "item", "href": "./a/a.json"}]
    document = _collection(links=links, assets={"overview": OVERVIEW})
    overview = pick_targets(document.loadable(), duckdb_ok=True).view
    assert uses_preview(document, overview)
    assert not uses_preview(None, overview)
    assert not uses_preview(document, None)
    assert not uses_preview(document, _file("pmtiles"))
    assert not uses_preview(document, _file("cog"))


def test_pick_file():
    def picked(document, wanted=None, *, duckdb_ok=True):
        found = pick_file(document, wanted, duckdb_ok=duckdb_ok)
        return found.format if found is not None else None

    formats = {
        "cog": "image/tiff; application=geotiff; profile=cloud-optimized",
        "csv": "text/csv",
        "parquet": "application/vnd.apache.parquet",
    }
    assets = {
        key: {"href": f"./{key}", "type": media, "roles": ["data"]}
        for key, media in formats.items()
    }
    document = _collection(assets=assets)
    # The full data comes before the raster. GeoParquet needs DuckDB.
    assert picked(document) == "parquet"
    assert picked(document, duckdb_ok=False) == "csv"
    assert picked(_collection(assets={"cog": assets["cog"]})) == "cog"
    assert picked(document, "cog") == "cog"
    assert picked(document, "geojson") is None
    # HTTPS cannot list a glob, so another file takes its place.
    glob = {**assets["parquet"], "href": "./year=*/part.parquet"}
    assert picked(_collection(assets={"glob": glob, "csv": assets["csv"]})) == "csv"
    assert picked(_collection(assets={"glob": glob})) == "parquet"
    both = _collection(assets={"glob": glob, "one": assets["parquet"]})
    chosen = pick_file(both, "parquet", duckdb_ok=True)
    assert chosen is not None
    assert chosen.href == f"{BASE}/parquet"
    copc = {"href": "./cloud.copc.laz", "type": "application/vnd.laszip+copc", "roles": ["data"]}
    assert picked(_collection(assets={"cloud": copc})) == "copc"
    # The items hold the full detail of an overview.
    links = [{"rel": "item", "href": "./a/a.json"}]
    items = _collection(links=links, assets={"overview": OVERVIEW})
    assert picked(items) is None
    assert picked(items, "cog") is None
    assert picked(_collection(assets={"overview": OVERVIEW})) == "cog"


def test_preview_fits_up_to_the_zoom_limit():
    assert loadable.PREVIEW_ZOOM == 2.0
    assert preview_fits(1.0, 1.0)
    assert preview_fits(2.0, 1.0)
    assert not preview_fits(2.0001, 1.0)
    assert preview_fits(0.001, 10.0)


def test_preview_in_dates():
    dated = _asset(
        f"{BASE}/o.tif",
        "cog",
        start=datetime(2022, 1, 1, tzinfo=UTC),
        end=datetime(2022, 12, 31, tzinfo=UTC),
    )
    assert preview_in_dates(dated, None)
    assert preview_in_dates(dated, DateRange())
    assert preview_in_dates(dated, DateRange(2020, 2022))
    assert not preview_in_dates(dated, DateRange(2000, 2010))
    assert not preview_in_dates(dated, DateRange(2023, None))
    undated = _asset(f"{BASE}/o.tif", "cog")
    assert preview_in_dates(undated, DateRange(2000, 2010))
    assert not preview_in_dates(undated, DateRange(2000, 2010, keep_undated=False))


def test_layer_names_say_preview_or_full_detail():
    assert preview_name("GLC-FCS30D") == "GLC-FCS30D (preview)"
    assert detail_name("GLC-FCS30D") == "GLC-FCS30D (full detail)"
    assert detail_name("GLC-FCS30D", "2022") == "GLC-FCS30D 2022 (full detail)"


def test_data_comes_before_the_overview():
    tiles = _collection(
        links=[{"rel": "pmtiles", "href": "./main.pmtiles"}], assets={"overview": OVERVIEW}
    )
    view = pick_targets(tiles.loadable(), duckdb_ok=True).view
    assert view is not None
    assert view.format == "pmtiles"
    raster = _collection(
        assets={"overview": OVERVIEW, "data": {"href": "./d.tif", "type": COG, "roles": ["data"]}}
    )
    view = pick_targets(raster.loadable(), duckdb_ok=True).view
    assert view is not None
    assert view.href == f"{BASE}/d.tif"
    assert "preview" not in button_tip(view, view=True)


def test_item_file_skips_an_overview():
    item = read_document(
        make_item_doc({"overview": OVERVIEW, "data": {"href": "./a.parquet", "roles": ["data"]}}),
        f"{BASE}/a/a.json",
    )
    found = item_file(item)
    assert found is not None
    assert found.format == "parquet"
    assert (
        item_file(read_document(make_item_doc({"overview": OVERVIEW}), f"{BASE}/a/a.json")) is None
    )


INDEX_COLUMNS = [{"name": "id"}, {"name": "assets"}, {"name": "links"}]


def _quarter(**data):
    """Return a quarter item with an undescribed items.parquet and a browse COG."""
    raw = make_item_doc(
        {
            "data": {"href": "./items.parquet", "type": PARQUET, "roles": ["data"], **data},
            "overview": OVERVIEW,
        }
    )
    return read_document(raw, f"{BASE}/quarter=2025.Q4/2025.Q4.json")


def test_index_globs_name_the_partitions_that_are_indexes():
    quarters = _collection(**{"partition:glob": "./quarter=*/items.parquet"}, columns=INDEX_COLUMNS)
    assert index_globs(quarters) == (f"{BASE}/quarter=*/items.parquet",)
    plain = _collection(**{"partition:glob": "./quarter=*/items.parquet"})
    assert index_globs(plain) == ()


def test_an_item_index_that_a_partition_glob_names_gives_the_overview():
    item = _quarter()
    # Without the collection, the index looks like data.
    found = item_file(item)
    assert found is not None
    assert found.href == f"{BASE}/quarter=2025.Q4/items.parquet"
    marked = with_index_globs(item, [f"{BASE}/quarter=*/items.parquet"])
    assert marked.assets[0].index
    picked = item_file(marked)
    assert picked is not None
    assert picked.href == f"{BASE}/quarter=2025.Q4/overview.tif"
    assert picked.format == "cog"
    assert picked.title == "Item a"


def test_with_index_globs_leaves_other_files():
    item = _quarter()
    assert with_index_globs(item, [f"{BASE}/year=*/items.parquet"]) is item
    assert with_index_globs(item, []) is item
    # A file with its own table:columns keeps the kind they give.
    described = _quarter(**{"table:columns": [{"name": "geometry", "type": "geometry"}]})
    assert with_index_globs(described, [f"{BASE}/quarter=*/items.parquet"]) is described


def test_parquet_to_clip_skips_an_overview():
    document = _collection(
        assets={"overview": OVERVIEW, "data": {"href": "./d.parquet", "roles": ["data"]}}
    )
    clip = parquet_to_clip(document, MapView((0, 0, 1, 1)))
    assert [asset.href for asset in clip] == [f"{BASE}/d.parquet"]
    assert has_parquet(document.loadable())


def make_item_doc(assets):
    return {
        "type": "Feature",
        "id": "a",
        "properties": {"title": "Item a"},
        "geometry": None,
        "links": [],
        "assets": assets,
    }


def _census():
    """A collection like the Argentine census: two tables, then the tracts, with shared columns."""
    assets = {
        name: {"href": f"./{name}.parquet", "type": "application/x-parquet", "roles": ["data"]}
        for name in ("metadata", "census-data", "radios")
    }
    assets["overview"] = {
        "href": "./overview.pmtiles",
        "type": "application/vnd.pmtiles",
        "roles": ["data"],
    }
    columns = [{"name": "COD_2022", "type": "string"}, {"name": "geometry", "type": "binary"}]
    return _collection(assets=assets, columns=columns)


def test_pick_targets_puts_geoparquet_before_a_table():
    table = _file("parquet", "labels", tabular=True)
    spatial = _file("parquet", "tracts")
    assert pick_targets((table, spatial), duckdb_ok=True).load is spatial
    # A document with tables alone still loads one.
    assert pick_targets((table,), duckdb_ok=True).load is table
    # The format order stays: a table comes before a GeoJSON file.
    geojson = _file("geojson")
    assert pick_targets((table, geojson), duckdb_ok=True).load is table


def test_needs_probe_lists_two_or_more_single_geoparquet_files():
    census = _census()
    assert needs_probe(census) == tuple(
        f"{BASE}/{name}.parquet" for name in ("metadata", "census-data", "radios")
    )
    # One file that no table:columns describe can be an index of items.
    one = _collection(assets={"data": {"href": "./a.parquet", "type": PARQUET}})
    assert needs_probe(one) == (f"{BASE}/a.parquet",)
    columns = [{"name": "geometry", "type": "geometry"}]
    described = _collection(
        assets={"data": {"href": "./a.parquet", "type": PARQUET, "table:columns": columns}}
    )
    assert needs_probe(described) == ()
    many = _collection(
        assets={f"f{i}": {"href": f"./{i}.parquet", "type": PARQUET} for i in range(12)}
    )
    assert len(needs_probe(many)) == loadable.MAX_PROBES
    # A partitioned asset reads many files, so the window reads only the single file.
    globbed = _collection(
        assets={
            "a": {"href": "./a.parquet", "type": PARQUET},
            "b": {"href": "./b/*.parquet", "type": PARQUET},
        }
    )
    assert needs_probe(globbed) == (f"{BASE}/a.parquet",)


def test_with_kinds_makes_load_full_data_take_the_tracts():
    census = _census()
    before = pick_targets(census.loadable(), duckdb_ok=True)
    assert before.load is not None
    assert before.load.title == "metadata"
    kinds: dict[str, ParquetKind] = {
        f"{BASE}/metadata.parquet": "table",
        f"{BASE}/census-data.parquet": "table",
        f"{BASE}/radios.parquet": "features",
    }
    probed = with_kinds(census, kinds)
    after = pick_targets(probed.loadable(), duckdb_ok=True)
    assert after.load is not None
    assert after.load.title == "radios"
    assert after.view is not None
    assert after.view.format == "pmtiles"
    tables = {asset.key: asset.tabular for asset in probed.assets}
    assert tables == {"metadata": True, "census-data": True, "radios": False, "overview": False}
    # A file the read left out keeps what the catalog says.
    assert with_kinds(census, {}).assets == census.assets


def test_an_index_of_items_leaves_the_buttons_and_gives_the_items():
    # A quarter of the Sentinel-2 mosaics: its data file is a stac-geoparquet
    # index of the band COGs, next to an overview COG.
    item = read_document(
        {
            "type": "Feature",
            "id": "2025.Q4",
            "bbox": [-180, -90, 180, 90],
            "properties": {"datetime": "2025-10-01T00:00:00Z"},
            "assets": {
                "data": {"href": "./items.parquet", "type": PARQUET, "roles": ["data"]},
                "overview": {"href": "./overview.tif", "type": COG, "roles": ["overview"]},
            },
            "links": [],
        },
        f"{BASE}/2025.Q4.json",
    )
    assert needs_probe(item) == (f"{BASE}/items.parquet",)
    assert not has_item_files(item)
    marked = with_kinds(item, {f"{BASE}/items.parquet": "index"})
    targets = pick_targets(marked.loadable(), duckdb_ok=True)
    assert targets.load is None
    assert targets.view is not None
    assert targets.view.title == "overview"
    assert has_item_files(marked)
    assert uses_preview(marked, targets.view)


def test_table_columns_with_assets_and_links_mark_an_index():
    columns = [{"name": name} for name in ("id", "geometry", "bbox", "assets", "links")]
    collection = _collection(
        assets={
            "quads": {"href": "./naip.parquet", "type": PARQUET, "roles": ["data"]},
            "preview": {"href": "./national.tif", "type": COG, "roles": ["overview"]},
        },
        columns=columns,
    )
    (quads,) = [asset for asset in collection.assets if asset.key == "quads"]
    assert quads.index
    assert needs_probe(collection) == ()
    assert [item.title for item in collection.loadable()] == ["preview"]
    assert has_item_files(collection)


def test_an_item_takes_the_schemes_before_its_index_globs():
    schemes = {"coop": {"type": "custom-s3", "platform": "https://data.source.coop", "bucket": "b"}}
    base = "https://data.source.coop/b/s2"
    collection = read_document(
        {
            "type": "Collection",
            "id": "c",
            "partition:glob": "s3://b/s2/q=*/items.parquet",
            "table:columns": [{"name": name} for name in ("id", "bbox", "assets", "links")],
            "storage:schemes": schemes,
            "links": [],
        },
        f"{base}/collection.json",
    )
    item = read_document(
        {
            "type": "Feature",
            "id": "q1",
            "properties": {"datetime": None},
            "assets": {
                "rows": {
                    "href": "s3://b/s2/q=1/items.parquet",
                    "type": PARQUET,
                    "roles": ["data"],
                    "storage:refs": ["coop"],
                }
            },
            "links": [],
        },
        f"{base}/q=1/q1.json",
    )
    (rows,) = in_collection(item, collection).assets
    assert rows.href == f"{base}/q=1/items.parquet"
    assert rows.index
    # The globs alone miss the AWS fallback href of the bare item.
    assert not with_index_globs(item, index_globs(collection)).assets[0].index
