"""Plattform-Unterschiede an einer Stelle: Pfade, Programmsuffixe, Prozesssteuerung.

Linux ist der Maßstab; Windows bekommt eigene Datenordner, ``.exe``-Namen und eine Prozessgruppe
ohne ``os.killpg`` (das gibt es dort nicht).
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile

IS_WINDOWS = sys.platform.startswith("win")
IS_LINUX = sys.platform.startswith("linux")


def program_dir() -> str:
    """Ordner, in dem das Programm liegt (portabler Bezugspunkt unter Windows)."""
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    # Aus dem Quelltext gestartet: Projektordner (eine Ebene über dem Paket)
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def data_dir() -> str:
    """Datenordner: Programme, Werkzeuge, Bibliothek."""
    eigen = os.environ.get("RETROSUITE_DATA")
    if eigen:
        return eigen
    if IS_WINDOWS:
        # Portabel: alles liegt neben der EXE, nichts in %LOCALAPPDATA%
        return os.path.join(program_dir(), "data")
    return os.path.expanduser("~/.local/share/retrosuite")


def config_dir() -> str:
    """Einstellungen und Profile."""
    eigen = os.environ.get("RETROSUITE_CONFIG_DIR")
    if eigen:
        return eigen
    if IS_WINDOWS:
        return os.path.join(program_dir(), "config")
    return os.path.expanduser("~/.config/retrosuite")


def cache_dir() -> str:
    """Zwischenlager für entpackte Images und Prüfungen."""
    if IS_WINDOWS:
        return os.path.join(data_dir(), "cache")
    basis = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    return os.path.join(basis, "retrosuite")


def cache_base() -> str:
    """Wurzel für Zwischenlager (RETROSUITE_CACHE hat Vorrang)."""
    return os.environ.get("RETROSUITE_CACHE") or cache_dir()


def exe(name: str) -> str:
    """Programmname mit Plattform-Endung (``chdman`` → ``chdman.exe``)."""
    if IS_WINDOWS and not name.lower().endswith((".exe", ".bat", ".cmd")):
        return name + ".exe"
    return name


def start_kwargs() -> dict:
    """Argumente für ``subprocess.Popen``, damit ein Auftrag abbrechbar bleibt."""
    if IS_WINDOWS:
        # Eigene Prozessgruppe: Strg-C im Terminal trifft das Werkzeug dann nicht
        return {"creationflags": getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)}
    return {"start_new_session": True}


def stop_process(proc: subprocess.Popen, hart: bool = False) -> None:
    """Prozess samt Kindern beenden — ohne ``os.killpg`` auf Windows."""
    if proc.poll() is not None:
        return
    if IS_WINDOWS:
        # taskkill beendet den ganzen Baum; terminate() allein lässt Kinder weiterlaufen
        befehl = ["taskkill", "/F", "/T", "/PID", str(proc.pid)]
        try:
            subprocess.run(befehl, capture_output=True, timeout=10)
            return
        except (OSError, subprocess.TimeoutExpired):
            pass
        try:
            proc.kill() if hart else proc.terminate()
        except OSError:
            pass
        return
    import signal

    sig = signal.SIGKILL if hart else signal.SIGTERM
    try:
        os.killpg(os.getpgid(proc.pid), sig)
    except OSError:
        try:
            proc.send_signal(sig)
        except OSError:
            pass


def no_window_flags(existing: int = 0) -> int:
    """Zusatzflags für Kindprozesse: unter Windows kein Konsolenfenster aufziehen.

    Eine ``--windowed``-Anwendung hat keine Konsole; jeder Aufruf von ``chdman --version``
    oder ``7z`` würde sonst ein Fenster aufblitzen lassen.
    """
    if IS_WINDOWS:
        return existing | getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return existing


def _install_no_window_popen() -> None:
    """Alle ``subprocess``-Aufrufe im Prozess ohne Konsolenfenster starten (nur Windows)."""
    if not IS_WINDOWS:
        return
    basis = subprocess.Popen
    if getattr(basis, "_retrosuite_nowindow", False):
        return

    class NoWindowPopen(basis):  # type: ignore[misc, valid-type]
        _retrosuite_nowindow = True

        def __init__(self, *args, **kwargs):
            kwargs["creationflags"] = no_window_flags(int(kwargs.get("creationflags") or 0))
            super().__init__(*args, **kwargs)

    subprocess.Popen = NoWindowPopen  # type: ignore[assignment]


_install_no_window_popen()


def prepare_portable(log=None) -> str | None:
    """Unter Windows alle Schreiborte in den Programmordner legen.

    Legt ``data/``, ``config/``, ``cache/`` und ``tmp/`` an, richtet ``TEMP``/``TMP``
    dorthin (damit auch ``tempfile`` und die Werkzeuge dort schreiben) und übernimmt
    einmalig Werkzeuge aus einem früheren ``%LOCALAPPDATA%\\Retro Suite``.
    Gibt einen Hinweis zurück, wenn der Ordner nicht beschreibbar ist.
    """
    if not IS_WINDOWS:
        return None
    ziel = data_dir()
    ordner = [
        ziel,
        os.path.join(ziel, "bin"),
        os.path.join(ziel, "tmp"),
        cache_dir(),
        config_dir(),
    ]
    try:
        for pfad in ordner:
            os.makedirs(pfad, exist_ok=True)
        probe = os.path.join(ziel, "tmp", ".schreibtest")
        with open(probe, "w", encoding="utf-8") as handle:
            handle.write("ok")
        os.remove(probe)
    except OSError as fehler:
        return (
            f"Der Programmordner ist nicht beschreibbar ({fehler}).\n"
            "Retro Suite ist portabel: bitte den Ordner an einen Platz kopieren, "
            "an dem geschrieben werden darf (z. B. D:\\Programme\\RetroSuite)."
        )

    # Temporäre Dateien gehören ebenfalls in den Programmordner
    for name in ("TEMP", "TMP"):
        os.environ[name] = os.path.join(ziel, "tmp")
    tempfile.tempdir = os.path.join(ziel, "tmp")

    # Einmalige Übernahme aus der früheren Installation
    alt = os.path.join(os.environ.get("LOCALAPPDATA") or "", "Retro Suite")
    marker = os.path.join(ziel, ".aus-localappdata-uebernommen")
    if alt and os.path.isdir(alt) and not os.path.exists(marker):
        kopiert = 0
        for zweig in ("bin", "dolphin", "wit", "xorriso"):
            quelle = os.path.join(alt, zweig)
            if not os.path.isdir(quelle):
                continue
            for wurzel, _verzeichnisse, dateien in os.walk(quelle):
                relativ = os.path.relpath(wurzel, alt)
                os.makedirs(os.path.join(ziel, relativ), exist_ok=True)
                for datei in dateien:
                    von = os.path.join(wurzel, datei)
                    nach = os.path.join(ziel, relativ, datei)
                    if os.path.exists(nach):
                        continue
                    try:
                        shutil.copy2(von, nach)
                        kopiert += 1
                    except OSError:
                        pass
        try:
            with open(marker, "w", encoding="utf-8") as handle:
                handle.write(alt)
        except OSError:
            pass
        if log and kopiert:
            log(f"{kopiert} Dateien aus {alt} übernommen")
    return None
