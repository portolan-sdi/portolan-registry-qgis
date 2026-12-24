"""The tree of one publisher's catalog, with the publisher above it.

A collection whose children are all items shows one "N files" row.
"""

from __future__ import annotations

import contextlib
import html
from typing import TYPE_CHECKING

from qgis.PyQt.QtCore import QRect, QSignalBlocker, QSize, Qt, pyqtSignal
from qgis.PyQt.QtGui import QIcon, QPainter, QPalette
from qgis.PyQt.QtWidgets import (
    QFrame,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
)

from portolan_registry_qgis.core.format import excerpt, short_title
from portolan_registry_qgis.core.hrefs import same_href
from portolan_registry_qgis.core.i18n import _, count
from portolan_registry_qgis.core.loadable import ItemFiles, only_items
from portolan_registry_qgis.core.stac import Document, Node
from portolan_registry_qgis.gui import style, widgets
from portolan_registry_qgis.gui.controls import Pane, Rule, scaled
from portolan_registry_qgis.gui.pictures import muted
from portolan_registry_qgis.gui.widgets import (
    ROLE,
    CatalogHeader,
    More,
    is_selected,
    paint_back,
    theme_icon,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from qgis.PyQt.QtCore import QModelIndex

    from portolan_registry_qgis.core.registry import CatalogEntry
    from portolan_registry_qgis.gui.pictures import WorldMap
    from portolan_registry_qgis.qgis_io.documents import DocumentCache

    Opened = Callable[[object, BaseException | None], None]

_KIND_ICONS = {
    "catalog": "mIconFolder",
    "collection": "mIconLayerTree",
    "item": "mIconFile",
}


def kind_icon(kind: str) -> QIcon:
    """Return the icon of a STAC ``kind`` in the QGIS Browser panel, such as "collection"."""
    return theme_icon(_KIND_ICONS.get(kind, _KIND_ICONS["item"]))


def _childless(item: QTreeWidgetItem) -> None:
    item.setChildIndicatorPolicy(
        QTreeWidgetItem.ChildIndicatorPolicy.DontShowIndicatorWhenChildless
    )


# The marks of a row that is closed, and of a row that is open.
_CLOSED = "\u25b8"
_OPEN = "\u25be"
_ARROW = 14


class _NodeDelegate(QStyledItemDelegate):
    """A tree row: its text, in semibold when it is selected, and a chevron in a narrow panel."""

    narrow = False

    def sizeHint(self, option: QStyleOptionViewItem, index: QModelIndex) -> QSize:
        """Return the row size."""
        return QSize(super().sizeHint(option, index).width(), option.fontMetrics.height() + 16)

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        """Draw the row over the background that the tree drew."""
        entry = index.data(ROLE)
        palette = style.theme()
        painter.save()
        rect = option.rect.adjusted(2, 0, -12, 0)
        color = palette.color(QPalette.ColorRole.Text)
        if isinstance(entry, More):
            color = style.link(palette)
        elif not isinstance(entry, (Node, ItemFiles)):
            color = muted(palette)
        painter.setFont(scaled(option.font, strong=is_selected(option)))
        if self.narrow and isinstance(entry, (Node, ItemFiles)):
            painter.setPen(muted(palette))
            painter.drawText(
                rect, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, "\u203a"
            )
            rect.adjust(0, 0, -14, 0)
        painter.setPen(color)
        text = painter.fontMetrics().elidedText(
            str(index.data(Qt.ItemDataRole.DisplayRole) or ""),
            Qt.TextElideMode.ElideRight,
            rect.width(),
        )
        painter.drawText(rect, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, text)
        painter.restore()


class NodeTree(QTreeWidget):
    """A tree that draws each row over its whole width, with small marks to open it."""

    def __init__(self) -> None:
        super().__init__()
        self.setHeaderHidden(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setIndentation(_ARROW + 6)
        self.setMouseTracking(True)
        self.setAnimated(True)
        self.setUniformRowHeights(True)

    def drawRow(self, painter: QPainter, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        """Draw the background of the whole row, then its mark and its text."""
        whole = QStyleOptionViewItem(option)
        whole.rect = QRect(0, option.rect.top(), self.viewport().width(), option.rect.height())
        item = self.itemFromIndex(index)
        state = QStyle.StateFlag
        if item is not None and item.isSelected():
            whole.state |= state.State_Selected
        elif self.underMouse() and whole.rect.contains(
            self.viewport().mapFromGlobal(self.cursor().pos())
        ):
            whole.state |= state.State_MouseOver
        paint_back(painter, whole)
        super().drawRow(painter, option, index)

    def drawBranches(self, painter: QPainter, rect: QRect, index: QModelIndex) -> None:
        """Draw the mark of a row that opens. The tree draws no lines."""
        item = self.itemFromIndex(index)
        if item is None:
            return
        policy = item.childIndicatorPolicy()
        shows = QTreeWidgetItem.ChildIndicatorPolicy.ShowIndicator
        if not item.childCount() and policy != shows:
            return
        painter.save()
        painter.setPen(muted(style.theme()))
        area = QRect(rect.right() - _ARROW - 1, rect.top(), _ARROW, rect.height())
        mark = _OPEN if item.isExpanded() else _CLOSED
        painter.drawText(area, Qt.AlignmentFlag.AlignCenter, mark)
        painter.restore()


class CatalogTree(Pane):
    """Show the tree of one publisher's catalog, and emit the chosen node."""

    # Emits (href, title, item) when the current row is a node or an
    # "N files" row.
    node_chosen = pyqtSignal(str, str, object)
    # Emits when the user clicks a node, also the current one.
    node_opened = pyqtSignal()

    def __init__(self, world: WorldMap, documents: DocumentCache) -> None:
        super().__init__("side")
        self._documents = documents
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self.header = CatalogHeader(world)
        layout.addWidget(self.header)

        layout.addWidget(Rule())
        self.tree = NodeTree()
        self._delegate = _NodeDelegate(self.tree)
        self.tree.setItemDelegate(self._delegate)
        layout.addSpacing(4)
        layout.addWidget(self.tree, 1)
        self.tree.itemClicked.connect(self._tree_clicked)
        self.tree.itemActivated.connect(self._tree_clicked)
        self.tree.itemExpanded.connect(self._expand)
        self.tree.currentItemChanged.connect(self._node_chosen)
        # Counts the catalogs shown and the reveals started. A reveal stops when
        # another catalog replaces its tree, or when a newer reveal starts.
        self._shown = 0
        self._header_chosen = False
        # The row of the open dataset. A row that lists more pages can be current instead.
        self.open_row: QTreeWidgetItem | None = None

    def set_narrow(self, *, narrow: bool) -> None:
        """Draw the tree as a screen of its own, or as a sidebar."""
        self._delegate.narrow = narrow
        fill = "page" if narrow else "side"
        self.set_fill(fill)
        self.header.info.setVisible(narrow)
        self.mark_header(chosen=self._header_chosen)
        self.tree.viewport().update()

    def mark_header(self, *, chosen: bool) -> None:
        """Mark the publisher as the open page, or remove the mark."""
        self._header_chosen = chosen
        plain = "page" if self._delegate.narrow else "side"
        self.header.set_fill("wash" if chosen and not self._delegate.narrow else plain)

    def show_entry(self, entry: CatalogEntry) -> None:
        """Show ``entry`` in the header, and empty the tree for its catalog."""
        self._shown += 1
        self.header.show_entry(entry)
        self.open_row = None
        self.tree.clear()

    def reveal(self, root: str, path: tuple[str, ...], done: Callable[[bool], None]) -> None:
        """Open the rows along ``path`` below the catalog at ``root``, and select the last.

        ``done`` gets True when every href of ``path`` has a row. Else the
        deepest row found is selected, and ``done`` gets False.
        """
        self._shown += 1
        shown = self._shown

        def ready(document: object, _error: BaseException | None) -> None:
            if shown != self._shown:
                return
            if not isinstance(document, Document) or not path:
                done(False)
                return
            self._reveal_step(None, path, done, shown)

        self._documents.open(root, ready)

    def stop_reveal(self) -> None:
        """Drop a reveal that still reads, because the user chose another page."""
        self._shown += 1

    def _reveal_step(
        self,
        parent: QTreeWidgetItem | None,
        path: tuple[str, ...],
        done: Callable[[bool], None],
        shown: int,
    ) -> None:
        item = self._child_for(parent, path[0])
        if item is None:
            if parent is not None:
                self.tree.setCurrentItem(parent)
            done(False)
            return
        if len(path) == 1:
            self.tree.setCurrentItem(item)
            self.tree.scrollToItem(item)
            done(True)
            return
        node = item.data(0, ROLE)
        item.setExpanded(True)

        def opened(document: object, _error: BaseException | None) -> None:
            if shown != self._shown:
                return
            with contextlib.suppress(RuntimeError):
                if isinstance(document, Document):
                    self._reveal_step(item, path[1:], done, shown)
                    return
                self.tree.setCurrentItem(item)
                done(False)

        self._documents.open(node.href, opened)

    def _children(self, parent: QTreeWidgetItem | None) -> list[QTreeWidgetItem]:
        if parent is None:
            return [self.tree.topLevelItem(i) for i in range(self.tree.topLevelItemCount())]
        return [parent.child(i) for i in range(parent.childCount())]

    def _child_for(self, parent: QTreeWidgetItem | None, href: str) -> QTreeWidgetItem | None:
        """Return the row of ``href`` under ``parent``, and list more pages until it shows."""
        while True:
            children = self._children(parent)
            for child in children:
                node = child.data(0, ROLE)
                if isinstance(node, Node) and same_href(node.href, href):
                    return child
            more = next((c for c in children if isinstance(c.data(0, ROLE), More)), None)
            if more is None:
                return None
            self._tree_clicked(more)

    @staticmethod
    def path_of(item: QTreeWidgetItem | None) -> tuple[str, ...]:
        """Return the hrefs of the nodes from the top of the tree down to ``item``."""
        hrefs = []
        while item is not None:
            node = item.data(0, ROLE)
            if isinstance(node, Node):
                hrefs.append(node.href)
            item = item.parent()
        return tuple(reversed(hrefs))

    def fill(self, parent: QTreeWidgetItem | None, document: Document) -> None:
        """List ``document``'s children under ``parent``, or at the top of the tree.

        When every child is an item, one row stands for all of them. A
        collection of many image tiles would otherwise fill the tree.
        """
        if not only_items(document):
            self._add_nodes(parent, document.children)
            return
        files = ItemFiles(document.href, document.title, len(document.children))
        row = QTreeWidgetItem([count("{n} file", "{n} files", files.count)])
        row.setData(0, ROLE, files)
        tip = _("Choose {title} to add or download these files")
        row.setToolTip(0, tip.format(title=html.escape(document.title)))
        if parent is None:
            self.tree.addTopLevelItem(row)
        else:
            parent.addChild(row)

    @staticmethod
    def _node_item(node: Node, above: str) -> QTreeWidgetItem:
        """Return the row of ``node``, whose parent has the title ``above``."""
        item = QTreeWidgetItem([short_title(node.title, above)])
        item.setData(0, ROLE, node)
        item.setToolTip(0, html.escape(node.title) + "<br>" + html.escape(node.href))
        if node.kind != "item":
            item.setChildIndicatorPolicy(QTreeWidgetItem.ChildIndicatorPolicy.ShowIndicator)
        return item

    def _add_nodes(self, parent: QTreeWidgetItem | None, nodes: tuple[Node, ...]) -> None:
        """Add one page of ``nodes``, and a row that lists the rest."""
        page = widgets.NODE_PAGE
        holder = parent.data(0, ROLE) if parent is not None else None
        above = holder.title if isinstance(holder, Node) else ""
        items = [self._node_item(node, above) for node in nodes[:page]]
        rest = nodes[page:]
        if rest:
            more = More(rest)
            row = QTreeWidgetItem([more.label(page)])
            row.setData(0, ROLE, more)
            row.setToolTip(
                0, count("This level lists {n} more", "This level lists {n} more", len(rest))
            )
            items.append(row)
        if parent is None:
            self.tree.addTopLevelItems(items)
        else:
            parent.addChildren(items)
        for item in items:
            node = item.data(0, ROLE)
            if isinstance(node, Node) and node.kind != "item":
                self._documents.open(node.href, self._decorate(item), quiet=True)

    def _tree_clicked(self, item: QTreeWidgetItem | None, _column: int = 0) -> None:
        if item is None:
            return
        more = item.data(0, ROLE)
        if not isinstance(more, More):
            if isinstance(more, (Node, ItemFiles)):
                # A click on the open row is a choice too.
                self.stop_reveal()
                self.node_opened.emit()
            return
        if self.tree.currentItem() is item:
            # Else Qt moves to the row beside it, which opens that dataset.
            # The view stays at the rows that the user asks for.
            self.tree.setAutoScroll(False)
            with QSignalBlocker(self.tree):
                self.tree.setCurrentItem(self.open_row)
            self.tree.setAutoScroll(True)
        parent = item.parent()
        if parent is None:
            self.tree.takeTopLevelItem(self.tree.indexOfTopLevelItem(item))
        else:
            parent.removeChild(item)
        self._add_nodes(parent, more.rest)

    @staticmethod
    def _decorate(item: QTreeWidgetItem) -> Opened:
        """Return a callback that shows a read child's summary, and whether it can open."""

        def opened(document: object, _error: BaseException | None) -> None:
            if not isinstance(document, Document):
                return
            with contextlib.suppress(RuntimeError):
                if document.description:
                    item.setToolTip(0, excerpt(document.description))
                if not document.children:
                    _childless(item)

        return opened

    def _expand(self, item: QTreeWidgetItem) -> None:
        node = item.data(0, ROLE)
        if not isinstance(node, Node) or item.data(1, ROLE):
            return
        item.setData(1, ROLE, True)
        loading = QTreeWidgetItem([_("Reading…")])
        loading.setFlags(Qt.ItemFlag.NoItemFlags)
        item.addChild(loading)

        def opened(document: object, error: BaseException | None) -> None:
            item.takeChildren()
            if not isinstance(document, Document):
                item.setData(1, ROLE, False)
                reason = _("Could not read: {error}").format(error=error)
                failed = QTreeWidgetItem([reason])
                failed.setToolTip(0, html.escape(reason))
                failed.setFlags(Qt.ItemFlag.NoItemFlags)
                item.addChild(failed)
                return
            self.fill(item, document)
            if not document.children:
                _childless(item)

        self._documents.open(node.href, opened)

    def _node_chosen(self, item: QTreeWidgetItem | None, _previous: object = None) -> None:
        node = item.data(0, ROLE) if item is not None else None
        if item is None:
            self.open_row = None
        if isinstance(node, (Node, ItemFiles)):
            self.open_row = item
            self.stop_reveal()
            self.node_chosen.emit(node.href, node.title, item)
