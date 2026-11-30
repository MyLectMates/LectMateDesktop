"""Shared widgets, small helpers and the in-process log bus.

Only presentation helpers live here; no network or audio work.
"""

from __future__ import annotations

import re
import threading
import time
from datetime import datetime
from typing import Iterable, Sequence

from PySide6.QtCore import QObject, QThread, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QSizePolicy,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from lectmate.i18n import tr

# ---------------------------------------------------------------------------
# Formatting helpers
# ---------------------------------------------------------------------------

LANGUAGE_LABELS: tuple[tuple[str, str], ...] = (
    ("zh-CHS", "Chinese (Simplified)"),
    ("en", "English"),
    ("ja", "Japanese"),
    ("ko", "Korean"),
    ("es", "Spanish"),
    ("fr", "French"),
    ("de", "German"),
    ("pt", "Portuguese"),
    ("ru", "Russian"),
    ("ar", "Arabic"),
)

TRANSLATE_TARGETS: tuple[tuple[str, str], ...] = (
    ("en", "English"),
    ("zh-CN", "Chinese (Simplified)"),
    ("es", "Spanish"),
    ("ja", "Japanese"),
    ("ko", "Korean"),
    ("fr", "French"),
    ("de", "German"),
    ("pt", "Portuguese"),
    ("ru", "Russian"),
    ("ar", "Arabic"),
)

SCENES: tuple[tuple[str, str], ...] = (
    ("VOICE_MEMO", "Voice Memo"),
    ("GREAT_HALL", "Great Hall"),
    ("GROUP_DISCUSSION", "Group Discussion"),
    ("CONFERENCE_CALL", "Conference Call"),
    ("FACE_TO_FACE", "Face-to-Face Interview"),
    ("PODCAST", "Podcast"),
)

DURATION_LIMITS_SECONDS: dict[str, int] = {
    "zh-CHS": 4 * 3600,
    "en": 3 * 3600,
    "ja": 1 * 3600,
    "ko": 1 * 3600,
    "es": 1 * 3600,
}


def language_label(code: str) -> str:
    for value, label in LANGUAGE_LABELS:
        if value == code:
            return tr(label)
    return code or tr("Unknown")


def format_timestamp(ms: int) -> str:
    """Render milliseconds as mm:ss (or h:mm:ss when an hour or longer)."""
    try:
        seconds = max(0, int(ms) // 1000)
    except (TypeError, ValueError):
        seconds = 0
    hours, rem = divmod(seconds, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def format_range(bg: int, ed: int) -> str:
    start = format_timestamp(bg)
    if ed and ed > bg:
        return f"{start} – {format_timestamp(ed)}"
    return start


def duration_limit_seconds(language: str) -> int | None:
    """File length ceiling for a language, or None when it cannot be checked."""
    base = (language or "").split("-")[0].lower()
    if language in DURATION_LIMITS_SECONDS:
        return DURATION_LIMITS_SECONDS[language]
    if base == "zh":
        return DURATION_LIMITS_SECONDS["zh-CHS"]
    return DURATION_LIMITS_SECONDS.get(base)


# ---------------------------------------------------------------------------
# Log bus
# ---------------------------------------------------------------------------

_REDACT_PATTERNS = (
    re.compile(r"(?i)\b(sign|salt)(\s*[=:]\s*)([^&\s\"',}]+)"),
    re.compile(r"(?i)\"(sign|salt)\"\s*:\s*\"([^\"]*)\""),
)


def redact_secrets(message: str) -> str:
    """Mask signature/salt values anywhere in a log line."""
    text = _REDACT_PATTERNS[0].sub(lambda m: f"{m.group(1)}{m.group(2)}***", message)
    text = _REDACT_PATTERNS[1].sub(lambda m: f'"{m.group(1)}": "***"', text)
    return text


class LogBus(QObject):
    """Collects log records and re-emits them as formatted, redacted lines.

    Instances are callable so they can be handed to ``ApiClient(log_sink=...)``.
    Both ``log("INFO", "text")`` and ``log("text")`` styles are accepted.
    """

    entry = Signal(str)

    MAX_LINES = 5000

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._lines: list[str] = []
        self._lock = threading.Lock()

    # -- producer side ---------------------------------------------------
    def log(self, level: str, message: str) -> str:
        stamp = datetime.now().strftime("%H:%M:%S")
        level_text = (level or "info").upper()[:5]
        line = f"{stamp} {level_text:<5} {redact_secrets(str(message))}"
        with self._lock:
            self._lines.append(line)
            if len(self._lines) > self.MAX_LINES:
                del self._lines[: len(self._lines) - self.MAX_LINES]
        self.entry.emit(line)
        return line

    def __call__(self, *args, **kwargs) -> None:
        level = kwargs.get("level", "INFO")
        if len(args) >= 2:
            level = str(args[0])
            message = " ".join(str(a) for a in args[1:])
        elif len(args) == 1:
            message = str(args[0])
        else:
            message = str(kwargs.get("message", ""))
        self.log(level, message)

    # -- consumer side ---------------------------------------------------
    def text(self) -> str:
        with self._lock:
            return "\n".join(self._lines)

    def clear(self) -> None:
        with self._lock:
            self._lines.clear()


# ---------------------------------------------------------------------------
# Small presentational widgets
# ---------------------------------------------------------------------------


class Card(QFrame):
    """Rounded surface with an optional header and a body layout."""

    def __init__(
        self,
        title: str | None = None,
        subtitle: str | None = None,
        parent: QWidget | None = None,
        *,
        alt: bool = False,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("cardAlt" if alt else "card")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(18, 16, 18, 16)
        outer.setSpacing(12)
        self.header = QHBoxLayout()
        self.header.setSpacing(10)
        self.title_label: QLabel | None = None
        if title:
            self.title_label = QLabel(title)
            self.title_label.setObjectName("sectionTitle")
            self.header.addWidget(self.title_label)
            self.header.addStretch(1)
            outer.addLayout(self.header)
        if subtitle:
            sub = QLabel(subtitle)
            sub.setObjectName("muted")
            sub.setWordWrap(True)
            outer.addWidget(sub)
        self.body = QVBoxLayout()
        self.body.setSpacing(10)
        outer.addLayout(self.body, 1)


class Badge(QLabel):
    """Compact state pill; tone controls colour via dynamic properties."""

    TONES = {
        "idle": ("#8b96a8", "#1f2530", "#2c3542"),
        "info": ("#9adfd6", "#172a28", "#2f534e"),
        "ok": ("#8ef0b5", "#173026", "#2d5a44"),
        "warn": ("#f7cf8b", "#332916", "#6b5526"),
        "error": ("#ffc2c2", "#3a2024", "#7a343c"),
    }

    def __init__(self, text: str = "", tone: str = "idle", parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self.setAlignment(Qt.AlignCenter)
        self.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
        self.set_badge(text, tone)

    def set_badge(self, text: str, tone: str = "idle") -> None:
        fg, bg, border = self.TONES.get(tone, self.TONES["idle"])
        self.setText(text)
        self.setStyleSheet(
            "QLabel {"
            f" color: {fg}; background: {bg}; border: 1px solid {border};"
            " border-radius: 10px; padding: 3px 10px; font-size: 11px;"
            " font-weight: 600; }"
        )


class Dot(QLabel):
    """Tiny status lamp used in the window status bar."""

    COLORS = {"ok": "#63d19a", "warn": "#f2b45c", "err": "#ef6b6b", "idle": "#4a5463"}

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(8, 8)
        self.set_status("idle")

    def set_status(self, status: str) -> None:
        color = self.COLORS.get(status, self.COLORS["idle"])
        self.setStyleSheet(f"background: {color}; border-radius: 4px;")


class LevelMeter(QWidget):
    """Flat input-level bar (0.0 – 1.0)."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._level = 0.0
        self.setMinimumHeight(10)
        self.setMinimumWidth(120)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def set_level(self, level: float) -> None:
        try:
            value = float(level)
        except (TypeError, ValueError):
            value = 0.0
        self._level = min(1.0, max(0.0, value))
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt API
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        rect = self.rect().adjusted(0, 3, 0, -3)
        bg = QColor("#12161c")
        painter.setBrush(bg)
        painter.setPen(QColor("#2c3542"))
        painter.drawRoundedRect(rect, 4, 4)
        if self._level > 0:
            fill = rect.adjusted(1, 1, -1, -1)
            fill.setWidth(max(2, int(fill.width() * self._level)))
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor("#4fd1c5"))
            painter.drawRoundedRect(fill, 3, 3)
        painter.end()


class EmptyState(QLabel):
    def __init__(self, text: str, parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self.setAlignment(Qt.AlignCenter)
        self.setWordWrap(True)
        self.setObjectName("muted")
        self.setMinimumHeight(80)


class Divider(QFrame):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("divider")


# ---------------------------------------------------------------------------
# Transcript table
# ---------------------------------------------------------------------------


class TranscriptView(QTableWidget):
    """Timestamp / original / translation table with partial-row support.

    Rows map one-to-one with the sentence list the page accumulates, so a
    translation callback carrying an index can update the right row.
    """

    COL_TIME = 0
    COL_TEXT = 1
    COL_TRANSLATE = 2

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(0, 3, parent)
        self.setHorizontalHeaderLabels([tr("Time"), tr("Transcript"), tr("Translation")])
        self.verticalHeader().setVisible(False)
        self.verticalHeader().setDefaultSectionSize(34)
        self.setShowGrid(False)
        self.setAlternatingRowColors(False)
        self.setEditTriggers(QTableWidget.NoEditTriggers)
        self.setSelectionBehavior(QTableWidget.SelectRows)
        self.setSelectionMode(QTableWidget.SingleSelection)
        self.setWordWrap(True)
        self.setTextElideMode(Qt.ElideRight)
        header = self.horizontalHeader()
        header.setSectionResizeMode(self.COL_TIME, QHeaderView.Fixed)
        header.setSectionResizeMode(self.COL_TEXT, QHeaderView.Stretch)
        header.setSectionResizeMode(self.COL_TRANSLATE, QHeaderView.Stretch)
        self.setColumnWidth(self.COL_TIME, 132)
        self._has_partial_row = False
        self._mono = QFont("Cascadia Mono", 9)

    # -- row helpers -----------------------------------------------------
    def _make_item(self, text: str, *, mono: bool = False, partial: bool = False) -> QTableWidgetItem:
        item = QTableWidgetItem(text)
        if mono:
            item.setFont(self._mono)
        if partial:
            font = item.font()
            font.setItalic(True)
            item.setFont(font)
            item.setForeground(QColor("#f2b45c"))
            item.setBackground(QColor("#241f16"))
        return item

    def _write_row(self, row: int, sentence, partial: bool) -> None:
        self.setItem(row, self.COL_TIME, self._make_item(format_range(sentence.bg, sentence.ed), mono=True, partial=partial))
        self.setItem(row, self.COL_TEXT, self._make_item(sentence.sentence or "", partial=partial))
        translate = getattr(sentence, "translate", None) or ""
        self.setItem(row, self.COL_TRANSLATE, self._make_item(translate, partial=partial))

    def _append_row(self, sentence, partial: bool) -> int:
        row = self.rowCount()
        self.insertRow(row)
        self._write_row(row, sentence, partial)
        return row

    # -- public API ------------------------------------------------------
    def append_sentence(self, sentence) -> None:
        is_partial = getattr(sentence, "type", 0) == 1
        if self._has_partial_row and self.rowCount():
            row = self.rowCount() - 1
            self._write_row(row, sentence, is_partial)
            self._has_partial_row = is_partial
            self.scrollToBottom()
            return
        self._append_row(sentence, is_partial)
        self._has_partial_row = is_partial
        self.scrollToBottom()

    def update_translation(self, index: int, text: str) -> None:
        if 0 <= index < self.rowCount():
            item = self.item(index, self.COL_TRANSLATE)
            if item is None:
                item = QTableWidgetItem("")
                self.setItem(index, self.COL_TRANSLATE, item)
            item.setText(text or "")

    def set_sentences(self, sentences: Sequence) -> None:
        self.setRowCount(0)
        self._has_partial_row = False
        for sentence in sentences:
            is_partial = getattr(sentence, "type", 0) == 1
            if self._has_partial_row and self.rowCount():
                self._write_row(self.rowCount() - 1, sentence, is_partial)
                self._has_partial_row = is_partial
            else:
                self._append_row(sentence, is_partial)
                self._has_partial_row = is_partial
        if self.rowCount():
            self.scrollToBottom()

    def plain_text(self) -> str:
        lines: list[str] = []
        for row in range(self.rowCount()):
            text_item = self.item(row, self.COL_TEXT)
            if text_item and text_item.text():
                lines.append(text_item.text())
        return "\n".join(lines)

    def clear_rows(self) -> None:
        self.setRowCount(0)
        self._has_partial_row = False


_DETACHED_WORKERS: set[QThread] = set()


def detach_worker(worker: QThread) -> None:
    """Keep a still-running QThread alive after its page is destroyed.

    ``shutdown`` waits briefly; if a blocking request has not returned yet the
    worker is re-parented and retained until its ``finished`` signal arrives,
    avoiding ``QThread: Destroyed while thread is still running``.
    """
    worker.setParent(None)
    _DETACHED_WORKERS.add(worker)

    def _release() -> None:
        _DETACHED_WORKERS.discard(worker)
        worker.deleteLater()

    worker.finished.connect(_release)


def fill_combo(combo, options: Iterable[tuple[str, str]], current: str | None = None) -> None:
    """Populate a QComboBox with (data, label) pairs and select ``current``."""
    combo.clear()
    for value, label in options:
        combo.addItem(tr(label), value)
    if current is not None:
        index = combo.findData(current)
        if index >= 0:
            combo.setCurrentIndex(index)


def hline() -> Divider:
    return Divider()


def timestamp_name() -> str:
    return time.strftime("%Y%m%d-%H%M%S")


def short_json_preview(value: str, limit: int = 140) -> str:
    text = " ".join(str(value).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"
