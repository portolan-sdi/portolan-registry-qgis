"""Read the map canvas, move it, and add layers to the project.

STAC extents are in WGS84 and the canvas has its own CRS, so each function
here transforms between the two.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any

from qgis.core import Qgis, QgsCoordinateTransform, QgsProject, QgsRasterLayer, QgsRectangle

from portolan_registry_qgis.core.i18n import _
from portolan_registry_qgis.core.loadable import preview_fits
from portolan_registry_qgis.qgis_io import layers as layer_io
from portolan_registry_qgis.qgis_io import mosaic, parquet_layer
from portolan_registry_qgis.qgis_io.crs import wgs84
from portolan_registry_qgis.qgis_io.log import log

if TYPE_CHECKING:
    from portolan_registry_qgis.core.stac import Bbox

# A preview layer keeps the href and the title of its collection, so the
# window can offer full detail when the map zooms past the preview.
PREVIEW_OF = "portolan/preview_of"
PREVIEW_TITLE = "portolan/preview_title"
# The share of the map's width and height below which a dataset is hard to see, about 10 pixels.
SPECK = 0.01


class CanvasError(Exception):
    """The canvas could not transform an extent."""


def canvas_bbox(canvas: Any) -> Bbox | None:
    """Return the extent of ``canvas`` in WGS84, or None when it cannot be transformed."""
    transform = QgsCoordinateTransform(
        canvas.mapSettings().destinationCrs(),
        wgs84(),
        QgsProject.instance(),
    )
    try:
        rect = transform.transformBoundingBox(canvas.extent())
    except Exception:  # noqa: BLE001 - QgsCsException is not importable by name in every QGIS
        return None
    return (rect.xMinimum(), rect.yMinimum(), rect.xMaximum(), rect.yMaximum())


def view_pixel(canvas: Any, crs: Any) -> float | None:
    """Return the width of one screen pixel of ``canvas`` in the units of ``crs``.

    Return None when the canvas has no size or its extent cannot be transformed.
    """
    width = canvas.mapSettings().outputSize().width()
    if width <= 0:
        return None
    transform = QgsCoordinateTransform(
        canvas.mapSettings().destinationCrs(), crs, QgsProject.instance()
    )
    transform.setBallparkTransformsAreAppropriate(True)
    try:
        rect = transform.transformBoundingBox(canvas.extent())
    except Exception:  # noqa: BLE001 - see canvas_bbox
        return None
    if rect.isNull() or not math.isfinite(rect.width()) or rect.width() <= 0:
        return None
    return rect.width() / width


def too_coarse(canvas: Any, pixel: float, crs: Any) -> bool:
    """Return whether a raster pixel ``pixel`` wide in ``crs`` is too coarse for ``canvas``.

    An unknown screen pixel counts as fine, so the preview shows.
    """
    view = view_pixel(canvas, crs)
    return view is not None and not preview_fits(pixel, view)


def mark_preview(layer: Any, href: str, title: str) -> None:
    """Mark ``layer`` as the preview of the collection at ``href`` named ``title``."""
    layer.setCustomProperty(PREVIEW_OF, href)
    layer.setCustomProperty(PREVIEW_TITLE, title)


def coarse_previews(canvas: Any) -> list[QgsRasterLayer]:
    """Return the visible preview layers whose pixels are too coarse for ``canvas``."""
    project = QgsProject.instance()
    root = project.layerTreeRoot()
    found = []
    for layer in project.mapLayers().values():
        if not isinstance(layer, QgsRasterLayer) or not layer.customProperty(PREVIEW_OF):
            continue
        node = root.findLayer(layer.id())
        if node is None or not node.isVisible():
            continue
        if too_coarse(canvas, layer.rasterUnitsPerPixelX(), layer.crs()):
            found.append(layer)
    return found


def zoom_to(canvas: Any, bbox: Bbox) -> None:
    """Show the WGS84 ``bbox`` on ``canvas``.

    Raises:
        CanvasError: The canvas CRS cannot hold the extent.
    """
    transform = QgsCoordinateTransform(
        wgs84(),
        canvas.mapSettings().destinationCrs(),
        QgsProject.instance(),
    )
    try:
        extent = transform.transformBoundingBox(QgsRectangle(*bbox))
    except Exception as error:
        raise CanvasError(str(error)) from error
    canvas.setExtent(extent)
    canvas.refresh()


def _is_speck(extent: QgsRectangle, view: QgsRectangle) -> bool:
    """Return whether ``extent`` is too small to notice in ``view``. One point has a marker."""
    return not extent.isEmpty() and (
        extent.width() < view.width() * SPECK and extent.height() < view.height() * SPECK
    )


def _union(layers: list[Any], view: QgsRectangle, target: Any) -> QgsRectangle | None:
    """Return the extent of ``layers`` in the CRS ``target``.

    Returns None when a person can already see one of the layers in the map ``view``.
    """
    project = QgsProject.instance()
    union = QgsRectangle()
    union.setNull()
    for layer in layers:
        if not layer.isSpatial() or layer.extent().isNull():
            continue
        transform = QgsCoordinateTransform(layer.crs(), target, project)
        try:
            extent = transform.transformBoundingBox(layer.extent())
        except Exception as error:  # noqa: BLE001 - see canvas_bbox
            log(
                _("Could not place {name} on the map: {error}").format(
                    name=layer.name(), error=error
                ),
                Qgis.MessageLevel.Info,
            )
            continue
        if extent.intersects(view) and not _is_speck(extent, view):
            return None
        union.combineExtentWith(extent)
    return union


def add_layers(canvas: Any, layers: list[Any]) -> bool:
    """Add ``layers`` to the project, and move the map when it shows none of them.

    A dataset that is a speck on the map counts as not shown. A table has no extent and does not move the map. Return whether the map moved.
    """
    target = canvas.mapSettings().destinationCrs()
    view = canvas.extent()
    project = QgsProject.instance()
    for layer in layers:
        project.addMapLayer(layer)
    union = _union(layers, view, target)
    if union is None or union.isNull():
        return False
    if union.isEmpty():
        # One point has no size, so the map keeps its scale.
        canvas.setCenter(union.center())
    else:
        canvas.setExtent(union.buffered(max(union.width(), union.height()) * 0.05))
    canvas.refresh()
    return True


def on_map() -> tuple[set[str], list[str]]:
    """Return the file URLs that project layers keep, and the layer sources."""
    urls: set[str] = set()
    sources: list[str] = []
    for layer in QgsProject.instance().mapLayers().values():
        for key in (layer_io.PMTILES_PROPERTY, parquet_layer.SOURCE_PROPERTY):
            value = layer.customProperty(key)
            if value:
                urls.add(str(value))
        urls.update(mosaic.sources(layer))
        sources.append(layer.source())
    return urls, sources
