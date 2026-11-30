"""Live ASR WebSocket client (openapi-sg.youdao.com/stream_asropenapi).

The session owns a dedicated asyncio thread and is safe to drive from the Qt
main thread: ``feed_pcm`` only appends to a deque and wakes the sender; the
network, watchdogs and reconnect budget live on the background loop.

Wire protocol (docs 04):

* one isolated 44-byte WAV header frame with streaming sizes,
* raw PCM16 little-endian frames,
* a single ``{"end": "true"}`` text frame on pause/stop or 5 s silence.
"""

from __future__ import annotations

import asyncio
import json
import socket
import ssl
import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass
from typing import Any, Callable
from urllib.parse import urlencode

from .audio import STREAM_DATA_SIZE, STREAM_RIFF_SIZE, WavWriter, wav_header
from .models import Sentence
from .translation import TRANSLATE_URL, TranslationSession

ASR_URL = "wss://openapi-sg.youdao.com/stream_asropenapi"
APP_KEY = "79b70890a9425aa9"
SIGN_TYPE = "v4"
ASR_VERSION = "v1"
CHANNEL = "1"
FORMAT = "wav"
RATE = "16000"
END_FRAME = '{"end": "true"}'

NORMAL = "NORMAL"
CONNECTED = "CONNECTED"
NO_NETWORK = "NO_NETWORK"
INVALID_TIME = "INVALID_TIME"
OTHER_ERROR = "OTHER_ERROR"
ZHIYUN_ERROR = "ZHIYUN_ERROR"
SSL_ERROR = "SSL_ERROR"

SILENCE_TIMEOUT = 5.0
NO_RESULT_TIMEOUT = 100.05
WATCHDOG_TICK = 0.25
RETRY_BUDGET = 2

_EXACT_S_LANGS = {
    "tr": "s-tr",
    "sv": "s-sv",
    "ru": "s-ru",
    "pl": "s-pl",
    "nl": "s-nl",
    "it": "s-it",
    "id": "s-id",
    "fi": "s-fi",
    "ca": "s-ca",
}


@dataclass
class AsrConfig:
    lang: str = "en"
    translate_to: str | None = None
    audio_language: str = "en"
    chunk_ms: int = 100
    translate_ws_url: str = TRANSLATE_URL


def map_lang_type(language: str | None) -> str:
    """Normalise the capture language for the ``langType`` query parameter."""

    language = (language or "en").strip()
    if language.startswith("zh-CHS") or language.startswith("zh-HK"):
        return "zh-PURE8"
    if language.startswith("ar-"):
        return "ar"
    if language == "en" or language.startswith("en-"):
        return "en-class"
    if language.startswith("es-"):
        return "es"
    if language.startswith("fr-"):
        return "fr"
    if language.startswith("pt-"):
        return "pt"
    if language.startswith("fa"):
        return "fa-IR"
    if language in _EXACT_S_LANGS:
        return _EXACT_S_LANGS[language]
    return language


def _default_zhiyun_signer(seconds: int, salt: str, app_key: str) -> str:
    from .signer import sign_zhiyun

    return sign_zhiyun(seconds, salt, app_key=app_key)


class _SystemTimeSource:
    """Fallback used only when ``lectmate.api.TimeSync`` is unavailable."""

    def now_ms(self) -> int:
        return int(time.time() * 1000)

    def now_s(self) -> int:
        return int(time.time())

    def sync(self) -> int:
        return 0


class LiveAsrSession:
    def __init__(
        self,
        config: AsrConfig,
        on_state: Callable[[str], None] | None = None,
        on_started: Callable[[str], None] | None = None,
        on_sentence: Callable[[Sentence], None] | None = None,
        on_translation: Callable[[int, str], None] | None = None,
        on_error: Callable[[str], None] | None = None,
        *,
        base_url: str = ASR_URL,
        connector: Callable[[str], Any] | None = None,
        signer: Callable[..., str] | None = None,
        time_source: Any | None = None,
        sleep: Callable[[float], Any] | None = None,
        clock: Callable[[], float] | None = None,
        silence_timeout: float = SILENCE_TIMEOUT,
        no_result_timeout: float = NO_RESULT_TIMEOUT,
        watchdog_tick: float = WATCHDOG_TICK,
        retry_budget: int = RETRY_BUDGET,
        end_grace: float = 1.2,
    ) -> None:
        self.config = config
        self.on_state = on_state
        self.on_started = on_started
        self.on_sentence = on_sentence
        self.on_translation = on_translation
        self.on_error = on_error
        self._base_url = base_url
        self._connector = connector
        self._signer = signer or _default_zhiyun_signer
        self._sleep = sleep or asyncio.sleep
        self._clock = clock or time.monotonic
        self._silence_timeout = silence_timeout
        self._no_result_timeout = no_result_timeout
        self._watchdog_tick = watchdog_tick
        self._retry_budget = int(retry_budget)
        self._end_grace = max(0.0, float(end_grace))

        if time_source is None:
            try:
                from .api import TimeSync

                time_source = TimeSync()
            except Exception:
                time_source = _SystemTimeSource()
        self._time_source = time_source

        self._lock = threading.RLock()
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._running = False
        self._stop_requested = threading.Event()

        self._state = NORMAL
        self._request_ids: list[str] = []
        self._sentences: list[Sentence] = []
        self._final_sentences: list[Sentence] = []
        self._offset_ms = 0
        self._conn_seq = 0
        self._retries_left = self._retry_budget

        self._pcm: deque[bytes] = deque()
        self._wav_writer: WavWriter | None = None
        self._translation: TranslationSession | None = None

        self._elapsed_anchor: float | None = None
        self._elapsed_accum_ms = 0.0
        self._elapsed_running = False

        self._paused = False
        self._ended = False
        self._started = False
        self._forced_outcome: str | None = None
        self._current_ws: Any = None

        self._send_ready: asyncio.Event | None = None
        self._stop_async: asyncio.Event | None = None
        self._pause_async: asyncio.Event | None = None
        self._resume_async: asyncio.Event | None = None
        self._current_closed: asyncio.Event | None = None
        self._send_gate: asyncio.Lock | None = None

    # ------------------------------------------------------------------
    # public properties
    # ------------------------------------------------------------------

    @property
    def request_ids(self) -> list[str]:
        with self._lock:
            return list(self._request_ids)

    @property
    def sentences(self) -> list[Sentence]:
        with self._lock:
            return list(self._sentences)

    @property
    def final_sentences(self) -> list[Sentence]:
        with self._lock:
            return list(self._final_sentences)

    @property
    def state(self) -> str:
        with self._lock:
            return self._state

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._running

    @property
    def elapsed_ms(self) -> int:
        with self._lock:
            ms = self._elapsed_accum_ms
            if self._elapsed_running and self._elapsed_anchor is not None:
                ms += max(0.0, (self._clock() - self._elapsed_anchor) * 1000.0)
            return max(0, int(ms))

    # ------------------------------------------------------------------
    # lifecycle (callable from any thread)
    # ------------------------------------------------------------------

    def start(self, wav_path: str | None = None) -> None:
        with self._lock:
            if self._running:
                return
            self._running = True
            self._stop_requested.clear()
            self._paused = False
            self._ended = False
            self._started = False
            self._forced_outcome = None
            self._state = NORMAL
            self._request_ids.clear()
            self._sentences.clear()
            self._final_sentences.clear()
            self._offset_ms = 0
            self._conn_seq = 0
            self._retries_left = self._retry_budget
            self._pcm.clear()
            self._elapsed_accum_ms = 0.0
            self._elapsed_anchor = self._clock()
            self._elapsed_running = True
            if wav_path:
                self._wav_writer = WavWriter(wav_path)
            self._thread = threading.Thread(
                target=self._thread_main, name="lectmate-asr", daemon=True
            )
            self._start_translation()
            self._thread.start()

    def pause(self) -> None:
        with self._lock:
            if not self._running or self._paused:
                return
            self._paused = True
            self._freeze_elapsed_locked()
            self._pcm.clear()
            loop = self._loop
        # Never block the caller (the Qt GUI thread).  The ASR loop owns the
        # socket close; translation teardown runs on its own daemon thread.
        self._stop_translation(wait=False)
        if threading.current_thread() is self._thread:
            if self._pause_async is not None:
                self._pause_async.set()
            return
        if loop is not None and not loop.is_closed():
            try:
                loop.call_soon_threadsafe(self._pause_async.set)
            except RuntimeError:
                pass

    def resume(self) -> None:
        with self._lock:
            if not self._running or not self._paused:
                return
            self._paused = False
            self._ended = False
            self._elapsed_anchor = self._clock()
            self._elapsed_running = True
            loop = self._loop
            resume_event = self._resume_async
        if loop is None or loop.is_closed() or resume_event is None:
            return
        try:
            loop.call_soon_threadsafe(resume_event.set)
        except RuntimeError:
            pass
        self._start_translation()

    def stop(self) -> None:
        with self._lock:
            if not self._running:
                return
            self._stop_requested.set()
            self._freeze_elapsed_locked()
            loop = self._loop
        if threading.current_thread() is self._thread:
            if self._stop_async is not None:
                self._stop_async.set()
            if self._resume_async is not None:
                self._resume_async.set()
            return
        if loop is not None and not loop.is_closed():
            try:
                asyncio.run_coroutine_threadsafe(
                    self._stop_connection(), loop
                ).result(timeout=5.0)
            except Exception:
                pass
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=8.0)
        self._stop_translation()
        with self._lock:
            self._running = False
            self._elapsed_running = False
            self._thread = None
            self._loop = None
            writer = self._wav_writer
            self._wav_writer = None
        if writer is not None:
            writer.close()
        self._set_state(NORMAL)

    def feed_pcm(self, data: bytes) -> None:
        """Queue one captured PCM16 frame.  Thread-safe and non-blocking."""

        if not data:
            return
        chunk = bytes(data)
        with self._lock:
            if (
                not self._running
                or self._paused
                or self._stop_requested.is_set()
                or self._ended
            ):
                return
            writer = self._wav_writer
            self._pcm.append(chunk)
            loop = self._loop
            ready = self._send_ready
        if writer is not None:
            try:
                writer.write(chunk)
            except Exception:
                pass
        if loop is not None and ready is not None and not loop.is_closed():
            try:
                loop.call_soon_threadsafe(ready.set)
            except RuntimeError:
                pass

    # ------------------------------------------------------------------
    # translation helpers
    # ------------------------------------------------------------------

    def _start_translation(self) -> None:
        translate_to = self.config.translate_to
        if not translate_to:
            return
        translation = TranslationSession(
            audio_language=self.config.audio_language or self.config.lang,
            target_language=translate_to,
            on_translate=self._on_translation_result,
            url=self.config.translate_ws_url,
        )
        with self._lock:
            old = self._translation
            self._translation = translation
        if old is not None:
            old.stop()
        translation.start()

    def _stop_translation(self, *, wait: bool = True) -> None:
        with self._lock:
            translation = self._translation
            self._translation = None
        if translation is None:
            return
        if wait:
            translation.stop()
            return
        threading.Thread(
            target=translation.stop,
            name="lectmate-translation-stop",
            daemon=True,
        ).start()

    def _on_translation_result(self, sequence_id: int, text: str) -> None:
        self._emit(self.on_translation, sequence_id, text)

    # ------------------------------------------------------------------
    # elapsed accounting
    # ------------------------------------------------------------------

    def _freeze_elapsed_locked(self) -> None:
        if self._elapsed_running and self._elapsed_anchor is not None:
            self._elapsed_accum_ms += max(
                0.0, (self._clock() - self._elapsed_anchor) * 1000.0
            )
            self._elapsed_anchor = None
        self._elapsed_running = False

    # ------------------------------------------------------------------
    # callbacks / state
    # ------------------------------------------------------------------

    def _emit(self, callback, *args) -> None:  # noqa: ANN001
        if callback is None:
            return
        try:
            callback(*args)
        except Exception:
            pass

    def _set_state(self, state: str, conn_id: int | None = None) -> None:
        with self._lock:
            if conn_id is not None and conn_id != self._conn_seq:
                return
            if self._state == state:
                return
            self._state = state
        self._emit(self.on_state, state)

    def _now_s(self) -> int:
        now_s = getattr(self._time_source, "now_s", None)
        if callable(now_s):
            return int(now_s())
        now_ms = getattr(self._time_source, "now_ms", None)
        if callable(now_ms):
            return int(now_ms()) // 1000
        return int(time.time())

    def _build_url(self) -> str:
        curtime = self._now_s()
        salt = str(uuid.uuid4())
        sign = self._signer(curtime, salt, APP_KEY)
        params = [
            ("appKey", APP_KEY),
            ("salt", salt),
            ("curtime", str(curtime)),
            ("sign", sign),
            ("signType", SIGN_TYPE),
            ("langType", map_lang_type(self.config.audio_language or self.config.lang)),
            ("version", ASR_VERSION),
            ("channel", CHANNEL),
            ("format", FORMAT),
            ("rate", RATE),
        ]
        separator = "&" if "?" in self._base_url else "?"
        return self._base_url + separator + urlencode(params)

    # ------------------------------------------------------------------
    # thread / asyncio plumbing
    # ------------------------------------------------------------------

    def _thread_main(self) -> None:
        loop = asyncio.new_event_loop()
        self._loop = loop
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(self._manager())
        finally:
            try:
                pending = asyncio.all_tasks(loop)
                for task in pending:
                    task.cancel()
                if pending:
                    loop.run_until_complete(
                        asyncio.gather(*pending, return_exceptions=True)
                    )
            finally:
                loop.close()
                self._loop = None
                with self._lock:
                    self._running = False
                    self._elapsed_running = False

    async def _manager(self) -> None:
        self._stop_async = asyncio.Event()
        self._pause_async = asyncio.Event()
        self._resume_async = asyncio.Event()
        self._resume_async.set()
        self._send_ready = asyncio.Event()
        try:
            while not self._stop_requested.is_set():
                if not self._resume_async.is_set():
                    resume_wait = asyncio.create_task(self._resume_async.wait())
                    stop_wait = asyncio.create_task(self._stop_async.wait())
                    try:
                        await asyncio.wait(
                            {resume_wait, stop_wait},
                            return_when=asyncio.FIRST_COMPLETED,
                        )
                    finally:
                        resume_wait.cancel()
                        stop_wait.cancel()
                        await asyncio.gather(
                            resume_wait, stop_wait, return_exceptions=True
                        )
                    if self._stop_requested.is_set():
                        break
                    if self._paused:
                        continue
                if self._stop_requested.is_set():
                    break
                outcome = await self._run_connection()
                if outcome in ("stop", "closed"):
                    break
                if outcome == "pause":
                    if self._paused and self._resume_async.is_set():
                        self._resume_async.clear()
                    continue
                if outcome in ("retry_time", "retry_zhiyun"):
                    if self._retries_left <= 0:
                        break
                    self._retries_left -= 1
                    if outcome == "retry_time":
                        await self._sync_time()
                    continue
                break
        finally:
            await self._finalize()

    async def _sync_time(self) -> None:
        sync = getattr(self._time_source, "sync", None)
        if not callable(sync):
            return
        try:
            await asyncio.to_thread(sync)
        except Exception as exc:
            self._emit(self.on_error, f"Time sync failed: {exc}")

    async def _run_connection(self) -> str:
        if self._pause_async is not None and not self._paused:
            self._pause_async.clear()
        with self._lock:
            self._conn_seq += 1
            conn_id = self._conn_seq
            self._ended = False
            self._started = False
            self._forced_outcome = None
            self._offset_ms = 0
            self._current_ws = None
            now = self._clock()
            self._last_send = now
            self._last_recognition = now
            closed = asyncio.Event()
            self._current_closed = closed
            self._send_gate = asyncio.Lock()
        if self._paused or self._stop_requested.is_set():
            closed.set()
            return "pause" if self._paused else "stop"
        url = ""
        try:
            url = self._build_url()
            if self._connector is None:
                import websockets

                connection = websockets.connect(
                    url,
                    open_timeout=30,
                    close_timeout=5,
                    ping_interval=None,
                    ping_timeout=None,
                )
            else:
                connection = self._connector(url)
            if hasattr(connection, "__aenter__"):
                async with connection as ws:
                    return await self._serve(ws, conn_id, closed)
            ws = await connection
            try:
                return await self._serve(ws, conn_id, closed)
            finally:
                await self._close_ws(ws)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            return self._handle_connect_exception(exc, conn_id)
        finally:
            closed.set()

    async def _serve(self, ws: Any, conn_id: int, closed: asyncio.Event) -> str:
        with self._lock:
            if conn_id != self._conn_seq:
                return "closed"
            self._current_ws = ws
        if self._paused or self._stop_requested.is_set():
            await self._close_ws(ws)
            return "pause" if self._paused else "stop"
        # Frame 1: the isolated 44-byte streaming WAV header.
        try:
            await ws.send(
                wav_header(riff_size=STREAM_RIFF_SIZE, data_size=STREAM_DATA_SIZE)
            )
            with self._lock:
                self._last_send = self._clock()
        except Exception as exc:
            return self._handle_connect_exception(exc, conn_id)

        sender = asyncio.create_task(self._sender_loop(ws, conn_id))
        receiver = asyncio.create_task(self._receiver_loop(ws, conn_id))
        watchdog = asyncio.create_task(self._watchdog_loop(ws, conn_id))
        pause_wait = asyncio.create_task(self._pause_async.wait())
        stop_wait = asyncio.create_task(self._stop_async.wait())
        try:
            done, _pending = await asyncio.wait(
                {receiver, pause_wait, stop_wait},
                return_when=asyncio.FIRST_COMPLETED,
            )
            if self._stop_requested.is_set() or stop_wait in done:
                await self._send_end(ws, conn_id)
                await self._drain_after_end(receiver)
                await self._close_ws(ws)
                return "stop"
            if self._paused or pause_wait in done:
                await self._send_end(ws, conn_id)
                await self._close_ws(ws)
                return "pause"
            try:
                outcome = receiver.result()
            except Exception as exc:  # pragma: no cover - classified below
                outcome = self._handle_connect_exception(exc, conn_id)
            return outcome
        finally:
            for task in (sender, receiver, watchdog, pause_wait, stop_wait):
                task.cancel()
            await asyncio.gather(
                sender, receiver, watchdog, pause_wait, stop_wait,
                return_exceptions=True,
            )
            with self._lock:
                if self._current_ws is ws:
                    self._current_ws = None
                if self._current_closed is closed:
                    self._current_closed = None
            await self._close_ws(ws)
            closed.set()

    async def _drain_after_end(self, receiver: asyncio.Task) -> None:
        """Give the server a short window to deliver the final sentence."""
        if self._end_grace <= 0 or receiver.done():
            return
        try:
            await asyncio.wait_for(asyncio.shield(receiver), timeout=self._end_grace)
        except Exception:
            # The final outcome is already stop/pause; late errors are moot.
            pass

    async def _pause_connection(self) -> None:
        if self._pause_async is not None:
            self._pause_async.set()
        with self._lock:
            closed = self._current_closed
        if closed is not None:
            try:
                await asyncio.wait_for(closed.wait(), timeout=3.0)
            except asyncio.TimeoutError:
                pass

    async def _stop_connection(self) -> None:
        if self._stop_async is not None:
            self._stop_async.set()
        if self._resume_async is not None:
            self._resume_async.set()
        with self._lock:
            closed = self._current_closed
        if closed is not None:
            try:
                await asyncio.wait_for(closed.wait(), timeout=4.0)
            except asyncio.TimeoutError:
                pass

    async def _finalize(self) -> None:
        self._stop_translation()
        with self._lock:
            writer = self._wav_writer
            self._wav_writer = None
            self._running = False
            self._elapsed_running = False
            closed = self._current_closed
        if writer is not None:
            writer.close()
        if closed is not None:
            closed.set()
        with self._lock:
            state = self._state
        if state == CONNECTED:
            self._set_state(NORMAL)

    # ------------------------------------------------------------------
    # sender / receiver / watchdog
    # ------------------------------------------------------------------

    async def _sender_loop(self, ws: Any, conn_id: int) -> None:
        ready = self._send_ready
        gate = self._send_gate
        if ready is None or gate is None:
            return
        while True:
            await ready.wait()
            ready.clear()
            while True:
                with self._lock:
                    if conn_id != self._conn_seq:
                        return
                    if self._ended:
                        self._pcm.clear()
                        return
                    if not self._pcm:
                        break
                    chunk = self._pcm.popleft()
                async with gate:
                    with self._lock:
                        if conn_id != self._conn_seq:
                            return
                        if self._ended:
                            self._pcm.clear()
                            return
                    try:
                        await ws.send(chunk)
                    except Exception:
                        # Let the receiver observe the closure and classify it.
                        await self._close_ws(ws)
                        return
                    with self._lock:
                        if conn_id == self._conn_seq:
                            self._last_send = self._clock()

    async def _receiver_loop(self, ws: Any, conn_id: int) -> str:
        while True:
            try:
                raw = await ws.recv()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                with self._lock:
                    forced = self._forced_outcome
                if forced is not None:
                    return forced
                if self._paused:
                    return "pause"
                if self._stop_requested.is_set():
                    return "stop"
                return self._handle_connection_lost(exc, conn_id)
            if isinstance(raw, (bytes, bytearray)):
                try:
                    raw = raw.decode("utf-8")
                except UnicodeDecodeError:
                    continue
            try:
                message = json.loads(raw)
            except (TypeError, ValueError):
                continue
            if not isinstance(message, dict):
                continue
            outcome = await self._handle_message(ws, conn_id, message)
            if outcome is not None:
                with self._lock:
                    if conn_id == self._conn_seq:
                        self._forced_outcome = outcome
                await self._close_ws(ws)
                return outcome

    async def _handle_message(
        self, ws: Any, conn_id: int, message: dict[str, Any]
    ) -> str | None:
        action = message.get("action")
        if action == "started":
            offset = self.elapsed_ms
            request_id = str(message.get("requestId") or "")
            with self._lock:
                if conn_id != self._conn_seq:
                    return None
                self._offset_ms = offset
                if request_id and request_id not in self._request_ids:
                    self._request_ids.append(request_id)
                self._started = True
                self._last_recognition = self._clock()
            self._set_state(CONNECTED, conn_id)
            self._emit(self.on_started, request_id)
            return None

        if action == "recognition":
            self._handle_recognition(message, conn_id)
            return None

        if action == "error":
            code = str(message.get("errorCode") or "")
            if code == "206":
                self._set_state(INVALID_TIME, conn_id)
                self._emit(
                    self.on_error,
                    "ASR server rejected the client clock (206). "
                    "Check the system time and retry.",
                )
                return "retry_time"
            self._set_state(ZHIYUN_ERROR, conn_id)
            self._emit(
                self.on_error,
                f"ASR server error {code or 'unknown'}. Reconnecting if possible.",
            )
            return "retry_zhiyun"
        return None

    def _handle_recognition(self, message: dict[str, Any], conn_id: int) -> None:
        results = message.get("result") or []
        if not results:
            return
        first = results[0] if isinstance(results[0], dict) else {}
        st = first.get("st") or {}
        if not isinstance(st, dict):
            return
        try:
            sentence_type = int(st.get("type", 0))
        except (TypeError, ValueError):
            sentence_type = 0
        try:
            bg_raw = int(st.get("bg", 0))
            ed_raw = int(st.get("ed", 0))
        except (TypeError, ValueError):
            bg_raw = ed_raw = 0
        sentence_text = str(st.get("sentence") or "").strip()

        with self._lock:
            if conn_id != self._conn_seq:
                return
            offset = self._offset_ms
            item = Sentence(
                sentence=sentence_text,
                type=sentence_type,
                bg=bg_raw + offset,
                ed=ed_raw + offset,
            )
            if self._sentences and self._sentences[-1].type == 1:
                self._sentences.pop()
            self._sentences.append(item)
            if sentence_type != 1:
                self._final_sentences.append(item)
            sequence_id = len(self._sentences) - 1
            self._last_recognition = self._clock()
            translate_to = self.config.translate_to
            translation = self._translation
        self._emit(self.on_sentence, item)
        if sentence_type == 0 and translate_to and translation is not None:
            translation.translate(sentence_text, sequence_id)

    async def _watchdog_loop(self, ws: Any, conn_id: int) -> None:
        end_sent = False
        while True:
            await self._sleep(self._watchdog_tick)
            with self._lock:
                if conn_id != self._conn_seq:
                    return
                if self._paused or self._stop_requested.is_set():
                    return
                if not self._started:
                    continue
                now = self._clock()
                silent = now - self._last_send
                no_result = now - self._last_recognition
                ended = self._ended
            if ended:
                end_sent = True
            elif not end_sent and silent >= self._silence_timeout:
                if await self._send_end(ws, conn_id):
                    end_sent = True
            if no_result >= self._no_result_timeout:
                with self._lock:
                    if conn_id != self._conn_seq:
                        return
                    self._forced_outcome = "retry_zhiyun"
                self._set_state(ZHIYUN_ERROR, conn_id)
                self._emit(
                    self.on_error,
                    "No ASR result for 100 seconds. Reconnecting if possible.",
                )
                await self._close_ws(ws)
                return

    # ------------------------------------------------------------------
    # wire helpers
    # ------------------------------------------------------------------

    async def _send_end(self, ws: Any, conn_id: int) -> bool:
        gate = self._send_gate
        if gate is None:
            return False
        async with gate:
            with self._lock:
                if conn_id != self._conn_seq or self._ended:
                    return False
                self._ended = True
            try:
                await ws.send(END_FRAME)
            except Exception:
                return False
            with self._lock:
                if conn_id == self._conn_seq:
                    self._last_send = self._clock()
            return True

    async def _close_ws(self, ws: Any) -> None:
        try:
            result = ws.close(code=1000)
            if asyncio.iscoroutine(result):
                await result
        except Exception:
            pass

    # ------------------------------------------------------------------
    # error mapping
    # ------------------------------------------------------------------

    def _handle_connect_exception(self, exc: Exception, conn_id: int) -> str:
        state = self._classify_exception(exc)
        self._set_state(state, conn_id)
        self._emit(self.on_error, self._error_text(state, exc))
        return "stop"

    def _handle_connection_lost(self, exc: Exception, conn_id: int) -> str:
        try:
            import websockets

            if isinstance(exc, websockets.ConnectionClosed):
                self._set_state(NORMAL, conn_id)
                return "closed"
        except Exception:
            pass
        state = self._classify_exception(exc)
        self._set_state(state, conn_id)
        self._emit(self.on_error, self._error_text(state, exc))
        return "stop"

    @staticmethod
    def _classify_exception(exc: Exception) -> str:
        if isinstance(exc, socket.gaierror):
            return NO_NETWORK
        if isinstance(exc, ssl.SSLError):
            return SSL_ERROR
        if isinstance(exc, (ConnectionError, OSError)):
            return SSL_ERROR
        return OTHER_ERROR

    @staticmethod
    def _error_text(state: str, exc: Exception) -> str:
        messages = {
            NO_NETWORK: "No network connection for live ASR. Check your connection.",
            SSL_ERROR: "Could not reach the ASR server. Check the network/proxy.",
            OTHER_ERROR: "Live ASR connection failed.",
        }
        prefix = messages.get(state, "Live ASR connection failed.")
        return f"{prefix} ({exc})"
