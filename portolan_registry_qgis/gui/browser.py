"""The Portolan entry of the QGIS Browser panel: publishers, their catalogs, and their datasets.

QGIS reads the children of an entry in a background thread. A double-click or
a drag onto the map adds a dataset as View on map does.
"""

from __future__ import annotations

import contextlib
from dataclasses import replace
from html import escape
from typing import TYPE_CHECKING
from urllib.parse import quote

from qgis.core import (
    Qgis,
    QgsDataCollectionItem,
    QgsDataItem,
    QgsDataItemProvider,
    QgsDataProvider,
    QgsErrorItem,
    QgsMimeDataUtils,
)
from qgis.gui import QgsCustomDropHandler
from qgis.PyQt.QtGui import QIcon

from portolan_registry_qgis.core import parquet_query
from portolan_registry_qgis.core.i18n import _, count
from portolan_registry_qgis.core.loadable import (
    has_item_files,
    is_readable,
    only_items,
    pick_targets,
    readable_targets,
    uses_preview,
)
from portolan_registry_qgis.core.registry import deprecation_notes, parse_registry
from portolan_registry_qgis.core.scope import Everything, intersects
from portolan_registry_qgis.core.stac import Node, read_fetched
from portolan_registry_qgis.gui.catalog_tree import kind_icon
from portolan_registry_qgis.gui.loading import Loader, duckdb_ready
from portolan_registry_qgis.gui.offers import DetailOffer
from portolan_registry_qgis.gui.tasks import TaskController
from portolan_registry_qgis.gui.viewer import Viewer
from portolan_registry_qgis.gui.widgets import catalog_label
from portolan_registry_qgis.qgis_io.blocking import open_dataset
from portolan_registry_qgis.qgis_io.log import Messages
from portolan_registry_qgis.qgis_io.network import fetch_document, fetch_json, run_task
from portolan_registry_qgis.qgis_io.settings import registry_url

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from qgis.core import QgsTask
    from qgis.gui import QgisInterface, QgsMapCanvas

    from portolan_registry_qgis.core.credits import Dataset
    from portolan_registry_qgis.core.registry import CatalogEntry
    from portolan_registry_qgis.core.scope import Scope
    from portolan_registry_qgis.core.stac import Asset, Document
    from portolan_registry_qgis.qgis_io.tileserver import TileServer


# The key that ties a dragged entry to the drop handler, and the root of the entry paths.
KEY = "portolan"
# Marks the address of a dragged entry that stands for the files of a collection.
_FILES_MARK = "#portolan-files"


class _HiddenTasks(TaskController):
    """Run the tasks without the progress bar, because QGIS shows them in its status bar."""

    def show(self) -> None:
        """Keep the bar hidden."""


class DatasetAdder:
    """Add a dataset of the Browser panel to the map, with the choices of View on map."""

    def __init__(self, iface: QgisInterface, server: TileServer) -> None:
        self._iface = iface
        self._parent = iface.mainWindow()
        self._messages = Messages(iface)
        self.tasks = _HiddenTasks(self._messages, self._parent)
        self._loader = Loader(self._parent, iface, server, self._messages, self.tasks)
        self._viewer = Viewer(iface, self._loader, self._messages, self.tasks)
        self._reads: set[QgsTask] = set()
        self._released = False
        # The window makes its own offers, so the plugin calls check() only before it opens.
        self.offer = DetailOffer(iface, self._messages, self._show_detail)

    def release(self) -> None:
        """Stop the reads and the running task. Call before the plugin unloads."""
        self._released = True
        for task in list(self._reads):
            task.cancel()
        self.offer.close()
        self._loader.release()
        self.tasks.retire()
        self.tasks.deleteLater()

    def add(self, href: str, title: str) -> None:
        """Read the document at ``href``, then add its data to the map."""
        self._read(href, title, self._add, view=True)

    def add_if_dataset(self, href: str, title: str) -> None:
        """Do as ``add``, but do nothing when the document is a catalog."""

        def use(dataset: Dataset) -> None:
            if dataset.document.kind != "catalog":
                self._add(dataset)

        self._read(href, title, use, view=True)

    def add_files(self, href: str, title: str) -> None:
        """Read the collection at ``href``, then add the files of its items as one layer."""
        self._read(href, title, self._add_files)

    def add_dropped(self, uri: QgsMimeDataUtils.Uri) -> None:
        """Add a dragged entry."""
        href = uri.uri.removesuffix(_FILES_MARK)
        (self.add if href == uri.uri else self.add_files)(href, uri.name)

    def _read(
        self, href: str, title: str, use: Callable[[Dataset], None], *, view: bool = False
    ) -> None:
        """Call ``use`` with the dataset at ``href``. ``view`` skips what View on map does not need."""
        registry = registry_url()

        def done(result: object, error: BaseException | None) -> None:
            self._reads.discard(task)
            # A cancelled read can still give a dataset, with files that nothing looked into.
            if self._released or task.isCanceled():
                return
            if error is not None:
                self._messages.warn(str(error))
                return
            use(result)  # type: ignore[arg-type]

        task = run_task(
            # Translators: a task in the QGIS task manager that reads the entry of a dataset.
            _("Read {title}").format(title=title),
            lambda task: open_dataset(href, registry, task.isCanceled, view=view),
            done,
        )
        self._reads.add(task)

    def _show_detail(self, href: str, title: str) -> None:
        self._read(href, title, lambda dataset: self._viewer.add_detail(dataset, None))

    def _scope(self, document: Document) -> Scope:
        """Return the area on screen, or the whole dataset when the map shows all or none of it."""
        screen = self._viewer.screen()
        if document.bbox is not None:
            west, south, east, north = document.bbox
            left, bottom, right, top = screen.bbox
            if left <= west <= east <= right and bottom <= south and north <= top:
                return Everything()
        return screen if intersects(document.bbox, screen) else Everything()

    def _add(self, dataset: Dataset) -> None:
        """Add the file of View on map, else the full data or the item files on screen."""
        document = dataset.document
        targets = readable_targets(document, duckdb_ok=parquet_query.duckdb_status()[0])
        if targets.view is not None:
            self._viewer.view(dataset, targets.view, None, document.bbox)
            return
        load = targets.load
        if has_item_files(document) and (load is None or not is_readable(load, document)):
            self._add_files(dataset)
        elif load is not None and load.asset is not None:
            self._add_full_data(dataset, load.asset)
        elif document.children:
            self._messages.info(
                _("{title} has no data of its own. Add an entry below it.").format(
                    title=document.title
                )
            )
        else:
            self._messages.info(
                _("{title} has no file that QGIS can open.").format(title=document.title)
            )

    def _add_full_data(self, dataset: Dataset, asset: Asset) -> None:
        """Add ``asset`` whole, or its GeoParquet features on screen."""
        if asset.format != "parquet":
            self._loader.add_asset(dataset, asset)
            return
        walks = asset.read_url is None and bool(dataset.document.children)
        if walks and self.tasks.refuse_when_busy():
            return
        if duckdb_ready(self._parent):
            scope = self._scope(dataset.document)
            self._loader.add_parquet(dataset, asset, scope, self._viewer.limits_for(scope))

    def _add_files(self, dataset: Dataset) -> None:
        """Add the files of the items on screen as one layer."""
        if self.tasks.refuse_when_busy():
            return
        document = dataset.document
        scope = self._scope(document)
        view = pick_targets(document.loadable(), duckdb_ok=True).view
        detail = uses_preview(document, view)
        self._loader.add_mosaic(dataset, scope, self._viewer.limits_for(scope), detail=detail)


def _dataset_tip(node: Node) -> str:
    """Return how to add ``node``, above its address."""
    how = _("Double-click, or drag onto the map, to add {title}").format(title=escape(node.title))
    # Qt decodes the escaped text only in rich text.
    return f"<p>{how}</p><p>{escape(node.href)}</p>"


class _Entry(QgsDataCollectionItem):
    """An entry whose children come from a document of the catalog."""

    def __init__(
        self, parent: QgsDataItem, node: Node, adder: DatasetAdder, label: str | None = None
    ) -> None:
        name = node.title if label is None else f"{node.title} ({label})"
        # QGIS splits a path at each slash, so the address keeps none.
        super().__init__(parent, name, f"{parent.path()}/{quote(node.href, safe='')}", KEY)
        self._node = node
        self._adder = adder
        # A link to a collection can look like one to a catalog. Reading the document tells.
        self._sure = node.kind != "catalog" or isinstance(parent, _Root)
        self.setToolTip(node.href if node.kind == "catalog" else _dataset_tip(node))
        if node.kind == "item":
            self.setState(Qgis.BrowserItemState.Populated)

    def icon(self) -> QIcon:
        """Return the icon of the kind, or the spinner of QGIS while the children load."""
        if self.state() == Qgis.BrowserItemState.Populating:
            return super().icon()
        return kind_icon(self._node.kind)

    def createChildren(self) -> list[QgsDataItem]:
        """Read the document, and return an entry for each child. QGIS calls this in a thread.

        When every child is an item, one entry stands for all of them, as in the window.
        """
        href = self._node.href
        try:
            document = read_fetched(fetch_document(href), href)
        except (OSError, ValueError) as error:
            return [QgsErrorItem(self, str(error), f"{self.path()}/error")]
        self._node, self._sure = replace(self._node, kind=document.kind), True
        if only_items(document):
            return [_Files(self, document, self._adder)]
        return [_Entry(self, node, self._adder) for node in document.children]

    def hasDragEnabled(self) -> bool:
        """Let the user drag the entry onto the map."""
        return True

    def mimeUris(self) -> list[QgsMimeDataUtils.Uri]:
        """Return the address that the drop handler gets."""
        return [_uri(self._node.href, self._node.title)]

    def handleDoubleClick(self) -> bool:
        """Add a dataset. QGIS opens a catalog, which holds no data."""
        node = self._node
        if node.kind != "catalog":
            self._adder.add(node.href, node.title)
            return True
        if not self._sure:
            self._adder.add_if_dataset(node.href, node.title)
        return False


class _Files(QgsDataItem):
    """The entry that stands for all the items of a collection."""

    def __init__(self, parent: QgsDataItem, document: Document, adder: DatasetAdder) -> None:
        text = count("{n} file", "{n} files", len(document.children))
        super().__init__(Qgis.BrowserItemType.Custom, parent, text, f"{parent.path()}/files", KEY)
        self._href, self._title = document.href, document.title
        self._adder = adder
        self.setToolTip(
            # Qt decodes the escaped title only in rich text.
            "<p>{}</p>".format(
                _("Double-click to add the files of {title} on screen").format(
                    title=escape(document.title)
                )
            )
        )
        self.setState(Qgis.BrowserItemState.Populated)

    def icon(self) -> QIcon:
        """Return the icon of a file."""
        return kind_icon("item")

    def hasDragEnabled(self) -> bool:
        """Let the user drag the entry onto the map."""
        return True

    def mimeUris(self) -> list[QgsMimeDataUtils.Uri]:
        """Return the address of the collection, marked as its files."""
        return [_uri(self._href + _FILES_MARK, self._title)]

    def handleDoubleClick(self) -> bool:
        """Add the files as one layer."""
        self._adder.add_files(self._href, self._title)
        return True


class _Root(QgsDataCollectionItem):
    """The Portolan entry, which lists the publishers of the registry."""

    def __init__(self, icon: Path, adder: DatasetAdder) -> None:
        super().__init__(None, "Portolan", f"{KEY}:", KEY)  # i18n: skip - a name
        self._icon = str(icon)
        self._adder = adder
        self.setToolTip(_("Datasets of the Portolan registry"))

    def icon(self) -> QIcon:
        """Return the plugin's icon, or the spinner of QGIS while the registry loads."""
        if self.state() == Qgis.BrowserItemState.Populating:
            return super().icon()
        return QIcon(self._icon)

    def createChildren(self) -> list[QgsDataItem]:
        """Read the registry, and return an entry for each publisher."""
        url = registry_url()
        try:
            entries = parse_registry(fetch_json(url), url)
        except (OSError, ValueError) as error:
            return [QgsErrorItem(self, str(error), f"{self.path()}/error")]
        return [self._publisher(entries, entry) for entry in entries]

    def _publisher(self, entries: list[CatalogEntry], entry: CatalogEntry) -> _Entry:
        """Return the entry of a catalog, with the label and the notes of the window's list."""
        node = Node(entry.url, entry.title, "catalog")
        row = _Entry(self, node, self._adder, catalog_label(entry))
        notes = deprecation_notes(entries, entry)
        if notes:
            lines = "".join(f"<p>{escape(line)}</p>" for line in (*notes, entry.url))
            row.setToolTip(lines)
        return row


def _uri(href: str, title: str) -> QgsMimeDataUtils.Uri:
    uri = QgsMimeDataUtils.Uri()
    uri.layerType = "custom"  # i18n: skip - a QGIS type of drag data
    uri.providerKey = KEY
    uri.name = title
    uri.uri = href
    return uri


class BrowserProvider(QgsDataItemProvider):
    """Add the Portolan entry to the Browser panel."""

    def __init__(self, icon: Path, adder: DatasetAdder) -> None:
        super().__init__()
        self._icon = icon
        self._adder = adder

    def name(self) -> str:
        """Return the name of the provider."""
        return "Portolan"  # i18n: skip - a name

    def dataProviderKey(self) -> str:
        """Return the key of the entries."""
        return KEY

    def capabilities(self) -> object:
        """Tell QGIS that the entries come from the network."""
        with contextlib.suppress(AttributeError):
            return Qgis.DataItemProviderCapability.NetworkSources
        return QgsDataProvider.DataCapability.Net

    def createDataItem(self, path: str, _parent: QgsDataItem | None) -> QgsDataItem | None:
        """Return the Portolan entry for the top of the panel."""
        return _Root(self._icon, self._adder) if not path else None


class DropHandler(QgsCustomDropHandler):
    """Add the entries that the user drops on the map or on the layer list."""

    def __init__(self, adder: DatasetAdder) -> None:
        super().__init__()
        self._adder = adder

    def customUriProviderKey(self) -> str:
        """Return the key of the entries that this handler takes."""
        return KEY

    def handleCustomUriDrop(self, uri: QgsMimeDataUtils.Uri) -> None:
        """Add an entry dropped on the layer list or the window."""
        self._adder.add_dropped(uri)

    def canHandleCustomUriCanvasDrop(
        self, uri: QgsMimeDataUtils.Uri, _canvas: QgsMapCanvas
    ) -> bool:
        """Return whether ``uri`` is an entry of the Portolan tree."""
        return uri.providerKey == KEY

    def handleCustomUriCanvasDrop(self, uri: QgsMimeDataUtils.Uri, _canvas: QgsMapCanvas) -> bool:
        """Add an entry dropped on the map."""
        self._adder.add_dropped(uri)
        return True
