"""Add the items of a sub-catalog of a collection, such as one year, as one layer."""

from __future__ import annotations

import json
import threading
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from qgis.core import QgsProject

from portolan_registry_qgis.core import parquet_query
from portolan_registry_qgis.core.dates import DateRange
from portolan_registry_qgis.core.loadable import has_item_files
from portolan_registry_qgis.core.mirror import mirror_hrefs
from portolan_registry_qgis.core.scope import Everything, Wanted
from portolan_registry_qgis.gui.viewer import Viewer
from portolan_registry_qgis.qgis_io import items, mirror_copy, mosaic, network
from portolan_registry_qgis.qgis_io.blocking import open_dataset
from portolan_registry_qgis.qgis_io.items import find_items
from portolan_registry_qgis.qgis_io.network import fetch_json
from tests.in_qgis.conftest import TILES, wait_for
from tests.in_qgis.test_gui import add_whole_mosaic, open_catalog, open_window
from tests.stac_builders import box_polygon, make_catalog, make_collection, make_item
from tests.tiles import WEST_VIEW

if TYPE_CHECKING:
    from portolan_registry_qgis.core.credits import Dataset

YEARS = (2020, 2022)
COG = "image/tiff; application=geotiff; profile=cloud-optimized"


def _write(folder, name, document):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text(json.dumps(document))


@pytest.fixture
def zoned(catalog, tmp_path):
    """Write a collection of years, whose zones hold one tile each, and return its folder URL.

    Each test has a folder of its own, because DuckDB caches a remote file by its URL.
    """
    import duckdb

    folder = catalog["root"] / tmp_path.name
    rows = []
    for year in YEARS:
        start, end = f"{year}-01-01T00:00:00Z", f"{year}-12-31T23:59:59Z"
        for key, (west, north) in TILES.items():
            ident = f"{year}-{key}"
            box = [west, north - 0.64, west + 0.64, north]
            href = f"{catalog['base']}/yearly/{year}/{key}/{key}.tif"
            item = make_item(
                ident,
                box,
                geometry=box_polygon(box),
                properties={"datetime": None, "start_datetime": start, "end_datetime": end},
                assets={"data": {"href": href, "type": COG, "roles": ["data"]}},
            )
            zone = folder / str(year) / key
            _write(zone / ident, f"{ident}.json", item)
            links = [
                {"rel": "parent", "href": "../catalog.json"},
                {"rel": "item", "href": f"./{ident}/{ident}.json"},
            ]
            _write(zone, "catalog.json", make_catalog(key, other_links=links))
            rows.append(
                f"SELECT '{ident}' AS id, {box}::DOUBLE[] AS bbox, "
                f"{{'data': {{'href': '{href}', 'type': '{COG}', 'roles': ['data']}}}} AS assets, "
                f"TIMESTAMPTZ '{start}' AS start_datetime, TIMESTAMPTZ '{end}' AS end_datetime"
            )
        parent = [{"rel": "parent", "href": "../collection.json"}]
        zones = [f"./{key}/catalog.json" for key in TILES]
        _write(
            folder / str(year),
            "catalog.json",
            make_catalog(str(year), zones, parent, title=f"Land cover {year}"),
        )
    query = " UNION ALL ".join(rows)
    duckdb.connect().execute(f"COPY ({query}) TO '{folder / 'items.parquet'}' (FORMAT parquet)")
    collection = make_collection(
        "zoned",
        other_links=[{"rel": "child", "href": f"./{year}/catalog.json"} for year in YEARS],
        title="Zoned tiles",
        license="CC-BY-4.0",
        providers=[{"name": "Land Institute", "roles": ["producer"]}],
        assets={
            "mirror": {"href": "./items.parquet", "roles": ["collection-mirror"], "file:size": 4000}
        },
    )
    _write(folder, "collection.json", collection)
    return f"{catalog['base']}/{folder.name}"


@pytest.fixture
def year(zoned) -> Dataset:
    return network.call_in_worker(lambda: open_dataset(f"{zoned}/2020/catalog.json", ""))


def _tiles(catalog, *keys, of=2020):
    return [f"{catalog['base']}/yearly/{of}/{key}/{key}.tif" for key in keys]


def _found(document, wanted, fetch=fetch_json):
    return sorted(file.href for file in mosaic.item_files_in(document, wanted, fetch))


def _no_walk(*_args, **_kwargs):
    msg = "The mirror of the collection must answer without a walk"
    raise AssertionError(msg)


def test_a_year_takes_its_files_from_the_mirror_of_the_collection(catalog, year, monkeypatch):
    monkeypatch.setattr(mosaic, "walk", _no_walk)
    assert has_item_files(year.document)
    assert _found(year.document, Wanted(Everything())) == _tiles(catalog, "a", "b")
    assert _found(year.document, Wanted(WEST_VIEW)) == _tiles(catalog, "a")
    assert _found(year.document, Wanted(Everything(), DateRange(2022, 2022))) == []


def test_a_year_walks_its_items_when_the_mirror_cannot_answer(catalog, year, tmp_path, monkeypatch):
    mirror = catalog["root"] / tmp_path.name / "items.parquet"
    mirror.unlink()
    assert _found(year.document, Wanted(Everything())) == _tiles(catalog, "a", "b")
    monkeypatch.setattr(parquet_query, "duckdb_status", lambda: (False, None))
    assert _found(year.document, Wanted(WEST_VIEW)) == _tiles(catalog, "a")
    assert find_items(year.document, Wanted(WEST_VIEW), fetch_json).matching == 1


def test_a_year_whose_file_names_are_not_the_ids_walks_its_items(catalog):
    # The mirror of the yearly collection has the ID 2020-a for the document a.json.
    folder = catalog["root"] / "yearly" / "2020"
    document = json.loads((folder / "catalog.json").read_text())
    document["links"].append({"rel": "parent", "href": "../collection.json"})
    (folder / "linked.json").write_text(json.dumps(document))
    url = f"{catalog['base']}/yearly/2020/linked.json"
    linked = network.call_in_worker(lambda: open_dataset(url, ""))
    assert linked.document.part_of is not None
    assert _found(linked.document, Wanted(Everything())) == _tiles(catalog, "a", "b")


def test_the_list_of_a_year_holds_its_own_items(catalog, year, monkeypatch):
    monkeypatch.setattr(items, "walk", _no_walk)
    everything = find_items(year.document, Wanted(Everything()), fetch_json)
    assert sorted(entry.file.href for entry in everything.items) == _tiles(catalog, "a", "b")
    assert (everything.matching, everything.total) == (2, 2)
    west = find_items(year.document, Wanted(WEST_VIEW), fetch_json)
    assert (west.matching, west.total) == (1, 2)


def test_a_year_has_the_credit_of_its_collection(year):
    assert year.credit.title == "Land cover 2020"
    assert year.credit.makers == ("Land Institute",)
    assert year.credit.license == "CC-BY-4.0"


@pytest.mark.parametrize("described", [False, True])
def test_a_year_follows_an_index_of_items_that_an_item_holds(catalog, year, tmp_path, described):
    """Turn one tile into the index of a quarter, in its item and in the mirror."""
    import duckdb

    index = f"{catalog['base']}/quarters/quarter=2025.Q4/items.parquet"
    path = catalog["root"] / tmp_path.name / "2020" / "a" / "2020-a" / "2020-a.json"
    item = json.loads(path.read_text())
    media = "application/vnd.apache.parquet"
    asset: dict[str, object] = {"href": index, "type": media, "roles": ["data"]}
    if described:
        asset["table:columns"] = [{"name": name} for name in ("id", "bbox", "assets", "links")]
    item["assets"]["data"] = asset
    path.write_text(json.dumps(item))
    mirror = catalog["root"] / tmp_path.name / "items.parquet"
    changed = mirror.with_name("changed.parquet")
    duckdb.connect().execute(
        f"COPY (SELECT * REPLACE (CASE WHEN id = '2020-a' THEN '{json.dumps({'data': asset})}'::JSON "
        f"ELSE to_json(assets) END AS assets) FROM '{mirror}') TO '{changed}' (FORMAT parquet)"
    )
    changed.replace(mirror)
    # The quarter lists the tile b of the tiles collection.
    expected = [f"{catalog['base']}/tiles/b/b.tif", *_tiles(catalog, "b")]
    assert _found(year.document, Wanted(Everything())) == expected


def test_the_list_of_a_year_keeps_plain_tables_from_the_mirror(
    catalog, year, tmp_path, monkeypatch
):
    """Give the year GeoParquet items in the mirror, which need no walk."""
    import duckdb

    mirror = catalog["root"] / tmp_path.name / "items.parquet"
    changed = mirror.with_name("changed.parquet")
    asset = {"href": "./part.parquet", "type": "application/vnd.apache.parquet", "roles": ["data"]}
    duckdb.connect().execute(
        f"COPY (SELECT * REPLACE ('{json.dumps({'data': asset})}'::JSON AS assets) "
        f"FROM '{mirror}') TO '{changed}' (FORMAT parquet)"
    )
    changed.replace(mirror)
    monkeypatch.setattr(items, "walk", _no_walk)
    listed = find_items(year.document, Wanted(Everything()), fetch_json)
    base = f"{catalog['base']}/{tmp_path.name}/2020"
    assert sorted(entry.file.href for entry in listed.items) == [
        f"{base}/a/2020-a/part.parquet",
        f"{base}/b/2020-b/part.parquet",
    ]


def test_the_offer_of_full_detail_finds_the_collection_of_a_year(
    iface, server, catalog, zoned, monkeypatch
):
    window = open_window(iface, server, catalog)
    added = []
    monkeypatch.setattr(Viewer, "add_detail", lambda _self, dataset, *_args: added.append(dataset))
    window.offer.show_detail(f"{zoned}/2020/catalog.json", "Land cover 2020")
    wait_for(lambda: added)
    assert added[0].document.part_of is not None
    window.disconnect_canvas()


def test_the_window_adds_a_year_as_one_layer(iface, server, catalog, zoned):
    window = open_window(iface, server, catalog)
    open_catalog(window)
    window.catalog_tree.node_chosen.emit(f"{zoned}/2020/catalog.json", "Land cover 2020", None)
    details = window.details
    wait_for(lambda: window.document is not None and details.bar.mosaic.isEnabled())
    assert details.bar.mosaic.isVisible()
    # Files lists the items of the zones, and not the zones.
    details.tabs.choose("files")
    wait_for(lambda: details.assets.topLevelItemCount() == 2)
    layer = add_whole_mosaic(details)
    assert layer.name() == "Land cover 2020"
    assert sorted(mosaic.sources(layer)) == _tiles(catalog, "a", "b")
    QgsProject.instance().clear()
    window.disconnect_canvas()


def test_a_group_of_collections_does_not_merge(iface, server, catalog):
    window = open_window(iface, server, catalog)
    open_catalog(window)
    wait_for(lambda: window.document is not None)
    assert window.document.part_of is None
    assert not window.details.bar.mosaic.isVisible()
    window.disconnect_canvas()


def test_searches_share_one_download_of_the_mirror(catalog, year, monkeypatch):
    reads = []

    def counted(url, **options):
        reads.append(url)
        return network.fetch_bytes(url, **options)

    monkeypatch.setattr(mirror_copy, "fetch_bytes", counted)
    executor = network.QtExecutor(4)
    try:
        for scope in (Everything(), WEST_VIEW):
            found = mosaic.item_files_in(year.document, Wanted(scope), fetch_json, executor)
            assert found
    finally:
        executor.shutdown()
    # The second search reads no catalog either, and the collection has the same mirror.
    assert _found(year.document, Wanted(Everything()), _no_walk) == _tiles(catalog, "a", "b")
    assert len(mosaic.item_files_in(year.document.part_of, Wanted(Everything()), fetch_json)) == 4
    assert find_items(year.document.part_of, Wanted(Everything()), fetch_json).total == 4
    assert reads == list(mirror_hrefs(year.document.part_of))


def test_a_new_version_of_the_mirror_downloads_again(year):
    collection = year.document.part_of
    (url,) = mirror_hrefs(collection)
    first = mirror_copy.local_copies(collection, [url])
    assert mirror_copy.local_copies(collection, [url]) == first
    changed = replace(collection, assets=(replace(collection.assets[0], checksum="1220ff"),))
    second = mirror_copy.local_copies(changed, [url])
    assert second != first
    mirror_copy.clear()
    assert not Path(first[url]).exists()
    assert not Path(second[url]).exists()


def test_a_copy_skips_the_http_cache_and_rejects_a_body_that_is_not_parquet(year, monkeypatch):
    collection = year.document.part_of
    (url,) = mirror_hrefs(collection)
    asked = []

    def login_page(_url, **options):
        asked.append(options)
        return b"<html>Sign in</html>"

    monkeypatch.setattr(mirror_copy, "fetch_bytes", login_page)
    assert mirror_copy.local_copies(collection, [url]) == {}
    assert asked == [{"refresh": True}]


def test_a_refreshed_read_gives_the_new_bytes_of_a_cached_url():
    class Handler(BaseHTTPRequestHandler):
        body = b"old"

        def do_GET(self):
            self.send_response(200)
            self.send_header("Cache-Control", "max-age=3600")
            self.send_header("Content-Length", str(len(self.body)))
            self.end_headers()
            self.wfile.write(self.body)

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}/items.parquet"
    try:
        assert network.fetch_bytes(url) == b"old"
        Handler.body = b"new"
        assert network.fetch_bytes(url, refresh=True) == b"new"
    finally:
        server.shutdown()
        server.server_close()


def test_a_cancelled_search_downloads_no_mirror(year, monkeypatch):
    collection = year.document.part_of
    monkeypatch.setattr(mirror_copy, "fetch_bytes", lambda *_args, **_options: pytest.fail("read"))
    assert mirror_copy.local_copies(collection, list(mirror_hrefs(collection)), lambda: True) == {}


@pytest.mark.parametrize("size", [None, mirror_copy.MAX_COPY + 1])
def test_a_large_mirror_or_one_of_unknown_size_gets_no_copy(year, size):
    collection = year.document.part_of
    (url,) = mirror_hrefs(collection)
    large = replace(collection, assets=(replace(collection.assets[0], size=size),))
    assert mirror_copy.local_copies(large, [url]) == {}
