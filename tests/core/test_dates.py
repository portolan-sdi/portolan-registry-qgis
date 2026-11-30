"""STAC dates and ranges of years."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from portolan_registry_qgis.core.dates import (
    DASH,
    DateRange,
    from_epoch,
    in_range,
    parse_datetime,
    temporal_extent,
    years_label,
)

Y2019 = datetime(2019, 6, 1, tzinfo=UTC)
Y2021 = datetime(2021, 6, 1, tzinfo=UTC)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("2020-01-02T03:04:05Z", datetime(2020, 1, 2, 3, 4, 5, tzinfo=UTC)),
        ("2020-01-02T03:04:05+02:00", datetime(2020, 1, 2, 1, 4, 5, tzinfo=UTC)),
        ("2020-01-02", datetime(2020, 1, 2, tzinfo=UTC)),
        ("not a date", None),
        ("", None),
        (None, None),
        (2020, None),
    ],
)
def test_parse_datetime(value, expected):
    assert parse_datetime(value) == expected


def test_from_epoch():
    assert from_epoch(0) == datetime(1970, 1, 1, tzinfo=UTC)
    assert from_epoch(None) is None
    assert from_epoch(True) is None
    assert from_epoch(1e300) is None
    assert from_epoch(float("nan")) is None


def test_from_epoch_before_1970():
    assert from_epoch(-86400) == datetime(1969, 12, 31, tzinfo=UTC)
    assert from_epoch(-5_364_662_400) == datetime(1800, 1, 1, tzinfo=UTC)


@pytest.mark.parametrize(
    ("start", "end", "expected"),
    [(2019, 2024, f"2019{DASH}2024"), (2020, None, f"2020{DASH}"), (None, 2024, f"{DASH}2024")],
)
def test_years_label(start, end, expected):
    assert years_label(start, end) == expected
    assert DateRange(start, end).label() == expected


def test_years_label_of_one_year_and_of_none():
    assert years_label(2020, 2020) == "2020"
    assert years_label(None, None) == ""


def test_a_default_range_is_not_active():
    assert not DateRange().active
    assert DateRange(keep_undated=False).active
    assert DateRange(start_year=2020).active


def test_collection_extent():
    collection = {
        "type": "Collection",
        "extent": {"temporal": {"interval": [["2019-06-01T00:00:00Z", None]]}},
    }
    assert temporal_extent(collection) == (Y2019, None)


@pytest.mark.parametrize(
    "extent",
    [{}, {"temporal": {}}, {"temporal": {"interval": []}}, {"temporal": {"interval": [["x"]]}}],
)
def test_collection_without_an_interval(extent):
    assert temporal_extent({"type": "Collection", "extent": extent}) == (None, None)


def test_item_dates():
    assert temporal_extent(
        {"type": "Feature", "properties": {"datetime": "2019-06-01T00:00:00Z"}}
    ) == (Y2019, Y2019)
    both = {
        "type": "Feature",
        "properties": {
            "datetime": None,
            "start_datetime": "2019-06-01T00:00:00Z",
            "end_datetime": "2021-06-01T00:00:00Z",
        },
    }
    assert temporal_extent(both) == (Y2019, Y2021)
    assert temporal_extent({"type": "Feature"}) == (None, None)


@pytest.mark.parametrize(
    ("start", "end", "dates", "expected"),
    [
        pytest.param(Y2019, Y2021, None, True, id="no-range"),
        pytest.param(None, None, DateRange(2020), True, id="undated-kept"),
        pytest.param(None, None, DateRange(2020, keep_undated=False), False, id="undated-gone"),
        pytest.param(Y2019, Y2021, DateRange(2020, 2020), True, id="overlap"),
        pytest.param(Y2019, Y2019, DateRange(2020), False, id="ends-before"),
        pytest.param(Y2021, Y2021, DateRange(None, 2020), False, id="starts-after"),
        pytest.param(Y2019, None, DateRange(2030), True, id="open-end"),
        pytest.param(None, Y2019, DateRange(None, 2000), True, id="open-start"),
        pytest.param(
            datetime(2020, 12, 31, 23, 59, tzinfo=UTC), None, DateRange(None, 2020), True, id="edge"
        ),
        pytest.param(
            datetime(2021, 1, 1, tzinfo=UTC), None, DateRange(None, 2020), False, id="next"
        ),
    ],
)
def test_in_range(start, end, dates, expected):
    assert in_range(start, end, dates) is expected
