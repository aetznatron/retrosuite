## Retro Suite 0.9.3 — portable Windows build

| Platform | File | Notes |
|---|---|---|
| Windows x64 | `RetroSuite-0.9.3-windows-x64.zip` (92 MB) | unzip anywhere writable, run `RetroSuite\RetroSuite.exe` |
| Tools | `cdirip-windows-x64.zip` (167 KB) | prebuilt `cdirip` for Windows (GPL-2.0); the tool dialog also fetches it |

The Linux AppImage is not part of this release.

### The Windows build is fully portable

- Everything the program writes stays next to the EXE: `data\bin` (tools), `data\cache`, `data\tmp`, `config\`
- Nothing is written to `%LOCALAPPDATA%`, `%APPDATA%`, the registry or the user profile; `TEMP` is redirected while running
- Tools from an earlier `%LOCALAPPDATA%\Retro Suite` are imported once on first start — after that the old folder can be deleted
- The folder must be writable (not `C:\Program Files`); otherwise a message explains it instead of silently falling back

### Tool installation works without admin rights

- All missing tools come from official releases: 7z, chdman (MAME), extract-xiso, maxcso, wit, PSXPackager, dolphin-tool, xorriso, cdirip, makeps3iso, extractps3iso, splitps3iso
- **7-Zip**: the self-extracting installer is no longer executed (it demands elevation). The PE stub is stripped and the payload unpacked with `tar.exe` — no UAC prompt
- `xorriso` ships as a bundle, because it needs its MSYS runtime DLLs
- `genisoimage` is not offered on Windows (it does not exist there)

### Fixed

- Dozens of console windows flashing on start and when opening the tool dialog (probes ran without `CREATE_NO_WINDOW`)
- "select CDI Image to open": `cdirip` and PSXPackager are no longer probed on Windows — both open windows of their own when called without arguments
- GitHub downloads returned 404 (missing `Accept` header)
- `UnicodeEncodeError` on Windows consoles (cp1252); output is UTF-8 now
- `NameError` during tool download (`_tmp_dir`) and in the network copy path (`copied`)
- Unexpected errors are written to `data\tmp\fehler.log` and shown in a dialog including the path

### CI

- Builds produce artifacts only; releases are published by hand after testing
- New lint job fails on undefined names

Verified on a real Windows 11 machine: 12 of 12 tools install, `7z 26.06`, `chdman 0.289`, `xorriso 1.5.6`, `wit 3.05a`, `extract-xiso 2.7.1`, `maxcso 1.13.0` and PSXPackager all run, and nothing is written outside the program folder.
