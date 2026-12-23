"""Read the Portolan registry export into catalog entries.

Ported from GeoLibre's ``portolanIndexFromDocument`` (MIT, see NOTICE).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from portolan_registry_qgis.core.catalog_index import index_link
from portolan_registry_qgis.core.dates import parse_datetime
from portolan_registry_qgis.core.hrefs import is_http_url
from portolan_registry_qgis.core.i18n import _
from portolan_registry_qgis.core.stac import (
    Bbox,
    horizontal_bbox,
    int_or_none,
    links_of,
    providers_of,
    str_or_none,
)

REGISTRY_URL = "https://registry.portolan-sdi.org/v0.1/catalogs.json"  # i18n: skip - a URL
_PREFIX = "portolan_registry:"
# The status of a catalog that left the registry. The plugin does not list it.
REMOVED = "removed"


class RegistryError(ValueError):
    """The registry returned something other than a catalog list."""


@dataclass(frozen=True)
class CatalogEntry:
    """One registered catalog and the facts the registry recorded about it."""

    id: str
    title: str
    url: str
    status: str
    bbox: Bbox | None
    licenses: tuple[str, ...]
    collection_count: int | None
    feature_count: int | None
    total_size_bytes: int | None
    updated: str | None
    logo_url: str | None
    failure_reason: str | None
    deprecated: bool = False
    deprecated_since: str | None = None
    deprecated_reason: str | None = None
    superseded_by: str | None = None
    # The organizations that made the data, which a mirror did not.
    producers: tuple[str, ...] = ()

    @property
    def registered(self) -> bool:
        """Return whether the registry gave the catalog an ID of its own."""
        return self.id != self.url

    def matches(self, text: str) -> bool:
        """Return whether ``text`` appears in the title, id, URL, or licenses."""
        needle = text.strip().casefold()
        if not needle:
            return True
        haystack = " ".join((self.title, self.id, self.url, *self.licenses)).casefold()
        return needle in haystack

    def intersects(self, bbox: Bbox) -> bool:
        """Return whether the catalog's extent overlaps ``bbox``.

        A catalog without a recorded extent is kept, because the filter cannot
        rule it out.
        """
        if self.bbox is None:
            return True
        west, south, east, north = self.bbox
        return west <= bbox[2] and east >= bbox[0] and south <= bbox[3] and north >= bbox[1]


def unregistered(url: str, title: str) -> CatalogEntry:
    """Return an entry for a catalog that the registry does not list."""
    return CatalogEntry(
        id=url,
        title=title or url,
        url=url,
        status="unknown",
        bbox=None,
        licenses=(),
        collection_count=None,
        feature_count=None,
        total_size_bytes=None,
        updated=None,
        logo_url=None,
        failure_reason=None,
    )


def _licenses(value: object) -> tuple[str, ...]:
    """Return the license IDs of a list of ``{id, count}`` objects, or of the older ID-to-count map."""
    if isinstance(value, dict):
        return tuple(sorted(value))
    if not isinstance(value, list):
        return ()
    ids = {str_or_none(raw.get("id"), empty_ok=False) for raw in value if isinstance(raw, dict)}
    return tuple(sorted(ident for ident in ids if ident is not None))


def _entry(link: dict[str, Any], href: str, title: str | None) -> CatalogEntry:
    def field(name: str) -> object:
        return link.get(_PREFIX + name)

    logo = field("logo")
    return CatalogEntry(
        id=str_or_none(field("id"), empty_ok=False) or href,
        title=title or href,
        url=href,
        status=str_or_none(field("status"), empty_ok=False) or "unknown",
        bbox=horizontal_bbox(link.get("bbox")),
        licenses=_licenses(field("licenses")),
        collection_count=int_or_none(field("collection_count")),
        feature_count=int_or_none(field("feature_count")),
        total_size_bytes=int_or_none(field("total_size_bytes")),
        updated=str_or_none(field("updated"), empty_ok=False),
        logo_url=str_or_none(logo.get("href"), empty_ok=False) if isinstance(logo, dict) else None,
        failure_reason=str_or_none(field("failure_reason"), empty_ok=False),
        deprecated=field("deprecated") is True,
        deprecated_since=str_or_none(field("deprecated_since"), empty_ok=False),
        deprecated_reason=str_or_none(field("deprecated_reason"), empty_ok=False),
        superseded_by=str_or_none(field("superseded_by"), empty_ok=False),
        producers=tuple(provider.name for provider in providers_of(field("producers"))),
    )


def parse_registry(document: object, base: str = REGISTRY_URL) -> list[CatalogEntry]:
    """Return the registry's catalogs, sorted by title, without removed catalogs.

    Raises:
        RegistryError: The document is not a STAC catalog with a links list.
    """
    if not isinstance(document, dict) or document.get("type") != "Catalog":
        raise RegistryError(_("The Portolan registry returned an invalid catalog list"))
    raw_links = document.get("links")
    if not isinstance(raw_links, list):
        raise RegistryError(_("The Portolan registry returned an invalid catalog list"))
    entries: list[CatalogEntry] = []
    for raw in raw_links:
        # One link at a time, so a link links_of drops cannot shift the
        # pairing between a raw link and its resolved href.
        entries.extend(
            _entry(raw, link.href, link.title)
            for link in links_of([raw], base)
            if link.rel == "child" and is_http_url(link.href)
        )
    entries = [entry for entry in entries if entry.status != REMOVED]
    return sorted(entries, key=lambda entry: entry.title.casefold())


def parse_registry_index(document: object, base: str = REGISTRY_URL) -> str | None:
    """Return the URL of the registry's collection index, or None without one."""
    if not isinstance(document, dict):
        return None
    return index_link(links_of(document.get("links"), base))


def successor(entries: list[CatalogEntry], entry: CatalogEntry) -> CatalogEntry | None:
    """Return the entry that replaces ``entry``, or None."""
    if entry.superseded_by is None:
        return None
    return next((other for other in entries if other.id == entry.superseded_by), None)


def deprecation_notes(entries: list[CatalogEntry], entry: CatalogEntry) -> list[str]:
    """Return the lines that say since when ``entry`` is deprecated, why, and what replaces it."""
    if not entry.deprecated:
        return []
    since = parse_datetime(entry.deprecated_since)
    if since is not None:
        notes = [_("Deprecated since {date}").format(date=since.date().isoformat())]
    else:
        notes = [_("Deprecated")]
    if entry.deprecated_reason:
        notes.append(entry.deprecated_reason)
    if entry.superseded_by:
        other = successor(entries, entry)
        title = other.title if other is not None else entry.superseded_by
        # Translators: {title} is the title of the catalog that replaces a deprecated one.
        notes.append(_("Replaced by {title}").format(title=title))
    return notes


def statuses(entries: list[CatalogEntry]) -> list[str]:
    """Return the distinct statuses in ``entries``, sorted."""
    return sorted({entry.status for entry in entries})


def filter_entries(
    entries: list[CatalogEntry],
    text: str = "",
    status: str | None = None,
    bbox: Bbox | None = None,
) -> list[CatalogEntry]:
    """Return the entries that match every filter given."""
    return [
        entry
        for entry in entries
        if entry.matches(text)
        and (status is None or entry.status == status)
        and (bbox is None or entry.intersects(bbox))
    ]
