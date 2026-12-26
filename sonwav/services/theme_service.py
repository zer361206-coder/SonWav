"""Custom GTK accent colour management for SonWav.

Overriding libadwaita's ``@accent_*`` colour definitions lets the user pick an
accent while every widget, icon and derived ``sw_accent_*`` token follows it
automatically.
"""

from __future__ import annotations

import logging
import re
from typing import TYPE_CHECKING

import gi

gi.require_version("Gdk", "4.0")
gi.require_version("Gtk", "4.0")
from gi.repository import Gdk, Gtk

if TYPE_CHECKING:
    from sonwav.config import AppConfig

logger = logging.getLogger(__name__)

_SHORT_HEX = re.compile(r"^#([0-9a-fA-F]{3})$")
_LONG_HEX = re.compile(r"^#?([0-9a-fA-F]{6})$")


class ThemeService:
    """Persist and apply an optional user-chosen accent colour."""

    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self._provider: Gtk.CssProvider | None = None
        self._display: Gdk.Display | None = None

    @staticmethod
    def normalize_hex(value: str) -> str | None:
        """Return *value* as lowercase ``#rrggbb``, or None when invalid.

        Accepts ``#RGB``, ``#RRGGBB`` and ``RRGGBB``.
        """
        if not isinstance(value, str):
            return None
        raw = value.strip()
        short = _SHORT_HEX.match(raw)
        if short:
            digits = "".join(ch * 2 for ch in short.group(1))
            return f"#{digits.lower()}"
        long = _LONG_HEX.match(raw)
        if long:
            return f"#{long.group(1).lower()}"
        return None

    @staticmethod
    def _rgb(hex_color: str) -> tuple[int, int, int]:
        """Split a normalised hex colour into 8-bit RGB channels."""
        normalized = ThemeService.normalize_hex(hex_color) or "#000000"
        return (
            int(normalized[1:3], 16),
            int(normalized[3:5], 16),
            int(normalized[5:7], 16),
        )

    @staticmethod
    def _luminance(hex_color: str) -> float:
        """Compute WCAG relative luminance for *hex_color*."""
        channels = []
        for value in ThemeService._rgb(hex_color):
            c = value / 255.0
            linear = c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
            channels.append(linear)
        return 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2]

    @staticmethod
    def contrast_color(hex_color: str) -> str:
        """Return the readable foreground colour to place on *hex_color*.

        Uses the luminance point where contrast against ``#ffffff`` equals
        contrast against ``#1e1e1e`` (~0.207).
        """
        return "#1e1e1e" if ThemeService._luminance(hex_color) > 0.207 else "#ffffff"

    @staticmethod
    def readable_accent(hex_color: str) -> str:
        """Return an accent shade suitable for coloured text on the window."""
        normalized = ThemeService.normalize_hex(hex_color)
        if normalized is None:
            return "#1e1e1e"
        r, g, b = ThemeService._rgb(normalized)
        if ThemeService._luminance(normalized) > 0.45:
            channels = (round(c * 0.78) for c in (r, g, b))
        else:
            channels = (round(c + (255 - c) * 0.25) for c in (r, g, b))
        return "#{:02x}{:02x}{:02x}".format(*channels)

    def current_hex(self) -> str:
        """Return the stored accent as ``#rrggbb``, or ``""`` when unset/invalid."""
        return self.normalize_hex(self.config.get_str("custom_accent")) or ""

    def set_accent(self, hex_color: str | None) -> None:
        """Persist *hex_color* (or clear the accent when None/invalid) and apply."""
        normalized = self.normalize_hex(hex_color) if hex_color is not None else None
        self.config.set_str("custom_accent", normalized or "")
        self.apply()

    def _remove_provider(self) -> None:
        if self._display is not None and self._provider is not None:
            try:
                Gtk.StyleContext.remove_provider_for_display(
                    self._display, self._provider
                )
            except Exception:
                logger.warning("Could not remove previous accent CSS provider", exc_info=True)
        self._display = None
        self._provider = None

    @staticmethod
    def _on_parsing_error(
        _provider: Gtk.CssProvider, _section: object, error: object
    ) -> None:
        logger.warning("Custom accent CSS warning: %s", error)

    def apply(self) -> None:
        """Load the configured custom accent override, or restore the system accent."""
        try:
            self._remove_provider()
            display = Gdk.Display.get_default()
            if display is None:
                logger.warning("No GDK display available; custom accent was not applied.")
                return

            accent = self.current_hex()
            if not accent:
                return

            readable = self.readable_accent(accent)
            css = (
                "@define-color accent_bg_color {};\n"
                "@define-color accent_color {};\n"
                "@define-color accent_fg_color {};\n"
            ).format(
                accent,
                readable,
                self.contrast_color(accent),
            )

            provider = Gtk.CssProvider()
            provider.connect("parsing-error", self._on_parsing_error)
            provider.load_from_data(css.encode("utf-8"))
            Gtk.StyleContext.add_provider_for_display(
                display,
                provider,
                Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 1,
            )
        except Exception:
            logger.exception("Failed to apply custom accent")
            return

        self._display = display
        self._provider = provider
