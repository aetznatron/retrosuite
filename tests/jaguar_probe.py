#!/usr/bin/env python3
"""Machbarkeitstest: Jaguar-CD-CHDs dekodieren und nach Signaturen suchen."""
import ctypes
import os
import subprocess
import sys
import tempfile
import time
import zlib

sys.path.insert(0, "/home/aetznatron/build/retrosuite")
from retrosuite.core import chdmap  # noqa: E402

FFMPEG = "/home/aetznatron/.hermes/tools/ffmpeg-9.0.1-linux-x64/bin/ffmpeg"
lib = ctypes.CDLL("libzstd.so.1")
lib.ZSTD_decompress.restype = ctypes.c_size_t
lib.ZSTD_decompress.argtypes = [ctypes.c_char_p, ctypes.c_size_t, ctypes.c_char_p, ctypes.c_size_t]
lib.ZSTD_isError.restype = ctypes.c_uint


def zstd(data: bytes, size: int) -> bytes | None:
    out = ctypes.create_string_buffer(size)
    n = lib.ZSTD_decompress(out, size, data, len(data))
    if lib.ZSTD_isError(n):
        return None
    return out.raw[:n]


def inflate(data: bytes) -> bytes | None:
    for wbits in (-15, 15):
        try:
            return zlib.decompressobj(wbits).decompress(data)
        except zlib.error:
            continue
    return None


def decode_cd(blob: bytes, codec: bytes, frames: int) -> bytes | None:
    if len(blob) < 3:
        return None
    mask, complen = blob[0], int.from_bytes(blob[1:3], "big")
    base = None
    if codec == b"cdzs":
        base = zstd(blob[3 : 3 + complen], frames * 2352)
    elif codec == b"cdzl":
        base = inflate(blob[3 : 3 + complen])
    if base is None:
        return None
    return base[: frames * 2352]


def flac_batch(path: str, table: list[dict], handle):
    """Decode all FLAC hunks in one ffmpeg call; map back per hunk."""
    result: dict[int, bytes] = {}
    blobs = []
    indexes = []
    for index, entry in enumerate(table):
        if entry["codec"] == b"cdfl" and entry["length"]:
            handle.seek(entry["offset"])
            blobs.append(handle.read(entry["length"]))
            indexes.append(index)
    if not blobs:
        return result, 0, 0
    tmp = tempfile.NamedTemporaryFile(suffix=".flac", delete=False)
    tmp.write(b"".join(blobs))
    tmp.close()
    done = subprocess.run(
        [FFMPEG, "-v", "quiet", "-f", "flac", "-i", tmp.name, "-f", "s16le", "-"], capture_output=True
    )
    os.unlink(tmp.name)
    data = done.stdout
    per = len(data) // len(indexes) if indexes else 0
    for position, index in enumerate(indexes):
        result[index] = data[position * per : (position + 1) * per]
    return result, len(blobs), per


def main() -> int:
    path = sys.argv[1]
    info, table = chdmap.entries(path)
    frames = info["hunk"] // 2448
    started = time.time()
    handle = open(path, "rb")
    flac_map, flac_hunks, flac_per = flac_batch(path, table, handle)
    decoded = 0
    blob = bytearray()
    for index, entry in enumerate(table):
        data = None
        if entry["codec"] == b"cdzs" or entry["codec"] == b"cdzl":
            handle.seek(entry["offset"])
            data = decode_cd(handle.read(entry["length"]), entry["codec"], frames)
        elif entry["codec"] == b"cdfl":
            data = flac_map.get(index)
        if data:
            blob += data
            decoded += 1
    print(
        f"{os.path.basename(path)}: {len(table)} Hunks, {decoded} dekodiert, "
        f"{len(blob) / 2**20:.1f} MB, {time.time() - started:.1f} s "
        f"(FLAC: {flac_hunks} Hunks, {flac_per} B/Hunk)"
    )
    for marker in (b"ATARI", b"JAGUAR", b"JAGCD", b"Boot", b"CD-ROM", b"ST\\", b"BIGP"):
        hits = []
        start = 0
        while len(hits) < 3:
            position = blob.find(marker, start)
            if position < 0:
                break
            hits.append(position)
            start = position + 1
        if hits:
            print(f"   {marker.decode('latin-1')!r}: {hits}")
    print("   erste 64 Byte:", bytes(blob[:64]).hex())
    text = bytes(blob[:4096])
    printable = "".join(chr(b) if 32 <= b < 127 else "." for b in text)
    print("   Text:", printable[:160])
    return 0


if __name__ == "__main__":
    sys.exit(main())
