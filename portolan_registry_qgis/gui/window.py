"""The Portolan Registry window: the publisher list and tree, and the details pane.

Background results compare the open document by identity before they show.
"""

from __future__ import annotations

import contextlib
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from qgis.core import QgsSettings
from qgis.PyQt.QtCore import QByteArray, QEvent, QSize, Qt, pyqtSignal
from qgis.PyQt.QtGui import QPalette
from qgis.PyQt.QtWidgets import (
    QApplication,
    QDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSplitter,
    QStackedWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from portolan_registry_qgis.core import mirror, parquet_query, registry
from portolan_registry_qgis.core.bookmarks import Bookmark
from portolan_registry_qgis.core.commands import mosaic_commands, ogr2ogr_command, translate_command
from portolan_registry_qgis.core.credits import Dataset, credit_of
from portolan_registry_qgis.core.facts import document_extent
from portolan_registry_qgis.core.hrefs import BROWSER_URL, browser_url, same_href
from portolan_registry_qgis.core.i18n import _, count
from portolan_registry_qgis.core.loadable import (
    has_item_files,
    needs_probe,
    preview_in_dates,
    preview_name,
    uses_preview,
    with_kinds,
)
from portolan_registry_qgis.core.scope import (
    Area,
    Everything,
    MapView,
    Scope,
    Wanted,
    clip_wkt,
    intersects,
)
from portolan_registry_qgis.core.stac import (
    Asset,
    Document,
    collection_href,
    root_href,
    with_schemes,
)
from portolan_registry_qgis.gui.catalog_tree import CatalogTree
from portolan_registry_qgis.gui.details import SETTINGS_GROUP, DetailsPanel
from portolan_registry_qgis.gui.downloads import Downloads
from portolan_registry_qgis.gui.loading import STACK_COMMANDS, Loader, duckdb_ready
from portolan_registry_qgis.gui.pictures import (
    ImageCache,
    WorldMap,
    decode,
    logomark,
    muted,
    pixmap,
)
from portolan_registry_qgis.gui.registry_list import RegistryList
from portolan_registry_qgis.gui.report import bug_label, open_bug_report, open_problem_report
from portolan_registry_qgis.gui.scope import ScopeError, view_bbox
from portolan_registry_qgis.gui.tasks import TaskController
from portolan_registry_qgis.gui.widgets import open_url, theme_icon
from portolan_registry_qgis.qgis_io import parquet_layer
from portolan_registry_qgis.qgis_io.canvas import (
    PREVIEW_OF,
    PREVIEW_TITLE,
    CanvasError,
    coarse_previews,
    too_coarse,
    zoom_to,
)
from portolan_registry_qgis.qgis_io.crs import crs_of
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
# The window keeps its size, its splitter, and the open state of each
# section in these QGIS settings, from one session to the next.
GEOMETRY_SETTING = f"{SETTINGS_GROUP}/geometry"
SPLITTER_SETTING = f"{SETTINGS_GROUP}/splitter"
DEFAULT_SIZE = QSize(1000, 700)


class RegistryWindow(QDialog):
    """Browse the Portolan registry, add its data to the map, and download it.

    The window is not modal, so the user can pan the map while it is open.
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
        self.setModal(False)
        self.resize(DEFAULT_SIZE)
        self._iface = iface
        self._registry_url = registry_url
        self._browser_base = browser_base
        self._catalog: CatalogEntry | None = None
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
        # The preview layers that offered full detail since the map last fit them,
        # and the message bar item of the offer.
        self._offered: set[str] = set()
        self._offer: Any = None
        self._offer_layer: str | None = None
        self.images = ImageCache(self)
        self.world = WorldMap(self)
        self.logomark_file: Path | None = None
        self.messages = Messages(iface)
        self._documents = DocumentCache()
        self.tasks = TaskController(self.messages, self)
        self.registry_list = RegistryList(
            iface, self.images, self.world, self.messages, self.browser_link
        )
        self.catalog_tree = CatalogTree(self.world, self.images, self._documents)
        self.details = DetailsPanel(
            iface, self.images, self.world, self._documents, lambda: self._document
        )
        self._loader = Loader(self, iface, server, self.messages, self.tasks)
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
        self.pages = QStackedWidget()
        self.pages.addWidget(self.registry_list)
        self.pages.addWidget(self.catalog_tree)
        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.splitter.setChildrenCollapsible(False)
        self.splitter.addWidget(self.pages)
        self.splitter.addWidget(self.details)
        self.splitter.setStretchFactor(0, 2)
        self.splitter.setStretchFactor(1, 3)
        self.splitter.setSizes([400, 600])
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self._header())
        layout.addWidget(self.splitter, 1)
        layout.addWidget(self.tasks)
        # In a dialog, a push button with focus becomes the default, and an
        # Enter that the tree or the search box passes on would click it.
        for button in self.findChildren(QPushButton):
            button.setAutoDefault(False)
            button.setDefault(False)
        self._connect()
        self._sync_buttons()

    def _header(self) -> QWidget:
        header = QWidget()
        layout = QHBoxLayout(header)
        layout.setContentsMargins(10, 8, 8, 8)
        layout.setSpacing(8)
        self.logo = QLabel()
        self.logo.setFixedSize(_LOGOMARK_SIZE)
        layout.addWidget(self.logo)
        name = QLabel("Portolan")  # i18n: skip
        font = name.font()
        font.setBold(True)
        font.setPointSizeF(font.pointSizeF() * 1.15)
        name.setFont(font)
        layout.addWidget(name)
        self.tagline = QLabel(_("Open data registry"))
        layout.addWidget(self.tagline)
        layout.addStretch(1)
        self.report_bug = QToolButton()
        self.report_bug.setText(bug_label())
        self.report_bug.setAutoRaise(True)
        self.report_bug.setToolTip(_("Tell the plugin maintainers about a fault, on GitHub"))
        layout.addWidget(self.report_bug)
        self.refresh = QToolButton()
        self.refresh.setIcon(theme_icon("mActionRefresh"))
        self.refresh.setAutoRaise(True)
        self.refresh.setToolTip(_("Read the registry again"))
        layout.addWidget(self.refresh)
        self._show_logomark()
        return header

    def _show_logomark(self) -> None:
        """Show the logomark that suits the theme, and mute the tagline."""
        palette = self.palette()
        path = logomark(palette)
        self.logomark_file = path
        picture = decode(path.read_bytes())
        if picture is not None:
            text = palette.color(QPalette.ColorRole.Text)
            self.logo.setPixmap(pixmap(picture, _LOGOMARK_SIZE, text, self.devicePixelRatioF()))
        self.tagline.setStyleSheet(f"color: {muted(palette).name()};")

    def changeEvent(self, event: Any) -> None:
        """Show the logomark again when the theme changes."""
        super().changeEvent(event)
        if event.type() == QEvent.Type.PaletteChange and hasattr(self, "tagline"):
            self._show_logomark()

    def _restore_layout(self) -> None:
        """Restore the size and splitter that the window had when it last hid."""
        settings = QgsSettings()
        geometry = settings.value(GEOMETRY_SETTING)
        if isinstance(geometry, QByteArray) and not geometry.isEmpty():
            self.restoreGeometry(geometry)
        splitter = settings.value(SPLITTER_SETTING)
        if isinstance(splitter, QByteArray) and not splitter.isEmpty():
            self.splitter.restoreState(splitter)

    def _save_layout(self) -> None:
        settings = QgsSettings()
        settings.setValue(GEOMETRY_SETTING, self.saveGeometry())
        settings.setValue(SPLITTER_SETTING, self.splitter.saveState())

    def _connect(self) -> None:
        self.refresh.clicked.connect(self.reload)
        self.report_bug.clicked.connect(open_bug_report)
        self.registry_list.catalog_chosen.connect(self._catalog_chosen)
        self.registry_list.collection_chosen.connect(self._collection_chosen)
        self.registry_list.dates_changed.connect(self._dates_changed)
        self.catalog_tree.back.clicked.connect(lambda: self.pages.setCurrentIndex(_REGISTRY_PAGE))
        self.catalog_tree.header.clicked.connect(self._show_catalog_details)
        self.catalog_tree.node_chosen.connect(self._choose)
        self.tasks.busy_changed.connect(self._sync_buttons)
        details = self.details
        details.state_changed.connect(self._sync_buttons)
        details.assets.itemDoubleClicked.connect(lambda *_args: self._add_selected())
        details.add.clicked.connect(self._add_selected)
        details.zoom.clicked.connect(self._zoom)
        details.download_selected.triggered.connect(self._download_selected)
        details.download_all.triggered.connect(self.start_download)
        details.view_button.clicked.connect(self._view_on_map)
        details.load_button.clicked.connect(self._load_full_data)
        details.mosaic_button.clicked.connect(self.add_mosaic)
        details.open_browser.clicked.connect(self._open_in_browser)
        details.report.clicked.connect(self._report_problem)
        details.cite.clicked.connect(self._copy_citation)
        details.favorite_clicked.connect(self._toggle_favorite)
        details.dates_changed.connect(self._dates_changed)
        details.sql_tab.files_needed.connect(self._list_sql_files)
        self._iface.mapCanvas().extentsChanged.connect(self._map_moved)
        details.copy_view_gdal.triggered.connect(self._copy_view_command)
        details.copy_load_gdal.triggered.connect(self._copy_load_command)
        details.copy_mosaic_gdal.triggered.connect(self._copy_mosaic_commands)

    def showEvent(self, event: Any) -> None:
        """Report that the window shows."""
        super().showEvent(event)
        self.visibility_changed.emit(True)

    def hideEvent(self, event: Any) -> None:
        """Save the window's layout, and report that the window hides.

        The drawn area leaves the canvas, and the map tool that was active
        before the drawing comes back.
        """
        self._save_layout()
        self.details.scope_picker.clear()
        super().hideEvent(event)
        self.visibility_changed.emit(False)

    def disconnect_canvas(self) -> None:
        """Stop following the map canvas and the project. Call before the window is deleted."""
        self.registry_list.release()
        self.details.release()
        with contextlib.suppress(TypeError):
            self._iface.mapCanvas().extentsChanged.disconnect(self._map_moved)

    def reload(self) -> None:
        """Read the registry and list its catalogs."""
        self.registry_list.reload(self._registry_url)

    # ---------- the open publisher and document ----------

    def _catalog_chosen(self, entry: CatalogEntry) -> None:
        self.pages.setCurrentIndex(_CATALOG_PAGE)
        if entry is self._catalog:
            return
        self._catalog = entry
        self.catalog_tree.show_entry(entry)
        if entry.logo_url:
            self.images.request(entry.logo_url, self._catalog_logo(entry))
        self._show_catalog_details()

        def opened(document: object, error: BaseException | None) -> None:
            if self._catalog is not entry:
                return
            if not isinstance(document, Document):
                self.details.show_failure(entry.title, entry.url, error)
                return
            if not entry.logo_url and document.icon:
                self.images.request(document.icon, self._catalog_logo(entry))
            self.catalog_tree.fill(None, document)

        self._documents.open(entry.url, opened)

    def _collection_chosen(self, target: IndexRow | Bookmark) -> None:
        """Open the catalog of ``target``, then open the tree down to the collection."""
        entry = self.registry_list.entry_for(target.catalog_href)
        if entry is None:
            title = target.catalog_title if isinstance(target, Bookmark) else target.catalog_href
            entry = registry.unregistered(target.catalog_href, title)
        self._target = target
        self._catalog_chosen(entry)

        def revealed(found: bool) -> None:  # noqa: FBT001 - the tree passes one flag
            if self._catalog is not entry or found:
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
        item = self.catalog_tree.tree.currentItem()
        path = self.catalog_tree.path_of(item)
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

    def _catalog_logo(self, entry: CatalogEntry) -> Callable[[Picture | None], None]:
        def show(picture: Picture | None) -> None:
            if self._catalog is entry:
                self.catalog_tree.header.set_logo(picture)

        return show

    def _show_catalog_details(self) -> None:
        entry = self._catalog
        if entry is None:
            return
        self.catalog_tree.tree.setCurrentItem(None)
        self._choose(entry.url, entry.title)

    def _choose(self, href: str, title: str, item: QTreeWidgetItem | None = None) -> None:
        """Show the document at ``href`` once it is read."""
        self._document = None
        self._collection = None
        self.details.show_reading(title, self.browser_link(self._browser_target()))
        self._sync_buttons()
        tree = self.catalog_tree.tree

        def opened(document: object, error: BaseException | None) -> None:
            if tree.currentItem() is not item:
                return
            if not isinstance(document, Document):
                self.details.show_failure(title, href, error)
                return
            parent = collection_href(document)
            if parent is None:
                self.show_document(document)
                return

            def with_parent(read: object, _error: BaseException | None) -> None:
                # The collection gives the credit of the item, and the storage schemes that
                # its s3:// hrefs can use.
                if tree.currentItem() is item:
                    collection = read if isinstance(read, Document) else None
                    self._collection = collection
                    schemes = collection.storage if collection is not None else {}
                    self.show_document(with_schemes(document, schemes))

            self._documents.open(parent, with_parent, quiet=True)

        self._documents.open(href, opened)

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
            document, self._catalog, self.browser_link(document.href), probing=probing
        )
        bookmark = self._bookmark(document)
        self.details.show_favorite(
            visible=bookmark is not None,
            starred=bookmark is not None and self.registry_list.is_favorite(bookmark.href),
        )
        if bookmark is not None:
            self.registry_list.remember(bookmark)
        self._sync_buttons()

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
        self.details.sync_buttons(
            self._document, zoomable=self._extent() is not None, busy=self.tasks.is_busy()
        )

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
        listed = self.details.selected_tiles()
        for url in dict.fromkeys(url for url in tiles if url in items):
            self._loader.add_tiles(self._item_dataset(dataset, items[url]), [url], listed)
        for asset in assets:
            item = items.get(asset.href)
            source = dataset if item is None else self._item_dataset(dataset, item)
            self._add_file(source, asset, whole=True)

    def _item_dataset(self, dataset: Dataset, item: Document) -> Dataset:
        """Return ``dataset`` with the credit of ``item``, which can have its own license or makers."""
        entry = self._catalog or self.registry_list.entry_for(root_href(dataset.document))
        return replace(dataset, credit=credit_of(item, dataset.document, entry))

    def _add_file(self, dataset: Dataset, asset: Asset, *, whole: bool = False) -> None:
        """Add one file. ``whole`` skips the area, as the All files buttons do."""
        if asset.format == "parquet":
            self._add_parquet(dataset, asset, whole=whole)
        else:
            self._loader.add_asset(dataset, asset)

    def _view_on_map(self) -> None:
        document, target = self._document, self.details.targets.view
        if document is None or target is None:
            return
        if target.asset is None or target.format == "pmtiles":
            self._loader.add_tiles(self.dataset(document), [target.href])
        elif uses_preview(document, target):
            self._view_preview(document, target.asset)
        elif target.asset.is_overview:
            name = preview_name(document.title)
            self._loader.add_asset(self.dataset(document), target.asset, name)
        else:
            self._add_file(self.dataset(document), target.asset)

    def _view_preview(self, document: Document, asset: Asset) -> None:
        """Add the preview of ``document``, or full detail when the preview does not fit.

        The preview does not fit when it is too coarse for the map, or outside the Item
        dates. A map away from the collection gets the preview, which moves the map to it.
        """
        title = document.title
        in_dates = preview_in_dates(asset, self._dates)
        if not intersects(document_extent(document, self._catalog), self._screen()):
            if not in_dates:
                self.messages.info(
                    _(
                        "The preview of {title} does not cover the Item dates. Zoom in on "
                        "the data, then use View on map again for full detail."
                    ).format(title=title)
                )
            self._loader.add_preview(self.dataset(document), asset, check=False)
            return
        if not in_dates:
            self._add_detail(
                self.dataset(document),
                _(
                    "The preview of {title} does not cover the Item dates. "
                    "View on map adds full detail for the area on screen."
                ).format(title=title),
            )
            return
        grid = asset.grid
        crs = crs_of(grid.crs) if grid is not None else None
        canvas = self._iface.mapCanvas()
        coarse = grid is not None and crs is not None and too_coarse(canvas, grid.pixel, crs)
        dataset = self.dataset(document)
        if coarse or not self._loader.add_preview(dataset, asset, check=crs is None):
            self._add_detail(
                self.dataset(document),
                _(
                    "The map shows more detail than the preview of {title} holds. "
                    "View on map adds full detail for the area on screen."
                ).format(title=title),
            )

    def _screen(self) -> MapView:
        """Return the area on screen as a map-view scope."""
        canvas = self._iface.mapCanvas()
        return MapView(view_bbox(canvas.extent(), canvas.mapSettings().destinationCrs()))

    def _add_detail(self, dataset: Dataset, note: str | None = None) -> None:
        """Add the full-detail files of ``dataset`` on screen as one layer, after ``note``."""
        if self.tasks.refuse_when_busy():
            return
        scope = self._screen()
        if note is not None:
            self.messages.info(note)
        self._loader.add_detail(dataset, scope, self._limits_for(scope), self._dates)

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
        return scope, self._limits_for(scope)

    def _limits_for(self, scope: Scope) -> parquet_layer.Limits:
        canvas = self._iface.mapCanvas()
        if isinstance(scope, MapView):
            crs = canvas.mapSettings().destinationCrs()
            return parquet_layer.Limits(extent=canvas.extent(), extent_crs=crs)
        if isinstance(scope, Area):
            return parquet_layer.Limits(area=scope.wkt)
        return parquet_layer.Limits()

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
        self._downloads.download_files(self._root_url(document), tiles, assets)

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

    # ---------- SQL tab ----------

    def _list_sql_files(self, asset: Asset) -> None:
        """List the files of the items in the area, for the SQL tab's query of ``asset``."""
        document = self._document
        if document is None or self.tasks.refuse_when_busy():
            return
        scoped = self._parquet_scope()
        if scoped is None:
            return

        def listed(hrefs: list[str]) -> None:
            # New GeoParquet kinds replace the document with a copy of the same href.
            if self._document is not None and self._document.href == document.href:
                self.details.sql_tab.set_item_files(asset, hrefs)

        self._loader.list_item_files(document, scoped[0], listed)

    def _map_moved(self) -> None:
        """Follow the map with the SQL of a map-view scope, and offer full detail of a preview."""
        if self.isVisible() and isinstance(self._quiet_scope(), MapView):
            self.details.sql_tab.scope_changed()
        self._check_previews()

    # ---------- previews ----------

    def _offer_shown(self) -> bool:
        """Return whether the offer of full detail is still on the message bar."""
        offer = self._offer
        return offer is not None and any(item is offer for item in self._iface.messageBar().items())

    def _check_previews(self) -> None:
        """Offer full detail once when the map zooms past a visible preview layer.

        A preview offers again only after the map fits it again. The offer of a
        preview that fits again leaves the message bar.
        """
        coarse = coarse_previews(self._iface.mapCanvas())
        ids = {layer.id() for layer in coarse}
        self._offered &= ids
        shown = self._offer_shown()
        if shown and self._offer_layer not in ids:
            self._iface.messageBar().popWidget(self._offer)
            shown = False
        fresh = [layer for layer in coarse if layer.id() not in self._offered]
        if shown or not fresh:
            return
        layer = fresh[0]
        href = str(layer.customProperty(PREVIEW_OF))
        title = str(layer.customProperty(PREVIEW_TITLE) or layer.name())
        self._offered.add(layer.id())
        self._offer_layer = layer.id()
        self._offer = self.messages.offer(
            _("The preview of {title} is coarse at this zoom.").format(title=title),
            _("Show full detail here"),
            _("Add the full-detail files of {title} for the area on screen as one layer.").format(
                title=title
            ),
            lambda: self._show_detail_here(href, title),
        )

    def _show_detail_here(self, href: str, title: str) -> None:
        """Close the offer, then add the full detail of the collection at ``href`` on screen."""
        if self._offer_shown():
            self._iface.messageBar().popWidget(self._offer)
        self._offer = None
        current = self._document
        if current is not None and same_href(current.href, href):
            self._add_detail(self.dataset(current))
            return

        def opened(document: object, error: BaseException | None) -> None:
            if not isinstance(document, Document) or not has_item_files(document):
                self.messages.warn(
                    _("Could not find the full-detail files of {title}: {error}").format(
                        title=title, error=error or _("the catalog lists no items")
                    )
                )
                return
            parent = collection_href(document)
            if parent is None:
                self._add_detail(self.dataset(document))
                return

            def with_parent(read: object, _error: BaseException | None) -> None:
                collection = read if isinstance(read, Document) else None
                self._add_detail(self.dataset(document, collection))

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
        return None if scope is None else self._limits_for(scope)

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

        def listed(hrefs: list[str]) -> None:
            cogs = mirror.split_files(hrefs)[0]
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
