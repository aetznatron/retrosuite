"""Jaguar-CD-Erkennung für Images ohne deklarierten Datentrack.

Solche CHDs enthalten nur Audio-Spuren; die Daten liegen als CD-FLAC bzw.
CD-Zstandard in den Hunks. Wir dekodieren begrenzt (Standard: 16 MB) und
suchen nach den Jaguar-Kennungen ``ATARI`` und ``BIGP`` (Dateisystem-Tag).
"""
from __future__ import annotations

import ctypes
import ctypes.util
import glob
import json
import os
import shutil
import subprocess
import tempfile
import zlib

from . import chdmap

MARKERS = (b"ATARI", b"BIGP")
LIMIT = 16 * 1024 * 1024
CACHE_VERSION = 1

_cache: dict[str, dict | None] = {}
_loaded = False


def _cache_path() -> str:
    base = os.environ.get("RETROSUITE_CACHE") or os.path.join(
        os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache"), "retrosuite"
    )
    return os.path.join(base, "jaguar.json")


def _load_cache() -> None:
    global _loaded
    if _loaded:
        return
    _loaded = True
    try:
        with open(_cache_path(), encoding="utf-8") as handle:
            data = json.load(handle)
        if isinstance(data, dict):
            _cache.update(data)
    except (OSError, ValueError):
        pass


def _save_cache() -> None:
    path = _cache_path()
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = f"{path}.{os.getpid()}"
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(_cache, handle)
        os.replace(tmp, path)
    except OSError:
        pass


def _zstd() -> ctypes.CDLL | None:
    name = ctypes.util.find_library("zstd") or "libzstd.so.1"
    try:
        lib = ctypes.CDLL(name)
    except OSError:
        return None
    lib.ZSTD_decompress.restype = ctypes.c_size_t
    lib.ZSTD_decompress.argtypes = [ctypes.c_char_p, ctypes.c_size_t, ctypes.c_char_p, ctypes.c_size_t]
    lib.ZSTD_isError.restype = ctypes.c_uint
    lib.ZSTD_isError.argtypes = [ctypes.c_size_t]
    return lib


def _find_ffmpeg() -> str | None:
    found = shutil.which("ffmpeg")
    if found:
        return found
    for pattern in ("~/.hermes/tools/ffmpeg*/bin/ffmpeg", "~/.local/bin/ffmpeg"):
        for candidate in glob.glob(os.path.expanduser(pattern)):
            if os.access(candidate, os.X_OK):
                return candidate
    return None


def _inflate(blob: bytes) -> bytes | None:
    for wbits in (-15, 15):
        try:
            return zlib.decompressobj(wbits).decompress(blob)
        except zlib.error:
            continue
    return None


def _decode_cd(blob: bytes, codec: bytes, frames: int, lib) -> bytes | None:
    if len(blob) < 3:
        return None
    complen = int.from_bytes(blob[1:3], "big")
    stream = blob[3 : 3 + complen]
    size = frames * 2352
    if codec == b"cdzs":
        if lib is None:
            return None
        out = ctypes.create_string_buffer(size)
        length = lib.ZSTD_decompress(out, size, stream, len(stream))
        if lib.ZSTD_isError(length):
            return None
        return out.raw[:size]
    if codec == b"cdzl":
        data = _inflate(stream)
        return data[:size] if data else None
    return None


def _flac_batch(handle, entries: list[tuple[int, dict]], ffmpeg: str | None) -> dict[int, bytes]:
    """Decode one block of FLAC hunks in a single ffmpeg run."""
    result: dict[int, bytes] = {}
    if not ffmpeg or not entries:
        return result
    blobs: list[bytes] = []
    for _index, entry in entries:
        handle.seek(entry["offset"])
        blobs.append(handle.read(entry["length"]))
    handle_tmp = tempfile.NamedTemporaryFile(suffix=".flac", delete=False)
    handle_tmp.write(b"".join(blobs))
    handle_tmp.close()
    try:
        done = subprocess.run(
            [ffmpeg, "-v", "quiet", "-f", "flac", "-i", handle_tmp.name, "-f", "s16le", "-"],
            capture_output=True,
            timeout=300,
        )
        data = done.stdout
    except (OSError, subprocess.SubprocessError):
        data = b""
    finally:
        try:
            os.unlink(handle_tmp.name)
        except OSError:
            pass
    if not data:
        return result
    per = len(data) // len(entries)
    for position, (index, _entry) in enumerate(entries):
        result[index] = data[position * per : (position + 1) * per]
    return result


def probe_file(path: str, limit: int = LIMIT) -> dict | None:
    """Marker in einer gewöhnlichen BIN-Datei suchen (Jaguar-CUE/BIN).

    Eine Jaguar-CD hat nur AUDIO-Spuren; die Spieldaten liegen in deren Frames.
    Bei einem CUE/BIN-Set reicht es, die Datei zu durchsuchen — es muss nichts
    dekodiert werden, weil sie schon entpackt ist.
    """
    found: dict = {"markers": [], "bytes": 0, "swapped": False}
    blob = bytearray()
    swapped_hit = False
    try:
        with open(path, "rb") as handle:
            while len(blob) < limit:
                block = handle.read(4 * 1024 * 1024)
                if not block:
                    break
                blob += block
                if any(marker in blob for marker in MARKERS):
                    break
                # Jaguar-CD-Dumps liegen oft 16-Bit-getauscht vor (LSB first):
                # dann steht ATARI erst nach dem Tausch der Bytepaare da.
                if any(marker in _swap_pairs(blob) for marker in MARKERS):
                    swapped_hit = True
                    break
    except OSError:
        return None
    found["bytes"] = len(blob)
    found["swapped"] = swapped_hit
    source = _swap_pairs(blob) if swapped_hit else blob
    for marker in MARKERS:
        position = source.find(marker)
        if position >= 0:
            found["markers"].append(marker.decode("ascii"))
            found.setdefault("offsets", {})[marker.decode("ascii")] = position
    return found if found["markers"] else None


def _swap_pairs(blob: bytearray) -> bytearray:
    """Bytepaare tauschen (16-Bit-Wortreihenfolge eines Audio-Dumps)."""
    out = bytearray(blob)
    out[0::2], out[1::2] = blob[1::2], blob[0::2]
    return out


def probe(path: str, limit: int = LIMIT) -> dict | None:
    """Decode up to ``limit`` bytes and look for Jaguar markers."""
    _load_cache()
    try:
        stat = os.stat(path)
        key = f"v{CACHE_VERSION}|{os.path.abspath(path)}|{int(stat.st_mtime)}|{stat.st_size}"
    except OSError:
        return None
    if key in _cache:
        return _cache[key]
    result = _probe(path, limit)
    _cache[key] = result
    _save_cache()
    return result


def _probe(path: str, limit: int) -> dict | None:
    try:
        info, table = chdmap.entries(path)
    except (OSError, ValueError):
        return None
    frames = info["hunk"] // 2448
    if frames <= 0:
        return None
    lib = _zstd()
    ffmpeg = _find_ffmpeg()
    found: dict = {"markers": [], "bytes": 0}
    blob = bytearray()
    chunk = 1500
    with open(path, "rb") as handle:
        for start in range(0, len(table), chunk):
            window = list(enumerate(table[start : start + chunk], start=start))
            flac = _flac_batch(
                handle, [(index, entry) for index, entry in window if entry["codec"] == b"cdfl" and entry["length"]], ffmpeg
            )
            for index, entry in window:
                if len(blob) >= limit:
                    break
                data = None
                if entry["codec"] in (b"cdzs", b"cdzl"):
                    handle.seek(entry["offset"])
                    data = _decode_cd(handle.read(entry["length"]), entry["codec"], frames, lib)
                elif entry["codec"] == b"cdfl":
                    data = flac.get(index)
                if data:
                    blob += data
            if len(blob) >= limit or any(marker in blob for marker in MARKERS):
                break
    found["bytes"] = len(blob)
    for marker in MARKERS:
        position = blob.find(marker)
        if position >= 0:
            found["markers"].append(marker.decode("ascii"))
            found.setdefault("offsets", {})[marker.decode("ascii")] = position
    return found if found["markers"] else None
