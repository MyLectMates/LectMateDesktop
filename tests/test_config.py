"""Configuration round-trip and audio source normalisation tests."""

from __future__ import annotations

import json

from lectmate.config import AUDIO_SOURCES, AppConfig


def test_audio_defaults():
    config = AppConfig()
    assert config.audio_source == "mic"
    assert config.mic_device == ""
    assert config.system_device == ""


def test_legacy_config_defaults_to_microphone(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(
        json.dumps(
            {
                "main_base_url": "https://example.test",
                "lang": "ja",
                "scene": "PODCAST",
                "ui_language": "en",
            }
        ),
        encoding="utf-8",
    )

    config = AppConfig.load(path)

    assert config.lang == "ja"
    assert config.scene == "PODCAST"
    assert config.audio_source == "mic"
    assert config.mic_device == ""
    assert config.system_device == ""


def test_missing_audio_keys_fall_back_to_defaults(tmp_path):
    config = AppConfig.load(tmp_path / "does-not-exist.json")
    assert config.audio_source == "mic"
    assert config.mic_device == ""
    assert config.system_device == ""


def test_audio_source_normalisation():
    bad = AppConfig.from_dict(
        {
            "audio_source": "speaker",
            "mic_device": "  mic-id  ",
            "system_device": "  speaker-id  ",
        }
    )
    assert bad.audio_source == "mic"
    assert bad.mic_device == "mic-id"
    assert bad.system_device == "speaker-id"

    for source in AUDIO_SOURCES:
        config = AppConfig.from_dict({"audio_source": f"  {source.upper()}  "})
        assert config.audio_source == source

    blank = AppConfig.from_dict(
        {"audio_source": "", "mic_device": None, "system_device": "   "}
    )
    assert blank.audio_source == "mic"
    assert blank.mic_device == ""
    assert blank.system_device == ""


def test_save_normalises_directly_constructed_config(tmp_path):
    path = tmp_path / "config.json"
    config = AppConfig(audio_source=" Speaker ", mic_device="  mic-id  ")

    config.save(path)

    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["audio_source"] == "mic"
    assert payload["mic_device"] == "mic-id"


def test_audio_fields_round_trip(tmp_path):
    path = tmp_path / "config.json"
    config = AppConfig(
        audio_source="both",
        mic_device="mic-42",
        system_device="speakers-7",
    )

    saved = config.save(path)
    assert saved == path

    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["audio_source"] == "both"
    assert payload["mic_device"] == "mic-42"
    assert payload["system_device"] == "speakers-7"

    loaded = AppConfig.load(path)
    assert loaded.audio_source == "both"
    assert loaded.mic_device == "mic-42"
    assert loaded.system_device == "speakers-7"
