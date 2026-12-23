"""The Portolan entry of the QGIS Browser panel, its double-click, and its drops."""

from __future__ import annotations

import dataclasses
import json
import threading
import time

import pytest
from qgis.core import (
    Qgis,
    QgsApplication,
    QgsBrowserModel,
    QgsMapLayer,
    QgsMimeDataUtils,
    QgsProject,
    QgsRectangle,
    QgsSettings,
)
from qgis.PyQt.QtCore import QEvent, QModelIndex, QThread
from qgis.PyQt.QtWidgets import QPushButton

import portolan_registry_qgis
from portolan_registry_qgis.core import mirror, parquet_query, registry
from portolan_registry_qgis.core.loadable import has_item_files
from portolan_registry_qgis.gui import browser
from portolan_registry_qgis.gui import loading as loading_module
from portolan_registry_qgis.gui.tasks import Busy
from portolan_registry_qgis.qgis_io import layers as layer_io
from portolan_registry_qgis.qgis_io import mosaic, network, parquet_layer
from portolan_registry_qgis.qgis_io.blocking import open_dataset
from portolan_registry_qgis.qgis_io.credit import files_of
from portolan_registry_qgis.qgis_io.settings import REGISTRY_URL_SETTING
from tests.in_qgis.conftest import wait_for
from tests.stac_builders import make_catalog, make_collection, make_item


class Panel:
    """The model behind the Browser panel."""

    def __init__(self):
        self.model = QgsBrowserModel()
        self.model.initialize()

    def rows(self, index):
        return [self.model.index(row, 0, index) for row in range(self.model.rowCount(index))]

    def root(self):
        """Return the index of the Portolan entry, or None."""
        found = [i for i in self.rows(QModelIndex()) if self.model.data(i) == "Portolan"]
        return found[0] if found else None

    def open(self, *names):
        """Open the entries along ``names`` below Portolan, and return the last index."""
        index = self.root()
        for name in names:
            self.fill(index)
            index = next(i for i in self.rows(index) if self.model.data(i) == name)
        return index

    def fill(self, index):
        item = self.model.dataItem(index)
        self.model.fetchMore(index)
        wait_for(lambda: item.state() == Qgis.BrowserItemState.Populated)

    def names(self, *names):
        """Return the names of the entries below the entry at ``names``."""
        index = self.open(*names)
        self.fill(index)
        return [self.model.data(i) for i in self.rows(index)]

    def item(self, *names):
        return self.model.dataItem(self.open(*names))


@pytest.fixture
def plugin(iface, catalog):
    """The loaded plugin, with the registry of the test catalog."""
    QgsSettings().setValue(REGISTRY_URL_SETTING, f"{catalog['base']}/registry.json")
    loaded = portolan_registry_qgis.classFactory(iface)
    loaded.initGui()
    yield loaded
    QgsProject.instance().clear()
    loaded.unload()
    QgsSettings().remove(REGISTRY_URL_SETTING)


def added():
    wait_for(lambda: QgsProject.instance().mapLayers(), timeout=60)
    (layer,) = QgsProject.instance().mapLayers().values()
    return layer


def last_message(iface):
    return iface.bar.currentItem().text() if iface.bar.currentItem() else ""


def test_the_panel_lists_publishers_and_their_catalogs(plugin):
    panel = Panel()
    assert panel.names() == ["Test catalog"]
    assert set(panel.names("Test catalog")) == {"Test points", "Missing"}
    assert panel.names("Test catalog", "Test points") == []
    (error,) = panel.names("Test catalog", "Missing")
    assert "missing/collection.json" in error


def test_the_children_load_in_a_background_thread(plugin, monkeypatch):
    threads = []
    fetch = network.fetch_json

    def note(url):
        threads.append(QThread.currentThread())
        return fetch(url)

    monkeypatch.setattr(browser, "fetch_json", note)
    Panel().names()
    assert threads
    assert threads[0] != QgsApplication.instance().thread()


def test_the_panel_says_when_the_registry_cannot_be_read(plugin, catalog):
    QgsSettings().setValue(REGISTRY_URL_SETTING, f"{catalog['base']}/gone.json")
    (error,) = Panel().names()
    assert "gone.json" in error


def test_each_entry_has_an_icon_and_its_address(plugin, catalog):
    panel = Panel()
    for path in ([], ["Test catalog"], ["Test catalog", "Test points"]):
        assert not panel.item(*path).icon().isNull()
    points = panel.item("Test catalog", "Test points")
    assert "Double-click, or drag onto the map, to add Test points" in points.toolTip()
    assert f"{catalog['base']}/points/collection.json" in points.toolTip()


def test_a_deprecated_catalog_says_so(plugin, monkeypatch):
    parse = registry.parse_registry

    def old(*args):
        (entry,) = parse(*args)
        return [dataclasses.replace(entry, deprecated=True, deprecated_reason="Moved & closed")]

    monkeypatch.setattr(browser, "parse_registry", old)
    panel = Panel()
    assert panel.names() == ["Test catalog (Deprecated)"]
    entry = panel.item("Test catalog (Deprecated)")
    assert "Moved &amp; closed" in entry.toolTip()
    assert entry.mimeUris()[0].name == "Test catalog"


def test_a_double_click_adds_the_layer_of_view_on_map(plugin, catalog):
    panel = Panel()
    assert not panel.item("Test catalog").handleDoubleClick()
    assert panel.item("Test catalog", "Test points").handleDoubleClick()
    layer = added()
    assert layer.type() == QgsMapLayer.VectorTileLayer
    assert layer.metadata().rights() == ["City of Bologna (CC-BY-4.0)"]
    assert plugin.window is None


@pytest.mark.parametrize("target", ["canvas", "layers"])
def test_a_drop_adds_the_layer(plugin, iface, catalog, target):
    panel = Panel()
    data = panel.model.mimeData([panel.open("Test catalog", "Test points")])
    (uri,) = QgsMimeDataUtils.decodeUriList(data)
    (handler,) = iface.drop_handlers
    assert (uri.layerType, uri.providerKey) == ("custom", handler.customUriProviderKey())
    if target == "canvas":
        assert handler.canHandleCustomUriCanvasDrop(uri, iface.canvas)
        assert handler.handleCustomUriCanvasDrop(uri, iface.canvas)
    else:
        handler.handleCustomUriDrop(uri)
    assert [file.href for file in files_of(added())] == [f"{catalog['base']}/points.pmtiles"]


def test_one_entry_stands_for_the_items(plugin, catalog):
    QgsSettings().setValue(REGISTRY_URL_SETTING, f"{catalog['base']}/tiles-registry.json")
    panel = Panel()
    path = ("Tiles catalog", "Test tiles", "2 files")
    files = panel.item(*path)
    assert not files.icon().isNull()
    assert files.hasDragEnabled()
    (uri,) = files.mimeUris()
    assert files.handleDoubleClick()
    layer = added()
    assert layer.type() == QgsMapLayer.RasterLayer
    assert {file.item for file in files_of(layer)} == {"a", "b"}
    # A drop does the same.
    QgsProject.instance().clear()
    plugin.adder.add_dropped(uri)
    assert added().type() == QgsMapLayer.RasterLayer


def test_the_files_entry_adds_the_files_of_a_collection_that_has_tiles(plugin, catalog):
    document = json.loads((catalog["root"] / "tiles" / "collection.json").read_text())
    media = "application/vnd.pmtiles"
    document["assets"] = {"t": {"href": "../points.pmtiles", "type": media, "roles": ["visual"]}}
    for link in document["links"]:
        link["href"] = f"../tiles/{link['href']}"
    url = _write(catalog, "tiled", document)
    plugin.adder.add(url, "")
    assert added().type() == QgsMapLayer.VectorTileLayer
    QgsProject.instance().clear()
    plugin.adder.add_files(url, "")
    assert added().type() == QgsMapLayer.RasterLayer


def test_a_collection_that_its_link_does_not_show(plugin, catalog):
    """Only the document says that a child is a collection. Its link looks like a catalog."""
    document = json.loads((catalog["root"] / "points" / "collection.json").read_text())
    for asset in document["assets"].values():
        asset["href"] = f"../points/{asset['href']}"
    _write(catalog, "parcels", {**document, "title": "Parcels"})
    inner = make_catalog("inner", title="Inner")
    _write(catalog, "inner", inner)
    links = [
        {"rel": "child", "href": "./parcels.json", "title": "Parcels"},
        {"rel": "child", "href": "./inner.json", "title": "Inner"},
    ]
    url = _write(catalog, "top", make_catalog("top", other_links=links))
    registry = make_catalog("registry", other_links=[{"rel": "child", "href": url, "title": "Top"}])
    QgsSettings().setValue(REGISTRY_URL_SETTING, _write(catalog, "registry", registry))
    panel = Panel()
    # The registry gives no status, so the entry has a label.
    (top,) = panel.names()
    # QGIS opens both entries, and only the collection adds a layer.
    for name in ("Inner", "Parcels"):
        assert not panel.item(top, name).handleDoubleClick()
    assert added().type() == QgsMapLayer.VectorTileLayer
    QgsProject.instance().clear()
    panel.names(top, "Parcels")
    # The panel has read the document, so the entry is a dataset now.
    assert panel.item(top, "Parcels").handleDoubleClick()
    added()


def test_a_glob_that_nothing_can_list_gives_way(plugin, catalog):
    glob = {
        "href": "./year=*/part.parquet",
        "type": "application/vnd.apache.parquet",
        "roles": ["data"],
    }
    table = {"href": "../table/points.csv", "type": "text/csv", "roles": ["data"]}
    document = make_collection("globbed", title="Globbed", assets={"a": glob, "b": table})
    plugin.adder.add(_write(catalog, "globbed", document), "")
    assert added().featureCount() == 20


def _write(catalog, name, document):
    folder = catalog["root"] / "browser"
    folder.mkdir(exist_ok=True)
    (folder / f"{name}.json").write_text(json.dumps(document))
    return f"{catalog['base']}/browser/{name}.json"


def _full_data(catalog, name, href, media, bbox):
    asset = {"href": href, "type": media, "roles": ["data"]}
    extent = {"spatial": {"bbox": [bbox]}, "temporal": {"interval": [[None, None]]}}
    return _write(
        catalog, name, make_collection(name, title=name, assets={"data": asset}, extent=extent)
    )


def test_full_data_loads_for_the_area_on_screen(plugin, iface, catalog):
    url = _full_data(
        catalog,
        "full",
        "../points.parquet",
        "application/vnd.apache.parquet",
        [11.0, 44.0, 13.0, 45.0],
    )
    iface.canvas.setExtent(QgsRectangle(11.0, 44.0, 11.5, 44.5))
    seen = iface.canvas.extent().xMaximum()
    plugin.adder.add(url, "full")
    layer = added()
    assert 0 < layer.featureCount() < 200
    assert layer.extent().xMaximum() <= seen


def test_full_data_that_the_map_shows_whole_takes_no_clip(plugin, iface, catalog, monkeypatch):
    media, bbox = "application/vnd.apache.parquet", [11.0, 44.0, 13.0, 45.0]
    url = _full_data(catalog, "inside", "../points.parquet", media, bbox)
    clips = []
    planner = parquet_layer.planner

    def note(source, limits, folder):
        clips.append(limits)
        return planner(source, limits, folder)

    monkeypatch.setattr(parquet_layer, "planner", note)
    iface.canvas.setExtent(QgsRectangle(-170, -80, 170, 80))
    plugin.adder.add(url, "inside")
    assert added().featureCount() == 200
    assert clips == [parquet_layer.Limits()]


def test_full_data_away_from_the_map_loads_whole(plugin, iface, catalog):
    url = _full_data(
        catalog,
        "away",
        "../points.parquet",
        "application/vnd.apache.parquet",
        [11.0, 44.0, 13.0, 45.0],
    )
    iface.canvas.setExtent(QgsRectangle(-60, -40, -50, -30))
    plugin.adder.add(url, "away")
    assert added().featureCount() == 200


def test_a_file_read_in_place(plugin, catalog):
    url = _full_data(catalog, "table", "../table/points.csv", "text/csv", [11, 44, 13, 45])
    plugin.adder.add(url, "table")
    assert added().featureCount() == 20


def test_parquet_without_duckdb_shows_the_install_help(plugin, catalog, monkeypatch):
    asked = []
    monkeypatch.setattr(parquet_query, "duckdb_status", lambda: (False, None))
    monkeypatch.setattr(loading_module, "_duckdb_help", lambda *args: asked.append(args))
    media = "application/vnd.apache.parquet"
    plugin.adder.add(_full_data(catalog, "help", "../points.parquet", media, [11, 44, 13, 45]), "")
    wait_for(lambda: asked)
    assert QgsProject.instance().mapLayers() == {}


def test_an_entry_without_data_says_so(plugin, iface, catalog):
    empty = make_catalog("empty", ["../points/collection.json"], title="Empty")
    plugin.adder.add(_write(catalog, "empty", empty), "Empty")
    wait_for(lambda: "Empty has no data of its own" in last_message(iface))
    plugin.adder.add(f"{catalog['base']}/browser/gone.json", "Gone")
    wait_for(lambda: "gone.json" in last_message(iface))


def test_an_item_without_a_file_says_so(plugin, iface, catalog):
    plugin.adder.add(_write(catalog, "bare", make_collection("bare", title="Bare")), "Bare")
    wait_for(lambda: "Bare has no file that QGIS can open" in last_message(iface))


def test_a_preview_from_the_panel_offers_full_detail(plugin, iface, catalog):
    """The offer works before the Portolan Registry window opens."""
    overview = {
        "href": "../points/relief.tif",
        "type": "image/tiff; application=geotiff; profile=cloud-optimized",
        "roles": ["overview"],
    }
    document = json.loads((catalog["root"] / "tiles" / "collection.json").read_text())
    document["assets"] = {"overview": overview}
    for link in document["links"]:
        link["href"] = f"../tiles/{link['href']}"
    url = _write(catalog, "preview", document)
    iface.canvas.setExtent(QgsRectangle(0, 35, 25, 55))
    plugin.adder.add(url, "Test tiles")
    assert added().name() == "Test tiles (preview)"
    iface.canvas.setExtent(QgsRectangle(11.2, 44.2, 11.21, 44.21))
    wait_for(lambda: "coarse at this zoom" in last_message(iface))
    # The window continues the offer, and does not repeat it.
    plugin.action.setChecked(True)
    iface.canvas.setExtent(QgsRectangle(11.21, 44.21, 11.22, 44.22))
    texts = [item.text() for item in iface.bar.items()]
    assert len([text for text in texts if "coarse at this zoom" in text]) == 1
    iface.bar.currentItem().findChild(QPushButton).click()
    wait_for(lambda: len(QgsProject.instance().mapLayers()) == 2, timeout=60)
    names = {layer.name() for layer in QgsProject.instance().mapLayers().values()}
    assert "Test tiles (full detail)" in names


def test_unload_closes_the_offer_of_full_detail(iface):
    plugin = portolan_registry_qgis.classFactory(iface)
    plugin.initGui()
    closed = []
    assert plugin.action is not None
    plugin.action.setChecked(True)
    for offer in (plugin.adder.offer, plugin.window.offer):
        offer.close = lambda: closed.append(True)
    plugin.unload()
    assert closed == [True, True]


def test_a_cancelled_read_adds_nothing(plugin, iface, catalog, monkeypatch):
    """The read of the GeoParquet kinds stops early on a cancel, and gives what it has."""
    started = []

    def read(href, registry, cancelled, *, view):
        started.append(href)
        wait_until(cancelled)
        return open_dataset(href, registry, view=view)

    def wait_until(cancelled):
        while not cancelled():
            time.sleep(0.01)

    monkeypatch.setattr(browser, "open_dataset", read)
    ends: list[object] = []
    monkeypatch.setattr(plugin.adder, "_add", ends.append)
    plugin.adder.add(f"{catalog['base']}/points/collection.json", "Test points")
    wait_for(lambda: started)
    manager = QgsApplication.taskManager()
    manager.cancelAll()
    wait_for(lambda: manager.count() == 0)
    assert ends == []
    assert last_message(iface) == ""


def test_a_second_search_waits_for_the_first(plugin, iface, catalog):
    url = f"{catalog['base']}/tiles/collection.json"
    plugin.adder.tasks.begin(Busy.MOSAIC)
    plugin.adder.add(url, "tiles")
    wait_for(lambda: "Wait for the mosaic" in last_message(iface))
    plugin.adder.tasks.finish(Busy.MOSAIC)
    assert QgsProject.instance().mapLayers() == {}


def test_the_progress_bar_stays_hidden(plugin, catalog):
    plugin.adder.add(f"{catalog['base']}/tiles/collection.json", "tiles")
    wait_for(plugin.adder.tasks.is_busy)
    assert not plugin.adder.tasks.isVisible()
    added()


def test_a_read_that_ends_after_unload_adds_nothing(iface, catalog, monkeypatch):
    plugin = portolan_registry_qgis.classFactory(iface)
    plugin.initGui()
    ends: list[object] = []
    monkeypatch.setattr(plugin.adder, "_add", ends.append)
    plugin.adder.add(f"{catalog['base']}/points/collection.json", "Test points")
    plugin.unload()
    wait_for(lambda: QgsApplication.taskManager().count() == 0)
    assert ends == []


def test_tiles_that_open_after_unload_add_nothing(iface, catalog, monkeypatch):
    plugin = portolan_registry_qgis.classFactory(iface)
    plugin.initGui()
    held = threading.Event()
    prepare = layer_io.prepare_pmtiles

    def slow(*args):
        held.set()
        time.sleep(0.5)
        return prepare(*args)

    monkeypatch.setattr(layer_io, "prepare_pmtiles", slow)
    plugin.adder.add(f"{catalog['base']}/points/collection.json", "Test points")
    wait_for(held.is_set)
    plugin.unload()
    wait_for(lambda: QgsApplication.taskManager().count() == 0)
    assert QgsProject.instance().mapLayers() == {}


@pytest.mark.parametrize("step", ["item_files_in", "write_vrt"])
def test_a_mosaic_that_ends_after_unload_stays_quiet(iface, catalog, monkeypatch, step):
    plugin = portolan_registry_qgis.classFactory(iface)
    plugin.initGui()
    held = threading.Event()
    work = getattr(mosaic, step)

    def slow(*args, **kwargs):
        found = work(*args, **kwargs)
        held.set()
        time.sleep(0.5)
        return found

    monkeypatch.setattr(mosaic, step, slow)
    failures = []

    def note(message, _tag, level):
        if level == Qgis.MessageLevel.Critical:
            failures.append(message)

    QgsApplication.messageLog().messageReceived[str, str, Qgis.MessageLevel].connect(note)
    plugin.adder.add_files(f"{catalog['base']}/tiles/collection.json", "tiles")
    wait_for(held.is_set)
    plugin.unload()
    QgsApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    wait_for(lambda: QgsApplication.taskManager().count() == 0)
    QgsApplication.messageLog().messageReceived[str, str, Qgis.MessageLevel].disconnect(note)
    assert failures == []
    assert QgsProject.instance().mapLayers() == {}


def test_a_copy_that_ends_after_unload_leaves_no_file(iface, catalog, monkeypatch):
    plugin = portolan_registry_qgis.classFactory(iface)
    plugin.initGui()
    made = []
    prepare = parquet_layer.prepare

    def slow(*args):
        made.append(prepare(*args).path)
        time.sleep(0.5)
        return parquet_layer.Prepared("", made[0], parquet_query.Written(1, "Point", 0))

    monkeypatch.setattr(parquet_layer, "prepare", slow)
    folder = catalog["root"] / "bare-points"
    folder.mkdir(exist_ok=True)
    asset = {
        "href": "../points.parquet",
        "type": "application/vnd.apache.parquet",
        "roles": ["data"],
    }
    collection = make_collection("bare-points", assets={"data": asset})
    (folder / "collection.json").write_text(json.dumps(collection))
    plugin.adder.add(f"{catalog['base']}/bare-points/collection.json", "points")
    wait_for(lambda: made, timeout=60)
    plugin.unload()
    wait_for(lambda: QgsApplication.taskManager().count() == 0)
    wait_for(lambda: not made[0].exists())


def test_a_view_of_linked_tiles_skips_the_look_into_the_tables(catalog, monkeypatch):
    folder = catalog["root"] / "linked"
    folder.mkdir(exist_ok=True)
    table = {
        "href": "../points.parquet",
        "type": "application/vnd.apache.parquet",
        "roles": ["data"],
    }
    collection = make_collection("linked", [], assets={"data": table})
    collection["links"].append(
        {"rel": "pmtiles", "href": "../points.pmtiles", "type": "application/vnd.pmtiles"}
    )
    (folder / "collection.json").write_text(json.dumps(collection))
    looks: list[object] = []

    def look(*args):
        looks.append(args)
        return {}

    monkeypatch.setattr(parquet_query, "parquet_kinds", look)
    url = f"{catalog['base']}/linked/collection.json"
    network.call_in_worker(lambda: open_dataset(url, "", view=True))
    assert not looks
    network.call_in_worker(lambda: open_dataset(url, ""))
    assert looks


def test_a_view_looks_for_the_index_beside_an_overview(catalog):
    folder = catalog["root"] / "indexed"
    folder.mkdir(exist_ok=True)
    assets = {
        "data": {
            "href": "../tiles/items.parquet",
            "type": "application/vnd.apache.parquet",
            "roles": ["data"],
        },
        "overview": {
            "href": "../points/relief.tif",
            "type": "image/tiff; application=geotiff; profile=cloud-optimized",
            "roles": ["overview"],
        },
    }
    (folder / "a.json").write_text(json.dumps(make_item("a", [11, 44, 13, 45], assets=assets)))
    url = f"{catalog['base']}/indexed/a.json"
    dataset = network.call_in_worker(lambda: open_dataset(url, "", view=True))
    assert has_item_files(dataset.document)


def test_the_files_entry_looks_for_the_index(plugin, catalog):
    # The items load from one query of the index, and not from a read of each document.
    folder = catalog["root"] / "undescribed"
    folder.mkdir(exist_ok=True)
    assets = {
        "items": {
            "href": "../tiles/items.parquet",
            "type": "application/vnd.apache.parquet",
            "roles": ["data"],
        },
        "overview": {
            "href": "../points/relief.tif",
            "type": "image/tiff; application=geotiff; profile=cloud-optimized",
            "roles": ["overview"],
        },
    }
    collection = make_collection("undescribed", ["./a/a.json"], assets=assets)
    (folder / "collection.json").write_text(json.dumps(collection))
    url = f"{catalog['base']}/undescribed/collection.json"
    dataset = network.call_in_worker(lambda: open_dataset(url, "", view=True))
    assert list(mirror.mirror_hrefs(dataset.document)) == [f"{catalog['base']}/tiles/items.parquet"]


def test_unload_removes_the_entry(iface, catalog):
    plugin = portolan_registry_qgis.classFactory(iface)
    plugin.initGui()
    panel = Panel()
    assert panel.root() is not None
    plugin.unload()
    assert iface.drop_handlers == []
    wait_for(lambda: panel.root() is None)
    assert "Portolan" not in [
        provider.name() for provider in QgsApplication.dataItemProviderRegistry().providers()
    ]
