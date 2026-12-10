from __future__ import annotations

import logging
import os
import shutil
from pathlib import Path

APP_DIR_NAME = "sonwav"
logger = logging.getLogger(__name__)


def _xdg_base(env_var: str, fallback_rel: str) -> Path:
    raw = os.environ.get(env_var, "").strip()
    if raw:
        return Path(raw).expanduser()
    return Path.home() / fallback_rel


def get_config_dir() -> Path:
    return _xdg_base("XDG_CONFIG_HOME", ".config") / APP_DIR_NAME


def get_data_dir() -> Path:
    return _xdg_base("XDG_DATA_HOME", ".local/share") / APP_DIR_NAME


def get_icons_dir() -> Path:
    """User icon theme root (``$XDG_DATA_HOME/icons``)."""

    return _xdg_base("XDG_DATA_HOME", ".local/share") / "icons"


def get_cache_dir() -> Path:
    return _xdg_base("XDG_CACHE_HOME", ".cache") / APP_DIR_NAME


def get_cover_cache_dir() -> Path:
    return get_cache_dir() / "covers"


def get_state_dir() -> Path:
    return _xdg_base("XDG_STATE_HOME", ".local/state") / APP_DIR_NAME


def get_logs_dir() -> Path:
    return get_state_dir() / "logs"


def get_db_path() -> Path:
    return get_data_dir() / "app.db"


def ensure_app_dirs() -> None:
    for directory in (
        get_config_dir(),
        get_data_dir(),
        get_cache_dir(),
        get_cover_cache_dir(),
        get_logs_dir(),
    ):
        directory.mkdir(parents=True, exist_ok=True)


def remove_all_app_data() -> list[Path]:
    """Delete all XDG directories created by SonWav."""
    removed: list[Path] = []
    targets = (
        get_config_dir(),
        get_data_dir(),
        get_cache_dir(),
        get_state_dir(),
    )
    for target in targets:
        if target.exists():
            shutil.rmtree(target, ignore_errors=False)
            removed.append(target)
            logger.info("Removed app data directory: %s", target)
    return removed
