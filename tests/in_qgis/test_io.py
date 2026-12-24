from __future__ import annotations

import gc
import math
import os
import random
import shutil
import sys
import threading
import time
import urllib.parse
import urllib.request
from dataclasses import replace
from http.server import BaseHTTPRequestHandler
from pathlib import Path

import pytest
from osgeo import gdal, ogr, osr
from qgis.core import (
    QgsApplication,
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsCsException,
    QgsGeometry,
    QgsMapRendererParallelJob,
    QgsMapSettings,
    QgsPointXY,
    QgsProject,
    QgsRasterLayer,
    QgsRectangle,
    QgsTask,
    QgsVectorLayer,
    QgsWkbTypes,
)
from qgis.PyQt.QtCore import QDate, QMetaType, QSize, QThread, QVariant, qInstallMessageHandler
from qgis.PyQt.QtGui import QColor, QImage

from portolan_registry_qgis.core import parquet_query
from portolan_registry_qgis.core.dates import DateRange
from portolan_registry_qgis.core.download import (
    WALK_WORKERS,
    Plan,
    PlannedFile,
    Walk,
    local_path,
    plan,
)
from portolan_registry_qgis.core.geoparquet import LAYER
from portolan_registry_qgis.core.loadable import has_item_files, only_items
from portolan_registry_qgis.core.mirror import latest_period, mirror_href
from portolan_registry_qgis.core.multihash import file_matches
from portolan_registry_qgis.core.query import Query
from portolan_registry_qgis.core.scope import Everything, Wanted
from portolan_registry_qgis.core.stac import Asset, read_document, with_schemes
from portolan_registry_qgis.core.style import DEFAULT_STYLE_NAME, archive_urls
from portolan_registry_qgis.core.tile_service import ServedTiles
from portolan_registry_qgis.qgis_io import crs, downloader, layers, mosaic, network, parquet_layer
from portolan_registry_qgis.qgis_io import items as items_module
from portolan_registry_qgis.qgis_io import tileserver as tileserver_module
from portolan_registry_qgis.qgis_io.canvas import too_coarse, view_pixel
from portolan_registry_qgis.qgis_io.crs import crs_of
from portolan_registry_qgis.qgis_io.downloader import DownloadJob, DownloadReport, target_path
from portolan_registry_qgis.qgis_io.items import find_items
from portolan_registry_qgis.qgis_io.network import (
    NetworkError,
    QtExecutor,
    RemoteRange,
    fetch_bytes,
    fetch_json,
    fetch_range,
    range_fetcher,
    run_task,
)
from portolan_registry_qgis.qgis_io.tileserver import (
    Archive,
    PmtilesError,
    TileServer,
    TileService,
    open_archive,
    read_tile,
)
from tests.loopback import base_url, serve
from tests.tiles import EAST_AREA, TRIANGLE, WEST_VIEW

from .conftest import wait_for, write_tile_service


@pytest.fixture
def collection(catalog):
    href = f"{catalog['base']}/points/collection.json"
    return read_document(fetch_json(href), href)


@pytest.fixture
def server():
    tiles = TileServer()
    yield tiles
    tiles.stop()


def test_fetch_json_and_errors(catalog):
    document = fetch_json(catalog["url"])
    assert isinstance(document, dict)
    assert document["id"] == "test"
    with pytest.raises(NetworkError):
        fetch_bytes(f"{catalog['base']}/nothing-here.json")
    with pytest.raises(ValueError, match="did not return JSON"):
        fetch_json(f"{catalog['base']}/points.pmtiles")


def test_run_task_reports_on_main_thread(catalog):
    results = []
    run_task("fetch", lambda _task: fetch_json(catalog["url"]), lambda r, e: results.append((r, e)))
    wait_for(lambda: results)
    document = results[0][0]
    assert isinstance(document, dict)
    assert document["id"] == "test"
    assert results[0][1] is None

    failures = []
    run_task(
        "fail",
        lambda _task: fetch_bytes(f"{catalog['base']}/x"),
        lambda r, e: failures.append((r, e)),
    )
    wait_for(lambda: failures)
    assert failures[0][0] is None
    assert isinstance(failures[0][1], NetworkError)


def test_run_task_keeps_an_empty_result():
    results: list[object] = []
    run_task("empty", lambda _task: [], lambda result, _error: results.append(result))
    wait_for(lambda: results)
    assert results == [[]]


def test_a_cancelled_task_with_a_false_result_is_cancelled():
    """A checksum test returns False on a cancel, which must not look like a mismatch."""
    ends: list[tuple[object, str]] = []
    started = threading.Event()

    def compare(task):
        started.set()
        while not task.isCanceled():
            time.sleep(0.01)
        return False

    task = run_task("compare", compare, lambda result, error: ends.append((result, str(error))))
    wait_for(started.is_set)
    task.cancel()
    wait_for(lambda: ends)
    assert ends == [(None, "Cancelled")]


def test_run_task_logs_an_error_in_its_callback(catalog, monkeypatch):
    # QGIS drops an exception in a task's finished handler. The failure goes
    # to the message log instead, so it does not pass in silence. QGIS 4
    # emits no messageReceived signal without a GUI, so the test reads the
    # report itself.
    logged: list[str] = []
    monkeypatch.setattr(network, "report_failure", logged.append)

    def broken(_result, _error):
        msg = "broken on purpose"
        raise ValueError(msg)

    run_task("broken", lambda _task: 1, broken)
    wait_for(lambda: logged)
    assert "broken failed after the task ended" in logged[0]
    assert "ValueError: broken on purpose" in logged[0]


def test_a_task_starts_before_run_task_returns():
    # QGIS can drop a task that is still in the queue when the event loop runs.
    pool = QgsApplication.taskManager().threadPool()
    wait_for(lambda: pool.activeThreadCount() == 0)
    queued = []
    done = []
    for _index in range(50):
        task = run_task("quick", lambda _task: 1, lambda r, _e: done.append(r))
        queued.append(task.status() == QgsTask.TaskStatus.Queued)
        wait_for(lambda: len(done) == len(queued))
    assert not any(queued)


def test_tasks_above_the_thread_count_wait_outside_the_qgis_queue():
    manager = QgsApplication.taskManager()
    count = manager.threadPool().maxThreadCount() + 3
    wait_for(lambda: manager.threadPool().activeThreadCount() == 0)
    release = threading.Event()
    done = []

    def work(_task):
        return release.wait(20)

    def ended(index):
        return lambda result, error: done.append((index, result, error))

    tasks = [run_task("wait", work, ended(index)) for index in range(count)]
    try:
        assert not any(t.status() == QgsTask.TaskStatus.Queued for t in manager.activeTasks())
        # A cancel ends a pending task before a thread is free.
        tasks[-1].cancel()
        assert [(index, result) for index, result, _error in done] == [(count - 1, None)]
        assert str(done[0][2]) == "Cancelled"
    finally:
        release.set()
    wait_for(lambda: len(done) == count)
    assert sorted(index for index, _result, _error in done) == list(range(count))
    assert all(result is True for _index, result, _error in done[1:])


def test_archive_header_and_tiles(catalog):
    archive = open_archive(f"{catalog['base']}/points.pmtiles")
    assert archive.min_zoom == 0
    assert archive.max_zoom == 8
    assert archive.vector_layers == ("points",)
    assert archive.bounds is not None
    west, south, _east, _north = archive.bounds
    assert 10.9 < west < 11.1
    assert 43.9 < south < 44.1
    tile = read_tile(archive, 0, 0, 0)
    assert tile
    assert not tile.startswith(b"\x1f\x8b")
    assert read_tile(archive, 8, 0, 0) is None


def test_archive_errors(catalog):
    with pytest.raises(PmtilesError, match="Not a PMTiles"):
        open_archive(f"{catalog['base']}/catalog.json")
    with pytest.raises(NetworkError):
        open_archive(f"{catalog['base']}/gone.pmtiles")


def test_archive_from_a_local_path(catalog):
    archive = open_archive(str(catalog["root"] / "points.pmtiles"))
    assert archive.vector_layers == ("points",)
    assert read_tile(archive, 0, 0, 0)


def test_fetch_range(catalog):
    url = f"{catalog['base']}/catalog.json"
    whole = (catalog["root"] / "catalog.json").read_bytes()
    assert fetch_range(url, 5, 10) == whole[5:15]
    assert range_fetcher(url)(0, 7) == whole[:7]
    local = range_fetcher(str(catalog["root"] / "catalog.json"))
    assert local(5, 10) == whole[5:15]
    as_url = range_fetcher((catalog["root"] / "catalog.json").as_uri())
    assert as_url(5, 10) == whole[5:15]


def test_tile_server_answers(catalog, server):
    archive = open_archive(f"{catalog['base']}/points.pmtiles")
    template = server.register(archive)
    assert server.register(archive) == template
    tile_url = template.replace("{z}/{x}/{y}", "0/0/0")
    with urllib.request.urlopen(tile_url) as response:
        assert response.status == 200
        assert response.read() == read_tile(archive, 0, 0, 0)
    with urllib.request.urlopen(template.replace("{z}/{x}/{y}", "8/0/0")) as response:
        assert response.status == 204
    for bad in ("nope/0/0/0.pbf", template.split("/")[3] + "/a/b/c.pbf", "x"):
        with pytest.raises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(f"http://127.0.0.1:{template.split(':')[2].split('/')[0]}/{bad}")
        assert error.value.code == 404
    assert server.serves(template.replace("{z}", "1"))
    # QGIS 4 percent-encodes the url parameter in layer.source().
    assert server.serves("type=xyz&url=" + urllib.parse.quote(template, safe=""))
    assert not server.serves("http://127.0.0.1:1/x/1/1/1.pbf")
    server.stop()
    assert not server.serves(template)


def test_range_fetcher_reads_any_http_scheme(catalog):
    url = f"{catalog['base']}/catalog.json".replace("http://", "HTTP://", 1)
    assert isinstance(range_fetcher(url), RemoteRange)


def _render(layer, extent):
    settings = QgsMapSettings()
    settings.setLayers([layer])
    settings.setDestinationCrs(QgsCoordinateReferenceSystem("EPSG:3857"))
    settings.setOutputSize(QSize(256, 256))
    settings.setBackgroundColor(QColor(255, 255, 255))
    settings.setExtent(extent)
    job = QgsMapRendererParallelJob(settings)
    job.start()
    job.waitForFinished()
    return job.renderedImage()


def _pixels(image: QImage, channel: str) -> int:
    """Count the sampled pixels that show pure ``channel``: red, green, or blue."""
    count = 0
    for x in range(0, image.width(), 2):
        for y in range(0, image.height(), 2):
            color = image.pixelColor(x, y)
            levels = {"red": color.red(), "green": color.green(), "blue": color.blue()}
            if levels.pop(channel) > 200 and max(levels.values()) < 80:
                count += 1
    return count


# Web Mercator extent around the points near Bologna.
BOLOGNA = QgsRectangle(1_200_000, 5_440_000, 1_500_000, 5_640_000)


def _style_colors(layer) -> set[str]:
    """Return the fill colors of the layer's current renderer, alpha included.

    Stroke colors stay out. The converter and QGIS share a default gray stroke.
    """
    colors = set()
    for style in layer.renderer().styles():
        symbol = style.symbol()
        if symbol is None:
            continue
        for index in range(symbol.symbolLayerCount()):
            color = symbol.symbolLayer(index).color()
            if color.isValid() and color.alpha() > 0:
                colors.add(color.name(QColor.NameFormat.HexArgb))
    return colors


@pytest.fixture
def remote_tiles():
    """Serve tiles on a second loopback server, as the tile service serves them."""
    tiles = TileServer()
    yield tiles
    tiles.stop()


def test_tiles_come_from_the_tile_service(catalog, collection, remote_tiles):
    (url,) = archive_urls(collection)
    template = remote_tiles.register(open_archive(url))
    service = TileService(write_tile_service(catalog["root"], catalog["base"], url, template))
    local = TileServer(service)
    try:
        prepared = layers.prepare_pmtiles(collection, [url], fetch_bytes, service)
        (part,) = prepared.parts
        assert isinstance(part.archive, ServedTiles)
        assert part.archive.tiles == template
        built, _ = layers.build_pmtiles(local, prepared, QImage.fromData)
        (layer,) = built
        assert layer.isValid()
        assert template in urllib.parse.unquote(layer.source())
        assert layer.customProperty(layers.PMTILES_PROPERTY) == url
        # The local server serves nothing, but a reconnect leaves the layer alone.
        assert local.serves(layer.source())
        # The catalog styles draw the service tiles as they draw the archive.
        assert layer.styleManager().currentStyle() == "style-red"
        assert _pixels(_render(layer, BOLOGNA), "red") > 0
    finally:
        local.stop()


@pytest.mark.parametrize(
    "tilejson",
    [
        pytest.param({"portolan:source": "https://other.test/a.pmtiles"}, id="other-archive"),
        pytest.param({"vector_layers": []}, id="raster"),
    ],
)
def test_a_tileset_the_plugin_cannot_use_reads_the_archive(catalog, collection, tilejson):
    (url,) = archive_urls(collection)
    root = write_tile_service(
        catalog["root"], catalog["base"], url, "https://tiles.test/{z}/{x}/{y}.mvt", **tilejson
    )
    source = layers.tile_source(url, fetch_bytes, TileService(root))
    assert isinstance(source, Archive)


def test_an_archive_the_service_lacks_reads_the_archive(catalog, collection, monkeypatch):
    (url,) = archive_urls(collection)
    root = write_tile_service(catalog["root"], catalog["base"], "https://x.test/a.pmtiles", "t")
    assert isinstance(layers.tile_source(url, fetch_bytes, TileService(root)), Archive)
    # A service that does not answer gives the archive too, and the log says why.
    logged: list[str] = []
    monkeypatch.setattr(tileserver_module, "log", logged.append)
    gone = TileService(f"{catalog['base']}/no-service")
    assert isinstance(layers.tile_source(url, fetch_bytes, gone), Archive)
    assert any("/no-service/lookup/" in entry for entry in logged)
    # The service reads each shard once in a session.
    logged.clear()
    assert isinstance(layers.tile_source(url, fetch_bytes, gone), Archive)
    assert logged == []


def test_tiles_carry_every_style_as_a_named_style(catalog, collection, server):
    urls = archive_urls(collection)
    assert urls == [f"{catalog['base']}/points.pmtiles"]
    prepared = layers.prepare_pmtiles(collection, urls, fetch_bytes)
    assert prepared.warnings == []
    built, _ = layers.build_pmtiles(server, prepared, QImage.fromData)
    (layer,) = built
    assert layer.isValid()
    assert layer.name() == "Point tiles"
    assert layer.customProperty(layers.PMTILES_PROPERTY).endswith("/points.pmtiles")
    manager = layer.styleManager()
    assert sorted(manager.styles()) == sorted([DEFAULT_STYLE_NAME, "style-red", "style-blue"])
    # The default style is current, and each named style draws its own color.
    assert manager.currentStyle() == "style-red"
    image = _render(layer, BOLOGNA)
    assert _pixels(image, "red") > 0
    assert _pixels(image, "blue") == 0
    manager.setCurrentStyle("style-blue")
    image = _render(layer, BOLOGNA)
    assert _pixels(image, "blue") > 0
    assert _pixels(image, "red") == 0
    # QGIS colors a new vector tile layer from a random palette, which can
    # land on a red. So the default style must share no color with any
    # catalog style, alpha included, rather than draw no red pixels.
    catalog_colors = set()
    for name in ("style-red", "style-blue"):
        manager.setCurrentStyle(name)
        catalog_colors |= _style_colors(layer)
    assert {"#ffff0000", "#ff0000ff"} <= catalog_colors
    manager.setCurrentStyle(DEFAULT_STYLE_NAME)
    default_colors = _style_colors(layer)
    assert default_colors
    assert default_colors.isdisjoint(catalog_colors)
    manager.setCurrentStyle("style-red")
    assert _pixels(_render(layer, BOLOGNA), "red") > 0


def test_tiles_without_styles_use_the_qgis_style(catalog, collection, server):
    bare = replace(collection, assets=collection.data_assets)
    urls = archive_urls(bare)
    prepared = layers.prepare_pmtiles(bare, urls, fetch_bytes)
    assert prepared.warnings == []
    built, _ = layers.build_pmtiles(server, prepared, QImage.fromData)
    (layer,) = built
    assert layer.styleManager().styles() == [DEFAULT_STYLE_NAME]


def test_tiles_report_the_archive_extent(catalog, server):
    """The layer extent is the archive bounds, not the Web Mercator world."""
    archive = open_archive(f"{catalog['base']}/points.pmtiles")
    layer = layers.vector_tile_layer(server, archive, "points")
    world = layer.dataProvider().extent()
    extent = layer.extent()
    assert extent.width() < world.width() / 100
    to_degrees = QgsCoordinateTransform(
        layer.crs(), QgsCoordinateReferenceSystem("EPSG:4326"), QgsProject.instance()
    )
    degrees = to_degrees.transformBoundingBox(extent)
    assert archive.bounds is not None
    west, south, east, north = archive.bounds
    assert degrees.xMinimum() == pytest.approx(west, abs=1e-6)
    assert degrees.yMinimum() == pytest.approx(south, abs=1e-6)
    assert degrees.xMaximum() == pytest.approx(east, abs=1e-6)
    assert degrees.yMaximum() == pytest.approx(north, abs=1e-6)
    # A new data source resets the extent to the world. The plugin applies
    # the bounds again when it reopens the layer of a saved project.
    layer.setDataSource(layer.source(), layer.name(), layer.providerType())
    assert layer.extent() == world
    layers.apply_bounds(layer, archive)
    assert layer.extent() == extent
    # An archive without bounds keeps the world extent.
    layers.apply_bounds(layer, replace(archive, bounds=None))
    assert layer.extent() == extent
    bare = layers.vector_tile_layer(server, replace(archive, bounds=None), "points")
    assert bare.extent() == world


def test_unreadable_style_is_skipped_with_a_warning(collection, server):
    red, blue = collection.styles
    broken = replace(red, href=red.href.replace("red", "gone"))
    others = [a for a in collection.assets if a.key != red.key]
    document = replace(collection, assets=(broken, *others))
    urls = archive_urls(document)
    prepared = layers.prepare_pmtiles(document, urls, fetch_bytes)
    assert "Could not read the style" in prepared.warnings[0]
    built, _ = layers.build_pmtiles(server, prepared, QImage.fromData)
    assert built[0].styleManager().currentStyle() == blue.key


def test_styles_follow_the_picked_archive(catalog, collection, server):
    # Both styles read points.pmtiles, so neither one may replace the archive
    # the user picked or show in its style list.
    other = f"{catalog['base']}/other.pmtiles"
    prepared = layers.prepare_pmtiles(collection, [other], fetch_bytes)
    (part,) = prepared.parts
    assert part.archive.url == other
    assert part.title == "Test points"
    assert part.styles == []
    assert prepared.warnings == [f"No style in Test points draws {other}."]


def test_asset_layers(catalog, collection):
    by_key = {asset.key: asset for asset in collection.assets}
    assert layers.asset_layer(by_key["geojson"]).isValid()
    raster = layers.asset_layer(by_key["relief"])
    assert raster.isValid()
    assert raster.providerType() == "gdal"
    for key in ("style-red", "data"):
        with pytest.raises(layers.LayerError, match="no format"):
            layers.asset_layer(by_key[key])


def test_asset_layers_read_only_the_asset(catalog, collection):
    # A plain /vsicurl/ path makes GDAL list the parent directory and probe
    # side-car files. The asset's own URL is the only one GDAL may request.
    # A fresh query string keeps QGIS and GDAL from reusing an earlier open,
    # and checks that the query reaches the server intact.
    by_key = {asset.key: asset for asset in collection.assets}
    for key in ("relief", "geojson"):
        asset = replace(by_key[key], href=f"{by_key[key].href}?probe={key}&x=%2F")
        gdal.VSICurlClearCache()
        catalog["requests"].clear()
        layer = layers.asset_layer(asset, f"{key} alone")
        assert layer.isValid()
        parts = urllib.parse.urlsplit(asset.href)
        assert {path for _method, path in catalog["requests"]} == {f"{parts.path}?{parts.query}"}
        assert layer.source().startswith("/vsicurl?empty_dir=yes&url=")


@pytest.fixture
def tif_only():
    # A QGIS 3.40 session set CPL_VSIL_CURL_ALLOWED_EXTENSIONS to TIF. GDAL
    # then refused every /vsicurl?empty_dir=yes path, so no COG opened.
    gdal.SetConfigOption("CPL_VSIL_CURL_ALLOWED_EXTENSIONS", "TIF")
    gdal.VSICurlClearCache()
    yield
    gdal.SetConfigOption("CPL_VSIL_CURL_ALLOWED_EXTENSIONS", None)
    gdal.VSICurlClearCache()


@pytest.mark.usefixtures("tif_only")
def test_a_tif_only_setting_still_opens_cogs(catalog, collection, tiles):
    by_key = {asset.key: asset for asset in collection.assets}
    raster = layers.asset_layer(by_key["relief"])
    assert raster.isValid()
    assert raster.source() == f"/vsicurl/{by_key['relief'].href}"
    shares: list[float] = []
    path = mosaic.write_vrt([_tile(catalog, "a"), _tile(catalog, "b")], progress=shares.append)
    assert path.exists()
    assert shares[-1] == 1.0
    parquet_layer.discard_path(path)


@pytest.mark.usefixtures("tif_only")
def test_a_tif_only_setting_explains_a_blocked_file(catalog, collection):
    by_key = {asset.key: asset for asset in collection.assets}
    with pytest.raises(layers.LayerError) as failure:
        layers.asset_layer(by_key["geojson"])
    message = str(failure.value)
    assert "CPL_VSIL_CURL_ALLOWED_EXTENSIONS is 'TIF'" in message
    assert "so GDAL reads no geojson file over HTTP" in message
    assert "Settings > Options" in message


def _parquet_url(catalog):
    return f"{catalog['base']}/points.parquet"


def _load(url, extent=None, extent_crs=None):
    context = QgsProject.instance().transformContext()
    planned = parquet_layer.plan(url, context, parquet_layer.Limits(extent, extent_crs))
    prepared = parquet_layer.prepare(planned)
    return planned, prepared


def test_planner_plans_in_a_task(catalog):
    results = []
    read = parquet_layer.planner(_parquet_url(catalog), parquet_layer.Limits())
    run_task("plan", read, lambda r, e: results.append((r, e)))
    wait_for(lambda: results)
    planned, error = results[0]
    assert error is None
    assert isinstance(planned, parquet_layer.Planned)
    assert planned.estimate == 200


def test_is_interrupt():
    duckdb = pytest.importorskip("duckdb")
    assert parquet_layer.is_interrupt(duckdb.InterruptException("stop"))
    assert not parquet_layer.is_interrupt(ValueError("other"))
    assert not parquet_layer.is_interrupt(None)


def test_start_vrt_reports_the_path_or_the_error(catalog):
    results = []
    mosaic.start_vrt("vrt", [_tile(catalog, "a")], None, lambda p, e: results.append((p, e)))
    mosaic.start_vrt("none", [], None, lambda p, e: results.append((p, e)))
    wait_for(lambda: len(results) == 2)
    by_error = {error is None: (path, error) for path, error in results}
    path, _ = by_error[True]
    assert path is not None
    assert path.exists()
    parquet_layer.discard_path(path)
    path, error = by_error[False]
    assert path is None
    assert isinstance(error, layers.LayerError)


def test_parquet_layer_whole_file(catalog):
    planned, prepared = _load(_parquet_url(catalog))
    assert planned.estimate == 200
    assert prepared.written.features == 200
    assert prepared.path.parent.parent == parquet_layer.scratch_folder()
    layer, refused = parquet_layer.build(prepared, "points")
    assert refused == 0
    assert layer.isValid()
    assert layer.providerType() == "ogr"
    assert layer.featureCount() == 200
    assert QgsWkbTypes.displayString(layer.wkbType()) == "Point"
    assert layer.crs().isGeographic()
    names = [f.name() for f in layer.fields()]
    assert names == ["fid", "id", "name", "score", "day", "seen"]
    first = next(layer.getFeatures())
    assert first["name"] == "p0"
    assert first.geometry().asPoint().x() == pytest.approx(11.0)
    assert layer.customProperty(parquet_layer.SOURCE_PROPERTY) == _parquet_url(catalog)


def test_parquet_dates_load(catalog):
    """Regression: a DATE or TIMESTAMP column used to load no features at all."""
    _, prepared = _load(_parquet_url(catalog))
    layer, _ = parquet_layer.build(prepared, "points")
    fields = layer.fields()
    assert fields.field("day").type() in (QVariant.Date, QMetaType.Type.QDate)
    assert fields.field("seen").type() in (QVariant.DateTime, QMetaType.Type.QDateTime)
    feature = next(layer.getFeatures())
    assert feature["day"] == QDate(2026, 1, 1)
    # The column holds a TIMESTAMP without a zone, so the wall-clock time survives.
    assert feature["seen"].toString("yyyy-MM-dd HH:mm") == "2026-01-01 03:00"


@pytest.mark.parametrize("file_crs", ["EPSG:4326", "EPSG:4674", "EPSG:25832", "EPSG:31983"])
@pytest.mark.parametrize("size", [(9e7, 7e7), (2.4e7, 1.2e7), (2.05e7, 1.15e7)])
def test_a_map_of_the_world_keeps_every_longitude(file_crs, size):
    """An empty project shows more than the world, which has no box in most CRSs."""
    context = QgsProject.instance().transformContext()
    mercator = QgsCoordinateReferenceSystem("EPSG:3857")
    crs = QgsCoordinateReferenceSystem(file_crs)
    world = QgsRectangle(-size[0], -size[1], *size)
    box = parquet_layer.file_bbox(world, mercator, crs, context)
    if crs.isGeographic():
        assert box is not None
        assert (box[0], box[2]) == (-180, 180)
        assert box[3] > 70
    else:
        assert box is None
    # A normal view keeps its box.
    small = QgsRectangle(-5_000_000, -2_600_000, -4_900_000, -2_500_000)
    box = parquet_layer.file_bbox(small, mercator, crs, context)
    assert box is not None
    assert box[0] < box[2]


def _file_bbox(rect, map_crs, file_crs):
    return parquet_layer.file_bbox(
        QgsRectangle(*rect),
        QgsCoordinateReferenceSystem(map_crs),
        QgsCoordinateReferenceSystem(file_crs),
        QgsProject.instance().transformContext(),
    )


def test_a_map_of_a_pole_keeps_its_box():
    view = (-3e6, -3e6, 3e6, 3e6)
    assert _file_bbox(view, "EPSG:3031", "EPSG:3031") == view
    box = _file_bbox(view, "EPSG:3031", "EPSG:4326")
    assert box is not None
    assert box[:3] == (-180, -90, 180)
    assert -70 < box[3] < -40


MAPS = {
    "EPSG:3857": (2.0e7, 1.9e7),
    "EPSG:4326": (180, 90),
    "ESRI:54030": (1.7e7, 8.6e6),
    "EPSG:3832": (1.9e7, 1.5e7),
    "EPSG:3576": (4e6, 4e6),
    "EPSG:3031": (4e6, 4e6),
    "EPSG:3338": (2e6, 2e6),
    "EPSG:3035": (6e6, 5e6),
}
FILES = ("EPSG:4326", "EPSG:3857", "EPSG:6933", "EPSG:3832", "ESRI:54009", "EPSG:3031", "EPSG:3995")


def _strays(rect, map_crs, file_crs, rng):
    """Return the points on the map ``rect`` that lie outside its box in ``file_crs``."""
    box = _file_bbox(rect, map_crs, file_crs)
    if box is None:
        return []
    project = QgsProject.instance()
    shown, stored = (QgsCoordinateReferenceSystem(name) for name in (map_crs, file_crs))
    globe = QgsCoordinateReferenceSystem("EPSG:4326")
    to_globe = QgsCoordinateTransform(shown, globe, project)
    to_file = QgsCoordinateTransform(globe, stored, project)
    # The box follows a grid of points, so a curved edge can pass it by a little.
    slack = 0.005 * max(box[2] - box[0], box[3] - box[1])
    room = QgsRectangle(*box).buffered(slack)
    strays = []
    for _point in range(150):
        point = QgsPointXY(rng.uniform(rect[0], rect[2]), rng.uniform(rect[1], rect[3]))
        try:
            place = to_globe.transform(point)
            back = to_globe.transform(place, QgsCoordinateTransform.ReverseTransform)
            at = to_file.transform(place)
        except QgsCsException:
            continue
        # A map repeats the world, or shows empty space around it. Features lie in neither.
        on_globe = back.distance(point) < 1e-6 * (rect[2] - rect[0])
        on_globe = on_globe and not (map_crs == "EPSG:4326" and abs(point.x()) > 180)
        if on_globe and math.isfinite(at.x()) and math.isfinite(at.y()) and not room.contains(at):
            strays.append((place.toString(3), at.toString(3), box))
    return strays


@pytest.mark.parametrize("file_crs", FILES)
@pytest.mark.parametrize("map_crs", MAPS)
def test_every_point_on_the_map_lies_in_its_box(map_crs, file_crs):
    rng = random.Random(f"{map_crs} {file_crs}")
    wide, high = MAPS[map_crs]
    for _round in range(12):
        width = wide * 10 ** rng.uniform(-2, 0.3)
        x, y = rng.uniform(-wide, wide), rng.uniform(-high, high)
        rect = (x - width / 2, y - width / 4, x + width / 2, y + width / 4)
        assert not _strays(rect, map_crs, file_crs, rng), rect


@pytest.mark.parametrize("file_crs", FILES)
def test_every_point_of_an_area_in_degrees_lies_in_its_box(file_crs):
    rng = random.Random(file_crs)
    for west, east in ((-180, 180), (0, 40), (-180, 0), (170, 180)):
        for south, north in ((-90, 90), (0, 60), (60, 90), (-90, -60), (-89, 89)):
            rect = (west, south, east, north)
            assert not _strays(rect, "EPSG:4326", file_crs, rng), rect


def test_an_area_around_the_world_keeps_its_latitudes():
    box = _file_bbox((-180, 0, 180, 60), "EPSG:4326", "EPSG:3857")
    assert box == pytest.approx((-20_037_508, 0, 20_037_508, 8_399_738), abs=10)


def test_an_area_in_degrees_up_to_a_pole_keeps_its_longitudes():
    for west, south in ((0, 60), (10, 60), (0, 0), (0, -60)):
        for file_crs in ("EPSG:3857", "EPSG:3395"):
            box = _file_bbox((west, south, 40, 90), "EPSG:4326", file_crs)
            assert box is None or (box[0], box[2]) == pytest.approx(
                (west * 111_319.49, 4_452_779.6), abs=10
            )


@pytest.mark.parametrize("file_crs", ["EPSG:25832", "EPSG:32633", "EPSG:3067"])
def test_a_map_in_degrees_up_to_a_pole_clips_a_national_file(file_crs):
    to_pole = _file_bbox((-20, 45, 60, 90), "EPSG:4326", file_crs)
    below = _file_bbox((-20, 45, 60, 89), "EPSG:4326", file_crs)
    assert to_pole is not None
    assert below is not None
    assert to_pole[0] <= below[0] < below[2] <= to_pole[2]


def test_a_map_of_the_world_keeps_the_units_of_a_file_in_grads():
    """50 degrees are 55.6 grads in EPSG:4807."""
    box = _file_bbox((-180, 0, 180, 50), "EPSG:4326", "EPSG:4807")
    assert box is None or box[3] > 55


def test_a_map_in_degrees_with_space_past_a_pole_keeps_its_box():
    for map_crs in ("EPSG:4326", "EPSG:4269", "OGC:CRS84"):
        for file_crs in ("EPSG:3978", "EPSG:3857"):
            box = _file_bbox((-140, 45, -50, 95), map_crs, file_crs)
            assert box is not None
            assert box == _file_bbox((-140, 45, -50, 90), map_crs, file_crs)
    mercator = _file_bbox((-140, 45, -50, 95), "EPSG:4326", "EPSG:3857")
    assert mercator is not None
    assert (mercator[0], mercator[2]) == pytest.approx((-15_584_728.7, -5_565_974.5), abs=10)


class _LostCrs:
    """A transform to OGC:CRS84 that is not valid until something clears the cache of QGIS."""

    cleared = 0
    recovers = True

    def __new__(cls, *args):
        fails = cls.cleared == 0 or not cls.recovers
        broken = fails and args[1].authid() == "OGC:CRS84"
        none = QgsCoordinateReferenceSystem()
        return (
            QgsCoordinateTransform(none, none, args[2]) if broken else QgsCoordinateTransform(*args)
        )

    @classmethod
    def invalidateCache(cls):
        cls.cleared += 1


@pytest.mark.parametrize("recovers", [True, False])
def test_a_transform_that_is_not_valid_never_passes_for_a_result(monkeypatch, recovers):
    monkeypatch.setattr(crs, "QgsCoordinateTransform", _LostCrs)
    monkeypatch.setattr(_LostCrs, "cleared", 0)
    monkeypatch.setattr(_LostCrs, "recovers", recovers)
    mercator = (1_235_089.75, 5_465_442.18, 1_258_466.84, 5_621_521.49)
    if recovers:
        assert _file_bbox(mercator, "EPSG:3857", "OGC:CRS84") == pytest.approx(
            (11.095, 44.0, 11.305, 45.0), abs=1e-3
        )
        return
    with pytest.raises(ValueError, match="Cannot transform the area"):
        parquet_layer.file_bbox(
            QgsRectangle(*mercator),
            QgsCoordinateReferenceSystem("EPSG:3857"),
            QgsCoordinateReferenceSystem("OGC:CRS84"),
            QgsProject.instance().transformContext(),
        )
    with pytest.raises(ValueError, match="Cannot transform the area"):
        parquet_layer.file_area(
            "POLYGON((0 0, 1 0, 1 1, 0 0))",
            QgsCoordinateReferenceSystem("OGC:CRS84"),
            QgsProject.instance().transformContext(),
        )


def test_no_notice_when_an_sql_query_takes_no_area():
    limits = parquet_layer.Limits(
        QgsRectangle(0, 0, 1, 1), QgsCoordinateReferenceSystem("EPSG:4326")
    )
    written = parquet_query.Written(3, "Point", 0)
    whole = parquet_layer.Prepared("p", Path("p"), written)
    assert "ignores it" in str(parquet_layer.whole_file_notice(limits, whole, "p"))
    queried = replace(whole, query=Query(sql="SELECT 1"))
    assert parquet_layer.whole_file_notice(limits, queried, "p") is None


def test_a_map_of_a_pole_keeps_its_box_in_another_polar_file():
    near = (-250_000, -250_000, 250_000, 250_000)
    box = _file_bbox(near, "EPSG:3413", "EPSG:3995")
    assert box == pytest.approx((-354_600, -354_600, 354_600, 354_600), rel=0.01)
    # The pole is a line in a cylindrical projection, so no box there holds the map.
    assert _file_bbox(near, "EPSG:3413", "EPSG:6933") is None


def test_a_map_of_a_city_never_reads_the_whole_world():
    for file_crs in FILES[:5]:
        box = _file_bbox((1.24e6, 5.53e6, 1.28e6, 5.56e6), "EPSG:3857", file_crs)
        assert box is not None
        limit = 1 if file_crs == "EPSG:4326" else 100_000
        assert box[2] - box[0] < limit


def test_a_map_without_a_crs_uses_the_units_of_the_file():
    view = (500_000, 4_900_000, 510_000, 4_910_000)
    assert _file_bbox(view, "", "EPSG:32632") == view


def test_a_small_map_across_180_degrees_keeps_its_box():
    fiji = _file_bbox((19_900_000, -2_000_000, 20_200_000, -1_800_000), "EPSG:3857", "EPSG:3460")
    assert fiji is not None
    assert fiji[2] - fiji[0] < 1_000_000


def test_a_map_in_degrees_that_passes_180_keeps_its_box():
    # QGIS draws nothing past 180 degrees in a project in EPSG:4326.
    fiji = _file_bbox((176, -20, 182, -15), "EPSG:4326", "EPSG:3460")
    assert fiji == pytest.approx(_file_bbox((176, -20, 180, -15), "EPSG:4326", "EPSG:3460"))
    assert fiji[2] - fiji[0] < 1_000_000


def test_a_map_across_180_degrees_keeps_every_longitude_of_a_geographic_file():
    pacific = _file_bbox((1.1e7, -3e6, 2.9e7, 3e6), "EPSG:3857", "EPSG:4326")
    assert pacific is not None
    assert (pacific[0], pacific[2]) == (-180, 180)
    assert -30 < pacific[1] < -20


def test_a_map_across_180_degrees_keeps_every_longitude_of_a_world_projection():
    pacific = _file_bbox((1.1e7, -3e6, 2.9e7, 3e6), "EPSG:3857", "EPSG:6933")
    assert pacific is not None
    # The EPSG:6933 x of 180 degrees.
    assert (pacific[0], pacific[2]) == pytest.approx((-17_367_530, 17_367_530), abs=10)
    assert pacific[3] - pacific[1] < 7e6


def test_a_map_across_another_seam_reads_the_whole_file():
    # EPSG:3832 ends at 30 degrees west.
    atlantic = (-6e6, -3e6, 4e6, 6e6)
    assert _file_bbox(atlantic, "EPSG:3857", "EPSG:3832") is None
    pacific = _file_bbox((1.5e7, -3e6, 1.8e7, 3e6), "EPSG:3857", "EPSG:3832")
    assert pacific is not None
    assert pacific[2] - pacific[0] == pytest.approx(3e6, rel=0.01)


@pytest.mark.parametrize(
    ("map_crs", "x", "y"), [("ESRI:54030", 2.4e7, 1.3e7), ("ESRI:54009", 2.1e7, 1.05e7)]
)
def test_a_padded_map_of_the_world_reaches_both_poles(map_crs, x, y):
    assert _file_bbox((-x, -y, x, y), map_crs, "EPSG:4326") == (-180, -90, 180, 90)


def test_a_corner_across_180_degrees_keeps_every_longitude():
    alaska = _file_bbox((-1.2e6, 4e5, 1.5e6, 2.2e6), "EPSG:3338", "EPSG:4326")
    assert alaska is not None
    assert (alaska[0], alaska[2]) == (-180, 180)
    assert alaska[1] > 45


def test_a_map_that_reaches_latitude_90_keeps_its_longitudes():
    box = _file_bbox((0, 50, 40, 90), "EPSG:4326", "OGC:CRS84")
    assert box == pytest.approx((0, 50, 40, 90))


def test_a_map_that_repeats_the_world_reads_up_to_180_degrees():
    repeated = (-9e7, -1e7, 9e7, 1e7)
    box = _file_bbox(repeated, "EPSG:3857", "EPSG:3395")
    assert box is not None
    assert (box[0], box[2]) == pytest.approx((-20_037_508, 20_037_508), abs=10)
    # EPSG:3832 ends at 30 degrees west, so no box in it covers the world.
    assert _file_bbox(repeated, "EPSG:3857", "EPSG:3832") is None


def test_a_map_of_the_world_keeps_its_latitudes():
    box = _file_bbox((-2.2e7, -3e6, 2.2e7, 1.6e7), "EPSG:3857", "EPSG:6933")
    assert box == pytest.approx((-17_367_530, -3_207_839, 17_367_530, 7_244_757), abs=10)


def test_a_wide_map_outside_the_crs_of_the_file_reads_the_whole_file(monkeypatch):
    def refuse(*_args):
        msg = "no position"
        raise QgsCsException(msg)

    monkeypatch.setattr(parquet_layer, "_transformed", refuse)
    wide = (-1.336e7, -3e6, 1.336e7, 3e6)
    assert _file_bbox(wide, "EPSG:3857", "EPSG:25832") is None
    with pytest.raises(ValueError, match="Cannot transform the area"):
        _file_bbox((0, 0, 1e6, 1e6), "EPSG:3857", "EPSG:25832")


def test_parquet_layer_extent(catalog):
    mercator = QgsCoordinateReferenceSystem("EPSG:3857")
    to_mercator = QgsCoordinateTransform(
        QgsCoordinateReferenceSystem("EPSG:4326"),
        mercator,
        QgsProject.instance().transformContext(),
    )
    extent = to_mercator.transformBoundingBox(QgsRectangle(11.095, 44.0, 11.305, 45.0))
    planned, prepared = _load(_parquet_url(catalog), extent, mercator)
    assert planned.estimate == 21
    layer, _ = parquet_layer.build(prepared, "points")
    assert sorted(f["id"] for f in layer.getFeatures()) == list(range(10, 31))


def test_parquet_layer_needs_duckdb(catalog, monkeypatch):
    monkeypatch.setattr(parquet_query, "duckdb_status", lambda: (False, None))
    monkeypatch.setattr(parquet_query, "_connection", None)
    with pytest.raises(parquet_query.DuckDBMissingError, match="DuckDB is not installed"):
        parquet_layer.plan(_parquet_url(catalog), QgsProject.instance().transformContext())


def test_parquet_crs_fallback():
    from portolan_registry_qgis.core.geoparquet import plan_read

    plan = plan_read([("g", "GEOMETRY")], '{"columns": {"g": {"crs": "not a crs"}}}')
    assert parquet_layer.crs_for(plan).authid() == "EPSG:4326"
    plan = plan_read(
        [("g", "GEOMETRY")],
        '{"columns": {"g": {"crs": {"id": {"authority": "EPSG", "code": 2272}}}}}',
    )
    assert parquet_layer.crs_for(plan).authid() == "EPSG:2272"


def test_sweep_keeps_files_that_layers_read(catalog):
    project = QgsProject.instance()
    _, kept = _load(_parquet_url(catalog))
    _, shared = _load(_parquet_url(catalog))
    layer, _ = parquet_layer.build(kept, "kept")
    first, _ = parquet_layer.build(shared, "first")
    project.addMapLayers([layer, first])
    # A duplicated layer reads the same file as the original.
    second = first.clone()
    project.addMapLayer(second)
    _, unused = _load(_parquet_url(catalog))
    pending = unused.path
    parquet_layer.sweep(project)
    # A copy that is not a layer yet is still being opened. The sweep keeps it.
    assert pending.exists()
    parquet_layer.discard_path(pending)
    assert not pending.exists()
    project.removeMapLayer(first.id())
    parquet_layer.sweep(project)
    assert shared.path.exists()
    project.removeMapLayer(second.id())
    parquet_layer.sweep(project)
    assert not shared.path.exists()
    assert kept.path.exists()
    project.removeAllMapLayers()
    parquet_layer.sweep(project)
    assert not kept.path.exists()


@pytest.mark.parametrize("kind", ["copy", "mosaic"])
def test_a_layer_outside_the_project_keeps_its_file(catalog, kind):
    """A script holds the result of a Processing tool, which no project holds."""
    if kind == "copy":
        _, prepared = _load(_parquet_url(catalog))
        layer, _ = parquet_layer.build(prepared, "loose")
        path = prepared.path
    else:
        layer = mosaic.build_mosaic([_tile(catalog, "a")], "loose")
        path = Path(layer.source())
    project = QgsProject.instance()
    parquet_layer.sweep(project)
    assert path.exists()
    # The project takes the layer and gives it back.
    project.addMapLayer(layer)
    taken = project.takeMapLayer(layer)
    parquet_layer.sweep(project)
    assert path.exists()
    del layer, taken
    gc.collect()
    parquet_layer.sweep(project)
    assert not path.exists()


def test_sweep_keeps_a_copy_with_edits(catalog):
    project = QgsProject.instance()
    _, prepared = _load(_parquet_url(catalog))
    layer, _ = parquet_layer.build(prepared, "edited")
    project.addMapLayer(layer)
    list(layer.getFeatures())
    assert not parquet_layer.is_edited(prepared.path)
    assert layer.startEditing()
    assert layer.deleteFeature(next(layer.getFeatures()).id())
    assert layer.commitChanges()
    assert parquet_layer.is_edited(prepared.path)
    project.removeAllMapLayers()
    parquet_layer.sweep(project)
    assert prepared.path.exists()
    parquet_layer.discard_path(prepared.path)


def test_sweep_keeps_a_copy_that_is_being_written():
    path = parquet_layer.new_path(".gpkg")
    part = path.with_suffix(".part.gpkg")
    part.write_bytes(b"x")
    parquet_layer.sweep()
    assert part.exists()
    parquet_layer.discard_path(path)
    parquet_layer.sweep()
    assert not part.exists()


def test_sweep_covers_earlier_plugin_loads(catalog, monkeypatch):
    """A plugin reload forgets its session folder. The sweep still finds the files."""
    project = QgsProject.instance()
    _, before = _load(_parquet_url(catalog))
    project.addMapLayer(parquet_layer.build(before, "before")[0])
    monkeypatch.setattr(parquet_layer, "_session", None)
    _, after = _load(_parquet_url(catalog))
    project.addMapLayer(parquet_layer.build(after, "after")[0])
    assert before.path.parent != after.path.parent
    project.removeAllMapLayers()
    parquet_layer.sweep(project)
    assert not before.path.exists()
    assert not after.path.exists()


def test_remove_stale(tmp_path, monkeypatch):
    monkeypatch.setattr(parquet_layer, "scratch_folder", lambda **_: tmp_path)
    old = tmp_path / "session-1-old"
    old.mkdir()
    (old / "a.gpkg").write_bytes(b"x")
    # Another QGIS deleted this file during the scan. The scan skips it.
    (old / "gone.gpkg").symlink_to(tmp_path / "missing")
    recent = tmp_path / "session-1-recent"
    recent.mkdir()
    (recent / "b.gpkg").write_bytes(b"x")
    own = tmp_path / f"session-{os.getpid()}-own"
    own.mkdir()
    (own / "c.gpkg").write_bytes(b"x")
    other = tmp_path / "duckdb"
    other.mkdir()
    week_ago = (recent / "b.gpkg").stat().st_mtime - parquet_layer.STALE_SECONDS - 60
    # A copy that a crash cut off is not complete, so it holds no edits.
    (old / "cut.part.gpkg").write_bytes(b"x")
    edited = tmp_path / "session-1-edited"
    edited.mkdir()
    for name in ("edited.gpkg", "plain.gpkg", "mosaic.vrt"):
        (edited / name).write_bytes(b"x")
    parquet_layer.mark_unedited(old / "a.gpkg")
    parquet_layer.mark_unedited(edited / "plain.gpkg")
    for path in (old, own, edited):
        os.utime(path, (week_ago, week_ago))
    for path in (old / "cut.part.gpkg", *edited.iterdir()):
        if path.name != "plain.gpkg":
            os.utime(path, (week_ago, week_ago))
    parquet_layer.remove_stale()
    assert not old.exists()
    # The copy with edits stays, and the other files of its session go.
    assert [path.name for path in edited.iterdir()] == ["edited.gpkg"]
    assert recent.exists()
    # This QGIS's folder stays, however old its files are.
    assert own.exists()
    assert other.exists()


def test_discard_session_deletes_the_files_of_this_process(tmp_path, monkeypatch):
    session = tmp_path / "session-1-a"
    session.mkdir()
    (session / "copy.gpkg").touch()
    parquet_layer.mark_unedited(session / "copy.gpkg")
    monkeypatch.setattr(parquet_layer, "_session", session)
    parquet_layer.discard_session()
    assert not session.exists()
    monkeypatch.setattr(parquet_layer, "_session", None)
    parquet_layer.discard_session()


def test_remove_stale_creates_nothing(tmp_path, monkeypatch):
    missing = tmp_path / "layers"
    monkeypatch.setattr(parquet_layer, "scratch_folder", lambda **_: missing)
    parquet_layer.remove_stale()
    assert not missing.exists()


def test_needs_restore_finds_a_missing_copy(tmp_path):
    # On QGIS 3.34 the layer keeps the path of the missing copy.
    gone = tmp_path / "portolan_registry" / "layers" / "session-1-x" / ("0" * 32 + ".gpkg")
    layer = QgsVectorLayer(f"{gone}|layername=features", "gone", "ogr")
    assert not layer.isValid()
    assert not parquet_layer.needs_restore(layer)
    layer.setCustomProperty(parquet_layer.SOURCE_PROPERTY, "https://x.test/a.parquet")
    assert parquet_layer.needs_restore(layer)
    # A missing file outside the scratch folder is the user's own layer.
    other = QgsVectorLayer(str(tmp_path / "roads.gpkg"), "roads", "ogr")
    other.setCustomProperty(parquet_layer.SOURCE_PROPERTY, "https://x.test/a.parquet")
    assert not parquet_layer.needs_restore(other)


def test_restore_path(tmp_path, monkeypatch):
    monkeypatch.setattr(parquet_layer, "scratch_folder", lambda **_: tmp_path)
    assert parquet_layer.restore_path("/data/roads.gpkg") == "/data/roads.gpkg"
    session = tmp_path / "session-1-abc"
    session.mkdir()
    name = "0123456789abcdef0123456789abcdef.gpkg"
    (session / name).write_bytes(b"x")
    # A project saved with relative paths keeps a path relative to the project file.
    saved = f"../../profile/portolan_registry/layers/session-1-abc/{name}"
    assert parquet_layer.restore_path(saved) == str(session / name)
    gone = f"/home/u/portolan_registry/layers/session-2-def/{name}|layername=features"
    restored = parquet_layer.restore_path(gone)
    assert restored == f"{tmp_path / 'placeholder.gpkg'}|layername=features"
    placeholder = QgsVectorLayer(restored, "placeholder", "ogr")
    assert placeholder.isValid()
    assert placeholder.featureCount() == 0


def _download(folder, files):
    reports: list[DownloadReport] = []
    job = DownloadJob(folder, files)
    job.finished.connect(reports.append)
    job.start()
    wait_for(lambda: reports, timeout=60)
    return reports[0]


def test_download_verifies_and_resumes(catalog, collection, tmp_path):
    files = [
        PlannedFile(a.href, local_path(a.href, catalog["url"]), a.size, a.checksum)
        for a in collection.assets
    ]
    first = _download(tmp_path, files)
    assert first.failed == []
    assert len(first.downloaded) == len(files)
    assert first.verified == len(files)
    assert (tmp_path / "points" / "relief.tif").read_bytes() == (
        catalog["root"] / "points" / "relief.tif"
    ).read_bytes()
    second = _download(tmp_path, files)
    assert second.downloaded == []
    assert len(second.skipped) == len(files)


def test_download_rejects_bad_checksum_and_missing_files(catalog, tmp_path):
    url = f"{catalog['base']}/catalog.json"
    files = [
        PlannedFile(url, "catalog.json", None, "1220" + "00" * 32),
        PlannedFile(f"{catalog['base']}/missing.json", "missing.json"),
    ]
    report = _download(tmp_path, files)
    failed = dict(report.failed)
    assert sorted(failed) == ["catalog.json", "missing.json"]
    assert "do not match" in failed["catalog.json"]
    assert not (tmp_path / "catalog.json").exists()


def test_target_path_stays_inside(tmp_path):
    assert target_path(tmp_path, PlannedFile("u", "a/b.txt")) == tmp_path / "a" / "b.txt"
    with pytest.raises(ValueError, match="outside"):
        target_path(tmp_path, PlannedFile("u", "../escape.txt"))


def test_cancel_stops_the_job(catalog, tmp_path):
    files = [PlannedFile(f"{catalog['base']}/points.pmtiles", f"f{i}.pmtiles") for i in range(5)]
    reports: list[DownloadReport] = []
    job = DownloadJob(tmp_path, files)
    job.finished.connect(reports.append)
    job.start()
    job.cancel()
    wait_for(lambda: reports)
    assert reports[0].cancelled
    assert len(reports) == 1
    QgsProject.instance().clear()


def test_download_runs_files_at_the_same_time(tmp_path):
    # The server answers no file until three requests wait at the same time,
    # so a job that downloads one file after another times out.
    barrier = threading.Barrier(3, timeout=10)
    lock = threading.Lock()
    active = peak = 0

    class Gate(BaseHTTPRequestHandler):
        def do_GET(self):
            nonlocal active, peak
            with lock:
                active += 1
                peak = max(peak, active)
            try:
                barrier.wait()
            except threading.BrokenBarrierError:
                self.send_error(504)
                return
            finally:
                with lock:
                    active -= 1
            body = self.path.encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *args):
            pass

    with serve(Gate) as gate:
        base = base_url(gate)
        files = [PlannedFile(f"{base}/f{i}", f"f{i}.txt") for i in range(6)]
        report = _download(tmp_path, files)
    assert report.failed == []
    assert sorted(report.downloaded) == [f"f{i}.txt" for i in range(6)]
    assert peak == 3
    assert (tmp_path / "f4.txt").read_text() == "/f4"


def test_download_hashes_while_the_next_file_downloads(catalog, collection, tmp_path, monkeypatch):
    # The hash of the first file waits until the server sees the request for
    # the second file. A job that hashes before the next download times out.
    relief = next(a for a in collection.assets if a.key == "relief")
    # The query keeps the QGIS network cache from answering an earlier test's copy.
    second = f"{catalog['base']}/points.pmtiles?overlap"
    real = file_matches
    overlapped = []

    def slow_hash(path, checksum, cancelled=None):
        deadline = time.monotonic() + 10
        while ("GET", "/points.pmtiles?overlap") not in catalog["requests"]:
            if time.monotonic() > deadline:
                overlapped.append(False)
                return real(path, checksum, cancelled=cancelled)
            time.sleep(0.01)
        overlapped.append(True)
        return real(path, checksum, cancelled=cancelled)

    monkeypatch.setattr(downloader, "file_matches", slow_hash)
    catalog["requests"].clear()
    files = [
        PlannedFile(relief.href, "relief.tif", relief.size, relief.checksum),
        PlannedFile(second, "points.pmtiles"),
    ]
    progress = []
    reports: list[DownloadReport] = []
    job = DownloadJob(tmp_path, files)
    job.progress.connect(lambda done, total, _message: progress.append((done, total)))
    job.finished.connect(reports.append)
    job.start()
    wait_for(lambda: reports, timeout=30)
    (report,) = reports
    assert overlapped == [True]
    assert report.failed == []
    assert report.verified == 1
    assert progress[-1] == (2, 2)


def test_cancel_frees_every_slot_once(catalog, tmp_path):
    files = [PlannedFile(f"{catalog['base']}/points.pmtiles", f"f{i}.pmtiles") for i in range(9)]
    reports: list[DownloadReport] = []
    job = DownloadJob(tmp_path, files)
    job.finished.connect(reports.append)
    job.start()
    wait_for(lambda: job.downloading)
    job.cancel()
    wait_for(lambda: reports)
    # Let any late downloadError signals arrive. None may report again.
    wait_for(lambda: not job.downloading)
    for _ in range(20):
        QgsApplication.processEvents()
    assert len(reports) == 1
    assert reports[0].cancelled
    assert job.busy == 0
    assert len(reports[0].downloaded) < len(files)


def test_plan_reads_the_catalog_from_a_task(catalog):
    # The window plans inside a QgsTask, and the walk reads from its own
    # threads. Qt timers, which QGIS network requests use, only work on a
    # QThread. A plain Python thread makes Qt print a warning per thread.
    messages = []
    previous = qInstallMessageHandler(lambda _kind, _context, text: messages.append(text))
    try:
        results = []
        run_task(
            "plan",
            lambda task: plan(
                fetch_json,
                catalog["url"],
                how=Walk(cancelled=task.isCanceled, executor=QtExecutor(WALK_WORKERS)),
            ),
            lambda result, error: results.append((result, error)),
        )
        wait_for(lambda: results)
    finally:
        qInstallMessageHandler(previous)
    assert [m for m in messages if "QThread" in m] == []
    result, error = results[0]
    assert error is None
    assert isinstance(result, Plan)
    paths = [f.path for f in result.files]
    assert paths[:2] == ["catalog.json", "points/collection.json"]
    assert "points/relief.tif" in paths
    assert [url for url, _ in result.failures] == [f"{catalog['base']}/missing/collection.json"]


def test_qt_executor_runs_on_qthreads_and_reports_errors():
    executor = QtExecutor(4)
    try:
        assert list(executor.map(lambda n: n * 2, range(10))) == list(range(0, 20, 2))
        main = QThread.currentThread()
        threads = list(executor.map(lambda _n: QThread.currentThread(), range(8)))
        assert all(thread is not main for thread in threads)
        future = executor.submit(lambda: 1 / 0)
        with pytest.raises(ZeroDivisionError):
            future.result(timeout=10)
    finally:
        executor.shutdown()


def test_qt_executor_cancels_queued_work():
    executor = QtExecutor(1)
    started = threading.Event()
    release = threading.Event()

    def hold():
        started.set()
        return release.wait(10)

    running = executor.submit(hold)
    assert started.wait(10)
    queued = [executor.submit(lambda: "ran") for _ in range(3)]
    executor.shutdown(wait=False, cancel_futures=True)
    release.set()
    executor.shutdown()
    assert running.result() is True
    assert all(future.cancelled() for future in queued)


def test_resume_of_many_present_files_does_not_recurse(tmp_path):
    # Each present file settles at once. A job that starts the next file
    # from inside the last one recurses once per file and overflows.
    count = sys.getrecursionlimit() + 200
    files = []
    for i in range(count):
        (tmp_path / f"f{i}.txt").write_bytes(b"x")
        files.append(PlannedFile(f"http://127.0.0.1:9/f{i}.txt", f"f{i}.txt", 1))
    report = _download(tmp_path, files)
    assert report.failed == []
    assert len(report.skipped) == count


def test_download_progress_counts_bytes_when_every_size_is_known(catalog, collection, tmp_path):
    files = [
        PlannedFile(a.href, local_path(a.href, catalog["url"]), a.size, a.checksum)
        for a in collection.assets
    ]
    shares: list[float] = []
    reports: list[DownloadReport] = []
    job = DownloadJob(tmp_path, files)
    assert job.fraction == 0.0

    def progress(*_args):
        fraction = job.fraction
        assert fraction is not None
        shares.append(fraction)

    job.progress.connect(progress)
    job.finished.connect(reports.append)
    job.start()
    wait_for(lambda: reports, timeout=30)
    assert shares == sorted(shares)
    assert shares[-1] == 1.0
    # One file with no size makes the share count files.
    unsized = DownloadJob(tmp_path, [*files[:1], PlannedFile(files[1].url, "unsized")])
    assert unsized.fraction == 0.0
    assert DownloadJob(tmp_path, []).fraction is None


def test_files_that_share_a_local_path_fail_before_any_download(catalog, tmp_path):
    first = PlannedFile(f"{catalog['base']}/points.pmtiles?a", "points.pmtiles")
    same = PlannedFile(f"{catalog['base']}/other.pmtiles", "points.pmtiles")
    case = PlannedFile(f"{catalog['base']}/catalog.json", "POINTS.pmtiles")
    report = _download(tmp_path, [first, same, case])
    assert report.downloaded == ["points.pmtiles"]
    assert report.failed == [
        ("points.pmtiles", f"{same.url} has the same local path as another file"),
        ("POINTS.pmtiles", f"{case.url} has the same local path as another file"),
    ]
    assert (tmp_path / "points.pmtiles").read_bytes() == (
        catalog["root"] / "points.pmtiles"
    ).read_bytes()


def test_progress_names_every_busy_slot(catalog, collection, tmp_path, monkeypatch):
    # A slow hash keeps "Verifying relief.tif" on screen while the other
    # slots start their files.
    relief = next(a for a in collection.assets if a.key == "relief")
    release = threading.Event()
    real = file_matches

    def slow_hash(path, checksum, cancelled=None):
        release.wait(10)
        return real(path, checksum, cancelled=cancelled)

    monkeypatch.setattr(downloader, "file_matches", slow_hash)
    files = [
        PlannedFile(relief.href, "relief.tif", relief.size, relief.checksum),
        PlannedFile(f"{catalog['base']}/catalog.json?progress", "catalog.json"),
    ]
    messages = []
    reports: list[DownloadReport] = []
    job = DownloadJob(tmp_path, files)
    job.progress.connect(lambda _done, _total, message: messages.append(message))
    job.finished.connect(reports.append)
    job.start()
    wait_for(lambda: any("Verifying relief.tif" in m for m in messages))
    wait_for(lambda: "catalog.json" in job.report.downloaded)
    assert "Verifying relief.tif" in messages[-1]
    release.set()
    wait_for(lambda: reports)
    assert reports[0].failed == []


# ---------- CSV ----------


def _csv_asset(catalog, name):
    href = f"{catalog['base']}/table/{name}"
    return Asset(name, href, None, "text/csv", ("data",), None, None, "csv")


def test_csv_with_coordinates_opens_as_points(catalog):
    gdal.VSICurlClearCache()
    layer = layers.asset_layer(_csv_asset(catalog, "points.csv"))
    assert layer.isValid()
    assert layer.providerType() == "ogr"
    assert QgsWkbTypes.displayString(layer.wkbType()) == "Point"
    assert layer.crs().authid() == "EPSG:4326"
    assert layer.featureCount() == 20
    assert [f.name() for f in layer.fields()] == ["id", "Name", "Longitude", "LAT"]
    first = next(layer.getFeatures())
    assert first["Name"] == "p0"
    assert first.geometry().asPoint().x() == pytest.approx(11.0)
    assert first.geometry().asPoint().y() == pytest.approx(44.0)


def test_csv_without_coordinates_opens_as_a_table(catalog):
    gdal.VSICurlClearCache()
    layer = layers.asset_layer(_csv_asset(catalog, "plain.csv"), "plain")
    assert layer.isValid()
    assert layer.wkbType() == QgsWkbTypes.Type.NoGeometry
    assert layer.featureCount() == 3
    assert [f.name() for f in layer.fields()] == ["id", "name", "score"]
    assert [f["score"] for f in layer.getFeatures()] == [1.5, 2.5, 3.5]


def test_csv_reads_only_the_header_range(catalog):
    url = f"{catalog['base']}/table/points.csv"
    whole = (catalog["root"] / "table" / "points.csv").read_bytes()
    assert layers.csv_header(url) == whole[: layers.CSV_HEADER_BYTES]
    assert layers.csv_header(f"{catalog['base']}/table/gone.csv") == b""


def test_csv_with_no_header_opens_as_a_table(catalog):
    # A server that ignores range requests gives no header to read.
    url = f"{catalog['base']}/table/points.csv?noheader"
    layer = layers.csv_layer(url, "points", header=lambda _url: b"")
    assert layer.isValid()
    assert layer.wkbType() == QgsWkbTypes.Type.NoGeometry
    assert layer.featureCount() == 20


# ---------- GeoParquet areas and tables ----------

STRIP = "POLYGON((11.095 44.0, 11.305 44.0, 11.305 45.0, 11.095 45.0, 11.095 44.0))"


@pytest.fixture
def area_calls(monkeypatch):
    """Record the clip that reaches parquet_query."""
    calls = []
    estimate, write_gpkg = parquet_query.estimate, parquet_query.write_gpkg

    def call(function, name, args, kwargs):
        # estimate takes the rows fourth, after the plan. write_gpkg takes
        # the target there. Both hold the clip.
        clip = args[3].clip
        calls.append((name, clip))
        return function(*args, **kwargs)

    monkeypatch.setattr(parquet_query, "estimate", lambda *a, **k: call(estimate, "estimate", a, k))
    monkeypatch.setattr(
        parquet_query, "write_gpkg", lambda *a, **k: call(write_gpkg, "write_gpkg", a, k)
    )
    return calls


def test_parquet_layer_area(catalog, area_calls):
    context = QgsProject.instance().transformContext()
    # The area replaces the extent.
    elsewhere = QgsRectangle(0, 0, 1, 1)
    wgs84 = QgsCoordinateReferenceSystem("EPSG:4326")
    limits = parquet_layer.Limits(elsewhere, wgs84, area=STRIP)
    planned = parquet_layer.plan(_parquet_url(catalog), context, limits)
    assert planned.clip.bbox == pytest.approx((11.095, 44.0, 11.305, 45.0))
    assert QgsGeometry.fromWkt(planned.clip.area).equals(QgsGeometry.fromWkt(STRIP))
    assert planned.estimate == 21
    prepared = parquet_layer.prepare(planned)
    assert prepared.clip == planned.clip
    assert area_calls == [("estimate", planned.clip), ("write_gpkg", planned.clip)]
    layer, _ = parquet_layer.build(prepared, "strip")
    assert sorted(f["id"] for f in layer.getFeatures()) == list(range(10, 31))
    assert layer.customProperty(parquet_layer.AREA_PROPERTY) == planned.clip.area

    # A saved project copies the same area again.
    area_calls.clear()
    saved = parquet_layer.saved_copy(layer)
    assert saved.area == planned.clip.area
    restored = parquet_layer.restore(saved)
    assert restored.clip == planned.clip
    assert area_calls == [("write_gpkg", planned.clip)]
    parquet_layer.discard_path(prepared.path)
    parquet_layer.discard_path(restored.path)


def test_parquet_layer_without_area_keeps_its_property_empty(catalog, area_calls):
    planned, prepared = _load(_parquet_url(catalog))
    assert planned.clip.area is None
    assert all(clip.area is None for _, clip in area_calls)
    layer, _ = parquet_layer.build(prepared, "points")
    assert layer.customProperty(parquet_layer.AREA_PROPERTY) == ""
    assert parquet_layer.saved_copy(layer).area == ""


def test_file_area_transforms_to_the_file_crs():
    context = QgsProject.instance().transformContext()
    mercator = QgsCoordinateReferenceSystem("EPSG:3857")
    clip = parquet_layer.file_area(STRIP, mercator, context)
    wkt, bbox = clip.area, clip.bbox
    expected = QgsCoordinateTransform(
        QgsCoordinateReferenceSystem("EPSG:4326"), mercator, context
    ).transformBoundingBox(QgsRectangle(11.095, 44.0, 11.305, 45.0))
    assert bbox == pytest.approx(
        (expected.xMinimum(), expected.yMinimum(), expected.xMaximum(), expected.yMaximum())
    )
    assert bbox is not None
    assert QgsGeometry.fromWkt(wkt).boundingBox().xMinimum() == pytest.approx(bbox[0])
    with pytest.raises(ValueError, match="Not a Polygon"):
        parquet_layer.file_area("LINESTRING(0 0, 1 1)", mercator, context)
    with pytest.raises(ValueError, match="Not a Polygon"):
        parquet_layer.file_area("not wkt", mercator, context)


def _attribute_table(path, rows):
    """Write a GeoPackage that holds one attribute table and no geometry."""
    source = ogr.GetDriverByName("GPKG").CreateDataSource(str(path))
    table = source.CreateLayer(LAYER, geom_type=ogr.wkbNone)
    table.CreateField(ogr.FieldDefn("id", ogr.OFTInteger))
    table.CreateField(ogr.FieldDefn("name", ogr.OFTString))
    for i in range(rows):
        feature = ogr.Feature(table.GetLayerDefn())
        feature.SetField("id", i)
        feature.SetField("name", f"r{i}")
        table.CreateFeature(feature)
    source = None


def test_build_opens_a_table_without_geometry():
    path = parquet_layer.new_path(".gpkg")
    _attribute_table(path, 30)
    parquet_layer.mark_unedited(path)
    prepared = parquet_layer.Prepared(
        "https://x.test/plain.parquet", path, parquet_query.Written(30, "None", 0)
    )
    layer, refused = parquet_layer.build(prepared, "plain")
    assert refused == 0
    assert layer.isValid()
    assert layer.wkbType() == QgsWkbTypes.Type.NoGeometry
    assert layer.featureCount() == 30
    assert [f.name() for f in layer.fields()] == ["fid", "id", "name"]
    project = QgsProject.instance()
    project.addMapLayer(layer)
    parquet_layer.sweep(project)
    assert path.exists()
    project.removeMapLayer(layer.id())
    parquet_layer.sweep(project)
    assert not path.exists()


def test_parquet_without_geometry_loads_as_a_table(catalog):
    url = f"{catalog['base']}/table/plain.parquet"
    planned = parquet_layer.plan(url, QgsProject.instance().transformContext())
    assert not planned.plan.has_geometry
    prepared = parquet_layer.prepare(planned)
    layer, _ = parquet_layer.build(prepared, "plain")
    assert layer.isValid()
    assert layer.wkbType() == QgsWkbTypes.Type.NoGeometry
    assert layer.featureCount() == 30
    assert sorted(f["id"] for f in layer.getFeatures()) == list(range(30))


def test_new_path_refuses_other_files():
    with pytest.raises(ValueError, match=r"no \.txt files"):
        parquet_layer.new_path(".txt")


# ---------- COG mosaics ----------


@pytest.fixture
def tiles(catalog):
    href = f"{catalog['base']}/tiles/collection.json"
    return read_document(fetch_json(href), href)


def _tile(catalog, key):
    return f"{catalog['base']}/tiles/{key}/{key}.tif"


def _hrefs(document, wanted, *args, **kwargs):
    """Return the hrefs of the item files that ``item_files_in`` finds."""
    return [file.href for file in mosaic.item_files_in(document, wanted, *args, **kwargs)]


def test_item_files_from_the_mirror(catalog, tiles, monkeypatch):
    def no_walk(*_args, **_kwargs):
        msg = "The mirror must answer without a walk"
        raise AssertionError(msg)

    monkeypatch.setattr(mosaic, "walk", no_walk)
    assert mirror_href(tiles) == f"{catalog['base']}/tiles/items.parquet"
    both = [_tile(catalog, "a"), _tile(catalog, "b")]
    assert _hrefs(tiles, Wanted(Everything()), fetch_json) == both
    assert _hrefs(tiles, Wanted(WEST_VIEW), fetch_json) == both[:1]
    assert _hrefs(tiles, Wanted(EAST_AREA), fetch_json) == both[1:]
    # DuckDB tests the item geometry against the polygon, not its envelope.
    assert _hrefs(tiles, Wanted(TRIANGLE), fetch_json) == both[:1]


def test_item_files_by_walk(catalog, tiles, monkeypatch):
    monkeypatch.setattr(parquet_query, "duckdb_status", lambda: (False, None))
    both = [_tile(catalog, "a"), _tile(catalog, "b")]
    assert _hrefs(tiles, Wanted(Everything()), fetch_json) == both
    executor = QtExecutor(WALK_WORKERS)
    try:
        assert _hrefs(tiles, Wanted(WEST_VIEW), fetch_json, executor) == both[:1]
        assert _hrefs(tiles, Wanted(EAST_AREA), fetch_json, executor) == both[1:]
    finally:
        executor.shutdown()
    assert _hrefs(tiles, Wanted(Everything()), fetch_json, cancelled=lambda: True) == []


def test_item_files_fall_back_to_the_walk(catalog, tiles):
    (mirror,) = tiles.assets
    broken = replace(tiles, assets=(replace(mirror, href=f"{catalog['base']}/tiles/gone.parquet"),))
    assert _hrefs(broken, Wanted(WEST_VIEW), fetch_json) == [_tile(catalog, "a")]


def test_items_that_only_a_mirror_lists_need_that_mirror(catalog, tiles, monkeypatch):
    (mirror,) = tiles.assets
    unlinked = replace(tiles, children=())
    assert len(_hrefs(unlinked, Wanted(WEST_VIEW), fetch_json)) == 1
    gone = replace(mirror, href=f"{catalog['base']}/tiles/gone.parquet")
    with pytest.raises(layers.LayerError, match=r"Could not read .*gone\.parquet"):
        _hrefs(replace(unlinked, assets=(gone,)), Wanted(WEST_VIEW), fetch_json)
    monkeypatch.setattr(parquet_query, "duckdb_status", lambda: (False, None))
    with pytest.raises(layers.LayerError, match="needs DuckDB"):
        _hrefs(unlinked, Wanted(WEST_VIEW), fetch_json)


@pytest.fixture
def yearly(catalog):
    href = f"{catalog['base']}/yearly/collection.json"
    return read_document(fetch_json(href), href)


def _yearly_tile(catalog, year, key):
    return f"{catalog['base']}/yearly/{year}/{key}/{key}.tif"


def _check_yearly(catalog, files):
    """Check the four files of the yearly collection, and that the latest year wins."""
    assert sorted(file.href for file in files) == sorted(
        _yearly_tile(catalog, year, key) for year in (2020, 2022) for key in ("a", "b")
    )
    assert {file.start.year for file in files} == {2020, 2022}
    assert all(file.bbox is not None for file in files)
    period = latest_period(files)
    assert period.dates == 2
    assert period.label == "2022"
    assert sorted(file.href for file in period.files) == [
        _yearly_tile(catalog, 2022, "a"),
        _yearly_tile(catalog, 2022, "b"),
    ]


def test_item_files_of_year_catalogs_from_the_mirror(catalog, yearly, monkeypatch):
    def no_walk(*_args, **_kwargs):
        msg = "The mirror must answer without a walk"
        raise AssertionError(msg)

    monkeypatch.setattr(mosaic, "walk", no_walk)
    assert not only_items(yearly)
    assert has_item_files(yearly)
    _check_yearly(catalog, mosaic.item_files_in(yearly, Wanted(Everything()), fetch_json))
    west = mosaic.item_files_in(yearly, Wanted(WEST_VIEW), fetch_json)
    assert sorted(file.href for file in west) == [
        _yearly_tile(catalog, 2020, "a"),
        _yearly_tile(catalog, 2022, "a"),
    ]


def test_item_files_of_year_catalogs_by_walk(catalog, yearly, monkeypatch):
    monkeypatch.setattr(parquet_query, "duckdb_status", lambda: (False, None))
    _check_yearly(catalog, mosaic.item_files_in(yearly, Wanted(Everything()), fetch_json))
    only_2020 = mosaic.item_files_in(
        yearly, Wanted(Everything(), DateRange(2020, 2020)), fetch_json
    )
    assert sorted(file.href for file in only_2020) == [
        _yearly_tile(catalog, 2020, "a"),
        _yearly_tile(catalog, 2020, "b"),
    ]


def _no_probe(*_args, **_kwargs):
    msg = "The collection's columns mark the index, so nothing reads its kind"
    raise AssertionError(msg)


def test_item_files_of_partition_indexes_skip_the_probe(catalog, monkeypatch):
    # Each quarter item holds an items.parquet that its collection's
    # table:columns describe, so the walk reads the rows without a probe.
    monkeypatch.setattr(parquet_query, "parquet_kinds", _no_probe)
    href = f"{catalog['base']}/quarters/collection.json"
    quarters = read_document(fetch_json(href), href)
    files = mosaic.item_files_in(quarters, Wanted(Everything()), fetch_json)
    assert sorted(file.href for file in files) == [_tile(catalog, "a"), _tile(catalog, "b")]
    # An item at the start takes the index glob of its collection.
    item_href = f"{catalog['base']}/quarters/quarter=2025.Q4/2025.Q4.json"
    item = read_document(fetch_json(item_href), item_href)
    assert _hrefs(item, Wanted(Everything()), fetch_json) == [_tile(catalog, "b")]
    walked = mosaic.walked_files(item_href, Wanted(Everything()), fetch_json)
    assert [file.href for file in walked] == [_tile(catalog, "b")]


def _no_connection(*_args, **_kwargs):
    msg = "A walk of COG items needs no DuckDB connection"
    raise AssertionError(msg)


def test_walked_cog_items_open_no_duckdb(catalog, monkeypatch):
    monkeypatch.setattr(parquet_query, "connection", _no_connection)
    href = f"{catalog['base']}/tiles/collection.json"
    walked = mosaic.walked_files(href, Wanted(Everything()), fetch_json)
    assert sorted(file.href for file in walked) == [_tile(catalog, "a"), _tile(catalog, "b")]


def test_a_walk_keeps_its_files_when_duckdb_fails(catalog, monkeypatch):
    def broken(*_args, **_kwargs):
        msg = "the extension host is blocked"
        raise OSError(msg)

    monkeypatch.setattr(parquet_query, "connection", broken)
    # The GeoParquet items keep their own files.
    parts = f"{catalog['base']}/parts/collection.json"
    walked = mosaic.walked_files(parts, Wanted(Everything()), fetch_json)
    assert sorted(file.href for file in walked) == [
        f"{catalog['base']}/parts/a/a.parquet",
        f"{catalog['base']}/parts/b/b.parquet",
    ]
    # The quarters keep their files in indexes only, so the error stays.
    quarters = f"{catalog['base']}/quarters/collection.json"
    with pytest.raises(OSError, match="extension host"):
        mosaic.walked_files(quarters, Wanted(Everything()), fetch_json)


def test_walked_items_take_the_storage_schemes_of_their_collection(catalog):
    href = f"{catalog['base']}/stored/collection.json"
    stored = read_document(fetch_json(href), href)
    files = mosaic.item_files_in(stored, Wanted(Everything()), fetch_json)
    assert sorted(file.href for file in files) == [_tile(catalog, "a"), _tile(catalog, "b")]
    # An item at the start takes the schemes of its collection too.
    item_href = f"{catalog['base']}/stored/a/a.json"
    walked = mosaic.walked_files(item_href, Wanted(Everything()), fetch_json)
    assert [file.href for file in walked] == [_tile(catalog, "a")]


def test_index_rows_take_the_storage_schemes_of_their_item(catalog):
    # The walk starts at a catalog. Only the child collection gives the schemes.
    href = f"{catalog['base']}/stored-index/catalog.json"
    walked = mosaic.walked_files(href, Wanted(Everything()), fetch_json)
    assert [file.href for file in walked] == [_tile(catalog, "a")]


def test_an_item_at_the_start_reads_its_collection_once(catalog, monkeypatch):
    monkeypatch.setattr(parquet_query, "duckdb_status", lambda: (False, None))
    reads = []

    def counted(href):
        reads.append(href)
        return fetch_json(href)

    item_href = f"{catalog['base']}/quarters/quarter=2025.Q4/2025.Q4.json"
    item = read_document(fetch_json(item_href), item_href)
    mosaic.item_files_in(item, Wanted(Everything()), counted)
    assert reads.count(f"{catalog['base']}/quarters/collection.json") == 1


def _collection(catalog, name):
    href = f"{catalog['base']}/{name}/collection.json"
    return read_document(fetch_json(href), href)


def test_find_items_reads_the_mirror_newest_first(catalog):
    tiles = _collection(catalog, "tiles")
    found = find_items(tiles, Wanted(Everything()), fetch_json)
    assert [entry.file.href for entry in found.items] == [
        _tile(catalog, "a"),
        _tile(catalog, "b"),
    ]
    assert (found.matching, found.total) == (2, 2)
    east = find_items(tiles, Wanted(EAST_AREA), fetch_json)
    assert [entry.title for entry in east.items] == ["b"]
    assert (east.matching, east.total) == (1, 2)
    dated = find_items(tiles, Wanted(Everything(), DateRange(2025, 2026)), fetch_json)
    assert [entry.title for entry in dated.items] == ["a"]
    assert (dated.matching, dated.total) == (1, 2)


def test_find_items_take_the_storage_schemes_of_the_collection(catalog):
    # Only the collection gives the scheme that resolves the s3:// hrefs of its items.
    stored = _collection(catalog, "stored")
    found = find_items(stored, Wanted(Everything()), fetch_json)
    assert sorted(entry.file.href for entry in found.items) == [
        _tile(catalog, "a"),
        _tile(catalog, "b"),
    ]
    # An item takes the schemes that the window gave it from its collection.
    href = f"{catalog['base']}/stored/a/a.json"
    item = with_schemes(read_document(fetch_json(href), href), stored.storage)
    alone = find_items(item, Wanted(Everything()), fetch_json)
    assert [entry.file.href for entry in alone.items] == [_tile(catalog, "a")]


def test_find_items_reads_each_item_without_duckdb(catalog, monkeypatch):
    monkeypatch.setattr(parquet_query, "duckdb_status", lambda: (False, None))
    tiles = _collection(catalog, "tiles")
    found = find_items(tiles, Wanted(WEST_VIEW), fetch_json)
    assert [entry.file.href for entry in found.items] == [_tile(catalog, "a")]
    assert (found.matching, found.total) == (1, 2)
    assert found.stopped_after is None


def test_find_items_says_when_the_walk_stops_at_its_limit(catalog, monkeypatch):
    monkeypatch.setattr(parquet_query, "duckdb_status", lambda: (False, None))
    # The walk reads the collection and one of its two items.
    monkeypatch.setattr(items_module, "MAX_WALKED", 2)
    tiles = _collection(catalog, "tiles")
    found = find_items(tiles, Wanted(Everything()), fetch_json)
    assert found.total == 1
    assert found.stopped_after == 2


def test_find_items_of_quarters_gives_their_overviews(catalog, monkeypatch):
    # Each quarter item adds its overview COG, not its index of tiles.
    monkeypatch.setattr(parquet_query, "parquet_kinds", _no_probe)
    quarters = _collection(catalog, "quarters")
    found = find_items(quarters, Wanted(Everything()), fetch_json)
    base = f"{catalog['base']}/quarters"
    assert sorted(entry.file.href for entry in found.items) == [
        f"{base}/quarter=2025.Q3/overview.tif",
        f"{base}/quarter=2025.Q4/overview.tif",
    ]
    assert (found.matching, found.total) == (2, 2)


def test_find_items_of_year_catalogs_reads_the_mirror(catalog):
    yearly = _collection(catalog, "yearly")
    found = find_items(yearly, Wanted(WEST_VIEW), fetch_json)
    base = f"{catalog['base']}/yearly"
    assert [entry.file.href for entry in found.items] == [
        f"{base}/2022/a/a.tif",
        f"{base}/2020/a/a.tif",
    ]
    assert (found.matching, found.total) == (2, 4)


def _sample(layer, x, y):
    value, ok = layer.dataProvider().sample(QgsPointXY(x, y), 1)
    return value if ok else None


def test_build_mosaic(catalog):
    hrefs = [_tile(catalog, "a"), _tile(catalog, "b")]
    layer = mosaic.build_mosaic(hrefs, "tiles")
    assert layer.isValid()
    assert layer.providerType() == "gdal"
    assert layer.name() == "tiles"
    assert layer.bandCount() == 1
    extent = layer.extent()
    assert extent.xMinimum() == pytest.approx(11.0)
    assert extent.xMaximum() == pytest.approx(12.64)
    assert _sample(layer, 11.3, 44.3) == 50
    assert _sample(layer, 12.3, 44.3) == 150
    assert mosaic.sources(layer) == hrefs
    path = Path(layer.source())
    assert path.suffix == ".vrt"
    assert path.parent.parent == parquet_layer.scratch_folder()
    assert not mosaic.needs_rebuild(layer)

    project = QgsProject.instance()
    project.addMapLayer(layer)
    parquet_layer.sweep(project)
    assert path.exists()
    project.removeMapLayer(layer.id())
    parquet_layer.sweep(project)
    assert not path.exists()


def test_build_mosaic_errors(catalog):
    with pytest.raises(layers.LayerError, match="No file"):
        mosaic.build_mosaic([], "nothing")
    with pytest.raises(layers.LayerError, match="could not build"):
        mosaic.build_mosaic([f"{catalog['base']}/tiles/gone.tif"], "gone")
    with pytest.raises(mosaic.MosaicCancelledError):
        mosaic.write_vrt([_tile(catalog, "a")], cancelled=lambda: True)
    session = parquet_layer.new_path(".vrt").parent
    assert list(session.glob("*.vrt")) == []


def test_a_mosaic_says_why_gdal_left_a_file_out(catalog, monkeypatch):
    # BuildVRT reports only "Can't open <path>. Skipping it." The mosaic asks
    # GDAL for the reason, such as the HTTP status.
    logged: list[str] = []
    monkeypatch.setattr(mosaic, "log", logged.append)
    gone = f"{catalog['base']}/tiles/gone-{id(logged)}.tif"
    with pytest.raises(layers.LayerError) as failure:
        mosaic.write_vrt([gone])
    assert f"GDAL could not open {gone}" in str(failure.value)
    assert "404" in str(failure.value)
    # With one good file, the mosaic holds it and the log names the other.
    path = mosaic.write_vrt([_tile(catalog, "a"), gone])
    assert path.exists()
    assert any(
        entry.startswith(f"The mosaic left out {gone}:") and "404" in entry for entry in logged
    )
    parquet_layer.discard_path(path)


def test_a_failed_read_does_not_stay_failed(catalog):
    # GDAL remembers a failed request for the life of the process. A file
    # that a busy server refused once must open when it answers again.
    name = f"later-{id(catalog)}.tif"
    href = f"{catalog['base']}/tiles/{name}"
    with pytest.raises(layers.LayerError):
        mosaic.write_vrt([href])
    target = catalog["root"] / "tiles" / name
    shutil.copy(catalog["root"] / "tiles" / "a" / "a.tif", target)
    try:
        path = mosaic.write_vrt([href])
        assert path.exists()
        parquet_layer.discard_path(path)
        cog = Asset(name, href, None, "image/tiff", ("data",), None, None, "cog")
        assert layers.asset_layer(cog).isValid()
    finally:
        target.unlink()


def _alpha(layer, x, y):
    """Return the alpha of the pixel at ``(x, y)``: 255 inside the clip, 0 outside."""
    value, ok = layer.dataProvider().sample(QgsPointXY(x, y), layer.bandCount())
    return value if ok else None


def test_a_clipped_mosaic_shows_only_the_area(catalog):
    # Users expect "data inside the polygon", not every file the polygon
    # touches. TRIANGLE touches both files. The mosaic shows only its pixels.
    hrefs = [_tile(catalog, "a"), _tile(catalog, "b")]
    layer = mosaic.build_mosaic(hrefs, "clipped", TRIANGLE.wkt)
    assert layer.isValid()
    assert mosaic.clip_of(layer) == TRIANGLE.wkt
    # The file holds the mosaic and the cutline. No other scratch file.
    path = Path(layer.source())
    assert "<Cutline>" in path.read_text(encoding="utf-8") or "Cutline" in path.read_text(
        encoding="utf-8"
    )
    # The extent is the triangle's envelope, not the extent of the two files.
    # North of the files, the envelope holds transparent pixels.
    extent = layer.extent()
    assert (extent.xMinimum(), extent.xMaximum()) == (
        pytest.approx(11.5, abs=0.01),
        pytest.approx(12.3, abs=0.01),
    )
    assert (extent.yMinimum(), extent.yMaximum()) == (
        pytest.approx(44.3, abs=0.01),
        pytest.approx(44.9, abs=0.01),
    )
    # The files have no nodata value, so the clip adds an alpha band.
    assert layer.bandCount() == 2
    assert _sample(layer, 11.55, 44.6) == 50
    assert _alpha(layer, 11.55, 44.6) == 255
    # Inside the envelope but outside the triangle.
    assert _alpha(layer, 12.25, 44.35) == 0
    parquet_layer.discard_path(path)


def test_a_saved_clipped_mosaic_rebuilds_clipped(catalog):
    hrefs = [_tile(catalog, "a"), _tile(catalog, "b")]
    layer = mosaic.build_mosaic(hrefs, "clipped", TRIANGLE.wkt)
    gone = Path(layer.source())
    parquet_layer.discard_path(gone)
    mosaic.rebuild(layer)
    assert layer.isValid()
    assert Path(layer.source()) != gone
    assert layer.bandCount() == 2
    assert _alpha(layer, 12.25, 44.35) == 0
    assert layer.extent().xMaximum() == pytest.approx(12.3, abs=0.01)


def _cog(path, epsg, bounds, value, size=64):
    """Write a one-band COG of ``value`` over ``bounds`` in ``epsg``, with overviews above 512 pixels."""
    west, south, east, north = bounds
    memory = gdal.GetDriverByName("MEM").Create("", size, size, 1, gdal.GDT_Byte)
    memory.SetGeoTransform((west, (east - west) / size, 0, north, 0, -(north - south) / size))
    srs = osr.SpatialReference()
    srs.ImportFromEPSG(epsg)
    memory.SetProjection(srs.ExportToWkt())
    memory.GetRasterBand(1).Fill(value)
    path.parent.mkdir(parents=True, exist_ok=True)
    gdal.Translate(str(path), memory, format="COG")


def test_a_band_stack_mosaic_has_one_band_per_color(catalog):
    folder = catalog["root"] / "stack"
    stacks = []
    for key, (west, north) in {"a": (11.0, 44.64), "b": (12.0, 44.64)}.items():
        bounds = (west, north - 0.64, west + 0.64, north)
        names = []
        for color, value in (("red", 10), ("green", 20), ("blue", 30)):
            _cog(folder / key / f"{color}.tif", 4326, bounds, value)
            names.append(f"{catalog['base']}/stack/{key}/{color}.tif")
        stacks.append("\t".join(names))
    layer = mosaic.build_mosaic(stacks, "stack")
    assert layer.isValid()
    assert layer.bandCount() == 3
    for band, value in ((1, 10), (2, 20), (3, 30)):
        found, ok = layer.dataProvider().sample(QgsPointXY(12.3, 44.3), band)
        assert ok
        assert found == value
    assert mosaic.sources(layer) == stacks
    parquet_layer.discard_path(Path(layer.source()))


def test_a_mosaic_warps_a_file_in_another_crs_and_keeps_overviews(catalog):
    # Two files in EPSG:4326 and one in EPSG:3857. BuildVRT leaves out a file
    # in another CRS, so the mosaic warps it to the CRS of most files.
    folder = catalog["root"] / "mixed"
    to_mercator = osr.CoordinateTransformation(
        _srs(4326, traditional=True), _srs(3857, traditional=True)
    )
    west, south, _ = to_mercator.TransformPoint(12.0, 43.36)
    east, north, _ = to_mercator.TransformPoint(12.64, 44.0)
    files = {
        "a": (4326, (11.0, 44.0, 11.64, 44.64), 50),
        "b": (4326, (12.0, 44.0, 12.64, 44.64), 150),
        "c": (3857, (west, south, east, north), 250),
    }
    for key, (epsg, bounds, value) in files.items():
        _cog(folder / f"{key}.tif", epsg, bounds, value, size=1024)
    hrefs = [f"{catalog['base']}/mixed/{key}.tif" for key in files]
    layer = mosaic.build_mosaic(hrefs, "mixed")
    assert layer.isValid()
    assert layer.crs().authid() == "EPSG:4326"
    assert _sample(layer, 11.3, 44.3) == 50
    assert _sample(layer, 12.3, 43.7) == 250
    # A warped file has other overview factors than the others. The mosaic
    # still has overviews, so QGIS draws a wide view from small reads.
    dataset = gdal.Open(layer.source())
    assert dataset.GetRasterBand(1).GetOverviewCount() > 0
    dataset = None
    parquet_layer.discard_path(Path(layer.source()))


def _srs(epsg, *, traditional=False):
    srs = osr.SpatialReference()
    srs.ImportFromEPSG(epsg)
    if traditional:
        srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    return srs


def test_rebuild_a_saved_mosaic(catalog):
    hrefs = [_tile(catalog, "a"), _tile(catalog, "b")]
    layer = mosaic.build_mosaic(hrefs, "tiles")
    gone = Path(layer.source())
    parquet_layer.discard_path(gone)
    # A saved project reads the placeholder in place of the lost VRT.
    stand_in = parquet_layer.restore_path(str(gone))
    assert Path(stand_in).name == "placeholder.vrt"
    layer.setDataSource(stand_in, layer.name(), "gdal")
    assert layer.isValid()
    assert mosaic.needs_rebuild(layer)
    mosaic.rebuild(layer)
    assert layer.isValid()
    assert not mosaic.needs_rebuild(layer)
    assert Path(layer.source()) != gone
    assert _sample(layer, 12.3, 44.3) == 150
    assert mosaic.sources(layer) == hrefs
    parquet_layer.discard_path(Path(layer.source()))


def test_needs_rebuild_finds_a_missing_vrt(tmp_path):
    # On QGIS 3.34 the layer keeps the path of the missing VRT.
    gone = tmp_path / "portolan_registry" / "layers" / "session-1-x" / ("0" * 32 + ".vrt")
    layer = QgsRasterLayer(str(gone), "gone", "gdal")
    assert not mosaic.needs_rebuild(layer)
    layer.setCustomProperty(mosaic.SOURCES_PROPERTY, "https://x.test/a.tif")
    assert mosaic.needs_rebuild(layer)
    with pytest.raises(layers.LayerError, match="keeps no mosaic sources"):
        mosaic.rebuild(QgsRasterLayer(str(gone), "bare", "gdal"))


def test_crs_of_reads_a_code_or_a_wkt():
    mercator = crs_of("EPSG:3857")
    assert mercator is not None
    assert mercator.authid() == "EPSG:3857"
    wkt = crs_of(QgsCoordinateReferenceSystem("EPSG:4326").toWkt())
    assert wkt is not None
    assert wkt.isGeographic()
    assert crs_of("not a crs") is None


def test_view_pixel_measures_a_screen_pixel_in_another_crs(iface):
    canvas = iface.canvas
    canvas.setExtent(QgsRectangle(10, 40, 14, 44))
    width = canvas.mapSettings().outputSize().width()
    degrees = view_pixel(canvas, QgsCoordinateReferenceSystem("EPSG:4326"))
    assert degrees is not None
    assert degrees == pytest.approx(canvas.extent().width() / width)
    metres = view_pixel(canvas, QgsCoordinateReferenceSystem("EPSG:3857"))
    assert metres is not None
    assert metres > degrees * 100_000
    # A preview pixel up to twice the screen pixel fits.
    assert not too_coarse(canvas, degrees * 2, QgsCoordinateReferenceSystem("EPSG:4326"))
    assert too_coarse(canvas, degrees * 2.1, QgsCoordinateReferenceSystem("EPSG:4326"))
