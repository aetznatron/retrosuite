"""Entry point for packaged builds (PyInstaller on Windows)."""

import sys


def _utf8_ausgabe() -> None:
    """Windows-Konsole/Pipes sind cp1252 — Zeichen wie ✓ oder · würden sonst abstürzen."""
    for strom in (sys.stdout, sys.stderr):
        if strom is None:
            continue
        try:
            strom.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


if __name__ == "__main__":
    _utf8_ausgabe()
    from retrosuite.app import main

    raise SystemExit(main())
