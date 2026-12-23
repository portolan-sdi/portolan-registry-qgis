"""The first page of the left pane: the registry's publishers and collections.

An empty box lists the Favorites, the Recent collections, and the publishers.
Text or dates list the collections of the registry's collection index. Without
the index, the box filters the publishers.
"""

from __future__ import annotations

import contextlib
import html
from typing import TYPE_CHECKING, Any

from qgis.PyQt.QtCore import Qt, QTimer, pyqtSignal
from qgis.PyQt.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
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
from portolan_registry_qgis.core.format import collection_summary
from portolan_registry_qgis.core.hrefs import same_href
from portolan_registry_qgis.core.i18n import _, count, ngettext, number
from portolan_registry_qgis.gui.dates import DatesButton
from portolan_registry_qgis.gui.loading import duckdb_ready
from portolan_registry_qgis.gui.pictures import muted
from portolan_registry_qgis.gui.widgets import (
    ROLE,
    CatalogDelegate,
    More,
    ResultRow,
    Section,
    open_label,
    open_url,
)
from portolan_registry_qgis.qgis_io import index as index_io
from portolan_registry_qgis.qgis_io.canvas import canvas_bbox
from portolan_registry_qgis.qgis_io.network import fetch_json, run_task

if TYPE_CHECKING:
    from collections.abc import Callable

    from portolan_registry_qgis.core.dates import DateRange
    from portolan_registry_qgis.core.registry import CatalogEntry
    from portolan_registry_qgis.gui.pictures import ImageCache, WorldMap
    from portolan_registry_qgis.qgis_io.log import Messages

# The list shows this many rows, then a row that shows the next page.
CATALOG_PAGE = 25
# The search waits this long after a keystroke, so fast typing searches once.
SEARCH_DELAY_MS = 150
# A failure note shows at most this many characters of the reason.
_REASON_LENGTH = 160
# The links of the note under the search box.
_INSTALL_LINK = "install"
_RETRY_LINK = "retry"
FAVORITES = "favorites"
RECENT = "recent"


def result_row(row: IndexRow, catalog_title: str) -> ResultRow:
    """Return the list row of a search result."""
    summary = collection_summary(catalog_title, row.license, row.years)
    return ResultRow(row.title, summary, row.bbox, row)


def bookmark_row(bookmark: Bookmark) -> ResultRow:
    """Return the list row of a favorite or recent collection."""
    return ResultRow(bookmark.title, bookmark.catalog_title, None, bookmark)


class RegistryList(QWidget):
    """List the registry's publishers and collections, and emit the one the user chooses."""

    # Emits the CatalogEntry of the publisher the user chooses.
    catalog_chosen = pyqtSignal(object)
    # Emits the IndexRow or Bookmark of the collection the user chooses.
    collection_chosen = pyqtSignal(object)
    # Emits the new DateRange, or None, when the user changes the dates.
    dates_changed = pyqtSignal(object)

    def __init__(
        self,
        iface: Any,
        images: ImageCache,
        world: WorldMap,
        messages: Messages,
        browser_link: Callable[[str | None], str | None],
    ) -> None:
        super().__init__()
        self._iface = iface
        self._messages = messages
        self._browser_link = browser_link
        self._entries: list[CatalogEntry] = []
        self._index_url: str | None = None
        self._index: list[IndexRow] | None = None
        self._index_problem: str | None = None
        self._index_reading = False
        self._dates: DateRange | None = None
        self.favorites = index_io.load_bookmarks(index_io.FAVORITES_SETTING)
        self.recent = index_io.load_bookmarks(index_io.RECENT_SETTING)
        self._open = {FAVORITES: True, RECENT: False}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 0, 0)
        layout.setSpacing(6)
        self.search = QLineEdit()
        self.search.setClearButtonEnabled(True)
        layout.addWidget(self.search)

        self.note = QLabel()
        self.note.setWordWrap(True)
        self.note.setTextFormat(Qt.TextFormat.RichText)
        self.note.setVisible(False)
        layout.addWidget(self.note)

        filters = QHBoxLayout()
        filters.setSpacing(8)
        self.in_extent = QCheckBox(_("In map extent"))
        self.in_extent.setToolTip(_("Show only data that overlaps the map"))
        self.dates_button = DatesButton(self)
        self.dates_button.setVisible(False)
        self.shown = QLabel()
        filters.addWidget(self.in_extent)
        filters.addWidget(self.dates_button)
        filters.addStretch(1)
        filters.addWidget(self.shown)
        layout.addLayout(filters)

        self.catalogs = QListWidget()
        self.catalogs.setFrameShape(QFrame.Shape.NoFrame)
        self.catalogs.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.catalogs.setMouseTracking(True)
        # Rows grow when a title wraps, so they follow the panel's width.
        self.catalogs.setResizeMode(QListWidget.ResizeMode.Adjust)
        self.catalogs.setItemDelegate(CatalogDelegate(self.catalogs, images, world))
        self.catalogs.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        layout.addWidget(self.catalogs, 1)
        self._typing = QTimer(self)
        self._typing.setSingleShot(True)
        self._typing.setInterval(SEARCH_DELAY_MS)
        self._show_search_hint()
        self._connect()

    def _connect(self) -> None:
        self.search.textChanged.connect(self._text_changed)
        self._typing.timeout.connect(self.show_catalogs)
        self.in_extent.toggled.connect(self.show_catalogs)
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
        self.catalogs.clear()
        self.shown.clear()
        self._index = None
        self._index_url = None
        self._index_problem = None
        self._placeholder(_("Reading the Portolan registry…"))
        self._show_search_hint()

        def read(_task: object) -> tuple[list[CatalogEntry], str | None]:
            document = fetch_json(url)
            return registry.parse_registry(document, url), registry.parse_registry_index(
                document, url
            )

        run_task(_("Read the Portolan registry"), read, self._registry_read)

    def _registry_read(self, result: object, error: BaseException | None) -> None:
        if error is not None or not isinstance(result, tuple):
            self.catalogs.clear()
            self._placeholder(
                _("Could not read the Portolan registry. Check the connection, then reload.")
            )
            self._messages.warn(
                _("Could not read the Portolan registry: {error}").format(error=error)
            )
            return
        entries, index_url = result
        self._index_url = index_url
        self.entries = entries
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
        self.note.setStyleSheet(f"color: {muted(self.palette()).name()};")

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
        """List the collections that match the search, else the publishers that pass the filters."""
        self._typing.stop()
        bbox = canvas_bbox(self._iface.mapCanvas()) if self.in_extent.isChecked() else None
        self.catalogs.clear()
        if self.searching and self._index is not None:
            self._show_collections(self._index, bbox)
            return
        text = self.search.text()
        if not text.strip():
            self._list_bookmarks(FAVORITES, _("Favorites"), self.favorites)
            self._list_bookmarks(RECENT, _("Recent"), self.recent)
        shown = registry.filter_entries(self._entries, text, bbox=bbox)
        self._list_catalogs(shown)
        total = len(self._entries)
        if len(shown) == total:
            self.shown.setText(count("{n} publisher", "{n} publishers", total))
        else:
            # Translators: {shown} publishers pass the filters, of {n} in the registry.
            of_total = ngettext("{shown} of {n} publisher", "{shown} of {n} publishers", total)
            self.shown.setText(of_total.format(shown=number(len(shown)), n=number(total)))
        self.shown.setStyleSheet(f"color: {muted(self.palette()).name()};")
        if not shown and self._entries:
            self._placeholder(_("No publisher matches these filters."))

    def _show_collections(self, rows: list[IndexRow], bbox: Any) -> None:
        titles = catalog_index.catalog_titles(rows, ((e.url, e.title) for e in self._entries))
        found = catalog_index.search(rows, self.search.text(), titles, bbox, self._dates)
        self._list_results([result_row(row, titles.get(row.catalog_href, "")) for row in found])
        catalogs = len({row.catalog_href for row in found})
        collections = count("{n} collection", "{n} collections", len(found))
        publishers = count("{n} publisher", "{n} publishers", catalogs)
        # Translators: {collections} match the search, in {publishers}. Both hold a number.
        text = _("{collections} in {publishers}")
        self.shown.setText(text.format(collections=collections, publishers=publishers))
        self.shown.setStyleSheet(f"color: {muted(self.palette()).name()};")
        if not found:
            self._placeholder(_("No collection matches these filters."))

    # ---------- rows ----------

    def _list_bookmarks(self, name: str, label: str, saved: list[Bookmark]) -> None:
        if not saved:
            return
        is_open = self._open[name]
        heading = Section(name, f"{label} ({number(len(saved))})", is_open)
        item = QListWidgetItem(heading.label)
        item.setData(ROLE, heading)
        item.setToolTip(_("Show or hide these collections"))
        self.catalogs.addItem(item)
        if is_open:
            for bookmark in saved:
                self._add_result(bookmark_row(bookmark))

    def _list_results(self, rows: list[ResultRow]) -> None:
        """Add one page of collection ``rows``, and a row that lists the rest."""
        for row in rows[:CATALOG_PAGE]:
            self._add_result(row)
        rest = rows[CATALOG_PAGE:]
        if rest:
            more = More(tuple(rest))
            item = QListWidgetItem(more.label(CATALOG_PAGE, "collection"))
            item.setData(ROLE, more)
            self.catalogs.addItem(item)

    def _add_result(self, row: ResultRow) -> None:
        item = QListWidgetItem(row.title)
        item.setData(ROLE, row)
        target = row.target
        tip = [html.escape(row.title), html.escape(row.summary), html.escape(target.href)]
        if isinstance(target, IndexRow) and target.description:
            text = target.description
            tip.append(html.escape(text[:300] + ("…" if len(text) > 300 else "")))
        item.setToolTip("<br>".join(part for part in tip if part))
        self.catalogs.addItem(item)

    def _list_catalogs(self, entries: list[CatalogEntry]) -> None:
        """Add one page of ``entries``, and a row that lists the rest."""
        for entry in entries[:CATALOG_PAGE]:
            item = QListWidgetItem(entry.title)
            item.setData(ROLE, entry)
            tip = [html.escape(entry.title), html.escape(entry.url)]
            if entry.failure_reason:
                tip.append(html.escape(entry.failure_reason))
            notes = registry.deprecation_notes(self._entries, entry)
            tip.extend(html.escape(note) for note in notes)
            item.setToolTip("<br>".join(tip))
            self.catalogs.addItem(item)
        rest = entries[CATALOG_PAGE:]
        if rest:
            more = More(tuple(rest))
            item = QListWidgetItem(more.label(CATALOG_PAGE, "publisher"))
            item.setData(ROLE, more)
            self.catalogs.addItem(item)

    def _placeholder(self, text: str) -> None:
        item = QListWidgetItem(text)
        item.setFlags(Qt.ItemFlag.NoItemFlags)
        self.catalogs.addItem(item)

    def _chosen(self, item: QListWidgetItem | None) -> None:
        entry = item.data(ROLE) if item is not None else None
        if isinstance(entry, More):
            self.catalogs.takeItem(self.catalogs.row(item))
            if entry.rest and isinstance(entry.rest[0], ResultRow):
                self._list_results(list(entry.rest))
            else:
                self._list_catalogs(list(entry.rest))
        elif isinstance(entry, Section):
            self._open[entry.name] = not entry.is_open
            self.show_catalogs()
        elif isinstance(entry, ResultRow):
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
        if not self.searching:
            self.show_catalogs()

    def remember(self, bookmark: Bookmark) -> None:
        """Put ``bookmark`` first in the recent collections."""
        self.recent = bookmarks.remember(self.recent, bookmark)
        index_io.save_bookmarks(index_io.RECENT_SETTING, self.recent)
        if not self.searching:
            self.show_catalogs()

    def _forget(self, name: str, bookmark: Bookmark) -> None:
        if name == FAVORITES:
            self.toggle_favorite(bookmark)
            return
        self.recent = [b for b in self.recent if b.href != bookmark.href]
        index_io.save_bookmarks(index_io.RECENT_SETTING, self.recent)
        self.show_catalogs()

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
