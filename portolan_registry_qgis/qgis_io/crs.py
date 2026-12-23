"""The CRS of every scope, bbox, and STAC extent: EPSG:4326."""

from __future__ import annotations

from contextlib import suppress
from itertools import pairwise
from math import isfinite
from statistics import median
from typing import NamedTuple

from qgis.core import (
    Qgis,
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsCoordinateTransformContext,
    QgsCsException,
    QgsPointXY,
    QgsProject,
    QgsRectangle,
)

WGS84 = "EPSG:4326"
_WORLD = (-180.0, -90.0, 180.0, 90.0)
# The grid of points that ``_lines`` reads on a map.
_STEPS = 64
_ROWS = 32
# A step this many times the usual one crosses the seam of a map.
_JUMP = 20


def wgs84() -> QgsCoordinateReferenceSystem:
    """Return a new EPSG:4326 CRS.

    A function and not a constant, because a CRS made at import time can
    come before QGIS starts. Such a CRS is not valid.
    """
    return QgsCoordinateReferenceSystem(WGS84)


def crs_of(text: str) -> QgsCoordinateReferenceSystem | None:
    """Return the CRS that an authority code such as ``EPSG:3857``, or a WKT, names.

    Return None when QGIS does not know the CRS.
    """
    crs = QgsCoordinateReferenceSystem(text)
    if not crs.isValid():
        crs = QgsCoordinateReferenceSystem.fromWkt(text)
    return crs if crs.isValid() else None


def transform_of(
    source: QgsCoordinateReferenceSystem,
    target: QgsCoordinateReferenceSystem,
    context: QgsCoordinateTransformContext,
) -> QgsCoordinateTransform:
    """Return the transform from ``source`` to ``target``.

    A CRS that QGIS cached in a thread can lose its definition when the thread ends.
    Its transforms are not valid and leave each point where it is, so make both again.
    """
    transform = QgsCoordinateTransform(source, target, context)
    if transform.isValid() or not (source.isValid() and target.isValid()):
        return transform
    QgsCoordinateReferenceSystem.invalidateCache()
    QgsCoordinateTransform.invalidateCache()
    return QgsCoordinateTransform(_remade(source), _remade(target), context)


def _remade(crs: QgsCoordinateReferenceSystem) -> QgsCoordinateReferenceSystem:
    """Return ``crs`` made again from its code, or ``crs`` itself without one."""
    return crs_of(crs.authid()) or crs


def view_bbox(
    extent: QgsRectangle,
    crs: QgsCoordinateReferenceSystem,
    context: QgsCoordinateTransformContext | None = None,
) -> tuple[float, float, float, float]:
    """Transform a map extent into a box in EPSG:4326, limited to the world.

    An extent that cannot be transformed gives the whole world. ``context``
    defaults to the project's, which only the main thread can read.
    """
    if context is None:
        context = QgsProject.instance().transformContext()
    transform = transform_of(crs, wgs84(), context)
    transform.setBallparkTransformsAreAppropriate(True)
    try:
        rect = transform.transformBoundingBox(extent)
    except QgsCsException:
        return _WORLD
    if rect.isNull() or not rect.isFinite():
        return _WORLD
    return (
        max(rect.xMinimum(), -180.0),
        max(rect.yMinimum(), -90.0),
        min(rect.xMaximum(), 180.0),
        min(rect.yMaximum(), 90.0),
    )


def _lines(
    extent: QgsRectangle, transform: QgsCoordinateTransform
) -> tuple[list[list[QgsPointXY]], list[list[QgsPointXY]]]:
    """Return the places of a grid of points in ``extent``, along its rows and along its columns."""
    grid = [
        [place_of(transform, _at(extent, step / _STEPS, row / _ROWS)) for step in range(_STEPS + 1)]
        for row in range(_ROWS + 1)
    ]
    # A point off the globe has no place.
    rows = [[place for place in row if place is not None] for row in grid]
    columns = [
        [place for place in column if place is not None] for column in zip(*grid, strict=True)
    ]
    return rows, columns


def _at(extent: QgsRectangle, x: float, y: float) -> QgsPointXY:
    """Return the point at the shares ``x`` and ``y`` of the width and height of ``extent``."""
    return QgsPointXY(
        extent.xMinimum() + x * extent.width(), extent.yMinimum() + y * extent.height()
    )


def place_of(transform: QgsCoordinateTransform, point: QgsPointXY) -> QgsPointXY | None:
    """Return ``point`` after ``transform``, or None when it has no place there."""
    with suppress(QgsCsException):
        place = transform.transform(point)
        if isfinite(place.x()) and isfinite(place.y()):
            return place
    return None


class Reach(NamedTuple):
    """How much of the globe a map shows."""

    # The degrees of longitude from west to east. More than 360 for a map that repeats the world.
    span: float
    # Whether the map crosses the 180 degree meridian.
    crosses: bool
    # Whether the map shows space off the globe, past a pole or past the end of a projection.
    edge: bool
    # The degrees of longitude and of latitude that can hide between the grid and an edge.
    hidden: tuple[float, float]


def reach_of(
    extent: QgsRectangle,
    crs: QgsCoordinateReferenceSystem,
    context: QgsCoordinateTransformContext,
) -> Reach:
    """Return how much of the globe ``extent`` shows.

    The span counts each step along the map, so a narrow map across 180 degrees stays narrow.
    """
    transform = transform_of(crs, wgs84(), context)
    transform.setBallparkTransformsAreAppropriate(True)
    rows, columns = _lines(extent, transform)
    # Near a pole, the edges of a map cross more longitudes than its middle.
    middle = rows[_ROWS // 4 : _ROWS * 3 // 4 + 1]
    span = max(sum(abs((step + 180) % 360 - 180) for step in _turns(line)) for line in middle)
    lines = rows + columns
    places = [place for row in rows for place in row]
    past = any(abs(place.x()) > 180 for place in places)
    full = len(places) == (_ROWS + 1) * (_STEPS + 1)
    climbs = [abs(after.y() - before.y()) for line in lines for before, after in pairwise(line)]
    turns = [abs((step + 180) % 360 - 180) for line in lines for step in _turns(line)]
    # Degrees grow fast beside the end of a projection, so one step of the grid is not enough.
    hidden = (3 * max(turns, default=120.0), 3 * max(climbs, default=60.0))
    return Reach(
        span=span,
        crosses=past or any(abs(step) > 180 for line in lines for step in _turns(line)),
        edge=past or not full or any(abs(place.y()) > 90 for place in places),
        hidden=(0.0, 0.0) if full else hidden,
    )


def _turns(line: list[QgsPointXY]) -> list[float]:
    """Return the change of longitude at each step of ``line``."""
    return [after.x() - before.x() for before, after in pairwise(line)]


def visible_poles(
    extent: QgsRectangle,
    crs: QgsCoordinateReferenceSystem,
    context: QgsCoordinateTransformContext,
) -> tuple[bool, bool, bool]:
    """Return whether ``extent`` shows the South Pole, the North Pole, and one of them as a point.

    In a CRS such as EPSG:4326 or Robinson, a pole is a line at the edge of the map.
    """
    transform = transform_of(wgs84(), crs, context)
    transform.setBallparkTransformsAreAppropriate(True)
    shown, point = [], False
    for latitude in (-90, 90):
        places = []
        for longitude in (-90, 0, 90, 180):
            with suppress(QgsCsException):
                places.append(transform.transform(QgsPointXY(longitude, latitude)))
        inside = [place for place in places if extent.contains(place)]
        shown.append(bool(inside))
        near = extent.width() * 1e-5
        point |= len(inside) == 4 and all(inside[0].distance(place) < near for place in inside)
    return shown[0], shown[1], point


def in_degrees(crs: QgsCoordinateReferenceSystem) -> bool:
    """Return whether ``crs`` gives latitude and longitude in degrees, as EPSG:4326 does."""
    return crs.isGeographic() and crs.mapUnits() == Qgis.DistanceUnit.Degrees


def pole_point(
    crs: QgsCoordinateReferenceSystem, latitude: float, context: QgsCoordinateTransformContext
) -> QgsPointXY | None:
    """Return the place of the pole at ``latitude`` in ``crs``, or None when it is no single point."""
    transform = transform_of(wgs84(), crs, context)
    transform.setBallparkTransformsAreAppropriate(True)
    places = [place_of(transform, QgsPointXY(x, latitude)) for x in (-90, 0, 90, 180)]
    first = places[0]
    if first is None or any(place is None or first.distance(place) > 1 for place in places):
        return None
    return first


def shows_seam(
    extent: QgsRectangle,
    crs: QgsCoordinateReferenceSystem,
    file_crs: QgsCoordinateReferenceSystem,
    context: QgsCoordinateTransformContext,
) -> bool:
    """Return whether neighbors in ``extent`` lie far apart in ``file_crs``.

    They do on the two sides of the meridian where a map of the world ends.
    """
    transform = transform_of(crs, file_crs, context)
    transform.setBallparkTransformsAreAppropriate(True)
    rows, columns = _lines(extent, transform)
    # A column of a map in degrees follows a meridian. Mercator stretches its end without a seam.
    lines = rows if crs.isGeographic() else rows + columns
    walks = [[before.distance(after) for before, after in pairwise(line)] for line in lines]
    walks = [steps for steps in walks if steps]
    # The points of a row at a pole differ by rounding only.
    least = 1e-6 * max(map(sum, walks), default=0)
    return any(max(steps) > max(least, _JUMP * median(steps)) for steps in walks)


def splits_at_180(
    crs: QgsCoordinateReferenceSystem, latitude: float, context: QgsCoordinateTransformContext
) -> bool:
    """Return whether the two sides of the 180 degree meridian lie apart in ``crs``."""
    transform = transform_of(wgs84(), crs, context)
    transform.setBallparkTransformsAreAppropriate(True)
    try:
        inner, west, east = (
            transform.transform(QgsPointXY(x, latitude)) for x in (179.98, 179.99, -179.99)
        )
    except QgsCsException:
        return True
    # The sides lie 0.02 degrees apart on the globe, twice the step from ``inner``.
    return not west.distance(east) < 100 * inner.distance(west)
