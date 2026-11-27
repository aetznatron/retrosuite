"""Sektorweises Lesen aus CHD-Dateien, ohne das Image zu entpacken.

Ein CHD v5 speichert Daten in Hunks; die Hunk-Tabelle (``chdmap``) nennt
Offset, Länge und Codec jedes Hunks. Damit springen wir direkt zu den Hunks,
die wir brauchen, und können Hunks überspringen, deren Codec wir nicht
dekodieren (FLAC) — die Reihenfolge bleibt trotzdem korrekt.

CD-Container (Einheit 2448 = 2352 Datensektor + 96 Subcode) laut MAME
(chdcodec.cpp, chd_cd_compressor):

    Hunk = [ECC-Maske 1 B][Länge Basis 2 B][Basis-Stream][Subcode-Stream]
    Basis  = frames * 2352 Byte (cdlz = LZMA raw, cdzl = Deflate)
    Subcode = frames * 96 Byte (immer Deflate)

DVD-Container (Einheit 2048) speichern je Hunk einen Strom (lzma/zlib/huff/
flac), der genau ``hunkbytes`` Byte ergibt.
"""
from __future__ import annotations

import lzma
import zlib

from . import chdmap
from ..i18n import trf

MAGIC = b"MComprHD"
FRAME = 2448  # 2352 Daten + 96 Subcode
SECTOR = 2352
LZMA_FILTERS = [{"id": lzma.FILTER_LZMA1, "dict_size": 1 << 24, "lc": 3, "lp": 0, "pb": 2}]


class ChdReadError(Exception):
    pass


def header(path: str) -> dict | None:
    return chdmap.header(path)


def metadata_end(path: str, meta_offset: int) -> int:
    """Return the first byte after the metadata chain."""
    end = 0
    offset = meta_offset
    seen = 0
    with open(path, "rb") as handle:
        while offset and seen < 64:
            handle.seek(offset)
            entry = handle.read(16)
            if len(entry) < 16:
                break
            length = int.from_bytes(entry[5:8], "big")
            end = max(end, offset + 16 + length)
            offset = int.from_bytes(entry[12:16], "big")
            seen += 1
    return end


def _inflate(blob: bytes) -> tuple[bytes | None, int]:
    for wbits in (-15, 15):
        try:
            handle = zlib.decompressobj(wbits)
            out = handle.decompress(blob)
            return out, len(blob) - len(handle.unused_data)
        except zlib.error:
            continue
    return None, 0


def _lzma(blob: bytes, dict_size: int = 1 << 24) -> bytes | None:
    filters = [{"id": lzma.FILTER_LZMA1, "dict_size": dict_size, "lc": 3, "lp": 0, "pb": 2}]
    try:
        return lzma.LZMADecompressor(format=lzma.FORMAT_RAW, filters=filters).decompress(blob)
    except lzma.LZMAError:
        return None


def _decode_cd(blob: bytes, codec: bytes, frames: int) -> bytes | None:
    """Decode a CD hunk; return frames * 2352 bytes or None when unsupported."""
    if len(blob) < 3:
        return None
    mask, complen = blob[0], int.from_bytes(blob[1:3], "big")
    base_stream = blob[3 : 3 + complen]
    if codec == b"cdzl":
        base, _used = _inflate(base_stream)
    else:  # cdlz
        base = _lzma(base_stream)
    if base is None or len(base) < frames * SECTOR:
        return None
    data = bytearray(base[: frames * SECTOR])
    sync = b"\x00" + b"\xff" * 10 + b"\x00"
    for frame in range(frames):
        if mask & (1 << frame):
            data[frame * SECTOR : frame * SECTOR + 12] = sync
    return bytes(data)


def _decode_block(blob: bytes, codec: bytes, size: int) -> bytes | None:
    if codec == b"zlib":
        out, _used = _inflate(blob)
    elif codec == b"lzma":
        out = _lzma(blob, max(4096, size))
    else:
        return None
    if out is None or len(out) < size:
        return None
    return out[:size]


class Reader:
    """Random access to the logical data of a CHD (CD or DVD container)."""

    def __init__(self, path: str):
        self.path = path
        self.info, self.table = chdmap.entries(path)
        self.hunkbytes = self.info["hunk"]
        self.unit = self.info["unit"]
        self.frames = self.hunkbytes // FRAME if self.unit == FRAME else 0
        if self.unit not in (FRAME, 2048):
            raise ChdReadError(f"Einheit {self.unit} wird nicht unterstützt")
        self._handle = open(path, "rb")
        self._cache: dict[int, bytes | None] = {}
        self._layout: tuple[int, int] | None = None

    def close(self) -> None:
        self._handle.close()

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.close()

    def hunk(self, index: int) -> bytes | None:
        """Decoded payload of one hunk (2352*frames for CD, hunkbytes for DVD)."""
        if index in self._cache:
            return self._cache[index]
        data = None
        if 0 <= index < len(self.table):
            entry = self.table[index]
            codec, length = entry["codec"], entry["length"]
            if codec and length:
                self._handle.seek(entry["offset"])
                blob = self._handle.read(length)
                if self.unit == FRAME:
                    data = _decode_cd(blob, codec, self.frames)
                else:
                    data = _decode_block(blob, codec, self.hunkbytes)
        self._cache[index] = data
        return data

    def frame(self, index: int) -> bytes | None:
        if self.unit != FRAME:
            return None
        data = self.hunk(index // self.frames) if self.frames else None
        if data is None:
            return None
        return data[(index % self.frames) * SECTOR : (index % self.frames + 1) * SECTOR]

    def layout(self, max_frames: int = 300, max_hunks: int = 256) -> tuple[int, int]:
        """(payload offset, delta) of the ISO9660 data.

        Raw images keep sync/header/ECC (payload at 16 for MODE1, 24 for
        MODE2/Form1); images built from MODE1/2048 tracks store the user data
        at the frame start. ``delta`` is the pregap before LBA 0 — which also
        covers discs whose first track is audio: those hunks are skipped
        without being decoded, so the search stays cheap.
        """
        if self._layout is not None:
            return self._layout
        self._layout = (16, 0)
        if self.unit != FRAME or not self.frames:
            self._layout = (0, 0)
            return self._layout
        # Discs with audio before the data track: the metadata names the start.
        try:
            track_start, _type, _count = _data_track_start(self.path)
        except (OSError, ValueError):
            track_start = -1
        candidates = []
        if track_start > 0:
            candidates.append(track_start)
        candidates.append(0)
        for base in candidates:
            for index in range(base, base + 80):
                sector = self.frame(index)
                if sector is None:
                    continue
                for offset in (0, 16, 24):
                    if sector[offset] == 1 and sector[offset + 1 : offset + 6] == b"CD001":
                        self._layout = (offset, index - 16)
                        return self._layout
        if track_start > 0:
            self._layout = (16, track_start)
        return self._layout

    def sectors(self, lba: int, count: int) -> bytes:
        """Return ``count`` logical 2048-byte sectors starting at ``lba``."""
        offset, delta = self.layout()
        start = lba + delta
        out = bytearray()
        if self.unit == FRAME:
            for index in range(start, start + count):
                sector = self.frame(index)
                if sector is None or (offset != 0 and sector[15] == 0):
                    out += b"\x00" * 2048
                else:
                    out += sector[offset : offset + 2048]
        else:
            first = start * 2048 // self.hunkbytes
            last = ((start + count) * 2048 - 1) // self.hunkbytes
            for hunk_index in range(first, last + 1):
                out += self.hunk(hunk_index) or b"\x00" * self.hunkbytes
            begin = start * 2048 - first * self.hunkbytes
            out = out[begin : begin + count * 2048]
        return bytes(out)

    def frames_iter(self):
        """Yield every 2352-byte sector of a CD container in order."""
        total = (self.info["logical"] + FRAME - 1) // FRAME
        produced = 0
        for hunk_index in range(len(self.table)):
            if produced >= total:
                break
            data = self.hunk(hunk_index)
            for frame in range(self.frames):
                if produced >= total:
                    break
                if data is None:
                    yield b"\x00" * SECTOR
                else:
                    yield data[frame * SECTOR : (frame + 1) * SECTOR]
                produced += 1


def _reader(path: str) -> Reader:
    reader = Reader(path)
    if reader.unit != FRAME:
        reader.close()
        raise ChdReadError("kein CD-CHD")
    return reader


def read_sectors(path: str, count: int = 32) -> bytes:
    """Return the first ``count`` sectors (2352 byte raw) of a CD CHD."""
    out = bytearray()
    with _reader(path) as reader:
        for sector in reader.frames_iter():
            out += sector
            if len(out) >= count * SECTOR:
                break
    return bytes(out[: count * SECTOR])


def iter_frames(path: str):
    with _reader(path) as reader:
        yield from reader.frames_iter()


def iso_layout(path: str, max_frames: int = 300) -> tuple[int, int]:
    with _reader(path) as reader:
        return reader.layout(max_frames)


def read_iso_range(path: str, lba: int, count: int) -> bytes:
    """Read ``count`` logical 2048-byte sectors starting at ``lba``."""
    with Reader(path) as reader:
        return reader.sectors(lba, count)


def _field(pvd: bytes, offset: int, length: int) -> str:
    return pvd[offset : offset + length].decode("latin-1").strip(" \x00")


def probe(path: str, count: int = 34) -> dict | None:
    """Read boot area and primary volume descriptor; return what identifies a disc."""
    try:
        blob = read_sectors(path, count)
    except (ChdReadError, OSError, ValueError):
        return None
    result: dict = {}
    for name, marker in (
        ("dreamcast", b"SEGA SEGAKATANA"),
        ("saturn", b"SEGA SEGASATURN"),
        ("megacd", b"SEGADISCSYSTEM"),
        ("sega", b"SEGA SEGA"),
        ("ps1", b"PLAYSTATION"),
        ("neo", b"NEOGEO"),
        ("cdi", b"CD-I"),
    ):
        index = blob.find(marker)
        if index >= 0:
            result.setdefault("markers", []).append(name)
            result.setdefault("marker_offset", index)
    # 3DO nicht über das Wort im Bootbereich (trifft Amiga-Textseiten), sondern
    # über den OperaFS-Volumenkopf im Sektor 0
    from .detect import operafs_volume

    if operafs_volume(blob):
        result.setdefault("markers", []).append("3do")
    index = blob.find(b"CD001")
    if index > 0:
        pvd = blob[index - 1 : index - 1 + 2048]
        result["system_id"] = _field(pvd, 8, 32)
        result["volume_id"] = _field(pvd, 40, 32)
        result["application"] = _field(pvd, 574, 128)
    return result or None


def write_iso(path: str, out_path: str, progress=None, log=None) -> int:
    """Convert a CD CHD with a single data track into an ISO9660 image."""
    written = 0
    audio = 0
    form2 = 0
    with _reader(path) as reader:
        offset, delta = reader.layout()
        total = (reader.info["logical"] + FRAME - 1) // FRAME
        buffer = bytearray()
        with open(out_path, "wb") as out:

            def emit(block: bytes) -> None:
                buffer.extend(block)
                if len(buffer) >= 8 * 1024 * 1024:
                    out.write(bytes(buffer))
                    buffer.clear()

            for number, sector in enumerate(reader.frames_iter(), start=1):
                if number - 1 < delta:  # pregap before LBA 0
                    continue
                if offset == 0:
                    emit(sector[0:2048])
                    written += 1
                elif sector[15] == 1:
                    emit(sector[16 : 16 + 2048])
                    written += 1
                elif sector[15] == 2:
                    if sector[18] & 0x20:
                        # Form2 carries 2324 bytes; ISO needs 2048 per sector,
                        # so keep the LBA mapping with a zero block.
                        form2 += 1
                        emit(b"\x00" * 2048)
                    else:
                        emit(sector[24 : 24 + 2048])
                    written += 1
                else:
                    audio += 1
                    emit(b"\x00" * 2048)
                    written += 1
                if progress and number % 512 == 0 and total:
                    progress(min(0.99, number / total))
            if buffer:
                out.write(bytes(buffer))
    if log and (audio or form2):
        log(trf("  {audio} Audio-Sektoren und {form2} Form2-Sektoren übersprungen", audio=audio, form2=form2))
    if written == 0:
        raise ChdReadError("keine Datensektoren gefunden")
    if progress:
        progress(1.0)
    return written


def track_table(path: str) -> list[dict]:
    """Parse the CHT2 metadata into [{type, frames, pregap}, ...]."""
    info = header(path)
    if not info or info["version"] != 5:
        return []
    tracks: list[dict] = []
    with open(path, "rb") as handle:
        offset = info["meta"]
        seen = 0
        while offset and seen < 64:
            handle.seek(offset)
            entry = handle.read(16)
            if len(entry) < 16:
                break
            length = int.from_bytes(entry[5:8], "big")
            if entry[:4] == b"CHT2":
                handle.seek(offset + 16)
                text = handle.read(length).decode("latin-1", "replace")
                fields = dict(
                    part.split(":", 1) for part in text.split() if ":" in part
                )
                try:
                    tracks.append(
                        {
                            "type": fields.get("TYPE", ""),
                            "frames": int(fields.get("FRAMES", "0") or 0),
                            "pregap": int(fields.get("PREGAP", "0") or 0),
                        }
                    )
                except ValueError:
                    pass
            offset = int.from_bytes(entry[12:16], "big")
            seen += 1
    return tracks


def _data_track_start(path: str) -> tuple[int, str, int]:
    tracks = track_table(path)
    frame = 0
    for track in tracks:
        if track["type"].startswith("MODE"):
            return frame + track["pregap"], track["type"], len(tracks)
        frame += track["frames"] + track["pregap"]
    return -1, "", len(tracks)


def data_track_start(path: str) -> tuple[int, str, int]:
    """(start frame of the first data track, its type, number of tracks)."""
    return _data_track_start(path)


def platform(info: dict | None) -> str | None:
    """Map a probe result to a platform id (None when not conclusive)."""
    if not info:
        return None
    markers = info.get("markers") or []
    system = (info.get("system_id") or "").upper()
    volume = (info.get("volume_id") or "").upper()
    if "dreamcast" in markers or "SEGA SEGAKATANA" in system:
        return "dreamcast"
    if "saturn" in markers or "SEGA SEGASATURN" in system or system.startswith("SEGA SATURN"):
        return "saturn"
    if "megacd" in markers or "MEGA_CD" in system or "MEGA CD" in system or "MEGA-CD" in system:
        return "segacd"
    if "SEGA_CD" in system or system.startswith("SEGA CD") or "CDROM.TRK" in system:
        return "segacd"
    if system.startswith("SEGA TP"):
        return "saturn"
    if "3do" in markers or "3DO" in system or "3DO" in volume:
        return "3do"
    if "cdi" in markers or "CD-I" in system or "CDI" in volume or "CD-RTOS" in system:
        return "cdi"
    if "neo" in markers or "NEOGEO" in system or "NEO GEO" in system:
        return "neogeocd"
    if "ps1" in markers:
        return "ps1"
    if "PLAYSTATION" in system:
        if "PSP" in system:
            return "psp"
        return "ps1"  # PS2 discs carry the same id; SYSTEM.CNF decides
    return None