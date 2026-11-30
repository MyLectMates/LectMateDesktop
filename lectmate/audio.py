"""Microphone capture (16 kHz / mono / PCM16) and streaming WAV files.

The recorder pushes every captured frame to ``on_pcm`` as raw little-endian
PCM16 bytes.  ``on_level`` receives a 0..1 RMS level for meters.  A local WAV
file is optional; when requested the 44-byte header is written immediately
with streaming (unknown) sizes and the RIFF/data sizes are backfilled on stop.
"""

from __future__ import annotations

import math
import struct
import threading
import time
from pathlib import Path
from typing import Callable

try:  # Imported lazily at capture time, but exposed for test injection.
    import sounddevice as sounddevice
except Exception:  # pragma: no cover - PortAudio/library may be absent
    sounddevice = None  # type: ignore[assignment]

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


class MicrophoneRecorder:
    """Capture 16 kHz mono PCM16 from the default (or selected) input."""

    def __init__(
        self,
        on_pcm: Callable[[bytes], None],
        on_level: Callable[[float], None] | None = None,
        device: int | None = None,
        sample_rate: int = SAMPLE_RATE,
        block_frames: int = BLOCK_FRAMES,
        clock: Callable[[], float] | None = None,
        checkpoint_interval: float = 2.0,
    ) -> None:
        if sample_rate != SAMPLE_RATE:
            raise ValueError("LectMate ASR requires 16000 Hz capture")
        self.on_pcm = on_pcm
        self.on_level = on_level
        self.device = device
        self.sample_rate = sample_rate
        self.block_frames = block_frames
        self._clock = clock or time.monotonic
        self._lock = threading.RLock()
        self._stream = None
        self._writer: WavWriter | None = None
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
        """Open the input stream and optionally start a local WAV file."""

        with self._lock:
            if self._open:
                return
            writer = WavWriter(wav_path, sample_rate=self.sample_rate) if wav_path else None
            try:
                sd = sounddevice
                if sd is None:
                    import sounddevice as sd  # noqa: F811
            except Exception as exc:  # pragma: no cover - dependency missing
                if writer:
                    writer.close()
                raise AudioUnavailableError(
                    "The audio backend 'sounddevice' is not available. "
                    "Install it with `pip install sounddevice` and restart LectMate."
                ) from exc

            stream = None
            try:
                stream = sd.RawInputStream(
                    samplerate=self.sample_rate,
                    channels=CHANNELS,
                    dtype="int16",
                    blocksize=self.block_frames,
                    device=self.device,
                    callback=self._audio_callback,
                )
                # Publish state before start(): PortAudio may invoke the
                # callback from its own thread immediately.
                self._stream = stream
                self._writer = writer
                self._callback_error = None
                self._elapsed_accum_ms = 0.0
                self._elapsed_anchor = self._clock()
                self._open = True
                self._paused = False
                self._start_checkpoint_thread(writer)
                stream.start()
                if not getattr(stream, "active", True):
                    raise RuntimeError("input stream failed to become active")
            except Exception as exc:
                self._open = False
                self._paused = False
                self._stream = None
                self._writer = None
                self._stop_checkpoint_thread()
                if stream is not None:
                    try:
                        stream.close()
                    except Exception:
                        pass
                if writer:
                    writer.close()
                raise AudioUnavailableError(
                    "No usable microphone input was found. Connect a microphone "
                    "and check the Windows sound input settings before recording. "
                    f"(audio backend: {exc})"
                ) from exc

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
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=1.0)

    def _audio_callback(self, indata, frames, time_info, status) -> None:  # noqa: ANN001
        # RawInputStream hands us a ctypes buffer; copy exactly the valid
        # prefix (``frames`` * 2 bytes) before the backend reuses it.
        try:
            pcm = bytes(memoryview(indata).cast("B")[: int(frames) * FRAME_BYTES])
        except Exception:
            try:
                pcm = bytes(indata)
            except Exception:
                return
        if not pcm:
            return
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

    def pause(self) -> None:
        """Stop capturing but keep the WAV file open for a later resume."""

        with self._lock:
            if not self._open or self._paused:
                return
            self._paused = True
            self._freeze_elapsed_locked()
            writer = self._writer
            stream = self._stream
        if writer is not None:
            try:
                writer.checkpoint()
            except Exception:
                pass
        if stream is not None:
            try:
                stream.stop()
            except Exception:
                pass

    def resume(self) -> None:
        """Restart capture after :meth:`pause`, appending to the same WAV."""

        with self._lock:
            if not self._open or not self._paused:
                return
            stream = self._stream
            # Publish the active state before start(): a backend may invoke
            # the callback synchronously from start().
            self._paused = False
            self._elapsed_anchor = self._clock()
        if stream is None:
            return
        try:
            stream.start()
            if not getattr(stream, "active", True):
                raise RuntimeError("input stream failed to become active")
        except Exception as exc:
            with self._lock:
                self._paused = True
                self._freeze_elapsed_locked()
            raise AudioUnavailableError(
                "Could not resume microphone capture. Check the input device "
                "and reconnect the microphone before resuming. "
                f"(audio backend: {exc})"
            ) from exc

    def stop(self) -> None:
        """Stop capture and finalise the WAV file.  Safe to call twice."""

        with self._lock:
            if not self._open:
                return
            self._open = False
            self._paused = False
            self._freeze_elapsed_locked()
            stream = self._stream
            self._stream = None
            writer = self._writer
            self._writer = None
        self._stop_checkpoint_thread()
        if stream is not None:
            try:
                stream.stop()
            except Exception:
                pass
            try:
                stream.close()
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
