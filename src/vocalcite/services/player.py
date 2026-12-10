from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Optional

from PySide6.QtCore import QCoreApplication, QObject, QTimer, QUrl, Signal
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer

from vocalcite.models.track import TrackItem


def compute_start_position_ms(
    duration_ms: int,
    start_mode: str = "seconds",
    start_position_sec: int = 0,
    start_percent: int = 0,
) -> int:
    """Compute target start position in ms; returns 0 if disabled or out of range."""
    if duration_ms <= 0:
        return 0
    if start_mode == "percent":
        pct = int(start_percent)
        if 0 < pct < 100:
            return int(round(duration_ms * (pct / 100.0)))
        return 0
    ms = max(0, int(start_position_sec)) * 1000
    return ms if 0 < ms < duration_ms else 0


class PlayerService(QObject):
    """QMediaPlayer wrapper with configurable start position and save-time handle release."""

    track_changed = Signal(object)         # Optional[TrackItem]
    playback_state_changed = Signal(bool)  # True when playing
    position_changed = Signal(int)         # milliseconds
    duration_changed = Signal(int)         # milliseconds
    volume_changed = Signal(float)         # 0.0 .. 1.0
    muted_changed = Signal(bool)
    error_occurred = Signal(str)

    def __init__(self, initial_volume: float = 0.8, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self._audio_output = QAudioOutput(self)
        self._player = QMediaPlayer(self)
        self._player.setAudioOutput(self._audio_output)

        clamped_vol = max(0.0, min(1.0, float(initial_volume)))
        self._audio_output.setVolume(clamped_vol)

        self._current_track: Optional[TrackItem] = None
        self._current_path: Optional[Path] = None
        self._load_generation: int = 0
        self._pending_seek_spec: Optional[tuple[str, int]] = None

        self._player.playbackStateChanged.connect(self._on_playback_state_changed)
        self._player.positionChanged.connect(self._on_position_changed)
        self._player.durationChanged.connect(self._on_duration_changed)
        self._player.mediaStatusChanged.connect(self._on_media_status_changed)
        self._player.seekableChanged.connect(self._on_seekable_changed)
        self._player.errorOccurred.connect(self._on_player_error)
        self._audio_output.volumeChanged.connect(self._on_volume_changed)
        self._audio_output.mutedChanged.connect(self.muted_changed)

    @property
    def _pending_seek_ms(self) -> Optional[int]:
        if self._pending_seek_spec is not None and self._pending_seek_spec[0] == "ms":
            return self._pending_seek_spec[1]
        return None

    def current_path(self) -> Optional[Path]:
        return self._current_path

    def current_track(self) -> Optional[TrackItem]:
        return self._current_track

    def is_playing(self) -> bool:
        return self._player.playbackState() == QMediaPlayer.PlaybackState.PlayingState

    def has_loaded_media(self) -> bool:
        return self._current_path is not None

    def position_ms(self) -> int:
        return max(0, int(self._player.position()))

    def duration_ms(self) -> int:
        dur = int(self._player.duration())
        if dur <= 0 and self._current_track is not None and self._current_track.duration_sec > 0:
            return int(round(self._current_track.duration_sec * 1000))
        return max(0, dur)

    def volume(self) -> float:
        return float(self._audio_output.volume())

    def is_muted(self) -> bool:
        return bool(self._audio_output.isMuted())

    def load_and_play(
        self,
        track: TrackItem,
        start_position_sec: int = 0,
        start_mode: str = "seconds",
        start_percent: int = 0,
    ) -> None:
        resolved = track.file_path.resolve()
        self._load_generation += 1
        self._current_track = track
        self._current_path = resolved

        if start_mode == "percent":
            pct = int(start_percent)
            self._pending_seek_spec = ("percent", pct) if 0 < pct < 100 else None
        else:
            start_ms = max(0, int(start_position_sec)) * 1000
            self._pending_seek_spec = ("ms", start_ms) if start_ms > 0 else None

        self._player.stop()
        self._player.setSource(QUrl.fromLocalFile(str(resolved)))
        self._player.play()
        self.track_changed.emit(track)

    def toggle_play_pause(self) -> None:
        if self._current_path is None:
            return
        if self.is_playing():
            self._player.pause()
        else:
            self._player.play()

    def stop(self) -> None:
        self._load_generation += 1
        self._pending_seek_spec = None
        self._player.stop()
        if self._current_path is not None:
            self._player.setPosition(0)

    def unload(self) -> None:
        """Stop playback and clear source so Windows OS file handles are released immediately."""
        self._load_generation += 1
        self._pending_seek_spec = None
        self._current_track = None
        self._current_path = None
        self._player.stop()
        self._player.setSource(QUrl())
        QCoreApplication.processEvents()
        time.sleep(0.03)
        QCoreApplication.processEvents()
        self.track_changed.emit(None)
        self.position_changed.emit(0)
        self.duration_changed.emit(0)

    def seek_ms(self, pos_ms: int) -> None:
        if self._current_path is None:
            return
        dur = self.duration_ms()
        target = max(0, int(pos_ms))
        if dur > 0:
            target = min(target, dur)
        self._player.setPosition(target)

    def seek_relative_sec(self, delta_sec: int) -> None:
        if self._current_path is None:
            return
        target = self.position_ms() + int(delta_sec) * 1000
        self.seek_ms(target)

    def set_volume(self, vol: float) -> None:
        clamped = max(0.0, min(1.0, float(vol)))
        self._audio_output.setVolume(clamped)

    def set_muted(self, muted: bool) -> None:
        self._audio_output.setMuted(bool(muted))

    def release_if_loaded(self, target_path: Path) -> Optional[dict[str, Any]]:
        """
        Release OS file handles before saving tags if target_path is currently loaded.
        Returns a restore token for restore_after_save(), or None if not loaded.
        """
        resolved_target = target_path.resolve()
        if self._current_path is None or self._current_path != resolved_target:
            return None

        token: dict[str, Any] = {
            "track": self._current_track,
            "path": self._current_path,
            "position_ms": max(0, int(self._player.position())),
            "duration_ms": self.duration_ms(),
            "was_playing": self.is_playing(),
        }

        self._load_generation += 1
        self._pending_seek_spec = None
        self._player.stop()
        self._player.setSource(QUrl())
        self._current_path = None

        QCoreApplication.processEvents()
        time.sleep(0.03)
        QCoreApplication.processEvents()
        return token

    def restore_after_save(self, token: Optional[dict[str, Any]]) -> None:
        """Reload a track paused at its previous position after saving."""
        if not token:
            return
        track: Optional[TrackItem] = token.get("track")
        path: Optional[Path] = token.get("path")
        if path is None:
            return

        resolved = path.resolve()
        self._load_generation += 1
        self._current_track = track
        self._current_path = resolved
        pos_ms = max(0, int(token.get("position_ms", 0)))
        self._pending_seek_spec = ("ms", pos_ms) if pos_ms > 0 else None

        self._player.setSource(QUrl.fromLocalFile(str(resolved)))
        self._player.pause()
        self.track_changed.emit(track)

    def _verify_pending_seek(self, generation: int, target_ms: int) -> None:
        if self._load_generation != generation or self._current_path is None:
            return
        if self._player.position() < max(0, target_ms - 1000):
            self._player.setPosition(target_ms)

    def _try_apply_pending_seek(self, duration_ms: Optional[int] = None) -> None:
        if self._pending_seek_spec is None:
            return
        dur = duration_ms if duration_ms is not None and duration_ms > 0 else int(self._player.duration())
        if dur <= 0:
            return
        if not self._player.isSeekable():
            return
        if self._player.mediaStatus() not in (
            QMediaPlayer.MediaStatus.LoadedMedia,
            QMediaPlayer.MediaStatus.BufferedMedia,
        ):
            return

        mode, val = self._pending_seek_spec
        if mode == "percent":
            target_ms = compute_start_position_ms(dur, start_mode="percent", start_percent=val)
        else:
            target_ms = val if 0 < val < dur else 0

        self._pending_seek_spec = None
        if target_ms > 0:
            self._player.setPosition(target_ms)
            gen = self._load_generation
            QTimer.singleShot(100, lambda: self._verify_pending_seek(gen, target_ms))

    def _on_playback_state_changed(self, state: QMediaPlayer.PlaybackState) -> None:
        is_playing = state == QMediaPlayer.PlaybackState.PlayingState
        self.playback_state_changed.emit(is_playing)
        if is_playing:
            self._try_apply_pending_seek()

    def _on_position_changed(self, position: int) -> None:
        self.position_changed.emit(max(0, int(position)))

    def _on_duration_changed(self, duration: int) -> None:
        dur = max(0, int(duration))
        self.duration_changed.emit(dur)
        self._try_apply_pending_seek(dur)

    def _on_media_status_changed(self, status: QMediaPlayer.MediaStatus) -> None:
        if status in (
            QMediaPlayer.MediaStatus.LoadedMedia,
            QMediaPlayer.MediaStatus.BufferedMedia,
        ):
            self._try_apply_pending_seek()
        elif status == QMediaPlayer.MediaStatus.InvalidMedia:
            self._pending_seek_spec = None

    def _on_seekable_changed(self, seekable: bool) -> None:
        if seekable:
            self._try_apply_pending_seek()

    def _on_player_error(self, error: QMediaPlayer.Error, error_string: str) -> None:
        if error != QMediaPlayer.Error.NoError:
            self._pending_seek_spec = None
            self.error_occurred.emit(error_string or "音频播放失败")

    def _on_volume_changed(self, volume: float) -> None:
        self.volume_changed.emit(float(volume))
