#!/usr/bin/env python3
"""Headless core test: detection, planning, runner, verification.

    .venv/bin/python tests/core_test.py
"""
from __future__ import annotations

import dataclasses
import hashlib
import json
import os
os.environ.setdefault("RETROSUITE_LANGUAGE", "de")  # Tests prüfen die deutschen Texte
import queue
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import retrosuite  # noqa: E402
from retrosuite.core import actions, detect, model, pipeline, ps3dec, ps3self, tools, verify  # noqa: E402
from retrosuite.core.runner import Runner  # noqa: E402

XGD1_PAD = 0x18300000


def run_jobs(registry, jobs, progress=None, stream=None):
    events: queue.Queue = queue.Queue()
    runner = retrosuite.core.runner.Runner(registry, jobs, events)
    runner.start()
    lines = []
    while runner.is_running() or not events.empty():
        try:
            kind, job, payload = events.get(timeout=0.05)
        except queue.Empty:
            continue
        if kind == "line":
            lines.append(payload)
        elif kind == "progress" and progress is not None:
            progress.append(payload)
        if stream is not None and kind in ("progress", "overall"):
            stream.append((kind, job.name if job else None, payload))
    return lines


# ---------------------------------------------------------------------------
# ROM-Umwandlungen: eine Tabelle statt eines Blocks je Plattform
#
# Jeder Fall nennt Fixture, Plattform, Ziel, Auswahl, erwartete Endung und den Namen
# in der Warteschlange. Der Ablauf (erkennen → planen → laufen → Endung/Name/Nutzdaten
# prüfen → zurückwandeln) steht genau einmal.
# ---------------------------------------------------------------------------


def order_bytes(daten: bytes, von: str, nach: str) -> bytes:
    """Byte-Reihenfolge eines ROMs umstellen (wie `actions.byte_order_convert`)."""
    if von == nach:
        return daten
    perm = actions.rom_permutation(von, nach)
    out = bytearray(len(daten) - len(daten) % 4)
    for i, take in enumerate(perm):
        out[i::4] = daten[take:len(out):4]
    return bytes(out) + daten[len(out):]


def rom_payload(pfad: str) -> bytes:
    """Nutzdaten ohne Kopf, ohne Verschachtelung, in kanonischer Byte-Ordnung.

    Damit lassen sich `.sfc`/`.smc`/`.smd`/`.z64`/`.v64`/`.j64`/`.jag` direkt vergleichen.
    """
    endung = os.path.splitext(pfad)[1].lower()
    daten = open(pfad, "rb").read()
    if endung in (".z64", ".v64", ".n64", ".j64", ".jag"):
        order = detect.n64_order(pfad) or detect.jaguar_order(pfad)
        kanonisch = "z64" if order in ("z64", "v64", "n64") else "j64"
        return order_bytes(daten, order, kanonisch) if order else daten
    if endung == ".smc" and len(daten) % 1024 == 512:
        return daten[512:]
    if endung == ".smd" and len(daten) % 16384 == 512:
        rest = daten[512:]
        teile = []
        for start in range(0, len(rest), 16384):
            block = rest[start:start + 16384]
            if len(block) % 2:
                teile.append(block)
                continue
            half = len(block) // 2
            roh = bytearray(len(block))
            roh[0::2] = block[:half]
            roh[1::2] = block[half:]
            teile.append(bytes(roh))
        return b"".join(teile)
    return daten


def _md_fixture() -> bytes:
    roh = bytearray(b"\x00" * (1024 * 1024))
    for i in range(0, len(roh), 7):
        roh[i] = (i * 31) & 0xFF
    # Kopfzeile zuletzt, sonst überschreibt das Füllmuster die "SEGA"-Kennung
    roh[0x100:0x110] = b"SEGA GENESIS    "
    return bytes(roh)


def _ax_fixture() -> bytes:
    roh = bytearray(b"\x00" * (1024 * 1024))
    for i in range(0, len(roh), 11):
        roh[i] = (i * 17) & 0xFF
    roh[0x100:0x110] = b"SEGA 32X       "
    return bytes(roh)


def _n64_fixture(order: str = "z64") -> bytes:
    logisch = b"\x80\x37\x12\x40" + bytes(range(256)) * 256  # 65 540 Bytes
    return order_bytes(logisch, "z64", order)


def _jag_fixture(order: str = "j64") -> bytes:
    kopf = b"\x00" * 0x1000 + b"ATARI JAGUAR" + b"\x00" * 0x1000
    roh = kopf + b"\x00" * (1024 * 1024 - len(kopf))
    return order_bytes(roh, "j64", order)


def _snes_fixture() -> bytes:
    return bytes(range(256)) * (4096 * 1024 // 256)  # 4 MB, ohne Kopierkopf


def _pruefe_smc_kopf(plan, daten, roh, satz):
    assert len(daten) == len(roh) + 512, f"sfc→smc Größe {len(daten)}"
    assert daten[:512] == b"\x00" * 512, "sfc→smc Kopierkopf nicht leer"


def _pruefe_smd_kopf(plan, daten, roh, satz):
    assert len(daten) == len(roh) + 512, f"md→smd Größe {len(daten)}"
    bloecke = len(roh) // 16384
    kopf = daten[:10]
    assert kopf == bytes([bloecke if bloecke <= 255 else 0, 0x03, 0, 0, 0, 0, 0, 0, 0xAA, 0xBB]), \
        f"SMD-Kopf {kopf.hex()}"
    # gerade Bytes stehen vorn, ungerade hinten
    assert daten[512:516] == bytes([roh[0], roh[2], roh[4], roh[6]]), "SMD-Verschachtelung"


def _pruefe_jaguar_paar(plan, daten, roh, satz):
    """Jaguar tauscht 16-Bit-Paare — die ersten vier Bytes müssen vertauscht sein."""
    assert daten[:4] == roh[1:2] + roh[0:1] + roh[3:4] + roh[2:3], "Jaguar-Paartausch falsch"
    assert daten[:0x2000] != roh[:0x2000], "Jaguar-Datei wurde nicht verändert"


def _pruefe_32x_bin(plan, daten, roh, satz):
    assert model.set_from_path(plan.output).platform == "sega32x", "32X-.bin verliert die Plattform"


def _fall(name, datei, daten, plattform, ziel, format, endung, label, **rest) -> dict:
    """Ein Tabellenfall in einer Zeile je Angabe — Vorgaben für alles Übrige."""
    fall = {
        "name": name,
        "datei": datei,
        "daten": daten,
        "plattform": plattform,
        "ziel": ziel,
        "format": format,
        "endung": endung,
        "label": label,
    }
    fall.update(rest)
    return fall


def rom_faelle() -> tuple[dict, ...]:
    """Die Fälle in Prüfreihenfolge; `daten` liefert den Fixture-Inhalt."""
    md = _md_fixture()
    return (
        _fall("snes→smc", "Probe (Europe).sfc", _snes_fixture, "snes", "snes_convert",
              ".smc (mit 512-Byte-Kopierkopf)", ".smc", "Konvertiere zu .smc / .snes",
              pruefe=_pruefe_smc_kopf, zurueck=".sfc (ohne Kopierkopf)",
              rueck_label="Konvertiere zu .sfc / .snes"),
        _fall("snes→snes", "Probe (Europe).sfc", _snes_fixture, "snes", "snes_convert",
              ".snes (ohne Kopierkopf)", ".snes", "Konvertiere zu .smc / .snes"),
        _fall("megadrive→smd", "Probe (Europe).md", _md_fixture, "genesis", "gen_convert",
              ".smd (Super Magic Drive, verschachtelt)", ".smd", "Konvertiere zu .gen / .bin / .smd",
              pruefe=_pruefe_smd_kopf, zurueck=".md (Rohabbild)",
              rueck_label="Konvertiere zu .md / .gen / .bin"),
        _fall("megadrive→gen", "Probe (Europe).md", _md_fixture, "genesis", "gen_convert",
              ".gen (Rohabbild, andere Endung)", ".gen", "Konvertiere zu .gen / .bin / .smd"),
        _fall("megadrive .bin", "Probe (Europe).bin", _md_fixture, "genesis", "gen_convert",
              ".md (Rohabbild)", ".md", "Konvertiere zu .md / .gen / .smd"),
        _fall("megadrive krumm", "Krumm (Europe).md", lambda: md + b"\xAB" * 4096, "genesis",
              "gen_convert", ".smd (Super Magic Drive, verschachtelt)", ".smd",
              "Konvertiere zu .gen / .bin / .smd", blockiert="16-KB-Blöcke"),
        _fall("n64 v64→z64", "Probe (Europe).v64", lambda: _n64_fixture("v64"), "n64",
              "rom_convert", ".z64 (Big-Endian, NoIntro)", ".z64",
              "Konvertiere zu .z64 / .n64", zurueck=".v64 (16-Bit getauscht)",
              rueck_label="Konvertiere zu .v64 / .n64"),
        _fall("jaguar j64→jag", "Probe (World).j64", _jag_fixture, "jaguar", "jag_convert",
              ".jag (16-Bit getauscht)", ".jag", "Konvertiere zu .jag",
              pruefe=_pruefe_jaguar_paar, zurueck=".j64 (Standard)",
              rueck_label="Konvertiere zu .j64"),
        _fall("sega32x→bin", "Probe (Japan, USA).32x", _ax_fixture, "sega32x", "gen_convert",
              ".bin (Rohabbild, andere Endung)", ".bin", "Konvertiere zu .bin / .smd",
              hinweis="32X", pruefe=_pruefe_32x_bin, zurueck=".32x (Rohabbild, 32X-Modul)",
              rueck_label="Konvertiere zu .32x / .smd"),
    )


def pruefe_rom_fall(fall: dict, tmp: str, registry) -> str:
    """Ein Tabellenfall — Erfolgszeile zurück, Abweichung als AssertionError."""
    ordner = os.path.join(tmp, "rom-" + fall["name"].replace("→", "-"))
    os.makedirs(ordner, exist_ok=True)
    quelle = os.path.join(ordner, fall["datei"])
    with open(quelle, "wb") as handle:
        handle.write(fall["daten"]())

    satz = model.set_from_path(quelle)
    assert satz.platform == fall["plattform"], f"{fall['name']}: Plattform {satz.platform!r}"
    if fall.get("hinweis"):
        assert fall["hinweis"] in (satz.detection.note or ""), f"{fall['name']}: Notiz {satz.detection.note!r}"
    karten = {t.id for t, _ok, _why in pipeline.targets_for(satz, registry)}
    assert fall["ziel"] in karten, f"{fall['name']}: Karte fehlt ({sorted(karten)})"

    roh = rom_payload(quelle)
    plan = pipeline.plan(
        satz,
        pipeline.get_target(fall["ziel"]),
        {"out_dir": ordner, "format": fall["format"]},
        registry,
    )
    pipeline.preflight(plan, registry)
    if fall.get("blockiert"):
        assert fall["blockiert"] in (plan.blocked or ""), f"{fall['name']}: nicht blockiert ({plan.blocked!r})"
        return f"{fall['name']} ok: abgelehnt — {plan.blocked}"
    assert not plan.blocked, f"{fall['name']}: blockiert — {plan.blocked}"
    assert plan.output.endswith(fall["endung"]), f"{fall['name']}: Ausgabe {plan.output!r}"

    job = model.Job(plan)
    run_jobs(registry, [job])
    assert job.status == "Fertig", f"{fall['name']}: {job.status} — {job.detail}"
    assert job.target_label == fall["label"], f"{fall['name']}: Warteschlange {job.target_label!r}"

    daten = open(plan.output, "rb").read()
    assert rom_payload(plan.output) == roh, f"{fall['name']}: Nutzdaten weichen ab"
    if fall.get("pruefe"):
        fall["pruefe"](plan, daten, roh, satz)
    # Ein gekipptes Byte muss die Prüfung fangen — gilt für jede Familie
    prüfer = next((step.verify for step in plan.steps if step.kind == "verify" and step.verify), "")
    assert prüfer, f"{fall['name']}: Plan ohne Prüfschritt"
    kopie = os.path.join(ordner, "gekippt" + os.path.splitext(plan.output)[1])
    with open(kopie, "wb") as handle:
        handle.write(daten)
    with open(kopie, "r+b") as handle:
        griff = min(0x1000, max(0, len(daten) - 1))
        handle.seek(griff)
        byte = handle.read(1)
        handle.seek(griff)
        handle.write(bytes([byte[0] ^ 0xFF]))
    geprueft, _detail = verify.VERIFIERS[prüfer](dataclasses.replace(plan, output=kopie), None)
    assert not geprueft, f"{fall['name']}: gekipptes Byte nicht erkannt ({prüfer})"

    if fall.get("zurueck"):
        rueck = pipeline.plan(
            model.set_from_path(plan.output),
            pipeline.get_target(fall["ziel"]),
            {"out_dir": os.path.join(ordner, "zurueck"), "format": fall["zurueck"]},
            registry,
        )
        pipeline.preflight(rueck, registry)
        assert not rueck.blocked, f"{fall['name']}: Rückweg blockiert — {rueck.blocked}"
        rueck_job = model.Job(rueck)
        run_jobs(registry, [rueck_job])
        assert rueck_job.status == "Fertig", f"{fall['name']}: Rückweg {rueck_job.status}"
        if fall.get("rueck_label"):
            assert rueck_job.target_label == fall["rueck_label"], \
                f"{fall['name']}: Rückweg-Warteschlange {rueck_job.target_label!r}"
        assert rom_payload(rueck.output) == roh, f"{fall['name']}: Rückweg nicht bytegleich"
    return f"{fall['name']} ok: {fall['format']} → {fall['endung']}, Warteschlange {job.target_label!r}"


def pruefe_kein_konsolenfenster() -> int:
    """Unter Windows müssen Kindprozesse ohne Konsolenfenster starten (GUI-App)."""
    from retrosuite import plat

    original = plat.IS_WINDOWS
    hatte_konstante = hasattr(plat.subprocess, "CREATE_NO_WINDOW")
    try:
        plat.subprocess.CREATE_NO_WINDOW = 0x08000000
        plat.IS_WINDOWS = True
        zusammen = plat.no_window_flags(0x00000200)          # CREATE_NEW_PROCESS_GROUP
        if zusammen != (0x00000200 | 0x08000000):
            print(f"FAIL: keine Fenster-Flags: {zusammen:#x}", file=sys.stderr)
            return 1
        if plat.no_window_flags() != 0x08000000:
            print("FAIL: ohne Vorgabe fehlt CREATE_NO_WINDOW", file=sys.stderr)
            return 1
        plat.IS_WINDOWS = False
        if plat.no_window_flags(0x00000200) != 0x00000200:
            print("FAIL: unter Linux dürfen die Flags unverändert bleiben", file=sys.stderr)
            return 1
    finally:
        plat.IS_WINDOWS = original
        if not hatte_konstante:
            del plat.subprocess.CREATE_NO_WINDOW
    print("fenster ok: CREATE_NO_WINDOW wird gesetzt, unter Linux bleibt alles unverändert")
    return 0


def main() -> int:
    # Gebündelte Bibliotheken (libzopfli für maxcso, libutf8proc für chdman) müssen auch
    # für direkte Aufrufe aus dem Test im Suchpfad liegen — genau wie bei der App
    # (``tools.child_env()``); ohne sie enden Werkzeuge mit Exit 127.
    bundled = os.path.join(tools.APP_DATA, "lib", "usr", "lib", "x86_64-linux-gnu")
    if os.path.isdir(bundled):
        existing = os.environ.get("LD_LIBRARY_PATH", "")
        os.environ["LD_LIBRARY_PATH"] = bundled + (":" + existing if existing else "")
    registry = tools.ToolRegistry()
    print("Werkzeuge:", registry.summary())
    if not registry.available("extract-xiso"):
        print("FAIL: extract-xiso fehlt", file=sys.stderr)
        return 1

    # ---- Ziel-Namen und Kartenreihenfolge -------------------------------
    if pipeline.get_target("wbfs_extract").label != "Konvertiere zu ISO":
        print(f"FAIL: Label WBFS-Ziel: {pipeline.get_target('wbfs_extract').label}", file=sys.stderr)
        return 1
    if pipeline.get_target("rvz_extract").label != "Konvertiere zu ISO":
        print(f"FAIL: Label RVZ-Ziel: {pipeline.get_target('rvz_extract').label}", file=sys.stderr)
        return 1
    # "Konvertiere zu …" ueberall, aber nie zweimal auf einer Karte
    for kind, platform in (("wbfs", None), ("rvz", None), ("wia", None), ("gcm", "wii"), ("chd", "ps1")):
        probe = model.MediaSet(name="x", kind=kind, platform=platform, files=[])
        if kind == "chd":
            probe.detection = detect.Detection("chd", layout="cd")
        labels = [target.label for target, _ok, _reason in pipeline.targets_for(probe, registry)]
        if len(labels) != len(set(labels)):
            print(f"FAIL: doppelte Kartenlabels bei {kind}: {labels}", file=sys.stderr)
            return 1
        for label in labels:
            if not (label.startswith("Konvertiere zu ") or label == "M3U-Playlist erzeugen"):
                print(f"FAIL: unerwartetes Label {label!r} bei {kind}", file=sys.stderr)
                return 1
    # Die Playlist-Option bleibt die letzte Zeile der Zielkarte; die Prüfsumme
    # ist ein eigener Knopf und gehört nicht zur Konvertierung.
    for target_id in ("chd_cd", "chd_dvd", "chd_extract_cd", "chd_extract_dvd"):
        keys = [option.key for option in pipeline.get_target(target_id).options]
        if keys and keys[-1] != "playlist":
            print(f"FAIL: Playlist-Option nicht zuletzt bei {target_id}: {keys}", file=sys.stderr)
            return 1
        if "hash" in keys:
            print(f"FAIL: Prüfsumme steckt noch in {target_id}: {keys}", file=sys.stderr)
            return 1
    print("ziele ok: einheitlich \"Konvertiere zu …\", keine Dopplung, Playlist zuletzt, keine Prüfsummen-Option")

    # ---- output cleaning (CRLF vs. CR progress) -------------------------
    from retrosuite.core.runner import clean_line

    checks = {
        "extracting /a (1 bytes) [100%]\r": "extracting /a (1 bytes) [100%]",
        "progress 10%\rprogress 90%\r": "progress 90%",
        "abc\b\bXY": "aXY",
        "adding /x (2 bytes) [OK]": "adding /x (2 bytes) [OK]",
    }
    for raw, expected in checks.items():
        if clean_line(raw) != expected:
            print(f"FAIL clean_line({raw!r}) = {clean_line(raw)!r}", file=sys.stderr)
            return 1
    print("clean_line ok: CRLF-Zeilen und CR-Fortschritt getrennt")

    tmp = tempfile.mkdtemp(prefix="retrosuite-core-")
    src = os.path.join(tmp, "Testspiel")
    os.makedirs(os.path.join(src, "media"))
    with open(os.path.join(src, "default.xbe"), "wb") as handle:
        handle.write(b"XBEH" + os.urandom(64))
    with open(os.path.join(src, "media", "intro.bik"), "wb") as handle:
        handle.write(os.urandom(200000))

    # ---- detection ------------------------------------------------------
    folder_set = model.set_from_path(src)
    if folder_set.kind != "folder" or not folder_set.files:
        print(f"FAIL: folder set {folder_set.kind} / {len(folder_set.files)}", file=sys.stderr)
        return 1

    # ---- create ---------------------------------------------------------
    create_target = pipeline.get_target("create")
    plan = pipeline.plan(folder_set, create_target, {}, registry)
    if plan.blocked:
        print(f"FAIL create plan: {plan.blocked}", file=sys.stderr)
        return 1
    job = model.Job(plan)
    create_progress: list[float] = []
    run_jobs(registry, [job], create_progress)
    if job.status != model.STATUS_DONE:
        print(f"FAIL create run: {job.status} {job.detail}", file=sys.stderr)
        return 1
    if not any(0.0 < value < 1.0 for value in create_progress):
        print(f"FAIL: no intermediate create progress: {create_progress}", file=sys.stderr)
        return 1
    iso = plan.output
    print(f"create ok: {os.path.basename(iso)}, {model.human_size(os.path.getsize(iso))}")

    iso_set = model.set_from_path(iso)
    if iso_set.kind != "xiso" or iso_set.platform != "xbox":
        print(f"FAIL: xiso detection {iso_set.kind}/{iso_set.platform}", file=sys.stderr)
        return 1
    print(f"detect ok: {iso_set.format_label}")

    targets = {target.id: (usable, reason) for target, usable, reason in pipeline.targets_for(iso_set, registry)}
    if not targets.get("extract", (False,))[0]:
        print(f"FAIL: extract target unavailable {targets}", file=sys.stderr)
        return 1
    if targets.get("chd_cd", (False,))[0]:
        print("FAIL: chd_cd must be unavailable", file=sys.stderr)
        return 1
    print(f"targets ok: {sorted(targets)}")

    # ---- XISO → ISO (bytegleich) ---------------------------------------
    if "list" in targets:
        print("FAIL: Karte 'Inhalt anzeigen' existiert noch", file=sys.stderr)
        return 1
    if not targets.get("xiso_iso", (False,))[0]:
        print(f"FAIL: XISO→ISO nicht verfügbar: {targets.get('xiso_iso')}", file=sys.stderr)
        return 1
    copy_plan = pipeline.plan(
        iso_set, pipeline.get_target("xiso_iso"), {"out_dir": os.path.join(tmp, "xiso-kopie")}, registry
    )
    if [step.label for step in copy_plan.steps] != ["Image kopieren", "Kopie prüfen"]:
        print(f"FAIL: XISO→ISO-Schritte {[s.label for s in copy_plan.steps]}", file=sys.stderr)
        return 1
    if not copy_plan.output.endswith(".iso"):
        print(f"FAIL: Zielname {copy_plan.output}", file=sys.stderr)
        return 1
    copy_job = model.Job(copy_plan)
    run_jobs(registry, [copy_job])
    if copy_job.status != model.STATUS_DONE or "bytegleich" not in copy_job.detail:
        print(f"FAIL xiso→iso: {copy_job.status} {copy_job.detail}", file=sys.stderr)
        return 1
    with open(iso, "rb") as original, open(copy_plan.output, "rb") as copied:
        if original.read() != copied.read():
            print("FAIL: XISO-Kopie nicht bytegleich", file=sys.stderr)
            return 1
    # Die Prüfung muss eine beschädigte Kopie erkennen
    with open(copy_plan.output, "r+b") as handle:
        handle.seek(4096)
        byte = handle.read(1)
        handle.seek(4096)
        handle.write(bytes([byte[0] ^ 0xFF]))
    ok, text = verify.verify_xiso_copy(copy_plan, None)
    if ok:
        print(f"FAIL: beschädigte Kopie nicht erkannt ({text})", file=sys.stderr)
        return 1
    print(f"xiso→iso ok: {copy_job.detail}; Schaden erkannt: {text}")

    # ---- extract --------------------------------------------------------
    extract_target = pipeline.get_target("extract")
    plan = pipeline.plan(iso_set, extract_target, {"out_dir": os.path.join(tmp, "aus")}, registry)
    job = model.Job(plan)
    extract_progress: list[float] = []
    run_jobs(registry, [job], extract_progress)
    if job.status != model.STATUS_DONE:
        print(f"FAIL extract: {job.status} {job.detail}", file=sys.stderr)
        return 1
    if not any(0.0 < value < 1.0 for value in extract_progress):
        print(f"FAIL: no intermediate extract progress: {extract_progress}", file=sys.stderr)
        return 1
    files, total = verify.count_tree(plan.output)
    print(f"extract ok: {files} Dateien, {model.human_size(total)}")

    # ---- two jobs: each bar runs for itself, overall spans the queue ----
    second_iso = os.path.join(tmp, "Spiel2.iso")
    shutil.copy2(iso, second_iso)
    plan_a = pipeline.plan(model.set_from_path(iso), extract_target, {"out_dir": os.path.join(tmp, "pa")}, registry)
    plan_b = pipeline.plan(model.set_from_path(second_iso), extract_target, {"out_dir": os.path.join(tmp, "pb")}, registry)
    jobs = [model.Job(plan_a), model.Job(plan_b)]
    stream: list[tuple[str, str | None, float]] = []
    run_jobs(registry, jobs, stream=stream)
    if any(job.status != model.STATUS_DONE for job in jobs):
        print(f"FAIL: two-job run {[job.status for job in jobs]}", file=sys.stderr)
        return 1
    current_overall = 0.0
    separation = None
    for kind, name, value in stream:
        if kind == "overall":
            current_overall = value
        elif value >= 0.9 and current_overall <= 0.6:
            separation = (name, value, current_overall)
    if separation is None:
        print(f"FAIL: job and overall progress are not separated: {stream[-6:]}", file=sys.stderr)
        return 1
    per_job: dict[str, list[float]] = {}
    for kind, name, value in stream:
        if kind == "progress" and name:
            per_job.setdefault(name, []).append(value)
    for job in jobs:
        values = per_job.get(job.name, [])
        if not values or values[-1] != 1.0:
            print(f"FAIL: job bar does not end at 100 %: {job.name} {values[-4:]}", file=sys.stderr)
            return 1
    if any(abs(value - 0.5) < 1e-6 for value in per_job.get(jobs[0].name, [])):
        print(f"FAIL: overall value leaked into the job bar: {per_job[jobs[0].name]}", file=sys.stderr)
        return 1
    print(
        f"progress ok: Auftrag {separation[1] * 100:.0f} % bei Gesamt {separation[2] * 100:.0f} % "
        f"(zwei Aufträge, getrennte Balken)"
    )

    # ---- rewrite a padded dump -----------------------------------------
    padded = os.path.join(tmp, "padded.iso")
    with open(padded, "wb") as out, open(iso, "rb") as handle:
        out.write(b"\x00" * XGD1_PAD)
        shutil.copyfileobj(handle, out)
    padded_set = model.set_from_path(padded)
    if padded_set.detection.layout != "xgd1":
        print(f"FAIL: layout {padded_set.detection}", file=sys.stderr)
        return 1
    rewrite_target = pipeline.get_target("rewrite")
    plan = pipeline.plan(padded_set, rewrite_target, {}, registry)
    job = model.Job(plan)
    before = os.path.getsize(padded)
    rewrite_progress: list[float] = []
    run_jobs(registry, [job], rewrite_progress)
    if job.status != model.STATUS_DONE:
        print(f"FAIL rewrite: {job.status} {job.detail}", file=sys.stderr)
        return 1
    intermediates = [value for value in rewrite_progress if 0.0 < value < 0.98]
    if len(intermediates) < 2:
        print(f"FAIL: no intermediate rewrite progress: {rewrite_progress}", file=sys.stderr)
        return 1
    if not rewrite_progress or rewrite_progress[-1] != 1.0:
        print(f"FAIL: rewrite progress does not end at 100 %: {rewrite_progress[-3:]}", file=sys.stderr)
        return 1
    after = os.path.getsize(padded)
    layout = detect.xiso_layout(padded)
    print(
        f"rewrite ok: {model.human_size(before)} -> {model.human_size(after)}, "
        f"optimiert={layout and layout['optimized']}, .old={os.path.isfile(padded + '.old')}"
    )
    if not layout or not layout["optimized"] or not os.path.isfile(padded + ".old"):
        print("FAIL: rewrite result incomplete", file=sys.stderr)
        return 1

    # ---- rewrite must skip an optimized image --------------------------
    plan = pipeline.plan(model.set_from_path(padded), rewrite_target, {}, registry)
    job = model.Job(plan)
    run_jobs(registry, [job])
    if job.status != model.STATUS_SKIPPED:
        print(f"FAIL: expected skipped, got {job.status} {job.detail}", file=sys.stderr)
        return 1
    print("rewrite skip ok: bereits optimiert")

    # ---- cue set grouping ----------------------------------------------
    cue_dir = os.path.join(tmp, "cd")
    os.makedirs(cue_dir)
    with open(os.path.join(cue_dir, "Game.bin"), "wb") as handle:
        handle.write(b"\x00" * 4096)
    with open(os.path.join(cue_dir, "Game.cue"), "w") as handle:
        handle.write('FILE "Game.bin" BINARY\n  TRACK 01 MODE2/2352\n    INDEX 01 00:00:00\n')
    cue_set = model.set_from_path(os.path.join(cue_dir, "Game.cue"))
    if cue_set.kind != "cue" or len(cue_set.files) != 2:
        print(f"FAIL: cue grouping {cue_set.kind} {[f.path for f in cue_set.files]}", file=sys.stderr)
        return 1
    print(f"cue ok: {cue_set.name}, {len(cue_set.files)} Dateien")

    # ---- CHD: CD erzeugen und zurück -------------------------------------
    cd_dir = os.path.join(tmp, "cdrom")
    os.makedirs(cd_dir)
    with open(os.path.join(cd_dir, "game.bin"), "wb") as handle:
        handle.write(os.urandom(2352 * 200))
    with open(os.path.join(cd_dir, "game.cue"), "w") as handle:
        handle.write('FILE "game.bin" BINARY\n  TRACK 01 MODE1/2352\n    INDEX 01 00:00:00\n')
    chd_cue_set = model.set_from_path(os.path.join(cd_dir, "game.cue"))
    chd_target = pipeline.get_target("chd_cd")
    chd_plan = pipeline.plan(chd_cue_set, chd_target, {"out_dir": tmp}, registry)
    chd_job = model.Job(chd_plan)
    chd_progress: list[float] = []
    run_jobs(registry, [chd_job], chd_progress)
    if chd_job.status != model.STATUS_DONE:
        print(f"FAIL chd create: {chd_job.status} {chd_job.detail}", file=sys.stderr)
        return 1
    header = detect.chd_header(chd_plan.output)
    if not header or header["type"] != "cd":
        print(f"FAIL: CHD type {header}", file=sys.stderr)
        return 1
    if not any(0.0 < value < 0.98 for value in chd_progress):
        print(f"FAIL: no intermediate CHD progress: {chd_progress}", file=sys.stderr)
        return 1
    print(f"chd cd ok: {model.human_size(os.path.getsize(chd_plan.output))} ({chd_job.detail})")

    chd_set = model.set_from_path(chd_plan.output)
    if chd_set.kind != "chd" or chd_set.detection.layout != "cd":
        print(f"FAIL: CHD detection {chd_set.detection}", file=sys.stderr)
        return 1
    chd_targets = {target.id for target, usable, _r in pipeline.targets_for(chd_set, registry) if usable}
    if "chd_extract_cd" not in chd_targets or "chd_extract_dvd" in chd_targets:
        print(f"FAIL: CHD targets {chd_targets}", file=sys.stderr)
        return 1

    extract_cd = pipeline.plan(
        chd_set, pipeline.get_target("chd_extract_cd"), {"out_dir": os.path.join(tmp, "cdout")}, registry
    )
    cd_back = model.Job(extract_cd)
    run_jobs(registry, [cd_back])
    if cd_back.status != model.STATUS_DONE:
        print(f"FAIL chd extract: {cd_back.status} {cd_back.detail}", file=sys.stderr)
        return 1
    backup_bin = os.path.join(tmp, "cdout", "game.bin")
    if not os.path.isfile(backup_bin):
        print(f"FAIL: extracted bin missing ({os.listdir(os.path.dirname(extract_cd.output))})", file=sys.stderr)
        return 1
    if open(backup_bin, "rb").read() != open(os.path.join(cd_dir, "game.bin"), "rb").read():
        print("FAIL: CD round trip differs", file=sys.stderr)
        return 1
    print(f"chd cd roundtrip ok: {cd_back.detail}")

    # Große Schreibblöcke: viele kleine Schreibzugriffe über FUSE waren der
    # Grund für die frühere Laufzeit (gemessen 31 s für eine 33-MB-Disc)
    class Counter:
        def __init__(self):
            self.writes = []
            self.data = bytearray()

        def write(self, block):
            self.writes.append(len(block))
            self.data.extend(block)

    counter = Counter()
    buffered = actions._Buffered(counter, size=1024 * 1024)
    for _ in range(3):
        buffered.write(b"x" * (700 * 1024))
    buffered.flush()
    if bytes(counter.data) != b"x" * (3 * 700 * 1024):
        print("FAIL: _Buffered verliert Daten", file=sys.stderr)
        return 1
    if len(counter.writes) > 4 or max(counter.writes) < 1024 * 1024:
        print(f"FAIL: _Buffered schreibt zu klein: {counter.writes}", file=sys.stderr)
        return 1
    print(f"schreibpuffer ok: {len(counter.writes)} Schreibzugriffe für 2,1 MB")

    # ---- CHD lesen ohne Entpacken: Sektoren + Plattform aus dem Inhalt ----
    from retrosuite.core import chdread

    print("chdread bereit: liest Sektoren direkt aus dem CHD (ohne Extraktion)")

    # ISO mit PlayStation-PVD bauen, als MODE1/2352-CUE verpacken, zu CHD wandeln
    pvd_src = os.path.join(tmp, "psxdata")
    os.makedirs(pvd_src, exist_ok=True)
    with open(os.path.join(pvd_src, "readme.txt"), "w") as handle:
        handle.write("playstation test\n")
    iso_plain = os.path.join(tmp, "psx.iso")
    subprocess.run(
        [registry.path("genisoimage"), "-quiet", "-o", iso_plain, "-V", "PSXTEST", "-iso-level", "3", pvd_src],
        check=True,
        capture_output=True,
    )
    iso_bytes = bytearray(open(iso_plain, "rb").read())
    pvd = 16 * 2048
    if iso_bytes[pvd + 1 : pvd + 6] != b"CD001":
        print("FAIL: Test-ISO ohne PVD", file=sys.stderr)
        return 1
    iso_bytes[pvd + 8 : pvd + 8 + 11] = b"PLAYSTATION"
    sync = b"\x00" + b"\xff" * 10 + b"\x00"
    wrapped = b"".join(
        sync + b"\x00\x02\x00" + b"\x01" + iso_bytes[i * 2048 : (i + 1) * 2048] + b"\x00" * 288
        for i in range(len(iso_bytes) // 2048)
    )
    psx_dir = os.path.join(tmp, "psx")
    os.makedirs(psx_dir, exist_ok=True)
    with open(os.path.join(psx_dir, "game.bin"), "wb") as handle:
        handle.write(wrapped)
    with open(os.path.join(psx_dir, "game.cue"), "w") as handle:
        handle.write('FILE "game.bin" BINARY\n  TRACK 01 MODE1/2352\n    INDEX 01 00:00:00\n')
    psx_set = model.set_from_path(os.path.join(psx_dir, "game.cue"))
    psx_plan = pipeline.plan(psx_set, pipeline.get_target("chd_cd"), {"out_dir": psx_dir}, registry)
    psx_job = model.Job(psx_plan)
    run_jobs(registry, [psx_job])
    if psx_job.status != model.STATUS_DONE:
        print(f"FAIL: PSX-CHD {psx_job.status} {psx_job.detail}", file=sys.stderr)
        return 1
    disc = chdread.probe(psx_plan.output)
    if not disc or disc.get("system_id") != "PLAYSTATION":
        print(f"FAIL: PVD nicht gelesen: {disc}", file=sys.stderr)
        return 1
    head_sectors = chdread.read_sectors(psx_plan.output, 20)
    if b"PLAYSTATION" not in head_sectors or b"CD001" not in head_sectors:
        print("FAIL: Sektoren direkt aus dem CHD unvollständig", file=sys.stderr)
        return 1
    detected = model.set_from_path(psx_plan.output)
    if detected.platform != "ps1":
        print(f"FAIL: Plattform aus Inhalt: {detected.platform}", file=sys.stderr)
        return 1
    print(f"chd plattform ok: {disc['system_id']} → {detected.platform_label}")

    # ---- CHD zu ISO (CD-Container) --------------------------------------
    iso_target = pipeline.get_target("chd_extract_cd")
    if iso_target is None:
        print("FAIL: Ziel chd_extract_cd fehlt", file=sys.stderr)
        return 1
    iso_plan = pipeline.plan(
        model.set_from_path(psx_plan.output),
        iso_target,
        {"out_dir": os.path.join(tmp, "isoout"), "format": "ISO"},
        registry,
    )
    iso_job = model.Job(iso_plan)
    run_jobs(registry, [iso_job])
    if iso_job.status != model.STATUS_DONE:
        print(f"FAIL: CHD→ISO {iso_job.status} {iso_job.detail}", file=sys.stderr)
        return 1
    rebuilt = open(iso_plan.output, "rb").read()
    if rebuilt != bytes(iso_bytes):
        print(f"FAIL: ISO weicht ab ({len(rebuilt)} statt {len(iso_bytes)} Bytes)", file=sys.stderr)
        return 1
    detail = detect.sniff_file(iso_plan.output)
    if detail.kind != "iso9660":
        print(f"FAIL: ISO-Erkennung {detail.kind}", file=sys.stderr)
        return 1
    print(f"chd iso ok: {iso_job.detail}")

    # ---- CUE/BIN-Sets: Plattform direkt aus dem Datentrack ----------------
    cue_psx = model.set_from_path(os.path.join(psx_dir, "game.cue"))
    if cue_psx.platform != "ps1":
        print(f"FAIL: CUE-Plattform PS1: {cue_psx.platform} ({cue_psx.detection.note})", file=sys.stderr)
        return 1
    print(f"cue plattform ok: {cue_psx.platform_label} ({cue_psx.detection.note[:40]})")

    sat_dir = os.path.join(tmp, "satcue")
    os.makedirs(sat_dir, exist_ok=True)
    sat_bin = bytearray(open(os.path.join(psx_dir, "game.bin"), "rb").read())
    sat_bin[0:15] = b"SEGA SEGASATURN"
    with open(os.path.join(sat_dir, "game.bin"), "wb") as handle:
        handle.write(sat_bin)
    with open(os.path.join(sat_dir, "game.cue"), "w") as handle:
        handle.write('FILE "game.bin" BINARY\n  TRACK 01 MODE1/2352\n    INDEX 01 00:00:00\n')
    cue_sat = model.set_from_path(os.path.join(sat_dir, "game.cue"))
    if cue_sat.platform != "saturn":
        print(f"FAIL: CUE-Plattform Saturn: {cue_sat.platform} ({cue_sat.detection.note})", file=sys.stderr)
        return 1
    print(f"cue plattform ok: {cue_sat.platform_label} ({cue_sat.detection.note[:40]})")

    # ---- Kompression: Codec landet im chdman-Aufruf ----------------------
    codec_plan = pipeline.plan(model.set_from_path(os.path.join(psx_dir, "game.cue")), pipeline.get_target("chd_cd"),
                               {"out_dir": tmp, "compression": "LZMA (cdlz, kleinste)"}, registry)
    if "-c" not in codec_plan.steps[0].argv or "cdlz" not in codec_plan.steps[0].argv:
        print(f"FAIL: Codec nicht im Aufruf: {codec_plan.steps[0].argv}", file=sys.stderr)
        return 1
    print("kompression ok: cdlz im Aufruf")

    # ---- Playlist aus mehreren Sets -------------------------------------
    multi_dir = os.path.join(tmp, "multi")
    os.makedirs(multi_dir, exist_ok=True)
    sets = []
    for index in (1, 2):
        shutil.copy2(os.path.join(psx_dir, "game.bin"), os.path.join(multi_dir, f"Spiel (Disc {index}).bin"))
        with open(os.path.join(multi_dir, f"Spiel (Disc {index}).cue"), "w") as handle:
            handle.write(f'FILE "Spiel (Disc {index}).bin" BINARY\n  TRACK 01 MODE1/2352\n    INDEX 01 00:00:00\n')
        sets.append(model.set_from_path(os.path.join(multi_dir, f"Spiel (Disc {index}).cue")))
    play_plan = pipeline.plan_playlist(list(reversed(sets)), pipeline.get_target("m3u"), {"out_dir": multi_dir}, registry)
    play_job = model.Job(play_plan)
    play_queue = queue.Queue()
    runner = Runner(registry, [play_job], play_queue)
    runner.start()
    while runner.is_running() or not play_queue.empty():
        try:
            play_queue.get(timeout=0.2)
        except queue.Empty:
            pass
    lines = [line for line in open(play_plan.output).read().splitlines() if line]
    if lines != ["Spiel (Disc 2).cue", "Spiel (Disc 1).cue"]:
        print(f"FAIL: Playlist-Inhalt {lines}", file=sys.stderr)
        return 1
    print(f"playlist ok: {', '.join(lines)}")

    # ---- automatische Playlist beim CHD-Erzeugen -------------------------
    auto_jobs = []
    for index in (1, 2):
        auto_plan = pipeline.plan(sets[index - 1], pipeline.get_target("chd_cd"), {"out_dir": multi_dir, "playlist": True}, registry)
        auto_jobs.append(model.Job(auto_plan))
    auto_queue = queue.Queue()
    auto_runner = Runner(registry, auto_jobs, auto_queue)
    auto_runner.start()
    while auto_runner.is_running() or not auto_queue.empty():
        try:
            auto_queue.get(timeout=0.2)
        except queue.Empty:
            pass
    auto_m3u = os.path.join(multi_dir, "Spiel.m3u")
    auto_lines = [line for line in open(auto_m3u).read().splitlines() if line] if os.path.exists(auto_m3u) else []
    if auto_lines != ["Spiel (Disc 1).chd", "Spiel (Disc 2).chd"]:
        print(f"FAIL: automatische Playlist {auto_lines}", file=sys.stderr)
        return 1
    print(f"auto-playlist ok: {', '.join(auto_lines)}")

    # ---- Playlist-Option auch beim Entpacken -----------------------------
    for target_id in ("chd_extract_cd", "chd_extract_dvd"):
        keys = [option.key for option in pipeline.get_target(target_id).options]
        if "playlist" not in keys:
            print(f"FAIL: {target_id} ohne Playlist-Option: {keys}", file=sys.stderr)
            return 1
    extract_plan = pipeline.plan(model.set_from_path(auto_jobs[0].plan.output), pipeline.get_target("chd_extract_cd"),
                                 {"out_dir": os.path.join(multi_dir, "ex"), "playlist": True}, registry)
    if [step.func for step in extract_plan.steps][-1] != "write_playlist":
        print(f"FAIL: Playlist-Schritt fehlt beim Entpacken: {[step.label for step in extract_plan.steps]}", file=sys.stderr)
        return 1
    print("extract-playlist ok: Schritt vorhanden")

    # ---- Fortschritt: eine grosse Datei darf den Balken nicht hochreissen ---
    big_dir = os.path.join(tmp, "bigset")
    os.makedirs(big_dir, exist_ok=True)
    with open(os.path.join(big_dir, "big.bin"), "wb") as handle:
        handle.write(os.urandom(48 * 1024 * 1024))
    for index in range(12):
        with open(os.path.join(big_dir, f"small{index}.txt"), "w") as handle:
            handle.write("x")
    subprocess.run(
        [registry.path("extract-xiso"), "-c", "bigset"],
        cwd=tmp,
        check=True,
        capture_output=True,
    )
    big_iso = os.path.join(tmp, "bigset.iso")
    if not os.path.isfile(big_iso):
        print("FAIL: Test-ISO für Fortschritt fehlt", file=sys.stderr)
        return 1
    big_plan = pipeline.plan(
        model.set_from_path(big_iso), pipeline.get_target("extract"), {"out_dir": os.path.join(tmp, "bigout")}, registry
    )
    big_progress: list[float] = []
    big_job = model.Job(big_plan)
    run_jobs(registry, [big_job], big_progress)
    if big_job.status != model.STATUS_DONE:
        print(f"FAIL: grosses Entpacken {big_job.status} {big_job.detail}", file=sys.stderr)
        return 1
    steps = [b - a for a, b in zip([0.0] + big_progress, big_progress)]
    if steps and max(steps) > 0.3:
        print(
            f"FAIL: Fortschritt springt um {max(steps) * 100:.0f} % "
            f"(erwartet {big_plan.expected_files} Dateien, Verlauf {big_progress[:6]})",
            file=sys.stderr,
        )
        return 1
    print(
        f"fortschritt ok: {big_plan.expected_files} Dateien, groesster Sprung "
        f"{max(steps) * 100 if steps else 0:.0f} %, Ende {big_progress[-1] * 100:.0f} %"
    )

    # ---- PS1/PS2/PS3 aus dem Inhalt, ohne Ordnernamen --------------------
    def boot_iso(tag: str, content: str, extra: str | None = None) -> str:
        folder = os.path.join(tmp, f"boot_{tag}")
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, "SYSTEM.CNF"), "w") as handle:
            handle.write(content)
        if extra:
            with open(os.path.join(folder, extra), "w") as handle:
                handle.write("x")
        iso = os.path.join(tmp, f"boot_{tag}.iso")
        subprocess.run(
            [registry.path("genisoimage"), "-quiet", "-o", iso, "-V", tag.upper(), "-iso-level", "3", folder],
            check=True,
            capture_output=True,
        )
        return iso

    expectations = (
        ("ps2", "BOOT2 = cdrom0:\\SLES_527.82;1\nVER = 1.03\n", None, "ps2"),
        ("ps1", "BOOT = cdrom:\\SLES_008.76;1\nVER = 1.01\n", None, "ps1"),
        ("ps3", "dummy\n", "PS3_DISC.SFB", "ps3"),
    )
    for tag, content, extra, expected in expectations:
        path = boot_iso(tag, content, extra)
        detected_boot = model.set_from_path(path)
        if detected_boot.platform != expected:
            print(f"FAIL: {tag} → {detected_boot.platform} ({detected_boot.detection.note})", file=sys.stderr)
            return 1
        print(f"bootzeile ok: {tag} → {detected_boot.platform_label} ({detected_boot.detection.note[:50]})")

    ps3_set = model.set_from_path(os.path.join(tmp, "boot_ps3.iso"))
    ps3_targets = [t.id for t, usable, _reason in pipeline.targets_for(ps3_set, registry) if usable]
    if "chd_dvd" in ps3_targets:
        print(f"FAIL: PS3-ISO bietet CHD an ({ps3_targets})", file=sys.stderr)
        return 1
    print(f"ps3 ziele ok: {ps3_targets}")

    # ---- CHD: DVD erzeugen und zurück ------------------------------------
    dvd_src = os.path.join(tmp, "dvddata")
    os.makedirs(dvd_src, exist_ok=True)
    with open(os.path.join(dvd_src, "readme.txt"), "w") as handle:
        handle.write("hello chd\n")
    with open(os.path.join(dvd_src, "blob.bin"), "wb") as handle:
        handle.write(os.urandom(200000))
    iso_path = os.path.join(tmp, "movie.iso")
    subprocess.run(
        [registry.path("genisoimage"), "-quiet", "-o", iso_path, "-V", "TESTDVD", "-iso-level", "3", dvd_src],
        check=True,
        capture_output=True,
    )
    iso_set = model.set_from_path(iso_path)
    dvd_plan = pipeline.plan(iso_set, pipeline.get_target("chd_dvd"), {}, registry)
    dvd_job = model.Job(dvd_plan)
    run_jobs(registry, [dvd_job])
    if dvd_job.status != model.STATUS_DONE:
        print(f"FAIL chd dvd: {dvd_job.status} {dvd_job.detail}", file=sys.stderr)
        return 1
    dvd_header = detect.chd_header(dvd_plan.output)
    if not dvd_header or dvd_header["type"] != "dvd":
        print(f"FAIL: DVD type {dvd_header}", file=sys.stderr)
        return 1
    dvd_set = model.set_from_path(dvd_plan.output)
    if dvd_set.detection.note is None:
        print("FAIL: DVD-CHD liefert keine Notiz", file=sys.stderr)
        return 1
    iso_back = pipeline.plan(
        model.set_from_path(dvd_plan.output),
        pipeline.get_target("chd_extract_dvd"),
        {"out_dir": os.path.join(tmp, "dvdout")},
        registry,
    )
    back_job = model.Job(iso_back)
    run_jobs(registry, [back_job])
    if back_job.status != model.STATUS_DONE:
        print(f"FAIL dvd extract: {back_job.status} {back_job.detail}", file=sys.stderr)
        return 1
    if os.path.getsize(iso_back.output) != os.path.getsize(iso_path):
        print("FAIL: DVD round trip size differs", file=sys.stderr)
        return 1
    print(f"chd dvd roundtrip ok: {back_job.detail}")

    # ---- PS1-ISO → CHD (CD) statt DVD-Container -------------------------
    # chdman createcd nimmt eine ISO direkt (TRACK 01 MODE1/2048); ein
    # DVD-Container wäre für eine CD-Konsole falsch.
    for platform, expect_cd, expect_dvd in (
        ("ps1", True, False),
        ("ps2", False, True),  # PS2 nur DVD-Container (so gewünscht)
        ("psp", False, False),  # PPSSPP liest nur ISO/CSO/ZSO
        ("xbox", False, False),  # Xbox-Images sind XDVDFS, kein CHD
    ):
        probe = model.MediaSet(
            name="probe",
            kind="iso9660",
            platform=platform,
            files=[model.FileRef("/x/Spiel.iso", 1000)],
        )
        ids = {t.id for t, _ok, _r in pipeline.targets_for(probe, registry)}
        if ("chd_cd_iso" in ids) != expect_cd or ("chd_dvd" in ids) != expect_dvd:
            print(f"FAIL: CHD-Karten für {platform}: {sorted(ids)}", file=sys.stderr)
            return 1
    print("chd cd iso ziele ok: ps1 nur CD, ps2 nur DVD, psp und xbox gar kein CHD")

    # ---- PBP nur für PS1, Wii/GC-Container nur für Wii/GC ----------------
    def ids_for(kind, platform, layout=None, files=None):
        probe = model.MediaSet(
            name="probe",
            kind=kind,
            platform=platform,
            files=[model.FileRef(path, 1) for path in (files or ["/x/Spiel.bin"])],
            detection=detect.Detection(kind=kind, layout=layout, platform=platform),
        )
        return {target.id for target, _ok, _r in pipeline.targets_for(probe, registry)}

    if "pbp" in ids_for("cue", "saturn", "cd", ["/x/g.cue"]):
        print("FAIL: PBP wird für Saturn angeboten", file=sys.stderr)
        return 1
    if "pbp" not in ids_for("cue", "ps1", "cd", ["/x/g.cue"]):
        print("FAIL: PBP fehlt für PS1-CUE", file=sys.stderr)
        return 1
    if "pbp_from_chd" in ids_for("chd", "ps2", "cd", ["/x/g.chd"]):
        print("FAIL: PBP wird für PS2-CHD angeboten", file=sys.stderr)
        return 1
    for platform, expected in (("saturn", False), ("ps1", True), ("ps2", False)):
        has_pbp = "pbp_from_chd" in ids_for("chd", platform, "cd", ["/x/g.chd"])
        if has_pbp != expected:
            print(f"FAIL: PBP-from-CHD für {platform}: {has_pbp}", file=sys.stderr)
            return 1
    ps2_iso = ids_for("iso9660", "ps2", None, ["/x/g.iso"])
    if "chd_cd_iso" in ps2_iso or "chd_dvd" not in ps2_iso:
        print(f"FAIL: PS2-ISO-Karten {sorted(ps2_iso)}", file=sys.stderr)
        return 1
    wii_m3u = model.MediaSet(
        name="wii-satz",
        kind="m3u",
        platform="wii",
        files=[model.FileRef("/x/s.m3u", 1), model.FileRef("/x/a.iso", 1), model.FileRef("/x/b.iso", 1)],
        detection=detect.Detection(kind="m3u", platform="wii"),
    )
    wii_ids = {t.id for t, _ok, _r in pipeline.targets_for(wii_m3u, registry)}
    if {"chd_dvd", "cso"} & wii_ids:
        print(f"FAIL: Wii-Satz bietet CHD/CSO an: {sorted(wii_ids)}", file=sys.stderr)
        return 1
    if not {"rvz", "wbfs", "wia"} <= wii_ids:
        print(f"FAIL: Wii-Satz ohne Wii-Ziele: {sorted(wii_ids)}", file=sys.stderr)
        return 1
    ps2_m3u = model.MediaSet(
        name="ps2-satz",
        kind="m3u",
        platform="ps2",
        files=[model.FileRef("/x/s.m3u", 1), model.FileRef("/x/a.iso", 1), model.FileRef("/x/b.iso", 1)],
        detection=detect.Detection(kind="m3u", platform="ps2"),
    )
    ps2_ids = {t.id for t, _ok, _r in pipeline.targets_for(ps2_m3u, registry)}
    if {"rvz", "wbfs", "wia"} & ps2_ids:
        print(f"FAIL: PS2-Satz bietet Wii-Ziele an: {sorted(ps2_ids)}", file=sys.stderr)
        return 1
    for target_id in ("chd_dvd", "cso", "iso_folder"):
        split = pipeline.plans_for(
            ps2_m3u, pipeline.get_target(target_id), {"out_dir": os.path.join(tmp, "ps2-" + target_id)}, registry
        )
        if len(split) != 2:
            print(f"FAIL: PS2-Satz {target_id} nicht zerlegt: {len(split)}", file=sys.stderr)
            return 1
    print(
        f"plattformfilter ok: PBP nur PS1, Wii-Ziele nur Wii/GC, PS2-Satz je Disc "
        f"({sorted(ps2_ids)})"
    )

    # ---- PS3: Ordner <-> ISO mit ps3iso-utils ----------------------------
    if registry.path("makeps3iso") and registry.path("extractps3iso"):

        def write_sfo(path: str) -> None:
            pairs = [
                ("APP_VER", "01.00"),
                ("CATEGORY", "DG"),
                ("PARENTAL_LEVEL", 1),
                ("TITLE", "Testspiel"),
                ("TITLE_ID", "BLES00000"),
            ]
            entries, key_data, data = [], b"", b""
            for key, value in pairs:
                key_off = len(key_data)
                key_data += key.encode() + b"\0"
                if isinstance(value, int):
                    fmt, raw, maximum = 0x0404, struct.pack("<I", value), 4
                else:
                    fmt = 0x0204
                    raw = value.encode() + b"\0"
                    maximum = 128 if key == "TITLE" else len(raw) + 1
                    raw += b"\0" * (maximum - len(raw))
                entries.append((key_off, fmt, len(raw), maximum, len(data)))
                data += raw
            head = 20 + 16 * len(entries)
            blob = (
                b"\0PSF"
                + struct.pack("<III", 0x00000101, head, head + len(key_data))
                + struct.pack("<I", len(entries))
            )
            for entry in entries:
                blob += struct.pack("<HHIII", *entry)
            with open(path, "wb") as handle:
                handle.write(blob + key_data + data)

        ps3_src = os.path.join(tmp, "ps3src", "Testspiel")
        os.makedirs(os.path.join(ps3_src, "PS3_GAME", "USRDIR"))
        write_sfo(os.path.join(ps3_src, "PS3_GAME", "PARAM.SFO"))
        with open(os.path.join(ps3_src, "PS3_DISC.SFB"), "wb") as handle:
            handle.write(b"PS3VOLUME" + b"\0" * 64)
        payload = bytes(range(256)) * 4000
        with open(os.path.join(ps3_src, "PS3_GAME", "USRDIR", "daten.bin"), "wb") as handle:
            handle.write(payload)
        ps3_plan = pipeline.plan(
            model.set_from_path(ps3_src),
            pipeline.get_target("ps3_folder_iso"),
            {"out_dir": os.path.join(tmp, "ps3out")},
            registry,
        )
        pipeline.preflight(ps3_plan, registry)
        if ps3_plan.blocked:
            print(f"FAIL: ps3 ordner->iso blockiert: {ps3_plan.blocked}", file=sys.stderr)
            return 1
        ps3_job = model.Job(ps3_plan)
        run_jobs(registry, [ps3_job])
        if ps3_job.status != "Fertig":
            print(f"FAIL: ps3 ordner->iso: {ps3_job.status} {ps3_job.detail}", file=sys.stderr)
            return 1
        print(f"ps3 ordner->iso ok: {os.path.getsize(ps3_plan.output)} Bytes, {ps3_job.detail[:60]}")
        back = pipeline.plan(
            model.set_from_path(ps3_plan.output),
            pipeline.get_target("ps3_iso_folder"),
            {"out_dir": os.path.join(tmp, "ps3ex")},
            registry,
        )
        pipeline.preflight(back, registry)
        back_job = model.Job(back)
        run_jobs(registry, [back_job])
        if back_job.status != "Fertig":
            print(f"FAIL: ps3 iso->ordner: {back_job.status} {back_job.detail}", file=sys.stderr)
            return 1
        out_payload = open(os.path.join(back.output, "PS3_GAME", "USRDIR", "daten.bin"), "rb").read()
        if out_payload != payload:
            print("FAIL: ps3 daten.bin nicht bytegleich", file=sys.stderr)
            return 1
        shutil.rmtree(back.output, ignore_errors=True)
        print(f"ps3 iso->ordner ok: {back_job.detail[:60]}, daten.bin bytegleich")

        # Teile zerlegen: nur mit RETROSUITE_BIG_TESTS=1 (schreibt über 8 GB)
        if os.environ.get("RETROSUITE_BIG_TESTS"):
            big = os.path.join(tmp, "ps3big", "Gross [BLES09999].iso")
            os.makedirs(os.path.dirname(big), exist_ok=True)
            with open(big, "wb") as handle:
                handle.truncate(4_400 * 1024 * 1024)
            split_plan = pipeline.plan(
                model.set_from_path(big),
                pipeline.get_target("ps3_split"),
                {"out_dir": os.path.join(tmp, "ps3parts")},
                registry,
            )
            pipeline.preflight(split_plan, registry)
            split_job = model.Job(split_plan)
            run_jobs(registry, [split_job])
            if split_job.status != "Fertig":
                print(f"FAIL: ps3 split: {split_job.status} {split_job.detail}", file=sys.stderr)
                return 1
            print(f"ps3 teile ok: {split_job.detail}")

    # ---- Xbox / Xbox 360: Ordner -> XDVDFS-ISO ---------------------------
    if registry.path("extract-xiso"):
        xbox_src = os.path.join(tmp, "xboxsrc", "Testspiel")
        os.makedirs(os.path.join(xbox_src, "media"))
        with open(os.path.join(xbox_src, "default.xbe"), "wb") as handle:
            handle.write(b"XBEH" + bytes(0x1000 - 4))
        payload_x = bytes(range(256)) * 3000
        with open(os.path.join(xbox_src, "media", "daten.bin"), "wb") as handle:
            handle.write(payload_x)
        folder_ids = ids_for("folder", "xbox", None, [xbox_src])
        if "iso_build" in folder_ids:
            print(f"FAIL: xorriso-ISO wird für Xbox-Ordner angeboten: {sorted(folder_ids)}", file=sys.stderr)
            return 1
        if "create" not in folder_ids:
            print(f"FAIL: Xbox-Ordner ohne XISO-Ziel: {sorted(folder_ids)}", file=sys.stderr)
            return 1
        xbox_plan = pipeline.plan(
            model.set_from_path(xbox_src),
            pipeline.get_target("create"),
            {"out_dir": os.path.join(tmp, "xboxout")},
            registry,
        )
        pipeline.preflight(xbox_plan, registry)
        xbox_job = model.Job(xbox_plan)
        run_jobs(registry, [xbox_job])
        if xbox_job.status != "Fertig":
            print(f"FAIL: xbox ordner->iso: {xbox_job.status} {xbox_job.detail}", file=sys.stderr)
            return 1
        xbox_detect = detect.sniff_file(xbox_plan.output)
        if xbox_detect.kind != "xiso" or xbox_detect.platform != "xbox":
            print(f"FAIL: Xbox-ISO falsch erkannt: {xbox_detect.kind}/{xbox_detect.platform}", file=sys.stderr)
            return 1
        back_plan = pipeline.plan(
            model.set_from_path(xbox_plan.output),
            pipeline.get_target("extract"),
            {"out_dir": os.path.join(tmp, "xboxex")},
            registry,
        )
        pipeline.preflight(back_plan, registry)
        back_job = model.Job(back_plan)
        run_jobs(registry, [back_job])
        if back_job.status != "Fertig":
            print(f"FAIL: xbox iso->ordner: {back_job.status} {back_job.detail}", file=sys.stderr)
            return 1
        if open(os.path.join(back_plan.output, "media", "daten.bin"), "rb").read() != payload_x:
            print("FAIL: Xbox daten.bin nicht bytegleich", file=sys.stderr)
            return 1
        print(f"xbox ordner->iso ok: {os.path.getsize(xbox_plan.output)} Bytes XDVDFS, Rueckweg bytegleich")
        shutil.rmtree(back_plan.output, ignore_errors=True)

        # Xbox 360: Verkleinern erlaubt, aber ohne XBE-Media-Patch
        rewrite_plan = pipeline.plan(
            model.MediaSet(
                name="360.iso",
                kind="xiso",
                platform="xbox360",
                files=[model.FileRef("/x/360.iso", 1)],
                detection=detect.Detection(kind="xiso", platform="xbox360", layout="xgd3"),
            ),
            pipeline.get_target("rewrite"),
            {"disable_media_patch": True},
            registry,
        )
        if "-m" in rewrite_plan.steps[0].argv:
            print("FAIL: Xbox 360 bekommt den XBE-Media-Patch-Schalter", file=sys.stderr)
            return 1
        if not any("Sicherheitssektoren" in note for note in rewrite_plan.notes):
            print(f"FAIL: Xbox 360 ohne Hinweis auf die Sicherheitssektoren: {rewrite_plan.notes}", file=sys.stderr)
            return 1
        print("xbox360 verkleinern ok: kein -m, Hinweis auf die Sicherheitssektoren")

    else:
        print("xbox ordner->iso übersprungen: extract-xiso fehlt")

    # ---- GameCube / Wii: Plattformfilter und neue Ketten ----------------
    gc_iso_ids = ids_for("gcm", "gamecube", None, ["/x/g.iso"])
    if {"wbfs", "wia"} & gc_iso_ids:
        print(f"FAIL: GameCube bietet WBFS/WIA an: {sorted(gc_iso_ids)}", file=sys.stderr)
        return 1
    if "rvz" not in gc_iso_ids:
        print(f"FAIL: GameCube ohne RVZ: {sorted(gc_iso_ids)}", file=sys.stderr)
        return 1
    wii_iso_ids = ids_for("gcm", "wii", None, ["/x/g.iso"])
    if not {"rvz", "wbfs", "wia"} <= wii_iso_ids:
        print(f"FAIL: Wii ohne RVZ/WBFS/WIA: {sorted(wii_iso_ids)}", file=sys.stderr)
        return 1
    for platform in ("gamecube", "wii"):
        if "iso_build" in ids_for("folder", platform, None, ["/x/ordner"]):
            print(f"FAIL: xorriso-ISO für {platform}-Ordner", file=sys.stderr)
            return 1
    chain_expect = {
        ("wia", "wii"): {"rvz_from_wia", "wia_extract"},
        ("wbfs", "wii"): {"rvz_from_wbfs", "wia_from_wbfs"},
        ("rvz", "wii"): {"wbfs_from_rvz", "wia_from_rvz"},
        ("rvz", "gamecube"): {"rvz_extract"},
    }
    for (kind, platform), needed in chain_expect.items():
        found = ids_for(kind, platform, None, [f"/x/g.{kind}"])
        if not needed <= found:
            print(f"FAIL: {kind}/{platform} ohne {sorted(needed - found)}: {sorted(found)}", file=sys.stderr)
            return 1
    if "wia_from_rvz" in ids_for("rvz", "gamecube", None, ["/x/g.rvz"]):
        print("FAIL: GameCube-RVZ bietet WIA an", file=sys.stderr)
        return 1
    # Ketten: vier Schritte, Zwischen-ISO wird aufgeräumt
    for target_id, kind in (("rvz_from_wia", "wia"), ("wia_from_rvz", "rvz"), ("wia_from_wbfs", "wbfs")):
        chain_plan = pipeline.plan(
            model.MediaSet(
                name="kette",
                kind=kind,
                platform="wii",
                files=[model.FileRef(f"/x/kette.{kind}", 1)],
                detection=detect.Detection(kind=kind, platform="wii"),
            ),
            pipeline.get_target(target_id),
            {"out_dir": os.path.join(tmp, "ketten")},
            registry,
        )
        if len(chain_plan.steps) != 4:
            print(f"FAIL: {target_id} hat {len(chain_plan.steps)} Schritte", file=sys.stderr)
            return 1
        if not chain_plan.cleanup or chain_plan.staging not in chain_plan.cleanup:
            print(f"FAIL: {target_id} räumt die Zwischen-ISO nicht auf", file=sys.stderr)
            return 1
    print(
        "wii ketten ok: GC nur RVZ, Wii RVZ/WBFS/WIA, WIA->RVZ, RVZ->WIA, WBFS->WIA "
        "(je 4 Schritte, Zwischen-ISO wird gelöscht)"
    )

    # ---- Dual-Layer: Platzmeldung nennt das Image ------------------------
    dl_iso = os.path.join(tmp, "dual_layer.iso")
    head = bytearray(0x200)
    head[0x18:0x1C] = b"\x5d\x1c\x9e\xa3"
    head[0x00:0x06] = b"R3MP01"
    head[0x20:0x2A] = b"Testspiel".ljust(10)
    head[0x60:0x64] = (1).to_bytes(4, "big")
    with open(dl_iso, "wb") as handle:
        handle.write(head)
        handle.truncate(8511160320)
    dl_info = detect.disc_header_of(dl_iso) or {}
    if not dl_info.get("dual_layer"):
        print(f"FAIL: Dual-Layer nicht erkannt: {dl_info}", file=sys.stderr)
        return 1
    dl_hint = pipeline.dual_layer_hint(dl_iso)
    if "Dual-Layer" not in dl_hint or "8,5 GB" not in dl_hint:
        print(f"FAIL: Dual-Layer-Hinweis {dl_hint!r}", file=sys.stderr)
        return 1
    # Platzprüfung mit absichtlich kleinem freien Platz
    real_usage = shutil.disk_usage
    try:
        shutil.disk_usage = lambda path: type("U", (), {"total": 10**9, "used": 10**9, "free": 10**6})()
        dl_plan = pipeline.plan(
            model.set_from_path(dl_iso),
            pipeline.get_target("rvz"),
            {"out_dir": os.path.join(tmp, "dlout")},
            registry,
        )
        pipeline.preflight(dl_plan, registry)
    finally:
        shutil.disk_usage = real_usage
    if not dl_plan.blocked:
        print("FAIL: Platzprüfung ohne Befund", file=sys.stderr)
        return 1
    if "Dual-Layer" not in dl_plan.blocked:
        print(f"FAIL: Meldung ohne Dual-Layer: {dl_plan.blocked!r}", file=sys.stderr)
        return 1
    os.unlink(dl_iso)
    print(f"dual layer ok: {dl_plan.blocked}")

    # ---- Dreamcast: GDI je Plattform, kein CSO, ISO raus ---------------
    dc_chd = model.MediaSet(
        name="dc.chd",
        kind="chd",
        platform="dreamcast",
        files=[model.FileRef("/x/dc.chd", 1)],
        detection=detect.Detection(kind="chd", platform="dreamcast", layout="cd"),
    )
    dc_ids = {t.id for t, _ok, _r in pipeline.targets_for(dc_chd, registry)}
    if "cso_from_chd" in dc_ids:
        print(f"FAIL: Dreamcast bietet CSO an: {sorted(dc_ids)}", file=sys.stderr)
        return 1
    gdi_option = next(
        option
        for target in pipeline.TARGETS
        if target.id == "chd_extract_cd"
        for option in target.options
        if option.key == "format"
    )
    if gdi_option.default_for("dreamcast") != "GDI":
        print(f"FAIL: Dreamcast-Vorgabe {gdi_option.default_for('dreamcast')!r}", file=sys.stderr)
        return 1
    if "ISO" in gdi_option.choices_for("dreamcast"):
        print(f"FAIL: Dreamcast-Auswahl enthält ISO: {gdi_option.choices_for('dreamcast')}", file=sys.stderr)
        return 1
    if gdi_option.choices_for("ps1") != ("CUE + BIN", "ISO"):
        print(f"FAIL: PS1-Auswahl {gdi_option.choices_for('ps1')}", file=sys.stderr)
        return 1
    # GDI ist ein GD-ROM-Format: nur Dreamcast. ISO nur bei Datenscheiben
    # (PS1, PS2, 3DO, Neo Geo CD, CD-i); Saturn/Mega-CD/PCE/Jaguar-CD/CD32
    # haben Audio-Spuren, dort bleibt es bei CUE + BIN.
    for platform in ("saturn", "segacd", "pce", "jagcd", "cd32"):
        if gdi_option.choices_for(platform) != ("CUE + BIN",):
            print(f"FAIL: {platform}-Auswahl {gdi_option.choices_for(platform)}", file=sys.stderr)
            return 1
    # Nur Neo Geo CD nutzt von den CD-Konsolen ISO9660; 3DO (OperaFS) und
    # CD-i (CD-RTOS) haben ein eigenes Dateisystem — dort gibt es kein ISO.
    if gdi_option.choices_for("neogeocd") != ("CUE + BIN", "ISO"):
        print(f"FAIL: neogeocd-Auswahl {gdi_option.choices_for('neogeocd')}", file=sys.stderr)
        return 1
    for platform in ("3do", "cdi"):
        if gdi_option.choices_for(platform) != ("CUE + BIN",):
            print(f"FAIL: {platform}-Auswahl {gdi_option.choices_for(platform)}", file=sys.stderr)
            return 1
    for platform in ("saturn", "segacd", "pce", "jagcd", "cd32", "3do", "neogeocd", "cdi"):
        if any("GDI" in choice for choice in gdi_option.choices_for(platform)):
            print(f"FAIL: {platform} bietet GDI an", file=sys.stderr)
            return 1
    # CSO/ZSO nur PS2/PSP
    for platform, expect in (("ps2", True), ("psp", True), ("saturn", False), ("ps1", False), ("3do", False)):
        kind = "iso9660" if platform != "saturn" else "chd"
        found = ids_for(kind, platform, "cd" if kind == "chd" else None, [f"/x/g.{'chd' if kind == 'chd' else 'iso'}"])
        has_cso = bool({"cso", "cso_from_chd"} & found)
        if has_cso != expect:
            print(f"FAIL: CSO für {platform}: {has_cso} ({sorted(found)})", file=sys.stderr)
            return 1
    print(
        "cd-konsolen ok: GDI nur Dreamcast, ISO nur bei ISO9660-Discs "
        "(PS1/PS2/Neo Geo CD), CSO nur PS2/PSP"
    )
    if pipeline.get_target("chd_extract_cd").label_for("dreamcast") != "Konvertiere zu GDI / CUE+BIN":
        print("FAIL: Dreamcast-Kartenname", file=sys.stderr)
        return 1
    if "chd_cd_iso" in ids_for("iso9660", "dreamcast", None, ["/x/g.iso"]):
        print("FAIL: Dreamcast-ISO bietet CHD an", file=sys.stderr)
        return 1
    print(
        f"dreamcast karten ok: {sorted(dc_ids)} · Vorgabe {gdi_option.default_for('dreamcast')}, "
        f"Auswahl {gdi_option.choices_for('dreamcast')}"
    )

    # GDI wirklich schreiben: CHD aus zwei Spuren (Daten + Audio) erzeugen
    dc_dir = os.path.join(tmp, "dc")
    os.makedirs(dc_dir)
    from retrosuite.core import sector as sector_mod

    with open(os.path.join(dc_dir, "track01.bin"), "wb") as handle:
        for lba in range(64):
            payload = bytes([lba % 251]) * 2048
            if lba == 0:
                # IP.BIN-Kennung (17 Zeichen + Leerzeichen), damit die Erkennung Dreamcast sagt
                prefix = b"SEGA SEGAKATANA "
                payload = prefix + payload[len(prefix):]
            handle.write(sector_mod.mode1(payload, lba))
    with open(os.path.join(dc_dir, "track02.raw"), "wb") as handle:
        handle.write(bytes(range(256)) * 2352)
    with open(os.path.join(dc_dir, "game.cue"), "w") as handle:
        handle.write(
            'FILE "track01.bin" BINARY\n  TRACK 01 MODE1/2352\n    INDEX 01 00:00:00\n'
            'FILE "track02.raw" BINARY\n  TRACK 02 AUDIO\n    INDEX 01 00:00:00\n'
        )
    dc_chd_path = os.path.join(dc_dir, "game.chd")
    make = subprocess.run(
        [registry.path("chdman"), "createcd", "-i", os.path.join(dc_dir, "game.cue"),
         "-o", dc_chd_path, "-f"],
        capture_output=True,
        env=tools.child_env(),
    )
    if make.returncode != 0 or not os.path.isfile(dc_chd_path):
        print(f"FAIL: Test-CHD nicht erzeugt: {make.stderr[-120:]!r}", file=sys.stderr)
        return 1
    dc_set = model.set_from_path(dc_chd_path)
    if dc_set.platform != "dreamcast":
        print(f"FAIL: Test-CHD nicht als Dreamcast erkannt: {dc_set.platform} {dc_set.detection.note!r}", file=sys.stderr)
        return 1
    gdi_plan = pipeline.plan(
        dc_set,
        pipeline.get_target("chd_extract_cd"),
        {"out_dir": os.path.join(tmp, "gdi")},
        registry,
    )
    pipeline.preflight(gdi_plan, registry)
    if not gdi_plan.output.lower().endswith(".gdi"):
        print(f"FAIL: Dreamcast schreibt nicht GDI: {gdi_plan.output}", file=sys.stderr)
        return 1
    gdi_job = model.Job(gdi_plan)
    run_jobs(registry, [gdi_job])
    if gdi_job.status != "Fertig":
        print(f"FAIL: GDI-Lauf {gdi_job.status}: {gdi_job.detail}", file=sys.stderr)
        return 1
    print(f"dreamcast gdi ok: {gdi_job.detail}")

    # ---- CDI: Erkennung über die acht Bytes am Dateiende ---------------
    cdi_path = os.path.join(tmp, "probe.cdi")
    with open(cdi_path, "wb") as handle:
        handle.write(b"\0" * 2048)
        handle.write((0x80000004).to_bytes(4, "little") + (16).to_bytes(4, "little"))
    is_cdi, cdi_note = detect.cdi_signature(cdi_path)
    if not is_cdi:
        print(f"FAIL: CDI nicht erkannt ({cdi_note})", file=sys.stderr)
        return 1
    cdi_set = model.set_from_path(cdi_path)
    if cdi_set.kind != "cdi":
        print(f"FAIL: CDI-Kind {cdi_set.kind}", file=sys.stderr)
        return 1
    if "cdi_extract" not in {t.id for t, _ok, _r in pipeline.targets_for(cdi_set, registry)}:
        print("FAIL: CDI ohne Auspack-Ziel", file=sys.stderr)
        return 1
    cdi_plan = pipeline.plan(
        cdi_set, pipeline.get_target("cdi_extract"), {"out_dir": os.path.join(tmp, "cdiout")}, registry
    )
    pipeline.preflight(cdi_plan, registry)
    if cdi_plan.blocked:
        print(f"FAIL: CDI-Plan blockiert: {cdi_plan.blocked}", file=sys.stderr)
        return 1
    cdi_format = next(
        option
        for target in pipeline.TARGETS
        if target.id == "cdi_extract"
        for option in target.options
        if option.key == "format"
    )
    if not cdi_format.default_for(None).startswith("GDI"):
        print(f"FAIL: CDI-Vorgabe {cdi_format.default_for(None)!r}", file=sys.stderr)
        return 1
    gdi_cdi = pipeline.plan(
        model.set_from_path(cdi_path) if os.path.exists(cdi_path) else cdi_set,
        pipeline.get_target("cdi_extract"),
        {"out_dir": os.path.join(tmp, "cdigdi")},
        registry,
    )
    if not gdi_cdi.output.lower().endswith(".gdi"):
        print(f"FAIL: CDI schreibt kein GDI: {gdi_cdi.output}", file=sys.stderr)
        return 1
    if [step.func for step in gdi_cdi.steps] != ["", "cdi_tracks_to_gdi", ""]:
        print(f"FAIL: CDI-GDI-Schritte {[s.label for s in gdi_cdi.steps]}", file=sys.stderr)
        return 1
    if not gdi_cdi.cleanup:
        print("FAIL: CDI-Zwischenspeicher wird nicht aufgeräumt", file=sys.stderr)
        return 1
    print(f"cdi ok: {cdi_note}, Vorgabe GDI mit Umbau, Zwischenspeicher wird gelöscht")
    os.unlink(cdi_path)

    # ---- PSP: Erkennung über die Disc und ISO <-> CSO/ZSO ----------------
    psp_dir = os.path.join(tmp, "psp-src")
    os.makedirs(os.path.join(psp_dir, "PSP_GAME", "SYSDIR"), exist_ok=True)
    with open(os.path.join(psp_dir, "PSP_GAME", "PARAM.SFO"), "wb") as handle:
        handle.write(b"\x00PSF" + b"\x00" * 40)
    with open(os.path.join(psp_dir, "PSP_GAME", "SYSDIR", "EBOOT.BIN"), "wb") as handle:
        handle.write(os.urandom(4096))
    with open(os.path.join(psp_dir, "UMD_DATA.BIN"), "w") as handle:
        handle.write("ULUS10227|7 Wonders")
    psp_iso = os.path.join(tmp, "psp.iso")
    # Volume-Kennung "PSP GAME" setzt genisoimage nicht, deshalb über die Wurzel
    subprocess.run(
        [registry.path("genisoimage"), "-quiet", "-o", psp_iso, "-V", "ULUS10227", "-iso-level", "3", psp_dir],
        check=True,
    )
    psp_detect = detect.sniff_file(psp_iso)
    if psp_detect.kind != "iso9660" or psp_detect.platform != "psp":
        print(f"FAIL: PSP-Erkennung {psp_detect.kind}/{psp_detect.platform}", file=sys.stderr)
        return 1
    psp_set = model.set_from_path(psp_iso)
    psp_ids = {t.id for t, _ok, _r in pipeline.targets_for(psp_set, registry)}
    if "cso" not in psp_ids or "cso_extract" in psp_ids:
        print(f"FAIL: PSP-Karten {sorted(psp_ids)}", file=sys.stderr)
        return 1
    if {"chd_cd_iso", "chd_dvd"} & psp_ids:
        print(f"FAIL: PSP bietet CHD an (PPSSPP liest das nicht): {sorted(psp_ids)}", file=sys.stderr)
        return 1
    psp_labels = [t.label for t, _ok, _r in pipeline.targets_for(psp_set, registry)]
    if "Konvertiere zu CSO/ZSO" not in psp_labels:
        print(f"FAIL: PSP-Ziele {psp_labels}", file=sys.stderr)
        return 1
    for fmt, magic in (("CSO (Deflate, überall lesbar)", "CISO"), ("ZSO (LZ4, auf der PSP schneller)", "ZISO")):
        psp_plan = pipeline.plan(
            psp_set,
            pipeline.get_target("cso"),
            {"out_dir": os.path.join(tmp, "psp-" + magic), "format": fmt, "level": "Schnell (kürzeste Laufzeit)"},
            registry,
        )
        psp_job = model.Job(psp_plan)
        run_jobs(registry, [psp_job])
        if psp_job.status != model.STATUS_DONE or "bytegleich" not in psp_job.detail:
            print(f"FAIL psp {magic}: {psp_job.status} {psp_job.detail}", file=sys.stderr)
            return 1
        back = detect.sniff_file(psp_plan.output)
        if back.kind != magic.lower() and back.platform != "psp":
            print(f"FAIL: {magic} des PSP-Spiels nicht erkannt: {back.kind}/{back.platform}", file=sys.stderr)
            return 1
        if back.platform != "psp":
            print(f"FAIL: Plattform im {magic} nicht erkannt: {back.note!r}", file=sys.stderr)
            return 1
        iso_back = pipeline.plan(
            model.set_from_path(psp_plan.output),
            pipeline.get_target("cso_extract"),
            {"out_dir": os.path.join(tmp, "psp-back-" + magic)},
            registry,
        )
        iso_back_job = model.Job(iso_back)
        run_jobs(registry, [iso_back_job])
        if iso_back_job.status != model.STATUS_DONE:
            print(f"FAIL psp {magic} zurück: {iso_back_job.detail}", file=sys.stderr)
            return 1
        if hashlib.sha1(open(iso_back.output, "rb").read()).hexdigest() != hashlib.sha1(open(psp_iso, "rb").read()).hexdigest():
            print(f"FAIL: ISO aus {magic} nicht bytegleich", file=sys.stderr)
            return 1
        print(f"psp {magic} ok: {psp_job.detail} → {iso_back_job.detail}")
    # echte ISO → CD-CHD → ISO (bytegleich)
    cd_iso_dir = os.path.join(tmp, "chdcd-src")
    os.makedirs(os.path.join(cd_iso_dir, "d"), exist_ok=True)
    with open(os.path.join(cd_iso_dir, "d", "text.txt"), "w") as handle:
        handle.write("CD-CHD Test\n" * 3000)
    cd_iso = os.path.join(tmp, "chdcd.iso")
    subprocess.run(
        [registry.path("genisoimage"), "-quiet", "-o", cd_iso, "-V", "CHDCD", "-iso-level", "3",
         os.path.join(cd_iso_dir, "d")],
        check=True,
    )
    cd_plan = pipeline.plan(
        model.set_from_path(cd_iso), pipeline.get_target("chd_cd_iso"), {"out_dir": os.path.join(tmp, "chdcd")}, registry
    )
    if [step.label for step in cd_plan.steps] != ["CHD erzeugen", "CHD prüfen"]:
        print(f"FAIL: CD-CHD-Schritte {[s.label for s in cd_plan.steps]}", file=sys.stderr)
        return 1
    if "createcd" not in " ".join(cd_plan.steps[0].argv):
        print(f"FAIL: falsches chdman-Kommando {cd_plan.steps[0].argv}", file=sys.stderr)
        return 1
    cd_job = model.Job(cd_plan)
    run_jobs(registry, [cd_job])
    if cd_job.status != model.STATUS_DONE or "SHA1 ok" not in cd_job.detail:
        print(f"FAIL chd cd iso: {cd_job.status} {cd_job.detail}", file=sys.stderr)
        return 1
    cd_header = detect.chd_header(cd_plan.output) or {}
    if cd_header.get("type") != "cd" or cd_header.get("unit") != 2448:
        print(f"FAIL: Container ist kein CD-CHD: {cd_header}", file=sys.stderr)
        return 1
    cd_back_plan = pipeline.plan(
        model.set_from_path(cd_plan.output),
        pipeline.get_target("chd_extract_cd"),
        {"out_dir": os.path.join(tmp, "chdcd-back"), "format": "ISO"},
        registry,
    )
    cd_back_job = model.Job(cd_back_plan)
    run_jobs(registry, [cd_back_job])
    if cd_back_job.status != model.STATUS_DONE:
        print(f"FAIL chd cd iso zurück: {cd_back_job.detail}", file=sys.stderr)
        return 1
    first = hashlib.sha1(open(cd_iso, "rb").read()).hexdigest()
    second = hashlib.sha1(open(cd_back_plan.output, "rb").read()).hexdigest()
    if first != second:
        print(f"FAIL: ISO nach CD-CHD nicht bytegleich ({first[:12]} vs {second[:12]})", file=sys.stderr)
        return 1
    print(f"chd cd iso ok: {cd_job.detail} → ISO bytegleich ({first[:12]})")

    # ---- CHD → CSO direkt (Zwischen-ISO) ---------------------------------
    # PS2-CHDs im Bestand sind CD-Container (unit 2448) mit einer ISO darin:
    # dafür eine ISO in ein MODE1/2048-CUE packen und als CHD schreiben.
    cso_src_dir = os.path.join(tmp, "chdcso-src")
    os.makedirs(os.path.join(cso_src_dir, "data"), exist_ok=True)
    with open(os.path.join(cso_src_dir, "data", "text.dat"), "w") as handle:
        handle.write("CHD nach CSO\n" * 30000)
    cso_iso_src = os.path.join(tmp, "chdcso.iso")
    subprocess.run(
        [registry.path("genisoimage"), "-quiet", "-o", cso_iso_src, "-V", "CHDCSO", "-iso-level", "3", cso_src_dir],
        check=True,
    )
    cso_cue = os.path.join(tmp, "chdcso.cue")
    with open(cso_cue, "w") as handle:
        handle.write('FILE "chdcso.iso" BINARY\n  TRACK 01 MODE1/2048\n    INDEX 01 00:00:00\n')
    cd_chd_plan = pipeline.plan(
        model.set_from_path(cso_cue), pipeline.get_target("chd_cd"), {"out_dir": tmp}, registry
    )
    cd_chd_job = model.Job(cd_chd_plan)
    run_jobs(registry, [cd_chd_job])
    if cd_chd_job.status != model.STATUS_DONE:
        print(f"FAIL: CD-CHD für den Ketten-Test: {cd_chd_job.detail}", file=sys.stderr)
        return 1
    cd_chd_set = model.set_from_path(cd_chd_plan.output)
    if cd_chd_set.detection.layout != "cd":
        print(f"FAIL: Fixture ist kein CD-CHD: {cd_chd_set.detection}", file=sys.stderr)
        return 1
    chain_labels = [t.label for t, _ok, _r in pipeline.targets_for(cd_chd_set, registry)]
    if chain_labels.count("Konvertiere zu CSO/ZSO") != 1:
        print(f"FAIL: CHD-Karten {chain_labels}", file=sys.stderr)
        return 1
    for label, level in (
        ("CSO (Deflate, überall lesbar)", "Schnell (kürzeste Laufzeit)"),
        ("ZSO (LZ4, auf der PSP schneller)", "Schnell (kürzeste Laufzeit)"),
    ):
        target_id = "cso" if label.startswith("CSO") else "zso"
        chain_plan = pipeline.plan(
            cd_chd_set,
            pipeline.get_target("cso_from_chd"),
            {"out_dir": os.path.join(tmp, "chd" + target_id), "level": level, "format": label},
            registry,
        )
        steps = [(step.kind, step.label) for step in chain_plan.steps]
        if steps != [
            ("internal", "ISO schreiben"),
            ("verify", "Quell-CHD prüfen"),
            ("run", "Image packen"),
            ("verify", "Inhalt prüfen"),
        ]:
            print(f"FAIL: Kette {target_id} {steps}", file=sys.stderr)
            return 1
        if not chain_plan.staging or not chain_plan.cleanup or "/gvfs/" in chain_plan.staging:
            print(f"FAIL: Zwischen-ISO {chain_plan.staging!r} / {chain_plan.cleanup}", file=sys.stderr)
            return 1
        if chain_plan.steps[1].verify_tool != "chdman" or chain_plan.steps[0].tool != "chdman":
            print("FAIL: falsches Werkzeug in der Kette", file=sys.stderr)
            return 1
        chain_job = model.Job(chain_plan)
        run_jobs(registry, [chain_job])
        if chain_job.status != model.STATUS_DONE or "bytegleich" not in chain_job.detail:
            print(f"FAIL {target_id}: {chain_job.status} {chain_job.detail}", file=sys.stderr)
            return 1
        if not os.path.isfile(chain_plan.output):
            print(f"FAIL: {target_id} hat nichts geschrieben", file=sys.stderr)
            return 1
        if os.path.exists(chain_plan.staging):
            print(f"FAIL: Zwischen-ISO blieb liegen: {chain_plan.staging}", file=sys.stderr)
            return 1
        # Das CSO muss sich zur ISO des CHD entpacken lassen
        unpack_plan = pipeline.plan(
            model.set_from_path(chain_plan.output),
            pipeline.get_target("cso_extract"),
            {"out_dir": os.path.join(tmp, target_id + "-back")},
            registry,
        )
        unpack_job = model.Job(unpack_plan)
        run_jobs(registry, [unpack_job])
        if unpack_job.status != model.STATUS_DONE:
            print(f"FAIL: {target_id} zurück: {unpack_job.detail}", file=sys.stderr)
            return 1
        with open(unpack_plan.output, "rb") as handle:
            unpacked = handle.read()
        if unpacked[16 * 2048 + 1 : 16 * 2048 + 6] != b"CD001":
            print(f"FAIL: ISO aus {target_id} hat kein ISO9660", file=sys.stderr)
            return 1
        if not chain_plan.output.endswith("." + target_id):
            print(f"FAIL: Zielname {chain_plan.output}", file=sys.stderr)
            return 1
        print(f"chd {target_id} ok: {chain_job.detail} → {unpack_job.detail}")
    # DVD-Container nehmen extractdvd statt des Sektor-Umbaus
    dvd_probe = pipeline.plan(
        model.set_from_path(dvd_plan.output),
        pipeline.get_target("cso_from_chd"),
        {"out_dir": os.path.join(tmp, "chdcso-dvd")},
        registry,
    )
    if dvd_probe.steps[0].kind != "run" or "extractdvd" not in dvd_probe.steps[0].argv:
        print(f"FAIL: DVD-CHD-Kette {dvd_probe.steps[0].argv}", file=sys.stderr)
        return 1
    print("chd dvd cso ok: extractdvd als erster Schritt")



    # ---- DVD-CHD aus dem Inhalt lesen (BOOT2 → PS2) ----------------------
    ps2_iso = os.path.join(tmp, "boot_ps2.iso")
    if not os.path.isfile(ps2_iso):
        print("FAIL: PS2-Test-ISO fehlt", file=sys.stderr)
        return 1
    dvd2_plan = pipeline.plan(
        model.set_from_path(ps2_iso),
        pipeline.get_target("chd_dvd"),
        {"out_dir": os.path.join(tmp, "dvdout2")},
        registry,
    )
    dvd2_job = model.Job(dvd2_plan)
    run_jobs(registry, [dvd2_job])
    if dvd2_job.status != model.STATUS_DONE:
        print(f"FAIL: PS2-ISO→CHD {dvd2_job.status} {dvd2_job.detail}", file=sys.stderr)
        return 1
    dvd2_set = model.set_from_path(dvd2_plan.output)
    if dvd2_set.platform != "ps2":
        print(f"FAIL: DVD-CHD Plattform {dvd2_set.platform} ({dvd2_set.detection.note})", file=sys.stderr)
        return 1
    print(f"dvd chd plattform ok: {dvd2_set.platform_label} ({dvd2_set.detection.note[:46]})")

    # ---- Wii/GameCube: WBFS und WIA über wit ----------------------------
    wii_note = "übersprungen (wit fehlt — install.sh --tools)"
    if registry.available("wit"):
        wit_bin = registry.path("wit")
        tree = os.path.join(tmp, "wii_tree")
        os.makedirs(os.path.join(tree, "sys"), exist_ok=True)
        os.makedirs(os.path.join(tree, "files"), exist_ok=True)
        # wit baut aus einem entpackten Baum (sys/boot.bin + files/) ein echtes
        # Image; die Disc-Kennung und der Titel kommen aus boot.bin. Die
        # Offsets 0x420..0x42C müssen plausibel sein, sonst gilt der Ordner
        # nicht als Quelle ("no valid source files found").
        boot = bytearray(0x440)
        boot[0:6] = b"GCTR01"
        boot[0x1C:0x20] = detect.GC_MAGIC
        title = b"Fake Cube Tree"
        boot[0x20 : 0x20 + len(title)] = title
        boot[0x420:0x424] = (0x2440).to_bytes(4, "big")
        boot[0x424:0x428] = (0x3440).to_bytes(4, "big")
        boot[0x428:0x42C] = (0x1000).to_bytes(4, "big")
        boot[0x42C:0x430] = (0x40).to_bytes(4, "big")
        open(os.path.join(tree, "sys", "boot.bin"), "wb").write(bytes(boot))
        open(os.path.join(tree, "sys", "bi2.bin"), "wb").write(b"\x00" * 0x2000)
        open(os.path.join(tree, "sys", "main.dol"), "wb").write(b"\x00" * 0x1000)
        open(os.path.join(tree, "sys", "apploader.img"), "wb").write(b"\x00" * 0x2000)
        payload = os.urandom(4 * 2**20)
        with open(os.path.join(tree, "files", "data.bin"), "wb") as handle:
            handle.write(payload)

        wii_iso = os.path.join(tmp, "wii_test.iso")
        made = subprocess.run(
            [wit_bin, "copy", "--trunc", tree, wii_iso], capture_output=True, text=True
        )
        if made.returncode != 0 or not os.path.isfile(wii_iso):
            print(f"FAIL: wit konnte die Test-Fixture nicht bauen: {made.stdout}{made.stderr}", file=sys.stderr)
            return 1

        wii_set = model.set_from_path(wii_iso)
        if wii_set.kind != "gcm" or wii_set.platform != "wii":
            print(f"FAIL: Wii-Erkennung {wii_set.kind}/{wii_set.platform} ({wii_set.detection})", file=sys.stderr)
            return 1
        if "GCTR01" not in wii_set.detection.note:
            print(f"FAIL: Disc-Kennung fehlt in der Notiz: {wii_set.detection.note}", file=sys.stderr)
            return 1
        wii_targets = {target.id: usable for target, usable, _r in pipeline.targets_for(wii_set, registry)}
        if not wii_targets.get("wbfs") or not wii_targets.get("wia"):
            print(f"FAIL: WBFS/WIA nicht angeboten: {wii_targets}", file=sys.stderr)
            return 1

        # WBFS erstellen: Scrubbing verkleinert, wit diff muss zustimmen
        wbfs_plan = pipeline.plan(
            wii_set,
            pipeline.get_target("wbfs"),
            {"out_dir": os.path.join(tmp, "witout"), "psel": "Nur Daten (scrub)"},
            registry,
        )
        if "--psel" not in wbfs_plan.command_preview or "--trunc" not in wbfs_plan.command_preview:
            print(f"FAIL: WBFS-Aufruf unvollständig: {wbfs_plan.command_preview}", file=sys.stderr)
            return 1
        wbfs_job = model.Job(wbfs_plan)
        run_jobs(registry, [wbfs_job])
        if wbfs_job.status != model.STATUS_DONE:
            print(f"FAIL wbfs: {wbfs_job.status} {wbfs_job.detail}", file=sys.stderr)
            return 1
        if "identisch" not in wbfs_job.detail:
            print(f"FAIL: WBFS nicht verifiziert: {wbfs_job.detail}", file=sys.stderr)
            return 1
        if os.path.getsize(wbfs_job.plan.output) >= os.path.getsize(wii_iso):
            print("FAIL: WBFS ist nicht kleiner als die ISO", file=sys.stderr)
            return 1
        wbfs_set = model.set_from_path(wbfs_job.plan.output)
        if wbfs_set.kind != "wbfs" or wbfs_set.platform != "wii":
            print(f"FAIL: WBFS-Erkennung {wbfs_set.kind}/{wbfs_set.platform}", file=sys.stderr)
            return 1
        print(f"wbfs create ok: {wbfs_job.detail} · {wbfs_set.detection.note}")

        # WBFS zurück zu ISO: mit --trunc bytegleich zur Quelle
        back_plan = pipeline.plan(
            wbfs_set, pipeline.get_target("wbfs_extract"), {"out_dir": os.path.join(tmp, "witback")}, registry
        )
        back_job = model.Job(back_plan)
        run_jobs(registry, [back_job])
        if back_job.status != model.STATUS_DONE:
            print(f"FAIL wbfs extract: {back_job.status} {back_job.detail}", file=sys.stderr)
            return 1
        with open(wii_iso, "rb") as a, open(back_plan.output, "rb") as b:
            if a.read() != b.read():
                print("FAIL: WBFS→ISO ist nicht bytegleich zur Quelle", file=sys.stderr)
                return 1
        print(f"wbfs roundtrip ok: {back_job.detail}")

        # GVFS-Freigaben tragen ':' im Pfad (smb-share:server=…) — wit liest das
        # als Container-Trenner, verstümmelt den Pfad zu "smb-share - server=…"
        # und bricht mit Exit 80 ab. Der Plan läuft deshalb im Zielordner und
        # übergibt nur den Dateinamen (Regressionstest mit ':' im Ordnernamen).
        colon_dir = os.path.join(tmp, "gvfs-share:server=test")
        os.makedirs(colon_dir, exist_ok=True)
        colon_plan = pipeline.plan(
            model.set_from_path(wii_iso), pipeline.get_target("wbfs"), {"out_dir": colon_dir}, registry
        )
        if colon_plan.steps[0].cwd != colon_dir or ":" in colon_plan.steps[0].argv[-1]:
            print(f"FAIL: Zielpfad mit ':' nicht entschärft: {colon_plan.steps[0].argv}", file=sys.stderr)
            return 1
        colon_job = model.Job(colon_plan)
        run_jobs(registry, [colon_job])
        if colon_job.status != model.STATUS_DONE:
            print(f"FAIL wbfs in ':'-Ordner: {colon_job.status} {colon_job.detail}", file=sys.stderr)
            return 1
        colon_back = pipeline.plan(
            model.set_from_path(colon_plan.output),
            pipeline.get_target("wbfs_extract"),
            {"out_dir": colon_dir},
            registry,
        )
        colon_back_job = model.Job(colon_back)
        run_jobs(registry, [colon_back_job])
        if colon_back_job.status != model.STATUS_DONE:
            print(f"FAIL wbfs extract in ':'-Ordner: {colon_back_job.status} {colon_back_job.detail}", file=sys.stderr)
            return 1
        with open(wii_iso, "rb") as a, open(colon_back.output, "rb") as b:
            if a.read() != b.read():
                print("FAIL: ':'-Pfad-Roundtrip ist nicht bytegleich", file=sys.stderr)
                return 1
        print(f"wit ':'-pfad ok: {colon_job.detail} → {colon_back_job.detail}")

        # ---- RVZ über dolphin-tool --------------------------------------
        if not registry.available("dolphin-tool"):
            print("rvz: übersprungen (dolphin-tool fehlt — install.sh --tools)")
        else:
            rvz_plan = pipeline.plan(
                model.set_from_path(wii_iso),
                pipeline.get_target("rvz"),
                {
                    "out_dir": os.path.join(tmp, "rvzout"),
                    "compression": "Zstandard 9 (kleiner)",
                    "block": "64 KiB",
                },
                registry,
            )
            preview = rvz_plan.command_preview
            for needle in ("-c zstd", "-l 9", "-b 65536", "-f rvz"):
                if needle not in preview:
                    print(f"FAIL: RVZ-Aufruf ohne {needle!r}: {preview}", file=sys.stderr)
                    return 1
            rvz_job = model.Job(rvz_plan)
            run_jobs(registry, [rvz_job])
            if rvz_job.status != model.STATUS_DONE:
                print(f"FAIL rvz: {rvz_job.status} {rvz_job.detail}", file=sys.stderr)
                return 1
            if "SHA1" not in rvz_job.detail:
                print(f"FAIL: RVZ nicht über SHA1 verifiziert: {rvz_job.detail}", file=sys.stderr)
                return 1
            if os.path.getsize(rvz_plan.output) >= os.path.getsize(wii_iso):
                print("FAIL: RVZ ist nicht kleiner als die ISO", file=sys.stderr)
                return 1
            # Fortschritt ohne Werkzeugausgabe: Quelle wird gelesen (rchar)
            if rvz_plan.steps[0].watch_read != wii_iso:
                print(f"FAIL: RVZ-Schritt ohne watch_read: {rvz_plan.steps[0]}", file=sys.stderr)
                return 1
            rvz_set = model.set_from_path(rvz_plan.output)
            if rvz_set.kind != "rvz" or rvz_set.platform != "wii":
                print(f"FAIL: RVZ-Erkennung {rvz_set.kind}/{rvz_set.platform}", file=sys.stderr)
                return 1
            iso_back_plan = pipeline.plan(
                rvz_set,
                pipeline.get_target("rvz_extract"),
                {"out_dir": os.path.join(tmp, "rvzback")},
                registry,
            )
            # ISO-Größe steht im RVZ-Kopf (u64 bei 0x24) — damit läuft der Balken
            expected_iso = detect.rvz_disc_size(rvz_plan.output)
            if iso_back_plan.steps[0].watch_bytes != expected_iso or not expected_iso:
                print(
                    f"FAIL: watch_bytes {iso_back_plan.steps[0].watch_bytes} != RVZ-Größe {expected_iso}",
                    file=sys.stderr,
                )
                return 1
            # Schätzung selbst prüfen (ohne IO-Zähler: nur Dateigröße)
            probe_step = model.Step("x", watch_path=os.path.join(tmp, "watch_probe.bin"), watch_bytes=1000)
            with open(probe_step.watch_path, "wb") as handle:
                handle.write(b"x" * 250)
            runner_probe = retrosuite.core.runner.Runner(registry, [], queue.Queue())
            if abs(runner_probe._watch_fraction(os.getpid(), probe_step, 0) - 0.25) > 0.01:
                print("FAIL: Fortschrittsschätzung aus der Dateigröße falsch", file=sys.stderr)
                return 1
            if runner_probe._watch_fraction(os.getpid(), probe_step, 0) > 0.95:
                print("FAIL: Schätzung nicht gedeckelt", file=sys.stderr)
                return 1
            iso_back_job = model.Job(iso_back_plan)
            run_jobs(registry, [iso_back_job])
            if iso_back_job.status != model.STATUS_DONE:
                print(f"FAIL rvz extract: {iso_back_job.status} {iso_back_job.detail}", file=sys.stderr)
                return 1
            with open(wii_iso, "rb") as a, open(iso_back_plan.output, "rb") as b:
                if a.read() != b.read():
                    print("FAIL: RVZ→ISO ist nicht bytegleich zur Quelle", file=sys.stderr)
                    return 1
            print(f"rvz roundtrip ok: {rvz_job.detail} → {iso_back_job.detail}")

            # ---- Prüfung abschaltbar (Checkbox "Nach dem Lauf prüfen") ----
            quick_plan = pipeline.plan(
                model.set_from_path(wii_iso),
                pipeline.get_target("rvz"),
                {"out_dir": os.path.join(tmp, "rvzquick"), "verify": False},
                registry,
            )
            if any(step.kind == "verify" for step in quick_plan.steps):
                print(f"FAIL: verify-Schritte trotz Abschaltung: {[x.label for x in quick_plan.steps]}", file=sys.stderr)
                return 1
            if quick_plan.detail_hint != "ohne Prüfung":
                print(f"FAIL: Hinweis fehlt: {quick_plan.detail_hint!r}", file=sys.stderr)
                return 1
            quick_job = model.Job(quick_plan)
            run_jobs(registry, [quick_job])
            if quick_job.status != model.STATUS_DONE or quick_job.detail != "ohne Prüfung":
                print(f"FAIL: Lauf ohne Prüfung: {quick_job.status} {quick_job.detail}", file=sys.stderr)
                return 1
            print(f"ohne prüfung ok: {[x.kind for x in quick_plan.steps]} → {quick_job.detail}")

            # ---- M3U aus mehreren Wii-ISOs: ein Auftrag pro Disc ----------
            multi_dir = os.path.join(tmp, "wii-multi")
            os.makedirs(multi_dir, exist_ok=True)
            for number in (1, 2):
                shutil.copy(wii_iso, os.path.join(multi_dir, f"Wii Spiel (Disc {number}).iso"))
            with open(os.path.join(multi_dir, "Wii Spiel.m3u"), "w") as handle:
                handle.write("Wii Spiel (Disc 1).iso\nWii Spiel (Disc 2).iso\n")
            multi_set = model.set_from_path(os.path.join(multi_dir, "Wii Spiel.m3u"))
            multi_labels = [t.label for t, _ok, _r in pipeline.targets_for(multi_set, registry)]
            if multi_labels != [
                "Konvertiere zu Ordner",
                "Konvertiere zu RVZ",
                "Konvertiere zu WBFS",
                "Konvertiere zu WIA",
            ]:
                print(f"FAIL: M3U-aus-ISO-Ziele {multi_labels}", file=sys.stderr)
                return 1
            disc_plans = pipeline.plans_for(
                multi_set, pipeline.get_target("rvz"), {}, registry
            )
            if len(disc_plans) != 2:
                print(f"FAIL: M3U wurde nicht zerlegt: {len(disc_plans)} Pläne", file=sys.stderr)
                return 1
            if {os.path.basename(plan.output) for plan in disc_plans} != {
                "Wii Spiel (Disc 1).rvz",
                "Wii Spiel (Disc 2).rvz",
            }:
                print(f"FAIL: Zieldateien {[plan.output for plan in disc_plans]}", file=sys.stderr)
                return 1
            if any(os.path.dirname(plan.output) != multi_dir for plan in disc_plans):
                print("FAIL: Ausgabe nicht neben der Playlist", file=sys.stderr)
                return 1
            disc_jobs = [model.Job(plan) for plan in disc_plans]
            run_jobs(registry, disc_jobs)
            for job in disc_jobs:
                if job.status != model.STATUS_DONE:
                    print(f"FAIL: M3U-Disc-Auftrag {job.name}: {job.status} {job.detail}", file=sys.stderr)
                    return 1
            print(
                "wii m3u ok: "
                + ", ".join(f"{job.name} → {os.path.basename(job.plan.output)}" for job in disc_jobs)
            )

        # ---- Ketten: WBFS → RVZ und RVZ → WBFS über eine temporäre ISO ----
        if not registry.available("dolphin-tool"):
            print("ketten: übersprungen (dolphin-tool fehlt)")
        else:
            chain_plan = pipeline.plan(
                model.set_from_path(wbfs_job.plan.output),
                pipeline.get_target("rvz_from_wbfs"),
                {"out_dir": os.path.join(tmp, "chain1")},
                registry,
            )
            if not chain_plan.staging.endswith(".tmp.iso") or chain_plan.staging not in chain_plan.cleanup:
                print(f"FAIL: Zwischen-ISO nicht als Aufräumziel vermerkt: {chain_plan.cleanup}", file=sys.stderr)
                return 1
            if [step.kind for step in chain_plan.steps] != ["run", "verify", "run", "verify"]:
                print(f"FAIL: Ketten-Schritte: {[s.label for s in chain_plan.steps]}", file=sys.stderr)
                return 1
            chain_job = model.Job(chain_plan)
            run_jobs(registry, [chain_job])
            if chain_job.status != model.STATUS_DONE:
                print(f"FAIL wbfs→rvz: {chain_job.status} {chain_job.detail}", file=sys.stderr)
                return 1
            if os.path.exists(chain_plan.staging):
                print(f"FAIL: Zwischen-ISO blieb liegen: {chain_plan.staging}", file=sys.stderr)
                return 1
            chain_set = model.set_from_path(chain_plan.output)
            if chain_set.kind != "rvz" or chain_set.platform != "wii":
                print(f"FAIL: RVZ aus WBFS {chain_set.kind}/{chain_set.platform}", file=sys.stderr)
                return 1
            print(f"wbfs→rvz ok: {chain_job.detail} (Zwischen-ISO gelöscht)")

            back_chain = pipeline.plan(
                chain_set,
                pipeline.get_target("wbfs_from_rvz"),
                {"out_dir": os.path.join(tmp, "chain2")},
                registry,
            )
            back_chain_job = model.Job(back_chain)
            run_jobs(registry, [back_chain_job])
            if back_chain_job.status != model.STATUS_DONE:
                print(f"FAIL rvz→wbfs: {back_chain_job.status} {back_chain_job.detail}", file=sys.stderr)
                return 1
            if os.path.exists(back_chain.staging):
                print(f"FAIL: Zwischen-ISO (Rückweg) blieb liegen", file=sys.stderr)
                return 1
            ok, text = verify._wit_pair(registry.path("wit"), wbfs_job.plan.output, back_chain.output)
            if not ok:
                print(f"FAIL: WBFS→RVZ→WBFS weicht ab: {text}", file=sys.stderr)
                return 1
            back_set = model.set_from_path(back_chain.output)
            if back_set.kind != "wbfs" or back_set.platform != "wii":
                print(f"FAIL: WBFS aus RVZ {back_set.kind}/{back_set.platform}", file=sys.stderr)
                return 1
            print(f"rvz→wbfs ok: {back_chain_job.detail} (Rundlauf {text})")

        # WIA mit BZIP2: Kompressionslabel landet als Argument, Rückweg prüfbar
        wia_plan = pipeline.plan(
            model.set_from_path(wii_iso),
            pipeline.get_target("wia"),
            {"out_dir": os.path.join(tmp, "witwia"), "compression": "Schnell (BZIP2 3)"},
            registry,
        )
        if "bzip2.3" not in wia_plan.command_preview:
            print(f"FAIL: Kompression nicht im Aufruf: {wia_plan.command_preview}", file=sys.stderr)
            return 1
        wia_job = model.Job(wia_plan)
        run_jobs(registry, [wia_job])
        if wia_job.status != model.STATUS_DONE:
            print(f"FAIL wia: {wia_job.status} {wia_job.detail}", file=sys.stderr)
            return 1
        wia_set = model.set_from_path(wia_plan.output)
        if wia_set.kind != "wia" or wia_set.platform != "wii":
            print(f"FAIL: WIA-Erkennung {wia_set.kind}/{wia_set.platform}", file=sys.stderr)
            return 1
        wia_back = pipeline.plan(
            wia_set, pipeline.get_target("wia_extract"), {"out_dir": os.path.join(tmp, "wiaout")}, registry
        )
        wia_back_job = model.Job(wia_back)
        run_jobs(registry, [wia_back_job])
        if wia_back_job.status != model.STATUS_DONE:
            print(f"FAIL wia extract: {wia_back_job.status} {wia_back_job.detail}", file=sys.stderr)
            return 1
        print(f"wia roundtrip ok: {wia_job.detail} → {wia_back_job.detail}")

        # GameCube: Kennung aus dem Kopf, kein Raten aus dem Container
        gc_path = os.path.join(tmp, "cube_test.iso")
        gc_head = bytearray(0x80)
        gc_head[0:6] = b"GCUB01"
        gc_head[0x1C:0x20] = detect.GC_MAGIC
        gc_title = b"Fake Cube"
        gc_head[0x20 : 0x20 + len(gc_title)] = gc_title
        with open(gc_path, "wb") as handle:
            handle.write(bytes(gc_head))
            handle.truncate(1459978240)
        gc_set = model.set_from_path(gc_path)
        if gc_set.kind != "gcm" or gc_set.platform != "gamecube":
            print(f"FAIL: GameCube-Erkennung {gc_set.kind}/{gc_set.platform}", file=sys.stderr)
            return 1
        orphan = os.path.join(tmp, "orphan.wbfs")
        with open(orphan, "wb") as handle:
            handle.write(b"WBFS".ljust(0x200, b"\x00") + os.urandom(0x400))
        orphan_set = model.set_from_path(orphan)
        if orphan_set.platform is not None or "Disc-Kopf" not in orphan_set.detection.note:
            print(f"FAIL: WBFS ohne Kopf rät eine Plattform: {orphan_set.detection}", file=sys.stderr)
            return 1
        print(f"gc/orphan ok: {gc_set.platform_label} · ohne Kopf → {orphan_set.platform_label}")
        wii_note = "geprüft"

    print(f"wit: {wii_note}")

    # ---- ISO9660: Ordner → ISO → Ordner (xorriso) ----------------------
    if not registry.available("xorriso"):
        print("iso9660: übersprungen (xorriso fehlt — install.sh --tools)")
    else:
        src_folder = os.path.join(tmp, "PS2 Probe")
        os.makedirs(os.path.join(src_folder, "DATA"), exist_ok=True)
        with open(os.path.join(src_folder, "SYSTEM.CNF"), "w", encoding="utf-8") as handle:
            handle.write("BOOT2 = cdrom0:\\SLES_527.82;1\n")
        with open(os.path.join(src_folder, "DATA", "gross.bin"), "wb") as handle:
            handle.write(os.urandom(2 * 2**20))
        open(os.path.join(src_folder, "leer.txt"), "wb").close()
        os.symlink("leer.txt", os.path.join(src_folder, "link.txt"))

        build_plan = pipeline.plan(
            model.set_from_path(src_folder),
            pipeline.get_target("iso_build"),
            {"out_dir": os.path.join(tmp, "isobuild"), "volume": "DSPROBE"},
            registry,
        )
        preview = build_plan.command_preview
        for needle in ("-as mkisofs", "-R", "-J", "-iso-level 3", "-V DSPROBE"):
            if needle not in preview:
                print(f"FAIL: ISO-Aufruf ohne {needle!r}: {preview}", file=sys.stderr)
                return 1
        build_job = model.Job(build_plan)
        run_jobs(registry, [build_job])
        if build_job.status != model.STATUS_DONE:
            print(f"FAIL iso build: {build_job.status} {build_job.detail}", file=sys.stderr)
            return 1
        if "identisch" not in build_job.detail:
            print(f"FAIL: ISO-Baum nicht geprüft: {build_job.detail}", file=sys.stderr)
            return 1
        iso_set2 = model.set_from_path(build_plan.output)
        if iso_set2.kind != "iso9660":
            print(f"FAIL: gebaute ISO nicht erkannt: {iso_set2.kind}", file=sys.stderr)
            return 1
        fold_targets = {t.id for t, _ok, _r in pipeline.targets_for(iso_set2, registry)}
        if "iso_folder" not in fold_targets:
            print(f"FAIL: Konvertiere zu Ordner fehlt bei ISO9660: {sorted(fold_targets)}", file=sys.stderr)
            return 1
        extract_plan = pipeline.plan(
            iso_set2,
            pipeline.get_target("iso_folder"),
            {"out_dir": os.path.join(tmp, "isoout")},
            registry,
        )
        extract_job = model.Job(extract_plan)
        run_jobs(registry, [extract_job])
        if extract_job.status != model.STATUS_DONE:
            print(f"FAIL iso extract: {extract_job.status} {extract_job.detail}", file=sys.stderr)
            return 1
        if not os.path.isfile(os.path.join(extract_plan.output, "SYSTEM.CNF")):
            print("FAIL: SYSTEM.CNF nicht ausgepackt", file=sys.stderr)
            return 1
        if not os.path.islink(os.path.join(extract_plan.output, "link.txt")):
            print("FAIL: Symlink ging verloren", file=sys.stderr)
            return 1
        # Ein fehlender Ordner darf einen relativen Zielnamen nicht verrutschen lassen
        missing_cwd_plan = pipeline.plan(
            model.set_from_path(src_folder),
            pipeline.get_target("iso_build"),
            {"out_dir": os.path.join(tmp, "isomissing")},
            registry,
        )
        shutil.rmtree(os.path.join(tmp, "isomissing"), ignore_errors=True)
        broken = model.Job(missing_cwd_plan)
        run_jobs(registry, [broken])
        if broken.status == model.STATUS_DONE and not os.path.isfile(missing_cwd_plan.output):
            print("FAIL: Lauf ohne Zielordner gilt als Erfolg", file=sys.stderr)
            return 1
        print(f"iso9660 ok: {build_job.detail} → {extract_job.detail}")

    # ---- PBP: CUE/BIN → EBOOT → CUE/BIN ---------------------------------
    if not registry.available("psxpackager"):
        print("pbp: übersprungen (psxpackager fehlt — install.sh --tools)")
    else:
        # PSXPackager nimmt nur MODE2/2352 (PS1-typisch); ein MODE1-BIN wird
        # als "Volume is not ISO-9660" abgelehnt.
        pb_src = os.path.join(tmp, "ps1data")
        os.makedirs(pb_src, exist_ok=True)
        with open(os.path.join(pb_src, "readme.txt"), "w") as handle:
            handle.write("ps1 test\n")
        with open(os.path.join(pb_src, "DATA.BIN"), "wb") as handle:
            handle.write(os.urandom(150000))
        pb_iso = os.path.join(tmp, "ps1.iso")
        subprocess.run(
            [registry.path("genisoimage"), "-quiet", "-o", pb_iso, "-V", "SPIELDISC1", "-iso-level", "3", pb_src],
            check=True,
            capture_output=True,
        )
        iso_bytes = bytearray(open(pb_iso, "rb").read())
        iso_bytes[16 * 2048 + 8 : 16 * 2048 + 19] = b"PLAYSTATION"
        sync = b"\x00" + b"\xff" * 10 + b"\x00"
        sub = b"\x00\x00\x08\x00" * 2
        frames = []
        for index in range(len(iso_bytes) // 2048):
            addr = bytes([0, (index + 150) // 75, (index + 150) % 75])
            frames.append(sync + addr + b"\x02" + sub + iso_bytes[index * 2048 : (index + 1) * 2048] + b"\x00" * 280)
        ps1_dir = os.path.join(tmp, "ps1")
        os.makedirs(ps1_dir, exist_ok=True)
        with open(os.path.join(ps1_dir, "game.bin"), "wb") as handle:
            handle.write(b"".join(frames))
        with open(os.path.join(ps1_dir, "game.cue"), "w") as handle:
            handle.write('FILE "game.bin" BINARY\n  TRACK 01 MODE2/2352\n    INDEX 01 00:00:00\n')
        cue_set = model.set_from_path(os.path.join(ps1_dir, "game.cue"))
        pbp_targets = {t.id for t, _ok, _r in pipeline.targets_for(cue_set, registry)}
        if "pbp" not in pbp_targets:
            print(f"FAIL: PBP-Ziel fehlt beim CUE-Set: {sorted(pbp_targets)}", file=sys.stderr)
            return 1
        pbp_plan = pipeline.plan(
            cue_set, pipeline.get_target("pbp"), {"out_dir": os.path.join(tmp, "pbpout"), "level": "1 (schnell)"}, registry
        )
        preview = pbp_plan.command_preview
        for needle in ("-l 1", "-x", "-f %FILENAME%"):
            if needle not in preview:
                print(f"FAIL: PBP-Aufruf ohne {needle!r}: {preview}", file=sys.stderr)
                return 1
        pbp_job = model.Job(pbp_plan)
        run_jobs(registry, [pbp_job])
        if pbp_job.status != model.STATUS_DONE:
            print(f"FAIL pbp: {pbp_job.status} {pbp_job.detail}", file=sys.stderr)
            return 1
        if "bytegleich" not in pbp_job.detail:
            print(f"FAIL: PBP nicht über den Rückweg geprüft: {pbp_job.detail}", file=sys.stderr)
            return 1
        if not os.path.isfile(pbp_plan.output):
            print(f"FAIL: PBP fehlt: {pbp_plan.output}", file=sys.stderr)
            return 1
        print(f"pbp ok: {pbp_job.detail}")

        # ---- PSP-Ordner: EBOOT.PBP im Spielordner ------------------------
        from retrosuite.core.pipeline import psp_folder_name
        from retrosuite.core.actions import disc_stem as _disc_stem

        if psp_folder_name(model.MediaSet(name="x", kind="chd", platform="ps1", files=[model.FileRef("/r/American Pool (Europe).chd", 1)])) != "American Pool (Europe)":
            print("FAIL: PSP-Ordnername für eine Disc", file=sys.stderr)
            return 1
        if psp_folder_name(model.MediaSet(name="x", kind="cue", platform="ps1", files=[model.FileRef("/r/Spiel (Disc 2).cue", 1)])) != "Spiel":
            print("FAIL: PSP-Ordnername ohne Disc-Angabe", file=sys.stderr)
            return 1
        bad = psp_folder_name(model.MediaSet(name="x", kind="chd", platform="ps1", files=[model.FileRef('/r/a:b*c?"d.e.chd', 1)]))
        if any(ch in bad for ch in ': *?"'):
            print(f"FAIL: Ordnername nicht bereinigt: {bad!r}", file=sys.stderr)
            return 1
        psp_plan = pipeline.plan(
            cue_set,
            pipeline.get_target("pbp"),
            {"out_dir": os.path.join(tmp, "pspout"), "psp_folder": True, "level": "1 (schnell)"},
            registry,
        )
        expected_dir = os.path.join(tmp, "pspout", _disc_stem(cue_set.primary)[0])
        if psp_plan.output != os.path.join(expected_dir, "EBOOT.PBP"):
            print(f"FAIL: PSP-Zielpfad {psp_plan.output}", file=sys.stderr)
            return 1
        labels = [step.label for step in psp_plan.steps]
        if "Als EBOOT.PBP benennen" not in labels or labels.index("Als EBOOT.PBP benennen") > labels.index("EBOOT-Titel setzen"):
            print(f"FAIL: PSP-Schritte {labels}", file=sys.stderr)
            return 1
        packer = [step for step in psp_plan.steps if step.label == "EBOOT schreiben"][0]
        if "-f" not in packer.argv or packer.argv[packer.argv.index("-f") + 1] != "EBOOT":
            print(f"FAIL: Packer-Aufruf ohne EBOOT-Namen {packer.argv}", file=sys.stderr)
            return 1
        psp_job = model.Job(psp_plan)
        run_jobs(registry, [psp_job])
        if psp_job.status != model.STATUS_DONE:
            print(f"FAIL psp pbp: {psp_job.status} {psp_job.detail}", file=sys.stderr)
            return 1
        if not os.path.isfile(psp_plan.output):
            print(f"FAIL: Datei heißt nicht EBOOT.PBP: {os.listdir(expected_dir)}", file=sys.stderr)
            return 1
        if os.path.basename(psp_plan.output) != "EBOOT.PBP":
            print(f"FAIL: Dateiname {os.path.basename(psp_plan.output)!r}", file=sys.stderr)
            return 1
        print(f"psp ordner ok: {os.path.relpath(psp_plan.output, tmp)} — {psp_job.detail}")

        # ---- PBP → ISO / CHD / Ordner, Ordner aus CHD und CUE ------------
        pbp_set_probe = model.set_from_path(pbp_plan.output)
        pbp_labels = [t.label for t, _ok, _r in pipeline.targets_for(pbp_set_probe, registry)]
        for needle in ("Konvertiere zu ISO", "Konvertiere zu CHD (CD)", "Konvertiere zu Ordner"):
            if needle not in pbp_labels:
                print(f"FAIL: PBP bietet {needle!r} nicht an: {pbp_labels}", file=sys.stderr)
                return 1
        iso_plan = pipeline.plan(
            pbp_set_probe, pipeline.get_target("pbp_iso"), {"out_dir": os.path.join(tmp, "pbp-iso")}, registry
        )
        if [step.label for step in iso_plan.steps] != ["EBOOT auspacken", "ISO schreiben", "ISO prüfen"]:
            print(f"FAIL: PBP→ISO-Schritte {[s.label for s in iso_plan.steps]}", file=sys.stderr)
            return 1
        iso_job = model.Job(iso_plan)
        run_jobs(registry, [iso_job])
        if iso_job.status != model.STATUS_DONE:
            print(f"FAIL pbp→iso: {iso_job.status} {iso_job.detail}", file=sys.stderr)
            return 1
        if iso_plan.staging and os.path.exists(iso_plan.staging):
            print(f"FAIL: Zwischenspeicher nicht aufgeräumt: {iso_plan.staging}", file=sys.stderr)
            return 1
        chd_plan = pipeline.plan(
            pbp_set_probe, pipeline.get_target("pbp_chd"), {"out_dir": os.path.join(tmp, "pbp-chd")}, registry
        )
        chd_job = model.Job(chd_plan)
        run_jobs(registry, [chd_job])
        if chd_job.status != model.STATUS_DONE or "SHA1 ok" not in chd_job.detail:
            print(f"FAIL pbp→chd: {chd_job.status} {chd_job.detail}", file=sys.stderr)
            return 1
        header = detect.chd_header(chd_plan.output) or {}
        if header.get("type") != "cd":
            print(f"FAIL: PBP→CHD ergab {header.get('type')}", file=sys.stderr)
            return 1
        folder_plan = pipeline.plan(
            pbp_set_probe, pipeline.get_target("files"), {"out_dir": os.path.join(tmp, "pbp-files")}, registry
        )
        folder_job = model.Job(folder_plan)
        run_jobs(registry, [folder_job])
        if folder_job.status != model.STATUS_DONE or "Größen stimmen" not in folder_job.detail:
            print(f"FAIL pbp→ordner: {folder_job.status} {folder_job.detail}", file=sys.stderr)
            return 1
        if not os.path.isdir(folder_plan.output) or not os.listdir(folder_plan.output):
            print("FAIL: Ordner leer", file=sys.stderr)
            return 1
        print(f"pbp ziele ok: {iso_job.detail} · {chd_job.detail} · {folder_job.detail}")
        for probe_set, label in ((model.set_from_path(cd_chd_plan.output), "CHD"), (cue_set, "CUE")):
            plan_folder = pipeline.plan(
                probe_set, pipeline.get_target("files"), {"out_dir": os.path.join(tmp, "files-" + label)}, registry
            )
            job_folder = model.Job(plan_folder)
            run_jobs(registry, [job_folder])
            if job_folder.status != model.STATUS_DONE:
                print(f"FAIL {label}→Ordner: {job_folder.status} {job_folder.detail}", file=sys.stderr)
                return 1
            print(f"{label}→Ordner ok: {job_folder.detail}")

        # ---- Mehrfach-Disc: ein EBOOT aus einer M3U --------------------
        # Zweite Disc braucht ein eigenes Image (eine abgeschnittene Kopie der
        # ersten hat eine falsche PVD-Größe und PSXPackager füllt sie auf)
        disc2_src = os.path.join(tmp, "ps1data2")
        os.makedirs(disc2_src, exist_ok=True)
        with open(os.path.join(disc2_src, "readme.txt"), "w") as handle:
            handle.write("disc 2\n")
        disc2_iso = os.path.join(tmp, "ps1b.iso")
        subprocess.run(
            [registry.path("genisoimage"), "-quiet", "-o", disc2_iso, "-V", "SPIELDISC2", "-iso-level", "3", disc2_src],
            check=True,
            capture_output=True,
        )
        iso2 = bytearray(open(disc2_iso, "rb").read())
        iso2[16 * 2048 + 8 : 16 * 2048 + 19] = b"PLAYSTATION"
        frames2 = []
        for index in range(len(iso2) // 2048):
            addr = bytes([0, (index + 150) // 75, (index + 150) % 75])
            frames2.append(sync + addr + b"\x02" + sub + iso2[index * 2048 : (index + 1) * 2048] + b"\x00" * 280)
        with open(os.path.join(ps1_dir, "game2.bin"), "wb") as handle:
            handle.write(b"".join(frames2))
        with open(os.path.join(ps1_dir, "game2.cue"), "w") as handle:
            handle.write('FILE "game2.bin" BINARY\n  TRACK 01 MODE2/2352\n    INDEX 01 00:00:00\n')
        m3u_path = os.path.join(ps1_dir, "Spiel.m3u")
        with open(m3u_path, "w") as handle:
            handle.write("game.cue\ngame2.cue\n")
        m3u_set = model.set_from_path(m3u_path)
        if m3u_set.kind != "m3u" or m3u_set.platform != "ps1":
            print(f"FAIL: M3U-Erkennung {m3u_set.kind}/{m3u_set.platform}", file=sys.stderr)
            return 1
        m3u_targets = [t.id for t, _ok, _r in pipeline.targets_for(m3u_set, registry)]
        if m3u_targets != ["files", "pbp"]:
            print(f"FAIL: M3U-Ziele {m3u_targets} (erwartet files und pbp)", file=sys.stderr)
            return 1
        multi_plan = pipeline.plan(
            m3u_set, pipeline.get_target("pbp"), {"out_dir": os.path.join(tmp, "pbpmulti")}, registry
        )
        multi_job = model.Job(multi_plan)
        run_jobs(registry, [multi_job])
        if multi_job.status != model.STATUS_DONE:
            print(f"FAIL pbp multi: {multi_job.status} {multi_job.detail}", file=sys.stderr)
            return 1
        multi_back = pipeline.plan(
            model.set_from_path(multi_plan.output),
            pipeline.get_target("pbp_extract"),
            {"out_dir": os.path.join(tmp, "pbpmultiback")},
            registry,
        )
        multi_back_job = model.Job(multi_back)
        run_jobs(registry, [multi_back_job])
        if multi_back_job.status != model.STATUS_DONE or "2 CUE" not in multi_back_job.detail:
            print(f"FAIL pbp multi extract: {multi_back_job.status} {multi_back_job.detail}", file=sys.stderr)
            return 1
        names = sorted(os.listdir(multi_back.output))
        if not any("Disc 1" in name for name in names) or not any("Disc 2" in name for name in names):
            print(f"FAIL: Disc-Namen nach dem Auspacken: {names}", file=sys.stderr)
            return 1
        print(f"pbp multi ok: {multi_job.detail} → {multi_back_job.detail}")

        # ---- EBOOT-Titel: Disc 1 statt letzter Disc --------------------
        from retrosuite.core import pbp as pbp_mod

        auto_title = pbp_mod.title(multi_plan.output)
        # PSXPackager setzt den Titel der letzten Disc; wir wollen Disc 1
        if auto_title != "SPIELDISC1":
            print(f"FAIL: EBOOT-Titel automatisch {auto_title!r} (erwartet 'SPIELDISC1')", file=sys.stderr)
            return 1
        titled_plan = pipeline.plan(
            m3u_set,
            pipeline.get_target("pbp"),
            {"out_dir": os.path.join(tmp, "pbptitle"), "title": "Mein eigener Titel"},
            registry,
        )
        if [step.label for step in titled_plan.steps][1] != "EBOOT-Titel setzen":
            print(f"FAIL: Titelschritt fehlt: {[s.label for s in titled_plan.steps]}", file=sys.stderr)
            return 1
        titled_job = model.Job(titled_plan)
        run_jobs(registry, [titled_job])
        if titled_job.status != model.STATUS_DONE:
            print(f"FAIL pbp title: {titled_job.status} {titled_job.detail}", file=sys.stderr)
            return 1
        if pbp_mod.title(titled_plan.output) != "Mein eigener Titel":
            print(f"FAIL: Titel nicht gesetzt: {pbp_mod.title(titled_plan.output)!r}", file=sys.stderr)
            return 1
        # Neubau-Pfad: Titel länger als das SFO-Feld, PSAR darf sich nicht ändern
        long_title = "S" * 300
        before_sections = pbp_mod._sections(open(titled_plan.output, "rb").read())
        if pbp_mod.set_title(titled_plan.output, long_title) is None:
            print("FAIL: langer Titel nicht setzbar", file=sys.stderr)
            return 1
        after_sections = pbp_mod._sections(open(titled_plan.output, "rb").read())
        if pbp_mod.title(titled_plan.output) != long_title:
            print("FAIL: langer Titel nicht lesbar", file=sys.stderr)
            return 1
        if before_sections[7][1] != after_sections[7][1]:
            print("FAIL: DATA.PSAR beim Titel-Neubau verändert", file=sys.stderr)
            return 1
        print(f"pbp titel ok: auto {auto_title!r}, eigener Titel, langer Titel (Neubau, PSAR unverändert)")

        # M3U aus CHDs darf nur die Kette anbieten, nicht den direkten Weg
        chd_m3u = os.path.join(tmp, "chds.m3u")
        with open(chd_m3u, "w") as handle:
            handle.write("/x/Spiel (Disc 1).chd\n/x/Spiel (Disc 2).chd\n")
        chd_set_probe = model.MediaSet(
            name="chds",
            kind="m3u",
            platform="ps1",
            files=[model.FileRef(chd_m3u, 10), model.FileRef("/x/Spiel (Disc 1).chd", 1), model.FileRef("/x/Spiel (Disc 2).chd", 1)],
        )
        chd_targets = [t.id for t, _ok, _r in pipeline.targets_for(chd_set_probe, registry)]
        for needed in ("pbp_from_chd", "chd_extract_cd", "files"):
            if needed not in chd_targets:
                print(f"FAIL: M3U-aus-CHD ohne {needed}: {chd_targets}", file=sys.stderr)
                return 1
        # Ein Auftrag je Disc, Ziel neben der Playlist
        for target_id in ("chd_extract_cd", "files"):
            split = pipeline.plans_for(
                chd_set_probe,
                pipeline.get_target(target_id),
                {"out_dir": os.path.join(tmp, "m3u-" + target_id)},
                registry,
            )
            if len(split) != 2:
                print(f"FAIL: {target_id} wurde nicht zerlegt: {len(split)}", file=sys.stderr)
                return 1
            names = sorted(os.path.basename(plan.output) for plan in split)
            if names != ["Spiel (Disc 1).cue", "Spiel (Disc 2).cue"] and names != [
                "Spiel (Disc 1)",
                "Spiel (Disc 2)",
            ]:
                print(f"FAIL: {target_id} Zielnamen {names}", file=sys.stderr)
                return 1
        print(f"pbp m3u-aus-chd ok: {chd_targets} (je Disc zerlegt)")

        # EBOOT zurück zu CUE/BIN
        pbp_set = model.set_from_path(pbp_plan.output)
        if pbp_set.kind != "pbp":
            print(f"FAIL: PBP nicht erkannt: {pbp_set.kind}", file=sys.stderr)
            return 1
        if pbp_set.platform != "ps1":
            print(f"FAIL: PBP-Plattform {pbp_set.platform} ({pbp_set.detection.note!r})", file=sys.stderr)
            return 1
        if "Disc-Kennung" not in pbp_set.detection.note:
            print(f"FAIL: PBP-Notiz ohne Kennung: {pbp_set.detection.note!r}", file=sys.stderr)
            return 1
        print(f"pbp plattform ok: {pbp_set.detection.note}")
        back_cue = pipeline.plan(
            pbp_set, pipeline.get_target("pbp_extract"), {"out_dir": os.path.join(tmp, "pbpback")}, registry
        )
        back_cue_job = model.Job(back_cue)
        run_jobs(registry, [back_cue_job])
        if back_cue_job.status != model.STATUS_DONE:
            print(f"FAIL pbp extract: {back_cue_job.status} {back_cue_job.detail}", file=sys.stderr)
            return 1
        if "PlayStation" not in back_cue_job.detail:
            print(f"FAIL: ausgepackte Disc nicht erkannt: {back_cue_job.detail}", file=sys.stderr)
            return 1
        print(f"pbp extract ok: {back_cue_job.detail}")

        # ---- CSO/ZSO: packen, prüfen, zurück nach ISO -------------------
        from retrosuite.core import cso as cso_mod

        cso_src = os.path.join(tmp, "cso-src")
        os.makedirs(os.path.join(cso_src, "data"), exist_ok=True)
        with open(os.path.join(cso_src, "data", "text.dat"), "w") as handle:
            handle.write("Retro Suite CSO Test\n" * 40000)
        with open(os.path.join(cso_src, "data", "blob.bin"), "wb") as handle:
            handle.write(os.urandom(512 * 1024))
        cso_iso = os.path.join(tmp, "cso-test.iso")
        subprocess.run(
            [registry.path("genisoimage"), "-quiet", "-o", cso_iso, "-V", "CSOTEST", "-iso-level", "3", cso_src],
            check=True,
        )
        iso_bytes = open(cso_iso, "rb").read()
        direct_labels = [
            t.label for t, _ok, _r in pipeline.targets_for(model.set_from_path(cso_iso), registry)
        ]
        if direct_labels.count("Konvertiere zu CSO/ZSO") != 1:
            print(f"FAIL: ISO-Karten {direct_labels}", file=sys.stderr)
            return 1
        for target_id, level, expected_magic, fmt in (
            ("cso", "Schnell (kürzeste Laufzeit)", "CISO", "CSO (Deflate, überall lesbar)"),
            ("zso", "Schnell (kürzeste Laufzeit)", "ZISO", "ZSO (LZ4, auf der PSP schneller)"),
        ):
            pack_plan = pipeline.plan(
                model.set_from_path(cso_iso),
                pipeline.get_target("cso"),
                {"out_dir": os.path.join(tmp, "cso-" + target_id), "level": level, "format": fmt},
                registry,
            )
            if not pack_plan.output.endswith("." + target_id):
                print(f"FAIL: Zielname {pack_plan.output} (erwartet .{target_id})", file=sys.stderr)
                return 1
            if [step.label for step in pack_plan.steps] != ["Image packen", "Inhalt prüfen"]:
                print(f"FAIL: CSO-Schritte {[s.label for s in pack_plan.steps]}", file=sys.stderr)
                return 1
            pack_job = model.Job(pack_plan)
            run_jobs(registry, [pack_job])
            if pack_job.status != model.STATUS_DONE or "bytegleich" not in pack_job.detail:
                print(f"FAIL {target_id}: {pack_job.status} {pack_job.detail}", file=sys.stderr)
                return 1
            header = cso_mod.header_of(pack_plan.output) or {}
            if header.get("magic") != expected_magic:
                print(f"FAIL: {target_id} hat Magic {header.get('magic')!r}", file=sys.stderr)
                return 1
            # eigener Reader: Sektor 16 muss die ISO-Vorlage liefern
            reader = cso_mod.make_reader(pack_plan.output)
            if reader.read(16, 1) != iso_bytes[16 * 2048 : 17 * 2048]:
                print(f"FAIL: {target_id}-Reader liest Sektor 16 falsch", file=sys.stderr)
                return 1
            detected = detect.sniff_file(pack_plan.output)
            if detected.kind != target_id:
                print(f"FAIL: {target_id} nicht erkannt: {detected.kind}", file=sys.stderr)
                return 1
            unpack_plan = pipeline.plan(
                model.set_from_path(pack_plan.output),
                pipeline.get_target("cso_extract"),
                {"out_dir": os.path.join(tmp, "cso-back-" + target_id)},
                registry,
            )
            unpack_job = model.Job(unpack_plan)
            run_jobs(registry, [unpack_job])
            if unpack_job.status != model.STATUS_DONE:
                print(f"FAIL {target_id} zurück: {unpack_job.status} {unpack_job.detail}", file=sys.stderr)
                return 1
            if hashlib.sha1(open(unpack_plan.output, "rb").read()).hexdigest() != hashlib.sha1(iso_bytes).hexdigest():
                print(f"FAIL: ISO aus {target_id} nicht bytegleich", file=sys.stderr)
                return 1
            print(f"{target_id} ok: {pack_job.detail} → {unpack_job.detail}")
        # GVFS-Quelle: maxcso liest über FUSE zu langsam, also erst in den Cache
        fuse_set = model.MediaSet(
            name="fuse",
            kind="iso9660",
            platform="ps2",
            files=[model.FileRef("/run/user/1000/gvfs/smb-share:server=nas,share=roms/game.iso", 1000)],
            uid="fusetest",
        )
        fuse_plan = pipeline.plan(fuse_set, pipeline.get_target("cso"), {}, registry)
        if [step.label for step in fuse_plan.steps][:1] != ["Quelle in den Cache kopieren"]:
            print(f"FAIL: GVFS-Quelle ohne Zwischenspeicher: {[s.label for s in fuse_plan.steps]}", file=sys.stderr)
            return 1
        if not fuse_plan.staging or "/gvfs/" in fuse_plan.staging or fuse_plan.staging not in fuse_plan.cleanup:
            print(f"FAIL: Zwischenspeicher {fuse_plan.staging!r} / {fuse_plan.cleanup}", file=sys.stderr)
            return 1
        print(f"cso gvfs ok: {[s.label for s in fuse_plan.steps]} → Cache {os.path.basename(fuse_plan.staging)}")

        # Kette CHD → EBOOT planen (chdman zwischenschalten, Ordner aufräumen)
        fake_chd = model.MediaSet(
            name="x", kind="chd", platform="ps1", files=[model.FileRef(os.path.join(tmp, "fake.chd"), 1)]
        )
        fake_chd.detection = detect.Detection("chd", layout="cd")
        chain = pipeline.plan(
            fake_chd, pipeline.get_target("pbp_from_chd"), {"out_dir": tmp}, registry
        )
        labels = [step.label for step in chain.steps]
        if labels[:2] != ["CUE/BIN aus CHD schreiben", "Quell-CHD prüfen"] or len(chain.steps) != 5:
            print(f"FAIL: PBP-Kette falsch: {labels}", file=sys.stderr)
            return 1
        if "EBOOT-Titel setzen" not in labels:
            print(f"FAIL: PBP-Kette falsch: {labels}", file=sys.stderr)
            return 1
        if not chain.staging or chain.staging not in chain.cleanup:
            print(f"FAIL: Zwischenordner nicht als Aufräumziel vermerkt: {chain.cleanup}", file=sys.stderr)
            return 1
        if chain.steps[1].verify_tool != "chdman":
            print(f"FAIL: Quell-CHD-Prüfung ohne chdman: {chain.steps[1]}", file=sys.stderr)
            return 1
        print(f"pbp kette ok: {labels}, Aufräumen {len(chain.cleanup)} Ordner")

    # ---- Xbox vs Xbox 360 ----------------------------------------------
    x360_dir = os.path.join(tmp, "Shooter360")
    os.makedirs(x360_dir, exist_ok=True)
    with open(os.path.join(x360_dir, "default.xex"), "wb") as handle:
        handle.write(b"XEX2" + os.urandom(64))
    x360_plan = pipeline.plan(model.set_from_path(x360_dir), create_target, {}, registry)
    x360_job = model.Job(x360_plan)
    run_jobs(registry, [x360_job])
    if x360_job.status != model.STATUS_DONE:
        print(f"FAIL create 360: {x360_job.status} {x360_job.detail}", file=sys.stderr)
        return 1
    x360_set = model.set_from_path(x360_plan.output)
    if x360_set.platform != "xbox360":
        print(f"FAIL: 360 detection {x360_set.detection}", file=sys.stderr)
        return 1
    x360_targets = {target.id for target, usable, _reason in pipeline.targets_for(x360_set, registry)}
    if "rewrite" not in x360_targets:
        print(f"FAIL: rewrite fehlt für Xbox 360 ({x360_targets})", file=sys.stderr)
        return 1
    print(f"platform ok: {x360_set.platform_label} → {sorted(x360_targets)} (kein Neuschreiben)")

    # ---- Inhalt ansehen (ohne Entpacken) ---------------------------------
    from retrosuite.core import inspect as inspect_mod

    ins_dir = os.path.join(tmp, "inspect-src")
    os.makedirs(os.path.join(ins_dir, "sub", "deep"), exist_ok=True)
    with open(os.path.join(ins_dir, "a.txt"), "w") as handle:
        handle.write("hallo\n")
    with open(os.path.join(ins_dir, "sub", "b.bin"), "wb") as handle:
        handle.write(os.urandom(5000))
    with open(os.path.join(ins_dir, "sub", "deep", "c.bin"), "wb") as handle:
        handle.write(os.urandom(200000))
    ins_iso = os.path.join(tmp, "inspect.iso")
    subprocess.run(
        [registry.path("genisoimage"), "-quiet", "-R", "-J", "-V", "INSPECT", "-iso-level", "3",
         "-o", ins_iso, ins_dir],
        check=True,
    )
    expected = {"a.txt": 6, "sub/b.bin": 5000, "sub/deep/c.bin": 200000}
    ins_listing = inspect_mod.listing_for(ins_iso, registry)
    got = {entry.path: entry.size for entry in ins_listing.entries if not entry.is_dir}
    if got != expected:
        print(f"FAIL: Inhalt ISO {got} (erwartet {expected})", file=sys.stderr)
        return 1
    dirs = {entry.path for entry in ins_listing.entries if entry.is_dir}
    if dirs != {"sub/", "sub/deep/"}:
        print(f"FAIL: Ordner im ISO {dirs}", file=sys.stderr)
        return 1
    if ins_listing.info.get("level") != "Rock Ridge" or ins_listing.info.get("volume_label") != "INSPECT":
        print(f"FAIL: Kopfdaten ISO {ins_listing.info}", file=sys.stderr)
        return 1
    if ins_listing.total_bytes != 205006 or ins_listing.files != 3 or ins_listing.folders != 2:
        print(
            f"FAIL: Summen {ins_listing.files}/{ins_listing.folders}/{ins_listing.total_bytes}",
            file=sys.stderr,
        )
        return 1
    # dasselbe aus dem CSO und aus dem CHD
    ins_cso = os.path.join(tmp, "inspect.cso")
    subprocess.run(
        [registry.path("maxcso"), "--quiet", "--fast", ins_iso, "-o", ins_cso],
        check=True,
    )
    cso_listing = inspect_mod.listing_for(ins_cso, registry)
    if {entry.path: entry.size for entry in cso_listing.entries if not entry.is_dir} != expected:
        print(f"FAIL: Inhalt CSO {[e.path for e in cso_listing.entries]}", file=sys.stderr)
        return 1
    ins_cue = os.path.join(tmp, "inspect.cue")
    with open(ins_cue, "w") as handle:
        handle.write('FILE "inspect.iso" BINARY\n  TRACK 01 MODE1/2048\n    INDEX 01 00:00:00\n')
    ins_chd = os.path.join(tmp, "inspect.chd")
    subprocess.run(
        [registry.path("chdman"), "createcd", "-i", ins_cue, "-o", ins_chd, "-f"],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=tools.child_env(),
    )
    chd_listing = inspect_mod.listing_for(ins_chd, registry)
    if {entry.path: entry.size for entry in chd_listing.entries if not entry.is_dir} != expected:
        print(f"FAIL: Inhalt CHD {[e.path for e in chd_listing.entries]}", file=sys.stderr)
        return 1
    if chd_listing.info.get("unit") != 2448:
        print(f"FAIL: CHD-Kopfdaten {chd_listing.info}", file=sys.stderr)
        return 1
    # Ordner aus dem Dateisystem
    folder_listing = inspect_mod.listing_for(ins_dir, registry)
    if {entry.path: entry.size for entry in folder_listing.entries if not entry.is_dir} != expected:
        print("FAIL: Inhalt Ordner", file=sys.stderr)
        return 1
    print(
        f"inhalt ok: ISO/CSO/CHD/Ordner {len(ins_listing.entries)} Einträge, "
        f"{ins_listing.info['level']}, {model.human_size(ins_listing.total_bytes)}"
    )
    # ehrliche Meldungen für Formate, die nicht auflisten können
    rvz_stub = os.path.join(tmp, "stub.rvz")
    with open(rvz_stub, "wb") as handle:
        handle.write(b"RVZ\x01\x00\x00\x00" + b"\x00" * 56)
    rvz_probe = inspect_mod.listing_for(rvz_stub, registry)
    if "RVZ" not in rvz_probe.note or rvz_probe.entries:
        print(f"FAIL: RVZ-Meldung {rvz_probe.note!r}", file=sys.stderr)
        return 1
    print(f"inhalt rvz ok: {rvz_probe.note[:64]}")
    # PBP: Titel aus der SFO, Baum erst nach dem Auspacken
    pbp_probe = inspect_mod.listing_for(pbp_plan.output, registry)
    if "gepackt" not in pbp_probe.note or not pbp_probe.info.get("eintrag"):
        print(f"FAIL: PBP-Inhalt {pbp_probe.info} / {pbp_probe.note!r}", file=sys.stderr)
        return 1
    if "DATA.PSAR" not in (pbp_probe.info.get("sektionen") or ""):
        print(f"FAIL: PBP-Sektionen {pbp_probe.info.get('sektionen')!r}", file=sys.stderr)
        return 1
    print(f"inhalt pbp ok: {pbp_probe.info.get('eintrag')!r}, {pbp_probe.info.get('sektionen', '')[:44]}")
    # Textdokument für den Button "Inhalt ansehen"
    doc_target = os.path.join(tmp, "inhalt-doc.txt")
    inspect_mod.write_text(ins_listing, ins_iso, doc_target)
    doc = open(doc_target, encoding="utf-8").read()
    for needle in ("Inhalt:", "Dateisystem: Rock Ridge", "Volume-Label: INSPECT", "Name\tGröße\tBytes\tDatum"):
        if needle not in doc:
            print(f"FAIL: Textdokument ohne {needle!r}:\n{doc[:400]}", file=sys.stderr)
            return 1
    for path in ("a.txt", "sub/", "b.bin", "deep/", "c.bin"):
        if path not in doc:
            print(f"FAIL: {path} fehlt im Textdokument", file=sys.stderr)
            return 1
    for exact in ("\t200000\t", "\t5000\t", "200.2 KB"):
        if exact not in doc:
            print(f"FAIL: {exact!r} fehlt im Textdokument", file=sys.stderr)
            return 1
    print(f"inhalt text ok: {len(doc.splitlines())} Zeilen, {os.path.getsize(doc_target)} Bytes")

    # ---- Trockenlauf: preflight legt nichts an -------------------------
    dry_out = os.path.join(tmp, "trocken", "tief", "ziel")
    dry_plan = pipeline.plan(
        model.set_from_path(ins_iso),
        pipeline.get_target("chd_dvd"),
        {"out_dir": dry_out},
        registry,
    )
    pipeline.preflight(dry_plan, registry, dry=True)
    if dry_plan.blocked:
        print(f"FAIL: Trockenlauf blockiert: {dry_plan.blocked}", file=sys.stderr)
        return 1
    if os.path.exists(dry_out):
        print(f"FAIL: Trockenlauf hat {dry_out} angelegt", file=sys.stderr)
        return 1
    # ... ein echter Lauf legt den Ordner an
    pipeline.preflight(dry_plan, registry)
    if not os.path.isdir(dry_out):
        print(f"FAIL: echter Preflight legt {dry_out} nicht an", file=sys.stderr)
        return 1
    # Blockierter Fall wird im Trockenlauf gemeldet (Ziel existiert schon als Datei)
    blocker = os.path.join(tmp, "blocker.iso")
    open(blocker, "wb").write(b"x")
    blocked_plan = pipeline.plan(
        model.set_from_path(ins_iso),
        pipeline.get_target("chd_dvd"),
        {"out_dir": tmp},
        registry,
    )
    blocked_plan.output = blocker
    pipeline.preflight(blocked_plan, registry, dry=True)
    if not blocked_plan.blocked and not blocked_plan.warnings:
        print("FAIL: Trockenlauf meldet vorhandenes Ziel nicht", file=sys.stderr)
        return 1
    print(
        f"trockenlauf ok: nichts angelegt, echter Lauf legt an, Zielkonflikt gemeldet "
        f"({(blocked_plan.warnings or [blocked_plan.blocked])[0][:50]})"
    )

    # ---- Journal: eine Zeile je Auftrag, lesbare Übersicht --------------
    from retrosuite.core import journal as journal_mod

    journal_file = journal_mod.journal_path()
    if os.path.exists(journal_file):
        os.unlink(journal_file)
    small_dir = os.path.join(tmp, "journalwork")
    token = b"JOURNAL-PROBE"
    with open(os.path.join(small_dir, "game.iso") if os.path.isdir(small_dir) else os.devnull, "wb") as handle:
        handle.write(token)
    os.makedirs(small_dir, exist_ok=True)
    probe_iso = os.path.join(small_dir, "probe.iso")
    subprocess.run(
        [registry.path("xorriso"), "-as", "mkisofs", "-o", probe_iso, "-V", "JPROBE", small_dir],
        check=True,
        capture_output=True,
        env=tools.child_env(),
    )
    j_plan = pipeline.plan(
        model.set_from_path(probe_iso),
        pipeline.get_target("chd_dvd"),
        {"out_dir": os.path.join(tmp, "jchd")},
        registry,
    )
    pipeline.preflight(j_plan, registry)
    j_job = model.Job(j_plan)
    run_jobs(registry, [j_job])
    if j_job.status != "Fertig":
        print(f"FAIL: Journal-Lauf {j_job.status}: {j_job.detail}", file=sys.stderr)
        return 1
    entries = journal_mod.read()
    if not entries:
        print("FAIL: Journal leer", file=sys.stderr)
        return 1
    last = entries[-1]
    for key in ("zeit", "status", "satz", "ziel", "quellen", "ausgabe", "bytes", "duration" if False else "dauer"):
        if key not in last:
            print(f"FAIL: Journal ohne {key}: {last}", file=sys.stderr)
            return 1
    if last["status"] != "Fertig" or last["ausgabe"] != j_plan.output:
        print(f"FAIL: Journal-Eintrag falsch: {last}", file=sys.stderr)
        return 1
    if "sha1" in last:
        print(f"FAIL: Journal enthält noch eine Prüfsumme: {last.get('sha1')!r}", file=sys.stderr)
        return 1
    if last["bytes"] != os.path.getsize(j_plan.output):
        print(f"FAIL: Journal-Größe {last['bytes']}", file=sys.stderr)
        return 1
    if last["ziel_id"] != "chd_dvd" or probe_iso not in last["quellen"]:
        print(f"FAIL: Journal-Quelle/Ziel falsch: {last}", file=sys.stderr)
        return 1
    doc = journal_mod.write_text()
    text = open(doc, encoding="utf-8").read()
    if "Verlauf" not in text or "Fertig" not in text or os.path.basename(j_plan.output) not in text:
        print(f"FAIL: Verlaufsdokument unklar:\n{text[:300]}", file=sys.stderr)
        return 1
    if not last.get("optionen"):
        print(f"FAIL: Journal ohne Optionen (fürs Fortsetzen): {last}", file=sys.stderr)
        return 1
    runs = journal_mod.last_runs()
    if runs.get(probe_iso, {}).get("ziel_id") != "chd_dvd":
        print(f"FAIL: last_runs kennt die Quelle nicht: {list(runs)[:2]}", file=sys.stderr)
        return 1
    if runs[probe_iso]["optionen"].get("out_dir") != os.path.join(tmp, "jchd"):
        print(f"FAIL: Optionen im Verlauf falsch: {runs[probe_iso]['optionen']}", file=sys.stderr)
        return 1
    done = journal_mod.completed_sources()
    if probe_iso not in done:
        print("FAIL: completed_sources kennt die Quelle nicht", file=sys.stderr)
        return 1
    print(
        f"journal ok: {last['ziel']} → {os.path.basename(last['ausgabe'])}, {last['bytes']} Bytes, "
        f"{len(text.splitlines())} Zeilen Übersicht"
    )

    # ---- Amiga CD32: Kennung, rohe BIN, CUE erzeugen --------------------
    cd32_dir = os.path.join(tmp, "cd32")
    os.makedirs(cd32_dir, exist_ok=True)
    with open(os.path.join(cd32_dir, "lesen.txt"), "w") as handle:
        handle.write("Amiga CD32 Test")
    cd32_iso = os.path.join(cd32_dir, "game.iso")
    subprocess.run(
        [
            registry.path("genisoimage"), "-quiet", "-o", cd32_iso,
            "-V", "CD32TEST", "-sysid", "CDTV", os.path.join(cd32_dir),
        ],
        check=True,
        capture_output=True,
    )
    cd32_set = model.set_from_path(cd32_iso)
    if cd32_set.platform != "cd32":
        print(f"FAIL: CD32 nicht erkannt: {cd32_set.platform} ({cd32_set.detection.note!r})", file=sys.stderr)
        return 1
    if "CDTV" not in cd32_set.detection.note:
        print(f"FAIL: CD32-Notiz ohne Kennung: {cd32_set.detection.note!r}", file=sys.stderr)
        return 1
    # Rohe 2352-BIN aus dem ISO bauen (MODE1) und ohne CUE erkennen
    from retrosuite.core import sector as sector_mod2

    raw_bin = os.path.join(cd32_dir, "game.bin")
    data = open(cd32_iso, "rb").read()
    frames = len(data) // 2048
    with open(raw_bin, "wb") as handle:
        for lba in range(frames):
            handle.write(sector_mod2.mode1(data[lba * 2048 : (lba + 1) * 2048], lba))
    raw_set = model.set_from_path(raw_bin)
    if raw_set.kind != "bin":
        print(f"FAIL: rohe BIN nicht erkannt: {raw_set.kind}", file=sys.stderr)
        return 1
    if raw_set.platform != "cd32":
        print(f"FAIL: BIN-Plattform: {raw_set.platform} ({raw_set.detection.note!r})", file=sys.stderr)
        return 1
    # CUE/BIN <-> ISO in beiden Richtungen (CD32)
    iso_ids = {t.id for t, _ok, _r in pipeline.targets_for(cd32_set, registry)}
    if "iso_cue" not in iso_ids:
        print(f"FAIL: CD32-ISO ohne Ziel 'CUE + BIN': {sorted(iso_ids)}", file=sys.stderr)
        return 1
    iso_plan = pipeline.plan(cd32_set, pipeline.get_target("iso_cue"), {"out_dir": os.path.join(tmp, "back")}, registry)
    pipeline.preflight(iso_plan, registry)
    if iso_plan.blocked:
        print(f"FAIL: CUE+BIN-Plan blockiert: {iso_plan.blocked}", file=sys.stderr)
        return 1
    iso_job = model.Job(iso_plan)
    run_jobs(registry, [iso_job])
    if iso_job.status != "Fertig":
        print(f"FAIL: ISO->CUE+BIN {iso_job.status}: {iso_job.detail}", file=sys.stderr)
        return 1
    if "cue_iso" in {t.id for t, _ok, _r in pipeline.targets_for(back_set, registry)}:
        print("FAIL: Karte 'Konvertiere zu ISO' sollte weg sein", file=sys.stderr)
        return 1
    raw_bin2 = os.path.join(os.path.dirname(iso_plan.output), "game.bin")
    if not os.path.isfile(raw_bin2):
        print("FAIL: BIN zur CUE fehlt", file=sys.stderr)
        return 1
    iso_bytes = open(cd32_iso, "rb").read()
    with open(raw_bin2, "rb") as handle:
        for lba in (0, 7, 40):
            handle.seek(lba * 2352)
            block = handle.read(2352)
            if block[16:2064] != iso_bytes[lba * 2048 : (lba + 1) * 2048]:
                print(f"FAIL: Sektor {lba} weicht von der ISO ab", file=sys.stderr)
                return 1
    print(
        f"cd32 iso ok: ISO -> CUE+BIN ({os.path.getsize(raw_bin2)} Bytes, MODE1/2352), "
        f"Nutzdaten gleich der ISO, Karte 'Konvertiere zu ISO' bewusst nicht vorhanden"
    )

    # Ohne Cuesheet gibt es bewusst keine Karte mehr — die Cuesheets werden
    # einmalig erzeugt, danach sind es normale CUE/BIN-Sätze.
    if "bin_cue" in {t.id for t, _ok, _r in pipeline.targets_for(raw_set, registry)}:
        print("FAIL: Karte 'Konvertiere zu CUE' ist wieder da", file=sys.stderr)
        return 1
    print(
        f"cd32 ok: system_id CDTV erkannt, rohe BIN als bin/cd32 ohne Karte "
        f"({raw_set.detection.note[:50]})"
    )

    # ---- Prüfsummen: vier Verfahren, Anzeige ohne Umbau ----------------
    from retrosuite.core import hashutil

    hash_dir = os.path.join(tmp, "hashes")
    os.makedirs(hash_dir, exist_ok=True)
    sample = os.path.join(hash_dir, "probe.bin")
    payload = bytes(range(256)) * 5000
    with open(sample, "wb") as handle:
        handle.write(payload)
    import hashlib as _hashlib
    import zlib as _zlib

    expected = {
        "SHA-1": _hashlib.sha1(payload).hexdigest(),
        "MD5": _hashlib.md5(payload).hexdigest(),
        "SHA-256": _hashlib.sha256(payload).hexdigest(),
        "CRC32": f"{_zlib.crc32(payload) & 0xFFFFFFFF:08x}",
    }
    entries = []
    for algorithm, digest in expected.items():
        got = hashutil.digest_file(sample, algorithm)
        if got != digest:
            print(f"FAIL: {algorithm} {got} statt {digest}", file=sys.stderr)
            return 1
        entries.append((sample, os.path.getsize(sample), got))
    if hashutil.digest_file(sample, "keine"):
        print("FAIL: 'keine' liefert eine Prüfsumme", file=sys.stderr)
        return 1
    # Textdokument für "Prüfsumme anzeigen"
    document = hashutil.write_report(entries, "SHA-256", sample)
    text = open(document, encoding="utf-8").read()
    if "Prüfsumme SHA-256" not in text or expected["SHA-256"] not in text or "probe.bin" not in text:
        print(f"FAIL: Prüfsummen-Dokument unklar:\n{text[:200]}", file=sys.stderr)
        return 1
    # Prüfung landet im Verlauf
    journal_mod.record_check([sample], "SHA-256", [(sample, os.path.getsize(sample), expected["SHA-256"])])
    journal_text = journal_mod.as_text(limit=5)
    if "SHA-256" not in journal_text or "Geprüft" not in journal_text:
        print(f"FAIL: Verlauf ohne Prüfsummen-Eintrag:\n{journal_text[:300]}", file=sys.stderr)
        return 1
    # ... die Prüfsumme ist aber keine Umbau-Option mehr
    with_option = [
        target.id for target in pipeline.TARGETS if any(o.key == "hash" for o in target.options)
    ]
    if with_option:
        print(f"FAIL: Ziele mit Prüfsummen-Option: {with_option[:4]}", file=sys.stderr)
        return 1
    print(
        f"pruefsummen ok: SHA-1/MD5/CRC32/SHA-256 stimmen, Dokument {os.path.basename(document)}, "
        f"Eintrag im Verlauf (Geprüft), keine Umbau-Option mehr"
    )

    # ---- CUE/GDI/M3U: prüfen, reparieren, sichern -----------------------
    from retrosuite.core import cueedit

    edit_dir = os.path.join(tmp, "cueedit")
    os.makedirs(edit_dir, exist_ok=True)
    with open(os.path.join(edit_dir, "Track01.bin"), "wb") as handle:
        handle.write(b"x" * 4096)
    cue_broken = os.path.join(edit_dir, "disc.cue")
    with open(cue_broken, "w", encoding="utf-8") as handle:
        handle.write('FILE "track01.bin" BINARY\n  TRACK 01 MODE1/2352\n')
    problems = cueedit.check(cue_broken)
    if not any(item.startswith("TRACK 01 ohne INDEX") for item in problems):
        print(f"FAIL: fehlender INDEX nicht gemeldet: {problems}", file=sys.stderr)
        return 1
    fixed, changes = cueedit.fix_paths(cue_broken, cueedit.read_text(cue_broken))
    if not any("Track01.bin" in item for item in changes):
        print(f"FAIL: Schreibweise nicht angepasst: {changes}", file=sys.stderr)
        return 1
    with open(cue_broken, "w", encoding="utf-8") as handle:
        handle.write(fixed + "    INDEX 01 00:00:00\n")
    if cueedit.check(cue_broken):
        print(f"FAIL: repariertes Cuesheet hat noch Probleme: {cueedit.check(cue_broken)}", file=sys.stderr)
        return 1
    ok, message = cueedit.save(cue_broken, cueedit.read_text(cue_broken))
    if not ok or not os.path.isfile(cue_broken + ".old"):
        print(f"FAIL: Sicherung beim Speichern fehlt: {message}", file=sys.stderr)
        return 1
    ok, message = cueedit.save(cue_broken, cueedit.read_text(cue_broken))
    if ok:
        print("FAIL: zweites Speichern überschreibt die Sicherung", file=sys.stderr)
        return 1
    # M3U: absoluter Pfad und Dublette werden geradezogen
    m3u_edit = os.path.join(edit_dir, "set.m3u")
    with open(m3u_edit, "w", encoding="utf-8") as handle:
        handle.write("/mnt/alt/disc.cue\ndisc.cue\ndisc.cue\n")
    m3u_problems = cueedit.check(m3u_edit)
    if not any("absoluter Pfad" in item for item in m3u_problems):
        print(f"FAIL: absoluter Pfad nicht gemeldet: {m3u_problems}", file=sys.stderr)
        return 1
    fixed_m3u, changes_m3u = cueedit.fix_paths(m3u_edit, cueedit.read_text(m3u_edit))
    if fixed_m3u.strip() != "disc.cue" or not any("doppelt" in item for item in changes_m3u):
        print(f"FAIL: M3U nicht repariert: {fixed_m3u!r} / {changes_m3u}", file=sys.stderr)
        return 1
    # GDI: Anzahl der Spuren gegen die Kopfzeile
    gdi_edit = os.path.join(edit_dir, "disc.gdi")
    with open(gdi_edit, "w", encoding="utf-8") as handle:
        handle.write("3\n1 0 4 2352 Track01.bin 0\n2 100 0 2352 Track02.raw 0\n")
    gdi_problems = cueedit.check(gdi_edit)
    if not any("kündigt 3 Spuren" in item for item in gdi_problems):
        print(f"FAIL: GDI-Anzahl nicht geprüft: {gdi_problems}", file=sys.stderr)
        return 1
    print(
        f"cueedit ok: INDEX/Anzahl/Pfade erkannt, Reparatur angewendet, Sicherung als .old, "
        f"zweites Speichern abgelehnt"
    )

    # ---- Profile: speichern, laden, anwenden ---------------------------
    from retrosuite.core import profiles as profiles_mod

    os.environ["RETROSUITE_PROFILES"] = os.path.join(tmp, "profiles.json")
    profiles_mod.PROFILES_PATH = os.environ["RETROSUITE_PROFILES"]
    if os.path.exists(profiles_mod.path()):
        os.unlink(profiles_mod.path())
    profiles_mod.upsert(
        {
            "name": "PS2 auf CHD",
            "target_id": "chd_dvd",
            "options": {"compression": "LZMA (kleinste)", "out_dir": "/mnt/nas-Media"},
            "platform": "ps2",
        }
    )
    profiles_mod.upsert(
        {
            "name": "Wii auf RVZ",
            "target_id": "rvz",
            "options": {"compression": "Zstandard 9 (kleiner)"},
            "platform": "wii",
        }
    )
    # gleicher Name ersetzt, nicht doppelt
    profiles_mod.upsert(
        {
            "name": "PS2 auf CHD",
            "target_id": "chd_dvd",
            "options": {"compression": "LZMA (kleinste)", "out_dir": "/mnt/nas-Transfer"},
            "platform": "ps2",
        }
    )
    geladen = profiles_mod.load()
    if len(geladen) != 2:
        print(f"FAIL: Profile doppelt oder fehlend: {[p['name'] for p in geladen]}", file=sys.stderr)
        return 1
    ps2_profile = next(p for p in geladen if p["name"] == "PS2 auf CHD")
    if ps2_profile["options"]["out_dir"] != "/mnt/nas-Transfer":
        print(f"FAIL: Profil nicht ersetzt: {ps2_profile}", file=sys.stderr)
        return 1
    if [p["name"] for p in profiles_mod.for_platform(geladen, "ps2")] != ["PS2 auf CHD"]:
        print(f"FAIL: Plattformfilter: {[p['name'] for p in profiles_mod.for_platform(geladen, 'ps2')]}", file=sys.stderr)
        return 1
    if [p["name"] for p in profiles_mod.for_platform(geladen, "dreamcast")] != []:
        print("FAIL: Profil gilt für fremde Plattform", file=sys.stderr)
        return 1
    profiles_mod.remove("Wii auf RVZ")
    if len(profiles_mod.load()) != 1:
        print("FAIL: Profil nicht gelöscht", file=sys.stderr)
        return 1
    raw = json.loads(open(profiles_mod.path(), encoding="utf-8").read())
    if not isinstance(raw, list) or raw[0]["name"] != "PS2 auf CHD":
        print(f"FAIL: Profildatei unlesbar: {raw}", file=sys.stderr)
        return 1
    print(f"profile ok: {len(raw)} Profil(e), Ersetzen/Löschen/Plattformfilter stimmen")

    # ---- Archiv: ZIP und 7z entpacken -----------------------------------
    sieben = registry.path("7z")
    if not sieben:
        print("FAIL: 7z fehlt (install.sh --tools 7z)", file=sys.stderr)
        return 1
    archiv_tmp = tempfile.mkdtemp(prefix="retrosuite-archiv-")
    try:
        quelle = os.path.join(archiv_tmp, "quelle")
        os.makedirs(os.path.join(quelle, "spiel"))
        with open(os.path.join(quelle, "spiel", "game.cue"), "w", encoding="utf-8") as fh:
            fh.write('FILE "game.bin" BINARY\n  TRACK 01 MODE1/2352\n    INDEX 01 00:00:00\n')
        with open(os.path.join(quelle, "spiel", "game.bin"), "wb") as fh:
            fh.write(bytes(range(256)) * 1200)
        with open(os.path.join(quelle, "liesmich.txt"), "w", encoding="utf-8") as fh:
            fh.write("Retro Suite\n")

        zip_pfad = os.path.join(archiv_tmp, "CD32 Spiel (Europe).zip")
        with zipfile.ZipFile(zip_pfad, "w", zipfile.ZIP_DEFLATED) as zf:
            for root, _dirs, namen in os.walk(quelle):
                for name in namen:
                    full = os.path.join(root, name)
                    zf.write(full, os.path.relpath(full, quelle))
        sz_pfad = os.path.join(archiv_tmp, "Probe.7z")
        bauen = subprocess.run(
            [sieben, "a", "-bso0", "-bsp0", sz_pfad, "."],
            cwd=quelle,
            capture_output=True,
            text=True,
            env=tools.child_env(),
        )
        if bauen.returncode != 0:
            print(f"FAIL: 7z-Archiv nicht gebaut: {(bauen.stderr or '')[-200:]}", file=sys.stderr)
            return 1

        # Mehrteiler-RAR: nur part01 ist ein eigener Satz
        teile = os.path.join(archiv_tmp, "teile")
        os.makedirs(teile)
        for name in ("Spiel.part01.rar", "Spiel.part02.rar", "Spiel.part03.rar", "einzeln.rar"):
            with open(os.path.join(teile, name), "wb") as fh:
                fh.write(b"Rar!\x1a\x07\x01\x00" + b"x" * 32)
        kandidaten = [os.path.basename(pfad) for pfad in model._image_candidates(teile)]
        if kandidaten != ["Spiel.part01.rar", "einzeln.rar"]:
            print(f"FAIL: Mehrteiler-RAR nicht zusammengefasst: {kandidaten}", file=sys.stderr)
            return 1

        for archiv in (zip_pfad, sz_pfad):
            satz = model.set_from_path(archiv)
            if satz.kind != "archive":
                print(f"FAIL: {archiv} erkannt als {satz.kind}", file=sys.stderr)
                return 1
            karten = [(t.id, t.label) for t, _ok, _why in pipeline.targets_for(satz, registry)]
            if karten != [("archive_extract", "Entpacken")]:
                print(f"FAIL: Karten für {os.path.basename(archiv)}: {karten}", file=sys.stderr)
                return 1
            ziel_root = os.path.join(archiv_tmp, "ziel")
            ziel = os.path.join(ziel_root, os.path.splitext(os.path.basename(archiv))[0])
            plan = pipeline.plan(satz, pipeline.get_target("archive_extract"), {"out_dir": ziel_root}, registry)
            pipeline.preflight(plan, registry)
            if plan.blocked:
                print(f"FAIL: Preflight blockiert ({os.path.basename(archiv)}): {plan.blocked}", file=sys.stderr)
                return 1
            zeilen = run_jobs(registry, [model.Job(plan)])
            if not any("Größen stimmen mit dem Archiv" in zeile for zeile in zeilen):
                print(f"FAIL: Prüfzeile fehlt: {zeilen[-3:]}", file=sys.stderr)
                return 1
            if sorted(os.listdir(ziel)) != ["liesmich.txt", "spiel"]:
                print(f"FAIL: Ordnerinhalt: {sorted(os.listdir(ziel))}", file=sys.stderr)
                return 1
            # Gegenprobe: eine Datei löschen — die Prüfung muss meckern
            os.unlink(os.path.join(ziel, "liesmich.txt"))
            ok, text = verify.verify_archive(plan, sieben)
            if ok:
                print(f"FAIL: fehlende Datei nicht erkannt ({text})", file=sys.stderr)
                return 1
            # und ein nicht leerer Zielordner wird vor dem Lauf abgelehnt
            wieder = pipeline.plan(
                satz, pipeline.get_target("archive_extract"), {"out_dir": ziel_root}, registry
            )
            pipeline.preflight(wieder, registry)
            if "nicht leer" not in wieder.blocked:
                print(f"FAIL: nicht leerer Zielordner nicht erkannt: {wieder.blocked!r}", file=sys.stderr)
                return 1
        print(
            "archiv ok: ZIP und 7z entpackt, Größen geprüft, fehlende Datei erkannt, "
            "Karte heißt 'Entpacken', nicht leerer Zielordner abgelehnt"
        )
    finally:
        shutil.rmtree(archiv_tmp, ignore_errors=True)

    # ---- Amiga-CD-ROM: eigene Plattform aus system_id AMIGA --------------
    amiga_dir = os.path.join(tmp, "amigacd")
    os.makedirs(amiga_dir, exist_ok=True)
    with open(os.path.join(amiga_dir, "lesen.txt"), "w", encoding="utf-8") as handle:
        handle.write("Amiga Sampler")
    amiga_iso = os.path.join(amiga_dir, "sampler.iso")
    subprocess.run(
        [
            registry.path("genisoimage"), "-quiet", "-o", amiga_iso,
            "-V", "AMIGAPROBE", "-sysid", "AMIGA", amiga_dir,
        ],
        check=True,
        capture_output=True,
    )
    amiga_set = model.set_from_path(amiga_iso)
    if amiga_set.platform != "amigacd":
        print(
            f"FAIL: Amiga-CD-ROM nicht erkannt: {amiga_set.platform!r} "
            f"({amiga_set.detection.note!r})",
            file=sys.stderr,
        )
        return 1
    if amiga_set.platform_label != "Amiga CD-ROM":
        print(f"FAIL: Label {amiga_set.platform_label!r}", file=sys.stderr)
        return 1
    amiga_ids = {t.id for t, _ok, _r in pipeline.targets_for(amiga_set, registry)}
    if not {"chd_cd_iso", "iso_cue", "iso_folder"} <= amiga_ids:
        print(f"FAIL: Amiga-CD-Karten: {sorted(amiga_ids)}", file=sys.stderr)
        return 1
    # dieselbe Disc als CHD
    amiga_chd = os.path.join(amiga_dir, "sampler.chd")
    gebaut_amiga = subprocess.run(
        [registry.path("chdman"), "createcd", "-i", amiga_iso, "-o", amiga_chd, "-f"],
        capture_output=True,
        text=True,
        env=tools.child_env(),
    )
    if gebaut_amiga.returncode != 0 or model.set_from_path(amiga_chd).platform != "amigacd":
        print(
            f"FAIL: Amiga-CHD nicht als amigacd erkannt: "
            f"{model.set_from_path(amiga_chd).platform!r} ({(gebaut_amiga.stderr or '')[-120:]})",
            file=sys.stderr,
        )
        return 1
    # Die Kartenzeilen, die keine Entscheidung bringen, sind ausgeblendet
    extrakt = pipeline.get_target("chd_extract_cd")
    if extrakt.label_for("amigacd") != "Konvertiere zu CUE + BIN":
        print(f"FAIL: Amiga-Kartenname {extrakt.label_for('amigacd')!r}", file=sys.stderr)
        return 1
    format_option = next(o for o in extrakt.options if o.key == "format")
    playlist_option = next(o for o in extrakt.options if o.key == "playlist")
    if format_option.visible_for("amigacd") or playlist_option.visible_for("amigacd"):
        print("FAIL: Amiga-CD zeigt Ein-Wert-Auswahl/Playlist", file=sys.stderr)
        return 1
    if not format_option.visible_for("ps1") or not playlist_option.visible_for("ps1"):
        print("FAIL: PS1-Zeilen verschwunden", file=sys.stderr)
        return 1
    print(
        "amigacd ok: system_id AMIGA → 'Amiga CD-ROM', Karten CHD/CUE+Ordner, "
        "CHD-Weg erkannt, Auswahl- und Playlist-Zeile ausgeblendet"
    )

    # ---- 3DO nur über den OperaFS-Volumenkopf ---------------------------
    from retrosuite.core import sector as sector_3do

    probe_dir = os.path.join(tmp, "3do-marker")
    os.makedirs(probe_dir, exist_ok=True)

    def baue_cue(name: str, nutzdaten: bytes) -> str:
        bin_path = os.path.join(probe_dir, name + ".bin")
        with open(bin_path, "wb") as handle:
            handle.write(sector_3do.mode1(nutzdaten, 0))
            for lba in range(1, 24):
                handle.write(sector_3do.mode1(b"\x00" * 2048, lba))
        cue_path = os.path.join(probe_dir, name + ".cue")
        with open(cue_path, "w", encoding="utf-8") as handle:
            handle.write(f'FILE "{name}.bin" BINARY\n  TRACK 01 MODE1/2352\n    INDEX 01 00:00:00\n')
        return cue_path

    opera = b"\x01\x5a\x5a\x5a\x01" + b"\x00" * 35 + b"CD-ROM" + b"\x00" * 26
    echt_cue = baue_cue("echtes-3do", opera + b"\x00" * (2048 - len(opera)))
    # Amiga-Disc-Magazin: das Wort steht im Text, kein Volumenkopf
    text = b"\x00" * 500 + b"Fresh Fish - 3DO und CD32 News" + b"\x00" * 300
    text_cue = baue_cue("amiga-textseite", text + b"\x00" * (2048 - len(text)))
    if model.set_from_path(echt_cue).platform != "3do":
        print(
            f"FAIL: OperaFS-Kopf nicht als 3DO erkannt: "
            f"{model.set_from_path(echt_cue).detection.note!r}",
            file=sys.stderr,
        )
        return 1
    if model.set_from_path(text_cue).platform == "3do":
        print("FAIL: loser '3DO'-Text gilt noch als 3DO", file=sys.stderr)
        return 1
    # dasselbe über den CHD-Weg
    drei_chd = os.path.join(probe_dir, "echtes-3do.chd")
    gebaut = subprocess.run(
        [registry.path("chdman"), "createcd", "-i", echt_cue, "-o", drei_chd, "-f"],
        capture_output=True,
        text=True,
        env=tools.child_env(),
    )
    if gebaut.returncode != 0 or model.set_from_path(drei_chd).platform != "3do":
        print(
            f"FAIL: 3DO-CHD nicht erkannt: {model.set_from_path(drei_chd).platform!r} "
            f"({(gebaut.stderr or '')[-120:]})",
            file=sys.stderr,
        )
        return 1
    print("3do marker ok: OperaFS-Kopf erkannt (CUE und CHD), bloßer '3DO'-Text nicht")

    # ---- Cuesheet mit CATALOG-Kopfzeile ---------------------------------
    cue_kopf_dir = os.path.join(tmp, "cue-kopf")
    os.makedirs(cue_kopf_dir, exist_ok=True)
    kopf_bin = os.path.join(cue_kopf_dir, "kopf.bin")
    with open(kopf_bin, "wb") as handle:
        for lba in range(24):
            handle.write(sector_3do.mode1(b"\x00" * 2048, lba))
    kopf_cue = os.path.join(cue_kopf_dir, "kopf.cue")
    with open(kopf_cue, "w", encoding="utf-8", newline="\r\n") as handle:
        handle.write('CATALOG 0000000000000\nREM Kommentar vor dem Track\n')
        handle.write('FILE "kopf.bin" BINARY\n  TRACK 01 MODE1/2352\n    INDEX 01 00:00:00\n')
    kopf_satz = model.set_from_path(kopf_cue)
    if kopf_satz.kind != "cue":
        print(
            f"FAIL: CATALOG-Cuesheet als {kopf_satz.kind!r} erkannt ({kopf_satz.detection.note!r})",
            file=sys.stderr,
        )
        return 1
    kopf_ids = {t.id for t, _ok, _r in pipeline.targets_for(kopf_satz, registry)}
    if "chd_cd" not in kopf_ids:
        print(f"FAIL: CATALOG-Cuesheet ohne CHD-Karte: {sorted(kopf_ids)}", file=sys.stderr)
        return 1
    # und die Gegenprobe: ein Textdokument mit den Wörtern ist kein Cuesheet
    kein_cue = os.path.join(cue_kopf_dir, "notizen.txt")
    with open(kein_cue, "w", encoding="utf-8") as handle:
        handle.write("FILE Backups sichern\nTRACK 3 der Liste\nINDEX am Ende\n")
    if model.set_from_path(kein_cue).kind == "cue":
        print("FAIL: Textdatei gilt als Cuesheet", file=sys.stderr)
        return 1
    print("cue-kopf ok: CATALOG/REM vor FILE erkannt (CHD-Karte da), Textdatei nicht")

    # ---- Steckmodul-ROMs: Plattform aus Kopfzeile und Endung -------------
    rom_dir = os.path.join(tmp, "roms")
    os.makedirs(rom_dir, exist_ok=True)

    def rom_datei(name: str, inhalt: bytes) -> str:
        pfad = os.path.join(rom_dir, name)
        with open(pfad, "wb") as handle:
            handle.write(inhalt)
        return pfad

    # Mega Drive / 32X teilen sich die SEGA-Kopfzeile bei 0x100
    md = bytearray(0x8000)
    md[0x100:0x110] = b"SEGA MEGA DRIVE "
    if model.set_from_path(rom_datei("probe.md", bytes(md))).platform != "genesis":
        print("FAIL: Mega-Drive-ROM nicht erkannt", file=sys.stderr)
        return 1
    x32 = bytearray(0x8000)
    x32[0x100:0x110] = b"SEGA 32X        "
    if model.set_from_path(rom_datei("probe.32x", bytes(x32))).platform != "sega32x":
        print("FAIL: 32X-ROM nicht erkannt", file=sys.stderr)
        return 1
    # 32X-Modul mit Genesis-Kopfzeile: die Endung entscheidet
    x32b = bytearray(0x8000)
    x32b[0x100:0x110] = b"SEGA GENESIS   U"
    if model.set_from_path(rom_datei("probe2.32x", bytes(x32b))).platform != "sega32x":
        print("FAIL: 32X mit Genesis-Kopf nicht erkannt", file=sys.stderr)
        return 1
    # SNES: Kopf mit Prüfsumme bei 0x7FC0
    snes = bytearray(0x10000)
    snes[0x7FC0 : 0x7FC0 + 21] = b"PROBE GAME           "
    snes[0x7FC0 + 0x15] = 0x30
    snes[0x7FC0 + 0x1C : 0x7FC0 + 0x1E] = (0x1234).to_bytes(2, "little")
    snes[0x7FC0 + 0x1E : 0x7FC0 + 0x20] = (0xEDCB).to_bytes(2, "little")
    if model.set_from_path(rom_datei("probe.sfc", bytes(snes))).platform != "snes":
        print("FAIL: SNES-ROM nicht erkannt", file=sys.stderr)
        return 1
    # NES, N64 (beide Bytereihenfolgen), 7800, Master System
    nes = b"NES\x1a" + b"\x00" * 0x4000
    if model.set_from_path(rom_datei("probe.nes", nes)).platform != "nes":
        print("FAIL: NES-ROM nicht erkannt", file=sys.stderr)
        return 1
    for name, magic in (("probe.z64", b"\x80\x37\x12\x40"), ("probe.v64", b"\x37\x80\x40\x12")):
        if model.set_from_path(rom_datei(name, magic + b"\x00" * 0x1000)).platform != "n64":
            print(f"FAIL: N64 ({name}) nicht erkannt", file=sys.stderr)
            return 1
    a78 = bytearray(0x2000)
    a78[1:10] = b"ATARI7800"
    if model.set_from_path(rom_datei("probe.a78", bytes(a78))).platform != "atari7800":
        print("FAIL: Atari-7800-ROM nicht erkannt", file=sys.stderr)
        return 1
    sms = bytearray(0x8000)
    sms[0x7FF0:0x7FF8] = b"TMR SEGA"
    if model.set_from_path(rom_datei("probe.sms", bytes(sms))).platform != "sms":
        print("FAIL: Master-System-ROM nicht erkannt", file=sys.stderr)
        return 1
    # HuCard ohne Kopfzeile: Endung entscheidet, kein SNES-Fehlschluss
    pce_satz = model.set_from_path(rom_datei("probe.pce", bytes(0x8000)))
    if pce_satz.platform != "pcecard" or pce_satz.kind != "rom":
        print(f"FAIL: PC-Engine-ROM: {pce_satz.platform!r}/{pce_satz.kind!r}", file=sys.stderr)
        return 1
    # ZIPs: Endung im Archiv und Neo-Geo-Satz
    snes_zip = os.path.join(rom_dir, "Probe (Europe).zip")
    with zipfile.ZipFile(snes_zip, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("Probe (Europe).sfc", bytes(snes))
    snes_zip_satz = model.set_from_path(snes_zip)
    if snes_zip_satz.kind != "archive" or snes_zip_satz.platform != "snes":
        print(
            f"FAIL: SNES-ZIP: {snes_zip_satz.kind!r}/{snes_zip_satz.platform!r} "
            f"({snes_zip_satz.detection.note!r})",
            file=sys.stderr,
        )
        return 1
    neo_zip = os.path.join(rom_dir, "mslug.zip")
    with zipfile.ZipFile(neo_zip, "w") as zf:
        zf.writestr("201-p1.p1", b"\x00" * 64)
        zf.writestr("201-c1.c1", b"\x00" * 64)
        zf.writestr("201-m1.m1", b"\x00" * 64)
    if model.set_from_path(neo_zip).platform != "neogeo":
        print("FAIL: Neo-Geo-Satz nicht erkannt", file=sys.stderr)
        return 1
    if model.PLATFORM_LABELS.get("pcecard") != "PC Engine":
        print(f"FAIL: Label PC Engine: {model.PLATFORM_LABELS.get('pcecard')!r}", file=sys.stderr)
        return 1
    print("roms ok: MD/32X/SNES/NES/N64(.z64/.v64)/7800/SMS/PCE erkannt, SNES+Neo-Geo im ZIP")

    # ---- Nintendo 64: Tabellen-Konstanten und Packen --------------------
    from retrosuite.core import actions as actions_mod

    n64_dir = os.path.join(tmp, "n64")
    os.makedirs(n64_dir, exist_ok=True)
    z64_bytes = b"\x80\x37\x12\x40" + bytes(range(256)) * 256
    z64_pfad = os.path.join(n64_dir, "Probe (Europe).z64")
    with open(z64_pfad, "wb") as handle:
        handle.write(z64_bytes)
    if actions_mod.rom_permutation("v64", "z64") != (1, 0, 3, 2):
        print(f"FAIL: Permutation v64→z64: {actions_mod.rom_permutation('v64', 'z64')}", file=sys.stderr)
        return 1
    if actions_mod.rom_permutation("z64", "n64") != (3, 2, 1, 0):
        print(f"FAIL: Permutation z64→n64: {actions_mod.rom_permutation('z64', 'n64')}", file=sys.stderr)
        return 1
    satz_z64 = model.set_from_path(z64_pfad)
    if not {"rom_convert", "rom_pack"} <= {t.id for t, _ok, _why in pipeline.targets_for(satz_z64, registry)}:
        print("FAIL: N64-Karten fehlen", file=sys.stderr)
        return 1
    # Packen als ZIP und 7z mit Prüfsumme
    for format_name, endung in (("ZIP", ".zip"), ("7z", ".7z")):
        plan_pack = pipeline.plan(
            satz_z64,
            pipeline.get_target("rom_pack"),
            {"out_dir": os.path.join(n64_dir, format_name), "format": format_name},
            registry,
        )
        pipeline.preflight(plan_pack, registry)
        job_pack = model.Job(plan_pack)
        run_jobs(registry, [job_pack])
        if job_pack.status != "Fertig" or not plan_pack.output.endswith(endung):
            print(f"FAIL: ROM-{format_name} {job_pack.status}: {job_pack.detail}", file=sys.stderr)
            return 1
        if format_name == "ZIP":
            with zipfile.ZipFile(plan_pack.output) as archive:
                eintrag = archive.infolist()[0]
                if eintrag.filename != "Probe (Europe).z64" or eintrag.file_size != len(z64_bytes):
                    print(f"FAIL: ZIP-Eintrag {eintrag.filename} {eintrag.file_size}", file=sys.stderr)
                    return 1
    print("n64 ok: Permutationen stimmen, Packen als ZIP und 7z (ZIP-Eintrag mit Name und Größe)")

    # ---- ROM-Umwandlungen: SNES, Mega Drive, 32X über die Tabelle --------
    for fall in rom_faelle():
        try:
            print(pruefe_rom_fall(fall, tmp, registry))
        except AssertionError as fehler:
            print(f"FAIL: {fehler}", file=sys.stderr)
            return 1

    # Sonderfälle, die kein Tabellenfall abbildet
    rom_dir = os.path.join(tmp, "rom-sonderfaelle")
    os.makedirs(rom_dir, exist_ok=True)
    # rohe CD-Sektoren (Sync-Muster) dürfen NICHT als Mega Drive gelten
    cd_pfad = os.path.join(rom_dir, "Rohdisc.bin")
    with open(cd_pfad, "wb") as handle:
        handle.write((b"\x00" + b"\xff" * 10 + b"\x00") + b"\x00" * (2352 * 400))
    cd_satz = model.set_from_path(cd_pfad)
    if cd_satz.platform == "genesis":
        print(f"FAIL: rohe CD-BIN als Mega Drive erkannt ({cd_satz.kind})", file=sys.stderr)
        return 1
    # 32X bietet kein .md/.gen an
    ax_format = next(o for o in pipeline.get_target("gen_convert").options if o.key == "format")
    ax_wahl = ax_format.choices_for("sega32x", "sega32x:32x")
    if ax_wahl != (".bin (Rohabbild, andere Endung)", ".smd (Super Magic Drive, verschachtelt)"):
        print(f"FAIL: 32X-Auswahl: {ax_wahl}", file=sys.stderr)
        return 1
    if any(".md" in wahl or ".gen" in wahl for wahl in ax_wahl):
        print(f"FAIL: 32X bietet Mega-Drive-Endungen an: {ax_wahl}", file=sys.stderr)
        return 1
    # gespeicherte eigene Endung fällt auf die erste zulässige Ausgabe zurück
    sfc_pfad = os.path.join(tmp, "rom-snes-snes", "Probe (Europe).sfc")
    gleich = pipeline.plan(
        model.set_from_path(sfc_pfad),
        pipeline.get_target("snes_convert"),
        {"out_dir": os.path.join(rom_dir, "gleich"), "format": ".sfc (ohne Kopierkopf)"},
        registry,
    )
    if gleich.blocked or not gleich.output.endswith(".smc"):
        print(f"FAIL: Rückfall auf andere Endung: {gleich.blocked!r} / {gleich.output!r}", file=sys.stderr)
        return 1
    # Packen geht für ROMs jeder Plattform (ZIP mit einem Mitglied)
    plan_zip = pipeline.plan(
        model.set_from_path(sfc_pfad),
        pipeline.get_target("rom_pack"),
        {"out_dir": os.path.join(rom_dir, "zip"), "format": "ZIP", "compression": "Standard (kleinste)"},
        registry,
    )
    pipeline.preflight(plan_zip, registry)
    job_zip = model.Job(plan_zip)
    run_jobs(registry, [job_zip])
    if job_zip.status != "Fertig" or not zipfile.is_zipfile(plan_zip.output):
        print(f"FAIL: ROM→ZIP {job_zip.status}: {job_zip.detail}", file=sys.stderr)
        return 1
    with zipfile.ZipFile(plan_zip.output) as zf:
        namen = zf.namelist()
        if namen != ["Probe (Europe).sfc"] or zf.read(namen[0]) != rom_payload(sfc_pfad):
            print(f"FAIL: ZIP-Inhalt {namen}", file=sys.stderr)
            return 1
    print(f"rom sonderfaelle ok: rohe CD-BIN bleibt {cd_satz.kind}, 32X ohne .md/.gen, "
          "Rückfall auf .smc, ZIP mit einem Mitglied")

    # ---- Satellaview: .bs ohne SNES-Kopf ist trotzdem ein SNES-ROM ------
    bs_pfad = os.path.join(tmp, "BS Fire Emblem - Dai-1-wa (Japan).bs")
    with open(bs_pfad, "wb") as handle:
        handle.write(b"\x00" * 1024 * 1024)
    bs_satz = model.set_from_path(bs_pfad)
    if bs_satz.kind != "rom" or bs_satz.platform != "snes" or "Satellaview" not in bs_satz.detection.note:
        print(
            f"FAIL: Satellaview: {bs_satz.kind}/{bs_satz.platform} ({bs_satz.detection.note!r})",
            file=sys.stderr,
        )
        return 1
    print("satellaview ok: .bs wird als SNES-ROM (BS-X) erkannt")

    # ---- Atari Jaguar: Größe, Inhalt, Bytereihenfolge -------------------
    jag_dir = os.path.join(tmp, "jaguar")
    os.makedirs(jag_dir, exist_ok=True)
    jag_kopf = b"\x00" * 0x1000 + b"ATARI JAGUAR" + b"\x00" * 0x1000
    jag_rom = jag_kopf + b"\x00" * (1024 * 1024 - len(jag_kopf))
    jag_pfad = os.path.join(jag_dir, "Probe (World).j64")
    with open(jag_pfad, "wb") as handle:
        handle.write(jag_rom)
    satz_jag = model.set_from_path(jag_pfad)
    if satz_jag.platform != "jaguar" or detect.jaguar_order(jag_pfad) != "j64":
        print(
            f"FAIL: Jaguar-ROM: {satz_jag.platform!r} / {detect.jaguar_order(jag_pfad)!r}",
            file=sys.stderr,
        )
        return 1
    jag_karten = {t.id for t, _ok, _why in pipeline.targets_for(satz_jag, registry)}
    if not {"jag_convert", "rom_pack"} <= jag_karten:
        print(f"FAIL: Jaguar-Karten: {sorted(jag_karten)}", file=sys.stderr)
        return 1
    # Die eigene Ordnung steht nicht zur Wahl; bleibt eine Möglichkeit, entfällt die Zeile
    jag_format = next(o for o in pipeline.get_target("jag_convert").options if o.key == "format")
    if jag_format.choices_for("jaguar", "jaguar:j64") != (".jag (16-Bit getauscht)",):
        print(f"FAIL: Jaguar-Auswahl aus j64: {jag_format.choices_for('jaguar', 'jaguar:j64')}", file=sys.stderr)
        return 1
    if jag_format.visible_for("jaguar", "jaguar:j64"):
        print("FAIL: Jaguar-Auswahlzeile mit nur einem Wert sichtbar", file=sys.stderr)
        return 1
    if pipeline.get_target("jag_convert").label_for("jaguar", "jaguar:j64") != "Konvertiere zu .jag":
        print(
            f"FAIL: Jaguar-Kartenname: {pipeline.get_target('jag_convert').label_for('jaguar', 'jaguar:j64')!r}",
            file=sys.stderr,
        )
        return 1
    # eine gespeicherte eigene Ordnung fällt auf die einzig zulässige zurück
    gleich_plan = pipeline.plan(
        satz_jag,
        pipeline.get_target("jag_convert"),
        {"out_dir": jag_dir + "/gleich", "format": ".j64 (Standard)"},
        registry,
    )
    if gleich_plan.blocked or not gleich_plan.output.endswith(".jag"):
        print(
            f"FAIL: Rückfall auf die andere Ordnung: {gleich_plan.blocked!r} / {gleich_plan.output!r}",
            file=sys.stderr,
        )
        return 1
    # N64 bietet die eigene Ordnung ebenfalls nicht an
    n64_format = next(o for o in pipeline.get_target("rom_convert").options if o.key == "format")
    if ".z64 (Big-Endian, NoIntro)" in n64_format.choices_for("n64", "n64:z64"):
        print("FAIL: N64 bietet .z64 für eine .z64-Datei an", file=sys.stderr)
        return 1
    # Größe, die kein Vielfaches von 1 MB ist, wird angemerkt
    krumm_pfad = os.path.join(jag_dir, "Krumm (World).j64")
    with open(krumm_pfad, "wb") as handle:
        handle.write(jag_rom + b"\x00" * 4096)
    krumm_note = model.set_from_path(krumm_pfad).detection.note
    if "kein Vielfaches von 1 MB" not in krumm_note:
        print(f"FAIL: Größenhinweis fehlt: {krumm_note!r}", file=sys.stderr)
        return 1
    # umbenannte Datei: Inhalt trägt ATARI, Größe glatt → Jaguar
    ohne_endung = os.path.join(jag_dir, "unbenannt")
    with open(ohne_endung, "wb") as handle:
        handle.write(jag_rom)
    umbenannt = model.set_from_path(ohne_endung)
    if umbenannt.platform != "jaguar" or umbenannt.kind != "rom":
        print(
            f"FAIL: umbenannter Jaguar-ROM: {umbenannt.platform!r}/{umbenannt.kind!r} "
            f"({umbenannt.detection.note!r})",
            file=sys.stderr,
        )
        return 1
    # Playlist-Zeile ist bei Jaguar CD ausgeblendet
    playlist = next(o for o in pipeline.get_target("chd_extract_cd").options if o.key == "playlist")
    if playlist.visible_for("jagcd"):
        print("FAIL: Playlist-Zeile bei Jaguar CD sichtbar", file=sys.stderr)
        return 1
    print(
        "jaguar ok: Größenhinweis, Inhalt (ATARI) erkennt umbenannte Datei, eigene Ordnung nicht "
        "in der Auswahl, Rückfall auf .jag, Playlist-Zeile bei Jaguar CD aus (.j64↔.jag: Tabelle)"
    )

    # ---- DAT: NoIntro-Datei lesen und ROMs prüfen -----------------------
    from retrosuite.core import dat as dat_mod

    dat_dir = os.path.join(tmp, "dat")
    os.makedirs(dat_dir, exist_ok=True)
    rom_bytes = b"SNES" + bytes(range(256)) * 16
    rom_crc = f"{zlib.crc32(rom_bytes) & 0xFFFFFFFF:08x}"
    xml_dat = os.path.join(dat_dir, "snes.dat")
    with open(xml_dat, "w", encoding="utf-8") as handle:
        handle.write(
            '<?xml version="1.0"?>\n<datafile><header><name>Nintendo - SNES (NoIntro)</name>'
            "<version>20210925-225212</version></header>\n"
            f'<game name="Probe Game (Europe)"><rom name="Probe Game (Europe).sfc" '
            f'size="{len(rom_bytes)}" crc="{rom_crc}"/></game></datafile>\n'
        )
    geladen = dat_mod.load(xml_dat)
    if geladen.fmt != "logiqx" or len(geladen.entries) != 1 or not geladen.lookup(len(rom_bytes), rom_crc):
        print(f"FAIL: DAT nicht gelesen: {geladen.fmt} {len(geladen.entries)}", file=sys.stderr)
        return 1
    # ZIP mit richtigem Namen, ZIP mit falschem Namen, ZIP mit fremdem ROM
    richtig = os.path.join(dat_dir, "Probe Game (Europe).zip")
    with zipfile.ZipFile(richtig, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("Probe Game (Europe).sfc", rom_bytes)
    falsch = os.path.join(dat_dir, "Falscher Name (USA).zip")
    with zipfile.ZipFile(falsch, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("Falscher Name (USA).sfc", rom_bytes)
    fremd = os.path.join(dat_dir, "Fremd (USA).zip")
    with zipfile.ZipFile(fremd, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("Fremd (USA).sfc", b"anderer inhalt" * 100)
    treffer = dat_mod.check_set(model.set_from_path(richtig), geladen)
    if [item.state for item in treffer] != ["ok"]:
        print(f"FAIL: DAT-Treffer: {[item.state for item in treffer]}", file=sys.stderr)
        return 1
    if [item.state for item in dat_mod.check_set(model.set_from_path(falsch), geladen)] != ["name"]:
        print("FAIL: falscher Name nicht erkannt", file=sys.stderr)
        return 1
    if [item.state for item in dat_mod.check_set(model.set_from_path(fremd), geladen)] != ["unbekannt"]:
        print("FAIL: fremder ROM gilt als Treffer", file=sys.stderr)
        return 1
    # clrmamepro-Format und DAT im ZIP
    cmp_dat = os.path.join(dat_dir, "sega.dat")
    with open(cmp_dat, "w", encoding="utf-8") as handle:
        handle.write(
            'clrmamepro (\n\tname "Sega - 32X (NoIntro)"\n\tversion "20210904"\n)\n'
            f'game (\n\tname "Probe 32X"\n\trom ( name "Probe 32X.32x" size {len(rom_bytes)} crc {rom_crc} )\n)\n'
        )
    cmp_geladen = dat_mod.load(cmp_dat)
    if cmp_geladen.fmt != "clrmamepro" or not cmp_geladen.lookup(len(rom_bytes), rom_crc):
        print(f"FAIL: clrmamepro-DAT: {cmp_geladen.fmt} {len(cmp_geladen.entries)}", file=sys.stderr)
        return 1
    dat_zip = os.path.join(dat_dir, "dat-im-zip.zip")
    with zipfile.ZipFile(dat_zip, "w") as archive:
        archive.write(xml_dat, "snes.dat")
    if not dat_mod.load(dat_zip).lookup(len(rom_bytes), rom_crc):
        print("FAIL: DAT aus dem ZIP nicht gelesen", file=sys.stderr)
        return 1
    bericht = dat_mod.write_report(geladen, [item.line for item in treffer], dat_mod.summarise(treffer))
    if not os.path.isfile(bericht) or "1 im DAT" not in open(bericht, encoding="utf-8").read():
        print(f"FAIL: DAT-Bericht: {bericht}", file=sys.stderr)
        return 1
    print(f"dat ok: Logiqx + clrmamepro + DAT im ZIP, Treffer/Name/unbekannt erkannt, Bericht {os.path.basename(bericht)}")

    # --- PS3-EBOOT: SELF-Kopf lesen und Schlüsseldatei zuordnen ----------
    kopf = bytearray(4096)
    kopf[0:4] = b"SCE\0"
    struct.pack_into(">I", kopf, 4, 2)
    struct.pack_into(">H", kopf, 8, 0x001C)
    struct.pack_into(">Q", kopf, 0x28, 0x70)  # ELF-Kopf landet bei 0x90
    kopf[0x90:0x94] = b"\x7fELF"
    kopf[0x94] = 2  # 64 Bit
    kopf[0x95] = 2  # big endian
    struct.pack_into(">H", kopf, 0x90 + 0x12, 0x15)  # PowerPC64
    struct.pack_into(">Q", kopf, 0x90 + 0x18, 0x15C97C8)
    info = ps3self.parse_self(bytes(kopf), "PS3_GAME/USRDIR/EBOOT.BIN;1", 23553920)
    if info.kind != "self" or not info.encrypted or info.elf_machine != 0x15:
        print(f"FAIL: SELF-Kopf: {info}", file=sys.stderr)
        return 1
    if info.elf_entry != 0x15C97C8 or info.flags != 0x001C or info.version != 2:
        print(f"FAIL: SELF-Felder: entry {info.elf_entry:#x} flags {info.flags:#x}", file=sys.stderr)
        return 1
    nur_elf = bytearray(4096)
    nur_elf[0:4] = b"\x7fELF"
    nur_elf[4] = 2
    nur_elf[5] = 2
    struct.pack_into(">H", nur_elf, 0x12, 0x15)
    struct.pack_into(">Q", nur_elf, 0x18, 0x1000)
    entschluesselt = ps3self.parse_self(bytes(nur_elf), "EBOOT.BIN", 4096)
    if entschluesselt.kind != "elf" or entschluesselt.encrypted:
        print(f"FAIL: ELF nicht erkannt: {entschluesselt}", file=sys.stderr)
        return 1
    muell = ps3self.parse_self(b"\x00" * 4096, "EBOOT.BIN", 4096)
    if muell.kind != "unbekannt":
        print(f"FAIL: Nullen als EBOOT erkannt: {muell.kind}", file=sys.stderr)
        return 1
    # Ciphertext (verschlüsseltes ISO) muss als solcher erkannt werden
    import random as _random
    _random.seed(3)
    cipher = bytes(_random.randrange(256) for _ in range(4096))
    cipher_info = ps3self.parse_self(cipher, "EBOOT.BIN", 4096)
    if cipher_info.kind != "cipher" or not cipher_info.encrypted:
        print(f"FAIL: Ciphertext nicht erkannt: {cipher_info.kind}", file=sys.stderr)
        return 1

    schluessel = os.path.join(tmp, "dkeys")
    os.makedirs(schluessel, exist_ok=True)
    with open(os.path.join(schluessel, "Aliens vs. Predator (Asia) (En).dkey"), "w") as handle:
        handle.write("11" * 16 + "\n")
    with open(os.path.join(schluessel, "Aliens vs. Predator (Europe) (En,Fr).dkey"), "w") as handle:
        handle.write("22" * 16 + "\n")
    with open(os.path.join(schluessel, "Kaputt.dkey"), "w") as handle:
        handle.write("nicht hex\n")
    treffer, weitere = ps3self.match_key("Aliens vs Predator [BLES00585].iso", schluessel)
    if not treffer or "Europe" not in treffer:
        print(f"FAIL: Schlüsselzuordnung: {treffer} / {weitere}", file=sys.stderr)
        return 1
    if ps3self.key_value(treffer) != "22" * 16:
        print(f"FAIL: Schlüsselwert: {ps3self.key_value(treffer)}", file=sys.stderr)
        return 1
    if ps3self.key_value(os.path.join(schluessel, "Kaputt.dkey")) is not None:
        print("FAIL: ungültige .dkey akzeptiert", file=sys.stderr)
        return 1
    if ps3self.key_title("Aliens vs. Predator (Europe).dkey") != "aliens vs predator":
        print(f"FAIL: Titel: {ps3self.key_title('Aliens vs. Predator (Europe).dkey')}", file=sys.stderr)
        return 1
    ohne, _ = ps3self.match_key("ArcaniA [BLES01783].iso", schluessel)
    if ohne is not None:
        print(f"FAIL: falscher Schlüssel zugeordnet: {ohne}", file=sys.stderr)
        return 1
    print(
        "ps3-eboot ok: SELF/ELF/Müll unterschieden, ELF-Kopf gelesen, "
        "Region bevorzugt, ungültige .dkey abgelehnt, kein falscher Treffer"
    )


    # --- PS3 entschlüsseln: Vorprüfung, Aufrufzeile, Fortschritt ---------
    dec_src = os.path.join(tmp, "Alpha Protocol [BLES00704].iso")
    with open(dec_src, "wb") as handle:
        handle.write(b"\0" * 4096)
    dec_keys = os.path.join(tmp, "dkeys-alpha")
    os.makedirs(dec_keys, exist_ok=True)
    with open(os.path.join(dec_keys, "Alpha Protocol (Europe) (En).dkey"), "w") as handle:
        handle.write("33" * 16 + "\n")
    dec_out = os.path.join(tmp, "out-alpha")
    os.makedirs(dec_out, exist_ok=True)
    job = ps3dec.plan(dec_src, dec_keys, dec_out)
    if not job.ok:
        print(f"FAIL: Entschlüsselungsplan blockiert: {job.blocked}", file=sys.stderr)
        return 1
    if job.key != "33" * 16:
        print(f"FAIL: Schlüssel nicht übernommen: {job.key[:4]}…", file=sys.stderr)
        return 1
    if not job.output.endswith("Alpha Protocol [BLES00704] (decrypting).iso"):
        print(f"FAIL: Arbeitsdatei: {os.path.basename(job.output)}", file=sys.stderr)
        return 1
    if not job.final.endswith("Alpha Protocol [BLES00704].iso") or job.renamed:
        print(f"FAIL: Endname/Umbenennen (anderer Ordner): {job.final} / {job.renamed!r}", file=sys.stderr)
        return 1
    neben = ps3dec.plan(dec_src, dec_keys, os.path.dirname(dec_src))
    if not neben.renamed.endswith("Alpha Protocol [BLES00704] (encrypted).iso"):
        print(f"FAIL: Original-Umbenennung im selben Ordner fehlt: {neben.renamed!r}", file=sys.stderr)
        return 1
    cmd = ps3dec.command("/pfad/ps3dec", job, threads=2)
    if cmd[0] != "/pfad/ps3dec" or cmd[1] != dec_src:
        print(f"FAIL: Aufrufzeile: {cmd}", file=sys.stderr)
        return 1
    if cmd[cmd.index("--dk") + 1] != job.key or "-s" not in cmd or "-o" not in cmd or "-n" not in cmd:
        print(f"FAIL: Aufrufzeile unvollständig: {cmd}", file=sys.stderr)
        return 1
    with open(job.part, "wb") as handle:
        handle.write(b"\0" * 2048)
    share = ps3dec.progress(job)
    if share is None or not 0.4 <= share <= 0.6:
        print(f"FAIL: Fortschritt aus .part: {share}", file=sys.stderr)
        return 1
    doppelt = ps3dec.plan(dec_src, dec_keys, dec_out)
    if doppelt.ok:
        print("FAIL: vorhandenes Ziel nicht erkannt", file=sys.stderr)
        return 1
    os.remove(job.part)
    with open(job.final, "wb") as handle:
        handle.write(b"\0" * 100)
    ok_verify, text_verify = ps3dec.verify(job)
    if ok_verify or "zu klein" not in text_verify:
        print(f"FAIL: Prüfung akzeptiert zu kleine Ausgabe: {text_verify}", file=sys.stderr)
        return 1
    with open(job.final, "wb") as handle:
        handle.write(b"\0" * 4096)
    ok_verify, text_verify = ps3dec.verify(job)
    if not ok_verify:
        print(f"FAIL: Prüfung lehnt gültige Ausgabe ab: {text_verify}", file=sys.stderr)
        return 1
    ohne_key = ps3dec.plan(dec_src, dec_keys, dec_out, key_file=os.path.join(dec_keys, "fehlt.dkey"))
    if ohne_key.ok and not ohne_key.blocked:
        print("FAIL: fehlende Schlüsseldatei nicht erkannt", file=sys.stderr)
        return 1
    print(
        "ps3-dec ok: Plan prüft Quelle/Schlüssel/Platz/Ziel, Aufrufzeile mit --dk und -s, "
        "Fortschritt aus .part, Ausgabe zu klein erkannt"
    )


    # --- PS3-Tausch nach dem Lauf: Original → „(encrypted)“, Ergebnis → Originalname ---
    schluessel_datei = os.path.join(tmp, "swap-key.dkey")
    with open(schluessel_datei, "w") as handle:
        handle.write("44" * 16 + "\n")
    gleich = os.path.join(tmp, "swap-gleich")
    os.makedirs(gleich, exist_ok=True)
    gleich_src = os.path.join(gleich, "Swap Probe [BLUS00001].iso")
    with open(gleich_src, "wb") as handle:
        handle.write(b"\0" * 4096)
    gleich_plan = ps3dec.plan(gleich_src, "", gleich, key_file=schluessel_datei)
    if not gleich_plan.ok or not gleich_plan.renamed.endswith("Swap Probe [BLUS00001] (encrypted).iso"):
        print(f"FAIL: Tauschplan (gleicher Ordner): {gleich_plan.blocked!r} {gleich_plan.renamed!r}", file=sys.stderr)
        return 1
    with open(gleich_plan.output, "wb") as handle:  # so tut es PS3Dec am Ende
        handle.write(b"\x11" * 4096)
    ok_swap, text_swap = ps3dec.swap(gleich_src, gleich)
    if not ok_swap:
        print(f"FAIL: Tausch: {text_swap}", file=sys.stderr)
        return 1
    with open(gleich_plan.renamed, "rb") as handle:
        original_nach = handle.read()
    with open(gleich_src, "rb") as handle:
        ergebnis_nach = handle.read()
    if original_nach != b"\0" * 4096 or ergebnis_nach != b"\x11" * 4096 or os.path.exists(gleich_plan.output):
        print("FAIL: Tausch vertauscht Inhalte oder lässt Arbeitsdatei liegen", file=sys.stderr)
        return 1
    ok_verify, text_verify = ps3dec.verify(gleich_plan)
    if not ok_verify:
        print(f"FAIL: Prüfung: {text_verify}", file=sys.stderr)
        return 1
    anderer = os.path.join(tmp, "swap-ziel")
    quelle = os.path.join(tmp, "swap-quelle")
    os.makedirs(anderer, exist_ok=True)
    os.makedirs(quelle, exist_ok=True)
    andere_src = os.path.join(quelle, "Swap Probe [BLUS00002].iso")
    with open(andere_src, "wb") as handle:
        handle.write(b"\0" * 4096)
    andere_plan = ps3dec.plan(andere_src, "", anderer, key_file=schluessel_datei)
    if not andere_plan.ok or andere_plan.renamed:
        print(f"FAIL: anderer Ordner darf Original nicht umbenennen: {andere_plan.blocked!r}", file=sys.stderr)
        return 1
    with open(andere_plan.output, "wb") as handle:
        handle.write(b"\x22" * 4096)
    ok_swap, _ = ps3dec.swap(andere_src, anderer)
    if not ok_swap or not os.path.isfile(os.path.join(anderer, "Swap Probe [BLUS00002].iso")):
        print("FAIL: Ergebnis im Zielordner fehlt nach Tausch", file=sys.stderr)
        return 1
    if os.listdir(quelle) != ["Swap Probe [BLUS00002].iso"]:
        print(f"FAIL: Quellordner verändert: {os.listdir(quelle)}", file=sys.stderr)
        return 1
    ohne_arbeit, _ = ps3dec.swap(andere_src, anderer)
    if ohne_arbeit:
        print("FAIL: Tausch ohne Arbeitsdatei meldet Erfolg", file=sys.stderr)
        return 1
    print("ps3-tausch ok: Original → (encrypted) im selben Ordner, Ergebnis bekommt Originalnamen, anderer Ordner ohne Umbenennung")

    # --- Erkennung: Wurzelverzeichnis jenseits der ersten 32 Sektoren -----
    # Regression: der Wurzelvergleich lief gegen 512 Sektoren, obwohl nur 32 gelesen
    # werden; der Ausschnitt war dann leer und verschlüsselte PS3-Images blieben "—".
    def _dir_entry(name: str, lba: int, size: int) -> bytes:
        record = bytearray(48)
        record[0] = 48
        record[2:6] = lba.to_bytes(4, "little")
        record[10:14] = size.to_bytes(4, "little")
        record[32] = len(name)
        record[33:33 + len(name)] = name.encode("ascii")
        return bytes(record)

    pvd = bytearray(2048)
    pvd[0] = 1
    pvd[1:6] = b"CD001"
    pvd[156:190] = _dir_entry("\x00", 100, 2048)[:34]
    ps3_root = bytearray(2048)
    ps3_root[0:48] = _dir_entry("PS3_GAME", 101, 2048)
    ps3_root[48:96] = _dir_entry("PS3_DISC.SFB", 102, 1536)

    def fake_read(lba: int, count: int) -> bytes:
        if lba == 0:
            head = bytearray(32 * 2048)
            head[16 * 2048:17 * 2048] = pvd
            return bytes(head)
        if lba == 100:
            return bytes(ps3_root)
        return b"\0" * (count * 2048)

    deep = detect.iso_disc_info("/tmp/gibt-es-nicht.iso", reader=fake_read)
    if not deep or deep.get("platform") != "ps3":
        print(f"FAIL: PS3 im Wurzelverzeichnis nicht erkannt: {deep}", file=sys.stderr)
        return 1
    print("erkennung ok: PS3 auch erkannt, wenn das Wurzelverzeichnis hinter Sektor 32 liegt")


    # --- PS3 entschlüsseln als Ziel (Warteschlange, nicht Knopf) ---------
    zw_src = os.path.join(tmp, "Enc Probe [BLES00001].iso")
    with open(zw_src, "wb") as handle:
        handle.write(b"\0" * 4096)
    zw_keys = os.path.join(tmp, "dkeys-target")
    os.makedirs(zw_keys, exist_ok=True)
    with open(os.path.join(zw_keys, "Enc Probe (Europe) (En).dkey"), "w") as handle:
        handle.write("44" * 16 + "\n")
    zw_out = os.path.join(tmp, "out-target")
    os.makedirs(zw_out, exist_ok=True)
    zw_ziel = pipeline.get_target("ps3_decrypt")
    if zw_ziel is None:
        print("FAIL: Ziel ps3_decrypt fehlt", file=sys.stderr)
        return 1
    if registry.available("ps3dec"):
        zw_set = model.set_from_path(zw_src)
        zw_plan = pipeline.plan(
            zw_set, zw_ziel, {"out_dir": zw_out, "key_dir": zw_keys}, registry
        )
        if zw_plan.blocked:
            print(f"FAIL: Entschlüsselungsplan blockiert: {zw_plan.blocked}", file=sys.stderr)
            return 1
        zw_work = os.path.join(zw_out, os.path.splitext(os.path.basename(zw_src))[0] + " (decrypting).iso")
        if os.path.basename(zw_plan.output) != os.path.basename(zw_src):
            print(f"FAIL: Endname: {zw_plan.output}", file=sys.stderr)
            return 1
        lauf = [step for step in zw_plan.steps if step.kind == "run"]
        pruefung = [step for step in zw_plan.steps if step.kind == "verify"]
        if not lauf or "--dk" not in lauf[0].argv or "-s" not in lauf[0].argv:
            print(f"FAIL: Aufrufzeile: {lauf[0].argv if lauf else 'kein Lauf'}", file=sys.stderr)
            return 1
        if getattr(lauf[0], "watch_alt", "") != zw_work:
            print(f"FAIL: watch_alt fehlt: {getattr(lauf[0], 'watch_alt', None)}", file=sys.stderr)
            return 1
        if zw_plan.tidy != [zw_work + ".resume"]:
            print(f"FAIL: tidy falsch: {zw_plan.tidy}", file=sys.stderr)
            return 1
        # .resume bleibt nach einem Fehlschlag liegen, nach Erfolg wird sie entfernt
        resume = zw_work + ".resume"
        open(resume, "wb").write(b"x" * 32)
        import importlib
        import queue as queue_module

        runner_modul = importlib.import_module("retrosuite.core.runner")
        probelauf = runner_modul.Runner(registry, [], queue_module.Queue())
        probelauf._cleanup(model.Job(zw_plan), False)
        if not os.path.exists(resume):
            print("FAIL: .resume nach Fehlschlag gelöscht", file=sys.stderr)
            return 1
        probelauf._cleanup(model.Job(zw_plan), True)
        if os.path.exists(resume):
            print("FAIL: .resume nach Erfolg nicht gelöscht", file=sys.stderr)
            return 1
        if not lauf[0].watch_path.endswith(".part") or lauf[0].watch_bytes != 4096:
            print(
                f"FAIL: Fortschritt nicht an der .part-Datei: {lauf[0].watch_path} / "
                f"{lauf[0].watch_bytes}",
                file=sys.stderr,
            )
            return 1
        if not pruefung or pruefung[0].verify != "ps3_decrypt":
            print("FAIL: Prüfschritt fehlt", file=sys.stderr)
            return 1
        # ohne Schlüssel muss der Plan blockieren (Vorprüfung, kein Lauf)
        leer = os.path.join(tmp, "dkeys-leer")
        os.makedirs(leer, exist_ok=True)
        ohne = pipeline.plan(zw_set, zw_ziel, {"out_dir": zw_out, "key_dir": leer}, registry)
        if "kein Schlüssel" not in (ohne.blocked or ""):
            print(f"FAIL: fehlender Schlüssel blockiert nicht: {ohne.blocked!r}", file=sys.stderr)
            return 1
        # Leerer Zielordner: "neben dem Image" bei lokalem Image
        ohne_ziel = pipeline.plan(zw_set, zw_ziel, {"out_dir": "", "key_dir": zw_keys}, registry)
        if os.path.dirname(ohne_ziel.output) != tmp and ohne_ziel.blocked:
            print(f"FAIL: Standardziel: {ohne_ziel.blocked}", file=sys.stderr)
            return 1
        # Sprungstellen-Test: lokal möglich, nicht existierender Ordner nicht
        if not ps3dec.supports_resume(tmp):
            print("FAIL: supports_resume auf normalem Ordner False", file=sys.stderr)
            return 1
        if ps3dec.supports_resume(os.path.join(tmp, "gibt-es-nicht")):
            print("FAIL: supports_resume auf fehlendem Ordner True", file=sys.stderr)
            return 1
        print(
            "ps3-ziel ok: Karte plant wie eine Konvertierung (Zielname, --dk/-s, "
            "Fortschritt aus .part, Prüfschritt), fehlender Schlüssel blockiert, "
            "Sprungstellen-Test unterscheidet lokal von unfähig"
        )
    else:
        print("ps3-ziel ok: übersprungen (ps3dec nicht installiert)")

    shutil.rmtree(tmp, ignore_errors=True)

    if pruefe_kein_konsolenfenster():
        return 1
    print("CORE TEST PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())