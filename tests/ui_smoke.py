#!/usr/bin/env python3
"""Qt smoke test, runs fully offscreen (no display needed).

    QT_QPA_PLATFORM=offscreen .venv/bin/python tests/ui_smoke.py
"""
from __future__ import annotations

import os
os.environ.setdefault("RETROSUITE_LANGUAGE", "de")  # Tests prüfen die deutschen Texte
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
import zlib

CONFIG_DIR = tempfile.mkdtemp(prefix="retrosuite-ui-config-")
os.environ["XDG_CONFIG_HOME"] = CONFIG_DIR
# Cache der Tests getrennt halten (Prüfsummen, Verlauf, Trockenlauf, DAT-Berichte)
os.environ.setdefault("RETROSUITE_CACHE", os.path.join(CONFIG_DIR, "cache"))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["RETROSUITE_CONFIG"] = os.path.join(CONFIG_DIR, "settings.json")

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from retrosuite.core import inspect as inspect_mod  # noqa: E402
from retrosuite.core import dat as dat_mod  # noqa: E402
from retrosuite.core import hashutil, model, pipeline, tools  # noqa: E402
from retrosuite.ui.main_window import MainWindow, ToolsDialog  # noqa: E402

SHOTS = os.path.join(ROOT, "docs")


def pump(app: QApplication, seconds: float = 0.2) -> None:
    end = time.time() + seconds
    while time.time() < end:
        app.processEvents()
        time.sleep(0.01)


def wait_for_run(app: QApplication, window: MainWindow, timeout: float = 180.0) -> None:
    end = time.time() + timeout
    while time.time() < end:
        app.processEvents()
        if not (window.runner and window.runner.is_running()):
            pump(app, 0.4)
            return
        time.sleep(0.02)
    raise TimeoutError("run did not finish")


def select_set(window: MainWindow, uid: str) -> None:
    for index in range(window.library.topLevelItemCount()):
        item = window.library.topLevelItem(index)
        if item.data(0, 0x0100) == uid:  # Qt.UserRole
            window.library.setCurrentItem(item)
            return
    raise AssertionError(f"set {uid} not in library")


def card_for(window: MainWindow, target_id: str):
    for card in window.cards:
        if card.target.id == target_id:
            return card
    return None


def main() -> int:
    app = QApplication([])
    registry = tools.ToolRegistry()
    if not registry.available("extract-xiso"):
        print("FAIL: extract-xiso fehlt", file=sys.stderr)
        return 1

    tmp = tempfile.mkdtemp(prefix="retrosuite-ui-")
    game = os.path.join(tmp, "Testspiel")
    os.makedirs(os.path.join(game, "media"))
    with open(os.path.join(game, "default.xbe"), "wb") as handle:
        handle.write(b"XBEH" + os.urandom(64))
    with open(os.path.join(game, "media", "intro.bik"), "wb") as handle:
        handle.write(os.urandom(120000))

    window = MainWindow(registry)
    window.resize(1300, 940)
    window.show()
    pump(app, 0.3)

    # ---- pack through the UI -------------------------------------------
    window.add_paths([game])
    pump(app)
    if window.library.topLevelItemCount() != 1:
        print(f"FAIL: library has {window.library.topLevelItemCount()} rows", file=sys.stderr)
        return 1
    if not window.cards:
        print("FAIL: no target cards", file=sys.stderr)
        return 1
    create_card = card_for(window, "create")
    if create_card is None or not create_card.radio.isEnabled():
        print("FAIL: create target missing/disabled", file=sys.stderr)
        return 1
    window.btn_enqueue.click()
    pump(app)
    if window.queue_table.rowCount() != 1:
        print("FAIL: job not queued", file=sys.stderr)
        return 1
    window.start_queue()
    wait_for_run(app, window)
    job = window.queue[-1]
    if job.status != "Fertig":
        print(f"FAIL: create job {job.status} {job.detail}", file=sys.stderr)
        return 1
    iso = job.plan.output
    if not os.path.isfile(iso):
        print("FAIL: iso missing", file=sys.stderr)
        return 1
    print(f"ui create ok: {os.path.basename(iso)}")

    # ---- extract the new image through the UI --------------------------
    window.add_paths([iso])
    pump(app)
    iso_set = [s for s in window.sets.values() if s.primary == iso][0]
    select_set(window, iso_set.uid)
    pump(app)
    extract_card = card_for(window, "extract")
    if extract_card is None:
        print("FAIL: extract target missing for xiso", file=sys.stderr)
        return 1
    extract_card.set_checked(True)
    extract_card.set_option("out_dir", os.path.join(tmp, "aus"))
    window.btn_enqueue.click()
    pump(app)
    window.start_queue()
    wait_for_run(app, window)
    job = window.queue[-1]
    if job.status != "Fertig":
        print(f"FAIL: extract job {job.status} {job.detail}", file=sys.stderr)
        return 1
    if not os.path.isdir(job.plan.output):
        print("FAIL: extracted folder missing", file=sys.stderr)
        return 1
    print(f"ui extract ok: {os.path.basename(job.plan.output)}")

    # ---- two sets enqueued at once --------------------------------------
    second_iso = os.path.join(tmp, "Zweites.iso")
    shutil.copy2(iso, second_iso)
    window.add_paths([second_iso])
    pump(app)
    window.library.clearSelection()
    for index in range(window.library.topLevelItemCount()):
        item = window.library.topLevelItem(index)
        if item.text(0) in ("Testspiel.iso", "Zweites.iso"):
            item.setSelected(True)
    pump(app)
    last_index = window.library.topLevelItemCount() - 1
    last_item = window.library.topLevelItem(last_index)
    last_uid = last_item.data(0, Qt.UserRole)
    last_item.setSelected(True)
    pump(app)
    window.btn_move_up.click()
    pump(app)
    moved_index = next(
        (index for index in range(window.library.topLevelItemCount())
         if window.library.topLevelItem(index).data(0, Qt.UserRole) == last_uid), -1)
    if moved_index != last_index - 1:
        print(f"FAIL: Pfeil verschiebt nicht ({last_index} -> {moved_index})", file=sys.stderr)
        return 1
    print("ui pfeile ok: Auswahl eine Position nach oben")
    window.btn_move_down.click()
    pump(app)
    if "2" not in window.btn_enqueue.text():
        print(f"FAIL: enqueue label does not count sets: {window.btn_enqueue.text()}", file=sys.stderr)
        return 1
    multi_card = card_for(window, "extract")
    multi_card.set_checked(True)
    multi_card.set_option("out_dir", os.path.join(tmp, "aus2"))
    rows_before = window.queue_table.rowCount()
    window.btn_enqueue.click()
    pump(app)
    if window.queue_table.rowCount() != rows_before + 2:
        print(f"FAIL: expected 2 new rows, got {window.queue_table.rowCount() - rows_before}", file=sys.stderr)
        return 1
    window.start_queue()
    wait_for_run(app, window)
    for job in window.queue[-2:]:
        if job.status != "Fertig":
            print(f"FAIL: multi job {job.name}: {job.status} {job.detail}", file=sys.stderr)
            return 1
        done_bar = window.queue_table.cellWidget(window._row_for(job), 3)
        if done_bar.value() != 1000:
            print(f"FAIL: finished row not at 100 %: {job.name} {done_bar.value()}", file=sys.stderr)
            return 1
    print("ui multi-queue ok: 2 Sets in einem Schritt eingereiht und abgearbeitet")

    # ---- progress wiring: the row bar shows the job's own fraction ------
    sample = window.queue[-1]
    window._set_progress(sample, 0.42)
    row = window._row_for(sample)
    bar = window.queue_table.cellWidget(row, 3)
    if bar.value() != 420:
        print(f"FAIL: row progress not wired ({bar.value()})", file=sys.stderr)
        return 1
    if not bar.isTextVisible() or "42" not in bar.text():
        print(f"FAIL: percentage missing ({bar.text()!r}, visible={bar.isTextVisible()})", file=sys.stderr)
        return 1
    print(f"ui progress ok: Zeilenbalken zeigt {bar.text()}")

    # ---- row bars are per job, the bottom bar is the whole queue --------
    first_job, last_job = window.queue[-2], window.queue[-1]
    window.events.put(("progress", first_job, 0.9))
    window.events.put(("overall", None, 0.45))
    window._drain_events()
    row_bar = window.queue_table.cellWidget(window._row_for(first_job), 3)
    other_bar = window.queue_table.cellWidget(window._row_for(last_job), 3)
    if row_bar.value() != 900 or window.overall.value() != 450:
        print(
            f"FAIL: separation missing (row={row_bar.value()} overall={window.overall.value()})",
            file=sys.stderr,
        )
        return 1
    if other_bar.value() == 900:
        print("FAIL: neighbouring row changed with another job's progress", file=sys.stderr)
        return 1
    print("ui progress ok: eine Zeile 90 %, Gesamt 45 %, andere Zeile unberührt")

    # ---- CHD through the UI ---------------------------------------------
    cd_dir = os.path.join(tmp, "cdrom")
    os.makedirs(cd_dir)
    with open(os.path.join(cd_dir, "game.bin"), "wb") as handle:
        handle.write(os.urandom(2352 * 120))
    cue_path = os.path.join(cd_dir, "game.cue")
    with open(cue_path, "w") as handle:
        handle.write('FILE "game.bin" BINARY\n  TRACK 01 MODE1/2352\n    INDEX 01 00:00:00\n')
    window.add_paths([cue_path])
    pump(app)
    cue_set = [s for s in window.sets.values() if s.kind == "cue"][-1]
    select_set(window, cue_set.uid)
    pump(app)
    chd_card = card_for(window, "chd_cd")
    if chd_card is None or not chd_card.radio.isEnabled():
        print("FAIL: CHD CD target missing or disabled", file=sys.stderr)
        return 1
    if card_for(window, "extract") is not None:
        print("FAIL: XISO extract offered for a cue set", file=sys.stderr)
        return 1
    chd_card.set_checked(True)
    chd_card.set_option("out_dir", os.path.join(tmp, "chdout"))
    rows_before = window.queue_table.rowCount()
    window.btn_enqueue.click()
    pump(app)
    window.start_queue()
    wait_for_run(app, window)
    chd_job = window.queue[-1]
    if chd_job.status != "Fertig":
        print(f"FAIL: CHD job {chd_job.status} {chd_job.detail}", file=sys.stderr)
        return 1
    chd_file = chd_job.plan.output
    if not os.path.isfile(chd_file):
        print("FAIL: CHD file missing", file=sys.stderr)
        return 1
    from retrosuite.core import detect as detect_mod

    if (detect_mod.chd_header(chd_file) or {}).get("type") != "cd":
        print("FAIL: CHD type not detected as CD", file=sys.stderr)
        return 1
    print(f"ui chd ok: {os.path.basename(chd_file)} erzeugt und geprüft")

    window.add_paths([chd_file])
    pump(app)
    chd_set = [s for s in window.sets.values() if s.primary == chd_file][-1]
    select_set(window, chd_set.uid)
    pump(app)
    if "m3u" not in {card.target.id for card in window.cards}:
        print("FAIL: Ziel M3U-Playlist fehlt", file=sys.stderr)
        return 1
    # PBP ist ein PS1-EBOOT: nur bei erkannter PS1-Disc, sonst keine Karte
    pbp_card = card_for(window, "pbp_from_chd")
    if chd_set.platform == "ps1" and pbp_card is None:
        print(
            f"FAIL: Konvertiere zu PBP fehlt beim PS1-CHD-Set: {[c.target.id for c in window.cards]}",
            file=sys.stderr,
        )
        return 1
    if chd_set.platform != "ps1" and pbp_card is not None:
        print(f"FAIL: PBP-Karte ohne PS1-Plattform ({chd_set.platform})", file=sys.stderr)
        return 1
    if window.cards[-1].target.id != "m3u":
        print(
            f"FAIL: M3U-Playlist nicht als letzte Karte: {[c.target.id for c in window.cards]}",
            file=sys.stderr,
        )
        return 1
    if window.library.dragDropMode() == window.library.DragDropMode.InternalMove:
        print("FAIL: Drag-Umsortierung noch aktiv", file=sys.stderr)
        return 1
    if not hasattr(window, "btn_move_up") or not hasattr(window, "btn_move_down"):
        print("FAIL: Pfeil-Buttons fehlen", file=sys.stderr)
        return 1
    compression = pipeline.get_target("chd_cd").options[0]
    if compression.key != "compression" or len(compression.choices) < 6:
        print(f"FAIL: zu wenige Kompressionsoptionen: {compression.choices}", file=sys.stderr)
        return 1
    print(f"kompression: {', '.join(compression.choices)}")

    iso_card = card_for(window, "chd_extract_cd")
    if iso_card is None or "format" not in iso_card.options():
        print("FAIL: Auswahl CUE/BIN oder ISO fehlt", file=sys.stderr)
        return 1
    format_choices = iso_card.option_choices("format")
    if format_choices != ("CUE + BIN", "ISO", "GDI"):
        print(f"FAIL: Ausgabe ist kein Dropdown: {format_choices}", file=sys.stderr)
        return 1
    iso_option_keys = [row.option.key for row in iso_card._rows]
    if "hash" in iso_option_keys:
        print(f"FAIL: Prüfsumme steckt noch in den Zieloptionen: {iso_option_keys}", file=sys.stderr)
        return 1
    iso_card.set_option("format", "ISO")

    # ---- Wii: WBFS/WIA-Karten und ihre Dropdowns -----------------------
    wii_path = os.path.join(tmp, "FakeWii.iso")
    wii_head = bytearray(0x80)
    wii_head[0:6] = b"RWII01"
    wii_head[0x18:0x1C] = b"\x5d\x1c\x9e\xa3"
    wii_title = b"Fake Wii Disc"
    wii_head[0x20 : 0x20 + len(wii_title)] = wii_title
    with open(wii_path, "wb") as handle:
        handle.write(bytes(wii_head))
        handle.truncate(64 * 2**20)
    window.add_paths([wii_path])
    pump(app)
    wii_set = [s for s in window.sets.values() if s.primary == wii_path][-1]
    if wii_set.platform != "wii":
        print(f"FAIL: Wii-Plattform {wii_set.platform} ({wii_set.detection.note})", file=sys.stderr)
        return 1
    select_set(window, wii_set.uid)
    pump(app)
    wii_ids = {card.target.id for card in window.cards}
    if "wbfs" not in wii_ids or "wia" not in wii_ids:
        print(f"FAIL: WBFS/WIA-Karte fehlt: {sorted(wii_ids)}", file=sys.stderr)
        return 1
    wia_card = card_for(window, "wia")
    if len(wia_card.option_choices("compression")) != 4:
        print(f"FAIL: WIA-Kompression ist kein Dropdown: {wia_card.options()}", file=sys.stderr)
        return 1
    wbfs_card = card_for(window, "wbfs")
    if len(wbfs_card.option_choices("psel")) != 2:
        print(f"FAIL: WBFS-Umfang ist kein Dropdown: {wbfs_card.options()}", file=sys.stderr)
        return 1
    rvz_card = card_for(window, "rvz")
    if rvz_card is None:
        print(f"FAIL: RVZ-Karte fehlt: {sorted(wii_ids)}", file=sys.stderr)
        return 1
    if len(rvz_card.option_choices("compression")) != 6 or len(rvz_card.option_choices("block")) != 4:
        print(f"FAIL: RVZ-Optionen sind keine Dropdowns: {rvz_card.options()}", file=sys.stderr)
        return 1
    print(f"wii ziele ok: {sorted(wii_ids)} · {rvz_card.option_choices('compression')}")

    # ---- WBFS: Kette nach RVZ und zurück zu ISO ------------------------
    wbfs_path = os.path.join(tmp, "FakeWii.wbfs")
    wbfs_bytes = bytearray(0x200 + 0x80)
    wbfs_bytes[0:4] = b"WBFS"
    wbfs_bytes[0x200:0x206] = b"RWII02"
    wbfs_bytes[0x218:0x21C] = b"\x5d\x1c\x9e\xa3"
    wbfs_title = b"Fake Wii WBFS"
    wbfs_bytes[0x220 : 0x220 + len(wbfs_title)] = wbfs_title
    with open(wbfs_path, "wb") as handle:
        handle.write(bytes(wbfs_bytes))
    window.add_paths([wbfs_path])
    pump(app)
    wbfs_set = [s for s in window.sets.values() if s.primary == wbfs_path][-1]
    if wbfs_set.kind != "wbfs" or wbfs_set.platform != "wii":
        print(f"FAIL: WBFS-Erkennung {wbfs_set.kind}/{wbfs_set.platform}", file=sys.stderr)
        return 1
    select_set(window, wbfs_set.uid)
    pump(app)
    wbfs_ids = {card.target.id for card in window.cards}
    if "rvz_from_wbfs" not in wbfs_ids or "wbfs_extract" not in wbfs_ids:
        print(f"FAIL: Ziele für WBFS fehlen: {sorted(wbfs_ids)}", file=sys.stderr)
        return 1
    if window.cards[-1].target.id != "m3u":
        print(
            f"FAIL: M3U nicht zuletzt beim WBFS-Set: {[c.target.id for c in window.cards]}",
            file=sys.stderr,
        )
        return 1
    if card_for(window, "wbfs_extract").target.label != "Konvertiere zu ISO":
        print(f"FAIL: Karte heißt {card_for(window, 'wbfs_extract').target.label}", file=sys.stderr)
        return 1
    chain_card = card_for(window, "rvz_from_wbfs")
    if len(chain_card.option_choices("compression")) != 6:
        print(f"FAIL: Kette RVZ aus WBFS ohne Kompressions-Dropdown: {chain_card.options()}", file=sys.stderr)
        return 1
    print(f"wbfs ziele ok: {sorted(wbfs_ids)}")

    # ---- Ordner: Karten für XISO und ISO9660 ---------------------------
    iso_src = os.path.join(tmp, "OrdnerProbe")
    os.makedirs(iso_src, exist_ok=True)
    with open(os.path.join(iso_src, "a.txt"), "w", encoding="utf-8") as handle:
        handle.write("x")
    window.add_paths([iso_src])
    pump(app)
    folder_set = [s for s in window.sets.values() if s.primary == iso_src][-1]
    select_set(window, folder_set.uid)
    pump(app)
    folder_labels = [card.target.label for card in window.cards]
    if folder_labels.count("Konvertiere zu ISO") != 1 or "Konvertiere zu XISO" not in folder_labels:
        print(f"FAIL: Ordner-Karten: {folder_labels}", file=sys.stderr)
        return 1
    build_card = card_for(window, "iso_build")
    if build_card is None or len(build_card.option_choices("extensions")) != 3:
        print(f"FAIL: ISO-Karte ohne Auswahl-Dropdown: {folder_labels}", file=sys.stderr)
        return 1
    print(f"ordner ziele ok: {folder_labels}")

    # ---- Mehrfach-Disc-Playlist: genau eine Karte (PBP) -----------------
    m3u_dir = os.path.join(tmp, "PlaylistProbe")
    os.makedirs(m3u_dir, exist_ok=True)
    # Echte PS1-Rohspuren bauen, damit die Playlist als PlayStation erkannt wird
    if shutil.which("genisoimage"):
        from retrosuite.core import sector as sector_mod

        src_dir = os.path.join(m3u_dir, "iso")
        os.makedirs(src_dir, exist_ok=True)
        with open(os.path.join(src_dir, "SYSTEM.CNF"), "w", encoding="utf-8") as handle:
            handle.write("BOOT = cdrom:\\SLES_040.37;1\n")
        iso_tmp = os.path.join(m3u_dir, "probe.iso")
        subprocess.run(
            ["genisoimage", "-quiet", "-o", iso_tmp, src_dir],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        data = open(iso_tmp, "rb").read()
        total = len(data) // sector_mod.USER
        with open(os.path.join(m3u_dir, "disc.bin"), "wb") as handle:
            for lba in range(total):
                handle.write(sector_mod.mode2_form1(data[lba * sector_mod.USER:(lba + 1) * sector_mod.USER], lba))
        for name in ("Spiel (Disc 1).cue", "Spiel (Disc 2).cue"):
            with open(os.path.join(m3u_dir, name), "w", encoding="utf-8") as handle:
                handle.write('FILE "disc.bin" BINARY\n  TRACK 01 MODE2/2352\n    INDEX 01 00:00:00\n')
    else:
        for name in ("Spiel (Disc 1).cue", "Spiel (Disc 2).cue"):
            with open(os.path.join(m3u_dir, name), "w", encoding="utf-8") as handle:
                handle.write('FILE "x.bin" BINARY\n  TRACK 01 MODE2/2352\n    INDEX 01 00:00:00\n')
    m3u_path = os.path.join(m3u_dir, "Spiel.m3u")
    with open(m3u_path, "w", encoding="utf-8") as handle:
        handle.write("Spiel (Disc 1).cue\nSpiel (Disc 2).cue\n")
    window.add_paths([m3u_path])
    pump(app)
    m3u_set = [s for s in window.sets.values() if s.primary == m3u_path][-1]
    if m3u_set.kind != "m3u":
        print(f"FAIL: Playlist nicht als Satz erkannt: {m3u_set.kind}", file=sys.stderr)
        return 1
    select_set(window, m3u_set.uid)
    pump(app)
    m3u_cards = [card.target.label for card in window.cards]
    if m3u_cards != ["Konvertiere zu Ordner", "Konvertiere zu PBP"]:
        print(f"FAIL: Playlist-Karten: {m3u_cards} (Plattform {m3u_set.platform}, {m3u_set.detection.note!r})", file=sys.stderr)
        return 1
    m3u_pbp = card_for(window, "pbp")
    if m3u_pbp is None or not {"title", "psp_folder", "level"} <= set(m3u_pbp.options()):
        print(f"FAIL: EBOOT-Optionen fehlen: {m3u_pbp.options() if m3u_pbp else None}", file=sys.stderr)
        return 1
    print(f"ui pbp ok: Optionen {sorted(m3u_pbp.options())}")
    print(f"playlist ziele ok: {m3u_cards}")

    # ---- M3U aus Wii-ISOs: ein Auftrag pro Disc ------------------------
    multi_iso_dir = os.path.join(tmp, "WiiProbe")
    os.makedirs(multi_iso_dir, exist_ok=True)
    for number in (1, 2):
        shutil.copy(wii_path, os.path.join(multi_iso_dir, f"Wii Probe (Disc {number}).iso"))
    multi_m3u = os.path.join(multi_iso_dir, "Wii Probe.m3u")
    with open(multi_m3u, "w", encoding="utf-8") as handle:
        handle.write("Wii Probe (Disc 1).iso\nWii Probe (Disc 2).iso\n")
    window.add_paths([multi_m3u])
    pump(app)
    multi_wii_set = [s for s in window.sets.values() if s.primary == multi_m3u][-1]
    if multi_wii_set.kind != "m3u":
        print(f"FAIL: Wii-Playlist nicht erkannt: {multi_wii_set.kind}", file=sys.stderr)
        return 1
    select_set(window, multi_wii_set.uid)
    pump(app)
    if "rvz" not in {card.target.id for card in window.cards}:
        print(f"FAIL: RVZ fehlt bei der Wii-Playlist: {[c.target.id for c in window.cards]}", file=sys.stderr)
        return 1
    if not hasattr(window, "verify_check") or not window.verify_check.isChecked():
        print("FAIL: Checkbox 'Nach dem Lauf prüfen' fehlt oder ist aus", file=sys.stderr)
        return 1
    window.verify_check.setChecked(False)
    rvz_multi_card = card_for(window, "rvz")
    rvz_multi_card.set_checked(True)
    rvz_multi_card.set_option("out_dir", os.path.join(tmp, "wiirvz"))
    rows_before = window.queue_table.rowCount()
    window.btn_enqueue.click()
    pump(app)
    added_rows = window.queue_table.rowCount() - rows_before
    if added_rows != 2:
        print(f"FAIL: M3U ergab {added_rows} Aufträge (erwartet 2)", file=sys.stderr)
        return 1
    if "zerlegt" not in window.status_label.text():
        print(f"FAIL: Statusmeldung {window.status_label.text()!r}", file=sys.stderr)
        return 1
    if any(step.kind == "verify" for job in window.queue[-added_rows:] for step in job.plan.steps):
        print("FAIL: Prüfung lief trotz abgeschalteter Checkbox", file=sys.stderr)
        return 1
    window.verify_check.setChecked(True)
    pump(app)
    print(
        f"wii m3u ziele ok: {added_rows} Aufträge ohne Prüfschritte — {window.status_label.text()}"
    )
    window.clear_queue()
    pump(app)

    # ---- CHD: CSO-Karten (Kette über eine temporäre ISO) ---------------
    chd_probe_dir = os.path.join(tmp, "chdprobe")
    os.makedirs(os.path.join(chd_probe_dir, "d"), exist_ok=True)
    with open(os.path.join(chd_probe_dir, "d", "game.txt"), "w") as handle:
        handle.write("CHD Probe\n" * 5000)
    chd_probe_iso = os.path.join(chd_probe_dir, "probe.iso")
    subprocess.run(
        ["genisoimage", "-quiet", "-o", chd_probe_iso, "-V", "CHDPROBE", "-iso-level", "3",
         os.path.join(chd_probe_dir, "d")],
        check=True,
    )
    chd_probe_cue = os.path.join(chd_probe_dir, "probe.cue")
    with open(chd_probe_cue, "w") as handle:
        handle.write('FILE "probe.iso" BINARY\n  TRACK 01 MODE1/2048\n    INDEX 01 00:00:00\n')
    chd_probe_path = os.path.join(chd_probe_dir, "probe.chd")
    chdman = tools.ToolRegistry().path("chdman") or "chdman"
    subprocess.run([chdman, "createcd", "-i", chd_probe_cue, "-o", chd_probe_path, "-f"], check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    window.add_paths([chd_probe_path])
    pump(app)
    select_set(window, [s for s in window.sets.values() if s.primary == chd_probe_path][-1].uid)
    pump(app)
    chd_cards = {card.target.id: card.target.label for card in window.cards}
    if "cso_from_chd" not in chd_cards:
        print(f"FAIL: CHD-Karten ohne CSO: {chd_cards}", file=sys.stderr)
        return 1
    if chd_cards["cso_from_chd"] != "Konvertiere zu CSO/ZSO":
        print(f"FAIL: CSO-Label {chd_cards['cso_from_chd']!r}", file=sys.stderr)
        return 1
    cso_card = card_for(window, "cso_from_chd")
    if "format" not in cso_card.options():
        print(f"FAIL: Formatauswahl fehlt: {cso_card.options()}", file=sys.stderr)
        return 1
    print(f"chd cso ziele ok: {sorted(chd_cards.values())}")

    # ---- CSO: Karte "Konvertiere zu ISO" -------------------------------
    cso_dir = os.path.join(tmp, "cso-ui")
    os.makedirs(os.path.join(cso_dir, "tree", "d"), exist_ok=True)
    with open(os.path.join(cso_dir, "tree", "d", "text.txt"), "w") as handle:
        handle.write("CSO Test\n" * 20000)
    cso_iso = os.path.join(cso_dir, "cso-ui.iso")
    subprocess.run(
        ["genisoimage", "-quiet", "-o", cso_iso, "-V", "CSOUITEST", "-iso-level", "3", os.path.join(cso_dir, "tree")],
        check=True,
    )
    cso_path = os.path.join(cso_dir, "cso-ui.cso")
    subprocess.run(
        [tools.ToolRegistry().path("maxcso") or "maxcso", "--quiet", "--fast", cso_iso, "-o", cso_path],
        check=True,
    )
    window.add_paths([cso_path])
    pump(app)
    cso_set = [s for s in window.sets.values() if s.primary == cso_path][-1]
    if cso_set.kind != "cso":
        print(f"FAIL: CSO nicht erkannt: {cso_set.kind}", file=sys.stderr)
        return 1
    select_set(window, cso_set.uid)
    pump(app)
    if "cso_extract" not in {card.target.id for card in window.cards}:
        print(f"FAIL: CSO-Karten {[c.target.id for c in window.cards]}", file=sys.stderr)
        return 1
    print(f"cso ui ok: {[card.target.label for card in window.cards]}")

    # ---- Button "Inhalt ansehen": Textdokument ohne Entpacken ------------
    if not hasattr(window, "btn_inspect"):
        print("FAIL: Button 'Inhalt ansehen' fehlt", file=sys.stderr)
        return 1
    if not window.btn_inspect.isEnabled():
        print("FAIL: Button ist ohne Auswahl nicht aktiv bzw. nicht aktiviert", file=sys.stderr)
        return 1
    os.environ["RETROSUITE_NO_OPEN"] = "1"
    if window.current_set is None:
        selected = [item for item in window.library.selectedItems() if item.parent() is None]
        print(f"DEBUG current_set=None, ausgewählt={len(selected)}", file=sys.stderr)
        select_set(window, cso_set.uid)
        pump(app)
    window.btn_inspect.click()
    pump(app)
    listing_path = inspect_mod.text_path(cso_path)
    if not os.path.isfile(listing_path):
        print(
            f"FAIL: Textdokument fehlt: {listing_path} (Status: {window.status_label.text()!r})",
            file=sys.stderr,
        )
        return 1
    body = open(listing_path, encoding="utf-8").read()
    for needle in ("Inhalt:", "Dateisystem:", "Volume-Label:", "Name\tGröße\tBytes\tDatum", "TEXT.TXT"):
        if needle.lower() not in body.lower():
            print(f"FAIL: Textdokument ohne {needle!r}:\n{body[:400]}", file=sys.stderr)
            return 1
    if "TEXT.TXT" not in body.upper() or "CSOUITEST" not in body:
        print(f"FAIL: Inhalt unvollständig:\n{body[:400]}", file=sys.stderr)
        return 1
    window.library.clearSelection()
    pump(app)
    if window.btn_inspect.isEnabled() or window.current_set is not None:
        print("FAIL: Button bleibt ohne Auswahl aktiv", file=sys.stderr)
        return 1
    select_set(window, cso_set.uid)
    pump(app)
    print(f"inhalt ui ok: Textdokument {os.path.getsize(listing_path)} Bytes, Button richtig geschaltet")

    # ---- rewrite tab visibility and tools dialog -----------------------
    select_set(window, iso_set.uid)
    pump(app)
    rewrite_card = card_for(window, "rewrite")
    if rewrite_card is None:
        print("FAIL: rewrite target missing", file=sys.stderr)
        return 1
    dialog = ToolsDialog(registry, window)
    if dialog.table.rowCount() < 8:
        print("FAIL: tools dialog empty", file=sys.stderr)
        return 1
    dialog.close()
    print(f"ui tools ok: {registry.summary()}")

    # ---- screenshot for the docs ---------------------------------------
    os.makedirs(SHOTS, exist_ok=True)
    shot = os.path.join(SHOTS, "retrosuite.png")
    window.grab().save(shot, "png")
    print(f"screenshot: {shot}")

    # ---- queue columns: resizable and remembered -----------------------
    from PySide6.QtWidgets import QHeaderView

    header = window.queue_table.horizontalHeader()
    modes = {header.sectionResizeMode(index) for index in range(window.queue_table.columnCount())}
    if modes != {QHeaderView.Interactive}:
        print(f"FAIL: queue columns not interactive: {modes}", file=sys.stderr)
        return 1
    # ---- Bibliothek leeren ----------------------------------------------
    if window.library.topLevelItemCount() == 0:
        print("FAIL: Bibliothek vor dem Leeren leer", file=sys.stderr)
        return 1
    window.btn_clear_library.click()
    pump(app)
    if window.library.topLevelItemCount() or window.sets:
        print(f"FAIL: Bibliothek nicht geleert ({window.library.topLevelItemCount()} Zeilen)", file=sys.stderr)
        return 1
    if window.cards or window.btn_enqueue.isEnabled():
        print("FAIL: Ziele nach dem Leeren nicht zurückgesetzt", file=sys.stderr)
        return 1
    print(f"ui leeren ok: {window.status_label.text()}")

    window.queue_table.setColumnWidth(1, 233)
    window._save_config()
    # ---- ROM-Karten: eine Tabelle statt eines Blocks je Plattform --------
    def md_bytes() -> bytes:
        roh = bytearray(b"\x00" * (1024 * 1024))
        roh[0x100:0x110] = b"SEGA GENESIS    "
        return bytes(roh)

    def snes_bytes() -> bytes:
        return bytes(range(256)) * (4096 * 1024 // 256)

    def jag_bytes() -> bytes:
        roh = b"\x00" * 0x800 + b"ATARI JAGUAR" + b"\x00" * 0x800
        return roh + b"\x00" * (1024 * 1024 - len(roh))

    def ax_bytes() -> bytes:
        roh = bytearray(b"\x00" * (1024 * 1024))
        roh[0x100:0x110] = b"SEGA 32X       "
        return bytes(roh)

    # (Name, Datei, Inhalt, Plattform, Karte, Kartenname, Auswahl, Packen erwartet)
    rom_tabelle = (
        ("megadrive", "Mega Drive Probe (Europe).md", md_bytes, "genesis", "gen_convert",
         "Konvertiere zu .gen / .bin / .smd",
         (".gen (Rohabbild, andere Endung)", ".bin (Rohabbild, andere Endung)",
          ".smd (Super Magic Drive, verschachtelt)"), True),
        ("megadrive .bin", "Mega Drive Probe (Europe).bin", md_bytes, "genesis", "gen_convert",
         "Konvertiere zu .md / .gen / .smd",
         (".md (Rohabbild)", ".gen (Rohabbild, andere Endung)",
          ".smd (Super Magic Drive, verschachtelt)"), True),
        ("snes", "SNES Probe (Europe).sfc", snes_bytes, "snes", "snes_convert",
         "Konvertiere zu .smc / .snes",
         (".smc (mit 512-Byte-Kopierkopf)", ".snes (ohne Kopierkopf)"), True),
        ("jaguar", "Jaguar Probe (World).j64", jag_bytes, "jaguar", "jag_convert",
         "Konvertiere zu .jag", (), True),
        ("32x", "32X Probe (Japan, USA).32x", ax_bytes, "sega32x", "gen_convert",
         "Konvertiere zu .bin / .smd",
         (".bin (Rohabbild, andere Endung)", ".smd (Super Magic Drive, verschachtelt)"), True),
    )
    for name, datei, inhalt, plattform, karte, erwartet, auswahl, mit_packen in rom_tabelle:
        pfad = os.path.join(tmp, datei)
        with open(pfad, "wb") as handle:
            handle.write(inhalt())
        window.add_paths([pfad])
        pump(app)
        satz = [item for item in window.sets.values() if item.primary == pfad][-1]
        select_set(window, satz.uid)
        pump(app)
        karten = {card.target.id: card.radio.text() for card in window.cards}
        if satz.platform != plattform or karten.get(karte) != erwartet:
            print(f"FAIL: {name}-Karten: {satz.platform!r} {karten}", file=sys.stderr)
            return 1
        if mit_packen and "rom_pack" not in karten:
            print(f"FAIL: Packen fehlt bei {name}: {karten}", file=sys.stderr)
            return 1
        card = card_for(window, karte)
        if card is None or card.option_choices("format") != auswahl:
            print(f"FAIL: {name}-Auswahl: {card.option_choices('format') if card else None}", file=sys.stderr)
            return 1
        # Eine einzige zulässige Ausgabe (Jaguar) blendet die Zeile aus
        if len(auswahl) < 2 and "format" in card.options():
            print(f"FAIL: {name} zeigt eine Auswahlzeile ohne Alternative", file=sys.stderr)
            return 1
        print(f"ui rom {name} ok: {erwartet} · Auswahl {card.option_choices('format')}")

    # ---- Datei-Filter: alle erkannten ROM-Endungen und .bin sichtbar ------
    from retrosuite.core import detect as detect_mod

    filters = window.file_filters()
    teile = filters.split(";;")
    if len(teile) != 4 or not teile[0].startswith("Images und ROMs"):
        print(f"FAIL: Filteraufbau: {teile}", file=sys.stderr)
        return 1
    rom_filter = next(t for t in teile if t.startswith("ROMs"))
    images_filter = next(t for t in teile if t.startswith("Images ("))
    fehlend = [s for s in detect_mod.ROM_PLATFORM_BY_SUFFIX if "*" + s not in rom_filter]
    if fehlend:
        print(f"FAIL: ROM-Filter ohne {fehlend}", file=sys.stderr)
        return 1
    if "*.bin" not in rom_filter or "*.bin" not in images_filter:
        print(f"FAIL: .bin fehlt im Filter: {rom_filter}", file=sys.stderr)
        return 1
    if teile[0].count("*.bin") != 1:
        print(f"FAIL: *.bin doppelt im Sammelfilter: {teile[0]}", file=sys.stderr)
        return 1
    print(
        f"ui filter ok: {len(detect_mod.ROM_PLATFORM_BY_SUFFIX)} ROM-Endungen + *.bin sichtbar, "
        "*.bin auch unter Images, keine Dopplung"
    )

    window.close()
    probe = MainWindow(registry)
    if probe.queue_table.columnWidth(1) != 233:
        print(f"FAIL: column width not restored ({probe.queue_table.columnWidth(1)})", file=sys.stderr)
        return 1
    probe.close()
    print("queue columns ok: frei veränderbar und gespeichert")

    # ---- Trockenlauf: prüfen ohne zu schreiben -------------------------
    window.add_paths([cue_path])
    pump(app)
    probe_set = [s for s in window.sets.values() if s.primary == cue_path][-1]
    select_set(window, probe_set.uid)
    pump(app)
    dry_card = card_for(window, "chd_cd")
    if dry_card is None:
        print("FAIL: CHD-Karte für den Trockenlauf fehlt", file=sys.stderr)
        return 1
    dry_card.set_checked(True)
    dry_dir = os.path.join(tmp, "dry-target")
    dry_card.set_option("out_dir", dry_dir)
    window.btn_enqueue.click()
    pump(app)
    window.dry_run()
    pump(app)
    report = os.path.join(
        os.environ.get("RETROSUITE_CACHE") or os.path.join(
            os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache"), "retrosuite"
        ),
        "trockenlauf",
        "Trockenlauf.txt",
    )
    if not os.path.isfile(report):
        print(f"FAIL: Trockenlauf-Bericht fehlt: {report}", file=sys.stderr)
        return 1
    text = open(report, encoding="utf-8").read()
    if "Trockenlauf" not in text or "bereit" not in text:
        print(f"FAIL: Trockenlauf-Bericht unklar: {text[:120]!r}", file=sys.stderr)
        return 1
    if os.path.isdir(dry_dir):
        print(f"FAIL: Trockenlauf hat den Zielordner angelegt: {dry_dir}", file=sys.stderr)
        return 1
    if "Trockenlauf" not in window.status_label.text():
        print(f"FAIL: Statuszeile ohne Trockenlauf: {window.status_label.text()!r}", file=sys.stderr)
        return 1
    print(f"ui trockenlauf ok: {window.status_label.text()}, Zielordner bleibt unberührt")

    # ---- Verlauf: Knopf schreibt das Textdokument ----------------------
    window.open_journal()
    pump(app)
    journal_doc = os.path.join(
        os.environ.get("RETROSUITE_CACHE") or os.path.join(
            os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache"), "retrosuite"
        ),
        "verlauf",
        "Verlauf.txt",
    )
    if not os.path.isfile(journal_doc):
        print(f"FAIL: Verlaufsdokument fehlt: {journal_doc}", file=sys.stderr)
        return 1
    if "Verlauf" not in window.status_label.text():
        print(f"FAIL: Statuszeile ohne Verlauf: {window.status_label.text()!r}", file=sys.stderr)
        return 1
    print(f"ui verlauf ok: {window.status_label.text()}")

    # ---------------------------------------------------------------
    # PS3-Satz: Zeile sichtbar, BEIDE Knöpfe aktiv (der Entschlüsseln-Knopf
    # blieb in 0.9.45 dauerhaft grau, weil ihn niemand freischaltete).
    # ---------------------------------------------------------------
    ps3_src = os.path.join(tmp, "ps3-src")
    os.makedirs(os.path.join(ps3_src, "PS3_GAME", "USRDIR"), exist_ok=True)
    with open(os.path.join(ps3_src, "PS3_DISC.SFB"), "wb") as handle:
        handle.write(b"SFB" + b"\0" * 64)
    with open(os.path.join(ps3_src, "PS3_GAME", "PARAM.SFO"), "wb") as handle:
        handle.write(b"\0PSF" + b"\0" * 60)
    with open(os.path.join(ps3_src, "PS3_GAME", "USRDIR", "EBOOT.BIN"), "wb") as handle:
        # kein SCE-und kein ELF-Kopf -> sieht wie Ciphertext aus, also entschlüsselbar
        handle.write(bytes(range(256)) * 16)
    ps3_iso = os.path.join(tmp, "PS3 Probe.iso")
    subprocess.run(
        [registry.path("genisoimage"), "-quiet", "-o", ps3_iso, "-V", "PS3PROBE",
         "-iso-level", "3", ps3_src],
        check=True,
    )
    window.add_paths([ps3_iso])
    pump(app)
    ps3_set = [item for item in window.sets.values() if item.primary == ps3_iso][-1]
    select_set(window, ps3_set.uid)
    pump(app)
    if ps3_set.platform != "ps3":
        print(f"FAIL: PS3-Fixture erkannt als {ps3_set.platform!r}", file=sys.stderr)
        return 1
    if window.ps3_row.isHidden():
        print("FAIL: PS3-Zeile bleibt bei gewähltem PS3-Satz versteckt", file=sys.stderr)
        return 1
    if not window.btn_ps3.isEnabled():
        print("FAIL: Prüfen-Knopf bei PS3-Satz nicht aktiv", file=sys.stderr)
        return 1
    # Entschlüsseln ist jetzt eine Zielkarte (Warteschlange), kein Knopf in der Zeile
    karten = {getattr(card.target, "id", "") for card in window.cards}
    if "ps3_decrypt" not in karten:
        print(f"FAIL: Karte 'Entschlüsseln' fehlt bei PS3: {sorted(karten)}", file=sys.stderr)
        return 1
    entschluesseln = next(card for card in window.cards if card.target.id == "ps3_decrypt")
    if not entschluesseln.radio.isEnabled():
        print("FAIL: Karte 'Entschlüsseln' ist trotz PS3 gesperrt", file=sys.stderr)
        return 1
    print("ui ps3 ok: Zeile nur bei PS3, Prüfen aktiv, Karte 'Entschlüsseln' vorhanden")

    # Der Schlüsselordner steht nur in der Konfiguration — er muss trotzdem im Plan landen
    ps3_keys = os.path.join(tmp, "ps3-keys")
    os.makedirs(ps3_keys, exist_ok=True)
    with open(os.path.join(ps3_keys, "PS3 Probe (Europe).dkey"), "w") as handle:
        handle.write("44" * 16 + "\n")
    window.config["key_dir"] = ps3_keys
    entschluesseln.radio.setChecked(True)
    app.processEvents()
    window.enqueue()
    app.processEvents()
    gestellt = [job for job in window.queue if job.plan.target.id == "ps3_decrypt"]
    if not gestellt:
        print("FAIL: Entschlüsseln wurde nicht eingereiht", file=sys.stderr)
        return 1
    grund = gestellt[-1].plan.blocked or ""
    if "Schlüsselordner" in grund or "kein Schlüssel" in grund:
        print(f"FAIL: Schlüsselordner kommt nicht im Plan an: {grund}", file=sys.stderr)
        return 1
    print("ui ps3 schluessel ok: key_dir aus der Konfiguration erreicht den Plan")

    # ---- Prüfsumme anzeigen: ohne Umbau, als Textdokument --------------
    window.add_paths([cue_path])
    pump(app)
    hash_set = [item for item in window.sets.values() if item.primary == cue_path][-1]
    select_set(window, hash_set.uid)
    pump(app)
    if not window.btn_checksum.isEnabled():
        print("FAIL: Prüfsummen-Knopf bei ausgewähltem Set nicht aktiv", file=sys.stderr)
        return 1
    # Die Zeile sitzt im Extras-Reiter, nicht in einer Karte
    if window.tabs.count() != 2 or window.tabs.tabText(1) != "Extras":
        print(
            f"FAIL: Reiter fehlen: {[window.tabs.tabText(i) for i in range(window.tabs.count())]}",
            file=sys.stderr,
        )
        return 1
    position = window.tools_layout.indexOf(window.checksum_row)
    if position < 0:
        print("FAIL: Prüfsummen-Zeile fehlt im Extras-Reiter", file=sys.stderr)
        return 1
    # Die PS3-Zeile muss nach jedem Neuaufbau im Layout bleiben (sie wird nur
    # versteckt, nicht aus dem Layout genommen — sonst erscheint sie nie wieder).
    if window.tools_layout.indexOf(window.ps3_row) < 0:
        print("FAIL: PS3-Zeile wurde aus dem Extras-Reiter entfernt", file=sys.stderr)
        return 1
    # isHidden() statt isVisible(): der Extras-Reiter ist im Test nicht aktiv, also
    # meldet isVisible() für jedes Kind False — geprüft wird die Absicht des Codes.
    if not window.ps3_row.isHidden():
        print("FAIL: PS3-Zeile steht bei einem Nicht-PS3-Satz nicht auf versteckt", file=sys.stderr)
        return 1
    cards_before = [
        window.tools_layout.itemAt(i).widget()
        for i in range(position)
        if window.tools_layout.itemAt(i).widget() is not None
    ]
    if any(not hasattr(item, "target") for item in cards_before):
        print(f"FAIL: Prüfsummen-Zeile steht nicht unter den Karten (Position {position})", file=sys.stderr)
        return 1
    window.hash_box.setCurrentText("CRC32")
    window.btn_checksum.click()
    deadline = time.time() + 20
    while time.time() < deadline and not window.last_checksum_text:
        pump(app)
        time.sleep(0.05)
    wanted_crc = hashutil.digest_file(cue_path, "CRC32")
    if (
        "CRC32" not in window.last_checksum_text
        or not wanted_crc
        or wanted_crc not in window.last_checksum_text
    ):
        print(f"FAIL: Prüfsummen-Ergebnis falsch: {window.last_checksum_text[:120]!r}", file=sys.stderr)
        return 1
    if "Prüfsumme" not in window.status_label.text():
        print(f"FAIL: Statuszeile ohne Prüfsumme: {window.status_label.text()!r}", file=sys.stderr)
        return 1
    doc = hashutil.report_path(cue_path, "CRC32")
    if not os.path.isfile(doc):
        print(f"FAIL: Prüfsummen-Dokument fehlt: {doc}", file=sys.stderr)
        return 1
    print(f"ui pruefsumme ok: {window.status_label.text()}")

    # ---- DAT-Prüfung: ZIP-ROM gegen ein DAT ----------------------------
    rom_bytes = b"ROM" + bytes(range(256)) * 8
    rom_crc = f"{zlib.crc32(rom_bytes) & 0xFFFFFFFF:08x}"
    dat_path = os.path.join(tmp, "snes-probe.dat")
    with open(dat_path, "w", encoding="utf-8") as handle:
        handle.write(
            '<?xml version="1.0"?>\n<datafile><header><name>Probe DAT</name>'
            "<version>2026</version></header>\n"
            f'<game name="Probe (Europe)"><rom name="Probe (Europe).sfc" '
            f'size="{len(rom_bytes)}" crc="{rom_crc}"/></game></datafile>\n'
        )
    rom_zip = os.path.join(tmp, "Probe (Europe).zip")
    with zipfile.ZipFile(rom_zip, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("Probe (Europe).sfc", rom_bytes)
    window.add_paths([rom_zip])
    pump(app)
    rom_set = [item for item in window.sets.values() if item.primary == rom_zip][-1]
    select_set(window, rom_set.uid)
    pump(app)
    window.dat_current = dat_mod.load(dat_path)
    window.dat_label.setText(window.dat_current.label)
    window.btn_dat_check.setEnabled(True)
    window.check_dat()
    for _step in range(60):
        pump(app, 0.1)
        if window.last_dat_text:
            break
    if "im DAT als" not in window.last_dat_text:
        print(f"FAIL: DAT-Prüfung ohne Treffer: {window.last_dat_text!r}", file=sys.stderr)
        return 1
    report_name = window.dat_current.label.replace("·", "-")
    report_path = os.path.join(
        os.environ.get("RETROSUITE_CACHE") or os.path.join(
            os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache"), "retrosuite"
        ),
        "dat",
        f"{report_name} - Pruefung.txt",
    )
    if not os.path.isfile(report_path):
        print(f"FAIL: DAT-Bericht fehlt: {report_path}", file=sys.stderr)
        return 1
    if "1 im DAT" not in window.status_label.text() and "von 1 im DAT" not in window.status_label.text():
        print(f"FAIL: Statuszeile ohne DAT-Ergebnis: {window.status_label.text()!r}", file=sys.stderr)
        return 1
    print(f"ui dat ok: {window.status_label.text()}")

    # ---- Profil anwenden: Ziel und Optionen kommen aus der Datei --------
    from retrosuite.core import profiles as profiles_mod

    profiles_mod.PROFILES_PATH = os.path.join(CONFIG_DIR, "profiles.json")
    profiles_mod.save(
        [
            {
                "name": "Probe CHD",
                "target_id": "chd_cd",
                "options": {"out_dir": os.path.join(tmp, "aus-profil")},
                "platform": "",
            }
        ]
    )
    select_set(window, probe_set.uid)
    pump(app)
    window._reload_profiles()
    index = window.profile_box.findData("Probe CHD")
    if index < 0:
        print(f"FAIL: Profil nicht in der Auswahl: {[window.profile_box.itemText(i) for i in range(window.profile_box.count())]}", file=sys.stderr)
        return 1
    window.profile_box.setCurrentIndex(index)
    window._profile_chosen(index)
    pump(app)
    profile_card = card_for(window, "chd_cd")
    if profile_card is None or not profile_card.is_checked():
        print("FAIL: Profil hat das Ziel nicht gewählt", file=sys.stderr)
        return 1
    out_value = profile_card.options().get("out_dir", "")
    if out_value != os.path.join(tmp, "aus-profil"):
        print(f"FAIL: Profil-Option nicht gesetzt: {out_value!r}", file=sys.stderr)
        return 1
    print(f"ui profil ok: {window.status_label.text()}, out_dir aus dem Profil")

    # ---- Fortsetzen: erledigte Sätze werden erkannt und übersprungen ----
    window._refresh_done_states()
    pump(app)
    if cue_path not in window._done_sources:
        print(f"FAIL: erledigter Satz nicht im Verlauf: {[p[:40] for p in list(window._done_sources)[:3]]}", file=sys.stderr)
        return 1
    state_text = ""
    for index in range(window.library.topLevelItemCount()):
        item = window.library.topLevelItem(index)
        if window.sets[item.data(0, Qt.UserRole)].primary == cue_path:
            state_text = item.text(4)
            break
    if "erledigt" not in state_text:
        print(f"FAIL: Bibliothek zeigt den Zustand nicht: {state_text!r}", file=sys.stderr)
        return 1
    window.add_paths([cue_path])
    pump(app)
    fresh_cue = [item for item in window.sets.values() if item.primary == cue_path][-1]
    select_set(window, fresh_cue.uid)
    pump(app)
    skip_card = card_for(window, "chd_cd")
    if skip_card is None:
        print("FAIL: CHD-Karte fehlt für den Fortsetzen-Test", file=sys.stderr)
        return 1
    skip_card.set_checked(True)
    window.skip_done_check.setChecked(True)
    before = len(window.queue)
    window.btn_enqueue.click()
    pump(app)
    if len(window.queue) != before:
        print(f"FAIL: erledigter Satz wurde erneut eingereiht ({len(window.queue)} statt {before})", file=sys.stderr)
        return 1
    if "übersprungen" not in window.status_label.text():
        print(f"FAIL: Statuszeile ohne Hinweis: {window.status_label.text()!r}", file=sys.stderr)
        return 1
    print(f"ui fortsetzen ok: {window.status_label.text()}, Bibliothek zeigt: {state_text}")

    # ---- Cue-Editor: Knopf, Prüfung, Speichern mit Sicherung -----------
    from retrosuite.ui.cue_dialog import CueDialog

    window.add_paths([cue_path])
    pump(app)
    edit_set = [item for item in window.sets.values() if item.primary == cue_path][-1]
    select_set(window, edit_set.uid)
    pump(app)
    if not window.btn_cue.isEnabled():
        print("FAIL: Cue-Knopf bei einem CUE-Set nicht aktiv", file=sys.stderr)
        return 1
    dialog = CueDialog(cue_path, window)
    problems = dialog.check()
    if problems:
        print(f"FAIL: Cuesheet meldet Probleme: {problems}", file=sys.stderr)
        return 1
    dialog.editor.appendPlainText("    INDEX 02 00:02:00")
    if not dialog.save():
        print("FAIL: Cue-Editor speichert nicht", file=sys.stderr)
        return 1
    if not os.path.isfile(cue_path + ".old"):
        print("FAIL: Sicherung .old fehlt nach dem Speichern", file=sys.stderr)
        return 1
    text = open(cue_path, encoding="utf-8").read()
    if "INDEX 02" not in text:
        print(f"FAIL: Änderung nicht geschrieben: {text!r}", file=sys.stderr)
        return 1
    dialog.close()
    print(f"ui cue-editor ok: {open(cue_path + '.old', encoding='utf-8').read().count('TRACK')} Spur(en) gesichert")

    # ---- Aus Verlauf fortsetzen: offener Satz wird eingereiht ----------
    from retrosuite.core import journal as journal_mod

    open_cue = os.path.join(tmp, "offen", "weiter.cue")
    os.makedirs(os.path.dirname(open_cue), exist_ok=True)
    with open(os.path.join(tmp, "offen", "weiter.bin"), "wb") as handle:
        handle.write(os.urandom(2352 * 60))
    with open(open_cue, "w", encoding="utf-8") as handle:
        handle.write('FILE "weiter.bin" BINARY\n  TRACK 01 MODE1/2352\n    INDEX 01 00:00:00\n')
    window.add_paths([open_cue])
    pump(app)
    open_set = [item for item in window.sets.values() if item.primary == open_cue][-1]
    # Simulierter Absturz: Startzeile ohne Ergebnis
    started_plan = pipeline.plan(
        open_set,
        pipeline.get_target("chd_cd"),
        {"out_dir": os.path.join(tmp, "weiter-out")},
        registry,
    )
    journal_mod.start(model.Job(started_plan), registry)
    before = len(window.queue)
    window.resume_from_journal()
    pump(app)
    if len(window.queue) != before + 1:
        print(f"FAIL: Fortsetzen reihte {len(window.queue) - before} Aufträge ein: {window.status_label.text()!r}", file=sys.stderr)
        return 1
    resumed = window.queue[-1]
    if resumed.plan.target.id != "chd_cd" or resumed.plan.options.get("out_dir") != os.path.join(tmp, "weiter-out"):
        print(f"FAIL: Fortsetzen ohne Ziel/Optionen: {resumed.plan.target.id} {resumed.plan.options}", file=sys.stderr)
        return 1
    if "Verlauf" not in window.status_label.text():
        print(f"FAIL: Statuszeile ohne Hinweis: {window.status_label.text()!r}", file=sys.stderr)
        return 1
    print(f"ui fortsetzen2 ok: {window.status_label.text()}")

    # ---- Archiv: Karte heißt "Entpacken", nicht "Konvertiere zu Ordner" --
    import zipfile as zipfile_mod

    archiv_dir = os.path.join(tmp, "ArchivProbe")
    os.makedirs(archiv_dir, exist_ok=True)
    zip_path = os.path.join(archiv_dir, "CD32 Spiel (Europe).zip")
    with zipfile_mod.ZipFile(zip_path, "w", zipfile_mod.ZIP_DEFLATED) as archive:
        archive.writestr("spiel.cue", 'FILE "spiel.bin" BINARY\n  TRACK 01 MODE1/2352\n    INDEX 01 00:00:00\n')
        archive.writestr("spiel.bin", bytes(range(256)) * 400)
    window.add_paths([zip_path])
    pump(app)
    archiv_set = [item for item in window.sets.values() if item.primary == zip_path][-1]
    # Ein bereits aktuelles Set feuert kein selectionChanged — erst etwas anderes wählen
    andere = next((item for item in window.sets.values() if item.primary != zip_path), None)
    if andere is not None:
        select_set(window, andere.uid)
        pump(app)
    select_set(window, archiv_set.uid)
    pump(app)
    archiv_labels = [card.target.label for card in window.cards]
    if archiv_labels != ["Entpacken"]:
        print(
            f"FAIL: Archiv-Karten: {archiv_labels} (Art {archiv_set.kind}, Notiz {archiv_set.detection.note!r})",
            file=sys.stderr,
        )
        return 1
    archiv_card = window.cards[0]
    if archiv_card.target.id != "archive_extract" or not archiv_card.isEnabled():
        print(f"FAIL: Entpacken-Karte nicht nutzbar: {archiv_card.target.id}", file=sys.stderr)
        return 1
    archiv_note = archiv_set.detection.note if archiv_set.detection else ""
    screenshot_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "docs", "screenshots")
    os.makedirs(screenshot_dir, exist_ok=True)
    png = os.path.join(screenshot_dir, "archiv.png")
    window.grab().save(png)
    if not os.path.isfile(png):
        print(f"FAIL: Bildschirmfoto fehlt: {png}", file=sys.stderr)
        return 1
    print(f"ui archiv ok: Karte {archiv_labels}, Notiz {archiv_note!r}, Foto {png}")

    # ---- CD32: kein Auswahl-Dropdown ohne Alternative, keine Playlist-Zeile
    from retrosuite.core import sector as sector_mod

    cd32_dir = os.path.join(tmp, "cd32ui")
    os.makedirs(cd32_dir, exist_ok=True)
    with open(os.path.join(cd32_dir, "lesen.txt"), "w", encoding="utf-8") as handle:
        handle.write("Amiga CD32")
    cd32_iso = os.path.join(cd32_dir, "cd32ui.iso")
    subprocess.run(
        [registry.path("genisoimage"), "-quiet", "-o", cd32_iso, "-V", "CD32UI",
         "-sysid", "CDTV", cd32_dir],
        check=True,
        capture_output=True,
    )
    cd32_data = open(cd32_iso, "rb").read()
    cd32_frames = len(cd32_data) // 2048
    cd32_bin = os.path.join(cd32_dir, "cd32ui.bin")
    with open(cd32_bin, "wb") as handle:
        for lba in range(cd32_frames):
            handle.write(sector_mod.mode1(cd32_data[lba * 2048 : (lba + 1) * 2048], lba))
    cd32_cue = os.path.join(cd32_dir, "cd32ui.cue")
    with open(cd32_cue, "w", encoding="utf-8") as handle:
        handle.write('FILE "cd32ui.bin" BINARY\n  TRACK 01 MODE1/2352\n    INDEX 01 00:00:00\n')
    cd32_chd = os.path.join(cd32_dir, "cd32ui.chd")
    built = subprocess.run(
        [registry.path("chdman"), "createcd", "-i", cd32_cue, "-o", cd32_chd, "-f"],
        capture_output=True,
        text=True,
        env=tools.child_env(),
    )
    if built.returncode != 0 or not os.path.isfile(cd32_chd):
        print(f"FAIL: CD32-CHD nicht gebaut: {(built.stderr or '')[-200:]}", file=sys.stderr)
        return 1
    window.add_paths([cd32_chd])
    pump(app)
    cd32_chd_set = [item for item in window.sets.values() if item.primary == cd32_chd][-1]
    select_set(window, cd32_chd_set.uid)
    pump(app)
    cd32_extract = card_for(window, "chd_extract_cd")
    if cd32_chd_set.platform != "cd32" or cd32_extract is None:
        print(
            f"FAIL: CD32-CHD nicht erkannt: {cd32_chd_set.platform} "
            f"({[c.target.id for c in window.cards]})",
            file=sys.stderr,
        )
        return 1
    cd32_keys = list(cd32_extract.options())
    if "format" in cd32_keys or "playlist" in cd32_keys:
        print(f"FAIL: CD32 zeigt Ein-Wert-Auswahl/Playlist: {cd32_keys}", file=sys.stderr)
        return 1
    if cd32_extract.target.label_for("cd32") != "Konvertiere zu CUE + BIN":
        print(f"FAIL: CD32-Kartenname {cd32_extract.target.label_for('cd32')!r}", file=sys.stderr)
        return 1
    # PS1 behält beide Zeilen: Auswahl mit zwei Werten und die Playlist-Option
    window.add_paths([chd_file])
    pump(app)
    ps1_set = [item for item in window.sets.values() if item.primary == chd_file][-1]
    select_set(window, ps1_set.uid)
    pump(app)
    ps1_extract = card_for(window, "chd_extract_cd")
    if ps1_extract is not None and ps1_set.platform == "ps1":
        ps1_keys = list(ps1_extract.options())
        if "format" not in ps1_keys or "playlist" not in ps1_keys:
            print(f"FAIL: PS1-Karte ohne Format/Playlist: {ps1_keys}", file=sys.stderr)
            return 1
        if len(ps1_extract.option_choices("format")) != 2:
            print(f"FAIL: PS1-Auswahl {ps1_extract.option_choices('format')}", file=sys.stderr)
            return 1
    print(
        f"ui cd32 ok: Karte 'Konvertiere zu CUE + BIN' ohne Auswahl-Dropdown und ohne Playlist-Zeile "
        f"({cd32_keys}), PS1 behält beides"
    )

    # ---- Nintendo 64: drei Ordnungen und ZIP als Karten -----------------
    n64_rom = b"\x80\x37\x12\x40" + bytes(range(256)) * 64
    n64_path = os.path.join(tmp, "N64 Probe (Europe).z64")
    with open(n64_path, "wb") as handle:
        handle.write(n64_rom)
    window.add_paths([n64_path])
    pump(app)
    n64_set = [item for item in window.sets.values() if item.primary == n64_path][-1]
    select_set(window, n64_set.uid)
    pump(app)
    n64_labels = {card.target.id: card.radio.text() for card in window.cards}
    # Die eigene Ordnung (.z64) steht nicht in der Auswahl → Name nennt die beiden anderen
    erwartet = {
        "rom_convert": "Konvertiere zu .v64 / .n64",
        "rom_pack": "Packen",
    }
    for target_id, label in erwartet.items():
        if n64_labels.get(target_id) != label:
            print(
                f"FAIL: N64-Karte {target_id}: {n64_labels.get(target_id)!r} "
                f"(alle: {sorted(n64_labels)})",
                file=sys.stderr,
            )
            return 1
    convert_card = card_for(window, "rom_convert")
    if convert_card is None or convert_card.option_choices("format") != (
        ".v64 (16-Bit getauscht)",
        ".n64 (Little-Endian)",
    ):
        print(f"FAIL: N64-Auswahl ohne die eigene Ordnung: "
              f"{convert_card.option_choices('format') if convert_card else None}", file=sys.stderr)
        return 1
    pack_card = card_for(window, "rom_pack")
    if pack_card is None or pack_card.option_choices("format") != ("ZIP", "7z"):
        print(f"FAIL: Packen ohne Format-Dropdown: {pack_card.option_choices('format') if pack_card else None}",
              file=sys.stderr)
        return 1
    # Datei-Dialog: Titel und Filter (ohne echten Dialog, Aufruf wird abgefangen)
    from PySide6.QtWidgets import QFileDialog as _QFileDialog

    dialog_args: dict = {}
    original_dialog = _QFileDialog.getOpenFileNames

    def fake_dialog(parent, title, start, filters, *rest, **kwargs):
        dialog_args.update({"title": title, "filters": filters})
        return [], ""

    _QFileDialog.getOpenFileNames = staticmethod(fake_dialog)
    try:
        window.choose_files()
    finally:
        _QFileDialog.getOpenFileNames = original_dialog
    if dialog_args.get("title") != "Dateien öffnen":
        print(f"FAIL: Dialogtitel {dialog_args.get('title')!r}", file=sys.stderr)
        return 1
    filters = dialog_args.get("filters") or ""
    teile = filters.split(";;")
    if not teile or not teile[0].startswith("Images und ROMs"):
        print(f"FAIL: Vorauswahl im Dialog ist {teile[0] if teile else filters!r}", file=sys.stderr)
        return 1
    if ".z64" not in filters or "Alle Dateien (*)" not in filters:
        print(f"FAIL: Filter ohne ROMs: {filters!r}", file=sys.stderr)
        return 1
    if ".iso" not in filters:
        print(f"FAIL: Filter ohne Images: {filters!r}", file=sys.stderr)
        return 1
    if not any(teil.startswith("Images (") for teil in teile):
        print(f"FAIL: Filter 'Images' fehlt: {teile}", file=sys.stderr)
        return 1
    if not any(teil.startswith("ROMs (") for teil in teile):
        print(f"FAIL: Filter 'ROMs' fehlt: {teile}", file=sys.stderr)
        return 1
    print(f"ui dialog ok: Titel 'Dateien öffnen', Filter {[teil.split(' (')[0] for teil in teile]}")

    if n64_set.platform != "n64":
        print(f"FAIL: N64-Plattform: {n64_set.platform!r}", file=sys.stderr)
        return 1
    # Karten müssen über den beiden Aktionszeilen stehen
    karten_y = [card.y() for card in window.cards]
    if not karten_y or max(karten_y) >= window.checksum_row.y():
        print(
            f"FAIL: Karten liegen unter der Prüfsummen-Zeile: Karten {karten_y}, "
            f"Prüfsumme {window.checksum_row.y()}, DAT {window.dat_row.y()}",
            file=sys.stderr,
        )
        return 1
    if window.checksum_row.y() >= window.dat_row.y():
        print(
            f"FAIL: Aktionszeilen in falscher Reihenfolge: Prüfsumme {window.checksum_row.y()} "
            f"≥ DAT {window.dat_row.y()}",
            file=sys.stderr,
        )
        return 1
    print(
        f"ui n64 ok: Karten {sorted(n64_labels.values())} · Reihenfolge Karten "
        f"{min(karten_y)} < Prüfsumme {window.checksum_row.y()} < DAT {window.dat_row.y()}"
    )

    # Werkzeugdialog: jede Zeile ein Knopf, Installation nur wo der Installer etwas kennt
    dialog = ToolsDialog(window.registry, window)
    zeilen = dialog.table.rowCount()
    spalten = dialog.table.columnCount()
    if spalten != 5:
        print(f"FAIL: Werkzeugdialog hat {spalten} Spalten (erwartet 5: Werkzeug, Status, Quelle, Pfad, Aktion)", file=sys.stderr)
        return 1
    if zeilen != len(window.registry.tools):
        print(f"FAIL: Werkzeugdialog zeigt {zeilen} von {len(window.registry.tools)} Werkzeugen", file=sys.stderr)
        return 1
    ohne_weg, installierbar = [], []
    for row in range(zeilen):
        knopf = dialog.table.cellWidget(row, 4)
        if knopf is None:
            print(f"FAIL: Werkzeugzeile {row} ohne Knopf", file=sys.stderr)
            return 1
        werkzeug = window.registry.tools[list(window.registry.tools)[row]]
        if werkzeug.available and knopf.text() != "vorhanden":
            print(f"FAIL: vorhandenes Werkzeug zeigt {knopf.text()!r}", file=sys.stderr)
            return 1
        if not werkzeug.available:
            if werkzeug.spec.install_id:
                if not knopf.isEnabled() and window.registry.installer() is not None:
                    print(f"FAIL: {werkzeug.spec.id} nicht installierbar", file=sys.stderr)
                    return 1
                installierbar.append(werkzeug.spec.id)
            else:
                ohne_weg.append(werkzeug.spec.id)
    print(
        f"werkzeugdialog ok: {zeilen} Zeilen · installierbar {installierbar or '—'} · "
        f"nur Paketmanager {ohne_weg or '—'} · Installer {bool(window.registry.installer())}"
    )
    dialog.close()

    window.close()
    shutil.rmtree(tmp, ignore_errors=True)
    shutil.rmtree(CONFIG_DIR, ignore_errors=True)
    print("UI SMOKE TEST PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())