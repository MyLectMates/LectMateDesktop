"""Data models shared by the HTTP, ASR, storage and UI layers.

The shapes mirror the Android client's ``ar4`` sentence, ``b85`` summary job
and ``d85`` destination entries documented in ``references/06`` and
``references/07``.  Parsing helpers are deliberately tolerant: the server
sometimes omits fields, returns ``null`` for empty payloads, or nests the
summary body as a JSON *string* inside a JSON object.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Mapping

__all__ = [
    "Sentence",
    "SubPoint",
    "KeyPoint",
    "Summary",
    "SummaryJob",
    "FileJob",
]

SUMMARY_STATUSES = ("GENERATING", "SUCCESS", "FAILURE", "TIMEOUT")


def _as_int(value: Any, default: int = 0) -> int:
    """Coerce a server value to ``int`` without raising on junk input."""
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
            return default
    return default


def _first(values: Any, default: int = 0) -> int:
    if not isinstance(values, (list, tuple)) or not values:
        return default
    return _as_int(values[0], default)


def _last(values: Any, default: int = 0) -> int:
    if not isinstance(values, (list, tuple)) or not values:
        return default
    return _as_int(values[-1], default)


def _text(value: Any, default: str = "") -> str:
    if value is None:
        return default
    if isinstance(value, str):
        return value
    return str(value)


@dataclass
class Sentence:
    """One ASR sentence.

    ``type`` is 0 for a final sentence and 1 for a partial/interim result.
    ``bg``/``ed`` are milliseconds relative to the recording/import start.
    """

    sentence: str
    type: int = 0
    bg: int = 0
    ed: int = 0
    translate: str | None = None

    @classmethod
    def from_result(cls, item: Mapping[str, Any]) -> "Sentence":
        """Map an HTTP ``TransResult`` object.

        Only the first word start and the last word end are kept, and the
        server-side ``translate`` field is intentionally discarded: imported
        files never carry translations in the Android client.
        """
        return cls(
            sentence=_text(item.get("sentence")),
            type=0,
            bg=_first(item.get("word_timestamps")),
            ed=_last(item.get("word_timestamps_eds")),
            translate=None,
        )

    @classmethod
    def from_asr(cls, item: Mapping[str, Any], *, offset_ms: int = 0) -> "Sentence":
        """Map an ASR ``st`` payload, applying a connection-start offset."""
        return cls(
            sentence=_text(item.get("sentence")),
            type=_as_int(item.get("type")),
            bg=_as_int(item.get("bg")) + offset_ms,
            ed=_as_int(item.get("ed")) + offset_ms,
            translate=None,
        )

    def to_dict(self) -> dict[str, Any]:
        """Serialize in the stored ``ar4`` shape (``b`` is ``type``)."""
        data: dict[str, Any] = {
            "sentence": self.sentence,
            "b": self.type,
            "bg": self.bg,
            "ed": self.ed,
        }
        if self.translate is not None:
            data["translate"] = self.translate
        return data

    def to_summary_item(self) -> dict[str, Any]:
        """Serialize for the summarize ``text`` field (timestamps are 1-element)."""
        data: dict[str, Any] = {
            "sentence": self.sentence,
            "word_timestamps": [self.bg],
            "word_timestamps_eds": [self.ed],
        }
        if self.translate is not None:
            data["translate"] = self.translate
        return data


@dataclass
class SubPoint:
    sub_key_point: str = ""
    detailed_analysis: str = ""

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "SubPoint":
        return cls(
            sub_key_point=_text(data.get("subKeyPoint", data.get("sub_key_point"))),
            detailed_analysis=_text(
                data.get("detailedAnalysis", data.get("detailed_analysis"))
            ),
        )

    def to_dict(self) -> dict[str, str]:
        return {
            "subKeyPoint": self.sub_key_point,
            "detailedAnalysis": self.detailed_analysis,
        }


@dataclass
class KeyPoint:
    key_point: str = ""
    sub_key_points: list[SubPoint] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "KeyPoint":
        raw = data.get("subKeyPoints", data.get("sub_key_points"))
        sub_points = [
            SubPoint.from_dict(entry)
            for entry in raw or []
            if isinstance(entry, Mapping)
        ]
        return cls(
            key_point=_text(data.get("keyPoint", data.get("key_point"))),
            sub_key_points=sub_points,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "keyPoint": self.key_point,
            "subKeyPoints": [sub.to_dict() for sub in self.sub_key_points],
        }


@dataclass
class Summary:
    title: str = ""
    key_points: list[KeyPoint] = field(default_factory=list)
    conclusion: str = ""

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "Summary":
        raw = data.get("keyPoints", data.get("key_points"))
        points = [
            KeyPoint.from_dict(entry) for entry in raw or [] if isinstance(entry, Mapping)
        ]
        return cls(
            title=_text(data.get("title")),
            key_points=points,
            conclusion=_text(data.get("conclusion")),
        )

    @classmethod
    def from_json_text(cls, text: str) -> "Summary":
        """Parse ``summarizedText``, which is a JSON string nested in JSON."""
        data = json.loads(text)
        if not isinstance(data, Mapping):
            raise ValueError("summary body is not a JSON object")
        return cls.from_dict(data)

    def to_dict(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "keyPoints": [point.to_dict() for point in self.key_points],
            "conclusion": self.conclusion,
        }


@dataclass
class SummaryJob:
    process_id: str
    status: str
    summary: Summary | None = None
    target_language: str = ""
    mode: str = "SENTENCE"
    dest_key: str = ""

    @classmethod
    def from_payload(
        cls,
        payload: Mapping[str, Any] | None,
        *,
        target_language: str = "",
        mode: str = "SENTENCE",
        fallback_process_id: str = "",
    ) -> "SummaryJob":
        """Build a job from the ``data`` object of a summarize response.

        A missing payload or missing ``processId`` is treated as ``FAILURE``.
        ``summarizeDestMap`` may be absent while the job is ``GENERATING``.
        """
        if not isinstance(payload, Mapping):
            return cls(
                process_id=fallback_process_id,
                status="FAILURE",
                target_language=target_language,
                mode=mode,
            )

        process_id = _text(payload.get("processId", payload.get("process_id")))
        if not process_id:
            # references/06 §2.4: a missing processId means FAILURE.
            return cls(
                process_id=fallback_process_id,
                status="FAILURE",
                target_language=target_language,
                mode=mode,
            )

        status = _text(payload.get("processStatus", payload.get("process_status"))).upper()
        if status not in SUMMARY_STATUSES:
            status = "FAILURE" if not status else status

        summary: Summary | None = None
        dest_key = ""
        dest_map = payload.get("summarizeDestMap", payload.get("summarize_dest_map"))
        entry: Mapping[str, Any] | None = None
        if isinstance(dest_map, Mapping) and dest_map:
            dest_key = "default" if "default" in dest_map else str(next(iter(dest_map)))
            candidate = dest_map.get(dest_key)
            if isinstance(candidate, Mapping):
                entry = candidate
                dest_key = _text(candidate.get("destKey", candidate.get("dest_key"))) or dest_key
        if entry is not None:
            raw_text = entry.get("summarizedText", entry.get("summarized_text"))
            if isinstance(raw_text, Mapping):
                summary = Summary.from_dict(raw_text)
            elif isinstance(raw_text, str) and raw_text.strip():
                try:
                    summary = Summary.from_json_text(raw_text)
                except (ValueError, TypeError):
                    summary = None

        return cls(
            process_id=process_id,
            status=status,
            summary=summary,
            target_language=target_language,
            mode=mode,
            dest_key=dest_key,
        )

    @property
    def is_terminal(self) -> bool:
        return self.status in ("SUCCESS", "FAILURE", "TIMEOUT")


@dataclass
class FileJob:
    request_id: str
    path: str
    status: str = "prepare"  # prepare/upload/merge/processing/success/failed
    progress: float = 0.0
    sentences: list[Sentence] = field(default_factory=list)
    error: str | None = None

    @property
    def finished(self) -> bool:
        return self.status in ("success", "failed")
