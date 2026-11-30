"""Tests for the English-source i18n layer, config persistence and path helpers."""

from __future__ import annotations

import os
from pathlib import Path
from string import Formatter

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402

from lectmate import paths  # noqa: E402
from lectmate.config import AppConfig  # noqa: E402
from lectmate.i18n import (  # noqa: E402
    _ZH_CN,
    LANGUAGE_CHOICES,
    get_language,
    set_language,
    tr,
    tr_for,
)


@pytest.fixture(autouse=True)
def _reset_language():
    set_language("en")
    yield
    set_language("en")


def _placeholders(template: str) -> set[str]:
    return {name for _, name, _, _ in Formatter().parse(template) if name}


def test_default_language_is_english_and_unknown_text_falls_back():
    assert get_language() == "en"
    assert tr("Ready") == "Ready"
    assert tr("$not-in-the-catalogue") == "$not-in-the-catalogue"
    assert LANGUAGE_CHOICES == {"en": "English", "zh_CN": "简体中文"}


def test_zh_cn_translation_and_format_kwargs():
    set_language("zh_CN")
    assert get_language() == "zh_CN"
    assert tr("Ready") == "就绪"
    assert tr("Server {host}", host="example.test") == "服务器 example.test"
    assert tr("Failed {name}: {message}", name="a.wav", message="boom") == "失败 a.wav：boom"
    assert tr("$unknown {value}", value=3) == "$unknown 3"


def test_tr_for_does_not_change_active_language():
    assert get_language() == "en"
    assert tr_for("zh_CN", "Language changed") == "语言已更改"
    assert get_language() == "en"


def test_set_language_rejects_unknown_codes():
    with pytest.raises(ValueError):
        set_language("fr")
    assert get_language() == "en"


def test_every_catalogue_entry_preserves_format_placeholders():
    for source, translated in _ZH_CN.items():
        assert source and translated, source
        assert _placeholders(source) == _placeholders(translated), source


def test_config_ui_language_defaults_validates_and_round_trips(tmp_path: Path):
    assert AppConfig().ui_language == "zh_CN"
    assert AppConfig.from_dict({"ui_language": "zh_CN"}).ui_language == "zh_CN"
    assert AppConfig.from_dict({"ui_language": "en"}).ui_language == "en"
    assert AppConfig.from_dict({"ui_language": "fr"}).ui_language == "zh_CN"
    assert AppConfig.from_dict({"ui_language": ""}).ui_language == "zh_CN"

    config = AppConfig()
    config.ui_language = "zh_CN"
    target = config.save(tmp_path / "config.json")
    assert AppConfig.load(target).ui_language == "zh_CN"


def test_paths_helpers_create_config_and_session_directories(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(paths, "documents_dir", lambda: tmp_path / "Documents")
    sessions = paths.ensure_sessions_dir()
    assert sessions == tmp_path / "Documents" / "LectMateDesktop" / "sessions"
    assert sessions.is_dir()

    monkeypatch.setattr(
        AppConfig, "config_path", staticmethod(lambda: tmp_path / "config" / "config.json")
    )
    config_dir = paths.ensure_config_dir()
    assert config_dir == tmp_path / "config"
    assert config_dir.is_dir()
