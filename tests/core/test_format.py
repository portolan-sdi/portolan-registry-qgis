from __future__ import annotations

import pytest

from portolan_registry_qgis.core.format import (
    catalog_summary,
    excerpt,
    format_label,
    human_size,
    license_name,
    link_label,
    makers_label,
    short_title,
)


@pytest.mark.parametrize(
    ("size", "text"),
    [
        (None, ""),
        (-1, ""),
        (0, "0 B"),
        (999, "999 B"),
        (1000, "1.0 KB"),
        (1393694428, "1.4 GB"),
        (10**18, "1,000.0 PB"),
    ],
)
def test_human_size(size, text):
    assert human_size(size) == text


@pytest.mark.parametrize(
    ("args", "tabular", "label"),
    [
        (("parquet", None, "https://x/a.parquet"), False, "GeoParquet"),
        (("parquet", None, "https://x/a.parquet"), True, "Parquet"),
        # Only Parquet has a tabular name.
        (("geojson", None, "https://x/a.geojson"), True, "GeoJSON"),
        (("pmtiles", None, "https://x/a.pmtiles"), False, "PMTiles"),
        ((None, "application/json; charset=utf-8", "https://x/a"), False, "JSON"),
        ((None, "image/svg+xml", "https://x/a"), False, "SVG"),
        ((None, None, "https://x/readme.md?raw=1"), False, "MD"),
        ((None, None, "https://x/no-extension"), False, "File"),
        ((None, None, "https://x/a.not-alnum"), False, "File"),
    ],
)
def test_format_label(args, tabular, label):
    assert format_label(*args, tabular=tabular) == label


def test_format_label_defaults_to_not_tabular():
    assert format_label("parquet", None, "https://x/a.parquet") == "GeoParquet"


@pytest.mark.parametrize(
    ("args", "text"),
    [
        ((3, 1393694428, ("CC-BY-4.0",)), "3 collections, 1.4 GB, CC-BY-4.0"),
        ((1, None, ("CC0-1.0", "ODbL-1.0")), "1 collection, CC0-1.0 and ODbL-1.0"),
        ((None, 10, ("a", "b", "c")), "10 B, 3 licenses"),
        ((None, None, ()), ""),
    ],
)
def test_catalog_summary(args, text):
    assert catalog_summary(*args) == text


@pytest.mark.parametrize(
    ("names", "text"),
    [((), ""), (("a",), "a"), (("a", "b"), "a and 1 more"), (("a", "b", "c"), "a and 2 more")],
)
def test_makers_label(names, text):
    assert makers_label(names) == text


@pytest.mark.parametrize(
    ("title", "above", "text"),
    [
        ("Roads, 2024", "Roads", "2024"),
        ("Roads (north)", "Roads", "North"),
        ("Roads \u2013 main (old)", "Roads", "Main (old)"),
        # The title goes on with the same word, so the start is no parent title.
        ("Roadside trees", "Road", "Roadside trees"),
        ("Roads", "Roads", "Roads"),
        ("Roads 1", "Roads", "Roads 1"),
        ("Parks", "Roads", "Parks"),
        ("Parks", "", "Parks"),
    ],
)
def test_short_title(title, above, text):
    assert short_title(title, above) == text


@pytest.mark.parametrize(
    ("value", "name"),
    [
        (None, ""),
        ("", ""),
        ("other", "Custom terms"),
        ("Proprietary", "Proprietary"),
        ("various", "Various"),
        ("CC-BY-4.0", "CC-BY-4.0"),
    ],
)
def test_license_name(value, name):
    assert license_name(value) == name


@pytest.mark.parametrize(
    ("href", "title", "label"),
    [
        # Philadelphia's license links are both titled "License".
        (
            "https://metadata.phila.gov/#help/help-faqs/what-are-the-terms-of-use/",
            "License",
            "metadata.phila.gov",
        ),
        (
            "https://www.opendataphilly.org/datasets/city-council-districts/",
            "License",
            "opendataphilly.org",
        ),
        (
            "https://x.org/c/README.md",
            "Human-readable documentation",
            "Human-readable documentation",
        ),
        ("https://x.org/c/README.md", None, "README.md"),
        ("https://x.org/c/README.md", "Documentation", "README.md"),
        ("https://x.org/terms", "  Terms of use ", "Terms of use"),
        ("https://opendataphilly.org/datasets/land-use/", "Original source", "opendataphilly.org"),
    ],
)
def test_link_label(href, title, label):
    assert link_label(href, title) == label


def test_excerpt():
    assert excerpt("one\n  two\tthree") == "one two three"
    assert excerpt("a" * 10, limit=10) == "a" * 10
    assert excerpt("word " * 5, limit=8) == "word wo…"
