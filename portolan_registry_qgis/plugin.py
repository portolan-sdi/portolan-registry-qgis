"""The plugin object QGIS loads: menu entry, toolbar button, and panel."""

from __future__ import annotations

import contextlib
from pathlib import Path
from typing import Any

from qgis.core import (
    Qgis,
    QgsApplication,
    QgsPathResolver,
    QgsProject,
    QgsRasterLayer,
    QgsVectorLayer,
    QgsVectorTileLayer,
)
from qgis.PyQt import sip
from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtGui import QIcon
from qgis.PyQt.QtWidgets import QAction

from portolan_registry_qgis.core import parquet_query
from portolan_registry_qgis.core.i18n import _
from portolan_registry_qgis.core.query import QueryError
from portolan_registry_qgis.core.tile_service import ServedTiles
from portolan_registry_qgis.qgis_io import mirror_copy, mosaic, parquet_layer
from portolan_registry_qgis.qgis_io.layers import (
    PMTILES_PROPERTY,
    LayerError,
    apply_bounds,
    tile_source,
    vector_tile_layer,
)
from portolan_registry_qgis.qgis_io.log import LOG_TAG, Messages, log
from portolan_registry_qgis.qgis_io.network import fetch_bytes, run_task
from portolan_registry_qgis.qgis_io.provider import PortolanProvider
from portolan_registry_qgis.qgis_io.settings import browser_base, registry_url, tile_service
from portolan_registry_qgis.qgis_io.tileserver import Archive, TileServer

MENU = "&Portolan Registry"
_ICON = Path(__file__).parent / "icon.svg"  # i18n: skip
# The first QGIS whose QgsPathResolver.setPathPreprocessor binding is safe.
PATH_PREPROCESSOR_VERSION = 33600


def _remove_stale() -> None:
    """Delete the scratch files of earlier sessions."""
    try:
        parquet_layer.remove_stale()
    except OSError as error:
        log(_("Could not clean the scratch folder: {error}").format(error=error))


class PortolanRegistryPlugin:
    """Adds the Portolan Registry panel to QGIS."""

    def __init__(self, iface: Any) -> None:
        self.iface = iface
        self.server = TileServer(tile_service())
        self.action: QAction | None = None
        self.bug_action: QAction | None = None
        self.window: Any = None
        self.provider: PortolanProvider | None = None
        self.adder: Any = None
        self._browser: Any = None
        self._drops: Any = None
        self._preprocessor: str | None = None
        self._warned_save = False
        self.update_action: QAction | None = None
        self.refresh_action: QAction | None = None

    @property
    def preprocessor(self) -> str | None:
        """Return the ID of the path preprocessor the plugin registered, or None."""
        return self._preprocessor

    def initProcessing(self) -> None:
        """Add the Portolan tools to Processing. ``qgis_process`` calls this without ``initGui``."""
        if self.provider is None:
            self.provider = PortolanProvider(self.server)
            QgsApplication.processingRegistry().addProvider(self.provider)
        if self.iface is None:
            # qgis_process never calls unload, so the scratch files go when it quits.
            _remove_stale()
            QgsApplication.instance().aboutToQuit.connect(parquet_layer.discard_session)

    def _add_to_browser(self) -> None:
        """Add the Portolan entry to the Browser panel, and take the drops of its datasets."""
        from portolan_registry_qgis.gui.browser import BrowserProvider, DatasetAdder, DropHandler

        self.adder = DatasetAdder(self.iface, self.server)
        self._browser = BrowserProvider(_ICON, self.adder)
        QgsApplication.dataItemProviderRegistry().addProvider(self._browser)
        self._drops = DropHandler(self.adder)
        self.iface.registerCustomDropHandler(self._drops)
        self.iface.mapCanvas().extentsChanged.connect(self._map_moved)

    def _remove_from_browser(self) -> None:
        if self.adder is None:
            return
        with contextlib.suppress(TypeError):
            self.iface.mapCanvas().extentsChanged.disconnect(self._map_moved)
        self.iface.unregisterCustomDropHandler(self._drops)
        # The registry deletes the provider, and the panel drops its entries.
        QgsApplication.dataItemProviderRegistry().removeProvider(self._browser)
        self.adder.release()
        self.adder = self._browser = self._drops = None

    def _map_moved(self) -> None:
        """Offer full detail of a preview. Once the window exists, it makes the offers."""
        if self.window is None and self.adder is not None:
            self.adder.offer.check()

    def initGui(self) -> None:
        """Create the menu entry and toolbar button. QGIS calls this on load."""
        self.initProcessing()
        self._add_to_browser()
        self.action = QAction(QIcon(str(_ICON)), "Portolan Registry", self.iface.mainWindow())
        self.action.setCheckable(True)
        self.action.setToolTip(_("Browse the Portolan registry"))
        self.action.toggled.connect(self._toggle)
        self.iface.addPluginToWebMenu(MENU, self.action)
        self.iface.addWebToolBarIcon(self.action)
        from portolan_registry_qgis.gui.report import bug_label, open_bug_report

        self.update_action = QAction(_("Check a download for updates…"), self.iface.mainWindow())
        self.update_action.setToolTip(
            _("Compare the files of a download folder with the catalog, and update them")
        )
        self.update_action.triggered.connect(self._check_download)
        self.iface.addPluginToWebMenu(MENU, self.update_action)
        self.bug_action = QAction(bug_label(), self.iface.mainWindow())
        self.bug_action.triggered.connect(open_bug_report)
        self.iface.addPluginToWebMenu(MENU, self.bug_action)
        self.refresh_action = QAction(_("Refresh from source"), self.iface.mainWindow())
        self.refresh_action.setToolTip(_("Copy the features of this layer from its source again"))
        self.refresh_action.triggered.connect(self._refresh)
        self.iface.addCustomActionForLayerType(
            self.refresh_action, "", Qgis.LayerType.Vector, False
        )
        QgsProject.instance().layersAdded.connect(self._reconnect)
        QgsProject.instance().layersAdded.connect(self._offer_refresh)
        self._offer_refresh(list(QgsProject.instance().mapLayers().values()))
        # A GeoParquet layer reads a GeoPackage in the scratch folder. The
        # file goes when the last layer that reads it is removed.
        QgsProject.instance().layersRemoved.connect(self._sweep)
        QgsProject.instance().writeProject.connect(self._note_edits)
        # QGIS 3.34 crashes when Python registers a path preprocessor. Its
        # binding builds the return value without the GIL. QGIS 3.36 fixed
        # the binding. On 3.34, a copy whose file is gone opens as an
        # unavailable layer, and _reconnect restores it.
        if Qgis.versionInt() >= PATH_PREPROCESSOR_VERSION:
            self._preprocessor = QgsPathResolver.setPathPreprocessor(parquet_layer.restore_path)
        _remove_stale()

    def unload(self) -> None:
        """Remove everything initGui added. QGIS calls this on unload."""
        with contextlib.suppress(TypeError):
            QgsProject.instance().layersAdded.disconnect(self._reconnect)
        with contextlib.suppress(TypeError):
            QgsProject.instance().layersAdded.disconnect(self._offer_refresh)
        with contextlib.suppress(TypeError):
            QgsProject.instance().layersRemoved.disconnect(self._sweep)
        with contextlib.suppress(TypeError):
            QgsProject.instance().writeProject.disconnect(self._note_edits)
        if self._preprocessor is not None:
            QgsPathResolver.removePathPreprocessor(self._preprocessor)
            self._preprocessor = None
        if self.window is not None:
            self.window.disconnect_canvas()
            self.window.visibility_changed.disconnect(self._window_visibility)
            self.window.close()
            self.iface.removeDockWidget(self.window)
            self.window.deleteLater()
            self.window = None
        if self.action is not None:
            self.iface.removePluginWebMenu(MENU, self.action)
            self.iface.removeWebToolBarIcon(self.action)
            self.action.deleteLater()
            self.action = None
        if self.bug_action is not None:
            self.iface.removePluginWebMenu(MENU, self.bug_action)
            self.bug_action.deleteLater()
            self.bug_action = None
        if self.update_action is not None:
            self.iface.removePluginWebMenu(MENU, self.update_action)
            self.update_action.deleteLater()
            self.update_action = None
        if self.refresh_action is not None:
            self.iface.removeCustomActionForLayerType(self.refresh_action)
            self.refresh_action.deleteLater()
            self.refresh_action = None
        self._remove_from_browser()
        if self.provider is not None:
            # The registry deletes the provider.
            QgsApplication.processingRegistry().removeProvider(self.provider)
            self.provider = None
        self.server.stop()
        parquet_query.close()
        mirror_copy.clear()
        parquet_layer.close_session()

    @staticmethod
    def _sweep(_layer_ids: list[str]) -> None:
        parquet_layer.sweep()

    def _check_download(self) -> None:
        from portolan_registry_qgis.gui.updates import check_download

        check_download(self.iface)

    def _offer_refresh(self, layers: list[Any]) -> None:
        """Add the refresh to the menu of each layer that copies a GeoParquet file."""
        for layer in layers:
            if self.refresh_action is not None and parquet_layer.is_copy(layer):
                self.iface.addCustomActionForLayer(self.refresh_action, layer)

    def _refresh(self) -> None:
        from portolan_registry_qgis.gui.refresh import refresh_layer

        layer = self.iface.activeLayer()
        if parquet_layer.is_copy(layer):
            refresh_layer(self.iface, layer)

    def _note_edits(self, _document: object) -> None:
        """Mark each layer with edits before QGIS saves it, and say once where the edits are."""
        edited = []
        for layer in QgsProject.instance().mapLayers().values():
            if not parquet_layer.is_copy(layer) or parquet_layer.needs_restore(layer):
                continue
            path = parquet_layer.source_path(layer)
            if path is not None and parquet_layer.is_edited(path):
                layer.setCustomProperty(parquet_layer.EDITED_PROPERTY, True)
                parquet_layer.save_field_names(layer)
                edited.append(layer.name())
        if self._warned_save or not edited:
            return
        self._warned_save = True
        self.iface.messageBar().pushMessage(
            LOG_TAG,
            _(
                "Edits to {names} stay on this computer only. To share them, export the layer."
            ).format(names=", ".join(edited)),
            Qgis.MessageLevel.Warning,
            0,
        )

    def _warn_lost(self, layer: QgsVectorLayer) -> None:
        """Tell the user that the edits of a saved layer are not on this computer."""
        self.iface.messageBar().pushMessage(
            LOG_TAG,
            _("Edits to {name} are on another computer. The layer shows its source file.").format(
                name=layer.name()
            ),
            Qgis.MessageLevel.Warning,
            0,
        )

    def _toggle(self, visible: bool) -> None:  # noqa: FBT001 - the toggled(bool) signal gives the value by position
        if self.window is None:
            self._open_window()
        self.window.setVisible(visible)
        if visible:
            # The panel can share its place with others as a tab.
            self.window.raise_()

    def _open_window(self) -> None:
        """Build the panel and dock it where it was in the last session, else at the right."""
        from portolan_registry_qgis.gui.window import DOCK_WIDTH, RegistryWindow

        self.window = RegistryWindow(self.iface, self.server, registry_url(), browser_base())
        self.window.visibility_changed.connect(self._window_visibility)
        if self.adder is not None:
            self.window.share_offer(self.adder.offer)
        self.iface.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.window)
        main = self.iface.mainWindow()
        if not main.restoreDockWidget(self.window):
            main.resizeDocks([self.window], [DOCK_WIDTH], Qt.Orientation.Horizontal)

    def _window_visibility(self, visible: bool) -> None:  # noqa: FBT001 - the visibility_changed(bool) signal gives the value by position
        if self.action is not None and self.action.isChecked() != visible:
            self.action.setChecked(visible)

    def _reconnect(self, layers: list[Any]) -> None:
        """Reconnect the PMTiles, GeoParquet, and mosaic layers of a saved project.

        The tile server port changes each session. Each layer keeps the source
        URLs it needs to load again in custom properties.
        """
        for layer in layers:
            if parquet_layer.needs_restore(layer):
                self._restore(layer)
            if mosaic.needs_rebuild(layer):
                self._rebuild(layer)
            if not isinstance(layer, QgsVectorTileLayer):
                continue
            url = layer.customProperty(PMTILES_PROPERTY)
            if not url or self.server.serves(layer.source()):
                continue
            self._reopen(layer, str(url))

    def _reopen(self, layer: QgsVectorTileLayer, url: str) -> None:
        def done(result: object, error: BaseException | None) -> None:
            if not isinstance(result, (Archive, ServedTiles)):
                log(_("Could not reopen {url}: {error}").format(url=url, error=error))
                return
            fresh = vector_tile_layer(self.server, result, layer.name())
            layer.setDataSource(fresh.source(), layer.name(), fresh.providerType())
            apply_bounds(layer, result)
            layer.triggerRepaint()

        service = self.server.service
        run_task(
            _("Reopen {url}").format(url=url),
            lambda _task: tile_source(url, fetch_bytes, service),
            done,
        )

    def _restore(self, layer: QgsVectorLayer) -> None:
        from portolan_registry_qgis.gui.refresh import reopen
        from portolan_registry_qgis.gui.sql_prompt import confirm_sql

        if layer.customProperty(parquet_layer.EDITED_PROPERTY):
            self._warn_lost(layer)
        saved = parquet_layer.saved_copy(layer)
        url = saved.url
        if not _duckdb_ready_for(url):
            return
        try:
            query = saved.query()
        except QueryError as error:
            log(_("Could not copy {url} again: {error}").format(url=url, error=error))
            return
        # Custom SQL in a project can read local files, so it runs only after the user agrees.
        if query.sql is not None and not confirm_sql(
            layer.name(), query.sql, self.iface.mainWindow()
        ):
            log(
                _("Kept {name} empty. Its SQL from the project did not run.").format(
                    name=layer.name()
                )
            )
            return
        extension_dir = parquet_layer.extension_directory()

        def copy(task: Any) -> parquet_layer.Prepared:
            return parquet_layer.restore(saved, query, extension_dir, task.isCanceled)

        def done(result: object, error: BaseException | None) -> None:
            if not isinstance(result, parquet_layer.Prepared):
                log(_("Could not copy {url} again: {error}").format(url=url, error=error))
                return
            if sip.isdeleted(layer):
                parquet_layer.discard_path(result.path)
                return
            try:
                reopen(Messages(self.iface), layer, result)
            except OSError as failure:
                log(str(failure))

        run_task(_("Copy {url} again with DuckDB").format(url=url), copy, done)

    def _rebuild(self, layer: QgsRasterLayer) -> None:
        """Write a saved mosaic's VRT again, then point the layer at it.

        GDAL opens each COG to write the VRT, so the write runs in a task.
        """
        hrefs = mosaic.sources(layer)
        clip = mosaic.clip_of(layer)
        name = layer.name()

        def done(path: Path | None, error: BaseException | None) -> None:
            if path is None:
                log(
                    _("Could not build the mosaic {name} again: {error}").format(
                        name=name, error=error
                    )
                )
                return
            if sip.isdeleted(layer):
                parquet_layer.discard_path(path)
                return
            try:
                mosaic.reopen(layer, path)
            except LayerError as failure:
                log(str(failure))

        mosaic.start_vrt(_("Build the mosaic {name} again").format(name=name), hrefs, clip, done)


def _duckdb_ready_for(url: str) -> bool:
    """Return whether DuckDB can copy ``url`` again. If not, log why."""
    ok, version = parquet_query.duckdb_status()
    if ok:
        return True
    if version:
        log(
            # Translators: {version} is the installed DuckDB version, which is too old.
            _("Could not copy {url} again: DuckDB {version}.").format(url=url, version=version)
        )
    else:
        log(_("Could not copy {url} again: DuckDB is not installed.").format(url=url))
    return False
