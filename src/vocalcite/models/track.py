from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Optional


class BucketType(str, Enum):
    UNCLASSIFIED = "unclassified"    # Upper pane: Unclassified
    VOCAL = "vocal"                  # Bottom-left pane: Vocal
    INSTRUMENTAL = "instrumental"    # Bottom-right pane: Instrumental


class TagSource(str, Enum):
    EXISTING_TAG = "tag"             # Existing VOCAL_TYPE tag in file
    LANGUAGE_ZXX = "zxx"             # Auto-classified via LANGUAGE=zxx
    VAD_AUTO = "vad"                 # Moved by "Auto-classify by threshold"
    MANUAL = "manual"                # Moved manually via drag/drop or shortcut
    NONE = "none"                    # Unclassified


@dataclass
class TrackItem:
    file_path: Path                  # Normalized absolute path (unique key)
    file_name: str
    ext: str                         # Lowercase extension, e.g. ".m4a"
    title: str = ""
    artist: str = ""
    album: str = ""
    language: str = ""               # Original LANGUAGE / TLAN value (e.g. "jpn", "zxx")
    duration_sec: float = 0.0

    # Tag and bucket state
    original_vocal_type: Optional[str] = None   # "vocal" | "instrumental" | None
    current_bucket: BucketType = BucketType.UNCLASSIFIED
    source: TagSource = TagSource.NONE

    # VAD detection results (populated by scan, does not auto-move)
    vad_score: Optional[float] = None           # Speech fraction 0.0 ~ 1.0
    vad_max_speech_sec: Optional[float] = None  # Longest continuous speech segment (sec)
    vad_speech_segments: list[tuple[float, float]] = field(default_factory=list)  # real track (start_sec, end_sec) vocal intervals
    vad_sampled_windows: list[tuple[float, float]] = field(default_factory=list)  # real track (start_sec, end_sec) sampled windows
    vad_status: str = "idle"                    # "idle" | "queued" | "running" | "done" | "error"
    vad_error: Optional[str] = None

    # Save error state
    save_error: Optional[str] = None

    @property
    def target_vocal_type(self) -> Optional[str]:
        if self.current_bucket == BucketType.VOCAL:
            return "vocal"
        if self.current_bucket == BucketType.INSTRUMENTAL:
            return "instrumental"
        return None

    @property
    def is_dirty(self) -> bool:
        """Track is dirty whenever target_vocal_type differs from original_vocal_type."""
        return self.target_vocal_type != self.original_vocal_type

    @property
    def display_title(self) -> str:
        return self.title or self.file_name

    @property
    def display_artist(self) -> str:
        return self.artist or self.file_name


def normalize_vocal_type(value: Optional[str]) -> Optional[str]:
    """Normalize raw VOCAL_TYPE tag text to 'vocal', 'instrumental', or None."""
    if value is None:
        return None
    cleaned = value.strip().lower()
    if cleaned in {"vocal", "instrumental"}:
        return cleaned
    return None


def classify_initial_bucket(
    original_vocal_type: Optional[str],
    languages: list[str],
    auto_classify_zxx: bool,
) -> tuple[BucketType, TagSource]:
    """Determine initial bucket and tag source using Section 7.3 strict priority."""
    normalized_type = normalize_vocal_type(original_vocal_type)
    if normalized_type == "vocal":
        return BucketType.VOCAL, TagSource.EXISTING_TAG
    if normalized_type == "instrumental":
        return BucketType.INSTRUMENTAL, TagSource.EXISTING_TAG

    has_zxx = any(lang.strip().lower() == "zxx" for lang in languages if lang)
    if has_zxx and auto_classify_zxx:
        return BucketType.INSTRUMENTAL, TagSource.LANGUAGE_ZXX

    return BucketType.UNCLASSIFIED, TagSource.NONE


def apply_vad_thresholds(
    tracks: list[TrackItem],
    vocal_threshold: float,
    instrumental_threshold: float,
) -> dict[BucketType, list[TrackItem]]:
    """
    Move unclassified tracks with completed VAD scans into VOCAL or INSTRUMENTAL
    buckets based on dual thresholds (Section 6.3).

    Returns a mapping from target BucketType (VOCAL / INSTRUMENTAL) to moved tracks.
    """
    if instrumental_threshold >= vocal_threshold:
        raise ValueError(
            f"instrumental_threshold ({instrumental_threshold}) must be strictly less "
            f"than vocal_threshold ({vocal_threshold})"
        )

    moved: dict[BucketType, list[TrackItem]] = {
        BucketType.VOCAL: [],
        BucketType.INSTRUMENTAL: [],
    }
    for track in tracks:
        if track.current_bucket != BucketType.UNCLASSIFIED:
            continue
        if track.vad_status != "done" or track.vad_score is None:
            continue

        if track.vad_score >= vocal_threshold:
            track.current_bucket = BucketType.VOCAL
            track.source = TagSource.VAD_AUTO
            moved[BucketType.VOCAL].append(track)
        elif track.vad_score <= instrumental_threshold:
            track.current_bucket = BucketType.INSTRUMENTAL
            track.source = TagSource.VAD_AUTO
            moved[BucketType.INSTRUMENTAL].append(track)

    return moved
