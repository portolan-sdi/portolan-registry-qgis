"""The QGIS settings that point the plugin at a registry, a browser, and a tile service."""

from __future__ import annotations

from qgis.core import QgsSettings

from portolan_registry_qgis.core.hrefs import BROWSER_URL
from portolan_registry_qgis.core.registry import REGISTRY_URL
from portolan_registry_qgis.core.tile_service import TILE_SERVICE_URL
from portolan_registry_qgis.qgis_io.tileserver import TileService

# A user can point the plugin at a registry mirror.
REGISTRY_URL_SETTING = "PortolanRegistry/registry_url"
# A user can point the browser links at a browser mirror.
BROWSER_URL_SETTING = "PortolanRegistry/browser_url"
# The tile service. An empty value turns the service off.
TILE_SERVICE_SETTING = "PortolanRegistry/tile_service_url"


def registry_url() -> str:
    """Return the URL of the registry that the plugin reads."""
    return QgsSettings().value(REGISTRY_URL_SETTING, REGISTRY_URL, type=str) or REGISTRY_URL


def browser_base() -> str:
    """Return the URL of the Portolan browser that the plugin links to."""
    return QgsSettings().value(BROWSER_URL_SETTING, BROWSER_URL, type=str) or BROWSER_URL


def tile_service() -> TileService | None:
    """Return the tile service that the settings name, or None when the setting is empty."""
    url = QgsSettings().value(TILE_SERVICE_SETTING, TILE_SERVICE_URL, type=str)
    return TileService(url) if url else None
