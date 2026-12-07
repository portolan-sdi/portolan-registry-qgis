"""Serve PMTiles archives to QGIS as XYZ vector tiles from a loopback server.

QGIS has no PMTiles vector tile provider. The server answers on 127.0.0.1
only for registered archives, each under a random token. An archive on the
Portolan tile service reads its tiles from the service instead.
"""

from __future__ import annotations

import json
import secrets
import threading
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import TYPE_CHECKING
from urllib.parse import unquote

from portolan_registry_qgis.core.i18n import _
from portolan_registry_qgis.core.pmtiles import PmtilesError, Reader
from portolan_registry_qgis.core.tile_service import (
    ServedTiles,
    served_tiles,
    shard_url,
    tilejson_url,
    tileset_of,
)
from portolan_registry_qgis.qgis_io.log import log

if TYPE_CHECKING:
    from collections.abc import Callable

__all__ = ["Archive", "PmtilesError", "TileServer", "open_archive", "read_tile"]  # i18n: skip


@dataclass(frozen=True)
class Archive:
    """A registered PMTiles archive."""

    url: str
    min_zoom: int
    max_zoom: int
    bounds: tuple[float, float, float, float] | None
    vector_layers: tuple[str, ...]
    reader: Reader = field(compare=False, repr=False)
    # The server answered Cache-Control: no-store, so no tile may reach disk.
    no_store: bool = False


def open_archive(url: str, fetch_range: Callable[[int, int], bytes] | None = None) -> Archive:
    """Read the header and metadata of the archive at the URL or path ``url``.

    Raises:
        PmtilesError: The archive cannot be read, or it holds raster tiles.
        OSError: The request failed.
    """
    if fetch_range is None:
        from portolan_registry_qgis.qgis_io.network import range_fetcher

        fetch_range = range_fetcher(url)
    reader = Reader(fetch_range)
    try:
        header = reader.header()
    except PmtilesError as error:
        # Translators: An error about the file at {url}.
        raise PmtilesError(_("{url}: {error}").format(url=url, error=error)) from error
    if header.tile_type != "mvt":
        raise PmtilesError(
            # Translators: {kind} is a tile format, such as "png".
            _("{url} holds {kind} tiles, not vector tiles").format(url=url, kind=header.tile_type)
        )
    metadata = reader.metadata()
    layers = metadata.get("vector_layers")
    names = (
        tuple(str(layer["id"]) for layer in layers if isinstance(layer, dict) and "id" in layer)
        if isinstance(layers, list)
        else ()
    )
    return Archive(
        url=url,
        min_zoom=header.min_zoom,
        max_zoom=header.max_zoom,
        bounds=header.bounds,
        vector_layers=names,
        reader=reader,
        # network.RemoteRange records it. Other fetchers have no such header.
        no_store=bool(getattr(fetch_range, "no_store", False)),
    )


def read_tile(archive: Archive, z: int, x: int, y: int) -> bytes | None:
    """Return one tile, decompressed, or None when the archive has no such tile."""
    return archive.reader.tile(z, x, y)


# The tokens last one QGIS session, so a day outlives every tile URL.
CACHE_CONTROL = "max-age=86400"


class TileHandler(BaseHTTPRequestHandler):
    """Answer the tile requests of one connection to the loopback server."""

    server: _Server
    # Kept connections let each handler thread reuse its remote TLS connection.
    protocol_version = "HTTP/1.1"
    # The handler writes the headers and the body in two writes. On a kept
    # connection, Nagle's algorithm holds the second write until the client
    # acknowledges the first, which delayed acknowledgment stalls for 40 ms.
    disable_nagle_algorithm = True
    # Close a connection that QGIS leaves idle, so its thread ends.
    timeout = 60

    def do_GET(self) -> None:
        parts = self.path.split("?", 1)[0].strip("/").split("/")
        archive = self.server.archives.get(parts[0]) if parts else None
        if archive is None or len(parts) != 4 or not parts[3].endswith(".pbf"):
            self.send_error(404)
            return
        try:
            z, x, y = int(parts[1]), int(parts[2]), int(parts[3][: -len(".pbf")])
        except ValueError:
            self.send_error(404)
            return
        try:
            tile = read_tile(archive, z, x, y)
        except OSError:
            self.send_error(502)
            return
        if not tile:
            # An absent tile is empty ocean, not an error. 204 keeps QGIS from
            # logging a network failure for each one.
            self.send_response(204)
            self.send_header("Cache-Control", _cache_control(archive))
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/vnd.mapbox-vector-tile")  # i18n: skip
        self.send_header("Content-Length", str(len(tile)))
        self.send_header("Cache-Control", _cache_control(archive))
        self.end_headers()
        self.wfile.write(tile)

    def log_message(self, format: str, *args: object) -> None:
        """Silence per-request logging; QGIS has its own network log."""


def _cache_control(archive: Archive) -> str:
    return "no-store" if archive.no_store else CACHE_CONTROL


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), TileHandler)
        self.archives: dict[str, Archive] = {}


class TileService:
    """The Portolan tile service at ``url``, with the lookup shards read this session."""

    def __init__(self, url: str) -> None:
        self.url = url
        self._shards: dict[str, object] = {}
        self._issued: set[str] = set()
        self._lock = threading.Lock()

    def tiles(self, href: str, fetch_bytes: Callable[[str], bytes]) -> ServedTiles | None:
        """Return the tiles of the archive at ``href`` on the service, or None. Safe off the main thread.

        A shard that cannot be read gives None for every archive in it, until QGIS restarts.
        """
        link = shard_url(self.url, href)
        with self._lock:
            known = link in self._shards
            shard = self._shards.get(link)
        if not known:
            shard = self._read(link, fetch_bytes)
            with self._lock:
                self._shards[link] = shard
        tileset = tileset_of(shard, href)
        if tileset is None:
            return None
        served = served_tiles(self._read(tilejson_url(self.url, tileset), fetch_bytes), href)
        if served is not None:
            with self._lock:
                self._issued.add(served.tiles)
        return served

    @staticmethod
    def _read(url: str, fetch_bytes: Callable[[str], bytes]) -> object:
        """Return the JSON document at ``url``, or None when it cannot be read."""
        try:
            return json.loads(fetch_bytes(url))
        except (OSError, ValueError) as error:
            log(_("Could not read {url}: {error}").format(url=url, error=error))
            return None

    def issued(self, source: str) -> bool:
        """Return whether a layer source reads tiles that the service gave this session."""
        # QGIS 4 percent-encodes the url parameter in a layer source.
        decoded = unquote(source)
        with self._lock:
            return any(tiles in decoded for tiles in self._issued)


class TileServer:
    """A loopback server for every PMTiles archive the plugin has opened.

    ``service`` is the tile service that serves the archives of the registry, or None.
    """

    def __init__(self, service: TileService | None = None) -> None:
        self.service = service
        self._server: _Server | None = None
        self._thread: threading.Thread | None = None
        # Each archive URL maps to its token and the archive behind it.
        self._known: dict[str, tuple[str, Archive]] = {}
        self._lock = threading.Lock()

    def _ensure_started(self) -> _Server:
        if self._server is None:
            self._server = _Server()
            self._thread = threading.Thread(
                target=self._server.serve_forever, name="portolan-pmtiles", daemon=True
            )
            self._thread.start()
        return self._server

    def register(self, archive: Archive) -> str:
        """Serve ``archive`` and return its XYZ URL template.

        An unchanged header keeps the reader and token, so cached tiles stay
        valid. A changed header gets a new token.
        """
        with self._lock:
            server = self._ensure_started()
            known = self._known.get(archive.url)
            if (
                known is not None
                and known[1].reader.header() == archive.reader.header()
                and known[1].no_store == archive.no_store
            ):
                token, archive = known
            else:
                token = secrets.token_urlsafe(16)
                self._known[archive.url] = (token, archive)
                for old, served in server.archives.items():
                    if served.url == archive.url:
                        server.archives[old] = archive
            server.archives[token] = archive
            port = server.server_address[1]
        return f"http://127.0.0.1:{port}/{token}/{{z}}/{{x}}/{{y}}.pbf"

    def archive(self, token: str) -> Archive | None:
        """Return the archive that the server serves under ``token``, or None."""
        with self._lock:
            return self._server.archives.get(token) if self._server is not None else None

    def serves(self, source: str) -> bool:
        """Return whether a layer source points at an archive this server or its service serves."""
        if self.service is not None and self.service.issued(source):
            return True
        with self._lock:
            if self._server is None:
                return False
            prefix = f"127.0.0.1:{self._server.server_address[1]}/"
            # QGIS 4 percent-encodes the url parameter in a layer source.
            decoded = unquote(source)
            return any(f"{prefix}{token}/" in decoded for token in self._server.archives)

    def stop(self) -> None:
        """Shut the server down. Layers that use it stop drawing."""
        with self._lock:
            if self._server is not None:
                # A kept connection outlives the listener. With no archives,
                # it answers 404.
                self._server.archives.clear()
                self._server.shutdown()
                self._server.server_close()
            if self._thread is not None:
                self._thread.join(timeout=5)
            self._server = self._thread = None
            self._known.clear()
