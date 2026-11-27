# Retro Suite

A desktop workbench for disc images **and** cartridge ROMs: it detects a set, converts it into the
format you want, packs or unpacks it, and verifies the result. Qt 6 / PySide6, no root needed,
everything lives in `~/.local/share/retrosuite`.

![Retro Suite](docs/retrosuite.png)

**0.8.0** — renamed from *Disc Studio*, because it stopped being a disc tool. The window has two
tabs now: **Konvertieren** (one dropdown picks the target — CHD, ISO, PBP, folder, a ROM byte order —
and only that target's options are shown) and **Extras** (checksums, DAT verification, playlists,
packing, cue/M3U editing). Missing tools are installed from inside the app: the tool dialog lists
every program with its source and an **Install**/**Build** button, then re-probes itself.

The interface speaks **English and German** (*Configuration → Language* / *Konfiguration → Sprache*).
Switching rebuilds the window and keeps the loaded sets; everything else — menu, tabs, target names,
descriptions, option values, job states — follows the setting. Job log lines from the core stay as
they are written.

What it handles:

- **Optical**: PS1, PS2, PS3, PSP, Xbox, Xbox 360, GameCube, Wii, Dreamcast, Saturn, Mega-CD,
  PC Engine CD, Neo Geo CD, 3DO, Jaguar CD, CD-i, Amiga CD32 and Amiga CD-ROM
- **Cartridges**: SNES, Mega Drive, 32X, PC Engine, Neo Geo, N64, Jaguar, NES, Master System, Atari 7800
- **Formats**: CUE/BIN, GDI, ISO, CHD, CSO/ZSO, RVZ, WBFS, WIA, XISO, PBP, ZIP/7z archives, `.m3u`

A format-agnostic library, a tool registry, a planning/pipeline engine with preflight and
verification, and a job queue carry the work.

The predecessor **XISO Packer 0.2.0** (`~/build/extract-xiso-gui`) stays installed and usable
until this app reaches feature parity.

## Ideas behind it

1. **A set, not a file.** `Game.cue` + two BINs, `Game.gdi` + tracks, `FF7 Disc 1–3` + `.m3u`,
   split `.1.iso/.2.iso` are single rows with an expandable file list.
2. **A goal, not a format.** The target panel lists what can be done with the selected set, with
   availability (`✓`, `⚠ tool missing`, `— planned for 0.4`) and per-target options.
3. **Nothing is trusted.** Every plan runs preflight checks (tool present, target free, space,
   `.old` collision, platform), and every result is verified afterwards.

## What works

| Target | Input | Result | Tool |
|---|---|---|---|
| Entpacken | Archiv (ZIP, 7z, RAR) | folder with the archive's files | 7-Zip (bundled) |
| Konvertiere zu .z64 / .v64 / .n64 | Nintendo 64 ROM | same ROM in the other byte order (dropdown) | intern |
| Konvertiere zu .j64 / .jag | Atari Jaguar ROM | standard or 16-bit swapped (dropdown) | intern |
| Konvertiere zu .bin / .smd | Sega 32X ROM | raw copy or Super Magic Drive container — never .md/.gen, a 32X module is not a Mega Drive one | intern |
| Konvertiere zu .md / .gen / .smd / .bin | Mega Drive ROM | .md/.gen/.bin are the same raw image, .smd is the interleaved Super Magic Drive format (dropdown) | intern |
| Konvertiere zu .sfc / .smc / .snes | SNES ROM | .smc adds the 512-byte copier header, .sfc/.snes are headerless (dropdown) | intern |
| Packen | cartridge ROM | ZIP or 7z with one member (NoIntro style) | intern / 7-Zip |
| Konvertiere zu Ordner | XISO / Redump / XGD | folder | extract-xiso |
| Konvertiere zu XISO | folder | XISO | extract-xiso |
| Konvertiere zu XISO | XISO, original Xbox only | optimized XISO + `.old` | extract-xiso |
| Konvertiere zu ISO | XISO | `.iso` with identical bytes (a copy, no repack) | intern |
| Konvertiere zu CHD (CD) | CUE / GDI | CHD (CD container) | chdman |
| Konvertiere zu CHD (CD) | ISO einer CD-Konsole (PS1, PS2, Dreamcast, Saturn …) | CHD (CD container) | chdman |
| Konvertiere zu CHD (DVD) | ISO9660 / UDF (PSP, Xbox, DVD-Systeme) | CHD (DVD container) | chdman |
| Konvertiere zu Ordner | ISO9660 / UDF | folder | xorriso |
| Konvertiere zu ISO | folder | ISO9660-ISO (Rock Ridge/Joliet) | xorriso |
| Konvertiere zu PBP | PS1-CUE/BIN, PS1-CHD, PS1-ISO | EBOOT.PBP | psxpackager |
| Konvertiere zu PBP | PS1-ISO | EBOOT.PBP über eine Rohspur (MODE2/Form1 mit EDC/ECC) | eigener Sektor-Schreiber + psxpackager |
| Konvertiere zu PBP | PS1-CHD | EBOOT.PBP, über eine temporäre CUE/BIN | chdman + psxpackager |
| Konvertiere zu PBP | M3U (mehrere Discs) | ein EBOOT mit allen Discs | psxpackager / chdman |
| Konvertiere zu CUE/BIN | PBP (auch mehrfach) | CUE + BIN je Disc | psxpackager |
| Konvertiere zu ISO | PBP | ISO9660-ISO | psxpackager + eigener Sektor-Umbau |
| Konvertiere zu CHD (CD) | PBP | CHD (CD-Container) | psxpackager + chdman |
| Konvertiere zu Ordner | CUE/BIN, CHD, PBP | Dateien der Disc in einen Ordner | eigener ISO9660-Walker |
| Konvertiere zu CUE/BIN / ISO | CD-CHD | CUE + BIN oder ISO | chdman |
| (ISO aus CD-CHD) | CD-CHD mit Datenspur | ISO9660-ISO | chdman + eigene Sektor-Umwandlung |
| Konvertiere zu ISO | DVD-CHD | ISO | chdman |
| Konvertiere zu ISO | PS3-Ordner (JB) | ISO mit Volume-Label `PS3VOLUME` | makeps3iso |
| Konvertiere zu XISO | Xbox-/Xbox-360-Ordner | XDVDFS-Image (`.iso`) | extract-xiso |
| Konvertiere zu Ordner | PS3-ISO | JB-Ordner (`PS3_GAME`) | extractps3iso |
| Konvertiere zu ISO-Teilen (4 GB) | PS3-ISO | `.iso.0`, `.iso.1` … | splitps3iso |
| Konvertiere zu WBFS | Wii-/GameCube-ISO | WBFS | wit |
| Konvertiere zu ISO | WBFS | ISO | wit |
| Konvertiere zu WIA | Wii-/GameCube-ISO | WIA (komprimiert) | wit |
| Konvertiere zu ISO | WIA | ISO | wit |
| Konvertiere zu RVZ | Wii-/GameCube-ISO | RVZ (zstd/lzma/bzip2) | dolphin-tool |
| Konvertiere zu ISO | RVZ | ISO | dolphin-tool |
| Konvertiere zu RVZ | WBFS | RVZ, über eine temporäre ISO | wit + dolphin-tool |
| Konvertiere zu WBFS | RVZ | WBFS, über eine temporäre ISO | dolphin-tool + wit |
| Konvertiere zu CSO/ZSO | ISO9660 / UDF (PSP, PS2) | CSO (Deflate) oder ZSO (LZ4), Ausgabe per Dropdown | maxcso |
| Konvertiere zu ISO | CSO / ZSO | ISO | maxcso |
| Konvertiere zu CSO/ZSO | PS2-CHD | CSO oder ZSO, über eine temporäre ISO | chdman/chdread + maxcso |

CHD targets verify with `chdman verify` (SHA1) and, for extraction, compare the produced
ISO/BIN sizes against the CHD's logical size. The CHD container type comes from the file's
metadata tags (`CHT2`/`CHTR` = CD, `DVD ` = DVD) with the unit size as fallback — a PS2 game
stored as a CD-container CHD is therefore extracted via `extractcd` (cue/bin), which is what
PCSX2 and RetroArch expect.

`chdman` can only emit an ISO from DVD containers, so *CHD zu ISO* does the framing itself:
`extractcd` unpacks to CUE/BIN, then each 2352 byte sector loses sync/header and ECC (MODE1 from
byte 16, MODE2/Form1 from byte 24, 2048 bytes each) and lands in the ISO. Audio and Form2 sectors
cannot live in an ISO and are skipped with a note in the log. Measured: 127 MB PS2 CHD →
199.7 MB ISO in 25 s, byte-identical to the manual conversion.

The library separates **Xbox** from **Xbox 360** by reading the XDVDFS root
(`default.xbe` vs `default.xex`); shrinking is only offered for original Xbox images because a
rewrite drops the 360 security/media sectors. Several selected sets can be queued at once, every
job reports its own progress (percentage inside the bar) while the bottom bar shows the whole
queue, and queue/library column widths are remembered.

Wii and GameCube work through `wit` (Wiimms ISO Tools): *WBFS erzeugen* scrubs the padding away
(`--psel data`, or `--raw` for a 1:1 copy) and *WIA erzeugen* archives compressed (LZMA 5/7 or
BZIP2 3). Both verify with `wit diff`, which compares the disc content — file system and header —
rather than bytes; an ISO→WBFS→ISO round trip with `--trunc` is byte-identical (measured on a
composed Wii test image). The platform of an ISO, WBFS, WIA, RVZ or GCZ file comes from the disc
header inside the container (magic word `0x5D1C9EA3` = Wii, `0xC2339F3D` = GameCube, searched in
the first 8 KiB), so a WBFS holding a GameCube disc is not mislabelled as Wii, and a container
without a header stays at `—` instead of guessing.

RVZ goes through Dolphin's `dolphin-tool` (fetched as the official AppImage by `install.sh --tools`,
extracted into `$DATA/dolphin`, started through a wrapper that sets `LD_LIBRARY_PATH`). Compression
is a dropdown of zstd 5/9/19, LZMA 9, BZIP2 9 or none, plus a block size choice (64 KiB … 1 MiB).
Verification compares the **SHA1 of the disc content** (`dolphin-tool verify -a sha1`) of source and
result, which is container independent: an ISO and the RVZ made from it answer with the same digest,
so the same check proves both directions without converting back. Junk scrubbing is deliberately not
offered for RVZ — Dolphin warns it saves nothing and it changes the digest. `dolphin-tool` prints no
progress at all, so the bar is fed by an estimate: the runner watches the growing output file
against its expected size (the RVZ header stores the disc size as a big-endian u64 at 0x24, which is
exactly the ISO that will be written) and the process' own read counter
(`/proc/<pid>/io` → `rchar`) against the size of the file it reads — Dolphin reads the image
sequentially, so `rchar` climbs to 100 % of the source. The bar stops at 95 % during the conversion
and only the verification step takes it to 100 %.

An M3U set (several discs of one game) is split into **one job per disc** for every target that
writes a single-disc container (RVZ, WIA, WBFS, CHD) — those formats hold exactly one disc. PBP is
the exception: it packs all discs of the playlist into one EBOOT.

Two chained targets cover the case Dolphin cannot do itself: *RVZ aus WBFS* and *WBFS aus RVZ*.
`dolphin-tool` refuses a scrubbed WBFS (`DataSizeType::Accurate`) and `wit` cannot read RVZ, so each
chain goes through a temporary ISO in `~/.cache/retrosuite/chain/` (sparse — a 4.7 GB ISO costs
~15 MB of real space), is verified on both hops (wit diff against the WBFS side, disc SHA1 against
the RVZ side) and the ISO is deleted when the job ends, including on error or cancel.

## Inspector (button "Inhalt ansehen")

Next to **In Warteschlange** there is **Inhalt ansehen**: it writes the selected set's header (type,
platform, filesystem, volume label, sectors, container) plus the file tree — human size, exact bytes,
date — as a tab-separated text file to `~/.cache/retrosuite/inhalt/<name> - Inhalt.txt` and opens it in the
editor the desktop associates with text files, so it can be searched, printed or saved anywhere. Nothing
is extracted: only directory sectors are read.

One reader interface per container, one ISO9660 walker for all: plain ISO9660 file, **CHD** (CD and DVD
containers via `chdread`, only the hunks that are asked for), **CSO/ZSO** (`core/cso.py`), **CUE/GDI**
(data track via `cueinfo`), folders (`os.walk`), **WBFS/WIA/GCZ** (`wit files-l`). Rock Ridge names win
when present, else Joliet, else plain ISO9660 names; multi-extent files (over 4 GB) are summed up; the
walk stops at 60 000 entries.

RVZ cannot be listed (dolphin-tool has no listing command) and PBP only shows its header (title, section
sizes) — the document says so instead of showing an empty tree. `RETROSUITE_NO_OPEN=1` writes the file
without launching an editor (used by the tests).

## PSP

PSP games are recognised from the disc itself: the volume identifier says `PSP GAME`, and the root of the
UMD carries `PSP_GAME/` plus `UMD_DATA.BIN` — either marker sets the platform to **PSP**, in an ISO as well
as inside a CSO/ZSO. The cards that fit a PSP are offered (`Konvertiere zu CSO/ZSO`, `Konvertiere zu
Ordner`, playlist); CHD is deliberately **not** offered because PPSSPP reads only ISO, CSO and ZSO.

CSO/ZSO use maxcso's default 2048-byte blocks — that is what the PSP hardware expects, and PPSSPP does not
care either way. Measured on a real UMD image (`7 Wonders [ULUS10227]`, 73.7 MB): ISO → CSO 19.7 MB
(25.4 %), verified byte-identical, 8.3 s; back to ISO in 3.3 s with the same SHA1.

## Which cards a set gets

Two filters decide the card list, both driven by the detected platform:

- `platforms=(...)` / `exclude_platforms=(...)` — e.g. PBP is a PS1 EBOOT and only appears for
  `ps1`; RVZ/WBFS/WIA only for `gamecube`/`wii`; a PS2 ISO offers **only CHD (DVD)** (CD containers are
  not offered for PS2 on purpose), Wii/GameCube sets never get DVD-CHD or CSO/ZSO.
- `kinds` + `disc_suffixes` — which source kinds the card accepts. Adding `"m3u"` plus the per-disc suffixes
  to a target makes it *split* a playlist into one job per disc, but only if its id is also listed in
  `SINGLE_DISC_TARGETS`. That is how "CUE/BIN / ISO", "Ordner", "CHD (DVD)" and "CSO/ZSO" work on multi-disc
  playlists today.

## Amiga CD32 / CDTV

The platform is identified by the ISO9660 **system identifier `CDTV`** — CD32 discs do not carry a
`SYSTEM.CNF` boot line, so the old detection only said "Disc-Kennung ohne Plattformzuordnung". With the fix a
CUE/BIN set reports `cue`/`cd32` and the cards are `CHD (CD)` + playlist (no folder card, no CSO, no ISO).

**Konvertiere zu CUE + BIN** (CD32, PS1, PS2, Neo Geo CD, ISO source): every 2048-byte sector becomes a
MODE1/2352 raw sector with computed EDC/ECC (`iso_to_mode1cue`); the verifier re-checks four sectors with
`sector.check_mode1` and compares their payload with the ISO.

The opposite direction — CUE/BIN → ISO — is deliberately **not** a card: a CD32 disc may carry audio tracks and
the ISO would silently drop them. Where the data track is wanted, CHD keeps everything.

Raw 2352-byte BIN files without a cue sheet are still recognised as kind `bin` (sync pattern + mode byte 1/2;
the ISO9660 PVD is read sector by sector because every raw sector carries its own 16-byte header) — but only
for information: a card for creating cues is deliberately *not* offered. The cue sheets are written once, by
hand, and afterwards the set is a normal CUE/BIN pair. After the unzip the collection had 124 cues for 199
bins; the missing five were filled in, so every BIN now has its cue.

## CD consoles (Saturn, Mega-CD, PC Engine CD, Neo Geo CD, 3DO, Jaguar CD, CD-i)

These eight are CUE/BIN only — no ISO (audio tracks would be lost) and **no GDI**: GDI is a GD-ROM format,
Dreamcast only. `chd_extract_cd` therefore offers per platform: Dreamcast `("GDI", "CUE + BIN")`, PS1/PS2
`("CUE + BIN", "ISO")`, the eight CD consoles `("CUE + BIN",)`; the card is labelled after that. "Konvertiere zu
Ordner" is hidden for them too (a folder is only the data track). CSO/ZSO is limited by whitelist to
`ps2`/`psp`/unknown — before that it appeared for every CD platform, which no emulator reads.

ISO is only offered where the disc really carries ISO9660: PS1, PS2 and **Neo Geo CD** (verified: Puzzle
Bobble → 2 385 920 B ISO, detected as `iso9660`/`neogeocd`). 3DO uses OperaFS and CD-i uses CD-RTOS — an ISO
extraction there fails with "kein ISO9660/UDF", so both stay at CUE + BIN (measured on Powerslide and Ultra
CD-i Soccer). Saturn, Mega-CD, PC Engine CD, Jaguar CD and CD32 also stay at CUE + BIN.

**Jaguar CD** images are the odd one out: every track is declared `AUDIO`, the game data rides inside those
frames and is found by decoding hunks and looking for `ATARI`/`BIGP` (`core/jaguar.py`). The note now names the
track that carries the data instead of claiming "no data track": `Jaguar-CD: Spur 1 trägt die Daten (als AUDIO
deklariert, Jaguar-Format), ATARI ab Frame 2947 der Spur, …`.

CUE/BIN sets of Jaguar discs are detected too: `jaguar.probe_file()` searches the BIN directly, and because
those dumps are usually 16-bit **byte-swapped** (`ATARI` only appears after swapping the sample pairs) it
searches both orders and says which one matched.

Saturn round trip measured (Shanghai Triple Threat, CUE with `TRACK 01 MODE1/2352` + `TRACK 02 AUDIO` with
PREGAP): CHD → CUE+BIN 8 163 792 B in 0.7 s, back to CHD with the **same SHA1** (`c94d518e…`) and Data SHA1
(`cae53fe4…`) as the source.

## Cuesheets, GDI and playlists

`core/cueedit.py` checks and repairs the three text formats: track numbers in order, an `INDEX 01` per track,
`FILE`/GDI/M3U references that actually exist (case-insensitive, so a Windows-made cue with `track01.bin` vs
`Track01.bin` is repaired instead of failing), absolute paths from another machine, duplicate playlist entries.
Saving keeps the old version as `<name>.old` and refuses a second save while that backup exists.

The **Cue/M3U bearbeiten** button opens `ui/cue_dialog.py` with the text, a live problem line, "Pfade
reparieren" and Save; after saving the set is re-detected (names, tracks, platform may have changed).

## Fortsetzen (resume)

Two paths, both driven by the journal:

- **Erledigte überspringen** (queue checkbox): enqueue a batch, finished sets are dropped.
- **Aus Verlauf fortsetzen** (queue button): for every library set that is *not* finished, take the target and
  options of its last journal line and enqueue it — the crash-recovery path. `journal.start()` writes a
  start line (target, options, sources) before the first step runs, so a set interrupted mid-run still knows
  what it was supposed to become. `read()` shows only results, `read_all()` includes start lines,
  `last_runs()` merges both.

## Prüfsumme einer Bibliotheksdatei (ohne Umbau)

**Prüfsumme erstellen** sits as its own row **below the last target card** (in the free space under the card
list, above the action bar) — not inside a card, because it is not part of the conversion. It carries its own
choice of `SHA-256`, `SHA-1`, `MD5`,
`CRC32` and an **Anzeigen** button: that button hashes the selected file *now*, without enqueueing anything and
without touching the image — exactly what you want before converting (is the download intact? does this dump
match the NAS?). It is an action, not an option of the job, which is why it is not part of the conversion
options. The file menu has the same action for sets that show no card.

- The digest is computed in a background thread (an 8 GB image would otherwise freeze the window), one line per
  file of the set, and shown as a text document in `<cache>/pruefsummen/<name> - <verfahren>.txt`
  (`8f3a…  Spiel.chd` + size + path, i.e. `sha1sum` compatible). The log panel shows the same lines.
- Each check is recorded in the journal with status `Geprüft` and appears in the Verlauf (marker `•`), so you can
  say later "I verified this image on …".
- Folders get a tree digest over sorted path/size/file-digest lines.
- It is deliberately **not** part of the conversion cards: the checksum is a property of the file, not of the
  target.

## Erledigte in der Bibliothek

The library marks sets whose primary file is in `journal.completed_sources()` as `erledigt (Verlauf)` (state
column, green) and updates that when a job finishes. The queue has a checkbox **Erledigte überspringen**: with
it, enqueueing a batch skips those sets and reports `0 Auftrag/Aufträge eingereiht, 1 übersprungen (… laut
Verlauf schon erledigt)`.

## Profile

A profile is a saved target plus its options (and platform, or empty for all) in `profiles.json` next to the
settings. In the header: pick a profile to apply it to the selected card, "Profil speichern" stores the
current card's target and option values (`QInputDialog` for the name), same name replaces. `core/profiles.py`
also filters by platform, so a PS2 profile does not appear for a Dreamcast set.

## Verlauf / Journal

Every finished job appends one line to `<cache>/journal/YYYY-MM.jsonl` (`core/journal.py`): time, status, set
name, platform, target id and label, all source paths, output path, result size (file or folder sum),
**SHA1 of the result** (file hash; for folders a sorted tree hash of path+size+file hash), duration,
verification detail, tool + version, app version. The **Verlauf** button renders the last 300
entries into `<cache>/verlauf/Verlauf.txt` and opens it. The write happens *after* the status is final
(success/error/cancel) — writing right after `_cleanup` logged the job as "Läuft …". `completed_sources()`
returns sources that already succeeded, the base for a resume.

## Trockenlauf (dry run)

The queue has a **Trockenlauf** button: it runs `preflight(dry=True)` for every waiting job and reports
`✓`/`✗`/`!` per set plus a summary (`Trockenlauf: 12 bereit, 2 blockiert (nichts geschrieben)`), written to
`<cache>/trockenlauf/Trockenlauf.txt`. With `plan.dry` set, preflight skips all 17 `os.makedirs` calls, so a
dry run never creates a target folder — the test checks both directions: dry creates nothing, the real
preflight does.

## Dreamcast: GDI, and CDI

- GDI is what GDEMU/MODE read, so for `dreamcast` the CHD extraction offers `("GDI", "CUE + BIN")` with **GDI
  first** — `chdman extractcd -o name.gdi` writes the track files plus the GDI index, and `verify_chd_extract`
  checks track count and total size. Other platforms keep `("CUE + BIN", "ISO", "GDI")`.
- CSO/ZSO and ISO→CHD are hidden for Dreamcast: an ISO would drop the audio tracks.
- Round trip measured on a real DC disc (Midway's Greatest Arcade Hits Vol. 1, 5 tracks): CHD → GDI
  (1 187 870 544 bytes of tracks, 5 tracks) → CHD again gives the **same SHA1** (`5ad1b819…`) and the same
  Data SHA1 (`9fcbe110…`) as the source.
- **CDI** (DiscJuggler) is detected by the last eight bytes (version `0x80000004/5/6` + header offset), exactly
  what cdirip checks — a CDI has no signature at the start. The tool is built from source by `install.sh
  --tools` (gcc, pinned commit).
- `cdi_extract` has three outputs. Default **GDI**: cdirip unpacks the tracks into the cache, then
  `cdi_tracks_to_gdi` turns them into a single GDI — data tracks come out of a CDI as MODE2/**2336**, so only
  sync, address and mode are prepended to get 2352-byte raw sectors (subheader, payload and parity stay
  byte-identical; `sector.mode2_raw`). Track file names get spaces replaced by `_`, GDEMU dislikes them.
  A GDI line is `<nr> <lba> <type> <size> <file> 0` — six fields when the file name has no space, so parse
  `parts[4:-1]` as the name and never assume seven fields. The other outputs are "CUE + BIN" (cdirip's own
  per-session cues) and "ISO/2048".
- Measured on `AeroWings 2 - Airstrike (US).cdi` (813 842 255 B, DiscJuggler 3.5, two Mode2/2336 sessions at
  LBA 0 and 45000): CDI → GDI in 45 s, GDI with 2 tracks / 818 705 328 B, ISO9660 header found, payload of
  200 sectors identical to the CDI block, address bytes `00:02:00` and `10:02:00`, mode 2. That GDI → CHD
  (576 171 313 B) passes `chdman verify` (raw + overall SHA1). CUE+BIN gives two cuesheets, ISO/2048 two
  `.iso` files with an empty cue (which the verification tolerates).
- Options can now vary by platform (`Option.choices_by_platform`, `Target.label_by_platform`), which is how the
  Dreamcast card is called "Konvertiere zu GDI / CUE+BIN" while PS1 keeps "Konvertiere zu CUE/BIN / ISO".

## Dual-layer images

A Wii dual-layer disc is 8,511,160,320 bytes (8.5 GB decimal, 7.9 GiB) instead of 4.7 GB, and every chain
writes a temporary ISO of *disc* size. When the space check fails on such an image the message now says so
(`… — Dual-Layer-Image: 8,5 GB Disc-Größe (7,9 GiB), beide Layer bleiben erhalten`) instead of looking like a
miscalculation. Detection has two sources: the header byte at `0x60` for ISO/GCM, and for RVZ the disc size
stored in the container (`rvz_disc_size`) — an RVZ has no disc header at the start of the file.

## GameCube / Wii: what each container is for

- **RVZ** (dolphin-tool) is the only format Dolphin reads beyond ISO — that is why GameCube games are RVZ here.
- **WBFS** is a Wii USB-loader format, **WIA** a Wii archive format. Both are `wii` only now; a GameCube set
  keeps RVZ and nothing else.
- Every cross-container path goes through a temporary ISO that is deleted afterwards: `rvz_from_wbfs`,
  `rvz_from_wia`, `wbfs_from_rvz`, `wia_from_rvz`, `wia_from_wbfs`. All of them live in `CHAIN_TARGETS` and
  share one code path (source → ISO → target), which is why adding a new direction is a `Target` entry plus
  one tuple, not new plumbing.
- xorriso's "Konvertiere zu ISO" from a folder is hidden for `gamecube`/`wii` — a rebuilt ISO9660 image has
  no GameCube/Wii disc header.
- Measured loop on a real Wii game (Super Mario All-Stars, nominal 4.68 GB): WBFS → WIA 7 945 779 B,
  WIA → RVZ 9 443 420 B (SHA1 of the disc content identical), RVZ → WIA identical again, and the ISOs
  extracted from both WIA and RVZ are byte-identical (SHA1 `6b7ee468…`).

## Xbox / Xbox 360: ISO from a folder

An Xbox image is **XDVDFS**, not ISO9660: xemu, Aurora and the consoles only read that. So a folder is
packed with `extract-xiso -c` (target "Konvertiere zu XISO", the file is written as `…iso`) and xorriso's
"Konvertiere zu ISO" is hidden for `xbox`/`xbox360`. Measured round trip: folder → XDVDFS image →
folder, `daten.bin` byte-identical, the image is detected as `xiso`/`xbox` again.

"Konvertiere zu XISO" (rewrite, `extract-xiso -r`) now also runs for Xbox 360: it drops the video and
security sectors, which is fine for RGH/Aurora and *not* fine for an original drive — the plan says so.

## PS3: why not xorriso

PS3 loaders (multiman, IRISMAN, webMAN, RPCS3) expect either an ISO with the volume label `PS3VOLUME` or a
JB folder (`PS3_GAME/…`, `PS3_DISC.SFB`). xorriso writes neither the label by default nor UDF, and its
4 GB limits are the wrong ones, so PS3 has its own targets on **ps3iso-utils** (`makeps3iso`,
`extractps3iso`, `splitps3iso`; prebuilt Linux binaries, `install.sh --tools`). Those tools ask their
questions interactively — the runner feeds them through `Step.input_text` and then closes stdin, so a job
can never hang. Verified round trip: folder → ISO → folder, `daten.bin` byte-identical; a 4.3 GB image
splits into 4095 MiB + 304 MiB and the parts add up to the ISO size exactly.

`splitps3iso` writes its parts next to its input, so the plan copies the source into the cache first, splits
there, moves the parts to the target and always deletes the copy. Filenames like `Gross [BLES09999].iso`
break `glob` (brackets are a character class) — list the directory and filter by prefix instead.

The PS3 title id from the file name (`… [BLES01455].iso`) is appended to the detection note, the same way
PS1 shows its disc id.

## Platform of a PBP

A PBP carries `PARAM.SFO` with `TITLE`, `DISC_ID` and `CATEGORY`. `CATEGORY = ME` (or a PS1 disc id such as
`SLES04037`) makes it **PlayStation**; `CATEGORY = MG` is a PSP game. `core/pbp.py:info()` reads only the
SFO section (never the 700 MB payload) and the library note reads e.g. `American Pool, Disc-Kennung
SLES04037, Kategorie ME`.

## PS1 ISO → PBP (raw sectors)

`PSXPackager` only accepts raw 2352-byte sectors. A plain ISO has 2048-byte sectors, so the app builds the
raw track itself: `core/sector.py` writes MODE2/Form1 sectors (sync, address, subheader `00 00 08 00`,
payload, EDC, P/Q parity). The parity bytes really end up in the EBOOT — zeroing them changed the PBP from
2.70 MB to 2.38 MB in a measurement — so they are computed properly. The Reed-Solomon/CRC core was validated
against a real MODE1 disc: **146 751 sectors rebuilt byte-identically** (`Sega Saturn – 3D Baseball`).
Speed: about 1 100 sectors/s in pure Python (≈ 5 min for a full 700 MB disc); the progress bar runs during
the conversion. PS1 discs are MODE2, so `MODE2/2352` is what the CUE declares; PSXPackager then packs
without complaint. Round trip measured: ISO → EBOOT (2 850 556 bytes) → ISO with the same SHA1.

Some original discs carry non-standard filler in their parity bytes (authoring artefacts) — that does not
matter for the EBOOT, only the payload stream is read back.

## PSP layout for PBP

The PBP targets have a checkbox **Als PSP-Ordner anlegen (EBOOT.PBP im Spielordner)**: the EBOOT is written
to `<Zielordner>/<Spielname>/EBOOT.PBP` — the layout a PSP memory stick expects under `PSP/GAME/`.
PSXPackager is called with `-f EBOOT`, which writes `EBOOT.pbp`; a small step renames it to `EBOOT.PBP`
(no-op on FAT32, real rename on ext4/NAS). The folder name comes from the disc name without the disc
suffix (`Spiel (Disc 2).chd` → `Spiel`, an M3U set keeps the set name) and is stripped of characters FAT32
forbids. The EBOOT title still follows disc 1 or the `EBOOT-Titel` field.

Caveat: PSXPackager produces a POPS-style EBOOT. That runs on CFW PSPs and PS3; official firmware expects
signed titles with `KEYS.BIN`, which no open tool can create.

## Which CHD container fits which disc

`chdman createcd` accepts an ISO directly (it treats it as one `MODE1/2048` track), so a PS1 or PS2 ISO
becomes a CD container without any temporary CUE — and back to an ISO byte-identical (verified on a real
disc: CHD → ISO → CHD → ISO, same SHA1). The cards follow that: **CHD (CD)** is offered for CD systems
(PS1, PS2, Dreamcast, Saturn, Mega-CD, PC Engine CD, Neo Geo CD, CD32, Jaguar CD, 3DO, CD-i) and for
CUE/GDI sets, **CHD (DVD)** only for the rest (PSP, Xbox, generic DVD images) — a PS1 ISO no longer
offers a DVD container, which was nonsense. PS2 legitimately shows both.

## Why CHD → ISO used to crawl

A PS1 CHD → ISO writes the ISO **sector by sector**: 2048 bytes per write. On a local disk that is a
rounding error, on an SMB share mounted through GVFS it costs about 2 ms per call — measured 31 s for a
33 MB disc, and roughly 10 minutes for a 611 MB one. The conversion now runs in the cache (chdman unpacks
CUE/BIN there, the sectors are reduced to 2048 bytes with the output collected in 8 MB blocks) and the
finished ISO is copied to the target in one pass of 8 MB blocks: **37 s → 2.1 s** for the 29 MB test disc.
The 611 MB disc needs ~95 s, and now that is almost entirely the NAS: 567 MB CHD read at ~9 MB/s (chdman
over FUSE), LZMA decoding, 611 MB written back at ~25 MB/s. Staging the CHD in the cache was measured too
(92.8 s) and dropped again — it buys nothing and needs the extra space. The direct `chdread` decode path
(no chdman, no intermediate BIN) is a fallback for machines without chdman: 69.7 s on the same disc, so it
is not faster, only more self-contained.

## CSO/ZSO

maxcso is built from source by `install.sh --tools` (there is no Linux binary): the script downloads
`zlib1g-dev`, `liblz4-dev` and `libuv1-dev` with `apt-get download`, unpacks them into a temp folder,
compiles against those headers and links by hand — nothing is installed system-wide.

CSO and ZSO are one target with an `Ausgabe` dropdown (like CUE/BIN vs. ISO for CHDs); the
`Kompression` choice is format-neutral — "Schnell" maps to `--fast` for both, "Maximal" to Zopfli (CSO)
or LZ4 brute force (ZSO).

CHD → CSO runs like the WBFS↔RVZ chains: the CHD is unpacked into a temporary ISO in the cache (CD
containers via the sector converter, DVD containers via `chdman extractdvd`), maxcso packs that ISO and
the temporary file is removed afterwards — success, failure and cancel alike. Measurements on real
discs: `Marvel vs. Capcom 2` (PS2, 133 MB CHD) → 143 MB CSO in 51 s, byte-identical; note the CSO comes
out *larger* than the CHD because CHD compresses with LZMA (cdlz) while CSO uses deflate — the point of
CSO is emulator/handheld compatibility, not size.

**GVFS is 50× slower than a local disk for maxcso.** Measured on the same 4.5 GB PS2 ISO: reading
straight from `/run/user/1000/gvfs/...` gives ~0.7 MB/s (2 h for the disc, `--threads` does not help),
while the very same file converts from a local copy at ~36 MB/s. Both CSO targets therefore stage the
source into `~/.cache/retrosuite/chain` first when the path contains `/gvfs/`, convert there, and delete
the copy afterwards — the log says so, and a preflight check looks at the free space. The check itself
decompresses the result and compares SHA1 with the ISO (and vice versa for extraction), which is the
only honest proof for a lossless container.

## Platform detection

Content decides where content carries the information: XISO images are classified as Xbox or
Xbox 360 from the XDVDFS root (`default.xbe` vs `default.xex`), CSO/WBFS/RVZ from their header.

A CHD stores no platform tag, but it does **not** need to be extracted to be read: the image is
stored in compressed hunks, so only the first hunks (boot area and primary volume descriptor)
have to be decompressed — a few KB. `retrosuite/core/chdread.py` does that itself for CD
containers (CHD v5 header → metadata chain → per-hunk LZMA/Deflate → sector data) and reads the
PVD system identifier:

| Identifier | Platform |
|---|---|
| `PLAYSTATION` | PlayStation (PlayStation 2 discs carry the same id — the boot line decides) |
| `SEGA SEGASATURN` (IP.BIN, sector 0) | Saturn |
| `SEGA SEGAKATANA` (IP.BIN, sector 0) | Dreamcast |
| `SEGADISCSYSTEM` (IP.BIN, sector 0) | Mega-CD |
| `MEGA_CD`, `SEGA_CD`, `SEGA CD`, `CDROM.TRK` | Mega-CD |
| `SEGA TP ...` | Saturn (third-party discs without IP.BIN) |

The Sega signatures live in the boot block at the start of the data track, which is why the
reader follows the track into the image instead of trusting the volume ids: on the NAS library all
111 Mega-CD and 266 of 267 Saturn images are identified from content (the three "Saturn" files
that report Dreamcast really are Dreamcast discs). Images without any ISO9660 structure — e.g. a ZIP
renamed into a CUE/BIN — say so: "keine ISO9660-Struktur gefunden (kein Disc-Image?)".

### PlayStation 1 vs 2 vs 3

The volume identifier cannot tell them apart, so the boot configuration is read instead
(`SYSTEM.CNF` in the ISO9660 root directory):

| Marker | Platform |
|---|---|
| `BOOT2 = cdrom0:\SLES_527.82;1` | PlayStation 2 |
| `BOOT = cdrom:\SLES_008.76;1` | PlayStation 1 |
| `PS3_DISC.SFB` / `PS3_GAME` in the first megabyte (UDF bridge disc) | PlayStation 3 |

Measured on the library: PS2 ISOs and PS2 CHDs → `BOOT2`, PS1 CHDs → `BOOT`, PS3 ISOs →
`PS3_DISC.SFB`, all without touching the folder name. The platform is taken **only** from the
file content — folder names are never consulted. When nothing matches, the library shows `—` and
the note says why (e.g. "kein Datentrack in den Metadaten", "keine ISO9660-Struktur gefunden").

DVD-container CHDs are read through `chdman extractdvd -isb/-ib`: the request is clamped to the
logical size and only the hunks covering the first megabyte are decompressed, so the boot line of
a 4.3 GB CHD costs one short chdman call instead of a full extraction.

CD containers are read directly: `core/chdmap.py` decodes the bit-packed Huffman hunk table, so
every hunk's offset, length and codec are known up front. `core/chdread.py` then decompresses only
the hunks it needs (LZMA/Deflate per sector for `cdlz`/`cdzl`), and fills hunks whose codec it does
not implement (FLAC audio, mostly silence) with zeros so the sector numbering stays correct.
Measured after that change: 12/12 PS2 CD-CHDs, 12/12 PS1, 11/12 Saturn and 9/12 Mega-CD identified
from content alone.

Measured on the NAS library: 100–170 ms per CHD (versus 9.5 s for a full `chdman extractcd` of a
68 MB image), 1598 of 1936 CD-CHDs identified from content. Results are cached in
`~/.cache/retrosuite/chdprobe.json` (path + mtime + size). 3DO, Jaguar CD, CD-i and PC Engine CD
use non-ISO filesystems (3DO, CD-i, Neo Geo CD, PC Engine CD are covered by their boot markers,
track layout or root files) and Jaguar CD images declare no data track at all and store FLAC
audio; those stay at `—` instead of guessing from the path. The detail line names the reason
and the log.

## Architecture

```
retrosuite/
  core/            toolkit independent, testable headless
    tools.py       tool registry: path, version, install hint, availability
    detect.py      magic-byte detection, cue/gdi/m3u side files, Xbox layouts
    model.py       MediaSet, Target, Option, Step, Plan, Job, set grouping
    pipeline.py    targets, availability, planning, preflight
    runner.py      execution with process groups, live output, cancel
    verify.py      per-target verification (tree bytes, signature, file table)
  ui/              Qt 6 (PySide6)
    main_window.py library, target cards, queue, log, tools dialog
    widgets.py     target cards with generated option rows
  app.py           entry point (`python -m retrosuite`)
```

The core has no Qt imports; the UI only reacts to events from `runner.Runner`
(`job`, `line`, `progress`, `finished`) and calls `pipeline.plan()`.

## Tools

Nothing is bundled: every conversion names the program it needs, and the registry answers
"present / missing" with path, version and where to get it.

| Tool | For | Source |
|---|---|---|
| `extract-xiso` | Xbox-Images (XISO) lesen, erstellen, verkleinern | GitHub · XboxDev/extract-xiso |
| `chdman` | CHD erzeugen/entpacken/prüfen (CD, DVD, HDD) | GitHub · mamedev/mame |
| `cdirip` | DiscJuggler-Images (.cdi) auspacken: Spuren plus Cuesheet | GitHub · jozip/cdirip |
| `makeps3iso` | Ordner als PS3-ISO schreiben (Volume-Label PS3VOLUME, JB-Struktur) | GitHub · bucanero/ps3iso-utils |
| `extractps3iso` | PS3-ISO in einen JB-Ordner auspacken | GitHub · bucanero/ps3iso-utils |
| `splitps3iso` | PS3-ISO in 4-GB-Teile zerlegen (FAT32-USB an der Konsole) | GitHub · bucanero/ps3iso-utils |
| `maxcso` | ISO nach CSO/ZSO packen und zurück | Arch · maxcso |
| `dolphin-tool` | RVZ/WIA/GCZ umwandeln und prüfen (GameCube, Wii) | dolphin-emu.org · AppImage |
| `wit` | Wii/GameCube: ISO, WBFS, WIA | GitHub · Wiimm/wiimms-iso-tools |
| `xorriso` | ISO9660/UDF-Images bauen und entpacken | GNU · xorriso |
| `genisoimage` | ISO9660/UDF schreiben (Fallback) | Debian · genisoimage |
| `psxpackager` | PS1-Images nach PBP (EBOOT) und zurück | GitHub · RupertAvery/PSXPackager |
| `7z` | Archive entpacken und erzeugen (ZIP, 7z, RAR, TAR …) | GitHub · ip7z/7zip |

Missing tools are fetched by `install.sh --tools` **or** from the app itself
(*Konfiguration → Werkzeugstatus*): one button per tool, one for everything missing, live log,
no root. Everything lands in `~/.local/share/retrosuite/bin`. Where a project publishes no Linux
binary, the installer takes a distribution package (`chdman`, `wit`, `xorriso`, `maxcso`) or builds
from source (`cdirip`).

## Install

```sh
./install.sh            # app + venv + extract-xiso
./install.sh --tools    # additionally fetch chdman (mame-tools) without root
./install.sh --tools 7z # just one tool (chdman, wit, dolphin-tool, xorriso,
                        # psxpackager, maxcso, ps3iso, cdirip, 7z)
```

Creates a Python venv with PySide6 in `~/.local/share/retrosuite/venv`, copies the app, builds or
copies `extract-xiso`, installs the launcher `~/.local/bin/retrosuite` and a desktop entry.
`--tools` downloads the `mame-tools` package and extracts `chdman` plus the missing `libutf8proc`
into the app directory, so no sudo is needed; alternatively `sudo apt install mame-tools`.
The same command fetches 7-Zip's official Linux build and installs the statically linked `7zzs` as
`~/.local/share/retrosuite/bin/7zz` (license and readme go to `~/.local/share/retrosuite/7zip/`),
so archives work without `p7zip-full` from the system.

If `python3-venv` is missing on the machine: `sudo apt install python3-venv python3-pip`, then
re-run. Uninstall with `./install.sh --uninstall`.

## Use

1. Drop files or folders onto the list (or `Dateien hinzufügen`). Detection is content based:
   the same `.iso` can be a plain XISO, a Redump dump or a PS2 image.
2. Select a set — the right side shows what can be done with it.
3. Pick a target, adjust options (target folder, `-s`, `-m`, `.old`), `In Warteschlange`.
4. `Starten` runs the queue; the log shows the exact commands, results are verified.

Behaviour worth knowing:

- **Extracting into a folder that already contains a matching subtree fails** — `extract-xiso`
  refuses to create existing directories. The app blocks such plans with a clear message instead
  of half-extracting; pick an empty target folder.
- `extract-xiso` writes images that carry the `in!xiso!` tag, so a second "shrink" run reports
  `bereits optimiert` and skips.
- `extract-xiso -r` writes into the process working directory; the runner always runs it inside the
  image folder (regression-tested).

## Tests

```sh
.venv/bin/python tests/core_test.py     # detection, plan, run, verify — no display needed
.venv/bin/python tests/ui_smoke.py      # offscreen Qt: pack, extract, queue, screenshot
```

Running Qt from the source tree needs the bundled runtime libraries on the path, otherwise the
xcb plugin fails to load: `LD_LIBRARY_PATH=~/.local/share/retrosuite/lib/usr/lib/x86_64-linux-gnu`.

Both use real `extract-xiso` runs on temporary files and clean up after themselves.

## Roadmap

- **0.4** CHD (chdman), CSO/ZSO (maxcso), WBFS/WIA (wit), RVZ (dolphin-tool), xorriso export — done
- **0.5** PBP (PSXPackager, multi-disc), PS3 (ps3iso-utils), Xbox XDVDFS, Dreamcast GDI/CDI,
  every CD console, CD32 — done; plus inspector, checksums, journal/resume, profiles, dry run
- **0.6** cartridge platforms: archives (ZIP/RAR) **done**, ROM detection (extension + header, also
  inside ZIPs) **done**, NoIntro DAT check **done**, N64 byte swap (.z64/.v64/.n64) **done**,
  ROM → ZIP **done**; open: ZIP ↔ unpacked per set, rename per DAT
- **1.0** packaging (AppImage/deb, optional Windows build)

Design notes: `docs/KONZEPT-MULTIFORMAT.md` (German).

## License

MIT for this application. External tools keep their own licenses; `extract-xiso` notice is copied
into the installed data directory by `install.sh`.
