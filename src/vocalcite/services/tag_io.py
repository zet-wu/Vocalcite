from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Optional

from mutagen.flac import FLAC
from mutagen.id3 import Encoding, TXXX
from mutagen.mp3 import MP3
from mutagen.mp4 import AtomDataType, MP4, MP4FreeForm
from mutagen.oggopus import OggOpus
from mutagen.oggvorbis import OggVorbis
from mutagen.wave import WAVE

from vocalcite.models.track import (
    TrackItem,
    classify_initial_bucket,
    normalize_vocal_type,
)

SUPPORTED_EXTENSIONS: frozenset[str] = frozenset(
    {".m4a", ".flac", ".mp3", ".ogg", ".opus", ".wav"}
)

_MP4_VOCAL_TYPE_KEY = "----:com.apple.iTunes:VOCAL_TYPE"
_MP4_LANGUAGE_KEY = "----:com.apple.iTunes:LANGUAGE"
_VORBIS_EXTENSIONS = {".flac", ".ogg", ".opus"}
_ID3_EXTENSIONS = {".mp3", ".wav"}
_LANG_SPLIT_RE = re.compile(r"[,;\x00/]+")


def _open_audio(file_path: Path) -> Any:
    ext = file_path.suffix.lower()
    if ext == ".m4a":
        return MP4(file_path)
    if ext == ".flac":
        return FLAC(file_path)
    if ext == ".ogg":
        return OggVorbis(file_path)
    if ext == ".opus":
        return OggOpus(file_path)
    if ext == ".mp3":
        return MP3(file_path)
    if ext == ".wav":
        return WAVE(file_path)
    raise ValueError(f"Unsupported audio format: {ext!r} ({file_path})")


def _decode_mp4_freeform(values: Any) -> list[str]:
    if not values:
        return []
    result: list[str] = []
    for item in values:
        if isinstance(item, (bytes, bytearray)):
            text = bytes(item).decode("utf-8", errors="replace").strip()
        else:
            text = str(item).strip()
        if text:
            result.append(text)
    return result


def _find_mp4_keys_ci(tags: Any, target_key: str) -> list[str]:
    lowered = target_key.lower()
    return [k for k in tags.keys() if k.lower() == lowered]


def _parse_language_tokens(raw_values: list[str]) -> list[str]:
    tokens: list[str] = []
    for raw in raw_values:
        for part in _LANG_SPLIT_RE.split(raw):
            cleaned = part.strip()
            if cleaned:
                tokens.append(cleaned)
    return tokens


def _first_str(values: Any) -> str:
    if not values:
        return ""
    return str(values[0]).strip()


def _read_mp4_metadata(audio: MP4) -> tuple[str, str, str, list[str], Optional[str]]:
    tags = audio.tags
    if not tags:
        return "", "", "", [], None

    title = _first_str(tags.get("©nam"))
    artist = _first_str(tags.get("©ART"))
    album = _first_str(tags.get("©alb"))

    lang_raw: list[str] = []
    for key in _find_mp4_keys_ci(tags, _MP4_LANGUAGE_KEY):
        lang_raw.extend(_decode_mp4_freeform(tags.get(key)))
    languages = _parse_language_tokens(lang_raw)

    vocal_raw: Optional[str] = None
    for key in _find_mp4_keys_ci(tags, _MP4_VOCAL_TYPE_KEY):
        vals = _decode_mp4_freeform(tags.get(key))
        if vals:
            vocal_raw = vals[0]
            break

    return title, artist, album, languages, normalize_vocal_type(vocal_raw)


def _read_vorbis_metadata(audio: Any) -> tuple[str, str, str, list[str], Optional[str]]:
    tags = audio.tags
    if not tags:
        return "", "", "", [], None

    title = _first_str(tags.get("TITLE"))
    artist = _first_str(tags.get("ARTIST"))
    album = _first_str(tags.get("ALBUM"))

    lang_values = tags.get("LANGUAGE") or []
    languages = _parse_language_tokens([str(v) for v in lang_values])

    vocal_values = tags.get("VOCAL_TYPE") or []
    vocal_raw = str(vocal_values[0]) if vocal_values else None
    return title, artist, album, languages, normalize_vocal_type(vocal_raw)


def _read_id3_metadata(audio: Any) -> tuple[str, str, str, list[str], Optional[str]]:
    tags = audio.tags
    if not tags:
        return "", "", "", [], None

    def _frame_text(frame_id: str) -> str:
        frame = tags.get(frame_id)
        if frame is None or not getattr(frame, "text", None):
            return ""
        return str(frame.text[0]).strip()

    title = _frame_text("TIT2")
    artist = _frame_text("TPE1")
    album = _frame_text("TALB")

    lang_raw: list[str] = []
    for frame in tags.getall("TLAN"):
        for text_item in getattr(frame, "text", []) or []:
            lang_raw.append(str(text_item))
    languages = _parse_language_tokens(lang_raw)

    vocal_raw: Optional[str] = None
    for frame in tags.getall("TXXX"):
        desc = getattr(frame, "desc", "")
        if desc.strip().lower() == "vocal_type":
            texts = getattr(frame, "text", []) or []
            if texts:
                vocal_raw = str(texts[0])
                break

    return title, artist, album, languages, normalize_vocal_type(vocal_raw)


def read_track_metadata(file_path: Path, auto_classify_zxx: bool = True) -> TrackItem:
    """Read metadata and VOCAL_TYPE/LANGUAGE tags from an audio file into a TrackItem."""
    resolved = file_path.resolve()
    ext = resolved.suffix.lower()
    if ext not in SUPPORTED_EXTENSIONS:
        raise ValueError(f"Unsupported audio format: {ext!r} ({resolved})")

    audio = _open_audio(resolved)
    duration_sec = float(getattr(audio.info, "length", 0.0) or 0.0)

    if ext == ".m4a":
        title, artist, album, languages, original_vocal_type = _read_mp4_metadata(audio)
    elif ext in _VORBIS_EXTENSIONS:
        title, artist, album, languages, original_vocal_type = _read_vorbis_metadata(audio)
    elif ext in _ID3_EXTENSIONS:
        title, artist, album, languages, original_vocal_type = _read_id3_metadata(audio)
    else:  # pragma: no cover - guarded by SUPPORTED_EXTENSIONS
        raise ValueError(f"Unsupported audio format: {ext!r}")

    bucket, source = classify_initial_bucket(
        original_vocal_type=original_vocal_type,
        languages=languages,
        auto_classify_zxx=auto_classify_zxx,
    )

    return TrackItem(
        file_path=resolved,
        file_name=resolved.name,
        ext=ext,
        title=title,
        artist=artist,
        album=album,
        language=", ".join(languages),
        duration_sec=duration_sec,
        original_vocal_type=original_vocal_type,
        current_bucket=bucket,
        source=source,
    )


def write_vocal_type(file_path: Path, target_vocal_type: Optional[str]) -> None:
    """
    Write or delete the VOCAL_TYPE tag on disk according to format conventions.

    Leaves file modification time (mtime) updated by the OS — never restores old mtime.
    """
    resolved = file_path.resolve()
    ext = resolved.suffix.lower()
    if ext not in SUPPORTED_EXTENSIONS:
        raise ValueError(f"Unsupported audio format: {ext!r} ({resolved})")

    normalized_target: Optional[str] = None
    if target_vocal_type is not None:
        normalized_target = normalize_vocal_type(target_vocal_type)
        if normalized_target is None:
            raise ValueError(
                f"target_vocal_type must be 'vocal', 'instrumental', or None; got {target_vocal_type!r}"
            )

    audio = _open_audio(resolved)

    if ext == ".m4a":
        _write_mp4_vocal_type(audio, normalized_target)
    elif ext in _VORBIS_EXTENSIONS:
        _write_vorbis_vocal_type(audio, normalized_target)
    elif ext in _ID3_EXTENSIONS:
        _write_id3_vocal_type(audio, normalized_target)
    else:  # pragma: no cover - guarded by SUPPORTED_EXTENSIONS
        raise ValueError(f"Unsupported audio format: {ext!r}")


def _write_mp4_vocal_type(audio: MP4, target_vocal_type: Optional[str]) -> None:
    if audio.tags is None:
        if target_vocal_type is None:
            return
        audio.add_tags()

    assert audio.tags is not None
    existing_keys = _find_mp4_keys_ci(audio.tags, _MP4_VOCAL_TYPE_KEY)
    for key in existing_keys:
        del audio.tags[key]

    if target_vocal_type is not None:
        audio.tags[_MP4_VOCAL_TYPE_KEY] = [
            MP4FreeForm(target_vocal_type.encode("utf-8"), dataformat=AtomDataType.UTF8)
        ]

    if target_vocal_type is not None or existing_keys:
        audio.save()


def _write_vorbis_vocal_type(audio: Any, target_vocal_type: Optional[str]) -> None:
    if audio.tags is None:
        if target_vocal_type is None:
            return
        audio.add_tags()

    assert audio.tags is not None
    had_existing = "VOCAL_TYPE" in audio.tags
    if had_existing:
        del audio.tags["VOCAL_TYPE"]

    if target_vocal_type is not None:
        audio.tags["VOCAL_TYPE"] = [target_vocal_type]

    if target_vocal_type is not None or had_existing:
        audio.save()


def _write_id3_vocal_type(audio: Any, target_vocal_type: Optional[str]) -> None:
    if audio.tags is None:
        if target_vocal_type is None:
            return
        audio.add_tags()

    assert audio.tags is not None
    matching_keys = [
        key
        for key, frame in list(audio.tags.items())
        if getattr(frame, "FrameID", "") == "TXXX"
        and getattr(frame, "desc", "").strip().lower() == "vocal_type"
    ]
    for key in matching_keys:
        del audio.tags[key]
    audio.tags.delall("TXXX:VOCAL_TYPE")

    if target_vocal_type is not None:
        audio.tags.add(
            TXXX(
                encoding=Encoding.UTF8,
                desc="VOCAL_TYPE",
                text=[target_vocal_type],
            )
        )

    if target_vocal_type is not None or matching_keys:
        audio.save()
