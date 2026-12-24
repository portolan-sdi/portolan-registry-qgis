"""Write the facts of a document as rows of a label and an HTML value.

Unknown facts give no row.
"""

from __future__ import annotations

import html
from typing import TYPE_CHECKING

from portolan_registry_qgis.core.format import human_size, license_name, link_label
from portolan_registry_qgis.core.i18n import _, ngettext, number
from portolan_registry_qgis.core.style import archive_urls

if TYPE_CHECKING:
    from portolan_registry_qgis.core.registry import CatalogEntry
    from portolan_registry_qgis.core.stac import Bbox, Document


def document_extent(document: Document, catalog: CatalogEntry | None) -> Bbox | None:
    """Return the document's extent.

    A STAC catalog declares none, so the registry's extent for the open
    ``catalog`` stands in for it.
    """
    if document.bbox is not None:
        return document.bbox
    return catalog.bbox if catalog is not None and catalog.url == document.href else None


def document_size(document: Document, catalog: CatalogEntry | None) -> int | None:
    """Return the sum of the asset sizes that the document declares.

    A document with no sized assets returns None. When it is the open
    ``catalog``, the registry's total size stands in.
    """
    sizes = [asset.size for asset in document.assets if asset.size is not None]
    if sizes:
        return sum(sizes)
    if catalog is not None and catalog.url == document.href:
        return catalog.total_size_bytes
    return None


def _anchor(href: str, text: str) -> str:
    return f'<a href="{html.escape(href)}">{html.escape(text)}</a>'


def _links(document: Document, rel: str) -> list[tuple[str, str | None]]:
    """Return the href and title of each ``rel`` link, once per href."""
    found: dict[str, str | None] = {}
    for link in document.links:
        if link.rel == rel and link.href not in found:
            found[link.href] = link.title
    return list(found.items())


def _links_cell(document: Document, rel: str) -> str | None:
    """Return the ``rel`` links as anchors that commas separate, or None."""
    links = _links(document, rel)
    return ", ".join(_anchor(href, link_label(href, title)) for href, title in links) or None


def license_cell(document: Document) -> str | None:
    """Return the License cell, or None when the document names no license.

    One license link carries the license name. Many links follow the name.
    """
    name = license_name(document.license)
    licenses = _links(document, "license")
    if len(licenses) == 1:
        return _anchor(licenses[0][0], name or link_label(*licenses[0]))
    if licenses:
        linked = ", ".join(_anchor(href, link_label(href, title)) for href, title in licenses)
        return f"{html.escape(name)}: {linked}" if name else linked
    return html.escape(name) if name else None


def _styles_text(document: Document) -> str | None:
    """Return how many styles the publisher made for the vector tiles, and where they are."""
    styles = len(document.styles)
    if not styles or not archive_urls(document):
        return None
    # Translators: The value of the "Map styles" row. The menu is in the QGIS Layers panel.
    text = ngettext("{n}, in the layer's Styles menu", "{n}, in the layer's Styles menu", styles)
    return html.escape(text.format(n=number(styles)))


def fact_rows(document: Document, size: int | None) -> list[tuple[str, str]]:
    """Return the label and the HTML value of each known fact of ``document``."""
    rows = (
        (_("License"), license_cell(document)),
        (_("Size"), html.escape(human_size(size)) if size else None),
        # Translators: the label of the row that counts the styles of the vector tiles.
        (_("Map styles"), _styles_text(document)),
        # Translators: the label of the row that links to where the data comes from.
        (_("Source"), _links_cell(document, "via")),
        # Translators: the label of the row that links to the publisher's documentation.
        (_("Guide"), _links_cell(document, "describedby")),
    )
    return [(label, value) for label, value in rows if value is not None]
