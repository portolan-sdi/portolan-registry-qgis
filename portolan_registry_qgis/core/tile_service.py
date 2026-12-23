"""Find the vector tiles of a PMTiles archive on the Portolan tile service.

The service serves the tiles of the PMTiles archives in the registry. A
lookup document maps each archive URL to its tileset IDs. The service splits
the lookup into shards by the first byte of the SHA-256 of the URL.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

# The tile service of the Portolan registry.
TILE_SERVICE_URL = "https://tiles.portolan-sdi.org"  # i18n: skip - a URL
# The TileJSON key that names the archive the tiles come from.
SOURCE_KEY = "portolan:source"  # i18n: skip - a TileJSON key


@dataclass(frozen=True)
class ServedTiles:
    """The vector tiles of one archive on the tile service."""

    # The archive URL, as the catalog gives it.
    url: str
    # The XYZ URL template of the tiles.
    tiles: str
    min_zoom: int
    max_zoom: int
    bounds: tuple[float, float, float, float] | None
    vector_layers: tuple[str, ...]


def _base(service: str) -> str:
    return service.rstrip("/")


def shard_prefix(href: str) -> str:
    """Return the shard of ``href``: the first byte of the SHA-256 of its UTF-8 text, in hex."""
    return hashlib.sha256(href.encode("utf-8")).hexdigest()[:2]


def shard_url(service: str, href: str) -> str:
    """Return the URL of the lookup shard that holds ``href``."""
    return f"{_base(service)}/lookup/{shard_prefix(href)}.json"


def tilejson_url(service: str, tileset: str) -> str:
    """Return the URL of the TileJSON of the tileset with the ID ``tileset``."""
    return f"{_base(service)}/vector/{tileset}/tilejson.json"  # i18n: skip - a URL


def tileset_of(shard: object, href: str) -> str | None:
    """Return the first tileset ID that the lookup ``shard`` gives for ``href``, or None."""
    by_href = shard.get("by_href") if isinstance(shard, dict) else None
    ids = by_href.get(href) if isinstance(by_href, dict) else None
    if isinstance(ids, list) and ids and isinstance(ids[0], str) and ids[0]:
        return ids[0]
    return None


def _zoom(value: object, default: int) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else default


def _bounds(value: object) -> tuple[float, float, float, float] | None:
    if not isinstance(value, list) or len(value) != 4:
        return None
    if not all(isinstance(part, (int, float)) and not isinstance(part, bool) for part in value):
        return None
    west, south, east, north = (float(part) for part in value)
    return west, south, east, north


def served_tiles(tilejson: object, href: str) -> ServedTiles | None:
    """Return the tiles that ``tilejson`` describes for the archive ``href``, or None.

    The plugin uses the tiles only for vector tiles of the same archive. A
    TileJSON without vector layers, without tile URLs, or of another archive gives None.
    """
    if not isinstance(tilejson, dict):
        return None
    source = tilejson.get(SOURCE_KEY)
    if source is not None and source != href:
        return None
    tiles = tilejson.get("tiles")
    layers = tilejson.get("vector_layers")
    if not isinstance(tiles, list) or not tiles or not isinstance(tiles[0], str):
        return None
    if not isinstance(layers, list):
        return None
    names = tuple(
        str(layer["id"]) for layer in layers if isinstance(layer, dict) and layer.get("id")
    )
    if not names:
        return None
    return ServedTiles(
        url=href,
        tiles=tiles[0],
        min_zoom=_zoom(tilejson.get("minzoom"), 0),
        max_zoom=_zoom(tilejson.get("maxzoom"), 14),
        bounds=_bounds(tilejson.get("bounds")),
        vector_layers=names,
    )
