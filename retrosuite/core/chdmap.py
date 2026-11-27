"""CHD-v5-Hunk-Tabelle (map) lesen.

Die Tabelle liegt bitgepackt und Huffman-kodiert am Ende der Datei; MAMEs
Format (chd.cpp, decompress_v5_map) wird hier nachgebaut, damit wir jeden
Hunk direkt anspringen und seine Kompression/Länge kennen — auch wenn wir
einen Codec (FLAC) nicht selbst dekodieren können.
"""
from __future__ import annotations

import math
import os

TYPE_BASE = 0  # 0..3: einer der vier Kompressoren aus dem Kopf
TYPE_NONE = 4
TYPE_SELF = 5
TYPE_PARENT = 6
TYPE_RLE_SMALL = 7
TYPE_RLE_LARGE = 8
TYPE_SELF_0 = 9
TYPE_SELF_1 = 10
TYPE_PARENT_SELF = 11
TYPE_PARENT_0 = 12
TYPE_PARENT_1 = 13
MAGIC = b"MComprHD"


class BitReader:
    """MSB-first bit reader over a byte buffer (missing bits read as zero)."""

    __slots__ = ("data", "pos", "length")

    def __init__(self, data: bytes):
        self.data = data
        self.pos = 0
        self.length = len(data) * 8

    def peek(self, count: int) -> int:
        if count <= 0:
            return 0
        bitpos = self.pos
        bytepos = bitpos >> 3
        offset = bitpos & 7
        need = (offset + count + 7) >> 3
        chunk = self.data[bytepos : bytepos + need]
        if len(chunk) < need:
            chunk = chunk + b"\x00" * (need - len(chunk))
        total = need * 8
        value = int.from_bytes(chunk, "big")
        return (value >> (total - offset - count)) & ((1 << count) - 1)

    def remove(self, count: int) -> None:
        self.pos += count

    def read(self, count: int) -> int:
        value = self.peek(count)
        self.remove(count)
        return value

    def overflow(self) -> bool:
        return self.pos > self.length


def _import_tree_rle(reader: BitReader, numcodes: int, maxbits: int) -> list[int]:
    width = 5 if maxbits >= 16 else (4 if maxbits >= 8 else 3)
    lengths: list[int] = []
    while len(lengths) < numcodes:
        nodebits = reader.read(width)
        if nodebits != 1:
            lengths.append(nodebits)
            continue
        nodebits = reader.read(width)
        if nodebits == 1:
            lengths.append(1)
        else:
            repeat = reader.read(width) + 3
            lengths.extend([nodebits] * repeat)
    lengths = lengths[:numcodes]

    histo = [0] * 33
    for length in lengths:
        if length > maxbits:
            raise ValueError("ungültige Codelänge")
        histo[length] += 1
    curstart = 0
    for codelen in range(32, 0, -1):
        nextstart = (curstart + histo[codelen]) >> 1
        if codelen != 1 and nextstart * 2 != curstart + histo[codelen]:
            raise ValueError("inkonsistenter Huffman-Baum")
        histo[codelen] = curstart
        curstart = nextstart

    lookup = [0] * (1 << maxbits)
    for code, length in enumerate(lengths):
        if length == 0:
            continue
        bits = histo[length]
        histo[length] += 1
        shift = maxbits - length
        entry = (code << 5) | length
        for slot in range(bits << shift, (bits + 1) << shift):
            lookup[slot] = entry
    return lookup


def _decode_one(reader: BitReader, lookup: list[int], maxbits: int) -> int:
    entry = lookup[reader.peek(maxbits)]
    reader.remove(entry & 0x1F)
    return entry >> 5


def header(path: str) -> dict | None:
    with open(path, "rb") as handle:
        data = handle.read(124)
    if len(data) < 124 or not data.startswith(MAGIC):
        return None
    be = lambda a, b: int.from_bytes(data[a:b], "big")  # noqa: E731
    return {
        "version": be(12, 16),
        "compressors": [data[16:20], data[20:24], data[24:28], data[28:32]],
        "logical": be(32, 40),
        "map": be(40, 48),
        "meta": be(48, 56),
        "hunk": be(56, 60),
        "unit": be(60, 64),
    }


_TABLE_CACHE: dict[tuple[str, int, int], tuple[dict, list[dict]]] = {}


def entries(path: str) -> tuple[dict, list[dict]]:
    """Return (header, hunk table) where each entry is {codec, length, offset}."""
    try:
        stat = os.stat(path)
        key = (os.path.abspath(path), int(stat.st_mtime), stat.st_size)
    except OSError:
        key = None
    if key is not None and key in _TABLE_CACHE:
        return _TABLE_CACHE[key]
    result = _read_entries(path)
    if key is not None:
        if len(_TABLE_CACHE) > 8:
            _TABLE_CACHE.clear()
        _TABLE_CACHE[key] = result
    return result


def _read_entries(path: str) -> tuple[dict, list[dict]]:
    info = header(path)
    if not info or info["version"] != 5:
        raise ValueError("kein CHD v5")
    hunkbytes = info["hunk"]
    unitbytes = info["unit"] or 1
    hunkcount = math.ceil(info["logical"] / hunkbytes) if hunkbytes else 0
    with open(path, "rb") as handle:
        handle.seek(info["map"])
        raw = handle.read(16)
        if len(raw) < 16:
            raise ValueError("Hunk-Tabelle fehlt")
        mapbytes = int.from_bytes(raw[0:4], "big")
        firstoffs = int.from_bytes(raw[4:10], "big")
        lengthbits, selfbits, parentbits = raw[12], raw[13], raw[14]
        table = handle.read(mapbytes)
    reader = BitReader(table)
    lookup = _import_tree_rle(reader, 16, 8)

    types: list[int] = []
    lastcomp = 0
    repeat = 0
    for _ in range(hunkcount):
        if repeat > 0:
            types.append(lastcomp)
            repeat -= 1
            continue
        value = _decode_one(reader, lookup, 8)
        if value == TYPE_RLE_SMALL:
            types.append(lastcomp)
            repeat = 2 + _decode_one(reader, lookup, 8)
        elif value == TYPE_RLE_LARGE:
            types.append(lastcomp)
            repeat = 2 + 16 + (_decode_one(reader, lookup, 8) << 4) + _decode_one(reader, lookup, 8)
        else:
            lastcomp = value
            types.append(value)

    result: list[dict] = []
    curoffset = firstoffs
    last_self = 0
    last_parent = 0
    by_offset: dict[int, int] = {}
    for hunknum, kind in enumerate(types):
        offset = curoffset
        length = 0
        if kind <= 3:
            length = reader.read(lengthbits)
            curoffset += length
            reader.read(16)
            by_offset[offset] = length
        elif kind == TYPE_NONE:
            length = hunkbytes
            curoffset += length
            reader.read(16)
            by_offset[offset] = length
        elif kind == TYPE_SELF:
            last_self = offset = reader.read(selfbits)
            length = by_offset.get(offset, 0)
        elif kind == TYPE_PARENT:
            offset = reader.read(parentbits)
            last_parent = offset
            length = 0
        elif kind == TYPE_SELF_1:
            last_self += 1
            offset = last_self
            length = by_offset.get(offset, 0)
        elif kind == TYPE_SELF_0:
            offset = last_self
            length = by_offset.get(offset, 0)
        elif kind == TYPE_PARENT_SELF:
            last_parent = offset = hunknum * hunkbytes // unitbytes
            length = 0
        elif kind == TYPE_PARENT_1:
            last_parent += hunkbytes // unitbytes
            offset = last_parent
            length = 0
        elif kind == TYPE_PARENT_0:
            offset = last_parent
            length = 0
        codec = info["compressors"][kind] if kind <= 3 else (b"none" if kind == TYPE_NONE else b"")
        result.append({"codec": codec, "length": length, "offset": offset, "kind": kind})
    return info, result
