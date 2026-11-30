"""Crash-safe, debounced transcript journal for live recordings.

The GUI thread only swaps references and sets a dirty flag.  A daemon writer
thread serializes the latest sentence snapshot to a temp file and atomically
replaces ``transcript.json``, so a long recording keeps its text on disk even
if the process is killed before Stop.
"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any, Sequence

__all__ = ["LiveJournal"]


class LiveJournal:
    def __init__(
        self,
        path: str | Path,
        base: dict[str, Any],
        *,
        interval: float = 1.0,
    ) -> None:
        self.path = Path(path)
        self._interval = max(0.1, float(interval))
        self._cond = threading.Condition()
        self._sentences: Sequence[Any] = ()
        self._request_ids: list[str] = list(base.get("request_ids") or [])
        self._duration_ms = int(base.get("duration_ms") or 0)
        self._status = str(base.get("status") or "recording")
        self._summary = base.get("summary")
        self._base = dict(base)
        self._dirty = True
        self._writing = False
        self._stopped = False
        self._error: Exception | None = None
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._write_latest()
        self._thread = threading.Thread(
            target=self._run, name="lectmate-transcript-journal", daemon=True
        )
        self._thread.start()

    @property
    def error(self) -> Exception | None:
        with self._cond:
            return self._error

    def update(
        self,
        sentences: Sequence[Any],
        *,
        duration_ms: int | None = None,
        request_ids: list[str] | None = None,
        status: str | None = None,
        summary: str | None = None,
    ) -> None:
        """Publish the latest snapshot without serializing on the caller."""
        with self._cond:
            self._sentences = sentences
            if duration_ms is not None:
                self._duration_ms = int(duration_ms)
            if request_ids is not None:
                self._request_ids = list(request_ids)
            if status is not None:
                self._status = status
            if summary is not None:
                self._summary = summary
            self._dirty = True
            self._cond.notify_all()

    def flush(self, timeout: float = 3.0) -> bool:
        """Wait until the latest snapshot has been written."""
        with self._cond:
            self._cond.notify_all()
            return self._cond.wait_for(lambda: not self._dirty and not self._writing, timeout)

    def close(self, timeout: float = 3.0) -> None:
        with self._cond:
            self._stopped = True
            self._dirty = True
            self._cond.notify_all()
        thread = getattr(self, "_thread", None)
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=timeout)
        self._write_latest()

    def _run(self) -> None:
        while True:
            with self._cond:
                while not self._dirty and not self._stopped:
                    self._cond.wait(self._interval)
                if self._stopped and not self._dirty:
                    return
                self._dirty = False
                self._writing = True
                snapshot = self._snapshot_locked()
            try:
                self._write_payload(snapshot)
            except Exception as exc:  # noqa: BLE001 - retry on next tick
                with self._cond:
                    self._error = exc
                    self._dirty = True
            finally:
                with self._cond:
                    self._writing = False
                    self._cond.notify_all()

    def _snapshot_locked(self) -> dict[str, Any]:
        sentences = []
        for item in list(self._sentences):
            sentences.append(
                {
                    "sentence": getattr(item, "sentence", ""),
                    "type": int(getattr(item, "type", 0) or 0),
                    "bg": int(getattr(item, "bg", 0) or 0),
                    "ed": int(getattr(item, "ed", 0) or 0),
                    "translate": getattr(item, "translate", None),
                }
            )
        payload = dict(self._base)
        payload.update(
            {
                "duration_ms": int(self._duration_ms),
                "request_ids": list(self._request_ids),
                "sentences": sentences,
                "status": self._status,
            }
        )
        if self._summary is not None:
            payload["summary"] = self._summary
        return payload

    def _write_latest(self) -> None:
        with self._cond:
            self._writing = True
            snapshot = self._snapshot_locked()
        try:
            self._write_payload(snapshot)
        finally:
            with self._cond:
                self._writing = False
                self._cond.notify_all()

    def _write_payload(self, payload: dict[str, Any]) -> None:
        tmp = self.path.with_name(self.path.name + ".tmp")
        text = json.dumps(payload, ensure_ascii=False, indent=2)
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, self.path)
