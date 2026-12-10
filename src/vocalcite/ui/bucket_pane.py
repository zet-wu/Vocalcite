from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Optional

from PySide6.QtCore import QModelIndex, Qt, Signal
from PySide6.QtGui import QAction, QDragEnterEvent, QDragMoveEvent, QDropEvent, QKeyEvent
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMenu,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from vocalcite.models.table_model import (
    COL_ALBUM,
    COL_ARTIST,
    COL_DURATION,
    COL_FILE_NAME,
    COL_LANGUAGE,
    COL_SOURCE,
    COL_STATUS,
    COL_TITLE,
    COL_VAD_SCORE,
    TRACK_PATHS_MIME,
    TRACK_ROLE,
    BucketTableModel,
    TrackSortFilterProxyModel,
)
from vocalcite.models.track import BucketType, TrackItem


def reveal_in_file_manager(file_path: Path) -> None:
    """Open the OS file manager highlighting the specified file."""
    resolved = file_path.resolve()
    if sys.platform.startswith("win"):
        normalized = os.path.normpath(str(resolved))
        subprocess.Popen(["explorer", f"/select,{normalized}"])
    elif sys.platform == "darwin":
        subprocess.Popen(["open", "-R", str(resolved)])
    else:
        subprocess.Popen(["xdg-open", str(resolved.parent)])


class _BucketTableView(QTableView):
    """Table view supporting OS drops, cross-bucket track drops, and table shortcuts."""

    tracks_dropped = Signal(list)   # list[Path]
    files_dropped = Signal(list)    # list[Path]
    play_activated = Signal()
    move_shortcut_pressed = Signal(object)  # BucketType
    remove_shortcut_pressed = Signal()

    def __init__(self, bucket_type: BucketType, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.bucket_type = bucket_type
        self.setAcceptDrops(True)
        self.setDragEnabled(True)
        self.setDropIndicatorShown(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DragDrop)
        self.setDefaultDropAction(Qt.DropAction.MoveAction)

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        mime = event.mimeData()
        if mime.hasFormat(TRACK_PATHS_MIME):
            if event.source() is self:
                event.ignore()
                return
            event.setDropAction(Qt.DropAction.MoveAction)
            event.accept()
            return
        if mime.hasUrls() and any(url.isLocalFile() for url in mime.urls()):
            event.setDropAction(Qt.DropAction.CopyAction)
            event.accept()
            return
        event.ignore()

    def dragMoveEvent(self, event: QDragMoveEvent) -> None:
        mime = event.mimeData()
        if mime.hasFormat(TRACK_PATHS_MIME):
            if event.source() is self:
                event.ignore()
                return
            event.setDropAction(Qt.DropAction.MoveAction)
            event.accept()
            return
        if mime.hasUrls() and any(url.isLocalFile() for url in mime.urls()):
            event.setDropAction(Qt.DropAction.CopyAction)
            event.accept()
            return
        event.ignore()

    def dropEvent(self, event: QDropEvent) -> None:
        mime = event.mimeData()
        if mime.hasFormat(TRACK_PATHS_MIME):
            if event.source() is self:
                event.ignore()
                return
            try:
                raw = bytes(mime.data(TRACK_PATHS_MIME)).decode("utf-8")
                path_strs = json.loads(raw)
                paths = [Path(p) for p in path_strs if isinstance(p, str)]
            except Exception:
                event.ignore()
                return
            if paths:
                self.tracks_dropped.emit(paths)
                event.setDropAction(Qt.DropAction.MoveAction)
                event.accept()
            else:
                event.ignore()
            return

        if mime.hasUrls():
            local_paths = [Path(u.toLocalFile()) for u in mime.urls() if u.isLocalFile()]
            if local_paths:
                self.files_dropped.emit(local_paths)
                event.setDropAction(Qt.DropAction.CopyAction)
                event.accept()
                return

        event.ignore()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        key = event.key()
        mods = event.modifiers()
        if mods == Qt.KeyboardModifier.NoModifier:
            if key in (Qt.Key.Key_V, Qt.Key.Key_1):
                self.move_shortcut_pressed.emit(BucketType.VOCAL)
                event.accept()
                return
            if key in (Qt.Key.Key_I, Qt.Key.Key_2):
                self.move_shortcut_pressed.emit(BucketType.INSTRUMENTAL)
                event.accept()
                return
            if key in (Qt.Key.Key_U, Qt.Key.Key_0):
                self.move_shortcut_pressed.emit(BucketType.UNCLASSIFIED)
                event.accept()
                return
            if key == Qt.Key.Key_Delete:
                self.remove_shortcut_pressed.emit()
                event.accept()
                return
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                self.play_activated.emit()
                event.accept()
                return
        super().keyPressEvent(event)


class BucketPane(QWidget):
    """Single bucket panel containing header badge, search filter, and sortable table."""

    play_requested = Signal(object)               # TrackItem
    move_tracks_requested = Signal(list, object)  # list[TrackItem], target BucketType
    tracks_dropped_paths = Signal(list, object)   # list[Path], target BucketType
    files_dropped = Signal(list)                  # list[Path]
    vad_selected_requested = Signal(list)         # list[TrackItem]
    save_selected_requested = Signal(list)        # list[TrackItem]
    remove_selected_requested = Signal(list)      # list[TrackItem]

    def __init__(
        self,
        bucket_type: BucketType,
        title: str,
        vocal_threshold: float = 0.25,
        instrumental_threshold: float = 0.05,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.bucket_type = bucket_type
        self._title = title

        self.model = BucketTableModel(
            bucket_type=bucket_type,
            vocal_threshold=vocal_threshold,
            instrumental_threshold=instrumental_threshold,
            parent=self,
        )
        self.proxy = TrackSortFilterProxyModel(self)
        self.proxy.setSourceModel(self.model)

        self.setAcceptDrops(True)
        self._build_ui()
        self._connect_signals()
        self.update_header_count()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(4)

        header_layout = QHBoxLayout()
        header_layout.setContentsMargins(2, 0, 2, 0)
        header_layout.setSpacing(8)

        self._title_label = QLabel(self._title, self)
        font = self._title_label.font()
        font.setBold(True)
        self._title_label.setFont(font)
        header_layout.addWidget(self._title_label)

        header_layout.addStretch(1)

        self._search_edit = QLineEdit(self)
        self._search_edit.setPlaceholderText("筛选文件名 / 标题 / 艺人 / 专辑...")
        self._search_edit.setClearButtonEnabled(True)
        self._search_edit.setMaximumWidth(280)
        header_layout.addWidget(self._search_edit)

        layout.addLayout(header_layout)

        self.table_view = _BucketTableView(self.bucket_type, self)
        self.table_view.setModel(self.proxy)
        self.table_view.setSortingEnabled(True)
        self.table_view.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table_view.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table_view.setAlternatingRowColors(True)
        self.table_view.setWordWrap(False)
        self.table_view.setShowGrid(False)
        self.table_view.verticalHeader().setVisible(False)
        self.table_view.verticalHeader().setDefaultSectionSize(24)
        self.table_view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)

        header = self.table_view.horizontalHeader()
        header.setHighlightSections(False)
        header.setStretchLastSection(False)
        header.setSectionResizeMode(COL_STATUS, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(COL_FILE_NAME, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(COL_TITLE, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(COL_ARTIST, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(COL_ALBUM, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(COL_LANGUAGE, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(COL_DURATION, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(COL_VAD_SCORE, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(COL_SOURCE, QHeaderView.ResizeMode.ResizeToContents)

        self.table_view.setColumnWidth(COL_FILE_NAME, 200)
        self.table_view.setColumnWidth(COL_TITLE, 180)
        self.table_view.setColumnWidth(COL_ARTIST, 130)
        self.table_view.setColumnWidth(COL_ALBUM, 130)

        layout.addWidget(self.table_view, stretch=1)

    def _connect_signals(self) -> None:
        self._search_edit.textChanged.connect(self.proxy.set_search_text)
        self.table_view.doubleClicked.connect(self._on_double_clicked)
        self.table_view.customContextMenuRequested.connect(self._on_context_menu)
        self.table_view.tracks_dropped.connect(
            lambda paths: self.tracks_dropped_paths.emit(paths, self.bucket_type)
        )
        self.table_view.files_dropped.connect(self.files_dropped)
        self.table_view.play_activated.connect(self._emit_play_for_current)
        self.table_view.move_shortcut_pressed.connect(self._on_move_shortcut)
        self.table_view.remove_shortcut_pressed.connect(self._on_remove_shortcut)

    def update_header_count(self) -> None:
        tracks = self.model.tracks()
        total = len(tracks)
        dirty = sum(1 for t in tracks if t.is_dirty)
        if dirty > 0:
            self._title_label.setText(f"{self._title} ({total}, {dirty} 待保存)")
        else:
            self._title_label.setText(f"{self._title} ({total})")

    def selected_tracks(self) -> list[TrackItem]:
        sel_model = self.table_view.selectionModel()
        if sel_model is None:
            return []
        tracks: list[TrackItem] = []
        for proxy_idx in sel_model.selectedRows():
            track = proxy_idx.data(TRACK_ROLE)
            if isinstance(track, TrackItem):
                tracks.append(track)
        return tracks

    def first_selected_or_current_track(self) -> Optional[TrackItem]:
        selected = self.selected_tracks()
        if selected:
            return selected[0]
        cur = self.table_view.currentIndex()
        if cur.isValid():
            track = cur.data(TRACK_ROLE)
            if isinstance(track, TrackItem):
                return track
        return None

    def _on_double_clicked(self, index: QModelIndex) -> None:
        if not index.isValid():
            return
        track = index.data(TRACK_ROLE)
        if isinstance(track, TrackItem):
            self.play_requested.emit(track)

    def _emit_play_for_current(self) -> None:
        track = self.first_selected_or_current_track()
        if track is not None:
            self.play_requested.emit(track)

    def _on_move_shortcut(self, target_bucket: BucketType) -> None:
        tracks = self.selected_tracks()
        if tracks and target_bucket != self.bucket_type:
            self.move_tracks_requested.emit(tracks, target_bucket)

    def _on_remove_shortcut(self) -> None:
        tracks = self.selected_tracks()
        if tracks:
            self.remove_selected_requested.emit(tracks)

    def _on_context_menu(self, pos) -> None:
        tracks = self.selected_tracks()
        menu = QMenu(self)

        act_vocal = QAction("移至 Vocal (V)", menu)
        act_vocal.setEnabled(bool(tracks) and self.bucket_type != BucketType.VOCAL)
        act_vocal.triggered.connect(
            lambda: self.move_tracks_requested.emit(tracks, BucketType.VOCAL)
        )
        menu.addAction(act_vocal)

        act_inst = QAction("移至 非 Vocal (I)", menu)
        act_inst.setEnabled(bool(tracks) and self.bucket_type != BucketType.INSTRUMENTAL)
        act_inst.triggered.connect(
            lambda: self.move_tracks_requested.emit(tracks, BucketType.INSTRUMENTAL)
        )
        menu.addAction(act_inst)

        act_unclass = QAction("移回 未定 (U)", menu)
        act_unclass.setEnabled(bool(tracks) and self.bucket_type != BucketType.UNCLASSIFIED)
        act_unclass.triggered.connect(
            lambda: self.move_tracks_requested.emit(tracks, BucketType.UNCLASSIFIED)
        )
        menu.addAction(act_unclass)

        menu.addSeparator()

        act_vad = QAction("仅对选中曲目运行 VAD 检测", menu)
        act_vad.setEnabled(bool(tracks))
        act_vad.triggered.connect(lambda: self.vad_selected_requested.emit(tracks))
        menu.addAction(act_vad)

        dirty_selected = [t for t in tracks if t.is_dirty]
        act_save = QAction(f"仅保存选中曲目 ({len(dirty_selected)})", menu)
        act_save.setEnabled(bool(dirty_selected))
        act_save.triggered.connect(lambda: self.save_selected_requested.emit(dirty_selected))
        menu.addAction(act_save)

        menu.addSeparator()

        act_reveal = QAction("在系统文件管理器中显示", menu)
        act_reveal.setEnabled(len(tracks) >= 1)
        act_reveal.triggered.connect(lambda: reveal_in_file_manager(tracks[0].file_path))
        menu.addAction(act_reveal)

        act_remove = QAction("从列表移除 (Delete)", menu)
        act_remove.setEnabled(bool(tracks))
        act_remove.triggered.connect(lambda: self.remove_selected_requested.emit(tracks))
        menu.addAction(act_remove)

        menu.exec(self.table_view.viewport().mapToGlobal(pos))

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        self.table_view.dragEnterEvent(event)

    def dragMoveEvent(self, event: QDragMoveEvent) -> None:
        self.table_view.dragMoveEvent(event)

    def dropEvent(self, event: QDropEvent) -> None:
        self.table_view.dropEvent(event)
