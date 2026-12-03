"""Audio capture (16 kHz / mono / PCM16) and streaming WAV files.

Microphones, speaker loopback (system audio) or both can be captured.  The
recorder pushes every captured block to ``on_pcm`` as raw little-endian PCM16
bytes.  ``on_level`` receives a 0..1 RMS level for meters.  A local WAV file
is optional; when requested the 44-byte header is written immediately with
streaming (unknown) sizes and the RIFF/data sizes are backfilled on stop.
"""

from __future__ import annotations

import math
import struct
import sys
import threading
import time
import warnings
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

# The WASAPI backend is imported on first use, never while the module is
# imported by the Qt UI.  Importing soundcard initializes COM on the calling
# thread; doing that before QApplication would leave the GUI thread in an MTA
# and break Qt's OleInitialize (RPC_E_CHANGED_MODE / 0x80010106).
_UNLOADED = object()
soundcard: object | None = _UNLOADED  # type: ignore[assignment]


def _soundcard_backend():  # noqa: ANN202 - module or None
    """Return the soundcard module, importing it on first use.

    Tests inject a fake by assigning ``lectmate.audio.soundcard``; an explicit
    ``None`` keeps the "backend unavailable" path without importing the real
    module.
    """

    global soundcard
    backend = soundcard
    if backend is _UNLOADED:
        try:
            import soundcard as backend  # noqa: F401
        except Exception:  # pragma: no cover - native backend may be absent
            backend = None
        if backend is not None:
            # WASAPI flags a discontinuity when the engine drops/glitches a
            # buffer.  soundcard emits this on every occurrence; for ASR the
            # next 100 ms block is enough, so keep the console clean.
            warnings.filterwarnings(
                "ignore",
                message="data discontinuity in recording",
                category=RuntimeWarning,
            )
        soundcard = backend
    return backend

def audio_backend_available() -> bool:
    """Return true when the native soundcard backend imported successfully."""

    return _soundcard_backend() is not None


SAMPLE_RATE = 16_000
CHANNELS = 1
BITS_PER_SAMPLE = 16
SAMPLE_WIDTH = BITS_PER_SAMPLE // 8  # bytes per sample
FRAME_BYTES = CHANNELS * SAMPLE_WIDTH
BLOCK_FRAMES = SAMPLE_RATE // 10  # 100 ms
BLOCK_BYTES = BLOCK_FRAMES * FRAME_BYTES

# Values used by the Android client for the first, streamed WAV frame.
STREAM_RIFF_SIZE = 0x7FFFFFF7  # INT_MAX - 8
STREAM_DATA_SIZE = 0x7FFFFFD3  # INT_MAX - 44

_WAV_HEADER = struct.Struct("<4sI4s4sIHHIIHH4sI")


class AudioUnavailableError(RuntimeError):
    """Raised when no usable audio input device/stream can be opened."""


def wav_header(
    sample_rate: int = SAMPLE_RATE,
    channels: int = CHANNELS,
    bits: int = BITS_PER_SAMPLE,
    riff_size: int = STREAM_RIFF_SIZE,
    data_size: int = STREAM_DATA_SIZE,
) -> bytes:
    """Build the canonical 44-byte PCM WAV header."""

    block_align = channels * bits // 8
    byte_rate = sample_rate * block_align
    return _WAV_HEADER.pack(
        b"RIFF",
        riff_size,
        b"WAVE",
        b"fmt ",
        16,  # PCM fmt chunk size
        1,  # PCM
        channels,
        sample_rate,
        byte_rate,
        block_align,
        bits,
        b"data",
        data_size,
    )


class WavWriter:
    """Append-only PCM writer with delayed header size backfill."""

    def __init__(
        self,
        path: str | Path,
        sample_rate: int = SAMPLE_RATE,
        channels: int = CHANNELS,
        bits: int = BITS_PER_SAMPLE,
    ) -> None:
        self.path = Path(path)
        self.sample_rate = sample_rate
        self.channels = channels
        self.bits = bits
        self._lock = threading.Lock()
        self._closed = False
        self._pcm_bytes = 0
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._fh = self.path.open("wb")
        self._fh.write(self._header(STREAM_RIFF_SIZE, STREAM_DATA_SIZE))
        self._fh.flush()

    def _header(self, riff_size: int, data_size: int) -> bytes:
        return wav_header(
            sample_rate=self.sample_rate,
            channels=self.channels,
            bits=self.bits,
            riff_size=riff_size,
            data_size=data_size,
        )

    @property
    def pcm_bytes(self) -> int:
        with self._lock:
            return self._pcm_bytes

    def write(self, pcm: bytes) -> None:
        if not pcm:
            return
        with self._lock:
            if self._closed:
                return
            self._fh.write(pcm)
            self._pcm_bytes += len(pcm)
            # Flush periodically so a crash leaves recoverable audio.  The
            # header is still a streaming header until checkpoint/close.
            self._fh.flush()

    def checkpoint(self) -> None:
        """Rewrite the RIFF/data sizes for the PCM written so far.

        Called periodically while recording so a crash leaves a playable WAV
        instead of a stream-sized placeholder header.  Cheap: 44-byte rewrite.
        """
        with self._lock:
            if self._closed:
                return
            total = 44 + self._pcm_bytes
            try:
                self._fh.seek(0)
                self._fh.write(self._header(total - 8, self._pcm_bytes))
                self._fh.seek(0, 2)
                self._fh.flush()
            except (OSError, ValueError):
                pass

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            total = 44 + self._pcm_bytes
            try:
                self._fh.seek(0)
                self._fh.write(self._header(total - 8, self._pcm_bytes))
                self._fh.truncate(total)
            finally:
                self._fh.close()

    def __enter__(self) -> "WavWriter":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()


def _pcm_level(pcm: bytes) -> float:
    """Return RMS amplitude normalised to 0..1 without numpy."""

    count = len(pcm) // 2
    if count <= 0:
        return 0.0
    # ``array`` would copy; struct.iter_unpack keeps this allocation-light
    # enough for 100 ms frames.
    total = 0
    peak = 0
    for (sample,) in struct.iter_unpack("<h", pcm):
        total += sample * sample
        if sample < 0:
            sample = -sample
        if sample > peak:
            peak = sample
    rms = math.sqrt(total / count) / 32768.0
    # Blend RMS with peak so quiet speech still moves the meter a little.
    return max(0.0, min(1.0, rms * 0.75 + (peak / 32768.0) * 0.25))


AUDIO_SOURCES = ("mic", "system", "both")


@dataclass(frozen=True)
class AudioDevice:
    """A selectable audio endpoint.

    ``loopback`` is true for speaker loopback endpoints, which capture what
    the computer is playing rather than a physical microphone.
    """

    id: str
    name: str
    loopback: bool = False


def _describe_device(device, loopback: bool) -> AudioDevice | None:  # noqa: ANN001
    try:
        return AudioDevice(id=str(device.id), name=str(device.name), loopback=loopback)
    except Exception:
        return None


def list_audio_devices() -> list[AudioDevice]:
    """Return microphones first, then speaker loopback endpoints.

    Returns an empty list when the native backend is unavailable; it never
    raises.
    """

    backend = _soundcard_backend()
    if backend is None:
        return []
    devices: list[AudioDevice] = []
    seen: set[str] = set()

    def add(items, loopback: bool, only_loopback: bool | None = None) -> None:  # noqa: ANN001
        try:
            candidates = list(items)
        except Exception:
            return
        for device in candidates:
            try:
                if only_loopback is not None and bool(
                    getattr(device, "isloopback", False)
                ) != only_loopback:
                    continue
            except Exception:
                continue
            described = _describe_device(device, loopback)
            if described is None or described.id in seen:
                continue
            seen.add(described.id)
            devices.append(described)

    try:
        add(backend.all_microphones(include_loopback=False), False)
    except Exception:
        pass
    try:
        add(backend.all_microphones(include_loopback=True), True, only_loopback=True)
    except Exception:
        pass
    return devices


def default_microphone() -> AudioDevice | None:
    """Return the system default microphone, or ``None`` when unavailable."""

    backend = _soundcard_backend()
    if backend is None:
        return None
    try:
        device = backend.default_microphone()
    except Exception:
        return None
    if device is None:
        return None
    return _describe_device(device, False)


def default_speaker() -> AudioDevice | None:
    """Return the system default speaker as a loopback endpoint."""

    backend = _soundcard_backend()
    if backend is None:
        return None
    try:
        device = backend.default_speaker()
    except Exception:
        return None
    if device is None:
        return None
    return _describe_device(device, True)


def _float_frames_to_pcm(data, count: int) -> bytes:  # noqa: ANN001
    """Convert ``(N, 1)`` float frames in -1..1 to clipped PCM16 little-endian."""

    try:
        available = min(int(count), len(data))
    except Exception:
        return b""
    out = bytearray(available * FRAME_BYTES)
    for index in range(available):
        try:
            frame = data[index]
            try:
                sample = frame[0]
            except (TypeError, IndexError, KeyError):
                sample = frame
            value = float(sample)
        except Exception:
            value = 0.0
        if not math.isfinite(value):
            value = 0.0
        elif value > 1.0:
            value = 1.0
        elif value < -1.0:
            value = -1.0
        scaled = int(round(value * 32768.0))
        if scaled > 32767:
            scaled = 32767
        elif scaled < -32768:
            scaled = -32768
        struct.pack_into("<h", out, index * FRAME_BYTES, scaled)
    return bytes(out)


def _mix_pcm(first: bytes, second: bytes) -> bytes:
    """Sum two PCM16 blocks (zero-padding the shorter) and clip to int16."""

    size = max(len(first), len(second))
    size -= size % FRAME_BYTES
    out = bytearray(size)
    for offset in range(0, size, FRAME_BYTES):
        left = (
            struct.unpack_from("<h", first, offset)[0]
            if offset + FRAME_BYTES <= len(first)
            else 0
        )
        right = (
            struct.unpack_from("<h", second, offset)[0]
            if offset + FRAME_BYTES <= len(second)
            else 0
        )
        mixed = left + right
        if mixed > 32767:
            mixed = 32767
        elif mixed < -32768:
            mixed = -32768
        struct.pack_into("<h", out, offset, mixed)
    return bytes(out)


class AudioRecorder:
    """Capture 16 kHz mono PCM16 from a microphone, loopback or both."""

    def __init__(
        self,
        on_pcm: Callable[[bytes], None],
        on_level: Callable[[float], None] | None = None,
        *,
        source: str = "mic",
        mic_device: str | None = None,
        system_device: str | None = None,
        sample_rate: int = SAMPLE_RATE,
        block_frames: int = BLOCK_FRAMES,
        clock: Callable[[], float] | None = None,
        checkpoint_interval: float = 2.0,
    ) -> None:
        if sample_rate != SAMPLE_RATE:
            raise ValueError("LectMate ASR requires 16000 Hz capture")
        if source not in AUDIO_SOURCES:
            raise ValueError(f"Unsupported audio source: {source!r}")
        self.on_pcm = on_pcm
        self.on_level = on_level
        self.source = source
        self.mic_device = (mic_device or "").strip()
        self.system_device = (system_device or "").strip()
        self.sample_rate = sample_rate
        self.block_frames = block_frames
        self._clock = clock or time.monotonic
        self._lock = threading.RLock()
        self._streams: list[tuple[str, object, object]] = []
        self._threads: list[threading.Thread] = []
        self._mixer_thread: threading.Thread | None = None
        self._mix_slots: dict[str, bytes] | None = None
        self._mix_lock = threading.Lock()
        self._mix_event = threading.Event()
        self._writer: WavWriter | None = None
        self._stop_event = threading.Event()
        self._pause_event = threading.Event()
        self._open = False
        self._paused = False
        self._elapsed_anchor: float | None = None
        self._elapsed_accum_ms = 0.0
        self._callback_error: Exception | None = None
        self._checkpoint_interval = max(0.25, float(checkpoint_interval))
        self._checkpoint_stop = threading.Event()
        self._checkpoint_thread: threading.Thread | None = None

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._open and not self._paused

    @property
    def is_paused(self) -> bool:
        with self._lock:
            return self._open and self._paused

    @property
    def callback_error(self) -> Exception | None:
        with self._lock:
            return self._callback_error

    def start(self, wav_path: str | None = None) -> None:
        """Open the audio endpoints, start capture and optionally a WAV file."""

        with self._lock:
            if self._open:
                return
            backend = _soundcard_backend()
            if backend is None:
                raise AudioUnavailableError(self._backend_missing_message())
            self._writer = None
            self._streams = []
            self._threads = []
            self._mixer_thread = None
            self._mix_slots = None
            self._mix_event = threading.Event()
            self._stop_event = threading.Event()
            self._pause_event = threading.Event()
            self._callback_error = None
            self._elapsed_accum_ms = 0.0
            self._elapsed_anchor = self._clock()
            self._open = True
            self._paused = False

        try:
            wanted: list[tuple[str, object]] = []
            if self.source in ("mic", "both"):
                wanted.append(("mic", self._resolve_microphone(backend)))
            if self.source in ("system", "both"):
                wanted.append(("system", self._resolve_loopback(backend)))

            for kind, device in wanted:
                cm, stream = self._open_stream(device)
                with self._lock:
                    self._streams.append((kind, cm, stream))

            writer = WavWriter(wav_path, sample_rate=self.sample_rate) if wav_path else None
            if writer is not None:
                with self._lock:
                    self._writer = writer

            if self.source == "both":
                mix_slots: dict[str, bytes] = {}
                with self._lock:
                    self._mix_slots = mix_slots
                threads = [
                    threading.Thread(
                        target=self._capture_loop,
                        args=(kind, stream),
                        name=f"lectmate-capture-{kind}",
                        daemon=True,
                    )
                    for kind, _cm, stream in self._streams
                ]
                mixer = threading.Thread(
                    target=self._mixer_loop,
                    args=(self._mix_event,),
                    name="lectmate-mixer",
                    daemon=True,
                )
                with self._lock:
                    self._mixer_thread = mixer
                threads.append(mixer)
            else:
                kind, _cm, stream = self._streams[0]
                threads = [
                    threading.Thread(
                        target=self._capture_loop,
                        args=(kind, stream),
                        name=f"lectmate-capture-{kind}",
                        daemon=True,
                    )
                ]

            # Publish the thread list before any thread can run.
            with self._lock:
                self._threads = threads
            for thread in threads:
                thread.start()
            self._start_checkpoint_thread(writer)
        except Exception as exc:
            self.stop()
            with self._lock:
                self._elapsed_accum_ms = 0.0
                self._elapsed_anchor = None
            raise AudioUnavailableError(self._unavailable_message(exc)) from exc

    @staticmethod
    def _backend_missing_message() -> str:
        if getattr(sys, "frozen", False):
            return (
                "The bundled audio backend failed to load. Reinstall LectMate "
                "Desktop and check the Windows sound settings."
            )
        return (
            "The 'soundcard' audio backend is not available. Install it with "
            "`pip install soundcard`, check that an audio device is connected, "
            "then restart LectMate."
        )

    @staticmethod
    def _unavailable_message(exc: Exception | None) -> str:
        detail = f" (audio backend: {exc})" if exc is not None else ""
        if getattr(sys, "frozen", False):
            return (
                "No usable audio input was found. Connect an audio device and "
                "check the Windows sound settings; if capture still fails, "
                "reinstall LectMate Desktop." + detail
            )
        return (
            "No usable audio input was found. Install or repair the 'soundcard' "
            "audio backend (`pip install soundcard`), connect an audio device, "
            "and check the Windows sound settings before recording." + detail
        )

    def _resolve_microphone(self, backend) -> object:  # noqa: ANN001
        if self.mic_device:
            device = backend.get_microphone(
                id=self.mic_device, include_loopback=False
            )
        else:
            device = backend.default_microphone()
        if device is None:
            raise AudioUnavailableError("No microphone input device is available.")
        return device

    def _resolve_loopback(self, backend) -> object:  # noqa: ANN001
        if self.system_device:
            device = backend.get_microphone(
                id=self.system_device, include_loopback=True
            )
            if device is None:
                raise AudioUnavailableError("System audio loopback device not found.")
            return device
        speaker = backend.default_speaker()
        if speaker is None:
            raise AudioUnavailableError("No speaker loopback device is available.")
        try:
            device = backend.get_microphone(
                id=str(speaker.id), include_loopback=True
            )
        except Exception:
            device = backend.get_microphone(
                id=str(speaker.name), include_loopback=True
            )
        if device is None:
            raise AudioUnavailableError("No speaker loopback device is available.")
        return device

    def _open_stream(self, device) -> tuple[object, object]:  # noqa: ANN001
        cm = device.recorder(
            samplerate=self.sample_rate,
            channels=CHANNELS,
            blocksize=self.block_frames,
        )
        try:
            stream = cm.__enter__()
        except Exception:
            try:
                cm.__exit__(None, None, None)
            except Exception:
                pass
            raise
        return cm, stream

    def _start_checkpoint_thread(self, writer: WavWriter | None) -> None:
        self._checkpoint_stop.clear()
        if writer is None:
            return

        def run() -> None:
            while not self._checkpoint_stop.wait(self._checkpoint_interval):
                try:
                    writer.checkpoint()
                except Exception:
                    return

        thread = threading.Thread(
            target=run, name="lectmate-wav-checkpoint", daemon=True
        )
        self._checkpoint_thread = thread
        thread.start()

    def _stop_checkpoint_thread(self) -> None:
        self._checkpoint_stop.set()
        thread = self._checkpoint_thread
        self._checkpoint_thread = None
        if (
            thread is not None
            and thread is not threading.current_thread()
            and thread.ident is not None
        ):
            thread.join(timeout=1.0)

    def _capture_loop(self, kind: str, stream) -> None:  # noqa: ANN001
        try:
            while not self._stop_event.is_set():
                data = stream.record(numframes=self.block_frames)
                if self._stop_event.is_set():
                    return
                pcm = _float_frames_to_pcm(data, self.block_frames)
                if not pcm:
                    continue
                if self._pause_event.is_set():
                    # Keep the hardware stream open; drop paused audio.
                    continue
                if self.source == "both":
                    self._push_block(kind, pcm)
                else:
                    self._emit(pcm)
        except Exception as exc:
            self._record_error(exc)

    def _push_block(self, kind: str, pcm: bytes) -> None:
        if self._stop_event.is_set():
            return
        with self._mix_lock:
            if self._mix_slots is None:
                return
            # Keep only the freshest block per source; one endpoint must never
            # evict the other's block.
            self._mix_slots[kind] = pcm
        self._mix_event.set()

    def _mixer_loop(self, mix_event: threading.Event) -> None:
        silence = bytes(self.block_frames * FRAME_BYTES)
        try:
            while not self._stop_event.is_set():
                mix_event.wait(0.05)
                mix_event.clear()
                with self._mix_lock:
                    slots = self._mix_slots
                    if slots is None:
                        continue
                    latest = dict(slots)
                if len(latest) < 2 and self.source == "both":
                    # Let the peer endpoint deliver its matching 100 ms block;
                    # otherwise the two sources would land in separate mixes.
                    mix_event.wait(min(0.02, self.block_frames / SAMPLE_RATE))
                    mix_event.clear()
                    with self._mix_lock:
                        if slots is not None:
                            latest.update(slots)
                with self._mix_lock:
                    if slots is not None:
                        slots.clear()
                if not latest:
                    continue
                if self._stop_event.is_set():
                    return
                if self._pause_event.is_set():
                    continue
                mixed = _mix_pcm(
                    latest.get("mic", silence), latest.get("system", silence)
                )
                self._emit(mixed)
        except Exception as exc:
            self._record_error(exc)

    def _emit(self, pcm: bytes) -> None:
        with self._lock:
            if not self._open or self._paused:
                return
            writer = self._writer
        if writer is not None:
            try:
                writer.write(pcm)
            except Exception as exc:
                with self._lock:
                    self._callback_error = exc
        try:
            self.on_pcm(pcm)
        except Exception as exc:
            with self._lock:
                self._callback_error = exc
        if self.on_level is not None:
            try:
                self.on_level(_pcm_level(pcm))
            except Exception as exc:
                with self._lock:
                    self._callback_error = exc
                self._stop_event.set()

    def _record_error(self, exc: Exception) -> None:
        with self._lock:
            if self._callback_error is None:
                self._callback_error = exc
        self._stop_event.set()

    def pause(self) -> None:
        """Discard captured audio while keeping streams open; freeze elapsed."""

        with self._lock:
            if not self._open or self._paused:
                return
            self._paused = True
            self._pause_event.set()
            with self._mix_lock:
                if self._mix_slots is not None:
                    self._mix_slots.clear()
            self._freeze_elapsed_locked()
            writer = self._writer
        if writer is not None:
            try:
                writer.checkpoint()
            except Exception:
                pass

    def resume(self) -> None:
        """Resume capture after :meth:`pause`, appending to the same WAV."""

        with self._lock:
            if not self._open or not self._paused:
                return
            self._paused = False
            self._pause_event.clear()
            self._elapsed_anchor = self._clock()

    def stop(self) -> None:
        """Stop capture and finalise the WAV file.  Safe to call twice."""

        with self._lock:
            if not self._open:
                return
            self._open = False
            self._paused = False
            self._freeze_elapsed_locked()
            self._stop_event.set()
            self._pause_event.clear()
            self._mix_event.set()
            with self._mix_lock:
                self._mix_slots = None
            streams = self._streams
            self._streams = []
            threads = self._threads
            self._threads = []
            self._mixer_thread = None
            writer = self._writer
            self._writer = None
        try:
            self._stop_checkpoint_thread()
            current = threading.current_thread()
            for thread in threads:
                if thread is current or thread.ident is None:
                    continue
                try:
                    thread.join(timeout=1.0)
                except RuntimeError:
                    pass
        finally:
            for _kind, cm, _stream in streams:
                try:
                    cm.__exit__(None, None, None)
                except Exception:
                    pass
            if writer is not None:
                writer.close()

    close = stop

    def _freeze_elapsed_locked(self) -> None:
        if self._elapsed_anchor is not None:
            self._elapsed_accum_ms += max(
                0.0, (self._clock() - self._elapsed_anchor) * 1000.0
            )
            self._elapsed_anchor = None

    @property
    def elapsed_ms(self) -> int:
        with self._lock:
            ms = self._elapsed_accum_ms
            if self._elapsed_anchor is not None:
                ms += max(0.0, (self._clock() - self._elapsed_anchor) * 1000.0)
            return max(0, int(ms))
