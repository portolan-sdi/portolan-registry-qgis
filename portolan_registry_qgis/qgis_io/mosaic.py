"""Add the COG files of a collection's items as one GDAL VRT raster layer.

The VRT goes into the session folder of ``parquet_layer``. The layer keeps
the COG URLs, so ``rebuild`` can write a lost VRT again.
"""

from __future__ import annotations

import json
import uuid
from collections import Counter
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple

from osgeo import gdal, ogr
from qgis.core import Qgis, QgsProviderRegistry, QgsRasterLayer

from portolan_registry_qgis.core import mirror as mirrors
from portolan_registry_qgis.core import parquet_query
from portolan_registry_qgis.core import scope as scopes
from portolan_registry_qgis.core.credits import terms_of
from portolan_registry_qgis.core.dates import in_range
from portolan_registry_qgis.core.download import Walk, walk
from portolan_registry_qgis.core.i18n import _, ngettext, number
from portolan_registry_qgis.core.loadable import index_globs, with_index_globs
from portolan_registry_qgis.core.provenance import source_files
from portolan_registry_qgis.core.stac import read_fetched, with_schemes
from portolan_registry_qgis.qgis_io import parquet_layer
from portolan_registry_qgis.qgis_io.layers import (
    LayerError,
    blocked_message,
    explain_open_error,
    gdal_open_error,
    gdal_path,
    remote_reads,
)
from portolan_registry_qgis.qgis_io.log import log
from portolan_registry_qgis.qgis_io.mirror_copy import local_copies, part_rows
from portolan_registry_qgis.qgis_io.network import run_task

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from concurrent.futures import Executor

    from qgis.core import QgsTask

    from portolan_registry_qgis.core.download import FetchJson
    from portolan_registry_qgis.core.scope import Wanted
    from portolan_registry_qgis.core.stac import Document

# The layer keeps the COG URLs here, one per line, so a saved project can
# build the VRT again.
SOURCES_PROPERTY = "portolan/mosaic_sources"
# The polygon that clips a mosaic, as WKT in EPSG:4326, so a saved project
# clips it again.
CLIP_PROPERTY = "portolan/mosaic_clip"
# The walk stops after this many documents.
MAX_DOCUMENTS = 20000
# The smallest overview, in pixels, that a mosaic without overviews gets.
OVERVIEW_MIN_SIZE = 256


class MosaicCancelledError(LayerError):
    """The user cancelled the VRT while GDAL read the files."""


def item_files_in(
    collection: Document,
    wanted: Wanted,
    fetch_json: FetchJson,
    executor: Executor | None = None,
    cancelled: Callable[[], bool] | None = None,
) -> list[mirrors.ItemFile]:
    """Return the file of each ``wanted`` item below ``collection``: its COG, else its GeoParquet.

    The stac-geoparquet files of items answer through DuckDB when they can.
    Else the function walks the items at any depth. Raise LayerError when only
    the files could list the items. Safe off the main thread.
    """
    context = _start_context(collection, fetch_json)
    start = with_schemes(collection, context.schemes)
    indexes = mirrors.mirror_hrefs(with_index_globs(start, context.globs))
    # Without a link to an item, a walk finds nothing, whatever the area holds.
    alone = start.kind != "item" and not start.children
    if indexes and parquet_query.duckdb_status()[0]:
        import duckdb

        url = indexes[0]
        try:
            con = parquet_query.connection(parquet_layer.extension_directory())
            found: list[mirrors.ItemFile] = []
            rows = mirrors.index_context(start, context.names)
            rows = replace(rows, copies=local_copies(start, list(indexes), cancelled))
            for url in indexes:
                found += mirrors.listed_files(con, [url], wanted, cancelled, rows)
            return _once(found)
        except (duckdb.Error, OSError, ValueError) as error:
            if cancelled is not None and cancelled():
                return []
            if alone:
                message = _("Could not read {url}: {error}").format(url=url, error=error)
                raise LayerError(message) from error
            log(
                _("Could not read {url}, so the plugin reads each item: {error}").format(
                    url=url, error=error
                ),
                Qgis.MessageLevel.Info,
            )
    elif indexes and alone:
        raise LayerError(_("QGIS needs DuckDB to read the list of the items"))
    elif not indexes:
        files = _part_files(start, wanted, fetch_json, executor, cancelled)
        if files is not None:
            return files
    how = Walk(MAX_DOCUMENTS, cancelled, executor, schemes=context.schemes)
    return walked_files(collection.href, wanted, fetch_json, how, context)


def _part_files(
    part: Document,
    wanted: Wanted,
    fetch_json: FetchJson,
    executor: Executor | None,
    cancelled: Callable[[], bool] | None,
) -> list[mirrors.ItemFile] | None:
    """Return the files of a sub-catalog from the mirror of its collection, or None to walk."""
    collection = part.part_of
    url = mirrors.mirror_href(collection) if collection is not None else None
    if url is None or not parquet_query.duckdb_status()[0]:
        return None
    import duckdb

    try:
        con = parquet_query.connection(parquet_layer.extension_directory())
        found = part_rows(con, part, fetch_json, executor, cancelled)
        files = mirrors.listed_files(con, found[0], wanted, cancelled, found[1]) if found else None
    except mirrors.NestedIndexError:
        return None
    except (duckdb.Error, OSError, ValueError) as error:
        if cancelled is None or not cancelled():
            log(
                _("Could not read {url}, so the plugin reads each item: {error}").format(
                    url=url, error=error
                ),
                Qgis.MessageLevel.Info,
            )
        return None
    # A GeoParquet file can be an index of more items, which only the walk follows.
    return None if files is None or any(file.table for file in files) else files


def _once(files: list[mirrors.ItemFile]) -> list[mirrors.ItemFile]:
    """Return ``files`` with the first file of each source only."""
    first: dict[str, mirrors.ItemFile] = {}
    for file in files:
        first.setdefault(file.href, file)
    return list(first.values())


class StartContext(NamedTuple):
    """The band names, the index globs, and the storage schemes that the start of a walk takes."""

    names: dict[str, tuple[str, ...]]
    globs: tuple[str, ...]
    schemes: Mapping[str, Any]


def _start_context(document: Document, fetch_json: FetchJson) -> StartContext:
    """Return the context of ``document``, or of the collection of an item or a sub-catalog."""
    names = mirrors.band_names(document)
    if document.part_of is not None:
        return StartContext(names, index_globs(document.part_of), document.storage)
    if document.kind != "item":
        return StartContext(names, index_globs(document), {})
    link = next((link for link in document.links if link.rel == "collection"), None)
    if link is None:
        return StartContext(names, (), {})
    try:
        collection = read_fetched(fetch_json(link.href), link.href)
    except (OSError, ValueError) as error:
        log(_("Could not read {url}: {error}").format(url=link.href, error=error))
        return StartContext(names, (), {})
    return StartContext(
        names or mirrors.band_names(collection), index_globs(collection), collection.storage
    )


@dataclass
class _Walked:
    """What a walk of the items found: item files, index files, undescribed files, and band names."""

    found: dict[str, mirrors.ItemFile] = field(default_factory=dict)
    indexes: list[str] = field(default_factory=list)
    # The undescribed GeoParquet files of each asset key, which can be indexes.
    unknown: dict[str, list[str]] = field(default_factory=dict)
    bands: dict[str, tuple[str, ...]] = field(default_factory=dict)
    globs: dict[str, None] = field(default_factory=dict)
    # The storage schemes of the item that gave each index or undescribed file.
    schemes: dict[str, Mapping[str, Any]] = field(default_factory=dict)

    def add(self, document: Document, wanted: Wanted) -> None:
        """Keep the file of ``document`` when it is a ``wanted`` item."""
        self.globs.update(dict.fromkeys(index_globs(document)))
        if document.kind != "item" or not scopes.intersects(document.bbox, wanted.scope):
            return
        if not in_range(document.start, document.end, wanted.dates):
            return
        item = with_index_globs(document, self.globs)
        for url in mirrors.mirror_hrefs(item):
            self.indexes.append(url)
            self.schemes[url] = item.storage
        href = mirrors.item_href(item.assets, self.bands, tables=wanted.tables)
        if href is None:
            return
        sources = source_files(mirrors.band_files(href), item.assets)
        table = mirrors.is_table(href, item.assets)
        file = mirrors.ItemFile(
            href, item.bbox, item.start, item.end, sources, table, terms_of(item)
        )
        self.found.setdefault(href, file)
        key = next(
            (
                a.key
                for a in item.assets
                if a.href == href and a.format == "parquet" and not a.described
            ),
            None,
        )
        if key is not None:
            self.unknown.setdefault(key, []).append(href)
            self.schemes[href] = item.storage

    def contexts(self, urls: list[str]) -> list[tuple[mirrors.IndexContext, list[str]]]:
        """Group ``urls`` by the storage schemes of their items, with the context of each group."""
        groups: dict[str, tuple[mirrors.IndexContext, list[str]]] = {}
        for url in urls:
            schemes = self.schemes.get(url, {})
            key = json.dumps(schemes, sort_keys=True, default=str)
            context = mirrors.IndexContext(names=self.bands, schemes=schemes)
            groups.setdefault(key, (context, []))[1].append(url)
        return list(groups.values())


def walked_files(
    start: str,
    wanted: Wanted,
    fetch_json: FetchJson,
    how: Walk | None = None,
    start_context: StartContext | None = None,
) -> list[mirrors.ItemFile]:
    """Read every item below ``start`` and return the files of the ``wanted`` ones, once each.

    An item whose file is a stac-geoparquet index of items gives the files of its rows.
    ``start_context`` is the context of ``start``, when known.
    """
    how = how or Walk(MAX_DOCUMENTS)
    cancelled = how.cancelled
    failures: list[tuple[str, str]] = []
    walked = _Walked()
    documents = walk(fetch_json, start, failures, how)
    count = 0
    for count, document in enumerate(documents):
        if count == 0:
            # An item at ``start`` takes the context of its collection.
            context = start_context or _start_context(document, fetch_json)
            walked.globs.update(dict.fromkeys(context.globs))
            walked.bands.update(context.names)
            walked.add(with_schemes(document, context.schemes), wanted)
        else:
            walked.bands.update(dict(document.item_bands))
            walked.add(document, wanted)
    if count + 1 + len(failures) >= how.max_documents:
        log(
            _("Read the first {n} documents below {start}, and left out the rest.").format(
                n=number(how.max_documents), start=start
            )
        )
    if failures:
        log(
            ngettext(
                "Could not read {n} document below {start}, first {first}",
                "Could not read {n} documents below {start}, first {first}",
                len(failures),
            ).format(n=number(len(failures)), start=start, first=failures[0][0])
        )
    files = list(walked.found.values())
    if not (walked.indexes or walked.unknown) or not parquet_query.duckdb_status()[0]:
        return files
    import duckdb

    try:
        con = parquet_query.connection(parquet_layer.extension_directory())
        among = _indexes_among(con, walked.unknown, cancelled)
    except (duckdb.Error, OSError, ValueError) as error:
        if not files:
            # Only the indexes hold files, so the error says why the mosaic is empty.
            raise
        first = next(iter(walked.indexes), None) or next(iter(walked.unknown.values()))[0]
        log(_("Could not read {url}: {error}").format(url=first, error=error))
        return files
    urls = list(dict.fromkeys([*walked.indexes, *among]))
    kept = [file for file in files if file.href not in set(urls)]
    if urls and not (cancelled is not None and cancelled()):
        for rows, group in walked.contexts(urls):
            kept += _index_rows(con, group, wanted, cancelled, rows)
    return _once(kept)


def _indexes_among(
    con: parquet_query.Connection,
    unknown: dict[str, list[str]],
    cancelled: Callable[[], bool] | None,
) -> list[str]:
    """Return the files in ``unknown`` that are indexes of items.

    ``unknown`` maps an asset key to its undescribed GeoParquet files. A read of
    the first file of each key tells the kind of all the files of the key.
    """
    if not unknown:
        return []
    kinds = parquet_query.parquet_kinds(con, [hrefs[0] for hrefs in unknown.values()], cancelled)
    return [href for hrefs in unknown.values() if kinds.get(hrefs[0]) == "index" for href in hrefs]


def _index_rows(
    con: parquet_query.Connection,
    urls: list[str],
    wanted: Wanted,
    cancelled: Callable[[], bool] | None,
    context: mirrors.IndexContext,
) -> list[mirrors.ItemFile]:
    """Return the item files of the indexes at ``urls``, in one query when DuckDB can.

    Else each index is read alone. An index that DuckDB cannot read stays out, and the log names it.
    """
    import duckdb

    try:
        return mirrors.listed_files(con, urls, wanted, cancelled, context)
    except (duckdb.Error, OSError, ValueError) as error:
        if len(urls) == 1 or (cancelled is not None and cancelled()):
            log(_("Could not read {url}: {error}").format(url=urls[0], error=error))
            return []
    found: list[mirrors.ItemFile] = []
    for url in urls:
        if cancelled is not None and cancelled():
            break
        try:
            found += mirrors.listed_files(con, [url], wanted, cancelled, context)
        except (duckdb.Error, OSError, ValueError) as error:
            log(_("Could not read {url}: {error}").format(url=url, error=error))
    return found


def write_vrt(
    hrefs: list[str],
    cancelled: Callable[[], bool] | None = None,
    clip: str | None = None,
    progress: Callable[[float], None] | None = None,
) -> Path:
    """Write a VRT over the COGs at ``hrefs`` into the session folder. Safe off the main thread.

    ``clip`` is EPSG:4326 WKT. With it, a warped VRT crops to the polygon and
    keeps the pixel grid. ``progress`` gets the share of the COGs GDAL has opened.
    Raise MosaicCancelledError on cancel, and LayerError when GDAL fails.
    """
    if not hrefs:
        raise LayerError(_("No file intersects the area"))
    path = parquet_layer.new_path(".vrt")
    try:
        _write_vrt_at(hrefs, path, cancelled, clip, progress)
    except BaseException:
        parquet_layer.discard_path(path)
        raise
    return path


def _write_vrt_at(
    hrefs: list[str],
    path: Path,
    cancelled: Callable[[], bool] | None,
    clip: str | None,
    progress: Callable[[float], None] | None = None,
) -> None:
    """Write the VRT of ``write_vrt`` at ``path``, and raise when it fails.

    Raises:
        MosaicCancelledError: ``cancelled`` returned True.
        LayerError: The GDAL settings block a file, or GDAL cannot build the VRT.
    """
    files = [file for href in hrefs for file in mirrors.band_files(href)]
    _raise_if_blocked(files)
    by_path = {gdal_path(file): file for file in files}
    bands, error, skipped = _build_vrt(hrefs, path, cancelled, clip, progress)
    reasons = _skip_reasons(skipped, by_path)
    if cancelled is not None and cancelled():
        # Translators: Why a task stopped. The user cancelled it.
        raise MosaicCancelledError(_("Cancelled"))
    if bands == 0 or not path.exists():
        raise _mosaic_error(len(hrefs), error, reasons)


def _raise_if_blocked(hrefs: list[str]) -> None:
    """Raise a ``LayerError`` when the GDAL settings block one of ``hrefs``.

    GDAL would draw nothing for such a file, so the error comes first.
    """
    blocked = next((message for h in hrefs if (message := blocked_message(h))), None)
    if blocked is not None:
        raise LayerError(blocked)


class _Steps:
    """Report the share of the VRT steps that is done, and tell GDAL to stop on a cancel."""

    def __init__(
        self,
        steps: int,
        cancelled: Callable[[], bool] | None,
        progress: Callable[[float], None] | None,
    ) -> None:
        self.steps = steps
        self.step = 0
        self.cancelled = cancelled
        self.progress = progress

    def __call__(self, complete: float, _message: object = None, _data: object = None) -> int:
        if self.progress is not None:
            self.progress((self.step + complete) / self.steps)
        return 0 if self.cancelled is not None and self.cancelled() else 1


def _build_vrt(
    hrefs: list[str],
    path: Path,
    cancelled: Callable[[], bool] | None,
    clip: str | None,
    progress: Callable[[float], None] | None = None,
) -> tuple[int, str, dict[str, str]]:
    """Let GDAL write the VRT over the COGs at ``hrefs`` at ``path``.

    Returns:
        The band count, which is 0 when GDAL wrote no VRT, GDAL's error,
        and GDAL's reason for each path it left out.
    """
    stacks = _stacks(hrefs)
    # One step opens the files for their CRS, and one step builds each band.
    report = _Steps(len(stacks[0]) + 1, cancelled, progress)
    # BuildVRT says only "Can't open <path>. Skipping it." for a file it
    # cannot open. The handler keeps those paths, to ask GDAL why.
    skipped: list[str] = []

    def keep(_level: int, _number: int, message: str) -> None:
        skip = mirrors.skipped_path(message)
        if skip is not None:
            skipped.append(skip)

    error = ""
    gdal.PushErrorHandler(keep)
    try:
        with remote_reads([file for stack in stacks for file in stack]):
            aligned = _aligned([[gdal_path(file) for file in stack] for stack in stacks], report)
            report.step = 1
            # A clipped mosaic builds the plain mosaic in memory first.
            dataset = _mosaic(aligned, "" if clip else str(path), report)
            bands = dataset.RasterCount if dataset is not None else 0
            if dataset is None:
                error = gdal.GetLastErrorMsg()
            elif clip:
                _warp(dataset, path, clip)
            # Closing the dataset writes the file.
            dataset = None
            reasons = {skip: gdal_open_error(skip) for skip in skipped}
    except RuntimeError as failure:
        return 0, str(failure), {}
    finally:
        gdal.PopErrorHandler()
    return bands, error, reasons


def _mosaic(stacks: list[list[str]], target: str, report: _Steps) -> gdal.Dataset | None:
    """Build the mosaic of ``stacks`` at ``target``, or None when GDAL fails.

    A band stack gets one mosaic per band in memory, which a separate VRT stacks.
    """
    layers = []
    for band in range(len(stacks[0])):
        options = gdal.BuildVRTOptions(callback=report)
        one = gdal.BuildVRT("", [stack[band] for stack in stacks], options=options)
        if one is None:
            return None
        layers.append(_with_overviews(one))
        report.step += 1
    if len(layers) > 1:
        return gdal.BuildVRT(target, layers, options=gdal.BuildVRTOptions(separate=True))
    if not target:
        return gdal.Open(layers[0])
    Path(target).write_text(layers[0], encoding="utf-8")
    return gdal.Open(target)


def _with_overviews(mosaic: gdal.Dataset) -> str:
    """Return the VRT XML of ``mosaic``, with overview factors when GDAL gave none.

    BuildVRT lists overviews only when all files share the same overview
    factors. A warped file has other factors, so the mosaic would have none.
    """
    xml: str = mosaic.GetMetadata("xml:VRT")[0]
    if mosaic.GetRasterBand(1).GetOverviewCount() > 0:
        return xml
    factors = []
    factor = 2
    while max(mosaic.RasterXSize, mosaic.RasterYSize) / factor >= OVERVIEW_MIN_SIZE:
        factors.append(str(factor))
        factor *= 2
    if not factors:
        return xml
    overviews = f'<OverviewList resampling="nearest">{" ".join(factors)}</OverviewList>'  # i18n: skip - VRT XML
    return xml.replace("</VRTDataset>", f"  {overviews}\n</VRTDataset>")


def _stacks(hrefs: list[str]) -> list[list[str]]:
    """Return the files of each source in ``hrefs``, with the most bands that a source stacks.

    A source with fewer bands cannot join the stack, so it stays out, and the log names it.
    """
    stacks = [mirrors.band_files(href) for href in hrefs]
    width = max(len(stack) for stack in stacks)
    for stack in stacks:
        if len(stack) != width:
            reason = _("it gives {n} band files, and the other sources give {width}").format(
                n=number(len(stack)), width=number(width)
            )
            log(_("The mosaic left out {url}: {reason}").format(url=stack[0], reason=reason))
    return [stack for stack in stacks if len(stack) == width]


def _crs_key(name: str) -> tuple[str, str]:
    """Return a key that names the CRS of the raster ``name``, and its WKT, or empty strings."""
    try:
        dataset = gdal.Open(name)
    except RuntimeError:
        return "", ""
    reference = dataset.GetSpatialRef() if dataset is not None else None
    if reference is None:
        return "", ""
    wkt = reference.ExportToWkt()
    authority = reference.GetAuthorityName(None)
    code = reference.GetAuthorityCode(None)
    return (f"{authority}:{code}" if authority and code else wkt), wkt


def _warped(name: str, wkt: str) -> str:
    """Return the XML of a warped VRT of the raster ``name`` in the CRS ``wkt``, else ``name``."""
    try:
        warped = gdal.Warp("", name, format="VRT", dstSRS=wkt)
    except RuntimeError:
        return name
    return warped.GetMetadata("xml:VRT")[0] if warped is not None else name


def _aligned(stacks: list[list[str]], report: Callable[[float], int]) -> list[list[str]]:
    """Return the GDAL names of ``stacks``, with each file in another CRS than most warped to it.

    BuildVRT leaves out a file in another CRS. A warped VRT, kept as XML in the
    mosaic, reprojects it. ``report`` gets the share of the stacks opened.
    """
    keys: list[tuple[str, str]] = []
    for done, stack in enumerate(stacks):
        if not report(done / len(stacks)):
            return stacks
        keys.append(_crs_key(stack[0]))
    counts = Counter(key for key, _wkt in keys if key)
    report(1.0)
    if len(counts) < 2:
        return stacks
    common = counts.most_common(1)[0][0]
    wkt = next(wkt for key, wkt in keys if key == common)
    return [
        stack if key in (common, "") else [_warped(name, wkt) for name in stack]
        for stack, (key, _wkt) in zip(stacks, keys, strict=True)
    ]


def _skip_reasons(skipped: dict[str, str], by_path: dict[str, str]) -> dict[str, str]:
    """Explain GDAL's reason for each path it left out, and log each one.

    Returns:
        The explained reason by URL.
    """
    reasons = {
        by_path.get(skip, skip): explain_open_error(by_path.get(skip, skip), reason)
        for skip, reason in skipped.items()
    }
    for url, reason in reasons.items():
        log(_("The mosaic left out {url}: {reason}").format(url=url, reason=reason))
    return reasons


def _mosaic_error(files: int, error: str, reasons: dict[str, str]) -> LayerError:
    """Return the error for a mosaic of ``files`` files that GDAL did not write.

    The first file GDAL left out, with its reason, replaces GDAL's own error.
    """
    if reasons:
        url, reason = next(iter(reasons.items()))
        error = _("GDAL could not open {url}: {reason}").format(url=url, reason=reason)
    return LayerError(
        ngettext(
            "GDAL could not build a mosaic of {n} file. {error}",
            "GDAL could not build a mosaic of {n} files. {error}",
            files,
        ).format(n=number(files), error=error)
    )


def clip_geojson(clip: str) -> str:
    """Return the WKT polygon ``clip`` as a GeoJSON FeatureCollection, the cutline GDAL reads.

    Raises:
        RuntimeError: ``clip`` is not WKT.
    """
    shape = ogr.CreateGeometryFromWkt(clip)
    if shape is None:
        raise RuntimeError(_("The clip is not WKT"))
    geometry = json.loads(shape.ExportToJson())
    feature = {"type": "Feature", "properties": {}, "geometry": geometry}  # i18n: skip - GeoJSON
    return json.dumps({"type": "FeatureCollection", "features": [feature]})


def _warp(mosaic: gdal.Dataset, path: Path, clip: str) -> None:
    """Write a warped VRT of ``mosaic`` at ``path`` that ``clip`` cuts and crops.

    GDAL reads the cutline from a GeoJSON file in memory, and keeps the
    polygon in the VRT. A band with no nodata value gets an alpha band, so
    the pixels outside the polygon draw as transparent.
    """
    cutline = f"/vsimem/portolan-clip-{uuid.uuid4().hex}.geojson"
    gdal.FileFromMemBuffer(cutline, clip_geojson(clip))
    # The plain mosaic lives in memory. Its XML text is a dataset name that
    # GDAL opens, so the warped VRT keeps the mosaic inline.
    source = gdal.Open(mosaic.GetMetadata("xml:VRT")[0])
    nodata = source.GetRasterBand(1).GetNoDataValue()
    options = gdal.WarpOptions(
        format="VRT",
        # GeoJSON is in longitude and latitude by its specification, so the
        # cutline needs no CRS of its own. GDAL 3.8 has no cutlineSRS option.
        cutlineDSName=cutline,
        cropToCutline=True,
        dstSRS=source.GetProjection(),
        dstNodata=nodata,
        dstAlpha=nodata is None,
    )
    try:
        warped = gdal.Warp(str(path), source, options=options)
        if warped is None:
            raise RuntimeError(gdal.GetLastErrorMsg() or _("GDAL could not clip the mosaic"))
        warped = None
    finally:
        gdal.Unlink(cutline)


def open_mosaic(path: Path, hrefs: list[str], name: str, clip: str | None = None) -> QgsRasterLayer:
    """Open a VRT that ``write_vrt`` wrote as a layer. Call on the main thread.

    Raises:
        LayerError: QGIS cannot open the VRT.
    """
    layer = QgsRasterLayer(str(path), name, "gdal")
    if not layer.isValid():
        parquet_layer.discard_path(path)
        raise LayerError(
            _("QGIS could not open the mosaic: {error}").format(error=layer.error().summary())
        )
    parquet_layer.hold_path(path, layer)
    layer.setCustomProperty(SOURCES_PROPERTY, "\n".join(hrefs))
    if clip:
        layer.setCustomProperty(CLIP_PROPERTY, clip)
    return layer


def build_mosaic(hrefs: list[str], name: str, clip: str | None = None) -> QgsRasterLayer:
    """Write a VRT over ``hrefs`` to the scratch folder and open it as a layer.

    Raises:
        layers.LayerError: GDAL cannot build the VRT, or QGIS cannot open it.
    """
    return open_mosaic(write_vrt(hrefs, clip=clip), hrefs, name, clip)


def clip_of(layer: object) -> str | None:
    """Return the WKT that clips a mosaic layer, or None when it shows whole files."""
    if not isinstance(layer, QgsRasterLayer):
        return None
    return str(layer.customProperty(CLIP_PROPERTY) or "") or None


def sources(layer: object) -> list[str]:
    """Return the COG URLs a mosaic layer keeps, or nothing for another layer."""
    if not isinstance(layer, QgsRasterLayer):
        return []
    text = str(layer.customProperty(SOURCES_PROPERTY) or "")
    return [line for line in text.splitlines() if line]


def needs_rebuild(layer: object) -> bool:
    """Return whether ``layer`` is a mosaic whose VRT is gone.

    With ``parquet_layer.restore_path`` in place, such a layer reads the
    placeholder VRT. On QGIS 3.34 it keeps the path of the missing VRT and
    opens as unavailable.
    """
    if not sources(layer) or not isinstance(layer, QgsRasterLayer):
        return False
    if layer.providerType() != "gdal":
        return False
    decoded = QgsProviderRegistry.instance().decodeUri("gdal", layer.source()).get("path")
    if not decoded:
        return False
    return parquet_layer.is_lost_copy(Path(decoded))


def reopen(layer: QgsRasterLayer, path: Path) -> None:
    """Point a mosaic layer at a VRT that ``write_vrt`` wrote. Call on the main thread.

    The layer keeps its name, style, metadata, and properties. Raise LayerError when
    QGIS cannot open the VRT.
    """
    # setDataSource puts the empty metadata of the VRT in place of the layer's own.
    metadata = layer.metadata()
    layer.setDataSource(str(path), layer.name(), "gdal")
    layer.setMetadata(metadata)
    if not layer.isValid():
        parquet_layer.discard_path(path)
        raise LayerError(_("QGIS could not open the mosaic {path}").format(path=path))
    parquet_layer.hold_path(path, layer)
    layer.triggerRepaint()


def rebuild(layer: QgsRasterLayer, cancelled: Callable[[], bool] | None = None) -> None:
    """Write the VRT of a saved mosaic again from ``SOURCES_PROPERTY``, and reopen it.

    This blocks on the network. In the window, run ``write_vrt`` in a task
    and then ``reopen``. Raise LayerError when the layer keeps no URLs.
    """
    hrefs = sources(layer)
    if not hrefs:
        raise LayerError(_("{layer} keeps no mosaic sources").format(layer=layer.name()))
    reopen(layer, write_vrt(hrefs, cancelled, clip_of(layer)))


def start_vrt(
    description: str,
    hrefs: list[str],
    clip: str | None,
    on_done: Callable[[Path | None, BaseException | None], None],
) -> QgsTask:
    """Run ``write_vrt`` in a queued background task, and return the task.

    ``on_done`` gets the VRT path or the error on the main thread. Cancel on
    the task stops the write.
    """

    def write(task: QgsTask) -> Path:
        return write_vrt(hrefs, task.isCanceled, clip, lambda done: task.setProgress(done * 100))

    def done(result: object, error: BaseException | None) -> None:
        on_done(result if isinstance(result, Path) else None, error)

    return run_task(description, write, done)
