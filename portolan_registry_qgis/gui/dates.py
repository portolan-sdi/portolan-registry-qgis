"""The Dates button: a popup that picks a range of years."""

from __future__ import annotations

from datetime import UTC, datetime

from qgis.PyQt.QtCore import pyqtSignal
from qgis.PyQt.QtWidgets import (
    QCheckBox,
    QFormLayout,
    QMenu,
    QPushButton,
    QSpinBox,
    QToolButton,
    QWidget,
    QWidgetAction,
)

from portolan_registry_qgis.core.dates import DateRange
from portolan_registry_qgis.core.i18n import _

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
    """A button that opens From, To, and "Keep undated data", and shows the range.

    ``changed`` emits the new ``DateRange``, or None when the range keeps everything.
    """

    changed = pyqtSignal(object)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.setToolTip(
            _(
                "Show only data from these years. Data that gives no dates stays, "
                "unless you clear Keep undated data."
            )
        )
        menu = QMenu(self)
        panel = QWidget(menu)
        form = QFormLayout(panel)
        self.start = _year_box()
        self.start.setToolTip(_("The first year to show"))
        self.end = _year_box()
        self.end.setToolTip(_("The last year to show"))
        self.keep_undated = QCheckBox(_("Keep undated data"))
        self.keep_undated.setChecked(True)
        self.keep_undated.setToolTip(_("Also show data that gives no dates"))
        self.clear = QPushButton(_("Clear"))
        self.clear.setToolTip(_("Show data from every year"))
        # Translators: The first year of a range of years.
        form.addRow(_("From"), self.start)
        # Translators: The last year of a range of years.
        form.addRow(_("To"), self.end)
        form.addRow(self.keep_undated)
        form.addRow(self.clear)
        action = QWidgetAction(menu)
        action.setDefaultWidget(panel)
        menu.addAction(action)
        self.setMenu(menu)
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
        if dates is None:
            # Translators: A button that opens a choice of years.
            self.setText(_("Dates…"))
            return
        label = dates.label() or _("dated only")
        # Translators: A button that shows the chosen years, such as "Dates: 2020-2024".
        self.setText(_("Dates: {range}").format(range=label))
