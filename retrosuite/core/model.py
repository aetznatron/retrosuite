"""Data model: media sets, targets, plans and jobs."""
from __future__ import annotations

import os
import re
import time
import uuid
from dataclasses import dataclass, field

from . import detect

STATUS_WAITING = "Wartet"
STATUS_RUNNING = "Läuft …"
STATUS_DONE = "Fertig"
STATUS_ERROR = "Fehler"
STATUS_CANCELLED = "Abgebrochen"
STATUS_SKIPPED = "Übersprungen"


PLATFORM_LABELS: dict[str, str] = {
    "xbox": "Xbox",
    "xbox360": "Xbox 360",
    "ps1": "PlayStation",
    "ps2": "PlayStation 2",
    "ps3": "PlayStation 3",
    "psp": "PSP",
    "gamecube": "GameCube",
    "wii": "Wii",
    "dreamcast": "Dreamcast",
    "saturn": "Saturn",
    "segacd": "Mega-CD",
    "pce": "PC Engine CD",
    "neogeocd": "Neo Geo CD",
    "cd32": "Amiga CD32",
    "amigacd": "Amiga CD-ROM",
    "jagcd": "Jaguar CD",
    "3do": "3DO",
    "cdi": "CD-i",
    "n64": "Nintendo 64",
    "snes": "SNES",
    "genesis": "Mega Drive",
    "sms": "Master System",
    "nes": "NES",
    "sega32x": "32X",
    "pcecard": "PC Engine",
    "neogeo": "Neo Geo",
    "jaguar": "Jaguar",
    "atari7800": "Atari 7800",
        }


def platform_label(platform: str | None) -> str:
    if not platform:
        return "—"
    return PLATFORM_LABELS.get(platform, platform)


def human_size(num) -> str:
    if num is None:
        return "—"
    value = float(num)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            return f"{value:.0f} B" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024.0
    return f"{value:.1f} TB"


def count_tree(path: str) -> tuple[int, int]:
    files = total = 0
    for root, _dirs, names in os.walk(path):
        for name in names:
            try:
                total += os.path.getsize(os.path.join(root, name))
                files += 1
            except OSError:
                pass
    return files, total


# --------------------------------------------------------------------------
# media sets
# --------------------------------------------------------------------------
@dataclass
class FileRef:
    path: str
    size: int = 0


@dataclass
class MediaSet:
    """One logical item: a single image, or a cue/gdi/m3u group of files."""

    name: str
    kind: str
    platform: str | None
    files: list[FileRef] = field(default_factory=list)
    detection: detect.Detection | None = None
    issues: list[str] = field(default_factory=list)
    uid: str = field(default_factory=lambda: uuid.uuid4().hex[:8])
    # Einmal ermittelte Bytereihenfolge (N64/Jaguar) — sonst liest jede Kartenauswahl neu
    rom_order: str = ""

    @property
    def primary(self) -> str:
        return self.files[0].path if self.files else ""

    @property
    def size(self) -> int:
        return sum(item.size for item in self.files)

    @property
    def is_folder(self) -> bool:
        return self.kind == "folder"

    @property
    def format_label(self) -> str:
        if self.detection:
            return self.detection.label
        return detect.KIND_LABELS.get(self.kind, self.kind)

    @property
    def platform_label(self) -> str:
        return platform_label(self.platform)


    def localizable_issues(self) -> str:
        return "; ".join(self.issues)


MULTI_RAR = re.compile(r"^(?P<stem>.+)\.part0*(?P<num>\d+)\.rar$", re.IGNORECASE)


def _file_ref(path: str) -> FileRef:
    try:
        return FileRef(path, os.path.getsize(path))
    except OSError:
        return FileRef(path, 0)


def _image_candidates(folder: str, max_depth: int = 3) -> list[str]:
    found: list[str] = []
    base_depth = folder.rstrip("/").count("/")
    for root, dirs, files in os.walk(folder):
        if root.rstrip("/").count("/") - base_depth >= max_depth:
            dirs[:] = []
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        for name in sorted(files):
            if name.startswith("."):
                continue
            suffix = os.path.splitext(name)[1].lower()
            # Sicherungen wie "Spiel.iso.old" nicht als eigenes Set zeigen
            if suffix in (".old", ".bak", ".tmp"):
                continue
            # Mehrteiler-RAR: nur part01 ist ein eigener Satz, part02… gehören dazu
            if suffix == ".rar":
                match = MULTI_RAR.match(name)
                if match and int(match.group("num")) > 1:
                    continue
            if suffix in (".iso", ".xiso", ".chd", ".cso", ".zso", ".pbp", ".rvz", ".wia", ".gcz", ".wbfs", ".cue", ".gdi", ".m3u", ".zip", ".7z", ".rar", ".sfc", ".smc", ".fig", ".swc", ".md", ".gen", ".smd", ".bin", ".32x", ".nes", ".fds", ".unf", ".sms", ".gg", ".a78", ".pce", ".sgx", ".bs", ".snes", ".j64", ".jag", ".z64", ".v64", ".n64", ".neo"):
                found.append(os.path.join(root, name))
    return found


def set_from_path(path: str) -> MediaSet:
    """Build one media set from a file or folder."""
    if os.path.isdir(path):
        return MediaSet(
            name=os.path.basename(path.rstrip("/")) or path,
            kind="folder",
            platform=None,
            files=[FileRef(path, 0)],
            detection=detect.Detection("folder"),
        )

    detection = detect.sniff_file(path)
    files = [_file_ref(path)]
    issues: list[str] = []

    if detection.kind in ("cue", "gdi", "m3u"):
        refs = (
            detect.cue_references(path)
            if detection.kind == "cue"
            else detect.gdi_references(path)
            if detection.kind == "gdi"
            else detect.m3u_references(path)
        )
        for ref in refs:
            if os.path.isfile(ref):
                files.append(_file_ref(ref))
            else:
                issues.append(f"fehlt: {os.path.basename(ref)}")

    name = os.path.basename(path)
    if detection.kind == "m3u":
        name = os.path.splitext(name)[0]
    elif detection.kind in ("cue", "gdi"):
        name = os.path.splitext(name)[0]

    return MediaSet(
        name=name,
        kind=detection.kind,
        platform=detection.platform,
        files=files,
        detection=detection,
        issues=issues,
    )


_SPLIT_RE = re.compile(r"(?P<stem>.+)\.(?P<index>\d+)\.iso$", re.IGNORECASE)


def sets_from_paths(paths: list[str]) -> list[MediaSet]:
    """Group dropped paths into sets, keeping cue/gdi/m3u side files together."""
    expanded: list[str] = []
    folder_only: list[str] = []
    for path in paths:
        if os.path.isdir(path):
            candidates = _image_candidates(path)
            if candidates:
                expanded.extend(candidates)
            else:
                folder_only.append(path)
        else:
            expanded.append(path)

    claimed: set[str] = set()
    groups: dict[str, list[str]] = {}
    ordered: list[str] = []
    for path in expanded:
        split = _SPLIT_RE.match(path)
        key = split.group("stem").lower() if split else path
        if key not in groups:
            groups[key] = []
            ordered.append(key)
        groups[key].append(path)

    sets: list[MediaSet] = []
    for folder in folder_only:
        sets.append(set_from_path(folder))
    for key in ordered:
        members = groups[key]
        primary = sorted(members)[0]
        media_set = set_from_path(primary)
        media_set.files = media_set.files[:1] + [
            _file_ref(item) for item in sorted(members) if item != primary
        ] + media_set.files[1:]
        for path in members:
            claimed.add(path)
        for ref in media_set.files:
            claimed.add(ref.path)
        sets.append(media_set)

    # side files (bins of a cue) must not become their own sets
    unique: list[MediaSet] = []
    for media_set in sets:
        if media_set.primary in claimed and any(
            media_set.primary in (ref.path for ref in other.files)
            for other in unique
        ):
            continue
        unique.append(media_set)
    return unique


# --------------------------------------------------------------------------
# targets, options, plans
# --------------------------------------------------------------------------
@dataclass
class Option:
    key: str
    label: str
    kind: str = "bool"  # bool | int | text | choice
    default: object = False
    help: str = ""
    choices: tuple[str, ...] = ()
    # Abweichende Auswahl je Plattform, z. B. GDI nur bei Dreamcast
    choices_by_platform: dict = field(default_factory=dict)
    # Auswahl abhängig vom Zustand der Quelldatei (z. B. N64-Ordnung): die eigene
    # Ordnung wird nicht angeboten, sonst stünde eine Kopie in der Liste
    choices_by_state: dict = field(default_factory=dict)
    minimum: int = 0
    maximum: int = 99
    # Plattformen, denen die Zeile nichts anzubieten hat (z. B. M3U-Playlist
    # bei einer Einzel-Disc-Konsole wie dem CD32)
    hide_for: tuple[str, ...] = ()

    @staticmethod
    def state_key(platform: str | None, state: str | None) -> str | None:
        """Schlüssel für zustandsabhängige Einträge: ``plattform:variante``.

        Der Zustand nennt seine Plattform selbst (``snes:sfc``, ``sega32x:bin``), damit zwei
        Plattformen mit gleicher Endung nicht kollidieren. Ein alter Aufruf mit bloßer
        Variante (``sfc``) wird weiterhin aufgelöst.
        """
        if not state:
            return None
        if ":" in state:
            return state
        return f"{platform}:{state}" if platform else state

    def choices_for(self, platform: str | None, state: str | None = None) -> tuple[str, ...]:
        """Auswahlliste für Plattform und Quelldatei-Zustand."""
        key = self.state_key(platform, state)
        if key and key in self.choices_by_state:
            return tuple(self.choices_by_state[key])
        if platform and platform in self.choices_by_platform:
            return tuple(self.choices_by_platform[platform])
        return tuple(self.choices or ())

    def visible_for(self, platform: str | None, state: str | None = None) -> bool:
        """Zeile anzeigen? Eine Auswahl mit nur einem Wert oder eine für die
        Plattform gesperrte Option bringt keine Entscheidung — solche Zeilen
        fallen aus der Karte, statt ein Dropdown ohne Alternative zu zeigen."""
        if platform and platform in self.hide_for:
            return False
        if self.kind == "choice" and len(self.choices_for(platform, state)) < 2:
            return False
        return True

    def default_for(self, platform: str | None, state: str | None = None) -> object:
        """Vorgabe für Plattform und Zustand.

        Eine zustands- oder plattformspezifische Liste beginnt mit ihrer Vorgabe
        (bei Dreamcast also GDI); sonst gilt ``default``, notfalls der erste Eintrag.
        """
        options = self.choices_for(platform, state)
        if platform and platform in self.choices_by_platform and options:
            return options[0]
        if options and self.default not in options:
            return options[0]
        return self.default


@dataclass
class Target:
    id: str
    label: str
    description: str
    produces: str
    tool: str | None
    kinds: tuple[str, ...]  # media kinds it accepts
    options: tuple[Option, ...] = ()
    implemented: bool = True
    planned_version: str = ""
    platforms: tuple[str, ...] | None = None  # None = every platform
    exclude_platforms: tuple[str, ...] = ()
    layouts: tuple[str, ...] | None = None  # None = every layout of the kind
    multi: bool = False  # ein Auftrag für alle ausgewählten Sets (z. B. Playlist)
    # Abweichender Name je Plattform, wenn ein Ziel dort etwas anderes erzeugt
    label_by_platform: dict = field(default_factory=dict)
    # Name je Quelldatei-Zustand (z. B. .j64 → "Konvertiere zu .jag")
    label_by_state: dict = field(default_factory=dict)

    def label_for(self, platform: str | None, state: str | None = None) -> str:
        """Name des Ziels für Plattform und Quelldatei-Zustand."""
        key = Option.state_key(platform, state)
        if key and key in self.label_by_state:
            return str(self.label_by_state[key])
        if platform and platform in self.label_by_platform:
            return str(self.label_by_platform[platform])
        return self.label
    needs: tuple[str, ...] = ()  # zusätzliche Werkzeuge (Ketten über zwei Tools)
    # Nur für Sätze mit diesen Endungen (unterscheidet m3u aus CUE von m3u aus CHD)
    disc_suffixes: tuple[str, ...] = ()
    # Reiter im Fenster: "convert" = Format ändern, "tools" = packen, prüfen, Playlists
    panel: str = "convert"

    def accepts(self, media_set: MediaSet) -> bool:
        if self.disc_suffixes:
            if media_set.kind == "m3u":
                # die Playlist selbst zählt nicht, nur die Discs, auf die sie zeigt
                refs = [
                    ref.path.lower()
                    for ref in media_set.files
                    if os.path.abspath(ref.path) != os.path.abspath(media_set.primary)
                ]
                if not refs or not all(path.endswith(self.disc_suffixes) for path in refs):
                    return False
            else:
                suffix = os.path.splitext(media_set.primary)[1].lower()
                if not suffix.endswith(self.disc_suffixes):
                    return False
        if self.platforms is not None and media_set.platform not in self.platforms:
            return False
        if media_set.platform in self.exclude_platforms:
            return False
        if self.layouts is not None:
            layout = media_set.detection.layout if media_set.detection else None
            if layout not in self.layouts:
                return False
        if self.kinds == ("*",):
            return True
        if media_set.kind in self.kinds:
            return True
        return media_set.kind == "xiso" and "xiso" in self.kinds


@dataclass
class Step:
    label: str
    kind: str = "run"  # run | verify | internal
    argv: list[str] = field(default_factory=list)
    cwd: str | None = None
    verify: str = ""
    func: str = ""
    percent: bool = False  # line percentages drive the bar (chdman only)
    verify_tool: str = ""  # Werkzeug für die Prüfung, wenn es nicht das Ziel-Werkzeug ist
    tool: str = ""  # Werkzeug für interne Schritte, wenn es nicht das Ziel-Werkzeug ist
    # Fortschritt ohne Werkzeugausgabe: wachsende Zieldatei und/oder gelesene Quelle
    watch_path: str = ""
    watch_bytes: int = 0
    # Zweite Quelle: manche Werkzeuge schreiben (je nach Plattform) direkt in die
    # Zieldatei statt in eine .part-Datei — dann wächst eben diese.
    watch_alt: str = ""
    watch_read: str = ""
    # Werkzeuge, die ihre Ziele interaktiv abfragen (makeps3iso, extractps3iso)
    input_text: str = ""


@dataclass
class Plan:
    media_set: MediaSet
    target: Target
    steps: list[Step] = field(default_factory=list)
    output: str = ""
    options: dict = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    blocked: str = ""
    expected_bytes: int | None = None
    expected_files: int | None = None
    size_before: int = 0
    staging: str = ""  # Zwischendatei auf lokalem Datenträger
    playlist: list = field(default_factory=list)  # Dateien in Reihenfolge (nur Playlist-Ziel)
    cleanup: list[str] = field(default_factory=list)  # Zwischendateien, die danach weg müssen
    tidy: list[str] = field(default_factory=list)  # nur nach Erfolg entfernen (z. B. .resume)
    dry: bool = False  # Trockenlauf: prüfen, aber nichts anlegen
    # Prüfsumme des Ergebnisses, wenn sie angefordert wurde (für Journal/Verlauf)
    checksum_algorithm: str = ""
    checksum: str = ""
    checksum_path: str = ""
    pbp_title: str = ""  # gesetzter EBOOT-Titel (für die Prüfung)
    detail_hint: str = ""  # Text, wenn es keine Prüfzeile gibt

    @property
    def command_preview(self) -> str:
        return " && ".join(" ".join(step.argv) for step in self.steps if step.kind == "run")


@dataclass
class Job:
    plan: Plan
    status: str = STATUS_WAITING
    detail: str = ""
    progress: float = 0.0
    log: list[str] = field(default_factory=list)
    started: float = 0.0
    duration: float = 0.0
    uid: str = field(default_factory=lambda: uuid.uuid4().hex[:8])
    warning: str = ""

    @property
    def name(self) -> str:
        return self.plan.media_set.name

    @property
    def target_label(self) -> str:
        """Kartenname mit dem Zustand der Quelle — sonst steht in der Warteschlange
        die allgemeine Liste („.md / .gen / .smd / .bin“) statt der gewählten Ausgabe."""
        state = self.plan.options.get("rom_state") or self.plan.options.get("source_order")
        return self.plan.target.label_for(self.plan.media_set.platform, str(state) if state else None)

    def add_log(self, text: str) -> None:
        self.log.append(text)
        if len(self.log) > 4000:
            del self.log[:1000]

    def touch(self) -> None:
        if not self.started:
            self.started = time.time()
