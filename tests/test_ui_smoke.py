from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
import wave
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox

from vocalcite.models.settings import AppSettings
from vocalcite.models.table_model import (
    COL_DURATION,
    COL_STATUS,
    COL_VAD_SCORE,
    TRACK_PATHS_MIME,
    TRACK_ROLE,
)
from vocalcite.models.track import BucketType, TagSource, TrackItem
from vocalcite.services.import_worker import ImportSummary, ImportWorker
from vocalcite.services.player import PlayerService, compute_start_position_ms
from vocalcite.services.vad_engine import VadResult
from vocalcite.ui.main_window import MainWindow
from vocalcite.ui.player_bar import ElidedLabel, PlayerBar, SeekSlider
from vocalcite.ui.settings_dialog import SettingsDialog


@pytest.fixture(scope="module")
def qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app  # type: ignore[return-value]


def _make_track(
    root: Path,
    name: str,
    *,
    title: str = "",
    artist: str = "",
    album: str = "",
    duration_sec: float = 120.0,
    original_vocal_type: str | None = None,
    current_bucket: BucketType = BucketType.UNCLASSIFIED,
    source: TagSource = TagSource.NONE,
    vad_score: float | None = None,
    vad_max_speech_sec: float | None = None,
    vad_status: str = "idle",
) -> TrackItem:
    return TrackItem(
        file_path=(root / name).resolve(),
        file_name=name,
        ext=Path(name).suffix.lower(),
        title=title,
        artist=artist,
        album=album,
        duration_sec=duration_sec,
        original_vocal_type=original_vocal_type,
        current_bucket=current_bucket,
        source=source,
        vad_score=vad_score,
        vad_max_speech_sec=vad_max_speech_sec,
        vad_status=vad_status,
    )


def _create_silent_wav(path: Path, duration_sec: float = 0.1) -> None:
    frames = max(1, int(round(16000 * duration_sec)))
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16000)
        wf.writeframes(b"\x00\x00" * frames)


class TestMainWindowSmoke:
    def test_add_move_undo_redo_remove_and_counts(
        self, qapp: QApplication, tmp_path: Path
    ) -> None:
        ini_path = tmp_path / "settings.ini"
        window = MainWindow(settings_store=ini_path)
        try:
            t1 = _make_track(tmp_path, "a.mp3", title="Alpha", duration_sec=65.0)
            t2 = _make_track(
                tmp_path,
                "b.flac",
                title="Beta",
                duration_sec=210.0,
                original_vocal_type="vocal",
                current_bucket=BucketType.VOCAL,
                source=TagSource.EXISTING_TAG,
            )
            t3 = _make_track(
                tmp_path,
                "c.m4a",
                title="Gamma",
                duration_sec=90.0,
                current_bucket=BucketType.INSTRUMENTAL,
                source=TagSource.LANGUAGE_ZXX,
            )

            added = window.add_tracks([t1, t2, t3, t1])
            assert added == 3
            assert window.unclassified_pane.model.rowCount() == 1
            assert window.vocal_pane.model.rowCount() == 1
            assert window.instrumental_pane.model.rowCount() == 1
            # t3 has original_vocal_type=None and target="instrumental" -> dirty
            assert len(window.dirty_tracks()) == 1
            assert "保存已修改 (1)" in window.act_save.text()
            assert window.act_save.isEnabled()

            # Move t1 -> VOCAL via undoable command
            window.move_tracks([t1], BucketType.VOCAL, TagSource.MANUAL)
            assert window.unclassified_pane.model.rowCount() == 0
            assert window.vocal_pane.model.rowCount() == 2
            assert t1.current_bucket == BucketType.VOCAL
            assert t1.is_dirty is True
            assert len(window.dirty_tracks()) == 2
            assert "保存已修改 (2)" in window.act_save.text()

            # Undo restores t1 -> UNCLASSIFIED
            window.undo_stack.undo()
            assert window.unclassified_pane.model.rowCount() == 1
            assert window.vocal_pane.model.rowCount() == 1
            assert t1.current_bucket == BucketType.UNCLASSIFIED
            assert t1.is_dirty is False
            assert len(window.dirty_tracks()) == 1

            # Redo moves t1 -> VOCAL again
            window.undo_stack.redo()
            assert window.unclassified_pane.model.rowCount() == 0
            assert window.vocal_pane.model.rowCount() == 2
            assert len(window.dirty_tracks()) == 2

            # Remove t1 from workspace and undo
            window.remove_tracks([t1])
            assert len(window.all_tracks()) == 2
            assert window.vocal_pane.model.rowCount() == 1
            window.undo_stack.undo()
            assert len(window.all_tracks()) == 3
            assert window.vocal_pane.model.rowCount() == 2
        finally:
            window.deleteLater()

    def test_apply_vad_thresholds_undoable(
        self, qapp: QApplication, tmp_path: Path
    ) -> None:
        ini_path = tmp_path / "settings.ini"
        window = MainWindow(settings_store=ini_path)
        try:
            t_high = _make_track(
                tmp_path,
                "vocal.mp3",
                vad_score=0.72,
                vad_max_speech_sec=4.5,
                vad_status="done",
            )
            t_low = _make_track(
                tmp_path,
                "inst.mp3",
                vad_score=0.02,
                vad_max_speech_sec=0.0,
                vad_status="done",
            )
            t_gray = _make_track(
                tmp_path,
                "gray.mp3",
                vad_score=0.14,
                vad_max_speech_sec=0.8,
                vad_status="done",
            )

            window.add_tracks([t_high, t_low, t_gray])
            assert window.act_auto_classify.isEnabled()

            moved_count = window.apply_thresholds()
            assert moved_count == 2
            assert t_high.current_bucket == BucketType.VOCAL
            assert t_high.source == TagSource.VAD_AUTO
            assert t_low.current_bucket == BucketType.INSTRUMENTAL
            assert t_low.source == TagSource.VAD_AUTO
            assert t_gray.current_bucket == BucketType.UNCLASSIFIED
            assert window.unclassified_pane.model.rowCount() == 1
            assert window.vocal_pane.model.rowCount() == 1
            assert window.instrumental_pane.model.rowCount() == 1

            window.undo_stack.undo()
            assert window.unclassified_pane.model.rowCount() == 3
            assert window.vocal_pane.model.rowCount() == 0
            assert window.instrumental_pane.model.rowCount() == 0
            assert t_high.source == TagSource.NONE
        finally:
            window.deleteLater()


class TestTableModelAndProxy:
    def test_numeric_sort_filter_and_mime(
        self, qapp: QApplication, tmp_path: Path
    ) -> None:
        ini_path = tmp_path / "settings.ini"
        window = MainWindow(settings_store=ini_path)
        try:
            pane = window.unclassified_pane
            t_short = _make_track(
                tmp_path, "short.mp3", title="Short Song", artist="Alice", duration_sec=9.0, vad_score=0.80, vad_status="done"
            )
            t_long = _make_track(
                tmp_path, "long.mp3", title="Long Track", artist="Bob", duration_sec=100.0, vad_score=0.09, vad_status="done"
            )
            t_mid = _make_track(
                tmp_path, "mid.mp3", title="Mid Tune", artist="Carol", duration_sec=59.0, vad_status="running"
            )
            window.add_tracks([t_long, t_short, t_mid])

            # Numeric sort by duration (9 < 59 < 100)
            pane.proxy.sort(COL_DURATION, Qt.SortOrder.AscendingOrder)
            ordered_names = [
                pane.proxy.index(r, 0).data(TRACK_ROLE).file_name
                for r in range(pane.proxy.rowCount())
            ]
            assert ordered_names == ["short.mp3", "mid.mp3", "long.mp3"]

            # Numeric sort by VAD score descending (0.80 > 0.09 > running)
            pane.proxy.sort(COL_VAD_SCORE, Qt.SortOrder.DescendingOrder)
            vad_names = [
                pane.proxy.index(r, 0).data(TRACK_ROLE).file_name
                for r in range(pane.proxy.rowCount())
            ]
            assert vad_names == ["short.mp3", "long.mp3", "mid.mp3"]
            assert pane.model.data(pane.model.index(0, COL_VAD_SCORE)) in ("9%", "80%", "检测中...")

            # Status symbol check
            t_short.save_error = "disk error"
            pane.model.notify_track_updated(t_short.file_path)
            row_short = pane.model.row_for_path(t_short.file_path)
            assert row_short is not None
            assert pane.model.data(pane.model.index(row_short, COL_STATUS)) == "!"

            # Search filter across artist/title
            pane.proxy.set_search_text("alice")
            assert pane.proxy.rowCount() == 1
            assert pane.proxy.index(0, 0).data(TRACK_ROLE).file_name == "short.mp3"
            pane.proxy.set_search_text("")
            assert pane.proxy.rowCount() == 3

            # MIME serialization
            mime = pane.model.mimeData([pane.model.index(0, 0)])
            assert mime.hasFormat(TRACK_PATHS_MIME)
            decoded = json.loads(bytes(mime.data(TRACK_PATHS_MIME)).decode("utf-8"))
            assert len(decoded) == 1
            assert Path(decoded[0]).is_absolute()
        finally:
            window.deleteLater()


class TestSettingsDialog:
    def test_threshold_validation_and_accept(
        self, qapp: QApplication, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        settings = AppSettings()
        dialog = SettingsDialog(settings)
        try:
            # Invalid: instrumental >= vocal
            dialog.vocal_threshold_spin.setValue(0.20)
            dialog.instrumental_threshold_spin.setValue(0.20)
            ok, msg = dialog.validate_inputs()
            assert ok is False
            assert "严格小于" in msg

            warned = {"called": False}
            monkeypatch.setattr(
                QMessageBox,
                "warning",
                lambda *args, **kwargs: warned.__setitem__("called", True),
            )
            dialog.accept()
            assert warned["called"] is True

            # Valid thresholds and start-position mode switching
            assert dialog.start_mode_combo.currentData() == "seconds"
            assert not dialog.start_pos_spin.isHidden()
            assert dialog.start_percent_spin.isHidden()

            dialog.vocal_threshold_spin.setValue(0.35)
            dialog.instrumental_threshold_spin.setValue(0.10)
            dialog.start_pos_spin.setValue(25)
            dialog.zxx_checkbox.setChecked(False)

            percent_idx = dialog.start_mode_combo.findData("percent")
            assert percent_idx >= 0
            dialog.start_mode_combo.setCurrentIndex(percent_idx)
            assert dialog.start_pos_spin.isHidden()
            assert not dialog.start_percent_spin.isHidden()
            dialog.start_percent_spin.setValue(35)

            dialog.accept()

            updated = dialog.result_settings()
            assert updated.vad_vocal_threshold == 0.35
            assert updated.vad_instrumental_threshold == 0.10
            assert updated.playback_start_mode == "percent"
            assert updated.playback_start_position_sec == 25
            assert updated.playback_start_percent == 35
            assert updated.auto_classify_zxx_as_instrumental is False
        finally:
            dialog.deleteLater()


class TestPlayerAndImport:
    def test_player_release_if_loaded_and_restore(
        self, qapp: QApplication, tmp_path: Path
    ) -> None:
        wav_path = tmp_path / "sample.wav"
        _create_silent_wav(wav_path)
        track = _make_track(tmp_path, "sample.wav", duration_sec=1.0)
        other_path = (tmp_path / "other.wav").resolve()

        player = PlayerService(initial_volume=0.6)
        try:
            assert player.release_if_loaded(wav_path) is None

            player.load_and_play(track, start_position_sec=0)
            assert player.current_path() == wav_path.resolve()
            assert player.release_if_loaded(other_path) is None

            token = player.release_if_loaded(wav_path)
            assert token is not None
            assert token["path"] == wav_path.resolve()
            assert player.current_path() is None

            player.restore_after_save(token)
            assert player.current_path() == wav_path.resolve()
            assert not player.is_playing()
        finally:
            player.stop()
            player.deleteLater()

    def test_import_worker_scans_and_deduplicates(
        self, qapp: QApplication, tmp_path: Path
    ) -> None:
        music_dir = tmp_path / "music"
        music_dir.mkdir()
        wav1 = music_dir / "track1.wav"
        wav2 = music_dir / "track2.wav"
        txt = music_dir / "notes.txt"
        _create_silent_wav(wav1)
        _create_silent_wav(wav2)
        txt.write_text("ignore me", encoding="utf-8")

        batches: list[list[TrackItem]] = []
        summaries: list[ImportSummary] = []

        worker = ImportWorker(
            paths=[music_dir, wav1],
            existing_paths={wav1.resolve()},
            auto_classify_zxx=True,
            batch_size=10,
        )
        worker.batch_ready.connect(batches.append)
        worker.import_finished.connect(summaries.append)
        worker.start()
        assert worker.wait(5000)
        qapp.processEvents()

        assert len(summaries) == 1
        summary = summaries[0]
        assert summary.added == 1
        # wav1 appears once in music_dir and once explicitly in paths -> 2 duplicates
        assert summary.skipped_duplicates == 2
        assert summary.skipped_unsupported == 1
        assert summary.read_errors == 0
        assert sum(len(b) for b in batches) == 1
        assert batches[0][0].file_path == wav2.resolve()


class TestSeekSliderAndHandleRelease:
    def test_seek_slider_click_and_drag_to_seek(
        self, qapp: QApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        wav_path = tmp_path / "seek_test.wav"
        _create_silent_wav(wav_path, duration_sec=10.0)
        track = _make_track(tmp_path, "seek_test.wav", duration_sec=10.0)

        player = PlayerService(initial_volume=0.8)
        bar = PlayerBar(player)
        try:
            bar.resize(800, 40)
            bar.show()
            qapp.processEvents()

            player.load_and_play(track, start_position_sec=0)
            player.toggle_play_pause()
            qapp.processEvents()

            seek_calls: list[int] = []
            monkeypatch.setattr(player, "seek_ms", lambda ms: seek_calls.append(ms))

            slider: SeekSlider = bar._seek_slider
            assert slider.maximum() == 10_000
            slider.setValue(0)

            slider_requests: list[int] = []
            slider.seek_requested.connect(slider_requests.append)

            # Click at ~50% width: should jump directly near 5_000 ms (not pageStep=10)
            mid_point = QPoint(slider.width() // 2, slider.height() // 2)
            QTest.mouseClick(slider, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, mid_point)
            qapp.processEvents()

            assert len(slider_requests) >= 1
            assert 4_000 <= slider_requests[0] <= 6_000
            assert 4_000 <= slider.value() <= 6_000
            assert len(seek_calls) >= 1
            assert seek_calls[0] == slider_requests[0]

            # Drag to ~80% width and release
            seek_calls.clear()
            slider_requests.clear()
            start_pt = QPoint(slider.width() // 4, slider.height() // 2)
            drag_pt = QPoint((slider.width() * 4) // 5, slider.height() // 2)
            QTest.mousePress(slider, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, start_pt)
            QTest.mouseMove(slider, drag_pt)
            QTest.mouseRelease(slider, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, drag_pt)
            qapp.processEvents()

            assert 7_000 <= slider.value() <= 9_000
            assert 7_000 <= slider_requests[-1] <= 9_000
            assert seek_calls[-1] == slider_requests[-1]
        finally:
            player.unload()
            bar.deleteLater()
            player.deleteLater()

    def test_seek_slider_vad_markers_and_paint(
        self, qapp: QApplication, tmp_path: Path
    ) -> None:
        wav_path = tmp_path / "vad_markers.wav"
        _create_silent_wav(wav_path)
        track = _make_track(tmp_path, "vad_markers.wav", duration_sec=120.0)
        track.vad_speech_segments = [(10.0, 25.0), (60.0, 80.0)]
        track.vad_sampled_windows = [(0.0, 30.0), (50.0, 90.0)]

        ini_path = tmp_path / "settings.ini"
        window = MainWindow(settings_store=ini_path)
        try:
            window.resize(900, 600)
            window.show()
            window.add_tracks([track])
            window.play_track(track)
            qapp.processEvents()

            slider = window.player_bar._seek_slider
            assert slider.speech_segments == [(10.0, 25.0), (60.0, 80.0)]
            assert slider.sampled_windows == [(0.0, 30.0), (50.0, 90.0)]
            assert "VAD" in slider.toolTip()

            pixmap = slider.grab()
            assert not pixmap.isNull()
            assert pixmap.width() > 0 and pixmap.height() > 0

            # Updating via _on_vad_result_ready refreshes markers immediately
            new_result = VadResult(
                vad_score=0.5,
                vad_max_speech_sec=12.0,
                speech_segments=[(30.0, 42.0)],
                sampled_windows=[(20.0, 50.0)],
            )
            window._on_vad_result_ready(track.file_path, new_result)
            qapp.processEvents()

            assert slider.speech_segments == [(30.0, 42.0)]
            assert slider.sampled_windows == [(20.0, 50.0)]
        finally:
            window.player.unload()
            window.close()
            window.deleteLater()


def _create_ffmpeg_wav(path: Path, duration_sec: float = 5.0) -> None:
    ffmpeg_exe = shutil.which("ffmpeg")
    assert ffmpeg_exe, "ffmpeg must be available on PATH for real QMediaPlayer test"
    subprocess.run(
        [
            ffmpeg_exe,
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency=440:duration={duration_sec}",
            "-ar",
            "44100",
            "-ac",
            "1",
            "-c:a",
            "pcm_s16le",
            str(path),
        ],
        check=True,
        capture_output=True,
    )


class TestStartPositionAndElidedLabel:
    def test_real_qmediaplayer_start_position_seconds_and_percent(
        self, qapp: QApplication, tmp_path: Path
    ) -> None:
        wav_path = tmp_path / "five_sec.wav"
        _create_ffmpeg_wav(wav_path, duration_sec=5.0)
        track = _make_track(tmp_path, "five_sec.wav", duration_sec=5.0)

        assert compute_start_position_ms(5000, "seconds", 2, 0) == 2000
        assert compute_start_position_ms(5000, "percent", 0, 40) == 2000
        assert compute_start_position_ms(5000, "seconds", 10, 0) == 0

        player = PlayerService(initial_volume=0.0)
        try:
            # 1) Seconds mode: start at 2s on a 5s wav
            player.load_and_play(track, start_position_sec=2, start_mode="seconds")
            deadline = time.monotonic() + 2.5
            while time.monotonic() < deadline:
                qapp.processEvents()
                if player.is_playing() and player.position_ms() >= 1500:
                    break
                time.sleep(0.02)
            assert player.is_playing()
            assert player.position_ms() >= 1500

            # 2) Percent mode: start at 40% (~2000ms) on a 5s wav
            player.load_and_play(track, start_mode="percent", start_percent=40)
            deadline = time.monotonic() + 2.5
            while time.monotonic() < deadline:
                qapp.processEvents()
                if player.is_playing() and player.position_ms() >= 1500:
                    break
                time.sleep(0.02)
            assert player.is_playing()
            assert player.position_ms() >= 1500
        finally:
            player.unload()
            player.deleteLater()

    def test_elided_label_never_overflows_player_bar(
        self, qapp: QApplication, tmp_path: Path
    ) -> None:
        long_title = "Very Long Track Title " * 8
        long_artist = "Extremely Long Artist Name " * 6
        track = _make_track(
            tmp_path,
            "long_name.mp3",
            title=long_title.strip(),
            artist=long_artist.strip(),
            duration_sec=180.0,
        )

        player = PlayerService(initial_volume=0.8)
        bar = PlayerBar(player)
        try:
            bar.resize(1200, 44)
            bar.show()
            qapp.processEvents()

            bar._on_track_changed(track)
            qapp.processEvents()

            label: ElidedLabel = bar._track_label
            assert isinstance(label, ElidedLabel)
            assert label.full_text() == f"{track.display_title} — {track.artist}"
            assert 140 <= label.sizeHint().width() <= 280
            assert 140 <= label.width() <= 280
            elided = label.elided_text()
            assert elided.endswith("…") or elided.endswith("...")
            assert len(elided) < len(label.full_text())

            # Shrink PlayerBar and ensure track label stays clamped and does not push seek slider
            bar.resize(700, 44)
            qapp.processEvents()
            assert 140 <= label.width() <= 280
            assert bar._seek_slider.width() > 0
            assert label.geometry().right() < bar._seek_slider.geometry().left()
            assert bar._volume_slider.geometry().right() <= bar.rect().right()
        finally:
            player.unload()
            bar.deleteLater()
            player.deleteLater()

    def test_remove_playing_track_releases_windows_file_handle(
        self, qapp: QApplication, tmp_path: Path
    ) -> None:
        wav_path = tmp_path / "locked_check.wav"
        _create_silent_wav(wav_path)
        track = _make_track(tmp_path, "locked_check.wav", duration_sec=1.0)

        ini_path = tmp_path / "settings.ini"
        window = MainWindow(settings_store=ini_path)
        try:
            window.add_tracks([track])
            window.play_track(track)
            qapp.processEvents()
            assert window.player.current_path() == wav_path.resolve()

            window.remove_tracks([track])
            qapp.processEvents()

            assert window.player.current_path() is None
            assert window.player.current_track() is None

            renamed = tmp_path / "renamed_after_remove.wav"
            wav_path.rename(renamed)
            assert renamed.exists()
            renamed.unlink()
            assert not renamed.exists()
        finally:
            window.player.unload()
            window.close()
            window.deleteLater()


def _create_ffmpeg_wav(path: Path, duration_sec: float = 5.0) -> None:
    ffmpeg_exe = shutil.which("ffmpeg")
    assert ffmpeg_exe, "ffmpeg must be available on PATH for real QMediaPlayer test"
    subprocess.run(
        [
            ffmpeg_exe,
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency=440:duration={duration_sec}",
            "-ar",
            "44100",
            "-ac",
            "1",
            "-c:a",
            "pcm_s16le",
            str(path),
        ],
        check=True,
        capture_output=True,
    )


class TestStartPositionAndElidedLabel:
    def test_real_qmediaplayer_start_position_seconds_and_percent(
        self, qapp: QApplication, tmp_path: Path
    ) -> None:
        wav_path = tmp_path / "five_sec.wav"
        _create_ffmpeg_wav(wav_path, duration_sec=5.0)
        track = _make_track(tmp_path, "five_sec.wav", duration_sec=5.0)

        assert compute_start_position_ms(5000, "seconds", 2, 0) == 2000
        assert compute_start_position_ms(5000, "percent", 0, 40) == 2000
        assert compute_start_position_ms(5000, "seconds", 10, 0) == 0

        player = PlayerService(initial_volume=0.0)
        try:
            # 1) Seconds mode: start at 2s on a 5s wav
            player.load_and_play(track, start_position_sec=2, start_mode="seconds")
            deadline = time.monotonic() + 2.5
            while time.monotonic() < deadline:
                qapp.processEvents()
                if player.is_playing() and player.position_ms() >= 1500:
                    break
                time.sleep(0.02)
            assert player.is_playing()
            assert player.position_ms() >= 1500

            # 2) Percent mode: start at 40% (~2000ms) on a 5s wav
            player.load_and_play(track, start_mode="percent", start_percent=40)
            deadline = time.monotonic() + 2.5
            while time.monotonic() < deadline:
                qapp.processEvents()
                if player.is_playing() and player.position_ms() >= 1500:
                    break
                time.sleep(0.02)
            assert player.is_playing()
            assert player.position_ms() >= 1500
        finally:
            player.unload()
            player.deleteLater()

    def test_elided_label_never_overflows_player_bar(
        self, qapp: QApplication, tmp_path: Path
    ) -> None:
        long_title = "Very Long Track Title " * 8
        long_artist = "Extremely Long Artist Name " * 6
        track = _make_track(
            tmp_path,
            "long_name.mp3",
            title=long_title.strip(),
            artist=long_artist.strip(),
            duration_sec=180.0,
        )

        player = PlayerService(initial_volume=0.8)
        bar = PlayerBar(player)
        try:
            bar.resize(1200, 44)
            bar.show()
            qapp.processEvents()

            bar._on_track_changed(track)
            qapp.processEvents()

            label: ElidedLabel = bar._track_label
            assert isinstance(label, ElidedLabel)
            assert label.full_text() == f"{track.display_title} — {track.artist}"
            assert 140 <= label.sizeHint().width() <= 280
            assert 140 <= label.width() <= 280
            elided = label.elided_text()
            assert elided.endswith("…") or elided.endswith("...")
            assert len(elided) < len(label.full_text())

            # Shrink PlayerBar and ensure track label stays clamped and does not push seek slider
            bar.resize(700, 44)
            qapp.processEvents()
            assert 140 <= label.width() <= 280
            assert bar._seek_slider.width() > 0
            assert label.geometry().right() < bar._seek_slider.geometry().left()
            assert bar._volume_slider.geometry().right() <= bar.rect().right()
        finally:
            player.unload()
            bar.deleteLater()
            player.deleteLater()
