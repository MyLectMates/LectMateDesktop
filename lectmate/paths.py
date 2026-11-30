"""Filesystem locations used by the desktop application."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QStandardPaths

__all__ = [
    "config_dir",
    "documents_dir",
    "ensure_config_dir",
    "ensure_sessions_dir",
    "sessions_root",
]

APP_NAME = "LectMateDesktop"
_SESSION_SUBPATH = Path(APP_NAME) / "sessions"


def documents_dir() -> Path:
    """Return the user's Documents directory, falling back to ``~/Documents``."""
    base = QStandardPaths.writableLocation(QStandardPaths.DocumentsLocation)
    return Path(base) if base else Path.home() / "Documents"


def sessions_root() -> Path:
    """Return ``Documents/LectMateDesktop/sessions``."""
    return documents_dir() / _SESSION_SUBPATH


def ensure_sessions_dir() -> Path:
    """Create and return the session storage root."""
    root = sessions_root()
    root.mkdir(parents=True, exist_ok=True)
    return root


def config_dir() -> Path:
    """Return the directory that holds the default ``config.json``."""
    from lectmate.config import AppConfig

    return AppConfig.config_path().parent


def ensure_config_dir() -> Path:
    """Create and return the default configuration directory."""
    directory = config_dir()
    directory.mkdir(parents=True, exist_ok=True)
    return directory
