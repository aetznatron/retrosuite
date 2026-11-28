## Retro Suite 0.9.3a — AppImage and portable Windows build

| Platform | File | Notes |
|---|---|---|
| Linux x86_64 | `RetroSuite-0.9.3a-x86_64.AppImage` (105 MB) | no install, no root; tools are fetched on first use |
| Windows x64 | `RetroSuite-0.9.3a-windows-x64.zip` (93 MB) | unzip anywhere writable, run `RetroSuite\RetroSuite.exe` |
| Tools | `cdirip-windows-x64.zip` (167 KB) | prebuilt `cdirip` for Windows (GPL-2.0); the tool dialog also fetches it |

Same application code as 0.9.3. The only change is packaging: the AppImage now starts, and both
packages come from one commit. From this version on, every change is released for both platforms
together.

### Why the AppImage did not start

Qt 6.5 and newer load their `xcb` platform plugin only when `libxcb-cursor.so.0` can be found.
PySide6 does not ship it, and Ubuntu and Linux Mint do not install it by default — the
`install.sh` path downloads it, the bundle did not. Result:

```
qt.qpa.plugin: From 6.5.0, xcb-cursor0 or libxcb-cursor0 is needed to load the Qt xcb platform plugin.
qt.qpa.plugin: Could not load the Qt platform plugin "xcb" in "" even though it was found.
```

Measured on a machine without the system package, same bundle, two environments:

| Environment | Result |
|---|---|
| without `usr/lib` on `LD_LIBRARY_PATH` (old AppRun) | abort, exit 134, "Could not load the Qt platform plugin xcb" |
| with `usr/lib` first (new AppRun) | window up, no output, still running after 15 s |

### What changed

- The AppImage carries `libxcb-cursor0`, `libxcb-image0`, `libxcb-render-util0` and `libxcb-util1`
  (with their `copyright` files) in `usr/lib`; `AppRun` puts that directory before the Qt paths.
- `AppRun` uses the runtime's `APPDIR`, appends to `PYTHONPATH` instead of replacing it, and writes
  no bytecode into the bundle.
- GL/EGL (`libEGL`, `libGL`, …) deliberately stays a system library: it belongs to the graphics
  driver and must never be frozen into the image.

### CI now proves the bundle works

- `ldd` over Qt core, the platform plugins and the bundled system libraries: the build fails when
  anything the app actually loads cannot be resolved inside the bundle. Optional PySide6 plugins
  (PostgreSQL/MySQL drivers, WebEngine, PDF, QML) are excluded by design — their dependencies are
  never shipped and they are never loaded.
- The finished AppImage is started under Xvfb with `QT_QPA_PLATFORM=xcb` and must stay up for 30 s.
  The old smoke test (`--version || true`) returned before `QApplication`, so it proved nothing
  about Qt and would have passed on a broken bundle.
- The version printed by the AppImage is compared against `retrosuite/__init__.py`.

### Verified

- CI, clean Ubuntu 22.04 runner: `ldd` gate green, AppImage reports `Retro Suite 0.9.3a`, GUI up
  for 30 s with `QT_QPA_PLATFORM=xcb`.
- Linux Mint 22.3 **without** a system-wide `libxcb-cursor0`: window up, no output on the terminal,
  still running after 12 s.
- Windows 11: `RetroSuite.exe --version` → `Retro Suite 0.9.3a`, exit code 0; `data\` and `config\`
  created next to the EXE; process alive after 15 s (no console, no crash, `data\tmp` empty).

### Known limits

- The AppImage needs a desktop session with working GL libraries, like any Qt application.
- Tools are not inside the AppImage: `chdman`, `7z`, `xorriso`, `extract-xiso` and friends are
  downloaded on first use into `~/.local/share/retrosuite` (`RETROSUITE_DATA` overrides).
- Desktop integration (icon, menu entry) is not automated yet.
