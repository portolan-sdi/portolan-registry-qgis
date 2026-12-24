"""Collection search, favorites, recent collections, columns, and item dates in the window."""

from __future__ import annotations

import pytest
from qgis.core import QgsApplication, QgsProject
from qgis.PyQt.QtCore import QSignalBlocker
from qgis.PyQt.QtWidgets import QTreeWidgetItem

from portolan_registry_qgis.core import parquet_query
from portolan_registry_qgis.core.dates import DASH
from portolan_registry_qgis.gui.scope import EVERYTHING
from portolan_registry_qgis.gui.widgets import ROLE, More
from portolan_registry_qgis.gui.window import RegistryWindow
from portolan_registry_qgis.qgis_io import mosaic
from portolan_registry_qgis.qgis_io.documents import DocumentCache

from .conftest import wait_for
from .test_gui import add_whole_mosaic, float_window, open_item_files, rows


def open_search(iface, server, catalog, name="search-registry.json"):
    window = RegistryWindow(iface, server, f"{catalog['base']}/{name}")
    wait_for(lambda: "Search catalog" in rows(window.registry_list.catalogs))
    return window


def search(window, text):
    listed = window.registry_list
    listed.search.setText(text)
    # The list waits for the typing to stop. The test does not wait.
    listed.show_catalogs()
    return rows(listed.catalogs)


def click(view, title):
    for index in range(view.count()):
        if view.item(index).text() == title:
            view.itemClicked.emit(view.item(index))
            return
    msg = f"No row {title!r} in {rows(view)}"
    raise AssertionError(msg)


def open_buildings(iface, server, catalog):
    window = open_search(iface, server, catalog)
    wait_for(lambda: window.registry_list.index is not None)
    search(window, "edifici")
    click(window.registry_list.catalogs, "Edifici particellari")
    wait_for(lambda: window.document is not None and window.document.id == "buildings")
    return window


def test_typed_text_lists_collections_and_opens_one_in_its_tree(iface, server, catalog):
    window = open_search(iface, server, catalog)
    listed = window.registry_list
    wait_for(lambda: listed.index is not None)
    assert listed.search.placeholderText() == "Search collections and publishers"
    assert not listed.dates_button.isHidden()
    assert listed.note.isHidden()
    # An empty box lists the publishers.
    assert rows(listed.catalogs) == ["Search catalog"]
    assert search(window, "edifici") == ["Edifici particellari", "Edifici scomparsi"]
    assert listed.shown.text() == "2 collections in 1 publisher"
    # The title of the catalog matches too.
    assert search(window, "search catalog") == ["Edifici particellari", "Edifici scomparsi"]
    assert search(window, "nothing like this") == []
    assert listed.message.text.text() == "No collection matches these filters."
    search(window, "edifici")
    click(listed.catalogs, "Edifici particellari")
    wait_for(lambda: window.details.title.text() == "Edifici particellari")
    assert window.pages.currentIndex() == 1
    current = window.catalog_tree.tree.currentItem()
    assert current.text(0) == "Edifici"
    assert current.parent().text(0) == "Themes"
    window.disconnect_canvas()


def test_a_newer_reveal_wins(iface, server, catalog, monkeypatch):
    window = open_buildings(iface, server, catalog)
    tree = window.catalog_tree
    base = f"{catalog['base']}/search"
    themes = f"{base}/themes/catalog.json"
    buildings = f"{base}/themes/buildings/collection.json"
    real_open = DocumentCache.open
    waiting = []
    monkeypatch.setattr(DocumentCache, "open", lambda *args: waiting.append(args))
    older: list[bool] = []
    newer: list[bool] = []
    tree.reveal(f"{base}/catalog.json", (themes, buildings), older.append)
    tree.reveal(f"{base}/catalog.json", (themes,), newer.append)
    # The reads end in the reverse order, so the older reveal ends last.
    while waiting:
        batch, waiting[:] = list(reversed(waiting)), []
        for args in batch:
            real_open(*args)
        wait_for(lambda: True)
        QgsApplication.processEvents()
    assert newer == [True]
    assert older == []
    assert tree.tree.currentItem().text(0) == "Themes"
    window.disconnect_canvas()


def test_a_result_without_a_tree_row_opens_on_its_own(iface, server, catalog):
    window = open_search(iface, server, catalog)
    wait_for(lambda: window.registry_list.index is not None)
    search(window, "scomparsi")
    click(window.registry_list.catalogs, "Edifici scomparsi")
    wait_for(lambda: "Could not read" in window.details.description.text())
    assert window.details.title.text() == "Edifici scomparsi"
    assert window.catalog_tree.tree.currentItem() is None
    # The tree opens down to the deepest row it found.
    assert window.catalog_tree.tree.topLevelItem(0).isExpanded()
    window.disconnect_canvas()


def test_dates_filter_the_collections(iface, server, catalog):
    window = open_search(iface, server, catalog)
    listed = window.registry_list
    wait_for(lambda: listed.index is not None)
    search(window, "edifici")
    listed.dates_button.start.setValue(2025)
    assert listed.dates_button.text().startswith(f"Dates: 2025{DASH}")
    # The collection with no dates stays.
    assert rows(listed.catalogs) == ["Edifici scomparsi"]
    listed.dates_button.keep_undated.setChecked(False)
    assert rows(listed.catalogs) == []
    assert listed.message.title.text() == "No matches"
    # A range alone lists collections, with no text.
    listed.dates_button.start.setValue(2020)
    assert search(window, "") == ["Edifici particellari"]
    listed.dates_button.clear.click()
    assert listed.dates_button.text().startswith("Dates  ")
    assert rows(listed.catalogs) == ["Search catalog"]
    window.disconnect_canvas()


def test_columns_show_before_a_load(iface, server, catalog):
    window = open_buildings(iface, server, catalog)
    assert window.details.tabs.is_shown("columns")
    text = window.details.columns.text()
    assert "year_built" in text
    assert "The year of construction" in text
    assert "int32" in text
    window.disconnect_canvas()


def test_favorites_and_recent_survive_a_new_window(iface, server, catalog):
    window = open_buildings(iface, server, catalog)
    details = window.details
    assert not details.favorite.isHidden()
    assert details.favorite.text() == "☆"
    assert [b.title for b in window.registry_list.recent] == ["Edifici particellari"]
    details.favorite.click()
    assert details.favorite.text() == "★"
    window.disconnect_canvas()

    again = open_search(iface, server, catalog)
    listed = again.registry_list
    assert rows(listed.catalogs) == ["Search catalog"]
    for key in ("favorites", "recent"):
        listed.tabs.choose(key)
        assert rows(listed.catalogs) == ["Edifici particellari"]
    # The map view filters the publishers, not what the user saved.
    assert listed.in_extent.isHidden()
    click(listed.catalogs, "Edifici particellari")
    wait_for(lambda: again.document is not None and again.document.id == "buildings")
    assert again.catalog_tree.tree.currentItem().text(0) == "Edifici"
    assert again.details.favorite.text() == "★"
    again.details.favorite.click()
    assert listed.favorites == []
    listed.tabs.choose("favorites")
    assert listed.message.title.text() == "No favorites yet"
    again.disconnect_canvas()


def hold_themes(window, monkeypatch):
    """Hold the reads of the themes catalog, and return a function that ends them."""
    held = []
    documents = window._documents  # noqa: SLF001 - the test ends the reads itself
    read = documents.open

    def hold(href, then, *, quiet=False):
        if href.endswith("/themes/catalog.json"):
            held.append((href, then, quiet))
        else:
            read(href, then, quiet=quiet)

    def release():
        monkeypatch.setattr(documents, "open", read)
        for href, then, quiet in held:
            read(href, then, quiet=quiet)

    monkeypatch.setattr(documents, "open", hold)
    return release


def start_reveal(iface, server, catalog, monkeypatch):
    """Choose a nested search result, and return its window and a function that ends the reads."""
    window = open_search(iface, server, catalog)
    wait_for(lambda: window.registry_list.index is not None)
    search(window, "edifici")
    release = hold_themes(window, monkeypatch)
    click(window.registry_list.catalogs, "Edifici particellari")
    wait_for(lambda: window.catalog_tree.tree.topLevelItemCount() > 0)
    wait_for(lambda: window.document is not None)
    return window, release


@pytest.mark.parametrize("opened", ["themes", "search"])
def test_a_page_chosen_during_a_reveal_stays(iface, server, catalog, monkeypatch, opened):
    window, release = start_reveal(iface, server, catalog, monkeypatch)
    tree = window.catalog_tree.tree
    row = tree.topLevelItem(0) if opened == "themes" else None
    if row is None:
        window.catalog_tree.header.clicked.emit()
    else:
        tree.setCurrentItem(row)
    release()
    wait_for(lambda: tree.topLevelItem(0).child(0).text(0) == "Edifici")
    wait_for(lambda: window.document is not None)
    assert tree.currentItem() is row
    assert window.document.id == opened
    window.disconnect_canvas()


def test_a_click_on_the_open_row_stops_a_reveal(iface, server, catalog, monkeypatch):
    window, release = start_reveal(iface, server, catalog, monkeypatch)
    tree = window.catalog_tree.tree
    row = tree.topLevelItem(0)
    with QSignalBlocker(tree):
        # The row was current before the user chose the search result.
        tree.setCurrentItem(row)
    tree.itemClicked.emit(row, 0)
    release()
    wait_for(lambda: row.child(0).text(0) == "Edifici")
    wait_for(lambda: window.document is not None)
    assert tree.currentItem() is row
    window.disconnect_canvas()


def click_more(tree):
    """Click a row that lists no further rows, and that is current."""
    more = QTreeWidgetItem(["Show 1 more"])
    more.setData(0, ROLE, More(()))
    tree.addTopLevelItem(more)
    tree.setCurrentItem(more)
    tree.itemClicked.emit(more, 0)


def test_a_favorite_keeps_its_place_after_more_rows(iface, server, catalog):
    window = open_buildings(iface, server, catalog)
    tree = window.catalog_tree.tree
    row = tree.currentItem()
    window._target = None  # noqa: SLF001 - as after a click on the row
    click_more(tree)
    assert tree.currentItem() is row
    window.details.favorite.click()
    (favorite,) = window.registry_list.favorites
    assert [href.rsplit("/", 2)[1] for href in favorite.path] == ["themes", "buildings"]
    window.disconnect_canvas()


def test_more_rows_keep_the_scroll_position(iface, server, catalog):
    window = open_buildings(iface, server, catalog)
    float_window(window)
    tree = window.catalog_tree.tree
    for number in range(80):
        tree.addTopLevelItem(QTreeWidgetItem([f"Row {number}"]))
    QgsApplication.processEvents()
    tree.scrollToBottom()
    assert tree.verticalScrollBar().value() > 0
    click_more(tree)
    QgsApplication.processEvents()
    assert tree.currentItem() is window.catalog_tree.open_row
    bar = tree.verticalScrollBar()
    assert bar.value() > bar.maximum() / 2
    window.disconnect_canvas()


def test_more_rows_do_not_stop_a_reveal(iface, server, catalog, monkeypatch):
    window, release = start_reveal(iface, server, catalog, monkeypatch)
    tree = window.catalog_tree.tree
    click_more(tree)
    assert tree.currentItem() is None
    release()
    wait_for(lambda: window.document is not None and window.document.id == "buildings")
    window.disconnect_canvas()


def test_no_index_link_keeps_the_publisher_filter(iface, server, catalog):
    window = RegistryWindow(iface, server, f"{catalog['base']}/registry.json")
    listed = window.registry_list
    wait_for(lambda: rows(listed.catalogs) == ["Test catalog"])
    assert listed.index is None
    assert listed.note.isHidden()
    assert listed.dates_button.isHidden()
    assert listed.search.placeholderText() == "Search publishers"
    assert search(window, "test") == ["Test catalog"]
    window.disconnect_canvas()


@pytest.mark.parametrize(
    ("name", "reason"),
    [
        pytest.param("broken-index-registry.json", "", id="missing-file"),
        pytest.param("old-index-registry.json", "unknown layout", id="old-layout"),
    ],
)
def test_a_broken_index_keeps_the_publisher_filter(iface, server, catalog, name, reason):
    window = open_search(iface, server, catalog, name)
    listed = window.registry_list
    wait_for(lambda: "not available" in listed.note.text())
    assert reason in listed.note.text()
    assert "Retry" in listed.note.text()
    assert listed.index is None
    assert listed.dates_button.isHidden()
    assert search(window, "search") == ["Search catalog"]
    assert search(window, "edifici") == []
    assert listed.message.text.text() == "No publisher matches these filters."
    # Retry reads the file again, and says so while it reads.
    listed.note.linkActivated.emit("retry")
    wait_for(lambda: "not available" in listed.note.text())
    window.disconnect_canvas()


def test_no_duckdb_says_how_to_install_it(iface, server, catalog, monkeypatch):
    monkeypatch.setattr(parquet_query, "duckdb_status", lambda: (False, None))
    window = open_search(iface, server, catalog)
    listed = window.registry_list
    assert "Collection search needs DuckDB." in listed.note.text()
    assert not listed.note.isHidden()
    assert listed.index is None
    assert search(window, "search") == ["Search catalog"]
    window.disconnect_canvas()


def open_tile_items(iface, server, catalog):
    window = open_item_files(iface, server, catalog)
    wait_for(lambda: window.details.assets.topLevelItemCount() == 2)
    return window


def test_item_dates_filter_the_item_rows_and_the_mosaic(iface, server, catalog):
    window = open_tile_items(iface, server, catalog)
    details = window.details
    assert not details.item_dates.isHidden()
    # Item b is from 2020 and item a from 2026.
    details.item_dates.start.setValue(2025)
    wait_for(lambda: details.assets.topLevelItemCount() == 1)
    assert window.registry_list.dates_button.text().startswith(f"Dates: 2025{DASH}")
    layer = add_whole_mosaic(details)
    assert mosaic.sources(layer) == [f"{catalog['base']}/tiles/a/a.tif"]
    QgsProject.instance().removeAllMapLayers()
    details.item_dates.clear.click()
    wait_for(lambda: details.assets.topLevelItemCount() == 2)
    window.disconnect_canvas()


def test_the_walk_keeps_the_items_in_the_dates(iface, server, catalog, monkeypatch):
    # Without DuckDB, the mosaic reads each item, and the dates still apply.
    window = open_tile_items(iface, server, catalog)
    monkeypatch.setattr(parquet_query, "duckdb_status", lambda: (False, None))
    window.details.item_dates.end.setValue(2021)
    window.details.scope_picker.choose(EVERYTHING)
    window.details.bar.mosaic.trigger()
    wait_for(lambda: len(QgsProject.instance().mapLayers()) == 1, timeout=60)
    (layer,) = QgsProject.instance().mapLayers().values()
    assert mosaic.sources(layer) == [f"{catalog['base']}/tiles/b/b.tif"]
    QgsProject.instance().removeAllMapLayers()
    window.disconnect_canvas()
