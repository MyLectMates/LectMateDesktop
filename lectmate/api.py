"""HTTP client for the LectMate/Youdao endpoints.

Implements the public surface described by ``references/05``,
``references/06`` and ``references/08``:

* server time correction (``/api/time/now``),
* long-audio file transcription (prepare/upload/merge/progress/result),
* AI summary submission + status polling,
* keyword extraction (``/interds/summarize``),
* ASR telemetry (``/interasr/api/log``).

Signing is delegated to :mod:`lectmate.signer` (``sign_zhiyun``).  The import
is lazy so this module can be imported before the native-derived signer is
available; tests may inject an alternative callable.
"""

from __future__ import annotations

import json
import os
import threading
import time
import uuid
from typing import Any, Callable, Iterable, Mapping, Sequence
from urllib.parse import quote

import requests

from .config import AppConfig
from .models import Sentence, SummaryJob

__all__ = [
    "ApiClient",
    "ApiError",
    "CancelledError",
    "TimeSync",
    "APP_KEY",
    "AUDIO_BASE_URL",
    "MAIN_BASE_URL",
    "TIME_URL",
    "SLICE_SIZE",
    "UPLOAD_TIME_SKEW",
    "KEYWORD_LANGUAGES",
    "PROGRESS_FAILURE_STATUSES",
]

APP_KEY = "79b70890a9425aa9"
SIGN_TYPE = "v4"
PRODUCT = "classtranslate"

MAIN_BASE_URL = "https://web.itranscribe.co"
AUDIO_BASE_URL = "https://openapi-sg.youdao.com"
TIME_URL = "https://interflow.youdao.com/api/time/now"

SLICE_SIZE = 10 * 1024 * 1024  # 10485760
UPLOAD_TIME_SKEW = 240  # seconds added to curtime for upload slices
SLICE_ATTEMPTS = 3  # attempts 0, 1, 2
SYNCED_RETRIES = 2  # prepare/merge: 2 retries after the initial attempt
INJECTED_KEYS = ("keyfrom", "product", "model", "imei")

KEYWORD_LANGUAGES = frozenset({"en", "es", "pt", "de"})
PROGRESS_FAILURE_STATUSES = frozenset({6, 12})
SUMMARY_SEQUENCE_MODES = frozenset({"TRANSLATE", "SENTENCE"})
ASR_LOG_SENTENCE_LIMIT = 20
KEYWORD_SENTENCE_LIMIT = 20

LogSink = Callable[[str, str], None]
ProgressCallback = Callable[[float], None]
StageCallback = Callable[[str, float], None]
CancelCallback = Callable[[], bool]


class ApiError(Exception):
    """A request failed (transport error, non-zero code or timeout)."""

    def __init__(self, message: str, code: int | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.code = code


class CancelledError(Exception):
    """The caller cancelled an orchestrated operation between requests."""


# ---------------------------------------------------------------------------
# signer
# ---------------------------------------------------------------------------
def _sign_zhiyun(curtime: int, salt: str, app_key: str = APP_KEY) -> str:
    """Default signer, imported lazily from :mod:`lectmate.signer`."""
    from .signer import sign_zhiyun

    return sign_zhiyun(int(curtime), salt, app_key=app_key)


# ---------------------------------------------------------------------------
# envelope helpers
# ---------------------------------------------------------------------------
def _as_code(value: Any) -> int | None:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if isinstance(value, str):
        try:
            return int(float(value.strip()))
        except (TypeError, ValueError):
            return None
    return None


def _envelope(payload: Mapping[str, Any]) -> tuple[bool, int | None, str]:
    """Return ``(success, code, msg)`` for the shared response envelope.

    ``status`` and ``code`` both exist on real responses and either being 0
    means success; ``errorCode`` is accepted as a ``code`` alias.
    """
    codes = [
        _as_code(payload.get(key))
        for key in ("code", "errorCode", "status")
        if payload.get(key) is not None
    ]
    known = [code for code in codes if code is not None]
    success = any(code == 0 for code in known)
    code = next((code for code in known if code != 0), known[0] if known else None)
    msg = payload.get("msg")
    return success, code, msg if isinstance(msg, str) else ("" if msg is None else str(msg))


def _is_time_out_of_sync(payload: Mapping[str, Any]) -> bool:
    return any(
        _as_code(payload.get(key)) == 206
        for key in ("code", "errorCode", "status")
        if payload.get(key) is not None
    )


def _payload_data(payload: Mapping[str, Any]) -> Any:
    """``data`` with the documented ``result`` alias."""
    data = payload.get("data")
    if data is None:
        data = payload.get("result")
    return data


def _join(base: str, path: str) -> str:
    if not path:
        return base
    return base.rstrip("/") + "/" + path.lstrip("/")


def _base_language(language: str | None) -> str:
    return (language or "").split("-")[0].strip().lower()


def _progress_status(value: Any) -> int:
    code = _as_code(value)
    return 3 if code is None else code


# ---------------------------------------------------------------------------
# time sync
# ---------------------------------------------------------------------------
class TimeSync:
    """Tracks ``server_now - local_now`` in milliseconds."""

    def __init__(
        self,
        base_url: str = TIME_URL,
        *,
        log_sink: LogSink | None = None,
        initial_offset_ms: int = 0,
        session: requests.Session | None = None,
        timeout: float = 30.0,
        on_offset: Callable[[int], None] | None = None,
        lock: threading.RLock | None = None,
    ) -> None:
        self.base_url = base_url
        self._offset = int(initial_offset_ms)
        self._log_sink = log_sink
        self._session = session if session is not None else requests.Session()
        self._owns_session = session is None
        self.timeout = timeout
        self._on_offset = on_offset
        self._lock = lock or threading.RLock()

    @property
    def offset(self) -> int:
        """Current offset in milliseconds (server minus local)."""
        return self._offset

    def now_ms(self) -> int:
        return int(time.time() * 1000) + self._offset

    def now_s(self) -> int:
        return self.now_ms() // 1000

    def sync(self) -> int:
        """Fetch the server timestamp and update the offset."""
        self._log("info", f"GET {self.base_url} api=time-now")
        try:
            with self._lock:
                response = self._session.get(
                    self.base_url,
                    headers={"api": "time-now"},
                    timeout=self.timeout,
                )
        except requests.RequestException as exc:
            raise ApiError(f"time sync failed: {exc}") from exc
        try:
            payload = response.json()
        except ValueError as exc:
            raise ApiError(
                f"time sync failed: invalid JSON (HTTP {response.status_code})"
            ) from exc
        if not isinstance(payload, Mapping):
            raise ApiError("time sync failed: response is not an object")
        success, code, msg = _envelope(payload)
        if not success:
            raise ApiError(msg or f"time sync failed (code {code})", code=code)

        data = _payload_data(payload)
        raw = data.get("timestamp") if isinstance(data, Mapping) else data
        timestamp = _as_code(raw)  # numeric coercion
        if timestamp is None:
            timestamp = self._parse_timestamp(raw)
        if timestamp is None:
            raise ApiError("time sync failed: missing timestamp")
        if timestamp < 10**11:  # tolerate a seconds value
            timestamp *= 1000
        offset = int(timestamp) - int(time.time() * 1000)
        self._offset = offset
        if self._on_offset is not None:
            self._on_offset(offset)
        self._log("info", f"time offset {offset} ms")
        return offset

    @staticmethod
    def _parse_timestamp(raw: Any) -> int | None:
        if isinstance(raw, bool) or raw is None:
            return None
        if isinstance(raw, (int, float)):
            return int(raw)
        if isinstance(raw, str):
            try:
                return int(float(raw.strip()))
            except (TypeError, ValueError):
                return None
        return None

    def close(self) -> None:
        if self._owns_session:
            self._session.close()

    def _log(self, level: str, message: str) -> None:
        if self._log_sink is None:
            return
        try:
            self._log_sink(level, message)
        except Exception:  # a UI log sink must never break requests
            pass


# ---------------------------------------------------------------------------
# API client
# ---------------------------------------------------------------------------
class ApiClient:
    """All HTTP endpoints of the desktop client, minus the WebSockets."""

    def __init__(
        self,
        config: AppConfig,
        log_sink: LogSink | None = None,
        *,
        time_sync: TimeSync | None = None,
        session: requests.Session | None = None,
        signer: Callable[..., str] | None = None,
        debug: bool = False,
        overall_timeout: float = 900.0,
    ) -> None:
        self.config = config
        self.log_sink = log_sink
        self.debug = debug
        self.overall_timeout = float(overall_timeout)
        self._signer = signer if signer is not None else _sign_zhiyun
        self.session = session if session is not None else requests.Session()
        self._owns_session = session is None
        self._http_lock = threading.RLock()
        if time_sync is not None:
            self.time = time_sync
        else:
            self.time = TimeSync(
                config.time_url,
                log_sink=log_sink,
                initial_offset_ms=config.time_offset_ms,
                session=self.session,
                timeout=config.request_timeout,
                lock=self._http_lock,
            )
        self._pending_errors: list[str] = []

    # -- lifecycle -----------------------------------------------------
    def close(self) -> None:
        if isinstance(self.time, TimeSync):
            self.time.close()
        if self._owns_session:
            self.session.close()

    def __enter__(self) -> "ApiClient":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    # -- logging -------------------------------------------------------
    @property
    def poll_interval(self) -> float:
        return max(0.0, float(self.config.poll_interval))

    @property
    def request_timeout(self) -> float:
        return float(self.config.request_timeout)

    def _log(self, level: str, message: str) -> None:
        if self.log_sink is None:
            return
        try:
            self.log_sink(level, message)
        except Exception:
            pass

    def _log_request(self, method: str, url: str, api: str | None) -> None:
        suffix = f" api={api}" if api else ""
        self._log("info", f"{method} {url}{suffix}")

    def _log_fields(self, fields: Iterable[tuple[str, Any]]) -> None:
        if not self.debug:
            return
        parts = []
        for key, value in fields:
            if key in ("sign", "salt"):
                parts.append(f"{key}={value}")
            elif key in ("file", "text", "asrResult"):
                length = len(value) if isinstance(value, (str, bytes)) else 0
                parts.append(f"{key}=<{length} bytes>")
            else:
                parts.append(f"{key}={value}")
        self._log("debug", "fields " + " ".join(parts))

    def _log_multipart(self, parts: Sequence[tuple[str, Any]]) -> None:
        if not self.debug:
            return
        rendered = []
        for name, value in parts:
            body = value[1] if isinstance(value, tuple) else value
            if name in ("sign", "salt"):
                rendered.append(f"{name}={body}")
            elif name in ("file", "text", "asrResult"):
                length = len(body) if isinstance(body, (str, bytes)) else 0
                rendered.append(f"{name}=<{length} bytes>")
            else:
                rendered.append(f"{name}={body}")
        self._log("debug", "parts " + " ".join(rendered))

    # -- signing / injection ------------------------------------------
    def _signed_fields(self, curtime: int | None = None) -> dict[str, Any]:
        salt = str(uuid.uuid4())
        stamp = int(self.time.now_s() if curtime is None else curtime)
        return {
            "appKey": APP_KEY,
            "salt": salt,
            "curtime": stamp,
            "sign": self._signer(stamp, salt, APP_KEY),
            "signType": SIGN_TYPE,
        }

    def _injection_fields(self) -> dict[str, str]:
        return {
            "keyfrom": self.config.keyfrom,
            "product": PRODUCT,
            "model": self.config.model,
            "imei": self.config.imei,
        }

    # -- HTTP primitives ----------------------------------------------
    def _send(
        self,
        method: str,
        url: str,
        *,
        api: str | None = None,
        params: Mapping[str, Any] | None = None,
        data: Mapping[str, Any] | None = None,
        files: Sequence[tuple[str, Any]] | None = None,
    ) -> dict[str, Any]:
        headers: dict[str, str] = {}
        if api:
            headers["api"] = api
        self._log_request(method, url, api)
        try:
            with self._http_lock:
                response = self.session.request(
                    method,
                    url,
                    headers=headers or None,
                    params=params,
                    data=data,
                    files=files,
                    timeout=self.request_timeout,
                )
        except requests.RequestException as exc:
            raise ApiError(f"{method} {url} failed: {exc}") from exc
        try:
            payload = response.json()
        except ValueError as exc:
            raise ApiError(
                f"{method} {url} failed: invalid JSON (HTTP {response.status_code})"
            ) from exc
        if not isinstance(payload, dict):
            raise ApiError(f"{method} {url} failed: response is not an object")
        success, code, msg = _envelope(payload)
        self._log(
            "info" if success else "warning",
            f"{method} {url} -> HTTP {response.status_code} code={code} ok={success}",
        )
        return payload

    def _post_form(
        self,
        base: str,
        path: str,
        fields: Mapping[str, Any],
        api: str,
        *,
        retries: int = 0,
    ) -> dict[str, Any]:
        url = _join(base, path)
        last_msg = ""
        last_code: int | None = None
        for attempt in range(retries + 1):
            body: dict[str, Any] = {key: value for key, value in fields.items()}
            body.update(self._injection_fields())
            self._log_fields(body.items())
            payload = self._send("POST", url, api=api, data=body)
            if _is_time_out_of_sync(payload):
                self.sync_time()
                last_msg, last_code = "time out of sync (206)", 206
                continue
            success, code, msg = _envelope(payload)
            if success:
                return payload
            last_msg, last_code = msg, code
            if attempt < retries:
                self._log("info", f"{path} failed (code {code}); retrying")
        raise ApiError(
            last_msg or f"{path} failed (code {last_code})", code=last_code
        )

    def _multipart_parts(
        self, fields: Iterable[tuple[str, Any]], file_part: tuple[str, str, bytes] | None
    ) -> list[tuple[str, Any]]:
        parts: list[tuple[str, Any]] = []
        names: set[str] = set()
        for key, value in fields:
            parts.append((key, (None, str(value))))
            names.add(key)
        if file_part is not None:
            filename, content_type, blob = file_part
            parts.append(("file", (filename, blob, content_type)))
            names.add("file")
        # Multipart injection appends the device fields; one copy is enough.
        for key, value in self._injection_fields().items():
            if key in names:
                continue
            parts.append((key, (None, value)))
            names.add(key)
        return parts

    def _post_multipart(
        self,
        base: str,
        path: str,
        fields: Iterable[tuple[str, Any]],
        api: str,
        *,
        file_part: tuple[str, str, bytes] | None = None,
    ) -> dict[str, Any]:
        url = _join(base, path)
        parts = self._multipart_parts(fields, file_part)
        self._log_multipart(parts)
        payload = self._send("POST", url, api=api, files=parts)
        if _is_time_out_of_sync(payload):
            # Only 206 is retried automatically: resubmitting a summary after
            # a clock resync is the documented recovery.
            self.sync_time()
            payload = self._send("POST", url, api=api, files=parts)
            if _is_time_out_of_sync(payload):
                raise ApiError("time out of sync (206)", code=206)
        success, code, msg = _envelope(payload)
        if not success:
            raise ApiError(msg or f"{path} failed (code {code})", code=code)
        return payload

    # -- time ----------------------------------------------------------
    def sync_time(self) -> int:
        offset = self.time.sync()
        self.config.time_offset_ms = offset
        return offset

    @property
    def time_offset_ms(self) -> int:
        return self.time.offset

    # -- file transcription -------------------------------------------
    def prepare_file(self, path: str, lang: str) -> str:
        size = os.path.getsize(path)
        base_name = os.path.basename(path)
        stem, dot_ext = os.path.splitext(base_name)
        audio_format = (dot_ext[1:] if dot_ext else "") or "mp3"
        slice_num = max(1, (size + SLICE_SIZE - 1) // SLICE_SIZE)
        lang_type = "en-PURE" if lang == "en" else lang

        signed = self._signed_fields()
        fields: dict[str, Any] = {
            "salt": signed["salt"],
            "type": 1,
            "appKey": APP_KEY,
            "sliceNum": slice_num,
            "name": stem,
            "fileSize": size,
            "curtime": signed["curtime"],
            "langType": lang_type,
            "sign": signed["sign"],
            "signType": SIGN_TYPE,
            "format": audio_format,
        }
        payload = self._post_form(
            self.config.audio_base_url,
            "/api/audio/prepare",
            fields,
            "prepare",
            retries=SYNCED_RETRIES,
        )
        data = _payload_data(payload)
        if not isinstance(data, str) or not data.strip():
            raise ApiError("prepare failed: missing requestId")
        return data.strip()

    def upload_file(
        self,
        request_id: str,
        path: str,
        on_progress: ProgressCallback | None = None,
        *,
        should_cancel: CancelCallback | None = None,
    ) -> None:
        size = os.path.getsize(path)
        total = max(size, 1)
        filename = os.path.basename(path)
        slice_num = max(1, (size + SLICE_SIZE - 1) // SLICE_SIZE)
        url = _join(self.config.audio_base_url, "/api/audio/upload")
        uploaded = 0
        last_reported = -1.0

        def report(fraction: float) -> None:
            nonlocal last_reported
            if on_progress is None:
                return
            value = max(0.0, min(1.0, fraction))
            if value != last_reported:
                last_reported = value
                on_progress(value)

        report(0.0)

        with open(path, "rb") as handle:
            for slice_id in range(1, slice_num + 1):
                self._raise_if_cancelled(should_cancel)
                chunk = handle.read(SLICE_SIZE)
                last_msg = ""
                last_code: int | None = None
                uploaded_slice = False
                for attempt in range(SLICE_ATTEMPTS):
                    if attempt:
                        self._raise_if_cancelled(should_cancel)
                    curtime = self.time.now_s() + UPLOAD_TIME_SKEW
                    signed = self._signed_fields(curtime)
                    fields: list[tuple[str, Any]] = [
                        ("q", request_id),
                        ("appKey", APP_KEY),
                        ("salt", signed["salt"]),
                        ("curtime", signed["curtime"]),
                        ("sign", signed["sign"]),
                        ("signType", SIGN_TYPE),
                        ("sliceId", slice_id),
                        ("sliceNum", slice_num),
                        ("type", 1),
                    ]
                    if attempt > 0:
                        fields.append(("retryCount", attempt))
                    parts = self._multipart_parts(
                        fields, (filename, "application/octet-stream", chunk)
                    )
                    self._log_multipart(parts)
                    payload = self._send("POST", url, api="upload", files=parts)
                    if _is_time_out_of_sync(payload):
                        self.sync_time()
                        last_msg, last_code = "time out of sync (206)", 206
                        continue
                    success, code, msg = _envelope(payload)
                    if success:
                        uploaded_slice = True
                        break
                    last_msg, last_code = msg, code
                    self._log(
                        "info",
                        f"upload slice {slice_id} attempt {attempt} failed (code {code})",
                    )
                if not uploaded_slice:
                    raise ApiError(
                        last_msg
                        or f"upload slice {slice_id}/{slice_num} failed (code {last_code})",
                        code=last_code,
                    )
                uploaded += len(chunk)
                report(uploaded / total)
        report(1.0)

    def merge(self, request_id: str) -> None:
        signed = self._signed_fields()
        fields: dict[str, Any] = {
            "q": request_id,
            "appKey": APP_KEY,
            "salt": signed["salt"],
            "curtime": signed["curtime"],
            "sign": signed["sign"],
            "signType": SIGN_TYPE,
        }
        self._post_form(
            self.config.audio_base_url,
            "/api/audio/merge",
            fields,
            "merge",
            retries=SYNCED_RETRIES,
        )

    def _query_file(self, request_id: str, path: str, api: str) -> dict[str, Any]:
        signed = self._signed_fields()
        fields: dict[str, Any] = {
            "q": request_id,
            "appKey": APP_KEY,
            "salt": signed["salt"],
            "curtime": signed["curtime"],
            "sign": signed["sign"],
            "signType": SIGN_TYPE,
        }
        return self._post_form(
            self.config.audio_base_url, path, fields, api, retries=SYNCED_RETRIES
        )

    def get_progress(self, request_id: str) -> int:
        payload = self._query_file(request_id, "/api/audio/get_progress", "get_progress")
        data = _payload_data(payload)
        if not isinstance(data, list) or not data:
            return 3
        first = data[0]
        if not isinstance(first, Mapping):
            return 3
        return _progress_status(first.get("status", 3))

    def get_result(self, request_id: str) -> list[Sentence]:
        payload = self._query_file(request_id, "/api/audio/get_result", "get_result")
        data = _payload_data(payload)
        if data is None:
            return []
        if not isinstance(data, list):
            raise ApiError("get_result failed: data is not a list")
        sentences: list[Sentence] = []
        for item in data:
            if not isinstance(item, Mapping):
                continue
            sentence = Sentence.from_result(item)
            if sentence.sentence.strip():
                sentences.append(sentence)
        return sentences

    def transcribe_file(
        self,
        path: str,
        lang: str,
        on_stage: StageCallback | None = None,
        should_cancel: CancelCallback | None = None,
        on_request_id: Callable[[str], None] | None = None,
    ) -> list[Sentence]:
        """Run prepare -> upload -> merge -> poll and return sentences.

        ``on_stage`` receives ``(stage, fraction)`` where ``stage`` is one of
        ``prepare``/``upload``/``merge``/``processing``/``result`` and
        ``fraction`` is overall progress in ``[0, 1]``.  Cancellation is
        checked between requests and raises :class:`CancelledError`.
        """

        def stage(name: str, fraction: float) -> None:
            if on_stage is not None:
                on_stage(name, max(0.0, min(1.0, fraction)))

        self._raise_if_cancelled(should_cancel)
        stage("prepare", 0.0)
        request_id = self.prepare_file(path, lang)
        if on_request_id is not None:
            on_request_id(request_id)
        stage("prepare", 0.05)

        self._raise_if_cancelled(should_cancel)
        stage("upload", 0.05)
        self.upload_file(
            request_id,
            path,
            on_progress=lambda fraction: stage("upload", 0.05 + 0.7 * fraction),
            should_cancel=should_cancel,
        )
        stage("upload", 0.75)

        self._raise_if_cancelled(should_cancel)
        stage("merge", 0.75)
        self.merge(request_id)
        stage("merge", 0.85)

        stage("processing", 0.85)
        deadline = time.monotonic() + self.overall_timeout
        polls = 0
        last_status: int | None = None
        while True:
            self._raise_if_cancelled(should_cancel)
            try:
                last_status = self.get_progress(request_id)
            except ApiError as exc:
                # references/05 §3: progress transport/server failures are
                # requeued; only statuses 6/12 terminate the task.
                self._log("info", f"progress poll failed: {exc}")
                last_status = None
            else:
                if last_status in PROGRESS_FAILURE_STATUSES:
                    raise ApiError(
                        f"transcription failed (progress status {last_status})",
                        code=last_status,
                    )
            try:
                sentences = self.get_result(request_id)
            except ApiError as exc:
                # The server reports "not ready" as a non-zero code (e.g. 207)
                # until the result list exists; keep polling within the budget.
                self._log("info", f"result poll not ready: {exc}")
                sentences = []
            if sentences:
                stage("result", 1.0)
                return sentences
            polls += 1
            stage("processing", min(0.99, 0.85 + 0.14 * (1.0 - 0.5**polls)))
            if time.monotonic() >= deadline:
                raise ApiError(
                    f"transcription timed out after {self.overall_timeout:.0f}s "
                    f"(last progress status {last_status})"
                )
            self._sleep()

    # -- summary -------------------------------------------------------
    def submit_summary(
        self, sentences: list[Sentence], target_language: str, mode: str
    ) -> SummaryJob:
        target = "zh-CN" if target_language == "zh-CHS" else (target_language or "en")
        normalised_mode = (mode or "SENTENCE").strip().upper()
        if normalised_mode not in SUMMARY_SEQUENCE_MODES:
            normalised_mode = "SENTENCE"
        body = {"result": [sentence.to_summary_item() for sentence in sentences]}
        text = json.dumps(body, ensure_ascii=False)
        fields = [
            ("imei", self.config.imei),
            ("keyfrom", self.config.keyfrom),
            ("text", text),
            ("targetLanguage", target),
            ("summarizeContent", normalised_mode),
            ("retry", "true"),
        ]
        payload = self._post_multipart(
            self.config.main_base_url,
            "/intertranscribe/api/summarize/process",
            fields,
            "summarize",
        )
        data = _payload_data(payload)
        return SummaryJob.from_payload(
            data if isinstance(data, Mapping) else None,
            target_language=target,
            mode=normalised_mode,
        )

    def get_summary(self, process_id: str, detail: bool = True) -> SummaryJob:
        url = _join(
            self.config.main_base_url,
            f"/intertranscribe/api/summarize/status/{quote(process_id, safe='')}",
        )
        payload = self._send(
            "GET",
            url,
            api="summarize-status",
            params={"detail": "true" if detail else "false", "imei": self.config.imei},
        )
        success, code, msg = _envelope(payload)
        if not success:
            raise ApiError(msg or f"summary status failed (code {code})", code=code)
        data = _payload_data(payload)
        return SummaryJob.from_payload(
            data if isinstance(data, Mapping) else None,
            fallback_process_id=process_id,
        )

    def poll_summary(
        self,
        process_id: str,
        on_progress: ProgressCallback | None = None,
        should_cancel: CancelCallback | None = None,
    ) -> SummaryJob:
        deadline = time.monotonic() + self.overall_timeout
        progress = 0.0
        while True:
            self._raise_if_cancelled(should_cancel)
            job = self.get_summary(process_id)
            if job.status == "SUCCESS":
                if on_progress is not None:
                    on_progress(1.0)
                return job
            if job.status in ("FAILURE", "TIMEOUT"):
                return job
            progress += (1.0 - progress) / 3.0
            if on_progress is not None:
                on_progress(min(progress, 0.99))
            if time.monotonic() >= deadline:
                timed_out = SummaryJob(
                    process_id=process_id,
                    status="TIMEOUT",
                    summary=job.summary,
                    target_language=job.target_language,
                    mode=job.mode,
                    dest_key=job.dest_key,
                )
                return timed_out
            self._sleep()

    # -- keywords ------------------------------------------------------
    def keywords(self, sentences: list[Sentence], language: str) -> list[str]:
        base = _base_language(language)
        if base not in KEYWORD_LANGUAGES:
            self._log("info", f"keywords skipped for language {language!r}")
            return []
        texts = [sentence.sentence for sentence in sentences if sentence.sentence.strip()]
        if not texts:
            return []
        fields = {
            "texts[]": ", ".join(texts[:KEYWORD_SENTENCE_LIMIT]),
            "language": base,
        }
        payload = self._post_form(
            self.config.main_base_url,
            "/interds/summarize",
            fields,
            "summarize",
            retries=0,
        )
        data = _payload_data(payload)
        if not isinstance(data, Mapping):
            return []
        raw = data.get("summarizedTexts", data.get("summarized_texts"))
        if not isinstance(raw, list):
            return []
        return [item.strip() for item in raw if isinstance(item, str) and item.strip()]

    # -- ASR telemetry -------------------------------------------------
    def report_asr_log(
        self,
        request_ids: list[str],
        sentences: list[Sentence],
        language: str,
        duration_ms: int,
        source: str = "REALTIME",
    ) -> None:
        if not self.config.send_asr_log:
            return
        if isinstance(source, str):
            log_type = "LONG_AUDIO" if source.strip().upper() == "LONG_AUDIO" else "REALTIME"
        else:
            log_type = "LONG_AUDIO" if int(source or 0) == 1 else "REALTIME"
        asr_result = [
            {"sentence": sentence.sentence}
            for sentence in sentences
            if sentence.sentence.strip()
        ][:ASR_LOG_SENTENCE_LIMIT]
        fields = {
            "requestId": ",".join(request_ids),
            "asrResult": json.dumps(asr_result, ensure_ascii=False),
            "type": log_type,
            "language": _base_language(language),
            "deviceLanguage": "en",
            "devicePlatform": "Desktop",
            "appLanguage": "en",
            "localCode": "UNDEF",
            "isVip": "false",
            "userType": "NOT_VIP",
            "duration": str(int(duration_ms)),
        }
        try:
            self._post_form(
                self.config.main_base_url,
                "/interasr/api/log",
                fields,
                "interasr_api_log",
                retries=0,
            )
        except ApiError as exc:
            # Telemetry must never break the recording/summary flow.
            self._log("warning", f"ASR log failed: {exc}")

    # -- helpers -------------------------------------------------------
    @staticmethod
    def _raise_if_cancelled(should_cancel: CancelCallback | None) -> None:
        if should_cancel is not None and should_cancel():
            raise CancelledError("operation cancelled")

    def _sleep(self) -> None:
        delay = self.poll_interval
        if delay > 0:
            time.sleep(delay)
