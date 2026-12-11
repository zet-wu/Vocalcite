from __future__ import annotations

from dataclasses import replace
from typing import Optional

from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from vocalcite.models.settings import AppSettings


class SettingsDialog(QDialog):
    """Application settings dialog."""

    def __init__(
        self,
        settings: AppSettings,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._original_settings = replace(settings)
        self.setWindowTitle("设置")
        self.setMinimumWidth(500)

        self._build_ui()
        self._load_from_settings(self._original_settings)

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

        # Group 2: Player Settings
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
        mode_idx = self.start_mode_combo.findData(settings.playback_start_mode)
        self.start_mode_combo.setCurrentIndex(mode_idx if mode_idx >= 0 else 0)
        self.start_pos_spin.setValue(settings.playback_start_position_sec)
        self.start_percent_spin.setValue(settings.playback_start_percent)
        self._update_start_position_widgets()

    def _update_start_position_widgets(self) -> None:
        is_percent = self.start_mode_combo.currentData() == "percent"
        self.start_pos_spin.setVisible(not is_percent)
        self.start_percent_spin.setVisible(is_percent)

    def validate_inputs(self) -> tuple[bool, str]:
        return True, ""

    def result_settings(self) -> AppSettings:
        return AppSettings(
            auto_classify_zxx_as_instrumental=self.zxx_checkbox.isChecked(),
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
