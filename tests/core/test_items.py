from __future__ import annotations

import functools
from datetime import UTC, datetime
from http.server import SimpleHTTPRequestHandler

import pytest

from portolan_registry_qgis.core import items, mirror, parquet_query
from portolan_registry_qgis.core.credits import Terms
from portolan_registry_qgis.core.dates import DateRange
from portolan_registry_qgis.core.items import ItemList, ListedItem
from portolan_registry_qgis.core.scope import Everything, MapView, Wanted
from portolan_registry_qgis.core.stac import Loadable, read_document
from tests.loopback import base_url, serve
from tests.stac_builders import make_item
from tests.tiles import EAST_AREA, WEST_VIEW

COG = "image/tiff; application=geotiff; profile=cloud-optimized"
# Item a is in the west and newest, b is in the east, c is in the west with
# no date, and d has no file to add.
ROWS = {
    "a": (11.0, "TIMESTAMPTZ '2024-05-12T00:00:00Z'", "'North survey'", 0.05),
    "b": (12.0, "TIMESTAMPTZ '2022-01-01T00:00:00Z'", "NULL", 10.0),
    "c": (11.0, "NULL", "'Undated'", "NULL"),
    "d": (11.0, "TIMESTAMPTZ '2025-01-01T00:00:00Z'", "'Thumbnail only'", "NULL"),
}


class _QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, format, *args):
        pass


@pytest.fixture(scope="module")
def served(tmp_path_factory, con):
    """Serve an index of four items with titles, a gsd, and dates."""
    folder = tmp_path_factory.mktemp("index")
    selects = []
    for key, (west, moment, title, gsd) in ROWS.items():
        south, east, north = 44.0, west + 0.64, 44.64
        image = (
            ""
            if key == "d"
            else f", 'image': {{'href': './{key}.tif', 'type': '{COG}', 'roles': ['data']}}"
        )
        selects.append(
            f"SELECT '{key}' AS id, {title}::VARCHAR AS title, {gsd}::DOUBLE AS gsd, "
            f"{moment}::TIMESTAMPTZ AS datetime, "
            f"{{'xmin': {west}::DOUBLE, 'ymin': {south}::DOUBLE, 'xmax': {east}::DOUBLE, "
            f"'ymax': {north}::DOUBLE}} AS bbox, "
            f"to_json({{'thumbnail': {{'href': './t.png', 'roles': ['thumbnail']}}{image}}}) "
            "AS assets, "
            f"[{{'rel': 'self', 'href': './{key}/{key}.json'}}]::STRUCT(rel VARCHAR, href VARCHAR)[] "
            "AS links"
        )
    con.execute(
        f"COPY ({' UNION ALL '.join(selects)}) TO '{folder / 'items.parquet'}' (FORMAT parquet)"
    )
    handler = functools.partial(_QuietHandler, directory=str(folder))
    with serve(handler) as server:
        yield base_url(server)


def _search(con, url, wanted):
    """Run the list and count queries over the index at ``url``, as the plugin does."""
    plan = parquet_query.read_plan(con, url)
    sql, params = items.list_query(plan, wanted)
    rows = con.execute(sql, [[url], *params]).fetchall()
    counted, counted_params = items.count_query(plan, wanted)
    matching = con.execute(counted, [[url], *counted_params]).fetchone()[0]
    total = con.execute(items.TOTAL_QUERY, [[url]]).fetchone()[0]
    context = mirror.IndexContext()
    found = [items.listed_item(tuple(row), source, context) for *row, source in rows]
    return [entry for entry in found if entry is not None], matching, total


def test_list_query_gives_the_items_newest_first(con, served):
    url = f"{served}/items.parquet"
    found, matching, total = _search(con, url, Wanted(Everything()))
    # Item d has no file to add, and the undated item c comes last.
    assert [entry.file.href for entry in found] == [
        f"{served}/a/a.tif",
        f"{served}/b/b.tif",
        f"{served}/c/c.tif",
    ]
    assert (matching, total) == (4, 4)
    first = found[0]
    assert first.title == "North survey"
    assert first.gsd == pytest.approx(0.05)
    assert first.start == datetime(2024, 5, 12, tzinfo=UTC)
    assert first.bbox == (11.0, 44.0, 11.64, 44.64)
    # An item without a title takes its ID.
    assert found[1].title == "b"
    assert found[2].start is None


def test_list_query_keeps_the_area_and_the_dates(con, served):
    url = f"{served}/items.parquet"
    west, matching, total = _search(con, url, Wanted(WEST_VIEW))
    assert [entry.title for entry in west] == ["North survey", "Undated"]
    assert (matching, total) == (3, 4)
    east, matching, _ = _search(con, url, Wanted(EAST_AREA))
    assert [entry.title for entry in east] == ["b"]
    assert matching == 1
    dated, matching, _ = _search(
        con, url, Wanted(Everything(), DateRange(2024, 2025, keep_undated=False))
    )
    assert [entry.title for entry in dated] == ["North survey"]
    assert matching == 2


def test_list_query_orders_equal_dates_by_id(con, tmp_path):
    selects = [
        f"SELECT '{key}' AS id, TIMESTAMPTZ '2024-05-12T00:00:00Z' AS datetime, "
        "{'xmin': 11.0::DOUBLE, 'ymin': 44.0::DOUBLE, 'xmax': 11.5::DOUBLE, "
        "'ymax': 44.5::DOUBLE} AS bbox, "
        f"to_json({{'image': {{'href': 'https://x.test/{key}.tif', 'type': '{COG}', "
        "'roles': ['data']}}) AS assets, "
        "[]::STRUCT(rel VARCHAR, href VARCHAR)[] AS links"
        for key in ("z", "m", "y")
    ]
    path = str(tmp_path / "items.parquet")
    con.execute(f"COPY ({' UNION ALL '.join(selects)}) TO '{path}' (FORMAT parquet)")
    found, _, _ = _search(con, path, Wanted(Everything()))
    assert [entry.title for entry in found] == ["m", "y", "z"]


def test_list_query_keeps_the_area_across_the_antimeridian(con, tmp_path):
    # Fiji sits on both sides of 180°, Italy on neither, and one item crosses it.
    boxes = {"east": (178.0, 179.0), "west": (-179.5, -178.5), "across": (179.5, -179.5)}
    boxes["italy"] = (11.0, 12.0)
    selects = [
        f"SELECT '{key}' AS id, NULL::TIMESTAMPTZ AS datetime, "
        f"{{'xmin': {west}::DOUBLE, 'ymin': -18.0::DOUBLE, 'xmax': {east}::DOUBLE, "
        "'ymax': -17.0::DOUBLE} AS bbox, "
        f"to_json({{'image': {{'href': 'https://x.test/{key}.tif', 'type': '{COG}', "
        "'roles': ['data']}}) AS assets, "
        "[]::STRUCT(rel VARCHAR, href VARCHAR)[] AS links"
        for key, (west, east) in boxes.items()
    ]
    path = str(tmp_path / "items.parquet")
    con.execute(f"COPY ({' UNION ALL '.join(selects)}) TO '{path}' (FORMAT parquet)")
    fiji = MapView((177.0, -19.0, -178.0, -16.0))
    found, matching, total = _search(con, path, Wanted(fiji))
    assert sorted(entry.title for entry in found) == ["across", "east", "west"]
    assert (matching, total) == (3, 4)
    # A view past 180° wraps to the same place.
    past, matching, _ = _search(con, path, Wanted(MapView((177.0, -19.0, 182.0, -16.0))))
    assert sorted(entry.title for entry in past) == ["across", "east", "west"]
    assert matching == 3


def test_listed_item_needs_an_item_url_below_sub_catalogs():
    # A nested index row with a relative href and no self link has no safe base.
    assets = '{"image": {"href": "./a.tif", "type": "image/tiff", "roles": ["data"]}}'
    row = (
        11.0,
        44.0,
        11.64,
        44.64,
        None,
        None,
        assets,
        "[]",
        "a",
        "2025-03-04T05:06:07Z",
        None,
        None,
        None,
        None,
        None,
    )
    nested = mirror.IndexContext(nested=True)
    with pytest.raises(mirror.UnresolvedHrefError):
        items.listed_item(row, "https://x.test/c/items.parquet", nested)
    flat = items.listed_item(row, "https://x.test/c/items.parquet", mirror.IndexContext())
    assert flat is not None
    assert flat.file.href == "https://x.test/c/a.tif"
    assert flat.file.asset is not None
    assert flat.file.asset.updated == "2025-03-04T05:06:07Z"
    # An absolute href needs no item URL.
    absolute = assets.replace("./a.tif", "https://y.test/a.tif")
    entry = items.listed_item((*row[:6], absolute, *row[7:]), "https://x.test/c/i.parquet", nested)
    assert entry is not None
    assert entry.file.href == "https://y.test/a.tif"


def test_listed_item_keeps_the_license_and_the_makers_of_its_row():
    assets = '{"image": {"href": "./a.tif", "type": "image/tiff", "roles": ["data"]}}'
    providers = '[{"name": "Survey", "roles": ["producer"]}]'
    links = '[{"rel": "license", "href": "https://x.test/terms"}, {"rel": "root", "href": "/"}]'
    row = (11.0, 44.0, 11.64, 44.64, None, None, assets, links, "a", None)
    credit = ("CC-BY-NC-4.0", providers, "By Survey")
    url = "https://x.test/c/items.parquet"
    entry = items.listed_item((*row, *credit, None, None), url, mirror.IndexContext())
    assert entry is not None
    assert entry.document is not None
    assert entry.document.license == "CC-BY-NC-4.0"
    assert [maker.name for maker in entry.document.providers] == ["Survey"]
    assert [link.href for link in entry.document.links] == ["https://x.test/terms"]
    assert entry.document.attribution == "By Survey"
    blank = items.listed_item((*row, *credit, None, float("nan")), url, mirror.IndexContext())
    assert blank is not None
    assert blank.gsd is None
    file = mirror.row_file((*row, *credit), url, Wanted(Everything()))
    assert file is not None
    assert file.terms == Terms(("Survey",), "CC-BY-NC-4.0", "https://x.test/terms", "By Survey")
    bare = mirror.row_file((*row[:7], "[]", *row[8:], None, None, None), url, Wanted(Everything()))
    assert bare is not None
    assert bare.terms is None


def test_listed_item_takes_the_storage_schemes_of_the_index():
    assets = (
        '{"image": {"href": "s3://tiles/a.tif", "type": "image/tiff", "roles": ["data"],'
        ' "storage:refs": ["store"]}}'
    )
    row = (
        11.0,
        44.0,
        11.64,
        44.64,
        None,
        None,
        assets,
        "[]",
        "a",
        "2025-03-04T05:06:07Z",
        None,
        None,
        None,
        None,
        None,
    )
    schemes = {"store": {"type": "custom-s3", "platform": "https://store.test", "bucket": "tiles"}}
    url = "https://x.test/c/items.parquet"
    entry = items.listed_item(row, url, mirror.IndexContext(schemes=schemes))
    assert entry is not None
    assert entry.file.href == "https://store.test/tiles/a.tif"
    bare = items.listed_item(row, url, mirror.IndexContext())
    assert bare is not None
    assert bare.file.href == "https://tiles.s3.amazonaws.com/a.tif"


def _item(key, west, **properties):
    bbox = [west, 44.0, west + 0.64, 44.64]
    raw = make_item(
        key,
        bbox,
        properties={"datetime": None, **properties},
        assets={"image": {"href": f"./{key}.tif", "type": COG, "roles": ["data"]}},
    )
    return read_document(raw, f"https://x.test/c/{key}/{key}.json")


def test_item_entry_and_the_filters():
    item = _item("a", 11.0, datetime="2024-05-12T00:00:00Z", gsd=0.3, title="North")
    entry = items.item_entry(item)
    assert entry is not None
    assert entry.title == "North"
    assert entry.gsd == pytest.approx(0.3)
    assert entry.file.href == "https://x.test/c/a/a.tif"
    assert items.is_wanted(entry, Wanted(WEST_VIEW))
    assert not items.is_wanted(entry, Wanted(EAST_AREA))
    assert not items.is_wanted(entry, Wanted(Everything(), DateRange(2020, 2021)))
    empty = read_document(make_item("e", [11.0, 44.0, 11.6, 44.6]), "https://x.test/c/e.json")
    assert items.item_entry(empty) is None


def _entry(title, start=None, end=None, gsd=None):
    file = Loadable(f"https://x.test/{title}.tif", title, "cog")
    return ListedItem(title, file, None, start, end, gsd)


def test_newest_first_puts_the_undated_items_last():
    old = _entry("old", datetime(2020, 1, 1, tzinfo=UTC))
    new = _entry("new", datetime(2019, 1, 1, tzinfo=UTC), datetime(2024, 1, 1, tzinfo=UTC))
    undated = _entry("undated")
    assert [entry.title for entry in items.newest_first([undated, old, new])] == [
        "new",
        "old",
        "undated",
    ]


@pytest.mark.parametrize(
    ("meters", "expected"),
    [
        (0.05, "5 cm"),
        (0.003, "1 cm"),
        (0.3, "30 cm"),
        (1.0, "1 m"),
        (1.5, "1.5 m"),
        (10.0, "10 m"),
        (30.4, "30 m"),
    ],
)
def test_gsd_label(meters, expected):
    assert items.gsd_label(meters) == expected


def test_row_text_joins_the_date_the_name_and_the_gsd():
    moment = datetime(2024, 5, 12, tzinfo=UTC)
    assert items.row_text(_entry("North", moment, moment, 0.05)) == "2024-05-12 · North · 5 cm"
    assert items.row_text(_entry("Plain")) == "Plain"


@pytest.mark.parametrize(
    ("area", "years", "expected"),
    [
        (None, None, "19,336 items"),
        ("the map extent", None, "37 items in the map extent, of 19,336"),
        (None, "2020-2026", "37 items from 2020-2026, of 19,336"),
        ("the drawn area", "2020", "37 items in the drawn area from 2020, of 19,336"),
    ],
)
def test_heading_names_the_filter_and_the_total(area, years, expected):
    found = ItemList(tuple(_entry(str(i)) for i in range(37)), 37, 19336)
    assert items.heading(found, area, years) == expected


def test_heading_of_one_item_and_of_a_capped_list():
    one = ItemList((_entry("a"),), 1, 1)
    assert items.heading(one, None, None) == "1 item"
    assert items.heading(one, "the map extent", None) == "1 item in the map extent, of 1"
    capped = ItemList((_entry("a"), _entry("b")), 12000, 19336)
    assert capped.capped
    assert items.heading(capped, "the map extent", None) == (
        "12,000 items in the map extent, of 19,336. The list shows the newest 2."
    )
    # A paged list has no listed items yet, so it gives the count only.
    assert items.heading(ItemList((), 2, 2), None, None) == "2 items"


def test_heading_says_when_the_walk_stopped_at_its_limit():
    stopped = ItemList((_entry("a"),), 1, 4950, stopped_after=5000)
    assert items.heading(stopped, None, None) == (
        "4,950 items. The plugin stopped after 5,000 documents. The collection can hold more items."
    )
    both = ItemList((_entry("a"),), 3, 4950, stopped_after=5000)
    assert items.heading(both, "the map extent", None) == (
        "3 items in the map extent, of 4,950. The list shows the newest 1. "
        "The plugin stopped after 5,000 documents. The collection can hold more items."
    )
