"""Write to the QGIS message log and the message bar under the plugin's tag."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any

from qgis.core import Qgis, QgsMessageLog
from qgis.PyQt.QtWidgets import QPushButton

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

# The tab in the QGIS message log, and the title of the plugin's messages.
LOG_TAG = "Portolan Registry"
# The seconds that a message with a button stays on the message bar.
OFFER_SECONDS = 20


_listener: ContextVar[Callable[[str], None] | None] = ContextVar("_listener", default=None)


def log(message: str, level: Qgis.MessageLevel = Qgis.MessageLevel.Warning) -> None:
    """Write ``message`` to the plugin's tab of the QGIS message log."""
    QgsMessageLog.logMessage(message, LOG_TAG, level)
    listener = _listener.get()
    if listener is not None and level != Qgis.MessageLevel.Info:
        listener(message)


@contextmanager
def heard_by(listener: Callable[[str], None]) -> Iterator[None]:
    """Give ``listener`` each warning that this thread logs in the block."""
    token = _listener.set(listener)
    try:
        yield
    finally:
        _listener.reset(token)


class Messages:
    """Show the plugin's messages in the QGIS message bar."""

    def __init__(self, iface: Any) -> None:
        self._iface = iface

    def info(self, text: str) -> None:
        """Show ``text`` for 5 seconds."""
        self._iface.messageBar().pushMessage(LOG_TAG, text, Qgis.MessageLevel.Info, 5)

    def warn(self, text: str) -> None:
        """Log ``text`` as a warning, and show it for 10 seconds."""
        log(text, Qgis.MessageLevel.Warning)
        self._iface.messageBar().pushMessage(LOG_TAG, text, Qgis.MessageLevel.Warning, 10)

    def offer(self, text: str, button: str, tip: str, action: Callable[[], None]) -> Any:
        """Show ``text`` with one button that runs ``action``, and return the message.

        ``tip`` is the tooltip of the button. The message stays for ``OFFER_SECONDS``.
        """
        bar = self._iface.messageBar()
        item = bar.createMessage(LOG_TAG, text)
        push = QPushButton(button, item)
        push.setToolTip(tip)
        push.clicked.connect(lambda _checked=False: action())
        item.layout().addWidget(push)
        bar.pushWidget(item, Qgis.MessageLevel.Info, OFFER_SECONDS)
        return item
