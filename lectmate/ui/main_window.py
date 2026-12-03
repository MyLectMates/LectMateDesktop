"""Application shell: left rail, stacked pages, status bar."""

from __future__ import annotations

import threading
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QButtonGroup,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QPushButton,
    QStackedWidget,
    QStatusBar,
    QVBoxLayout,
    QWidget,
)

from .files_page import FilesPage
from .history_page import HistoryPage
from .live_page import LivePage
from .log_page import LogPage
from .settings_page import SettingsPage
from .summary_page import SummaryPage
from .widgets import Dot, LogBus

from lectmate.history import HistoryStore
from lectmate.i18n import tr

PAGE_NAMES = ("history", "live", "files", "summary", "settings", "log")


class MainWindow(QMainWindow):
    def __init__(
        self,
        config,
        api,
        log_bus: LogBus,
        parent: QWidget | None = None,
        *,
        config_path: str | Path | None = None,
        history_store: HistoryStore | None = None,
    ) -> None:
        super().__init__(parent)
        self.config = config
        self.api = api
        self.log_bus = log_bus
        self.history_store = history_store or HistoryStore()
        self.setWindowTitle(tr("LectMate Desktop"))
        self.setMinimumSize(1180, 760)
        self.resize(1280, 840)

        self.history_page = HistoryPage(self.history_store, log_bus=log_bus)
        self.live_page = LivePage(
            config,
            log_bus=log_bus,
            history_store=self.history_store,
            config_path=config_path,
        )
        self.files_page = FilesPage(
            api, config, history_store=self.history_store
        )
        self.summary_page = SummaryPage(api, config, history_store=self.history_store)
        self.settings_page = SettingsPage(config, api, config_path=config_path)
        self.log_page = LogPage(log_bus)
        self.pages = {
            "history": self.history_page,
            "live": self.live_page,
            "files": self.files_page,
            "summary": self.summary_page,
            "settings": self.settings_page,
            "log": self.log_page,
        }
        self._nav_buttons: dict[str, QPushButton] = {}

        self._build()
        self._connect_signals()

    # ------------------------------------------------------------------
    # Layout
    # ------------------------------------------------------------------
    def _build(self) -> None:
        root = QWidget()
        root.setObjectName("root")
        layout = QHBoxLayout(root)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self._build_rail())

        self.stack = QStackedWidget()
        for name in PAGE_NAMES:
            self.stack.addWidget(self.pages[name])
        layout.addWidget(self.stack, 1)
        self.setCentralWidget(root)

        self._build_status_bar()
        self.navigate("history")

    def _build_rail(self) -> QWidget:
        rail = QWidget()
        rail.setObjectName("rail")
        rail.setFixedWidth(220)
        layout = QVBoxLayout(rail)
        layout.setContentsMargins(18, 22, 18, 18)
        layout.setSpacing(6)

        title = QLabel("LectMate")
        title.setObjectName("appTitle")
        subtitle = QLabel(tr("Desktop transcription"))
        subtitle.setObjectName("appSubtitle")
        subtitle.setWordWrap(True)
        layout.addWidget(title)
        layout.addWidget(subtitle)
        layout.addSpacing(22)

        group = QButtonGroup(self)
        group.setExclusive(True)
        labels = {
            "history": tr("History"),
            "live": tr("Live"),
            "files": tr("Files"),
            "summary": tr("Summary"),
            "settings": tr("Settings"),
            "log": tr("Log"),
        }
        for name in PAGE_NAMES:
            button = QPushButton(labels[name])
            button.setObjectName("nav")
            button.setCheckable(True)
            button.setCursor(Qt.PointingHandCursor)
            button.clicked.connect(lambda _checked=False, page=name: self.navigate(page))
            group.addButton(button)
            layout.addWidget(button)
            self._nav_buttons[name] = button
        self._nav_group = group

        layout.addStretch(1)
        footer = QLabel(
            tr("Local sessions are saved under\nDocuments/LectMateDesktop/sessions.")
        )
        footer.setObjectName("muted")
        footer.setWordWrap(True)
        layout.addWidget(footer)
        return rail

    def _build_status_bar(self) -> None:
        bar = QStatusBar()
        bar.setSizeGripEnabled(False)
        self.setStatusBar(bar)

        self.message_label = QLabel(tr("Ready"))
        bar.addWidget(self.message_label, 1)

        self.server_dot = Dot()
        self.server_label = QLabel(self._server_text())
        bar.addPermanentWidget(self.server_dot)
        bar.addPermanentWidget(self.server_label)
        bar.addPermanentWidget(self._spacer())

        self.audio_dot = Dot()
        self.audio_label = QLabel(tr("Audio —"))
        bar.addPermanentWidget(self.audio_dot)
        bar.addPermanentWidget(self.audio_label)
        bar.addPermanentWidget(self._spacer())

        self.asr_dot = Dot()
        self.asr_label = QLabel(tr("ASR —"))
        bar.addPermanentWidget(self.asr_dot)
        bar.addPermanentWidget(self.asr_label)

        self.offset_label = QLabel("")
        self.requests_label = QLabel(tr("Requests: —"))
        self.requests_label.setObjectName("mono")
        bar.addPermanentWidget(self.offset_label)
        bar.addPermanentWidget(self.requests_label)
        self._update_offset_label()

    @staticmethod
    def _spacer() -> QWidget:
        spacer = QWidget()
        spacer.setFixedWidth(18)
        return spacer

    # ------------------------------------------------------------------
    # Wiring
    # ------------------------------------------------------------------
    def _connect_signals(self) -> None:
        self.live_page.status_message.connect(self._show_message)
        self.live_page.asr_state.connect(self._set_asr_state)
        self.live_page.audio_active.connect(self._set_audio_active)
        self.live_page.request_ids.connect(self._set_request_ids)
        self.live_page.sentences_ready.connect(self.summary_page.set_live_source)
        self.live_page.summarize_requested.connect(self._summarize_live)
        self.live_page.session_finished.connect(self._report_live_log)
        self.live_page.session_finished.connect(lambda *_: self.history_page.refresh())

        self.history_page.record_requested.connect(lambda: self.navigate("live"))
        self.history_page.import_requested.connect(lambda: self.navigate("files"))
        self.history_page.summarize_requested.connect(self._summarize_history)
        self.summary_page.history_updated.connect(lambda *_: self.history_page.refresh())

        self.files_page.status_message.connect(self._show_message)
        self.files_page.summarize_requested.connect(self._summarize_file)
        self.files_page.file_completed.connect(
            lambda label, sentences, language: self.summary_page.add_file_source(
                label, sentences, language, select=False
            )
        )
        self.files_page.file_completed.connect(lambda *_: self.history_page.refresh())

        self.summary_page.status_message.connect(self._show_message)
        self.settings_page.status_message.connect(self._show_message)
        self.settings_page.config_saved.connect(self._config_saved)

    def navigate(self, name: str | int) -> None:
        if isinstance(name, int):
            if 0 <= name < len(PAGE_NAMES):
                name = PAGE_NAMES[name]
            else:
                return
        if name not in self.pages:
            return
        self.stack.setCurrentWidget(self.pages[name])
        if name == "history":
            self.history_page.refresh()
        button = self._nav_buttons.get(name)
        if button is not None:
            button.setChecked(True)

    def current_page_name(self) -> str:
        widget = self.stack.currentWidget()
        for name, page in self.pages.items():
            if page is widget:
                return name
        return ""

    # ------------------------------------------------------------------
    # Status handlers
    # ------------------------------------------------------------------
    def _show_message(self, message: str) -> None:
        self.message_label.setText(message)

    def _set_asr_state(self, state: str) -> None:
        mapping = {
            "CONNECTED": ("ok", tr("ASR connected")),
            "RECORDING": ("ok", tr("ASR recording")),
            "CONNECTING": ("warn", tr("ASR connecting")),
            "PAUSED": ("warn", tr("ASR paused")),
            "STOPPED": ("idle", tr("ASR stopped")),
            "NORMAL": ("idle", tr("ASR idle")),
            "NO_NETWORK": ("err", tr("ASR no network")),
            "INVALID_TIME": ("err", tr("ASR clock error")),
            "ZHIYUN_ERROR": ("err", tr("ASR error")),
            "SSL_ERROR": ("err", tr("ASR connection error")),
            "OTHER_ERROR": ("err", tr("ASR error")),
            "ERROR": ("err", tr("ASR error")),
        }
        color, text = mapping.get(state, ("idle", tr("ASR {state}", state=state.lower())))
        self.asr_dot.set_status(color)
        self.asr_label.setText(text)

    def _set_audio_active(self, active: bool) -> None:
        self.audio_dot.set_status("ok" if active else "idle")
        self.audio_label.setText(tr("Audio live") if active else tr("Audio —"))

    def _set_request_ids(self, ids: list) -> None:
        if ids:
            self.requests_label.setText(tr("Requests: {ids}", ids=", ".join(str(i) for i in ids[-4:])))
        else:
            self.requests_label.setText(tr("Requests: —"))

    def _update_offset_label(self) -> None:
        offset = int(getattr(self.config, "time_offset_ms", 0) or 0)
        sign = "+" if offset >= 0 else ""
        self.offset_label.setText(tr("Clock offset {sign}{offset} ms", sign=sign, offset=offset))

    def _server_text(self) -> str:
        url = str(getattr(self.config, "main_base_url", "") or "")
        host = url.split("://", 1)[-1].split("/", 1)[0]
        return tr("Server {host}", host=host) if host else tr("Server —")

    def _config_saved(self, config) -> None:
        self.config = config
        self.server_label.setText(self._server_text())
        self._update_offset_label()
        # ApiClient owns a long-lived TimeSync; point it at edited values.
        time_sync = getattr(self.api, "time", None)
        if getattr(time_sync, "base_url", None) is not None:
            time_sync.base_url = str(getattr(config, "time_url", "") or time_sync.base_url)
            time_sync.timeout = float(getattr(config, "request_timeout", 30.0) or 30.0)
        self._show_message(tr("Settings applied"))

    # ------------------------------------------------------------------
    # Cross-page actions
    # ------------------------------------------------------------------
    def _report_live_log(
        self, request_ids: list, sentences: list, language: str, duration_ms: int
    ) -> None:
        if not request_ids or not sentences:
            return
        threading.Thread(
            target=self.api.report_asr_log,
            args=(list(request_ids), list(sentences), language, int(duration_ms), "REALTIME"),
            daemon=True,
        ).start()

    def _summarize_history(self, item) -> None:
        self.summary_page.set_history_source(item)
        self.navigate("summary")

    def _summarize_live(self, sentences: list, language: str) -> None:
        self.summary_page.set_live_source(sentences, language)
        self.navigate("summary")

    def _summarize_file(self, sentences: list, language: str, label: str) -> None:
        self.summary_page.add_file_source(label, sentences, language)
        self.navigate("summary")

    # ------------------------------------------------------------------
    def closeEvent(self, event) -> None:  # noqa: N802 - Qt API
        for page in self.pages.values():
            shutdown = getattr(page, "shutdown", None)
            if callable(shutdown):
                try:
                    shutdown()
                except Exception:  # noqa: BLE001 - closing must not raise
                    pass
        close_api = getattr(self.api, "close", None)
        if callable(close_api):
            try:
                close_api()
            except Exception:  # noqa: BLE001 - closing must not raise
                pass
        super().closeEvent(event)
