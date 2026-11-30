"""Model parsing and configuration persistence tests."""

from __future__ import annotations

import json
import sys
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lectmate.config import (  # noqa: E402
    AppConfig,
    DEFAULT_KEYFROM,
    DEFAULT_MAIN_BASE_URL,
    DEFAULT_MODEL,
)
from lectmate.models import (  # noqa: E402
    FileJob,
    KeyPoint,
    Sentence,
    SubPoint,
    Summary,
    SummaryJob,
)


# ---------------------------------------------------------------------------
# Sentence
# ---------------------------------------------------------------------------
def test_sentence_from_result_keeps_first_start_and_last_end():
    sentence = Sentence.from_result(
        {
            "sentence": "去上海。",
            "translate": "Go to Shanghai.",
            "status": 0,
            "word_timestamps": [100, 400],
            "word_timestamps_eds": [900, 2000],
            "words": ["去", "上海"],
            "partial": False,
        }
    )
    assert sentence.sentence == "去上海。"
    assert sentence.type == 0
    assert sentence.bg == 100
    assert sentence.ed == 2000
    assert sentence.translate is None  # server translations are discarded


def test_sentence_from_result_missing_timestamps():
    assert Sentence.from_result({"sentence": "x"}).bg == 0
    assert Sentence.from_result({"sentence": "x"}).ed == 0
    assert Sentence.from_result({"sentence": "x", "word_timestamps": None}).bg == 0


def test_sentence_serialisation_shapes():
    sentence = Sentence("hi", bg=10, ed=20, translate="你好")
    assert sentence.to_dict() == {
        "sentence": "hi",
        "b": 0,
        "bg": 10,
        "ed": 20,
        "translate": "你好",
    }
    assert sentence.to_summary_item() == {
        "sentence": "hi",
        "word_timestamps": [10],
        "word_timestamps_eds": [20],
        "translate": "你好",
    }
    untranslated = Sentence("hi", bg=0, ed=20)
    assert "translate" not in untranslated.to_summary_item()
    assert "translate" not in untranslated.to_dict()


def test_sentence_from_asr_applies_offset():
    sentence = Sentence.from_asr(
        {"sentence": "去上海。", "type": 0, "bg": 100, "ed": 900}, offset_ms=5_000
    )
    assert (sentence.bg, sentence.ed) == (5_100, 5_900)
    assert sentence.type == 0


# ---------------------------------------------------------------------------
# Summary
# ---------------------------------------------------------------------------
def test_summary_from_dict_parses_camel_case_tree():
    summary = Summary.from_dict(
        {
            "title": "Linear algebra",
            "keyPoints": [
                {
                    "keyPoint": "Matrix multiplication",
                    "subKeyPoints": [
                        {"subKeyPoint": "Dimensions", "detailedAnalysis": "rows x cols"}
                    ],
                }
            ],
            "conclusion": "Review inverses.",
        }
    )
    assert summary.title == "Linear algebra"
    assert summary.key_points == [
        KeyPoint(
            key_point="Matrix multiplication",
            sub_key_points=[SubPoint("Dimensions", "rows x cols")],
        )
    ]
    assert summary.conclusion == "Review inverses."
    assert summary.to_dict()["keyPoints"][0]["subKeyPoints"][0] == {
        "subKeyPoint": "Dimensions",
        "detailedAnalysis": "rows x cols",
    }


def test_summary_from_json_text_requires_object():
    assert Summary.from_json_text('{"title": "T"}').title == "T"
    with pytest.raises(ValueError):
        Summary.from_json_text("[]")


def test_summary_tolerates_null_sub_key_point():
    summary = Summary.from_dict(
        {
            "keyPoints": [
                {
                    "keyPoint": "Determinants",
                    "subKeyPoints": [
                        {"subKeyPoint": None, "detailedAnalysis": "explained"},
                    ],
                }
            ]
        }
    )
    sub_point = summary.key_points[0].sub_key_points[0]
    assert sub_point.sub_key_point == ""
    assert sub_point.detailed_analysis == "explained"


def test_summary_from_dict_tolerates_missing_fields():
    summary = Summary.from_dict({"title": None})
    assert summary.title == ""
    assert summary.key_points == []
    assert summary.conclusion == ""


# ---------------------------------------------------------------------------
# SummaryJob
# ---------------------------------------------------------------------------
def _payload(**overrides):
    payload = {
        "processId": "pid",
        "processStatus": "SUCCESS",
        "summarizeDestMap": {
            "default": {
                "processId": "pid",
                "summarizedText": json.dumps(
                    {"title": "T", "keyPoints": [], "conclusion": "C"}
                ),
                "createdAt": 1710000000000,
                "destKey": "default",
            }
        },
    }
    payload.update(overrides)
    return payload


def test_summary_job_parses_nested_summarized_text():
    job = SummaryJob.from_payload(_payload(), target_language="en", mode="SENTENCE")
    assert job.process_id == "pid"
    assert job.status == "SUCCESS"
    assert job.dest_key == "default"
    assert job.target_language == "en"
    assert job.mode == "SENTENCE"
    assert job.summary is not None
    assert job.summary.conclusion == "C"
    assert job.is_terminal


def test_summary_job_dest_key_defaults_to_first_entry():
    summary = json.dumps({"title": "", "keyPoints": [], "conclusion": ""})
    payload = _payload(
        summarizeDestMap={"custom": {"summarizedText": summary, "destKey": "custom"}}
    )
    job = SummaryJob.from_payload(payload)
    assert job.dest_key == "custom"
    assert job.summary is not None


def test_summary_job_missing_data_is_failure():
    job = SummaryJob.from_payload(None, target_language="en", mode="TRANSLATE")
    assert job.status == "FAILURE"
    assert job.process_id == ""
    assert job.summary is None


def test_summary_job_missing_process_id_is_failure():
    job = SummaryJob.from_payload({"processStatus": "SUCCESS"}, fallback_process_id="fb")
    assert job.status == "FAILURE"
    assert job.process_id == "fb"


def test_summary_job_generating_without_dest_map():
    job = SummaryJob.from_payload({"processId": "pid", "processStatus": "GENERATING"})
    assert job.status == "GENERATING"
    assert job.summary is None
    assert job.dest_key == ""
    assert not job.is_terminal


def test_summary_job_invalid_body_keeps_status_without_summary():
    payload = _payload()
    payload["summarizeDestMap"]["default"]["summarizedText"] = "not json"
    job = SummaryJob.from_payload(payload)
    assert job.status == "SUCCESS"
    assert job.summary is None


def test_summary_job_unknown_status_is_preserved():
    job = SummaryJob.from_payload({"processId": "pid", "processStatus": "weird"})
    assert job.status == "WEIRD"


# ---------------------------------------------------------------------------
# FileJob
# ---------------------------------------------------------------------------
def test_file_job_defaults_and_terminal_states():
    job = FileJob(request_id="rid", path="/tmp/a.wav")
    assert job.status == "prepare"
    assert job.progress == 0.0
    assert job.sentences == []
    assert job.error is None
    assert not job.finished
    job.status = "success"
    assert job.finished
    job.status = "failed"
    job.error = "boom"
    assert job.finished


# ---------------------------------------------------------------------------
# AppConfig defaults / persistence
# ---------------------------------------------------------------------------
def test_config_defaults_match_documented_values():
    config = AppConfig()
    assert config.main_base_url == "https://web.itranscribe.co"
    assert config.audio_base_url == "https://openapi-sg.youdao.com"
    assert config.asr_ws_url == "wss://openapi-sg.youdao.com/stream_asropenapi"
    assert config.translate_ws_url == "wss://inter.youdao.com/interds/ws/translate"
    assert config.time_url == "https://interflow.youdao.com/api/time/now"
    assert config.keyfrom == "classtranslate.2.4.2.android" == DEFAULT_KEYFROM
    assert config.model == "Desktop" == DEFAULT_MODEL
    assert config.main_base_url == DEFAULT_MAIN_BASE_URL
    assert config.lang == "en"
    assert config.target_lang == "zh-CN"
    assert config.translate_enabled is False
    assert config.send_asr_log is True
    assert config.scene == "VOICE_MEMO"
    assert config.time_offset_ms == 0
    assert config.request_timeout == 30.0
    assert config.poll_interval == 2.0
    uuid.UUID(config.imei)  # generated uuid4, not the Android IMEI


def test_config_path_is_appdata_lectmate_desktop():
    path = AppConfig.config_path()
    assert path.name == "config.json"
    assert path.parent.name == "LectMateDesktop"
    assert str(path).endswith(str(Path("LectMateDesktop") / "config.json"))


def test_config_round_trip(tmp_path: Path):
    target = tmp_path / "nested" / "config.json"
    config = AppConfig(
        lang="es",
        target_lang="en",
        translate_enabled=True,
        send_asr_log=False,
        scene="PODCAST",
        time_offset_ms=1234,
        poll_interval=0.5,
        imei="fixed-imei",
        model="ThinkPad",
    )
    saved = config.save(target)
    assert saved == target
    assert target.exists()

    loaded = AppConfig.load(target)
    assert loaded.to_dict() == config.to_dict()
    assert loaded.translate_language == "en"


def test_config_missing_file_returns_defaults(tmp_path: Path):
    loaded = AppConfig.load(tmp_path / "absent.json")
    assert loaded.lang == "en"
    uuid.UUID(loaded.imei)


def test_config_corrupt_file_returns_defaults(tmp_path: Path):
    target = tmp_path / "config.json"
    target.write_text("{not json", encoding="utf-8")
    loaded = AppConfig.load(target)
    assert loaded.main_base_url == DEFAULT_MAIN_BASE_URL
    uuid.UUID(loaded.imei)


def test_config_ignores_unknown_keys_and_coerces_types(tmp_path: Path):
    target = tmp_path / "config.json"
    target.write_text(
        json.dumps(
            {
                "lang": 42,
                "send_asr_log": "false",
                "translate_enabled": "true",
                "time_offset_ms": "77",
                "poll_interval": "0",
                "scene": "not-a-scene",
                "unknown_field": "ignored",
                "imei": "",
            }
        ),
        encoding="utf-8",
    )
    loaded = AppConfig.load(target)
    assert loaded.lang == "42"
    assert loaded.send_asr_log is False
    assert loaded.translate_enabled is True
    assert loaded.time_offset_ms == 77
    assert loaded.poll_interval == 2.0  # non-positive values fall back
    assert loaded.scene == "VOICE_MEMO"
    assert not hasattr(loaded, "unknown_field")
    uuid.UUID(loaded.imei)  # empty imei is regenerated


def test_config_translate_language_tracks_toggle():
    config = AppConfig(target_lang="ja")
    assert config.translate_language == ""
    config.translate_enabled = True
    assert config.translate_language == "ja"
    assert config.audio_language == "en"
