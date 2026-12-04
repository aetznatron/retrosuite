"""Targets and planning: turn (media set, target, options) into executable steps."""
from __future__ import annotations

import os
from dataclasses import dataclass, field, replace
import re
import shutil
import struct

from ..i18n import tr, trf
from ..plat import cache_base
from . import detect, model, verify
from .model import Option, Plan, Step, Target, human_size

BIN = "extract-xiso"

# ---------------------------------------------------------------------------
# ROM-Konvertierungen: eine Tabelle statt vier fast gleicher Blöcke
#
# Jede Familie bringt nur ihre Daten mit — Endungen, Auswahltexte, Schrittname,
# Zustandslogik. Kartenname und Auswahllisten werden daraus erzeugt, damit sie
# nicht auseinanderlaufen können (früher stand im Namen eine andere Reihenfolge
# als im Dropdown).
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class RomConvertSpec:
    target_id: str
    platforms: tuple[str, ...]
    title: str
    description: str
    step: str            # Name des internen Schritts
    action: str          # Funktion in actions.py
    verify: str          # Prüfer in verify.py
    formats: tuple[tuple[str, str], ...]   # (Endung, Text im Dropdown)
    # Gültige Endungen je Plattform; ohne Eintrag alle Endungen der Familie.
    # Beispiel 32X: nur Rohabbild-Formate (.md/.gen würden ein Mega-Drive-Modul behaupten).
    formats_by_platform: dict[str, tuple[str, ...]] = field(default_factory=dict)
    checks: tuple[str, ...] = ()            # "smd_blocks", "smd_rest", "jaguar_size"
    percent: bool = True                    # Fortschritt im internen Schritt?


ROM_CONVERTS: tuple[RomConvertSpec, ...] = (
    RomConvertSpec(
        target_id="rom_convert",
        platforms=("n64",),
        title="Konvertiere zu .z64 / .v64 / .n64",
        description="Bytereihenfolge eines Nintendo-64-ROMs ändern — Größe und Inhalt bleiben gleich",
        step="Byte-Reihenfolge umstellen",
        action="byte_order_convert",
        verify="byte_order",
        formats=(
            (".z64", ".z64 (Big-Endian, NoIntro)"),
            (".v64", ".v64 (16-Bit getauscht)"),
            (".n64", ".n64 (Little-Endian)"),
        ),
        percent=False,
    ),
    RomConvertSpec(
        target_id="jag_convert",
        platforms=("jaguar",),
        title="Konvertiere zu .j64 / .jag",
        description="Bytereihenfolge eines Jaguar-ROMs ändern — Standard (.j64) oder byte-getauscht (.jag)",
        step="Byte-Reihenfolge umstellen",
        action="byte_order_convert",
        verify="byte_order",
        formats=((".j64", ".j64 (Standard)"), (".jag", ".jag (16-Bit getauscht)")),
        checks=("jaguar_size",),
        percent=False,
    ),
    RomConvertSpec(
        target_id="snes_convert",
        platforms=("snes",),
        title="Konvertiere zu .sfc / .smc / .snes",
        description=(
            "SNES-ROM auf eine andere Endung bringen — .smc mit 512-Byte-Kopierkopf, "
            ".sfc/.snes ohne; die Nutzdaten bleiben bytegleich"
        ),
        step="Kopierkopf anpassen",
        action="snes_convert",
        verify="snes_convert",
        formats=(
            (".sfc", ".sfc (ohne Kopierkopf)"),
            (".smc", ".smc (mit 512-Byte-Kopierkopf)"),
            (".snes", ".snes (ohne Kopierkopf)"),
        ),
    ),
    RomConvertSpec(
        target_id="gen_convert",
        platforms=("genesis", "sega32x"),
        title="Konvertiere zu .md / .gen / .smd / .bin",
        description=(
            "Mega-Drive-/32X-ROM auf eine andere Endung bringen — .md/.gen/.bin sind dasselbe "
            "Rohabbild, .smd ist das verschachtelte Super-Magic-Drive-Format mit 512-Byte-Kopf"
        ),
        step="Endung und Format umstellen",
        action="genesis_convert",
        verify="genesis_convert",
        formats=(
            (".md", ".md (Rohabbild)"),
            (".gen", ".gen (Rohabbild, andere Endung)"),
            (".bin", ".bin (Rohabbild, andere Endung)"),
            (".32x", ".32x (Rohabbild, 32X-Modul)"),
            (".smd", ".smd (Super Magic Drive, verschachtelt)"),
        ),
        formats_by_platform={
            "genesis": (".md", ".gen", ".bin", ".smd"),
            "sega32x": (".32x", ".bin", ".smd"),
        },
        checks=("smd_blocks", "smd_rest"),
    ),
)

CONVERT_BY_ID: dict[str, RomConvertSpec] = {spec.target_id: spec for spec in ROM_CONVERTS}


def _allowed_suffixes(spec: RomConvertSpec, platform: str | None) -> tuple[str, ...]:
    """Zielendungen, die für eine Plattform sinnvoll sind."""
    return spec.formats_by_platform.get(platform or "", tuple(s for s, _t in spec.formats))


def _convert_target(spec: RomConvertSpec) -> Target:
    """Karte aus der Tabelle bauen — Name und Auswahl aus derselben Quelle.

    Die Zustände sind ``plattform:endung`` (``snes:sfc``, ``sega32x:bin``). Damit kann keine
    Plattform einer anderen die Auswahl verändern, und kein Zustand braucht einen Sonderfall.
    """
    texte = {suffix: text for suffix, text in spec.formats}
    label_by_state: dict[str, str] = {}
    choices_by_state: dict[str, tuple[str, ...]] = {}
    for platform in spec.platforms:
        erlaubt = _allowed_suffixes(spec, platform)
        for suffix in erlaubt:
            andere = tuple(s for s in erlaubt if s != suffix)
            if not andere:
                continue
            key = f"{platform}:{suffix.lstrip('.')}"
            choices_by_state[key] = tuple(texte[s] for s in andere)
            label_by_state[key] = "Konvertiere zu " + " / ".join(andere)
    return Target(
        id=spec.target_id,
        label=spec.title,
        description=spec.description,
        produces="ROM",
        tool=None,
        kinds=("rom",),
        platforms=spec.platforms,
        label_by_state=label_by_state,
        options=(
            Option(
                "format",
                "Ausgabe",
                "choice",
                spec.formats[0][1],
                choices=tuple(text for _suffix, text in spec.formats),
                choices_by_state=choices_by_state,
            ),
            Option("out_dir", "Zielordner (leer = neben der Quelle)", "text", ""),
        ),
    )


def _convert_targets() -> tuple[Target, ...]:
    return tuple(_convert_target(spec) for spec in ROM_CONVERTS)


TARGETS: tuple[Target, ...] = (
    Target(
        id="extract",
        label="Konvertiere zu Ordner",
        description="Image in seine Dateien auspacken",
        produces="Ordner",
        tool=BIN,
        kinds=("xiso",),
        # XISO ist ein Xbox-Format; unbekannte Ordner bleiben erlaubt (None)
        platforms=("xbox", "xbox360", None),

        options=(
            Option(
                "out_dir",
                "Zielordner (leer = neben dem Image; bei Netz-Images ~/PS3-entschlüsselt)",
                "text",
                "",
            ),
            Option("subdir", "Pro Image einen Unterordner", "bool", True),
            Option("skip_update", "Ordner $SystemUpdate überspringen (-s)", "bool", False),
        ),
    ),
    Target(
        id="create",
        label="Konvertiere zu XISO",
        description="Ordner zu einem Xbox-Image packen",
        produces="XISO",
        tool=BIN,
        kinds=("folder",),
        # XISO ist ein Xbox-Format; unbekannte Ordner bleiben erlaubt (None)
        platforms=("xbox", "xbox360", None),

        options=(
            Option("out_dir", "Zielordner (leer = neben dem Ordner)", "text", ""),
            Option("name", "Dateiname (leer = Ordnername.iso)", "text", ""),
            Option("skip_update", "Ordner $SystemUpdate überspringen (-s)", "bool", False),
            Option("disable_media_patch", "XBE-Media-Patch deaktivieren (-m)", "bool", False),
        ),
    ),
    Target(
        id="rewrite",
        label="Konvertiere zu XISO",
        description="Image neu schreiben und verkleinern: Padding (und bei der Xbox die Videopartition) fällt weg",
        produces="XISO (optimiert)",
        tool=BIN,
        kinds=("xiso",),
        platforms=("xbox", "xbox360", None),
        options=(
            Option("delete_old", "Alte Fassung (.old) nach Erfolg löschen (-D)", "bool", False),
            Option("disable_media_patch", "XBE-Media-Patch deaktivieren (-m)", "bool", False),
        ),
    ),
    Target(
        id="xiso_iso",
        label="Konvertiere zu ISO",
        description="XISO als .iso schreiben (bytegleich; ohne neu zu packen)",
        produces="ISO",
        tool=None,
        kinds=("xiso",),
        # XISO ist ein Xbox-Format; unbekannte Ordner bleiben erlaubt (None)
        platforms=("xbox", "xbox360", None),

        options=(
            Option(
                "out_dir",
                "Zielordner (leer = neben dem Image; bei Netz-Images ~/PS3-entschlüsselt)",
                "text",
                "",
            ),
        ),
    ),
    # --- declared, not implemented yet (roadmap) -------------------------
    Target(
        id="chd_cd",
        label="Konvertiere zu CHD (CD)",
        description="CUE/GDI verlustfrei komprimieren (PS1, Dreamcast, Saturn, Mega-CD, PCE)",
        produces="CHD",
        tool="chdman",
        kinds=("cue", "gdi"),
        disc_suffixes=(".cue", ".gdi"),
        options=(
            Option("compression", "Kompression", "choice", "Standard", choices=("Standard", "LZMA (cdlz, kleinste)", "Deflate (cdzl, schnell)", "FLAC (cdfl, Audio)", "Zstandard (cdzs)", "keine")),
            Option("hunk", "Hunk-Größe in Bytes (0 = automatisch)", "int", 0, minimum=0, maximum=1048576),
            Option("out_dir", "Zielordner (leer = neben der Quelle)", "text", ""),
            # CD32 ist eine Einzel-Disc-Konsole: eine Playlist hat dort nichts zu tun
            Option("playlist", "M3U-Playlist für Mehrfach-Discs anlegen", "bool", False, hide_for=("cd32", "amigacd", "jagcd")),
        ),
    ),
    Target(
        id="chd_cd_iso",
        label="Konvertiere zu CHD (CD)",
        description="ISO einer CD-Konsole verlustfrei komprimieren (PS1, Saturn, Mega-CD …)",
        produces="CHD",
        tool="chdman",
        kinds=("iso9660", "udf", "m3u"),
        disc_suffixes=(".iso",),
        # nur CD-Systeme: ein Xbox-/PSP-/PS3-ISO gehört nicht in einen CD-Container.
        # Dreamcast fehlt bewusst: eine DC-ISO verliert die Audio-Spuren, dafür
        # gibt es GDI (aus dem CHD) und cdirip für CDI.
        platforms=(
            "ps1",
            "saturn",
            "segacd",
            "pce",
            "neogeocd",
            "cd32",
            "amigacd",
            "jagcd",
            "3do",
            "cdi",
        ),
        options=(
            Option("compression", "Kompression", "choice", "Standard", choices=("Standard", "LZMA (cdlz, kleinste)", "Deflate (cdzl, schnell)", "FLAC (cdfl, Audio)", "Zstandard (cdzs)", "keine")),
            Option("hunk", "Hunk-Größe in Bytes (0 = automatisch)", "int", 0, minimum=0, maximum=1048576),
            Option("out_dir", "Zielordner (leer = neben der Quelle)", "text", ""),
        ),
    ),
    Target(
        id="chd_dvd",
        label="Konvertiere zu CHD (DVD)",
        description="DVD-ISO verlustfrei komprimieren (PS2, PSP-UMD, DVD-Systeme)",
        produces="CHD",
        tool="chdman",
        kinds=("iso9660", "udf", "m3u"),
        disc_suffixes=(".iso",),
        # Blu-ray bringt nichts, CD-Konsolen gehören in einen CD-Container, und
        # PPSSPP (PSP) liest nur ISO/CSO/ZSO - kein CHD
        exclude_platforms=(
            "ps3",
            "psp",
            "wii",
            "gamecube",
            "xbox",
            "xbox360",
            "ps1",
            "dreamcast",
            "saturn",
            "segacd",
            "pce",
            "neogeocd",
            "cd32",
            "amigacd",
            "jagcd",
            "3do",
            "cdi",
        ),
        options=(
            Option("compression", "Kompression", "choice", "Standard", choices=("Standard", "LZMA", "Deflate", "Huffman", "FLAC", "Zstandard", "keine")),
            Option("hunk", "Hunk-Größe in Bytes (0 = automatisch)", "int", 0, minimum=0, maximum=1048576),
            Option("out_dir", "Zielordner (leer = neben der Quelle)", "text", ""),
            Option("playlist", "M3U-Playlist für Mehrfach-Discs anlegen", "bool", False),
        ),
    ),
    Target(
        id="chd_extract_cd",
        label="Konvertiere zu CUE/BIN / ISO",
        description="CD-CHD als CUE + BIN oder als ISO9660-ISO ausgeben",
        produces="CUE + BIN / ISO",
        tool="chdman",
        kinds=("chd", "m3u"),
        disc_suffixes=(".chd",),
        layouts=("cd", None),  # M3U-Sätze werden pro Disc zerlegt
        label_by_platform={
            "dreamcast": "Konvertiere zu GDI / CUE+BIN",
            "saturn": "Konvertiere zu CUE + BIN",
            "segacd": "Konvertiere zu CUE + BIN",
            "pce": "Konvertiere zu CUE + BIN",
            "jagcd": "Konvertiere zu CUE + BIN",
            "cd32": "Konvertiere zu CUE + BIN",
            "amigacd": "Konvertiere zu CUE + BIN",
            "3do": "Konvertiere zu CUE + BIN",
            "neogeocd": "Konvertiere zu CUE/BIN / ISO",
            "cdi": "Konvertiere zu CUE + BIN",
        },
        options=(
            Option(
                "format",
                "Ausgabe",
                "choice",
                "CUE + BIN",
                choices=("CUE + BIN", "ISO", "GDI"),
                # GDI ist ein GD-ROM-Format (nur Dreamcast). Bei den CD-Konsolen
                # gibt es nur CUE + BIN; bei PS1/PS2 ist ISO zusätzlich sinnvoll.
                choices_by_platform={
                    "dreamcast": ("GDI", "CUE + BIN"),
                    "ps1": ("CUE + BIN", "ISO"),
                    "ps2": ("CUE + BIN", "ISO"),
                    "saturn": ("CUE + BIN",),
                    "segacd": ("CUE + BIN",),
                    "pce": ("CUE + BIN",),
                    "jagcd": ("CUE + BIN",),
                    "cd32": ("CUE + BIN",),
                    "amigacd": ("CUE + BIN",),
                    "3do": ("CUE + BIN",),
                    "cdi": ("CUE + BIN",),
                    # Neo Geo CD nutzt ISO9660 — dort ist ISO zusätzlich möglich
                    "neogeocd": ("CUE + BIN", "ISO"),
                },
            ),
            Option("out_dir", "Zielordner (leer = neben der Quelle)", "text", ""),
            Option("playlist", "M3U-Playlist für Mehrfach-Discs anlegen", "bool", False, hide_for=("cd32", "amigacd", "jagcd")),
        ),
    ),
    Target(
        id="iso_cue",
        label="Konvertiere zu CUE + BIN",
        description="ISO als CUE + BIN mit MODE1-Rohsektoren schreiben (EDC/ECC berechnet)",
        produces="CUE + BIN",
        tool=None,
        kinds=("iso9660",),
        platforms=("cd32", "amigacd", "ps1", "ps2", "neogeocd"),
        options=(
            Option("out_dir", "Zielordner (leer = neben der Quelle)", "text", ""),
        ),
    ),
    Target(
        id="chd_extract_dvd",
        label="Konvertiere zu ISO",
        description="DVD-CHD zurück zu ISO",
        produces="ISO",
        tool="chdman",
        kinds=("chd",),
        layouts=("dvd",),
        options=(
            Option("out_dir", "Zielordner (leer = neben der Quelle)", "text", ""),
            Option("playlist", "M3U-Playlist für Mehrfach-Discs anlegen", "bool", False),
        ),
    ),
    Target(
        id="cso_from_chd",
        label="Konvertiere zu CSO/ZSO",
        description="PS2-CHD direkt nach CSO oder ZSO, über eine temporäre ISO",
        produces="CSO/ZSO",
        tool="maxcso",
        needs=("chdman",),
        kinds=("chd",),
        layouts=("cd", "dvd"),
        platforms=("ps2", "psp", None),  # CSO liest nur PSP und PS2 (OPL)
        options=(
            Option(
                "format",
                "Ausgabe",
                "choice",
                "CSO (Deflate, überall lesbar)",
                choices=("CSO (Deflate, überall lesbar)", "ZSO (LZ4, auf der PSP schneller)"),
            ),
            Option(
                "level",
                "Kompression",
                "choice",
                "Standard",
                choices=("Standard", "Schnell (kürzeste Laufzeit)", "Maximal (langsam)"),
            ),
            Option("out_dir", "Zielordner (leer = neben der Quelle)", "text", ""),
        ),
    ),
    Target(
        id="pbp_iso",
        label="Konvertiere zu ISO",
        description="EBOOT auspacken und als ISO9660-Image schreiben",
        produces="ISO",
        tool="psxpackager",
        kinds=("pbp",),
        options=(
            Option("out_dir", "Zielordner (leer = neben der Quelle)", "text", ""),
        ),
    ),
    Target(
        id="pbp_chd",
        label="Konvertiere zu CHD (CD)",
        description="EBOOT auspacken und als CD-CHD schreiben",
        produces="CHD",
        tool="chdman",
        needs=("psxpackager",),
        kinds=("pbp",),
        options=(
            Option("compression", "Kompression", "choice", "Standard", choices=("Standard", "LZMA (cdlz, kleinste)", "Deflate (cdzl, schnell)", "FLAC (cdfl, Audio)", "Zstandard (cdzs)", "keine")),
            Option("hunk", "Hunk-Größe in Bytes (0 = automatisch)", "int", 0, minimum=0, maximum=1048576),
            Option("out_dir", "Zielordner (leer = neben der Quelle)", "text", ""),
        ),
    ),
    Target(
        id="files",
        label="Konvertiere zu Ordner",
        description="Dateien der Disc in einen Ordner schreiben (CUE, CHD, PBP)",
        produces="Ordner",
        tool=None,
        kinds=("cue", "gdi", "chd", "pbp", "m3u"),
        disc_suffixes=(".cue", ".gdi", ".chd", ".pbp"),
        # Bei CD-Konsolen ist "Ordner" nur die halbe Disc (Datenspur ohne Audio)
        exclude_platforms=("saturn", "segacd", "pce", "neogeocd", "3do", "cd32", "jagcd", "cdi"),
        options=(
            Option("out_dir", "Zielordner (leer = neben der Quelle)", "text", ""),
        ),
    ),
    Target(
        id="archive_extract",
        label="Entpacken",
        description="Archiv (ZIP, 7z, RAR) in einen Ordner auspacken — nichts wird umgewandelt",
        produces="Ordner",
        tool="7z",
        panel="tools",
        kinds=("archive",),
        options=(
            Option("out_dir", "Zielordner (leer = neben dem Archiv)", "text", ""),
        ),
    ),
    *_convert_targets(),
    Target(
        id="rom_pack",
        label="Packen",
        description="ROM in ein Archiv packen — ein Mitglied mit dem Dateinamen der Quelle",
        produces="Archiv",
        tool=None,
        panel="tools",
        kinds=("rom",),
        options=(
            Option("format", "Format", "choice", "ZIP", choices=("ZIP", "7z")),
            Option(
                "compression",
                "Kompression",
                "choice",
                "Standard (kleinste)",
                choices=("Standard (kleinste)", "Schnell (ohne Kompression)"),
            ),
            Option("out_dir", "Zielordner (leer = neben der Quelle)", "text", ""),
        ),
    ),
    Target(
        id="m3u",
        label="M3U-Playlist erzeugen",
        description="Mehrere ausgewählte Discs eines Spiels in eine Playlist schreiben (Reihenfolge = Bibliothek)",
        produces="M3U",
        tool=None,
        kinds=("chd", "cue", "gdi", "iso9660", "udf", "xiso", "cso", "pbp", "gcm", "wbfs", "wia", "rvz"),
        multi=True,
        panel="tools",
        options=(
            Option("name", "Playlist-Name (leer = aus dem Dateinamen)", "text", ""),
            Option("out_dir", "Zielordner (leer = neben der ersten Quelle)", "text", ""),
        ),
    ),
    Target(
        id="cdi_extract",
        label="Konvertiere zu GDI / CUE+BIN",
        description="DiscJuggler-Image (.cdi) auspacken — GDI für GDEMU/MODE, CUE+BIN je Session oder ISO/2048",
        produces="CUE + BIN",
        tool="cdirip",
        kinds=("cdi",),
        options=(
            Option(
                "format",
                "Ausgabe",
                "choice",
                "GDI (Dreamcast, ein Cuesheet)",
                choices=(
                    "GDI (Dreamcast, ein Cuesheet)",
                    "CUE + BIN (Spuren je Session, cdirip-Art)",
                    "ISO/2048 (nur Datenspur)",
                ),
            ),
            Option("out_dir", "Zielordner (leer = neben der Quelle)", "text", ""),
        ),
    ),
    Target(
        id="ps3_folder_iso",
        label="Konvertiere zu ISO",
        description="PS3-Ordner (JB-Format) als ISO schreiben — Volume-Label PS3VOLUME, große Dateien erlaubt",
        produces="ISO",
        tool="makeps3iso",
        kinds=("folder",),
        platforms=("ps3",),
        options=(
            Option("name", "Dateiname (leer = Ordnername + .iso)", "text", ""),
            Option("out_dir", "Zielordner (leer = neben dem Ordner)", "text", ""),
        ),
    ),
    Target(
        id="ps3_iso_folder",
        label="Konvertiere zu Ordner",
        description="PS3-ISO in einen JB-Ordner (PS3_GAME) auspacken",
        produces="Ordner",
        tool="extractps3iso",
        kinds=("iso9660", "udf", "m3u"),
        disc_suffixes=(".iso",),
        platforms=("ps3",),
        options=(
            Option(
                "out_dir",
                "Zielordner (leer = neben dem Image; bei Netz-Images ~/PS3-entschlüsselt)",
                "text",
                "",
            ),
        ),
    ),
    Target(
        id="ps3_decrypt",
        label="Entschlüsseln",
        description="PS3-ISO mit dem Disc-Key entschlüsseln (PS3Dec) — Ergebnis bekommt den Originalnamen, Original wird „(encrypted)“",
        produces="ISO",
        tool="ps3dec",
        kinds=("iso9660", "udf"),
        disc_suffixes=(".iso",),
        platforms=("ps3",),
        options=(
            Option(
                "out_dir",
                "Zielordner (leer = neben dem Image; bei Netz-Images ~/PS3-entschlüsselt)",
                "text",
                "",
            ),
            Option("key", "Schlüsseldatei (.dkey, leer = automatisch suchen)", "text", ""),
        ),
    ),
    Target(
        id="ps3_split",
        label="Konvertiere zu ISO-Teilen (4 GB)",
        description="PS3-ISO für FAT32-Medien in 4-GB-Teile zerlegen (multiman liest sie wieder zusammen)",
        produces="ISO-Teile",
        tool="splitps3iso",
        kinds=("iso9660", "udf"),
        platforms=("ps3",),
        options=(
            Option("out_dir", "Zielordner für die Teile (leer = neben dem Image)", "text", ""),
        ),
    ),
    Target(
        id="iso_folder",
        label="Konvertiere zu Ordner",
        description="ISO9660-/UDF-Image in seine Dateien auspacken (PS2, PSP, Daten-Discs)",
        produces="Ordner",
        tool="xorriso",
        kinds=("iso9660", "udf", "m3u"),
        disc_suffixes=(".iso",),
        # PS3 hat ein eigenes Ziel (extractps3iso): JB-Struktur und Volume-Label
        exclude_platforms=("ps3",),
        options=(
            Option(
                "out_dir",
                "Zielordner (leer = neben dem Image; bei Netz-Images ~/PS3-entschlüsselt)",
                "text",
                "",
            ),
            Option("subdir", "Pro Image einen Unterordner", "bool", True),
        ),
    ),
    Target(
        id="iso_build",
        label="Konvertiere zu ISO",
        description="Ordner als ISO9660-Image schreiben (PS2, PSP, Daten-Discs)",
        produces="ISO",
        tool="xorriso",
        kinds=("folder",),
        # PS3 baut mit makeps3iso, Xbox/360 brauchen XDVDFS (extract-xiso)
        exclude_platforms=("ps3", "xbox", "xbox360", "gamecube", "wii"),
        options=(
            Option("volume", "Volume-Label (leer = Ordnername)", "text", ""),
            Option(
                "extensions",
                "Erweiterungen",
                "choice",
                "Rock Ridge + Joliet (Standard)",
                choices=(
                    "Rock Ridge + Joliet (Standard)",
                    "Rock Ridge (ohne Joliet)",
                    "Joliet (ohne Rock Ridge)",
                ),
            ),
            Option("out_dir", "Zielordner (leer = neben dem Ordner)", "text", ""),
            Option("name", "Dateiname (leer = Ordnername.iso)", "text", ""),
        ),
    ),
    Target(
        id="rvz",
        label="Konvertiere zu RVZ",
        description="GameCube-/Wii-Image verlustfrei komprimieren (Dolphin, RetroArch)",
        produces="RVZ",
        tool="dolphin-tool",
        platforms=("gamecube", "wii"),
        kinds=("gcm", "m3u"),
        disc_suffixes=(".iso", ".gcm"),
        options=(
            Option(
                "compression",
                "Kompression",
                "choice",
                "Zstandard 5 (Standard)",
                choices=(
                    "Zstandard 5 (Standard)",
                    "Zstandard 9 (kleiner)",
                    "Zstandard 19 (kleinste, langsam)",
                    "LZMA 9 (kleinste, sehr langsam)",
                    "BZIP2 9 (mittel)",
                    "keine (nur Container)",
                ),
            ),
            Option(
                "block",
                "Blockgröße",
                "choice",
                "128 KiB (empfohlen)",
                choices=("128 KiB (empfohlen)", "64 KiB", "256 KiB", "1 MiB"),
            ),
            Option("out_dir", "Zielordner (leer = neben der Quelle)", "text", ""),
        ),
    ),
    Target(
        id="rvz_extract",
        label="Konvertiere zu ISO",
        description="RVZ zurück in eine ISO umwandeln",
        produces="ISO",
        tool="dolphin-tool",
        platforms=("gamecube", "wii"),
        kinds=("rvz", "m3u"),
        disc_suffixes=(".rvz",),
        options=(
            Option("out_dir", "Zielordner (leer = neben der Quelle)", "text", ""),
        ),
    ),
    Target(
        id="rvz_from_wbfs",
        label="Konvertiere zu RVZ",
        description="WBFS über eine temporäre ISO in RVZ umpacken (ISO wird danach gelöscht)",
        produces="RVZ",
        tool="dolphin-tool",
        needs=("wit",),
        platforms=("gamecube", "wii"),
        kinds=("wbfs",),
        options=(
            Option(
                "compression",
                "Kompression",
                "choice",
                "Zstandard 5 (Standard)",
                choices=(
                    "Zstandard 5 (Standard)",
                    "Zstandard 9 (kleiner)",
                    "Zstandard 19 (kleinste, langsam)",
                    "LZMA 9 (kleinste, sehr langsam)",
                    "BZIP2 9 (mittel)",
                    "keine (nur Container)",
                ),
            ),
            Option(
                "block",
                "Blockgröße",
                "choice",
                "128 KiB (empfohlen)",
                choices=("128 KiB (empfohlen)", "64 KiB", "256 KiB", "1 MiB"),
            ),
            Option("out_dir", "Zielordner (leer = neben der Quelle)", "text", ""),
        ),
    ),
    Target(
        id="wbfs_from_rvz",
        label="Konvertiere zu WBFS",
        description="RVZ über eine temporäre ISO als WBFS schreiben (ISO wird danach gelöscht)",
        produces="WBFS",
        tool="wit",
        needs=("dolphin-tool",),
        platforms=("wii",),
        kinds=("rvz",),
        options=(
            Option(
                "psel",
                "Umfang",
                "choice",
                "Nur Daten (scrub)",
                choices=("Nur Daten (scrub)", "Alles (1:1) (--raw)"),
            ),
            Option("out_dir", "Zielordner (leer = neben der Quelle)", "text", ""),
        ),
    ),
    Target(
        id="rvz_from_wia",
        label="Konvertiere zu RVZ",
        description="WIA über eine temporäre ISO in RVZ umpacken (ISO wird danach gelöscht)",
        produces="RVZ",
        tool="dolphin-tool",
        needs=("wit",),
        platforms=("wii",),
        kinds=("wia",),
        options=(
            Option(
                "compression",
                "Kompression",
                "choice",
                "Zstandard 5 (Standard)",
                choices=(
                    "Zstandard 5 (Standard)",
                    "Zstandard 9 (kleiner)",
                    "Zstandard 19 (kleinste, langsam)",
                    "LZMA 9 (kleinste, sehr langsam)",
                    "BZIP2 9 (mittel)",
                    "keine (nur Container)",
                ),
            ),
            Option(
                "block",
                "Blockgröße",
                "choice",
                "128 KiB (empfohlen)",
                choices=("128 KiB (empfohlen)", "64 KiB", "256 KiB", "1 MiB"),
            ),
            Option("out_dir", "Zielordner (leer = neben der Quelle)", "text", ""),
        ),
    ),
    Target(
        id="wia_from_rvz",
        label="Konvertiere zu WIA",
        description="RVZ über eine temporäre ISO als WIA archivieren (ISO wird danach gelöscht)",
        produces="WIA",
        tool="wit",
        needs=("dolphin-tool",),
        platforms=("wii",),
        kinds=("rvz",),
        options=(
            Option(
                "compression",
                "Kompression",
                "choice",
                "Standard (LZMA 5)",
                choices=("Standard (LZMA 5)", "Beste (LZMA 7, kleinste)", "Schnell (BZIP2 3)", "keine"),
            ),
            Option("out_dir", "Zielordner (leer = neben der Quelle)", "text", ""),
        ),
    ),
    Target(
        id="wia_from_wbfs",
        label="Konvertiere zu WIA",
        description="WBFS über eine temporäre ISO als WIA archivieren (ISO wird danach gelöscht)",
        produces="WIA",
        tool="wit",
        platforms=("wii",),
        kinds=("wbfs",),
        options=(
            Option(
                "compression",
                "Kompression",
                "choice",
                "Standard (LZMA 5)",
                choices=("Standard (LZMA 5)", "Beste (LZMA 7, kleinste)", "Schnell (BZIP2 3)", "keine"),
            ),
            Option("out_dir", "Zielordner (leer = neben der Quelle)", "text", ""),
        ),
    ),
    Target(
        id="cso",
        label="Konvertiere zu CSO/ZSO",
        description="ISO als CSO (Deflate) oder ZSO (LZ4) schreiben — PSP, PS2-ISOs",
        produces="CSO/ZSO",
        tool="maxcso",
        kinds=("iso9660", "udf", "m3u"),
        disc_suffixes=(".iso",),
        # CSO/ZSO lesen nur PSP (Custom Firmware) und PS2 (OPL); alle anderen
        # Emulatoren und Konsolen nehmen CHD, CUE/BIN oder ISO
        platforms=("ps2", "psp", None),
        options=(
            Option(
                "format",
                "Ausgabe",
                "choice",
                "CSO (Deflate, überall lesbar)",
                choices=("CSO (Deflate, überall lesbar)", "ZSO (LZ4, auf der PSP schneller)"),
            ),
            Option(
                "level",
                "Kompression",
                "choice",
                "Standard",
                choices=("Standard", "Schnell (kürzeste Laufzeit)", "Maximal (langsam)"),
            ),
            Option("out_dir", "Zielordner (leer = neben der Quelle)", "text", ""),
        ),
    ),
    Target(
        id="cso_extract",
        label="Konvertiere zu ISO",
        description="CSO/ZSO zurück in eine ISO umwandeln",
        produces="ISO",
        tool="maxcso",
        kinds=("cso", "zso"),
        options=(
            Option("out_dir", "Zielordner (leer = neben der Quelle)", "text", ""),
        ),
    ),
    Target(
        id="pbp",
        label="Konvertiere zu PBP",
        description="PS1-CUE/BIN als EBOOT bauen (Mehrfach-Disc: eine Datei; PSP, PS3, RetroArch)",
        produces="PBP",
        tool="psxpackager",
        kinds=("cue", "m3u"),
        disc_suffixes=(".cue",),
        platforms=("ps1",),  # PBP ist ein PS1-EBOOT
        options=(
            Option(
                "level",
                "Kompression",
                "choice",
                "5 (Standard)",
                choices=("9 (kleinste, langsam)", "5 (Standard)", "1 (schnell)", "0 (ohne)"),
            ),
            Option("title", "EBOOT-Titel (leer = Disc 1 aus der PSXPackager-Datenbank)", "text", ""),
            Option(
                "psp_folder",
                "Als PSP-Ordner anlegen (EBOOT.PBP im Spielordner)",
                "bool",
                False,
            ),
            Option("out_dir", "Zielordner (leer = neben der Quelle)", "text", ""),
        ),
    ),
    Target(
        id="pbp_from_chd",
        label="Konvertiere zu PBP",
        description="PS1-CHD über eine temporäre CUE/BIN als EBOOT bauen",
        produces="PBP",
        tool="psxpackager",
        needs=("chdman",),
        kinds=("chd", "m3u"),
        disc_suffixes=(".chd",),
        platforms=("ps1",),  # PBP ist ein PS1-EBOOT
        options=(
            Option(
                "level",
                "Kompression",
                "choice",
                "5 (Standard)",
                choices=("9 (kleinste, langsam)", "5 (Standard)", "1 (schnell)", "0 (ohne)"),
            ),
            Option("title", "EBOOT-Titel (leer = Disc 1 aus der PSXPackager-Datenbank)", "text", ""),
            Option(
                "psp_folder",
                "Als PSP-Ordner anlegen (EBOOT.PBP im Spielordner)",
                "bool",
                False,
            ),
            Option("out_dir", "Zielordner (leer = neben der Quelle)", "text", ""),
        ),
    ),
    Target(
        id="pbp_from_iso",
        label="Konvertiere zu PBP",
        description="PS1-ISO über eine Rohspur (MODE1/2352, EDC/ECC) als EBOOT bauen",
        produces="PBP",
        tool="psxpackager",
        kinds=("iso9660",),
        disc_suffixes=(".iso",),
        platforms=("ps1",),
        options=(
            Option(
                "level",
                "Kompression",
                "choice",
                "5 (Standard)",
                choices=("9 (kleinste, langsam)", "5 (Standard)", "1 (schnell)", "0 (ohne)"),
            ),
            Option("title", "EBOOT-Titel (leer = Disc 1 aus der PSXPackager-Datenbank)", "text", ""),
            Option(
                "psp_folder",
                "Als PSP-Ordner anlegen (EBOOT.PBP im Spielordner)",
                "bool",
                False,
            ),
            Option("out_dir", "Zielordner (leer = neben der Quelle)", "text", ""),
        ),
    ),
    Target(
        id="pbp_extract",
        label="Konvertiere zu CUE/BIN",
        description="EBOOT wieder als CUE + BIN auspacken (alle Discs)",
        produces="CUE + BIN",
        tool="psxpackager",
        kinds=("pbp",),
        options=(
            Option("out_dir", "Zielordner (leer = neben der Quelle)", "text", ""),
        ),
    ),
    # --- Wii/GameCube über wit -------------------------------------------
    Target(
        id="wbfs",
        label="Konvertiere zu WBFS",
        description="Wii-Image für USB-Loader umpacken (scrubbt den Rest weg)",
        produces="WBFS",
        tool="wit",
        platforms=("wii",),  # WBFS liest nur der Wii-USB-Loader
        kinds=("gcm", "m3u"),
        disc_suffixes=(".iso", ".gcm"),
        options=(
            Option(
                "psel",
                "Umfang",
                "choice",
                "Nur Daten (scrub)",
                choices=("Nur Daten (scrub)", "Alles (1:1) (--raw)"),
            ),
            Option("out_dir", "Zielordner (leer = neben der Quelle)", "text", ""),
        ),
    ),
    Target(
        id="wbfs_extract",
        label="Konvertiere zu ISO",
        description="WBFS zurück in eine ISO umwandeln",
        produces="ISO",
        tool="wit",
        platforms=("gamecube", "wii"),
        kinds=("wbfs", "m3u"),
        disc_suffixes=(".wbfs",),
        options=(
            Option("trunc", "Auf benötigte Größe kürzen (--trunc)", "bool", True),
            Option("out_dir", "Zielordner (leer = neben der Quelle)", "text", ""),
        ),
    ),
    Target(
        id="wia",
        label="Konvertiere zu WIA",
        description="Wii-Image komprimiert archivieren",
        produces="WIA",
        tool="wit",
        platforms=("wii",),  # WIA ist ein Wii-Archivformat
        kinds=("gcm", "m3u"),
        disc_suffixes=(".iso", ".gcm"),
        options=(
            Option(
                "compression",
                "Kompression",
                "choice",
                "Standard (LZMA 5)",
                choices=("Standard (LZMA 5)", "Beste (LZMA 7, kleinste)", "Schnell (BZIP2 3)", "keine"),
            ),
            Option("out_dir", "Zielordner (leer = neben der Quelle)", "text", ""),
        ),
    ),
    Target(
        id="wia_extract",
        label="Konvertiere zu ISO",
        description="WIA zurück in eine ISO umwandeln",
        produces="ISO",
        tool="wit",
        platforms=("gamecube", "wii"),
        kinds=("wia", "m3u"),
        disc_suffixes=(".wia",),
        options=(
            Option("trunc", "Auf benötigte Größe kürzen (--trunc)", "bool", True),
            Option("out_dir", "Zielordner (leer = neben der Quelle)", "text", ""),
        ),
    ),
)

TARGET_BY_ID = {target.id: target for target in TARGETS}


def get_target(target_id: str) -> Target:
    return TARGET_BY_ID[target_id]


def _stem(path: str) -> str:
    base = os.path.basename(path.rstrip("/"))
    stem, ext = os.path.splitext(base)
    return stem if ext else base


def availability(target: Target, registry) -> tuple[bool, str]:
    """(usable, reason) — reason explains why a target is greyed out."""
    if not target.implemented:
        return False, f"geplant für {target.planned_version or 'später'}"
    if target.tool:
        tool = registry.get(target.tool)
        if not tool or not tool.available:
            label = tool.spec.label if tool else target.tool
            hint = tool.spec.install_hint if tool else ""
            return False, f"Werkzeug fehlt: {label}" + (f" — {hint}" if hint else "")
    for extra in target.needs:
        tool = registry.get(extra)
        if not tool or not tool.available:
            label = tool.spec.label if tool else extra
            hint = tool.spec.install_hint if tool else ""
            return False, f"Werkzeug fehlt: {label}" + (f" — {hint}" if hint else "")
    return True, ""


def targets_for(media_set, registry) -> list[tuple[Target, bool, str]]:
    """All targets that accept this set, with availability and reason."""
    result = []
    for target in TARGETS:
        if not target.accepts(media_set):
            continue
        usable, reason = availability(target, registry)
        result.append((target, usable, reason))
    order = {"extract": 0, "rewrite": 1, "create": 2, "list": 3}
    # Playlist-Ziele (m3u) stehen immer ganz unten — sonst landet die
    # Playlist je nach Quelle zwischen den Format-Karten.
    result.sort(key=lambda item: (item[0].multi, order.get(item[0].id, 50)))
    return result


# Ziele, die pro Disc ein Ergebnis schreiben (WIA/RVZ/CHD halten genau eine
# Disc). Bei einem M3U-Satz wird der Auftrag deshalb je Disc aufgeteilt — anders
# als PBP, das alle Discs in *eine* Datei packt.
# Ketten: "<Ziel>_from_<Quelle>" — erst eine temporäre ISO, dann das Ziel
CHAIN_TARGETS = (
    "rvz_from_wbfs",
    "rvz_from_wia",
    "wbfs_from_rvz",
    "wia_from_rvz",
    "wia_from_wbfs",
)

SINGLE_DISC_TARGETS = (
    "ps3_iso_folder",
    "chd_cd_iso",
    "chd_dvd",
    "cso",
    "iso_folder",
    "chd_extract_cd",
    "files",
    "rvz",
    "rvz_extract",
    "wbfs",
    "wbfs_extract",
    "wia",
    "wia_extract",
    "chd_cd",
    "chd_extract_cd",
)


def plans_for(media_set, target, options: dict, registry) -> list[Plan]:
    """Pläne für einen Auftrag; ein M3U-Satz wird bei Einzel-Disc-Zielen zerlegt."""
    if media_set.kind != "m3u" or target.id not in SINGLE_DISC_TARGETS or target.multi:
        return [plan(media_set, target, options, registry)]
    discs = [
        ref.path
        for ref in media_set.files
        if os.path.abspath(ref.path) != os.path.abspath(media_set.primary)
    ]
    if len(discs) < 2:
        return [plan(media_set, target, options, registry)]
    base_dir = os.path.dirname(media_set.primary)
    plans: list[Plan] = []
    for disc in discs:
        disc_set = model.set_from_path(disc)
        disc_options = dict(options)
        if not (disc_options.get("out_dir") or "").strip():
            disc_options["out_dir"] = base_dir
        plans.append(plan(disc_set, target, disc_options, registry))
    return plans


def plan_playlist(sets, target: Target, options: dict, registry) -> Plan:
    """Ein Auftrag für mehrere Sets: eine .m3u in Bibliotheksreihenfolge."""
    result = Plan(media_set=sets[0], target=target, options=dict(options))
    out_dir = (options.get("out_dir") or "").strip() or os.path.dirname(sets[0].primary)
    name = (options.get("name") or "").strip()
    if not name:
        from .actions import disc_stem

        name = disc_stem(sets[0].primary)[0]
    name = re.sub(r'[\\/:*?"<>|]', "-", name)
    result.output = os.path.join(out_dir, name + ".m3u")
    result.playlist = [ref.path for media_set in sets for ref in media_set.files[:1]]
    result.expected_bytes = 0
    result.steps = [Step("M3U-Playlist schreiben", "internal", func="write_m3u_list")]
    try:
        os.makedirs(out_dir, exist_ok=True)
    except OSError as exc:
        result.blocked = f"Zielordner nicht anlegbar: {exc}"
    if os.path.exists(result.output):
        result.warnings.append(f"{result.output} existiert bereits und wird überschrieben")
    result.notes.append(f"{len(result.playlist)} Disc(s): " + ", ".join(os.path.basename(p) for p in result.playlist))
    return result


def psp_folder_name(media_set) -> str:
    """Ordnername nach PSXPackager-Manier: Spielname ohne Disc-Angabe, FAT32-tauglich."""
    from .actions import disc_stem

    stem = disc_stem(media_set.primary)[0] or os.path.splitext(os.path.basename(media_set.primary))[0]
    cleaned = "".join(ch for ch in stem if ch not in '\\/:*?"<>|')
    cleaned = cleaned.strip().rstrip(".")
    return cleaned or "Spiel"


def maxcso_wants_zso(options: dict) -> bool:
    """Format aus dem Dropdown ("CSO …" / "ZSO …")."""
    return (options.get("format") or "").strip().upper().startswith("ZSO")


def maxcso_level_args(zso: bool, level: str) -> list[str]:
    """Kompressionsstufe in maxcso-Schalter übersetzen (auch alte Bezeichnungen)."""
    text = (level or "").lower()
    fast = "schnell" in text
    maximal = "maximal" in text
    if zso:
        if fast:
            return ["--format=zso", "--fast"]
        return ["--format=zso"] + (["--use-lz4brute"] if maximal else ["--use-lz4"])
    if fast:
        return ["--fast"]
    return ["--use-zopfli"] if maximal else []


def _plan_steps(media_set, target: Target, options: dict, registry) -> Plan:
    """Build the concrete steps for one set/target combination."""
    binary = registry.path(target.tool) if target.tool else None
    result = Plan(media_set=media_set, target=target, options=dict(options))
    if binary is None and target.tool:
        result.blocked = availability(target, registry)[1] or "Werkzeug fehlt"
        return result

    primary = media_set.primary

    if target.id == "extract":
        out_base = (options.get("out_dir") or "").strip()
        subdir = bool(options.get("subdir", True))
        if out_base:
            target_dir = os.path.join(out_base, _stem(primary)) if subdir else out_base
        else:
            target_dir = os.path.join(os.path.dirname(primary), _stem(primary))
        argv = [binary, primary, "-d", target_dir]
        if options.get("skip_update"):
            argv.append("-s")
        result.output = target_dir
        result.steps = [Step("Image entpacken", "run", argv), Step("Ergebnis prüfen", "verify", verify="extract")]

    elif target.id == "create":
        folder = primary.rstrip("/")
        name = (options.get("name") or "").strip() or os.path.basename(folder) + ".iso"
        if not name.lower().endswith(".iso"):
            name += ".iso"
        out_dir = (options.get("out_dir") or "").strip() or os.path.dirname(folder)
        out_path = os.path.join(out_dir, name)
        argv = [binary, "-c", folder, out_path]
        if options.get("skip_update"):
            argv.append("-s")
        if options.get("disable_media_patch"):
            argv.append("-m")
        result.output = out_path
        result.notes.append(
            "XDVDFS-Image (XISO) als .iso — von xemu/Aurora/Konsole lesbar; eine Xbox 360 "
            "bekommt dabei keine Video-/Sicherheitssektoren"
        )
        result.steps = [Step("XISO erstellen", "run", argv), Step("Signatur prüfen", "verify", verify="create")]

    elif target.id == "rewrite":
        argv = [binary, "-r", primary]
        if options.get("delete_old"):
            argv.append("-D")
        # Der XBE-Media-Patch gibt es nur bei der ersten Xbox
        if options.get("disable_media_patch") and media_set.platform != "xbox360":
            argv.append("-m")
        result.output = primary
        if media_set.platform == "xbox360":
            result.notes.append(
                "Xbox 360: neu geschrieben wird nur der Datenträgerbereich — Video- und "
                "Sicherheitssektoren fallen weg (RGH/Aurora liest das, ein Original-Laufwerk nicht)"
            )
        result.steps = [
            Step("Image neu schreiben", "run", argv, cwd=os.path.dirname(primary) or None),
            Step("Ergebnis prüfen", "verify", verify="rewrite"),
        ]

    elif target.id == "xiso_iso":
        out_dir = (options.get("out_dir") or "").strip() or os.path.dirname(primary)
        out_path = os.path.join(out_dir, _stem(primary) + ".iso")
        result.output = out_path
        result.expected_bytes = os.path.getsize(primary) if os.path.isfile(primary) else 0
        result.steps = [
            Step("Image kopieren", "internal", func="copy_xiso_to_iso"),
            Step("Kopie prüfen", "verify", verify="xiso_copy"),
        ]

    elif target.id in ("chd_cd", "chd_cd_iso", "chd_dvd"):
        out_dir = (options.get("out_dir") or "").strip() or os.path.dirname(primary)
        out_path = os.path.join(out_dir, _stem(primary) + ".chd")
        command = "createdvd" if target.id == "chd_dvd" else "createcd"
        argv = [binary, command, "-i", primary, "-o", out_path, "-f"]
        codec_key = "chd_cd" if target.id == "chd_cd_iso" else target.id
        codec = CODEC_ARGS.get((codec_key, options.get("compression") or "Standard"))
        if codec:
            argv += ["-c", codec]
        hunk = int(options.get("hunk") or 0)
        if hunk > 0:
            argv += ["-hs", str(hunk)]
        result.output = out_path
        result.expected_bytes = sum(item.size for item in media_set.files)
        fstype = network_mount(out_dir)
        if fstype:
            staging = os.path.join(cache_base(), "chd-staging", os.path.basename(out_path))
            os.makedirs(os.path.dirname(staging), exist_ok=True)
            result.staging = staging
            argv = [binary, command, "-i", primary, "-o", staging] + argv[6:]
            result.notes.append(
                f"Ziel liegt auf {fstype}: wird lokal in {os.path.dirname(staging)} erzeugt und danach kopiert"
            )
            result.steps = [
                Step("CHD lokal erzeugen", "run", argv, percent=True),
                Step("Auf Netzlaufwerk kopieren", "internal", func="copy_staging"),
                Step("CHD prüfen", "verify", verify="chd"),
            ]
        else:
            result.steps = [
                Step("CHD erzeugen", "run", argv, percent=True),
                Step("CHD prüfen", "verify", verify="chd"),
            ]
        if options.get("playlist"):
            result.steps.append(Step("M3U-Playlist schreiben", "internal", func="write_playlist"))

    elif target.id == "cso_from_chd":
        # CHD → ISO → CSO/ZSO; die ISO liegt im Cache (lokal, damit maxcso schnell liest)
        out_dir = (options.get("out_dir") or "").strip() or os.path.dirname(primary)
        zso = maxcso_wants_zso(options)
        out_path = os.path.join(out_dir, _stem(primary) + (".zso" if zso else ".cso"))
        staging = chain_iso_path(primary, media_set.uid)
        chdman_bin = registry.path("chdman")
        argv = [binary, "--quiet", "--threads=" + str(max(1, os.cpu_count() or 1))]
        argv += maxcso_level_args(zso, options.get("level") or "")
        argv += ["-o", os.path.basename(out_path), staging]
        result.output = out_path
        result.staging = staging
        result.cleanup = [staging]
        result.notes.append(
            f"Zwischen-ISO {os.path.basename(staging)} in {os.path.dirname(staging)} "
            "(wird nach dem Lauf in jedem Fall gelöscht)"
        )
        layout = (detect.chd_header(primary) or {}).get("type") or "cd"
        if layout == "dvd":
            first = Step(
                "CHD entpacken",
                "run",
                [chdman_bin, "extractdvd", "-i", primary, "-o", staging, "-f"],
                percent=True,
            )
        else:
            # CD-Container (unit 2448): chdread wandelt die Sektoren selbst um
            first = Step("ISO schreiben", "internal", func="chd_to_iso", tool="chdman")
        result.steps = [
            first,
            Step("Quell-CHD prüfen", "verify", verify="chd_source", verify_tool="chdman"),
            Step(
                "Image packen",
                "run",
                argv,
                cwd=out_dir,
                watch_read=staging,
            ),
            Step("Inhalt prüfen", "verify", verify="cso"),
        ]

    elif target.id in ("chd_extract_cd", "chd_extract_dvd"):
        chosen = _format_choice(options, target, media_set)
        if target.id == "chd_extract_cd" and chosen.upper() == "ISO":
            header = detect.chd_header(primary) or {}
            out_dir = (options.get("out_dir") or "").strip() or os.path.dirname(primary)
            result.output = os.path.join(out_dir, _stem(primary) + ".iso")
            result.expected_bytes = int((header.get("logical") or 0) // 2448 * 2048) or None
            result.steps = [
                Step("ISO schreiben", "internal", func="chd_to_iso"),
                Step("ISO prüfen", "verify", verify="iso"),
            ]
            if options.get("playlist"):
                result.steps.append(Step("M3U-Playlist schreiben", "internal", func="write_playlist"))
            return result
        header = detect.chd_header(primary) or {}
        out_dir = (options.get("out_dir") or "").strip() or os.path.dirname(primary)
        if target.id == "chd_extract_cd":
            suffix = ".gdi" if chosen.upper() == "GDI" else ".cue"
        else:
            suffix = ".iso"
        out_path = os.path.join(out_dir, _stem(primary) + suffix)
        command = "extractcd" if target.id == "chd_extract_cd" else "extractdvd"
        argv = [binary, command, "-i", primary, "-o", out_path, "-f"]
        result.output = out_path
        result.expected_bytes = header.get("logical")
        result.steps = [
            Step("CHD entpacken", "run", argv, percent=True),
            Step("Ergebnis prüfen", "verify", verify="chd_extract"),
        ]
        if options.get("playlist"):
            result.steps.append(Step("M3U-Playlist schreiben", "internal", func="write_playlist"))

    elif target.id in ("wbfs", "wia"):
        out_dir = (options.get("out_dir") or "").strip() or os.path.dirname(primary)
        suffix = ".wbfs" if target.id == "wbfs" else ".wia"
        out_path = os.path.join(out_dir, _stem(primary) + suffix)
        argv = [binary, "copy", "-P", "--trunc", "--overwrite"]
        if target.id == "wbfs":
            argv += ["--raw"] if "Alles" in (options.get("psel") or "") else ["--psel", "data"]
            label = "WBFS schreiben"
        else:
            argv.append("--wia")
            codec = WIA_COMPRESSION.get(options.get("compression") or "Standard (LZMA 5)", "lzma.5")
            argv += ["--compression", codec]
            label = "WIA schreiben"
        argv += [primary, os.path.basename(out_path)]
        result.output = out_path
        result.expected_bytes = sum(item.size for item in media_set.files)
        result.steps = [
            Step(label, "run", argv, percent=True, cwd=out_dir),
            Step("Disc-Inhalt prüfen", "verify", verify="wit"),
        ]
        _note_wit_cwd(result, out_dir)

    elif target.id in ("wbfs_extract", "wia_extract"):
        out_dir = (options.get("out_dir") or "").strip() or os.path.dirname(primary)
        out_path = os.path.join(out_dir, _stem(primary) + ".iso")
        argv = [binary, "copy", "-P", "--overwrite"]
        if options.get("trunc", True):
            argv.append("--trunc")
        argv += [primary, os.path.basename(out_path)]
        result.output = out_path
        result.steps = [
            Step("ISO schreiben", "run", argv, percent=True, cwd=out_dir),
            Step("Disc-Inhalt prüfen", "verify", verify="wit"),
        ]
        _note_wit_cwd(result, out_dir)

    elif target.id in ("rvz", "rvz_extract"):
        out_dir = (options.get("out_dir") or "").strip() or os.path.dirname(primary)
        suffix = ".rvz" if target.id == "rvz" else ".iso"
        out_path = os.path.join(out_dir, _stem(primary) + suffix)
        user_dir = dolphin_user_dir()
        argv = [binary, "convert", "-u", user_dir, "-i", primary, "-o", out_path, "-f"]
        if target.id == "rvz":
            method, level = RVZ_COMPRESSION.get(
                options.get("compression") or "Zstandard 5 (Standard)", ("zstd", "5")
            )
            argv += ["rvz", "-b", RVZ_BLOCK.get(options.get("block") or "", "131072")]
            argv += ["-c", method, "-l", level]
            label = "RVZ schreiben"
        else:
            argv.append("iso")
            label = "ISO schreiben"
        result.output = out_path
        disc_bytes = detect.rvz_disc_size(primary) or wit_iso_bytes(primary) or 0
        if target.id == "rvz":
            # Die Zieldatei ist unbekannt groß — die Quelle wird aber komplett
            # gelesen, also taugt ihr rchar-Zähler als Fortschritt.
            step = Step(label, "run", argv, watch_read=primary)
        else:
            step = Step(label, "run", argv, watch_path=out_path, watch_bytes=disc_bytes, watch_read=primary)
        result.steps = [
            step,
            Step("Disc-Inhalt prüfen", "verify", verify="dolphin"),
        ]
        result.notes.append(
            "Prüfung vergleicht den SHA1 des Disc-Inhalts (dolphin-tool verify -a sha1) — "
            "kein Fortschrittsbalken, dolphin-tool meldet keinen"
        )

    elif target.id in CHAIN_TARGETS:
        kind, source_kind = target.id.split("_from_")
        out_dir = (options.get("out_dir") or "").strip() or os.path.dirname(primary)
        suffix = {"rvz": ".rvz", "wbfs": ".wbfs", "wia": ".wia"}[kind]
        out_path = os.path.join(out_dir, _stem(primary) + suffix)
        staging = chain_iso_path(primary, media_set.uid)
        wit_bin = registry.path("wit")
        dolphin_bin = registry.path("dolphin-tool")
        user_dir = dolphin_user_dir()
        result.output = out_path
        result.staging = staging
        result.cleanup = [staging]
        result.notes.append(
            f"Zwischen-ISO {os.path.basename(staging)} in {os.path.dirname(staging)} "
            "(wird nach dem Lauf in jedem Fall gelöscht)"
        )
        steps: list[Step] = []
        if source_kind in ("wbfs", "wia"):
            # WBFS/WIA haben keinen verlässlichen Datengrößen-Wert für dolphin-tool
            # — also erst mit wit eine ISO schreiben.
            steps.append(
                Step(
                    f"ISO aus {source_kind.upper()} schreiben",
                    "run",
                    [
                        wit_bin, "copy", "-P", "--trunc", "--overwrite", "--psel", "data",
                        primary, os.path.basename(staging),
                    ],
                    percent=True,
                    cwd=os.path.dirname(staging),
                )
            )
            steps.append(Step("ISO prüfen", "verify", verify="wit_stage", verify_tool="wit"))
        else:
            steps.append(
                Step(
                    "ISO aus RVZ schreiben",
                    "run",
                    [dolphin_bin, "convert", "-u", user_dir, "-i", primary, "-o", staging, "-f", "iso"],
                    watch_path=staging,
                    watch_bytes=detect.rvz_disc_size(primary) or wit_iso_bytes(primary) or 0,
                    watch_read=primary,
                )
            )
            steps.append(Step("ISO prüfen", "verify", verify="dolphin_stage", verify_tool="dolphin-tool"))
        if kind == "rvz":
            method, level = RVZ_COMPRESSION.get(
                options.get("compression") or "Zstandard 5 (Standard)", ("zstd", "5")
            )
            steps.append(
                Step(
                    "RVZ schreiben",
                    "run",
                    [
                        dolphin_bin, "convert", "-u", user_dir, "-i", staging, "-o", out_path,
                        "-f", "rvz", "-b", RVZ_BLOCK.get(options.get("block") or "", "131072"),
                        "-c", method, "-l", level,
                    ],
                    watch_read=staging,
                )
            )
            steps.append(
                Step("Disc-Inhalt prüfen", "verify", verify="dolphin_stage_out", verify_tool="dolphin-tool")
            )
        else:
            wit_argv = [wit_bin, "copy", "-P", "--trunc", "--overwrite"]
            if kind == "wbfs":
                wit_argv += ["--raw"] if "Alles" in (options.get("psel") or "") else ["--psel", "data"]
                label = "WBFS schreiben"
            else:
                wit_argv.append("--wia")
                codec = WIA_COMPRESSION.get(options.get("compression") or "Standard (LZMA 5)", "lzma.5")
                wit_argv += ["--compression", codec]
                label = "WIA schreiben"
            wit_argv += [staging, os.path.basename(out_path)]
            steps.append(Step(label, "run", wit_argv, percent=True, cwd=out_dir))
            steps.append(Step("Disc-Inhalt prüfen", "verify", verify="wit_stage_out", verify_tool="wit"))
        result.steps = steps
        _note_wit_cwd(result, out_dir)

    elif target.id == "iso_cue":
        out_dir = (options.get("out_dir") or "").strip() or os.path.dirname(primary)
        result.output = os.path.join(out_dir, _stem(primary) + ".cue")
        result.steps = [
            Step("Rohsektoren schreiben (MODE1/2352)", "internal", func="iso_to_mode1cue"),
            Step("Rohspur prüfen", "verify", verify="mode1cue"),
        ]

    elif target.id == "cdi_extract":
        out_dir = (options.get("out_dir") or "").strip() or os.path.dirname(primary)
        chosen_cdi = _format_choice(options, target, media_set) or "GDI (Dreamcast, ein Cuesheet)"
        if "ISO" in chosen_cdi:
            target_dir = os.path.join(out_dir, _stem(primary))
            result.output = target_dir
            result.steps = [
                Step("CDI auspacken", "run", [binary, primary, target_dir, "-iso"]),
                Step("Spuren prüfen", "verify", verify="cdi"),
            ]
        elif chosen_cdi.startswith("CUE"):
            target_dir = os.path.join(out_dir, _stem(primary))
            result.output = target_dir
            result.steps = [
                Step("CDI auspacken", "run", [binary, primary, target_dir, "-bin"]),
                Step("Spuren prüfen", "verify", verify="cdi"),
            ]
        else:
            # GDI: cdirip packt in den Zwischenspeicher, der Umbau schreibt ins Ziel
            staging = chain_dir(primary, media_set.uid)
            os.makedirs(staging, exist_ok=True)
            out_path = os.path.join(out_dir, _stem(primary) + ".gdi")
            result.output = out_path
            result.staging = staging
            result.cleanup = [staging]
            result.notes.append(
                f"Spuren werden in {staging} ausgepackt und nach dem Lauf gelöscht"
            )
            result.steps = [
                Step("CDI auspacken", "run", [binary, primary, staging, "-bin", "-raw"]),
                Step("GDI schreiben", "internal", func="cdi_tracks_to_gdi"),
                Step("GDI prüfen", "verify", verify="gdi"),
            ]

    elif target.id == "ps3_folder_iso":
        folder = primary.rstrip("/")
        name = (options.get("name") or "").strip() or os.path.basename(folder) + ".iso"
        if not name.lower().endswith(".iso"):
            name += ".iso"
        out_dir = (options.get("out_dir") or "").strip() or os.path.dirname(folder)
        out_path = os.path.join(out_dir, name)
        result.output = out_path
        result.steps = [
            Step(
                "ISO schreiben",
                "run",
                [binary],
                # makeps3iso fragt Ordner und Zielname interaktiv ab
                input_text=f"{folder}\n{out_path}\n\n",
                watch_path=out_path,
            ),
            Step("Dateibaum prüfen", "verify", verify="ps3_iso", verify_tool="xorriso"),
        ]

    elif target.id == "ps3_decrypt":
        from . import ps3dec

        # Rohwert durchreichen: ps3dec.plan wählt den Standard (neben dem Image oder
        # lokal, wenn das Image auf einem Share liegt, der keine Löcher stanzen kann).
        key_dir = (options.get("key_dir") or "").strip()
        key_file = (options.get("key") or "").strip() or None
        job = ps3dec.plan(primary, key_dir, (options.get("out_dir") or "").strip(), key_file)
        out_dir = job.out_dir
        result.output = job.final
        if not job.ok:
            result.blocked = job.blocked
            return result
        result.steps = [
            Step(
                "Entschlüsseln",
                "run",
                ps3dec.command(binary, job),
                cwd=out_dir,
                # PS3Dec schreibt keine Prozente: die wachsende Arbeitsdatei ist der Fortschritt.
                # Auf Linux schreibt PS3Dec erst in .part und benennt am Ende um, auf Windows
                # (gleiche Rust-Version 3.0.0) ebenso; watch_alt deckt beides ab.
                watch_path=job.part,
                watch_alt=job.output,
                watch_bytes=os.path.getsize(primary),
            ),
            # Erst nach erfolgreichem Lauf: Original → „(encrypted)“, Ergebnis → Originalname
            Step("Namen tauschen", "internal", func="ps3_swap"),
            Step("Ergebnis prüfen", "verify", verify="ps3_decrypt"),
        ]
        # Nach erfolgreichem Lauf bleibt nur die .resume-Datei von PS3Dec liegen
        result.tidy = [job.output + ps3dec.RESUME_SUFFIX]

    elif target.id == "ps3_iso_folder":
        out_base = (options.get("out_dir") or "").strip() or os.path.dirname(primary)
        target_dir = os.path.join(out_base, _stem(primary))
        result.output = target_dir
        result.steps = [
            Step(
                "ISO auspacken",
                "run",
                [binary],
                input_text=f"{primary}\n{target_dir}\n\n",
            ),
            Step("Dateibaum prüfen", "verify", verify="folder_tree"),
        ]

    elif target.id == "ps3_split":
        out_dir = (options.get("out_dir") or "").strip() or os.path.dirname(primary)
        staging = chain_dir(primary, media_set.uid)
        os.makedirs(staging, exist_ok=True)
        copy = os.path.join(staging, os.path.basename(primary))
        result.output = out_dir
        result.staging = copy
        result.cleanup = [staging]
        result.notes.append(
            f"Zwischenkopie in {staging} (wird nach dem Lauf in jedem Fall gelöscht) — splitps3iso "
            "schreibt die Teile neben seine Eingabe"
        )
        result.expected_bytes = os.path.getsize(primary) if os.path.isfile(primary) else 0
        result.steps = [
            Step("Quelle in den Cache kopieren", "internal", func="stage_source"),
            Step("In 4-GB-Teile zerlegen", "run", [binary], input_text=f"{copy}\n\n"),
            Step("Teile ins Ziel verschieben", "internal", func="move_split_parts"),
            Step("Teile prüfen", "verify", verify="ps3_parts"),
        ]

    elif target.id == "iso_folder":
        out_base = (options.get("out_dir") or "").strip()
        subdir = bool(options.get("subdir", True))
        if out_base:
            target_dir = os.path.join(out_base, _stem(primary)) if subdir else out_base
        else:
            target_dir = os.path.join(os.path.dirname(primary), _stem(primary))
        argv = [binary, "-osirrox", "on", "-indev", primary, "-extract", "/", target_dir]
        result.output = target_dir
        result.steps = [
            Step("Image auspacken", "run", argv),
            Step("Dateibaum prüfen", "verify", verify="iso_tree"),
        ]

    elif target.id == "iso_build":
        folder = primary.rstrip("/")
        volume = ((options.get("volume") or "").strip() or os.path.basename(folder))[:32]
        name = (options.get("name") or "").strip() or os.path.basename(folder) + ".iso"
        if not name.lower().endswith(".iso"):
            name += ".iso"
        out_dir = (options.get("out_dir") or "").strip() or os.path.dirname(folder)
        out_path = os.path.join(out_dir, name)
        extensions = options.get("extensions") or "Rock Ridge + Joliet (Standard)"
        argv = [binary, "-as", "mkisofs", "-o", os.path.basename(out_path), "-V", volume]
        if "Rock Ridge" in extensions:
            argv.append("-R")
        if "Joliet" in extensions:
            argv.append("-J")
        # Level 3 erlaubt Dateien über 4 GB (PS2-ISOs mit großen Archiven)
        argv += ["-iso-level", "3", folder]
        result.output = out_path
        result.steps = [
            Step("ISO schreiben", "run", argv, cwd=out_dir),
            Step("Dateibaum prüfen", "verify", verify="iso_tree"),
        ]

    elif target.id == "cso":
        out_dir = (options.get("out_dir") or "").strip() or os.path.dirname(primary)
        zso = maxcso_wants_zso(options)
        out_path = os.path.join(out_dir, _stem(primary) + (".zso" if zso else ".cso"))
        source_for_tool = primary
        steps: list[Step] = []
        if is_fuse_path(primary):
            # maxcso liest über FUSE nur ~0,7 MB/s (gemessen), lokal 36 MB/s
            staging = chain_iso_path(primary, media_set.uid)
            source_for_tool = staging
            result.staging = staging
            result.cleanup = [staging]
            result.notes.append(
                "Quelle liegt auf einer GVFS-Freigabe — wird lokal zwischengespeichert, "
                "weil maxcso dort nur etwa 0,7 MB/s liest"
            )
            steps.append(Step("Quelle in den Cache kopieren", "internal", func="stage_source"))
        argv = [binary, "--quiet", "--threads=" + str(max(1, os.cpu_count() or 1))]
        argv += maxcso_level_args(zso, options.get("level") or "")
        argv += ["-o", os.path.basename(out_path), source_for_tool]
        result.output = out_path
        steps += [
            Step("Image packen", "run", argv, cwd=out_dir, watch_read=source_for_tool),
            Step("Inhalt prüfen", "verify", verify="cso"),
        ]
        result.steps = steps

    elif target.id == "cso_extract":
        out_dir = (options.get("out_dir") or "").strip() or os.path.dirname(primary)
        out_path = os.path.join(out_dir, _stem(primary) + ".iso")
        argv = [binary, "--quiet", "--decompress", "-o", os.path.basename(out_path), primary]
        result.output = out_path
        result.steps = [
            Step("ISO schreiben", "run", argv, cwd=out_dir),
            Step("Inhalt prüfen", "verify", verify="cso"),
        ]

    elif target.id == "pbp_from_iso":
        out_dir = (options.get("out_dir") or "").strip() or os.path.dirname(primary)
        psp_folder = bool(options.get("psp_folder", False))
        target_dir = os.path.join(out_dir, psp_folder_name(media_set)) if psp_folder else out_dir
        out_path = os.path.join(target_dir, "EBOOT.PBP" if psp_folder else _stem(primary) + ".pbp")
        pack_name = "EBOOT" if psp_folder else "%FILENAME%"
        level = {
            "9 (kleinste, langsam)": "9",
            "5 (Standard)": "5",
            "1 (schnell)": "1",
            "0 (ohne)": "0",
        }.get(options.get("level") or "5 (Standard)", "5")
        staging = chain_dir(primary, media_set.uid)
        os.makedirs(staging, exist_ok=True)
        cue = os.path.join(staging, "image.cue")
        result.output = out_path
        result.staging = staging
        result.cleanup = [staging]
        result.expected_bytes = os.path.getsize(primary) if os.path.isfile(primary) else 0
        result.notes.append(
            f"Zwischen-Rohspur in {staging} (wird nach dem Lauf in jedem Fall gelöscht)"
        )
        steps = [
            Step("Rohsektoren schreiben (MODE1/2352)", "internal", func="iso_to_rawcue"),
            Step("Rohspur prüfen", "verify", verify="rawcue"),
            Step(
                "EBOOT schreiben",
                "run",
                [binary, "-i", cue, "-o", target_dir, "-l", level, "-x", "-f", pack_name],
                percent=True,
            ),
        ]
        if psp_folder:
            steps.append(Step("Als EBOOT.PBP benennen", "internal", func="normalize_eboot"))
        steps.append(Step("EBOOT-Titel setzen", "internal", func="set_pbp_title"))
        steps.append(Step("Disc prüfen", "verify", verify="pbp"))
        result.steps = steps

    elif target.id in ("pbp_iso", "pbp_chd"):
        out_dir = (options.get("out_dir") or "").strip() or os.path.dirname(primary)
        staging = chain_dir(primary, media_set.uid)
        os.makedirs(staging, exist_ok=True)
        result.staging = staging
        result.expected_bytes = os.path.getsize(primary) if os.path.isfile(primary) else 0
        result.cleanup = [staging]
        result.notes.append(f"Zwischen-CUE/BIN in {staging} (wird nach dem Lauf in jedem Fall gelöscht)")
        # Beim CHD-Ziel ist das Ziel-Werkzeug chdman — PSXPackager extra dazuholen
        packer = registry.path("psxpackager")
        if not packer:
            result.blocked = "PSXPackager fehlt (install.sh --tools)"
            return result
        steps = [
            Step(
                "EBOOT auspacken",
                "run",
                [packer, "-i", primary, "-o", staging, "-x", "-f", "%FILENAME%"],
                percent=True,
            )
        ]
        if target.id == "pbp_iso":
            result.output = os.path.join(out_dir, _stem(primary) + ".iso")
            steps.append(Step("ISO schreiben", "internal", func="cue_to_iso"))
            steps.append(Step("ISO prüfen", "verify", verify="iso"))
        else:
            result.output = os.path.join(out_dir, _stem(primary) + ".chd")
            chdman = registry.path("chdman")
            codec = CODEC_ARGS.get(("chd_cd", options.get("compression") or "Standard"))
            argv = [chdman, "createcd", "-i", os.path.join(staging, _stem(primary) + ".cue"),
                    "-o", result.output, "-f"]
            if codec:
                argv += ["-c", codec]
            hunk = int(options.get("hunk") or 0)
            if hunk > 0:
                argv += ["-hs", str(hunk)]
            steps.append(Step("CHD erzeugen", "run", argv, percent=True))
            steps.append(Step("CHD prüfen", "verify", verify="chd"))
        result.steps = steps

    elif target.id == "archive_extract":
        out_dir = (options.get("out_dir") or "").strip() or os.path.dirname(primary)
        result.output = os.path.join(out_dir, _stem(primary))
        # -bb1 nennt die Einträge, -bsp1 schreibt den Gesamtfortschritt auf stdout —
        # ohne beides ist 7-Zip beim Weiterleiten der Ausgabe stumm.
        argv = [binary, "x", "-y", "-bb1", "-bsp1", "-o" + result.output, primary]
        result.steps = [
            Step("Archiv entpacken", "run", argv, percent=True),
            Step("Dateibaum prüfen", "verify", verify="archive"),
        ]

    elif target.id in CONVERT_BY_ID:
        result = _convert_plan(CONVERT_BY_ID[target.id], target, media_set, options, primary, result)

    elif target.id == "rom_pack":
        chosen = _format_choice(options, target, media_set)
        suffix = ".7z" if chosen.strip().upper() == "7Z" else ".zip"
        out_dir = (options.get("out_dir") or "").strip() or os.path.dirname(primary)
        result.output = os.path.join(out_dir, _stem(primary) + suffix)
        result.expected_bytes = os.path.getsize(primary) if os.path.isfile(primary) else 0
        run_step = Step(
            f"Als {suffix.lstrip('.').upper()} packen",
            "internal",
            func="rom_pack",
            percent=True,
        )
        result.steps = [
            run_step,
            Step("Archiv prüfen", "verify", verify="rom_pack"),
        ]

    elif target.id == "files":
        out_dir = (options.get("out_dir") or "").strip() or os.path.dirname(primary)
        result.output = os.path.join(out_dir, _stem(primary))
        steps = []
        kind = media_set.kind
        if kind == "pbp":
            if len([ref for ref in media_set.files if ref.path.lower().endswith(".pbp")]) > 1:
                result.blocked = "Mehrfach-Disc-EBOOT: bitte erst zu CUE/BIN je Disc auspacken"
                return result
            staging = chain_dir(primary, media_set.uid)
            os.makedirs(staging, exist_ok=True)
            result.staging = staging
            result.cleanup = [staging]
            result.notes.append(f"Zwischen-CUE/BIN in {staging} (wird nach dem Lauf in jedem Fall gelöscht)")
            packer = registry.path("psxpackager")
            if not packer:
                result.blocked = "PSXPackager fehlt (install.sh --tools)"
                return result
            steps.append(
                Step(
                    "EBOOT auspacken",
                    "run",
                    [packer, "-i", primary, "-o", staging, "-x", "-f", "%FILENAME%"],
                    percent=True,
                )
            )
        steps.append(Step("Dateien schreiben", "internal", func="iso_to_folder"))
        steps.append(Step("Dateibaum prüfen", "verify", verify="folder_tree"))
        result.steps = steps

    elif target.id in ("pbp", "pbp_from_chd"):
        out_dir = (options.get("out_dir") or "").strip() or os.path.dirname(primary)
        # Für echte PSPs: PSP/GAME/<Spiel>/EBOOT.PBP — PSXPackager schreibt mit
        # "-f EBOOT" direkt EBOOT.pbp in den Zielordner.
        psp_folder = bool(options.get("psp_folder", False))
        target_dir = os.path.join(out_dir, psp_folder_name(media_set)) if psp_folder else out_dir
        out_path = os.path.join(target_dir, "EBOOT.PBP" if psp_folder else _stem(primary) + ".pbp")
        pack_name = "EBOOT" if psp_folder else "%FILENAME%"
        level = {
            "9 (kleinste, langsam)": "9",
            "5 (Standard)": "5",
            "1 (schnell)": "1",
            "0 (ohne)": "0",
        }.get(options.get("level") or "5 (Standard)", "5")
        result.output = out_path
        if target.id == "pbp":
            argv = [binary, "-i", primary, "-o", target_dir, "-l", level, "-x", "-f", pack_name]
            result.steps = [
                Step("EBOOT schreiben", "run", argv, percent=True),
                *(
                    [Step("Als EBOOT.PBP benennen", "internal", func="normalize_eboot")]
                    if psp_folder
                    else []
                ),
                Step("EBOOT-Titel setzen", "internal", func="set_pbp_title"),
                Step("Disc prüfen", "verify", verify="pbp"),
            ]
        else:
            # chdman kann CUE/BIN, PSXPackager braucht CUE/BIN — also erst
            # auspacken, dann (bei mehreren Discs über eine Playlist) packen,
            # danach den Zwischenordner löschen.
            discs = [ref.path for ref in media_set.files if ref.path.lower().endswith(".chd")]
            if not discs:
                result.blocked = "keine CHD im Satz"
                return result
            for chd in discs:
                header = detect.chd_header(chd) or {}
                if header.get("type") not in (None, "cd"):
                    result.blocked = f"nur CD-CHDs (PS1): {os.path.basename(chd)} hat einen DVD-Container"
                    return result
            staging = chain_dir(primary, media_set.uid)
            result.staging = staging
            result.cleanup = [staging]
            result.notes.append(
                f"Zwischen-CUE/BIN in {staging} (wird nach dem Lauf in jedem Fall gelöscht)"
            )
            chdman = registry.path("chdman")
            steps = []
            cues = []
            for chd in discs:
                cue = os.path.join(staging, _stem(chd) + ".cue")
                cues.append(cue)
                label = f"CUE/BIN aus CHD ({_stem(chd)})" if len(discs) > 1 else "CUE/BIN aus CHD schreiben"
                steps.append(
                    Step(label, "run", [chdman, "extractcd", "-i", chd, "-o", cue, "-f"], percent=True)
                )
            steps.append(Step("Quell-CHD prüfen", "verify", verify="chd_source", verify_tool="chdman"))
            if len(cues) > 1:
                pack_input = os.path.join(staging, _stem(primary) + ".m3u")
                result.playlist = cues
                steps.append(Step("Playlist für die Zwischen-CUEs", "internal", func="write_chain_m3u"))
            else:
                pack_input = cues[0]
            steps.append(
                Step(
                    "EBOOT schreiben",
                    "run",
                    [binary, "-i", pack_input, "-o", target_dir, "-l", level, "-x", "-f", pack_name],
                    percent=True,
                )
            )
            if psp_folder:
                steps.append(Step("Als EBOOT.PBP benennen", "internal", func="normalize_eboot"))
            steps.append(Step("EBOOT-Titel setzen", "internal", func="set_pbp_title"))
            steps.append(Step("Disc prüfen", "verify", verify="pbp"))
            result.steps = steps

    elif target.id == "pbp_extract":
        out_dir = (options.get("out_dir") or "").strip() or os.path.dirname(primary)
        argv = [binary, "-i", primary, "-o", out_dir, "-x", "-f", "%FILENAME%"]
        result.output = out_dir
        result.steps = [
            Step("CUE/BIN schreiben", "run", argv, percent=True),
            Step("Disc prüfen", "verify", verify="cue_extract"),
        ]

    else:
        result.blocked = "noch nicht eingebaut"
    return result


def _apply_verify_option(result: Plan, options: dict) -> None:
    """„Nach dem Lauf prüfen“ abschaltbar (Checkbox im Fenster)."""
    value = options.get("verify", True)
    wanted = value if isinstance(value, bool) else str(value).lower() not in ("false", "0", "nein", "no")
    if wanted:
        return
    dropped = [step for step in result.steps if step.kind == "verify"]
    if not dropped:
        return
    result.steps = [step for step in result.steps if step.kind != "verify"]
    result.detail_hint = "ohne Prüfung"
    result.notes.append("Prüfung abgeschaltet — das Ergebnis wird nicht kontrolliert")


def plan(media_set, target: Target, options: dict, registry) -> Plan:
    """Plan inklusive Prüf-Option; ohne Prüfung fallen die verify-Schritte weg."""
    result = _plan_steps(media_set, target, options, registry)
    _apply_verify_option(result, options)
    return result


def _note_wit_cwd(plan, out_dir: str) -> None:
    """Explain why wit runs inside the target folder (relative output name).

    wit parses ``:`` as a container separator, so an absolute path into a GVFS
    share (``/run/user/1000/gvfs/smb-share:server=…``) is mangled to
    ``smb-share - server=…`` and every write fails with exit 80. Running wit
    with ``cwd`` = target folder and a bare file name avoids the colon.
    """
    if ":" in out_dir:
        plan.notes.append(
            "Zielpfad enthält ':' (GVFS-Freigabe): wit läuft im Zielordner und "
            "bekommt nur den Dateinamen, sonst verstümmelt es den Pfad"
        )


CODEC_ARGS = {
    ("chd_cd", "LZMA (cdlz, kleinste)"): "cdlz",
    ("chd_cd", "Deflate (cdzl, schnell)"): "cdzl",
    ("chd_cd", "FLAC (cdfl, Audio)"): "cdfl",
    ("chd_cd", "Zstandard (cdzs)"): "cdzs",
    ("chd_cd", "keine"): "none",
    ("chd_dvd", "LZMA"): "lzma",
    ("chd_dvd", "Deflate"): "zlib",
    ("chd_dvd", "Huffman"): "huff",
    ("chd_dvd", "FLAC"): "flac",
    ("chd_dvd", "Zstandard"): "zstd",
    ("chd_dvd", "keine"): "none",
}

# wit's --compression syntax is "[method][.level]"; the label is what settings
# store, so an unknown saved value must fall back instead of breaking the argv.
WIA_COMPRESSION = {
    "Standard (LZMA 5)": "lzma.5",
    "Beste (LZMA 7, kleinste)": "lzma.7",
    "Schnell (BZIP2 3)": "bzip2.3",
    "keine": "none",
}

# Nominelle Disc-Größen: eine entpackte ISO ist so groß, nicht so groß wie die
# WBFS/RVZ — deshalb wird die Platzprüfung beim Entpacken daraus berechnet.
GC_ISO_BYTES = 1459978240
WII_ISO_BYTES = 4699979776
WII_DL_ISO_BYTES = 8511160320

# dolphin-tool nimmt Methode und Level getrennt entgegen; die Auswahl im GUI ist
# ein Label, gespeichert wird es in den Einstellungen — unbekannte Werte fallen
# auf zstd 5 zurück, damit ein altes settings.json den Plan nicht sprengt.
RVZ_COMPRESSION = {
    "Zstandard 5 (Standard)": ("zstd", "5"),
    "Zstandard 9 (kleiner)": ("zstd", "9"),
    "Zstandard 19 (kleinste, langsam)": ("zstd", "19"),
    "LZMA 9 (kleinste, sehr langsam)": ("lzma", "9"),
    "BZIP2 9 (mittel)": ("bzip2", "9"),
    "keine (nur Container)": ("none", "0"),
}
RVZ_BLOCK = {
    "128 KiB (empfohlen)": "131072",
    "64 KiB": "65536",
    "256 KiB": "262144",
    "1 MiB": "1048576",
}


def is_fuse_path(path: str) -> bool:
    """GVFS-Freigaben (SMB über FUSE) — dort lesen manche Werkzeuge sehr langsam."""
    return "/gvfs/" in path


def chain_iso_path(primary: str, uid: str) -> str:
    """Zwischen-ISO für die Ketten WBFS↔RVZ — im Cache, nicht neben dem Ziel."""
    folder = os.path.join(cache_base(), "chain")
    try:
        os.makedirs(folder, exist_ok=True)
    except OSError:
        folder = os.path.dirname(primary) or "."
    return os.path.join(folder, f"{_stem(primary)}-{uid}.tmp.iso")


def chain_dir(primary: str, uid: str) -> str:
    """Temporärer Ordner für Ketten, die mehrere Dateien brauchen (CUE + BIN)."""
    base = os.path.join(cache_base(), "chain")
    return os.path.join(base, f"{_stem(primary)}-{uid}")


def dolphin_user_dir() -> str:
    """Temp-/Benutzerordner für dolphin-tool (``-u``), im Cache statt in $HOME."""
    path = os.path.join(cache_base(), "dolphin", "user")
    try:
        os.makedirs(path, exist_ok=True)
    except OSError:
        return path
    return path


def wit_iso_bytes(path: str) -> int | None:
    """Size of the ISO wit writes for this disc, or ``None`` when unknown."""
    info = detect.disc_header_of(path)
    if not info:
        return None
    if info["platform"] == "gamecube":
        return GC_ISO_BYTES
    return WII_DL_ISO_BYTES if info.get("dual_layer") else WII_ISO_BYTES


def _convert_notes(spec: RomConvertSpec, src: str, dst: str, size: int) -> list[str]:
    """Erklärungstext zum Plan — je Familie ein Satz, abgeleitet aus der Aktion."""
    if spec.action == "byte_order_convert":
        return [f"Bytereihenfolge {src.lstrip('.')} → {dst.lstrip('.')}, Größe bleibt gleich"]
    if spec.action == "snes_convert":
        kopf = 512 if size % 1024 == 512 else 0
        return [
            f"{src} → {dst}: Kopierkopf {kopf} Byte → {512 if dst == '.smc' else 0} Byte, "
            "Nutzdaten bleiben bytegleich"
        ]
    if dst == ".smd":
        return [f"{src} → .smd: 512-Byte-Kopf, Daten in 16-KB-Blöcken verschachtelt"]
    if src == ".smd":
        return [f"{src} → {dst}: SMD wird entflechtet, 512-Byte-Kopf fällt weg"]
    return [f"{src} → {dst}: nur die Endung ändert sich, Bytes bleiben gleich"]


def _convert_plan(spec: RomConvertSpec, target, media_set, options: dict, primary: str, result):
    """Ein Zweig für alle ROM-Umwandlungen — Auswahl, Prüfungen, Schritte aus der Tabelle."""
    src_suffix = os.path.splitext(primary)[1].lower()
    state = rom_state(media_set)
    chosen = _format_choice(options, target, media_set, state)
    gewaehlt = next((suffix for suffix, text in spec.formats if text == chosen), None)
    if gewaehlt is None:
        result.blocked = f"Ausgabe {chosen!r} nicht verstanden"
        return result
    if spec.action == "byte_order_convert" and not state:
        result.blocked = "Bytereihenfolge nicht erkennbar (N64-Kopfzeile bzw. Jaguar-Regel)"
        return result
    if gewaehlt == src_suffix:
        result.blocked = f"Datei ist bereits {src_suffix} — bitte eine andere Ausgabe wählen"
        return result
    size = os.path.getsize(primary) if os.path.isfile(primary) else 0
    if "smd_blocks" in spec.checks and gewaehlt == ".smd" and size % 16384:
        # Das SMD-Format braucht volle 16-KB-Blöcke, sonst ist der Kopf später nicht erkennbar
        result.blocked = (
            f"Größe {size} B passt nicht in 16-KB-Blöcke — SMD kann das nicht abbilden "
            f"(Rest {size % 16384} B). Bitte .md, .gen oder .bin wählen."
        )
        return result
    out_dir = (options.get("out_dir") or "").strip() or os.path.dirname(primary)
    result.output = os.path.join(out_dir, _stem(primary) + gewaehlt)
    result.options["rom_state"] = state
    if spec.action == "byte_order_convert":
        # Die Byte-Ordnung selbst ist die Variante ohne Plattform-Präfix
        result.options["source_order"] = state.split(":", 1)[1] if ":" in state else state
        result.options["rom_order"] = gewaehlt.lstrip(".")
    if "jaguar_size" in spec.checks and size and size % (1024 * 1024):
        result.warnings.append(
            f"Größe {size} B ist kein Vielfaches von 1 MB — für Jaguar-ROMs ungewöhnlich"
        )
    if "smd_rest" in spec.checks and src_suffix == ".smd" and size % 16384:
        result.warnings.append(f"{size % 16384} Byte nach dem letzten 16-KB-Block bleiben roh")
    result.notes.extend(_convert_notes(spec, src_suffix, gewaehlt, size))
    result.steps = [
        Step(spec.step, "internal", func=spec.action, percent=spec.percent),
        Step("Ergebnis prüfen", "verify", verify=spec.verify),
    ]
    return result


def rom_state(media_set) -> str | None:
    """Zustand einer ROM-Quelle — bestimmt Kartenname und Auswahl.

    Eine Stelle für UI und Plan: die UI baute den Zustand zuerst selbst, der Plan rechnete
    mit der blossen Endung, und ein 32X-`.bin` wurde dadurch als Mega-Drive-Abbild behandelt
    (Ausgabe `.md` statt `.32x`).
    """
    if media_set is None or media_set.kind != "rom" or not media_set.primary:
        return None
    if media_set.rom_order:
        return media_set.rom_order
    endung = os.path.splitext(media_set.primary)[1].lower().lstrip(".")
    try:
        if media_set.platform == "n64":
            variante = detect.n64_order(media_set.primary)
        elif media_set.platform == "jaguar":
            variante = detect.jaguar_order(media_set.primary)
        elif media_set.platform in ("snes", "genesis", "sega32x"):
            variante = endung
        else:
            return None
    except OSError:
        return None
    if not variante:
        return None
    media_set.rom_order = f"{media_set.platform}:{variante}"
    return media_set.rom_order


def _format_choice(options: dict, target, media_set, state: str | None = None) -> str:
    """Gewähltes Ausgabeformat — ohne Angabe die Vorgabe für Plattform und Zustand.

    ``state`` ist der Zustand der Quelle (z. B. die N64-Ordnung). Steht die eigene
    Ordnung nicht in der Auswahl, fällt der Wert auf die erste zulässige Wahl zurück.
    """
    option = next((item for item in target.options if item.key == "format"), None)
    if option is None:
        return str(options.get("format") or "").strip()
    value = str(options.get("format") or "").strip()
    available = option.choices_for(media_set.platform, state)
    if value and (not available or value in available):
        return value
    return str(option.default_for(media_set.platform, state))


def dual_layer_hint(path: str) -> str:
    """Zusatz für Platzmeldungen, wenn das Image zwei Layer hat.

    Eine Dual-Layer-Disc braucht beim Entpacken/Zwischenspeichern die volle
    Disc-Größe (8,5 GB) — ohne den Hinweis wirkt die Meldung wie ein Rechenfehler.
    """
    info = detect.disc_header_of(path)
    dual = bool(info and info.get("dual_layer"))
    if not dual:
        # Ein RVZ trägt den Disc-Kopf nicht am Dateianfang — dort sagt die
        # gespeicherte Disc-Größe, ob zwei Layer drin sind.
        dual = (detect.rvz_disc_size(path) or 0) == WII_DL_ISO_BYTES
    if not dual:
        return ""
    # Disc-Größen werden dezimal gehandelt (8,5 GB), Dateisysteme binär (7,9 GiB)
    dezimal = f"{WII_DL_ISO_BYTES / 1e9:.1f}".replace(".", ",")
    binaer = f"{WII_DL_ISO_BYTES / 2**30:.1f}".replace(".", ",")
    return (
        f" — Dual-Layer-Image: {dezimal} GB Disc-Größe ({binaer} GiB), beide Layer bleiben erhalten"
    )


def network_mount(path: str) -> str | None:
    """Return the filesystem type when ``path`` sits on a FUSE/network mount.

    chdman schreibt beim Erzeugen kreuz und quer in die Zieldatei; auf
    GVFS/SMB-Mounts bleibt das hängen (nur der 227-Byte-Kopf landet auf der
    Platte). Lesen und sequenzielles Schreiben funktionieren dort.
    """
    try:
        real = os.path.realpath(path)
    except OSError:
        return None
    try:
        with open("/proc/mounts", encoding="utf-8") as handle:
            for line in handle:
                parts = line.split()
                if len(parts) < 3:
                    continue
                mount_point, fstype = parts[1], parts[2]
                if not fstype.startswith("fuse"):
                    continue
                if real == mount_point or real.startswith(mount_point.rstrip("/") + "/"):
                    return fstype
    except OSError:
        return None
    return None


def preflight(plan: Plan, registry, dry: bool = False) -> None:
    """Validate a plan right before running it; fills blocked/warnings/expected data.

    Mit ``dry`` wird nichts angelegt — der Trockenlauf meldet damit, was ein
    echter Lauf täte, ohne Zielordner zu erzeugen.
    """
    plan.dry = dry
    target = plan.target
    if not target.implemented:
        plan.blocked = plan.blocked or f"geplant für {target.planned_version or 'später'}"
        return
    usable, reason = availability(target, registry)
    if not usable:
        plan.blocked = plan.blocked or reason
        return
    binary = registry.path(target.tool) if target.tool else None

    if target.id == "ps3_decrypt":
        from . import ps3dec

        options = plan.options
        job = ps3dec.plan(
            plan.media_set.primary,
            (options.get("key_dir") or "").strip(),
            (options.get("out_dir") or "").strip(),
            (options.get("key") or "").strip() or None,
        )
        if not job.ok:
            plan.blocked = job.blocked
            return
        offen, warum = ps3dec.already_open(plan.media_set.primary)
        if offen:
            plan.blocked = f"nichts zu entschlüsseln: {warum}"
            return
        plan.expected = {"bytes": os.path.getsize(plan.media_set.primary)}
        return

    if target.id == "extract":
        if os.path.isdir(plan.output) and os.listdir(plan.output):
            plan.blocked = (
                f"Zielordner {plan.output} ist nicht leer — extract-xiso kann nicht in eine vorhandene "
                "Ordnerstruktur entpacken. Bitte leeren oder anderen Zielordner wählen."
            )
            return
        parent = os.path.dirname(plan.output.rstrip("/")) or "."
        if not os.path.isdir(parent):
            try:
                if plan.dry:
                    pass
                else:
                    os.makedirs(parent, exist_ok=True)
            except OSError as exc:
                plan.blocked = f"Zielordner {parent} nicht anlegbar: {exc}"
        if not os.path.isfile(plan.media_set.primary):
            plan.blocked = "Quelldatei fehlt"
            return
        total, entries, code = verify.listing_total(plan.media_set.primary, binary)
        if code == 0 and entries:
            plan.expected_files = entries
        if code == 0 and total:
            plan.expected_bytes = total

    elif target.id == "create":
        if os.path.exists(plan.output):
            plan.warnings.append(f"{plan.output} existiert bereits und wird überschrieben")
        parent = os.path.dirname(plan.output.rstrip("/")) or "."
        if not os.path.isdir(parent):
            try:
                if plan.dry:
                    pass
                else:
                    os.makedirs(parent, exist_ok=True)
            except OSError as exc:
                plan.blocked = f"Zielordner {parent} nicht anlegbar: {exc}"
        if not os.path.isdir(plan.media_set.primary):
            plan.blocked = "Quellordner fehlt"
            return
        files, _total = verify.count_tree(plan.media_set.primary)
        if files:
            plan.expected_files = files

    elif target.id == "rewrite":
        source = plan.media_set.primary
        if plan.media_set.platform == "xbox360":
            plan.warnings.append(
                "Xbox 360: nur der Datenträgerbereich bleibt — Video- und Sicherheitssektoren "
                "gehen verloren (für RGH/Aurora in Ordnung, für ein Original-Laufwerk nicht)"
            )
        layout = detect.xiso_layout(source)
        if layout is None:
            plan.blocked = "keine XBOX-Signatur — kein Xbox-Image"
            return
        if layout.get("optimized"):
            plan.blocked = "bereits optimiert"
            return
        old_path = source + ".old"
        if os.path.exists(old_path):
            plan.blocked = f"{old_path} existiert bereits — bitte zuerst aufräumen"
            return
        plan.size_before = os.path.getsize(source)
        expected, entries, code = verify.listing_total(source, binary)
        if code != 0 or expected is None:
            plan.blocked = "Dateibaum nicht lesbar"
            return
        plan.expected_bytes = expected
        if entries:
            plan.expected_files = entries
        try:
            free = shutil.disk_usage(os.path.dirname(source) or ".").free
        except OSError:
            free = None
        needed = int(expected * 1.02) + 100 * 1024 * 1024
        if free is not None and free < needed:
            plan.blocked = f"zu wenig Platz: {human_size(free)} frei, {human_size(needed)} nötig"
            return
        plan.notes.append(
            f"Image {human_size(plan.size_before)} → Inhalt {human_size(expected)}, "
            f"frei {human_size(free) if free is not None else '?'}"
        )

    elif target.id == "xiso_iso":
        if not os.path.isfile(plan.media_set.primary):
            plan.blocked = "Quelldatei fehlt"
        try:
            free = shutil.disk_usage(os.path.dirname(os.path.abspath(plan.output)) or ".").free
        except OSError:
            free = None
        need = (plan.expected_bytes or 0) + 64 * 1024 * 1024
        if free is not None and free < need:
            plan.blocked = trf("zu wenig Platz: {free} frei, {need} nötig", free=human_size(free), need=human_size(need))

    elif target.id == "pbp_from_iso":
        if not os.path.isfile(plan.media_set.primary):
            plan.blocked = "Quelldatei fehlt"
            return
        source_size = os.path.getsize(plan.media_set.primary)
        folder = plan.staging or os.path.dirname(plan.output)
        try:
            free = shutil.disk_usage(folder if os.path.isdir(folder) else os.path.dirname(folder)).free
        except OSError:
            free = None
        # Rohspur (2352/2048) plus EBOOT
        need = int(source_size * 1.15) + source_size + 64 * 1024 * 1024
        if free is not None and free < need:
            plan.blocked = f"zu wenig Platz für die Rohspur: {human_size(free)} frei, {human_size(need)} nötig"
            return
        plan.notes.append(
            f"Rohspur bis {human_size(int(source_size * 1.15))}, "
            f"frei {human_size(free) if free is not None else '?'}"
        )

    elif target.id in ("pbp_iso", "pbp_chd", "files"):
        if not os.path.isfile(plan.media_set.primary):
            plan.blocked = "Quelldatei fehlt"
            return
        if target.id == "files" and os.path.isdir(plan.output) and os.listdir(plan.output):
            plan.blocked = (
                f"Zielordner {plan.output} ist nicht leer — bitte leeren oder anderen Zielordner wählen"
            )
            return
        if target.id == "files":
            need = 1024 * 1024 * 1024
        else:
            from . import pbp as pbp_mod

            psar = 0
            try:
                with open(plan.media_set.primary, "rb") as handle:
                    head = handle.read(pbp_mod.HEADER_SIZE)
                if len(head) == pbp_mod.HEADER_SIZE:
                    total = os.path.getsize(plan.media_set.primary)
                    psar = total - struct.unpack("<8I", head[8:40])[7]
            except (OSError, struct.error):
                psar = 0
            need = max(psar * 3, 512 * 1024 * 1024) + 64 * 1024 * 1024
        folder = plan.staging or os.path.dirname(plan.output)
        try:
            free = shutil.disk_usage(folder if os.path.isdir(folder) else os.path.dirname(folder)).free
        except OSError:
            free = None
        if free is not None and free < need:
            plan.blocked = f"zu wenig Platz: {human_size(free)} frei, {human_size(need)} nötig"
            return
        plan.notes.append(
            trf(
                "Platz für Zwischendateien: {need}, frei {free}",
                need=human_size(need),
                free=human_size(free) if free is not None else "?",
            )
        )

    elif target.id in ("pbp", "pbp_from_chd"):
        if not os.path.isfile(plan.media_set.primary):
            plan.blocked = "Quelldatei fehlt"
            return
        parent = os.path.dirname(plan.output.rstrip("/")) or "."
        folders = [parent, os.path.dirname(plan.staging) or parent]
        if plan.staging:
            folders.append(plan.staging)
        for folder in folders:
            if not os.path.isdir(folder):
                try:
                    if plan.dry:
                        pass
                    else:
                        os.makedirs(folder, exist_ok=True)
                except OSError as exc:
                    plan.blocked = f"Zielordner {folder} nicht anlegbar: {exc}"
                    return
        if os.path.exists(plan.output):
            plan.warnings.append(f"{plan.output} existiert bereits und wird überschrieben")
        for ref in plan.media_set.files:
            if not os.path.isfile(ref.path):
                plan.blocked = f"Quelldatei fehlt: {os.path.basename(ref.path)}"
                return
        need = int(plan.media_set.size * 1.2) + 64 * 1024 * 1024
        try:
            free = shutil.disk_usage(parent).free
        except OSError:
            free = None
        if free is not None and free < need:
            plan.blocked = f"zu wenig Platz: {human_size(free)} frei, {human_size(need)} nötig"
            return
        if plan.staging:
            try:
                free_stage = shutil.disk_usage(os.path.dirname(plan.staging)).free
            except OSError:
                free_stage = None
            stage_need = 64 * 1024 * 1024
            if plan.media_set.kind == "chd":
                header = detect.chd_header(plan.media_set.primary) or {}
                stage_need = int((header.get("logical") or 0) * 1.1) + 64 * 1024 * 1024
            if free_stage is not None and free_stage < stage_need:
                plan.blocked = (
                    f"zu wenig Platz für CUE/BIN: {human_size(free_stage)} frei, "
                    f"{human_size(stage_need)} nötig"
                )
                return
        plan.notes.append(
            f"Quelle {human_size(plan.media_set.size)}, frei {human_size(free) if free is not None else '?'}"
        )

    elif target.id == "pbp_extract":
        if not os.path.isfile(plan.media_set.primary):
            plan.blocked = "Quelldatei fehlt"
            return
        if os.path.isdir(plan.output) and os.listdir(plan.output):
            plan.blocked = (
                f"Zielordner {plan.output} ist nicht leer — bitte leeren oder einen anderen Zielordner wählen"
            )
            return
        # PSXPackager legt den Zielordner nicht an ("Could not find a part of
        # the path"), also selbst erzeugen.
        try:
            if plan.dry:
                pass
            else:
                os.makedirs(plan.output, exist_ok=True)
        except OSError as exc:
            plan.blocked = f"Zielordner {plan.output} nicht anlegbar: {exc}"
            return
        need = 800 * 1024 * 1024
        try:
            free = shutil.disk_usage(plan.output).free
        except OSError:
            free = None
        if free is not None and free < need:
            plan.blocked = f"zu wenig Platz: {human_size(free)} frei, {human_size(need)} nötig"
            return
        plan.notes.append(f"Quelle {human_size(os.path.getsize(plan.media_set.primary))}, frei {human_size(free) if free is not None else '?'}")

    elif target.id in ("chd_cd", "chd_dvd"):
        if not os.path.isfile(plan.media_set.primary):
            plan.blocked = "Quelldatei fehlt"
            return
        parent = os.path.dirname(plan.output.rstrip("/")) or "."
        if not os.path.isdir(parent):
            try:
                if plan.dry:
                    pass
                else:
                    os.makedirs(parent, exist_ok=True)
            except OSError as exc:
                plan.blocked = f"Zielordner {parent} nicht anlegbar: {exc}"
                return
        if os.path.exists(plan.output):
            plan.warnings.append(f"{plan.output} existiert bereits und wird überschrieben")
        space_dir = os.path.dirname(plan.staging) if plan.staging else parent
        for ref in plan.media_set.files:
            if not os.path.isfile(ref.path):
                plan.blocked = f"Quelldatei fehlt: {os.path.basename(ref.path)}"
                return
        need = int(plan.expected_bytes * 0.9) + 64 * 1024 * 1024
        try:
            free = shutil.disk_usage(space_dir).free
        except OSError:
            free = None
        if free is not None and free < need:
            plan.blocked = f"zu wenig Platz: {human_size(free)} frei, {human_size(need)} nötig"
            return
        plan.notes.append(f"Quelle {human_size(plan.expected_bytes)}, frei {human_size(free) if free is not None else '?'}")

    elif target.id == "cdi_extract":
        if not os.path.isfile(plan.media_set.primary):
            plan.blocked = "Quelldatei fehlt"
            return
        chosen = _format_choice(plan.options, plan.target, plan.media_set)
        if chosen.startswith("GDI"):
            # Eine Datei, kein Ordner: nur den Elternordner anlegen
            parent = os.path.dirname(plan.output) or "."
            try:
                if plan.dry:
                    pass
                else:
                    os.makedirs(parent, exist_ok=True)
            except OSError as exc:
                plan.blocked = f"Zielordner {parent} nicht anlegbar: {exc}"
                return
        else:
            if os.path.isdir(plan.output) and os.listdir(plan.output):
                plan.blocked = f"Zielordner {plan.output} ist nicht leer"
                return
            # cdirip wechselt in den Zielordner — er muss also schon existieren
            try:
                if plan.dry:
                    pass
                else:
                    os.makedirs(plan.output, exist_ok=True)
            except OSError as exc:
                plan.blocked = f"Zielordner {plan.output} nicht anlegbar: {exc}"
                return
            parent = os.path.dirname(plan.output) or "."
        need = 2 * os.path.getsize(plan.media_set.primary) + 64 * 1024 * 1024
        try:
            free = shutil.disk_usage(parent).free
        except OSError:
            free = None
        if free is not None and free < need:
            plan.blocked = f"zu wenig Platz: {human_size(free)} frei, {human_size(need)} nötig"
            return

    elif target.id == "ps3_folder_iso":
        folder = plan.media_set.primary.rstrip("/")
        if not os.path.isdir(folder):
            plan.blocked = "Quellordner fehlt"
            return
        sfo = os.path.join(folder, "PS3_GAME", "PARAM.SFO")
        if not os.path.isfile(sfo):
            plan.blocked = "kein PS3-Ordner: PS3_GAME/PARAM.SFO fehlt"
            return
        parent = os.path.dirname(plan.output) or "."
        if not os.path.isdir(parent):
            try:
                if plan.dry:
                    pass
                else:
                    os.makedirs(parent, exist_ok=True)
            except OSError as exc:
                plan.blocked = f"Zielordner {parent} nicht anlegbar: {exc}"
                return
        need = 0
        for root, _dirs, files in os.walk(folder):
            for name in files:
                try:
                    need += os.path.getsize(os.path.join(root, name))
                except OSError:
                    pass
        try:
            free = shutil.disk_usage(parent).free
        except OSError:
            free = None
        if free is not None and free < need + 64 * 1024 * 1024:
            plan.blocked = f"zu wenig Platz: {human_size(free)} frei, {human_size(need)} nötig"
            return
        plan.notes.append(f"Quellordner {human_size(need)}, frei {human_size(free) if free is not None else '?'}")

    elif target.id == "ps3_iso_folder":
        if not os.path.isfile(plan.media_set.primary):
            plan.blocked = "Quelldatei fehlt"
            return
        if os.path.isdir(plan.output) and os.listdir(plan.output):
            plan.blocked = f"Zielordner {plan.output} ist nicht leer"
            return
        parent = os.path.dirname(plan.output) or "."
        if not os.path.isdir(parent):
            try:
                if plan.dry:
                    pass
                else:
                    os.makedirs(parent, exist_ok=True)
            except OSError as exc:
                plan.blocked = f"Zielordner {parent} nicht anlegbar: {exc}"
                return
        need = os.path.getsize(plan.media_set.primary) + 64 * 1024 * 1024
        try:
            free = shutil.disk_usage(parent).free
        except OSError:
            free = None
        if free is not None and free < need:
            plan.blocked = f"zu wenig Platz: {human_size(free)} frei, {human_size(need)} nötig"
            return

    elif target.id == "ps3_split":
        if not os.path.isfile(plan.media_set.primary):
            plan.blocked = "Quelldatei fehlt"
            return
        size = os.path.getsize(plan.media_set.primary)
        if size <= 4 * 1024 * 1024 * 1024:
            plan.blocked = "Datei ist nicht größer als 4 GB — Zerlegen wäre sinnlos"
            return
        target_dir = plan.output
        if not os.path.isdir(target_dir):
            try:
                if plan.dry:
                    pass
                else:
                    os.makedirs(target_dir, exist_ok=True)
            except OSError as exc:
                plan.blocked = f"Zielordner {target_dir} nicht anlegbar: {exc}"
                return
        try:
            free = shutil.disk_usage(target_dir).free
        except OSError:
            free = None
        # Zwischenkopie im Cache und die Teile im Ziel
        need = 2 * size + 64 * 1024 * 1024
        if free is not None and free < need:
            plan.blocked = f"zu wenig Platz: {human_size(free)} frei, {human_size(need)} nötig"
            return

    elif target.id in CONVERT_BY_ID or target.id == "rom_pack":
        source = plan.media_set.primary
        if not os.path.isfile(source):
            plan.blocked = "Quelldatei fehlt"
            return
        if os.path.exists(plan.output):
            plan.warnings.append(f"{plan.output} existiert bereits und wird überschrieben")
        parent = os.path.dirname(plan.output.rstrip("/")) or "."
        if not os.path.isdir(parent):
            try:
                if plan.dry:
                    pass
                else:
                    os.makedirs(parent, exist_ok=True)
            except OSError as exc:
                plan.blocked = f"Zielordner {parent} nicht anlegbar: {exc}"
                return
        size = os.path.getsize(source)
        need = size + 16 * 1024 * 1024
        try:
            free = shutil.disk_usage(parent).free
        except OSError:
            free = None
        if free is not None and free < need:
            plan.blocked = f"zu wenig Platz: {human_size(free)} frei, {human_size(need)} nötig"
            return
        plan.notes.append(
            f"Quelle {human_size(size)}, frei {human_size(free) if free is not None else '?'}"
        )

    elif target.id == "archive_extract":
        source = plan.media_set.primary
        if not os.path.isfile(source):
            plan.blocked = "Archiv fehlt"
            return
        if os.path.isdir(plan.output) and os.listdir(plan.output):
            plan.blocked = (
                f"Zielordner {plan.output} ist nicht leer — bitte leeren oder einen anderen "
                "Zielordner wählen (7-Zip ersetzt vorhandene Dateien)"
            )
            return
        parent = os.path.dirname(plan.output.rstrip("/")) or "."
        if not os.path.isdir(parent):
            try:
                if plan.dry:
                    pass
                else:
                    os.makedirs(parent, exist_ok=True)
            except OSError as exc:
                plan.blocked = f"Zielordner {parent} nicht anlegbar: {exc}"
                return
        # Entpackt ist ein Archiv meist deutlich größer als die Datei selbst; die genaue
        # Größe steht erst in der Eintragsliste, also mit Reserve rechnen.
        size = os.path.getsize(source)
        need = int(size * 2.5) + 64 * 1024 * 1024
        try:
            free = shutil.disk_usage(parent).free
        except OSError:
            free = None
        if free is not None and free < need:
            plan.blocked = f"zu wenig Platz: {human_size(free)} frei, {human_size(need)} nötig"
            return
        plan.notes.append(
            f"Archiv {human_size(size)}, frei {human_size(free) if free is not None else '?'}"
        )

    elif target.id == "iso_folder":
        if not os.path.isfile(plan.media_set.primary):
            plan.blocked = "Quelldatei fehlt"
            return
        if os.path.isdir(plan.output) and os.listdir(plan.output):
            plan.blocked = (
                f"Zielordner {plan.output} ist nicht leer — bitte leeren oder einen anderen "
                "Zielordner wählen (xorriso ersetzt vorhandene Dateien nicht)"
            )
            return
        parent = os.path.dirname(plan.output.rstrip("/")) or "."
        if not os.path.isdir(parent):
            try:
                if plan.dry:
                    pass
                else:
                    os.makedirs(parent, exist_ok=True)
            except OSError as exc:
                plan.blocked = f"Zielordner {parent} nicht anlegbar: {exc}"
                return
        need = os.path.getsize(plan.media_set.primary) + 64 * 1024 * 1024
        try:
            free = shutil.disk_usage(parent).free
        except OSError:
            free = None
        if free is not None and free < need:
            plan.blocked = f"zu wenig Platz: {human_size(free)} frei, {human_size(need)} nötig"
            return
        plan.notes.append(
            f"Quelle {human_size(os.path.getsize(plan.media_set.primary))}, "
            f"frei {human_size(free) if free is not None else '?'}"
        )

    elif target.id == "iso_build":
        if not os.path.isdir(plan.media_set.primary):
            plan.blocked = "Quellordner fehlt"
            return
        if os.path.exists(plan.output):
            plan.warnings.append(f"{plan.output} existiert bereits und wird überschrieben")
        parent = os.path.dirname(plan.output.rstrip("/")) or "."
        if not os.path.isdir(parent):
            try:
                if plan.dry:
                    pass
                else:
                    os.makedirs(parent, exist_ok=True)
            except OSError as exc:
                plan.blocked = f"Zielordner {parent} nicht anlegbar: {exc}"
                return
        files, total = verify.count_tree(plan.media_set.primary)
        plan.expected_bytes = total or None
        plan.expected_files = files or None
        need = int(total * 1.05) + 64 * 1024 * 1024
        try:
            free = shutil.disk_usage(parent).free
        except OSError:
            free = None
        if free is not None and free < need:
            plan.blocked = f"zu wenig Platz: {human_size(free)} frei, {human_size(need)} nötig"
            return
        plan.notes.append(
            f"{files} Dateien, {human_size(total)}, ISO-Level 3, "
            f"frei {human_size(free) if free is not None else '?'}"
        )

    elif target.id in ("chd_extract_cd", "chd_extract_dvd"):
        if not os.path.isfile(plan.media_set.primary):
            plan.blocked = "Quelldatei fehlt"
            return
        parent = os.path.dirname(plan.output.rstrip("/")) or "."
        if not os.path.isdir(parent):
            try:
                if plan.dry:
                    pass
                else:
                    os.makedirs(parent, exist_ok=True)
            except OSError as exc:
                plan.blocked = f"Zielordner {parent} nicht anlegbar: {exc}"
                return
        if os.path.exists(plan.output):
            plan.warnings.append(f"{plan.output} existiert bereits und wird überschrieben")
        if plan.expected_bytes:
            iso_out = plan.output.lower().endswith(".iso") and plan.media_set.kind == "chd"
            need = int(plan.expected_bytes * (2.2 if iso_out else 1.0)) + 64 * 1024 * 1024
            try:
                free = shutil.disk_usage(parent).free
            except OSError:
                free = None
            if free is not None and free < need:
                plan.blocked = f"zu wenig Platz: {human_size(free)} frei, {human_size(need)} nötig"

    elif target.id in ("rvz", "rvz_extract"):
        if not os.path.isfile(plan.media_set.primary):
            plan.blocked = "Quelldatei fehlt"
            return
        parent = os.path.dirname(plan.output.rstrip("/")) or "."
        if not os.path.isdir(parent):
            try:
                if plan.dry:
                    pass
                else:
                    os.makedirs(parent, exist_ok=True)
            except OSError as exc:
                plan.blocked = f"Zielordner {parent} nicht anlegbar: {exc}"
                return
        if os.path.exists(plan.output):
            plan.warnings.append(f"{plan.output} existiert bereits und wird überschrieben")
        if target.id == "rvz":
            need = os.path.getsize(plan.media_set.primary) + 64 * 1024 * 1024
            plan.notes.append(
                f"Quelle {human_size(os.path.getsize(plan.media_set.primary))} — RVZ wird kleiner, "
                "die Prüfung vergleicht den SHA1 des Disc-Inhalts"
            )
        else:
            disk = wit_iso_bytes(plan.media_set.primary)
            need = (disk or 0) + 64 * 1024 * 1024
            if disk:
                plan.notes.append(f"ISO bis {human_size(disk)} (Disc-Größe)")
        if need:
            try:
                free = shutil.disk_usage(parent).free
            except OSError:
                free = None
            if free is not None and free < need:
                plan.blocked = (
                    f"zu wenig Platz: {human_size(free)} frei, {human_size(need)} nötig"
                    + dual_layer_hint(plan.media_set.primary)
                )

    elif target.id in CHAIN_TARGETS:
        if not os.path.isfile(plan.media_set.primary):
            plan.blocked = "Quelldatei fehlt"
            return
        parent = os.path.dirname(plan.output.rstrip("/")) or "."
        for folder in (parent, os.path.dirname(plan.staging) or "."):
            if not os.path.isdir(folder):
                try:
                    if plan.dry:
                        pass
                    else:
                        os.makedirs(folder, exist_ok=True)
                except OSError as exc:
                    plan.blocked = f"Zielordner {folder} nicht anlegbar: {exc}"
                    return
        if os.path.exists(plan.output):
            plan.warnings.append(f"{plan.output} existiert bereits und wird überschrieben")
        source_size = os.path.getsize(plan.media_set.primary)
        # Die Zwischen-ISO hat Disc-Größe (bei gescrubbten Quellen sparse, das
        # prüft aber niemand vorher) — deshalb beide Ordner getrennt prüfen.
        iso_need = (wit_iso_bytes(plan.media_set.primary) or source_size * 8) + 64 * 1024 * 1024
        try:
            free_cache = shutil.disk_usage(os.path.dirname(plan.staging) or ".").free
        except OSError:
            free_cache = None
        if free_cache is not None and free_cache < iso_need:
            plan.blocked = (
                f"zu wenig Platz für die Zwischen-ISO: {human_size(free_cache)} frei, "
                f"{human_size(iso_need)} nötig" + dual_layer_hint(plan.media_set.primary)
            )
            return
        out_need = source_size + 64 * 1024 * 1024
        try:
            free_out = shutil.disk_usage(parent).free
        except OSError:
            free_out = None
        if free_out is not None and free_out < out_need:
            plan.blocked = (
                f"zu wenig Platz: {human_size(free_out)} frei, {human_size(out_need)} nötig"
                + dual_layer_hint(plan.media_set.primary)
            )
            return
        plan.notes.append(
            f"Zwischen-ISO bis {human_size(iso_need - 64 * 1024 * 1024)} in "
            f"{os.path.dirname(plan.staging)}, frei {human_size(free_cache) if free_cache is not None else '?'}"
        )

    elif target.id in ("wbfs", "wia", "wbfs_extract", "wia_extract"):
        if not os.path.isfile(plan.media_set.primary):
            plan.blocked = "Quelldatei fehlt"
            return
        parent = os.path.dirname(plan.output.rstrip("/")) or "."
        if not os.path.isdir(parent):
            try:
                if plan.dry:
                    pass
                else:
                    os.makedirs(parent, exist_ok=True)
            except OSError as exc:
                plan.blocked = f"Zielordner {parent} nicht anlegbar: {exc}"
                return
        if os.path.exists(plan.output):
            plan.warnings.append(f"{plan.output} existiert bereits und wird überschrieben")
        if target.id in ("wbfs", "wia"):
            need = int((plan.expected_bytes or 0) * 1.0) + 64 * 1024 * 1024
            plan.notes.append(
                f"Quelle {human_size(plan.expected_bytes or 0)} — WBFS/WIA schrumpft durch Scrubbing, "
                "die Prüfung vergleicht den Disc-Inhalt (wit diff)"
            )
        else:
            # Die ISO hat die nominelle Disc-Größe, nicht die Größe der WBFS:
            # 1,36 GB (GameCube), 4,7 GB (Wii), 8,5 GB (Dual-Layer).
            need = (wit_iso_bytes(plan.media_set.primary) or 0) + 64 * 1024 * 1024
            if need:
                plan.notes.append(f"ISO bis {human_size(need - 64 * 1024 * 1024)} (Disc-Größe)")
        if need:
            try:
                free = shutil.disk_usage(parent).free
            except OSError:
                free = None
            if free is not None and free < need:
                plan.blocked = (
                    f"zu wenig Platz: {human_size(free)} frei, {human_size(need)} nötig"
                    + dual_layer_hint(plan.media_set.primary)
                )

    # Zielordner anlegen: chdman, maxcso und PSXPackager brechen mit Exit 1 ab,
    # wenn der Ordner nicht existiert (der Dialog legt ihn an, ein getippter
    # Pfad aber nicht).
    if plan.output and not plan.blocked and not os.path.isdir(plan.output):
        suffix = os.path.splitext(os.path.basename(plan.output))[1]
        parent = os.path.dirname(os.path.abspath(plan.output))
        if suffix and parent:
            try:
                if plan.dry:
                    pass
                else:
                    os.makedirs(parent, exist_ok=True)
            except OSError as exc:
                plan.blocked = f"Zielordner {parent} nicht anlegbar: {exc}"
