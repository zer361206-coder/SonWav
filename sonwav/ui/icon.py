"""Application icon registration.

GTK 4 has no ``window.set_icon_from_file``; X11 windows and the overview use
the icon theme, so the bundled PNG is copied into the per-user hicolor theme
under the application id. Installed packages ship the same file in
``/usr/share/icons`` and the desktop entry points at the same name.
"""

from __future__ import annotations

import logging
import shutil
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk

from sonwav.config import APP_ID
from sonwav.paths import get_icons_dir

logger = logging.getLogger(__name__)

APP_ICON_NAME = APP_ID
_ICON_SIZE = 512
_ICON_SOURCE = Path(__file__).resolve().parent.parent / "assets" / "sonwav.png"


def install_application_icon() -> str:
    """Expose the bundled logo to the icon theme and return its icon name."""

    target_dir = get_icons_dir() / "hicolor" / f"{_ICON_SIZE}x{_ICON_SIZE}" / "apps"
    target = target_dir / f"{APP_ICON_NAME}.png"

    try:
        if not target.is_file() or target.read_bytes() != _ICON_SOURCE.read_bytes():
            target_dir.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(_ICON_SOURCE, target)
    except OSError as exc:
        logger.warning("Could not install the application icon: %s", exc)
        return APP_ICON_NAME

    Gtk.Window.set_default_icon_name(APP_ICON_NAME)
    return APP_ICON_NAME
