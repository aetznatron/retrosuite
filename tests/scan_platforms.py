#!/usr/bin/env python3
"""Alle CHD-Dateien der Sammlung scannen und die ohne Inhaltserkennung sammeln."""
import json
import os
import sys
import time

sys.path.insert(0, "/home/aetznatron/build/retrosuite")
from retrosuite.core import model  # noqa: E402

ROOT = "/run/user/1000/gvfs/smb-share:server=nas02.local,share=roms/Consoles"
OUT = "/tmp/chd_platform_scan.json"
LOG = "/tmp/chd_platform_scan.log"


def folders():
    result = []
    for generation in sorted(os.listdir(ROOT)):
        path = os.path.join(ROOT, generation)
        if not os.path.isdir(path):
            continue
        for name in sorted(os.listdir(path)):
            folder = os.path.join(path, name)
            if not os.path.isdir(folder):
                continue
            files = [f for f in os.listdir(folder) if f.lower().endswith(".chd")]
            if files:
                result.append((folder, sorted(files)))
    # Nicht-ISO-Systeme zuerst, damit früh ein Ergebnis vorliegt
    priority = ("3DO", "CDi", "Neo Geo", "PC Engine", "Jaguar", "Playstation 3", "Gamecube")
    result.sort(key=lambda item: (not any(p in item[0] for p in priority), item[0]))
    return result


def main() -> int:
    data = {}
    started = time.time()
    total_done = 0
    for folder, files in folders():
        counts = {}
        unknown = []
        for name in files:
            path = os.path.join(folder, name)
            try:
                info = model.set_from_path(path)
            except Exception as exc:  # noqa: BLE001
                unknown.append({"file": name, "platform": f"Fehler: {exc}", "note": ""})
                total_done += 1
                continue
            label = info.platform_label
            counts[label] = counts.get(label, 0) + 1
            if info.detection is None or not info.platform:
                unknown.append(
                    {
                        "file": name,
                        "platform": label,
                        "note": (info.detection.note if info.detection else "")[:90],
                        "size": sum(ref.size for ref in info.files),
                    }
                )
            total_done += 1
            if total_done % 50 == 0:
                with open(LOG, "w", encoding="utf-8") as handle:
                    handle.write(f"{total_done} Dateien, {time.time() - started:.0f}s, aktuell {folder}\n")
        data[folder.replace(ROOT + "/", "")] = {
            "count": len(files),
            "counts": counts,
            "unknown": unknown,
        }
        with open(OUT, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=1)
        with open(LOG, "a", encoding="utf-8") as handle:
            handle.write(
                f"fertig: {folder.replace(ROOT + '/', '')} — {len(files)} Dateien, "
                f"{len(unknown)} ohne Inhaltserkennung, {time.time() - started:.0f}s gesamt\n"
            )
    with open(LOG, "a", encoding="utf-8") as handle:
        handle.write(f"FERTIG: {total_done} Dateien in {time.time() - started:.0f}s\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
