"""Plattform-Unterschiede an einer Stelle: Pfade, Programmsuffixe, Prozesssteuerung.

Linux ist der Maßstab; Windows bekommt eigene Datenordner, ``.exe``-Namen und eine Prozessgruppe
ohne ``os.killpg`` (das gibt es dort nicht).
"""
from __future__ import annotations

import os
import subprocess
import sys

IS_WINDOWS = sys.platform.startswith("win")
IS_LINUX = sys.platform.startswith("linux")


def data_dir() -> str:
    """Datenordner: Programme, Werkzeuge, Bibliothek."""
    eigen = os.environ.get("RETROSUITE_DATA")
    if eigen:
        return eigen
    if IS_WINDOWS:
        basis = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~\\AppData\\Local")
        return os.path.join(basis, "Retro Suite")
    return os.path.expanduser("~/.local/share/retrosuite")


def config_dir() -> str:
    """Einstellungen und Profile."""
    eigen = os.environ.get("RETROSUITE_CONFIG_DIR")
    if eigen:
        return eigen
    if IS_WINDOWS:
        basis = os.environ.get("APPDATA") or os.path.expanduser("~\\AppData\\Roaming")
        return os.path.join(basis, "Retro Suite")
    return os.path.expanduser("~/.config/retrosuite")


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
