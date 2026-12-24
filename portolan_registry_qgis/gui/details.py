"""The page of one dataset: its overview, its columns, its files, and the bar that adds it.

The window enables the actions. ``state_changed`` asks it to decide again.
"""

from __future__ import annotations

import contextlib
import html
from typing import TYPE_CHECKING, Any

from qgis.core import QgsProject
from qgis.PyQt.QtCore import QDate, QLocale, QSignalBlocker, Qt, QTimer, pyqtSignal
from qgis.PyQt.QtGui import QGuiApplication, QPalette, QTextDocument
from qgis.PyQt.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QFrame,
    QGridLayout,
    QLabel,
    QScrollArea,
    QStackedWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from portolan_registry_qgis.core import parquet_query
from portolan_registry_qgis.core.dates import in_range, parse_datetime, years_label
from portolan_registry_qgis.core.download import WALK_WORKERS
from portolan_registry_qgis.core.facts import document_extent, document_size, fact_rows
from portolan_registry_qgis.core.format import human_size, license_name, makers_label
from portolan_registry_qgis.core.i18n import _, count, number
from portolan_registry_qgis.core.items import (
    ItemList,
    ListedItem,
    count_text,
    limit_note,
    row_detail,
)
from portolan_registry_qgis.core.loadable import (
    Targets,
    button_state,
    button_tip,
    files_hint,
    format_name,
    has_item_files,
    in_collection,
    is_on_map,
    is_table,
    item_file,
    loadable_tip,
    main_action,
    only_items,
    pick_targets,
)
from portolan_registry_qgis.core.mirror import mirror_href, mirror_hrefs, period_label
from portolan_registry_qgis.core.query import Query, load_text
from portolan_registry_qgis.core.scope import Everything, Scope, Wanted
from portolan_registry_qgis.core.stac import Asset, Column, Document, Loadable, Node
from portolan_registry_qgis.gui import style, widgets
from portolan_registry_qgis.gui.actions import ActionBar
from portolan_registry_qgis.gui.controls import (
    Elide,
    Pane,
    Segments,
    hbox,
    push,
    quiet,
    scaled,
    tool,
)
from portolan_registry_qgis.gui.pictures import muted
from portolan_registry_qgis.gui.scope import EVERYTHING, MAP_VIEW, ScopeError
from portolan_registry_qgis.gui.sql_tab import QueryWindow
from portolan_registry_qgis.gui.widgets import (
    DETAIL_ROLE,
    ITEM_ROW_ROLE,
    ON_MAP_ROLE,
    ROLE,
    AssetDelegate,
    HeroView,
    More,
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

# The item list searches again this long after the area last changed.
ITEMS_DELAY_MS = 400
# The pages of a dataset.
OVERVIEW = "overview"
COLUMNS = "columns"
FILES = "files"
_PAGES = (OVERVIEW, COLUMNS, FILES)
# A description shows this many lines until the user asks for more.
DESCRIPTION_LINES = 3


def _label(text_format: Qt.TextFormat) -> QLabel:
    """Return a label that wraps its text and opens its links in the browser."""
    label = QLabel()
    label.setWordWrap(True)
    label.setTextFormat(text_format)
    label.setOpenExternalLinks(True)
    label.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
    return label


def _detail(item: Loadable) -> tuple[str, str]:
    """Return the second line of a file row and its size."""
    return format_name(item), human_size(item.asset.size) if item.asset is not None else ""


def _day(value: str | None) -> str:
    """Return the date of an ISO time as the locale writes it, or an empty text."""
    when = parse_datetime(value)
    if when is None:
        return ""
    return str(QLocale().toString(QDate(when.year, when.month, when.day), "d MMM yyyy"))


class RuledTable(QLabel):
    """Rich text rows under hairlines. Links open in the web browser."""

    def __init__(self) -> None:
        super().__init__()
        self.setWordWrap(True)
        self.setTextFormat(Qt.TextFormat.RichText)
        self.setOpenExternalLinks(True)
        self.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)

    def _show(self, rows: list[str]) -> None:
        body = "".join(rows)
        self.setText(
            f'<table width="100%" cellspacing="0" cellpadding="0">{body}</table>'  # i18n: skip - HTML
            if rows
            else ""
        )

    def show_facts(self, facts: list[tuple[str, str]]) -> None:
        """Show each fact as a label and an HTML value."""
        dim = muted(style.theme()).name()
        line, link = style.hairline(style.theme()).name(), style.link(style.theme()).name()
        cell = f"border-top: 1px solid {line}; padding-top: 7px; padding-bottom: 7px;"  # i18n: skip - CSS
        rows = []
        for label, value in facts:
            look = f'<a style="color: {link}; text-decoration: none;" '  # i18n: skip - HTML
            linked = value.replace("<a ", look)
            rows.append(
                f'<tr><td width="114" style="{cell} color: {dim};">{html.escape(label)}</td>'  # i18n: skip - HTML
                f'<td style="{cell}">{linked}</td></tr>'  # i18n: skip - HTML
            )
        self._show(rows)

    def show_columns(self, columns: tuple[Column, ...]) -> None:
        """Show the name, the type, and the description of each column."""
        dim = muted(style.theme()).name()
        line = style.hairline(style.theme()).name()
        top = f"border-top: 1px solid {line}; padding-top: 8px;"  # i18n: skip - CSS
        rows = []
        for column in columns:
            about = html.escape(column.description or "")
            name = html.escape(column.name)
            kind = html.escape(column.type or "")
            rows.append(
                f'<tr><td style="{top}"><b>{name}</b></td>'  # i18n: skip - HTML
                f'<td align="right" style="{top} color: {dim};">{kind}</td></tr>'  # i18n: skip - HTML
                f'<tr><td colspan="2" style="padding-bottom: 8px; color: {dim};">{about}</td></tr>'  # i18n: skip - HTML
            )
        self._show(rows)


class Description(QWidget):
    """A Markdown text that shows its first lines, with a link that shows the rest."""

    def __init__(self) -> None:
        super().__init__()
        self._text = ""
        self._open = False
        self.short = Elide(lines=DESCRIPTION_LINES)
        self.full = _label(Qt.TextFormat.RichText)
        # Translators: a link that shows the rest of a text.
        self.more = push(_("More"), "link", _("Show the whole description"))
        self.more.clicked.connect(self._expand)
        self.short.tail = self.more.sizeHint().width() + 14
        layout = QGridLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self.short, 0, 0)
        layout.addWidget(self.full, 1, 0)
        corner = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignBottom
        layout.addWidget(self.more, 0, 0, corner)

    def text(self) -> str:
        """Return the whole text, as Markdown."""
        return self._text

    def setText(self, text: str) -> None:
        """Show the first lines of ``text``."""
        self._text = text
        self._open = False
        plain = QTextDocument()
        plain.setMarkdown(text)
        self.short.setText(" ".join(plain.toPlainText().split()))
        plain.setDefaultFont(self.font())
        # Qt writes the link color of the application into the links.
        application = QGuiApplication.palette().color(QPalette.ColorRole.Link).name()
        self.full.setTextFormat(Qt.TextFormat.RichText)
        self.full.setText(plain.toHtml().replace(application, style.link(style.theme()).name()))
        self._fit()

    def show_plain(self, text: str) -> None:
        """Show the whole of ``text`` with no markup, such as an error."""
        self.setText("")
        self._text = text
        self.full.setTextFormat(Qt.TextFormat.PlainText)
        self.full.setText(text)

    def _expand(self) -> None:
        self._open = True
        self._fit()

    def _fit(self) -> None:
        """Show the short text only when it leaves something out."""
        short = not self._open and self.short.cut(max(1, self.width()))
        self.short.setVisible(short)
        self.more.setVisible(short)
        self.full.setVisible(not short)

    def resizeEvent(self, event: Any) -> None:
        """Choose between the short and the whole text for the new width."""
        super().resizeEvent(event)
        self._fit()


def _page(*parts: QWidget, gap: int = 12) -> tuple[QScrollArea, QVBoxLayout]:
    """Return a page that scrolls over ``parts``, and the layout of its content."""
    body = QWidget()
    body.setProperty("look", "clear")
    layout = QVBoxLayout(body)
    layout.setSpacing(gap)
    for part in parts:
        layout.addWidget(part)
    layout.addStretch(1)
    area = QScrollArea()
    area.setWidget(body)
    area.setWidgetResizable(True)
    area.setFrameShape(QFrame.Shape.NoFrame)
    area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    return area, layout


class DetailsPanel(Pane):
    """Show one document: its picture, its facts, its columns, its files, and its actions."""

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
        # True while the item list waits for the user to open the files.
        self._items_waiting = False
        # The area choice and the document of the last item list. A new
        # choice or a new document sets the item filter again.
        self._choice = (EVERYTHING, False)
        self._items_href: str | None = None
        # The mirrors of the last item list. When new GeoParquet kinds
        # change them, the panel lists the items again.
        self._items_sources: tuple[str, ...] | None = None
        # The number of all items, once it is known.
        self._items_total: int | None = None
        # The size of the open document, for its facts.
        self._size: int | None = None
        # The licenses that the registry gives for an open publisher.
        self._licenses: tuple[str, ...] = ()
        # The map moves in many small steps. The list waits until it stops.
        self._items_timer = QTimer(self)
        self._items_timer.setSingleShot(True)
        self._items_timer.setInterval(ITEMS_DELAY_MS)
        self._layout(iface, world)
        self._connect()

    # ---------- layout ----------

    def _layout(self, iface: Any, world: WorldMap) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self._head())
        self.hero = HeroView(world)
        self.description = Description()
        self.no_assets = quiet(wrap=True)
        self.no_assets.hide()
        self.facts = RuledTable()
        self.overview, self._overview = _page(
            self.hero, self.description, self.no_assets, self.facts
        )
        self.columns = RuledTable()
        self.columns.setToolTip(_("The columns that the publisher lists for this data"))
        self.columns_page, self._columns = _page(self.columns)
        self.pages = QStackedWidget()
        for page in (self.overview, self.columns_page, self._files_page()):
            self.pages.addWidget(page)
        layout.addWidget(self.pages, 1)
        self.bar = ActionBar(iface)
        layout.addWidget(self.bar)
        self.scope_picker = self.bar.scope_picker
        self.item_dates = self.bar.item_dates
        self.add = self.bar.add
        self.download_files = self.bar.download_files
        self.query_window = QueryWindow(self)
        self.sql_tab = self.query_window.tab
        self.set_narrow(narrow=False)
        self.hide_actions()

    def _head(self) -> QWidget:
        self.head = QWidget()
        self._head_layout = QVBoxLayout(self.head)
        self._head_layout.setSpacing(2)
        self.title = QLabel()
        self.title.setWordWrap(True)
        self.title.setTextFormat(Qt.TextFormat.PlainText)
        self.title.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.favorite = tool("")
        self.favorite.setFont(scaled(self.font(), 1.25))
        self.favorite.hide()
        line = hbox(self.title, self.favorite, gap=6)
        line.setStretch(0, 1)
        line.setAlignment(self.favorite, Qt.AlignmentFlag.AlignTop)
        self._head_layout.addLayout(line)
        self.byline = quiet(wrap=True)
        self.byline.setTextFormat(Qt.TextFormat.PlainText)
        self._head_layout.addWidget(self.byline)
        self.tabs = Segments()
        self.tabs.add(OVERVIEW, _("Overview"), _("See what this dataset is"))
        self.tabs.add(COLUMNS, _("Columns"), _("See what each column holds"))
        self.tabs.add(FILES, _("Files"), _("Add or download single files"))
        self._tabs_gap = QWidget()
        self._tabs_gap.setFixedHeight(10)
        self._head_layout.addWidget(self._tabs_gap)
        self._head_layout.addWidget(self.tabs)
        return self.head

    def _files_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        self.items_filter = QCheckBox()
        self.items_line = quiet()
        self.items_note = quiet(wrap=True)
        self.items_note.hide()
        self.items_row = QWidget()
        self._items_layout = QVBoxLayout(self.items_row)
        self._items_layout.addLayout(hbox(self.items_filter, None, self.items_line))
        self._items_layout.addWidget(self.items_note)
        layout.addWidget(self.items_row)
        self.assets = QTreeWidget()
        self.assets.setHeaderHidden(True)
        self.assets.setRootIsDecorated(False)
        self.assets.setUniformRowHeights(True)
        self.assets.setFrameShape(QFrame.Shape.NoFrame)
        self.assets.setMouseTracking(True)
        self.assets.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.assets.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self._delegate = AssetDelegate(self.assets)
        self.assets.setItemDelegate(self._delegate)
        self.assets.setToolTip(_("Select files, then add them to the map or download them"))
        layout.addWidget(self.assets, 1)
        return page

    def set_narrow(self, *, narrow: bool) -> None:
        """Lay the page out for a narrow panel, or for a wide one."""
        side = style.NARROW_MARGIN if narrow else style.WIDE_MARGIN
        self._head_layout.setContentsMargins(side, 16 if narrow else 20, side, 12)
        for layout in (self._overview, self._columns):
            layout.setContentsMargins(side, 2, side, 12)
        self._items_layout.setContentsMargins(side, 0, side, 2)
        self._delegate.margin = side
        self.assets.viewport().update()
        self.title.setFont(scaled(self.font(), 1.35 if narrow else 1.6, strong=True))
        self.hero.set_narrow(narrow=narrow)
        self.tabs.set_stretch(on=narrow)
        self.bar.set_narrow(narrow=narrow)

    def _connect(self) -> None:
        self.tabs.changed.connect(self._tab_changed)
        self.assets.itemSelectionChanged.connect(self.state_changed)
        self.assets.itemClicked.connect(self._asset_clicked)
        self.scope_picker.changed.connect(self.state_changed)
        self.scope_picker.drawing_changed.connect(self.state_changed)
        self.scope_picker.changed.connect(self._scope_changed)
        self.scope_picker.drawing_changed.connect(self._scope_changed)
        self.items_filter.toggled.connect(self._filter_toggled)
        self._items_timer.timeout.connect(self._items_changed)
        self.bar.query_cleared.connect(self.sql_tab.clear)
        self.bar.choose.triggered.connect(self._choose_query)
        self.sql_tab.changed.connect(self.state_changed)
        self.scope_picker.changed.connect(self.sql_tab.scope_changed)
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

    def hide_actions(self) -> None:
        """Hide the bar and its actions, while no document shows."""
        self.bar.hide_actions()
        self.bar.hide()

    def show_reading(self, title: str) -> None:
        """Show ``title`` while its document is read. Call when the window has no document."""
        self._targets = Targets(None, None)
        self._probing = False
        self._shown += 1
        self._stop_items()
        self.query_window.hide()
        self.title.setText(title)
        self.byline.hide()
        self.favorite.hide()
        self.assets.clear()
        self.columns.clear()
        self.facts.clear()
        self.no_assets.hide()
        self.tabs.choose(OVERVIEW)
        self._show_tabs(None)
        self.description.setText(_("Reading…"))
        self.description.show()
        self.hero.show_extent(None)
        self.hero.hide()
        self.hide_actions()

    def show_failure(self, title: str, href: str, error: BaseException | None) -> None:
        """Say that the document at ``href`` could not be read."""
        self.title.setText(title)
        self.description.show_plain(
            _("Could not read {url}: {error}").format(url=href, error=error)
        )
        self.description.show()

    def _show_tabs(self, document: Document | None) -> None:
        """Show the pages that ``document`` fills, with their counts."""
        columns = document.columns if document is not None else ()
        files = document is not None and has_item_files(document)
        rows = self.assets.topLevelItemCount()
        held = self._items_total if files else rows
        for key, label, total in (
            (COLUMNS, _("Columns"), len(columns)),
            (FILES, _("Files"), held),
        ):
            self.tabs.set_text(key, f"{label}  {number(total)}" if total else label)
        self.tabs.set_shown(COLUMNS, shown=bool(columns))
        self.tabs.set_shown(FILES, shown=files or rows > 0)
        several = self.tabs.is_shown(COLUMNS) or self.tabs.is_shown(FILES)
        self.tabs.setVisible(several)
        self._tabs_gap.setVisible(several)

    def _tab_changed(self, key: str) -> None:
        """Show a page. The search for the items waits until the files show."""
        self.pages.setCurrentIndex(_PAGES.index(key))
        if key != FILES:
            # The bar acts on the selected files only while they show.
            self.assets.clearSelection()
        elif self._items_waiting:
            self._items_changed()

    def _byline(
        self, document: Document, catalog: CatalogEntry | None, makers: tuple[str, ...]
    ) -> str:
        """Return who made the data, and when, or how many collections a publisher has."""
        when = ""
        if catalog is not None and catalog.url == document.href:
            held = catalog.collection_count
            if held is not None:
                when = count("{n} collection", "{n} collections", held)
        elif document.kind == "item":
            when = period_label(document.start, document.end)
        elif has_item_files(document):
            start, end = document.start, document.end
            when = years_label(start.year if start else None, end.year if end else None)
        elif day := _day(document.updated or document.published):
            # Translators: {date} is the day of the last change to a dataset.
            when = _("updated {date}").format(date=day)
        names = makers_label(makers)
        if not names:
            return when[:1].upper() + when[1:]
        return f"{names}, {when}" if when else names

    def _show_about(self, document: Document, catalog: CatalogEntry | None) -> None:
        self._show_extent(document, catalog)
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

    def _show_facts(self, document: Document) -> None:
        items = has_item_files(document)
        # The size counts the files of the document, not the files of its items.
        facts = fact_rows(document, None if items else self._size)
        if document.license is None and self._licenses:
            facts.insert(0, (_("License"), html.escape(", ".join(self._licenses))))
        if items and self._items_total:
            facts.insert(1, (_("Files"), number(self._items_total)))
        self.facts.show_facts(facts)

    def show_credit(
        self, document: Document, catalog: CatalogEntry | None, makers: tuple[str, ...]
    ) -> None:
        """Show what the registry and the providers say about ``document``."""
        self.byline.setText(self._byline(document, catalog, makers))
        self.byline.setVisible(bool(self.byline.text()))
        self._size = document_size(document, catalog)
        root = catalog is not None and catalog.url == document.href
        named = catalog.licenses if catalog is not None and root else ()
        self._licenses = tuple(dict.fromkeys(license_name(name) for name in named))
        self._show_facts(document)
        if self.hero.isHidden():
            # The registry can know an extent that the document leaves out.
            self._show_extent(document, catalog)

    def _show_extent(self, document: Document, catalog: CatalogEntry | None) -> None:
        bbox = document_extent(document, catalog)
        self.hero.show_extent(bbox)
        self.hero.setVisible(bbox is not None)

    def show_document(
        self,
        document: Document,
        catalog: CatalogEntry | None,
        makers: tuple[str, ...] = (),
        *,
        probing: bool = False,
    ) -> None:
        """Show ``document``, the window's open document, with its files and actions.

        ``catalog`` is the open publisher. ``probing`` keeps "Load full data"
        off while the window reads the kind of a GeoParquet file.
        """
        self._shown += 1
        self._probing = probing
        self._show_about(document, catalog)
        self.show_credit(document, catalog, makers)
        self.columns.show_columns(document.columns)
        # Only the files QGIS can open show, and an archive that is a link
        # and an asset shows once.
        loadable = document.loadable()
        self.assets.clear()
        for item in loadable:
            entry = QTreeWidgetItem([item.title])
            entry.setData(0, ROLE, item)
            entry.setData(0, DETAIL_ROLE, _detail(item))
            self.assets.addTopLevelItem(entry)
        self.mark_on_map()
        self.sql_tab.show_document(document)
        self._show_actions(document, loadable)
        self.bar.show()
        if document.href != self._items_href:
            # A new document starts the filter from the chosen area.
            self._items_href = document.href
            self._items_total = None
            self._choice = (self.scope_picker.choice(), self._area_ready())
            with QSignalBlocker(self.items_filter):
                self.items_filter.setChecked(self._area_ready())
        if only_items(document):
            self._items_total = len(document.children)
        # The item rows let the user pick single files. "Add as one layer"
        # covers every file in the area.
        self._list_items(document)

    def apply_kinds(self, document: Document, *, probing: bool) -> None:
        """Show the GeoParquet kinds that ``document`` now marks, and pick the actions' files again.

        ``document`` is the open document. An index of items leaves the file
        rows. The other rows, their selection, and the chosen rows and columns stay.
        """
        self._probing = probing
        loadable = document.loadable()
        by_href = {item.href: item for item in loadable if item.asset is not None}
        for i in reversed(range(self.assets.topLevelItemCount())):
            entry = self.assets.topLevelItem(i)
            old = entry.data(0, ROLE)
            if entry.data(0, ITEM_ROW_ROLE) or not isinstance(old, Loadable) or old.asset is None:
                continue
            new = by_href.get(old.href)
            if new is not None:
                entry.setData(0, ROLE, new)
                entry.setData(0, DETAIL_ROLE, _detail(new))
            elif old.format == "parquet":
                self.assets.takeTopLevelItem(i)
        self._show_actions(document, loadable)
        if mirror_hrefs(document) != self._items_sources:
            # A file that turned out to be an index of items changes the list.
            self._list_items(document)
        else:
            self._show_rows()

    def _show_actions(self, document: Document, loadable: tuple[Loadable, ...]) -> None:
        """Pick the files of "View on map" and "Load full data", and show the actions that fit."""
        self._targets = pick_targets(loadable, duckdb_ok=parquet_query.duckdb_status()[0])
        self.bar.show_actions(document, loadable, self._targets, queries=self.sql_tab.has_files())

    # ---------- rows and columns ----------

    def query_for(self, asset: Asset) -> Query:
        """Return the query for a load of ``asset``. Another file than the chosen one gets the default."""
        return self.sql_tab.query_for(asset)

    def load_asset(self) -> Asset | None:
        """Return the file that Load data adds: the file of the chosen rows and columns, if any."""
        chosen = self.sql_tab.asset()
        if chosen is not None and not self.sql_tab.query().is_default:
            return chosen
        load = self._targets.load
        return load.asset if load is not None else None

    def _choose_query(self) -> None:
        document = self._current()
        if document is not None:
            self.query_window.open_for(document.title)

    def _has_area(self) -> bool:
        """Return whether the user chose an area that limits the open document."""
        chosen = self.scope_picker.choice() != EVERYTHING or self.scope_picker.drawing()
        return chosen and not self.bar.area.isHidden()

    def _name_load(self) -> None:
        """Name the load action after what it reads, and say so in its tooltip."""
        load = self._targets.load
        if load is None:
            return
        query = self.sql_tab.query()
        # A table has no geometry, so it loads whole and says so.
        if is_table(load):
            label = _("Load table")
        elif self._has_area() and load.format == "parquet" and query.sql is None:
            label = _("Load data in area")
        else:
            label = _("Load full data") if query.is_default else _("Load data")
        self.bar.load.setText(label)
        if self._probing:
            self.bar.load.setToolTip(_("Checking which file holds the geometry…"))
            return
        lines = [button_tip(load, view=False, document=self._current())]
        if not query.is_default:
            lines.append(load_text(query, self.sql_tab.plan()))
        self.bar.load.setToolTip("\n".join(lines))

    def _show_note(self, main: str) -> None:
        """Show the one line that says what holds the main action back, or what it leaves out."""
        query = self.sql_tab.query()
        problem = None if self.bar.area.isHidden() else self.scope_picker.problem()
        if problem is not None:
            self.bar.show_note(problem)
        elif self.sql_tab.problem() is not None:
            self.bar.show_note(self.sql_tab.problem() or "", clear=True)
        elif self._probing and main == "load":
            self.bar.show_note(_("Checking which file holds the geometry…"))
        elif not query.is_default:
            self.bar.show_note(load_text(query, self.sql_tab.plan()), clear=True)
        else:
            self.bar.show_note("")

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
            row.setData(0, DETAIL_ROLE, (_("Reading…"), ""))
            row.setToolTip(0, _("Reading…"))
            self.assets.addTopLevelItem(row)
            self._documents.open(node.href, self._item_read(document, row), quiet=True)
        self._add_more(nodes[page:])
        self._show_rows()

    def _add_listed_rows(self, listed: tuple[ListedItem, ...]) -> None:
        """Add one page of the items that a search found, and a row that lists the rest."""
        page = widgets.NODE_PAGE
        for entry in listed[:page]:
            row = QTreeWidgetItem([entry.title])
            row.setData(0, ROLE, entry.file)
            row.setData(
                0,
                DETAIL_ROLE,
                (row_detail(entry) or format_name(entry.file), _detail(entry.file)[1]),
            )
            row.setData(0, ITEM_ROW_ROLE, entry.document or True)
            self.assets.addTopLevelItem(row)
        self._add_more(listed[page:])
        self.mark_on_map()
        self._show_rows()

    def _add_more(self, rest: tuple[object, ...]) -> None:
        """Add the row that lists the next page of ``rest``, when ``rest`` holds any."""
        if not rest:
            return
        more = More(rest)
        row = QTreeWidgetItem([more.label(widgets.NODE_PAGE, items=True)])
        row.setData(0, ROLE, more)
        row.setData(0, ITEM_ROW_ROLE, True)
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
            if read is None or found is None or found.asset is None or outside:
                # The item has no file to add, or it cannot be read.
                index = self.assets.indexOfTopLevelItem(row)
                if index >= 0:
                    self.assets.takeTopLevelItem(index)
            else:
                row.setData(0, ROLE, found)
                listed = row_detail(
                    ListedItem(found.title, found, None, read.start, read.end, read.gsd)
                )
                row.setText(0, found.title)
                row.setData(0, DETAIL_ROLE, (listed or format_name(found), _detail(found)[1]))
                row.setData(0, ITEM_ROW_ROLE, read)
            self.mark_on_map()
            self._show_rows()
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

    def _show_rows(self) -> None:
        """Show the pages for the rows that the file list holds now."""
        document = self._current()
        if document is None:
            return
        self._show_tabs(document)
        self._show_facts(document)
        text = files_hint(document, self.assets.topLevelItemCount())
        self.no_assets.setText(text)
        self.no_assets.setVisible(bool(text))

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

    def _area_filter(self) -> Scope:
        """Return the area that the item list keeps, or Everything."""
        if not self.items_filter.isChecked() or self.bar.area.isHidden():
            return Everything()
        try:
            return self.scope_picker.scope()
        except ScopeError:
            return Everything()

    def _area_ready(self) -> bool:
        """Return whether the user chose an area that the item list can use now."""
        picker = self.scope_picker
        return picker.choice() != EVERYTHING and picker.problem() is None

    def _name_filter(self) -> None:
        """Name the chosen area in the item filter. Without one, the filter offers the map view."""
        problem = self.scope_picker.problem()
        self.items_filter.setEnabled(problem is None)
        if problem is not None:
            self.items_filter.setText(_("Only files in the area"))
            self.items_filter.setToolTip(problem)
            return
        area = self.scope_picker.area_name() or _("the map view")
        # Translators: {area} is an area in a sentence, such as "the map view".
        self.items_filter.setText(_("Only files in {area}").format(area=area))
        self.items_filter.setToolTip(
            _("Show only the files whose extent overlaps {area}.").format(area=area)
        )

    def _list_items(self, document: Document) -> None:
        """List the items of ``document``: a page of item documents, or the answer of a search.

        A search runs when a filter is on or an index lists the items. It
        waits until the files show.
        """
        self._stop_items()
        self._take_item_rows()
        self._items_sources = mirror_hrefs(document)
        listed = has_item_files(document)
        self.items_row.setVisible(listed)
        self.items_line.clear()
        self.items_note.hide()
        self._name_filter()
        if not listed:
            self._show_rows()
            return
        scope = self._area_filter()
        dates = self._dates if self._dates is not None and self._dates.active else None
        # Without DuckDB, a mirror cannot list the items, so a flat collection pages its children.
        paged = mirror_href(document) is None or (
            only_items(document) and not parquet_query.duckdb_status()[0]
        )
        if isinstance(scope, Everything) and dates is None and paged:
            # Each row reads its item document when it shows.
            self._add_item_rows(document, document.children)
            return
        if self.tabs.current() != FILES:
            self._items_waiting = True
            self._show_rows()
            return
        self._search_items(document, Wanted(scope, dates))

    def _search_items(self, document: Document, wanted: Wanted) -> None:
        """Find the ``wanted`` items of ``document`` in a background task, then list them."""
        self._items_search += 1
        search = self._items_search
        self.items_line.setText(_("Finding the files…"))
        self._show_rows()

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
                self.items_line.clear()
                self._show_items_note(_("Could not list the items: {error}").format(error=error))
                return
            filtered = not isinstance(wanted.scope, Everything) or wanted.dates is not None
            self._items_total = result.total
            self.items_line.setText(count_text(result) if filtered else _("Newest first"))
            self._show_items_note(limit_note(result))
            self._add_listed_rows(result.items)
            self.state_changed.emit()

        title = _("List the items of {title}").format(title=document.title)
        self._items_task = run_task(title, work, done, hidden=True)

    def _show_items_note(self, text: str) -> None:
        self.items_note.setText(text)
        self.items_note.setVisible(bool(text))

    def _filter_toggled(self, on: bool) -> None:  # noqa: FBT001 - the toggled(bool) signal gives the value by position
        """List the items again. Without a chosen area, the filter chooses the map view."""
        if on and self.scope_picker.choice() == EVERYTHING:
            self.scope_picker.choose(MAP_VIEW)
            return
        self._items_changed()

    def _scope_changed(self) -> None:
        """Turn the item filter on when the user picks an area, and list the items again.

        "Everything" turns the filter off. A move of the map lists the items again.
        """
        if self.scope_picker.drawing():
            # The list keeps its files until the user finishes the area.
            self._name_filter()
            return
        choice = (self.scope_picker.choice(), self._area_ready())
        if choice != self._choice:
            self._choice = choice
            with QSignalBlocker(self.items_filter):
                self.items_filter.setChecked(self._area_ready())
            self._items_timer.start()
        elif self.items_filter.isChecked():
            self._items_timer.start()
        self._name_filter()

    def _items_changed(self) -> None:
        """List the items of the open document again, after a change to the filter."""
        document = self._current()
        if document is not None and has_item_files(document):
            self._list_items(document)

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

    def selected_items(self) -> dict[str, Document]:
        """Return the item of each selected item row, by the URL of its file."""
        found = {}
        for row in self.assets.selectedItems():
            value, item = row.data(0, ROLE), row.data(0, ITEM_ROW_ROLE)
            if isinstance(value, Loadable) and isinstance(item, Document):
                found[value.href] = item
        return found

    def scope(self) -> Scope:
        """Return the chosen scope, or Everything when the document takes no area.

        Raises:
            ScopeError: The choice is not complete.
        """
        if self.bar.area.isHidden():
            return Everything()
        return self.scope_picker.scope()

    def sync_buttons(self, document: Document | None, *, busy: bool) -> None:
        """Enable the actions that can act on ``document`` now, and pick the main one.

        ``busy`` says whether a long task runs.
        """
        tiles, assets = self.selected()
        problem = None if self.bar.area.isHidden() else self.scope_picker.problem()
        # "Load full data" waits while the window reads which file has geometry.
        targets = self._targets._replace(load=None) if self._probing else self._targets
        files = len(tiles) + len(assets)
        state = button_state(
            document, targets, selected=files > 0, ready=problem is None, busy=busy
        )
        bar = self.bar
        self.add.setEnabled(state.add)
        self.download_files.setEnabled(state.download_selected)
        bar.view.setEnabled(state.view)
        # A filter or SQL with an error stops the load until the user fixes or clears it.
        bar.load.setEnabled(state.load and self.sql_tab.problem() is None)
        bar.mosaic.setEnabled(state.mosaic)
        bar.copy_load_gdal.setEnabled(state.load)
        bar.copy_mosaic_gdal.setEnabled(state.mosaic)
        bar.download.setEnabled(state.download_all)
        self._name_load()
        main = main_action(
            document,
            self._targets,
            area=self._has_area(),
            query=not self.sql_tab.query().is_default,
        )
        bar.show_main(main)
        bar.show_selection(files)
        self._show_note(main)
