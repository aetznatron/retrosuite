"""Main window: library, target panel, queue and log."""
from __future__ import annotations

import json
import os
import sys
import queue as queue_module
import subprocess
import threading
import time

from PySide6.QtCore import QProcess, QSettings, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QAction, QActionGroup, QDesktopServices, QFontDatabase, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSplitter,
    QTabWidget,
    QPlainTextEdit,
    QTableWidget,
    QTableWidgetItem,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..plat import config_dir
from .. import APP_NAME, __version__
from .. import plat
from ..core import (
    cueedit,
    dat as dat_mod,
    detect,
    hashutil,
    inspect,
    journal,
    model,
    pipeline,
    profiles,
    ps3dec,
    ps3self,
    runner,
    toolfetch,
    tools,
)
from .cue_dialog import CueDialog
from ..i18n import LABELS, LANGUAGES, language, set_language, tr, translate_tree
from ..plat import cache_base
from .widgets import TargetCard

STYLESHEET = """
QFrame#targetCard { border: 1px solid palette(mid); border-radius: 8px; background: palette(base); }
QFrame#targetCard[chosen="true"] { border: 2px solid palette(highlight); }
QLabel#muted { color: palette(mid); }
QLabel#blocked { color: #9a6700; }
QLabel#badge { color: palette(mid); border: 1px solid palette(mid); border-radius: 6px; padding: 0px 6px; }
QLabel#headline { font-size: 16pt; font-weight: 600; }
QLabel#subhead { color: palette(mid); }
"""

CONFIG_PATH = os.environ.get("RETROSUITE_CONFIG") or os.path.join(config_dir(), "settings.json")

QUEUE_COLUMN_DEFAULTS = (260, 170, 100, 160, 340)
LIBRARY_COLUMN_DEFAULTS = (300, 165, 195, 90, 150)


class ToolsDialog(QDialog):
    """Werkzeugstatus — fehlende Werkzeuge lassen sich hier direkt holen.

    Der Dialog ruft den Installer auf, den ``install.sh`` nach ``$DATA/install.sh`` kopiert;
    er läuft als eigener Prozess, seine Ausgabe erscheint im Fenster.
    """

    def __init__(self, registry: tools.ToolRegistry, parent=None):
        super().__init__(parent)
        self.registry = registry
        self.runner: QProcess | None = None
        self._hints: list[str] = []
        self.setWindowTitle(tr("Werkzeugstatus"))
        self.resize(1100, 580)
        layout = QVBoxLayout(self)
        self.info = QLabel(
            tr(
                "Retro Suite ruft diese Programme auf. Fehlende Werkzeuge holt der Knopf rechts "
                "aus dem Netz oder baut sie — ohne root, Ablage in {path}."
            ).format(path=f"{tools.APP_DATA}/bin")
        )
        self.info.setWordWrap(True)
        layout.addWidget(self.info)

        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels([tr("Werkzeug"), tr("Status"), tr("Quelle"), tr("Pfad"), tr("Aktion")])
        kopf = self.table.horizontalHeader()
        kopf.setStretchLastSection(False)
        kopf.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        kopf.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        kopf.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        kopf.setSectionResizeMode(3, QHeaderView.Stretch)
        kopf.setSectionResizeMode(4, QHeaderView.Fixed)
        self.table.setColumnWidth(4, 140)
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        layout.addWidget(self.table, 3)

        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(5000)
        self.log.setFont(QFontDatabase.systemFont(QFontDatabase.FixedFont))
        self.log.hide()
        layout.addWidget(self.log, 2)

        buttons = QHBoxLayout()
        self.btn_install_missing = QPushButton(tr("Fehlende installieren"))
        self.btn_install_missing.clicked.connect(self.install_missing)
        self.btn_install_missing.setToolTip("Holt alle fehlenden Werkzeuge, die der Installer kennt")
        refresh = QPushButton(tr("Neu prüfen"))
        refresh.clicked.connect(self.reload)
        copy_cmd = QPushButton(tr("Befehl kopieren"))
        copy_cmd.clicked.connect(self._copy_hint)
        self.btn_close = QPushButton(tr("Schließen"))
        self.btn_close.clicked.connect(self.accept)
        buttons.addWidget(self.btn_install_missing)
        buttons.addWidget(refresh)
        buttons.addWidget(copy_cmd)
        buttons.addStretch(1)
        buttons.addWidget(self.btn_close)
        layout.addLayout(buttons)
        self.reload()

    # -- Aufbau ---------------------------------------------------------
    def reload(self) -> None:
        self.registry.refresh()
        self.table.setRowCount(0)
        self._hints: list[str] = []
        installer = self.registry.installer()
        fehlend = 0
        for tool in self.registry.tools.values():
            row = self.table.rowCount()
            self.table.insertRow(row)
            self.table.setItem(row, 0, QTableWidgetItem(tool.spec.label))
            status = QTableWidgetItem(tr(tool.status_text))
            status.setForeground(Qt.GlobalColor.darkGreen if tool.available else Qt.GlobalColor.darkYellow)
            self.table.setItem(row, 1, status)
            # Quelle: Text kurz, Link zum Projekt, Installationshinweis als Tooltip
            quelle = tool.spec.source_label or tool.spec.homepage or "—"
            link = QLabel()
            if tool.spec.homepage:
                link.setText(f'<a href="{tool.spec.homepage}">{quelle}</a>')
                link.setOpenExternalLinks(True)
                herkunft = tools.display_hint(tool.spec) or "über den Installer"
                link.setToolTip(f"{tool.spec.homepage}\n{herkunft}")
            else:
                link.setText(quelle)
                link.setToolTip(tools.display_hint(tool.spec))
            link.setContentsMargins(6, 0, 6, 0)
            self.table.setCellWidget(row, 2, link)
            self.table.setItem(row, 3, QTableWidgetItem(tool.path or "—"))
            self._hints.append(tools.display_hint(tool.spec) or "")
            knopf = QPushButton()
            ziel_pfad = f"{tools.APP_DATA}/bin"
            if tool.available:
                knopf.setText(tr("vorhanden"))
                knopf.setEnabled(False)
            elif plat.IS_WINDOWS and toolfetch.supported(tool.spec.id):
                fehlend += 1
                knopf.setText(tr("Installieren"))
                knopf.setToolTip(
                    tr("lädt {name} ohne root nach {pfad}").format(name=tool.spec.label, pfad=ziel_pfad)
                )
                knopf.clicked.connect(lambda _checked=False, tid=tool.spec.id: self.install([tid]))
            elif plat.IS_WINDOWS:
                knopf.setText(tr("nicht für Windows"))
                knopf.setToolTip(tools.display_hint(tool.spec) or tr("für Windows gibt es dieses Werkzeug nicht"))
                knopf.setEnabled(False)
            elif not tool.spec.install_id:
                # Nur über den Paketmanager zu haben (z. B. genisoimage)
                knopf.setText(tr("per Paketmanager"))
                knopf.setToolTip(tools.display_hint(tool.spec) or tr("kein automatischer Weg hinterlegt"))
                knopf.setEnabled(False)
            elif installer is None:
                knopf.setText(tr("Installer fehlt"))
                knopf.setToolTip(tr("install.sh aus dem Projekt einmal ausführen"))
                knopf.setEnabled(False)
            else:
                fehlend += 1
                knopf.setText(tr("Bauen") if tool.spec.builds else tr("Installieren"))
                taetigkeit = tr("baut") if tool.spec.builds else tr("holt")
                knopf.setToolTip(
                    tr("{was} {name} ohne root nach {pfad}").format(
                        was=taetigkeit, name=tool.spec.label, pfad=ziel_pfad
                    )
                )
                knopf.clicked.connect(lambda _checked=False, name=tool.spec.install_id: self.install([name]))
            self.table.setCellWidget(row, 4, knopf)
        self.btn_install_missing.setEnabled(fehlend > 0 and (installer is not None or plat.IS_WINDOWS))
        if installer is None and not plat.IS_WINDOWS:
            self.info.setText(self.info.text() + "  " + tr("Installer nicht gefunden — bitte ./install.sh im Projekt ausführen."))

    # -- Installation ---------------------------------------------------
    def install_missing(self) -> None:
        if plat.IS_WINDOWS:
            self.install(toolfetch.missing())
            return
        namen = sorted(
            {tool.spec.install_id for tool in self.registry.tools.values() if not tool.available and tool.spec.install_id}
        )
        self.install(namen)

    def install(self, namen: list[str]) -> None:
        namen = [name for name in dict.fromkeys(namen) if name]
        if not namen or self.runner is not None:
            return
        if plat.IS_WINDOWS:
            # Windows hat kein bash: die App startet sich selbst mit --install-tools
            programm = sys.executable
            argumente = ["--install-tools", *namen]
            befehl = f"{os.path.basename(programm)} {' '.join(argumente)}"
        else:
            installer = self.registry.installer()
            if not installer:
                return
            programm = "bash"
            argumente = [installer, "--tools", *namen]
            befehl = f"bash {installer} --tools {' '.join(namen)}"
        self.log.show()
        self.log.appendPlainText(f"$ {befehl}")
        self.runner = QProcess(self)
        self.runner.setProcessChannelMode(QProcess.MergedChannels)
        self.runner.readyReadStandardOutput.connect(self._read_output)
        self.runner.finished.connect(self._finished)
        self._set_busy(True)
        self.runner.start(programm, argumente)

    def _read_output(self) -> None:
        if self.runner is None:
            return
        text = bytes(self.runner.readAllStandardOutput()).decode("utf-8", "replace").rstrip()
        if text:
            self.log.appendPlainText(text)

    def _finished(self, code: int, _status) -> None:
        self.log.appendPlainText(f"— fertig (Rückgabewert {code})")
        self.runner = None
        self._set_busy(False)
        self.reload()

    def _set_busy(self, busy: bool) -> None:
        self.table.setEnabled(not busy)
        self.btn_install_missing.setEnabled(not busy and self.btn_install_missing.isEnabled())
        self.btn_close.setEnabled(not busy)
        if busy:
            self.log.appendPlainText("… läuft, Ausgabe folgt")

    def _copy_hint(self) -> None:
        row = self.table.currentRow()
        if row < 0 or row >= len(self._hints):
            return
        QApplication.clipboard().setText(self._hints[row])


class MainWindow(QMainWindow):
    def __init__(self, registry: tools.ToolRegistry):
        super().__init__()
        self.registry = registry
        # Einstellungen liegen als INI im Datenordner (portabel), nicht in der Registry
        self.settings = QSettings(os.path.join(config_dir(), "ui.ini"), QSettings.IniFormat)
        self.config = self._load_config()
        # Sprache: Umgebungsvariable (Tests) schlägt die Einstellung
        set_language(os.environ.get("RETROSUITE_LANGUAGE") or self.config.get("language") or None)
        self.sets: dict[str, model.MediaSet] = {}
        self.queue: list[model.Job] = []
        self.events: queue_module.Queue = queue_module.Queue()
        self.runner: runner.Runner | None = None
        self.restart_wanted = False
        self.restart_paths: list[str] = []
        self.current_set: model.MediaSet | None = None
        self.cards: list[TargetCard] = []
        self._done_sources: set[str] = set()
        self.checksum_row: QWidget | None = None
        self._checksum_queue: queue_module.Queue = queue_module.Queue()
        self.last_checksum_text = ""
        self.dat_row: QWidget | None = None
        self._dat_queue: queue_module.Queue = queue_module.Queue()
        self.dat_current = None  # geladenes core.dat.Dat
        self.last_dat_text = ""
        self.ps3_row: QWidget | None = None
        self._ps3_queue: queue_module.Queue = queue_module.Queue()
        self.last_ps3_text = ""

        self.setWindowTitle(f"{APP_NAME} {__version__}")
        self.setStyleSheet(STYLESHEET)
        self.resize(1300, 940)
        self._build_ui()
        self._build_menu()
        translate_tree(self)
        self._restore_column_widths()
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._drain_events)
        self._timer.start(100)

    # -- configuration ----------------------------------------------------
    def _load_config(self) -> dict:
        try:
            with open(CONFIG_PATH, encoding="utf-8") as handle:
                data = json.load(handle)
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save_config(self) -> None:
        self._save_current_options()
        self.config["queue_columns"] = [
            self.queue_table.columnWidth(index) for index in range(self.queue_table.columnCount())
        ]
        self.config["verify_after_run"] = self.verify_check.isChecked()
        self.config["library_columns"] = [
            self.library.columnWidth(index) for index in range(self.library.columnCount())
        ]
        try:
            os.makedirs(os.path.dirname(CONFIG_PATH), exist_ok=True)
            with open(CONFIG_PATH, "w", encoding="utf-8") as handle:
                json.dump(self.config, handle, indent=2, ensure_ascii=False)
        except OSError:
            pass

    def _option_values(self, target_id: str) -> dict:
        return self.config.setdefault("options", {}).setdefault(target_id, {})

    def _restore_column_widths(self) -> None:
        pairs = (
            (self.queue_table, "queue_columns", QUEUE_COLUMN_DEFAULTS),
            (self.library, "library_columns", LIBRARY_COLUMN_DEFAULTS),
        )
        for table, key, defaults in pairs:
            widths = self.config.get(key) or list(defaults)
            for index, width in enumerate(widths[: table.columnCount()]):
                try:
                    table.setColumnWidth(index, int(width))
                except (TypeError, ValueError):
                    continue

    def _save_current_options(self) -> None:
        for card in self.cards:
            if card.target.implemented:
                self._option_values(card.target.id).update(card.options())

    # -- layout -----------------------------------------------------------
    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        outer = QVBoxLayout(central)
        outer.setContentsMargins(12, 10, 12, 10)
        outer.setSpacing(8)
        self._build_header(outer)

        splitter = QSplitter(Qt.Orientation.Vertical)
        outer.addWidget(splitter, 1)
        top = QSplitter(Qt.Orientation.Horizontal)
        splitter.addWidget(top)
        top.addWidget(self._build_library_panel())
        top.addWidget(self._build_target_panel())
        top.setSizes([720, 500])
        self._build_queue_panel(splitter)
        self._build_status_bar()

    def _build_header(self, outer) -> None:
        """Kopfzeile: Titel, Profilauswahl, Werkzeugknopf und Hinweisleiste."""
        headline = QHBoxLayout()
        title = QLabel(APP_NAME)
        title.setObjectName("headline")
        subtitle = QLabel("Discs und ROMs erkennen, umwandeln, prüfen — ein Set nach dem anderen")
        subtitle.setObjectName("subhead")
        headline.addWidget(title)
        headline.addSpacing(10)
        headline.addWidget(subtitle)
        headline.addStretch(1)
        self.profile_box = QComboBox()
        self.profile_box.setMinimumWidth(180)
        self.profile_box.setToolTip("Gespeicherte Kombination aus Ziel und Optionen")
        self.profile_box.activated.connect(self._profile_chosen)
        headline.addWidget(self.profile_box)
        self.btn_profile_save = QPushButton("Profil speichern")
        self.btn_profile_save.setToolTip("Aktuelles Ziel mit seinen Optionen als Profil merken")
        self.btn_profile_save.clicked.connect(self.save_profile)
        self.btn_profile_save.setEnabled(False)
        headline.addWidget(self.btn_profile_save)
        outer.addLayout(headline)

        # Aktuelles Set: gehörte früher über die Zielkarten, sitzt jetzt in der Kopfzeile,
        # damit beide Spalten auf gleicher Höhe beginnen.
        self.set_info = QLabel()
        self.set_info.setObjectName("subhead")
        self.set_info.setWordWrap(True)
        self.set_info.hide()
        outer.addWidget(self.set_info)


    def _build_library_panel(self) -> QWidget:
        """Linke Hälfte: Bibliothek mit Knopfleiste und Hinweis."""
        library_box = QWidget()
        library_layout = QVBoxLayout(library_box)
        library_layout.setContentsMargins(0, 0, 0, 0)
        library_layout.setSpacing(6)
        lib_bar = QHBoxLayout()
        self.btn_add_files = QPushButton("Dateien hinzufügen")
        self.btn_add_files.clicked.connect(self.choose_files)
        self.btn_add_folder = QPushButton("Ordner hinzufügen")
        self.btn_add_folder.clicked.connect(self.choose_folder)
        self.btn_move_up = QPushButton("▲")
        self.btn_move_up.setToolTip("Auswahl nach oben (Playlist-Reihenfolge)")
        self.btn_move_up.setFixedWidth(34)
        self.btn_move_up.clicked.connect(lambda: self.move_selected(-1))
        self.btn_move_down = QPushButton("▼")
        self.btn_move_down.setToolTip("Auswahl nach unten (Playlist-Reihenfolge)")
        self.btn_move_down.setFixedWidth(34)
        self.btn_move_down.clicked.connect(lambda: self.move_selected(1))
        self.btn_remove_set = QPushButton("Entfernen")
        self.btn_remove_set.clicked.connect(self.remove_selected_sets)
        self.btn_clear_library = QPushButton("Leeren")
        self.btn_clear_library.setToolTip("Alle Sets aus der Bibliothek entfernen")
        self.btn_clear_library.clicked.connect(self.clear_library)
        lib_bar.addWidget(self.btn_add_files)
        lib_bar.addWidget(self.btn_add_folder)
        lib_bar.addWidget(self.btn_move_up)
        lib_bar.addWidget(self.btn_move_down)
        lib_bar.addStretch(1)
        lib_bar.addWidget(self.btn_remove_set)
        lib_bar.addWidget(self.btn_clear_library)
        library_layout.addLayout(lib_bar)

        self.library = QTreeWidget()
        self.library.setColumnCount(5)
        self.library.setHeaderLabels(["Set", "Plattform", "Format", "Größe", "Zustand"])
        for index, width in enumerate(LIBRARY_COLUMN_DEFAULTS):
            self.library.setColumnWidth(index, width)
        self.library.setAlternatingRowColors(True)
        self.library.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.library.setDragDropMode(QAbstractItemView.DropOnly)
        self.library.itemSelectionChanged.connect(self._on_selection_changed)
        self.library.setAcceptDrops(True)
        self.library.dragEnterEvent = self._drag_enter
        self.library.dropEvent = self._drop
        library_layout.addWidget(self.library, 1)
        hint = QLabel("Dateien oder Ordner hierher ziehen · erkannt wird am Inhalt, nicht an der Endung")
        hint.setObjectName("muted")
        hint.setWordWrap(True)
        library_layout.addWidget(hint)
        return library_box

    def _build_target_panel(self) -> QWidget:
        """Rechte Hälfte: Karten für das Ziel, Prüfsummen- und DAT-Zeile, Aktionsleiste."""
        targets_box = QWidget()
        targets_layout = QVBoxLayout(targets_box)
        targets_layout.setContentsMargins(0, 0, 0, 0)
        targets_layout.setSpacing(6)
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        # Reiter 1: nur konvertieren — ein Auswahlfeld, darunter die Karte des Ziels
        self.convert_page = QWidget()
        page_layout = QVBoxLayout(self.convert_page)
        page_layout.setContentsMargins(0, 0, 0, 0)
        page_layout.setSpacing(6)
        pick_row = QHBoxLayout()
        pick_row.setSpacing(8)
        self.convert_pick = QComboBox()
        self.convert_pick.setMinimumWidth(280)
        self.convert_pick.setToolTip("Ziel für das ausgewählte Set — die Karte darunter zeigt nur dessen Optionen")
        self.convert_pick.currentIndexChanged.connect(self._on_convert_pick)
        pick_row.addWidget(self.convert_pick, 1)
        page_layout.addLayout(pick_row)
        self.target_inner = QWidget()
        self.target_layout = QVBoxLayout(self.target_inner)
        self.target_layout.setContentsMargins(2, 2, 2, 2)
        self.target_layout.setSpacing(6)
        self.target_layout.addStretch(1)
        self.target_scroll = QScrollArea()
        self.target_scroll.setWidgetResizable(True)
        self.target_scroll.setWidget(self.target_inner)
        page_layout.addWidget(self.target_scroll, 1)
        self.tabs.addTab(self.convert_page, "Konvertieren")
        # Reiter 2: packen, Prüfsummen, DAT, Playlists — alles, was nicht umwandelt
        self.tools_inner = QWidget()
        self.tools_layout = QVBoxLayout(self.tools_inner)
        self.tools_layout.setContentsMargins(2, 2, 2, 2)
        self.tools_layout.setSpacing(6)
        self.checksum_row = self._build_checksum_row()
        self.dat_row = self._build_dat_row()
        self.ps3_row = self._build_ps3_row()
        self.tools_layout.addWidget(self.checksum_row)
        self.tools_layout.addWidget(self.dat_row)
        self.tools_layout.addWidget(self.ps3_row)
        self.tools_layout.addStretch(1)
        self.tools_scroll = QScrollArea()
        self.tools_scroll.setWidgetResizable(True)
        self.tools_scroll.setWidget(self.tools_inner)
        self.tools_page = QWidget()
        tools_page_layout = QVBoxLayout(self.tools_page)
        tools_page_layout.setContentsMargins(0, 0, 0, 0)
        tools_page_layout.setSpacing(6)
        # Cuesheet/Playlist bearbeiten gehört zu den Werkzeugen, nicht zur Konvertierung
        self.btn_cue = QPushButton("Cue/M3U bearbeiten")
        self.btn_cue.setToolTip("Cuesheet, GDI-Liste oder Playlist prüfen und bearbeiten")
        self.btn_cue.clicked.connect(self.edit_cue)
        self.btn_cue.setEnabled(False)
        cue_row = QHBoxLayout()
        cue_row.setSpacing(6)
        cue_row.addWidget(self.btn_cue)
        cue_row.addStretch(1)
        tools_page_layout.addLayout(cue_row)
        tools_page_layout.addWidget(self.tools_scroll, 1)
        self.tabs.addTab(self.tools_page, "Extras")
        targets_layout.addWidget(self.tabs, 1)
        action_bar = QHBoxLayout()
        self.verify_check = QCheckBox("Nach dem Lauf prüfen")
        self.verify_check.setChecked(bool(self.config.get("verify_after_run", True)))
        self.verify_check.setToolTip(
            "Abschalten spart bei großen Discs die halbe Laufzeit, dann wird das Ergebnis "
            "nicht kontrolliert"
        )
        action_bar.addWidget(self.verify_check)
        self.btn_enqueue = QPushButton("In Warteschlange")
        self.btn_enqueue.setDefault(True)
        self.btn_enqueue.clicked.connect(self.enqueue)
        self.btn_enqueue.setEnabled(False)
        action_bar.addWidget(self.btn_enqueue)
        self.btn_inspect = QPushButton("Inhalt ansehen")
        self.btn_inspect.setToolTip(
            "Inhalt des ausgewählten Sets als Textdokument öffnen (ohne Entpacken)"
        )
        self.btn_inspect.clicked.connect(self.open_listing)
        self.btn_inspect.setEnabled(False)
        action_bar.addWidget(self.btn_inspect)
        self.skip_done_check = QCheckBox("Erledigte überspringen")
        self.skip_done_check.setToolTip(
            "Sätze, die laut Verlauf schon fertig umgewandelt sind, nicht erneut einreihen"
        )
        action_bar.addWidget(self.skip_done_check)
        action_bar.addStretch(1)
        targets_layout.addLayout(action_bar)
        return targets_box

    def _build_queue_panel(self, splitter) -> None:
        """Untere Hälfte: Warteschlange links, Protokoll rechts."""
        # bottom: queue + log
        bottom = QSplitter(Qt.Orientation.Horizontal)
        splitter.addWidget(bottom)

        queue_box = QWidget()
        queue_layout = QVBoxLayout(queue_box)
        queue_layout.setContentsMargins(0, 0, 0, 0)
        queue_bar = QHBoxLayout()
        queue_bar.addWidget(QLabel("Aufträge & Verlauf"))
        queue_bar.addStretch(1)
        self.btn_start = QPushButton("Starten")
        self.btn_start.clicked.connect(self.start_queue)
        self.btn_stop = QPushButton("Stoppen")
        self.btn_stop.clicked.connect(self.stop_queue)
        self.btn_stop.setEnabled(False)
        self.btn_journal = QPushButton("Verlauf")
        self.btn_journal.setToolTip("Was bisher erledigt wurde: wann, welche Datei, wohin, wie groß")
        self.btn_journal.clicked.connect(self.open_journal)
        self.btn_resume = QPushButton("Aus Verlauf fortsetzen")
        self.btn_resume.setToolTip(
            "Alle Sätze einreihen, die laut Verlauf noch nicht fertig sind — mit dem Ziel und den "
            "Optionen ihres letzten Laufs"
        )
        self.btn_resume.clicked.connect(self.resume_from_journal)
        self.btn_dry = QPushButton("Trockenlauf")
        self.btn_dry.setToolTip(
            "Prüft alle offenen Aufträge, ohne etwas zu schreiben: Platz, vorhandene Ziele, Werkzeuge"
        )
        self.btn_dry.clicked.connect(self.dry_run)
        self.btn_remove_job = QPushButton("Entfernen")
        self.btn_remove_job.clicked.connect(self.remove_queue_rows)
        self.btn_clear_queue = QPushButton("Leeren")
        self.btn_clear_queue.clicked.connect(self.clear_queue)
        queue_bar.addWidget(self.btn_journal)
        queue_bar.addWidget(self.btn_resume)
        queue_bar.addWidget(self.btn_dry)
        queue_bar.addWidget(self.btn_start)
        queue_bar.addWidget(self.btn_stop)
        queue_bar.addWidget(self.btn_remove_job)
        queue_bar.addWidget(self.btn_clear_queue)
        queue_layout.addLayout(queue_bar)

        self.queue_table = QTableWidget(0, 5)
        self.queue_table.setHorizontalHeaderLabels(["Set", "Ziel", "Status", "Fortschritt", "Detail"])
        header = self.queue_table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.Interactive)
        header.setStretchLastSection(False)
        for index, width in enumerate(QUEUE_COLUMN_DEFAULTS):
            self.queue_table.setColumnWidth(index, width)
        self.queue_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.queue_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        queue_layout.addWidget(self.queue_table, 1)

        bottom.addWidget(queue_box)

        log_box = QWidget()
        log_layout = QVBoxLayout(log_box)
        log_layout.setContentsMargins(0, 0, 0, 0)
        log_head = QHBoxLayout()
        log_head.addWidget(QLabel("Protokoll"))
        log_head.addStretch(1)
        clear_log = QPushButton("Leeren")
        clear_log.clicked.connect(lambda: self.log_view.clear())
        log_head.addWidget(clear_log)
        log_layout.addLayout(log_head)
        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(5000)
        self.log_view.setFont(QFontDatabase.systemFont(QFontDatabase.FixedFont))
        log_layout.addWidget(self.log_view, 1)
        bottom.addWidget(log_box)
        bottom.setSizes([700, 500])

    def _build_status_bar(self) -> None:
        """Fußleiste: Zustand, Gesamtfortschritt und Werkzeugstand."""
        self.overall = QProgressBar()
        self.overall.setMaximumWidth(240)
        self.overall.setRange(0, 1000)
        self.overall.setValue(0)
        self.overall.setTextVisible(True)
        self.overall.setFormat("%p %")
        self.status_label = QLabel("Bereit.")
        self.statusBar().addWidget(self.status_label, 1)
        self.statusBar().addPermanentWidget(self.overall)

    def _build_menu(self) -> None:
        menu = self.menuBar()
        file_menu = menu.addMenu("&Datei")
        act_files = QAction("Dateien hinzufügen…", self)
        act_files.setShortcut(QKeySequence.Open)
        act_files.triggered.connect(self.choose_files)
        file_menu.addAction(act_files)
        act_folder = QAction("Ordner hinzufügen…", self)
        act_folder.setShortcut(QKeySequence("Ctrl+Shift+O"))
        act_folder.triggered.connect(self.choose_folder)
        file_menu.addAction(act_folder)
        file_menu.addSeparator()
        act_quit = QAction("Beenden", self)
        act_quit.setShortcut(QKeySequence.Quit)
        act_quit.triggered.connect(self.close)
        file_menu.addAction(act_quit)

        file_menu.addAction("Prüfsumme der Datei anzeigen …", lambda: self.show_checksum("SHA-256"))
        tools_menu = menu.addMenu("&Konfiguration")
        act_tools = QAction(tr("Werkzeugstatus…"), self)
        act_tools.triggered.connect(self.open_tools)
        tools_menu.addAction(act_tools)
        act_keydir = QAction(tr("PS3-Schlüsselordner…"), self)
        act_keydir.triggered.connect(self.choose_key_dir)
        tools_menu.addAction(act_keydir)

        # Sprache: Umschalten baut das Fenster neu auf (die Bibliothek wird mitgenommen)
        lang_menu = tools_menu.addMenu(tr("Sprache"))
        gruppe = QActionGroup(self)
        gruppe.setExclusive(True)
        for code in LANGUAGES:
            eintrag = QAction(LABELS[code], self)
            eintrag.setCheckable(True)
            eintrag.setChecked(code == language())
            eintrag.triggered.connect(lambda _checked=False, k=code: self.change_language(k))
            gruppe.addAction(eintrag)
            lang_menu.addAction(eintrag)

        # Starten/Stoppen ohne Menü: die Kürzel bleiben als Kurzbefehle am Fenster
        QShortcut(QKeySequence("F5"), self, activated=self.start_queue)
        QShortcut(QKeySequence("Shift+F5"), self, activated=self.stop_queue)

        help_menu = menu.addMenu("&Hilfe")
        act_about = QAction(f"Über {APP_NAME}", self)
        act_about.triggered.connect(self.show_about)
        help_menu.addAction(act_about)

    # -- tools ------------------------------------------------------------
    def open_tools(self) -> None:
        dialog = ToolsDialog(self.registry, self)
        dialog.exec()

    def change_language(self, code: str) -> None:
        """Sprache wechseln: Einstellung speichern und das Fenster neu aufbauen."""
        if code == language():
            return
        self.config["language"] = code
        self._save_config()
        self.restart_wanted = True
        self.restart_paths = [satz.primary for satz in self.sets.values()]
        QApplication.quit()

    def show_about(self) -> None:
        QMessageBox.about(
            self,
            f"Über {APP_NAME}",
            f"<b>{APP_NAME} {__version__}</b><br>"
            "Universelles Werkzeug für Disc- und Image-Formate.<br><br>"
            "Xbox (XISO) ist eingebaut; CHD, CSO/ZSO, RVZ, PBP und WBFS folgen.<br>"
            "Ausführende Programme: extract-xiso, chdman, maxcso, dolphin-tool, wit, xorriso …",
        )

    # -- library ----------------------------------------------------------
    @staticmethod
    def file_filters() -> str:
        """Filter für „Dateien öffnen" — ROM-Endungen aus der Erkennung, nicht von Hand.

        Eine fest eingetragene Liste ist schon zweimal hinter den Formaten hergelaufen
        (`.snes`, `.smd`, `.bs` fehlten). `.bin` steht in beiden Listen: rohe Disc-Abbilder
        sind damit sichtbar, und Mega-Drive-Module im selben Format auch.
        """
        disc_suffixes = (
            "*.iso *.xiso *.chd *.cso *.zso *.pbp *.rvz *.wia *.gcz *.wbfs *.cue *.gdi *.m3u *.bin"
        )
        rom_suffixes = " ".join(
            "*" + suffix for suffix in sorted(detect.ROM_PLATFORM_BY_SUFFIX) if suffix != ".bin"
        )
        rom_suffixes = (rom_suffixes + " *.bin").strip()
        archive_suffixes = "*.zip *.7z *.rar"
        # Reihenfolge erhalten, Dopplungen (z. B. *.bin) entfernen
        alle = " ".join(
            dict.fromkeys((disc_suffixes + " " + archive_suffixes + " " + rom_suffixes).split())
        )
        # Erster Eintrag ist die Vorauswahl im Dialog
        return ";;".join(
            (
                f"Images und ROMs ({alle})",
                f"Images ({disc_suffixes})",
                f"ROMs ({rom_suffixes})",
                "Alle Dateien (*)",
            )
        )

    def choose_files(self) -> None:
        filters = self.file_filters()
        paths, _ = QFileDialog.getOpenFileNames(
            self,
            "Dateien öffnen",
            self.config.get("last_dir", ""),
            filters,
        )
        if paths:
            self.config["last_dir"] = os.path.dirname(paths[0])
            self.add_paths(paths)

    def choose_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Ordner auswählen", self.config.get("last_dir", ""))
        if folder:
            self.config["last_dir"] = folder
            self.add_paths([folder])

    def add_paths(self, paths: list[str]) -> None:
        found = model.sets_from_paths(paths)
        added = 0
        for media_set in found:
            if media_set.uid in self.sets:
                continue
            self.sets[media_set.uid] = media_set
            added += 1
        self._refresh_library()
        self.status_label.setText(
            tr("{added} Set(s) hinzugefügt — {total} in der Bibliothek.").format(
                added=added, total=len(self.sets)
            )
        )
        for media_set in found:
            if media_set.detection and media_set.detection.note:
                self._append_log(f"! {media_set.name}: {media_set.detection.note}")

    def _refresh_done_states(self) -> None:
        """Nur die Zustandsspalte neu schreiben — ohne Auswahl zu verlieren."""
        self._refresh_done_sources()
        for index in range(self.library.topLevelItemCount()):
            item = self.library.topLevelItem(index)
            uid = item.data(0, Qt.UserRole)
            media_set = self.sets.get(uid)
            if media_set is None:
                continue
            if media_set.primary in self._done_sources:
                item.setText(4, "erledigt (Verlauf)")
                item.setForeground(4, Qt.GlobalColor.darkGreen)
            elif media_set.issues:
                item.setText(4, media_set.localizable_issues())
                item.setForeground(4, Qt.GlobalColor.darkYellow)
            else:
                item.setText(4, "ok")
                item.setForeground(4, Qt.GlobalColor.black)

    def _refresh_done_sources(self) -> None:
        """Quellen, die laut Verlauf schon fertig sind (für „Erledigte überspringen")."""
        try:
            self._done_sources = journal.completed_sources()
        except Exception:  # noqa: BLE001 - Journal ist Beiwerk
            self._done_sources = set()

    def _refresh_library(self) -> None:
        self._refresh_done_sources()
        self.library.blockSignals(True)
        self.library.clear()
        for media_set in self.sets.values():
            size_text = model.human_size(media_set.size) if media_set.size else "—"
            if media_set.primary in self._done_sources:
                state = "erledigt (Verlauf)"
            elif media_set.issues:
                state = media_set.localizable_issues()
            else:
                state = "ok"
            item = QTreeWidgetItem([media_set.name, media_set.platform_label, media_set.format_label, size_text, state])
            item.setData(0, Qt.UserRole, media_set.uid)
            if media_set.issues:
                item.setForeground(4, Qt.GlobalColor.darkYellow)
            self.library.addTopLevelItem(item)
            for ref in media_set.files[1:]:
                child = QTreeWidgetItem(["", "", os.path.basename(ref.path), model.human_size(ref.size), ""])
                item.addChild(child)
        self.library.blockSignals(False)
        if self.library.topLevelItemCount():
            self.library.setCurrentItem(self.library.topLevelItem(0))
        else:
            self._clear_targets()

    def move_selected(self, offset: int) -> None:
        """Verschiebt die ausgewählten Sets um eine Position (Pfeiltasten)."""
        selected = {
            item.data(0, Qt.UserRole)
            for item in self.library.selectedItems()
            if item.parent() is None
        }
        if not selected:
            return
        count = self.library.topLevelItemCount()
        indices = range(count) if offset < 0 else range(count - 1, -1, -1)
        for index in list(indices):
            item = self.library.topLevelItem(index)
            target = index + offset
            if item is None or item.data(0, Qt.UserRole) not in selected:
                continue
            if target < 0 or target >= count:
                continue
            neighbour = self.library.topLevelItem(target)
            if neighbour is not None and neighbour.data(0, Qt.UserRole) in selected:
                continue
            taken = self.library.takeTopLevelItem(index)
            self.library.insertTopLevelItem(target, taken)
            taken.setSelected(True)
        self._update_enqueue_label()

    def clear_library(self) -> None:
        if not self.sets:
            self.status_label.setText("Bibliothek ist bereits leer.")
            return
        removed = len(self.sets)
        self.sets.clear()
        self.current_set = None
        self.library.clear()
        self.set_info.hide()
        self._clear_targets()
        self.btn_inspect.setEnabled(False)
        self.status_label.setText(f"Bibliothek geleert ({removed} Set(s) entfernt).")
        self._update_enqueue_label()

    def remove_selected_sets(self) -> None:
        for item in self.library.selectedItems():
            if item.parent() is None:
                self.sets.pop(item.data(0, Qt.UserRole), None)
        self._refresh_library()

    def _drag_enter(self, event) -> None:
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def _drop(self, event) -> None:
        if event.source() is self.library:
            event.ignore()
            return
        paths = [url.toLocalFile() for url in event.mimeData().urls() if url.toLocalFile()]
        if paths:
            self.add_paths(paths)
            event.acceptProposedAction()

    # -- targets ----------------------------------------------------------
    def _build_checksum_row(self) -> QWidget:
        """Prüfsummen-Zeile unter allen Zielkarten (einmal anlegen, immer sichtbar)."""
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(10, 6, 10, 6)
        label = QLabel("Prüfsumme erstellen")
        layout.addWidget(label)
        self.hash_box = QComboBox()
        self.hash_box.addItems(["SHA-256", "SHA-1", "MD5", "CRC32"])
        self.hash_box.setToolTip("Verfahren für die Prüfsumme")
        layout.addWidget(self.hash_box)
        self.btn_checksum = QPushButton("Anzeigen")
        self.btn_checksum.setToolTip(
            "Prüfsumme der ausgewählten Datei jetzt berechnen — ohne Konvertierung, Ergebnis im Verlauf"
        )
        self.btn_checksum.clicked.connect(lambda: self.show_checksum(self.hash_box.currentText()))
        self.btn_checksum.setEnabled(False)
        layout.addWidget(self.btn_checksum)
        layout.addStretch(1)
        return row

    def _build_ps3_row(self) -> QWidget:
        """PS3-EBOOT-Zeile — nur sichtbar, solange ein PS3-Image ausgewählt ist.

        Der Schlüsselordner steht in der Konfiguration („PS3-Schlüsselordner…"),
        nicht in der Zeile.
        """
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(10, 0, 10, 6)
        layout.setSpacing(6)
        layout.addWidget(QLabel("PS3-EBOOT"))
        self.btn_ps3 = QPushButton("Prüfen")
        self.btn_ps3.setToolTip(
            "EBOOT.BIN im ausgewählten PS3-ISO lesen: SELF (verschlüsselt) oder schon ELF — "
            "ohne das Image zu entpacken, Ergebnis im Verlauf"
        )
        self.btn_ps3.clicked.connect(self.check_ps3_eboot)
        self.btn_ps3.setEnabled(False)
        layout.addWidget(self.btn_ps3)
        self.btn_ps3_dec = QPushButton("Entschlüsseln…")
        self.btn_ps3_dec.setToolTip(
            "ISO mit dem gefundenen Disc-Key entschlüsseln (PS3Dec) — das Original bleibt "
            "unangetastet, das Ergebnis heißt '<Spiel> (entschlüsselt).iso'"
        )
        self.btn_ps3_dec.clicked.connect(self.decrypt_ps3)
        self.btn_ps3_dec.setEnabled(False)
        layout.addWidget(self.btn_ps3_dec)
        layout.addStretch(1)
        row.setVisible(False)
        return row

    def choose_key_dir(self) -> None:
        start = str(self.config.get("key_dir") or self.config.get("last_dir") or "")
        folder = QFileDialog.getExistingDirectory(self, "Ordner mit den PS3-Schlüsseldateien", start)
        if not folder:
            return
        self.config["key_dir"] = folder
        self._save_config()
        count = len(ps3self.key_files(folder))
        self.status_label.setText(f"Schlüsselordner gesetzt: {count} .dkey-Dateien")
        self._append_log(f"Schlüsselordner: {folder} ({count} .dkey-Dateien)")

    def check_ps3_eboot(self) -> None:
        """EBOOT-Kopf des ausgewählten PS3-Images lesen (kein Entpacken, kein Schreiben)."""
        media_set = self.current_set
        if media_set is None:
            self.status_label.setText("Erst ein PS3-Image aus der Bibliothek auswählen.")
            return
        path = media_set.primary
        if not os.path.isfile(path):
            self.status_label.setText(f"Nicht lesbar: {path}")
            return
        key_dir = str(self.config.get("key_dir") or "")
        self.status_label.setText("PS3-EBOOT wird gelesen …")
        self._append_log(f"PS3-EBOOT: {os.path.basename(path)}")
        box = self._ps3_queue

        def work() -> None:
            try:
                _info, text = ps3self.probe_image(path, key_dir)
            except Exception as error:  # noqa: BLE001 - Meldung statt Absturz
                text = f"{os.path.basename(path)}: Fehler beim Lesen ({type(error).__name__}: {error})"
            box.put(("line", text))

        threading.Thread(target=work, name="ps3-eboot", daemon=True).start()

    def decrypt_ps3(self) -> None:
        """ISO über PS3Dec entschlüsseln — Original bleibt, Ausgabe daneben."""
        media_set = self.current_set
        if media_set is None or not media_set.primary:
            self.status_label.setText("Erst ein PS3-Image aus der Bibliothek auswählen.")
            return
        if getattr(self, "_ps3_job", None) is not None:
            self.status_label.setText("Es läuft schon eine Entschlüsselung.")
            return
        iso = media_set.primary
        binary = self.registry.path("ps3dec")
        if not binary:
            self.status_label.setText(
                "ps3dec fehlt — Konfiguration → Werkzeugstatus → ps3dec installieren"
            )
            self._append_log("ps3dec fehlt: Konfiguration → Werkzeugstatus → Installieren")
            return
        key_dir = str(self.config.get("key_dir") or "")
        self.status_label.setText(f"Prüfe {os.path.basename(iso)} …")
        encrypted, why = ps3dec.looks_encrypted(iso)
        if not encrypted:
            self.status_label.setText(f"Nichts zu entschlüsseln: {why}")
            self._append_log(f"{os.path.basename(iso)}: {why}")
            return
        start = str(self.config.get("ps3_out_dir") or os.path.dirname(iso) or "")
        out_dir = QFileDialog.getExistingDirectory(
            self, "Zielordner für das entschlüsselte ISO", start
        )
        if not out_dir:
            return
        job = ps3dec.plan(iso, key_dir, out_dir)
        if not job.ok and "kein Schlüssel" in job.blocked:
            # Kein Namens-Treffer: Schlüsseldatei von Hand wählen (z. B. andere Edition)
            chosen, _filter = QFileDialog.getOpenFileName(
                self,
                "Disc-Key wählen (.dkey)",
                key_dir or start,
                "Disc-Key (*.dkey);;Alle Dateien (*)",
            )
            if not chosen:
                self.status_label.setText(job.blocked)
                return
            job = ps3dec.plan(iso, key_dir, out_dir, key_file=chosen)
        if not job.ok:
            self.status_label.setText(job.blocked)
            self._append_log(job.blocked)
            return
        self.config["ps3_out_dir"] = out_dir
        self._save_config()
        box = self._ps3_queue
        self._ps3_job = job
        self.status_label.setText(f"Entschlüsseln: {os.path.basename(iso)} …")
        self._append_log(f"Entschlüsseln mit ps3dec: {job.note}")

        def work() -> None:
            try:
                process = subprocess.Popen(
                    ps3dec.command(binary, job),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    bufsize=1,
                    **plat.start_kwargs(),
                )
            except OSError as error:
                box.put(("done", (False, f"ps3dec nicht startbar: {error}")))
                return
            assert process.stdout is not None
            for line in process.stdout:
                text = line.strip()
                if text:
                    box.put(("line", text))
            code = process.wait()
            if code != 0:
                box.put(("done", (False, f"ps3dec endete mit Code {code}")))
                return
            ok, text = ps3dec.verify(job)
            box.put(("done", (ok, text)))

        threading.Thread(target=work, name="ps3dec", daemon=True).start()

    def _poll_ps3(self) -> None:
        job = getattr(self, "_ps3_job", None)
        if job is not None:
            share = ps3dec.progress(job)
            if share is not None:
                self.status_label.setText(
                    f"Entschlüsseln: {os.path.basename(job.source)} — {share * 100:.0f} %"
                )
        while True:
            try:
                kind, payload = self._ps3_queue.get_nowait()
            except queue_module.Empty:
                return
            if kind == "line":
                self.last_ps3_text = payload
                self._append_log(f"  {payload}")
            elif kind == "done":
                self._ps3_job = None
                ok, text = payload
                self.last_ps3_text = text
                self._append_log(f"  {'ok' if ok else 'FEHLER'}: {text}")
                self.status_label.setText(("Fertig: " if ok else "Fehlgeschlagen: ") + text)

    def _build_dat_row(self) -> QWidget:
        """DAT-Prüfung als eigene Zeile unter der Prüfsummen-Zeile."""
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(10, 0, 10, 6)
        layout.addWidget(QLabel("DAT-Prüfung"))
        self.btn_dat_choose = QPushButton("DAT wählen…")
        self.btn_dat_choose.setToolTip(
            "NoIntro-DAT laden (Logiqx-XML oder clrmamepro) — auch aus einem ZIP"
        )
        self.btn_dat_choose.clicked.connect(self.choose_dat)
        layout.addWidget(self.btn_dat_choose)
        self.dat_label = QLabel(self._dat_caption())
        self.dat_label.setObjectName("muted")
        layout.addWidget(self.dat_label)
        self.btn_dat_check = QPushButton("Prüfen")
        self.btn_dat_check.setToolTip(
            "Ausgewählte Sätze (ohne Auswahl: die ganze Bibliothek) gegen das DAT prüfen — "
            "Ergebnis als Textdokument"
        )
        self.btn_dat_check.clicked.connect(self.check_dat)
        self.btn_dat_check.setEnabled(bool(self.dat_current))
        layout.addWidget(self.btn_dat_check)
        layout.addStretch(1)
        return row

    def _dat_caption(self) -> str:
        if self.dat_current is not None:
            return self.dat_current.label
        path = str(self.config.get("dat_path") or "")
        return os.path.basename(path) if path else "kein DAT geladen"

    def choose_dat(self) -> None:
        """DAT-Datei auswählen, laden und den Pfad merken."""
        start = os.path.dirname(str(self.config.get("dat_path") or "")) or self.config.get("last_dir", "")
        path, _filter = QFileDialog.getOpenFileName(
            self,
            "DAT-Datei wählen",
            start,
            "DAT-Dateien (*.dat *.xml *.zip);;Alle Dateien (*)",
        )
        if not path:
            return
        try:
            loaded = dat_mod.load(path)
        except Exception as exc:  # noqa: BLE001 - Meldung statt Absturz
            self.status_label.setText(f"DAT nicht lesbar: {exc}")
            return
        self.dat_current = loaded
        self.config["dat_path"] = path
        self._save_config()
        self.dat_label.setText(loaded.label)
        self.btn_dat_check.setEnabled(True)
        self._append_log(f"DAT geladen: {loaded.label} ({loaded.fmt}, {len(loaded.entries)} Einträge)")
        self.status_label.setText(f"DAT geladen: {loaded.label}")

    def check_dat(self) -> None:
        """ROM-Sätze gegen das geladene DAT prüfen (eigener Thread)."""
        if self.dat_current is None:
            path = str(self.config.get("dat_path") or "")
            if not path:
                self.status_label.setText("Erst ein DAT wählen.")
                return
            try:
                self.dat_current = dat_mod.load(path)
            except Exception as exc:  # noqa: BLE001 - Meldung statt Absturz
                self.status_label.setText(f"DAT nicht lesbar: {exc}")
                return
            self.dat_label.setText(self.dat_current.label)
            self.btn_dat_check.setEnabled(True)
        candidates = [item for item in (self._selected_sets() or list(self.sets.values()))
                      if item.kind in ("rom", "archive")]
        if not candidates:
            self.status_label.setText("Keine ROM-Sätze in der Auswahl — das DAT prüft ROMs und ZIPs.")
            return
        loaded = self.dat_current
        self.status_label.setText(f"Prüfe {len(candidates)} Satz/Sätze gegen {loaded.label} …")
        self._append_log(f"DAT-Prüfung: {len(candidates)} Satz/Sätze gegen {loaded.label}")
        box = self._dat_queue

        def work() -> None:
            results = []
            for media_set in candidates:
                for result in dat_mod.check_set(media_set, loaded):
                    results.append((media_set.name, result))
            box.put((loaded, results))

        threading.Thread(target=work, name="dat-pruefung", daemon=True).start()

    def _poll_dat(self) -> None:
        """Ergebnis der DAT-Prüfung einsammeln (aus dem Timer)."""
        try:
            loaded, results = self._dat_queue.get_nowait()
        except queue_module.Empty:
            return
        if not results:
            self.status_label.setText("DAT-Prüfung: keine ROM-Datei gefunden.")
            return
        lines: list[str] = []
        current = None
        for name, result in results:
            if name != current:
                lines.append(f"[{name}]")
                current = name
            lines.append("  " + result.line)
        summary = dat_mod.summarise([result for _name, result in results])
        document = dat_mod.write_report(loaded, lines, summary)
        self.last_dat_text = "\n".join(lines)
        for _name, result in results[:200]:
            self._append_log("  " + result.line)
        self._append_log(f"DAT-Prüfung als Textdokument: {document}")
        try:
            journal.record_check(
                [document],
                f"DAT {loaded.name}",
                [(document, 0, f"{summary['ok']}/{summary['gesamt']}")],
            )
        except Exception:  # noqa: BLE001 - Journal ist Beiwerk
            pass
        if not os.environ.get("RETROSUITE_NO_OPEN"):
            QDesktopServices.openUrl(QUrl.fromLocalFile(document))
        self.status_label.setText(
            f"DAT: {summary['ok']} von {summary['gesamt']} im DAT, {summary['name']} mit anderem Namen, "
            f"{summary['unbekannt']} unbekannt — {os.path.basename(document)}"
        )

    def _clear_targets(self) -> None:
        """Leert beide Reiter; Prüfsummen-, DAT- und PS3-Zeile bleiben im Extras-Reiter."""
        dauerhaft = [self.checksum_row, self.dat_row]
        ps3_row = getattr(self, "ps3_row", None)
        if ps3_row is not None:
            dauerhaft.append(ps3_row)
        for layout in (self.target_layout, self.tools_layout):
            while layout.count():
                item = layout.takeAt(0)
                widget = item.widget()
                if widget is not None and widget in dauerhaft:
                    continue
                if widget:
                    # Aus dem Layout entfernen macht ein Widget nicht unsichtbar: ohne hide()
                    # bleibt die alte Karte als Kind im Zielbereich stehen, bis Qt das
                    # deleteLater ausführt (im Test/screenshot sichtbar, live ein Zucken).
                    widget.hide()
                    widget.deleteLater()
        # Die festen Zeilen zuerst, die Streckung ganz zum Schluss — vorne würde sie
        # die Karten nach unten schieben.
        self.tools_layout.addWidget(self.checksum_row)
        self.tools_layout.addWidget(self.dat_row)
        if ps3_row is not None:
            self.tools_layout.addWidget(ps3_row)
        self.tools_layout.addStretch(1)
        self.target_layout.addStretch(1)
        self.cards = []
        self.btn_enqueue.setEnabled(False)
        self.btn_cue.setEnabled(False)
        if getattr(self, "btn_checksum", None) is not None:
            self.btn_checksum.setEnabled(False)
        if getattr(self, "btn_ps3", None) is not None:
            self.btn_ps3.setEnabled(False)
            zeile = getattr(self, "ps3_row", None)
            if zeile is not None:
                zeile.setVisible(False)
        if getattr(self, "btn_dat_check", None) is not None:
            self.btn_dat_check.setEnabled(bool(getattr(self, "dat_current", None)))
        self._reload_profiles()

    @staticmethod
    def _insert_before_stretch(layout, widget) -> None:
        """Hängt ein Widget über die abschließende Streckung, damit Karten oben bleiben."""
        index = layout.count() - 1
        item = layout.itemAt(index) if index >= 0 else None
        if item is not None and item.spacerItem() is not None:
            layout.insertWidget(index, widget)
        else:
            layout.addWidget(widget)

    def _on_selection_changed(self) -> None:
        self._save_current_options()
        self._update_enqueue_label()
        items = [item for item in self.library.selectedItems() if item.parent() is None]
        if not items:
            self.current_set = None
            self._clear_targets()
            self.btn_inspect.setEnabled(False)
            self.btn_cue.setEnabled(False)
            self.btn_checksum.setEnabled(False)
            return
        uid = items[0].data(0, Qt.UserRole)
        self.current_set = self.sets.get(uid)
        self._build_targets()
        self.btn_inspect.setEnabled(bool(self.current_set))
        self.btn_cue.setEnabled(bool(self.current_set) and self.current_set.kind in cueedit.CUE_KINDS)
        self.btn_checksum.setEnabled(self.current_set is not None)
        self._sync_ps3_row()

    def _sync_ps3_row(self) -> None:
        """PS3-Zeile nur zeigen, wenn ein Satz der Plattform ps3 gewählt ist."""
        zeile = getattr(self, "ps3_row", None)
        knopf = getattr(self, "btn_ps3", None)
        entschluesseln = getattr(self, "btn_ps3_dec", None)
        if zeile is None or knopf is None:
            return
        ist_ps3 = bool(getattr(self, "current_set", None)) and self.current_set.platform == "ps3"
        knopf.setEnabled(ist_ps3)
        if entschluesseln is not None:
            entschluesseln.setEnabled(ist_ps3)
        zeile.setVisible(ist_ps3)

    def _build_targets(self) -> None:
        self._clear_targets()
        if not self.current_set:
            self.set_info.hide()
            placeholder = QLabel("Noch kein Set ausgewählt.\nDateien oder Ordner links hinzufügen.")
            placeholder.setObjectName("muted")
            placeholder.setWordWrap(True)
            self.target_layout.insertWidget(0, placeholder)
            return
        media_set = self.current_set
        size_text = model.human_size(media_set.size) if media_set.size else "—"
        selected = self._selected_sets()
        if len(selected) > 1:
            self.set_info.setText(
                f"<b>{len(selected)} Sets ausgewählt</b> — das Ziel gilt für alle passenden Sets.<br>"
                f"Erstes: {media_set.name} · {media_set.format_label} · {media_set.platform_label}"
            )
        else:
            self.set_info.setText(
                f"<b>{media_set.name}</b> · {media_set.format_label} · {media_set.platform_label} · {size_text}"
                + (f"<br>{media_set.localizable_issues()}" if media_set.issues else "")
            )
        self.set_info.show()
        entries = pipeline.targets_for(media_set, self.registry)
        for target, usable, reason in entries:
            card = TargetCard(
                target,
                usable,
                reason,
                self._option_values(target.id),
                platform=media_set.platform,
                state=self._rom_state(media_set),
            )
            card.picked.connect(self._on_card_picked)
            card.checksum_requested.connect(self.show_checksum)
            self.cards.append(card)
            ziel_layout = self.tools_layout if getattr(target, "panel", "convert") == "tools" else self.target_layout
            if getattr(target, "panel", "convert") == "convert":
                # Das Dropdown nennt das Ziel, die Karte zeigt nur noch Beschreibung und Optionen
                card.set_header_visible(False)
            self._insert_before_stretch(ziel_layout, card)
        usable_cards = [card for card in self.cards if card.radio.isEnabled()]
        standard_cards = [card for card in usable_cards if not getattr(card.target, "multi", False)]
        if standard_cards or usable_cards:
            (standard_cards or usable_cards)[0].set_checked(True)
        self.btn_enqueue.setEnabled(bool(usable_cards))
        self._fill_convert_pick(media_set)
        for panel, layout, text in (
            ("convert", self.target_layout, "Für dieses Set gibt es noch kein Konvertierungsziel."),
            ("tools", self.tools_layout, "Für dieses Set gibt es nichts zu packen oder zu prüfen."),
        ):
            if any(getattr(card.target, "panel", "convert") == panel for card in self.cards):
                continue
            label = QLabel(text)
            label.setObjectName("muted")
            label.setWordWrap(True)
            self._insert_before_stretch(layout, label)
        self._reload_profiles()
        self._sync_ps3_row()

    @staticmethod
    def _rom_state(media_set) -> str | None:
        """Zustand der Quelle — dieselbe Rechnung wie im Plan (`pipeline.rom_state`)."""
        return pipeline.rom_state(media_set)

    def _on_card_picked(self, target_id: str) -> None:
        for card in self.cards:
            if card.target.id != target_id and card.is_checked():
                card.set_checked(False)
        # Im Konvertieren-Reiter steht nur die gewählte Karte; das Feld führt mit
        self._show_convert_card(target_id)

    def _fill_convert_pick(self, media_set) -> None:
        """Auswahlfeld mit allen Konvertierungszielen des Sets füllen."""
        self.convert_pick.blockSignals(True)
        self.convert_pick.clear()
        konvertieren = [card for card in self.cards if getattr(card.target, "panel", "convert") == "convert"]
        # Kurzform ohne "Konvertiere zu"; doppelte Kurznamen behalten den vollen Text
        kurz = {}
        for card in konvertieren:
            voll = card.target.label_for(media_set.platform, self._rom_state(media_set))
            kurz[card.target.id] = voll.split(" zu ", 1)[1] if voll.startswith("Konvertiere zu ") else voll
        mehrfach = {name for name in kurz.values() if list(kurz.values()).count(name) > 1}
        for card in konvertieren:
            voll = card.target.label_for(media_set.platform, self._rom_state(media_set))
            name = voll if kurz[card.target.id] in mehrfach else kurz[card.target.id]
            if not card.radio.isEnabled():
                name += "  " + tr("(nicht möglich)")
            self.convert_pick.addItem(tr(name), card.target.id)
        gewaehlt = next(
            (card.target.id for card in self.cards if card.is_checked() and getattr(card.target, "panel", "convert") == "convert"),
            None,
        )
        index = self.convert_pick.findData(gewaehlt) if gewaehlt else -1
        self.convert_pick.setCurrentIndex(index if index >= 0 else 0)
        self.convert_pick.blockSignals(False)
        self.convert_pick.setEnabled(self.convert_pick.count() > 0)
        self._show_convert_card(gewaehlt)

    def _show_convert_card(self, target_id: str | None) -> None:
        """Im Konvertieren-Reiter ist genau eine Karte sichtbar — die des gewählten Ziels."""
        for card in self.cards:
            if getattr(card.target, "panel", "convert") == "convert":
                card.setVisible(card.target.id == target_id)
        if target_id:
            index = self.convert_pick.findData(target_id)
            if index >= 0 and index != self.convert_pick.currentIndex():
                self.convert_pick.blockSignals(True)
                self.convert_pick.setCurrentIndex(index)
                self.convert_pick.blockSignals(False)

    def _on_convert_pick(self, index: int) -> None:
        target_id = self.convert_pick.itemData(index)
        card = next((card for card in self.cards if card.target.id == target_id), None)
        if card is None:
            return
        for other in self.cards:
            if other is not card and other.is_checked():
                other.set_checked(False)
        card.set_checked(True)
        self._show_convert_card(target_id)
        self.btn_enqueue.setEnabled(card.radio.isEnabled())

    def _selected_card(self) -> TargetCard | None:
        for card in self.cards:
            if card.is_checked() and (not card.isHidden() or getattr(card.target, "panel", "convert") != "convert"):
                return card
        return None

    def _selected_sets(self) -> list[model.MediaSet]:
        visible = [self.library.topLevelItem(index) for index in range(self.library.topLevelItemCount())]
        items = [item for item in visible if item.isSelected()]
        if not items:
            return list(self.sets.values())
        result = []
        for item in items:
            uid = item.data(0, Qt.UserRole)
            if uid in self.sets:
                result.append(self.sets[uid])
        return result

    def open_listing(self) -> None:
        """Inhalt des ausgewählten Sets als Textdokument schreiben und öffnen."""
        media_set = self.current_set
        if not media_set:
            return
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            listing = inspect.listing_for(media_set.primary, self.registry)
            target = inspect.text_path(media_set.primary)
            inspect.write_text(listing, media_set.primary, target)
        except Exception as exc:  # noqa: BLE001 - Meldung statt Absturz
            QApplication.restoreOverrideCursor()
            self.status_label.setText(f"Inhalt nicht lesbar: {type(exc).__name__}: {exc}")
            return
        QApplication.restoreOverrideCursor()
        self._append_log(f"Inhalt als Textdokument: {target}")
        if not os.environ.get("RETROSUITE_NO_OPEN"):
            QDesktopServices.openUrl(QUrl.fromLocalFile(target))
        self.status_label.setText(f"Inhalt geöffnet: {os.path.basename(target)}")

    def _update_enqueue_label(self) -> None:
        count = len(self._selected_sets())
        if count > 1:
            self.btn_enqueue.setText(tr("In Warteschlange ({count})").format(count=count))
        else:
            self.btn_enqueue.setText(tr("In Warteschlange"))

    # -- queue ------------------------------------------------------------
    def enqueue(self) -> None:
        card = self._selected_card()
        if not card:
            return
        targets = self._selected_sets()
        if not targets:
            return
        options = dict(card.options())
        options["verify"] = self.verify_check.isChecked()
        self._save_current_options()
        if card.target.id == "create" and len(targets) > 1:
            options["name"] = ""  # one fixed name would collide across folders
        if getattr(card.target, "multi", False):
            plan = pipeline.plan_playlist(targets, card.target, options, self.registry)
            if plan.blocked:
                self.status_label.setText(plan.blocked)
                return
            job = model.Job(plan)
            self.queue.append(job)
            self._add_queue_row(job)
            self.status_label.setText(f"Playlist mit {len(targets)} Disc(s) eingereiht.")
            self._update_enqueue_label()
            return
        added = 0
        skipped = 0
        reasons: list[str] = []
        for media_set in targets:
            usable_ids = {
                target.id for target, usable, _reason in pipeline.targets_for(media_set, self.registry) if usable
            }
            if card.target.id not in usable_ids:
                skipped += 1
                reasons.append(f"{media_set.name}: Ziel passt nicht")
                continue
            if self.skip_done_check.isChecked() and media_set.primary in self._done_sources:
                skipped += 1
                reasons.append(f"{media_set.name}: laut Verlauf schon erledigt")
                continue
            if any(
                job.plan.media_set.uid == media_set.uid
                and job.plan.target.id == card.target.id
                and job.status in (model.STATUS_WAITING, model.STATUS_RUNNING)
                for job in self.queue
            ):
                skipped += 1
                continue
            for plan in pipeline.plans_for(media_set, card.target, options, self.registry):
                job = model.Job(plan)
                self.queue.append(job)
                self._add_queue_row(job)
                added += 1
        if added > len(targets):
            message = f"{added} Aufträge eingereiht (Mehrfach-Disc je Disc zerlegt)"
        else:
            message = f"{added} Auftrag/Aufträge eingereiht"
        if skipped:
            message += f", {skipped} übersprungen" + (f" ({reasons[0]})" if reasons else "")
        self.status_label.setText(message + ".")
        self._update_enqueue_label()

    def _add_queue_row(self, job: model.Job) -> None:
        row = self.queue_table.rowCount()
        self.queue_table.insertRow(row)
        name_item = QTableWidgetItem(job.name)
        name_item.setData(Qt.UserRole, job.uid)
        self.queue_table.setItem(row, 0, name_item)
        self.queue_table.setItem(row, 1, QTableWidgetItem(job.target_label))
        self.queue_table.setItem(row, 2, QTableWidgetItem(tr(job.status)))
        progress = QProgressBar()
        progress.setRange(0, 1000)
        progress.setValue(0)
        progress.setTextVisible(True)
        progress.setFormat("%p %")
        progress.setAlignment(Qt.AlignCenter)
        self.queue_table.setCellWidget(row, 3, progress)
        self.queue_table.setItem(row, 4, QTableWidgetItem(""))

    def _row_for(self, job: model.Job) -> int:
        for row in range(self.queue_table.rowCount()):
            item = self.queue_table.item(row, 0)
            if item and item.data(Qt.UserRole) == job.uid:
                return row
        return -1

    def remove_queue_rows(self) -> None:
        if self.runner and self.runner.is_running():
            return
        rows = sorted({index.row() for index in self.queue_table.selectedIndexes()}, reverse=True)
        for row in rows:
            item = self.queue_table.item(row, 0)
            uid = item.data(Qt.UserRole) if item else None
            self.queue = [job for job in self.queue if job.uid != uid]
            self.queue_table.removeRow(row)

    def clear_queue(self) -> None:
        if self.runner and self.runner.is_running():
            return
        self.queue.clear()
        self.queue_table.setRowCount(0)
        self.overall.setValue(0)

    def edit_cue(self) -> None:
        """Cuesheet/GDI/Playlist des gewählten Sets bearbeiten."""
        media_set = self.current_set
        if media_set is None or media_set.kind not in cueedit.CUE_KINDS:
            self.status_label.setText("Nur für CUE, GDI und M3U verfügbar.")
            return
        path = media_set.primary
        dialog = CueDialog(path, self)
        dialog.exec()
        if not dialog.saved:
            return
        # Neu erkennen: Namen, Spuren und Plattform können sich geändert haben
        uid = media_set.uid
        self.sets.pop(uid, None)
        fresh = model.set_from_path(path)
        self.sets[fresh.uid] = fresh
        self._refresh_library()
        select_set = getattr(self, "_select_uid", None)
        if select_set:
            select_set(fresh.uid)
        self._append_log(f"Cuesheet bearbeitet: {path}")
        self.status_label.setText(f"{os.path.basename(path)} gespeichert (alte Fassung als .old)")

    def _reload_profiles(self) -> None:
        """Profilauswahl neu füllen; Angebot hängt an der Plattform des Sets."""
        platform = self.current_set.platform if self.current_set else None
        matches = profiles.for_platform(profiles.load(), platform)
        self.profile_box.blockSignals(True)
        self.profile_box.clear()
        self.profile_box.addItem(tr("Profil …"), "")
        for profile in matches:
            self.profile_box.addItem(profile["name"], profile["name"])
        self.profile_box.blockSignals(False)
        self.profile_box.setEnabled(bool(matches))
        self.btn_profile_save.setEnabled(self._selected_card() is not None)

    def _profile_chosen(self, index: int) -> None:
        name = self.profile_box.itemData(index) or ""
        if not name:
            return
        card = self._selected_card()
        if card is None:
            self.status_label.setText("Erst ein Set mit einer Zielkarte auswählen.")
            return
        profile = next((item for item in profiles.load() if item["name"] == name), None)
        if profile is None:
            return
        profiles.apply_to(profile, card)
        self.status_label.setText(f"Profil {name} angewendet auf {card.target.label_for(card.platform)}")
        self._append_log(f"Profil angewendet: {name}")

    def save_profile(self) -> None:
        card = self._selected_card()
        if card is None:
            self.status_label.setText("Kein Ziel gewählt — nichts zu speichern.")
            return
        suggestion = f"{card.target.id}"
        name, ok = QInputDialog.getText(
            self, "Profil speichern", "Name des Profils:", text=suggestion
        )
        name = (name or "").strip()
        if not ok or not name:
            return
        profile = {
            "name": name,
            "target_id": card.target.id,
            "options": card.options(),
            "platform": self.current_set.platform if self.current_set else "",
        }
        profiles.upsert(profile)
        self._reload_profiles()
        self.status_label.setText(f"Profil {name} gespeichert ({profiles.path()})")
        self._append_log(f"Profil gespeichert: {name} → {profiles.path()}")

    def show_checksum(self, algorithm: str = "SHA-256") -> None:
        """Prüfsumme der ausgewählten Datei berechnen und als Textdokument zeigen."""
        media_set = self.current_set
        if media_set is None:
            self.status_label.setText("Erst eine Datei aus der Bibliothek auswählen.")
            return
        algorithm = (algorithm or "SHA-256").strip()
        paths = [ref.path for ref in media_set.files] or [media_set.primary]
        for path in paths:
            if not os.path.exists(path):
                self.status_label.setText(f"Nicht lesbar: {path}")
                return
        total = 0
        for path in paths:
            try:
                total += os.path.getsize(path) if os.path.isfile(path) else 0
            except OSError:
                pass
        self.status_label.setText(
            f"Prüfsumme {algorithm} wird berechnet … ({model.human_size(total)})"
        )
        self._append_log(f"Prüfsumme {algorithm}: {media_set.name} ({model.human_size(total)})")
        source = media_set.primary
        box = self._checksum_queue

        def work() -> None:
            entries = []
            for path in paths:
                try:
                    size = os.path.getsize(path)
                except OSError:
                    size = 0
                if os.path.isdir(path):
                    digest = hashutil.tree_digest(path, algorithm)
                else:
                    digest = hashutil.digest_file(path, algorithm)
                entries.append((path, size, digest))
            box.put((source, algorithm, entries, paths))

        threading.Thread(target=work, name="pruefsumme", daemon=True).start()

    def _poll_checksum(self) -> None:
        """Ergebnis des Prüfsummen-Threads einsammeln (aus dem Timer)."""
        try:
            source, algorithm, entries, paths = self._checksum_queue.get_nowait()
        except queue_module.Empty:
            return
        if not entries or not any(digest for _p, _s, digest in entries):
            self.status_label.setText("Prüfsumme nicht berechenbar.")
            return
        document = hashutil.write_report(entries, algorithm, source)
        self.last_checksum_text = "\n".join(hashutil.report_lines(entries, algorithm))
        for path, _size, digest in entries:
            self._append_log(f"  {algorithm} {digest}  {os.path.basename(path)}")
        self._append_log(f"Prüfsumme als Textdokument: {document}")
        try:
            journal.record_check(paths, algorithm, entries)
        except Exception:  # noqa: BLE001 - Journal ist Beiwerk
            pass
        if not os.environ.get("RETROSUITE_NO_OPEN"):
            QDesktopServices.openUrl(QUrl.fromLocalFile(document))
        self.status_label.setText(f"Prüfsumme {algorithm} angezeigt: {os.path.basename(document)}")

    def open_journal(self) -> None:
        """Verlauf als Textdokument schreiben und öffnen."""
        try:
            path = journal.write_text()
            count = len(journal.read())
        except Exception as exc:  # noqa: BLE001 - Meldung statt Absturz
            self.status_label.setText(f"Verlauf nicht lesbar: {type(exc).__name__}: {exc}")
            return
        self._append_log(f"Verlauf als Textdokument: {path} ({count} Einträge)")
        if not os.environ.get("RETROSUITE_NO_OPEN"):
            QDesktopServices.openUrl(QUrl.fromLocalFile(path))
        self.status_label.setText(f"Verlauf geöffnet: {count} Einträge")

    def resume_from_journal(self) -> None:
        """Offene Sätze mit ihrem letzten Ziel und den letzten Optionen einreihen."""
        try:
            runs = journal.last_runs()
            done = journal.completed_sources()
        except Exception as exc:  # noqa: BLE001 - Journal ist Beiwerk
            self.status_label.setText(f"Verlauf nicht lesbar: {type(exc).__name__}: {exc}")
            return
        if not self.sets:
            self.status_label.setText("Erst Sätze hinzufügen — der Verlauf kennt Ziele, aber keine Sätze.")
            return
        added = 0
        skipped = 0
        unknown = 0
        for media_set in list(self.sets.values()):
            if media_set.primary in done:
                skipped += 1
                continue
            info = runs.get(media_set.primary)
            if not info:
                unknown += 1
                continue
            target = next((item for item in pipeline.TARGETS if item.id == info["ziel_id"]), None)
            if target is None:
                unknown += 1
                continue
            usable = {
                entry.id for entry, ok, _reason in pipeline.targets_for(media_set, self.registry) if ok
            }
            if target.id not in usable:
                unknown += 1
                continue
            options = dict(info.get("optionen") or {})
            options["verify"] = self.verify_check.isChecked()
            for plan in pipeline.plans_for(media_set, target, options, self.registry):
                job = model.Job(plan)
                self.queue.append(job)
                self._add_queue_row(job)
                added += 1
        message = f"{added} Auftrag/Aufträge aus dem Verlauf eingereiht"
        if skipped:
            message += f", {skipped} schon erledigt"
        if unknown:
            message += f", {unknown} ohne Verlaufseintrag"
        self.status_label.setText(message + ".")
        self._append_log(message + ".")
        self._update_enqueue_label()

    def dry_run(self) -> None:
        """Alle offenen Aufträge prüfen, ohne etwas zu schreiben (Trockenlauf)."""
        pending = [job for job in self.queue if job.status in (model.STATUS_WAITING, model.STATUS_ERROR)]
        if not pending:
            self.status_label.setText("Keine offenen Aufträge für den Trockenlauf.")
            return
        ready = 0
        blocked = 0
        lines = [f"Trockenlauf — {len(pending)} Auftrag/Aufträge", ""]
        for job in pending:
            plan = job.plan
            plan.blocked = ""
            plan.warnings = []
            try:
                pipeline.preflight(plan, self.registry, dry=True)
            except Exception as exc:  # noqa: BLE001 - der Trockenlauf darf nicht abstürzen
                plan.blocked = f"Prüfung fehlgeschlagen: {exc}"
            name = f"{plan.media_set.name} → {plan.target.label_for(plan.media_set.platform)}"
            if plan.blocked:
                blocked += 1
                lines.append(f"✗ {name}: {plan.blocked}")
                self._append_log(f"✗ Trockenlauf: {name}: {plan.blocked}")
            else:
                ready += 1
                note = "; ".join(plan.notes) if plan.notes else ""
                lines.append(f"✓ {name}{(' — ' + note) if note else ''}")
                self._append_log(f"✓ Trockenlauf: {name}")
            for warning in plan.warnings:
                lines.append(f"! {name}: {warning}")
                self._append_log(f"! Trockenlauf: {warning}")
        summary = f"Trockenlauf: {ready} bereit, {blocked} blockiert (nichts geschrieben)"
        lines.insert(1, summary)
        path = ""
        try:
            base = cache_base()
            folder = os.path.join(base, "trockenlauf")
            if not os.path.isdir(folder):
                os.makedirs(folder, exist_ok=True)
            path = os.path.join(folder, "Trockenlauf.txt")
            with open(path, "w", encoding="utf-8") as handle:
                handle.write("\n".join(lines) + "\n")
        except OSError:
            path = ""
        self._append_log(summary)
        if path:
            self._append_log(f"  Bericht: {path}")
        self.status_label.setText(summary)

    def start_queue(self) -> None:
        if self.runner and self.runner.is_running():
            return
        pending = [job for job in self.queue if job.status in (model.STATUS_WAITING, model.STATUS_ERROR)]
        if not pending:
            self.status_label.setText("Keine offenen Aufträge.")
            return
        for job in pending:
            job.status = model.STATUS_WAITING
            job.detail = ""
            job.progress = 0.0
            job.started = 0.0
            row = self._row_for(job)
            if row >= 0:
                self.queue_table.item(row, 2).setText(tr(job.status))
                self.queue_table.item(row, 4).setText("")
                self.queue_table.cellWidget(row, 3).setValue(0)
        self.runner = runner.Runner(self.registry, pending, self.events)
        self.btn_start.setEnabled(False)
        self.btn_stop.setEnabled(True)
        self.status_label.setText(f"{len(pending)} Auftrag/Aufträge laufen …")
        self.runner.start()

    def stop_queue(self) -> None:
        if self.runner and self.runner.is_running():
            self.runner.cancel()
            self.status_label.setText("Wird abgebrochen …")

    # -- event pump -------------------------------------------------------
    def _drain_events(self) -> None:
        self._poll_checksum()
        self._poll_dat()
        self._poll_ps3()
        processed = 0
        while processed < 500:
            try:
                kind, job, payload = self.events.get_nowait()
            except queue_module.Empty:
                break
            processed += 1
            if kind == "line":
                self._append_log(payload)
            elif kind == "progress":
                self._set_progress(job, payload)
            elif kind == "overall":
                self.overall.setValue(int(max(0.0, min(1.0, payload)) * 1000))
            elif kind == "job":
                self._update_job(job, payload)
                # Ein fertiger Auftrag kann den Zustand in der Bibliothek ändern
                self._refresh_done_states()
            elif kind == "finished":
                self._finish_run()

    def _append_log(self, text: str) -> None:
        self.log_view.appendPlainText(text)

    def _set_progress(self, job: model.Job, fraction: float) -> None:
        row = self._row_for(job)
        if row < 0:
            return
        bar = self.queue_table.cellWidget(row, 3)
        if isinstance(bar, QProgressBar):
            bar.setValue(int(max(0.0, min(1.0, fraction)) * 1000))

    def _update_job(self, job: model.Job, event: str) -> None:
        row = self._row_for(job)
        if row < 0:
            return
        status_item = self.queue_table.item(row, 2)
        if status_item:
            status_item.setText(tr(job.status))
        detail_item = self.queue_table.item(row, 4)
        if detail_item:
            detail_item.setText(job.detail or "")
        bar = self.queue_table.cellWidget(row, 3)
        if isinstance(bar, QProgressBar) and event == "done":
            bar.setValue(1000)

    def _finish_run(self) -> None:
        self.btn_start.setEnabled(True)
        self.btn_stop.setEnabled(False)
        self.overall.setValue(1000)
        jobs = self.runner.jobs if self.runner else []
        done = sum(1 for job in jobs if job.status == model.STATUS_DONE)
        failed = sum(1 for job in jobs if job.status == model.STATUS_ERROR)
        skipped = sum(1 for job in jobs if job.status == model.STATUS_SKIPPED)
        cancelled = sum(1 for job in jobs if job.status == model.STATUS_CANCELLED)
        parts = [f"{done} fertig"]
        if skipped:
            parts.append(f"{skipped} übersprungen")
        if failed:
            parts.append(f"{failed} fehlerhaft")
        if cancelled:
            parts.append(f"{cancelled} abgebrochen")
        self.status_label.setText("Lauf beendet: " + ", ".join(parts) + ".")

    # -- lifecycle --------------------------------------------------------
    def closeEvent(self, event) -> None:
        self._save_config()
        if self.runner and self.runner.is_running():
            self.runner.cancel()
        super().closeEvent(event)
