from __future__ import annotations

import pytest
from qgis.PyQt.QtCore import QEvent, QPoint, QPointF, Qt
from qgis.PyQt.QtGui import QGuiApplication, QMouseEvent
from qgis.PyQt.QtTest import QTest
from qgis.PyQt.QtWidgets import QApplication, QDockWidget, QLabel, QMainWindow, QWidget

from portolan_registry_qgis.gui import title_drag

_LEFT = Qt.MouseButton.LeftButton


class _Handle:
    """Count the moves that the desktop is asked for."""

    def __init__(self):
        self.moves = 0

    def startSystemMove(self):
        self.moves += 1
        return True


@pytest.fixture
def panel(monkeypatch):
    monkeypatch.setattr(title_drag, "desktop_must_move", lambda: True)
    main = QMainWindow()
    dock = QDockWidget("Panel", main)
    dock.setWidget(QWidget())
    # Qt draws the title bar on Wayland. The offscreen platform needs one of its own.
    dock.setTitleBarWidget(QLabel("Panel"))
    main.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, dock)
    dock.title_drag = title_drag.TitleDrag(dock)
    main.show()
    dock.setFloating(True)
    dock.resize(400, 300)
    QApplication.processEvents()
    dock.handle = _Handle()
    monkeypatch.setattr(dock, "windowHandle", lambda: dock.handle, raising=False)
    yield dock
    main.close()


def _title(dock):
    top = dock.widget().geometry().top()
    assert top > 0
    return QPoint(dock.width() // 2, top // 2)


def _move(dock, point):
    """Send a move with the left button down, which QTest cannot do on Qt 5."""
    event = QMouseEvent(
        QEvent.Type.MouseMove,
        QPointF(point),
        QPointF(dock.mapToGlobal(point)),
        Qt.MouseButton.NoButton,
        _LEFT,
        Qt.KeyboardModifier.NoModifier,
    )
    QApplication.sendEvent(dock, event)


def _drag(dock, start, distance=60):
    QTest.mousePress(dock, _LEFT, Qt.KeyboardModifier.NoModifier, start)
    for step in (1, distance // 2, distance):
        _move(dock, start + QPoint(step, 0))
    QTest.mouseRelease(dock, _LEFT, Qt.KeyboardModifier.NoModifier, start + QPoint(distance, 0))


def test_the_desktop_moves_the_panel_once_for_each_drag_of_the_title_bar(panel):
    _drag(panel, _title(panel))
    assert panel.handle.moves == 1
    _drag(panel, _title(panel))
    assert panel.handle.moves == 2
    assert panel.isFloating()


def test_a_click_or_a_drag_of_the_content_moves_nothing(panel):
    QTest.mouseClick(panel, _LEFT, Qt.KeyboardModifier.NoModifier, _title(panel))
    _move(panel, _title(panel) + QPoint(60, 0))
    _drag(panel, panel.widget().geometry().center())
    assert panel.handle.moves == 0


def test_a_double_click_docks_the_panel_again(panel):
    QTest.mouseDClick(panel, _LEFT, Qt.KeyboardModifier.NoModifier, _title(panel))
    assert not panel.isFloating()


def test_qt_moves_the_panel_where_it_can(panel, monkeypatch):
    monkeypatch.setattr(title_drag, "desktop_must_move", lambda: False)
    _drag(panel, _title(panel))
    assert panel.handle.moves == 0


@pytest.mark.parametrize(
    ("platform", "desktop", "expected"),
    [
        ("wayland", "ubuntu:GNOME", True),
        ("wayland-egl", "", True),
        ("wayland", "KDE", False),
        ("xcb", "ubuntu:GNOME", False),
        ("windows", "", False),
    ],
)
def test_which_desktops_must_move_the_panel(monkeypatch, platform, desktop, expected):
    monkeypatch.setattr(QGuiApplication, "platformName", lambda: platform)
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", desktop)
    assert title_drag.desktop_must_move() is expected


def test_the_registry_panel_uses_it(iface, server, catalog):
    from portolan_registry_qgis.gui.window import RegistryWindow

    window = RegistryWindow(iface, server, f"{catalog['base']}/registry.json")
    assert isinstance(window.title_drag, title_drag.TitleDrag)
    window.disconnect_canvas()
