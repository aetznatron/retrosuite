"""Entry point: `retrosuite` / `python -m retrosuite`."""
from __future__ import annotations

import argparse
import os
import sys

from PySide6.QtWidgets import QApplication

from . import APP_NAME, __version__
from .core import tools
from .i18n import tr
from .plat import data_dir, prepare_portable


def _utf8_ausgabe() -> None:
    """Unter Windows sind stdout/stderr cp1252 — Unicode-Zeichen stürzen dort ab."""
    for strom in (sys.stdout, sys.stderr):
        if strom is None:
            continue
        try:
            strom.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


def main(argv: list[str] | None = None) -> int:
    """Einstieg mit Absturzschutz: Fehler landen in ``data/tmp/fehler.log`` statt in einem Dialog ohne Text."""
    _utf8_ausgabe()
    try:
        return _run(argv)
    except SystemExit:
        raise
    except Exception:  # noqa: BLE001 — letzte Instanz vor dem Fenster-Dialog von Windows
        import traceback

        text = traceback.format_exc()
        pfad = os.path.join(data_dir(), "tmp", "fehler.log")
        try:
            os.makedirs(os.path.dirname(pfad), exist_ok=True)
            with open(pfad, "a", encoding="utf-8") as handle:
                handle.write(text + "\n")
        except OSError:
            pass
        try:
            print(text, file=sys.stderr)
        except (OSError, ValueError):
            pass
        try:
            from PySide6.QtWidgets import QMessageBox

            fenster = QApplication.instance() or QApplication(sys.argv)
            letzte = [z for z in text.strip().splitlines() if z.strip()][-1]
            QMessageBox.critical(
                None, APP_NAME, f"Unerwarteter Fehler:\n\n{letzte}\n\nDetails: {pfad}"
            )
        except Exception:  # noqa: BLE001 — ohne Oberfläche bleibt die Logdatei
            pass
        return 1


def _run(argv: list[str] | None = None) -> int:
    argv = list(sys.argv if argv is None else argv)
    parser = argparse.ArgumentParser(prog="retrosuite", description=f"{APP_NAME} — {tr('Discs und ROMs erkennen und umwandeln')}")
    parser.add_argument("--version", action="store_true", help=tr("Version ausgeben"))
    parser.add_argument("--list-tools", action="store_true", help=tr("Werkzeugstatus ausgeben und beenden"))
    parser.add_argument(
        "--install-tools",
        nargs="*",
        metavar="ID",
        help=tr("Werkzeuge holen und beenden (ohne Angabe: alles, was fehlt)"),
    )
    parser.add_argument("paths", nargs="*", help=tr("Dateien oder Ordner, die direkt geladen werden"))
    args = parser.parse_args(argv[1:])

    # Unter Windows portabel: alles im Programmordner, TEMP dorthin umgebogen
    hinweis = prepare_portable(log=print)
    if hinweis:
        print(hinweis, file=sys.stderr)
        if not (args.version or args.list_tools or args.install_tools is not None):
            from PySide6.QtWidgets import QMessageBox

            fenster = QApplication(argv)
            QMessageBox.critical(None, APP_NAME, hinweis)
            return 1
    # Datenordner anlegen: dort liegen Werkzeuge und die Beigaben der AppImage-Fassung
    os.makedirs(data_dir(), exist_ok=True)
    registry = tools.ToolRegistry()

    if args.version:
        print(f"{APP_NAME} {__version__}")
        return 0
    if args.list_tools:
        for tool in registry.tools.values():
            print(f"{tool.spec.label:22} {tool.status_text:24} {tool.path or tools.display_hint(tool.spec)}")
        return 0

    if args.install_tools is not None:
        from .core import toolfetch

        ids = [tool_id for tool_id in args.install_tools if tool_id]
        if not ids:
            ids = toolfetch.missing()
        if not ids:
            print(tr("nichts zu tun — alle Werkzeuge sind da"))
            return 0
        erfolg, fehler = toolfetch.install_many(ids)
        print(f"{erfolg} ok, {fehler} fehlgeschlagen")
        return 0 if fehler == 0 else 1

    app = QApplication(argv)
    app.setApplicationName(APP_NAME)
    app.setApplicationVersion(__version__)
    app.setOrganizationName("aetznatron")

    from .ui.main_window import MainWindow

    pfade = list(args.paths)
    while True:
        window = MainWindow(registry)
        if pfade:
            window.add_paths(pfade)
        window.show()
        code = app.exec()
        # Sprachwechsel: Fenster neu bauen und die geladenen Sets mitnehmen
        if getattr(window, "restart_wanted", False):
            pfade = list(window.restart_paths)
            continue
        return code


if __name__ == "__main__":
    raise SystemExit(main())
