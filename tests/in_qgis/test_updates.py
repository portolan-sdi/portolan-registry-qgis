"""The download record that each kind of download writes, and what a check makes of it."""

from __future__ import annotations

import builtins
import io
import pathlib
import shutil
import time
from dataclasses import replace
from types import SimpleNamespace
from typing import Any, cast

import pytest
from qgis.core import QgsProject, QgsVectorLayer
from qgis.PyQt.QtWidgets import QFileDialog, QMessageBox

from portolan_registry_qgis.core import download, manifest
from portolan_registry_qgis.core.download import PlannedFile
from portolan_registry_qgis.core.manifest import MANIFEST_NAME, Request, Status
from portolan_registry_qgis.core.parquet_query import Watch
from portolan_registry_qgis.gui import refresh as refresh_module
from portolan_registry_qgis.gui import sql_prompt
from portolan_registry_qgis.gui import updates as window_module
from portolan_registry_qgis.gui.tasks import TaskController
from portolan_registry_qgis.gui.widgets import DETAIL_ROLE
from portolan_registry_qgis.qgis_io import clipped, credit, downloader, parquet_layer, updates
from portolan_registry_qgis.qgis_io.downloader import (
    DownloadJob,
    download_files,
    record_report,
)
from portolan_registry_qgis.qgis_io.network import QtExecutor
from tests.in_qgis import test_processing
from tests.in_qgis.conftest import CSV, data, publish, wait_for

OLD = b"old copy"
DOWNLOAD = test_processing.DOWNLOAD


def _known(folder):
    """Return the download record of ``folder``, which must exist."""
    known = manifest.read(folder)
    assert known is not None
    return known


def _source(layer):
    """Return the file that ``layer`` reads, which must be a local file."""
    path = parquet_layer.source_path(layer)
    assert path is not None
    return path


def _opened_window(iface):
    """Return the update window, which must open."""
    window = window_module.check_download(iface)
    assert window is not None
    return window


# The fixtures of the Processing tests.
processing, tools = test_processing.processing, test_processing.tools


def _with_job(folder, files):
    reports: list[object] = []
    job = DownloadJob(folder, files)
    job.finished.connect(reports.append)
    job.start()
    wait_for(lambda: reports, timeout=60)
    return reports[0]


def _blocking(folder, files):
    return download_files(folder, files, Watch())


@pytest.fixture(params=[_with_job, _blocking], ids=["window", "processing"])
def fetch(request, processing):
    """Download files as the window does, and as the Processing tool does."""
    return request.param


@pytest.fixture
def source(catalog):
    """Return the plan of one file that has a size and an update time, but no checksum."""
    size = (catalog["root"] / "points.pmtiles").stat().st_size
    url = f"{catalog['base']}/points.pmtiles"
    return PlannedFile(url, "points.pmtiles", size, updated="2026")


def _request(catalog):
    return Request(catalog["url"], catalog["url"])


def _statuses(folder, request, files):
    record = _known(folder)
    found = manifest.compare(
        record, request, files, lambda path: (folder / path).exists(), complete=True
    )
    return {path: status for path, (status, _planned) in found.items()}


def _only(folder, *names):
    """Return whether ``folder`` holds ``names`` and no temporary file."""
    return sorted(path.name for path in folder.iterdir()) == sorted(names)


def test_a_new_download_is_current(catalog, tmp_path, fetch, source):
    request = _request(catalog)
    record_report(tmp_path, request, fetch(tmp_path, [source]))
    assert _statuses(tmp_path, request, [source]) == {"points.pmtiles": Status.CURRENT}
    later = replace(source, updated="2027")
    assert _statuses(tmp_path, request, [later]) == {"points.pmtiles": Status.CHANGED}
    assert _only(tmp_path, "points.pmtiles", MANIFEST_NAME)


def test_a_file_skipped_for_its_size_is_unknown(catalog, tmp_path, fetch, source):
    (tmp_path / source.path).write_bytes(b"x" * source.size)
    request = _request(catalog)
    report = fetch(tmp_path, [source])
    assert report.skipped == [source.path]
    record_report(tmp_path, request, report)
    assert _statuses(tmp_path, request, [source]) == {source.path: Status.UNKNOWN}


def test_a_skipped_file_keeps_its_earlier_record(catalog, tmp_path, fetch, source):
    request = _request(catalog)
    record_report(tmp_path, request, fetch(tmp_path, [source]))
    # The catalog changed the file, but kept its size. A plain download skips it.
    later = replace(source, updated="2027")
    report = fetch(tmp_path, [later])
    assert report.skipped == [source.path]
    record_report(tmp_path, request, report)
    assert _statuses(tmp_path, request, [later]) == {source.path: Status.CHANGED}


@pytest.mark.parametrize("checksum", [None, "zz"], ids=["size only", "unreadable checksum"])
def test_replace_ignores_the_old_copy(tmp_path, fetch, source, checksum):
    (tmp_path / source.path).write_bytes(b"x" * source.size)
    report = fetch(tmp_path, [replace(source, checksum=checksum, replace=True)])
    assert report.downloaded == [source.path]
    assert (tmp_path / source.path).read_bytes()[:7] == b"PMTiles"


@pytest.mark.parametrize("fault", ["missing", "checksum"])
def test_a_failed_update_keeps_the_old_copy(catalog, tmp_path, fetch, source, fault):
    (tmp_path / source.path).write_bytes(OLD)
    bad = {
        "missing": replace(source, url=f"{catalog['base']}/none.pmtiles"),
        "checksum": replace(source, checksum="1220" + "00" * 32),
    }[fault]
    report = fetch(tmp_path, [replace(bad, replace=True)])
    assert [path for path, _reason in report.failed] == [source.path]
    assert (report.downloaded, report.complete) == ([], [])
    assert (tmp_path / source.path).read_bytes() == OLD
    record_report(tmp_path, _request(catalog), report)
    assert _only(tmp_path, source.path)


def test_a_damaged_record_is_replaced(processing, catalog, tmp_path, source):
    (tmp_path / MANIFEST_NAME).write_text("{")
    record_report(tmp_path, _request(catalog), _blocking(tmp_path, [source]))
    assert set(_known(tmp_path).files) == {source.path}


def test_a_folder_that_takes_no_record_does_not_stop_the_download(
    processing, catalog, tmp_path, source, monkeypatch
):
    def full(*_args):
        raise OSError(28, "disk full")

    logged: list[str] = []
    monkeypatch.setattr(downloader, "write_manifest", full)
    monkeypatch.setattr(downloader, "log", logged.append)
    record_report(tmp_path, _request(catalog), _blocking(tmp_path, [source]))
    assert "disk full" in logged[0]
    assert _only(tmp_path, source.path)


def _clip(catalog, folder):
    from qgis.core import QgsCoordinateReferenceSystem, QgsProject, QgsRectangle

    from portolan_registry_qgis.core.stac import Asset

    url = f"{catalog['base']}/points.parquet"
    asset = Asset("data", url, None, None, ("data",), None, None, "parquet", updated="2026")
    limits = parquet_layer.Limits(
        QgsRectangle(11.095, 44.0, 11.305, 45.0), QgsCoordinateReferenceSystem("EPSG:4326")
    )
    target = clipped.clipped_target(folder, asset, catalog["url"])
    context = QgsProject.instance().transformContext()
    return asset, target, clipped.write_clipped(asset, target, limits, context, Watch())


def test_a_clipped_download_can_be_repeated(catalog, tmp_path):
    asset, target, prepared = _clip(catalog, tmp_path)
    # The fixed time of a copy stays in the scratch folder.
    assert time.time() - target.stat().st_mtime < 60
    request = _request(catalog)
    clipped.record_clipped(tmp_path, target, request, asset, prepared)
    ((path, record),) = _known(tmp_path).files.items()
    assert path == "points.gpkg"
    planned = replace(download.planned_asset(asset, request.root), path=path)
    assert _statuses(tmp_path, request, [planned]) == {path: Status.CURRENT}
    assert record.clip is not None
    saved = parquet_layer.SavedCopy(**record.clip)
    again = parquet_layer.restore(saved, saved.query())
    assert again.written.features == prepared.written.features == 21
    parquet_layer.discard_path(again.path)


def test_a_clipped_update_that_fails_keeps_the_old_copy(catalog, tmp_path, monkeypatch):
    target = tmp_path / "points.gpkg"
    target.write_bytes(OLD)

    def cut_off(_source, part):
        with pathlib.Path(part).open("wb") as file:
            file.write(b"half")
        raise OSError(28, "disk full")

    monkeypatch.setattr(shutil, "move", cut_off)
    with pytest.raises(clipped.TargetError, match="disk full"):
        _clip(catalog, tmp_path)
    assert target.read_bytes() == OLD
    assert _only(tmp_path, target.name)


# ---------- the check and the update ----------

WEST = "10.995,12.001,43.9,45.1 [EPSG:4326]"
OLD_TIME, NEW_TIME = "2026-01-01T00:00:00Z", "2026-06-01T00:00:00Z"


def _publish(catalog, name, files, updated):
    """Publish a collection of CSV files, and return its URL. ``files`` maps a name to a text."""
    folder = catalog["root"] / name
    folder.mkdir(exist_ok=True)
    assets = {}
    for key, text in files.items():
        (folder / f"{key}.csv").write_text(text)
        assets[key] = data(f"./{key}.csv", CSV, updated=updated.get(key, OLD_TIME))
        assets[key]["file:size"] = len(text)
    return publish(catalog, name, assets=assets)


def _check(folder):
    executor = QtExecutor(4)
    try:
        return updates.check(folder, _known(folder), lambda: False, executor)
    finally:
        executor.shutdown()


def _found(check):
    return {row.path.rsplit("/", 1)[-1]: row.status for row in check.rows}


def _update(folder, check, queries=None):
    rows = check.stale()
    if queries is None:
        queries = {path: saved.query() for path, saved in updates.saved_copies(rows).items()}
    context = QgsProject.instance().transformContext()
    return updates.update(folder, rows, queries, context, Watch())


@pytest.fixture
def changed(tools, catalog, tmp_path):
    """Download three files, then change one, keep one, drop one, and add one."""
    name = f"updates_{tmp_path.name}"
    first = {"same": "lon,lat\n1,1\n", "edit": "lon,lat\n2,2\n", "drop": "lon,lat\n3,3\n"}
    url = _publish(catalog, name, first, {})
    tools(DOWNLOAD, url, FOLDER=str(tmp_path))
    assert set(_found(_check(tmp_path)).values()) == {Status.CURRENT}
    # The changed file keeps its size, so only its time tells.
    second = {"same": first["same"], "edit": "lon,lat\n9,9\n", "add": "lon,lat\n4,4\n"}
    _publish(catalog, name, second, {"edit": NEW_TIME})
    return name


def test_a_check_reports_what_the_catalog_changed(changed, tmp_path, monkeypatch):
    opened = []

    def watch(real):
        def spy(file, *args, **kwargs):
            if str(file).startswith(str(tmp_path)):
                opened.append(str(file))
            return real(file, *args, **kwargs)

        return spy

    monkeypatch.setattr(builtins, "open", watch(builtins.open))
    monkeypatch.setattr(io, "open", watch(io.open))
    found = _check(tmp_path)
    assert _found(found) == {
        "same.csv": Status.CURRENT,
        "edit.csv": Status.CHANGED,
        "add.csv": Status.NEW,
        "drop.csv": Status.REMOVED,
        "collection.json": Status.CHANGED,
    }
    # The check reads the record, and no other local file.
    assert {path.rsplit("/", 1)[-1] for path in opened} <= {MANIFEST_NAME}


def test_an_update_downloads_only_the_stale_files(changed, catalog, tmp_path):
    found = _check(tmp_path)
    catalog["requests"].clear()
    report = _update(tmp_path, found)
    assert report.failed == []
    asked = {path.rsplit("/", 1)[-1] for method, path in catalog["requests"] if method == "GET"}
    assert asked == {"edit.csv", "add.csv", "collection.json"}
    (local,) = tmp_path.rglob("edit.csv")
    assert local.read_text() == "lon,lat\n9,9\n"
    # A file that the catalog dropped stays.
    assert len(list(tmp_path.rglob("drop.csv"))) == 1
    after = _found(_check(tmp_path))
    assert after.pop("drop.csv") is Status.REMOVED
    assert set(after.values()) == {Status.CURRENT}


def test_a_deleted_file_is_missing(changed, tmp_path):
    (local,) = tmp_path.rglob("same.csv")
    local.unlink()
    assert _found(_check(tmp_path))["same.csv"] is Status.MISSING


def test_a_catalog_that_cannot_be_read_removes_nothing(changed, catalog, tmp_path):
    (catalog["root"] / changed / "collection.json").unlink()
    found = _check(tmp_path)
    assert set(_found(found).values()) == {Status.UNKNOWN}
    assert len(found.failures) == 1


def test_a_clipped_folder_is_current_and_updates(tools, catalog, tmp_path):
    folder = tmp_path / "copy"
    name = f"clip_{tmp_path.name}"
    asset = data("../points.parquet", updated=OLD_TIME)
    url = publish(catalog, name, assets={"data": asset})
    tools(DOWNLOAD, url, FOLDER=str(folder), EXTENT=WEST)
    assert set(_found(_check(folder)).values()) == {Status.CURRENT}
    copy = (catalog["root"] / "points.parquet").read_bytes()
    (catalog["root"] / name / "more.parquet").write_bytes(copy)
    more = data("./more.parquet", updated=OLD_TIME)
    publish(catalog, name, assets={"data": {**asset, "updated": NEW_TIME}, "more": more})
    found = _check(folder)
    assert _found(found)["points.gpkg"] is Status.CHANGED
    assert _found(found)["more.gpkg"] is Status.NEW
    report = _update(folder, found)
    assert report.failed == []
    for path in ("points.gpkg", "more.gpkg"):
        (written,) = folder.rglob(path)
        assert QgsVectorLayer(str(written), "clipped", "ogr").featureCount() == 101
    assert set(_found(_check(folder)).values()) == {Status.CURRENT}


def test_a_folder_holds_a_whole_and_a_clipped_copy(tools, catalog, tmp_path):
    folder = tmp_path / "copy"
    name = f"both_{tmp_path.name}"
    asset = data("../points.parquet", updated=OLD_TIME)
    url = publish(catalog, name, assets={"data": asset})
    tools(DOWNLOAD, url, FOLDER=str(folder))
    tools(DOWNLOAD, url, FOLDER=str(folder), EXTENT=WEST)
    found = _found(_check(folder))
    assert found["points.parquet"] is Status.CURRENT
    assert found["points.gpkg"] is Status.CURRENT
    publish(catalog, name, assets={"data": {**asset, "updated": NEW_TIME}})
    found = _found(_check(folder))
    assert found["points.parquet"] is Status.CHANGED
    assert found["points.gpkg"] is Status.CHANGED


def test_a_copy_that_cannot_be_placed_leaves_nothing(tmp_path):
    scratch = parquet_layer.new_path(".gpkg")
    scratch.write_bytes(b"copy")
    (tmp_path / "file").write_bytes(b"")
    prepared = SimpleNamespace(path=scratch)
    with pytest.raises(clipped.TargetError):
        clipped.place(cast("Any", prepared), tmp_path / "file" / "points.gpkg")
    assert not scratch.exists()


def test_an_update_skips_sql_that_the_user_declined(tools, catalog, tmp_path):
    name = f"sql_{tmp_path.name}"
    url = publish(catalog, name, assets={"data": data("../points.parquet", updated=OLD_TIME)})
    tools(DOWNLOAD, url, FOLDER=str(tmp_path), EXTENT=WEST)
    known = _known(tmp_path)
    (key,) = (path for path in known.files if path.endswith("points.gpkg"))
    record = known.files[key]
    assert record.clip is not None
    known.files[key] = replace(record, clip={**record.clip, "sql": "SELECT 1"})
    manifest.write(tmp_path, known)
    publish(catalog, name, assets={"data": data("../points.parquet", updated=NEW_TIME)})
    before = (tmp_path / key).read_bytes()
    report = _update(tmp_path, _check(tmp_path), queries={})
    assert key not in report.downloaded
    assert (tmp_path / key).read_bytes() == before


# ---------- the window ----------


@pytest.fixture
def opened(changed, iface, tmp_path, monkeypatch):
    """Open the window on the changed folder, as the menu does."""
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_: str(tmp_path))
    window = _opened_window(iface)
    wait_for(lambda: not window.tasks.is_busy(), timeout=60)
    yield window
    window.close()


def _listed(window):
    """Return the name and the second line of each row of the window."""
    rows = [window.files.topLevelItem(i) for i in range(window.files.topLevelItemCount())]
    return [(row.text(0).rsplit("/", 1)[-1], row.data(0, DETAIL_ROLE)[0]) for row in rows]


def test_the_window_lists_and_updates(opened, tmp_path):
    # What the update downloads comes first.
    removed = ("drop.csv", "Not in the catalog any more. Your copy stays.")
    assert _listed(opened) == [
        ("collection.json", "Changed in the catalog"),
        ("edit.csv", "Changed in the catalog"),
        ("add.csv", "New in the catalog"),
        removed,
    ]
    assert opened.title.text() == "3 files to update"
    assert opened.update_button.text() == "Update 3 files"
    opened.update_button.click()
    wait_for(lambda: not opened.tasks.is_busy(), timeout=60)
    assert opened.title.text() == "No updates found"
    assert opened.notice.text() == "3 files updated."
    assert _listed(opened) == [removed]
    assert opened.update_button.isHidden()
    (local,) = tmp_path.rglob("edit.csv")
    assert local.read_text() == "lon,lat\n9,9\n"


def test_escape_stops_the_check(changed, iface, tmp_path, monkeypatch):
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_: str(tmp_path))
    window = _opened_window(iface)
    stopped = []
    monkeypatch.setattr(window.tasks, "retire", lambda: stopped.append(True))
    window.reject()
    assert stopped
    TaskController.retire(window.tasks)


def test_the_window_tells_why_a_file_was_not_checked(changed, iface, tmp_path, monkeypatch):
    (request, *_others) = _known(tmp_path).requests.values()
    found = updates.Check((updates.Row("lost.csv", Status.UNKNOWN, request),))
    monkeypatch.setattr(updates, "check", lambda *_: found)
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_: str(tmp_path))
    window = _opened_window(iface)
    wait_for(lambda: not window.tasks.is_busy(), timeout=60)
    reason = "Not checked: the plugin did not find it in the catalog"
    assert _listed(window) == [("lost.csv", reason)]
    window.close()


def test_the_window_has_the_look_of_the_panel(opened):
    assert opened.files.verticalScrollBar().sizeHint().width() == 10
    assert opened.update_button.property("look") == "solo"


def test_the_window_says_when_all_is_current(tools, catalog, iface, tmp_path, monkeypatch):
    url = _publish(catalog, f"current_{tmp_path.name}", {"same": "lon,lat\n1,1\n"}, {})
    tools(DOWNLOAD, url, FOLDER=str(tmp_path))
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_: str(tmp_path))
    window = _opened_window(iface)
    wait_for(lambda: not window.tasks.is_busy(), timeout=60)
    assert window.title.text() == "Up to date"
    assert not window.message.isHidden()
    assert window.files.isHidden()
    window.close()


@pytest.mark.parametrize("accept", [True, False])
def test_the_update_asks_before_it_replaces_local_changes(
    changed, iface, tmp_path, monkeypatch, accept
):
    (local,) = tmp_path.rglob("edit.csv")
    local.write_text("mine")
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_: str(tmp_path))
    asked = []

    def answer(*args):
        asked.append(args[2])
        buttons = QMessageBox.StandardButton
        return buttons.Yes if accept else buttons.No

    monkeypatch.setattr(QMessageBox, "question", answer)
    window = _opened_window(iface)
    wait_for(lambda: not window.tasks.is_busy(), timeout=60)
    window.update_button.click()
    wait_for(lambda: not window.tasks.is_busy(), timeout=60)
    assert len(asked) == 1
    assert "edit.csv" in asked[0]
    assert "same.csv" not in asked[0]
    assert (local.read_text() == "mine") is not accept
    window.close()


@pytest.mark.parametrize(("text", "says"), [(None, "no download record"), ("{", "damaged")])
def test_a_folder_without_a_record(iface, tmp_path, monkeypatch, text, says):
    if text is not None:
        (tmp_path / MANIFEST_NAME).write_text(text)
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_: str(tmp_path))
    told = []
    monkeypatch.setattr(QMessageBox, "information", lambda *args: told.append(args[2]))
    assert window_module.check_download(iface) is None
    assert says in told[0]


# ---------- a layer ----------


@pytest.fixture
def plugin(iface):
    import portolan_registry_qgis

    loaded = portolan_registry_qgis.classFactory(iface)
    loaded.initGui()
    yield loaded
    loaded.unload()
    QgsProject.instance().clear()


@pytest.fixture
def layer(plugin, iface, catalog, tmp_path):
    """Add a layer that copies a GeoParquet file of its own."""
    path = catalog["root"] / f"{tmp_path.name}.parquet"
    path.write_bytes((catalog["root"] / "points.parquet").read_bytes())
    planned = parquet_layer.plan(
        f"{catalog['base']}/{path.name}", QgsProject.instance().transformContext()
    )
    added, _refused = parquet_layer.build(parquet_layer.prepare(planned), "points")
    QgsProject.instance().addMapLayer(added)
    iface.active_layer = added
    return added


def _shrink(catalog, layer, columns="*"):
    """Give the source file of ``layer`` 7 rows."""
    from portolan_registry_qgis.core import parquet_query

    con = parquet_query.connection(parquet_layer.extension_directory()).cursor()
    name = str(layer.customProperty(parquet_layer.SOURCE_PROPERTY)).rsplit("/", 1)[-1]
    source, small = catalog["root"] / "points.parquet", catalog["root"] / f"small_{name}"
    con.execute(f"COPY (SELECT {columns} FROM '{source}' LIMIT 7) TO '{small}' (FORMAT parquet)")
    small.replace(catalog["root"] / name)


def _edit(layer):
    assert layer.startEditing()
    assert layer.deleteFeature(next(layer.getFeatures()).id())
    assert layer.commitChanges()


def _texts(iface):
    return " ".join(item.text() for item in iface.bar.items())


def test_refresh_reads_the_source_again(plugin, layer, iface, catalog, tmp_path):
    assert iface.layer_actions[plugin.refresh_action] == [layer.id()]
    before, old = layer.id(), _source(layer)
    _shrink(catalog, layer)
    plugin.refresh_action.trigger()
    wait_for(lambda: layer.featureCount() == 7, timeout=60)
    assert layer.id() == before
    assert "Refreshed points: 7 features." in _texts(iface)
    # The old copy goes, and the new one goes with the layer.
    assert not old.exists()
    new = _source(layer)
    QgsProject.instance().removeMapLayer(layer.id())
    parquet_layer.sweep()
    assert not new.exists()


def _first_field(layer):
    return next(f.name() for f in layer.fields() if f.name() != "fid")


def test_refresh_keeps_the_filter(plugin, layer, iface, catalog):
    subset = f'"{_first_field(layer)}" IS NOT NULL AND "fid" <= 3'
    assert layer.setSubsetString(subset)
    old = _source(layer)
    _shrink(catalog, layer)
    plugin.refresh_action.trigger()
    wait_for(lambda: "Refreshed points: 7 features." in _texts(iface), timeout=60)
    assert layer.subsetString() == subset
    assert layer.featureCount() == 3
    assert not old.exists()


@pytest.mark.parametrize("gone", [True, False])
def test_a_project_checks_its_filter_when_it_opens(plugin, layer, catalog, tmp_path, gone):
    column = _first_field(layer)
    # The text in the filter names a column too. It is no use of that column.
    subset = f"\"{column.upper()}\" IS NOT NULL AND 'x' <> '{column}' AND 'x' <> \"y\""
    assert layer.setSubsetString(subset)
    copy = _source(layer)
    project = _reopen_project(tmp_path / "saved.qgs")
    assert not copy.exists()
    source = SimpleNamespace(customProperty=lambda _name: f"{tmp_path.name}.parquet")
    _shrink(catalog, source, f"* EXCLUDE ({column})" if gone else "*")
    assert project.read(str(tmp_path / "saved.qgs"))
    (restored,) = project.mapLayers().values()
    wait_for(lambda: not parquet_layer.needs_restore(restored), timeout=60)
    assert restored.featureCount() == 7
    assert restored.subsetString() == ("" if gone else subset)
    assert ("The filter of points does not work" in _texts(plugin.iface)) is gone


def test_a_copy_that_stays_open_is_still_unedited(layer, monkeypatch):
    assert layer.setSubsetString('"fid" > 3')
    path = _source(layer)
    unlink = pathlib.Path.unlink

    def refuse(self, *, missing_ok=False):
        if self == path:
            raise PermissionError
        unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(pathlib.Path, "unlink", refuse)
    parquet_layer.discard_path(path)
    assert path.exists()
    assert not parquet_layer.is_edited(path)


def test_a_filter_or_a_cancelled_edit_is_no_edit(plugin, layer):
    path = _source(layer)
    assert layer.setSubsetString('"fid" > 3')
    assert not parquet_layer.is_edited(path)
    assert layer.startEditing()
    assert layer.deleteFeature(next(layer.getFeatures()).id())
    assert layer.rollBack()
    assert not parquet_layer.is_edited(path)
    # SQLite can write this edit to a second file.
    before = parquet_layer.stamp(layer)
    _edit(layer)
    assert parquet_layer.is_edited(path)
    assert parquet_layer.stamp(layer) != before
    assert layer.setSubsetString("")
    assert parquet_layer.is_edited(path)


def test_a_new_column_is_an_edit(plugin, layer):
    assert layer.startEditing()
    assert layer.renameAttribute(layer.fields().count() - 1, "renamed")
    assert layer.commitChanges()
    assert parquet_layer.is_edited(_source(layer))


@pytest.mark.parametrize("start", ["", "SELECT * FROM features WHERE "])
def test_refresh_says_when_the_filter_fails(plugin, layer, catalog, start):
    column = _first_field(layer)
    assert layer.setSubsetString(f'{start}"{column}" IS NOT NULL')
    _shrink(catalog, layer, f"* EXCLUDE ({column})")
    plugin.refresh_action.trigger()
    wait_for(lambda: "The filter of points does not work" in _texts(plugin.iface), timeout=60)
    assert layer.subsetString() == ""
    assert layer.featureCount() == 7


@pytest.mark.parametrize("start", ["", "SELECT * FROM features WHERE "])
def test_refresh_keeps_a_filter_with_a_text_in_double_quotes(plugin, layer, catalog, start):
    subset = f'{start}"{_first_field(layer)}" <> "school"'
    assert layer.setSubsetString(subset)
    _shrink(catalog, layer)
    plugin.refresh_action.trigger()
    wait_for(lambda: "Refreshed points: 7 features." in _texts(plugin.iface), timeout=60)
    assert layer.subsetString() == subset
    assert layer.featureCount() == 7


@pytest.mark.parametrize("accept", [True, False])
def test_refresh_asks_before_it_drops_edits(plugin, layer, catalog, monkeypatch, accept):
    asked = []

    def answer(_iface, name):
        asked.append(name)
        return accept

    monkeypatch.setattr(refresh_module, "_may_discard", answer)
    _edit(layer)
    old = _source(layer)
    _shrink(catalog, layer)
    plugin.refresh_action.trigger()
    assert asked == ["points"]
    if accept:
        wait_for(lambda: layer.featureCount() == 7, timeout=60)
        assert not old.exists()
    else:
        assert layer.featureCount() == 199
        assert _source(layer) == old


def test_refresh_waits_for_an_open_edit(plugin, layer, iface):
    layer.startEditing()
    plugin.refresh_action.trigger()
    assert "Save or cancel the edits in points" in _texts(iface)
    assert layer.isEditable()
    layer.rollBack()


def test_an_edit_during_a_refresh_stops_it(plugin, layer, iface, monkeypatch):
    real = parquet_layer.restore

    def slow(*args, **kwargs):
        prepared = real(*args, **kwargs)
        time.sleep(1)
        return prepared

    monkeypatch.setattr(parquet_layer, "restore", slow)
    plugin.refresh_action.trigger()
    _edit(layer)
    wait_for(lambda: "changed during the refresh" in _texts(iface), timeout=60)
    assert layer.featureCount() == 199


def test_a_refresh_that_fails_keeps_the_layer(plugin, layer, iface, monkeypatch):
    real = parquet_layer.restore

    def damaged(*args, **kwargs):
        prepared = real(*args, **kwargs)
        prepared.path.write_bytes(b"not a GeoPackage")
        return prepared

    monkeypatch.setattr(parquet_layer, "restore", damaged)
    layer.setCustomProperty(credit.FILES_PROPERTY, '[{"href": "x", "updated": "2026"}]')
    before = (layer.id(), layer.source(), layer.renderer(), credit.files_of(layer))
    plugin.refresh_action.trigger()
    wait_for(lambda: "could not open" in _texts(iface), timeout=60)
    assert (layer.id(), layer.source(), layer.renderer(), credit.files_of(layer)) == before
    assert layer.isValid()
    assert layer.featureCount() == 200


def _reopen_project(path):
    project = QgsProject.instance()
    assert project.write(str(path))
    project.clear()
    return project


def test_a_project_reopens_with_its_edits(plugin, layer, iface, tmp_path):
    _edit(layer)
    project = _reopen_project(tmp_path / "saved.qgs")
    assert "Edits to points stay on this computer only" in _texts(iface)
    assert project.read(str(tmp_path / "saved.qgs"))
    (restored,) = project.mapLayers().values()
    assert not parquet_layer.needs_restore(restored)
    assert restored.featureCount() == 199
    # A project from a file gets the refresh too.
    assert restored.id() in iface.layer_actions[plugin.refresh_action]
    parquet_layer.discard_path(_source(restored))


def test_a_project_says_when_its_edits_are_gone(plugin, layer, iface, tmp_path):
    _edit(layer)
    copy = _source(layer)
    project = _reopen_project(tmp_path / "saved.qgs")
    # Another computer has no copy.
    parquet_layer.discard_path(copy)
    assert project.read(str(tmp_path / "saved.qgs"))
    (restored,) = project.mapLayers().values()
    assert "Edits to points are on another computer" in _texts(iface)
    wait_for(lambda: restored.isValid() and restored.featureCount() == 200, timeout=60)
    assert not restored.customProperty(parquet_layer.EDITED_PROPERTY)


@pytest.mark.parametrize("start", ["", "SELECT fid, geom FROM features WHERE "])
def test_a_filter_on_an_added_column_goes_with_the_edits(plugin, layer, tmp_path, start):
    assert layer.startEditing()
    assert layer.renameAttribute(layer.fields().count() - 1, "status")
    assert layer.commitChanges()
    assert layer.setSubsetString(f"{start}\"status\" <> 'done'")
    copy = _source(layer)
    project = _reopen_project(tmp_path / "saved.qgs")
    parquet_layer.discard_path(copy)
    assert project.read(str(tmp_path / "saved.qgs"))
    (restored,) = project.mapLayers().values()
    wait_for(lambda: restored.isValid() and restored.featureCount() == 200, timeout=60)
    assert restored.subsetString() == ""
    assert "The filter of points does not work" in _texts(plugin.iface)


def test_the_sql_prompt_of_a_folder():
    prompt = sql_prompt.SqlPrompt("a.gpkg", "SELECT 1", keep="Skip this file", download=True)
    assert "made the folder" in prompt.warning.text()
    assert prompt.keep.text() == "Skip this file"
