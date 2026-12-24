"""Write small catalog index files for the tests of both suites."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from pathlib import Path

_COLUMNS = (
    ("type", "VARCHAR"),
    ("id", "VARCHAR"),
    ("href", "VARCHAR"),
    ("links", "STRUCT(href VARCHAR, rel VARCHAR, type VARCHAR, title VARCHAR)[]"),
    ("parents", "STRUCT(id VARCHAR, href VARCHAR)[]"),
    ("bbox", "STRUCT(xmin DOUBLE, ymin DOUBLE, xmax DOUBLE, ymax DOUBLE)"),
    ("start_datetime", "TIMESTAMPTZ"),
    ("end_datetime", "TIMESTAMPTZ"),
    ("description", "VARCHAR"),
    ("license", "VARCHAR"),
    ("original", "VARCHAR"),
    ("title", "VARCHAR"),
    ("keywords", "VARCHAR[]"),
    ("producers", "VARCHAR[]"),
)


@dataclass(frozen=True)
class Entry:
    """One row of a test index. ``parents`` holds the ancestor hrefs, root first."""

    id: str
    href: str
    title: str | None = None
    parents: tuple[str, ...] = ()
    bbox: tuple[float, float, float, float] | None = None
    start: str | None = None
    end: str | None = None
    keywords: tuple[str, ...] | None = None
    description: str = ""
    license: str | None = "CC-BY-4.0"
    type: str = "Collection"
    producers: tuple[str, ...] | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    def values(self) -> list[object]:
        """Return the row in the order of the index columns."""
        box = None
        if self.bbox is not None:
            box = dict(zip(("xmin", "ymin", "xmax", "ymax"), self.bbox, strict=True))
        return [
            self.type,
            self.id,
            self.href,
            [],
            [{"id": href.rsplit("/", 2)[-2], "href": href} for href in self.parents],
            box,
            self.start,
            self.end,
            self.description,
            self.license,
            json.dumps({"type": self.type, "id": self.id, **self.extra}),
            self.title,
            None if self.keywords is None else list(self.keywords),
            None if self.producers is None else list(self.producers),
        ]


def write_index(con: Any, path: Path, entries: list[Entry], drop: tuple[str, ...] = ()) -> Path:
    """Write ``entries`` as a catalog index at ``path``, without the ``drop`` columns."""
    cur = con.cursor()
    try:
        declared = ", ".join(f"{name} {kind}" for name, kind in _COLUMNS)
        cur.execute(f"CREATE OR REPLACE TEMP TABLE index_rows ({declared})")
        marks = ", ".join("?" for _ in _COLUMNS)
        for entry in entries:
            cur.execute(f"INSERT INTO index_rows VALUES ({marks})", entry.values())
        kept = ", ".join(name for name, _kind in _COLUMNS if name not in drop)
        cur.execute(f"COPY (SELECT {kept} FROM index_rows) TO '{path}' (FORMAT parquet)")
    finally:
        cur.close()
    return path
