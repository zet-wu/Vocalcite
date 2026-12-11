from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Optional

import numpy as np

SHORT_TRACK_THRESHOLD_SEC = 35.0
SEGMENT_DURATION_SEC = 10.0
SEGMENT_START_RATIOS = (0.20, 0.45, 0.70)
TARGET_SAMPLE_RATE = 16000
QT_DECODE_IDLE_TIMEOUT_SEC = 15.0


class VadCancelledError(Exception):
    """Raised when audio decoding or VAD scanning is cancelled."""


def _is_executable_file(path: Path) -> bool:
    if not path.is_file():
        return False
    if sys.platform == "win32":
        return True
    return os.access(path, os.X_OK)


def _find_bundled_ffmpeg() -> Optional[str]:
    """Locate a bundled ffmpeg executable in frozen PyInstaller runtime directories."""
    exe_name = "ffmpeg.exe" if sys.platform == "win32" else "ffmpeg"
    base_dirs: list[Path] = []
    if getattr(sys, "frozen", False):
        base_dirs.append(Path(sys.executable).resolve().parent)
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        base_dirs.append(Path(meipass))

    for base_dir in base_dirs:
        for candidate in (base_dir / exe_name, base_dir / "bin" / exe_name):
            if _is_executable_file(candidate):
                return str(candidate.resolve())
    return None


def resolve_ffmpeg(configured_path: str = "") -> Optional[str]:
    """
    Resolve the external ffmpeg executable path.

    If ``configured_path`` is non-empty, validate and resolve it directly
    (expanding user tilde and checking ``shutil.which`` for bare command names).
    If ``configured_path`` is empty, check bundled PyInstaller locations first
    and then fall back to ``shutil.which("ffmpeg")``.
    """
    cleaned = (configured_path or "").strip()
    if cleaned:
        candidate = Path(cleaned).expanduser()
        if _is_executable_file(candidate):
            return str(candidate.resolve())
        which_match = shutil.which(cleaned)
        if which_match:
            return which_match
        return None

    bundled = _find_bundled_ffmpeg()
    if bundled is not None:
        return bundled

    return shutil.which("ffmpeg")


def is_ffmpeg_available(configured_path: str = "") -> tuple[bool, str]:
    """
    Check whether an external ffmpeg executable is available.

    Returns ``(True, resolved_path)`` when usable, or ``(False, reason)`` otherwise.
    """
    resolved = resolve_ffmpeg(configured_path)
    if resolved:
        return True, resolved

    cleaned = (configured_path or "").strip()
    if cleaned:
        return False, f"Configured ffmpeg path was not found or is not executable: {cleaned}"
    return False, "ffmpeg executable was not found in system PATH."


def is_qt_decoder_available() -> bool:
    """Return True when PySide6's QtMultimedia QAudioDecoder can be imported."""
    try:
        from PySide6.QtMultimedia import QAudioDecoder, QAudioFormat  # noqa: F401
    except Exception:
        return False
    return True


def is_audio_decoder_available(configured_ffmpeg_path: str = "") -> tuple[bool, str]:
    """
    Check whether audio decoding is available (QtMultimedia QAudioDecoder first,
    with optional external ffmpeg fallback).
    """
    cleaned = (configured_ffmpeg_path or "").strip()
    qt_ok = is_qt_decoder_available()

    if cleaned:
        ff_ok, ff_detail = is_ffmpeg_available(cleaned)
        if ff_ok:
            if qt_ok:
                return True, f"内置 QtMultimedia 解码器（外部 ffmpeg 回退：{ff_detail}）"
            return True, ff_detail
        if qt_ok:
            return False, f"指定的外部 ffmpeg 不可用：{cleaned}（留空则默认使用内置 QtMultimedia 解码器）"
        return False, ff_detail

    if qt_ok:
        fallback_ffmpeg = resolve_ffmpeg("")
        if fallback_ffmpeg:
            return True, f"内置 QtMultimedia 解码器（外部 ffmpeg 回退：{fallback_ffmpeg}）"
        return True, "内置 QtMultimedia 解码器（无需外部 ffmpeg）"

    return is_ffmpeg_available("")


def compute_sample_segments(duration_sec: float) -> Optional[list[tuple[float, float]]]:
    """
    Compute decode segments ``[(start_sec, length_sec), ...]`` for VAD.

    Returns ``None`` when ``duration_sec <= 35.0`` (or unknown ``<= 0``), indicating
    that the full track should be decoded. For tracks longer than 35 seconds, returns
    three 10-second segments starting at 20%, 45%, and 70% of ``duration_sec``.
    """
    if duration_sec <= 0.0 or duration_sec <= SHORT_TRACK_THRESHOLD_SEC:
        return None

    return [
        (round(duration_sec * ratio, 3), SEGMENT_DURATION_SEC)
        for ratio in SEGMENT_START_RATIOS
    ]


def _convert_qt_buffer_to_float32_mono(buf) -> np.ndarray:
    """Convert a Qt QAudioBuffer into a 1D 16 kHz mono float32 numpy array."""
    from PySide6.QtMultimedia import QAudioFormat

    if not buf.isValid() or buf.byteCount() <= 0:
        return np.empty(0, dtype=np.float32)

    raw = bytes(buf.constData())
    if not raw:
        return np.empty(0, dtype=np.float32)

    fmt = buf.format()
    sample_fmt = fmt.sampleFormat()
    if sample_fmt == QAudioFormat.SampleFormat.Float:
        usable = len(raw) - (len(raw) % 4)
        samples = np.frombuffer(raw[:usable], dtype=np.float32).copy()
    elif sample_fmt == QAudioFormat.SampleFormat.Int16:
        usable = len(raw) - (len(raw) % 2)
        samples = np.frombuffer(raw[:usable], dtype=np.int16).astype(np.float32) / 32768.0
    elif sample_fmt == QAudioFormat.SampleFormat.Int32:
        usable = len(raw) - (len(raw) % 4)
        samples = np.frombuffer(raw[:usable], dtype=np.int32).astype(np.float32) / 2147483648.0
    elif sample_fmt == QAudioFormat.SampleFormat.UInt8:
        samples = (np.frombuffer(raw, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
    else:
        raise RuntimeError(f"Unsupported QAudioBuffer sample format: {sample_fmt}")

    if samples.size == 0:
        return np.empty(0, dtype=np.float32)

    channels = max(1, int(fmt.channelCount()))
    if channels > 1:
        frame_count = samples.size // channels
        if frame_count <= 0:
            return np.empty(0, dtype=np.float32)
        samples = samples[: frame_count * channels].reshape(frame_count, channels).mean(axis=1)

    sample_rate = int(fmt.sampleRate())
    if sample_rate > 0 and sample_rate != TARGET_SAMPLE_RATE and samples.size > 1:
        target_len = max(1, int(round(samples.size * TARGET_SAMPLE_RATE / sample_rate)))
        src_x = np.linspace(0.0, 1.0, samples.size, endpoint=False)
        dst_x = np.linspace(0.0, 1.0, target_len, endpoint=False)
        samples = np.interp(dst_x, src_x, samples).astype(np.float32)

    return samples.astype(np.float32, copy=False)


def _decode_with_qt(
    file_path: Path,
    duration_sec: float,
    cancel_event: Optional[threading.Event] = None,
) -> list[tuple[float, np.ndarray]]:
    """
    Decode audio using PySide6's built-in QtMultimedia QAudioDecoder (backed by
    Qt's bundled FFmpeg plugin on Qt 6.5+).

    Requires an active ``QCoreApplication`` instance in the process.
    """
    if cancel_event is not None and cancel_event.is_set():
        raise VadCancelledError("VAD decoding cancelled.")

    from PySide6.QtCore import QCoreApplication, QEventLoop, QTimer, QUrl
    from PySide6.QtMultimedia import QAudioDecoder, QAudioFormat

    if QCoreApplication.instance() is None:
        raise RuntimeError("QCoreApplication is not initialized; QAudioDecoder unavailable.")

    segments = compute_sample_segments(duration_sec)
    if segments is None:
        target_windows: Optional[list[tuple[float, int, int]]] = None
        segment_chunks: list[list[np.ndarray]] = [[]]
        max_end_sample: Optional[int] = None
    else:
        target_windows = [
            (
                start_sec,
                int(round(start_sec * TARGET_SAMPLE_RATE)),
                int(round((start_sec + seg_len_sec) * TARGET_SAMPLE_RATE)),
            )
            for start_sec, seg_len_sec in segments
        ]
        segment_chunks = [[] for _ in target_windows]
        max_end_sample = max(end_idx for _start, _s, end_idx in target_windows)

    decoder = QAudioDecoder()
    fmt = QAudioFormat()
    fmt.setSampleRate(TARGET_SAMPLE_RATE)
    fmt.setChannelCount(1)
    fmt.setSampleFormat(QAudioFormat.SampleFormat.Float)
    decoder.setAudioFormat(fmt)
    decoder.setSource(QUrl.fromLocalFile(str(file_path.resolve())))

    loop = QEventLoop()
    cursor_samples = 0
    error_message: Optional[str] = None
    cancelled = False
    last_activity = time.monotonic()

    def _on_buffer_ready() -> None:
        nonlocal cursor_samples, last_activity, cancelled, error_message
        last_activity = time.monotonic()
        while decoder.bufferAvailable():
            if cancel_event is not None and cancel_event.is_set():
                cancelled = True
                decoder.stop()
                loop.quit()
                return

            buf = decoder.read()
            try:
                chunk = _convert_qt_buffer_to_float32_mono(buf)
            except Exception as exc:
                error_message = str(exc)
                decoder.stop()
                loop.quit()
                return

            if chunk.size == 0:
                continue

            chunk_start = cursor_samples
            chunk_end = chunk_start + chunk.size
            cursor_samples = chunk_end

            if target_windows is None:
                segment_chunks[0].append(chunk)
            else:
                for idx, (_start_sec, win_start, win_end) in enumerate(target_windows):
                    ov_start = max(chunk_start, win_start)
                    ov_end = min(chunk_end, win_end)
                    if ov_end > ov_start:
                        segment_chunks[idx].append(
                            chunk[ov_start - chunk_start : ov_end - chunk_start].copy()
                        )
                if max_end_sample is not None and cursor_samples >= max_end_sample:
                    decoder.stop()
                    loop.quit()
                    return

    def _on_finished() -> None:
        nonlocal last_activity
        last_activity = time.monotonic()
        _on_buffer_ready()
        if loop.isRunning():
            loop.quit()

    def _on_error(_err) -> None:
        nonlocal error_message
        detail = decoder.errorString() or str(_err)
        error_message = f"Qt QAudioDecoder failed for '{file_path.name}': {detail}"
        if loop.isRunning():
            loop.quit()

    def _on_poll() -> None:
        nonlocal cancelled, error_message
        if cancel_event is not None and cancel_event.is_set():
            cancelled = True
            decoder.stop()
            if loop.isRunning():
                loop.quit()
            return
        if time.monotonic() - last_activity > QT_DECODE_IDLE_TIMEOUT_SEC:
            error_message = f"Qt QAudioDecoder timed out while decoding '{file_path.name}'."
            decoder.stop()
            if loop.isRunning():
                loop.quit()

    decoder.bufferReady.connect(_on_buffer_ready)
    decoder.finished.connect(_on_finished)
    decoder.error.connect(_on_error)

    poll_timer = QTimer()
    poll_timer.setInterval(50)
    poll_timer.timeout.connect(_on_poll)
    poll_timer.start()

    try:
        decoder.start()
        if not cancelled and error_message is None:
            loop.exec()
    finally:
        poll_timer.stop()
        try:
            decoder.stop()
        except Exception:
            pass
        decoder.deleteLater()
        poll_timer.deleteLater()

    if cancelled or (cancel_event is not None and cancel_event.is_set()):
        raise VadCancelledError("VAD decoding cancelled.")

    if error_message is not None:
        raise RuntimeError(error_message)

    if target_windows is None:
        merged = (
            np.concatenate(segment_chunks[0])
            if segment_chunks[0]
            else np.empty(0, dtype=np.float32)
        )
        if merged.size == 0:
            raise RuntimeError(f"Qt QAudioDecoder produced no audio samples for '{file_path.name}'.")
        return [(0.0, merged)]

    decoded_segments: list[tuple[float, np.ndarray]] = []
    total_samples = 0
    for idx, (start_sec, _win_start, _win_end) in enumerate(target_windows):
        part = (
            np.concatenate(segment_chunks[idx])
            if segment_chunks[idx]
            else np.empty(0, dtype=np.float32)
        )
        total_samples += part.size
        decoded_segments.append((start_sec, part))

    if total_samples == 0:
        raise RuntimeError(f"Qt QAudioDecoder produced no audio samples for '{file_path.name}'.")
    return decoded_segments


def _terminate_process(proc: subprocess.Popen[bytes]) -> None:
    if proc.poll() is not None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=1.0)
    except subprocess.TimeoutExpired:
        try:
            proc.kill()
            proc.wait(timeout=1.0)
        except Exception:
            pass
    except Exception:
        pass


def _run_ffmpeg_segment(
    file_path: Path,
    ffmpeg_exe: str,
    start_sec: Optional[float],
    segment_duration_sec: Optional[float],
    cancel_event: Optional[threading.Event],
) -> np.ndarray:
    if cancel_event is not None and cancel_event.is_set():
        raise VadCancelledError("VAD decoding cancelled.")

    cmd = [ffmpeg_exe, "-v", "error"]
    if start_sec is not None and segment_duration_sec is not None:
        cmd.extend(["-ss", f"{start_sec:.3f}", "-t", f"{segment_duration_sec:.3f}"])
    cmd.extend(
        [
            "-i",
            str(file_path),
            "-vn",
            "-ac",
            "1",
            "-ar",
            str(TARGET_SAMPLE_RATE),
            "-f",
            "f32le",
            "-",
        ]
    )

    creationflags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        creationflags=creationflags,
    )

    stdout_chunks: list[bytes] = []
    stderr_chunks: list[bytes] = []
    done_event = threading.Event()

    def _drain(stream, sink: list[bytes]) -> None:
        if stream is None:
            return
        try:
            data = stream.read()
            if data:
                sink.append(data)
        except Exception:
            pass

    def _wait() -> None:
        try:
            proc.wait()
        finally:
            done_event.set()

    out_thread = threading.Thread(target=_drain, args=(proc.stdout, stdout_chunks), daemon=True)
    err_thread = threading.Thread(target=_drain, args=(proc.stderr, stderr_chunks), daemon=True)
    wait_thread = threading.Thread(target=_wait, daemon=True)

    out_thread.start()
    err_thread.start()
    wait_thread.start()

    try:
        while not done_event.is_set():
            if cancel_event is not None and cancel_event.is_set():
                _terminate_process(proc)
                raise VadCancelledError("VAD decoding cancelled.")
            done_event.wait(0.05)

        if cancel_event is not None and cancel_event.is_set():
            raise VadCancelledError("VAD decoding cancelled.")
    finally:
        if proc.poll() is None:
            _terminate_process(proc)
        out_thread.join(timeout=1.0)
        err_thread.join(timeout=1.0)
        wait_thread.join(timeout=1.0)
        if proc.stdout is not None:
            try:
                proc.stdout.close()
            except Exception:
                pass
        if proc.stderr is not None:
            try:
                proc.stderr.close()
            except Exception:
                pass

    if proc.returncode != 0:
        err_text = b"".join(stderr_chunks).decode("utf-8", errors="replace").strip()
        raise RuntimeError(
            f"ffmpeg exited with code {proc.returncode} for '{file_path.name}': "
            f"{err_text or 'unknown error'}"
        )

    raw = b"".join(stdout_chunks)
    usable_bytes = len(raw) - (len(raw) % 4)
    if usable_bytes <= 0:
        return np.empty(0, dtype=np.float32)
    return np.frombuffer(raw[:usable_bytes], dtype=np.float32).copy()


def _decode_with_ffmpeg(
    file_path: Path,
    duration_sec: float,
    ffmpeg_exe: str,
    cancel_event: Optional[threading.Event] = None,
) -> list[tuple[float, np.ndarray]]:
    segments = compute_sample_segments(duration_sec)
    if segments is None:
        samples = _run_ffmpeg_segment(file_path, ffmpeg_exe, None, None, cancel_event)
        return [(0.0, samples)]

    decoded_segments: list[tuple[float, np.ndarray]] = []
    for start_sec, seg_len_sec in segments:
        part = _run_ffmpeg_segment(
            file_path,
            ffmpeg_exe,
            start_sec,
            seg_len_sec,
            cancel_event,
        )
        decoded_segments.append((start_sec, part))
    return decoded_segments


def decode_audio_segments_for_vad(
    file_path: Path,
    duration_sec: float,
    ffmpeg_exe: Optional[str] = None,
    cancel_event: Optional[threading.Event] = None,
) -> list[tuple[float, np.ndarray]]:
    """
    Decode audio into timestamped 16 kHz mono ``float32`` segments for Silero VAD.

    Prefers PySide6's built-in ``QAudioDecoder`` (which reuses Qt's bundled FFmpeg
    backend without requiring an external ``ffmpeg`` binary), and falls back to
    external ``ffmpeg`` (``ffmpeg_exe`` or PATH lookup) if Qt decoding is
    unavailable or fails.

    Returns ``[(0.0, samples)]`` when ``compute_sample_segments(duration_sec)`` is
    ``None`` (full track decode), or ``[(start_sec, samples), ...]`` for each 10s
    segment when ``duration_sec > 35.0``.
    """
    if cancel_event is not None and cancel_event.is_set():
        raise VadCancelledError("VAD decoding cancelled.")

    target_path = Path(file_path)
    if not target_path.is_file():
        raise FileNotFoundError(f"Audio file not found: {target_path}")

    qt_error: Optional[Exception] = None
    if is_qt_decoder_available():
        try:
            return _decode_with_qt(target_path, duration_sec, cancel_event)
        except VadCancelledError:
            raise
        except Exception as exc:
            qt_error = exc

    effective_ffmpeg = (ffmpeg_exe or "").strip() or resolve_ffmpeg("")
    if effective_ffmpeg:
        return _decode_with_ffmpeg(
            file_path=target_path,
            duration_sec=duration_sec,
            ffmpeg_exe=effective_ffmpeg,
            cancel_event=cancel_event,
        )

    if qt_error is not None:
        raise RuntimeError(
            f"{qt_error} (no external ffmpeg fallback available)"
        ) from qt_error
    raise RuntimeError("Neither Qt QAudioDecoder nor external ffmpeg is available.")


def decode_audio_for_vad(
    file_path: Path,
    duration_sec: float,
    ffmpeg_exe: Optional[str] = None,
    cancel_event: Optional[threading.Event] = None,
) -> np.ndarray:
    """
    Decode audio into a 1D 16 kHz mono ``float32`` numpy array for Silero VAD.

    Uses segmented sampling (3 x 10s at 20%, 45%, 70%) when ``duration_sec > 35.0``,
    or full-track decoding otherwise. Prefers Qt's built-in ``QAudioDecoder`` with
    optional external ``ffmpeg`` fallback.
    """
    segments = decode_audio_segments_for_vad(
        file_path=file_path,
        duration_sec=duration_sec,
        ffmpeg_exe=ffmpeg_exe,
        cancel_event=cancel_event,
    )
    decoded_parts = [samples for _start_sec, samples in segments if samples.size > 0]
    if not decoded_parts:
        return np.empty(0, dtype=np.float32)
    if len(decoded_parts) == 1:
        return decoded_parts[0]
    return np.concatenate(decoded_parts)
