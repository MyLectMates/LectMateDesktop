"""Playback dialog for a saved history item.

The dialog owns a :class:`QMediaPlayer`; the sentence table is only touched
on sentence changes (highlighting) rather than rebuilt on every position tick.
All playback helpers are deliberately small and synchronous so the UI
contract can be tested without decoding real audio.
"""

from __future__ import annotations

from bisect import bisect_right
from datetime import datetime

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QBrush, QColor
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QMenu,
    QPushButton,
    QSlider,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
    QWidgetAction,
)

from lectmate.i18n import tr

from .widgets import SCENES, format_timestamp

SPEED_STEPS: tuple[float, ...] = (1.0, 1.5, 2.0, 0.5, 0.8)
SPEED_PRESETS: tuple[float, ...] = (0.5, 0.75, 0.8, 1.0, 1.25, 1.5, 1.75, 2.0)

_HIGHLIGHT = QColor("#2a3340")


def scene_label(scene: str | None) -> str:
    """Translate a scene code while keeping unknown codes readable."""
    if not scene:
        return ""
    return tr(dict(SCENES).get(scene, scene))


def source_label(item) -> str:
    """Human label for the item's origin (live recording vs. imported file)."""
    return tr("Imported file") if getattr(item, "source", "") == "file" else tr("Live recording")


def format_date(value: datetime | None) -> str:
    if value is None:
        return ""
    try:
        return value.strftime("%Y-%m-%d %H:%M")
    except (AttributeError, ValueError):
        return str(value)


def item_audio_available(item) -> bool:
    try:
        return bool(item.audio_exists)
    except (AttributeError, OSError):
        return False


class PlaybackDialog(QDialog):
    """Audio player plus a seekable transcript for one history item."""

    renamed = Signal(str)

    COL_TIME = 0
    COL_TEXT = 1
    COL_TRANSLATE = 2

    def __init__(self, item, store, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.item = item
        self.store = store
        self._sentences = list(getattr(item, "sentences", None) or [])
        self._bgs = [int(getattr(sentence, "bg", 0) or 0) for sentence in self._sentences]
        self._audio_available = item_audio_available(item)
        self._duration_ms = max(0, int(getattr(item, "duration_ms", 0) or 0))
        self._position_ms = 0
        self._speed_index = 0
        self._speed = SPEED_STEPS[0]
        self._current_row = -1
        self._slider_active = False
        self._resume_after_slider = False

        self.setWindowTitle(tr("Playback"))
        self.setMinimumSize(820, 560)
        self.resize(960, 700)

        self.player = QMediaPlayer(self)
        self.audio_output = QAudioOutput(self)
        self.player.setAudioOutput(self.audio_output)

        self._build()
        self._connect_player()

        if self._audio_available:
            path = getattr(item, "audio_path", None)
            if path:
                self.player.setSource(QUrl.fromLocalFile(str(path)))
            self._on_duration_changed(self._duration_ms)
        else:
            self._show_missing_audio()
        self._update_time_label()

    # ------------------------------------------------------------------
    # Construction
    # ------------------------------------------------------------------
    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(14)

        header = QHBoxLayout()
        header.setSpacing(10)
        self.title_label = QLabel(str(getattr(self.item, "title", "") or ""))
        self.title_label.setObjectName("pageTitle")
        self.title_label.setWordWrap(True)
        header.addWidget(self.title_label, 1)
        self.rename_button = QPushButton(tr("Rename"))
        self.rename_button.setObjectName("ghost")
        self.rename_button.clicked.connect(self._rename)
        header.addWidget(self.rename_button, 0, Qt.AlignTop)
        root.addLayout(header)

        meta_parts = [
            format_date(getattr(self.item, "created_at", None)),
            source_label(self.item),
        ]
        scene = scene_label(getattr(self.item, "scene", None))
        if scene:
            meta_parts.append(scene)
        meta_parts.append(format_timestamp(self._duration_ms))
        self.meta_label = QLabel(" · ".join(part for part in meta_parts if part))
        self.meta_label.setObjectName("muted")
        self.meta_label.setWordWrap(True)
        root.addWidget(self.meta_label)

        summary = getattr(self.item, "summary", None)
        self.summary_label: QLabel | None = None
        if summary:
            self.summary_label = QLabel(str(summary))
            self.summary_label.setObjectName("notice")
            self.summary_label.setWordWrap(True)
            root.addWidget(self.summary_label)

        self.notice_label = QLabel(tr("The audio file for this recording is missing."))
        self.notice_label.setObjectName("notice")
        self.notice_label.setWordWrap(True)
        self.notice_label.hide()
        root.addWidget(self.notice_label)

        self.table = QTableWidget(len(self._sentences), 3, self)
        self.table.setHorizontalHeaderLabels([tr("Time"), tr("Transcript"), tr("Translation")])
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(34)
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(False)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.setSelectionMode(QTableWidget.SingleSelection)
        self.table.setWordWrap(False)
        self.table.setTextElideMode(Qt.ElideRight)
        header_view = self.table.horizontalHeader()
        header_view.setSectionResizeMode(self.COL_TIME, QHeaderView.Fixed)
        header_view.setSectionResizeMode(self.COL_TEXT, QHeaderView.Stretch)
        header_view.setSectionResizeMode(self.COL_TRANSLATE, QHeaderView.Stretch)
        self.table.setColumnWidth(self.COL_TIME, 96)
        self._populate_table()
        self.table.cellClicked.connect(self._on_row_clicked)
        root.addWidget(self.table, 1)

        controls = QHBoxLayout()
        controls.setSpacing(10)
        self.back_button = QPushButton("-5s")
        self.back_button.setToolTip(tr("Back 5 seconds"))
        self.back_button.clicked.connect(lambda: self._seek_relative(-5000))
        controls.addWidget(self.back_button)

        self.play_button = QPushButton(tr("Play"))
        self.play_button.setObjectName("primary")
        self.play_button.setMinimumWidth(96)
        self.play_button.clicked.connect(self.toggle_play)
        controls.addWidget(self.play_button)

        self.forward_button = QPushButton("+5s")
        self.forward_button.setToolTip(tr("Forward 5 seconds"))
        self.forward_button.clicked.connect(lambda: self._seek_relative(5000))
        controls.addWidget(self.forward_button)

        self.slider = QSlider(Qt.Horizontal, self)
        self.slider.setRange(0, max(0, self._duration_ms))
        self.slider.sliderPressed.connect(self._on_slider_pressed)
        self.slider.sliderMoved.connect(self._on_slider_moved)
        self.slider.sliderReleased.connect(self._on_slider_released)
        controls.addWidget(self.slider, 1)

        self.time_label = QLabel("00:00 / 00:00")
        self.time_label.setObjectName("mono")
        self.time_label.setMinimumWidth(112)
        controls.addWidget(self.time_label)

        self.speed_button = QPushButton(self._speed_label(self._speed))
        self.speed_button.setToolTip(tr("Playback speed"))
        self.speed_button.clicked.connect(self._show_speed_menu)
        controls.addWidget(self.speed_button)

        self.close_button = QPushButton(tr("Close"))
        self.close_button.clicked.connect(self.close)
        controls.addWidget(self.close_button)
        root.addLayout(controls)

    def _populate_table(self) -> None:
        for row, sentence in enumerate(self._sentences):
            time_item = QTableWidgetItem(format_timestamp(int(getattr(sentence, "bg", 0) or 0)))
            time_item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            self.table.setItem(row, self.COL_TIME, time_item)
            self.table.setItem(
                row,
                self.COL_TEXT,
                QTableWidgetItem(str(getattr(sentence, "sentence", "") or "")),
            )
            self.table.setItem(
                row,
                self.COL_TRANSLATE,
                QTableWidgetItem(str(getattr(sentence, "translate", None) or "")),
            )

    def _connect_player(self) -> None:
        self.player.positionChanged.connect(self._on_position_changed)
        self.player.durationChanged.connect(self._on_duration_changed)
        self.player.playbackStateChanged.connect(self._on_playback_state_changed)

    def _disconnect_player(self) -> None:
        """Prevent backend callbacks from touching a closing/deleted dialog."""
        if not isinstance(self.player, QMediaPlayer):
            return
        for signal, slot in (
            (getattr(self.player, "positionChanged", None), self._on_position_changed),
            (getattr(self.player, "durationChanged", None), self._on_duration_changed),
            (getattr(self.player, "playbackStateChanged", None), self._on_playback_state_changed),
        ):
            if signal is None:
                continue
            try:
                signal.disconnect(slot)
            except (RuntimeError, TypeError):
                pass

    # ------------------------------------------------------------------
    # Testable helpers
    # ------------------------------------------------------------------
    @staticmethod
    def _speed_label(speed: float) -> str:
        value = float(speed)
        if value == int(value):
            text = f"{value:.1f}"
        else:
            text = f"{value:.2f}".rstrip("0").rstrip(".")
        return f"{text}×"

    def _sentence_index_at(self, ms: int) -> int:
        """Sentence containing ``ms``; gaps keep the previous sentence active.

        Returns ``-1`` when there are no sentences, ``0`` before the first
        sentence starts and the last index when ``ms`` is past its end.
        """
        if not self._bgs:
            return -1
        try:
            position = int(ms)
        except (TypeError, ValueError):
            position = 0
        index = bisect_right(self._bgs, position) - 1
        return 0 if index < 0 else index

    def cycle_speed(self) -> float:
        """Advance to the next speed step and apply it if currently playing."""
        self._speed_index = (self._speed_index + 1) % len(SPEED_STEPS)
        return self.set_speed(SPEED_STEPS[self._speed_index])

    def set_speed(self, rate: float) -> float:
        """Set an arbitrary playback rate (0.5×–2.0×) and apply it live."""
        try:
            value = float(rate)
        except (TypeError, ValueError):
            value = 1.0
        value = max(0.5, min(2.0, round(value, 2)))
        self._speed = value
        self._speed_index = min(
            range(len(SPEED_STEPS)), key=lambda index: abs(SPEED_STEPS[index] - value)
        )
        self.speed_button.setText(self._speed_label(value))
        self._apply_speed()
        return value

    def _show_speed_menu(self) -> None:
        """Flyout preset list plus a custom 0.5×–2.0× slider."""
        menu = QMenu(self)
        for rate in SPEED_PRESETS:
            action = menu.addAction(self._speed_label(rate))
            action.setCheckable(True)
            action.setChecked(abs(rate - self._speed) < 0.001)
            action.triggered.connect(
                lambda _checked=False, value=rate: self.set_speed(value)
            )
        menu.addSeparator()

        holder = QWidget(menu)
        row = QHBoxLayout(holder)
        row.setContentsMargins(10, 6, 10, 8)
        row.setSpacing(10)
        caption = QLabel(tr("Custom speed"))
        row.addWidget(caption)
        slider = QSlider(Qt.Horizontal, holder)
        slider.setRange(50, 200)
        slider.setSingleStep(5)
        slider.setPageStep(25)
        slider.setValue(int(round(self._speed * 100)))
        slider.setMinimumWidth(170)
        row.addWidget(slider, 1)
        value_label = QLabel(self._speed_label(self._speed))
        value_label.setObjectName("mono")
        value_label.setMinimumWidth(46)
        row.addWidget(value_label)

        def on_value(value: int) -> None:
            value_label.setText(self._speed_label(value / 100.0))
            self.set_speed(value / 100.0)

        slider.valueChanged.connect(on_value)
        widget_action = QWidgetAction(menu)
        widget_action.setDefaultWidget(holder)
        menu.addAction(widget_action)

        self._speed_menu = menu
        menu.exec(self.speed_button.mapToGlobal(self.speed_button.rect().bottomLeft()))

    def _apply_speed(self) -> None:
        if self._audio_available and self.player.playbackState() == QMediaPlayer.PlayingState:
            self.player.setPlaybackRate(self._speed)

    # ------------------------------------------------------------------
    # Playback
    # ------------------------------------------------------------------
    def toggle_play(self) -> None:
        if not self._audio_available:
            return
        if self.player.playbackState() == QMediaPlayer.PlayingState:
            self.player.pause()
        else:
            self.player.setPlaybackRate(self._speed)
            self.player.play()

    def _seek_to(self, ms: int) -> None:
        if not self._audio_available:
            return
        position = max(0, int(ms))
        if self._duration_ms > 0:
            position = min(self._duration_ms, position)
        self.player.setPosition(position)
        self._position_ms = position
        self._update_time_label()
        self._set_slider_value(position)
        self._highlight_row(self._sentence_index_at(position))

    def _seek_relative(self, delta_ms: int) -> None:
        self._seek_to(self._position_ms + delta_ms)

    def _on_slider_pressed(self) -> None:
        self._slider_active = True
        self._resume_after_slider = self.player.playbackState() == QMediaPlayer.PlayingState
        if self._resume_after_slider:
            self.player.pause()

    def _on_slider_moved(self, value: int) -> None:
        self.time_label.setText(f"{format_timestamp(value)} / {format_timestamp(self._duration_ms)}")

    def _on_slider_released(self) -> None:
        value = self.slider.value()
        self._slider_active = False
        if self._audio_available:
            self.player.setPosition(value)
            self._position_ms = value
            if self._resume_after_slider:
                self.player.setPlaybackRate(self._speed)
                self.player.play()
        self._resume_after_slider = False
        self._update_time_label()
        self._highlight_row(self._sentence_index_at(value))

    def _on_position_changed(self, ms: int) -> None:
        self._position_ms = int(ms)
        if not self._slider_active:
            self._set_slider_value(self._position_ms)
        self._update_time_label()
        self._highlight_row(self._sentence_index_at(self._position_ms))

    def _on_duration_changed(self, ms: int) -> None:
        duration = int(ms or 0)
        if duration > 0:
            self._duration_ms = duration
        if not self._slider_active:
            self.slider.setRange(0, max(0, self._duration_ms))
        self._update_time_label()

    def _on_playback_state_changed(self, state) -> None:
        playing = state == QMediaPlayer.PlayingState
        self.play_button.setText(tr("Pause") if playing else tr("Play"))

    def _on_row_clicked(self, row: int, _column: int) -> None:
        if 0 <= row < len(self._sentences):
            self._seek_to(int(getattr(self._sentences[row], "bg", 0) or 0))
            self._highlight_row(row)

    def _show_missing_audio(self) -> None:
        self.notice_label.show()
        self.play_button.setEnabled(False)
        self.back_button.setEnabled(False)
        self.forward_button.setEnabled(False)
        self.slider.setEnabled(False)
        self.speed_button.setEnabled(False)

    def _update_time_label(self) -> None:
        self.time_label.setText(
            f"{format_timestamp(self._position_ms)} / {format_timestamp(self._duration_ms)}"
        )

    def _set_slider_value(self, value: int) -> None:
        self.slider.blockSignals(True)
        self.slider.setValue(max(0, min(self.slider.maximum(), int(value))))
        self.slider.blockSignals(False)

    def _highlight_row(self, row: int) -> None:
        """Repaint just the affected rows; never rebuilds the table."""
        if row == self._current_row:
            return
        if 0 <= self._current_row < self.table.rowCount():
            self._paint_row(self._current_row, QBrush())
        self._current_row = row
        if 0 <= row < self.table.rowCount():
            self._paint_row(row, QBrush(_HIGHLIGHT))
            item = self.table.item(row, self.COL_TEXT)
            if item is not None:
                self.table.scrollToItem(item, QAbstractItemView.PositionAtCenter)

    def _paint_row(self, row: int, brush: QBrush) -> None:
        for column in range(self.table.columnCount()):
            item = self.table.item(row, column)
            if item is not None:
                item.setBackground(brush)

    # ------------------------------------------------------------------
    # Rename / close
    # ------------------------------------------------------------------
    def _rename(self) -> None:
        title, accepted = QInputDialog.getText(
            self,
            tr("Rename recording"),
            tr("Title"),
            text=str(getattr(self.item, "title", "") or ""),
        )
        if not accepted:
            return
        title = title.strip()
        if not title or title == getattr(self.item, "title", None):
            return
        updated = self.store.rename(self.item.id, title)
        if updated is None:
            return
        self.item = updated
        new_title = str(getattr(updated, "title", title) or title)
        self.title_label.setText(new_title)
        self.renamed.emit(new_title)

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt API
        menu = getattr(self, "_speed_menu", None)
        if menu is not None:
            menu.close()
        self._disconnect_player()
        try:
            self.player.stop()
            self.player.setSource(QUrl())
            set_output = getattr(self.player, "setAudioOutput", None)
            if callable(set_output):
                set_output(None)
        except RuntimeError:
            pass
        delete_player = getattr(self.player, "deleteLater", None)
        if callable(delete_player):
            delete_player()
        output = getattr(self, "audio_output", None)
        if output is not None:
            output.deleteLater()
        super().closeEvent(event)
