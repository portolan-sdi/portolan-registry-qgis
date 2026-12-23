"""Download a planned set of files and verify their checksums.

The job streams ``CONCURRENT_FILES`` files to disk at a time. A file on disk
with a matching checksum is skipped, so a second run resumes the download.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from qgis.core import (
    QgsApplication,
    QgsFileDownloader,
    QgsProcessingContext,
    QgsProcessingFeedback,
    QgsTask,
)
from qgis.PyQt import sip
from qgis.PyQt.QtCore import QObject, QUrl, pyqtSignal

from portolan_registry_qgis.core.download import split_collisions
from portolan_registry_qgis.core.i18n import _
from portolan_registry_qgis.core.multihash import ChecksumError, file_matches
from portolan_registry_qgis.qgis_io.network import (
    NetworkError,
    QtExecutor,
    run_task,
    wait_for_some,
)

if TYPE_CHECKING:
    from portolan_registry_qgis.core.download import PlannedFile
    from portolan_registry_qgis.core.parquet_query import Watch

CONCURRENT_FILES = 3
# The tool of QGIS that streams a URL to a file.
_FILE_DOWNLOADER = "native:filedownloader"  # i18n: skip - an algorithm ID


@dataclass
class DownloadReport:
    """What a download run did."""

    downloaded: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    verified: int = 0
    failed: list[tuple[str, str]] = field(default_factory=list)
    cancelled: bool = False


def target_path(folder: Path, planned: PlannedFile) -> Path:
    """Return where ``planned`` goes, refusing any path outside ``folder``."""
    path = (folder / planned.path).resolve()
    if not path.is_relative_to(folder.resolve()):
        raise ValueError(
            _("{path} would land outside {folder}").format(path=planned.path, folder=folder)
        )
    return path


def _clash_failures(clashes: list[PlannedFile]) -> list[tuple[str, str]]:
    return [
        (planned.path, _("{url} has the same local path as another file").format(url=planned.url))
        for planned in clashes
    ]


class DownloadJob(QObject):
    """Download files into a folder, a few at the same time.

    Signals:
        progress: ``(files_done, files_total, message)``.
        finished: The ``DownloadReport``.
    """

    progress = pyqtSignal(int, int, str)
    finished = pyqtSignal(object)

    def __init__(
        self,
        folder: Path,
        files: list[PlannedFile],
        parent: QObject | None = None,
        concurrency: int = CONCURRENT_FILES,
    ) -> None:
        super().__init__(parent)
        self._folder = folder
        self._total = len(files)
        keep, clashes = split_collisions(files)
        self._pending = deque(keep)
        self._concurrency = max(1, concurrency)
        self._busy = 0
        self._settled = len(clashes)
        sizes = [planned.size for planned in files]
        # Byte progress needs every size. Otherwise the share counts files.
        self._total_bytes = sum(size or 0 for size in sizes) if None not in sizes else 0
        self._settled_bytes = sum(planned.size or 0 for planned in clashes)
        # Bytes received so far, by the local path of each file in flight.
        self._receiving: dict[str, int] = {}
        self._report = DownloadReport(failed=_clash_failures(clashes))
        # What each busy slot does, for the progress message.
        self._activity: dict[str, str] = {}
        self._downloaders: set[QgsFileDownloader] = set()
        self._tasks: set[QgsTask] = set()
        self._cancelled = False
        self._done = False
        self._pumping = False

    @property
    def busy(self) -> int:
        """Return the number of slots that download or verify a file."""
        return self._busy

    @property
    def downloading(self) -> int:
        """Return the number of requests in flight."""
        return len(self._downloaders)

    @property
    def fraction(self) -> float | None:
        """Return the share of the job done, by bytes when every size is known, else by files."""
        if self._total_bytes:
            done = self._settled_bytes + sum(self._receiving.values())
            return min(done / self._total_bytes, 1.0)
        return self._settled / self._total if self._total else None

    @property
    def report(self) -> DownloadReport:
        """Return the report so far. The ``finished`` signal sends the final one."""
        return self._report

    def start(self) -> None:
        """Begin with the first files."""
        self._pump()

    def cancel(self) -> None:
        """Abort every request and hash in flight, then report."""
        self._cancelled = True
        self._report.cancelled = True
        for downloader in list(self._downloaders):
            downloader.cancelDownload()
        for task in list(self._tasks):
            task.cancel()
        self._pump()

    def _finish(self) -> None:
        if not self._done:
            self._done = True
            self.finished.emit(self._report)

    def _pump(self) -> None:
        """Start files until every slot is busy, or report when all are done."""
        # A downloader can fail inside startDownload, which calls back here.
        # The loop below picks up that freed slot, so a nested call returns.
        if self._pumping or self._done:
            return
        self._pumping = True
        try:
            while not self._cancelled and self._pending and self._busy < self._concurrency:
                self._begin(self._pending.popleft())
        finally:
            self._pumping = False
        if self._busy == 0 and (self._cancelled or not self._pending):
            self._finish()

    def _show(self, planned: PlannedFile, activity: str | None) -> None:
        if activity is None:
            self._activity.pop(planned.path, None)
        else:
            self._activity[planned.path] = activity
        message = " · ".join(self._activity.values()) or planned.path
        self.progress.emit(self._settled, self._total, message)

    def _begin(self, planned: PlannedFile) -> None:
        self._show(planned, planned.path)
        try:
            path = target_path(self._folder, planned)
        except ValueError as error:
            self._report.failed.append((planned.path, str(error)))
            self._settle(planned)
            self._activity.pop(planned.path, None)
            return
        if path.exists() and planned.checksum:
            self._busy += 1
            self._verify(planned, path, existing=True)
            return
        if path.exists() and planned.size is not None and path.stat().st_size == planned.size:
            self._report.skipped.append(planned.path)
            self._settle(planned)
            self._activity.pop(planned.path, None)
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        self._busy += 1
        self._fetch(planned, path)

    def _fetch(self, planned: PlannedFile, path: Path) -> None:
        downloader = QgsFileDownloader(QUrl(planned.url), str(path), "", True)
        # QgsFileDownloader deletes itself when it completes, fails, or is
        # cancelled. C++ must own it, or the Python wrapper deletes it again.
        sip.transferto(downloader, None)
        downloader.downloadCompleted.connect(
            lambda _url: self._download_ended(downloader, planned, path, None)
        )
        downloader.downloadError.connect(
            lambda errors: self._download_ended(downloader, planned, path, "; ".join(errors))
        )
        downloader.downloadProgress.connect(
            lambda received, _total: self._received(planned, int(received))
        )
        downloader.downloadCanceled.connect(
            # Translators: Why a file did not download. The user cancelled it.
            lambda: self._download_ended(downloader, planned, path, _("Cancelled"))
        )
        self._downloaders.add(downloader)
        downloader.startDownload()

    def _download_ended(
        self,
        downloader: QgsFileDownloader,
        planned: PlannedFile,
        path: Path,
        error: str | None,
    ) -> None:
        # A cancelled QgsFileDownloader can emit downloadCanceled and
        # downloadError both. Only the first signal frees the slot.
        if downloader not in self._downloaders:
            return
        self._downloaders.discard(downloader)
        if error is None:
            self._fetched(planned, path)
        else:
            self._fail(planned, error)

    def _fetched(self, planned: PlannedFile, path: Path) -> None:
        self._report.downloaded.append(planned.path)
        if planned.checksum and not self._cancelled:
            self._verify(planned, path, existing=False)
        else:
            self._release(planned)

    def _verify(self, planned: PlannedFile, path: Path, *, existing: bool) -> None:
        checksum = planned.checksum or ""
        self._show(planned, _("Verifying {path}").format(path=planned.path))

        def hash_file(task: object) -> bool:
            cancelled = getattr(task, "isCanceled", lambda: False)
            return file_matches(path, checksum, cancelled=cancelled)

        def done(result: object, error: BaseException | None) -> None:
            self._tasks.discard(task)
            if self._cancelled:
                self._release(planned)
            elif isinstance(error, ChecksumError):
                # The catalog's checksum is unreadable, not the file. Keep it.
                if existing:
                    self._report.skipped.append(planned.path)
                self._release(planned)
            elif error is not None:
                self._fail(planned, _("Checksum check failed: {error}").format(error=error))
            elif result:
                self._report.verified += 1
                if existing:
                    self._report.skipped.append(planned.path)
                self._release(planned)
            elif existing:
                # A stale or partial copy. Replace it in the same slot.
                path.unlink(missing_ok=True)
                self._fetch(planned, path)
            else:
                path.unlink(missing_ok=True)
                self._fail(planned, _("Downloaded bytes do not match file:checksum"))

        task = run_task(_("Verify {path}").format(path=planned.path), hash_file, done)
        self._tasks.add(task)

    def _received(self, planned: PlannedFile, received: int) -> None:
        # A late signal after the file settled must not count its bytes twice.
        activity = self._activity.get(planned.path)
        if activity is not None:
            self._receiving[planned.path] = received
            self._show(planned, activity)

    def _settle(self, planned: PlannedFile) -> None:
        self._settled += 1
        self._settled_bytes += planned.size or 0
        self._receiving.pop(planned.path, None)

    def _fail(self, planned: PlannedFile, reason: str) -> None:
        if not self._cancelled:
            self._report.failed.append((planned.path, reason))
        self._release(planned)

    def _release(self, planned: PlannedFile) -> None:
        self._busy -= 1
        self._settle(planned)
        self._show(planned, None)
        self._pump()


class _Blocking:
    """Download files from worker threads, while the calling thread waits."""

    def __init__(self, folder: Path) -> None:
        self._folder = folder
        self._feedbacks: set[QgsProcessingFeedback] = set()
        self._stopped = False

    def stop(self) -> None:
        """Abort the downloads in flight, and start no other."""
        self._stopped = True
        for feedback in list(self._feedbacks):
            feedback.cancel()

    def _fetch(self, url: str, path: Path) -> None:
        """Download ``url`` to ``path`` with the file downloader of QGIS.

        Raises:
            NetworkError: The download failed.
        """
        registry = QgsApplication.processingRegistry()
        algorithm = registry.createAlgorithmById(_FILE_DOWNLOADER)
        if algorithm is None:
            raise NetworkError(_("This QGIS has no file downloader"))
        feedback = QgsProcessingFeedback(False)
        # The first disconnect of an object that Python made takes the GIL. It must not come from
        # the C++ download, which holds a signal lock then. See the note in network.py.
        feedback.canceled.connect(_nothing)
        feedback.canceled.disconnect(_nothing)
        self._feedbacks.add(feedback)
        try:
            if self._stopped:
                raise NetworkError(_("Cancelled"))
            parameters = {"URL": url, "OUTPUT": str(path)}
            results, ok = algorithm.run(parameters, QgsProcessingContext(), feedback)
        finally:
            self._feedbacks.discard(feedback)
        if not ok:
            lines = [line for line in feedback.textLog().splitlines() if line.strip()]
            raise NetworkError(lines[-1] if lines else url)
        # QGIS 3.34 adds an extension to a file below the Processing temporary folder.
        saved = Path(str(results["OUTPUT"]))
        if saved != path:
            saved.replace(path)

    def _matches(self, planned: PlannedFile, path: Path) -> bool | None:
        """Return whether ``path`` has the checksum of ``planned``, or None when nothing can tell."""
        if not planned.checksum:
            return None
        try:
            return file_matches(path, planned.checksum, cancelled=lambda: self._stopped)
        except ChecksumError:
            # The catalog's checksum is unreadable, not the file.
            return None

    def _is_complete(self, planned: PlannedFile, path: Path) -> tuple[bool, bool]:
        """Return whether an earlier run left ``path`` complete, and whether a checksum proved it."""
        if not path.exists():
            return False, False
        if planned.checksum:
            matches = self._matches(planned, path)
            return matches is not False, bool(matches)
        return planned.size is not None and path.stat().st_size == planned.size, False

    def _replace(self, planned: PlannedFile, path: Path) -> bool:
        """Download ``planned`` beside ``path``, check it, then move it there.

        Return whether a checksum proved the file. Raise NetworkError for a failed download.
        """
        path.parent.mkdir(parents=True, exist_ok=True)
        part = path.with_name(f"{path.name}.part")
        try:
            self._fetch(planned.url, part)
            matches = self._matches(planned, part)
            if self._stopped:
                raise NetworkError(_("Cancelled"))
            if matches is False:
                raise NetworkError(_("Downloaded bytes do not match file:checksum"))
            part.replace(path)
        finally:
            part.unlink(missing_ok=True)
        return bool(matches)

    def save(self, planned: PlannedFile, report: DownloadReport) -> bool:
        """Download one file, unless it is complete, and note the result in ``report``.

        Return whether a checksum proved the file. An earlier copy stays until the new one is good.
        """
        try:
            path = target_path(self._folder, planned)
            complete, proven = self._is_complete(planned, path)
            if self._stopped:
                return False
            if not complete:
                proven = self._replace(planned, path)
        except (OSError, ValueError) as error:
            if not self._stopped:
                report.failed.append((planned.path, str(error)))
            return False
        (report.skipped if complete else report.downloaded).append(planned.path)
        return proven


def _nothing() -> None:
    """Receive a signal and do nothing."""


def download_files(folder: Path, files: list[PlannedFile], watch: Watch) -> DownloadReport:
    """Download ``files`` into ``folder``, a few at the same time, and wait for them.

    The checks are those of ``DownloadJob``. The cancel test of ``watch``
    aborts the downloads, and its progress gets the share of the files done.
    """
    keep, clashes = split_collisions(files)
    report = DownloadReport(failed=_clash_failures(clashes))
    blocking = _Blocking(folder)
    executor = QtExecutor(CONCURRENT_FILES)
    saves = [executor.submit(blocking.save, planned, report) for planned in keep]
    pending = set(saves)
    try:
        while pending:
            pending = wait_for_some(pending, 0.1)
            if watch.cancelled is not None and watch.cancelled():
                report.cancelled = True
                blocking.stop()
            if watch.progress is not None:
                watch.progress(1 - len(pending) / len(keep))
    finally:
        blocking.stop()
        executor.shutdown(cancel_futures=True)
    report.verified = sum(future.result() for future in saves)
    return report
