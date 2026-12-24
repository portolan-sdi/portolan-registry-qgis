"""Copy the features of a GeoParquet layer from its source again, in place."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from qgis.PyQt import sip
from qgis.PyQt.QtWidgets import QMessageBox

from portolan_registry_qgis.core.i18n import _, ngettext, number
from portolan_registry_qgis.core.query import QueryError
from portolan_registry_qgis.gui.loading import duckdb_ready
from portolan_registry_qgis.gui.sql_prompt import confirm_sql
from portolan_registry_qgis.qgis_io import credit, parquet_layer
from portolan_registry_qgis.qgis_io.log import Messages
from portolan_registry_qgis.qgis_io.network import run_task

if TYPE_CHECKING:
    from qgis.core import QgsTask, QgsVectorLayer

    from portolan_registry_qgis.core.provenance import SourceFile
    from portolan_registry_qgis.core.query import Query


def _may_discard(iface: Any, name: str) -> bool:
    """Ask whether the refresh may drop the edits in the layer ``name``."""
    box = QMessageBox(iface.mainWindow())
    box.setIcon(QMessageBox.Icon.Warning)
    box.setWindowTitle(_("Refresh from source"))
    box.setText(
        _(
            "The layer {name} has edits that its source file does not have. "
            "The refresh deletes them. To keep them, export the layer first."
        ).format(name=name)
    )
    discard = box.addButton(_("Discard edits and refresh"), QMessageBox.ButtonRole.DestructiveRole)
    box.setDefaultButton(box.addButton(QMessageBox.StandardButton.Cancel))
    box.exec()
    return box.clickedButton() is discard


def refresh_layer(iface: Any, layer: QgsVectorLayer) -> None:
    """Copy the features of ``layer`` again. The layer keeps its old copy until the new one opens."""
    messages = Messages(iface)
    name = layer.name()
    if layer.isEditable():
        messages.warn(
            _("Save or cancel the edits in {name} before you refresh it.").format(name=name)
        )
        return
    query = _query(iface, layer, messages)
    if query is None or not duckdb_ready(iface.mainWindow()):
        return
    path = parquet_layer.source_path(layer)
    if path is not None and parquet_layer.is_edited(path) and not _may_discard(iface, name):
        return
    before = parquet_layer.stamp(layer)
    saved = parquet_layer.saved_copy(layer)
    files = credit.files_of(layer)
    collection = str(layer.customProperty(credit.COLLECTION_PROPERTY) or "")
    extension_dir = parquet_layer.extension_directory()

    def copy(task: QgsTask) -> tuple[parquet_layer.Prepared, tuple[SourceFile, ...]]:
        prepared = parquet_layer.restore(saved, query, extension_dir, task.isCanceled)
        return prepared, credit.describe_again(files, collection)

    def done(result: object, error: BaseException | None) -> None:
        if not isinstance(result, tuple):
            if not parquet_layer.is_interrupt(error):
                messages.warn(_("Could not refresh {name}: {error}").format(name=name, error=error))
            return
        prepared, described = result
        if sip.isdeleted(layer):
            parquet_layer.discard_path(prepared.path)
        elif layer.isEditable() or parquet_layer.stamp(layer) != before:
            # The user can edit the layer while the copy runs.
            parquet_layer.discard_path(prepared.path)
            messages.warn(
                _("{name} changed during the refresh, so it keeps its features.").format(name=name)
            )
        else:
            _swap(messages, layer, prepared, described)

    messages.info(_("Refreshing {name} from its source…").format(name=name))
    run_task(_("Refresh {name}").format(name=name), copy, done)


def reopen(messages: Messages, layer: QgsVectorLayer, prepared: parquet_layer.Prepared) -> None:
    """Point ``layer`` at a new copy, and say when its filter does not work there."""
    if not parquet_layer.reopen(layer, prepared):
        messages.warn(
            _(
                "The filter of {name} does not work with the new features. The layer shows them all."
            ).format(name=layer.name())
        )


def _swap(
    messages: Messages,
    layer: QgsVectorLayer,
    prepared: parquet_layer.Prepared,
    files: tuple[SourceFile, ...],
) -> None:
    """Let ``layer`` read the new copy, and record the ``files`` it comes from."""
    try:
        reopen(messages, layer, prepared)
    except OSError as error:
        messages.warn(str(error))
        return
    credit.set_files(layer, files)
    features = prepared.written.features
    messages.info(
        ngettext(
            "Refreshed {name}: {n} feature.", "Refreshed {name}: {n} features.", features
        ).format(name=layer.name(), n=number(features))
    )


def _query(iface: Any, layer: QgsVectorLayer, messages: Messages) -> Query | None:
    """Return the saved query of ``layer``, or None when it cannot or may not run."""
    try:
        query = parquet_layer.saved_copy(layer).query()
    except QueryError as error:
        messages.warn(_("Could not refresh {name}: {error}").format(name=layer.name(), error=error))
        return None
    # The SQL can come from a project that someone else wrote.
    if query.sql is not None and not confirm_sql(
        layer.name(), query.sql, iface.mainWindow(), keep=_("Cancel")
    ):
        return None
    return query
