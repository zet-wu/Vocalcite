from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtCore import QByteArray

from vocalcite.models.settings import AppSettings
from vocalcite.models.track import (
    BucketType,
    TagSource,
    TrackItem,
    apply_vad_thresholds,
    classify_initial_bucket,
    normalize_vocal_type,
)


def _make_track(
    name: str = "song.mp3",
    *,
    original_vocal_type: str | None = None,
    current_bucket: BucketType = BucketType.UNCLASSIFIED,
    source: TagSource = TagSource.NONE,
    vad_score: float | None = None,
    vad_status: str = "idle",
) -> TrackItem:
    return TrackItem(
        file_path=Path(f"E:/Music/{name}"),
        file_name=name,
        ext=Path(name).suffix.lower(),
        original_vocal_type=original_vocal_type,
        current_bucket=current_bucket,
        source=source,
        vad_score=vad_score,
        vad_status=vad_status,
    )


class TestNormalizeVocalType:
    def test_valid_values(self) -> None:
        assert normalize_vocal_type("vocal") == "vocal"
        assert normalize_vocal_type("  VOCAL ") == "vocal"
        assert normalize_vocal_type("Instrumental") == "instrumental"
        assert normalize_vocal_type("\tinstrumental\n") == "instrumental"

    def test_invalid_values(self) -> None:
        assert normalize_vocal_type(None) is None
        assert normalize_vocal_type("") is None
        assert normalize_vocal_type("   ") is None
        assert normalize_vocal_type("unknown") is None
        assert normalize_vocal_type("speech") is None


class TestInitialBucketing:
    def test_rule_1_existing_vocal_takes_precedence_over_zxx(self) -> None:
        bucket, source = classify_initial_bucket("vocal", ["zxx"], auto_classify_zxx=True)
        assert bucket == BucketType.VOCAL
        assert source == TagSource.EXISTING_TAG

        track = _make_track(
            original_vocal_type="vocal",
            current_bucket=bucket,
            source=source,
        )
        assert track.target_vocal_type == "vocal"
        assert track.is_dirty is False

    def test_rule_2_existing_instrumental(self) -> None:
        bucket, source = classify_initial_bucket("instrumental", ["jpn"], auto_classify_zxx=False)
        assert bucket == BucketType.INSTRUMENTAL
        assert source == TagSource.EXISTING_TAG

        track = _make_track(
            original_vocal_type="instrumental",
            current_bucket=bucket,
            source=source,
        )
        assert track.target_vocal_type == "instrumental"
        assert track.is_dirty is False

    def test_rule_3_zxx_enabled(self) -> None:
        bucket, source = classify_initial_bucket(None, ["jpn", " ZXX "], auto_classify_zxx=True)
        assert bucket == BucketType.INSTRUMENTAL
        assert source == TagSource.LANGUAGE_ZXX

        track = _make_track(
            original_vocal_type=None,
            current_bucket=bucket,
            source=source,
        )
        assert track.target_vocal_type == "instrumental"
        assert track.is_dirty is True

    def test_rule_3_zxx_disabled(self) -> None:
        bucket, source = classify_initial_bucket(None, ["zxx"], auto_classify_zxx=False)
        assert bucket == BucketType.UNCLASSIFIED
        assert source == TagSource.NONE

        track = _make_track(
            original_vocal_type=None,
            current_bucket=bucket,
            source=source,
        )
        assert track.target_vocal_type is None
        assert track.is_dirty is False

    def test_rule_4_unclassified_fallback(self) -> None:
        bucket, source = classify_initial_bucket(None, ["eng", "jpn"], auto_classify_zxx=True)
        assert bucket == BucketType.UNCLASSIFIED
        assert source == TagSource.NONE

    def test_invalid_vocal_type_falls_through_to_zxx(self) -> None:
        bucket, source = classify_initial_bucket("invalid_val", ["zxx"], auto_classify_zxx=True)
        assert bucket == BucketType.INSTRUMENTAL
        assert source == TagSource.LANGUAGE_ZXX


class TestDirtyTransitions:
    def test_untagged_moved_to_vocal_then_back_to_unclassified_becomes_clean(self) -> None:
        track = _make_track(original_vocal_type=None)
        assert track.is_dirty is False

        track.current_bucket = BucketType.VOCAL
        track.source = TagSource.MANUAL
        assert track.target_vocal_type == "vocal"
        assert track.is_dirty is True

        track.current_bucket = BucketType.UNCLASSIFIED
        track.source = TagSource.MANUAL
        assert track.target_vocal_type is None
        assert track.is_dirty is False

    def test_existing_vocal_moved_to_unclassified_is_dirty(self) -> None:
        track = _make_track(
            original_vocal_type="vocal",
            current_bucket=BucketType.VOCAL,
            source=TagSource.EXISTING_TAG,
        )
        assert track.is_dirty is False

        track.current_bucket = BucketType.UNCLASSIFIED
        track.source = TagSource.MANUAL
        assert track.target_vocal_type is None
        assert track.is_dirty is True

        track.current_bucket = BucketType.INSTRUMENTAL
        assert track.target_vocal_type == "instrumental"
        assert track.is_dirty is True

        track.current_bucket = BucketType.VOCAL
        assert track.is_dirty is False


class TestApplyVadThresholds:
    def test_threshold_classification_and_skips(self) -> None:
        t_vocal_boundary = _make_track("v1.mp3", vad_score=0.25, vad_status="done")
        t_vocal_high = _make_track("v2.mp3", vad_score=0.80, vad_status="done")
        t_inst_boundary = _make_track("i1.mp3", vad_score=0.05, vad_status="done")
        t_inst_zero = _make_track("i2.mp3", vad_score=0.00, vad_status="done")
        t_gray = _make_track("g1.mp3", vad_score=0.15, vad_status="done")
        t_running = _make_track("r1.mp3", vad_score=0.90, vad_status="running")
        t_error = _make_track("e1.mp3", vad_score=0.00, vad_status="error")
        t_none = _make_track("n1.mp3", vad_score=None, vad_status="done")
        t_already_vocal = _make_track(
            "av.mp3",
            original_vocal_type="vocal",
            current_bucket=BucketType.VOCAL,
            source=TagSource.EXISTING_TAG,
            vad_score=0.01,
            vad_status="done",
        )

        moved = apply_vad_thresholds(
            [
                t_vocal_boundary,
                t_vocal_high,
                t_inst_boundary,
                t_inst_zero,
                t_gray,
                t_running,
                t_error,
                t_none,
                t_already_vocal,
            ],
            vocal_threshold=0.25,
            instrumental_threshold=0.05,
        )

        assert moved[BucketType.VOCAL] == [t_vocal_boundary, t_vocal_high]
        assert moved[BucketType.INSTRUMENTAL] == [t_inst_boundary, t_inst_zero]

        for t in (t_vocal_boundary, t_vocal_high):
            assert t.current_bucket == BucketType.VOCAL
            assert t.source == TagSource.VAD_AUTO
            assert t.is_dirty is True

        for t in (t_inst_boundary, t_inst_zero):
            assert t.current_bucket == BucketType.INSTRUMENTAL
            assert t.source == TagSource.VAD_AUTO
            assert t.is_dirty is True

        assert t_gray.current_bucket == BucketType.UNCLASSIFIED
        assert t_gray.source == TagSource.NONE
        assert t_gray.is_dirty is False

        assert t_running.current_bucket == BucketType.UNCLASSIFIED
        assert t_error.current_bucket == BucketType.UNCLASSIFIED
        assert t_none.current_bucket == BucketType.UNCLASSIFIED
        assert t_already_vocal.current_bucket == BucketType.VOCAL
        assert t_already_vocal.source == TagSource.EXISTING_TAG

    def test_invalid_thresholds_raise(self) -> None:
        with pytest.raises(ValueError):
            apply_vad_thresholds([], vocal_threshold=0.20, instrumental_threshold=0.20)
        with pytest.raises(ValueError):
            apply_vad_thresholds([], vocal_threshold=0.10, instrumental_threshold=0.25)


class TestAppSettings:
    def test_defaults_and_validation(self) -> None:
        settings = AppSettings()
        assert settings.ffmpeg_path == ""
        assert settings.auto_classify_zxx_as_instrumental is True
        assert settings.vad_vocal_threshold == 0.25
        assert settings.vad_instrumental_threshold == 0.05
        assert settings.vad_workers >= 1
        assert settings.playback_start_mode == "seconds"
        assert settings.playback_start_position_sec == 0
        assert settings.playback_start_percent == 0
        assert settings.playback_volume == 0.8

        with pytest.raises(ValueError):
            AppSettings(vad_vocal_threshold=0.2, vad_instrumental_threshold=0.2)
        with pytest.raises(ValueError):
            AppSettings(vad_vocal_threshold=0.2, vad_instrumental_threshold=0.3)
        with pytest.raises(ValueError):
            AppSettings(vad_vocal_threshold=0.99)
        with pytest.raises(ValueError):
            AppSettings(vad_instrumental_threshold=0.60)
        with pytest.raises(ValueError):
            AppSettings(vad_workers=0)
        with pytest.raises(ValueError):
            AppSettings(playback_start_mode="minutes")
        with pytest.raises(ValueError):
            AppSettings(playback_start_percent=-1)
        with pytest.raises(ValueError):
            AppSettings(playback_start_percent=96)

    def test_save_and_load_roundtrip(self, tmp_path: Path) -> None:
        ini_path = tmp_path / "settings.ini"
        original = AppSettings(
            ffmpeg_path="C:/ffmpeg/bin/ffmpeg.exe",
            auto_classify_zxx_as_instrumental=False,
            vad_vocal_threshold=0.40,
            vad_instrumental_threshold=0.10,
            vad_workers=2,
            playback_start_mode="percent",
            playback_start_position_sec=30,
            playback_start_percent=45,
            playback_volume=0.55,
        )
        original.save(ini_path)
        loaded = AppSettings.load(ini_path)
        assert loaded == original

    def test_load_legacy_ini_without_start_mode_fields(self, tmp_path: Path) -> None:
        ini_path = tmp_path / "legacy.ini"
        ini_path.write_text(
            "[app]\nplayback_start_position_sec=15\nplayback_volume=0.7\n",
            encoding="utf-8",
        )
        loaded = AppSettings.load(ini_path)
        assert loaded.playback_start_mode == "seconds"
        assert loaded.playback_start_position_sec == 15
        assert loaded.playback_start_percent == 0
        assert loaded.playback_volume == 0.7

    def test_ui_state_roundtrip(self, tmp_path: Path) -> None:
        ini_path = tmp_path / "settings.ini"
        AppSettings.save_ui_state(
            geometry=QByteArray(b"geom"),
            main_splitter_state=QByteArray(b"main_split"),
            bottom_splitter_state=QByteArray(b"bot_split"),
            settings_store=ini_path,
        )
        state = AppSettings.load_ui_state(ini_path)
        assert state["window_geometry"] == QByteArray(b"geom")
        assert state["main_splitter_state"] == QByteArray(b"main_split")
        assert state["bottom_splitter_state"] == QByteArray(b"bot_split")
