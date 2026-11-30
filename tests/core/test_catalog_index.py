"""Reading and searching a catalog index."""

from __future__ import annotations

import functools
from datetime import UTC, datetime
from http.server import SimpleHTTPRequestHandler

import pytest

from portolan_registry_qgis.core import catalog_index, parquet_query
from portolan_registry_qgis.core.catalog_index import (
    IndexLayoutError,
    IndexRow,
    check_layout,
    fold,
    index_link,
    read_index,
    row_of,
    search,
)
from portolan_registry_qgis.core.dates import DASH, DateRange
from portolan_registry_qgis.core.stac import Link
from tests.index_file import Entry, write_index
from tests.loopback import base_url, serve

ROOT = "https://x.test/bologna/catalog.json"
OTHER = "https://x.test/pergamino/catalog.json"
SUB = "https://x.test/bologna/carta-tecnica/catalog.json"
TITLES = {ROOT: "Bologna Open Data", OTHER: "Pergamino IDE"}


def _row(row_id, title, parents=(ROOT,), **extra):
    values = {
        "id": row_id,
        "href": f"{(parents or (ROOT,))[-1].rsplit('/', 1)[0]}/{row_id}/collection.json",
        "title": title,
        "description": "",
        "keywords": (),
        "license": None,
        "parents": parents,
        "bbox": None,
        "start": None,
        "end": None,
    }
    values.update(extra)
    return IndexRow(**values)


EDIFICI = _row(
    "edifici-particellari",
    "Edifici particellari",
    parents=(ROOT, SUB),
    bbox=(11.2, 44.4, 11.5, 44.6),
    keywords=("buildings",),
)
VERDE = _row(
    "verde-privato",
    "Verde privato",
    description="Private gardens near each edificio.",
    bbox=(11.2, 44.4, 11.5, 44.6),
    start=datetime(2019, 1, 1, tzinfo=UTC),
    end=datetime(2024, 12, 31, tzinfo=UTC),
)
HISTORICOS = _row(
    "edificios-historicos",
    "Edificios históricos",
    parents=(OTHER,),
    bbox=(-60.7, -34.0, -60.4, -33.7),
    start=datetime(2010, 1, 1, tzinfo=UTC),
    end=None,
)
FIJI = _row(
    "fiji",
    "Fiji coastline",
    parents=(OTHER,),
    bbox=(177.0, -19.0, -179.0, -16.0),
    keywords=("coast",),
)
ROWS = [VERDE, HISTORICOS, EDIFICI, FIJI]


def _ids(rows):
    return [row.id for row in rows]


def test_fold_removes_case_and_accents():
    assert fold("Edificios HISTÓRICOS") == "edificios historicos"
    assert fold("Straße") == "strasse"


def test_row_places_itself_in_the_tree():
    assert EDIFICI.catalog_href == ROOT
    assert EDIFICI.path == (SUB, EDIFICI.href)
    assert VERDE.path == (VERDE.href,)
    orphan = _row("x", "X", parents=())
    assert orphan.catalog_href == orphan.href


def test_row_years():
    assert VERDE.years == f"2019{DASH}2024"
    assert HISTORICOS.years == f"2010{DASH}"
    assert EDIFICI.years == ""


def test_search_matches_every_word():
    assert _ids(search(ROWS, "edifici", TITLES)) == [
        "edifici-particellari",
        "edificios-historicos",
        "verde-privato",
    ]
    assert _ids(search(ROWS, "edifici bologna", TITLES)) == [
        "edifici-particellari",
        "verde-privato",
    ]
    assert search(ROWS, "edifici nowhere", TITLES) == []


def test_search_ranks_title_then_keywords_then_catalog_then_description():
    rows = [
        _row("d", "Zeta", description="roads of the city"),
        _row("c", "Yankee", parents=(OTHER,)),
        _row("b", "Xray", keywords=("roads",)),
        _row("a", "Roads", parents=(OTHER,)),
    ]
    titles = {ROOT: "Bologna", OTHER: "Roads authority"}
    assert _ids(search(rows, "roads", titles)) == ["a", "b", "c", "d"]


def test_search_ignores_accents_and_case():
    assert _ids(search(ROWS, "HISTORICOS", TITLES)) == ["edificios-historicos"]


def test_search_by_catalog_title_lists_its_collections():
    assert _ids(search(ROWS, "pergamino", TITLES)) == ["edificios-historicos", "fiji"]


def test_empty_text_keeps_every_row():
    assert len(search(ROWS, "  ", TITLES)) == len(ROWS)


def test_search_in_the_map_view():
    assert _ids(search(ROWS, "", TITLES, view=(11.0, 44.0, 12.0, 45.0))) == [
        "edifici-particellari",
        "verde-privato",
    ]


def test_search_in_a_view_across_the_antimeridian():
    assert _ids(search(ROWS, "", TITLES, view=(-179.5, -18.0, -178.0, -17.0))) == ["fiji"]


def test_search_keeps_a_row_without_a_bbox_in_any_view():
    rows = [_row("nowhere", "Nowhere")]
    assert _ids(search(rows, "", TITLES, view=(0.0, 0.0, 1.0, 1.0))) == ["nowhere"]


def test_search_by_dates():
    since_2020 = DateRange(start_year=2020)
    assert _ids(search(ROWS, "", TITLES, dates=since_2020)) == [
        "edifici-particellari",
        "edificios-historicos",
        "fiji",
        "verde-privato",
    ]
    dated = DateRange(start_year=2020, keep_undated=False)
    assert _ids(search(ROWS, "", TITLES, dates=dated)) == [
        "edificios-historicos",
        "verde-privato",
    ]
    before_2015 = DateRange(end_year=2014, keep_undated=False)
    assert _ids(search(ROWS, "", TITLES, dates=before_2015)) == ["edificios-historicos"]


def test_index_link():
    parquet = "application/vnd.apache.parquet"
    links = (
        Link("data", "https://x.test/a.json", type="application/json"),
        Link("data", "https://x.test/b.parquet", type=f" {parquet.upper()} "),
    )
    assert index_link(links) == "https://x.test/b.parquet"
    assert index_link(links[:1]) is None
    assert index_link((Link("data", "https://x.test/c.parquet"),)) is None


def test_check_layout():
    check_layout(catalog_index.REQUIRED)
    with pytest.raises(IndexLayoutError, match="no license, parents column"):
        check_layout(catalog_index.REQUIRED - {"parents", "license"})


def test_row_of_skips_a_row_without_an_href():
    blank = (None, None, None, None, None, None, None, None, None, None, None, None, None)
    assert row_of(blank) is None


def test_row_of_resolves_hrefs_as_registry_links_do():
    base = "https://registry.test/v0.1/collections.parquet"
    website = "http://example.s3-website-us-west-2.amazonaws.com/catalog.json"
    values: tuple[object, ...] = ("c", "./c/collection.json", "C", "", [], None, [website])
    row = row_of((*values, None, None, None, None, None, None), base)
    assert row is not None
    assert row.href == "https://registry.test/v0.1/c/collection.json"
    assert row.catalog_href == "https://example.s3.us-west-2.amazonaws.com/catalog.json"


def test_catalog_titles_match_like_same_href():
    rows = [_row("a", "A", parents=("HTTPS://Data.test:443/a%20b/catalog.json",)), _row("b", "B")]
    titles = catalog_index.catalog_titles(
        rows, [("https://data.test/a b/catalog.json", "A catalog"), ("https://other/", "Other")]
    )
    assert titles == {"HTTPS://Data.test:443/a%20b/catalog.json": "A catalog"}


def test_row_of_fills_missing_text():
    values = ("", "https://x.test/c.json", None, None, ["a", 1, ""], "", None)
    row = row_of((*values, "x", None, None, None, True, None))
    assert row is not None
    assert row.id == row.title == "https://x.test/c.json"
    assert row.keywords == ("a",)
    assert row.license is None
    assert row.parents == ()
    assert row.bbox is None
    assert row.start is None


@pytest.fixture(scope="module")
def con():
    pytest.importorskip("duckdb")
    connection = parquet_query.connection()
    yield connection
    parquet_query.close()


class _QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, format, *args):
        pass


@pytest.fixture(scope="module")
def served(tmp_path_factory, con):
    """Serve an index with two collections and a catalog, and one with no parents."""
    folder = tmp_path_factory.mktemp("index")
    entries = [
        Entry("bologna", ROOT, "Bologna", type="Catalog"),
        Entry(
            "edifici",
            "https://x.test/bologna/edifici/collection.json",
            "Edifici",
            parents=(ROOT,),
            bbox=(11.2, 44.4, 11.5, 44.6),
            start="2019-01-01T00:00:00Z",
            end="2024-12-31T00:00:00+01:00",
            keywords=("buildings",),
            description="Building footprints",
        ),
        Entry("bare", "https://x.test/bologna/bare/collection.json", parents=(ROOT, SUB)),
    ]
    write_index(con, folder / "collections.parquet", entries)
    write_index(con, folder / "old.parquet", entries, drop=("parents",))
    write_index(con, folder / "plain.parquet", entries, drop=("title", "keywords"))
    handler = functools.partial(_QuietHandler, directory=str(folder))
    with serve(handler) as server:
        yield base_url(server)


def test_read_index_without_the_should_columns(con, served):
    rows = read_index(con, f"{served}/plain.parquet")
    assert [(row.id, row.title, row.keywords) for row in rows] == [
        ("edifici", "edifici", ()),
        ("bare", "bare", ()),
    ]


def test_read_index(con, served):
    rows = read_index(con, f"{served}/collections.parquet")
    assert [row.id for row in rows] == ["edifici", "bare"]
    edifici, bare = rows
    assert edifici.title == "Edifici"
    assert edifici.keywords == ("buildings",)
    assert edifici.parents == (ROOT,)
    assert edifici.bbox == (11.2, 44.4, 11.5, 44.6)
    assert edifici.start == datetime(2019, 1, 1, tzinfo=UTC)
    assert edifici.end == datetime(2024, 12, 30, 23, tzinfo=UTC)
    assert edifici.license == "CC-BY-4.0"
    assert bare.title == "bare"
    assert bare.path == (SUB, "https://x.test/bologna/bare/collection.json")
    assert bare.keywords == ()


def test_read_index_refuses_an_unknown_layout(con, served):
    with pytest.raises(IndexLayoutError, match="no parents column"):
        read_index(con, f"{served}/old.parquet")


def test_read_index_of_a_missing_file(con, served):
    import duckdb

    with pytest.raises(duckdb.Error):
        read_index(con, f"{served}/gone.parquet")
