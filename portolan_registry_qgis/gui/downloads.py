"""Download the selected files, or everything below a document in the area.

With an area, each GeoParquet file downloads as a GeoPackage of its features.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from qgis.core import QgsProject
from qgis.PyQt.QtWidgets import QFileDialog, QMessageBox

from portolan_registry_qgis.core import download
from portolan_registry_qgis.core.geoparquet import NO_GEOMETRY
from portolan_registry_qgis.core.i18n import _, ngettext, number
from portolan_registry_qgis.core.loadable import (
    parquet_name,
    parquet_to_clip,
    plan_summary,
    split_plan,
)
from portolan_registry_qgis.gui.loading import duckdb_ready
from portolan_registry_qgis.gui.tasks import Busy
from portolan_registry_qgis.qgis_io import parquet_layer
from portolan_registry_qgis.qgis_io.clipped import clipped_target, glob_lister, write_clipped
from portolan_registry_qgis.qgis_io.network import fetch_document, run_task

if TYPE_CHECKING:
    from concurrent.futures import Executor

    from qgis.PyQt.QtWidgets import QWidget

    from portolan_registry_qgis.core.scope import Wanted
    from portolan_registry_qgis.core.stac import Asset, Document
    from portolan_registry_qgis.gui.tasks import TaskController
    from portolan_registry_qgis.qgis_io.log import Messages


@dataclass(frozen=True)
class _Listed:
    """Where a download of the area goes, and the GeoParquet files it clips."""

    folder: Path
    root: str
    clip: list[Asset]
    limits: parquet_layer.Limits


class Downloads:
    """Ask where to download, list the files, and start the download job."""

    def __init__(self, parent: QWidget, messages: Messages, tasks: TaskController) -> None:
        self._parent = parent
        self._messages = messages
        self._tasks = tasks

    def _choose_folder(self) -> Path | None:
        folder = QFileDialog.getExistingDirectory(self._parent, _("Download into folder"))
        return Path(folder) if folder else None

    def download_files(self, root: str, tiles: list[str], assets: list[Asset]) -> None:
        """Download ``tiles`` and ``assets`` whole, to their paths below ``root``.

        A partitioned asset first lists its files with DuckDB, in a background task.
        """
        files = [
            download.PlannedFile(a.href, download.local_path(a.href, root), a.size, a.checksum)
            for a in assets
            if a.glob is None
        ]
        files += [download.PlannedFile(url, download.local_path(url, root)) for url in tiles]
        globs = [a for a in assets if a.glob is not None]
        if not files and not globs:
            return
        folder = self._choose_folder()
        if folder is None:
            return
        if not globs:
            self._tasks.start_job(folder, files)
            return
        list_glob = glob_lister()

        def listing(_task: object) -> tuple[list[download.PlannedFile], list[str]]:
            found: list[download.PlannedFile] = []
            reasons: list[str] = []
            for asset in globs:
                listed, reason = download.partition_files(asset, root, list_glob)
                found += listed
                reasons += [reason] if reason else []
            return found, reasons

        def listed(result: object, error: BaseException | None) -> None:
            if not isinstance(result, tuple):
                self._messages.warn(_("Could not list the partitions: {error}").format(error=error))
                return
            found, reasons = result
            for reason in reasons:
                self._messages.warn(reason)
            if files or found:
                self._tasks.start_job(folder, files + found)

        run_task(_("List the partitions"), listing, listed)

    def download_all(
        self, document: Document, root: str, wanted: Wanted, limits: parquet_layer.Limits
    ) -> None:
        """Download everything below ``document`` in the ``wanted`` scope and dates.

        The walk leaves out the items outside the scope or the dates. ``limits`` clips
        each GeoParquet file of the document. Its query applies to ``limits.queried`` only.
        """
        clip = parquet_to_clip(document, wanted.scope, limits.queried)
        if clip and not duckdb_ready(self._parent):
            return
        folder = self._choose_folder()
        if folder is None:
            return
        title = document.title

        def build(task: Any, executor: Executor) -> download.Plan:
            # The start takes the storage schemes that the open document took from its collection.
            walk = download.Walk(
                cancelled=task.isCanceled,
                executor=executor,
                list_glob=glob_lister(clip),
                schemes=document.storage,
            )
            return download.plan(fetch_document, document.href, root, walk, wanted)

        def planned(result: object, error: BaseException | None, *, cancelled: bool) -> None:
            self._tasks.finish(Busy.LISTING)
            # A cancelled walk returns the partial plan it has. Drop it.
            if cancelled:
                self._messages.info(_("Listing of {title} cancelled.").format(title=title))
                return
            if not isinstance(result, download.Plan):
                self._messages.warn(
                    _("Could not list {title}: {error}").format(title=title, error=error)
                )
                return
            self._download_listed(result, _Listed(folder, root, clip, limits))

        # Translators: a task in the QGIS task manager that lists the files below {title}.
        description = _("List {title}").format(title=title)
        message = _("Listing everything below {title}…").format(title=title)
        self._tasks.run_walk(Busy.LISTING, description, message, build, planned)

    def _download_listed(self, plan: download.Plan, listed: _Listed) -> None:
        """Ask to download ``plan``, then download its files and clip the GeoParquet files."""
        whole = split_plan(plan, listed.clip)
        if not self._confirm(whole, len(listed.clip)):
            return
        if whole.files:
            self._tasks.start_job(listed.folder, whole.files)
        for asset in listed.clip:
            target = clipped_target(listed.folder, asset, listed.root)
            self._download_clipped(asset, target, listed.limits)

    def _confirm(self, plan: download.Plan, clipped: int = 0) -> bool:
        question = _("Download now?")
        text = f"{plan_summary(plan, clipped)}\n\n{question}"
        # Translators: the title of the dialog that confirms a download.
        answer = QMessageBox.question(self._parent, _("Download"), text)
        return answer == QMessageBox.StandardButton.Yes

    def _download_clipped(self, asset: Asset, target: Path, limits: parquet_layer.Limits) -> None:
        """Write the features of a GeoParquet file in the scope to a GeoPackage at ``target``."""
        context = QgsProject.instance().transformContext()
        name = parquet_name(asset)

        def write(task: Any) -> parquet_layer.Prepared:
            watch = parquet_layer.task_watch(task)
            return write_clipped(asset, target, limits, context, watch)

        def done(result: object, error: BaseException | None) -> None:
            if not isinstance(result, parquet_layer.Prepared):
                if parquet_layer.is_interrupt(error):
                    self._messages.info(_("Stopped the download of {name}.").format(name=name))
                else:
                    self._messages.warn(
                        _("Could not write {path}: {error}").format(path=target, error=error)
                    )
                return
            features = result.written.features
            notice = parquet_layer.whole_file_notice(limits, result, name)
            if notice is not None and result.written.geometry_type != NO_GEOMETRY:
                self._messages.warn(notice)
            wrote = ngettext(
                "Wrote {n} feature of {name} to {path}.",
                "Wrote {n} features of {name} to {path}.",
                features,
            )
            self._messages.info(wrote.format(n=number(features), name=name, path=target))

        self._messages.info(
            _("Writing the features of {name} in the chosen area to {path}…").format(
                name=name, path=target
            )
        )
        run_task(_("Write {name} in the chosen area").format(name=name), write, done)
