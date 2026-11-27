"""Titel-Nachschlagewerk aus PSXPackagers ``gameInfo.db``.

Die Datei ist keine Datenbank, sondern eine Semikolon-Liste
(``SLES-04037;SLES04037;American Pool;American Pool;PAL;SLES04037``),
10 000+ Zeilen. Erst beim ersten Zugriff gelesen, dann im Prozess gehalten.
"""
from __future__ import annotations

import os
import re

from .tools import APP_DATA

_DB: dict[str, str] | None = None

# "BOOT = cdrom:\\SLES_040.37;1" oder "SLES-04037" → SLES04037
DISC_ID = re.compile(r"([A-Z]{4})[_-]?(\d{3})[.\-]?(\d{2})")


def db_path() -> str:
    return os.path.join(APP_DATA, "psxpackager", "Resources", "gameInfo.db")


def normalize(disc_id: str) -> str | None:
    match = DISC_ID.search(disc_id.upper())
    if not match:
        return None
    return "".join(match.groups())


def _load() -> dict[str, str]:
    global _DB
    if _DB is not None:
        return _DB
    table: dict[str, str] = {}
    try:
        with open(db_path(), encoding="utf-8", errors="replace") as handle:
            for line in handle:
                fields = line.rstrip("\n").split(";")
                if len(fields) < 3:
                    continue
                key = normalize(fields[1] or fields[0])
                title = fields[2].strip()
                if key and title:
                    table.setdefault(key, title)
    except OSError:
        pass
    _DB = table
    return table


def title_for(disc_id: str) -> str | None:
    """Titel zu einer Disc-Kennung (``SLES_040.37`` oder ``SLES04037``)."""
    key = normalize(disc_id)
    if not key:
        return None
    return _load().get(key)
