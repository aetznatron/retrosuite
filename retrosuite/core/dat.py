"""NoIntro-/Logiqx-DAT lesen und ROM-Sätze dagegen prüfen.

Ein DAT beschreibt jede bekannte ROM-Datei über Spielname, Dateiname, Größe und
CRC32/SHA1. Geprüft wird mit Größe und CRC32: das ist billig (ein Lesevorgang über
die Datei oder das Archivmitglied) und genau genug, um Treffer zu belegen.

Gelesen werden beide üblichen Formate:

* **Logiqx/NoIntro-XML** (``<datafile>``) — der Normalfall bei NoIntro-Downloads
* **clrmamepro-Text** (``clrmamepro ( … )`` / ``game ( … rom ( … ) )``)

Ein DAT darf auch **in einem ZIP** liegen (NoIntro liefert es so aus).
"""
from __future__ import annotations

import os
import re
import zipfile
import zlib
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field

# Endungen, die als ROM gelten (dieselbe Liste wie in detect)
ROM_SUFFIXES = (
    ".sfc", ".smc", ".fig", ".swc", ".md", ".gen", ".smd", ".32x", ".nes", ".fds", ".unf",
    ".sms", ".gg", ".a78", ".pce", ".sgx", ".j64", ".jag", ".z64", ".v64", ".n64", ".neo",
)

CHUNK = 4 * 1024 * 1024


@dataclass(frozen=True)
class DatEntry:
    game: str
    rom: str
    size: int
    crc: str
    sha1: str = ""


@dataclass
class Dat:
    path: str
    name: str = ""
    version: str = ""
    fmt: str = ""
    entries: list[DatEntry] = field(default_factory=list)
    by_crc: dict[tuple[int, str], DatEntry] = field(default_factory=dict)
    by_name: dict[str, DatEntry] = field(default_factory=dict)

    @property
    def label(self) -> str:
        parts = [self.name or os.path.basename(self.path)]
        if self.version:
            parts.append(self.version)
        return " · ".join(parts)

    def lookup(self, size: int, crc: str) -> DatEntry | None:
        return self.by_crc.get((size, crc.lower()))


@dataclass
class RomResult:
    """Ergebnis für eine ROM-Datei oder ein Archivmitglied."""

    where: str
    size: int
    crc: str
    state: str  # ok | name | unbekannt
    game: str = ""
    dat_name: str = ""

    @property
    def line(self) -> str:
        if self.state == "ok":
            return f"✓ {self.where} — im DAT als „{self.dat_name}\""
        if self.state == "name":
            return f"! {self.where} — CRC stimmt, im DAT heißt es „{self.dat_name}\""
        return f"✗ {self.where} — nicht im DAT (CRC {self.crc}, {self.size} B)"


def _strip_bytes(data: bytes) -> str:
    return data.decode("utf-8", "replace")


def _index(dat: Dat) -> Dat:
    for entry in dat.entries:
        key = (entry.size, entry.crc.lower())
        dat.by_crc.setdefault(key, entry)
        if entry.rom:
            dat.by_name.setdefault(entry.rom.lower(), entry)
    return dat


def _parse_xml(dat: Dat, blob: bytes) -> bool:
    try:
        root = ET.fromstring(blob)
    except ET.ParseError:
        return False
    if root.tag not in ("datafile", "mame", "softwarelist"):
        return False
    dat.fmt = "logiqx"
    header = root.find("header")
    if header is not None:
        dat.name = (header.findtext("name") or "").strip()
        dat.version = (header.findtext("version") or "").strip()
    for game in root.iter("game"):
        game_name = (game.get("name") or "").strip()
        if not game_name and game.find("description") is not None:
            game_name = (game.findtext("description") or "").strip()
        for rom in game.findall("rom"):
            crc = (rom.get("crc") or "").strip().lower()
            if not crc:
                continue
            try:
                size = int(rom.get("size") or 0)
            except ValueError:
                size = 0
            dat.entries.append(
                DatEntry(
                    game=game_name,
                    rom=(rom.get("name") or "").strip(),
                    size=size,
                    crc=crc,
                    sha1=(rom.get("sha1") or "").strip().lower(),
                )
            )
    return bool(dat.entries)


CLRMAME_GAME = re.compile(r"^\s*game\s*\(", re.IGNORECASE | re.MULTILINE)
CLRMAME_ROM = re.compile(
    r"rom\s*\(\s*name\s+\"([^\"]*)\"\s+size\s+(\d+)\s+crc\s+([0-9a-fA-F]+)", re.IGNORECASE
)
CLRMAME_NAME = re.compile(r"name\s+\"([^\"]*)\"", re.IGNORECASE)


def _parse_clrmamepro(dat: Dat, text: str) -> bool:
    dat.fmt = "clrmamepro"
    head = text.split("game", 1)[0]
    match = CLRMAME_NAME.search(head)
    if match:
        dat.name = match.group(1)
    match = re.search(r"version\s+\"([^\"]*)\"", head, re.IGNORECASE)
    if match:
        dat.version = match.group(1)
    for block in re.split(r"\n(?=\s*game\s*\()", text):
        if not CLRMAME_GAME.match(block):
            continue
        match = CLRMAME_NAME.search(block)
        game_name = match.group(1) if match else ""
        for rom_name, size, crc in CLRMAME_ROM.findall(block):
            dat.entries.append(
                DatEntry(game=game_name, rom=rom_name.strip(), size=int(size), crc=crc.lower())
            )
    return bool(dat.entries)


def load(path: str) -> Dat:
    """DAT lesen (XML oder clrmamepro, auch aus einem ZIP)."""
    dat = Dat(path=path)
    if path.lower().endswith(".zip"):
        with zipfile.ZipFile(path) as archive:
            inner = next(
                (
                    item.filename
                    for item in archive.infolist()
                    if item.filename.lower().endswith((".dat", ".xml", ".txt"))
                ),
                None,
            )
            if inner is None:
                raise ValueError("kein DAT im Archiv")
            blob = archive.read(inner)
        dat.name = dat.name or os.path.splitext(inner)[0]
    else:
        with open(path, "rb") as handle:
            blob = handle.read()
    text = _strip_bytes(blob)
    if not _parse_xml(dat, blob) and not _parse_clrmamepro(dat, text):
        raise ValueError("kein DAT erkannt (weder Logiqx-XML noch clrmamepro)")
    if not dat.name:
        dat.name = os.path.splitext(os.path.basename(path))[0]
    return _index(dat)


def _stream_crc(handle) -> tuple[int, str]:
    size = 0
    crc = 0
    while True:
        block = handle.read(CHUNK)
        if not block:
            break
        crc = zlib.crc32(block, crc)
        size += len(block)
    return size, f"{crc & 0xFFFFFFFF:08x}"


def check_file(path: str, dat: Dat) -> RomResult:
    """Eine Datei gegen das DAT prüfen (Größe + CRC32)."""
    try:
        with open(path, "rb") as handle:
            size, crc = _stream_crc(handle)
    except OSError as exc:
        return RomResult(where=os.path.basename(path), size=0, crc="", state="unbekannt", game=str(exc))
    return _judge(path, os.path.basename(path), size, crc, dat)


def _judge(path: str, where: str, size: int, crc: str, dat: Dat) -> RomResult:
    entry = dat.lookup(size, crc)
    if entry is None:
        return RomResult(where=where, size=size, crc=crc, state="unbekannt")
    name = os.path.basename(path)
    state = "ok" if entry.rom.lower() == name.lower() else "name"
    return RomResult(where=where, size=size, crc=crc, state=state, game=entry.game, dat_name=entry.rom)


def check_archive(path: str, dat: Dat, platform: str | None = None) -> list[RomResult]:
    """Alle ROM-Mitglieder eines ZIP gegen das DAT prüfen."""
    results: list[RomResult] = []
    try:
        with zipfile.ZipFile(path) as archive:
            for item in archive.infolist():
                suffix = os.path.splitext(item.filename)[1].lower()
                if item.is_dir() or suffix not in ROM_SUFFIXES:
                    continue
                with archive.open(item) as handle:
                    size, crc = _stream_crc(handle)
                results.append(_judge(item.filename, item.filename, size, crc, dat))
    except (OSError, zipfile.BadZipFile) as exc:
        results.append(RomResult(where=os.path.basename(path), size=0, crc="", state="unbekannt", game=str(exc)))
    return results


def check_set(media_set, dat: Dat) -> list[RomResult]:
    """Einen Bibliothekssatz prüfen — lose ROM oder ZIP mit ROMs."""
    if media_set.kind == "rom":
        return [check_file(media_set.primary, dat)]
    if media_set.kind == "archive" and media_set.primary.lower().endswith(".zip"):
        return check_archive(media_set.primary, dat, media_set.platform)
    return []


def summarise(results: list[RomResult]) -> dict:
    ok = sum(1 for item in results if item.state == "ok")
    named = sum(1 for item in results if item.state == "name")
    return {"gesamt": len(results), "ok": ok, "name": named, "unbekannt": len(results) - ok - named}


def cache_dir() -> str:
    base = os.environ.get("RETROSUITE_CACHE") or os.path.join(
        os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache"), "retrosuite"
    )
    return os.path.join(base, "dat")


def write_report(dat: Dat, lines: list[str], summary: dict) -> str:
    """Textdokument der DAT-Prüfung schreiben und den Pfad zurückgeben."""
    folder = cache_dir()
    os.makedirs(folder, exist_ok=True)
    stem = dat.label.replace("·", "-")
    stem = "".join(ch if ch.isalnum() or ch in " .-_()[]" else "_" for ch in stem).strip()
    path = os.path.join(folder, f"{stem or 'DAT'} - Pruefung.txt")
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(f"DAT: {dat.label}\n")
        handle.write(f"Format: {dat.fmt} · Einträge: {len(dat.entries)}\n")
        handle.write(
            f"Geprüft: {summary['gesamt']} ROM(s) — {summary['ok']} im DAT, "
            f"{summary['name']} mit anderem Namen, {summary['unbekannt']} unbekannt\n\n"
        )
        handle.write("\n".join(lines) + "\n")
    return path
