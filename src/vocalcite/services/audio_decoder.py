from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from typing import Optional

import numpy as np

SHORT_TRACK_THRESHOLD_SEC = 35.0
SEGMENT_DURATION_SEC = 10.0
SEGMENT_START_RATIOS = (0.20, 0.45, 0.70)
TARGET_SAMPLE_RATE = 16000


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
    Resolve the ffmpeg executable path.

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
    Check whether ffmpeg is available.

    Returns ``(True, resolved_path)`` when usable, or ``(False, reason)`` otherwise.
    """
    resolved = resolve_ffmpeg(configured_path)
    if resolved:
        return True, resolved

    cleaned = (configured_path or "").strip()
    if cleaned:
        return False, f"Configured ffmpeg path was not found or is not executable: {cleaned}"
    return False, "ffmpeg executable was not found in system PATH."


def compute_sample_segments(duration_sec: float) -> Optional[list[tuple[float, float]]]:
    """
    Compute ffmpeg decode segments ``[(start_sec, length_sec), ...]`` for VAD.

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


def decode_audio_segments_for_vad(
    file_path: Path,
    duration_sec: float,
    ffmpeg_exe: str,
    cancel_event: Optional[threading.Event] = None,
) -> list[tuple[float, np.ndarray]]:
    """
    Decode audio into timestamped 16 kHz mono ``float32`` segments for Silero VAD.

    Returns ``[(0.0, samples)]`` when ``compute_sample_segments(duration_sec)`` is
    ``None`` (full track decode), or ``[(start_sec, samples), ...]`` for each 10s
    segment when ``duration_sec > 35.0``. Terminates ffmpeg cleanly if
    ``cancel_event`` is set.
    """
    if cancel_event is not None and cancel_event.is_set():
        raise VadCancelledError("VAD decoding cancelled.")

    target_path = Path(file_path)
    if not target_path.is_file():
        raise FileNotFoundError(f"Audio file not found: {target_path}")

    segments = compute_sample_segments(duration_sec)
    if segments is None:
        samples = _run_ffmpeg_segment(target_path, ffmpeg_exe, None, None, cancel_event)
        return [(0.0, samples)]

    decoded_segments: list[tuple[float, np.ndarray]] = []
    for start_sec, seg_len_sec in segments:
        part = _run_ffmpeg_segment(
            target_path,
            ffmpeg_exe,
            start_sec,
            seg_len_sec,
            cancel_event,
        )
        decoded_segments.append((start_sec, part))
    return decoded_segments


def decode_audio_for_vad(
    file_path: Path,
    duration_sec: float,
    ffmpeg_exe: str,
    cancel_event: Optional[threading.Event] = None,
) -> np.ndarray:
    """
    Decode audio into a 1D 16 kHz mono ``float32`` numpy array for Silero VAD.

    Uses segmented sampling (3 x 10s at 20%, 45%, 70%) when ``duration_sec > 35.0``,
    or full-track decoding otherwise. Terminates ffmpeg cleanly if ``cancel_event`` is set.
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
