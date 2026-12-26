from __future__ import annotations

from typing import Callable

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk

SIDEBAR_ITEMS: list[tuple[str, str, str]] = [
    ("library", "Library", "folder-music-symbolic"),
    ("albums", "Albums", "media-optical-symbolic"),
    ("artists", "Artists", "avatar-default-symbolic"),
    ("playlists", "Playlists", "playlist-symbolic"),
    ("queue", "Queue", "view-list-symbolic"),
    ("stats", "Listening Stats", "audio-speakers-symbolic"),
    ("settings", "Settings", "emblem-system-symbolic"),
]


class Sidebar(Gtk.Box):
    def __init__(self, on_navigate: Callable[[str], None]) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.add_css_class("sidebar")
        self._on_navigate = on_navigate
        self.set_size_request(190, -1)

        self.listbox = Gtk.ListBox()
        self.listbox.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self.listbox.set_activate_on_single_click(False)
        self.listbox.add_css_class("navigation-sidebar")
        self.listbox.connect("row-selected", self._on_row_selected)
        # Selecting an already-selected row does not emit row-selected. The
        # activation signal lets a second click on Albums/Artists still leave
        # a detail page and return to its list.
        self.listbox.connect("row-activated", self._on_row_activated)

        self._rows: dict[str, Gtk.ListBoxRow] = {}
        self._icons: dict[str, Gtk.Image] = {}
        self._indicators: dict[str, Gtk.Box] = {}
        self._active_key: str | None = None

        for key, label, icon_name in SIDEBAR_ITEMS:
            row = Gtk.ListBoxRow()
            row.add_css_class("sidebar-row")
            row._nav_key = key  # type: ignore[attr-defined]

            box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            box.set_margin_top(8)
            box.set_margin_bottom(8)
            box.set_margin_start(14)
            box.set_margin_end(10)

            icon = Gtk.Image.new_from_icon_name(icon_name)
            icon.add_css_class("sidebar-icon")
            lbl = Gtk.Label(label=label, xalign=0.0)
            lbl.add_css_class("sidebar-label")
            box.append(icon)
            box.append(lbl)

            # A small rounded pill marks the active tab. Drawing it as an
            # overlay avoids the clipped inset shadow the old full-height bar
            # produced at the row's rounded corners.
            indicator = Gtk.Box()
            indicator.add_css_class("sidebar-indicator")
            indicator.set_size_request(3, 18)
            indicator.set_halign(Gtk.Align.START)
            indicator.set_valign(Gtk.Align.CENTER)
            indicator.set_margin_start(6)
            indicator.set_visible(False)

            overlay = Gtk.Overlay()
            overlay.set_child(box)
            overlay.add_overlay(indicator)

            row.set_child(overlay)
            self.listbox.append(row)
            self._rows[key] = row
            self._icons[key] = icon
            self._indicators[key] = indicator

        scroller = Gtk.ScrolledWindow(vexpand=True)
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.set_child(self.listbox)
        self.append(scroller)

    def select(self, key: str) -> None:
        row = self._rows.get(key)
        if row is None:
            return
        if self.listbox.get_selected_row() is row:
            self._navigate_row(row)
        else:
            self.listbox.select_row(row)

    def _navigate_row(self, row: Gtk.ListBoxRow) -> None:
        key = getattr(row, "_nav_key", "library")
        self._set_active(key)
        self._on_navigate(key)

    def _on_row_selected(self, _lb: Gtk.ListBox, row: Gtk.ListBoxRow | None) -> None:
        if row is not None:
            self._navigate_row(row)

    def _on_row_activated(self, _lb: Gtk.ListBox, row: Gtk.ListBoxRow) -> None:
        # Covers clicks on the row that is already the active sidebar item
        # (for example while an Album/Artist detail page is open).
        self._navigate_row(row)

    def _set_active(self, key: str) -> None:
        if key == self._active_key:
            return

        if self._active_key is not None:
            previous = self._rows.get(self._active_key)
            if previous is not None:
                previous.remove_css_class("nav-active")
            previous_indicator = self._indicators.get(self._active_key)
            if previous_indicator is not None:
                previous_indicator.set_visible(False)

        self._active_key = key
        row = self._rows.get(key)
        if row is not None:
            row.add_css_class("nav-active")
        indicator = self._indicators.get(key)
        if indicator is not None:
            indicator.set_visible(True)
