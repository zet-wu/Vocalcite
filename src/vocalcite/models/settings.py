from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from PySide6.QtCore import QByteArray, QSettings


def _to_bool(value: object, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"true", "1", "yes", "on"}:
            return True
        if lowered in {"false", "0", "no", "off"}:
            return False
        return default
    if isinstance(value, (int, float)):
        return bool(value)
    return default


def _to_float(value: object, default: float) -> float:
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default


def _to_int(value: object, default: int) -> int:
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default


def _make_qsettings(settings_store: Optional[QSettings | Path | str] = None) -> QSettings:
    if isinstance(settings_store, QSettings):
        return settings_store
    if settings_store is not None:
        return QSettings(str(settings_store), QSettings.Format.IniFormat)
    return QSettings("Vocalcite", "Vocalcite")


@dataclass
class AppSettings:
    auto_classify_zxx_as_instrumental: bool = True
    playback_start_mode: str = "seconds"  # "seconds" or "percent"
    playback_start_position_sec: int = 0
    playback_start_percent: int = 0
    playback_volume: float = 0.8

    def __post_init__(self) -> None:
        self.validate()

    def validate(self) -> None:
        if self.playback_start_mode not in {"seconds", "percent"}:
            raise ValueError(
                f"playback_start_mode must be 'seconds' or 'percent', got {self.playback_start_mode!r}"
            )
        if self.playback_start_position_sec < 0:
            raise ValueError(
                f"playback_start_position_sec must be >= 0, got {self.playback_start_position_sec}"
            )
        if not (0 <= self.playback_start_percent <= 95):
            raise ValueError(
                f"playback_start_percent must be between 0 and 95, got {self.playback_start_percent}"
            )
        if not (0.0 <= self.playback_volume <= 1.0):
            raise ValueError(
                f"playback_volume must be between 0.0 and 1.0, got {self.playback_volume}"
            )

    def save(self, settings_store: Optional[QSettings | Path | str] = None) -> None:
        self.validate()
        qs = _make_qsettings(settings_store)
        qs.beginGroup("app")
        qs.setValue("auto_classify_zxx_as_instrumental", self.auto_classify_zxx_as_instrumental)
        qs.setValue("playback_start_mode", self.playback_start_mode)
        qs.setValue("playback_start_position_sec", self.playback_start_position_sec)
        qs.setValue("playback_start_percent", self.playback_start_percent)
        qs.setValue("playback_volume", self.playback_volume)
        qs.endGroup()
        qs.sync()

    @classmethod
    def load(cls, settings_store: Optional[QSettings | Path | str] = None) -> AppSettings:
        qs = _make_qsettings(settings_store)
        defaults = cls()
        qs.beginGroup("app")
        auto_zxx = _to_bool(
            qs.value("auto_classify_zxx_as_instrumental", defaults.auto_classify_zxx_as_instrumental),
            defaults.auto_classify_zxx_as_instrumental,
        )
        start_mode = str(
            qs.value("playback_start_mode", defaults.playback_start_mode)
            or defaults.playback_start_mode
        ).strip()
        start_pos = _to_int(
            qs.value("playback_start_position_sec", defaults.playback_start_position_sec),
            defaults.playback_start_position_sec,
        )
        start_percent = _to_int(
            qs.value("playback_start_percent", defaults.playback_start_percent),
            defaults.playback_start_percent,
        )
        volume = _to_float(
            qs.value("playback_volume", defaults.playback_volume),
            defaults.playback_volume,
        )
        qs.endGroup()

        try:
            return cls(
                auto_classify_zxx_as_instrumental=auto_zxx,
                playback_start_mode=start_mode,
                playback_start_position_sec=start_pos,
                playback_start_percent=start_percent,
                playback_volume=volume,
            )
        except ValueError:
            return defaults

    @staticmethod
    def save_ui_state(
        geometry: Optional[QByteArray] = None,
        main_splitter_state: Optional[QByteArray] = None,
        bottom_splitter_state: Optional[QByteArray] = None,
        settings_store: Optional[QSettings | Path | str] = None,
    ) -> None:
        qs = _make_qsettings(settings_store)
        qs.beginGroup("ui")
        if geometry is not None:
            qs.setValue("window_geometry", geometry)
        if main_splitter_state is not None:
            qs.setValue("main_splitter_state", main_splitter_state)
        if bottom_splitter_state is not None:
            qs.setValue("bottom_splitter_state", bottom_splitter_state)
        qs.endGroup()
        qs.sync()

    @staticmethod
    def load_ui_state(
        settings_store: Optional[QSettings | Path | str] = None,
    ) -> dict[str, Optional[QByteArray]]:
        qs = _make_qsettings(settings_store)
        qs.beginGroup("ui")
        result: dict[str, Optional[QByteArray]] = {}
        for key in ("window_geometry", "main_splitter_state", "bottom_splitter_state"):
            val = qs.value(key)
            if isinstance(val, QByteArray):
                result[key] = val
            elif isinstance(val, (bytes, bytearray)):
                result[key] = QByteArray(bytes(val))
            else:
                result[key] = None
        qs.endGroup()
        return result
