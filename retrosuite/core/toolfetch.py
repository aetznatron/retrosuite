"""Werkzeuge unter Windows holen — ohne bash.

Unter Linux erledigt das ``install.sh``; Windows hat keine Shell dafür, also macht die App es
selbst: herunterladen (urllib), entpacken (``zipfile``, für 7z das mitgelieferte ``tar.exe``, das
libarchive-7z lesen kann) und in ``data/bin`` neben der EXE legen.

Aufruf aus der App: ``RetroSuite.exe --install-tools <id> …`` (eigener Prozess, Ausgabe im Log).
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import urllib.request
import zipfile
from dataclasses import dataclass

from ..plat import IS_WINDOWS, data_dir, exe

USER_AGENT = "RetroSuite/1.0 (+https://github.com/aetznatron/retrosuite)"
# GitHub liefert ohne "Accept" ein 404 auf Release-Downloads (curl setzt den Header selbst)
HEADERS = {"User-Agent": USER_AGENT, "Accept": "*/*"}


@dataclass(frozen=True)
class Asset:
    """Eine Datei vom Anbieter: URL, Packformat, was daraus wohin wandert."""

    repo: str | None                 # GitHub-Repo für "neueste Version", sonst direkte URL
    asset: str                       # Dateiname im Release (oder Pfad, wenn repo fehlt)
    kind: str                        # "zip" | "7z" | "exe-installer"
    binary: str                      # erwartete EXE nach der Installation
    folder: bool = False             # ganzes Archiv nach bin/ (Beigaben wie Resources/)
    args: tuple[str, ...] = ()       # Zusatzargumente für .exe-Installer
    tree: str = ""                   # Zielordner unter data_dir() für Bündel mit DLLs
    nested: bool = False             # Zip enthält noch ein tar.gz
    members: tuple[str, ...] = ()    # nur diese Dateien nach bin/ übernehmen
    tag_filter: str = ""             # Regex für Tag-Ermittlung (sonst "latest")


# Werkzeuge, die es für Windows gibt. Alles andere bleibt dort deaktiviert.
WINDOWS_ASSETS: dict[str, Asset] = {
    "extract-xiso": Asset(
        repo="XboxDev/extract-xiso",
        asset="extract-xiso-Win64_Release.zip",
        kind="zip",
        binary="extract-xiso.exe",
    ),
    "psxpackager": Asset(
        repo="RupertAvery/PSXPackager",
        asset="psxpackager-win-x64.zip",
        kind="zip",
        binary="psxpackager.exe",
        folder=True,          # Resources/ (BASE.PBP, gameInfo.db) muss daneben liegen
    ),
    "maxcso": Asset(
        repo="unknownbrackets/maxcso",
        asset="maxcso_v1.13.0_windows.7z",
        kind="7z",
        binary="maxcso.exe",
    ),
    "ps3dec": Asset(
        # Rust-Release: ps3dec.exe liegt im ZIP auf der obersten Ebene
        repo="Redrrx/ps3dec",
        asset="ps3dec-x86_64-pc-windows-msvc.zip",
        kind="zip",
        binary="ps3dec.exe",
    ),
    "chdman": Asset(
        repo="mamedev/mame",
        asset="mame{tag_numbers}b_x64.exe",   # selbstentpackendes 7z der MAME-Binaries
        kind="sfx7z",
        binary="chdman.exe",
    ),
    "wit": Asset(
        repo=None,
        asset="https://wit.wiimm.de/download/wit-v3.05a-r8638-cygwin64.zip",
        kind="zip",
        binary="wit.exe",
        tree="wit",                            # Cygwin-Bundle in eigenem Ordner
    ),
    "dolphin-tool": Asset(
        repo="dolphin-emu/dolphin",
        asset="dolphin-{tag}-x64.7z",          # von dl.dolphin-emu.org, nicht von GitHub
        kind="7z",
        binary="DolphinTool.exe",
        tree="dolphin",
        tag_filter=r"^[0-9]{4}[a-z]?$",
    ),
    "xorriso": Asset(
        repo="dEajL3kA/xorriso-win32",
        asset="xorriso-win32.{tag}.zip",       # MSYS2-Build: braucht msys-2.0.dll neben dem EXE
        kind="zip",
        binary="xorriso.exe",
        tree="xorriso",
    ),
    "makeps3iso": Asset(
        repo="bucanero/ps3iso-utils",
        asset="ps3iso-{tag}-Win64.zip",        # enthält build.tar.gz mit allen vier EXEn
        kind="zip",
        binary="makeps3iso.exe",
        nested=True,
    ),
    "extractps3iso": Asset(
        repo="bucanero/ps3iso-utils",
        asset="ps3iso-{tag}-Win64.zip",
        kind="zip",
        binary="extractps3iso.exe",
        nested=True,
    ),
    "splitps3iso": Asset(
        repo="bucanero/ps3iso-utils",
        asset="ps3iso-{tag}-Win64.zip",
        kind="zip",
        binary="splitps3iso.exe",
        nested=True,
    ),
    "cdirip": Asset(
        repo=None,
        asset="https://github.com/aetznatron/retrosuite/releases/latest/download/cdirip-windows-x64.zip",
        kind="zip",
        binary="cdirip.exe",
    ),
    "7z": Asset(
        repo="ip7z/7zip",
        asset="7z{tag_no_dot}-x64.exe",
        # Der Installer verlangt Administratorrechte ("erhöhte Rechte"); wir schneiden
        # stattdessen den PE-Stub ab und entpacken das 7z mit tar.exe (libarchive).
        kind="sfx-strip",
        members=("7z.exe", "7z.dll", "License.txt"),
        binary="7z.exe",
        args=("/S",),
    ),
}


def supported(tool_id: str) -> bool:
    return tool_id in WINDOWS_ASSETS


def summary() -> list[str]:
    return sorted(WINDOWS_ASSETS)


def _api(url: str):
    request = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(request, timeout=30) as answer:
        return json.load(answer)


def _latest_tag(repo: str, muster: str = "") -> str:
    """Tag der neuesten Version — per Release, oder per Tag-Liste wenn ein Muster passt."""
    if muster:
        import re

        for eintrag in _api(f"https://api.github.com/repos/{repo}/tags?per_page=30"):
            name = str(eintrag["name"])
            if re.search(muster, name):
                return name
    return str(_api(f"https://api.github.com/repos/{repo}/releases/latest")["tag_name"])


def _download(url: str, target: str, log) -> None:
    request = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(request, timeout=120) as answer, open(target, "wb") as handle:
        gesamt = int(answer.headers.get("Content-Length") or 0)
        gelesen = 0
        while True:
            block = answer.read(1 << 20)
            if not block:
                break
            handle.write(block)
            gelesen += len(block)
            if gesamt:
                log(f"  … {gelesen * 100 // gesamt} % von {gesamt // 1024} KiB")
    log(f"  geladen: {os.path.basename(target)} ({os.path.getsize(target) // 1024} KiB)")


def _unpack(archiv: str, ziel: str, kind: str, log) -> None:
    os.makedirs(ziel, exist_ok=True)
    if kind == "zip":
        with zipfile.ZipFile(archiv) as paket:
            paket.extractall(ziel)
        # ps3iso-utils liefert ein tar.gz in einem zip
        for name in os.listdir(ziel):
            if name.lower().endswith((".tar.gz", ".tgz")):
                inner = os.path.join(ziel, name)
                tar = shutil.which("tar") or r"C:\Windows\System32\tar.exe"
                subprocess.run([tar, "-xzf", inner, "-C", ziel], capture_output=True)
                os.remove(inner)
        return
    if kind == "7z":
        # Windows bringt bsdtar mit (libarchive), das kann 7z lesen
        tar = shutil.which("tar") or r"C:\Windows\System32\tar.exe"
        done = subprocess.run([tar, "-xf", archiv, "-C", ziel], capture_output=True, text=True)
        if done.returncode != 0:
            raise RuntimeError(f"7z entpacken fehlgeschlagen: {(done.stderr or done.stdout)[:200]}")
        return
    raise RuntimeError(f"unbekanntes Format: {kind}")


# Beigaben des 7-Zip-Installers, die im Werkzeugordner nur stören
INSTALLER_RESTE = (
    "Uninstall.exe",
    "History.txt",
    "descript.ion",
    "7zFM.exe",
    "7zG.exe",
    "7z.sfx",
    "7zCon.sfx",
    "readme.txt",
)


def _cleanup(bin_ordner: str, log) -> None:
    for name in INSTALLER_RESTE:
        pfad = os.path.join(bin_ordner, name)
        if os.path.isfile(pfad):
            try:
                os.remove(pfad)
            except OSError:
                log(f"  konnte {name} nicht entfernen")


def _flatten(ziel: str) -> None:
    """Ein einzelnes Unterverzeichnis nach oben ziehen (``wit-…/bin`` → ``wit/bin``)."""
    eintraege = [name for name in os.listdir(ziel) if not name.startswith(".")]
    unterordner = [name for name in eintraege if os.path.isdir(os.path.join(ziel, name))]
    if len(unterordner) != 1 or len(eintraege) != 1:
        return
    innen = os.path.join(ziel, unterordner[0])
    for name in os.listdir(innen):
        shutil.move(os.path.join(innen, name), os.path.join(ziel, name))
    os.rmdir(innen)


def _find_binary(wurzel: str, name: str) -> str | None:
    for pfad, _ordner, dateien in os.walk(wurzel):
        for datei in dateien:
            if datei.lower() == name.lower():
                return os.path.join(pfad, datei)
    return None


def _tmp_dir() -> str:
    """Arbeitsordner für Downloads und Entpacken — im Datenordner, nicht in %TEMP%."""
    folder = os.path.join(data_dir(), "tmp")
    os.makedirs(folder, exist_ok=True)
    return folder


def _overlay_offset(daten: bytes) -> int:
    """Offset, an dem der PE-Overlay (das angehängte 7z) beginnt."""
    if daten[:2] != b"MZ":
        raise RuntimeError("keine PE-Datei")
    pe = int.from_bytes(daten[0x3C:0x40], "little")
    if daten[pe:pe + 4] != b"PE\0\0":
        raise RuntimeError("PE-Kopf nicht gefunden")
    anzahl = int.from_bytes(daten[pe + 6:pe + 8], "little")
    groesse_optional = int.from_bytes(daten[pe + 20:pe + 22], "little")
    kopf = pe + 24 + groesse_optional
    ende = 0
    for nummer in range(anzahl):
        eintrag = kopf + nummer * 40
        roh = int.from_bytes(daten[eintrag + 16:eintrag + 20], "little")
        laenge = int.from_bytes(daten[eintrag + 20:eintrag + 24], "little")
        ende = max(ende, roh + laenge)
    return ende


def _strip_stub(exe_pfad: str, tmp: str) -> str:
    """Selbstentpackendes 7z in ein reines .7z verwandeln (ohne den Stub auszuführen)."""
    with open(exe_pfad, "rb") as handle:
        daten = handle.read()
    stelle = _overlay_offset(daten)
    while stelle < len(daten) and daten[stelle:stelle + 6] != b"7z\xbc\xaf\x27\x1c":
        stelle += 1
        if stelle > _overlay_offset(daten) + 4096:
            raise RuntimeError("7z-Signatur hinter dem PE-Stub nicht gefunden")
    ziel = os.path.join(tmp, "archiv.7z")
    with open(ziel, "wb") as handle:
        handle.write(daten[stelle:])
    return ziel


def install(tool_id: str, log=print) -> tuple[bool, str]:
    """Ein Werkzeug nach ``bin`` holen. Gibt (ok, Meldung) zurück."""
    quelle = WINDOWS_ASSETS.get(tool_id)
    if quelle is None:
        return False, f"{tool_id}: für Windows kein Download hinterlegt"
    if not IS_WINDOWS:
        return False, f"{tool_id}: nur für Windows gedacht"

    bin_ordner = os.path.join(data_dir(), "bin")
    os.makedirs(bin_ordner, exist_ok=True)
    tmp = tempfile.mkdtemp(prefix="retrosuite-", dir=_tmp_dir())
    try:
        if quelle.asset.startswith("http"):
            url = quelle.asset
        else:
            tag = _latest_tag(quelle.repo or "", quelle.tag_filter)
            name = quelle.asset.format(
                tag=tag,
                tag_no_dot=tag.replace(".", "").lstrip("v"),
                tag_numbers="".join(ch for ch in tag if ch.isdigit()),
            )
            if quelle.repo == "dolphin-emu/dolphin":
                url = f"https://dl.dolphin-emu.org/releases/{tag}/{name}"
            else:
                url = f"https://github.com/{quelle.repo}/releases/download/{tag}/{name}"
        ziel = os.path.join(tmp, os.path.basename(url))
        log(f"  {tool_id}: {url}")
        _download(url, ziel, log)

        if quelle.kind == "sfx-strip":
            log("  selbstentpackendes 7z wird ohne Installer entpackt …")
            archiv = _strip_stub(ziel, tmp)
            entpackt = os.path.join(tmp, "x")
            _unpack(archiv, entpackt, "7z", log)
            geholt = 0
            for member in quelle.members:
                gefunden = _find_binary(entpackt, member)
                if gefunden:
                    shutil.copy2(gefunden, os.path.join(bin_ordner, member))
                    geholt += 1
            if not os.path.isfile(os.path.join(bin_ordner, "7z.exe")):
                return False, f"{tool_id}: 7z.exe nicht im Archiv"
            log(f"  {geholt} Dateien nach {bin_ordner}")
            return True, f"{tool_id}: {os.path.join(bin_ordner, '7z.exe')}"

        if quelle.tree:
            ziel_baum = os.path.join(data_dir(), quelle.tree)
            shutil.rmtree(ziel_baum, ignore_errors=True)
            _unpack(ziel, ziel_baum, quelle.kind, log)
            _flatten(ziel_baum)
            log(f"  entpackt nach {ziel_baum}")
        elif quelle.kind == "sfx7z":
            log("  selbstentpackendes 7z wird entpackt …")
            entpackt = os.path.join(tmp, "x")
            os.makedirs(entpackt, exist_ok=True)
            done = subprocess.run([ziel, "-y", f"-o{entpackt}"], capture_output=True, text=True, timeout=600)
            if not _find_binary(entpackt, quelle.binary):
                # Rückfall: mit 7-Zip entpacken (wird bei Bedarf vorher geholt)
                sieben = os.path.join(bin_ordner, "7z.exe")
                if not os.path.isfile(sieben):
                    log("  dafür wird 7-Zip gebraucht — wird geholt")
                    install("7z", log=log)
                if os.path.isfile(sieben):
                    subprocess.run([sieben, "x", "-y", f"-o{entpackt}", ziel], capture_output=True, timeout=600)
            gefunden = _find_binary(entpackt, quelle.binary)
            if gefunden is None:
                return False, f"{tool_id}: {quelle.binary} nicht im Archiv ({done.returncode})"
            shutil.copy2(gefunden, os.path.join(bin_ordner, quelle.binary))
            return True, f"{tool_id}: {quelle.binary} in {bin_ordner}"
        elif quelle.kind == "exe-installer":
            log("  Installer läuft still …")
            done = subprocess.run(
                [ziel, *quelle.args, f"/D={bin_ordner}"], capture_output=True, text=True, timeout=300
            )
            if done.returncode != 0:
                return False, f"{tool_id}: Installer endete mit {done.returncode}"
            _cleanup(bin_ordner, log)
        elif quelle.folder:
            _unpack(ziel, bin_ordner, quelle.kind, log)
        else:
            entpackt = os.path.join(tmp, "x")
            _unpack(ziel, entpackt, quelle.kind, log)
            gefunden = _find_binary(entpackt, quelle.binary)
            if gefunden is None:
                return False, f"{tool_id}: {quelle.binary} nicht im Archiv"
            shutil.copy2(gefunden, os.path.join(bin_ordner, quelle.binary))
            for begleiter in ("LICENSE.txt", "LICENSE", "readme.txt", "README.txt"):
                neben = os.path.join(os.path.dirname(gefunden), begleiter)
                if os.path.isfile(neben):
                    shutil.copy2(neben, bin_ordner)

        ziel_binary = _find_binary(bin_ordner if not quelle.tree else os.path.join(data_dir(), quelle.tree), quelle.binary)
        if ziel_binary is None:
            return False, f"{tool_id}: {quelle.binary} liegt nicht in {bin_ordner}"
        return True, f"{tool_id}: {ziel_binary}"
    except Exception as exc:  # noqa: BLE001 - jede Panne soll als Meldung ankommen
        return False, f"{tool_id}: {type(exc).__name__}: {exc}"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def install_many(tool_ids: list[str], log=print) -> tuple[int, int]:
    """Mehrere Werkzeuge; gibt (ok, fehlgeschlagen) zurück."""
    ok = fehler = 0
    for tool_id in tool_ids:
        erfolg, meldung = install(tool_id, log=log)
        log(("✓ " if erfolg else "✗ ") + meldung)
        ok += 1 if erfolg else 0
        fehler += 0 if erfolg else 1
    return ok, fehler


def missing() -> list[str]:
    """Windows-Werkzeuge, die noch nicht in ``bin`` liegen."""
    from . import tools as tools_mod

    registry = tools_mod.ToolRegistry()
    return [tool_id for tool_id in WINDOWS_ASSETS if not registry.available(tool_id)]


__all__ = ["Asset", "WINDOWS_ASSETS", "supported", "summary", "install", "install_many", "missing", "exe"]
