"""Property tests for reading item files from a stac-geoparquet item mirror."""

from __future__ import annotations

import contextlib
import tempfile
from datetime import UTC, datetime
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from portolan_registry_qgis.core import mirror, parquet_query, scope
from tests import duck
from tests.property import strategies

# Whole degrees, so DuckDB and Python compare the same values.
boxes = strategies.boxes(st.integers(-180, 180).map(float), st.integers(-90, 90).map(float))


# Rows can give longitudes past 180°, or no bbox at all.
shifted = boxes.map(lambda box: (box[0] + 360, box[1], box[2] + 360, box[3]))
rows_boxes = st.one_of(boxes, shifted, st.none())


@given(st.lists(rows_boxes, min_size=1, max_size=8), boxes)
def test_the_mirror_query_keeps_every_item_in_the_view(
    items: list[strategies.Box | None], view: strategies.Box
) -> None:
    pytest.importorskip("duckdb")

    chosen = scope.MapView(view)
    rows = [
        None if box is None else dict(zip(("xmin", "ymin", "xmax", "ymax"), box, strict=True))
        for box in items
    ]
    with tempfile.TemporaryDirectory() as folder, contextlib.closing(duck.connect()) as con:
        path = str(Path(folder) / "items.parquet")
        con.execute(
            "CREATE TABLE m (id VARCHAR, "
            "bbox STRUCT(xmin DOUBLE, ymin DOUBLE, xmax DOUBLE, ymax DOUBLE), assets VARCHAR)"
        )
        con.executemany(
            "INSERT INTO m VALUES (?, ?, '{}')", [[str(i), r] for i, r in enumerate(rows)]
        )
        con.execute(f"COPY m TO '{path}' (FORMAT parquet)")
        sql, params = mirror.mirror_query(parquet_query.read_plan(con, path), chosen)
        found = {row[-1] for row in con.execute(sql, [path, *params]).fetchall()}
    # The query keeps the rows that intersects keeps, also across the antimeridian.
    assert found == {str(i) for i, box in enumerate(items) if scope.intersects(box, chosen)}


@given(st.text())
def test_skipped_path_reads_back_the_path_of_a_gdal_message(path: str) -> None:
    assert mirror.skipped_path(f"Can't open {path}. Skipping it") == path


@given(st.lists(st.one_of(strategies.files, strategies.folders.map("{}a.tif".format)), max_size=6))
def test_split_files_divides_the_files_in_order(files: list[str]) -> None:
    hrefs = [f"https://x.test/{name}" if "://" not in name else name for name in files]
    cogs, tables = mirror.split_files(hrefs)
    assert sorted(cogs + tables) == sorted(hrefs)
    assert all(href.endswith(".parquet") for href in tables)
    assert cogs == [href for href in hrefs if href in cogs]
    assert tables == [href for href in hrefs if href in tables]


# A few footprints and a few years, so stacks are common.
footprints = st.sampled_from([(0.0, 0.0, 5.0, 5.0), (5.0, 0.0, 10.0, 5.0), None])
years = st.one_of(st.none(), st.integers(2000, 2003))


@st.composite
def item_files(draw: st.DrawFn) -> list[mirror.ItemFile]:
    """Draw item files with repeated footprints and dates, each with its own href."""
    drawn = draw(st.lists(st.tuples(footprints, years), min_size=1, max_size=10))
    files = []
    for index, (bbox, year) in enumerate(drawn):
        start = None if year is None else datetime(year, 1, 1, tzinfo=UTC)
        end = None if year is None else datetime(year, 12, 31, 23, 59, 59, tzinfo=UTC)
        files.append(mirror.ItemFile(f"https://x.test/{index}.tif", bbox, start, end))
    return files


@given(item_files())
def test_latest_period_keeps_one_date_of_each_stacked_footprint(
    files: list[mirror.ItemFile],
) -> None:
    period = mirror.latest_period(files)
    assert period.files
    assert set(period.files) <= set(files)
    assert [file for file in files if file in period.files] == list(period.files)
    seen: dict[object, set[object]] = {}
    for file in period.files:
        if file.bbox is not None:
            seen.setdefault(file.bbox, set()).add((file.start, file.end))
    assert all(len(dates) == 1 for dates in seen.values())
    # A file whose footprint has one date, or no footprint, always stays.
    dates_of: dict[object, set[object]] = {}
    for file in files:
        if file.bbox is not None:
            dates_of.setdefault(file.bbox, set()).add((file.start, file.end))
    for file in files:
        if file.bbox is None or len(dates_of[file.bbox]) == 1:
            assert file in period.files
    # Each footprint keeps a file.
    assert set(dates_of) == set(seen)
    # A stack needs STACK_SHARE of the footprints to repeat, and then names its dates.
    repeated = sum(len(dates) > 1 for dates in dates_of.values())
    if repeated == 0:
        assert period.files == tuple(files)
    stacked = repeated > 0 and repeated >= mirror.STACK_SHARE * len(dates_of)
    assert (period.dates > 1) == stacked
    assert bool(period.label) == stacked
