"""The Dates button: a popup that picks a range of years."""

from __future__ import annotations

from datetime import UTC, datetime

from qgis.PyQt.QtCore import Qt, pyqtSignal
from qgis.PyQt.QtWidgets import QCheckBox, QSpinBox, QToolButton, QWidget

from portolan_registry_qgis.core.dates import DateRange
from portolan_registry_qgis.core.i18n import _
from portolan_registry_qgis.gui import style
from portolan_registry_qgis.gui.controls import ARROW, Popover, hbox, push, quiet

# The first year that the boxes offer. The year before it reads "Any".
FIRST_YEAR = 1800


def _year_box() -> QSpinBox:
    box = QSpinBox()
    box.setRange(FIRST_YEAR - 1, datetime.now(UTC).year + 1)
    # Translators: A year box with no year chosen. The range has no limit on this side.
    box.setSpecialValueText(_("Any"))
    box.setValue(box.minimum())
    box.setAccelerated(True)
    return box


def _year(box: QSpinBox) -> int | None:
    return None if box.value() == box.minimum() else box.value()


class DatesButton(QToolButton):
    """A button that opens a range of years, and shows it.

    ``changed`` emits the new ``DateRange``, or None when the range keeps everything.
    """

    changed = pyqtSignal(object)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setProperty("look", "chip")
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setToolTip(
            _(
                "Show only data from these years. Data that gives no dates stays, "
                "unless you clear Include data without dates."
            )
        )
        self.popover = Popover(self)
        self.start = _year_box()
        self.start.setToolTip(_("The first year to show"))
        self.end = _year_box()
        self.end.setToolTip(_("The last year to show"))
        self.keep_undated = QCheckBox(_("Include data without dates"))
        self.keep_undated.setChecked(True)
        self.keep_undated.setToolTip(_("Also show data that gives no dates"))
        self.clear = push(_("Clear"), "link", _("Show data from every year"))
        # Translators: The word between the first and the last year of a range of years.
        years = hbox(self.start, quiet(_("to")), self.end, None)
        self.popover.content.addLayout(years)
        self.popover.content.addWidget(self.keep_undated)
        self.popover.content.addLayout(hbox(None, self.clear))
        self.clicked.connect(lambda: self.popover.open_at(self))
        self._quiet = False
        self.start.valueChanged.connect(self._edited)
        self.end.valueChanged.connect(self._edited)
        self.keep_undated.toggled.connect(self._edited)
        self.clear.clicked.connect(lambda: self.set_dates(None, emit=True))
        self._show_label()

    def dates(self) -> DateRange | None:
        """Return the chosen range, or None when it keeps everything."""
        chosen = DateRange(_year(self.start), _year(self.end), self.keep_undated.isChecked())
        return chosen if chosen.active else None

    def set_dates(self, dates: DateRange | None, *, emit: bool = False) -> None:
        """Show ``dates`` in the boxes. Only ``emit`` sends ``changed``."""
        self._quiet = True
        try:
            chosen = dates or DateRange()
            for box, year in ((self.start, chosen.start_year), (self.end, chosen.end_year)):
                box.setValue(box.minimum() if year is None else year)
            self.keep_undated.setChecked(chosen.keep_undated)
        finally:
            self._quiet = False
        self._show_label()
        if emit:
            self.changed.emit(self.dates())

    def _edited(self) -> None:
        if self._quiet:
            return
        start, end = _year(self.start), _year(self.end)
        if start is not None and end is not None and end < start:
            # The other box follows, so the range never runs backwards.
            other = self.end if self.sender() is self.start else self.start
            self._quiet = True
            other.setValue(start if other is self.end else end)
            self._quiet = False
        self._show_label()
        self.changed.emit(self.dates())

    def _show_label(self) -> None:
        dates = self.dates()
        style.set_look(self, "chip" if dates is None else "chip-on")
        self.clear.setEnabled(dates is not None)
        if dates is None:
            # Translators: A button that opens a choice of years.
            text = _("Dates")
            self.setText(f"{text}  {ARROW}")
            return
        label = dates.label() or _("dated only")
        # Translators: A button that shows the chosen years, such as "Dates: 2020-2024".
        text = _("Dates: {range}").format(range=label)
        self.setText(f"{text}  {ARROW}")
