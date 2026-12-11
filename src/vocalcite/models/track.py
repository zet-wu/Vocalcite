from __future__ import annotations

from dataclasses import dataclass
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
