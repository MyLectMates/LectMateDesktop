"""QApplication bootstrap for the desktop client."""

from __future__ import annotations

import os
import sys
from pathlib import Path

from PySide6.QtWidgets import QApplication

from lectmate.api import ApiClient
from lectmate.config import AppConfig
from lectmate.i18n import set_language
from lectmate.resources import application_icon, resource_path
from lectmate.ui.widgets import LogBus

_THEME_PATH = resource_path("lectmate/ui/theme.qss")


def load_stylesheet() -> str:
    try:
        return _THEME_PATH.read_text(encoding="utf-8")
    except OSError:
        return ""


def create_app(argv: list[str] | None = None) -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication(list(argv) if argv is not None else sys.argv)
    app.setApplicationName("LectMate Desktop")
    app.setOrganizationName("LectMate")
    app.setStyle("Fusion")
    app.setStyleSheet(load_stylesheet())
    icon = application_icon()
    if not icon.isNull():
        app.setWindowIcon(icon)
    return app


def build_window(
    config: AppConfig | None = None,
    api: ApiClient | None = None,
    log_bus: LogBus | None = None,
    config_path: str | Path | None = None,
    *,
    language: str | None = None,
) -> MainWindow:
    if config is None:
        config = AppConfig.load(config_path) if config_path else AppConfig.load()
    chosen = language or getattr(config, "ui_language", "en")
    try:
        set_language(chosen)
    except ValueError:
        set_language("en")
    if log_bus is None:
        log_bus = LogBus()
    if api is None:
        api = ApiClient(config, log_sink=log_bus)
    # Import the UI (and therefore the audio backend) only after QApplication
    # exists.  soundcard initializes COM on import; doing that first would put
    # the GUI thread in an MTA and break Qt's OleInitialize.
    from lectmate.ui.main_window import MainWindow

    window = MainWindow(config, api, log_bus, config_path=config_path)
    icon = application_icon()
    if not icon.isNull():
        window.setWindowIcon(icon)
    return window


def _parse_args(raw: list[str]) -> tuple[list[str], str | None, bool]:
    """Split Qt args from ``--lang`` and ``--smoke``."""
    qt_args: list[str] = []
    language: str | None = None
    smoke = False
    index = 0
    while index < len(raw):
        arg = raw[index]
        if arg == "--smoke":
            smoke = True
        elif arg == "--lang" and index + 1 < len(raw):
            language = raw[index + 1]
            index += 1
        elif arg.startswith("--lang="):
            language = arg.split("=", 1)[1]
        else:
            qt_args.append(arg)
        index += 1
    return qt_args, language, smoke


def main(argv: list[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    qt_args, language, smoke = _parse_args(raw)
    if smoke:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = create_app([sys.argv[0], *qt_args] if argv is None else qt_args)
    window = build_window(language=language)
    window.show()
    if smoke:
        app.processEvents()
        # The one-file bundle can start without its soundcard/cffi data and
        # silently lose capture.  Treat a failed backend import as a smoke
        # failure so the release workflow catches it.
        from lectmate.audio import audio_backend_available

        audio_ok = audio_backend_available()
        window.close()
        app.processEvents()
        return 0 if audio_ok else 3
    return app.exec()
