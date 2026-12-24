"""Download a planned set of files and verify their checksums.

The job streams ``CONCURRENT_FILES`` files to disk at a time. A file on disk
with a matching checksum is skipped, so a second run resumes the download.
An old copy stays in place until the new one is complete.
"""

from __future__ import annotations

import uuid
from collections import deque
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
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
from portolan_registry_qgis.core.manifest import Manifest, ManifestError, record_of
from portolan_registry_qgis.core.manifest import read as read_manifest
from portolan_registry_qgis.core.manifest import write as write_manifest
from portolan_registry_qgis.core.multihash import ChecksumError, decode, file_matches
from portolan_registry_qgis.qgis_io.log import log
from portolan_registry_qgis.qgis_io.network import (
    NetworkError,
    QtExecutor,
    forget_cached,
    run_task,
    wait_for_some,
)

if TYPE_CHECKING:
    from collections.abc import Mapping

    from portolan_registry_qgis.core.download import PlannedFile
    from portolan_registry_qgis.core.manifest import Record, Request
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
    # Each file that is complete on disk, and whether it is known to match the catalog. A file
    # that was skipped for its size alone can be an old copy.
    complete: list[tuple[PlannedFile, bool]] = field(default_factory=list)


def part_path(path: Path) -> Path:
    """Return a new temporary path next to ``path``, for a file that is not complete yet."""
    return path.with_name(f".{uuid.uuid4().hex}.part")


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
        present = path.exists() and not planned.replace
        if present and planned.checksum:
            self._busy += 1
            self._verify(planned, path)
            return
        if present and planned.size is not None and path.stat().st_size == planned.size:
            self._skip(planned, verified=False)
            self._settle(planned)
            self._activity.pop(planned.path, None)
            return
        self._busy += 1
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
        except OSError as error:
            self._fail(planned, str(error))
            return
        self._fetch(planned, path)

    def _skip(self, planned: PlannedFile, *, verified: bool) -> None:
        self._report.skipped.append(planned.path)
        self._report.complete.append((planned, verified))

    def _fetch(self, planned: PlannedFile, path: Path) -> None:
        part = part_path(path)
        forget_cached(planned.url)
        downloader = QgsFileDownloader(QUrl(planned.url), str(part), "", True)
        # QgsFileDownloader deletes itself when it completes, fails, or is
        # cancelled. C++ must own it, or the Python wrapper deletes it again.
        sip.transferto(downloader, None)
        downloader.downloadCompleted.connect(
            lambda _url: self._download_ended(downloader, planned, part, None)
        )
        downloader.downloadError.connect(
            lambda errors: self._download_ended(downloader, planned, part, "; ".join(errors))
        )
        downloader.downloadProgress.connect(
            lambda received, _total: self._received(planned, int(received))
        )
        downloader.downloadCanceled.connect(
            # Translators: Why a file did not download. The user cancelled it.
            lambda: self._download_ended(downloader, planned, part, _("Cancelled"))
        )
        self._downloaders.add(downloader)
        downloader.startDownload()

    def _download_ended(
        self,
        downloader: QgsFileDownloader,
        planned: PlannedFile,
        part: Path,
        error: str | None,
    ) -> None:
        # A cancelled QgsFileDownloader can emit downloadCanceled and
        # downloadError both. Only the first signal frees the slot.
        if downloader not in self._downloaders:
            return
        self._downloaders.discard(downloader)
        if error is not None:
            part.unlink(missing_ok=True)
            self._fail(planned, error)
        elif planned.checksum and not self._cancelled:
            self._verify(planned, target_path(self._folder, planned), part)
        else:
            self._place(planned, part)

    def _place(self, planned: PlannedFile, part: Path) -> None:
        """Move the complete file at ``part`` to its place, over an old copy."""
        try:
            part.replace(target_path(self._folder, planned))
        except OSError as error:
            part.unlink(missing_ok=True)
            self._fail(planned, str(error))
            return
        self._report.downloaded.append(planned.path)
        self._report.complete.append((planned, True))
        self._release(planned)

    def _verify(self, planned: PlannedFile, path: Path, part: Path | None = None) -> None:
        """Hash the new file at ``part``, or without one the copy at ``path``."""
        checksum = planned.checksum or ""
        self._show(planned, _("Verifying {path}").format(path=planned.path))

        def hash_file(task: object) -> bool:
            cancelled = getattr(task, "isCanceled", lambda: False)
            return file_matches(part or path, checksum, cancelled=cancelled)

        def done(result: object, error: BaseException | None) -> None:
            self._tasks.discard(task)
            unreadable = isinstance(error, ChecksumError)
            if self._cancelled or (error is not None and not unreadable):
                if part is not None:
                    part.unlink(missing_ok=True)
                self._fail(planned, _("Checksum check failed: {error}").format(error=error))
            elif result or unreadable:
                # An unreadable checksum is a fault of the catalog, so the file stays.
                self._report.verified += bool(result)
                if part is not None:
                    self._place(planned, part)
                else:
                    self._skip(planned, verified=not unreadable)
                    self._release(planned)
            elif part is None:
                # A stale or partial copy. Replace it in the same slot.
                self._fetch(planned, path)
            else:
                part.unlink(missing_ok=True)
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
            forget_cached(url)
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

    def _is_complete(self, planned: PlannedFile, path: Path) -> bool:
        """Return whether an earlier run left ``path`` complete."""
        if planned.replace or not path.exists():
            return False
        if planned.checksum:
            return self._matches(planned, path) is not False
        return planned.size is not None and path.stat().st_size == planned.size

    def _replace(self, planned: PlannedFile, path: Path) -> None:
        """Download ``planned`` beside ``path``, check it, then move it there.

        Raise NetworkError for a failed download.
        """
        path.parent.mkdir(parents=True, exist_ok=True)
        part = part_path(path)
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

    def save(self, planned: PlannedFile, report: DownloadReport) -> None:
        """Download one file, unless it is complete, and note the result in ``report``.

        An earlier copy stays until the new one is good.
        """
        try:
            path = target_path(self._folder, planned)
            complete = self._is_complete(planned, path)
            if self._stopped:
                return
            if not complete:
                self._replace(planned, path)
        except (OSError, ValueError) as error:
            if not self._stopped:
                report.failed.append((planned.path, str(error)))
            return
        (report.skipped if complete else report.downloaded).append(planned.path)
        # Only a checksum proves that an earlier copy matches the catalog.
        verified = not complete or _readable(planned.checksum)
        report.complete.append((planned, verified))


def _readable(checksum: str | None) -> bool:
    try:
        return checksum is not None and bool(decode(checksum))
    except ChecksumError:
        return False


def record_download(folder: Path, request: Request, records: Mapping[str, Record]) -> None:
    """Add ``records`` to the download record of ``folder``. A record that cannot be saved is logged."""
    if not records:
        return
    try:
        manifest = read_manifest(folder) or Manifest()
    except ManifestError as error:
        log(
            _("Replaced the damaged download record of {folder}: {error}").format(
                folder=folder, error=error
            )
        )
        manifest = Manifest()
    manifest.add(request, records)
    try:
        write_manifest(folder, manifest)
    except OSError as error:
        log(_("Could not save the download record: {error}").format(error=error))


def record_report(folder: Path, request: Request, report: DownloadReport) -> None:
    """Record each complete file of ``report``. An earlier record of an unverified file stays."""
    try:
        known = read_manifest(folder) or Manifest()
    except ManifestError:
        known = Manifest()
    records = {}
    now = datetime.now(UTC).isoformat(timespec="seconds")
    for planned, verified in report.complete:
        path = target_path(folder, planned)
        old = known.files.get(planned.path)
        try:
            if not verified and old is not None and old.url == planned.url and not old.edited(path):
                records[planned.path] = replace(old, request=request.id)
            else:
                records[planned.path] = record_of(planned, request, path, now, verified=verified)
        except OSError as error:
            log(f"{planned.path}: {error}")
    record_download(folder, request, records)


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
    for future in saves:
        future.result()
    return report
