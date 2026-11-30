"""Settings page: endpoints, defaults, signing identity, runtime toggles."""

from __future__ import annotations

import uuid
from pathlib import Path

from PySide6.QtCore import Qt, QThread, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from lectmate.api import ApiClient
from lectmate.i18n import LANGUAGE_CHOICES, get_language, tr, tr_for
from lectmate.paths import ensure_config_dir, ensure_sessions_dir

from .widgets import (
    LANGUAGE_LABELS,
    SCENES,
    TRANSLATE_TARGETS,
    Card,
    detach_worker,
    fill_combo,
)


class _ResyncWorker(QThread):
    done = Signal(int)
    failed = Signal(str)

    def __init__(self, api: ApiClient, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.api = api

    def run(self) -> None:  # noqa: D401
        try:
            offset = self.api.sync_time()
        except Exception as exc:  # noqa: BLE001 - worker boundary
            self.failed.emit(str(exc) or exc.__class__.__name__)
            return
        self.done.emit(int(offset))


class SettingsPage(QWidget):
    status_message = Signal(str)
    config_saved = Signal(object)

    def __init__(self, config, api: ApiClient, parent: QWidget | None = None, *, config_path: str | Path | None = None) -> None:
        super().__init__(parent)
        self.config = config
        self.api = api
        self._config_path = Path(config_path) if config_path else None
        self._resync_worker: _ResyncWorker | None = None
        self._build()
        self.load_config()

    # ------------------------------------------------------------------
    # Construction
    # ------------------------------------------------------------------
    def _build(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        outer.addWidget(scroll)

        host = QWidget()
        host.setObjectName("scrollHost")
        root = QVBoxLayout(host)
        root.setContentsMargins(28, 24, 28, 24)
        root.setSpacing(16)

        header = QHBoxLayout()
        title_box = QVBoxLayout()
        title_box.setSpacing(2)
        title = QLabel(tr("Settings"))
        title.setObjectName("pageTitle")
        subtitle = QLabel(
            tr("Endpoints, transcription defaults, signing identity and runtime options.")
        )
        subtitle.setObjectName("muted")
        title_box.addWidget(title)
        title_box.addWidget(subtitle)
        header.addLayout(title_box)
        header.addStretch(1)
        self.save_button = QPushButton(tr("Save settings"))
        self.save_button.setObjectName("primary")
        self.save_button.clicked.connect(self.save_config)
        header.addWidget(self.save_button, 0, Qt.AlignTop)
        root.addLayout(header)

        self.error_label = QLabel("")
        self.error_label.setObjectName("errorBanner")
        self.error_label.setWordWrap(True)
        self.error_label.hide()
        root.addWidget(self.error_label)

        endpoints = Card(tr("Service endpoints"))
        endpoint_form = QFormLayout()
        endpoint_form.setHorizontalSpacing(18)
        endpoint_form.setVerticalSpacing(10)
        self.main_base_url_edit = QLineEdit()
        self.audio_base_url_edit = QLineEdit()
        self.asr_ws_url_edit = QLineEdit()
        self.translate_ws_url_edit = QLineEdit()
        self.time_url_edit = QLineEdit()
        for caption, widget in (
            (tr("Main API"), self.main_base_url_edit),
            (tr("Audio API"), self.audio_base_url_edit),
            (tr("ASR WebSocket"), self.asr_ws_url_edit),
            (tr("Translation WebSocket"), self.translate_ws_url_edit),
            (tr("Time service"), self.time_url_edit),
        ):
            widget.setMinimumWidth(420)
            endpoint_form.addRow(caption, widget)
        endpoints.body.addLayout(endpoint_form)
        root.addWidget(endpoints)

        defaults = Card(tr("Defaults"))
        defaults_form = QFormLayout()
        defaults_form.setHorizontalSpacing(18)
        defaults_form.setVerticalSpacing(10)
        self.lang_combo = QComboBox()
        self.target_combo = QComboBox()
        self.scene_combo = QComboBox()
        self.ui_language_combo = QComboBox()
        fill_combo(self.lang_combo, LANGUAGE_LABELS)
        fill_combo(self.target_combo, TRANSLATE_TARGETS)
        fill_combo(self.scene_combo, SCENES)
        for code, label in LANGUAGE_CHOICES.items():
            self.ui_language_combo.addItem(label, code)
        self.translate_enabled_check = QCheckBox(tr("Start live sessions with translation enabled"))
        defaults_form.addRow(tr("Audio language"), self.lang_combo)
        defaults_form.addRow(tr("Translation target"), self.target_combo)
        defaults_form.addRow(tr("Recording scene"), self.scene_combo)
        defaults_form.addRow(tr("Interface language"), self.ui_language_combo)
        defaults_form.addRow("", self.translate_enabled_check)
        defaults.body.addLayout(defaults_form)
        root.addWidget(defaults)

        identity = Card(tr("Signing identity"))
        identity_form = QFormLayout()
        identity_form.setHorizontalSpacing(18)
        identity_form.setVerticalSpacing(10)
        self.keyfrom_edit = QLineEdit()
        self.model_edit = QLineEdit()
        self.imei_edit = QLineEdit()
        imei_row = QHBoxLayout()
        imei_row.setSpacing(8)
        imei_row.addWidget(self.imei_edit, 1)
        self.generate_imei_button = QPushButton(tr("Generate"))
        self.generate_imei_button.clicked.connect(self._generate_imei)
        imei_row.addWidget(self.generate_imei_button)
        identity_form.addRow("keyfrom", self.keyfrom_edit)
        identity_form.addRow("model", self.model_edit)
        identity_form.addRow("imei", imei_row)
        identity.body.addLayout(identity_form)
        root.addWidget(identity)

        runtime = Card(tr("Runtime"))
        runtime_form = QFormLayout()
        runtime_form.setHorizontalSpacing(18)
        runtime_form.setVerticalSpacing(10)
        self.timeout_spin = QDoubleSpinBox()
        self.timeout_spin.setRange(1.0, 600.0)
        self.timeout_spin.setDecimals(1)
        self.timeout_spin.setSuffix(tr(" s"))
        self.poll_spin = QDoubleSpinBox()
        self.poll_spin.setRange(0.2, 60.0)
        self.poll_spin.setDecimals(1)
        self.poll_spin.setSuffix(tr(" s"))
        self.asr_log_check = QCheckBox(tr("Report ASR telemetry to /interasr/api/log"))
        self.offset_label = QLabel(tr("{sign}{offset} ms", sign="", offset=0))
        self.offset_label.setObjectName("mono")
        offset_row = QHBoxLayout()
        offset_row.setSpacing(8)
        offset_row.addWidget(self.offset_label)
        self.resync_button = QPushButton(tr("Resync time"))
        self.resync_button.clicked.connect(self.resync_time)
        offset_row.addWidget(self.resync_button)
        offset_row.addStretch(1)
        runtime_form.addRow(tr("Request timeout"), self.timeout_spin)
        runtime_form.addRow(tr("Summary poll interval"), self.poll_spin)
        runtime_form.addRow("", self.asr_log_check)
        runtime_form.addRow(tr("Clock offset"), offset_row)
        runtime.body.addLayout(runtime_form)
        root.addWidget(runtime)

        storage = Card(tr("Storage"))
        storage_row = QHBoxLayout()
        storage_row.setSpacing(8)
        self.open_config_button = QPushButton(tr("Open config folder"))
        self.open_config_button.setObjectName("ghost")
        self.open_config_button.clicked.connect(self.open_config_directory)
        self.open_sessions_button = QPushButton(tr("Open sessions folder"))
        self.open_sessions_button.setObjectName("ghost")
        self.open_sessions_button.clicked.connect(self.open_sessions_directory)
        storage_row.addWidget(self.open_config_button)
        storage_row.addWidget(self.open_sessions_button)
        storage_row.addStretch(1)
        storage.body.addLayout(storage_row)
        root.addWidget(storage)

        actions = QHBoxLayout()
        self.status_label = QLabel("")
        self.status_label.setObjectName("muted")
        actions.addWidget(self.status_label)
        actions.addStretch(1)
        root.addLayout(actions)
        root.addStretch(1)

        scroll.setWidget(host)

    # ------------------------------------------------------------------
    # Load / save
    # ------------------------------------------------------------------
    def load_config(self) -> None:
        config = self.config
        self.main_base_url_edit.setText(getattr(config, "main_base_url", ""))
        self.audio_base_url_edit.setText(getattr(config, "audio_base_url", ""))
        self.asr_ws_url_edit.setText(getattr(config, "asr_ws_url", ""))
        self.translate_ws_url_edit.setText(getattr(config, "translate_ws_url", ""))
        self.time_url_edit.setText(getattr(config, "time_url", ""))
        fill_combo(self.lang_combo, LANGUAGE_LABELS, getattr(config, "lang", "en"))
        fill_combo(self.target_combo, TRANSLATE_TARGETS, getattr(config, "target_lang", "zh-CN"))
        fill_combo(self.scene_combo, SCENES, getattr(config, "scene", "VOICE_MEMO"))
        ui_language = getattr(config, "ui_language", get_language())
        ui_index = self.ui_language_combo.findData(ui_language)
        self.ui_language_combo.setCurrentIndex(ui_index if ui_index >= 0 else 0)
        self.translate_enabled_check.setChecked(bool(getattr(config, "translate_enabled", False)))
        self.keyfrom_edit.setText(getattr(config, "keyfrom", ""))
        self.model_edit.setText(getattr(config, "model", ""))
        self.imei_edit.setText(getattr(config, "imei", ""))
        self.timeout_spin.setValue(float(getattr(config, "request_timeout", 30.0)))
        self.poll_spin.setValue(float(getattr(config, "poll_interval", 2.0)))
        self.asr_log_check.setChecked(bool(getattr(config, "send_asr_log", True)))
        self._update_offset_label(int(getattr(config, "time_offset_ms", 0)))

    def save_config(self) -> bool:
        values = {
            "main_base_url": self.main_base_url_edit.text().strip(),
            "audio_base_url": self.audio_base_url_edit.text().strip(),
            "asr_ws_url": self.asr_ws_url_edit.text().strip(),
            "translate_ws_url": self.translate_ws_url_edit.text().strip(),
            "time_url": self.time_url_edit.text().strip(),
        }
        if any(not value for value in values.values()):
            self._show_error(tr("All endpoint URLs are required."))
            return False
        if not values["main_base_url"].startswith(("http://", "https://")):
            self._show_error(tr("Main API must be an http(s) URL."))
            return False
        if not values["audio_base_url"].startswith(("http://", "https://")):
            self._show_error(tr("Audio API must be an http(s) URL."))
            return False
        if not values["time_url"].startswith(("http://", "https://")):
            self._show_error(tr("Time service must be an http(s) URL."))
            return False
        if not values["asr_ws_url"].startswith(("ws://", "wss://")):
            self._show_error(tr("ASR endpoint must be a ws(s) URL."))
            return False
        if not values["translate_ws_url"].startswith(("ws://", "wss://")):
            self._show_error(tr("Translation endpoint must be a ws(s) URL."))
            return False
        if not self.keyfrom_edit.text().strip() or not self.model_edit.text().strip():
            self._show_error(tr("keyfrom and model cannot be empty."))
            return False
        if not self.imei_edit.text().strip():
            self._show_error(tr("imei cannot be empty; use Generate to create one."))
            return False

        config = self.config
        previous_language = getattr(config, "ui_language", get_language())
        new_language = self.ui_language_combo.currentData() or "en"
        for name, value in values.items():
            setattr(config, name, value)
        config.lang = self.lang_combo.currentData() or config.lang
        config.target_lang = self.target_combo.currentData() or config.target_lang
        config.scene = self.scene_combo.currentData() or config.scene
        config.ui_language = new_language
        config.translate_enabled = self.translate_enabled_check.isChecked()
        config.keyfrom = self.keyfrom_edit.text().strip()
        config.model = self.model_edit.text().strip()
        config.imei = self.imei_edit.text().strip()
        config.request_timeout = float(self.timeout_spin.value())
        config.poll_interval = float(self.poll_spin.value())
        config.send_asr_log = self.asr_log_check.isChecked()

        try:
            saved_path = config.save(self._config_path) if self._config_path else config.save()
        except Exception as exc:  # noqa: BLE001 - persistence failure is user-facing
            self._show_error(tr("Could not save configuration: {error}", error=exc))
            return False
        self._clear_error()
        self.status_label.setText(tr("Saved to {path}", path=saved_path))
        self.status_message.emit(tr("Settings saved to {path}", path=saved_path))
        if new_language != previous_language:
            QMessageBox.information(
                self,
                tr_for(new_language, "Language changed"),
                tr_for(
                    new_language,
                    "The interface language will change after restarting LectMate Desktop.",
                ),
            )
        self.config_saved.emit(config)
        return True

    # ------------------------------------------------------------------
    # Storage folders
    # ------------------------------------------------------------------
    def open_config_directory(self) -> Path:
        """Create and open the folder that holds ``config.json``."""
        directory = ensure_config_dir()
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(directory)))
        self.status_message.emit(tr("Opened {path}", path=directory))
        return directory

    def open_sessions_directory(self) -> Path:
        """Create and open the session storage folder."""
        directory = ensure_sessions_dir()
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(directory)))
        self.status_message.emit(tr("Opened {path}", path=directory))
        return directory

    # ------------------------------------------------------------------
    # Time resync
    # ------------------------------------------------------------------
    def resync_time(self) -> None:
        if self._resync_worker is not None:
            return
        self.resync_button.setEnabled(False)
        self.resync_button.setText(tr("Resyncing…"))
        worker = _ResyncWorker(self.api, self)
        worker.done.connect(self._on_resync_done)
        worker.failed.connect(self._on_resync_failed)
        worker.finished.connect(self._on_resync_finished)
        self._resync_worker = worker
        worker.start()

    def _on_resync_done(self, offset: int) -> None:
        self.config.time_offset_ms = int(offset)
        self._update_offset_label(int(offset))
        try:
            if self._config_path:
                self.config.save(self._config_path)
            else:
                self.config.save()
        except Exception as exc:  # noqa: BLE001
            self._show_error(
                tr("Clock offset updated but could not be saved: {error}", error=exc)
            )
            return
        self.status_label.setText(tr("Clock offset updated: {offset} ms", offset=offset))
        self.status_message.emit(tr("Time resynced; offset {offset} ms", offset=offset))
        self.config_saved.emit(self.config)

    def _on_resync_failed(self, message: str) -> None:
        self._show_error(tr("Time resync failed: {message}", message=message))

    def _on_resync_finished(self) -> None:
        worker = self._resync_worker
        self._resync_worker = None
        if worker is not None:
            worker.deleteLater()
        self.resync_button.setEnabled(True)
        self.resync_button.setText(tr("Resync time"))

    def _update_offset_label(self, offset: int) -> None:
        sign = "+" if offset >= 0 else ""
        self.offset_label.setText(tr("{sign}{offset} ms", sign=sign, offset=offset))

    # ------------------------------------------------------------------
    def _generate_imei(self) -> None:
        self.imei_edit.setText(str(uuid.uuid4()))

    def _show_error(self, message: str) -> None:
        self.error_label.setText(message)
        self.error_label.show()
        self.status_message.emit(message)

    def _clear_error(self) -> None:
        self.error_label.clear()
        self.error_label.hide()

    def shutdown(self) -> None:
        if self._resync_worker is not None:
            worker = self._resync_worker
            self._resync_worker = None
            detach_worker(worker)
