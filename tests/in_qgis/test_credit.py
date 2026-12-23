"""The credit and the source record of each layer that the plugin adds."""

from __future__ import annotations

import json
import re
from dataclasses import replace
from pathlib import Path

import pytest
from qgis.core import (
    QgsExpression,
    QgsExpressionContext,
    QgsExpressionContextUtils,
    QgsLayoutItemLabel,
    QgsLayoutItemMap,
    QgsMapSettings,
    QgsPrintLayout,
    QgsProject,
    QgsRasterLayer,
    QgsRectangle,
    QgsVectorLayer,
)
from qgis.PyQt.QtWidgets import QApplication, QPushButton

from portolan_registry_qgis.core.stac import read_document
from portolan_registry_qgis.gui.loading import Loader
from portolan_registry_qgis.gui.widgets import BADGE_ROLE
from portolan_registry_qgis.qgis_io.canvas import mark_preview
from portolan_registry_qgis.qgis_io.credit import COLLECTION_PROPERTY, files_of
from tests.in_qgis.conftest import wait_for
from tests.in_qgis.test_gui import asset_row, open_collection, open_item_files, open_window
from tests.stac_builders import make_collection, make_item

CREDIT = "City of Bologna (CC-BY-4.0)"


@pytest.fixture
def window(iface, server, catalog):
    """A window that shows the points collection."""
    opened = open_window(iface, server, catalog)
    open_collection(opened)
    yield opened
    opened.disconnect_canvas()


def added_layer(count=1):
    """Wait for ``count`` layers, and return the newest one."""
    project = QgsProject.instance()
    wait_for(lambda: len(project.mapLayers()) == count, timeout=60)
    return list(project.mapLayers().values())[-1]


def check_points(layer, catalog):
    """Check the credit of a layer of the points collection."""
    url = f"{catalog['base']}/points/collection.json"
    metadata = layer.metadata()
    assert metadata.title() == "Test points"
    assert metadata.abstract() == "Points along a line near Bologna."
    assert metadata.licenses() == ["CC-BY-4.0"]
    assert metadata.rights() == [CREDIT]
    assert [contact.name for contact in metadata.contacts()] == ["City of Bologna"]
    assert metadata.identifier() == url
    assert [link.url for link in metadata.links()] == [url]
    assert layer.customProperty(COLLECTION_PROPERTY) == url


@pytest.mark.parametrize(
    ("button", "name"), [("view_button", "points.pmtiles"), ("load_button", "points.parquet")]
)
def test_a_layer_keeps_its_credit_and_its_file(window, catalog, button, name):
    getattr(window.details, button).click()
    layer = added_layer()
    check_points(layer, catalog)
    (file,) = files_of(layer)
    path = catalog["root"] / name
    assert file.href == f"{catalog['base']}/{name}"
    assert file.size == path.stat().st_size
    assert file.checksum is not None
    assert file.item is None


def test_a_file_read_in_place_keeps_its_credit(window, catalog):
    asset_row(window, "relief").setSelected(True)
    window.details.add.click()
    layer = added_layer()
    check_points(layer, catalog)
    assert [file.href for file in files_of(layer)] == [f"{catalog['base']}/points/relief.tif"]


def test_a_mosaic_names_the_item_of_each_file(iface, server, catalog):
    window = open_item_files(iface, server, catalog)
    window.add_mosaic()
    layer = added_layer()
    assert layer.metadata().rights() == ["Tile Survey (CC-BY-4.0)"]
    assert {file.item: file.href for file in files_of(layer)} == {
        key: f"{catalog['base']}/tiles/{key}/{key}.tif" for key in ("a", "b")
    }
    window.disconnect_canvas()


def test_an_open_item_takes_the_credit_of_its_collection(iface, server, catalog):
    window = open_item_files(iface, server, catalog)
    tree = window.catalog_tree
    tree.node_chosen.emit(f"{catalog['base']}/tiles/a/a.json", "a", tree.tree.currentItem())
    wait_for(lambda: window.document is not None and window.document.kind == "item")
    window.details.view_button.click()
    layer = added_layer()
    assert layer.metadata().rights() == ["Tile Survey (CC-BY-4.0)"]
    assert layer.customProperty(COLLECTION_PROPERTY) == f"{catalog['base']}/tiles/collection.json"
    assert [file.item for file in files_of(layer)] == ["a"]
    window.disconnect_canvas()


def test_a_merged_layer_names_the_makers_and_licenses_of_its_items(iface, server, catalog):
    folder = catalog["root"] / "scenes"
    folder.mkdir(exist_ok=True)
    survey = {"name": "Drone Survey", "roles": ["producer"]}
    stated = {"a": {}, "b": {"license": "CC-BY-NC-4.0", "providers": [survey]}}
    for key, fields in stated.items():
        media = "image/tiff; application=geotiff; profile=cloud-optimized"
        asset = {"href": f"../tiles/{key}/{key}.tif", "type": media, "roles": ["data"]}
        properties = {"datetime": None, **fields}
        item = make_item(key, [11, 44, 13, 45], properties=properties, assets={"data": asset})
        (folder / f"{key}.json").write_text(json.dumps(item))
    city = {"name": "City of Bologna", "roles": ["producer"]}
    collection = make_collection(
        "scenes", ["./a.json", "./b.json"], license="CC-BY-4.0", providers=[city]
    )
    (folder / "collection.json").write_text(json.dumps(collection))
    window = open_item_files(iface, server, catalog)
    tree = window.catalog_tree
    url = f"{catalog['base']}/scenes/collection.json"
    tree.node_chosen.emit(url, "scenes", tree.tree.currentItem())
    wait_for(lambda: window.document is not None and window.document.href == url)
    window.add_mosaic()
    rights = added_layer().metadata().rights()
    assert rights == ["City of Bologna, Drone Survey (CC-BY-4.0, CC-BY-NC-4.0)"]
    window.disconnect_canvas()


def test_full_detail_of_an_item_takes_the_credit_of_its_collection(
    window, iface, catalog, monkeypatch
):
    """The preview of an item can offer full detail after another dataset opens."""
    given = []
    monkeypatch.setattr(Loader, "add_detail", lambda _self, dataset, *_args: given.append(dataset))
    folder = catalog["root"] / "listed"
    folder.mkdir(exist_ok=True)
    asset = {
        "href": "../tiles/items.parquet",
        "type": "application/vnd.apache.parquet",
        "roles": ["collection-mirror"],
    }
    links = [{"rel": "collection", "href": "../points/collection.json"}]
    item = make_item("a", [11, 44, 13, 45], assets={"items": asset}, links=links)
    (folder / "a.json").write_text(json.dumps(item))
    iface.canvas.setExtent(QgsRectangle(11, 44, 11.001, 44.001))
    layer = QgsRasterLayer(str(catalog["root"] / "points" / "relief.tif"), "a (preview)")
    mark_preview(layer, f"{catalog['base']}/listed/a.json", "a")
    QgsProject.instance().addMapLayer(layer)
    iface.canvas.setExtent(QgsRectangle(11, 44, 11.001, 44.0011))

    def buttons():
        return [button for item in iface.bar.items() for button in item.findChildren(QPushButton)]

    wait_for(buttons)
    buttons()[0].click()
    wait_for(lambda: given)
    assert given[0].credit.line == CREDIT


def test_an_item_row_takes_the_credit_of_its_item(iface, server, catalog):
    base = catalog["base"]
    folder = catalog["root"] / "mixed"
    folder.mkdir(exist_ok=True)
    survey = {"name": "Drone Survey", "roles": ["producer"]}
    files = {
        "a": ("image/tiff; application=geotiff", "../tiles/a/a.tif"),
        "b": ("application/vnd.pmtiles", "../points.pmtiles"),
    }
    for key, (media, href) in files.items():
        item = make_item(
            key,
            [11, 44, 13, 45],
            properties={"datetime": None, "license": "CC-BY-NC-4.0", "providers": [survey]},
            assets={"data": {"href": href, "type": media, "roles": ["data"]}},
        )
        (folder / f"{key}.json").write_text(json.dumps(item))
    collection = make_collection("mixed", ["./a.json", "./b.json"], license="CC-BY-4.0")
    (folder / "collection.json").write_text(json.dumps(collection))
    window = open_item_files(iface, server, catalog)
    tree = window.catalog_tree
    url = f"{base}/mixed/collection.json"
    tree.node_chosen.emit(url, "mixed", tree.tree.currentItem())
    wait_for(lambda: window.document is not None and window.document.href == url)
    rows = window.details.assets
    wait_for(
        lambda: (
            [
                rows.topLevelItem(i).data(0, BADGE_ROLE) is not None
                for i in range(rows.topLevelItemCount())
            ]
            == [True, True]
        )
    )
    rows.selectAll()
    window.details.add.click()
    added_layer(2)
    for layer in QgsProject.instance().mapLayers().values():
        assert layer.metadata().rights() == ["Drone Survey (CC-BY-NC-4.0)"]
        assert layer.customProperty(COLLECTION_PROPERTY) == url
    window.disconnect_canvas()


def test_the_credit_stays_with_a_saved_project(window, catalog, tmp_path):
    window.details.view_button.click()
    layer = added_layer()
    files = files_of(layer)
    project = QgsProject.instance()
    assert project.write(str(tmp_path / "saved.qgz"))
    project.clear()
    assert project.read(str(tmp_path / "saved.qgz"))
    layer = added_layer()
    check_points(layer, catalog)
    assert files_of(layer) == files


def test_every_style_keeps_the_source_files(window, catalog):
    window.details.view_button.click()
    layer = added_layer()
    files = files_of(layer)
    manager = layer.styleManager()
    assert len(manager.styles()) > 1
    for name in manager.styles():
        assert manager.setCurrentStyle(name)
        assert files_of(layer) == files
        check_points(layer, catalog)


def test_full_detail_of_an_earlier_preview_takes_its_publisher_from_the_registry(
    window, catalog, monkeypatch
):
    url = f"{catalog['base']}/tiles/collection.json"
    links = [{"rel": "root", "href": f"{catalog['base']}/catalog.json"}]
    collection = make_collection("bare", other_links=links)
    document = read_document(collection, url)
    entry = replace(window.registry_list.entries[0], producers=("City of Modena",))
    monkeypatch.setattr(window.registry_list, "entry_for", {entry.url: entry}.get)
    assert window.dataset(document).credit.maker == "City of Modena"


def test_a_layout_label_shows_the_credit(window):
    window.details.view_button.click()
    layer = added_layer()
    project = QgsProject.instance()
    layout = QgsPrintLayout(project)
    layout.initializeDefaults()
    shown = QgsLayoutItemMap(layout)
    shown.setId("main")
    shown.attemptSetSceneRect(shown.rect().adjusted(0, 0, 100, 100))
    shown.setExtent(QgsRectangle(11, 44, 13, 45))
    shown.setLayers([layer])
    shown.setKeepLayerSet(True)
    layout.addLayoutItem(shown)
    label = QgsLayoutItemLabel(layout)
    label.setText("[% array_to_string(map_credits('main')) %]")
    layout.addLayoutItem(label)
    assert label.currentText() == CREDIT

    # The expression that docs/use.md gives for the Copyright Label decoration.
    use = (Path(__file__).parents[2] / "docs" / "use.md").read_text(encoding="utf-8")
    found = re.search(r"`\[% (array_to_string\(array_distinct\(.*?) %\]`", use)
    assert found is not None
    blank = QgsVectorLayer("Point", "blank", "memory")
    settings = QgsMapSettings()
    # The settings hold weak references only.
    copy = layer.clone()
    project.addMapLayers([blank, copy], False)
    settings.setLayers([layer, blank, copy])
    assert len(settings.layers()) == 3
    shown_scope = QgsExpressionContextUtils.mapSettingsScope(settings)
    assert QgsExpression(found[1]).evaluate(QgsExpressionContext([shown_scope])) == CREDIT

    context = QgsExpressionContext([QgsExpressionContextUtils.projectScope(project)])
    text = f"array_to_string(layer_property('{layer.id()}', 'attribution'))"
    assert QgsExpression(text).evaluate(context) == CREDIT


def test_copy_citation(window, catalog):
    assert not window.details.cite.isHidden()
    window.details.cite.click()
    url = f"{catalog['base']}/points/collection.json"
    assert QApplication.clipboard().text() == f"City of Bologna. Test points. {url}"
    window.catalog_tree.header.clicked.emit()
    wait_for(lambda: window.document is not None and window.document.kind == "catalog")
    assert window.details.cite.isHidden()
