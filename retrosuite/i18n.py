"""Übersetzung der Oberfläche.

Deutsch ist die Quelle: die deutschen Texte im Code sind zugleich die Schlüssel.
Fehlt ein Eintrag, bleibt der deutsche Text stehen — die Oberfläche bricht nie.

Sprache: ``RETROSUITE_LANGUAGE`` (Umgebungsvariable, für Tests) oder die Einstellung
``language`` in der Konfiguration. Standard ist Englisch.
"""
from __future__ import annotations

import os
import re

LANGUAGES = ("en", "de")
LABELS = {"en": "English", "de": "Deutsch"}
DEFAULT = "en"

_language = os.environ.get("RETROSUITE_LANGUAGE") or DEFAULT
if _language not in LANGUAGES:
    _language = DEFAULT

# Deutsche Quelle → Englisch
EN: dict[str, str] = {
    # --- Fenster, Menüs, Reiter -------------------------------------------
    "(nicht möglich)": "(not possible)",
    "&Datei": "&File",
    "&Hilfe": "&Help",
    "&Konfiguration": "&Configuration",
    "Beenden": "Quit",
    "Über Retro Suite": "About Retro Suite",
    "Werkzeugstatus…": "Tool status…",
    "Sprache": "Language",
    "Konvertieren": "Convert",
    "Extras": "Extras",
    "Dateien hinzufügen": "Add files",
    "Dateien hinzufügen…": "Add files…",
    "Ordner hinzufügen": "Add folder",
    "Ordner hinzufügen…": "Add folder…",
    "Entfernen": "Remove",
    "Leeren": "Clear",
    "Prüfsumme der Datei anzeigen …": "Show the file's checksum …",
    "Discs und ROMs erkennen, umwandeln, prüfen — ein Set nach dem anderen":
        "Detect, convert and verify discs and ROMs — one set at a time",
    "Dateien oder Ordner hierher ziehen · erkannt wird am Inhalt, nicht an der Endung":
        "Drag files or folders here · detection is by content, not by extension",
    "Vorhandene Werkzeuge prüfen": "Check installed tools",
    # --- Kopfzeile, Bibliothek, Warteschlange ------------------------------
    "Profil …": "Profile …",
    "Profil speichern": "Save profile",
    "Set": "Set",
    "Plattform": "Platform",
    "Format": "Format",
    "Umfang": "Scope",
    "Detail": "Detail",
    "Ziel": "Target",
    "Status": "Status",
    "Fortschritt": "Progress",
    "Aufträge & Verlauf": "Jobs & history",
    "Verlauf": "History",
    "Aus Verlauf fortsetzen": "Resume from history",
    "Trockenlauf": "Dry run",
    "Starten": "Start",
    "Stoppen": "Stop",
    "Protokoll": "Log",
    "Nach dem Lauf prüfen": "Verify after the run",
    "In Warteschlange": "Add to queue",
    "Inhalt ansehen": "View contents",
    "Cue/M3U bearbeiten": "Edit cue/M3U",
    "Erledigte überspringen": "Skip finished sets",
    "In Warteschlange ({count})": "Add to queue ({count})",
    # --- Protokollzeilen aus dem Kern ------------------------------------
    "  {name}: {count} Einträge": "  {name}: {count} entries",
    "  kopiere {size} MB nach {target}": "  copying {size} MB to {target}",
    "  kopiere {size} MB in den Cache ({dir})": "  copying {size} MB into the cache ({dir})",
    "  schreibe {count} Rohsektoren (MODE2/Form1, 2352 Byte) nach {name}":
        "  writing {count} raw sectors (MODE2/Form1, 2352 bytes) to {name}",
    "  schreibe {count} MODE1/2352-Sektoren nach {name}":
        "  writing {count} MODE1/2352 sectors to {name}",
    "  schreibe {size} MB ans Ziel": "  writing {size} MB to the target",
    "  umbenannt: {src} → {dst}": "  renamed: {src} → {dst}",
    "  EBOOT-Titel: {old} → {new}": "  EBOOT title: {old} → {new}",
    "  {name}: {count} Disc(s)": "  {name}: {count} disc(s)",
    "  nur ein {ext} im Zielordner — keine Playlist nötig":
        "  only one {ext} in the target folder — no playlist needed",
    "  Playlist {name} mit {count} Discs: {discs}": "  playlist {name} with {count} discs: {discs}",
    "  Spur {number}: {size} Bytes Audio übernommen": "  track {number}: {size} bytes of audio copied",
    "  setze {cue} in ein ISO um": "  turning {cue} into an ISO",
    "  entpacke mit chdman nach CUE/BIN (im Cache)": "  extracting to CUE/BIN with chdman (in the cache)",
    "  chdman extractcd fehlgeschlagen: ": "  chdman extractcd failed: ",
    "  lese die Hunks direkt": "  reading the hunks directly",
    "  Daten-Track beginnt bei Frame {frame} ({count} Tracks) — überspringe Audio-Davor":
        "  data track starts at frame {frame} ({count} tracks) — skipping leading audio",
    "  Warnung: {size} Bytes sind kein Vielfaches von 4 — die letzten {rest} bleiben roh":
        "  warning: {size} bytes are not a multiple of 4 — the last {rest} stay raw",
    "  Hinweis: {rest} Byte passen in keinen 16-KB-Block — Rest bleibt roh":
        "  note: {rest} bytes do not fit a 16 KB block — the rest stays raw",
    "  {src} → {dst}: {payload} MB Nutzdaten, SMD-Kopf {head} Byte":
        "  {src} → {dst}: {payload} MB payload, SMD header {head} bytes",
    "  {src} → {dst}: Nutzdaten {payload} MB, Kopierkopf {head} → {head_new} Byte":
        "  {src} → {dst}: payload {payload} MB, copier header {head} → {head_new} bytes",
    "  packe {name} ({size} MB) als 7z, Stufe {level}": "  packing {name} ({size} MB) as 7z, level {level}",
    "  packe {name} ({size} MB) als ZIP, {method}": "  packing {name} ({size} MB) as ZIP, {method}",
    "  {audio} Audio-Sektoren und {form2} Form2-Sektoren übersprungen":
        "  skipped {audio} audio sectors and {form2} Form2 sectors",
    "interner Schritt {name} fehlt": "internal step {name} is missing",
    "✓ fertig in {sec} s": "✓ done in {sec} s",
    "  Platz für Zwischendateien: {need}, frei {free}": "  space for temporary files: {need}, free {free}",
    "Platz für Zwischendateien: {need}, frei {free}": "space for temporary files: {need}, free {free}",
    "zu wenig Platz: {free} frei, {need} nötig": "not enough space: {free} free, {need} needed",
    "ohne Kompression": "no compression",
    "abgebrochen": "cancelled",
    # --- Zustände der Aufträge -------------------------------------------
    "wartet": "waiting",
    "läuft": "running",
    "fertig": "done",
    "Fehler": "error",
    "abgebrochen": "cancelled",
    "übersprungen": "skipped",
    "Bereit.": "Ready.",
    "Werkzeuge holen und beenden (ohne Angabe: alles, was fehlt)": "fetch tools and exit (no argument: everything missing)",
    "nichts zu tun — alle Werkzeuge sind da": "nothing to do — every tool is present",
    "lädt {name} ohne root nach {pfad}": "downloads {name} without root into {pfad}",
    "baut": "builds",
    "holt": "downloads",
    "{was} {name} ohne root nach {pfad}": "{was} {name} without root into {pfad}",
    "nicht für Windows": "not available on Windows",
    "für Windows gibt es dieses Werkzeug nicht": "this tool has no Windows build",
    "kein automatischer Weg hinterlegt": "no automatic way configured",
    "Installer nicht gefunden — bitte ./install.sh im Projekt ausführen.": "installer not found — run ./install.sh in the project once.",
    "Discs und ROMs erkennen und umwandeln": "detect and convert discs and ROMs",
    "Version ausgeben": "print the version",
    "Werkzeugstatus ausgeben und beenden": "print the tool status and exit",
    "Dateien oder Ordner, die direkt geladen werden": "files or folders to load right away",
    "Disc-Kennung im Image gefunden": "Disc ID found in the image",
    "Disc-Kennung gefunden": "Disc ID found",
    "gefunden": "found",
    "{added} Set(s) hinzugefügt — {total} in der Bibliothek.":
        "{added} set(s) added — {total} in the library.",
    "Prüfsumme erstellen": "Create checksum",
    "Anzeigen": "Show",
    "DAT wählen…": "Choose DAT…",
    "DAT-Prüfung": "DAT verification",
    "Prüfen": "Check",
    "Wählen…": "Choose…",
    "Ordner wählen": "Choose folder",
    "PS3-EBOOT": "PS3 EBOOT",
    "Entschlüsseln…": "Decrypt…",
    "Zielordner für das entschlüsselte ISO": "Target folder for the decrypted ISO",
    "Disc-Key wählen (.dkey)": "Choose disc key (.dkey)",
    "Schlüsselordner…": "Key folder…",
    "PS3-Schlüsselordner…": "PS3 key folder…",
    "Schlüssel": "Key",
    "kein Schlüsselordner eingestellt": "no key folder configured",
    "Ordner mit den PS3-Schlüsseldateien": "Folder with the PS3 key files",
    # --- Ziele und Beschreibungen ----------------------------------------
    "Aktion": "Action",
    "Quelle": "Source",
    "Pfad": "Path",
    "Werkzeug": "Tool",
    "vorhanden": "present",
    "fehlt": "missing",
    "Installieren": "Install",
    "Bauen": "Build",
    "per Paketmanager": "via package manager",
    "Installer fehlt": "installer missing",
    "Fehlende installieren": "Install missing",
    "Neu prüfen": "Check again",
    "Befehl kopieren": "Copy command",
    "Schließen": "Close",
    "Werkzeugstatus": "Tool status",
    "Retro Suite ruft diese Programme auf. Fehlende Werkzeuge holt der Knopf rechts aus dem Netz oder baut sie — ohne root, Ablage in {path}.":
        "Retro Suite calls these programs. The button on the right fetches missing ones from the internet "
        "or builds them — no root needed, stored in {path}.",
    "Ordner": "Folder",
    "Packen": "Pack",
    "Entpacken": "Extract",
    "M3U-Playlist erzeugen": "Create an M3U playlist",
    # --- Ziele (Konvertierungen) -----------------------------------------
    "Konvertiere zu CHD (CD)": "Convert to CHD (CD)",
    "Konvertiere zu CHD (DVD)": "Convert to CHD (DVD)",
    "Konvertiere zu ISO": "Convert to ISO",
    "Konvertiere zu CSO/ZSO": "Convert to CSO/ZSO",
    "Konvertiere zu CUE + BIN": "Convert to CUE + BIN",
    "Konvertiere zu CUE/BIN": "Convert to CUE/BIN",
    "Konvertiere zu CUE/BIN / ISO": "Convert to CUE/BIN / ISO",
    "Konvertiere zu GDI / CUE+BIN": "Convert to GDI / CUE+BIN",
    "Konvertiere zu ISO-Teilen (4 GB)": "Convert to ISO parts (4 GB)",
    "Konvertiere zu Ordner": "Convert to folder",
    "Konvertiere zu PBP": "Convert to PBP",
    "Konvertiere zu RVZ": "Convert to RVZ",
    "Konvertiere zu WBFS": "Convert to WBFS",
    "Konvertiere zu WIA": "Convert to WIA",
    "Konvertiere zu XISO": "Convert to XISO",
    "Konvertiere zu .z64 / .v64 / .n64": "Convert to .z64 / .v64 / .n64",
    "Konvertiere zu .j64 / .jag": "Convert to .j64 / .jag",
    "Konvertiere zu .sfc / .smc / .snes": "Convert to .sfc / .smc / .snes",
    "Konvertiere zu .md / .gen / .smd / .bin": "Convert to .md / .gen / .smd / .bin",
    # --- Beschreibungen der Ziele ----------------------------------------
    "CUE/GDI verlustfrei komprimieren (PS1, Dreamcast, Saturn, Mega-CD, PCE)":
        "Compress CUE/GDI losslessly (PS1, Dreamcast, Saturn, Mega-CD, PCE)",
    "ISO einer CD-Konsole verlustfrei komprimieren (PS1, Saturn, Mega-CD …)":
        "Compress a CD console ISO losslessly (PS1, Saturn, Mega-CD …)",
    "DVD-ISO verlustfrei komprimieren (PS2, PSP-UMD, DVD-Systeme)":
        "Compress a DVD ISO losslessly (PS2, PSP UMD, DVD systems)",
    "CD-CHD als CUE + BIN oder als ISO9660-ISO ausgeben":
        "Write a CD CHD as CUE + BIN or as an ISO9660 image",
    "DVD-CHD zurück zu ISO": "DVD CHD back to ISO",
    "Dateien der Disc in einen Ordner schreiben (CUE, CHD, PBP)":
        "Write the disc's files into a folder (CUE, CHD, PBP)",
    "Image in seine Dateien auspacken": "Extract the image into its files",
    "ISO9660-/UDF-Image in seine Dateien auspacken (PS2, PSP, Daten-Discs)":
        "Extract an ISO9660/UDF image into its files (PS2, PSP, data discs)",
    "ISO als CUE + BIN mit MODE1-Rohsektoren schreiben (EDC/ECC berechnet)":
        "Write an ISO as CUE + BIN with MODE1 raw sectors (EDC/ECC computed)",
    "ISO als CSO (Deflate) oder ZSO (LZ4) schreiben — PSP, PS2-ISOs":
        "Write an ISO as CSO (deflate) or ZSO (LZ4) — PSP, PS2 ISOs",
    "CSO/ZSO zurück in eine ISO umwandeln": "Convert CSO/ZSO back into an ISO",
    "PS2-CHD direkt nach CSO oder ZSO, über eine temporäre ISO":
        "Turn a PS2 CHD into CSO or ZSO via a temporary ISO",
    "PS1-CUE/BIN als EBOOT bauen (Mehrfach-Disc: eine Datei; PSP, PS3, RetroArch)":
        "Build an EBOOT from PS1 CUE/BIN (multi-disc: one file; PSP, PS3, RetroArch)",
    "PS1-CHD über eine temporäre CUE/BIN als EBOOT bauen":
        "Build an EBOOT from a PS1 CHD via a temporary CUE/BIN",
    "PS1-ISO über eine Rohspur (MODE1/2352, EDC/ECC) als EBOOT bauen":
        "Build an EBOOT from a PS1 ISO via a raw track (MODE1/2352, EDC/ECC)",
    "EBOOT wieder als CUE + BIN auspacken (alle Discs)":
        "Extract the EBOOT back to CUE + BIN (all discs)",
    "EBOOT auspacken und als CD-CHD schreiben": "Extract the EBOOT and write a CD CHD",
    "EBOOT auspacken und als ISO9660-Image schreiben":
        "Extract the EBOOT and write an ISO9660 image",
    "Archiv (ZIP, 7z, RAR) in einen Ordner auspacken — nichts wird umgewandelt":
        "Extract an archive (ZIP, 7z, RAR) into a folder — nothing is converted",
    "ROM in ein Archiv packen — ein Mitglied mit dem Dateinamen der Quelle":
        "Pack a ROM into an archive — one member named after the source file",
    "Mehrere ausgewählte Discs eines Spiels in eine Playlist schreiben (Reihenfolge = Bibliothek)":
        "Write several selected discs of one game into a playlist (order = library)",
    "Image neu schreiben und verkleinern: Padding (und bei der Xbox die Videopartition) fällt weg":
        "Rewrite the image smaller: padding (and on Xbox the video partition) is dropped",
    "XISO als .iso schreiben (bytegleich; ohne neu zu packen)":
        "Write the XISO as .iso (byte-identical, without repacking)",
    "Ordner zu einem Xbox-Image packen": "Pack a folder into an Xbox image",
    "DiscJuggler-Image (.cdi) auspacken — GDI für GDEMU/MODE, CUE+BIN je Session oder ISO/2048":
        "Extract a DiscJuggler image (.cdi) — GDI for GDEMU/MODE, CUE+BIN per session, or ISO/2048",
    "PS3-ISO in einen JB-Ordner (PS3_GAME) auspacken":
        "Extract a PS3 ISO into a JB folder (PS3_GAME)",
    "PS3-Ordner (JB-Format) als ISO schreiben — Volume-Label PS3VOLUME, große Dateien erlaubt":
        "Write a PS3 folder (JB layout) as ISO — volume label PS3VOLUME, large files allowed",
    "PS3-ISO für FAT32-Medien in 4-GB-Teile zerlegen (multiman liest sie wieder zusammen)":
        "Split a PS3 ISO into 4 GB parts for FAT32 media (multiman rejoins them)",
    "Ordner als ISO9660-Image schreiben (PS2, PSP, Daten-Discs)":
        "Write a folder as an ISO9660 image (PS2, PSP, data discs)",
    "GameCube-/Wii-Image verlustfrei komprimieren (Dolphin, RetroArch)":
        "Compress a GameCube/Wii image losslessly (Dolphin, RetroArch)",
    "RVZ zurück in eine ISO umwandeln": "Convert RVZ back into an ISO",
    "RVZ über eine temporäre ISO als WBFS schreiben (ISO wird danach gelöscht)":
        "Write RVZ as WBFS via a temporary ISO (the ISO is deleted afterwards)",
    "RVZ über eine temporäre ISO als WIA archivieren (ISO wird danach gelöscht)":
        "Archive RVZ as WIA via a temporary ISO (the ISO is deleted afterwards)",
    "WBFS zurück in eine ISO umwandeln": "Convert WBFS back into an ISO",
    "WBFS über eine temporäre ISO als WIA archivieren (ISO wird danach gelöscht)":
        "Archive WBFS as WIA via a temporary ISO (the ISO is deleted afterwards)",
    "WBFS über eine temporäre ISO in RVZ umpacken (ISO wird danach gelöscht)":
        "Repack WBFS into RVZ via a temporary ISO (the ISO is deleted afterwards)",
    "WIA zurück in eine ISO umwandeln": "Convert WIA back into an ISO",
    "WIA über eine temporäre ISO in RVZ umpacken (ISO wird danach gelöscht)":
        "Repack WIA into RVZ via a temporary ISO (the ISO is deleted afterwards)",
    "Wii-Image für USB-Loader umpacken (scrubbt den Rest weg)":
        "Repack a Wii image for USB loaders (scrubs the rest)",
    "Wii-Image komprimiert archivieren": "Archive a Wii image compressed",
    "Bytereihenfolge eines Nintendo-64-ROMs ändern — Größe und Inhalt bleiben gleich":
        "Change the byte order of a Nintendo 64 ROM — size and content stay the same",
    "Bytereihenfolge eines Jaguar-ROMs ändern — Standard (.j64) oder byte-getauscht (.jag)":
        "Change the byte order of a Jaguar ROM — standard (.j64) or byte-swapped (.jag)",
    "SNES-ROM auf eine andere Endung bringen — .smc mit 512-Byte-Kopierkopf, .sfc/.snes ohne; "
    "die Nutzdaten bleiben bytegleich":
        "Rename a SNES ROM to another extension — .smc with a 512-byte copier header, .sfc/.snes "
        "without; the payload stays byte-identical",
    "Mega-Drive-/32X-ROM auf eine andere Endung bringen — .md/.gen/.bin sind dasselbe Rohabbild, "
    ".smd ist das verschachtelte Super-Magic-Drive-Format mit 512-Byte-Kopf":
        "Rename a Mega Drive/32X ROM to another extension — .md/.gen/.bin are the same raw image, "
        ".smd is the interleaved Super Magic Drive format with a 512-byte header",
    # --- Optionen: Beschriftungen ----------------------------------------
    "Kompression": "Compression",
    "Hunk-Größe in Bytes (0 = automatisch)": "Hunk size in bytes (0 = automatic)",
    "Blockgröße": "Block size",
    "Zielordner (leer = neben der Quelle)": "Target folder (empty = next to the source)",
    "Zielordner (leer = neben der ersten Quelle)": "Target folder (empty = next to the first source)",
    "Zielordner (leer = neben dem Image)": "Target folder (empty = next to the image)",
    "Zielordner (leer = neben dem Ordner)": "Target folder (empty = next to the folder)",
    "Zielordner (leer = neben dem Archiv)": "Target folder (empty = next to the archive)",
    "Zielordner für die Teile (leer = neben dem Image)":
        "Target folder for the parts (empty = next to the image)",
    "Volume-Label (leer = Ordnername)": "Volume label (empty = folder name)",
    "Dateiname (leer = Ordnername.iso)": "File name (empty = folder name.iso)",
    "Dateiname (leer = Ordnername + .iso)": "File name (empty = folder name + .iso)",
    "Playlist-Name (leer = aus dem Dateinamen)": "Playlist name (empty = from the file name)",
    "EBOOT-Titel (leer = Disc 1 aus der PSXPackager-Datenbank)":
        "EBOOT title (empty = disc 1 from the PSXPackager database)",
    "M3U-Playlist für Mehrfach-Discs anlegen": "Create an M3U playlist for multi-disc sets",
    "Pro Image einen Unterordner": "One subfolder per image",
    "Nur Daten (scrub)": "Data only (scrub)",
    "Auf benötigte Größe kürzen (--trunc)": "Truncate to the required size (--trunc)",
    "Alte Fassung (.old) nach Erfolg löschen (-D)": "Delete the old copy (.old) after success (-D)",
    "XBE-Media-Patch deaktivieren (-m)": "Disable the XBE media patch (-m)",
    "Ordner $SystemUpdate überspringen (-s)": "Skip the $SystemUpdate folder (-s)",
    "Als PSP-Ordner anlegen (EBOOT.PBP im Spielordner)":
        "Create as PSP folder (EBOOT.PBP inside the game folder)",
    "Alles (1:1) (--raw)": "Everything (1:1) (--raw)",
    # --- Optionen: Werte --------------------------------------------------
    "Standard": "Default",
    "Standard (LZMA 5)": "Default (LZMA 5)",
    "Standard (kleinste)": "Default (smallest)",
    "5 (Standard)": "5 (default)",
    "0 (ohne)": "0 (none)",
    "keine": "none",
    "keine (nur Container)": "none (container only)",
    "Schnell (ohne Kompression)": "Fast (no compression)",
    "Schnell (kürzeste Laufzeit)": "Fast (shortest runtime)",
    "Schnell (BZIP2 3)": "Fast (BZIP2 3)",
    "Maximal (langsam)": "Maximum (slow)",
    "Beste (LZMA 7, kleinste)": "Best (LZMA 7, smallest)",
    "BZIP2 9 (mittel)": "BZIP2 9 (medium)",
    "LZMA (cdlz, kleinste)": "LZMA (cdlz, smallest)",
    "LZMA 9 (kleinste, sehr langsam)": "LZMA 9 (smallest, very slow)",
    "Deflate (cdzl, schnell)": "Deflate (cdzl, fast)",
    "FLAC (cdfl, Audio)": "FLAC (cdfl, audio)",
    "Zstandard (cdzs)": "Zstandard (cdzs)",
    "Zstandard 5 (Standard)": "Zstandard 5 (default)",
    "Zstandard 9 (kleiner)": "Zstandard 9 (smaller)",
    "Zstandard 19 (kleinste, langsam)": "Zstandard 19 (smallest, slow)",
    "1 (schnell)": "1 (fast)",
    "9 (kleinste, langsam)": "9 (smallest, slow)",
    "128 KiB (empfohlen)": "128 KiB (recommended)",
    "CSO (Deflate, überall lesbar)": "CSO (deflate, readable anywhere)",
    "ZSO (LZ4, auf der PSP schneller)": "ZSO (LZ4, faster on the PSP)",
    "CUE + BIN (Spuren je Session, cdirip-Art)": "CUE + BIN (one track per session, cdirip style)",
    "GDI (Dreamcast, ein Cuesheet)": "GDI (Dreamcast, one cuesheet)",
    "ISO/2048 (nur Datenspur)": "ISO/2048 (data track only)",
    "Rock Ridge + Joliet (Standard)": "Rock Ridge + Joliet (default)",
    "Rock Ridge (ohne Joliet)": "Rock Ridge (without Joliet)",
    "Joliet (ohne Rock Ridge)": "Joliet (without Rock Ridge)",
    ".z64 (Big-Endian, NoIntro)": ".z64 (big-endian, NoIntro)",
    ".v64 (16-Bit getauscht)": ".v64 (16-bit swapped)",
    ".n64 (Little-Endian)": ".n64 (little-endian)",
    ".j64 (Standard)": ".j64 (standard)",
    ".jag (16-Bit getauscht)": ".jag (16-bit swapped)",
    ".sfc (ohne Kopierkopf)": ".sfc (no copier header)",
    ".smc (mit 512-Byte-Kopierkopf)": ".smc (512-byte copier header)",
    ".snes (ohne Kopierkopf)": ".snes (no copier header)",
    ".md (Rohabbild)": ".md (raw image)",
    ".gen (Rohabbild, andere Endung)": ".gen (raw image, other extension)",
    ".bin (Rohabbild, andere Endung)": ".bin (raw image, other extension)",
    ".32x (Rohabbild, 32X-Modul)": ".32x (raw image, 32X module)",
    ".smd (Super Magic Drive, verschachtelt)": ".smd (Super Magic Drive, interleaved)",
}

# Oberfläche, Warteschlange, Log — Nachtrag (feste Texte, die bisher deutsch blieben)
EN.update({
    # Tooltips
    "Abschalten spart bei großen Discs die halbe Laufzeit, dann wird das Ergebnis nicht kontrolliert":
        "Turning this off halves the run time for large discs, but the result is not checked",
    "Aktuelles Ziel mit seinen Optionen als Profil merken": "Save the current target and its options as a profile",
    "Alle Sets aus der Bibliothek entfernen": "Remove all sets from the library",
    "Alle Sätze einreihen, die laut Verlauf noch nicht fertig sind — mit dem Ziel und den Optionen ihres letzten Laufs":
        "Queue all sets that the history shows as not finished — with the target and options of their last run",
    "Ausgewählte Sätze (ohne Auswahl: die ganze Bibliothek) gegen das DAT prüfen — Ergebnis als Textdokument":
        "Check the selected sets against the DAT (no selection: the whole library) — result as a text document",
    "Auswahl nach oben (Playlist-Reihenfolge)": "Move selection up (playlist order)",
    "Auswahl nach unten (Playlist-Reihenfolge)": "Move selection down (playlist order)",
    "Cuesheet, GDI-Liste oder Playlist prüfen und bearbeiten": "Check and edit the cuesheet, GDI list or playlist",
    "EBOOT.BIN im ausgewählten PS3-ISO lesen: SELF (verschlüsselt) oder schon ELF — ohne das Image zu entpacken, Ergebnis im Verlauf":
        "Read EBOOT.BIN of the selected PS3 ISO: SELF (encrypted) or already ELF — without unpacking the image, result in the history",
    "Inhalt des ausgewählten Sets als Textdokument öffnen (ohne Entpacken)":
        "Open the contents of the selected set as a text document (without unpacking)",
    "NoIntro-DAT laden (Logiqx-XML oder clrmamepro) — auch aus einem ZIP":
        "Load a No-Intro DAT (Logiqx XML or clrmamepro) — also from a ZIP",
    "Prüfsumme der ausgewählten Datei jetzt berechnen — ohne Konvertierung, Ergebnis im Verlauf":
        "Calculate the checksum of the selected file now — without conversion, result in the history",
    "Prüft alle offenen Aufträge, ohne etwas zu schreiben: Platz, vorhandene Ziele, Werkzeuge":
        "Checks all open jobs without writing anything: space, existing targets, tools",
    "Sätze, die laut Verlauf schon fertig umgewandelt sind, nicht erneut einreihen":
        "Do not queue sets that the history shows as already converted",
    "Was bisher erledigt wurde: wann, welche Datei, wohin, wie groß":
        "What has been done so far: when, which file, where to, how big",
    "Ziel für das ausgewählte Set — die Karte darunter zeigt nur dessen Optionen":
        "Target for the selected set — the card below only shows its options",
    "Verfahren für die Prüfsumme": "Checksum method",
    # Labels und Platzhalter
    "Erweiterungen": "Extensions",
    "Für dieses Set gibt es nichts zu packen oder zu prüfen.": "There is nothing to pack or check for this set.",
    "Für dieses Set gibt es noch kein Konvertierungsziel.": "There is no conversion target for this set yet.",
    "Noch kein Set ausgewählt.\nDateien oder Ordner links hinzufügen.": "No set selected yet.\nAdd files or folders on the left.",
    "kein DAT geladen": "no DAT loaded",
    "Abbruch": "Cancel",
    "Ordner": "Folder",
    # Bibliothek-Spalten
    "Größe": "Size",
    "Zustand": "State",
    "erledigt (Verlauf)": "done (history)",
    "Set": "Set",
    "Plattform": "Platform",
    "Format": "Format",
    # Dialoge
    "Images und ROMs": "Images and ROMs",
    "Alle Dateien": "All files",
    "Dateien öffnen": "Open files",
    "Ordner auswählen": "Select folder",
    "Ordner wählen": "Choose folder",
    "Ordner mit den PS3-Schlüsseldateien": "Folder with the PS3 key files",
    "DAT-Datei wählen": "Choose DAT file",
    "DAT-Dateien (*.dat *.xml *.zip);;Alle Dateien (*)": "DAT files (*.dat *.xml *.zip);;All files (*)",
    "Universelles Werkzeug für Disc- und Image-Formate.": "Universal tool for disc and image formats.",
    "Xbox (XISO) ist eingebaut; CHD, CSO/ZSO, RVZ, PBP und WBFS folgen.": "Xbox (XISO) is built in; CHD, CSO/ZSO, RVZ, PBP and WBFS follow.",
    "Ausführende Programme: extract-xiso, chdman, maxcso, dolphin-tool, wit, xorriso …": "Helper programs: extract-xiso, chdman, maxcso, dolphin-tool, wit, xorriso …",
    # Statuswerte der Warteschlange
    "Wartet": "Waiting",
    "Fertig": "Done",
    "Fehler": "Error",
    "Abgebrochen": "Cancelled",
    "Übersprungen": "Skipped",
    "Geprüft": "Checked",
    "Läuft": "Running",
    "Fehlgeschlagen": "Failed",
    # Lauf-Meldungen
    "Fertig: ": "Done: ",
    "Fehlgeschlagen: ": "Failed: ",
    "Lauf beendet: ": "Run finished: ",
    "PS3-EBOOT wird gelesen …": "Reading PS3 EBOOT …",
    "Erst ein PS3-Image aus der Bibliothek auswählen.": "Select a PS3 image from the library first.",
    "Erst ein DAT wählen.": "Choose a DAT first.",
    "Erst Sätze hinzufügen — der Verlauf kennt Ziele, aber keine Sätze.": "Add sets first — the history knows targets, but no sets.",
    "Keine offenen Aufträge.": "No open jobs.",
    "Keine offenen Aufträge für den Trockenlauf.": "No open jobs for the dry run.",
    "Kein Ziel gewählt — nichts zu speichern.": "No target selected — nothing to save.",
    "Erst eine Datei aus der Bibliothek auswählen.": "Select a file from the library first.",
    "Prüfsumme nicht berechenbar.": "Checksum cannot be calculated.",
    "Bibliothek ist bereits leer.": "Library is already empty.",
    "Noch kein Set ausgewählt.": "No set selected yet.",
    "Ziel passt nicht": "target does not fit",
    "laut Verlauf schon erledigt": "already done according to history",
    "schon erledigt": "already done",
    "ohne Verlaufseintrag": "without history entry",
    "Trockenlauf": "Dry run",
})

# Oberfläche: Vorlagen mit Werten (Statuszeile, Log)
EN.update({
    "— fertig (Rückgabewert {code})": "— done (return code {code})",
    "… läuft, Ausgabe folgt": "… running, output follows",
    "Entschlüsseln: kein Schlüsselordner in der Konfiguration gesetzt (Konfiguration → PS3-Schlüsselordner…)":
        "Decrypt: no key folder set in the configuration (Configuration → PS3 key folder…)",
    "nicht gesetzt (Konfiguration → PS3-Schlüsselordner…)": "not set (Configuration → PS3 key folder…)",
    "Bibliothek geleert ({removed} Set(s) entfernt).": "Library cleared ({removed} set(s) removed).",
    "Schlüsselordner gesetzt: {count} .dkey-Dateien": "Key folder set: {count} .dkey files",
    "Schlüsselordner: {folder} ({count} .dkey-Dateien)": "Key folder: {folder} ({count} .dkey files)",
    "Nicht lesbar: {path}": "Not readable: {path}",
    "PS3-EBOOT: {name}": "PS3 EBOOT: {name}",
    "Version {version} · Schlüsselordner: {key_dir}": "Version {version} · key folder: {key_dir}",
    "{name}: Fehler beim Lesen ({kind}: {error})": "{name}: read error ({kind}: {error})",
    "ok": "ok",
    "FEHLER": "ERROR",
    "DAT nicht lesbar: {error}": "DAT not readable: {error}",
    "DAT geladen: {label} ({fmt}, {count} Einträge)": "DAT loaded: {label} ({fmt}, {count} entries)",
    "DAT geladen: {label}": "DAT loaded: {label}",
    "Keine ROM-Sätze in der Auswahl — das DAT prüft ROMs und ZIPs.": "No ROM sets in the selection — the DAT checks ROMs and ZIPs.",
    "Prüfe {count} Satz/Sätze gegen {dat} …": "Checking {count} set(s) against {dat} …",
    "DAT-Prüfung: {count} Satz/Sätze gegen {dat}": "DAT check: {count} set(s) against {dat}",
    "DAT-Prüfung: keine ROM-Datei gefunden.": "DAT check: no ROM file found.",
    "DAT-Prüfung als Textdokument: {document}": "DAT check as text document: {document}",
    "DAT: {ok} von {total} im DAT, {renamed} mit anderem Namen, {unknown} unbekannt — {name}":
        "DAT: {ok} of {total} in DAT, {renamed} with another name, {unknown} unknown — {name}",
    "<b>{count} Sets ausgewählt</b> — das Ziel gilt für alle passenden Sets.<br>Erstes: {name} · {format} · {platform}":
        "<b>{count} sets selected</b> — the target applies to all matching sets.<br>First: {name} · {format} · {platform}",
    "<b>{name}</b> · {format} · {platform} · {size}": "<b>{name}</b> · {format} · {platform} · {size}",
    "Inhalt nicht lesbar: {kind}: {error}": "Contents not readable: {kind}: {error}",
    "Inhalt als Textdokument: {target}": "Contents as text document: {target}",
    "Inhalt geöffnet: {name}": "Contents opened: {name}",
    "Playlist mit {count} Disc(s) eingereiht.": "Playlist with {count} disc(s) queued.",
    "{name}: Ziel passt nicht": "{name}: target does not fit",
    "{name}: laut Verlauf schon erledigt": "{name}: already done according to history",
    "{count} Aufträge eingereiht (Mehrfach-Disc je Disc zerlegt)": "{count} jobs queued (multi-disc split into one job per disc)",
    "{count} Auftrag/Aufträge eingereiht": "{count} job(s) queued",
    ", {count} übersprungen": ", {count} skipped",
    "Prüfsumme {algorithm} wird berechnet … ({size})": "Calculating checksum {algorithm} … ({size})",
    "Prüfsumme {algorithm}: {name} ({size})": "Checksum {algorithm}: {name} ({size})",
    "Prüfsumme als Textdokument: {document}": "Checksum as text document: {document}",
    "Prüfsumme {algorithm} angezeigt: {name}": "Checksum {algorithm} shown: {name}",
    "Verlauf nicht lesbar: {kind}: {error}": "History not readable: {kind}: {error}",
    "Verlauf als Textdokument: {path} ({count} Einträge)": "History as text document: {path} ({count} entries)",
    "Verlauf geöffnet: {count} Einträge": "History opened: {count} entries",
    "{count} Auftrag/Aufträge aus dem Verlauf eingereiht": "{count} job(s) queued from history",
    ", {count} schon erledigt": ", {count} already done",
    ", {count} ohne Verlaufseintrag": ", {count} without history entry",
    "Trockenlauf — {count} Auftrag/Aufträge": "Dry run — {count} job(s)",
    "Prüfung fehlgeschlagen: {error}": "Check failed: {error}",
    "{count} Auftrag/Aufträge laufen …": "{count} job(s) running …",
    "{count} fertig": "{count} done",
    "{count} übersprungen": "{count} skipped",
    "{count} fehlerhaft": "{count} with errors",
    "{count} abgebrochen": "{count} cancelled",
    "Retro Suite ruft diese Programme auf. Fehlende Werkzeuge holt der Knopf rechts aus dem Netz oder baut sie — ohne root, Ablage in {path}.":
        "Retro Suite calls these programs. The button on the right fetches missing tools from the internet or builds them — without root, stored in {path}.",
    "install.sh aus dem Projekt einmal ausführen": "run install.sh from the project once",
    "Erst ein Set mit einer Zielkarte auswählen.": "Select a set with a target card first.",
    "Nur für CUE, GDI und M3U verfügbar.": "Only available for CUE, GDI and M3U.",
    "Keine offenen Aufträge für den Trockenlauf.": "No open jobs for the dry run.",
})

from .i18n_messages import MESSAGES  # noqa: E402 - Meldungen aus Kern und Lauf
EN.update(MESSAGES)

# Wortgruppen für Meldungen, die der Kern mit Werten zusammenbaut (Prüfergebnisse).
# Sie werden erst angewandt, wenn kein ganzer Satz im Katalog steht.
PHRASES: tuple[tuple[str, str], ...] = (
    ("identisch mit dem Image", "identical to the image"),
    ("Dateibaum identisch", "file tree identical"),
    ("Disc-Inhalt identisch (wit diff)", "disc content identical (wit diff)"),
    ("Disc-Inhalt identisch", "disc content identical"),
    ("Größen stimmen mit dem Ordner", "sizes match the folder"),
    ("Größen stimmen mit dem Image", "sizes match the image"),
    ("ISO9660-Kopf gefunden", "ISO9660 header found"),
    ("Signatur ok", "signature ok"),
    ("Zwischen-ISO", "intermediate ISO"),
    ("Quelldatei fehlt", "source file missing"),
    ("Quellordner fehlt", "source folder missing"),
    ("Zielordner fehlt", "target folder missing"),
    ("neues Image fehlt", "new image missing"),
    ("Werkzeug fehlt oder Abbruch", "tool missing or aborted"),
    ("kein Vielfaches von", "not a multiple of"),
    ("ohne Cuesheet", "without cuesheet"),
    ("der Quelle", "of the source"),
    (" Dateien", " files"),
    (" Spuren", " tracks"),
    (" Spur", " track"),
    (" Bytes", " bytes"),
    ("Cuesheet(s)", "cuesheet(s)"),
    ("BIN fehlt", "BIN missing"),
    ("fehlt:", "missing:"),
    ("stimmt", "matches"),
)

PREFIXES: tuple[tuple[str, str], ...] = (
    ("Konvertiere zu ", "Convert to "),
    ("Disc-Kennung ", "Disc ID "),
    ("Bootzeile ", "Boot line "),
)


def set_language(code: str | None) -> str:
    """Sprache setzen; unbekannte Werte fallen auf Englisch zurück."""
    global _language
    _language = code if code in LANGUAGES else DEFAULT
    return _language


def language() -> str:
    return _language


_TEMPLATES: list[tuple[int, "re.Pattern[str]", str, str]] | None = None


def _templates() -> list[tuple[int, "re.Pattern[str]", str, str]]:
    """Vorlagen mit Platzhaltern ({name}) als Muster, längste Festtext-Teile zuerst.

    Ein fertig formatierter deutscher Satz wie „kopiere 12 MB nach /x“ passt so auf den
    Schlüssel „kopiere {size} MB nach {target}“ und wird mit den Werten englisch gefüllt —
    ohne jede Aufrufstelle umzubauen.
    """
    global _TEMPLATES
    if _TEMPLATES is None:
        built = []
        for key, value in EN.items():
            if "{" not in key:
                continue
            pieces = re.split(r"\{(\w+)\}", key)
            literal = sum(len(p) for p in pieces[0::2])
            if literal < 5:
                continue
            pattern, seen = "", set()
            for index, piece in enumerate(pieces):
                if index % 2 == 0:
                    pattern += re.escape(piece)
                elif piece in seen:
                    pattern += f"(?P={piece})"
                else:
                    seen.add(piece)
                    pattern += f"(?P<{piece}>.+?)"
            built.append((literal, re.compile(pattern, re.DOTALL), value, key))
        built.sort(key=lambda item: -item[0])
        _TEMPLATES = built
    return _TEMPLATES


def _from_template(text: str) -> str | None:
    for _literal, pattern, value, _key in _templates():
        match = pattern.fullmatch(text)
        if match:
            try:
                return value.format(**match.groupdict())
            except (KeyError, IndexError, ValueError):
                continue
    return None


def tr(text: str) -> str:
    """Übersetzt einen deutschen Text; ohne Eintrag bleibt er deutsch."""
    if not text or _language == "de":
        return text
    treffer = EN.get(text)
    if treffer is not None:
        return treffer
    formatiert = _from_template(text)
    if formatiert is not None:
        return formatiert
    for deutsch, englisch in PREFIXES:
        if text.startswith(deutsch):
            return englisch + text[len(deutsch) :]
    ergebnis = text
    for deutsch, englisch in PHRASES:
        if deutsch in ergebnis:
            ergebnis = ergebnis.replace(deutsch, englisch)
    return ergebnis


def trf(template: str, **werte) -> str:
    """Vorlage übersetzen und füllen: ``trf("  kopiere {size} MB", size="1,2")``."""
    return tr(template).format(**werte)


def translate_tree(root) -> None:
    """Übersetzt die festen Texte eines fertig gebauten Widget-Baums."""
    if _language == "de":
        return
    from PySide6.QtGui import QAction
    from PySide6.QtWidgets import (
        QAbstractButton,
        QComboBox,
        QGroupBox,
        QLabel,
        QMenu,
        QTableWidget,
        QTabWidget,
    )

    for label in root.findChildren(QLabel) + root.findChildren(QGroupBox):
        label.setText(tr(label.text()))
    for knopf in root.findChildren(QAbstractButton):
        # Radioknöpfe der Zielkarten tragen den Zielnamen — der wird beim Bau übersetzt
        knopf.setText(tr(knopf.text()))
        if knopf.toolTip():
            knopf.setToolTip(tr(knopf.toolTip()))
    for action in root.findChildren(QAction):
        if action.text():
            action.setText(tr(action.text()))
        if action.toolTip():
            action.setToolTip(tr(action.toolTip()))
    for menu in root.findChildren(QMenu):
        if menu.title():
            menu.setTitle(tr(menu.title()))
    for tabs in root.findChildren(QTabWidget):
        for index in range(tabs.count()):
            tabs.setTabText(index, tr(tabs.tabText(index)))
    for combo in root.findChildren(QComboBox):
        for index in range(combo.count()):
            # Werte stehen in itemData, nur die Anzeige wird übersetzt
            if combo.itemData(index) is not None:
                combo.setItemText(index, tr(combo.itemText(index)))
    for tabelle in root.findChildren(QTableWidget):
        for spalte in range(tabelle.columnCount()):
            kopf = tabelle.horizontalHeaderItem(spalte)
            if kopf is not None:
                kopf.setText(tr(kopf.text()))
