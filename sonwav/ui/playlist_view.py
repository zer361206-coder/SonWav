from __future__ import annotations

from typing import Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, GObject, Gtk, Pango

from sonwav.models import Playlist, Track
from sonwav.services.playlist_service import PlaylistService
from sonwav.services.queue_service import QueueService
from sonwav.ui.animations import restart_animation
from sonwav.ui.widgets import PlaybackIndicator, action_row, flat_icon_button
from sonwav.utils.time_utils import format_duration


class QueueItem(GObject.Object):
    def __init__(self, track: Track, position: int) -> None:
        super().__init__()
        self.track = track
        self.position = position


class QueueRow(Adw.ActionRow):
    """One virtualized, animated row in the playback queue."""

    def __init__(
        self,
        on_play: Callable[[int], None],
        on_remove: Callable[[int], None],
    ) -> None:
        super().__init__()
        self.set_use_markup(False)
        self.set_title_lines(1)
        self.set_subtitle_lines(1)
        self.add_css_class("queue-row")
        # A known row height lets the virtualized list create only the rows
        # that actually fit on screen instead of guessing and over-building.
        self.set_size_request(-1, 56)

        self.track: Track | None = None
        self.position = 0
        self._on_play = on_play
        self._on_remove = on_remove

        self.indicator = PlaybackIndicator()
        self.add_prefix(self.indicator)

        play_btn = flat_icon_button("media-playback-start-symbolic", "Play this track")
        play_btn.connect("clicked", lambda _b: self._on_play(self.position))
        remove_btn = flat_icon_button("user-trash-symbolic", "Remove from queue")
        remove_btn.connect("clicked", lambda _b: self._on_remove(self.position))
        self.add_suffix(play_btn)
        self.add_suffix(remove_btn)

    def bind(self, item: QueueItem) -> None:
        self.track = item.track
        self.position = item.position
        self.indicator.set_number(str(self.position + 1))
        self.set_title(item.track.title)
        self.set_subtitle(
            f"{item.track.artist_name} — {item.track.album_title} "
            f"({format_duration(item.track.duration)})"
        )

    def unbind(self) -> None:
        self.track = None
        self.remove_css_class("now-playing")
        self.indicator.set_state(False, False)

    def set_now_playing(self, index: int, playing: bool) -> None:
        is_current = self.position == index
        self.indicator.set_state(is_current, playing)
        if is_current:
            self.add_css_class("now-playing")
        else:
            self.remove_css_class("now-playing")


class QueueView(Gtk.Box):
    def __init__(
        self,
        queue_service: QueueService,
        on_play_index: Callable[[int], None],
        on_queue_changed: Callable[[], None],
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        self.add_css_class("browser-page")
        self.set_margin_top(14)
        self.set_margin_bottom(12)
        self.set_margin_start(16)
        self.set_margin_end(16)

        self.queue_service = queue_service
        self._on_play_index = on_play_index
        self._on_queue_changed = on_queue_changed
        self._bound_rows: set[QueueRow] = set()
        self._current_index = -1
        self._playing = False
        self._dirty = True
        self._loaded_ids: list[int] = []
        self._load_token = 0

        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        header.add_css_class("page-header")
        title = Gtk.Label(label="Playback Queue", xalign=0.0)
        title.add_css_class("title-2")
        title.set_hexpand(True)
        clear_btn = Gtk.Button(label="Clear Queue")
        clear_btn.set_icon_name("edit-clear-all-symbolic")
        clear_btn.set_tooltip_text("Clear queue")
        clear_btn.add_css_class("flat")
        clear_btn.connect("clicked", self._on_clear_clicked)
        header.append(title)
        header.append(clear_btn)
        self.header = header
        self.append(header)

        # A virtualized list keeps opening a large queue instant: only the
        # visible rows are built instead of every track in the library.
        self._store = Gio.ListStore.new(QueueItem)
        self._selection = Gtk.NoSelection.new(self._store)
        factory = Gtk.SignalListItemFactory()
        factory.connect("setup", self._on_row_setup)
        factory.connect("bind", self._on_row_bind)
        factory.connect("unbind", self._on_row_unbind)

        self.list_view = Gtk.ListView.new(self._selection, factory)
        self.list_view.add_css_class("queue-list")
        self.list_view.set_show_separators(False)
        self.list_view.set_single_click_activate(True)
        self.list_view.connect("activate", self._on_row_activated)

        self.scroller = Gtk.ScrolledWindow(vexpand=True)
        self.scroller.set_child(self.list_view)
        self.append(self.scroller)

        self.empty_label = Gtk.Label(
            label="Queue is empty.\nPlay a track or add tracks to the queue.",
            justify=Gtk.Justification.CENTER,
            wrap=True,
        )
        self.empty_label.add_css_class("dim-label")
        self.empty_label.add_css_class("empty-state")
        self.empty_label.set_vexpand(True)
        self.empty_label.set_valign(Gtk.Align.CENTER)
        self.empty_label.set_visible(False)
        self.append(self.empty_label)

    # ------------------------------------------------------------------
    # Row factory
    # ------------------------------------------------------------------
    def _on_row_setup(
        self,
        _factory: Gtk.SignalListItemFactory,
        item: Gtk.ListItem,
    ) -> None:
        item.set_child(QueueRow(self._on_play_index, self._remove_at))

    def _on_row_bind(
        self,
        _factory: Gtk.SignalListItemFactory,
        item: Gtk.ListItem,
    ) -> None:
        row = item.get_child()
        obj = item.get_item()
        if isinstance(row, QueueRow) and isinstance(obj, QueueItem):
            row.bind(obj)
            row.set_now_playing(self._current_index, self._playing)
            self._bound_rows.add(row)

    def _on_row_unbind(
        self,
        _factory: Gtk.SignalListItemFactory,
        item: Gtk.ListItem,
    ) -> None:
        row = item.get_child()
        if isinstance(row, QueueRow):
            self._bound_rows.discard(row)
            row.unbind()

    def _on_row_activated(self, _view: Gtk.ListView, position: int) -> None:
        track_index = self.queue_service.track_index_at_display(position)
        if track_index is not None:
            self._on_play_index(track_index)

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------
    def mark_dirty(self) -> None:
        """Rebuild lazily; starting playback must not block on queue rows."""

        self._dirty = True

    def ensure_loaded(self) -> None:
        if self._dirty:
            self.refresh()

    def refresh_if_visible(self) -> None:
        if self.get_mapped():
            self.refresh()
        else:
            self._dirty = True

    def refresh(self) -> None:
        self._dirty = False
        tracks = self.queue_service.get_display_tracks()
        ids = [track.id for track in tracks]
        self._current_index = self.queue_service.get_current_display_position()
        if ids != self._loaded_ids:
            self._loaded_ids = ids
            self._load_token += 1
            token = self._load_token
            self._store.splice(0, self._store.get_n_items(), [])
            self.scroller.set_visible(bool(tracks))
            self.empty_label.set_visible(not tracks)
            if tracks:
                self._append_queue_chunk(token, tracks, 0)
        else:
            self.scroller.set_visible(bool(tracks))
            self.empty_label.set_visible(not tracks)
        for row in self._bound_rows:
            row.set_now_playing(self._current_index, self._playing)

    _LOAD_CHUNK = 32

    def _append_queue_chunk(self, token: int, tracks: list[Track], start: int) -> bool:
        # Appending a screenful at a time keeps the first paint quick; the rest
        # fills in on idle frames instead of freezing the page for ~300 ms.
        if token != self._load_token:
            return GLib.SOURCE_REMOVE
        if start > 0 and not self.get_mapped():
            # Do not build off-screen rows while another page is showing.
            GLib.timeout_add(120, self._append_queue_chunk, token, tracks, start)
            return GLib.SOURCE_REMOVE
        end = min(start + self._LOAD_CHUNK, len(tracks))
        items = [QueueItem(track, index) for index, track in enumerate(tracks[start:end], start)]
        self._store.splice(self._store.get_n_items(), 0, items)
        if end < len(tracks):
            GLib.timeout_add(40, self._append_queue_chunk, token, tracks, end)
        return GLib.SOURCE_REMOVE

    def set_current_index(self, index: int, playing: bool | None = None) -> None:
        if playing is not None:
            self._playing = playing
        self._current_index = index
        for row in self._bound_rows:
            row.set_now_playing(index, self._playing)

    def play_enter_animation(self) -> None:
        restart_animation(self.header, "header-enter")

    def _remove_at(self, idx: int) -> None:
        self.queue_service.remove_display_at(idx)
        self.refresh()
        self._on_queue_changed()

    def _on_clear_clicked(self, _btn: Gtk.Button) -> None:
        self.queue_service.clear()
        self.refresh()
        self._on_queue_changed()


class PlaylistsView(Gtk.Box):
    def __init__(
        self,
        playlist_service: PlaylistService,
        on_play_tracks: Callable[[list[Track], int], None],
        on_toast: Callable[[str], None],
        get_parent_window: Callable[[], Gtk.Window | None],
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        self.add_css_class("browser-page")
        self.set_margin_top(14)
        self.set_margin_bottom(12)
        self.set_margin_start(16)
        self.set_margin_end(16)

        self.playlist_service = playlist_service
        self._on_play_tracks = on_play_tracks
        self._on_toast = on_toast
        self._get_parent_window = get_parent_window
        self._selected_playlist: Playlist | None = None
        self._current_tracks: list[Track] = []
        self._track_rows: list[tuple[Adw.ActionRow, PlaybackIndicator, int]] = []
        self._current_track_id: int | None = None
        self._playing = False

        self.append(self._build_playlist_panel())
        self.append(self._build_track_panel())

    # ------------------------------------------------------------------
    # Construction
    # ------------------------------------------------------------------
    def _build_playlist_panel(self) -> Gtk.Widget:
        left_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        left_box.set_size_request(190, -1)

        left_hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        lbl = Gtk.Label(label="Playlists", xalign=0.0)
        lbl.add_css_class("title-3")
        lbl.set_hexpand(True)
        new_btn = Gtk.Button(icon_name="list-add-symbolic")
        new_btn.set_tooltip_text("Create Playlist")
        new_btn.connect("clicked", lambda _b: self._prompt_create_playlist())
        left_hdr.append(lbl)
        left_hdr.append(new_btn)
        left_box.append(left_hdr)

        self.playlist_list = Gtk.ListBox()
        self.playlist_list.add_css_class("boxed-list")
        self.playlist_list.connect("row-selected", self._on_playlist_selected)
        pl_scroller = Gtk.ScrolledWindow(vexpand=True)
        pl_scroller.set_child(self.playlist_list)
        left_box.append(pl_scroller)
        self.left_panel = left_box
        return left_box

    def _build_track_panel(self) -> Gtk.Widget:
        right_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        right_box.set_hexpand(True)
        right_box.set_vexpand(True)

        right_hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.selected_title = Gtk.Label(label="Select a playlist", xalign=0.0)
        self.selected_title.add_css_class("title-3")
        self.selected_title.set_hexpand(True)
        self.selected_title.set_ellipsize(Pango.EllipsizeMode.END)
        self.selected_title.set_max_width_chars(28)

        self.play_all_btn = Gtk.Button.new_from_icon_name("media-playback-start-symbolic")
        self.play_all_btn.set_tooltip_text("Play all")
        self.play_all_btn.add_css_class("suggested-action")
        self.play_all_btn.set_sensitive(False)
        self.play_all_btn.connect("clicked", self._on_play_all)

        self.rename_btn = Gtk.Button.new_from_icon_name("document-edit-symbolic")
        self.rename_btn.set_tooltip_text("Rename playlist")
        self.rename_btn.add_css_class("flat")
        self.rename_btn.set_sensitive(False)
        self.rename_btn.connect("clicked", lambda _b: self._prompt_rename_playlist())

        self.delete_btn = Gtk.Button.new_from_icon_name("user-trash-symbolic")
        self.delete_btn.set_tooltip_text("Delete playlist")
        self.delete_btn.add_css_class("destructive-action")
        self.delete_btn.set_sensitive(False)
        self.delete_btn.connect("clicked", lambda _b: self._confirm_delete_playlist())

        right_hdr.append(self.selected_title)
        right_hdr.append(self.play_all_btn)
        right_hdr.append(self.rename_btn)
        right_hdr.append(self.delete_btn)
        right_box.append(right_hdr)

        self.track_list = Gtk.ListBox()
        self.track_list.set_selection_mode(Gtk.SelectionMode.NONE)
        self.track_list.add_css_class("boxed-list")
        tr_scroller = Gtk.ScrolledWindow(vexpand=True)
        tr_scroller.set_child(self.track_list)
        right_box.append(tr_scroller)
        return right_box

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------
    def refresh(self) -> None:
        selected_id = self._selected_playlist.id if self._selected_playlist else None
        while child := self.playlist_list.get_first_child():
            self.playlist_list.remove(child)

        playlists = self.playlist_service.get_playlists()
        row_to_select: Gtk.ListBoxRow | None = None
        for playlist in playlists:
            row = action_row(playlist.name, f"{playlist.track_count} tracks")
            row._playlist = playlist  # type: ignore[attr-defined]
            row.add_css_class("playlist-row")
            row.add_prefix(Gtk.Image.new_from_icon_name("playlist-symbolic"))
            self.playlist_list.append(row)
            if selected_id == playlist.id:
                row_to_select = row

        if row_to_select is not None:
            self.playlist_list.select_row(row_to_select)
        elif not playlists:
            self._selected_playlist = None
            self.playlist_list.append(
                action_row("No playlists yet", "Use the + button to create one.")
            )
            self._refresh_tracks()
        elif self._selected_playlist is None:
            self._refresh_tracks()

    def set_current_track(self, track_id: int | None, playing: bool) -> None:
        self._current_track_id = track_id
        self._playing = playing
        for row, indicator, row_track_id in self._track_rows:
            is_current = row_track_id == track_id
            indicator.set_state(is_current, playing)
            if is_current:
                row.add_css_class("now-playing")
            else:
                row.remove_css_class("now-playing")

    def play_enter_animation(self) -> None:
        restart_animation(self.selected_title, "header-enter")

    # ------------------------------------------------------------------
    # Selection and rows
    # ------------------------------------------------------------------
    def _on_playlist_selected(self, _lb: Gtk.ListBox, row: Gtk.ListBoxRow | None) -> None:
        self._selected_playlist = getattr(row, "_playlist", None) if row else None
        restart_animation(self.selected_title, "track-change")
        self._refresh_tracks()

    def _refresh_tracks(self) -> None:
        while child := self.track_list.get_first_child():
            self.track_list.remove(child)
        self._track_rows.clear()

        playlist = self._selected_playlist
        has_playlist = playlist is not None
        self.rename_btn.set_sensitive(has_playlist)
        self.delete_btn.set_sensitive(has_playlist)

        if playlist is None:
            self.selected_title.set_text("Select a playlist")
            self.play_all_btn.set_sensitive(False)
            self._current_tracks = []
            self.track_list.append(
                action_row("No playlist selected", "Choose a playlist on the left.")
            )
            return

        self.selected_title.set_text(playlist.name)
        tracks = self.playlist_service.get_tracks(playlist.id)
        self._current_tracks = tracks
        self.play_all_btn.set_sensitive(len(tracks) > 0)

        if not tracks:
            self.track_list.append(action_row("No tracks in this playlist"))
            return

        for idx, track in enumerate(tracks):
            indicator = PlaybackIndicator(str(idx + 1))
            row = action_row(
                track.title,
                f"{track.artist_name} — {track.album_title} ({format_duration(track.duration)})",
            )
            row.add_css_class("playlist-track-row")
            row.add_prefix(indicator)

            play_btn = flat_icon_button("media-playback-start-symbolic", "Play from here")
            play_btn.connect("clicked", lambda _b, i=idx: self._on_play_tracks(self._current_tracks, i))

            remove_btn = flat_icon_button("user-trash-symbolic", "Remove from playlist")
            remove_btn.connect("clicked", lambda _b, i=idx: self._remove_track(i))

            row.add_suffix(play_btn)
            row.add_suffix(remove_btn)
            self.track_list.append(row)
            self._track_rows.append((row, indicator, track.id))

        self.set_current_track(self._current_track_id, self._playing)

    # ------------------------------------------------------------------
    # Actions
    # ------------------------------------------------------------------
    def _on_play_all(self, _btn: Gtk.Button) -> None:
        if self._current_tracks:
            self._on_play_tracks(self._current_tracks, 0)

    def _remove_track(self, idx: int) -> None:
        if self._selected_playlist:
            self.playlist_service.remove_track_at(self._selected_playlist.id, idx)
            self.refresh()

    def _prompt_create_playlist(self) -> None:
        self._prompt_name_dialog(
            heading="Create Playlist",
            initial="",
            confirm_label="Create",
            on_confirm=self._create_playlist,
        )

    def _prompt_rename_playlist(self) -> None:
        if not self._selected_playlist:
            return
        pl_id = self._selected_playlist.id
        self._prompt_name_dialog(
            heading="Rename Playlist",
            initial=self._selected_playlist.name,
            confirm_label="Rename",
            on_confirm=lambda name: self._rename_playlist(pl_id, name),
        )

    def _prompt_name_dialog(
        self,
        heading: str,
        initial: str,
        confirm_label: str,
        on_confirm: Callable[[str], None],
    ) -> None:
        dialog = Adw.MessageDialog(transient_for=self._get_parent_window(), heading=heading)
        entry = Gtk.Entry(text=initial, placeholder_text="Playlist name")
        dialog.set_extra_child(entry)
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("confirm", confirm_label)
        dialog.set_response_appearance("confirm", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("confirm")

        def on_resp(_dlg: Adw.MessageDialog, resp: str) -> None:
            if resp == "confirm":
                name = entry.get_text().strip()
                if name:
                    on_confirm(name)

        dialog.connect("response", on_resp)
        dialog.present()

    def _create_playlist(self, name: str) -> None:
        try:
            self.playlist_service.create_playlist(name)
            self.refresh()
            self._on_toast(f"Playlist '{name}' created.")
        except Exception:
            self._on_toast("A playlist with that name already exists.")

    def _rename_playlist(self, pl_id: int, new_name: str) -> None:
        try:
            self.playlist_service.rename_playlist(pl_id, new_name)
            self.refresh()
            self._on_toast("Playlist renamed.")
        except Exception:
            self._on_toast("Could not rename playlist (name may already exist).")

    def _confirm_delete_playlist(self) -> None:
        if not self._selected_playlist:
            return
        playlist = self._selected_playlist
        dialog = Adw.MessageDialog(
            transient_for=self._get_parent_window(),
            heading="Delete playlist?",
            body=f"Playlist '{playlist.name}' will be removed. Your music files will not be deleted.",
        )
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("delete", "Delete")
        dialog.set_response_appearance("delete", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("cancel")

        def on_resp(_dlg: Adw.MessageDialog, resp: str) -> None:
            if resp == "delete":
                self.playlist_service.delete_playlist(playlist.id)
                self._selected_playlist = None
                self.refresh()
                self._on_toast(f"Deleted playlist '{playlist.name}'.")

        dialog.connect("response", on_resp)
        dialog.present()
