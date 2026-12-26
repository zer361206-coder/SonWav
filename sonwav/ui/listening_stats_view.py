"""Local listening statistics page."""

from __future__ import annotations

from typing import Any

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk

from sonwav.ui.animations import restart_animation
from sonwav.ui.widgets import action_row
from sonwav.utils.time_utils import format_duration


def _field(obj: Any, *names: str, default: Any = None) -> Any:
    """Return the first matching mapping key or attribute from *obj*."""
    for name in names:
        if isinstance(obj, dict) and name in obj:
            return obj[name]
        if hasattr(obj, name):
            return getattr(obj, name)
    return default


class ListeningStatsView(Gtk.ScrolledWindow):
    """Summary cards and top tracks / artists / albums from local play history."""

    def __init__(self, stats_service: Any) -> None:
        super().__init__(vexpand=True, hexpand=True)
        self.stats_service = stats_service

        clamp = Adw.Clamp(maximum_size=820)
        container = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        container.add_css_class("stats-page")
        container.set_margin_top(18)
        container.set_margin_bottom(24)
        container.set_margin_start(16)
        container.set_margin_end(16)

        self.header_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        page_title = Gtk.Label(label="Listening Stats", xalign=0.0)
        page_title.add_css_class("title-1")
        page_title.set_wrap(True)
        page_subtitle = Gtk.Label(
            label="Your local listening history on this device.",
            xalign=0.0,
        )
        page_subtitle.add_css_class("dim-label")
        page_subtitle.set_wrap(True)
        self.header_box.append(page_title)
        self.header_box.append(page_subtitle)
        container.append(self.header_box)

        self.summary_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        self.summary_row.set_homogeneous(True)

        time_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        time_card.add_css_class("stats-card")
        time_card.set_hexpand(True)
        time_label = Gtk.Label(label="Total Listening Time", xalign=0.0)
        time_label.add_css_class("stats-label")
        self.time_value = Gtk.Label(label="0:00", xalign=0.0)
        self.time_value.add_css_class("stats-value")
        self.time_value.add_css_class("numeric")
        time_card.append(time_label)
        time_card.append(self.time_value)
        self.summary_row.append(time_card)

        plays_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        plays_card.add_css_class("stats-card")
        plays_card.set_hexpand(True)
        plays_label = Gtk.Label(label="Total Plays", xalign=0.0)
        plays_label.add_css_class("stats-label")
        self.plays_value = Gtk.Label(label="0", xalign=0.0)
        self.plays_value.add_css_class("stats-value")
        self.plays_value.add_css_class("numeric")
        plays_card.append(plays_label)
        plays_card.append(self.plays_value)
        self.summary_row.append(plays_card)
        container.append(self.summary_row)

        self.tracks_group, self.tracks_list = self._build_section("Top Tracks", container)
        self.artists_group, self.artists_list = self._build_section("Top Artists", container)
        self.albums_group, self.albums_list = self._build_section("Top Albums", container)

        self.empty_label = Gtk.Label(label="No listening history yet.", xalign=0.5)
        self.empty_label.add_css_class("dim-label")
        self.empty_label.add_css_class("empty-state")
        self.empty_label.set_halign(Gtk.Align.CENTER)
        self.empty_label.set_vexpand(True)
        container.append(self.empty_label)

        clamp.set_child(container)
        self.set_child(clamp)

    @staticmethod
    def _build_section(
        title: str,
        parent: Gtk.Box,
    ) -> tuple[Adw.PreferencesGroup, Gtk.ListBox]:
        group = Adw.PreferencesGroup(title=title)
        listbox = Gtk.ListBox()
        listbox.set_selection_mode(Gtk.SelectionMode.NONE)
        listbox.add_css_class("boxed-list")
        group.add(listbox)
        parent.append(group)
        return group, listbox

    @staticmethod
    def _populate(listbox: Gtk.ListBox, items: Any) -> None:
        child = listbox.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            listbox.remove(child)
            child = nxt

        for rank, item in enumerate(items or (), start=1):
            name = _field(item, "name", "title", default="")
            plays = _field(item, "plays", "play_count", "count", default=0) or 0
            seconds = _field(
                item,
                "seconds",
                "total_seconds",
                "listened_seconds",
                "duration",
                default=0,
            ) or 0
            subtitle = (
                f"{plays} play{'s' if plays != 1 else ''} · {format_duration(seconds)}"
            )
            listbox.append(action_row(f"{rank}. {name}", subtitle))

    def refresh(self) -> None:
        summary = self.stats_service.get_summary()
        total_seconds = _field(summary, "total_seconds", "seconds", default=0) or 0
        total_plays = _field(summary, "total_plays", "plays", default=0) or 0

        self.time_value.set_text(format_duration(total_seconds))
        self.plays_value.set_text(str(total_plays))

        self._populate(self.tracks_list, _field(summary, "top_tracks", "tracks"))
        self._populate(self.artists_list, _field(summary, "top_artists", "artists"))
        self._populate(self.albums_list, _field(summary, "top_albums", "albums"))

        is_empty = total_seconds == 0 and total_plays == 0
        self.empty_label.set_visible(is_empty)
        for widget in (
            self.summary_row,
            self.tracks_group,
            self.artists_group,
            self.albums_group,
        ):
            widget.set_visible(not is_empty)

    def play_enter_animation(self) -> None:
        restart_animation(self.header_box, "header-enter")
