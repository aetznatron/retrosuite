"""CSO/ZSO lesen — Kopfdaten, Blockindex und 2048-Byte-Sektoren für die Erkennung.

Format (klein endian, siehe ``README_CSO.md``/``README_ZSO.md`` von maxcso):

    char[4]  magic            "CISO" (Deflate) oder "ZISO" (LZ4)
    uint32   header_size      meist 0x18
    uint64   uncompressed     Größe der ursprünglichen ISO
    uint32   block_size       meist 2048
    uint8    version          0/1 (cso1) oder 2 (cso2 mit Methodenbyte)
    uint8    index_shift      Indexwerte links um so viele Bit verschieben
    uint8[2] unused

Danach ``ceil(uncompressed / block_size) + 1`` Indexwerte (uint32). Das höchste
Bit heißt „unkomprimiert" (bei cso2: „LZ4 statt Deflate").
"""
from __future__ import annotations

import struct
import zlib

MAGIC = b"CISO"
MAGIC_ZSO = b"ZISO"
HEADER = 24
SECTOR = 2048
UNCOMPRESSED_BIT = 0x80000000
OFFSET_MASK = 0x7FFFFFFF


def is_cso(path: str) -> bool:
    try:
        with open(path, "rb") as handle:
            return handle.read(4) in (MAGIC, MAGIC_ZSO)
    except OSError:
        return False


def _lz4_block(src: bytes, size: int) -> bytes:
    """Einen LZ4-Rohblock entpacken (kein Frame, keine Prüfsummen)."""
    out = bytearray()
    index = 0
    length = len(src)
    while index < length:
        token = src[index]
        index += 1
        literals = token >> 4
        if literals == 15:
            while True:
                extra = src[index]
                index += 1
                literals += extra
                if extra != 255:
                    break
        out += src[index : index + literals]
        index += literals
        if index >= length:
            break
        offset = src[index] | (src[index + 1] << 8)
        index += 2
        match = token & 0x0F
        if match == 15:
            while True:
                extra = src[index]
                index += 1
                match += extra
                if extra != 255:
                    break
        match += 4
        start = len(out) - offset
        if start < 0 or offset == 0:
            raise ValueError("LZ4-Block beschädigt (Abstand hinter dem Anfang)")
        if match <= offset:
            out += out[start : start + match]
        else:  # überlappende Kopie
            for step in range(match):
                out.append(out[start + step])
    return bytes(out[:size])


class Cso:
    """Lesender Zugriff auf eine CSO-/ZSO-Datei."""

    def __init__(self, path: str):
        self.path = path
        with open(path, "rb") as handle:
            head = handle.read(HEADER)
            if len(head) < HEADER:
                raise ValueError("CSO-Kopf zu kurz")
            magic, header_size, total, block_size, version, index_shift, _unused = struct.unpack(
                "<4sIQIBBH", head
            )
            if magic not in (MAGIC, MAGIC_ZSO):
                raise ValueError(f"kein CSO/ZSO: {magic!r}")
            self.magic = magic
            self.header_size = header_size or HEADER
            self.total = total
            self.block_size = block_size or SECTOR
            self.version = version
            self.index_shift = index_shift
            self.blocks = (total + self.block_size - 1) // self.block_size
            handle.seek(self.header_size)
            raw = handle.read((self.blocks + 1) * 4)
            if len(raw) < (self.blocks + 1) * 4:
                raise ValueError("CSO-Index unvollständig")
            self.index = list(struct.unpack(f"<{self.blocks + 1}I", raw))
        self._last: tuple[int, bytes] | None = None

    def info(self) -> dict:
        return {
            "magic": self.magic.decode("ascii", "replace"),
            "total": self.total,
            "block_size": self.block_size,
            "version": self.version,
            "blocks": self.blocks,
        }

    def block(self, number: int) -> bytes:
        if self._last is not None and self._last[0] == number:
            return self._last[1]
        if number < 0 or number >= self.blocks:
            raise IndexError(f"Block {number} außerhalb von 0..{self.blocks - 1}")
        start_entry = self.index[number]
        end_entry = self.index[number + 1]
        start = (start_entry & OFFSET_MASK) << self.index_shift
        end = (end_entry & OFFSET_MASK) << self.index_shift
        plain = bool(start_entry & UNCOMPRESSED_BIT)
        with open(self.path, "rb") as handle:
            handle.seek(start)
            data = handle.read(max(end - start, 0))
        if plain and self.version != 2:
            payload = data
        elif self.version == 2:
            method = data[0] if data else 0
            payload = data[1:]
            if method == 2:
                payload = _lz4_block(payload, self.block_size)
            elif method == 0:
                payload = zlib.decompressobj(-15).decompress(payload, self.block_size)
        elif self.magic == MAGIC_ZSO:
            payload = _lz4_block(data, self.block_size)
        else:
            payload = zlib.decompressobj(-15).decompress(data, self.block_size)
        self._last = (number, payload)
        return payload

    def read_offset(self, offset: int, size: int) -> bytes:
        out = bytearray()
        position = offset
        while len(out) < size and position < self.total:
            number, inner = divmod(position, self.block_size)
            data = self.block(number)
            take = min(len(data) - inner, size - len(out), self.total - position)
            if take <= 0:
                break
            out += data[inner : inner + take]
            position += take
        return bytes(out)

    def read(self, lba: int, count: int) -> bytes:
        """Wie die anderen Reader: ``count`` Sektoren à 2048 Byte ab ``lba``."""
        return self.read_offset(lba * SECTOR, count * SECTOR)


def make_reader(path: str) -> Cso:
    return Cso(path)


def header_of(path: str) -> dict | None:
    try:
        return Cso(path).info()
    except (OSError, ValueError, struct.error):
        return None
