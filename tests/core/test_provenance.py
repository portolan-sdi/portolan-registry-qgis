"""The record of the files that a layer reads."""

from __future__ import annotations

import json

import pytest
from hypothesis import given
from hypothesis import strategies as st

from portolan_registry_qgis.core.provenance import (
    SourceFile,
    asset_files,
    document_files,
    files_from_text,
    files_to_text,
)
from portolan_registry_qgis.core.stac import read_document
from tests.stac_builders import make_collection, make_item

BASE = "https://x.test/roads"
ASSETS = {
    "data": {"href": "./r1.parquet", "file:checksum": "1220ab", "file:size": 7},
    "late": {"href": "./late.parquet", "updated": "2026-02-02T00:00:00Z"},
}
texts = st.none() | st.text()


def test_a_file_of_an_item_keeps_its_item_and_its_checksum():
    properties = {"updated": "2026-01-01T00:00:00Z"}
    item = read_document(make_item("r1", assets=ASSETS, properties=properties), f"{BASE}/r1.json")
    data, late = document_files(item, [f"{BASE}/r1.parquet", f"{BASE}/late.parquet"])
    assert data == SourceFile(f"{BASE}/r1.parquet", "r1", "1220ab", 7, "2026-01-01T00:00:00Z")
    assert late.updated == "2026-02-02T00:00:00Z"


def test_a_file_of_a_collection_has_no_item():
    document = read_document(make_collection("roads", assets=ASSETS), f"{BASE}/collection.json")
    (data,) = document_files(document, [f"{BASE}/r1.parquet"])
    assert data == SourceFile(f"{BASE}/r1.parquet", None, "1220ab", 7)


def test_a_file_that_no_asset_describes_keeps_its_href_and_item():
    item = read_document(make_item("r1"), f"{BASE}/r1.json")
    href = f"{BASE}/tiles.pmtiles"
    assert document_files(item, [href]) == (SourceFile(href, "r1"),)


def test_a_partitioned_asset_records_the_glob_without_a_size():
    assets = {"data": {"href": "s3://data/roads/*.parquet", "file:size": 7, "roles": ["data"]}}
    item = read_document(make_item("r1", assets=assets), f"{BASE}/r1.json")
    (asset,) = item.assets
    assert asset_files(asset) == (SourceFile("s3://data/roads/*.parquet", "r1"),)


def test_the_text_leaves_out_unknown_values():
    assert json.loads(files_to_text([SourceFile("https://x.test/a")])) == [
        {"href": "https://x.test/a"}
    ]


@given(st.lists(st.builds(SourceFile, st.text(), texts, texts, st.none() | st.integers(0), texts)))
def test_the_text_reads_back(files):
    assert files_from_text(files_to_text(files)) == tuple(files)


@pytest.mark.parametrize("text", ["", "x", "{}", "3", '[3, {}, {"href": 1}]'])
def test_other_text_gives_no_file(text):
    assert files_from_text(text) == ()
