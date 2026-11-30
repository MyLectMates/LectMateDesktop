"""Tests for the filesystem-backed history store."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import pytest

import lectmate.history as history_module
from lectmate.history import HistoryItem, HistoryStore
from lectmate.models import Sentence


def _sentences() -> list[Sentence]:
    return [
        Sentence("First sentence.", type=0, bg=0, ed=1000),
        Sentence("Second sentence.", type=0, bg=1000, ed=2000),
        Sentence("Third sentence.", type=1, bg=2000, ed=2500, translate="第三句"),
        Sentence("Fourth sentence.", type=0, bg=2500, ed=3500),
    ]


def _write_json(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def _read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _legacy_transcript(directory: Path, *, created_at: str = "2026-01-01T10:10:10") -> dict:
    payload = {
        "created_at": created_at,
        "language": "zh",
        "scene": "meeting",
        "duration_ms": 1500,
        "request_ids": ["legacy-request"],
        "sentences": [
            {"sentence": "old one", "type": 0, "bg": 0, "ed": 500, "translate": None},
            {"sentence": "old two", "type": 0, "bg": 500, "ed": 1200, "translate": "旧二"},
        ],
    }
    _write_json(directory / "transcript.json", payload)
    (directory / "audio.wav").write_bytes(b"legacy-audio")
    return payload


def test_finalize_live_writes_canonical_meta_and_transcript(tmp_path):
    store = HistoryStore(tmp_path)
    directory = store.new_session_dir()
    (directory / "audio.wav").write_bytes(b"RIFF-live-audio")

    item = store.finalize_live(
        directory,
        title=None,
        language="en",
        scene="lecture",
        duration_ms=4200,
        request_ids=["req-1", "req-2"],
        sentences=_sentences(),
    )

    assert item.id == directory.name
    assert item.directory == directory
    assert item.source == "live"
    assert item.status == "complete"
    assert item.title == item.created_at.strftime("%Y-%m-%d %H:%M")
    assert item.language == "en"
    assert item.scene == "lecture"
    assert item.duration_ms == 4200
    assert item.request_ids == ["req-1", "req-2"]
    assert item.audio_path == directory / "audio.wav"
    assert item.audio_exists is True
    assert [sentence.sentence for sentence in item.sentences][-1] == "Fourth sentence."

    meta = _read_json(directory / "meta.json")
    assert meta["version"] == 1
    assert meta["id"] == directory.name
    assert meta["title"] == item.title
    assert meta["created_at"] == item.created_at.isoformat(timespec="seconds")
    assert meta["source"] == "live"
    assert meta["language"] == "en"
    assert meta["scene"] == "lecture"
    assert meta["duration_ms"] == 4200
    assert meta["audio_file"] == "audio.wav"
    assert meta["request_ids"] == ["req-1", "req-2"]
    assert meta["summary"] is None
    assert meta["status"] == "complete"

    transcript = _read_json(directory / "transcript.json")
    assert set(transcript) == {
        "created_at",
        "language",
        "scene",
        "duration_ms",
        "request_ids",
        "sentences",
    }
    assert transcript["sentences"][0] == {
        "sentence": "First sentence.",
        "type": 0,
        "bg": 0,
        "ed": 1000,
        "translate": None,
    }
    assert transcript["sentences"][2]["translate"] == "第三句"
    assert "b" not in transcript["sentences"][0]

    listed = store.list_items()
    assert [entry.id for entry in listed] == [directory.name]
    assert listed[0].sentences[2].translate == "第三句"


def test_finalize_preserves_existing_created_at_and_timestamp_title(tmp_path):
    store = HistoryStore(tmp_path)
    directory = tmp_path / "live-existing"
    directory.mkdir()
    _write_json(
        directory / "transcript.json",
        {
            "created_at": "2026-05-04T03:02:01",
            "language": "ja",
            "scene": None,
            "duration_ms": 10,
            "request_ids": [],
            "sentences": [],
        },
    )
    (directory / "audio.wav").write_bytes(b"audio")

    item = store.finalize_live(
        directory,
        title=None,
        language="ja",
        scene=None,
        duration_ms=2500,
        request_ids=[],
        sentences=[Sentence("hello", bg=0, ed=2500)],
    )

    assert item.created_at == datetime(2026, 5, 4, 3, 2, 1)
    assert item.title == "2026-05-04 03:02"
    assert _read_json(directory / "transcript.json")["created_at"] == "2026-05-04T03:02:01"


def test_legacy_live_directory_loads_and_can_be_renamed(tmp_path):
    store = HistoryStore(tmp_path)
    directory = tmp_path / "20260101-101010"
    directory.mkdir()
    original = _legacy_transcript(directory)

    item = store.get(directory.name)
    assert item is not None
    assert item.source == "live"
    assert item.status == "complete"
    assert item.title == "Recording 2026-01-01 10:10"
    assert item.language == "zh"
    assert item.scene == "meeting"
    assert item.duration_ms == 1500
    assert item.request_ids == ["legacy-request"]
    assert item.audio_exists is True
    assert item.summary is None
    assert item.summary_line == "old one old two"
    assert item.sentences[1].translate == "旧二"

    transcript_before = (directory / "transcript.json").read_bytes()
    renamed = store.rename(directory.name, "  Renamed legacy  ")
    assert renamed is not None
    assert renamed.title == "Renamed legacy"
    assert (directory / "transcript.json").read_bytes() == transcript_before
    assert _read_json(directory / "transcript.json") == original
    meta = _read_json(directory / "meta.json")
    assert meta["title"] == "Renamed legacy"
    assert meta["source"] == "live"
    assert meta["created_at"] == "2026-01-01T10:10:10"
    assert store.get(directory.name).title == "Renamed legacy"


def test_import_file_copies_original_bytes_and_metadata(tmp_path):
    source = tmp_path / "Lecture Notes.MP3"
    source_bytes = b"\x00\x01imported-audio-bytes"
    source.write_bytes(source_bytes)
    source.chmod(0o640)
    source_mtime = source.stat().st_mtime_ns

    root = tmp_path / "sessions"
    store = HistoryStore(root)
    item = store.import_file(
        source,
        title=None,
        language="en",
        sentences=_sentences()[:2],
        duration_ms=1234,
        request_ids=["file-request"],
        scene="seminar",
    )

    # The user's source file is untouched.
    assert source.exists()
    assert source.read_bytes() == source_bytes
    assert source.stat().st_mtime_ns == source_mtime

    assert item.directory.parent == root
    assert item.source == "file"
    assert item.status == "complete"
    assert item.title == "Lecture Notes"
    assert item.audio_path == item.directory / "audio.MP3"
    assert item.audio_path.read_bytes() == source_bytes
    assert item.audio_path.stat().st_mtime_ns == source_mtime
    assert item.audio_exists is True
    assert item.request_ids == ["file-request"]
    assert item.scene == "seminar"

    meta = _read_json(item.directory / "meta.json")
    assert meta["source"] == "file"
    assert meta["title"] == "Lecture Notes"
    assert meta["audio_file"] == "audio.MP3"
    assert meta["request_ids"] == ["file-request"]
    assert meta["status"] == "complete"
    assert _read_json(item.directory / "transcript.json")["sentences"][0][
        "sentence"
    ] == "First sentence."
    assert [entry.id for entry in store.list_items()] == [item.id]

    reloaded = store.get(item.id)
    assert reloaded is not None
    assert reloaded.source == "file"
    assert reloaded.audio_path.read_bytes() == source_bytes


def test_import_file_unique_directory_uses_file_suffix(tmp_path, monkeypatch):
    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            value = cls(2026, 5, 4, 3, 2, 1)
            return value if tz is None else value.replace(tzinfo=tz)

    monkeypatch.setattr(history_module, "datetime", FixedDateTime)
    root = tmp_path / "sessions"
    (root / "20260504-030201").mkdir(parents=True)
    source = tmp_path / "audio.wav"
    source.write_bytes(b"abc")

    store = HistoryStore(root)
    first = store.import_file(
        source, title=None, language="en", sentences=[], duration_ms=0
    )
    second = store.import_file(
        source, title=None, language="en", sentences=[], duration_ms=0
    )

    assert first.directory.name == "20260504-030201-file"
    assert second.directory.name == "20260504-030201-file-1"
    assert first.audio_path.read_bytes() == b"abc"
    assert second.audio_path.read_bytes() == b"abc"


def test_import_file_requires_a_real_source(tmp_path):
    store = HistoryStore(tmp_path / "sessions")
    missing = tmp_path / "missing.wav"
    with pytest.raises(FileNotFoundError):
        store.import_file(
            missing, title=None, language="en", sentences=[], duration_ms=0
        )
    assert not (tmp_path / "sessions").exists()


def test_rename_rejects_blank_and_writes_only_meta(tmp_path):
    store = HistoryStore(tmp_path)
    directory = store.new_session_dir()
    (directory / "audio.wav").write_bytes(b"audio")
    item = store.finalize_live(
        directory,
        title="Original",
        language="en",
        scene=None,
        duration_ms=100,
        request_ids=[],
        sentences=[],
    )
    transcript_before = (directory / "transcript.json").read_bytes()

    assert store.rename(item.id, "") is None
    assert store.rename(item.id, "   ") is None
    assert _read_json(directory / "meta.json")["title"] == "Original"

    renamed = store.rename(item.id, "  Better title  ")
    assert renamed is not None
    assert renamed.title == "Better title"
    assert _read_json(directory / "meta.json")["title"] == "Better title"
    assert (directory / "transcript.json").read_bytes() == transcript_before
    assert store.get(item.id).title == "Better title"
    assert store.rename("does-not-exist", "Nope") is None


def test_update_summary_and_summary_line(tmp_path):
    store = HistoryStore(tmp_path)
    directory = store.new_session_dir()
    item = store.finalize_live(
        directory,
        title="Summary test",
        language="en",
        scene=None,
        duration_ms=3500,
        request_ids=[],
        sentences=_sentences(),
    )

    # No summary: first three sentences joined.
    assert item.summary_line == "First sentence. Second sentence. Third sentence."
    store.update_summary(item.id, "  Generated summary.  ")
    updated = store.get(item.id)
    assert updated is not None
    assert updated.summary == "Generated summary."
    assert updated.summary_line == "Generated summary."
    assert _read_json(directory / "meta.json")["summary"] == "Generated summary."

    store.update_summary(item.id, "   ")
    cleared = store.get(item.id)
    assert cleared is not None
    assert cleared.summary is None
    assert cleared.summary_line == "First sentence. Second sentence. Third sentence."
    assert _read_json(directory / "meta.json")["summary"] is None

    # Unknown ids are ignored.
    store.update_summary("missing", "ignored")


def test_delete_only_removes_directories_inside_root(tmp_path):
    root = tmp_path / "sessions"
    store = HistoryStore(root)
    directory = store.new_session_dir()
    (directory / "audio.wav").write_bytes(b"audio")
    item = store.finalize_live(
        directory,
        title="Delete me",
        language="en",
        scene=None,
        duration_ms=0,
        request_ids=[],
        sentences=[],
    )

    outside = tmp_path / "outside"
    outside.mkdir()
    sentinel = outside / "keep.txt"
    sentinel.write_text("keep", encoding="utf-8")

    assert store.delete("../outside") is False
    assert store.delete("..\\outside") is False
    assert store.delete(str(outside)) is False
    assert store.delete("") is False
    assert store.delete(".") is False
    assert sentinel.exists()
    assert store.get(item.id) is not None

    assert store.delete(item.id) is True
    assert not item.directory.exists()
    assert store.delete(item.id) is False
    assert store.list_items() == []


def test_path_traversal_is_rejected_by_all_lookups(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    _write_json(outside / "meta.json", {"title": "outside", "id": "outside"})
    store = HistoryStore(tmp_path / "sessions")

    for bad in ("../outside", "..\\outside", str(outside), ".", "..", "", "a/b"):
        assert store.get(bad) is None
        assert store.rename(bad, "x") is None
        assert store.delete(bad) is False
        store.update_summary(bad, "x")

    assert (outside / "meta.json").exists()
    assert _read_json(outside / "meta.json")["title"] == "outside"


def test_begin_live_progress_and_finalize_flow(tmp_path):
    store = HistoryStore(tmp_path)
    directory = store.new_session_dir()

    started = store.begin_live(
        directory,
        language="en",
        scene="meeting",
        audio_file="audio.wav",
    )
    assert started.status == "recording"
    assert started.source == "live"
    assert started.sentences == []
    assert started.duration_ms == 0
    assert started.title == started.created_at.strftime("%Y-%m-%d %H:%M")
    assert (directory / "meta.json").exists()
    assert _read_json(directory / "transcript.json")["sentences"] == []

    listed = store.list_items()
    assert [entry.id for entry in listed] == [directory.name]
    assert listed[0].status == "recording"

    progressed = store.update_live_progress(
        directory,
        sentences=[Sentence("partial", type=1, bg=0, ed=500)],
        request_ids=["req-1"],
        duration_ms=500,
    )
    assert progressed is not None
    assert progressed.status == "recording"
    assert progressed.duration_ms == 500
    assert progressed.request_ids == ["req-1"]
    assert _read_json(directory / "meta.json")["status"] == "recording"
    assert _read_json(directory / "meta.json")["duration_ms"] == 500
    assert _read_json(directory / "transcript.json")["sentences"][0]["sentence"] == (
        "partial"
    )

    # The id form of update_live_progress works too.
    by_id = store.update_live_progress(
        started.id,
        sentences=[Sentence("partial", type=1, bg=0, ed=500), Sentence("done", bg=500, ed=900)],
        request_ids=["req-1", "req-2"],
        duration_ms=900,
    )
    assert by_id is not None
    assert by_id.request_ids == ["req-1", "req-2"]
    assert by_id.status == "recording"

    final = store.finalize_live(
        directory,
        title=None,
        language="en",
        scene="meeting",
        duration_ms=900,
        request_ids=["req-1", "req-2"],
        sentences=[Sentence("done", bg=0, ed=900)],
    )
    assert final.status == "complete"
    assert final.title == started.title
    assert final.created_at == started.created_at
    assert final.duration_ms == 900
    assert store.get(directory.name).status == "complete"


def test_finalize_respects_custom_title_and_failed_status(tmp_path):
    store = HistoryStore(tmp_path)
    directory = store.new_session_dir()
    item = store.finalize_live(
        directory,
        title="  Custom title  ",
        language="en",
        scene=None,
        duration_ms=0,
        request_ids=[],
        sentences=[],
        status="failed",
    )

    assert item.title == "Custom title"
    assert item.status == "failed"
    assert _read_json(directory / "meta.json")["status"] == "failed"
    assert store.list_items()[0].status == "failed"

    # Invalid statuses degrade to complete rather than leaking into the UI.
    invalid = store.finalize_live(
        directory,
        title="Again",
        language="en",
        scene=None,
        duration_ms=0,
        request_ids=[],
        sentences=[],
        status="bogus",
    )
    assert invalid.status == "complete"


def test_list_items_newest_first_and_tolerates_broken_json(tmp_path):
    root = tmp_path / "sessions"
    store = HistoryStore(root)

    # Meta-only in-progress recording, newest.
    newest = root / "20260101-000003"
    _write_json(
        newest / "meta.json",
        {
            "version": 1,
            "id": newest.name,
            "title": "In progress",
            "created_at": "2026-01-01T00:00:03",
            "source": "live",
            "language": "en",
            "scene": None,
            "duration_ms": 0,
            "audio_file": "audio.wav",
            "request_ids": [],
            "summary": None,
            "status": "recording",
        },
    )

    # Valid meta but corrupt transcript: still listed, no sentences.
    corrupt_transcript = root / "20260101-000002"
    _write_json(
        corrupt_transcript / "meta.json",
        {
            "version": 1,
            "id": corrupt_transcript.name,
            "title": "Broken transcript",
            "created_at": "2026-01-01T00:00:02",
            "source": "file",
            "language": "en",
            "scene": None,
            "duration_ms": 25,
            "audio_file": None,
            "request_ids": [],
            "summary": None,
            "status": "complete",
        },
    )
    (corrupt_transcript / "transcript.json").write_text("{not json", encoding="utf-8")

    # Corrupt meta but a valid legacy transcript: loaded from transcript.
    corrupt_meta = root / "20260101-000001"
    corrupt_meta.mkdir(parents=True)
    (corrupt_meta / "meta.json").write_text("[1, 2, 3]", encoding="utf-8")
    _legacy_transcript(corrupt_meta, created_at="2026-01-01T00:00:01")

    # Both unusable, an empty directory, and a stray file are skipped.
    broken = root / "20260101-000000"
    broken.mkdir(parents=True)
    (broken / "meta.json").write_text("nope", encoding="utf-8")
    (broken / "transcript.json").write_text("nope", encoding="utf-8")
    (root / "empty").mkdir()
    (root / "stray.txt").write_text("not a directory", encoding="utf-8")

    items = store.list_items()
    assert [item.id for item in items] == [
        "20260101-000003",
        "20260101-000002",
        "20260101-000001",
    ]
    assert items[0].status == "recording"
    assert items[0].sentences == []
    assert items[0].summary_line == ""
    assert items[0].audio_path == newest / "audio.wav"
    assert items[0].audio_exists is False
    assert items[1].source == "file"
    assert items[1].sentences == []
    assert items[1].audio_path is None
    assert items[2].source == "live"
    assert items[2].status == "complete"
    assert items[2].sentences[0].sentence == "old one"
    assert items[2].audio_exists is True


def test_list_items_on_missing_root_and_new_session_dirs(tmp_path):
    store = HistoryStore(tmp_path / "absent")
    assert store.list_items() == []
    assert store.get("anything") is None

    first = store.new_session_dir()
    second = store.new_session_dir()
    assert first.parent == store.root
    assert first.is_dir() and second.is_dir()
    assert first != second
    assert store.root.is_dir()


def test_history_item_summary_line_prefers_summary(tmp_path):
    directory = tmp_path / "item"
    item = HistoryItem(
        id="item",
        directory=directory,
        title="t",
        created_at=datetime(2026, 1, 1),
        source="live",
        language="en",
        scene=None,
        duration_ms=0,
        audio_path=None,
        sentences=[Sentence("one"), Sentence("two")],
        request_ids=[],
        summary="  A ready summary.  ",
    )
    assert item.status == "complete"
    assert item.audio_exists is False
    assert item.summary_line == "A ready summary."
