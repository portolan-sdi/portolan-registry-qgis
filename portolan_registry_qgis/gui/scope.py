"""The scope picker: everything, the map view, a drawn area, or a layer."""

from __future__ import annotations

import contextlib
from typing import Any

from qgis.core import (
    Qgis,
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsCsException,
    QgsFeatureRequest,
    QgsGeometry,
    QgsMapLayer,
    QgsPointXY,
    QgsProject,
    QgsRectangle,
    QgsVectorLayer,
)
from qgis.gui import QgsMapLayerComboBox, QgsMapTool, QgsRubberBand
from qgis.PyQt import sip
from qgis.PyQt.QtCore import Qt, pyqtSignal
from qgis.PyQt.QtGui import QColor
from qgis.PyQt.QtWidgets import QButtonGroup, QCheckBox, QRadioButton, QVBoxLayout, QWidget

from portolan_registry_qgis.core import scope as scopes
from portolan_registry_qgis.core.i18n import N_, _
from portolan_registry_qgis.core.scope import Area, Everything, MapView, Scope
from portolan_registry_qgis.gui.controls import push
from portolan_registry_qgis.qgis_io.crs import WGS84, view_bbox, wgs84
from portolan_registry_qgis.qgis_io.log import LOG_TAG

EVERYTHING = "everything"
MAP_VIEW = "view"
DRAW = "draw"
FROM_LAYER = "layer"
# The labels hold English in N_(). The picker translates them when it is built.
CHOICES = (
    # Translators: A scope choice. Add or download the whole dataset.
    (EVERYTHING, N_("Everything"), N_("Read the whole dataset")),
    (MAP_VIEW, N_("Map view"), N_("Read only the data in the map view. It follows the map.")),
    (DRAW, N_("Draw on the map"), N_("Draw an area. A right click or a double click ends it.")),
    (FROM_LAYER, N_("From a layer"), N_("Read only the data inside the polygons of a layer")),
)
_STROKE = QColor(65, 99, 204)
_FILL = QColor(65, 99, 204, 50)
# Digits after the decimal point in the WKT. Eight digits in degrees is
# about one millimetre.
_PRECISION = 8


class ScopeError(ValueError):
    """The chosen scope is not complete yet, for example no area is drawn."""


def _band(canvas: Any) -> QgsRubberBand:
    band = QgsRubberBand(canvas, Qgis.GeometryType.Polygon)
    band.setStrokeColor(_STROKE)
    band.setFillColor(_FILL)
    band.setWidth(2)
    return band


def _remove_band(canvas: Any, band: QgsRubberBand | None) -> None:
    if band is None:
        return
    band.reset(Qgis.GeometryType.Polygon)
    scene = canvas.scene()
    if scene is not None:
        scene.removeItem(band)


# The vertices added to each edge of a projected polygon before the transform.
_DENSIFY = 8


def area_of(geometry: QgsGeometry, crs: QgsCoordinateReferenceSystem) -> Area:
    """Turn a polygon in ``crs`` into a 2D ``Area`` in EPSG:4326.

    Raises:
        ScopeError: The geometry is empty, is not a polygon, or cannot be transformed.
    """
    if geometry.isNull() or geometry.isEmpty():
        raise ScopeError(_("The area is empty."))
    shape = QgsGeometry(geometry)
    if shape.type() != Qgis.GeometryType.Polygon:
        raise ScopeError(_("The area is not a polygon."))
    if shape.constGet().hasCurvedSegments():
        shape = QgsGeometry(shape.constGet().segmentize())
    projected = not crs.isGeographic()
    if crs.authid() != WGS84:
        source = shape
        shape = _to_wgs84(source, crs)
        if projected and shape.boundingBox().width() > 180:
            # The polygon may cross 180°. Short edges let
            # _split_at_antimeridian find the edge that crosses it.
            shape = _to_wgs84(source.densifyByCount(_DENSIFY), crs)
    flat = shape.get()
    flat.dropZValue()
    flat.dropMValue()
    crossing = _split_at_antimeridian(shape, projected=projected)
    if crossing is not None:
        return crossing
    rect = shape.boundingBox()
    box = (rect.xMinimum(), rect.yMinimum(), rect.xMaximum(), rect.yMaximum())
    return Area(shape.asWkt(_PRECISION), box)


def _to_wgs84(geometry: QgsGeometry, crs: QgsCoordinateReferenceSystem) -> QgsGeometry:
    """Return a copy of ``geometry`` transformed from ``crs`` to EPSG:4326.

    Raises:
        ScopeError: The transform fails.
    """
    shape = QgsGeometry(geometry)
    transform = QgsCoordinateTransform(crs, wgs84(), QgsProject.instance())
    transform.setBallparkTransformsAreAppropriate(True)
    try:
        result = shape.transform(transform)
    except QgsCsException as error:
        raise ScopeError(
            _("Cannot transform the area to {crs}: {error}").format(crs=WGS84, error=error)
        ) from error
    if result != Qgis.GeometryOperationResult.Success:
        raise ScopeError(_("Cannot transform the area to {crs}.").format(crs=WGS84))
    return shape


def _split_at_antimeridian(shape: QgsGeometry, *, projected: bool) -> Area | None:
    """Return the area cut in two at 180°, or None when it does not cross it.

    ``core.scope.crosses_antimeridian`` names the cases. The area becomes a
    MultiPolygon of the two sides, and its box has west > east, as STAC
    writes a box that crosses the antimeridian.
    """
    longitudes = [vertex.x() for vertex in shape.vertices()]
    if not scopes.crosses_antimeridian(longitudes, projected=projected):
        return None
    moved = QgsGeometry(shape)
    for index, vertex in enumerate(shape.vertices()):
        if vertex.x() < 0:
            moved.moveVertex(scopes.eastward(vertex.x()), vertex.y(), index)
    wide = moved.boundingBox()
    box = scopes.split_bbox((wide.xMinimum(), wide.yMinimum(), wide.xMaximum(), wide.yMaximum()))
    if box is None:
        return None
    sides = [_side(moved, side, shift) for side, shift in scopes.ANTIMERIDIAN_SIDES]
    parts = [part for part in sides if not part.isNull() and not part.isEmpty()]
    return Area(QgsGeometry.collectGeometry(parts).asWkt(_PRECISION), box)


def _side(shape: QgsGeometry, box: tuple[float, float, float, float], shift: float) -> QgsGeometry:
    """Return the part of ``shape`` inside ``box``, moved ``shift`` degrees east."""
    part = shape.intersection(QgsGeometry.fromRect(QgsRectangle(*box)))
    if shift:
        part.translate(shift, 0)
    return part


def layer_area(layer: QgsVectorLayer, *, selected_only: bool) -> Area:
    """Join the polygons of a layer into one ``Area`` in EPSG:4326.

    Raises:
        ScopeError: The layer holds no polygon, or the selection is empty.
    """
    request = QgsFeatureRequest().setNoAttributes()
    if selected_only:
        ids = layer.selectedFeatureIds()
        if not ids:
            raise ScopeError(
                _("Select one or more features in {layer}.").format(layer=layer.name())
            )
        request.setFilterFids(ids)
    geometries = [
        feature.geometry()
        for feature in layer.getFeatures(request)
        if feature.hasGeometry() and not feature.geometry().isEmpty()
    ]
    if not geometries:
        raise ScopeError(_("{layer} has no polygon.").format(layer=layer.name()))
    union = QgsGeometry.unaryUnion(geometries)
    if union.isNull() or union.isEmpty():
        raise ScopeError(_("Cannot join the polygons of {layer}.").format(layer=layer.name()))
    if union.type() != Qgis.GeometryType.Polygon:
        union = union.convertToType(Qgis.GeometryType.Polygon, True)
    return area_of(union, layer.crs())


def _feature_signals(layer: QgsVectorLayer) -> tuple[Any, ...]:
    """Return the signals of a change to the layer's features.

    ``dataChanged`` covers a reload or a commit. The others cover the edit
    buffer, which ``getFeatures`` also reads.
    """
    return (layer.dataChanged, layer.featureAdded, layer.featureDeleted, layer.geometryChanged)


def _polygon_filter() -> Any:
    # QGIS 3.34 moved the layer filters to Qgis.LayerFilter. The older enum
    # stays as a fallback for builds that lack it.
    filters = getattr(Qgis, "LayerFilter", None)
    if filters is not None:
        return filters.PolygonLayer
    from qgis.core import QgsMapLayerProxyModel

    return QgsMapLayerProxyModel.Filter.PolygonLayer


class PolygonTool(QgsMapTool):
    """Draw a polygon on the canvas, and send it in the canvas CRS on ``finished``.

    A left click adds a vertex. A right click or a double click finishes.
    Esc cancels. Backspace removes the last vertex.
    """

    finished = pyqtSignal(object)
    cancelled = pyqtSignal()

    def __init__(self, canvas: Any) -> None:
        super().__init__(canvas)
        self._canvas = canvas
        self._band = _band(canvas)
        self._points: list[QgsPointXY] = []
        self._closing = False
        self._done = False
        self.setCursor(Qt.CursorShape.CrossCursor)

    @property
    def points(self) -> list[QgsPointXY]:
        """The vertices drawn so far, in the canvas CRS."""
        return list(self._points)

    def _show(self, hover: QgsPointXY | None = None) -> None:
        self._band.reset(Qgis.GeometryType.Polygon)
        points = [*self._points, hover] if hover is not None else self._points
        for index, point in enumerate(points):
            self._band.addPoint(point, index == len(points) - 1)

    def canvasMoveEvent(self, event: Any) -> None:
        """Show the next edge under the cursor."""
        if self._points and not self._done:
            self._show(QgsPointXY(event.mapPoint()))

    def canvasDoubleClickEvent(self, event: Any) -> None:
        """Finish on the release that follows the double click.

        The first click of the double click already added the vertex.
        """
        if event.button() == Qt.MouseButton.LeftButton:
            self._closing = True

    def canvasReleaseEvent(self, event: Any) -> None:
        """Add a vertex on a left click. Finish on a right click."""
        if self._done:
            return
        if self._closing:
            self._closing = False
            self.finish()
            return
        if event.button() == Qt.MouseButton.LeftButton:
            point = QgsPointXY(event.mapPoint())
            if not self._points or self._points[-1] != point:
                self._points.append(point)
            self._show()
        elif event.button() == Qt.MouseButton.RightButton:
            self.finish()

    def keyPressEvent(self, event: Any) -> None:
        """Cancel on Esc. Remove the last vertex on Backspace."""
        if event.key() == Qt.Key.Key_Escape:
            event.accept()
            self.cancel()
        elif event.key() in (Qt.Key.Key_Backspace, Qt.Key.Key_Delete) and self._points:
            event.accept()
            self._points.pop()
            self._show()
        else:
            event.ignore()

    def finish(self) -> None:
        """Close the polygon and send it, or cancel when it has fewer than three vertices."""
        if self._done:
            return
        if len(self._points) < 3:
            self.cancel()
            return
        self._done = True
        polygon = QgsGeometry.fromPolygonXY([[*self._points, self._points[0]]])
        _remove_band(self._canvas, self._band)
        self.finished.emit(polygon)

    def cancel(self) -> None:
        """Stop drawing and send ``cancelled``."""
        if self._done:
            return
        self._done = True
        _remove_band(self._canvas, self._band)
        self.cancelled.emit()

    def deactivate(self) -> None:
        """Cancel when the user picks another map tool during the drawing.

        The canvas is in the middle of a tool change, so ``replaced`` tells
        the picker not to set a map tool of its own.
        """
        self.replaced = True
        super().deactivate()
        self.cancel()


class ScopePicker(QWidget):
    """Choose which part of a dataset to add or download.

    Call ``clear`` before the picker is deleted, so no rubber band stays on the canvas.
    """

    changed = pyqtSignal()
    # Emits when the user starts or stops drawing an area.
    drawing_changed = pyqtSignal()

    def __init__(self, iface: Any, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._iface = iface
        self._canvas = iface.mapCanvas()
        self.choices: dict[str, QRadioButton] = {}
        self._group = QButtonGroup(self)
        for key, label, tip in CHOICES:
            button = QRadioButton(_(label))
            button.setToolTip(_(tip))
            self._group.addButton(button)
            self.choices[key] = button
        self._current = EVERYTHING
        self.choices[EVERYTHING].setChecked(True)
        self.redraw = push(_("Draw again"), "link", _("Draw a new area on the map"))
        self.layer_combo = QgsMapLayerComboBox()
        self.layer_combo.setFilters(_polygon_filter())
        self.layer_combo.setToolTip(_("The layer whose polygons give the area"))
        self.selected = QCheckBox(_("Selected features only"))
        self.selected.setToolTip(_("Use only the features that are selected in the layer"))
        self._area: Area | None = None
        self._area_band: QgsRubberBand | None = None
        self._tool: PolygonTool | None = None
        self._previous_tool: Any = None
        self._watched: QgsVectorLayer | None = None
        # The union of a layer's polygons reads every feature, so it is
        # kept until the layer, its selection, or its features change.
        self._layer_area: Area | ScopeError | None = None

        self._layer_row = QWidget()
        below = QVBoxLayout(self._layer_row)
        below.setContentsMargins(24, 0, 0, 0)
        below.setSpacing(8)
        below.addWidget(self.layer_combo)
        below.addWidget(self.selected)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        for key, button in self.choices.items():
            layout.addWidget(button)
            button.clicked.connect(lambda _on=False, key=key: self._activated(key))
            if key == DRAW:
                layout.addWidget(self.redraw)
        layout.addWidget(self._layer_row)
        self.redraw.clicked.connect(self._draw)
        self.layer_combo.layerChanged.connect(self._layer_changed)
        model = self.layer_combo.model()
        model.rowsInserted.connect(self._follow_layer)
        model.rowsRemoved.connect(self._follow_layer)
        model.modelReset.connect(self._follow_layer)
        self.selected.toggled.connect(self._layer_input_changed)
        self._canvas.extentsChanged.connect(self._view_changed)
        self._canvas.destinationCrsChanged.connect(self._show_area)
        self._watch(self.layer_combo.currentLayer())
        self._update_rows()

    def choice(self) -> str:
        """Return the key of the current choice, such as ``MAP_VIEW``."""
        return self._current

    def choose(self, key: str) -> None:
        """Select a choice as if the user picked it. ``DRAW`` starts the map tool."""
        if key not in self.choices:
            msg = f"No scope choice {key!r}"  # i18n: skip
            raise ValueError(msg)
        self.choices[key].setChecked(True)
        self._activated(key)

    def scope(self) -> Scope:
        """Return the chosen scope in EPSG:4326.

        Raises:
            ScopeError: The choice is not complete, for example no area is
                drawn, or the layer has no selected feature.
        """
        if self._tool is not None:
            raise ScopeError(_("Finish the area on the map first."))
        if self._current == MAP_VIEW:
            settings = self._canvas.mapSettings()
            return MapView(view_bbox(self._canvas.extent(), settings.destinationCrs()))
        if self._current == DRAW:
            if self._area is None:
                raise ScopeError(_("Draw an area on the map first."))
            return self._area
        if self._current == FROM_LAYER:
            layer = self.layer_combo.currentLayer()
            if not isinstance(layer, QgsVectorLayer):
                raise ScopeError(_("Choose a polygon layer."))
            self._follow_layer()
            if self._layer_area is None:
                try:
                    self._layer_area = layer_area(layer, selected_only=self.selected.isChecked())
                except ScopeError as error:
                    self._layer_area = error
            if isinstance(self._layer_area, ScopeError):
                raise self._layer_area
            return self._layer_area
        return Everything()

    def area_name(self) -> str | None:
        """Return the chosen area as words in a sentence, such as "the map view".

        None for "Everything".
        """
        if self._current == MAP_VIEW:
            # Translators: the area of interest in a sentence, as in "12 items in the map view".
            return _("the map view")
        if self._current == DRAW:
            # Translators: the area of interest in a sentence, as in "12 items in the drawn area".
            return _("the drawn area")
        if self._current == FROM_LAYER:
            layer = self.layer_combo.currentLayer()
            name = layer.name() if layer is not None else ""
            if self.selected.isChecked():
                # Translators: the area of interest in a sentence. {layer} is a layer name.
                return _("the selected features of {layer}").format(layer=name)
            return name
        return None

    def label(self) -> str:
        """Return the chosen area as a short label for a button."""
        if self._tool is not None:
            # Translators: the label of the area while the user draws it on the map.
            return _("Drawing…")
        if self._current == DRAW:
            # Translators: the label of an area that the user drew on the map.
            return _("Drawn")
        if self._current == FROM_LAYER:
            layer = self.layer_combo.currentLayer()
            return layer.name() if layer is not None else _("From a layer")
        return self.choices[self._current].text()

    def problem(self) -> str | None:
        """Return why ``scope`` cannot give a scope now, or None when it can."""
        try:
            self.scope()
        except ScopeError as error:
            return str(error)
        return None

    def drawing(self) -> bool:
        """Return whether the polygon map tool is active."""
        return self._tool is not None

    def clear(self) -> None:
        """Remove the drawn area from the canvas and restore the map tool.

        A picker that waits for a drawn area goes back to "Everything".
        """
        self._stop_drawing()
        had_area = self._area is not None
        self._drop_area()
        if self._current == DRAW:
            self._set_current(EVERYTHING)
            self.changed.emit()
            return
        # A drawing that stopped leaves its own choice marked.
        self._set_current(self._current)
        if had_area:
            self.changed.emit()

    def release(self) -> None:
        """Stop following the canvas, the layer list, and the watched layer.

        Call before the picker is deleted. A picker that lives on would keep
        reading the polygons of a layer whenever the layer changes.
        """
        self.clear()
        model = self.layer_combo.model()
        for signal, slot in (
            (self._canvas.extentsChanged, self._view_changed),
            (self._canvas.destinationCrsChanged, self._show_area),
            (self.layer_combo.layerChanged, self._layer_changed),
            (model.rowsInserted, self._follow_layer),
            (model.rowsRemoved, self._follow_layer),
            (model.modelReset, self._follow_layer),
        ):
            with contextlib.suppress(TypeError, RuntimeError):
                signal.disconnect(slot)
        self._watch(None)

    def _set_current(self, key: str) -> None:
        self._current = key
        self.choices[key].setChecked(True)
        self._update_rows()

    def _update_rows(self) -> None:
        self.redraw.setVisible(self._current == DRAW and self._tool is None)
        self._layer_row.setVisible(self._current == FROM_LAYER)

    def _activated(self, key: str) -> None:
        if key == DRAW:
            self._draw()
            return
        self._stop_drawing()
        self._drop_area()
        if key != self._current:
            self._set_current(key)
            self.changed.emit()

    def _draw(self) -> None:
        self._stop_drawing()
        tool = PolygonTool(self._canvas)
        tool.finished.connect(self._drawn)
        tool.cancelled.connect(self._draw_cancelled)
        self._previous_tool = self._canvas.mapTool()
        self._tool = tool
        self._update_rows()
        self._canvas.setMapTool(tool)
        self.drawing_changed.emit()

    def _end_tool(self) -> None:
        tool, self._tool = self._tool, None
        if tool is None:
            return
        with contextlib.suppress(TypeError, RuntimeError):
            tool.finished.disconnect(self._drawn)
        with contextlib.suppress(TypeError, RuntimeError):
            tool.cancelled.disconnect(self._draw_cancelled)
        if self._canvas.mapTool() is tool and not getattr(tool, "replaced", False):
            # Another plugin can delete its map tool while the user draws.
            previous = self._previous_tool
            if previous is not None and not sip.isdeleted(previous):
                self._canvas.setMapTool(previous)
            else:
                self._canvas.unsetMapTool(tool)
        self._previous_tool = None
        tool.deleteLater()

    def _stop_drawing(self) -> None:
        if self._tool is not None:
            # Disconnect first, so the cancel that follows has no effect.
            tool = self._tool
            self._end_tool()
            tool.cancel()
            self._update_rows()
            self.drawing_changed.emit()
        else:
            self._update_rows()

    def _drawn(self, polygon: QgsGeometry) -> None:
        crs = self._canvas.mapSettings().destinationCrs()
        self._end_tool()
        try:
            area = area_of(polygon, crs)
        except ScopeError as error:
            self._iface.messageBar().pushMessage(LOG_TAG, str(error), Qgis.MessageLevel.Warning, 5)
            self._draw_cancelled()
            return
        self._area = area
        self._show_area()
        self._set_current(DRAW)
        self.changed.emit()

    def _draw_cancelled(self) -> None:
        self._end_tool()
        if self._area is None:
            # Nothing was drawn, so the earlier choice stays.
            fallback = self._current if self._current != DRAW else EVERYTHING
            self._set_current(fallback)
        else:
            self._set_current(DRAW)
        self.drawing_changed.emit()

    def _drop_area(self) -> None:
        self._area = None
        _remove_band(self._canvas, self._area_band)
        self._area_band = None

    def _show_area(self) -> None:
        if self._area is None:
            return
        if self._area_band is None:
            self._area_band = _band(self._canvas)
        self._area_band.setToGeometry(QgsGeometry.fromWkt(self._area.wkt), wgs84())

    def _view_changed(self) -> None:
        if self._current == MAP_VIEW:
            self.changed.emit()

    def _follow_layer(self, *_args: object) -> None:
        """Watch the layer that the layer list shows.

        QGIS 4 picks the first polygon layer of a new project without a
        ``layerChanged`` signal, so the picker checks the list itself.
        """
        layer = self.layer_combo.currentLayer()
        # PyQt can return a new wrapper for the same layer, so compare IDs.
        current = layer.id() if layer is not None else None
        watched = self._watched.id() if self._watched is not None else None
        if current != watched:
            self._watch(layer)

    def _watch(self, layer: QgsMapLayer | None) -> None:
        self._layer_area = None
        if self._watched is not None:
            with contextlib.suppress(TypeError, RuntimeError):
                self._watched.selectionChanged.disconnect(self._selection_changed)
            for signal in _feature_signals(self._watched):
                with contextlib.suppress(TypeError, RuntimeError):
                    signal.disconnect(self._features_changed)
        self._watched = layer if isinstance(layer, QgsVectorLayer) else None
        if self._watched is not None:
            self._watched.selectionChanged.connect(self._selection_changed)
            for signal in _feature_signals(self._watched):
                signal.connect(self._features_changed)

    def _features_changed(self, *_args: object) -> None:
        self._layer_area = None
        self._layer_input_changed()

    def _layer_changed(self, layer: QgsMapLayer | None) -> None:
        self._watch(layer)
        self._layer_input_changed()

    def _layer_input_changed(self, *_args: object) -> None:
        self._layer_area = None
        if self._current == FROM_LAYER:
            self.changed.emit()

    def _selection_changed(self, *_args: object) -> None:
        if self.selected.isChecked():
            self._layer_area = None
        if self._current == FROM_LAYER and self.selected.isChecked():
            self.changed.emit()
