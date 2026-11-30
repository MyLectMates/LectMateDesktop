"""Optional live translation WebSocket (inter.youdao.com).

Flow (docs 04 §8):

1. Connect ``wss://inter.youdao.com/interds/ws/translate``.
2. Wait for ``CONN_ESTABLISHED`` and take the *server* ``data.salt``.
3. Send ``AUTH`` with ``keyId=19``, local millisecond timestamp and
   ``sign_translate(timestamp, salt)``.
4. Send ``TRANSLATE`` for each final sentence; the sequence id is the string
   form of the sentence index in the transcript.
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
from collections import deque
from typing import Any, Callable

TRANSLATE_URL = "wss://inter.youdao.com/interds/ws/translate"
KEY_ID = 19

_ZH_ALIASES = ("zh-CHS", "zh-HK", "zh-TWN")


def translation_language(language: str) -> str:
    """Map an app audio language to the translation WebSocket ``from`` code."""

    if not language:
        return "zh-CN"
    if language == "zh-CHS":
        return "zh-CN"
    if language == "zh-TWN":
        return "zh-TW"
    if language.startswith("zh-") or language == "zh":
        return "zh-CHS"
    if language.startswith("ar-"):
        return "ar"
    if language.startswith("en-"):
        return "en"
    if language.startswith("es-"):
        return "es"
    if language.startswith("fr-"):
        return "fr"
    if language.startswith("pt-"):
        return "pt"
    return language


def _default_signer(ts_ms: int, salt: str, key_id: int) -> str:
    from .signer import sign_translate

    return sign_translate(ts_ms, salt, key_id=key_id)


class TranslationSession:
    """Background translation stream with a thread-safe ``translate`` call."""

    def __init__(
        self,
        audio_language: str = "zh-CHS",
        target_language: str | None = "en",
        *,
        on_translate: Callable[[int, str], None] | None = None,
        on_state: Callable[[str], None] | None = None,
        on_error: Callable[[str], None] | None = None,
        url: str = TRANSLATE_URL,
        connector: Callable[[str], Any] | None = None,
        signer: Callable[..., str] | None = None,
        clock_ms: Callable[[], int] | None = None,
        connect_timeout: float = 15.0,
    ) -> None:
        self.audio_language = audio_language or "zh-CHS"
        self.target_language = target_language or "en"
        self.on_translate = on_translate
        self.on_state = on_state
        self.on_error = on_error
        self._url = url
        self._connector = connector
        self._signer = signer or _default_signer
        self._clock_ms = clock_ms or (lambda: int(time.time() * 1000))
        self._connect_timeout = connect_timeout

        self._lock = threading.RLock()
        self._items: deque[tuple[str, int]] = deque()
        self._authenticated = False
        self._state = "NORMAL"
        self._stop_requested = threading.Event()
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._send_ready: asyncio.Event | None = None
        self._stop_async: asyncio.Event | None = None
        self._ws: Any = None

    @property
    def state(self) -> str:
        with self._lock:
            return self._state

    @property
    def is_authenticated(self) -> bool:
        with self._lock:
            return self._authenticated

    def _emit(self, callback, *args) -> None:  # noqa: ANN001
        if callback is None:
            return
        try:
            callback(*args)
        except Exception:
            pass

    def _set_state(self, state: str) -> None:
        with self._lock:
            if self._state == state:
                return
            self._state = state
        self._emit(self.on_state, state)

    # -- lifecycle -----------------------------------------------------

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_requested.clear()
            self._items.clear()
            self._authenticated = False
            self._state = "NORMAL"
            self._thread = threading.Thread(
                target=self._thread_main, name="lectmate-translation", daemon=True
            )
            self._thread.start()

    def stop(self) -> None:
        self._stop_requested.set()
        loop = self._loop
        if loop is not None and not loop.is_closed():
            try:
                loop.call_soon_threadsafe(self._wake_stop)
            except RuntimeError:
                pass
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=6.0)
        with self._lock:
            self._thread = None
            self._loop = None
        self._set_state("NORMAL")

    def translate(self, text: str, sequence_id: int) -> None:
        """Queue a final sentence for translation."""

        if not text:
            return
        with self._lock:
            self._items.append((text, int(sequence_id)))
            loop = self._loop
            ready = self._send_ready
        if loop is not None and ready is not None and not loop.is_closed():
            try:
                loop.call_soon_threadsafe(ready.set)
            except RuntimeError:
                pass

    def _wake_stop(self) -> None:
        if self._stop_async is not None:
            self._stop_async.set()
        # The sender may be blocked on its queue event; wake it so it can
        # observe the stop request.
        if self._send_ready is not None:
            self._send_ready.set()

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

    # -- asyncio side ---------------------------------------------------

    async def _manager(self) -> None:
        self._send_ready = asyncio.Event()
        self._stop_async = asyncio.Event()
        if self._stop_requested.is_set():
            return
        self._set_state("CONNECTING")
        connector = self._connector
        try:
            if connector is None:
                import websockets

                connection = websockets.connect(
                    self._url,
                    open_timeout=self._connect_timeout,
                    ping_interval=10,
                    ping_timeout=30,
                    close_timeout=5,
                )
            else:
                connection = connector(self._url)
            if hasattr(connection, "__aenter__"):
                async with connection as ws:
                    await self._serve(ws)
            else:
                ws = await connection
                try:
                    await self._serve(ws)
                finally:
                    await self._close_ws(ws)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if not self._stop_requested.is_set():
                self._set_state("OTHER_ERROR")
                self._emit(self.on_error, f"Translation connection failed: {exc}")
        finally:
            self._set_state("NORMAL")

    async def _serve(self, ws: Any) -> None:
        self._ws = ws
        self._set_state("CONNECTED")
        sender = asyncio.create_task(self._sender_loop(ws))
        receiver = asyncio.create_task(self._receiver_loop(ws))
        stop_wait = asyncio.create_task(self._stop_async.wait())
        try:
            done, _pending = await asyncio.wait(
                {sender, receiver, stop_wait}, return_when=asyncio.FIRST_COMPLETED
            )
            if stop_wait in done or self._stop_requested.is_set():
                await self._close_ws(ws)
            elif receiver in done:
                exc = receiver.exception()
                if exc is not None and not self._stop_requested.is_set():
                    self._set_state("OTHER_ERROR")
                    self._emit(self.on_error, f"Translation connection lost: {exc}")
        finally:
            for task in (sender, receiver, stop_wait):
                task.cancel()
            await asyncio.gather(sender, receiver, stop_wait, return_exceptions=True)
            self._ws = None
            await self._close_ws(ws)

    async def _receiver_loop(self, ws: Any) -> None:
        while True:
            raw = await ws.recv()
            if isinstance(raw, bytes):
                try:
                    raw = raw.decode("utf-8")
                except UnicodeDecodeError:
                    continue
            try:
                message = json.loads(raw)
            except (TypeError, ValueError):
                continue
            action = message.get("messageAction") or message.get("action")
            if action == "CONN_ESTABLISHED":
                await self._authenticate(ws, message)
            elif action == "TRANSLATE":
                data = message.get("data") or {}
                translated = data.get("translate") or {}
                text = translated.get("tran")
                sequence_id = message.get("sequenceId")
                if text is None:
                    continue
                try:
                    seq = int(sequence_id)
                except (TypeError, ValueError):
                    continue
                self._emit(self.on_translate, seq, str(text))
            elif action == "error":
                self._emit(
                    self.on_error,
                    f"Translation server error: {message.get('errorCode')}",
                )

    async def _authenticate(self, ws: Any, message: dict[str, Any]) -> None:
        data = message.get("data") or {}
        salt = data.get("salt")
        if not salt:
            raise RuntimeError("CONN_ESTABLISHED did not include a salt")
        timestamp = int(self._clock_ms())
        sign = self._signer(timestamp, salt, KEY_ID)
        payload = {
            "data": {
                "keyId": KEY_ID,
                "salt": salt,
                "sign": sign,
                "timestamp": timestamp,
            },
            "action": "AUTH",
            "sequenceId": "0",
        }
        await ws.send(json.dumps(payload, ensure_ascii=False))
        with self._lock:
            self._authenticated = True
        self._set_state("CONNECTED")
        if self._send_ready is not None:
            self._send_ready.set()

    def _translate_payload(self, text: str, sequence_id: int) -> str:
        return json.dumps(
            {
                "data": {
                    "q": text,
                    "from": translation_language(self.audio_language),
                    "to": self.target_language or "en",
                },
                "action": "TRANSLATE",
                "sequenceId": str(int(sequence_id)),
            },
            ensure_ascii=False,
        )

    async def _sender_loop(self, ws: Any) -> None:
        ready = self._send_ready
        assert ready is not None
        while not self._stop_requested.is_set():
            await ready.wait()
            ready.clear()
            while True:
                if self._stop_requested.is_set():
                    return
                with self._lock:
                    if not self._authenticated:
                        break
                    if not self._items:
                        break
                    text, sequence_id = self._items.popleft()
                await ws.send(self._translate_payload(text, sequence_id))

    async def _close_ws(self, ws: Any) -> None:
        try:
            closer = getattr(ws, "close", None)
            if closer is not None:
                result = closer(code=1000)
                if asyncio.iscoroutine(result):
                    await result
        except Exception:
            pass
