"""PS3 EBOOT.BIN: read the SELF header and pick the matching disc key.

Nothing here decrypts or writes anything. Measurement only: the SELF header is
plaintext, so the tool can tell whether an image still carries an encrypted
boot executable, and whether a ``.dkey`` file for that title exists.

Facts taken from a real retail image (``Aliens Colonial Marines [BLES01455]``):
``PS3_GAME/USRDIR/EBOOT.BIN`` is a 23 553 920 byte SELF, magic ``SCE\\0``,
version 2, flags 0x001c. The SELF header keeps a plaintext ELF header inside
itself: at 0x20 sits a count (3), then the offsets of the ELF header, the
program headers and the section headers, each relative to 0x20. For this image
that lands on 0x90, where ``\\x7fELF`` follows (64-bit, big-endian,
machine 0x15 = PowerPC64). The ELF payload itself is encrypted.
"""

from __future__ import annotations

import re
import os
import struct
from dataclasses import dataclass

SECTOR = 2048
SELF_MAGIC = b"SCE\0"
ELF_MAGIC = b"\x7fELF"
EBOOT_NAME = "EBOOT.BIN"
KEY_SUFFIX = ".dkey"
KEY_HEX_LEN = 32

ELF_MACHINES = {0x14: "PowerPC", 0x15: "PowerPC64", 0x3E: "x86-64", 0x28: "ARM", 0xB7: "AArch64"}


@dataclass
class EbootInfo:
    """What can be read without a key."""

    path: str = ""
    size: int = 0
    kind: str = "unbekannt"  # self | elf | cipher | unbekannt
    version: int = 0
    flags: int = 0
    elf_class: int = 0
    elf_machine: int = 0
    elf_entry: int = 0
    encrypted: bool = False
    note: str = ""

    @property
    def encrypted_label(self) -> str:
        if self.kind == "self":
            return "verschlüsselt (SELF)"
        if self.kind == "elf":
            return "bereits entschlüsselt (ELF)"
        if self.kind == "cipher":
            return "verschlüsselt (Ciphertext)"
        return "unbekannt"


def parse_self(block: bytes, path: str = "", size: int = 0) -> EbootInfo:
    """Read the header out of the first sectors of an EBOOT (no I/O, testable)."""
    info = EbootInfo(path=path, size=size)
    if len(block) < 0x40:
        info.note = "Datei zu kurz für einen SELF-Kopf"
        return info
    magic = block[:4]
    if magic == ELF_MAGIC:
        info.kind = "elf"
        info.encrypted = False
        info.elf_class = block[4]
        info.elf_machine, = struct.unpack(">H", block[0x12:0x14])
        if block[4] == 2:
            fmt = "<Q" if block[5] == 1 else ">Q"
            info.elf_entry, = struct.unpack(fmt, block[0x18:0x20])
        else:
            fmt = "<I" if block[5] == 1 else ">I"
            info.elf_entry, = struct.unpack(fmt, block[0x18:0x1C])
        info.note = "ELF-Kopf direkt am Dateianfang"
        return info
    if magic != SELF_MAGIC:
        if not any(block[:32]):
            info.note = "kein SELF-/ELF-Kopf (Datei beginnt mit Nullen)"
            return info
        # Bei einem verschlüsselten Image liegt hier Ciphertext: der ISO9660-Baum ist
        # lesbar, der Dateiinhalt nicht. Das ist der Fall, den PS3Dec auflöst.
        info.kind = "cipher"
        info.encrypted = True
        info.note = "kein SELF-/ELF-Kopf — Ciphertext, ISO ist verschlüsselt"
        return info

    info.kind = "self"
    info.encrypted = True
    info.version, = struct.unpack(">I", block[4:8])
    info.flags, = struct.unpack(">H", block[8:10])

    # Die Zahl bei 0x20 nennt, wie viele Kopfbereiche folgen; 0x28 nennt den
    # ersten davon relativ zu 0x20. Dort steht der noch unverschlüsselte ELF-Kopf.
    elf_at = 0
    try:
        offsets = [struct.unpack(">Q", block[pos:pos + 8])[0] for pos in (0x28, 0x30, 0x38)]
        elf_at = 0x20 + offsets[0]
    except struct.error:
        info.note = "ELF-Kopf-Zeiger nicht lesbar"
        return info
    if not 0x40 <= elf_at <= len(block) - 0x40:
        info.note = f"ELF-Kopf-Zeiger 0x{elf_at:x} liegt außerhalb der gelesenen Bytes"
        return info
    if block[elf_at:elf_at + 4] != ELF_MAGIC:
        info.note = "an der erwarteten Stelle steht kein ELF-Kopf"
        return info
    info.elf_class = block[elf_at + 4]
    wide = block[elf_at + 5] == 2
    if wide:
        info.elf_machine, = struct.unpack(">H", block[elf_at + 0x12:elf_at + 0x14])
        info.elf_entry, = struct.unpack(">Q", block[elf_at + 0x18:elf_at + 0x20])
    else:
        info.elf_machine, = struct.unpack("<H", block[elf_at + 0x12:elf_at + 0x14])
        info.elf_entry, = struct.unpack("<I", block[elf_at + 0x18:elf_at + 0x1C])
    info.note = "SELF-Kopf gelesen, Nutzdaten verschlüsselt"
    return info


def read_eboot(read, extent: int = 0, size: int = 0, path: str = "") -> EbootInfo:
    """``read(lba, count) -> bytes`` — der Sektorleser aus ``inspect``."""
    try:
        block = read(extent, 2)
    except Exception as error:  # noqa: BLE001 - Leser kann je Format scheitern
        return EbootInfo(path=path, size=size, note=f"nicht lesbar: {error}")
    return parse_self(block, path=path, size=size)


def read_sfo_title(read, extent: int, size: int) -> str | None:
    """Titel aus ``PS3_GAME/PARAM.SFO`` (gleiches Format wie im PBP)."""
    from . import pbp

    if size <= 0 or size > 0x10000:
        return None
    try:
        blocks = (size + SECTOR - 1) // SECTOR
        data = read(extent, blocks)[:size]
        entries = pbp._sfo_entries(data)
    except (OSError, ValueError, struct.error):
        return None
    for entry in entries:
        if entry["key"] == "TITLE":
            return str(entry["value"])
    return None


def probe_image(path: str, key_dir: str = "") -> tuple[EbootInfo | None, str]:
    """EBOOT eines PS3-Images prüfen, ohne etwas zu entpacken.

    Rückgabe: (Kopf oder None, Textzeile für den Verlauf).
    """
    from . import inspect as insp

    try:
        read = insp.sector_reader(path)
        entries = insp.walk_records(read)
    except (OSError, ValueError) as error:
        return None, f"{os.path.basename(path)}: nicht lesbar ({error})"
    if not entries:
        return None, f"{os.path.basename(path)}: kein ISO9660-Verzeichnis gefunden"
    eboot = sfo = None
    for entry_path, is_dir, extent, size in entries:
        # ISO9660 hängt ";1" an den Dateinamen — beim Vergleich abschneiden
        bare = entry_path.split(";", 1)[0].upper()
        if is_dir:
            continue
        if eboot is None and bare.endswith(EBOOT_NAME):
            eboot = (entry_path, extent, size)
        elif sfo is None and bare.endswith("PARAM.SFO"):
            sfo = (entry_path, extent, size)
    if eboot is None:
        return None, f"{os.path.basename(path)}: kein {EBOOT_NAME} im Verzeichnisbaum"
    info = read_eboot(read, eboot[1], eboot[2], eboot[0])
    # Der Titel aus PARAM.SFO ist die bessere Grundlage für die Schlüsselsuche:
    # Dateinamen sind gekürzt ("ArcaniA"), der SFO-Titel nicht.
    title = read_sfo_title(read, sfo[1], sfo[2]) if sfo else None
    key_file, others = match_key(
        title or os.path.basename(path), key_dir, region_hint=os.path.basename(path)
    )
    text = describe(info, key_file, key_count=len(key_files(key_dir)))
    if title and key_title(title) != key_title(path):
        text += f" · Titel laut PARAM.SFO: {title}"
    if others:
        text += f" · weitere Kandidaten: {len(others)}"
    return info, text


def describe(info: EbootInfo, key_file: str | None = None, key_count: int = 0) -> str:
    """Eine Zeile für den Verlauf."""
    if info.kind == "unbekannt":
        return f"{os.path.basename(info.path) or 'EBOOT'}: {info.note or 'nicht erkennbar'}"
    parts = [f"{os.path.basename(info.path) or 'EBOOT'}: {info.encrypted_label}"]
    if info.size:
        parts.append(f"{info.size} Byte")
    if info.kind == "self":
        parts.append(f"SELF v{info.version}, Flags 0x{info.flags:04x}")
    if info.elf_machine:
        parts.append(
            f"ELF {ELF_MACHINES.get(info.elf_machine, hex(info.elf_machine))}"
            f"{', 64 Bit' if info.elf_class == 2 else ''}"
        )
    if info.kind == "self":
        if key_file:
            parts.append(f"Schlüssel: {os.path.basename(key_file)}")
        elif key_count:
            parts.append(f"kein passender Schlüssel in {key_count} Dateien")
        else:
            parts.append("kein Schlüsselordner eingestellt")
    if info.note:
        parts.append(info.note)
    return " · ".join(parts)


# ---------------------------------------------------------------------------
# Schlüsseldateien: Redump verteilt die Disc-Keys als .dkey (32 Hexzeichen)
# ---------------------------------------------------------------------------
def key_title(name: str) -> str:
    """Titel ohne Regions- und Kennungsanhängsel, kleingeschrieben.

    Die Endung wird zuerst entfernt: ``splitext`` auf ``"Aliens vs. Predator "``
    würde sonst ``". Predator "`` als Endung ansehen und den Titel zerschneiden.
    """
    base = os.path.basename(name)
    stem, extension = os.path.splitext(base)
    if extension.lower() in (".iso", ".dkey", ".bin", ".cue", ".img"):
        base = stem
    for cut in ("(", "["):
        base = base.split(cut, 1)[0]
    cleaned = []
    for character in base.lower():
        cleaned.append(character if character.isalnum() or character == " " else " ")
    return " ".join("".join(cleaned).split())


def key_value(path: str) -> str | None:
    """Die 32 Hexzeichen einer .dkey-Datei, oder None."""
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            text = handle.read(4096).strip()
    except OSError:
        return None
    if text[:2].lower() == "0x":
        text = text[2:]
    text = "".join(text.split())
    if len(text) != KEY_HEX_LEN or any(c not in "0123456789abcdefABCDEF" for c in text):
        return None
    return text.lower()


def key_files(folder: str) -> list[str]:
    if not folder or not os.path.isdir(folder):
        return []
    try:
        return sorted(
            os.path.join(folder, name)
            for name in os.listdir(folder)
            if name.lower().endswith(KEY_SUFFIX)
        )
    except OSError:
        return []


# Regionen, Fassungen und Disc-Kennungen: der Schlüssel muss zum Datenträger passen,
# nicht zur Sprachvorliebe. "BLES" ist Europa, "BLUS" Amerika, "BLJM/BLJS" Japan,
# "BLKS" Korea.
REGION_WOERTER = {
    "europe": "europe",
    "usa": "usa",
    "us": "usa",
    "america": "usa",
    "japan": "japan",
    "korea": "korea",
    "germany": "germany",
    "deutschland": "germany",
    "australia": "australia",
    "asia": "asia",
    "france": "france",
    "italy": "italy",
    "spain": "spain",
    "netherlands": "netherlands",
    "sweden": "sweden",
    "russia": "russia",
    "china": "china",
    "taiwan": "taiwan",
    "greatest hits": "greatest hits",
    "ultimate rapture edition": "ultimate rapture edition",
    "complete edition": "complete edition",
    "2k collection": "2k collection",
}
DISC_REGION = {"bles": "europe", "blus": "usa", "bljm": "japan", "bljs": "japan", "blks": "korea"}


def _region_tags(text: str) -> set[str]:
    niedrig = text.lower()
    tags: set[str] = set()
    for wort, tag in REGION_WOERTER.items():
        if re.search(r"(?<![a-z])" + re.escape(wort) + r"(?![a-z])", niedrig):
            tags.add(tag)
    for praefix, nummer in re.findall(r"\b(bl[a-z]{2})[-_ ]?(\d{5})\b", niedrig):
        tags.add(praefix + nummer)
        region = DISC_REGION.get(praefix)
        if region:
            tags.add(region)
    return tags


def _language_tags(text: str) -> set[str]:
    tags: set[str] = set()
    for gruppe in re.findall(r"\(([^)]*)\)", text):
        for teil in gruppe.split(","):
            teil = teil.strip().lower()
            if len(teil) == 2 and teil.isalpha():
                tags.add(teil)
    return tags


def match_key(title: str, folder: str, region_hint: str = "") -> tuple[str | None, list[str]]:
    """Passende .dkey-Datei zu einem Spielnamen.

    Rückgabe: (Treffer oder None, weitere Kandidaten). Verglichen wird der Titel
    ohne Klammeranhängsel — ``Aliens Colonial Marines [BLES01455].iso`` passt auf
    ``Aliens Colonial Marines (Europe) (En,Fr).dkey``. Teilweise Übereinstimmung
    zählt nur, wenn sich die Wortmengen weitgehend decken (Jaccard ≥ 0,75), sonst
    würde ``Aliens vs Predator`` als Schlüssel für ``Aliens Colonial Marines`` gelten.
    """
    wanted = key_title(title)
    if not wanted:
        return None, []
    wanted_words = set(wanted.split())
    scored: list[tuple[float, str]] = []
    for path in key_files(folder):
        candidate = key_title(path)
        if not candidate:
            continue
        words = set(candidate.split())
        union = wanted_words | words
        score = len(wanted_words & words) / len(union) if union else 0.0
        if candidate == wanted or score >= 0.75:
            scored.append((score if candidate != wanted else 1.0, path))
    if not scored:
        return None, []
    # Bei gleichem Titel muss die Region zum Image passen — NICHT die Vorliebe des
    # Nutzers. Sonst bekam "BioShock (Europe)" den Germany-Schlüssel und das
    # Ergebnis war AES-Müll (alles geändert, aber EBOOT blieb Ciphertext).
    quelle = os.path.basename(title)
    # Der PARAM.SFO-Titel enthält keine Region ("BioShock") — dann hilft der Dateiname.
    quelle_region = _region_tags(quelle) or _region_tags(region_hint)
    quelle_sprachen = _language_tags(quelle) or _language_tags(region_hint)

    def guete(pfad: str) -> float:
        name = os.path.basename(pfad)
        region = _region_tags(name)
        sprachen = _language_tags(name)
        gleich = len(region & quelle_region)
        fremd = len(region - quelle_region)
        return gleich * 3.0 - fremd * 4.0 + 0.1 * len(sprachen & quelle_sprachen)

    if quelle_region:
        scored.sort(key=lambda pair: (-pair[0], -guete(pair[1]), _region_rank(pair[1]), pair[1]))
    else:
        # Ohne Regionsangabe im Image bleibt die Vorliebe (deutsch vor Europa vor USA)
        scored.sort(key=lambda pair: (-pair[0], _region_rank(pair[1]), pair[1]))
    best_score = scored[0][0]
    best_guete = guete(scored[0][1]) if quelle_region else 0.0
    others = [
        path
        for score, path in scored[1:]
        if score >= best_score - 0.05
        and (not quelle_region or guete(path) == best_guete)
    ]
    return scored[0][1], others


def _region_rank(path: str) -> int:
    """Vorliebe des Nutzers: deutsche Fassung vor Europa vor USA vor allem anderen."""
    name = os.path.basename(path).lower()
    if "(germany)" in name or "(deutschland)" in name:
        return 0
    if "(europe)" in name:
        return 1
    if "(usa" in name:
        return 2
    return 3
