"""CUE/BIN-Sets lesen, ohne sie zu konvertieren.

Für die Plattformerkennung reichen der Datentrack-Start (aus den INDEX-Angaben)
und die ersten Sektoren des Datentracks: PVD, IP.BIN-Signaturen oder das
PC-Engine-Layout (Datentrack hinter Audio).
"""
from __future__ import annotations

import os
import re

FRAME = 2352


def _msf(value: str) -> int:
    parts = value.strip().split(":")
    try:
        minutes, seconds, frames = (int(part) for part in parts[:3])
    except ValueError:
        return 0
    return minutes * 60 * 75 + seconds * 75 + frames


def parse(cue_path: str) -> list[dict]:
    """Tracks of a CUE sheet: [{number, type, index01, file}]."""
    folder = os.path.dirname(cue_path)
    tracks: list[dict] = []
    current_file = ""
    track: dict | None = None
    try:
        with open(cue_path, encoding="utf-8", errors="replace") as handle:
            for line in handle:
                file_match = re.match(r'\s*FILE\s+"([^"]+)"', line, re.IGNORECASE)
                if file_match:
                    current_file = os.path.join(folder, file_match.group(1))
                    continue
                track_match = re.match(r"\s*TRACK\s+(\d+)\s+(\S+)", line, re.IGNORECASE)
                if track_match:
                    track = {
                        "number": int(track_match.group(1)),
                        "type": track_match.group(2).upper(),
                        "index01": None,
                        "file": current_file,
                    }
                    tracks.append(track)
                    continue
                index_match = re.match(r"\s*INDEX\s+01\s+(\d+:\d+:\d+)", line, re.IGNORECASE)
                if index_match and track is not None and track["index01"] is None:
                    track["index01"] = _msf(index_match.group(1))
    except OSError:
        return []
    return tracks


def data_track(cue_path: str) -> dict | None:
    for track in parse(cue_path):
        if track["type"].startswith("MODE"):
            return track
    return None


def make_reader(cue_path: str):
    """Return (read(lba, count) -> 2048-byte sectors, data track start frame)."""
    track = data_track(cue_path)
    if track is None or not track["file"] or track["index01"] is None:
        return None, 0
    start = track["index01"]
    mode = track["type"]
    payload = 0 if mode.endswith("/2048") else (24 if mode.startswith("MODE2") else 16)

    def read(lba: int, count: int) -> bytes:
        out = bytearray()
        try:
            with open(track["file"], "rb") as handle:
                handle.seek((start + lba) * FRAME)
                raw = handle.read(count * FRAME)
        except OSError:
            return b""
        for offset in range(0, len(raw) - FRAME + 1, FRAME):
            out += raw[offset + payload : offset + payload + 2048]
        return bytes(out)

    return read, start


def head_bytes(cue_path: str, count: int = 32) -> bytes:
    """First ``count`` raw sectors of the data track (for IP.BIN signatures)."""
    track = data_track(cue_path)
    if track is None or not track["file"] or track["index01"] is None:
        return b""
    try:
        with open(track["file"], "rb") as handle:
            handle.seek(track["index01"] * FRAME)
            return handle.read(count * FRAME)
    except OSError:
        return b""
