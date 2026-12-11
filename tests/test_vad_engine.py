from __future__ import annotations

import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import numpy as np
import pytest
from PySide6.QtCore import QCoreApplication, QEventLoop, QTimer

from vocalcite.models.track import TrackItem
from vocalcite.services.audio_decoder import (
    VadCancelledError,
    compute_sample_segments,
    decode_audio_for_vad,
    decode_audio_segments_for_vad,
    is_ffmpeg_available,
    resolve_ffmpeg,
)
from vocalcite.services.vad_engine import (
    FRAME_DURATION_SEC,
    SAMPLE_RATE,
    SileroVadEngine,
    VadResult,
    aggregate_frame_probabilities,
    default_model_path,
    extract_speech_segments,
)
from vocalcite.services.vad_worker import VadScanManager


def _get_or_create_qapp() -> QCoreApplication:
    app = QCoreApplication.instance()
    if app is None:
        app = QCoreApplication([])
    return app


def _require_ffmpeg() -> str:
    available, resolved = is_ffmpeg_available()
    if not available:
        pytest.skip(f"ffmpeg is required for decoder tests: {resolved}")
    return resolved


def _generate_sine_wav(ffmpeg_exe: str, out_path: Path, duration_sec: float, freq_hz: float = 440.0) -> None:
    cmd = [
        ffmpeg_exe,
        "-y",
        "-v",
        "error",
        "-f",
        "lavfi",
        "-i",
        f"sine=frequency={freq_hz}:duration={duration_sec}",
        "-ar",
        "44100",
        "-ac",
        "2",
        str(out_path),
    ]
    creationflags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    subprocess.run(cmd, check=True, creationflags=creationflags)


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


def _pump_until(condition, timeout_sec: float = 15.0) -> None:
    app = _get_or_create_qapp()
    deadline = time.monotonic() + timeout_sec
    while not condition():
        if time.monotonic() >= deadline:
            raise TimeoutError("Timed out waiting for Qt condition")
        app.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 50)
        time.sleep(0.01)


class TestComputeSampleSegments:
    @pytest.mark.parametrize("duration_sec", [-5.0, 0.0, 1.0, 20.0, 35.0])
    def test_short_or_unknown_duration_returns_none(self, duration_sec: float) -> None:
        assert compute_sample_segments(duration_sec) is None

    def test_long_duration_returns_three_10s_segments(self) -> None:
        segments = compute_sample_segments(100.0)
        assert segments == [(20.0, 10.0), (45.0, 10.0), (70.0, 10.0)]

    def test_just_above_threshold_returns_three_segments(self) -> None:
        segments = compute_sample_segments(36.0)
        assert segments is not None
        assert len(segments) == 3
        assert segments[0] == (pytest.approx(7.2), 10.0)
        assert segments[1] == (pytest.approx(16.2), 10.0)
        assert segments[2] == (pytest.approx(25.2), 10.0)


class TestResolveFfmpeg:
    def test_empty_path_uses_system_path(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(shutil, "which", lambda name: "C:/bin/ffmpeg.exe" if name == "ffmpeg" else None)
        assert resolve_ffmpeg("") == "C:/bin/ffmpeg.exe"
        ok, detail = is_ffmpeg_available("")
        assert ok is True
        assert detail == "C:/bin/ffmpeg.exe"

    def test_missing_on_path_returns_false(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(shutil, "which", lambda name: None)
        assert resolve_ffmpeg("") is None
        ok, detail = is_ffmpeg_available("")
        assert ok is False
        assert "PATH" in detail

    def test_valid_explicit_file_is_resolved(self, tmp_path: Path) -> None:
        fake_exe = tmp_path / "ffmpeg.exe"
        fake_exe.write_bytes(b"binary")
        fake_exe.chmod(0o755)

        resolved = resolve_ffmpeg(str(fake_exe))
        assert resolved == str(fake_exe.resolve())
        ok, detail = is_ffmpeg_available(str(fake_exe))
        assert ok is True
        assert detail == str(fake_exe.resolve())

    def test_invalid_explicit_path_does_not_fallback(self, tmp_path: Path) -> None:
        missing = tmp_path / "does_not_exist_ffmpeg.exe"
        assert resolve_ffmpeg(str(missing)) is None
        ok, detail = is_ffmpeg_available(str(missing))
        assert ok is False
        assert str(missing) in detail

    def test_frozen_bundled_ffmpeg_is_preferred_over_path(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        exe_name = "ffmpeg.exe" if sys.platform == "win32" else "ffmpeg"
        dist_dir = tmp_path / "dist"
        dist_dir.mkdir()
        fake_app = dist_dir / "Vocalcite.exe"
        fake_app.write_bytes(b"app")
        bundled_ffmpeg = dist_dir / "bin" / exe_name
        bundled_ffmpeg.parent.mkdir()
        bundled_ffmpeg.write_bytes(b"ffmpeg")
        bundled_ffmpeg.chmod(0o755)

        monkeypatch.setattr(sys, "frozen", True, raising=False)
        monkeypatch.setattr(sys, "executable", str(fake_app))
        monkeypatch.setattr(shutil, "which", lambda _name: "C:/system/ffmpeg.exe")

        assert resolve_ffmpeg("") == str(bundled_ffmpeg.resolve())

    def test_meipass_bundled_ffmpeg_fallback(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        exe_name = "ffmpeg.exe" if sys.platform == "win32" else "ffmpeg"
        meipass_dir = tmp_path / "_meipass"
        meipass_dir.mkdir()
        bundled_ffmpeg = meipass_dir / exe_name
        bundled_ffmpeg.write_bytes(b"ffmpeg")
        bundled_ffmpeg.chmod(0o755)

        monkeypatch.setattr(sys, "frozen", False, raising=False)
        monkeypatch.setattr(sys, "_MEIPASS", str(meipass_dir), raising=False)
        monkeypatch.setattr(shutil, "which", lambda _name: "C:/system/ffmpeg.exe")

        assert resolve_ffmpeg("") == str(bundled_ffmpeg.resolve())


class TestAggregateFrameProbabilities:
    def test_empty_returns_zeros(self) -> None:
        assert aggregate_frame_probabilities([]) == VadResult(0.0, 0.0)

    def test_bridges_gaps_up_to_0_25_sec(self) -> None:
        # 7 frames * 0.032s = 0.224s <= 0.25s -> should bridge (3 + 7 + 4 = 14 frames)
        probs = [0.1, 0.1] + [0.9] * 3 + [0.2] * 7 + [0.9] * 4 + [0.1, 0.1]
        result = aggregate_frame_probabilities(probs)
        assert result.vad_score == round(7 / len(probs), 4)
        assert result.vad_max_speech_sec == pytest.approx(round(14 * FRAME_DURATION_SEC, 3))

    def test_does_not_bridge_gaps_over_0_25_sec(self) -> None:
        # 8 frames * 0.032s = 0.256s > 0.25s -> should NOT bridge (max segment is 4 frames)
        probs = [0.9] * 3 + [0.2] * 8 + [0.9] * 4
        result = aggregate_frame_probabilities(probs)
        assert result.vad_score == round(7 / len(probs), 4)
        assert result.vad_max_speech_sec == pytest.approx(round(4 * FRAME_DURATION_SEC, 3))


class TestExtractSpeechSegments:
    def test_empty_returns_empty_list(self) -> None:
        assert extract_speech_segments([]) == []

    def test_bridges_small_gap_and_applies_offset(self) -> None:
        # Frames: 0..1 non-speech, 2..4 speech, 5..11 gap (7*0.032=0.224s <= 0.25s),
        # 12..15 speech, 16..23 gap (8*0.032=0.256s > 0.25s), 24..25 speech
        probs = [0.1] * 2 + [0.9] * 3 + [0.2] * 7 + [0.9] * 4 + [0.2] * 8 + [0.9] * 2
        segments = extract_speech_segments(probs, offset_sec=20.0)
        assert segments == [
            (
                round(20.0 + 2 * FRAME_DURATION_SEC, 3),
                round(20.0 + 16 * FRAME_DURATION_SEC, 3),
            ),
            (
                round(20.0 + 24 * FRAME_DURATION_SEC, 3),
                round(20.0 + 26 * FRAME_DURATION_SEC, 3),
            ),
        ]


class TestSileroVadEngine:
    def test_default_model_exists(self) -> None:
        assert default_model_path().is_file()

    def test_default_model_path_prefers_frozen_locations(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        meipass_model = tmp_path / "meipass" / "assets" / "models" / "silero_vad.onnx"
        meipass_model.parent.mkdir(parents=True)
        meipass_model.write_bytes(b"onnx")

        monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path / "meipass"), raising=False)
        assert default_model_path() == meipass_model

    def test_analyze_segments_maps_offsets_and_sampled_windows(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        engine = SileroVadEngine()

        # Simulate three 10-frame (0.32s) windows at 20%, 45%, 70% of a 100s track:
        # Window 1 @ 20.0s: 5 speech frames at end (frames 5..9)
        # Window 2 @ 45.0s: 10 speech frames (all speech)
        # Window 3 @ 70.0s: 0 speech frames (all silence)
        chunk_1 = np.full(SAMPLE_RATE // 10 * 3 + 320, 0.1, dtype=np.float32)  # 5120 = 10 frames
        chunk_2 = np.full(512 * 10, 0.2, dtype=np.float32)
        chunk_3 = np.full(512 * 10, 0.3, dtype=np.float32)

        def fake_predict(audio: np.ndarray, sample_rate: int = SAMPLE_RATE) -> np.ndarray:
            val = float(audio[0])
            if val == pytest.approx(0.1):
                return np.array([0.1] * 5 + [0.9] * 5, dtype=np.float32)
            if val == pytest.approx(0.2):
                return np.array([0.9] * 10, dtype=np.float32)
            return np.array([0.05] * 10, dtype=np.float32)

        monkeypatch.setattr(engine, "predict_frame_probabilities", fake_predict)

        result = engine.analyze_segments(
            [
                (20.0, chunk_1),
                (45.0, chunk_2),
                (70.0, chunk_3),
                (90.0, np.empty(0, dtype=np.float32)),
            ]
        )

        # 15 speech frames out of 30 total frames
        assert result.vad_score == pytest.approx(0.5)
        # Longest continuous speech is 10 frames in window 2 (not merged across windows)
        assert result.vad_max_speech_sec == pytest.approx(round(10 * FRAME_DURATION_SEC, 3))
        assert result.sampled_windows == [
            (20.0, 20.32),
            (45.0, 45.32),
            (70.0, 70.32),
        ]
        assert result.speech_segments == [
            (round(20.0 + 5 * FRAME_DURATION_SEC, 3), 20.32),
            (45.0, 45.32),
        ]

    def test_empty_and_very_short_audio(self) -> None:
        engine = SileroVadEngine()
        assert engine.analyze(np.empty(0, dtype=np.float32)) == VadResult(0.0, 0.0)
        assert engine.analyze(np.zeros(200, dtype=np.float32)) == VadResult(0.0, 0.0)

    def test_pure_silence_returns_zero(self) -> None:
        engine = SileroVadEngine()
        silence = np.zeros(SAMPLE_RATE * 2, dtype=np.float32)
        result = engine.analyze(silence)
        assert result.vad_score == 0.0
        assert result.vad_max_speech_sec == 0.0

    def test_pure_sine_tone_is_non_vocal(self) -> None:
        engine = SileroVadEngine()
        t = np.arange(SAMPLE_RATE * 2, dtype=np.float32) / SAMPLE_RATE
        sine = (0.25 * np.sin(2.0 * np.pi * 440.0 * t)).astype(np.float32)
        result = engine.analyze(sine)
        assert result.vad_score <= 0.05

    def test_real_speech_tts_scores_high(self, tmp_path: Path) -> None:
        ffmpeg_exe = _require_ffmpeg()
        wav_path = tmp_path / "speech.wav"
        if not _generate_tts_wav(
            wav_path,
            "Hello world, this is a vocal detection test for Vocalcite audio triage.",
        ):
            pytest.skip("Windows SpeechSynthesizer unavailable in this environment")

        samples = decode_audio_for_vad(wav_path, duration_sec=5.0, ffmpeg_exe=ffmpeg_exe)
        engine = SileroVadEngine()
        result = engine.analyze(samples)
        assert result.vad_score >= 0.30
        assert result.vad_max_speech_sec >= 0.5


class TestDecodeAudioForVad:
    def test_full_decode_short_track(self, tmp_path: Path) -> None:
        ffmpeg_exe = _require_ffmpeg()
        wav_path = tmp_path / "short.wav"
        _generate_sine_wav(ffmpeg_exe, wav_path, duration_sec=2.0)

        samples = decode_audio_for_vad(wav_path, duration_sec=2.0, ffmpeg_exe=ffmpeg_exe)
        assert samples.dtype == np.float32
        assert samples.ndim == 1
        assert abs(samples.size - 2 * SAMPLE_RATE) <= 1024

    def test_segmented_decode_long_track(self, tmp_path: Path) -> None:
        ffmpeg_exe = _require_ffmpeg()
        wav_path = tmp_path / "long.wav"
        _generate_sine_wav(ffmpeg_exe, wav_path, duration_sec=40.0)

        samples = decode_audio_for_vad(wav_path, duration_sec=40.0, ffmpeg_exe=ffmpeg_exe)
        assert samples.dtype == np.float32
        assert samples.ndim == 1
        # 3 segments x 10s = 30s at 16 kHz = 480,000 samples
        assert abs(samples.size - 30 * SAMPLE_RATE) <= 4096

    def test_decode_audio_segments_short_and_long(self, tmp_path: Path) -> None:
        ffmpeg_exe = _require_ffmpeg()

        short_wav = tmp_path / "short_seg.wav"
        _generate_sine_wav(ffmpeg_exe, short_wav, duration_sec=2.0)
        short_segments = decode_audio_segments_for_vad(
            short_wav, duration_sec=2.0, ffmpeg_exe=ffmpeg_exe
        )
        assert len(short_segments) == 1
        assert short_segments[0][0] == 0.0
        assert abs(short_segments[0][1].size - 2 * SAMPLE_RATE) <= 1024

        long_wav = tmp_path / "long_seg.wav"
        _generate_sine_wav(ffmpeg_exe, long_wav, duration_sec=40.0)
        long_segments = decode_audio_segments_for_vad(
            long_wav, duration_sec=40.0, ffmpeg_exe=ffmpeg_exe
        )
        assert [start for start, _pcm in long_segments] == [8.0, 18.0, 28.0]
        for _start, pcm in long_segments:
            assert pcm.dtype == np.float32
            assert abs(pcm.size - 10 * SAMPLE_RATE) <= 2048

    def test_corrupt_file_raises_runtime_error(self, tmp_path: Path) -> None:
        ffmpeg_exe = _require_ffmpeg()
        bad_file = tmp_path / "corrupt.mp3"
        bad_file.write_bytes(b"not an audio stream")

        with pytest.raises(RuntimeError):
            decode_audio_for_vad(bad_file, duration_sec=10.0, ffmpeg_exe=ffmpeg_exe)

    def test_cancel_event_aborts_decode(self, tmp_path: Path) -> None:
        ffmpeg_exe = _require_ffmpeg()
        wav_path = tmp_path / "cancel_target.wav"
        _generate_sine_wav(ffmpeg_exe, wav_path, duration_sec=2.0)

        preset_cancel = threading.Event()
        preset_cancel.set()
        with pytest.raises(VadCancelledError):
            decode_audio_for_vad(
                wav_path,
                duration_sec=2.0,
                ffmpeg_exe=ffmpeg_exe,
                cancel_event=preset_cancel,
            )

        # Also test mid-flight cancellation while decoding a longer file
        long_wav = tmp_path / "cancel_long.wav"
        _generate_sine_wav(ffmpeg_exe, long_wav, duration_sec=45.0)
        mid_cancel = threading.Event()
        timer = threading.Timer(0.05, mid_cancel.set)
        timer.start()
        try:
            with pytest.raises(VadCancelledError):
                decode_audio_for_vad(
                    long_wav,
                    duration_sec=45.0,
                    ffmpeg_exe=ffmpeg_exe,
                    cancel_event=mid_cancel,
                )
        finally:
            timer.cancel()


class TestVadScanManager:
    def test_multi_track_scan_signals_and_errors(self, tmp_path: Path) -> None:
        ffmpeg_exe = _require_ffmpeg()
        _get_or_create_qapp()

        sine_wav = tmp_path / "sine.wav"
        _generate_sine_wav(ffmpeg_exe, sine_wav, duration_sec=2.0)

        speech_wav = tmp_path / "speech.wav"
        has_speech = _generate_tts_wav(
            speech_wav,
            "Testing concurrent Silero VAD scanning in Vocalcite.",
        )

        corrupt_wav = tmp_path / "corrupt.wav"
        corrupt_wav.write_bytes(b"invalid wave bytes")

        tracks = [
            TrackItem(file_path=sine_wav, file_name=sine_wav.name, ext=".wav", duration_sec=2.0),
            TrackItem(file_path=corrupt_wav, file_name=corrupt_wav.name, ext=".wav", duration_sec=2.0),
        ]
        if has_speech:
            tracks.append(
                TrackItem(file_path=speech_wav, file_name=speech_wav.name, ext=".wav", duration_sec=4.0)
            )

        manager = VadScanManager()
        started: list[Path] = []
        results: dict[Path, VadResult] = {}
        finished: dict[Path, tuple[float, float]] = {}
        failed: dict[Path, str] = {}
        progress: list[tuple[int, int]] = []
        scan_done: list[bool] = []

        manager.track_started.connect(lambda p: started.append(p))
        manager.track_result_ready.connect(lambda p, r: results.__setitem__(p, r))
        manager.track_finished.connect(lambda p, s, m: finished.__setitem__(p, (s, m)))
        manager.track_failed.connect(lambda p, err: failed.__setitem__(p, err))
        manager.progress_changed.connect(lambda c, t: progress.append((c, t)))
        manager.scan_finished.connect(lambda cancelled: scan_done.append(cancelled))

        manager.start_scan(tracks, ffmpeg_exe=ffmpeg_exe, max_workers=2)
        _pump_until(lambda: len(scan_done) == 1)

        assert scan_done == [False]
        assert manager.is_running() is False
        assert sine_wav in finished
        assert sine_wav in results
        assert isinstance(results[sine_wav], VadResult)
        assert results[sine_wav].vad_score == finished[sine_wav][0]
        assert results[sine_wav].vad_max_speech_sec == finished[sine_wav][1]
        assert len(results[sine_wav].sampled_windows) == 1
        assert results[sine_wav].sampled_windows[0][0] == 0.0
        assert finished[sine_wav][0] <= 0.05
        assert corrupt_wav in failed
        assert corrupt_wav not in results
        if has_speech:
            assert speech_wav in finished
            assert speech_wav in results
            assert finished[speech_wav][0] >= 0.25
            assert len(results[speech_wav].speech_segments) >= 1
        assert progress[-1] == (len(tracks), len(tracks))
        assert set(started) == {t.file_path for t in tracks}

    def test_cancel_scan_emits_cancelled_true(self, tmp_path: Path) -> None:
        ffmpeg_exe = _require_ffmpeg()
        _get_or_create_qapp()

        tracks: list[TrackItem] = []
        for idx in range(4):
            wav = tmp_path / f"long_{idx}.wav"
            _generate_sine_wav(ffmpeg_exe, wav, duration_sec=40.0)
            tracks.append(TrackItem(file_path=wav, file_name=wav.name, ext=".wav", duration_sec=40.0))

        manager = VadScanManager()
        scan_done: list[bool] = []
        manager.scan_finished.connect(lambda cancelled: scan_done.append(cancelled))
        manager.track_started.connect(lambda _p: QTimer.singleShot(0, manager.cancel))

        manager.start_scan(tracks, ffmpeg_exe=ffmpeg_exe, max_workers=1)
        _pump_until(lambda: len(scan_done) == 1)

        assert scan_done == [True]
        assert manager.is_running() is False


class TestQtDecoderPriorityAndFallback:
    def test_qt_decoder_is_preferred_over_ffmpeg(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from vocalcite.services import audio_decoder

        wav_path = tmp_path / "sample.wav"
        wav_path.write_bytes(b"dummy")
        expected = [(0.0, np.ones(1600, dtype=np.float32))]

        monkeypatch.setattr(audio_decoder, "is_qt_decoder_available", lambda: True)
        monkeypatch.setattr(
            audio_decoder,
            "_decode_with_qt",
            lambda _path, _dur, _cancel=None: expected,
        )
        monkeypatch.setattr(
            audio_decoder,
            "_decode_with_ffmpeg",
            lambda *_args, **_kwargs: (_ for _ in ()).throw(
                AssertionError("ffmpeg fallback should not be called when Qt succeeds")
            ),
        )

        result = decode_audio_segments_for_vad(wav_path, duration_sec=2.0, ffmpeg_exe="ffmpeg")
        assert len(result) == 1
        assert result[0][0] == 0.0
        assert np.array_equal(result[0][1], expected[0][1])

    def test_falls_back_to_ffmpeg_when_qt_fails(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from vocalcite.services import audio_decoder

        wav_path = tmp_path / "fallback.wav"
        wav_path.write_bytes(b"dummy")
        expected = [(0.0, np.zeros(800, dtype=np.float32))]

        monkeypatch.setattr(audio_decoder, "is_qt_decoder_available", lambda: True)
        monkeypatch.setattr(
            audio_decoder,
            "_decode_with_qt",
            lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("qt decode error")),
        )
        monkeypatch.setattr(
            audio_decoder,
            "_decode_with_ffmpeg",
            lambda *_args, **_kwargs: expected,
        )

        result = decode_audio_segments_for_vad(wav_path, duration_sec=2.0, ffmpeg_exe="ffmpeg")
        assert result == expected

    def test_qt_cancel_does_not_fallback_to_ffmpeg(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from vocalcite.services import audio_decoder

        wav_path = tmp_path / "cancel.wav"
        wav_path.write_bytes(b"dummy")

        monkeypatch.setattr(audio_decoder, "is_qt_decoder_available", lambda: True)
        monkeypatch.setattr(
            audio_decoder,
            "_decode_with_qt",
            lambda *_args, **_kwargs: (_ for _ in ()).throw(VadCancelledError("cancelled")),
        )
        monkeypatch.setattr(
            audio_decoder,
            "_decode_with_ffmpeg",
            lambda *_args, **_kwargs: (_ for _ in ()).throw(
                AssertionError("ffmpeg fallback must not run after cancellation")
            ),
        )

        with pytest.raises(VadCancelledError):
            decode_audio_segments_for_vad(wav_path, duration_sec=2.0, ffmpeg_exe="ffmpeg")

    def test_is_audio_decoder_available_reports_qt_without_ffmpeg(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from vocalcite.services import audio_decoder

        monkeypatch.setattr(audio_decoder, "is_qt_decoder_available", lambda: True)
        monkeypatch.setattr(audio_decoder, "resolve_ffmpeg", lambda _cfg="": None)
        ok, detail = audio_decoder.is_audio_decoder_available("")
        assert ok is True
        assert "QtMultimedia" in detail
