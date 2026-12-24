"""The download record, and how it compares with the catalog."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from portolan_registry_qgis.core.dates import DateRange
from portolan_registry_qgis.core.download import PlannedFile, plan, split_collisions
from portolan_registry_qgis.core.manifest import (
    MANIFEST_NAME,
    Manifest,
    ManifestError,
    Record,
    Request,
    Status,
    compare,
    read,
    record_of,
    status_of,
    write,
)
from portolan_registry_qgis.core.scope import Area, Everything, MapView

START = "https://data.test/catalog.json"
# A record whose area has three numbers.
BAD_BOX = json.dumps(
    {
        "version": 1,
        "requests": [
            {
                "start": START,
                "root": START,
                "scope": {"bbox": [1, 2, 3]},
                "dates": None,
                "queried": None,
                "selected": None,
                "documents": [],
                "schemes": {},
            }
        ],
        "files": {},
    }
)
SHA256 = "1220" + "ab" * 32
OTHER_SHA256 = "1220" + "cd" * 32
SHA1 = "1114" + "ab" * 20


def planned(**values):
    return PlannedFile("https://data.test/a.bin", "a.bin", **values)


@pytest.mark.parametrize(
    ("old", "new", "status"),
    [
        ({"checksum": SHA256}, {"checksum": SHA256.upper()}, Status.CURRENT),
        ({"checksum": SHA256}, {"checksum": OTHER_SHA256}, Status.CHANGED),
        # The checksum wins over a new time.
        (
            {"checksum": SHA256, "updated": "2025"},
            {"checksum": SHA256, "updated": "2026"},
            Status.CURRENT,
        ),
        # Another algorithm says nothing, so the time decides.
        (
            {"checksum": SHA1, "updated": "2025"},
            {"checksum": SHA256, "updated": "2026"},
            Status.CHANGED,
        ),
        ({"checksum": SHA1}, {"checksum": SHA256}, Status.UNKNOWN),
        ({"checksum": "zz"}, {"checksum": SHA256}, Status.UNKNOWN),
        ({"size": 5}, {"size": 6}, Status.CHANGED),
        # The same size does not prove the same bytes.
        ({"size": 5}, {"size": 5}, Status.UNKNOWN),
        ({"size": 5, "updated": "2025"}, {"size": 5, "updated": "2026"}, Status.CHANGED),
        ({"size": 5, "updated": "2025"}, {"size": 5, "updated": "2025"}, Status.CURRENT),
        ({"digest": "a"}, {"digest": "b"}, Status.CHANGED),
        ({"digest": "a", "updated": "2025"}, {"digest": "a", "updated": "2026"}, Status.CURRENT),
        ({}, {}, Status.UNKNOWN),
        ({"updated": "2025"}, {}, Status.UNKNOWN),
    ],
)
def test_status(old, new, status):
    assert status_of(Record("r", "https://data.test/a.bin", **old), planned(**new)) is status


@pytest.mark.parametrize(
    "request_",
    [
        Request(START, START),
        Request(START, START, MapView((1, 2, 3, 4)), DateRange(2020, None)),
        Request(START, START, Area("POLYGON((0 0,1 0,1 1,0 0))", (0, 0, 1, 1)), queried="q"),
        Request(
            START, START, selected=("b", "a"), documents=("d",), schemes={"s": {"type": "aws-s3"}}
        ),
    ],
)
def test_round_trip(tmp_path, request_):
    record = Record(request_.id, "u", clip={"url": "u", "sql": ""})
    write(tmp_path, Manifest({request_.id: request_}, {"a": record}))
    back = read(tmp_path)
    assert back is not None
    (request,) = back.requests.values()
    assert request.id == request_.id
    assert request.scope == request_.scope
    assert request.dates == request_.dates
    assert request.schemes == request_.schemes
    assert request.documents == request_.documents
    assert back.files == {"a": record}
    # No temporary file stays.
    assert [path.name for path in tmp_path.iterdir()] == [MANIFEST_NAME]


def test_no_record(tmp_path):
    assert read(tmp_path) is None


@pytest.mark.parametrize(
    "text",
    [
        "{",
        "[]",
        "{}",
        '{"version": 2}',
        '{"version": 1, "requests": [{}], "files": {}}',
        BAD_BOX,
    ],
)
def test_damaged_record(tmp_path, text):
    (tmp_path / MANIFEST_NAME).write_text(text)
    with pytest.raises(ManifestError):
        read(tmp_path)


def test_two_requests_share_a_folder():
    first, second = Request(START, START), Request(START, START, MapView((0, 0, 1, 1)))
    manifest = Manifest()
    manifest.add(first, {"a": Record(first.id, "a"), "b": Record(first.id, "b")})
    manifest.add(second, {"b": Record(second.id, "b")})
    assert set(manifest.requests) == {first.id, second.id}
    # The second request answers for the file that it wrote last.
    listed = [PlannedFile("a", "a"), PlannedFile("b", "b")]
    assert set(compare(manifest, first, listed, lambda _path: True, complete=True)) == {"a"}
    # A request whose files all went to another request goes too.
    manifest.add(second, {"a": Record(second.id, "a")})
    assert set(manifest.requests) == {second.id}


def _statuses(request, listed, *, complete=True, present=("kept", "gone")):
    names = ("kept", "gone", "lost")
    files = {name: Record(request.id, name, updated="2025") for name in names}
    manifest = Manifest({request.id: request}, files)
    found = compare(manifest, request, listed, lambda path: path in present, complete=complete)
    return {path: status for path, (status, _planned) in found.items()}


def test_compare():
    listed = [PlannedFile(name, name, updated="2025") for name in ("kept", "lost", "fresh")]
    assert _statuses(Request(START, START), listed) == {
        "kept": Status.CURRENT,
        "lost": Status.MISSING,
        "fresh": Status.NEW,
        "gone": Status.REMOVED,
    }


def test_nothing_is_removed_when_the_listing_is_not_complete():
    listed = [PlannedFile("kept", "kept", updated="2025")]
    assert _statuses(Request(START, START), listed, complete=False)["gone"] is Status.UNKNOWN
    chosen = Request(START, START, selected=("kept", "gone"))
    assert _statuses(chosen, listed)["gone"] is Status.UNKNOWN


def test_unverified_file_makes_no_claim(tmp_path):
    path = tmp_path / "a.bin"
    path.write_bytes(b"12345")
    file = planned(size=5, updated="2026", checksum=SHA256)
    request = Request(START, START, Everything())
    assert status_of(record_of(file, request, path, "now"), file) is Status.CURRENT
    unverified = record_of(file, request, path, "now", verified=False)
    assert status_of(unverified, file) is Status.UNKNOWN
    assert not unverified.edited(path)
    path.write_bytes(b"123456")
    assert unverified.edited(path)


def test_plan_describes_documents_and_assets():
    document: dict[str, Any] = {
        "type": "Feature",
        "stac_version": "1.0.0",
        "id": "i",
        "properties": {"datetime": None, "updated": "2026-01-01T00:00:00Z"},
        "geometry": None,
        "links": [],
        "assets": {"data": {"href": "./a.bin", "file:size": 5}},
    }
    start = "https://data.test/item.json"
    before, asset = plan(lambda _url: document, start).files
    assert (asset.size, asset.updated) == (5, "2026-01-01T00:00:00Z")
    changed = {**json.loads(json.dumps(document)), "id": "j"}
    after = plan(lambda _url: changed, start).files[0]
    assert before.digest
    assert before.digest != after.digest


def test_catalog_file_cannot_replace_the_record():
    taken = PlannedFile("https://data.test/x", MANIFEST_NAME)
    assert split_collisions([taken]) == ([], [taken])


def test_write_leaves_the_old_record_when_it_fails(tmp_path, monkeypatch):
    request = Request(START, START)
    write(tmp_path, Manifest({request.id: request}, {}))
    before = (tmp_path / MANIFEST_NAME).read_bytes()

    def full(*_args):
        raise OSError(28, "disk full")

    monkeypatch.setattr(Path, "replace", full)
    with pytest.raises(OSError, match="disk full"):
        write(tmp_path, Manifest())
    assert (tmp_path / MANIFEST_NAME).read_bytes() == before
    assert len(list(tmp_path.iterdir())) == 1
