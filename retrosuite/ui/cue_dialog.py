"""Fenster zum Bearbeiten von Cuesheets, GDI-Listen und Playlists."""

from __future__ import annotations

import os

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
)

from ..core import cueedit


class CueDialog(QDialog):
    """Text des Sets bearbeiten, prüfen und mit Sicherung speichern."""

    def __init__(self, path: str, parent=None):
        super().__init__(parent)
        self.path = path
        self.setWindowTitle(f"{os.path.basename(path)} bearbeiten")
        self.resize(760, 520)
        self.saved = False

        layout = QVBoxLayout(self)
        info = QLabel(
            f"{path}\nBeim Speichern bleibt die alte Fassung als "
            f"{os.path.basename(path)}.old erhalten."
        )
        info.setWordWrap(True)
        info.setObjectName("muted")
        layout.addWidget(info)

        self.editor = QPlainTextEdit()
        self.editor.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        try:
            self.editor.setPlainText(cueedit.read_text(path))
        except OSError as exc:
            self.editor.setPlainText(f"# nicht lesbar: {exc}")
        layout.addWidget(self.editor, 1)

        self.problems = QLabel()
        self.problems.setWordWrap(True)
        self.problems.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.problems)

        buttons = QHBoxLayout()
        self.btn_check = QPushButton("Prüfen")
        self.btn_check.clicked.connect(self.check)
        self.btn_fix = QPushButton("Pfade reparieren")
        self.btn_fix.setToolTip("Dateinamen an die tatsächliche Schreibweise im Ordner anpassen")
        self.btn_fix.clicked.connect(self.fix)
        buttons.addWidget(self.btn_check)
        buttons.addWidget(self.btn_fix)
        buttons.addStretch(1)
        layout.addLayout(buttons)

        box = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        box.accepted.connect(self.save)
        box.rejected.connect(self.reject)
        layout.addWidget(box)
        self.check()

    def text(self) -> str:
        return self.editor.toPlainText()

    def check(self) -> list[str]:
        """Probleme prüfen und anzeigen; gibt sie zurück."""
        found = cueedit.check(self.path, self.text())
        if found:
            self.problems.setText("✗ " + " · ".join(found[:6]))
            self.problems.setObjectName("blocked")
        else:
            self.problems.setText("✓ keine Probleme gefunden")
            self.problems.setObjectName("muted")
        self.problems.style().unpolish(self.problems)
        self.problems.style().polish(self.problems)
        return found

    def fix(self) -> None:
        """Schreibweise der Pfade anpassen und Ergebnis einsetzen."""
        fixed, changes = cueedit.fix_paths(self.path, self.text())
        self.editor.setPlainText(fixed)
        if changes:
            self.problems.setText("Angepasst: " + " · ".join(changes[:6]))
        else:
            self.problems.setText("Nichts anzupassen — alle Pfade passen schon")
        self.check()

    def save(self) -> bool:
        """Speichern (mit Sicherung); bei Problemen bleibt das Fenster offen."""
        found = self.check()
        blocking = [item for item in found if item.startswith(("fehlt:", "keine", "kündigt", "leer"))]
        if blocking:
            return False
        ok, message = cueedit.save(self.path, self.text())
        if not ok:
            self.problems.setText(f"✗ {message}")
            return False
        self.saved = True
        self.problems.setText(f"✓ {message}")
        self.accept()
        return True
