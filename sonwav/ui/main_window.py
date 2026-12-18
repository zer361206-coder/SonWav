from __future__ import annotations

import logging
from pathlib import Path
from typing import Callable

import gi

gi.require_version("Gdk", "4.0")
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, GLib, GObject, Gtk, Pango

from sonwav.config import APP_NAME, AppConfig
from sonwav.database.db import Database
from sonwav.models import Album, Artist, Track
from sonwav.services.library_scanner import LibraryScanner, ScanProgress
from sonwav.services.lyrics_service import LyricsService
from sonwav.services.playback_service import PlaybackService, PlaybackState
from sonwav.services.playback_state_service import PlaybackStateService, RestoreResult
from sonwav.services.playlist_service import PlaylistService
from sonwav.services.queue_service import QueueService
from sonwav.ui.animations import restart_animation
from sonwav.ui.detail_view import CollectionDetailView
from sonwav.ui.now_playing_bar import NowPlayingBar
from sonwav.ui.now_playing_view import NowPlayingView
from sonwav.ui.playlist_view import PlaylistsView, QueueView
from sonwav.ui.settings_view import SettingsView
from sonwav.ui.sidebar import Sidebar
from sonwav.ui.track_list import TrackListView
from sonwav.ui.widgets import CoverArt, action_row

logger = logging.getLogger(__name__)

_LOADING_PHASE1_MS = 3400
_LOADING_PHASE2_MS = 2400
_ALBUM_BROWSER_SORTS: tuple[tuple[str, str], ...] = (
    ("title", "Title"),
    ("artist", "Artist"),
    ("duration", "Duration"),
    ("date_added", "Date Added"),
)
_ARTIST_BROWSER_SORTS: tuple[tuple[str, str], ...] = (
    ("title", "Title"),
    ("artist", "Artist"),
    ("duration", "Duration"),
    ("date_added", "Date Added"),
)


def _breakpoint_bool(value: bool) -> GObject.Value:
    result = GObject.Value()
    result.init(GObject.TYPE_BOOLEAN)
    result.set_boolean(value)
    return result


def _breakpoint_int(value: int) -> GObject.Value:
    result = GObject.Value()
    result.init(GObject.TYPE_INT)
    result.set_int(value)
    return result


def _breakpoint_orientation(value: Gtk.Orientation) -> GObject.Value:
    return GObject.Value(Gtk.Orientation.__gtype__, value)


def _breakpoint_ellipsize(value: object) -> GObject.Value:
    return GObject.Value(Pango.EllipsizeMode.__gtype__, value)




class MainWindow(Adw.ApplicationWindow):
    def __init__(
        self,
        application: Adw.Application,
        db: Database,
        config: AppConfig,
        scanner: LibraryScanner,
        queue_service: QueueService,
        playlist_service: PlaylistService,
        playback_service: PlaybackService,
        on_theme_changed: Callable[[str], None],
        on_quit_requested: Callable[[], None],
    ) -> None:
        super().__init__(application=application, title=APP_NAME)
        self.set_default_size(1060, 680)
        self.set_size_request(620, 440)

        self.db = db
        self.config = config
        self.scanner = scanner
        self.queue_service = queue_service
        self.playlist_service = playlist_service
        self.playback = playback_service
        self._on_quit_requested = on_quit_requested
        self.lyrics_service = LyricsService()
        self._fullscreen_active = False
        self._size_poll_source: int | None = None
        self._loading_source: int | None = None
        self._loading_phase = 0
        self._playback_state_ready = False

        self._search_text = ""
        self._sort_by = "title"
        self._album_sort_by = "title"
        self._artist_sort_by = "title"
        self._browser_sort_guard = False
        self.playback_state = PlaybackStateService(
            db, queue_service, playback_service
        )

        self.toast_overlay = Adw.ToastOverlay()
        root_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)

        # HeaderBar
        header = Adw.HeaderBar()
        window_title = Adw.WindowTitle(title=APP_NAME, subtitle="Offline music player")
        window_title.add_css_class("window-title")
        header.set_title_widget(window_title)

        self.sidebar_toggle = Gtk.ToggleButton(active=True)
        # Adwaita ships only the "show sidebar" glyph; the old
        # "sidebar-hide-symbolic" name does not exist and rendered as a
        # broken-image placeholder in the header bar.
        self.sidebar_toggle.set_icon_name("sidebar-show-symbolic")
        self.sidebar_toggle.set_tooltip_text("Hide sidebar (F9)")
        self.sidebar_toggle.connect("toggled", self._on_toggle_sidebar)
        header.pack_start(self.sidebar_toggle)

        quit_btn = Gtk.Button(icon_name="application-exit-symbolic")
        quit_btn.set_tooltip_text("Quit SonWav")
        quit_btn.connect("clicked", lambda _b: self._on_quit_requested())
        header.pack_end(quit_btn)
        root_box.append(header)

        # Tengah: Sidebar + Stack Konten
        middle_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        middle_box.set_vexpand(True)

        self.sidebar = Sidebar(on_navigate=self._navigate_to)
        sidebar_container = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        sidebar_container.append(self.sidebar)

        self.sidebar_revealer = Gtk.Revealer()
        self.sidebar_revealer.set_transition_type(Gtk.RevealerTransitionType.SLIDE_RIGHT)
        self.sidebar_revealer.set_transition_duration(220)
        self.sidebar_revealer.set_child(sidebar_container)
        self.sidebar_revealer.set_reveal_child(True)
        middle_box.append(self.sidebar_revealer)

        self.stack = Gtk.Stack()
        self.stack.set_hexpand(True)
        self.stack.set_vexpand(True)
        # Snapshotting two large list pages during a slide is the main source of
        # navigation jank. Pages appear at once and their small header fades in.
        self.stack.set_transition_type(Gtk.StackTransitionType.NONE)

        self.track_list_view = TrackListView(
            on_play_tracks=self._play_tracks,
            on_enqueue=self._enqueue_track,
            on_add_to_playlist=self._open_add_to_playlist_dialog,
            on_refresh=self.start_library_scan,
            on_filter_changed=self._on_filters_changed,
            on_add_selected_to_playlist=self._open_batch_add_to_playlist_dialog,
        )
        self.stack.add_named(self.track_list_view, "library")

        self.albums_listbox = self._build_browser_page("Albums", "album")
        self.stack.add_named(self.albums_listbox["container"], "albums")

        self.artists_listbox = self._build_browser_page("Artists", "artist")
        self.stack.add_named(self.artists_listbox["container"], "artists")

        self.album_detail_view = CollectionDetailView(
            db,
            "album",
            on_back=lambda: self._navigate_to("albums"),
            on_play_tracks=self._play_tracks,
            on_enqueue=self._enqueue_track,
            on_add_to_playlist=self._open_add_to_playlist_dialog,
            on_add_selected_to_playlist=self._open_batch_add_to_playlist_dialog,
        )
        self.stack.add_named(self.album_detail_view, "album_detail")

        self.artist_detail_view = CollectionDetailView(
            db,
            "artist",
            on_back=lambda: self._navigate_to("artists"),
            on_play_tracks=self._play_tracks,
            on_enqueue=self._enqueue_track,
            on_add_to_playlist=self._open_add_to_playlist_dialog,
            on_add_selected_to_playlist=self._open_batch_add_to_playlist_dialog,
        )
        self.stack.add_named(self.artist_detail_view, "artist_detail")

        self.playlists_view = PlaylistsView(
            playlist_service=self.playlist_service,
            on_play_tracks=self._play_tracks,
            on_toast=self.show_toast,
            get_parent_window=lambda: self,
        )
        self.stack.add_named(self.playlists_view, "playlists")

        self.queue_view = QueueView(
            queue_service=self.queue_service,
            on_play_index=self.playback.play_index,
            on_queue_changed=self._on_queue_changed,
        )
        self.stack.add_named(self.queue_view, "queue")

        self.settings_view = SettingsView(
            db=self.db,
            config=self.config,
            scanner=self.scanner,
            on_rescan=self.start_library_scan,
            on_library_changed=self.reload_library_views,
            on_theme_changed=on_theme_changed,
            on_volume_default_changed=self._on_volume_changed,
            on_crossfade_changed=self.playback.set_crossfade,
            on_crossfade_enabled_changed=self.playback.set_crossfade_enabled,
            on_toast=self.show_toast,
            on_app_data_removed=self._on_quit_requested,
            get_parent_window=lambda: self,
        )
        self.stack.add_named(self.settings_view, "settings")

        middle_box.append(self.stack)

        # Bottom Bar
        self.now_playing_bar = NowPlayingBar(
            on_prev=self.playback.previous_track,
            on_play_pause=self.playback.toggle_play_pause,
            on_next=lambda: self.playback.next_track(auto_advance=False),
            on_seek=self.playback.seek_to,
            on_volume=self._on_volume_changed,
            on_mute_toggle=self._on_mute_toggled,
            on_shuffle_toggle=self._on_shuffle_toggled,
            on_repeat_cycle=self._on_repeat_cycled,
            on_fullscreen=self._toggle_fullscreen,
        )
        # A vertical Box stretches its last child far beyond its natural height
        # on short windows. As an overlay child the strip keeps its true
        # compact height; the middle area reserves that space with a margin.
        middle_box.set_margin_bottom(56)
        self.bar_overlay = Gtk.Overlay()
        self.bar_overlay.set_child(middle_box)
        self.bar_overlay.add_overlay(self.now_playing_bar)
        root_box.append(self.bar_overlay)
        self.root_box = root_box

        # Full screen view is an overlay above the shell. It stays hidden so it
        # never contributes its large minimum size to the window while closed.
        self.now_playing_view = NowPlayingView(
            lyrics_service=self.lyrics_service,
            get_lyrics_providers=lambda: self.lyrics_service.online_providers(self.config),
            on_prev=self.playback.previous_track,
            on_play_pause=self.playback.toggle_play_pause,
            on_next=lambda: self.playback.next_track(auto_advance=False),
            on_seek=self.playback.seek_to,
            on_volume=self._on_volume_changed,
            on_mute_toggle=self._on_mute_toggled,
            on_shuffle_toggle=self._on_shuffle_toggled,
            on_repeat_cycle=self._on_repeat_cycled,
            on_close=self._exit_fullscreen,
        )
        self.now_playing_view.set_visible(False)

        self.shell_overlay = Gtk.Overlay()
        self.shell_overlay.set_child(root_box)
        self.shell_overlay.add_overlay(self.now_playing_view)

        self._install_breakpoints()

        # A short splash keeps the first frame calm while the library views
        # finish their initial load; the shell is already built underneath.
        self.loading_view = self._build_loading_view()
        self.app_stack = Gtk.Stack()
        self.app_stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self.app_stack.set_transition_duration(260)
        self.app_stack.add_named(self.loading_view, "loading")
        self.app_stack.add_named(self.shell_overlay, "shell")
        self.app_stack.set_visible_child_name("loading")

        self.toast_overlay.set_child(self.app_stack)
        self.set_content(self.toast_overlay)

        settings = Gtk.Settings.get_default()
        if settings is not None and not settings.get_property("gtk-enable-animations"):
            self.add_css_class("reduce-motion")

        self.sidebar.select("library")

        self.playback.on_state_changed = self._on_playback_state_changed
        self.playback.on_track_changed = self._on_playback_track_changed
        self.playback.on_position_updated = self._on_position_updated
        self.playback.on_error = self.show_toast

        self.playback.set_crossfade(self.config.get_float("crossfade_seconds", 1.0))
        self.playback.set_crossfade_enabled(
            self.config.get_bool("crossfade_enabled")
        )
        init_vol = self.config.get_float("default_volume", 0.8)
        self.playback.set_volume(init_vol)
        self.now_playing_bar.set_volume_display(init_vol, False)

        key_ctrl = Gtk.EventControllerKey()
        key_ctrl.connect("key-pressed", self._on_key_pressed)
        self.add_controller(key_ctrl)

        self.connect("close-request", self._on_close_request)
        self.connect("notify::fullscreened", self._on_fullscreened_changed)

        self.reload_library_views()
        self._sync_now_playing()
        self._begin_loading()

    def _build_loading_view(self) -> Gtk.Widget:
        stack = Gtk.Stack()
        stack.add_css_class("loading-screen")
        stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        settings = Gtk.Settings.get_default()
        animations = bool(settings.get_property("gtk-enable-animations")) if settings else True
        stack.set_transition_duration(600 if animations else 0)
        stack.set_hexpand(True)
        stack.set_vexpand(True)

        phase1 = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=22)
        phase1.add_css_class("loading-phase")
        phase1.set_halign(Gtk.Align.CENTER)
        phase1.set_valign(Gtk.Align.CENTER)
        phase1.set_hexpand(True)
        phase1.set_vexpand(True)

        logo_path = Path(__file__).resolve().parent.parent / "assets" / "sonwav-logo.png"
        logo = Gtk.Picture.new_for_filename(str(logo_path))
        logo.set_content_fit(Gtk.ContentFit.CONTAIN)
        logo.set_size_request(104, 104)
        logo.set_halign(Gtk.Align.CENTER)
        phase1.append(logo)

        self.loading_spinner = Gtk.Spinner()
        self.loading_spinner.add_css_class("loading-spinner")
        self.loading_spinner.set_size_request(36, 36)
        self.loading_spinner.set_halign(Gtk.Align.CENTER)
        phase1.append(self.loading_spinner)
        stack.add_named(phase1, "phase1")

        phase2 = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        phase2.add_css_class("loading-phase")
        phase2.set_halign(Gtk.Align.CENTER)
        phase2.set_valign(Gtk.Align.CENTER)
        phase2.set_hexpand(True)
        phase2.set_vexpand(True)

        title = Gtk.Label(label="enjoy your music")
        title.add_css_class("loading-title")
        title.set_justify(Gtk.Justification.CENTER)
        phase2.append(title)
        stack.add_named(phase2, "phase2")

        stack.set_visible_child_name("phase1")
        self.loading_stack = stack
        return stack

    def _begin_loading(self) -> None:
        self._loading_phase = 1
        self.app_stack.set_visible_child_name("loading")
        self.loading_stack.set_visible_child_name("phase1")
        self.loading_spinner.start()
        self._loading_source = GLib.timeout_add(
            _LOADING_PHASE1_MS, self._enter_loading_phase2
        )
        # The splash's first phase always performs an async incremental scan.
        # The scanner runs on a worker thread, so slow libraries never block
        # the spinner or the main loop.
        self.start_library_scan(startup=True)

    def _enter_loading_phase2(self) -> bool:
        self._loading_source = None
        if self._loading_phase != 1:
            return GLib.SOURCE_REMOVE
        self._loading_phase = 2
        self.loading_spinner.stop()
        self.loading_stack.set_visible_child_name("phase2")
        self._loading_source = GLib.timeout_add(
            _LOADING_PHASE2_MS, self._finish_loading
        )
        return GLib.SOURCE_REMOVE

    def _finish_loading(self) -> bool:
        self._loading_source = None
        if self._loading_phase == 0:
            return GLib.SOURCE_REMOVE
        self._loading_phase = 0
        self.loading_spinner.stop()
        self._ensure_playback_state_restored()
        self._refresh_view_density()
        self.app_stack.set_visible_child_name("shell")
        return GLib.SOURCE_REMOVE

    def _build_browser_page(self, heading_text: str, kind: str) -> dict[str, object]:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.add_css_class("browser-page")
        box.set_margin_top(14)
        box.set_margin_bottom(12)
        box.set_margin_start(16)
        box.set_margin_end(16)

        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        lbl = Gtk.Label(label=heading_text, xalign=0.0)
        lbl.add_css_class("title-2")
        lbl.set_hexpand(True)
        header.append(lbl)

        options = (
            _ALBUM_BROWSER_SORTS if kind == "album" else _ARTIST_BROWSER_SORTS
        )
        sort_keys = [key for key, _label in options]
        sort_dropdown = Gtk.DropDown.new_from_strings(
            [f"Sort: {label}" for _key, label in options]
        )
        sort_dropdown.set_tooltip_text(f"Sort {heading_text.lower()}")
        sort_dropdown.set_valign(Gtk.Align.CENTER)
        sort_dropdown.connect("notify::selected", self._on_browser_sort_changed, kind)
        header.append(sort_dropdown)
        box.append(header)

        lb = Gtk.ListBox()
        lb.set_selection_mode(Gtk.SelectionMode.NONE)
        lb.set_activate_on_single_click(True)
        lb.add_css_class("boxed-list")
        lb.connect("row-activated", self._on_browser_row_activated, kind)
        scroller = Gtk.ScrolledWindow(vexpand=True)
        scroller.set_child(lb)
        box.append(scroller)
        return {
            "container": box,
            "listbox": lb,
            "title": lbl,
            "sort_dropdown": sort_dropdown,
            "sort_keys": sort_keys,
        }

    def _install_breakpoints(self) -> None:
        """Adapt the shell to narrow windows without hiding primary actions.

        libadwaita only keeps the setters of the most specific active
        breakpoint, so each narrower breakpoint repeats the wider ones.
        """

        bar = self.now_playing_bar
        playlists = self.playlists_view

        fullscreen_narrow = [
            (self.now_playing_view.album_label, "visible", _breakpoint_bool(False)),
            (self.now_playing_view.control_area, "width-request", _breakpoint_int(-1)),
            (self.now_playing_view.cover, "width-request", _breakpoint_int(220)),
            (self.now_playing_view.cover, "height-request", _breakpoint_int(220)),
            (self.now_playing_view.art, "width-request", _breakpoint_int(280)),
            (self.now_playing_view.title_label, "ellipsize", _breakpoint_ellipsize(Pango.EllipsizeMode.NONE)),
        ]
        compact = fullscreen_narrow + [
            (bar.shuffle_btn, "visible", _breakpoint_bool(False)),
            (bar.repeat_btn, "visible", _breakpoint_bool(False)),
        ]
        narrow = compact + [
            (playlists, "orientation", _breakpoint_orientation(Gtk.Orientation.VERTICAL)),
            (playlists.left_panel, "width-request", _breakpoint_int(-1)),
            (playlists.left_panel, "height-request", _breakpoint_int(150)),
            (playlists.left_panel, "vexpand", _breakpoint_bool(False)),
        ]

        def install(condition: str, setters: list[tuple[Gtk.Widget, str, GObject.Value]]) -> None:
            breakpoint = Adw.Breakpoint.new(Adw.BreakpointCondition.parse(condition))
            for widget, prop, value in setters:
                breakpoint.add_setter(widget, prop, value)
            self.add_breakpoint(breakpoint)

        small = narrow + [
            (bar.volume_scale, "visible", _breakpoint_bool(False)),
        ]

        install("max-width: 860px", fullscreen_narrow)
        install("max-width: 820px", compact)
        install("max-width: 700px", narrow)
        install("max-width: 560px", small)

    def show_toast(self, message: str) -> None:
        # Adw.Toast titles accept Pango markup, so user text must be escaped.
        toast = Adw.Toast.new(GLib.markup_escape_text(message))
        toast.set_timeout(3)
        self.toast_overlay.add_toast(toast)

    def _on_toggle_sidebar(self, btn: Gtk.ToggleButton) -> None:
        revealed = btn.get_active()
        self.sidebar_revealer.set_reveal_child(revealed)
        btn.set_tooltip_text("Hide sidebar (F9)" if revealed else "Show sidebar (F9)")

    def _navigate_to(self, page: str) -> None:
        self.stack.set_visible_child_name(page)
        if page == "queue":
            self.queue_view.ensure_loaded()
        elif page == "playlists":
            self.playlists_view.refresh()
        elif page == "settings":
            self.settings_view.refresh()

        target = self.stack.get_child_by_name(page)
        if target is None:
            return
        play_enter = getattr(target, "play_enter_animation", None)
        if play_enter is not None:
            play_enter()
        elif page == "albums":
            restart_animation(self.albums_listbox["title"], "header-enter")
        elif page == "artists":
            restart_animation(self.artists_listbox["title"], "header-enter")

    def reload_library_views(self) -> None:
        artists = self.db.get_artists(self._artist_sort_by)
        albums = self.db.get_albums(self._album_sort_by)
        self._refresh_tracks()
        self._populate_artists_browser(artists)
        self._populate_albums_browser(albums)
        if self.album_detail_view.entity_id is not None:
            self.album_detail_view.refresh()
        if self.artist_detail_view.entity_id is not None:
            self.artist_detail_view.refresh()
        self.playlists_view.refresh()
        self.queue_view.refresh_if_visible()

    def _refresh_tracks(self) -> None:
        tracks = self.db.get_tracks(search=self._search_text, sort_by=self._sort_by)
        self.track_list_view.set_tracks(tracks)

    def _on_filters_changed(self, search: str, sort_by: str) -> None:
        self._search_text = search
        self._sort_by = sort_by
        self._refresh_tracks()

    def _on_browser_sort_changed(
        self,
        dropdown: Gtk.DropDown,
        _pspec: object,
        kind: str,
    ) -> None:
        if self._browser_sort_guard:
            return
        browser = self.albums_listbox if kind == "album" else self.artists_listbox
        sort_keys = browser["sort_keys"]
        assert isinstance(sort_keys, list)
        selected = dropdown.get_selected()
        if not 0 <= selected < len(sort_keys):
            return
        sort_by = str(sort_keys[selected])
        if kind == "album":
            self._album_sort_by = sort_by
            self._populate_albums_browser(self.db.get_albums(sort_by))
        else:
            self._artist_sort_by = sort_by
            self._populate_artists_browser(self.db.get_artists(sort_by))

    def _on_browser_row_activated(
        self,
        _listbox: Gtk.ListBox,
        row: Gtk.ListBoxRow,
        kind: str,
    ) -> None:
        if kind == "album":
            album_id = getattr(row, "_album_id", None)
            if isinstance(album_id, int):
                self._open_album_detail(album_id)
        else:
            artist_id = getattr(row, "_artist_id", None)
            if isinstance(artist_id, int):
                self._open_artist_detail(artist_id)

    def _populate_artists_browser(self, artists: list[Artist]) -> None:
        lb: Gtk.ListBox = self.artists_listbox["listbox"]  # type: ignore[assignment]
        while child := lb.get_first_child():
            lb.remove(child)
        if not artists:
            lb.append(action_row("No artists yet"))
            return
        for artist in artists:
            row = action_row(
                artist.name,
                f"{artist.album_count} albums — {artist.track_count} tracks",
            )
            row._artist_id = artist.id  # type: ignore[attr-defined]
            row.add_css_class("browser-row")
            icon = Gtk.Image.new_from_icon_name("avatar-default-symbolic")
            icon.set_pixel_size(28)
            row.add_prefix(icon)
            btn = Gtk.Button(label="View Tracks")
            btn.set_icon_name("go-next-symbolic")
            btn.add_css_class("browser-action")
            btn.set_valign(Gtk.Align.CENTER)
            btn.connect(
                "clicked",
                lambda _b, artist_id=artist.id: self._open_artist_detail(artist_id),
            )
            row.add_suffix(btn)
            lb.append(row)

    def _populate_albums_browser(self, albums: list[Album]) -> None:
        lb: Gtk.ListBox = self.albums_listbox["listbox"]  # type: ignore[assignment]
        while child := lb.get_first_child():
            lb.remove(child)
        if not albums:
            lb.append(action_row("No albums yet"))
            return
        for album in albums:
            year_txt = f" ({album.year})" if album.year else ""
            row = action_row(
                f"{album.title}{year_txt}",
                f"{album.artist_name} — {album.track_count} tracks",
            )
            row._album_id = album.id  # type: ignore[attr-defined]
            row.add_css_class("browser-row")
            cover = CoverArt(44, css_class="browser-cover")
            if album.cover_path and Path(album.cover_path).exists():
                cover.set_from_file(album.cover_path)
            else:
                cover.set_icon("media-optical-symbolic")
            row.add_prefix(cover)
            btn = Gtk.Button(label="View Tracks")
            btn.set_icon_name("go-next-symbolic")
            btn.add_css_class("browser-action")
            btn.set_valign(Gtk.Align.CENTER)
            btn.connect(
                "clicked",
                lambda _b, album_id=album.id: self._open_album_detail(album_id),
            )
            row.add_suffix(btn)
            lb.append(row)

    def _open_artist_detail(self, artist_id: int) -> None:
        self.artist_detail_view.open(artist_id)
        self.stack.set_visible_child_name("artist_detail")
        self.artist_detail_view.play_enter_animation()
        self._sync_now_playing()

    def _open_album_detail(self, album_id: int) -> None:
        self.album_detail_view.open(album_id)
        self.stack.set_visible_child_name("album_detail")
        self.album_detail_view.play_enter_animation()
        self._sync_now_playing()

    def start_library_scan(self, startup: bool = False) -> None:
        started = self.scanner.start_scan(
            on_progress=self._on_scan_progress,
            on_complete=self._on_scan_complete,
        )
        if not started:
            if not startup:
                self.show_toast("A library scan is already running.")
            return
        self.track_list_view.set_scanning_state(True, "Scanning…")
        self.settings_view.set_scanning_state(True, "Scanning…")

    def _on_scan_progress(self, progress: ScanProgress) -> None:
        self.track_list_view.set_scanning_state(True, progress.message)
        self.settings_view.set_scanning_state(True, progress.message)

    def _on_scan_complete(self, progress: ScanProgress) -> None:
        self.track_list_view.set_scanning_state(False, progress.message)
        self.settings_view.set_scanning_state(False, progress.message)
        self.reload_library_views()
        if self._playback_state_ready:
            self._revalidate_playback_after_scan()
        self.queue_view.refresh_if_visible()
        if self._loading_phase == 0:
            self.show_toast(
                progress.message
                if progress.status == "Error"
                else f"Scan completed: {progress.tracks_found} tracks found."
            )

    def _play_tracks(self, tracks: list[Track], start_index: int) -> None:
        track = self.queue_service.set_queue(tracks, start_index)
        if track:
            self.playback.play_track(track)
        self._save_playback_state_if_ready()
        # Rebuilding the queue can be expensive for large libraries; defer it
        # until the queue page is actually opened.
        self.queue_view.mark_dirty()

    def _enqueue_track(self, track: Track) -> None:
        self.queue_service.enqueue(track)
        self.queue_view.mark_dirty()
        self._save_playback_state_if_ready()
        self.show_toast(f"Added '{track.title}' to queue.")

    def _on_queue_changed(self) -> None:
        self._save_playback_state_if_ready()

    # ------------------------------------------------------------------
    # Playlist picker / batch selection
    # ------------------------------------------------------------------
    def _open_add_to_playlist_dialog(self, track: Track) -> None:
        self._open_playlist_picker([track])

    def _open_batch_add_to_playlist_dialog(self, tracks: list[Track]) -> None:
        if not tracks:
            return
        self._open_playlist_picker(list(tracks))

    def _open_playlist_picker(self, tracks: list[Track]) -> None:
        playlists = self.playlist_service.get_playlists()
        if not playlists:
            self.show_toast("Create a playlist first in the Playlists tab.")
            return
        if len(tracks) == 1:
            body = f"Choose a playlist for '{tracks[0].title}':"
        else:
            body = f"Choose a playlist for {len(tracks)} selected tracks:"

        dialog = Adw.MessageDialog(
            transient_for=self,
            heading="Add to Playlist",
            body=body,
        )
        listbox = Gtk.ListBox()
        listbox.add_css_class("boxed-list")
        track_ids = tuple(track.id for track in tracks)
        for pl in playlists:
            row = action_row(pl.name, f"{pl.track_count} tracks")
            row.add_prefix(Gtk.Image.new_from_icon_name("playlist-symbolic"))
            btn = Gtk.Button(label="Add")
            btn.set_valign(Gtk.Align.CENTER)
            btn.connect(
                "clicked",
                lambda _b, pid=pl.id, pname=pl.name, ids=track_ids: (
                    self._add_tracks_to_playlist(pid, pname, list(ids), dialog)
                ),
            )
            row.add_suffix(btn)
            listbox.append(row)

        dialog.set_extra_child(listbox)
        dialog.add_response("close", "Close")
        dialog.present()

    def _add_tracks_to_playlist(
        self,
        playlist_id: int,
        playlist_name: str,
        track_ids: list[int],
        dialog: Adw.MessageDialog,
    ) -> None:
        try:
            added, skipped = self.playlist_service.add_tracks(
                playlist_id, track_ids
            )
        except Exception:
            logger.exception("Batch add to playlist failed")
            self.show_toast("Could not add tracks to the playlist.")
            dialog.close()
            return

        if added:
            self.playlists_view.refresh()
            self._exit_selection_modes()
        if added and skipped:
            message = (
                f"Added {added} track{'s' if added != 1 else ''} to "
                f"'{playlist_name}' ({skipped} duplicate"
                f"{'s' if skipped != 1 else ''} skipped)."
            )
        elif added:
            message = (
                f"Added {added} track{'s' if added != 1 else ''} to "
                f"'{playlist_name}'."
            )
        elif skipped:
            message = (
                "All selected tracks are already in "
                f"'{playlist_name}'."
                if len(track_ids) > 1
                else f"Already in '{playlist_name}' — skipped duplicate."
            )
        else:
            message = "No tracks were added."
        self.show_toast(message)
        dialog.close()

    def _exit_selection_modes(self) -> None:
        for view in (
            self.track_list_view,
            self.album_detail_view,
            self.artist_detail_view,
        ):
            view.exit_selection_mode()

    # ------------------------------------------------------------------
    # Playback state persistence
    # ------------------------------------------------------------------
    def _save_playback_state_if_ready(self) -> None:
        if self._playback_state_ready:
            self.playback_state.save_now()

    def _ensure_playback_state_restored(self) -> None:
        if self._playback_state_ready:
            return
        try:
            result = self.playback_state.restore()
        except Exception:
            logger.exception("Could not restore playback state; starting idle")
            try:
                self.playback.stop()
            except Exception:
                logger.exception("Could not stop playback after restore failure")
            result = RestoreResult(
                None,
                0.0,
                0.0,
                -1,
                self.playback.shuffle,
                self.playback.repeat,
            )
        self._apply_restored_state(result)
        self._playback_state_ready = True
        self.playback_state.start()

    def _apply_restored_state(self, result: RestoreResult) -> None:
        self._apply_now_playing_track(result.track)
        self.now_playing_bar.set_shuffle(result.shuffle)
        self.now_playing_view.set_shuffle(result.shuffle)
        self.now_playing_bar.set_repeat_mode(result.repeat)
        self.now_playing_view.set_repeat_mode(result.repeat)
        state = self.playback.state
        self.now_playing_bar.set_state(state)
        self.now_playing_view.set_state(state)
        self.now_playing_bar.set_position(result.position, result.duration)
        self.now_playing_view.set_position(result.position, result.duration)
        self._sync_now_playing()

    def _revalidate_playback_after_scan(self) -> None:
        try:
            result = self.playback_state.revalidate_after_scan()
        except Exception:
            logger.exception("Could not validate playback state after scan")
            return
        if result is not None:
            self._apply_restored_state(result)
        else:
            self._sync_now_playing()
        self.queue_view.refresh_if_visible()

    def _on_playback_state_changed(self, state: PlaybackState) -> None:
        self.playback_state.on_state_changed(state)
        self.now_playing_bar.set_state(state)
        self.now_playing_view.set_state(state)
        self._sync_now_playing()

    def _on_playback_track_changed(self, track: Track | None) -> None:
        self.playback_state.on_track_changed(track)
        self._apply_now_playing_track(track)

    def _apply_now_playing_track(self, track: Track | None) -> None:
        self.now_playing_bar.set_track(track)
        self.now_playing_view.set_track(track)
        self._sync_now_playing()

    def _on_position_updated(self, position: float, duration: float) -> None:
        self.playback_state.update_position(position, duration)
        self.now_playing_bar.set_position(position, duration)
        self.now_playing_view.set_position(position, duration)

    def _sync_now_playing(self) -> None:
        track = self.queue_service.get_current_track()
        track_id = track.id if track else None
        playing = self.playback.state == PlaybackState.PLAYING
        self.track_list_view.set_current_track(track_id, playing)
        self.album_detail_view.set_current_track(track_id, playing)
        self.artist_detail_view.set_current_track(track_id, playing)
        self.queue_view.set_current_index(self.queue_service.get_current_index(), playing)
        self.playlists_view.set_current_track(track_id, playing)

    def _on_volume_changed(self, value: float) -> None:
        self.playback.set_volume(value)
        self.now_playing_bar.set_volume_display(self.playback.volume, self.playback.muted)
        self.now_playing_view.set_volume_display(self.playback.volume, self.playback.muted)

    def _on_mute_toggled(self, muted: bool) -> None:
        self.playback.set_mute(muted)
        self.now_playing_bar.set_volume_display(self.playback.volume, self.playback.muted)
        self.now_playing_view.set_volume_display(self.playback.volume, self.playback.muted)

    def _on_repeat_cycled(self) -> None:
        mode = self.playback.cycle_repeat()
        self.now_playing_bar.set_repeat_mode(mode)
        self.now_playing_view.set_repeat_mode(mode)
        self._save_playback_state_if_ready()

    def _on_shuffle_toggled(self, enabled: bool) -> None:
        self.playback.set_shuffle(enabled)
        self.now_playing_bar.set_shuffle(enabled)
        self.now_playing_view.set_shuffle(enabled)
        self._save_playback_state_if_ready()

    # ------------------------------------------------------------------
    # Full screen now playing
    # ------------------------------------------------------------------
    def _toggle_fullscreen(self) -> None:
        self._set_fullscreen(not self._fullscreen_active)

    def _exit_fullscreen(self) -> None:
        self._set_fullscreen(False)

    def _set_fullscreen(self, enabled: bool) -> None:
        if enabled == self._fullscreen_active:
            return
        self._fullscreen_active = enabled

        if enabled:
            self.root_box.set_visible(False)
            self.now_playing_view.set_visible(True)
            self._sync_fullscreen_view()
            self.fullscreen()
            self._start_view_size_poll()
            return

        self._stop_view_size_poll()
        self.now_playing_view.set_visible(False)
        self.root_box.set_visible(True)
        self.unfullscreen()

    def _start_view_size_poll(self) -> None:
        if self._size_poll_source is None:
            self._size_poll_source = GLib.timeout_add(250, self._poll_view_size)

    def _stop_view_size_poll(self) -> None:
        if self._size_poll_source is not None:
            GLib.source_remove(self._size_poll_source)
            self._size_poll_source = None

    def _poll_view_size(self) -> bool:
        if not self._fullscreen_active:
            self._size_poll_source = None
            return GLib.SOURCE_REMOVE
        self.now_playing_view.set_compact_height(self.get_height() <= 630)
        return GLib.SOURCE_CONTINUE

    def _sync_fullscreen_view(self) -> None:
        view = self.now_playing_view
        view.set_track(self.queue_service.get_current_track())
        view.set_state(self.playback.state)
        position, duration = self.playback.get_position_duration()
        view.set_position(position, duration)
        view.set_volume_display(self.playback.volume, self.playback.muted)
        view.set_shuffle(self.playback.shuffle)
        view.set_repeat_mode(self.playback.repeat)
        view.set_compact_height(self.get_height() <= 630)

    def _refresh_view_density(self) -> bool:
        self.now_playing_view.set_compact_height(self.get_height() <= 630)
        return GLib.SOURCE_REMOVE

    def _on_fullscreened_changed(self, *_args: object) -> None:
        # The window manager can leave full screen on its own (for example via
        # another shortcut); keep the overlay and the shell in sync when it does.
        if self._fullscreen_active and not self.is_fullscreen():
            self._fullscreen_active = False
            self._stop_view_size_poll()
            self.now_playing_view.set_visible(False)
            self.root_box.set_visible(True)
            return
        # Full screen changes the available height after the request returns.
        if self._fullscreen_active:
            GLib.timeout_add(120, self._refresh_view_density)

    def _active_track_view(self) -> TrackListView | CollectionDetailView | None:
        page = self.stack.get_visible_child_name()
        if page == "library":
            return self.track_list_view
        if page == "album_detail":
            return self.album_detail_view
        if page == "artist_detail":
            return self.artist_detail_view
        return None

    def _on_key_pressed(
        self,
        _ctrl: Gtk.EventControllerKey,
        keyval: int,
        _keycode: int,
        state: Gdk.ModifierType,
    ) -> bool:
        ctrl_held = bool(state & Gdk.ModifierType.CONTROL_MASK)
        focus_widget = self.get_focus()
        in_text_input = isinstance(focus_widget, Gtk.Editable) or (
            focus_widget is not None and isinstance(focus_widget.get_parent(), Gtk.SearchEntry)
        )

        if keyval == Gdk.KEY_F9:
            self.sidebar_toggle.set_active(not self.sidebar_toggle.get_active())
            return True
        if keyval == Gdk.KEY_F11:
            self._toggle_fullscreen()
            return True
        if keyval == Gdk.KEY_Escape and self._fullscreen_active:
            self._exit_fullscreen()
            return True
        if keyval == Gdk.KEY_space and not in_text_input:
            self.playback.toggle_play_pause()
            return True
        if keyval == Gdk.KEY_Escape:
            view = self._active_track_view()
            if view is not None and view.selection_mode:
                view.exit_selection_mode()
            else:
                self.track_list_view.clear_search()
            return True
        if ctrl_held:
            if keyval in (Gdk.KEY_a, Gdk.KEY_A) and not in_text_input:
                view = self._active_track_view()
                if view is not None:
                    if not view.selection_mode:
                        if not view.select_btn.get_sensitive():
                            return True
                        view.select_btn.set_active(True)
                    view.select_all_displayed()
                    return True
                return False
            if keyval == Gdk.KEY_Right:
                self.playback.next_track(auto_advance=False)
                return True
            if keyval == Gdk.KEY_Left:
                self.playback.previous_track()
                return True
            if keyval == Gdk.KEY_Up:
                self._on_volume_changed(self.playback.volume + 0.05)
                return True
            if keyval == Gdk.KEY_Down:
                self._on_volume_changed(self.playback.volume - 0.05)
                return True
            if keyval in (Gdk.KEY_f, Gdk.KEY_F):
                self.sidebar.select("library")
                self.track_list_view.focus_search()
                return True
            if keyval in (Gdk.KEY_r, Gdk.KEY_R):
                self.start_library_scan()
                return True
        return False

    def flush_playback_state(self) -> None:
        """Persist playback state before the application tears down."""
        if self._loading_source is not None:
            GLib.source_remove(self._loading_source)
            self._loading_source = None
            self._loading_phase = 0
        self._stop_view_size_poll()
        if self._playback_state_ready:
            self.playback_state.save_now()
        self.playback_state.stop()

    def _on_close_request(self, _win: Gtk.Window) -> bool:
        if self._playback_state_ready:
            self.playback_state.save_now()
        if self.config.get_str("close_behavior") == "background":
            self._stop_view_size_poll()
            self.set_visible(False)
            return True
        return False
