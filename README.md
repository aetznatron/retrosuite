# Retro Suite

A desktop workbench for disc images **and** cartridge ROMs: pick a set, pick a target, convert,
pack, verify. Qt 6 / PySide6, no root needed.

![Retro Suite](docs/retrosuite.png)

## What it handles

- **Optical discs** — PS1, PS2, PS3, PSP, Xbox, Xbox 360, GameCube, Wii, Dreamcast, Saturn,
  Mega-CD, PC Engine CD, Neo Geo CD, 3DO, Jaguar CD, CD-i, Amiga CD32, Amiga CD-ROM
- **Cartridges** — SNES, Mega Drive, 32X, PC Engine, Neo Geo, N64, Jaguar, NES, Master System,
  Atari 7800
- **Formats** — CUE/BIN, GDI, ISO, CHD, CSO/ZSO, RVZ, WBFS, WIA, XISO, PBP, ZIP/7z, `.m3u`

44 targets in total. Detection is by content (magic bytes, ISO9660/UDF, boot lines, ROM headers),
also inside ZIPs — a `.bin` only counts as a Mega Drive image when it really is one.

## Interface

Two tabs on the right, a shared library on the left:

- **Convert** — one dropdown picks the target (`CHD (CD)`, `Folder`, `PBP`, …) and only that
  target's options are shown.
- **Extras** — checksums, DAT verification, `.m3u` playlists, packing/unpacking, cue/M3U editing.

The window speaks **English and German** (*Configuration → Language*); switching rebuilds the window
and keeps the loaded sets. Job queue, log and history sit below both tabs.

## Tools

Nothing is bundled. Every conversion names the program it needs; the registry reports
*present / missing* with path, version and source, and installs what is missing — from the app
(*Configuration → Tool status*) or with `./install.sh --tools`.

| Tool | For | Source |
|---|---|---|
| `extract-xiso` | Xbox images (XISO) | GitHub · XboxDev/extract-xiso |
| `chdman` | CHD create/extract/verify | GitHub · mamedev/mame, Debian `mame-tools` |
| `cdirip` | DiscJuggler `.cdi` → tracks + cuesheet | GitHub · jozip/cdirip (built from source) |
| `makeps3iso`, `extractps3iso`, `splitps3iso` | PS3 ISO, JB folder, 4 GB parts | GitHub · bucanero/ps3iso-utils |
| `maxcso` | ISO ↔ CSO/ZSO | Arch `maxcso` (GitHub ships no Linux build) |
| `dolphin-tool` | GameCube/Wii: RVZ, WIA, GCZ | dolphin-emu.org AppImage |
| `wit` | Wii/GameCube: ISO, WBFS, WIA | Debian `wit` |
| `xorriso`, `genisoimage` | ISO9660/UDF | GNU / Debian packages |
| `psxpackager` | PS1 → PBP/EBOOT and back | GitHub · RupertAvery/PSXPackager |
| `7z` | archives | GitHub · ip7z/7zip |

Tools land in `~/.local/share/retrosuite/bin` (Windows: `%LOCALAPPDATA%\Retro Suite\bin`).
Only `cdirip` is compiled locally (needs `gcc`).

**Windows** has no shell for `install.sh`, so the app fetches tools itself: `extract-xiso`, `chdman`
(MAME build), `maxcso`, `psxpackager`, `wit`, `dolphin-tool` and `7z`. `xorriso`/`genisoimage`,
`ps3iso-utils` and `cdirip` have no Windows build — those cards stay disabled there.

## Nothing is trusted

Every plan runs preflight checks (tool present, target free, disk space, `.old` collision, platform)
and every result is verified afterwards: byte comparison, file-tree comparison, signatures, or disc
content via the tool that wrote it. Existing files are kept as `.old` until you delete them.

## Install

**AppImage** — no install, no root:

```sh
chmod +x RetroSuite-0.9.50-x86_64.AppImage
./RetroSuite-0.9.50-x86_64.AppImage
```

The AppImage carries its own Python, Qt and the X libraries Qt needs (`libxcb-cursor0` is not
installed on Ubuntu/Mint by default); tools are still fetched on first use into
`~/.local/share/retrosuite` (override with `RETROSUITE_DATA`).

**From source** — Linux, Python 3.12:

```sh
git clone https://github.com/aetznatron/retrosuite.git
cd retrosuite
./install.sh              # app + venv + extract-xiso
./install.sh --tools      # additionally fetch the external tools
```

`install.sh` installs into `~/.local/share/retrosuite`, creates a desktop entry and a launcher
`~/.local/bin/retrosuite`. No `sudo` anywhere.

## Structure

```
retrosuite/
  core/     toolkit independent, headless testable
    detect.py    content-based detection
    model.py     MediaSet, Target, Plan, Job
    pipeline.py  targets, planning, preflight
    runner.py    execution, live output, cancel
    verify.py    per-target verification
  ui/       Qt 6 (PySide6): main_window.py, widgets.py, i18n.py
  app.py    entry point (`python -m retrosuite`)
```

The core has no Qt imports; the UI only reacts to events from `runner.Runner` and calls
`pipeline.plan()`.

## Tests

```sh
.venv/bin/python tests/core_test.py      # detection, planning, conversions, verification
.venv/bin/python tests/ui_smoke.py       # window, cards, tabs, dialogs (offscreen)
```

Both expect the external tools to be installed; the UI suite runs headless
(`QT_QPA_PLATFORM=offscreen`).

## License

MIT — see [LICENSE](LICENSE). Third-party binaries are never bundled; the EBOOT path needs a
`DATA.PSP` from a file you already own.
