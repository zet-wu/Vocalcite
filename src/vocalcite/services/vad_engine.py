from __future__ import annotations

import math
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional, Sequence

import numpy as np
import onnxruntime as ort

SAMPLE_RATE = 16000
FRAME_SAMPLES = 512
CONTEXT_SAMPLES = 64
FRAME_DURATION_SEC = FRAME_SAMPLES / SAMPLE_RATE
DEFAULT_FRAME_THRESHOLD = 0.5
DEFAULT_MAX_GAP_SEC = 0.25


@dataclass(frozen=True)
class VadResult:
    vad_score: float
    vad_max_speech_sec: float
    speech_segments: list[tuple[float, float]] = field(default_factory=list)
    sampled_windows: list[tuple[float, float]] = field(default_factory=list)


def default_model_path() -> Path:
    """Resolve ``assets/models/silero_vad.onnx`` from frozen bundle, project root, or fallbacks."""
    relative_subpath = Path("assets") / "models" / "silero_vad.onnx"
    candidates: list[Path] = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass) / relative_subpath)
    if getattr(sys, "frozen", False):
        candidates.append(Path(sys.executable).resolve().parent / relative_subpath)
    candidates.extend(
        [
            Path(__file__).resolve().parents[3] / relative_subpath,
            Path(__file__).resolve().parents[1] / relative_subpath,
            Path.cwd() / relative_subpath,
        ]
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return candidates[0]


def _find_speech_frame_spans(
    probabilities: Sequence[float] | np.ndarray,
    threshold: float = DEFAULT_FRAME_THRESHOLD,
    max_gap_sec: float = DEFAULT_MAX_GAP_SEC,
    frame_duration_sec: float = FRAME_DURATION_SEC,
) -> tuple[int, int, list[tuple[int, int]]]:
    total_frames = len(probabilities)
    if total_frames == 0:
        return 0, 0, []

    speech_flags = [float(p) >= threshold for p in probabilities]
    speech_count = sum(1 for is_speech in speech_flags if is_speech)
    max_gap_frames = max(0, int(math.floor((max_gap_sec + 1e-9) / frame_duration_sec)))

    spans: list[tuple[int, int]] = []
    in_segment = False
    seg_start_idx = 0
    last_speech_idx = 0
    pending_gap = 0

    for idx, is_speech in enumerate(speech_flags):
        if is_speech:
            if not in_segment:
                in_segment = True
                seg_start_idx = idx
            last_speech_idx = idx
            pending_gap = 0
        elif in_segment:
            pending_gap += 1
            if pending_gap > max_gap_frames:
                spans.append((seg_start_idx, last_speech_idx + 1))
                in_segment = False
                pending_gap = 0

    if in_segment:
        spans.append((seg_start_idx, last_speech_idx + 1))

    return total_frames, speech_count, spans


def extract_speech_segments(
    probabilities: Sequence[float] | np.ndarray,
    offset_sec: float = 0.0,
    threshold: float = DEFAULT_FRAME_THRESHOLD,
    frame_duration_sec: float = FRAME_DURATION_SEC,
    max_gap_sec: float = DEFAULT_MAX_GAP_SEC,
) -> list[tuple[float, float]]:
    """
    Convert frame probabilities into merged ``(start_sec, end_sec)`` intervals,
    bridging non-speech gaps of at most ``max_gap_sec`` seconds and shifting by ``offset_sec``.
    """
    _total, _speech_count, spans = _find_speech_frame_spans(
        probabilities,
        threshold=threshold,
        max_gap_sec=max_gap_sec,
        frame_duration_sec=frame_duration_sec,
    )
    return [
        (
            round(offset_sec + start_idx * frame_duration_sec, 3),
            round(offset_sec + end_idx * frame_duration_sec, 3),
        )
        for start_idx, end_idx in spans
    ]


def aggregate_frame_probabilities(
    probabilities: Sequence[float] | np.ndarray,
    threshold: float = DEFAULT_FRAME_THRESHOLD,
    max_gap_sec: float = DEFAULT_MAX_GAP_SEC,
    frame_duration_sec: float = FRAME_DURATION_SEC,
) -> VadResult:
    """
    Aggregate per-frame speech probabilities into ``VadResult``.

    - ``vad_score``: fraction of frames with ``p_i >= threshold`` (rounded to 4 decimals).
    - ``vad_max_speech_sec``: longest continuous span of frames with ``p_i >= threshold``,
      bridging non-speech gaps of at most ``max_gap_sec`` seconds.
    """
    total_frames, speech_count, spans = _find_speech_frame_spans(
        probabilities,
        threshold=threshold,
        max_gap_sec=max_gap_sec,
        frame_duration_sec=frame_duration_sec,
    )
    if total_frames == 0:
        return VadResult(vad_score=0.0, vad_max_speech_sec=0.0)

    vad_score = round(speech_count / total_frames, 4)
    best_frames = max((end_idx - start_idx for start_idx, end_idx in spans), default=0)
    vad_max_speech_sec = round(best_frames * frame_duration_sec, 3)
    speech_segments = [
        (
            round(start_idx * frame_duration_sec, 3),
            round(end_idx * frame_duration_sec, 3),
        )
        for start_idx, end_idx in spans
    ]
    return VadResult(
        vad_score=vad_score,
        vad_max_speech_sec=vad_max_speech_sec,
        speech_segments=speech_segments,
    )


class SileroVadEngine:
    """Pure ``onnxruntime`` + ``numpy`` inference wrapper for Silero VAD v5."""

    def __init__(
        self,
        model_path: Optional[Path] = None,
        threshold: float = DEFAULT_FRAME_THRESHOLD,
        max_gap_sec: float = DEFAULT_MAX_GAP_SEC,
    ) -> None:
        resolved = Path(model_path) if model_path is not None else default_model_path()
        if not resolved.is_file():
            raise FileNotFoundError(f"Silero VAD ONNX model not found at: {resolved}")

        self.model_path = resolved
        self.threshold = threshold
        self.max_gap_sec = max_gap_sec

        session_options = ort.SessionOptions()
        session_options.intra_op_num_threads = 1
        session_options.inter_op_num_threads = 1

        self._session = ort.InferenceSession(
            str(resolved),
            sess_options=session_options,
            providers=["CPUExecutionProvider"],
        )
        self._sr = np.array(SAMPLE_RATE, dtype=np.int64)

    def predict_frame_probabilities(
        self,
        audio: np.ndarray,
        sample_rate: int = SAMPLE_RATE,
    ) -> np.ndarray:
        """
        Run Silero VAD v5 frame-by-frame on mono ``float32`` samples.

        Always uses fresh LSTM ``state`` and ``context`` buffers so non-contiguous
        segments do not leak state across calls. Returns a 1D ``float32`` array of
        speech probabilities (one per 512-sample frame).
        """
        if sample_rate <= 0:
            raise ValueError(f"sample_rate must be positive, got {sample_rate}")

        samples = np.asarray(audio, dtype=np.float32).reshape(-1)
        num_frames = samples.size // FRAME_SAMPLES
        if num_frames == 0:
            return np.empty(0, dtype=np.float32)

        sr = self._sr if sample_rate == SAMPLE_RATE else np.array(sample_rate, dtype=np.int64)
        state = np.zeros((2, 1, 128), dtype=np.float32)
        context = np.zeros((1, CONTEXT_SAMPLES), dtype=np.float32)
        probs = np.empty(num_frames, dtype=np.float32)

        for frame_idx in range(num_frames):
            start = frame_idx * FRAME_SAMPLES
            chunk = samples[start : start + FRAME_SAMPLES].reshape(1, FRAME_SAMPLES)
            model_input = np.concatenate((context, chunk), axis=1)
            output, state = self._session.run(
                None,
                {"input": model_input, "state": state, "sr": sr},
            )
            context = chunk[:, -CONTEXT_SAMPLES:]
            probs[frame_idx] = float(output[0, 0])

        return probs

    def analyze_segments(
        self,
        segments: list[tuple[float, np.ndarray]],
        sample_rate: int = SAMPLE_RATE,
    ) -> VadResult:
        """
        Run Silero VAD independently on timestamped ``(start_sec, pcm)`` segments
        and aggregate overall score, max continuous speech, real-track speech intervals,
        and sampled windows.
        """
        if sample_rate <= 0:
            raise ValueError(f"sample_rate must be positive, got {sample_rate}")

        frame_duration_sec = FRAME_SAMPLES / float(sample_rate)
        total_frames = 0
        speech_frames = 0
        max_speech_sec = 0.0
        speech_segments: list[tuple[float, float]] = []
        sampled_windows: list[tuple[float, float]] = []

        for start_sec, pcm in segments:
            samples = np.asarray(pcm, dtype=np.float32).reshape(-1)
            if samples.size == 0:
                continue
            probs = self.predict_frame_probabilities(samples, sample_rate=sample_rate)
            if probs.size == 0:
                continue

            offset = float(start_sec)
            sampled_windows.append(
                (round(offset, 3), round(offset + (samples.size / float(sample_rate)), 3))
            )

            total_frames += int(probs.size)
            speech_frames += int(np.sum(probs >= self.threshold))

            seg_result = aggregate_frame_probabilities(
                probs,
                threshold=self.threshold,
                max_gap_sec=self.max_gap_sec,
                frame_duration_sec=frame_duration_sec,
            )
            if seg_result.vad_max_speech_sec > max_speech_sec:
                max_speech_sec = seg_result.vad_max_speech_sec

            speech_segments.extend(
                extract_speech_segments(
                    probs,
                    offset_sec=offset,
                    threshold=self.threshold,
                    frame_duration_sec=frame_duration_sec,
                    max_gap_sec=self.max_gap_sec,
                )
            )

        if total_frames == 0:
            return VadResult(vad_score=0.0, vad_max_speech_sec=0.0)

        vad_score = round(speech_frames / total_frames, 4)
        return VadResult(
            vad_score=vad_score,
            vad_max_speech_sec=max_speech_sec,
            speech_segments=speech_segments,
            sampled_windows=sampled_windows,
        )

    def analyze(self, samples: np.ndarray, sample_rate: int = SAMPLE_RATE) -> VadResult:
        """Compute ``VadResult`` for a 1D mono ``float32`` waveform."""
        return self.analyze_segments([(0.0, samples)], sample_rate=sample_rate)
