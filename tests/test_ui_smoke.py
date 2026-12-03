"""Offscreen Qt smoke tests for the desktop UI.

The UI depends on four core modules. When they are not present yet (or are
still being written by another agent) minimal fakes are injected so the UI
contract itself can be exercised. Real modules are always preferred.
"""

from __future__ import annotations

import json
import os
import sys
import time
import types
import uuid
import wave
from dataclasses import dataclass, field
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


# ---------------------------------------------------------------------------
# Core module availability / fakes
# ---------------------------------------------------------------------------

def _core_ready() -> bool:
    try:
        from lectmate.api import ApiClient, ApiError  # noqa: F401
        from lectmate.asr import AsrConfig, LiveAsrSession  # noqa: F401
        from lectmate.audio import AudioRecorder, AudioUnavailableError, list_audio_devices  # noqa: F401
        from lectmate.config import AppConfig  # noqa: F401
        from lectmate.models import Sentence, SummaryJob  # noqa: F401
    except Exception:
        return False
    return True


def _install_fakes() -> None:
    models = types.ModuleType("lectmate.models")

    @dataclass
    class Sentence:
        sentence: str
        type: int = 0
        bg: int = 0
        ed: int = 0
        translate: str | None = None

    @dataclass
    class SubPoint:
        sub_key_point: str = ""
        detailed_analysis: str = ""

    @dataclass
    class KeyPoint:
        key_point: str = ""
        sub_key_points: list = field(default_factory=list)

    @dataclass
    class Summary:
        title: str = ""
        key_points: list = field(default_factory=list)
        conclusion: str = ""

    @dataclass
    class SummaryJob:
        process_id: str
        status: str
        summary: Summary | None = None
        target_language: str = ""
        mode: str = "SENTENCE"

    @dataclass
    class FileJob:
        request_id: str
        path: str
        status: str = "prepare"
        progress: float = 0.0
        sentences: list = field(default_factory=list)
        error: str | None = None

    for name, value in list(locals().items()):
        if name in {"Sentence", "SubPoint", "KeyPoint", "Summary", "SummaryJob", "FileJob"}:
            setattr(models, name, value)

    config_mod = types.ModuleType("lectmate.config")

    @dataclass
    class AppConfig:
        main_base_url: str = "https://web.itranscribe.co"
        audio_base_url: str = "https://openapi-sg.youdao.com"
        asr_ws_url: str = "wss://openapi-sg.youdao.com/stream_asropenapi"
        translate_ws_url: str = "wss://inter.youdao.com/interds/ws/translate"
        time_url: str = "https://interflow.youdao.com/api/time/now"
        keyfrom: str = "classtranslate.2.4.2.android"
        model: str = "Desktop"
        imei: str = field(default_factory=lambda: str(uuid.uuid4()))
        lang: str = "en"
        target_lang: str = "zh-CN"
        translate_enabled: bool = False
        send_asr_log: bool = True
        scene: str = "VOICE_MEMO"
        audio_source: str = "mic"
        mic_device: str = ""
        system_device: str = ""
        time_offset_ms: int = 0
        request_timeout: float = 30.0
        poll_interval: float = 2.0

        @classmethod
        def load(cls, path=None) -> "AppConfig":
            target = Path(path) if path else cls.config_path()
            if target.exists():
                data = json.loads(target.read_text(encoding="utf-8"))
                allowed = {f.name for f in cls.__dataclass_fields__.values()}  # type: ignore[attr-defined]
                return cls(**{k: v for k, v in data.items() if k in allowed})
            return cls()

        def save(self, path=None) -> Path:
            target = Path(path) if path else self.config_path()
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(
                json.dumps({k: getattr(self, k) for k in self.__dataclass_fields__}, indent=2),
                encoding="utf-8",
            )
            return target

        @staticmethod
        def config_path() -> Path:
            base = os.environ.get("APPDATA") or str(Path.home())
            return Path(base) / "LectMateDesktop" / "config.json"

    config_mod.AppConfig = AppConfig
    config_mod.AUDIO_SOURCES = ("mic", "system", "both")

    api_mod = types.ModuleType("lectmate.api")

    class ApiError(Exception):
        pass

    class ApiClient:
        def __init__(self, config, log_sink=None):
            self.config = config
            self.log_sink = log_sink

        def sync_time(self) -> int:
            return 0

        def transcribe_file(self, path, lang, on_stage=None, should_cancel=None, on_request_id=None):
            if on_stage:
                on_stage("prepare", 0.0)
                on_stage("result", 1.0)
            if on_request_id:
                on_request_id("fake-request")
            return [Sentence(sentence=f"fake {Path(path).name}")]

        def report_asr_log(self, *args, **kwargs):
            return None

        def submit_summary(self, sentences, target_language, mode):
            return SummaryJob(process_id="proc-fake", status="GENERATING", target_language=target_language, mode=mode)

        def poll_summary(self, process_id, on_progress=None, should_cancel=None):
            if on_progress:
                on_progress(1.0)
            return SummaryJob(
                process_id=process_id,
                status="SUCCESS",
                summary=Summary(title="Fake", key_points=[KeyPoint("Point")], conclusion="Done"),
            )

        def keywords(self, sentences, language):
            return ["matrix", "vector"]

    api_mod.ApiClient = ApiClient
    api_mod.ApiError = ApiError

    audio_mod = types.ModuleType("lectmate.audio")

    class AudioUnavailableError(RuntimeError):
        pass

    @dataclass(frozen=True)
    class AudioDevice:
        id: str
        name: str
        loopback: bool = False

    class AudioRecorder:
        def __init__(
            self,
            on_pcm,
            on_level=None,
            *,
            source="mic",
            mic_device=None,
            system_device=None,
            sample_rate=16000,
            block_frames=1600,
            clock=None,
            checkpoint_interval=2.0,
        ):
            self.on_pcm = on_pcm
            self.on_level = on_level
            self.source = source
            self.mic_device = mic_device
            self.system_device = system_device
            self.sample_rate = sample_rate
            self.block_frames = block_frames
            self.checkpoint_interval = checkpoint_interval
            self._elapsed = 0

        def start(self, wav_path=None):
            self.wav_path = wav_path

        def pause(self):
            pass

        def resume(self):
            pass

        def stop(self):
            pass

        close = stop

        @property
        def elapsed_ms(self):
            return self._elapsed

    audio_mod.AudioUnavailableError = AudioUnavailableError
    audio_mod.AudioDevice = AudioDevice
    audio_mod.AudioRecorder = AudioRecorder
    audio_mod.list_audio_devices = lambda: [
        AudioDevice("fake-mic", "Fake Microphone"),
        AudioDevice("fake-speakers", "Fake Speakers", loopback=True),
    ]

    asr_mod = types.ModuleType("lectmate.asr")

    @dataclass
    class AsrConfig:
        lang: str = "en"
        translate_to: str | None = None
        audio_language: str = "en"
        chunk_ms: int = 100

    class LiveAsrSession:
        def __init__(
            self,
            config,
            on_state=None,
            on_started=None,
            on_sentence=None,
            on_translation=None,
            on_error=None,
        ):
            self.config = config
            self.on_state = on_state
            self.on_started = on_started
            self.on_sentence = on_sentence
            self.on_translation = on_translation
            self.on_error = on_error
            self._ids: list[str] = []
            self._elapsed = 0

        @property
        def request_ids(self):
            return list(self._ids)

        @property
        def elapsed_ms(self):
            return self._elapsed

        def start(self, wav_path=None):
            self._ids.append("fake-request")
            if self.on_started:
                self.on_started("fake-request")
            if self.on_state:
                self.on_state("CONNECTED")

        def feed_pcm(self, pcm: bytes) -> None:
            pass

        def pause(self):
            if self.on_state:
                self.on_state("PAUSED")

        def resume(self):
            if self.on_state:
                self.on_state("RECORDING")

        def stop(self):
            if self.on_state:
                self.on_state("NORMAL")

    asr_mod.AsrConfig = AsrConfig
    asr_mod.LiveAsrSession = LiveAsrSession

    sys.modules["lectmate.models"] = models
    sys.modules["lectmate.config"] = config_mod
    sys.modules["lectmate.api"] = api_mod
    sys.modules["lectmate.audio"] = audio_mod
    sys.modules["lectmate.asr"] = asr_mod


USING_FAKES = not _core_ready()
if USING_FAKES:
    _install_fakes()

import pytest  # noqa: E402

from PySide6.QtWidgets import QApplication, QLabel  # noqa: E402

from lectmate.api import ApiClient  # noqa: E402
from lectmate.asr import AsrConfig  # noqa: E402
from lectmate.audio import AudioUnavailableError  # noqa: E402
from lectmate.config import AppConfig  # noqa: E402
from lectmate.i18n import get_language, set_language  # noqa: E402
from lectmate.models import KeyPoint, Sentence, SubPoint, Summary, SummaryJob  # noqa: E402
from lectmate.ui import live_page as live_page_module  # noqa: E402
from lectmate.ui.files_page import FilesPage, probe_duration_seconds  # noqa: E402
from lectmate.ui.live_page import LivePage  # noqa: E402
from lectmate.ui.log_page import LogPage  # noqa: E402
from lectmate.ui.main_window import MainWindow  # noqa: E402
from lectmate.ui.settings_page import SettingsPage  # noqa: E402
from lectmate.ui.summary_page import SummaryPage  # noqa: E402
from lectmate.ui.widgets import LogBus, duration_limit_seconds  # noqa: E402


@pytest.fixture(scope="session")
def app():
    instance = QApplication.instance() or QApplication([])
    yield instance


@pytest.fixture(autouse=True)
def _reset_language():
    set_language("en")
    yield
    set_language("en")


_AUDIO_DEVICES = [
    types.SimpleNamespace(id="fake-mic", name="Fake Microphone", loopback=False),
    types.SimpleNamespace(id="fake-speakers", name="Fake Speakers", loopback=True),
]


@pytest.fixture(autouse=True)
def _fake_audio_backend(monkeypatch):
    """Never let the UI enumerate real capture/loopback endpoints."""
    monkeypatch.setattr(live_page_module, "list_audio_devices", lambda: list(_AUDIO_DEVICES))
    yield


@pytest.fixture(autouse=True)
def _isolated_config_path(tmp_path, monkeypatch):
    """Keep config writes out of the real user profile."""
    monkeypatch.setattr(
        AppConfig,
        "config_path",
        staticmethod(lambda: tmp_path / "lectmate-config.json"),
    )
    yield


class _FakeJournal:
    """Synchronous stand-in for LiveJournal so tests avoid writer threads."""

    def __init__(self, path, base):
        self.path = Path(path)
        self._base = dict(base)
        self._sentences: list = []
        self._duration_ms = int(base.get("duration_ms") or 0)
        self._request_ids = list(base.get("request_ids") or [])
        self._status = str(base.get("status") or "recording")
        self._summary = None
        self._write()

    def update(
        self,
        sentences,
        *,
        duration_ms=None,
        request_ids=None,
        status=None,
        summary=None,
    ):
        self._sentences = list(sentences)
        if duration_ms is not None:
            self._duration_ms = int(duration_ms)
        if request_ids is not None:
            self._request_ids = list(request_ids)
        if status is not None:
            self._status = status
        if summary is not None:
            self._summary = summary
        self._write()

    def _write(self) -> None:
        payload = dict(self._base)
        payload.update(
            {
                "duration_ms": self._duration_ms,
                "request_ids": list(self._request_ids),
                "sentences": [
                    {
                        "sentence": getattr(s, "sentence", ""),
                        "type": int(getattr(s, "type", 0) or 0),
                        "bg": int(getattr(s, "bg", 0) or 0),
                        "ed": int(getattr(s, "ed", 0) or 0),
                        "translate": getattr(s, "translate", None),
                    }
                    for s in self._sentences
                ],
                "status": self._status,
            }
        )
        if self._summary is not None:
            payload["summary"] = self._summary
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    def close(self) -> None:
        pass


@pytest.fixture(autouse=True)
def _synchronous_journal(monkeypatch):
    monkeypatch.setattr(live_page_module, "LiveJournal", _FakeJournal)
    yield


class _FakeSession:
    """In-process stand-in that never opens a WebSocket or audio thread."""

    def __init__(self, config, on_state=None, on_started=None, on_sentence=None, on_translation=None, on_error=None, **kwargs):
        self.config = config
        self.on_state = on_state
        self.on_started = on_started
        self.on_sentence = on_sentence
        self.on_translation = on_translation
        self.on_error = on_error
        self._ids: list[str] = []
        self._elapsed = 0
        self.stopped = False
        self.paused = False

    @property
    def request_ids(self):
        return list(self._ids)

    @property
    def elapsed_ms(self):
        return self._elapsed

    def start(self, wav_path=None):
        self._ids.append("fake-request")
        if self.on_started:
            self.on_started("fake-request")
        if self.on_state:
            self.on_state("CONNECTED")

    def feed_pcm(self, pcm: bytes) -> None:
        pass

    def pause(self):
        self.paused = True
        if self.on_state:
            self.on_state("PAUSED")

    def resume(self):
        self.paused = False
        if self.on_state:
            self.on_state("RECORDING")

    def stop(self):
        self.stopped = True
        if self.on_state:
            self.on_state("NORMAL")


class _FakeRecorder:
    def __init__(self, on_pcm=None, on_level=None):
        self.on_pcm = on_pcm
        self.on_level = on_level
        self.wav_path: str | None = None
        self.stopped = False
        self.paused = False
        self.callback_error = None
        self._elapsed = 0

    def start(self, wav_path=None):
        self.wav_path = wav_path

    def pause(self):
        self.paused = True

    def resume(self):
        self.paused = False

    def stop(self):
        self.stopped = True

    @property
    def elapsed_ms(self):
        return self._elapsed


def _use_fake_live(monkeypatch, page, recorder=None):
    monkeypatch.setattr(live_page_module, "LiveAsrSession", _FakeSession)
    page._recorder_factory = lambda session: recorder if recorder is not None else _FakeRecorder()


def _make_config(tmp_path: Path | None = None) -> AppConfig:
    config = AppConfig()
    config.ui_language = "en"
    config.main_base_url = "https://example.test"
    config.audio_base_url = "https://example.test"
    config.asr_ws_url = "wss://example.test/asr"
    config.translate_ws_url = "wss://example.test/translate"
    config.time_url = "https://example.test/time"
    return config


# ---------------------------------------------------------------------------
# Shell
# ---------------------------------------------------------------------------

def test_main_window_builds_five_pages_and_status_bar(app):
    config = _make_config()
    api = ApiClient(config)
    log_bus = LogBus()
    window = MainWindow(config, api, log_bus)
    try:
        assert window.windowTitle() == "LectMate Desktop"
        assert window.minimumWidth() == 1180
        assert window.minimumHeight() == 760
        assert len(window.pages) == 6
        assert window.pages["history"] is window.history_page
        assert window.pages["live"] is window.live_page
        assert window.pages["files"] is window.files_page
        assert window.pages["summary"] is window.summary_page
        assert window.pages["settings"] is window.settings_page
        assert window.pages["log"] is window.log_page
        assert window.statusBar() is not None
        assert window.stack.count() == 6
        assert window.current_page_name() == "history"
        window.navigate("summary")
        assert window.current_page_name() == "summary"
        window.navigate(0)
        assert window.current_page_name() == "history"
    finally:
        window.close()


def test_live_page_controls_and_defaults(app):
    config = _make_config()
    config.lang = "ja"
    config.target_lang = "en"
    config.translate_enabled = True
    page = LivePage(config)
    try:
        assert page.lang_combo.currentData() == "ja"
        assert page.target_combo.currentData() == "en"
        assert page.translate_check.isChecked()
        assert page.target_combo.isEnabled()
        assert page.record_button.isEnabled()
        assert not page.stop_button.isEnabled()
        assert page.scene_combo.count() == 6
        assert "Idle" in page.state_badge.text()
    finally:
        page.shutdown()


def test_live_audio_source_controls_and_device_lists(app, tmp_path):
    config = _make_config()
    page = LivePage(config, config_path=tmp_path / "config.json")
    try:
        assert [page.audio_source_combo.itemData(i) for i in range(3)] == [
            "mic",
            "system",
            "both",
        ]
        assert page.audio_source_combo.currentData() == "mic"
        assert page.mic_device_combo.itemData(0) == ""
        assert page.mic_device_combo.itemText(0) == "Default microphone"
        assert page.mic_device_combo.itemData(1) == "fake-mic"
        assert page.mic_device_combo.count() == 2
        assert page.system_device_combo.itemText(0) == "Default speakers"
        assert page.system_device_combo.itemData(1) == "fake-speakers"
        assert page.mic_device_combo.isEnabled()
        assert not page.system_device_combo.isEnabled()

        page.audio_source_combo.setCurrentIndex(page.audio_source_combo.findData("both"))
        assert page.mic_device_combo.isEnabled()
        assert page.system_device_combo.isEnabled()

        page.mic_device_combo.setCurrentIndex(page.mic_device_combo.findData("fake-mic"))
        page.audio_source_combo.setCurrentIndex(page.audio_source_combo.findData("system"))
        assert not page.mic_device_combo.isEnabled()
        assert page.mic_device_combo.currentData() == "fake-mic"
        assert page.system_device_combo.isEnabled()
    finally:
        page.shutdown()


def test_live_audio_selection_persists_and_reaches_recorder(app, tmp_path, monkeypatch):
    config_path = tmp_path / "config.json"
    config = _make_config()
    page = LivePage(config, config_path=config_path)
    captured: dict = {}

    class CaptureRecorder:
        def __init__(self, **kwargs):
            captured.update(kwargs)

    monkeypatch.setattr(live_page_module, "AudioRecorder", CaptureRecorder)
    try:
        page.audio_source_combo.setCurrentIndex(page.audio_source_combo.findData("system"))
        page.mic_device_combo.setCurrentIndex(page.mic_device_combo.findData("fake-mic"))
        page.system_device_combo.setCurrentIndex(
            page.system_device_combo.findData("fake-speakers")
        )
        app.processEvents()

        assert config.audio_source == "system"
        assert config.mic_device == "fake-mic"
        assert config.system_device == "fake-speakers"
        saved = json.loads(config_path.read_text(encoding="utf-8"))
        assert saved["audio_source"] == "system"
        assert saved["mic_device"] == "fake-mic"
        assert saved["system_device"] == "fake-speakers"

        recorder = page._default_recorder(_FakeSession(None))
        assert isinstance(recorder, CaptureRecorder)
        assert captured["source"] == "system"
        assert captured["mic_device"] == "fake-mic"
        assert captured["system_device"] == "fake-speakers"
        assert callable(captured["on_pcm"])
        assert callable(captured["on_level"])

        captured.clear()
        page.audio_source_combo.setCurrentIndex(page.audio_source_combo.findData("both"))
        page._default_recorder(_FakeSession(None))
        assert captured["source"] == "both"
        assert json.loads(config_path.read_text(encoding="utf-8"))["audio_source"] == "both"
    finally:
        page.shutdown()


def test_live_audio_unknown_saved_device_is_preserved(app, tmp_path):
    config = _make_config()
    config.audio_source = "system"
    config.mic_device = "ghost-mic"
    config.system_device = "ghost-speakers"
    config_path = tmp_path / "config.json"
    page = LivePage(config, config_path=config_path)
    try:
        assert page.audio_source_combo.currentData() == "system"
        assert page.mic_device_combo.currentData() == "ghost-mic"
        assert page.system_device_combo.currentData() == "ghost-speakers"
        assert page.mic_device_combo.currentText() == "Saved device (unavailable)"
        assert config.mic_device == "ghost-mic"
        assert config.system_device == "ghost-speakers"
        assert not config_path.exists(), "construction must not persist"
    finally:
        page.shutdown()


def test_live_audio_enumeration_failure_preserves_saved_devices(app, monkeypatch):
    def unavailable():
        raise RuntimeError("no audio backend")

    monkeypatch.setattr(live_page_module, "list_audio_devices", unavailable)
    config = _make_config()
    config.mic_device = "ghost-mic"
    config.system_device = "ghost-speakers"
    page = LivePage(config)
    try:
        assert page.mic_device_combo.count() == 2
        assert page.system_device_combo.count() == 2
        assert page.mic_device_combo.currentData() == "ghost-mic"
        assert page.system_device_combo.currentData() == "ghost-speakers"
        assert config.mic_device == "ghost-mic"
        assert config.system_device == "ghost-speakers"
    finally:
        page.shutdown()


def test_live_audio_unavailable_renders_inline_error(app, monkeypatch, tmp_path):
    monkeypatch.setattr(live_page_module, "sessions_root", lambda: tmp_path / "sessions")
    config = _make_config()
    page = LivePage(config)

    class FailingRecorder(_FakeRecorder):
        def start(self, wav_path=None):
            raise AudioUnavailableError("no input device")

    _use_fake_live(monkeypatch, page, FailingRecorder())
    audio_states: list[bool] = []
    page.audio_active.connect(audio_states.append)
    try:
        page.start_recording()
        assert page.error_label.isHidden() is False
        assert "Audio source unavailable" in page.error_label.text()
        assert "Error" in page.state_badge.text()
        assert page.record_button.isEnabled()
        assert audio_states and audio_states[-1] is False
    finally:
        page.shutdown()


def test_live_asr_reconnect_clears_error_banner(app, monkeypatch, tmp_path):
    monkeypatch.setattr(live_page_module, "sessions_root", lambda: tmp_path / "sessions")
    page = LivePage(_make_config())
    _use_fake_live(monkeypatch, page)
    try:
        page.start_recording()
        page._on_asr_error("ASR server error 304. Reconnecting if possible.")
        assert page.error_label.isHidden() is False

        page._on_asr_state("CONNECTED")
        assert page.error_label.isHidden() is True

        page._on_asr_error("ASR server error 304. Reconnecting if possible.")
        assert page.error_label.isHidden() is False
        page._on_session_started("req-reconnected")
        assert page.error_label.isHidden() is True
    finally:
        page.shutdown()


def test_live_capture_error_stops_the_session(app, monkeypatch, tmp_path):
    monkeypatch.setattr(live_page_module, "sessions_root", lambda: tmp_path / "sessions")
    page = LivePage(_make_config())
    recorder = _FakeRecorder()
    _use_fake_live(monkeypatch, page, recorder)
    try:
        page.start_recording()
        assert page._state == "recording"
        recorder.callback_error = RuntimeError("device lost")
        page._tick_clock()
        deadline = time.time() + 2.0
        while page._state != "stopped" and time.time() < deadline:
            app.processEvents()
            time.sleep(0.01)
        assert page._state == "stopped"
        assert recorder.stopped is True
        assert "Audio capture stopped" in page.error_label.text()
    finally:
        page.shutdown()


def test_live_sentences_partial_and_translation(app):
    config = _make_config()
    page = LivePage(config)
    try:
        page._on_session_started("req-1")
        page._on_sentence(Sentence("hello", type=0, bg=0, ed=900))
        page._on_sentence(Sentence("wor", type=1, bg=900, ed=1200))
        assert page.transcript.rowCount() == 2
        page._on_sentence(Sentence("world", type=0, bg=900, ed=1800))
        assert page.transcript.rowCount() == 2
        assert len(page.sentences) == 2
        assert page.sentences[1].sentence == "world"
        assert page.transcript.item(1, 1).text() == "world"
        page._on_translation(1, "hola")
        assert page.transcript.item(1, 2).text() == "hola"
        assert page.sentences[1].translate == "hola"
        assert page.transcript.item(0, 0).text() == "00:00 – 00:00"
    finally:
        page.shutdown()


def test_live_stop_saves_transcript(app, monkeypatch, tmp_path):
    sessions = tmp_path / "sessions"
    monkeypatch.setattr(live_page_module, "sessions_root", lambda: sessions)
    config = _make_config()
    page = LivePage(config)
    _use_fake_live(monkeypatch, page)
    try:
        page.start_recording()
        page._on_sentence(Sentence("saved sentence", bg=0, ed=500))
        page.toggle_pause()
        assert page._recorder is not None and page._recorder.paused is True
        assert page._session is not None and page._session.paused is True
        assert page.pause_button.text() == "Resume"
        page.toggle_pause()
        assert page._recorder.paused is False
        assert page._session.paused is False
        page.stop_recording()
        deadline = time.time() + 2.0
        while page._state != "stopped" and time.time() < deadline:
            app.processEvents()
            time.sleep(0.01)
        assert page._state == "stopped"
        files = list(sessions.glob("*"))
        assert files, "a session directory should be created"
        payload = json.loads((files[0] / "transcript.json").read_text(encoding="utf-8"))
        assert payload["sentences"][0]["sentence"] == "saved sentence"
        assert page.export_button.isEnabled()
        assert page.summarize_button.isEnabled()
    finally:
        page.shutdown()


def test_live_streams_transcript_and_history_while_recording(app, monkeypatch, tmp_path):
    from lectmate.history import HistoryStore

    sessions = tmp_path / "sessions"
    monkeypatch.setattr(live_page_module, "sessions_root", lambda: sessions)
    store = HistoryStore(sessions)
    page = LivePage(_make_config(), history_store=store)
    _use_fake_live(monkeypatch, page)
    try:
        page.start_recording()
        page._on_sentence(Sentence("streamed sentence", bg=0, ed=500))
        deadline = time.time() + 3.0
        items = []
        while time.time() < deadline:
            app.processEvents()
            items = store.list_items()
            if items and items[0].sentences:
                break
            time.sleep(0.02)
        assert items, "in-progress history item should exist"
        assert items[0].status == "recording"
        assert items[0].sentences[0].sentence == "streamed sentence"
        transcript = json.loads(
            (items[0].directory / "transcript.json").read_text(encoding="utf-8")
        )
        assert transcript["sentences"][0]["sentence"] == "streamed sentence"
        assert transcript["status"] == "recording"

        page.stop_recording()
        deadline = time.time() + 3.0
        while page._state != "stopped" and time.time() < deadline:
            app.processEvents()
            time.sleep(0.01)
        deadline = time.time() + 2.0
        while time.time() < deadline:
            items = store.list_items()
            if items and items[0].status == "complete":
                break
            app.processEvents()
            time.sleep(0.02)
        assert items[0].status == "complete"
        assert items[0].sentences[0].sentence == "streamed sentence"
    finally:
        page.shutdown()


def test_live_stop_does_not_wait_for_asr(app, monkeypatch, tmp_path):
    sessions = tmp_path / "sessions"
    monkeypatch.setattr(live_page_module, "sessions_root", lambda: sessions)
    page = LivePage(_make_config())

    class SlowStopSession(_FakeSession):
        def stop(self):
            time.sleep(0.6)
            super().stop()

    monkeypatch.setattr(live_page_module, "LiveAsrSession", SlowStopSession)
    page._recorder_factory = lambda session: _FakeRecorder()
    try:
        page.start_recording()
        page._on_sentence(Sentence("stop fast", bg=0, ed=500))
        started = time.perf_counter()
        page.stop_recording()
        elapsed = time.perf_counter() - started
        assert elapsed < 0.25, f"stop blocked the GUI for {elapsed:.2f}s"
        assert page._state == "stopping"
        assert page._recorder is None and page._session is None
        assert not page.record_button.isEnabled()
        deadline = time.time() + 2.0
        while page._state != "stopped" and time.time() < deadline:
            app.processEvents()
            time.sleep(0.01)
        assert page._state == "stopped"
        assert page.record_button.isEnabled()
        assert page.summarize_button.isEnabled()
    finally:
        page.shutdown()


# ---------------------------------------------------------------------------
# Settings / log
# ---------------------------------------------------------------------------

def test_settings_round_trip(app, tmp_path):
    config_path = tmp_path / "config.json"
    config = AppConfig()
    config.save(str(config_path))
    page = SettingsPage(config, ApiClient(config), config_path=str(config_path))
    try:
        page.main_base_url_edit.setText("https://roundtrip.example")
        page.model_edit.setText("SmokeBook")
        index = page.lang_combo.findData("ja")
        assert index >= 0
        page.lang_combo.setCurrentIndex(index)
        assert page.save_config() is True
        reloaded = AppConfig.load(str(config_path))
        assert reloaded.main_base_url == "https://roundtrip.example"
        assert reloaded.model == "SmokeBook"
        assert reloaded.lang == "ja"
    finally:
        page.shutdown()


def test_settings_rejects_empty_endpoint(app, tmp_path):
    config = AppConfig()
    page = SettingsPage(config, ApiClient(config), config_path=str(tmp_path / "c.json"))
    try:
        page.main_base_url_edit.setText("")
        assert page.save_config() is False
        assert page.error_label.isHidden() is False
    finally:
        page.shutdown()


def test_log_bus_redacts_and_log_page_filters(app):
    bus = LogBus()
    received: list[str] = []
    bus.entry.connect(received.append)
    bus.log("INFO", "sign=abcdef123 salt=98765432 request ready")
    assert received
    assert "abcdef123" not in received[0]
    assert "98765432" not in received[0]
    assert "***" in received[0]

    page = LogPage(bus)
    try:
        bus.log("ERROR", "boom sign=deadbeef")
        text = page.view.toPlainText()
        assert "boom" in text
        assert "deadbeef" not in text
        page.filter_combo.setCurrentIndex(page.filter_combo.findData("ERROR"))
        assert page.view.toPlainText().count("\n") == 0
        assert "0 shown" not in page.count_label.text()
        page.copy_all()
        page.clear()
        assert page.view.toPlainText() == ""
    finally:
        page.shutdown()


# ---------------------------------------------------------------------------
# Files / summary
# ---------------------------------------------------------------------------

def test_duration_guard_helpers(tmp_path):
    assert duration_limit_seconds("zh-CHS") == 4 * 3600
    assert duration_limit_seconds("en") == 3 * 3600
    assert duration_limit_seconds("ja") == 3600
    assert duration_limit_seconds("ko") == 3600
    assert duration_limit_seconds("es") == 3600
    assert duration_limit_seconds("de") is None

    wav_path = tmp_path / "tone.wav"
    with wave.open(str(wav_path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(16000)
        handle.writeframes(b"\x00\x00" * 16000)
    duration = probe_duration_seconds(wav_path)
    assert duration is not None and 0.9 <= duration <= 1.1


def test_summary_rendering_and_copy(app):
    config = _make_config()
    page = SummaryPage(ApiClient(config), config)
    summary = Summary(
        title="Lecture summary",
        key_points=[KeyPoint("Matrix multiplication", [SubPoint("Dimension match", "Rows equal columns")])],
        conclusion="Review invertible matrices.",
    )
    try:
        page.render_summary(summary)
        view_text = page.result_view.toPlainText()
        assert "Lecture summary" in view_text
        assert "Matrix multiplication" in view_text
        assert "Dimension match" in view_text
        assert "Review invertible matrices." in view_text
        markdown = page.summary_markdown()
        assert "## Key Points" in markdown
        assert "a. Dimension match" in markdown
        payload = json.loads(page.summary_json())
        assert payload["key_points"][0]["key_point"] == "Matrix multiplication"
    finally:
        page.shutdown()


def test_summary_translate_mode_disabled_without_translations(app):
    config = _make_config()
    page = SummaryPage(ApiClient(config), config)
    try:
        page.set_live_source([Sentence("plain", type=0)], "en")
        translate_item = page.mode_combo.model().item(1)
        assert translate_item is not None
        assert translate_item.isEnabled() is False
        assert page.mode_combo.currentData() == "SENTENCE"

        page.set_live_source([Sentence("plain", translate="translated")], "en")
        assert page.mode_combo.model().item(1).isEnabled() is True
    finally:
        page.shutdown()


def test_summary_keywords_unsupported_language_notice(app):
    config = _make_config()
    page = SummaryPage(ApiClient(config), config)
    try:
        page.set_live_source([Sentence("bonjour", type=0)], "fr")
        page.extract_keywords()
        assert page.keyword_notice.isHidden() is False
        assert "only supported" in page.keyword_notice.text()
    finally:
        page.shutdown()


def test_summary_job_render_via_done(app):
    config = _make_config()
    page = SummaryPage(ApiClient(config), config)
    job = SummaryJob(process_id="p", status="SUCCESS", summary=Summary(title="T", conclusion="C"))
    try:
        page._on_done(job)
        assert "T" in page.result_view.toPlainText()
        assert "C" in page.result_view.toPlainText()
        assert page.progress.value() == 100
    finally:
        page.shutdown()


def test_asr_config_shape():
    # The UI relies on these constructor keywords being accepted.
    config = AsrConfig(lang="en", translate_to=None, audio_language="en")
    assert config.lang == "en"


def test_window_close_stops_active_page_workers(app, monkeypatch, tmp_path):
    monkeypatch.setattr(live_page_module, "sessions_root", lambda: tmp_path / "sessions")
    config = _make_config()
    window = MainWindow(config, ApiClient(config), LogBus())
    _use_fake_live(monkeypatch, window.live_page)
    window.live_page.start_recording()
    window.close()
    assert window.live_page.is_active is False


def test_no_duplicate_qapplication(app):
    from lectmate.app import create_app

    created = create_app([])
    assert created is QApplication.instance()


# ---------------------------------------------------------------------------
# Worker wiring
# ---------------------------------------------------------------------------

class _FakeSummaryApi:
    def submit_summary(self, sentences, target_language, mode):
        return SummaryJob(process_id="proc-1", status="GENERATING")

    def poll_summary(self, process_id, on_progress=None, should_cancel=None):
        if on_progress:
            on_progress(0.5)
            on_progress(1.0)
        return SummaryJob(
            process_id=process_id,
            status="SUCCESS",
            summary=Summary(title="Worker summary", conclusion="Finished"),
        )


def test_summary_worker_generates_and_renders(app):
    from lectmate.ui.summary_page import SummaryPage

    config = _make_config()
    page = SummaryPage(_FakeSummaryApi(), config)
    try:
        page.set_live_source([Sentence("A sentence", type=0)], "en")
        page.generate()
        assert page._summary_worker is not None
        page._summary_worker.wait(3000)
        app.processEvents()
        app.processEvents()
        assert "Worker summary" in page.result_view.toPlainText()
        assert page.generate_button.isEnabled()
        assert page.cancel_button.isEnabled() is False
    finally:
        page.shutdown()


def test_history_summary_persists_to_history(app, tmp_path):
    from lectmate.history import HistoryStore
    from lectmate.ui.summary_page import SummaryPage

    store = HistoryStore(tmp_path / "sessions")
    directory = store.new_session_dir()
    item = store.finalize_live(
        directory,
        title="History item",
        language="en",
        scene=None,
        duration_ms=1000,
        request_ids=[],
        sentences=[Sentence("A sentence", type=0, bg=0, ed=1000)],
    )
    page = SummaryPage(_FakeSummaryApi(), _make_config(), history_store=store)
    updated: list[str] = []
    page.history_updated.connect(updated.append)
    try:
        page.set_history_source(item)
        page.generate()
        assert page._summary_worker is not None
        page._summary_worker.wait(3000)
        app.processEvents()
        app.processEvents()
        saved = store.get(item.id)
        assert saved is not None and saved.summary
        assert "Worker summary" in saved.summary
        assert updated == [item.id]
    finally:
        page.shutdown()
        page.deleteLater()
        app.processEvents()


class _FakeFileApi:
    def transcribe_file(self, path, lang, on_stage=None, should_cancel=None, on_request_id=None):
        if on_stage:
            on_stage("prepare", 0.0)
            on_stage("upload", 0.5)
            on_stage("processing", 0.9)
            on_stage("result", 1.0)
        if on_request_id:
            on_request_id("fake-file-request")
        return [Sentence("File sentence", type=0, bg=0, ed=1000)]

    def report_asr_log(self, *args, **kwargs):
        return None


def test_files_page_keeps_original_audio_in_history(app, tmp_path, monkeypatch):
    from lectmate.history import HistoryStore
    from lectmate.ui import files_page as files_page_module
    from lectmate.ui.files_page import FilesPage

    monkeypatch.setattr(files_page_module, "probe_duration_seconds", lambda path: 1.0)
    source = tmp_path / "lecture.wav"
    source.write_bytes(b"RIFFfake-audio-bytes")
    store = HistoryStore(tmp_path / "sessions")
    page = FilesPage(_FakeFileApi(), _make_config(), history_store=store)
    try:
        page.add_files([str(source)])
        deadline = time.time() + 3.0
        while page._worker is not None and time.time() < deadline:
            app.processEvents()
            time.sleep(0.01)
        items = store.list_items()
        assert len(items) == 1
        item = items[0]
        assert item.title == "lecture"
        assert item.source == "file"
        assert item.status == "complete"
        assert item.audio_path is not None and item.audio_path.is_file()
        assert item.audio_path.read_bytes() == source.read_bytes()
        assert source.exists()
        assert item.sentences[0].sentence == "File sentence"
    finally:
        page.shutdown()
        page.deleteLater()
        app.processEvents()


def test_files_page_worker_success(app, tmp_path, monkeypatch):
    from lectmate.ui import files_page as files_page_module
    from lectmate.ui.files_page import FilesPage

    monkeypatch.setattr(files_page_module, "probe_duration_seconds", lambda path: 1.0)
    config = _make_config()
    page = FilesPage(_FakeFileApi(), config)
    completed: list[tuple[str, list, str]] = []
    page.file_completed.connect(lambda label, sentences, language: completed.append((label, sentences, language)))
    wav = tmp_path / "sample.wav"
    wav.write_bytes(b"RIFF")
    try:
        page.add_files([str(wav)])
        assert page._worker is not None
        page._worker.wait(3000)
        app.processEvents()
        app.processEvents()
        card = page._cards[0]
        assert card.state == "success"
        assert card.sentences[0].sentence == "File sentence"
        assert card.table.rowCount() == 1
        assert completed and completed[0][0] == "sample.wav"
        assert completed[0][2] == "en"
    finally:
        page.shutdown()
        page.deleteLater()
        app.processEvents()


class _FakeSyncApi:
    def sync_time(self) -> int:
        return 1234


def test_settings_resync_worker_updates_offset(app, tmp_path):
    from lectmate.ui.settings_page import SettingsPage

    config = AppConfig()
    page = SettingsPage(config, _FakeSyncApi(), config_path=str(tmp_path / "config.json"))
    try:
        page.resync_time()
        assert page._resync_worker is not None
        page._resync_worker.wait(3000)
        app.processEvents()
        app.processEvents()
        assert config.time_offset_ms == 1234
        assert "+1234" in page.offset_label.text()
        assert page.resync_button.isEnabled()
    finally:
        page.shutdown()


def test_log_bus_callable_sink_accepts_api_signature(app):
    bus = LogBus()
    lines: list[str] = []
    bus.entry.connect(lines.append)
    bus("warn", "sign=secret salt=secret2")
    assert lines
    assert "secret" not in lines[-1]
    assert "WARN" in lines[-1]


def test_audio_recorder_pause_surface():
    from lectmate.audio import AudioRecorder

    recorder = AudioRecorder(lambda pcm: None)
    recorder.pause()
    recorder.resume()
    assert recorder.elapsed_ms >= 0
    recorder.stop()


def test_live_callbacks_are_logged(app):
    bus = LogBus()
    page = LivePage(_make_config(), log_bus=bus)
    try:
        page._on_session_started("req-x")
        page._on_asr_state("CONNECTED")
        page._on_asr_error("boom")
        text = bus.text()
        assert "request started: req-x" in text
        assert "ASR state: CONNECTED" in text
        assert "ASR error: boom" in text
    finally:
        page.shutdown()


def test_status_bar_exposes_indicators(app):
    config = _make_config()
    window = MainWindow(config, ApiClient(config), LogBus())
    try:
        assert window.audio_label.text().startswith("Audio")
        assert window.asr_label.text().startswith("ASR")
        assert "Clock offset" in window.offset_label.text()
        window._set_asr_state("CONNECTED")
        assert window.asr_label.text() == "ASR connected"
        window._set_audio_active(True)
        assert window.audio_label.text() == "Audio live"
        window._set_request_ids(["a", "b"])
        assert "a, b" in window.requests_label.text()
    finally:
        window.close()


# ---------------------------------------------------------------------------
# Simplified Chinese UI
# ---------------------------------------------------------------------------

def _page_title(page) -> str:
    titles = page.findChildren(QLabel, "pageTitle")
    assert titles, "page title label missing"
    return titles[0].text()


def test_main_window_zh_cn_navigation_and_page_titles(app):
    set_language("zh_CN")
    config = _make_config()
    window = MainWindow(config, ApiClient(config), LogBus())
    try:
        assert window.windowTitle() == "LectMate 桌面版"
        assert [button.text() for button in window._nav_buttons.values()] == [
            "历史",
            "实时",
            "文件",
            "摘要",
            "设置",
            "日志",
        ]
        assert _page_title(window.history_page) == "历史"
        assert _page_title(window.live_page) == "实时转写"
        assert _page_title(window.files_page) == "转写文件"
        assert _page_title(window.summary_page) == "AI 摘要"
        assert _page_title(window.settings_page) == "设置"
        assert _page_title(window.log_page) == "日志"
        assert window.message_label.text() == "就绪"
        assert window.audio_label.text() == "音频 —"
        assert "时钟偏移" in window.offset_label.text()
    finally:
        window.close()


def test_live_page_zh_cn_primary_controls(app):
    set_language("zh_CN")
    page = LivePage(_make_config())
    try:
        assert page.record_button.text() == "录制"
        assert page.pause_button.text() == "暂停"
        assert page.stop_button.text() == "停止"
        assert page.export_button.text() == "导出"
        assert page.summarize_button.text() == "总结本次会话"
        assert page.state_badge.text() == "空闲"
        assert page.transcript.horizontalHeaderItem(0).text() == "时间"
        assert page.transcript.horizontalHeaderItem(1).text() == "转写"
        language_labels = [page.lang_combo.itemText(i) for i in range(page.lang_combo.count())]
        assert "简体中文" in language_labels and "英语" in language_labels
        scene_labels = [page.scene_combo.itemText(i) for i in range(page.scene_combo.count())]
        assert "语音备忘" in scene_labels
        source_labels = [
            page.audio_source_combo.itemText(i) for i in range(page.audio_source_combo.count())
        ]
        assert source_labels == ["麦克风", "系统音频", "麦克风 + 系统音频"]
        assert page.mic_device_combo.itemText(0) == "默认麦克风"
        assert page.system_device_combo.itemText(0) == "默认扬声器"
    finally:
        page.shutdown()


def test_files_summary_settings_zh_cn_primary_buttons(app, tmp_path):
    set_language("zh_CN")
    config = _make_config()
    files_page = FilesPage(ApiClient(config), config)
    summary_page = SummaryPage(ApiClient(config), config)
    settings_page = SettingsPage(config, ApiClient(config), config_path=str(tmp_path / "c.json"))
    try:
        assert files_page.browse_button.text() == "选择文件"
        assert files_page.empty_label.text() == "尚无文件。选择或拖放音频以开始转写。"
        assert summary_page.generate_button.text() == "生成摘要"
        assert summary_page.keyword_button.text() == "提取关键词"
        assert summary_page.mode_combo.itemText(0) == "句子"
        assert settings_page.save_button.text() == "保存设置"
        assert settings_page.open_config_button.text() == "打开配置文件夹"
        assert settings_page.open_sessions_button.text() == "打开会话文件夹"
        assert settings_page.ui_language_combo.itemText(1) == "简体中文"
        assert settings_page.resync_button.text() == "重新同步时间"
    finally:
        files_page.shutdown()
        summary_page.shutdown()
        settings_page.shutdown()


def test_settings_ui_language_round_trip_shows_restart_dialog(app, tmp_path, monkeypatch):
    from lectmate.ui import settings_page as settings_module

    config_path = tmp_path / "config.json"
    config = AppConfig()
    config.ui_language = "en"
    config.save(str(config_path))
    page = SettingsPage(config, ApiClient(config), config_path=str(config_path))
    dialogs: list[tuple] = []
    monkeypatch.setattr(
        settings_module.QMessageBox, "information", lambda *args, **kwargs: dialogs.append(args)
    )
    try:
        index = page.ui_language_combo.findData("zh_CN")
        assert index >= 0
        page.ui_language_combo.setCurrentIndex(index)
        assert page.save_config() is True
        reloaded = AppConfig.load(str(config_path))
        assert reloaded.ui_language == "zh_CN"
        assert get_language() == "en", "changing the UI language must not retranslate live"
        assert dialogs, "a restart notice should be shown"
        title, message = dialogs[0][1], dialogs[0][2]
        assert title == "语言已更改"
        assert "重启" in message
    finally:
        page.shutdown()


def test_settings_open_directories_create_and_open(app, tmp_path, monkeypatch):
    from lectmate import paths as paths_module
    from lectmate.ui import settings_page as settings_module

    monkeypatch.setattr(paths_module, "documents_dir", lambda: tmp_path / "Documents")
    monkeypatch.setattr(
        AppConfig, "config_path", staticmethod(lambda: tmp_path / "config" / "config.json")
    )
    opened: list[Path] = []

    class _FakeDesktopServices:
        @staticmethod
        def openUrl(url) -> bool:
            opened.append(Path(url.toLocalFile()))
            return True

    monkeypatch.setattr(settings_module, "QDesktopServices", _FakeDesktopServices)
    config = AppConfig()
    page = SettingsPage(config, ApiClient(config), config_path=str(tmp_path / "config" / "config.json"))
    try:
        config_dir = page.open_config_directory()
        sessions_dir = page.open_sessions_directory()
        assert config_dir == tmp_path / "config" and config_dir.is_dir()
        expected_sessions = tmp_path / "Documents" / "LectMateDesktop" / "sessions"
        assert sessions_dir == expected_sessions and sessions_dir.is_dir()
        assert opened == [config_dir, expected_sessions]
    finally:
        page.shutdown()
