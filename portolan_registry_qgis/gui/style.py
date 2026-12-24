"""The colors and the style sheet of the panel. Each color follows the QGIS theme."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtGui import QColor, QPalette
from qgis.PyQt.QtWidgets import QApplication

from portolan_registry_qgis.gui.pictures import ACCENT, is_dark, mix, muted

_IMAGES = Path(__file__).resolve().parent.parent / "images"
_WHITE = QColor("#ffffff")
ELIDE = Qt.TextElideMode.ElideRight

# The side margins of the content, in a wide panel and in a narrow one.
WIDE_MARGIN = 24
NARROW_MARGIN = 16


# The palette of the panel, once the panel has one.
_theme: list[QPalette] = []


def theme() -> QPalette:
    """Return the palette of the panel.

    A style sheet replaces colors in the palette of the views and labels that it styles.
    """
    return _theme[-1] if _theme else QApplication.palette()


def _toward_text(palette: QPalette, amount: float) -> QColor:
    """Return the content background moved ``amount`` of the way to the text color."""
    return mix(
        palette.color(QPalette.ColorRole.Base), palette.color(QPalette.ColorRole.Text), amount
    )


def hairline(palette: QPalette) -> QColor:
    """Return the color of the thin lines between rows and areas."""
    return _toward_text(palette, 0.11)


def accent(palette: QPalette) -> QColor:
    """Return the Portolan blue as a line or text color that shows on ``palette``."""
    return QColor("#7d9bff") if is_dark(palette) else QColor(ACCENT)


def link(palette: QPalette) -> QColor:
    """Return the color of a link."""
    return QColor("#8fabff") if is_dark(palette) else QColor("#2f50b5")


def wash(palette: QPalette) -> QColor:
    """Return the background of a selected row."""
    return mix(palette.color(QPalette.ColorRole.Base), accent(palette), 0.14)


def hover(palette: QPalette) -> QColor:
    """Return the background of the row under the pointer."""
    return _toward_text(palette, 0.045)


def fill(palette: QPalette, name: str) -> QColor:
    """Return the background of an area: ``page``, ``side``, ``bar``, or ``wash``."""
    if name == "wash":
        return wash(palette)
    return _toward_text(palette, {"page": 0.0, "side": 0.035, "bar": 0.02}[name])


def set_look(widget: Any, look: str) -> None:
    """Give ``widget`` the style sheet rules of ``look``, such as "primary"."""
    if widget.property("look") == look:
        return
    widget.setProperty("look", look)
    widget.style().unpolish(widget)
    widget.style().polish(widget)
    widget.update()


def sheet(palette: QPalette) -> str:
    """Return the style sheet of the panel and its popovers for ``palette``."""
    _theme[:] = [QPalette(palette)]
    names = {
        "text": palette.color(QPalette.ColorRole.Text),
        "base": palette.color(QPalette.ColorRole.Base),
        "muted": muted(palette),
        "faint": mix(
            palette.color(QPalette.ColorRole.Text), palette.color(QPalette.ColorRole.Base), 0.6
        ),
        "hair": hairline(palette),
        "button": _toward_text(palette, 0.06),
        "pressed": _toward_text(palette, 0.12),
        "track": _toward_text(palette, 0.08),
        "thumb": _toward_text(palette, 0.22 if is_dark(palette) else 0.0),
        "field": _toward_text(palette, 0.2),
        "box": _toward_text(palette, 0.45),
        "blue": ACCENT,
        "deep": mix(ACCENT, QColor("#16170f"), 0.18),
        "split": mix(ACCENT, _WHITE, 0.28),
        "accent": accent(palette),
        "link": link(palette),
        "wash": wash(palette),
    }
    text = _SHEET
    for name, color in names.items():
        text = text.replace(f"@{name};", f"{color.name()};").replace(
            f"@{name} ", f"{color.name()} "
        )
    images = _IMAGES.as_posix()
    return text.replace("@images", images)


# Each rule names a "look" property, so the controls that QGIS makes keep the theme of QGIS.
_SHEET = """
QLabel, QCheckBox, QRadioButton { background: transparent; color: @text; }
QLabel[look="muted"] { color: @muted; }
QLabel[look="heading"] { font-weight: 600; }
QScrollArea, QListWidget, QTreeWidget { background: transparent; border: 0; show-decoration-selected: 0; }
QScrollBar { background: transparent; border: 0; margin: 0; }
QScrollBar:vertical { width: 10px; }
QScrollBar:horizontal { height: 10px; }
QScrollBar::handle { background: @field; border-radius: 3px; margin: 2px; }
QScrollBar::handle:hover { background: @box; }
QScrollBar::handle:vertical { min-height: 28px; }
QScrollBar::handle:horizontal { min-width: 28px; }
QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; }
QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }
QWidget[look="clear"] { background: transparent; }
QCheckBox::indicator, QRadioButton::indicator { width: 14px; height: 14px; border: 1px solid @box; }
QCheckBox::indicator { border-radius: 4px; }
QRadioButton::indicator { border-radius: 8px; }
QCheckBox::indicator:checked, QRadioButton::indicator:checked { background: @blue; border-color: @blue; }
QCheckBox::indicator:checked { image: url("@images/check.svg"); }
QRadioButton::indicator:checked { image: url("@images/dot.svg"); }
QCheckBox:disabled, QRadioButton:disabled { color: @faint; }
QPushButton[look] { background: @button; color: @text; border: 1px solid @hair; border-radius: 6px; padding: 6px 14px; }
QPushButton[look]:hover, QPushButton[look]:pressed { background: @pressed; }
QPushButton[look]:focus { border-color: @accent; }
QPushButton[look="solo"], QPushButton[look="primary"], QPushButton[look="arrow"] { background: @blue; color: #ffffff; border: 1px solid @blue; font-weight: 600; }
QPushButton[look="solo"]:hover, QPushButton[look="primary"]:hover, QPushButton[look="arrow"]:hover { background: @deep; }
QPushButton[look="primary"] { border-top-right-radius: 0; border-bottom-right-radius: 0; border-right: 0; }
QPushButton[look="arrow"] { border-left: 1px solid @split; border-top-left-radius: 0; border-bottom-left-radius: 0; padding: 6px 9px; }
QPushButton[look]:disabled { background: @button; color: @faint; border: 1px solid @hair; }
QPushButton[look="link"], QPushButton[look="link"]:hover { background: transparent; color: @link; border: 0; padding: 2px 0; }
QPushButton[look="link"]:hover, QPushButton[look="link"]:focus { text-decoration: underline; }
QPushButton[look="link"]:disabled { background: transparent; color: @faint; border: 0; }
QToolButton[look] { background: transparent; color: @text; border: 1px solid transparent; border-radius: 6px; padding: 5px 8px; }
QToolButton[look]:hover, QToolButton[look]:pressed { background: @button; }
QToolButton[look]:focus { border-color: @accent; }
QToolButton[look="chip"] { border: 1px solid @hair; padding: 5px 10px; }
QToolButton[look="chip-on"] { border: 1px solid @accent; background: @wash; padding: 5px 10px; }
QFrame[look="segments"] { background: @track; border: 0; border-radius: 7px; }
QToolButton[look="segment"] { color: @muted; border: 1px solid transparent; border-radius: 5px; padding: 4px 12px; }
QToolButton[look="segment"]:hover { background: transparent; color: @text; }
QToolButton[look="segment"]:checked { background: @thumb; color: @text; border: 1px solid @hair; font-weight: 600; }
QLineEdit[look="search"] { background: @base; color: @text; border: 1px solid @field; border-radius: 7px; padding: 5px 8px; }
QLineEdit[look="search"]:focus { border-color: @accent; }
QSplitter::handle { background: @hair; }
QProgressBar[look="thin"] { background: @hair; border: 0; border-radius: 2px; }
QProgressBar[look="thin"]::chunk { background: @accent; border-radius: 2px; }
"""  # i18n: skip - a style sheet
