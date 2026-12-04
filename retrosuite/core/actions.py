"""Interne Arbeitsschritte, die kein externes Kommando erledigt.

Derzeit: CD-CHD → ISO. chdman kann nur DVD-Container als ISO ausgeben; für
CD-Container liefert `extractcd` CUE+BIN. Die Sektoren werden deshalb über
chdman entpackt und hier auf ihren 2048-Byte-Nutzdatenbereich reduziert
(MODE1 ab 16, MODE2/Form1 ab 24).
"""
from __future__ import annotations

import glob
import os
import shutil
import subprocess
import tempfile

import re

from ..i18n import tr, trf
from ..plat import cache_base
from . import chdread
from .pipeline import is_fuse_path
from .tools import child_env

DISC_RE = re.compile(r"^(?P<stem>.*?)[\s_\-]*\(?(?:disc|cd)\s*(?P<disc>\d+)\)?", re.IGNORECASE)


def disc_stem(name: str) -> tuple[str, int]:
    """('Game', 1) aus 'Game (Disc 1).chd'; ohne Nummer disc=0."""
    base = os.path.splitext(os.path.basename(name))[0]
    match = DISC_RE.match(base)
    if not match:
        return base, 0
    return match.group("stem").strip(" -_(") or base, int(match.group("disc"))


def write_m3u_list(plan, binary: str | None, progress, log) -> tuple[bool, str]:
    """Schreibt die Playlist des Mehrfach-Auftrags in Auswahlreihenfolge."""
    folder = os.path.dirname(plan.output) or "."
    entries = []
    for path in plan.playlist:
        try:
            relative = os.path.relpath(path, folder)
        except ValueError:
            relative = path
        entries.append(relative if not relative.startswith("..") else path)
    try:
        with open(plan.output, "w", encoding="utf-8") as handle:
            for entry in entries:
                handle.write(entry + "\n")
    except OSError as exc:
        return False, f"Playlist nicht schreibbar: {exc}"
    log(trf("  {name}: {count} Einträge", name=os.path.basename(plan.output), count=len(entries)))
    for entry in entries:
        log(f"    {entry}")
    return True, f"{len(entries)} Einträge"


def _disc_title(cue_path: str) -> str | None:
    """Titel einer Disc: PSXPackager-Datenbank über die Kennung, sonst Volume-Label."""
    from . import cueinfo, detect, gameinfo

    try:
        read, _start = cueinfo.make_reader(cue_path)
        info = detect.iso_disc_info(cue_path, reader=read) or {}
    except Exception:  # noqa: BLE001 - Titel ist Komfort, nie kritisch
        return None
    boot = info.get("system_cnf") or ""
    if boot:
        title = gameinfo.title_for(boot)
        if title:
            return title
    volume = (info.get("volume_id") or "").strip()
    return volume or None


def _default_pbp_title(plan) -> str:
    candidates: list[str] = []
    if plan.staging and os.path.isdir(plan.staging):
        candidates = sorted(glob.glob(os.path.join(plan.staging, "*.cue")))
    if not candidates:
        candidates = [ref.path for ref in plan.media_set.files if ref.path.lower().endswith(".cue")]
    for cue in candidates:
        title = _disc_title(cue)
        if title:
            return title
    return disc_stem(plan.media_set.primary)[0]


def iso_to_folder(plan, binary: str | None, progress, log) -> tuple[bool, str]:
    """Dateibaum einer Disc in einen Ordner schreiben (CUE, CHD oder PBP-Staging).

    Nutzt denselben ISO9660-Walker wie der Button „Inhalt ansehen“ — nur werden
    hier die Nutzdaten der Dateien mitgeschrieben.
    """
    from . import cueinfo, inspect as inspect_mod

    source = plan.media_set.primary
    target = plan.output
    cue = ""
    if plan.staging and os.path.isdir(plan.staging):
        found = sorted(glob.glob(os.path.join(plan.staging, "*.cue")))
        cue = found[0] if found else ""
    if not cue and source.lower().endswith(".cue"):
        cue = source
    if cue and os.path.isfile(cue):
        read, _start = cueinfo.make_reader(cue)
        reader = read
    elif source.lower().endswith(".chd"):
        reader = lambda lba, count: chdread.read_iso_range(source, lba, count)  # noqa: E731
    else:
        reader = None
    if reader is None:
        return False, "keine lesbare Datenspur gefunden"
    volume = inspect_mod.IsoVolume(reader)
    if volume.root is None:
        return False, "kein ISO9660/UDF-Dateisystem in der Datenspur"
    os.makedirs(target, exist_ok=True)

    files: list[tuple[int, int, str]] = []
    folders = 0

    def collect(extent: int, size: int, prefix: str, depth: int) -> None:
        nonlocal folders
        if depth > 20:
            return
        for record in volume.records(extent, size):
            name = "".join(ch for ch in record.name if ch not in '\\/:*?"<>|').strip().rstrip(".")
            name = name or "unbenannt"
            path = os.path.join(prefix, name)
            if record.is_dir:
                os.makedirs(os.path.join(target, path), exist_ok=True)
                folders += 1
                collect(record.extent, record.size, path, depth + 1)
            else:
                files.append((record.extent, record.size, path))

    collect(volume.root.extent, volume.root.size, "", 0)
    total = sum(size for _extent, size, _path in files) or 1
    written = 0
    for extent, size, path in files:
        full = os.path.join(target, path)
        os.makedirs(os.path.dirname(full) or target, exist_ok=True)
        remaining = size
        offset = extent
        try:
            handle = open(full, "wb")
        except OSError as exc:
            return False, f"{path} nicht schreibbar: {exc}"
        with handle:
            while remaining > 0:
                sectors = max(1, min(512, (remaining + 2047) // 2048))
                block = reader(offset, sectors)
                if not block:
                    break
                chunk = block[: min(remaining, len(block))]
                handle.write(chunk)
                remaining -= len(chunk)
                written += len(chunk)
                offset += sectors
                if progress:
                    progress(min(0.99, written / total))
    if progress:
        progress(1.0)
    return True, f"{len(files)} Dateien, {folders} Ordner, {written} Bytes geschrieben"


COPY_BLOCK = 8 * 1024 * 1024


def copy_blocks(
    source: str,
    target: str,
    *,
    chunk: int = COPY_BLOCK,
    skip_source: int = 0,
    prefix: bytes = b"",
    transform=None,
    progress=None,
    total: int | None = None,
) -> int:
    """Quelle blockweise nach ``target`` schreiben und die geschriebenen Bytes liefern.

    Ein Weg für alle Kopien: geradeaus (XISO → ISO, Zwischendatei, Cache) oder mit Eingriff
    (Kopierkopf davor, SMD-Verschachtelung). ``transform`` bekommt einen Block und gibt ihn
    verändert zurück, ``prefix`` wird vorangestellt, ``total`` steuert den Fortschritt.
    """
    os.makedirs(os.path.dirname(os.path.abspath(target)) or ".", exist_ok=True)
    groesse = total if total is not None else max(0, os.path.getsize(source) - skip_source)
    geschrieben = 0
    with open(source, "rb") as src, open(target, "wb") as dst:
        src.seek(skip_source)
        if prefix:
            dst.write(prefix)
        while True:
            block = src.read(chunk)
            if not block:
                break
            if transform is not None:
                block = transform(block)
            dst.write(block)
            geschrieben += len(block)
            if progress and groesse:
                progress(min(0.99, geschrieben / groesse))
    if progress:
        progress(1.0)
    return geschrieben


def copy_xiso_to_iso(plan, binary: str | None, progress, log) -> tuple[bool, str]:
    """XISO bytegleich als .iso schreiben (in großen Blöcken, mit Fortschritt)."""
    source = plan.media_set.primary
    target = plan.staging or plan.output
    if not os.path.isfile(source):
        return False, "Quelldatei fehlt"
    size = os.path.getsize(source)
    log(trf("  kopiere {size} MB nach {target}", size=f"{size / 2**20:.1f}", target=target))
    try:
        copied = copy_blocks(source, target, progress=progress, total=size)
    except OSError as exc:
        return False, f"Kopieren fehlgeschlagen: {exc}"
    if copied != size:
        return False, f"Kopie unvollständig: {copied} von {size} Bytes"
    if progress:
        progress(1.0)
    return True, trf("{zahl} Bytes kopiert", zahl=size)


def iso_to_rawcue(plan, binary: str | None, progress, log) -> tuple[bool, str]:
    """ISO in eine Rohspur (MODE2/Form1, 2352 Byte) samt CUE wandeln.

    PSXPackager nimmt nur Rohsektoren; ein ISO hat 2048 Byte je Sektor. PS1-
    Datenspuren sind MODE2/Form1, deshalb wird dieser Modus erzeugt (mit
    korrekt berechneten Prüfbytes EDC/ECC — sie landen wirklich im EBOOT).
    """
    from . import sector

    source = plan.media_set.primary
    staging = plan.staging
    if not staging:
        return False, "kein Zwischenspeicher für die Rohspur"
    try:
        os.makedirs(staging, exist_ok=True)
        size = os.path.getsize(source)
    except OSError as exc:
        return False, f"Quelle nicht lesbar: {exc}"
    if size % sector.USER:
        return False, f"ISO-Größe {size} ist kein Vielfaches von {sector.USER}"
    total = size // sector.USER
    bin_path = os.path.join(staging, "image.bin")
    cue_path = os.path.join(staging, "image.cue")
    log(trf("  schreibe {count} Rohsektoren (MODE2/Form1, 2352 Byte) nach {name}", count=total, name=os.path.basename(bin_path)))
    buffer = bytearray()
    written = 0
    try:
        with open(source, "rb") as src, open(bin_path, "wb") as dst:
            for lba in range(total):
                payload = src.read(sector.USER)
                if len(payload) < sector.USER:
                    break
                buffer += sector.mode2_form1(payload, lba)
                written += 1
                if len(buffer) >= 8 * 1024 * 1024:
                    dst.write(bytes(buffer))
                    buffer.clear()
                if progress and lba % 256 == 0 and total:
                    progress(min(0.99, lba / total))
            if buffer:
                dst.write(bytes(buffer))
        with open(cue_path, "w", encoding="utf-8") as handle:
            handle.write('FILE "image.bin" BINARY\n  TRACK 01 MODE2/2352\n    INDEX 01 00:00:00\n')
    except OSError as exc:
        return False, f"Rohspur nicht schreibbar: {exc}"
    if progress:
        progress(1.0)
    return True, f"{written} Rohsektoren geschrieben"


def normalize_eboot(plan, binary: str | None, progress, log) -> tuple[bool, str]:
    """Sicherstellen, dass die Datei im Spielordner EBOOT.PBP heißt.

    PSXPackager schreibt ``EBOOT.pbp`` (kleines Suffix). Auf FAT32 ist das
    gleich, auf ext4/NAS nicht — dort wird umbenannt.
    """
    target = plan.output
    folder = os.path.dirname(target) or "."
    if os.path.isfile(target) and os.path.getsize(target) > 0:
        return True, os.path.basename(target)
    candidates = [
        path
        for path in glob.glob(os.path.join(folder, "*"))
        if os.path.isfile(path) and path.lower().endswith(".pbp")
    ]
    if not candidates:
        return False, "kein PBP im Zielordner gefunden"
    source = max(candidates, key=os.path.getsize)
    try:
        if os.path.abspath(source) != os.path.abspath(target):
            os.replace(source, target)
            log(trf("  umbenannt: {src} → {dst}", src=os.path.basename(source), dst=os.path.basename(target)))
    except OSError as exc:
        return False, f"Umbenennen fehlgeschlagen: {exc}"
    return True, os.path.basename(target)


def set_pbp_title(plan, binary: str | None, progress, log) -> tuple[bool, str]:
    """Titel im EBOOT auf Disc 1 setzen (PSXPackager nimmt die letzte Disc)."""
    from . import pbp

    target = plan.output
    if not os.path.isfile(target):
        return False, "PBP fehlt"
    wanted = (plan.options.get("title") or "").strip() or _default_pbp_title(plan)
    if not wanted:
        return True, "Titel unverändert"
    try:
        old = pbp.set_title(target, wanted)
    except (OSError, ValueError) as exc:
        return False, f"Titel nicht setzbar: {exc}"
    plan.pbp_title = wanted
    log(trf("  EBOOT-Titel: {old} → {new}", old=repr(old), new=repr(wanted)))
    return True, f"Titel {wanted!r}"


def write_chain_m3u(plan, binary: str | None, progress, log) -> tuple[bool, str]:
    """Playlist für die Zwischen-CUEs einer Kette (Mehrfach-Disc → ein EBOOT)."""
    if not plan.staging or not plan.playlist:
        return False, "keine Zwischen-CUEs für die Playlist"
    # Name der Playlist = Name des Satzes, damit PSXPackager das EBOOT
    # genauso benennt wie im Plan vorhergesagt (plan.output).
    stem = os.path.splitext(os.path.basename(plan.media_set.primary))[0]
    path = os.path.join(plan.staging, stem + ".m3u")
    entries = []
    for cue in plan.playlist:
        try:
            entries.append(os.path.relpath(cue, plan.staging))
        except ValueError:
            entries.append(cue)
    try:
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("\n".join(entries) + "\n")
    except OSError as exc:
        return False, f"Playlist nicht schreibbar: {exc}"
    log(trf("  {name}: {count} Disc(s)", name=os.path.basename(path), count=len(entries)))
    return True, f"{len(entries)} Disc(s)"


def write_playlist(plan, binary: str | None, progress, log) -> tuple[bool, str]:
    """Schreibt/aktualisiert eine .m3u mit allen Discs desselben Spiels."""
    if not plan.output:
        return False, "kein Ziel"
    folder = os.path.dirname(plan.output) or "."
    stem, disc = disc_stem(plan.output)
    entries: dict[str, int] = {}
    extension = (os.path.splitext(plan.output)[1] or ".chd").lower()
    try:
        for name in os.listdir(folder):
            if not name.lower().endswith(extension):
                continue
            other_stem, other_disc = disc_stem(name)
            if other_stem.lower() != stem.lower():
                continue
            entries[name] = other_disc
    except OSError as exc:
        return False, f"Zielordner nicht lesbar: {exc}"
    entries_list = sorted(entries.items(), key=lambda item: (item[1], item[0]))
    if len(entries_list) < 2:
        log(trf("  nur ein {ext} im Zielordner — keine Playlist nötig", ext=extension.lstrip(".").upper()))
        return True, ""
    playlist = os.path.join(folder, f"{stem}.m3u")
    try:
        with open(playlist, "w", encoding="utf-8") as handle:
            for name, _disc in entries_list:
                handle.write(name + "\n")
    except OSError as exc:
        return False, f"Playlist nicht schreibbar: {exc}"
    log(
        trf(
            "  Playlist {name} mit {count} Discs: {discs}",
            name=os.path.basename(playlist),
            count=len(entries_list),
            discs=", ".join(name for name, _disc in entries_list),
        )
    )
    return True, f"Playlist mit {len(entries_list)} Discs"



class _Buffered:
    """Schreibt in großen Blöcken — kleine Schreibzugriffe über FUSE sind extrem teuer.

    Gemessen an einer 33-MB-Disc: 14.318 Schreibzugriffe à 2 KB auf eine
    SMB-Freigabe brauchten 31 s, dieselbe Datenmenge in 8-MB-Blöcken unter 1 s.
    """

    def __init__(self, handle, size: int = 8 * 1024 * 1024):
        self.handle = handle
        self.size = size
        self.buffer = bytearray()
        self.written = 0

    def write(self, data: bytes) -> None:
        self.buffer += data
        if len(self.buffer) >= self.size:
            self.flush()

    def flush(self) -> None:
        if self.buffer:
            self.handle.write(bytes(self.buffer))
            self.written += len(self.buffer)
            self.buffer.clear()


def _convert_bin(bin_path: str, out, progress, done, total, skip=0, frame=2352, chunk=8192) -> int:
    written = 0
    with open(bin_path, "rb") as handle:
        if skip:
            handle.seek(skip * frame)
        if frame == 2048:
            # chdman schreibt MODE1/2048-Tracks als reine 2048er-Sektoren
            while True:
                block = handle.read(2048 * chunk)
                if not block:
                    break
                usable = len(block) - len(block) % 2048
                out.write(block[:usable])
                count = usable // 2048
                written += count
                done[0] += count
                if progress and total:
                    progress(min(0.99, done[0] / total))
            return written
        while True:
            block = handle.read(2352 * chunk)
            if not block:
                break
            pieces = []
            for offset in range(0, len(block) - 2351, 2352):
                sector = block[offset : offset + 2352]
                mode = sector[15]
                if mode == 1:
                    pieces.append(sector[16 : 16 + 2048])
                elif mode == 2 and not (sector[18] & 0x20):
                    pieces.append(sector[24 : 24 + 2048])
                else:
                    # Form2-/Audio-Sektoren haben im ISO keinen Platz; ein
                    # Nullblock hält die LBA-Zuordnung.
                    pieces.append(b"\x00" * 2048)
                written += 1
                done[0] += 1
            out.write(b"".join(pieces))
            if progress and total:
                progress(min(0.99, done[0] / total))
    return written


def ps3_swap(plan, binary: str | None, progress, log) -> tuple[bool, str]:
    """PS3-Entschlüsselung: Original umbenennen, Arbeitsdatei auf den Originalnamen (siehe ps3dec.swap)."""
    from . import ps3dec

    ok, text = ps3dec.swap(plan.media_set.primary, os.path.dirname(plan.output))
    log(text)
    return ok, text


def stage_source(plan, binary: str | None, progress, log) -> tuple[bool, str]:
    """Quelle in den Cache kopieren, wenn das Werkzeug über FUSE zu langsam liest."""
    source, target = plan.media_set.primary, plan.staging
    if not source or not os.path.isfile(source) or not target:
        return False, "Zwischenspeicherort fehlt"
    size = os.path.getsize(source)
    log(trf("  kopiere {size} MB in den Cache ({dir})", size=f"{size / 2**20:.1f}", dir=os.path.dirname(target)))
    try:
        copied = copy_blocks(source, target, progress=progress, total=size)
    except OSError as exc:
        return False, f"Kopieren fehlgeschlagen: {exc}"
    if os.path.getsize(target) != size:
        return False, "Kopie ist unvollständig"
    return True, f"{copied} Bytes zwischengespeichert"


def copy_staging(plan, binary: str | None, progress, log) -> tuple[bool, str]:
    """Kopiert die lokal erzeugte CHD auf das eigentliche (Netz-)Ziel."""
    source, target = plan.staging, plan.output
    if not source or not os.path.isfile(source):
        return False, "Zwischendatei fehlt"
    size = os.path.getsize(source)
    log(f"  kopiere {size / 2**20:.1f} MB nach {target}")
    try:
        copy_blocks(source, target, progress=progress, total=size)
    except OSError as exc:
        return False, f"Kopieren fehlgeschlagen: {exc}"
    try:
        os.unlink(source)
    except OSError:
        pass
    if progress:
        progress(1.0)
    return True, trf("{zahl} Bytes kopiert", zahl=size)


def cdi_tracks_to_gdi(plan, binary: str | None, progress, log) -> tuple[bool, str]:
    """cdirip-Spuren in ein GDI für GDEMU/MODE umbauen.

    cdirip schreibt je Session ein eigenes Cuesheet und lässt die LBA-Angaben
    weg — ein GDI braucht beides: eine Datei mit allen Spuren und die echten
    Startadressen. Die Daten liegen als MODE2/2336 vor (8 Byte Subheader +
    2048 Nutzdaten + 280 Prüfbytes); für 2352-Rohsektoren werden nur Sync,
    Adresse und Modus vorangestellt, sonst bleibt alles bytegleich.
    """
    from . import sector
    from .tools import child_env

    staging = plan.staging or ""
    image = plan.media_set.primary
    if not staging or not os.path.isdir(staging):
        return False, "Zwischenspeicher fehlt"
    if not binary:
        return False, "cdirip fehlt"
    done = subprocess.run(
        [binary, image, "-info"],
        capture_output=True,
        text=True,
        errors="replace",
        stdin=subprocess.DEVNULL,
        timeout=600.0,
        env=child_env(),
    )
    tracks: list[tuple[int, int, str, str]] = []
    for line in (done.stdout or "").splitlines():
        match = re.search(r"Track:\s*(\d+)\s+Type:\s*(\S+)\s+Size:\s*(\d+)\s+LBA:\s*(\d+)", line)
        if match:
            tracks.append((int(match.group(1)), int(match.group(4)), int(match.group(3)), match.group(2)))
    if not tracks:
        return False, "cdirip liefert keine Spurdaten"
    out_dir = os.path.dirname(plan.output) or "."
    os.makedirs(out_dir, exist_ok=True)
    stem = os.path.basename(plan.output)
    if stem.lower().endswith(".gdi"):
        stem = stem[:-4]
    # GDEMU/MODE kommen mit Leerzeichen in Spurdateien schlecht zurecht
    stem = stem.replace(" ", "_")
    lines = [str(len(tracks))]
    for number, lba, sectors, kind in tracks:
        is_data = "Mode" in kind or "ISO" in kind
        suffix = ".bin" if is_data else ".raw"
        source = os.path.join(staging, f"tdata{number:02d}.bin")
        if not is_data:
            alt = os.path.join(staging, f"tdata{number:02d}.raw")
            source = alt if os.path.isfile(alt) else source
        if not os.path.isfile(source):
            return False, f"Spur {number} fehlt in {staging}"
        target = os.path.join(out_dir, f"{stem}_track{number:02d}{suffix}")
        if is_data:
            source_size = os.path.getsize(source)
            if source_size % 2336:
                return False, f"Spur {number}: {source_size} Bytes sind kein Vielfaches von 2336"
            total = source_size // 2336
            with open(source, "rb") as src, open(target, "wb") as dst:
                for index in range(total):
                    block = src.read(2336)
                    dst.write(sector.mode2_raw(block, lba + index))
            lines.append(f"{number} {lba} 4 2352 {os.path.basename(target)} 0")
        else:
            # Audio: roh und in Disc-Reihenfolge (MSB first) übernehmen
            size = os.path.getsize(source)
            with open(source, "rb") as src, open(target, "wb") as dst:
                while True:
                    block = src.read(8 * 1024 * 1024)
                    if not block:
                        break
                    dst.write(block)
            lines.append(f"{number} {lba} 0 2352 {os.path.basename(target)} 0")
            log(trf("  Spur {number}: {size} Bytes Audio übernommen", number=number, size=size))
    with open(plan.output, "w", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")
    return True, f"GDI mit {len(tracks)} Spuren geschrieben"


def move_split_parts(plan, binary: str | None, progress, log) -> tuple[bool, str]:
    """Von splitps3iso erzeugte Teile ins Ziel verschieben (gleiche Platte = Umbenennen)."""
    copy = plan.staging or ""
    if not copy or not os.path.isfile(copy):
        return False, "Zwischenkopie fehlt"
    # Bewusst kein glob: Dateinamen wie "Gross [BLES09999].iso" enthalten
    # eckige Klammern, die glob als Zeichenklasse liest.
    folder = os.path.dirname(copy) or "."
    prefix = os.path.basename(copy) + "."
    try:
        parts = sorted(
            os.path.join(folder, name)
            for name in os.listdir(folder)
            if name.startswith(prefix) and os.path.isfile(os.path.join(folder, name))
        )
    except OSError as exc:
        return False, f"Zwischenspeicher nicht lesbar: {exc}"
    if not parts:
        return False, "splitps3iso hat keine Teile erzeugt"
    os.makedirs(plan.output, exist_ok=True)
    moved = 0
    for part in parts:
        dest = os.path.join(plan.output, os.path.basename(part))
        try:
            shutil.move(part, dest)
        except OSError as exc:
            return False, f"Teil {os.path.basename(part)} nicht verschiebbar: {exc}"
        moved += 1
        log(f"  {os.path.basename(part)} → {dest}")
    return True, f"{moved} Teile nach {plan.output} verschoben"


def _cue_tracks(cue_path: str) -> list[tuple[str, int]]:
    """[(BIN, Frame-Größe)] aus einer CUE — 2352 roh oder 2048 bei MODE1/2048."""
    tracks: list[tuple[str, int]] = []
    folder = os.path.dirname(os.path.abspath(cue_path))
    with open(cue_path, encoding="utf-8", errors="replace") as handle:
        for line in handle:
            upper = line.strip().upper()
            if upper.startswith("FILE"):
                try:
                    name = line.split('"')[1]
                except IndexError:
                    continue
                tracks.append((os.path.join(folder, name), 2352))
            elif upper.startswith("TRACK") and tracks:
                fields = line.split()
                mode = fields[2].upper() if len(fields) > 2 else ""
                if mode.endswith("/2048"):
                    tracks[-1] = (tracks[-1][0], 2048)
    return tracks


def _cue_to_iso(cue_path: str, out_path: str, progress, log, total: int = 0, skip: int = 0) -> int:
    """CUE/BIN ohne chdman in ein ISO9660-Image umsetzen (Sektoren auf 2048 kürzen)."""
    tracks = _cue_tracks(cue_path)
    if not tracks:
        raise ValueError("CUE nennt keine Datei")
    done = [0]
    written = 0
    with open(out_path, "wb") as handle:
        out = _Buffered(handle)
        for path, frame in tracks:
            if not os.path.isfile(path):
                raise FileNotFoundError(os.path.basename(path))
            written += _convert_bin(path, out, progress, done, total, skip=skip, frame=frame)
            skip = 0
        out.flush()
    if written == 0:
        raise ValueError("keine Datensektoren gefunden")
    return written


def cue_to_iso(plan, binary: str | None, progress, log) -> tuple[bool, str]:
    """CUE/BIN (aus dem Satz oder dem Zwischenspeicher) als ISO schreiben."""
    source = plan.media_set.primary
    cue = ""
    if plan.staging and os.path.isdir(plan.staging):
        found = sorted(glob.glob(os.path.join(plan.staging, "*.cue")))
        cue = found[0] if found else ""
    if not cue and source.lower().endswith(".cue"):
        cue = source
    if not cue or not os.path.isfile(cue):
        return False, "keine CUE gefunden"
    total = 0
    try:
        info = chdread.header(source) if source.lower().endswith(".chd") else {}
        if info:
            total = (int(info.get("logical") or 0) + 2447) // 2448
    except (OSError, ValueError):
        total = 0
    log(trf("  setze {cue} in ein ISO um", cue=os.path.basename(cue)))
    try:
        written = _cue_to_iso(cue, plan.output, progress, log, total)
    except (OSError, ValueError) as exc:
        return False, f"Umsetzen fehlgeschlagen: {exc}"
    if progress:
        progress(1.0)
    return True, f"ISO mit {written} Sektoren"


def iso_to_mode1cue(plan, binary: str | None, progress, log) -> tuple[bool, str]:
    """ISO (2048 Byte je Sektor) zu CUE + BIN mit MODE1-Rohsektoren umbauen.

    Für die Prüfbytes gilt dasselbe wie beim PS1-EBOOT: EDC und ECC werden
    berechnet, nicht genullt — sonst wäre das Ergebnis kein gültiger Rohsektor.
    """
    from . import sector

    source = plan.media_set.primary
    if not os.path.isfile(source):
        return False, "Quelldatei fehlt"
    size = os.path.getsize(source)
    if size % sector.USER:
        return False, f"ISO-Größe {size} ist kein Vielfaches von {sector.USER}"
    total = size // sector.USER
    bin_path = os.path.splitext(plan.output)[0] + ".bin"
    log(trf("  schreibe {count} MODE1/2352-Sektoren nach {name}", count=total, name=os.path.basename(bin_path)))
    buffer = bytearray()
    written = 0
    try:
        with open(source, "rb") as src, open(bin_path, "wb") as dst:
            for lba in range(total):
                payload = src.read(sector.USER)
                if len(payload) < sector.USER:
                    break
                buffer += sector.mode1(payload, lba)
                written += 1
                if len(buffer) >= 8 * 1024 * 1024:
                    dst.write(bytes(buffer))
                    buffer.clear()
                if progress and lba % 256 == 0 and total:
                    progress(min(0.99, lba / total))
            if buffer:
                dst.write(bytes(buffer))
        with open(plan.output, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(
                f'FILE "{os.path.basename(bin_path)}" BINARY\n  TRACK 01 MODE1/2352\n'
                "    INDEX 01 00:00:00\n"
            )
    except OSError as exc:
        return False, f"Schreiben fehlgeschlagen: {exc}"
    if progress:
        progress(1.0)
    return True, f"{written} Rohsektoren (MODE1/2352) geschrieben"


def _cache_dir() -> str:
    base = cache_base()
    folder = os.path.join(base, "chain")
    try:
        os.makedirs(folder, exist_ok=True)
    except OSError:
        folder = tempfile.gettempdir()
    return folder


def _deliver(local: str, target: str, progress, log) -> int:
    """Fertige Datei ans Ziel bringen: umbenennen, sonst in großen Blöcken kopieren."""
    folder = os.path.dirname(os.path.abspath(target)) or "."
    os.makedirs(folder, exist_ok=True)
    if os.path.dirname(os.path.abspath(local)) == folder:
        try:
            os.replace(local, target)
            return os.path.getsize(target)
        except OSError:
            pass
    size = os.path.getsize(local)
    log(trf("  schreibe {size} MB ans Ziel", size=f"{size / 2**20:.1f}"))
    copied = 0
    with open(local, "rb") as src, open(target, "wb") as dst:
        while True:
            block = src.read(8 * 1024 * 1024)
            if not block:
                break
            dst.write(block)
            copied += len(block)
            if progress and size:
                progress(min(0.99, 0.85 + 0.15 * copied / size))
    if copied != size:
        raise OSError(f"Kopie unvollständig: {copied} von {size} Bytes")
    return copied


def chd_to_iso(plan, binary: str | None, progress, log) -> tuple[bool, str]:
    """Convert a CD-container CHD into an ISO9660 image.

    Gearbeitet wird im Cache (lokal): chdman schreibt ein temporäres CUE/BIN und
    die Sektoren werden dort in großen Blöcken umgesetzt. Erst das fertige ISO
    geht ans Ziel — direkt auf eine Freigabe geschrieben wäre es sonst ein
    Schreibzugriff pro 2-KB-Sektor, was bei einer CD eine Viertelstunde dauert.
    """
    source = plan.media_set.primary
    target = plan.staging or plan.output
    info = chdread.header(source) or {}
    try:
        probe = chdread.read_iso_range(source, 16, 1)
    except Exception:  # noqa: BLE001 - fall back to the real conversion
        probe = b""
    if probe and probe[1:6] not in (b"CD001", b"BEA01"):
        return False, (
            "Datenspur enthält kein ISO9660/UDF-Dateisystem (z. B. PC Engine CD, 3DO OperaFS, "
            "CD-i CD-RTOS) — bitte Ausgabe CUE + BIN wählen"
        )
    total = (info.get("logical", 0) + 2447) // 2448
    tmp = tempfile.mkdtemp(prefix=".iso-", dir=_cache_dir())
    local = os.path.join(tmp, "image.iso")
    try:
        cue = os.path.join(tmp, "track.cue")
        done = [0]
        outer = progress
        origin = source

        def inner(fraction: float) -> None:
            if outer:
                outer(min(0.84, 0.25 + fraction * 0.59))

        if binary:
            log(tr("  entpacke mit chdman nach CUE/BIN (im Cache)"))
            result = subprocess.run(
                [binary, "extractcd", "-i", origin, "-o", cue, "-f"],
                capture_output=True,
                text=True,
                errors="replace",
                env=child_env(),
            )
            if result.returncode != 0:
                log(tr("  chdman extractcd fehlgeschlagen: ") + (result.stdout or result.stderr or "")[-200:])
                binary = None
        if not binary:
            log(tr("  lese die Hunks direkt"))
            written = chdread.write_iso(origin, local, progress=inner, log=log)
            _deliver(local, target, progress, log)
            if progress:
                progress(1.0)
            return True, f"ISO mit {written} Sektoren"

        try:
            skip, track_type, track_count = chdread.data_track_start(origin)
        except (OSError, ValueError):
            skip, track_type, track_count = 0, "", 0
        if skip > 0:
            log(trf("  Daten-Track beginnt bei Frame {frame} ({count} Tracks) — überspringe Audio-Davor", frame=skip, count=track_count))
        try:
            written = _cue_to_iso(cue, local, inner, log, total, skip)
        except (OSError, ValueError) as exc:
            return False, f"Umsetzen fehlgeschlagen: {exc}"
        if written == 0:
            return False, "keine Datensektoren gefunden"
        _deliver(local, target, progress, log)
        if progress:
            progress(1.0)
        return True, f"ISO mit {written} Sektoren"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------------------
# Steckmodul-Ordnungen (Nintendo 64 und Atari Jaguar) und ROM → Archiv
# ---------------------------------------------------------------------------
# Wie die logischen Bytes eines 4-Byte-Worts in der Datei liegen:
#   z64 / j64 = big endian        a b c d
#   v64 / jag = 16-Bit getauscht  b a d c   (.v64 Dr. V64, .jag Flashkarten)
#   n64       = little endian     d c b a
ROM_LAYOUTS = {
    "z64": (0, 1, 2, 3),
    "v64": (1, 0, 3, 2),
    "n64": (3, 2, 1, 0),
    "j64": (0, 1, 2, 3),
    "jag": (1, 0, 3, 2),
}
ORDER_CHUNK = 4 * 1024 * 1024  # Vielfaches von 4, sonst zerreißen die Wörter


def rom_permutation(source: str, target: str) -> tuple[int, int, int, int]:
    """Byte-Positionen für die Umwandlung ``source`` → ``target``.

    ``layout[order][i]`` ist die Dateiposition des logischen Bytes ``i``; für das
    Zielbyte an Position ``j`` gilt deshalb ``source[layout[source][logisch]]``.
    """
    if source not in ROM_LAYOUTS or target not in ROM_LAYOUTS:
        raise ValueError(f"unbekannte ROM-Ordnung: {source} → {target}")
    src = ROM_LAYOUTS[source]
    dst = ROM_LAYOUTS[target]
    inverse = {position: logical for logical, position in enumerate(dst)}
    return tuple(src[inverse[j]] for j in range(4))


def byte_order_convert(plan, binary: str | None, progress, log) -> tuple[bool, str]:
    """ROM byteweise in die gewünschte Ordnung umschreiben (kein Neupacken)."""
    source = plan.media_set.primary
    target = plan.output
    if not os.path.isfile(source):
        return False, "Quelldatei fehlt"
    src_order = str(plan.options.get("source_order") or "")
    dst_order = str(plan.options.get("rom_order") or plan.options.get("n64_order") or "")
    if not src_order or not dst_order:
        return False, "Bytereihenfolge nicht bestimmbar"
    perm = rom_permutation(src_order, dst_order)
    size = os.path.getsize(source)
    if size % 4:
        log(trf("  Warnung: {size} Bytes sind kein Vielfaches von 4 — die letzten {rest} bleiben roh", size=size, rest=size % 4))
    os.makedirs(os.path.dirname(os.path.abspath(target)) or ".", exist_ok=True)
    log(f"  {src_order} → {dst_order}, {size / 2**20:.1f} MB")
    done = 0
    with open(source, "rb") as src, open(target, "wb") as dst:
        while True:
            chunk = src.read(ORDER_CHUNK)
            if not chunk:
                break
            if len(chunk) % 4:
                head, rest = chunk[: len(chunk) - len(chunk) % 4], chunk[len(chunk) - len(chunk) % 4 :]
            else:
                head, rest = chunk, b""
            out = bytearray(len(head))
            for index, take in enumerate(perm):
                out[index::4] = head[take::4]
            dst.write(bytes(out))
            if rest:
                dst.write(rest)
            done += len(chunk)
            if progress:
                progress(min(0.99, done / size) if size else 1.0)
    if progress:
        progress(1.0)
    return True, f"{size} Bytes in {dst_order}-Ordnung geschrieben"


GENESIS_FORMATS = (".md", ".gen", ".smd", ".bin", ".32x")
SMD_HEADER = 512
SMD_BLOCK = 16384  # 16 KB; je Block stehen die geraden Bytes vorn, die ungeraden hinten


def smd_header(payload_size: int) -> bytes:
    """512-Byte-Kopf eines SMD-Abbilds (Anzahl 16-KB-Blöcke, 0x03 als Kennung, 0xAA/0xBB)."""
    kopf = bytearray(SMD_HEADER)
    bloecke = payload_size // SMD_BLOCK
    kopf[0] = bloecke if 0 < bloecke <= 255 else 0  # 0 = mehr als 255 Blöcke
    kopf[1] = 0x03
    kopf[2] = 0x00  # letzter/ einziger Teil
    kopf[8] = 0xAA
    kopf[9] = 0xBB
    return bytes(kopf)


def smd_interleave(block: bytes) -> bytes:
    """Rohblock → SMD: gerade Bytes in die erste Hälfte, ungerade in die zweite."""
    if len(block) % 2:
        raise ValueError("ungerade Blocklänge")
    half = len(block) // 2
    out = bytearray(len(block))
    out[:half] = block[0::2]
    out[half:] = block[1::2]
    return bytes(out)


def smd_deinterleave(block: bytes) -> bytes:
    """SMD-Block → Rohdaten (Umkehrung von :func:`smd_interleave`)."""
    if len(block) % 2:
        raise ValueError("ungerade Blocklänge")
    half = len(block) // 2
    out = bytearray(len(block))
    out[0::2] = block[:half]
    out[1::2] = block[half:]
    return bytes(out)


def genesis_smd_header_size(path: str) -> int:
    """512, wenn die Datei ein SMD mit Kopf ist (Größe endet auf …512), sonst 0."""
    size = os.path.getsize(path)
    return SMD_HEADER if size > SMD_HEADER and size % SMD_BLOCK == SMD_HEADER else 0


def genesis_convert(plan, binary: str | None, progress, log) -> tuple[bool, str]:
    """Mega-Drive-ROM auf eine andere Endung bringen.

    ``.md``/``.gen`` sind dasselbe Rohabbild (nur die Endung unterscheidet), ``.smd`` ist das
    Format des Super Magic Drive: 512-Byte-Kopf und je 16 KB Block die geraden Bytes vorn.
    """
    source = plan.media_set.primary
    target = plan.output
    if not os.path.isfile(source):
        return False, "Quelldatei fehlt"
    src_suffix = os.path.splitext(source)[1].lower()
    dst_suffix = os.path.splitext(target)[1].lower()
    if dst_suffix not in GENESIS_FORMATS:
        return False, f"Zielendung {dst_suffix} ist kein Mega-Drive-Format"
    src_head = genesis_smd_header_size(source) if src_suffix == ".smd" else 0
    payload = os.path.getsize(source) - src_head
    if dst_suffix == ".smd" and payload % SMD_BLOCK:
        log(trf("  Hinweis: {rest} Byte passen in keinen 16-KB-Block — Rest bleibt roh", rest=payload % SMD_BLOCK))
    log(
        trf(
            "  {src} → {dst}: {payload} MB Nutzdaten, SMD-Kopf {head} Byte",
            src=src_suffix, dst=dst_suffix, payload=f"{payload / 2**20:.2f}", head=src_head,
        )
    )

    def umstellen(block: bytes) -> bytes:
        if src_suffix == ".smd" and len(block) % 2 == 0:
            block = smd_deinterleave(block)
        if dst_suffix == ".smd" and len(block) % 2 == 0:
            block = smd_interleave(block)
        return block

    copy_blocks(
        source,
        target,
        chunk=SMD_BLOCK,
        skip_source=src_head,
        prefix=smd_header(payload) if dst_suffix == ".smd" else b"",
        transform=umstellen,
        progress=progress,
        total=payload,
    )
    return True, f"{payload} Byte Nutzdaten geschrieben ({dst_suffix})"


SNES_FORMATS = (".sfc", ".smc", ".snes")
COPY_CHUNK = 4 * 1024 * 1024


def snes_convert(plan, binary: str | None, progress, log) -> tuple[bool, str]:
    """SNES-ROM auf eine andere Endung bringen — Kopierkopf passend anlegen oder entfernen.

    ``.sfc``/``.snes`` sind kopfkopf-frei (NoIntro-Standard), ``.smc`` trägt den
    512-Byte-Kopierkopf alter Diskettenstationen. Der Nutzdatenstrom bleibt in allen
    drei Fällen bytegleich; nur der Kopf wird vorangestellt bzw. abgeschnitten.
    """
    from .detect import snes_header_size

    source = plan.media_set.primary
    target = plan.output
    if not os.path.isfile(source):
        return False, "Quelldatei fehlt"
    src_suffix = os.path.splitext(source)[1].lower()
    dst_suffix = os.path.splitext(target)[1].lower()
    if dst_suffix not in SNES_FORMATS:
        return False, f"Zielendung {dst_suffix} ist kein SNES-Format"
    size = os.path.getsize(source)
    src_head = snes_header_size(size)
    dst_head = 512 if dst_suffix == ".smc" else 0
    payload = size - src_head
    log(
        trf(
            "  {src} → {dst}: Nutzdaten {payload} MB, Kopierkopf {head} → {head_new} Byte",
            src=src_suffix, dst=dst_suffix, payload=f"{payload / 2**20:.2f}", head=src_head, head_new=dst_head,
        )
    )
    copy_blocks(
        source,
        target,
        skip_source=src_head,
        prefix=b"\x00" * dst_head,
        progress=progress,
        total=payload,
    )
    return True, f"{payload} Byte Nutzdaten geschrieben ({dst_suffix}, Kopf {dst_head})"


def rom_pack(plan, binary: str | None, progress, log) -> tuple[bool, str]:
    """ROM in ein Archiv packen — ZIP intern, 7z über das mitgelieferte 7-Zip.

    Ziel ist ein Archiv mit **einem** Mitglied und dem Dateinamen der Quelle
    (NoIntro-Form). Bei 7z läuft der Aufruf im Quellordner mit nur dem Dateinamen,
    damit Pfade mit Doppelpunkt (gvfs/SMB) gar nicht erst in die Argumente geraten.
    """
    import zipfile

    source = plan.media_set.primary
    target = plan.output
    if not os.path.isfile(source):
        return False, "Quelldatei fehlt"
    compression = str(plan.options.get("compression") or "")
    schnell = "schnell" in compression.lower() or "ohne" in compression.lower()
    size = os.path.getsize(source)
    name = os.path.basename(source)
    os.makedirs(os.path.dirname(os.path.abspath(target)) or ".", exist_ok=True)
    if target.lower().endswith(".7z"):
        from .tools import default_path

        seven = binary or default_path("7z")
        if not seven:
            return False, "7-Zip fehlt (install.sh --tools 7z)"
        level = "0" if schnell else "9"
        log(trf("  packe {name} ({size} MB) als 7z, Stufe {level}", name=name, size=f"{size / 2**20:.1f}", level=level))
        if os.path.exists(target):
            os.unlink(target)
        argv = [seven, "a", f"-mx={level}", "-bb0", "-bsp1", target, name]
        try:
            done = subprocess.run(
                argv,
                cwd=os.path.dirname(os.path.abspath(source)) or ".",
                capture_output=True,
                text=True,
                errors="replace",
                stdin=subprocess.DEVNULL,
                env=child_env(),
            )
        except OSError as exc:
            return False, f"7-Zip nicht startbar: {exc}"
        if done.returncode != 0 or not os.path.isfile(target):
            text = ((done.stderr or "") + (done.stdout or "")).strip().splitlines()
            return False, "7-Zip: " + (text[-1] if text else f"Exit {done.returncode}")
        if progress:
            progress(1.0)
        return True, f"7z mit {size} Bytes Inhalt ({os.path.getsize(target)} Bytes Datei)"

    method = zipfile.ZIP_STORED if schnell else zipfile.ZIP_DEFLATED
    log(
        trf(
            "  packe {name} ({size} MB) als ZIP, {method}",
            name=name,
            size=f"{size / 2**20:.1f}",
            method=tr("ohne Kompression") if schnell else "Deflate",
        )
    )
    written = 0
    with zipfile.ZipFile(target, "w", method, compresslevel=9 if method == zipfile.ZIP_DEFLATED else None) as archive:
        with open(source, "rb") as handle:
            with archive.open(name, "w") as member:
                while True:
                    chunk = handle.read(4 * 1024 * 1024)
                    if not chunk:
                        break
                    member.write(chunk)
                    written += len(chunk)
                    if progress:
                        progress(min(0.99, written / size) if size else 1.0)
    if progress:
        progress(1.0)
    return True, f"ZIP mit {written} Bytes Inhalt ({os.path.getsize(target)} Bytes Datei)"
