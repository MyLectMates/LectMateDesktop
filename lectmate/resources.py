"""Filesystem locations for bundled read-only resources.

The PyInstaller one-file build unpacks its payload into a temporary directory
reported by ``sys._MEIPASS``.  Source checkouts keep resources at the
repository root instead.  Everything here is side-effect free: importing this
module neither touches the filesystem nor constructs a Qt object.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from PySide6.QtGui import QIcon

ICON_RELATIVE_PATH = Path("assets") / "lectmate.ico"


def bundle_dir() -> Path:
    """Return the directory that contains bundled assets and package data."""
    meipass = getattr(sys, "_MEIPASS", None)
    if getattr(sys, "frozen", False) and meipass:
        return Path(meipass)
    return Path(__file__).resolve().parent.parent


def resource_path(relative: str | os.PathLike[str]) -> Path:
    """Resolve *relative* against :func:`bundle_dir` without touching disk."""
    return bundle_dir() / Path(relative)


def application_icon() -> QIcon:
    """Return a ``QIcon`` for the bundled application icon.

    PySide6 is imported lazily so non-GUI callers can use the path helpers.
    """
    from PySide6.QtGui import QIcon

    return QIcon(str(resource_path(ICON_RELATIVE_PATH)))
