# LectMate Desktop

PySide6 desktop client for the reverse-engineered LectMate/ClassTranslate ASR and summary APIs.
It implements every endpoint that the live services accept (verified 2026-11-30):

- live ASR WebSocket from the microphone, the system audio output (loopback), or both mixed
- file transcription: prepare → upload → merge → get_progress → get_result
- AI summary: process → status polling
- keyword extraction (`/interds/summarize`)
- ASR telemetry (`/interasr/api/log`)
- server time sync (`/api/time/now`)

Signing is a clean Python reimplementation of the app's native `libnative_signer.so`; see
[`references/10-native-signing.md`](references/10-native-signing.md). Live endpoint
evidence and documented server quirks are in
[`references/11-live-endpoint-validation.md`](references/11-live-endpoint-validation.md).

## Run

Requires Python 3.12+ and a Windows audio endpoint (microphone and/or speaker loopback).

```powershell
cd D:/AWS/LectMate/LectMateDesktop
py -3.12 -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe main.py
```

The first launch creates `%APPDATA%\LectMateDesktop\config.json` with a generated `imei`.
All endpoints, languages, scene label, keyfrom/model, ASR-log toggle, timeout and poll interval
are editable in **Settings**; the audio source (microphone / system output / both) and its devices
are chosen on the **Live** page. The default UI language is **简体中文**; choose **English** in
Settings (restart required) or launch with `--lang en`. Settings also has buttons that create and
open the config and sessions folders.

## Pages

| Page | What it does |
|---|---|
| **History** | Default page. Saved recordings/imports, search, play, summarize, rename, open folder, delete. Shows in-progress recordings/imports. |
| **Live** | Records the source chosen here — microphone, system output loopback, or both mixed — at 16 kHz/mono/PCM16, streams to ASR, shows final and partial sentences, optional translation, pause/resume, WAV + `transcript.json` export. Stop enables **Summarize session**. |
| **Files** | Drag/drop or choose audio, per-file language, duration guard, staged upload/processing progress, sentence table, retry, summary handoff. |
| **Summary** | Source from history, the live session, a completed file, or pasted text; target language; SENTENCE/TRANSLATE mode; title, key points, sub-points, conclusion; Markdown/JSON copy; keyword chips. Summaries generated from history are saved back to `meta.json`. |
| **Settings** | Base URLs, UI language, language/scene defaults, keyfrom/model/imei, request timeout, poll interval, ASR-log toggle, clock offset + resync, open config/sessions folders. |
| **Log** | Timestamped request/WebSocket activity with sign/salt redaction; level filter, copy, clear. |

History uses `Documents/LectMateDesktop/sessions/<id>/`:

- `audio.wav` for live recordings, `audio.<ext>` for imported files (original bytes copied);
- `transcript.json` with the sentence timeline;
- `meta.json` with title/source/language/scene/duration/status/summary.

Live audio is checkpointed every 2 s (playable after a crash) and the transcript journal is written
atomically at most once per second, so long recordings do not wait until Stop to reach disk. Imported
files are copied to history **before** transcription in the worker thread, so the original is kept
even if the network job fails. The window and executable use the amber/teal waveform icon in
`assets/lectmate.ico`.

## Endpoint use

| Endpoint | Client path |
|---|---|
| `GET /api/time/now` | `lectmate/api.py: TimeSync`, used by all signed HTTP and ASR requests |
| `WSS /stream_asropenapi` | `lectmate/asr.py: LiveAsrSession` |
| `WSS /interds/ws/translate` | `lectmate/translation.py: TranslationSession` |
| `POST /api/audio/prepare` | `ApiClient.prepare_file` |
| `POST /api/audio/upload` | `ApiClient.upload_file` (10 MiB slices, `curtime+240`) |
| `POST /api/audio/merge` | `ApiClient.merge` |
| `POST /api/audio/get_progress` | `ApiClient.get_progress` |
| `POST /api/audio/get_result` | `ApiClient.get_result` |
| `POST /intertranscribe/api/summarize/process` | `ApiClient.submit_summary` |
| `GET /intertranscribe/api/summarize/status/{id}` | `ApiClient.get_summary` / `poll_summary` |
| `POST /interds/summarize` | `ApiClient.keywords` |
| `POST /interasr/api/log` | `ApiClient.report_asr_log`; called after live stop and file completion |

## Observed server behavior

- Audio endpoints use `errorCode`/`result` (not `status`/`data`) and return HTTP 200 even for
  business errors such as `4000007` (tiny file). The client checks the JSON code.
- `get_progress.status` is a string; it can remain `"9"` while `get_result` is already complete.
  `transcribe_file` polls progress **and** result, treating a non-empty result as success.
- Summary `process` returns HTTP 201 with `GENERATING` and no `summarizeDestMap`; the map appears
  on `SUCCESS`. `summarizedText` is a JSON string inside JSON and is parsed twice.
- Summary requests send exactly **one** `imei`/`keyfrom` part. Duplicate parts produce
  `userId="id,id"` and make status polling return 403.
- Keywords are server-supported only for `en/es/pt/de`; the client skips other languages.
- Translation AUTH uses the **server salt** from `CONN_ESTABLISHED`, not a client UUID.
- ASR may leave the final trailing phrase as `type=1` if recording stops mid-speech. Partial
  sentences are kept in the transcript and summary source.
- There is no cancel endpoint for an uploaded file; the UI can only stop waiting/remove a card.

## Playback

History cards open a QtMultimedia player with:

- current-sentence highlight driven by `positionChanged`;
- click any subtitle row to seek to that sentence's `bg`;
- play/pause, position slider, ±5 s, current/total time;
- speed flyout with `0.5/0.75/0.8/1.0/1.25/1.5/1.75/2.0×` presets and a custom 0.5–2.0× slider,
  applied live or remembered while paused.

`History → 总结/Summarize` loads the item into the Summary page and writes the resulting summary
back into that item's `meta.json`.

## Streaming persistence

- `WavWriter.checkpoint()` rewrites the RIFF/data lengths every 2 seconds; `AudioRecorder`
  runs it on a daemon thread.
- `LiveJournal` debounces sentence snapshots (1 s) and atomically replaces `transcript.json`.
- `HistoryStore.begin_live` creates `meta.json(status=recording)` at recording start.
- `begin_file_import` copies the source file before transcription and marks the item
  `processing`; success/failure finalizes it.
- History shows `recording`/`processing`/`failed` badges and remains playable when audio exists.

See `references/12-history-and-streaming.md` for the full design.

## Single-file build

PyInstaller bundles the interpreter, Qt, soundcard (with its cffi backend), websockets,
requests and certifi into one windowed executable. Python is not required on the target machine.

```powershell
cd D:/AWS/LectMate/LectMateDesktop
.venv\Scripts\python.exe -m pip install -r requirements.txt -r requirements-build.txt
powershell -NoProfile -ExecutionPolicy Bypass -File build.ps1
```

Output: `dist/LectMate.exe` (about 80 MB). See [PACKAGING.md](PACKAGING.md) for icon regeneration,
the one-file layout, bundled data paths, and smoke-test commands.

## Tests

```powershell
cd D:/AWS/LectMate/LectMateDesktop
.venv\Scripts\python.exe -m pytest -q
$env:QT_QPA_PLATFORM='offscreen'; .venv\Scripts\python.exe -m pytest tests/test_ui_smoke.py -q
```

Tests cover: native-derived signature vectors, HTTP form/multipart shape, signing and `206`
resync, retries, time sync, summary parsing/polling, file pipeline polling, ASR framing/offset/
watchdogs/pause-resume, translation AUTH, recorder WAV/backfill/checkpoint, live journal atomic
writes, history store/legacy loading/rename/delete/summary persistence, streamed live/file history,
English/简体中文 UI construction, playback helpers/speed/seek, open-folder wiring, and non-blocking
live stop.

CLI smoke (also used on the packaged exe):

```powershell
.venv\Scripts\python.exe main.py --smoke
.venv\Scripts\python.exe main.py --smoke --lang zh_CN
```

Live probe (hits real services; not part of pytest):

```powershell
.venv\Scripts\python.exe scripts/live_probe.py
```

## Limits

- The services are unofficial and can change without notice.
- Signing constants (`appKey`, `keyId`, keys) are tied to `classtranslate 2.4.2`; changing them
  requires new native analysis.
- Live capture uses WASAPI through `soundcard`; "system" loopback records the default output
  device (or the one selected on the Live page), not per-application streams.
- UI language changes take effect after restart; default is Simplified Chinese.
- Playback uses the Windows QtMultimedia backend; WAV/MP3 are the best-tested containers.
- Duration metadata for non-WAV files uses `mutagen`; unsupported containers skip the guard.
- ASR history is session-local; there is no Room-compatible database import/export.

## Disclaimer

This project is an independent, unofficial reimplementation made for interoperability and research.
It is **not affiliated with, endorsed by, sponsored by, or in any way connected to 网易有道
(NetEase Youdao)** or the publishers of LectMate / ClassTranslate. 本项目与网易有道无任何关联，
未获其授权或认可。

All product names, logos, and trademarks are the property of their respective owners. No vendor
binaries or assets are redistributed here; the notes under `references/` contain protocol values
recovered from a locally installed copy of the app. Requests from this client hit the vendor's
live services, so using it is subject to their terms and to applicable law.

## License

BSD-3-Clause. See [LICENSE](LICENSE). The Android protocol notes under
`references/` describe a third-party app and grant no rights to it.
