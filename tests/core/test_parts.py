from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from portolan_registry_qgis.core import mirror as mirror_module
from portolan_registry_qgis.core import parquet_query
from portolan_registry_qgis.core.credits import credit_of
from portolan_registry_qgis.core.dates import DateRange
from portolan_registry_qgis.core.geoparquet import plan_read
from portolan_registry_qgis.core.items import listed_item
from portolan_registry_qgis.core.loadable import has_item_files
from portolan_registry_qgis.core.mirror import wanted_query
from portolan_registry_qgis.core.parts import (
    MAX_WHOLE,
    holding_collection,
    linked_items,
    part_context,
)
from portolan_registry_qgis.core.scope import Everything, MapView, Wanted
from portolan_registry_qgis.core.stac import as_part, parent_href, read_document
from tests.stac_builders import make_catalog, make_collection, make_item

BASE = "https://x.test/lc"
PARQUET = "application/vnd.apache.parquet"
COG = "image/tiff; application=geotiff; profile=cloud-optimized"
ROOT = "https://x.test/catalog.json"
YEAR = f"{BASE}/2022/catalog.json"
ZONE = f"{BASE}/2022/east/catalog.json"
MIRROR = {"href": "./items.parquet", "roles": ["collection-mirror"]}


def _parent(href):
    return {"rel": "parent", "href": href}


def _items(*names):
    return [{"rel": "item", "href": f"./{name}/{name}.json"} for name in names]


def _documents(**mirror):
    """Return a collection with one year, which holds two zones of items."""
    provider = {"name": "Land Institute", "roles": ["producer"]}
    return {
        ROOT: make_catalog("root", ["./lc/collection.json"]),
        f"{BASE}/collection.json": make_collection(
            "lc",
            other_links=[_parent("../catalog.json"), {"rel": "child", "href": "2022/catalog.json"}],
            license="CC-BY-4.0",
            providers=[provider],
            assets={"mirror": {**MIRROR, **mirror}},
        ),
        YEAR: make_catalog(
            "2022",
            ["./west/catalog.json", "./east/catalog.json"],
            [_parent("../collection.json")],
            title="Land cover 2022",
        ),
        f"{BASE}/2022/west/catalog.json": make_catalog("west", other_links=_items("2022-a")),
        ZONE: make_catalog("east", other_links=[_parent("../catalog.json"), *_items("2022-b")]),
    }


def _read(documents, href):
    return read_document(documents[href], href)


def _part(documents, href=YEAR):
    collection = _read(documents, f"{BASE}/collection.json")
    return as_part(_read(documents, href), collection)


def test_parent_href_is_for_sub_catalogs_only():
    documents = _documents()
    assert parent_href(_read(documents, YEAR)) == f"{BASE}/collection.json"
    assert parent_href(_read(documents, ROOT)) is None
    assert parent_href(_read(documents, f"{BASE}/collection.json")) is None
    itself = make_catalog("loop", other_links=[_parent("./catalog.json")])
    assert parent_href(read_document(itself, ROOT)) is None


@pytest.mark.parametrize("href", [YEAR, ZONE])
def test_holding_collection_climbs_to_the_collection(href):
    documents = _documents()
    found = holding_collection(_read(documents, href), documents.__getitem__)
    assert found is not None
    assert found.id == "lc"


def test_holding_collection_of_a_group_of_collections_is_none():
    group = make_catalog("theme", ["./a/collection.json"], [_parent("../catalog.json")])
    href = "https://x.test/theme/catalog.json"
    assert holding_collection(read_document(group, href), _documents().__getitem__) is None


def test_holding_collection_stops_on_a_circle_of_parents():
    one, two = "https://x.test/1.json", "https://x.test/2.json"
    documents = {
        one: make_catalog("1", other_links=[_parent(two)]),
        two: make_catalog("2", other_links=[_parent(one)]),
    }
    assert holding_collection(_read(documents, one), documents.__getitem__) is None


def test_only_a_part_of_one_collection_adds_as_one_layer():
    documents = _documents()
    assert not has_item_files(_read(documents, YEAR))
    assert has_item_files(_part(documents))
    # Separate collections do not merge.
    documents[YEAR] = make_catalog("2022", ["./x/collection.json"])
    assert not has_item_files(_part(documents))
    documents[YEAR] = make_catalog("2022")
    assert not has_item_files(_part(documents))


def test_a_part_and_its_items_take_the_credit_of_the_collection():
    part = _part(_documents())
    credit = credit_of(part)
    assert (credit.title, credit.license) == ("Land cover 2022", "CC-BY-4.0")
    assert credit.makers == ("Land Institute",)
    assert credit.url == f"{BASE}/collection.json"
    item = read_document(make_item("2022-a"), f"{BASE}/2022/west/2022-a/2022-a.json")
    assert credit_of(item, part).makers == ("Land Institute",)


def test_linked_items_reads_the_catalogs_only():
    documents = _documents()
    expected = {
        "2022-a": f"{BASE}/2022/west/2022-a/2022-a.json",
        "2022-b": f"{BASE}/2022/east/2022-b/2022-b.json",
    }
    # The documents hold no item, so a read of one raises KeyError.
    assert linked_items(_part(documents), documents.__getitem__) == expected
    with ThreadPoolExecutor(2) as executor:
        assert linked_items(_part(documents), documents.__getitem__, executor) == expected
    assert linked_items(_part(documents), documents.__getitem__, cancelled=lambda: True) is None


def test_linked_items_refuses_two_items_with_one_file_name():
    documents = _documents()
    documents[ZONE] = make_catalog("east", other_links=_items("2022-a"))
    assert linked_items(_part(documents), documents.__getitem__) is None


@pytest.mark.parametrize(
    ("ids", "listed"),
    [
        (("2021-a", "2022-a", "2022-b"), True),
        # An item that the mirror misses, or lists twice, needs a walk.
        (("2021-a", "2022-a"), False),
        (("2022-a", "2022-b", "2022-b"), False),
    ],
)
def test_part_context_needs_a_mirror_that_lists_each_item_once(tmp_path, ids, listed):
    path = tmp_path / "items.parquet"
    con = parquet_query.connection()
    rows = ", ".join(f"('{ident}')" for ident in ids)
    con.execute(f"COPY (SELECT * FROM (VALUES {rows}) t(id)) TO '{path}' (FORMAT parquet)")
    documents = _documents()
    part = _part(documents)
    mirror = part.part_of.assets[0]
    object.__setattr__(mirror, "href", str(path))
    found = part_context(con, part, documents.__getitem__)
    assert (found is not None) is listed
    if found is not None:
        urls, context = found
        assert urls == [str(path)]
        assert context.ids == ["2022-a", "2022-b"]


@pytest.mark.parametrize(
    ("size", "whole"), [(None, False), (MAX_WHOLE, True), (MAX_WHOLE + 1, False)]
)
def test_part_context_downloads_a_small_mirror_whole(monkeypatch, size, whole):
    monkeypatch.setattr(mirror_module, "lists_once", lambda *_args: True)
    documents = _documents(**({} if size is None else {"file:size": size}))
    found = part_context(parquet_query.connection(), _part(documents), documents.__getitem__)
    assert found is not None
    assert found[1].whole is whole


def test_read_whole_files_changes_one_cursor_only():
    con = parquet_query.connection()
    query = "SELECT current_setting('force_download')"
    with parquet_query.cursor(con) as cur:
        parquet_query.read_whole_files(cur)
        assert cur.execute(query).fetchone() == (True,)
    with parquet_query.cursor(con) as cur:
        assert cur.execute(query).fetchone() == (False,)


def test_part_context_needs_a_mirror():
    documents = _documents(roles=["data"])
    assert part_context(parquet_query.connection(), _part(documents), documents.__getitem__) is None


BBOX = "STRUCT(xmin DOUBLE, ymin DOUBLE, xmax DOUBLE, ymax DOUBLE)"


@pytest.mark.parametrize(
    ("scope", "dates", "word"),
    [
        (Everything(), None, "WHERE"),
        (Everything(), DateRange(), "WHERE"),
        (Everything(), DateRange(2020, 2021), "AND"),
        (MapView((0, 0, 1, 1)), None, "AND"),
    ],
)
def test_wanted_query_keeps_the_given_ids(scope, dates, word):
    plan = plan_read([("id", "VARCHAR"), ("bbox", BBOX), ("assets", "JSON")], None)
    sql, params = wanted_query(plan, Wanted(scope, dates), ["a"])
    assert f"{word} CAST" in sql
    assert sql.count(" WHERE ") == 1
    assert params[-1] == ["a"]
    assert sql.count("?") == len(params) + 1


def _quarter_row(**parquet):
    """Return a mirror row of an item that holds a COG and a file of GeoParquet."""
    assets = {
        "data": {"href": "./items.parquet", "type": PARQUET, "roles": ["data"], **parquet},
        "image": {"href": "./a.tif", "type": COG, "roles": ["overview", "visual"]},
        "scene": {"href": "./scene.tif", "type": COG, "roles": ["data"]},
    }
    return assets, (0.0, 0.0, 1.0, 1.0, None, None, json.dumps(assets), None, "a", None)


def _quarter_context(*globs):
    items = {"a": f"{BASE}/quarter=1/a.json"}
    return mirror_module.IndexContext(items, nested=True, only_items=True, globs=globs)


def test_a_row_with_an_index_that_the_collection_marks_needs_a_walk():
    url, wanted = f"{BASE}/items.parquet", Wanted(Everything())
    _assets, row = _quarter_row()
    plain = mirror_module.row_file(row, url, wanted, _quarter_context())
    assert plain is not None
    assert plain.href == f"{BASE}/quarter=1/scene.tif"
    glob = f"{BASE}/quarter=*/items.parquet"
    with pytest.raises(mirror_module.NestedIndexError):
        mirror_module.row_file(row, url, wanted, _quarter_context(glob))
    columns = [{"name": name} for name in ("id", "bbox", "assets", "links")]
    _assets, described = _quarter_row(**{"table:columns": columns})
    with pytest.raises(mirror_module.NestedIndexError):
        mirror_module.row_file(described, url, wanted, _quarter_context())


def test_a_listed_row_gives_the_overview_beside_an_index_that_the_collection_marks():
    assets, _row = _quarter_row()
    del assets["scene"]
    corners, no_credit = (0.0, 0.0, 1.0, 1.0), (None,) * 5
    row = (*corners, None, None, json.dumps(assets), None, "a", None, *no_credit)
    url = f"{BASE}/items.parquet"
    plain = listed_item(row, url, _quarter_context())
    assert plain is not None
    assert plain.file.href == f"{BASE}/quarter=1/items.parquet"
    marked = listed_item(row, url, _quarter_context(f"{BASE}/quarter=*/items.parquet"))
    assert marked is not None
    assert marked.file.href == f"{BASE}/quarter=1/a.tif"
