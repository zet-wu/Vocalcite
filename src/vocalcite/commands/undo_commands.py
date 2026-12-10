from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Optional, Sequence

from PySide6.QtGui import QUndoCommand

from vocalcite.models.track import BucketType, TagSource, TrackItem


@dataclass(frozen=True)
class TrackMoveEntry:
    """Single track transition captured for undo/redo."""

    track: TrackItem
    old_bucket: BucketType
    old_source: TagSource
    old_save_error: Optional[str]
    new_bucket: BucketType
    new_source: TagSource


class MoveTracksCommand(QUndoCommand):
    """Undoable command moving one or more tracks between buckets."""

    def __init__(
        self,
        entries: Sequence[TrackMoveEntry],
        on_buckets_changed: Callable[[set[BucketType]], None],
        description: str = "",
    ) -> None:
        super().__init__(description or f"移动 {len(entries)} 首曲目")
        self._entries = list(entries)
        self._on_buckets_changed = on_buckets_changed

    @classmethod
    def to_bucket(
        cls,
        tracks: Sequence[TrackItem],
        target_bucket: BucketType,
        target_source: TagSource,
        on_buckets_changed: Callable[[set[BucketType]], None],
        description: str = "",
    ) -> MoveTracksCommand:
        entries = [
            TrackMoveEntry(
                track=track,
                old_bucket=track.current_bucket,
                old_source=track.source,
                old_save_error=track.save_error,
                new_bucket=target_bucket,
                new_source=target_source,
            )
            for track in tracks
            if track.current_bucket != target_bucket or track.source != target_source
        ]
        if not description:
            bucket_labels = {
                BucketType.UNCLASSIFIED: "未定",
                BucketType.VOCAL: "Vocal",
                BucketType.INSTRUMENTAL: "非 Vocal",
            }
            description = f"移至 {bucket_labels[target_bucket]} ({len(entries)})"
        return cls(entries, on_buckets_changed, description=description)

    @property
    def has_changes(self) -> bool:
        return bool(self._entries)

    def redo(self) -> None:
        affected: set[BucketType] = set()
        for entry in self._entries:
            affected.add(entry.old_bucket)
            affected.add(entry.new_bucket)
            entry.track.current_bucket = entry.new_bucket
            entry.track.source = entry.new_source
            entry.track.save_error = None
        if affected:
            self._on_buckets_changed(affected)

    def undo(self) -> None:
        affected: set[BucketType] = set()
        for entry in self._entries:
            affected.add(entry.old_bucket)
            affected.add(entry.new_bucket)
            entry.track.current_bucket = entry.old_bucket
            entry.track.source = entry.old_source
            entry.track.save_error = entry.old_save_error
        if affected:
            self._on_buckets_changed(affected)


class RemoveTracksCommand(QUndoCommand):
    """Undoable command removing tracks from the workspace (never from disk)."""

    def __init__(
        self,
        tracks: Sequence[TrackItem],
        remove_callback: Callable[[Sequence[TrackItem]], None],
        restore_callback: Callable[[Sequence[TrackItem]], None],
        description: str = "",
    ) -> None:
        super().__init__(description or f"从列表移除 {len(tracks)} 首曲目")
        self._tracks = list(tracks)
        self._remove_callback = remove_callback
        self._restore_callback = restore_callback

    @property
    def has_changes(self) -> bool:
        return bool(self._tracks)

    def redo(self) -> None:
        if self._tracks:
            self._remove_callback(self._tracks)

    def undo(self) -> None:
        if self._tracks:
            self._restore_callback(self._tracks)


class ClearTracksCommand(RemoveTracksCommand):
    """Undoable command clearing all tracks from the workspace."""

    def __init__(
        self,
        tracks: Sequence[TrackItem],
        remove_callback: Callable[[Sequence[TrackItem]], None],
        restore_callback: Callable[[Sequence[TrackItem]], None],
    ) -> None:
        super().__init__(
            tracks=tracks,
            remove_callback=remove_callback,
            restore_callback=restore_callback,
            description=f"清空列表 ({len(tracks)})",
        )
