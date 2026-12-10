"""Bundled font registration.

SonWav ships Rubik with the application so the lyrics typography is stable on
systems that do not have the font installed. Pango 1.52 (Ubuntu 24.04) has no
API for adding a font file at runtime, so the bundled directory is exposed to
fontconfig through an application-local configuration file. This runs before
GTK is imported, which is why the import lives in ``main.py``.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from xml.sax.saxutils import escape

from sonwav.paths import ensure_app_dirs, get_cache_dir

logger = logging.getLogger(__name__)

_FONT_DIR = Path(__file__).with_name("assets") / "fonts"


def install_bundled_font() -> None:
    """Make the bundled Rubik files visible to fontconfig.

    The system configuration is included, so every installed font keeps
    working. An existing ``FONTCONFIG_FILE`` is respected and never replaced.
    """

    if not any(_FONT_DIR.glob("*.ttf")):
        return
    if os.environ.get("FONTCONFIG_FILE"):
        return

    ensure_app_dirs()
    cache_dir = get_cache_dir()
    cachedir = cache_dir / "fontconfig"
    cachedir.mkdir(parents=True, exist_ok=True)
    config_path = cache_dir / "fonts.conf"

    config = (
        '<?xml version="1.0"?>\n'
        '<!DOCTYPE fontconfig SYSTEM "urn:fontconfig:fonts.dtd">\n'
        "<fontconfig>\n"
        '  <include ignore_missing="yes">/etc/fonts/fonts.conf</include>\n'
        f"  <dir>{escape(str(_FONT_DIR))}</dir>\n"
        f"  <cachedir>{escape(str(cachedir))}</cachedir>\n"
        "</fontconfig>\n"
    )

    try:
        config_path.write_text(config, encoding="utf-8")
    except OSError as exc:
        logger.warning("Could not write bundled font configuration: %s", exc)
        return

    os.environ["FONTCONFIG_FILE"] = str(config_path)
    logger.info("Bundled font directory registered: %s", _FONT_DIR)
