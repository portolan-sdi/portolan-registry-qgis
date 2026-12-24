"""The bar under a dataset: the area, the dates, and one button that adds or downloads the data."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal

from qgis.PyQt.QtCore import pyqtSignal
from qgis.PyQt.QtWidgets import QAction, QBoxLayout, QVBoxLayout, QWidget

from portolan_registry_qgis.core.format import human_size
from portolan_registry_qgis.core.i18n import _, count
from portolan_registry_qgis.core.loadable import (
    Targets,
    button_tip,
    has_item_files,
    has_parquet,
    is_table,
    uses_preview,
)
from portolan_registry_qgis.gui import style
from portolan_registry_qgis.gui.controls import (
    ARROW,
    ActionMenu,
    Elide,
    Pane,
    Popover,
    Rule,
    SplitButton,
    describe,
    hbox,
    push,
    quiet,
    scaled,
    tool,
)
from portolan_registry_qgis.gui.dates import DatesButton
from portolan_registry_qgis.gui.scope import EVERYTHING, ScopePicker

if TYPE_CHECKING:
    from portolan_registry_qgis.core.stac import Document, Loadable


class ActionBar(Pane):
    """Choose the area and the dates, then add the data to the map or download it.

    While files are selected, the bar acts on them instead.
    """

    # Emits when the user removes the choice of rows and columns.
    query_cleared = pyqtSignal()

    def __init__(self, iface: Any) -> None:
        super().__init__("bar")
        self._narrow = False
        self._actions()
        self.scope_picker = ScopePicker(iface)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        outer.addWidget(Rule())
        # The window puts the progress of a task here while the bar shows.
        self.slot = QVBoxLayout()
        self.slot.setContentsMargins(0, 0, 0, 0)
        outer.addLayout(self.slot)
        outer.addWidget(self._note_row())
        outer.addWidget(self._main_row())
        outer.addWidget(self._selection_row())
        self.set_narrow(narrow=False)

    # ---------- layout ----------

    def _action(self, text: str, tip: str = "") -> QAction:
        action = QAction(text, self)
        action.setToolTip(tip)
        action.setVisible(False)
        return action

    def _actions(self) -> None:
        self.view = self._action(_("View on map"))
        self.load = self._action(_("Load full data"))
        self.mosaic = self._action(
            _("Add as one layer"),
            _("Add the COG files in the area as one raster layer, clipped to the area"),
        )
        # Translators: a button that asks where to download the files.
        self.download = self._action(_("Download…"))
        self.choose = self._action(
            _("Choose rows and columns…"),
            _("Load only some rows and columns, look at them first, or write your own SQL"),
        )
        tip = _("Copy an equivalent GDAL command to run outside QGIS.")
        self.copy_view_gdal = self._action(_("Copy as GDAL command"), tip)
        self.copy_load_gdal = self._action(_("Copy as GDAL command"), tip)
        self.copy_mosaic_gdal = self._action(_("Copy as GDAL command"), tip)
        self.menu = ActionMenu(self)
        self.menu.add_group(self.view, self.load, self.mosaic, self.download)
        self.menu.add_group(
            self.choose, self.copy_view_gdal, self.copy_load_gdal, self.copy_mosaic_gdal
        )

    def _note_row(self) -> QWidget:
        self.note_row = QWidget()
        self.note = Elide(lines=2, dim=True)
        self.clear_query = push(_("Clear"), "link", _("Remove all row and column selections."))
        self.clear_query.clicked.connect(self.query_cleared)
        layout = QVBoxLayout(self.note_row)
        layout.setContentsMargins(16, 9, 16, 0)
        layout.addLayout(hbox(self.note, self.clear_query))
        self.note_row.hide()
        return self.note_row

    def _main_row(self) -> QWidget:
        self.main_row = QWidget()
        self.area = tool(
            "",
            "chip",
            _("Load and download only the data in an area. View on map shows the whole dataset."),
        )
        self.area_popover = Popover(self)
        self.area_popover.content.addWidget(
            quiet(_("Load and download only the data in this area."), wrap=True)
        )
        self.area_popover.content.addWidget(self.scope_picker)
        self.area.clicked.connect(lambda: self.area_popover.open_at(self.area))
        self.item_dates = DatesButton(self)
        self.item_dates.setToolTip(
            _(
                "The file list, Add as one layer, and downloads keep only the files "
                "from these years. Collection search uses the same years."
            )
        )
        self.split = SplitButton(self.menu, _("More ways to use this data"))
        self._row = QBoxLayout(QBoxLayout.Direction.LeftToRight, self.main_row)
        self._row.setSpacing(8)
        self._row.addLayout(hbox(self.area, self.item_dates, None), 1)
        self._row.addWidget(self.split)
        self.scope_picker.changed.connect(self.show_area)
        self.scope_picker.drawing_changed.connect(self._drawing)
        self.show_area()
        return self.main_row

    def _selection_row(self) -> QWidget:
        self.selection_row = QWidget()
        self.selected = quiet()
        style.set_look(self.selected, "heading")
        self.selected.setFont(scaled(self.font(), strong=True))
        self.download_files = push(
            _("Download…"), tip=_("Save the selected files to a folder, whole")
        )
        self.add = push(_("Add to map"), "solo", _("Add the selected files to the map, whole"))
        self._selection = QBoxLayout(QBoxLayout.Direction.LeftToRight, self.selection_row)
        self._selection.setSpacing(8)
        self._selection.addWidget(self.selected, 1)
        self._selection.addLayout(hbox(self.download_files, self.add))
        self.selection_row.hide()
        return self.selection_row

    def set_narrow(self, *, narrow: bool) -> None:
        """Put the main button below the choices, over the whole width, or beside them."""
        direction = QBoxLayout.Direction
        for line in (self._row, self._selection):
            line.setDirection(direction.TopToBottom if narrow else direction.LeftToRight)
            if narrow:
                line.setContentsMargins(12, 10, 12, 12)
            else:
                line.setContentsMargins(16, 10, 16, 10)

    # ---------- what shows ----------

    def _drawing(self) -> None:
        if self.scope_picker.drawing():
            # An open popover would take the clicks on the map.
            self.area_popover.hide()
        self.show_area()

    def show_area(self) -> None:
        """Write the chosen area on its button."""
        chosen = self.scope_picker.choice() != EVERYTHING or self.scope_picker.drawing()
        name = self.fontMetrics().elidedText(
            self.scope_picker.label(), style.ELIDE, 14 * self.fontMetrics().averageCharWidth()
        )
        # Translators: a button that shows the chosen area, such as "Area: Map view".
        text = _("Area: {area}").format(area=name)
        self.area.setText(f"{text}  {ARROW}")
        style.set_look(self.area, "chip-on" if chosen else "chip")
        self.area_popover.refit()

    def hide_actions(self) -> None:
        """Hide every action, for a document that is not read."""
        for action in (
            self.view,
            self.load,
            self.mosaic,
            self.download,
            self.choose,
            self.copy_view_gdal,
            self.copy_load_gdal,
            self.copy_mosaic_gdal,
        ):
            action.setVisible(False)
        self.area.hide()
        self.item_dates.hide()

    def show_actions(
        self,
        document: Document,
        loadable: tuple[Loadable, ...],
        targets: Targets,
        *,
        queries: bool,
    ) -> None:
        """Show the actions that fit ``document``. ``queries`` says that it has rows to choose."""
        view, load = targets
        items = has_item_files(document)
        table = load is not None and is_table(load)
        self.view.setVisible(view is not None)
        self.load.setVisible(load is not None)
        self.mosaic.setVisible(items)
        self.choose.setVisible(queries)
        self.copy_view_gdal.setVisible(view is not None and view.format == "cog")
        self.copy_load_gdal.setVisible(load is not None and load.format != "parquet")
        self.copy_mosaic_gdal.setVisible(items)
        # The area limits GeoParquet reads, mosaics, and the walk of a download.
        area = has_parquet(loadable) or bool(document.children) or items
        self.area.setVisible(area)
        self.item_dates.setVisible(items)
        self.download.setVisible(area or view is not None or load is not None)
        self.download.setToolTip(
            _("Download the files of {title} in the area").format(title=document.title)
        )
        if view is not None:
            self.view.setToolTip(button_tip(view, view=True, document=document))
        describe(
            self.view,
            _("Quick preview zoomed out, full detail zoomed in")
            if uses_preview(document, view)
            else _("Fast. Draws in the publisher's style"),
        )
        size = human_size(load.asset.size) if load is not None and load.asset is not None else ""
        describe(
            self.load,
            _("Every row, with no geometry") if table else _("Every feature, for analysis"),
            size,
        )
        describe(self.mosaic, _("Joins the images in the area into one raster"))
        describe(self.download, _("Save the files to a folder"))
        self._describe_commands()

    def _describe_commands(self) -> None:
        """Say what each GDAL command does, when the menu lists more than one."""
        commands = (
            (self.copy_view_gdal, self.view),
            (self.copy_load_gdal, self.load),
            (self.copy_mosaic_gdal, self.mosaic),
        )
        several = sum(command.isVisible() for command, _action in commands) > 1
        for command, action in commands:
            # Translators: {action} is the label of another menu entry, such as "View on map".
            detail = _("For {action}").format(action=action.text()) if several else ""
            describe(command, detail)

    def show_main(self, name: Literal["view", "load", "mosaic", "download"]) -> None:
        """Put the action ``name`` on the main button. Hide the row when nothing can act."""
        action = {
            "view": self.view,
            "load": self.load,
            "mosaic": self.mosaic,
            "download": self.download,
        }[name]
        self.split.show_action(action)
        self.split.setVisible(action.isVisible())

    def show_note(self, text: str, *, clear: bool = False) -> None:
        """Show ``text`` above the buttons, with a Clear link when ``clear``."""
        self.note.setText(text)
        self.clear_query.setVisible(clear)
        self.note_row.setVisible(bool(text) and self.selection_row.isHidden())

    def show_selection(self, files: int) -> None:
        """Act on ``files`` selected files, or on the dataset when there is none."""
        self.selected.setText(count("{n} file selected", "{n} files selected", files))
        self.selection_row.setVisible(files > 0)
        self.main_row.setVisible(files == 0)
        self.note_row.setVisible(files == 0 and bool(self.note.text()))
