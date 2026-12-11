from __future__ import annotations

import threading
from pathlib import Path
from typing import Optional

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal

from vocalcite.models.track import TrackItem
from vocalcite.services.audio_decoder import (
    VadCancelledError,
    decode_audio_segments_for_vad,
)
from vocalcite.services.vad_engine import SileroVadEngine, default_model_path


class _VadTask(QRunnable):
    """Worker runnable executing decode + Silero VAD inference for a single track."""

    def __init__(
        self,
        manager: VadScanManager,
        run_id: int,
        file_path: Path,
        duration_sec: float,
        ffmpeg_exe: Optional[str],
        model_path: Path,
        cancel_event: threading.Event,
    ) -> None:
        super().__init__()
        self.setAutoDelete(True)
        self._manager = manager
        self._run_id = run_id
        self._file_path = file_path
        self._duration_sec = duration_sec
        self._ffmpeg_exe = ffmpeg_exe
        self._model_path = model_path
        self._cancel_event = cancel_event

    def run(self) -> None:
        self._manager._execute_task(
            run_id=self._run_id,
            file_path=self._file_path,
            duration_sec=self._duration_sec,
            ffmpeg_exe=self._ffmpeg_exe,
            model_path=self._model_path,
            cancel_event=self._cancel_event,
        )


class VadScanManager(QObject):
    """Concurrent VAD scan coordinator backed by ``QThreadPool`` and ``QRunnable``."""

    track_started = Signal(object)
    track_result_ready = Signal(object, object)
    track_finished = Signal(object, float, float)
    track_failed = Signal(object, str)
    progress_changed = Signal(int, int)
    scan_finished = Signal(bool)

    def __init__(self, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self._pool = QThreadPool(self)
        self._thread_local = threading.local()
        self._lock = threading.Lock()

        self._running = False
        self._run_id = 0
        self._total = 0
        self._completed = 0
        self._remaining = 0
        self._cancel_event: Optional[threading.Event] = None

    def is_running(self) -> bool:
        with self._lock:
            return self._running

    def start_scan(
        self,
        tracks: list[TrackItem],
        ffmpeg_exe: Optional[str] = None,
        max_workers: int = 2,
        model_path: Optional[Path] = None,
    ) -> None:
        if not tracks:
            self.progress_changed.emit(0, 0)
            self.scan_finished.emit(False)
            return

        resolved_model = Path(model_path) if model_path is not None else default_model_path()
        track_specs = [(track.file_path, float(track.duration_sec)) for track in tracks]

        with self._lock:
            if self._running:
                raise RuntimeError("A VAD scan is already running.")
            self._run_id += 1
            run_id = self._run_id
            self._running = True
            self._total = len(track_specs)
            self._completed = 0
            self._remaining = len(track_specs)
            cancel_event = threading.Event()
            self._cancel_event = cancel_event

        self._pool.setMaxThreadCount(max(1, int(max_workers)))
        self.progress_changed.emit(0, len(track_specs))

        for file_path, duration_sec in track_specs:
            task = _VadTask(
                manager=self,
                run_id=run_id,
                file_path=file_path,
                duration_sec=duration_sec,
                ffmpeg_exe=ffmpeg_exe,
                model_path=resolved_model,
                cancel_event=cancel_event,
            )
            self._pool.start(task)

    def cancel(self) -> None:
        with self._lock:
            if self._cancel_event is not None:
                self._cancel_event.set()

    def wait_for_done(self, timeout_ms: int = -1) -> bool:
        return self._pool.waitForDone(timeout_ms)

    def _get_thread_engine(self, model_path: Path) -> SileroVadEngine:
        engine = getattr(self._thread_local, "engine", None)
        cached_path = getattr(self._thread_local, "model_path", None)
        if engine is None or cached_path != model_path:
            engine = SileroVadEngine(model_path=model_path)
            self._thread_local.engine = engine
            self._thread_local.model_path = model_path
        return engine

    def _execute_task(
        self,
        run_id: int,
        file_path: Path,
        duration_sec: float,
        ffmpeg_exe: Optional[str],
        model_path: Path,
        cancel_event: threading.Event,
    ) -> None:
        try:
            if not cancel_event.is_set():
                self.track_started.emit(file_path)
                segments = decode_audio_segments_for_vad(
                    file_path=file_path,
                    duration_sec=duration_sec,
                    ffmpeg_exe=ffmpeg_exe,
                    cancel_event=cancel_event,
                )
                if cancel_event.is_set():
                    raise VadCancelledError("VAD scan cancelled.")

                engine = self._get_thread_engine(model_path)
                result = engine.analyze_segments(segments)
                if cancel_event.is_set():
                    raise VadCancelledError("VAD scan cancelled.")

                self.track_result_ready.emit(file_path, result)
                self.track_finished.emit(
                    file_path,
                    float(result.vad_score),
                    float(result.vad_max_speech_sec),
                )
        except VadCancelledError:
            pass
        except Exception as exc:
            if not cancel_event.is_set():
                self.track_failed.emit(file_path, str(exc))
        finally:
            emit_finished = False
            cancelled = cancel_event.is_set()
            with self._lock:
                if run_id == self._run_id:
                    self._completed += 1
                    self._remaining -= 1
                    completed = self._completed
                    total = self._total
                    if self._remaining <= 0:
                        self._running = False
                        emit_finished = True
                else:
                    completed = 0
                    total = 0

            if total > 0:
                self.progress_changed.emit(completed, total)
            if emit_finished:
                self.scan_finished.emit(cancelled)
