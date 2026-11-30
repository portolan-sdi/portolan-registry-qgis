"""Favorite and recent collections, as plain data that the settings store as JSON."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass

RECENT_LIMIT = 10


@dataclass(frozen=True)
class Bookmark:
    """A collection and the way to it from its root catalog.

    ``path`` holds the hrefs from the child of the root down to ``href``.
    """

    href: str
    title: str
    catalog_href: str
    catalog_title: str
    path: tuple[str, ...]


def _bookmark(raw: object) -> Bookmark | None:
    if not isinstance(raw, dict):
        return None
    text = {key: raw.get(key) for key in ("href", "title", "catalog_href", "catalog_title")}
    if not all(isinstance(value, str) and value for value in text.values()):
        return None
    path = raw.get("path")
    steps = tuple(p for p in path if isinstance(p, str)) if isinstance(path, list) else ()
    return Bookmark(path=steps or (str(text["href"]),), **text)  # type: ignore[arg-type]


def from_json(text: object) -> list[Bookmark]:
    """Return the bookmarks in a JSON list. Bad text or bad entries give nothing."""
    if not isinstance(text, str) or not text:
        return []
    try:
        raw = json.loads(text)
    except ValueError:
        return []
    if not isinstance(raw, list):
        return []
    found = (_bookmark(item) for item in raw)
    return [bookmark for bookmark in found if bookmark is not None]


def to_json(bookmarks: list[Bookmark]) -> str:
    """Return ``bookmarks`` as a JSON list."""
    return json.dumps([{**asdict(b), "path": list(b.path)} for b in bookmarks])


def contains(bookmarks: list[Bookmark], href: str) -> bool:
    """Return whether a bookmark points to ``href``."""
    return any(bookmark.href == href for bookmark in bookmarks)


def toggle(bookmarks: list[Bookmark], bookmark: Bookmark) -> list[Bookmark]:
    """Remove the bookmark with the same href, or add ``bookmark`` at the end."""
    if contains(bookmarks, bookmark.href):
        return [b for b in bookmarks if b.href != bookmark.href]
    return [*bookmarks, bookmark]


def remember(
    recent: list[Bookmark], bookmark: Bookmark, limit: int = RECENT_LIMIT
) -> list[Bookmark]:
    """Put ``bookmark`` first and keep at most ``limit`` entries."""
    return [bookmark, *(b for b in recent if b.href != bookmark.href)][:limit]
