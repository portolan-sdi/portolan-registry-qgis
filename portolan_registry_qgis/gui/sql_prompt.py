"""Ask before a saved project runs SQL that its author wrote."""

from __future__ import annotations

from qgis.gui import QgsCodeEditorSQL
from qgis.PyQt.QtCore import QSize
from qgis.PyQt.QtWidgets import QDialog, QDialogButtonBox, QLabel, QVBoxLayout, QWidget

from portolan_registry_qgis.core.i18n import _

PROMPT_SIZE = QSize(560, 360)


class SqlPrompt(QDialog):
    """Show the full custom SQL of a saved layer, and ask whether to run it."""

    def __init__(
        self,
        layer_name: str,
        sql: str,
        parent: QWidget | None = None,
        *,
        keep: str = "",
        download: bool = False,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(_("Run SQL from this project?"))
        self.resize(PROMPT_SIZE)
        layout = QVBoxLayout(self)
        text = _(
            "The layer {name} runs SQL that the author of this project wrote. "
            "The SQL can read files on this computer and send them to other hosts. "
            "Run it only if you trust the project."
        )
        if download:
            self.setWindowTitle(_("Run SQL from this folder?"))
            text = _(
                "The file {name} comes from SQL in the download record of this folder. "
                "The SQL can read files on this computer and send them to other hosts. "
                "Run it only if you trust the person who made the folder."
            )
        self.warning = QLabel(text.format(name=layer_name))
        self.warning.setWordWrap(True)
        layout.addWidget(self.warning)
        self.editor = QgsCodeEditorSQL()
        self.editor.setReadOnly(True)
        self.editor.setText(sql)
        layout.addWidget(self.editor, 1)
        self.buttons = QDialogButtonBox()
        self.run = self.buttons.addButton(_("Run SQL"), QDialogButtonBox.ButtonRole.AcceptRole)
        self.keep = self.buttons.addButton(
            keep or _("Keep empty layer"), QDialogButtonBox.ButtonRole.RejectRole
        )
        self.keep.setDefault(True)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)


def confirm_sql(
    layer_name: str,
    sql: str,
    parent: QWidget | None = None,
    *,
    keep: str = "",
    download: bool = False,
) -> bool:
    """Show the SQL of ``layer_name`` and return whether the user chose to run it.

    ``keep`` is the text of the button that runs nothing. ``download`` is
    True for the SQL of a file in a download folder.
    """
    prompt = SqlPrompt(layer_name, sql, parent, keep=keep, download=download)
    chosen: list[bool] = []
    prompt.accepted.connect(lambda: chosen.append(True))
    prompt.exec()
    return bool(chosen)
