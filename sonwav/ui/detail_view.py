from __future__ import annotations

from pathlib import Path
from typing import Callable

import gi

gi.require_version("Gdk", "4.0")
gi.require_version("Gtk", "4.0")
from gi.repository import Gdk, Gio, GLib, Gtk, Pango

from sonwav.database.db import Database
from sonwav.models import Album, Artist, Track
from sonwav.ui.animations import restart_animation
from sonwav.ui.track_list import TrackItem, TrackRow
from sonwav.ui.widgets import CoverArt
from sonwav.utils.time_utils import format_duration

_ALBUM_SORTS: tuple[tuple[str, str], ...] = (
    ("track_number", "Track Number"),
    ("title", "Title"),
    ("artist", "Artist"),
    ("duration", "Duration"),
    ("date_added", "Date Added"),
)
_ARTIST_SORTS: tuple[tuple[str, str], ...] = (
    ("title", "Title"),
    ("album", "Album"),
    ("release_year", "Release Year"),
    ("duration", "Duration"),
    ("date_added", "Date Added"),
)


class CollectionDetailView(Gtk.Box):
    """Dedicated Album or Artist page with breadcrumb, sorting and back."""

    _LOAD_CHUNK = 32

    def __init__(
        self,
        db: Database,
        kind: str,
        *,
        on_back: Callable[[], None],
        on_play_tracks: Callable[[list[Track], int], None],
        on_enqueue: Callable[[Track], None],
        on_add_to_playlist: Callable[[Track], None],
        on_add_selected_to_playlist: Callable[[list[Track]], None] | None = None,
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        self.add_css_class("browser-page")
        self.set_margin_top(14)
        self.set_margin_bottom(12)
        self.set_margin_start(16)
        self.set_margin_end(16)

        self.db = db
        self.kind = kind
        self._on_back = on_back
        self._on_play_tracks = on_play_tracks
        self._on_enqueue = on_enqueue
        self._on_add_to_playlist = on_add_to_playlist
        self._on_add_selected_to_playlist = on_add_selected_to_playlist

        self._sort_options = _ALBUM_SORTS if kind == "album" else _ARTIST_SORTS
        self._sort_key = self._sort_options[0][0]
        self._entity_id: int | None = None
        self._tracks: list[Track] = []
        self._bound_rows: set[TrackRow] = set()
        self._current_track_id: int | None = None
        self._playing = False
        self._load_token = 0
        self._updating_sort = False
        self._selection_mode = False
        self._selected_ids: set[int] = set()
        self._selection_anchor_index: int | None = None
        self._pending_click_shift = False

        self.header = self._build_nav_row()
        self.append(self.header)
        self.append(self._build_selection_bar())
        self.append(self._build_hero())
        self.append(self._build_list())
        self.append(self._build_empty_state())

    # ------------------------------------------------------------------
    # Construction
    # ------------------------------------------------------------------
    @property
    def _root_label(self) -> str:
        return "Albums" if self.kind == "album" else "Artists"

    def _build_nav_row(self) -> Gtk.Widget:
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        row.set_valign(Gtk.Align.CENTER)

        self.back_btn = Gtk.Button(label="Back")
        self.back_btn.set_icon_name("go-previous-symbolic")
        self.back_btn.set_tooltip_text(f"Back to {self._root_label}")
        self.back_btn.add_css_class("flat")
        self.back_btn.connect("clicked", lambda _b: self._on_back())
        row.append(self.back_btn)

        self.crumb_root = Gtk.Button(label=self._root_label)
        self.crumb_root.add_css_class("flat")
        self.crumb_root.add_css_class("crumb-button")
        self.crumb_root.set_tooltip_text(f"Back to {self._root_label}")
        self.crumb_root.connect("clicked", lambda _b: self._on_back())
        row.append(self.crumb_root)

        sep = Gtk.Label(label="/")
        sep.add_css_class("dim-label")
        row.append(sep)

        self.crumb_current = Gtk.Label(label="", xalign=0.0)
        self.crumb_current.add_css_class("crumb-current")
        self.crumb_current.set_ellipsize(Pango.EllipsizeMode.END)
        self.crumb_current.set_max_width_chars(34)
        row.append(self.crumb_current)

        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        row.append(spacer)

        self.select_btn = Gtk.ToggleButton(label="Select")
        self.select_btn.set_tooltip_text("Select multiple tracks")
        self.select_btn.add_css_class("flat")
        self.select_btn.add_css_class("select-toggle")
        self.select_btn.set_valign(Gtk.Align.CENTER)
        self.select_btn.connect("toggled", self._on_select_mode_toggled)
        row.append(self.select_btn)

        labels = [f"Sort: {label}" for _key, label in self._sort_options]
        self.sort_dropdown = Gtk.DropDown.new_from_strings(labels)
        self.sort_dropdown.set_tooltip_text("Sort tracks on this page")
        self.sort_dropdown.set_valign(Gtk.Align.CENTER)
        self.sort_dropdown.connect("notify::selected", self._on_sort_changed)
        row.append(self.sort_dropdown)
        return row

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

    def _build_hero(self) -> Gtk.Widget:
        hero = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=16)
        hero.add_css_class("detail-hero")

        self.cover = CoverArt(112, css_class="detail-cover")
        if self.kind == "artist":
            self.cover.set_icon("avatar-default-symbolic")
        else:
            self.cover.set_icon("media-optical-symbolic")
        hero.append(self.cover)

        text_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        text_box.set_valign(Gtk.Align.CENTER)
        text_box.set_hexpand(True)

        self.kind_label = Gtk.Label(label=self.kind.upper(), xalign=0.0)
        self.kind_label.add_css_class("detail-eyebrow")
        text_box.append(self.kind_label)

        self.title_label = Gtk.Label(label="", xalign=0.0)
        self.title_label.add_css_class("detail-title")
        self.title_label.set_wrap(True)
        self.title_label.set_ellipsize(Pango.EllipsizeMode.END)
        self.title_label.set_max_width_chars(48)
        text_box.append(self.title_label)

        self.meta_label = Gtk.Label(label="", xalign=0.0)
        self.meta_label.add_css_class("detail-meta")
        self.meta_label.set_wrap(True)
        text_box.append(self.meta_label)
        hero.append(text_box)
        return hero

    def _build_list(self) -> Gtk.Widget:
        self.store = Gio.ListStore.new(TrackItem)
        self.selection = Gtk.NoSelection.new(self.store)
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
            label="No tracks found on this page.",
            justify=Gtk.Justification.CENTER,
            wrap=True,
        )
        self.empty_label.add_css_class("dim-label")
        self.empty_label.add_css_class("empty-state")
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
    def open(self, entity_id: int) -> bool:
        self._entity_id = entity_id
        self.exit_selection_mode()
        self._updating_sort = True
        try:
            self.sort_dropdown.set_selected(0)
        finally:
            self._updating_sort = False
        self._sort_key = self._sort_options[0][0]
        return self.refresh()

    @property
    def entity_id(self) -> int | None:
        return self._entity_id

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

    def refresh(self) -> bool:
        if self._entity_id is None:
            return False
        if self.kind == "album":
            entity: Album | Artist | None = self.db.get_album(self._entity_id)
        else:
            entity = self.db.get_artist(self._entity_id)
        if entity is None:
            self._tracks = []
            self._selected_ids.clear()
            self._selection_anchor_index = None
            self.store.splice(0, self.store.get_n_items(), [])
            self.scroller.set_visible(False)
            self._update_selection_controls()
            self.empty_label.set_text(
                "This album is no longer in the library."
                if self.kind == "album"
                else "This artist is no longer in the library."
            )
            self.empty_label.set_visible(True)
            return False

        self._render_entity(entity)
        if self.kind == "album":
            tracks = self.db.get_tracks(album_id=self._entity_id, sort_by=self._sort_key)
        else:
            tracks = self.db.get_tracks(artist_id=self._entity_id, sort_by=self._sort_key)
        self._set_tracks(tracks)
        return True

    def _render_entity(self, entity: Album | Artist) -> None:
        if self.kind == "album":
            assert isinstance(entity, Album)
            title = entity.title.strip() or "Unknown Album"
            artist = entity.artist_name.strip() or "Unknown Artist"
            parts = [artist]
            if entity.year.strip():
                parts.append(entity.year.strip())
            parts.append(f"{entity.track_count} track{'s' if entity.track_count != 1 else ''}")
            if entity.duration > 0:
                parts.append(format_duration(entity.duration))
            self.title_label.set_text(title)
            self.crumb_current.set_text(title)
            self.meta_label.set_text(" — ".join(parts))
            self._render_cover(entity.cover_path, "media-optical-symbolic")
        else:
            assert isinstance(entity, Artist)
            name = entity.name.strip() or "Unknown Artist"
            self.title_label.set_text(name)
            self.crumb_current.set_text(name)
            parts = [
                f"{entity.album_count} album{'s' if entity.album_count != 1 else ''}",
                f"{entity.track_count} track{'s' if entity.track_count != 1 else ''}",
            ]
            if entity.duration > 0:
                parts.append(format_duration(entity.duration))
            self.meta_label.set_text(" — ".join(parts))
            self._render_cover(None, "avatar-default-symbolic")

    def _render_cover(self, cover_path: str | None, fallback_icon: str) -> None:
        if cover_path and Path(cover_path).is_file():
            self.cover.set_from_file(cover_path)
        else:
            self.cover.set_icon(fallback_icon)

    def _set_tracks(self, tracks: list[Track]) -> None:
        self._tracks = tracks
        self._selected_ids.clear()
        self._selection_anchor_index = None
        self._sync_row_selection()
        self._load_token += 1
        token = self._load_token
        self.store.splice(0, self.store.get_n_items(), [])
        self.scroller.set_visible(bool(tracks))
        self.empty_label.set_visible(not tracks)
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

    def _on_sort_changed(self, dropdown: Gtk.DropDown, _pspec: object) -> None:
        if self._updating_sort:
            return
        selected = dropdown.get_selected()
        if 0 <= selected < len(self._sort_options):
            self._sort_key = self._sort_options[selected][0]
            if self._entity_id is not None:
                self.refresh()

    def set_current_track(self, track_id: int | None, playing: bool) -> None:
        self._current_track_id = track_id
        self._playing = playing
        for row in self._bound_rows:
            row.set_now_playing(track_id, playing)

    def play_enter_animation(self) -> None:
        restart_animation(self.header, "header-enter")
