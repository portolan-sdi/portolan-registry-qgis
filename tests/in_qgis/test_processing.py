"""The Processing tools Load collection and Download collection."""

from __future__ import annotations

import gc
import json
import shutil
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler
from pathlib import Path

import pytest
from qgis.core import (
    QgsApplication,
    QgsMapLayer,
    QgsProcessingAlgRunnerTask,
    QgsProcessingContext,
    QgsProcessingException,
    QgsProcessingFeedback,
    QgsProcessingModelAlgorithm,
    QgsProcessingModelChildAlgorithm,
    QgsProcessingModelChildParameterSource,
    QgsProcessingModelOutput,
    QgsProcessingModelParameter,
    QgsProcessingParameterString,
    QgsProject,
    QgsSettings,
    QgsVectorLayer,
)

import portolan_registry_qgis
from portolan_registry_qgis.core import parquet_query
from portolan_registry_qgis.core.download import PlannedFile
from portolan_registry_qgis.core.scope import Everything
from portolan_registry_qgis.gui.loading import Loader
from portolan_registry_qgis.qgis_io import blocking, mosaic, network, parquet_layer, provider
from portolan_registry_qgis.qgis_io.credit import files_of
from portolan_registry_qgis.qgis_io.downloader import download_files
from portolan_registry_qgis.qgis_io.settings import REGISTRY_URL_SETTING
from tests.in_qgis.conftest import wait_for
from tests.in_qgis.test_gui import open_window
from tests.loopback import base_url, serve
from tests.stac_builders import make_collection, make_item

LOAD, DOWNLOAD = "portolan:loadcollection", "portolan:downloadcollection"
# Half of the points: p0 to p100 have a longitude up to 12.
WEST = "10.995,12.001,43.9,45.1 [EPSG:4326]"
FORMATS = {key: number for number, (key, _label) in enumerate(provider.FORMATS)}


@pytest.fixture(scope="module")
def processing():
    """The processing module, with the native tools."""
    sys.path.append(str(Path(QgsApplication.pkgDataPath()) / "python" / "plugins"))
    import processing
    from processing.core.Processing import Processing

    Processing.initialize()
    return processing


@pytest.fixture
def tools(processing, server):
    """Run the two tools, with the plugin's provider registered."""
    registered = provider.PortolanProvider(server)
    registry = QgsApplication.processingRegistry()
    assert registry.addProvider(registered)
    yield Tools(processing)
    registry.removeProvider(registered)
    QgsProject.instance().clear()


class Recorder(QgsProcessingFeedback):
    """Keep the messages of a run."""

    def __init__(self):
        super().__init__(False)
        self.warnings = []

    def pushWarning(self, warning):
        self.warnings.append(warning)


class Tools:
    """Run a tool of the provider, and keep the messages in ``feedback``."""

    def __init__(self, processing):
        self._processing = processing
        self.feedback = Recorder()

    def __call__(self, name, url, **parameters):
        values = {"COLLECTION": url, **parameters}
        return self._processing.run(name, values, feedback=self.feedback)


def test_load_returns_the_full_data_with_its_credit(tools, catalog):
    layer = tools(LOAD, f"{catalog['base']}/points/collection.json")["OUTPUT"]
    assert isinstance(layer, QgsVectorLayer)
    assert layer.featureCount() == 200
    assert layer.metadata().rights() == ["City of Bologna (CC-BY-4.0)"]
    assert [file.href for file in files_of(layer)] == [f"{catalog['base']}/points.parquet"]


def test_load_keeps_the_area_of_interest(tools, catalog):
    url = f"{catalog['base']}/points/collection.json"
    assert tools(LOAD, url, EXTENT=WEST)["OUTPUT"].featureCount() == 101
    mercator = "1224000,1335900,5400000,5600000 [EPSG:3857]"
    assert 0 < tools(LOAD, url, EXTENT=mercator)["OUTPUT"].featureCount() < 200
    with pytest.raises(QgsProcessingException, match="No feature intersects"):
        tools(LOAD, url, EXTENT="0,1,0,1 [EPSG:4326]")


@pytest.mark.parametrize(
    ("wanted", "kind", "name"),
    [
        ("pmtiles", QgsMapLayer.VectorTileLayer, "points.pmtiles"),
        ("cog", QgsMapLayer.RasterLayer, "points/relief.tif"),
        ("geojson", QgsMapLayer.VectorLayer, "points/points.geojson"),
    ],
)
def test_load_a_format_read_in_place(tools, catalog, wanted, kind, name):
    url = f"{catalog['base']}/points/collection.json"
    layer = tools(LOAD, url, FORMAT=FORMATS[wanted], EXTENT=WEST)["OUTPUT"]
    assert layer.isValid()
    assert layer.type() == kind
    assert [file.href for file in files_of(layer)] == [f"{catalog['base']}/{name}"]
    assert "The area of interest does not limit" in tools.feedback.warnings[0]


def test_load_runs_in_the_thread_of_the_toolbox(tools, catalog):
    """The toolbox runs a tool in a task, and adds the layer when the task ends."""
    tool = QgsApplication.processingRegistry().createAlgorithmById(LOAD)
    context, feedback = QgsProcessingContext(), QgsProcessingFeedback(False)
    ends = []
    values = {
        "COLLECTION": f"{catalog['base']}/points/collection.json",
        "FORMAT": FORMATS["pmtiles"],
    }
    task = QgsProcessingAlgRunnerTask(tool, values, context, feedback)
    task.executed.connect(lambda ok, results: ends.append((ok, results)))
    QgsApplication.taskManager().addTask(task)
    wait_for(lambda: ends)
    ((ok, results),) = ends
    assert ok
    layer = context.takeResultLayer(results["OUTPUT"])
    assert layer.type() == QgsMapLayer.VectorTileLayer
    assert layer.thread() == QgsApplication.instance().thread()
    assert layer.extent().width() < 1_000_000


class _AsksForPassword(BaseHTTPRequestHandler):
    """Give a collection with one item and one file, and ask for a password for those two."""

    def do_GET(self):
        body = b""
        if self.path == "/collection.json":
            asset = {"href": "./a.csv", "type": "text/csv", "roles": ["data"]}
            document = make_collection("locked", ["./item.json"], assets={"data": asset})
            body = json.dumps(document).encode()
            self.send_response(200)
        else:
            self.send_response(401)
            self.send_header("WWW-Authenticate", 'Basic realm="locked"')
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        """Keep the test output clean."""


def test_a_server_that_asks_for_a_password_does_not_stop_the_run(tools, tmp_path):
    """A worker thread waits for the main thread to answer, so the main thread must not block."""
    with serve(_AsksForPassword) as locked:
        found = tools(DOWNLOAD, f"{base_url(locked)}/collection.json", FOLDER=str(tmp_path))
    assert found["FAILED"] == 2
    assert {warning.split(": ")[0].rsplit("/", 1)[-1] for warning in tools.feedback.warnings} == {
        "item.json",
        "a.csv",
    }


def test_load_the_tables_of_items_that_hold_cogs_too(tools, catalog):
    base, folder = catalog["base"], catalog["root"] / "both"
    folder.mkdir(exist_ok=True)
    assets = {
        "image": {
            "href": "../points/relief.tif",
            "type": "image/tiff; application=geotiff; profile=cloud-optimized",
            "roles": ["data"],
        },
        "table": {
            "href": "../points.parquet",
            "type": "application/vnd.apache.parquet",
            "roles": ["data"],
        },
    }
    item = make_item("a", [11.0, 44.0, 13.0, 45.0], assets=assets)
    (folder / "a.json").write_text(json.dumps(item))
    (folder / "collection.json").write_text(json.dumps(make_collection("both", ["./a.json"])))
    url = f"{base}/both/collection.json"
    assert tools(LOAD, url)["OUTPUT"].type() == QgsMapLayer.RasterLayer
    assert tools(LOAD, url, FORMAT=FORMATS["parquet"])["OUTPUT"].featureCount() == 200


@pytest.fixture
def plain(catalog):
    """Return the URL of a collection whose item has a GeoParquet file without a suffix."""
    base, folder = catalog["base"], catalog["root"] / "plain"
    folder.mkdir(exist_ok=True)
    shutil.copyfile(catalog["root"] / "points.parquet", folder / "table")
    media = "application/vnd.apache.parquet"
    table = {"href": "./table", "type": media, "roles": ["data"]}
    item = make_item("a", [11.0, 44.0, 13.0, 45.0], assets={"table": table})
    (folder / "a.json").write_text(json.dumps(item))
    glob = {"href": "./*/part.parquet", "type": media, "roles": ["data"]}
    collection = make_collection("plain", ["./a.json"], assets={"glob": glob})
    (folder / "collection.json").write_text(json.dumps(collection))
    # The items alone, without a file of the collection.
    del collection["assets"]
    (folder / "items.json").write_text(json.dumps(collection))
    return f"{base}/plain/collection.json"


def test_the_media_type_finds_a_table_without_a_suffix(tools, plain):
    assert tools(LOAD, plain, FORMAT=FORMATS["parquet"])["OUTPUT"].featureCount() == 200
    items = plain.replace("collection.json", "items.json")
    assert tools(LOAD, items)["OUTPUT"].featureCount() == 200
    assert tools(LOAD, items, FORMAT=FORMATS["parquet"])["OUTPUT"].featureCount() == 200


def test_the_window_loads_a_table_without_a_suffix(iface, server, catalog, plain):
    window = open_window(iface, server, catalog)
    dataset = network.call_in_worker(lambda: blocking.open_dataset(plain, ""))
    (asset,) = dataset.document.assets
    loader = Loader(window, iface, server, window.messages, window.tasks)
    loader.add_parquet(dataset, asset, Everything(), parquet_layer.Limits())
    wait_for(lambda: QgsProject.instance().mapLayers())
    (layer,) = QgsProject.instance().mapLayers().values()
    assert layer.featureCount() == 200
    window.disconnect_canvas()


def test_load_says_which_formats_exist(tools, catalog):
    url = f"{catalog['base']}/points/collection.json"
    with pytest.raises(QgsProcessingException, match=r"It has: PMTiles, .*GeoParquet"):
        tools(LOAD, url, FORMAT=FORMATS["csv"])
    with pytest.raises(QgsProcessingException, match="no file that QGIS can open"):
        tools(LOAD, catalog["url"])
    with pytest.raises(QgsProcessingException, match="Could not read"):
        tools(LOAD, f"{catalog['base']}/missing.json")
    with pytest.raises(QgsProcessingException, match="Give the URL"):
        tools(LOAD, " ")


def test_load_the_images_of_items_as_one_mosaic(tools, catalog):
    url = f"{catalog['base']}/tiles/collection.json"
    layer = tools(LOAD, url)["OUTPUT"]
    assert layer.type() == QgsMapLayer.RasterLayer
    assert {file.item for file in files_of(layer)} == {"a", "b"}
    west = tools(LOAD, url, EXTENT=WEST, FORMAT=FORMATS["cog"])["OUTPUT"]
    assert layer.extent().width() > west.extent().width()
    with pytest.raises(QgsProcessingException, match="No file of Test tiles"):
        tools(LOAD, url, FORMAT=FORMATS["parquet"])
    # The items cannot stand in for a format that they do not hold.
    for wanted in ("pmtiles", "csv"):
        with pytest.raises(QgsProcessingException, match="no file"):
            tools(LOAD, url, FORMAT=FORMATS[wanted])


def test_load_keeps_every_date_of_a_partitioned_table(tools, catalog):
    """HTTPS cannot list the glob, so the items give its files. All the dates are data."""
    root, base = catalog["root"], catalog["base"]
    folder = root / "dated"
    folder.mkdir(exist_ok=True)
    for year in (2020, 2021):
        assets = {
            "data": {
                "href": "../points.parquet?" + str(year),
                "type": "application/vnd.apache.parquet",
                "roles": ["data"],
            }
        }
        properties = {"datetime": f"{year}-01-01T00:00:00Z"}
        bbox = [11.0, 44.0, 13.0, 45.0]
        item = make_item(str(year), bbox, properties=properties, assets=assets)
        (folder / f"{year}.json").write_text(json.dumps(item))
    glob = {
        "href": "./year=*/data.parquet",
        "title": "All years",
        "type": "application/vnd.apache.parquet",
        "roles": ["data"],
    }
    collection = make_collection("dated", ["./2020.json", "./2021.json"], assets={"all": glob})
    (folder / "collection.json").write_text(json.dumps(collection))
    layer = tools(LOAD, f"{base}/dated/collection.json")["OUTPUT"]
    assert layer.name() == "All years"
    assert layer.featureCount() == 400


def test_a_failed_duckdb_probe_leaves_the_other_formats(tools, catalog, monkeypatch):
    def refuse(*_args):
        msg = "no extension"
        raise RuntimeError(msg)

    monkeypatch.setattr(blocking, "needs_probe", lambda _document: ("https://x.test/a.parquet",))
    monkeypatch.setattr(parquet_query, "connection", refuse)
    url = f"{catalog['base']}/points/collection.json"
    assert tools(LOAD, url, FORMAT=FORMATS["pmtiles"])["OUTPUT"].isValid()
    with pytest.raises(QgsProcessingException, match="no extension"):
        tools(LOAD, url, FORMAT=FORMATS["parquet"])


def test_load_the_latest_date_of_a_stack(tools, catalog):
    layer = tools(LOAD, f"{catalog['base']}/yearly/collection.json")["OUTPUT"]
    assert {file.item for file in files_of(layer)} == {"2022-a", "2022-b"}


def test_load_the_tables_of_items_as_one_layer(tools, catalog):
    layer = tools(LOAD, f"{catalog['base']}/parts/collection.json")["OUTPUT"]
    assert layer.featureCount() == 400
    assert {file.item for file in files_of(layer)} == {"a", "b"}


def test_load_an_item(tools, catalog):
    layer = tools(LOAD, f"{catalog['base']}/tiles/a/a.json")["OUTPUT"]
    assert layer.metadata().rights() == ["Tile Survey (CC-BY-4.0)"]


def test_load_without_duckdb(tools, catalog, monkeypatch):
    monkeypatch.setattr(parquet_query, "duckdb_status", lambda: (False, None))
    url = f"{catalog['base']}/points/collection.json"
    # Another format holds the full data.
    assert tools(LOAD, url)["OUTPUT"].providerType() == "ogr"
    with pytest.raises(QgsProcessingException, match="GeoParquet needs DuckDB"):
        tools(LOAD, url, FORMAT=FORMATS["parquet"])


def test_the_registry_gives_the_publisher_that_the_collection_does_not(tools, catalog):
    root, base = catalog["root"], catalog["base"]
    links = [{"rel": "root", "href": "../catalog.json"}]
    assets = {"data": {"href": "../table/points.csv", "type": "text/csv", "roles": ["data"]}}
    bare = make_collection("bare", other_links=links, license="CC0-1.0", assets=assets)
    (root / "bare").mkdir(exist_ok=True)
    (root / "bare" / "collection.json").write_text(json.dumps(bare))
    registry = json.loads((root / "registry.json").read_text())
    registry["links"][0]["portolan_registry:producers"] = [{"name": "City of Modena"}]
    (root / "producer-registry.json").write_text(json.dumps(registry))
    QgsSettings().setValue(REGISTRY_URL_SETTING, f"{base}/producer-registry.json")
    try:
        layer = tools(LOAD, f"{base}/bare/collection.json")["OUTPUT"]
    finally:
        QgsSettings().remove(REGISTRY_URL_SETTING)
    assert layer.metadata().rights() == ["City of Modena (CC0-1.0)"]


def test_a_model_buffers_a_collection(tools, catalog):
    """A model chains Load collection with a buffer."""
    model = QgsProcessingModelAlgorithm("chain", "chain")
    model.addModelParameter(QgsProcessingParameterString("url"), QgsProcessingModelParameter("url"))
    source = QgsProcessingModelChildParameterSource
    load = QgsProcessingModelChildAlgorithm(LOAD)
    load.setChildId("load")
    load.addParameterSources("COLLECTION", [source.fromModelParameter("url")])
    load.addParameterSources("ADD", [source.fromStaticValue(False)])
    model.addChildAlgorithm(load)
    buffer = QgsProcessingModelChildAlgorithm("native:buffer")
    buffer.setChildId("buffer")
    buffer.addParameterSources("INPUT", [source.fromChildOutput("load", "OUTPUT")])
    buffer.addParameterSources("DISTANCE", [source.fromStaticValue(0.1)])
    output = QgsProcessingModelOutput("result")
    output.setChildId("buffer")
    output.setChildOutputName("OUTPUT")
    buffer.setModelOutputs({"result": output})
    model.addChildAlgorithm(buffer)

    context = QgsProcessingContext()
    context.setProject(QgsProject.instance())
    parameters = {
        "url": f"{catalog['base']}/points/collection.json",
        "buffer:result": "memory:",
    }
    results, ok = model.run(parameters, context, QgsProcessingFeedback(False))
    assert ok
    layer = context.takeResultLayer(results["buffer:result"])
    assert layer.featureCount() == 200
    assert layer.geometryType() == 2
    # The first step stays off the map.
    assert "load" not in str(context.layersToLoadOnCompletion())
    assert len(context.layersToLoadOnCompletion()) <= 1


def test_the_layer_loads_into_the_project_on_request(tools, catalog):
    algorithm = QgsApplication.processingRegistry().createAlgorithmById(LOAD)
    for add in (True, False):
        context = QgsProcessingContext()
        context.setProject(QgsProject.instance())
        parameters = {"COLLECTION": f"{catalog['base']}/points/collection.json", "ADD": add}
        results, ok = algorithm.run(parameters, context, QgsProcessingFeedback(False))
        assert ok
        assert (results["OUTPUT"] in context.layersToLoadOnCompletion()) is add


def test_the_tools_work_before_the_window_opens(processing, catalog):
    """A script and qgis_process use the plugin without its window, and without an iface."""
    plugin = portolan_registry_qgis.classFactory(None)
    plugin.initProcessing()
    url = f"{catalog['base']}/points/collection.json"
    layer = processing.run(LOAD, {"COLLECTION": url, "FORMAT": FORMATS["pmtiles"]})["OUTPUT"]
    assert layer.isValid()
    assert plugin.window is None
    registry = QgsApplication.processingRegistry()
    assert registry.providerById("portolan") is not None
    plugin.server.stop()
    registry.removeProvider(plugin.provider)


def test_a_result_survives_the_sweep(tools, catalog):
    layer = tools(LOAD, f"{catalog['base']}/points/collection.json")["OUTPUT"]
    path = Path(layer.source().split("|")[0])
    parquet_layer.sweep()
    assert path.exists()
    assert sum(1 for _ in layer.getFeatures()) == 200
    del layer
    gc.collect()
    parquet_layer.sweep()
    assert not path.exists()


# ---------- download ----------


def test_download_saves_the_catalog_layout(tools, catalog, tmp_path):
    url = f"{catalog['base']}/points/collection.json"
    found = tools(DOWNLOAD, url, FOLDER=str(tmp_path))
    assert found["FAILED"] == 0
    assert (tmp_path / "points" / "collection.json").is_file()
    assert (tmp_path / "points.parquet").read_bytes() == (
        catalog["root"] / "points.parquet"
    ).read_bytes()
    again = tools(DOWNLOAD, url, FOLDER=str(tmp_path))
    # The catalog gives no size for the documents and the icon, so they download again.
    assert again["SKIPPED"] == found["DOWNLOADED"] - again["DOWNLOADED"]
    assert again["SKIPPED"] >= 6


def test_download_to_a_temporary_folder_keeps_the_names(tools, catalog, tmp_path):
    url = f"{catalog['base']}/points/collection.json"
    kept = tools(DOWNLOAD, url, FOLDER=str(tmp_path))
    found = tools(DOWNLOAD, url, FOLDER="TEMPORARY_OUTPUT")
    assert (found["DOWNLOADED"], found["FAILED"]) == (kept["DOWNLOADED"], kept["FAILED"])
    folder = Path(found["FOLDER"])
    names = {file.relative_to(folder) for file in folder.rglob("*") if file.is_file()}
    assert names == {file.relative_to(tmp_path) for file in tmp_path.rglob("*") if file.is_file()}


def test_download_replaces_a_damaged_file(tools, catalog, tmp_path):
    (tmp_path / "points.parquet").write_bytes(b"partial")
    tools(DOWNLOAD, f"{catalog['base']}/points/collection.json", FOLDER=str(tmp_path))
    assert (tmp_path / "points.parquet").stat().st_size > 1000


def test_load_says_when_the_area_does_not_fit_the_file(tools, catalog, monkeypatch):
    # An area at a pole has no box in most projected CRSs, so the whole file loads.
    monkeypatch.setattr(parquet_layer, "file_bbox", lambda *_args: None)
    layer = tools(LOAD, f"{catalog['base']}/points/collection.json", EXTENT=WEST)["OUTPUT"]
    assert layer.featureCount() == 200
    (warning,) = tools.feedback.warnings
    assert "The area of interest does not fit the CRS" in warning


def test_load_says_which_of_several_files_it_loads(tools, catalog):
    # The address points of the United States loaded as Alaska, with no word about it.
    folder = catalog["root"] / "states"
    folder.mkdir(exist_ok=True)
    media = "application/vnd.apache.parquet"
    assets = {
        name: {"href": "../points.parquet", "title": name, "type": media, "roles": ["data"]}
        for name in ("Alaska", "Texas")
    }
    collection = make_collection("states", title="Addresses", assets=assets)
    (folder / "collection.json").write_text(json.dumps(collection))
    tools(LOAD, f"{catalog['base']}/states/collection.json")
    (warning,) = tools.feedback.warnings
    assert warning == "Addresses has 2 GeoParquet files. The layer holds only Alaska."


def _broken_scenes(catalog, name, keys):
    """Write a collection whose items ``keys`` exist, and whose item "gone" does not."""
    folder = catalog["root"] / name
    folder.mkdir(exist_ok=True)
    media = "image/tiff; application=geotiff; profile=cloud-optimized"
    for key in keys:
        asset = {"href": f"../tiles/{key}/{key}.tif", "type": media, "roles": ["data"]}
        item = make_item(key, [11, 44, 13, 45], assets={"data": asset})
        (folder / f"{key}.json").write_text(json.dumps(item))
    links = [f"./{key}.json" for key in (*keys, "gone")]
    (folder / "collection.json").write_text(json.dumps(make_collection(name, links)))
    return f"{catalog['base']}/{name}/collection.json"


def test_load_says_when_an_item_cannot_be_read(tools, catalog):
    layer = tools(LOAD, _broken_scenes(catalog, "partial", ["a"]))["OUTPUT"]
    assert layer.isValid()
    (warning,) = tools.feedback.warnings
    assert "Could not read 1 document" in warning
    assert "gone.json" in warning
    with pytest.raises(QgsProcessingException, match="Could not read 1 document"):
        tools(LOAD, _broken_scenes(catalog, "lost", []))


def test_an_empty_area_is_no_failed_search(tools, catalog):
    # The index is gone, so the tool reads each item, and finds none in the area.
    url = _broken_scenes(catalog, "unlisted", ["a"])
    path = catalog["root"] / "unlisted" / "collection.json"
    collection = json.loads(path.read_text())
    collection["links"] = [link for link in collection["links"] if "gone" not in link["href"]]
    index = {"href": "./gone.parquet", "type": "application/vnd.apache.parquet"}
    collection["assets"] = {"items": {**index, "roles": ["collection-mirror"]}}
    path.write_text(json.dumps(collection))
    with pytest.raises(QgsProcessingException, match="lies in the chosen area"):
        tools(LOAD, url, EXTENT="0,1,0,1 [EPSG:4326]")


def test_load_says_which_image_the_mosaic_leaves_out(tools, catalog):
    url = _broken_scenes(catalog, "blurred", ["a", "b"])
    item = catalog["root"] / "blurred" / "b.json"
    item.write_text(item.read_text().replace("b/b.tif", "b/missing.tif"))
    tools(LOAD, url)
    left_out = [text for text in tools.feedback.warnings if "The mosaic left out" in text]
    assert len(left_out) == 1
    assert "missing.tif" in left_out[0]


def test_load_says_when_the_search_stops_early(tools, catalog, monkeypatch):
    monkeypatch.setattr(mosaic, "MAX_DOCUMENTS", 2)
    tools(LOAD, _broken_scenes(catalog, "many", ["a", "b"]))
    assert any("Read the first 2 documents" in text for text in tools.feedback.warnings)


def test_load_names_the_one_image_it_loads(tools, catalog):
    folder = catalog["root"] / "years"
    folder.mkdir(exist_ok=True)
    media = "image/tiff; application=geotiff; profile=cloud-optimized"
    assets = {
        name: {"href": f"../points/relief.tif?{name}", "title": name, "type": media, "roles": roles}
        for name, roles in (("2022", ["data"]), ("2023", ["data"]), ("Small", ["overview"]))
    }
    collection = make_collection("years", title="Forests", assets=assets)
    (folder / "collection.json").write_text(json.dumps(collection))
    tools(LOAD, f"{catalog['base']}/years/collection.json")
    (warning,) = tools.feedback.warnings
    assert warning.startswith("Forests has 2 ")
    assert warning.endswith(" files. The layer holds only 2022.")


def test_download_says_when_it_cannot_write_the_geopackage(tools, catalog, tmp_path, monkeypatch):
    def full(*_args):
        message = "No space left on device"
        raise OSError(message)

    monkeypatch.setattr(shutil, "move", full)
    url = f"{catalog['base']}/points/collection.json"
    tools(DOWNLOAD, url, EXTENT=WEST, FOLDER=str(tmp_path))
    (warning,) = [text for text in tools.feedback.warnings if "No space left" in text]
    assert "Could not write the GeoPackage" in warning
    assert "DuckDB" not in warning


def test_a_table_loads_whole_with_no_word_about_the_area(tools, catalog):
    folder = catalog["root"] / "codes"
    folder.mkdir(exist_ok=True)
    media = "application/vnd.apache.parquet"
    asset = {"href": "../table/plain.parquet", "type": media, "roles": ["data"]}
    (folder / "collection.json").write_text(
        json.dumps(make_collection("codes", assets={"data": asset}))
    )
    layer = tools(LOAD, f"{catalog['base']}/codes/collection.json", EXTENT=WEST)["OUTPUT"]
    assert layer.featureCount() > 0
    assert tools.feedback.warnings == []


def test_a_mirror_stands_in_for_a_glob_without_item_links(tools, catalog):
    folder = catalog["root"] / "mirrored"
    folder.mkdir(exist_ok=True)
    media = "application/vnd.apache.parquet"
    assets = {
        "glob": {"href": "./*/part.parquet", "type": media, "roles": ["data"]},
        "mirror": {
            "href": "../tiles/items.parquet",
            "type": media,
            "roles": ["collection-mirror"],
        },
    }
    collection = make_collection("mirrored", assets=assets)
    (folder / "collection.json").write_text(json.dumps(collection))
    # The mirror lists COGs only, so the search runs and finds no table.
    with pytest.raises(QgsProcessingException, match="has a GeoParquet file"):
        tools(LOAD, f"{catalog['base']}/mirrored/collection.json", FORMAT=FORMATS["parquet"])


def test_a_failed_download_keeps_the_earlier_copy(tools, catalog, tmp_path):
    root, base = catalog["root"], catalog["base"]
    assets = {"gone": {"href": "./gone.csv", "type": "text/csv", "roles": ["data"]}}
    (root / "earlier").mkdir(exist_ok=True)
    collection = make_collection("earlier", license="CC0-1.0", assets=assets)
    (root / "earlier" / "collection.json").write_text(json.dumps(collection))
    (tmp_path / "gone.csv").write_text("an earlier copy")
    found = tools(DOWNLOAD, f"{base}/earlier/collection.json", FOLDER=str(tmp_path))
    assert found["FAILED"] == 1
    assert (tmp_path / "gone.csv").read_text() == "an earlier copy"
    assert not list(tmp_path.glob("*.part*"))


def test_a_cancel_stops_a_download_in_flight(iface, tmp_path):
    arrived, release = threading.Event(), threading.Event()

    class Stalled(BaseHTTPRequestHandler):
        def do_GET(self):
            arrived.set()
            release.wait(20)

        def log_message(self, *_args):
            """Keep the test output clean."""

    (tmp_path / "slow.bin").write_text("an earlier copy")
    with serve(Stalled) as server:
        slow = PlannedFile(f"{base_url(server)}/slow.bin", "slow.bin")
        began = time.monotonic()
        report = download_files(tmp_path, [slow], parquet_query.Watch(arrived.is_set))
        took = time.monotonic() - began
        release.set()
    assert took < 10
    assert report.cancelled
    assert (report.downloaded, report.failed) == ([], [])
    assert (tmp_path / "slow.bin").read_text() == "an earlier copy"


def test_download_clips_to_the_area(tools, catalog, tmp_path):
    url = f"{catalog['base']}/points/collection.json"
    tools(DOWNLOAD, url, FOLDER=str(tmp_path), EXTENT=WEST)
    assert not (tmp_path / "points.parquet").exists()
    layer = QgsVectorLayer(str(tmp_path / "points.gpkg"), "clipped", "ogr")
    assert layer.featureCount() == 101


def test_download_leaves_out_the_items_outside_the_area(tools, catalog, tmp_path):
    url = f"{catalog['base']}/tiles/collection.json"
    tools(DOWNLOAD, url, FOLDER=str(tmp_path), EXTENT="10.9,11.5,43.9,44.7 [EPSG:4326]")
    assert [path.name for path in tmp_path.rglob("*.tif")] == ["a.tif"]


def test_download_counts_the_files_that_fail(tools, catalog, tmp_path):
    root, base = catalog["root"], catalog["base"]
    assets = {
        "gone": {"href": "./gone.csv", "type": "text/csv", "roles": ["data"]},
        "bad": {
            "href": "../table/points.csv",
            "type": "text/csv",
            "roles": ["data"],
            "file:checksum": "1220" + "00" * 32,
        },
        "odd": {
            "href": "../table/plain.csv",
            "type": "text/csv",
            "roles": ["data"],
            "file:checksum": "zz",
        },
    }
    (root / "holes").mkdir(exist_ok=True)
    collection = make_collection("holes", license="CC0-1.0", assets=assets)
    (root / "holes" / "collection.json").write_text(json.dumps(collection))
    found = tools(DOWNLOAD, f"{base}/holes/collection.json", FOLDER=str(tmp_path))
    assert (found["DOWNLOADED"], found["FAILED"]) == (2, 2)
    reasons = " ".join(tools.feedback.warnings)
    assert "gone.csv" in reasons
    assert "do not match file:checksum" in reasons
    with pytest.raises(QgsProcessingException, match="Could not read"):
        tools(DOWNLOAD, f"{base}/missing.json", FOLDER=str(tmp_path))


def test_download_counts_the_documents_it_cannot_read(tools, catalog, tmp_path):
    folder = catalog["root"] / "torn"
    folder.mkdir(exist_ok=True)
    collection = make_collection("torn", ["./gone.json"])
    (folder / "collection.json").write_text(json.dumps(collection))
    found = tools(DOWNLOAD, f"{catalog['base']}/torn/collection.json", FOLDER=str(tmp_path))
    assert (found["DOWNLOADED"], found["FAILED"]) == (1, 1)
    assert "gone.json" in tools.feedback.warnings[0]


@pytest.mark.parametrize("name", [LOAD, DOWNLOAD])
def test_a_cancelled_run_gives_no_result(tools, catalog, tmp_path, name, monkeypatch):
    """The user cancels after the collection opens."""
    opened = blocking.open_dataset

    def open_then_cancel(*args):
        dataset = opened(*args)
        tools.feedback.cancel()
        return dataset

    monkeypatch.setattr(blocking, "open_dataset", open_then_cancel)
    algorithm = QgsApplication.processingRegistry().createAlgorithmById(name)
    parameters = {"COLLECTION": f"{catalog['base']}/tiles/collection.json"}
    if name == DOWNLOAD:
        parameters["FOLDER"] = str(tmp_path)
    results, _ok = algorithm.run(parameters, QgsProcessingContext(), tools.feedback)
    assert results == {}
    assert not list(tmp_path.rglob("*.tif"))
