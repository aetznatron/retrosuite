#!/usr/bin/env python3
"""Screenshot with a real CHD selected (needs a display or offscreen).

    DISPLAY=:0 .venv/bin/python tests/shot_chd.py <file.chd> [...]
"""
from __future__ import annotations

import os
import sys
import tempfile
import time

CONFIG_DIR = tempfile.mkdtemp(prefix="retrosuite-shot-config-")
os.environ["XDG_CONFIG_HOME"] = CONFIG_DIR
os.environ["RETROSUITE_CONFIG"] = os.path.join(CONFIG_DIR, "settings.json")

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

from PySide6.QtWidgets import QApplication  # noqa: E402

from retrosuite.core import model, tools  # noqa: E402
from retrosuite.ui.main_window import MainWindow  # noqa: E402


def main() -> int:
    paths = sys.argv[1:]
    if not paths:
        print("usage: shot_chd.py <file.chd> [...]", file=sys.stderr)
        return 2
    app = QApplication([])
    window = MainWindow(tools.ToolRegistry())
    window.add_paths(paths)
    for _ in range(30):
        app.processEvents()
        time.sleep(0.05)
    first = None
    for index in range(window.library.topLevelItemCount()):
        item = window.library.topLevelItem(index)
        if first is None:
            first = item
        print("set:", item.text(0), "|", item.text(1))
    if first is not None:
        window.library.setCurrentItem(first)
    for _ in range(30):
        app.processEvents()
        time.sleep(0.05)
    window.show()
    for _ in range(40):
        app.processEvents()
        time.sleep(0.05)
    print("cards:", [(card.target.id, card.radio.isEnabled()) for card in window.cards])
    out_dir = os.path.join(ROOT, "docs", "screenshots")
    os.makedirs(out_dir, exist_ok=True)
    out = os.path.join(out_dir, "chd.png")
    window.grab().save(out)
    app.processEvents()
    print("screenshot:", out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
