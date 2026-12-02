## Retro Suite 0.9.3b — smaller AppImage and portable Windows build

| Platform | File | Notes |
|---|---|---|
| Linux x86_64 | `RetroSuite-0.9.3b-x86_64.AppImage` (72 MB) | no install, no root; tools are fetched on first use |
| Windows x64 | `RetroSuite-0.9.3b-windows-x64.zip` (93 MB) | unzip anywhere writable, run `RetroSuite\RetroSuite.exe` |
| Tools | `cdirip-windows-x64.zip` (167 KB) | prebuilt `cdirip` for Windows (GPL-2.0); the tool dialog also fetches it |

Same application code as 0.9.3. Both packages come from one commit.

### The AppImage lost a third of its size

| | 0.9.3a | 0.9.3b |
|---|---|---|
| AppImage | 109 935 096 B (105 MB) | 75 287 032 B (72 MB) |
| Unpacked AppDir | 361 MB | 242 MB |

Removed is only what the application never imports — it uses nothing but `QtCore`, `QtGui` and
`QtWidgets`:

| Removed | Size | Why it can go |
|---|---|---|
| QML/Quick stack (`Qt/qml`, `libQt6Qml*`, `libQt6Quick*`, QuickControls2 styles) | ~70 MB | the UI is pure QtWidgets, no QML is ever loaded |
| Qt translations (`Qt/translations`) | 14 MB | the app installs no `QTranslator`, the `.qm` files are never opened |
| Qt development tools (`qmlls`, `qmlformat`, `assistant`, `linguist`, `lupdate`, `lrelease`, `designer`) and their libraries (`libQt6Designer*`, `libQt6Help*`, `libQt6UiTools*`) | ~26 MB | tools for writing Qt applications, not for running one |

A closing pass then deletes Qt libraries whose dependencies are no longer in the bundle (12 of
them: Lottie, QmlModels, leftover QuickControls2 modules) — they could never be loaded.

Deliberately kept: `pip`, `QtNetwork`, `QtSql`, `QtPrintSupport`, the Wayland **client** stack
(so the app also starts natively under Wayland), the complete Python standard library, every image
format plugin, the GTK theme plugin and the bundled `libxcb-cursor`. `libicudata.so.73` (31 MB) must
stay: QtCore needs ICU for locale and text handling.

### Unchanged behaviour

- Qt's own standard texts (file dialog, message-box buttons) are English. That was already the case
  before, because the application ships its own German strings and installs no Qt translator.
- Tools are still fetched on first use into `~/.local/share/retrosuite` (`RETROSUITE_DATA` overrides).
- The desktop environment still supplies GL/EGL, as it must for any Qt application.

### Verified

- CI, clean Ubuntu 22.04 runner: bundle pruned 361 → 242 MB, `ldd` gate green, `AppImage meldet:
  Retro Suite 0.9.3b`, GUI up for 30 s with `QT_QPA_PLATFORM=xcb`.
- Linux Mint 22.3 without a system-wide `libxcb-cursor0`: `--version` correct, `--list-tools` finds
  `extract-xiso v2.7.1`, `chdman v0.264`, `cdirip`, `makeps3iso`; window up, still running after 10 s.
- Windows 11: `RetroSuite.exe --version` → `Retro Suite 0.9.3b`, exit code 0; `data\` and `config\`
  created next to the EXE; process alive after 12 s.
- UI smoke test with the pruned bundle's interpreter: `UI SMOKE TEST PASSED` (PBP and playlist
  cards, Wii `.m3u`, CD32, file dialog, N64 cards, tool dialog).

### Known limits

- Desktop integration (icon, menu entry) is still not automated.
- A more aggressive trim (QML + translations + tools + `pip` + `QtSql`/`QtNetwork`/`QtPrintSupport`
  + unused stdlib modules) would reach 62 MB, but drops `QT_QPA_PLATFORM=vnc` and `pip` inside the
  image. Not part of this release.
