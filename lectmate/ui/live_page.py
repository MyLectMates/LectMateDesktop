"""Live recording / transcription page."""

from __future__ import annotations

import json
import threading
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from lectmate.api import TimeSync
from lectmate.asr import AsrConfig, LiveAsrSession
from lectmate.audio import AudioRecorder, AudioUnavailableError, list_audio_devices
from lectmate.config import AUDIO_SOURCES
from lectmate.i18n import tr
from lectmate.live_journal import LiveJournal
from lectmate.paths import sessions_root

from .widgets import (
    LANGUAGE_LABELS,
    SCENES,
    TRANSLATE_TARGETS,
    Badge,
    Card,
    LevelMeter,
    LogBus,
    TranscriptView,
    fill_combo,
    format_timestamp,
    timestamp_name,
)


class _LiveBridge(QObject):
    """Queued hop from ASR/audio threads onto the GUI thread."""

    state = Signal(str)
    started = Signal(str)
    sentence = Signal(object)
    translation = Signal(int, str)
    error = Signal(str)
    level = Signal(float)
    teardown_done = Signal()


class LivePage(QWidget):
    status_message = Signal(str)
    asr_state = Signal(str)
    audio_active = Signal(bool)
    request_ids = Signal(list)
    sentences_ready = Signal(list, str)
    summarize_requested = Signal(list, str)
    session_finished = Signal(list, list, str, int)

    STATE_BADGES = {
        "idle": ("Idle", "idle"),
        "recording": ("Recording", "ok"),
        "paused": ("Paused", "warn"),
        "stopping": ("Stopping…", "warn"),
        "stopped": ("Saved", "info"),
        "error": ("Error", "error"),
    }

    def __init__(
        self,
        config,
        parent: QWidget | None = None,
        *,
        log_bus: LogBus | None = None,
        history_store=None,
        config_path: str | Path | None = None,
    ) -> None:
        super().__init__(parent)
        self.config = config
        self._config_path = config_path
        self.log_bus = log_bus
        self._history_store = history_store
        self._state = "idle"
        self._sentences: list = []
        self._request_ids: list[str] = []
        self._session: LiveAsrSession | None = None
        self._recorder: AudioRecorder | None = None
        self._session_dir: Path | None = None
        self._journal: LiveJournal | None = None
        self._elapsed_ms = 0
        self._bridge = _LiveBridge(self)
        self._recorder_factory = self._default_recorder

        self._clock_timer = QTimer(self)
        self._clock_timer.setInterval(200)
        self._clock_timer.timeout.connect(self._tick_clock)

        self._build()
        self._connect_bridge()
        self._apply_state("idle")

    # ------------------------------------------------------------------
    # Construction
    # ------------------------------------------------------------------
    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(28, 24, 28, 20)
        root.setSpacing(16)

        header = QHBoxLayout()
        title_box = QVBoxLayout()
        title_box.setSpacing(2)
        title = QLabel(tr("Live transcription"))
        title.setObjectName("pageTitle")
        subtitle = QLabel(tr("Record from a microphone or system audio and watch sentences arrive in real time."))
        subtitle.setObjectName("muted")
        title_box.addWidget(title)
        title_box.addWidget(subtitle)
        header.addLayout(title_box)
        header.addStretch(1)
        self.state_badge = Badge(tr("Idle"), "idle")
        header.addWidget(self.state_badge, 0, Qt.AlignVCenter)
        root.addLayout(header)

        controls = Card()
        row = QHBoxLayout()
        row.setSpacing(16)
        row.addLayout(self._labeled_combo(tr("Language"), "lang_combo"))
        row.addLayout(self._labeled_combo(tr("Scene"), "scene_combo"))
        translate_box = QVBoxLayout()
        translate_box.setSpacing(4)
        translate_label = QLabel(tr("Translation"))
        translate_label.setObjectName("fieldLabel")
        translate_box.addWidget(translate_label)
        translate_row = QHBoxLayout()
        translate_row.setSpacing(8)
        self.translate_check = QCheckBox(tr("Translate"))
        self.target_combo = QComboBox()
        self.target_combo.setMinimumWidth(150)
        translate_row.addWidget(self.translate_check)
        translate_row.addWidget(self.target_combo)
        translate_row.addStretch(1)
        translate_box.addLayout(translate_row)
        row.addLayout(translate_box, 1)
        controls.body.addLayout(row)

        audio_row = QHBoxLayout()
        audio_row.setSpacing(16)
        audio_row.addLayout(self._labeled_combo(tr("Audio source"), "audio_source_combo"))
        audio_row.addLayout(self._labeled_combo(tr("Microphone device"), "mic_device_combo"))
        audio_row.addLayout(self._labeled_combo(tr("System audio device"), "system_device_combo"))
        audio_row.addStretch(1)
        controls.body.addLayout(audio_row)
        root.addWidget(controls)

        clock_card = Card()
        clock_row = QHBoxLayout()
        clock_row.setSpacing(14)
        self.clock_label = QLabel("00:00")
        self.clock_label.setObjectName("clock")
        clock_row.addWidget(self.clock_label)
        clock_row.addSpacing(8)
        input_label = QLabel(tr("Input level"))
        input_label.setObjectName("fieldLabel")
        clock_row.addWidget(input_label)
        self.level_meter = LevelMeter()
        self.level_meter.setMaximumWidth(240)
        clock_row.addWidget(self.level_meter, 1)
        clock_row.addStretch(1)
        self.session_label = QLabel(tr("No active session"))
        self.session_label.setObjectName("muted")
        self.session_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        clock_row.addWidget(self.session_label)
        clock_card.body.addLayout(clock_row)
        root.addWidget(clock_card)

        transcript_card = Card(tr("Transcript"))
        self.transcript = TranscriptView()
        self.transcript.setMinimumHeight(220)
        transcript_card.body.addWidget(self.transcript, 1)
        root.addWidget(transcript_card, 1)

        self.error_label = QLabel("")
        self.error_label.setObjectName("errorBanner")
        self.error_label.setWordWrap(True)
        self.error_label.hide()
        root.addWidget(self.error_label)

        actions = QHBoxLayout()
        actions.setSpacing(10)
        self.record_button = QPushButton(tr("Record"))
        self.record_button.setObjectName("primary")
        self.pause_button = QPushButton(tr("Pause"))
        self.stop_button = QPushButton(tr("Stop"))
        self.clear_button = QPushButton(tr("Clear"))
        self.export_button = QPushButton(tr("Export"))
        self.summarize_button = QPushButton(tr("Summarize session"))
        actions.addWidget(self.record_button)
        actions.addWidget(self.pause_button)
        actions.addWidget(self.stop_button)
        actions.addWidget(self.clear_button)
        actions.addWidget(self.export_button)
        actions.addStretch(1)
        actions.addWidget(self.summarize_button)
        root.addLayout(actions)

        fill_combo(self.lang_combo, LANGUAGE_LABELS, getattr(self.config, "lang", "en"))
        fill_combo(self.scene_combo, SCENES, getattr(self.config, "scene", "VOICE_MEMO"))
        fill_combo(self.target_combo, TRANSLATE_TARGETS, getattr(self.config, "target_lang", "zh-CN"))
        self.translate_check.setChecked(bool(getattr(self.config, "translate_enabled", False)))
        self.target_combo.setEnabled(self.translate_check.isChecked())
        self._populate_audio_controls()

        self.record_button.clicked.connect(self.start_recording)
        self.pause_button.clicked.connect(self.toggle_pause)
        self.stop_button.clicked.connect(self.stop_recording)
        self.clear_button.clicked.connect(self.clear_transcript)
        self.export_button.clicked.connect(self.export_transcript)
        self.summarize_button.clicked.connect(self._request_summary)
        self.translate_check.toggled.connect(self.target_combo.setEnabled)
        self.lang_combo.currentIndexChanged.connect(self._language_changed)
        self.audio_source_combo.currentIndexChanged.connect(self._audio_source_changed)
        self.mic_device_combo.currentIndexChanged.connect(self._audio_device_changed)
        self.system_device_combo.currentIndexChanged.connect(self._audio_device_changed)
        self._language_changed()

    def _labeled_combo(self, label: str, attr: str) -> QVBoxLayout:
        box = QVBoxLayout()
        box.setSpacing(4)
        caption = QLabel(label)
        caption.setObjectName("fieldLabel")
        combo = QComboBox()
        combo.setMinimumWidth(180)
        setattr(self, attr, combo)
        box.addWidget(caption)
        box.addWidget(combo)
        return box

    # ------------------------------------------------------------------
    # Audio source selection
    # ------------------------------------------------------------------
    def _populate_audio_controls(self) -> None:
        source = (getattr(self.config, "audio_source", "") or "").strip().lower()
        if source not in AUDIO_SOURCES:
            source = "mic"
        self.config.audio_source = source
        self.audio_source_combo.addItem(tr("Microphone"), "mic")
        self.audio_source_combo.addItem(tr("System audio"), "system")
        self.audio_source_combo.addItem(tr("Microphone + system audio"), "both")
        index = self.audio_source_combo.findData(source)
        self.audio_source_combo.setCurrentIndex(index if index >= 0 else 0)

        try:
            devices = list(list_audio_devices() or [])
        except Exception:  # noqa: BLE001 - device backends may be unavailable
            devices = []
        microphones = [d for d in devices if not getattr(d, "loopback", False)]
        speakers = [d for d in devices if getattr(d, "loopback", False)]
        self._fill_device_combo(
            self.mic_device_combo,
            tr("Default microphone"),
            microphones,
            getattr(self.config, "mic_device", ""),
        )
        self._fill_device_combo(
            self.system_device_combo,
            tr("Default speakers"),
            speakers,
            getattr(self.config, "system_device", ""),
        )
        self._update_audio_device_enabled()

    def _fill_device_combo(self, combo, default_label, devices, saved_id) -> None:
        combo.addItem(default_label, "")
        seen = {""}
        for device in devices:
            device_id = str(getattr(device, "id", "") or "")
            if device_id in seen:
                continue
            seen.add(device_id)
            combo.addItem(str(getattr(device, "name", "") or device_id), device_id)
        wanted = str(saved_id or "").strip()
        index = combo.findData(wanted) if wanted else 0
        if index < 0:
            # Enumeration can be temporarily empty (backend unavailable) or
            # the endpoint can be unplugged.  Keep the saved id selectable
            # instead of silently erasing it; the user can still pick Default.
            combo.addItem(tr("Saved device (unavailable)"), wanted)
            index = combo.count() - 1
        combo.setCurrentIndex(index)

    def _audio_selection(self) -> tuple[str, str, str]:
        return (
            self.audio_source_combo.currentData() or "mic",
            self.mic_device_combo.currentData() or "",
            self.system_device_combo.currentData() or "",
        )

    def _audio_source_changed(self, *_args) -> None:
        self._update_audio_device_enabled()
        self._persist_audio_selection()

    def _audio_device_changed(self, *_args) -> None:
        self._persist_audio_selection()

    def _update_audio_device_enabled(self) -> None:
        unlocked = self._state not in ("recording", "paused", "stopping")
        source = self.audio_source_combo.currentData() or "mic"
        self.audio_source_combo.setEnabled(unlocked)
        self.mic_device_combo.setEnabled(unlocked and source in ("mic", "both"))
        self.system_device_combo.setEnabled(unlocked and source in ("system", "both"))

    def _persist_audio_selection(self) -> None:
        source, mic_device, system_device = self._audio_selection()
        self.config.audio_source = source
        self.config.mic_device = mic_device
        self.config.system_device = system_device
        try:
            self.config.save(self._config_path)
        except Exception as exc:  # noqa: BLE001 - best effort, keep recording usable
            self.status_message.emit(tr("Could not save audio settings: {error}", error=exc))

    def _connect_bridge(self) -> None:
        self._bridge.state.connect(self._on_asr_state)
        self._bridge.started.connect(self._on_session_started)
        self._bridge.sentence.connect(self._on_sentence)
        self._bridge.translation.connect(self._on_translation)
        self._bridge.error.connect(self._on_asr_error)
        self._bridge.level.connect(self.level_meter.set_level)
        self._bridge.teardown_done.connect(self._on_teardown_done)

    # ------------------------------------------------------------------
    # Public state
    # ------------------------------------------------------------------
    @property
    def sentences(self) -> list:
        return list(self._sentences)

    @property
    def language(self) -> str:
        return self.lang_combo.currentData() or getattr(self.config, "lang", "en")

    @property
    def is_active(self) -> bool:
        return self._state in ("recording", "paused")

    # ------------------------------------------------------------------
    # Factories (overridable by tests)
    # ------------------------------------------------------------------
    def _default_recorder(self, session: LiveAsrSession) -> AudioRecorder:
        source, mic_device, system_device = self._audio_selection()
        return AudioRecorder(
            on_pcm=session.feed_pcm,
            on_level=self._bridge.level.emit,
            source=source,
            mic_device=mic_device,
            system_device=system_device,
        )

    def _session_config(self) -> AsrConfig:
        lang = self.language
        translate_to = self.target_combo.currentData() if self.translate_check.isChecked() else None
        return AsrConfig(
            lang=lang,
            translate_to=translate_to,
            audio_language=lang,
            translate_ws_url=str(getattr(self.config, "translate_ws_url", "") or AsrConfig.translate_ws_url),
        )

    def _time_source(self) -> TimeSync:
        return TimeSync(
            str(getattr(self.config, "time_url", "") or "https://interflow.youdao.com/api/time/now"),
            initial_offset_ms=int(getattr(self.config, "time_offset_ms", 0) or 0),
            timeout=float(getattr(self.config, "request_timeout", 30.0) or 30.0),
        )

    # ------------------------------------------------------------------
    # Recording lifecycle
    # ------------------------------------------------------------------
    def start_recording(self) -> None:
        if self._state in ("recording", "paused"):
            return
        self._clear_error()
        self._persist_audio_selection()
        self._sentences = []
        self._request_ids = []
        self.transcript.clear_rows()
        self.request_ids.emit([])
        self._elapsed_ms = 0
        self.clock_label.setText("00:00")
        self.level_meter.set_level(0.0)

        try:
            self._session_dir = self._new_session_dir()
            wav_path = self._session_dir / "audio.wav"
            if self._history_store is not None:
                self._history_store.begin_live(
                    self._session_dir,
                    title=None,
                    language=self.language,
                    scene=self.scene_combo.currentData(),
                    audio_file="audio.wav",
                    request_ids=[],
                    sentences=[],
                )
            self._journal = LiveJournal(
                self._session_dir / "transcript.json",
                {
                    "created_at": datetime.now().isoformat(timespec="seconds"),
                    "source": "live",
                    "title": self._session_dir.name,
                    "language": self.language,
                    "scene": self.scene_combo.currentData(),
                    "duration_ms": 0,
                    "request_ids": [],
                    "sentences": [],
                    "status": "recording",
                },
            )
            session = LiveAsrSession(
                self._session_config(),
                on_state=self._bridge.state.emit,
                on_started=self._bridge.started.emit,
                on_sentence=self._bridge.sentence.emit,
                on_translation=self._bridge.translation.emit,
                on_error=self._bridge.error.emit,
                base_url=str(getattr(self.config, "asr_ws_url", "") or "wss://openapi-sg.youdao.com/stream_asropenapi"),
                time_source=self._time_source(),
            )
            self._session = session
            session.start()
            recorder = self._recorder_factory(session)
            self._recorder = recorder
            recorder.start(str(wav_path))
        except AudioUnavailableError as exc:
            self._log("error", f"audio source unavailable: {exc}")
            self._fail_start(tr("Audio source unavailable: {error}", error=exc))
            return
        except Exception as exc:  # noqa: BLE001 - surfaced to the user, not swallowed
            self._log("error", f"could not start recording: {exc}")
            self._fail_start(tr("Could not start recording: {error}", error=exc))
            return

        self._apply_state("recording")
        self.session_label.setText(self._session_dir.name)
        self._log(
            "info",
            f"live session started lang={self.language} translate={self.target_combo.currentData() if self.translate_check.isChecked() else '-'}",
        )
        self.asr_state.emit("CONNECTING")
        self.audio_active.emit(True)
        self.status_message.emit(tr("Recording started — saving to {path}", path=self._session_dir))
        self._clock_timer.start()

    def toggle_pause(self) -> None:
        if self._state == "recording":
            if not self._pause_capture():
                return
            try:
                if self._session is not None:
                    self._session.pause()
            except Exception as exc:  # noqa: BLE001
                self._show_error(tr("Pause failed: {error}", error=exc))
            self._elapsed_ms = self._current_elapsed()
            self._clock_timer.stop()
            self.clock_label.setText(self._format_clock(self._elapsed_ms))
            self._apply_state("paused")
            self.asr_state.emit("PAUSED")
            self._log("info", f"live session paused at {self._elapsed_ms} ms")
            if self._journal is not None:
                self._journal.update(
                    self._sentences,
                    duration_ms=self._elapsed_ms,
                    request_ids=self._request_ids,
                )
            self.status_message.emit(tr("Recording paused"))
        elif self._state == "paused":
            if not self._resume_capture():
                return
            try:
                if self._session is not None:
                    self._session.resume()
            except Exception as exc:  # noqa: BLE001
                self._show_error(tr("Resume failed: {error}", error=exc))
                return
            self._apply_state("recording")
            self.asr_state.emit("RECORDING")
            self._log("info", "live session resumed")
            self.status_message.emit(tr("Recording resumed"))
            self._clock_timer.start()

    def _pause_capture(self) -> bool:
        recorder = self._recorder
        pause = getattr(recorder, "pause", None)
        if callable(pause):
            try:
                pause()
            except Exception as exc:  # noqa: BLE001
                self._show_error(tr("Could not pause the audio source: {error}", error=exc))
                return False
        return True

    def _resume_capture(self) -> bool:
        recorder = self._recorder
        resume = getattr(recorder, "resume", None)
        if callable(resume):
            try:
                resume()
            except Exception as exc:  # noqa: BLE001
                self._show_error(tr("Could not resume the audio source: {error}", error=exc))
                return False
        return True

    def stop_recording(self) -> None:
        if self._state not in ("recording", "paused"):
            return
        self._elapsed_ms = self._current_elapsed()
        self._log("info", f"live session stopping after {self._elapsed_ms} ms")
        self._clock_timer.stop()
        self.clock_label.setText(self._format_clock(self._elapsed_ms))
        self.level_meter.set_level(0.0)
        self.audio_active.emit(False)
        self._apply_state("stopping")

        session, recorder = self._session, self._recorder
        self._session = None
        self._recorder = None
        if recorder is not None:
            try:
                recorder.stop()
            except Exception:  # noqa: BLE001 - stop path still finishes
                pass
        if session is None:
            self._finish_stop()
            return
        threading.Thread(
            target=self._run_teardown,
            args=(session,),
            name="lectmate-live-stop",
            daemon=True,
        ).start()

    def _run_teardown(self, session: LiveAsrSession) -> None:
        try:
            session.stop()
        except Exception:  # noqa: BLE001 - teardown path
            pass
        try:
            self._bridge.teardown_done.emit()
        except RuntimeError:
            pass

    def _on_teardown_done(self) -> None:
        if self._state == "stopping":
            self._finish_stop()

    def _finish_stop(self) -> None:
        self._apply_state("stopped")
        self.asr_state.emit("STOPPED")
        self._finalize_journal()
        saved = self._persist_session()
        if saved is not None:
            self._log("info", f"session saved: {saved}")
            self.session_label.setText(tr("Saved {name}", name=saved.name))
            self.status_message.emit(tr("Session saved to {path}", path=saved.parent))
        else:
            self.status_message.emit(tr("Session stopped"))
        self.sentences_ready.emit(list(self._sentences), self.language)
        self.session_finished.emit(
            list(self._request_ids), list(self._sentences), self.language, int(self._elapsed_ms)
        )

    def clear_transcript(self) -> None:
        if self._state in ("recording", "paused"):
            return
        self._sentences = []
        self._request_ids = []
        self.transcript.clear_rows()
        self.request_ids.emit([])
        self._elapsed_ms = 0
        self.clock_label.setText("00:00")
        self.session_label.setText(tr("No active session"))
        self._session_dir = None
        self._apply_state("idle")
        self.status_message.emit(tr("Transcript cleared"))

    def shutdown(self) -> None:
        """Stop capture/ASR when the window closes; never raise."""
        self._clock_timer.stop()
        if self._state in ("recording", "paused", "stopping"):
            if self._state != "stopping":
                self._elapsed_ms = self._current_elapsed()
            self._stop_audio(wait_for_asr=False)
            self._finalize_journal()
            self._persist_session()
            self._state = "stopped"

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    def _stop_audio(self, *, wait_for_asr: bool = False) -> None:
        """Stop capture on the GUI thread; close ASR off-thread by default.

        ``AudioRecorder.stop`` finalizes the local WAV and is normally
        quick. ``LiveAsrSession.stop`` can wait on socket/translation joins for
        many seconds, so the Stop button must never call it synchronously.
        """
        session, recorder = self._session, self._recorder
        self._session = None
        self._recorder = None
        if recorder is not None:
            try:
                recorder.stop()
            except Exception:  # noqa: BLE001 - shutdown path
                pass
        if session is None:
            return
        if wait_for_asr:
            self._stop_session(session)
            return
        threading.Thread(
            target=self._stop_session,
            args=(session,),
            name="lectmate-live-stop",
            daemon=True,
        ).start()

    @staticmethod
    def _stop_session(session: LiveAsrSession) -> None:
        try:
            session.stop()
        except Exception:  # noqa: BLE001 - teardown path
            pass

    def _fail_start(self, message: str) -> None:
        self._finalize_journal()
        if self._session_dir is not None:
            self._persist_session(status="failed")
        self._stop_audio(wait_for_asr=False)
        self._clock_timer.stop()
        self._apply_state("error")
        self.audio_active.emit(False)
        self.asr_state.emit("ERROR")
        self._show_error(message)

    def _finalize_journal(self) -> None:
        journal = self._journal
        if journal is None:
            return
        self._journal = None
        try:
            journal.update(
                self._sentences,
                duration_ms=self._elapsed_ms,
                request_ids=self._request_ids,
                status="complete",
            )
        finally:
            journal.close()

    def _new_session_dir(self) -> Path:
        root = sessions_root()
        root.mkdir(parents=True, exist_ok=True)
        stamp = timestamp_name()
        candidate = root / stamp
        suffix = 1
        while candidate.exists():
            candidate = root / f"{stamp}-{suffix}"
            suffix += 1
        candidate.mkdir(parents=True)
        return candidate

    def _persist_session(self, *, status: str = "complete") -> Path | None:
        if self._session_dir is None:
            return None
        if self._history_store is not None:
            try:
                item = self._history_store.finalize_live(
                    self._session_dir,
                    title=None,
                    language=self.language,
                    scene=self.scene_combo.currentData(),
                    duration_ms=int(self._elapsed_ms),
                    request_ids=list(self._request_ids),
                    sentences=list(self._sentences),
                    status=status,
                )
                return item.directory / "transcript.json"
            except Exception as exc:  # noqa: BLE001 - keep the UI usable
                self._log("error", f"history finalize failed: {exc}")
                self._show_error(tr("Could not save this session to history: {error}", error=exc))
        return self._save_transcript()

    def _save_transcript(self) -> Path | None:
        if self._session_dir is None:
            return None
        payload = {
            "created_at": datetime.now().isoformat(timespec="seconds"),
            "language": self.language,
            "scene": self.scene_combo.currentData(),
            "duration_ms": int(self._elapsed_ms),
            "request_ids": list(self._request_ids),
            "sentences": [
                {
                    "sentence": s.sentence,
                    "type": s.type,
                    "bg": s.bg,
                    "ed": s.ed,
                    "translate": getattr(s, "translate", None),
                }
                for s in self._sentences
            ],
        }
        path = self._session_dir / "transcript.json"
        try:
            path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError as exc:
            self._show_error(tr("Could not save transcript: {error}", error=exc))
            return None
        return path

    def _current_elapsed(self) -> int:
        if self._recorder is not None:
            try:
                return int(self._recorder.elapsed_ms)
            except Exception:  # noqa: BLE001
                pass
        if self._session is not None:
            try:
                return int(self._session.elapsed_ms)
            except Exception:  # noqa: BLE001
                pass
        return self._elapsed_ms

    @staticmethod
    def _format_clock(ms: int) -> str:
        total = max(0, int(ms) // 1000)
        hours, rem = divmod(total, 3600)
        minutes, seconds = divmod(rem, 60)
        if hours:
            return f"{hours}:{minutes:02d}:{seconds:02d}"
        return f"{minutes:02d}:{seconds:02d}"

    def _tick_clock(self) -> None:
        if self._state in ("recording", "paused"):
            error = getattr(self._recorder, "callback_error", None)
            if error is not None:
                self._log("error", f"audio capture stopped: {error}")
                self.stop_recording()
                self._show_error(tr("Audio capture stopped: {error}", error=error))
                return
        if self._state == "recording":
            self._elapsed_ms = self._current_elapsed()
            self.clock_label.setText(self._format_clock(self._elapsed_ms))
            if self._journal is not None:
                self._journal.update(
                    self._sentences,
                    duration_ms=self._elapsed_ms,
                    request_ids=self._request_ids,
                )

    def _apply_state(self, state: str) -> None:
        self._state = state
        label, tone = self.STATE_BADGES.get(state, ("Idle", "idle"))
        self.state_badge.set_badge(tr(label), tone)
        active = state in ("recording", "paused")
        busy = state == "stopping"
        self.record_button.setEnabled(not active and not busy)
        self.pause_button.setEnabled(active)
        self.pause_button.setText(tr("Resume") if state == "paused" else tr("Pause"))
        self.stop_button.setEnabled(active)
        self.clear_button.setEnabled(not active and not busy and bool(self._sentences))
        self.export_button.setEnabled(not active and not busy and bool(self._sentences))
        self.summarize_button.setEnabled(not active and not busy and bool(self._sentences))
        self.lang_combo.setEnabled(not active and not busy)
        self.scene_combo.setEnabled(not active and not busy)
        self.translate_check.setEnabled(not active and not busy)
        self.target_combo.setEnabled(not active and not busy and self.translate_check.isChecked())
        self._update_audio_device_enabled()

    def _language_changed(self) -> None:
        self.translate_check.setEnabled(self._state not in ("recording", "paused"))

    def _request_summary(self) -> None:
        if not self._sentences:
            return
        self.summarize_requested.emit(list(self._sentences), self.language)

    def _log(self, level: str, message: str) -> None:
        if self.log_bus is not None:
            self.log_bus.log(level, message)

    def _show_error(self, message: str) -> None:
        self.error_label.setText(message)
        self.error_label.show()
        self.status_message.emit(message)

    def _clear_error(self) -> None:
        self.error_label.clear()
        self.error_label.hide()

    # ------------------------------------------------------------------
    # Bridge handlers
    # ------------------------------------------------------------------
    def _on_asr_state(self, state: str) -> None:
        self._log("info", f"ASR state: {state}")
        self.asr_state.emit(state)
        mapping = {
            "NORMAL": ("Idle", "idle"),
            "CONNECTED": ("Connected", "ok"),
            "CONNECTING": ("Connecting", "info"),
            "NO_NETWORK": ("No network", "error"),
            "INVALID_TIME": ("Clock out of sync", "warn"),
            "ZHIYUN_ERROR": ("ASR error", "error"),
            "SSL_ERROR": ("Connection failed", "error"),
            "OTHER_ERROR": ("ASR error", "error"),
            "PAUSED": ("Paused", "warn"),
            "RECORDING": ("Recording", "ok"),
            "STOPPED": ("Saved", "info"),
            "ERROR": ("Error", "error"),
        }
        label, tone = mapping.get(state)
        state_label = tr(label) if label else state
        if label and self._state in ("recording", "paused"):
            self.state_badge.set_badge(state_label, tone)
        self.status_message.emit(tr("ASR state: {state}", state=state_label))
        if state in ("CONNECTED", "RECORDING") and self._state in ("recording", "paused"):
            # A successful reconnect supersedes the previous transport error.
            self._clear_error()
        if state == "INVALID_TIME":
            self._show_error(
                tr(
                    "The server clock rejected this connection. "
                    "Use Settings → Resync time and try again."
                )
            )
        elif state == "NO_NETWORK":
            self._show_error(
                tr(
                    "No network connection. The local WAV keeps recording, "
                    "but transcription is offline."
                )
            )

    def _on_session_started(self, request_id: str) -> None:
        self._log("info", f"ASR request started: {request_id}")
        self._clear_error()
        if request_id and request_id not in self._request_ids:
            self._request_ids.append(request_id)
            self.request_ids.emit(list(self._request_ids))
            if self._journal is not None:
                self._journal.update(
                    self._sentences,
                    duration_ms=self._current_elapsed(),
                    request_ids=self._request_ids,
                )

    def _on_sentence(self, sentence) -> None:
        if sentence is None:
            return
        self._log(
            "debug",
            f"ASR sentence type={getattr(sentence, 'type', 0)} bg={getattr(sentence, 'bg', 0)} "
            f"ed={getattr(sentence, 'ed', 0)} text={getattr(sentence, 'sentence', '')!r}",
        )
        if self._sentences and getattr(self._sentences[-1], "type", 0) == 1:
            self._sentences.pop()
        self._sentences.append(sentence)
        self.transcript.append_sentence(sentence)
        if self._journal is not None:
            self._journal.update(
                self._sentences,
                duration_ms=self._current_elapsed(),
                request_ids=self._request_ids,
            )
        self.clear_button.setEnabled(self._state not in ("recording", "paused"))
        self.export_button.setEnabled(self._state not in ("recording", "paused"))
        self.summarize_button.setEnabled(self._state not in ("recording", "paused"))

    def _on_translation(self, index: int, text: str) -> None:
        self._log("debug", f"ASR translation index={index} text={text!r}")
        if 0 <= index < len(self._sentences):
            self._sentences[index].translate = text
            self.transcript.update_translation(index, text)

    def _on_asr_error(self, message: str) -> None:
        self._log("error", f"ASR error: {message}")
        self._show_error(tr("ASR error: {message}", message=message))

    # ------------------------------------------------------------------
    # Export
    # ------------------------------------------------------------------
    def export_transcript(self) -> None:
        if not self._sentences:
            return
        directory = str(self._session_dir) if self._session_dir else str(sessions_root())
        default = str(Path(directory) / "transcript.json")
        path, chosen = QFileDialog.getSaveFileName(
            self,
            tr("Export transcript"),
            default,
            tr("JSON (*.json);;Text (*.txt)"),
        )
        if not path:
            return
        try:
            if path.lower().endswith(".txt") or "Text" in chosen:
                lines = []
                for s in self._sentences:
                    lines.append(f"[{format_timestamp(s.bg)}]")
                    lines.append(s.sentence)
                    if getattr(s, "translate", None):
                        lines.append(s.translate)
                    lines.append("")
                Path(path).write_text("\n".join(lines), encoding="utf-8")
            else:
                payload = [
                    {
                        "sentence": s.sentence,
                        "type": s.type,
                        "bg": s.bg,
                        "ed": s.ed,
                        "translate": getattr(s, "translate", None),
                    }
                    for s in self._sentences
                ]
                Path(path).write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError as exc:
            self._show_error(tr("Export failed: {error}", error=exc))
            return
        self._log("info", f"transcript exported: {path}")
        self.status_message.emit(tr("Exported transcript to {path}", path=path))
        QMessageBox.information(
            self,
            tr("Export complete"),
            tr("Saved transcript to:\n{path}", path=path),
        )
