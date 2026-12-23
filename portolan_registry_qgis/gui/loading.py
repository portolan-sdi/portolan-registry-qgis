"""Add files to the map: vector tiles, single files, GeoParquet copies, and mosaics."""

from __future__ import annotations

import html
from typing import TYPE_CHECKING, Any

from qgis.core import Qgis
from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtWidgets import QMessageBox

from portolan_registry_qgis.core import mirror, parquet_query
from portolan_registry_qgis.core.i18n import _, count, ngettext, number
from portolan_registry_qgis.core.loadable import detail_name, parquet_name, preview_name
from portolan_registry_qgis.core.provenance import asset_files
from portolan_registry_qgis.core.scope import Everything, Wanted, clip_wkt
from portolan_registry_qgis.core.style import archive_urls
from portolan_registry_qgis.gui.tasks import Busy
from portolan_registry_qgis.qgis_io import layers as layer_io
from portolan_registry_qgis.qgis_io import mosaic, parquet_layer
from portolan_registry_qgis.qgis_io.canvas import add_layers, mark_preview, too_coarse
from portolan_registry_qgis.qgis_io.loading import (
    ParquetSource,
    copy_layer,
    file_layer,
    items_dataset,
    items_source,
    mosaic_layer,
    split_items,
    tile_layers,
)
from portolan_registry_qgis.qgis_io.log import log
from portolan_registry_qgis.qgis_io.network import fetch_bytes, fetch_document, run_task

if TYPE_CHECKING:
    from collections.abc import Callable
    from concurrent.futures import Executor
    from pathlib import Path

    from qgis.PyQt.QtWidgets import QWidget

    from portolan_registry_qgis.core.credits import Credit, Dataset
    from portolan_registry_qgis.core.dates import DateRange
    from portolan_registry_qgis.core.scope import Scope
    from portolan_registry_qgis.core.stac import Asset, Document
    from portolan_registry_qgis.gui.tasks import TaskController, Walked
    from portolan_registry_qgis.qgis_io.log import Messages
    from portolan_registry_qgis.qgis_io.tileserver import TileServer

# A GeoParquet load above this many features asks first. A load of any size
# works, but it takes time and disk space.
CONFIRM_FEATURES = 1_000_000
# A mosaic of more than this many files asks first. GDAL opens each file to
# write the VRT.
CONFIRM_FILES = 500
# What a stack-of-dates notice says the plugin did with the latest date.
STACK_LAYER = "layer"
STACK_COMMANDS = "commands"
# What a walk of the items adds: one table of the GeoParquet files, one layer
# of all files, or one layer named as the full detail of a preview.
ITEM_TABLES = "tables"
ITEM_LAYER = "layer"
ITEM_DETAIL = "detail"


def zoomed(message: str, *, moved: bool) -> str:
    """Return ``message``, and the note that the map moved when ``moved`` is True."""
    moved_message = _("The map moved to show it.")
    return f"{message} {moved_message}" if moved else message


def stack_notice(stack: str, title: str, period: mirror.Period) -> str:
    """Return the notice that a layer or the mosaic commands keep the latest date of a stack."""
    if stack == STACK_COMMANDS:
        text = ngettext(
            "{title}: the area has {n} date of the same tiles. The commands use the "
            "latest, {period}. To use another year, set Item dates.",
            "{title}: the area has {n} dates of the same tiles. The commands use the "
            "latest, {period}. To use another year, set Item dates.",
            period.dates,
        )
    else:
        text = ngettext(
            "{title}: the area has {n} date of the same tiles. The layer shows the "
            "latest, {period}. To add another year, set Item dates.",
            "{title}: the area has {n} dates of the same tiles. The layer shows the "
            "latest, {period}. To add another year, set Item dates.",
            period.dates,
        )
    return text.format(n=number(period.dates), title=title, period=period.label)


def duckdb_ready(parent: QWidget) -> bool:
    """Return whether DuckDB can read GeoParquet. If not, say how to install it."""
    ok, version = parquet_query.duckdb_status()
    if not ok:
        _duckdb_help(parent, version)
    return ok


def _duckdb_help(parent: QWidget, version: str | None) -> None:
    minimum = ".".join(str(part) for part in parquet_query.MINIMUM_DUCKDB)
    if version:
        heading = _("DuckDB {version} is too old. GeoParquet needs {minimum} or newer.").format(
            version=html.escape(version), minimum=minimum
        )
    else:
        heading = _("GeoParquet needs DuckDB {minimum} or newer, and it is not installed.").format(
            minimum=minimum
        )
    command = html.escape(parquet_query.install_command(upgrade=version is not None))
    where = (
        _("QGIS runs in a Flatpak, so install DuckDB into your user folder from a terminal:")
        if parquet_query.is_flatpak()
        else _("Install it from a terminal with the Python that QGIS uses:")
    )
    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Icon.Warning)
    box.setWindowTitle(_("Portolan Registry: DuckDB needed"))
    box.setTextFormat(Qt.TextFormat.RichText)
    restart = _("Then restart QGIS.")
    box.setText(f"<p><b>{heading}</b></p><p>{where}</p><pre>{command}</pre><p>{restart}</p>")
    box.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    box.exec()


def _added_rows(planned: parquet_layer.Planned, features: int) -> str:
    if planned.plan.has_geometry:
        return ngettext(
            "Added {n} feature from {name}.", "Added {n} features from {name}.", features
        )
    return ngettext("Added {n} row from {name}.", "Added {n} rows from {name}.", features)


def _no_geometry(prepared: parquet_layer.Prepared, refused: int) -> str:
    # Translators: {geometry_type} is a geometry type, such as Point or Polygon.
    no_geometry = ngettext(
        "{n} of them has no geometry, because its geometry type "
        "does not fit a {geometry_type} layer.",
        "{n} of them have no geometry, because their geometry type "
        "does not fit a {geometry_type} layer.",
        refused,
    )
    return no_geometry.format(n=number(refused), geometry_type=prepared.written.geometry_type)


def _copying(planned: parquet_layer.Planned, name: str) -> str:
    if planned.estimate is None:
        return _("Copying the features of {name} with DuckDB…").format(name=name)
    return ngettext(
        "Copying about {n} feature of {name} with DuckDB…",
        "Copying about {n} features of {name} with DuckDB…",
        planned.estimate,
    ).format(n=number(planned.estimate), name=name)


class Loader:
    """Add the files of a document to the map, and say what happened."""

    def __init__(
        self,
        parent: QWidget,
        iface: Any,
        server: TileServer,
        messages: Messages,
        tasks: TaskController,
    ) -> None:
        self._parent = parent
        self._iface = iface
        self._server = server
        self._messages = messages
        self._tasks = tasks
        # The years that a mosaic or a table of items keeps. The window sets it.
        self.dates: DateRange | None = None
        self._running: set[Any] = set()
        self._released = False

    def release(self) -> None:
        """Stop the tasks that run, and drop their results. Call before the plugin unloads."""
        self._released = True
        for task in list(self._running):
            task.cancel()

    def _run(
        self,
        description: str,
        work: Callable[[Any], object],
        done: Callable[[object, BaseException | None], None],
        *,
        hidden: bool = False,
    ) -> Any:
        """Run ``work`` as ``run_task`` does, and call ``done`` unless ``release`` ran."""

        def ended(result: object, error: BaseException | None) -> None:
            self._running.discard(task)
            if not self._released:
                done(result, error)
            elif isinstance(result, parquet_layer.Prepared):
                parquet_layer.discard_path(result.path)

        task = run_task(description, work, ended, hidden=hidden)
        self._running.add(task)
        return task

    def _add_layers(self, layers: list[Any]) -> bool:
        return add_layers(self._iface.mapCanvas(), layers)

    # ---------- tiles and single files ----------

    def add_tiles(self, dataset: Dataset, urls: list[str], listed: tuple[Asset, ...] = ()) -> None:
        """Add the PMTiles archives ``urls`` of ``dataset``, with its styles.

        ``listed`` holds the assets of the archives that belong to items.
        """
        document = dataset.document
        picked = list(dict.fromkeys(urls))

        def prepare(_task: object) -> layer_io.PreparedTiles:
            return layer_io.prepare_pmtiles(document, picked, fetch_bytes, self._server.service)

        def done(result: object, error: BaseException | None) -> None:
            if not isinstance(result, layer_io.PreparedTiles):
                self._messages.warn(_("Could not add vector tiles: {error}").format(error=error))
                return
            try:
                layers, warnings = tile_layers(self._server, result, dataset, listed)
            except layer_io.LayerError as failure:
                self._messages.warn(str(failure))
                return
            for note in warnings:
                log(note, Qgis.MessageLevel.Warning)
            moved = self._add_layers(layers)
            added = ngettext(
                "Added {n} vector tile layer from {title}.",
                "Added {n} vector tile layers from {title}.",
                len(layers),
            )
            self._messages.info(
                zoomed(added.format(n=number(len(layers)), title=document.title), moved=moved)
            )

        self._run(_("Open vector tiles of {title}").format(title=document.title), prepare, done)

    def add_asset(self, dataset: Dataset, asset: Asset, name: str | None = None) -> None:
        """Add ``asset`` of ``dataset`` whole, read in place, named ``name`` or the asset's label.

        A task reads the header of a CSV first.
        """
        if asset.format != "csv":
            self._add_read_asset(dataset, asset, layer_io.csv_header, name)
            return

        def done(header: object, error: BaseException | None) -> None:
            if not isinstance(header, bytes):
                self._messages.warn(str(error))
                return
            self._add_read_asset(dataset, asset, lambda _url: header, name)

        self._run(
            _("Read {url}").format(url=asset.href),
            lambda _task: layer_io.csv_header(asset.href),
            done,
            hidden=True,
        )

    def _add_read_asset(
        self,
        dataset: Dataset,
        asset: Asset,
        header: Callable[[str], bytes],
        name: str | None = None,
    ) -> None:
        try:
            layer = file_layer(dataset, asset, name, header)
        except layer_io.LayerError as failure:
            self._messages.warn(str(failure))
            return
        self.add_layer(layer)

    def add_preview(self, dataset: Dataset, asset: Asset, *, check: bool) -> bool:
        """Add ``asset``, the preview of ``dataset``, as a layer marked as its preview.

        With ``check``, the method first reads the pixel size of the file. It
        adds nothing and returns False when the pixels are too coarse for the map.
        """
        document = dataset.document
        try:
            layer = file_layer(dataset, asset, preview_name(document.title))
        except layer_io.LayerError as failure:
            self._messages.warn(str(failure))
            return True
        canvas = self._iface.mapCanvas()
        if check and too_coarse(canvas, layer.rasterUnitsPerPixelX(), layer.crs()):
            return False
        mark_preview(layer, document.href, document.title)
        self.add_layer(layer)
        return True

    def add_layer(self, layer: Any) -> None:
        """Add an open ``layer`` to the map, and say so."""
        moved = self._add_layers([layer])
        self._messages.info(zoomed(_("Added {name}.").format(name=layer.name()), moved=moved))

    # ---------- GeoParquet ----------

    def add_parquet(
        self,
        dataset: Dataset,
        asset: Asset,
        scope: Scope,
        limits: parquet_layer.Limits,
    ) -> None:
        """Copy the features of ``asset``, a file of ``dataset``, within ``limits`` to a layer.

        A glob that HTTPS serves reads the GeoParquet files of the items instead.
        Call ``duckdb_ready`` first.
        """
        source = asset.read_url
        name = parquet_name(asset)
        if source is None and dataset.document.children:
            self._add_items(
                dataset, name, Wanted(scope, self.dates, tables=True), limits, ITEM_TABLES
            )
            return
        if source is None:
            self._messages.warn(
                _("QGIS cannot list the files of {glob} over HTTPS.").format(glob=asset.glob)
            )
            return
        read_from = ParquetSource(source, name, asset_files(asset))
        self._add_parquet_source(dataset, read_from, scope, limits)

    def _add_parquet_source(
        self,
        dataset: Dataset,
        read_from: ParquetSource,
        scope: Scope,
        limits: parquet_layer.Limits,
    ) -> None:
        """Copy the features of ``read_from`` within ``limits`` to one layer."""
        source, name = read_from.source, read_from.name
        # The question about a large load then advises to view the vector tiles.
        has_tiles = bool(archive_urls(dataset.document))
        extension_dir = parquet_layer.extension_directory()
        read = parquet_layer.planner(source, limits, extension_dir)
        in_scope = not isinstance(scope, Everything)

        def planned(result: object, error: BaseException | None) -> None:
            # ``task`` is bound below, before the read can end.
            self._tasks.release(task)
            if not isinstance(result, parquet_layer.Planned):
                if parquet_layer.is_interrupt(error):
                    self._messages.info(_("Stopped reading {name}.").format(name=name))
                else:
                    self._messages.warn(
                        _("DuckDB could not read {url}: {error}").format(
                            url=source, error=parquet_query.read_error(source, error)
                        )
                    )
                return
            # A table has no geometry, so the scope does not limit it.
            limited = in_scope and result.plan.has_geometry
            notice = parquet_layer.whole_file_notice(limits, result, name)
            if limited and notice is not None:
                self._messages.warn(notice)
                limited = False
            estimate = result.estimate or 0
            if estimate > CONFIRM_FEATURES and not self._confirm_features(
                name, estimate, in_scope=limited, has_tiles=has_tiles
            ):
                self._messages.info(_("Did not load {name}.").format(name=name))
                return
            self._copy_parquet(dataset.credit, read_from, result, in_scope=limited)

        self._messages.info(_("Reading {name} with DuckDB…").format(name=name))
        task = self._run(_("Read {url} with DuckDB").format(url=source), read, planned)
        self._tasks.follow(task, _("Counting the features of {name}…").format(name=name))

    def _confirm_features(
        self, name: str, estimate: int, *, in_scope: bool, has_tiles: bool
    ) -> bool:
        if in_scope:
            holds = ngettext(
                "{name} holds about {n} feature in the chosen area. DuckDB copies them to a "
                "GeoPackage on disk, which takes time and disk space.",
                "{name} holds about {n} features in the chosen area. DuckDB copies them to a "
                "GeoPackage on disk, which takes time and disk space.",
                estimate,
            )
        else:
            holds = ngettext(
                "{name} holds about {n} feature in the file. DuckDB copies them to a "
                "GeoPackage on disk, which takes time and disk space.",
                "{name} holds about {n} features in the file. DuckDB copies them to a "
                "GeoPackage on disk, which takes time and disk space.",
                estimate,
            )
        paragraphs = [holds.format(name=name, n=number(estimate))]
        if has_tiles:
            paragraphs.append(_("For a quick look, use View on map instead."))
        paragraphs.append(_("Load the features?"))
        answer = QMessageBox.question(self._parent, _("Load GeoParquet"), "\n\n".join(paragraphs))
        return answer == QMessageBox.StandardButton.Yes

    def _copy_parquet(
        self,
        credit: Credit,
        read_from: ParquetSource,
        planned: parquet_layer.Planned,
        *,
        in_scope: bool,
    ) -> None:
        extension_dir = parquet_layer.extension_directory()
        name = read_from.name

        def copy(task: Any) -> parquet_layer.Prepared:
            return parquet_layer.prepare(planned, extension_dir, parquet_layer.task_watch(task))

        def done(result: object, error: BaseException | None) -> None:
            # ``task`` is bound below, before the copy can end.
            self._tasks.release(task)
            if not isinstance(result, parquet_layer.Prepared):
                if parquet_layer.is_interrupt(error):
                    self._messages.info(_("Stopped the copy of {name}.").format(name=name))
                else:
                    self._messages.warn(
                        _("DuckDB could not read {url}: {error}").format(
                            url=planned.url, error=parquet_query.read_error(planned.url, error)
                        )
                    )
                return
            self._show_copy(credit, read_from, planned, result, in_scope=in_scope)

        self._messages.info(_copying(planned, name))
        task = self._run(_("Copy {url} with DuckDB").format(url=planned.url), copy, done)
        self._tasks.follow(task, _("Copying the features of {name}…").format(name=name))

    def _show_copy(
        self,
        credit: Credit,
        read_from: ParquetSource,
        planned: parquet_layer.Planned,
        prepared: parquet_layer.Prepared,
        *,
        in_scope: bool,
    ) -> None:
        """Add the layer of a finished copy, and say how many features it holds."""
        name = read_from.name
        features = prepared.written.features
        if not features:
            parquet_layer.discard_path(prepared.path)
            self._messages.info(
                _("No feature intersects the chosen area.")
                if in_scope
                else _("{name} is empty.").format(name=name)
            )
            return
        try:
            layer, refused = copy_layer(credit, read_from, prepared)
        except OSError as failure:
            self._messages.warn(str(failure))
            return
        moved = self._add_layers([layer])
        notes = [
            zoomed(
                _added_rows(planned, features).format(n=number(features), name=name), moved=moved
            )
        ]
        if refused:
            notes.append(_no_geometry(prepared, refused))
        (self._messages.warn if refused else self._messages.info)(" ".join(notes))

    # ---------- mosaics ----------

    def add_mosaic(
        self,
        dataset: Dataset,
        scope: Scope,
        limits: parquet_layer.Limits,
        *,
        detail: bool = False,
    ) -> None:
        """Add the files of the items of ``dataset`` in ``scope`` as one layer.

        COGs become a VRT. GeoParquet files become one GeoPackage, clipped to
        ``limits``. ``detail`` names the layer as the full detail of a preview.
        """
        kind = ITEM_DETAIL if detail else ITEM_LAYER
        title = dataset.document.title
        self._add_items(dataset, title, Wanted(scope, self.dates), limits, kind)

    def add_detail(
        self,
        dataset: Dataset,
        scope: Scope,
        limits: parquet_layer.Limits,
        dates: DateRange | None,
    ) -> None:
        """Add the full-detail files of the items of ``dataset`` from ``dates`` in ``scope``."""
        title = dataset.document.title
        self._add_items(dataset, title, Wanted(scope, dates), limits, ITEM_DETAIL)

    def _add_items(
        self,
        dataset: Dataset,
        title: str,
        wanted: Wanted,
        limits: parquet_layer.Limits,
        kind: str,
    ) -> None:
        """Add the ``wanted`` files of the items of ``dataset`` as one layer named ``title``.

        ``ITEM_TABLES`` reads only the GeoParquet files, which DuckDB copies as
        one table. ``ITEM_DETAIL`` adds the kept dates and "(full detail)" to the name.
        """
        scope = wanted.scope
        tables_only = kind == ITEM_TABLES

        def found(result: object, error: BaseException | None, *, cancelled: bool) -> None:
            if tables_only and self._found_no_table(result, title, cancelled=cancelled):
                self._tasks.finish(Busy.MOSAIC)
                return
            picked = self._mosaic_files(
                result,
                error,
                title,
                cancelled=cancelled,
                stack=None if tables_only else STACK_LAYER,
            )
            files, label = (None, "") if picked is None else picked
            name = detail_name(title, label) if kind == ITEM_DETAIL else title
            cogs, tables = split_items(files or [])
            if not cogs:
                self._tasks.finish(Busy.MOSAIC)
            if tables and not cogs and duckdb_ready(self._parent):
                credited = items_dataset(dataset, tables)
                self._add_parquet_source(credited, items_source(tables, name), scope, limits)
            if cogs:
                self._build_mosaic(dataset.credit, cogs, name, clip_wkt(scope))

        self._walk_items(dataset.document, title, wanted, found)

    def _walk_items(self, document: Document, title: str, wanted: Wanted, found: Walked) -> None:
        """Find the ``wanted`` files of the items of ``document``, then call ``found``."""

        def find(task: Any, executor: Executor) -> list[mirror.ItemFile]:
            return mosaic.item_files_in(
                document, wanted, fetch_document, executor, cancelled=task.isCanceled
            )

        self._tasks.run_walk(
            Busy.MOSAIC,
            _("List the files of {title}").format(title=title),
            _("Finding the files of {title} in the area…").format(title=title),
            find,
            found,
        )

    def list_item_files(
        self,
        document: Document,
        scope: Scope,
        on_files: Callable[[list[str] | None], None],
        *,
        stack: str | None = None,
        tables: bool = False,
    ) -> None:
        """List the files of the items of ``document`` in ``scope``, then give them to ``on_files``.

        With ``stack``, a stack of dates keeps its latest date, as in ``_mosaic_files``.
        ``tables`` lists the GeoParquet files instead of the COGs. A search that fails or
        stops gives None.
        """
        title = document.title

        def found(result: object, error: BaseException | None, *, cancelled: bool) -> None:
            self._tasks.finish(Busy.MOSAIC)
            if tables and self._found_no_table(result, title, cancelled=cancelled):
                on_files([])
                return
            picked = self._mosaic_files(result, error, title, cancelled=cancelled, stack=stack)
            if picked is None:
                on_files(None)
                return
            on_files([file.href for file in split_items(picked[0])[1 if tables else 0]])

        self._walk_items(document, title, Wanted(scope, self.dates, tables=tables), found)

    def _found_no_table(self, result: object, title: str, *, cancelled: bool) -> bool:
        """Return whether a complete search for GeoParquet files found none, and say so."""
        if cancelled or result != []:
            return False
        self._messages.info(
            _("No item of {title} in the chosen area has a GeoParquet file.").format(title=title)
        )
        return True

    def _mosaic_files(
        self,
        result: object,
        error: BaseException | None,
        title: str,
        *,
        cancelled: bool,
        stack: str | None = None,
    ) -> tuple[list[mirror.ItemFile], str] | None:
        """Return the files of a mosaic search and the label of a kept date, or None.

        None stops the mosaic, and the method says why. With ``stack``, a stack
        of dates keeps its latest date, and a notice says so. A layer asks
        first when it has many files.
        """
        # A cancelled walk returns the partial list it has. Drop it.
        if cancelled:
            self._messages.info(
                _("Stopped the search for the files of {title}.").format(title=title)
            )
            return None
        if not isinstance(result, list):
            self._messages.warn(
                _("Could not list the files of {title}: {error}").format(title=title, error=error)
            )
            return None
        if not result:
            self._messages.info(
                _("No file of {title} lies in the chosen area.").format(title=title)
            )
            return None
        files = list(result)
        label = ""
        if stack is not None:
            period = mirror.latest_period(files)
            files = list(period.files)
            if period.dates > 1:
                label = period.label
                self._messages.info(stack_notice(stack, title, period))
        confirm = stack == STACK_LAYER
        if confirm and len(files) > CONFIRM_FILES and not self._confirm_mosaic(title, len(files)):
            self._messages.info(_("Did not add {title}.").format(title=title))
            return None
        return files, label

    def _confirm_mosaic(self, title: str, files: int) -> bool:
        lie = ngettext(
            "{n} file of {title} lies in the chosen area. GDAL opens each "
            "file to build the mosaic, which takes time.",
            "{n} files of {title} lie in the chosen area. GDAL opens each "
            "file to build the mosaic, which takes time.",
            files,
        )
        paragraphs = [
            lie.format(n=number(files), title=title),
            _("To add fewer files, draw a smaller area."),
            _("Add the mosaic?"),
        ]
        answer = QMessageBox.question(self._parent, _("Add as one layer"), "\n\n".join(paragraphs))
        return answer == QMessageBox.StandardButton.Yes

    def _build_mosaic(
        self, credit: Credit, files: list[mirror.ItemFile], name: str, clip: str | None = None
    ) -> None:
        hrefs = [file.href for file in files]

        def done(result: Path | None, error: BaseException | None) -> None:
            if self._released:
                if result is not None:
                    parquet_layer.discard_path(result)
                return
            self._tasks.hide_progress()
            self._tasks.finish(Busy.MOSAIC)
            if result is None:
                if isinstance(error, mosaic.MosaicCancelledError):
                    self._messages.info(_("Stopped the mosaic of {name}.").format(name=name))
                else:
                    self._messages.warn(
                        _("Could not build the mosaic of {name}: {error}").format(
                            name=name, error=error
                        )
                    )
                return
            try:
                layer = mosaic_layer(credit, files, result, name, clip)
            except layer_io.LayerError as failure:
                self._messages.warn(str(failure))
                return
            moved = self._add_layers([layer])
            added = ngettext(
                "Added {n} file of {name} as one layer.",
                "Added {n} files of {name} as one layer.",
                len(hrefs),
            )
            self._messages.info(zoomed(added.format(n=number(len(hrefs)), name=name), moved=moved))

        description = _("Build a mosaic of {name}").format(name=name)
        self._tasks.follow(
            mosaic.start_vrt(description, hrefs, clip, done),
            count(
                "Opening {n} COG for the mosaic…", "Opening {n} COGs for the mosaic…", len(hrefs)
            ),
        )
