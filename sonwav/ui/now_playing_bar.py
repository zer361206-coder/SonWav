from __future__ import annotations

from pathlib import Path
from typing import Callable

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk

from sonwav.models import Track
from sonwav.services.playback_service import PlaybackState
from sonwav.services.queue_service import RepeatMode
from sonwav.ui.animations import restart_animation
from sonwav.ui.widgets import CoverArt, CrossfadeIcon
from sonwav.utils.time_utils import format_duration

_PLAY_ICON = "media-playback-start-symbolic"
_PAUSE_ICON = "media-playback-pause-symbolic"


class NowPlayingBar(Gtk.Box):
    def __init__(
        self,
        on_prev: Callable[[], None],
        on_play_pause: Callable[[], None],
        on_next: Callable[[], None],
        on_seek: Callable[[float], None],
        on_volume: Callable[[float], None],
        on_mute_toggle: Callable[[bool], None],
        on_shuffle_toggle: Callable[[bool], None],
        on_repeat_cycle: Callable[[], None],
        on_fullscreen: Callable[[], None],
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.add_css_class("now-playing-bar")
        # Anchor the strip to the bottom of the shell instead of letting a
        # vertical Box stretch it when the window is short.
        self.set_valign(Gtk.Align.END)
        self.set_vexpand(False)

        self._on_seek = on_seek
        self._on_volume = on_volume
        self._updating_seek = False
        self._updating_volume = False
        self._state = PlaybackState.STOPPED
        self._repeat_mode = RepeatMode.OFF
        self._on_shuffle_toggle = on_shuffle_toggle
        self._updating_shuffle = False

        # One flat row. A plain Box is deliberate: Adw.Clamp's height-for-width
        # pass inflates the strip when its maximum-size exceeds the available
        # width, which is exactly what made the old bar look so tall.
        content = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        content.add_css_class("np-content")
        self.append(content)

        self.info_box = self._build_info()
        self.center_box = self._build_controls(
            on_prev, on_play_pause, on_next, on_repeat_cycle
        )
        self.seek_box = self._build_seek()
        self.volume_box = self._build_volume(on_mute_toggle, on_fullscreen)
        content.append(self.info_box)
        content.append(self.center_box)
        content.append(self.seek_box)
        content.append(self.volume_box)

    # ------------------------------------------------------------------
    # Construction
    # ------------------------------------------------------------------
    def _build_info(self) -> Gtk.Widget:
        info_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        info_box.set_size_request(200, -1)

        self.cover_image = CoverArt(34, css_class="np-cover")
        info_box.append(self.cover_image)

        text_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        text_box.set_valign(Gtk.Align.CENTER)
        text_box.set_hexpand(True)

        self.title_label = Gtk.Label(label="Not Playing", xalign=0.0)
        self.title_label.set_ellipsize(3)
        self.title_label.set_max_width_chars(22)
        self.title_label.add_css_class("np-title")

        self.artist_label = Gtk.Label(label="Select a track", xalign=0.0)
        self.artist_label.set_ellipsize(3)
        self.artist_label.set_max_width_chars(26)
        self.artist_label.add_css_class("dim-label")
        self.artist_label.add_css_class("np-artist")

        text_box.append(self.title_label)
        text_box.append(self.artist_label)
        info_box.append(text_box)
        return info_box

    def _build_controls(
        self,
        on_prev: Callable[[], None],
        on_play_pause: Callable[[], None],
        on_next: Callable[[], None],
        on_repeat_cycle: Callable[[], None],
    ) -> Gtk.Widget:
        controls = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        controls.set_halign(Gtk.Align.CENTER)
        controls.set_valign(Gtk.Align.CENTER)
        controls.add_css_class("np-controls")

        self.shuffle_btn = Gtk.ToggleButton()
        self.shuffle_btn.set_icon_name("media-playlist-shuffle-symbolic")
        self.shuffle_btn.set_tooltip_text("Shuffle")
        self.shuffle_btn.add_css_class("transport-btn")
        self.shuffle_btn.connect("toggled", self._on_shuffle_toggled)
        controls.append(self.shuffle_btn)

        self.prev_btn = Gtk.Button.new_from_icon_name("media-skip-backward-symbolic")
        self.prev_btn.set_tooltip_text("Previous (Ctrl+Left)")
        self.prev_btn.add_css_class("transport-btn")
        self.prev_btn.connect("clicked", lambda _b: on_prev())
        controls.append(self.prev_btn)

        self.play_icon = CrossfadeIcon(_PLAY_ICON, pixel_size=16)
        self.play_btn = Gtk.Button()
        self.play_btn.set_child(self.play_icon)
        self.play_btn.set_tooltip_text("Play / Pause (Space)")
        self.play_btn.add_css_class("suggested-action")
        self.play_btn.add_css_class("play-button")
        self.play_btn.connect("clicked", lambda _b: on_play_pause())
        controls.append(self.play_btn)

        self.next_btn = Gtk.Button.new_from_icon_name("media-skip-forward-symbolic")
        self.next_btn.set_tooltip_text("Next (Ctrl+Right)")
        self.next_btn.add_css_class("transport-btn")
        self.next_btn.connect("clicked", lambda _b: on_next())
        controls.append(self.next_btn)

        self.repeat_icon = CrossfadeIcon("media-playlist-repeat-symbolic")
        self.repeat_btn = Gtk.Button()
        self.repeat_btn.set_child(self.repeat_icon)
        self.repeat_btn.set_tooltip_text("Repeat: Off")
        self.repeat_btn.add_css_class("transport-btn")
        self.repeat_btn.connect("clicked", lambda _b: on_repeat_cycle())
        controls.append(self.repeat_btn)

        return controls

    def _build_seek(self) -> Gtk.Widget:
        seek_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        seek_box.set_hexpand(True)
        seek_box.set_valign(Gtk.Align.CENTER)
        seek_box.add_css_class("np-seek-row")

        self.pos_label = Gtk.Label(label="0:00")
        self.pos_label.add_css_class("numeric")
        self.pos_label.add_css_class("dim-label")
        self.pos_label.add_css_class("np-time")

        self.seek_scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0.0, 100.0, 1.0)
        self.seek_scale.set_draw_value(False)
        self.seek_scale.set_hexpand(True)
        self.seek_scale.add_css_class("np-seek")
        self.seek_scale.connect("value-changed", self._on_seek_changed)

        self.dur_label = Gtk.Label(label="0:00")
        self.dur_label.add_css_class("numeric")
        self.dur_label.add_css_class("dim-label")
        self.dur_label.add_css_class("np-time")

        seek_box.append(self.pos_label)
        seek_box.append(self.seek_scale)
        seek_box.append(self.dur_label)
        return seek_box

    def _build_volume(
        self,
        on_mute_toggle: Callable[[bool], None],
        on_fullscreen: Callable[[], None],
    ) -> Gtk.Widget:
        vol_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        vol_box.set_valign(Gtk.Align.CENTER)
        vol_box.add_css_class("np-volume-box")

        self.volume_icon = CrossfadeIcon("audio-volume-high-symbolic")
        self.mute_btn = Gtk.ToggleButton()
        self.mute_btn.set_child(self.volume_icon)
        self.mute_btn.set_tooltip_text("Mute")
        self.mute_btn.add_css_class("transport-btn")
        self.mute_btn.connect("toggled", lambda b: on_mute_toggle(b.get_active()))
        vol_box.append(self.mute_btn)

        self.volume_scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0.0, 1.0, 0.02)
        self.volume_scale.set_draw_value(False)
        self.volume_scale.set_size_request(70, -1)
        self.volume_scale.set_value(0.8)
        self.volume_scale.add_css_class("np-volume")
        self.volume_scale.connect("value-changed", self._on_vol_changed)
        vol_box.append(self.volume_scale)

        self.fullscreen_btn = Gtk.Button.new_from_icon_name("view-fullscreen-symbolic")
        self.fullscreen_btn.set_tooltip_text("Full screen and lyrics (F11)")
        self.fullscreen_btn.add_css_class("transport-btn")
        self.fullscreen_btn.connect("clicked", lambda _b: on_fullscreen())
        vol_box.append(self.fullscreen_btn)
        return vol_box

    # ------------------------------------------------------------------
    # Callbacks
    # ------------------------------------------------------------------
    def _on_seek_changed(self, scale: Gtk.Scale) -> None:
        if not self._updating_seek:
            self._on_seek(scale.get_value())

    def _on_vol_changed(self, scale: Gtk.Scale) -> None:
        if not self._updating_volume:
            self._on_volume(scale.get_value())

    def _on_shuffle_toggled(self, button: Gtk.ToggleButton) -> None:
        if self._updating_shuffle:
            return
        self._on_shuffle_toggle(button.get_active())

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------
    def set_track(self, track: Track | None) -> None:
        if track is None:
            self.title_label.set_text("Not Playing")
            self.artist_label.set_text("Select a track")
            self.cover_image.set_icon("audio-x-generic-symbolic")
            self.title_label.remove_css_class("now-playing")
            self.set_tooltip_text(None)
            return

        self.title_label.set_text(track.title)
        self.artist_label.set_text(f"{track.artist_name} — {track.album_title}")
        self.title_label.add_css_class("now-playing")
        self.set_tooltip_text(
            f"{track.title}\n{track.artist_name} — {track.album_title}\n{track.format} — {track.path}"
        )

        if track.cover_path and Path(track.cover_path).exists():
            self.cover_image.set_from_file(track.cover_path)
        else:
            self.cover_image.set_icon("audio-x-generic-symbolic")

        restart_animation(self.cover_image, "swap", remove_after_ms=460)
        restart_animation(self.title_label, "track-change")
        restart_animation(self.artist_label, "track-change")

    def set_state(self, state: PlaybackState) -> None:
        self._state = state
        playing = state == PlaybackState.PLAYING
        self.play_icon.set_icon(_PAUSE_ICON if playing else _PLAY_ICON)

    def set_position(self, position: float, duration: float) -> None:
        self._updating_seek = True
        try:
            upper = max(duration, 1.0)
            self.seek_scale.set_range(0.0, upper)
            self.seek_scale.set_value(min(position, upper))
            self.pos_label.set_text(format_duration(position))
            self.dur_label.set_text(format_duration(duration))
        finally:
            self._updating_seek = False

    def set_volume_display(self, volume: float, muted: bool) -> None:
        self._updating_volume = True
        try:
            self.volume_scale.set_value(volume)
            self.mute_btn.set_active(muted)
            if muted or volume == 0.0:
                icon = "audio-volume-muted-symbolic"
            elif volume < 0.4:
                icon = "audio-volume-low-symbolic"
            else:
                icon = "audio-volume-high-symbolic"
            self.volume_icon.set_icon(icon)
        finally:
            self._updating_volume = False

    def set_shuffle(self, enabled: bool) -> None:
        self._updating_shuffle = True
        try:
            self.shuffle_btn.set_active(enabled)
        finally:
            self._updating_shuffle = False
        # Use the same accent class as the active Repeat button so Shuffle
        # follows the system/application accent colour in both the mini bar
        # and the full-screen view.
        if enabled:
            self.shuffle_btn.add_css_class("accent")
        else:
            self.shuffle_btn.remove_css_class("accent")
        self.shuffle_btn.set_tooltip_text(
            "Shuffle: On" if enabled else "Shuffle: Off"
        )

    def set_repeat_mode(self, mode: RepeatMode) -> None:
        if mode == self._repeat_mode:
            return
        self._repeat_mode = mode

        if mode == RepeatMode.OFF:
            self.repeat_icon.set_icon("media-playlist-repeat-symbolic")
            self.repeat_btn.set_tooltip_text("Repeat: Off")
            self.repeat_btn.remove_css_class("accent")
        elif mode == RepeatMode.ALL:
            self.repeat_icon.set_icon("media-playlist-repeat-symbolic")
            self.repeat_btn.set_tooltip_text("Repeat: All")
            self.repeat_btn.add_css_class("accent")
        else:
            self.repeat_icon.set_icon("media-playlist-repeat-song-symbolic")
            self.repeat_btn.set_tooltip_text("Repeat: One")
            self.repeat_btn.add_css_class("accent")
