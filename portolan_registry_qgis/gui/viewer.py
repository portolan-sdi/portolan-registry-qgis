"""Choose what suits the map, as View on map does: the tiles, the preview, or full detail."""

from __future__ import annotations

from typing import TYPE_CHECKING

from portolan_registry_qgis.core.i18n import _
from portolan_registry_qgis.core.loadable import preview_in_dates, preview_name, uses_preview
from portolan_registry_qgis.core.scope import Area, MapView, intersects
from portolan_registry_qgis.qgis_io import parquet_layer
from portolan_registry_qgis.qgis_io.canvas import too_coarse
from portolan_registry_qgis.qgis_io.crs import crs_of, view_bbox

if TYPE_CHECKING:
    from qgis.gui import QgisInterface

    from portolan_registry_qgis.core.credits import Dataset
    from portolan_registry_qgis.core.dates import DateRange
    from portolan_registry_qgis.core.scope import Scope
    from portolan_registry_qgis.core.stac import Asset, Bbox, Loadable
    from portolan_registry_qgis.gui.loading import Loader
    from portolan_registry_qgis.gui.tasks import TaskController
    from portolan_registry_qgis.qgis_io.log import Messages


class Viewer:
    """Add a dataset to the map at the detail that the map shows."""

    def __init__(
        self, iface: QgisInterface, loader: Loader, messages: Messages, tasks: TaskController
    ) -> None:
        self._iface = iface
        self._loader = loader
        self._messages = messages
        self._tasks = tasks

    def screen(self) -> MapView:
        """Return the area on screen as a map-view scope."""
        canvas = self._iface.mapCanvas()
        return MapView(view_bbox(canvas.extent(), canvas.mapSettings().destinationCrs()))

    def limits_for(self, scope: Scope) -> parquet_layer.Limits:
        """Return what a GeoParquet read keeps for ``scope``.

        A map view gives the canvas extent in the canvas CRS, which is exact.
        """
        canvas = self._iface.mapCanvas()
        if isinstance(scope, MapView):
            crs = canvas.mapSettings().destinationCrs()
            return parquet_layer.Limits(extent=canvas.extent(), extent_crs=crs)
        if isinstance(scope, Area):
            return parquet_layer.Limits(area=scope.wkt)
        return parquet_layer.Limits()

    def view(
        self, dataset: Dataset, target: Loadable, dates: DateRange | None, extent: Bbox | None
    ) -> None:
        """Add ``target``, the view file of ``dataset``, whose data covers ``extent``."""
        asset = target.asset
        if asset is None or target.format == "pmtiles":
            self._loader.add_tiles(dataset, [target.href])
        elif uses_preview(dataset.document, target):
            self._view_preview(dataset, asset, dates, extent)
        else:
            name = preview_name(dataset.document.title) if asset.is_overview else None
            self._loader.add_asset(dataset, asset, name)

    def _view_preview(
        self, dataset: Dataset, asset: Asset, dates: DateRange | None, extent: Bbox | None
    ) -> None:
        """Add the preview of ``dataset``, or full detail when the preview does not fit.

        The preview does not fit when it is too coarse for the map, or outside the Item
        dates. A map away from the collection gets the preview, which moves the map to it.
        """
        title = dataset.document.title
        in_dates = preview_in_dates(asset, dates)
        if not intersects(extent, self.screen()):
            if not in_dates:
                self._messages.info(
                    _(
                        "The preview of {title} does not cover the chosen dates. Zoom in on "
                        "the data, then use View on map again for full detail."
                    ).format(title=title)
                )
            self._loader.add_preview(dataset, asset, check=False)
            return
        if not in_dates:
            self.add_detail(
                dataset,
                dates,
                _(
                    "The preview of {title} does not cover the chosen dates. "
                    "View on map adds full detail for the area on screen."
                ).format(title=title),
            )
            return
        grid = asset.grid
        crs = crs_of(grid.crs) if grid is not None else None
        canvas = self._iface.mapCanvas()
        coarse = grid is not None and crs is not None and too_coarse(canvas, grid.pixel, crs)
        if coarse or not self._loader.add_preview(dataset, asset, check=crs is None):
            self.add_detail(
                dataset,
                dates,
                _(
                    "The map shows more detail than the preview of {title} holds. "
                    "View on map adds full detail for the area on screen."
                ).format(title=title),
            )

    def add_detail(
        self, dataset: Dataset, dates: DateRange | None, note: str | None = None
    ) -> None:
        """Add the full-detail files of ``dataset`` on screen as one layer, after ``note``."""
        if self._tasks.refuse_when_busy():
            return
        scope = self.screen()
        if note is not None:
            self._messages.info(note)
        self._loader.add_detail(dataset, scope, self.limits_for(scope), dates)
