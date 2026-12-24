"""Say who made a dataset, under which license, and how to cite it.

Most registered catalogs are mirrors, so the title of a catalog does not name who made the data.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from portolan_registry_qgis.core.dates import parse_datetime
from portolan_registry_qgis.core.format import license_name
from portolan_registry_qgis.core.stac import collection_href

if TYPE_CHECKING:
    from collections.abc import Iterable

    from portolan_registry_qgis.core.registry import CatalogEntry
    from portolan_registry_qgis.core.stac import Document

# The STAC license values that name no license, so only the license link says the terms.
_UNNAMED = frozenset({"other", "proprietary", "various"})


@dataclass(frozen=True)
class Credit:
    """Who made a dataset, its license, and its citation."""

    title: str
    description: str
    # The URL of the collection, or of the document itself without one.
    url: str
    makers: tuple[str, ...]
    license: str | None
    license_url: str | None
    # The credit text that the publisher wrote.
    attribution: str | None = None
    citation: str | None = None
    year: int | None = None

    @property
    def maker(self) -> str:
        """The makers as one text, or "" when the catalog names none."""
        return ", ".join(self.makers)

    @property
    def license_text(self) -> str:
        """The license name, with its URL when the name alone does not give the terms."""
        name = license_name(self.license)
        if self.license_url and (self.license is None or self.license.strip().lower() in _UNNAMED):
            return f"{name}: {self.license_url}" if name else self.license_url
        return name

    @property
    def line(self) -> str:
        """The credit for a map: the publisher's own text, else the makers, then the license."""
        who = self.attribution or self.maker
        terms = self.license_text
        if who and terms:
            return f"{who} ({terms})"
        return who or terms

    @property
    def cite(self) -> str:
        """The publisher's own citation, else the makers, the year, the title, and the URL."""
        if self.citation:
            return self.citation
        who = self.maker or self.attribution or ""
        year = f"({self.year})" if self.year is not None else ""
        lead = " ".join(part for part in (who, year) if part)
        return ". ".join(part.rstrip(".") for part in (lead, self.title) if part) + f". {self.url}"


@dataclass(frozen=True)
class Dataset:
    """A document whose files go on the map, and the credit of its data."""

    document: Document
    credit: Credit


def _makers(document: Document) -> tuple[str, ...]:
    """Return the licensors of ``document``, else its producers."""
    for role in ("licensor", "producer"):
        names = tuple(p.name for p in document.providers if role in p.roles)
        if names:
            return tuple(dict.fromkeys(names))
    return ()


def _only_producer(entry: CatalogEntry | None) -> tuple[str, ...]:
    """Return the producer of a catalog that has one. Several do not say who made one collection."""
    return entry.producers if entry is not None and len(entry.producers) == 1 else ()


def _license(document: Document, collection: Document | None) -> tuple[str | None, str | None]:
    """Return the license of ``document`` and its URL, with what it leaves out from ``collection``.

    A link of the collection does not explain a different license of the document.
    """
    link = _license_link(document)
    if collection is None:
        return document.license, link
    if document.license and document.license != collection.license:
        return document.license, link
    return document.license or collection.license, link or _license_link(collection)


def _license_link(document: Document) -> str | None:
    """Return the URL of the first ``license`` link of ``document``."""
    return next((link.href for link in document.links if link.rel == "license"), None)


def _year(document: Document) -> int | None:
    """Return the year of publication, up to this year.

    The years that the data covers do not tell it, and a mirror sets ``updated`` on each sync.
    """
    if document.published is None or parse_datetime(document.published) is None:
        return None
    # In UTC, midnight on 1 January in Europe is still the year before.
    year = datetime.fromisoformat(document.published).year
    return year if year <= datetime.now(UTC).year else None


@dataclass(frozen=True)
class Terms:
    """The makers, the license, and the credit text that one item states itself."""

    makers: tuple[str, ...] = ()
    license: str | None = None
    license_url: str | None = None
    attribution: str | None = None


def terms_of(item: Document) -> Terms:
    """Return the makers, the license, and the credit text that ``item`` states itself."""
    return Terms(_makers(item), item.license, _license_link(item), item.attribution)


def credit_of_items(credit: Credit, items: Iterable[Terms | None]) -> Credit:
    """Return the ``credit`` of a layer that merges ``items``, with every maker and license.

    An item takes what it does not state from ``credit``, the credit of its collection.
    """
    full: dict[Terms, None] = {}
    for item in dict.fromkeys(items):
        own = item or Terms()
        shares = own.license in (None, credit.license)
        url = own.license_url or (credit.license_url if shares else None)
        makers = own.makers or credit.makers
        text = own.attribution or (credit.attribution if makers == credit.makers else None)
        full[Terms(makers, own.license or credit.license, url, text)] = None
    if not full:
        return credit
    if any(item.makers != credit.makers for item in full):
        makers = tuple(dict.fromkeys(name for item in full for name in item.makers))
        # The citation and the year of the collection credit its makers only.
        credit = replace(credit, makers=makers, citation=None, year=None)
    texts = dict.fromkeys(item.attribution or ", ".join(item.makers) for item in full)
    written = any(item.attribution for item in full)
    joined = ", ".join(text for text in texts if text)
    credit = replace(credit, attribution=joined if written else None)
    licenses = {(item.license, item.license_url): None for item in full}
    if len(licenses) == 1:
        ((name, url),) = licenses
        return replace(credit, license=name, license_url=url)
    names = [replace(credit, license=name, license_url=url).license_text for name, url in licenses]
    joined = ", ".join(dict.fromkeys(name for name in names if name))
    return replace(credit, license=joined, license_url=None)


def credit_of(
    document: Document, collection: Document | None = None, entry: CatalogEntry | None = None
) -> Credit:
    """Return the credit of ``document``. An item takes what it does not say from its ``collection``.

    A sub-catalog of a collection does so too, and gives its items the credit of that collection.

    ``entry`` is the registry's entry of the catalog, whose one producer stands in for missing providers.
    """
    if collection is None:
        collection = document.part_of
    elif collection.part_of is not None:
        collection = collection.part_of
    sources = [document] if collection is None else [document, collection]
    # The texts and the year of a collection credit its makers, and an item can have others.
    own = _makers(document)
    alike = sources if collection is None or own in ((), _makers(collection)) else [document]
    license_id, license_url = _license(document, collection)
    return Credit(
        title=document.title,
        description=next((source.description for source in sources if source.description), ""),
        url=collection.href
        if collection is not None
        else (collection_href(document) or document.href),
        makers=next((names for source in sources if (names := _makers(source))), ())
        or _only_producer(entry),
        license=license_id,
        license_url=license_url,
        attribution=next((source.attribution for source in alike if source.attribution), None),
        citation=next((source.citation for source in alike if source.citation), None),
        year=next((year for source in alike if (year := _year(source)) is not None), None),
    )
