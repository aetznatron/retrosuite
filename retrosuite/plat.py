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
