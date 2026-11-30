"""AI summary and keyword extraction page."""

from __future__ import annotations

import dataclasses
import html
import json
from PySide6.QtCore import QThread, Qt, Signal
from PySide6.QtGui import QGuiApplication, QStandardItemModel
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from lectmate.api import ApiClient
from lectmate.i18n import tr
from lectmate.models import Sentence

from .widgets import TRANSLATE_TARGETS, Card, detach_worker, fill_combo

KEYWORD_LANGUAGES = {"en", "es", "pt", "de"}


class _SummaryWorker(QThread):
    progress = Signal(float)
    done = Signal(object)
    failed = Signal(str)

    def __init__(self, api: ApiClient, sentences: list, target: str, mode: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.api = api
        self.sentences = sentences
        self.target = target
        self.mode = mode
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True
        self.requestInterruption()

    def _should_cancel(self) -> bool:
        return self._cancelled or self.isInterruptionRequested()

    def _on_progress(self, value: float) -> None:
        self.progress.emit(float(value))

    def run(self) -> None:  # noqa: D401
        try:
            job = self.api.submit_summary(self.sentences, self.target, self.mode)
            if self._should_cancel():
                return
            job = self.api.poll_summary(
                job.process_id,
                on_progress=self._on_progress,
                should_cancel=self._should_cancel,
            )
        except Exception as exc:  # noqa: BLE001 - worker boundary
            if not self._should_cancel():
                self.failed.emit(str(exc) or exc.__class__.__name__)
            return
        if not self._should_cancel():
            self.done.emit(job)


class _KeywordWorker(QThread):
    done = Signal(list)
    failed = Signal(str)

    def __init__(self, api: ApiClient, sentences: list, language: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.api = api
        self.sentences = sentences
        self.language = language
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True
        self.requestInterruption()

    def run(self) -> None:  # noqa: D401
        try:
            words = self.api.keywords(self.sentences, self.language)
        except Exception as exc:  # noqa: BLE001
            if not self._cancelled:
                self.failed.emit(str(exc) or exc.__class__.__name__)
            return
        if not self._cancelled:
            self.done.emit(list(words or []))


class SummaryPage(QWidget):
    status_message = Signal(str)
    history_updated = Signal(str)

    def __init__(
        self,
        api: ApiClient,
        config,
        parent: QWidget | None = None,
        *,
        history_store=None,
    ) -> None:
        super().__init__(parent)
        self.api = api
        self.config = config
        self.history_store = history_store
        self._live_sentences: list = []
        self._live_language = getattr(config, "lang", "en")
        self._files: dict[str, tuple[str, list, str]] = {}
        self._history_ids: dict[str, str] = {}
        self._history_item_id: str | None = None
        self._pending_history_id: str | None = None
        self._summary = None
        self._job = None
        self._summary_worker: _SummaryWorker | None = None
        self._keyword_worker: _KeywordWorker | None = None
        self._build()
        self._rebuild_sources()

    # ------------------------------------------------------------------
    # Construction
    # ------------------------------------------------------------------
    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(28, 24, 28, 20)
        root.setSpacing(16)

        header = QHBoxLayout()
        title_box = QVBoxLayout()
        title_box.setSpacing(2)
        title = QLabel(tr("AI summary"))
        title.setObjectName("pageTitle")
        subtitle = QLabel(
            tr("Generate a structured summary from a live session, a file, or pasted text.")
        )
        subtitle.setObjectName("muted")
        title_box.addWidget(title)
        title_box.addWidget(subtitle)
        header.addLayout(title_box)
        header.addStretch(1)
        root.addLayout(header)

        source_card = Card(tr("Source"))
        source_row = QHBoxLayout()
        source_row.setSpacing(12)
        source_row.addLayout(self._labeled(tr("Input"), "source_combo", 220))
        source_row.addLayout(self._labeled(tr("Target language"), "target_combo", 170))
        mode_box = QVBoxLayout()
        mode_box.setSpacing(4)
        mode_label = QLabel(tr("Mode"))
        mode_label.setObjectName("fieldLabel")
        self.mode_combo = QComboBox()
        self._mode_model = QStandardItemModel(self.mode_combo)
        self.mode_combo.setModel(self._mode_model)
        self.mode_combo.addItem(tr("Sentence"), "SENTENCE")
        self.mode_combo.addItem(tr("Translate"), "TRANSLATE")
        mode_box.addWidget(mode_label)
        mode_box.addWidget(self.mode_combo)
        source_row.addLayout(mode_box)
        source_row.addStretch(1)
        self.generate_button = QPushButton(tr("Generate summary"))
        self.generate_button.setObjectName("primary")
        self.cancel_button = QPushButton(tr("Cancel"))
        self.cancel_button.setEnabled(False)
        source_row.addWidget(self.generate_button)
        source_row.addWidget(self.cancel_button)
        source_card.body.addLayout(source_row)

        self.paste_edit = QPlainTextEdit()
        self.paste_edit.setPlaceholderText(tr("Paste transcript text, one sentence per line."))
        self.paste_edit.setMinimumHeight(110)
        self.paste_edit.hide()
        source_card.body.addWidget(self.paste_edit)

        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setTextVisible(False)
        self.progress.hide()
        source_card.body.addWidget(self.progress)

        self.error_label = QLabel("")
        self.error_label.setObjectName("errorBanner")
        self.error_label.setWordWrap(True)
        self.error_label.hide()
        source_card.body.addWidget(self.error_label)
        root.addWidget(source_card)

        result_card = Card(tr("Result"))
        self.result_view = QTextBrowser()
        self.result_view.setOpenExternalLinks(False)
        self.result_view.setMinimumHeight(200)
        result_card.body.addWidget(self.result_view, 1)
        copy_row = QHBoxLayout()
        copy_row.addStretch(1)
        self.copy_markdown_button = QPushButton(tr("Copy Markdown"))
        self.copy_markdown_button.setObjectName("ghost")
        self.copy_json_button = QPushButton(tr("Copy JSON"))
        self.copy_json_button.setObjectName("ghost")
        self.copy_markdown_button.clicked.connect(self.copy_markdown)
        self.copy_json_button.clicked.connect(self.copy_json)
        copy_row.addWidget(self.copy_markdown_button)
        copy_row.addWidget(self.copy_json_button)
        result_card.body.addLayout(copy_row)
        root.addWidget(result_card, 1)

        keyword_card = Card(tr("Keywords"))
        self.keyword_notice = QLabel("")
        self.keyword_notice.setObjectName("notice")
        self.keyword_notice.setWordWrap(True)
        self.keyword_notice.hide()
        keyword_card.body.addWidget(self.keyword_notice)
        chips_row = QHBoxLayout()
        self.keyword_button = QPushButton(tr("Extract keywords"))
        self.keyword_button.clicked.connect(self.extract_keywords)
        chips_row.addWidget(self.keyword_button)
        chips_row.addStretch(1)
        keyword_card.body.addLayout(chips_row)
        self.chips_host = QWidget()
        self.chips_layout = QVBoxLayout(self.chips_host)
        self.chips_layout.setContentsMargins(0, 0, 0, 0)
        self.chips_layout.setSpacing(8)
        keyword_card.body.addWidget(self.chips_host)
        root.addWidget(keyword_card)

        self.status_label = QLabel("")
        self.status_label.setObjectName("muted")
        root.addWidget(self.status_label)

        fill_combo(self.target_combo, TRANSLATE_TARGETS, getattr(self.config, "target_lang", "en"))
        self.source_combo.currentIndexChanged.connect(self._source_changed)
        self.generate_button.clicked.connect(self.generate)
        self.cancel_button.clicked.connect(self.cancel)
        self.paste_edit.textChanged.connect(self._refresh_generate_state)

    def _labeled(self, caption: str, attr: str, width: int) -> QVBoxLayout:
        box = QVBoxLayout()
        box.setSpacing(4)
        label = QLabel(caption)
        label.setObjectName("fieldLabel")
        combo = QComboBox()
        combo.setMinimumWidth(width)
        setattr(self, attr, combo)
        box.addWidget(label)
        box.addWidget(combo)
        return box

    # ------------------------------------------------------------------
    # Sources
    # ------------------------------------------------------------------
    def set_live_source(self, sentences: list, language: str) -> None:
        self._live_sentences = list(sentences or [])
        self._live_language = language or getattr(self.config, "lang", "en")
        self._rebuild_sources("live")
        count = len(self._live_sentences)
        self.status_message.emit(
            tr("Live session loaded into summary source ({count} sentences)", count=count)
        )

    def set_history_source(self, item) -> None:
        """Load a history item and remember it for summary persistence."""
        item_id = str(getattr(item, "id", "") or "")
        if not item_id:
            return
        key = f"history:{item_id}"
        sentences = list(getattr(item, "sentences", None) or [])
        language = str(getattr(item, "language", "") or getattr(self.config, "lang", "en"))
        title = str(getattr(item, "title", "") or item_id)
        self._files[key] = (tr("History: {title}", title=title), sentences, language)
        self._history_ids[key] = item_id
        self._rebuild_sources(key)
        self.status_message.emit(
            tr("History item loaded into summary source ({count} sentences)", count=len(sentences))
        )

    def add_file_source(
        self,
        label: str,
        sentences: list,
        language: str,
        key: str | None = None,
        *,
        select: bool = True,
    ) -> None:
        source_key = key or f"file:{label}"
        self._files[source_key] = (label, list(sentences or []), language)
        self._rebuild_sources(source_key if select else None)

    def clear_file_sources(self) -> None:
        self._files.clear()
        self._history_ids.clear()
        self._rebuild_sources()

    def _rebuild_sources(self, select: str | None = None) -> None:
        current = select or self.source_combo.currentData()
        self.source_combo.blockSignals(True)
        self.source_combo.clear()
        self.source_combo.addItem(tr("Active live session"), "live")
        for key, (label, sentences, _lang) in self._files.items():
            self.source_combo.addItem(
                tr("File: {label} ({count})", label=label, count=len(sentences)), key
            )
        self.source_combo.addItem(tr("Pasted text"), "pasted")
        index = self.source_combo.findData(current) if current else -1
        if index < 0:
            index = 0
        self.source_combo.setCurrentIndex(index)
        self.source_combo.blockSignals(False)
        self._source_changed()

    def _source_changed(self) -> None:
        data = self.source_combo.currentData()
        self._history_item_id = self._history_ids.get(data) if isinstance(data, str) else None
        self.paste_edit.setVisible(data == "pasted")
        self._refresh_mode()
        self._refresh_generate_state()

    def _resolve_sentences(self) -> tuple[list, str | None]:
        data = self.source_combo.currentData()
        if data == "live":
            return list(self._live_sentences), self._live_language
        if isinstance(data, str) and data in self._files:
            _label, sentences, language = self._files[data]
            return list(sentences), language
        if data == "pasted":
            return self._sentences_from_text(self.paste_edit.toPlainText()), None
        return [], None

    @staticmethod
    def _sentences_from_text(text: str) -> list:
        sentences = []
        for line in text.splitlines():
            line = line.strip()
            if line:
                sentences.append(Sentence(sentence=line))
        return sentences

    # ------------------------------------------------------------------
    # Mode / state
    # ------------------------------------------------------------------
    def _refresh_mode(self) -> None:
        sentences, _language = self._resolve_sentences()
        has_translation = any(getattr(s, "translate", None) for s in sentences)
        model = self.mode_combo.model()
        translate_item = model.item(1)
        if translate_item is not None:
            translate_item.setEnabled(has_translation)
        if not has_translation and self.mode_combo.currentData() == "TRANSLATE":
            self.mode_combo.setCurrentIndex(0)

    def _refresh_generate_state(self) -> None:
        sentences, _ = self._resolve_sentences()
        running = self._summary_worker is not None
        self.generate_button.setEnabled(bool(sentences) and not running)
        self.cancel_button.setEnabled(running)

    # ------------------------------------------------------------------
    # Generation
    # ------------------------------------------------------------------
    def generate(self) -> None:
        if self._summary_worker is not None:
            return
        sentences, _language = self._resolve_sentences()
        if not sentences:
            self._show_error(tr("There are no sentences in this source."))
            return
        mode = self.mode_combo.currentData() or "SENTENCE"
        if mode == "TRANSLATE" and not any(getattr(s, "translate", None) for s in sentences):
            mode = "SENTENCE"
        target = self.target_combo.currentData() or getattr(self.config, "target_lang", "en")
        self._pending_history_id = self._history_item_id
        self._clear_error()
        self.progress.setValue(0)
        self.progress.show()
        self.status_label.setText(tr("Submitting summary…"))
        worker = _SummaryWorker(self.api, sentences, target, mode, self)
        worker.progress.connect(self._on_progress)
        worker.done.connect(self._on_done)
        worker.failed.connect(self._on_failed)
        worker.finished.connect(self._on_worker_finished)
        self._summary_worker = worker
        self._refresh_generate_state()
        worker.start()

    def cancel(self) -> None:
        if self._summary_worker is not None:
            self._summary_worker.cancel()
            self.status_label.setText(tr("Cancelling…"))
        if self._keyword_worker is not None:
            self._keyword_worker.cancel()

    def _on_progress(self, value: float) -> None:
        percent = value * 100 if 0.0 <= value <= 1.0 else value
        self.progress.setValue(max(0, min(100, int(percent))))
        self.status_label.setText(tr("Generating summary…"))

    def _on_done(self, job) -> None:
        self._job = job
        self._summary = getattr(job, "summary", None)
        status = str(getattr(job, "status", "") or "")
        display_status = tr(status or "unknown")
        if self._summary is None:
            if status in ("FAILURE", "TIMEOUT"):
                self._show_error(tr("Summary generation failed ({status}).", status=display_status))
            else:
                self._show_error(tr("Summary finished without content."))
            self.status_label.setText(tr("Summary status: {status}", status=display_status))
            return
        self.progress.setValue(100)
        self.render_summary(self._summary)
        self._save_history_summary()
        self.status_label.setText(tr("Summary ready ({status})", status=display_status))
        self.status_message.emit(tr("AI summary generated"))

    def _on_failed(self, message: str) -> None:
        self._show_error(tr("Summary failed: {message}", message=message))
        self.status_label.setText(tr("Summary failed"))

    def _on_worker_finished(self) -> None:
        worker = self._summary_worker
        self._summary_worker = None
        self._pending_history_id = None
        if worker is not None:
            worker.deleteLater()
        self.progress.hide()
        self._refresh_generate_state()

    def _save_history_summary(self) -> None:
        item_id = self._pending_history_id
        if not item_id or self.history_store is None or self._summary is None:
            return
        text = self._summary_text(self._summary)
        try:
            self.history_store.update_summary(item_id, text)
        except Exception as exc:  # noqa: BLE001 - summary stays visible
            self._show_error(tr("Could not save the summary to history: {error}", error=exc))
            return
        self.history_updated.emit(item_id)
        self.status_message.emit(tr("Summary saved to history"))

    @staticmethod
    def _summary_text(summary) -> str:
        lines: list[str] = []
        title = getattr(summary, "title", "") or ""
        if title:
            lines.append(str(title))
        for number, point in enumerate(getattr(summary, "key_points", []) or [], start=1):
            lines.append(f"{number}. {getattr(point, 'key_point', '') or ''}".rstrip())
            for sub in getattr(point, "sub_key_points", []) or []:
                sub_text = getattr(sub, "sub_key_point", "") or ""
                if sub_text:
                    lines.append(f"   - {sub_text}")
                analysis = getattr(sub, "detailed_analysis", "") or ""
                if analysis:
                    lines.append(f"     {analysis}")
        conclusion = getattr(summary, "conclusion", "") or ""
        if conclusion:
            if lines:
                lines.append("")
            lines.append(str(conclusion))
        return "\n".join(lines)

    # ------------------------------------------------------------------
    # Rendering
    # ------------------------------------------------------------------
    def render_summary(self, summary) -> None:
        self._summary = summary
        parts: list[str] = []
        title = getattr(summary, "title", "") or ""
        if title:
            parts.append(f'<p style="font-size:18px; font-weight:600; margin-bottom:6px">{html.escape(title)}</p>')
        key_points = getattr(summary, "key_points", []) or []
        if key_points:
            parts.append(f'<p style="font-weight:600; color:#4fd1c5">{tr("Key Points")}</p>')
            for number, point in enumerate(key_points, start=1):
                point_text = html.escape(getattr(point, "key_point", "") or "")
                parts.append(f'<p style="margin-left:4px"><b>{number}.</b> {point_text}</p>')
                for sub_index, sub in enumerate(getattr(point, "sub_key_points", []) or []):
                    letter = chr(ord("a") + (sub_index % 26))
                    sub_text = html.escape(getattr(sub, "sub_key_point", "") or "")
                    parts.append(f'<p style="margin-left:26px">{letter}. {sub_text}</p>')
                    analysis = getattr(sub, "detailed_analysis", "") or ""
                    if analysis:
                        parts.append(
                            f'<p style="margin-left:44px; color:#8b96a8">{html.escape(analysis)}</p>'
                        )
        conclusion = getattr(summary, "conclusion", "") or ""
        if conclusion:
            parts.append(f'<p style="font-weight:600; color:#4fd1c5; margin-top:10px">{tr("Conclusion")}</p>')
            parts.append(f"<p>{html.escape(conclusion)}</p>")
        if not parts:
            parts.append(f'<p style="color:#8b96a8">{tr("The summary is empty.")}</p>')
        self.result_view.setHtml("".join(parts))

    # ------------------------------------------------------------------
    # Clipboard
    # ------------------------------------------------------------------
    def summary_markdown(self) -> str:
        summary = self._summary
        if summary is None:
            return ""
        lines: list[str] = []
        title = getattr(summary, "title", "") or ""
        if title:
            lines.append(f"# {title}")
            lines.append("")
        lines.append(tr("## Key Points"))
        for number, point in enumerate(getattr(summary, "key_points", []) or [], start=1):
            lines.append(f"{number}. {getattr(point, 'key_point', '')}")
            for sub_index, sub in enumerate(getattr(point, "sub_key_points", []) or []):
                letter = chr(ord("a") + (sub_index % 26))
                lines.append(f"   {letter}. {getattr(sub, 'sub_key_point', '')}")
                analysis = getattr(sub, "detailed_analysis", "") or ""
                if analysis:
                    lines.append(f"      {analysis}")
        lines.append("")
        lines.append(tr("## Conclusion"))
        lines.append(getattr(summary, "conclusion", "") or "")
        return "\n".join(lines)

    def summary_json(self) -> str:
        if self._summary is None:
            return "{}"
        if dataclasses.is_dataclass(self._summary):
            payload = dataclasses.asdict(self._summary)
        else:
            payload = {
                "title": getattr(self._summary, "title", ""),
                "key_points": [
                    {
                        "key_point": getattr(point, "key_point", ""),
                        "sub_key_points": [
                            {
                                "sub_key_point": getattr(sub, "sub_key_point", ""),
                                "detailed_analysis": getattr(sub, "detailed_analysis", ""),
                            }
                            for sub in getattr(point, "sub_key_points", []) or []
                        ],
                    }
                    for point in getattr(self._summary, "key_points", []) or []
                ],
                "conclusion": getattr(self._summary, "conclusion", ""),
            }
        return json.dumps(payload, ensure_ascii=False, indent=2)

    def copy_markdown(self) -> None:
        text = self.summary_markdown()
        if text:
            QGuiApplication.clipboard().setText(text)
            self.status_message.emit(tr("Summary copied as Markdown"))

    def copy_json(self) -> None:
        text = self.summary_json()
        if text and text != "{}":
            QGuiApplication.clipboard().setText(text)
            self.status_message.emit(tr("Summary copied as JSON"))

    # ------------------------------------------------------------------
    # Keywords
    # ------------------------------------------------------------------
    def extract_keywords(self) -> None:
        if self._keyword_worker is not None:
            return
        sentences, language = self._resolve_sentences()
        if not sentences:
            self._show_error(tr("There are no sentences in this source."))
            return
        if not language:
            self._show_keyword_notice(
                tr(
                    "Keyword extraction needs a language; use a live session or "
                    "file source instead of pasted text."
                )
            )
            return
        base = language.split("-")[0].lower()
        if base not in KEYWORD_LANGUAGES:
            self._show_keyword_notice(
                tr(
                    "Keywords are only supported for English, Spanish, Portuguese and German "
                    "(source language: {language}).",
                    language=language,
                )
            )
            return
        self._clear_error()
        self.keyword_notice.hide()
        self.keyword_button.setEnabled(False)
        self.keyword_button.setText(tr("Extracting…"))
        worker = _KeywordWorker(self.api, sentences, base, self)
        worker.done.connect(self._on_keywords)
        worker.failed.connect(self._on_keywords_failed)
        worker.finished.connect(self._on_keyword_worker_finished)
        self._keyword_worker = worker
        worker.start()

    def _on_keywords(self, words: list) -> None:
        self._render_chips(words)
        if not words:
            self._show_keyword_notice(tr("No keywords were returned for this transcript."))
        else:
            self.status_message.emit(tr("Extracted {count} keywords", count=len(words)))

    def _on_keywords_failed(self, message: str) -> None:
        self._show_keyword_notice(tr("Keyword extraction failed: {message}", message=message))

    def _on_keyword_worker_finished(self) -> None:
        worker = self._keyword_worker
        self._keyword_worker = None
        if worker is not None:
            worker.deleteLater()
        self.keyword_button.setEnabled(True)
        self.keyword_button.setText(tr("Extract keywords"))

    def _render_chips(self, words: list) -> None:
        self._clear_layout(self.chips_layout)
        rows: list[QHBoxLayout] = []
        row: QHBoxLayout | None = None
        for index, word in enumerate(words):
            if index % 4 == 0:
                row = QHBoxLayout()
                row.setSpacing(8)
                rows.append(row)
                self.chips_layout.addLayout(row)
            chip = QPushButton(str(word))
            chip.setObjectName("chip")
            chip.setCursor(Qt.PointingHandCursor)
            chip.setToolTip(tr("Click to copy"))
            chip.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
            chip.clicked.connect(lambda _checked=False, value=str(word): self._copy_keyword(value))
            row.addWidget(chip)
        for chip_row in rows:
            chip_row.addStretch(1)
        self.chips_layout.invalidate()
        self.chips_host.updateGeometry()
        if words:
            self.keyword_notice.hide()

    @staticmethod
    def _clear_layout(layout) -> None:
        while layout.count():
            item = layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
            child = item.layout()
            if child is not None:
                SummaryPage._clear_layout(child)
                child.deleteLater()

    def _copy_keyword(self, word: str) -> None:
        QGuiApplication.clipboard().setText(word)
        self.status_message.emit(tr("Copied keyword: {word}", word=word))

    def _show_keyword_notice(self, message: str) -> None:
        self.keyword_notice.setText(message)
        self.keyword_notice.show()
        self.status_message.emit(message)

    # ------------------------------------------------------------------
    # Errors / teardown
    # ------------------------------------------------------------------
    def _show_error(self, message: str) -> None:
        self.error_label.setText(message)
        self.error_label.show()
        self.status_message.emit(message)

    def _clear_error(self) -> None:
        self.error_label.clear()
        self.error_label.hide()

    def shutdown(self) -> None:
        for worker in (self._summary_worker, self._keyword_worker):
            if worker is not None:
                worker.cancel()
                detach_worker(worker)
        self._summary_worker = None
        self._keyword_worker = None
