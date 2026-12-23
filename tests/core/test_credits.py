"""Credits: who made a dataset, its license, and its citation."""

from __future__ import annotations

import pytest

from portolan_registry_qgis.core.credits import Terms, credit_of, credit_of_items, terms_of
from portolan_registry_qgis.core.registry import parse_registry
from portolan_registry_qgis.core.stac import read_document
from tests.stac_builders import make_catalog, make_collection, make_item

URL = "https://x.test/roads/collection.json"
CITY = {"name": "City of X", "roles": ["producer", "licensor"]}
HOST = {"name": "Mirror Inc", "roles": ["processor", "host"]}
TERMS = {"rel": "license", "href": "./terms.html"}


def collection(*links, **fields):
    values = {"title": "Roads", "description": "All roads.", "license": "CC-BY-4.0", **fields}
    return read_document(make_collection("roads", other_links=links, **values), URL)


def entry(**fields):
    link = {"rel": "child", "href": "https://x.test/catalog.json", "title": "A mirror of X"}
    link |= {f"portolan_registry:{key}": value for key, value in fields.items()}
    return parse_registry(make_catalog("registry", other_links=[link]))[0]


def test_the_credit_names_the_maker_and_not_the_host():
    credit = credit_of(collection(providers=[HOST, CITY]))
    assert credit.line == "City of X (CC-BY-4.0)"
    assert credit.url == URL


def test_a_licensor_comes_before_a_producer():
    survey = {"name": "Survey", "roles": ["producer"]}
    state = {"name": "State", "roles": ["licensor"]}
    assert credit_of(collection(providers=[survey, state])).makers == ("State",)
    assert credit_of(collection(providers=[survey])).makers == ("Survey",)


def test_the_text_of_the_publisher_replaces_the_maker():
    credit = credit_of(collection(providers=[CITY], attribution=" Made with X "))
    assert credit.line == "Made with X (CC-BY-4.0)"
    assert credit.maker == "City of X"


def test_the_registry_producers_stand_in_for_missing_providers():
    listed = entry(producers=[{"name": "City of X", "url": None}, {"url": "no name"}])
    assert credit_of(collection(providers=[HOST]), entry=listed).makers == ("City of X",)


def test_several_registry_producers_do_not_credit_one_collection():
    listed = entry(producers=[{"name": "City of X"}, {"name": "City of Y"}])
    assert credit_of(collection(providers=[HOST]), entry=listed).makers == ()


def test_no_maker_leaves_the_catalog_title_out():
    credit = credit_of(collection(providers=[HOST]), entry=entry())
    assert credit.makers == ()
    assert credit.line == "CC-BY-4.0"


@pytest.mark.parametrize(
    ("license_id", "links", "expected"),
    [
        ("other", [TERMS], "City of X (Custom terms: https://x.test/roads/terms.html)"),
        ("other", [], "City of X (Custom terms)"),
        ("CC-BY-4.0", [TERMS], "City of X (CC-BY-4.0)"),
        (None, [TERMS], "City of X (https://x.test/roads/terms.html)"),
        (None, [], "City of X"),
    ],
)
def test_a_license_without_a_name_gives_its_link(license_id, links, expected):
    assert credit_of(collection(*links, license=license_id, providers=[CITY])).line == expected


def until(end):
    """Return the extent of a collection whose data ends at ``end``."""
    return {"temporal": {"interval": [["2001-01-01T00:00:00Z", end]]}}


def item_of(*links, **properties):
    item = make_item("r1", other_links=links, properties=properties)
    return read_document(item, "https://x.test/roads/r1/r1.json")


@pytest.mark.parametrize(
    ("item_license", "expected"),
    [
        ("other", "City of X (Custom terms: https://x.test/roads/terms.html)"),
        (None, "City of X (Custom terms: https://x.test/roads/terms.html)"),
        ("proprietary", "City of X (Proprietary)"),
    ],
)
def test_an_item_takes_the_license_link_of_the_same_license(item_license, expected):
    parent = collection(TERMS, license="other", providers=[CITY])
    assert credit_of(item_of(license=item_license), parent).line == expected


def test_an_item_keeps_its_own_license_link():
    own = {"rel": "license", "href": "https://y.test/own"}
    parent = collection(TERMS, license="other")
    assert credit_of(item_of(own, license="other"), parent).license_url == "https://y.test/own"


def test_an_item_without_a_license_takes_a_lone_link():
    assert credit_of(item_of(), collection(TERMS, license=None)).license_url is not None


def test_an_item_takes_its_credit_from_its_collection():
    parent = collection(TERMS, providers=[CITY], extent=until("2020-03-01T00:00:00Z"))
    item = read_document(
        make_item("r1", properties={"title": "Release 1", "published": "2022-02-01T00:00:00Z"}),
        "https://x.test/roads/r1/r1.json",
    )
    credit = credit_of(item, parent)
    assert (credit.title, credit.url, credit.year) == ("Release 1", URL, 2022)
    assert credit.line == "City of X (CC-BY-4.0)"
    assert credit.description == "All roads."


def test_an_item_of_another_maker_leaves_out_the_text_of_its_collection():
    parent = collection(providers=[CITY], attribution="Made with X")
    survey = {"name": "Survey", "roles": ["producer"]}
    assert credit_of(item_of(providers=[survey]), parent).line == "Survey (CC-BY-4.0)"
    assert credit_of(item_of(providers=[CITY]), parent).line == "Made with X (CC-BY-4.0)"
    assert credit_of(item_of(), parent).line == "Made with X (CC-BY-4.0)"
    cited = collection(providers=[CITY], published="2019-01-02T00:00:00Z")
    assert "(2019)" in credit_of(item_of(), cited).cite
    assert "(2019)" not in credit_of(item_of(providers=[survey]), cited).cite
    cited = collection(providers=[CITY], **{"sci:citation": "City of X (2024): Roads"})
    assert credit_of(item_of(), cited).cite == "City of X (2024): Roads"
    assert credit_of(item_of(providers=[survey]), cited).cite.startswith("Survey. ")


@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        (
            {"providers": [CITY], "published": "2019-01-02T00:00:00Z"},
            f"City of X (2019). Roads. {URL}",
        ),
        # A map of the forests of 2020, published in 2024, was cited as a work of 2020.
        (
            {"providers": [CITY], "extent": until("2015-06-01T00:00:00Z")},
            f"City of X. Roads. {URL}",
        ),
        (
            {"providers": [CITY], "published": "2950-01-01T00:00:00Z"},
            f"City of X. Roads. {URL}",
        ),
        # A mirror sets "updated" on each sync, so it says nothing about the data.
        (
            {"providers": [CITY], "updated": "2026-01-02T00:00:00Z"},
            f"City of X. Roads. {URL}",
        ),
        (
            {"providers": [CITY], "published": "2024-01-01T00:00:00+01:00"},
            f"City of X (2024). Roads. {URL}",
        ),
        ({"providers": [CITY], "published": "soon"}, f"City of X. Roads. {URL}"),
        ({"attribution": "Made with X."}, f"Made with X. Roads. {URL}"),
        ({}, f"Roads. {URL}"),
        ({"providers": [CITY], "sci:citation": "X (2024): Roads. doi:1"}, "X (2024): Roads. doi:1"),
    ],
)
def test_citation(fields, expected):
    assert credit_of(collection(**fields)).cite == expected


@pytest.mark.parametrize(
    "value", [None, "X", {"name": "X"}, [None, {}, {"name": 3}, {"name": " "}]]
)
def test_malformed_providers_are_dropped(value):
    assert collection(providers=value).providers == ()


def test_a_layer_of_many_items_names_each_maker_and_license():
    parent = credit_of(collection(providers=[CITY], attribution="Made with X"))
    assert credit_of_items(parent, []) == parent
    assert credit_of_items(parent, [None, Terms(("City of X",), "CC-BY-4.0")]) == parent
    survey = Terms(("Survey",), "CC-BY-NC-4.0")
    assert credit_of_items(parent, [survey]).line == "Survey (CC-BY-NC-4.0)"
    both = credit_of_items(parent, [None, survey, survey])
    assert both.line == "Made with X, Survey (CC-BY-4.0, CC-BY-NC-4.0)"
    assert both.makers == ("City of X", "Survey")
    plain = credit_of(collection(providers=[CITY]))
    assert credit_of_items(plain, [None, survey]).attribution is None
    said = terms_of(item_of(attribution="Photo by Ana"))
    assert credit_of_items(plain, [said]).line == "Photo by Ana (CC-BY-4.0)"
    assert credit_of_items(plain, [None, said]).line == "City of X, Photo by Ana (CC-BY-4.0)"
    # An unnamed license keeps the link to its terms.
    other = Terms((), "other", "https://x.test/terms")
    assert credit_of_items(parent, [other]).license_text.endswith(": https://x.test/terms")
    assert "https://x.test/terms" in credit_of_items(parent, [None, other]).line
    link = {"rel": "license", "href": "https://x.test/terms"}
    assert terms_of(item_of(providers=[CITY], links=[link])).makers == ("City of X",)
