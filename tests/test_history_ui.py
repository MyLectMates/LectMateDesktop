"""Offscreen Qt tests for the history page and playback dialog."""

from __future__ import annotations

import os
import sys
import wave
from dataclasses import replace
from datetime import datetime
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pytest  # noqa: E402
from PySide6.QtCore import QObject, QUrl, Signal  # noqa: E402
from PySide6.QtMultimedia import QMediaPlayer  # noqa: E402
from PySide6.QtWidgets import QApplication, QLabel, QMessageBox  # noqa: E402

from lectmate.history import HistoryItem  # noqa: E402
from lectmate.i18n import get_language, set_language  # noqa: E402
from lectmate.models import Sentence  # noqa: E402
from lectmate.ui import history_page as history_page_module  # noqa: E402
from lectmate.ui import playback_dialog as playback_module  # noqa: E402
from lectmate.ui.history_page import HistoryPage  # noqa: E402
from lectmate.ui.playback_dialog import PlaybackDialog  # noqa: E402


@pytest.fixture(scope="session")
def app():
    instance = QApplication.instance() or QApplication([])
    yield instance


@pytest.fixture(autouse=True)
def _fake_multimedia(monkeypatch):
    """Keep the real QtMultimedia backend out of the test process.

    Repeated QMediaPlayer creation/destruction in offscreen pytest runs can
    deliver backend callbacks after the C++ object is gone.  Unit tests only
    need the player surface; real playback is verified manually.
    """

    class DummyAudio(QObject):
        def __init__(self, parent=None) -> None:
            super().__init__(parent)

    class DummyPlayer(QObject):
        positionChanged = Signal(int)
        durationChanged = Signal(int)
        playbackStateChanged = Signal(int)
        PlayingState = QMediaPlayer.PlayingState
        PausedState = QMediaPlayer.PausedState
        StoppedState = QMediaPlayer.StoppedState

        def __init__(self, parent=None) -> None:
            super().__init__(parent)
            self._state = QMediaPlayer.StoppedState
            self._position = 0
            self._rate = 1.0
            self.sources: list[QUrl] = []

        def playbackState(self):
            return self._state

        def play(self) -> None:
            self._state = QMediaPlayer.PlayingState

        def pause(self) -> None:
            self._state = QMediaPlayer.PausedState

        def stop(self) -> None:
            self._state = QMediaPlayer.StoppedState

        def setPosition(self, value: int) -> None:
            self._position = int(value)

        def position(self) -> int:
            return self._position

        def setPlaybackRate(self, value: float) -> None:
            self._rate = float(value)

        def playbackRate(self) -> float:
            return self._rate

        def setSource(self, source: QUrl) -> None:
            self.sources.append(source)

        def setAudioOutput(self, output) -> None:  # noqa: ANN001
            self._output = output

    monkeypatch.setattr(playback_module, "QMediaPlayer", DummyPlayer)
    monkeypatch.setattr(playback_module, "QAudioOutput", DummyAudio)


@pytest.fixture(autouse=True)
def _reset_language():
    set_language("en")
    yield
    set_language("en")


class FakeStore:
    """In-memory stand-in for HistoryStore with observable writes."""

    def __init__(self, items: list[HistoryItem] | None = None) -> None:
        self._items = list(items or [])
        self.list_calls = 0
        self.renames: list[tuple[str, str]] = []
        self.deletes: list[str] = []

    def list_items(self) -> list[HistoryItem]:
        self.list_calls += 1
        return list(self._items)

    def rename(self, item_id: str, title: str) -> HistoryItem | None:
        self.renames.append((item_id, title))
        for index, item in enumerate(self._items):
            if item.id == item_id:
                updated = replace(item, title=title)
                self._items[index] = updated
                return updated
        return None

    def delete(self, item_id: str) -> bool:
        self.deletes.append(item_id)
        before = len(self._items)
        self._items = [item for item in self._items if item.id != item_id]
        return len(self._items) != before


class FakePlayer:
    """QMediaPlayer surface used by the dialog; never decodes audio."""

    def __init__(self) -> None:
        self.state = QMediaPlayer.StoppedState
        self.positions: list[int] = []
        self.rates: list[float] = []
        self.play_calls = 0
        self.pause_calls = 0
        self.stop_calls = 0
        self.sources: list[QUrl] = []

    def playbackState(self):
        return self.state

    def play(self) -> None:
        self.play_calls += 1
        self.state = QMediaPlayer.PlayingState

    def pause(self) -> None:
        self.pause_calls += 1
        self.state = QMediaPlayer.PausedState

    def stop(self) -> None:
        self.stop_calls += 1
        self.state = QMediaPlayer.StoppedState

    def setPosition(self, value: int) -> None:
        self.positions.append(value)

    def setPlaybackRate(self, value: float) -> None:
        self.rates.append(value)

    def setSource(self, source: QUrl) -> None:
        self.sources.append(source)


def _set_fake_player(dialog, fake) -> None:
    dialog._disconnect_player()
    old = dialog.player
    try:
        old.stop()
        old.setSource(QUrl())
        old.setAudioOutput(None)
        old.deleteLater()
    except RuntimeError:
        pass
    output = getattr(dialog, "audio_output", None)
    if output is not None:
        output.deleteLater()
    dialog.player = fake


def _write_wav(path: Path, seconds: float = 0.2) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    rate = 8000
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(b"\x00\x00" * int(rate * seconds))


def _make_item(
    root: Path,
    item_id: str = "item-1",
    *,
    title: str = "Morning lecture",
    sentences: list[Sentence] | None = None,
    source: str = "live",
    scene: str | None = "GREAT_HALL",
    duration_ms: int = 4000,
    status: str = "complete",
    audio: bool = True,
    summary: str | None = None,
    created_at: datetime | None = None,
) -> HistoryItem:
    directory = root / item_id
    directory.mkdir(parents=True, exist_ok=True)
    audio_path = directory / "audio.wav" if audio else None
    if audio_path is not None:
        _write_wav(audio_path)
    return HistoryItem(
        id=item_id,
        directory=directory,
        title=title,
        created_at=created_at or datetime(2026, 5, 4, 9, 30),
        source=source,
        language="en",
        scene=scene,
        duration_ms=duration_ms,
        audio_path=audio_path,
        sentences=list(sentences or []),
        request_ids=["req-1"],
        summary=summary,
        status=status,
    )


def _sentences() -> list[Sentence]:
    return [
        Sentence(sentence="First sentence.", bg=0, ed=900, translate="第一句。"),
        Sentence(sentence="Second sentence.", bg=1000, ed=2500, translate="第二句。"),
        Sentence(sentence="Third sentence.", bg=3000, ed=4000, translate=None),
    ]


def _page_title(page) -> str:
    titles = page.findChildren(QLabel, "pageTitle")
    assert titles
    return titles[0].text()


# ---------------------------------------------------------------------------
# History page
# ---------------------------------------------------------------------------

def test_history_page_builds_with_empty_state(app):
    store = FakeStore()
    page = HistoryPage(store)
    try:
        assert store.list_calls == 1
        assert page.cards == []
        assert page.empty_label.isHidden() is False
        assert page.search_input.placeholderText() == "Search title or transcript"
        assert page.record_button.text() == "Record"
        assert page.import_button.text() == "Import"
        assert page.refresh_button.text() == "Refresh"

        events: list[str] = []
        page.record_requested.connect(lambda: events.append("record"))
        page.import_requested.connect(lambda: events.append("import"))
        page.record_button.click()
        page.import_button.click()
        assert events == ["record", "import"]
    finally:
        page.deleteLater()


def test_history_page_refresh_renders_cards_newest_first(app, tmp_path):
    first = _make_item(tmp_path, "new", title="Newer", sentences=_sentences(), summary="Key idea")
    second = _make_item(
        tmp_path,
        "old",
        title="Older",
        sentences=_sentences()[:1],
        source="file",
        scene=None,
        duration_ms=900,
    )
    store = FakeStore([first, second])
    page = HistoryPage(store)
    try:
        assert [card.title_label.text() for card in page.cards] == ["Newer", "Older"]
        assert page.cards[0].summary_label is not None
        assert page.cards[0].summary_label.text() == "Key idea"
        assert "3 sentences" in page.cards[0].meta_label.text()
        assert "00:04" in page.cards[0].meta_label.text()
        assert page.cards[1].source_badge.text() == "Imported file"
        assert page.cards[1].scene_badge is None
        assert page.cards[0].source_badge.text() == "Live recording"
        assert page.cards[0].scene_badge is not None
        assert page.empty_label.isHidden() is True

        third = _make_item(tmp_path, "third", title="Third", audio=False)
        store._items.insert(0, third)
        page.refresh()
        assert [card.title_label.text() for card in page.cards] == ["Third", "Newer", "Older"]
        assert store.list_calls == 2
    finally:
        page.deleteLater()


def test_history_page_shows_recording_status_tag(app, tmp_path):
    item = _make_item(tmp_path, "live", title="In progress", status="recording", audio=False)
    page = HistoryPage(FakeStore([item]))
    try:
        card = page.cards[0]
        assert card.status_badge is not None
        assert card.status_badge.text() == "Recording"
        assert card.play_button.isEnabled() is True

        set_language("zh_CN")
        translated = HistoryPage(FakeStore([item]))
        try:
            assert translated.cards[0].status_badge.text() == "录制中"
            assert _page_title(translated) == "历史"
            assert translated.empty_label.text().startswith("暂无录制记录")
        finally:
            translated.deleteLater()
    finally:
        page.deleteLater()


def test_history_page_tolerates_items_without_status(app, tmp_path):
    class LegacyItem:
        id = "legacy"
        directory = tmp_path
        title = "Legacy session"
        created_at = datetime(2025, 1, 2, 3, 4)
        source = "live"
        scene = None
        duration_ms = 1500
        sentences: list = []

    page = HistoryPage(FakeStore([LegacyItem()]))
    try:
        card = page.cards[0]
        assert card.status_badge is None
        assert card.title_label.text() == "Legacy session"
        assert "00:01" in card.meta_label.text()
    finally:
        page.deleteLater()


def test_history_page_search_filters_title_and_transcript(app, tmp_path):
    alpha = _make_item(tmp_path, "alpha", title="Alpha lecture", sentences=_sentences())
    beta = _make_item(
        tmp_path,
        "beta",
        title="Beta notes",
        sentences=[Sentence(sentence="Unique transcript word zephyr", bg=0, ed=1000)],
    )
    page = HistoryPage(FakeStore([alpha, beta]))
    try:
        page.search_input.setText("beta")
        assert [card.title_label.text() for card in page.visible_cards] == ["Beta notes"]
        assert page.empty_label.isHidden() is True

        page.search_input.setText("ZEPhyr")
        assert [card.title_label.text() for card in page.visible_cards] == ["Beta notes"]

        page.search_input.setText("first sentence")
        assert [card.title_label.text() for card in page.visible_cards] == ["Alpha lecture"]

        page.search_input.setText("no such thing")
        assert page.visible_cards == []
        assert page.empty_label.isHidden() is False
        assert page.empty_label.text() == "No recordings match your search."

        page.search_input.clear()
        assert len(page.visible_cards) == 2
    finally:
        page.deleteLater()


def test_history_page_rename_updates_store_and_refreshes(app, tmp_path, monkeypatch):
    item = _make_item(tmp_path, "one", title="Old title")
    store = FakeStore([item])
    page = HistoryPage(store)
    try:
        monkeypatch.setattr(
            history_page_module.QInputDialog,
            "getText",
            staticmethod(lambda *args, **kwargs: ("  New title  ", True)),
        )
        page.cards[0].rename_button.click()
        assert store.renames == [("one", "New title")]
        assert page.cards[0].title_label.text() == "New title"

        calls_before = len(store.renames)
        monkeypatch.setattr(
            history_page_module.QInputDialog,
            "getText",
            staticmethod(lambda *args, **kwargs: ("Ignored", False)),
        )
        page.cards[0].rename_button.click()
        assert len(store.renames) == calls_before
    finally:
        page.deleteLater()


def test_history_page_delete_confirms_before_removing(app, tmp_path, monkeypatch):
    store = FakeStore([_make_item(tmp_path, "one", title="Delete me")])
    page = HistoryPage(store)
    try:
        monkeypatch.setattr(
            history_page_module.QMessageBox,
            "question",
            staticmethod(lambda *args, **kwargs: QMessageBox.No),
        )
        page.cards[0].delete_button.click()
        assert store.deletes == []
        assert len(page.cards) == 1

        monkeypatch.setattr(
            history_page_module.QMessageBox,
            "question",
            staticmethod(lambda *args, **kwargs: QMessageBox.Yes),
        )
        page.cards[0].delete_button.click()
        assert store.deletes == ["one"]
        assert page.cards == []
    finally:
        page.deleteLater()


def test_history_page_open_folder_guards_missing_directory(app, tmp_path, monkeypatch):
    opened: list[QUrl] = []
    monkeypatch.setattr(
        history_page_module.QDesktopServices,
        "openUrl",
        staticmethod(lambda url: opened.append(url) or True),
    )
    item = _make_item(tmp_path, "one", audio=False)
    page = HistoryPage(FakeStore([item]))
    try:
        page.cards[0].folder_button.click()
        assert len(opened) == 1
        assert Path(opened[0].toLocalFile()) == item.directory

        missing = replace(item, directory=tmp_path / "gone")
        page.open_folder(missing)
        assert len(opened) == 1
    finally:
        page.deleteLater()


def test_history_page_playback_opens_with_item(app, tmp_path, monkeypatch):
    captured: list[tuple] = []

    class FakeDialog:
        def __init__(self, item, store, parent=None):
            captured.append((item, store, parent))
            self.renamed = _Signal()
            self.finished = _Signal()

        def setAttribute(self, *_args):
            pass

        def open(self):
            captured.append("opened")

    monkeypatch.setattr(history_page_module, "PlaybackDialog", FakeDialog)
    store = FakeStore([_make_item(tmp_path, "one", audio=False)])
    page = HistoryPage(store)
    try:
        page.cards[0].play_button.click()
        assert captured[0][0].id == "one"
        assert captured[-1] == "opened"
    finally:
        page.deleteLater()


class _Signal:
    def __init__(self) -> None:
        self._callbacks = []

    def connect(self, callback) -> None:
        self._callbacks.append(callback)

    def emit(self, *args) -> None:
        for callback in list(self._callbacks):
            callback(*args)


# ---------------------------------------------------------------------------
# Playback dialog helpers
# ---------------------------------------------------------------------------

def test_playback_sentence_lookup_boundaries(app, tmp_path):
    item = _make_item(tmp_path, "one", sentences=_sentences(), duration_ms=4000)
    dialog = PlaybackDialog(item, FakeStore([item]))
    try:
        assert dialog._sentence_index_at(-500) == 0
        assert dialog._sentence_index_at(0) == 0
        assert dialog._sentence_index_at(899) == 0
        assert dialog._sentence_index_at(1000) == 1
        assert dialog._sentence_index_at(2499) == 1
        assert dialog._sentence_index_at(2600) == 1  # gap keeps previous sentence
        assert dialog._sentence_index_at(3000) == 2
        assert dialog._sentence_index_at(99999) == 2
    finally:
        dialog.close()
        dialog.deleteLater()


def test_playback_sentence_lookup_without_sentences(app, tmp_path):
    item = _make_item(tmp_path, "empty", sentences=[], duration_ms=0, audio=False)
    dialog = PlaybackDialog(item, FakeStore([item]))
    try:
        assert dialog._sentence_index_at(0) == -1
        assert dialog.table.rowCount() == 0
        assert dialog.play_button.isEnabled() is False
        assert dialog.notice_label.isHidden() is False
    finally:
        dialog.close()
        dialog.deleteLater()


def test_playback_with_audio_builds_table_and_enables_controls(app, tmp_path):
    item = _make_item(tmp_path, "one", sentences=_sentences(), duration_ms=4000)
    dialog = PlaybackDialog(item, FakeStore([item]))
    try:
        assert dialog.notice_label.isHidden() is True
        assert dialog.play_button.isEnabled() is True
        assert dialog.slider.isEnabled() is True
        assert dialog.table.rowCount() == 3
        assert dialog.table.item(0, 0).text() == "00:00"
        assert dialog.table.item(1, 1).text() == "Second sentence."
        assert dialog.table.item(0, 2).text() == "第一句。"
        assert dialog.table.item(2, 2).text() == ""
        assert dialog.time_label.text() == "00:00 / 00:04"
    finally:
        dialog.close()
        dialog.deleteLater()


def test_playback_with_audio_and_no_sentences_can_play(app, tmp_path):
    item = _make_item(tmp_path, "empty-audio", sentences=[], duration_ms=1200)
    dialog = PlaybackDialog(item, FakeStore([item]))
    fake = FakePlayer()
    _set_fake_player(dialog, fake)
    try:
        assert dialog.table.rowCount() == 0
        assert dialog.notice_label.isHidden() is True
        assert dialog.play_button.isEnabled() is True
        dialog.play_button.click()
        assert fake.play_calls == 1
        assert dialog._sentence_index_at(0) == -1
    finally:
        dialog.close()
        dialog.deleteLater()


def test_playback_speed_cycle_and_apply_when_playing(app, tmp_path):
    item = _make_item(tmp_path, "one", sentences=_sentences())
    dialog = PlaybackDialog(item, FakeStore([item]))
    fake = FakePlayer()
    _set_fake_player(dialog, fake)
    try:
        assert dialog._speed_label(1.0) == "1.0×"
        dialog.set_speed(1.5)
        assert dialog._speed == 1.5
        assert dialog.set_speed(0.75) == 0.75
        assert dialog.speed_button.text() == "0.75×"
        assert dialog.set_speed(5.0) == 2.0
        assert dialog.set_speed(1.0) == 1.0
        expected = [1.5, 2.0, 0.5, 0.8]
        assert [dialog.cycle_speed() for _ in range(4)] == expected
        assert fake.rates == []  # paused: only remembered

        fake.state = QMediaPlayer.PlayingState
        assert dialog.cycle_speed() == 1.0
        assert fake.rates == [1.0]
        assert dialog.speed_button.text() == "1.0×"
    finally:
        dialog.close()
        dialog.deleteLater()


def test_playback_remembers_speed_and_applies_on_play(app, tmp_path):
    item = _make_item(tmp_path, "one", sentences=_sentences())
    dialog = PlaybackDialog(item, FakeStore([item]))
    fake = FakePlayer()
    _set_fake_player(dialog, fake)
    try:
        dialog.cycle_speed()
        assert dialog._speed == 1.5
        dialog.toggle_play()
        assert fake.rates == [1.5]
        assert fake.play_calls == 1

        dialog.toggle_play()
        assert fake.pause_calls == 1
    finally:
        dialog.close()
        dialog.deleteLater()


def test_playback_row_click_seeks_to_sentence_start(app, tmp_path):
    item = _make_item(tmp_path, "one", sentences=_sentences(), duration_ms=4000)
    dialog = PlaybackDialog(item, FakeStore([item]))
    fake = FakePlayer()
    _set_fake_player(dialog, fake)
    try:
        dialog.table.cellClicked.emit(1, 0)
        assert fake.positions == [1000]
        assert dialog._current_row == 1

        dialog.table.cellClicked.emit(2, 1)
        assert fake.positions == [1000, 3000]
        assert dialog._current_row == 2
    finally:
        dialog.close()
        dialog.deleteLater()


def test_playback_position_change_highlights_and_scrolls_without_rebuild(app, tmp_path):
    item = _make_item(tmp_path, "one", sentences=_sentences(), duration_ms=4000)
    dialog = PlaybackDialog(item, FakeStore([item]))
    try:
        row_count = dialog.table.rowCount()
        dialog._on_position_changed(3200)
        assert dialog.table.rowCount() == row_count
        assert dialog._current_row == 2
        assert dialog.table.item(2, 0).background().color().name() == "#2a3340"

        dialog._on_position_changed(1100)
        assert dialog._current_row == 1
        assert dialog.table.item(1, 0).background().color().name() == "#2a3340"
        assert dialog.table.item(2, 0).background().color().name() == "#000000"
    finally:
        dialog.close()
        dialog.deleteLater()


def test_playback_seek_buttons_and_slider_resume(app, tmp_path):
    item = _make_item(tmp_path, "one", sentences=_sentences(), duration_ms=4000)
    dialog = PlaybackDialog(item, FakeStore([item]))
    fake = FakePlayer()
    _set_fake_player(dialog, fake)
    try:
        dialog._on_position_changed(1500)
        dialog._seek_relative(5000)
        assert fake.positions[-1] == 4000
        dialog._seek_relative(-5000)
        assert fake.positions[-1] == 0

        fake.state = QMediaPlayer.PlayingState
        dialog._on_slider_pressed()
        assert fake.pause_calls == 1
        assert dialog._resume_after_slider is True
        dialog.slider.setValue(2000)
        dialog._on_slider_released()
        assert fake.positions[-1] == 2000
        assert fake.play_calls == 1
        assert fake.rates == [1.0]

        fake.state = QMediaPlayer.PausedState
        dialog._on_slider_pressed()
        dialog.slider.setValue(500)
        dialog._on_slider_released()
        assert fake.play_calls == 1  # paused before dragging stays paused
    finally:
        dialog.close()
        dialog.deleteLater()


def test_playback_rename_updates_store_and_emits(app, tmp_path, monkeypatch):
    item = _make_item(tmp_path, "one", title="Before", sentences=[], audio=False)
    store = FakeStore([item])
    dialog = PlaybackDialog(item, store)
    try:
        emitted: list[str] = []
        dialog.renamed.connect(emitted.append)
        monkeypatch.setattr(
            playback_module.QInputDialog,
            "getText",
            staticmethod(lambda *args, **kwargs: ("After", True)),
        )
        dialog.rename_button.click()
        assert store.renames == [("one", "After")]
        assert dialog.title_label.text() == "After"
        assert emitted == ["After"]
    finally:
        dialog.close()
        dialog.deleteLater()


def test_playback_close_stops_player_and_clears_source(app, tmp_path):
    item = _make_item(tmp_path, "one", sentences=_sentences())
    dialog = PlaybackDialog(item, FakeStore([item]))
    fake = FakePlayer()
    _set_fake_player(dialog, fake)
    dialog.show()
    try:
        dialog.close()
        assert fake.stop_calls == 1
        assert fake.sources[-1] == QUrl()
    finally:
        dialog.deleteLater()


# ---------------------------------------------------------------------------
# Simplified Chinese
# ---------------------------------------------------------------------------

def test_history_and_playback_zh_cn_strings(app, tmp_path):
    set_language("zh_CN")
    item = _make_item(tmp_path, "one", title="标题", sentences=_sentences(), audio=False)
    page = HistoryPage(FakeStore([item]))
    dialog = PlaybackDialog(item, FakeStore([item]))
    try:
        assert _page_title(page) == "历史"
        assert page.search_input.placeholderText() == "搜索标题或转写内容"
        assert page.cards[0].play_button.text() == "播放"
        assert page.cards[0].rename_button.text() == "重命名"
        assert page.cards[0].folder_button.text() == "打开文件夹"
        assert page.cards[0].delete_button.text() == "删除"
        assert page.cards[0].source_badge.text() == "实时录制"
        assert dialog.play_button.text() == "播放"
        assert dialog.notice_label.text() == "此录制的音频文件已丢失。"
        assert dialog.speed_button.toolTip() == "播放速度"
        assert dialog.close_button.text() == "关闭"
        assert get_language() == "zh_CN"
    finally:
        dialog.close()
        dialog.deleteLater()
        page.deleteLater()


def test_history_card_summarize_emits_item(app, tmp_path):
    item = _make_item(tmp_path, "summarize", sentences=_sentences())
    store = FakeStore([item])
    page = HistoryPage(store)
    emitted: list = []
    page.summarize_requested.connect(emitted.append)
    try:
        page.refresh()
        card = page.cards[0]
        card.summarize_button.click()
        assert emitted and emitted[0].id == item.id
    finally:
        page.deleteLater()
