# LectMate Desktop — implementation plan

Goal: a PySide6 desktop client that exercises every valid API in `references/08-endpoint-and-value-reference.md`:

- time sync
- live ASR WebSocket + optional live translation WebSocket
- file transcription: prepare → upload → merge → get_progress → get_result
- summary: process → status polling
- keyword extraction (`/interds/summarize`)
- ASR telemetry (`/interasr/api/log`)

Non-goals: Android UI parity, Room-compatible persistence, and anything outside the ASR/summary
protocol surface.

## Signing

All signed endpoints use the recovered native key derivation and SHA-256 construction.
See `references/10-native-signing.md`. The recovered Python implementation lives in
`lectmate/signer.py`; tests must pin native-derived vectors.

## Layout

```text
LectMateDesktop/
  lectmate/
    __init__.py
    config.py        # AppConfig, JSON persistence, defaults
    signer.py        # sign_zhiyun / sign_translate
    models.py        # Sentence, Summary, SummaryJob, FileJob, AsrEvent
    api.py           # TimeSync, ApiClient (all HTTP endpoints)
    audio.py         # AudioDevice, AudioRecorder, WavWriter
    asr.py           # LiveAsrSession (websocket + framing + watchdogs)
    translation.py   # TranslationSession (optional)
    ui/
      main_window.py
      live_page.py
      files_page.py
      summary_page.py
      settings_page.py
      log_page.py
      widgets.py
      theme.qss
    app.py           # QApplication bootstrap
  main.py            # python -m entrypoint
  tests/
  scripts/live_probe.py
  references/        # 协议规范（01..12 + README）
  README.md
```

## Shared contracts (agents must match)

`lectmate/models.py`:

```python
@dataclass
class Sentence:
    sentence: str
    type: int = 0          # 0 final, 1 partial
    bg: int = 0            # ms
    ed: int = 0            # ms
    translate: str | None = None

@dataclass
class SubPoint:
    sub_key_point: str = ""
    detailed_analysis: str = ""

@dataclass
class KeyPoint:
    key_point: str = ""
    sub_key_points: list[SubPoint] = field(default_factory=list)

@dataclass
class Summary:
    title: str = ""
    key_points: list[KeyPoint] = field(default_factory=list)
    conclusion: str = ""

@dataclass
class SummaryJob:
    process_id: str
    status: str            # GENERATING / SUCCESS / FAILURE / TIMEOUT
    summary: Summary | None = None
    target_language: str = ""
    mode: str = "SENTENCE"

@dataclass
class FileJob:
    request_id: str
    path: str
    status: str = "prepare"  # prepare/upload/merge/processing/success/failed
    progress: float = 0.0
    sentences: list[Sentence] = field(default_factory=list)
    error: str | None = None
```

`lectmate/api.py`:

```python
class ApiError(Exception): ...

class TimeSync:
    def __init__(self, base_url: str = TIME_URL): ...
    @property
    def offset(self) -> int: ...
    def now_ms(self) -> int: ...
    def now_s(self) -> int: ...
    def sync(self) -> int: ...

class ApiClient:
    def __init__(self, config: AppConfig): ...
    def sync_time(self) -> int: ...
    def prepare_file(self, path: str, lang: str) -> str: ...
    def upload_file(self, request_id: str, path: str,
                    on_progress: Callable[[float], None] | None = None) -> None: ...
    def merge(self, request_id: str) -> None: ...
    def get_progress(self, request_id: str) -> int: ...
    def get_result(self, request_id: str) -> list[Sentence]: ...
    def transcribe_file(self, path: str, lang: str,
                        on_stage: Callable[[str, float], None] | None = None,
                        should_cancel: Callable[[], bool] | None = None) -> list[Sentence]: ...
    def submit_summary(self, sentences: list[Sentence], target_language: str,
                       mode: str) -> SummaryJob: ...
    def get_summary(self, process_id: str) -> SummaryJob: ...
    def poll_summary(self, process_id: str,
                     on_progress: Callable[[float], None] | None = None,
                     should_cancel: Callable[[], bool] | None = None) -> SummaryJob: ...
    def keywords(self, sentences: list[Sentence], language: str) -> list[str]: ...
    def report_asr_log(self, request_ids: list[str], sentences: list[Sentence],
                       language: str, duration_ms: int,
                       source: str = "REALTIME") -> None: ...
```

`lectmate/asr.py`:

```python
@dataclass
class AsrConfig:
    lang: str = "en"
    translate_to: str | None = None
    audio_language: str = "en"
    chunk_ms: int = 100

class LiveAsrSession:
    def __init__(self, config: AsrConfig,
                 on_state: Callable[[str], None] | None = None,
                 on_started: Callable[[str], None] | None = None,
                 on_sentence: Callable[[Sentence], None] | None = None,
                 on_translation: Callable[[int, str], None] | None = None,
                 on_error: Callable[[str], None] | None = None): ...
    @property
    def request_ids(self) -> list[str]: ...
    @property
    def elapsed_ms(self) -> int: ...
    def start(self, wav_path: str | None = None) -> None: ...
    def pause(self) -> None: ...
    def resume(self) -> None: ...
    def stop(self) -> None: ...
```

`lectmate/audio.py`:

```python
class AudioRecorder:
    def __init__(self, on_pcm: Callable[[bytes], None],
                 on_level: Callable[[float], None] | None = None,
                 *, source: str = "mic",
                 mic_device: AudioDevice | None = None,
                 system_device: AudioDevice | None = None): ...
    def start(self, wav_path: str | None = None) -> None: ...
    def pause(self) -> None: ...
    def resume(self) -> None: ...
    def stop(self) -> None: ...
    @property
    def elapsed_ms(self) -> int: ...
```

`source` is one of `("mic", "system", "both")`; `system` and `both` record the
speaker's loopback endpoint and mix both streams to 16 kHz/mono/PCM16.

`lectmate/asr.py` owns WebSocket, framing, offset, watchdogs, retry budget.
`lectmate/audio.py` owns soundcard/WASAPI capture (microphone, system loopback, or a mix of
both) plus WAV header/write/backfill.
`LiveAsrSession` may accept PCM from `AudioRecorder` via `feed_pcm` (UI/controller wires them).

## UI goals

Visual: desktop-first dark theme, 1180×760 minimum, left rail 220 px, content cards with 14–18 px radius, amber/teal accent, monospace timestamps. No emoji icons; use Qt standard icons or drawn glyphs.

Pages:

1. **Live**
   - Language selector, scene metadata selector, translation toggle + target language.
   - Audio source selector (microphone / system output loopback / both) with mic and speaker device pickers.
   - Large elapsed clock, state badge, input level bar.
   - Transcript table/list: final sentences with timestamp range, partial sentence highlighted.
   - Buttons: Record, Pause/Resume, Stop; Clear; Export.
   - On stop: save WAV + transcript JSON under `Documents/LectMateDesktop/sessions/<ts>/`; enable “Summarize session”.
2. **Files**
   - Drag/drop or choose audio; per-file language; duration guard; queue cards.
   - Stage progress: prepare/upload/merge/processing/result, percentage; failure reason; retry.
   - Completed task opens sentence table and “Summarize”.
3. **Summary**
   - Source dropdown: active live session, imported file, pasted text.
   - Target language, mode (TRANSLATE only when translations exist), Generate.
   - Renders title, numbered key points, lettered sub-points, conclusion; copy Markdown/JSON.
   - Keyword chips for en/es/pt/de; inline notice for unsupported languages.
4. **Settings**
   - Base URLs, language defaults, translation defaults, keyfrom/version, model, imei (generate), ASR log toggle, time offset + resync.
   - Persist to `%APPDATA%/LectMateDesktop/config.json`.
5. **Log**
   - Timestamped request/WS events, redacted sign/salt, levels, clear/copy.

Status bar: main/audio/ASR server indicator, time offset, current request ids.

## Verification

- `pytest` for signer vectors, API form/header construction against a local mock HTTP server, ASR framing against a local fake websocket, model parsing.
- Offscreen Qt smoke: `QT_QPA_PLATFORM=offscreen python -m pytest tests/test_ui_smoke.py`.
- Manual/live probe: `python scripts/live_probe.py` hits time, prepare/upload/merge/progress/result with a generated WAV, ASR WS with synthetic PCM, summarize + status, keyword, ASR log. Not part of default pytest.
- GUI smoke with a real audio endpoint (microphone or speaker loopback); if none, verify Live page error handling and file/summary flows.

## Risks

- Endpoints are unofficial and can change.
- Signed requests depend on a recovered native key; do not rotate appKey/version blindly.
- Progress endpoint returns `status` as string or int.
- Summarize process returns 201 and initially no `summarizeDestMap`.
- Keyword endpoint supports only en/es/pt/de and requires injected device fields.
- `soundcard` needs a WASAPI endpoint (microphone or speaker loopback); UI must degrade gracefully when none is available.
