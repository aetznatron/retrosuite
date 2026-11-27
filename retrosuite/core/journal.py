"""Journal: jede abgeschlossene Arbeit als Zeile in einer JSONL-Datei.

Wozu: Nach einem Abbruch oder Absturz soll nachvollziehbar sein, welche Sätze
fertig sind, wohin geschrieben wurde und wie lange es dauerte — und der nächste
Lauf kann das Erledigte überspringen. Bewusst schlicht: eine Zeile je Auftrag,
angehängt, nie umgeschrieben, damit ein Absturz höchstens die letzte Zeile
kostet.
"""

from __future__ import annotations

import json
import os
import time

from .. import __version__

MONTH_FORMAT = "%Y-%m"


def journal_dir() -> str:
    """Ablageort für die Journale (im Cache, damit nichts im Heimverzeichnis liegt)."""
    base = os.environ.get("RETROSUITE_CACHE") or os.path.join(
        os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache"), "retrosuite"
    )
    return os.path.join(base, "journal")


def journal_path(moment: float | None = None) -> str:
    """Pfad der Monatsdatei, z. B. …/journal/2026-11.jsonl."""
    stamp = time.localtime(moment if moment is not None else time.time())
    return os.path.join(journal_dir(), time.strftime(MONTH_FORMAT, stamp) + ".jsonl")


def entry_for(job, registry=None) -> dict:
    """Eine Journalzeile aus einem abgeschlossenen Auftrag bauen."""
    plan = job.plan
    media_set = plan.media_set
    tool_version = ""
    if registry is not None and plan.target.tool:
        tool = registry.get(plan.target.tool)
        if tool is not None:
            tool_version = f"{plan.target.tool} {tool.version}" if tool.version else plan.target.tool
    return {
        "zeit": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "uid": getattr(job, "uid", ""),
        "status": job.status,
        "satz": media_set.name,
        "plattform": media_set.platform or "",
        "format": media_set.kind,
        "ziel_id": plan.target.id,
        "ziel": plan.target.label_for(media_set.platform),
        "quellen": [ref.path for ref in media_set.files],
        "ausgabe": plan.output,
        "bytes": _output_bytes(plan),
        "dauer": round(job.duration, 1) if job.duration else 0.0,
        "detail": job.detail,
        "optionen": _plain_options(plan.options),
        "pruefsumme": getattr(plan, "checksum_algorithm", "") or "",
        "pruefsumme_wert": getattr(plan, "checksum", "") or "",
        "werkzeug": tool_version,
        "version": __version__,
    }


def _plain_options(options: dict | None) -> dict:
    """Nur JSON-taugliche Optionswerte (für spätere Fortsetzung)."""
    clean: dict = {}
    for key, value in (options or {}).items():
        if isinstance(value, (str, int, float, bool)):
            clean[str(key)] = value
    return clean


def last_runs(entries: list[dict] | None = None) -> dict[str, dict]:
    """Je Quelle der letzte bekannte Auftrag (Ziel und Optionen) fürs Fortsetzen."""
    runs: dict[str, dict] = {}
    for item in entries if entries is not None else read_all():
        target_id = item.get("ziel_id") or ""
        if not target_id:
            continue
        for path in item.get("quellen") or ():
            runs[path] = {
                "ziel_id": target_id,
                "optionen": dict(item.get("optionen") or {}),
                "zeit": item.get("zeit", ""),
            }
    return runs


def _output_bytes(plan) -> int:
    """Größe des Ergebnisses: Datei, Ordner (Summe) oder 0."""
    path = plan.output
    try:
        if os.path.isfile(path):
            return os.path.getsize(path)
        if os.path.isdir(path):
            total = 0
            for root, _dirs, files in os.walk(path):
                for name in files:
                    try:
                        total += os.path.getsize(os.path.join(root, name))
                    except OSError:
                        continue
            return total
    except OSError:
        pass
    return 0


def record_check(paths: list[str], algorithm: str, entries, moment: float | None = None) -> str:
    """Prüfsummen-Prüfung einer Bibliotheksdatei festhalten (ohne Umbau)."""
    line = {
        "typ": "pruefsumme",
        "zeit": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "status": "Geprüft",
        "satz": os.path.basename((paths[0] if paths else "").rstrip("/")) or "",
        "ziel": f"Prüfsumme {algorithm}",
        "quellen": list(paths),
        "pruefsumme": algorithm,
        "pruefsumme_wert": ", ".join(value for _path, _size, value in entries),
        "version": __version__,
    }
    path = journal_path(moment)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(line, ensure_ascii=False) + "\n")
    except OSError:
        return ""
    return path


def start(job, registry=None, moment: float | None = None) -> str:
    """Beginn eines Auftrags festhalten (Ziel + Optionen für späteres Fortsetzen).

    Ohne diese Zeile wüsste nach einem Absturz niemand, mit welchem Ziel und
    welchen Optionen ein angefangener Satz gedacht war.
    """
    plan = job.plan
    media_set = plan.media_set
    entry = {
        "typ": "start",
        "uid": getattr(job, "uid", ""),
        "zeit": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "satz": media_set.name,
        "plattform": media_set.platform or "",
        "ziel_id": plan.target.id,
        "ziel": plan.target.label_for(media_set.platform),
        "quellen": [ref.path for ref in media_set.files],
        "ausgabe": plan.output,
        "optionen": _plain_options(plan.options),
        "pruefsumme": getattr(plan, "checksum_algorithm", "") or "",
        "pruefsumme_wert": getattr(plan, "checksum", "") or "",
        "version": __version__,
    }
    path = journal_path(moment)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError:
        return ""
    return path


def append(job, registry=None, moment: float | None = None) -> str:
    """Auftrag ins Journal schreiben; gibt den Dateipfad zurück (leer bei Fehler)."""
    path = journal_path(moment)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry_for(job, registry), ensure_ascii=False) + "\n")
    except OSError:
        return ""
    return path


def _load_lines() -> list[dict]:
    """Rohzeilen aller Monatsdateien, älteste zuerst."""
    folder = journal_dir()
    entries: list[dict] = []
    try:
        names = sorted(name for name in os.listdir(folder) if name.endswith(".jsonl"))
    except OSError:
        return entries
    for name in names:
        try:
            with open(os.path.join(folder, name), encoding="utf-8", errors="replace") as handle:
                for line in handle:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        entries.append(json.loads(line))
                    except ValueError:
                        continue
        except OSError:
            continue
    return entries


def read(limit: int = 0) -> list[dict]:
    """Abgeschlossene Aufträge, älteste zuerst (Startzeilen bleiben außen vor)."""
    jobs = [entry for entry in _load_lines() if entry.get("typ") != "start"]
    if limit and len(jobs) > limit:
        jobs = jobs[-limit:]
    return jobs


def read_all(limit: int = 0) -> list[dict]:
    """Alle Zeilen inklusive Startzeilen (für das Fortsetzen)."""
    entries = _load_lines()
    if limit and len(entries) > limit:
        entries = entries[-limit:]
    return entries


def as_text(entries: list[dict] | None = None, limit: int = 300) -> str:
    """Lesbare Übersicht für das Textdokument."""
    items = read(limit) if entries is None else entries
    lines = [f"Retro Suite {__version__} — Verlauf ({len(items)} Einträge)", ""]
    if not items:
        lines.append("Noch nichts erledigt.")
        return "\n".join(lines) + "\n"
    ok = sum(1 for item in items if item.get("status") == "Fertig")
    failed = sum(1 for item in items if item.get("status") == "Fehler")
    checked = sum(1 for item in items if item.get("status") == "Geprüft")
    summary = f"Fertig: {ok} · Fehler: {failed}"
    if checked:
        summary += f" · Prüfsummen geprüft: {checked}"
    lines.append(summary)
    lines.append("")
    for item in reversed(items):
        status = item.get("status") or ""
        mark = "✓" if status == "Fertig" else "✗" if status == "Fehler" else "•" if status == "Geprüft" else "■"
        lines.append(f"{mark} {item.get('zeit', '')}  {item.get('satz', '')}")
        lines.append(
            f"    {item.get('ziel', '')} → {item.get('ausgabe', '')}"
        )
        size = item.get("bytes") or 0
        lines.append(
            f"    {item.get('status', '')} · {size} Bytes · {item.get('dauer', 0)} s"
            + (f" · {item.get('werkzeug', '')}" if item.get("werkzeug") else "")
        )
        if item.get("pruefsumme") and item.get("pruefsumme_wert"):
            lines.append(f"    {item['pruefsumme']} {item['pruefsumme_wert']}")
        if item.get("detail"):
            lines.append(f"    {item['detail']}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def text_path() -> str:
    """Ablageort der Übersicht im Cache."""
    base = os.environ.get("RETROSUITE_CACHE") or os.path.join(
        os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache"), "retrosuite"
    )
    return os.path.join(base, "verlauf", "Verlauf.txt")


def write_text(limit: int = 300) -> str:
    """Übersicht schreiben; gibt den Pfad zurück."""
    path = text_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(as_text(limit=limit))
    return path


def completed_sources(entries: list[dict] | None = None) -> set[str]:
    """Quellen, die schon erfolgreich umgesetzt wurden (für „schon erledigt")."""
    done: set[str] = set()
    for item in entries if entries is not None else read():
        if item.get("status") != "Fertig":
            continue
        for path in item.get("quellen") or ():
            done.add(path)
    return done
