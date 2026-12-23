"""Record which files of the catalog a layer reads, so a later check can compare them."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING

from portolan_registry_qgis.core.stac import int_or_none, str_or_none

if TYPE_CHECKING:
    from collections.abc import Iterable

    from portolan_registry_qgis.core.stac import Asset, Document


@dataclass(frozen=True)
class SourceFile:
    """One file that a layer reads, as the catalog described it at the time of the load."""

    href: str
    # The ID of the item that holds the file, or None for a file of the collection.
    item: str | None = None
    # The ``file:checksum``, the ``file:size``, and the ``updated`` time.
    checksum: str | None = None
    size: int | None = None
    updated: str | None = None


def source_files(
    hrefs: Iterable[str],
    assets: Iterable[Asset],
    item: str | None = None,
    updated: str | None = None,
) -> tuple[SourceFile, ...]:
    """Return a record of each file in ``hrefs``, with what ``assets`` say about it.

    ``item`` and ``updated`` are the ID and the update time of the item, for
    an asset that does not give its own.
    """
    known: dict[str, Asset] = {}
    for asset in assets:
        known.setdefault(asset.href, asset)
    found = []
    for href in hrefs:
        described = known.get(href)
        if described is None:
            found.append(SourceFile(href, item, updated=updated))
            continue
        found.append(
            SourceFile(
                href,
                described.item or item,
                described.checksum,
                described.size,
                described.updated or updated,
            )
        )
    return tuple(found)


def asset_files(asset: Asset) -> tuple[SourceFile, ...]:
    """Return the record of one asset. A partitioned asset gives the glob that DuckDB reads.

    A glob has no size and no checksum, because the catalog gives none for all its files.
    """
    if asset.glob is not None:
        return (SourceFile(asset.read_url or asset.glob, asset.item, updated=asset.updated),)
    return source_files([asset.href], [asset])


def document_files(document: Document, hrefs: Iterable[str]) -> tuple[SourceFile, ...]:
    """Return a record of each file in ``hrefs``, which ``document`` links or lists."""
    return source_files(hrefs, document.assets, document.id if document.kind == "item" else None)


def files_to_text(files: Iterable[SourceFile]) -> str:
    """Return ``files`` as a JSON list of objects, without the unknown values."""
    rows = [{k: v for k, v in asdict(file).items() if v is not None} for file in files]
    return json.dumps(rows, ensure_ascii=False)


def files_from_text(text: str) -> tuple[SourceFile, ...]:
    """Return the files that ``files_to_text`` wrote, or nothing for other text."""
    try:
        rows = json.loads(text) if text else []
    except ValueError:
        return ()
    return tuple(
        SourceFile(
            row["href"],
            str_or_none(row.get("item")),
            str_or_none(row.get("checksum")),
            int_or_none(row.get("size")),
            str_or_none(row.get("updated")),
        )
        for row in (rows if isinstance(rows, list) else [])
        if isinstance(row, dict) and isinstance(row.get("href"), str)
    )
