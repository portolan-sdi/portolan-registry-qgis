"""Item delegates and small widgets that draw the panel's pictures."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from qgis.core import QgsApplication
from qgis.PyQt.QtCore import QRect, QRectF, QSize, Qt, QUrl, pyqtSignal
from qgis.PyQt.QtGui import (
    QColor,
    QDesktopServices,
    QFontMetrics,
    QIcon,
    QPainter,
    QPainterPath,
    QPalette,
)
from qgis.PyQt.QtWidgets import (
    QHBoxLayout,
    QSizePolicy,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QVBoxLayout,
    QWidget,
)

from portolan_registry_qgis.core.format import catalog_summary, human_size, makers_label
from portolan_registry_qgis.core.i18n import N_, _, ngettext, number
from portolan_registry_qgis.core.registry import CatalogEntry
from portolan_registry_qgis.gui import style
from portolan_registry_qgis.gui.controls import Elide, Pane, quiet, scaled
from portolan_registry_qgis.gui.pictures import (
    WARNING,
    ExtentPicture,
    Picture,
    WorldMap,
    cover,
    is_dark,
    muted,
    paint_extent,
    pixmap,
)

if TYPE_CHECKING:
    from qgis.PyQt.QtCore import QModelIndex

    from portolan_registry_qgis.core.stac import Bbox

ROLE = Qt.ItemDataRole.UserRole
# File rows keep the text of their second line and their size here, for AssetDelegate.
DETAIL_ROLE = Qt.ItemDataRole.UserRole + 1
# Asset rows keep True here when a layer in the project already reads the file.
ON_MAP_ROLE = Qt.ItemDataRole.UserRole + 2
# Item rows of the file list keep True here, so a new list of items replaces them.
ITEM_ROW_ROLE = Qt.ItemDataRole.UserRole + 3
# The tree and the file list show this many rows, then a row that shows the
# next page. The tree reads the child documents of each page it shows, to know
# which rows can open.
NODE_PAGE = 50
# Marks a link that leaves QGIS.
EXTERNAL = "\u2197"

# The registry statuses a catalog row shows. A row does not show "valid".
# An unlisted status shows as the registry wrote it.
_STATUSES = {
    # Translators: A catalog status. The registry has not checked the catalog recently.
    "stale": N_("Stale"),
    # Translators: A catalog status. The registry gives no status.
    "unknown": N_("Unknown"),
}


def theme_icon(name: str) -> QIcon:
    """Return the QGIS theme icon ``name``, such as "mActionAddLayer"."""
    return QgsApplication.getThemeIcon(f"/{name}.svg")


def open_label() -> str:
    """Return the text of the action that opens the Portolan browser."""
    # Translators: {arrow} is an arrow that marks a link that leaves QGIS.
    return _("Open in Portolan browser {arrow}").format(arrow=EXTERNAL)


def open_url(url: str) -> None:
    """Open ``url`` in the system's web browser."""
    QDesktopServices.openUrl(QUrl(url))


def status_label(status: str) -> str:
    """Return the text a catalog row shows for a registry status."""
    label = _STATUSES.get(status)
    return _(label) if label else status.capitalize()


def catalog_label(entry: CatalogEntry) -> str | None:
    """Return the labels of a catalog row, or None for a valid catalog in service."""
    labels = []
    if entry.deprecated:
        # Translators: A catalog label. The publisher asked to deprecate the catalog.
        labels.append(_("Deprecated"))
    if entry.status != "valid":
        labels.append(status_label(entry.status))
    return "  ".join(labels) or None


@dataclass(frozen=True)
class ResultRow:
    """A collection row in the publisher list: a search result or a bookmark.

    ``target`` is the ``IndexRow`` or ``Bookmark`` that a click opens.
    ``cells`` holds the texts at the right of a wide row.
    """

    title: str
    summary: str
    bbox: Bbox | None
    target: Any
    cells: tuple[str, ...] = ()


@dataclass(frozen=True)
class More:
    """The rows a list holds back. Its row shows the next page when clicked."""

    rest: tuple[Any, ...]

    def label(self, page: int, *, items: bool = False) -> str:
        """Return the row's text. ``items`` says that the rows are the items of a collection."""
        total = len(self.rest)
        if items:
            text = ngettext(
                "Show {shown} more of {total} item", "Show {shown} more of {total} items", total
            )
        else:
            text = _("Show {shown} more of {total}")
        return text.format(shown=number(min(page, total)), total=number(total))


# ---------- drawing ----------

_LEFT = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
_RIGHT = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter


def is_selected(option: QStyleOptionViewItem) -> bool:
    """Return whether the row of ``option`` is selected."""
    return bool(option.state & QStyle.StateFlag.State_Selected)


def paint_back(painter: QPainter, option: QStyleOptionViewItem) -> None:
    """Draw the background of a selected row, or of the row under the pointer."""
    if is_selected(option):
        painter.fillRect(option.rect, style.wash(style.theme()))
    elif option.state & QStyle.StateFlag.State_MouseOver:
        painter.fillRect(option.rect, style.hover(style.theme()))


@dataclass(frozen=True)
class _Words:
    """The two lines of a row: the title, the second line, and a warning before it."""

    title: str
    detail: str
    warning: str | None = None


def _two_lines(painter: QPainter, option: QStyleOptionViewItem, area: QRect, words: _Words) -> None:
    """Draw a title in semibold and a muted line below it, in the middle of ``area``."""
    strong = scaled(option.font, strong=True)
    title_metrics, metrics = QFontMetrics(strong), QFontMetrics(option.font)
    detail = words.detail or words.warning
    height = title_metrics.height() + (metrics.height() + 1 if detail else 0)
    top = area.center().y() - height // 2 + 1
    line = QRect(area.left(), top, area.width(), title_metrics.height())
    painter.setFont(strong)
    painter.setPen(style.theme().color(QPalette.ColorRole.Text))
    painter.drawText(line, _LEFT, title_metrics.elidedText(words.title, style.ELIDE, area.width()))
    if not detail:
        return
    painter.setFont(option.font)
    line = QRect(area.left(), line.bottom() + 2, area.width(), metrics.height())
    if words.warning:
        painter.setPen(WARNING)
        painter.drawText(line, _LEFT, words.warning)
        line.adjust(metrics.horizontalAdvance(words.warning + "  "), 0, 0, 0)
    painter.setPen(muted(style.theme()))
    painter.drawText(
        line, _LEFT, metrics.elidedText(words.detail, style.ELIDE, max(0, line.width()))
    )


def _logo(
    painter: QPainter, area: QRect, picture: Picture, palette: QPalette, text: QColor
) -> None:
    """Draw a logo in the middle of ``area``, on a light chip in a dark theme."""
    ratio = painter.device().devicePixelRatioF() if painter.device() else 1.0
    image = pixmap(picture, area.size(), text, ratio)
    size = image.size() / ratio
    target = QRect(
        area.center().x() - size.width() // 2,
        area.center().y() - size.height() // 2,
        size.width(),
        size.height(),
    )
    if is_dark(palette) and not picture.monochrome:
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#fcfcfa"))
        painter.drawRoundedRect(QRectF(target).adjusted(-2, -2, 2, 2), 3, 3)
    painter.drawPixmap(target, image)


# ---------- the publisher list ----------

# The widths of the cells at the right of a publisher row and of a search result.
CATALOG_CELLS = (96, 80)
RESULT_CELLS = (90, 120)
_GAP = 14


class CatalogDelegate(QStyledItemDelegate):
    """A row of the publisher list: the extent map, two lines of text, and the cells at the right.

    A narrow list draws a smaller map and no cells.
    """

    def __init__(self, view: Any, world: WorldMap) -> None:
        super().__init__(view)
        self.narrow = False
        self._world = world
        world.ready.connect(view.viewport().update)

    def _tile(self) -> QSize:
        return QSize(48, 36) if self.narrow else QSize(60, 42)

    def sizeHint(self, option: QStyleOptionViewItem, index: QModelIndex) -> QSize:
        """Return the row size."""
        del index
        text = QFontMetrics(scaled(option.font, strong=True)).height()
        text += QFontMetrics(option.font).height() + 1
        return QSize(0, max(self._tile().height(), text) + 19)

    def _words(self, entry: CatalogEntry | ResultRow) -> _Words:
        if isinstance(entry, ResultRow):
            return _Words(entry.title, entry.summary)
        who = makers_label(entry.producers) or ", ".join(entry.licenses)
        return _Words(entry.title, who, catalog_label(entry))

    def _cells(self, entry: CatalogEntry | ResultRow) -> list[tuple[str, int]]:
        """Return the text and the width of each cell, from the left."""
        if self.narrow:
            return []
        if isinstance(entry, ResultRow):
            return list(zip(entry.cells, RESULT_CELLS, strict=False))
        held = number(entry.collection_count) if entry.collection_count is not None else ""
        return list(zip((held, human_size(entry.total_size_bytes)), CATALOG_CELLS, strict=True))

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        """Draw the row."""
        entry = index.data(ROLE)
        if not isinstance(entry, (CatalogEntry, ResultRow)):
            return
        painter.save()
        paint_back(painter, option)
        rect = option.rect.adjusted(style.NARROW_MARGIN, 0, -style.NARROW_MARGIN, -1)
        size = self._tile()
        top = rect.center().y() - size.height() / 2 + 0.5
        tile = QRectF(rect.left(), top, size.width(), size.height())
        paint_extent(
            painter, tile, ExtentPicture(entry.bbox, self._world, style.theme(), radius=5.0)
        )
        right = rect.right() + 1
        painter.setFont(option.font)
        painter.setPen(muted(style.theme()))
        for text, width in reversed(self._cells(entry)):
            cell = QRect(right - width, rect.top(), width, rect.height())
            painter.drawText(cell, _RIGHT, option.fontMetrics.elidedText(text, style.ELIDE, width))
            right -= width + _GAP
        left = rect.left() + size.width() + _GAP
        area = QRect(left, rect.top(), max(0, right - left), rect.height())
        _two_lines(painter, option, area, self._words(entry))
        painter.fillRect(
            QRect(rect.left(), option.rect.bottom(), rect.width(), 1),
            style.hairline(style.theme()),
        )
        painter.restore()


class ColumnHeads(QWidget):
    """The names of the two cells of a publisher row, above the list."""

    def __init__(self, view: Any) -> None:
        super().__init__()
        self._view = view
        self.setFixedHeight(self.fontMetrics().height() + 8)

    def paintEvent(self, _event: object) -> None:
        """Draw the names over their cells, and the line above the first row."""
        painter = QPainter(self)
        margin = style.NARROW_MARGIN
        right = self._view.viewport().width() - margin
        painter.setPen(muted(style.theme()))
        painter.setFont(scaled(self.font(), 0.92))
        names = (_("Collections"), _("Size"))
        for name, width in reversed(list(zip(names, CATALOG_CELLS, strict=True))):
            painter.drawText(QRect(right - width, 0, width, self.height() - 6), _RIGHT, name)
            right -= width + _GAP
        line = QRect(margin, self.height() - 1, self._view.viewport().width() - 2 * margin, 1)
        painter.fillRect(line, style.hairline(style.theme()))
        painter.end()


# ---------- the file list ----------


class AssetDelegate(QStyledItemDelegate):
    """A file row: its name, a second line, its size, and a mark when it is on the map."""

    # The room between the edge of the list and the text, set to the margin of the panel.
    margin = style.WIDE_MARGIN

    def sizeHint(self, option: QStyleOptionViewItem, index: QModelIndex) -> QSize:
        """Return the row size."""
        del index
        text = QFontMetrics(scaled(option.font, strong=True)).height()
        return QSize(0, text + QFontMetrics(option.font).height() + 20)

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        """Draw the row."""
        painter.save()
        paint_back(painter, option)
        rect = option.rect.adjusted(self.margin, 0, -self.margin, -1)
        title = str(index.data(Qt.ItemDataRole.DisplayRole) or "")
        detail, size = index.data(DETAIL_ROLE) or ("", "")
        painter.setFont(option.font)
        if isinstance(index.data(ROLE), More):
            painter.setPen(style.link(style.theme()))
            painter.drawText(rect, _LEFT, title)
            painter.restore()
            return
        metrics = option.fontMetrics
        right = rect.right() + 1
        painter.setPen(muted(style.theme()))
        # Translators: The mark of a file that a layer on the map reads already.
        mark = _("\u2713 On map") if index.data(ON_MAP_ROLE) else ""
        for text, least in ((size, 74), (mark, 0)):
            width = max(least, metrics.horizontalAdvance(text))
            if text or least:
                painter.drawText(
                    QRect(right - width, rect.top(), width, rect.height()), _RIGHT, text
                )
                right -= width + 10
        area = QRect(rect.left(), rect.top(), max(0, right - rect.left()), rect.height())
        _two_lines(painter, option, area, _Words(title, detail))
        painter.fillRect(
            QRect(rect.left(), option.rect.bottom(), rect.width(), 1),
            style.hairline(style.theme()),
        )
        painter.restore()


# ---------- pictures ----------


class ExtentTile(QWidget):
    """A fixed-size extent map."""

    def __init__(self, world: WorldMap, size: QSize, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._world = world
        self._bbox: Bbox | None = None
        self.setFixedSize(size)
        world.ready.connect(self.update)

    def set_bbox(self, bbox: Bbox | None) -> None:
        """Show ``bbox``."""
        self._bbox = bbox
        self.update()

    def paintEvent(self, _event: object) -> None:
        """Draw the picture."""
        painter = QPainter(self)
        picture = ExtentPicture(self._bbox, self._world, style.theme(), radius=5.0)
        paint_extent(painter, QRectF(self.rect()), picture)
        painter.end()


class HeroView(QWidget):
    """The chosen node's thumbnail, or a map of its extent when it has none.

    The picture and the map do not show together. ``painted_extent`` tells
    whether the last paint drew the map.
    """

    def __init__(self, world: WorldMap, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._world = world
        self._bbox: Bbox | None = None
        self._picture: Picture | None = None
        self.painted_extent = False
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.set_narrow(narrow=False)
        world.ready.connect(self.update)

    def set_narrow(self, *, narrow: bool) -> None:
        """Take the height for a narrow panel, or for a wide one."""
        self.setFixedHeight(150 if narrow else 200)

    def show_extent(self, bbox: Bbox | None, picture: Picture | None = None) -> None:
        """Show ``bbox``, or ``picture`` instead when there is one."""
        self._bbox = bbox
        self._picture = picture
        self.update()

    def set_picture(self, picture: Picture | None) -> None:
        """Show ``picture`` instead of the extent."""
        self._picture = picture
        self.update()

    @property
    def has_picture(self) -> bool:
        """Whether a thumbnail shows."""
        return self._picture is not None

    def paintEvent(self, _event: object) -> None:
        """Draw the picture, cropped to fill the view."""
        painter = QPainter(self)
        rect = QRectF(self.rect())
        palette = style.theme()
        self.painted_extent = self._picture is None
        if self._picture is None:
            extent = ExtentPicture(self._bbox, self._world, palette, min_span=40.0, radius=8.0)
            paint_extent(painter, rect, extent)
            painter.end()
            return
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        clip = QPainterPath()
        clip.addRoundedRect(rect, 8, 8)
        painter.setClipPath(clip)
        painter.fillRect(rect, style.hover(palette))
        if self._picture.monochrome:
            _logo(
                painter,
                self.rect().adjusted(16, 16, -16, -16),
                self._picture,
                palette,
                palette.color(QPalette.ColorRole.Text),
            )
        else:
            painter.drawPixmap(
                self.rect(), cover(self._picture, self.size(), self.devicePixelRatioF())
            )
        painter.end()


class LogoView(QWidget):
    """A logo at a fixed height, on a light chip in a dark theme."""

    def __init__(self, height: int, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._picture: Picture | None = None
        self._side = height
        self.setFixedSize(height, height)

    def set_picture(self, picture: Picture) -> None:
        """Show ``picture``. A wide logo takes up to twice the height."""
        self._picture = picture
        image = picture.image
        wide = image.width() / max(1, image.height())
        self.setFixedWidth(int(self._side * min(2.0, max(1.0, wide))))
        self.update()

    def paintEvent(self, _event: object) -> None:
        """Draw the logo."""
        if self._picture is None:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        palette = style.theme()
        area = self.rect().adjusted(2, 2, -2, -2) if is_dark(palette) else self.rect()
        _logo(painter, area, self._picture, palette, palette.color(QPalette.ColorRole.Text))
        painter.end()


class CatalogHeader(Pane):
    """The open publisher: its logo or its extent, its title, and its facts.

    A click shows the page of the publisher.
    """

    clicked = pyqtSignal()

    def __init__(self, world: WorldMap, parent: QWidget | None = None) -> None:
        super().__init__("side", parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setToolTip(_("Show the publisher's details"))
        layout = QHBoxLayout(self)
        layout.setContentsMargins(14, 14, 12, 12)
        layout.setSpacing(10)
        self.extent = ExtentTile(world, QSize(44, 32))
        self.logo = LogoView(34)
        self.logo.hide()
        layout.addWidget(self.extent)
        layout.addWidget(self.logo)
        words = QVBoxLayout()
        words.setSpacing(1)
        self.title = Elide(lines=2)
        self.title.setFont(scaled(self.font(), strong=True))
        self.summary = Elide(dim=True)
        words.addWidget(self.title)
        words.addWidget(self.summary)
        layout.addLayout(words, 1)
        self.info = quiet("\u24d8")
        self.info.setFont(scaled(self.font(), 1.2))
        self.info.hide()
        layout.addWidget(self.info)

    def show_entry(self, entry: CatalogEntry) -> None:
        """Show the registry's facts about ``entry``."""
        self.extent.set_bbox(entry.bbox)
        self.title.setText(entry.title)
        summary = catalog_summary(entry.collection_count, entry.total_size_bytes, ())
        label = catalog_label(entry)
        self.summary.setText(", ".join(part for part in (label, summary) if part))
        self.summary.setVisible(bool(self.summary.text()))
        self.logo.hide()
        self.extent.show()

    def set_logo(self, picture: Picture | None) -> None:
        """Show ``picture`` as the catalog's logo, in place of the extent."""
        if picture is not None:
            self.logo.set_picture(picture)
            self.logo.show()
            self.extent.hide()

    def mouseReleaseEvent(self, event: Any) -> None:
        """Emit ``clicked`` for a left click inside the header."""
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.pos()):
            self.clicked.emit()
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event: Any) -> None:
        """Emit ``clicked`` for Enter and the space bar."""
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.clicked.emit()
            return
        super().keyPressEvent(event)
