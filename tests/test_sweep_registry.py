from __future__ import annotations

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from http.server import SimpleHTTPRequestHandler

import pytest

from portolan_registry_qgis.core import parquet_query, registry
from portolan_registry_qgis.core.mirror import UnresolvedHrefError
from portolan_registry_qgis.core.stac import read_document
from scripts import sweep_registry
from tests.loopback import base_url, serve
from tests.points import write_points


@pytest.mark.parametrize(
    ("catalog_exists", "catalog_warnings", "status"),
    [(True, True, 0), (False, True, 0), (False, False, 1)],
)
def test_sweep_reports_downstream_catalog_findings(
    tmp_path, monkeypatch, catalog_exists, catalog_warnings, status
):
    export = {
        "type": "Catalog",
        "links": [{"rel": "child", "href": "catalog.json", "portolan_registry:id": "sample"}],
    }
    (tmp_path / "export.json").write_text(json.dumps(export))
    if catalog_exists:
        (tmp_path / "catalog.json").write_text(json.dumps({"type": "Catalog", "links": []}))
    monkeypatch.setattr(parquet_query, "connection", lambda: None)
    out = tmp_path / "report"
    with serve(partial(SimpleHTTPRequestHandler, directory=tmp_path)) as server:
        monkeypatch.setattr(registry, "REGISTRY_URL", f"{base_url(server)}/export.json")
        args = ["--out", str(out), "--only", "sample"]
        if catalog_warnings:
            args.insert(0, "--catalog-warnings")
        assert sweep_registry.main(args) == status
    failures = [row for row in json.loads((out / "sweep.json").read_text()) if not row["ok"]]
    if catalog_exists:
        assert failures == []
    else:
        assert [row["check"] for row in failures] == ["read"]
        assert "HTTP Error 404" in (out / "sweep.md").read_text()


@pytest.mark.parametrize(
    ("document", "message"),
    [
        ({}, "invalid catalog list"),
        ({"type": "Catalog", "links": []}, "no readable catalog links"),
    ],
)
def test_unreadable_registry_export_fails_with_catalog_warnings(
    tmp_path, monkeypatch, document, message
):
    (tmp_path / "export.json").write_text(json.dumps(document))
    with serve(partial(SimpleHTTPRequestHandler, directory=tmp_path)) as server:
        monkeypatch.setattr(registry, "REGISTRY_URL", f"{base_url(server)}/export.json")
        with pytest.raises(registry.RegistryError, match=message):
            sweep_registry.main(["--catalog-warnings", "--out", str(tmp_path / "report")])


def test_unexpected_check_error_propagates():
    def crash():
        raise RuntimeError

    with pytest.raises(RuntimeError):
        sweep_registry.Sweep("sample", 1, None).record("catalog.json", "read", crash)


def _yearly_mirror(con, path, years):
    """Write a stac-geoparquet mirror of one global COG for each year in ``years``."""
    selects = [
        f"SELECT 'extent-{year}' AS id, "
        "{'xmin': -180.0::DOUBLE, 'ymin': -39.0::DOUBLE, 'xmax': 180.0::DOUBLE, "
        "'ymax': 35.0::DOUBLE} AS bbox, "
        f"{{'data': {{'href': 'https://x.test/extent-{year}.tif', "
        "'type': 'image/tiff; application=geotiff', 'roles': ['data']}} AS assets, "
        f"TIMESTAMPTZ '{year}-01-01 00:00:00+00' AS start_datetime, "
        f"TIMESTAMPTZ '{year}-12-31 23:59:59+00' AS end_datetime"
        for year in years
    ]
    con.execute(f"COPY ({' UNION ALL '.join(selects)}) TO '{path}' (FORMAT parquet)")


def _collection():
    return read_document(
        {"type": "Collection", "id": "extent", "links": []}, "https://x.test/collection.json"
    )


def test_one_layer_keeps_the_latest_date_and_probes_its_file(tmp_path, monkeypatch):
    pytest.importorskip("duckdb")
    path = tmp_path / "items.parquet"
    _yearly_mirror(parquet_query.connection(), path, (2019, 2020, 2021))
    sweep = sweep_registry.Sweep("sample", 1, parquet_query.connection())
    probed = []

    def probe(url, kind):
        probed.append((url, kind))
        return "ok"

    monkeypatch.setattr(sweep, "probe", probe)

    detail = sweep.one_layer(_collection(), str(path))

    assert detail == "3 files, 3 dates, kept 2021; first file ok"
    assert probed == [("https://x.test/extent-2021.tif", "cog")]


@pytest.mark.parametrize(
    ("select", "error"),
    [
        pytest.param(
            "SELECT 'x' AS id, {'xmin': 0.0, 'ymin': 0.0, 'xmax': 1.0, 'ymax': 1.0} AS bbox, "
            "{'a': {'href': 'README.md'}} AS assets",
            "no item file",
            id="no-files",
        ),
        pytest.param("SELECT 1 AS id", "no bbox or assets column", id="no-bbox"),
    ],
)
def test_one_layer_fails_for_a_mirror_without_files(tmp_path, select, error):
    pytest.importorskip("duckdb")
    path = tmp_path / "items.parquet"
    parquet_query.connection().execute(f"COPY ({select}) TO '{path}' (FORMAT parquet)")
    sweep = sweep_registry.Sweep("sample", 1, parquet_query.connection())
    document = _collection()

    sweep.record(document.href, "one layer", lambda: sweep.one_layer(document, str(path)))

    assert sweep.results[-1].ok is False
    assert error in sweep.results[-1].detail


def test_one_layer_notes_the_walk_for_nested_item_relative_hrefs(tmp_path):
    # The rows give no self link, and the items sit below a year catalog.
    pytest.importorskip("duckdb")
    path = tmp_path / "items.parquet"
    parquet_query.connection().execute(
        "COPY (SELECT 'x' AS id, {'xmin': 0.0::DOUBLE, 'ymin': 0.0::DOUBLE, "
        "'xmax': 1.0::DOUBLE, 'ymax': 1.0::DOUBLE} AS bbox, "
        "{'data': {'href': './x.tif', 'type': 'image/tiff; application=geotiff', "
        f"'roles': ['data']}}}} AS assets) TO '{path}' (FORMAT parquet)"
    )
    sweep = sweep_registry.Sweep("sample", 1, parquet_query.connection())
    with serve(partial(SimpleHTTPRequestHandler, directory=tmp_path)) as server:
        base = base_url(server)
        years = read_document(
            {"type": "Collection", "id": "c", "links": [{"rel": "child", "href": "./2020/c.json"}]},
            f"{base}/collection.json",
        )
        mirror = f"{base}/items.parquet"
        sweep.record(years.href, "one layer", lambda: sweep.one_layer(years, mirror))

    assert sweep.results[-1].ok is True
    assert sweep.results[-1].detail.startswith("the plugin walks the items: ")


class _QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, format, *args):
        pass


def test_load_full_data_check_reads_the_file_with_geometry(tmp_path):
    pytest.importorskip("duckdb")
    con = parquet_query.connection()
    labels = tmp_path / "metadata.parquet"
    con.execute(f"COPY (SELECT 'P12' AS code, 'Edad' AS label) TO '{labels}' (FORMAT parquet)")
    write_points(con, tmp_path / "radios.parquet", "'n' || i AS name")
    raw = {
        "type": "Collection",
        "id": "2022",
        "links": [],
        "table:columns": [{"name": "geometry", "type": "binary"}],
        "assets": {
            name: {"href": f"./{name}.parquet", "type": "application/x-parquet"}
            for name in ("metadata", "radios")
        },
    }
    handler = partial(_QuietHandler, directory=str(tmp_path))
    with serve(handler) as server:
        url = f"{base_url(server)}/collection.json"
        sweep = sweep_registry.Sweep("census", 1, con)
        sweep.targets(read_document(raw, url))
    [result] = sweep.results
    assert result.check == "load parquet"
    assert result.ok
    assert result.detail.startswith("geometry='geometry'")


def _two_collections(tmp_path):
    """Write a catalog with collections a and b, neither with data nor a thumbnail."""
    links = [{"rel": "child", "href": f"{name}/collection.json"} for name in ("a", "b")]
    (tmp_path / "catalog.json").write_text(json.dumps({"type": "Catalog", "links": links}))
    for name in ("a", "b"):
        (tmp_path / name).mkdir()
        collection: dict[str, object] = {"type": "Collection", "id": name, "links": []}
        (tmp_path / name / "collection.json").write_text(json.dumps(collection))


def _entry(server):
    """Return the registry entry of the catalog that ``server`` serves."""
    link = {"rel": "child", "href": "catalog.json", "portolan_registry:id": "sample"}
    export = {"type": "Catalog", "links": [link]}
    [entry] = registry.parse_registry(export, f"{base_url(server)}/export.json")
    return entry


def test_sweep_checks_the_documents_of_a_catalog_at_once(tmp_path, monkeypatch):
    _two_collections(tmp_path)
    # Each collection check waits for the other, so checks in sequence break the barrier.
    barrier = threading.Barrier(2, timeout=10)
    check = sweep_registry.Sweep.check

    def meet(self, document, raw):
        if document.kind == "collection":
            barrier.wait()
        check(self, document, raw)

    monkeypatch.setattr(sweep_registry.Sweep, "check", meet)
    with serve(partial(_QuietHandler, directory=str(tmp_path))) as server:
        entry = _entry(server)
        with ThreadPoolExecutor(2) as checks:
            results = sweep_registry.sweep_catalog(entry, 10, None, checks)
    collections = [r.document.rsplit("/", 2)[-2] for r in results]
    assert collections == ["a", "a", "b", "b"]
    assert [r.check for r in results] == ["no data", "thumbnail"] * 2


def test_an_unexpected_error_in_a_document_check_propagates(tmp_path, monkeypatch):
    _two_collections(tmp_path)

    def crash(self, document, raw):
        raise RuntimeError

    monkeypatch.setattr(sweep_registry.Sweep, "check", crash)
    with serve(partial(_QuietHandler, directory=str(tmp_path))) as server:
        entry = _entry(server)
        with ThreadPoolExecutor(2) as checks, pytest.raises(RuntimeError):
            sweep_registry.sweep_catalog(entry, 10, None, checks)


def test_mirror_listings_wait_for_a_free_slot(monkeypatch):
    slots = threading.BoundedSemaphore(2)
    pair = threading.Barrier(2, timeout=10)
    lock = threading.Lock()
    active, peak = [0], [0]

    def listing(*args, **kwargs):
        with lock:
            active[0] += 1
            peak[0] = max(peak[0], active[0])
        # Two listings meet here. A third that does not wait for a slot raises the peak.
        pair.wait()
        threading.Event().wait(0.2)
        with lock:
            active[0] -= 1
        msg = "nested"
        raise UnresolvedHrefError(msg)

    monkeypatch.setattr(sweep_registry, "mirror_files", listing)
    sweeps = [sweep_registry.Sweep("sample", 1, None, slots) for _ in range(4)]
    with ThreadPoolExecutor(4) as pool:
        details = list(pool.map(lambda s: s.one_layer(_collection(), "m.parquet"), sweeps))
    assert peak[0] == 2
    assert details == ["the plugin walks the items: nested"] * 4


def test_no_mirror_workers_is_an_error(capsys):
    with pytest.raises(SystemExit):
        sweep_registry.main(["--mirror-workers", "0"])
    assert "at least 1" in capsys.readouterr().err
