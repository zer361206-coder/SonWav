from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
from typing import TYPE_CHECKING

from sonwav.paths import ensure_app_dirs, get_logs_dir

if TYPE_CHECKING:
    from sonwav.database.db import Database

APP_NAME = "SonWav"
APP_ID = "io.github.sonwav.Player"

DEFAULT_SETTINGS: dict[str, str] = {
    "include_hidden_folders": "0",
    "auto_remove_missing": "0",
    "default_volume": "0.8",
    "theme": "system",
    "custom_accent": "",
    "auto_scan_on_startup": "0",
    "close_behavior": "stop",
    "crossfade_seconds": "1.0",
    "crossfade_enabled": "1",
    "online_lyrics": "1",
    "lyrics_provider_lrcred": "1",
    "lyrics_provider_zarz": "1",
    "lyrics_provider_lyricsplus": "1",
    "lyrics_provider_betterlyrics": "1",
    "lyrics_provider_lrclib": "1",
}


def setup_logging() -> None:
    ensure_app_dirs()
    log_file = get_logs_dir() / "sonwav.log"

    root_logger = logging.getLogger()
    if root_logger.handlers:
        return

    root_logger.setLevel(logging.INFO)
    formatter = logging.Formatter(
        "%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    file_handler = RotatingFileHandler(
        log_file,
        maxBytes=2 * 1024 * 1024,
        backupCount=3,
        encoding="utf-8",
    )
    file_handler.setFormatter(formatter)

    stream_handler = logging.StreamHandler()
    stream_handler.setFormatter(formatter)

    root_logger.addHandler(file_handler)
    root_logger.addHandler(stream_handler)


class AppConfig:
    def __init__(self, db: Database) -> None:
        self.db = db
        self.ensure_defaults()

    def ensure_defaults(self) -> None:
        existing = self.db.get_all_settings()
        for key, value in DEFAULT_SETTINGS.items():
            if key not in existing:
                self.db.set_setting(key, value)

    def get_str(self, key: str) -> str:
        val = self.db.get_setting(key)
        if val is None:
            return DEFAULT_SETTINGS.get(key, "")
        return val

    def get_bool(self, key: str) -> bool:
        return self.get_str(key) in {"1", "true", "yes"}

    def get_float(self, key: str, fallback: float = 0.8) -> float:
        raw = self.get_str(key)
        try:
            return float(raw)
        except ValueError:
            return fallback

    def set_str(self, key: str, value: str) -> None:
        self.db.set_setting(key, value)

    def set_bool(self, key: str, value: bool) -> None:
        self.db.set_setting(key, "1" if value else "0")

    def set_float(self, key: str, value: float) -> None:
        self.db.set_setting(key, f"{value:.3f}")
