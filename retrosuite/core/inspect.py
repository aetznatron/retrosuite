"""Inhalt eines Images lesen — Dateibaum und Kopfdaten ohne Entpacken.

Ein ``Listing`` ist eine flache Liste ``Entry(path, size, is_dir, date)``; die
Oberfläche baut daraus den Baum. Jedes Format liefert einen Sektorleser
``read(lba, count) -> 2048 Byte``, der ISO9660-Walker ist für alle gleich:

* ISO9660/UDF-Datei, XISO — direkt aus der Datei
* CHD (CD- und DVD-Container) — ``chdread`` dekodiert nur die gelesenen Hunks
* CSO/ZSO — ``core/cso.py``
* CUE/GDI — Datenspur über ``cueinfo``
* WBFS/WIA/GCZ — ``wit files-l``
* PBP — nur Kopfdaten (Titel, Kennung); der Baum steckt im gepackten PSAR
* RVZ — dolphin-tool kann nicht auflisten, also ehrliche Meldung

Der Walker liest ausschließlich Verzeichnis-Sektoren, keine Dateiinhalte.
"""
from __future__ import annotations

import os
import struct
import subprocess
from dataclasses import dataclass, field

from . import detect
from ..plat import cache_base

SECTOR = 2048
MAX_ENTRIES = 60000  # Schutz gegen pathologische Images (Xbox-Sammlungen)
MAX_DEPTH = 24


@dataclass
class Entry:
    path: str  # "files/a.bin", Ordner mit abschließendem "/"
    size: int = 0
    is_dir: bool = False
    date: str = ""


@dataclass
class Listing:
    """Ergebnis einer Inhaltsabfrage."""

    entries: list[Entry] = field(default_factory=list)
    info: dict = field(default_factory=dict)
    note: str = ""
    truncated: bool = False

    @property
    def files(self) -> int:
        return sum(1 for entry in self.entries if not entry.is_dir)

    @property
    def folders(self) -> int:
        return sum(1 for entry in self.entries if entry.is_dir)

    @property
    def total_bytes(self) -> int:
        return sum(entry.size for entry in self.entries if not entry.is_dir)


# --------------------------------------------------------------------------
# ISO9660
# --------------------------------------------------------------------------
@dataclass
class _Record:
    name: str
    is_dir: bool
    extent: int
    size: int
    date: str
    multi: bool = False


def _iso_date(record: bytes) -> str:
    try:
        year = record[18] + 1900
        return f"{year:04d}-{record[19]:02d}-{record[20]:02d} {record[21]:02d}:{record[22]:02d}"
    except (IndexError, TypeError):
        return ""


def _next_entry(area: bytes, offset: int, length: int) -> int:
    """Nächster System-Use-Eintrag; manche Programme füllen auf gerade Grenzen auf."""
    offset += length
    if offset + 2 <= len(area) and area[offset] == 0:
        nxt = area[offset + 1 : offset + 3]
        if nxt[:1].isalpha() and nxt[1:2].isalpha():
            offset += 1
    return offset


def _rock_ridge(area: bytes) -> str | None:
    """Alternativname aus den ``NM``-Einträgen (Rock Ridge)."""
    name = ""
    found = False
    offset = 0
    while offset + 4 <= len(area):
        signature = area[offset : offset + 2]
        length = area[offset + 2]
        if length < 4 or offset + length > len(area):
            break
        body = area[offset + 4 : offset + length]
        if signature == b"NM" and body:
            found = True
            name += body[1:].decode("latin-1", "replace")
        offset = _next_entry(area, offset, length)
    return name if found and name else None


def _system_use(record: bytes) -> bytes:
    """Der System-Use-Bereich hinter dem Dateinamen (Rock-Ridge-Einträge)."""
    name_len = record[32]
    start = 33 + name_len
    if name_len % 2 == 0:
        start += 1  # auf gerade Grenze auffüllen
    return record[start:]


def _has_rock_ridge(block: bytes) -> bool:
    offset = 0
    while offset + 33 < len(block):
        length = block[offset]
        if length == 0 or offset + length > len(block):
            break
        area = _system_use(block[offset : offset + length])
        if area[:2] in (b"RR", b"NM", b"PX", b"SP") and len(area) >= 4:
            return True
        offset += length
    return False


def _iso_name(raw: bytes, joliet: bool) -> str:
    if joliet:
        return raw.decode("utf-16-be", "replace")
    name = raw.decode("latin-1", "replace")
    if ";" in name:
        name = name.split(";", 1)[0]
    return name.rstrip(".")


def _dir_records(block: bytes, joliet: bool, use_rr: bool) -> list[_Record]:
    out: list[_Record] = []
    offset = 0
    while offset + 33 < len(block):
        length = block[offset]
        if length == 0:
            break
        if offset + length > len(block):
            break
        record = block[offset : offset + length]
        name_len = record[32]
        raw_name = record[33 : 33 + name_len]
        if name_len == 1 and raw_name in (b"\x00", b"\x01"):
            offset += length
            continue
        system_area = _system_use(record)
        name = _rock_ridge(system_area) if use_rr else None
        out.append(
            _Record(
                name=name or _iso_name(raw_name, joliet),
                is_dir=bool(record[25] & 0x02),
                extent=int.from_bytes(record[2:6], "little"),
                size=int.from_bytes(record[10:14], "little"),
                date=_iso_date(record),
                multi=bool(record[25] & 0x80),
            )
        )
        offset += length
    return out


class IsoVolume:
    """PVD lesen und Verzeichnisse auflisten."""

    def __init__(self, read, limit: int = MAX_ENTRIES):
        self.read = read
        self.limit = limit
        self.label = ""
        self.level = "ISO9660"
        self.joliet = False
        self.use_rr = False
        self.root: _Record | None = None
        self._parse()

    def _parse(self) -> None:
        data = self.read(16, 24)
        pvd = svd = None
        for index in range(max(0, len(data) // SECTOR)):
            block = data[index * SECTOR : (index + 1) * SECTOR]
            if len(block) < SECTOR or block[1:6] != b"CD001":
                continue
            if block[0] == 1 and pvd is None:
                pvd = block
            elif block[0] == 2 and svd is None and block[88:91] in (b"%/@", b"%/C", b"%/E"):
                svd = block
            elif block[0] == 255:
                break
        if pvd is None:
            return
        root_area = pvd[156:190]
        self.root = _Record(
            name="",
            is_dir=True,
            extent=int.from_bytes(root_area[2:6], "little"),
            size=int.from_bytes(root_area[10:14], "little"),
            date=_iso_date(root_area),
        )
        self.label = pvd[40:72].decode("latin-1", "replace").strip()
        # Rock Ridge erkennen: die ersten Verzeichniseinträge tragen dann RR/NM/PX
        first = self.read(self.root.extent, 1)
        self.use_rr = _has_rock_ridge(first)
        if not self.use_rr and svd is not None:
            self.joliet = True
        if self.use_rr:
            self.level = "Rock Ridge"
        elif self.joliet:
            self.level = "Joliet"
        if self.joliet:
            area = svd[156:190]
            self.root = _Record(
                name="",
                is_dir=True,
                extent=int.from_bytes(area[2:6], "little"),
                size=int.from_bytes(area[10:14], "little"),
                date=_iso_date(area),
            )

    def records(self, extent: int, size: int) -> list[_Record]:
        blocks = max(1, (size + SECTOR - 1) // SECTOR)
        data = self.read(extent, blocks)
        out: list[_Record] = []
        for index in range(blocks):
            block = data[index * SECTOR : (index + 1) * SECTOR]
            if len(block) < SECTOR:
                break
            for record in _dir_records(block, self.joliet, self.use_rr):
                if record.multi and out and out[-1].name == record.name:
                    # Fortsetzung einer Datei über 4 GB
                    out[-1].size += record.size
                    continue
                out.append(record)
        return out


def _iso_listing(read, limit: int = MAX_ENTRIES) -> Listing:
    volume = IsoVolume(read, limit)
    listing = Listing()
    if volume.root is None:
        listing.note = "kein ISO9660/UDF-Verzeichnis gefunden"
        return listing
    listing.info.update({"volume_label": volume.label, "level": volume.level})
    depth_exceeded = False

    def walk(extent: int, size: int, prefix: str, depth: int) -> None:
        nonlocal depth_exceeded
        if depth > MAX_DEPTH:
            depth_exceeded = True
            return
        for record in volume.records(extent, size):
            if len(listing.entries) >= limit:
                listing.truncated = True
                return
            path = prefix + record.name
            if record.is_dir:
                listing.entries.append(Entry(path + "/", 0, True, record.date))
                walk(record.extent, record.size, path + "/", depth + 1)
            else:
                listing.entries.append(Entry(path, record.size, False, record.date))

    walk(volume.root.extent, volume.root.size, "", 0)
    if depth_exceeded:
        listing.note = listing.note or "sehr tiefe Ordnerstruktur, Rest nicht gelesen"
    return listing


# --------------------------------------------------------------------------
# Leser je Format
# --------------------------------------------------------------------------
def _file_reader(path: str):
    def read(lba: int, count: int) -> bytes:
        with open(path, "rb") as handle:
            handle.seek(lba * SECTOR)
            return handle.read(count * SECTOR)

    return read


def sector_reader(path: str):
    """Öffentlicher Sektorleser für ISO/UDF-Images: ``read(lba, count) -> bytes``."""
    return _file_reader(path)


def walk_records(read, limit: int = MAX_ENTRIES) -> list[tuple[str, bool, int, int]]:
    """Alle ISO9660-Einträge als ``(Pfad, ist_Ordner, Extent, Größe)``.

    Anders als ``Listing`` behält diese Liste die Extents: damit lässt sich eine
    einzelne Datei (z. B. ``EBOOT.BIN``) gezielt lesen, ohne das Image zu entpacken.
    """
    volume = IsoVolume(read, limit)
    entries: list[tuple[str, bool, int, int]] = []
    if volume.root is None:
        return entries

    def walk(extent: int, size: int, prefix: str, depth: int) -> None:
        if depth > MAX_DEPTH or len(entries) >= limit:
            return
        for record in volume.records(extent, size):
            path = prefix + record.name
            entries.append((path, record.is_dir, record.extent, record.size))
            if record.is_dir:
                walk(record.extent, record.size, path + "/", depth + 1)

    walk(volume.root.extent, volume.root.size, "", 0)
    return entries


def _chd_reader(path: str):
    from . import chdread

    return lambda lba, count: chdread.read_iso_range(path, lba, count)


def _cso_reader(path: str):
    from . import cso

    return cso.make_reader(path).read


def _cue_reader(path: str):
    from . import cueinfo

    read, _start = cueinfo.make_reader(path)
    return read


def _wit_listing(path: str, registry=None) -> Listing:
    """Wii/GameCube: ``wit files-l`` listet Pfade und Größen ohne Auspacken."""
    from .tools import ToolRegistry, child_env

    binary = (registry or ToolRegistry()).path("wit")
    listing = Listing()
    if not binary:
        listing.note = "wit fehlt — Inhalt nicht lesbar"
        return listing
    folder = os.path.dirname(path) or "."
    try:
        done = subprocess.run(
            [binary, "files-l", os.path.basename(path)],
            cwd=folder,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=600,
            env=child_env(),
        )
    except (OSError, subprocess.SubprocessError) as exc:
        listing.note = f"wit nicht ausführbar: {exc}"
        return listing
    if done.returncode != 0:
        listing.note = "wit konnte den Inhalt nicht lesen"
        return listing
    for line in done.stdout.splitlines():
        text = line.strip()
        if not text or text.startswith(("size", "dec", "---")):
            continue
        parts = text.split(None, 1)
        if len(parts) != 2:
            continue
        token, raw = parts
        raw = raw.strip()
        if raw.startswith("./"):
            raw = raw[2:]
        if not raw:
            continue
        is_dir = raw.endswith("/")
        try:
            size = 0 if is_dir or token.startswith("N=") else int(token)
        except ValueError:
            continue
        listing.entries.append(Entry(raw, size, is_dir))
    return listing


def _pbp_listing(path: str) -> Listing:
    from . import pbp

    listing = Listing()
    listing.info.update({"container": "PBP (EBOOT)"})
    listing.info["eintrag"] = pbp.title(path) or ""
    try:
        with open(path, "rb") as handle:
            head = handle.read(pbp.HEADER_SIZE)
            total = os.path.getsize(path)
        if len(head) == pbp.HEADER_SIZE:
            offsets = list(struct.unpack("<8I", head[8:40])) + [total]
            parts = []
            for index, name in enumerate(pbp.SECTION_NAMES):
                size = offsets[index + 1] - offsets[index]
                if size > 0:
                    parts.append(f"{name} {size}")
            listing.info["disk_sectors"] = (total - offsets[7]) // SECTOR
            if parts:
                listing.info["sektionen"] = ", ".join(parts)
    except (OSError, struct.error) as exc:
        listing.note = f"PBP-Kopf nicht lesbar: {exc}"
        return listing
    listing.note = "PBP enthält die Disc gepackt — Dateien erst nach dem Auspacken sichtbar"
    return listing


def listing_for(path: str, registry=None) -> Listing:
    """Inhalt eines Bibliothekseintrags lesen (ohne Entpacken)."""
    listing = Listing()
    if os.path.isdir(path):
        listing.info.update({"container": "Ordner"})
        for root, dirs, files in os.walk(path):
            rel = os.path.relpath(root, path)
            prefix = "" if rel == "." else rel.replace(os.sep, "/") + "/"
            for name in sorted(dirs):
                listing.entries.append(Entry(prefix + name + "/", 0, True))
            for name in sorted(files):
                full = os.path.join(root, name)
                try:
                    size = os.path.getsize(full)
                except OSError:
                    size = 0
                listing.entries.append(Entry(prefix + name, size, False))
            if len(listing.entries) >= MAX_ENTRIES:
                listing.truncated = True
                break
        return listing

    try:
        detection = detect.sniff_file(path)
    except OSError as exc:
        listing.note = f"nicht lesbar: {exc}"
        return listing
    kind = detection.kind
    listing.info.update({"kind": detect.KIND_LABELS.get(kind, kind), "platform": detection.platform or ""})

    if kind == "rvz":
        listing.note = "RVZ lässt sich nicht auflisten (dolphin-tool kann das nicht) — erst zu ISO umwandeln"
        return listing
    if kind == "pbp":
        return _pbp_listing(path)
    if kind in ("wbfs", "wia", "gcz"):
        result = _wit_listing(path, registry)
        result.info.update(listing.info)
        result.info["level"] = "GameCube/Wii (FST)"
        return result

    if kind == "chd":
        header = detect.chd_header(path) or {}
        listing.info["container"] = f"CHD ({header.get('type', '?')}-Container)"
        listing.info["unit"] = header.get("unit")
        read = _chd_reader(path)
        logical = int(header.get("logical") or 0)
        if header.get("type") == "cd":
            listing.info["sectors"] = (logical + 2447) // 2448
        elif logical:
            listing.info["sectors"] = logical // SECTOR
    elif kind in ("cso", "zso"):
        from . import cso

        head = cso.header_of(path) or {}
        read = _cso_reader(path)
        listing.info["container"] = f"{head.get('magic', 'CSO')} (Blockgröße {head.get('block_size')})"
        listing.info["sectors"] = int(head.get("total") or 0) // SECTOR
    elif kind == "cue":
        read = _cue_reader(path)
        if read is None:
            listing.note = "CUE nennt keine nutzbare Datenspur"
            return listing
    else:
        read = _file_reader(path)
        listing.info["container"] = "Datei"
        try:
            listing.info["sectors"] = os.path.getsize(path) // SECTOR
        except OSError:
            pass

    iso = _iso_listing(read)
    # Kopfdaten des Formats mit denen des Dateisystems zusammenführen
    info = dict(listing.info)
    info.update({key: value for key, value in iso.info.items() if value})
    listing.entries = iso.entries
    listing.info = info
    listing.note = iso.note
    listing.truncated = iso.truncated
    return listing


def as_text(listing: Listing, source: str, platform_label=None) -> str:
    """Inhalt als Textdokument: Kopfdaten, Summenzeile und Baum (Tabulatoren)."""
    if platform_label is None:
        from .model import human_size, platform_label as platform_label  # noqa: PLC0415
    else:
        from .model import human_size  # noqa: PLC0415

    fields = (
        ("Art", listing.info.get("kind")),
        (
            "Plattform",
            platform_label(listing.info.get("platform") or "") if listing.info.get("platform") else "",
        ),
        ("Dateisystem", listing.info.get("level")),
        ("Container", listing.info.get("container")),
        ("Volume-Label", listing.info.get("volume_label")),
        ("Eintrag", listing.info.get("eintrag")),
        ("Sektionen", listing.info.get("sektionen")),
        (
            "Sektoren",
            f"{int(listing.info['sectors']):,} x 2048 Bytes".replace(",", ".")
            if listing.info.get("sectors")
            else "",
        ),
        ("Container-Einheit", listing.info.get("unit")),
    )
    lines = [f"Inhalt: {source}", ""]
    for label, value in fields:
        if value:
            lines.append(f"{label}: {value}")
    parts = [f"{listing.files} Dateien", f"{listing.folders} Ordner"]
    if listing.total_bytes:
        parts.append(f"{human_size(listing.total_bytes)} Inhalt")
    sectors = listing.info.get("sectors")
    if sectors:
        disc = int(sectors) * SECTOR
        if disc:
            parts.append(f"{listing.total_bytes / disc * 100.0:.1f} % von {human_size(disc)} belegt")
    if listing.truncated:
        parts.append("Liste gekürzt")
    lines += ["", " | ".join(parts)]
    if listing.note:
        lines.append(listing.note)
    lines += ["", "Name\tGröße\tBytes\tDatum"]
    for entry in listing.entries:
        depth = entry.path.rstrip("/").count("/")
        name = "  " * depth + entry.path.rstrip("/").split("/")[-1]
        if entry.is_dir:
            name += "/"
        if entry.is_dir:
            lines.append(f"{name}\t\t\t{entry.date}")
        else:
            lines.append(f"{name}\t{human_size(entry.size)}\t{entry.size}\t{entry.date}")
    if not listing.entries:
        lines.append("(keine Einträge)")
    return "\n".join(lines) + "\n"

def write_text(listing: Listing, source: str, target: str) -> str:
    """Textdokument schreiben; gibt den Pfad zurück."""
    folder = os.path.dirname(target)
    if folder:
        os.makedirs(folder, exist_ok=True)
    with open(target, "w", encoding="utf-8") as handle:
        handle.write(as_text(listing, source))
    return target


def text_path(source: str) -> str:
    """Ablageort für das Textdokument im Cache (wird bei jedem Aufruf neu geschrieben)."""
    base = cache_base()
    stem = os.path.splitext(os.path.basename(source.rstrip("/")))[0] or "inhalt"
    safe = "".join(ch if ch.isalnum() or ch in " .-_()[]" else "_" for ch in stem).strip() or "inhalt"
    return os.path.join(base, "inhalt", f"{safe} - Inhalt.txt")
