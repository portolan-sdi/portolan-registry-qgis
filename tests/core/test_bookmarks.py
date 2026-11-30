"""Favorite and recent collections."""

from __future__ import annotations

import pytest

from portolan_registry_qgis.core.bookmarks import (
    Bookmark,
    contains,
    from_json,
    remember,
    to_json,
    toggle,
)


def _bookmark(name):
    href = f"https://x.test/{name}/collection.json"
    return Bookmark(href, name.title(), "https://x.test/catalog.json", "X", (href,))


A, B, C = _bookmark("a"), _bookmark("b"), _bookmark("c")


def test_json_round_trip():
    nested = Bookmark("https://x.test/s/c.json", "C", "https://x.test/r.json", "R", ("s", "c"))
    assert from_json(to_json([A, nested])) == [A, nested]


@pytest.mark.parametrize("text", [None, "", "{", "{}", "3"])
def test_bad_json_gives_nothing(text):
    assert from_json(text) == []


def test_bad_entries_are_skipped():
    text = to_json([A])[:-1] + ', {"href": "x"}, 3, {"href": "h", "title": "t", '
    text += '"catalog_href": "c", "catalog_title": "C"}]'
    assert from_json(text) == [A, Bookmark("h", "t", "c", "C", ("h",))]


def test_toggle():
    assert toggle([A], B) == [A, B]
    assert toggle([A, B], B) == [A]
    assert contains([A, B], B.href)
    assert not contains([A], B.href)


def test_remember_puts_the_last_first_without_duplicates():
    assert remember([A, B], C) == [C, A, B]
    assert remember([A, B, C], B) == [B, A, C]
    assert remember([A, B, C], C, limit=2) == [C, A]
