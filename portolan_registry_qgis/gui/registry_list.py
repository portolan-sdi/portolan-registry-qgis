"""The home screen: the registry's publishers, and the saved and the found collections.

An empty search box lists the publishers, the Favorites, or the Recent
collections. Text or dates list the collections of the registry's collection
index. Without the index, the box filters the publishers.
"""

from __future__ import annotations

import contextlib
import html
from typing import TYPE_CHECKING, Any

from qgis.PyQt.QtCore import Qt, QTimer, pyqtSignal
from qgis.PyQt.QtWidgets import (
    QAbstractItemView,
    QBoxLayout,
    QFrame,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QVBoxLayout,
    QWidget,
)

from portolan_registry_qgis.core import bookmarks, catalog_index, parquet_query, registry
from portolan_registry_qgis.core.bookmarks import Bookmark
from portolan_registry_qgis.core.catalog_index import IndexRow
from portolan_registry_qgis.core.format import license_name, makers_label
from portolan_registry_qgis.core.hrefs import same_href
from portolan_registry_qgis.core.i18n import _, count, ngettext, number
from portolan_registry_qgis.gui import style
from portolan_registry_qgis.gui.controls import Message, Pane, Segments, hbox, quiet, tool
from portolan_registry_qgis.gui.dates import DatesButton
from portolan_registry_qgis.gui.loading import duckdb_ready
from portolan_registry_qgis.gui.widgets import (
    ROLE,
    CatalogDelegate,
    ColumnHeads,
    ResultRow,
    open_label,
    open_url,
    theme_icon,
)
from portolan_registry_qgis.qgis_io import index as index_io
from portolan_registry_qgis.qgis_io.canvas import canvas_bbox
from portolan_registry_qgis.qgis_io.network import fetch_json, run_task

if TYPE_CHECKING:
    from collections.abc import Callable

    from portolan_registry_qgis.core.dates import DateRange
    from portolan_registry_qgis.core.registry import CatalogEntry
    from portolan_registry_qgis.gui.pictures import WorldMap
    from portolan_registry_qgis.qgis_io.log import Messages

# The list adds this many rows at a time, as the user scrolls.
CATALOG_PAGE = 25
# The search waits this long after a keystroke, so fast typing searches once.
SEARCH_DELAY_MS = 150
# A failure note shows at most this many characters of the reason.
_REASON_LENGTH = 160
# The links of the note under the search box.
_INSTALL_LINK = "install"
_RETRY_LINK = "retry"
PUBLISHERS = "publishers"
FAVORITES = "favorites"
RECENT = "recent"
# The mark of a collection that is a favorite.
STAR = "\u2605"


def result_row(row: IndexRow, catalog_title: str) -> ResultRow:
    """Return the list row of a search result."""
    summary = makers_label(row.producers) or catalog_title
    cells = (row.years, license_name(row.license))
    return ResultRow(row.title, summary, row.bbox, row, cells)


class RegistryList(Pane):
    """List the registry's publishers and collections, and emit the one the user chooses."""

    # Emits the CatalogEntry of the publisher the user chooses.
    catalog_chosen = pyqtSignal(object)
    # Emits the IndexRow or Bookmark of the collection the user chooses.
    collection_chosen = pyqtSignal(object)
    # Emits the new DateRange, or None, when the user changes the dates.
    dates_changed = pyqtSignal(object)
    # The publishers of the registry are in the list.
    registry_read = pyqtSignal()

    def __init__(
        self,
        iface: Any,
        world: WorldMap,
        messages: Messages,
        browser_link: Callable[[str | None], str | None],
    ) -> None:
        super().__init__()
        self._iface = iface
        self._messages = messages
        self._browser_link = browser_link
        self._entries: list[CatalogEntry] = []
        self._url = ""
        self._index_url: str | None = None
        self._index: list[IndexRow] | None = None
        self._index_problem: str | None = None
        self._index_reading = False
        self._dates: DateRange | None = None
        self.favorites = index_io.load_bookmarks(index_io.FAVORITES_SETTING)
        self.recent = index_io.load_bookmarks(index_io.RECENT_SETTING)
        self._narrow = False
        # The rows that the list adds when the user scrolls to its end.
        self._waiting: list[tuple[str, object, str]] = []
        # True while no list of publishers is read, so a message stands in its place.
        self._failed = False
        # The title, the text, and the button that show while there are no publishers.
        self._notice = ("", "", "")
        self._more = QTimer(self)
        self._more.setSingleShot(True)
        self._more.setInterval(0)
        # The window puts the search box in its top bar.
        self.search = QLineEdit()
        self.search.setProperty("look", "search")
        self.search.setClearButtonEnabled(True)
        self.search.addAction(theme_icon("search"), QLineEdit.ActionPosition.LeadingPosition)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self._head())

        self.catalogs = QListWidget()
        self.catalogs.setFrameShape(QFrame.Shape.NoFrame)
        self.catalogs.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.catalogs.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.catalogs.setMouseTracking(True)
        self.catalogs.setResizeMode(QListWidget.ResizeMode.Adjust)
        self._delegate = CatalogDelegate(self.catalogs, world)
        self.catalogs.setItemDelegate(self._delegate)
        self.catalogs.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.heads = ColumnHeads(self.catalogs)
        layout.addWidget(self.heads)
        layout.addWidget(self.catalogs, 1)
        self.message = Message()
        self.message.hide()
        layout.addWidget(self.message, 1)
        self._typing = QTimer(self)
        self._typing.setSingleShot(True)
        self._typing.setInterval(SEARCH_DELAY_MS)
        self._show_search_hint()
        self._connect()

    def _head(self) -> QWidget:
        """Return the choice of the list, the filters, and the note above the rows."""
        head = QWidget()
        layout = QVBoxLayout(head)
        margin = style.NARROW_MARGIN
        layout.setContentsMargins(margin, 12, margin, 8)
        layout.setSpacing(10)
        self.note = quiet(wrap=True)
        self.note.setTextFormat(Qt.TextFormat.RichText)
        self.note.setVisible(False)
        layout.addWidget(self.note)
        self.tabs = Segments()
        self.tabs.add(PUBLISHERS, _("Publishers"), _("List every publisher in the registry"))
        self.tabs.add(FAVORITES, _("Favorites"), _("List the datasets that you starred"))
        self.tabs.add(RECENT, _("Recent"), _("List the datasets that you opened last"))
        self.shown = quiet()
        # Translators: a button that keeps only the data that overlaps the map.
        self.in_extent = tool(_("In map view"), "chip", _("Show only data that overlaps the map"))
        self.in_extent.setCheckable(True)
        self.dates_button = DatesButton(self)
        self.dates_button.setVisible(False)
        self._filters = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self._filters.setSpacing(10)
        self._lead = hbox(self.tabs, self.shown, None, gap=12)
        self._filters.addLayout(self._lead, 1)
        self._chips = hbox(self.in_extent, self.dates_button)
        self._filters.addLayout(self._chips)
        layout.addLayout(self._filters)
        return head

    def set_narrow(self, *, narrow: bool) -> None:
        """Stack the filters and drop the columns at the right, or lay them out side by side."""
        self._narrow = narrow
        direction = QBoxLayout.Direction
        self._filters.setDirection(direction.TopToBottom if narrow else direction.LeftToRight)
        while self._chips.count() > 2:
            self._chips.takeAt(2)
        if narrow:
            self._chips.addStretch(1)
        self.tabs.set_stretch(on=narrow)
        # The choices fill a narrow panel, and the empty space gives way.
        self._lead.setStretch(0, int(narrow))
        self._lead.setStretch(2, int(not narrow))
        self._delegate.narrow = narrow
        self.catalogs.scheduleDelayedItemsLayout()
        self._show_counts()
        self._show_heads()

    def _connect(self) -> None:
        self.search.textChanged.connect(self._text_changed)
        self._typing.timeout.connect(self.show_catalogs)
        self.in_extent.toggled.connect(self._extent_toggled)
        self.tabs.changed.connect(lambda _key: self.show_catalogs())
        self.message.clicked.connect(self._message_clicked)
        self._more.timeout.connect(self._add_page)
        bar = self.catalogs.verticalScrollBar()
        bar.valueChanged.connect(lambda _value: self._more.start())
        bar.rangeChanged.connect(lambda _low, _high: self._more.start())
        self.dates_button.changed.connect(self._dates_chosen)
        self.note.linkActivated.connect(self._note_link)
        self._iface.mapCanvas().extentsChanged.connect(self._extent_changed)
        self.catalogs.itemClicked.connect(self._chosen)
        self.catalogs.itemActivated.connect(self._chosen)
        self.catalogs.customContextMenuRequested.connect(self._context)

    def release(self) -> None:
        """Stop following the map canvas. Call before the list is deleted."""
        with contextlib.suppress(TypeError):
            self._iface.mapCanvas().extentsChanged.disconnect(self._extent_changed)

    @property
    def entries(self) -> list[CatalogEntry]:
        """Return the publishers that the registry lists."""
        return self._entries

    @entries.setter
    def entries(self, entries: list[CatalogEntry]) -> None:
        """List ``entries`` as the registry's publishers."""
        self._entries = entries
        self._failed = False
        self.show_catalogs()

    @property
    def index(self) -> list[IndexRow] | None:
        """Return the collections of the index, or None when the search cannot use one."""
        return self._index

    @property
    def searching(self) -> bool:
        """Return whether the list shows collections rather than publishers."""
        has_query = bool(self.search.text().strip()) or self._dates is not None
        return self._index is not None and has_query

    def entry_for(self, href: str) -> CatalogEntry | None:
        """Return the publisher whose catalog is at ``href``, or None."""
        return next((entry for entry in self._entries if same_href(entry.url, href)), None)

    # ---------- reading ----------

    def reload(self, url: str) -> None:
        """Read the registry at ``url``, list its publishers, then read its collection index."""
        self._url = url
        self._entries = []
        self._index = None
        self._index_url = None
        self._index_problem = None
        self._failed = True
        self._notice = (_("Reading the Portolan registry…"), "", "")
        self.show_catalogs()
        self._show_search_hint()

        def read(_task: object) -> tuple[list[CatalogEntry], str | None]:
            document = fetch_json(url)
            return registry.parse_registry(document, url), registry.parse_registry_index(
                document, url
            )

        run_task(_("Read the Portolan registry"), read, self._registry_read)

    def _registry_read(self, result: object, error: BaseException | None) -> None:
        if error is not None or not isinstance(result, tuple):
            self._notice = (
                _("Can't reach the registry"),
                _("Check your connection. The data on your map is not affected."),
                _("Try again"),
            )
            self.show_catalogs()
            self._messages.warn(
                _("Could not read the Portolan registry: {error}").format(error=error)
            )
            return
        entries, index_url = result
        self._index_url = index_url
        self.entries = entries
        self.registry_read.emit()
        self.read_index()

    def read_index(self) -> None:
        """Read the collection index, when the registry links one and DuckDB is present."""
        if self._index_url is None or self._index_reading:
            self._show_search_hint()
            return
        if not parquet_query.duckdb_status()[0]:
            self._show_search_hint()
            return
        self._index_reading = True
        self._index_problem = None
        self._show_search_hint()
        url = self._index_url

        def done(rows: list[IndexRow] | None, reason: str | None) -> None:
            self._index_reading = False
            if url != self._index_url:
                return
            self._index = rows
            self._index_problem = reason
            self._show_search_hint()
            if self.searching or self.tabs.current() != PUBLISHERS:
                self.show_catalogs()

        index_io.start_index_read(url, done)

    def _show_search_hint(self) -> None:
        """Set the placeholder, the Dates button, and the note for the state of the index."""
        ready = self._index is not None
        self.search.setPlaceholderText(
            _("Search collections and publishers") if ready else _("Search publishers")
        )
        self.search.setToolTip(
            _("Find collections by title, keyword, description, or publisher")
            if ready
            else _("Find publishers by name or license")
        )
        self.dates_button.setVisible(ready)
        note = self._note_text()
        self.note.setText(note)
        self.note.setVisible(bool(note))

    def _note_text(self) -> str:
        """Return the note that says why collection search is off, or an empty text."""
        if self._index_url is None or self._index is not None:
            return ""
        if not parquet_query.duckdb_status()[0]:
            # Babel before Python 3.12 cannot see _() inside an f-string.
            label = html.escape(_("How to install it"))
            link = f'<a href="{_INSTALL_LINK}">{label}</a>'
            return html.escape(_("Collection search needs DuckDB.")) + " " + link
        if self._index_reading:
            return html.escape(_("Reading the collection index…"))
        if self._index_problem is not None:
            reason = self._index_problem.splitlines()[0] if self._index_problem else ""
            if len(reason) > _REASON_LENGTH:
                reason = reason[: _REASON_LENGTH - 1] + "…"
            text = _("Collection search is not available: {reason}").format(reason=reason)
            # Translators: A link that reads the collection index again.
            label = html.escape(_("Retry"))
            link = f'<a href="{_RETRY_LINK}">{label}</a>'
            return f"{html.escape(text)} {link}"
        return ""

    def _note_link(self, link: str) -> None:
        if link == _INSTALL_LINK:
            duckdb_ready(self)
            self.read_index()
        elif link == _RETRY_LINK:
            self.read_index()

    # ---------- filters ----------

    def _text_changed(self) -> None:
        if self._index is None:
            self.show_catalogs()
        else:
            self._typing.start()

    def _extent_toggled(self, on: bool) -> None:  # noqa: FBT001 - the toggled(bool) signal gives the value by position
        style.set_look(self.in_extent, "chip-on" if on else "chip")
        self.show_catalogs()

    def _extent_changed(self) -> None:
        if self.in_extent.isChecked():
            self.show_catalogs()

    def _dates_chosen(self, dates: DateRange | None) -> None:
        self.set_dates(dates, emit=True)

    def set_dates(self, dates: DateRange | None, *, emit: bool = False) -> None:
        """Filter the collections by ``dates``, a ``DateRange`` or None."""
        self._dates = dates
        self.dates_button.set_dates(dates)
        self.show_catalogs()
        if emit:
            self.dates_changed.emit(dates)

    def show_catalogs(self) -> None:
        """List what the search finds, else the publishers or the bookmarks that the user chose."""
        self._typing.stop()
        tab = self.tabs.current()
        finding = bool(self.search.text().strip())
        if self._failed and (finding or tab == PUBLISHERS):
            self.shown.clear()
            self._show_counts()
            self._say(*self._notice)
            return
        self.catalogs.clear()
        self.message.hide()
        self.catalogs.show()
        bbox = canvas_bbox(self._iface.mapCanvas()) if self.in_extent.isChecked() else None
        if self.searching and self._index is not None:
            self._show_collections(self._index, bbox)
        elif finding or tab == PUBLISHERS:
            self._show_publishers(bbox)
        else:
            self._show_bookmarks(tab)
        self._show_counts()
        self._show_heads()
        self._add_page()

    def _show_publishers(self, bbox: Any) -> None:
        shown = registry.filter_entries(self._entries, self.search.text(), bbox=bbox)
        self._waiting = [(entry.title, entry, self._catalog_tip(entry)) for entry in shown]
        total = len(self._entries)
        if len(shown) == total:
            self.shown.setText(count("{n} publisher", "{n} publishers", total))
        else:
            # Translators: {shown} publishers pass the filters, of {n} in the registry.
            of_total = ngettext("{shown} of {n} publisher", "{shown} of {n} publishers", total)
            self.shown.setText(of_total.format(shown=number(len(shown)), n=number(total)))
        if not shown and self._entries:
            self._say_no_match(_("No publisher matches these filters."))

    def _show_collections(self, rows: list[IndexRow], bbox: Any) -> None:
        titles = catalog_index.catalog_titles(rows, ((e.url, e.title) for e in self._entries))
        found = catalog_index.search(rows, self.search.text(), titles, bbox, self._dates)
        self._wait_for([result_row(row, titles.get(row.catalog_href, "")) for row in found])
        catalogs = len({row.catalog_href for row in found})
        collections = count("{n} collection", "{n} collections", len(found))
        publishers = count("{n} publisher", "{n} publishers", catalogs)
        # Translators: {collections} match the search, in {publishers}. Both hold a number.
        text = _("{collections} in {publishers}")
        self.shown.setText(text.format(collections=collections, publishers=publishers))
        if not found:
            self._say_no_match(_("No collection matches these filters."))

    def _show_bookmarks(self, tab: str) -> None:
        saved = self.favorites if tab == FAVORITES else self.recent
        self._wait_for([self._bookmark_row(bookmark) for bookmark in saved])
        self.shown.clear()
        if saved:
            return
        if tab == FAVORITES:
            self._say(_("No favorites yet"), _("Click the star next to a dataset to keep it here."))
        else:
            self._say(_("No recent datasets"), _("The datasets that you open show here."))

    def _bookmark_row(self, bookmark: Bookmark) -> ResultRow:
        """Return the row of ``bookmark``, with its extent and its makers from the index."""
        known = next((row for row in self._index or () if same_href(row.href, bookmark.href)), None)
        makers = makers_label(known.producers) if known is not None else ""
        star = STAR if self.is_favorite(bookmark.href) else ""
        return ResultRow(
            bookmark.title,
            makers or bookmark.catalog_title,
            known.bbox if known is not None else None,
            bookmark,
            (known.years if known is not None else "", star),
        )

    def _show_counts(self) -> None:
        """Write the counts on the choices, or the count of what a filter keeps."""
        for key, label, held in (
            (PUBLISHERS, _("Publishers"), len(self._entries)),
            (FAVORITES, _("Favorites"), len(self.favorites)),
            (RECENT, _("Recent"), len(self.recent)),
        ):
            self.tabs.set_text(
                key, f"{label}  {number(held)}" if held and not self._narrow else label
            )
        finding = self.searching or bool(self.search.text().strip())
        self.tabs.setVisible(not finding)
        filtered = self.in_extent.isChecked() and self.tabs.current() == PUBLISHERS
        self.shown.setVisible(finding or filtered)
        # The map filters the publishers and the search, not what the user saved.
        self.in_extent.setVisible(finding or self.tabs.current() == PUBLISHERS)

    def _show_heads(self) -> None:
        publishers = not self.searching and self.tabs.current() == PUBLISHERS
        listed = not self.catalogs.isHidden()
        self.heads.setVisible(publishers and listed and not self._narrow)

    # ---------- messages ----------

    def _say(self, title: str, text: str = "", button: str = "") -> None:
        """Show a message in place of the list."""
        self._waiting = []
        self.catalogs.clear()
        self.catalogs.hide()
        self.heads.hide()
        self.message.say(title, text, button)
        self.message.show()

    def _say_no_match(self, text: str) -> None:
        # Translators: a button that removes the filter on the map view.
        anywhere = _("Search everywhere") if self.in_extent.isChecked() else ""
        self._say(_("No matches"), text, anywhere)

    def _message_clicked(self) -> None:
        if self._failed:
            self.reload(self._url)
        else:
            self.in_extent.setChecked(False)

    # ---------- rows ----------

    def _wait_for(self, rows: list[ResultRow]) -> None:
        self._waiting = [(row.title, row, self._result_tip(row)) for row in rows]

    def _add_page(self) -> None:
        """Add the next page of rows when the user is near the end of the list."""
        # The rows added before must have their place, or the end of the list is not known.
        self.catalogs.executeDelayedItemsLayout()
        bar = self.catalogs.verticalScrollBar()
        near = bar.value() + 2 * bar.pageStep() >= bar.maximum()
        if not self._waiting or (self.catalogs.count() and not near):
            return
        page, self._waiting = self._waiting[:CATALOG_PAGE], self._waiting[CATALOG_PAGE:]
        for title, entry, tip in page:
            item = QListWidgetItem(title)
            item.setData(ROLE, entry)
            item.setToolTip(tip)
            self.catalogs.addItem(item)
        if self._waiting:
            # A page can leave a tall list with room at its end.
            self._more.start()

    @staticmethod
    def _result_tip(row: ResultRow) -> str:
        target = row.target
        tip = [html.escape(row.title), html.escape(row.summary), html.escape(target.href)]
        if isinstance(target, IndexRow) and target.description:
            text = target.description
            tip.append(html.escape(text[:300] + ("…" if len(text) > 300 else "")))
        return "<br>".join(part for part in tip if part)

    def _catalog_tip(self, entry: CatalogEntry) -> str:
        tip = [html.escape(entry.title), html.escape(entry.url)]
        if entry.failure_reason:
            tip.append(html.escape(entry.failure_reason))
        notes = registry.deprecation_notes(self._entries, entry)
        tip.extend(html.escape(note) for note in notes)
        return "<br>".join(tip)

    def _chosen(self, item: QListWidgetItem | None) -> None:
        entry = item.data(ROLE) if item is not None else None
        if isinstance(entry, ResultRow):
            self.collection_chosen.emit(entry.target)
        elif isinstance(entry, registry.CatalogEntry):
            self.catalog_chosen.emit(entry)

    # ---------- bookmarks ----------

    def is_favorite(self, href: str) -> bool:
        """Return whether the collection at ``href`` is a favorite."""
        return bookmarks.contains(self.favorites, href)

    def toggle_favorite(self, bookmark: Bookmark) -> None:
        """Add ``bookmark`` to the favorites, or remove it when it is there."""
        self.favorites = bookmarks.toggle(self.favorites, bookmark)
        index_io.save_bookmarks(index_io.FAVORITES_SETTING, self.favorites)
        self._saved_changed()

    def remember(self, bookmark: Bookmark) -> None:
        """Put ``bookmark`` first in the recent collections."""
        self.recent = bookmarks.remember(self.recent, bookmark)
        index_io.save_bookmarks(index_io.RECENT_SETTING, self.recent)
        self._saved_changed()

    def _saved_changed(self) -> None:
        """List the bookmarks again when they show, and update the counts."""
        if self.tabs.current() != PUBLISHERS and not self.searching:
            self.show_catalogs()
        else:
            self._show_counts()

    def _forget(self, name: str, bookmark: Bookmark) -> None:
        if name == FAVORITES:
            self.toggle_favorite(bookmark)
            return
        self.recent = [b for b in self.recent if b.href != bookmark.href]
        index_io.save_bookmarks(index_io.RECENT_SETTING, self.recent)
        self._saved_changed()

    # ---------- menus ----------

    def catalog_menu(self, entry: CatalogEntry) -> QMenu:
        """Return the context menu of a publisher row."""
        return self._browser_menu(entry.url)

    def _browser_menu(self, href: str) -> QMenu:
        menu = QMenu(self.catalogs)
        action = menu.addAction(open_label())
        link = self._browser_link(href)
        action.setEnabled(link is not None)
        if link is not None:
            action.setToolTip(link)
            action.triggered.connect(lambda: open_url(link))
        return menu

    def result_menu(self, row: ResultRow) -> QMenu:
        """Return the context menu of a collection row."""
        target = row.target
        menu = self._browser_menu(target.href)
        if isinstance(target, Bookmark):
            if self.is_favorite(target.href):
                remove = menu.addAction(_("Remove from Favorites"))
                remove.triggered.connect(lambda: self._forget(FAVORITES, target))
            if bookmarks.contains(self.recent, target.href):
                remove = menu.addAction(_("Remove from Recent"))
                remove.triggered.connect(lambda: self._forget(RECENT, target))
        return menu

    def _context(self, position: Any) -> None:
        item = self.catalogs.itemAt(position)
        entry = item.data(ROLE) if item is not None else None
        where = self.catalogs.viewport().mapToGlobal(position)
        if isinstance(entry, registry.CatalogEntry):
            self.catalog_menu(entry).exec(where)
        elif isinstance(entry, ResultRow):
            self.result_menu(entry).exec(where)
