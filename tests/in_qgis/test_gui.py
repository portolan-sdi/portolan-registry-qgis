from __future__ import annotations

import dataclasses
import threading
import time
import urllib.parse
from html import escape as html_escape
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from qgis.core import (
    Qgis,
    QgsApplication,
    QgsCoordinateReferenceSystem,
    QgsFeature,
    QgsGeometry,
    QgsProject,
    QgsRectangle,
    QgsSettings,
    QgsVectorLayer,
    QgsVectorTileLayer,
)
from qgis.PyQt.QtCore import QEvent, QSize, Qt
from qgis.PyQt.QtGui import QColor, QDesktopServices, QPalette
from qgis.PyQt.QtWidgets import QComboBox, QFileDialog, QMessageBox, QPushButton

import portolan_registry_qgis
from portolan_registry_qgis import plugin as plugin_module
from portolan_registry_qgis.core import loadable, parquet_query
from portolan_registry_qgis.core import stac as stac_module
from portolan_registry_qgis.core.credits import Dataset, credit_of
from portolan_registry_qgis.core.format import human_size
from portolan_registry_qgis.core.scope import Everything
from portolan_registry_qgis.core.stac import Asset, read_document
from portolan_registry_qgis.gui import details as details_module
from portolan_registry_qgis.gui import downloads as downloads_module
from portolan_registry_qgis.gui import loading as loading_module
from portolan_registry_qgis.gui import pictures, style
from portolan_registry_qgis.gui import registry_list as registry_list_module
from portolan_registry_qgis.gui import tasks as tasks_module
from portolan_registry_qgis.gui import widgets as widgets_module
from portolan_registry_qgis.gui import window as window_module
from portolan_registry_qgis.gui.scope import DRAW, EVERYTHING, FROM_LAYER, MAP_VIEW
from portolan_registry_qgis.gui.widgets import DETAIL_ROLE, ON_MAP_ROLE, ROLE
from portolan_registry_qgis.gui.window import SETTINGS_GROUP, RegistryWindow
from portolan_registry_qgis.qgis_io import layers as layer_io
from portolan_registry_qgis.qgis_io import mosaic, network, parquet_layer
from portolan_registry_qgis.qgis_io.canvas import PREVIEW_OF, PREVIEW_TITLE, add_layers
from portolan_registry_qgis.qgis_io.documents import DocumentCache
from portolan_registry_qgis.qgis_io.downloader import DownloadJob
from portolan_registry_qgis.qgis_io.items import find_items
from portolan_registry_qgis.qgis_io.layers import PMTILES_PROPERTY
from portolan_registry_qgis.qgis_io.log import Messages
from portolan_registry_qgis.qgis_io.settings import (
    BROWSER_URL_SETTING,
    REGISTRY_URL_SETTING,
    TILE_SERVICE_SETTING,
)
from portolan_registry_qgis.qgis_io.tileserver import TileServer, open_archive
from tests.stac_builders import make_collection

from .conftest import slow_down, wait_for, write_tile_service

_SECTIONS_GROUP = f"QgsCollapsibleGroupBox/{SETTINGS_GROUP}"


def _forget_layout():
    settings = QgsSettings()
    for key in (window_module.GEOMETRY_SETTING, window_module.SPLITTER_SETTING, _SECTIONS_GROUP):
        settings.remove(key)


@pytest.fixture(autouse=True)
def fresh_layout():
    # The window keeps its size and open sections in the QGIS settings. Each
    # test starts from the defaults and leaves none of its own behind.
    _forget_layout()
    yield
    _forget_layout()


def rows(view):
    if hasattr(view, "topLevelItem"):
        return [view.topLevelItem(i).text(0) for i in range(view.topLevelItemCount())]
    return [view.item(i).text() for i in range(view.count())]


def shown(window):
    return f"{window.details.title.text()} {window.details.description.text()} {window.details.facts.text()}"


def float_window(window, width=1000, height=700):
    """Show ``window`` as a floating panel of this size."""
    window.setFloating(True)
    window.show()
    window.resize(width, height)
    QgsApplication.processEvents()


def open_window(iface, server, catalog):
    window = RegistryWindow(iface, server, f"{catalog['base']}/registry.json")
    # Recent lists the collections that earlier windows opened, above the catalog.
    wait_for(lambda: rows(window.registry_list.catalogs)[-1:] == ["Test catalog"])
    return window


def catalog_row(window):
    """Return the row of the test catalog in the publisher list."""
    listed = window.registry_list.catalogs
    return listed.item(listed.count() - 1)


def open_catalog(window):
    window.registry_list.catalogs.itemClicked.emit(catalog_row(window))
    wait_for(lambda: rows(window.catalog_tree.tree) == ["Test points", "Missing"])


def open_collection(window):
    open_catalog(window)
    window.catalog_tree.tree.setCurrentItem(window.catalog_tree.tree.topLevelItem(0))
    wait_for(lambda: window.details.assets.topLevelItemCount() > 0)


def test_registry_lists_and_filters(iface, server, catalog):
    window = open_window(iface, server, catalog)
    listed = window.registry_list
    assert listed.tabs.text("publishers") == "Publishers  1"
    assert listed.search.placeholderText() == "Search publishers"
    assert listed.shown.isHidden()
    listed.search.setText("nothing like this")
    assert rows(listed.catalogs) == []
    assert listed.message.title.text() == "No matches"
    assert listed.message.text.text() == "No publisher matches these filters."
    assert listed.message.button.isHidden()
    assert listed.shown.text() == "0 of 1 publisher"
    listed.search.setText("test")
    assert rows(listed.catalogs) == ["Test catalog"]
    assert listed.message.isHidden()
    # Far from the catalog's extent, the extent filter hides it.
    iface.canvas.setExtent(QgsRectangle(-80, 30, -70, 40))
    listed.in_extent.setChecked(True)
    assert rows(listed.catalogs) == []
    # One button drops the filter on the map view.
    assert listed.message.button.text() == "Search everywhere"
    listed.message.button.click()
    assert not listed.in_extent.isChecked()
    assert rows(listed.catalogs) == ["Test catalog"]
    listed.in_extent.setChecked(True)
    iface.canvas.setExtent(QgsRectangle(10, 43, 14, 46))
    assert rows(listed.catalogs) == ["Test catalog"]
    window.disconnect_canvas()


def test_no_status_filter(iface, server, catalog):
    # Users do not filter by validation status. A catalog that is not valid
    # still shows its status in its row.
    window = open_window(iface, server, catalog)
    assert not hasattr(window, "status")
    assert window.pages.widget(0).findChildren(QComboBox) == []
    window.disconnect_canvas()


def test_deprecated_publisher_shows_a_label_and_its_successor(iface, server, catalog):
    window = open_window(iface, server, catalog)
    listed = window.registry_list
    (entry,) = listed.entries
    new = dataclasses.replace(entry, id="new", title="New catalog", url=f"{entry.url}?new")
    old = dataclasses.replace(
        entry,
        deprecated=True,
        deprecated_since="2026-11-02T08:30:00Z",
        deprecated_reason="Moved.",
        superseded_by="new",
    )
    listed.entries = [new, old]
    assert widgets_module.catalog_label(old) == "Deprecated"
    assert widgets_module.catalog_label(dataclasses.replace(old, status="stale")) == (
        "Deprecated  Stale"
    )
    assert widgets_module.catalog_label(new) is None
    item = listed.catalogs.item(listed.catalogs.count() - 1)
    assert item.data(ROLE) == old
    tip = item.toolTip().split("<br>")
    assert tip[-3:] == ["Deprecated since 2026-11-02", "Moved.", "Replaced by New catalog"]
    assert listed.shown.text() == "2 publishers"
    window.disconnect_canvas()


def test_unreachable_registry_says_so(iface, server, catalog):
    window = RegistryWindow(iface, server, f"{catalog['base']}/gone.json")
    message = window.registry_list.message
    assert message.title.text() == "Reading the Portolan registry\u2026"
    wait_for(lambda: message.title.text() == "Can't reach the registry")
    assert any("Could not read the Portolan" in item.text() for item in iface.bar.items())
    # A search has no list to filter, so the message stays.
    window.registry_list.search.setText("test")
    assert not message.isHidden()
    window.registry_list.search.clear()
    message.button.click()
    assert message.title.text() == "Reading the Portolan registry\u2026"
    wait_for(lambda: message.title.text() == "Can't reach the registry")
    window.disconnect_canvas()


@pytest.fixture
def collection_window(iface, server, catalog):
    """A window that shows the points collection."""
    window = open_window(iface, server, catalog)
    open_collection(window)
    yield window
    window.disconnect_canvas()


def test_assets_show_only_files_qgis_opens(collection_window):
    window = collection_window
    names = rows(window.details.assets)
    # Only the files QGIS can open show. The archive that is both a link and
    # the "visual" asset shows once. Styles and the thumbnail do not show.
    assert names == ["Point tiles", "geojson", "relief", "data"]
    badges = {
        name: window.details.assets.topLevelItem(i).data(0, DETAIL_ROLE)[0]
        for i, name in enumerate(names)
    }
    assert badges["Point tiles"] == "PMTiles"
    assert badges["data"] == "GeoParquet"
    assert badges["relief"] == "COG"
    assert window.details.tabs.text("files") == f"Files  {len(names)}"
    assert "Map styles" in window.details.facts.text()


def test_details_show_plain_facts(collection_window):
    window = collection_window
    assert "Test points" in shown(window)
    assert "CC-BY-4.0" in shown(window)
    # The line under the title names the makers. The facts give the total size,
    # and show no STAC type or ID, and no extent coordinates.
    facts = window.details.facts.text()
    assert window.details.byline.text().startswith("City of Bologna")
    total = sum(asset.size for asset in window.document.assets)
    assert ">Size<" in facts
    assert human_size(total) in facts
    for hidden in (">Type<", ">ID<", ">Extent<", "11.0000"):
        assert hidden not in facts


def test_the_bar_acts_on_the_dataset_or_on_the_selected_files(collection_window):
    details = collection_window.details
    bar = details.bar
    assert not bar.area.isHidden()
    assert collection_window.zoom.isEnabled()
    assert bar.download.isEnabled()
    # Nothing starts selected, so the bar acts on the dataset.
    assert details.assets.selectedItems() == []
    assert bar.selection_row.isHidden()
    assert bar.split.main.text() == "View on map"
    details.tabs.choose("files")
    asset_row(collection_window, "data").setSelected(True)
    asset_row(collection_window, "geojson").setSelected(True)
    assert bar.selected.text() == "2 files selected"
    assert details.add.text() == "Add to map"
    assert details.add.isEnabled()
    assert details.download_files.isEnabled()
    assert bar.main_row.isHidden()
    # Another page hides the files, so their selection goes.
    details.tabs.choose("overview")
    assert details.assets.selectedItems() == []
    assert not bar.main_row.isHidden()


def test_the_main_button_follows_the_area(collection_window):
    details = collection_window.details
    main = details.bar.split.main
    assert details.bar.area.text().startswith("Area: Everything")
    details.scope_picker.choose(MAP_VIEW)
    assert details.bar.area.text().startswith("Area: Map view")
    assert main.text() == "Load data in area"
    # The vector tiles show the whole dataset, so the menu keeps them.
    assert details.bar.view.isEnabled()
    details.scope_picker.choose(EVERYTHING)
    assert main.text() == "View on map"
    assert details.bar.load.text() == "Load full data"


def test_a_long_description_shows_its_first_lines(collection_window):
    description = collection_window.details.description
    description.resize(300, 200)
    description.setText("Trees of the city. " * 60)
    assert description.full.isHidden()
    assert not description.more.isHidden()
    description.more.click()
    assert not description.full.isHidden()
    assert description.more.isHidden()
    description.setText("See the [guide](https://x.test/guide).")
    # The links take the color of the panel, not the blue of the application.
    assert 'href="https://x.test/guide"' in description.full.text()
    assert style.link(style.theme()).name() in description.full.text()
    assert not description.full.isHidden()
    assert description.more.isHidden()


def form_fields(url):
    return {key: values[0] for key, values in parse_qs(urlsplit(url).query).items()}


def test_report_a_problem_opens_the_registry_form(collection_window, monkeypatch):
    opened = []
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda url: opened.append(url.toString()))
    assert collection_window.report.isVisible()
    collection_window.report.trigger()
    (url,) = opened
    assert url.startswith("https://github.com/portolan-sdi/portolan-registry/issues/new?")
    fields = form_fields(url)
    href = collection_window.document.href
    assert fields["template"] == "dataset-problem.yml"
    assert fields["catalog-id"] == "test"
    assert fields["dataset"].startswith(f"STAC document: {href}\nBrowser page: https://")
    assert fields["observed"].count("-") == 2
    assert fields["tool"].startswith("Portolan Registry QGIS plugin ")
    assert f", QGIS {Qgis.version()}" in fields["tool"]


def test_report_a_problem_hides_outside_the_registry(collection_window, monkeypatch):
    window = collection_window
    entry = catalog_row(window).data(ROLE)
    outside = dataclasses.replace(entry, id=entry.url)
    for opened, offered in ((outside, False), (None, False), (entry, True)):
        monkeypatch.setattr(window, "_catalog", opened)
        window.show_document(window.document)
        assert window.report.isVisible() is offered


@pytest.mark.parametrize("duckdb", ["1.5.0", None], ids=["duckdb", "no-duckdb"])
def test_report_a_bug_fills_the_versions(iface, server, catalog, monkeypatch, duckdb):
    opened = []
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda url: opened.append(url.toString()))
    monkeypatch.setattr(parquet_query, "duckdb_status", lambda: (duckdb is not None, duckdb))
    window = open_window(iface, server, catalog)
    assert window.report_bug.text() == "Report a plugin bug \u2197"
    window.report_bug.trigger()
    (url,) = opened
    assert url.startswith("https://github.com/portolan-sdi/portolan-registry-qgis/issues/new?")
    fields = form_fields(url)
    assert fields["template"] == "plugin-problem.yml"
    version = fields["version"]
    for name in ("Portolan Registry 0.", f"QGIS {Qgis.version()}", "Qt ", "Python ", "GDAL "):
        assert name in version
    assert f"DuckDB {duckdb or 'not installed'}" in version
    window.disconnect_canvas()


def test_a_missing_collection_says_so_in_the_details(collection_window):
    window = collection_window
    window.catalog_tree.tree.setCurrentItem(window.catalog_tree.tree.topLevelItem(1))
    wait_for(lambda: "Could not read" in window.details.description.text())


def test_pictures_and_navigation(iface, server, catalog):
    window = open_window(iface, server, catalog)
    float_window(window)
    assert window.screen_name == window_module.HOME
    assert not window.logo.isHidden()
    assert window.back.isHidden()
    open_catalog(window)
    assert window.pages.currentIndex() == 1
    assert window.back.text() == "\u2039  Publishers"
    assert window.catalog_tree.header.title.text() == "Test catalog"
    assert "1 collection" in window.catalog_tree.header.summary.text()
    # The registry's logo shows in the header.
    wait_for(lambda: not window.catalog_tree.header.logo.isHidden())
    window.catalog_tree.tree.setCurrentItem(window.catalog_tree.tree.topLevelItem(0))
    wait_for(lambda: window.details.hero.has_picture)
    # The header brings back the catalog's own details.
    window.catalog_tree.header.clicked.emit()
    wait_for(lambda: window.document is not None and window.document.kind == "catalog")
    assert window.details.bar.split.main.text() == "Download\u2026"
    # The catalog lists no sized files, so the registry's total stands in.
    assert "123.5 KB" in window.details.facts.text()
    window.back.click()
    assert window.pages.currentIndex() == 0
    # Opening the same catalog again keeps its tree.
    window.registry_list.catalogs.itemClicked.emit(window.registry_list.catalogs.item(0))
    assert rows(window.catalog_tree.tree) == ["Test points", "Missing"]
    window.close()
    window.disconnect_canvas()


def test_the_progress_stays_in_sight_when_a_dataset_cannot_be_read(iface, server, catalog):
    window = open_window(iface, server, catalog)
    float_window(window)
    open_collection(window)
    bar = window.details.bar
    assert bar.isAncestorOf(window.tasks)
    tree = window.catalog_tree.tree
    tree.setCurrentItem(tree.topLevelItem(1))
    assert not bar.isAncestorOf(window.tasks)
    wait_for(lambda: "Could not read" in window.details.description.text())
    assert bar.isHidden()
    assert not bar.isAncestorOf(window.tasks)
    window.disconnect_canvas()


def test_a_read_that_ends_leaves_the_focus(iface, server, catalog):
    window = open_window(iface, server, catalog)
    float_window(window)
    window.activateWindow()
    open_catalog(window)
    tree = window.catalog_tree.tree
    tree.setCurrentItem(tree.topLevelItem(0))
    window.search.setFocus()
    wait_for(lambda: window.details.assets.topLevelItemCount() > 0)
    assert not tree.hasFocus()
    window.disconnect_canvas()


def open_favorites_offline(iface, server, catalog):
    """Return a window that lists one favorite and cannot read its registry."""
    window = open_window(iface, server, catalog)
    open_collection(window)
    window.details.favorite.click()
    listed = window.registry_list
    listed.reload(f"{catalog['base']}/no-registry.json")
    wait_for(lambda: listed.message.title.text() == "Can't reach the registry")
    listed.tabs.choose("favorites")
    return window


def open_a_favorite_offline(iface, server, catalog):
    """Return a window that shows a favorite, and that has no registry entry for its catalog."""
    window = open_favorites_offline(iface, server, catalog)
    window._catalog = None  # noqa: SLF001 - a new panel has no open catalog
    listed = window.registry_list.catalogs
    listed.itemClicked.emit(listed.item(0))
    wait_for(lambda: window.document is not None and window.document.kind == "collection")
    return window


def test_saved_collections_open_without_the_registry(iface, server, catalog):
    window = open_favorites_offline(iface, server, catalog)
    listed = window.registry_list
    assert rows(listed.catalogs) == ["Test points"]
    assert listed.message.isHidden()
    listed.tabs.choose("publishers")
    assert listed.message.title.text() == "Can't reach the registry"
    assert listed.message.button.text() == "Try again"
    listed.toggle_favorite(listed.favorites[0])
    window.disconnect_canvas()


def test_a_drawing_during_an_open_leaves_the_filter_on(iface, server, catalog):
    window = open_item_files(iface, server, catalog)
    details = window.details
    details.scope_picker.choose(DRAW)
    window.show_document(window.document)
    assert not details.items_filter.isEnabled()
    details.scope_picker.choose(EVERYTHING)
    assert details.items_filter.isEnabled()
    assert not details.items_filter.isChecked()
    window.disconnect_canvas()


def test_the_open_catalog_gets_its_entry_when_the_registry_arrives(iface, server, catalog):
    window = open_a_favorite_offline(iface, server, catalog)
    listed = window.registry_list
    assert not window.report.isVisible()
    listed.reload(f"{catalog['base']}/registry.json")
    wait_for(window.report.isVisible)
    assert window.catalog_tree.header.title.text() == "Test catalog"
    assert rows(window.catalog_tree.tree) == ["Test points", "Missing"]
    listed.toggle_favorite(listed.favorites[0])
    window.disconnect_canvas()


def test_the_registry_arrives_while_a_saved_collection_opens(iface, server, catalog, monkeypatch):
    window = open_favorites_offline(iface, server, catalog)
    listed = window.registry_list
    saved = listed.favorites[0]
    root = f"{catalog['base']}/catalog.json"
    held: list[Any] = []
    read = window._documents.open  # noqa: SLF001 - the test ends the reads itself

    def hold(href, then, *, quiet=False):
        if href == root:
            held.append(then)
        else:
            read(href, then, quiet=quiet)

    monkeypatch.setattr(window._documents, "open", hold)  # noqa: SLF001 - as above
    window._catalog = None  # noqa: SLF001 - a new panel has no open catalog
    # The catalog has no link to the second collection.
    gone = dataclasses.replace(saved, path=(f"{catalog['base']}/gone.json",))
    for target in (saved, gone):
        listed.collection_chosen.emit(target)
    listed.reload(f"{catalog['base']}/registry.json")
    wait_for(lambda: window._catalog.registered)  # noqa: SLF001 - the menu needs a document
    monkeypatch.setattr(window._documents, "open", read)  # noqa: SLF001 - as above
    for then in held:
        read(root, then)
    wait_for(lambda: window.document is not None and window.document.href == saved.href)
    assert rows(window.catalog_tree.tree) == ["Test points", "Missing"]
    listed.toggle_favorite(saved)
    window.disconnect_canvas()


def test_a_late_read_does_not_replace_the_chosen_page(iface, server, catalog, monkeypatch):
    window = open_window(iface, server, catalog)
    held: list[Any] = []
    read = window._documents.open  # noqa: SLF001 - the test ends the read itself
    monkeypatch.setattr(
        window._documents,  # noqa: SLF001 - as above
        "open",
        lambda _href, then, **_kwargs: held.append(then),
    )
    listed = window.registry_list.entries[0]
    slow = dataclasses.replace(listed, url=f"{catalog['base']}/slow.json")
    window.registry_list.catalog_chosen.emit(slow)
    monkeypatch.setattr(window._documents, "open", read)  # noqa: SLF001 - as above
    window.registry_list.catalog_chosen.emit(listed)
    wait_for(lambda: window.document is not None)
    for then in held:
        then(None, OSError("too late"))
    assert window.document.href == listed.url
    assert "too late" not in window.details.description.text()
    window.disconnect_canvas()


def test_the_extent_of_a_publisher_shows_when_the_registry_arrives(iface, server, catalog):
    window = open_a_favorite_offline(iface, server, catalog)
    listed = window.registry_list
    window.catalog_tree.header.clicked.emit()
    wait_for(lambda: window.document is not None and window.document.kind == "catalog")
    assert window.details.hero.isHidden()
    listed.reload(f"{catalog['base']}/registry.json")
    wait_for(lambda: not window.details.hero.isHidden())
    listed.toggle_favorite(listed.favorites[0])
    window.disconnect_canvas()


def test_a_publisher_opens_on_its_own_page_again(iface, server, catalog):
    window = open_window(iface, server, catalog)
    float_window(window)
    window.activateWindow()
    open_catalog(window)
    window.back.click()
    window._catalog = None  # noqa: SLF001 - as after a visit to another publisher
    window.registry_list.catalogs.itemClicked.emit(catalog_row(window))
    wait_for(lambda: window.document is not None)
    QgsApplication.processEvents()
    assert window.catalog_tree.tree.hasFocus()
    assert window.document.kind == "catalog"
    window.disconnect_canvas()


def test_a_cleared_panel_takes_the_last_events(iface, server, catalog):
    window = open_window(iface, server, catalog)
    body = window.__dict__.pop("body")
    assert not window.eventFilter(body, QEvent(QEvent.Type.Resize))
    window.body = body
    window.disconnect_canvas()


def test_the_header_keeps_its_mark_when_the_panel_widens(iface, server, catalog):
    window = open_window(iface, server, catalog)
    float_window(window, width=400)
    open_catalog(window)
    header = window.catalog_tree.header
    window.catalog_tree.mark_header(chosen=True)
    # The sidebar marks the open page. A screen of its own has nothing to mark.
    assert header._shade != "wash"  # noqa: SLF001 - the shade shows only in the paint
    window.resize(1000, 700)
    wait_for(lambda: header._shade == "wash")  # noqa: SLF001 - the shade shows only in the paint
    window.disconnect_canvas()


def test_the_byline_keeps_the_spelling_of_a_maker(iface, server, catalog):
    window = open_window(iface, server, catalog)
    open_collection(window)
    byline = window.details._byline  # noqa: SLF001 - the text needs no whole catalog
    assert byline(window.document, None, ("geoBoundaries",)).startswith("geoBoundaries")
    assert not byline(window.document, None, ()).startswith("updated")
    window.disconnect_canvas()


def test_a_fact_keeps_the_text_of_its_link(iface, server, catalog):
    window = open_window(iface, server, catalog)
    window.details.facts.show_facts([("Source", '<a href="https://x.test/@link-ed">x</a>')])
    assert "https://x.test/@link-ed" in window.details.facts.text()
    window.disconnect_canvas()


def test_a_narrow_panel_shows_one_screen_at_a_time(iface, server, catalog):
    window = open_window(iface, server, catalog)
    float_window(window, 360)
    open_catalog(window)
    assert window.screen_name == window_module.PUBLISHER
    assert not window.catalog_tree.isHidden()
    assert window.details.isHidden()
    assert window.search.isHidden()
    tree = window.catalog_tree.tree
    tree.setCurrentItem(tree.topLevelItem(0))
    tree.itemClicked.emit(tree.topLevelItem(0), 0)
    assert window.screen_name == window_module.DATASET
    assert window.catalog_tree.isHidden()
    assert not window.details.isHidden()
    assert window.back.text() == "\u2039  Test catalog"
    # A wide panel shows both again, and the back button leads to the publishers.
    float_window(window, 760)
    assert not window.catalog_tree.isHidden()
    assert not window.details.isHidden()
    assert window.back.text() == "\u2039  Publishers"
    float_window(window, 360)
    window.back.click()
    assert window.screen_name == window_module.PUBLISHER
    window.back.click()
    assert window.screen_name == window_module.HOME
    assert not window.search.isHidden()
    window.close()
    window.disconnect_canvas()


def test_a_search_beside_a_dataset_shows_its_results(iface, server, catalog):
    window = open_window(iface, server, catalog)
    float_window(window)
    open_collection(window)
    window.search.setText("test")
    window.search.textEdited.emit("test")
    assert window.screen_name == window_module.HOME
    assert rows(window.registry_list.catalogs) == ["Test catalog"]
    window.close()
    window.disconnect_canvas()


def test_the_menu_shows_what_acts_on_the_open_dataset(iface, server, catalog):
    window = open_window(iface, server, catalog)
    inside = (window.zoom, window.open_browser, window.cite, window.report)
    assert not any(action.isVisible() for action in inside)
    assert window.refresh.isVisible()
    open_collection(window)
    assert all(action.isVisible() for action in inside)
    window.menu.open_at(window.more)
    assert window.menu.isVisible()
    window.menu.hide()
    window.refresh.trigger()
    assert window.screen_name == window_module.HOME
    assert not any(action.isVisible() for action in inside)
    window.disconnect_canvas()


def asset_row(window, name):
    """Return the file row named ``name``. An item row matches the title of its item too."""
    return next(
        window.details.assets.topLevelItem(i)
        for i in range(window.details.assets.topLevelItemCount())
        if name
        in (
            window.details.assets.topLevelItem(i).text(0),
            getattr(window.details.assets.topLevelItem(i).data(0, ROLE), "title", None),
        )
    )


def test_add_styled_tiles_and_assets(iface, server, catalog):
    window = open_window(iface, server, catalog)
    open_collection(window)
    # Zoom out first, so the map extent holds every point.
    iface.canvas.setExtent(QgsRectangle(0, 30, 30, 60))
    window.details.scope_picker.choose(MAP_VIEW)
    for name in ("Point tiles", "geojson", "data"):
        asset_row(window, name).setSelected(True)
    assert window.details.add.isEnabled()
    window.details.add.click()
    wait_for(lambda: len(QgsProject.instance().mapLayers()) == 3, timeout=60)
    added = {layer.name(): layer for layer in QgsProject.instance().mapLayers().values()}
    tiles = added["Point tiles"]
    assert isinstance(tiles, QgsVectorTileLayer)
    assert tiles.styleManager().currentStyle() == "style-red"
    assert tiles.customProperty(PMTILES_PROPERTY).endswith("points.pmtiles")
    assert added["geojson"].isValid()
    assert added["points"].featureCount() == 200
    window.zoom.trigger()
    extent = iface.canvas.extent()
    assert extent.contains(QgsRectangle(11.5, 44.2, 12.5, 44.8))
    window.disconnect_canvas()


def test_add_csv_reads_its_header_off_the_main_thread(iface, server, catalog, monkeypatch):
    on_main = []
    real = layer_io.csv_header

    def header(url):
        on_main.append(threading.current_thread() is threading.main_thread())
        return real(url)

    monkeypatch.setattr(layer_io, "csv_header", header)
    said: list[str] = []

    messages = Messages(iface)
    monkeypatch.setattr(messages, "info", said.append)
    monkeypatch.setattr(messages, "warn", said.append)
    tasks = tasks_module.TaskController(messages)
    loader = loading_module.Loader(None, iface, server, messages, tasks)
    href = f"{catalog['base']}/table/points.csv"
    document = read_document(make_collection("table"), f"{catalog['base']}/table/collection.json")
    asset = Asset("points", href, None, "text/csv", ("data",), None, None, "csv")
    loader.add_asset(Dataset(document, credit_of(document)), asset)
    wait_for(lambda: said, timeout=60)
    assert said[0].startswith("Added points.")
    assert on_main == [False]
    (layer,) = QgsProject.instance().mapLayers().values()
    assert layer.crs().authid() == "EPSG:4326"
    assert layer.featureCount() == 20


def test_parquet_in_a_small_extent(iface, server, catalog):
    window = open_window(iface, server, catalog)
    open_collection(window)
    iface.canvas.setExtent(QgsRectangle(11.095, 44.0, 11.305, 45.0))
    window.details.scope_picker.choose(MAP_VIEW)
    # Load full data reads only the area.
    window.details.bar.load.trigger()
    wait_for(lambda: len(QgsProject.instance().mapLayers()) == 1, timeout=60)
    (layer,) = QgsProject.instance().mapLayers().values()
    assert 0 < layer.featureCount() < 200
    # Add to map under Files adds the whole file, whatever the area.
    asset_row(window, "data").setSelected(True)
    window.details.add.click()
    wait_for(lambda: len(QgsProject.instance().mapLayers()) == 2, timeout=60)
    whole = max(QgsProject.instance().mapLayers().values(), key=lambda layer: layer.featureCount())
    assert whole.featureCount() == 200
    window.disconnect_canvas()


def test_large_parquet_asks_first(iface, server, catalog, monkeypatch):
    asked = []
    answers = [QMessageBox.StandardButton.No, QMessageBox.StandardButton.Yes]

    def question(_parent, _title, text):
        asked.append(text)
        return answers[len(asked) - 1]

    monkeypatch.setattr(loading_module, "CONFIRM_FEATURES", 100)
    monkeypatch.setattr(QMessageBox, "question", question)
    window = open_window(iface, server, catalog)
    open_collection(window)
    assert window.details.scope_picker.choice() == EVERYTHING
    window.details.assets.clearSelection()
    asset_row(window, "data").setSelected(True)
    window.details.add.click()
    wait_for(lambda: len(asked) == 1, timeout=60)
    assert "about 200 features in the file" in asked[0]
    assert QgsProject.instance().mapLayers() == {}
    window.details.add.click()
    wait_for(lambda: len(QgsProject.instance().mapLayers()) == 1, timeout=60)
    (layer,) = QgsProject.instance().mapLayers().values()
    assert layer.featureCount() == 200
    window.disconnect_canvas()


def test_two_buttons_say_which_file_to_use(iface, server, catalog):
    window = open_window(iface, server, catalog)
    open_collection(window)
    # The advice lives in the two buttons, not in the file rows.
    assert not hasattr(window_module, "VIEW_OR_ANALYZE")
    assert window.details.bar.view.text() == "View on map"
    assert window.details.bar.load.text() == "Load full data"
    # Each tooltip names the format first.
    assert window.details.bar.view.toolTip().startswith("Adds the vector tiles (PMTiles).")
    assert window.details.bar.load.toolTip().startswith("Loads the GeoParquet.")
    assert loadable.VIEW_TIP in window.details.bar.view.toolTip()
    assert "Point tiles (PMTiles)" in window.details.bar.view.toolTip()
    assert loadable.LOAD_TIP in window.details.bar.load.toolTip()
    assert "data (GeoParquet)" in window.details.bar.load.toolTip()
    for name in ("data", "Point tiles", "geojson"):
        tip = asset_row(window, name).toolTip(0)
        assert loadable.VIEW_TIP not in tip
        assert loadable.LOAD_TIP not in tip
    assert not window.details.bar.mosaic.isVisible()
    window.disconnect_canvas()


def test_view_on_map_adds_the_tiles_and_load_full_data_the_parquet(iface, server, catalog):
    window = open_window(iface, server, catalog)
    open_collection(window)
    window.details.bar.view.trigger()
    wait_for(lambda: len(QgsProject.instance().mapLayers()) == 1, timeout=60)
    (tiles,) = QgsProject.instance().mapLayers().values()
    assert isinstance(tiles, QgsVectorTileLayer)
    window.details.bar.load.trigger()
    wait_for(lambda: len(QgsProject.instance().mapLayers()) == 2, timeout=60)
    added = {layer.name(): layer for layer in QgsProject.instance().mapLayers().values()}
    assert added["points"].featureCount() == 200
    window.disconnect_canvas()


def test_a_copy_that_ends_after_the_window_leaves_no_file(iface, server, catalog, monkeypatch):
    window = open_window(iface, server, catalog)
    open_collection(window)
    made = slow_down(monkeypatch, parquet_layer, "prepare")
    window.details.bar.load.trigger()
    wait_for(lambda: made, timeout=60)
    window.disconnect_canvas()
    wait_for(lambda: not made[0].path.exists())
    assert not QgsProject.instance().mapLayers()


def add_whole(window, name):
    """Add the file in row ``name`` with Add to map."""
    window.details.assets.clearSelection()
    asset_row(window, name).setSelected(True)
    window.details.add.click()


def test_a_layer_outside_the_map_moves_the_map(iface, server, catalog):
    # The partido of Pergamino loaded, but the map showed another place, so
    # the layer looked as if it did not load. QGIS zooms to a new layer only
    # in an empty project.
    window = open_window(iface, server, catalog)
    open_collection(window)
    QgsProject.instance().addMapLayer(QgsVectorLayer("Point?crs=EPSG:4326", "other", "memory"))
    far = QgsRectangle(100, 0, 101, 1)
    iface.canvas.setExtent(far)
    add_whole(window, "geojson")
    added = QgsProject.instance().mapLayersByName("geojson")[0]
    assert iface.canvas.extent().intersects(added.extent())
    assert any("The map moved to show it." in item.text() for item in iface.bar.items())
    # A layer that the map shows already leaves the map where it is.
    view = QgsRectangle(added.extent())
    view.grow(0.5)
    iface.canvas.setExtent(view)
    before = iface.canvas.extent()
    add_whole(window, "geojson")
    assert iface.canvas.extent() == before
    window.disconnect_canvas()


def _memory_layer(wkt):
    layer = QgsVectorLayer(f"{wkt.split('(')[0]}?crs=EPSG:4326", "added", "memory")
    feature = QgsFeature()
    feature.setGeometry(QgsGeometry.fromWkt(wkt))
    layer.dataProvider().addFeatures([feature])
    layer.updateExtents()
    return layer


@pytest.mark.parametrize(
    ("wkt", "moves"),
    [
        # The town of Summerland on a map of the world was one dark pixel.
        ("LineString(10 10, 10.2 10.2)", True),
        ("LineString(10 10, 40 40)", False),
        # A long, thin dataset is easy to see.
        ("LineString(10 10, 60 10.2)", False),
        # A marker shows a single point at each scale.
        ("Point(10 10)", False),
    ],
)
def test_the_map_moves_to_a_dataset_that_is_a_speck(iface, wkt, moves):
    iface.canvas.setDestinationCrs(QgsCoordinateReferenceSystem("EPSG:4326"))
    iface.canvas.setExtent(QgsRectangle(-180, -90, 180, 90))
    layer = _memory_layer(wkt)
    assert add_layers(iface.canvas, [layer]) is moves
    assert (iface.canvas.extent().width() < 10) is moves
    assert iface.canvas.extent().contains(layer.extent())


def _points_without_tiles(catalog, **roles):
    """Return the points collection without its PMTiles, with new roles for some assets."""
    href = f"{catalog['base']}/points/collection.json"
    raw = network.fetch_json(href)
    assert isinstance(raw, dict)
    raw["links"] = [link for link in raw["links"] if link["rel"] != "pmtiles"]
    raw["assets"].pop("visual")
    for key, asset_roles in roles.items():
        raw["assets"][key]["roles"] = asset_roles
    return read_document(raw, href)


def test_buttons_fall_back_to_other_formats(iface, server, catalog, monkeypatch):
    # Without PMTiles, View on map adds the COG. Without DuckDB, Load full
    # data adds the GeoJSON instead of the GeoParquet.
    monkeypatch.setattr(parquet_query, "duckdb_status", lambda: (False, None))
    window = open_window(iface, server, catalog)
    window.show_document(_points_without_tiles(catalog))
    assert window.details.bar.view.toolTip().endswith("relief (COG)")
    assert window.details.bar.load.toolTip().endswith("geojson (GeoJSON)")
    assert "Map styles" not in window.details.facts.text()
    window.details.bar.view.trigger()
    window.details.bar.load.trigger()
    names = sorted(layer.name() for layer in QgsProject.instance().mapLayers().values())
    assert names == ["geojson", "relief"]
    window.disconnect_canvas()


def test_view_on_map_adds_an_overview_cog(iface, server, catalog):
    # A collection whose only raster is an overview adds it with View on map.
    window = open_window(iface, server, catalog)
    window.show_document(_points_without_tiles(catalog, relief=["visual", "overview"]))
    tip = window.details.bar.view.toolTip()
    assert "relief (COG)" in tip
    assert tip.endswith("\nA quick preview of the whole dataset.")
    # No item gives full detail, so the zoom does not matter.
    iface.canvas.setExtent(ZOOMED_IN)
    window.details.bar.view.trigger()
    (layer,) = QgsProject.instance().mapLayers().values()
    assert layer.name() == "Test points (preview)"
    assert not layer.customProperty(PREVIEW_OF)
    iface.bar.clearWidgets()
    iface.canvas.setExtent(QgsRectangle(11.0, 44.5, 11.2, 44.7))
    QgsApplication.processEvents()
    assert _offers(iface) == []
    window.disconnect_canvas()


# The relief COG has 0.01 degree pixels. A 400 pixel canvas over 40 degrees
# has 0.1 degree pixels, and over 0.4 degrees, 0.001 degree pixels.
ZOOMED_OUT = QgsRectangle(-10, 30, 30, 70)
ZOOMED_IN = QgsRectangle(11.0, 44.0, 11.4, 44.4)
PREVIEW_TEXT = "The preview of Yearly tiles is coarse at this zoom."


def _offers(iface):
    """Return the texts of the message bar items that offer full detail."""
    return [item.text() for item in iface.bar.items() if item.findChildren(QPushButton)]


def show_preview(iface, server, catalog, **overview):
    """Show the yearly collection with the relief COG as its preview, and wait for its buttons."""
    window = open_window(iface, server, catalog)
    open_catalog(window)
    href = f"{catalog['base']}/yearly/collection.json"
    raw = network.fetch_json(href)
    assert isinstance(raw, dict)
    raw["assets"]["overview"] = {
        "href": f"{catalog['base']}/points/relief.tif",
        "type": "image/tiff; application=geotiff; profile=cloud-optimized",
        "title": "Whole area (COG)",
        "roles": ["visual", "overview"],
        **overview,
    }
    window.show_document(read_document(raw, href))
    wait_for(window.details.bar.mosaic.isEnabled)
    return window


def _detail_layer(name):
    """Wait for the full-detail layer ``name``, and return it."""
    wait_for(lambda: bool(QgsProject.instance().mapLayersByName(name)), timeout=60)
    (layer,) = QgsProject.instance().mapLayersByName(name)
    return layer


def test_view_on_map_adds_the_preview_when_zoomed_out(iface, server, catalog):
    window = show_preview(iface, server, catalog)
    details = window.details
    assert details.bar.view.toolTip().endswith(
        "Zoomed in, the button adds full detail for the area on screen."
    )
    iface.canvas.setExtent(ZOOMED_OUT)
    details.bar.view.trigger()
    (layer,) = QgsProject.instance().mapLayers().values()
    assert layer.name() == "Yearly tiles (preview)"
    assert layer.customProperty(PREVIEW_OF) == f"{catalog['base']}/yearly/collection.json"
    assert layer.customProperty(PREVIEW_TITLE) == "Yearly tiles"
    window.disconnect_canvas()


def test_view_on_map_adds_full_detail_when_zoomed_in(iface, server, catalog):
    window = show_preview(iface, server, catalog)
    iface.canvas.setExtent(ZOOMED_IN)
    window.details.bar.view.trigger()
    layer = _detail_layer("Yearly tiles 2022 (full detail)")
    # The map view covers tile a only, and the stack keeps its latest year.
    assert mosaic.sources(layer) == [f"{catalog['base']}/yearly/2022/a/a.tif"]
    assert len(QgsProject.instance().mapLayers()) == 1
    texts = [item.text() for item in iface.bar.items()]
    assert any("more detail than the preview of Yearly tiles" in text for text in texts)
    window.disconnect_canvas()


def test_view_on_map_away_from_the_collection_adds_the_preview(iface, server, catalog):
    # Zoomed in far from the tiles, full detail would find no file. The
    # preview comes instead, and the map moves to it.
    window = show_preview(
        iface,
        server,
        catalog,
        start_datetime="2022-01-01T00:00:00Z",
        end_datetime="2022-12-31T23:59:59Z",
    )
    details = window.details
    iface.canvas.setExtent(QgsRectangle(100.0, 0.0, 100.4, 0.4))
    details.bar.view.trigger()
    (layer,) = QgsProject.instance().mapLayers().values()
    assert layer.name() == "Yearly tiles (preview)"
    assert iface.canvas.extent().intersects(layer.extent())
    assert not any("chosen dates" in item.text() for item in iface.bar.items())
    # Outside the chosen dates, a note says how to get full detail.
    QgsProject.instance().clear()
    details.item_dates.start.setValue(2020)
    details.item_dates.end.setValue(2020)
    wait_for(details.bar.mosaic.isEnabled)
    iface.canvas.setExtent(QgsRectangle(100.0, 0.0, 100.4, 0.4))
    details.bar.view.trigger()
    assert QgsProject.instance().mapLayersByName("Yearly tiles (preview)")
    texts = [item.text() for item in iface.bar.items()]
    assert any("Zoom in on the data, then use View on map again" in text for text in texts)
    details.item_dates.clear.click()
    window.disconnect_canvas()


def test_the_catalog_pixel_size_decides_without_a_read(iface, server, catalog):
    # The catalog says the preview has 1 degree pixels, too coarse even zoomed
    # out. The window does not open the file, which does not exist.
    window = show_preview(
        iface,
        server,
        catalog,
        href=f"{catalog['base']}/yearly/missing.tif",
        **{"proj:transform": [1.0, 0, -180, 0, -1.0, 90], "proj:code": "EPSG:4326"},
    )
    iface.canvas.setExtent(ZOOMED_OUT)
    window.details.bar.view.trigger()
    layer = _detail_layer("Yearly tiles 2022 (full detail)")
    assert sorted(mosaic.sources(layer)) == _yearly_sources(catalog, 2022)
    window.disconnect_canvas()


def test_view_on_map_adds_full_detail_outside_the_preview_dates(iface, server, catalog):
    window = show_preview(
        iface,
        server,
        catalog,
        start_datetime="2022-01-01T00:00:00Z",
        end_datetime="2022-12-31T23:59:59Z",
    )
    details = window.details
    details.item_dates.start.setValue(2020)
    details.item_dates.end.setValue(2020)
    wait_for(details.bar.mosaic.isEnabled)
    iface.canvas.setExtent(ZOOMED_OUT)
    details.bar.view.trigger()
    # One year in the range is no stack, so the name has no year.
    layer = _detail_layer("Yearly tiles (full detail)")
    assert sorted(mosaic.sources(layer)) == _yearly_sources(catalog, 2020)
    texts = [item.text() for item in iface.bar.items()]
    assert any("does not cover the chosen dates" in text for text in texts)
    details.item_dates.clear.click()
    window.disconnect_canvas()


def test_zooming_past_a_preview_offers_full_detail_once(iface, server, catalog):
    window = show_preview(iface, server, catalog)
    iface.canvas.setExtent(ZOOMED_OUT)
    window.details.bar.view.trigger()
    assert QgsProject.instance().mapLayersByName("Yearly tiles (preview)")
    iface.bar.clearWidgets()
    iface.canvas.setExtent(ZOOMED_IN)
    wait_for(lambda: _offers(iface) == [PREVIEW_TEXT])
    # A pan at the same zoom does not offer again.
    iface.canvas.setExtent(QgsRectangle(11.1, 44.1, 11.5, 44.5))
    QgsApplication.processEvents()
    assert _offers(iface) == [PREVIEW_TEXT]
    # Back at a zoom that fits, the offer leaves. A new zoom-in offers again.
    iface.canvas.setExtent(ZOOMED_OUT)
    wait_for(lambda: _offers(iface) == [])
    iface.canvas.setExtent(ZOOMED_IN)
    wait_for(lambda: _offers(iface) == [PREVIEW_TEXT])
    (item,) = [item for item in iface.bar.items() if item.findChildren(QPushButton)]
    (button,) = item.findChildren(QPushButton)
    assert button.text() == "Show full detail here"
    assert button.toolTip()
    button.click()
    layer = _detail_layer("Yearly tiles 2022 (full detail)")
    assert mosaic.sources(layer) == [f"{catalog['base']}/yearly/2022/a/a.tif"]
    assert _offers(iface) == []
    window.disconnect_canvas()


def test_a_hidden_preview_offers_nothing(iface, server, catalog):
    window = show_preview(iface, server, catalog)
    iface.canvas.setExtent(ZOOMED_OUT)
    window.details.bar.view.trigger()
    (layer,) = QgsProject.instance().mapLayersByName("Yearly tiles (preview)")
    QgsProject.instance().layerTreeRoot().findLayer(layer.id()).setItemVisibilityChecked(False)
    iface.bar.clearWidgets()
    iface.canvas.setExtent(ZOOMED_IN)
    QgsApplication.processEvents()
    assert _offers(iface) == []
    window.disconnect_canvas()


def test_missing_duckdb_shows_install_help(iface, server, catalog, monkeypatch):
    shown = []
    monkeypatch.setattr(parquet_query, "duckdb_status", lambda: (False, None))
    monkeypatch.setenv("FLATPAK_ID", "org.qgis.qgis")
    monkeypatch.setattr(QMessageBox, "exec", lambda box: shown.append(box.text()))
    window = open_window(iface, server, catalog)
    open_collection(window)
    window.details.assets.clearSelection()
    asset_row(window, "data").setSelected(True)
    window.details.add.click()
    assert len(shown) == 1
    assert "flatpak run --command=python3 org.qgis.qgis" in shown[0]
    assert "-m ensurepip --user" in shown[0]
    assert "not installed" in shown[0]
    assert QgsProject.instance().mapLayers() == {}
    window.disconnect_canvas()


def test_download_all(iface, server, catalog, tmp_path, asked):
    window = open_window(iface, server, catalog)
    open_collection(window)
    window.catalog_tree.header.clicked.emit()
    wait_for(lambda: window.document is not None and window.document.kind == "catalog")
    window.details.bar.download.trigger()
    wait_for(
        lambda: not window.is_busy() and asked and not window.tasks.cancel.isVisible(), timeout=60
    )
    assert "could not be read" in asked[0]
    assert (tmp_path / "catalog.json").is_file()
    assert (tmp_path / "points" / "collection.json").is_file()
    assert (tmp_path / "points.pmtiles").is_file()
    assert (tmp_path / "points" / "styles" / "red.json").is_file()
    window.disconnect_canvas()


def test_cancelled_listing_asks_nothing(iface, server, catalog, tmp_path, monkeypatch):
    # The walk returns a partial plan when it is cancelled. The window must not
    # offer that partial plan for download.
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *a: str(tmp_path))
    asked = []
    monkeypatch.setattr(QMessageBox, "question", lambda *a: asked.append(a))
    window = open_window(iface, server, catalog)
    # Cancel during the first read, so the walk returns a partial plan.
    release = _start_held_listing(window, monkeypatch)
    QgsApplication.taskManager().cancelAll()
    release.set()
    wait_for(lambda: window.tasks.progress.isHidden() and not window.is_busy())
    for _ in range(20):
        QgsApplication.processEvents()
    assert asked == []
    assert not window.is_busy()
    window.disconnect_canvas()


def test_plugin_lifecycle(iface, catalog):
    settings = QgsSettings()
    settings.setValue(REGISTRY_URL_SETTING, f"{catalog['base']}/registry.json")
    # The panel reports that it shows and hides only inside a window that shows.
    iface.window.show()
    plugin = portolan_registry_qgis.classFactory(iface)
    plugin.initGui()
    assert [action.text() for action in iface.menu] == [
        "Portolan Registry",
        "Check a download for updates…",
        "Report a plugin bug",
    ]
    assert Path(portolan_registry_qgis.__file__).with_name("icon.svg").is_file()
    assert plugin.action is not None
    plugin.action.setChecked(True)
    window = plugin.window
    # The panel docks in the QGIS window.
    assert window.isVisible()
    assert window.parent() is iface.window
    assert not window.isFloating()
    wait_for(lambda: iface.window.dockWidgetArea(window) == Qt.DockWidgetArea.RightDockWidgetArea)
    wait_for(lambda: rows(window.registry_list.catalogs) == ["Test catalog"])
    # Closing the window clears the toolbar button.
    window.close()
    wait_for(lambda: not plugin.action.isChecked())
    plugin.action.setChecked(True)
    assert window.isVisible()
    iface.window.hide()
    settings.remove(REGISTRY_URL_SETTING)
    plugin.unload()
    assert iface.menu == []
    assert iface.toolbar == []
    assert plugin.window is None


def test_plugin_reconnects_saved_tiles(iface, catalog):
    plugin = portolan_registry_qgis.classFactory(iface)
    plugin.initGui()
    # A layer as a saved project restores it, with a dead port.
    stale = QgsVectorTileLayer("type=xyz&url=http://127.0.0.1:9/old/{z}/{x}/{y}.pbf", "saved")
    stale.setCustomProperty(PMTILES_PROPERTY, f"{catalog['base']}/points.pmtiles")
    stale.styleManager().addStyleFromLayer("style-red")
    QgsProject.instance().addMapLayer(stale)
    wait_for(lambda: plugin.server.serves(stale.source()))
    assert stale.isValid()
    # The catalog styles a project saved survive the reconnect.
    assert "style-red" in stale.styleManager().styles()
    plugin.unload()


def test_plugin_reconnects_saved_tiles_through_the_tile_service(iface, catalog):
    url = f"{catalog['base']}/points.pmtiles"
    remote = TileServer()
    template = remote.register(open_archive(url))
    root = write_tile_service(catalog["root"], catalog["base"], url, template)
    QgsSettings().setValue(TILE_SERVICE_SETTING, root)
    plugin = portolan_registry_qgis.classFactory(iface)
    plugin.initGui()
    try:
        stale = QgsVectorTileLayer("type=xyz&url=http://127.0.0.1:9/old/{z}/{x}/{y}.pbf", "saved")
        stale.setCustomProperty(PMTILES_PROPERTY, url)
        QgsProject.instance().addMapLayer(stale)
        wait_for(lambda: template in urllib.parse.unquote(stale.source()))
        assert stale.isValid()
        assert plugin.server.serves(stale.source())
    finally:
        plugin.unload()
        remote.stop()


@pytest.mark.parametrize("preprocessor", [True, False], ids=["preprocessor", "qgis-3.34"])
def test_plugin_restores_saved_parquet(iface, catalog, tmp_path, monkeypatch, preprocessor):
    if not preprocessor:
        # QGIS 3.34 crashes when Python registers a path preprocessor, so the
        # plugin skips it there. Restore must work without it.
        monkeypatch.setattr(plugin_module, "PATH_PREPROCESSOR_VERSION", 10**9)
    elif Qgis.versionInt() < plugin_module.PATH_PREPROCESSOR_VERSION:
        pytest.skip("This QGIS cannot register a path preprocessor")
    plugin = portolan_registry_qgis.classFactory(iface)
    plugin.initGui()
    assert (plugin.preprocessor is not None) is preprocessor
    project = QgsProject.instance()
    context = project.transformContext()
    extent = QgsRectangle(11.095, 44.0, 11.305, 45.0)
    planned = parquet_layer.plan(
        f"{catalog['base']}/points.parquet",
        context,
        parquet_layer.Limits(extent, QgsCoordinateReferenceSystem("EPSG:4326")),
    )
    prepared = parquet_layer.prepare(planned)
    layer, _ = parquet_layer.build(prepared, "points")
    project.addMapLayer(layer)
    saved = tmp_path / "saved.qgs"
    assert project.write(str(saved))
    # The copy has no edits, so the save has nothing to say.
    assert iface.bar.items() == []
    project.clear()
    # Closing the project removes the layer, and the sweep deletes its copy.
    assert not prepared.path.exists()
    assert project.read(str(saved))
    (restored,) = project.mapLayers().values()
    # With the preprocessor, the placeholder opens, so QGIS reports no
    # unavailable layer. Without it, the layer opens unavailable.
    assert restored.isValid() is preprocessor
    wait_for(lambda: restored.isValid() and restored.featureCount() == 21, timeout=60)
    assert not parquet_layer.needs_restore(restored)
    assert sorted(f["id"] for f in restored.getFeatures()) == list(range(10, 31))
    plugin.unload()


def test_lists_show_one_page_at_a_time(iface, server, catalog, monkeypatch):
    monkeypatch.setattr(widgets_module, "NODE_PAGE", 1)
    monkeypatch.setattr(registry_list_module, "CATALOG_PAGE", 2)
    window = open_window(iface, server, catalog)
    window.registry_list.catalogs.itemClicked.emit(window.registry_list.catalogs.item(0))
    wait_for(lambda: rows(window.catalog_tree.tree) == ["Test points", "Show 1 more of 1"])
    window.catalog_tree.tree.itemClicked.emit(window.catalog_tree.tree.topLevelItem(1), 0)
    assert rows(window.catalog_tree.tree) == ["Test points", "Missing"]
    # The list of publishers adds rows as the user scrolls to its end.
    window.back.click()
    float_window(window, 700, 400)
    listed = window.registry_list
    listed.entries *= 60
    assert listed.tabs.text("publishers") == "Publishers  60"
    for _ in range(20):
        QgsApplication.processEvents()
    held = listed.catalogs.count()
    # The rows fill the list, and the rest waits.
    assert listed.catalogs.verticalScrollBar().maximum() > 0
    assert 2 < held < 60
    listed.catalogs.scrollToBottom()
    wait_for(lambda: listed.catalogs.count() > held)
    window.close()
    window.disconnect_canvas()


def test_window_layout_defaults_and_header(iface, server, catalog):
    window = open_window(iface, server, catalog)
    window.setFloating(True)
    assert window.size() == window_module.DEFAULT_SIZE
    assert window.splitter.widget(0) is window.catalog_tree
    assert window.splitter.widget(1) is window.details
    # The task strip shows only while a task runs.
    assert window.tasks.isHidden()
    assert not window.logo.pixmap().isNull()
    # The browser link waits until the window can build its URL.
    assert window.open_browser.text() == "Open in Portolan browser \u2197"
    assert not window.open_browser.isVisible()
    assert window.refresh.isVisible()
    window.disconnect_canvas()


def test_window_restores_its_layout(iface, server, catalog):
    window = open_window(iface, server, catalog)
    # Qt 6 keeps a restored window inside the screen, which is 800 pixels
    # wide offscreen, so the size fits it.
    float_window(window, 720, 560)
    open_catalog(window)
    window.splitter.setSizes([260, 460])
    QgsApplication.processEvents()
    sizes = window.splitter.sizes()
    window.close()
    assert QgsSettings().value(window_module.GEOMETRY_SETTING) == QSize(720, 560)
    window.disconnect_canvas()

    again = open_window(iface, server, catalog)
    again.setFloating(True)
    again.show()
    assert again.size() == QSize(720, 560)
    open_catalog(again)
    QgsApplication.processEvents()
    assert again.splitter.sizes() == sizes
    again.close()
    again.disconnect_canvas()


def test_the_pages_of_a_dataset(iface, server, catalog):
    window = open_window(iface, server, catalog)
    open_collection(window)
    details = window.details
    assert [key for key in ("overview", "columns", "files") if details.tabs.is_shown(key)] == [
        "overview",
        "files",
    ]
    details.tabs.choose("files")
    assert details.pages.currentIndex() == 2
    # Another document starts at its overview, and a page with nothing to show goes.
    tree = window.catalog_tree.tree
    tree.setCurrentItem(tree.topLevelItem(1))
    wait_for(lambda: "Could not read" in details.description.text())
    assert details.tabs.current() == "overview"
    assert details.tabs.isHidden()
    assert details.bar.isHidden()
    window.disconnect_canvas()


def test_hero_shows_thumbnail_or_extent(iface, server, catalog):
    window = open_window(iface, server, catalog)
    open_catalog(window)
    # The catalog has no thumbnail, so the hero draws its extent.
    wait_for(lambda: window.document is not None and window.document.kind == "catalog")
    window.details.hero.grab()
    assert window.details.hero.painted_extent
    window.catalog_tree.tree.setCurrentItem(window.catalog_tree.tree.topLevelItem(0))
    wait_for(lambda: window.details.hero.has_picture)
    # With a thumbnail, the hero draws the picture alone, with no inset map.
    window.details.hero.grab()
    assert not window.details.hero.painted_extent
    window.disconnect_canvas()


def test_logomark_follows_the_theme(iface, server, catalog):
    for path in (pictures.LOGOMARK_LIGHT, pictures.LOGOMARK_DARK):
        assert path.is_file()
        assert path.parent == Path(portolan_registry_qgis.__file__).parent / "images"
    light, dark = QPalette(), QPalette()
    light.setColor(QPalette.ColorRole.Base, QColor("#fcfcfa"))
    dark.setColor(QPalette.ColorRole.Base, QColor("#16170f"))
    assert pictures.logomark(light) == pictures.LOGOMARK_LIGHT
    assert pictures.logomark(dark) == pictures.LOGOMARK_DARK

    window = open_window(iface, server, catalog)
    window.setPalette(light)
    assert window.logomark_file == pictures.LOGOMARK_LIGHT
    window.setPalette(dark)
    assert window.logomark_file == pictures.LOGOMARK_DARK
    assert not window.logo.pixmap().isNull()
    window.disconnect_canvas()


# ---------- files, browser links, and check marks ----------


def test_pmtiles_shows_once(iface, server, catalog):
    window = open_window(iface, server, catalog)
    open_collection(window)
    archive = f"{catalog['base']}/points.pmtiles"
    shown_hrefs = [
        window.details.assets.topLevelItem(i).data(0, ROLE).href
        for i in range(window.details.assets.topLevelItemCount())
    ]
    assert shown_hrefs.count(archive) == 1
    # The rows allow more than one choice, for Add to map and Download.
    assert (
        window.details.assets.selectionMode()
        == window.details.assets.SelectionMode.ExtendedSelection
    )
    window.disconnect_canvas()


def test_browser_links_of_the_open_node(iface, server, catalog, monkeypatch):
    opened = []
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda url: opened.append(url.toString()))
    window = RegistryWindow(
        iface, server, f"{catalog['base']}/registry.json", "https://mirror.test/browse"
    )
    wait_for(lambda: rows(window.registry_list.catalogs) == ["Test catalog"])
    assert not window.open_browser.isVisible()
    entry = window.registry_list.catalogs.item(0).data(ROLE)
    # The publisher row's context menu opens the catalog in the browser.
    (action,) = window.registry_list.catalog_menu(entry).actions()
    assert action.text() == "Open in Portolan browser \u2197"
    action.trigger()
    host = catalog["base"].removeprefix("http://")
    assert opened == [f"https://mirror.test/browse/#/external/http:/{host}/catalog.json"]

    open_collection(window)
    collection = f"{catalog['base']}/points/collection.json"
    link = f"https://mirror.test/browse/#/external/http:/{host}/points/collection.json"
    assert window.browser_link(collection) == link
    assert window.open_browser.isVisible()
    window.open_browser.trigger()
    assert opened[-1] == link
    # The facts do not link to the raw STAC document.
    facts = window.details.facts.text()
    assert "STAC document" not in facts
    assert "<p>" not in facts
    window.disconnect_canvas()


def test_details_are_one_list_of_facts(iface, server, catalog):
    # The Philadelphia collections repeat a license link and title every
    # license link "License". Each fact shows once, as one row.
    window = open_window(iface, server, catalog)
    open_collection(window)
    href = f"{catalog['base']}/points/collection.json"
    raw = network.fetch_json(href)
    assert isinstance(raw, dict)
    raw["license"] = "other"
    terms = "https://metadata.phila.gov/#help/help-faqs/what-are-the-terms-of-use/"
    portal = "https://opendataphilly.org/datasets/city-council-districts/"
    raw["links"] += [
        {"rel": "license", "href": portal, "title": "License"},
        {"rel": "describedby", "href": "./README.md", "title": "Human-readable documentation"},
        {"rel": "license", "href": terms, "title": "License"},
        {"rel": "license", "href": portal, "title": "License"},
        {"rel": "via", "href": "https://opendataphilly.org/datasets/land-use/"},
    ]
    window.show_document(read_document(raw, href))
    facts = window.details.facts.text()
    keys = [cell.split("</td>")[0].rsplit(">", 1)[-1] for cell in facts.split("<tr>")[1:]]
    assert keys == ["License", "Size", "Map styles", "Source", "Guide"]
    assert facts.count(">License<") == 1
    assert "Custom terms: " in facts
    assert facts.count(portal) == 1
    assert facts.count(html_escape(terms)) == 1
    assert ">opendataphilly.org<" in facts
    assert ">metadata.phila.gov<" in facts
    assert ">Human-readable documentation<" in facts
    # The publisher's original page is the Source row, named by its host.
    assert 'opendataphilly.org/datasets/land-use/">opendataphilly.org<' in facts
    window.disconnect_canvas()


def test_the_browser_url_setting(iface, catalog):
    settings = QgsSettings()
    settings.setValue(REGISTRY_URL_SETTING, f"{catalog['base']}/registry.json")
    settings.setValue(BROWSER_URL_SETTING, "https://mirror.test/")
    plugin = portolan_registry_qgis.classFactory(iface)
    plugin.initGui()
    assert plugin.action is not None
    plugin.action.setChecked(True)
    try:
        link = plugin.window.browser_link(f"{catalog['base']}/catalog.json")
        assert link.startswith("https://mirror.test/#/external/http:/")
    finally:
        settings.remove(REGISTRY_URL_SETTING)
        settings.remove(BROWSER_URL_SETTING)
        plugin.unload()


def test_check_mark_after_add(iface, server, catalog):
    window = open_window(iface, server, catalog)
    open_collection(window)
    row = asset_row(window, "geojson")
    assert not row.data(0, ON_MAP_ROLE)
    window.details.assets.clearSelection()
    row.setSelected(True)
    window.details.add.click()
    wait_for(lambda: len(QgsProject.instance().mapLayers()) == 1)
    assert row.data(0, ON_MAP_ROLE)
    assert "already reads this file" in row.toolTip(0)
    assert not asset_row(window, "relief").data(0, ON_MAP_ROLE)
    # A GeoParquet copy and the vector tiles keep their source in a property.
    window.details.bar.view.trigger()
    window.details.bar.load.trigger()
    wait_for(lambda: len(QgsProject.instance().mapLayers()) == 3, timeout=60)
    assert asset_row(window, "Point tiles").data(0, ON_MAP_ROLE)
    assert asset_row(window, "data").data(0, ON_MAP_ROLE)
    # The mark goes when the layer goes.
    (geojson,) = QgsProject.instance().mapLayersByName("geojson")
    QgsProject.instance().removeMapLayer(geojson.id())
    assert not row.data(0, ON_MAP_ROLE)
    window.disconnect_canvas()


# ---------- scope ----------

# The envelope of this L shape keeps the 21 points with ids 10 to 30. The
# shape keeps the 11 points with ids 10 to 20.
L_SHAPE = (
    "POLYGON((11.095 44.0, 11.305 44.0, 11.305 44.1025, 11.205 44.1025, "
    "11.205 45.0, 11.095 45.0, 11.095 44.0))"
)


def _polygon_layer(wkt):
    layer = QgsVectorLayer("Polygon?crs=EPSG:4326", "area", "memory")
    feature = QgsFeature()
    feature.setGeometry(QgsGeometry.fromWkt(wkt))
    layer.dataProvider().addFeatures([feature])
    QgsProject.instance().addMapLayer(layer)
    return layer


def test_scope_area_drives_a_parquet_add(iface, server, catalog):
    window = open_window(iface, server, catalog)
    open_collection(window)
    area = _polygon_layer(L_SHAPE)
    window.details.scope_picker.choose(FROM_LAYER)
    window.details.scope_picker.layer_combo.setLayer(area)
    assert window.details.bar.load.isEnabled()
    window.details.bar.load.trigger()
    wait_for(lambda: len(QgsProject.instance().mapLayers()) == 2, timeout=60)
    (layer,) = QgsProject.instance().mapLayersByName("points")
    assert sorted(f["id"] for f in layer.getFeatures()) == list(range(10, 21))
    assert layer.customProperty(parquet_layer.AREA_PROPERTY)
    window.disconnect_canvas()


def test_an_incomplete_scope_blocks_the_parquet_load(iface, server, catalog):
    window = open_window(iface, server, catalog)
    open_collection(window)
    window.details.scope_picker.choose(FROM_LAYER)
    # No polygon layer is in the project, so the scope is not complete.
    assert not window.details.bar.load.isEnabled()
    assert not window.details.bar.download.isEnabled()
    assert window.details.bar.note.text() == "Choose a polygon layer."
    assert not window.details.bar.note_row.isHidden()
    # The vector tiles do not read the scope, so View on map still works.
    assert window.details.bar.view.isEnabled()
    window.details.scope_picker.choose(EVERYTHING)
    assert window.details.bar.load.isEnabled()
    assert window.details.bar.note_row.isHidden()
    window.disconnect_canvas()


# ---------- COG mosaics ----------


def open_tiles(iface, server, catalog):
    window = RegistryWindow(iface, server, f"{catalog['base']}/tiles-registry.json")
    wait_for(lambda: rows(window.registry_list.catalogs) == ["Tiles catalog"])
    window.registry_list.catalogs.itemClicked.emit(window.registry_list.catalogs.item(0))
    wait_for(lambda: rows(window.catalog_tree.tree) == ["Test tiles"])
    collection = window.catalog_tree.tree.topLevelItem(0)
    collection.setExpanded(True)
    wait_for(lambda: collection.childCount() == 1 and collection.child(0).text(0) != "Reading…")
    return window, collection


def test_plain_parquet_is_a_table(iface, server, catalog):
    # Zoning Descriptions in the Philadelphia catalog is a lookup table. Its
    # columns name no geometry, so it is Parquet, not GeoParquet.
    window = open_window(iface, server, catalog)
    window.registry_list.catalogs.itemClicked.emit(window.registry_list.catalogs.item(0))
    href = f"{catalog['base']}/table/collection.json"
    raw = {
        "type": "Collection",
        "id": "plain",
        "title": "Plain table",
        "links": [],
        "table:columns": [
            {"name": "id", "type": "int64"},
            {"name": "name", "type": "string"},
            {"name": "score", "type": "double"},
        ],
        "assets": {
            "plain": {
                "href": "plain.parquet",
                "type": "application/vnd.apache.parquet",
                "roles": ["data"],
            }
        },
    }
    window.show_document(read_document(raw, href))
    row = asset_row(window, "plain")
    assert row.data(0, DETAIL_ROLE)[0] == "Parquet"
    assert window.details.bar.load.text() == "Load table"
    assert loadable.TABLE_TIP in window.details.bar.load.toolTip()
    assert "plain (Parquet)" in window.details.bar.load.toolTip()
    # A table has no geometry, so no area applies to it.
    assert window.details.bar.area.isHidden()
    window.details.bar.load.trigger()
    wait_for(lambda: len(QgsProject.instance().mapLayers()) == 1, timeout=60)
    (layer,) = QgsProject.instance().mapLayers().values()
    assert not layer.isSpatial()
    assert layer.featureCount() == 30
    window.disconnect_canvas()


def _census(catalog):
    """A collection like the Argentine census: a lookup table first, then the tracts.

    The collection's ``table:columns`` name a geometry column, so the catalog
    alone does not tell the table from the GeoParquet file.
    """
    raw = {
        "type": "Collection",
        "id": "2022",
        "links": [],
        "table:columns": [
            {"name": "id", "type": "int64"},
            {"name": "geometry", "type": "binary"},
        ],
        "assets": {
            "metadata": {"href": "plain.parquet", "type": "application/x-parquet"},
            "radios": {"href": "../points.parquet", "type": "application/x-parquet"},
        },
    }
    return read_document(raw, f"{catalog['base']}/table/collection.json")


def _show_census(iface, server, catalog):
    """Open a window and show the census-like collection. Return the window and the document."""
    window = open_window(iface, server, catalog)
    # The catalog document shows in the details when its read ends. Wait for
    # it, so that it does not replace the census while the test waits.
    open_catalog(window)
    wait_for(lambda: window.document is not None)
    census = _census(catalog)
    window.show_document(census)
    return window, census


def test_load_full_data_takes_the_file_with_geometry(iface, server, catalog):
    window, census = _show_census(iface, server, catalog)
    # The button waits while the window reads which file has geometry.
    assert not window.details.bar.load.isEnabled()
    assert window.details.bar.load.toolTip() == "Checking which file holds the geometry…"
    wait_for(lambda: window.details.targets.load.title == "radios")
    assert asset_row(window, "metadata").data(0, DETAIL_ROLE)[0] == "Parquet"
    assert asset_row(window, "radios").data(0, DETAIL_ROLE)[0] == "GeoParquet"
    assert "radios (GeoParquet)" in window.details.bar.load.toolTip()
    wait_for(window.details.bar.load.isEnabled)
    # The window keeps the answer, so the same document shows it at once.
    window.show_document(census)
    assert window.details.targets.load.title == "radios"
    assert window.details.bar.load.isEnabled()
    window.details.bar.load.trigger()
    wait_for(lambda: len(QgsProject.instance().mapLayers()) == 1, timeout=60)
    (layer,) = QgsProject.instance().mapLayers().values()
    assert layer.isSpatial()
    assert layer.featureCount() == 200
    window.disconnect_canvas()


def test_a_late_geometry_read_leaves_the_open_document_alone(iface, server, catalog):
    window, _census_document = _show_census(iface, server, catalog)
    other = read_document(
        {"type": "Collection", "id": "other", "title": "Other", "links": [], "assets": {}},
        f"{catalog['base']}/other/collection.json",
    )
    window.show_document(other)
    wait_for(lambda: not window.reading_kinds())
    assert window.document.href == other.href
    assert window.details.title.text() == "Other"
    window.disconnect_canvas()


def test_an_unreadable_file_does_not_start_the_read_again(iface, server, catalog, monkeypatch):
    reads = []

    def fail(con, urls, cancelled=None):
        reads.append(list(urls))
        return {}

    monkeypatch.setattr(parquet_query, "parquet_kinds", fail)
    window, _census_document = _show_census(iface, server, catalog)
    wait_for(lambda: reads and not window.reading_kinds())
    # The window marks the files once. That starts no second read.
    wait_for(window.details.bar.load.isEnabled)
    assert len(reads) == 1
    # The catalog's own columns decide, so the first file loads.
    assert window.details.targets.load.title == "metadata"
    window.disconnect_canvas()


@pytest.fixture
def held_geometry(monkeypatch):
    """Hold each kind read that covers ``plain.parquet`` until the test sets the event."""
    release = threading.Event()

    def flags(con, urls, cancelled=None):
        urls = list(urls)
        if any(url.endswith("plain.parquet") for url in urls):
            release.wait(30)
        return {url: "table" if url.endswith("plain.parquet") else "features" for url in urls}

    monkeypatch.setattr(parquet_query, "parquet_kinds", flags)
    yield release
    release.set()


def test_the_end_of_a_geometry_read_keeps_the_users_choices(iface, server, catalog, held_geometry):
    window, census = _show_census(iface, server, catalog)
    asset_row(window, "radios").setSelected(True)
    sql = window.details.sql_tab
    sql.file.setCurrentIndex(1)
    held_geometry.set()
    wait_for(lambda: window.details.targets.load.title == "radios")
    assert window.document.href == census.href
    assert asset_row(window, "radios").isSelected()
    assert asset_row(window, "radios").data(0, DETAIL_ROLE)[0] == "GeoParquet"
    assert asset_row(window, "metadata").data(0, DETAIL_ROLE)[0] == "Parquet"
    assert sql.file.currentIndex() == 1
    window.disconnect_canvas()


def test_a_read_for_another_document_ends_the_wait(iface, server, catalog, held_geometry):
    # The census read covers points.parquet. The second collection shares that
    # file, so it waits for the census read too.
    window, _census_document = _show_census(iface, server, catalog)
    raw = {
        "type": "Collection",
        "id": "shared",
        "links": [],
        "assets": {
            "points": {"href": "../points.parquet", "type": "application/x-parquet"},
            "part": {"href": "../parts/a/a.parquet", "type": "application/x-parquet"},
        },
    }
    shared = read_document(raw, f"{catalog['base']}/shared/collection.json")
    window.show_document(shared)
    # The read of a.parquet ends, but points.parquet is still unknown.
    wait_for(lambda: f"{catalog['base']}/parts/a/a.parquet" in window.known_kinds(shared))
    assert not window.details.bar.load.isEnabled()
    held_geometry.set()
    wait_for(window.details.bar.load.isEnabled)
    assert window.details.targets.load.title == "points"
    window.disconnect_canvas()


def test_a_download_saves_a_read_table_whole(iface, server, catalog, monkeypatch):
    planned = []
    monkeypatch.setattr(
        downloads_module.Downloads,
        "download_all",
        lambda _self, document, _root, wanted, _limits: planned.append((document, wanted.scope)),
    )
    window, census = _show_census(iface, server, catalog)
    wait_for(lambda: window.details.targets.load.title == "radios")
    iface.canvas.setExtent(QgsRectangle(11.0, 44.0, 13.0, 45.0))
    window.details.scope_picker.choose(MAP_VIEW)
    window.start_download()
    [(document, scope)] = planned
    # The table downloads whole. Only the GeoParquet file clips to the map view.
    clipped = [asset.href for asset in loadable.parquet_to_clip(document, scope)]
    assert clipped == [f"{catalog['base']}/points.parquet"]
    assert [asset.href for asset in loadable.parquet_to_clip(census, scope)] == [
        f"{catalog['base']}/table/plain.parquet",
        f"{catalog['base']}/points.parquet",
    ]
    window.disconnect_canvas()


def test_an_https_glob_disables_load_full_data(iface, server, catalog):
    # Partitions that only HTTPS serves cannot be listed, so the button says why.
    window = open_window(iface, server, catalog)
    window.registry_list.catalogs.itemClicked.emit(window.registry_list.catalogs.item(0))
    raw = {
        "type": "Collection",
        "id": "parted",
        "title": "Parted",
        "links": [],
        "assets": {"data": {"href": "./zone=*/*.parquet", "roles": ["data"]}},
    }
    window.show_document(read_document(raw, f"{catalog['base']}/table/collection.json"))
    assert window.details.bar.load.isVisible()
    assert not window.details.bar.load.isEnabled()
    tip = window.details.bar.load.toolTip()
    assert f"{catalog['base']}/table/zone=*/*.parquet" in tip
    assert "s3://" in tip
    window.disconnect_canvas()


def _show_glob(window, catalog):
    """Show a collection whose data asset is a glob over the GeoParquet items' files."""
    raw = {
        "type": "Collection",
        "id": "globbed",
        "title": "Globbed",
        "links": [],
        "assets": {"data": {"href": "./*/*.parquet", "roles": ["data"]}},
    }
    window.show_document(read_document(raw, f"{catalog['base']}/parts/collection.json"))


@pytest.fixture
def listed_glob(catalog, monkeypatch):
    """Name a bucket for the loopback glob, and list its two files. Return the catalog."""
    base = catalog["base"]
    monkeypatch.setattr(stac_module, "bucket_url", lambda href: "s3://test/parts/*/*.parquet")
    files = [f"{base}/parts/a/a.parquet", f"{base}/parts/b/b.parquet"]
    monkeypatch.setattr(parquet_query, "list_files", lambda con, url: files)
    return catalog


def test_a_listed_glob_downloads_each_partition(iface, server, listed_glob, asked, tmp_path):
    window = open_window(iface, server, listed_glob)
    open_catalog(window)
    _show_glob(window, listed_glob)
    assert window.details.bar.load.isEnabled()
    asset_row(window, "data").setSelected(True)
    window.details.download_files.click()
    wait_for((tmp_path / "parts" / "b" / "b.parquet").is_file, timeout=60)
    assert (tmp_path / "parts" / "a" / "a.parquet").is_file()
    window.disconnect_canvas()


def test_an_unlisted_glob_says_why_it_neither_adds_nor_downloads(iface, server, catalog, asked):
    window = open_window(iface, server, catalog)
    open_catalog(window)
    _show_glob(window, catalog)
    asset_row(window, "data").setSelected(True)
    window.details.add.click()
    window.details.download_files.click()
    wait_for(lambda: sum("cannot list" in item.text() for item in iface.bar.items()) == 2)
    assert QgsProject.instance().mapLayers() == {}
    window.disconnect_canvas()


def test_an_https_glob_with_items_loads_the_items(iface, server, catalog):
    # HTTPS cannot list the glob, so Load full data reads the GeoParquet file of each item.
    window = open_window(iface, server, catalog)
    open_catalog(window)
    href = f"{catalog['base']}/parts/collection.json"
    raw = network.fetch_json(href)
    assert isinstance(raw, dict)
    raw["assets"] = {"data": {"href": "./*/*.parquet", "roles": ["data"]}}
    window.show_document(read_document(raw, href))
    wait_for(window.details.bar.load.isEnabled)
    assert "each item" in window.details.bar.load.toolTip()
    window.details.bar.load.trigger()
    wait_for(lambda: len(QgsProject.instance().mapLayers()) == 1, timeout=60)
    (layer,) = QgsProject.instance().mapLayers().values()
    assert layer.name() == "parts"
    assert layer.featureCount() == 400
    window.disconnect_canvas()


def test_geoparquet_items_add_as_one_layer(iface, server, catalog):
    window = open_window(iface, server, catalog)
    open_catalog(window)
    href = f"{catalog['base']}/parts/collection.json"
    window.show_document(read_document(network.fetch_json(href), href))
    wait_for(lambda: rows(window.details.assets) == ["a", "b"])
    # Each item row shows its GeoParquet file once the item is read.
    wait_for(lambda: hasattr(asset_row(window, "b").data(0, ROLE), "asset"))
    assert asset_row(window, "b").data(0, DETAIL_ROLE)[0] == "2026-01-01"
    wait_for(window.details.bar.mosaic.isEnabled)
    window.details.bar.mosaic.trigger()
    wait_for(lambda: len(QgsProject.instance().mapLayers()) == 1, timeout=60)
    (layer,) = QgsProject.instance().mapLayers().values()
    assert layer.name() == "Test parts"
    assert layer.featureCount() == 400
    window.disconnect_canvas()


def test_item_collection_adds_one_mosaic(iface, server, catalog):
    window, collection = open_tiles(iface, server, catalog)
    # The two items show as one row.
    assert collection.child(0).text(0) == "2 files"
    window.catalog_tree.tree.setCurrentItem(collection.child(0))
    wait_for(lambda: window.document is not None)
    assert window.document.title == "Test tiles"
    assert window.details.bar.mosaic.isVisible()
    assert not window.details.bar.view.isVisible()
    assert not window.details.bar.load.isVisible()
    assert window.details.bar.split.main.text() == "Add as one layer"
    # The map view covers item a only.
    iface.canvas.setExtent(QgsRectangle(10.9, 43.9, 11.5, 44.7))
    window.details.scope_picker.choose(MAP_VIEW)
    window.details.bar.mosaic.trigger()
    wait_for(lambda: len(QgsProject.instance().mapLayers()) == 1, timeout=60)
    (layer,) = QgsProject.instance().mapLayers().values()
    assert layer.name() == "Test tiles"
    assert mosaic.sources(layer) == [f"{catalog['base']}/tiles/a/a.tif"]
    assert layer.isValid()
    window.disconnect_canvas()


def show_yearly(iface, server, catalog):
    """Show the collection whose items sit in year catalogs, and wait for its mosaic button."""
    window = open_window(iface, server, catalog)
    open_catalog(window)
    href = f"{catalog['base']}/yearly/collection.json"
    window.show_document(read_document(network.fetch_json(href), href))
    wait_for(window.details.bar.mosaic.isEnabled)
    return window


def add_whole_mosaic(details):
    """Add every item of the open collection as one layer, and return the layer."""
    details.scope_picker.choose(EVERYTHING)
    details.bar.mosaic.trigger()
    wait_for(lambda: len(QgsProject.instance().mapLayers()) == 1, timeout=60)
    (layer,) = QgsProject.instance().mapLayers().values()
    return layer


def _yearly_sources(catalog, year):
    return [f"{catalog['base']}/yearly/{year}/{key}/{key}.tif" for key in ("a", "b")]


def test_year_catalogs_add_the_latest_year_as_one_layer(iface, server, catalog):
    window = show_yearly(iface, server, catalog)
    details = window.details
    # The mirror lists the items below the year catalogs.
    assert details.bar.mosaic.isVisible()
    assert details.bar.copy_mosaic_gdal.isVisible()
    assert not details.item_dates.isHidden()
    layer = add_whole_mosaic(details)
    assert sorted(mosaic.sources(layer)) == _yearly_sources(catalog, 2022)
    notice = "the area has 2 dates of the same tiles. The layer shows the latest, 2022."
    assert any(notice in item.text() for item in iface.bar.items())
    window.disconnect_canvas()


def test_item_dates_choose_another_year_of_the_stack(iface, server, catalog):
    window = show_yearly(iface, server, catalog)
    details = window.details
    details.item_dates.start.setValue(2020)
    details.item_dates.end.setValue(2020)
    details.scope_picker.choose(EVERYTHING)
    wait_for(details.bar.mosaic.isEnabled)
    iface.bar.clearWidgets()
    details.bar.mosaic.trigger()
    wait_for(lambda: len(QgsProject.instance().mapLayers()) == 1, timeout=60)
    (layer,) = QgsProject.instance().mapLayers().values()
    assert sorted(mosaic.sources(layer)) == _yearly_sources(catalog, 2020)
    # One year in the range is no stack, so no notice shows.
    assert not any("dates of the same tiles" in item.text() for item in iface.bar.items())
    details.item_dates.clear.click()
    window.disconnect_canvas()


def open_item_files(iface, server, catalog):
    """Open the "2 files" row of the tiles catalog, and wait until a mosaic can start."""
    window, collection = open_tiles(iface, server, catalog)
    window.catalog_tree.tree.setCurrentItem(collection.child(0))
    wait_for(lambda: window.document is not None and window.details.bar.mosaic.isEnabled())
    # The item list searches the mirror only while the files show.
    window.details.tabs.choose("files")
    return window


def _check_waits(window, iface, reason):
    """Check that the long actions wait while a task runs, and say ``reason``."""
    assert window.is_busy()
    assert not window.details.bar.mosaic.isEnabled()
    assert not window.details.bar.download.isEnabled()
    assert not window.details.download_files.isEnabled()
    # A direct call does nothing either.
    before = window.tasks.progress.format()
    window.add_mosaic()
    window.start_download()
    assert window.tasks.progress.format() == before
    assert any(reason in item.text() for item in iface.bar.items())


def test_the_bar_shows_a_task_share_and_the_time_left(iface, server, catalog, monkeypatch):
    window = open_window(iface, server, catalog)
    tasks = window.tasks
    started = threading.Event()
    release = threading.Event()

    step = threading.Event()

    def work(task):
        task.setProgress(10.0)
        started.set()
        step.wait(10)
        task.setProgress(55.0)
        release.wait(10)
        return True

    task = network.run_task("progress", work, lambda *_args: None)
    # The time left counts from the first report, which comes at 1000 s.
    monkeypatch.setattr(time, "monotonic", lambda: 1000.0)
    # The task reports 10% before the bar follows it.
    assert started.wait(10)
    tasks.follow(task, "Copying")
    wait_for(lambda: tasks.progress.format() == "Copying 10%")
    monkeypatch.setattr(time, "monotonic", lambda: 1010.0)
    step.set()
    wait_for(lambda: "55%" in tasks.progress.format())
    assert tasks.progress.format() == "Copying 55%, about 10 s left"
    # A second task does not take the bar.
    other = network.run_task("other", lambda _task: True, lambda *_args: None)
    tasks.follow(other, "Other")
    tasks.release(other)
    assert not tasks.progress.isHidden()
    tasks.release(task)
    assert tasks.progress.isHidden()
    release.set()
    window.disconnect_canvas()


def test_one_task_uses_the_progress_bar_at_a_time(iface, server, catalog, asked, monkeypatch):
    # A mosaic search during a download keeps the download's Cancel button.
    window = open_item_files(iface, server, catalog)
    searching = _held_search(monkeypatch)
    window.add_mosaic()
    wait_for(searching.is_set)
    _check_waits(window, iface, "Wait for the mosaic to finish")
    window.tasks.cancel.click()
    wait_for(lambda: not window.is_busy(), timeout=60)

    reading, release = _held_fetch(monkeypatch)
    window.start_download()
    wait_for(reading.is_set)
    _check_waits(window, iface, "Wait for the list of files to download to finish")
    window.tasks.cancel.click()
    release.set()
    wait_for(lambda: not window.is_busy(), timeout=60)
    assert asked == []

    # The job waits until Cancel stops it.
    monkeypatch.setattr(DownloadJob, "start", lambda _job: None)
    wait_for(lambda: hasattr(asset_row(window, "a").data(0, ROLE), "asset"))
    asset_row(window, "a").setSelected(True)
    window.details.download_files.click()
    _check_waits(window, iface, "Wait for the download to finish")
    window.tasks.cancel.click()
    wait_for(lambda: not window.is_busy())
    assert window.details.bar.mosaic.isEnabled()
    window.disconnect_canvas()


def _held_search(monkeypatch):
    """Hold the mosaic search until Cancel stops it. The event tells that it started."""
    searching = threading.Event()

    def held(document, scope, fetch_document, executor=None, cancelled=None):
        searching.set()
        deadline = time.monotonic() + 10
        while not cancelled() and time.monotonic() < deadline:
            time.sleep(0.01)
        return []

    monkeypatch.setattr(mosaic, "item_files_in", held)
    return searching


def test_a_busy_window_says_why_a_click_waits(iface, server, catalog, monkeypatch):
    window = open_item_files(iface, server, catalog)
    searching = _held_search(monkeypatch)
    window.add_mosaic()
    wait_for(searching.is_set)
    window.add_mosaic()
    assert any("Wait for the mosaic to finish" in item.text() for item in iface.bar.items())
    window.tasks.cancel.click()
    wait_for(lambda: not window.is_busy(), timeout=60)
    window.disconnect_canvas()


def test_a_failed_mosaic_search_does_not_leave_the_window_busy(iface, server, catalog, monkeypatch):
    # An error in the callback left the busy flag set, so every later
    # "Add as one layer" did nothing.
    window = open_item_files(iface, server, catalog)

    def broken(*_args):
        msg = "broken on purpose"
        raise RuntimeError(msg)

    # The search ends, and its callback fails before the build starts.
    monkeypatch.setattr(loading_module, "clip_wkt", broken)
    window.details.bar.mosaic.trigger()
    wait_for(lambda: not window.is_busy(), timeout=60)
    monkeypatch.undo()
    window.details.bar.mosaic.trigger()
    wait_for(lambda: len(QgsProject.instance().mapLayers()) == 1, timeout=60)
    window.disconnect_canvas()


def _held_fetch(monkeypatch):
    """Hold each ``fetch_document`` of the window until the test releases it."""
    real = network.fetch_document
    reading, release = threading.Event(), threading.Event()

    def held(url):
        reading.set()
        release.wait(10)
        return real(url)

    monkeypatch.setattr(downloads_module, "fetch_document", held)
    return reading, release


def _start_held_listing(window, monkeypatch):
    """Start the listing of the whole catalog, and hold its reads.

    The function returns once the first read waits. The reads go on when
    the test sets the returned event.
    """
    open_collection(window)
    window.catalog_tree.header.clicked.emit()
    wait_for(lambda: window.document is not None and window.document.kind == "catalog")
    reading, release = _held_fetch(monkeypatch)
    window.details.bar.download.trigger()
    wait_for(reading.is_set)
    return release


def test_cancel_stops_a_mosaic_search(iface, server, catalog, monkeypatch):
    window = open_item_files(iface, server, catalog)
    searching = _held_search(monkeypatch)
    window.details.bar.mosaic.trigger()
    wait_for(searching.is_set)
    assert not window.tasks.cancel.isHidden()
    window.tasks.cancel.click()
    wait_for(lambda: not window.is_busy(), timeout=60)
    assert window.tasks.cancel.isHidden()
    assert any("Stopped the search" in item.text() for item in iface.bar.items())
    assert QgsProject.instance().mapLayers() == {}
    window.disconnect_canvas()


def test_cancel_stops_a_mosaic_build(iface, server, catalog, monkeypatch):
    window = open_item_files(iface, server, catalog)
    building = threading.Event()

    def held(hrefs, cancelled, clip=None, progress=None):
        building.set()
        deadline = time.monotonic() + 10
        while not cancelled() and time.monotonic() < deadline:
            time.sleep(0.01)
        msg = "cancelled"
        raise mosaic.MosaicCancelledError(msg)

    monkeypatch.setattr(mosaic, "write_vrt", held)
    window.details.bar.mosaic.trigger()
    wait_for(building.is_set, timeout=60)
    wait_for(lambda: not window.tasks.cancel.isHidden())
    window.tasks.cancel.click()
    wait_for(lambda: not window.is_busy(), timeout=60)
    assert window.tasks.cancel.isHidden()
    assert any("Stopped the mosaic" in item.text() for item in iface.bar.items())
    window.disconnect_canvas()


def test_cancel_stops_a_download_listing(iface, server, catalog, asked, monkeypatch):
    window = open_window(iface, server, catalog)
    release = _start_held_listing(window, monkeypatch)
    assert not window.tasks.cancel.isHidden()
    window.tasks.cancel.click()
    release.set()
    wait_for(lambda: not window.is_busy(), timeout=60)
    assert window.tasks.cancel.isHidden()
    assert asked == []
    assert any("Listing of" in item.text() for item in iface.bar.items())
    window.disconnect_canvas()


def test_a_failed_listing_does_not_leave_the_window_busy(
    iface, server, catalog, asked, monkeypatch
):
    # An error in the callback must not leave the listing flag set, or every
    # later download does nothing.
    window = open_window(iface, server, catalog)
    open_collection(window)
    window.catalog_tree.header.clicked.emit()
    wait_for(lambda: window.document is not None and window.document.kind == "catalog")

    def broken(*_args):
        msg = "broken on purpose"
        raise RuntimeError(msg)

    # The question that confirms the download fails.
    monkeypatch.setattr(QMessageBox, "question", broken)
    logged: list[str] = []
    monkeypatch.setattr(network, "report_failure", logged.append)
    window.details.bar.download.trigger()
    wait_for(lambda: logged, timeout=60)
    assert "broken on purpose" in logged[0]
    assert not window.is_busy()
    assert window.details.bar.download.isEnabled()
    window.disconnect_canvas()


def test_no_button_is_the_default(iface, server, catalog):
    # In a dialog, an Enter in the tree would click a default button.
    window = open_window(iface, server, catalog)
    buttons = window.findChildren(QPushButton)
    assert buttons
    assert not any(button.autoDefault() or button.isDefault() for button in buttons)
    window.disconnect_canvas()


def test_large_mosaic_asks_first(iface, server, catalog, monkeypatch):
    asked = []

    def question(_parent, _title, text):
        asked.append(text)
        return QMessageBox.StandardButton.No

    monkeypatch.setattr(loading_module, "CONFIRM_FILES", 1)
    monkeypatch.setattr(QMessageBox, "question", question)
    window, collection = open_tiles(iface, server, catalog)
    window.catalog_tree.tree.setCurrentItem(collection)
    wait_for(lambda: window.document is not None)
    window.details.bar.mosaic.trigger()
    wait_for(lambda: asked and window.details.bar.mosaic.isEnabled(), timeout=60)
    assert asked[0].startswith("2 files of Test tiles")
    assert QgsProject.instance().mapLayers() == {}
    window.disconnect_canvas()


@pytest.mark.parametrize("preprocessor", [True, False], ids=["preprocessor", "qgis-3.34"])
def test_saved_project_rebuilds_the_mosaic(iface, catalog, tmp_path, monkeypatch, preprocessor):
    if not preprocessor:
        monkeypatch.setattr(plugin_module, "PATH_PREPROCESSOR_VERSION", 10**9)
    elif Qgis.versionInt() < plugin_module.PATH_PREPROCESSOR_VERSION:
        pytest.skip("This QGIS cannot register a path preprocessor")
    plugin = portolan_registry_qgis.classFactory(iface)
    plugin.initGui()
    hrefs = [f"{catalog['base']}/tiles/{key}/{key}.tif" for key in ("a", "b")]
    layer = mosaic.build_mosaic(hrefs, "tiles")
    metadata = layer.metadata()
    metadata.setRights(["Tile Survey"])
    layer.setMetadata(metadata)
    project = QgsProject.instance()
    project.addMapLayer(layer)
    first = Path(layer.source())
    saved = tmp_path / "saved.qgs"
    assert project.write(str(saved))
    project.clear()
    # The sweep deletes the VRT with its last layer.
    assert not first.exists()
    assert project.read(str(saved))
    (restored,) = project.mapLayers().values()
    wait_for(lambda: not mosaic.needs_rebuild(restored) and restored.isValid(), timeout=60)
    assert mosaic.sources(restored) == hrefs
    assert restored.metadata().rights() == ["Tile Survey"]
    assert Path(restored.source()).is_file()
    assert restored.width() == 164
    plugin.unload()


# ---------- scoped downloads ----------


def test_download_keeps_the_items_in_the_scope(iface, server, catalog, tmp_path, asked):
    window, collection = open_tiles(iface, server, catalog)
    window.catalog_tree.tree.setCurrentItem(collection)
    wait_for(lambda: window.document is not None)
    iface.canvas.setExtent(QgsRectangle(10.9, 43.9, 11.5, 44.7))
    window.details.scope_picker.choose(MAP_VIEW)
    window.details.bar.download.trigger()
    wait_for(
        lambda: asked and not window.is_busy() and not window.tasks.cancel.isVisible(), timeout=60
    )
    assert "1 item outside the chosen area" in asked[0]
    assert (tmp_path / "tiles" / "collection.json").is_file()
    assert (tmp_path / "tiles" / "a" / "a.tif").is_file()
    assert not (tmp_path / "tiles" / "b").exists()
    window.disconnect_canvas()


def test_download_clips_the_parquet_to_the_scope(iface, server, catalog, tmp_path, asked):
    window = open_window(iface, server, catalog)
    open_collection(window)
    area = _polygon_layer(L_SHAPE)
    window.details.scope_picker.choose(FROM_LAYER)
    window.details.scope_picker.layer_combo.setLayer(area)
    # Download… downloads everything in the area.
    window.details.bar.download.trigger()
    clipped = tmp_path / "points.gpkg"
    wait_for(lambda: clipped.is_file() and not window.is_busy(), timeout=60)
    wait_for(lambda: any("Wrote 11 features" in item.text() for item in iface.bar.items()))
    assert "1 GeoParquet file downloads as GeoPackage" in asked[0]
    # The GeoJSON downloads whole. The GeoParquet does not download at all.
    assert (tmp_path / "points" / "points.geojson").is_file()
    assert not (tmp_path / "points" / "points.parquet").exists()
    copy = QgsVectorLayer(f"{clipped}|layername=features", "copy", "ogr")
    assert sorted(f["id"] for f in copy.getFeatures()) == list(range(10, 21))
    window.disconnect_canvas()


def test_quarter_rows_add_the_browse_mosaic_not_the_index(iface, server, catalog):
    # Each quarter item holds an index of tiles and a browse COG. The
    # collection's columns mark the index, so each row adds the browse COG.
    window = open_window(iface, server, catalog)
    open_catalog(window)
    href = f"{catalog['base']}/quarters/collection.json"
    window.show_document(read_document(network.fetch_json(href), href))
    assets = window.details.assets

    def read_rows():
        found = [assets.topLevelItem(i) for i in range(assets.topLevelItemCount())]
        return [row for row in found if hasattr(row.data(0, ROLE), "asset")]

    wait_for(lambda: len(read_rows()) == 2)
    assert sorted(row.data(0, ROLE).href for row in read_rows()) == [
        f"{catalog['base']}/quarters/quarter={quarter}/overview.tif"
        for quarter in ("2025.Q3", "2025.Q4")
    ]
    assert all(row.data(0, DETAIL_ROLE)[0] for row in read_rows())
    assert window.details.bar.mosaic.isVisible()
    window.disconnect_canvas()


ROW_A = "a"
ROW_B = "b"


def test_item_collection_lists_its_files(iface, server, catalog, monkeypatch):
    monkeypatch.setattr(widgets_module, "NODE_PAGE", 1)
    window = open_item_files(iface, server, catalog)
    details = window.details
    # The mirror lists the items newest first. One page shows, then a row
    # that lists the rest. Add as one layer covers every file, so no row
    # stands for all of them.
    wait_for(lambda: rows(details.assets) == [ROW_A, "Show 1 more of 1 item"])
    assert details.items_line.text() == "Newest first"
    assert details.tabs.text("files") == "Files  2"
    a = asset_row(window, "a")
    assert a.data(0, DETAIL_ROLE)[0].startswith("2026-01-01")
    assert a.data(0, ROLE).href == f"{catalog['base']}/tiles/a/a.tif"
    details.assets.itemClicked.emit(details.assets.topLevelItem(1), 0)
    wait_for(lambda: rows(details.assets) == [ROW_A, ROW_B])
    assert details.assets.selectedItems() == []
    assert not details.add.isEnabled()
    # A single item file adds as its own layer, and its row shows the mark.
    asset_row(window, "b").setSelected(True)
    assert details.add.isEnabled()
    assert details.download_files.isEnabled()
    details.add.click()
    wait_for(lambda: len(QgsProject.instance().mapLayers()) == 1, timeout=60)
    assert asset_row(window, "b").data(0, ON_MAP_ROLE)
    window.disconnect_canvas()


def test_the_thumbnail_shows_when_the_kinds_change(iface, server, catalog, monkeypatch):
    window = open_window(iface, server, catalog)
    open_catalog(window)
    window.catalog_tree.tree.setCurrentItem(window.catalog_tree.tree.topLevelItem(0))
    wait_for(lambda: window.details.hero.has_picture)
    document = window.document
    thumb = document.thumbnail.href
    picture = window.images.get(thumb)
    pending = []
    monkeypatch.setattr(window.images, "request", lambda url, show: pending.append((url, show)))
    window.details.show_document(document, None)
    assert not window.details.hero.has_picture
    # The window marks the GeoParquet kinds in a copy while the thumbnail loads.
    monkeypatch.setattr(window, "_document", dataclasses.replace(document))
    for url, show in pending:
        if url == thumb:
            show(picture)
    assert window.details.hero.has_picture
    window.disconnect_canvas()


def test_a_search_for_tables_says_when_the_items_hold_cogs_only(iface, server, catalog):
    window = open_item_files(iface, server, catalog)
    loader = loading_module.Loader(window, iface, server, window.messages, window.tasks)
    dataset = window.dataset(window.document)
    listed: list[list[str] | None] = []
    loader.list_item_files(window.document, Everything(), listed.append, tables=True)
    wait_for(lambda: listed)
    assert listed == [[]]
    assert "has a GeoParquet file" in iface.bar.currentItem().text()
    loader.list_item_files(window.document, Everything(), listed.append, tables=True)
    window.tasks.stop()
    wait_for(lambda: len(listed) == 2)
    assert listed[1] is None
    iface.bar.clearWidgets()
    media = "application/vnd.apache.parquet"
    glob = {"href": "./*/part.parquet", "type": media, "roles": ["data"]}
    raw = network.fetch_json(window.document.href)
    assert isinstance(raw, dict)
    raw["assets"] = {"glob": glob}
    document = read_document(raw, window.document.href)
    (asset,) = document.assets
    dataset = dataclasses.replace(dataset, document=document)
    loader.add_parquet(dataset, asset, Everything(), parquet_layer.Limits())
    wait_for(lambda: iface.bar.currentItem() and not window.tasks.is_busy())
    assert "has a GeoParquet file" in iface.bar.currentItem().text()
    window.disconnect_canvas()


def test_the_sql_files_arrive_when_the_kinds_change(iface, server, catalog, monkeypatch):
    window = open_item_files(iface, server, catalog)
    pending = []
    monkeypatch.setattr(
        loading_module.Loader,
        "list_item_files",
        lambda _self, _document, _scope, on_files, *, tables: pending.append((on_files, tables)),
    )
    given = []
    monkeypatch.setattr(
        window.details.sql_tab, "set_item_files", lambda asset, hrefs: given.append(hrefs)
    )
    asset = next(asset for asset in window.document.assets if asset.format == "parquet")
    window.details.sql_tab.files_needed.emit(asset)
    assert len(pending) == 1
    # The window marks the GeoParquet kinds in a copy while the walk runs.
    monkeypatch.setattr(window, "_document", dataclasses.replace(window.document))
    on_files, tables = pending[0]
    # An item with a COG gives its GeoParquet file too.
    assert tables
    on_files(["https://example.com/a.parquet"])
    assert given == [["https://example.com/a.parquet"]]
    window.disconnect_canvas()


def test_a_search_for_files_that_ends_after_the_area_changed_runs_again(
    iface, server, catalog, monkeypatch
):
    window = open_item_files(iface, server, catalog)
    tab = window.details.sql_tab
    window.details.scope_picker.choose(EVERYTHING)
    pending, given, asked = [], [], []
    monkeypatch.setattr(
        loading_module.Loader,
        "list_item_files",
        lambda _self, _document, _scope, on_files, *, tables: pending.append(on_files),
    )
    monkeypatch.setattr(tab, "set_item_files", lambda asset, hrefs: given.append(hrefs))
    asset = next(asset for asset in window.document.assets if asset.format == "parquet")
    tab.files_needed.emit(asset)
    window.details.scope_picker.choose(MAP_VIEW)
    monkeypatch.setattr(tab, "scope_changed", lambda: asked.append(True))
    pending[0](["https://example.com/a.parquet"])
    assert given == []
    assert asked == [True]
    # Cancel gives no list. The search then stays stopped.
    pending[0](None)
    assert given == [None]
    assert asked == [True]
    window.disconnect_canvas()


def test_the_item_rows_fill_when_the_kinds_change(iface, server, catalog, monkeypatch):
    # The stored collection has no mirror, so each row reads its item document.
    window = open_window(iface, server, catalog)
    details = window.details
    href = f"{catalog['base']}/stored/collection.json"
    window.catalog_tree.node_chosen.emit(href, "Stored tiles", None)
    wait_for(lambda: window.document is not None and window.document.id == "stored")
    wait_for(lambda: hasattr(asset_row(window, "a").data(0, ROLE), "asset"))
    pending = []
    read = DocumentCache.open

    def deferred(cache, href, then, *, quiet=False):
        if quiet:
            pending.append((cache, href, then))
        else:
            read(cache, href, then, quiet=quiet)

    monkeypatch.setattr(DocumentCache, "open", deferred)
    document = window.document
    details.show_document(document, None)
    assert not hasattr(asset_row(window, "a").data(0, ROLE), "asset")
    # The window marks the GeoParquet kinds in a copy while the items load.
    monkeypatch.setattr(window, "_document", dataclasses.replace(document))
    for cache, href, then in pending:
        read(cache, href, then, quiet=True)
    wait_for(lambda: hasattr(asset_row(window, "a").data(0, ROLE), "asset"))
    wait_for(lambda: hasattr(asset_row(window, "b").data(0, ROLE), "asset"))
    window.disconnect_canvas()


def test_an_item_takes_the_storage_schemes_of_its_collection(iface, server, catalog):
    window = open_window(iface, server, catalog)
    base = catalog["base"]
    # The tree has no current row, so the window shows the chosen document.
    window.catalog_tree.node_chosen.emit(f"{base}/stored/a/a.json", "a", None)
    wait_for(lambda: window.document is not None and window.document.id == "a")
    (image,) = window.document.assets
    assert image.href == f"{base}/tiles/a/a.tif"
    window.catalog_tree.node_chosen.emit(f"{base}/stored/collection.json", "Stored tiles", None)
    wait_for(lambda: window.document is not None and window.document.id == "stored")
    wait_for(lambda: hasattr(asset_row(window, "b").data(0, ROLE), "asset"))
    assert asset_row(window, "b").data(0, ROLE).href == f"{base}/tiles/b/b.tif"
    window.disconnect_canvas()


def test_the_item_filter_keeps_the_items_in_the_area(iface, server, catalog):
    window = open_item_files(iface, server, catalog)
    details = window.details
    wait_for(lambda: rows(details.assets) == [ROW_A, ROW_B])
    # With "Everything", the filter is off and offers the map view.
    assert not details.items_filter.isChecked()
    assert details.items_filter.text() == "Only files in the map view"
    # An area without a layer cannot filter the files.
    details.scope_picker.choose(FROM_LAYER)
    assert not details.items_filter.isEnabled()
    assert not details.items_filter.isChecked()
    assert details.items_filter.toolTip() == details.scope_picker.problem()
    details.scope_picker.choose(MAP_VIEW)
    assert details.items_filter.isEnabled()
    assert details.items_filter.isChecked()
    # A chosen area turns the filter on. The line names the area and the total.
    iface.canvas.setExtent(QgsRectangle(10.9, 43.9, 11.5, 44.7))
    details.scope_picker.choose(MAP_VIEW)
    assert details.items_filter.isChecked()
    wait_for(lambda: rows(details.assets) == [ROW_A])
    assert details.items_line.text() == "1 of 2"
    # A move of the map lists the items again.
    iface.canvas.setExtent(QgsRectangle(11.9, 43.9, 12.5, 44.7))
    wait_for(lambda: rows(details.assets) == [ROW_B])
    # A drawing that stops brings the filter back, also when the map moved.
    details.scope_picker.choose(DRAW)
    assert not details.items_filter.isEnabled()
    iface.canvas.setExtent(QgsRectangle(10.9, 43.9, 11.5, 44.7))
    details.scope_picker.choose(MAP_VIEW)
    assert details.items_filter.isEnabled()
    assert details.items_filter.isChecked()
    wait_for(lambda: rows(details.assets) == [ROW_A])
    iface.canvas.setExtent(QgsRectangle(11.9, 43.9, 12.5, 44.7))
    wait_for(lambda: rows(details.assets) == [ROW_B])
    # The user can turn the filter off, and the area stays.
    details.items_filter.setChecked(False)
    wait_for(lambda: rows(details.assets) == [ROW_A, ROW_B])
    assert details.items_line.text() == "Newest first"
    assert details.scope_picker.choice() == MAP_VIEW
    # The user can turn it on again. "Everything" turns it off.
    details.items_filter.setChecked(True)
    wait_for(lambda: rows(details.assets) == [ROW_B])
    details.scope_picker.choose(EVERYTHING)
    assert not details.items_filter.isChecked()
    wait_for(lambda: rows(details.assets) == [ROW_A, ROW_B])
    # Without a chosen area, the filter chooses the map view.
    details.items_filter.setChecked(True)
    assert details.scope_picker.choice() == MAP_VIEW
    wait_for(lambda: rows(details.assets) == [ROW_B])
    window.disconnect_canvas()


def test_the_item_list_waits_for_the_files_to_show(iface, server, catalog):
    window = open_item_files(iface, server, catalog)
    details = window.details
    wait_for(lambda: rows(details.assets) == [ROW_A, ROW_B])
    details.tabs.choose("overview")
    iface.canvas.setExtent(QgsRectangle(10.9, 43.9, 11.5, 44.7))
    details.scope_picker.choose(MAP_VIEW)
    wait_for(lambda: rows(details.assets) == [])
    details.tabs.choose("files")
    wait_for(lambda: rows(details.assets) == [ROW_A])
    window.disconnect_canvas()


def test_the_item_filter_reads_the_items_without_duckdb(iface, server, catalog, monkeypatch):
    monkeypatch.setattr(parquet_query, "duckdb_status", lambda: (False, None))
    window = open_item_files(iface, server, catalog)
    details = window.details
    # Without DuckDB, the plugin reads each item document.
    # Without DuckDB and with no filter, the rows page the item documents of the collection.
    wait_for(lambda: all(hasattr(asset_row(window, k).data(0, ROLE), "asset") for k in "ab"))
    assert rows(details.assets) == ["a", "b"]
    assert details.tabs.text("files") == "Files  2"
    iface.canvas.setExtent(QgsRectangle(11.9, 43.9, 12.5, 44.7))
    details.scope_picker.choose(MAP_VIEW)
    wait_for(lambda: rows(details.assets) == [ROW_B])
    assert details.items_line.text() == "1 of 2"
    window.disconnect_canvas()


def test_the_item_list_keeps_its_answer_when_the_kinds_change(iface, server, catalog, monkeypatch):
    # The window marks the GeoParquet kinds in a new copy of the document.
    release = threading.Event()

    def slow(*args, **kwargs):
        release.wait(timeout=30)
        return find_items(*args, **kwargs)

    monkeypatch.setattr(details_module, "find_items", slow)
    window, collection = open_tiles(iface, server, catalog)
    details = window.details
    try:
        window.catalog_tree.tree.setCurrentItem(collection.child(0))
        wait_for(lambda: window.document is not None)
        details.tabs.choose("files")
        wait_for(
            lambda: (
                window.document is not None and details.items_line.text() == "Finding the files…"
            )
        )
        copy = dataclasses.replace(window.document)
        monkeypatch.setattr(window, "_document", copy)
        details.apply_kinds(copy, probing=False)
    finally:
        release.set()
    wait_for(lambda: rows(details.assets) == [ROW_A, ROW_B])
    assert details.items_line.text() == "Newest first"
    window.disconnect_canvas()


@pytest.mark.parametrize("linked", [True, False], ids=["item-links", "no-item-links"])
def test_an_index_that_the_kinds_reveal_lists_the_items(
    iface, server, catalog, monkeypatch, linked
):
    window = open_item_files(iface, server, catalog)
    details = window.details
    wait_for(lambda: rows(details.assets) == [ROW_A, ROW_B])
    full = window.document
    if not linked:
        # Without item links, only the index can show that the document holds items.
        full = dataclasses.replace(
            full, children=(), links=tuple(link for link in full.links if link.rel != "items")
        )
    mirror = next(asset.href for asset in full.assets if "collection-mirror" in asset.roles)
    # Before the read of its kind, the mirror is a plain GeoParquet file.
    plain = dataclasses.replace(
        full,
        assets=tuple(
            dataclasses.replace(asset, roles=("data",), index=False)
            if asset.href == mirror
            else asset
            for asset in full.assets
        ),
    )
    monkeypatch.setattr(window, "_document", plain)
    details.show_document(plain, None)
    if linked:
        # Each row reads its item document.
        wait_for(lambda: rows(details.assets)[-2:] == ["a", "b"])
    assert details.item_dates.isHidden() is not linked
    marked = dataclasses.replace(
        plain,
        assets=tuple(
            dataclasses.replace(asset, index=True) if asset.href == mirror else asset
            for asset in plain.assets
        ),
    )
    monkeypatch.setattr(window, "_document", marked)
    details.apply_kinds(marked, probing=False)
    assert not details.item_dates.isHidden()
    wait_for(lambda: rows(details.assets)[-2:] == [ROW_A, ROW_B])
    window.disconnect_canvas()


def test_the_window_says_when_the_map_does_not_fit_the_file(
    iface, server, catalog, monkeypatch, asked
):
    monkeypatch.setattr(parquet_layer, "file_bbox", lambda *_args: None)
    window = open_window(iface, server, catalog)
    open_collection(window)
    iface.canvas.setExtent(QgsRectangle(11, 44, 12, 45))
    window.details.scope_picker.choose(MAP_VIEW)

    def notices():
        texts = [item.text() for item in iface.bar.items()]
        return len([text for text in texts if "does not fit the CRS" in text])

    window.details.bar.load.trigger()
    wait_for(lambda: QgsProject.instance().mapLayers(), timeout=60)
    assert notices() == 1
    iface.bar.clearWidgets()
    window.details.bar.download.trigger()
    wait_for(lambda: any("Wrote 200" in item.text() for item in iface.bar.items()), timeout=60)
    assert notices() == 1
    assert asked
    window.disconnect_canvas()
