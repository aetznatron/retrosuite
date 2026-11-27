"""Cuesheets, GDI-Listen und Playlists lesen, prüfen und reparieren.

Die drei Formate sind Text und gehen beim Kopieren zwischen Windows und NAS
gern kaputt: Groß-/Kleinschreibung der Dateinamen (Windows kennt sie nicht,
Linux schon), absolute Pfade aus einem anderen Rechner, fehlende Spuren. Hier
steht die Prüfung und die Reparatur, die das ohne Handarbeit geradezieht.
"""

from __future__ import annotations

import os
import re
import shutil

CUE_KINDS = ("cue", "gdi", "m3u")

FILE_LINE = re.compile(r'^\s*FILE\s+(?:"(?P<quoted>[^"]+)"|(?P<plain>\S+))', re.IGNORECASE)
TRACK_LINE = re.compile(r"^\s*TRACK\s+(\d+)", re.IGNORECASE)
INDEX_LINE = re.compile(r"^\s*INDEX\s+01\b", re.IGNORECASE)


def read_text(path: str) -> str:
    """Inhalt der Textdatei (CUE/GDI/M3U) lesen."""
    with open(path, encoding="utf-8", errors="replace") as handle:
        return handle.read()


def _quote(name: str) -> str:
    return f'"{name}"' if " " in name else name


def references(path: str, text: str) -> list[str]:
    """Alle Dateinamen, auf die sich der Text bezieht (so wie sie dastehen)."""
    folder = os.path.dirname(os.path.abspath(path))
    suffix = os.path.splitext(path)[1].lower()
    names: list[str] = []
    if suffix == ".gdi":
        for index, line in enumerate(text.splitlines()):
            if index == 0 or not line.strip():
                continue
            parts = line.split()
            if len(parts) >= 5:
                names.append(" ".join(parts[4:-1]).strip('"'))
        return names
    if suffix == ".m3u":
        for line in text.splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                names.append(line)
        return names
    for line in text.splitlines():
        match = FILE_LINE.match(line)
        if match:
            names.append(match.group("quoted") or match.group("plain"))
    return names


def resolve(folder: str, name: str) -> str | None:
    """Tatsächlichen Dateinamen im Ordner finden — auch bei anderer Schreibweise."""
    if not name:
        return None
    candidate = name if os.path.isabs(name) else os.path.join(folder, name)
    if os.path.isfile(candidate):
        return os.path.basename(candidate)
    target = os.path.basename(name).lower()
    try:
        for entry in os.listdir(folder):
            if entry.lower() == target:
                return entry
    except OSError:
        return None
    return None


def check(path: str, text: str | None = None) -> list[str]:
    """Probleme als kurze Zeilen; leere Liste heißt in Ordnung."""
    if text is None:
        try:
            text = read_text(path)
        except OSError as exc:
            return [f"nicht lesbar: {exc}"]
    folder = os.path.dirname(os.path.abspath(path))
    suffix = os.path.splitext(path)[1].lower()
    problems: list[str] = []
    if suffix == ".gdi":
        lines = [line for line in text.splitlines() if line.strip()]
        if not lines:
            return ["leer"]
        try:
            announced = int(lines[0].strip())
        except ValueError:
            return [f"erste Zeile ist keine Spuranzahl: {lines[0][:30]!r}"]
        if announced != len(lines) - 1:
            problems.append(f"kündigt {announced} Spuren an, eingetragen sind {len(lines) - 1}")
        numbers = [int(line.split()[0]) for line in lines[1:] if line.split() and line.split()[0].isdigit()]
        if numbers != list(range(1, len(numbers) + 1)):
            problems.append(f"Spurnummern nicht fortlaufend: {numbers[:6]}")
    elif suffix == ".m3u":
        entries = [line.strip() for line in text.splitlines() if line.strip() and not line.startswith("#")]
        if not entries:
            problems.append("keine Einträge")
        seen: set[str] = set()
        for entry in entries:
            if os.path.isabs(entry):
                problems.append(f"absoluter Pfad: {entry}")
            if entry.lower() in seen:
                problems.append(f"doppelt: {entry}")
            seen.add(entry.lower())
            if resolve(folder, entry) is None:
                problems.append(f"fehlt: {entry}")
    else:
        tracks: list[int] = []
        current_file = ""
        indexes: dict[int, bool] = {}
        for line in text.splitlines():
            match = FILE_LINE.match(line)
            if match:
                current_file = match.group("quoted") or match.group("plain")
                if resolve(folder, current_file) is None:
                    problems.append(f"fehlt: {current_file}")
                continue
            match = TRACK_LINE.match(line)
            if match:
                number = int(match.group(1))
                tracks.append(number)
                indexes[number] = False
                if not current_file:
                    problems.append(f"TRACK {number:02d} ohne FILE davor")
                continue
            if INDEX_LINE.match(line) and tracks:
                indexes[tracks[-1]] = True
        if not tracks:
            problems.append("keine TRACK-Zeile")
        if tracks and tracks != list(range(1, len(tracks) + 1)):
            problems.append(f"Spurnummern nicht fortlaufend: {tracks}")
        for number, found in indexes.items():
            if not found:
                problems.append(f"TRACK {number:02d} ohne INDEX 01")
        if "PREGAP" in text.upper() and "INDEX 00" not in text.upper():
            problems.append("PREGAP ohne INDEX 00")
    return problems


def fix_paths(path: str, text: str) -> tuple[str, list[str]]:
    """Schreibweise der Dateinamen an die Platte anpassen; gibt Text und Änderungen."""
    folder = os.path.dirname(os.path.abspath(path))
    suffix = os.path.splitext(path)[1].lower()
    changes: list[str] = []
    lines = text.split("\n")
    if suffix == ".m3u":
        seen: set[str] = set()
        cleaned: list[str] = []
        for line in lines:
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                if stripped:
                    cleaned.append(line)
                continue
            actual = resolve(folder, stripped) or stripped
            if actual != stripped:
                changes.append(f"{stripped} → {actual}")
            if actual.lower() in seen:
                changes.append(f"doppelt entfernt: {actual}")
                continue
            seen.add(actual.lower())
            cleaned.append(actual)
        return "\n".join(cleaned) + "\n", changes
    if suffix == ".gdi":
        for index, line in enumerate(lines):
            parts = line.split()
            if index == 0 or len(parts) < 5:
                continue
            name = " ".join(parts[4:-1]).strip('"')
            actual = resolve(folder, name)
            if actual and actual != name:
                parts[4:-1] = [actual]
                lines[index] = " ".join(parts)
                changes.append(f"{name} → {actual}")
        return "\n".join(lines), changes
    for index, line in enumerate(lines):
        match = FILE_LINE.match(line)
        if not match:
            continue
        name = match.group("quoted") or match.group("plain")
        actual = resolve(folder, name)
        if not actual or actual == name:
            continue
        rest = line[match.end():]
        lines[index] = f"FILE {_quote(actual)}{rest}"
        changes.append(f"{name} → {actual}")
    return "\n".join(lines), changes


def save(path: str, text: str) -> tuple[bool, str]:
    """Text schreiben; die alte Fassung bleibt als ``.old`` erhalten."""
    backup = path + ".old"
    if os.path.exists(backup):
        return False, f"{os.path.basename(backup)} existiert schon — bitte erst wegräumen"
    try:
        shutil.copy2(path, backup)
    except OSError as exc:
        return False, f"Sicherung nicht möglich: {exc}"
    try:
        with open(path, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text if text.endswith("\n") else text + "\n")
    except OSError as exc:
        return False, f"Schreiben fehlgeschlagen: {exc}"
    return True, f"gespeichert, alte Fassung als {os.path.basename(backup)}"
