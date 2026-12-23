"""Registry parsing.

The discovery cases are ported from GeoLibre's tests/portolan-registry.test.ts
(MIT). The ``portolan_registry:*`` cases cover the fields GeoLibre drops.
"""

from __future__ import annotations

import pytest

from portolan_registry_qgis.core.registry import (
    REGISTRY_URL,
    RegistryError,
    deprecation_notes,
    filter_entries,
    parse_registry,
    parse_registry_index,
    statuses,
    successor,
)

ANNCSU = {
    "rel": "child",
    "href": "https://pub-1e760dc850cb4a5aa5f8afb77713f8cd.r2.dev/catalog.json",
    "type": "application/json",
    "title": "Indirizzi ANNCSU",
    "bbox": [6.7003259, 35.5017421, 18.660009, 47.0805336],
    "portolan_registry:id": "anncsu",
    "portolan_registry:status": "valid",
    "portolan_registry:logo": None,
    "portolan_registry:updated": "2026-09-19T15:07:48Z",
    "portolan_registry:licenses": {"CC-BY-4.0": 3},
    "portolan_registry:collection_count": 3,
    "portolan_registry:feature_count": 41462130,
    "portolan_registry:total_size_bytes": 1393694428,
    "portolan_registry:failure_reason": None,
}
BOLOGNA = {
    "rel": "child",
    "href": "https://storage.googleapis.com/carto-open-catalogs/bologna-open-data/main/catalog.json",
    "title": "Open Data Comune di Bologna",
    "bbox": [11.22, 44.42, 11.43, 44.56],
    "portolan_registry:id": "bologna-open-data",
    "portolan_registry:status": "stale",
    "portolan_registry:logo": {
        "href": "https://storage.googleapis.com/carto-open-catalogs/bologna-open-data/main/_assets/bologna-open-data.png",
        "type": "image/png",
    },
    "portolan_registry:licenses": [
        {"id": "ODbL-1.0", "count": 2},
        {"id": "CC-BY-4.0", "count": 10},
    ],
    "portolan_registry:collection_count": 12,
    "portolan_registry:failure_reason": "HTTP 503",
}


def registry(*links):
    return {"type": "Catalog", "links": [{"rel": "self", "href": REGISTRY_URL}, *links]}


def test_discovery_reads_only_catalog_links_and_resolves_relative_urls():
    entries = parse_registry(
        registry(
            {
                "rel": "child",
                "href": "https://utrecht.blob.core.windows.net/catalog/catalog.json",
                "title": "Utrecht",
            },
            {"rel": "child", "href": "./example/catalog.json", "title": "Example"},
            {"rel": "child", "href": "javascript:alert(1)", "title": "Invalid"},
            {"rel": "child", "href": "https://example.org/catalog.json"},
            {"rel": "item", "href": "./item.json", "title": "Not a catalog"},
            None,
        )
    )
    assert len(entries) == 3
    assert entries[0].title == "Example"
    assert entries[0].url == "https://registry.portolan-sdi.org/v0.1/example/catalog.json"
    assert any(entry.title == "https://example.org/catalog.json" for entry in entries)


@pytest.mark.parametrize("value", [None, [], {}, {"type": "Catalog", "links": None}])
def test_invalid_registry_documents_raise(value):
    with pytest.raises(RegistryError, match="invalid catalog list"):
        parse_registry(value)


def test_empty_registry_is_empty():
    assert parse_registry({"type": "Catalog", "links": []}) == []


def test_registry_fields_are_kept():
    anncsu, bologna = parse_registry(registry(ANNCSU, BOLOGNA))
    assert anncsu.id == "anncsu"
    assert anncsu.registered
    assert anncsu.status == "valid"
    assert anncsu.bbox == (6.7003259, 35.5017421, 18.660009, 47.0805336)
    assert anncsu.licenses == ("CC-BY-4.0",)
    assert anncsu.collection_count == 3
    assert anncsu.feature_count == 41462130
    assert anncsu.total_size_bytes == 1393694428
    assert anncsu.updated == "2026-09-19T15:07:48Z"
    assert anncsu.logo_url is None
    assert bologna.logo_url is not None
    assert bologna.logo_url.endswith("bologna-open-data.png")
    assert bologna.licenses == ("CC-BY-4.0", "ODbL-1.0")
    assert bologna.failure_reason == "HTTP 503"
    assert bologna.total_size_bytes is None


@pytest.mark.parametrize("value", ["CC0-1.0", [None, "CC0-1.0", {"count": 1}, {"id": ""}], 3])
def test_malformed_licenses_are_dropped(value):
    (entry,) = parse_registry(registry({**ANNCSU, "portolan_registry:licenses": value}))
    assert entry.licenses == ()


def test_missing_fields_fall_back():
    (entry,) = parse_registry(registry({"rel": "child", "href": "https://x.test/catalog.json"}))
    assert entry.id == "https://x.test/catalog.json"
    assert not entry.registered
    assert entry.status == "unknown"
    assert entry.bbox is None
    assert entry.licenses == ()


def test_a_bbox_too_large_for_a_float_is_dropped():
    link = {"rel": "child", "href": "https://x.test/catalog.json", "bbox": [0, 0, 10**400, 1]}
    (entry,) = parse_registry(registry(link))
    assert entry.bbox is None


def test_wrongly_typed_counts_are_dropped():
    link = {
        **ANNCSU,
        "portolan_registry:collection_count": True,
        "portolan_registry:feature_count": "many",
    }
    (entry,) = parse_registry(registry(link))
    assert entry.collection_count is None
    assert entry.feature_count is None


def test_filters():
    entries = parse_registry(registry(ANNCSU, BOLOGNA))
    assert [e.id for e in filter_entries(entries, "bolo")] == ["bologna-open-data"]
    assert [e.id for e in filter_entries(entries, "odbl")] == ["bologna-open-data"]
    assert [e.id for e in filter_entries(entries, "  ")] == ["anncsu", "bologna-open-data"]
    assert [e.id for e in filter_entries(entries, status="valid")] == ["anncsu"]
    # Sicily intersects ANNCSU's Italy-wide extent, not Bologna's.
    sicily = (12.4, 36.6, 15.7, 38.3)
    assert [e.id for e in filter_entries(entries, bbox=sicily)] == ["anncsu"]
    assert statuses(entries) == ["stale", "valid"]


def test_extent_filter_keeps_catalogs_without_extent():
    (entry,) = parse_registry(registry({"rel": "child", "href": "https://x.test/catalog.json"}))
    assert entry.intersects((0, 0, 1, 1))


PARQUET = "application/vnd.apache.parquet"


@pytest.mark.parametrize(
    ("links", "expected"),
    [
        pytest.param(
            [{"rel": "data", "href": "./collections.parquet", "type": PARQUET}],
            "https://registry.portolan-sdi.org/v0.1/collections.parquet",
            id="relative",
        ),
        pytest.param(
            [
                {"rel": "data", "href": "./catalogs.json", "type": "application/json"},
                {"rel": "data", "href": "https://x.test/i.parquet", "type": PARQUET},
            ],
            "https://x.test/i.parquet",
            id="skips-json-data",
        ),
        pytest.param(
            [{"rel": "alternate", "href": "./collections.parquet", "type": PARQUET}],
            None,
            id="wrong-rel",
        ),
        pytest.param(
            [{"rel": "data", "href": "./collections.parquet"}],
            None,
            id="no-type",
        ),
        pytest.param([], None, id="no-links"),
    ],
)
def test_parse_registry_index(links, expected):
    assert parse_registry_index(registry(*links)) == expected


@pytest.mark.parametrize("value", [None, [], {"type": "Catalog"}])
def test_parse_registry_index_of_a_bad_document(value):
    assert parse_registry_index(value) is None


def test_removed_catalogs_are_not_listed():
    removed = {**BOLOGNA, "portolan_registry:status": "removed"}
    assert [entry.id for entry in parse_registry(registry(ANNCSU, removed))] == ["anncsu"]


def test_links_without_deprecation_fields_are_in_service():
    (entry,) = parse_registry(registry(ANNCSU))
    assert not entry.deprecated
    assert entry.deprecated_since is None
    assert entry.deprecated_reason is None
    assert entry.superseded_by is None
    assert deprecation_notes([entry], entry) == []


def test_deprecation_fields_are_kept():
    old = {
        **BOLOGNA,
        "portolan_registry:deprecated": True,
        "portolan_registry:deprecated_since": "2026-11-02T08:30:00Z",
        "portolan_registry:deprecated_reason": "The city moved its data.",
        "portolan_registry:superseded_by": "anncsu",
    }
    entries = parse_registry(registry(ANNCSU, old))
    anncsu, bologna = entries
    assert bologna.deprecated
    assert bologna.deprecated_since == "2026-11-02T08:30:00Z"
    assert bologna.deprecated_reason == "The city moved its data."
    assert bologna.superseded_by == "anncsu"
    assert successor(entries, bologna) == anncsu
    assert successor(entries, anncsu) is None
    assert deprecation_notes(entries, bologna) == [
        "Deprecated since 2026-11-02",
        "The city moved its data.",
        "Replaced by Indirizzi ANNCSU",
    ]


def test_an_unlisted_successor_shows_its_id():
    old = {
        **ANNCSU,
        "portolan_registry:deprecated": True,
        "portolan_registry:deprecated_since": None,
        "portolan_registry:deprecated_reason": None,
        "portolan_registry:superseded_by": "gone",
    }
    entries = parse_registry(registry(old))
    assert deprecation_notes(entries, entries[0]) == ["Deprecated", "Replaced by gone"]


@pytest.mark.parametrize("value", ["true", 1, None, "yes"])
def test_only_a_boolean_true_deprecates(value):
    (entry,) = parse_registry(registry({**ANNCSU, "portolan_registry:deprecated": value}))
    assert not entry.deprecated


def test_a_bad_deprecation_date_shows_no_date():
    old = {
        **ANNCSU,
        "portolan_registry:deprecated": True,
        "portolan_registry:deprecated_since": "last week",
    }
    entries = parse_registry(registry(old))
    assert entries[0].deprecated_since == "last week"
    assert deprecation_notes(entries, entries[0]) == ["Deprecated"]
