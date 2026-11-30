"""HTTP-level tests for :mod:`lectmate.api` against a local mock server.

No test touches the real network.  A deterministic fake signer keeps the
assertions independent from the recovered native key while still pinning the
signing construction (which timestamp is signed, and with which salt).
"""

from __future__ import annotations

import hashlib
import json
import sys
import threading
import time
from dataclasses import dataclass, field
from email import policy
from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qsl, urlsplit

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import lectmate.api as api_module  # noqa: E402
from lectmate.api import (  # noqa: E402
    APP_KEY,
    SLICE_SIZE,
    ApiClient,
    ApiError,
    CancelledError,
    TimeSync,
)
from lectmate.config import AppConfig  # noqa: E402
from lectmate.models import Sentence  # noqa: E402


# ---------------------------------------------------------------------------
# mock HTTP server
# ---------------------------------------------------------------------------
@dataclass
class Part:
    name: str
    filename: str | None
    body: bytes

    @property
    def text(self) -> str:
        return self.body.decode("utf-8")


@dataclass
class Record:
    method: str
    path: str
    url: str
    query: list[tuple[str, str]]
    headers: dict[str, str]
    body: bytes
    _parts: list[Part] | None = field(default=None, repr=False)

    def header(self, name: str) -> str | None:
        return self.headers.get(name.lower())

    @property
    def api(self) -> str | None:
        return self.header("api")

    def form_items(self) -> list[tuple[str, str]]:
        ctype = (self.header("content-type") or "").lower()
        if "application/x-www-form-urlencoded" not in ctype:
            return []
        return parse_qsl(self.body.decode("utf-8"), keep_blank_values=True)

    def form(self) -> dict[str, str]:
        return dict(self.form_items())

    def form_values(self, key: str) -> list[str]:
        return [value for name, value in self.form_items() if name == key]

    def query_params(self) -> dict[str, str]:
        return dict(self.query)

    @property
    def parts(self) -> list[Part]:
        if self._parts is not None:
            return self._parts
        ctype = self.header("content-type") or ""
        parsed: list[Part] = []
        if ctype.lower().startswith("multipart/form-data"):
            message = BytesParser(policy=policy.default).parsebytes(
                b"Content-Type: "
                + ctype.encode("latin-1")
                + b"\r\nMIME-Version: 1.0\r\n\r\n"
                + self.body
            )
            for item in message.iter_parts():
                parsed.append(
                    Part(
                        name=item.get_param("name", header="content-disposition") or "",
                        filename=item.get_filename(),
                        body=item.get_payload(decode=True) or b"",
                    )
                )
        self._parts = parsed
        return parsed

    def part_values(self, name: str) -> list[Part]:
        return [part for part in self.parts if part.name == name]

    def part_text(self, name: str) -> str | None:
        for part in self.parts:
            if part.name == name:
                return part.text
        return None


Response = dict[str, Any] | tuple[int, dict[str, Any]]
Responder = Callable[[Record], Response]


class MockServer:
    """Scripted HTTP server; routes are matched by path prefix."""

    def __init__(self) -> None:
        self.records: list[Record] = []
        self._routes: list[tuple[str, list[Any]]] = []
        self._lock = threading.Lock()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args: Any) -> None:  # noqa: D401 - silence
                pass

            def do_GET(self) -> None:
                outer._handle(self)

            def do_POST(self) -> None:
                outer._handle(self)

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._httpd.daemon_threads = True
        self._port = self._httpd.server_address[1]
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self._port}"

    def add(self, prefix: str, *responses: Any) -> None:
        with self._lock:
            self._routes.append((prefix, list(responses)))

    def _handle(self, handler: BaseHTTPRequestHandler) -> None:
        length = int(handler.headers.get("Content-Length") or 0)
        body = handler.rfile.read(length) if length else b""
        split = urlsplit(handler.path)
        record = Record(
            method=handler.command,
            path=split.path,
            url=handler.path,
            query=parse_qsl(split.query, keep_blank_values=True),
            headers={key.lower(): value for key, value in handler.headers.items()},
            body=body,
        )
        with self._lock:
            self.records.append(record)
        status, payload = self._respond(record)
        raw = json.dumps(payload).encode("utf-8")
        handler.send_response(status)
        handler.send_header("Content-Type", "application/json; charset=utf-8")
        handler.send_header("Content-Length", str(len(raw)))
        handler.end_headers()
        handler.wfile.write(raw)

    def _respond(self, record: Record) -> tuple[int, dict[str, Any]]:
        item: Any = {"status": 0, "code": 0, "data": None}
        with self._lock:
            for prefix, queue in self._routes:
                if not record.path.startswith(prefix):
                    continue
                if queue:
                    item = queue.pop(0) if len(queue) > 1 else queue[0]
                break
        if callable(item):
            item = item(record)
        if isinstance(item, tuple):
            return item
        return 200, item

    def paths(self) -> list[str]:
        return [record.path for record in self.records]

    def matching(self, path: str) -> list[Record]:
        return [record for record in self.records if record.path == path]

    def close(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()
        self._thread.join(timeout=5)


# ---------------------------------------------------------------------------
# fixtures and helpers
# ---------------------------------------------------------------------------
def fake_sign(curtime: int, salt: str, app_key: str = APP_KEY) -> str:
    digest = hashlib.sha256(f"{curtime}:{salt}:{app_key}".encode("utf-8")).hexdigest()
    return "sig-" + digest[:32]


def time_payload(timestamp_ms: int | None = None) -> dict[str, Any]:
    stamp = timestamp_ms if timestamp_ms is not None else int(time.time() * 1000)
    return {"status": 0, "code": 0, "data": {"timestamp": stamp}}


@pytest.fixture()
def server():
    srv = MockServer()
    try:
        yield srv
    finally:
        srv.close()


@pytest.fixture()
def config(server: MockServer) -> AppConfig:
    return AppConfig(
        main_base_url=server.url,
        audio_base_url=server.url,
        time_url=server.url + "/api/time/now",
        imei="imei-1234",
        keyfrom="classtranslate.2.4.2.android",
        model="Desktop",
        request_timeout=5.0,
        poll_interval=0.01,
    )


@pytest.fixture()
def client(config: AppConfig, server: MockServer):
    server.add("/api/time/now", time_payload())
    api = ApiClient(config, signer=fake_sign)
    try:
        yield api
    finally:
        api.close()


def write_audio(tmp_path: Path, data: bytes = b"RIFFdata", name: str = "clip.wav") -> str:
    path = tmp_path / name
    path.write_bytes(data)
    return str(path)


def assert_signature(fields: dict[str, str]) -> None:
    assert fields["signType"] == "v4"
    assert fields["appKey"] == APP_KEY
    assert fields["sign"] == fake_sign(int(fields["curtime"]), fields["salt"], APP_KEY)


# ---------------------------------------------------------------------------
# time sync
# ---------------------------------------------------------------------------
def test_time_sync_updates_offset_and_config(server: MockServer, config: AppConfig):
    server_stamp = int(time.time() * 1000) + 4321
    server.add("/api/time/now", time_payload(server_stamp))
    api = ApiClient(config, signer=fake_sign)
    try:
        offset = api.sync_time()
        assert 3500 <= offset <= 5000, offset
        assert config.time_offset_ms == offset
        assert abs(api.time.now_ms() - (time.time() * 1000 + offset)) < 1000
        assert abs(api.time.now_s() - server_stamp / 1000) < 2

        record = server.matching("/api/time/now")[-1]
        assert record.method == "GET"
        assert record.api == "time-now"
        assert record.query == []
    finally:
        api.close()


def test_time_sync_failure_raises(server: MockServer):
    sync = TimeSync(server.url + "/api/time/now", timeout=2)
    server.add("/api/time/now", {"code": 500, "msg": "clock"})
    try:
        with pytest.raises(ApiError) as excinfo:
            sync.sync()
        assert "clock" in str(excinfo.value)
    finally:
        sync.close()


# ---------------------------------------------------------------------------
# prepare
# ---------------------------------------------------------------------------
def test_prepare_form_fields_and_sign(client: ApiClient, server: MockServer, tmp_path: Path):
    server.add("/api/audio/prepare", {"status": 0, "code": 0, "data": "req-1"})
    path = write_audio(tmp_path, b"x" * (2 * SLICE_SIZE + 5), name="lecture.two.wav")

    request_id = client.prepare_file(path, "en")
    assert request_id == "req-1"

    record = server.matching("/api/audio/prepare")[-1]
    assert record.method == "POST"
    assert record.api == "prepare"
    form = record.form()
    assert form["type"] == "1"
    assert form["sliceNum"] == "3"
    assert form["name"] == "lecture.two"
    assert form["fileSize"] == str(2 * SLICE_SIZE + 5)
    assert form["langType"] == "en-PURE"
    assert form["format"] == "wav"
    assert form["keyfrom"] == "classtranslate.2.4.2.android"
    assert form["product"] == "classtranslate"
    assert form["model"] == "Desktop"
    assert form["imei"] == "imei-1234"
    assert abs(int(form["curtime"]) - client.time.now_s()) <= 1
    assert_signature(form)


def test_prepare_lang_passthrough(client: ApiClient, server: MockServer, tmp_path: Path):
    server.add("/api/audio/prepare", {"status": 0, "code": 0, "data": "req-2"})
    path = write_audio(tmp_path, b"abc", name="voice.mp3")
    client.prepare_file(path, "zh-CHS")
    form = server.matching("/api/audio/prepare")[-1].form()
    assert form["langType"] == "zh-CHS"
    assert form["format"] == "mp3"


def test_prepare_206_resyncs_then_retries(client: ApiClient, server: MockServer, tmp_path: Path):
    server.add(
        "/api/audio/prepare",
        {"status": 0, "code": 206, "msg": "expired"},
        {"status": 0, "code": 0, "data": "req-3"},
    )
    path = write_audio(tmp_path, b"abcd")
    assert client.prepare_file(path, "en") == "req-3"

    assert len(server.matching("/api/time/now")) == 1
    attempts = server.matching("/api/audio/prepare")
    assert len(attempts) == 2
    for record in attempts:
        assert_signature(record.form())


def test_prepare_retries_nonzero_code(client: ApiClient, server: MockServer, tmp_path: Path):
    server.add(
        "/api/audio/prepare",
        {"code": 500, "msg": "busy"},
        {"code": 500, "msg": "busy"},
        {"status": 0, "code": 0, "data": "req-4"},
    )
    path = write_audio(tmp_path, b"abcd")
    assert client.prepare_file(path, "en") == "req-4"
    assert len(server.matching("/api/audio/prepare")) == 3


def test_prepare_exhausted_raises_server_message(
    client: ApiClient, server: MockServer, tmp_path: Path
):
    server.add(
        "/api/audio/prepare",
        {"code": 500, "msg": "server says no"},
    )
    path = write_audio(tmp_path, b"abcd")
    with pytest.raises(ApiError) as excinfo:
        client.prepare_file(path, "en")
    assert str(excinfo.value) == "server says no"
    assert len(server.matching("/api/audio/prepare")) == 3


# ---------------------------------------------------------------------------
# upload
# ---------------------------------------------------------------------------
def test_upload_multipart_fields_offset_and_sign(
    client: ApiClient, server: MockServer, tmp_path: Path
):
    server.add("/api/audio/upload", {"status": 0, "code": 0, "data": ""})
    data = b"0123456789"
    path = write_audio(tmp_path, data)
    progress: list[float] = []

    client.upload_file("req-up", path, on_progress=progress.append)

    record = server.matching("/api/audio/upload")[-1]
    assert record.method == "POST"
    assert record.api == "upload"
    fields = {part.name: part.text for part in record.parts}
    before = client.time.now_s()
    assert fields["q"] == "req-up"
    assert fields["sliceId"] == "1"
    assert fields["sliceNum"] == "1"
    assert fields["type"] == "1"
    assert "retryCount" not in fields
    assert abs(int(fields["curtime"]) - (before + 240)) <= 2
    assert_signature(fields)
    assert fields["keyfrom"] == "classtranslate.2.4.2.android"
    assert fields["imei"] == "imei-1234"

    file_part = record.part_values("file")[0]
    assert file_part.filename == "clip.wav"
    assert file_part.body == data
    assert progress[0] == 0.0
    assert progress[-1] == 1.0


def test_upload_slices_from_slice_id_one(
    client: ApiClient, server: MockServer, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(api_module, "SLICE_SIZE", 5)
    server.add("/api/audio/upload", {"status": 0, "code": 0})
    data = b"0123456789AB"  # 12 bytes -> 3 slices of 5/5/2
    path = write_audio(tmp_path, data)
    progress: list[float] = []

    client.upload_file("req-slices", path, on_progress=progress.append)

    records = server.matching("/api/audio/upload")
    assert len(records) == 3
    assert [r.part_values("file")[0].body for r in records] == [b"01234", b"56789", b"AB"]
    assert [r.part_text("sliceId") for r in records] == ["1", "2", "3"]
    assert [r.part_text("sliceNum") for r in records] == ["3", "3", "3"]
    assert progress == [0.0, 5 / 12, 10 / 12, 1.0]


def test_upload_206_resyncs_and_retries_with_retry_count(
    client: ApiClient, server: MockServer, tmp_path: Path
):
    server.add(
        "/api/audio/upload",
        {"status": 0, "code": 206},
        {"status": 0, "code": 0},
    )
    path = write_audio(tmp_path, b"abcd")
    client.upload_file("req-206", path)

    assert len(server.matching("/api/time/now")) == 1
    records = server.matching("/api/audio/upload")
    assert len(records) == 2
    assert records[0].part_text("retryCount") is None
    assert records[1].part_text("retryCount") == "1"
    for record in records:
        fields = {part.name: part.text for part in record.parts}
        assert_signature(fields)


def test_upload_gives_up_after_three_attempts(
    client: ApiClient, server: MockServer, tmp_path: Path
):
    server.add("/api/audio/upload", {"code": 500, "msg": "nope"})
    path = write_audio(tmp_path, b"abcd")
    with pytest.raises(ApiError) as excinfo:
        client.upload_file("req-fail", path)
    assert "nope" in str(excinfo.value)
    records = server.matching("/api/audio/upload")
    assert len(records) == 3
    assert [r.part_text("retryCount") for r in records] == [None, "1", "2"]


# ---------------------------------------------------------------------------
# live envelope quirks (references/11)
# ---------------------------------------------------------------------------
def test_audio_endpoints_use_error_code_and_result_aliases(
    client: ApiClient, server: MockServer, tmp_path: Path
):
    """The live audio API answers with {"errorCode":"0","result":...}."""
    server.add("/api/audio/prepare", {"errorCode": "0", "msg": None, "result": "rid-alias"})
    server.add("/api/audio/upload", {"errorCode": "0", "msg": None, "result": None})
    server.add("/api/audio/merge", {"errorCode": "0", "msg": None, "result": None})
    server.add(
        "/api/audio/get_progress",
        {"errorCode": "0", "msg": None, "result": [{"taskId": "rid-alias", "status": "3"}]},
    )
    server.add(
        "/api/audio/get_result",
        {
            "errorCode": "0",
            "msg": None,
            "result": [
                {
                    "sentence": "Linear algebra is important.",
                    "encoutput": "",
                    "encoutput_shape": "",
                    "word_timestamps": [0, 400],
                    "word_timestamps_eds": [400, 1280],
                }
            ],
        },
    )
    path = write_audio(tmp_path, b"abcd")

    request_id = client.prepare_file(path, "en")
    client.upload_file(request_id, path)
    client.merge(request_id)
    assert client.get_progress(request_id) == 3
    sentences = client.get_result(request_id)
    assert [sentence.sentence for sentence in sentences] == ["Linear algebra is important."]
    assert (sentences[0].bg, sentences[0].ed) == (0, 1280)


def test_audio_business_error_raises_with_error_code(
    client: ApiClient, server: MockServer, tmp_path: Path
):
    server.add(
        "/api/audio/prepare",
        {"errorCode": "4000007", "msg": "Error Code: 4000007", "result": None},
    )
    path = write_audio(tmp_path, b"RIFF" + b"\x00" * 40)
    with pytest.raises(ApiError) as excinfo:
        client.prepare_file(path, "en")
    assert excinfo.value.code == 4000007
    assert "4000007" in str(excinfo.value)
    assert len(server.matching("/api/audio/prepare")) == 3


# ---------------------------------------------------------------------------
# progress / result
# ---------------------------------------------------------------------------
def test_progress_accepts_int_and_string(client: ApiClient, server: MockServer):
    server.add(
        "/api/audio/get_progress",
        {"status": 0, "data": [{"status": "9"}]},
        {"status": 0, "data": [{"status": 6}]},
        {"status": 0, "data": []},
        {"status": 0, "data": [{}]},
    )
    assert client.get_progress("rid") == 9
    assert client.get_progress("rid") == 6
    assert client.get_progress("rid") == 3
    assert client.get_progress("rid") == 3
    record = server.matching("/api/audio/get_progress")[0]
    assert record.api == "get_progress"
    assert record.form()["q"] == "rid"
    assert_signature(record.form())


def test_result_maps_timestamps_and_drops_translate(client: ApiClient, server: MockServer):
    server.add(
        "/api/audio/get_result",
        {
            "status": 0,
            "data": [
                {
                    "sentence": "去上海。",
                    "translate": "Go to Shanghai.",
                    "word_timestamps": [100, 250],
                    "word_timestamps_eds": [900, 2000],
                },
                {
                    "sentence": "  ",
                    "translate": "",
                    "word_timestamps": [],
                    "word_timestamps_eds": [],
                },
            ],
        },
    )
    sentences = client.get_result("rid")
    assert len(sentences) == 1
    sentence = sentences[0]
    assert sentence.sentence == "去上海。"
    assert sentence.bg == 100
    assert sentence.ed == 2000
    assert sentence.translate is None
    assert sentence.type == 0
    assert server.matching("/api/audio/get_result")[0].api == "get_result"


# ---------------------------------------------------------------------------
# orchestration
# ---------------------------------------------------------------------------
def _script_pipeline(server: MockServer, result_items: list[dict[str, Any]]) -> None:
    server.add("/api/audio/prepare", {"status": 0, "code": 0, "data": "req-pipe"})
    server.add("/api/audio/upload", {"status": 0, "code": 0})
    server.add("/api/audio/merge", {"status": 0, "code": 0})
    server.add(
        "/api/audio/get_progress",
        {"status": 0, "data": [{"status": 9}]},
    )
    server.add(
        "/api/audio/get_result",
        {"status": 0, "data": []},
        {"status": 0, "data": result_items},
    )


def test_transcribe_file_stages_and_success(
    client: ApiClient, server: MockServer, tmp_path: Path
):
    _script_pipeline(
        server,
        [
            {
                "sentence": "hello",
                "translate": "你好",
                "word_timestamps": [0, 10],
                "word_timestamps_eds": [500, 1200],
            }
        ],
    )
    path = write_audio(tmp_path, b"abcd", name="meeting.mp3")
    stages: list[tuple[str, float]] = []

    sentences = client.transcribe_file(path, "en", on_stage=lambda s, p: stages.append((s, p)))

    assert [s.sentence for s in sentences] == ["hello"]
    assert sentences[0].translate is None
    assert sentences[0].bg == 0
    assert sentences[0].ed == 1200
    names = [name for name, _ in stages]
    assert names[0] == "prepare"
    assert names[-1] == "result"
    for expected in ("prepare", "upload", "merge", "processing", "result"):
        assert expected in names
    assert stages[-1] == ("result", 1.0)
    fractions = [fraction for _, fraction in stages]
    assert fractions == sorted(fractions)

    merge_record = server.matching("/api/audio/merge")[0]
    assert merge_record.api == "merge"
    assert_signature(merge_record.form())


def test_transcribe_file_tolerates_result_not_ready(
    client: ApiClient, server: MockServer, tmp_path: Path
):
    """The live server answers get_result with code 207 until the task is done."""
    server.add("/api/audio/prepare", {"status": 0, "code": 0, "data": "req-207"})
    server.add("/api/audio/upload", {"status": 0, "code": 0})
    server.add("/api/audio/merge", {"status": 0, "code": 0})
    server.add("/api/audio/get_progress", {"status": 0, "data": [{"status": "9"}]})
    calls = {"count": 0}

    def result_route(record: Record):
        calls["count"] += 1
        if calls["count"] <= 3:  # one full get_result call's retry budget
            return {"code": 207, "msg": "Error Code: 207"}
        return {
            "status": 0,
            "data": [
                {"sentence": "ready", "word_timestamps": [0], "word_timestamps_eds": [900]}
            ],
        }

    server.add("/api/audio/get_result", result_route)
    path = write_audio(tmp_path, b"abcd")

    sentences = client.transcribe_file(path, "en")

    assert [sentence.sentence for sentence in sentences] == ["ready"]
    assert len(server.matching("/api/audio/get_result")) == 4


def test_transcribe_file_fails_on_progress_6(
    client: ApiClient, server: MockServer, tmp_path: Path
):
    server.add("/api/audio/prepare", {"status": 0, "code": 0, "data": "req-fail"})
    server.add("/api/audio/upload", {"status": 0, "code": 0})
    server.add("/api/audio/merge", {"status": 0, "code": 0})
    server.add("/api/audio/get_progress", {"status": 0, "data": [{"status": 6}]})
    path = write_audio(tmp_path, b"abcd")

    with pytest.raises(ApiError) as excinfo:
        client.transcribe_file(path, "en")
    assert excinfo.value.code == 6
    assert "6" in str(excinfo.value)
    assert server.matching("/api/audio/get_result") == []


def test_transcribe_file_times_out_instead_of_looping(
    server: MockServer, config: AppConfig, tmp_path: Path
):
    server.add("/api/time/now", time_payload())
    server.add("/api/audio/prepare", {"status": 0, "code": 0, "data": "req-timeout"})
    server.add("/api/audio/upload", {"status": 0, "code": 0})
    server.add("/api/audio/merge", {"status": 0, "code": 0})
    server.add("/api/audio/get_progress", {"status": 0, "data": [{"status": 9}]})
    server.add("/api/audio/get_result", {"status": 0, "data": []})
    config.poll_interval = 0.01
    path = write_audio(tmp_path, b"abcd")
    api = ApiClient(config, signer=fake_sign, overall_timeout=0.08)
    try:
        with pytest.raises(ApiError) as excinfo:
            api.transcribe_file(path, "en")
        assert "timed out" in str(excinfo.value)
    finally:
        api.close()


def test_transcribe_file_cancellation(client: ApiClient, server: MockServer, tmp_path: Path):
    path = write_audio(tmp_path, b"abcd")
    with pytest.raises(CancelledError):
        client.transcribe_file(path, "en", should_cancel=lambda: True)
    assert server.records == []


# ---------------------------------------------------------------------------
# summary
# ---------------------------------------------------------------------------
def test_submit_summary_multipart_and_target_normalisation(
    client: ApiClient, server: MockServer
):
    server.add(
        "/intertranscribe/api/summarize/process",
        {
            "status": 0,
            "code": 0,
            "data": {"processId": "pid-1", "processStatus": "GENERATING"},
        },
    )
    sentences = [
        Sentence("今天讲矩阵。", bg=0, ed=1200),
        Sentence("先复习行列式。", bg=1200, ed=2500, translate="Review determinants."),
    ]

    job = client.submit_summary(sentences, "zh-CHS", "translate")

    assert job.process_id == "pid-1"
    assert job.status == "GENERATING"
    assert job.summary is None
    assert job.target_language == "zh-CN"
    assert job.mode == "TRANSLATE"

    record = server.matching("/intertranscribe/api/summarize/process")[-1]
    assert record.api == "summarize"
    assert len(record.part_values("imei")) == 1
    assert len(record.part_values("keyfrom")) == 1
    assert len(record.part_values("product")) == 1
    assert len(record.part_values("model")) == 1
    assert record.part_text("targetLanguage") == "zh-CN"
    assert record.part_text("summarizeContent") == "TRANSLATE"
    assert record.part_text("retry") == "true"

    body = json.loads(record.part_text("text"))
    assert body["result"][0] == {
        "sentence": "今天讲矩阵。",
        "word_timestamps": [0],
        "word_timestamps_eds": [1200],
    }
    assert body["result"][1]["translate"] == "Review determinants."
    assert body["result"][1]["word_timestamps"] == [1200]
    assert body["result"][1]["word_timestamps_eds"] == [2500]


def test_submit_summary_null_data_is_failure(client: ApiClient, server: MockServer):
    server.add("/intertranscribe/api/summarize/process", {"status": 0, "code": 0, "data": None})
    job = client.submit_summary([Sentence("hi")], "en", "SENTENCE")
    assert job.status == "FAILURE"
    assert job.process_id == ""


def test_get_summary_parses_nested_summary_and_dest_key(
    client: ApiClient, server: MockServer
):
    summary_json = json.dumps(
        {
            "title": "Review",
            "keyPoints": [
                {
                    "keyPoint": "Matrices",
                    "subKeyPoints": [
                        {"subKeyPoint": "Dimensions", "detailedAnalysis": "rows x cols"}
                    ],
                }
            ],
            "conclusion": "Practice inverses.",
        }
    )
    server.add(
        "/intertranscribe/api/summarize/status",
        {
            "status": 0,
            "code": 0,
            "data": {
                "processId": "pid-2",
                "processStatus": "SUCCESS",
                "summarizeDestMap": {
                    "other": {
                        "processId": "pid-2",
                        "summarizedText": summary_json,
                        "createdAt": 1710000000000,
                        "destKey": "other",
                    }
                },
            },
        },
    )

    job = client.get_summary("pid-2")

    assert job.status == "SUCCESS"
    assert job.dest_key == "other"
    assert job.summary is not None
    assert job.summary.title == "Review"
    assert job.summary.key_points[0].key_point == "Matrices"
    assert job.summary.key_points[0].sub_key_points[0].sub_key_point == "Dimensions"
    assert job.summary.conclusion == "Practice inverses."

    record = [r for r in server.records if r.path.startswith("/intertranscribe/api/summarize/status")][-1]
    assert record.method == "GET"
    assert record.api == "summarize-status"
    params = record.query_params()
    assert params["detail"] == "true"
    assert params["imei"] == "imei-1234"
    assert "keyfrom" not in params
    assert "sign" not in params


def test_get_summary_accepts_result_alias(client: ApiClient, server: MockServer):
    server.add(
        "/intertranscribe/api/summarize/status",
        {
            "status": 0,
            "result": {
                "processId": "pid-3",
                "processStatus": "GENERATING",
            },
        },
    )
    job = client.get_summary("pid-3")
    assert job.process_id == "pid-3"
    assert job.status == "GENERATING"
    assert job.summary is None


def test_poll_summary_generating_then_success(client: ApiClient, server: MockServer):
    summary_json = json.dumps(
        {"title": "T", "keyPoints": [], "conclusion": "done"}
    )
    server.add(
        "/intertranscribe/api/summarize/status",
        {
            "status": 0,
            "data": {"processId": "pid-4", "processStatus": "GENERATING"},
        },
        {
            "status": 0,
            "data": {
                "processId": "pid-4",
                "processStatus": "SUCCESS",
                "summarizeDestMap": {
                    "default": {"summarizedText": summary_json, "destKey": "default"}
                },
            },
        },
    )
    progress: list[float] = []
    job = client.poll_summary("pid-4", on_progress=progress.append)

    assert job.status == "SUCCESS"
    assert job.dest_key == "default"
    assert job.summary is not None and job.summary.conclusion == "done"
    assert progress[-1] == 1.0
    assert progress == sorted(progress)
    status_calls = [r for r in server.records if r.path.startswith("/intertranscribe/api/summarize/status")]
    assert len(status_calls) == 2


def test_poll_summary_failure_terminal(client: ApiClient, server: MockServer):
    server.add(
        "/intertranscribe/api/summarize/status",
        {"status": 0, "data": {"processId": "pid-5", "processStatus": "FAILURE"}},
    )
    job = client.poll_summary("pid-5")
    assert job.status == "FAILURE"
    status_calls = [r for r in server.records if r.path.startswith("/intertranscribe/api/summarize/status")]
    assert len(status_calls) == 1


def test_get_summary_http_403_raises(client: ApiClient, server: MockServer):
    """Duplicate imei parts make status return 403 in the live service."""
    server.add("/intertranscribe/api/summarize/status", (403, {"code": 403}))
    with pytest.raises(ApiError) as excinfo:
        client.get_summary("pid-forbidden")
    assert excinfo.value.code == 403


# ---------------------------------------------------------------------------
# keywords
# ---------------------------------------------------------------------------
def test_keywords_language_gate(client: ApiClient, server: MockServer):
    sentences = [Sentence("你好")]
    assert client.keywords(sentences, "zh-CHS") == []
    assert server.records == []


def test_keywords_payload_uses_first_20_sentences(client: ApiClient, server: MockServer):
    server.add(
        "/interds/summarize",
        {"status": 0, "data": {"summarizedTexts": [" matrix ", "determinant", ""]}},
    )
    sentences = [Sentence(f"sentence {index}") for index in range(25)]

    keywords = client.keywords(sentences, "en-US")

    assert keywords == ["matrix", "determinant"]
    record = server.matching("/interds/summarize")[-1]
    assert record.method == "POST"
    assert record.api == "summarize"
    form = record.form()
    assert form["language"] == "en"
    assert form["texts[]"] == ", ".join(f"sentence {index}" for index in range(20))
    assert form["keyfrom"] == "classtranslate.2.4.2.android"
    assert form["product"] == "classtranslate"
    assert form["imei"] == "imei-1234"


def test_keywords_raises_server_message(client: ApiClient, server: MockServer):
    server.add("/interds/summarize", {"code": 400, "msg": "bad text"})
    with pytest.raises(ApiError) as excinfo:
        client.keywords([Sentence("hello")], "de")
    assert str(excinfo.value) == "bad text"


# ---------------------------------------------------------------------------
# ASR log
# ---------------------------------------------------------------------------
def test_report_asr_log_fields(client: ApiClient, server: MockServer):
    server.add("/interasr/api/log", {"code": 0, "msg": "OK"})
    sentences = [Sentence(f"s{index}") for index in range(25)]

    client.report_asr_log(["rid-a", "rid-b"], sentences, "zh-CHS", 42310, "REALTIME")

    record = server.matching("/interasr/api/log")[-1]
    assert record.method == "POST"
    assert record.api == "interasr_api_log"
    form = record.form()
    assert form["requestId"] == "rid-a,rid-b"
    assert form["type"] == "REALTIME"
    assert form["language"] == "zh"
    assert form["deviceLanguage"] == "en"
    assert form["devicePlatform"] == "Desktop"
    assert form["appLanguage"] == "en"
    assert form["localCode"] == "UNDEF"
    assert form["isVip"] == "false"
    assert form["userType"] == "NOT_VIP"
    assert form["duration"] == "42310"
    assert form["keyfrom"] == "classtranslate.2.4.2.android"
    assert form["product"] == "classtranslate"
    assert form["model"] == "Desktop"
    assert form["imei"] == "imei-1234"
    result = json.loads(form["asrResult"])
    assert len(result) == 20
    assert result[0] == {"sentence": "s0"}
    assert result[-1] == {"sentence": "s19"}


def test_report_asr_log_source_mapping(
    client: ApiClient, server: MockServer, monkeypatch: pytest.MonkeyPatch
):
    server.add("/interasr/api/log", {"code": 0})
    client.report_asr_log(["r"], [Sentence("x")], "en", 1000, "LONG_AUDIO")
    client.report_asr_log(["r"], [Sentence("x")], "en", 1000, 1)  # imported file
    client.report_asr_log(["r"], [Sentence("x")], "en", 1000)  # default
    types = [record.form()["type"] for record in server.matching("/interasr/api/log")]
    assert types == ["LONG_AUDIO", "LONG_AUDIO", "REALTIME"]


def test_report_asr_log_is_best_effort(client: ApiClient, server: MockServer):
    server.add("/interasr/api/log", {"code": 500, "msg": "ignored"})
    client.report_asr_log(["rid"], [Sentence("hello")], "en", 10)
    # No exception expected; telemetry failures never break the main flow.
    assert len(server.matching("/interasr/api/log")) == 1


def test_report_asr_log_respects_config_toggle(
    client: ApiClient, server: MockServer
):
    client.config.send_asr_log = False
    client.report_asr_log(["rid"], [Sentence("hello")], "en", 10)
    assert server.records == []


# ---------------------------------------------------------------------------
# logging redaction
# ---------------------------------------------------------------------------
def test_log_sink_omits_signing_material_unless_debug(
    config: AppConfig, server: MockServer, tmp_path: Path
):
    server.add("/api/time/now", time_payload())
    server.add("/api/audio/prepare", {"status": 0, "code": 0, "data": "rid"})
    path = write_audio(tmp_path, b"abcd")
    logs: list[tuple[str, str]] = []

    quiet = ApiClient(config, log_sink=lambda level, msg: logs.append((level, msg)), signer=fake_sign)
    try:
        quiet.prepare_file(path, "en")
    finally:
        quiet.close()
    rendered = "\n".join(message for _, message in logs)
    assert "/api/audio/prepare" in rendered
    assert "sign=" not in rendered
    assert "salt=" not in rendered

    debug_logs: list[tuple[str, str]] = []
    verbose = ApiClient(
        config,
        log_sink=lambda level, msg: debug_logs.append((level, msg)),
        signer=fake_sign,
        debug=True,
    )
    try:
        verbose.prepare_file(path, "en")
    finally:
        verbose.close()
    debug_rendered = "\n".join(message for _, message in debug_logs)
    assert "sign=" in debug_rendered
    assert "salt=" in debug_rendered
