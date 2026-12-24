"""The window that compares a download folder with the catalog, and updates it."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

from qgis.core import Qgis, QgsProject
from qgis.PyQt.QtCore import QSize, Qt
from qgis.PyQt.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QFileDialog,
    QLabel,
    QMessageBox,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from portolan_registry_qgis.core import manifest
from portolan_registry_qgis.core.format import human_size
from portolan_registry_qgis.core.i18n import _, count, ngettext, number
from portolan_registry_qgis.core.manifest import ManifestError, Status
from portolan_registry_qgis.core.query import QueryError
from portolan_registry_qgis.gui import style
from portolan_registry_qgis.gui.controls import Message, Pane, Rule, hbox, push, quiet, scaled
from portolan_registry_qgis.gui.sql_prompt import confirm_sql
from portolan_registry_qgis.gui.tasks import Busy, TaskController
from portolan_registry_qgis.gui.widgets import DETAIL_ROLE, AssetDelegate
from portolan_registry_qgis.qgis_io import parquet_layer, updates
from portolan_registry_qgis.qgis_io.downloader import DownloadReport
from portolan_registry_qgis.qgis_io.log import Messages, log

if TYPE_CHECKING:
    from concurrent.futures import Executor

    from qgis.core import QgsTask

    from portolan_registry_qgis.core.manifest import Manifest
    from portolan_registry_qgis.core.query import Query

WINDOW_SIZE = QSize(520, 560)
# The files that a question lists by name.
_NAMED = 10
# The order of the list. What the update downloads comes first.
_ORDER = (Status.CHANGED, Status.NEW, Status.MISSING, Status.UNKNOWN, Status.REMOVED)


def _reason(row: updates.Row) -> str:
    """Return the second line of a file row: why the window lists it."""
    if row.status is Status.CHANGED and row.edited:
        return _("Changed in the catalog and on this computer")
    if row.status is Status.UNKNOWN and row.planned is None:
        return _("Not checked: the plugin did not find it in the catalog")
    return {
        Status.CHANGED: _("Changed in the catalog"),
        Status.NEW: _("New in the catalog"),
        Status.MISSING: _("Missing from the folder"),
        Status.UNKNOWN: _("Not checked: the catalog gives no date or checksum"),
        Status.REMOVED: _("Not in the catalog any more. Your copy stays."),
    }[row.status]


class UpdateWindow(QDialog):
    """List the files of a download folder that differ from the catalog, and update them."""

    def __init__(self, iface: Any, folder: Path, known: Manifest) -> None:
        super().__init__(iface.mainWindow())
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowTitle(_("Check for updates"))
        self.resize(WINDOW_SIZE)
        self._folder = folder
        self._known = known
        self._found = updates.Check(())
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        body = Pane()
        body.setStyleSheet(style.sheet(self.palette()))
        outer.addWidget(body)
        layout = QVBoxLayout(body)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self._heading())
        self.files = QTreeWidget()
        self.files.setHeaderHidden(True)
        self.files.setRootIsDecorated(False)
        self.files.setUniformRowHeights(True)
        self.files.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.files.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._delegate = AssetDelegate(self.files)
        self.files.setItemDelegate(self._delegate)
        layout.addWidget(self.files, 1)
        self.message = Message()
        self.message.hide()
        layout.addWidget(self.message, 1)
        layout.addWidget(Rule())
        self.tasks = TaskController(Messages(iface))
        self.tasks.busy_changed.connect(self._sync)
        layout.addWidget(self.tasks)
        layout.addWidget(self._buttons())
        self._sync()

    def _heading(self) -> QWidget:
        heading = QWidget()
        layout = QVBoxLayout(heading)
        layout.setContentsMargins(style.WIDE_MARGIN, 18, style.WIDE_MARGIN, 12)
        layout.setSpacing(4)
        self.title = QLabel()
        self.title.setFont(scaled(self.font(), 1.15, strong=True))
        times = [record.downloaded for record in self._known.files.values() if record.downloaded]
        name = self._folder.name or str(self._folder)
        self.where = quiet(
            _("{folder}, last download {date}").format(folder=name, date=max(times)[:10])
            if times
            else name
        )
        self.where.setToolTip(str(self._folder))
        self.notice = quiet(wrap=True)
        self.notice.hide()
        for label in (self.title, self.where, self.notice):
            layout.addWidget(label)
        return heading

    def _buttons(self) -> QWidget:
        bar = Pane("bar")
        self.close_button = push(_("Close"), tip=_("Close this window"))
        self.close_button.clicked.connect(self.close)
        self.update_button = push(
            _("Update"), "solo", _("Download the changed, new, and missing files again")
        )
        self.update_button.clicked.connect(self.update_files)
        row = hbox(None, self.close_button, self.update_button)
        row.setContentsMargins(style.WIDE_MARGIN, 12, style.WIDE_MARGIN, 12)
        bar.setLayout(row)
        return bar

    def done(self, result: int) -> None:
        """Stop the running task, then close. The Escape key comes here."""
        self.tasks.retire()
        super().done(result)

    def closeEvent(self, event: Any) -> None:
        """Stop the running task, then close."""
        self.tasks.retire()
        super().closeEvent(event)

    def _sync(self) -> None:
        stale = len(self._found.stale())
        self.update_button.setVisible(stale > 0)
        self.update_button.setEnabled(not self.tasks.is_busy())
        self.update_button.setText(
            ngettext("Update {n} file", "Update {n} files", stale).format(n=number(stale))
        )

    def _say(self, title: str, notice: str = "") -> None:
        """Show ``title``, and a line below it when ``notice`` is not empty."""
        self.title.setText(title)
        self.notice.setText(notice)
        self.notice.setVisible(bool(notice))

    def start(self) -> None:
        """Compare the folder with the catalog in a background task."""
        folder, known = self._folder, self._known

        def work(task: QgsTask, executor: Executor) -> updates.Check:
            return updates.check(folder, known, task.isCanceled, executor)

        self._say(_("Checking for updates…"))
        self.tasks.run_walk(
            Busy.LISTING,
            _("Check {folder} for updates").format(folder=folder),
            _("Reading the catalog…"),
            work,
            self._checked,
        )

    def _checked(self, result: object, error: BaseException | None, *, cancelled: bool) -> None:
        if cancelled:
            self._say(_("The check was cancelled"))
        elif not isinstance(result, updates.Check):
            self._say(_("The check failed"), str(error))
        else:
            self._found = result
            for url, reason in result.failures:
                log(f"{url}: {reason}")
            self._show()
        self.tasks.finish(Busy.LISTING)

    def _show(self, notice: str = "") -> None:
        """List each file that is not current. ``notice`` tells the result of an update."""
        rows = [row for row in self._found.rows if row.status is not Status.CURRENT]
        rows.sort(key=lambda row: _ORDER.index(row.status))
        self.files.clear()
        for row in rows:
            item = QTreeWidgetItem([row.path])
            size = human_size(row.size) if row.size is not None else ""
            item.setData(0, DETAIL_ROLE, (_reason(row), size))
            item.setToolTip(0, row.path)
            self.files.addTopLevelItem(item)
        stale = len(self._found.stale())
        failures = len(self._found.failures)
        if failures:
            unread = count(
                "{n} part of the catalog could not be read. See the message log.",
                "{n} parts of the catalog could not be read. See the message log.",
                failures,
            )
            notice = f"{notice}\n{unread}".strip()
        if stale:
            title = ngettext("{n} file to update", "{n} files to update", stale)
            self._say(title.format(n=number(stale)), notice)
        else:
            self._say(_("No updates found") if rows else _("Up to date"), notice)
        self.files.setVisible(bool(rows))
        self.message.setVisible(not rows)
        self.message.say(
            _("Nothing to download"), _("Every file in this folder matches the catalog.")
        )

    def _queries(self, rows: list[updates.Row]) -> dict[str, Query]:
        """Return the query of each clipped file. Ask before custom SQL runs."""
        found = {}
        for path, saved in updates.saved_copies(rows).items():
            try:
                query = saved.query()
            except QueryError as error:
                log(f"{path}: {error}")
                continue
            if query.sql is None or confirm_sql(
                path, query.sql, self, keep=_("Skip this file"), download=True
            ):
                found[path] = query
        return found

    def _may_replace(self, rows: list[updates.Row]) -> bool:
        """Ask before the update replaces files that changed on this computer."""
        edited = [row.path for row in rows if row.edited]
        if not edited:
            return True
        names = "\n".join(edited[:_NAMED])
        if len(edited) > _NAMED:
            names += "\n…"
        text = ngettext(
            "{n} file changed on this computer after the download. "
            "The update replaces it, and your changes are lost.",
            "{n} files changed on this computer after the download. "
            "The update replaces them, and your changes are lost.",
            len(edited),
        ).format(n=number(len(edited)))
        question = _("Replace?")
        buttons = QMessageBox.StandardButton
        answer = QMessageBox.question(
            self,
            _("Update"),
            f"{text}\n\n{names}\n\n{question}",
            buttons.Yes | buttons.No,
            buttons.No,
        )
        return answer == buttons.Yes

    def update_files(self) -> None:
        """Download the changed, new, and missing files."""
        rows = self._found.stale()
        if not rows or self.tasks.is_busy() or not self._may_replace(rows):
            return
        queries = self._queries(rows)
        folder = self._folder
        context = QgsProject.instance().transformContext()

        def work(task: QgsTask, _executor: Executor) -> DownloadReport:
            watch = parquet_layer.task_watch(task)
            return updates.update(folder, rows, queries, context, watch)

        self.tasks.run_walk(
            Busy.LISTING,
            _("Update {folder}").format(folder=folder),
            _("Downloading…"),
            work,
            self._updated,
        )

    def _updated(self, result: object, error: BaseException | None, *, cancelled: bool) -> None:
        self.tasks.finish(Busy.LISTING)
        if not isinstance(result, DownloadReport):
            if not cancelled:
                self._say(_("The update failed"), str(error))
            return
        done = set(result.downloaded)
        self._found = updates.Check(
            tuple(row for row in self._found.rows if row.path not in done), self._found.failures
        )
        for path, reason in result.failed:
            log(f"{path}: {reason}", Qgis.MessageLevel.Warning)
        lines = [count("{n} file updated.", "{n} files updated.", len(done))]
        if result.failed:
            lines.append(
                count(
                    "{n} file failed. See the message log.",
                    "{n} files failed. See the message log.",
                    len(result.failed),
                )
            )
        self._show(" ".join(lines))
        self._sync()


def check_download(iface: Any, parent: QWidget | None = None) -> UpdateWindow | None:
    """Ask for a download folder, and open the window that checks it."""
    parent = parent or iface.mainWindow()
    title = _("Choose a folder that you downloaded into")
    chosen = QFileDialog.getExistingDirectory(parent, title)
    if not chosen:
        return None
    folder = Path(chosen)
    try:
        known = manifest.read(folder)
    except ManifestError as error:
        log(f"{folder}: {error}")
        known = None
        text = _("The download record of this folder is damaged. Download into it again.")
    else:
        text = _("This folder has no download record. Download into it again to make one.")
    if known is None:
        QMessageBox.information(parent, _("Check for updates"), text)
        return None
    window = UpdateWindow(iface, folder, known)
    window.show()
    window.start()
    return window
