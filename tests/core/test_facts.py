from __future__ import annotations

from html import escape, unescape

from portolan_registry_qgis.core.facts import (
    document_extent,
    document_size,
    fact_rows,
    license_cell,
)
from portolan_registry_qgis.core.registry import CatalogEntry
from portolan_registry_qgis.core.stac import read_document

BASE = "https://data.test/points"
TERMS = "https://metadata.phila.gov/#help/help-faqs/what-are-the-terms-of-use/"
PORTAL = "https://opendataphilly.org/datasets/city-council-districts/"


def _document(links=(), **extra):
    raw = {"type": "Collection", "id": "points", "title": "Points", "links": list(links)}
    raw.update(extra)
    return read_document(raw, f"{BASE}/collection.json")


def test_license_cell():
    assert license_cell(_document()) is None
    assert license_cell(_document(license="CC-BY-4.0")) == "CC-BY-4.0"
    # One link carries the license name.
    one = _document([{"rel": "license", "href": PORTAL}], license="CC-BY-4.0")
    assert license_cell(one) == f'<a href="{PORTAL}">CC-BY-4.0</a>'
    unnamed = _document([{"rel": "license", "href": PORTAL, "title": "Open data terms"}])
    assert license_cell(unnamed) == f'<a href="{PORTAL}">Open data terms</a>'
    # Many links follow the name, and a repeated link shows once.
    links = [
        {"rel": "license", "href": PORTAL, "title": "License"},
        {"rel": "license", "href": TERMS, "title": "License"},
        {"rel": "license", "href": PORTAL, "title": "License"},
    ]
    many = license_cell(_document(links, license="other"))
    assert many is not None
    assert many.startswith("Custom terms: ")
    assert many.count(PORTAL) == 1
    assert many.count(escape(TERMS)) == 1
    assert ">opendataphilly.org<" in many
    assert ">metadata.phila.gov<" in many
    linked = license_cell(_document(links))
    assert linked is not None
    assert linked.startswith("<a ")


def test_facts_are_one_row_each_in_order():
    links = [
        {"rel": "license", "href": PORTAL, "title": "License"},
        {"rel": "describedby", "href": "./README.md", "title": "Human-readable documentation"},
        {"rel": "via", "href": "https://opendataphilly.org/datasets/land-use/"},
    ]
    rows = fact_rows(_document(links, license="other"), 2048)
    assert [label for label, _value in rows] == ["License", "Size", "Source", "Guide"]
    facts = dict(rows)
    assert facts["Size"] == "2.0 KB"
    assert ">Human-readable documentation<" in facts["Guide"]
    assert 'opendataphilly.org/datasets/land-use/">opendataphilly.org<' in facts["Source"]


def test_map_styles_show_for_vector_tiles_only():
    style = {"href": "./a.json", "type": "application/vnd.mapbox.style+json", "roles": ["style"]}
    tiles = {"href": "./a.pmtiles", "type": "application/vnd.pmtiles", "roles": ["visual"]}
    styled = _document(assets={"style": style, "tiles": tiles})
    assert len(styled.styles) == 1
    styles = dict(fact_rows(styled, None))["Map styles"]
    assert unescape(styles) == "1, in the layer's Styles menu"
    assert fact_rows(_document(assets={"style": style}), None) == []


def test_facts_leave_out_what_is_not_known():
    assert fact_rows(_document(), None) == []
    assert fact_rows(_document(), 0) == []


def _entry(url, bbox=None, size=None):
    return CatalogEntry(
        id="test",
        title="Test",
        url=url,
        status="valid",
        bbox=bbox,
        licenses=(),
        collection_count=None,
        feature_count=None,
        total_size_bytes=size,
        updated=None,
        logo_url=None,
        failure_reason=None,
    )


def test_document_extent_falls_back_to_the_open_catalog():
    href = f"{BASE}/collection.json"
    entry = _entry(href, bbox=(0.0, 1.0, 2.0, 3.0))
    assert document_extent(_document(), None) is None
    assert document_extent(_document(), entry) == (0.0, 1.0, 2.0, 3.0)
    assert document_extent(_document(), _entry("https://other.test/catalog.json")) is None
    own = _document(extent={"spatial": {"bbox": [[4, 5, 6, 7]]}})
    assert document_extent(own, entry) == (4, 5, 6, 7)


def test_document_size_falls_back_to_the_open_catalog():
    href = f"{BASE}/collection.json"
    entry = _entry(href, size=500)
    assert document_size(_document(), None) is None
    assert document_size(_document(), entry) == 500
    assert document_size(_document(), _entry("https://other.test/catalog.json", size=5)) is None
    sized = _document(
        assets={
            "a": {"href": "a.parquet", "file:size": 10},
            "b": {"href": "b.parquet", "file:size": 20},
            "c": {"href": "c.parquet"},
        }
    )
    assert document_size(sized, entry) == 30
