"""Offline tests for live ASR, translation and WAV capture.

Everything runs against local 127.0.0.1 servers or injected fake connectors;
no test touches the real Youdao endpoints.
"""

from __future__ import annotations

import asyncio
import json
import queue
import socket
import struct
import threading
import time
import uuid
from urllib.parse import parse_qs, urlparse

import pytest

import lectmate.audio as audio_module
from lectmate.asr import (
    APP_KEY,
    END_FRAME,
    INVALID_TIME,
    NO_NETWORK,
    ZHIYUN_ERROR,
    AsrConfig,
    LiveAsrSession,
    map_lang_type,
)
from lectmate.audio import (
    AUDIO_SOURCES,
    AudioDevice,
    AudioRecorder,
    AudioUnavailableError,
    WavWriter,
    default_microphone,
    default_speaker,
    list_audio_devices,
    wav_header,
)
from lectmate.translation import TranslationSession, translation_language


# ----------------------------------------------------------------------
# helpers
# ----------------------------------------------------------------------


def wait_until(predicate, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError("condition was not met before timeout")


def parse_url(path: str) -> dict[str, list[str]]:
    return parse_qs(urlparse(path).query)


class FakeClock:
    def __init__(self, value: float = 0.0) -> None:
        self._value = float(value)
        self._lock = threading.Lock()

    def __call__(self) -> float:
        with self._lock:
            return self._value

    def set(self, value: float) -> None:
        with self._lock:
            self._value = float(value)

    def advance(self, delta: float) -> None:
        with self._lock:
            self._value += float(delta)


class FakeTimeSource:
    def __init__(self, now_s: int = 1_700_000_000) -> None:
        self.now_s_value = now_s
        self.syncs = 0

    def now_s(self) -> int:
        return self.now_s_value

    def now_ms(self) -> int:
        return self.now_s_value * 1000

    def sync(self) -> int:
        self.syncs += 1
        return 0


class AsrServer:
    """Tiny blocking websocket server driven from a background thread."""

    def __init__(self) -> None:
        self.records: queue.Queue = queue.Queue()
        self.headers: queue.Queue = queue.Queue()
        self.inboxes: dict[int, queue.Queue] = {}
        self.paths: dict[int, str] = {}
        self.conn_count = 0
        self.ready = threading.Event()
        self.server = None
        self.port = 0
        self._lock = threading.Lock()
        self._thread = threading.Thread(target=self._run, daemon=True)

    @property
    def url(self) -> str:
        return f"ws://127.0.0.1:{self.port}/stream_asropenapi"

    def start(self) -> "AsrServer":
        self._thread.start()
        assert self.ready.wait(5.0), "fake ASR server did not start"
        return self

    def stop(self) -> None:
        if self.server is not None:
            try:
                self.server.shutdown()
            except Exception:
                pass
        self._thread.join(timeout=3.0)

    def _run(self) -> None:
        from websockets.sync.server import serve

        with serve(self._handler, "127.0.0.1", 0) as server:
            self.server = server
            self.port = server.socket.getsockname()[1]
            self.ready.set()
            server.serve_forever()

    def _handler(self, conn) -> None:  # noqa: ANN001
        with self._lock:
            cid = self.conn_count
            self.conn_count += 1
            inbox: queue.Queue = queue.Queue()
            self.inboxes[cid] = inbox
            self.paths[cid] = conn.request.path
        header_seen = False
        try:
            while True:
                try:
                    payload = inbox.get_nowait()
                except queue.Empty:
                    payload = None
                if payload is not None:
                    conn.send(payload)
                try:
                    message = conn.recv(timeout=0.02)
                except TimeoutError:
                    continue
                if isinstance(message, bytes):
                    if not header_seen and len(message) == 44:
                        header_seen = True
                        kind = "header"
                        self.headers.put(cid)
                    else:
                        kind = "pcm"
                else:
                    kind = "end" if '"end"' in message else "text"
                self.records.put((kind, cid, message))
                if kind == "end":
                    return
        except Exception:
            return
        finally:
            try:
                conn.close()
            except Exception:
                pass

    def send(self, cid: int, payload) -> None:  # noqa: ANN001
        if isinstance(payload, (dict, list)):
            payload = json.dumps(payload)
        self.inboxes[cid].put(payload)

    def wait_header(self, timeout: float = 5.0) -> int:
        return self.headers.get(timeout=timeout)

    def wait_record(self, kind: str, cid: int | None = None, timeout: float = 5.0):
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise AssertionError(f"no {kind!r} frame before timeout")
            try:
                record_kind, record_cid, payload = self.records.get(timeout=remaining)
            except queue.Empty as exc:
                raise AssertionError(f"no {kind!r} frame before timeout") from exc
            if record_kind == kind and (cid is None or record_cid == cid):
                return payload


@pytest.fixture
def asr_server():
    server = AsrServer().start()
    try:
        yield server
    finally:
        server.stop()


# ----------------------------------------------------------------------
# URL / mapping
# ----------------------------------------------------------------------


def test_map_lang_type_matches_android_table():
    assert map_lang_type("zh-CHS") == "zh-PURE8"
    assert map_lang_type("zh-HK") == "zh-PURE8"
    assert map_lang_type("ar-EG") == "ar"
    assert map_lang_type("en") == "en-class"
    assert map_lang_type("en-US") == "en-class"
    assert map_lang_type("es-ES") == "es"
    assert map_lang_type("fr-FR") == "fr"
    assert map_lang_type("pt-BR") == "pt"
    assert map_lang_type("fa-IR") == "fa-IR"
    assert map_lang_type("tr") == "s-tr"
    assert map_lang_type("ru") == "s-ru"
    assert map_lang_type("de-DE") == "de-DE"


def test_translation_language_mapping():
    assert translation_language("zh-CHS") == "zh-CN"
    assert translation_language("zh-TWN") == "zh-TW"
    assert translation_language("zh-HK") == "zh-CHS"
    assert translation_language("en-US") == "en"
    assert translation_language("ar-EG") == "ar"
    assert translation_language("es-419") == "es"
    assert translation_language("de-DE") == "de-DE"


# ----------------------------------------------------------------------
# wire framing
# ----------------------------------------------------------------------


def test_asr_url_header_pcm_and_end_frames(asr_server):
    signer_calls = []
    time_source = FakeTimeSource(1_700_000_000)

    def signer(ts, salt, app_key):
        signer_calls.append((ts, salt, app_key))
        return "signed-" + salt[:8]

    session = LiveAsrSession(
        AsrConfig(lang="en-US", audio_language="en-US"),
        base_url=asr_server.url,
        signer=signer,
        time_source=time_source,
    )
    try:
        session.start()
        cid = asr_server.wait_header()
        header = asr_server.wait_record("header", cid)

        params = parse_url(asr_server.paths[cid])
        assert params["appKey"] == [APP_KEY]
        assert params["signType"] == ["v4"]
        assert params["langType"] == ["en-class"]
        assert params["version"] == ["v1"]
        assert params["channel"] == ["1"]
        assert params["format"] == ["wav"]
        assert params["rate"] == ["16000"]
        assert params["curtime"] == ["1700000000"]
        salt = params["salt"][0]
        uuid.UUID(salt)  # fresh UUID v4 salt
        assert signer_calls == [(1_700_000_000, salt, APP_KEY)]
        assert params["sign"] == ["signed-" + salt[:8]]

        # First frame is an isolated, streaming-size 44-byte WAV header.
        assert isinstance(header, bytes) and len(header) == 44
        fields = struct.unpack("<4sI4s4sIHHIIHH4sI", header)
        assert fields[0] == b"RIFF"
        assert fields[1] == 0x7FFFFFF7
        assert fields[2] == b"WAVE"
        assert fields[4:7] == (16, 1, 1)
        assert fields[7] == 16_000
        assert fields[8] == 32_000
        assert fields[9:11] == (2, 16)
        assert fields[11] == b"data"
        assert fields[12] == 0x7FFFFFD3

        frame_one = b"\x01\x00" * 1600
        frame_two = b"\xfe\xff" * 800
        session.feed_pcm(frame_one)
        session.feed_pcm(frame_two)
        assert asr_server.wait_record("pcm", cid) == frame_one
        assert asr_server.wait_record("pcm", cid) == frame_two

        session.stop()
        assert asr_server.wait_record("end", cid) == END_FRAME
    finally:
        session.stop()

    params = parse_url(asr_server.paths[cid])
    assert params["langType"] == ["en-class"]


# ----------------------------------------------------------------------
# offsets and partial replacement
# ----------------------------------------------------------------------


def test_offset_partial_replacement_and_request_ids(asr_server):
    clock = FakeClock(100.0)
    started = threading.Event()
    sentences: list = []
    sentence_event = threading.Event()

    def on_started(request_id):
        started.set()

    def on_sentence(item):
        sentences.append(item)
        sentence_event.set()

    session = LiveAsrSession(
        AsrConfig(lang="zh-CHS", audio_language="zh-CHS"),
        on_started=on_started,
        on_sentence=on_sentence,
        base_url=asr_server.url,
        signer=lambda ts, salt, app: "sig",
        time_source=FakeTimeSource(),
        clock=clock,
    )
    try:
        session.start()
        cid = asr_server.wait_header()
        asr_server.wait_record("header", cid)

        clock.set(101.25)  # 1250 ms of recording before `started`
        asr_server.send(
            cid,
            {"action": "started", "requestId": "rid-1", "errorCode": "0"},
        )
        assert started.wait(5.0)
        assert session.request_ids == ["rid-1"]

        asr_server.send(
            cid,
            {
                "action": "recognition",
                "requestId": "rid-1",
                "errorCode": "0",
                "result": [
                    {"seg_id": 0, "st": {"sentence": " 去上 ", "type": 1,
                                          "bg": 100, "ed": 200}}
                ],
            },
        )
        assert sentence_event.wait(3.0)
        assert sentences[-1].sentence == "去上"
        assert sentences[-1].type == 1

        sentence_event.clear()
        asr_server.send(
            cid,
            {
                "action": "recognition",
                "requestId": "rid-1",
                "errorCode": "0",
                "result": [
                    {"seg_id": 0, "st": {"sentence": " 去上海。 ", "type": 0,
                                          "bg": 100, "ed": 250}}
                ],
            },
        )
        assert sentence_event.wait(3.0)

        final = session.sentences
        assert len(final) == 1  # trailing partial was replaced
        assert final[0].sentence == "去上海。"
        assert final[0].type == 0
        assert (final[0].bg, final[0].ed) == (1350, 1500)
        assert session.final_sentences == final
        assert session.request_ids == ["rid-1"]
    finally:
        session.stop()


# ----------------------------------------------------------------------
# pause / resume
# ----------------------------------------------------------------------


def test_pause_resume_reconnects_and_continues_elapsed(asr_server):
    clock = FakeClock(100.0)
    started_ids: list[str] = []
    started_event = threading.Event()

    def on_started(request_id):
        started_ids.append(request_id)
        started_event.set()

    session = LiveAsrSession(
        AsrConfig(lang="en", audio_language="en"),
        on_started=on_started,
        base_url=asr_server.url,
        signer=lambda ts, salt, app: "sig",
        time_source=FakeTimeSource(),
        clock=clock,
    )
    try:
        session.start()
        cid_one = asr_server.wait_header()
        asr_server.wait_record("header", cid_one)
        asr_server.send(
            cid_one, {"action": "started", "requestId": "rid-1", "errorCode": "0"}
        )
        assert started_event.wait(5.0)

        clock.set(103.0)  # 3000 ms elapsed
        session.pause()
        assert asr_server.wait_record("end", cid_one) == END_FRAME
        assert session.elapsed_ms == 3000
        session.feed_pcm(b"\x03\x00" * 160)  # ignored while paused

        session.resume()
        cid_two = asr_server.wait_header()
        asr_server.wait_record("header", cid_two)
        started_event.clear()
        asr_server.send(
            cid_two, {"action": "started", "requestId": "rid-2", "errorCode": "0"}
        )
        assert started_event.wait(5.0)
        wait_until(lambda: len(started_ids) == 2)
        with pytest.raises(AssertionError):
            # PCM fed during the pause must not be replayed on the new socket.
            asr_server.wait_record("pcm", cid_two, timeout=0.25)

        asr_server.send(
            cid_two,
            {
                "action": "recognition",
                "requestId": "rid-2",
                "errorCode": "0",
                "result": [
                    {"seg_id": 0, "st": {"sentence": "hello", "type": 0,
                                          "bg": 10, "ed": 20}}
                ],
            },
        )
        wait_until(lambda: len(session.sentences) == 1)
        assert (session.sentences[0].bg, session.sentences[0].ed) == (3010, 3020)
        assert session.request_ids == ["rid-1", "rid-2"]

        # Each connection gets a fresh salt.
        salts = {
            parse_url(asr_server.paths[cid_one])["salt"][0],
            parse_url(asr_server.paths[cid_two])["salt"][0],
        }
        assert len(salts) == 2

        session.stop()
        assert asr_server.wait_record("end", cid_two) == END_FRAME
    finally:
        session.stop()


# ----------------------------------------------------------------------
# fake connector used for watchdog / reconnect tests
# ----------------------------------------------------------------------


class PeerClosed(Exception):
    pass


class FakeWs:
    def __init__(self, url: str) -> None:
        self.url = url
        self.sent: list = []
        self.closed_code: int | None = None
        self.loop = asyncio.get_running_loop()
        self.inbox: asyncio.Queue = asyncio.Queue()
        self.header_event = threading.Event()
        self.end_event = threading.Event()
        self.closed_event = threading.Event()
        self._lock = threading.Lock()

    async def send(self, data) -> None:  # noqa: ANN001
        with self._lock:
            self.sent.append(data)
        if isinstance(data, (bytes, bytearray)) and len(data) == 44:
            self.header_event.set()
        if data == END_FRAME:
            self.end_event.set()

    async def recv(self):
        item = await self.inbox.get()
        if isinstance(item, BaseException):
            raise item
        return item

    async def close(self, code: int = 1000) -> None:
        self.closed_code = code
        self._push(PeerClosed())
        self.closed_event.set()

    def _push(self, item) -> None:
        self.loop.call_soon_threadsafe(self.inbox.put_nowait, item)

    def push_json(self, payload) -> None:  # noqa: ANN001
        self._push(json.dumps(payload))

    def count_end(self) -> int:
        with self._lock:
            return sum(1 for item in self.sent if item == END_FRAME)


class _Ctx:
    def __init__(self, ws: FakeWs) -> None:
        self.ws = ws

    async def __aenter__(self) -> FakeWs:
        return self.ws

    async def __aexit__(self, *exc_info) -> None:
        await self.ws.close()


class FakeConnector:
    def __init__(self) -> None:
        self.connections: list[FakeWs] = []
        self.created: queue.Queue = queue.Queue()
        self._lock = threading.Lock()

    def __call__(self, url: str) -> _Ctx:
        ws = FakeWs(url)
        with self._lock:
            self.connections.append(ws)
        self.created.put(ws)
        return _Ctx(ws)

    def next_connection(self, timeout: float = 5.0) -> FakeWs:
        try:
            return self.created.get(timeout=timeout)
        except queue.Empty as exc:
            raise AssertionError("no new ASR connection was opened") from exc


class TickingSleep:
    def __init__(self, clock: FakeClock, step: float) -> None:
        self.clock = clock
        self.step = step

    async def __call__(self, _delay: float) -> None:
        await asyncio.sleep(0)
        self.clock.advance(self.step)


# ----------------------------------------------------------------------
# watchdogs and reconnect budget
# ----------------------------------------------------------------------


def test_reconnect_budget_for_206_syncs_time():
    connector = FakeConnector()
    time_source = FakeTimeSource()
    session = LiveAsrSession(
        AsrConfig(lang="en"),
        base_url="ws://fake/stream_asropenapi",
        connector=connector,
        signer=lambda ts, salt, app: "sig",
        time_source=time_source,
    )
    try:
        session.start()
        first = connector.next_connection()
        assert first.header_event.wait(5.0)
        first.push_json({"action": "error", "errorCode": "206",
                         "requestId": "x", "closeCode": "1000"})

        second = connector.next_connection()
        assert second.header_event.wait(5.0)
        assert time_source.syncs == 1
        second.push_json({"action": "error", "errorCode": "206",
                          "requestId": "x", "closeCode": "1000"})

        third = connector.next_connection()
        assert third.header_event.wait(5.0)
        assert time_source.syncs == 2
        third.push_json({"action": "error", "errorCode": "206",
                         "requestId": "x", "closeCode": "1000"})

        wait_until(lambda: not session.is_running, timeout=8.0)
        assert len(connector.connections) == 3  # 2 retries
        assert time_source.syncs == 2  # synced before each retry
        assert session.state == INVALID_TIME
        salts = {
            parse_url(fake.url)["salt"][0] for fake in connector.connections
        }
        assert len(salts) == 3
    finally:
        session.stop()


def test_no_reconnect_on_network_error():
    attempts: list[str] = []

    def connector(url: str):
        attempts.append(url)
        raise socket.gaierror("name resolution failed")

    session = LiveAsrSession(
        AsrConfig(lang="en"),
        base_url="ws://fake/stream_asropenapi",
        connector=connector,
        signer=lambda ts, salt, app: "sig",
        time_source=FakeTimeSource(),
    )
    errors: list[str] = []
    session.on_error = errors.append
    try:
        session.start()
        wait_until(lambda: not session.is_running, timeout=5.0)
        assert session.state == NO_NETWORK
        assert len(attempts) == 1
        assert errors and "network" in errors[0].lower()
    finally:
        session.stop()


def test_silence_watchdog_sends_end_once():
    connector = FakeConnector()
    clock = FakeClock(100.0)
    session = LiveAsrSession(
        AsrConfig(lang="en"),
        base_url="ws://fake/stream_asropenapi",
        connector=connector,
        signer=lambda ts, salt, app: "sig",
        time_source=FakeTimeSource(),
        clock=clock,
        sleep=TickingSleep(clock, 6.0),
        silence_timeout=5.0,
        no_result_timeout=1000.0,
    )
    try:
        session.start()
        ws = connector.next_connection()
        assert ws.header_event.wait(5.0)
        ws.push_json({"action": "started", "requestId": "rid", "errorCode": "0"})
        assert ws.end_event.wait(5.0)
        assert ws.count_end() == 1
        time.sleep(0.1)
        session.stop()
        assert ws.count_end() == 1  # stop does not send a second end
    finally:
        session.stop()


def test_no_result_watchdog_triggers_zhiyun_reconnect():
    connector = FakeConnector()
    clock = FakeClock(100.0)
    session = LiveAsrSession(
        AsrConfig(lang="en"),
        base_url="ws://fake/stream_asropenapi",
        connector=connector,
        signer=lambda ts, salt, app: "sig",
        time_source=FakeTimeSource(),
        clock=clock,
        sleep=TickingSleep(clock, 10.0),
        silence_timeout=10_000.0,
        no_result_timeout=10.05,
    )
    try:
        session.start()
        first = connector.next_connection()
        assert first.header_event.wait(5.0)
        first.push_json({"action": "started", "requestId": "rid-1", "errorCode": "0"})

        second = connector.next_connection()  # ZHIYUN_ERROR retry occurs
        assert second.header_event.wait(5.0)
        assert session.state == ZHIYUN_ERROR
        assert len(connector.connections) == 2
    finally:
        session.stop()


# ----------------------------------------------------------------------
# WAV / microphone
# ----------------------------------------------------------------------


def test_wav_writer_placeholder_then_backfill(tmp_path):
    path = tmp_path / "recording.wav"
    writer = WavWriter(path)
    initial = path.read_bytes()
    assert len(initial) == 44
    fields = struct.unpack("<4sI4s4sIHHIIHH4sI", initial)
    assert fields[1] == 0x7FFFFFF7
    assert fields[12] == 0x7FFFFFD3

    pcm = b"\x00\x01" * 1000
    writer.write(pcm)
    writer.close()

    data = path.read_bytes()
    assert len(data) == 44 + len(pcm)
    fields = struct.unpack("<4sI4s4sIHHIIHH4sI", data[:44])
    assert fields[0] == b"RIFF"
    assert fields[1] == len(data) - 8
    assert fields[7] == 16_000
    assert fields[9] == 2
    assert fields[10] == 16
    assert fields[11] == b"data"
    assert fields[12] == len(pcm)
    assert data[44:] == pcm


def test_wav_header_is_44_bytes():
    header = wav_header()
    assert len(header) == 44
    assert header[:4] == b"RIFF"
    assert header[8:12] == b"WAVE"
    assert header[36:40] == b"data"


def test_asr_session_writes_and_backfills_wav(tmp_path):
    connector = FakeConnector()
    path = tmp_path / "session.wav"
    session = LiveAsrSession(
        AsrConfig(lang="en"),
        base_url="ws://fake/stream_asropenapi",
        connector=connector,
        signer=lambda ts, salt, app: "sig",
        time_source=FakeTimeSource(),
    )
    pcm = b"\x10\x00" * 160
    try:
        session.start(str(path))
        ws = connector.next_connection()
        assert ws.header_event.wait(5.0)
        session.feed_pcm(pcm)
        time.sleep(0.05)
    finally:
        session.stop()

    data = path.read_bytes()
    assert len(data) == 44 + len(pcm)
    fields = struct.unpack("<4sI4s4sIHHIIHH4sI", data[:44])
    assert fields[1] == len(data) - 8
    assert fields[12] == len(pcm)
    assert data[44:] == pcm


class FakeRecorderContext:
    def __init__(self, device: "FakeSoundcardDevice") -> None:
        self.device = device
        self.entered = False
        self.exited = 0

    def __enter__(self) -> "FakeRecorderContext":
        self.entered = True
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.exited += 1

    def record(self, numframes: int):
        return self.device.next_block(numframes)


class FakeSoundcardDevice:
    def __init__(
        self,
        device_id: str,
        name: str,
        values: tuple[float, ...] = (0.0,),
        *,
        loopback: bool = False,
        barrier: threading.Barrier | None = None,
    ) -> None:
        self.id = device_id
        self.name = name
        self.values = list(values)
        self.isloopback = loopback
        self.barrier = barrier
        self.recorder_calls: list[dict] = []
        self.contexts: list[FakeRecorderContext] = []
        self.records = 0

    def recorder(self, **kwargs):
        self.recorder_calls.append(dict(kwargs))
        context = FakeRecorderContext(self)
        self.contexts.append(context)
        return context

    def next_block(self, numframes: int):
        if self.barrier is not None:
            try:
                self.barrier.wait(timeout=0.5)
            except threading.BrokenBarrierError:
                pass
        time.sleep(0.001)
        self.records += 1
        return [[self.values[index % len(self.values)]] for index in range(numframes)]


class FakeSoundcard:
    def __init__(
        self,
        mics: list[FakeSoundcardDevice] | None = None,
        speaker: FakeSoundcardDevice | None = None,
    ) -> None:
        self.mics = list(mics or [])
        self.speaker = speaker
        self.get_microphone_calls: list[tuple[str, bool]] = []
        self.default_microphone_calls = 0
        self.default_speaker_calls = 0

    def default_microphone(self):
        self.default_microphone_calls += 1
        return self.mics[0] if self.mics else None

    def default_speaker(self):
        self.default_speaker_calls += 1
        return self.speaker

    def all_microphones(self, include_loopback: bool = False):
        devices = list(self.mics)
        if include_loopback and self.speaker is not None:
            devices.append(self.speaker)
        return devices

    def get_microphone(self, id: str, include_loopback: bool = False):
        self.get_microphone_calls.append((str(id), bool(include_loopback)))
        for device in self.all_microphones(include_loopback=True):
            if str(device.id) == str(id) or str(device.name) == str(id):
                return device
        raise RuntimeError(f"no audio endpoint matched {id!r}")


def test_audio_device_listing_and_defaults(monkeypatch):
    mic = FakeSoundcardDevice("mic-1", "Microphone", loopback=False)
    speaker = FakeSoundcardDevice("spk-1", "Speaker", loopback=True)
    monkeypatch.setattr(audio_module, "soundcard", FakeSoundcard([mic], speaker))

    assert list_audio_devices() == [
        AudioDevice("mic-1", "Microphone", False),
        AudioDevice("spk-1", "Speaker", True),
    ]
    assert default_microphone() == AudioDevice("mic-1", "Microphone", False)
    assert default_speaker() == AudioDevice("spk-1", "Speaker", True)

    monkeypatch.setattr(audio_module, "soundcard", None)
    assert list_audio_devices() == []
    assert default_microphone() is None
    assert default_speaker() is None


def test_recorder_streams_pcm_level_and_wav(monkeypatch, tmp_path):
    received: list[bytes] = []
    levels: list[float] = []
    device = FakeSoundcardDevice(
        "mic-1", "Microphone", values=(0.5, -0.5, 1.0, -1.0)
    )
    backend = FakeSoundcard([device])
    monkeypatch.setattr(audio_module, "soundcard", backend)

    recorder = AudioRecorder(
        received.append,
        levels.append,
        source="mic",
        mic_device="mic-1",
        block_frames=4,
    )
    path = tmp_path / "mic.wav"
    recorder.start(str(path))
    try:
        wait_until(lambda: bool(received))
        assert recorder.is_running
        assert device.recorder_calls[0] == {
            "samplerate": 16_000,
            "channels": 1,
            "blocksize": 4,
        }
        assert backend.get_microphone_calls == [("mic-1", False)]
        assert received[0] == struct.pack("<4h", 16384, -16384, 32767, -32768)
        assert levels and 0.0 < levels[0] <= 1.0
    finally:
        recorder.stop()

    assert not recorder.is_running
    assert recorder.callback_error is None
    data = path.read_bytes()
    fields = struct.unpack("<4sI4s4sIHHIIHH4sI", data[:44])
    assert fields[12] == len(data) - 44
    assert data[44:] == b"".join(received)


def test_recorder_system_uses_loopback_endpoint(monkeypatch):
    speaker = FakeSoundcardDevice(
        "spk-1", "Speaker", values=(0.25,), loopback=True
    )
    backend = FakeSoundcard([], speaker)
    monkeypatch.setattr(audio_module, "soundcard", backend)

    received: list[bytes] = []
    recorder = AudioRecorder(
        received.append,
        source="system",
        system_device="spk-1",
        block_frames=2,
    )
    recorder.start()
    try:
        wait_until(lambda: bool(received))
    finally:
        recorder.stop()
    assert backend.get_microphone_calls == [("spk-1", True)]
    assert received[0] == struct.pack("<2h", 8192, 8192)

    # No explicit selection: the default speaker's loopback is used.
    default_speaker_device = FakeSoundcardDevice(
        "spk-2", "Speaker 2", values=(0.0,), loopback=True
    )
    default_backend = FakeSoundcard([], default_speaker_device)
    monkeypatch.setattr(audio_module, "soundcard", default_backend)
    recorder = AudioRecorder(lambda pcm: None, source="system", block_frames=2)
    recorder.start()
    try:
        wait_until(lambda: default_speaker_device.records > 0)
    finally:
        recorder.stop()
    assert default_backend.default_speaker_calls == 1
    assert default_backend.get_microphone_calls == [("spk-2", True)]


def test_recorder_both_sources_mix_and_clip(monkeypatch):
    barrier = threading.Barrier(2)
    mic = FakeSoundcardDevice(
        "mic-1", "Microphone", values=(0.9,), barrier=barrier
    )
    loopback = FakeSoundcardDevice(
        "spk-1", "Speaker", values=(0.9,), loopback=True, barrier=barrier
    )
    backend = FakeSoundcard([mic], loopback)
    monkeypatch.setattr(audio_module, "soundcard", backend)

    received: list[bytes] = []
    recorder = AudioRecorder(
        received.append,
        source="both",
        mic_device="mic-1",
        system_device="spk-1",
        block_frames=2,
    )
    clipped = struct.pack("<2h", 32767, 32767)
    recorder.start()
    try:
        wait_until(lambda: any(block == clipped for block in received), timeout=2.0)
    finally:
        recorder.stop()

    assert backend.get_microphone_calls == [("mic-1", False), ("spk-1", True)]
    assert all(len(block) == 4 for block in received)
    assert clipped in received
    assert recorder.callback_error is None


def test_recorder_without_input_device_raises_actionable_error(monkeypatch):
    monkeypatch.setattr(audio_module, "soundcard", None)
    recorder = AudioRecorder(lambda pcm: None)
    with pytest.raises(AudioUnavailableError) as excinfo:
        recorder.start()
    text = str(excinfo.value).lower()
    assert "soundcard" in text
    assert "install" in text
    assert "audio device" in text
    assert not recorder.is_running
    assert recorder.elapsed_ms == 0

    monkeypatch.setattr(audio_module, "soundcard", FakeSoundcard([]))
    recorder = AudioRecorder(lambda pcm: None)
    with pytest.raises(AudioUnavailableError) as excinfo:
        recorder.start()
    text = str(excinfo.value).lower()
    assert "audio" in text and "soundcard" in text
    assert not recorder.is_running


def test_recorder_pause_resume_freezes_elapsed_and_appends(monkeypatch, tmp_path):
    received: list[bytes] = []
    device = FakeSoundcardDevice("mic-1", "Microphone", values=(0.5,))
    backend = FakeSoundcard([device])
    monkeypatch.setattr(audio_module, "soundcard", backend)

    clock = FakeClock(0.0)
    recorder = AudioRecorder(received.append, clock=clock, block_frames=2)
    path = tmp_path / "paused.wav"
    recorder.start(str(path))
    try:
        wait_until(lambda: bool(received))
        clock.set(1.0)
        recorder.pause()
        assert recorder.is_paused
        assert not recorder.is_running
        assert recorder.elapsed_ms == 1000

        paused_count = len(received)
        time.sleep(0.05)
        assert len(received) == paused_count  # dropped, not emitted
        assert recorder.elapsed_ms == 1000

        clock.set(5.0)
        recorder.resume()
        assert recorder.is_running
        assert not recorder.is_paused
        assert recorder.elapsed_ms == 1000  # paused span excluded
        wait_until(lambda: len(received) > paused_count, timeout=2.0)

        clock.set(6.0)
    finally:
        recorder.stop()

    assert recorder.elapsed_ms == 2000  # 1 s before pause + 1 s after resume
    data = path.read_bytes()
    fields = struct.unpack("<4sI4s4sIHHIIHH4sI", data[:44])
    assert fields[12] == len(data) - 44
    assert data[44:] == b"".join(received)
    assert len(device.contexts) == 1 and device.contexts[0].exited == 1

    # Stopping again is idempotent and must not touch the finished WAV.
    recorder.stop()
    assert path.read_bytes() == data
    assert device.contexts[0].exited == 1


def test_pcm_conversion_drops_non_finite_samples():
    pcm = audio_module._float_frames_to_pcm(
        [[float("nan")], [float("inf")], [-float("inf")], [0.5]], 4
    )
    assert pcm == struct.pack("<4h", 0, 0, 0, 16384)


def test_mix_pcm_zero_pads_a_short_block():
    first = struct.pack("<2h", 1000, 2000)
    second = struct.pack("<h", 500)

    mixed = audio_module._mix_pcm(first, second)

    assert mixed == struct.pack("<2h", 1500, 2000)


def test_recorder_start_failure_closes_streams_and_removes_empty_wav(
    monkeypatch, tmp_path
):
    class BrokenDevice(FakeSoundcardDevice):
        def recorder(self, **kwargs):
            raise RuntimeError("loopback open failed")

    mic = FakeSoundcardDevice("mic-1", "Microphone")
    speaker = BrokenDevice("spk-1", "Speaker", loopback=True)
    backend = FakeSoundcard([mic], speaker)
    monkeypatch.setattr(audio_module, "soundcard", backend)

    path = tmp_path / "failed.wav"
    recorder = AudioRecorder(lambda pcm: None, source="both")
    with pytest.raises(AudioUnavailableError):
        recorder.start(str(path))

    assert not recorder.is_running
    assert recorder.elapsed_ms == 0
    assert len(mic.contexts) == 1 and mic.contexts[0].exited == 1
    assert not path.exists()


def test_recorder_start_failure_keeps_elapsed_at_zero(monkeypatch):
    with pytest.raises(ValueError):
        AudioRecorder(lambda pcm: None, source="line-in")
    with pytest.raises(ValueError):
        AudioRecorder(lambda pcm: None, sample_rate=8_000)

    recorder = AudioRecorder(lambda pcm: None)
    assert recorder.elapsed_ms == 0
    assert AUDIO_SOURCES == ("mic", "system", "both")


# ----------------------------------------------------------------------
# translation websocket
# ----------------------------------------------------------------------


class TranslateServer:
    def __init__(self) -> None:
        self.auth = None
        self.translate_message = None
        self.path = None
        self.close_code = None
        self.ready = threading.Event()
        self.got_auth = threading.Event()
        self.got_translate = threading.Event()
        self.closed = threading.Event()
        self.server = None
        self.port = 0
        self._thread = threading.Thread(target=self._run, daemon=True)

    @property
    def url(self) -> str:
        return f"ws://127.0.0.1:{self.port}/interds/ws/translate"

    def start(self) -> "TranslateServer":
        self._thread.start()
        assert self.ready.wait(5.0)
        return self

    def stop(self) -> None:
        if self.server is not None:
            try:
                self.server.shutdown()
            except Exception:
                pass
        self._thread.join(timeout=3.0)

    def _run(self) -> None:
        from websockets.sync.server import serve

        with serve(self._handler, "127.0.0.1", 0) as server:
            self.server = server
            self.port = server.socket.getsockname()[1]
            self.ready.set()
            server.serve_forever()

    def _handler(self, conn) -> None:  # noqa: ANN001
        self.path = conn.request.path
        try:
            conn.send(
                json.dumps(
                    {
                        "messageAction": "CONN_ESTABLISHED",
                        "data": {"salt": "server-salt"},
                    }
                )
            )
            self.auth = json.loads(conn.recv(timeout=5))
            self.got_auth.set()
            self.translate_message = json.loads(conn.recv(timeout=5))
            self.got_translate.set()
            sequence_id = self.translate_message["sequenceId"]
            conn.send(
                json.dumps(
                    {
                        "messageAction": "TRANSLATE",
                        "sequenceId": sequence_id,
                        "data": {"translate": {"tran": "Go to Shanghai."}},
                    }
                )
            )
            while True:
                try:
                    conn.recv(timeout=0.1)
                except TimeoutError:
                    continue
        except Exception:
            # websockets 13.x exposes the close code on the protocol, not on
            # the sync ServerConnection wrapper.
            self.close_code = getattr(
                getattr(conn, "protocol", None), "close_code", None
            )
        finally:
            self.closed.set()
            try:
                conn.close()
            except Exception:
                pass


@pytest.fixture
def translate_server():
    server = TranslateServer().start()
    try:
        yield server
    finally:
        server.stop()


def test_translation_auth_uses_server_salt_and_sequence(translate_server):
    signer_calls = []
    translated: list[tuple[int, str]] = []
    translated_event = threading.Event()

    def signer(ts_ms, salt, key_id):
        signer_calls.append((ts_ms, salt, key_id))
        return "translate-signature"

    def on_translate(sequence_id, text):
        translated.append((sequence_id, text))
        translated_event.set()

    session = TranslationSession(
        audio_language="zh-CHS",
        target_language="en",
        on_translate=on_translate,
        url=translate_server.url,
        signer=signer,
        clock_ms=lambda: 1_710_000_000_000,
    )
    try:
        session.start()
        session.translate("去上海。", 12)
        assert translate_server.got_auth.wait(5.0)
        assert translate_server.got_translate.wait(5.0)
        assert translated_event.wait(5.0)

        auth = translate_server.auth
        assert auth["action"] == "AUTH"
        assert auth["sequenceId"] == "0"
        assert auth["data"]["keyId"] == 19
        assert auth["data"]["salt"] == "server-salt"  # NOT a client salt
        assert auth["data"]["timestamp"] == 1_710_000_000_000
        assert auth["data"]["sign"] == "translate-signature"
        assert signer_calls == [(1_710_000_000_000, "server-salt", 19)]

        message = translate_server.translate_message
        assert message["action"] == "TRANSLATE"
        assert message["sequenceId"] == "12"
        assert message["data"] == {"q": "去上海。", "from": "zh-CN", "to": "en"}

        assert translated == [(12, "Go to Shanghai.")]
        assert session.is_authenticated
    finally:
        session.stop()

    assert translate_server.closed.wait(5.0)
    assert translate_server.close_code == 1000


def test_translation_maps_from_language(translate_server):
    session = TranslationSession(
        audio_language="en-US",
        target_language="fr",
        url=translate_server.url,
        signer=lambda ts, salt, key_id: "sig",
        clock_ms=lambda: 1,
    )
    try:
        session.start()
        session.translate("hello", 0)
        assert translate_server.got_translate.wait(5.0)
        assert translate_server.translate_message["data"]["from"] == "en"
        assert translate_server.translate_message["data"]["to"] == "fr"
    finally:
        session.stop()
