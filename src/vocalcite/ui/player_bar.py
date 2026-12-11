from __future__ import annotations

from typing import Optional

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QMouseEvent, QPainter, QPaintEvent
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QSlider,
    QStyle,
    QStyleOptionSlider,
    QWidget,
)

from vocalcite.models.track import TrackItem
from vocalcite.services.player import PlayerService


def _format_ms(ms: int) -> str:
    if ms <= 0:
        return "00:00"
    total_sec = ms // 1000
    minutes, secs = divmod(total_sec, 60)
    return f"{minutes:02d}:{secs:02d}"


class ElidedLabel(QLabel):
    """Single-line label that dynamically elides overflowing text on resize."""

    def __init__(self, text: str = "", parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._full_text = text
        self.setMinimumWidth(140)
        self.setMaximumWidth(280)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

    def text(self) -> str:
        return self._full_text

    def full_text(self) -> str:
        return self._full_text

    def setText(self, text: str) -> None:
        self._full_text = text
        self.updateGeometry()
        self.update()

    def elided_text(self) -> str:
        available_width = max(0, self.contentsRect().width())
        return self.fontMetrics().elidedText(
            self._full_text, Qt.TextElideMode.ElideRight, available_width
        )

    def sizeHint(self) -> QSize:
        base = super().sizeHint()
        text_width = self.fontMetrics().horizontalAdvance(self._full_text)
        clamped_w = max(self.minimumWidth(), min(self.maximumWidth(), text_width))
        return QSize(clamped_w, max(base.height(), self.fontMetrics().height()))

    def minimumSizeHint(self) -> QSize:
        base = super().minimumSizeHint()
        return QSize(self.minimumWidth(), max(base.height(), self.fontMetrics().height()))

    def paintEvent(self, event: QPaintEvent) -> None:
        rect = self.contentsRect()
        if rect.width() <= 0 or rect.height() <= 0:
            return
        painter = QPainter(self)
        self.style().drawItemText(
            painter,
            rect,
            int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft),
            self.palette(),
            self.isEnabled(),
            self.elided_text(),
            self.foregroundRole(),
        )


class SeekSlider(QSlider):
    """Horizontal seek slider supporting click-to-seek and drag-to-seek."""

    seek_requested = Signal(int)

    def __init__(
        self,
        orientation: Qt.Orientation = Qt.Orientation.Horizontal,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(orientation, parent)
        self._is_dragging = False

    def _value_for_x(self, pos_x: float) -> int:
        minimum = self.minimum()
        maximum = self.maximum()
        if maximum <= minimum:
            return minimum
        opt = QStyleOptionSlider()
        self.initStyleOption(opt)
        groove = self.style().subControlRect(
            QStyle.ComplexControl.CC_Slider,
            opt,
            QStyle.SubControl.SC_SliderGroove,
            self,
        )
        if groove.width() <= 0:
            return minimum
        click_x = int(round(pos_x))
        val = QStyle.sliderValueFromPosition(
            minimum,
            maximum,
            click_x - groove.left(),
            groove.width(),
            opt.upsideDown,
        )
        return max(minimum, min(maximum, int(val)))

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            if self.maximum() > self.minimum():
                val = self._value_for_x(event.position().x())
                self._is_dragging = True
                self.setValue(val)
                self.sliderPressed.emit()
                self.sliderMoved.emit(val)
                self.seek_requested.emit(val)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._is_dragging and (event.buttons() & Qt.MouseButton.LeftButton):
            val = self._value_for_x(event.position().x())
            self.setValue(val)
            self.sliderMoved.emit(val)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self._is_dragging and event.button() == Qt.MouseButton.LeftButton:
            val = self._value_for_x(event.position().x())
            self._is_dragging = False
            self.setValue(val)
            self.seek_requested.emit(val)
            self.sliderReleased.emit()
            event.accept()
            return
        super().mouseReleaseEvent(event)


class PlayerBar(QWidget):
    """Compact single-row playback control bar docked below the toolbar."""

    volume_changed_by_user = Signal(float)
    play_requested_when_empty = Signal()

    def __init__(self, player: PlayerService, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._player = player
        self._is_seeking = False
        self._duration_ms = 0

        self._build_ui()
        self._connect_signals()
        self._sync_initial_state()

    def _build_ui(self) -> None:
        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 4, 8, 4)
        layout.setSpacing(6)

        style = self.style()

        self._play_pause_btn = QPushButton(self)
        self._play_pause_btn.setIcon(style.standardIcon(QStyle.StandardPixmap.SP_MediaPlay))
        self._play_pause_btn.setText("播放")
        self._play_pause_btn.setToolTip("播放 / 暂停 (Space)")
        self._play_pause_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        layout.addWidget(self._play_pause_btn)

        self._stop_btn = QPushButton(self)
        self._stop_btn.setIcon(style.standardIcon(QStyle.StandardPixmap.SP_MediaStop))
        self._stop_btn.setToolTip("停止播放")
        self._stop_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        layout.addWidget(self._stop_btn)

        self._track_label = ElidedLabel("未加载曲目", self)
        layout.addWidget(self._track_label, stretch=1)

        self._seek_back_btn = QPushButton("-15s", self)
        self._seek_back_btn.setToolTip("后退 15 秒")
        self._seek_back_btn.setFixedWidth(44)
        self._seek_back_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        layout.addWidget(self._seek_back_btn)

        self._seek_slider = SeekSlider(Qt.Orientation.Horizontal, self)
        self._seek_slider.setRange(0, 0)
        self._seek_slider.setTracking(True)
        self._seek_slider.setToolTip("点击进度条任意位置跳转")
        self._seek_slider.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        layout.addWidget(self._seek_slider, stretch=3)

        self._seek_fwd_btn = QPushButton("+15s", self)
        self._seek_fwd_btn.setToolTip("前进 15 秒")
        self._seek_fwd_btn.setFixedWidth(44)
        self._seek_fwd_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        layout.addWidget(self._seek_fwd_btn)

        self._time_label = QLabel("00:00 / 00:00", self)
        self._time_label.setMinimumWidth(92)
        self._time_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self._time_label)

        self._mute_btn = QPushButton(self)
        self._mute_btn.setCheckable(True)
        self._mute_btn.setIcon(style.standardIcon(QStyle.StandardPixmap.SP_MediaVolume))
        self._mute_btn.setToolTip("静音 / 取消静音")
        self._mute_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        layout.addWidget(self._mute_btn)

        self._volume_slider = QSlider(Qt.Orientation.Horizontal, self)
        self._volume_slider.setRange(0, 100)
        self._volume_slider.setFixedWidth(90)
        self._volume_slider.setToolTip("音量")
        self._volume_slider.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        layout.addWidget(self._volume_slider)

    def _connect_signals(self) -> None:
        self._play_pause_btn.clicked.connect(self._on_play_pause_clicked)
        self._stop_btn.clicked.connect(self._player.stop)
        self._seek_back_btn.clicked.connect(lambda: self._player.seek_relative_sec(-15))
        self._seek_fwd_btn.clicked.connect(lambda: self._player.seek_relative_sec(15))

        self._seek_slider.sliderPressed.connect(self._on_slider_pressed)
        self._seek_slider.sliderMoved.connect(self._on_slider_moved)
        self._seek_slider.sliderReleased.connect(self._on_slider_released)
        self._seek_slider.seek_requested.connect(self._on_seek_requested)

        self._mute_btn.toggled.connect(self._player.set_muted)
        self._volume_slider.valueChanged.connect(self._on_volume_slider_changed)

        self._player.track_changed.connect(self._on_track_changed)
        self._player.playback_state_changed.connect(self._on_playback_state_changed)
        self._player.position_changed.connect(self._on_position_changed)
        self._player.duration_changed.connect(self._on_duration_changed)
        self._player.muted_changed.connect(self._on_muted_changed)
        self._player.volume_changed.connect(self._on_player_volume_changed)

    def _sync_initial_state(self) -> None:
        vol_pct = int(round(self._player.volume() * 100))
        self._volume_slider.blockSignals(True)
        self._volume_slider.setValue(vol_pct)
        self._volume_slider.blockSignals(False)
        self._on_muted_changed(self._player.is_muted())
        self._on_playback_state_changed(self._player.is_playing())

    def _on_play_pause_clicked(self) -> None:
        if not self._player.has_loaded_media():
            self.play_requested_when_empty.emit()
            return
        self._player.toggle_play_pause()

    def _on_slider_pressed(self) -> None:
        self._is_seeking = True

    def _on_slider_moved(self, value: int) -> None:
        self._time_label.setText(f"{_format_ms(value)} / {_format_ms(self._duration_ms)}")

    def _on_slider_released(self) -> None:
        self._is_seeking = False

    def _on_seek_requested(self, target_ms: int) -> None:
        self._time_label.setText(f"{_format_ms(target_ms)} / {_format_ms(self._duration_ms)}")
        self._player.seek_ms(target_ms)

    def _on_volume_slider_changed(self, value: int) -> None:
        vol = max(0.0, min(1.0, value / 100.0))
        self._player.set_volume(vol)
        self.volume_changed_by_user.emit(vol)

    def _on_player_volume_changed(self, vol: float) -> None:
        pct = int(round(max(0.0, min(1.0, vol)) * 100))
        if self._volume_slider.value() != pct:
            self._volume_slider.blockSignals(True)
            self._volume_slider.setValue(pct)
            self._volume_slider.blockSignals(False)

    def _on_muted_changed(self, muted: bool) -> None:
        style = self.style()
        icon_enum = (
            QStyle.StandardPixmap.SP_MediaVolumeMuted
            if muted
            else QStyle.StandardPixmap.SP_MediaVolume
        )
        self._mute_btn.setIcon(style.standardIcon(icon_enum))
        if self._mute_btn.isChecked() != muted:
            self._mute_btn.blockSignals(True)
            self._mute_btn.setChecked(muted)
            self._mute_btn.blockSignals(False)

    def _on_playback_state_changed(self, playing: bool) -> None:
        style = self.style()
        if playing:
            self._play_pause_btn.setIcon(style.standardIcon(QStyle.StandardPixmap.SP_MediaPause))
            self._play_pause_btn.setText("暂停")
        else:
            self._play_pause_btn.setIcon(style.standardIcon(QStyle.StandardPixmap.SP_MediaPlay))
            self._play_pause_btn.setText("播放")

    def _on_track_changed(self, track: Optional[TrackItem]) -> None:
        if track is None:
            self._track_label.setText("未加载曲目")
            self._track_label.setToolTip("")
            self._duration_ms = 0
            self._seek_slider.setRange(0, 0)
            self._time_label.setText("00:00 / 00:00")
            return

        title = track.display_title
        artist = track.artist
        display_text = f"{title} — {artist}" if artist else title
        self._track_label.setText(display_text)
        self._track_label.setToolTip(f"{display_text}\n{track.file_path}")

        est_ms = int(round(track.duration_sec * 1000)) if track.duration_sec > 0 else 0
        self._duration_ms = est_ms
        self._seek_slider.setRange(0, est_ms)
        self._time_label.setText(f"00:00 / {_format_ms(est_ms)}")

    def _on_duration_changed(self, duration_ms: int) -> None:
        if duration_ms > 0:
            self._duration_ms = duration_ms
            self._seek_slider.setRange(0, duration_ms)
            current = self._seek_slider.value() if self._is_seeking else self._player.position_ms()
            self._time_label.setText(f"{_format_ms(current)} / {_format_ms(duration_ms)}")

    def _on_position_changed(self, pos_ms: int) -> None:
        if self._is_seeking:
            return
        if self._duration_ms > 0:
            pos_ms = min(pos_ms, self._duration_ms)
        self._seek_slider.setValue(pos_ms)
        self._time_label.setText(f"{_format_ms(pos_ms)} / {_format_ms(self._duration_ms)}")
