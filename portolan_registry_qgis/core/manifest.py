"""Record what a download wrote, and compare the record with the catalog later."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from dataclasses import asdict, dataclass, field, replace
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING, Any

from portolan_registry_qgis.core.dates import DateRange
from portolan_registry_qgis.core.multihash import ChecksumError, decode
from portolan_registry_qgis.core.scope import Area, Everything, MapView

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping

    from portolan_registry_qgis.core.download import PlannedFile
    from portolan_registry_qgis.core.scope import Scope

MANIFEST_NAME = ".portolan-download.json"  # i18n: skip - a file name
_VERSION = 1


class ManifestError(ValueError):
    """The download record of a folder cannot be read."""


class Status(Enum):
    """How a downloaded file compares with the catalog."""

    CHANGED = "changed"
    NEW = "new"
    MISSING = "missing"
    REMOVED = "removed"
    UNKNOWN = "unknown"
    CURRENT = "current"


@dataclass(frozen=True)
class Request:
    """What the user asked to download, so that a check can list it again."""

    start: str
    root: str
    scope: Scope = field(default_factory=Everything)
    dates: DateRange | None = None
    # The one GeoParquet file that a query applied to.
    queried: str | None = None
    # The URLs the user selected, or None for everything below ``start``.
    selected: tuple[str, ...] | None = None
    # The documents that describe the selected files.
    documents: tuple[str, ...] = field(default=(), compare=False)
    # The ``storage:schemes`` that ``start`` takes from its parents.
    schemes: Mapping[str, Any] = field(default_factory=dict, compare=False)

    def to_json(self) -> dict[str, Any]:
        """Return the request as JSON values."""
        return {
            "start": self.start,
            "root": self.root,
            "scope": _scope_json(self.scope),
            "dates": asdict(self.dates) if self.dates is not None else None,
            "queried": self.queried,
            "selected": sorted(self.selected) if self.selected is not None else None,
            "documents": list(self.documents),
            "schemes": dict(self.schemes),
        }

    @property
    def id(self) -> str:
        """Return a short ID that equal requests share."""
        values = self.to_json()
        del values["schemes"], values["documents"]
        return digest(values)[:16]


@dataclass(frozen=True)
class Record:
    """One downloaded file, as the catalog described it and as it landed on disk."""

    request: str
    url: str
    checksum: str | None = None
    size: int | None = None
    updated: str | None = None
    # The digest of a STAC document, which carries no checksum.
    digest: str | None = None
    # The text of a ``SavedCopy``, for a GeoPackage of the features in an area.
    clip: dict[str, str] | None = None
    local_size: int | None = None
    local_mtime_ns: int | None = None
    downloaded: str | None = None

    def edited(self, path: Path) -> bool:
        """Return whether the file at ``path`` changed on this computer since the download."""
        try:
            found = path.stat()
        except OSError:
            return False
        return (found.st_size, found.st_mtime_ns) != (self.local_size, self.local_mtime_ns)


@dataclass
class Manifest:
    """The requests and the files of a download folder."""

    requests: dict[str, Request] = field(default_factory=dict)
    files: dict[str, Record] = field(default_factory=dict)

    def add(self, request: Request, files: Mapping[str, Record]) -> None:
        """Record ``files`` of ``request``, and drop each request that has no file left."""
        self.requests[request.id] = request
        self.files.update(files)
        used = {record.request for record in self.files.values()}
        self.requests = {key: kept for key, kept in self.requests.items() if key in used}


def digest(document: object) -> str:
    """Return the SHA-256 of a JSON document, whatever the order of its keys."""
    text = json.dumps(document, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()


def _scope_json(scope: Scope) -> dict[str, Any]:
    if isinstance(scope, Everything):
        return {}
    # JSON tells 1 from 1.0, and the ID of the request must not.
    box = {"bbox": [float(number) for number in scope.bbox]}
    return {"wkt": scope.wkt, **box} if isinstance(scope, Area) else box


def _scope_from(value: Mapping[str, Any]) -> Scope:
    if not value:
        return Everything()
    west, south, east, north = (float(number) for number in value["bbox"])
    bbox = (west, south, east, north)
    return Area(str(value["wkt"]), bbox) if "wkt" in value else MapView(bbox)


def _request_from(value: Mapping[str, Any]) -> Request:
    selected = value["selected"]
    return Request(
        str(value["start"]),
        str(value["root"]),
        _scope_from(value["scope"]),
        DateRange(**value["dates"]) if value["dates"] is not None else None,
        value["queried"],
        tuple(selected) if selected is not None else None,
        tuple(value["documents"]),
        dict(value["schemes"]),
    )


def read(folder: Path) -> Manifest | None:
    """Return the download record of ``folder``, or None when it has none.

    Raises:
        ManifestError: The record is damaged, or a newer plugin wrote it.
    """
    try:
        value = json.loads((folder / MANIFEST_NAME).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as error:
        raise ManifestError(str(error)) from error
    version = value.get("version") if isinstance(value, dict) else None
    if version != _VERSION:
        msg = f"version {version}"  # i18n: skip
        raise ManifestError(msg)
    try:
        requests = [_request_from(entry) for entry in value["requests"]]
        files = {str(path): Record(**entry) for path, entry in value["files"].items()}
    except (KeyError, TypeError, AttributeError, ValueError) as error:
        raise ManifestError(repr(error)) from error
    return Manifest({request.id: request for request in requests}, files)


def write(folder: Path, manifest: Manifest) -> None:
    """Write ``manifest`` into ``folder``. The old record stays until the new one is complete."""
    value = {
        "version": _VERSION,
        "requests": [request.to_json() for request in manifest.requests.values()],
        "files": {path: asdict(record) for path, record in sorted(manifest.files.items())},
    }
    handle, name = tempfile.mkstemp(prefix=MANIFEST_NAME, dir=folder)
    temporary = Path(name)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as file:
            json.dump(value, file, indent=1)
        temporary.replace(folder / MANIFEST_NAME)
    finally:
        temporary.unlink(missing_ok=True)


def record_of(
    planned: PlannedFile, request: Request, path: Path, now: str, *, verified: bool = True
) -> Record:
    """Return the record of ``planned``, which is complete at ``path``.

    A file that is not ``verified`` can be an old copy, so its record makes no claim about it.
    """
    found = path.stat()
    record = Record(
        request.id,
        planned.url,
        planned.checksum,
        planned.size,
        planned.updated,
        planned.digest,
        local_size=found.st_size,
        local_mtime_ns=found.st_mtime_ns,
        downloaded=now,
    )
    if verified:
        return record
    return replace(record, checksum=None, updated=None, digest=None)


def _same_checksum(old: str | None, new: str | None) -> bool | None:
    """Return whether two multihashes agree, or None when nothing can tell."""
    if not old or not new:
        return None
    if old.strip().lower() == new.strip().lower():
        return True
    try:
        before, after = decode(old), decode(new)
    except ChecksumError:
        return None
    return False if before.algorithm == after.algorithm else None


def status_of(record: Record, planned: PlannedFile) -> Status:
    """Return whether the catalog changed ``planned`` since ``record``."""
    same = _same_checksum(record.checksum, planned.checksum)
    if same is None and None not in (record.size, planned.size) and record.size != planned.size:
        same = False
    for old, new in ((record.digest, planned.digest), (record.updated, planned.updated)):
        if same is None and old and new:
            same = old == new
    if same is None:
        return Status.UNKNOWN
    return Status.CURRENT if same else Status.CHANGED


def compare(
    manifest: Manifest,
    request: Request,
    listed: Iterable[PlannedFile],
    exists: Callable[[str], bool],
    *,
    complete: bool,
) -> dict[str, tuple[Status, PlannedFile | None]]:
    """Compare the files of ``request`` with what the catalog lists now, by local path.

    ``complete`` is False when a part of the catalog could not be read. A file
    that is not listed is then unknown.
    """
    found: dict[str, tuple[Status, PlannedFile | None]] = {}
    for planned in listed:
        record = manifest.files.get(planned.path)
        if record is None:
            found[planned.path] = (Status.NEW, planned)
        elif record.request == request.id:
            status = status_of(record, planned) if exists(planned.path) else Status.MISSING
            found[planned.path] = (status, planned)
    gone = Status.REMOVED if complete and request.selected is None else Status.UNKNOWN
    for path, record in manifest.files.items():
        if record.request == request.id:
            found.setdefault(path, (gone, None))
    return found
