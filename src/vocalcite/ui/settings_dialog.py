from __future__ import annotations

import os
import shutil
from dataclasses import replace
from typing import Optional

from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from vocalcite.models.settings import AppSettings


def check_ffmpeg_availability(configured_path: str = "") -> tuple[bool, str]:
    """Check audio decoder availability (Qt QAudioDecoder first, external ffmpeg fallback)."""
    try:
        from vocalcite.services.audio_decoder import is_audio_decoder_available

        return is_audio_decoder_available(configured_path)
    except ImportError:
        cleaned = configured_path.strip()
        if cleaned:
            found = shutil.which(cleaned)
            if found:
                return True, found
            if os.path.isfile(cleaned):
                return True, os.path.abspath(cleaned)
            return False, f"未找到指定的 ffmpeg: {cleaned}"
        found = shutil.which("ffmpeg")
        if found:
            return True, found
        return False, "未在系统 PATH 中找到 ffmpeg"


class SettingsDialog(QDialog):
    """Application settings dialog (Section 7.5)."""

    def __init__(
        self,
        settings: AppSettings,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._original_settings = replace(settings)
        self.setWindowTitle("设置")
        self.setMinimumWidth(540)

        self._build_ui()
        self._load_from_settings(self._original_settings)
        self._check_ffmpeg_status()

    def _build_ui(self) -> None:
        root_layout = QVBoxLayout(self)
        root_layout.setSpacing(12)

        # Group 1: Import & Classification Rules
        import_group = QGroupBox("导入与归类规则", self)
        import_layout = QVBoxLayout(import_group)
        self.zxx_checkbox = QCheckBox(
            "拖入无 VOCAL_TYPE 但含 LANGUAGE=zxx 的曲目时，自动归入「非 Vocal」（标为待保存）",
            import_group,
        )
        import_layout.addWidget(self.zxx_checkbox)
        root_layout.addWidget(import_group)

        # Group 2: VAD Detection & Thresholds
        vad_group = QGroupBox("VAD 检测与阈值", self)
        vad_form = QFormLayout(vad_group)
        vad_form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)

        ffmpeg_row = QWidget(vad_group)
        ffmpeg_row_layout = QHBoxLayout(ffmpeg_row)
        ffmpeg_row_layout.setContentsMargins(0, 0, 0, 0)
        ffmpeg_row_layout.setSpacing(6)

        self.ffmpeg_edit = QLineEdit(ffmpeg_row)
        self.ffmpeg_edit.setPlaceholderText("留空则默认使用内置 Qt 解码器（可选填外部 ffmpeg 作为回退）")
        ffmpeg_row_layout.addWidget(self.ffmpeg_edit, stretch=1)

        self.browse_ffmpeg_btn = QPushButton("浏览...", ffmpeg_row)
        self.browse_ffmpeg_btn.clicked.connect(self._on_browse_ffmpeg)
        ffmpeg_row_layout.addWidget(self.browse_ffmpeg_btn)

        self.check_ffmpeg_btn = QPushButton("检测可用性", ffmpeg_row)
        self.check_ffmpeg_btn.clicked.connect(self._check_ffmpeg_status)
        ffmpeg_row_layout.addWidget(self.check_ffmpeg_btn)

        vad_form.addRow("外部 ffmpeg（可选回退）：", ffmpeg_row)

        self.ffmpeg_status_label = QLabel("", vad_group)
        self.ffmpeg_status_label.setWordWrap(True)
        vad_form.addRow("", self.ffmpeg_status_label)

        self.vocal_threshold_spin = QDoubleSpinBox(vad_group)
        self.vocal_threshold_spin.setRange(0.05, 0.95)
        self.vocal_threshold_spin.setSingleStep(0.05)
        self.vocal_threshold_spin.setDecimals(2)
        vad_form.addRow("Vocal 判定下限（≥）：", self.vocal_threshold_spin)

        self.instrumental_threshold_spin = QDoubleSpinBox(vad_group)
        self.instrumental_threshold_spin.setRange(0.00, 0.50)
        self.instrumental_threshold_spin.setSingleStep(0.05)
        self.instrumental_threshold_spin.setDecimals(2)
        vad_form.addRow("非 Vocal 判定上限（≤）：", self.instrumental_threshold_spin)

        cpu_max = max(1, os.cpu_count() or 1)
        self.workers_spin = QSpinBox(vad_group)
        self.workers_spin.setRange(1, cpu_max)
        vad_form.addRow("并发线程数：", self.workers_spin)

        root_layout.addWidget(vad_group)

        # Group 3: Player Settings
        player_group = QGroupBox("播放器设置", self)
        player_form = QFormLayout(player_group)

        start_row = QWidget(player_group)
        start_layout = QHBoxLayout(start_row)
        start_layout.setContentsMargins(0, 0, 0, 0)
        start_layout.setSpacing(8)

        self.start_mode_combo = QComboBox(start_row)
        self.start_mode_combo.addItem("按秒数 (秒)", "seconds")
        self.start_mode_combo.addItem("按百分比 (%)", "percent")
        self.start_mode_combo.currentIndexChanged.connect(self._update_start_position_widgets)
        start_layout.addWidget(self.start_mode_combo)

        self.start_pos_spin = QSpinBox(start_row)
        self.start_pos_spin.setRange(0, 300)
        self.start_pos_spin.setSuffix(" 秒")
        start_layout.addWidget(self.start_pos_spin)

        self.start_percent_spin = QSpinBox(start_row)
        self.start_percent_spin.setRange(0, 95)
        self.start_percent_spin.setSuffix(" %")
        start_layout.addWidget(self.start_percent_spin)

        start_layout.addStretch(1)

        player_form.addRow("选中曲目播放时的起播位置：", start_row)

        start_hint = QLabel("0 表示从头播放，不跳转；若超出曲目时长自动从头播放", player_group)
        start_hint.setStyleSheet("color: #666666;")
        start_hint.setWordWrap(True)
        player_form.addRow("", start_hint)

        root_layout.addWidget(player_group)

        # Dialog Buttons
        self.button_box = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
            self,
        )
        ok_btn = self.button_box.button(QDialogButtonBox.StandardButton.Ok)
        if ok_btn is not None:
            ok_btn.setText("确定")
        cancel_btn = self.button_box.button(QDialogButtonBox.StandardButton.Cancel)
        if cancel_btn is not None:
            cancel_btn.setText("取消")

        self.button_box.accepted.connect(self.accept)
        self.button_box.rejected.connect(self.reject)
        root_layout.addWidget(self.button_box)

    def _load_from_settings(self, settings: AppSettings) -> None:
        self.zxx_checkbox.setChecked(settings.auto_classify_zxx_as_instrumental)
        self.ffmpeg_edit.setText(settings.ffmpeg_path)
        self.vocal_threshold_spin.setValue(settings.vad_vocal_threshold)
        self.instrumental_threshold_spin.setValue(settings.vad_instrumental_threshold)
        self.workers_spin.setValue(min(settings.vad_workers, self.workers_spin.maximum()))
        mode_idx = self.start_mode_combo.findData(settings.playback_start_mode)
        self.start_mode_combo.setCurrentIndex(mode_idx if mode_idx >= 0 else 0)
        self.start_pos_spin.setValue(settings.playback_start_position_sec)
        self.start_percent_spin.setValue(settings.playback_start_percent)
        self._update_start_position_widgets()

    def _update_start_position_widgets(self) -> None:
        is_percent = self.start_mode_combo.currentData() == "percent"
        self.start_pos_spin.setVisible(not is_percent)
        self.start_percent_spin.setVisible(is_percent)

    def _on_browse_ffmpeg(self) -> None:
        file_filter = "可执行文件 (*.exe);;所有文件 (*)" if os.name == "nt" else "所有文件 (*)"
        selected, _ = QFileDialog.getOpenFileName(
            self,
            "选择 ffmpeg 可执行文件",
            self.ffmpeg_edit.text().strip(),
            file_filter,
        )
        if selected:
            self.ffmpeg_edit.setText(selected)
            self._check_ffmpeg_status()

    def _check_ffmpeg_status(self) -> None:
        ok, detail = check_ffmpeg_availability(self.ffmpeg_edit.text().strip())
        if ok:
            self.ffmpeg_status_label.setText(f"可用：{detail}")
            self.ffmpeg_status_label.setStyleSheet("color: #188038;")
        else:
            self.ffmpeg_status_label.setText(f"不可用：{detail}")
            self.ffmpeg_status_label.setStyleSheet("color: #d93025;")

    def validate_inputs(self) -> tuple[bool, str]:
        vocal_th = round(self.vocal_threshold_spin.value(), 4)
        inst_th = round(self.instrumental_threshold_spin.value(), 4)
        if inst_th >= vocal_th:
            return (
                False,
                f"「非 Vocal 判定上限」({inst_th:.2f}) 必须严格小于「Vocal 判定下限」({vocal_th:.2f})。",
            )
        return True, ""

    def result_settings(self) -> AppSettings:
        return AppSettings(
            ffmpeg_path=self.ffmpeg_edit.text().strip(),
            auto_classify_zxx_as_instrumental=self.zxx_checkbox.isChecked(),
            vad_vocal_threshold=round(self.vocal_threshold_spin.value(), 4),
            vad_instrumental_threshold=round(self.instrumental_threshold_spin.value(), 4),
            vad_workers=int(self.workers_spin.value()),
            playback_start_mode=str(self.start_mode_combo.currentData() or "seconds"),
            playback_start_position_sec=int(self.start_pos_spin.value()),
            playback_start_percent=int(self.start_percent_spin.value()),
            playback_volume=self._original_settings.playback_volume,
        )

    def accept(self) -> None:
        ok, err_msg = self.validate_inputs()
        if not ok:
            QMessageBox.warning(self, "参数校验失败", err_msg)
            return
        super().accept()
