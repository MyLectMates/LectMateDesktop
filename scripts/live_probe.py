"""Live validation probe for every LectMate endpoint we depend on.

Run once:

    .venv/Scripts/python.exe scripts/live_probe.py

The script is intentionally self-contained (signer constants included) so it
does not import unfinished application modules.  Every request has a timeout;
temporary audio is removed on exit.  Signs, salts and imeis are redacted from
the printed JSON summary.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import math
import os
import struct
import subprocess
import sys
import tempfile
import time
import uuid
import wave
from pathlib import Path

import numpy as np
import requests

try:  # once lectmate.signer lands, prefer it when it exposes the same API
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from lectmate.signer import sign_translate as _st  # type: ignore
    from lectmate.signer import sign_zhiyun as _sz  # type: ignore

    def sign_zhiyun(ts_sec: int, salt: str, app_key: str | None = None) -> str:
        return _sz(ts_sec, salt, APP_KEY if app_key is None else app_key)

    def sign_translate(ts_ms: int, salt: str, key_id: int | None = None) -> str:
        return _st(ts_ms, salt, KEY_ID if key_id is None else key_id)
except Exception:  # pragma: no cover - fallback is the verified construction
    def sign_zhiyun(ts_sec: int, salt: str, app_key: str | None = None) -> str:
        raw = f"{APP_KEY if app_key is None else app_key}{salt}{ts_sec}{K0}".encode()
        return hashlib.sha256(raw).hexdigest()

    def sign_translate(ts_ms: int, salt: str, key_id: int | None = None) -> str:
        raw = f"{ts_ms}{KEY_ID if key_id is None else key_id}{salt}{K1}".encode()
        return hashlib.sha256(raw).hexdigest()


APP_KEY = "79b70890a9425aa9"
KEY_ID = 19
K0 = "gtDRTBHtvx3DqE3pHbO4XsvSXZ1gGwBp"
K1 = "poAC1diNwwh3CPjR"
VERSION = "2.4.2"
KEYFROM = f"classtranslate.{VERSION}.android"
PRODUCT = "classtranslate"
MODEL = "Desktop"
IMEI = str(uuid.uuid4())

WEB = "https://web.itranscribe.co"
AUDIO = "https://openapi-sg.youdao.com"
TIME_URL = "https://interflow.youdao.com/api/time/now"
ASR_WS = "wss://openapi-sg.youdao.com/stream_asropenapi"
TRANSLATE_WS = "wss://inter.youdao.com/interds/ws/translate"

HTTP_TIMEOUT = (5, 60)
SUMMARY_TIMEOUT_S = 150
PROGRESS_TIMEOUT_S = 90

RESULTS: dict[str, dict] = {}
SECRET_KEYS = {"sign", "salt", "imei", "file", "appKey", "texts[]", "asrResult", "text"}


def redact(value):
    if isinstance(value, dict):
        return {
            k: ("<redacted>" if k in SECRET_KEYS and v not in (None, "") else redact(v))
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [redact(v) for v in value]
    return value


def excerpt(payload, limit: int = 700) -> str:
    if isinstance(payload, (dict, list)):
        text = json.dumps(payload, ensure_ascii=False)
    else:
        text = str(payload)
    return text if len(text) <= limit else text[:limit] + "…"


def body_data(body):
    """`data` alias `result` (08 §3); observed prepare uses result/errorCode."""
    if isinstance(body, dict):
        if body.get("data") is not None:
            return body.get("data")
        return body.get("result")
    return None


def body_success(body) -> bool:
    if not isinstance(body, dict):
        return False
    for key in ("status", "code", "errorCode"):
        if key in body and str(body.get(key)) == "0":
            return True
    return False


def response_code(body):
    if not isinstance(body, dict):
        return None
    for key in ("status", "code", "errorCode"):
        if key in body:
            return body.get(key)
    return None


def request_json(
    label: str,
    method: str,
    url: str,
    *,
    headers: dict | None = None,
    params: dict | None = None,
    data=None,
    files=None,
    timeout=HTTP_TIMEOUT,
) -> dict:
    started = time.monotonic()
    record: dict = {
        "method": method,
        "url": url.split("?")[0],
        "request_fields": sorted(
            {k for k, _ in data} if isinstance(data, list) else (data or {}).keys()
        ),
        "params": sorted((params or {}).keys()),
    }
    try:
        resp = requests.request(
            method,
            url,
            headers=headers,
            params=params,
            data=data,
            files=files,
            timeout=timeout,
            allow_redirects=False,
        )
        record["http_status"] = resp.status_code
        record["elapsed_ms"] = round((time.monotonic() - started) * 1000)
        try:
            body = resp.json()
            record["json"] = redact(body)
            record["body_excerpt"] = excerpt(body)
        except ValueError:
            record["body_excerpt"] = excerpt(resp.text)
    except Exception as exc:  # noqa: BLE001 - probe records failures verbatim
        record["elapsed_ms"] = round((time.monotonic() - started) * 1000)
        record["error"] = f"{type(exc).__name__}: {exc}"
    RESULTS[label] = record
    print(f"[{label}] {record.get('http_status', 'ERR')} {record.get('elapsed_ms')}ms "
          f"{record.get('body_excerpt', record.get('error', ''))[:220]}")
    return record


def injected_parts(model: str = MODEL) -> list[tuple[str, str]]:
    return [
        ("keyfrom", KEYFROM),
        ("product", PRODUCT),
        ("model", model),
        ("imei", IMEI),
    ]


def form(fields: list[tuple[str, str]], model: str = MODEL) -> list[tuple[str, str]]:
    return fields + injected_parts(model)


def encode_multipart(fields: list[tuple[str, str]]):
    """Return (data, files) so requests emits multipart/form-data with text parts."""
    files = [(name, (None, value)) for name, value in fields]
    return None, files


def sync_time() -> dict:
    rec = request_json("time_now", "GET", TIME_URL, headers={"api": "time-now"})
    offset = 0
    server_ms = None
    body = rec.get("json") or {}
    data = body.get("data") if isinstance(body, dict) else None
    if isinstance(data, dict) and isinstance(data.get("timestamp"), (int, float)):
        server_ms = int(data["timestamp"])
        offset = server_ms - int(time.time() * 1000)
    RESULTS["time_now"]["offset_ms"] = offset
    RESULTS["time_now"]["server_ms"] = server_ms
    return {"offset": offset, "server_ms": server_ms}


def now_ms(offset: int) -> int:
    return int(time.time() * 1000) + offset


def now_s(offset: int) -> int:
    return now_ms(offset) // 1000


# --------------------------------------------------------------------------- audio
def _sapi_speech(path: Path, phrase: str) -> bool:
    if os.name != "nt":
        return False
    ps = (
        "Add-Type -AssemblyName System.Speech; "
        "$s=New-Object System.Speech.Synthesis.SpeechSynthesizer; "
        f"$s.SetOutputToWaveFile('{path.as_posix()}'); $s.Rate=3; "
        f"$s.Speak('{phrase}'); $s.Dispose()"
    )
    try:
        subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps],
            check=True,
            timeout=30,
            capture_output=True,
        )
        return path.exists() and path.stat().st_size > 44
    except Exception:  # noqa: BLE001
        return False


def make_wav(path: Path, seconds: float = 2.0) -> dict:
    """Generate a 16 kHz mono PCM16 WAV; prefer a short real utterance."""
    rate = 16000
    frames = int(rate * seconds)
    tts = path.with_suffix(".tts.wav")
    info = {"source": "silence", "tts": False}
    pcm = np.zeros(frames, dtype=np.int16)
    if _sapi_speech(tts, "Linear algebra is important."):
        try:
            with wave.open(str(tts), "rb") as w:
                src_rate = w.getframerate()
                src = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
                if w.getnchannels() == 2:
                    src = src.reshape(-1, 2).mean(axis=1).astype(np.int16)
            if src_rate != rate and len(src) > 1:
                x_old = np.linspace(0.0, 1.0, len(src), endpoint=False)
                x_new = np.linspace(0.0, 1.0, max(1, int(len(src) * rate / src_rate)), endpoint=False)
                src = np.interp(x_new, x_old, src).astype(np.int16)
            if len(src) > frames:
                src = src[:frames]
            pcm[: len(src)] = src
            info = {"source": "windows_sapi_speech", "tts": True, "tts_params": "22050Hz->16kHz, 2.0s cut/pad"}
        except Exception:  # noqa: BLE001
            pcm = np.zeros(frames, dtype=np.int16)
        finally:
            tts.unlink(missing_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm.tobytes())
    info.update({"path": path.name, "bytes": path.stat().st_size, "seconds": seconds, "rate": rate})
    return info


def wav_header(riff_size: int = 0x7FFFFFF7, data_size: int = 0x7FFFFFD3) -> bytes:
    return struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF", riff_size, b"WAVE",
        b"fmt ", 16, 1, 1, 16000, 32000, 2, 16,
        b"data", data_size,
    )


# --------------------------------------------------------------------------- upload pipeline
def prepare(offset: int, path: Path, *, label: str, model: str = MODEL,
            lang_type: str = "en-PURE") -> tuple[str | None, dict]:
    file_size = path.stat().st_size
    salt = str(uuid.uuid4())
    curtime = now_s(offset)
    fields = [
        ("salt", salt),
        ("type", "1"),
        ("appKey", APP_KEY),
        ("sliceNum", str(max(1, math.ceil(file_size / 10485760)))),
        ("name", path.stem),
        ("fileSize", str(file_size)),
        ("curtime", str(curtime)),
        ("langType", lang_type),
        ("sign", sign_zhiyun(curtime, salt, app_key=APP_KEY)),
        ("signType", "v4"),
        ("format", path.suffix.lstrip(".") or "wav"),
    ]
    rec = request_json(
        label, "POST", f"{AUDIO}/api/audio/prepare",
        headers={"api": "prepare"},
        data=form(fields, model=model),
    )
    body = rec.get("json") or {}
    data = body_data(body)
    rec["response_code"] = response_code(body)
    return (data if isinstance(data, str) else None), rec


def upload(offset: int, request_id: str, path: Path, slice_num: int = 1) -> dict:
    salt = str(uuid.uuid4())
    curtime = now_s(offset) + 240
    fields = [
        ("q", request_id),
        ("appKey", APP_KEY),
        ("salt", salt),
        ("curtime", str(curtime)),
        ("sign", sign_zhiyun(curtime, salt, app_key=APP_KEY)),
        ("signType", "v4"),
        ("sliceId", "1"),
        ("sliceNum", str(slice_num)),
        ("type", "1"),
    ]
    with open(path, "rb") as fh:
        files = injected_parts() + [
            ("file", (path.name, fh.read(), "audio/wav")),
        ]
        rec = request_json(
            "upload", "POST", f"{AUDIO}/api/audio/upload",
            headers={"api": "upload"}, data=fields, files=files,
        )
    return rec


def signed_form(offset: int, request_id: str) -> list[tuple[str, str]]:
    salt = str(uuid.uuid4())
    curtime = now_s(offset)
    return [
        ("q", request_id),
        ("appKey", APP_KEY),
        ("salt", salt),
        ("curtime", str(curtime)),
        ("sign", sign_zhiyun(curtime, salt, app_key=APP_KEY)),
        ("signType", "v4"),
    ]


def audio_post(label: str, path_suffix: str, offset: int, request_id: str) -> dict:
    return request_json(
        label, "POST", f"{AUDIO}{path_suffix}",
        headers={"api": label},
        data=form(signed_form(offset, request_id)),
    )


def progress_status(body) -> tuple[object, str, list]:
    """Return (status value, python type, raw data list) from a progress body."""
    data = body_data(body)
    if not isinstance(data, list) or not data or not isinstance(data[0], dict):
        return None, "missing", data if isinstance(data, list) else []
    return data[0].get("status"), type(data[0].get("status")).__name__, data


def run_file_pipeline(offset: int, wav_path: Path) -> None:
    request_id, prep = prepare(offset, wav_path, label="prepare")
    if not request_id:
        RESULTS["prepare"]["interpretation"] = "no requestId; pipeline aborted"
        return

    upload(offset, request_id, wav_path)
    up_body = (RESULTS["upload"].get("json") or {})
    if not body_success(up_body):
        RESULTS["merge"] = {"skipped": "upload did not return code 0"}
        return

    audio_post("merge", "/api/audio/merge", offset, request_id)
    merge_body = RESULTS["merge"].get("json") or {}
    if not body_success(merge_body):
        RESULTS["get_progress"] = {"skipped": "merge did not return code 0"}
        return

    time.sleep(5)  # docs: client waits >= 15 s; 5 s still lets tiny files finish
    seen: list[dict] = []
    terminal = False
    started = time.monotonic()
    while time.monotonic() - started < PROGRESS_TIMEOUT_S:
        rec = request_json(
            "get_progress", "POST", f"{AUDIO}/api/audio/get_progress",
            headers={"api": "get_progress"},
            data=form(signed_form(offset, request_id)),
        )
        body = rec.get("json") or {}
        value, kind, items = progress_status(body)
        sentence = items[0].get("sentence") if items and isinstance(items[0], dict) else None
        seen.append({"t_ms": rec.get("elapsed_ms"), "status": value, "type": kind,
                     "sentence": sentence, "data_len": len(items)})
        if value in (6, 12):
            terminal = True
            break
        if sentence:
            terminal = True
            break
        time.sleep(4)
    RESULTS["get_progress"]["transitions"] = seen
    RESULTS["get_progress"]["terminal_or_timeout"] = (
        "terminal" if terminal else f"timeout after {PROGRESS_TIMEOUT_S}s"
    )

    result = audio_post("get_result", "/api/audio/get_result", offset, request_id)
    body = result.get("json") or {}
    data = body_data(body)
    if isinstance(data, list):
        RESULTS["get_result"]["count"] = len(data)
        RESULTS["get_result"]["first_item_keys"] = sorted(data[0].keys()) if data else []
        RESULTS["get_result"]["sentences"] = [s.get("sentence") for s in data if isinstance(s, dict)]
    RESULTS["file_request_id"] = "<redacted>"


# --------------------------------------------------------------------------- ASR websocket
async def run_asr_ws(offset: int) -> dict:
    import websockets

    salt = str(uuid.uuid4())
    curtime = now_s(offset)
    query = (
        f"?appKey={APP_KEY}&salt={salt}&curtime={curtime}"
        f"&sign={sign_zhiyun(curtime, salt, app_key=APP_KEY)}&signType=v4"
        "&langType=en-class&version=v1&channel=1&format=wav&rate=16000"
    )
    record: dict = {"url": ASR_WS + query, "frames": [], "sent": []}
    started_at = time.monotonic()
    try:
        async with websockets.connect(
            ASR_WS + query,
            open_timeout=15,
            close_timeout=5,
            ping_interval=None,
            max_size=4 * 1024 * 1024,
        ) as ws:
            record["connected_ms"] = round((time.monotonic() - started_at) * 1000)
            chunks = [
                wav_header(),
                b"\x00" * 6400,
                b"\x00" * 6400,
                b"\x00" * 6400,
            ]
            for idx, chunk in enumerate(chunks):
                await ws.send(chunk)
                record["sent"].append({
                    "index": idx,
                    "kind": "binary",
                    "bytes": len(chunk),
                    "t_ms": round((time.monotonic() - started_at) * 1000),
                })
                await asyncio.sleep(0.2)
            await ws.send(json.dumps({"end": "true"}))
            record["sent"].append({
                "index": len(chunks), "kind": "text",
                "bytes": len(json.dumps({"end": "true"})),
                "t_ms": round((time.monotonic() - started_at) * 1000),
            })

            deadline = time.monotonic() + 12
            while time.monotonic() < deadline:
                try:
                    raw = await asyncio.wait_for(ws.recv(), timeout=max(0.1, deadline - time.monotonic()))
                except asyncio.TimeoutError:
                    break
                except websockets.ConnectionClosed as exc:
                    record["closed"] = {"code": exc.code, "reason": exc.reason}
                    break
                t_ms = round((time.monotonic() - started_at) * 1000)
                if isinstance(raw, bytes):
                    record["frames"].append({"t_ms": t_ms, "binary_bytes": len(raw)})
                    continue
                try:
                    frame = json.loads(raw)
                except ValueError:
                    frame = {"raw": raw[:300]}
                record["frames"].append({"t_ms": t_ms, "json": frame})
                if frame.get("action") in ("error", "started"):
                    # keep reading briefly; end/error may be followed by close
                    continue
    except Exception as exc:  # noqa: BLE001
        record["error"] = f"{type(exc).__name__}: {exc}"
    record["elapsed_ms"] = round((time.monotonic() - started_at) * 1000)
    RESULTS["asr_ws"] = {k: v for k, v in record.items() if k != "url"}
    RESULTS["asr_ws"]["url"] = ASR_WS
    started_ids = [
        f.get("json", {}).get("requestId") for f in record["frames"]
        if f.get("json", {}).get("action") == "started"
    ]
    RESULTS["asr_request_id"] = started_ids[0] if started_ids else None
    return record


# --------------------------------------------------------------------------- translation websocket
async def run_translate_ws(offset: int) -> dict:
    import websockets

    record: dict = {"url": TRANSLATE_WS, "frames": [], "sent": []}
    started_at = time.monotonic()
    try:
        async with websockets.connect(
            TRANSLATE_WS, open_timeout=15, close_timeout=5,
            ping_interval=10, max_size=4 * 1024 * 1024,
        ) as ws:
            record["connected_ms"] = round((time.monotonic() - started_at) * 1000)
            established = None
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                raw = await asyncio.wait_for(ws.recv(), timeout=max(0.1, deadline - time.monotonic()))
                frame = json.loads(raw)
                record["frames"].append({
                    "t_ms": round((time.monotonic() - started_at) * 1000), "json": frame,
                })
                if frame.get("messageAction") == "CONN_ESTABLISHED":
                    established = frame
                    break
            if not established:
                record["error"] = "no CONN_ESTABLISHED frame"
                RESULTS["translate_ws"] = record
                return record

            salt = (established.get("data") or {}).get("salt", "")
            ts_ms = now_ms(offset)
            auth = {
                "data": {
                    "keyId": KEY_ID,
                    "salt": salt,
                    "sign": sign_translate(ts_ms, salt),
                    "timestamp": ts_ms,
                },
                "action": "AUTH",
                "sequenceId": "0",
            }
            await ws.send(json.dumps(auth, ensure_ascii=False))
            record["sent"].append({
                "t_ms": round((time.monotonic() - started_at) * 1000),
                "action": "AUTH",
                "salt_source": "CONN_ESTABLISHED.data.salt",
                "timestamp_ms": ts_ms,
            })

            # Some servers answer AUTH with an ack; read any arriving frame briefly.
            auth_ack = None
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                try:
                    raw = await asyncio.wait_for(ws.recv(), timeout=max(0.1, deadline - time.monotonic()))
                except asyncio.TimeoutError:
                    break
                frame = json.loads(raw)
                record["frames"].append({
                    "t_ms": round((time.monotonic() - started_at) * 1000),
                    "json": frame, "after": "AUTH",
                })
                auth_ack = frame
                break
            record["auth_ack"] = auth_ack

            translate = {
                "data": {"q": "去上海。", "from": "zh-CN", "to": "en"},
                "action": "TRANSLATE",
                "sequenceId": "12",
            }
            await ws.send(json.dumps(translate, ensure_ascii=False))
            record["sent"].append({
                "t_ms": round((time.monotonic() - started_at) * 1000),
                "action": "TRANSLATE", "q": "去上海。", "from": "zh-CN", "to": "en",
                "sequenceId": "12",
            })

            deadline = time.monotonic() + 8
            while time.monotonic() < deadline:
                try:
                    raw = await asyncio.wait_for(ws.recv(), timeout=max(0.1, deadline - time.monotonic()))
                except asyncio.TimeoutError:
                    break
                frame = json.loads(raw)
                record["frames"].append({
                    "t_ms": round((time.monotonic() - started_at) * 1000),
                    "json": frame, "after": "TRANSLATE",
                })
                if frame.get("messageAction") == "TRANSLATE":
                    break
    except Exception as exc:  # noqa: BLE001
        record["error"] = f"{type(exc).__name__}: {exc}"
    record["elapsed_ms"] = round((time.monotonic() - started_at) * 1000)
    RESULTS["translate_ws"] = record
    return record


# --------------------------------------------------------------------------- summarize
def summarize_process(sentences: list[str]) -> tuple[str | None, list[dict]]:
    payload = {
        "result": [
            {
                "sentence": s,
                "word_timestamps": [idx * 2000],
                "word_timestamps_eds": [idx * 2000 + 1800],
            }
            for idx, s in enumerate(sentences)
        ]
    }
    fields = [
        ("imei", IMEI),
        ("keyfrom", KEYFROM),
        ("text", json.dumps(payload, ensure_ascii=False)),
        ("targetLanguage", "en"),
        ("summarizeContent", "SENTENCE"),
        ("retry", "true"),
    ]
    # Single imei/keyfrom: duplicate parts make the server's userId `id,id`,
    # which then rejects status queries with 403 (observed 2026-11-30).
    data, files = encode_multipart(fields + [("product", PRODUCT), ("model", MODEL)])
    rec = request_json(
        "summarize_process", "POST", f"{WEB}/intertranscribe/api/summarize/process",
        headers={"api": "summarize"}, data=data, files=files, timeout=(5, 90),
    )
    body = rec.get("json") or {}
    data_obj = body_data(body)
    process_id = data_obj.get("processId") if isinstance(data_obj, dict) else None
    transitions = []
    if isinstance(data_obj, dict):
        transitions.append({"t_s": 0.0, "processStatus": data_obj.get("processStatus"),
                            "has_dest_map": data_obj.get("summarizeDestMap") is not None})
    rec["process_id"] = process_id
    rec["initial_process_status"] = data_obj.get("processStatus") if isinstance(data_obj, dict) else None
    rec["initial_has_dest_map"] = bool(isinstance(data_obj, dict) and data_obj.get("summarizeDestMap"))
    return process_id, transitions


def summarize_status(process_id: str, detail: bool = True) -> dict:
    params = {"detail": "true" if detail else "false", "imei": IMEI}
    return request_json(
        "summarize_status", "GET",
        f"{WEB}/intertranscribe/api/summarize/status/{process_id}",
        headers={"api": "summarize-status"}, params=params,
    )


def run_summary(process_id: str, transitions: list[dict], poll_limit: int = 45) -> None:
    started = time.monotonic()
    final_body = None
    calls = 0
    body = None
    while time.monotonic() - started < SUMMARY_TIMEOUT_S:
        rec = summarize_status(process_id)
        calls += 1
        body = rec.get("json") or {}
        data = body_data(body)
        status = data.get("processStatus") if isinstance(data, dict) else None
        transitions.append({
            "t_s": round(time.monotonic() - started, 1),
            "processStatus": status,
            "has_dest_map": bool(isinstance(data, dict) and data.get("summarizeDestMap")),
        })
        if status in ("SUCCESS", "FAILURE", "TIMEOUT"):
            final_body = body
            break
        if calls >= poll_limit:
            # bounded probe: stop regardless after poll_limit status calls
            final_body = body
            break
        time.sleep(3)
    RESULTS["summarize_status"]["transitions"] = transitions
    RESULTS["summarize_status"]["calls"] = calls
    RESULTS["summarize_status"]["stopped_after"] = (
        "terminal" if isinstance(body_data(final_body), dict)
        and body_data(final_body).get("processStatus") in ("SUCCESS", "FAILURE", "TIMEOUT")
        else "poll_limit"
    )
    data = body_data(final_body)
    if not isinstance(data, dict):
        RESULTS["summarize_status"]["parsed"] = None
        return
    dest = (data.get("summarizeDestMap") or {}).get("default") or {}
    raw_text = dest.get("summarizedText")
    parsed = None
    if isinstance(raw_text, str):
        try:
            parsed = json.loads(raw_text)
        except ValueError:
            parsed = {"_unparsed": raw_text[:300]}
    RESULTS["summarize_status"]["summarized_text_is_string"] = isinstance(raw_text, str)
    RESULTS["summarize_status"]["parsed_summary_keys"] = sorted(parsed.keys()) if isinstance(parsed, dict) else None
    RESULTS["summarize_status"]["key_points_shape"] = (
        [sorted(kp.keys()) for kp in parsed.get("keyPoints", []) if isinstance(kp, dict)]
        if isinstance(parsed, dict) else None
    )
    RESULTS["summarize_status"]["parsed_summary"] = parsed


# --------------------------------------------------------------------------- keywords / log
KEYWORD_EN_SENTENCES = [
    "Linear algebra studies vector spaces and matrices.",
    "Matrix multiplication requires matching inner dimensions.",
    "Invertible matrices have nonzero determinants.",
]


def keywords_request(label: str, language: str, include_keyfrom: bool) -> dict:
    fields = [
        ("texts[]", ", ".join(KEYWORD_EN_SENTENCES)),
        ("language", language),
        ("product", PRODUCT),
        ("model", MODEL),
        ("imei", IMEI),
    ]
    if include_keyfrom:
        fields.insert(2, ("keyfrom", KEYFROM))
    rec = request_json(
        label, "POST", f"{WEB}/interds/summarize",
        headers={"api": "summarize"}, data=fields,
    )
    body = rec.get("json") or {}
    data = body_data(body)
    rec["data_keys"] = sorted(data.keys()) if isinstance(data, dict) else None
    rec["summarizedTexts"] = data.get("summarizedTexts") if isinstance(data, dict) else None
    rec["summarizedTexts_is_list"] = isinstance(rec["summarizedTexts"], list)
    return rec


def asr_log(request_id: str, sentences: list[str]) -> dict:
    payload = json.dumps([{"sentence": s} for s in sentences], ensure_ascii=False)
    fields = [
        ("requestId", request_id),
        ("asrResult", payload),
        ("type", "REALTIME"),
        ("language", "en"),
        ("deviceLanguage", "en"),
        ("devicePlatform", "Desktop"),
        ("appLanguage", "en"),
        ("localCode", "UNDEF"),
        ("isVip", "false"),
        ("userType", "NOT_VIP"),
        ("duration", "1200"),
    ]
    rec = request_json(
        "asr_log", "POST", f"{WEB}/interasr/api/log",
        headers={"api": "interasr_api_log"}, data=form(fields),
    )
    return rec


# --------------------------------------------------------------------------- main
def main() -> int:
    temp_dir = Path(tempfile.mkdtemp(prefix="lectmate_probe_"))
    wav_path = temp_dir / "probe_2s.wav"
    tiny_path = temp_dir / "tiny_44.wav"
    try:
        RESULTS["meta"] = {
            "date": "2026-11-30",
            "python": sys.version.split()[0],
            "workdir": str(Path.cwd()),
            "redaction": "sign/salt/imei/text/file/appKey masked in printed summary",
        }
        sync = sync_time()
        offset = sync["offset"]
        RESULTS["meta"]["time_offset_ms"] = offset

        RESULTS["audio"] = make_wav(wav_path)
        tiny_path.write_bytes(wav_header(36, 0))

        run_file_pipeline(offset, wav_path)

        asr_record = asyncio.run(run_asr_ws(offset))
        translate_record = asyncio.run(run_translate_ws(offset))

        # 2-3 real sentences for the summary: prefer file ASR, else fixed text.
        result_sentences = RESULTS.get("get_result", {}).get("sentences") or []
        summary_sentences = [s for s in result_sentences if isinstance(s, str) and s.strip()][:3]
        if len(summary_sentences) < 2:
            summary_sentences = KEYWORD_EN_SENTENCES
        RESULTS["summary_input_sentences"] = summary_sentences
        process_id, transitions = summarize_process(summary_sentences)
        if process_id:
            RESULTS["summarize_status"] = {}
            run_summary(process_id, transitions)
        else:
            RESULTS["summarize_status"] = {"skipped": "no processId"}

        keywords_request("keywords_en", "en", True)
        keywords_request("keywords_zh", "zh", True)
        keywords_request("keywords_missing_keyfrom", "en", False)

        request_id = RESULTS.get("asr_request_id") or str(uuid.uuid4())
        log_sentences = (result_sentences or KEYWORD_EN_SENTENCES)[:2]
        if len(log_sentences) < 2:
            log_sentences = KEYWORD_EN_SENTENCES[:2]
        asr_log(request_id, log_sentences)
        RESULTS["asr_log"]["request_id_source"] = (
            "ASR started frame" if RESULTS.get("asr_request_id") else "generated fallback"
        )

        # max 2 extra prepare calls: tiny file vs normal, model empty vs Desktop
        prepare(offset, tiny_path, label="prepare_tiny_44")
        prepare(offset, wav_path, label="prepare_empty_model", model="")
    finally:
        for p in (wav_path, tiny_path):
            p.unlink(missing_ok=True)
        try:
            temp_dir.rmdir()
        except OSError:
            pass

    print("\n=== LIVE PROBE SUMMARY ===")
    print(json.dumps(RESULTS, ensure_ascii=False, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
