"""Format detection by content (magic bytes), not by file extension.

Extension-only guessing breaks on real collections: the same ``.iso`` can be a
plain Xbox XISO, a full-disc Redump dump or a PS2 ISO9660 image.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import zipfile
from dataclasses import dataclass

from ..i18n import tr
from ..plat import cache_base

HEADER_OFFSET = 0x10000
OPTIMIZED_TAG_OFFSET = 31337
XISO_MAGIC = b"MICROSOFT*XBOX*MEDIA"

# GameCube/Wii discs carry their magic word inside the disc header copy. The
# position differs per container (.iso 0x0, .wbfs 0x200, .rvz 0x58, .gcz 0x10),
# so look for the magic word in a small window instead of hard-coding them.
WII_MAGIC = b"\x5d\x1c\x9e\xa3"
GC_MAGIC = b"\xc2\x33\x9f\x3d"
DISC_HEADER_WINDOW = 0x2000

# header positions extract-xiso probes, in its own order
LAYOUT_OFFSETS = (
    ("xiso", 0),
    ("redump", 0x0FD90000),
    ("xgd3", 0x02080000),
    ("xgd1", 0x18300000),
)

KIND_LABELS = {
    "xiso": "Xbox-Image",
    "iso9660": "ISO9660-Image",
    "udf": "UDF-Image",
    "gcm": "GameCube/Wii-Image",
    "chd": "CHD",
    "cso": "CSO",
    "zso": "ZSO",
    "pbp": "PBP (EBOOT)",
    "rvz": "RVZ",
    "wia": "WIA",
    "gcz": "GCZ",
    "wbfs": "WBFS",
    "cue": "CUE-Set",
    "gdi": "GDI-Set",
    "cdi": "CDI (DiscJuggler)",
    "bin": "BIN (Rohsektoren, ohne CUE)",
    "m3u": "M3U-Set",
    "archive": "Archiv",
    "rom": "ROM-Abbild",
    "folder": "Ordner",
    "unknown": "unbekannt",
}

LAYOUT_LABELS = {
    "xiso": "XISO",
    "redump": "Redump + Videopart.",
    "xgd1": "XGD1",
    "xgd3": "XGD3",
}

CHD_MAGIC = b"MComprHD"
CHD_TYPE_LABELS = {"cd": "CD-Container", "dvd": "DVD-Container", "other": "unbekannt"}
CHD_CD_TAGS = (b"CHTR", b"CHCD", b"CHT2", b"CHGT", b"CHS2")

_DISC_CACHE: dict[str, dict | None] = {}
_DISC_CACHE_LOADED = False
CACHE_VERSION = 18  # bump when the probing logic changes

PS1_BOOT = "BOOT ="
PS2_BOOT = "BOOT2"


def _strip_version(name: str) -> str:
    """ISO9660 names carry a version suffix (``ABS.TXT;1``)."""
    return name.split(";")[0]


def _dir_records(data: bytes):
    offset = 0
    while offset < len(data) and data[offset]:
        length = data[offset]
        if length == 0 or offset + length > len(data):
            break
        record = data[offset : offset + length]
        name_len = record[32]
        name = record[33 : 33 + name_len].decode("latin-1", "replace")
        yield name, int.from_bytes(record[2:6], "little"), int.from_bytes(record[10:14], "little")
        offset += length


def _chdman_range(path: str, offset: int, length: int) -> bytes:
    """Read a byte range out of a DVD-container CHD via `chdman extractdvd`.

    chdman has no range option for CD images, but for DVDs `-isb/-ib` only
    touches the hunks that cover the range, so this stays cheap.
    """
    from . import chdread, tools

    binary = tools.default_path("chdman")
    if not binary:
        return b""
    info = chdread.header(path) or {}
    logical = int(info.get("logical") or 0)
    if not logical or offset >= logical:
        return b""
    length = min(length, logical - offset)
    base = cache_base()
    os.makedirs(base, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=base, suffix=".iso", delete=False) as handle:
        tmp = handle.name
    try:
        subprocess.run(
            [binary, "extractdvd", "-i", path, "-o", tmp, "-isb", str(offset), "-ib", str(length), "-f"],
            capture_output=True,
            timeout=300,
            env=tools.child_env(),
        )
        with open(tmp, "rb") as handle:
            return handle.read()
    except (OSError, subprocess.SubprocessError):
        return b""
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass


def _iso_sectors(path: str, chd: bool, dvd: bool = False):
    """Return a callable (lba, count) -> 2048-byte sectors for that image."""
    if dvd:
        return lambda lba, count: _chdman_range(path, lba * 2048, count * 2048)
    if chd:
        from . import chdread

        return lambda lba, count: chdread.read_iso_range(path, lba, count)

    def read(lba: int, count: int) -> bytes:
        with open(path, "rb") as handle:
            handle.seek(lba * 2048)
            return handle.read(count * 2048)

    return read


def iso_disc_info(path: str, chd: bool = False, dvd: bool = False, reader=None) -> dict | None:
    """Identify a PlayStation-family disc from its ISO9660 structure.

    PS1 and PS2 share the volume identifier ``PLAYSTATION``; what separates
    them is the boot line in ``SYSTEM.CNF`` (``BOOT2`` = PS2, ``BOOT`` = PS1).
    """
    if reader is not None:
        return _iso_disc_info(path, chd, dvd, reader)
    _load_disc_cache()
    try:
        stat = os.stat(path)
        key = f"iso|v{CACHE_VERSION}|{os.path.abspath(path)}|{int(stat.st_mtime)}|{stat.st_size}"
    except OSError:
        key = None
    if key is not None and key in _DISC_CACHE:
        return _DISC_CACHE[key]
    result = _iso_disc_info(path, chd, dvd, reader)
    if key is not None:
        _DISC_CACHE[key] = result
        _save_disc_cache()
    return result


def _iso_disc_info(path: str, chd: bool = False, dvd: bool = False, reader=None) -> dict | None:
    try:
        read = reader or _iso_sectors(path, chd, dvd)
        # Nur das Nötige lesen: Systemarea (IP.BIN-Marker), Volume-Descriptor.
        # Früher waren es 512 Sektoren (1 MB) — über einen CHD auf einer
        # Freigabe kostet das 12-20 s pro Datei, weil jeder Sektor dekodiert
        # werden muss. Wurzelverzeichnis und SYSTEM.CNF werden bei Bedarf gelesen.
        head = read(0, 32)
        pvd = head[16 * 2048 : 17 * 2048]
        if len(pvd) < 190 or pvd[1:6] not in (b"CD001", b"BEA01"):
            return None
        descriptor = pvd[1:6].decode("ascii")
        info: dict = {"descriptor": descriptor}
        if b"PS3_DISC.SFB" in head or b"PS3_GAME" in head:
            info["platform"] = "ps3"
            info["marker"] = "PS3_DISC.SFB"
            return info
        # IP.BIN signatures sit in the system area (first sectors), before the
        # volume descriptor, and are far more reliable than the volume ids.
        for platform, marker in (
            ("dreamcast", b"SEGA SEGAKATANA"),
            ("saturn", b"SEGA SEGASATURN"),
            ("segacd", b"SEGADISCSYSTEM"),
        ):
            if marker in head[: 32 * 2048]:
                info["platform"] = platform
                info["marker"] = marker.decode("ascii")
                return info
        if descriptor == "BEA01":
            info["udf"] = True
            return info
        info["system_id"] = pvd[8:40].decode("latin-1", "replace").strip(" \x00")
        info["volume_id"] = pvd[40:72].decode("latin-1", "replace").strip(" \x00")
        root = pvd[156:190]
        if len(root) < 14:
            return info
        lba = int.from_bytes(root[2:6], "little")
        size = int.from_bytes(root[10:14], "little")
        sectors = max(1, (size + 2047) // 2048)
        # ``head`` enthält nur die ersten 32 Sektoren (64 KB) — der Vergleich lief früher
        # gegen 512 und lieferte dann einen leeren Ausschnitt, sodass die Wurzel still
        # unlesbar blieb (verschlüsselte PS3-Images wurden so nicht erkannt).
        head_sectors = max(1, len(head) // 2048)
        if lba + sectors <= head_sectors:
            listing = head[lba * 2048 : (lba + sectors) * 2048]
        else:
            listing = read(lba, sectors)
        records = list(_dir_records(listing))
        names = [_strip_version(name).upper() for name, _lba, _size in records]
        # PS3 auch über den Wurzelbaum erkennen: bei verschlüsselten Images liegt in den
        # ersten 32 Sektoren kein Marker, der Baum (PS3_GAME, PS3_DISC.SFB) ist aber lesbar.
        if "platform" not in info and ("PS3_GAME" in names or "PS3_DISC.SFB" in names):
            info["platform"] = "ps3"
            info["marker"] = "PS3_GAME im Wurzelverzeichnis"
        for name, entry_lba, entry_size in records:
            if name.upper().startswith("SYSTEM.CNF"):
                if entry_lba + 1 <= head_sectors:
                    payload = head[entry_lba * 2048 : entry_lba * 2048 + entry_size]
                else:
                    payload = read(entry_lba, max(1, (entry_size + 2047) // 2048))[:entry_size]
                text = payload.decode("latin-1", "replace")
                info["system_cnf"] = text.splitlines()[0][:80] if text else ""
                if PS2_BOOT in text.upper():
                    info["platform"] = "ps2"
                elif PS1_BOOT in text.upper():
                    info["platform"] = "ps1"
                break
        if "platform" not in info and "PSP" in info.get("system_id", "").upper():
            info["platform"] = "psp"
            info["marker"] = "system_id: PSP GAME"
        if "platform" not in info and ("PSP_GAME" in names or "UMD_DATA.BIN" in names):
            info["platform"] = "psp"
            info["marker"] = "PSP_GAME im Wurzelverzeichnis"
        if "platform" not in info and "PLAYSTATION" in info.get("system_id", "").upper():
            info["platform"] = "ps1"
        # Amiga CD32/CDTV schreiben "CDTV" als Systemkennung ins ISO9660
        system_id = info.get("system_id", "").upper()
        if "platform" not in info and ("CDTV" in system_id or "CD32" in system_id):
            info["platform"] = "cd32"
            info["marker"] = f"system_id: {info.get('system_id', '')} (Amiga CD32/CDTV)"
        # Amiga-CD-ROMs (Sampler, Coverdisks, AmigaOS-CDs) tragen "AMIGA" — kein
        # CDTV-Boot, also kein CD32. Eigene Plattform, damit sie ein Etikett haben.
        if "platform" not in info and system_id.startswith("AMIGA"):
            info["platform"] = "amigacd"
            info["marker"] = f"system_id: {info.get('system_id', '')} (Amiga-CD-ROM)"
        if "platform" not in info:
            # Neo Geo CD: ISO9660 with 000.000/NNNNNNN.PRG files or the
            # ABS.TXT/BIB.TXT/CPY.TXT boot trio in the root directory
            prg = sum(1 for name in names if name.endswith(".PRG"))
            boot_trio = sum(1 for name in names if name in ("ABS.TXT", "BIB.TXT", "CPY.TXT"))
            ngcd_files = sum(1 for name in names if name.endswith((".PRG", ".SPR", ".Z80")))
            if ("000.000" in names and prg >= 3) or boot_trio >= 2 or ngcd_files >= 10:
                info["platform"] = "neogeocd"
                info["marker"] = (
                    "000.000 + .PRG" if prg >= 3 else "ABS/BIB/CPY.TXT" if boot_trio >= 2 else ".PRG/.SPR-Dateien"
                )
        return info
    except Exception:  # noqa: BLE001 - a broken image must not break the scan
        return None


def _disc_cache_path() -> str:
    base = cache_base()
    return os.path.join(base, "probe.json")


def _load_disc_cache() -> None:
    global _DISC_CACHE_LOADED
    if _DISC_CACHE_LOADED:
        return
    _DISC_CACHE_LOADED = True
    try:
        with open(_disc_cache_path(), encoding="utf-8") as handle:
            data = json.load(handle)
        if isinstance(data, dict):
            _DISC_CACHE.update(data)
    except (OSError, ValueError):
        pass


_SAVE_DUE = 0


def _save_disc_cache(force: bool = False) -> None:
    """Cache schreiben — gedrosselt, sonst schreibt ein grosser Scan die Datei je Eintrag neu."""
    global _SAVE_DUE
    _SAVE_DUE += 1
    if not force and _SAVE_DUE % 200:
        return
    path = _disc_cache_path()
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = f"{path}.{os.getpid()}"
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(_DISC_CACHE, handle)
        os.replace(tmp, path)
    except OSError:
        pass


def chd_disc_info(path: str) -> dict | None:
    """Read boot area/PVD from a CD CHD (a few KB, no extraction).

    Results are cached on disk per path/mtime/size: probing costs ~100-200 ms
    per file on a network share, and a library scan touches the same file again
    on every start.
    """
    from . import chdread

    _load_disc_cache()
    try:
        stat = os.stat(path)
        key = f"v{CACHE_VERSION}|{os.path.abspath(path)}|{int(stat.st_mtime)}|{stat.st_size}"
    except OSError:
        return None
    if key in _DISC_CACHE:
        return _DISC_CACHE[key]
    try:
        info = chdread.probe(path)
    except Exception:  # never let a broken file break the scan
        info = None
    _DISC_CACHE[key] = info
    _save_disc_cache()
    return info


def chd_metadata_tags(path: str, buffer: bytes | None = None, meta_offset: int = 0) -> list[bytes]:
    """Walk the CHD v5 metadata chain and return the tags it contains.

    Metadata usually sits directly behind the header, so a single large read
    covers header and chain; only unusual files need an extra seek.
    """
    tags: list[bytes] = []
    offset = meta_offset
    seen = 0
    while offset and seen < 64:
        if buffer is not None and offset + 16 <= len(buffer):
            entry = buffer[offset : offset + 16]
        else:
            entry = _read(path, offset, 16)
        if len(entry) < 16:
            break
        tags.append(entry[:4])
        offset = int.from_bytes(entry[12:16], "big")
        seen += 1
    return tags


def chd_header(path: str) -> dict | None:
    """Read the CHD v5 header (big-endian) and derive the media type."""
    data = _read(path, 0, 2048)
    if len(data) < 64 or not data.startswith(CHD_MAGIC):
        return None
    be = lambda start, end: int.from_bytes(data[start:end], "big")  # noqa: E731
    unit = be(60, 64)
    meta_offset = be(48, 56)
    if meta_offset and meta_offset + 16 > len(data):
        data = _read(path, 0, 65536)
    tags = chd_metadata_tags(path, data, meta_offset)
    if any(tag in CHD_CD_TAGS for tag in tags):
        kind = "cd"
    elif any(tag.startswith(b"DVD") for tag in tags):
        kind = "dvd"
    elif unit == 2448:
        kind = "cd"
    elif unit == 2048:
        kind = "dvd"
    else:
        kind = "other"
    return {
        "version": be(12, 16),
        "logical": be(32, 40),
        "hunk": be(56, 60),
        "unit": unit,
        "type": kind,
        "tags": [tag.decode("ascii", "replace") for tag in tags],
    }


@dataclass
class Detection:
    kind: str = "unknown"
    layout: str | None = None
    optimized: bool = False
    platform: str | None = None
    note: str = ""

    @property
    def label(self) -> str:
        base = KIND_LABELS.get(self.kind, self.kind)
        if self.kind == "xiso" and self.layout:
            base = f"{base} ({LAYOUT_LABELS.get(self.layout, self.layout)})"
        if self.kind == "chd" and self.layout:
            base = f"{base} ({CHD_TYPE_LABELS.get(self.layout, self.layout)})"
        if self.optimized:
            base += ", optimiert"
        return base

    @property
    def is_xbox(self) -> bool:
        return self.kind == "xiso"


# Die Erkennung fragt denselben Kopfbereich mehrfach ab (128 B, 8 KB, 66 KB …). Über SMB
# kostet jeder Zugriff eine Round-Trip-Zeit; ein Puffer je Datei macht aus fünf einen.
HEAD_LIMIT = 0x10800  # 66 KB: reicht für SNES-Kopf (0x10000) samt 512-Byte-Kopierkopf
_HEAD_PATH = ""
_HEAD_DATA = b""
_IN_SNIFF = False


def forget_head() -> None:
    """Kopfpuffer verwerfen — nach Schreibvorgängen oder wenn eine Datei wechselt."""
    global _HEAD_PATH, _HEAD_DATA
    _HEAD_PATH = ""
    _HEAD_DATA = b""


def _read_raw(path: str, offset: int, length: int) -> bytes:
    try:
        with open(path, "rb") as handle:
            handle.seek(offset)
            return handle.read(length)
    except OSError:
        return b""


def _read(path: str, offset: int, length: int) -> bytes:
    """Bytes aus einer Datei — Kopfbereich aus dem Puffer (gemessen: 279 → 118 ms je Datei).

    Der Puffer gilt nur **innerhalb** einer Erkennung (`_IN_SNIFF`): so kann ein Aufrufer
    wie `xiso_layout()` nach einem Schreibvorgang nie veraltete Bytes sehen.
    """
    global _HEAD_PATH, _HEAD_DATA
    if _IN_SNIFF and offset + length <= HEAD_LIMIT:
        if path != _HEAD_PATH:
            _HEAD_DATA = _read_raw(path, 0, HEAD_LIMIT)
            _HEAD_PATH = path
        return _HEAD_DATA[offset:offset + length]
    return _read_raw(path, offset, length)


def xiso_layout(path: str) -> dict | None:
    """Return {'layout','offset','optimized'} when the file is an Xbox image."""
    try:
        size = os.path.getsize(path)
    except OSError:
        return None
    if size < HEADER_OFFSET + len(XISO_MAGIC):
        return None
    for name, extra in LAYOUT_OFFSETS:
        offset = HEADER_OFFSET + extra
        if size < offset + len(XISO_MAGIC):
            continue
        if _read(path, offset, len(XISO_MAGIC)) == XISO_MAGIC:
            optimized = size > OPTIMIZED_TAG_OFFSET + 8 and _read(path, OPTIMIZED_TAG_OFFSET, 8) == b"in!xiso!"
            return {"layout": name, "offset": offset, "optimized": optimized}
    return None


def _looks_like_text(data: bytes) -> bool:
    if not data:
        return False
    sample = data[:512]
    printable = sum(1 for byte in sample if 9 <= byte <= 13 or 32 <= byte <= 126 or byte >= 160)
    return printable / len(sample) > 0.9


CUE_MARKERS = (
    (b"SEGADISCSYSTEM", "segacd"),
    (b"SEGA SEGASATURN", "saturn"),
    (b"SEGA SEGAKATANA", "dreamcast"),
    (b"CD-RTOS", "cdi"),
)


def operafs_volume(head: bytes) -> bool:
    """3DO-Disc erkennen: OperaFS-Volumenkopf im Sektor 0.

    Echte 3DO-Images beginnen (nach dem Sektorkopf) mit ``01 5A 5A 5A`` und
    tragen ``CD-ROM`` in den ersten 64 Byte. Das bloße Wort ``3DO`` im
    Bootbereich reicht nicht: Amiga-Disc-Magazine und Sampler erwähnen es im
    Text, und dann bekam eine CD32-Disc die 3DO-Karten (8 Fehltreffer im
    CD32-Ordner). Geprüft: echte 3DO 5/5, CD32-Sätze 0/129.
    """
    for offset in (16, 24, 0):  # MODE1/2352, MODE2/2352, MODE1/2048
        data = head[offset : offset + 2048]
        # Das Label steht mal als "CD-ROM", mal als "cd-rom" in den Daten
        if len(data) >= 64 and data.startswith(b"\x01\x5a\x5a\x5a") and b"cd-rom" in data[:64].lower():
            return True
    return False


def cue_platform(cue_path: str) -> tuple[str | None, str]:
    """Plattform eines CUE/BIN-Sets aus Datentrack und ISO-Struktur."""
    from . import cueinfo

    read, start = cueinfo.make_reader(cue_path)
    if read is None:
        # Jaguar-CD: alle Spuren sind AUDIO, die Daten stecken in den Frames.
        # Also die BIN durchsuchen, statt aufzugeben.
        found = cue_jaguar(cue_path)
        if found:
            return "jagcd", found
        return None, "kein Datentrack im CUE"
    head = cueinfo.head_bytes(cue_path, 32)
    if operafs_volume(head):
        return "3do", "OperaFS-Volumenkopf im Sektor 0"
    for marker, platform in CUE_MARKERS:
        if marker in head[: 32 * 2352]:
            return platform, f"{marker.decode('ascii')} im Bootbereich"
    info = iso_disc_info(cue_path, reader=read)
    if info and info.get("platform"):
        parts = [f"{key}: {info[key]}" for key in ("system_cnf", "system_id", "volume_id") if info.get(key)]
        return info["platform"], tr("Disc-Kennung ") + (", ".join(parts) or tr("gefunden"))
    if info:
        parts = [f"{key}: {info[key]}" for key in ("system_id", "volume_id") if info.get(key)]
        if parts:
            return None, tr("Disc-Kennung ohne Plattformzuordnung (") + ", ".join(parts) + ")"
    if start > 0:
        composer = cueinfo.parse(cue_path)
        return (
            "pce",
            f"kein ISO9660; Daten-Track ab Frame {start} nach {len(composer)} Tracks — PC-Engine-CD-Layout",
        )
    return None, "keine Plattformkennung"


def cue_jaguar(cue_path: str) -> str:
    """Jaguar-CD in einem CUE/BIN-Set finden (Daten in AUDIO-Frames)."""
    from . import jaguar

    folder = os.path.dirname(cue_path)
    for name in _cue_files(cue_path):
        path = name if os.path.isabs(name) else os.path.join(folder, name)
        if not os.path.isfile(path):
            continue
        found = jaguar.probe_file(path)
        if found:
            markers = "/".join(found["markers"])
            megabytes = found["bytes"] / 2**20
            order = ", 16-Bit-Wortreihenfolge getauscht" if found.get("swapped") else ""
            return (
                f"Jaguar-CD: Daten in den AUDIO-Frames ({markers}){order}, "
                f"{megabytes:.0f} MB durchsucht"
            )
    return ""


def _cue_files(cue_path: str) -> list[str]:
    """Dateinamen aus einem Cuesheet (FILE-Zeilen)."""
    names: list[str] = []
    try:
        with open(cue_path, encoding="utf-8", errors="replace") as handle:
            for line in handle:
                stripped = line.strip()
                if not stripped.upper().startswith("FILE"):
                    continue
                parts = stripped.split('"')
                if len(parts) > 1:
                    names.append(parts[1])
                else:
                    fields = stripped.split()
                    if len(fields) > 1:
                        names.append(fields[1])
    except OSError:
        pass
    return names


def _m3u_platform(path: str, entries: list[str]) -> str | None:
    """Plattform einer Playlist aus dem Inhalt ihrer ersten Disc."""
    folder = os.path.dirname(path)
    for entry in entries:
        target = entry if os.path.isabs(entry) else os.path.join(folder, entry)
        if not os.path.isfile(target) or os.path.splitext(target)[1].lower() == ".m3u":
            continue
        probe = sniff_file(target)
        if probe.platform:
            return probe.platform
    return None


def _sniff_text(path: str) -> Detection | None:
    # 8 KB statt 2 KB: Cuesheets mit vielen REM/CATALOG-Zeilen schieben FILE und
    # TRACK sonst aus dem Fenster
    data = _read(path, 0, 8192)
    if not _looks_like_text(data):
        return None
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        text = data.decode("latin-1", "replace")
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines:
        return None
    first = lines[0].upper()
    suffix = os.path.splitext(path)[1].lower()
    DISC_SUFFIXES = (".cue", ".chd", ".iso", ".pbp", ".m3u", ".bin")
    entries = [line for line in lines if not line.startswith("#")]
    # Eigene Playlists schreiben nur Pfade (kein #EXTM3U) — eine .m3u, deren
    # Zeilen alle auf Disc-Dateien zeigen, ist trotzdem ein Satz.
    if suffix == ".m3u" and entries and all(line.lower().endswith(DISC_SUFFIXES) for line in entries):
        platform = _m3u_platform(path, entries)
        note = f"{len(entries)} Disc(s)"
        return Detection("m3u", platform=platform, note=note)
    if first.startswith("#EXTM3U") or (first.startswith("#") and any(l.lower().endswith(DISC_SUFFIXES) for l in lines[1:])):
        return Detection("m3u", platform=_m3u_platform(path, entries))
    # Cuesheet erkennen, egal womit es beginnt: CATALOG/TITLE/PERFORMER/REM sind
    # erlaubte Kopfzeilen (32 Sätze im CD32-Ordner begannen mit CATALOG und
    # galten als "unknown" — ohne jede Karte). Verlangt werden die drei
    # Pflichtteile des Formats: FILE "…" <Typ>, TRACK <nr> und INDEX <nr>.
    # Die Anführungszeichen und der Dateityp trennen ein echtes Cuesheet von
    # einem Textdokument, das die Wörter zufällig enthält.
    has_file = any(
        re.match(r'FILE\s+"[^"]+"\s+(BINARY|MOTOROLA|AIFF|WAVE|MP3)', line.upper()) for line in lines
    )
    has_track = any(re.match(r"TRACK\s+\d", line.upper()) for line in lines)
    has_index = any(re.match(r"INDEX\s+\d", line.upper()) for line in lines)
    if has_file and has_track and has_index:
        platform, note = cue_platform(path)
        return Detection("cue", platform=platform, note=note)
    if re.match(r"^\d+$", first) and len(lines) > 2 and all(len(line.split()) >= 6 for line in lines[1:]):
        return Detection("gdi", platform=None)
    return None


def xbox_platform(path: str, layout: str) -> str | None:
    """Return 'xbox' or 'xbox360' from the XDVDFS root directory.

    Original Xbox images carry ``default.xbe`` in the root, Xbox 360 images
    ``default.xex``. Both use the same XDVDFS container, so the header alone
    cannot tell them apart.
    """
    extra = dict(LAYOUT_OFFSETS).get(layout, 0)
    header = _read(path, HEADER_OFFSET + extra, 32)
    if len(header) < 28:
        return "xbox360" if layout == "xgd3" else "xbox"
    root_sector = int.from_bytes(header[20:24], "little")
    root_size = int.from_bytes(header[24:28], "little")
    if not root_sector or not root_size:
        return "xbox360" if layout == "xgd3" else "xbox"
    data = _read(path, root_sector * 2048 + extra, min(root_size, 128 * 1024)).lower()
    if b"default.xex" in data or b".xex" in data:
        return "xbox360"
    if b"default.xbe" in data or b".xbe" in data:
        return "xbox"
    return "xbox360" if layout == "xgd3" else "xbox"


def disc_header(window: bytes) -> dict | None:
    """GameCube/Wii disc header (ID, magic, title) from a head buffer.

    The same 0x440-byte header sits at offset 0 of a plain image and is copied
    into every container; ``window`` is searched for the magic word, so .iso,
    .wbfs, .wia, .rvz and .gcz are all handled by one rule. Returns ``None``
    when the buffer holds no header — then the platform stays unknown instead
    of being guessed from the container type.
    """
    for magic, platform, back in ((WII_MAGIC, "wii", 0x18), (GC_MAGIC, "gamecube", 0x1C)):
        index = window.find(magic)
        if index < back:
            continue
        start = index - back
        game_id = window[start : start + 6]
        if len(game_id) < 6 or not all(32 <= byte <= 126 for byte in game_id):
            continue
        title = window[start + 0x20 : start + 0x60].split(b"\x00")[0].decode("latin-1", "replace").strip()
        layer = window[start + 0x60 : start + 0x64]
        return {
            "platform": platform,
            "game_id": game_id.decode("ascii", "replace").strip(),
            "title": title,
            # 0x60 tells single (0) from dual layer (1) — decides the ISO size
            "dual_layer": len(layer) == 4 and int.from_bytes(layer, "big") == 1,
        }
    return None


RVZ_MAGIC = b"RVZ"


def rvz_disc_size(path: str) -> int | None:
    """Disc-Größe aus dem RVZ-Kopf (u64 big-endian bei 0x24).

    Sagt genau, wie groß die ISO wird, die dolphin-tool daraus schreibt — die
    einzige verlässliche Zahl für den Fortschrittsbalken (der RVZ-Kopf hat kein
    Größenfeld im ``header -j``, aber dieses).
    """
    data = _read(path, 0, 0x2C)
    if len(data) < 0x2C or not data.startswith(RVZ_MAGIC):
        return None
    size = int.from_bytes(data[0x24:0x2C], "big")
    return size if size > 0 else None


def disc_header_of(path: str) -> dict | None:
    """Disc header of a GameCube/Wii image, whatever container it sits in."""
    return disc_header(_read(path, 0, DISC_HEADER_WINDOW))


def disc_header_note(info: dict | None) -> tuple[str | None, str]:
    """(platform, note) for a GameCube/Wii disc, honest when nothing was found."""
    if not info:
        return None, "kein GameCube-/Wii-Disc-Kopf gefunden (nur Kopfdaten)"
    parts = [info["game_id"]] if info.get("game_id") else []
    if info.get("title"):
        parts.append(info["title"])
    return info["platform"], " · ".join(parts)


PS3_ID = re.compile(r"\[([A-Z]{4}[0-9]{5})\]")


def ps3_note(path: str, note: str) -> str:
    """Titel-Kennung aus dem Dateinamen (… [BLES01455].iso) an die Notiz hängen."""
    match = PS3_ID.search(os.path.basename(path))
    if not match:
        return note
    return f"{note}, Kennung {match.group(1)}" if note else f"Kennung {match.group(1)}"


PS1_DISC_ID = ("SLUS", "SLES", "SLPS", "SLPM", "SCUS", "SCES", "SCPS", "SIPS", "SLKA", "SCED", "SLED")


def jaguar_note(path: str, found: dict) -> str:
    """Jaguar-CD-Notiz: welche Spur die Daten trägt und wie sie deklariert ist.

    Jaguar-CDs liegen als reine AUDIO-Spuren im CHD; die Spieldaten stecken in
    den Frames und werden über die Marker ATARI/BIGP gefunden. Ohne Spurangabe
    klingt „kein Datentrack" nach einem kaputten Image.
    """
    markers = "/".join(found.get("markers") or [])
    megabytes = found.get("bytes", 0) / 2**20
    offsets = found.get("offsets") or {}
    first = min(offsets.values()) if offsets else None
    if first is None:
        return f"Jaguar-CD ({markers}), {megabytes:.0f} MB dekodiert"
    frame = first // 2352
    track_number, track_type, track_start = 0, "", 0
    try:
        from . import chdread

        position = 0
        for index, track in enumerate(chdread.track_table(path), start=1):
            span = track["frames"] + track["pregap"]
            if position <= frame < position + span:
                track_number, track_type, track_start = index, track["type"], position
                break
            position += span
    except (OSError, ValueError):
        pass
    if not track_number:
        return f"Jaguar-CD ({markers}), Marker ab Frame {frame}, {megabytes:.0f} MB dekodiert"
    declared = "als AUDIO deklariert, " if track_type.upper() == "AUDIO" else f"{track_type}, "
    return (
        f"Jaguar-CD: Spur {track_number} trägt die Daten ({declared}Jaguar-Format), "
        f"{markers} ab Frame {frame - track_start} der Spur, {megabytes:.0f} MB dekodiert"
    )


RAW_SYNC = b"\x00" + b"\xff" * 10 + b"\x00"


def bin_note(path: str) -> tuple[str | None, str]:
    """Plattform einer rohen 2352-Byte-BIN (ohne Cuesheet).

    Rohsektoren tragen ab 0x10 den ISO9660-Kopf; daraus lässt sich die Plattform
    lesen, auch ohne CUE. Sync und Modus sagen, ob MODE1 oder MODE2 vorliegt.
    """
    try:
        with open(path, "rb") as handle:
            head = handle.read(2352 * 20)
    except OSError:
        return None, ""
    if len(head) < 2352 * 17 or head[:12] != RAW_SYNC:
        return None, ""
    mode = head[15]
    if mode not in (1, 2):
        return None, ""
    pvd = head[16 * 2352 + 16 : 16 * 2352 + 16 + 2048]
    if pvd[1:6] != b"CD001":
        return None, f"Rohsektoren MODE{mode}, kein ISO9660"

    def read(lba: int, count: int = 1) -> bytes:
        # Jeder Rohsektor trägt 16 Byte Kopf — die Nutzdaten liegen dazwischen,
        # also Sektor für Sektor lesen statt am Stück (sonst verschiebt sich der
        # PVD und nichts wird gefunden).
        out = bytearray()
        try:
            with open(path, "rb") as handle:
                for index in range(count):
                    handle.seek((lba + index) * 2352 + 16)
                    block = handle.read(2048)
                    if len(block) < 2048:
                        break
                    out += block
        except OSError:
            return b""
        return bytes(out)

    info = iso_disc_info(path, reader=read) or {}
    platform = info.get("platform")
    parts = [f"Rohsektoren MODE{mode}"]
    for key in ("system_id", "volume_id"):
        if info.get(key):
            parts.append(f"{key}: {info[key]}")
    marker = info.get("marker") or ""
    # Die Systemkennung steht schon oben — nur zusätzliche Marker ergänzen
    if marker and not marker.startswith("system_id"):
        parts.append(marker)
    if not platform:
        parts.append("kein Cuesheet, Plattform unklar")
    return platform, ", ".join(parts)


CDI_VERSIONS = (0x80000004, 0x80000005, 0x80000006)


def cdi_signature(path: str) -> tuple[bool, str]:
    """DiscJuggler-Image? Am Dateiende stehen Version und Kopf-Offset.

    cdirip prüft genau diese acht Bytes, deshalb ist das die verlässlichste
    Erkennung — ein CDI trägt keine Kennung am Anfang.
    """
    try:
        size = os.path.getsize(path)
        if size < 16:
            return False, ""
        with open(path, "rb") as handle:
            handle.seek(size - 8)
            tail = handle.read(8)
    except OSError:
        return False, ""
    if len(tail) < 8:
        return False, ""
    version = int.from_bytes(tail[0:4], "little")
    offset = int.from_bytes(tail[4:8], "little")
    if version not in CDI_VERSIONS or not offset or offset >= size:
        return False, ""
    names = {0x80000004: "2.0", 0x80000005: "3.0", 0x80000006: "3.5"}
    return True, f"DiscJuggler {names[version]}, Kopf bei {offset}"


def pbp_note(path: str) -> tuple[str | None, str]:
    """Plattform eines EBOOT: PS1-Klassiker (CATEGORY ME / PS1-Kennung) oder PSP."""
    from . import pbp as pbp_mod

    info = pbp_mod.info(path)
    if not info:
        return None, "PARAM.SFO nicht lesbar"
    parts = []
    if info.get("TITLE"):
        parts.append(str(info["TITLE"]))
    disc_id = str(info.get("DISC_ID") or "").strip()
    if disc_id:
        parts.append(tr("Disc-Kennung ") + str(disc_id))
    category = str(info.get("CATEGORY") or "").strip()
    if category:
        parts.append(f"Kategorie {category}")
    platform = None
    if category == "ME" or disc_id.upper().startswith(PS1_DISC_ID):
        platform = "ps1"
    elif category == "MG":
        platform = "psp"
    return platform, ", ".join(parts)


ARCHIVE_DISC_SUFFIXES = (
    ".iso", ".chd", ".cue", ".gdi", ".bin", ".pbp", ".rvz", ".wbfs", ".wia", ".gcm", ".cso", ".zso",
)

# --- Steckmodul-ROMs ---------------------------------------------------
ROM_PLATFORM_BY_SUFFIX: dict[str, str] = {
    ".sfc": "snes",
    ".smc": "snes",
    ".fig": "snes",
    ".swc": "snes",
    ".snes": "snes",
    # Satellaview: 1-MB-Abbilder für die BS-X-Erweiterung (SNES-Hardware)
    ".bs": "snes",
    ".md": "genesis",
    ".gen": "genesis",
    ".smd": "genesis",
    ".32x": "sega32x",
    ".nes": "nes",
    ".fds": "nes",
    ".unf": "nes",
    ".sms": "sms",
    ".gg": "sms",
    ".a78": "atari7800",
    ".pce": "pcecard",
    ".sgx": "pcecard",
    ".j64": "jaguar",
    ".jag": "jaguar",
    ".z64": "n64",
    ".v64": "n64",
    ".n64": "n64",
    ".neo": "neogeo",
}

N64_HEADS = (
    (b"\x80\x37\x12\x40", "N64-Kopf (Big-Endian)", "z64"),
    (b"\x37\x80\x40\x12", "N64-Kopf (byte-getauscht, .v64)", "v64"),
    (b"\x40\x12\x37\x80", "N64-Kopf (Little-Endian, .n64)", "n64"),
)


def n64_order(path: str) -> str | None:
    """Bytereihenfolge eines Nintendo-64-ROMs: z64 (big), v64 (16-Bit getauscht), n64 (little)."""
    head = _read(path, 0, 4)
    for magic, _note, order in N64_HEADS:
        if head.startswith(magic):
            return order
    return None


JAGUAR_MARKERS = (b"ATARI", b"JAGUAR", b"BIGP")
JAGUAR_WINDOW = 512 * 1024


def _jaguar_marker(blob: bytes) -> str | None:
    for marker in JAGUAR_MARKERS:
        if marker in blob:
            return marker.decode("ascii")
    return None


def _swap16(blob: bytes) -> bytes:
    """16-Bit-Bytepaare tauschen (die "getauschte" Jaguar-Fassung)."""
    out = bytearray(len(blob))
    out[0::2] = blob[1::2]
    out[1::2] = blob[0::2]
    return bytes(out)


def jaguar_order(path: str) -> str | None:
    """``j64`` (Standard) oder ``jag`` (16-Bit getauscht) — Marker zuerst, Endung als Rückfall.

    Jaguar-ROMs haben keine Kopfzeile; im Standard-Bild stehen ``ATARI``/``JAGUAR``/``BIGP``
    lesbar im Inhalt, in der getauschten Fassung erst nach dem Paartausch. Gemessen an 75
    ROMs: Standard trifft bei 13, getauscht bei den übrigen nicht — deshalb entscheidet am
    Ende die Endung.
    """
    blob = _read(path, 0, JAGUAR_WINDOW)
    if not blob:
        return None
    if _jaguar_marker(blob):
        return "j64"
    if _jaguar_marker(_swap16(blob)):
        return "jag"
    suffix = os.path.splitext(path)[1].lower()
    if suffix == ".jag":
        return "jag"
    if suffix == ".j64":
        return "j64"
    return None


def jaguar_rom_note(size: int) -> str:
    """Zusatz für Jaguar-ROMs mit ungewöhnlicher Größe (1/2/4 MB sind die Norm)."""
    if size and size % (1024 * 1024):
        return f" · Größe {size} B ist kein Vielfaches von 1 MB (ungewöhnlich)"
    return ""


SNES_SUFFIXES = (".sfc", ".smc", ".snes", ".fig", ".swc")


def snes_header_size(path_or_size) -> int:
    """512, wenn die Datei einen Kopierkopf trägt (Größe endet auf …512), sonst 0.

    Kopier-Dumps alter Diskettenstationen haben 512 Byte vor dem ROM; NoIntro
    liefert kopfkopf-freie `.sfc`. Erkennungsmerkmal ist allein ``Größe % 1024``.
    """
    size = path_or_size if isinstance(path_or_size, int) else os.path.getsize(path_or_size)
    return 512 if size and size % 1024 == 512 else 0


def snes_header_note(size: int) -> str:
    if snes_header_size(size):
        return " · 512-Byte-Kopierkopf"
    return ""


def _snes_header_ok(head: bytes, offset: int) -> bool:
    """SNES-Kopf prüfen: Prüfsumme+Komplement und ein gültiges Mapping-Byte.

    Die Prüfsummenrelation allein reicht nicht — in einem HuCard-ROM (PC Engine)
    stand zufällig ein passendes Paar und die Disc galt als SNES. Deshalb zusätzlich
    das Mapping-Byte bei +0x15 (LoROM/HiROM-Varianten 0x20–0x35) und ein
    lesbarer Titel.
    """
    block = head[offset : offset + 0x20]
    if len(block) < 0x20:
        return False
    checksum = int.from_bytes(block[0x1C:0x1E], "little")
    complement = int.from_bytes(block[0x1E:0x20], "little")
    if (checksum ^ complement) != 0xFFFF:
        return False
    if checksum in (0x0000, 0xFFFF):
        return False
    if block[0x15] not in (0x20, 0x21, 0x22, 0x23, 0x25, 0x30, 0x31, 0x32, 0x35):
        return False
    title = block[:21]
    lesbar = sum(1 for byte in title if 0x20 <= byte <= 0x7E)
    return lesbar >= 8


def rom_platform(head: bytes, suffix: str = "") -> tuple[str | None, str]:
    """Plattform eines ROM-Abbilds — Kopfzeile zuerst, Endung als Rückfall.

    Reihenfolge zählt: ein Mega-Drive-Modul trägt "SEGA" bei 0x100, ein 32X-Modul
    "SEGA 32X" an derselben Stelle; HuCards (PC Engine) und Jaguar-ROMs haben
    **keine** Kopfzeile, dort entscheidet allein die Endung.
    """
    suffix = suffix.lower()
    if suffix == ".bs":
        # Satellaview-ROMs sind Ausstrahlungs-Abbilder ohne SNES-Kopfzeile; die
        # Endung ist hier der einzige Hinweis (gemessen: 6 Dateien, alle 1 MB)
        return "snes", "Satellaview (BS-X), Abbild ohne SNES-Kopf"
    for magic, note, _order in N64_HEADS:
        if head.startswith(magic):
            return "n64", note
    if head.startswith(b"\x4e\x45\x53\x1a"):
        return "nes", "iNES-Kopfzeile"
    if head[1:10] == b"ATARI7800":
        return "atari7800", "ATARI7800-Kopfzeile"
    for offset in (0x7FF0, 0x3FF0):
        if head[offset : offset + 8] == b"TMR SEGA":
            return "sms", "TMR-SEGA-Kopfzeile (Master System/Game Gear)"
    tag = head[0x100:0x110]
    if tag.startswith(b"SEGA"):
        if b"32X" in tag:
            return "sega32x", "Kopfzeile SEGA 32X"
        if suffix == ".32x":
            # 32X-Module mit gewöhnlicher Genesis-Kopfzeile (SDK-Builds, Homebrew)
            return "sega32x", "Endung .32x (Kopfzeile nennt SEGA GENESIS)"
        return "genesis", "Kopfzeile " + tag.decode("latin-1").strip()
    # 512 Byte Kopierkopf (Copier-Dumps) verschieben den SNES-Kopf. Nur prüfen,
    # wenn die Endung nicht schon eine andere Plattform nennt — ein HuCard-ROM mit
    # zufällig passenden Bytes darf nicht als SNES gelten.
    suffix_platform = ROM_PLATFORM_BY_SUFFIX.get(suffix)
    if suffix_platform in (None, "snes"):
        for offset in (0x7FC0, 0xFFC0, 0x7FC0 + 512, 0xFFC0 + 512):
            if _snes_header_ok(head, offset):
                return "snes", f"SNES-Kopf bei 0x{offset:X} (Prüfsumme stimmt)"
    if suffix in ROM_PLATFORM_BY_SUFFIX:
        platform = ROM_PLATFORM_BY_SUFFIX[suffix]
        note = f"Endung {suffix}"
        if platform == "pcecard":
            note += " (HuCard ohne Kopfzeile)"
        elif platform == "jaguar":
            note += " (kein Kopf im ROM)"
        return platform, note
    return None, ""


def archive_info(path: str) -> tuple[str | None, str]:
    """Plattform und Notiz eines Archivs.

    ZIP lässt sich ohne Werkzeug lesen: die Endungen der Einträge sagen, was
    drinliegt, und vom ersten ROM wird die Kopfzeile gelesen (0.6). 7z und RAR
    bleiben ohne Notiz, damit ein Bibliotheksscan keinen Prozess je Datei startet.
    """
    if not path.lower().endswith(".zip"):
        return None, ""
    try:
        with zipfile.ZipFile(path) as archive:
            members = [item for item in archive.infolist() if not item.is_dir()]
    except (OSError, zipfile.BadZipFile):
        return None, ""
    if not members:
        return None, "leeres Archiv"
    names = [item.filename for item in members]
    suffixes = [os.path.splitext(name)[1].lower() for name in names]
    entries = f"{len(names)} Datei" + ("" if len(names) == 1 else "en")
    # MAME-Satz für Neo Geo: Programm-, Grafik- und Musik-ROM als .p1/.c1/.m1
    if ".p1" in suffixes and ".c1" in suffixes:
        return "neogeo", f"{entries}, Neo-Geo-Satz (.p1/.c1)"
    rom = next((name for name in names if os.path.splitext(name)[1].lower() in ROM_PLATFORM_BY_SUFFIX), None)
    if rom:
        try:
            with zipfile.ZipFile(path) as archive, archive.open(rom) as handle:
                head = handle.read(0x10000 + 512)
        except (OSError, zipfile.BadZipFile):
            head = b""
        platform, note = rom_platform(head, os.path.splitext(rom)[1])
        if platform:
            # Bei mehreren ROMs im Archiv sagen, nach welchem entschieden wurde
            extra = f" ({len(names)} ROMs, nach {rom})" if len(names) > 1 else ""
            return platform, f"{note}{extra}"
    discs = [name for name in names if os.path.splitext(name)[1].lower() in ARCHIVE_DISC_SUFFIXES]
    if not discs:
        return None, entries
    return None, f"{entries}, davon {len(discs)} Disc-Image(s)"


def cso_note(path: str) -> tuple[str | None, str]:
    """Plattform aus dem CSO/ZSO-Inhalt (die ISO steckt blockweise dahinter)."""
    from . import cso as cso_mod

    try:
        header = cso_mod.header_of(path)
        reader = cso_mod.make_reader(path)
    except (OSError, ValueError):
        return None, "CSO-Kopf nicht lesbar"
    if not header:
        return None, "CSO-Kopf nicht lesbar"
    parts = [f"{header['magic']}, {header['total']} Bytes, Blockgröße {header['block_size']}"]
    try:
        iso = iso_disc_info(path, reader=reader.read) or {}
    except (OSError, ValueError, IndexError):
        iso = {}
    if not iso:
        parts.append("keine ISO9660-Struktur gefunden")
        return None, ", ".join(parts)
    details = [f"{key}: {iso[key]}" for key in ("system_id", "volume_id") if iso.get(key)]
    if (iso.get("system_cnf") or "").strip():
        details.append("Bootzeile: " + iso["system_cnf"].strip())
    if details:
        parts.append(", ".join(details))
    return iso.get("platform"), ", ".join(parts)


def sniff_file(path: str) -> Detection:
    """Erkennung mit Zwischenspeicher (Pfad, Änderungszeit, Größe).

    Ein Bibliotheksscan prüft beim Start jede Datei erneut; über eine Netzfreigabe kostet
    das 0,1–0,3 s je Datei. Das Ergebnis hängt nur am Dateiinhalt, deshalb wird es auf
    Platte gemerkt — dasselbe Muster wie bei `chd_disc_info`.
    """
    try:
        stat = os.stat(path)
    except OSError:
        return _sniff_uncached(path)
    # mtime_ns: eine gleich große Änderung innerhalb derselben Sekunde muss auffallen
    key = f"sniff|v{CACHE_VERSION}|{os.path.abspath(path)}|{stat.st_mtime_ns}|{stat.st_size}"
    _load_disc_cache()
    gespeichert = _DISC_CACHE.get(key)
    if isinstance(gespeichert, dict) and gespeichert.get("kind"):
        try:
            return Detection(**gespeichert)
        except TypeError:
            pass
    ergebnis = _sniff_uncached(path)
    _DISC_CACHE[key] = {feld: getattr(ergebnis, feld) for feld in ("kind", "layout", "optimized", "platform", "note")}
    _save_disc_cache()
    return ergebnis


def _sniff_uncached(path: str) -> Detection:
    """Erkennung mit Kopf-Puffer für die Dauer eines Aufrufs."""
    global _IN_SNIFF
    _IN_SNIFF = True
    forget_head()
    try:
        return _sniff_body(path)
    finally:
        _IN_SNIFF = False
        forget_head()


def _sniff_body(path: str) -> Detection:
    """Erkennung in fester Reihenfolge — Behälter, Disc-Image, Text, Modul.

    Jede Prüfung ist eine eigene Funktion mit demselben Vertrag: gibt sie eine
    `Detection` zurück, ist die Datei erkannt, bei ``None`` geht es weiter.
    """
    try:
        if os.path.isdir(path):
            return Detection("folder")
        size = os.path.getsize(path)
    except OSError:
        return Detection("unknown", note="nicht lesbar")


    head = _read(path, 0, 0x80)
    for probe in (
        _probe_chd,
        _probe_container,
        _probe_gcm,
        _probe_xiso,
        _probe_iso,
        _probe_text,
        _probe_bin_rom,
        _probe_cd,
        _probe_rom,
    ):
        gefunden = probe(path, size, head)
        if gefunden is not None:
            return gefunden
    suffix = os.path.splitext(path)[1].lower()
    if suffix in (".iso", ".img", ".bin"):
        return Detection("unknown", note=f"{suffix}-Datei ohne bekannte Signatur")
    return Detection("unknown", note=suffix or "ohne Endung")




def _probe_chd(path: str, size: int, head: bytes) -> Detection | None:
    """CHD-Container: Layout aus dem Kopf, Plattform aus Disc- bzw. ISO-Kennung."""
    if not head.startswith(CHD_MAGIC):
        return None
    header = chd_header(path)
    layout = header["type"] if header else "other"
    platform = None
    note = "" if header else "CHD-Kopf nicht lesbar"
    if layout == "cd":
        from . import chdread

        disc = chd_disc_info(path)
        platform = chdread.platform(disc)
        if disc:
            parts = [f"{key}: {disc[key]}" for key in ("system_id", "volume_id") if disc.get(key)]
            if platform:
                note = tr("Disc-Kennung ") + (", ".join(parts) or tr("gefunden"))
            elif parts:
                note = tr("Disc-Kennung ohne Plattformzuordnung (") + ", ".join(parts) + ")"
        if platform in (None, "ps1", "psp"):
            iso = iso_disc_info(path, chd=True)
            if iso and iso.get("platform"):
                platform = iso["platform"]
                boot = (iso.get("system_cnf") or iso.get("system_id") or "").strip()
                note = (tr("Bootzeile ") + str(boot)) if boot else tr("Disc-Kennung im Image gefunden")
            elif iso:
                parts = [f"{key}: {iso[key]}" for key in ("system_id", "volume_id") if iso.get(key)]
                if parts:
                    note = tr("Disc-Kennung ") + ", ".join(parts)
            else:
                note = "keine ISO9660-Struktur gefunden (kein Disc-Image?)"
            if platform is None:
                start, track_type, track_count = chdread.data_track_start(path)
                if start > 0 and track_count >= 2:
                    # PC Engine CDs put audio before the data track and often
                    # carry no ISO9660 at all — the only usable fingerprint.
                    platform = "pce"
                    note = (
                        f"kein ISO9660; Daten-Track ab Frame {start} nach "
                        f"{track_count} Tracks ({track_type}) — PC-Engine-CD-Layout"
                    )
                elif start < 0:
                    from . import jaguar

                    found = jaguar.probe(path)
                    if found:
                        platform = "jagcd"
                        note = jaguar_note(path, found)
                    else:
                        note = "kein Datentrack in den Metadaten (nur Audio-Spuren)"
    elif layout == "dvd":
        iso = iso_disc_info(path, dvd=True)
        if iso and iso.get("platform"):
            platform = iso["platform"]
            boot = (iso.get("system_cnf") or iso.get("marker") or iso.get("system_id") or "").strip()
            note = (tr("Bootzeile ") + str(boot)) if boot else tr("Disc-Kennung im Image gefunden")
        elif iso:
            parts = [f"{key}: {iso[key]}" for key in ("system_id", "volume_id") if iso.get(key)]
            if parts:
                note = tr("Disc-Kennung ") + ", ".join(parts)
        else:
            note = "keine ISO9660-Struktur gefunden"
    return Detection("chd", layout=layout, platform=platform, note=note)


def _probe_container(path: str, size: int, head: bytes) -> Detection | None:
    """Gepackte Container am Dateianfang (CSO, ZSO, PBP, WBFS, RVZ, WIA, GCZ, Archiv)."""
    head_map = (
        (b"CISO", "cso"),
        (b"ZISO", "zso"),
        (b"\x00PBP", "pbp"),
        (b"WBFS", "wbfs"),
        (b"RVZ", "rvz"),
        (b"WIA", "wia"),
        (b"GCZ", "gcz"),
        (b"7z\xbc\xaf\x27\x1c", "archive"),
        (b"PK\x03\x04", "archive"),
        (b"Rar!\x1a\x07", "archive"),
    )
    for magic, kind in head_map:
        if head.startswith(magic):
            if kind in ("cso", "zso"):
                platform, note = cso_note(path)
                return Detection(kind, platform=platform, note=note)
            if kind == "pbp":
                platform, note = pbp_note(path)
                return Detection(kind, platform=platform, note=note)
            if kind in ("wbfs", "wia", "rvz", "gcz"):
                platform, note = disc_header_note(disc_header(_read(path, 0, DISC_HEADER_WINDOW)))
                return Detection(kind, platform=platform, note=note)
            if kind == "archive":
                platform, note = archive_info(path)
                return Detection(kind, platform=platform, note=note)
            return Detection(kind)



def _probe_gcm(path: str, size: int, head: bytes) -> Detection | None:
    """GameCube-/Wii-Abbild ohne Container: Kennung an 0x18/0x1C."""
    if not (head[0x18:0x1C] == WII_MAGIC or head[0x1C:0x20] == GC_MAGIC):
        return None
    info = disc_header(head)
    platform, note = disc_header_note(info)
    return Detection("gcm", platform=platform, note=note)



def _probe_xiso(path: str, size: int, head: bytes) -> Detection | None:
    """Xbox-/Xbox-360-Abbild (XDVDFS) anhand der Magic an den bekannten Offsets."""
    layout = xiso_layout(path)
    if layout:
        platform = xbox_platform(path, layout["layout"])
        note = "" if platform else "Xbox-Image, Plattform unklar"
        return Detection(
            "xiso",
            layout=layout["layout"],
            optimized=layout["optimized"],
            platform=platform,
            note=note,
        )

    descriptor = _read(path, 0x8001, 5)


def _probe_iso(path: str, size: int, head: bytes) -> Detection | None:
    """ISO9660 oder UDF: Deskriptor bei 0x8001 (CD001) bzw. 0x8001 (BEA01)."""
    descriptor = _read(path, 0x8001, 5)
    if descriptor == b"CD001":
        iso = iso_disc_info(path)
        platform = (iso or {}).get("platform")
        note = ""
        if iso:
            parts = [f"{key}: {iso[key]}" for key in ("system_id", "volume_id") if iso.get(key)]
            if (iso.get("system_cnf") or "").strip():
                parts.append("Bootzeile: " + iso["system_cnf"].strip())
            if iso.get("marker"):
                marker = iso["marker"]
                # "system_id: PSP GAME" steht sonst doppelt in der Notiz
                if marker.split(":")[-1].strip().upper() not in " ".join(parts).upper():
                    parts.append(marker + " gefunden")
            note = ", ".join(parts)
        if platform == "ps3":
            note = ps3_note(path, note)
        return Detection("iso9660", platform=platform, note=note)
    if descriptor == b"BEA01":
        iso = iso_disc_info(path)
        platform = (iso or {}).get("platform")
        note = "UDF" + (" · PS3-Kennung gefunden" if platform == "ps3" else "")
        if platform == "ps3":
            note = ps3_note(path, note)
        return Detection("udf", platform=platform, note=note)



def _probe_text(path: str, size: int, head: bytes) -> Detection | None:
    """Cuesheets, GDI, M3U und andere Textdateien."""
    text_hit = _sniff_text(path)
    if text_hit:
        return text_hit
    return None


def _probe_bin_rom(path: str, size: int, head: bytes) -> Detection | None:
    """`.bin` ist mehrdeutig: CD-Sektoren oder Modul-Abbild (Mega Drive, 32X)."""
    if os.path.splitext(path)[1].lower() == ".bin" and size <= 32 * 1024 * 1024:
        # .bin ist mehrdeutig: rohe CD-Sektoren ODER Modul-Abbild (Mega Drive, 32X).
        # Ein CD-Abbild beginnt mit dem Sync-Muster 00 FF…FF 00; ein Modul trägt seine
        # Kopfzeile "SEGA …" bei 0x100. Nur dann ist es ein ROM — und nur bei Modulgröße,
        # damit ein Disc-Abbild nicht in die Prüfung gerät.
        kopf = _read(path, 0, 0x8000)
        if kopf and kopf[:12] != b"\x00" + b"\xff" * 10 + b"\x00" and kopf[0x100:0x110].startswith(b"SEGA"):
            platform, note = rom_platform(kopf, ".bin")
            if platform:
                return Detection("rom", platform=platform, note=note + " (.bin als Modul-Abbild)")



def _probe_cd(path: str, size: int, head: bytes) -> Detection | None:
    """Rohe CD-Sektoren (bin) und CDI-Images."""
    is_bin, bin_note_text = bin_note(path)
    if is_bin is not None or bin_note_text:
        return Detection("bin", platform=is_bin, note=bin_note_text)

    is_cdi, cdi_note = cdi_signature(path)
    if is_cdi:
        return Detection("cdi", note=cdi_note)


def _probe_rom(path: str, size: int, head: bytes) -> Detection | None:
    """Steckmodul-ROMs: Endung nennt die Plattform, Kopfzeile bestätigt sie."""
    suffix = os.path.splitext(path)[1].lower()
    if suffix in ROM_PLATFORM_BY_SUFFIX:
        # Steckmodul-ROM: Kopfzeile lesen (SNES braucht bis 0x10000, dazu 512 Byte
        # Kopierkopf), Endung als Rückfall
        platform, note = rom_platform(_read(path, 0, 0x10000 + 512), suffix)
        if platform == "jaguar":
            note += jaguar_rom_note(size)
        elif platform == "snes":
            note += snes_header_note(size)
        return Detection("rom", platform=platform, note=note)
    # Unbekannte Endung: Inhalt mit Jaguar-Markern und glatter MB-Größe?
    # (umbenannte Dumps; die Endung .rom/.abs wird bewusst nicht als eigene Regel geführt)
    if size >= 1024 * 1024 and size % (1024 * 1024) == 0:
        # Ganzes Bild bis 8 MB: nur so findet die Regel auch Dumps, bei denen ATARI
        # erst hinter dem 512-KB-Fenster steht (gemessen: 24 von 75 ROMs)
        blob = _read(path, 0, min(size, 8 * 1024 * 1024))
        marker = _jaguar_marker(blob) or _jaguar_marker(_swap16(blob)) if blob else None
        if marker:
            return Detection(
                "rom",
                platform="jaguar",
                note=f"{marker} im Inhalt, Größe {size // (1024 * 1024)} MB "
                f"(Endung {suffix or 'ohne'} — vermutlich Jaguar-ROM)"
                + jaguar_rom_note(size),
            )


def cue_references(path: str) -> list[str]:
    """Return the data files referenced by a CUE sheet (absolute paths)."""
    folder = os.path.dirname(path)
    refs: list[str] = []
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            for line in handle:
                match = re.match(r'\s*FILE\s+"([^"]+)"', line, re.IGNORECASE)
                if match:
                    refs.append(os.path.join(folder, match.group(1)))
    except OSError:
        pass
    return refs


def gdi_references(path: str) -> list[str]:
    folder = os.path.dirname(path)
    refs: list[str] = []
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            for index, line in enumerate(handle):
                if index == 0:
                    continue
                fields = line.split()
                if len(fields) >= 5:
                    refs.append(os.path.join(folder, fields[4]))
    except OSError:
        pass
    return refs


def m3u_references(path: str) -> list[str]:
    folder = os.path.dirname(path)
    refs: list[str] = []
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            for line in handle:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                refs.append(os.path.join(folder, line))
    except OSError:
        pass
    return refs
