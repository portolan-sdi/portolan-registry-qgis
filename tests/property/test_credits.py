"""Property tests for who made a dataset, its license, and its citation."""

from __future__ import annotations

from datetime import UTC, datetime

from hypothesis import given
from hypothesis import strategies as st

from portolan_registry_qgis.core.credits import credit_of
from portolan_registry_qgis.core.stac import read_document
from tests.property import strategies
from tests.stac_builders import make_collection, make_item

URL = "https://x.test/roads/collection.json"
ITEM = "https://x.test/roads/a/item.json"
ROLES = ("licensor", "producer", "processor", "host")

# Visible text with no space at its ends, which the reader strips.
texts = st.text("abcÉñ漢.<&' ", min_size=1, max_size=12).filter(lambda t: t == t.strip() and t)
providers = st.lists(
    st.fixed_dictionaries(
        {"name": texts, "roles": st.lists(st.sampled_from(ROLES), unique=True, max_size=3)}
    ),
    max_size=4,
)
years = st.integers(1990, datetime.now(UTC).year)
moments = years.map("{}-06-01T00:00:00Z".format)
credited = st.fixed_dictionaries(
    {},
    optional={
        "title": texts,
        "description": texts,
        "license": st.sampled_from(("CC-BY-4.0", "other", "proprietary", "various")),
        "providers": providers,
        "attribution": texts,
        "sci:citation": texts,
        "published": moments,
    },
)


@st.composite
def fuzzed(draw):
    """Return a STAC document with any JSON value in some of its fields."""
    fields = draw(st.one_of(st.just({}), credited))
    raw = {**draw(strategies.documents()), **fields}
    return draw(strategies.mutated(st.just(raw)))


def _read(raw, url=URL):
    try:
        return read_document(raw, url)
    except ValueError:
        return None


@given(fuzzed(), st.one_of(st.none(), fuzzed()))
def test_a_credit_reads_from_any_document(raw, parent):
    document = _read(raw)
    collection = None if parent is None else _read(parent)
    if document is None:
        return
    credit = credit_of(document, collection)
    for text in (credit.line, credit.cite, credit.maker, credit.license_text):
        assert isinstance(text, str)
    assert credit.year is None or credit.year <= datetime.now(UTC).year


@given(credited)
def test_the_line_and_the_citation_hold_what_the_publisher_wrote(fields):
    credit = credit_of(read_document(make_collection("roads", **fields), URL))
    assert credit.line.startswith(fields.get("attribution") or credit.maker)
    assert credit.license_text in credit.line
    if "sci:citation" in fields:
        assert credit.cite == fields["sci:citation"]
        return
    assert credit.cite.endswith(f". {URL}")
    assert "None" not in credit.cite
    if "published" in fields:
        assert f"({fields['published'][:4]})" in credit.cite


@given(credited)
def test_only_the_makers_get_the_credit_once_each(fields):
    credit = credit_of(read_document(make_collection("roads", **fields), URL))
    listed = fields.get("providers", [])
    made = {p["name"] for p in listed if {"licensor", "producer"} & set(p["roles"])}
    assert set(credit.makers) <= made
    assert bool(credit.makers) == bool(made)
    assert len(set(credit.makers)) == len(credit.makers)


@given(credited)
def test_an_item_that_says_nothing_has_the_credit_of_its_collection(fields):
    collection = read_document(make_collection("roads", **fields), URL)
    credit = credit_of(read_document(make_item("a", None), ITEM), collection)
    whole = credit_of(collection)
    assert (credit.line, credit.year, credit.url) == (whole.line, whole.year, URL)
    assert (credit.makers, credit.citation) == (whole.makers, whole.citation)
