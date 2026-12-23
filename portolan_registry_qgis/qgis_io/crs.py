"""The CRS of every scope, bbox, and STAC extent: EPSG:4326."""

from __future__ import annotations

from qgis.core import (
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsCoordinateTransformContext,
    QgsCsException,
    QgsProject,
    QgsRectangle,
)

WGS84 = "EPSG:4326"
_WORLD = (-180.0, -90.0, 180.0, 90.0)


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
    transform = QgsCoordinateTransform(crs, wgs84(), context)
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
