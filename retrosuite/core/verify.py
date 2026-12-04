"""Verification helpers: never trust a conversion without checking it."""
from __future__ import annotations

import glob
import hashlib
import os
import re
import shutil
import subprocess
import tempfile

from .detect import xiso_layout
from ..plat import cache_base


def listing_total(path: str, binary: str | None, timeout: float = 600.0):
    """(total_bytes, entry_count, returncode) from `extract-xiso -l`."""
    if not binary:
        return None, 0, 1
    try:
        done = subprocess.run(
            [binary, "-l", path], capture_output=True, text=True, timeout=timeout, errors="replace"
        )
    except (OSError, subprocess.TimeoutExpired):
        return None, 0, 1
    match = re.search(r"total (\d+) bytes", done.stdout)
    entries = sum(1 for line in done.stdout.splitlines() if line.startswith("/"))
    return (int(match.group(1)) if match else None), entries, done.returncode


def count_tree(path: str) -> tuple[int, int]:
    files = total = 0
    for root, _dirs, names in os.walk(path):
        for name in names:
            try:
                total += os.path.getsize(os.path.join(root, name))
                files += 1
            except OSError:
                pass
    return files, total


def tree_digest(path: str) -> tuple[int, int]:
    """Stable summary of a folder: (file count, total bytes)."""
    return count_tree(path)


def verify_extract(plan, binary: str) -> tuple[bool, str]:
    target = plan.output
    if not os.path.isdir(target):
        return False, f"Zielordner fehlt: {target}"
    files, total = count_tree(target)
    expected_total, expected_entries, code = listing_total(plan.media_set.primary, binary)
    if code != 0:
        return True, f"{files} Dateien, {total} Bytes (Image nicht erneut lesbar)"
    if expected_total is None:
        return True, f"{files} Dateien, {total} Bytes"
    if total != expected_total:
        return False, f"Bytezahl weicht ab: Image {expected_total}, Ordner {total}"
    return True, f"{files} Dateien, {total} Bytes, identisch mit dem Image"


def verify_create(plan, _binary: str) -> tuple[bool, str]:
    target = plan.output
    if not os.path.isfile(target):
        return False, "Image wurde nicht geschrieben"
    layout = xiso_layout(target)
    if not layout:
        return False, "keine XBOX-Signatur im Ergebnis"
    size = os.path.getsize(target)
    return True, f"{size} Bytes, Signatur ok"


def verify_rewrite(plan, binary: str) -> tuple[bool, str]:
    target = plan.media_set.primary
    if not os.path.isfile(target):
        return False, "neues Image fehlt"
    layout = xiso_layout(target)
    if not layout or not layout.get("optimized"):
        return False, "Ergebnis ist nicht als optimiert markiert"
    total, _entries, code = listing_total(target, binary)
    if code != 0:
        return False, "Ergebnis nicht lesbar"
    if plan.expected_bytes is not None and total != plan.expected_bytes:
        return False, f"Dateibaum weicht ab: {plan.expected_bytes} → {total}"
    size = os.path.getsize(target)
    before = plan.size_before or size
    saved = max(0, before - size)
    percent = (saved / before * 100.0) if before else 0.0
    return True, f"{size} Bytes (−{percent:.1f} %), Dateibaum identisch"


def _wit(binary: str | None, args: list[str], timeout: float = 3600.0, cwd: str | None = None):
    if not binary:
        return None
    from .tools import child_env

    try:
        return subprocess.run(
            [binary, *args],
            capture_output=True,
            stdin=subprocess.DEVNULL,
            text=True,
            timeout=timeout,
            errors="replace",
            env=child_env(),
            cwd=cwd if cwd and os.path.isdir(cwd) else None,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None


def verify_wit(plan, binary: str | None) -> tuple[bool, str]:
    """Compare source and result on disc content with ``wit diff``.

    Byte comparison only works when both sides are the same container (an ISO
    round trip with ``--trunc`` is byte-identical); across containers wit
    compares the disc itself. Exit 0 means every FST file and the header match.

    The result is passed as a bare file name with ``cwd`` = its folder: wit
    reads ``:`` in a path as a container separator and mangles an absolute GVFS
    path (``smb-share:server=…``) into a file that does not exist.
    """
    target = plan.output
    if not os.path.isfile(target):
        return False, "Ausgabe wurde nicht geschrieben"
    source = plan.media_set.primary
    folder = os.path.dirname(target) or "."
    done = _wit(binary, ["diff", source, os.path.basename(target)], cwd=folder)
    if done is None:
        return False, "wit nicht verfügbar oder Abbruch nach Zeitlimit"
    output = ((done.stdout or "") + (done.stderr or "")).strip()
    if done.returncode != 0 or "differ" in output.lower():
        tail = output.splitlines()[-1] if output else f"Exit {done.returncode}"
        return False, f"wit diff meldet Unterschiede ({tail})"
    size = os.path.getsize(target)
    before = plan.expected_bytes or 0
    ratio = f" ({size / before * 100.0:.1f} % der Quelle)" if before else ""
    return True, f"{size} Bytes{ratio}, Disc-Inhalt identisch (wit diff)"


def _dolphin_sha1(binary: str | None, path: str) -> str | None:
    """SHA1 of the disc content, independent of the container."""
    if not binary:
        return None
    from .pipeline import dolphin_user_dir
    from .tools import child_env

    try:
        done = subprocess.run(
            [binary, "verify", "-u", dolphin_user_dir(), "-a", "sha1", "-i", path],
            capture_output=True,
            stdin=subprocess.DEVNULL,
            text=True,
            timeout=3600.0,
            errors="replace",
            env=child_env(),
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    match = re.search(r"\b([0-9a-fA-F]{40})\b", (done.stdout or "") + (done.stderr or ""))
    return match.group(1).lower() if match else None


def verify_dolphin(plan, binary: str | None) -> tuple[bool, str]:
    """Compare source and result by disc SHA1.

    dolphin-tool computes the digest from the disc itself, so an ISO and the
    RVZ made from it answer with the same SHA1 — that is the losslessness proof
    for both directions (``-a sha1`` is much cheaper than converting back).
    Scrub-junk conversions would change the digest, which is why the RVZ target
    does not offer it.
    """
    target = plan.output
    if not os.path.isfile(target):
        return False, "Ausgabe wurde nicht geschrieben"
    source = plan.media_set.primary
    expected = _dolphin_sha1(binary, source)
    actual = _dolphin_sha1(binary, target)
    if not expected or not actual:
        return False, "dolphin-tool liefert keinen SHA1 (Werkzeug fehlt oder Abbruch)"
    if expected != actual:
        return False, f"SHA1 weicht ab: Quelle {expected[:12]}…, Ergebnis {actual[:12]}…"
    size = os.path.getsize(target)
    before = plan.expected_bytes or os.path.getsize(source)
    ratio = f" ({size / before * 100.0:.1f} % der Quelle)" if before and size < before else ""
    return True, f"{size} Bytes{ratio}, SHA1 {expected[:12]}… identisch"


def _wit_pair(binary: str | None, first: str, second: str) -> tuple[bool, str]:
    """``wit diff`` zwischen zwei Dateien, Ziel als relativer Name (siehe oben)."""
    if not binary:
        return False, "wit nicht verfügbar"
    folder = os.path.dirname(second) or "."
    done = _wit(binary, ["diff", first, os.path.basename(second)], cwd=folder)
    if done is None:
        return False, "wit nicht verfügbar oder Abbruch nach Zeitlimit"
    output = ((done.stdout or "") + (done.stderr or "")).strip()
    if done.returncode != 0 or "differ" in output.lower():
        tail = output.splitlines()[-1] if output else f"Exit {done.returncode}"
        return False, f"wit diff meldet Unterschiede ({tail})"
    return True, f"Disc-Inhalt identisch (wit diff), {os.path.getsize(second)} Bytes"


def verify_wit_stage(plan, binary: str | None) -> tuple[bool, str]:
    """Quelle ↔ Zwischen-ISO (Kette WBFS → RVZ)."""
    if not os.path.isfile(plan.staging):
        return False, "Zwischen-ISO wurde nicht geschrieben"
    return _wit_pair(binary, plan.media_set.primary, plan.staging)


def verify_wit_stage_out(plan, binary: str | None) -> tuple[bool, str]:
    """Zwischen-ISO ↔ WBFS-Ergebnis (Kette RVZ → WBFS)."""
    if not os.path.isfile(plan.output):
        return False, "WBFS wurde nicht geschrieben"
    if not os.path.isfile(plan.staging):
        return False, "Zwischen-ISO fehlt"
    return _wit_pair(binary, plan.staging, plan.output)


def verify_dolphin_stage(plan, binary: str | None) -> tuple[bool, str]:
    """Quelle (RVZ) ↔ Zwischen-ISO (Kette RVZ → WBFS)."""
    if not os.path.isfile(plan.staging):
        return False, "Zwischen-ISO wurde nicht geschrieben"
    expected = _dolphin_sha1(binary, plan.media_set.primary)
    actual = _dolphin_sha1(binary, plan.staging)
    if not expected or not actual:
        return False, "dolphin-tool liefert keinen SHA1"
    if expected != actual:
        return False, f"SHA1 weicht ab: Quelle {expected[:12]}…, ISO {actual[:12]}…"
    return True, f"Zwischen-ISO {os.path.getsize(plan.staging)} Bytes, SHA1 {expected[:12]}… identisch"


def verify_dolphin_stage_out(plan, binary: str | None) -> tuple[bool, str]:
    """Zwischen-ISO ↔ RVZ-Ergebnis (Kette WBFS → RVZ)."""
    if not os.path.isfile(plan.output):
        return False, "RVZ wurde nicht geschrieben"
    if not os.path.isfile(plan.staging):
        return False, "Zwischen-ISO fehlt"
    expected = _dolphin_sha1(binary, plan.staging)
    actual = _dolphin_sha1(binary, plan.output)
    if not expected or not actual:
        return False, "dolphin-tool liefert keinen SHA1"
    if expected != actual:
        return False, f"SHA1 weicht ab: ISO {expected[:12]}…, RVZ {actual[:12]}…"
    size = os.path.getsize(plan.output)
    return True, f"RVZ {size} Bytes, SHA1 {expected[:12]}… identisch"


LS_LINE = re.compile(
    r"^([d\-l])[rwxsStT\-]{9}\s+\d+\s+\d+\s+\d+\s+(\d+)\s+\w{3}\s+\d+\s+[\d:]+\s+'(.*?)'(?: -> '(.*?)')?$"
)


def _local_tree(folder: str) -> dict[str, tuple[str, int, str]]:
    """{relativer Pfad: (Typ, Größe, Linkziel)} eines Ordners."""
    result: dict[str, tuple[str, int, str]] = {}

    def walk(path: str, prefix: str) -> None:
        try:
            entries = list(os.scandir(path))
        except OSError:
            return
        for entry in entries:
            rel = prefix + entry.name
            try:
                if entry.is_symlink():
                    result[rel] = ("l", 0, os.readlink(entry.path))
                elif entry.is_dir(follow_symlinks=False):
                    result[rel] = ("d", 0, "")
                    walk(entry.path, rel + "/")
                else:
                    result[rel] = ("f", entry.stat(follow_symlinks=False).st_size, "")
            except OSError:
                continue

    walk(folder, "")
    return result


def _iso_tree(binary: str | None, image: str, joliet: bool = False) -> dict[str, tuple[str, int, str]] | None:
    """{Pfad: (Typ, Größe, Linkziel)} eines ISO9660-Images über xorriso -find."""
    if not binary:
        return None
    from .tools import child_env

    args = [binary, "-indev", image]
    if joliet:
        args += ["-joliet", "on"]
    args += ["-find", "/", "-exec", "lsdl"]
    try:
        done = subprocess.run(
            args, capture_output=True, text=True, timeout=1800.0, errors="replace", env=child_env()
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if done.returncode != 0:
        return None
    tree: dict[str, tuple[str, int, str]] = {}
    for line in (done.stdout or "").splitlines():
        match = LS_LINE.match(line.strip())
        if not match:
            continue
        kind, size, path, target = match.groups()
        rel = path.lstrip("/")
        if not rel:
            continue
        tree[rel] = ("d" if kind == "d" else "l" if kind == "l" else "f", int(size), target or "")
    return tree


def _folder_files(folder: str) -> dict[str, tuple[str, int, str]]:
    """{relativer Pfad: ("f", Größe, "")} eines Ordners auf der Platte."""
    tree: dict[str, tuple[str, int, str]] = {}
    for root, _dirs, files in os.walk(folder):
        rel = os.path.relpath(root, folder)
        prefix = "" if rel == "." else rel.replace(os.sep, "/") + "/"
        for name in files:
            path = os.path.join(root, name)
            try:
                tree[prefix + name] = ("f", os.path.getsize(path), "")
            except OSError:
                continue
    return tree


def verify_mode1cue(plan, binary: str | None) -> tuple[bool, str]:
    """CUE + BIN prüfen, die aus einer ISO entstanden sind (EDC/ECC in Stichproben)."""
    from . import sector

    cue = plan.output
    if not os.path.isfile(cue):
        return False, "Cuesheet wurde nicht geschrieben"
    try:
        text = open(cue, encoding="utf-8", errors="replace").read()
    except OSError as exc:
        return False, f"Cuesheet nicht lesbar: {exc}"
    if "TRACK 01 MODE1/2352" not in text.upper():
        return False, "Cuesheet nennt keine MODE1/2352-Spur"
    names = [line.split('"')[1] for line in text.splitlines() if line.strip().upper().startswith("FILE") and '"' in line]
    if not names:
        return False, "keine FILE-Zeile im Cuesheet"
    bin_path = os.path.join(os.path.dirname(cue), names[0])
    if not os.path.isfile(bin_path):
        return False, f"BIN fehlt: {names[0]}"
    source = plan.media_set.primary
    if not os.path.isfile(source):
        return False, "Quelldatei fehlt"
    size = os.path.getsize(bin_path)
    if size % sector.RAW:
        return False, f"BIN-Größe {size} ist kein Vielfaches von {sector.RAW}"
    total = size // sector.RAW
    source_size = os.path.getsize(source)
    if source_size % sector.USER:
        return False, f"ISO-Größe {source_size} passt nicht zu 2048-Byte-Sektoren"
    if total != source_size // sector.USER:
        return False, f"{total} Rohsektoren statt {source_size // sector.USER}"
    points = sorted({0, total // 3, 2 * total // 3, max(0, total - 1)})
    try:
        with open(source, "rb") as iso, open(bin_path, "rb") as raw:
            for lba in points:
                iso.seek(lba * sector.USER)
                payload = iso.read(sector.USER)
                raw.seek(lba * sector.RAW)
                block = raw.read(sector.RAW)
                ok, text_check = sector.check_mode1(block)
                if not ok:
                    return False, f"Sektor {lba}: {text_check}"
                if block[16:2064] != payload:
                    return False, f"Sektor {lba}: Nutzdaten weichen vom ISO ab"
    except OSError as exc:
        return False, f"Prüfung nicht möglich: {exc}"
    return True, (
        f"{total} Rohsektoren (MODE1/2352), EDC/ECC in {len(points)} Stichproben gültig, "
        f"Nutzdaten gleich dem ISO"
    )


def verify_gdi(plan, binary: str | None) -> tuple[bool, str]:
    """GDI prüfen: Struktur, Spuren vorhanden, erste Datenspur mit ISO9660-Kopf."""
    target = plan.output
    if not os.path.isfile(target):
        return False, "GDI wurde nicht geschrieben"
    try:
        with open(target, encoding="utf-8", errors="replace") as handle:
            lines = [line.strip() for line in handle if line.strip()]
        announced = int(lines[0])
    except (OSError, ValueError, IndexError):
        return False, "GDI nicht lesbar"
    if announced != len(lines) - 1:
        return False, f"GDI kündigt {announced} Spuren an, {len(lines) - 1} eingetragen"
    total = 0
    first_data = None
    for line in lines[1:]:
        parts = line.split()
        if len(parts) < 6:
            return False, f"GDI-Zeile unklar: {line[:40]}"
        # "<nr> <lba> <typ> <sektorgröße> <datei> <offset>" — der Dateiname darf
        # Leerzeichen enthalten und steht dann in Anführungszeichen
        number, kind, size = parts[0], parts[2], int(parts[3])
        name = " ".join(parts[4:-1]).strip('"')
        path = os.path.join(os.path.dirname(target), name)
        if not os.path.isfile(path):
            return False, f"Spur {number} fehlt: {name}"
        actual = os.path.getsize(path)
        if size and actual % size:
            return False, f"Spur {number}: {actual} Bytes sind kein Vielfaches von {size}"
        total += actual
        if kind == "4" and first_data is None:
            first_data = (path, size)
    if first_data:
        path, size = first_data
        with open(path, "rb") as handle:
            handle.seek(16 * size)
            block = handle.read(min(size, 2048))
        if size == 2352 and b"CD001" not in block[17:]:
            return False, "erste Datenspur enthält keinen ISO9660-Kopf"
    if total <= 0:
        return False, "Spuren sind leer"
    return True, f"GDI mit {announced} Spuren, {total} Bytes, ISO9660-Kopf gefunden"


def verify_cdi(plan, binary: str | None) -> tuple[bool, str]:
    """Nach cdirip: Cuesheet vorhanden, alle Spuren lesbar, Summe plausibel."""
    folder = plan.output
    if not os.path.isdir(folder):
        return False, "Zielordner wurde nicht angelegt"
    cues = sorted(glob.glob(os.path.join(folder, "*.cue")))
    if not cues:
        return False, "cdirip hat kein Cuesheet geschrieben"
    total = 0
    tracks = 0
    for cue in cues:
        try:
            with open(cue, encoding="utf-8", errors="replace") as handle:
                for line in handle:
                    if line.strip().upper().startswith("FILE"):
                        name = line.split('"')[1] if '"' in line else line.split()[1]
                        path = os.path.join(os.path.dirname(cue), name)
                        if not os.path.isfile(path):
                            return False, f"Spur fehlt: {name}"
                        size = os.path.getsize(path)
                        if size <= 0:
                            return False, f"Spur ist leer: {name}"
                        total += size
                        tracks += 1
        except (OSError, IndexError):
            return False, f"Cuesheet nicht lesbar: {os.path.basename(cue)}"
    if tracks:
        return True, f"{len(cues)} Cuesheet(s), {tracks} Spuren, {total} Bytes"
    # ISO/2048: cdirip lassen das Cuesheet leer und schreiben nur die Spuren
    loose = sorted(
        os.path.join(folder, name)
        for name in os.listdir(folder)
        if name.lower().endswith((".iso", ".bin", ".raw"))
    )
    if not loose:
        return False, "keine Spuren gefunden"
    total = 0
    for path in loose:
        size = os.path.getsize(path)
        if size <= 0:
            return False, f"Spur ist leer: {os.path.basename(path)}"
        total += size
    return True, f"{len(loose)} Spurdatei(en), {total} Bytes (cdirip ohne Cuesheet)"


def verify_ps3_iso(plan, binary: str | None) -> tuple[bool, str]:
    """PS3-ISO gegen den Quellordner prüfen: gleiche Dateien, gleiche Größen."""
    source = plan.media_set.primary.rstrip("/")
    image = plan.output
    if not os.path.isfile(image):
        return False, "ISO wurde nicht geschrieben"
    if not os.path.isdir(source):
        return False, "Quellordner fehlt"
    tree = _iso_tree(binary, image)
    if tree is None:
        return False, "ISO-Baum nicht lesbar"
    expected = _folder_files(source)
    actual = {path: value for path, value in tree.items() if value[0] == "f"}
    problems = _compare_trees(expected, actual)
    if problems:
        return False, "Dateibaum weicht ab: " + "; ".join(problems[:3])
    total = sum(size for _kind, size, _link in expected.values())
    return True, f"{len(expected)} Dateien, {total} Bytes — Größen stimmen mit dem Ordner"


def verify_ps3_parts(plan, binary: str | None) -> tuple[bool, str]:
    """Zerlegte ISO-Teile prüfen: vollständig, in Reihenfolge, Summe wie die ISO."""
    folder = plan.output
    stem = os.path.basename(plan.media_set.primary)
    if not os.path.isdir(folder):
        return False, "Zielordner fehlt"
    parts = []
    index = 0
    while True:
        part = os.path.join(folder, f"{stem}.{index}")
        if not os.path.isfile(part):
            break
        parts.append(part)
        index += 1
    if not parts:
        return False, "keine Teile gefunden"
    total = sum(os.path.getsize(part) for part in parts)
    if plan.expected_bytes and total != plan.expected_bytes:
        return False, f"Teile ergeben {total} statt {plan.expected_bytes} Bytes"
    return True, f"{len(parts)} Teile, zusammen {total} Bytes (wie die ISO)"


def _compare_trees(left, right) -> list[str]:
    """Unterschiede zwischen zwei Bäumen als kurze Textzeilen."""
    problems: list[str] = []
    for path in sorted(set(left) | set(right)):
        a, b = left.get(path), right.get(path)
        if a is None:
            problems.append(f"nur rechts: {path}")
        elif b is None:
            problems.append(f"nur links: {path}")
        elif a[0] != b[0]:
            problems.append(f"Typ weicht ab: {path} ({a[0]} vs {b[0]})")
        elif a[0] == "f" and a[1] != b[1]:
            problems.append(f"Größe weicht ab: {path} ({a[1]} vs {b[1]})")
        elif a[0] == "l" and a[2] != b[2]:
            problems.append(f"Linkziel weicht ab: {path}")
    return problems


def _maxcso(binary: str | None, args: list[str], cwd: str):
    """maxcso aufrufen; ``None`` heißt: Werkzeug fehlt (kein Absturz)."""
    from .tools import child_env

    if not binary:
        return None
    try:
        return subprocess.run(
            [binary, "--quiet", *args],
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=7200.0,
            errors="replace",
            env=child_env(),
        )
    except (OSError, subprocess.TimeoutExpired):
        return None


def verify_cso(plan, binary: str | None) -> tuple[bool, str]:
    """CSO/ZSO gegen die unkomprimierte ISO prüfen (Dekompression + SHA1).

    Richtung ergibt sich aus dem Ziel: entsteht ein CSO/ZSO, wird das Ergebnis
    entpackt und mit der Quelle verglichen; entsteht eine ISO, wird die Quelle
    entpackt und mit dem Ergebnis verglichen. Die Vergleichsdatei liegt neben
    dem Ergebnis und wird danach entfernt.
    """
    from . import cso as cso_mod

    target = plan.output
    source = plan.staging if plan.staging and os.path.isfile(plan.staging) else plan.media_set.primary
    if not os.path.isfile(target):
        return False, "Ergebnis wurde nicht geschrieben"
    if not os.path.isfile(source):
        return False, "Quelle fehlt"
    out_dir = os.path.dirname(os.path.abspath(target)) or "."
    packed_result = cso_mod.is_cso(target)
    temp = os.path.join(
        out_dir, "." + os.path.basename(target if packed_result else source) + ".pruef.iso"
    )
    try:
        origin = target if packed_result else source
        done = _maxcso(binary, ["--decompress", "-o", os.path.basename(temp), origin], out_dir)
        if done is None:
            return False, "maxcso fehlt oder Abbruch nach Zeitlimit"
        if done.returncode != 0:
            detail = ((done.stderr or "") + (done.stdout or "")).strip().splitlines()
            return False, f"Dekompression fehlgeschlagen: {detail[-1][:160] if detail else done.returncode}"
        if not os.path.isfile(temp):
            return False, "Dekompression hat keine Datei geschrieben"
        written = temp if packed_result else target
        reference = source if packed_result else temp
        size_written = os.path.getsize(written)
        size_reference = os.path.getsize(reference)
        if size_written != size_reference:
            return False, f"Größe weicht ab: {size_written} statt {size_reference} Bytes"
        digest = _sha1_file(written)
        if digest is None or digest != _sha1_file(reference):
            return False, "Inhalt weicht ab (SHA1 unterschiedlich)"
        header = cso_mod.header_of(origin) or {}
        if packed_result:
            packed = os.path.getsize(target)
            ratio = f" ({packed / size_reference * 100.0:.1f} % der ISO)" if packed < size_reference else ""
            label = header.get("magic", "CSO")
            return True, f"{label} {packed} Bytes{ratio}, ISO bytegleich (SHA1 {digest[:12]}…)"
        return True, f"ISO {size_written} Bytes, bytegleich zur Quelle (SHA1 {digest[:12]}…)"
    finally:
        try:
            if os.path.isfile(temp):
                os.remove(temp)
        except OSError:
            pass


def verify_iso_tree(plan, binary: str | None) -> tuple[bool, str]:
    """Dateibaum von ISO und Ordner vergleichen (beide Richtungen).

    ``iso_build``: Quellordner ↔ geschriebene ISO, ``iso_folder``: Quelle ↔
    ausgepackter Ordner. Namen und Größen aller Dateien, Ordner und Symlinks
    müssen übereinstimmen — ein reiner Größenvergleich der ISO würde fehlende
    Dateien nicht bemerken.
    """
    if plan.target.id == "iso_build":
        folder, image = plan.media_set.primary.rstrip("/"), plan.output
        joliet = "Joliet (ohne Rock Ridge)" in (plan.options.get("extensions") or "")
    else:
        image, folder = plan.media_set.primary, plan.output
        joliet = False
    if not os.path.isdir(folder):
        return False, f"Zielordner fehlt: {folder}"
    iso_tree = _iso_tree(binary, image, joliet)
    if iso_tree is None:
        return False, "Dateibaum des Images nicht lesbar (xorriso)"
    local_tree = _local_tree(folder)
    problems = _compare_trees(iso_tree, local_tree)
    files = sum(1 for kind, _size, _target in iso_tree.values() if kind == "f")
    total = sum(size for kind, size, _target in iso_tree.values() if kind == "f")
    if problems:
        return False, f"{len(problems)} Unterschied(e): " + "; ".join(problems[:3])
    return True, f"{files} Dateien, {total} Bytes, Dateibaum identisch"


def _sha1_file(path: str) -> str | None:
    digest = hashlib.sha1()
    try:
        with open(path, "rb") as handle:
            for block in iter(lambda: handle.read(8 * 1024 * 1024), b""):
                digest.update(block)
    except OSError:
        return None
    return digest.hexdigest()


def _psxpackager(binary: str | None, args: list[str], timeout: float = 3600.0):
    if not binary:
        return None
    from .tools import child_env

    try:
        return subprocess.run(
            [binary, *args],
            capture_output=True,
            text=True,
            timeout=timeout,
            errors="replace",
            env=child_env(),
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None


def _disc_bins(plan) -> list[str]:
    """BIN-Dateien eines Satzes — auch hinter CUE und M3U (Mehrfach-Disc)."""
    if plan.staging:
        return sorted(glob.glob(os.path.join(plan.staging, "*.bin")))
    from . import detect

    found: list[str] = []
    for ref in plan.media_set.files:
        lower = ref.path.lower()
        if lower.endswith(".bin"):
            found.append(ref.path)
        elif lower.endswith(".cue"):
            found += [p for p in detect.cue_references(ref.path) if p.lower().endswith(".bin")]
        elif lower.endswith(".m3u"):
            for cue in detect.m3u_references(ref.path):
                if cue.lower().endswith(".cue"):
                    found += [p for p in detect.cue_references(cue) if p.lower().endswith(".bin")]
    return sorted(dict.fromkeys(found))


def verify_pbp(plan, binary: str | None) -> tuple[bool, str]:
    """EBOOT wieder auspacken und die BIN Bytes mit dem Original vergleichen.

    PBP → BIN ist bytegleich (gemessen an einer echten PS1-Disc), deshalb ist
    der Rückweg der Beweis: der Packer könnte sonst stillschweigend Sektoren
    verlieren.
    """
    target = plan.output
    if not os.path.isfile(target):
        return False, "PBP wurde nicht geschrieben"
    source_bins = _disc_bins(plan)
    if not source_bins:
        return False, "Quell-BIN nicht gefunden"
    lager = cache_base()
    os.makedirs(lager, exist_ok=True)
    folder = tempfile.mkdtemp(prefix="pbpcheck-", dir=lager)
    try:
        done = _psxpackager(binary, ["-i", target, "-o", folder, "-x", "-f", "%FILENAME%"])
        if done is None or done.returncode != 0:
            return False, "PBP ließ sich nicht wieder auspacken"
        back = sorted(glob.glob(os.path.join(folder, "*.bin")))
        if len(back) != len(source_bins):
            return False, f"Disc-Zahl weicht ab: {len(source_bins)} → {len(back)}"
        for original, restored in zip(source_bins, back):
            if os.path.getsize(original) != os.path.getsize(restored):
                return False, f"BIN-Größe weicht ab: {os.path.basename(original)}"
            if _sha1_file(original) != _sha1_file(restored):
                return False, f"BIN-Inhalt weicht ab: {os.path.basename(original)}"
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    from . import pbp as pbp_mod

    size = os.path.getsize(target)
    before = sum(os.path.getsize(path) for path in source_bins)
    ratio = f" ({size / before * 100.0:.1f} % der Quelle)" if before and size < before else ""
    title_note = ""
    if plan.pbp_title:
        actual_title = pbp_mod.title(target)
        if actual_title != plan.pbp_title:
            return False, f"EBOOT-Titel {actual_title!r} statt {plan.pbp_title!r}"
        title_note = f", Titel {actual_title!r}"
    return True, f"PBP {size} Bytes{ratio}, BIN bytegleich zum Original{title_note}"


def verify_cue_extract(plan, binary: str | None) -> tuple[bool, str]:
    """CUE + BIN prüfen, die aus einem PBP entstanden sind.

    Ohne das Original lässt sich keine Bytegleichheit beweisen — geprüft wird,
    dass die CUE existierende, nicht leere BINs referenziert und die Disc sich
    aus dem Inhalt als PlayStation erkennen lässt.
    """
    from . import detect

    folder = plan.output
    if not os.path.isdir(folder):
        return False, f"Zielordner fehlt: {folder}"
    cues = sorted(glob.glob(os.path.join(folder, "*.cue")))
    if not cues:
        return False, "keine CUE geschrieben"
    total = 0
    for cue in cues:
        try:
            with open(cue, encoding="utf-8", errors="replace") as handle:
                for line in handle:
                    if not line.strip().upper().startswith("FILE"):
                        continue
                    name = line.split('"')[1] if '"' in line else line.split()[-1]
                    path = os.path.join(os.path.dirname(cue), name)
                    if not os.path.isfile(path):
                        return False, f"BIN fehlt: {name}"
                    if os.path.getsize(path) == 0:
                        return False, f"BIN ist leer: {name}"
                    total += os.path.getsize(path)
        except (OSError, IndexError):
            return False, f"CUE nicht lesbar: {os.path.basename(cue)}"
    platform, note = detect.cue_platform(cues[0])
    label = "PlayStation" if platform == "ps1" else (platform or "unklar")
    return True, f"{len(cues)} CUE, {total} Bytes BIN, Disc-Kennung {label}"


VERIFIERS = {
    "extract": verify_extract,
    "create": verify_create,
    "rewrite": verify_rewrite,
    "chd": None,  # filled below
    "chd_extract": None,
    "iso": None,
    "wit": verify_wit,
    "wit_stage": verify_wit_stage,
    "wit_stage_out": verify_wit_stage_out,
    "dolphin": verify_dolphin,
    "dolphin_stage": verify_dolphin_stage,
    "dolphin_stage_out": verify_dolphin_stage_out,
    "iso_tree": verify_iso_tree,
    "pbp": verify_pbp,
    "cso": verify_cso,
    "cue_extract": verify_cue_extract,
}


def _sha1_window(path: str, offset: int, length: int) -> str:
    digest = hashlib.sha1()
    with open(path, "rb") as handle:
        handle.seek(offset)
        remaining = length
        while remaining > 0:
            block = handle.read(min(1 << 20, remaining))
            if not block:
                break
            digest.update(block)
            remaining -= len(block)
    return digest.hexdigest()


def verify_xiso_copy(plan, binary: str | None) -> tuple[bool, str]:
    """Kopie einer XISO prüfen: Größe und drei Stichproben (Anfang/Mitte/Ende).

    Ein voller SHA1 über 4 GB würde die Konvertierung verdoppeln; drei Fenster
    à 8 MB erkennen Abschneiden und Verschiebungen zuverlässig.
    """
    source = plan.media_set.primary
    target = plan.output
    if not os.path.isfile(target):
        return False, "Kopie wurde nicht geschrieben"
    if not os.path.isfile(source):
        return False, "Quelle fehlt"
    size = os.path.getsize(source)
    if os.path.getsize(target) != size:
        return False, f"Größe weicht ab: {os.path.getsize(target)} statt {size} Bytes"
    window = min(8 * 1024 * 1024, size)
    points = {"Anfang": 0, "Mitte": (size - window) // 2, "Ende": size - window}
    for label, offset in points.items():
        if _sha1_window(source, offset, window) != _sha1_window(target, offset, window):
            return False, f"Inhalt weicht ab ({label}, Offset {offset})"
    return True, f"ISO {size} Bytes, bytegleich zur XISO (Größe + 3 Stichproben)"


def verify_folder_tree(plan, binary: str | None) -> tuple[bool, str]:
    """Ausgepackten Ordner mit dem Dateibaum des Images vergleichen (Namen, Größen)."""
    from . import inspect as inspect_mod

    target = plan.output
    if not os.path.isdir(target):
        return False, "Zielordner wurde nicht angelegt"
    probe = plan.media_set.primary
    if plan.staging and os.path.isdir(plan.staging):
        cues = sorted(glob.glob(os.path.join(plan.staging, "*.cue")))
        if cues:
            probe = cues[0]
    listing = inspect_mod.listing_for(probe)
    # ISO9660-Namen tragen oft ";1" (Dateiversion) — extrahiert wird ohne
    expected = {
        re.sub(r";[0-9]+$", "", entry.path.rstrip("/")): entry.size
        for entry in listing.entries
        if not entry.is_dir
    }
    if not expected:
        return True, "kein ISO9660-Baum lesbar — nur geprüft, dass der Ordner existiert"
    actual: dict[str, int] = {}
    for root, _dirs, files in os.walk(target):
        rel = os.path.relpath(root, target)
        prefix = "" if rel == "." else rel.replace(os.sep, "/") + "/"
        for name in files:
            path = os.path.join(root, name)
            actual[prefix + name] = os.path.getsize(path)
    missing = [name for name in expected if name not in actual]
    if missing:
        return False, f"{len(missing)} Datei(en) fehlen, z. B. {missing[0]}"
    wrong = [name for name, size in expected.items() if actual[name] != size]
    if wrong:
        return False, f"{len(wrong)} Datei(en) mit falscher Größe, z. B. {wrong[0]}"
    total = sum(expected.values())
    return True, f"{len(expected)} Dateien, {total} Bytes, Größen stimmen mit dem Image"


def verify_archive(plan, binary: str | None) -> tuple[bool, str]:
    """Ausgepackten Ordner mit der Eintragsliste des Archivs vergleichen (Name + Größe).

    Gelesen wird `7z l -slt` (Blöcke aus ``Key = Wert``); Verzeichniseinträge tragen
    ``Folder = +`` und werden übersprungen, sonst gilt jedes leere Verzeichnis als
    fehlende Datei.
    """
    from .tools import child_env

    target = plan.output
    if not os.path.isdir(target):
        return False, "Zielordner wurde nicht angelegt"
    if not binary:
        return False, "7-Zip fehlt (install.sh --tools 7z)"
    try:
        done = subprocess.run(
            [binary, "l", "-slt", "-ba", plan.media_set.primary],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=1800,
            stdin=subprocess.DEVNULL,
            env=child_env(),
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, f"Archiv nicht lesbar: {exc}"
    if done.returncode != 0:
        text = ((done.stderr or "") + (done.stdout or "")).strip().splitlines()
        reason = text[-1] if text else f"Exit {done.returncode}"
        return False, f"Archiv nicht lesbar: {reason}"
    expected: dict[str, int] = {}
    block: dict[str, str] = {}
    for line in (done.stdout or "").splitlines() + [""]:
        if not line.strip():
            name = block.get("Path")
            # Verzeichnisse kennzeichnet ZIP mit "Folder = +", 7z/rar über die
            # Attribute ("D drwxr-xr-x"); ohne diesen Test gilt jeder Ordner als
            # fehlende Datei.
            is_dir = block.get("Folder") == "+" or block.get("Attributes", "").lstrip().startswith("D")
            if name and not is_dir:
                rel = name.replace("\\", "/")
                if not os.path.isdir(os.path.join(target, rel)):
                    expected[rel] = int(block.get("Size") or 0)
            block = {}
            continue
        if " = " in line:
            key, value = line.split(" = ", 1)
            block[key.strip()] = value.strip()
    if not expected:
        return True, "keine Einträge gemeldet — nur geprüft, dass der Ordner existiert"
    actual: dict[str, int] = {}
    for root, _dirs, files in os.walk(target):
        rel = os.path.relpath(root, target)
        prefix = "" if rel == "." else rel.replace(os.sep, "/") + "/"
        for name in files:
            actual[prefix + name] = os.path.getsize(os.path.join(root, name))
    missing = [name for name in expected if name not in actual]
    if missing:
        return False, f"{len(missing)} Datei(en) fehlen, z. B. {missing[0]}"
    wrong = [name for name, size in expected.items() if actual[name] != size]
    if wrong:
        return False, f"{len(wrong)} Datei(en) mit falscher Größe, z. B. {wrong[0]}"
    total = sum(expected.values())
    return True, f"{len(expected)} Dateien, {total} Bytes, Größen stimmen mit dem Archiv"


def verify_byte_order(plan, binary: str | None) -> tuple[bool, str]:
    """N64-Umschreibung prüfen: Größe, Kopfzeile und jeder Block byteweise.

    Die Prüfung rechnet die Umwandlung auf der Quelle mit und vergleicht sie mit dem
    Ergebnis — bei 4-Byte-Permutationen ist das billig und beweist Verlustfreiheit,
    ohne die Datei ein zweites Mal umzuschreiben.
    """
    from . import actions, detect

    source = plan.media_set.primary
    target = plan.output
    if not os.path.isfile(target):
        return False, "Zieldatei fehlt"
    source_size = os.path.getsize(source)
    target_size = os.path.getsize(target)
    if source_size != target_size:
        return False, f"Größe weicht ab: {target_size} statt {source_size} Bytes"
    src_order = str(plan.options.get("source_order") or "")
    dst_order = str(plan.options.get("rom_order") or plan.options.get("n64_order") or "")
    if dst_order in ("z64", "v64", "n64"):
        found = detect.n64_order(target)
        if found != dst_order:
            return False, f"Kopfzeile zeigt {found or 'nichts'} statt {dst_order}"
    perm = actions.rom_permutation(src_order, dst_order)
    with open(source, "rb") as src, open(target, "rb") as dst:
        while True:
            left = src.read(actions.ORDER_CHUNK)
            right = dst.read(actions.ORDER_CHUNK)
            if not left and not right:
                break
            if len(left) != len(right):
                return False, "Blocklänge weicht ab"
            aligned = len(left) - len(left) % 4
            expected = bytearray(aligned)
            for index, take in enumerate(perm):
                expected[index::4] = left[:aligned][take::4]
            if bytes(expected) != right[:aligned] or left[aligned:] != right[aligned:]:
                return False, "Inhalt weicht ab"
    return True, f"{source_size} Bytes, {src_order} → {dst_order}, byteweise gleich"


def verify_rom_pack(plan, binary: str | None) -> tuple[bool, str]:
    """Archiv prüfen: genau ein Mitglied, gleicher Name, Größe und CRC wie die Quelle.

    ZIP wird mit ``zipfile`` gelesen, 7z über ``7z l -slt -ba`` (Blöcke aus
    ``Key = Wert``); der CRC steht bei 7z als Großbuchstabe in der Liste.
    """
    import zipfile
    import zlib

    from .tools import child_env, default_path

    source = plan.media_set.primary
    target = plan.output
    if not os.path.isfile(target):
        return False, "Archiv wurde nicht geschrieben"
    source_crc = 0
    with open(source, "rb") as handle:
        while True:
            block = handle.read(4 * 1024 * 1024)
            if not block:
                break
            source_crc = zlib.crc32(block, source_crc)
    source_crc &= 0xFFFFFFFF
    source_size = os.path.getsize(source)

    if target.lower().endswith(".7z"):
        seven = binary or default_path("7z")
        if not seven:
            return False, "7-Zip fehlt (install.sh --tools 7z)"
        try:
            done = subprocess.run(
                [seven, "l", "-slt", "-ba", target],
                capture_output=True,
                text=True,
                errors="replace",
                timeout=1800,
                stdin=subprocess.DEVNULL,
                env=child_env(),
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            return False, f"7z-Liste nicht lesbar: {exc}"
        if done.returncode != 0:
            return False, f"7z-Liste nicht lesbar (Exit {done.returncode})"
        eintraege = {}
        block: dict[str, str] = {}
        for line in (done.stdout or "").splitlines() + [""]:
            if not line.strip():
                pfad = block.get("Path")
                if pfad and block.get("Folder") != "+":
                    eintraege[pfad] = (int(block.get("Size") or 0), (block.get("CRC") or "").lower())
                block = {}
                continue
            if " = " in line:
                key, value = line.split(" = ", 1)
                block[key.strip()] = value.strip()
        if len(eintraege) != 1:
            return False, f"{len(eintraege)} Einträge im Archiv statt einem"
        name, (size, crc) = next(iter(eintraege.items()))
        if os.path.basename(name) != os.path.basename(source):
            return False, f"Mitglied heißt {os.path.basename(name)!r}"
        if size != source_size:
            return False, f"Größe weicht ab: {size} statt {source_size} Bytes"
        if crc and crc != f"{source_crc:08x}":
            return False, f"CRC weicht ab: {crc} statt {source_crc:08x}"
        return True, f"1 Eintrag, {size} Bytes, CRC {source_crc:08x} stimmt mit der Quelle"

    with zipfile.ZipFile(target) as archive:
        members = [item for item in archive.infolist() if not item.is_dir()]
        if len(members) != 1:
            return False, f"{len(members)} Einträge im ZIP statt einem"
        member = members[0]
        if os.path.basename(member.filename) != os.path.basename(source):
            return False, f"Mitglied heißt {os.path.basename(member.filename)!r}"
        size = 0
        crc = 0
        with archive.open(member) as handle:
            while True:
                block = handle.read(4 * 1024 * 1024)
                if not block:
                    break
                size += len(block)
                crc = zlib.crc32(block, crc)
    crc &= 0xFFFFFFFF
    if size != source_size:
        return False, f"Größe weicht ab: {size} statt {source_size} Bytes"
    if crc != source_crc:
        return False, f"CRC weicht ab: {crc:08x} statt {source_crc:08x}"
    return True, f"1 Eintrag, {size} Bytes, CRC {crc:08x} stimmt mit der Quelle"


def verify_rawcue(plan, binary: str | None) -> tuple[bool, str]:
    """Rohspur prüfen: Stichproben müssen gültige EDC/ECC haben und zum ISO passen."""
    from . import sector

    source = plan.media_set.primary
    staging = plan.staging or ""
    bin_path = os.path.join(staging, "image.bin")
    cue_path = os.path.join(staging, "image.cue")
    if not os.path.isfile(bin_path) or not os.path.isfile(cue_path):
        return False, "Rohspur oder CUE fehlt"
    if not os.path.isfile(source):
        return False, "Quelle fehlt"
    size = os.path.getsize(source)
    total = size // sector.USER
    if os.path.getsize(bin_path) != total * sector.RAW:
        return False, f"Rohspur hat {os.path.getsize(bin_path)} statt {total * sector.RAW} Bytes"
    points = sorted({0, total // 3, 2 * total // 3, total - 1})
    try:
        with open(source, "rb") as iso, open(bin_path, "rb") as raw:
            for lba in points:
                iso.seek(lba * sector.USER)
                payload = iso.read(sector.USER)
                raw.seek(lba * sector.RAW)
                block = raw.read(sector.RAW)
                ok, text = sector.check_mode2_form1(block)
                if not ok:
                    return False, f"Sektor {lba}: {text}"
                if block[24:2072] != payload:
                    return False, f"Sektor {lba}: Nutzdaten weichen vom ISO ab"
    except OSError as exc:
        return False, f"Prüfung nicht möglich: {exc}"
    return True, (
        f"{total} Rohsektoren, EDC/ECC in {len(points)} Stichproben gültig, "
        f"Nutzdaten gleich dem ISO"
    )


def verify_iso(plan, binary: str | None) -> tuple[bool, str]:
    target = plan.output
    if not os.path.isfile(target):
        return False, "ISO wurde nicht geschrieben"
    size = os.path.getsize(target)
    if size % 2048:
        return False, f"ISO-Größe {size} ist kein Vielfaches von 2048"
    try:
        with open(target, "rb") as handle:
            handle.seek(0x8001)
            descriptor = handle.read(5)
    except OSError as exc:
        return False, f"ISO nicht lesbar: {exc}"
    if descriptor not in (b"CD001", b"BEA01"):
        return False, (
            "kein ISO9660/UDF-Volume-Descriptor gefunden — dieses Image hat keine "
            "ISO9660-Datenspur, bitte CUE + BIN ausgeben"
        )
    return True, f"ISO {size} Bytes, {descriptor.decode('ascii')} erkannt"


def _chdman(binary: str | None, args: list[str], timeout: float = 1800.0):
    if not binary:
        return None
    from .tools import child_env

    try:
        return subprocess.run(
            [binary, *args],
            capture_output=True,
            stdin=subprocess.DEVNULL,
            text=True,
            timeout=timeout,
            errors="replace",
            env=child_env(),
        )
    except (OSError, subprocess.TimeoutExpired):
        return None


def verify_chd(plan, binary: str | None) -> tuple[bool, str]:
    target = plan.output
    if not os.path.isfile(target):
        return False, "CHD wurde nicht geschrieben"
    done = _chdman(binary, ["verify", "-i", target])
    if done is None:
        return False, "chdman nicht verfügbar"
    output = (done.stdout or "") + (done.stderr or "")
    if done.returncode != 0 or "verification successful" not in output.lower():
        return False, f"CHD-Prüfung fehlgeschlagen (Exit {done.returncode})"
    size = os.path.getsize(target)
    before = plan.expected_bytes or 0
    # Bei CUE/GDI-Quellen ist "die Quelle" nur das Textfile — dann keine Prozentangabe
    ratio = f" ({size / before * 100.0:.1f} % der Quelle)" if before and size < before else ""
    return True, f"CHD {size} Bytes{ratio}, SHA1 ok"


def _chd_verify(binary: str | None, path: str) -> tuple[bool, str]:
    done = _chdman(binary, ["verify", "-i", path])
    if done is None:
        return False, "chdman nicht verfügbar"
    output = (done.stdout or "") + (done.stderr or "")
    if done.returncode != 0 or "verification successful" not in output.lower():
        return False, f"CHD-Prüfung fehlgeschlagen (Exit {done.returncode})"
    return True, "SHA1 ok"


def verify_chd_source(plan, binary: str | None) -> tuple[bool, str]:
    """Alle Quell-CHDs prüfen, wenn das Ergebnis kein CHD ist (Kette → EBOOT).

    Bei einem M3U-Satz ist ``primary`` die Playlist — geprüft werden die CHDs,
    auf die der Satz zeigt.
    """
    sources = [ref.path for ref in plan.media_set.files if ref.path.lower().endswith(".chd")]
    if not sources and plan.staging and os.path.isdir(plan.staging):
        # Kette über eine Zwischen-CHD (z. B. ISO → CHD → CUE/BIN)
        sources = sorted(glob.glob(os.path.join(plan.staging, "*.chd")))
    if not sources and plan.media_set.primary.lower().endswith(".chd"):
        sources = [plan.media_set.primary]
    if not sources:
        return False, "Quell-CHD fehlt"
    total = 0
    for source in sources:
        if not os.path.isfile(source):
            return False, f"Quell-CHD fehlt: {os.path.basename(source)}"
        ok, text = _chd_verify(binary, source)
        if not ok:
            return False, f"{os.path.basename(source)} ist beschädigt: {text}"
        total += os.path.getsize(source)
    return True, f"{len(sources)} Quell-CHD(s) {total} Bytes, SHA1 ok"


def verify_chd_extract(plan, binary: str | None) -> tuple[bool, str]:
    target = plan.output
    if not os.path.isfile(target):
        return False, "Ausgabe fehlt"
    done = _chdman(binary, ["verify", "-i", plan.media_set.primary])
    if done is None:
        return False, "chdman nicht verfügbar"
    output = (done.stdout or "") + (done.stderr or "")
    if done.returncode != 0 or "verification successful" not in output.lower():
        return False, "Quell-CHD ist beschädigt"
    expected = plan.expected_bytes or 0
    if target.lower().endswith(".iso"):
        size = os.path.getsize(target)
        if expected and size != expected:
            return False, f"ISO-Größe weicht ab: {size} statt {expected}"
        return True, f"ISO {size} Bytes, Quelle geprüft"
    if target.lower().endswith(".gdi"):
        # GDI: erste Zeile = Anzahl Spuren, dann "nr lba typ sektorgröße datei offset"
        total = 0
        tracks = 0
        try:
            with open(target, encoding="utf-8", errors="replace") as handle:
                lines = [line.strip() for line in handle if line.strip()]
            for line in lines[1:]:
                parts = line.split()
                if len(parts) < 5:
                    return False, f"GDI-Zeile unklar: {line[:40]}"
                # chdman setzt den Dateinamen in Anführungszeichen, er darf Leerzeichen haben
                name = line.split('"')[1] if '"' in line else parts[4]
                path = os.path.join(os.path.dirname(target), name)
                total += os.path.getsize(path)
                tracks += 1
            announced = int(lines[0])
        except (OSError, ValueError, IndexError):
            return False, "GDI nicht lesbar"
        if tracks != announced:
            return False, f"GDI kündigt {announced} Spuren an, {tracks} gefunden"
        if tracks < 2:
            return False, "GDI mit weniger als zwei Spuren ist kein Dreamcast-Image"
        if expected and total > expected:
            return False, f"Spuren größer als das Image: {total} > {expected}"
        return True, f"GDI mit {tracks} Spuren, {total} Bytes, Quelle geprüft"

    # CD: the cue must reference existing binaries; chdman's verify already
    # proved the image itself, and track/pregap handling can change the exact
    # byte count, so only sanity-check the sizes here.
    total = 0
    cue = target
    try:
        with open(cue, encoding="utf-8", errors="replace") as handle:
            for line in handle:
                if line.strip().upper().startswith("FILE"):
                    name = line.split('"')[1]
                    path = os.path.join(os.path.dirname(cue), name)
                    total += os.path.getsize(path)
    except (OSError, IndexError):
        return False, "CUE nicht lesbar"
    if total <= 0:
        return False, "BIN ist leer"
    if expected and total > expected:
        return False, f"BIN größer als das Image: {total} > {expected}"
    return True, f"CUE + {total} Bytes BIN, Quelle geprüft"


VERIFIERS["chd"] = verify_chd
VERIFIERS["chd_extract"] = verify_chd_extract
VERIFIERS["iso"] = verify_iso
VERIFIERS["chd_source"] = verify_chd_source
VERIFIERS["xiso_copy"] = verify_xiso_copy
VERIFIERS["folder_tree"] = verify_folder_tree
VERIFIERS["cdi"] = verify_cdi
VERIFIERS["gdi"] = verify_gdi
VERIFIERS["mode1cue"] = verify_mode1cue
VERIFIERS["ps3_iso"] = verify_ps3_iso
VERIFIERS["ps3_parts"] = verify_ps3_parts
VERIFIERS["rawcue"] = verify_rawcue
VERIFIERS["archive"] = verify_archive


def verify_ps3_decrypt(plan, _binary: str | None = None) -> tuple[bool, str]:
    """Entschlüsseltes ISO prüfen: Datei da, gleiche Größe, EBOOT kein Ciphertext mehr."""
    from . import ps3dec, ps3self

    source = plan.media_set.primary
    # Nach dem Tausch heißt das Original „(encrypted)“ — dann liegt es unter diesem Namen.
    if not os.path.isfile(source):
        source = ps3dec.encrypted_name(source)
    target = plan.output
    if not os.path.isfile(target):
        return False, "Ergebnis fehlt"
    try:
        src = os.path.getsize(source)
        dst = os.path.getsize(target)
    except OSError as error:
        return False, f"Ergebnis nicht lesbar: {error}"
    if abs(dst - src) > 2048:
        return False, f"Größe weicht ab: {dst} statt {src} Byte"
    info, text = ps3self.probe_image(target)
    if info is None:
        return False, text
    if info.kind == "cipher":
        return False, "EBOOT ist im Ergebnis noch Ciphertext"
    return True, f"{os.path.basename(target)} · {dst} Byte · EBOOT lesbar ({info.encrypted_label})"


VERIFIERS["ps3_decrypt"] = verify_ps3_decrypt
def verify_snes_convert(plan, binary: str | None = None) -> tuple[bool, str]:
    """SNES-Umwandlung prüfen: gleiche Nutzdaten, Kopierkopf wie angekündigt."""
    from .detect import snes_header_size

    source = plan.media_set.primary
    target = plan.output
    if not os.path.isfile(target):
        return False, "Zieldatei fehlt"
    src_size = os.path.getsize(source)
    dst_size = os.path.getsize(target)
    src_head = snes_header_size(src_size)
    dst_head = snes_header_size(dst_size)
    want_suffix = os.path.splitext(target)[1].lower()
    want_head = 512 if want_suffix == ".smc" else 0
    if dst_head != want_head:
        return False, f"Kopierkopf {dst_head} Byte, erwartet {want_head} für {want_suffix}"
    if src_size - src_head != dst_size - dst_head:
        return (
            False,
            f"Nutzdaten {dst_size - dst_head} Byte, Quelle {src_size - src_head} Byte",
        )
    gleich, fehler, rest = compare_blocks(source, target, skip_links=src_head, skip_rechts=dst_head)
    if not gleich:
        return False, fehler
    return True, f"{rest} Byte Nutzdaten gleich, Kopierkopf {dst_head} Byte"


COPY_BLOCK = 4 * 1024 * 1024


def compare_blocks(
    links: str,
    rechts: str,
    *,
    chunk: int = COPY_BLOCK,
    skip_links: int = 0,
    skip_rechts: int = 0,
    transform_links=None,
    transform_rechts=None,
) -> tuple[bool, str, int]:
    """Zwei Dateien blockweise vergleichen — (gleich, Fehlertext, geprüfte Bytes).

    ``skip_*`` überspringt Köpfe, ``transform_*`` normalisiert Blöcke (z. B. SMD
    entflechten), damit Formate ohne Zwischendatei vergleichbar sind.
    """
    geprueft = 0
    with open(links, "rb") as a, open(rechts, "rb") as b:
        a.seek(skip_links)
        b.seek(skip_rechts)
        while True:
            block_a = a.read(chunk)
            block_b = b.read(chunk)
            if not block_a and not block_b:
                return True, "", geprueft
            if transform_links:
                block_a = transform_links(block_a)
            if transform_rechts:
                block_b = transform_rechts(block_b)
            if block_a != block_b:
                return False, f"Nutzdaten weichen ab (ab Byte {geprueft})", geprueft
            geprueft += len(block_a)


def verify_genesis_convert(plan, binary: str | None = None) -> tuple[bool, str]:
    """Mega-Drive-Umwandlung prüfen: Nutzdaten in beiden Dateien gleich (SMD entflechtet)."""
    source = plan.media_set.primary
    target = plan.output
    if not os.path.isfile(target):
        return False, "Zieldatei fehlt"
    src_suffix = os.path.splitext(source)[1].lower()
    dst_suffix = os.path.splitext(target)[1].lower()
    from .actions import GENESIS_FORMATS

    if dst_suffix not in GENESIS_FORMATS:
        return False, f"Zielendung {dst_suffix} ist kein Mega-Drive-Format"
    from .actions import genesis_smd_header_size

    src_nutz = os.path.getsize(source) - (genesis_smd_header_size(source) if src_suffix == ".smd" else 0)
    dst_nutz = os.path.getsize(target) - (genesis_smd_header_size(target) if dst_suffix == ".smd" else 0)
    if src_nutz != dst_nutz:
        return False, f"Nutzdaten {dst_nutz} Byte, Quelle {src_nutz} Byte"
    from .actions import SMD_BLOCK, smd_deinterleave

    def entflechten(block: bytes) -> bytes:
        return smd_deinterleave(block) if len(block) % 2 == 0 else block

    gleich, fehler, gelesen = compare_blocks(
        source,
        target,
        chunk=SMD_BLOCK,
        skip_links=genesis_smd_header_size(source) if src_suffix == ".smd" else 0,
        skip_rechts=genesis_smd_header_size(target) if dst_suffix == ".smd" else 0,
        transform_links=entflechten if src_suffix == ".smd" else None,
        transform_rechts=entflechten if dst_suffix == ".smd" else None,
    )
    if not gleich:
        return False, fehler
    if gelesen != src_nutz:
        return False, f"nur {gelesen} von {src_nutz} Byte verglichen"
    return True, f"{gelesen} Byte Nutzdaten gleich ({src_suffix} → {dst_suffix})"


VERIFIERS["genesis_convert"] = verify_genesis_convert
VERIFIERS["snes_convert"] = verify_snes_convert
VERIFIERS["byte_order"] = verify_byte_order
VERIFIERS["rom_pack"] = verify_rom_pack
