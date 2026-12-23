from __future__ import annotations

import dataclasses
import functools
import json
import tracemalloc
from datetime import UTC, datetime
from http.server import SimpleHTTPRequestHandler

import pytest

from portolan_registry_qgis.core import mirror, parquet_query
from portolan_registry_qgis.core.dates import DASH, DateRange
from portolan_registry_qgis.core.geoparquet import plan_read
from portolan_registry_qgis.core.provenance import SourceFile
from portolan_registry_qgis.core.scope import Area, Everything, MapView, Wanted
from portolan_registry_qgis.core.stac import Asset, read_document
from tests.loopback import base_url, serve
from tests.stac_builders import make_collection
from tests.tiles import EAST_AREA, TRIANGLE, WEST_VIEW

BASE = "https://x.test/tiles"
COG = "image/tiff; application=geotiff; profile=cloud-optimized"
STRUCT_BBOX = "STRUCT(xmin DOUBLE, ymin DOUBLE, xmax DOUBLE, ymax DOUBLE)"


def _collection(**extra):
    return read_document(
        {
            "type": "Collection",
            "id": "tiles",
            "links": [
                {"rel": "item", "href": "./a/a.json"},
                {"rel": "item", "href": "./b.json"},
                {"rel": "item", "href": "./a/again/a.json"},
                {"rel": "child", "href": "./sub/catalog.json"},
            ],
            **extra,
        },
        f"{BASE}/collection.json",
    )


def _asset(key, roles=("data",), fmt="cog"):
    return Asset(key, f"{BASE}/{key}.tif", None, None, roles, None, None, fmt)


def test_mirror_href():
    assets = {
        "data": {"href": "./x.parquet", "roles": ["data"]},
        "mirror": {"href": "./items.parquet", "roles": ["collection-mirror"]},
    }
    assert mirror.mirror_href(_collection(assets=assets)) == f"{BASE}/items.parquet"
    assert mirror.mirror_href(_collection()) is None


def _linked(*links):
    return read_document(
        {"type": "Catalog", "id": "event", "links": list(links)}, f"{BASE}/catalog.json"
    )


def test_mirror_href_reads_a_parquet_items_link():
    parquet = {"rel": "items", "href": "./items.parquet", "type": "application/vnd.apache.parquet"}
    untyped = {"rel": "items", "href": "./index.parquet"}
    endpoint = {"rel": "items", "href": "./items", "type": "application/geo+json"}
    assert mirror.mirror_href(_linked(parquet)) == f"{BASE}/items.parquet"
    assert mirror.mirror_href(_linked(untyped)) == f"{BASE}/index.parquet"
    assert mirror.mirror_href(_linked(endpoint)) is None
    # The asset comes before the link.
    assets = {"mirror": {"href": "./asset.parquet", "roles": ["collection-mirror"]}}
    assert mirror.mirror_href(_collection(assets=assets, links=[parquet])) == (
        f"{BASE}/asset.parquet"
    )


def test_item_documents_come_from_the_item_links():
    assert mirror.item_documents(_collection()) == {
        "a": f"{BASE}/a/a.json",
        "b": f"{BASE}/b.json",
    }


def test_cog_href_takes_the_first_cog_data_asset():
    thumbnail = _asset("thumb", roles=("thumbnail",))
    table = _asset("table", fmt="parquet")
    assert mirror.cog_href([thumbnail, table, _asset("a"), _asset("b")]) == f"{BASE}/a.tif"
    assert mirror.cog_href([thumbnail, table]) is None


def _plan(**types):
    return plan_read(list(types.items()), None)


def test_mirror_query_reads_a_list_bbox():
    plan = _plan(bbox="DOUBLE[]", assets="STRUCT(a STRUCT(href VARCHAR))")
    sql, params = mirror.mirror_query(plan, WEST_VIEW)
    assert "bbox[1]" in sql
    assert "links" not in sql
    assert "NULL, NULL, NULL FROM" in sql
    assert params == [11.5, 10.9, 10.9, 11.5, 43.9, 44.7]


def test_mirror_query_reads_a_struct_bbox():
    plan = _plan(id="VARCHAR", bbox=STRUCT_BBOX, assets="JSON", links="JSON")
    sql, params = mirror.mirror_query(plan, Everything())
    assert '"bbox"."xmin"' in sql
    assert 'to_json(links), "id"' in sql
    assert "WHERE" not in sql
    assert params == []
    # A table has no covering in its plan. The struct still counts.
    table = _plan(bbox=STRUCT_BBOX, assets="JSON")
    assert table.covering is None
    assert '"bbox"."ymax"' in mirror.mirror_query(table, Everything())[0]


def test_mirror_query_tests_the_area_against_the_geometry():
    plan = _plan(bbox=STRUCT_BBOX, assets="JSON", geometry="BLOB")
    sql, params = mirror.mirror_query(plan, EAST_AREA)
    assert 'ST_Intersects(ST_GeomFromWKB("geometry"), ST_GeomFromText(?))' in sql
    assert params[-1] == EAST_AREA.wkt
    # A map view tests the box only.
    assert "ST_Intersects" not in mirror.mirror_query(plan, WEST_VIEW)[0]
    # A box across the antimeridian tests the longitudes on each side, and no geometry.
    across = MapView((170.0, -10.0, -170.0, 10.0))
    sql, params = mirror.mirror_query(plan, across)
    assert sql.count("THEN TRUE") == 2
    assert params == [180.0, 170.0, 170.0, 180.0, -170.0, -180.0, -180.0, -170.0, -10.0, 10.0]
    wrapped = Area("POLYGON((170 -10,190 -10,190 10,170 10,170 -10))", (170.0, -10.0, 190.0, 10.0))
    assert "ST_Intersects" not in mirror.mirror_query(plan, wrapped)[0]


def test_mirror_query_needs_bbox_and_assets():
    with pytest.raises(ValueError, match="no bbox or assets"):
        mirror.mirror_query(_plan(id="VARCHAR"), Everything())
    with pytest.raises(ValueError, match="no bbox or assets"):
        mirror.mirror_query(_plan(bbox="DOUBLE[]"), Everything())


@pytest.mark.parametrize(
    ("links", "expected"),
    [
        ([{"rel": "self", "href": "./a/a.json"}], f"{BASE}/a/a.json"),
        # The first self link with an href wins.
        ([{"rel": "self"}, {"rel": "self", "href": "b.json"}], f"{BASE}/b.json"),
        ([{"rel": "self", "href": ""}], None),
        ([{"rel": "parent", "href": "x.json"}, "x"], None),
        (None, None),
    ],
)
def test_self_href(links, expected):
    assert mirror.self_href(links, f"{BASE}/items.parquet") == expected


def test_self_href_that_cannot_resolve(monkeypatch):
    def refuse(_href, _base):
        msg = "bad"
        raise ValueError(msg)

    monkeypatch.setattr(mirror, "asset_href", refuse)
    assert mirror.self_href([{"rel": "self", "href": "a.json"}], BASE) is None


def test_row_file():
    url = f"{BASE}/items.parquet"
    assets = json.dumps({"image": {"href": "./a.tif", "type": COG, "roles": ["data"]}})
    row = (11.0, 44.0, 11.64, 44.64, 0.0, 86400.0, assets, "[]", "a", None)
    items = {"a": f"{BASE}/a/a.json"}
    found = mirror.row_file(row, url, Everything(), mirror.IndexContext(items))
    assert found == mirror.ItemFile(
        f"{BASE}/a/a.tif",
        (11.0, 44.0, 11.64, 44.64),
        datetime(1970, 1, 1, tzinfo=UTC),
        datetime(1970, 1, 2, tzinfo=UTC),
    )
    against_file = mirror.row_file(row, url, Everything())
    assert against_file is not None
    assert against_file.href == f"{BASE}/a.tif"
    # A row out of the scope gives nothing. The query keeps rows across 180°.
    assert mirror.row_file(row, url, EAST_AREA, mirror.IndexContext(items)) is None
    # A row with no bbox numbers, no dates, and no ID stays, against the file.
    blank = (None, None, None, None, None, None, assets, "not json", None, None)
    assert mirror.row_file(blank, url, EAST_AREA, mirror.IndexContext(items)) == mirror.ItemFile(
        f"{BASE}/a.tif", None, None, None
    )
    assert (
        mirror.row_file(
            (*row[:6], "[]", None, "a", None), url, Everything(), mirror.IndexContext(items)
        )
        is None
    )


@pytest.fixture(scope="module")
def served(tmp_path_factory, con):
    """Write the stac-geoparquet mirror of two COG items, as in the in-QGIS catalog.

    Item ``a`` has no ``self`` link, as in the GHSL mirror. Item ``b`` names
    its document in a ``self`` link relative to the file.
    """
    folder = tmp_path_factory.mktemp("tiles")
    rows = []
    for key, west in (("a", 11.0), ("b", 12.0)):
        south, east, north = 44.0, west + 0.64, 44.64
        links = "[]" if key == "a" else f"[{{'rel': 'self', 'href': './{key}/{key}.json'}}]"
        rows.append(
            f"SELECT '{key}' AS id, "
            f"{{'xmin': {west}, 'ymin': {south}, 'xmax': {east}, 'ymax': {north}}} AS bbox, "
            f"ST_MakeEnvelope({west}, {south}, {east}, {north}) AS geometry, "
            f"{{'thumbnail': {{'href': '../logo.png', 'type': 'image/png', 'roles': ['thumbnail']}}, "
            f"'image': {{'href': './{key}.tif', 'type': 'image/tiff; application=geotiff', "
            f"'roles': ['data']}}}} AS assets, "
            f"{links}::STRUCT(rel VARCHAR, href VARCHAR)[] AS links"
        )
    path = folder / "items.parquet"
    con.execute(f"COPY ({' UNION ALL '.join(rows)}) TO '{path}' (FORMAT parquet)")
    con.execute(f"COPY (SELECT 1 AS id) TO '{folder / 'plain.parquet'}' (FORMAT parquet)")
    # An asset href must be HTTP to have a format, so DuckDB reads the file
    # from a server on loopback. DuckDB needs no range support.
    handler = functools.partial(_QuietHandler, directory=str(folder))
    with serve(handler) as server:
        yield base_url(server)


def test_mirror_query_keeps_the_rows_that_an_area_cannot_test(con, tmp_path):
    # The triangle holds "in". "out" meets only its envelope. "none" has no
    # bbox, and "shifted" lies 360° east of "in", so neither has a geometry test.
    boxes = {
        "in": "{'xmin': 11.5, 'ymin': 44.5, 'xmax': 11.6, 'ymax': 44.6}",
        "out": "{'xmin': 12.1, 'ymin': 44.3, 'xmax': 12.3, 'ymax': 44.4}",
        "none": "NULL",
        "shifted": "{'xmin': 371.5, 'ymin': 44.5, 'xmax': 371.6, 'ymax': 44.6}",
    }
    selects = [
        f"SELECT '{key}' AS id, {box}::STRUCT(xmin DOUBLE, ymin DOUBLE, xmax DOUBLE, ymax DOUBLE)"
        " AS bbox, "
        + (
            "NULL::GEOMETRY"
            if box == "NULL"
            else f"ST_MakeEnvelope({box}.xmin, {box}.ymin, {box}.xmax, {box}.ymax)"
        )
        + " AS geometry, '{}' AS assets"
        for key, box in boxes.items()
    ]
    path = str(tmp_path / "items.parquet")
    con.execute(f"COPY ({' UNION ALL '.join(selects)}) TO '{path}' (FORMAT parquet)")
    plan = parquet_query.read_plan(con, path)
    assert plan.has_geometry
    sql, params = mirror.mirror_query(plan, TRIANGLE)
    found = {row[8] for row in con.execute(sql, [path, *params]).fetchall()}
    assert found == {"in", "none", "shifted"}


def _linking(served, *links):
    """Return a collection at the served folder with the given links."""
    raw = {"type": "Collection", "id": "c", "links": [dict(link) for link in links]}
    return read_document(raw, f"{served}/collection.json")


ITEM_A = {"rel": "item", "href": "./a/a.json"}
ITEM_B = {"rel": "item", "href": "./b/b.json"}
YEAR_CATALOG = {"rel": "child", "href": "./2020/catalog.json"}


class _QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, format, *args):
        pass


@pytest.mark.parametrize(
    ("scope", "keys"),
    [
        pytest.param(Everything(), ("a", "b"), id="everything"),
        pytest.param(WEST_VIEW, ("a",), id="west-view"),
        pytest.param(EAST_AREA, ("b",), id="east-area"),
        # DuckDB tests the item geometry against the polygon, not its envelope.
        pytest.param(TRIANGLE, ("a",), id="triangle"),
    ],
)
def test_mirror_files(con, served, scope, keys):
    collection = _linking(served, ITEM_A, ITEM_B)
    files = mirror.mirror_files(con, f"{served}/items.parquet", Wanted(scope), document=collection)
    assert [file.href for file in files] == [f"{served}/{key}/{key}.tif" for key in keys]
    # The fixture items have no dates.
    assert all(file.start is None and file.end is None for file in files)


def test_a_mirror_without_self_links_resolves_against_the_items(con, served):
    # The GHSL mirror stores "./<file>.tif" relative to each item and no self
    # link. Resolved against the mirror file, the href gave HTTP 404.
    wrong = mirror.mirror_files(con, f"{served}/items.parquet", Wanted(Everything()))
    assert [file.href for file in wrong] == [f"{served}/a.tif", f"{served}/b/b.tif"]


def test_a_nested_mirror_needs_an_item_url_for_a_relative_href(con, served):
    # Item a has no self link and "./a.tif". Below a sub-catalog, the mirror
    # file is no base for it, so the caller walks the items instead.
    url = f"{served}/items.parquet"
    with pytest.raises(mirror.UnresolvedHrefError, match="no item URL"):
        mirror.mirror_files(con, url, Wanted(Everything()), document=_linking(served, YEAR_CATALOG))
    # An item link gives item a its URL. Item b has a self link.
    linked = _linking(served, YEAR_CATALOG, ITEM_A)
    files = mirror.mirror_files(con, url, Wanted(Everything()), document=linked)
    assert [file.href for file in files] == [f"{served}/a/a.tif", f"{served}/b/b.tif"]


def test_row_file_takes_the_storage_schemes_of_the_index():
    assets = json.dumps(
        {
            "image": {
                "href": "s3://tge-labs/s2/a.tif",
                "type": COG,
                "roles": ["data"],
                "storage:refs": ["source-coop"],
            }
        }
    )
    row = (11.0, 44.0, 11.64, 44.64, None, None, assets, "[]", "a", None)
    schemes = {
        "source-coop": {
            "type": "custom-s3",
            "platform": "https://data.source.coop",
            "bucket": "tge-labs",
        }
    }
    url = f"{BASE}/items.parquet"
    found = mirror.row_file(row, url, Everything(), mirror.IndexContext(schemes=schemes))
    assert found is not None
    assert found.href == "https://data.source.coop/tge-labs/s2/a.tif"
    plain = mirror.row_file(row, url, Everything())
    assert plain is not None
    assert plain.href == "https://tge-labs.s3.amazonaws.com/s2/a.tif"
    collection = read_document(
        {**make_collection("c"), "storage:schemes": schemes}, f"{BASE}/collection.json"
    )
    assert mirror.index_context(collection).schemes == schemes


def test_row_file_of_a_nested_item_with_an_absolute_href():
    assets = json.dumps({"image": {"href": "https://y.test/a.tif", "type": COG, "roles": ["data"]}})
    row = (11.0, 44.0, 11.64, 44.64, None, None, assets, "[]", "a", None)
    found = mirror.row_file(
        row, f"{BASE}/items.parquet", Everything(), mirror.IndexContext(nested=True)
    )
    assert found is not None
    assert found.href == "https://y.test/a.tif"


@pytest.mark.parametrize(
    ("column", "expected"),
    [
        ("TIMESTAMPTZ '2025-03-04T05:06:07Z' AS updated", "2025-03-04T05:06:07Z"),
        ("TIMESTAMP '2025-03-04 05:06:07' AS updated", "2025-03-04T05:06:07Z"),
        ("'2025-03-04T05:06:07Z' AS updated", "2025-03-04T05:06:07Z"),
        ("NULL::TIMESTAMPTZ AS updated", None),
        ("'' AS updated", None),
        ("1 AS other", None),
    ],
)
def test_the_files_of_a_mirror_keep_the_update_time_of_their_item(con, tmp_path, column, expected):
    assets = json.dumps({"image": {"href": "https://y.test/a.tif", "type": COG, "roles": ["data"]}})
    path = tmp_path / "items.parquet"
    con.execute(
        f"COPY (SELECT 'a' AS id, [11.0, 44.0, 11.64, 44.64] AS bbox, '{assets}'::JSON AS assets, "
        f"{column}) TO '{path}' (FORMAT parquet)"
    )
    (found,) = mirror.mirror_files(con, str(path), Wanted(Everything()))
    assert found.sources == (SourceFile("https://y.test/a.tif", "a", updated=expected),)


def test_nested_items():
    assert not mirror.nested_items(_linking(BASE, ITEM_A, ITEM_B))
    assert mirror.nested_items(_linking(BASE, YEAR_CATALOG))


def test_a_file_that_is_not_stac_geoparquet(con, served):
    with pytest.raises(ValueError, match="no bbox or assets"):
        mirror.mirror_files(con, f"{served}/plain.parquet", Wanted(Everything()))


def test_skipped_path():
    message = "Can't open /vsicurl/https://x.test/a.tif. Skipping it"
    assert mirror.skipped_path(message) == "/vsicurl/https://x.test/a.tif"
    assert mirror.skipped_path("Can't open /vsicurl/https://x.test/a.tif") is None
    assert mirror.skipped_path("Some other warning. Skipping it") is None
    assert mirror.skipped_path("") is None


def test_item_href_takes_a_cog_then_a_single_geoparquet_file():
    parquet = Asset("p", f"{BASE}/p.parquet", None, None, ("data",), None, None, "parquet")
    glob = Asset(
        "g",
        f"{BASE}/*.parquet",
        None,
        None,
        ("data",),
        None,
        None,
        "parquet",
        glob=f"{BASE}/*.parquet",
    )
    assert mirror.item_href([parquet, _asset("a")]) == f"{BASE}/a.tif"
    assert mirror.item_href([glob, parquet]) == f"{BASE}/p.parquet"
    assert mirror.item_href([glob]) is None


def test_split_files():
    hrefs = [f"{BASE}/a.tif", f"{BASE}/b.parquet", f"{BASE}/c.tif?x=1"]
    assert mirror.split_files(hrefs) == (
        [f"{BASE}/a.tif", f"{BASE}/c.tif?x=1"],
        [f"{BASE}/b.parquet"],
    )


@pytest.mark.parametrize(("keep", "clause"), [(True, "TRUE"), (False, "FALSE")])
def test_mirror_query_without_date_columns_sees_undated_items(keep, clause):
    plan = _plan(bbox=STRUCT_BBOX, assets="JSON")
    sql, params = mirror.mirror_query(plan, Everything(), DateRange(2020, keep_undated=keep))
    assert sql.endswith(f"WHERE {clause}")
    assert params == []


def test_mirror_query_with_an_inactive_range_adds_nothing():
    plan = _plan(bbox=STRUCT_BBOX, assets="JSON", datetime="TIMESTAMP WITH TIME ZONE")
    assert "WHERE" not in mirror.mirror_query(plan, Everything(), DateRange())[0]


def _dated_items(tmp_path):
    """Write items with a datetime, with a start and end, and with no date."""
    duckdb = pytest.importorskip("duckdb")
    con = duckdb.connect()
    rows = [
        ("old", "TIMESTAMPTZ '2010-06-01 00:00:00+00'", "NULL", "NULL"),
        ("new", "TIMESTAMPTZ '2022-06-01 00:00:00+00'", "NULL", "NULL"),
        (
            "span",
            "NULL",
            "TIMESTAMPTZ '2015-01-01 00:00:00+00'",
            "TIMESTAMPTZ '2021-01-01 00:00:00+00'",
        ),
        ("undated", "NULL", "NULL", "NULL"),
    ]
    selects = [
        f"SELECT '{key}' AS id, {{'xmin': 0.0, 'ymin': 0.0, 'xmax': 1.0, 'ymax': 1.0}} AS bbox, "
        f"{{'a': {{'href': './{key}.tif'}}}} AS assets, "
        f"{moment}::TIMESTAMPTZ AS datetime, {start}::TIMESTAMPTZ AS start_datetime, "
        f"{end}::TIMESTAMPTZ AS end_datetime"
        for key, moment, start, end in rows
    ]
    path = tmp_path / "items.parquet"
    con.execute(f"COPY ({' UNION ALL '.join(selects)}) TO '{path}' (FORMAT parquet)")
    return con, str(path)


@pytest.mark.parametrize(
    ("dates", "keys"),
    [
        pytest.param(DateRange(2020), ["new", "span", "undated"], id="since-2020"),
        pytest.param(DateRange(None, 2014), ["old", "undated"], id="until-2014"),
        pytest.param(DateRange(2016, 2016, keep_undated=False), ["span"], id="inside-span"),
        pytest.param(DateRange(keep_undated=False), ["old", "new", "span"], id="dated-only"),
        pytest.param(None, ["old", "new", "span", "undated"], id="no-range"),
    ],
)
def test_mirror_query_keeps_the_items_in_the_dates(tmp_path, dates, keys):
    con, path = _dated_items(tmp_path)
    plan = parquet_query.read_plan(con, path)
    sql, params = mirror.mirror_query(plan, Everything(), dates)
    found = [row[8] for row in con.execute(sql, [path, *params]).fetchall()]
    assert found == keys


def test_mirror_query_selects_the_start_and_end_of_each_item(tmp_path):
    con, path = _dated_items(tmp_path)
    sql, params = mirror.mirror_query(parquet_query.read_plan(con, path), Everything())
    dates = {row[8]: (row[4], row[5]) for row in con.execute(sql, [path, *params]).fetchall()}
    june_2010 = datetime(2010, 6, 1, tzinfo=UTC).timestamp()
    assert dates["old"] == (june_2010, june_2010)
    assert dates["span"] == (
        datetime(2015, 1, 1, tzinfo=UTC).timestamp(),
        datetime(2021, 1, 1, tzinfo=UTC).timestamp(),
    )
    assert dates["undated"] == (None, None)
    # A file with no date column selects NULL for both.
    undated = _plan(bbox=STRUCT_BBOX, assets="JSON")
    assert ", NULL, NULL, to_json(assets)" in mirror.mirror_query(undated, Everything())[0]


def _file(key, bbox, start=None, end=None):
    return mirror.ItemFile(f"{BASE}/{key}.tif", bbox, start, end)


def _year(year):
    return (
        datetime(year, 1, 1, tzinfo=UTC),
        datetime(year, 12, 31, 23, 59, 59, tzinfo=UTC),
    )


WORLD = (-180.0, -39.0, 180.0, 35.0)
TILES = [(float(west), 0.0, float(west) + 5.0, 5.0) for west in (0, 5, 10)]


def test_latest_period_keeps_the_latest_year_of_a_global_stack():
    files = [_file(f"extent-{year}", WORLD, *_year(year)) for year in (1996, 2025, 2010)]
    period = mirror.latest_period(files)
    assert period.files == (files[1],)
    assert period.dates == 3
    assert period.label == "2025"


def test_latest_period_keeps_every_tile_of_the_latest_year():
    files = [
        _file(f"{year}-{index}", tile, *_year(year))
        for year in (2020, 2022)
        for index, tile in enumerate(TILES)
    ]
    period = mirror.latest_period(files)
    assert period.files == tuple(files[3:])
    assert period.dates == 2
    assert period.label == "2022"


def test_latest_period_leaves_tiles_with_their_own_dates():
    # Elevation tiles: each footprint once, each with its own acquisition date.
    files = [
        _file(str(index), tile, datetime(2011 + index, 3, 4, tzinfo=UTC))
        for index, tile in enumerate(TILES)
    ]
    period = mirror.latest_period(files)
    assert period.files == tuple(files)
    assert period.dates == 1
    assert period.label == ""


def test_latest_period_keeps_the_tiles_that_do_not_repeat():
    # Tiles 0 and 1 repeat in 2020 and 2022. Tile 2 has one date.
    files = [
        _file("0-2020", TILES[0], *_year(2020)),
        _file("0-2022", TILES[0], *_year(2022)),
        _file("1-2020", TILES[1], *_year(2020)),
        _file("1-2022", TILES[1], *_year(2022)),
        _file("2-2015", TILES[2], *_year(2015)),
        _file("boxless", None, *_year(2010)),
    ]
    period = mirror.latest_period(files)
    assert period.files == (files[1], files[3], files[4], files[5])
    assert period.dates == 2
    assert period.label == "2022"


def test_latest_period_of_scenes_with_a_few_repeats_is_no_stack():
    # Drone scenes, as in OpenAerialMap: each footprint has its own date, and
    # a few footprints repeat. The older repeats go, and no notice shows.
    scenes = [
        _file(
            f"scene-{index}",
            (index, 0.0, index + 0.5, 0.5),
            datetime(2010 + index, 1, 22, tzinfo=UTC),
        )
        for index in range(10)
    ]
    repeat = _file("scene-0-again", scenes[0].bbox, datetime(2026, 9, 29, tzinfo=UTC))
    files = [*scenes, repeat]
    period = mirror.latest_period(files)
    assert period.files == (*scenes[1:], repeat)
    assert period.dates == 1
    assert period.label == ""


def test_latest_period_is_a_stack_at_half_of_the_footprints():
    files = [
        _file("0-2020", TILES[0], *_year(2020)),
        _file("0-2022", TILES[0], *_year(2022)),
        _file("1-2015", TILES[1], *_year(2015)),
    ]
    period = mirror.latest_period(files)
    assert period.files == (files[1], files[2])
    assert period.dates == 2
    assert period.label == "2022"
    assert mirror.STACK_SHARE == 0.5


def test_latest_period_takes_the_latest_date_of_each_footprint():
    files = [
        _file("0-2020", TILES[0], *_year(2020)),
        _file("0-2021", TILES[0], *_year(2021)),
        _file("1-2019", TILES[1], *_year(2019)),
        _file("1-2022", TILES[1], *_year(2022)),
    ]
    period = mirror.latest_period(files)
    assert period.files == (files[1], files[3])
    assert period.dates == 4
    assert period.label == f"2021{DASH}2022"


def test_latest_period_of_scenes_on_two_days():
    first = datetime(2026, 8, 1, 10, tzinfo=UTC)
    second = datetime(2026, 8, 11, 14, 44, tzinfo=UTC)
    files = [_file("before", TILES[0], first), _file("after", TILES[0], second)]
    period = mirror.latest_period(files)
    assert period.files == (files[1],)
    assert period.label == "2026-08-11"


def test_latest_period_puts_undated_files_first():
    files = [_file("undated", WORLD), _file("dated", WORLD, *_year(2001))]
    period = mirror.latest_period(files)
    assert period.files == (files[1],)
    assert period.dates == 2


def test_latest_period_of_one_file_and_of_files_without_a_bbox():
    one = [_file("a", WORLD, *_year(2001))]
    assert mirror.latest_period(one) == mirror.Period(tuple(one), 1, "")
    # Files without a bbox cannot repeat a footprint.
    boxless = [_file("a", None, *_year(2001)), _file("b", None, *_year(2002))]
    assert mirror.latest_period(boxless).files == tuple(boxless)
    assert mirror.latest_period([]) == mirror.Period((), 1, "")


@pytest.mark.parametrize(
    ("start", "end", "label"),
    [
        pytest.param(*_year(1985), "1985", id="one-year"),
        pytest.param(_year(2000)[0], _year(2004)[1], f"2000{DASH}2004", id="five-years"),
        pytest.param(
            datetime(2018, 1, 1, tzinfo=UTC),
            datetime(2019, 1, 1, tzinfo=UTC),
            "2018",
            id="to-jan-1",
        ),
        pytest.param(
            datetime(2024, 1, 1, tzinfo=UTC),
            datetime(2024, 3, 31, tzinfo=UTC),
            f"2024-01-01{DASH}2024-03-31",
            id="quarter",
        ),
        pytest.param(datetime(2026, 8, 11, 14, tzinfo=UTC), None, "2026-08-11", id="moment"),
        pytest.param(None, None, "", id="undated"),
    ],
)
def test_period_label(start, end, label):
    assert mirror.period_label(start, end) == label


def test_mirror_hrefs_lists_every_file_of_items_once():
    columns = [{"name": name} for name in ("id", "bbox", "assets", "links")]
    parquet = "application/vnd.apache.parquet"
    collection = _collection(
        assets={
            "mirror": {"href": "./items.parquet", "roles": ["collection-mirror"]},
            "quads": {"href": "./quads.parquet", "type": parquet, "table:columns": columns},
            "data": {"href": "./x.parquet", "type": parquet},
            "parts": {"href": "./year=*/items.parquet", "type": parquet, "table:columns": columns},
        },
        links=[{"rel": "items", "href": "./items.parquet", "type": parquet}],
    )
    # A partitioned index has no single file to read, so it stays out.
    assert mirror.mirror_hrefs(collection) == (f"{BASE}/items.parquet", f"{BASE}/quads.parquet")
    assert mirror.mirror_href(collection) == f"{BASE}/items.parquet"
    assert mirror.mirror_hrefs(_collection()) == ()


def _band(key, name=None, roles=("data",)):
    asset = _asset(key, roles=roles)
    return dataclasses.replace(asset, bands=(name,)) if name else asset


def test_item_href_prefers_a_visual_cog():
    visual = _band("tci", roles=("data", "visual"))
    assert mirror.item_href([_band("red"), visual]) == f"{BASE}/tci.tif"


def test_item_href_stacks_the_red_green_and_blue_bands():
    bands = [_band("B02", "blue"), _band("B03", "green"), _band("B04", "red"), _band("B08", "nir")]
    stack = mirror.item_href(bands)
    assert stack == "\t".join(f"{BASE}/{key}.tif" for key in ("B04", "B03", "B02"))
    assert mirror.band_files(stack or "") == [
        f"{BASE}/B04.tif",
        f"{BASE}/B03.tif",
        f"{BASE}/B02.tif",
    ]
    # The collection's item_assets give the names when the assets give none.
    plain = [_band("B02"), _band("B03"), _band("B04")]
    assert mirror.item_href(plain) == f"{BASE}/B02.tif"
    names = {"B02": ("blue",), "B03": ("green",), "B04": ("red",)}
    assert mirror.item_href(plain, names) == stack
    # Without all three colors, the first COG stays.
    assert mirror.item_href([_band("B04", "red"), _band("B03", "green")]) == f"{BASE}/B04.tif"


def test_split_files_keeps_a_band_stack_with_the_cogs():
    stack = f"{BASE}/r.tif\t{BASE}/g.tif\t{BASE}/b.tif"
    assert mirror.split_files([stack, f"{BASE}/t.parquet"]) == ([stack], [f"{BASE}/t.parquet"])


def test_row_file_reads_assets_stored_as_json_text():
    # The Sentinel-2 mosaics store each row's assets as a JSON string, which
    # to_json() returns as a quoted string.
    assets = {
        "B02": {"href": "https://y.test/B02.tif", "type": COG, "roles": ["data"]},
        "B03": {"href": "https://y.test/B03.tif", "type": COG, "roles": ["data"]},
        "B04": {"href": "https://y.test/B04.tif", "type": COG, "roles": ["data"]},
    }
    text = json.dumps(json.dumps(assets))
    row = (11.0, 44.0, 11.64, 44.64, None, None, text, json.dumps("[]"), "a", None)
    names = {"B02": ("blue",), "B03": ("green",), "B04": ("red",)}
    found = mirror.row_file(
        row, f"{BASE}/items.parquet", Everything(), mirror.IndexContext(names=names)
    )
    assert found is not None
    assert mirror.band_files(found.href) == [
        "https://y.test/B04.tif",
        "https://y.test/B03.tif",
        "https://y.test/B02.tif",
    ]


def test_mirror_files_follow_an_index_with_text_assets(con, tmp_path):
    assets = json.dumps(
        {"image": {"href": "https://y.test/a.tif", "type": COG, "roles": ["data", "visual"]}}
    ).replace("'", "''")
    path = tmp_path / "index.parquet"
    con.execute(
        f"COPY (SELECT 'a' AS id, [11.0, 44.0, 11.64, 44.64] AS bbox, '{assets}' AS assets, "
        f"[]::STRUCT(rel VARCHAR, href VARCHAR)[] AS links) TO '{path}' (FORMAT parquet)"
    )
    files = mirror.mirror_files(con, str(path), Wanted(Everything()))
    assert [file.href for file in files] == ["https://y.test/a.tif"]


def test_listed_files_read_many_indexes_in_one_query(con, tmp_path):
    # Each file resolves its relative hrefs against itself. The second file
    # has an extra column, which the union by name fills with NULL, and it
    # stores the update time as text.
    when = "2024-05-01T00:00:00Z"
    columns = (
        ("one", f", TIMESTAMPTZ '{when}' AS updated"),
        ("two", f", '{when}' AS updated, 'x' AS note"),
    )
    for name, extra in columns:
        folder = tmp_path / name
        folder.mkdir()
        assets = json.dumps({"image": {"href": "./a.tif", "type": COG, "roles": ["data"]}})
        con.execute(
            f"COPY (SELECT '{name}' AS id, [11.0, 44.0, 11.64, 44.64] AS bbox, "
            f"'{assets}' AS assets{extra}) TO '{folder / 'index.parquet'}' (FORMAT parquet)"
        )
    handler = functools.partial(_QuietHandler, directory=str(tmp_path))
    with serve(handler) as server:
        served = base_url(server)
        urls = [f"{served}/{name}/index.parquet" for name in ("one", "two")]
        files = mirror.listed_files(con, urls, Wanted(Everything()))
    assert sorted(file.href for file in files) == [f"{served}/one/a.tif", f"{served}/two/a.tif"]
    assert {file.sources[0].updated for file in files} == {when}


def test_mirror_files_holds_no_more_than_a_batch_of_rows(con, tmp_path):
    # 10,000 rows with 8 KB of links hold 80 MB as Python strings.
    path = str(tmp_path / "items.parquet")
    con.execute(
        "COPY (SELECT 'i' || i AS id, [0.0, 0.0, 1.0, 1.0] AS bbox, "
        f"{{'data': {{'href': '{BASE}/' || i || '.tif', 'type': '{COG}', 'roles': ['data']}}}} "
        "AS assets, [{'rel': 'via', 'href': repeat('x', 8000) || i}] AS links "
        f"FROM range(10000) t(i)) TO '{path}' (FORMAT parquet)"
    )
    tracemalloc.start()
    try:
        files = mirror.mirror_files(con, path, Wanted(Everything()))
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert len({file.href for file in files}) == 10_000
    assert peak < 40_000_000
