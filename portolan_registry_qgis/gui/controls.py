"""The small controls that every part of the panel shares."""

from __future__ import annotations

from typing import Any

from qgis.PyQt.QtCore import QPoint, QRect, QRectF, QSize, Qt, pyqtSignal
from qgis.PyQt.QtGui import QFont, QFontMetrics, QGuiApplication, QPainter, QPalette, QPen
from qgis.PyQt.QtWidgets import (
    QAbstractButton,
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from portolan_registry_qgis.gui import style
from portolan_registry_qgis.gui.pictures import muted

# The mark of a button that opens a menu.
ARROW = "\u25be"
_LEFT = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
_RIGHT = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter


def scaled(font: QFont, size: float = 1.0, *, strong: bool = False) -> QFont:
    """Return a copy of ``font`` at ``size`` times its size, in semibold when ``strong``."""
    result = QFont(font)
    if font.pointSizeF() > 0:
        result.setPointSizeF(font.pointSizeF() * size)
    if strong:
        result.setWeight(QFont.Weight.DemiBold)
    return result


def push(text: str, look: str = "plain", tip: str = "") -> QPushButton:
    """Return a push button. Only the Tab key gives it the focus, so a click draws no ring."""
    button = QPushButton(text)
    button.setProperty("look", look)
    button.setToolTip(tip)
    button.setFocusPolicy(Qt.FocusPolicy.TabFocus)
    button.setAutoDefault(False)
    if look == "link":
        button.setCursor(Qt.CursorShape.PointingHandCursor)
    return button


def tool(text: str, look: str = "tool", tip: str = "") -> QToolButton:
    """Return a flat button."""
    button = QToolButton()
    button.setText(text)
    button.setProperty("look", look)
    button.setToolTip(tip)
    button.setFocusPolicy(Qt.FocusPolicy.TabFocus)
    return button


def quiet(text: str = "", *, wrap: bool = False) -> QLabel:
    """Return a label in the color of secondary text."""
    label = QLabel(text)
    label.setProperty("look", "muted")
    label.setWordWrap(wrap)
    return label


def hbox(*widgets: QWidget | None, gap: int = 8) -> QHBoxLayout:
    """Return a row of ``widgets``. None stands for the space that pushes the others apart."""
    layout = QHBoxLayout()
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(gap)
    for widget in widgets:
        if widget is None:
            layout.addStretch(1)
        else:
            layout.addWidget(widget)
    return layout


class Pane(QWidget):
    """An area with a background from ``style.fill``."""

    def __init__(self, fill: str = "page", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._shade = fill

    def set_fill(self, fill: str) -> None:
        """Draw the background ``fill`` from now on."""
        self._shade = fill
        self.update()

    def paintEvent(self, _event: object) -> None:
        """Draw the background."""
        painter = QPainter(self)
        painter.fillRect(self.rect(), style.fill(style.theme(), self._shade))
        painter.end()


class Rule(QWidget):
    """A hairline."""

    def __init__(self) -> None:
        super().__init__()
        self.setFixedHeight(1)

    def paintEvent(self, _event: object) -> None:
        """Draw the line."""
        painter = QPainter(self)
        painter.fillRect(self.rect(), style.hairline(style.theme()))
        painter.end()


class Elide(QWidget):
    """Text on at most ``lines`` lines. An ellipsis and a tooltip stand for the rest."""

    def __init__(self, text: str = "", *, lines: int = 1, dim: bool = False) -> None:
        super().__init__()
        self._text = text
        self._lines = lines
        # The room at the end of the last line for a link.
        self.tail = 0
        self._dim = dim
        policy = QSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)

    def text(self) -> str:
        """Return the whole text."""
        return self._text

    def setText(self, text: str) -> None:
        """Show ``text``."""
        self._text = text
        self._show_tip()
        self.updateGeometry()
        self.update()

    def wrapped(self, width: int) -> list[str]:
        """Return the lines of the whole text at ``width``."""
        metrics = self.fontMetrics()
        lines: list[str] = []
        line = ""
        for word in self._text.split():
            longer = f"{line} {word}".strip()
            if not line or metrics.horizontalAdvance(longer) <= width:
                line = longer
            else:
                lines.append(line)
                line = word
        return [*lines, line]

    def cut(self, width: int) -> bool:
        """Return whether the text does not fit at ``width``."""
        lines = self.wrapped(width)
        metrics = self.fontMetrics()
        return len(lines) > self._lines or any(
            metrics.horizontalAdvance(line) > width for line in lines
        )

    def _show_tip(self) -> None:
        # Qt shows a tooltip that starts like HTML as HTML, so plain text gets no markup.
        self.setToolTip(self._text if self.cut(self.width()) else "")

    def resizeEvent(self, event: Any) -> None:
        """Set the tooltip for the new width."""
        super().resizeEvent(event)
        self._show_tip()

    def hasHeightForWidth(self) -> bool:
        """Return True, because the text wraps."""
        return True

    def heightForWidth(self, width: int) -> int:
        """Return the height of the lines that show at ``width``."""
        shown = min(self._lines, len(self.wrapped(max(1, width))))
        return self.fontMetrics().lineSpacing() * shown + 1

    def sizeHint(self) -> QSize:
        """Return the size of the text on one line, up to a common width."""
        width = min(320, self.fontMetrics().horizontalAdvance(self._text) + 2)
        return QSize(width, self.heightForWidth(width))

    def minimumSizeHint(self) -> QSize:
        """Return a small size, because the text can be cut."""
        return QSize(24, self.fontMetrics().lineSpacing() + 1)

    def paintEvent(self, _event: object) -> None:
        """Draw the lines that fit."""
        painter = QPainter(self)
        palette = style.theme()
        painter.setPen(muted(palette) if self._dim else palette.color(QPalette.ColorRole.Text))
        metrics = self.fontMetrics()
        width, step = self.width(), metrics.lineSpacing()
        lines = self.wrapped(width)
        for index, line in enumerate(lines[: self._lines]):
            last = index == self._lines - 1 and len(lines) > self._lines
            text = " ".join(lines[index:]) if last else line
            room = width - self.tail if last else width
            painter.drawText(
                QRect(0, index * step, room, step),
                _LEFT,
                metrics.elidedText(text, Qt.TextElideMode.ElideRight, room),
            )
        painter.end()


class Segments(QFrame):
    """A row of choices of which one is on. ``changed`` emits the key of a new choice."""

    changed = pyqtSignal(str)

    def __init__(self) -> None:
        super().__init__()
        self.setProperty("look", "segments")
        self._layout = QHBoxLayout(self)
        self._layout.setContentsMargins(3, 3, 3, 3)
        self._layout.setSpacing(2)
        self._group = QButtonGroup(self)
        self._buttons: dict[str, QToolButton] = {}
        self._current = ""
        self.set_stretch(on=False)

    def add(self, key: str, text: str, tip: str) -> None:
        """Add a choice. The first one is on."""
        button = tool(text, "segment", tip)
        button.setCheckable(True)
        self._group.addButton(button)
        self._layout.addWidget(button)
        self._buttons[key] = button
        button.clicked.connect(lambda: self.choose(key))
        if not self._current:
            self._current = key
            button.setChecked(True)
        self.set_text(key, text)

    def text(self, key: str) -> str:
        """Return the text of a choice."""
        return str(self._buttons[key].text())

    def set_text(self, key: str, text: str) -> None:
        """Set the text of a choice, and keep room for it in semibold."""
        button = self._buttons[key]
        button.setText(text)
        metrics = QFontMetrics(scaled(self.font(), strong=True))
        button.setMinimumWidth(metrics.horizontalAdvance(text) + 28)

    def set_shown(self, key: str, *, shown: bool) -> None:
        """Show or hide a choice. The first choice replaces a hidden one that was on."""
        self._buttons[key].setVisible(shown)
        if not shown and self._current == key:
            self.choose(next(iter(self._buttons)))

    def is_shown(self, key: str) -> bool:
        """Return whether a choice shows."""
        return not self._buttons[key].isHidden()

    def current(self) -> str:
        """Return the key of the choice that is on."""
        return self._current

    def choose(self, key: str) -> None:
        """Turn a choice on."""
        self._buttons[key].setChecked(True)
        if key != self._current:
            self._current = key
            self.changed.emit(key)

    def set_stretch(self, *, on: bool) -> None:
        """Fill the width with equal choices when ``on``, else take the width of the text."""
        policy = QSizePolicy.Policy
        self.setSizePolicy(policy.Preferred if on else policy.Maximum, policy.Fixed)
        for button in self._buttons.values():
            button.setSizePolicy(policy.Expanding if on else policy.Preferred, policy.Fixed)


class Popover(QWidget):
    """A small window next to a button. A click outside it, or Esc, closes it."""

    def __init__(self, parent: QWidget, width: int = 290) -> None:
        flags = Qt.WindowType
        super().__init__(
            parent, flags.Popup | flags.FramelessWindowHint | flags.NoDropShadowWindowHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        # Without this, the click that closes the popover presses its button again.
        self.setAttribute(Qt.WidgetAttribute.WA_NoMouseReplay)
        self.setFixedWidth(width)
        self.content = QVBoxLayout(self)
        self.content.setContentsMargins(16, 14, 16, 14)
        self.content.setSpacing(10)

    def open_at(self, anchor: QWidget) -> None:
        """Open below ``anchor``, or above it when the screen has no room below."""
        self.setFixedHeight(
            self.content.totalHeightForWidth(self.width())
            if self._wraps()
            else self.content.totalSizeHint().height()
        )
        below = anchor.mapToGlobal(QPoint(0, anchor.height() + 4))
        screen = QGuiApplication.screenAt(below) or anchor.screen()
        room = screen.availableGeometry()
        x = below.x()
        if x + self.width() > anchor.window().mapToGlobal(QPoint(anchor.window().width(), 0)).x():
            x = below.x() + anchor.width() - self.width()
        y = below.y()
        if y + self.height() > room.bottom():
            y = anchor.mapToGlobal(QPoint(0, 0)).y() - self.height() - 4
        x = max(room.left() + 4, min(x, room.right() - self.width() - 4))
        self.move(x, max(room.top() + 4, y))
        self.show()

    def _wraps(self) -> bool:
        return bool(self.content.hasHeightForWidth())

    def refit(self) -> None:
        """Take the height of the content again, after a part of it shows or hides."""
        if self.isVisible():
            bottom = self.geometry().bottom()
            height = self.content.totalHeightForWidth(self.width())
            self.setFixedHeight(max(height, self.content.totalMinimumSize().height()))
            room = self.screen().availableGeometry()
            if self.geometry().bottom() > room.bottom() or bottom > room.bottom():
                self.move(self.x(), room.bottom() - self.height())

    def paintEvent(self, _event: object) -> None:
        """Draw the background and its border."""
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        palette = style.theme()
        painter.setPen(QPen(style.fill(palette, "page").darker(125), 1))
        painter.setBrush(style.fill(palette, "page"))
        painter.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 9, 9)
        painter.end()


def describe(action: Any, detail: str = "", side: str = "") -> None:
    """Give ``action`` the second line and the right-hand text that ``ActionMenu`` shows."""
    action.setProperty("detail", detail)
    action.setProperty("side", side)


class ActionRow(QAbstractButton):
    """A menu row of a QAction: its text, a second line, and a text at the right."""

    def __init__(self, action: Any) -> None:
        super().__init__()
        self.action = action
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        policy = QSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)

    def sync(self) -> None:
        """Take the state of the action."""
        self.setText(self.action.text())
        self.setToolTip(self.action.toolTip())
        self.setEnabled(self.action.isEnabled())

    def _detail(self) -> str:
        return str(self.action.property("detail") or "")

    def _small(self) -> QFont:
        return scaled(self.font(), 0.92)

    def _detail_box(self, width: int) -> QRect:
        """Return the size of the second line at ``width``."""
        if not self._detail():
            return QRect()
        wrap = int(Qt.TextFlag.TextWordWrap)
        room = QRect(0, 0, width - 20, 1000)
        return QFontMetrics(self._small()).boundingRect(room, wrap, self._detail())

    def hasHeightForWidth(self) -> bool:
        """Return True, because the second line wraps."""
        return True

    def heightForWidth(self, width: int) -> int:
        """Return the height at ``width``."""
        return self.fontMetrics().height() + 14 + self._detail_box(width).height()

    def sizeHint(self) -> QSize:
        """Return the size at a common width."""
        return QSize(280, self.heightForWidth(280))

    def keyPressEvent(self, event: Any) -> None:
        """Run the action on Enter too."""
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.click()
            return
        super().keyPressEvent(event)

    def paintEvent(self, _event: object) -> None:
        """Draw the row."""
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        palette = style.theme()
        if self.isEnabled() and (self.underMouse() or self.hasFocus()):
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(style.wash(palette))
            painter.drawRoundedRect(QRectF(self.rect()), 6, 6)
        dim = muted(palette)
        detail = self._detail()
        line = QRect(10, 7, self.width() - 20, self.fontMetrics().height())
        painter.setPen(palette.color(QPalette.ColorRole.Text) if self.isEnabled() else dim)
        painter.setFont(scaled(self.font(), strong=bool(detail)))
        painter.drawText(line, _LEFT, self.text())
        painter.setPen(dim)
        painter.setFont(self.font())
        painter.drawText(line, _RIGHT, str(self.action.property("side") or ""))
        if detail:
            painter.setFont(self._small())
            box = QRect(
                10, line.bottom() + 1, line.width(), self._detail_box(self.width()).height()
            )
            painter.drawText(box, int(Qt.TextFlag.TextWordWrap), detail)
        painter.end()


class ActionMenu(Popover):
    """A popover that lists QActions. A row hides with its action."""

    def __init__(self, parent: QWidget, width: int = 330) -> None:
        super().__init__(parent, width)
        self.content.setContentsMargins(6, 6, 6, 6)
        self.content.setSpacing(0)
        self._groups: list[tuple[QWidget, list[ActionRow]]] = []

    def add_group(self, *actions: Any) -> None:
        """Add ``actions`` below a line."""
        line = QWidget()
        box = QVBoxLayout(line)
        box.setContentsMargins(10, 5, 10, 5)
        box.addWidget(Rule())
        self.content.addWidget(line)
        rows = [ActionRow(action) for action in actions]
        for item in rows:
            self.content.addWidget(item)
            item.clicked.connect(lambda _on=False, item=item: self._run(item))
        self._groups.append((line, rows))

    def shown(self) -> list[Any]:
        """Return the actions that the menu lists."""
        return [r.action for _line, rows in self._groups for r in rows if r.action.isVisible()]

    def _run(self, item: ActionRow) -> None:
        self.hide()
        item.action.trigger()

    def open_at(self, anchor: QWidget) -> None:
        """Take the state of the actions, then open next to ``anchor``."""
        above = False
        for line, rows in self._groups:
            visible = [item for item in rows if item.action.isVisible()]
            for item in rows:
                item.sync()
                item.setVisible(item in visible)
            line.setVisible(above and bool(visible))
            above = above or bool(visible)
        super().open_at(anchor)

    def keyPressEvent(self, event: Any) -> None:
        """Move between the rows with the arrow keys."""
        if event.key() == Qt.Key.Key_Down:
            self.focusNextChild()
        elif event.key() == Qt.Key.Key_Up:
            self.focusPreviousChild()
        else:
            super().keyPressEvent(event)


class SplitButton(QWidget):
    """A primary button that runs one QAction, with an arrow that opens a menu of all of them."""

    def __init__(self, menu: ActionMenu, tip: str) -> None:
        super().__init__()
        self.menu = menu
        self.action: Any = None
        self.main = push("", "primary")
        self.arrow = push(ARROW, "arrow", tip)
        self.arrow.setAccessibleName(tip)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self.main, 1)
        layout.addWidget(self.arrow)
        self.main.clicked.connect(self._run)
        self.arrow.clicked.connect(lambda: self.menu.open_at(self))

    def _run(self) -> None:
        if self.action is not None:
            self.action.trigger()

    def show_action(self, action: Any) -> None:
        """Show ``action`` on the button. The arrow shows when the menu lists another one."""
        self.action = action
        self.main.setText(action.text())
        self.main.setToolTip(action.toolTip())
        self.main.setEnabled(action.isEnabled())
        several = len(self.menu.shown()) > 1
        self.arrow.setVisible(several)
        style.set_look(self.main, "primary" if several else "solo")


class Message(QWidget):
    """A short text in place of a list: what happened, and what the user can do."""

    clicked = pyqtSignal()

    def __init__(self) -> None:
        super().__init__()
        self.title = QLabel()
        self.title.setFont(scaled(self.font(), 1.15, strong=True))
        self.text = quiet(wrap=True)
        self.button = push("")
        for label in (self.title, self.text):
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            label.setWordWrap(True)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(40, 0, 40, 60)
        layout.setSpacing(8)
        layout.addStretch(1)
        layout.addWidget(self.title)
        layout.addWidget(self.text)
        layout.addSpacing(6)
        layout.addWidget(self.button, 0, Qt.AlignmentFlag.AlignCenter)
        layout.addStretch(1)
        self.button.clicked.connect(self.clicked)

    def say(self, title: str, text: str = "", button: str = "") -> None:
        """Show ``title``, and the text and the button that are not empty."""
        for widget, words in ((self.title, title), (self.text, text), (self.button, button)):
            widget.setText(words)
            widget.setVisible(bool(words))
