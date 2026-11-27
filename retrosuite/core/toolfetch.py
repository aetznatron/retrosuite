"""Werkzeuge unter Windows holen — ohne bash.

Unter Linux erledigt das ``install.sh``; Windows hat keine Shell dafür, also macht die App es
selbst: herunterladen (urllib), entpacken (``zipfile``, für 7z das mitgelieferte ``tar.exe``, das
libarchive-7z lesen kann) und nach ``%LOCALAPPDATA%\\Retro Suite\\bin`` legen.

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


@dataclass(frozen=True)
class Asset:
    """Eine Datei vom Anbieter: URL, Packformat, was daraus wohin wandert."""

    repo: str | None                 # GitHub-Repo für "neueste Version", sonst direkte URL
    asset: str                       # Dateiname im Release (oder Pfad, wenn repo fehlt)
    kind: str                        # "zip" | "7z" | "exe-installer"
    binary: str                      # erwartete EXE nach der Installation
    folder: bool = False             # ganzes Archiv nach bin/ (Beigaben wie Resources/)
    args: tuple[str, ...] = ()       # Zusatzargumente für .exe-Installer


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
    "7z": Asset(
        repo="ip7z/7zip",
        asset="7z{tag_no_dot}-x64.exe",
        kind="exe-installer",
        binary="7z.exe",
        args=("/S",),
    ),
}


def supported(tool_id: str) -> bool:
    return tool_id in WINDOWS_ASSETS


def summary() -> list[str]:
    return sorted(WINDOWS_ASSETS)


def _latest_tag(repo: str) -> str:
    url = f"https://api.github.com/repos/{repo}/releases/latest"
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=30) as answer:
        return str(json.load(answer)["tag_name"])


def _download(url: str, target: str, log) -> None:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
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


def _find_binary(wurzel: str, name: str) -> str | None:
    for pfad, _ordner, dateien in os.walk(wurzel):
        for datei in dateien:
            if datei.lower() == name.lower():
                return os.path.join(pfad, datei)
    return None


def install(tool_id: str, log=print) -> tuple[bool, str]:
    """Ein Werkzeug nach ``bin`` holen. Gibt (ok, Meldung) zurück."""
    quelle = WINDOWS_ASSETS.get(tool_id)
    if quelle is None:
        return False, f"{tool_id}: für Windows kein Download hinterlegt"
    if not IS_WINDOWS:
        return False, f"{tool_id}: nur für Windows gedacht"

    bin_ordner = os.path.join(data_dir(), "bin")
    os.makedirs(bin_ordner, exist_ok=True)
    tmp = tempfile.mkdtemp(prefix="retrosuite-")
    try:
        if quelle.repo:
            tag = _latest_tag(quelle.repo)
            name = quelle.asset.format(tag=tag, tag_no_dot=tag.replace(".", "").lstrip("v"))
            url = f"https://github.com/{quelle.repo}/releases/download/{tag}/{name}"
        else:
            url = quelle.asset
        ziel = os.path.join(tmp, os.path.basename(url))
        log(f"  {tool_id}: {url}")
        _download(url, ziel, log)

        if quelle.kind == "exe-installer":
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

        if not shutil.which(os.path.join(bin_ordner, quelle.binary)):
            return False, f"{tool_id}: {quelle.binary} liegt nicht in {bin_ordner}"
        return True, f"{tool_id}: {quelle.binary} in {bin_ordner}"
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
