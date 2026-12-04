"""Job runner: executes plans with process groups, live output, cancellation and verification."""
from __future__ import annotations

import os
import queue
import re
import shutil
import signal
import subprocess
import threading
import time

from .. import plat
from ..i18n import tr, trf
from . import pipeline, verify
from . import journal
from .model import (
    STATUS_CANCELLED,
    STATUS_DONE,
    STATUS_ERROR,
    STATUS_RUNNING,
    STATUS_SKIPPED,
    Job,
)
from .tools import child_env

WARN_MARKERS = ("error", "cannot", "failed", "unable", "no such file", "corrupt")
# Interne Schritte, die nur Sekunden dauern (Umbenennen): zählen nicht zur Balkenlänge.
# Sonst halbiert sich der Balken des Entschlüsselns, und der Schritt springt auf 98 %.
QUICK_INTERNAL = frozenset({"ps3_swap"})
LINE_SEPARATOR = re.compile(rb"[\r\n]")
# PSXPackager trennt seine Fortschrittswerte nur mit Backspaces
LINE_SEPARATOR_PERCENT = re.compile(rb"[\r\n\x08]")
PERCENT = re.compile(r"(\d+(?:\.\d+)?)\s*%")
EXTRACT_LINE = re.compile(r"^(?:extracting|adding) (.+?) \((\d+) bytes\)(?: \[(\d+(?:\.\d+)?)%\])?")


def clean_line(line: str) -> str:
    """Strip carriage-return progress and backspace artefacts from tool output.

    ``extract-xiso`` ends extract lines with ``\\r\\n`` and rewrites progress on
    the same line with ``\\r``: a trailing CR is just the line ending, while a CR
    in the middle restarts the line.
    """
    segments = [segment for segment in line.split("\r") if segment]
    text = segments[-1] if segments else ""
    out: list[str] = []
    for char in text:
        if char == "\b":
            if out:
                out.pop()
        else:
            out.append(char)
    return "".join(out).rstrip()


class Runner:
    """Runs jobs sequentially in a worker thread.

    Events (queue.Queue):
        ("job", job, "start"|"done"|"error"|"skipped"|"cancelled")
        ("line", job, text)
        ("progress", job, fraction)
        ("finished", None, None)
    """

    def __init__(self, registry, jobs: list[Job], events: queue.Queue):
        self.registry = registry
        self.jobs = jobs
        self.events = events
        self._stop = threading.Event()
        self._proc: subprocess.Popen | None = None
        self._thread: threading.Thread | None = None

    # -- control ---------------------------------------------------------
    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="retrosuite-runner", daemon=True)
        self._thread.start()

    def cancel(self) -> None:
        self._stop.set()
        proc = self._proc
        if proc and proc.poll() is None:
            self._signal_group(proc, signal.SIGTERM)
            threading.Thread(target=self._escalate, args=(proc,), daemon=True).start()

    def is_running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    @staticmethod
    def _signal_group(proc: subprocess.Popen, sig: int) -> None:
        hart = getattr(signal, "SIGKILL", None) == sig
        plat.stop_process(proc, hart=hart)

    def _escalate(self, proc: subprocess.Popen, grace: float = 3.0) -> None:
        deadline = time.time() + grace
        while time.time() < deadline:
            if proc.poll() is not None:
                return
            time.sleep(0.1)
        if proc.poll() is None:
            self._signal_group(proc, signal.SIGKILL)

    # -- worker ----------------------------------------------------------
    def _run(self) -> None:
        total = len(self.jobs)
        for index, job in enumerate(self.jobs):
            if self._stop.is_set():
                job.status = STATUS_CANCELLED
                self.events.put(("job", job, "cancelled"))
                continue
            self._emit_progress(job, index, 0.0)
            job.status = STATUS_RUNNING
            job.touch()
            job.detail = ""
            self.events.put(("job", job, "start"))
            self.events.put(("line", job, f"▶ {job.name} → {tr(job.target_label)}"))
            if job.plan.command_preview:
                self.events.put(("line", job, "  " + job.plan.command_preview))

            pipeline.preflight(job.plan, self.registry)
            if job.plan.blocked:
                reason = job.plan.blocked
                job.status = STATUS_SKIPPED if reason == "bereits optimiert" else STATUS_ERROR
                job.detail = tr(reason)
                self.events.put(("job", job, "skipped" if job.status == STATUS_SKIPPED else "error"))
                self.events.put(("line", job, f"↷ {tr(reason)}" if job.status == STATUS_SKIPPED else f"✗ {tr(reason)}"))
                self.events.put(("progress", job, 0.0))
                self._advance_overall(index)
                continue

            # Anfang festhalten: nach einem Absturz soll klar sein, welches Ziel
            # und welche Optionen für diesen Satz gedacht waren.
            self._journal_start(job)
            for note in job.plan.notes:
                self.events.put(("line", job, f"  {tr(note)}"))
            for warning in job.plan.warnings:
                self.events.put(("line", job, f"! {tr(warning)}"))

            success = True
            verify_text = ""
            run_steps = [
                step
                for step in job.plan.steps
                if step.kind == "run" or (step.kind == "internal" and step.func not in QUICK_INTERNAL)
            ]
            total_run = max(1, len(run_steps))
            run_index = 0
            self._emit_progress(job, index, 0.0)
            for step in job.plan.steps:
                if self._stop.is_set():
                    success = False
                    break
                if step.kind == "run":
                    returncode = self._run_step(step, job, index, run_index, total_run)
                    run_index += 1
                    if returncode != 0:
                        success = False
                        job.detail = f"Exit-Code {returncode}"
                        break
                    self._emit_progress(job, index, run_index / total_run * 0.98)
                elif step.kind == "internal":
                    quick = step.func in QUICK_INTERNAL
                    ok, text = self._run_internal(step, job, index, run_index, total_run)
                    if not ok:
                        success = False
                        job.detail = tr(text)
                        break
                    if not quick:
                        run_index += 1
                        self._emit_progress(job, index, run_index / total_run * 0.98)
                else:
                    ok, text = self._verify(step.verify, job.plan, step.verify_tool)
                    verify_text = text
                    self.events.put(("line", job, ("✓ " if ok else "✗ ") + tr(text)))
                    if not ok:
                        success = False
                        job.detail = tr(text)
                        break

            job.duration = time.time() - (job.started or time.time())
            self._cleanup(job, success)
            if self._stop.is_set() and not success:
                job.status = STATUS_CANCELLED
                self.events.put(("job", job, "cancelled"))
                self.events.put(("line", job, "■ " + tr("abgebrochen")))
                self._write_journal(job)
                self._advance_overall(index)
                continue
            if success:
                job.status = STATUS_DONE
                job.detail = tr(verify_text or job.plan.detail_hint)
                self._emit_progress(job, index, 1.0)
                self.events.put(("job", job, "done"))
                self.events.put(
                    ("line", job, tr("✓ fertig in {sec} s").format(sec=f"{job.duration:.1f}")
                     + (f" — {tr(verify_text)}" if verify_text else ""))
                )
                self._write_journal(job)
            else:
                job.status = STATUS_ERROR
                job.detail = job.detail or tr("abgebrochen")
                self.events.put(("job", job, "error"))
                self.events.put(("line", job, f"✗ {tr(job.detail)}"))
                self._write_journal(job)
                self._advance_overall(index)
        self.events.put(("finished", None, None))

    def _watch_fraction(self, pid: int, step, read_total: int) -> float:
        """Geschätzter Fortschritt eines schweigsamen Werkzeugs (0 … 0.95).

        Zwei Quellen: die wachsende Zieldatei gegen ihre erwartete Endgröße und
        ``rchar`` aus ``/proc/<pid>/io`` gegen die Größe der Datei, die das
        Werkzeug liest. ``rchar`` läuft am Ende auf 100 % der Quelle zu, weil
        dolphin-tool das Image einmal sequenziell durchliest.
        """
        fraction = 0.0
        if step.watch_bytes:
            for kandidat in (step.watch_path, getattr(step, "watch_alt", "")):
                if not kandidat:
                    continue
                try:
                    fraction = max(fraction, os.path.getsize(kandidat) / step.watch_bytes)
                except OSError:
                    continue
        if read_total:
            try:
                with open(f"/proc/{pid}/io", encoding="utf-8") as handle:
                    rchar = int(handle.readline().split()[1])
                fraction = max(fraction, rchar / read_total)
            except (OSError, ValueError, IndexError):
                pass
        return max(0.0, min(0.95, fraction))

    def _journal_start(self, job: Job) -> None:
        """Anfang eines Auftrags ins Journal schreiben (für das Fortsetzen)."""
        try:
            journal.start(job, self.registry)
        except Exception:  # noqa: BLE001 - Journal ist Beiwerk
            pass

    def _write_journal(self, job: Job) -> None:
        """Ergebnis eines Auftrags ins Journal schreiben (Fehler dürfen nichts abbrechen)."""
        try:
            journal.append(job, self.registry)
        except Exception:  # noqa: BLE001 - Journal ist Beiwerk, nie Grund zum Abbruch
            pass

    def _cleanup(self, job: Job, success: bool = False) -> None:
        """Zwischendateien einer Kette entfernen — nach Erfolg, Fehler und Abbruch.

        ``plan.tidy`` wird nur nach Erfolg gelöscht: die .resume-Datei von PS3Dec
        wäre nach einem Abbruch die Grundlage zum Fortsetzen.
        """
        if success:
            for path in job.plan.tidy:
                try:
                    os.unlink(path)
                    self.events.put(
                        ("line", job, f"  aufgeräumt: {os.path.basename(path)}")
                    )
                except OSError:
                    continue
        for path in job.plan.cleanup:
            try:
                stat = os.stat(path)
            except OSError:
                continue
            if os.path.isdir(path):
                try:
                    shutil.rmtree(path)
                    self.events.put(
                        ("line", job, f"  Zwischenordner entfernt: {os.path.basename(path.rstrip('/'))}")
                    )
                except OSError as exc:
                    self.events.put(("line", job, trf("! Zwischenordner blieb liegen: {path} ({error})", path=path, error=exc)))
                continue
            # Die Zwischen-ISO ist sparse: belegt (st_blocks) ist viel weniger als
            # die Disc-Größe, und genau das soll in der Meldung stehen.
            allocated = getattr(stat, "st_blocks", 0) * 512
            shown = allocated if 0 < allocated < stat.st_size else stat.st_size
            try:
                os.unlink(path)
                self.events.put(
                    ("line", job, f"  Zwischendatei entfernt: {os.path.basename(path)} ({shown / 2**20:.0f} MB belegt)")
                )
            except OSError as exc:
                self.events.put(("line", job, trf("! Zwischendatei blieb liegen: {path} ({error})", path=path, error=exc)))

    def _advance_overall(self, job_index: int) -> None:
        total = len(self.jobs)
        self.events.put(("overall", None, (job_index + 1) / total if total else 1.0))

    def _emit_progress(self, job: Job, job_index: int, fraction: float) -> None:
        """Per-job progress plus the overall queue progress."""
        fraction = max(0.0, min(1.0, fraction))
        job.progress = fraction
        self.events.put(("progress", job, fraction))
        total = len(self.jobs)
        overall = (job_index + fraction) / total if total else 0.0
        self.events.put(("overall", None, overall))

    def _run_internal(self, step, job: Job, job_index: int, run_index: int, total_run: int) -> tuple[bool, str]:
        from . import actions

        tool_id = getattr(step, "tool", "") or job.plan.target.tool
        binary = self.registry.path(tool_id) if tool_id else None

        def progress(fraction: float) -> None:
            inner = min(1.0, max(0.0, fraction))
            self._emit_progress(job, job_index, (run_index + inner) / max(1, total_run) * 0.98)

        def log(line: str) -> None:
            self.events.put(("line", job, tr(line)))

        func = getattr(actions, step.func, None)
        if func is None:
            return False, trf("interner Schritt {name} fehlt", name=step.func)
        try:
            return func(job.plan, binary, progress, log)
        except Exception as exc:  # noqa: BLE001 - surface anything to the UI
            return False, f"{type(exc).__name__}: {exc}"

    def _verify(self, name: str, plan, tool_id: str = "") -> tuple[bool, str]:
        func = verify.VERIFIERS.get(name)
        if func is None:
            return True, ""
        tool = tool_id or plan.target.tool
        binary = self.registry.path(tool) if tool else None
        try:
            return func(plan, binary)
        except Exception as exc:  # noqa: BLE001 - surface anything to the UI
            return False, f"Prüfung fehlgeschlagen: {exc}"

    def _run_step(self, step, job: Job, job_index: int = 0, run_index: int = 0, total_run: int = 1) -> int:
        cwd = step.cwd
        if cwd and not os.path.isdir(cwd):
            try:
                os.makedirs(cwd, exist_ok=True)
            except OSError:
                # Niemals stillschweigend im falschen Ordner arbeiten: ein
                # relativer Zielname würde sonst neben der Anwendung landen.
                self.events.put(("line", job, trf("✗ Arbeitsordner fehlt: {cwd}", cwd=cwd)))
                return 127
        where = f" (in {cwd})" if cwd else ""
        self.events.put(("line", job, f"  $ {' '.join(step.argv)}{where}"))
        try:
            proc = subprocess.Popen(
                step.argv,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                # Eine Rückfrage ("Ignore and continue?") darf einen Auftrag nicht
                # blockieren — mit /dev/null als stdin bekommt das Werkzeug EOF.
                # Werkzeuge mit festen Rückfragen (makeps3iso, extractps3iso) bekommen
                # ihre Antworten aus step.input_text und danach ebenfalls EOF.
                stdin=subprocess.PIPE if step.input_text else subprocess.DEVNULL,
                bufsize=0,
                cwd=cwd,
                **plat.start_kwargs(),
                env=child_env(),
            )
        except OSError as exc:
            self.events.put(("line", job, trf("✗ Start fehlgeschlagen: {error}", error=exc)))
            return 127
        self._proc = proc
        if step.input_text and proc.stdin is not None:
            try:
                proc.stdin.write(step.input_text.encode("utf-8"))
                proc.stdin.flush()
            except OSError:
                pass
            try:
                proc.stdin.close()
            except OSError:
                pass
        assert proc.stdout is not None
        fd = proc.stdout.fileno()
        pending = b""
        counted = 0
        best = 0.0
        seen: set[str] = set()
        done_bytes = 0
        current_key = ""
        current_size = 0
        expected = job.plan.expected_files or 0
        expected_bytes = job.plan.expected_bytes or 0
        watch_total = 0
        if step.watch_read:
            try:
                watch_total = os.path.getsize(step.watch_read)
            except OSError:
                watch_total = 0
        watching = bool(
            watch_total or (step.watch_bytes and (step.watch_path or getattr(step, "watch_alt", "")))
        )
        last_tick = 0.0
        # Lesen in einem eigenen Faden: select() auf einer Pipe geht unter Windows nicht
        # (WinError 10093). Das frühere Lesen ohne Zeitgeber ließ den Balken bis zur
        # letzten Ausgabe von PS3Dec auf 0 stehen und sprang dann auf 98.
        chunks: queue.Queue = queue.Queue()

        def _pump() -> None:
            try:
                while True:
                    data = os.read(fd, 8192)
                    chunks.put(data)
                    if not data:
                        return
            except OSError:
                chunks.put(b"")

        threading.Thread(target=_pump, name="runner-read", daemon=True).start()
        while True:
            if watching:
                # Werkzeuge ohne Ausgabe (dolphin-tool, PS3Dec): alle 0,3 s nachsehen,
                # ob etwas kommt — sonst Fortschritt aus der wachsenden Datei bzw. aus
                # den IO-Zählern des Prozesses schätzen.
                try:
                    chunk = chunks.get(timeout=0.3)
                except queue.Empty:
                    now = time.monotonic()
                    if now - last_tick >= 0.25:
                        last_tick = now
                        guess = self._watch_fraction(proc.pid, step, watch_total)
                        if guess > best:
                            best = guess
                            self._emit_progress(
                                job, job_index, (run_index + guess) / max(1, total_run) * 0.98
                            )
                    continue
            else:
                chunk = chunks.get()
            if not chunk:
                break
            pending += chunk
            separator = LINE_SEPARATOR_PERCENT if step.percent else LINE_SEPARATOR
            while True:
                match = separator.search(pending)
                if not match:
                    break
                raw = pending[: match.start()]
                pending = pending[match.end() :]
                text = self._emit_line(job, raw)
                if not text:
                    continue
                percent = PERCENT.search(text) if step.percent else None
                if percent:
                    value = min(1.0, float(percent.group(1)) / 100.0)
                    if value > best:
                        best = value
                        self._emit_progress(
                            job, job_index, (run_index + best) / max(1, total_run) * 0.98
                        )
                elif text.startswith(("extracting ", "adding ")):
                    match_line = EXTRACT_LINE.match(text)
                    if match_line and expected_bytes:
                        # Byte-genau: fertige Dateien plus der Fortschritt der
                        # aktuellen Datei, gemessen an der Gesamtgröße.
                        path, size_text, percent_text = match_line.groups()
                        size = int(size_text)
                        percent_now = float(percent_text) if percent_text else 100.0
                        if path != current_key:
                            if current_key:
                                done_bytes += current_size
                            current_key, current_size = path, size
                        inner = min(0.99, (done_bytes + current_size * percent_now / 100.0) / expected_bytes)
                    elif match_line:
                        # Ohne Gesamtgröße bleibt die Dateizählung; extract-xiso
                        # wiederholt die Zeile für jeden Prozent-Schritt.
                        key = match_line.group(1)
                        if key in seen:
                            continue
                        seen.add(key)
                        counted += 1
                        inner = min(0.99, counted / expected) if expected else 0.0
                    else:
                        continue
                    if inner > best:
                        best = inner
                        self._emit_progress(
                            job, job_index, (run_index + inner) / max(1, total_run) * 0.98
                        )
        if pending:
            self._emit_line(job, pending)
        returncode = proc.wait()
        self._proc = None
        return returncode

    def _emit_line(self, job: Job, raw: bytes) -> str:
        line = clean_line(raw.decode("utf-8", "replace"))
        if not line or line.startswith("extract-xiso v"):
            return ""
        prefix = "! " if any(marker in line.lower() for marker in WARN_MARKERS) else ""
        self.events.put(("line", job, prefix + line))
        return line
