from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Optional

from PySide6.QtCore import (
    QAbstractTableModel,
    QMimeData,
    QModelIndex,
    QPersistentModelIndex,
    QSortFilterProxyModel,
    Qt,
)
from PySide6.QtGui import QColor, QFont

from vocalcite.models.track import BucketType, TagSource, TrackItem

TRACK_PATHS_MIME = "application/x-vocalcite-track-paths"

SORT_ROLE = int(Qt.ItemDataRole.UserRole) + 1
TRACK_ROLE = int(Qt.ItemDataRole.UserRole) + 2

COLUMN_HEADERS: tuple[str, ...] = (
    "状态",
    "文件名",
    "标题",
    "艺人",
    "专辑",
    "语言",
    "时长",
    "VAD 得分",
    "来源",
)

COL_STATUS = 0
COL_FILE_NAME = 1
COL_TITLE = 2
COL_ARTIST = 3
COL_ALBUM = 4
COL_LANGUAGE = 5
COL_DURATION = 6
COL_VAD_SCORE = 7
COL_SOURCE = 8

_SOURCE_LABELS: dict[TagSource, str] = {
    TagSource.EXISTING_TAG: "原有标签",
    TagSource.LANGUAGE_ZXX: "语言 zxx",
    TagSource.VAD_AUTO: "VAD 归类",
    TagSource.MANUAL: "手动",
    TagSource.NONE: "",
}

_COLOR_DIRTY = QColor("#e37400")
_COLOR_ERROR = QColor("#d93025")
_COLOR_CLEAN = QColor("#9aa0a6")
_COLOR_VAD_VOCAL = QColor("#1a73e8")
_COLOR_VAD_INSTRUMENTAL = QColor("#188038")
_COLOR_VAD_GRAY = QColor("#b06000")
_COLOR_VAD_PENDING = QColor("#5f6368")


def format_duration(seconds: float) -> str:
    """Format duration in seconds as mm:ss."""
    if seconds <= 0:
        return "--:--"
    total_sec = int(round(seconds))
    minutes, secs = divmod(total_sec, 60)
    return f"{minutes:02d}:{secs:02d}"


def format_source(source: TagSource) -> str:
    return _SOURCE_LABELS.get(source, "")


class BucketTableModel(QAbstractTableModel):
    """Table model backing a single classification bucket."""

    def __init__(
        self,
        bucket_type: BucketType,
        vocal_threshold: float = 0.25,
        instrumental_threshold: float = 0.05,
        parent: Optional[Any] = None,
    ) -> None:
        super().__init__(parent)
        self.bucket_type = bucket_type
        self._vocal_threshold = vocal_threshold
        self._instrumental_threshold = instrumental_threshold
        self._tracks: list[TrackItem] = []
        self._row_by_path: dict[Path, int] = {}

    def tracks(self) -> list[TrackItem]:
        return list(self._tracks)

    def track_at(self, row: int) -> Optional[TrackItem]:
        if 0 <= row < len(self._tracks):
            return self._tracks[row]
        return None

    def row_for_path(self, file_path: Path) -> Optional[int]:
        return self._row_by_path.get(file_path.resolve())

    def set_vad_thresholds(self, vocal_threshold: float, instrumental_threshold: float) -> None:
        self._vocal_threshold = vocal_threshold
        self._instrumental_threshold = instrumental_threshold
        if self._tracks:
            top_left = self.index(0, COL_VAD_SCORE)
            bottom_right = self.index(len(self._tracks) - 1, COL_VAD_SCORE)
            self.dataChanged.emit(
                top_left,
                bottom_right,
                [Qt.ItemDataRole.ForegroundRole, Qt.ItemDataRole.DisplayRole],
            )

    def set_tracks(self, tracks: list[TrackItem]) -> None:
        self.beginResetModel()
        self._tracks = list(tracks)
        self._rebuild_index()
        self.endResetModel()

    def append_tracks(self, tracks: list[TrackItem]) -> None:
        if not tracks:
            return
        start = len(self._tracks)
        end = start + len(tracks) - 1
        self.beginInsertRows(QModelIndex(), start, end)
        for offset, track in enumerate(tracks):
            self._tracks.append(track)
            self._row_by_path[track.file_path.resolve()] = start + offset
        self.endInsertRows()

    def remove_tracks_by_paths(self, paths: set[Path]) -> list[TrackItem]:
        resolved_targets = {p.resolve() for p in paths}
        if not resolved_targets or not self._tracks:
            return []

        removed: list[TrackItem] = []
        remaining: list[TrackItem] = []
        for track in self._tracks:
            if track.file_path.resolve() in resolved_targets:
                removed.append(track)
            else:
                remaining.append(track)

        if not removed:
            return []

        self.beginResetModel()
        self._tracks = remaining
        self._rebuild_index()
        self.endResetModel()
        return removed

    def clear(self) -> None:
        if not self._tracks:
            return
        self.beginResetModel()
        self._tracks.clear()
        self._row_by_path.clear()
        self.endResetModel()

    def notify_track_updated(self, file_path: Path) -> None:
        row = self._row_by_path.get(file_path.resolve())
        if row is None:
            return
        left = self.index(row, 0)
        right = self.index(row, len(COLUMN_HEADERS) - 1)
        self.dataChanged.emit(left, right)

    def notify_all_updated(self) -> None:
        if not self._tracks:
            return
        left = self.index(0, 0)
        right = self.index(len(self._tracks) - 1, len(COLUMN_HEADERS) - 1)
        self.dataChanged.emit(left, right)

    def _rebuild_index(self) -> None:
        self._row_by_path = {
            track.file_path.resolve(): idx for idx, track in enumerate(self._tracks)
        }

    # --- QAbstractTableModel overrides ---

    def rowCount(
        self, parent: QModelIndex | QPersistentModelIndex = QModelIndex()
    ) -> int:
        if parent.isValid():
            return 0
        return len(self._tracks)

    def columnCount(
        self, parent: QModelIndex | QPersistentModelIndex = QModelIndex()
    ) -> int:
        if parent.isValid():
            return 0
        return len(COLUMN_HEADERS)

    def headerData(
        self,
        section: int,
        orientation: Qt.Orientation,
        role: int = Qt.ItemDataRole.DisplayRole,
    ) -> Any:
        if role == Qt.ItemDataRole.DisplayRole and orientation == Qt.Orientation.Horizontal:
            if 0 <= section < len(COLUMN_HEADERS):
                return COLUMN_HEADERS[section]
        return None

    def data(
        self,
        index: QModelIndex | QPersistentModelIndex,
        role: int = Qt.ItemDataRole.DisplayRole,
    ) -> Any:
        if not index.isValid():
            return None
        row = index.row()
        col = index.column()
        if not (0 <= row < len(self._tracks)):
            return None

        track = self._tracks[row]

        if role == TRACK_ROLE:
            return track

        if role == Qt.ItemDataRole.DisplayRole:
            return self._display_data(track, col)

        if role == SORT_ROLE:
            return self._sort_data(track, col)

        if role == Qt.ItemDataRole.ToolTipRole:
            return self._tooltip_data(track, col)

        if role == Qt.ItemDataRole.ForegroundRole:
            return self._foreground_data(track, col)

        if role == Qt.ItemDataRole.FontRole:
            if col == COL_STATUS and (track.save_error or track.is_dirty):
                font = QFont()
                font.setBold(True)
                return font
            return None

        if role == Qt.ItemDataRole.TextAlignmentRole:
            if col == COL_STATUS:
                return int(Qt.AlignmentFlag.AlignCenter)
            if col in (COL_DURATION, COL_VAD_SCORE):
                return int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            return int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)

        return None

    def _display_data(self, track: TrackItem, col: int) -> Any:
        if col == COL_STATUS:
            if track.save_error:
                return "!"
            if track.is_dirty:
                return "*"
            return "·"
        if col == COL_FILE_NAME:
            return track.file_name
        if col == COL_TITLE:
            return track.title
        if col == COL_ARTIST:
            return track.artist
        if col == COL_ALBUM:
            return track.album
        if col == COL_LANGUAGE:
            return track.language
        if col == COL_DURATION:
            return format_duration(track.duration_sec)
        if col == COL_VAD_SCORE:
            if track.vad_status == "queued":
                return "排队中..."
            if track.vad_status == "running":
                return "检测中..."
            if track.vad_status == "error":
                return "失败"
            if track.vad_status == "done" and track.vad_score is not None:
                return f"{round(track.vad_score * 100)}%"
            return ""
        if col == COL_SOURCE:
            return format_source(track.source)
        return None

    def _sort_data(self, track: TrackItem, col: int) -> Any:
        if col == COL_STATUS:
            if track.save_error:
                return 0
            if track.is_dirty:
                return 1
            return 2
        if col == COL_FILE_NAME:
            return track.file_name.casefold()
        if col == COL_TITLE:
            return track.title.casefold()
        if col == COL_ARTIST:
            return track.artist.casefold()
        if col == COL_ALBUM:
            return track.album.casefold()
        if col == COL_LANGUAGE:
            return track.language.casefold()
        if col == COL_DURATION:
            return float(track.duration_sec)
        if col == COL_VAD_SCORE:
            if track.vad_status == "done" and track.vad_score is not None:
                return float(track.vad_score)
            if track.vad_status == "running":
                return -1.0
            if track.vad_status == "queued":
                return -2.0
            if track.vad_status == "error":
                return -3.0
            return -4.0
        if col == COL_SOURCE:
            return format_source(track.source).casefold()
        return ""

    def _tooltip_data(self, track: TrackItem, col: int) -> Any:
        if col == COL_STATUS:
            if track.save_error:
                return f"保存失败: {track.save_error}"
            if track.is_dirty:
                return "待保存（尚未写入文件标签）"
            return "未修改"
        if col == COL_FILE_NAME:
            return str(track.file_path)
        if col == COL_VAD_SCORE:
            if track.vad_status == "error":
                return f"VAD 检测失败: {track.vad_error or '未知错误'}"
            if track.vad_status == "done" and track.vad_score is not None:
                pct = round(track.vad_score * 100)
                if track.vad_max_speech_sec is not None:
                    return (
                        f"人声占比: {track.vad_score:.2f} ({pct}%)\n"
                        f"最长连续人声段: {track.vad_max_speech_sec:.1f}s"
                    )
                return f"人声占比: {track.vad_score:.2f} ({pct}%)"
            return None
        val = self._display_data(track, col)
        return val if val else None

    def _foreground_data(self, track: TrackItem, col: int) -> Any:
        if col == COL_STATUS:
            if track.save_error:
                return _COLOR_ERROR
            if track.is_dirty:
                return _COLOR_DIRTY
            return _COLOR_CLEAN
        if col == COL_VAD_SCORE:
            if track.vad_status == "error":
                return _COLOR_ERROR
            if track.vad_status in ("queued", "running"):
                return _COLOR_VAD_PENDING
            if track.vad_status == "done" and track.vad_score is not None:
                if track.vad_score >= self._vocal_threshold:
                    return _COLOR_VAD_VOCAL
                if track.vad_score <= self._instrumental_threshold:
                    return _COLOR_VAD_INSTRUMENTAL
                return _COLOR_VAD_GRAY
        return None

    # --- Drag & Drop support ---

    def flags(self, index: QModelIndex | QPersistentModelIndex) -> Qt.ItemFlag:
        default_flags = super().flags(index)
        if index.isValid():
            return default_flags | Qt.ItemFlag.ItemIsDragEnabled
        return default_flags | Qt.ItemFlag.ItemIsDropEnabled

    def supportedDragActions(self) -> Qt.DropAction:
        return Qt.DropAction.MoveAction | Qt.DropAction.CopyAction

    def supportedDropActions(self) -> Qt.DropAction:
        return Qt.DropAction.MoveAction | Qt.DropAction.CopyAction

    def mimeTypes(self) -> list[str]:
        return [TRACK_PATHS_MIME, "text/uri-list"]

    def mimeData(self, indexes: list[QModelIndex]) -> QMimeData:
        mime = QMimeData()
        seen_rows: set[int] = set()
        paths: list[str] = []
        for idx in indexes:
            if not idx.isValid():
                continue
            row = idx.row()
            if row in seen_rows:
                continue
            seen_rows.add(row)
            track = self.track_at(row)
            if track is not None:
                paths.append(str(track.file_path.resolve()))
        payload = json.dumps(paths, ensure_ascii=False).encode("utf-8")
        mime.setData(TRACK_PATHS_MIME, payload)
        return mime


class TrackSortFilterProxyModel(QSortFilterProxyModel):
    """Numeric-aware sorting and multi-column case-insensitive filtering proxy."""

    def __init__(self, parent: Optional[Any] = None) -> None:
        super().__init__(parent)
        self._search_query: str = ""
        self.setSortRole(SORT_ROLE)
        self.setDynamicSortFilter(True)
        self.setFilterCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)

    def set_search_text(self, text: str) -> None:
        cleaned = text.strip().casefold()
        if cleaned == self._search_query:
            return
        if hasattr(self, "beginFilterChange") and hasattr(self, "endFilterChange"):
            self.beginFilterChange()
            self._search_query = cleaned
            self.endFilterChange(QSortFilterProxyModel.Direction.Rows)
        else:
            self._search_query = cleaned
            self.invalidateFilter()

    def search_text(self) -> str:
        return self._search_query

    def filterAcceptsRow(
        self,
        source_row: int,
        source_parent: QModelIndex | QPersistentModelIndex,
    ) -> bool:
        if not self._search_query:
            return True
        model = self.sourceModel()
        if model is None:
            return True
        idx = model.index(source_row, COL_FILE_NAME, source_parent)
        track = model.data(idx, TRACK_ROLE)
        if not isinstance(track, TrackItem):
            return True

        q = self._search_query
        return (
            q in track.file_name.casefold()
            or q in track.title.casefold()
            or q in track.artist.casefold()
            or q in track.album.casefold()
        )

    def lessThan(
        self,
        source_left: QModelIndex | QPersistentModelIndex,
        source_right: QModelIndex | QPersistentModelIndex,
    ) -> bool:
        left_val = self.sourceModel().data(source_left, SORT_ROLE)
        right_val = self.sourceModel().data(source_right, SORT_ROLE)

        if isinstance(left_val, (int, float)) and isinstance(right_val, (int, float)):
            return left_val < right_val
        return str(left_val or "") < str(right_val or "")
