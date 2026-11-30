"""Read the registry's collection index in a background task, and keep bookmarks."""

from __future__ import annotations

from typing import TYPE_CHECKING

from qgis.core import Qgis, QgsSettings

from portolan_registry_qgis.core import bookmarks, catalog_index, parquet_query
from portolan_registry_qgis.core.i18n import _
from portolan_registry_qgis.qgis_io import parquet_layer
from portolan_registry_qgis.qgis_io.log import log
from portolan_registry_qgis.qgis_io.network import run_task

if TYPE_CHECKING:
    from collections.abc import Callable

    from qgis.core import QgsTask

    from portolan_registry_qgis.core.bookmarks import Bookmark
    from portolan_registry_qgis.core.catalog_index import IndexRow

# The QGIS settings that hold the favorite and recent collections as JSON.
FAVORITES_SETTING = "PortolanRegistry/favorites"
RECENT_SETTING = "PortolanRegistry/recent"


class IndexUnavailableError(RuntimeError):
    """The plugin cannot read the collection index. The message says why."""


def read_rows(url: str, cancelled: Callable[[], bool] | None = None) -> list[IndexRow]:
    """Read the collection rows of the index at ``url``. Safe off the main thread.

    Raises:
        IndexUnavailableError: DuckDB is missing, or the file cannot be read.
    """
    if not parquet_query.duckdb_status()[0]:
        raise IndexUnavailableError(_("DuckDB is not installed"))
    import duckdb

    try:
        con = parquet_query.connection(parquet_layer.extension_directory())
        return catalog_index.read_index(con, url, cancelled)
    except (duckdb.Error, OSError, ValueError) as error:
        raise IndexUnavailableError(str(error) or type(error).__name__) from error


def start_index_read(
    url: str, on_done: Callable[[list[IndexRow] | None, str | None], None]
) -> QgsTask:
    """Read the index at ``url`` in a hidden task.

    ``on_done`` gets the rows, or None and the reason, on the main thread.
    """

    def read(task: QgsTask) -> list[IndexRow]:
        return read_rows(url, task.isCanceled)

    def done(result: object, error: BaseException | None) -> None:
        if isinstance(result, list):
            on_done(result, None)
            return
        reason = str(error) if error is not None else _("The read returned nothing")
        log(
            _("Could not read the collection index {url}: {reason}").format(url=url, reason=reason),
            Qgis.MessageLevel.Warning,
        )
        on_done(None, reason)

    # Translators: The name of a background task in the QGIS task manager.
    return run_task(_("Read the collection index"), read, done, hidden=True)


def load_bookmarks(key: str) -> list[Bookmark]:
    """Return the bookmarks that the QGIS setting ``key`` holds."""
    return bookmarks.from_json(QgsSettings().value(key, "", type=str))


def save_bookmarks(key: str, saved: list[Bookmark]) -> None:
    """Store ``saved`` in the QGIS setting ``key``."""
    QgsSettings().setValue(key, bookmarks.to_json(saved))
