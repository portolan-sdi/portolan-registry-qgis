from __future__ import annotations

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from portolan_registry_qgis.core.dates import DateRange
from portolan_registry_qgis.core.download import (
    PlannedFile,
    Walk,
    clipped_path,
    local_path,
    plan,
    split_collisions,
    walk,
)
from portolan_registry_qgis.core.scope import Area, Everything, MapView, Wanted
from portolan_registry_qgis.core.stac import Fetched
from tests.stac_builders import make_catalog, make_collection, make_item

FIXTURES = Path(__file__).parent.parent / "fixtures" / "anncsu"
ROOT = "https://pub-1e760dc850cb4a5aa5f8afb77713f8cd.r2.dev/catalog.json"
BASE = ROOT.rsplit("/", 1)[0]


@pytest.mark.parametrize(
    ("url", "path"),
    [
        (f"{BASE}/catalog.json", "catalog.json"),
        (f"{BASE}/indirizzi/collection.json", "indirizzi/collection.json"),
        (f"{BASE}/a%20b/c.parquet", "a_b/c.parquet"),
        ("https://other.test/x/y.tif", "_external/other.test/x/y.tif"),
        # Traversal and odd characters cannot escape the target folder.
        (f"{BASE}/../../etc/passwd", "etc/passwd"),
        ("https://other.test/..%2F..%2Fsecret", "_external/other.test/secret"),
        ("https://other.test/", "_external/other.test"),
        ("https://other.test", "_external/other.test"),
        # Same host, different scheme: not under the root.
        (BASE.replace("https", "http") + "/a.json", "_external/" + BASE[8:] + "/a.json"),
    ],
)
def test_local_path(url, path):
    assert local_path(url, ROOT) == path


def fake_fetch(documents):
    def fetch(url):
        if url not in documents:
            msg = f"404 {url}"
            raise OSError(msg)
        return documents[url]

    return fetch


def anncsu_documents():
    catalog = json.loads((FIXTURES / "catalog.json").read_text(encoding="utf-8"))
    collection = json.loads((FIXTURES / "indirizzi/collection.json").read_text(encoding="utf-8"))
    return {ROOT: catalog, f"{BASE}/indirizzi/collection.json": collection}


def test_plan_walks_catalog_and_records_failures():
    result = plan(fake_fetch(anncsu_documents()), ROOT)
    paths = [f.path for f in result.files]
    assert paths[:2] == ["catalog.json", "indirizzi/collection.json"]
    assert "anncsu-indirizzi.parquet" in paths
    assert "anncsu-indirizzi.pmtiles" in paths
    assert "indirizzi/styles/indirizzi.json" in paths
    # The PMTiles link and the "visual" asset name the same file once.
    assert paths.count("anncsu-indirizzi.pmtiles") == 1
    assert [url for url, _ in result.failures] == [
        f"{BASE}/indirizzi-h3/collection.json",
        f"{BASE}/rilasci/collection.json",
    ]
    assert result.known_bytes >= 1059267903 + 333155352
    assert result.unknown_sizes == 2
    assert not result.truncated


def test_plan_of_one_collection_keeps_catalog_layout():
    href = f"{BASE}/indirizzi/collection.json"
    result = plan(fake_fetch(anncsu_documents()), href, root=ROOT)
    assert result.files[0].path == "indirizzi/collection.json"
    data = next(f for f in result.files if f.path == "anncsu-indirizzi.parquet")
    assert data.size == 1059267903
    assert data.checksum is not None
    assert data.checksum.startswith("1220")
    assert result.failures == []


def test_plan_stops_at_the_limit_and_on_cancel():
    documents = anncsu_documents()
    assert plan(fake_fetch(documents), ROOT, how=Walk(max_documents=1)).truncated
    cancelled = plan(fake_fetch(documents), ROOT, how=Walk(cancelled=lambda: True))
    assert cancelled.files == []


def test_plan_skips_cycles():
    a = "https://x.test/a/catalog.json"
    documents = {
        a: make_catalog("a", ["./b/catalog.json"]),
        "https://x.test/a/b/catalog.json": make_catalog("b", ["../catalog.json"]),
    }
    result = plan(fake_fetch(documents), a)
    assert [f.path for f in result.files] == ["catalog.json", "b/catalog.json"]


def item_collection():
    """A collection of three items: west, east, and one with no bbox."""
    root = "https://x.test/c/collection.json"
    documents = {root: make_collection("c", [f"./{key}.json" for key in ("w", "e", "n")])}
    boxes = {"w": [0, 0, 1, 1], "e": [10, 0, 11, 1], "n": None}
    for key, bbox in boxes.items():
        documents[f"https://x.test/c/{key}.json"] = make_item(
            key, bbox, assets={"data": {"href": f"./{key}.tif", "roles": ["data"]}}
        )
    return root, documents


def test_plan_keeps_the_items_in_the_scope():
    root, documents = item_collection()
    every = plan(fake_fetch(documents), root, wanted=Wanted(Everything()))
    assert len(every.files) == 7
    assert every.outside == 0
    west = plan(fake_fetch(documents), root, wanted=Wanted(MapView((-1, -1, 2, 2))))
    # The collection stays. The item with no bbox stays, because the test
    # cannot rule it out.
    assert [f.path for f in west.files] == ["collection.json", "w.json", "w.tif", "n.json", "n.tif"]
    assert west.outside == 1
    east = Area("POLYGON((10 0, 12 0, 12 2, 10 0))", (10, 0, 12, 2))
    assert [f.path for f in plan(fake_fetch(documents), root, wanted=Wanted(east)).files][1:3] == [
        "e.json",
        "e.tif",
    ]
    # Without a scope, the plan keeps every item, as before.
    assert plan(fake_fetch(documents), root).outside == 0


def fan_out(count):
    """A catalog with ``count`` child catalogs, keyed by URL."""
    root = "https://x.test/catalog.json"
    children = [f"https://x.test/c{i}/catalog.json" for i in range(count)]
    documents = {root: make_catalog("root", [f"./c{i}/catalog.json" for i in range(count)])}
    for i, href in enumerate(children):
        documents[href] = make_catalog(f"c{i}")
    return root, children, documents


def test_walk_reads_a_level_in_parallel():
    # Every child read waits until 8 reads are in flight. A walk that reads
    # one document at a time breaks the barrier and fails.
    root, children, documents = fan_out(16)
    barrier = threading.Barrier(8, timeout=10)
    lock = threading.Lock()
    active = peak = 0

    def fetch(url):
        nonlocal active, peak
        if url == root:
            return documents[url]
        with lock:
            active += 1
            peak = max(peak, active)
        try:
            barrier.wait()
        finally:
            with lock:
                active -= 1
        return documents[url]

    with ThreadPoolExecutor(8) as executor:
        result = plan(fetch, root, how=Walk(executor=executor))
    assert result.failures == []
    assert peak == 8
    assert [f.url for f in result.files] == [root, *children]


def test_walk_keeps_link_order_when_reads_finish_out_of_order():
    root, children, documents = fan_out(12)
    failing = children[3]
    del documents[failing]

    def fetch(url):
        # Later links answer first.
        if url != root:
            time.sleep(0.002 * (12 - children.index(url)))
        if url not in documents:
            msg = f"404 {url}"
            raise OSError(msg)
        return documents[url]

    with ThreadPoolExecutor(4) as executor:
        result = plan(fetch, root, how=Walk(executor=executor))
    assert [f.url for f in result.files] == [root, *(c for c in children if c != failing)]
    assert result.failures == [(failing, f"404 {failing}")]


def test_walk_respects_the_limit_inside_a_level():
    root, _children, documents = fan_out(20)
    reads = []

    def fetch(url):
        reads.append(url)
        return documents[url]

    with ThreadPoolExecutor(4) as executor:
        result = plan(fetch, root, how=Walk(max_documents=5, executor=executor))
    assert len(reads) == 5
    assert len(result.files) == 5
    assert result.truncated


def test_walk_stops_reading_on_cancel():
    root, _children, documents = fan_out(40)
    reads = []
    stop = threading.Event()

    def fetch(url):
        reads.append(url)
        if len(reads) >= 3:
            stop.set()
        return documents[url]

    with ThreadPoolExecutor(2) as executor:
        plan(fetch, root, how=Walk(cancelled=stop.is_set, executor=executor))
    # The reads already started may finish. No new read starts.
    assert len(reads) <= 4


def test_walk_uses_a_given_executor_and_leaves_it_open():
    root, children, documents = fan_out(6)
    threads = set()

    def fetch(url):
        threads.add(threading.current_thread().name)
        return documents[url]

    with ThreadPoolExecutor(2, thread_name_prefix="caller") as executor:
        result = plan(fetch, root, how=Walk(executor=executor))
        assert executor.submit(lambda: "open").result() == "open"
    assert [f.url for f in result.files] == [root, *children]
    assert threads
    assert all(name.startswith("caller") for name in threads)


def test_walk_without_an_executor_reads_in_the_calling_thread():
    # QGIS requests need QThreads, so the default must not start threads.
    root, children, documents = fan_out(5)
    threads = set()

    def fetch(url):
        threads.add(threading.current_thread())
        return documents[url]

    result = plan(fetch, root)
    assert threads == {threading.current_thread()}
    assert [f.url for f in result.files] == [root, *children]


def test_walk_reads_below_a_slow_sibling():
    # Document a is slow. Its sibling b has children. The walk must read
    # b's children while a is still in flight, or a times out.
    root = "https://x.test/catalog.json"
    a, b = "https://x.test/a/catalog.json", "https://x.test/b/catalog.json"
    grandchildren = [f"https://x.test/b/c{i}/catalog.json" for i in range(4)]
    documents = {
        root: make_catalog("root", ["./a/catalog.json", "./b/catalog.json"]),
        a: make_catalog("a"),
        b: make_catalog("b", [f"./c{i}/catalog.json" for i in range(4)]),
    }
    for i, href in enumerate(grandchildren):
        documents[href] = make_catalog(f"c{i}")
    below_b = threading.Semaphore(0)

    def fetch(url):
        if url == a:
            for _ in grandchildren:
                if not below_b.acquire(timeout=10):
                    msg = "the walk waited for a before it read below b"
                    raise OSError(msg)
        if url in grandchildren:
            below_b.release()
        return documents[url]

    with ThreadPoolExecutor(8) as executor:
        result = plan(fetch, root, how=Walk(executor=executor))
    assert result.failures == []
    # The plan still lists the documents breadth first.
    assert [f.url for f in result.files] == [root, a, b, *grandchildren]


def test_split_collisions_keeps_the_first_file_per_path():
    first = PlannedFile("https://x.test/a%20b.bin", "a_b.bin")
    same = PlannedFile("https://x.test/a_b.bin", "a_b.bin")
    case = PlannedFile("https://x.test/A_B.bin", "A_B.bin")
    other = PlannedFile("https://x.test/c.bin", "c.bin")
    keep, clashes = split_collisions([first, same, other, case])
    assert keep == [first, other]
    assert clashes == [same, case]


def test_clipped_path():
    assert clipped_path(f"{BASE}/a/b.parquet", ROOT) == "a/b.gpkg"
    assert clipped_path(f"{BASE}/b.GeoParquet", ROOT) == "b.gpkg"
    assert clipped_path(f"{BASE}/notes.txt", ROOT) == "notes.txt.gpkg"


SC = "https://bucket.s3.amazonaws.com/acct/repo"
SC_BUCKET = "s3://bucket/acct/repo"


def _partitioned_catalog(glob_href):
    collection = make_collection(
        "col",
        assets={"data": {"href": glob_href, "roles": ["data"]}},
    )
    return {f"{SC}/col/collection.json": collection}


def test_plan_lists_the_files_of_a_partitioned_asset():
    asked = []

    def list_glob(url):
        asked.append(url)
        return [f"{SC_BUCKET}/col/zone=1/a.parquet", f"{SC_BUCKET}/col/zone=2/b.parquet"]

    documents = _partitioned_catalog("./zone=*/*.parquet")
    result = plan(
        fake_fetch(documents),
        f"{SC}/col/collection.json",
        root=f"{SC}/catalog.json",
        how=Walk(list_glob=list_glob),
    )
    assert asked == [f"{SC_BUCKET}/col/zone=*/*.parquet"]
    assert [f.path for f in result.files] == [
        "col/collection.json",
        "col/zone=1/a.parquet",
        "col/zone=2/b.parquet",
    ]
    assert result.files[1].url == f"{SC}/col/zone=1/a.parquet"
    assert result.unlisted == []


def test_plan_reports_a_glob_it_cannot_list():
    https_only = {
        "https://pub.test/col/collection.json": make_collection(
            "col", assets={"data": {"href": "./*.parquet", "roles": ["data"]}}
        )
    }
    result = plan(fake_fetch(https_only), "https://pub.test/col/collection.json")
    assert [f.path for f in result.files] == ["collection.json"]
    assert result.failures == []
    ((glob, reason),) = result.unlisted
    assert glob == "https://pub.test/col/*.parquet"
    assert "HTTPS" in reason
    no_duckdb = plan(fake_fetch(_partitioned_catalog("./*.parquet")), f"{SC}/col/collection.json")
    assert "DuckDB" in no_duckdb.unlisted[0][1]

    def broken(_url):
        msg = "listing refused"
        raise OSError(msg)

    failed = plan(
        fake_fetch(_partitioned_catalog("./*.parquet")),
        f"{SC}/col/collection.json",
        how=Walk(list_glob=broken),
    )
    assert failed.unlisted[0][1] == "listing refused"

    def no_bucket(_url):
        msg = "NoSuchBucket: The specified bucket does not exist"
        raise OSError(msg)

    missing = plan(
        fake_fetch(_partitioned_catalog("./*.parquet")),
        f"{SC}/col/collection.json",
        how=Walk(list_glob=no_bucket),
    )
    assert "Amazon S3 has no bucket named bucket" in missing.unlisted[0][1]


def test_plan_downloads_the_items_of_an_https_glob_without_a_note():
    documents = {
        "https://pub.test/col/collection.json": make_collection(
            "col",
            ["./a/a.json"],
            assets={"data": {"href": "./*/*.parquet", "roles": ["data"]}},
        ),
        "https://pub.test/col/a/a.json": make_item(
            "a", assets={"data": {"href": "./a.parquet", "roles": ["data"]}}
        ),
    }
    result = plan(fake_fetch(documents), "https://pub.test/col/collection.json")
    assert result.unlisted == []
    assert [f.path for f in result.files] == ["collection.json", "a/a.json", "a/a.parquet"]


def test_plan_resolves_against_the_url_after_a_redirect():
    collection = make_collection("col", assets={"data": {"href": "./a.parquet", "roles": ["data"]}})

    def fetch(url):
        return Fetched(collection, "https://real.test/x/col/collection.json")

    result = plan(fetch, "https://short.test/abc", root="https://real.test/x/catalog.json")
    assert result.files[-1].url == "https://real.test/x/col/a.parquet"


def test_clipped_path_of_a_glob_names_the_partition_folder():
    assert clipped_path(f"{BASE}/col/zone=*/a*.parquet", ROOT) == "col/col.gpkg"


def test_plan_keeps_the_items_in_the_dates():
    root = "https://x.test/c/collection.json"
    documents = {root: make_collection("c", [f"./{key}.json" for key in ("old", "new", "none")])}
    moments = {"old": "2010-06-01T00:00:00Z", "new": "2022-06-01T00:00:00Z", "none": None}
    for key, moment in moments.items():
        documents[f"https://x.test/c/{key}.json"] = make_item(
            key,
            [0, 0, 1, 1],
            properties={"datetime": moment},
            assets={"data": {"href": f"./{key}.tif", "roles": ["data"]}},
        )
    recent = plan(fake_fetch(documents), root, wanted=Wanted(Everything(), DateRange(2020)))
    assert [f.path for f in recent.files] == [
        "collection.json",
        "new.json",
        "new.tif",
        "none.json",
        "none.tif",
    ]
    assert (recent.outside, recent.other_dates) == (0, 1)
    dated = Wanted(Everything(), DateRange(2020, keep_undated=False))
    assert plan(fake_fetch(documents), root, wanted=dated).other_dates == 2


STORED = "https://data.test/stored/collection.json"
STORED_SCHEMES = {
    "store": {"type": "custom-s3", "platform": "https://store.test", "bucket": "tiles"}
}


def _stored_documents():
    """Return a collection whose schemes resolve the s3:// href of its item."""
    item = make_item(
        "a",
        [11.0, 44.0, 11.5, 44.5],
        [{"rel": "collection", "href": "../collection.json"}],
        properties={"datetime": None},
        assets={
            "image": {
                "href": "s3://tiles/a/a.tif",
                "type": "image/tiff; application=geotiff",
                "roles": ["data"],
                "storage:refs": ["store"],
            }
        },
    )
    collection = {**make_collection("stored", ["./a/a.json"]), "storage:schemes": STORED_SCHEMES}
    return {STORED: collection, "https://data.test/stored/a/a.json": item}


def test_walk_gives_each_item_the_storage_schemes_of_its_collection():
    documents = _stored_documents()
    walked = list(walk(fake_fetch(documents), STORED, []))
    assert walked[1].assets[0].href == "https://store.test/tiles/a/a.tif"
    # An item at the start takes the schemes that the walk gives it.
    item = "https://data.test/stored/a/a.json"
    (alone,) = walk(fake_fetch(documents), item, [], Walk(schemes=STORED_SCHEMES))
    assert alone.assets[0].href == "https://store.test/tiles/a/a.tif"
    (bare,) = walk(fake_fetch(documents), item, [])
    assert bare.assets[0].href == "https://tiles.s3.amazonaws.com/a/a.tif"


def test_walk_keeps_the_schemes_after_a_redirect():
    documents = _stored_documents()
    moved = "https://short.test/stored"
    documents[moved] = Fetched(documents[STORED], STORED)
    walked = list(walk(fake_fetch(documents), moved, []))
    assert walked[1].assets[0].href == "https://store.test/tiles/a/a.tif"


def test_plan_downloads_from_the_scheme_of_the_collection():
    found = plan(fake_fetch(_stored_documents()), STORED)
    assert "https://store.test/tiles/a/a.tif" in [file.url for file in found.files]
