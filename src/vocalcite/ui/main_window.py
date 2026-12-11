from __future__ import annotations

from pathlib import Path
from typing import Optional, Sequence

from PySide6.QtCore import QEvent, QObject, QSettings, Qt, QTimer
from PySide6.QtGui import QAction, QCloseEvent, QKeySequence, QShortcut, QUndoStack
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QSizePolicy,
    QSlider,
    QSplitter,
    QToolBar,
    QVBoxLayout,
    QWidget,
)

from vocalcite.commands.undo_commands import (
    ClearTracksCommand,
    MoveTracksCommand,
    RemoveTracksCommand,
)
from vocalcite.models.settings import AppSettings
from vocalcite.models.track import BucketType, TagSource, TrackItem
from vocalcite.services.import_worker import ImportManager, ImportSummary
from vocalcite.services.player import PlayerService
from vocalcite.services.tag_io import SUPPORTED_EXTENSIONS, write_vocal_type
from vocalcite.ui.bucket_pane import BucketPane
from vocalcite.ui.player_bar import PlayerBar
from vocalcite.ui.settings_dialog import SettingsDialog


class MainWindow(QMainWindow):
    """Picard-style three-bucket vocal/instrumental triage workbench."""

    def __init__(
        self,
        settings_store: Optional[QSettings | Path | str] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._settings_store = settings_store
        self.settings = AppSettings.load(self._settings_store)

        self.setWindowTitle("Vocalcite — 本地人声/纯音乐分类工作台")
        self.resize(1280, 820)
        self.setAcceptDrops(True)

        self._tracks_by_path: dict[Path, TrackItem] = {}
        self.undo_stack = QUndoStack(self)
        self.player = PlayerService(initial_volume=self.settings.playback_volume, parent=self)
        self.import_manager = ImportManager(parent=self)

        self._build_toolbar()
        self._build_central_ui()
        self._build_status_bar()
        self._connect_signals()
        self._setup_shortcuts()
        self._restore_ui_state()
        self._refresh_counts_and_actions()

    def _build_toolbar(self) -> None:
        toolbar = QToolBar("主工具栏", self)
        toolbar.setMovable(False)
        toolbar.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        self.addToolBar(Qt.ToolBarArea.TopToolBarArea, toolbar)
        self._toolbar = toolbar

        self.act_add_files = QAction("添加文件", self)
        self.act_add_files.setToolTip("选择一个或多个音频文件添加到列表")
        toolbar.addAction(self.act_add_files)

        self.act_add_folder = QAction("添加文件夹", self)
        self.act_add_folder.setToolTip("递归扫描文件夹内的音频文件")
        toolbar.addAction(self.act_add_folder)

        toolbar.addSeparator()

        self.act_save = QAction("保存已修改 (0)", self)
        self.act_save.setShortcut(QKeySequence.StandardKey.Save)
        self.act_save.setToolTip("将所有待保存的 VOCAL_TYPE 标签写入文件 (Ctrl+S)")
        toolbar.addAction(self.act_save)

        self.act_undo = self.undo_stack.createUndoAction(self, "撤销")
        self.act_undo.setShortcut(QKeySequence.StandardKey.Undo)
        self.act_undo.setToolTip("撤销上一步分桶或列表操作 (Ctrl+Z)")
        toolbar.addAction(self.act_undo)

        self.act_redo = self.undo_stack.createRedoAction(self, "重做")
        self.act_redo.setShortcut(QKeySequence("Ctrl+Y"))
        self.act_redo.setToolTip("重做已撤销的操作 (Ctrl+Y)")
        toolbar.addAction(self.act_redo)

        toolbar.addSeparator()

        self.act_remove_selected = QAction("移除选中", self)
        self.act_remove_selected.setToolTip("仅从当前工作区移除选中曲目（不删除磁盘文件）")
        toolbar.addAction(self.act_remove_selected)

        self.act_clear_all = QAction("清空列表", self)
        self.act_clear_all.setToolTip("清空工作区中所有曲目（不删除磁盘文件）")
        toolbar.addAction(self.act_clear_all)

        spacer = QWidget(toolbar)
        spacer.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        toolbar.addWidget(spacer)

        self.act_settings = QAction("设置", self)
        self.act_settings.setToolTip("打开应用设置")
        toolbar.addAction(self.act_settings)

    def _build_central_ui(self) -> None:
        central = QWidget(self)
        self.setCentralWidget(central)

        root_layout = QVBoxLayout(central)
        root_layout.setContentsMargins(6, 4, 6, 4)
        root_layout.setSpacing(4)

        self.player_bar = PlayerBar(self.player, central)
        root_layout.addWidget(self.player_bar)

        self.unclassified_pane = BucketPane(
            BucketType.UNCLASSIFIED,
            "未定 (Unclassified)",
            parent=central,
        )
        self.vocal_pane = BucketPane(
            BucketType.VOCAL,
            "Vocal",
            parent=central,
        )
        self.instrumental_pane = BucketPane(
            BucketType.INSTRUMENTAL,
            "非 Vocal (Instrumental)",
            parent=central,
        )

        self._panes: dict[BucketType, BucketPane] = {
            BucketType.UNCLASSIFIED: self.unclassified_pane,
            BucketType.VOCAL: self.vocal_pane,
            BucketType.INSTRUMENTAL: self.instrumental_pane,
        }

        self._bottom_splitter = QSplitter(Qt.Orientation.Horizontal, central)
        self._bottom_splitter.addWidget(self.vocal_pane)
        self._bottom_splitter.addWidget(self.instrumental_pane)
        self._bottom_splitter.setStretchFactor(0, 1)
        self._bottom_splitter.setStretchFactor(1, 1)

        self._main_splitter = QSplitter(Qt.Orientation.Vertical, central)
        self._main_splitter.addWidget(self.unclassified_pane)
        self._main_splitter.addWidget(self._bottom_splitter)
        self._main_splitter.setStretchFactor(0, 45)
        self._main_splitter.setStretchFactor(1, 55)

        root_layout.addWidget(self._main_splitter, stretch=1)

    def _build_status_bar(self) -> None:
        status = self.statusBar()
        self._counts_label = QLabel("", self)
        status.addWidget(self._counts_label, stretch=1)

        self._status_msg_label = QLabel("就绪", self)
        status.addPermanentWidget(self._status_msg_label)

        self._progress_bar = QProgressBar(self)
        self._progress_bar.setMaximumWidth(220)
        self._progress_bar.setMinimumWidth(140)
        self._progress_bar.setTextVisible(True)
        self._progress_bar.hide()
        status.addPermanentWidget(self._progress_bar)

    def _connect_signals(self) -> None:
        # Toolbar actions
        self.act_add_files.triggered.connect(self._on_add_files)
        self.act_add_folder.triggered.connect(self._on_add_folder)
        self.act_save.triggered.connect(lambda: self.save_tracks())
        self.act_remove_selected.triggered.connect(self._on_remove_selected_from_focused)
        self.act_clear_all.triggered.connect(self.clear_all_tracks)
        self.act_settings.triggered.connect(self.open_settings_dialog)

        # Player
        self.player_bar.volume_changed_by_user.connect(self._on_volume_changed_by_user)
        self.player_bar.play_requested_when_empty.connect(self._play_selected_in_focused_pane)
        self.player.error_occurred.connect(
            lambda msg: self._set_status_message(f"播放错误: {msg}")
        )

        # Import worker
        self.import_manager.import_started.connect(self._on_import_started)
        self.import_manager.batch_ready.connect(self._on_import_batch_ready)
        self.import_manager.progress_message.connect(self._set_status_message)
        self.import_manager.import_finished.connect(self._on_import_finished)

        # Bucket panes
        for pane in self._panes.values():
            pane.play_requested.connect(self.play_track)
            pane.move_tracks_requested.connect(
                lambda tracks, target: self.move_tracks(tracks, target, TagSource.MANUAL)
            )
            pane.tracks_dropped_paths.connect(self._on_tracks_dropped_paths)
            pane.files_dropped.connect(self.import_paths)
            pane.save_selected_requested.connect(lambda tracks: self.save_tracks(tracks))
            pane.remove_selected_requested.connect(self.remove_tracks)

            sel_model = pane.table_view.selectionModel()
            if sel_model is not None:
                sel_model.selectionChanged.connect(self._refresh_selection_actions)

        self.undo_stack.indexChanged.connect(lambda _: self._refresh_counts_and_actions())

    def _setup_shortcuts(self) -> None:
        self.installEventFilter(self)
        for pane in self._panes.values():
            pane.table_view.installEventFilter(self)

        # Ctrl+Shift+Z fallback redo shortcut on macOS/Windows
        redo_alt = QShortcut(QKeySequence("Ctrl+Shift+Z"), self)
        redo_alt.activated.connect(self.undo_stack.redo)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() == QEvent.Type.KeyPress:
            focus_widget = QApplication.focusWidget()
            if isinstance(focus_widget, (QLineEdit,)):
                return super().eventFilter(watched, event)

            key = event.key()  # type: ignore[attr-defined]
            mods = event.modifiers()  # type: ignore[attr-defined]
            if mods == Qt.KeyboardModifier.NoModifier:
                if key == Qt.Key.Key_Space:
                    self._on_space_pressed()
                    return True
                if key == Qt.Key.Key_Left and not isinstance(focus_widget, QSlider):
                    self.player.seek_relative_sec(-5)
                    return True
                if key == Qt.Key.Key_Right and not isinstance(focus_widget, QSlider):
                    self.player.seek_relative_sec(5)
                    return True
        return super().eventFilter(watched, event)

    def _restore_ui_state(self) -> None:
        state = AppSettings.load_ui_state(self._settings_store)
        geom = state.get("window_geometry")
        if geom is not None:
            self.restoreGeometry(geom)
        main_split = state.get("main_splitter_state")
        if main_split is not None:
            self._main_splitter.restoreState(main_split)
        else:
            QTimer.singleShot(
                0, lambda: self._main_splitter.setSizes([340, 420])
            )
        bot_split = state.get("bottom_splitter_state")
        if bot_split is not None:
            self._bottom_splitter.restoreState(bot_split)
        else:
            QTimer.singleShot(
                0, lambda: self._bottom_splitter.setSizes([600, 600])
            )

    # --- Public / Programmatic Workspace API ---

    def all_tracks(self) -> list[TrackItem]:
        return list(self._tracks_by_path.values())

    def dirty_tracks(self) -> list[TrackItem]:
        return [t for t in self._tracks_by_path.values() if t.is_dirty]

    def add_tracks(self, tracks: Sequence[TrackItem]) -> int:
        grouped: dict[BucketType, list[TrackItem]] = {
            BucketType.UNCLASSIFIED: [],
            BucketType.VOCAL: [],
            BucketType.INSTRUMENTAL: [],
        }
        added = 0
        for track in tracks:
            resolved = track.file_path.resolve()
            if resolved in self._tracks_by_path:
                continue
            track.file_path = resolved
            self._tracks_by_path[resolved] = track
            grouped[track.current_bucket].append(track)
            added += 1

        for bucket, items in grouped.items():
            if items:
                self._panes[bucket].model.append_tracks(items)

        if added:
            self._refresh_counts_and_actions()
        return added

    def move_tracks(
        self,
        tracks: Sequence[TrackItem],
        target_bucket: BucketType,
        source: TagSource = TagSource.MANUAL,
    ) -> None:
        cmd = MoveTracksCommand.to_bucket(
            tracks=tracks,
            target_bucket=target_bucket,
            target_source=source,
            on_buckets_changed=self._rebuild_bucket_models,
        )
        if cmd.has_changes:
            self.undo_stack.push(cmd)

    def remove_tracks(self, tracks: Sequence[TrackItem]) -> None:
        unique_tracks = [
            t for t in tracks if t.file_path.resolve() in self._tracks_by_path
        ]
        if not unique_tracks:
            return
        cmd = RemoveTracksCommand(
            tracks=unique_tracks,
            remove_callback=self._apply_remove_tracks,
            restore_callback=self._apply_restore_tracks,
        )
        self.undo_stack.push(cmd)

    def clear_all_tracks(self) -> None:
        tracks = self.all_tracks()
        if not tracks:
            return
        cmd = ClearTracksCommand(
            tracks=tracks,
            remove_callback=self._apply_remove_tracks,
            restore_callback=self._apply_restore_tracks,
        )
        self.undo_stack.push(cmd)

    def play_track(self, track: TrackItem) -> None:
        self.player.load_and_play(
            track,
            start_position_sec=self.settings.playback_start_position_sec,
            start_mode=self.settings.playback_start_mode,
            start_percent=self.settings.playback_start_percent,
        )

    def save_tracks(
        self, tracks: Optional[Sequence[TrackItem]] = None
    ) -> tuple[int, list[tuple[TrackItem, str]]]:
        targets = list(tracks) if tracks is not None else self.dirty_tracks()
        targets = [t for t in targets if t.is_dirty]
        if not targets:
            self._set_status_message("没有待保存的修改")
            return 0, []

        succeeded = 0
        failures: list[tuple[TrackItem, str]] = []
        affected_buckets: set[BucketType] = set()

        for track in targets:
            restore_token = self.player.release_if_loaded(track.file_path)
            try:
                write_vocal_type(track.file_path, track.target_vocal_type)
                track.original_vocal_type = track.target_vocal_type
                track.save_error = None
                succeeded += 1
            except Exception as exc:
                err_msg = str(exc) or exc.__class__.__name__
                track.save_error = err_msg
                failures.append((track, err_msg))
            finally:
                if restore_token is not None:
                    self.player.restore_after_save(restore_token)

            affected_buckets.add(track.current_bucket)

        for bucket in affected_buckets:
            self._panes[bucket].model.notify_all_updated()

        self._refresh_counts_and_actions()

        if failures:
            self._set_status_message(
                f"保存完成：成功 {succeeded} 首，失败 {len(failures)} 首"
            )
            detail_lines = [f"• {t.file_name}: {err}" for t, err in failures[:10]]
            if len(failures) > 10:
                detail_lines.append(f"... 另有 {len(failures) - 10} 个文件失败")
            QMessageBox.warning(
                self,
                "部分文件保存失败",
                "以下文件写入标签失败（其余文件已保存）：\n\n" + "\n".join(detail_lines),
            )
        else:
            self._set_status_message(f"已成功保存 {succeeded} 首曲目的 VOCAL_TYPE 标签")

        return succeeded, failures

    def import_paths(self, paths: list[Path]) -> None:
        if not paths:
            return
        if self.import_manager.is_running():
            self._set_status_message("正在导入其他文件，请稍候...")
            return
        started = self.import_manager.start_import(
            paths=paths,
            existing_paths=set(self._tracks_by_path.keys()),
            auto_classify_zxx=self.settings.auto_classify_zxx_as_instrumental,
        )
        if not started:
            self._set_status_message("未开始导入")

    def open_settings_dialog(self) -> bool:
        dialog = SettingsDialog(self.settings, parent=self)
        if dialog.exec() != SettingsDialog.DialogCode.Accepted:
            return False
        self.settings = dialog.result_settings()
        self.settings.save(self._settings_store)
        self._refresh_counts_and_actions()
        self._set_status_message("设置已保存")
        return True

    # --- Internal Callbacks & Helpers ---

    def _rebuild_bucket_models(self, affected_buckets: set[BucketType]) -> None:
        grouped: dict[BucketType, list[TrackItem]] = {b: [] for b in affected_buckets}
        for track in self._tracks_by_path.values():
            if track.current_bucket in grouped:
                grouped[track.current_bucket].append(track)

        for bucket in affected_buckets:
            self._panes[bucket].model.set_tracks(grouped[bucket])
        self._refresh_counts_and_actions()

    def _apply_remove_tracks(self, tracks: Sequence[TrackItem]) -> None:
        paths = {t.file_path.resolve() for t in tracks}
        affected: set[BucketType] = set()
        current_player_path = self.player.current_path()
        if current_player_path is not None and current_player_path in paths:
            self.player.unload()

        for path in paths:
            removed = self._tracks_by_path.pop(path, None)
            if removed is not None:
                affected.add(removed.current_bucket)

        for bucket in affected:
            self._panes[bucket].model.remove_tracks_by_paths(paths)
        self._refresh_counts_and_actions()

    def _apply_restore_tracks(self, tracks: Sequence[TrackItem]) -> None:
        self.add_tracks(tracks)

    def _refresh_counts_and_actions(self) -> None:
        for pane in self._panes.values():
            pane.update_header_count()

        unclass_count = self._panes[BucketType.UNCLASSIFIED].model.rowCount()
        vocal_count = self._panes[BucketType.VOCAL].model.rowCount()
        inst_count = self._panes[BucketType.INSTRUMENTAL].model.rowCount()
        total_count = len(self._tracks_by_path)
        dirty_count = sum(1 for t in self._tracks_by_path.values() if t.is_dirty)

        self._counts_label.setText(
            f"总计 {total_count} ｜ 未定 {unclass_count} ｜ Vocal {vocal_count} ｜ "
            f"非 Vocal {inst_count} ｜ 待保存 {dirty_count}"
        )

        self.act_save.setText(f"保存已修改 ({dirty_count})")
        self.act_save.setEnabled(dirty_count > 0)
        self.act_clear_all.setEnabled(total_count > 0)

        self._refresh_selection_actions()

    def _refresh_selection_actions(self) -> None:
        has_selection = any(bool(pane.selected_tracks()) for pane in self._panes.values())
        self.act_remove_selected.setEnabled(has_selection)

    def _set_status_message(self, text: str) -> None:
        self._status_msg_label.setText(text)

    def _focused_pane(self) -> Optional[BucketPane]:
        focus = QApplication.focusWidget()
        for pane in self._panes.values():
            if focus is pane.table_view or pane.isAncestorOf(focus):
                return pane
        return None

    def _play_selected_in_focused_pane(self) -> None:
        focused = self._focused_pane()
        if focused is not None:
            track = focused.first_selected_or_current_track()
            if track is not None:
                self.play_track(track)
                return
        for pane in (self.unclassified_pane, self.vocal_pane, self.instrumental_pane):
            track = pane.first_selected_or_current_track()
            if track is not None:
                self.play_track(track)
                return

    def _on_space_pressed(self) -> None:
        if self.player.has_loaded_media():
            self.player.toggle_play_pause()
        else:
            self._play_selected_in_focused_pane()

    def _on_remove_selected_from_focused(self) -> None:
        focused = self._focused_pane()
        if focused is not None:
            selected = focused.selected_tracks()
            if selected:
                self.remove_tracks(selected)
                return
        all_selected: list[TrackItem] = []
        for pane in self._panes.values():
            all_selected.extend(pane.selected_tracks())
        if all_selected:
            self.remove_tracks(all_selected)

    def _on_tracks_dropped_paths(
        self, paths: list[Path], target_bucket: BucketType
    ) -> None:
        tracks: list[TrackItem] = []
        for path in paths:
            track = self._tracks_by_path.get(path.resolve())
            if track is not None:
                tracks.append(track)
        if tracks:
            self.move_tracks(tracks, target_bucket, TagSource.MANUAL)

    def _on_add_files(self) -> None:
        exts = " ".join(f"*{ext}" for ext in sorted(SUPPORTED_EXTENSIONS))
        files, _ = QFileDialog.getOpenFileNames(
            self,
            "添加音频文件",
            "",
            f"支持的高品质音频 ({exts});;所有文件 (*)",
        )
        if files:
            self.import_paths([Path(f) for f in files])

    def _on_add_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "选择音乐文件夹")
        if folder:
            self.import_paths([Path(folder)])

    def _on_import_started(self) -> None:
        self._progress_bar.setRange(0, 0)
        self._progress_bar.show()
        self._set_status_message("正在导入音频文件...")

    def _on_import_batch_ready(self, batch: list[TrackItem]) -> None:
        self.add_tracks(batch)

    def _on_import_finished(self, summary: ImportSummary) -> None:
        self._progress_bar.hide()
        self._progress_bar.setRange(0, 100)
        parts = [f"导入完成：新增 {summary.added} 首"]
        if summary.skipped_duplicates:
            parts.append(f"跳过重复 {summary.skipped_duplicates}")
        if summary.skipped_unsupported:
            parts.append(f"跳过不支持格式 {summary.skipped_unsupported}")
        if summary.read_errors:
            parts.append(f"读取失败 {summary.read_errors}")
        if summary.cancelled:
            parts.append("（已取消）")
        self._set_status_message("，".join(parts))

    def _on_volume_changed_by_user(self, vol: float) -> None:
        self.settings.playback_volume = round(max(0.0, min(1.0, vol)), 4)

    # --- Drag & Drop on Window ---

    def dragEnterEvent(self, event) -> None:
        mime = event.mimeData()
        if mime.hasUrls() and any(u.isLocalFile() for u in mime.urls()):
            event.acceptProposedAction()
            return
        super().dragEnterEvent(event)

    def dropEvent(self, event) -> None:
        mime = event.mimeData()
        if mime.hasUrls():
            paths = [Path(u.toLocalFile()) for u in mime.urls() if u.isLocalFile()]
            if paths:
                self.import_paths(paths)
                event.acceptProposedAction()
                return
        super().dropEvent(event)

    # --- Window Close ---

    def closeEvent(self, event: QCloseEvent) -> None:
        dirty = self.dirty_tracks()
        if dirty:
            box = QMessageBox(self)
            box.setIcon(QMessageBox.Icon.Question)
            box.setWindowTitle("未保存的修改")
            box.setText(f"当前还有 {len(dirty)} 首曲目的分类尚未写入文件标签。")
            box.setInformativeText("退出前是否保存这些修改？")

            btn_save = box.addButton("保存并退出", QMessageBox.ButtonRole.AcceptRole)
            btn_discard = box.addButton("放弃更改并退出", QMessageBox.ButtonRole.DestructiveRole)
            btn_cancel = box.addButton("取消", QMessageBox.ButtonRole.RejectRole)
            box.setDefaultButton(btn_save)
            box.exec()

            clicked = box.clickedButton()
            if clicked == btn_cancel or clicked is None:
                event.ignore()
                return
            if clicked == btn_save:
                _, failures = self.save_tracks(dirty)
                if failures:
                    confirm = QMessageBox.question(
                        self,
                        "仍有未保存文件",
                        "部分文件写入失败，仍要退出吗？",
                        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    )
                    if confirm != QMessageBox.StandardButton.Yes:
                        event.ignore()
                        return
            elif clicked != btn_discard:
                event.ignore()
                return

        self.import_manager.cancel()
        self.player.unload()

        self.settings.save(self._settings_store)
        AppSettings.save_ui_state(
            geometry=self.saveGeometry(),
            main_splitter_state=self._main_splitter.saveState(),
            bottom_splitter_state=self._bottom_splitter.saveState(),
            settings_store=self._settings_store,
        )
        event.accept()
