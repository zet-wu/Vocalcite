from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest
from mutagen.flac import FLAC
from mutagen.id3 import Encoding, TALB, TIT2, TLAN, TPE1, TXXX
from mutagen.mp3 import MP3
from mutagen.mp4 import AtomDataType, MP4, MP4FreeForm
from mutagen.oggopus import OggOpus
from mutagen.oggvorbis import OggVorbis
from mutagen.wave import WAVE

from vocalcite.models.track import BucketType, TagSource
from vocalcite.services.tag_io import (
    SUPPORTED_EXTENSIONS,
    read_track_metadata,
    write_vocal_type,
)

ALL_FORMATS = sorted(SUPPORTED_EXTENSIONS)

_CODEC_BY_EXT = {
    ".m4a": "aac",
    ".flac": "flac",
    ".mp3": "libmp3lame",
    ".ogg": "libvorbis",
    ".opus": "libopus",
    ".wav": "pcm_s16le",
}


def _generate_audio_file(dest: Path) -> Path:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("ffmpeg executable not found on PATH")
    ext = dest.suffix.lower()
    codec = _CODEC_BY_EXT[ext]
    cmd = [
        ffmpeg,
        "-y",
        "-v",
        "error",
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=440:duration=0.5",
        "-c:a",
        codec,
        str(dest),
    ]
    subprocess.run(cmd, check=True)
    return dest


def _seed_standard_tags(path: Path, *, language: str = "jpn", vocal_type: str | None = None) -> None:
    ext = path.suffix.lower()
    if ext == ".m4a":
        audio = MP4(path)
        if audio.tags is None:
            audio.add_tags()
        audio.tags["©nam"] = ["Test Title"]
        audio.tags["©ART"] = ["Test Artist"]
        audio.tags["©alb"] = ["Test Album"]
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
        audio.tags["TITLE"] = ["Test Title"]
        audio.tags["ARTIST"] = ["Test Artist"]
        audio.tags["ALBUM"] = ["Test Album"]
        audio.tags["LANGUAGE"] = [language]
        if vocal_type is not None:
            audio.tags["VOCAL_TYPE"] = [vocal_type]
        audio.save()
    elif ext in {".mp3", ".wav"}:
        cls = {".mp3": MP3, ".wav": WAVE}[ext]
        audio = cls(path)
        if audio.tags is None:
            audio.add_tags()
        audio.tags.add(TIT2(encoding=Encoding.UTF8, text=["Test Title"]))
        audio.tags.add(TPE1(encoding=Encoding.UTF8, text=["Test Artist"]))
        audio.tags.add(TALB(encoding=Encoding.UTF8, text=["Test Album"]))
        audio.tags.add(TLAN(encoding=Encoding.UTF8, text=[language]))
        if vocal_type is not None:
            audio.tags.add(TXXX(encoding=Encoding.UTF8, desc="VOCAL_TYPE", text=[vocal_type]))
        audio.save()


@pytest.fixture
def sample_audio_factory(tmp_path: Path):
    def _create(ext: str, name: str = "sample") -> Path:
        return _generate_audio_file(tmp_path / f"{name}{ext}")

    return _create


@pytest.mark.parametrize("ext", ALL_FORMATS)
def test_read_metadata_and_zxx_classification(sample_audio_factory, ext: str) -> None:
    path = sample_audio_factory(ext)
    _seed_standard_tags(path, language="zxx")

    track_auto = read_track_metadata(path, auto_classify_zxx=True)
    assert track_auto.file_path == path.resolve()
    assert track_auto.file_name == path.name
    assert track_auto.ext == ext
    assert track_auto.title == "Test Title"
    assert track_auto.artist == "Test Artist"
    assert track_auto.album == "Test Album"
    assert track_auto.language == "zxx"
    assert track_auto.duration_sec > 0.1
    assert track_auto.original_vocal_type is None
    assert track_auto.current_bucket == BucketType.INSTRUMENTAL
    assert track_auto.source == TagSource.LANGUAGE_ZXX
    assert track_auto.is_dirty is True

    track_manual = read_track_metadata(path, auto_classify_zxx=False)
    assert track_manual.current_bucket == BucketType.UNCLASSIFIED
    assert track_manual.source == TagSource.NONE
    assert track_manual.is_dirty is False


@pytest.mark.parametrize("ext", ALL_FORMATS)
@pytest.mark.parametrize("vocal_value,expected_bucket", [
    ("vocal", BucketType.VOCAL),
    ("instrumental", BucketType.INSTRUMENTAL),
])
def test_write_and_read_vocal_type(
    sample_audio_factory,
    ext: str,
    vocal_value: str,
    expected_bucket: BucketType,
) -> None:
    path = sample_audio_factory(ext)
    _seed_standard_tags(path, language="jpn")

    write_vocal_type(path, vocal_value)
    track = read_track_metadata(path)

    assert track.original_vocal_type == vocal_value
    assert track.current_bucket == expected_bucket
    assert track.source == TagSource.EXISTING_TAG
    assert track.is_dirty is False
    assert track.title == "Test Title"
    assert track.artist == "Test Artist"
    assert track.album == "Test Album"
    assert track.language == "jpn"


@pytest.mark.parametrize("ext", ALL_FORMATS)
def test_invalid_vocal_type_normalized_to_none(sample_audio_factory, ext: str) -> None:
    path = sample_audio_factory(ext)
    _seed_standard_tags(path, language="eng", vocal_type="spoken_word")

    track = read_track_metadata(path)
    assert track.original_vocal_type is None
    assert track.current_bucket == BucketType.UNCLASSIFIED
    assert track.source == TagSource.NONE
    assert track.is_dirty is False


@pytest.mark.parametrize("ext", ALL_FORMATS)
def test_delete_vocal_type_preserves_other_tags(sample_audio_factory, ext: str) -> None:
    path = sample_audio_factory(ext)
    _seed_standard_tags(path, language="jpn", vocal_type="vocal")

    before = read_track_metadata(path)
    assert before.original_vocal_type == "vocal"

    write_vocal_type(path, None)
    after = read_track_metadata(path)
    assert after.original_vocal_type is None
    assert after.current_bucket == BucketType.UNCLASSIFIED
    assert after.source == TagSource.NONE
    assert after.title == "Test Title"
    assert after.artist == "Test Artist"
    assert after.album == "Test Album"
    assert after.language == "jpn"


@pytest.mark.parametrize("ext", ALL_FORMATS)
def test_write_updates_mtime_not_restored(sample_audio_factory, ext: str) -> None:
    path = sample_audio_factory(ext)
    _seed_standard_tags(path, language="jpn")

    old_mtime = path.stat().st_mtime - 3600.0
    os.utime(path, (old_mtime, old_mtime))
    assert path.stat().st_mtime == pytest.approx(old_mtime, abs=1.0)

    write_vocal_type(path, "vocal")
    new_mtime = path.stat().st_mtime
    assert new_mtime > old_mtime + 100.0


def test_delete_case_insensitive_txxx_for_mp3_and_wav(sample_audio_factory) -> None:
    for ext in (".mp3", ".wav"):
        path = sample_audio_factory(ext, name=f"ci_{ext[1:]}")
        cls = MP3 if ext == ".mp3" else WAVE
        audio = cls(path)
        if audio.tags is None:
            audio.add_tags()
        audio.tags.add(TIT2(encoding=Encoding.UTF8, text=["Keep Title"]))
        audio.tags.add(TXXX(encoding=Encoding.UTF8, desc="vocal_type", text=["VOCAL"]))
        audio.save()

        track = read_track_metadata(path)
        assert track.original_vocal_type == "vocal"

        write_vocal_type(path, None)
        after = read_track_metadata(path)
        assert after.original_vocal_type is None
        assert after.title == "Keep Title"


def test_tagless_wav_and_mp3_add_tags(sample_audio_factory) -> None:
    for ext in (".wav", ".mp3"):
        path = sample_audio_factory(ext, name=f"tagless_{ext[1:]}")
        # Ensure clean tagless state if ffmpeg added nothing or strip tags
        cls = MP3 if ext == ".mp3" else WAVE
        audio = cls(path)
        audio.delete()

        track = read_track_metadata(path)
        assert track.original_vocal_type is None
        assert track.current_bucket == BucketType.UNCLASSIFIED

        write_vocal_type(path, "instrumental")
        updated = read_track_metadata(path)
        assert updated.original_vocal_type == "instrumental"
        assert updated.current_bucket == BucketType.INSTRUMENTAL
        assert updated.source == TagSource.EXISTING_TAG


def test_invalid_target_vocal_type_raises(sample_audio_factory) -> None:
    path = sample_audio_factory(".flac")
    with pytest.raises(ValueError):
        write_vocal_type(path, "other")
