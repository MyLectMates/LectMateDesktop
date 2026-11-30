"""History page: list saved recordings and imported files."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from lectmate.i18n import tr

from .playback_dialog import (
    PlaybackDialog,
    format_date,
    scene_label,
    source_label,
)
from .widgets import Badge, Card, EmptyState, format_timestamp

EMPTY_TEXT = "No recordings yet. Record or import audio to get started."
NO_MATCH_TEXT = "No recordings match your search."


class HistoryCard(Card):
    """One history entry with its metadata and actions."""

    double_clicked = Signal()

    def __init__(self, item, parent: QWidget | None = None) -> None:
        super().__init__(parent=parent)
        self.item = item
        self.setCursor(Qt.PointingHandCursor)

        title_row = QHBoxLayout()
        title_row.setSpacing(10)
        self.title_label = QLabel(str(getattr(item, "title", "") or ""))
        self.title_label.setObjectName("sectionTitle")
        self.title_label.setWordWrap(True)
        title_row.addWidget(self.title_label, 1)
        self.status_badge: Badge | None = None
        status = getattr(item, "status", "complete")
        if status in ("recording", "processing", "failed"):
            label = {
                "recording": tr("Recording"),
                "processing": tr("Processing"),
                "failed": tr("Failed"),
            }[status]
            tone = "error" if status == "failed" else "warn"
            self.status_badge = Badge(label, tone)
            title_row.addWidget(self.status_badge, 0, Qt.AlignTop)
        self.body.addLayout(title_row)

        tags = QHBoxLayout()
        tags.setSpacing(8)
        self.source_badge = Badge(source_label(item), "info")
        tags.addWidget(self.source_badge)
        scene = scene_label(getattr(item, "scene", None))
        self.scene_badge: Badge | None = None
        if scene:
            self.scene_badge = Badge(scene, "idle")
            tags.addWidget(self.scene_badge)
        tags.addStretch(1)
        self.body.addLayout(tags)

        sentences = list(getattr(item, "sentences", None) or [])
        meta_parts = [
            format_date(getattr(item, "created_at", None)),
            format_timestamp(max(0, int(getattr(item, "duration_ms", 0) or 0))),
            tr("{count} sentences", count=len(sentences)),
        ]
        self.meta_label = QLabel(" · ".join(part for part in meta_parts if part))
        self.meta_label.setObjectName("muted")
        self.body.addWidget(self.meta_label)

        summary = self._summary_line(item, sentences)
        self.summary_label: QLabel | None = None
        if summary:
            self.summary_label = QLabel(summary)
            self.summary_label.setObjectName("muted")
            self.summary_label.setWordWrap(True)
            self.body.addWidget(self.summary_label)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.play_button = QPushButton(tr("Play"))
        self.play_button.setObjectName("primary")
        self.summarize_button = QPushButton(tr("Summarize"))
        self.summarize_button.setObjectName("ghost")
        self.rename_button = QPushButton(tr("Rename"))
        self.rename_button.setObjectName("ghost")
        self.folder_button = QPushButton(tr("Open folder"))
        self.folder_button.setObjectName("ghost")
        self.delete_button = QPushButton(tr("Delete"))
        self.delete_button.setObjectName("danger")
        self.play_button.clicked.connect(lambda: self.double_clicked.emit())
        for button in (
            self.play_button,
            self.summarize_button,
            self.rename_button,
            self.folder_button,
            self.delete_button,
        ):
            actions.addWidget(button)
        actions.addStretch(1)
        self.body.addLayout(actions)

    @staticmethod
    def _summary_line(item, sentences: list) -> str:
        text = getattr(item, "summary_line", None)
        if not text:
            text = " ".join(
                str(getattr(sentence, "sentence", "") or "")
                for sentence in sentences[:3]
            )
        text = " ".join(str(text).split())
        return text if len(text) <= 240 else text[:237] + "…"

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802 - Qt API
        self.double_clicked.emit()
        super().mouseDoubleClickEvent(event)


class HistoryPage(QWidget):
    """Scrollable list of saved recordings and imported files."""

    record_requested = Signal()
    import_requested = Signal()
    summarize_requested = Signal(object)

    def __init__(self, store, parent: QWidget | None = None, *, log_bus=None) -> None:
        super().__init__(parent)
        self.store = store
        self.log_bus = log_bus
        self._items: list = []
        self._cards: list[HistoryCard] = []
        self._playback: PlaybackDialog | None = None

        self._build()
        self.refresh()

    # ------------------------------------------------------------------
    # Construction
    # ------------------------------------------------------------------
    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(28, 24, 28, 20)
        root.setSpacing(16)

        header = QHBoxLayout()
        header.setSpacing(12)
        title_box = QVBoxLayout()
        title_box.setSpacing(2)
        title = QLabel(tr("History"))
        title.setObjectName("pageTitle")
        subtitle = QLabel(tr("Browse past recordings and imported files."))
        subtitle.setObjectName("muted")
        subtitle.setWordWrap(True)
        title_box.addWidget(title)
        title_box.addWidget(subtitle)
        header.addLayout(title_box)
        header.addStretch(1)

        self.record_button = QPushButton(tr("Record"))
        self.record_button.setObjectName("primary")
        self.record_button.clicked.connect(self.record_requested.emit)
        header.addWidget(self.record_button, 0, Qt.AlignVCenter)

        self.import_button = QPushButton(tr("Import"))
        self.import_button.setObjectName("ghost")
        self.import_button.clicked.connect(self.import_requested.emit)
        header.addWidget(self.import_button, 0, Qt.AlignVCenter)

        self.refresh_button = QPushButton(tr("Refresh"))
        self.refresh_button.setObjectName("ghost")
        self.refresh_button.clicked.connect(self.refresh)
        header.addWidget(self.refresh_button, 0, Qt.AlignVCenter)
        root.addLayout(header)

        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText(tr("Search title or transcript"))
        self.search_input.setClearButtonEnabled(True)
        self.search_input.textChanged.connect(self._apply_filter)
        root.addWidget(self.search_input)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        host = QWidget()
        host.setObjectName("scrollHost")
        host_layout = QVBoxLayout(host)
        host_layout.setContentsMargins(0, 0, 6, 0)
        host_layout.setSpacing(12)

        self.empty_label = EmptyState(tr(EMPTY_TEXT))
        host_layout.addWidget(self.empty_label)

        self.cards_layout = QVBoxLayout()
        self.cards_layout.setSpacing(12)
        host_layout.addLayout(self.cards_layout)
        host_layout.addStretch(1)
        self.scroll.setWidget(host)
        root.addWidget(self.scroll, 1)

    # ------------------------------------------------------------------
    # Data
    # ------------------------------------------------------------------
    @property
    def items(self) -> list:
        return list(self._items)

    @property
    def cards(self) -> list[HistoryCard]:
        return list(self._cards)

    @property
    def visible_cards(self) -> list[HistoryCard]:
        return [card for card in self._cards if not card.isHidden()]

    def refresh(self) -> None:
        """Re-read the store and rebuild the card list."""
        try:
            items = self.store.list_items()
        except Exception as exc:  # noqa: BLE001 - the UI must stay usable
            if self.log_bus is not None:
                self.log_bus("WARN", f"Could not load history: {exc}")
            items = []
        self._items = list(items)

        for card in self._cards:
            self.cards_layout.removeWidget(card)
            card.setParent(None)
            card.deleteLater()
        self._cards = []

        for item in self._items:
            card = HistoryCard(item)
            card.double_clicked.connect(lambda item=item: self._open_playback(item))
            card.rename_button.clicked.connect(lambda _checked=False, item=item: self._rename(item))
            card.folder_button.clicked.connect(
                lambda _checked=False, item=item: self.open_folder(item)
            )
            card.delete_button.clicked.connect(
                lambda _checked=False, item=item: self._delete(item)
            )
            card.summarize_button.clicked.connect(
                lambda _checked=False, item=item: self.summarize_requested.emit(item)
            )
            self.cards_layout.addWidget(card)
            self._cards.append(card)

        self._apply_filter()

    def _matches(self, item, query: str) -> bool:
        haystack = [str(getattr(item, "title", "") or "")]
        for sentence in getattr(item, "sentences", None) or []:
            haystack.append(str(getattr(sentence, "sentence", "") or ""))
            translate = getattr(sentence, "translate", None)
            if translate:
                haystack.append(str(translate))
        return query in "\n".join(haystack).casefold()

    def _apply_filter(self, *_args) -> None:
        query = self.search_input.text().strip().casefold()
        visible = 0
        for card in self._cards:
            shown = not query or self._matches(card.item, query)
            card.setVisible(shown)
            visible += int(shown)

        if not self._cards:
            self.empty_label.setText(tr(EMPTY_TEXT))
            self.empty_label.show()
        elif visible == 0:
            self.empty_label.setText(tr(NO_MATCH_TEXT))
            self.empty_label.show()
        else:
            self.empty_label.hide()

    # ------------------------------------------------------------------
    # Actions
    # ------------------------------------------------------------------
    def _rename(self, item) -> None:
        title, accepted = QInputDialog.getText(
            self,
            tr("Rename recording"),
            tr("Title"),
            text=str(getattr(item, "title", "") or ""),
        )
        if not accepted:
            return
        title = title.strip()
        if not title or title == getattr(item, "title", None):
            return
        if self.store.rename(item.id, title) is not None:
            self.refresh()

    def _delete(self, item) -> None:
        answer = QMessageBox.question(
            self,
            tr("Delete recording"),
            tr(
                "Delete “{title}”? This removes the audio and transcript.",
                title=str(getattr(item, "title", "") or ""),
            ),
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if answer == QMessageBox.Yes and self.store.delete(item.id):
            self.refresh()

    def open_folder(self, item) -> None:
        directory = Path(getattr(item, "directory", ""))
        if not directory.is_dir():
            if self.log_bus is not None:
                self.log_bus("WARN", f"History folder is missing: {directory}")
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(directory)))

    def _open_playback(self, item) -> None:
        dialog = PlaybackDialog(item, self.store, self)
        dialog.renamed.connect(lambda _title: self.refresh())
        dialog.finished.connect(self._clear_playback)
        dialog.setAttribute(Qt.WA_DeleteOnClose)
        self._playback = dialog
        dialog.open()

    def _clear_playback(self, _result: int = 0) -> None:
        self._playback = None
