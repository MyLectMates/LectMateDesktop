"""Application configuration persisted as JSON under the user profile.

The desktop client keeps the same public defaults as the Android build
(``references/08`` §1, §3, §5).  Only public constants are stored - no
credentials, tokens or derived signing keys belong here.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import uuid
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any

__all__ = [
    "AppConfig",
    "APP_NAME",
    "DEFAULT_MAIN_BASE_URL",
    "DEFAULT_AUDIO_BASE_URL",
    "DEFAULT_ASR_WS_URL",
    "DEFAULT_TRANSLATE_WS_URL",
    "DEFAULT_TIME_URL",
    "DEFAULT_KEYFROM",
    "DEFAULT_MODEL",
]

APP_NAME = "LectMateDesktop"

DEFAULT_MAIN_BASE_URL = "https://web.itranscribe.co"
DEFAULT_AUDIO_BASE_URL = "https://openapi-sg.youdao.com"
DEFAULT_ASR_WS_URL = "wss://openapi-sg.youdao.com/stream_asropenapi"
DEFAULT_TRANSLATE_WS_URL = "wss://inter.youdao.com/interds/ws/translate"
DEFAULT_TIME_URL = "https://interflow.youdao.com/api/time/now"
DEFAULT_KEYFROM = "classtranslate.2.4.2.android"
DEFAULT_MODEL = "Desktop"

SCENES = (
    "VOICE_MEMO",
    "GREAT_HALL",
    "GROUP_DISCUSSION",
    "CONFERENCE_CALL",
    "FACE_TO_FACE",
    "PODCAST",
)

AUDIO_SOURCES = ("mic", "system", "both")


def _new_imei() -> str:
    return str(uuid.uuid4())


def _default_config_dir() -> Path:
    if sys.platform.startswith("win"):
        appdata = os.environ.get("APPDATA")
        if appdata:
            return Path(appdata) / APP_NAME
        return Path.home() / "AppData" / "Roaming" / APP_NAME
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / APP_NAME
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg) if xdg else Path.home() / ".config"
    return base / APP_NAME


def _coerce_bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in ("1", "true", "yes", "on"):
            return True
        if lowered in ("0", "false", "no", "off", ""):
            return False
    return default


def _coerce_int(value: Any, default: int) -> int:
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


def _coerce_float(value: Any, default: float) -> float:
    if isinstance(value, bool):
        return float(value)
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value.strip())
        except (TypeError, ValueError):
            return default
    return default


def _coerce_str(value: Any, default: str) -> str:
    if value is None:
        return default
    return value if isinstance(value, str) else str(value)


@dataclass
class AppConfig:
    """User-editable settings plus generated device identity."""

    main_base_url: str = DEFAULT_MAIN_BASE_URL
    audio_base_url: str = DEFAULT_AUDIO_BASE_URL
    asr_ws_url: str = DEFAULT_ASR_WS_URL
    translate_ws_url: str = DEFAULT_TRANSLATE_WS_URL
    time_url: str = DEFAULT_TIME_URL
    keyfrom: str = DEFAULT_KEYFROM
    model: str = DEFAULT_MODEL
    imei: str = field(default_factory=_new_imei)
    lang: str = "en"
    target_lang: str = "zh-CN"
    translate_enabled: bool = False
    send_asr_log: bool = True
    scene: str = "VOICE_MEMO"
    audio_source: str = "mic"
    mic_device: str = ""
    system_device: str = ""
    ui_language: str = "zh_CN"
    time_offset_ms: int = 0
    request_timeout: float = 30.0
    poll_interval: float = 2.0

    # ---- persistence -------------------------------------------------
    @staticmethod
    def config_path() -> Path:
        """``%APPDATA%/LectMateDesktop/config.json`` on Windows."""
        return _default_config_dir() / "config.json"

    @classmethod
    def load(cls, path: str | os.PathLike[str] | None = None) -> "AppConfig":
        """Load settings, falling back to defaults for missing/corrupt data."""
        target = Path(path) if path is not None else cls.config_path()
        raw: dict[str, Any] = {}
        try:
            with target.open("r", encoding="utf-8") as handle:
                loaded = json.load(handle)
            if isinstance(loaded, dict):
                raw = loaded
        except (OSError, ValueError):
            raw = {}
        return cls.from_dict(raw)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "AppConfig":
        defaults = cls()
        if not isinstance(raw, dict):
            return defaults

        values: dict[str, Any] = {}
        for item in fields(cls):
            name = item.name
            if name not in raw or raw[name] is None:
                continue
            default = getattr(defaults, name)
            if isinstance(default, bool):
                values[name] = _coerce_bool(raw[name], default)
            elif isinstance(default, int):
                values[name] = _coerce_int(raw[name], default)
            elif isinstance(default, float):
                values[name] = _coerce_float(raw[name], default)
            else:
                values[name] = _coerce_str(raw[name], default)

        config = cls(**values)
        config._normalise()
        return config

    def _normalise(self) -> None:
        """Repair values that would break requests or the UI."""
        defaults = {
            "main_base_url": DEFAULT_MAIN_BASE_URL,
            "audio_base_url": DEFAULT_AUDIO_BASE_URL,
            "asr_ws_url": DEFAULT_ASR_WS_URL,
            "translate_ws_url": DEFAULT_TRANSLATE_WS_URL,
            "time_url": DEFAULT_TIME_URL,
        }
        for name, fallback in defaults.items():
            value = (getattr(self, name) or "").strip()
            setattr(self, name, value or fallback)
        self.main_base_url = self.main_base_url.rstrip("/")
        self.audio_base_url = self.audio_base_url.rstrip("/")
        self.asr_ws_url = self.asr_ws_url.strip()
        self.translate_ws_url = self.translate_ws_url.strip()
        self.time_url = self.time_url.strip() or DEFAULT_TIME_URL

        self.keyfrom = (self.keyfrom or "").strip() or DEFAULT_KEYFROM
        self.model = (self.model or "").strip() or DEFAULT_MODEL
        self.imei = (self.imei or "").strip() or _new_imei()

        self.lang = (self.lang or "").strip() or "en"
        self.target_lang = (self.target_lang or "").strip() or "zh-CN"
        self.scene = (self.scene or "").strip().upper()
        if self.scene not in SCENES:
            self.scene = "VOICE_MEMO"

        self.audio_source = (self.audio_source or "").strip().lower()
        if self.audio_source not in AUDIO_SOURCES:
            self.audio_source = "mic"
        self.mic_device = (self.mic_device or "").strip()
        self.system_device = (self.system_device or "").strip()

        self.ui_language = (self.ui_language or "").strip() or "zh_CN"
        if self.ui_language not in ("en", "zh_CN"):
            self.ui_language = "zh_CN"

        if self.request_timeout <= 0:
            self.request_timeout = 30.0
        if self.poll_interval <= 0:
            self.poll_interval = 2.0

    def save(self, path: str | os.PathLike[str] | None = None) -> Path:
        """Write the config atomically and return the file path."""
        # Directly constructed configs (tests, --lang, UI edits) must not
        # persist values that load() would immediately repair.
        self._normalise()
        target = Path(path) if path is not None else self.config_path()
        target.parent.mkdir(parents=True, exist_ok=True)
        payload = asdict(self)
        handle = tempfile.NamedTemporaryFile(
            "w",
            encoding="utf-8",
            dir=str(target.parent),
            prefix=target.name + ".",
            suffix=".tmp",
            delete=False,
        )
        try:
            with handle:
                json.dump(payload, handle, ensure_ascii=False, indent=2)
                handle.write("\n")
            os.replace(handle.name, target)
        except BaseException:
            try:
                os.unlink(handle.name)
            except OSError:
                pass
            raise
        return target

    # ---- convenience -------------------------------------------------
    @property
    def audio_language(self) -> str:
        """Alias used by API/UI code."""
        return self.lang

    @property
    def translate_language(self) -> str:
        return self.target_lang if self.translate_enabled else ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
