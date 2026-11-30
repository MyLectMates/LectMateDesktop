"""File import / transcription queue page."""

from __future__ import annotations

import threading
import wave
from pathlib import Path

from PySide6.QtCore import QThread, Qt, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from lectmate.api import ApiClient
from lectmate.i18n import tr

from .widgets import (
    LANGUAGE_LABELS,
    Badge,
    TranscriptView,
    duration_limit_seconds,
    detach_worker,
    fill_combo,
    language_label,
)

AUDIO_FILTER = "Audio (*.wav *.mp3 *.m4a *.aac *.flac *.ogg *.opus *.wma);;All files (*.*)"


_DURATION_CACHE: dict[tuple[str, int, int], float | None] = {}


def probe_duration_seconds(path: str | Path) -> float | None:
    """Best-effort duration for local audio without blocking subprocesses.

    WAV is parsed with the standard library; MP3/M4A/AAC/FLAC/OGG/OPUS/WMA are
    read from their headers by ``mutagen``. Results are cached by
    ``(path, size, mtime)`` because the page probes the same file more than once.
    """
    file_path = Path(path)
    try:
        stat = file_path.stat()
    except OSError:
        return None
    key = (str(file_path), stat.st_size, stat.st_mtime_ns)
    if key in _DURATION_CACHE:
        return _DURATION_CACHE[key]

    duration: float | None = None
    if file_path.suffix.lower() == ".wav":
        try:
            with wave.open(str(file_path), "rb") as handle:
                frames = handle.getnframes()
                rate = handle.getframerate()
                if rate:
                    duration = frames / float(rate)
        except (wave.Error, OSError, EOFError):
            duration = None
    if duration is None:
        try:
            from mutagen import File as MutagenFile

            audio = MutagenFile(str(file_path))
            info = getattr(audio, "info", None)
            length = getattr(info, "length", None)
            if length:
                duration = float(length)
        except Exception:  # noqa: BLE001 - malformed/unsupported file
            duration = None

    _DURATION_CACHE[key] = duration
    return duration

class _TranscribeWorker(QThread):
    stage = Signal(str, float)
    succeeded = Signal(list)
    failed = Signal(str)

    def __init__(
        self,
        api: ApiClient,
        path: str,
        language: str,
        parent: QWidget | None = None,
        *,
        history_store=None,
    ) -> None:
        super().__init__(parent)
        self.api = api
        self.path = path
        self.language = language
        self.history_store = history_store
        self.request_id: str | None = None
        self.history_item_id: str | None = None
        self.history_error: str | None = None
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True
        self.requestInterruption()

    def _on_stage(self, stage: str, value: float) -> None:
        self.stage.emit(stage, float(value))

    def _should_cancel(self) -> bool:
        return self._cancelled or self.isInterruptionRequested()

    def _on_request_id(self, request_id: str) -> None:
        self.request_id = request_id

    def run(self) -> None:  # noqa: D401 - QThread API
        history_duration = 0
        if self.history_store is not None:
            try:
                duration = probe_duration_seconds(self.path)
                history_duration = int((duration or 0) * 1000)
                item = self.history_store.begin_file_import(
                    Path(self.path),
                    title=None,
                    language=self.language,
                    duration_ms=history_duration,
                )
                self.history_item_id = item.id
            except Exception as exc:  # noqa: BLE001 - copy failure must not stop transcription
                self.history_error = str(exc) or exc.__class__.__name__

        try:
            sentences = self.api.transcribe_file(
                self.path,
                self.language,
                on_stage=self._on_stage,
                should_cancel=self._should_cancel,
                on_request_id=self._on_request_id,
            )
        except Exception as exc:  # noqa: BLE001 - worker boundary
            if self.history_store is not None and self.history_item_id:
                try:
                    self.history_store.finalize_file_import(
                        self.history_item_id,
                        sentences=[],
                        duration_ms=history_duration,
                        request_ids=[self.request_id] if self.request_id else [],
                        status="failed",
                    )
                except Exception:
                    pass
            if not self._should_cancel():
                self.failed.emit(str(exc) or exc.__class__.__name__)
            return

        sentences = list(sentences or [])
        if self.history_store is not None and self.history_item_id:
            try:
                duration_ms = max(
                    (int(getattr(s, "ed", 0) or 0) for s in sentences),
                    default=history_duration,
                )
                self.history_store.finalize_file_import(
                    self.history_item_id,
                    sentences=sentences,
                    duration_ms=duration_ms,
                    request_ids=[self.request_id] if self.request_id else [],
                )
            except Exception as exc:  # noqa: BLE001 - keep the transcript usable
                self.history_error = str(exc) or exc.__class__.__name__
        if not self._should_cancel():
            self.succeeded.emit(sentences)

class FileTaskCard(QFrame):
    STAGES = {
        "prepare": "Preparing…",
        "upload": "Uploading…",
        "merge": "Merging…",
        "processing": "Transcribing…",
        "result": "Fetching result…",
    }

    retry_requested = Signal(object)
    remove_requested = Signal(object)
    summarize_requested = Signal(object)

    def __init__(self, path: str, config, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("card")
        self.path = path
        self.state = "queued"
        self.sentences: list = []
        self._build(config)

    def _build(self, config) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(8)

        top = QHBoxLayout()
        top.setSpacing(10)
        name = QLabel(Path(self.path).name)
        name.setObjectName("sectionTitle")
        name.setToolTip(self.path)
        top.addWidget(name, 1)
        self.language_combo = QComboBox()
        self.language_combo.setMinimumWidth(170)
        fill_combo(self.language_combo, LANGUAGE_LABELS, getattr(config, "lang", "en"))
        top.addWidget(self.language_combo)
        self.badge = Badge(tr("Queued"), "idle")
        top.addWidget(self.badge)
        self.remove_button = QPushButton(tr("Remove"))
        self.remove_button.setObjectName("ghost")
        self.remove_button.clicked.connect(lambda: self.remove_requested.emit(self))
        top.addWidget(self.remove_button)
        root.addLayout(top)

        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setTextVisible(False)
        root.addWidget(self.progress)

        info = QHBoxLayout()
        self.status_label = QLabel(tr("Waiting in queue"))
        self.status_label.setObjectName("muted")
        info.addWidget(self.status_label, 1)
        self.retry_button = QPushButton(tr("Retry"))
        self.retry_button.setObjectName("ghost")
        self.retry_button.hide()
        self.retry_button.clicked.connect(lambda: self.retry_requested.emit(self))
        info.addWidget(self.retry_button)
        self.toggle_button = QPushButton(tr("Show sentences"))
        self.toggle_button.setObjectName("ghost")
        self.toggle_button.hide()
        self.toggle_button.clicked.connect(self._toggle_table)
        info.addWidget(self.toggle_button)
        self.summarize_button = QPushButton(tr("Summarize"))
        self.summarize_button.hide()
        self.summarize_button.clicked.connect(lambda: self.summarize_requested.emit(self))
        info.addWidget(self.summarize_button)
        root.addLayout(info)

        self.error_label = QLabel("")
        self.error_label.setObjectName("errorBanner")
        self.error_label.setWordWrap(True)
        self.error_label.hide()
        root.addWidget(self.error_label)

        self.table = TranscriptView()
        self.table.setMinimumHeight(170)
        self.table.hide()
        root.addWidget(self.table)

    # -- state transitions ----------------------------------------------
    @property
    def language(self) -> str:
        return self.language_combo.currentData() or "en"

    def set_running(self) -> None:
        self.state = "running"
        self.badge.set_badge(tr("Running"), "info")
        self.status_label.setText(tr("Starting…"))
        self.language_combo.setEnabled(False)
        self.retry_button.hide()
        self.remove_button.setEnabled(True)

    def reset_for_retry(self) -> None:
        self.state = "queued"
        self.sentences = []
        self.badge.set_badge(tr("Queued"), "idle")
        self.status_label.setText(tr("Waiting in queue"))
        self.progress.setValue(0)
        self.error_label.clear()
        self.error_label.hide()
        self.table.clear_rows()
        self.table.hide()
        self.toggle_button.hide()
        self.summarize_button.hide()
        self.retry_button.hide()
        self.language_combo.setEnabled(True)
        self.remove_button.setEnabled(True)

    def add_stage(self, stage: str, value: float) -> None:
        if self.state != "running":
            self.state = "running"
        label = self.STAGES.get(stage, stage.title() if stage else "Working…")
        label = tr(label)
        fraction_value = float(value or 0.0)
        if fraction_value > 1.0:
            fraction_value /= 100.0
        fraction_value = min(1.0, max(0.0, fraction_value))
        percent = int(round(fraction_value * 100))
        if stage in ("upload", "processing") or 0 < percent < 100:
            label = f"{label} {percent}%"
        self.progress.setValue(max(self.progress.value(), min(100, percent)))
        self.status_label.setText(label)

    def set_success(self, sentences: list) -> None:
        self.state = "success"
        self.sentences = list(sentences or [])
        self.progress.setValue(100)
        self.badge.set_badge(tr("Done"), "ok")
        self.status_label.setText(tr("{count} sentences", count=len(self.sentences)))
        self.error_label.hide()
        self.retry_button.hide()
        self.remove_button.setEnabled(True)
        self.language_combo.setEnabled(False)
        self.table.set_sentences(self.sentences)
        if self.sentences:
            self.toggle_button.show()
            self.summarize_button.show()

    def set_failure(self, message: str) -> None:
        self.state = "failed"
        self.badge.set_badge(tr("Failed"), "error")
        self.status_label.setText(tr("Transcription failed"))
        self.error_label.setText(message)
        self.error_label.show()
        self.retry_button.show()
        self.language_combo.setEnabled(True)
        self.remove_button.setEnabled(True)

    def set_cancelled(self) -> None:
        self.state = "cancelled"
        self.badge.set_badge(tr("Cancelled"), "warn")
        self.status_label.setText(tr("Cancelled"))
        self.retry_button.show()
        self.language_combo.setEnabled(True)

    def _toggle_table(self) -> None:
        visible = not self.table.isVisible()
        self.table.setVisible(visible)
        self.toggle_button.setText(tr("Hide sentences") if visible else tr("Show sentences"))


class DropZone(QFrame):
    files_dropped = Signal(list)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("dropZone")
        self.setAcceptDrops(True)
        self.setMinimumHeight(96)

    def dragEnterEvent(self, event) -> None:  # noqa: N802 - Qt API
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
            self.setProperty("dragActive", True)
            self.style().unpolish(self)
            self.style().polish(self)

    def dragLeaveEvent(self, event) -> None:  # noqa: N802
        self.setProperty("dragActive", False)
        self.style().unpolish(self)
        self.style().polish(self)
        super().dragLeaveEvent(event)

    def dropEvent(self, event) -> None:  # noqa: N802
        self.setProperty("dragActive", False)
        self.style().unpolish(self)
        self.style().polish(self)
        paths = [url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()]
        if paths:
            self.files_dropped.emit(paths)
            event.acceptProposedAction()


class FilesPage(QWidget):
    status_message = Signal(str)
    summarize_requested = Signal(list, str, str)
    file_completed = Signal(str, list, str)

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
        self._cards: list[FileTaskCard] = []
        self._queue: list[FileTaskCard] = []
        self._active_card: FileTaskCard | None = None
        self._worker: _TranscribeWorker | None = None
        self._build()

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
        title = QLabel(tr("Transcribe files"))
        title.setObjectName("pageTitle")
        subtitle = QLabel(
            tr("Import audio, choose its language, and follow each stage to the result.")
        )
        subtitle.setObjectName("muted")
        title_box.addWidget(title)
        title_box.addWidget(subtitle)
        header.addLayout(title_box)
        header.addStretch(1)
        self.browse_button = QPushButton(tr("Choose files"))
        self.browse_button.setObjectName("primary")
        self.browse_button.clicked.connect(self.browse_files)
        header.addWidget(self.browse_button)
        root.addLayout(header)

        self.drop_zone = DropZone()
        drop_layout = QVBoxLayout(self.drop_zone)
        drop_layout.setContentsMargins(18, 16, 18, 16)
        drop_label = QLabel(tr("Drop audio files here"))
        drop_label.setObjectName("sectionTitle")
        drop_hint = QLabel(
            tr(
                "WAV, MP3, M4A, AAC, FLAC, OGG — duration limits: "
                "zh 4 h, en 3 h, ja/ko/es 1 h."
            )
        )
        drop_hint.setObjectName("muted")
        drop_hint.setWordWrap(True)
        drop_layout.addWidget(drop_label)
        drop_layout.addWidget(drop_hint)
        self.drop_zone.files_dropped.connect(self.add_files)
        root.addWidget(self.drop_zone)

        queue_header = QHBoxLayout()
        queue_title = QLabel(tr("Queue"))
        queue_title.setObjectName("sectionTitle")
        queue_header.addWidget(queue_title)
        queue_header.addStretch(1)
        self.queue_summary = QLabel("")
        self.queue_summary.setObjectName("muted")
        queue_header.addWidget(self.queue_summary)
        root.addLayout(queue_header)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        container = QWidget()
        container.setObjectName("scrollHost")
        self.queue_layout = QVBoxLayout(container)
        self.queue_layout.setContentsMargins(0, 0, 0, 0)
        self.queue_layout.setSpacing(10)
        self.queue_layout.addStretch(1)
        self.empty_label = QLabel(
            tr("No files yet. Choose or drop audio to start a transcription.")
        )
        self.empty_label.setObjectName("muted")
        self.empty_label.setAlignment(Qt.AlignCenter)
        self.empty_label.setMinimumHeight(80)
        self.queue_layout.insertWidget(0, self.empty_label)
        self.scroll.setWidget(container)
        root.addWidget(self.scroll, 1)

    # ------------------------------------------------------------------
    # Adding files
    # ------------------------------------------------------------------
    def browse_files(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(
            self, tr("Choose audio files"), "", tr(AUDIO_FILTER)
        )
        if paths:
            self.add_files(paths)

    def add_files(self, paths: list[str]) -> None:
        for raw in paths:
            path = Path(raw)
            if not path.is_file():
                self._warn(tr("Not a file: {path}", path=raw))
                continue
            card = FileTaskCard(str(path), self.config)
            limit = duration_limit_seconds(card.language)
            duration = probe_duration_seconds(path)
            if limit is not None and duration is not None and duration > limit:
                self._warn(
                    tr(
                        "{name} is {hours:.1f} h long; the limit for {language} is {limit} h.",
                        name=path.name,
                        hours=duration / 3600,
                        language=language_label(card.language),
                        limit=limit // 3600,
                    )
                )
                card.deleteLater()
                continue
            self._add_card(card)
        self._update_summary()

    def _add_card(self, card: FileTaskCard) -> None:
        card.retry_requested.connect(self._retry_card)
        card.remove_requested.connect(self._remove_card)
        card.summarize_requested.connect(self._summarize_card)
        self._cards.append(card)
        self._queue.append(card)
        self.queue_layout.insertWidget(self.queue_layout.count() - 1, card)
        self.empty_label.hide()
        self._start_next()

    def _warn(self, message: str) -> None:
        self.status_message.emit(message)
        QMessageBox.warning(self, tr("Cannot add file"), message)

    # ------------------------------------------------------------------
    # Queue driving
    # ------------------------------------------------------------------
    def _start_next(self) -> None:
        if self._worker is not None:
            return
        while self._queue:
            card = self._queue.pop(0)
            if card not in self._cards:
                continue
            limit = duration_limit_seconds(card.language)
            duration = probe_duration_seconds(card.path)
            if limit is not None and duration is not None and duration > limit:
                card.set_failure(
                    tr(
                        "File is {hours:.1f} h long; the limit for {language} is {limit} h.",
                        hours=duration / 3600,
                        language=language_label(card.language),
                        limit=limit // 3600,
                    )
                )
                self.status_message.emit(
                    tr("Skipped {name}: duration limit", name=Path(card.path).name)
                )
                continue
            card.reset_for_retry()
            card.set_running()
            self._active_card = card
            worker = _TranscribeWorker(
                self.api,
                card.path,
                card.language,
                self,
                history_store=self.history_store,
            )
            worker.stage.connect(card.add_stage)
            worker.succeeded.connect(lambda sentences, c=card: self._on_success(c, sentences))
            worker.failed.connect(lambda message, c=card: self._on_failure(c, message))
            worker.finished.connect(self._on_worker_finished)
            self._worker = worker
            self.status_message.emit(tr("Transcribing {name}", name=Path(card.path).name))
            worker.start()
            self._update_summary()
            return
        self._update_summary()

    def _on_success(self, card: FileTaskCard, sentences: list) -> None:
        card.set_success(sentences)
        self.status_message.emit(
            tr("Finished {name}: {count} sentences", name=Path(card.path).name, count=len(sentences))
        )
        worker = self._worker
        if worker is not None and getattr(worker, "history_error", None):
            self.status_message.emit(
                tr(
                    "Transcript saved, but the original audio could not be copied: {error}",
                    error=worker.history_error,
                )
            )
        request_id = getattr(worker, "request_id", None)
        if request_id:
            duration_ms = max((int(getattr(s, "ed", 0) or 0) for s in sentences), default=0)
            if not duration_ms:
                duration = probe_duration_seconds(card.path)
                duration_ms = int((duration or 0) * 1000)
            threading.Thread(
                target=self.api.report_asr_log,
                args=([request_id], list(sentences), card.language, duration_ms, "LONG_AUDIO"),
                daemon=True,
            ).start()
        self.file_completed.emit(Path(card.path).name, list(sentences), card.language)
        self._update_summary()

    def _on_failure(self, card: FileTaskCard, message: str) -> None:
        card.set_failure(message)
        self.status_message.emit(
            tr("Failed {name}: {message}", name=Path(card.path).name, message=message)
        )
        self._update_summary()

    def _on_worker_finished(self) -> None:
        worker = self._worker
        self._worker = None
        self._active_card = None
        if worker is not None:
            worker.deleteLater()
        self._start_next()

    def _retry_card(self, card: FileTaskCard) -> None:
        if card.state == "running":
            return
        card.reset_for_retry()
        if card not in self._queue:
            self._queue.append(card)
        self._start_next()
        self._update_summary()

    def _remove_card(self, card: FileTaskCard) -> None:
        if card is self._active_card and self._worker is not None:
            self._worker.cancel()
            card.set_cancelled()
        if card in self._queue:
            self._queue.remove(card)
        if card in self._cards:
            self._cards.remove(card)
            card.setParent(None)
            card.deleteLater()
        if not self._cards:
            self.empty_label.show()
        self._update_summary()

    def _summarize_card(self, card: FileTaskCard) -> None:
        if not card.sentences:
            return
        self.summarize_requested.emit(list(card.sentences), card.language, Path(card.path).name)

    def _update_summary(self) -> None:
        if not self._cards:
            self.queue_summary.setText("")
        else:
            done = sum(1 for c in self._cards if c.state == "success")
            running = 1 if self._worker is not None else 0
            waiting = sum(1 for c in self._cards if c.state == "queued")
            self.queue_summary.setText(
                tr(
                    "{done} done · {running} running · {waiting} waiting",
                    done=done,
                    running=running,
                    waiting=waiting,
                )
            )

    # ------------------------------------------------------------------
    # Teardown
    # ------------------------------------------------------------------
    def shutdown(self) -> None:
        """Cancel the active upload and discard pending queue work."""
        self._queue.clear()
        if self._worker is not None:
            worker = self._worker
            self._worker = None
            worker.cancel()
            detach_worker(worker)
        self._active_card = None
