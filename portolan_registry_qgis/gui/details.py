"""The right pane: the chosen node in collapsible sections.

The window enables the buttons. ``state_changed`` asks it to decide again.
"""

from __future__ import annotations

import contextlib
import html
from typing import TYPE_CHECKING, Any

from qgis.core import QgsProject
from qgis.gui import QgsCollapsibleGroupBox
from qgis.PyQt.QtCore import QSignalBlocker, Qt, QTimer, pyqtSignal
from qgis.PyQt.QtGui import QBrush, QColor
from qgis.PyQt.QtWidgets import (
    QAbstractItemView,
    QAction,
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QScrollArea,
    QTabBar,
    QToolButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from portolan_registry_qgis.core import parquet_query
from portolan_registry_qgis.core.dates import in_range
from portolan_registry_qgis.core.download import WALK_WORKERS
from portolan_registry_qgis.core.facts import document_extent, document_size, facts_html
from portolan_registry_qgis.core.format import format_label, human_size
from portolan_registry_qgis.core.i18n import _, count, number
from portolan_registry_qgis.core.items import ItemList, ListedItem, heading, row_text
from portolan_registry_qgis.core.loadable import (
    Targets,
    button_state,
    button_tip,
    files_hint,
    has_item_files,
    has_parquet,
    in_collection,
    is_on_map,
    is_table,
    item_file,
    loadable_tip,
    only_items,
    pick_targets,
    uses_preview,
)
from portolan_registry_qgis.core.mirror import mirror_href, mirror_hrefs
from portolan_registry_qgis.core.query import Query, load_text
from portolan_registry_qgis.core.scope import Everything, Scope, Wanted
from portolan_registry_qgis.core.stac import Asset, Column, Document, Loadable, Node
from portolan_registry_qgis.core.style import archive_urls
from portolan_registry_qgis.gui import widgets
from portolan_registry_qgis.gui.dates import DatesButton
from portolan_registry_qgis.gui.pictures import ACCENT, mix, muted
from portolan_registry_qgis.gui.scope import EVERYTHING, ScopeError, ScopePicker
from portolan_registry_qgis.gui.sql_tab import SqlTab
from portolan_registry_qgis.gui.widgets import (
    BADGE_ROLE,
    EXTERNAL,
    ITEM_ROW_ROLE,
    ON_MAP_ROLE,
    ROLE,
    AssetDelegate,
    HeroView,
    More,
    open_label,
    theme_icon,
)
from portolan_registry_qgis.qgis_io.canvas import on_map
from portolan_registry_qgis.qgis_io.items import find_items
from portolan_registry_qgis.qgis_io.network import QtExecutor, fetch_document, run_task

if TYPE_CHECKING:
    from collections.abc import Callable

    from qgis.core import QgsTask

    from portolan_registry_qgis.core.dates import DateRange
    from portolan_registry_qgis.core.registry import CatalogEntry
    from portolan_registry_qgis.gui.pictures import ImageCache, Picture, WorldMap
    from portolan_registry_qgis.qgis_io.documents import DocumentCache

# The sections keep their open state in the QGIS settings under this group.
SETTINGS_GROUP = "PortolanRegistry"
# The item list searches again this long after the area last changed.
ITEMS_DELAY_MS = 400


def section(
    title: str, name: str, *, collapsed: bool = False
) -> tuple[QgsCollapsibleGroupBox, QVBoxLayout]:
    """Return a collapsible section and the layout for its content.

    The section keeps its open state in the QGIS settings under ``name``.
    A collapse hides direct children, so the content goes in one inner widget.
    """
    box = QgsCollapsibleGroupBox(title)
    box.setCollapsed(collapsed)
    box.setSettingGroup(SETTINGS_GROUP)
    # Set the name after the group. The box reads its saved state when its
    # name changes.
    box.setObjectName(name)
    body = QWidget()
    content = QVBoxLayout(body)
    content.setContentsMargins(0, 0, 0, 0)
    content.setSpacing(8)
    outer = QVBoxLayout(box)
    outer.setContentsMargins(6, 6, 6, 6)
    outer.addWidget(body)
    return box, content


def accent(button: QPushButton) -> None:
    """Paint the primary action in the Portolan blue."""
    hover = mix(ACCENT, QColor("#16170f"), 0.18).name()
    color = ACCENT.name()
    button.setStyleSheet(
        f"QPushButton {{ background: {color}; color: #fcfcfa; border: 1px solid {hover};"  # i18n: skip
        " border-radius: 3px; padding: 4px 12px; font-weight: bold; }"
        f"QPushButton:hover {{ background: {hover}; }}"  # i18n: skip
        "QPushButton:disabled { background: palette(midlight); color: palette(mid);"
        " border-color: palette(mid); font-weight: normal; }"
    )


def _button(text: str, icon: str) -> QPushButton:
    button = QPushButton(text)
    button.setIcon(theme_icon(icon))
    return button


def _gdal_menu(parent: QWidget) -> tuple[QToolButton, QAction]:
    """Return a small arrow button whose menu copies a GDAL command, and its action."""
    tip = _("Copy an equivalent GDAL command to run outside QGIS.")
    action = QAction(_("Copy as GDAL command"), parent)
    action.setToolTip(tip)
    menu = QMenu(parent)
    menu.setToolTipsVisible(True)
    menu.addAction(action)
    button = QToolButton()
    button.setMenu(menu)
    button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
    button.setArrowType(Qt.ArrowType.DownArrow)
    button.setAutoRaise(True)
    button.setToolTip(tip)
    return button, action


def _label(text_format: Qt.TextFormat) -> QLabel:
    """Return a label that wraps its text and opens its links in the browser."""
    label = QLabel()
    label.setWordWrap(True)
    label.setTextFormat(text_format)
    label.setOpenExternalLinks(True)
    label.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
    return label


def _badge(item: Loadable) -> tuple[str, str | None, str]:
    """Return the badge of a file row: the format in words, the format, and the size."""
    asset = item.asset
    if asset is None:
        return ("PMTiles", "pmtiles", "")
    badge = format_label(asset.format, asset.type, asset.href, tabular=asset.tabular)
    return (badge, asset.format, human_size(asset.size))


def columns_html(columns: tuple[Column, ...], muted_color: str) -> str:
    """Return the ``table:columns`` of a document as an HTML table of name, type, and description."""
    rows = []
    for column in columns:
        kind = html.escape(column.type or "")
        about = html.escape(column.description or "")
        rows.append(
            f"<tr><td><b>{html.escape(column.name)}</b></td>"  # i18n: skip - HTML
            f'<td style="color: {muted_color};">{kind}</td><td>{about}</td></tr>'  # i18n: skip - HTML
        )
    return f'<table cellspacing="0" cellpadding="3">{"".join(rows)}</table>'  # i18n: skip - HTML


class DetailsPanel(QScrollArea):
    """Show one document: its picture, its actions, its files, and its facts."""

    # Emits when the selected files, the area, or the file rows change.
    state_changed = pyqtSignal()
    # Emits when the user stars or unstars the open collection.
    favorite_clicked = pyqtSignal()
    # Emits the new DateRange, or None, when the user changes the item dates.
    dates_changed = pyqtSignal(object)

    def __init__(
        self,
        iface: Any,
        images: ImageCache,
        world: WorldMap,
        documents: DocumentCache,
        current: Callable[[], Document | None],
    ) -> None:
        super().__init__()
        self._images = images
        self._world = world
        self._documents = documents
        # The window keeps the open document. A late callback compares its
        # document with this one, and does nothing when they differ.
        self._current = current
        # The files that "View on map" and "Load full data" add.
        self._targets = Targets(None, None)
        # True while the window reads which GeoParquet file has geometry.
        # "Load full data" waits for the answer.
        self._probing = False
        # The years that the item rows keep. The window sets it.
        self._dates: DateRange | None = None
        # Counts the times the panel showed a document. An item read that
        # ends after the panel showed it again finds its row gone, and stops.
        self._shown = 0
        # Counts the searches for items. A search that ends after a newer one does nothing.
        self._items_search = 0
        self._items_task: QgsTask | None = None
        # True while the item list waits for the user to open "All files".
        self._items_waiting = False
        # The area choice and the document of the last item list. A new
        # choice or a new document sets the item filter again.
        self._choice = EVERYTHING
        self._items_href: str | None = None
        # The mirrors of the last item list. When new GeoParquet kinds
        # change them, the panel lists the items again.
        self._items_sources: tuple[str, ...] | None = None
        # The map moves in many small steps. The list waits until it stops.
        self._items_timer = QTimer(self)
        self._items_timer.setSingleShot(True)
        self._items_timer.setInterval(ITEMS_DELAY_MS)
        body = QWidget()
        layout = QVBoxLayout(body)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(8)
        self.empty = QLabel(_("Choose a publisher on the left to see its data here."))
        self.empty.setWordWrap(True)
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty.setStyleSheet(f"color: {self._muted()};")
        layout.addWidget(self.empty, 1)
        layout.addWidget(self._title_row())
        layout.addWidget(self._about_section())
        layout.addWidget(self._add_section(iface))
        layout.addWidget(self._files_section())
        layout.addWidget(self._columns_section())
        layout.addWidget(self._details_section())
        layout.addStretch(1)
        self.hide_actions()
        self.show_sections(visible=False)
        self.setWidget(body)
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._connect()

    # ---------- layout ----------

    def _title_row(self) -> QWidget:
        self.title = QLabel()
        self.title.setWordWrap(True)
        self.title.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        font = self.title.font()
        font.setBold(True)
        font.setPointSizeF(font.pointSizeF() * 1.15)
        self.title.setFont(font)
        # The buttons sit next to the name of the open node, so they read as
        # actions on it, not on the registry.
        self.title_row = QWidget()
        title_layout = QHBoxLayout(self.title_row)
        title_layout.setContentsMargins(0, 0, 0, 0)
        title_layout.setSpacing(4)
        title_layout.addWidget(self.title, 1)
        self.favorite = QToolButton()
        self.favorite.setAutoRaise(True)
        self.favorite.hide()
        title_layout.addWidget(self.favorite, 0, Qt.AlignmentFlag.AlignTop)
        self.zoom = QToolButton()
        # Translators: a button that zooms the map to the dataset's extent.
        self.zoom.setText(_("Zoom to"))
        self.zoom.setIcon(theme_icon("mActionZoomToLayer"))
        self.zoom.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.zoom.setAutoRaise(True)
        self.zoom.setToolTip(_("Zoom the map to the extent of this dataset"))
        title_layout.addWidget(self.zoom, 0, Qt.AlignmentFlag.AlignTop)
        # Hidden until the window can build the browser link of a node.
        self.open_browser = QToolButton()
        self.open_browser.setText(open_label())
        self.open_browser.setAutoRaise(True)
        self.open_browser.hide()
        title_layout.addWidget(self.open_browser, 0, Qt.AlignmentFlag.AlignTop)
        return self.title_row

    def _about_section(self) -> QgsCollapsibleGroupBox:
        # Translators: the title of the section that describes the dataset.
        self.about_box, about = section(_("About"), "about")
        self.hero = HeroView(self._world)
        about.addWidget(self.hero)
        self.description = _label(Qt.TextFormat.MarkdownText)
        about.addWidget(self.description)
        return self.about_box

    def _scope_row(self, iface: Any) -> QWidget:
        self.scope_row = QWidget()
        scope_layout = QVBoxLayout(self.scope_row)
        scope_layout.setContentsMargins(0, 0, 0, 0)
        scope_layout.setSpacing(4)
        scope_label = QLabel(_("Area of interest"))
        scope_label.setToolTip(
            _(
                "GeoParquet loads, mosaics, and downloads read only the data in this area. "
                "A mosaic shows only the pixels inside it."
            )
        )
        scope_layout.addWidget(scope_label)
        self.scope_picker = ScopePicker(iface)
        scope_layout.addWidget(self.scope_picker)
        self.scope_hint = QLabel()
        self.scope_hint.setWordWrap(True)
        scope_layout.addWidget(self.scope_hint)
        return self.scope_row

    def _dates_row(self) -> QWidget:
        self.dates_row = QWidget()
        row = QHBoxLayout(self.dates_row)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        label = QLabel(_("Item dates"))
        tip = _(
            "The item list, Add as one layer, and downloads keep only the items "
            "from these years. Collection search uses the same years."
        )
        label.setToolTip(tip)
        self.item_dates = DatesButton(self)
        row.addWidget(label)
        row.addWidget(self.item_dates)
        row.addStretch(1)
        self.dates_row.hide()
        return self.dates_row

    def _add_section(self, iface: Any) -> QgsCollapsibleGroupBox:
        # Every action in this section reads only the data in the area, so
        # the area comes first.
        self.add_box, section_layout = section(_("Add to map"), "add")
        # A tab bar over two pages, not a QTabWidget: a hidden page takes no
        # height, so each tab is as tall as its own content.
        self.add_tabs = QTabBar()
        self.add_tabs.setDocumentMode(True)
        self.add_tabs.setExpanding(False)
        load_tab = QWidget()
        self.load_tab = load_tab
        add = QVBoxLayout(load_tab)
        add.setContentsMargins(0, 6, 0, 0)
        add.setSpacing(8)
        add.addWidget(self._scope_row(iface))
        add.addWidget(self._dates_row())
        actions = QHBoxLayout()
        actions.setSpacing(6)
        self.view_button = _button(_("View on map"), "mActionAddLayer")
        accent(self.view_button)
        self.load_button = _button(_("Load full data"), "mActionAddOgrLayer")
        self.mosaic_button = _button(_("Add as one layer"), "mActionAddRasterLayer")
        self.mosaic_button.setToolTip(
            _("Add the COG files in the area as one raster layer, clipped to the area")
        )
        accent(self.mosaic_button)
        # Translators: a button that asks where to download the files.
        download_label = _("Download…")
        self.download_all = QAction(theme_icon("mActionFileSave"), download_label, self)
        self.download_area = QToolButton()
        self.download_area.setDefaultAction(self.download_all)
        self.download_area.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.view_gdal, self.copy_view_gdal = _gdal_menu(self)
        self.load_gdal, self.copy_load_gdal = _gdal_menu(self)
        self.mosaic_gdal, self.copy_mosaic_gdal = _gdal_menu(self)
        for widget in (
            self.view_button,
            self.view_gdal,
            self.load_button,
            self.load_gdal,
            self.mosaic_button,
            self.mosaic_gdal,
        ):
            actions.addWidget(widget)
        actions.addWidget(self.download_area)
        actions.addStretch(1)
        add.addLayout(actions)
        add.addWidget(self._preview_note())
        add.addWidget(self._query_line())
        self.tile_styles = QLabel()
        self.tile_styles.setWordWrap(True)
        add.addWidget(self.tile_styles)
        add.addStretch(1)
        self.sql_tab = SqlTab()
        self.sql_tab.hide()
        # Translators: the tab with the area of interest and the buttons that add the data.
        self.add_tabs.addTab(_("Load"))
        self.add_tabs.addTab(_("SQL"))
        self.add_tabs.setTabToolTip(0, _("Add the data to the map, or download it."))
        self.add_tabs.setTabToolTip(1, _("View the DuckDB query used to load the layer."))
        section_layout.setSpacing(0)
        section_layout.addWidget(self.add_tabs)
        section_layout.addWidget(load_tab)
        section_layout.addWidget(self.sql_tab)
        return self.add_box

    def _preview_note(self) -> QLabel:
        """Return the note that View on map picks the preview or full detail by zoom."""
        self.preview_note = QLabel(
            _(
                "Zoomed out, View on map shows a quick preview of the whole dataset. "
                "Zoomed in, it shows full detail for the area on screen."
            )
        )
        self.preview_note.setWordWrap(True)
        self.preview_note.setToolTip(
            _(
                "The preview is one small file for the whole dataset. It loads fast, but it "
                "looks blurry up close. Full detail reads only the files in the area on screen."
            )
        )
        self.preview_note.hide()
        return self.preview_note

    def _query_line(self) -> QLabel:
        """Return the line that says what the SQL tab changes, with a Clear link at its end."""
        self.query_line = QLabel()
        self.query_line.setWordWrap(True)
        self.query_line.setTextFormat(Qt.TextFormat.RichText)
        self.query_line.setToolTip(_("Remove all row and column selections."))
        self.query_line.hide()
        return self.query_line

    def _files_section(self) -> QgsCollapsibleGroupBox:
        # The buttons in "Add to map" cover most needs. The list of every file
        # starts closed. A new setting name lets the closed start reach users
        # who opened the section before.
        self.files_box, files = section(_("All files"), "all_files", collapsed=True)
        self.items_filter = QCheckBox(_("Only items in the area of interest"))
        self.items_filter.hide()
        files.addWidget(self.items_filter)
        # Names the filter and the count of all items, so a short list does
        # not read as a small collection.
        self.items_line = QLabel()
        self.items_line.setWordWrap(True)
        self.items_line.setTextFormat(Qt.TextFormat.RichText)
        self.items_line.hide()
        files.addWidget(self.items_line)
        self.assets = QTreeWidget()
        self.assets.setHeaderHidden(True)
        self.assets.setRootIsDecorated(False)
        self.assets.setUniformRowHeights(True)
        self.assets.setFrameShape(QFrame.Shape.NoFrame)
        self.assets.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.assets.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.assets.setItemDelegate(AssetDelegate(self.assets))
        self.assets.setToolTip(_("Select files, then add them to the map or download them"))
        files.addWidget(self.assets)
        self.no_assets = QLabel()
        self.no_assets.setWordWrap(True)
        files.addWidget(self.no_assets)
        # These buttons act on the selected rows alone, whatever the area.
        file_actions = QHBoxLayout()
        file_actions.setSpacing(6)
        self.add = _button(_("Add selected"), "mActionAddLayer")
        self.add.setToolTip(_("Add the selected files to the map, whole"))
        self.download_selected = QAction(
            theme_icon("mActionFileSave"),
            _("Download selected…"),
            self,
        )
        self.download_files = QToolButton()
        self.download_files.setDefaultAction(self.download_selected)
        self.download_files.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        file_actions.addWidget(self.add)
        file_actions.addWidget(self.download_files)
        file_actions.addStretch(1)
        files.addLayout(file_actions)
        return self.files_box

    def _columns_section(self) -> QgsCollapsibleGroupBox:
        # Translators: the title of the section that lists the columns of a table.
        self.columns_box, columns = section(_("Columns"), "columns")
        self.columns = _label(Qt.TextFormat.RichText)
        self.columns.setToolTip(_("The columns that the publisher lists for this data"))
        columns.addWidget(self.columns)
        self.columns_box.hide()
        return self.columns_box

    def _details_section(self) -> QgsCollapsibleGroupBox:
        self.details_box, details = section(_("Details"), "details")
        self.facts = _label(Qt.TextFormat.RichText)
        details.addWidget(self.facts)
        # Hidden for a catalog, which is not one dataset.
        self.cite = QToolButton()
        self.cite.setText(_("Copy citation"))
        self.cite.setIcon(theme_icon("mActionEditCopy"))
        self.cite.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.cite.setAutoRaise(True)
        self.cite.setToolTip(
            _("Copy the publisher, year, title, and link of this dataset as text, to cite it")
        )
        self.cite.hide()
        # Hidden for a catalog without a registry ID, which the form needs.
        self.report = QToolButton()
        # Translators: {arrow} is an arrow that marks a link that leaves QGIS.
        self.report.setText(_("Report a problem {arrow}").format(arrow=EXTERNAL))
        self.report.setIcon(theme_icon("mIconWarning"))
        self.report.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.report.setAutoRaise(True)
        self.report.setToolTip(
            _("Tell the publisher about wrong or broken data in this dataset, on GitHub")
        )
        self.report.hide()
        links = QHBoxLayout()
        links.setSpacing(6)
        links.addWidget(self.cite)
        links.addWidget(self.report)
        links.addStretch(1)
        details.addLayout(links)
        return self.details_box

    def _connect(self) -> None:
        self.assets.itemSelectionChanged.connect(self.state_changed)
        self.assets.itemClicked.connect(self._asset_clicked)
        self.scope_picker.changed.connect(self.state_changed)
        self.scope_picker.changed.connect(self._scope_changed)
        self.items_filter.toggled.connect(self._items_changed)
        self.items_line.linkActivated.connect(lambda _link: self.items_filter.setChecked(False))
        self.files_box.collapsedStateChanged.connect(self._files_opened)
        self._items_timer.timeout.connect(self._items_changed)
        self.query_line.linkActivated.connect(lambda _link: self.sql_tab.clear())
        self.sql_tab.changed.connect(self._show_query)
        self.sql_tab.changed.connect(self.state_changed)
        self.scope_picker.changed.connect(self.sql_tab.scope_changed)
        self.add_tabs.currentChanged.connect(self._tab_changed)
        self.favorite.clicked.connect(self.favorite_clicked)
        self.item_dates.changed.connect(self.dates_changed)
        project = QgsProject.instance()
        project.layersAdded.connect(self.mark_on_map)
        project.layersRemoved.connect(self.mark_on_map)

    def release(self) -> None:
        """Stop following the project and the map. Call before the panel is deleted."""
        self._stop_items()
        project = QgsProject.instance()
        with contextlib.suppress(TypeError):
            project.layersAdded.disconnect(self.mark_on_map)
        with contextlib.suppress(TypeError):
            project.layersRemoved.disconnect(self.mark_on_map)
        self.scope_picker.release()

    def _muted(self) -> str:
        return muted(self.palette()).name()

    def _actions(self) -> tuple[QWidget, ...]:
        """Return the parts of "Add to map" that show only when they fit the document."""
        return (
            self.view_button,
            self.load_button,
            self.mosaic_button,
            self.tile_styles,
            self.preview_note,
            self.scope_row,
            self.view_gdal,
            self.load_gdal,
            self.mosaic_gdal,
            self.dates_row,
        )

    # ---------- what shows ----------

    def show_favorite(self, *, visible: bool, starred: bool) -> None:
        """Show the star of a collection, filled when it is a favorite."""
        self.favorite.setVisible(visible)
        self.favorite.setText("\u2605" if starred else "\u2606")
        self.favorite.setToolTip(
            _("Remove this collection from Favorites")
            if starred
            else _("Add this collection to Favorites")
        )

    def set_dates(self, dates: DateRange | None) -> None:
        """Keep only the item rows from ``dates``. The window shows the document again."""
        self._dates = dates
        self.item_dates.set_dates(dates)

    def show_sections(self, *, visible: bool) -> None:
        """Show the title and sections, or the hint when no node is chosen."""
        self.empty.setVisible(not visible)
        for widget in (self.title_row, self.about_box, self.files_box, self.details_box):
            widget.setVisible(visible)
        self.columns_box.setVisible(visible and bool(self.columns.text()))
        self.add_box.setVisible(visible and not all(part.isHidden() for part in self._actions()))

    def hide_actions(self) -> None:
        """Hide the primary buttons, the style note, and the scope picker."""
        for widget in self._actions():
            widget.hide()

    def show_browser_link(self, link: str | None) -> None:
        """Show the browser button for ``link``, or hide it when ``link`` is None."""
        self.open_browser.setVisible(link is not None)
        tip = _("See every file and all metadata of this dataset")
        self.open_browser.setToolTip(f"{tip}\n{link}")

    def show_reading(self, title: str, link: str | None) -> None:
        """Show ``title`` while its document is read. Call when the window has no document."""
        self._targets = Targets(None, None)
        self._probing = False
        self.show_browser_link(link)
        self.report.hide()
        self.cite.hide()
        self._shown += 1
        self._stop_items()
        self.items_filter.hide()
        self.items_line.hide()
        self.title.setText(title)
        self.description.setText(_("Reading…"))
        self.facts.clear()
        self.columns.clear()
        self.favorite.hide()
        self.assets.clear()
        self.fit_assets()
        self.hero.show_extent(None)
        self.hero.hide()
        self.show_sections(visible=True)

    def show_failure(self, title: str, href: str, error: BaseException | None) -> None:
        """Say that the document at ``href`` could not be read."""
        self.title.setText(title)
        self.description.setTextFormat(Qt.TextFormat.PlainText)
        self.description.setText(_("Could not read {url}: {error}").format(url=href, error=error))
        self.description.setTextFormat(Qt.TextFormat.MarkdownText)

    def _show_about(self, document: Document, catalog: CatalogEntry | None) -> None:
        bbox = document_extent(document, catalog)
        self.hero.show_extent(bbox)
        self.hero.setVisible(bbox is not None)
        thumb = document.thumbnail
        if thumb is not None:

            def show(picture: Picture | None) -> None:
                if self._shows(document) and picture is not None:
                    self.hero.set_picture(picture)
                    self.hero.show()

            self._images.request(thumb.href, show)
        self.title.setText(document.title)
        self.description.setText(document.description)
        self.description.setVisible(bool(document.description))

    def show_document(
        self,
        document: Document,
        catalog: CatalogEntry | None,
        link: str | None,
        *,
        probing: bool = False,
    ) -> None:
        """Show ``document``, the window's open document, with its files and actions.

        ``catalog`` is the open publisher, and ``link`` is the browser page.
        ``probing`` keeps "Load full data" off while the window reads the
        kind of a GeoParquet file.
        """
        self._shown += 1
        self._probing = probing
        self._show_about(document, catalog)
        self.columns.setText(
            columns_html(document.columns, self._muted()) if document.columns else ""
        )
        publisher = catalog.title if catalog is not None else None
        size = document_size(document, catalog)
        self.facts.setText(facts_html(document, publisher, size, self._muted(), link))
        self.show_browser_link(link)
        self.report.setVisible(catalog is not None and catalog.registered)
        self.cite.setVisible(document.kind != "catalog")
        self.download_all.setToolTip(
            _("Download the files of {title} in the area").format(title=document.title)
        )
        # Only the files QGIS can open show, and an archive that is a link
        # and an asset shows once.
        loadable = document.loadable()
        self.assets.clear()
        for item in loadable:
            row = QTreeWidgetItem([item.title])
            row.setData(0, ROLE, item)
            row.setData(0, BADGE_ROLE, _badge(item))
            self.assets.addTopLevelItem(row)
        self.mark_on_map()
        self.fit_assets()
        self._show_actions(document, loadable)
        if document.href != self._items_href:
            # A new document starts the filter from the chosen area.
            self._items_href = document.href
            self._choice = self.scope_picker.choice()
            with QSignalBlocker(self.items_filter):
                self.items_filter.setChecked(self._choice != EVERYTHING)
        # The item rows let the user pick single files. "Add as one layer" in
        # "Add to map" covers every file in the area.
        self._list_items(document)
        self.show_sections(visible=True)

    def apply_kinds(self, document: Document, *, probing: bool) -> None:
        """Show the GeoParquet kinds that ``document`` now marks, and pick the buttons' files again.

        ``document`` is the open document. An index of items leaves the file
        rows. The other rows, their selection, and the SQL tab keep their state.
        """
        self._probing = probing
        loadable = document.loadable()
        by_href = {item.href: item for item in loadable if item.asset is not None}
        for i in reversed(range(self.assets.topLevelItemCount())):
            row = self.assets.topLevelItem(i)
            old = row.data(0, ROLE)
            if row.data(0, ITEM_ROW_ROLE) or not isinstance(old, Loadable) or old.asset is None:
                continue
            new = by_href.get(old.href)
            if new is not None:
                row.setData(0, ROLE, new)
                row.setData(0, BADGE_ROLE, _badge(new))
            elif old.format == "parquet":
                self.assets.takeTopLevelItem(i)
        self._show_buttons(document, loadable)
        self._show_query()
        self.scope_row.setVisible(
            has_parquet(loadable) or bool(document.children) or has_item_files(document)
        )
        self.dates_row.setVisible(has_item_files(document))
        if mirror_hrefs(document) != self._items_sources:
            # A file that turned out to be an index of items changes the list.
            self._list_items(document)

    def _show_buttons(self, document: Document, loadable: tuple[Loadable, ...]) -> None:
        """Pick the files of "View on map" and "Load full data", and show the buttons that fit."""
        self._targets = pick_targets(loadable, duckdb_ok=parquet_query.duckdb_status()[0])
        view, load = self._targets
        self.view_button.setVisible(view is not None)
        if view is not None:
            self.view_button.setToolTip(button_tip(view, view=True, document=document))
        self.preview_note.setStyleSheet(f"color: {self._muted()};")
        self.preview_note.setVisible(uses_preview(document, view))
        self.load_button.setVisible(load is not None)
        self.mosaic_button.setVisible(has_item_files(document))
        self.view_gdal.setVisible(view is not None and view.format == "cog")
        parquet = load is not None and load.format == "parquet"
        self.load_gdal.setVisible(load is not None and not parquet)
        self.mosaic_gdal.setVisible(has_item_files(document))

    def _show_actions(self, document: Document, loadable: tuple[Loadable, ...]) -> None:
        """Show the primary buttons, the style note, and the scope picker that fit the document."""
        self._show_buttons(document, loadable)
        self.sql_tab.show_document(document)
        self._show_sql_tab()
        self._show_query()

        styles = len(document.styles)
        self.tile_styles.setText(
            count(
                "The publisher made {n} style for these vector tiles. "
                "After you add the tiles, switch styles from the layer's Styles menu.",
                "The publisher made {n} styles for these vector tiles. "
                "After you add the tiles, switch styles from the layer's Styles menu.",
                styles,
            )
        )
        self.tile_styles.setStyleSheet(f"color: {self._muted()};")
        self.tile_styles.setVisible(bool(styles and archive_urls(document)))
        # The scope limits GeoParquet reads, mosaics, and the walk of a download.
        self.scope_row.setVisible(
            has_parquet(loadable) or bool(document.children) or has_item_files(document)
        )
        self.dates_row.setVisible(has_item_files(document))

    # ---------- rows and columns ----------

    def query_for(self, asset: Asset) -> Query:
        """Return the query for a load of ``asset``. Another file than the SQL tab's gets the default."""
        return self.sql_tab.query_for(asset)

    def load_asset(self) -> Asset | None:
        """Return the file that Load data adds: the SQL tab's file when it has a choice."""
        chosen = self.sql_tab.asset()
        if chosen is not None and not self.sql_tab.query().is_default:
            return chosen
        load = self._targets.load
        return load.asset if load is not None else None

    def _show_sql_tab(self) -> None:
        """Show the SQL tab only for a document with GeoParquet, and the tab bar only with two tabs."""
        shown = self.sql_tab.has_files()
        self.add_tabs.setVisible(shown)
        if not shown:
            self.add_tabs.setCurrentIndex(0)

    def _tab_changed(self, index: int) -> None:
        self.load_tab.setVisible(index == 0)
        self.sql_tab.setVisible(index == 1)
        if index == 1:
            self.sql_tab.opened()

    def _query_text(self, query: Query) -> str:
        return load_text(query, self.sql_tab.plan())

    def _show_query(self) -> None:
        """Show the line that says what the SQL tab changes, and name the load button after it."""
        query = self.sql_tab.query()
        active = not query.is_default
        self.query_line.setVisible(active)
        clear_label = html.escape(_("Clear"))
        clear = f'<a href="clear">{clear_label}</a>'
        self.query_line.setText(f"{html.escape(self._query_text(query))} {clear}" if active else "")
        load = self._targets.load
        if load is None:
            return
        # A table has no geometry, so it loads whole and says so.
        if is_table(load):
            label = _("Load table")
        else:
            label = _("Load data") if active else _("Load full data")
        self.load_button.setText(label)
        if self._probing:
            self.load_button.setToolTip(_("Checking which file holds the geometry…"))
            return
        tip = button_tip(load, view=False, document=self._current())
        self.load_button.setToolTip(f"{tip}\n{self._query_text(query)}" if active else tip)

    # ---------- item files ----------

    def _add_item_rows(self, document: Document, nodes: tuple[Node, ...]) -> None:
        """Add one page of item rows, and a row that lists the rest.

        Each row shows the data file of its item after the item is read.
        """
        page = widgets.NODE_PAGE
        for node in nodes[:page]:
            row = QTreeWidgetItem([node.title])
            row.setData(0, ROLE, node)
            row.setData(0, ITEM_ROW_ROLE, True)
            row.setToolTip(0, _("Reading…"))
            self.assets.addTopLevelItem(row)
            self._documents.open(node.href, self._item_read(document, row), quiet=True)
        self._add_more(nodes[page:])
        self.fit_assets()

    def _add_listed_rows(self, listed: tuple[ListedItem, ...]) -> None:
        """Add one page of the items that a search found, and a row that lists the rest."""
        page = widgets.NODE_PAGE
        for entry in listed[:page]:
            row = QTreeWidgetItem([row_text(entry)])
            row.setData(0, ROLE, entry.file)
            row.setData(0, BADGE_ROLE, _badge(entry.file))
            row.setData(0, ITEM_ROW_ROLE, entry.document or True)
            self.assets.addTopLevelItem(row)
        self._add_more(listed[page:])
        self.mark_on_map()
        self.fit_assets()

    def _add_more(self, rest: tuple[object, ...]) -> None:
        """Add the row that lists the next page of ``rest``, when ``rest`` holds any."""
        if not rest:
            return
        more = More(rest)
        row = QTreeWidgetItem([more.label(widgets.NODE_PAGE, "item")])
        row.setData(0, ROLE, more)
        row.setData(0, ITEM_ROW_ROLE, True)
        row.setForeground(0, QBrush(ACCENT))
        # The row is a button, so a selection skips it.
        row.setFlags(Qt.ItemFlag.ItemIsEnabled)
        self.assets.addTopLevelItem(row)

    def _item_read(
        self, document: Document, row: QTreeWidgetItem
    ) -> Callable[[object, BaseException | None], None]:
        """Return a callback that shows the data file of a read item in ``row``."""
        shown = self._shown

        def opened(item: object, _error: BaseException | None) -> None:
            if not self._shows(document) or shown != self._shown:
                return
            read = in_collection(item, document) if isinstance(item, Document) else None
            found = item_file(read) if read is not None else None
            outside = read is not None and not in_range(read.start, read.end, self._dates)
            if found is None or found.asset is None or outside:
                # The item has no file to add, or it cannot be read.
                index = self.assets.indexOfTopLevelItem(row)
                if index >= 0:
                    self.assets.takeTopLevelItem(index)
            else:
                row.setData(0, ROLE, found)
                row.setData(0, BADGE_ROLE, _badge(found))
                row.setData(0, ITEM_ROW_ROLE, read)
            self.mark_on_map()
            self.fit_assets()
            self.state_changed.emit()

        return opened

    def _asset_clicked(self, row: QTreeWidgetItem | None, _column: int = 0) -> None:
        """List the next page of item files when the user clicks the "Show more" row."""
        document = self._current()
        if row is None or document is None or not isinstance(more := row.data(0, ROLE), More):
            return
        self.assets.takeTopLevelItem(self.assets.indexOfTopLevelItem(row))
        if more.rest and isinstance(more.rest[0], ListedItem):
            self._add_listed_rows(more.rest)
        else:
            self._add_item_rows(document, more.rest)

    def _shows(self, document: Document) -> bool:
        """Return whether the panel shows ``document``, or a copy of it with new GeoParquet kinds."""
        current = self._current()
        return current is not None and current.href == document.href

    def mark_on_map(self, *_args: object) -> None:
        """Mark the file rows that a layer in the project already reads."""
        urls, sources = on_map()
        for i in range(self.assets.topLevelItemCount()):
            row = self.assets.topLevelItem(i)
            item = row.data(0, ROLE)
            if not isinstance(item, Loadable):
                continue
            mapped = is_on_map(item, urls, sources)
            row.setData(0, ON_MAP_ROLE, mapped)
            row.setToolTip(0, loadable_tip(item, on_map=mapped))

    def fit_assets(self) -> None:
        """Size the file list to its rows, so the details panel scrolls instead."""
        rows = self.assets.topLevelItemCount()
        self.assets.setVisible(rows > 0)
        document = self._current()
        # The line over the item rows counts the items. A count of the rows
        # in the title would read as the size of the collection.
        counted = rows and (document is None or not has_item_files(document))
        self.files_box.setTitle(
            _("All files ({count})").format(count=number(rows)) if counted else _("All files")
        )
        if rows:
            height = sum(self.assets.sizeHintForRow(i) for i in range(rows))
            self.assets.setFixedHeight(height + 2 * self.assets.frameWidth() + 2)
        text = files_hint(document, rows)
        if text:
            self.no_assets.setText(text)
            self.no_assets.setStyleSheet(f"color: {self._muted()};")
            self.no_assets.show()
        else:
            self.no_assets.hide()
        if document is None:
            self.hide_actions()

    # ---------- the item list ----------

    def _stop_items(self) -> None:
        """Stop the running search for items, so that its answer does nothing."""
        self._items_search += 1
        self._items_timer.stop()
        self._items_waiting = False
        task, self._items_task = self._items_task, None
        if task is not None:
            with contextlib.suppress(RuntimeError):
                task.cancel()

    def _take_item_rows(self) -> None:
        """Remove the item rows, and keep the rows of the document's own files."""
        for i in reversed(range(self.assets.topLevelItemCount())):
            if self.assets.topLevelItem(i).data(0, ITEM_ROW_ROLE):
                self.assets.takeTopLevelItem(i)

    def _area_filter(self) -> tuple[Scope, str | None]:
        """Return the area that the item list keeps and its name, or Everything and None."""
        if not self.items_filter.isChecked() or self.scope_row.isHidden():
            return Everything(), None
        try:
            scope = self.scope_picker.scope()
        except ScopeError:
            return Everything(), None
        return scope, self.scope_picker.area_name()

    def _sync_items_filter(self) -> None:
        """Turn on the item filter when an area is chosen, and name the area in its tooltip."""
        area = self.scope_picker.area_name() if self.scope_picker.problem() is None else None
        self.items_filter.setEnabled(area is not None)
        if area is None:
            tip = _("Choose an area of interest above to keep only the items in it.")
        else:
            tip = _("Show only the items whose extent overlaps {area}.").format(area=area)
        self.items_filter.setToolTip(tip)

    def _list_items(self, document: Document) -> None:
        """List the items of ``document``: a page of item documents, or the answer of a search.

        A search runs when a filter is on or an index lists the items. It
        waits until "All files" is open.
        """
        self._stop_items()
        self._take_item_rows()
        self._items_sources = mirror_hrefs(document)
        listed = has_item_files(document)
        self.items_filter.setVisible(listed)
        self.items_line.setVisible(listed)
        self._sync_items_filter()
        if not listed:
            self.fit_assets()
            return
        scope, area = self._area_filter()
        dates = self._dates if self._dates is not None and self._dates.active else None
        years = (dates.label() or _("the chosen dates")) if dates is not None else None
        # Without DuckDB, a mirror cannot list the items, so a flat collection pages its children.
        paged = mirror_href(document) is None or (
            only_items(document) and not parquet_query.duckdb_status()[0]
        )
        if area is None and dates is None and paged:
            # Each row reads its item document when it shows.
            total = len(document.children)
            self.items_line.setText(html.escape(heading(ItemList((), total, total), None, None)))
            self._add_item_rows(document, document.children)
            return
        if self.files_box.isCollapsed():
            self._items_waiting = True
            self.items_line.clear()
            self.fit_assets()
            return
        self._search_items(document, Wanted(scope, dates), area, years)

    def _search_items(
        self, document: Document, wanted: Wanted, area: str | None, years: str | None
    ) -> None:
        """Find the ``wanted`` items of ``document`` in a background task, then list them."""
        self._items_search += 1
        search = self._items_search
        finding = (
            _("Finding the items…")
            if area is None
            else _("Finding the items in {area}…").format(area=area)
        )
        self.items_line.setText(html.escape(finding))
        self.fit_assets()

        def work(task: QgsTask) -> object:
            executor = QtExecutor(WALK_WORKERS)
            try:
                return find_items(document, wanted, fetch_document, executor, task.isCanceled)
            finally:
                executor.shutdown(cancel_futures=True)

        def done(result: object, error: BaseException | None) -> None:
            if search != self._items_search or not self._shows(document):
                return
            self._items_task = None
            if not isinstance(result, ItemList):
                failed = _("Could not list the items: {error}").format(error=error)
                self.items_line.setText(html.escape(failed))
                return
            text = html.escape(heading(result, area, years))
            if area is not None:
                show_all = html.escape(_("Show all"))
                text = f'{text} \u00b7 <a href="all">{show_all}</a>'  # i18n: skip - HTML
            self.items_line.setText(text)
            self._add_listed_rows(result.items)
            self.state_changed.emit()

        title = _("List the items of {title}").format(title=document.title)
        self._items_task = run_task(title, work, done, hidden=True)

    def _scope_changed(self) -> None:
        """Turn the item filter on when the user picks an area, and list the items again.

        "Everything" turns the filter off. A move of the map extent lists the items again.
        """
        choice = self.scope_picker.choice()
        if choice != self._choice:
            self._choice = choice
            with QSignalBlocker(self.items_filter):
                self.items_filter.setChecked(choice != EVERYTHING)
            self._items_timer.start()
        elif self.items_filter.isChecked():
            self._items_timer.start()
        self._sync_items_filter()

    def _items_changed(self, *_args: object) -> None:
        """List the items of the open document again, after a change to the filter."""
        document = self._current()
        if document is not None and has_item_files(document):
            self._list_items(document)

    def _files_opened(self, collapsed: bool) -> None:  # noqa: FBT001 - the signal's argument
        """Start the search that waits for "All files" to open."""
        if not collapsed and self._items_waiting:
            self._items_changed()

    # ---------- choices ----------

    @property
    def targets(self) -> Targets:
        """Return the files that "View on map" and "Load full data" add."""
        return self._targets

    def selected(self) -> tuple[list[str], list[Asset]]:
        """Return the selected PMTiles URLs and the selected assets."""
        tiles: list[str] = []
        assets: list[Asset] = []
        for row in self.assets.selectedItems():
            value = row.data(0, ROLE)
            if not isinstance(value, Loadable):
                continue
            if value.format == "pmtiles":
                tiles.append(value.href)
            elif value.asset is not None:
                assets.append(value.asset)
        return tiles, assets

    def selected_tiles(self) -> tuple[Asset, ...]:
        """Return the assets of the selected PMTiles files, which name their items."""
        values = [row.data(0, ROLE) for row in self.assets.selectedItems()]
        return tuple(
            value.asset
            for value in values
            if isinstance(value, Loadable) and value.format == "pmtiles" and value.asset is not None
        )

    def selected_items(self) -> dict[str, Document]:
        """Return the item of each selected item row, by the URL of its file."""
        found = {}
        for row in self.assets.selectedItems():
            value, item = row.data(0, ROLE), row.data(0, ITEM_ROW_ROLE)
            if isinstance(value, Loadable) and isinstance(item, Document):
                found[value.href] = item
        return found

    def scope(self) -> Scope:
        """Return the chosen scope, or Everything when the picker is hidden.

        Raises:
            ScopeError: The choice is not complete.
        """
        if self.scope_row.isHidden():
            return Everything()
        return self.scope_picker.scope()

    def sync_buttons(self, document: Document | None, *, zoomable: bool, busy: bool) -> None:
        """Enable the buttons that can act on ``document`` now.

        ``zoomable`` says whether the document has an extent, and ``busy``
        whether a long task runs.
        """
        tiles, assets = self.selected()
        self.zoom.setEnabled(zoomable)
        problem = None if self.scope_row.isHidden() else self.scope_picker.problem()
        self.scope_hint.setText(problem or "")
        self.scope_hint.setStyleSheet(f"color: {self._muted()};")
        self.scope_hint.setVisible(problem is not None)
        # "Load full data" waits while the window reads which file has geometry.
        targets = self._targets._replace(load=None) if self._probing else self._targets
        state = button_state(
            document,
            targets,
            selected=bool(tiles or assets),
            ready=problem is None,
            busy=busy,
        )
        self.add.setEnabled(state.add)
        self.view_button.setEnabled(state.view)
        # A filter or SQL with an error stops the load until the user fixes or clears it.
        self.load_button.setEnabled(state.load and self.sql_tab.problem() is None)
        self.mosaic_button.setEnabled(state.mosaic)
        self.load_gdal.setEnabled(state.load)
        self.mosaic_gdal.setEnabled(state.mosaic)
        self.download_selected.setEnabled(state.download_selected)
        self.download_all.setEnabled(state.download_all)
