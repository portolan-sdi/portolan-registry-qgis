"""Property tests for the collection search."""

from __future__ import annotations

from hypothesis import given
from hypothesis import strategies as st

from portolan_registry_qgis.core.catalog_index import IndexRow, fold, search
from portolan_registry_qgis.core.dates import DateRange, from_epoch
from tests.property import strategies

ROOTS = ("https://x.test/a/catalog.json", "https://x.test/b/catalog.json")
words = st.text(alphabet="abcdeÉé íñ", max_size=12)
# Seconds from 1990 to 2030.
moments = st.one_of(st.none(), st.integers(631_152_000, 1_893_456_000).map(from_epoch))


@st.composite
def rows(draw: st.DrawFn) -> IndexRow:
    """Return one collection of the index, under one of two roots."""
    ident = draw(st.text(alphabet="abc", min_size=1, max_size=6))
    root = draw(st.sampled_from(ROOTS))
    box = draw(st.one_of(st.none(), strategies.bboxes()))
    return IndexRow(
        id=ident,
        href=f"{root.rsplit('/', 1)[0]}/{ident}/collection.json",
        title=draw(words),
        description=draw(words),
        keywords=tuple(draw(st.lists(words, max_size=3))),
        license=None,
        parents=(root,),
        bbox=None if box is None else (box[0], box[1], box[2], box[3]),
        start=draw(moments),
        end=draw(moments),
    )


titles = st.fixed_dictionaries({ROOTS[0]: words, ROOTS[1]: words})
ranges = st.one_of(
    st.none(),
    st.builds(
        DateRange,
        st.one_of(st.none(), st.integers(1990, 2030)),
        st.one_of(st.none(), st.integers(1990, 2030)),
        st.booleans(),
    ),
)


@given(st.lists(rows(), max_size=20), words, titles, ranges)
def test_search_returns_a_subset_with_every_word(found_rows, text, catalog_titles, dates):
    result = search(found_rows, text, catalog_titles, dates=dates)
    assert all(row in found_rows for row in result)
    for row in result:
        haystack = " ".join(
            (
                row.folded_title,
                row.folded_keywords,
                row.folded_description,
                fold(catalog_titles[row.catalog_href]),
            )
        )
        assert all(word in haystack for word in fold(text).split())


@given(st.lists(rows(), max_size=20), titles)
def test_no_text_and_no_filter_keeps_every_row(found_rows, catalog_titles):
    assert len(search(found_rows, "", catalog_titles)) == len(found_rows)


@given(st.lists(rows(), max_size=20), words, titles)
def test_a_filter_never_adds_a_row(found_rows, text, catalog_titles):
    every = search(found_rows, text, catalog_titles)
    narrow = search(found_rows, text, catalog_titles, view=(0.0, 0.0, 1.0, 1.0))
    assert all(row in every for row in narrow)
