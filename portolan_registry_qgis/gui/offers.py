"""Offer full detail in the message bar when the map zooms past a preview layer."""

from __future__ import annotations

from typing import TYPE_CHECKING

from portolan_registry_qgis.core.i18n import _
from portolan_registry_qgis.qgis_io.canvas import PREVIEW_OF, PREVIEW_TITLE, coarse_previews

if TYPE_CHECKING:
    from collections.abc import Callable

    from qgis.gui import QgisInterface

    from portolan_registry_qgis.qgis_io.log import Messages


class DetailOffer:
    """Show one offer at a time, once for each zoom past a preview.

    ``show_detail`` gets the href and the title of the collection when the user accepts.
    """

    def __init__(
        self, iface: QgisInterface, messages: Messages, show_detail: Callable[[str, str], None]
    ) -> None:
        self._iface = iface
        self._messages = messages
        self._show_detail = show_detail
        # The preview layers that offered full detail since the map last fit them.
        self._offered: set[str] = set()
        # The message bar item of the offer, and its layer.
        self._item: object | None = None
        self._layer: str | None = None

    def take_over(self, other: DetailOffer) -> None:
        """Continue the offers of ``other``, which makes no more of them."""
        self._offered = set(other._offered)
        if other._is_shown():
            # This object shows the open offer again at the next check.
            self._offered.discard(other._layer or "")
            other.close()

    def _is_shown(self) -> bool:
        item = self._item
        return item is not None and any(it is item for it in self._iface.messageBar().items())

    def close(self) -> None:
        """Take the offer off the message bar."""
        if self._is_shown():
            self._iface.messageBar().popWidget(self._item)
        self._item = None

    def check(self) -> None:
        """Offer full detail once when the map zooms past a visible preview layer.

        A preview offers again only after the map fits it again. The offer of a
        preview that fits again leaves the message bar.
        """
        coarse = coarse_previews(self._iface.mapCanvas())
        ids = {layer.id() for layer in coarse}
        self._offered &= ids
        if self._layer not in ids:
            self.close()
        fresh = [layer for layer in coarse if layer.id() not in self._offered]
        if self._is_shown() or not fresh:
            return
        layer = fresh[0]
        href = str(layer.customProperty(PREVIEW_OF))
        title = str(layer.customProperty(PREVIEW_TITLE) or layer.name())
        self._offered.add(layer.id())
        self._layer = layer.id()

        def accept() -> None:
            self.close()
            self._show_detail(href, title)

        self._item = self._messages.offer(
            _("The preview of {title} is coarse at this zoom.").format(title=title),
            _("Show full detail here"),
            _("Add the full-detail files of {title} for the area on screen as one layer.").format(
                title=title
            ),
            accept,
        )
