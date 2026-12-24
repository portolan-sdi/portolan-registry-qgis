"""Read static STAC documents into the shapes the plugin displays.

Ported from GeoLibre's ``stac-api.ts`` (MIT, see NOTICE).
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field, replace
from math import isfinite
from typing import TYPE_CHECKING, Any, Literal

from portolan_registry_qgis.core.dates import parse_datetime, temporal_extent
from portolan_registry_qgis.core.geoparquet import GEOMETRY_NAMES
from portolan_registry_qgis.core.hrefs import (
    absolute_href,
    asset_href,
    bucket_url,
    folder_name,
    is_glob,
    is_http_url,
    scheme_https,
)
from portolan_registry_qgis.core.i18n import _

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping
    from datetime import datetime

Bbox = tuple[float, float, float, float]
NodeKind = Literal["catalog", "collection", "item"]
AssetFormat = Literal["pmtiles", "geojson", "cog", "parquet", "flatgeobuf", "copc", "csv"]

_COLLECTION_HREF = re.compile(r"/collection\.json($|[?#])", re.IGNORECASE)
_IMAGE_HREF = re.compile(r"\.(png|jpe?g|webp|gif|svg)($|[?#])", re.IGNORECASE)
STYLE_MEDIA_TYPE = "application/vnd.mapbox.style+json"  # i18n: skip - a media type
# The order in which the panel picks an asset to add. PMTiles draw at every
# zoom with the catalog's style. A COG or COPC is the data itself. GeoParquet
# reads only the map extent, and FlatGeobuf and GeoJSON come next. A CSV comes
# last, because it often has no geometry.
PREFERRED_FORMATS: tuple[AssetFormat, ...] = (
    "pmtiles",
    "cog",
    "copc",
    "parquet",
    "flatgeobuf",
    "geojson",
    "csv",
)
# The plugin does not add assets with these roles. A ``source`` asset is the
# upstream file before conversion. A ``collection-mirror`` asset is a
# GeoParquet index of the collection's items, not the data. An ``archive``
# asset is an earlier version of the data. The browser lists all three.
MIRROR_ROLE = "collection-mirror"
_NOT_LOADABLE_ROLES = frozenset({"source", MIRROR_ROLE, "archive"})
# A stac-geoparquet file of items has these columns. Its rows name the data.
INDEX_COLUMNS = frozenset({"assets", "links"})
# What a read of a Parquet file found: features with geometry, a table with
# no geometry, or a stac-geoparquet index of items.
ParquetKind = Literal["features", "table", "index"]
# Asset roles that do not hold the data.
_NOT_DATA_ROLES = frozenset({"thumbnail", "overview", "metadata"})
# An ``overview`` COG previews the whole dataset in one file, so the plugin
# adds it after the data. An overview with one of these roles stays out.
_NOT_OVERVIEW_ROLES = _NOT_LOADABLE_ROLES | {"thumbnail", "metadata"}


def is_image(href: str, media_type: str | None) -> bool:
    """Return whether an http(s) href names an image the panel can draw."""
    if not is_http_url(href):
        return False
    if media_type:
        return media_type.lower().startswith("image/") and "tiff" not in media_type.lower()
    return bool(_IMAGE_HREF.search(href))


@dataclass(frozen=True)
class Link:
    """A STAC link with its href resolved against the document it came from."""

    rel: str
    href: str
    title: str | None = None
    type: str | None = None
    extra: dict[str, Any] = field(default_factory=dict, compare=False)


@dataclass(frozen=True)
class Node:
    """A child of a catalog, before it is read.

    Only the link says what a node is, so a node classed as a catalog may turn
    out to be a collection once it is opened.
    """

    href: str
    title: str
    kind: NodeKind


@dataclass(frozen=True)
class Grid:
    """The pixel width of a raster, in the units of its CRS, and the CRS as text."""

    pixel: float
    crs: str


@dataclass(frozen=True)
class Asset:
    """A STAC asset with its href resolved and its format detected."""

    key: str
    href: str
    title: str | None
    type: str | None
    roles: tuple[str, ...]
    size: int | None
    checksum: str | None
    format: AssetFormat | None
    # True for a Parquet file whose ``table:columns`` list no geometry
    # column. The spec calls this a tabular collection.
    tabular: bool = False
    # The ``partition:glob`` of a partitioned asset, resolved like an href.
    glob: str | None = None
    # The pixel grid from the projection extension, when the asset gives it.
    grid: Grid | None = None
    # The dates of the asset's own data, such as the year of an overview.
    start: datetime | None = None
    end: datetime | None = None
    # True for a stac-geoparquet file that lists items, whose rows name the data files.
    index: bool = False
    # True when ``table:columns`` describe the Parquet file, so its kind is known.
    described: bool = False
    # The ``eo:common_name`` of each band, such as ``("red",)``.
    bands: tuple[str, ...] = ()
    # The absolute ``s3://`` href and glob, before a storage scheme gave their HTTPS form.
    source: str | None = None
    source_glob: str | None = None
    # The ``storage:refs`` of the asset.
    refs: tuple[str, ...] = ()
    # The ID of the item that holds the asset, or None for a collection's asset.
    item: str | None = None
    # When the file last changed, from the asset, else from its item or collection.
    updated: str | None = None

    @property
    def read_url(self) -> str | None:
        """The URL DuckDB reads: the href, or the bucket form of the glob.

        None for a glob that only HTTPS serves, because HTTPS has no listing.
        """
        return self.href if self.glob is None else bucket_url(self.glob)

    @property
    def label(self) -> str:
        """The asset's title, or its key when it has none."""
        return self.title or self.key

    @property
    def is_overview(self) -> bool:
        """Whether the asset is a COG with the ``overview`` role."""
        return self.format == "cog" and "overview" in self.roles

    @property
    def is_style(self) -> bool:
        """Whether the asset is a MapLibre style file."""
        return "style" in self.roles or (self.type or "").lower().startswith(STYLE_MEDIA_TYPE)


@dataclass(frozen=True)
class PmtilesLink:
    """A ``rel: pmtiles`` link from the web-map-links extension."""

    href: str
    title: str | None
    layers: tuple[str, ...]


@dataclass(frozen=True)
class Loadable:
    """A file the plugin can add to the map.

    A ``rel: pmtiles`` link has no asset. A data asset keeps its ``Asset``,
    for its size, checksum, and roles.
    """

    href: str
    title: str
    format: AssetFormat
    asset: Asset | None = None
    layers: tuple[str, ...] = ()


@dataclass(frozen=True)
class Column:
    """One ``table:columns`` entry: a column name, its type, and what it holds."""

    name: str
    type: str | None
    description: str | None


@dataclass(frozen=True)
class Provider:
    """One entry of a STAC ``providers`` list."""

    name: str
    roles: tuple[str, ...] = ()


@dataclass(frozen=True)
class Document:
    """What a catalog, collection, or item document holds."""

    href: str
    kind: NodeKind
    id: str
    title: str
    description: str
    children: tuple[Node, ...]
    assets: tuple[Asset, ...]
    pmtiles: tuple[PmtilesLink, ...]
    bbox: Bbox | None
    license: str | None
    links: tuple[Link, ...]
    start: datetime | None = None
    end: datetime | None = None
    columns: tuple[Column, ...] = ()
    # The band names of the collection's ``item_assets``, by asset key.
    item_bands: tuple[tuple[str, tuple[str, ...]], ...] = ()
    # The ``storage:schemes`` that resolve the ``s3://`` hrefs of the assets.
    storage: Mapping[str, Any] = field(default_factory=dict, compare=False)
    # The ground sample distance of an item in meters, from ``gsd``.
    gsd: float | None = None
    providers: tuple[Provider, ...] = ()
    # The credit text that the publisher asks for, from ``attribution``.
    attribution: str | None = None
    # The citation that the publisher asks for, from ``sci:citation``.
    citation: str | None = None
    # When the data was published. In a mirror, ``updated`` is the time of the last sync.
    published: str | None = None
    updated: str | None = None
    # The collection that holds this sub-catalog, when ``as_part`` gave it.
    part_of: Document | None = field(default=None, compare=False, repr=False)

    @property
    def styles(self) -> tuple[Asset, ...]:
        """The style assets, with the default style first."""
        styles = [asset for asset in self.assets if asset.is_style]
        return tuple(sorted(styles, key=lambda asset: "default" not in asset.roles))

    @property
    def default_style(self) -> Asset | None:
        """The style marked ``default``, or the only style when there is one."""
        styles = self.styles
        if not styles:
            return None
        if "default" in styles[0].roles or len(styles) == 1:
            return styles[0]
        return None

    @property
    def data_assets(self) -> tuple[Asset, ...]:
        """Assets other than styles, thumbnails, and metadata sidecars."""
        return only_data(self.assets)

    @property
    def overviews(self) -> tuple[Asset, ...]:
        """The COG assets with the ``overview`` role, which preview the whole dataset."""
        return tuple(
            asset
            for asset in self.assets
            if asset.is_overview
            and not asset.is_style
            and not _NOT_OVERVIEW_ROLES.intersection(asset.roles)
        )

    def loadable(self) -> tuple[Loadable, ...]:
        """Return the files the plugin can add, with no duplicates.

        PMTiles links come first, then the data assets with a known format,
        then the overview COGs.
        """
        shared = self.pmtiles_duplicates
        found = [
            # Translators: The name of a PMTiles archive whose link has no title.
            Loadable(link.href, link.title or _("Vector tiles"), "pmtiles", layers=link.layers)
            for link in self.pmtiles
        ]
        found += [
            Loadable(asset.href, asset.label, asset.format, asset=asset)
            for asset in self.data_assets
            if asset.format is not None
            and asset.href not in shared
            and not asset.index
            and not _NOT_LOADABLE_ROLES.intersection(asset.roles)
        ]
        hrefs = {item.href for item in found}
        for asset in self.overviews:
            if asset.format is not None and asset.href not in hrefs:
                hrefs.add(asset.href)
                found.append(Loadable(asset.href, asset.label, asset.format, asset=asset))
        return tuple(found)

    @property
    def pmtiles_duplicates(self) -> frozenset[str]:
        """The hrefs that a ``rel: pmtiles`` link and an asset both name.

        A publisher can list one archive as a link and as an asset. Each
        caller keeps one of the two, so the archive shows and downloads once.
        """
        return frozenset(link.href for link in self.pmtiles) & {asset.href for asset in self.assets}

    def preferred_href(self, *, parquet: bool = True) -> str | None:
        """Return the href of the asset to add when the user picks nothing else.

        The first PMTiles link wins, else the first data asset in
        ``PREFERRED_FORMATS`` order, else the first overview COG.
        """
        if self.pmtiles:
            return self.pmtiles[0].href
        candidates = self.loadable()
        data = [item for item in candidates if item.asset is None or not item.asset.is_overview]
        for wanted in PREFERRED_FORMATS:
            if wanted == "parquet" and not parquet:
                continue
            for candidate in data:
                if candidate.format == wanted:
                    return candidate.href
        return next((item.href for item in candidates if item not in data), None)

    @property
    def icon(self) -> str | None:
        """The href of the first ``rel: icon`` link that points to an image."""
        return next(
            (
                link.href
                for link in self.links
                if link.rel == "icon" and is_image(link.href, link.type)
            ),
            None,
        )

    @property
    def thumbnail(self) -> Asset | None:
        """The first image asset with the ``thumbnail`` role, else one with ``overview``."""
        for role in ("thumbnail", "overview"):
            for asset in self.assets:
                if role in asset.roles and is_image(asset.href, asset.type):
                    return asset
        return None


class StacError(ValueError):
    """A document is not a STAC object the plugin can read."""


# The link keys that ``Link`` holds. ``Link.extra`` keeps the rest.
_LINK_KEYS = frozenset({"rel", "href", "title", "type"})


def int_or_none(value: object) -> int | None:
    """Return ``value`` when it is an integer, else None. A bool is not an integer."""
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def str_or_none(value: object, *, empty_ok: bool = True) -> str | None:
    """Return ``value`` when it is a string, else None.

    Without ``empty_ok``, an empty string returns None.
    """
    if not isinstance(value, str) or (not value and not empty_ok):
        return None
    return value


def links_of(value: object, base: str) -> tuple[Link, ...]:
    """Return the well-formed links in ``value`` with absolute hrefs."""
    if not isinstance(value, list):
        return ()
    links = []
    for raw in value:
        if not isinstance(raw, dict) or not isinstance(raw.get("rel"), str) or not raw.get("href"):
            continue
        try:
            href = absolute_href(str(raw["href"]), base)
        except ValueError:
            continue
        links.append(
            Link(
                rel=raw["rel"],
                href=href,
                title=str_or_none(raw.get("title")),
                type=str_or_none(raw.get("type")),
                extra={k: v for k, v in raw.items() if k not in _LINK_KEYS},
            )
        )
    return tuple(links)


def children_of(document: dict[str, Any], base: str) -> tuple[Node, ...]:
    """Return a document's ``child`` and ``item`` links as tree nodes."""
    nodes = []
    for link in links_of(document.get("links"), base):
        if link.rel == "child" and is_http_url(link.href):
            kind: NodeKind = "collection" if _COLLECTION_HREF.search(link.href) else "catalog"
            nodes.append(Node(link.href, link.title or folder_name(link.href), kind))
        elif link.rel == "item" and is_http_url(link.href):
            nodes.append(Node(link.href, link.title or folder_name(link.href), "item"))
    return tuple(nodes)


def _finite(value: object) -> bool:
    """Return whether ``value`` is a number that converts to a finite float."""
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def horizontal_bbox(values: object) -> Bbox | None:
    """Return the horizontal corners of a 2D or 3D STAC bbox."""
    if not isinstance(values, (list, tuple)) or len(values) < 4 or len(values) % 2:
        return None
    if not all(_finite(value) for value in values):
        return None
    half = len(values) // 2
    return (
        float(values[0]),
        float(values[1]),
        float(values[half]),
        float(values[half + 1]),
    )


def collection_bbox(document: dict[str, Any]) -> Bbox | None:
    """Return the first spatial extent a collection declares, which covers the rest."""
    extent = document.get("extent")
    spatial = extent.get("spatial") if isinstance(extent, dict) else None
    boxes = spatial.get("bbox") if isinstance(spatial, dict) else None
    return horizontal_bbox(boxes[0]) if isinstance(boxes, list) and boxes else None


_FORMAT_RULES: tuple[tuple[AssetFormat, str, re.Pattern[str]], ...] = (
    ("pmtiles", "pmtiles", re.compile(r"\.pmtiles($|\?)", re.IGNORECASE)),
    ("geojson", "geo+json", re.compile(r"\.geojson($|\?)", re.IGNORECASE)),
    ("cog", "geotiff", re.compile(r"\.tiff?($|\?)", re.IGNORECASE)),
    ("parquet", "parquet", re.compile(r"\.(geo)?parquet($|\?)", re.IGNORECASE)),
    ("flatgeobuf", "flatgeobuf", re.compile(r"\.fgb($|\?)", re.IGNORECASE)),
    ("copc", "copc", re.compile(r"\.copc\.la[sz]($|\?)", re.IGNORECASE)),
    ("csv", "text/csv", re.compile(r"\.csv($|\?)", re.IGNORECASE)),
)


def asset_format(href: str, media_type: str | None) -> AssetFormat | None:
    """Detect a format from the media type, then from the file extension.

    Returns None when the href is not http(s), because the readers behind
    "Add to map" cannot open object-store URIs that nothing resolved.
    """
    if not is_http_url(href):
        return None
    media = (media_type or "").lower()
    for name, fragment, _pattern in _FORMAT_RULES:
        if fragment in media:
            return name
    for name, _media, extension in _FORMAT_RULES:
        if extension.search(href):
            return name
    return None


def _account(raw: dict[str, Any], fallback: str | None) -> str | None:
    storage = raw.get("table:storage_options")  # i18n: skip - a STAC key
    if isinstance(storage, dict) and isinstance(storage.get("account_name"), str):
        return str(storage["account_name"])
    return fallback


_GEOMETRY_TYPES = (
    "geometry",
    "geography",
    "wkb",
    "point",
    "linestring",
    "polygon",
    "multipoint",
    "multilinestring",
    "multipolygon",
)


def is_geometry_column(column: object) -> bool:
    """Return whether a ``table:columns`` entry describes a geometry column.

    The table extension has no geometry type. Publishers write the GeoParquet
    type, such as ``geometry``, or the storage type ``binary`` under a common
    geometry name.
    """
    if not isinstance(column, dict):
        return False
    name = str(column.get("name") or "").lower()
    kind = str(column.get("type") or "").lower()
    return name in GEOMETRY_NAMES or kind.startswith(_GEOMETRY_TYPES)


def is_tabular(columns: object) -> bool:
    """Return whether ``table:columns`` list columns and none of them is a geometry.

    A missing or empty list returns False, because it tells nothing.
    """
    if not isinstance(columns, list) or not columns:
        return False
    return not any(is_geometry_column(column) for column in columns)


def is_item_index(columns: object) -> bool:
    """Return whether ``table:columns`` describe stac-geoparquet items, with assets and links."""
    if not isinstance(columns, list):
        return False
    names = {column.get("name") for column in columns if isinstance(column, dict)}
    return names >= INDEX_COLUMNS


def only_data(assets: Iterable[Asset]) -> tuple[Asset, ...]:
    """Return the assets other than styles, thumbnails, metadata sidecars, and item indexes."""
    return tuple(
        asset
        for asset in assets
        if not asset.is_style and not asset.index and not _NOT_DATA_ROLES.intersection(asset.roles)
    )


def common_names(raw: dict[str, Any]) -> tuple[str, ...]:
    """Return the ``eo:common_name`` of each band of an asset, or of an ``item_assets`` entry.

    The names come from ``bands``, else from the older ``eo:bands``. A band
    without a name gives an empty string.
    """
    pairs = (("bands", "eo:common_name"), ("eo:bands", "common_name"))  # i18n: skip - STAC keys
    for key, field_name in pairs:
        bands = raw.get(key)
        if not isinstance(bands, list) or not bands:
            continue
        names = tuple(
            str(band.get(field_name) or "") if isinstance(band, dict) else "" for band in bands
        )
        if any(names):
            return names
    return ()


def item_bands(document: dict[str, Any]) -> tuple[tuple[str, tuple[str, ...]], ...]:
    """Return the band names of each ``item_assets`` entry of a collection, by asset key."""
    raw = document.get("item_assets")
    if not isinstance(raw, dict):
        return ()
    found = (
        (str(key), common_names(value)) for key, value in raw.items() if isinstance(value, dict)
    )
    return tuple((key, names) for key, names in found if names)


def _roles(raw: object) -> tuple[str, ...]:
    """Return the string roles of an asset's ``roles`` list."""
    return tuple(r for r in raw if isinstance(r, str)) if isinstance(raw, list) else ()


def grid_of(raw: dict[str, Any]) -> Grid | None:
    """Return the pixel grid of an asset from ``proj:transform`` and its CRS, or None.

    The CRS is ``proj:code``, else ``proj:epsg``, else ``proj:wkt2``.
    """
    transform = raw.get("proj:transform")  # i18n: skip - a STAC key
    if not isinstance(transform, list) or len(transform) < 6 or not _finite(transform[0]):
        return None
    pixel = abs(float(transform[0]))
    epsg = int_or_none(raw.get("proj:epsg"))  # i18n: skip - a STAC key
    crs = (
        str_or_none(raw.get("proj:code"), empty_ok=False)  # i18n: skip - a STAC key
        or (f"EPSG:{epsg}" if epsg is not None else None)
        or str_or_none(raw.get("proj:wkt2"), empty_ok=False)  # i18n: skip - a STAC key
    )
    return Grid(pixel, crs) if pixel > 0 and crs is not None else None


def _asset_dates(raw: dict[str, Any]) -> tuple[datetime | None, datetime | None]:
    """Return an asset's ``start_datetime`` and ``end_datetime``, else ``datetime`` for both."""
    start = parse_datetime(raw.get("start_datetime"))
    end = parse_datetime(raw.get("end_datetime"))
    if start is None and end is None:
        moment = parse_datetime(raw.get("datetime"))
        return moment, moment
    return start, end


def _asset(
    key: object, raw: dict[str, Any], href: str, shared_columns: object, glob: str | None
) -> Asset:
    """Read one asset whose href and glob are already resolved."""
    media = str_or_none(raw.get("type"))
    detected = asset_format(href, media)
    columns = raw.get("table:columns", shared_columns)  # i18n: skip - a STAC key
    start, end = _asset_dates(raw)
    roles = _roles(raw.get("roles"))
    parquet = detected == "parquet"
    return Asset(
        key=str(key),
        href=href,
        title=str_or_none(raw.get("title")),
        type=media,
        roles=roles,
        size=int_or_none(raw.get("file:size")),  # i18n: skip - a STAC key
        checksum=str_or_none(raw.get("file:checksum")),  # i18n: skip - a STAC key
        format=detected,
        tabular=parquet and is_tabular(columns),
        glob=glob or (href if is_glob(href) else None),
        grid=grid_of(raw),
        start=start,
        end=end,
        index=parquet and (MIRROR_ROLE in roles or is_item_index(columns)),
        described=parquet and isinstance(columns, list) and bool(columns),
        bands=common_names(raw),
        updated=str_or_none(raw.get("updated"), empty_ok=False),
    )


def _s3_source(href: object, base: str) -> str | None:
    """Return ``href`` as an absolute ``s3://`` URL, or None for any other href."""
    if not isinstance(href, str) or not href:
        return None
    try:
        resolved = absolute_href(href, base)
    except ValueError:
        return None
    return resolved if resolved.startswith("s3://") else None


def storage_schemes(document: dict[str, Any]) -> dict[str, Any]:
    """Return the ``storage:schemes`` of a document, or of an item's properties."""
    schemes = document.get("storage:schemes")  # i18n: skip - a STAC key
    properties = document.get("properties")
    if schemes is None and isinstance(properties, dict):
        schemes = properties.get("storage:schemes")  # i18n: skip - a STAC key
    return schemes if isinstance(schemes, dict) else {}


def _refs(raw: dict[str, Any]) -> tuple[str, ...]:
    """Return the ``storage:refs`` of an asset."""
    refs = raw.get("storage:refs")  # i18n: skip - a STAC key
    return tuple(ref for ref in refs if isinstance(ref, str)) if isinstance(refs, list) else ()


def _glob_of(raw: dict[str, Any], base: str, schemes: dict[str, Any]) -> str | None:
    """Return the resolved ``partition:glob`` of a collection or an asset, or None."""
    glob = raw.get("partition:glob")  # i18n: skip - a STAC key
    if not isinstance(glob, str) or not glob:
        return None
    try:
        return asset_href(glob, base, schemes=schemes, refs=_refs(raw))
    except ValueError:
        return None


def with_partitions(
    document: dict[str, Any], base: str, assets: tuple[Asset, ...]
) -> tuple[Asset, ...]:
    """Apply a collection's ``partition:glob`` to its assets.

    A glob asset that DuckDB cannot list takes the collection glob. A
    collection with no Parquet data gets one asset that reads the glob.
    """
    glob = _glob_of(document, base, storage_schemes(document))
    if glob is None:
        return assets
    source_glob = _s3_source(document.get("partition:glob"), base)  # i18n: skip - a STAC key
    fixed = tuple(
        replace(asset, glob=glob, source_glob=source_glob)
        if asset.glob and asset.read_url is None
        else asset
        for asset in assets
    )
    if any(asset.format == "parquet" for asset in only_data(fixed)):
        return fixed
    shared = document.get("table:columns")  # i18n: skip - a STAC key
    partitions = Asset(
        key="partition:glob",  # i18n: skip - a STAC key
        href=glob,
        title=_("All partitions"),
        type="application/vnd.apache.parquet",  # i18n: skip - a media type
        roles=("data",),
        size=None,
        checksum=None,
        format="parquet",
        tabular=is_tabular(shared),
        glob=glob,
        index=is_item_index(shared),
        described=isinstance(shared, list) and bool(shared),
        source_glob=source_glob,
        refs=_refs(document),
    )
    return (*fixed, partitions)


def assets_of(document: dict[str, Any], base: str) -> tuple[Asset, ...]:
    """Return a document's assets with resolved hrefs and detected formats.

    A Parquet asset is tabular when its own ``table:columns``, else the
    document's or the item properties', list no geometry column.
    """
    raw_assets = document.get("assets")
    if not isinstance(raw_assets, dict):
        return ()
    properties = document.get("properties")
    props = properties if isinstance(properties, dict) else {}
    item_account = _account(props, None)
    schemes = storage_schemes(document)
    shared_columns = document.get("table:columns")  # i18n: skip - a STAC key
    if shared_columns is None:
        shared_columns = props.get("table:columns")  # i18n: skip - a STAC key
    assets = []
    for key, raw in raw_assets.items():
        if not isinstance(raw, dict) or not isinstance(raw.get("href"), str):
            continue
        try:
            href = asset_href(raw["href"], base, _account(raw, item_account), schemes, _refs(raw))
        except ValueError:
            continue
        asset = _asset(key, raw, href, shared_columns, _glob_of(raw, base, schemes))
        source = _s3_source(raw["href"], base)
        assets.append(
            replace(
                asset,
                source=source,
                source_glob=_s3_source(raw.get("partition:glob"), base),  # i18n: skip - a STAC key
                refs=_refs(raw),
            )
            if source is not None or asset.glob is not None
            else asset
        )
    return tuple(assets)


def _scheme_url(
    source: str | None, schemes: Mapping[str, Any], refs: tuple[str, ...]
) -> str | None:
    """Return the HTTPS URL of an ``s3://`` ``source`` at its scheme's endpoint, or None."""
    return scheme_https(source, schemes, refs) if source is not None else None


def _with_scheme(asset: Asset, schemes: Mapping[str, Any]) -> Asset:
    """Return ``asset`` with its ``s3://`` href and glob at the endpoints of ``schemes``."""
    href = _scheme_url(asset.source, schemes, asset.refs) or asset.href
    glob = asset.glob
    if asset.source_glob is not None:
        glob = _scheme_url(asset.source_glob, schemes, asset.refs) or glob
        if asset.source is None and asset.href == asset.glob and glob is not None:
            # The asset that reads a collection's glob has the glob as its href.
            href = glob
    elif asset.glob is not None and asset.glob == asset.href:
        glob = href
    if (href, glob) == (asset.href, asset.glob):
        return asset
    return replace(asset, href=href, glob=glob)


def collection_href(document: Document) -> str | None:
    """Return the collection, else the parent, of an item. None for a catalog or a collection."""
    if document.kind != "item":
        return None
    for rel in ("collection", "parent"):
        link = next((link for link in document.links if link.rel == rel), None)
        if link is not None:
            return link.href
    return None


def parent_href(document: Document) -> str | None:
    """Return the parent of a sub-catalog. None for a root catalog, a collection, or an item."""
    if document.kind != "catalog":
        return None
    link = next((link for link in document.links if link.rel == "parent"), None)
    return link.href if link is not None and link.href != document.href else None


def as_part(document: Document, collection: Document) -> Document:
    """Return the sub-catalog ``document`` as a part of ``collection``, with its schemes and bands."""
    return replace(
        with_schemes(document, collection.storage),
        part_of=collection,
        item_bands=document.item_bands or collection.item_bands,
    )


def root_href(document: Document) -> str:
    """Return the catalog that holds ``document``: its ``root`` link, else the document itself."""
    return next((link.href for link in document.links if link.rel == "root"), document.href)


def with_schemes(document: Document, inherited: Mapping[str, Any]) -> Document:
    """Return ``document`` with the ``storage:schemes`` of its parent, ``inherited``, added.

    The document's own schemes come first. The ``s3://`` hrefs resolve again.
    """
    if not inherited:
        return document
    schemes = {
        **document.storage,
        **{k: v for k, v in inherited.items() if k not in document.storage},
    }
    assets = tuple(_with_scheme(asset, schemes) for asset in document.assets)
    return replace(document, assets=assets, storage=schemes)


def pmtiles_links(links: tuple[Link, ...]) -> tuple[PmtilesLink, ...]:
    """Return the ``rel: pmtiles`` links and their default-visible layers."""
    found = []
    for link in links:
        if link.rel != "pmtiles" or not is_http_url(link.href):
            continue
        layers = link.extra.get("pmtiles:layers")  # i18n: skip - a STAC key
        names = tuple(n for n in layers if isinstance(n, str)) if isinstance(layers, list) else ()
        found.append(PmtilesLink(link.href, link.title, names))
    return tuple(found)


def columns_of(document: dict[str, Any]) -> tuple[Column, ...]:
    """Return the ``table:columns`` of a collection, or of an item's properties."""
    raw = document.get("table:columns")  # i18n: skip - a STAC key
    if raw is None:
        properties = document.get("properties")
        if isinstance(properties, dict):
            raw = properties.get("table:columns")  # i18n: skip - a STAC key
    if not isinstance(raw, list):
        return ()
    return tuple(
        Column(
            name=column["name"],
            type=str_or_none(column.get("type"), empty_ok=False),
            description=str_or_none(column.get("description"), empty_ok=False),
        )
        for column in raw
        if isinstance(column, dict) and isinstance(column.get("name"), str) and column["name"]
    )


def _kind_of(document: dict[str, Any]) -> NodeKind:
    kind = document.get("type")
    if kind == "Collection":
        return "collection"
    if kind == "Feature":
        return "item"
    if kind == "Catalog":
        return "catalog"
    raise StacError(
        _("Not a STAC catalog, collection, or item (type is {kind})").format(kind=repr(kind))
    )


def _bbox_of(document: dict[str, Any], kind: NodeKind) -> Bbox | None:
    if kind == "collection":
        return collection_bbox(document)
    return horizontal_bbox(document.get("bbox"))


def _text(document: dict[str, Any], *keys: str) -> str:
    for key in keys:
        value = document.get(key)
        if isinstance(value, str) and value:
            return value
    return ""


@dataclass(frozen=True)
class Fetched:
    """A fetched JSON document, and the URL it came from after any redirect."""

    document: object
    url: str


def read_fetched(fetched: object, href: str) -> Document:
    """Read a ``Fetched`` document, or plain JSON, that the plugin asked for at ``href``."""
    if isinstance(fetched, Fetched):
        return read_document(fetched.document, href, fetched.url)
    return read_document(fetched, href)


def providers_of(value: object) -> tuple[Provider, ...]:
    """Return the entries of a STAC ``providers`` list that have a name."""
    if not isinstance(value, list):
        return ()
    return tuple(
        Provider(raw["name"].strip(), _roles(raw.get("roles")))
        for raw in value
        if isinstance(raw, dict) and isinstance(raw.get("name"), str) and raw["name"].strip()
    )


def _citation(document: dict[str, Any]) -> str | None:
    """Return the ``sci:citation`` of a document or of an item's properties."""
    return _text(document, "sci:citation").strip() or None  # i18n: skip - a STAC key


def _gsd(document: dict[str, Any]) -> float | None:
    """Return the ``gsd`` of an item's properties, or of the document, as a positive number."""
    properties = document.get("properties")
    props = properties if isinstance(properties, dict) else {}
    value = props.get("gsd", document.get("gsd"))
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not isfinite(value) or value <= 0:
        return None
    return float(value)


def read_document(document: object, href: str, base: str | None = None) -> Document:
    """Read a fetched STAC document. Relative hrefs resolve against ``base``, else ``href``.

    Raises:
        StacError: The JSON is not a STAC catalog, collection, or item.
    """
    if not isinstance(document, dict):
        raise StacError(_("The link did not return a STAC document"))
    kind = _kind_of(document)
    href_base = base or href
    links = links_of(document.get("links"), href_base)
    properties = document.get("properties")
    props = properties if isinstance(properties, dict) else {}
    doc_id = _text(document, "id") or folder_name(href)
    license_value = document.get("license", props.get("license"))
    updated = _text(document, "updated") or _text(props, "updated") or None
    item = doc_id if kind == "item" else None
    assets = with_partitions(document, href_base, assets_of(document, href_base))
    start, end = temporal_extent(document)
    return Document(
        href=href,
        kind=kind,
        id=doc_id,
        title=_text(document, "title") or _text(props, "title") or doc_id,
        description=_text(document, "description") or _text(props, "description"),
        children=children_of(document, href_base),
        assets=tuple(
            replace(asset, item=item, updated=asset.updated or updated) for asset in assets
        ),
        pmtiles=pmtiles_links(links),
        bbox=_bbox_of(document, kind),
        license=license_value if isinstance(license_value, str) else None,
        links=links,
        start=start,
        end=end,
        columns=columns_of(document),
        item_bands=item_bands(document),
        storage=storage_schemes(document),
        gsd=_gsd(document),
        providers=providers_of(document.get("providers", props.get("providers"))),
        attribution=(_text(document, "attribution") or _text(props, "attribution")).strip() or None,
        citation=_citation(document) or _citation(props),
        published=_text(document, "published") or _text(props, "published") or None,
        updated=updated,
    )
