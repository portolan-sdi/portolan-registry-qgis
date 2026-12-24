"""Write the credit of a dataset, and a record of its files, to a layer."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from qgis.core import QgsAbstractMetadataBase, QgsLayerMetadata

from portolan_registry_qgis.core.i18n import _
from portolan_registry_qgis.core.provenance import SourceFile, files_to_text, source_files
from portolan_registry_qgis.core.stac import StacError, read_fetched
from portolan_registry_qgis.qgis_io.log import log
from portolan_registry_qgis.qgis_io.network import fetch_document

if TYPE_CHECKING:
    from collections.abc import Iterable

    from qgis.core import QgsMapLayer

    from portolan_registry_qgis.core.credits import Credit
    from portolan_registry_qgis.core.stac import Asset

# The URL of the collection that the layer comes from.
COLLECTION_PROPERTY = "portolan/collection_url"
# The files that the layer reads, as a JSON list of objects with the keys
# href, item, checksum, size, and updated.
FILES_PROPERTY = "portolan/source_files"
_LINK_TYPE = "WWW:LINK"  # i18n: skip - a link type of the metadata schema


def layer_metadata(credit: Credit) -> QgsLayerMetadata:
    """Return the QGIS metadata that shows ``credit``.

    QGIS reads the rights for the Copyright decoration and for layout labels.
    """
    metadata = QgsLayerMetadata()
    metadata.setType("dataset")
    metadata.setIdentifier(credit.url)
    metadata.setTitle(credit.title)
    metadata.setAbstract(credit.description)
    metadata.setLicenses([credit.license_text] if credit.license_text else [])
    metadata.setRights([credit.line] if credit.line else [])
    contacts = []
    for name in credit.makers:
        contact = QgsAbstractMetadataBase.Contact(name)
        contact.organization = name
        contact.role = "publisher"  # i18n: skip - a role of the metadata schema
        contacts.append(contact)
    metadata.setContacts(contacts)
    links = [QgsAbstractMetadataBase.Link(_("Collection"), _LINK_TYPE, credit.url)]
    if credit.license_url:
        links.append(QgsAbstractMetadataBase.Link(_("License"), _LINK_TYPE, credit.license_url))
    metadata.setLinks(links)
    return metadata


def describe_layer(layer: QgsMapLayer, credit: Credit, files: Iterable[SourceFile]) -> None:
    """Give ``layer`` the metadata of ``credit``, its collection URL, and the ``files`` it reads."""
    layer.setMetadata(layer_metadata(credit))
    layer.setCustomProperty(COLLECTION_PROPERTY, credit.url)
    set_files(layer, files)


def set_files(layer: QgsMapLayer, files: Iterable[SourceFile]) -> None:
    """Record the ``files`` that ``layer`` reads."""
    layer.setCustomProperty(FILES_PROPERTY, files_to_text(files))


def files_of(layer: QgsMapLayer) -> tuple[SourceFile, ...]:
    """Return the files that ``set_files`` recorded, or none for a record it cannot read."""
    try:
        rows = json.loads(str(layer.customProperty(FILES_PROPERTY) or "[]"))
        return tuple(SourceFile(**row) for row in rows)
    except (TypeError, ValueError):
        return ()


def describe_again(files: tuple[SourceFile, ...], collection: str) -> tuple[SourceFile, ...]:
    """Return ``files`` as ``collection`` describes them now. Call it off the main thread.

    A file that the collection does not describe, such as the file of an item,
    loses its checksum, size, and update time.
    """
    assets: tuple[Asset, ...] = ()
    if collection:
        try:
            fetched = fetch_document(collection, refresh=True)
            assets = read_fetched(fetched, collection).assets
        except (OSError, ValueError, StacError) as error:
            log(f"{collection}: {error}")
    return tuple(found for file in files for found in source_files([file.href], assets, file.item))
