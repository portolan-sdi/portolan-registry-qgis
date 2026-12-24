"""Let the user drag a floating panel by its title bar on Wayland."""

from __future__ import annotations

import os
from typing import Any

from qgis.PyQt.QtCore import QEvent, QObject, Qt
from qgis.PyQt.QtGui import QGuiApplication
from qgis.PyQt.QtWidgets import QApplication, QDockWidget


def desktop_must_move() -> bool:
    """Return whether only the desktop can move a floating panel.

    A Wayland application cannot place its own window. Qt starts a drag that
    carries the panel, which KDE supports and GNOME ignores.
    """
    wayland = QGuiApplication.platformName().startswith("wayland")
    return wayland and "KDE" not in os.environ.get("XDG_CURRENT_DESKTOP", "").split(":")


class TitleDrag(QObject):
    """Ask the desktop to move a floating panel when the user drags its title bar."""

    def __init__(self, dock: QDockWidget) -> None:
        super().__init__(dock)
        self._dock = dock
        # Where the user pressed the title bar, until the drag starts or the button goes up.
        self._pressed: Any = None
        dock.installEventFilter(self)

    def eventFilter(self, watched: Any, event: Any) -> bool:
        """Take the press and the drag of the title bar from Qt."""
        kind = event.type()
        if kind == QEvent.Type.MouseButtonPress:
            self._pressed = event.pos() if self._starts(event) else None
            return self._pressed is not None
        # Python can clear a closed panel before Qt sends its last events.
        if getattr(self, "_pressed", None) is None:
            return False
        if kind == QEvent.Type.MouseMove:
            moved = (event.pos() - self._pressed).manhattanLength()
            if moved >= QApplication.startDragDistance():
                self._pressed = None
                self._dock.windowHandle().startSystemMove()
            return True
        if kind == QEvent.Type.MouseButtonRelease:
            self._pressed = None
        return bool(super().eventFilter(watched, event))

    def _starts(self, event: Any) -> bool:
        """Return whether ``event`` presses the title bar of a panel that the desktop must move."""
        dock = self._dock
        return (
            event.button() == Qt.MouseButton.LeftButton
            and dock.isFloating()
            and event.pos().y() < dock.widget().geometry().top()
            and desktop_must_move()
        )
