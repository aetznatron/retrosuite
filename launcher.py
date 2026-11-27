"""Entry point for packaged builds (PyInstaller on Windows)."""

from retrosuite.app import main

if __name__ == "__main__":
    raise SystemExit(main())
