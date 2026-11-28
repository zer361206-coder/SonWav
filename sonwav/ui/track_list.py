from __future__ import annotations

from typing import Callable

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gio, GLib, GObject, Gtk, Pango

from sonwav.models import Album, Artist, Track
from sonwav.ui.animations import restart_animation
from sonwav.ui.widgets import PlaybackIndicator, flat_icon_button
from sonwav.utils.file_utils import format_file_size
from sonwav.utils.time_utils import format_duration

_INDICATOR_WIDTH = 24
_DURATION_WIDTH = 56
_ACTIONS_WIDTH = 84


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
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.HORIZONTAL)
        self.add_css_class("track-row")

        self.track: Track | None = None
        self.position = 0
        self._now_playing = False
        self._on_play = on_play
        self._on_enqueue = on_enqueue
        self._on_add_to_playlist = on_add_to_playlist

        content = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        content.set_margin_top(7)
        content.set_margin_bottom(7)
        content.set_margin_start(10)
        content.set_margin_end(10)
        self.append(content)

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

        self.play_button = flat_icon_button("media-playback-start-symbolic", "Play from here")
        self.play_button.connect("clicked", lambda _b: self._on_play(self))
        self.queue_button = flat_icon_button("list-add-symbolic", "Add to queue")
        self.queue_button.connect("clicked", lambda _b: self._on_enqueue(self))
        self.playlist_button = flat_icon_button("playlist-symbolic", "Add to playlist")
        self.playlist_button.connect("clicked", lambda _b: self._on_add_to_playlist(self))

        actions.append(self.play_button)
        actions.append(self.queue_button)
        actions.append(self.playlist_button)
        content.append(actions)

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
        self.track = None
        self._now_playing = False
        self.remove_css_class("now-playing")
        self.indicator.set_state(False, False)

    def set_now_playing(self, track_id: int | None, playing: bool) -> None:
        is_current = self.track is not None and self.track.id == track_id
        self._now_playing = is_current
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
        on_filter_changed: Callable[[str, int | None, int | None, str], None],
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

        self._tracks: list[Track] = []
        self._artists: list[Artist] = []
        self._albums: list[Album] = []
        self._suppress_filters = False
        self._current_track_id: int | None = None
        self._playing = False
        self._bound_rows: set[TrackRow] = set()
        self._load_token = 0

        self.toolbar = self._build_toolbar()
        self.append(self.toolbar)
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

        self._artist_model = Gtk.StringList.new(["All Artists"])
        self.artist_dropdown = Gtk.DropDown(model=self._artist_model)
        self.artist_dropdown.set_tooltip_text("Filter by artist")
        self.artist_dropdown.connect("notify::selected", lambda _d, _p: self._emit_filters())
        toolbar.append(self.artist_dropdown)

        self._album_model = Gtk.StringList.new(["All Albums"])
        self.album_dropdown = Gtk.DropDown(model=self._album_model)
        self.album_dropdown.set_tooltip_text("Filter by album")
        self.album_dropdown.connect("notify::selected", lambda _d, _p: self._emit_filters())
        toolbar.append(self.album_dropdown)

        self._sort_keys = ["title", "artist", "album", "duration", "date_added"]
        self.sort_dropdown = Gtk.DropDown.new_from_strings(
            ["Sort: Title", "Sort: Artist", "Sort: Album", "Sort: Duration", "Sort: Date Added"]
        )
        self.sort_dropdown.connect("notify::selected", lambda _d, _p: self._emit_filters())
        toolbar.append(self.sort_dropdown)

        self.refresh_btn = Gtk.Button.new_from_icon_name("view-refresh-symbolic")
        self.refresh_btn.set_tooltip_text("Rescan library")
        self.refresh_btn.add_css_class("suggested-action")
        self.refresh_btn.connect("clicked", lambda _b: self._on_refresh())
        toolbar.append(self.refresh_btn)

        return toolbar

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
            )
        )

    def _on_row_bind(self, _factory: Gtk.SignalListItemFactory, item: Gtk.ListItem) -> None:
        row = item.get_child()
        obj = item.get_item()
        if isinstance(row, TrackRow) and isinstance(obj, TrackItem):
            row.bind(obj.track, item.get_position())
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
        if 0 <= position < len(self._tracks):
            self._on_play_tracks(self._tracks, position)

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------
    _LOAD_CHUNK = 32

    def set_tracks(self, tracks: list[Track]) -> None:
        self._tracks = tracks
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

    def set_filter_options(self, artists: list[Artist], albums: list[Album]) -> None:
        self._suppress_filters = True
        try:
            self._artists = artists
            self._albums = albums
            self.artist_dropdown.set_model(Gtk.StringList.new(["All Artists"] + [a.name for a in artists]))
            self.album_dropdown.set_model(Gtk.StringList.new(["All Albums"] + [al.title for al in albums]))
        finally:
            self._suppress_filters = False

    def select_artist_filter(self, artist_id: int) -> None:
        for idx, artist in enumerate(self._artists, start=1):
            if artist.id == artist_id:
                self.artist_dropdown.set_selected(idx)
                break

    def select_album_filter(self, album_id: int) -> None:
        for idx, album in enumerate(self._albums, start=1):
            if album.id == album_id:
                self.album_dropdown.set_selected(idx)
                break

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
        if self._suppress_filters:
            return
        search = self.search_entry.get_text()

        art_idx = self.artist_dropdown.get_selected()
        artist_id = self._artists[art_idx - 1].id if 0 < art_idx <= len(self._artists) else None

        alb_idx = self.album_dropdown.get_selected()
        album_id = self._albums[alb_idx - 1].id if 0 < alb_idx <= len(self._albums) else None

        sort_idx = self.sort_dropdown.get_selected()
        sort_by = self._sort_keys[sort_idx] if 0 <= sort_idx < len(self._sort_keys) else "title"

        self._on_filter_changed(search, artist_id, album_id, sort_by)
