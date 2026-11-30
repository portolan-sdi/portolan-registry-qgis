"""Read STAC dates and test them against a range of years."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

# The en dash between two years.
DASH = "\u2013"
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


@dataclass(frozen=True)
class DateRange:
    """A range of whole years. A None bound is open.

    ``keep_undated`` keeps data that declares no date at all.
    """

    start_year: int | None = None
    end_year: int | None = None
    keep_undated: bool = True

    @property
    def active(self) -> bool:
        """Return whether the range removes anything."""
        return self.start_year is not None or self.end_year is not None or not self.keep_undated

    def label(self) -> str:
        """Return the range as text, such as ``2020-``, ``-2024``, or ``2020-2024``, with an en dash."""
        return years_label(self.start_year, self.end_year)


def years_label(start: int | None, end: int | None) -> str:
    """Return two years as ``2019-2024``, one year once, or an open end with a dash."""
    if start is None and end is None:
        return ""
    if start is not None and start == end:
        return str(start)
    return f"{'' if start is None else start}{DASH}{'' if end is None else end}"


def parse_datetime(value: object) -> datetime | None:
    """Return an RFC 3339 text as a UTC datetime, or None when it is not one."""
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def from_epoch(value: object) -> datetime | None:
    """Return seconds since 1970 as a UTC datetime, or None for anything else."""
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return None
    try:
        return _EPOCH + timedelta(seconds=value)
    except (OverflowError, ValueError):
        return None


def temporal_extent(document: dict[str, Any]) -> tuple[datetime | None, datetime | None]:
    """Return the start and end of a collection's interval or an item's dates.

    A collection gives ``extent.temporal.interval[0]``. An item gives
    ``start_datetime`` and ``end_datetime``, else ``datetime`` for both.
    """
    if document.get("type") == "Collection":
        extent = document.get("extent")
        temporal = extent.get("temporal") if isinstance(extent, dict) else None
        intervals = temporal.get("interval") if isinstance(temporal, dict) else None
        first = intervals[0] if isinstance(intervals, list) and intervals else None
        if not isinstance(first, list) or len(first) != 2:
            return None, None
        return parse_datetime(first[0]), parse_datetime(first[1])
    properties = document.get("properties")
    props = properties if isinstance(properties, dict) else {}
    start = parse_datetime(props.get("start_datetime"))
    end = parse_datetime(props.get("end_datetime"))
    if start is None and end is None:
        moment = parse_datetime(props.get("datetime"))
        return moment, moment
    return start, end


def in_range(start: datetime | None, end: datetime | None, dates: DateRange | None) -> bool:
    """Return whether the interval from ``start`` to ``end`` overlaps ``dates``.

    A None end of the interval is open. With both None, the data is undated.
    """
    if dates is None or not dates.active:
        return True
    if start is None and end is None:
        return dates.keep_undated
    if (
        dates.start_year is not None
        and end is not None
        and end < datetime(dates.start_year, 1, 1, tzinfo=UTC)
    ):
        return False
    return not (
        dates.end_year is not None
        and start is not None
        and start >= datetime(dates.end_year + 1, 1, 1, tzinfo=UTC)
    )
