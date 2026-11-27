"""Reusable Qt widgets: target cards with inline options."""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QRadioButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from ..core.model import Option, Target


from ..i18n import tr

class OptionRow(QWidget):
    """One option of a target, rendered according to its kind."""

    def __init__(self, option: Option, value, platform: str | None = None, parent=None, state: str | None = None):
        super().__init__(parent)
        self.option = option
        layout = QHBoxLayout(self)
        layout.setContentsMargins(22, 0, 0, 0)
        layout.setSpacing(6)

        if option.kind == "bool":
            self.widget = QCheckBox(tr(option.label))
            self.widget.setChecked(bool(value))
            layout.addWidget(self.widget)
        elif option.kind == "choice":
            layout.addWidget(QLabel(tr(option.label)))
            self.widget = QComboBox()
            choices = list(option.choices_for(platform, state))
            # Anzeige übersetzt, Wert bleibt deutsch in itemData
            for wahl in choices:
                self.widget.addItem(tr(str(wahl)), str(wahl))
            current = str(value or option.default_for(platform, state) or "")
            if current in choices:
                self.widget.setCurrentIndex(choices.index(current))
            elif choices:
                self.widget.setCurrentIndex(0)
            layout.addWidget(self.widget)
            layout.addStretch(1)
        elif option.kind == "int":
            layout.addWidget(QLabel(tr(option.label)))
            self.widget = QSpinBox()
            self.widget.setRange(option.minimum, option.maximum)
            self.widget.setValue(int(value if value is not None else option.default))
            layout.addWidget(self.widget)
            layout.addStretch(1)
        else:
            layout.addWidget(QLabel(tr(option.label)))
            self.widget = QLineEdit(str(value or ""))
            self.widget.setPlaceholderText(tr(option.help))
            layout.addWidget(self.widget, 1)
            if option.key.endswith("_dir"):
                browse = QPushButton(tr("Wählen…"))
                browse.setAutoDefault(False)
                browse.clicked.connect(self._browse)
                layout.addWidget(browse)
        if option.help and option.kind != "text":
            self.widget.setToolTip(option.help)

    def _browse(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, tr("Ordner wählen"), self.widget.text() or "")
        if folder:
            self.widget.setText(folder)

    def value(self):
        if self.option.kind == "bool":
            return self.widget.isChecked()
        if self.option.kind == "int":
            return self.widget.value()
        if self.option.kind == "choice":
            return self.widget.currentData() or self.widget.currentText()
        return self.widget.text()


class TargetCard(QFrame):
    """A selectable target: label, description, availability and its options."""

    picked = Signal(str)
    checksum_requested = Signal(str)

    def __init__(
        self,
        target: Target,
        usable: bool,
        reason: str,
        values: dict,
        platform: str | None = None,
        parent=None,
        state: str | None = None,
    ):
        super().__init__(parent)
        self.target = target
        self.platform = platform
        self.setObjectName("targetCard")
        self.setFrameShape(QFrame.StyledPanel)
        self._rows: list[OptionRow] = []

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(4)

        header = QHBoxLayout()
        self.state = state
        self.radio = QRadioButton(tr(target.label_for(platform, state)))
        font = self.radio.font()
        font.setBold(True)
        self.radio.setFont(font)
        self.radio.setEnabled(usable)
        self.radio.toggled.connect(self._on_toggled)
        header.addWidget(self.radio)
        header.addStretch(1)
        badge = QLabel(tr(target.produces))
        badge.setObjectName("badge")
        self.badge = badge
        header.addWidget(badge)
        layout.addLayout(header)

        description = QLabel(tr(target.description))
        description.setWordWrap(True)
        description.setObjectName("muted")
        layout.addWidget(description)

        if not usable:
            status = QLabel("— " + tr(reason))
            status.setObjectName("blocked")
            status.setWordWrap(True)
            layout.addWidget(status)
        else:
            for option in target.options:
                # Auswahl mit nur einem Wert oder plattformfremde Option (z. B.
                # M3U-Playlist beim CD32) erscheint gar nicht erst
                if not option.visible_for(platform, state):
                    continue
                row = OptionRow(
                    option,
                    values.get(option.key, option.default_for(platform, state)),
                    platform=platform,
                    state=state,
                )
                self._rows.append(row)
                layout.addWidget(row)
        # only the selected target shows its options; keeps the panel calm
        self.set_expanded(False)

    def option_choices(self, key: str) -> tuple[str, ...]:
        for row in self._rows:
            if row.option.key == key and row.option.kind == "choice":
                combo = row.widget
                return tuple(str(combo.itemData(index) or combo.itemText(index)) for index in range(combo.count()))
        return ()

    def set_header_visible(self, sichtbar: bool) -> None:
        """Kopfzeile (Radio + Badge) ausblenden, wenn ein Dropdown das Ziel wählt."""
        self.radio.setVisible(sichtbar)
        self.badge.setVisible(sichtbar)

    def set_expanded(self, expanded: bool) -> None:
        for row in self._rows:
            row.setVisible(expanded)

    def _on_toggled(self, checked: bool) -> None:
        self.set_expanded(checked)
        if checked:
            self.picked.emit(self.target.id)
        self.setProperty("chosen", checked)
        self.style().unpolish(self)
        self.style().polish(self)

    def set_checked(self, checked: bool) -> None:
        self.radio.setChecked(checked)

    def is_checked(self) -> bool:
        return self.radio.isChecked()

    def options(self) -> dict:
        return {row.option.key: row.value() for row in self._rows}

    def set_option(self, key: str, value) -> None:
        for row in self._rows:
            if row.option.key != key:
                continue
            if row.option.kind == "bool":
                row.widget.setChecked(bool(value))
            elif row.option.kind == "int":
                row.widget.setValue(int(value))
            elif row.option.kind == "choice":
                index = row.widget.findData(str(value))
                if index >= 0:
                    row.widget.setCurrentIndex(index)
            else:
                row.widget.setText(str(value))
            return