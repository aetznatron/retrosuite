"""Prüfsummen für Ergebnisse: SHA-1, MD5, CRC32, SHA-256.

Die Prüfsumme entsteht nur, wenn sie im Ziel angefordert wurde (Option
„Prüfsumme"). Geschrieben wird eine Beidatei neben dem Ergebnis, im selben
Format wie ``sha1sum`` & Co. — also auch von anderen Werkzeugen prüfbar::

    <hex>  <dateiname>
"""

from __future__ import annotations

import hashlib
import os
import zlib

ALGORITHMS = ("keine", "SHA-1", "MD5", "CRC32", "SHA-256")

# Endung der Beidatei je Verfahren
SUFFIXES = {
    "SHA-1": ".sha1",
    "MD5": ".md5",
    "CRC32": ".crc32",
    "SHA-256": ".sha256",
}

CHUNK = 8 * 1024 * 1024


def suffix(algorithm: str) -> str:
    return SUFFIXES.get(algorithm, "")


def sidecar_path(output: str, algorithm: str) -> str:
    """Pfad der Beidatei, z. B. ``Spiel.chd.sha256``."""
    return output + suffix(algorithm)


def digest_file(path: str, algorithm: str, progress=None) -> str:
    """Prüfsumme einer Datei; leer, wenn das Verfahren unbekannt oder die Datei nicht lesbar ist."""
    if algorithm not in SUFFIXES:
        return ""
    if algorithm == "CRC32":
        value = 0
        try:
            with open(path, "rb") as handle:
                done = 0
                total = os.path.getsize(path) or 1
                while True:
                    block = handle.read(CHUNK)
                    if not block:
                        break
                    value = zlib.crc32(block, value)
                    done += len(block)
                    if progress:
                        progress(min(0.99, done / total))
        except OSError:
            return ""
        if progress:
            progress(1.0)
        return f"{value & 0xFFFFFFFF:08x}"
    name = {"SHA-1": "sha1", "MD5": "md5", "SHA-256": "sha256"}[algorithm]
    digest = hashlib.new(name)
    try:
        with open(path, "rb") as handle:
            done = 0
            total = os.path.getsize(path) or 1
            while True:
                block = handle.read(CHUNK)
                if not block:
                    break
                digest.update(block)
                done += len(block)
                if progress:
                    progress(min(0.99, done / total))
    except OSError:
        return ""
    if progress:
        progress(1.0)
    return digest.hexdigest()


def tree_digest(folder: str, algorithm: str) -> str:
    """Prüfsumme über einen Ordner: sortierte Pfade, Größen und Datei-Prüfsummen."""
    if algorithm not in SUFFIXES:
        return ""
    lines: list[str] = []
    for root, dirs, files in os.walk(folder):
        dirs.sort()
        for name in sorted(files):
            path = os.path.join(root, name)
            rel = os.path.relpath(path, folder).replace(os.sep, "/")
            try:
                size = os.path.getsize(path)
            except OSError:
                continue
            lines.append(f"{rel}\t{size}\t{digest_file(path, algorithm)}")
    blob = ("\n".join(lines) + "\n").encode()
    if algorithm == "CRC32":
        return f"{zlib.crc32(blob) & 0xFFFFFFFF:08x}"
    name = {"SHA-1": "sha1", "MD5": "md5", "SHA-256": "sha256"}[algorithm]
    return hashlib.new(name, blob).hexdigest()


def scheme_name(algorithm: str) -> str:
    """Kurzname für Dateinamen (sha256, md5, crc32, sha1)."""
    return {"SHA-1": "sha1", "MD5": "md5", "CRC32": "crc32", "SHA-256": "sha256"}.get(algorithm, "pruefsumme")


def report_path(source: str, algorithm: str) -> str:
    """Ablageort des Textdokuments im Cache."""
    base = os.environ.get("RETROSUITE_CACHE") or os.path.join(
        os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache"), "retrosuite"
    )
    stem = os.path.splitext(os.path.basename(source.rstrip("/")))[0] or "datei"
    safe = "".join(ch if ch.isalnum() or ch in " .-_()[]" else "_" for ch in stem).strip() or "datei"
    return os.path.join(base, "pruefsummen", f"{safe} - {scheme_name(algorithm)}.txt")


def report_lines(entries, algorithm: str) -> list[str]:
    """Textzeilen einer Prüfsummen-Ausgabe (``entries``: (Pfad, Größe, Wert))."""
    lines = [f"Prüfsumme {algorithm}", ""]
    for path, size, digest in entries:
        lines.append(f"{digest}  {os.path.basename(path.rstrip('/'))}")
        lines.append(f"    {size} Bytes · {path}")
    return lines


def write_report(entries, algorithm: str, source: str) -> str:
    """Textdokument schreiben; gibt den Pfad zurück."""
    target = report_path(source, algorithm)
    os.makedirs(os.path.dirname(target), exist_ok=True)
    with open(target, "w", encoding="utf-8") as handle:
        handle.write("\n".join(report_lines(entries, algorithm)) + "\n")
    return target


def write_sidecar(output: str, algorithm: str, progress=None) -> tuple[str, str]:
    """Beidatei schreiben; gibt (Pfad, Prüfsumme) zurück (leer bei Fehlern)."""
    if not output or not os.path.exists(output):
        return "", ""
    if os.path.isdir(output):
        digest = tree_digest(output, algorithm)
        target = os.path.join(output, "pruefsummen" + suffix(algorithm))
    else:
        digest = digest_file(output, algorithm, progress=progress)
        target = sidecar_path(output, algorithm)
    if not digest:
        return "", ""
    name = os.path.basename(output.rstrip("/")) or output
    try:
        folder = os.path.dirname(target)
        if folder:
            os.makedirs(folder, exist_ok=True)
        with open(target, "w", encoding="utf-8") as handle:
            handle.write(f"{digest}  {name}\n")
    except OSError:
        return "", ""
    return target, digest
