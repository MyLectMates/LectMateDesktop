"""Persistent history for live recordings and imported audio files.

Each history entry is a directory below the sessions root::

    <root>/<id>/
        meta.json          # canonical metadata (written by this module)
        transcript.json    # live-compatible transcript
        audio.<ext>        # recorded/imported audio

Directories created by older builds only contain ``transcript.json`` and
``audio.wav``; those are still listed as ``source="live"`` entries and gain a
``meta.json`` the first time they are renamed or otherwise updated.

The store is deliberately independent from Qt so it can be used from worker
threads (for example the file-import worker).  All public mutators take an
``RLock`` and JSON writes are atomic (temporary file + ``os.replace``).
"""

from __future__ import annotations

import json
import os
import shutil
import threading
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Any

from lectmate.i18n import tr
from lectmate.models import Sentence
from lectmate.paths import sessions_root

__all__ = ["HISTORY_STATUSES", "HistoryItem", "HistoryStore"]

META_VERSION = 1
HISTORY_STATUSES = frozenset({"recording", "processing", "complete", "failed"})

#: Timestamp used for generated directory names (matches the live page).
_NAME_FORMAT = "%Y%m%d-%H%M%S"
#: Human-readable timestamp used for generated titles.
_TITLE_FORMAT = "%Y-%m-%d %H:%M"
_DEFAULT_AUDIO = "audio.wav"


@dataclass(frozen=True)
class HistoryItem:
    """One recording/imported file as read from the history store."""

    id: str
    directory: Path
    title: str
    created_at: datetime
    source: str
    language: str
    scene: str | None
    duration_ms: int
    audio_path: Path | None
    sentences: list[Sentence]
    request_ids: list[str]
    summary: str | None = None
    status: str = "complete"

    @property
    def audio_exists(self) -> bool:
        """Return ``True`` when the recorded/imported audio still exists."""
        try:
            return self.audio_path is not None and self.audio_path.is_file()
        except OSError:
            return False

    @property
    def summary_line(self) -> str:
        """Return the summary, or a short excerpt of the first sentences."""
        if self.summary and self.summary.strip():
            return self.summary.strip()
        excerpt: list[str] = []
        for sentence in self.sentences:
            text = (sentence.sentence or "").strip()
            if text:
                excerpt.append(text)
            if len(excerpt) >= 3:
                break
        return " ".join(excerpt)


class HistoryStore:
    """Filesystem-backed history store."""

    def __init__(self, root: Path | None = None) -> None:
        self._root = Path(root) if root is not None else Path(sessions_root())
        self._lock = threading.RLock()

    @property
    def root(self) -> Path:
        """Return the directory that contains history item directories."""
        return self._root

    # -- queries ---------------------------------------------------------
    def list_items(self) -> list[HistoryItem]:
        """Return every usable item, newest first.

        Corrupt/partial JSON is tolerated: a directory is only skipped when
        neither ``meta.json`` nor ``transcript.json`` is a usable object.
        """
        with self._lock:
            try:
                entries = list(self._root.iterdir())
            except OSError:
                return []

            items: list[HistoryItem] = []
            for directory in entries:
                try:
                    if not directory.is_dir():
                        continue
                    item = self._load_item(directory)
                except (OSError, ValueError, TypeError):
                    continue
                if item is not None:
                    items.append(item)

            items.sort(key=self._sort_key, reverse=True)
            return items

    def get(self, item_id: str) -> HistoryItem | None:
        """Return a single item by id, or ``None`` when unavailable."""
        with self._lock:
            directory = self._item_directory(item_id)
            if directory is None:
                return None
            try:
                if not directory.is_dir():
                    return None
                return self._load_item(directory)
            except (OSError, ValueError, TypeError):
                return None

    # -- directories and mutations ---------------------------------------
    def new_session_dir(self, prefix: str = "") -> Path:
        """Create and return a fresh, uniquely named directory below root."""
        with self._lock:
            self._root.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now().strftime(_NAME_FORMAT)
            prefix_text = self._clean_prefix(prefix)
            base = f"{prefix_text}{stamp}"
            candidate = self._root / base
            suffix = 1
            while True:
                try:
                    candidate.mkdir()
                    return candidate
                except FileExistsError:
                    candidate = self._root / f"{base}-{suffix}"
                    suffix += 1

    def rename(self, item_id: str, title: str) -> HistoryItem | None:
        """Rename an item, writing only ``meta.json``.

        Blank titles are rejected (``None`` is returned).  Legacy directories
        without metadata gain a canonical ``meta.json`` keeping their
        transcript untouched.
        """
        if not isinstance(title, str) or not title.strip():
            return None
        with self._lock:
            directory = self._item_directory(item_id)
            if directory is None:
                return None
            item = self._load_item(directory)
            if item is None:
                return None
            updated = replace(item, title=title.strip())
            self._write_meta(updated)
            return updated

    def delete(self, item_id: str) -> bool:
        """Remove an item directory; paths outside the store are rejected."""
        with self._lock:
            directory = self._item_directory(item_id)
            if directory is None:
                return False
            try:
                root = self._root.resolve()
                resolved = directory.resolve()
            except OSError:
                return False
            if resolved == root or resolved.parent != root:
                return False
            try:
                if directory.is_symlink() or not directory.is_dir():
                    return False
                shutil.rmtree(directory)
                return True
            except OSError:
                return False

    def update_summary(self, item_id: str, summary: str) -> None:
        """Store a generated summary in the item's ``meta.json``."""
        value = summary.strip() if isinstance(summary, str) else ""
        with self._lock:
            directory = self._item_directory(item_id)
            if directory is None:
                return
            item = self._load_item(directory)
            if item is None:
                return
            updated = replace(item, summary=value or None)
            self._write_meta(updated)

    # -- live recordings -------------------------------------------------
    def begin_live(
        self,
        directory: Path,
        *,
        title: str | None = None,
        language: str = "en",
        scene: str | None = None,
        audio_file: str = _DEFAULT_AUDIO,
        request_ids: list[str] | None = None,
        sentences: list[Sentence] | None = None,
    ) -> HistoryItem:
        """Initialise metadata for an in-progress live recording.

        The transcript contains the supplied (possibly empty) sentences and
        the metadata is marked ``status="recording"`` so the entry survives a
        crash and can be listed immediately.
        """
        with self._lock:
            directory = Path(directory)
            directory.mkdir(parents=True, exist_ok=True)
            created_at = _now()
            audio_name = self._audio_name(audio_file) or _DEFAULT_AUDIO
            item = HistoryItem(
                id=directory.name,
                directory=directory,
                title=self._default_title(title, created_at),
                created_at=created_at,
                source="live",
                language=self._optional_text(language) or "",
                scene=self._optional_text(scene),
                duration_ms=0,
                audio_path=directory / audio_name,
                sentences=list(sentences or []),
                request_ids=list(request_ids or []),
                summary=None,
                status="recording",
            )
            self._write_transcript(item)
            self._write_meta(item)
            return item

    def finalize_live(
        self,
        directory: Path,
        *,
        title: str | None,
        language: str,
        scene: str | None,
        duration_ms: int,
        request_ids: list[str],
        sentences: list[Sentence],
        summary: str | None = None,
        status: str = "complete",
    ) -> HistoryItem:
        """Persist a completed/stopped live session into *directory*.

        Existing ``created_at`` (from a prior transcript/meta) is preserved.
        A title supplied earlier (for example by :meth:`begin_live`) or a
        summary already present is kept when the corresponding argument is
        ``None``; otherwise a neutral timestamp title is generated.
        """
        with self._lock:
            directory = Path(directory)
            directory.mkdir(parents=True, exist_ok=True)
            meta = self._read_json(directory / "meta.json") or {}
            transcript = self._read_json(directory / "transcript.json") or {}

            created_at = (
                self._parse_datetime(meta.get("created_at"))
                or self._parse_datetime(transcript.get("created_at"))
                or _now()
            )
            existing_title = self._optional_text(meta.get("title"))
            resolved_title = (
                title.strip()
                if isinstance(title, str) and title.strip()
                else existing_title or self._default_title(None, created_at)
            )
            if summary is None:
                resolved_summary = self._optional_text(meta.get("summary"))
            else:
                resolved_summary = self._optional_text(summary)

            existing_scene = self._optional_text(meta.get("scene"))
            if existing_scene is None:
                existing_scene = self._optional_text(transcript.get("scene"))
            resolved_scene = scene if scene is not None else existing_scene

            existing_language = self._optional_text(meta.get("language"))
            if existing_language is None:
                existing_language = self._optional_text(transcript.get("language"))
            resolved_language = self._optional_text(language) or existing_language or ""

            audio_name = (
                self._audio_name(meta.get("audio_file"))
                or self._find_audio_name(directory)
                or _DEFAULT_AUDIO
            )
            resolved_status = status if status in HISTORY_STATUSES else "complete"

            item = HistoryItem(
                id=directory.name,
                directory=directory,
                title=resolved_title,
                created_at=created_at,
                source="live",
                language=resolved_language,
                scene=resolved_scene,
                duration_ms=max(0, _to_int(duration_ms)),
                audio_path=directory / audio_name,
                sentences=list(sentences or []),
                request_ids=[str(value) for value in (request_ids or [])],
                summary=resolved_summary,
                status=resolved_status,
            )
            self._write_transcript(item)
            self._write_meta(item)
            return item

    def update_live_progress(
        self,
        directory_or_id: Path | str,
        *,
        sentences: list[Sentence],
        request_ids: list[str],
        duration_ms: int,
    ) -> HistoryItem | None:
        """Checkpoint an in-progress recording without changing its status.

        ``directory_or_id`` may be the item directory (``Path``) or the item
        id (``str``).  ``transcript.json`` is replaced atomically and
        ``meta.json`` keeps its current status while duration/request ids are
        refreshed.  Returns the updated item, or ``None`` for an unknown id.
        """
        with self._lock:
            directory = self._progress_directory(directory_or_id)
            if directory is None:
                return None
            directory.mkdir(parents=True, exist_ok=True)

            existing = self._load_item(directory)
            if existing is None:
                created_at = _now()
                item = HistoryItem(
                    id=directory.name,
                    directory=directory,
                    title=self._default_title(None, created_at),
                    created_at=created_at,
                    source="live",
                    language="",
                    scene=None,
                    duration_ms=0,
                    audio_path=None,
                    sentences=[],
                    request_ids=[],
                    summary=None,
                    status="recording",
                )
            else:
                item = existing

            updated = replace(
                item,
                sentences=list(sentences or []),
                request_ids=[str(value) for value in (request_ids or [])],
                duration_ms=max(0, _to_int(duration_ms)),
            )
            self._write_transcript(updated)
            self._write_meta(updated)
            return updated

    # -- file imports ----------------------------------------------------
    def begin_file_import(
        self,
        source_path: Path,
        *,
        title: str | None = None,
        language: str = "",
        scene: str | None = None,
        duration_ms: int = 0,
    ) -> HistoryItem:
        """Copy an audio file into a new history item before transcription.

        This preserves the original bytes even when the network/transcription
        later fails, and lets the history page show the item while it is still
        processing.  The item starts with ``status="processing"``.
        """
        source = Path(source_path)
        if not source.is_file():
            raise FileNotFoundError(f"Audio file not found: {source}")
        with self._lock:
            directory = self._create_import_directory()
            try:
                audio_name = f"audio{source.suffix}" if source.suffix else "audio"
                target = directory / audio_name
                shutil.copy2(source, target)
                created_at = _now()
                resolved_title = (
                    title.strip()
                    if isinstance(title, str) and title.strip()
                    else source.stem
                )
                item = HistoryItem(
                    id=directory.name,
                    directory=directory,
                    title=resolved_title or self._default_title(None, created_at),
                    created_at=created_at,
                    source="file",
                    language=self._optional_text(language) or "",
                    scene=self._optional_text(scene),
                    duration_ms=max(0, _to_int(duration_ms)),
                    audio_path=target,
                    sentences=[],
                    request_ids=[],
                    summary=None,
                    status="processing",
                )
                self._write_transcript(item)
                self._write_meta(item)
                return item
            except BaseException:
                shutil.rmtree(directory, ignore_errors=True)
                raise

    def finalize_file_import(
        self,
        directory_or_id: Path | str,
        *,
        sentences: list[Sentence],
        duration_ms: int,
        request_ids: list[str] | None = None,
        status: str = "complete",
    ) -> HistoryItem | None:
        """Attach transcription results to an audio item created earlier."""
        with self._lock:
            directory = self._progress_directory(directory_or_id)
            if directory is None:
                return None
            item = self._load_item(directory)
            if item is None:
                return None
            resolved_status = status if status in HISTORY_STATUSES else "complete"
            updated = replace(
                item,
                sentences=list(sentences or []),
                duration_ms=max(0, _to_int(duration_ms)),
                request_ids=[str(value) for value in (request_ids or [])],
                status=resolved_status,
            )
            self._write_transcript(updated)
            self._write_meta(updated)
            return updated

    def import_file(
        self,
        source_path: Path,
        *,
        title: str | None,
        language: str,
        sentences: list[Sentence],
        duration_ms: int,
        request_ids: list[str] | None = None,
        scene: str | None = None,
    ) -> HistoryItem:
        """Copy an audio file into a fresh history directory.

        The original file is only read: its bytes and metadata are copied with
        :func:`shutil.copy2` and the new directory keeps the source suffix in
        ``audio<ext>``.  The generated title defaults to the source stem.
        """
        source = Path(source_path)
        if not source.is_file():
            raise FileNotFoundError(f"Audio file not found: {source}")

        with self._lock:
            directory = self._create_import_directory()
            try:
                audio_name = f"audio{source.suffix}" if source.suffix else "audio"
                target = directory / audio_name
                shutil.copy2(source, target)

                created_at = _now()
                resolved_title = (
                    title.strip()
                    if isinstance(title, str) and title.strip()
                    else source.stem
                )
                item = HistoryItem(
                    id=directory.name,
                    directory=directory,
                    title=resolved_title or self._default_title(None, created_at),
                    created_at=created_at,
                    source="file",
                    language=self._optional_text(language) or "",
                    scene=self._optional_text(scene),
                    duration_ms=max(0, _to_int(duration_ms)),
                    audio_path=target,
                    sentences=list(sentences or []),
                    request_ids=[str(value) for value in (request_ids or [])],
                    summary=None,
                    status="complete",
                )
                self._write_transcript(item)
                self._write_meta(item)
                return item
            except BaseException:
                # Never leave a half-written item behind; the source is not
                # touched by copy2, and this directory was created above.
                shutil.rmtree(directory, ignore_errors=True)
                raise

    # -- path helpers ----------------------------------------------------
    def _item_directory(self, item_id: str) -> Path | None:
        if not isinstance(item_id, str):
            return None
        if not item_id or item_id in (".", ".."):
            return None
        if "\x00" in item_id or "/" in item_id or "\\" in item_id:
            return None
        try:
            if Path(item_id).is_absolute() or Path(item_id).name != item_id:
                return None
            directory = self._root / item_id
            root = self._root.resolve()
            resolved = directory.resolve()
        except OSError:
            return None
        if resolved == root or resolved.parent != root:
            return None
        return directory

    def _progress_directory(self, directory_or_id: Path | str) -> Path | None:
        if isinstance(directory_or_id, Path):
            return directory_or_id
        text = str(directory_or_id)
        if not text:
            return None
        if (
            Path(text).is_absolute()
            or "/" in text
            or "\\" in text
        ):
            return Path(text)
        return self._item_directory(text)

    def _create_import_directory(self) -> Path:
        self._root.mkdir(parents=True, exist_ok=True)
        base = datetime.now().strftime(_NAME_FORMAT)
        candidate = self._root / base
        try:
            candidate.mkdir()
            return candidate
        except FileExistsError:
            pass
        suffix = 0
        while True:
            name = f"{base}-file" if suffix == 0 else f"{base}-file-{suffix}"
            candidate = self._root / name
            try:
                candidate.mkdir()
                return candidate
            except FileExistsError:
                suffix += 1

    @staticmethod
    def _clean_prefix(prefix: str) -> str:
        text = str(prefix).strip()
        if not text:
            return ""
        text = text.replace("/", "-").replace("\\", "-")
        if not text.endswith(("-", "_")):
            text += "-"
        return text

    # -- reading ---------------------------------------------------------
    def _load_item(self, directory: Path) -> HistoryItem | None:
        meta = self._read_json(directory / "meta.json") or None
        transcript = self._read_json(directory / "transcript.json") or None
        if meta is None and transcript is None:
            return None

        created_at = self._parse_datetime(meta.get("created_at")) if meta else None
        if created_at is None and transcript is not None:
            created_at = self._parse_datetime(transcript.get("created_at"))
        if created_at is None:
            try:
                created_at = datetime.fromtimestamp(directory.stat().st_mtime).replace(
                    microsecond=0
                )
            except OSError:
                created_at = _now()

        title = self._optional_text(meta.get("title")) if meta else None
        if not title:
            title = tr(
                "Recording {date}",
                date=created_at.strftime(_TITLE_FORMAT),
            )

        raw_source = self._optional_text(meta.get("source")) if meta else None
        source = raw_source if raw_source in ("live", "file") else "live"

        language = self._optional_text(meta.get("language")) if meta else None
        if language is None and transcript is not None:
            language = self._optional_text(transcript.get("language"))

        raw_scene = meta.get("scene") if meta else None
        if raw_scene is None and transcript is not None:
            raw_scene = transcript.get("scene")
        scene = self._optional_text(raw_scene)

        duration = self._int_field(meta, transcript, "duration_ms")
        request_ids = self._list_field(meta, transcript, "request_ids") or []
        sentences = self._parse_sentences(
            transcript.get("sentences") if transcript is not None else None
        )

        audio_name = self._audio_name(meta.get("audio_file")) if meta else None
        if audio_name:
            audio_path: Path | None = directory / audio_name
        else:
            audio_path = self._find_audio(directory)

        raw_status = meta.get("status") if meta else None
        if raw_status is None and transcript is not None:
            raw_status = transcript.get("status")
        status = self._optional_text(raw_status)
        if status not in HISTORY_STATUSES:
            status = "complete"

        summary = self._optional_text(meta.get("summary")) if meta else None

        return HistoryItem(
            id=directory.name,
            directory=directory,
            title=title,
            created_at=created_at,
            source=source,
            language=language or "",
            scene=scene,
            duration_ms=max(0, duration),
            audio_path=audio_path,
            sentences=sentences,
            request_ids=request_ids,
            summary=summary,
            status=status,
        )

    def _int_field(
        self,
        meta: dict[str, Any] | None,
        transcript: dict[str, Any] | None,
        key: str,
    ) -> int:
        if meta is not None and key in meta:
            return _to_int(meta.get(key))
        if transcript is not None:
            return _to_int(transcript.get(key))
        return 0

    def _list_field(
        self,
        meta: dict[str, Any] | None,
        transcript: dict[str, Any] | None,
        key: str,
    ) -> list[str] | None:
        if meta is not None and key in meta:
            return _string_list(meta.get(key))
        if transcript is not None:
            return _string_list(transcript.get(key))
        return None

    @staticmethod
    def _parse_sentences(value: Any) -> list[Sentence]:
        if not isinstance(value, (list, tuple)):
            return []
        sentences: list[Sentence] = []
        for entry in value:
            if not isinstance(entry, dict) or "sentence" not in entry:
                continue
            translate = entry.get("translate")
            sentences.append(
                Sentence(
                    sentence=str(entry.get("sentence") or ""),
                    type=_to_int(entry.get("type", entry.get("b", 0))),
                    bg=_to_int(entry.get("bg")),
                    ed=_to_int(entry.get("ed")),
                    translate=(
                        str(translate)
                        if translate is not None and str(translate) != ""
                        else None
                    ),
                )
            )
        return sentences

    @staticmethod
    def _read_json(path: Path) -> dict[str, Any] | None:
        try:
            text = path.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeError):
            return None
        try:
            value = json.loads(text)
        except (ValueError, TypeError):
            return None
        return value if isinstance(value, dict) else None

    @staticmethod
    def _parse_datetime(value: Any) -> datetime | None:
        if not isinstance(value, str) or not value.strip():
            return None
        text = value.strip()
        try:
            return datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            pass
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", _NAME_FORMAT):
            try:
                return datetime.strptime(text, fmt)
            except ValueError:
                continue
        return None

    @staticmethod
    def _optional_text(value: Any) -> str | None:
        if value is None:
            return None
        text = str(value).strip()
        return text or None

    @staticmethod
    def _audio_name(value: Any) -> str | None:
        text = HistoryStore._optional_text(value)
        if text is None:
            return None
        if "\x00" in text or "/" in text or "\\" in text:
            return None
        candidate = Path(text)
        if candidate.is_absolute() or candidate.name != text:
            return None
        return text

    @staticmethod
    def _find_audio(directory: Path) -> Path | None:
        preferred = directory / _DEFAULT_AUDIO
        try:
            if preferred.is_file():
                return preferred
            candidates = sorted(
                path
                for path in directory.glob("audio.*")
                if path.is_file() and path.name != "audio.json"
            )
        except OSError:
            return None
        return candidates[0] if candidates else None

    def _find_audio_name(self, directory: Path) -> str | None:
        audio = self._find_audio(directory)
        return audio.name if audio is not None else None

    @staticmethod
    def _default_title(title: str | None, created_at: datetime) -> str:
        if isinstance(title, str) and title.strip():
            return title.strip()
        return created_at.strftime(_TITLE_FORMAT)

    @staticmethod
    def _sort_key(item: HistoryItem) -> tuple[datetime, str]:
        created = item.created_at
        if created.tzinfo is not None:
            created = created.astimezone().replace(tzinfo=None)
        return (created, item.id)

    # -- writing ---------------------------------------------------------
    def _meta_payload(self, item: HistoryItem) -> dict[str, Any]:
        audio_file = item.audio_path.name if item.audio_path is not None else None
        return {
            "version": META_VERSION,
            "id": item.id,
            "title": item.title,
            "created_at": item.created_at.isoformat(timespec="seconds"),
            "source": item.source,
            "language": item.language,
            "scene": item.scene,
            "duration_ms": int(item.duration_ms),
            "audio_file": audio_file,
            "request_ids": list(item.request_ids),
            "summary": item.summary,
            "status": item.status,
        }

    def _write_meta(self, item: HistoryItem) -> None:
        self._write_json(item.directory / "meta.json", self._meta_payload(item))

    def _write_transcript(self, item: HistoryItem) -> None:
        payload = {
            "created_at": item.created_at.isoformat(timespec="seconds"),
            "language": item.language,
            "scene": item.scene,
            "duration_ms": int(item.duration_ms),
            "request_ids": list(item.request_ids),
            "sentences": [
                {
                    "sentence": sentence.sentence,
                    "type": sentence.type,
                    "bg": sentence.bg,
                    "ed": sentence.ed,
                    "translate": sentence.translate,
                }
                for sentence in item.sentences
            ],
        }
        self._write_json(item.directory / "transcript.json", payload)

    @staticmethod
    def _write_json(path: Path, payload: dict[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(path.name + ".tmp")
        try:
            temporary.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            os.replace(temporary, path)
        finally:
            try:
                if temporary.exists():
                    temporary.unlink()
            except OSError:
                pass


def _now() -> datetime:
    """Return local time truncated to the precision stored in JSON."""
    return datetime.now().replace(microsecond=0)


def _to_int(value: Any, default: int = 0) -> int:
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


def _string_list(value: Any) -> list[str] | None:
    if not isinstance(value, (list, tuple)):
        return None
    return [str(entry) for entry in value if entry is not None]
