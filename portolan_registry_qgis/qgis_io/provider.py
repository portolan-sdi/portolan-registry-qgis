"""The Portolan group of the Processing toolbox: Load collection and Download collection."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from qgis.core import (
    QgsProcessingAlgorithm,
    QgsProcessingContext,
    QgsProcessingException,
    QgsProcessingOutputMapLayer,
    QgsProcessingOutputNumber,
    QgsProcessingParameterBoolean,
    QgsProcessingParameterEnum,
    QgsProcessingParameterExtent,
    QgsProcessingParameterFolderDestination,
    QgsProcessingParameterString,
    QgsProcessingProvider,
)
from qgis.PyQt.QtGui import QIcon

from portolan_registry_qgis.core.i18n import N_, _
from portolan_registry_qgis.core.parquet_query import Watch
from portolan_registry_qgis.core.scope import MapView
from portolan_registry_qgis.qgis_io import blocking, parquet_layer
from portolan_registry_qgis.qgis_io.crs import view_bbox
from portolan_registry_qgis.qgis_io.settings import registry_url

if TYPE_CHECKING:
    from qgis.core import QgsProcessingFeedback

    from portolan_registry_qgis.core.credits import Dataset
    from portolan_registry_qgis.qgis_io.tileserver import TileServer

PROVIDER_ID = "portolan"
_ICON = Path(__file__).parent.parent / "icon.svg"  # i18n: skip
_HELP = "https://portolan-sdi.github.io/portolan-registry-qgis/use/"  # i18n: skip
# The names of the parameters and outputs. A script uses them, so they stay fixed.
COLLECTION, EXTENT, FORMAT, ADD = "COLLECTION", "EXTENT", "FORMAT", "ADD"
FOLDER, OUTPUT = "FOLDER", "OUTPUT"
DOWNLOADED, SKIPPED, FAILED = "DOWNLOADED", "SKIPPED", "FAILED"
# The choices of Format, in the order of their numbers. None takes the best file.
FORMATS: tuple[tuple[str | None, str], ...] = (
    (None, N_("Automatic")),
    ("pmtiles", N_("Vector tiles (PMTiles)")),
    ("cog", N_("Raster (COG)")),
    ("parquet", "GeoParquet"),
    ("flatgeobuf", "FlatGeobuf"),
    ("geojson", "GeoJSON"),
    ("csv", "CSV"),
)

Parameters = dict[str, object]


class _CollectionAlgorithm(QgsProcessingAlgorithm):
    """The parameters and the reads that both tools share."""

    def icon(self) -> QIcon:
        """Return the icon of the plugin."""
        return QIcon(str(_ICON))

    def helpUrl(self) -> str:
        """Return the page of the documentation."""
        return f"{_HELP}#use-the-processing-tools"

    def _add_inputs(self) -> None:
        self.addParameter(QgsProcessingParameterString(COLLECTION, _("Collection URL")))
        self.addParameter(
            QgsProcessingParameterExtent(EXTENT, _("Area of interest"), optional=True)
        )

    def _run(self, context: QgsProcessingContext, feedback: QgsProcessingFeedback) -> blocking.Run:
        return blocking.Run(
            context.transformContext(),
            Watch(feedback.isCanceled, lambda done: feedback.setProgress(done * 100)),
            feedback.pushInfo,
            feedback.pushWarning,
        )

    def _open(
        self, parameters: Parameters, context: QgsProcessingContext, run: blocking.Run
    ) -> Dataset:
        """Read the collection that the user named."""
        url = self.parameterAsString(parameters, COLLECTION, context).strip()
        if not url:
            raise QgsProcessingException(_("Give the URL of a collection."))
        return blocking.open_dataset(url, registry_url(), run.watch.cancelled)

    def _area(self, parameters: Parameters, context: QgsProcessingContext) -> blocking.Area:
        """Return the area of interest, or the whole dataset without one."""
        extent = self.parameterAsExtent(parameters, EXTENT, context)
        if extent.isNull():
            return blocking.Area()
        crs = self.parameterAsExtentCrs(parameters, EXTENT, context)
        return blocking.Area(
            MapView(view_bbox(extent, crs, context.transformContext())),
            parquet_layer.Limits(extent=extent, extent_crs=crs),
        )


class LoadCollection(_CollectionAlgorithm):
    """Return a collection as a layer."""

    def __init__(self, server: TileServer) -> None:
        super().__init__()
        self._server = server

    def createInstance(self) -> LoadCollection:
        """Return a new tool that reads tiles through the same server."""
        return LoadCollection(self._server)

    def name(self) -> str:
        """Return the ID that scripts use."""
        return "loadcollection"  # i18n: skip - an algorithm ID

    def displayName(self) -> str:
        """Return the name in the toolbox."""
        return _("Load collection")

    def shortHelpString(self) -> str:
        """Return the help text beside the parameters."""
        return _(
            "Loads a collection of a Portolan catalog as a layer.\n\n"
            "Collection URL is the address of the collection.json file.\n\n"
            "Area of interest limits GeoParquet and the files of image tiles. QGIS reads the "
            "other formats whole.\n\n"
            "Automatic takes the full data first, for analysis. Without it, the tool takes the "
            "vector tiles or the raster.\n\n"
            "Add the layer to the project shows the result on the map. In a model, turn it off "
            "to keep the layer for the next step only."
        )

    def initAlgorithm(self, _configuration: object = None) -> None:
        """Define the parameters and the output."""
        self._add_inputs()
        self.addParameter(
            QgsProcessingParameterEnum(
                FORMAT,
                _("Format"),
                options=[_(label) for _format, label in FORMATS],
                defaultValue=0,
            )
        )
        self.addParameter(
            QgsProcessingParameterBoolean(ADD, _("Add the layer to the project"), defaultValue=True)
        )
        self.addOutput(QgsProcessingOutputMapLayer(OUTPUT, _("Collection")))

    def processAlgorithm(
        self,
        parameters: Parameters,
        context: QgsProcessingContext,
        feedback: QgsProcessingFeedback,
    ) -> dict[str, object]:
        """Load the collection, and give its layer to ``context``."""
        run = self._run(context, feedback)
        wanted = FORMATS[self.parameterAsEnum(parameters, FORMAT, context)][0]
        try:
            dataset = self._open(parameters, context, run)
            area = self._area(parameters, context)
            layer = blocking.load(dataset, wanted, area, self._server, run)
        except blocking.StoppedError:
            return {}
        except blocking.BlockingError as error:
            raise QgsProcessingException(str(error)) from error
        ident, name = layer.id(), layer.name()
        context.temporaryLayerStore().addMapLayer(layer)
        if self.parameterAsBool(parameters, ADD, context):
            context.addLayerToLoadOnCompletion(
                ident, QgsProcessingContext.LayerDetails(name, context.project(), OUTPUT)
            )
        return {OUTPUT: ident}


class DownloadCollection(_CollectionAlgorithm):
    """Save a collection and everything below it to a folder."""

    def createInstance(self) -> DownloadCollection:
        """Return a new tool."""
        return DownloadCollection()

    def name(self) -> str:
        """Return the ID that scripts use."""
        return "downloadcollection"  # i18n: skip - an algorithm ID

    def displayName(self) -> str:
        """Return the name in the toolbox."""
        return _("Download collection")

    def shortHelpString(self) -> str:
        """Return the help text beside the parameters."""
        return _(
            "Downloads a collection of a Portolan catalog, and everything below it, into a "
            "folder.\n\n"
            "Collection URL is the address of the collection.json file.\n\n"
            "With an area of interest, the tool leaves out the items outside it, and saves each "
            "GeoParquet file of the collection as a GeoPackage of the features inside. The "
            "GeoParquet files of items download whole.\n\n"
            "A second run into the same folder skips the files that are complete."
        )

    def initAlgorithm(self, _configuration: object = None) -> None:
        """Define the parameters and the outputs."""
        self._add_inputs()
        self.addParameter(QgsProcessingParameterFolderDestination(FOLDER, _("Folder")))
        self.addOutput(QgsProcessingOutputNumber(DOWNLOADED, _("Files downloaded")))
        self.addOutput(QgsProcessingOutputNumber(SKIPPED, _("Files already present")))
        self.addOutput(QgsProcessingOutputNumber(FAILED, _("Files that failed")))

    def processAlgorithm(
        self,
        parameters: Parameters,
        context: QgsProcessingContext,
        feedback: QgsProcessingFeedback,
    ) -> dict[str, object]:
        """Download the collection, and count its files."""
        run = self._run(context, feedback)
        folder = Path(self.parameterAsString(parameters, FOLDER, context))
        try:
            dataset = self._open(parameters, context, run)
            report = blocking.save(dataset, folder, self._area(parameters, context), run)
        except blocking.StoppedError:
            return {}
        except blocking.BlockingError as error:
            raise QgsProcessingException(str(error)) from error
        if report.failed and not report.downloaded and not report.skipped:
            raise QgsProcessingException(_("No file could be downloaded."))
        return {
            FOLDER: str(folder),
            DOWNLOADED: len(report.downloaded),
            SKIPPED: len(report.skipped),
            FAILED: len(report.failed),
        }


class PortolanProvider(QgsProcessingProvider):
    """The Portolan group of the toolbox."""

    def __init__(self, server: TileServer) -> None:
        super().__init__()
        self._server = server

    def id(self) -> str:
        """Return the ID that starts each algorithm ID."""
        return PROVIDER_ID

    def name(self) -> str:
        """Return the name of the group."""
        return "Portolan"  # i18n: skip - a name

    def icon(self) -> QIcon:
        """Return the icon of the plugin."""
        return QIcon(str(_ICON))

    def loadAlgorithms(self) -> None:
        """Add the two tools."""
        self.addAlgorithm(LoadCollection(self._server))
        self.addAlgorithm(DownloadCollection())
