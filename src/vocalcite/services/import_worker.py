from __future__ import annotations

import os
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from PySide6.QtCore import QObject, QThread, Signal

from vocalcite.models.track import TrackItem
from vocalcite.services.tag_io import SUPPORTED_EXTENSIONS, read_track_metadata


@dataclass
class ImportSummary:
    added: int = 0
    skipped_duplicates: int = 0
    skipped_unsupported: int = 0
    read_errors: int = 0
    cancelled: bool = False
    error_samples: list[tuple[Path, str]] = field(default_factory=list)


class ImportWorker(QThread):
    """Background folder/file scanner that reads audio metadata in batches."""

    batch_ready = Signal(list)       # list[TrackItem]
    progress_message = Signal(str)
    import_finished = Signal(object) # ImportSummary

    def __init__(
        self,
        paths: list[Path],
        existing_paths: set[Path],
        auto_classify_zxx: bool,
        batch_size: int = 50,
        parent: Optional[QObject] = None,
    ) -> None:
        super().__init__(parent)
        self._input_paths = list(paths)
        self._seen_paths: set[Path] = {p.resolve() for p in existing_paths}
        self._auto_classify_zxx = auto_classify_zxx
        self._batch_size = max(1, batch_size)
        self._cancel_event = threading.Event()

    def cancel(self) -> None:
        self._cancel_event.set()

    def _iter_candidate_files(self) -> list[Path]:
        candidates: list[Path] = []
        for raw_path in self._input_paths:
            if self._cancel_event.is_set():
                break
            try:
                path = raw_path.resolve()
            except OSError:
                path = raw_path
            if path.is_file():
                candidates.append(path)
            elif path.is_dir():
                for root, dirs, files in os.walk(path):
                    if self._cancel_event.is_set():
                        break
                    dirs.sort(key=str.casefold)
                    files.sort(key=str.casefold)
                    root_path = Path(root)
                    for fname in files:
                        candidates.append(root_path / fname)
        return candidates

    def run(self) -> None:
        summary = ImportSummary()
        batch: list[TrackItem] = []

        self.progress_message.emit("正在扫描文件列表...")
        candidates = self._iter_candidate_files()

        for file_path in candidates:
            if self._cancel_event.is_set():
                summary.cancelled = True
                break

            ext = file_path.suffix.lower()
            if ext not in SUPPORTED_EXTENSIONS:
                summary.skipped_unsupported += 1
                continue

            try:
                resolved = file_path.resolve()
            except OSError:
                resolved = file_path

            if resolved in self._seen_paths:
                summary.skipped_duplicates += 1
                continue

            self._seen_paths.add(resolved)

            try:
                item = read_track_metadata(
                    resolved,
                    auto_classify_zxx=self._auto_classify_zxx,
                )
            except Exception as exc:
                summary.read_errors += 1
                if len(summary.error_samples) < 10:
                    summary.error_samples.append((resolved, str(exc)))
                continue

            batch.append(item)
            summary.added += 1

            if len(batch) >= self._batch_size:
                self.batch_ready.emit(batch)
                self.progress_message.emit(f"已导入 {summary.added} 首曲目...")
                batch = []

        if batch:
            self.batch_ready.emit(batch)

        self.import_finished.emit(summary)


class ImportManager(QObject):
    """Coordinates sequential background import jobs without overlapping UI races."""

    batch_ready = Signal(list)       # list[TrackItem]
    progress_message = Signal(str)
    import_started = Signal()
    import_finished = Signal(object) # ImportSummary

    def __init__(self, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self._worker: Optional[ImportWorker] = None

    def is_running(self) -> bool:
        return self._worker is not None and self._worker.isRunning()

    def start_import(
        self,
        paths: list[Path],
        existing_paths: set[Path],
        auto_classify_zxx: bool,
        batch_size: int = 50,
    ) -> bool:
        if not paths or self.is_running():
            return False

        worker = ImportWorker(
            paths=paths,
            existing_paths=existing_paths,
            auto_classify_zxx=auto_classify_zxx,
            batch_size=batch_size,
            parent=self,
        )
        self._worker = worker
        worker.batch_ready.connect(self.batch_ready)
        worker.progress_message.connect(self.progress_message)
        worker.import_finished.connect(self._on_worker_finished)
        worker.finished.connect(worker.deleteLater)
        self.import_started.emit()
        worker.start()
        return True

    def cancel(self, wait_ms: int = 3000) -> None:
        if self._worker is not None and self._worker.isRunning():
            self._worker.cancel()
            self._worker.wait(wait_ms)

    def _on_worker_finished(self, summary: ImportSummary) -> None:
        self._worker = None
        self.import_finished.emit(summary)
