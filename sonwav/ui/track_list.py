from __future__ import annotations

from typing import Callable

import gi

gi.require_version("Gdk", "4.0")
gi.require_version("Gtk", "4.0")
from gi.repository import Gdk, Gio, GLib, GObject, Gtk, Pango

from sonwav.models import Track
from sonwav.ui.animations import restart_animation
from sonwav.ui.widgets import PlaybackIndicator
from sonwav.utils.file_utils import format_file_size
from sonwav.utils.time_utils import format_duration

_INDICATOR_WIDTH = 24
_DURATION_WIDTH = 56
_ACTIONS_WIDTH = 28


class TrackItem(GObject.Object):
    def __init__(self, track: Track) -> None:
        super().__init__()
        self.track = track


class TrackRow(Gtk.Box):
    """A single, fully animated row in the library list."""

    def __init__(
        self,
        on_play: Callable[["TrackRow"], None],
        on_enqueue: Callable[["TrackRow"], None],
        on_add_to_playlist: Callable[["TrackRow"], None],
        on_selection_toggled: Callable[["TrackRow", bool], None] | None = None,
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.HORIZONTAL)
        self.add_css_class("track-row")

        self.track: Track | None = None
        self.position = 0
        self._on_play = on_play
        self._on_enqueue = on_enqueue
        self._on_add_to_playlist = on_add_to_playlist
        self._on_selection_toggled = on_selection_toggled
        self._selected = False
        self._updating_selection = False

        content = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        content.set_margin_top(7)
        content.set_margin_bottom(7)
        content.set_margin_start(10)
        content.set_margin_end(10)
        self.append(content)

        self.select_check = Gtk.CheckButton()
        self.select_check.add_css_class("track-check")
        self.select_check.set_tooltip_text("Select track")
        self.select_check.set_valign(Gtk.Align.CENTER)
        self.select_check.set_visible(False)
        self.select_check.connect("toggled", self._on_check_toggled)
        content.append(self.select_check)

        self.indicator = PlaybackIndicator()
        self.indicator.set_size_request(_INDICATOR_WIDTH, -1)
        content.append(self.indicator)

        text_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        text_box.set_hexpand(True)
        text_box.set_valign(Gtk.Align.CENTER)

        self.title_label = Gtk.Label(xalign=0.0)
        self.title_label.set_ellipsize(Pango.EllipsizeMode.END)
        self.title_label.add_css_class("track-title")
        self.meta_label = Gtk.Label(xalign=0.0)
        self.meta_label.set_ellipsize(Pango.EllipsizeMode.END)
        self.meta_label.add_css_class("track-meta")
        text_box.append(self.title_label)
        text_box.append(self.meta_label)
        content.append(text_box)

        self.duration_label = Gtk.Label(xalign=1.0)
        self.duration_label.add_css_class("track-duration")
        self.duration_label.add_css_class("numeric")
        self.duration_label.set_size_request(_DURATION_WIDTH, -1)
        content.append(self.duration_label)

        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
        actions.add_css_class("row-actions")
        actions.set_size_request(_ACTIONS_WIDTH, -1)
        actions.set_halign(Gtk.Align.END)

        self.menu_hint = Gtk.Image.new_from_icon_name("view-more-symbolic")
        self.menu_hint.add_css_class("dim-label")
        self.menu_hint.set_valign(Gtk.Align.CENTER)
        self.menu_hint.set_tooltip_text("Track actions")
        actions.append(self.menu_hint)
        content.append(actions)

        # Right-click on the row opens this quick menu containing the three
        # track actions.
        self.quick_popover = Gtk.Popover()
        self.quick_popover.set_parent(self)
        self.quick_popover.add_css_class("track-quick-menu")
        menu_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        menu_box.add_css_class("quick-menu-box")
        for label_text, callback in (
            ("Play", self._on_play),
            ("Add to Queue", self._on_enqueue),
            ("Add to Playlist", self._on_add_to_playlist),
        ):
            item = Gtk.Button(label=label_text)
            item.add_css_class("flat")
            item.add_css_class("quick-menu-item")
            child = item.get_child()
            if child is not None:
                child.set_halign(Gtk.Align.START)
            item.connect(
                "clicked",
                lambda _b, cb=callback: (cb(self), self.close_quick_menu()),
            )
            menu_box.append(item)
        self.quick_popover.set_child(menu_box)

        right_click = Gtk.GestureClick(button=Gdk.BUTTON_SECONDARY)
        right_click.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        right_click.connect("pressed", self._on_right_click)
        self.add_controller(right_click)

    def _on_right_click(
        self,
        _gesture: Gtk.GestureClick,
        _n_press: int,
        x: float,
        y: float,
    ) -> bool:
        if self.track is None:
            return False
        rect = Gdk.Rectangle()
        rect.x, rect.y, rect.width, rect.height = int(x), int(y), 1, 1
        self.quick_popover.set_pointing_to(rect)
        self.quick_popover.popup()
        return True

    def close_quick_menu(self) -> None:
        if self.quick_popover.is_visible():
            self.quick_popover.popdown()

    def bind(self, track: Track, position: int) -> None:
        self.track = track
        self.position = position
        self.indicator.set_number(str(position + 1))
        self.title_label.set_text(track.title)

        meta = track.artist_name or "Unknown artist"
        if track.album_title:
            meta = f"{meta} — {track.album_title}"
        self.meta_label.set_text(meta)

        self.duration_label.set_text(format_duration(track.duration))
        self.set_tooltip_text(
            f"{track.title}\n{track.artist_name} — {track.album_title}\n"
            f"{track.format} — {format_file_size(track.file_size)} — {track.path}"
        )

    def unbind(self) -> None:
        self.close_quick_menu()
        self.track = None
        self._selected = False
        self._updating_selection = True
        self.select_check.set_active(False)
        self._updating_selection = False
        self.remove_css_class("selected")
        self.remove_css_class("now-playing")
        self.indicator.set_state(False, False)

    def set_selection_mode(self, enabled: bool) -> None:
        self.select_check.set_visible(enabled)
        if enabled:
            self.add_css_class("selection-mode")
        else:
            self.remove_css_class("selection-mode")

    def set_selected(self, selected: bool) -> None:
        self._selected = bool(selected)
        if self.select_check.get_active() != self._selected:
            self._updating_selection = True
            self.select_check.set_active(self._selected)
            self._updating_selection = False
        if self._selected:
            self.add_css_class("selected")
        else:
            self.remove_css_class("selected")

    def is_selected(self) -> bool:
        return self._selected

    def _on_check_toggled(self, check: Gtk.CheckButton) -> None:
        if self._updating_selection:
            return
        self._selected = check.get_active()
        if self._selected:
            self.add_css_class("selected")
        else:
            self.remove_css_class("selected")
        if self._on_selection_toggled is not None:
            self._on_selection_toggled(self, self._selected)

    def set_now_playing(self, track_id: int | None, playing: bool) -> None:
        is_current = self.track is not None and self.track.id == track_id
        if is_current:
            self.add_css_class("now-playing")
        else:
            self.remove_css_class("now-playing")

        self.indicator.set_state(is_current, playing)


class TrackListView(Gtk.Box):
    def __init__(
        self,
        on_play_tracks: Callable[[list[Track], int], None],
        on_enqueue: Callable[[Track], None],
        on_add_to_playlist: Callable[[Track], None],
        on_refresh: Callable[[], None],
        on_filter_changed: Callable[[str, str], None],
        on_add_selected_to_playlist: Callable[[list[Track]], None] | None = None,
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.add_css_class("browser-page")
        self.set_margin_top(14)
        self.set_margin_bottom(12)
        self.set_margin_start(16)
        self.set_margin_end(16)

        self._on_play_tracks = on_play_tracks
        self._on_enqueue = on_enqueue
        self._on_add_to_playlist = on_add_to_playlist
        self._on_refresh = on_refresh
        self._on_filter_changed = on_filter_changed
        self._on_add_selected_to_playlist = on_add_selected_to_playlist

        self._tracks: list[Track] = []
        self._current_track_id: int | None = None
        self._playing = False
        self._bound_rows: set[TrackRow] = set()
        self._load_token = 0
        self._selection_mode = False
        self._selected_ids: set[int] = set()
        self._selection_anchor_index: int | None = None
        self._pending_click_shift = False

        self.toolbar = self._build_toolbar()
        self.append(self.toolbar)
        self.append(self._build_selection_bar())
        self.append(self._build_summary())
        self.append(self._build_scan_banner())
        self.append(self._build_list())
        self.append(self._build_empty_state())

    # ------------------------------------------------------------------
    # Construction
    # ------------------------------------------------------------------
    def _build_toolbar(self) -> Gtk.Widget:
        toolbar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)

        self.search_entry = Gtk.SearchEntry(placeholder_text="Search title, artist, album…")
        self.search_entry.set_hexpand(True)
        self.search_entry.connect("search-changed", lambda _e: self._emit_filters())
        toolbar.append(self.search_entry)

        self._sort_keys = ["title", "artist", "album", "duration", "date_added"]
        self.sort_dropdown = Gtk.DropDown.new_from_strings(
            ["Sort: Title", "Sort: Artist", "Sort: Album", "Sort: Duration", "Sort: Date Added"]
        )
        self.sort_dropdown.connect("notify::selected", lambda _d, _p: self._emit_filters())
        toolbar.append(self.sort_dropdown)

        self.select_btn = Gtk.ToggleButton(label="Select")
        self.select_btn.set_tooltip_text("Select multiple tracks")
        self.select_btn.add_css_class("flat")
        self.select_btn.add_css_class("select-toggle")
        self.select_btn.connect("toggled", self._on_select_mode_toggled)
        toolbar.append(self.select_btn)

        self.refresh_btn = Gtk.Button.new_from_icon_name("view-refresh-symbolic")
        self.refresh_btn.set_tooltip_text("Rescan library")
        self.refresh_btn.add_css_class("suggested-action")
        self.refresh_btn.connect("clicked", lambda _b: self._on_refresh())
        toolbar.append(self.refresh_btn)

        return toolbar

    def _build_selection_bar(self) -> Gtk.Widget:
        self.selection_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.selection_bar.add_css_class("selection-bar")
        self.selection_bar.set_visible(False)

        self.selection_count_label = Gtk.Label(label="0 selected", xalign=0.0)
        self.selection_count_label.set_hexpand(True)
        self.selection_count_label.add_css_class("numeric")
        self.selection_bar.append(self.selection_count_label)

        self.select_all_btn = Gtk.Button(label="Select All")
        self.select_all_btn.add_css_class("flat")
        self.select_all_btn.set_tooltip_text("Select every track currently shown")
        self.select_all_btn.connect("clicked", lambda _b: self.select_all_displayed())
        self.selection_bar.append(self.select_all_btn)

        self.deselect_all_btn = Gtk.Button(label="Deselect All")
        self.deselect_all_btn.add_css_class("flat")
        self.deselect_all_btn.set_tooltip_text("Clear the current selection")
        self.deselect_all_btn.connect("clicked", lambda _b: self.deselect_all_displayed())
        self.selection_bar.append(self.deselect_all_btn)

        self.add_to_playlist_btn = Gtk.Button(label="Add to Playlist")
        self.add_to_playlist_btn.add_css_class("suggested-action")
        self.add_to_playlist_btn.set_sensitive(False)
        self.add_to_playlist_btn.connect(
            "clicked", lambda _b: self._add_selected_to_playlist()
        )
        self.selection_bar.append(self.add_to_playlist_btn)
        return self.selection_bar

    def _build_summary(self) -> Gtk.Widget:
        self.summary_label = Gtk.Label(label="No tracks", xalign=0.0)
        self.summary_label.add_css_class("dim-label")
        self.summary_label.add_css_class("numeric")
        return self.summary_label

    def _build_scan_banner(self) -> Gtk.Widget:
        self.scan_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.scan_box.add_css_class("scan-banner")
        self.scan_spinner = Gtk.Spinner()
        self.scan_label = Gtk.Label(xalign=0.0)
        self.scan_label.set_hexpand(True)
        self.scan_box.append(self.scan_spinner)
        self.scan_box.append(self.scan_label)
        self.scan_box.set_visible(False)
        return self.scan_box

    def _build_list(self) -> Gtk.Widget:
        self.store = Gio.ListStore.new(TrackItem)
        self.selection = Gtk.SingleSelection.new(self.store)
        self.selection.set_autoselect(False)
        self.selection.set_can_unselect(True)

        factory = Gtk.SignalListItemFactory()
        factory.connect("setup", self._on_row_setup)
        factory.connect("bind", self._on_row_bind)
        factory.connect("unbind", self._on_row_unbind)

        self.list_view = Gtk.ListView.new(self.selection, factory)
        self.list_view.add_css_class("track-list")
        self.list_view.set_show_separators(False)
        self.list_view.set_single_click_activate(True)
        self.list_view.connect("activate", self._on_row_activated)
        click_observer = Gtk.GestureClick()
        click_observer.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        click_observer.connect("pressed", self._on_list_pointer_pressed)
        click_observer.connect("released", self._on_list_pointer_released)
        self.list_view.add_controller(click_observer)

        self.scroller = Gtk.ScrolledWindow(vexpand=True, hexpand=True)
        self.scroller.set_child(self.list_view)
        return self.scroller

    def _build_empty_state(self) -> Gtk.Widget:
        self.empty_label = Gtk.Label(
            label="No tracks found.\nAdd a music folder in Settings, then press the refresh button.",
            justify=Gtk.Justification.CENTER,
            wrap=True,
        )
        self.empty_label.add_css_class("dim-label")
        self.empty_label.add_css_class("empty-state")
        self.empty_label.set_margin_top(24)
        self.empty_label.set_margin_bottom(24)
        self.empty_label.set_valign(Gtk.Align.CENTER)
        self.empty_label.set_vexpand(True)
        self.empty_label.set_visible(False)
        return self.empty_label

    # ------------------------------------------------------------------
    # Row factory
    # ------------------------------------------------------------------
    def _on_row_setup(self, _factory: Gtk.SignalListItemFactory, item: Gtk.ListItem) -> None:
        item.set_child(
            TrackRow(
                on_play=self._play_row,
                on_enqueue=self._enqueue_row,
                on_add_to_playlist=self._add_row_to_playlist,
                on_selection_toggled=self._on_row_selection_toggled,
            )
        )

    def _on_row_bind(self, _factory: Gtk.SignalListItemFactory, item: Gtk.ListItem) -> None:
        row = item.get_child()
        obj = item.get_item()
        if isinstance(row, TrackRow) and isinstance(obj, TrackItem):
            row.bind(obj.track, item.get_position())
            row.set_selection_mode(self._selection_mode)
            row.set_selected(self._selection_mode and obj.track.id in self._selected_ids)
            row.set_now_playing(self._current_track_id, self._playing)
            self._bound_rows.add(row)

    def _on_row_unbind(self, _factory: Gtk.SignalListItemFactory, item: Gtk.ListItem) -> None:
        row = item.get_child()
        if isinstance(row, TrackRow):
            self._bound_rows.discard(row)
            row.unbind()

    def _play_row(self, row: TrackRow) -> None:
        if row.track is not None and self._tracks:
            self._on_play_tracks(self._tracks, row.position)

    def _enqueue_row(self, row: TrackRow) -> None:
        if row.track is not None:
            self._on_enqueue(row.track)

    def _add_row_to_playlist(self, row: TrackRow) -> None:
        if row.track is not None:
            self._on_add_to_playlist(row.track)

    def _on_row_activated(self, _view: Gtk.ListView, position: int) -> None:
        if not 0 <= position < len(self._tracks):
            return
        if self._selection_mode:
            shift = self._pending_click_shift
            self._pending_click_shift = False
            self._toggle_row_selection(position, shift)
            return
        self._on_play_tracks(self._tracks, position)

    # ------------------------------------------------------------------
    # Selection mode
    # ------------------------------------------------------------------
    def _on_list_pointer_pressed(
        self,
        gesture: Gtk.GestureClick,
        _n_press: int,
        _x: float,
        _y: float,
    ) -> None:
        state = gesture.get_current_event_state()
        self._pending_click_shift = bool(state & Gdk.ModifierType.SHIFT_MASK)

    def _on_list_pointer_released(
        self,
        _gesture: Gtk.GestureClick,
        _n_press: int,
        _x: float,
        _y: float,
    ) -> None:
        # Activation is emitted during the release event; clear the modifier
        # hint on the next idle so later keyboard activations start fresh.
        GLib.idle_add(self._clear_pending_click_shift)

    def _clear_pending_click_shift(self) -> bool:
        self._pending_click_shift = False
        return GLib.SOURCE_REMOVE

    def _on_select_mode_toggled(self, button: Gtk.ToggleButton) -> None:
        self._set_selection_mode(button.get_active())

    def _set_selection_mode(self, enabled: bool) -> None:
        if enabled == self._selection_mode:
            return
        self._selection_mode = enabled
        if not enabled:
            self._selected_ids.clear()
            self._selection_anchor_index = None
        self.select_btn.set_tooltip_text(
            "Exit selection mode" if enabled else "Select multiple tracks"
        )
        self.selection_bar.set_visible(enabled)
        self.select_btn.set_sensitive(bool(self._tracks) or enabled)
        for row in self._bound_rows:
            row.set_selection_mode(enabled)
            row.set_selected(
                enabled
                and row.track is not None
                and row.track.id in self._selected_ids
            )
        self._update_selection_controls()

    def _toggle_row_selection(self, position: int, shift: bool) -> None:
        if not 0 <= position < len(self._tracks):
            return
        anchor = self._selection_anchor_index
        if shift and anchor is not None and 0 <= anchor < len(self._tracks):
            start, end = sorted((anchor, position))
            for index in range(start, end + 1):
                self._selected_ids.add(self._tracks[index].id)
        else:
            track_id = self._tracks[position].id
            if track_id in self._selected_ids:
                self._selected_ids.discard(track_id)
            else:
                self._selected_ids.add(track_id)
            self._selection_anchor_index = position
        self._sync_row_selection()
        self._update_selection_controls()

    def _on_row_selection_toggled(self, row: TrackRow, selected: bool) -> None:
        if row.track is None:
            return
        if selected:
            self._selected_ids.add(row.track.id)
        else:
            self._selected_ids.discard(row.track.id)
        if 0 <= row.position < len(self._tracks):
            self._selection_anchor_index = row.position
        self._update_selection_controls()

    def _sync_row_selection(self) -> None:
        for row in self._bound_rows:
            if row.track is not None:
                row.set_selected(self._selection_mode and row.track.id in self._selected_ids)

    def _update_selection_controls(self) -> None:
        count = len(self.get_selected_tracks())
        self.selection_count_label.set_text(
            f"{count} track{'s' if count != 1 else ''} selected"
        )
        self.select_all_btn.set_sensitive(bool(self._tracks))
        self.deselect_all_btn.set_sensitive(count > 0)
        self.add_to_playlist_btn.set_sensitive(count > 0)

    def _add_selected_to_playlist(self) -> None:
        tracks = self.get_selected_tracks()
        if not tracks or self._on_add_selected_to_playlist is None:
            return
        self._on_add_selected_to_playlist(tracks)

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------
    _LOAD_CHUNK = 32

    def set_tracks(self, tracks: list[Track]) -> None:
        self._tracks = tracks
        # The displayed list changed (search/filter/rescan), so a selection
        # from the previous list must not leak into the new result set.
        self._selected_ids.clear()
        self._selection_anchor_index = None
        self._sync_row_selection()
        # Filling in chunks keeps search/filter changes responsive even when a
        # query returns hundreds of rows. A newer call cancels older fills.
        self._load_token += 1
        token = self._load_token
        self.store.splice(0, self.store.get_n_items(), [])
        self.selection.unselect_all()
        self.scroller.set_visible(bool(tracks))
        self.empty_label.set_visible(not tracks)
        self.summary_label.set_text(
            "No tracks" if not tracks else f"{len(tracks)} track{'s' if len(tracks) != 1 else ''}"
        )
        self.select_btn.set_sensitive(bool(tracks) or self._selection_mode)
        self._update_selection_controls()
        if tracks:
            self._append_track_chunk(token, 0)

    def _append_track_chunk(self, token: int, start: int) -> bool:
        if token != self._load_token:
            return GLib.SOURCE_REMOVE
        if start > 0 and not self.get_mapped():
            GLib.timeout_add(120, self._append_track_chunk, token, start)
            return GLib.SOURCE_REMOVE
        end = min(start + self._LOAD_CHUNK, len(self._tracks))
        items = [TrackItem(track) for track in self._tracks[start:end]]
        self.store.splice(self.store.get_n_items(), 0, items)
        if end < len(self._tracks):
            GLib.timeout_add(40, self._append_track_chunk, token, end)
        return GLib.SOURCE_REMOVE

    def set_current_track(self, track_id: int | None, playing: bool) -> None:
        self._current_track_id = track_id
        self._playing = playing
        for row in self._bound_rows:
            row.set_now_playing(track_id, playing)

    @property
    def selection_mode(self) -> bool:
        return self._selection_mode

    def selected_track_ids(self) -> list[int]:
        return [track.id for track in self._tracks if track.id in self._selected_ids]

    def get_selected_tracks(self) -> list[Track]:
        return [track for track in self._tracks if track.id in self._selected_ids]

    def select_all_displayed(self) -> None:
        if not self._selection_mode:
            return
        self._selected_ids = {track.id for track in self._tracks}
        self._selection_anchor_index = 0 if self._tracks else None
        self._sync_row_selection()
        self._update_selection_controls()

    def deselect_all_displayed(self) -> None:
        self._selected_ids.clear()
        self._selection_anchor_index = None
        self._sync_row_selection()
        self._update_selection_controls()

    def exit_selection_mode(self) -> None:
        if self.select_btn.get_active():
            self.select_btn.set_active(False)
        else:
            self._set_selection_mode(False)

    def set_search_text(self, text: str) -> None:
        self.search_entry.set_text(text)

    def focus_search(self) -> None:
        self.search_entry.grab_focus()

    def clear_search(self) -> None:
        self.search_entry.set_text("")

    def set_scanning_state(self, scanning: bool, message: str = "") -> None:
        self.refresh_btn.set_sensitive(not scanning)
        self.scan_box.set_visible(scanning or bool(message))
        if scanning:
            self.scan_spinner.start()
        else:
            self.scan_spinner.stop()
        self.scan_label.set_text(message)

    def play_enter_animation(self) -> None:
        restart_animation(self.toolbar, "header-enter")

    def _emit_filters(self) -> None:
        search = self.search_entry.get_text()

        sort_idx = self.sort_dropdown.get_selected()
        sort_by = self._sort_keys[sort_idx] if 0 <= sort_idx < len(self._sort_keys) else "title"

        self._on_filter_changed(search, sort_by)
