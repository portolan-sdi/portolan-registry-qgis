"""Open, load, and download a dataset in the calling thread, without a dialog.

The Processing tools run these functions, which build on the same code as the window.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from portolan_registry_qgis.core import download, mirror, parquet_query
from portolan_registry_qgis.core.credits import Dataset, credit_of
from portolan_registry_qgis.core.geoparquet import NO_GEOMETRY
from portolan_registry_qgis.core.hrefs import same_href
from portolan_registry_qgis.core.i18n import _, count, ngettext, number
from portolan_registry_qgis.core.loadable import (
    detail_name,
    first,
    format_name,
    has_item_files,
    is_readable,
    is_table,
    needs_probe,
    parquet_name,
    parquet_to_clip,
    pick_file,
    pick_targets,
    plan_summary,
    preview_name,
    split_plan,
    uses_preview,
    with_kinds,
)
from portolan_registry_qgis.core.manifest import Request
from portolan_registry_qgis.core.parts import holding_collection
from portolan_registry_qgis.core.provenance import asset_files
from portolan_registry_qgis.core.registry import parse_registry
from portolan_registry_qgis.core.scope import Everything, Wanted, clip_wkt
from portolan_registry_qgis.core.stac import (
    as_part,
    collection_href,
    parent_href,
    read_fetched,
    root_href,
    with_schemes,
)
from portolan_registry_qgis.qgis_io import layers as layer_io
from portolan_registry_qgis.qgis_io import mosaic, parquet_layer
from portolan_registry_qgis.qgis_io.clipped import (
    TargetError,
    clipped_target,
    glob_lister,
    record_clipped,
    write_clipped,
)
from portolan_registry_qgis.qgis_io.downloader import (
    DownloadReport,
    download_files,
    record_report,
)
from portolan_registry_qgis.qgis_io.loading import (
    ParquetSource,
    copy_layer,
    file_layer,
    items_table,
    mosaic_layer,
    split_items,
    tile_layers,
)
from portolan_registry_qgis.qgis_io.log import heard_by, log
from portolan_registry_qgis.qgis_io.network import (
    QtExecutor,
    call_in_worker,
    fetch_bytes,
    fetch_document,
    fetch_json,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

    from qgis.core import QgsCoordinateTransformContext, QgsMapLayer

    from portolan_registry_qgis.core.registry import CatalogEntry
    from portolan_registry_qgis.core.scope import Scope
    from portolan_registry_qgis.core.stac import Asset, Document, Loadable
    from portolan_registry_qgis.qgis_io.tileserver import TileServer


# The formats that the items of a collection can give as one layer. None takes the best.
_ITEM_FORMATS = (None, "cog", "parquet")


class BlockingError(Exception):
    """A dataset could not be opened, loaded, or downloaded. The text says why."""


class StoppedError(BlockingError):
    """The user cancelled the run."""


@dataclass(frozen=True)
class Run:
    """What a load or a download reports to: a cancel test, the progress, and two logs."""

    context: QgsCoordinateTransformContext
    watch: parquet_query.Watch
    say: Callable[[str], None]
    warn: Callable[[str], None]

    def cancelled(self) -> bool:
        """Return whether the user cancelled the run."""
        return self.watch.cancelled is not None and self.watch.cancelled()

    def stop_if_cancelled(self) -> None:
        """Raise StoppedError when the user cancelled the run."""
        if self.cancelled():
            raise StoppedError(_("Cancelled"))


@dataclass(frozen=True)
class Area:
    """The area to read, as the scope of the items and as the limits of a GeoParquet read."""

    scope: Scope = field(default_factory=Everything)
    limits: parquet_layer.Limits = field(default_factory=parquet_layer.Limits)


# ---------- open ----------


def _registry_entry(document: Document, registry_url: str) -> CatalogEntry | None:
    """Return the registry's entry of the catalog that holds ``document``, or None."""
    try:
        entries = parse_registry(fetch_json(registry_url), registry_url)
    except (OSError, ValueError) as error:
        log(_("Could not read the Portolan registry: {error}").format(error=error))
        return None
    root = root_href(document)
    return next((entry for entry in entries if same_href(entry.url, root)), None)


def _with_read_kinds(document: Document, cancelled: Callable[[], bool] | None) -> Document:
    """Return ``document`` with the kind of each GeoParquet file that the catalog does not describe."""
    files = needs_probe(document)
    if not files or not parquet_query.duckdb_status()[0]:
        return document
    try:
        con = parquet_query.connection(parquet_layer.extension_directory())
        kinds = parquet_query.parquet_kinds(con, files, cancelled)
    except Exception as error:  # noqa: BLE001 - DuckDB raises its own error types
        # Another format can still load, and a read of these files reports the error again.
        log(_("Could not read which GeoParquet file has geometry: {error}").format(error=error))
        return document
    return with_kinds(document, kinds)


def _shows_without_probe(document: Document) -> bool:
    """Return whether View on map needs no look into the GeoParquet files of ``document``."""
    view = pick_targets(document.loadable(), duckdb_ok=True).view
    if view is None:
        return False
    if view.asset is None:
        # The tiles come from a link of the document.
        return True
    # An overview needs an index of items for its full detail, and the look finds the index.
    return not view.asset.is_overview or mirror.mirror_href(document) is not None


def _with_collection(document: Document) -> Document:
    """Return a sub-catalog as a part of the collection that holds it, or as it is without one."""
    try:
        collection = holding_collection(document, fetch_document)
    except (OSError, ValueError) as error:
        log(_("Could not read {url}: {error}").format(url=parent_href(document), error=error))
        return document
    return as_part(document, collection) if collection is not None else document


def open_dataset(
    href: str,
    registry_url: str,
    cancelled: Callable[[], bool] | None = None,
    *,
    view: bool = False,
) -> Dataset:
    """Read the document at ``href``, its collection, and its credit.

    The registry gives the publisher when the collection names none. With ``view``, a dataset
    that has tiles or a COG skips the slower look into its GeoParquet files. Raise
    BlockingError when the document cannot be read.
    """
    try:
        document = read_fetched(fetch_document(href), href)
    except (OSError, ValueError) as error:
        raise BlockingError(
            _("Could not read {url}: {error}").format(url=href, error=error)
        ) from error
    collection = None
    parent = collection_href(document)
    if parent is not None:
        try:
            collection = read_fetched(fetch_document(parent), parent)
        except (OSError, ValueError) as error:
            log(_("Could not read {url}: {error}").format(url=parent, error=error))
        else:
            document = with_schemes(document, collection.storage)
    elif document.kind == "catalog":
        document = _with_collection(document)
    if not (view and _shows_without_probe(document)):
        document = _with_read_kinds(document, cancelled)
    credit = credit_of(document, collection)
    if not credit.makers:
        credit = credit_of(document, collection, _registry_entry(document, registry_url))
    return Dataset(document, credit)


# ---------- load ----------


@contextmanager
def _duckdb_errors(source: parquet_query.Source, run: Run) -> Iterator[None]:
    """Turn a DuckDB error about ``source``, or a failed local write, into a BlockingError."""
    try:
        yield
    except TargetError as error:
        raise BlockingError(
            _("Could not write the GeoPackage: {error}").format(error=error)
        ) from error
    except Exception as error:
        run.stop_if_cancelled()
        raise BlockingError(
            _("DuckDB could not read {url}: {error}").format(
                url=source, error=parquet_query.read_error(source, error)
            )
        ) from error


def _need_duckdb() -> None:
    ok, version = parquet_query.duckdb_status()
    if not ok:
        raise BlockingError(
            _(
                "GeoParquet needs DuckDB {minimum} or newer in the Python of QGIS. "
                "To install it, run: {command}"
            ).format(
                minimum=".".join(str(part) for part in parquet_query.MINIMUM_DUCKDB),
                command=parquet_query.install_command(upgrade=version is not None),
            )
        )


def _warn_of_whole_file(prepared: parquet_layer.Prepared, name: str, area: Area, run: Run) -> None:
    """Say that the area did not limit ``prepared``, because it has no box in the CRS of the file."""
    has_geometry = prepared.written.geometry_type != NO_GEOMETRY
    notice = parquet_layer.whole_file_notice(area.limits, prepared, name)
    if has_geometry and notice is not None:
        run.warn(notice)


def _load_parquet(dataset: Dataset, read_from: ParquetSource, area: Area, run: Run) -> QgsMapLayer:
    """Copy the features of ``read_from`` in ``area`` with DuckDB, and return their layer."""
    _need_duckdb()
    extension_dir = parquet_layer.extension_directory()
    source = read_from.source
    run.say(_("Reading {name} with DuckDB…").format(name=read_from.name))
    with _duckdb_errors(source, run):
        planned = parquet_layer.plan_uncounted(
            source, run.context, area.limits, extension_dir, run.watch
        )
        prepared = parquet_layer.prepare(planned, extension_dir, run.watch)
    if not prepared.written.features:
        parquet_layer.discard_path(prepared.path)
        raise BlockingError(
            _("No feature intersects the chosen area.")
            if planned.plan.has_geometry and not isinstance(area.scope, Everything)
            else _("{name} is empty.").format(name=read_from.name)
        )
    _warn_of_whole_file(prepared, read_from.name, area, run)
    layer, refused = copy_layer(dataset.credit, read_from, prepared)
    run.say(count("Copied {n} feature.", "Copied {n} features.", prepared.written.features))
    if refused:
        run.warn(
            count(
                "{n} feature has no geometry, because its geometry type does not fit the layer.",
                "{n} features have no geometry, because their geometry type does not fit the layer.",
                refused,
            )
        )
    return layer


def _item_files(
    dataset: Dataset, area: Area, run: Run, *, tables: bool = False
) -> list[mirror.ItemFile]:
    """Return the files of the items of ``dataset`` in ``area``. ``tables`` takes no COG."""
    title = dataset.document.title
    run.say(_("Finding the files of {title} in the area…").format(title=title))
    executor = QtExecutor(download.WALK_WORKERS)
    problems: list[str] = []

    def find() -> list[mirror.ItemFile]:
        wanted = Wanted(area.scope, None, tables)
        with heard_by(problems.append):
            return mosaic.item_files_in(
                dataset.document, wanted, fetch_document, executor, run.watch.cancelled
            )

    try:
        files = call_in_worker(find)
    except Exception as error:
        run.stop_if_cancelled()
        raise BlockingError(
            _("Could not list the files of {title}: {error}").format(title=title, error=error)
        ) from error
    finally:
        executor.shutdown(cancel_futures=True)
    run.stop_if_cancelled()
    if problems and not files:
        raise BlockingError(
            _("Could not list the files of {title}: {error}").format(
                title=title, error=" ".join(problems)
            )
        )
    for problem in problems:
        run.warn(problem)
    return files


def _load_partitions(dataset: Dataset, asset: Asset, area: Area, run: Run) -> QgsMapLayer:
    """Return one table of the GeoParquet files of every item, whatever its date.

    The items stand for the glob of ``asset``, which HTTPS cannot list.
    """
    _need_duckdb()
    tables = _item_files(dataset, area, run, tables=True)
    if not tables:
        raise BlockingError(
            _("No item of {title} in the chosen area has a GeoParquet file.").format(
                title=dataset.document.title
            )
        )
    return _load_parquet(*items_table(dataset, tables, parquet_name(asset)), area, run)


def _load_items(dataset: Dataset, wanted: str | None, area: Area, run: Run) -> QgsMapLayer:
    """Return one layer of the files of the items of ``dataset`` in ``area``.

    COGs become a mosaic, else the GeoParquet files become one table. A stack
    of dates keeps its latest date.
    """
    document = dataset.document
    title = document.title
    if wanted == "parquet":
        _need_duckdb()
    found = _item_files(dataset, area, run, tables=wanted == "parquet")
    period = mirror.latest_period(found)
    if period.dates > 1:
        run.say(
            _(
                "{title} has several dates of the same tiles. The layer shows the latest, {period}."
            ).format(title=title, period=period.label)
        )
    cogs, tables = split_items(list(period.files))
    if wanted == "cog":
        tables = []
    if not cogs and not tables:
        raise BlockingError(_("No file of {title} lies in the chosen area.").format(title=title))
    if not cogs:
        return _load_parquet(*items_table(dataset, tables, title), area, run)
    preview = uses_preview(document, first(document.loadable(), ("cog",)))
    name = detail_name(title, period.label if period.dates > 1 else "") if preview else title
    run.say(count("Opening {n} COG for the mosaic…", "Opening {n} COGs for the mosaic…", len(cogs)))
    clip = clip_wkt(area.scope)
    hrefs = [file.href for file in cogs]
    # The log names each COG that the mosaic leaves out.
    with heard_by(run.warn):
        path = mosaic.write_vrt(hrefs, run.watch.cancelled, clip, run.watch.progress)
    return mosaic_layer(dataset.credit, cogs, path, name, clip)


def _is_part(item: Loadable) -> bool:
    """Return whether ``item`` can hold a part of a dataset, as no table and no overview does."""
    return not is_table(item) and not (item.asset is not None and item.asset.is_overview)


def _warn_of_other_files(document: Document, target: Loadable, run: Run) -> None:
    """Say which file loads when ``document`` has several, such as one file for each state."""
    asset = target.asset
    if not _is_part(target) or (asset is not None and asset.glob is not None):
        return
    files = [item for item in document.loadable() if item.format == target.format]
    files = [item for item in files if _is_part(item)]
    if len(files) > 1:
        name = parquet_name(asset) if asset and target.format == "parquet" else target.title
        run.warn(
            ngettext(
                "{title} has {n} {format} file. The layer holds only {name}.",
                "{title} has {n} {format} files. The layer holds only {name}.",
                len(files),
            ).format(
                title=document.title, n=number(len(files)), format=format_name(target), name=name
            )
        )


def _load_file(
    dataset: Dataset, target: Loadable, area: Area, server: TileServer, run: Run
) -> QgsMapLayer:
    """Return the layer of one file of ``dataset``."""
    asset = target.asset
    if asset is not None and target.format == "parquet":
        document = dataset.document
        if asset.read_url is None and (is_readable(target, document) or has_item_files(document)):
            return _load_partitions(dataset, asset, area, run)
        if asset.read_url is None:
            raise BlockingError(
                _("QGIS cannot list the files of {glob} over HTTPS.").format(glob=asset.glob)
            )
        _warn_of_other_files(document, target, run)
        source = ParquetSource(asset.read_url, parquet_name(asset), asset_files(asset))
        return _load_parquet(dataset, source, area, run)
    _warn_of_other_files(dataset.document, target, run)
    if not isinstance(area.scope, Everything):
        run.warn(
            _("The area of interest does not limit {format}. QGIS reads the file in place.").format(
                format=format_name(target)
            )
        )
    if asset is None or target.format == "pmtiles":
        prepared = call_in_worker(
            lambda: layer_io.prepare_pmtiles(
                dataset.document, [target.href], fetch_bytes, server.service
            )
        )
        (layer,), warnings = tile_layers(server, prepared, dataset, context=run.context)
        for note in warnings:
            run.warn(note)
        return layer
    name = preview_name(dataset.document.title) if asset.is_overview else None
    if asset.format != "csv":
        return file_layer(dataset, asset, name)
    header = call_in_worker(lambda: layer_io.csv_header(asset.href))
    return file_layer(dataset, asset, name, lambda _url: header)


def load(
    dataset: Dataset, wanted: str | None, area: Area, server: TileServer, run: Run
) -> QgsMapLayer:
    """Return ``dataset`` in ``area`` as one layer in the format ``wanted``.

    Without ``wanted``, ``pick_file`` chooses the file. Raise BlockingError
    when the dataset has no such file, and StoppedError after a cancel.
    """
    document = dataset.document
    target = pick_file(document, wanted, duckdb_ok=parquet_query.duckdb_status()[0])
    if target is None and not (wanted in _ITEM_FORMATS and has_item_files(document)):
        found = ", ".join(dict.fromkeys(format_name(item) for item in document.loadable()))
        raise BlockingError(
            _("{title} has no file in this format. It has: {formats}.").format(
                title=document.title, formats=found
            )
            if found
            else _("{title} has no file that QGIS can open.").format(title=document.title)
        )
    try:
        if target is None:
            return _load_items(dataset, wanted, area, run)
        return _load_file(dataset, target, area, server, run)
    except (OSError, ValueError, layer_io.LayerError) as error:
        run.stop_if_cancelled()
        raise BlockingError(str(error)) from error


# ---------- download ----------


def save(dataset: Dataset, folder: Path, area: Area, run: Run) -> DownloadReport:
    """Download everything below ``dataset`` in ``area`` into ``folder``.

    With an area, each GeoParquet file becomes a GeoPackage of its features.
    Raise StoppedError after a cancel. The report holds the files that failed.
    """
    document = dataset.document
    root = root_href(document)
    clip = parquet_to_clip(document, area.scope)
    if clip:
        _need_duckdb()
    run.say(_("Listing everything below {title}…").format(title=document.title))
    executor = QtExecutor(download.WALK_WORKERS)
    try:
        walk = download.Walk(
            cancelled=run.watch.cancelled,
            executor=executor,
            list_glob=glob_lister(clip),
            schemes=document.storage,
        )
        wanted = Wanted(area.scope, None)
        plan = call_in_worker(
            lambda: download.plan(fetch_document, document.href, root, walk, wanted)
        )
    finally:
        executor.shutdown(cancel_futures=True)
    run.stop_if_cancelled()
    if plan.truncated:
        run.warn(_("The listing stopped at its document limit."))
    whole = split_plan(plan, clip)
    run.say(plan_summary(whole, len(clip)))
    request = Request(document.href, root, area.scope, schemes=document.storage)
    report = download_files(folder, whole.files, run.watch)
    record_report(folder, request, report)
    # A document or a glob that nothing could read leaves its files out.
    report.failed[:0] = [*plan.failures, *plan.unlisted]
    run.stop_if_cancelled()
    for asset in clip:
        target = clipped_target(folder, asset, root)
        name = target.relative_to(folder).as_posix()
        try:
            with _duckdb_errors(asset.read_url or asset.href, run):
                written = write_clipped(asset, target, area.limits, run.context, run.watch)
        except StoppedError:
            raise
        except BlockingError as error:
            report.failed.append((name, str(error)))
        else:
            report.downloaded.append(name)
            record_clipped(folder, target, request, asset, written)
            _warn_of_whole_file(written, name, area, run)
    for path, reason in report.failed:
        run.warn(f"{path}: {reason}")
    return report
