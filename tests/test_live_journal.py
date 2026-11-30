"""Streaming journal and WAV checkpoint tests."""

from __future__ import annotations

import json
import sys
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lectmate.audio import WavWriter  # noqa: E402
from lectmate.live_journal import LiveJournal  # noqa: E402
from lectmate.models import Sentence  # noqa: E402


def test_journal_writes_while_recording_and_finalizes(tmp_path: Path):
    path = tmp_path / "transcript.json"
    journal = LiveJournal(
        path,
        {
            "created_at": "2026-11-30T20:00:00",
            "language": "en",
            "scene": "VOICE_MEMO",
            "duration_ms": 0,
            "request_ids": [],
            "sentences": [],
            "status": "recording",
        },
        interval=0.05,
    )
    try:
        sentences = [Sentence("hello", 0, 0, 500)]
        journal.update(sentences, duration_ms=500, request_ids=["r1"])
        assert journal.flush(2.0)
        payload = json.loads(path.read_text(encoding="utf-8"))
        assert payload["status"] == "recording"
        assert payload["duration_ms"] == 500
        assert payload["request_ids"] == ["r1"]
        assert payload["sentences"][0] == {
            "sentence": "hello",
            "type": 0,
            "bg": 0,
            "ed": 500,
            "translate": None,
        }

        sentences.append(Sentence("world", 1, 500, 900))
        journal.update(
            sentences,
            duration_ms=900,
            request_ids=["r1", "r2"],
            status="complete",
        )
    finally:
        journal.close()
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["status"] == "complete"
    assert payload["duration_ms"] == 900
    assert [item["sentence"] for item in payload["sentences"]] == ["hello", "world"]
    assert not (tmp_path / "transcript.json.tmp").exists()


def test_wav_checkpoint_rewrites_playable_header(tmp_path: Path):
    path = tmp_path / "audio.wav"
    writer = WavWriter(path)
    try:
        writer.write(b"\x00\x00" * 1600)
        writer.checkpoint()
        with wave.open(str(path), "rb") as handle:
            assert handle.getnframes() == 1600
            assert handle.getframerate() == 16000
        writer.write(b"\x00\x00" * 800)
        writer.checkpoint()
        with wave.open(str(path), "rb") as handle:
            assert handle.getnframes() == 2400
    finally:
        writer.close()
    with wave.open(str(path), "rb") as handle:
        assert handle.getnframes() == 2400
