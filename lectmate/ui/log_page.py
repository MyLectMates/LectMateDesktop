"""Timestamped application log page, fed by :class:`LogBus`."""

from __future__ import annotations

from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from lectmate.i18n import tr

from .widgets import LogBus

LEVELS = ("ALL", "DEBUG", "INFO", "WARN", "ERROR")


class LogPage(QWidget):
    def __init__(self, log_bus: LogBus, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.log_bus = log_bus
        self._entries: list[tuple[str, str]] = []
        self._build()
        self.log_bus.entry.connect(self.append_line)
        existing = self.log_bus.text()
        if existing:
            for line in existing.splitlines():
                self.append_line(line)

    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(28, 24, 28, 20)
        root.setSpacing(14)

        header = QHBoxLayout()
        title_box = QVBoxLayout()
        title_box.setSpacing(2)
        title = QLabel(tr("Log"))
        title.setObjectName("pageTitle")
        subtitle = QLabel(tr("Request and WebSocket activity; signatures and salts are redacted."))
        subtitle.setObjectName("muted")
        title_box.addWidget(title)
        title_box.addWidget(subtitle)
        header.addLayout(title_box)
        header.addStretch(1)
        header.addWidget(QLabel(tr("Level")))
        self.filter_combo = QComboBox()
        for level in LEVELS:
            self.filter_combo.addItem(tr(level), level)
        header.addWidget(self.filter_combo)
        self.copy_button = QPushButton(tr("Copy"))
        self.copy_button.setObjectName("ghost")
        self.clear_button = QPushButton(tr("Clear"))
        self.clear_button.setObjectName("ghost")
        header.addWidget(self.copy_button)
        header.addWidget(self.clear_button)
        root.addLayout(header)

        self.view = QPlainTextEdit()
        self.view.setReadOnly(True)
        self.view.setMaximumBlockCount(LogBus.MAX_LINES)
        self.view.setLineWrapMode(QPlainTextEdit.NoWrap)
        self.view.setStyleSheet(
            'QPlainTextEdit { font-family: "Cascadia Mono", "Consolas", monospace;'
            " font-size: 12px; background: #12161c; }"
        )
        root.addWidget(self.view, 1)

        self.count_label = QLabel(tr("0 entries"))
        self.count_label.setObjectName("muted")
        root.addWidget(self.count_label)

        self.filter_combo.currentIndexChanged.connect(self._rerender)
        self.clear_button.clicked.connect(self.clear)
        self.copy_button.clicked.connect(self.copy_all)

    # ------------------------------------------------------------------
    def append_line(self, line: str) -> None:
        level = self._level_of(line)
        self._entries.append((level, line))
        if len(self._entries) > LogBus.MAX_LINES:
            del self._entries[: len(self._entries) - LogBus.MAX_LINES]
        if self._matches(level):
            self.view.appendPlainText(line)
        self._update_count()

    @staticmethod
    def _level_of(line: str) -> str:
        parts = line.split(maxsplit=2)
        if len(parts) >= 2:
            return parts[1].upper()
        return "INFO"

    def _matches(self, level: str) -> bool:
        selected = self.filter_combo.currentData() if hasattr(self, "filter_combo") else "ALL"
        return selected in (None, "ALL", level)

    def _rerender(self) -> None:
        self.view.clear()
        for level, line in self._entries:
            if self._matches(level):
                self.view.appendPlainText(line)
        self._update_count()

    def _update_count(self) -> None:
        total = len(self._entries)
        shown = sum(1 for level, _line in self._entries if self._matches(level))
        self.count_label.setText(tr("{shown} shown · {total} total", shown=shown, total=total))

    def clear(self) -> None:
        self._entries.clear()
        self.view.clear()
        self.log_bus.clear()
        self._update_count()

    def copy_all(self) -> None:
        shown = "\n".join(line for level, line in self._entries if self._matches(level))
        QGuiApplication.clipboard().setText(shown)

    def shutdown(self) -> None:
        try:
            self.log_bus.entry.disconnect(self.append_line)
        except (RuntimeError, TypeError):
            pass
