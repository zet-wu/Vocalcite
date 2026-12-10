from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable, Optional

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from mutagen.flac import FLAC
from mutagen.id3 import Encoding, TALB, TIT2, TLAN, TPE1, TXXX
from mutagen.mp3 import MP3
from mutagen.mp4 import AtomDataType, MP4, MP4FreeForm
from mutagen.oggopus import OggOpus
from mutagen.oggvorbis import OggVorbis
from mutagen.wave import WAVE
from PySide6.QtCore import QEventLoop, QItemSelectionModel, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from vocalcite.models.settings import AppSettings
from vocalcite.models.table_model import COL_DURATION, COL_VAD_SCORE, TRACK_ROLE
from vocalcite.models.track import BucketType, TagSource, TrackItem
from vocalcite.services.import_worker import ImportSummary
from vocalcite.services.player import PlayerService, compute_start_position_ms
from vocalcite.services.tag_io import read_track_metadata
from vocalcite.ui.bucket_pane import BucketPane
from vocalcite.ui.main_window import MainWindow

_CODEC_BY_EXT = {
    ".m4a": "aac",
    ".flac": "flac",
    ".mp3": "libmp3lame",
    ".ogg": "libvorbis",
    ".opus": "libopus",
    ".wav": "pcm_s16le",
}


@pytest.fixture(scope="module")
def qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app  # type: ignore[return-value]


def _require_ffmpeg() -> str:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("ffmpeg executable not found on PATH")
    return ffmpeg


def _pump_until(condition: Callable[[], bool], timeout_sec: float = 20.0) -> None:
    app = QApplication.instance()
    assert app is not None
    deadline = time.monotonic() + timeout_sec
    while not condition():
        if time.monotonic() >= deadline:
            raise TimeoutError("Timed out waiting for Qt condition")
        app.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 50)
        time.sleep(0.01)


def _generate_audio_file(
    dest: Path,
    *,
    duration_sec: float = 0.5,
    freq_hz: Optional[float] = 440.0,
) -> Path:
    ffmpeg = _require_ffmpeg()
    ext = dest.suffix.lower()
    codec = _CODEC_BY_EXT[ext]
    source_expr = (
        f"sine=frequency={freq_hz}:duration={duration_sec}"
        if freq_hz is not None
        else f"anullsrc=r=16000:cl=mono:d={duration_sec}"
    )
    cmd = [
        ffmpeg,
        "-y",
        "-v",
        "error",
        "-f",
        "lavfi",
        "-i",
        source_expr,
        "-c:a",
        codec,
        str(dest),
    ]
    creationflags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    subprocess.run(cmd, check=True, creationflags=creationflags)
    return dest


def _generate_tts_wav(out_path: Path, text: str) -> bool:
    if sys.platform != "win32":
        return False
    ps_script = (
        "Add-Type -AssemblyName System.Speech; "
        "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
        f"$s.SetOutputToWaveFile('{str(out_path)}'); "
        f"$s.Speak('{text}'); "
        "$s.Dispose()"
    )
    try:
        subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps_script],
            check=True,
            creationflags=subprocess.CREATE_NO_WINDOW,
            timeout=20,
        )
        return out_path.is_file() and out_path.stat().st_size > 0
    except Exception:
        return False


def _seed_tags(
    path: Path,
    *,
    title: str = "Test Title",
    artist: str = "Test Artist",
    album: str = "Test Album",
    language: str = "jpn",
    vocal_type: Optional[str] = None,
) -> None:
    ext = path.suffix.lower()
    if ext == ".m4a":
        audio = MP4(path)
        if audio.tags is None:
            audio.add_tags()
        audio.tags["©nam"] = [title]
        audio.tags["©ART"] = [artist]
        audio.tags["©alb"] = [album]
        audio.tags["----:com.apple.iTunes:LANGUAGE"] = [
            MP4FreeForm(language.encode("utf-8"), dataformat=AtomDataType.UTF8)
        ]
        if vocal_type is not None:
            audio.tags["----:com.apple.iTunes:VOCAL_TYPE"] = [
                MP4FreeForm(vocal_type.encode("utf-8"), dataformat=AtomDataType.UTF8)
            ]
        audio.save()
    elif ext in {".flac", ".ogg", ".opus"}:
        cls = {".flac": FLAC, ".ogg": OggVorbis, ".opus": OggOpus}[ext]
        audio = cls(path)
        if audio.tags is None:
            audio.add_tags()
        audio.tags["TITLE"] = [title]
        audio.tags["ARTIST"] = [artist]
        audio.tags["ALBUM"] = [album]
        audio.tags["LANGUAGE"] = [language]
        if vocal_type is not None:
            audio.tags["VOCAL_TYPE"] = [vocal_type]
        audio.save()
    elif ext in {".mp3", ".wav"}:
        cls = {".mp3": MP3, ".wav": WAVE}[ext]
        audio = cls(path)
        if audio.tags is None:
            audio.add_tags()
        audio.tags.add(TIT2(encoding=Encoding.UTF8, text=[title]))
        audio.tags.add(TPE1(encoding=Encoding.UTF8, text=[artist]))
        audio.tags.add(TALB(encoding=Encoding.UTF8, text=[album]))
        audio.tags.add(TLAN(encoding=Encoding.UTF8, text=[language]))
        if vocal_type is not None:
            audio.tags.add(TXXX(encoding=Encoding.UTF8, desc="VOCAL_TYPE", text=[vocal_type]))
        audio.save()


def _import_and_wait(window: MainWindow, paths: list[Path]) -> ImportSummary:
    summaries: list[ImportSummary] = []
    conn = window.import_manager.import_finished.connect(summaries.append)
    try:
        window.import_paths(paths)
        _pump_until(lambda: len(summaries) == 1)
    finally:
        window.import_manager.import_finished.disconnect(conn)
    return summaries[0]


def _select_rows(pane: BucketPane, rows: list[int]) -> None:
    sel_model = pane.table_view.selectionModel()
    assert sel_model is not None
    sel_model.clearSelection()
    if rows:
        sel_model.setCurrentIndex(
            pane.proxy.index(rows[0], 0),
            QItemSelectionModel.SelectionFlag.NoUpdate,
        )
    for row in rows:
        idx = pane.proxy.index(row, 0)
        assert idx.isValid()
        sel_model.select(
            idx,
            QItemSelectionModel.SelectionFlag.Select
            | QItemSelectionModel.SelectionFlag.Rows,
        )


def _make_track(
    root: Path,
    name: str,
    *,
    duration_sec: float = 100.0,
    vad_score: Optional[float] = None,
    vad_status: str = "idle",
    bucket: BucketType = BucketType.UNCLASSIFIED,
    source: TagSource = TagSource.NONE,
    original_vocal_type: Optional[str] = None,
) -> TrackItem:
    return TrackItem(
        file_path=(root / name).resolve(),
        file_name=name,
        ext=Path(name).suffix.lower(),
        title=Path(name).stem,
        duration_sec=duration_sec,
        original_vocal_type=original_vocal_type,
        current_bucket=bucket,
        source=source,
        vad_score=vad_score,
        vad_status=vad_status,
    )


class TestAcceptanceChecklist:
    """End-to-end acceptance tests covering all 6 items in Section 9."""

    def test_1_import_all_six_formats_bucketing_and_deduplication(
        self, qapp: QApplication, tmp_path: Path
    ) -> None:
        music_dir = tmp_path / "library"
        music_dir.mkdir()

        f_m4a = _generate_audio_file(music_dir / "01_vocal.m4a")
        _seed_tags(f_m4a, title="M4A Vocal", language="jpn", vocal_type="vocal")

        f_flac = _generate_audio_file(music_dir / "02_inst.flac")
        _seed_tags(f_flac, title="FLAC Inst", language="jpn", vocal_type="instrumental")

        f_mp3 = _generate_audio_file(music_dir / "03_zxx.mp3")
        _seed_tags(f_mp3, title="MP3 ZXX", language="zxx", vocal_type=None)

        f_ogg = _generate_audio_file(music_dir / "04_unclass.ogg")
        _seed_tags(f_ogg, title="OGG Unclass", language="jpn", vocal_type=None)

        f_opus = _generate_audio_file(music_dir / "05_vocal.opus")
        _seed_tags(f_opus, title="Opus Vocal", language="eng", vocal_type="vocal")

        f_wav = _generate_audio_file(music_dir / "06_unclass.wav")
        _seed_tags(f_wav, title="WAV Unclass", language="eng", vocal_type=None)

        window = MainWindow(settings_store=tmp_path / "settings.ini")
        try:
            summary1 = _import_and_wait(window, [music_dir])
            assert summary1.added == 6
            assert summary1.read_errors == 0

            vocal_names = {t.file_name for t in window.vocal_pane.model.tracks()}
            inst_names = {t.file_name for t in window.instrumental_pane.model.tracks()}
            unclass_names = {t.file_name for t in window.unclassified_pane.model.tracks()}

            assert vocal_names == {"01_vocal.m4a", "05_vocal.opus"}
            assert inst_names == {"02_inst.flac", "03_zxx.mp3"}
            assert unclass_names == {"04_unclass.ogg", "06_unclass.wav"}

            # Re-importing the same directory deduplicates all 6 files
            summary2 = _import_and_wait(window, [music_dir])
            assert summary2.added == 0
            assert summary2.skipped_duplicates == 6
            assert len(window.all_tracks()) == 6
        finally:
            window.player.stop()
            window.deleteLater()

    def test_2_language_zxx_auto_classify_toggle(
        self, qapp: QApplication, tmp_path: Path
    ) -> None:
        zxx_file = _generate_audio_file(tmp_path / "zxx_track.flac")
        _seed_tags(zxx_file, title="Pure ZXX", language="zxx", vocal_type=None)

        ini_on = tmp_path / "zxx_on.ini"
        AppSettings(auto_classify_zxx_as_instrumental=True).save(ini_on)
        win_on = MainWindow(settings_store=ini_on)
        try:
            summary_on = _import_and_wait(win_on, [zxx_file])
            assert summary_on.added == 1
            assert win_on.instrumental_pane.model.rowCount() == 1
            assert win_on.unclassified_pane.model.rowCount() == 0
            track_on = win_on.instrumental_pane.model.tracks()[0]
            assert track_on.source == TagSource.LANGUAGE_ZXX
            assert track_on.is_dirty is True
        finally:
            win_on.player.stop()
            win_on.deleteLater()

        ini_off = tmp_path / "zxx_off.ini"
        AppSettings(auto_classify_zxx_as_instrumental=False).save(ini_off)
        win_off = MainWindow(settings_store=ini_off)
        try:
            summary_off = _import_and_wait(win_off, [zxx_file])
            assert summary_off.added == 1
            assert win_off.unclassified_pane.model.rowCount() == 1
            assert win_off.instrumental_pane.model.rowCount() == 0
            track_off = win_off.unclassified_pane.model.tracks()[0]
            assert track_off.source == TagSource.NONE
            assert track_off.is_dirty is False
        finally:
            win_off.player.stop()
            win_off.deleteLater()

    def test_3_all_panes_sort_multiselect_drop_shortcuts_and_undo(
        self, qapp: QApplication, tmp_path: Path
    ) -> None:
        window = MainWindow(settings_store=tmp_path / "settings.ini")
        window.show()
        qapp.processEvents()
        try:
            # Seed 3 tracks in each of the 3 panes to verify sorting on ALL 3 BucketPanes
            for prefix, bucket, source, orig in [
                ("u", BucketType.UNCLASSIFIED, TagSource.NONE, None),
                ("v", BucketType.VOCAL, TagSource.EXISTING_TAG, "vocal"),
                ("i", BucketType.INSTRUMENTAL, TagSource.EXISTING_TAG, "instrumental"),
            ]:
                tracks = [
                    _make_track(
                        tmp_path,
                        f"{prefix}_long.mp3",
                        duration_sec=100.0,
                        vad_score=0.09,
                        vad_status="done",
                        bucket=bucket,
                        source=source,
                        original_vocal_type=orig,
                    ),
                    _make_track(
                        tmp_path,
                        f"{prefix}_short.mp3",
                        duration_sec=9.0,
                        vad_score=0.80,
                        vad_status="done",
                        bucket=bucket,
                        source=source,
                        original_vocal_type=orig,
                    ),
                    _make_track(
                        tmp_path,
                        f"{prefix}_mid.mp3",
                        duration_sec=59.0,
                        vad_score=0.30,
                        vad_status="done",
                        bucket=bucket,
                        source=source,
                        original_vocal_type=orig,
                    ),
                ]
                window.add_tracks(tracks)

            for prefix, pane in [
                ("u", window.unclassified_pane),
                ("v", window.vocal_pane),
                ("i", window.instrumental_pane),
            ]:
                pane.proxy.sort(COL_DURATION, Qt.SortOrder.AscendingOrder)
                dur_order = [
                    pane.proxy.index(r, 0).data(TRACK_ROLE).file_name
                    for r in range(pane.proxy.rowCount())
                ]
                assert dur_order == [
                    f"{prefix}_short.mp3",
                    f"{prefix}_mid.mp3",
                    f"{prefix}_long.mp3",
                ]

                pane.proxy.sort(COL_VAD_SCORE, Qt.SortOrder.AscendingOrder)
                vad_order = [
                    pane.proxy.index(r, 0).data(TRACK_ROLE).file_name
                    for r in range(pane.proxy.rowCount())
                ]
                assert vad_order == [
                    f"{prefix}_long.mp3",
                    f"{prefix}_mid.mp3",
                    f"{prefix}_short.mp3",
                ]

            # Multi-select 2 rows in unclassified_pane and press 'V'
            _select_rows(window.unclassified_pane, [0, 1])
            assert len(window.unclassified_pane.selected_tracks()) == 2
            QTest.keyClick(window.unclassified_pane.table_view, Qt.Key.Key_V)
            qapp.processEvents()
            assert window.unclassified_pane.model.rowCount() == 1
            assert window.vocal_pane.model.rowCount() == 5

            # Undo restores back to 3 in unclassified and 3 in vocal
            window.undo_stack.undo()
            qapp.processEvents()
            assert window.unclassified_pane.model.rowCount() == 3
            assert window.vocal_pane.model.rowCount() == 3

            # Select 2 rows in vocal_pane and press 'I'
            _select_rows(window.vocal_pane, [0, 1])
            QTest.keyClick(window.vocal_pane.table_view, Qt.Key.Key_I)
            qapp.processEvents()
            assert window.vocal_pane.model.rowCount() == 1
            assert window.instrumental_pane.model.rowCount() == 5

            window.undo_stack.undo()
            qapp.processEvents()
            assert window.vocal_pane.model.rowCount() == 3
            assert window.instrumental_pane.model.rowCount() == 3

            # Select 2 rows in instrumental_pane and press 'U'
            _select_rows(window.instrumental_pane, [0, 1])
            QTest.keyClick(window.instrumental_pane.table_view, Qt.Key.Key_U)
            qapp.processEvents()
            assert window.instrumental_pane.model.rowCount() == 1
            assert window.unclassified_pane.model.rowCount() == 5

            window.undo_stack.undo()
            qapp.processEvents()
            assert window.instrumental_pane.model.rowCount() == 3
            assert window.unclassified_pane.model.rowCount() == 3

            # Cross-bucket drop of 2 tracks from unclassified -> instrumental
            drop_paths = [
                t.file_path for t in window.unclassified_pane.model.tracks()[:2]
            ]
            window._on_tracks_dropped_paths(drop_paths, BucketType.INSTRUMENTAL)
            qapp.processEvents()
            assert window.unclassified_pane.model.rowCount() == 1
            assert window.instrumental_pane.model.rowCount() == 5
            for t in window.instrumental_pane.model.tracks():
                if t.file_path in drop_paths:
                    assert t.source == TagSource.MANUAL

            window.undo_stack.undo()
            qapp.processEvents()
            assert window.unclassified_pane.model.rowCount() == 3
            assert window.instrumental_pane.model.rowCount() == 3
        finally:
            window.player.stop()
            window.close()
            window.deleteLater()

    def test_4_real_vad_scan_ui_toggle_thresholds_and_undo(
        self, qapp: QApplication, tmp_path: Path
    ) -> None:
        silence_wav = _generate_audio_file(
            tmp_path / "silence.wav", duration_sec=2.0, freq_hz=None
        )
        speech_wav = tmp_path / "speech.wav"
        if not _generate_tts_wav(
            speech_wav,
            "Hello world, this is a vocal detection test for Vocalcite audio triage.",
        ):
            pytest.skip("Windows SpeechSynthesizer unavailable in this environment")

        window = MainWindow(settings_store=tmp_path / "settings.ini")
        try:
            summary = _import_and_wait(window, [silence_wav, speech_wav])
            assert summary.added == 2
            assert window.unclassified_pane.model.rowCount() == 2
            assert window.act_vad_scan.text() == "检测未定曲目 (VAD)"

            assert window.vad_manager is not None
            scan_done: list[bool] = []
            window.vad_manager.scan_finished.connect(scan_done.append)

            targets = window.unclassified_pane.model.tracks()
            window._start_vad_for_tracks(targets)
            assert window.act_vad_scan.text() == "停止检测"

            _pump_until(lambda: len(scan_done) == 1, timeout_sec=30.0)
            assert scan_done == [False]
            assert window.act_vad_scan.text() == "检测未定曲目 (VAD)"

            # Tracks remain in UNCLASSIFIED until user triggers threshold classification
            assert window.unclassified_pane.model.rowCount() == 2
            assert window.vocal_pane.model.rowCount() == 0
            assert window.instrumental_pane.model.rowCount() == 0

            by_name = {t.file_name: t for t in window.unclassified_pane.model.tracks()}
            assert by_name["silence.wav"].vad_status == "done"
            assert by_name["speech.wav"].vad_status == "done"
            assert by_name["silence.wav"].vad_score is not None
            assert by_name["speech.wav"].vad_score is not None
            assert by_name["silence.wav"].vad_score <= window.settings.vad_instrumental_threshold
            assert by_name["speech.wav"].vad_score >= window.settings.vad_vocal_threshold

            moved = window.apply_thresholds()
            assert moved == 2
            assert window.unclassified_pane.model.rowCount() == 0
            assert window.vocal_pane.model.rowCount() == 1
            assert window.instrumental_pane.model.rowCount() == 1
            assert window.vocal_pane.model.tracks()[0].file_name == "speech.wav"
            assert window.vocal_pane.model.tracks()[0].is_dirty is True
            assert window.instrumental_pane.model.tracks()[0].file_name == "silence.wav"
            assert window.instrumental_pane.model.tracks()[0].is_dirty is True

            window.undo_stack.undo()
            assert window.unclassified_pane.model.rowCount() == 2
            assert window.vocal_pane.model.rowCount() == 0
            assert window.instrumental_pane.model.rowCount() == 0
            assert all(t.is_dirty is False for t in window.all_tracks())
        finally:
            if window.vad_manager is not None and window.vad_manager.is_running():
                window.vad_manager.cancel()
                window.vad_manager.wait_for_done(5000)
            window.player.stop()
            window.deleteLater()

    def test_5_player_start_position_and_windows_save_while_playing(
        self, qapp: QApplication, tmp_path: Path
    ) -> None:
        # Part A: PlayerService default start position & fallback when >= duration
        assert AppSettings().playback_start_position_sec == 0
        assert AppSettings().playback_start_mode == "seconds"
        assert AppSettings().playback_start_percent == 0
        assert compute_start_position_ms(2000, "seconds", 1, 0) == 1000
        assert compute_start_position_ms(2000, "seconds", 10, 0) == 0

        mp3_path = _generate_audio_file(tmp_path / "preview.mp3", duration_sec=2.0)
        _seed_tags(mp3_path, title="Preview Track", language="jpn")
        wav_path = _generate_audio_file(tmp_path / "preview.wav", duration_sec=2.0)
        _seed_tags(wav_path, title="Preview WAV", language="jpn")

        player = PlayerService()
        try:
            t_mp3 = read_track_metadata(mp3_path)
            player.load_and_play(t_mp3, start_position_sec=0)
            assert player._pending_seek_ms is None

            seek_calls: list[int] = []
            orig_set_pos = player._player.setPosition
            player._player.setPosition = lambda pos: (  # type: ignore[method-assign]
                seek_calls.append(int(pos)),
                orig_set_pos(pos),
            )[-1]

            player.load_and_play(t_mp3, start_position_sec=1)
            assert player._pending_seek_ms == 1000
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline and not seek_calls:
                qapp.processEvents()
                time.sleep(0.02)
            assert seek_calls and seek_calls[0] == 1000

            seek_calls.clear()
            player.load_and_play(t_mp3, start_position_sec=10)
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline and player._pending_seek_spec is not None:
                qapp.processEvents()
                time.sleep(0.02)
            assert player._pending_seek_spec is None
            assert seek_calls == []
            assert player.position_ms() < 500
        finally:
            player.unload()
            player.deleteLater()

        # Part B: Save currently playing track in MainWindow without Windows file-lock failure
        ini_path = tmp_path / "settings.ini"
        AppSettings(playback_start_position_sec=1).save(ini_path)
        window = MainWindow(settings_store=ini_path)
        try:
            summary = _import_and_wait(window, [wav_path])
            assert summary.added == 1
            track = window.unclassified_pane.model.tracks()[0]

            window.play_track(track)
            deadline = time.monotonic() + 0.25
            while time.monotonic() < deadline:
                qapp.processEvents()
                time.sleep(0.02)

            assert window.player.current_path() == wav_path.resolve()
            window.move_tracks([track], BucketType.VOCAL, TagSource.MANUAL)
            assert track.is_dirty is True

            succeeded, failures = window.save_tracks()
            assert succeeded == 1
            assert failures == []
            assert track.is_dirty is False
            assert track.original_vocal_type == "vocal"
            assert read_track_metadata(wav_path).original_vocal_type == "vocal"
        finally:
            window.player.stop()
            window.deleteLater()

    def test_6_save_writes_deletes_clears_dirty_and_updates_mtime(
        self, qapp: QApplication, tmp_path: Path
    ) -> None:
        add_path = _generate_audio_file(tmp_path / "add_tag.flac")
        _seed_tags(add_path, title="Add Tag", language="jpn", vocal_type=None)

        del_path = _generate_audio_file(tmp_path / "del_tag.m4a")
        _seed_tags(del_path, title="Delete Tag", language="jpn", vocal_type="vocal")

        old_mtime = time.time() - 3600.0
        os.utime(add_path, (old_mtime, old_mtime))
        os.utime(del_path, (old_mtime, old_mtime))

        window = MainWindow(settings_store=tmp_path / "settings.ini")
        try:
            summary = _import_and_wait(window, [add_path, del_path])
            assert summary.added == 2
            assert window.unclassified_pane.model.rowCount() == 1
            assert window.vocal_pane.model.rowCount() == 1

            t_add = window.unclassified_pane.model.tracks()[0]
            t_del = window.vocal_pane.model.tracks()[0]

            window.move_tracks([t_add], BucketType.VOCAL, TagSource.MANUAL)
            window.move_tracks([t_del], BucketType.UNCLASSIFIED, TagSource.MANUAL)
            assert t_add.is_dirty is True
            assert t_del.is_dirty is True
            assert "保存已修改 (2)" in window.act_save.text()

            succeeded, failures = window.save_tracks()
            assert succeeded == 2
            assert failures == []

            assert t_add.is_dirty is False
            assert t_add.original_vocal_type == "vocal"
            assert t_del.is_dirty is False
            assert t_del.original_vocal_type is None
            assert window.dirty_tracks() == []
            assert "保存已修改 (0)" in window.act_save.text()
            assert not window.act_save.isEnabled()

            reloaded_add = read_track_metadata(add_path)
            reloaded_del = read_track_metadata(del_path)
            assert reloaded_add.original_vocal_type == "vocal"
            assert reloaded_del.original_vocal_type is None

            assert add_path.stat().st_mtime > old_mtime + 100.0
            assert del_path.stat().st_mtime > old_mtime + 100.0
        finally:
            window.player.stop()
            window.deleteLater()
