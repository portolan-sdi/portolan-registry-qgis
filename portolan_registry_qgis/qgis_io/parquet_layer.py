"""Load GeoParquet into QGIS through a GeoPackage that DuckDB writes.

``plan`` and ``prepare`` run off the main thread, and ``build`` on it. Each
session writes into its own scratch folder, which ``sweep`` cleans. A saved
project whose copy is gone opens a placeholder, and ``restore`` copies again.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import tempfile
import threading
import time
import uuid
from collections import Counter
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, TypeGuard

from osgeo import gdal
from qgis.core import (
    Qgis,
    QgsApplication,
    QgsCoordinateReferenceSystem,
    QgsCsException,
    QgsFields,
    QgsGeometry,
    QgsPointXY,
    QgsProject,
    QgsProviderRegistry,
    QgsRasterLayer,
    QgsRectangle,
    QgsVectorFileWriter,
    QgsVectorLayer,
)
from qgis.PyQt import sip
from qgis.PyQt.QtCore import Qt

from portolan_registry_qgis.core import parquet_query
from portolan_registry_qgis.core.geoparquet import LAYER, WHOLE_FILE, Clip
from portolan_registry_qgis.core.i18n import _
from portolan_registry_qgis.core.query import DEFAULT_QUERY, Query, Rows
from portolan_registry_qgis.qgis_io.crs import (
    in_degrees,
    place_of,
    pole_point,
    reach_of,
    shows_seam,
    splits_at_180,
    transform_of,
    view_bbox,
    visible_poles,
    wgs84,
)
from portolan_registry_qgis.qgis_io.filter_expression import parse_filter

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

    from qgis.core import QgsCoordinateTransformContext, QgsMapLayer, QgsTask

    from portolan_registry_qgis.core.geoparquet import ReadPlan
    from portolan_registry_qgis.core.stac import Bbox

SOURCE_PROPERTY = "portolan/parquet_url"
# The columns of the copy. A filter of the layer can use them.
FIELDS_PROPERTY = "portolan/parquet_fields"
# The box of the copy in the file's CRS, as "west,south,east,north", or
# empty for the whole file.
BBOX_PROPERTY = "portolan/parquet_bbox"
# The polygon of the copy in the file's CRS, as WKT, or empty when the copy
# has no polygon.
AREA_PROPERTY = "portolan/parquet_area"
# The QGIS expression that filters the rows of the copy, or empty.
FILTER_PROPERTY = "portolan/parquet_filter"
# The columns the copy keeps, as a JSON list, or empty for every column.
COLUMNS_PROPERTY = "portolan/parquet_columns"
# The custom SELECT that replaced the filter and the columns, or empty.
SQL_PROPERTY = "portolan/parquet_sql"
# A session folder with no file newer than this belongs to a session that
# ended without cleaning up.
STALE_SECONDS = 7 * 24 * 3600
_SESSION_PREFIX = "session-"
_PLACEHOLDER = "placeholder.gpkg"  # i18n: skip - a file name
_PLACEHOLDER_VRT = "placeholder.vrt"  # i18n: skip - a file name
# A raster with one empty pixel. It stands in for a mosaic a saved project lost.
_EMPTY_VRT = (
    '<VRTDataset rasterXSize="1" rasterYSize="1">'  # i18n: skip - VRT XML
    "<SRS>EPSG:4326</SRS><GeoTransform>0, 1, 0, 0, 0, -1</GeoTransform>"
    '<VRTRasterBand dataType="Byte" band="1"><NoDataValue>0</NoDataValue></VRTRasterBand>'
    "</VRTDataset>\n"
)
# The file types the session folders hold: GeoParquet copies, mosaics, and copies of mirrors.
_SUFFIXES = (".gpkg", ".vrt", ".parquet")
# A copy's or a mosaic's path, and the "|layername=..." part of an OGR
# source after it.
_SCRATCH_FILE = re.compile(
    r"portolan_registry/layers/(session-[^/]+)/([0-9a-f]{32}\.(?:gpkg|vrt))(\|.*)?$"
)
# The file with this suffix keeps what a copy held when it was new, from ``_contents``.
_NEW = ".new"  # i18n: skip - a file suffix
# SQLite keeps the first four next to a GeoPackage while a connection is
# open. GDAL writes raster statistics to the fifth.
_SIDECARS = ("", "-wal", "-shm", "-journal", ".aux.xml", _NEW)  # i18n: skip - file suffixes
# Reentrant, because a layer that the garbage collector deletes calls _let_go.
_lock = threading.RLock()
_session: Path | None = None
# True when a saved project had edits in the copy, which stay on that computer.
EDITED_PROPERTY = "portolan/parquet_edited"
# The modification time of each new copy, in 2000. An edit changes it, and so does a layer filter.
# Opening and reading a GeoPackage keeps it.
_UNEDITED = 946_684_800
# A text in single quotes, or a name in double quotes, in SQL.
_QUOTED = re.compile(r"'(?:[^']|'')*'|\"((?:[^\"]|\"\")*)\"")
_SELECT = re.compile(r"\s*(?:SELECT|WITH)\b", re.IGNORECASE)
# A copy has this suffix until it is complete.
_PART = ".part.gpkg"  # i18n: skip - a file suffix
# A map that crosses this many degrees of longitude shows the world.
_WORLD_SPAN = 300.0
# A map this wide can lie outside the area that the CRS of a file covers.
_WIDE_SPAN = 90.0
_pending: set[Path] = set()
# How many open layers read each file. A layer outside the project counts too.
_held: Counter[Path] = Counter()
# The file that each open layer reads, by the address of the layer.
_read_by: dict[int, Path] = {}


@dataclass(frozen=True)
class Limits:
    """The part of a GeoParquet file that ``plan`` reads.

    With no field set, ``plan`` reads the whole file.
    """

    # Keep only features that intersect this rectangle.
    extent: QgsRectangle | None = None
    # The CRS of ``extent``.
    extent_crs: QgsCoordinateReferenceSystem | None = None
    # Keep only features that intersect this Polygon or MultiPolygon WKT in
    # EPSG:4326. It replaces ``extent``.
    area: str | None = None
    # The rows and columns to keep, or the SELECT that replaces them.
    query: Query = DEFAULT_QUERY
    # The href of the one file that ``query`` applies to, for a download of many files.
    queried: str | None = None


@dataclass(frozen=True)
class Planned:
    """A GeoParquet file's read plan, ready to copy."""

    url: parquet_query.Source
    plan: ReadPlan
    crs: QgsCoordinateReferenceSystem
    # The part of the file the copy keeps, in the file's CRS.
    clip: Clip
    estimate: int | None
    query: Query = DEFAULT_QUERY

    @property
    def rows(self) -> Rows:
        """The rows that the copy keeps."""
        return Rows(self.clip, self.query)


@dataclass(frozen=True)
class Prepared:
    """A GeoPackage that holds the features, ready to become a layer."""

    url: parquet_query.Source
    path: Path
    written: parquet_query.Written
    clip: Clip = WHOLE_FILE
    query: Query = DEFAULT_QUERY


def crs_for(plan: ReadPlan) -> QgsCoordinateReferenceSystem:
    """Return the plan's CRS, or WGS84 when the file names none QGIS can read."""
    crs = QgsCoordinateReferenceSystem()
    if plan.crs and crs.createFromUserInput(plan.crs) and crs.isValid():
        return crs
    return wgs84()


def _profile_folder(name: str, *, create: bool = True) -> Path:
    folder = Path(QgsApplication.qgisSettingsDirPath()) / "portolan_registry" / name
    if create:
        folder.mkdir(parents=True, exist_ok=True)
    return folder


def extension_directory() -> str:
    """Return a writable folder for DuckDB extensions in the QGIS profile."""
    return str(_profile_folder("duckdb"))


def scratch_folder(*, create: bool = True) -> Path:
    """Return the folder that holds every session's GeoPackages.

    It is in the QGIS profile, not the system temporary folder, which is
    memory on many Linux systems.
    """
    return _profile_folder("layers", create=create)


def _transformed(
    extent: QgsRectangle,
    extent_crs: QgsCoordinateReferenceSystem,
    file_crs: QgsCoordinateReferenceSystem,
    context: QgsCoordinateTransformContext,
) -> Bbox:
    """Transform ``extent``. Raise QgsCsException when it has no finite box in ``file_crs``."""
    transform = transform_of(extent_crs, file_crs, context)
    rect = transform.transformBoundingBox(extent)
    # A transform that is not valid gives the extent back as it was.
    if not transform.isValid() or not rect.isFinite():
        raise QgsCsException(_("Cannot transform the area into the file CRS"))
    # QGIS cuts a box in EPSG:3857 short of the pole, but places each of its corners.
    for x in (extent.xMinimum(), extent.xMaximum()):
        for y in (extent.yMinimum(), extent.yMaximum()):
            corner = place_of(transform, QgsPointXY(x, y))
            if corner is not None:
                rect.combineExtentWith(corner)
    return _corners(rect)


def _corners(rect: QgsRectangle) -> Bbox:
    return (rect.xMinimum(), rect.yMinimum(), rect.xMaximum(), rect.yMaximum())


def _padded(box: Bbox, x: float, y: float) -> Bbox:
    """Return ``box`` in EPSG:4326 with ``x`` and ``y`` degrees more on each side, on the globe."""
    west, south, east, north = box
    return max(west - x, -180), max(south - y, -90), min(east + x, 180), min(north + y, 90)


def _pole_box(
    extent: QgsRectangle,
    extent_crs: QgsCoordinateReferenceSystem,
    file_crs: QgsCoordinateReferenceSystem,
    context: QgsCoordinateTransformContext,
    shown: tuple[bool, bool] | None,
) -> Bbox | None:
    """Return the box of a map that shows a pole. ``shown`` tells whether it shows the south and the north.

    Return None without ``shown``, when a pole is no single point in ``file_crs``, or at a seam.
    """
    if shown is None:
        return None
    latitudes = [latitude for latitude, seen in zip((-90, 90), shown, strict=True) if seen]
    poles = [pole_point(file_crs, latitude, context) for latitude in latitudes]
    if None in poles or shows_seam(extent, extent_crs, file_crs, context):
        return None
    try:
        rect = QgsRectangle(*_transformed(extent, extent_crs, file_crs, context))
    except QgsCsException:
        return None
    for pole in poles:
        rect.combineExtentWith(pole)
    return _corners(rect)


def file_bbox(
    extent: QgsRectangle | None,
    extent_crs: QgsCoordinateReferenceSystem | None,
    file_crs: QgsCoordinateReferenceSystem,
    context: QgsCoordinateTransformContext,
) -> Bbox | None:
    """Transform the map extent into the file's CRS.

    The box of a map of the world wraps at 180 degrees, or does not exist in the
    file's CRS. Return None, for the whole file, when no other box replaces it.
    """
    if extent is None or extent_crs is None:
        return None
    if not extent_crs.isValid() or extent_crs == file_crs:
        # A project without a CRS shows the file in its own units.
        return _corners(extent)
    if in_degrees(extent_crs):
        # Past 180 degrees or a pole, such a map shows nothing.
        shown = extent.intersect(QgsRectangle(-180, -90, 180, 90))
        extent = extent if shown.isEmpty() else shown
    reach = reach_of(extent, extent_crs, context)
    south, north, pole = visible_poles(extent, extent_crs, context)
    # A map in degrees ends at a pole, so its box holds.
    edge = reach.edge or ((south or north) and not extent_crs.isGeographic())
    world = reach.span > _WORLD_SPAN
    if not file_crs.isGeographic() and edge:
        # The end of a projection can lie anywhere in the CRS of the file.
        shown = None if reach.edge else (south, north)
        return _pole_box(extent, extent_crs, file_crs, context, shown)
    box = view_bbox(extent, extent_crs, context)
    box = _padded(box, *reach.hidden)
    # Every longitude, for the latitudes on the map.
    band = QgsRectangle(-180, -90 if south else box[1], 180, 90 if north else box[3])
    if in_degrees(file_crs) and (world or reach.crosses or pole):
        return _corners(band)
    boxes = [(extent, extent_crs), (QgsRectangle(*box), wgs84())]
    if edge:
        boxes = boxes[1:]
    if world or shows_seam(extent, extent_crs, file_crs, context):
        # Only a seam at 180 degrees lies at the ends of the band.
        at_180 = splits_at_180(file_crs, (box[1] + box[3]) / 2, context)
        boxes = [(band, wgs84())] if at_180 else []
    for rect, crs in boxes:
        with contextlib.suppress(QgsCsException):
            return _transformed(rect, crs, file_crs, context)
    if reach.span > _WIDE_SPAN or len(boxes) < 2 or south or north:
        return None
    raise ValueError(_("Cannot transform the area into the file CRS"))


def whole_file_notice(limits: Limits, read: Planned | Prepared, name: str) -> str | None:
    """Return the notice that the extent of ``limits`` did not clip ``read``, or None.

    An SQL query takes no area, so it needs no notice.
    """
    if limits.extent is None or limits.area is not None or read.clip.bbox is not None:
        return None
    if read.query.sql is not None:
        return None
    text = _("The area of interest does not fit the CRS of {name}, so the load ignores it.")
    return text.format(name=name)


def file_area(
    area: str,
    file_crs: QgsCoordinateReferenceSystem,
    context: QgsCoordinateTransformContext,
) -> Clip:
    """Transform the EPSG:4326 polygon ``area`` into a ``Clip`` in the file's CRS.

    Raises:
        ValueError: ``area`` is not a polygon WKT, or the transform fails.
    """
    geometry = QgsGeometry.fromWkt(area)
    if geometry.isNull() or geometry.type() != Qgis.GeometryType.Polygon:
        raise ValueError(_("Not a Polygon or MultiPolygon: {wkt}").format(wkt=area[:80]))
    transform = transform_of(wgs84(), file_crs, context)
    success = Qgis.GeometryOperationResult.Success
    if not transform.isValid() or geometry.transform(transform) != success:
        crs = file_crs.authid()
        if crs:
            raise ValueError(_("Cannot transform the area into {crs}").format(crs=crs))
        raise ValueError(_("Cannot transform the area into the file CRS"))
    rect = geometry.boundingBox()
    envelope = (rect.xMinimum(), rect.yMinimum(), rect.xMaximum(), rect.yMaximum())
    return Clip(envelope, geometry.asWkt())


def plan(
    url: parquet_query.Source,
    context: QgsCoordinateTransformContext,
    limits: Limits | None = None,
    extension_dir: str | None = None,
    watch: parquet_query.Watch | None = None,
) -> Planned:
    """Read a GeoParquet file's schema and estimate its features. Safe off the main thread.

    ``limits`` None reads the whole file. ``watch`` cancels the queries with
    ``duckdb.InterruptException`` and receives the estimate's progress. Raise
    DuckDBMissingError, GeoParquetError, or ValueError for a bad file or area.
    """
    watch = watch or parquet_query.Watch()
    planned = plan_uncounted(url, context, limits or Limits(), extension_dir, watch)
    con = parquet_query.connection(extension_dir)
    count = parquet_query.estimate(con, url, planned.plan, planned.rows, watch)
    return replace(planned, estimate=count)


def plan_uncounted(
    url: parquet_query.Source,
    context: QgsCoordinateTransformContext,
    limits: Limits,
    extension_dir: str | None,
    watch: parquet_query.Watch,
) -> Planned:
    """Return the ``plan`` of a load that asks no one, without the query that counts features."""
    described = describe(url, extension_dir, watch)
    clip = clip_for(limits, described.crs, context)
    return replace(described, clip=clip, query=limits.query)


def describe(
    url: parquet_query.Source,
    extension_dir: str | None = None,
    watch: parquet_query.Watch | None = None,
) -> Planned:
    """Read a GeoParquet file's columns and CRS, with no clip and no estimate. Safe off the main thread."""
    watch = watch or parquet_query.Watch()
    con = parquet_query.connection(extension_dir)
    read = parquet_query.read_plan(con, url, watch.cancelled)
    return Planned(url, read, crs_for(read), WHOLE_FILE, None)


def describer(
    url: parquet_query.Source, extension_dir: str | None = None
) -> Callable[[QgsTask], Planned]:
    """Return a task function that runs ``describe`` on ``url``."""
    return lambda task: describe(url, extension_dir, task_watch(task))


def clip_for(
    limits: Limits, crs: QgsCoordinateReferenceSystem, context: QgsCoordinateTransformContext
) -> Clip:
    """Return the clip of ``limits`` in the file CRS ``crs``.

    Raises:
        ValueError: The area is not a polygon, or the transform fails.
    """
    if limits.area is None:
        return Clip(file_bbox(limits.extent, limits.extent_crs, crs, context))
    return file_area(limits.area, crs, context)


def previewer(
    planned: Planned, extension_dir: str | None = None
) -> Callable[[QgsTask], parquet_query.Preview]:
    """Return a task function that reads the first rows the copy of ``planned`` keeps."""

    def read(task: QgsTask) -> parquet_query.Preview:
        con = parquet_query.connection(extension_dir)
        return parquet_query.preview(con, planned.url, planned.plan, planned.rows, task_watch(task))

    return read


def _srs(planned: Planned) -> str | None:
    return planned.crs.authid() or planned.plan.crs or None


def script(planned: Planned, path: str) -> str:
    """Return the DuckDB CLI script that writes the copy of ``planned`` to ``path``."""
    return parquet_query.copy_script(planned.url, planned.plan, path, planned.rows, _srs(planned))


def planner(
    url: parquet_query.Source, limits: Limits, extension_dir: str | None = None
) -> Callable[[QgsTask], Planned]:
    """Return a task function that runs ``plan`` on ``url``. Call on the main thread.

    The function reads the project's transform context now, on the main
    thread. The task function stops the queries when the task is cancelled.
    """
    context = QgsProject.instance().transformContext()

    def read(task: QgsTask) -> Planned:
        return plan(url, context, limits, extension_dir, task_watch(task))

    return read


def task_watch(task: QgsTask) -> parquet_query.Watch:
    """Return a ``Watch`` that cancels with ``task`` and shows the query's progress on it."""
    return parquet_query.Watch(task.isCanceled, lambda done: task.setProgress(done * 100))


def is_interrupt(error: BaseException | None) -> bool:
    """Return whether ``error`` is DuckDB's ``InterruptException``.

    A cancelled task stops the running query, and DuckDB then raises that
    error. The test reads the class name, because DuckDB is imported only
    inside functions.
    """
    return type(error).__name__ == "InterruptException"


def prepare(
    planned: Planned,
    extension_dir: str | None = None,
    watch: parquet_query.Watch | None = None,
) -> Prepared:
    """Copy the planned features into a new GeoPackage. Safe off the main thread.

    ``watch`` works as for ``plan``.
    """
    con = parquet_query.connection(extension_dir)
    path = new_path(".gpkg")
    part = path.with_suffix(_PART)
    try:
        target = parquet_query.Target(str(part), planned.clip, _srs(planned), planned.query)
        written = parquet_query.write_gpkg(con, planned.url, planned.plan, target, watch)
        mark_unedited(part)
        part.rename(path)
        contents = _contents(path)
        if contents is not None:
            Path(f"{path}{_NEW}").write_text(contents, encoding="utf-8")
    except BaseException:
        _remove(part)
        discard_path(path)
        raise
    return Prepared(planned.url, path, written, planned.clip, planned.query)


def build(prepared: Prepared, name: str) -> tuple[QgsVectorLayer, int]:
    """Open the GeoPackage as a layer. Call on the main thread.

    Return the layer and the count of features whose geometry type did not
    fit. A file with no geometry opens as a table. Raise OSError on failure.
    """
    # The layer name selects the table. A GeoPackage that holds only an
    # attribute table has no geometry layer for OGR to pick first.
    layer = QgsVectorLayer(f"{prepared.path}|layername={LAYER}", name, "ogr")
    if not layer.isValid():
        discard_path(prepared.path)
        raise OSError(
            _("QGIS could not open {path}: {error}").format(
                path=prepared.path, error=layer.error().summary()
            )
        )
    hold_path(prepared.path, layer)
    saved = copy_of(prepared)
    layer.setCustomProperty(SOURCE_PROPERTY, saved.url)
    layer.setCustomProperty(BBOX_PROPERTY, saved.bbox)
    layer.setCustomProperty(AREA_PROPERTY, saved.area)
    layer.setCustomProperty(FILTER_PROPERTY, saved.filter_text)
    layer.setCustomProperty(COLUMNS_PROPERTY, saved.columns)
    layer.setCustomProperty(SQL_PROPERTY, saved.sql)
    save_field_names(layer)
    return layer, prepared.written.refused


def columns_text(columns: tuple[str, ...] | None) -> str:
    """Return ``columns`` as the text of ``COLUMNS_PROPERTY``."""
    return "" if columns is None else json.dumps(list(columns))


def columns_from_text(text: str) -> tuple[str, ...] | None:
    """Return the columns that ``columns_text`` wrote, or None for every column."""
    value = json.loads(text) if text else None
    if not isinstance(value, list):
        return None
    return tuple(str(name) for name in value)


def placeholder() -> Path:
    """Return an empty GeoPackage that stands in for a file a saved project lost.

    It holds one empty layer with the name every copy uses, so the layer
    source a project saved opens without an error.
    """
    path = scratch_folder() / _PLACEHOLDER
    if not path.exists():
        options = QgsVectorFileWriter.SaveVectorOptions()
        options.driverName = "GPKG"
        options.layerName = LAYER
        writer = QgsVectorFileWriter.create(
            str(path),
            QgsFields(),
            Qgis.WkbType.Unknown,
            wgs84(),
            QgsProject.instance().transformContext(),
            options,
        )
        del writer
    return path


def placeholder_vrt() -> Path:
    """Return a one-pixel empty raster that stands in for a mosaic a saved project lost."""
    path = scratch_folder() / _PLACEHOLDER_VRT
    if not path.exists():
        path.write_text(_EMPTY_VRT, encoding="utf-8")
    return path


def is_placeholder(path: Path) -> bool:
    """Return whether ``path`` is one of the placeholders of ``restore_path``."""
    folder = scratch_folder(create=False)
    return path in {folder / _PLACEHOLDER, folder / _PLACEHOLDER_VRT}


def is_lost_copy(path: Path) -> bool:
    """Return whether ``path`` is a placeholder, or a scratch file that is gone."""
    if is_placeholder(path):
        return True
    return _SCRATCH_FILE.search(path.as_posix()) is not None and not path.exists()


def restore_path(path: str) -> str:
    """Map the path of a copy or a mosaic in a saved project to a file that exists.

    QGIS calls this for every path it reads from a project. The path stays
    when the file exists. Otherwise a placeholder takes its place, and
    ``needs_restore`` or ``mosaic.needs_rebuild`` then reports the layer.
    """
    match = _SCRATCH_FILE.search(path.replace("\\", "/"))
    if match is None:
        return path
    current = scratch_folder(create=False) / match.group(1) / match.group(2)
    suffix = match.group(3) or ""
    if current.exists():
        return f"{current}{suffix}"
    try:
        stand_in = placeholder_vrt() if current.suffix == ".vrt" else placeholder()
    except OSError:
        return path
    return f"{stand_in}{suffix}"


def source_path(layer: QgsVectorLayer) -> Path | None:
    """Return the file that an OGR layer reads."""
    decoded = QgsProviderRegistry.instance().decodeUri("ogr", layer.source()).get("path")
    return Path(decoded) if decoded else None


def is_copy(layer: object) -> TypeGuard[QgsVectorLayer]:
    """Return whether ``layer`` reads a copy of a GeoParquet file."""
    return (
        isinstance(layer, QgsVectorLayer)
        and bool(layer.customProperty(SOURCE_PROPERTY))
        and layer.providerType() == "ogr"
    )


def needs_restore(layer: object) -> TypeGuard[QgsVectorLayer]:
    """Return whether ``layer`` is a copy whose file is gone.

    With ``restore_path`` in place, such a layer reads the placeholder. On
    QGIS 3.34, the plugin cannot register ``restore_path``, so the layer
    keeps the path of the missing copy and opens as unavailable.
    """
    if not is_copy(layer):
        return False
    path = source_path(layer)
    return path is not None and is_lost_copy(path)


def stamp(layer: QgsVectorLayer) -> tuple[Path | None, str | None]:
    """Return the file of ``layer`` and a text that changes with each saved edit."""
    path = source_path(layer)
    return path, _contents(path) if path is not None else None


@dataclass(frozen=True)
class SavedCopy:
    """What a saved project keeps of a copy, as the text of its layer properties.

    The box and the area are in the file's CRS.
    """

    url: str
    bbox: str = ""
    area: str = ""
    filter_text: str = ""
    columns: str = ""
    sql: str = ""

    def query(self) -> Query:
        """Return the saved query. Call on the main thread.

        Raises:
            FilterError: The saved filter is not one the plugin turns into SQL.
        """
        if self.sql:
            return Query(sql=self.sql)
        condition = parse_filter(self.filter_text) if self.filter_text else None
        return Query(self.filter_text, condition, columns_from_text(self.columns))


def restore(
    saved: SavedCopy,
    query: Query = DEFAULT_QUERY,
    extension_dir: str | None = None,
    cancelled: Callable[[], bool] | None = None,
) -> Prepared:
    """Copy a saved layer's features again with ``query``. Safe off the main thread."""
    source = parquet_query.source_from_text(saved.url)
    described = describe(source, extension_dir, parquet_query.Watch(cancelled))
    planned = replace(described, clip=Clip.from_text(saved.bbox, saved.area), query=query)
    return prepare(planned, extension_dir, parquet_query.Watch(cancelled))


def copy_of(prepared: Prepared) -> SavedCopy:
    """Return what ``restore`` needs to write ``prepared`` again."""
    bbox, area = prepared.clip.to_text()
    query = prepared.query
    return SavedCopy(
        parquet_query.source_text(prepared.url),
        bbox,
        area,
        query.filter_text if query.filter else "",
        columns_text(query.columns),
        query.sql or "",
    )


def saved_copy(layer: QgsVectorLayer) -> SavedCopy:
    """Return what ``restore`` needs from a saved layer."""

    def text(name: str) -> str:
        return str(layer.customProperty(name) or "")

    return SavedCopy(
        text(SOURCE_PROPERTY),
        text(BBOX_PROPERTY),
        text(AREA_PROPERTY),
        text(FILTER_PROPERTY),
        text(COLUMNS_PROPERTY),
        text(SQL_PROPERTY),
    )


def reopen(layer: QgsVectorLayer, prepared: Prepared) -> bool:
    """Point ``layer`` at a new copy. Return False when the copy refuses the filter of the layer.

    Raises:
        OSError: QGIS cannot open the new copy. The layer keeps the old one.
    """
    source = f"{prepared.path}|layername={LAYER}"
    old_source, old, subset = layer.source(), source_path(layer), _subset(layer)
    columns = _field_names(layer)
    opens = QgsVectorLayer(source, layer.name(), "ogr").isValid()
    if opens:
        layer.setDataSource(source, layer.name(), "ogr")
    if not opens or not layer.isValid():
        if opens:
            layer.setDataSource(old_source, layer.name(), "ogr")
        discard_path(prepared.path)
        raise OSError(_("QGIS could not open {path}").format(path=prepared.path))
    hold_path(prepared.path, layer)
    layer.removeCustomProperty(EDITED_PROPERTY)
    # GDAL accepts a filter on a column that is gone, and the layer then shows the wrong features.
    accepted = not subset or _accepts(prepared.path, subset, columns)
    layer.removeCustomProperty(FIELDS_PROPERTY)
    save_field_names(layer)
    filtered = layer.setSubsetString(subset if accepted else "") and accepted
    if old is not None and _is_unused(old):
        _remove(old)
    layer.triggerRepaint()
    return filtered


def _subset(layer: QgsVectorLayer) -> str:
    """Return the filter of ``layer``. A layer that QGIS cannot open keeps it in its source."""
    decoded = QgsProviderRegistry.instance().decodeUri("ogr", layer.source())
    return str(layer.subsetString() or decoded.get("subset") or "")


def _field_names(layer: QgsVectorLayer) -> tuple[str, ...]:
    """Return the columns of the copy that ``layer`` reads, or read before QGIS lost it."""
    saved = columns_from_text(str(layer.customProperty(FIELDS_PROPERTY) or "")) or ()
    path = source_path(layer)
    # The provider leaves out each column that a SELECT filter does not return.
    sql = f"SELECT name FROM pragma_table_info('{LAYER}')"  # noqa: S608 # nosec B608 # i18n: skip
    table = _ask(path, sql) if path is not None and path.exists() else None
    return (*saved, *(table or ()))


def save_field_names(layer: QgsVectorLayer) -> None:
    """Add the columns of ``layer`` to its properties, for the check of its filter."""
    names = tuple(dict.fromkeys(_field_names(layer)))
    layer.setCustomProperty(FIELDS_PROPERTY, columns_text(names))


def _accepts(path: Path, subset: str, columns: Iterable[str]) -> bool:
    """Return whether SQLite can run the filter ``subset`` on the copy at ``path``.

    ``columns`` are the columns that the filter could use before.
    """
    known = {name.casefold() for name in columns}

    # SQLite reads an unknown name in double quotes as a text. In brackets, it is an error.
    def bracket(match: re.Match[str]) -> str:
        name = (match[1] or "").replace('""', '"')
        return f"[{name}]" if name.casefold() in known and "]" not in name else match[0]

    checked = _QUOTED.sub(bracket, subset)
    if not _SELECT.match(subset):
        checked = f"SELECT 1 FROM {LAYER} WHERE ({checked}\n)"  # noqa: S608 # nosec B608 # i18n: skip
    # The line end closes a comment at the end of the filter.
    sql = f"SELECT 1 FROM ({checked.rstrip().rstrip(';')}\n) LIMIT 0"  # noqa: S608 # nosec B608 # i18n: skip
    return _ask(path, sql) is not None


def _own_prefix() -> str:
    # The process id tells this QGIS's folders apart from another QGIS's,
    # and keeps them when the plugin reloads and forgets ``_session``.
    return f"{_SESSION_PREFIX}{os.getpid()}-"


def _own_sessions() -> list[Path]:
    folder = scratch_folder(create=False)
    return [path for path in folder.glob(f"{_own_prefix()}*") if path.is_dir()]


def new_path(suffix: str) -> Path:
    """Return a new ``.gpkg``, ``.vrt``, or ``.parquet`` path in this session's scratch folder.

    The sweep keeps the file until ``discard_path`` runs, or until the layer of
    ``hold_path`` is deleted.
    """
    global _session  # noqa: PLW0603 - one scratch folder per QGIS session
    if suffix not in _SUFFIXES:
        # A programming error. The callers pass a suffix from _SUFFIXES.
        msg = f"The scratch folder holds no {suffix} files"  # i18n: skip
        raise ValueError(msg)
    with _lock:
        if _session is None or not _session.is_dir():
            _session = Path(tempfile.mkdtemp(prefix=_own_prefix(), dir=scratch_folder()))
        path = _session / f"{uuid.uuid4().hex}{suffix}"
        _pending.add(path)
        return path


def hold_path(path: Path, layer: QgsMapLayer) -> None:
    """Let the sweep delete ``path`` once ``layer`` is deleted. Call after ``layer`` opens it.

    The layer keeps the file in a project and outside one, such as the
    result of a Processing tool in a script.
    """
    address = sip.unwrapinstance(layer)
    with _lock:
        _pending.discard(path)
        _held[path] += 1
        old = _read_by.get(address)
        _read_by[address] = path
    if old is not None:
        _let_go(old)
        return
    # A direct connection runs in the thread that deletes the layer, before the next sweep.
    layer.willBeDeleted.connect(lambda: _forget(address), Qt.ConnectionType.DirectConnection)


def _forget(address: int) -> None:
    with _lock:
        path = _read_by.pop(address, None)
    if path is not None:
        _let_go(path)


def mark_unedited(path: Path) -> None:
    """Give a new copy the time that ``is_edited`` looks for."""
    os.utime(path, (_UNEDITED, _UNEDITED))


def is_edited(path: Path) -> bool:
    """Return whether a copy may hold edits. A layer filter is no edit."""
    if path.suffix != ".gpkg" or path.name == _PLACEHOLDER or path.name.endswith(_PART):
        return False
    try:
        if int(path.stat().st_mtime) == _UNEDITED:
            return False
    except OSError:
        return False
    try:
        return _contents(path) != Path(f"{path}{_NEW}").read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return True


def _contents(path: Path) -> str | None:
    """Return the time of the last change to the rows of a GeoPackage, and its table definitions.

    The time of the file does not show each edit. SQLite writes some of them to a second file.
    """
    rows = _ask(
        path,
        "SELECT (SELECT group_concat(last_change) FROM gpkg_contents)"  # i18n: skip
        " || (SELECT group_concat(sql) FROM sqlite_master)",  # i18n: skip
    )
    return rows[0] if rows else None


def _ask(path: Path, sql: str) -> list[str] | None:
    """Return the first column of ``sql`` on the GeoPackage at ``path``, or None when it fails."""
    gdal.PushErrorHandler("CPLQuietErrorHandler")
    try:
        # QGIS and GDAL share one SQLite library, so this does not release the locks of a layer.
        source = gdal.OpenEx(str(path), gdal.OF_VECTOR | gdal.OF_READONLY, ["GPKG"])
        rows = source.ExecuteSQL(sql) if source is not None else None
        if rows is None:
            return None
        found = [str(row.GetField(0)) for row in rows]
        source.ReleaseResultSet(rows)
    except RuntimeError:
        return None
    finally:
        gdal.PopErrorHandler()
    return found


def _let_go(path: Path) -> None:
    with _lock:
        _held[path] -= 1
        if _held[path] <= 0:
            del _held[path]


def _remove(path: Path) -> None:
    """Delete a scratch file and its sidecars.

    Windows refuses to delete a file that is still open. The next sweep, or
    ``remove_stale`` in a later session, deletes it then.
    """
    for suffix in _SIDECARS:
        if suffix == _NEW and path.exists():
            # The next sweep needs it to see that the copy has no edits.
            continue
        with contextlib.suppress(OSError):
            Path(f"{path}{suffix}").unlink(missing_ok=True)


def discard_path(path: Path) -> None:
    """Delete a scratch file that no layer reads."""
    with _lock:
        _pending.discard(path)
    _remove(path)


def _in_use(project: QgsProject) -> set[Path]:
    paths = set()
    for layer in project.mapLayers().values():
        if isinstance(layer, QgsVectorLayer) and layer.providerType() == "ogr":
            path = source_path(layer)
        elif isinstance(layer, QgsRasterLayer) and layer.providerType() == "gdal":
            decoded = QgsProviderRegistry.instance().decodeUri("gdal", layer.source()).get("path")
            path = Path(decoded) if decoded else None
        else:
            continue
        if path is not None:
            paths.add(path)
    return paths


def _is_unused(path: Path) -> bool:
    """Return whether ``path`` is a scratch copy that no layer reads any more."""
    with _lock:
        held = path in _held or path in _pending
    scratch = _SCRATCH_FILE.search(path.as_posix()) is not None
    return scratch and not held and path not in _in_use(QgsProject.instance())


def sweep(project: QgsProject | None = None) -> None:
    """Delete this QGIS's GeoPackages and mosaics that no layer reads, except copies with edits.

    A copy that the user made of a layer in ``project`` reads the same file, so
    the file stays until the last layer that reads it is gone. The sweep also covers the folders
    of earlier plugin loads in this QGIS.
    """
    with _lock:
        keep = _pending | set(_held)
    keep |= _in_use(project or QgsProject.instance())
    for session in _own_sessions():
        for suffix in _SUFFIXES:
            for path in session.glob(f"*{suffix}"):
                complete = path.with_name(path.name.replace(_PART, ".gpkg"))
                if complete not in keep and not is_edited(path):
                    _remove(path)


def close_session(project: QgsProject | None = None) -> None:
    """Sweep, then delete this QGIS's empty session folders. Call on unload."""
    global _session  # noqa: PLW0603 - see new_path
    sweep(project)
    with _lock:
        _session = None
        _pending.clear()
    for session in _own_sessions():
        with contextlib.suppress(OSError):
            session.rmdir()


def discard_session() -> None:
    """Delete this session's folder with its files. Call when a process without a window quits.

    QGIS has deleted the project by then, so the function uses no QGIS object.
    """
    if _session is not None:
        _remove_session(_session)


def _remove_session(session: Path) -> None:
    """Delete a session folder, but keep it with each copy that holds edits."""
    if not any(is_edited(path) for path in session.glob("*.gpkg")):
        shutil.rmtree(session, ignore_errors=True)
        return
    for suffix in _SUFFIXES:
        for path in session.glob(f"*{suffix}"):
            if not is_edited(path):
                _remove(path)


def _newest(folder: Path) -> float:
    # A new copy has the time of _UNEDITED, but its creation changes the time of the folder.
    times = [folder.stat().st_mtime]
    for entry in folder.iterdir():
        with contextlib.suppress(OSError):
            times.append(entry.stat().st_mtime)
    return max(times)


def remove_stale(now: float | None = None) -> None:
    """Delete the session folders of earlier sessions that ended without cleaning up.

    Another QGIS that runs at the same time keeps its folder, because its
    files are newer than ``STALE_SECONDS``. A file that another QGIS deletes
    during the scan, or a folder the plugin cannot read, is skipped.
    """
    cutoff = (now if now is not None else time.time()) - STALE_SECONDS
    folder = scratch_folder(create=False)
    if not folder.is_dir():
        return
    for session in folder.glob(f"{_SESSION_PREFIX}*"):
        if session.name.startswith(_own_prefix()):
            continue
        try:
            stale = session.is_dir() and _newest(session) < cutoff
        except OSError:
            continue
        if stale:
            _remove_session(session)
