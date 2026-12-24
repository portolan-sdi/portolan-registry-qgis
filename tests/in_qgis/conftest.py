"""Fixtures for tests that need PyQGIS. The directory skips where qgis is absent.

``catalog`` serves a small Portolan catalog over loopback HTTP with range
support. ``catalog["requests"]`` logs each request as ``(method, path)``.
"""

from __future__ import annotations

import faulthandler
import gc
import hashlib
import json
import os
import re
import shutil
import sys
import time
import uuid
from http.server import SimpleHTTPRequestHandler
from pathlib import Path
from types import FrameType
from typing import Any

import pytest

pytest.importorskip("qgis.core")

from osgeo import gdal, ogr, osr
from qgis.core import QgsApplication, QgsCoordinateReferenceSystem, QgsProject, QgsSettings
from qgis.gui import QgsMapCanvas, QgsMessageBar
from qgis.PyQt.QtWidgets import QMainWindow

from portolan_registry_qgis.core.provenance import SourceFile
from portolan_registry_qgis.qgis_io.credit import FILES_PROPERTY
from tests.index_file import Entry, write_index
from tests.loopback import base_url, serve
from tests.points import write_points
from tests.stac_builders import box_polygon, make_catalog, make_collection, make_item

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
gdal.UseExceptions()

_RANGE = re.compile(r"bytes=(\d+)-(\d*)")


class RangeHandler(SimpleHTTPRequestHandler):
    """Static files with single-range support, which GDAL's /vsicurl/ needs."""

    _remaining: int | None

    def send_head(self):
        header = self.headers.get("Range")
        path = Path(self.translate_path(self.path))
        if header is None or not path.is_file():
            return super().send_head()
        match = _RANGE.fullmatch(header.strip())
        size = path.stat().st_size
        if match is None:
            self.send_error(416)
            return None
        start = int(match.group(1))
        end = min(int(match.group(2)) if match.group(2) else size - 1, size - 1)
        if start >= size:
            self.send_error(416)
            return None
        handle = path.open("rb")
        handle.seek(start)
        self.send_response(206)
        self.send_header("Content-Type", self.guess_type(str(path)))
        self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.send_header("Content-Length", str(end - start + 1))
        self.send_header("Accept-Ranges", "bytes")
        self.end_headers()
        self._remaining = end - start + 1
        return handle

    def copyfile(self, source, outputfile):
        remaining = getattr(self, "_remaining", None)
        if remaining is None:
            super().copyfile(source, outputfile)
            return
        while remaining > 0:
            chunk = source.read(min(65536, remaining))
            if not chunk:
                break
            outputfile.write(chunk)
            remaining -= len(chunk)
        self._remaining = None

    def log_message(self, format, *args):
        pass

    def log_request(self, code="-", size="-"):
        # The tests read this log to count the requests GDAL sends.
        requests = getattr(self.server, "requests", None)
        if requests is not None:
            requests.append((self.command, self.path))


@pytest.fixture(autouse=True)
def no_bookmarks():
    """Start and end each test with no favorite or recent collection in the settings."""
    from portolan_registry_qgis.qgis_io import index

    for key in (index.FAVORITES_SETTING, index.RECENT_SETTING):
        QgsSettings().remove(key)
    yield
    for key in (index.FAVORITES_SETTING, index.RECENT_SETTING):
        QgsSettings().remove(key)


@pytest.fixture(autouse=True)
def no_tile_service():
    """Turn the tile service off, so no test reads the live service unless it sets one."""
    from portolan_registry_qgis.qgis_io.settings import TILE_SERVICE_SETTING

    QgsSettings().setValue(TILE_SERVICE_SETTING, "")
    yield
    QgsSettings().remove(TILE_SERVICE_SETTING)


def write_tile_service(root: Path, base: str, archive: str, tiles: str, **tilejson: Any) -> str:
    """Write a tile service under ``root`` that serves ``archive`` at the XYZ URL ``tiles``.

    Return the service URL. ``tilejson`` replaces keys of the TileJSON.
    """
    from portolan_registry_qgis.core.tile_service import shard_prefix

    name = f"service-{uuid.uuid4().hex[:8]}"
    folder = root / name
    (folder / "lookup").mkdir(parents=True)
    lookup = {"schema": 1, "by_href": {archive: ["cat/points"]}}
    (folder / "lookup" / f"{shard_prefix(archive)}.json").write_text(json.dumps(lookup))
    document = {
        "tilejson": "3.0.0",
        "tiles": [tiles],
        "minzoom": 0,
        "maxzoom": 14,
        "vector_layers": [{"id": "points"}],
        "portolan:source": archive,
        **tilejson,
    }
    (folder / "vector" / "cat" / "points").mkdir(parents=True)
    (folder / "vector" / "cat" / "points" / "tilejson.json").write_text(json.dumps(document))
    return f"{base}/{name}"


@pytest.fixture(scope="session", autouse=True)
def qgis_app():
    app = QgsApplication([], False)
    app.initQgis()
    yield app
    # Widgets that outlive the application crash the final garbage
    # collection, so collect them while Qt still exists.
    QgsProject.instance().clear()
    # QGIS 3.34 leaks the error of a failed Processing tool, with the frame of its test.
    # A raster layer in that frame would outlive GDAL and crash the interpreter.
    for item in gc.get_objects():
        if isinstance(item, FrameType) and item.f_code.co_name.startswith("test_"):
            item.clear()
    gc.collect()
    app.processEvents()
    app.exitQgis()


PARQUET = "application/vnd.apache.parquet"
PMTILES = "application/vnd.pmtiles"
COG = "image/tiff; application=geotiff; profile=cloud-optimized"
CSV = "text/csv"
BOX = (11.0, 44.0, 13.0, 45.0)


def data(href, media=PARQUET, role="data", **fields):
    """Return a STAC asset."""
    return {"href": href, "type": media, "roles": [role], **fields}


def publish(catalog, name, items=(), gone=(), **fields):
    """Write a collection and its ``items`` into a folder ``name``, and return its URL.

    ``gone`` holds the hrefs of linked items that do not exist.
    """
    folder = catalog["root"] / name
    folder.mkdir(exist_ok=True)
    for item in items:
        (folder / f"{item['id']}.json").write_text(json.dumps(item))
    links = [*(f"./{item['id']}.json" for item in items), *gone]
    (folder / "collection.json").write_text(json.dumps(make_collection(name, links, **fields)))
    return f"{catalog['base']}/{name}/collection.json"


def files_of(layer):
    """Return the source files that the plugin recorded on ``layer``."""
    return [SourceFile(**row) for row in json.loads(layer.customProperty(FILES_PROPERTY))]


def slow_down(monkeypatch, module, name):
    """Make the function ``name`` return half a second after its work, and return its results."""
    results = []
    work = getattr(module, name)

    def slow(*args, **kwargs):
        results.append(work(*args, **kwargs))
        time.sleep(0.5)
        return results[-1]

    monkeypatch.setattr(module, name, slow)
    return results


def wait_for(predicate, timeout=30.0):
    """Process Qt events until ``predicate()`` is true.

    On a timeout, the stack of each thread goes to stderr, and the message names the running tasks.
    """
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            faulthandler.dump_traceback(file=sys.stderr, all_threads=True)
            tasks = [task.description() for task in QgsApplication.taskManager().activeTasks()]
            msg = f"Condition not met in time. Running tasks: {tasks}"
            raise TimeoutError(msg)
        QgsApplication.processEvents()
        time.sleep(0.01)


class FakeIface:
    """The parts of QgisInterface the plugin calls."""

    def __init__(self):
        self.window = QMainWindow()
        self.canvas = QgsMapCanvas()
        self.canvas.setDestinationCrs(QgsCoordinateReferenceSystem("EPSG:4326"))
        self.canvas.resize(400, 400)
        self.bar = QgsMessageBar()
        self.menu = []
        self.toolbar = []
        self.drop_handlers = []
        self.layer_actions = {}
        self.active_layer = None

    def mainWindow(self):
        return self.window

    def mapCanvas(self):
        return self.canvas

    def messageBar(self):
        return self.bar

    def addDockWidget(self, area, dock):
        self.window.addDockWidget(area, dock)
        dock.show()

    def removeDockWidget(self, dock):
        self.window.removeDockWidget(dock)

    def registerCustomDropHandler(self, handler):
        self.drop_handlers.append(handler)

    def unregisterCustomDropHandler(self, handler):
        self.drop_handlers.remove(handler)

    def addPluginToWebMenu(self, _menu, action):
        self.menu.append(action)

    def removePluginWebMenu(self, _menu, action):
        self.menu.remove(action)

    def activeLayer(self):
        return self.active_layer

    def addCustomActionForLayerType(self, action, _menu, _type, _all_layers):
        self.layer_actions[action] = []

    def addCustomActionForLayer(self, action, layer):
        self.layer_actions[action].append(layer.id())

    def removeCustomActionForLayerType(self, action):
        return self.layer_actions.pop(action, None) is not None

    def addWebToolBarIcon(self, action):
        self.toolbar.append(action)

    def removeWebToolBarIcon(self, action):
        self.toolbar.remove(action)


@pytest.fixture
def iface():
    fake = FakeIface()
    yield fake
    QgsProject.instance().clear()
    for widget in (fake.canvas, fake.bar, fake.window):
        widget.deleteLater()
    QgsApplication.processEvents()


def _points(path: Path) -> None:
    srs = osr.SpatialReference()
    srs.ImportFromEPSG(4326)
    srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    driver = ogr.GetDriverByName("GeoJSON")
    source = driver.CreateDataSource(str(path))
    layer = source.CreateLayer("points", srs, ogr.wkbPoint)
    layer.CreateField(ogr.FieldDefn("name", ogr.OFTString))
    for i in range(200):
        feature = ogr.Feature(layer.GetLayerDefn())
        feature.SetField("name", f"p{i}")
        feature.SetGeometry(ogr.CreateGeometryFromWkt(f"POINT ({11 + i * 0.01} {44 + i * 0.005})"))
        layer.CreateFeature(feature)
    source = None


def _raster(path: Path, west: float = 11.0, north: float = 45.0, value: int = 120) -> None:
    memory = gdal.GetDriverByName("MEM").Create("", 64, 64, 1, gdal.GDT_Byte)
    memory.SetGeoTransform((west, 0.01, 0, north, 0, -0.01))
    srs = osr.SpatialReference()
    srs.ImportFromEPSG(4326)
    memory.SetProjection(srs.ExportToWkt())
    memory.GetRasterBand(1).Fill(value)
    gdal.Translate(str(path), memory, format="COG")


# Two COG items, 0.64 degrees square, side by side along the parallel 44.
TILES = {"a": (11.0, 44.64), "b": (12.0, 44.64)}
# The date of each tile item, so a range of years can keep one of them.
TILE_DATES = {"a": "2026-01-01T00:00:00Z", "b": "2020-01-01T00:00:00Z"}


def _tile_item(key: str, assets: dict[str, Any]) -> dict[str, Any]:
    """Return the item of the tile ``key``, in its collection's folder."""
    west, north = TILES[key]
    bbox = [west, north - 0.64, west + 0.64, north]
    return make_item(
        key,
        bbox,
        [{"rel": "collection", "href": "../collection.json"}],
        geometry=box_polygon(bbox),
        properties={"datetime": TILE_DATES[key]},
        assets=assets,
    )


def _tiles(root: Path) -> None:
    """Write a collection of two COG items and its stac-geoparquet mirror.

    The root catalog does not link the collection. Item ``a`` names its COG
    relative to the mirror, and item ``b`` relative to its ``self`` link.
    """
    import duckdb

    folder = root / "tiles"
    rows = []
    for index, (key, (west, north)) in enumerate(TILES.items()):
        (folder / key).mkdir(parents=True)
        _raster(folder / key / f"{key}.tif", west, north, 50 + index * 100)
        bbox = [west, north - 0.64, west + 0.64, north]
        item = _tile_item(
            key,
            {
                "thumbnail": {
                    "href": "../../logo.png",
                    "type": "image/png",
                    "roles": ["thumbnail"],
                },
                "image": {
                    "href": f"./{key}.tif",
                    "type": "image/tiff; application=geotiff; profile=cloud-optimized",
                    "roles": ["data"],
                },
            },
        )
        (folder / key / f"{key}.json").write_text(json.dumps(item))
        # An asset href is relative to its item document. Item a has no self
        # link, as in the GHSL mirror, so its document comes from the
        # collection's item link with the same ID.
        href, links = (f"./{key}.tif", "[]") if key == "a" else (f"./{key}.tif", None)
        if links is None:
            links = f"[{{'rel': 'self', 'href': './{key}/{key}.json'}}]"
        rows.append(
            f"SELECT '{key}' AS id, "
            f"{{'xmin': {bbox[0]}, 'ymin': {bbox[1]}, 'xmax': {bbox[2]}, 'ymax': {bbox[3]}}} AS bbox, "
            f"ST_MakeEnvelope({bbox[0]}, {bbox[1]}, {bbox[2]}, {bbox[3]}) AS geometry, "
            f"{{'thumbnail': {{'href': '../logo.png', 'type': 'image/png', 'roles': ['thumbnail']}}, "
            f"'image': {{'href': '{href}', 'type': 'image/tiff; application=geotiff', "
            f"'roles': ['data']}}}} AS assets, "
            f"{links}::STRUCT(rel VARCHAR, href VARCHAR)[] AS links, "
            f"TIMESTAMPTZ '{TILE_DATES[key]}' AS datetime"
        )
    con = duckdb.connect()
    con.execute("INSTALL spatial; LOAD spatial;")
    con.execute(
        f"COPY ({' UNION ALL '.join(rows)}) TO '{folder / 'items.parquet'}' (FORMAT parquet)"
    )
    con.close()
    collection = make_collection(
        "tiles",
        [f"./{key}/{key}.json" for key in TILES],
        title="Test tiles",
        description="Two COG items.",
        license="CC-BY-4.0",
        providers=[{"name": "Tile Survey", "roles": ["licensor"]}],
        extent={
            "spatial": {"bbox": [[11.0, 44.0, 12.64, 44.64]]},
            "temporal": {"interval": [[None, None]]},
        },
        assets={
            "mirror": {
                "href": "./items.parquet",
                "type": "application/vnd.apache.parquet",
                "roles": ["collection-mirror"],
            }
        },
    )
    (folder / "collection.json").write_text(json.dumps(collection))


# The quarter items of the quarters collection, and the tile that each quarter's index lists.
QUARTERS = {"2025.Q3": "a", "2025.Q4": "b"}


def _quarters(root: Path) -> None:
    """Write a partitioned collection whose quarter items each hold an index and an overview.

    As in the Sentinel-2 quarterly mosaics, the collection's ``table:columns``
    describe the ``items.parquet`` files that its ``partition:glob`` names. The
    items give no columns, and each index row names a COG of the tiles collection.
    """
    import duckdb

    folder = root / "quarters"
    con = duckdb.connect()
    for quarter, key in QUARTERS.items():
        part = folder / f"quarter={quarter}"
        part.mkdir(parents=True)
        _raster(part / "overview.tif", 10.0, 45.0, 90)
        west, north = TILES[key]
        bbox = [west, north - 0.64, west + 0.64, north]
        con.execute(
            f"COPY (SELECT '{quarter}-{key}' AS id, "
            f"{{'xmin': {bbox[0]}, 'ymin': {bbox[1]}, 'xmax': {bbox[2]}, 'ymax': {bbox[3]}}} AS bbox, "
            f"{{'image': {{'href': '../../tiles/{key}/{key}.tif', "
            "'type': 'image/tiff; application=geotiff', 'roles': ['data', 'visual']}} AS assets, "
            "[]::STRUCT(rel VARCHAR, href VARCHAR)[] AS links) "
            f"TO '{part / 'items.parquet'}' (FORMAT parquet)"
        )
        item = make_item(
            quarter,
            [10.0, 43.0, 13.0, 45.0],
            [{"rel": "collection", "href": "../collection.json"}],
            geometry=box_polygon([10.0, 43.0, 13.0, 45.0]),
            properties={"datetime": "2025-10-01T00:00:00Z"},
            assets={
                "data": {
                    "href": "./items.parquet",
                    "type": "application/vnd.apache.parquet",
                    "title": f"Item index, {quarter}",
                    "roles": ["data"],
                },
                "overview": {
                    "href": "./overview.tif",
                    "type": "image/tiff; application=geotiff; profile=cloud-optimized",
                    "title": f"Browse mosaic, {quarter}",
                    "roles": ["overview", "visual"],
                },
            },
        )
        (part / f"{quarter}.json").write_text(json.dumps(item))
    con.close()
    partitions: dict[str, Any] = {
        "partition:glob": "./quarter=*/items.parquet",
        "table:columns": [{"name": name} for name in ("id", "bbox", "assets", "links")],
    }
    collection = make_collection(
        "quarters",
        [f"./quarter={quarter}/{quarter}.json" for quarter in QUARTERS],
        title="Quarter mosaics",
        description="Two quarters, each with an index of tiles and a browse mosaic.",
        license="CC-BY-4.0",
        extent={
            "spatial": {"bbox": [[10.0, 43.0, 13.0, 45.0]]},
            "temporal": {"interval": [[None, None]]},
        },
        assets={},
        **partitions,
    )
    (folder / "collection.json").write_text(json.dumps(collection))


# The years of the yearly collection, and the pixel value of its COGs in each year.
YEARS = {2020: 30, 2022: 220}


def _yearly(root: Path) -> None:
    """Write a collection of year catalogs, each with the two tiles, and its mirror.

    The collection links the year catalogs, not the items, as in GLC-FCS30D.
    Each mirror row has a ``self`` link relative to the mirror file, and a COG
    href relative to the item.
    """
    import duckdb

    folder = root / "yearly"
    rows = []
    for year, value in YEARS.items():
        start, end = f"{year}-01-01T00:00:00Z", f"{year}-12-31T23:59:59Z"
        for key, (west, north) in TILES.items():
            (folder / str(year) / key).mkdir(parents=True)
            _raster(folder / str(year) / key / f"{key}.tif", west, north, value)
            bbox = [west, north - 0.64, west + 0.64, north]
            item = make_item(
                f"{year}-{key}",
                bbox,
                [{"rel": "parent", "href": "../catalog.json"}],
                geometry=box_polygon(bbox),
                properties={"datetime": None, "start_datetime": start, "end_datetime": end},
                assets={
                    "data": {
                        "href": f"./{key}.tif",
                        "type": "image/tiff; application=geotiff; profile=cloud-optimized",
                        "roles": ["data"],
                    }
                },
            )
            (folder / str(year) / key / f"{key}.json").write_text(json.dumps(item))
            rows.append(
                f"SELECT '{year}-{key}' AS id, "
                f"{{'xmin': {bbox[0]}::DOUBLE, 'ymin': {bbox[1]}::DOUBLE, "
                f"'xmax': {bbox[2]}::DOUBLE, 'ymax': {bbox[3]}::DOUBLE}} AS bbox, "
                f"{{'data': {{'href': './{key}.tif', "
                "'type': 'image/tiff; application=geotiff', 'roles': ['data']}} AS assets, "
                f"[{{'rel': 'self', 'href': './{year}/{key}/{key}.json'}}] AS links, "
                f"TIMESTAMPTZ '{start}' AS start_datetime, TIMESTAMPTZ '{end}' AS end_datetime"
            )
        year_catalog = make_catalog(
            str(year),
            other_links=[
                {"rel": "item", "href": f"./{key}/{key}.json", "title": key} for key in TILES
            ],
            title=str(year),
        )
        (folder / str(year) / "catalog.json").write_text(json.dumps(year_catalog))
    con = duckdb.connect()
    con.execute(
        f"COPY ({' UNION ALL '.join(rows)}) TO '{folder / 'items.parquet'}' (FORMAT parquet)"
    )
    con.close()
    collection = make_collection(
        "yearly",
        other_links=[
            {"rel": "child", "href": f"./{year}/catalog.json", "title": str(year)} for year in YEARS
        ],
        title="Yearly tiles",
        description="The two tiles in two years, in year catalogs.",
        license="CC-BY-4.0",
        extent={
            "spatial": {"bbox": [[11.0, 44.0, 12.64, 44.64]]},
            "temporal": {"interval": [["2020-01-01T00:00:00Z", "2022-12-31T23:59:59Z"]]},
        },
        assets={
            "mirror": {
                "href": "./items.parquet",
                "type": "application/vnd.apache.parquet",
                "roles": ["collection-mirror"],
            }
        },
    )
    (folder / "collection.json").write_text(json.dumps(collection))


def _tables(root: Path) -> None:
    """Write CSV files with and without coordinates, and Parquet with no geometry."""
    import duckdb

    folder = root / "table"
    folder.mkdir()
    lines = ["id,Name,Longitude,LAT"]
    lines += [f"{i},p{i},{11 + i * 0.01},{44 + i * 0.005}" for i in range(20)]
    (folder / "points.csv").write_text("\n".join(lines) + "\n")
    (folder / "plain.csv").write_text("id;name;score\n1;a;1.5\n2;b;2.5\n3;c;3.5\n")
    con = duckdb.connect()
    con.execute(
        f"COPY (SELECT i AS id, 'r' || i AS name, i * 2.5 AS score FROM range(30) t(i)) "
        f"TO '{folder / 'plain.parquet'}' (FORMAT parquet)"
    )
    con.close()


def _parquet_items(root: Path) -> None:
    """Write a collection of two items, each with one GeoParquet file of 200 points."""
    folder = root / "parts"
    for key in ("a", "b"):
        (folder / key).mkdir(parents=True)
        _parquet(folder / key / f"{key}.parquet")
        bbox = [11.0, 44.0, 13.0, 45.0]
        item = make_item(
            key,
            bbox,
            [{"rel": "collection", "href": "../collection.json"}],
            geometry=box_polygon(bbox),
            properties={"datetime": "2026-01-01T00:00:00Z"},
            assets={
                "data": {
                    "href": f"./{key}.parquet",
                    "type": "application/vnd.apache.parquet",
                    "roles": ["data"],
                }
            },
        )
        (folder / key / f"{key}.json").write_text(json.dumps(item))
    parts = make_collection(
        "parts",
        ["./a/a.json", "./b/b.json"],
        title="Test parts",
        description="Two GeoParquet items.",
        license="CC-BY-4.0",
        extent={
            "spatial": {"bbox": [[11.0, 44.0, 13.0, 45.0]]},
            "temporal": {"interval": [[None, None]]},
        },
    )
    (folder / "collection.json").write_text(json.dumps(parts))


def _parquet(path: Path) -> None:
    """Write 200 points as GeoParquet with a bbox covering column, as DuckDB does.

    The date and timestamp columns guard against the memory-layer bug that
    loaded such files with no features.
    """
    import duckdb

    con = duckdb.connect()
    con.execute("INSTALL spatial; LOAD spatial;")
    write_points(
        con,
        path,
        "'p' || i AS name, i * 0.5 AS score, DATE '2026-01-01' + i::INT AS day, "
        "TIMESTAMP '2026-01-01 03:00:00' + to_hours(i::BIGINT) AS seen",
    )
    con.close()


def _images(root: Path, collection: Path) -> None:
    """Write a logo, a Lucide-style icon drawn in currentColor, and a thumbnail."""
    from qgis.PyQt.QtGui import QColor, QImage

    for path, size, color in (
        (root / "logo.png", (120, 40), "#2f7d63"),
        (collection / "thumbnail.png", (320, 200), "#4163cc"),
    ):
        image = QImage(*size, QImage.Format.Format_ARGB32)
        image.fill(QColor(color))
        assert image.save(str(path))
    (root / "leaf.svg").write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" '
        'viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">'
        '<circle cx="12" cy="12" r="9"/></svg>'
    )


def _multihash(path: Path) -> str:
    return "1220" + hashlib.sha256(path.read_bytes()).hexdigest()


def _asset(path: Path, href: str, media: str, roles: list[str]) -> dict:
    return {
        "href": href,
        "type": media,
        "roles": roles,
        "file:size": path.stat().st_size,
        "file:checksum": _multihash(path),
    }


def _build(root: Path) -> dict:
    collection = root / "points"
    (collection / "styles").mkdir(parents=True)
    geojson = collection / "points.geojson"
    _points(geojson)
    gdal.VectorTranslate(
        str(root / "points.pmtiles"),
        str(geojson),
        format="PMTiles",
        datasetCreationOptions=["MINZOOM=0", "MAXZOOM=8", "NAME=points"],
        layerName="points",
    )
    shutil.copy(root / "points.pmtiles", root / "other.pmtiles")
    _raster(collection / "relief.tif")
    _parquet(root / "points.parquet")
    _tiles(root)
    _yearly(root)
    _quarters(root)
    _parquet_items(root)
    _tables(root)
    _images(root, collection)
    style: dict[str, Any] = {
        "version": 8,
        "name": "Points in red",
        "sources": {"data": {"type": "vector", "url": "pmtiles://../../points.pmtiles"}},
        "layers": [
            {
                "id": "points",
                "type": "circle",
                "source": "data",
                "source-layer": "points",
                "paint": {"circle-color": "#ff0000", "circle-radius": 6},
            }
        ],
    }
    (collection / "styles" / "red.json").write_text(json.dumps(style))
    # The second style names its archive as a bare relative path, the form
    # the specification's prose shows, with no pmtiles:// scheme.
    blue = {
        **style,
        "name": "Points in blue",
        "sources": {"data": {"type": "vector", "url": "../../points.pmtiles"}},
        "layers": [
            {**style["layers"][0], "paint": {"circle-color": "#0000ff", "circle-radius": 6}}
        ],
    }
    (collection / "styles" / "blue.json").write_text(json.dumps(blue))
    assets = {
        "geojson": _asset(geojson, "./points.geojson", "application/geo+json", ["data"]),
        "relief": _asset(
            collection / "relief.tif",
            "./relief.tif",
            "image/tiff; application=geotiff; profile=cloud-optimized",
            ["data"],
        ),
        "visual": _asset(
            root / "points.pmtiles", "../points.pmtiles", "application/vnd.pmtiles", ["visual"]
        ),
        "style-red": _asset(
            collection / "styles" / "red.json",
            "./styles/red.json",
            "application/vnd.mapbox.style+json",
            ["style", "default"],
        ),
        "style-blue": _asset(
            collection / "styles" / "blue.json",
            "./styles/blue.json",
            "application/vnd.mapbox.style+json",
            ["style"],
        ),
    }
    assets["thumbnail"] = _asset(
        collection / "thumbnail.png", "./thumbnail.png", "image/png", ["thumbnail"]
    )
    assets["data"] = _asset(
        root / "points.parquet", "../points.parquet", "application/vnd.apache.parquet", ["data"]
    )
    links: list[dict[str, Any]] = [
        {"rel": "root", "href": "../catalog.json"},
        {"rel": "icon", "href": "../leaf.svg", "type": "image/svg+xml"},
        {
            "rel": "pmtiles",
            "href": "../points.pmtiles",
            "type": "application/vnd.pmtiles",
            "title": "Point tiles",
            "pmtiles:layers": ["points"],
        },
    ]
    points = make_collection(
        "points",
        other_links=links,
        title="Test points",
        description="Points along a line near Bologna.",
        license="CC-BY-4.0",
        providers=[
            {"name": "Mirror Inc", "roles": ["host"]},
            {"name": "City of Bologna", "roles": ["producer"]},
        ],
        extent={
            "spatial": {"bbox": [[11.0, 44.0, 13.0, 45.0]]},
            "temporal": {"interval": [[None, None]]},
        },
        assets=assets,
    )
    (collection / "collection.json").write_text(json.dumps(points))
    children = [
        {"rel": "root", "href": "./catalog.json"},
        {"rel": "child", "href": "./points/collection.json", "title": "Test points"},
        {"rel": "child", "href": "./missing/collection.json", "title": "Missing"},
    ]
    test_catalog = make_catalog(
        "test",
        other_links=children,
        title="Test catalog",
        description="A catalog the tests build.",
    )
    (root / "catalog.json").write_text(json.dumps(test_catalog))
    return {}


def _stored(root: Path, base: str) -> None:
    """Write a collection whose items name the tile COGs as ``s3://tiles/`` hrefs.

    Only the collection gives the ``storage:schemes`` entry, whose endpoint is
    the loopback server. Without it, the hrefs fall back to the AWS host.
    """
    folder = root / "stored"
    for key in TILES:
        (folder / key).mkdir(parents=True)
        item = _tile_item(
            key,
            {
                "image": {
                    "href": f"s3://tiles/{key}/{key}.tif",
                    "type": "image/tiff; application=geotiff; profile=cloud-optimized",
                    "roles": ["data"],
                    "storage:refs": ["loopback"],
                }
            },
        )
        (folder / key / f"{key}.json").write_text(json.dumps(item))
    schemes: dict[str, Any] = {"loopback": {"type": "custom-s3", "platform": base}}
    collection = make_collection(
        "stored",
        [f"./{key}/{key}.json" for key in TILES],
        title="Stored tiles",
        description="Tiles at an S3 endpoint that the collection names.",
        license="CC0-1.0",
        extent={
            "spatial": {"bbox": [[11.0, 44.0, 12.64, 44.64]]},
            "temporal": {"interval": [[None, None]]},
        },
    )
    collection["storage:schemes"] = schemes
    (folder / "collection.json").write_text(json.dumps(collection))
    _stored_index(root / "stored-index", schemes)


def _stored_index(folder: Path, schemes: dict[str, Any]) -> None:
    """Write a catalog, a child collection with ``schemes``, and an item with an index of tile a.

    The index rows name the COG as an ``s3://tiles/`` href that refers to the scheme.
    """
    import duckdb

    part = folder / "tiles" / "idx"
    part.mkdir(parents=True)
    west, north = TILES["a"]
    bbox = [west, north - 0.64, west + 0.64, north]
    row = (
        "SELECT 'a' AS id, "
        f"{{'xmin': {bbox[0]}, 'ymin': {bbox[1]}, 'xmax': {bbox[2]}, 'ymax': {bbox[3]}}} AS bbox, "
        "{'image': {'href': 's3://tiles/a/a.tif', 'type': 'image/tiff; application=geotiff', "
        "'roles': ['data'], 'storage:refs': ['loopback']}} AS assets, "
        "[]::STRUCT(rel VARCHAR, href VARCHAR)[] AS links"
    )
    con = duckdb.connect()
    con.execute(f"COPY ({row}) TO '{part / 'items.parquet'}' (FORMAT parquet)")
    con.close()
    item = make_item(
        "idx",
        bbox,
        [{"rel": "collection", "href": "../collection.json"}],
        geometry=box_polygon(bbox),
        properties={"datetime": TILE_DATES["a"]},
        assets={
            "rows": {
                "href": "./items.parquet",
                "type": "application/vnd.apache.parquet",
                "roles": ["collection-mirror"],
            }
        },
    )
    (part / "idx.json").write_text(json.dumps(item))
    collection = make_collection("stored-index", ["./idx/idx.json"], title="Stored index")
    collection["storage:schemes"] = schemes
    (folder / "tiles" / "collection.json").write_text(json.dumps(collection))
    catalog = make_catalog("stored-catalog", ["./tiles/collection.json"])
    (folder / "catalog.json").write_text(json.dumps(catalog))


def _search_catalog(root: Path, base: str) -> None:
    """Write a catalog with a collection two levels down, its index, and three registries.

    ``search-registry.json`` links the index. ``broken-index-registry.json``
    links a missing file, and ``old-index-registry.json`` a file without ``parents``.
    """
    import duckdb

    folder = root / "search"
    (folder / "themes" / "buildings").mkdir(parents=True)
    top = f"{base}/search/catalog.json"
    themes = f"{base}/search/themes/catalog.json"
    buildings = f"{base}/search/themes/buildings/collection.json"
    (folder / "catalog.json").write_text(
        json.dumps(
            make_catalog(
                "search",
                other_links=[{"rel": "child", "href": "./themes/catalog.json", "title": "Themes"}],
                title="Search catalog",
            )
        )
    )
    (folder / "themes" / "catalog.json").write_text(
        json.dumps(
            make_catalog(
                "themes",
                other_links=[
                    {"rel": "child", "href": "./buildings/collection.json", "title": "Edifici"}
                ],
                title="Themes",
            )
        )
    )
    columns = [
        {"name": "year_built", "type": "int32", "description": "The year of construction"},
        {"name": "geometry", "type": "binary"},
    ]
    collection: dict[str, Any] = make_collection(
        "buildings",
        title="Edifici particellari",
        description="Building footprints.",
        license="CC-BY-4.0",
        keywords=["buildings"],
        extent={
            "spatial": {"bbox": [[11.2, 44.4, 11.5, 44.6]]},
            "temporal": {"interval": [["2019-01-01T00:00:00Z", "2024-12-31T00:00:00Z"]]},
        },
    )
    collection["table:columns"] = columns
    (folder / "themes" / "buildings" / "collection.json").write_text(json.dumps(collection))
    entries = [
        Entry("search", top, "Search catalog", type="Catalog"),
        Entry("themes", themes, "Themes", parents=(top,), type="Catalog"),
        Entry(
            "buildings",
            buildings,
            "Edifici particellari",
            parents=(top, themes),
            bbox=(11.2, 44.4, 11.5, 44.6),
            start="2019-01-01T00:00:00Z",
            end="2024-12-31T00:00:00Z",
            keywords=("buildings",),
        ),
        # The tree has no row for this collection, so the window opens it on its own.
        Entry(
            "gone",
            f"{base}/search/themes/gone/collection.json",
            "Edifici scomparsi",
            parents=(top, themes),
        ),
    ]
    con = duckdb.connect()
    write_index(con, folder / "collections.parquet", entries)
    write_index(con, folder / "old.parquet", entries, drop=("parents",))
    con.close()
    entry = {
        "rel": "child",
        "href": top,
        "title": "Search catalog",
        "bbox": [11.2, 44.4, 11.5, 44.6],
        "portolan_registry:id": "search",
        "portolan_registry:status": "valid",
    }
    parquet = "application/vnd.apache.parquet"
    for name, index in (
        ("search-registry.json", "collections.parquet"),
        ("broken-index-registry.json", "missing.parquet"),
        ("old-index-registry.json", "old.parquet"),
    ):
        data = {"rel": "data", "href": f"./search/{index}", "type": parquet}
        (root / name).write_text(
            json.dumps(make_catalog("portolan-registry", other_links=[entry, data]))
        )


def _registries(root: Path, base: str) -> None:
    """Write the registry of the test catalog, and a second one for the mosaic tests."""
    entry = {
        "rel": "child",
        "href": f"{base}/catalog.json",
        "title": "Test catalog",
        "bbox": [11.0, 44.0, 13.0, 45.0],
        "portolan_registry:id": "test",
        "portolan_registry:status": "valid",
        "portolan_registry:collection_count": 1,
        "portolan_registry:total_size_bytes": 123456,
        "portolan_registry:licenses": {"CC-BY-4.0": 1},
        "portolan_registry:logo": {"href": f"{base}/logo.png", "type": "image/png"},
    }
    (root / "registry.json").write_text(
        json.dumps(make_catalog("portolan-registry", other_links=[entry]))
    )
    # A second registry lists a catalog of the tiles collection alone, for
    # the mosaic tests. The first registry stays as the other tests expect.
    tiles_catalog = make_catalog(
        "tiles-catalog",
        other_links=[{"rel": "child", "href": "./tiles/collection.json", "title": "Test tiles"}],
        title="Tiles catalog",
        description="A catalog of COG items.",
    )
    (root / "tiles-catalog.json").write_text(json.dumps(tiles_catalog))
    tiles_entry = {
        **entry,
        "href": f"{base}/tiles-catalog.json",
        "title": "Tiles catalog",
        "portolan_registry:id": "tiles",
    }
    (root / "tiles-registry.json").write_text(
        json.dumps(make_catalog("portolan-registry", other_links=[tiles_entry]))
    )


@pytest.fixture(scope="session")
def catalog(tmp_path_factory):
    """Serve a built catalog. Yields a dict with ``url``, ``base``, and ``root``."""
    root = tmp_path_factory.mktemp("catalog")
    info = _build(root)

    def handler(*args, **kwargs):
        return RangeHandler(*args, directory=str(root), **kwargs)

    with serve(handler) as server:
        server.requests = []
        base = base_url(server)
        _registries(root, base)
        _search_catalog(root, base)
        _stored(root, base)
        yield {
            "url": f"{base}/catalog.json",
            "base": base,
            "root": root,
            "requests": server.requests,
            **info,
        }


@pytest.fixture
def asked(tmp_path, monkeypatch):
    """Download into ``tmp_path`` and answer Yes to each question.

    The list collects the text of each question the window asks.
    """
    from qgis.PyQt.QtWidgets import QFileDialog, QMessageBox

    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *a: str(tmp_path))
    texts = []

    def answer(*args):
        texts.append(args[2])
        return QMessageBox.StandardButton.Yes

    monkeypatch.setattr(QMessageBox, "question", answer)
    return texts


@pytest.fixture
def server():
    from portolan_registry_qgis.qgis_io.tileserver import TileServer

    tiles = TileServer()
    yield tiles
    tiles.stop()
