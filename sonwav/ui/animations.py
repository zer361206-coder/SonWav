"""One-shot CSS animation helper.

Repeating effects live in CSS; this module only replays a named CSS animation
on a widget when application state changes.
"""

from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import GLib, Gtk


def restart_animation(
    widget: Gtk.Widget,
    css_class: str,
    delay_ms: int = 16,
    remove_after_ms: int | None = None,
) -> None:
    """Replay a one-shot CSS animation by removing and re-adding its class.

    When *remove_after_ms* is given the class is cleaned up afterwards, which
    lets a one-shot effect coexist with other state classes on the same widget
    (for example the cover swap while a track is highlighted).
    """

    # Keep one pending source per effect so rapid updates (track changes,
    # line changes) cannot stack timers or leave a stale class behind.
    sources = getattr(widget, "_sw_anim_sources", None)
    if sources is None:
        sources = {}
        widget._sw_anim_sources = sources
    previous = sources.pop(css_class, None)
    if previous is not None:
        GLib.source_remove(previous)
    widget.remove_css_class(css_class)

    def _finish() -> bool:
        sources.pop(css_class, None)
        widget.remove_css_class(css_class)
        return GLib.SOURCE_REMOVE

    def _add() -> bool:
        sources.pop(css_class, None)
        widget.add_css_class(css_class)
        if remove_after_ms is not None:
            sources[css_class] = GLib.timeout_add(remove_after_ms, _finish)
        return GLib.SOURCE_REMOVE

    sources[css_class] = GLib.timeout_add(delay_ms, _add)
