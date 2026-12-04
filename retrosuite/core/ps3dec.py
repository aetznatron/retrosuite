"""PS3-ISO entschlüsseln — über PS3Dec, nicht über eigene Krypto.

Gemessen an ``Alpha Protocol [BLES00704].iso`` (6,4 GB, Quelle über SMB, Ziel lokal):
rund 17 MB/s, also ~6 Minuten. PS3Dec schreibt zuerst ``<name>.iso.part`` und
``<name>.iso.resume`` und benennt am Ende in ``<name>.iso`` um; der Fortschritt
lässt sich deshalb an der wachsenden ``.part``-Datei ablesen (das Werkzeug selbst
schreibt nur beim Start eine Logzeile).

Der Disc-Key kommt aus einer ``.dkey``-Datei in einem Ordner, den der Nutzer in der
Konfiguration angibt. Er wird **nicht** mitgeliefert, nicht kopiert und nicht
protokolliert; er geht als Argument an das Werkzeug (PS3Dec kennt keinen Dateiweg
für den Schlüssel).
"""

from __future__ import annotations

import ctypes
import os
import shutil
from dataclasses import dataclass

from . import ps3self
from ..plat import IS_WINDOWS

TOOL_ID = "ps3dec"
# PS3Dec schreibt in eine Arbeitsdatei mit diesem Zusatz. Danach wird das Original
# nach „<Name> (encrypted).iso“ umbenannt und die Arbeitsdatei bekommt seinen Namen.
WORK_SUFFIX = " (decrypting)"
ENCRYPTED_SUFFIX = " (encrypted)"
PART_SUFFIX = ".part"
RESUME_SUFFIX = ".resume"
MIN_FREE_FACTOR = 1.05  # etwas Luft über der Quellgröße


@dataclass
class DecryptPlan:
    source: str
    key_file: str
    key: str
    out_dir: str
    out_stem: str  # Name der Arbeitsdatei ohne .iso (so übergibt es PS3Dec mit -n)
    output: str  # Arbeitsdatei, in die PS3Dec schreibt
    part: str
    final: str = ""  # Endname: gleicher Name wie das Original
    renamed: str = ""  # nur wenn Ziel = Quellordner: neuer Name des Originals
    blocked: str = ""
    note: str = ""

    @property
    def ok(self) -> bool:
        return not self.blocked


def names(iso: str, out_dir: str) -> tuple[str, str, str]:
    """(Arbeitsdatei, Endname, neuer Name des Originals oder ``""``).

    Das Original wird nur umbenannt, wenn das Ergebnis in denselben Ordner käme —
    sonst liegt es unangetastet da und das Ergebnis trägt einfach seinen Namen.
    """
    base = os.path.basename(iso)
    stem, ext = os.path.splitext(base)
    work = os.path.join(out_dir, stem + WORK_SUFFIX + ".iso")
    final = os.path.join(out_dir, base)
    beside = os.path.dirname(iso) or "."
    same = os.path.normcase(os.path.abspath(out_dir)) == os.path.normcase(os.path.abspath(beside))
    return work, final, (encrypted_name(iso) if same else "")


def encrypted_name(iso: str) -> str:
    """Neuer Name des Originals: ``Alpha [BLES00704].iso`` → ``Alpha [BLES00704] (encrypted).iso``."""
    stem, ext = os.path.splitext(os.path.basename(iso))
    return os.path.join(os.path.dirname(iso), stem + ENCRYPTED_SUFFIX + ext)



def looks_encrypted(iso: str) -> tuple[bool, str]:
    """Ist das ISO auf Datenträgerebene verschlüsselt?

    Unterscheidung, an echten Images gemessen: bei einem verschlüsselten ISO ist der
    ISO9660-Baum noch lesbar (die Metadaten liegen in unverschlüsselten Regionen), aber
    ``EBOOT.BIN`` beginnt nicht mit ``SCE\\0`` und nicht mit ``\\x7fELF`` — es ist
    Ciphertext. Die Spieldaten solcher Images haben Entropie ≈ 7,98 Bit/Byte.
    """
    info, text = ps3self.probe_image(iso)
    if info is None:
        return False, text
    if info.kind in ("cipher", "unbekannt"):
        return True, "EBOOT.BIN ist Ciphertext — ISO ist verschlüsselt"
    return False, f"EBOOT.BIN ist lesbar ({info.encrypted_label}) — ISO ist bereits offen"


def already_open(iso: str) -> tuple[bool, str]:
    """Ist das ISO schon offen (EBOOT lesbar)? Dann gibt es nichts zu entschlüsseln.

    ``False`` heißt „nicht feststellbar" — bei unlesbaren Dateien soll die Vorprüfung
    nicht blockieren, das erledigt der Lauf selbst.
    """
    info, text = ps3self.probe_image(iso)
    if info is None:
        return False, text
    if info.kind in ("self", "elf"):
        # Kurz halten: die Zeile landet als Sperrgrund in der Warteschlange
        return True, f"EBOOT.BIN ist bereits lesbar ({info.encrypted_label})"
    return False, text


def supports_resume(path: str) -> bool:
    """Kann das Dateisystem dort Löcher stanzen?

    PS3Dec legt beim Entschlüsseln eine ``.resume``-Datei an und stanzt dafür ein
    Loch (``fallocate(PUNCH_HOLE)``). Netz-Shares (gvfs/SMB, NFS, sshfs) können das
    nicht und antworten mit ENOTSUP ("Operation not supported (os error 95)") —
    der Lauf bricht dann nach 0,2 s mit "1 ISO failed" ab. Der Test kostet eine
    Millisekunde und spart den Fehlversuch.
    """
    if IS_WINDOWS:
        return True
    probe = os.path.join(path, ".retrosuite-resume-probe")
    try:
        with open(probe, "wb") as handle:
            handle.write(b"\0" * (1 << 20))
        fd = os.open(probe, os.O_RDWR)
        try:
            libc = ctypes.CDLL("libc.so.6", use_errno=True)
            # FALLOC_FL_PUNCH_HOLE | FALLOC_FL_KEEP_SIZE
            if libc.fallocate(fd, 0x03, 0, 512 << 10) != 0:
                return False
            return True
        finally:
            os.close(fd)
    except OSError:
        return False
    finally:
        try:
            os.unlink(probe)
        except OSError:
            pass


def plan(iso: str, key_dir: str, out_dir: str, key_file: str | None = None) -> DecryptPlan:
    """Vorprüfung: Quelle, Schlüssel, Zielordner, Platz. Schreibt nichts."""
    if not out_dir:
        # "neben dem Image" ist bei Netz-Images eine Sackgasse (kein PUNCH_HOLE):
        # dann lieber lokal ablegen, statt an der Vorprüfung zu scheitern.
        beside = os.path.dirname(iso) or "."
        if not os.path.isdir(beside) or supports_resume(beside):
            out_dir = beside
        else:
            out_dir = os.path.expanduser(os.path.join("~", "PS3-entschlüsselt"))
            os.makedirs(out_dir, exist_ok=True)
    work, final, renamed = names(iso, out_dir)
    result = DecryptPlan(
        source=iso,
        key_file=key_file or "",
        key="",
        out_dir=out_dir,
        out_stem=os.path.splitext(os.path.basename(work))[0],
        output=work,
        part=work + PART_SUFFIX,
        final=final,
        renamed=renamed,
    )
    if not os.path.isfile(iso):
        result.blocked = f"Quelle nicht lesbar: {iso}"
        return result
    chosen = key_file
    if not chosen:
        chosen, others = ps3self.match_key(os.path.basename(iso), key_dir)
        result.key_file = chosen or ""
        if not chosen:
            count = len(ps3self.key_files(key_dir))
            result.blocked = (
                f"kein Schlüssel für {os.path.basename(iso)} in {count} .dkey-Dateien"
                if key_dir
                else "kein Schlüsselordner eingestellt (Konfiguration → PS3-Schlüsselordner…)"
            )
            return result
    value = ps3self.key_value(chosen)
    if not value:
        result.blocked = f"Schlüsseldatei unbrauchbar (kein Hex mit 32 Zeichen): {os.path.basename(chosen)}"
        return result
    result.key = value
    if not os.path.isdir(out_dir):
        result.blocked = f"Zielordner fehlt: {out_dir}"
        return result
    if not supports_resume(out_dir):
        result.blocked = (
            "Zielordner kann keine Sprungstellen-Datei anlegen (Netz-Share): PS3Dec "
            "bricht dort mit \"Operation not supported\" ab. Bitte einen lokalen "
            "Ordner als Ziel wählen."
        )
        return result
    for existing in (result.output, result.part):
        if os.path.exists(existing):
            result.blocked = f"Ziel existiert schon: {os.path.basename(existing)}"
            return result
    if renamed and os.path.exists(renamed):
        result.blocked = f"Ziel existiert schon: {os.path.basename(renamed)}"
        return result
    if not renamed and os.path.exists(final):
        result.blocked = f"Ziel existiert schon: {os.path.basename(final)}"
        return result
    try:
        needed = int(os.path.getsize(iso) * MIN_FREE_FACTOR)
        free = shutil.disk_usage(out_dir).free
    except OSError as error:
        result.blocked = f"Platz nicht prüfbar: {error}"
        return result
    if free < needed:
        result.blocked = (
            f"zu wenig Platz in {out_dir}: {free // (1024 ** 2)} MB frei, "
            f"{needed // (1024 ** 2)} MB nötig"
        )
        return result
    result.note = f"{os.path.basename(result.key_file)} → {os.path.basename(result.output)}"
    return result


def command(binary: str, job: DecryptPlan, threads: int = 0) -> list[str]:
    """Aufrufzeile für PS3Dec (``-s`` beendet die Rückfrage am Ende)."""
    if threads <= 0:
        threads = max(2, min(8, (os.cpu_count() or 4)))
    return [
        binary,
        job.source,
        "--dk",
        job.key,
        "-o",
        job.out_dir,
        "-n",
        job.out_stem,
        "-s",
        "-t",
        str(threads),
    ]


def progress(job: DecryptPlan) -> float | None:
    """Anteil aus der wachsenden ``.part``-Datei (0..1), ``None`` solange sie fehlt."""
    try:
        written = os.path.getsize(job.part)
        total = os.path.getsize(job.source)
    except OSError:
        return None
    if total <= 0:
        return None
    return max(0.0, min(1.0, written / total))


def cleanup(job: DecryptPlan) -> None:
    """Reste eines abgebrochenen Laufs entfernen (``.part``/``.resume``)."""
    for path in (job.part, job.part.replace(PART_SUFFIX, RESUME_SUFFIX)):
        try:
            os.remove(path)
        except OSError:
            pass


def swap(iso: str, out_dir: str) -> tuple[bool, str]:
    """Nach erfolgreichem Lauf: Original umbenennen, Arbeitsdatei auf den Originalnamen.

    Reihenfolge so gewählt, dass nie beide Dateien fehlen: erst das Original weg vom
    Namen, dann die Arbeitsdatei auf den freien Namen. Scheitert der zweite Schritt,
    bekommt das Original seinen Namen zurück.
    """
    work, final, renamed = names(iso, out_dir)
    if not os.path.isfile(work):
        return False, f"Arbeitsdatei fehlt: {os.path.basename(work)}"
    try:
        if renamed:
            os.rename(iso, renamed)
        try:
            os.rename(work, final)
        except OSError:
            if renamed:
                os.rename(renamed, iso)
            raise
    except OSError as error:
        return False, f"Umbenennen fehlgeschlagen: {error}"
    if renamed:
        return True, f"Original: {os.path.basename(renamed)} · Ergebnis: {os.path.basename(final)}"
    return True, f"Ergebnis: {os.path.basename(final)}"


def verify(job: DecryptPlan) -> tuple[bool, str]:
    """Ergebnis prüfen: Datei da, plausibel groß, keine Reste."""
    if not os.path.isfile(job.final):
        return False, f"keine Ausgabe: {os.path.basename(job.final)}"
    try:
        size = os.path.getsize(job.final)
        source = os.path.getsize(job.source if os.path.isfile(job.source) else job.renamed)
    except OSError as error:
        return False, f"Ausgabe nicht lesbar: {error}"
    if size < source * 0.9:
        return False, f"Ausgabe zu klein: {size} Byte statt ~{source} Byte"
    # PS3Dec lässt nach erfolgreichem Lauf eine .resume-Datei liegen (für spätere Läufe);
    # nur eine übrig gebliebene .part bedeutet, dass nicht fertig geschrieben wurde.
    if os.path.exists(job.part):
        return False, f"nicht fertig geschrieben: {os.path.basename(job.part)} liegt noch da"
    return True, f"{os.path.basename(job.final)} · {size} Byte"
