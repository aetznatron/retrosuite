"""PBP/EBOOT: header, PARAM.SFO und das Setzen des Titels.

Ein PBP ist ein flacher Container: 40-Byte-Kopf (``\\0PBP``, Version, acht
Offsets) gefolgt von acht Abschnitten. Der sichtbare Titel (PSP-Menü,
RetroArch, PS3) steht in ``PARAM.SFO`` → ``TITLE``; PSXPackager setzt ihn auf
den Titel der *zuletzt* gepackten Disc, bei Mehrfach-Discs also auf Disc 2/3.

Kein Qt, keine externen Werkzeuge — reine Strukturarbeit.
"""
from __future__ import annotations

import os
import struct
import tempfile

MAGIC = b"\x00PBP"
SECTION_NAMES = (
    "PARAM.SFO",
    "ICON0.PNG",
    "ICON1.PMF",
    "PIC0.PNG",
    "PIC1.PNG",
    "SND0.AT3",
    "DATA.PSP",
    "DATA.PSAR",
)
HEADER_SIZE = 40
SFO_MAGIC = b"\x00PSF"
FMT_STRING = 0x0204
FMT_INT = 0x0404


def _sections(data: bytes) -> list[tuple[str, bytes]]:
    if len(data) < HEADER_SIZE or not data.startswith(MAGIC):
        raise ValueError("kein PBP-Kopf")
    offsets = struct.unpack("<8I", data[8:HEADER_SIZE])
    bounds = list(offsets) + [len(data)]
    return [(name, data[bounds[index] : bounds[index + 1]]) for index, name in enumerate(SECTION_NAMES)]


def _sfo_entries(sfo: bytes) -> list[dict]:
    if not sfo.startswith(SFO_MAGIC):
        raise ValueError("kein PARAM.SFO")
    key_start, data_start, count = struct.unpack("<III", sfo[8:20])
    entries = []
    for index in range(count):
        base = 20 + index * 16
        key_offset, fmt, length, max_length, data_offset = struct.unpack("<HHIII", sfo[base : base + 16])
        end = sfo.find(b"\x00", key_start + key_offset)
        key = sfo[key_start + key_offset : end].decode("utf-8", "replace")
        raw = sfo[data_start + data_offset : data_start + data_offset + max_length]
        if fmt == FMT_STRING:
            value = raw.split(b"\x00")[0].decode("utf-8", "replace")
        else:
            value = struct.unpack("<I", raw[:4])[0]
        entries.append(
            {"key": key, "fmt": fmt, "length": length, "max": max_length, "raw": raw, "value": value}
        )
    return entries


def _sfo_build(entries: list[dict]) -> bytes:
    """PARAM.SFO neu serialisieren (Schlüssel bleiben in ihrer Reihenfolge)."""
    ordered = sorted(entries, key=lambda entry: entry["key"])
    key_table = b""
    key_offsets = []
    for entry in ordered:
        key_offsets.append(len(key_table))
        key_table += entry["key"].encode("utf-8") + b"\x00"
    data_table = b""
    data_offsets = []
    for entry in ordered:
        raw = entry["raw"]
        if len(raw) % 4:
            raw = raw + b"\x00" * (4 - len(raw) % 4)
        data_offsets.append(len(data_table))
        data_table += raw
    key_start = 20 + 16 * len(ordered)
    data_start = key_start + len(key_table)
    if data_start % 4:
        data_start += 4 - data_start % 4
    head = [SFO_MAGIC, struct.pack("<I", 0x00000101), struct.pack("<III", key_start, data_start, len(ordered))]
    table = b""
    for index, entry in enumerate(ordered):
        table += struct.pack(
            "<HHIII",
            key_offsets[index],
            entry["fmt"],
            entry["length"],
            len(entry["raw"]) if entry["raw"] else entry["max"],
            data_offsets[index],
        )
    body = b"".join(head) + table + key_table
    body += b"\x00" * (data_start - len(body))
    return body + data_table


def info(path: str) -> dict:
    """Kopfdaten aus PARAM.SFO lesen, ohne die großen Abschnitte zu laden.

    Liefert die vorhandenen Schlüssel (TITLE, DISC_ID, CATEGORY, REGION, …);
    ein leeres dict bedeutet: kein lesbares PBP.
    """
    try:
        with open(path, "rb") as handle:
            head = handle.read(HEADER_SIZE)
            if len(head) < HEADER_SIZE or not head.startswith(MAGIC):
                return {}
            offsets = struct.unpack("<8I", head[8:HEADER_SIZE])
            end = offsets[1] if offsets[1] > offsets[0] else offsets[0] + 0x2000
            handle.seek(offsets[0])
            sfo = handle.read(max(0, end - offsets[0]))
    except (OSError, struct.error):
        return {}
    try:
        entries = _sfo_entries(sfo)
    except (ValueError, struct.error):
        return {}
    return {entry["key"]: entry["value"] for entry in entries}


def title(path: str) -> str | None:
    """Titel aus PARAM.SFO (``None`` bei kaputtem PBP)."""
    try:
        with open(path, "rb") as handle:
            sections = _sections(handle.read())
        for entry in _sfo_entries(sections[0][1]):
            if entry["key"] == "TITLE":
                return entry["value"]
    except (OSError, ValueError, struct.error):
        return None
    return None


def set_title(path: str, new_title: str) -> str | None:
    """Titel setzen; gibt den alten Titel zurück.

    Passt der neue Titel in das vorhandene Feld (``max`` Bytes), wird nur dieser
    Bereich überschrieben. Sonst wird die PARAM.SFO neu gebaut und die
    Abschnitte dahinter werden verschoben — dafür muss die ganze Datei neu
    geschrieben werden (erst in eine Temp-Datei, dann umbenennen).
    """
    with open(path, "rb") as handle:
        data = handle.read()
    sections = _sections(data)
    entries = _sfo_entries(sections[0][1])
    target = next((entry for entry in entries if entry["key"] == "TITLE"), None)
    if target is None:
        raise ValueError("PARAM.SFO ohne TITLE")
    old_title = target["value"]
    encoded = new_title.encode("utf-8") + b"\x00"
    if len(encoded) <= target["max"]:
        # gleiche Länge des Abschnitts: nur das Feld überschreiben
        key_start, data_start, _count = struct.unpack("<III", sections[0][1][8:20])
        entry_index = entries.index(target)
        base = 20 + entry_index * 16
        offset = struct.unpack("<I", sections[0][1][base + 12 : base + 16])[0]
        sfo = bytearray(sections[0][1])
        start = data_start + offset
        sfo[start : start + target["max"]] = encoded + b"\x00" * (target["max"] - len(encoded))
        struct.pack_into("<I", sfo, base + 4, len(encoded))  # length
        sections[0] = (sections[0][0], bytes(sfo))
    else:
        target["raw"] = encoded
        target["length"] = len(encoded)
        target["max"] = len(encoded)
        sections[0] = (sections[0][0], _sfo_build(entries))
    return old_title if _write(path, data, sections) else None


def _write(path: str, original: bytes, sections: list[tuple[str, bytes]]) -> bool:
    offsets = []
    cursor = HEADER_SIZE
    for _name, blob in sections:
        offsets.append(cursor)
        cursor += len(blob)
        if cursor % 4:
            pad = 4 - cursor % 4
            cursor += pad
    payload = b"".join(
        blob + b"\x00" * ((-len(blob)) % 4) for _name, blob in sections
    )
    header = MAGIC + struct.pack("<I", struct.unpack("<I", original[4:8])[0]) + struct.pack("<8I", *offsets)
    header += b"\x00" * (HEADER_SIZE - len(header))
    folder = os.path.dirname(path) or "."
    handle, temp = tempfile.mkstemp(prefix=".pbp-", dir=folder)
    try:
        with os.fdopen(handle, "wb") as out:
            out.write(header + payload)
        os.replace(temp, path)
    except OSError:
        try:
            os.unlink(temp)
        except OSError:
            pass
        return False
    return True
