"""Tool registry: which external programs exist, what they can do, how to get them.

Nothing in the UI hard-codes a binary; a target declares the tool it needs and the
registry answers "present / missing" with version, path and an install hint.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
from dataclasses import dataclass, field

from ..plat import data_dir, exe

APP_DATA = data_dir()
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@dataclass(frozen=True)
class ToolSpec:
    id: str
    label: str
    purpose: str
    binaries: tuple[str, ...]
    version_args: tuple[str, ...] = ("--version",)
    version_regex: str | None = None
    install_hint: str = ""
    homepage: str = ""
    # Name für "install.sh --tools <name>"; leer = nicht über den Installer zu holen
    install_id: str = ""
    # Woher der Installer es holt (kurz, für die Spalte "Quelle")
    source_label: str = ""
    # True = der Installer baut aus Quellen (Knopf heißt dann "Bauen")
    builds: bool = False
    # False = nicht aufrufen, um die Version zu ermitteln (GUI-Programme öffnen dabei Fenster)
    probe_windows: bool = True
    # False = gibt es unter Windows nicht, taucht dort gar nicht in der Liste auf
    windows: bool = True
    # Hinweis für die Windows-Fassung (install.sh/sudo gibt es dort nicht)
    windows_hint: str = ""


def display_hint(spec: "ToolSpec") -> str:
    """Installationshinweis passend zur Plattform (Windows kennt kein install.sh/sudo)."""
    if os.name == "nt":
        return spec.windows_hint or "lädt die Windows-Fassung von GitHub in den Programmordner"
    return spec.install_hint


SPECS: tuple[ToolSpec, ...] = (
    ToolSpec(
        id="extract-xiso",
        source_label="GitHub · XboxDev/extract-xiso",
        install_id="extract-xiso",
        label="extract-xiso",
        purpose="Xbox-Images (XISO) lesen, erstellen, verkleinern",
        binaries=("extract-xiso",),
        version_args=("-v",),
        version_regex=r"v([0-9][0-9.]*)",
        install_hint="install.sh --tools extract-xiso holt das Linux-Binary aus dem GitHub-Release",
        homepage="https://github.com/XboxDev/extract-xiso",
    ),
    ToolSpec(
        id="chdman",
        source_label="GitHub · mamedev/mame",
        install_id="chdman",
        label="chdman",
        purpose="CHD erzeugen/entpacken/prüfen (CD, DVD, HDD)",
        binaries=("chdman",),
        version_args=("-help",),
        version_regex=r"manager\s+([0-9][0-9.]*)",
        install_hint="sudo apt install mame-tools",
        homepage="https://github.com/mamedev/mame",
    ),
    ToolSpec(
        id="cdirip",
        builds=True,
        source_label="GitHub · jozip/cdirip",
        install_id="cdirip",
        label="cdirip",
        purpose="DiscJuggler-Images (.cdi) auspacken: Spuren plus Cuesheet",
        binaries=("cdirip",),
        version_args=("--version",),
        version_regex=r"CDIrip\s*([0-9][0-9.]*)",
        # cdirip öffnet unter Windows ohne Dateiargument einen Auswahldialog — dort nicht prüfen
        probe_windows=False,
        install_hint="install.sh --tools (aus dem Quelltext gebaut)",
        homepage="https://github.com/jozip/cdirip",
    ),
    ToolSpec(
        id="makeps3iso",
        source_label="GitHub · bucanero/ps3iso-utils",
        install_id="ps3iso",
        label="makeps3iso",
        purpose="Ordner als PS3-ISO schreiben (Volume-Label PS3VOLUME, JB-Struktur)",
        binaries=("makeps3iso",),
        version_args=("--help",),
        version_regex=r"MAKEPS3ISO\s*\(c\)\s*([0-9]{4})",
        install_hint="install.sh --tools (ps3iso-utils, vorgebaut)",
        homepage="https://github.com/bucanero/ps3iso-utils",
    ),
    ToolSpec(
        id="extractps3iso",
        source_label="GitHub · bucanero/ps3iso-utils",
        install_id="ps3iso",
        label="extractps3iso",
        purpose="PS3-ISO in einen JB-Ordner auspacken",
        binaries=("extractps3iso",),
        version_args=("--help",),
        version_regex=r"EXTRACTPS3ISO\s*\(c\)\s*([0-9]{4})",
        install_hint="install.sh --tools (ps3iso-utils, vorgebaut)",
        homepage="https://github.com/bucanero/ps3iso-utils",
    ),
    ToolSpec(
        id="splitps3iso",
        source_label="GitHub · bucanero/ps3iso-utils",
        install_id="ps3iso",
        label="splitps3iso",
        purpose="PS3-ISO in 4-GB-Teile zerlegen (FAT32-USB an der Konsole)",
        binaries=("splitps3iso",),
        version_args=("--help",),
        version_regex=r"SPLITPS3ISO\s*\(c\)\s*([0-9]{4})",
        install_hint="install.sh --tools (ps3iso-utils, vorgebaut)",
        homepage="https://github.com/bucanero/ps3iso-utils",
    ),
    ToolSpec(
        id="maxcso",
        source_label="Arch · maxcso",
        install_id="maxcso",
        label="maxcso",
        purpose="ISO nach CSO/ZSO packen und zurück",
        binaries=("maxcso",),
        # maxcso kennt kein --version; die erste Hilfezeile nennt die Version.
        version_args=("--help",),
        version_regex=r"maxcso v?([0-9][0-9.]*)",
        install_hint="install.sh --tools maxcso holt das Arch-Binärpaket (kein Bau nötig); Quellbau nur als Rückfall",
        homepage="https://github.com/unknownbrackets/maxcso",
    ),
    ToolSpec(
        id="dolphin-tool",
        source_label="dolphin-emu.org · AppImage",
        install_id="dolphin-tool",
        label="dolphin-tool",
        purpose="RVZ/WIA/GCZ umwandeln und prüfen (GameCube, Wii)",
        binaries=("dolphin-tool",),
        # The Dolphin binary has no --version; the wrapper installed by
        # install.sh --tools answers --ds-version with the release tag.
        version_args=("--ds-version",),
        version_regex=r"([0-9][0-9a-z.\-]*)",
        install_hint="install.sh --tools holt das offizielle AppImage (ohne root)",
        homepage="https://dolphin-emu.org/",
    ),
    ToolSpec(
        id="wit",
        source_label="GitHub · Wiimm/wiimms-iso-tools",
        install_id="wit",
        label="wit (Wiimms ISO Tools)",
        purpose="Wii/GameCube: ISO, WBFS, WIA",
        binaries=("wit",),
        version_args=("--version",),
        version_regex=r"v?([0-9]+[0-9a-z.]*)",
        install_hint="install.sh --tools holt das Debian-Paket ohne root (sudo apt install wit)",
        homepage="https://github.com/Wiimm/wiimms-iso-tools",
    ),
    ToolSpec(
        id="xorriso",
        source_label="GNU · xorriso",
        install_id="xorriso",
        label="xorriso",
        purpose="ISO9660/UDF-Images bauen und entpacken",
        binaries=("xorriso",),
        version_args=("-version",),
        version_regex=r"xorriso version\s*:?\s*([0-9][0-9.]*)",
        install_hint="sudo apt install xorriso",
        homepage="https://www.gnu.org/software/xorriso/",
    ),
    ToolSpec(
        id="genisoimage",
        windows=False,          # gibt es unter Windows nicht — dort nicht in der Liste
        source_label="Debian · genisoimage",
        label="genisoimage",
        purpose="ISO9660/UDF schreiben (Fallback)",
        binaries=("genisoimage", "mkisofs"),
        version_args=("--version",),
        version_regex=r"mkisofs ([0-9][0-9.]*)",
        install_hint="sudo apt install genisoimage",
        homepage="https://packages.debian.org/sid/genisoimage",
    ),
    ToolSpec(
        id="psxpackager",
        probe_windows=False,   # öffnet unter Windows sein eigenes Fenster
        source_label="GitHub · RupertAvery/PSXPackager",
        install_id="psxpackager",
        label="PSXPackager",
        purpose="PS1-Images nach PBP (EBOOT) und zurück",
        binaries=("psxpackager",),
        # Das .NET-Programm kennt kein --version; der Wrapper beantwortet --ds-version.
        version_args=("--ds-version",),
        version_regex=r"v?([0-9][0-9.a-z+\-]*)",
        install_hint="install.sh --tools holt das Linux-Release von GitHub (ohne root)",
        homepage="https://github.com/RupertAvery/PSXPackager",
    ),
    ToolSpec(
        id="7z",
        source_label="GitHub · ip7z/7zip",
        install_id="7z",
        label="7z (7-Zip)",
        purpose="Archive entpacken und erzeugen (ZIP, 7z, RAR, TAR …)",
        binaries=("7zz", "7zzs", "7z", "7za"),
        # 7-Zip kennt kein --version; die Hilfe beginnt mit der Versionszeile
        # ("7-Zip (z) 25.01 (x64) : …").
        version_args=("--help",),
        version_regex=r"7-Zip\s*(?:\([a-z]\))?\s*v?([0-9][0-9.]*)",
        install_hint="install.sh --tools 7z holt das offizielle 7-Zip-Binary (ohne root)",
        homepage="https://github.com/ip7z/7zip",
    ),
    ToolSpec(
        id="ps3dec",
        source_label="GitHub · Redrrx/ps3dec",
        install_id="ps3dec",
        label="ps3dec",
        purpose="PS3-ISO mit dem Disc-Key entschlüsseln (EBOOT wird ELF)",
        binaries=("ps3dec",),
        version_args=("--version",),
        version_regex=r"ps3decrs\s+([0-9][0-9.]*)",
        install_hint="install.sh --tools ps3dec holt das Release-Binary (MIT)",
        homepage="https://github.com/Redrrx/ps3dec",
    ),
)

SPEC_BY_ID = {spec.id: spec for spec in SPECS}


def _candidate_paths(spec: ToolSpec, override: str | None) -> list[str]:
    paths: list[str] = []
    if override:
        paths.append(override)
    env = os.environ.get("RETROSUITE_BIN_" + spec.id.upper().replace("-", "_"))
    if env:
        paths.append(env)
    for name in spec.binaries:
        paths.append(os.path.join(APP_DATA, "bin", exe(name)))
        # Werkzeuge, die als ganzes Bündel (mit DLLs) in einem eigenen Ordner liegen
        paths.append(os.path.join(APP_DATA, "wit", "bin", exe(name)))
        paths.append(os.path.join(APP_DATA, "xorriso", exe(name)))
        if name in ("dolphin-tool", "DolphinTool"):
            paths.append(os.path.join(APP_DATA, "dolphin", "DolphinTool.exe"))
        paths.append(os.path.join(HERE, "..", "bin", exe(name)))
        found = shutil.which(exe(name)) or shutil.which(name)
        if found:
            paths.append(found)
    return [os.path.abspath(os.path.expanduser(p)) for p in paths]


def child_env() -> dict[str, str]:
    """Environment for tool subprocesses, including bundled libraries.

    ``install.sh --tools`` places e.g. libutf8proc next to chdman; such
    libraries live in ``<data>/lib/usr/lib/x86_64-linux-gnu``.
    """
    env = os.environ.copy()
    libdir = os.path.join(APP_DATA, "lib", "usr", "lib", "x86_64-linux-gnu")
    if os.path.isdir(libdir):
        existing = env.get("LD_LIBRARY_PATH", "")
        env["LD_LIBRARY_PATH"] = libdir + (":" + existing if existing else "")
    if os.name == "nt":
        # Bündel (wit/Cygwin, Dolphin) brauchen ihre DLLs im Suchpfad
        for extra in (
            os.path.join(APP_DATA, "wit", "bin"),
            os.path.join(APP_DATA, "dolphin"),
            os.path.join(APP_DATA, "xorriso"),
        ):
            if os.path.isdir(extra):
                env["PATH"] = extra + os.pathsep + env.get("PATH", "")
    return env


def default_path(name: str) -> str | None:
    """Path of a tool from a lazily created default registry."""
    global _DEFAULT_REGISTRY
    if _DEFAULT_REGISTRY is None:
        try:
            _DEFAULT_REGISTRY = ToolRegistry()
        except Exception:  # noqa: BLE001 - detection must never break on tools
            return None
    return _DEFAULT_REGISTRY.path(name)


_DEFAULT_REGISTRY: ToolRegistry | None = None


@dataclass
class Tool:
    spec: ToolSpec
    path: str | None = None
    version: str = ""
    error: str = ""

    @property
    def available(self) -> bool:
        return bool(self.path)

    @property
    def status_text(self) -> str:
        if self.available:
            return f"vorhanden{(' · v' + self.version) if self.version else ''}"
        return "fehlt"

    def probe(self) -> None:
        if not self.path:
            return
        if os.name == "nt" and not self.spec.probe_windows:
            return
        if not self.spec.version_args:
            return
        try:
            done = subprocess.run(
                [self.path, *self.spec.version_args],
                capture_output=True,
                text=True,
                timeout=8,
                errors="replace",
                env=child_env(),
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            self.error = str(exc)
            return
        output = (done.stdout or "") + (done.stderr or "")
        if self.spec.version_regex:
            match = re.search(self.spec.version_regex, output, re.IGNORECASE)
            if match:
                self.version = match.group(1).strip(" .")


class ToolRegistry:
    """Looks up every known tool once, and can be re-probed on demand."""

    def __init__(self, overrides: dict[str, str] | None = None):
        self.overrides = overrides or {}
        self.tools: dict[str, Tool] = {}
        self.refresh()

    @staticmethod
    def installer() -> str | None:
        """Pfad zum Installer, der die Werkzeuge nach $DATA/bin holt (von install.sh kopiert)."""
        pfad = os.path.join(APP_DATA, "install.sh")
        return pfad if os.access(pfad, os.X_OK) else None

    def installer_available(self) -> bool:
        return self.installer() is not None

    def refresh(self) -> None:
        self.tools = {}
        for spec in SPECS:
            if os.name == "nt" and not spec.windows:
                continue
            tool = Tool(spec)
            for candidate in _candidate_paths(spec, self.overrides.get(spec.id)):
                if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
                    tool.path = candidate
                    break
            tool.probe()
            self.tools[spec.id] = tool

    def get(self, tool_id: str) -> Tool | None:
        return self.tools.get(tool_id)

    def require(self, tool_id: str) -> Tool:
        tool = self.get(tool_id)
        if tool is None:
            raise KeyError(f"unbekanntes Werkzeug: {tool_id}")
        return tool

    def available(self, tool_id: str) -> bool:
        tool = self.get(tool_id)
        return bool(tool and tool.available)

    def path(self, tool_id: str) -> str | None:
        tool = self.get(tool_id)
        return tool.path if tool else None

    def summary(self) -> str:
        present = [t.spec.label for t in self.tools.values() if t.available]
        missing = [t.spec.label for t in self.tools.values() if not t.available]
        return f"{len(present)} von {len(self.tools)} Werkzeugen vorhanden" + (
            f" (fehlt: {', '.join(missing)})" if missing else ""
        )
