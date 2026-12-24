"""The Portolan Registry panel: the publishers, the tree of one publisher, and one dataset.

A wide panel shows the tree and the dataset side by side. A narrow one shows one of them at a time.

Background results compare the open document by identity before they show.
"""

from __future__ import annotations

import contextlib
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from qgis.core import QgsSettings
from qgis.PyQt.QtCore import QByteArray, QEvent, QSize, Qt, QTimer, pyqtSignal
from qgis.PyQt.QtGui import QPalette
from qgis.PyQt.QtWidgets import (
    QAction,
    QApplication,
    QDockWidget,
    QLabel,
    QSplitter,
    QStackedWidget,
    QVBoxLayout,
)

from portolan_registry_qgis.core import parquet_query, registry
from portolan_registry_qgis.core.bookmarks import Bookmark
from portolan_registry_qgis.core.commands import mosaic_commands, ogr2ogr_command, translate_command
from portolan_registry_qgis.core.credits import Dataset, credit_of
from portolan_registry_qgis.core.facts import document_extent
from portolan_registry_qgis.core.hrefs import BROWSER_URL, browser_url, same_href
from portolan_registry_qgis.core.i18n import _, count
from portolan_registry_qgis.core.loadable import (
    has_item_files,
    needs_probe,
    uses_preview,
    with_kinds,
)
from portolan_registry_qgis.core.parts import MAX_PARENTS
from portolan_registry_qgis.core.scope import (
    Everything,
    MapView,
    Scope,
    Wanted,
    clip_wkt,
)
from portolan_registry_qgis.core.stac import (
    Asset,
    Document,
    as_part,
    collection_href,
    parent_href,
    root_href,
    with_schemes,
)
from portolan_registry_qgis.gui import style
from portolan_registry_qgis.gui.catalog_tree import CatalogTree
from portolan_registry_qgis.gui.controls import ActionMenu, Pane, Rule, hbox, scaled, tool
from portolan_registry_qgis.gui.details import DetailsPanel
from portolan_registry_qgis.gui.downloads import Downloads
from portolan_registry_qgis.gui.loading import STACK_COMMANDS, Loader, duckdb_ready
from portolan_registry_qgis.gui.offers import DetailOffer
from portolan_registry_qgis.gui.pictures import (
    ImageCache,
    WorldMap,
    decode,
    logomark,
    pixmap,
)
from portolan_registry_qgis.gui.registry_list import RegistryList
from portolan_registry_qgis.gui.report import bug_label, open_bug_report, open_problem_report
from portolan_registry_qgis.gui.scope import ScopeError
from portolan_registry_qgis.gui.tasks import TaskController
from portolan_registry_qgis.gui.title_drag import TitleDrag
from portolan_registry_qgis.gui.viewer import Viewer
from portolan_registry_qgis.gui.widgets import EXTERNAL, open_label, open_url
from portolan_registry_qgis.qgis_io import parquet_layer
from portolan_registry_qgis.qgis_io.canvas import (
    CanvasError,
    zoom_to,
)
from portolan_registry_qgis.qgis_io.documents import DocumentCache
from portolan_registry_qgis.qgis_io.log import Messages, log
from portolan_registry_qgis.qgis_io.mosaic import clip_geojson
from portolan_registry_qgis.qgis_io.network import run_task

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from qgis.PyQt.QtWidgets import QTreeWidgetItem

    from portolan_registry_qgis.core.catalog_index import IndexRow
    from portolan_registry_qgis.core.dates import DateRange
    from portolan_registry_qgis.core.registry import CatalogEntry
    from portolan_registry_qgis.core.stac import Bbox, ParquetKind
    from portolan_registry_qgis.gui.pictures import Picture
    from portolan_registry_qgis.qgis_io.tileserver import TileServer

_LOGOMARK_SIZE = QSize(20, 20)
_REGISTRY_PAGE, _CATALOG_PAGE = 0, 1
# The screens of a narrow panel. A wide one shows the last two together.
HOME, PUBLISHER, DATASET = "home", "publisher", "dataset"
# A panel at least this wide shows the tree beside the dataset.
WIDE = 640
SIDEBAR = 300
SEARCH_WIDTH = 280
DOCK_WIDTH = 360
SETTINGS_GROUP = "PortolanRegistry"
# QGIS keeps the place of the panel. These settings keep the size of the
# floating panel and the width of its sidebar.
GEOMETRY_SETTING = f"{SETTINGS_GROUP}/geometry"
SPLITTER_SETTING = f"{SETTINGS_GROUP}/splitter"
DEFAULT_SIZE = QSize(1000, 700)


class RegistryWindow(QDockWidget):
    """Browse the Portolan registry, add its data to the map, and download it.

    The panel docks beside the map or floats over it.
    """

    # Emits True when the window shows and False when it hides.
    visibility_changed = pyqtSignal(bool)

    def __init__(
        self,
        iface: Any,
        server: TileServer,
        registry_url: str = registry.REGISTRY_URL,
        browser_base: str = BROWSER_URL,
    ) -> None:
        super().__init__(iface.mainWindow())
        self.setWindowTitle("Portolan Registry")
        self.setObjectName("PortolanRegistryWindow")
        self._iface = iface
        self._registry_url = registry_url
        self._browser_base = browser_base
        self._catalog: CatalogEntry | None = None
        # Counts the catalogs opened. A read that ends late belongs to an earlier one.
        self._opening = 0
        # Counts the documents chosen, for the same reason.
        self._choice = 0
        self._logo_url: str | None = None
        self._document: Document | None = None
        # The collection of the open item, which gives its credit.
        self._collection: Document | None = None
        # The years that the collection search and the item lists keep.
        self._dates: DateRange | None = None
        # The kind of each GeoParquet URL that the window read: features, a
        # table, or an index of items. None marks a file that could not be read.
        self._kinds: dict[str, ParquetKind | None] = {}
        # The GeoParquet URLs that a background read checks now.
        self._kind_reads: set[str] = set()
        # The search result or bookmark that the window opens, until its document shows.
        self._target: IndexRow | Bookmark | None = None
        self.images = ImageCache(self)
        self.world = WorldMap(self)
        self.logomark_file: Path | None = None
        self.messages = Messages(iface)
        self._documents = DocumentCache()
        self.tasks = TaskController(self.messages, self)
        self.registry_list = RegistryList(iface, self.world, self.messages, self.browser_link)
        self.catalog_tree = CatalogTree(self.world, self._documents)
        self.details = DetailsPanel(
            iface, self.images, self.world, self._documents, lambda: self._document
        )
        self._loader = Loader(self, iface, server, self.messages, self.tasks)
        self._viewer = Viewer(iface, self._loader, self.messages, self.tasks)
        self.offer = DetailOffer(iface, self.messages, self._show_detail_here)
        self._downloads = Downloads(self, self.messages, self.tasks)
        self.details.sql_tab.set_limits(self._quiet_limits)
        self._build()
        self._restore_layout()
        self.reload()

    @property
    def document(self) -> Document | None:
        """Return the document that the details panel shows, or None."""
        return self._document

    def is_busy(self) -> bool:
        """Return whether a mosaic search, a download listing, or a download runs."""
        return self.tasks.is_busy()

    def reading_kinds(self) -> bool:
        """Return whether a background read checks the kind of GeoParquet files."""
        return bool(self._kind_reads)

    # ---------- layout ----------

    def _build(self) -> None:
        self._screen = HOME
        self._narrow: bool | None = None
        # Whether the last announcement said that the panel shows.
        self._announced = False
        self.body = Pane()
        self.body.setMinimumWidth(300)
        self.pages = QStackedWidget()
        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.splitter.setChildrenCollapsible(False)
        self.splitter.setHandleWidth(1)
        self.splitter.addWidget(self.catalog_tree)
        self.splitter.addWidget(self.details)
        self.splitter.setStretchFactor(0, 0)
        self.splitter.setStretchFactor(1, 1)
        self.splitter.setSizes([SIDEBAR, DEFAULT_SIZE.width() - SIDEBAR])
        self.pages.addWidget(self.registry_list)
        self.pages.addWidget(self.splitter)
        self._column = QVBoxLayout(self.body)
        self._column.setContentsMargins(0, 0, 0, 0)
        self._column.setSpacing(0)
        self._column.addWidget(self._top_bar())
        self._column.addWidget(Rule())
        self._column.addWidget(self.pages, 1)
        self._column.addWidget(self.tasks)
        self.setWidget(self.body)
        self._show_theme()
        self._connect()
        self._lay_out()
        self._sync_buttons()

    def _top_bar(self) -> Pane:
        bar = Pane()
        self.logo = QLabel()
        self.logo.setFixedSize(_LOGOMARK_SIZE)
        self.back = tool("")
        self.more = tool("\u22ef", tip=_("More"))
        self.more.setAccessibleName(_("More"))
        self.more.setFont(scaled(self.font(), 1.25))
        self.search = self.registry_list.search
        self._top = hbox(self.logo, self.back, None, self.search, self.more)
        self._top.setContentsMargins(12, 9, 10, 9)
        bar.setLayout(self._top)
        self._more_actions()
        return bar

    def _more_actions(self) -> None:
        """Build the menu of the actions on the open dataset and on the panel."""

        def action(text: str, tip: str) -> QAction:
            made = QAction(text, self)
            made.setToolTip(tip)
            return made

        self.zoom = action(
            _("Zoom to this dataset"), _("Zoom the map to the extent of this dataset")
        )
        self.open_browser = action(
            open_label(), _("See every file and all metadata of this dataset")
        )
        self.cite = action(
            _("Copy citation"),
            _("Copy the publisher, year, title, and link of this dataset as text, to cite it"),
        )
        self.report = action(
            # Translators: {arrow} is an arrow that marks a link that leaves QGIS.
            _("Report a problem with this data {arrow}").format(arrow=EXTERNAL),
            _("Tell the publisher about wrong or broken data in this dataset, on GitHub"),
        )
        self.refresh = action(_("Refresh the registry"), _("Read the registry again"))
        self.report_bug = action(
            f"{bug_label()} {EXTERNAL}",
            _("Tell the plugin maintainers about a fault, on GitHub"),
        )
        self.menu = ActionMenu(self.body, 290)
        self.menu.add_group(self.zoom, self.open_browser, self.cite, self.report)
        self.menu.add_group(self.refresh, self.report_bug)

    def _show_theme(self) -> None:
        """Give the panel the style sheet and the logomark that suit the theme."""
        palette = self.palette()
        sheet = style.sheet(palette)
        if sheet != self.body.styleSheet():
            self.body.setStyleSheet(sheet)
        path = logomark(palette)
        self.logomark_file = path
        picture = decode(path.read_bytes())
        if picture is not None:
            text = palette.color(QPalette.ColorRole.Text)
            self.logo.setPixmap(pixmap(picture, _LOGOMARK_SIZE, text, self.devicePixelRatioF()))

    def changeEvent(self, event: Any) -> None:
        """Follow the theme when it changes."""
        super().changeEvent(event)
        if event.type() == QEvent.Type.PaletteChange and hasattr(self, "logo"):
            self._show_theme()

    def eventFilter(self, watched: Any, event: Any) -> bool:
        """Lay the panel out again when its width changes."""
        # Python can clear a closed panel before Qt sends its last events.
        body = getattr(self, "body", None)
        if body is not None and watched is body and event.type() == QEvent.Type.Resize:
            self._lay_out()
        return bool(super().eventFilter(watched, event))

    def _lay_out(self) -> None:
        """Show one screen or two, for the width of the panel."""
        narrow = self.body.width() < WIDE
        if narrow == self._narrow:
            return
        self._narrow = narrow
        for part in (self.registry_list, self.catalog_tree, self.details):
            part.set_narrow(narrow=narrow)
        self._show_screen(self._screen)

    @property
    def screen_name(self) -> str:
        """Return the screen that shows: ``HOME``, ``PUBLISHER``, or ``DATASET``."""
        return self._screen

    def _show_screen(self, screen: str) -> None:
        """Show ``screen``. A wide panel shows the publisher and the dataset together."""
        moved, self._screen = screen != self._screen, screen
        focused = QApplication.focusWidget()
        ours = focused is not None and self.body.isAncestorOf(focused)
        home, narrow = screen == HOME, bool(self._narrow)
        self.pages.setCurrentIndex(_REGISTRY_PAGE if home else _CATALOG_PAGE)
        self.catalog_tree.setVisible(not narrow or screen == PUBLISHER)
        self.details.setVisible(not narrow or screen == DATASET)
        self.logo.setVisible(home)
        self.back.setVisible(not home)
        self.search.setVisible(home or not narrow)
        self.search.setMinimumWidth(0 if home else SEARCH_WIDTH)
        self.search.setMaximumWidth(16777215 if home else SEARCH_WIDTH)
        # The space between the back button and the search box closes on the home screen.
        self._top.setStretch(2, 0 if home else 1)
        self._top.setStretch(3, 1 if home else 0)
        self._name_back()
        if not home and (moved or (ours and not focused.isVisible())):
            # Else the focus goes to the next button, which draws a ring.
            shown = self.details if narrow and screen == DATASET else self.catalog_tree.tree
            shown.setFocus()
        self._place_tasks()
        self._sync_menu()

    def _place_tasks(self) -> None:
        """Put the progress of a task in the bar of the open dataset, else below the pages."""
        shows = self._screen != HOME and (not self._narrow or self._screen == DATASET)
        below = shows and self._document is not None
        (self.details.bar.slot if below else self._column).addWidget(self.tasks)

    def _name_back(self) -> None:
        entry = self._catalog
        if self._narrow and self._screen == DATASET and entry is not None:
            name, tip = entry.title, _("Back to the datasets of this publisher")
        elif self.registry_list.searching:
            name, tip = _("Search results"), _("Back to the search results")
        else:
            name, tip = _("Publishers"), _("Back to the publishers")
        room = 24 if self._narrow else 40
        width = room * self.fontMetrics().averageCharWidth()
        name = self.fontMetrics().elidedText(name, style.ELIDE, width)
        self.back.setText(f"\u2039  {name}")
        self.back.setToolTip(tip)

    def _go_back(self) -> None:
        self._show_screen(PUBLISHER if self._narrow and self._screen == DATASET else HOME)

    def _sync_menu(self) -> None:
        """Show the menu entries that act on what the panel shows."""
        document, entry = self._document, self._catalog
        inside = self._screen != HOME
        link = self.browser_link(self._browser_target()) if inside else None
        self.zoom.setVisible(inside and document is not None)
        self.zoom.setEnabled(self._extent() is not None)
        self.open_browser.setVisible(link is not None)
        self.cite.setVisible(inside and document is not None and document.kind != "catalog")
        # The form needs the registry ID of the publisher.
        self.report.setVisible(
            inside and document is not None and entry is not None and entry.registered
        )

    def _restore_layout(self) -> None:
        """Restore the width that the sidebar had when the panel last hid."""
        splitter = QgsSettings().value(SPLITTER_SETTING)
        if isinstance(splitter, QByteArray) and not splitter.isEmpty():
            self.splitter.restoreState(splitter)
            self.splitter.setHandleWidth(1)

    def _save_layout(self) -> None:
        settings = QgsSettings()
        if self.isFloating():
            settings.setValue(GEOMETRY_SETTING, self.size())
        if not self._narrow and self._screen != HOME:
            settings.setValue(SPLITTER_SETTING, self.splitter.saveState())

    def _floated(self, floating: bool) -> None:  # noqa: FBT001 - the topLevelChanged(bool) signal gives the value by position
        """Give the floating panel its last size, unless the user drags it now."""
        if not floating or QApplication.mouseButtons() != Qt.MouseButton.NoButton:
            return
        size = QgsSettings().value(GEOMETRY_SETTING)
        self.resize(size if isinstance(size, QSize) and not size.isEmpty() else DEFAULT_SIZE)

    def _connect(self) -> None:
        self.body.installEventFilter(self)
        self.title_drag = TitleDrag(self)
        self.topLevelChanged.connect(self._floated)
        self.refresh.triggered.connect(self._refresh)
        self.report_bug.triggered.connect(open_bug_report)
        self.more.clicked.connect(lambda: self.menu.open_at(self.more))
        self.back.clicked.connect(self._go_back)
        self.search.textEdited.connect(self._searched)
        self.search.returnPressed.connect(self._searched)
        self.registry_list.catalog_chosen.connect(self._publisher_chosen)
        self.registry_list.collection_chosen.connect(self._collection_chosen)
        self.registry_list.dates_changed.connect(self._dates_changed)
        self.registry_list.registry_read.connect(self._registry_read)
        self.catalog_tree.header.clicked.connect(self._open_catalog_details)
        self.catalog_tree.node_chosen.connect(self._choose)
        self.catalog_tree.node_opened.connect(lambda: self._show_screen(DATASET))
        self.tasks.busy_changed.connect(self._sync_buttons)
        details = self.details
        details.state_changed.connect(self._sync_buttons)
        details.assets.itemDoubleClicked.connect(lambda *_args: self._add_selected())
        details.add.clicked.connect(self._add_selected)
        self.zoom.triggered.connect(self._zoom)
        details.download_files.clicked.connect(self._download_selected)
        details.bar.download.triggered.connect(self.start_download)
        details.bar.view.triggered.connect(self._view_on_map)
        details.bar.load.triggered.connect(self._load_full_data)
        details.bar.mosaic.triggered.connect(self.add_mosaic)
        self.open_browser.triggered.connect(self._open_in_browser)
        self.report.triggered.connect(self._report_problem)
        self.cite.triggered.connect(self._copy_citation)
        details.favorite_clicked.connect(self._toggle_favorite)
        details.dates_changed.connect(self._dates_changed)
        details.sql_tab.files_needed.connect(self._list_sql_files)
        self._iface.mapCanvas().extentsChanged.connect(self._map_moved)
        details.bar.copy_view_gdal.triggered.connect(self._copy_view_command)
        details.bar.copy_load_gdal.triggered.connect(self._copy_load_command)
        details.bar.copy_mosaic_gdal.triggered.connect(self._copy_mosaic_commands)

    def showEvent(self, event: Any) -> None:
        """Report that the panel shows."""
        super().showEvent(event)
        self._announce()

    def hideEvent(self, event: Any) -> None:
        """Save the layout, and report that the panel hides, unless it only changes its place.

        A dock hides and shows again while it moves between the edge and the float.
        """
        self._save_layout()
        super().hideEvent(event)
        QTimer.singleShot(0, self._announce)

    def _announce(self) -> None:
        """Emit ``visibility_changed`` after a change.

        On a close, the drawn area leaves the canvas, and the map tool that
        was active before the drawing comes back.
        """
        shows = not self.isHidden()
        if shows == self._announced:
            return
        self._announced = shows
        if not shows:
            self.details.scope_picker.clear()
            self.details.query_window.hide()
        self.visibility_changed.emit(shows)

    def share_offer(self, offer: DetailOffer) -> None:
        """Continue ``offer``, which the Browser panel made, and answer it here from now on."""
        offer.show_detail = self._show_detail_here
        self.offer = offer

    def disconnect_canvas(self) -> None:
        """Stop the work of the window and its look at the map. Call before the window is deleted."""
        self.offer.close()
        self._loader.release()
        self.tasks.retire()
        self.registry_list.release()
        self.details.release()
        with contextlib.suppress(TypeError):
            self._iface.mapCanvas().extentsChanged.disconnect(self._map_moved)

    def reload(self) -> None:
        """Read the registry and list its catalogs."""
        self.registry_list.reload(self._registry_url)

    def _refresh(self) -> None:
        self._show_screen(HOME)
        self.reload()

    def _searched(self) -> None:
        """Show the results of a search that starts beside a dataset."""
        if self._screen != HOME:
            self._show_screen(HOME)
            self.search.setFocus()

    # ---------- the open publisher and document ----------

    def _publisher_chosen(self, entry: CatalogEntry) -> None:
        self._catalog_chosen(entry)
        self._show_screen(PUBLISHER)

    def _open_catalog_details(self) -> None:
        self.catalog_tree.stop_reveal()
        self._show_catalog_details()
        self._show_screen(DATASET)

    def _catalog_chosen(self, entry: CatalogEntry) -> None:
        if entry is self._catalog:
            return
        self._catalog = entry
        self._opening += 1
        opening = self._opening
        self.catalog_tree.show_entry(entry)
        self._request_logo(entry.logo_url)
        self._show_catalog_details()

        def opened(document: object, error: BaseException | None) -> None:
            if opening != self._opening:
                return
            if not isinstance(document, Document):
                self.details.show_failure(entry.title, entry.url, error)
                return
            if not self._logo_url:
                self._request_logo(document.icon)
            self.catalog_tree.fill(None, document)

        self._documents.open(entry.url, opened)

    def _registry_read(self) -> None:
        """Give the open catalog its registry entry, when it opened before the registry was read."""
        opened = self._catalog
        entry = None if opened is None else self.registry_list.entry_for(opened.url)
        if opened is None or opened.registered or entry is None:
            return

        def icon(read: object, _error: BaseException | None) -> None:
            if opening == self._opening and isinstance(read, Document):
                self._request_logo(read.icon)

        opening = self._opening
        self._catalog = entry
        self.catalog_tree.header.show_entry(entry)
        self._request_logo(entry.logo_url)
        if not entry.logo_url:
            self._documents.open(entry.url, icon, quiet=True)
        document = self._document
        if document is not None:
            self.details.show_credit(document, entry, self.dataset(document).credit.makers)
        self._name_back()
        self._sync_menu()

    def _collection_chosen(self, target: IndexRow | Bookmark) -> None:
        """Open the catalog of ``target``, then open the tree down to the collection."""
        entry = self.registry_list.entry_for(target.catalog_href)
        if entry is None:
            title = target.catalog_title if isinstance(target, Bookmark) else target.catalog_href
            entry = registry.unregistered(target.catalog_href, title)
        self._target = target
        self._catalog_chosen(entry)
        opening = self._opening
        self._show_screen(DATASET)

        def revealed(found: bool) -> None:  # noqa: FBT001 - the tree passes one flag
            if opening != self._opening or found:
                return
            # The tree has no row for the collection, so it shows on its own.
            self.catalog_tree.tree.setCurrentItem(None)
            self._choose(target.href, target.title)

        self.catalog_tree.reveal(entry.url, target.path, revealed)

    def _bookmark(self, document: Document) -> Bookmark | None:
        """Return the bookmark of the open collection, or None for another kind of document."""
        entry = self._catalog
        if entry is None or document.kind != "collection":
            return None
        path = self.catalog_tree.path_of(self.catalog_tree.open_row)
        target = self._target
        if not path or not same_href(path[-1], document.href):
            matches = target is not None and same_href(target.href, document.href)
            path = target.path if matches and target is not None else (document.href,)
        return Bookmark(document.href, document.title, entry.url, entry.title, path)

    def _toggle_favorite(self) -> None:
        document = self._document
        bookmark = self._bookmark(document) if document is not None else None
        if bookmark is None:
            return
        self.registry_list.toggle_favorite(bookmark)
        self.details.show_favorite(
            visible=True, starred=self.registry_list.is_favorite(bookmark.href)
        )

    def _dates_changed(self, dates: DateRange | None) -> None:
        """Use ``dates`` in the search, the item rows, mosaics, and downloads."""
        self._dates = dates
        self.registry_list.set_dates(dates)
        self.details.set_dates(dates)
        document = self._document
        if document is not None and has_item_files(document):
            self.show_document(document)

    def _request_logo(self, url: str | None) -> None:
        """Show the picture at ``url`` in the header, unless another one is asked for first."""
        self._logo_url = url
        if not url:
            return

        def show(picture: Picture | None) -> None:
            if self._logo_url == url:
                self.catalog_tree.header.set_logo(picture)

        self.images.request(url, show)

    def _show_catalog_details(self) -> None:
        entry = self._catalog
        if entry is None:
            return
        self.catalog_tree.tree.setCurrentItem(None)
        self._choose(entry.url, entry.title)

    def _choose(self, href: str, title: str, item: QTreeWidgetItem | None = None) -> None:
        """Show the document at ``href`` once it is read, unless the user chooses another first."""
        self._choice += 1
        choice = self._choice
        self._document = None
        self._collection = None
        self.details.show_reading(title)
        self._place_tasks()
        self.catalog_tree.mark_header(chosen=item is None)
        self._sync_buttons()

        def opened(document: object, error: BaseException | None) -> None:
            if choice != self._choice:
                return
            if not isinstance(document, Document):
                self.details.show_failure(title, href, error)
                return

            def held(whole: Document) -> None:
                if choice == self._choice:
                    self.show_document(whole)

            parent = collection_href(document)
            if parent is None:
                self._place_in_collection(document, held)
                return

            def with_parent(read: object, _error: BaseException | None) -> None:
                # The collection gives the credit of the item, and the storage schemes that
                # its s3:// hrefs can use.
                if choice == self._choice:
                    collection = read if isinstance(read, Document) else None
                    self._collection = collection
                    schemes = collection.storage if collection is not None else {}
                    self.show_document(with_schemes(document, schemes))

            self._documents.open(parent, with_parent, quiet=True)

        self._documents.open(href, opened)

    def _place_in_collection(self, document: Document, then: Callable[[Document], None]) -> None:
        """Call ``then`` with ``document``, as a part of the collection that holds it, if any."""

        def found(collection: Document | None) -> None:
            then(document if collection is None else as_part(document, collection))

        self._find_collection(document, found)

    def _find_collection(
        self, document: Document, then: Callable[[Document | None], None], left: int = MAX_PARENTS
    ) -> None:
        """Call ``then`` with the collection that holds the catalog ``document``, or with None."""
        href = parent_href(document) if left else None
        if href is None:
            then(None)
            return

        def opened(read: object, _error: BaseException | None) -> None:
            if not isinstance(read, Document):
                then(None)
            elif read.kind == "collection":
                then(read)
            else:
                self._find_collection(read, then, left - 1)

        self._documents.open(href, opened, quiet=True)

    def show_document(self, document: Document) -> None:
        """Show ``document`` in the details panel, with its files and actions.

        When the window does not know yet the kind of a GeoParquet file, it
        reads the file. "Load full data" waits for the answer when it must choose a file.
        """
        probing = self._read_kinds(document)
        document = with_kinds(document, self.known_kinds(document))
        self._document = document
        self._loader.dates = self._dates if has_item_files(document) else None
        self.details.show_document(
            document,
            self._catalog,
            self.dataset(document).credit.makers,
            probing=probing,
        )
        bookmark = self._bookmark(document)
        self.details.show_favorite(
            visible=bookmark is not None,
            starred=bookmark is not None and self.registry_list.is_favorite(bookmark.href),
        )
        if bookmark is not None:
            self.registry_list.remember(bookmark)
        self._sync_buttons()
        self._show_screen(self._screen)

    def known_kinds(self, document: Document) -> dict[str, ParquetKind]:
        """Return the kind of each GeoParquet file of ``document`` that the window read."""
        found = {href: self._kinds.get(href) for href in needs_probe(document)}
        return {href: kind for href, kind in found.items() if kind is not None}

    def _read_kinds(self, document: Document) -> bool:
        """Start a background read of the GeoParquet files of ``document`` that no read covers.

        Return whether "Load full data" waits: two or more files are unknown, and it must choose.
        A lone file can be an index of items, which the answer hides. Without DuckDB, nothing reads.
        """
        files = needs_probe(document)
        unknown = [href for href in files if href not in self._kinds]
        if not unknown or not parquet_query.duckdb_status()[0]:
            return False
        new = [url for url in unknown if url not in self._kind_reads]
        if new:
            self._kind_reads.update(new)
            run_task(
                _("Find the GeoParquet file with geometry"),
                lambda task: parquet_query.parquet_kinds(
                    parquet_query.connection(parquet_layer.extension_directory()),
                    new,
                    task.isCanceled,
                ),
                lambda result, error: self._kinds_read(new, result, error),
                hidden=True,
            )
        return len(files) > 1

    def _kinds_read(self, urls: list[str], result: object, error: BaseException | None) -> None:
        """Keep the answer of a read of ``urls``, and mark the files of the open document.

        Only the file rows and the buttons change, so the user's choices stay.
        """
        kinds = result if isinstance(result, dict) else {}
        for url in urls:
            self._kind_reads.discard(url)
            # None marks a file that could not be read, so no read starts again.
            self._kinds[url] = kinds.get(url)
        if error is not None:
            log(_("Could not read which GeoParquet file has geometry: {error}").format(error=error))
        document = self._document
        if document is None or not set(needs_probe(document)) & set(urls):
            return
        probing = self._read_kinds(document)
        document = with_kinds(document, self.known_kinds(document))
        self._document = document
        self._loader.dates = self._dates if has_item_files(document) else None
        self.details.apply_kinds(document, probing=probing)
        self._sync_buttons()

    def dataset(self, document: Document, collection: Document | None = None) -> Dataset:
        """Return ``document``, an item of ``collection`` or not, with the credit of its data."""
        current = self._document
        is_open = current is not None and current.href == document.href
        entry = self._catalog if is_open else self.registry_list.entry_for(root_href(document))
        if is_open and document.kind == "item":
            collection = self._collection
        return Dataset(document, credit_of(document, collection, entry))

    def _copy_citation(self) -> None:
        document = self._document
        if document is not None:
            self._copied(
                self.dataset(document).credit.cite,
                _("Copied the citation of {title}.").format(title=document.title),
            )

    def _extent(self) -> Bbox | None:
        document = self._document
        return document_extent(document, self._catalog) if document is not None else None

    def _sync_buttons(self) -> None:
        self.details.sync_buttons(self._document, busy=self.tasks.is_busy())
        self._sync_menu()

    # ---------- actions ----------

    def _add_selected(self) -> None:
        document = self._document
        if document is None:
            return
        tiles, assets = self.details.selected()
        items = self.details.selected_items()
        dataset = self.dataset(document)
        own = [url for url in tiles if url not in items]
        if own:
            self._loader.add_tiles(dataset, own)
        for url in dict.fromkeys(url for url in tiles if url in items):
            holder = items[url]
            self._loader.add_tiles(self._item_dataset(dataset, holder), [url], holder)
        for asset in assets:
            item = items.get(asset.href)
            source = dataset if item is None else self._item_dataset(dataset, item)
            self._add_file(source, asset, whole=True)

    def _item_dataset(self, dataset: Dataset, item: Document) -> Dataset:
        """Return ``dataset`` with the credit of ``item``, which can have its own license or makers."""
        entry = self._catalog or self.registry_list.entry_for(root_href(dataset.document))
        return replace(dataset, credit=credit_of(item, dataset.document, entry))

    def _add_file(self, dataset: Dataset, asset: Asset, *, whole: bool = False) -> None:
        """Add one file. ``whole`` skips the area, as the buttons of Files do."""
        if asset.format == "parquet":
            self._add_parquet(dataset, asset, whole=whole)
        else:
            self._loader.add_asset(dataset, asset)

    def _view_on_map(self) -> None:
        document, target = self._document, self.details.targets.view
        if document is not None and target is not None:
            self._viewer.view(self.dataset(document), target, self._dates, self._extent())

    def _load_full_data(self) -> None:
        document, asset = self._document, self.details.load_asset()
        if document is not None and asset is not None:
            self._add_file(self.dataset(document), asset)

    def _parquet_scope(self) -> tuple[Scope, parquet_layer.Limits] | None:
        """Return the scope and the ``parquet_layer.Limits`` it gives.

        A map view passes the canvas extent in the canvas CRS, which is
        exact. An area passes its WKT in EPSG:4326. The method warns and
        returns None when the scope is not complete.
        """
        try:
            scope = self.details.scope()
        except ScopeError as error:
            self.messages.warn(str(error))
            return None
        return scope, self._viewer.limits_for(scope)

    def _with_query(self, asset: Asset, limits: parquet_layer.Limits) -> parquet_layer.Limits:
        """Add the chosen rows and columns of ``asset`` to ``limits``."""
        query = self.details.query_for(asset)
        return limits if query.is_default else replace(limits, query=query, queried=asset.href)

    def _add_parquet(self, dataset: Dataset, asset: Asset, *, whole: bool = False) -> None:
        if not duckdb_ready(self):
            return
        # A glob that HTTPS serves walks the items, which shares the mosaic's progress bar.
        if asset.read_url is None and self.tasks.refuse_when_busy():
            return
        scoped: tuple[Scope, parquet_layer.Limits] | None = (Everything(), parquet_layer.Limits())
        if not whole:
            scoped = self._parquet_scope()
        if scoped is None:
            return
        scope, limits = scoped
        if not whole:
            limits = self._with_query(asset, limits)
        self._loader.add_parquet(dataset, asset, scope, limits)

    def _zoom(self) -> None:
        bbox = self._extent()
        if bbox is None:
            return
        try:
            zoom_to(self._iface.mapCanvas(), bbox)
        except CanvasError as error:
            self.messages.warn(_("Could not transform the extent: {error}").format(error=error))

    def add_mosaic(self) -> None:
        """Add the files of the open collection's items in the scope as one layer."""
        document = self._document
        if document is None or not has_item_files(document) or self.tasks.refuse_when_busy():
            return
        scoped = self._parquet_scope()
        if scoped is not None:
            detail = uses_preview(document, self.details.targets.view)
            self._loader.add_mosaic(self.dataset(document), *scoped, detail=detail)

    def _root_url(self, document: Document) -> str:
        """Return the URL that download paths start from."""
        entry = self._catalog
        return (entry.url if entry is not None else None) or document.href

    def _download_selected(self) -> None:
        """Download the selected files, whole, whatever the area."""
        document = self._document
        if document is None or self.tasks.refuse_when_busy():
            return
        tiles, assets = self.details.selected()
        items = self.details.selected_items().values()
        self._downloads.download_files(document, self._root_url(document), tiles, assets, items)

    def start_download(self) -> None:
        """Download everything in the area.

        The walk leaves out the items outside the area. With a map view or
        an area, each GeoParquet file of the document downloads as a
        GeoPackage of the features in the area.
        """
        document = self._document
        if document is None or self.tasks.refuse_when_busy():
            return
        scoped = self._parquet_scope()
        if scoped is None:
            return
        scope, limits = scoped
        queried = self.details.sql_tab.asset()
        if queried is not None:
            limits = self._with_query(queried, limits)
        dates = self._dates if has_item_files(document) else None
        wanted = Wanted(scope, dates)
        # A table downloads whole. The open document marks the kinds the window read.
        self._downloads.download_all(document, self._root_url(document), wanted, limits)

    # ---------- rows and columns ----------

    def _list_sql_files(self, asset: Asset) -> None:
        """List the files of the items in the area, for the query of ``asset``."""
        document = self._document
        if document is None or self.tasks.refuse_when_busy():
            return
        scoped = self._parquet_scope()
        if scoped is None:
            return

        def listed(hrefs: list[str] | None) -> None:
            # New GeoParquet kinds replace the document with a copy of the same href.
            if self._document is None or self._document.href != document.href:
                return
            if hrefs is not None and self._quiet_scope() != scoped[0]:
                # The area changed during the search, so the window asks for the new files.
                self.details.sql_tab.scope_changed()
                return
            self.details.sql_tab.set_item_files(asset, hrefs)

        self._loader.list_item_files(document, scoped[0], listed, tables=True)

    def _map_moved(self) -> None:
        """Follow the map with the SQL of a map-view scope, and offer full detail of a preview."""
        if self.isVisible() and isinstance(self._quiet_scope(), MapView):
            self.details.sql_tab.scope_changed()
        self.offer.check()

    # ---------- previews ----------

    def _show_detail_here(self, href: str, title: str) -> None:
        """Add the full detail of the collection at ``href`` on screen."""
        current = self._document
        if current is not None and same_href(current.href, href):
            self._viewer.add_detail(self.dataset(current), self._dates)
            return

        def opened(document: object, error: BaseException | None) -> None:
            if isinstance(document, Document):
                self._place_in_collection(document, lambda whole: placed(whole, None))
            else:
                placed(None, error)

        def placed(document: Document | None, error: BaseException | None) -> None:
            if document is None or not has_item_files(document):
                self.messages.warn(
                    _("Could not find the full-detail files of {title}: {error}").format(
                        title=title, error=error or _("the catalog lists no items")
                    )
                )
                return
            parent = collection_href(document)
            if parent is None:
                self._viewer.add_detail(self.dataset(document), self._dates)
                return

            def with_parent(read: object, _error: BaseException | None) -> None:
                collection = read if isinstance(read, Document) else None
                self._viewer.add_detail(self.dataset(document, collection), self._dates)

            self._documents.open(parent, with_parent, quiet=True)

        self._documents.open(href, opened)

    def _quiet_scope(self) -> Scope | None:
        try:
            return self.details.scope()
        except ScopeError:
            return None

    def _quiet_limits(self) -> parquet_layer.Limits | None:
        """Return the limits of the chosen scope, or None while the choice is not complete."""
        scope = self._quiet_scope()
        return None if scope is None else self._viewer.limits_for(scope)

    # ---------- GDAL commands ----------

    def _copied(self, text: str, message: str) -> None:
        QApplication.clipboard().setText(text)
        self.messages.info(message)

    def _copy_view_command(self) -> None:
        view = self.details.targets.view
        if view is not None:
            self._copied(
                translate_command(view.href),
                _("Copied the GDAL command for {name}.").format(name=view.title),
            )

    def _copy_load_command(self) -> None:
        load = self.details.targets.load
        if load is not None:
            self._copied(
                ogr2ogr_command(load.href),
                _("Copied the GDAL command for {name}.").format(name=load.title),
            )

    def _copy_mosaic_commands(self) -> None:
        """List the COGs of the items in the area, then copy the commands that build their mosaic."""
        document = self._document
        if document is None or self.tasks.refuse_when_busy():
            return
        scoped = self._parquet_scope()
        if scoped is None:
            return
        clip = clip_wkt(scoped[0])

        def listed(cogs: list[str] | None) -> None:
            if cogs is None:
                return
            if not cogs:
                self.messages.info(
                    _("No COG of {title} lies in the chosen area.").format(title=document.title)
                )
                return
            text = mosaic_commands(cogs, clip_geojson(clip) if clip else None)
            self._copied(
                text,
                count(
                    "Copied the GDAL commands for a mosaic of {n} file.",
                    "Copied the GDAL commands for a mosaic of {n} files.",
                    len(cogs),
                ),
            )

        self._loader.list_item_files(document, scoped[0], listed, stack=STACK_COMMANDS)

    # ---------- browser ----------

    def browser_link(self, href: str | None) -> str | None:
        """Return the Portolan browser page of the document at ``href``.

        Returns None for a document that is not on http(s), because the
        browser cannot read it.
        """
        if not href:
            return None
        try:
            return browser_url(href, self._browser_base)
        except ValueError:
            return None

    def _browser_target(self) -> str | None:
        """Return the href of the open document, else of the open publisher."""
        if self._document is not None:
            return self._document.href
        return self._catalog.url if self._catalog is not None else None

    def _open_in_browser(self) -> None:
        link = self.browser_link(self._browser_target())
        if link is not None:
            open_url(link)

    def _report_problem(self) -> None:
        document, entry = self._document, self._catalog
        if document is not None and entry is not None:
            open_problem_report(entry.id, document.href, self.browser_link(document.href))
