from __future__ import annotations

import bisect
import time
from pathlib import Path
from typing import Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Pango", "1.0")
from gi.repository import Adw, GLib, Gtk, Pango

from sonwav.models import Track
from sonwav.services.lyrics_service import Lyrics, LyricsService
from sonwav.utils.audio_quality import QualityTag, quality_tags
from sonwav.services.playback_service import PlaybackState
from sonwav.services.queue_service import RepeatMode
from sonwav.ui.widgets import CoverArt, CrossfadeIcon
from sonwav.utils.time_utils import format_duration

_PLAY_ICON = "media-playback-start-symbolic"
_PAUSE_ICON = "media-playback-pause-symbolic"


class NowPlayingView(Gtk.Box):
    """Immersive now-playing screen: large artwork, lyrics, transport.

    The view is an overlay child of the main window. It is only built once and
    shows whatever the mini bar is showing, so opening full screen never
    restarts playback or rebuilds a page.
    """

    def __init__(
        self,
        lyrics_service: LyricsService,
        get_lyrics_providers: Callable[[], list[str]],
        on_prev: Callable[[], None],
        on_play_pause: Callable[[], None],
        on_next: Callable[[], None],
        on_seek: Callable[[float], None],
        on_volume: Callable[[float], None],
        on_mute_toggle: Callable[[bool], None],
        on_shuffle_toggle: Callable[[bool], None],
        on_repeat_cycle: Callable[[], None],
        on_close: Callable[[], None],
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.add_css_class("npv")

        self._lyrics_service = lyrics_service
        self._get_lyrics_providers = get_lyrics_providers
        self._lyrics_generation = 0
        self._on_seek = on_seek
        self._on_volume = on_volume
        self._on_shuffle_toggle = on_shuffle_toggle
        self._lyrics = None
        self._synced_times: list[float] = []
        self._line_labels: list[Gtk.Box] = []
        self._translit_labels: list[Gtk.Label] = []
        self._has_transliteration = False
        self._active_line = -1
        self._last_position = 0.0
        self._scroll_source: int | None = None
        self._scroll_anim: int | None = None
        self._manual_scroll_until = 0.0
        self._pending_line = -1
        self._updating_seek = False
        self._updating_volume = False
        self._updating_shuffle = False
        self._state = PlaybackState.STOPPED
        self._compact = False

        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        header.add_css_class("npv-header")
        eyebrow = Gtk.Label(label="NOW PLAYING", xalign=0.0)
        eyebrow.add_css_class("npv-eyebrow")
        header.append(eyebrow)

        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        header.append(spacer)

        self.close_btn = Gtk.Button.new_from_icon_name("view-restore-symbolic")
        self.close_btn.set_tooltip_text("Exit immersive view (Esc)")
        self.close_btn.add_css_class("npv-close")
        self.close_btn.connect("clicked", lambda _b: on_close())
        header.append(self.close_btn)
        self.append(header)

        clamp = Adw.Clamp(maximum_size=1060, tightening_threshold=760)
        clamp.set_vexpand(True)
        self.append(clamp)

        # A fixed split instead of Gtk.Paned: the rule between artwork and
        # lyrics is part of the layout, so it stays put and cannot be dragged
        # into an accidental layout.
        self.body = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        self.body.add_css_class("npv-body")
        self.body.set_vexpand(True)
        clamp.set_child(self.body)

        art = self._build_artwork()
        # Fixed art panel width gives the lyrics column the remaining space
        # and keeps the divider consistently left of centre.
        art.set_hexpand(False)
        art.set_size_request(440, -1)
        self.art = art
        self.body.append(art)

        self.divider = Gtk.Separator(orientation=Gtk.Orientation.VERTICAL)
        self.divider.add_css_class("npv-divider")
        self.divider.set_vexpand(True)
        self.body.append(self.divider)
        self.body.append(self._build_lyrics())
        self.append(self._build_controls(
            on_prev,
            on_play_pause,
            on_next,
            on_repeat_cycle,
            on_volume,
            on_mute_toggle,
            on_shuffle_toggle,
        ))

    # ------------------------------------------------------------------
    # Construction
    # ------------------------------------------------------------------
    def _build_artwork(self) -> Gtk.Widget:
        art = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        art.add_css_class("npv-art")
        art.set_valign(Gtk.Align.CENTER)
        art.set_halign(Gtk.Align.FILL)
        art.set_hexpand(False)

        self.cover = CoverArt(300, css_class="npv-cover")
        self.cover.set_halign(Gtk.Align.START)
        art.append(self.cover)

        # Song information is always pinned to the left edge of the immersive
        # panel, independent of window width; long text is truncated with an
        # ellipsis so it never pushes the centre or right areas.
        self.title_label = Gtk.Label(label="Not Playing", xalign=0.0)
        self.title_label.set_hexpand(True)
        self.title_label.set_wrap(False)
        self.title_label.set_ellipsize(Pango.EllipsizeMode.END)
        self.title_label.set_justify(Gtk.Justification.LEFT)
        self.title_label.set_max_width_chars(34)
        self.title_label.add_css_class("npv-title")
        art.append(self.title_label)

        self.artist_label = Gtk.Label(label="Select a track", xalign=0.0)
        self.artist_label.set_hexpand(True)
        self.artist_label.set_wrap(False)
        self.artist_label.set_ellipsize(Pango.EllipsizeMode.END)
        self.artist_label.set_justify(Gtk.Justification.LEFT)
        self.artist_label.set_max_width_chars(36)
        self.artist_label.add_css_class("npv-artist")
        art.append(self.artist_label)

        self.album_label = Gtk.Label(label="", xalign=0.0)
        self.album_label.set_hexpand(True)
        self.album_label.set_wrap(False)
        self.album_label.set_ellipsize(Pango.EllipsizeMode.END)
        self.album_label.set_justify(Gtk.Justification.LEFT)
        self.album_label.set_max_width_chars(36)
        self.album_label.add_css_class("npv-album")
        art.append(self.album_label)

        # Quality badges remain left-aligned with the cover and labels.
        self.quality_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.quality_box.add_css_class("npv-quality")
        self.quality_box.set_halign(Gtk.Align.START)
        self.quality_primary = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.quality_primary.set_halign(Gtk.Align.START)
        self.quality_secondary = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.quality_secondary.set_halign(Gtk.Align.START)
        self.quality_box.append(self.quality_primary)
        self.quality_box.append(self.quality_secondary)
        self.quality_box.set_visible(False)
        art.append(self.quality_box)
        return art

    @staticmethod
    def _quality_chip(tag: QualityTag) -> Gtk.Label:
        chip = Gtk.Label(label=tag.text)
        chip.add_css_class("quality-chip")
        chip.add_css_class(tag.css_class)
        chip.set_valign(Gtk.Align.CENTER)
        if tag.tooltip:
            chip.set_tooltip_text(tag.tooltip)
        return chip

    def _render_quality(self, track: Track | None) -> None:
        for row in (self.quality_primary, self.quality_secondary):
            while (child := row.get_first_child()) is not None:
                row.remove(child)

        if track is None:
            self.quality_box.set_visible(False)
            return

        primary_classes = {"format", "depth", "rate", "bitrate"}
        tags = quality_tags(track)
        primary = [tag for tag in tags if tag.css_class in primary_classes]
        secondary = [tag for tag in tags if tag.css_class not in primary_classes]

        for tag in primary:
            self.quality_primary.append(self._quality_chip(tag))
        for tag in secondary:
            self.quality_secondary.append(self._quality_chip(tag))

        self.quality_primary.set_visible(bool(primary))
        self.quality_secondary.set_visible(bool(secondary))
        self.quality_box.set_visible(bool(tags))

    def _build_lyrics(self) -> Gtk.Widget:
        column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        column.add_css_class("npv-lyrics")
        column.set_hexpand(True)
        column.set_vexpand(True)

        # An Overlay keeps "Lyrics" centred on the whole column. A plain Box
        # would centre it only in the space left of the toggle button, which
        # visibly pushed the heading toward the left edge.
        lyrics_header = Gtk.Overlay()
        lyrics_header.add_css_class("npv-lyrics-header")
        heading = Gtk.Label(label="Lyrics", xalign=0.5)
        heading.add_css_class("npv-section")
        heading.set_hexpand(True)
        heading.set_halign(Gtk.Align.CENTER)
        lyrics_header.set_child(heading)

        self.translit_btn = Gtk.ToggleButton(label="Transliteration")
        self.translit_btn.set_active(True)
        self.translit_btn.set_tooltip_text("Show transliteration under each line")
        self.translit_btn.add_css_class("flat")
        self.translit_btn.add_css_class("npv-translit-toggle")
        self.translit_btn.set_valign(Gtk.Align.CENTER)
        self.translit_btn.connect("toggled", self._on_translit_toggled)
        toggle_slot = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        toggle_slot.add_css_class("npv-translit-slot")
        toggle_slot.set_halign(Gtk.Align.END)
        toggle_slot.set_valign(Gtk.Align.CENTER)
        toggle_slot.append(self.translit_btn)
        lyrics_header.add_overlay(toggle_slot)
        column.append(lyrics_header)

        self.lyrics_scroller = Gtk.ScrolledWindow()
        self.lyrics_scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.lyrics_scroller.set_vexpand(True)
        self.lyrics_scroller.set_hexpand(True)
        self.lyrics_scroller.set_has_frame(False)
        self.lyrics_scroller.add_css_class("npv-lyrics-scroll")
        scroll_ctrl = Gtk.EventControllerScroll(
            flags=Gtk.EventControllerScrollFlags.VERTICAL
        )
        scroll_ctrl.connect("scroll", self._on_user_scroll)
        self.lyrics_scroller.add_controller(scroll_ctrl)

        self.lyrics_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.lyrics_box.add_css_class("npv-lyrics-box")
        self.lyrics_scroller.set_child(self.lyrics_box)
        column.append(self.lyrics_scroller)

        return column

    def _build_controls(
        self,
        on_prev: Callable[[], None],
        on_play_pause: Callable[[], None],
        on_next: Callable[[], None],
        on_repeat_cycle: Callable[[], None],
        on_volume: Callable[[float], None],
        on_mute_toggle: Callable[[bool], None],
        on_shuffle_toggle: Callable[[bool], None],
    ) -> Gtk.Widget:
        area = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        area.add_css_class("npv-controls")
        area.set_halign(Gtk.Align.CENTER)
        area.set_size_request(560, -1)
        self.control_area = area

        seek_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.pos_label = Gtk.Label(label="0:00")
        self.pos_label.add_css_class("numeric")
        self.pos_label.add_css_class("npv-time")

        self.seek_scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0.0, 100.0, 1.0)
        self.seek_scale.set_draw_value(False)
        self.seek_scale.set_hexpand(True)
        self.seek_scale.add_css_class("npv-seek")
        self.seek_scale.connect("value-changed", self._on_seek_changed)

        self.dur_label = Gtk.Label(label="0:00")
        self.dur_label.add_css_class("numeric")
        self.dur_label.add_css_class("npv-time")

        seek_row.append(self.pos_label)
        seek_row.append(self.seek_scale)
        seek_row.append(self.dur_label)
        area.append(seek_row)

        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        row.add_css_class("npv-transport")
        row.set_halign(Gtk.Align.CENTER)

        self.shuffle_btn = Gtk.ToggleButton()
        self.shuffle_btn.set_icon_name("media-playlist-shuffle-symbolic")
        self.shuffle_btn.set_tooltip_text("Shuffle")
        self.shuffle_btn.add_css_class("npv-transport-btn")
        self.shuffle_btn.connect("toggled", self._on_shuffle_toggled)
        row.append(self.shuffle_btn)

        prev_btn = Gtk.Button.new_from_icon_name("media-skip-backward-symbolic")
        prev_btn.set_tooltip_text("Previous (Ctrl+Left)")
        prev_btn.add_css_class("npv-transport-btn")
        prev_btn.connect("clicked", lambda _b: on_prev())
        row.append(prev_btn)

        self.play_icon = CrossfadeIcon(_PLAY_ICON, pixel_size=22)
        self.play_btn = Gtk.Button()
        self.play_btn.set_child(self.play_icon)
        self.play_btn.set_tooltip_text("Play / Pause (Space)")
        self.play_btn.add_css_class("suggested-action")
        self.play_btn.add_css_class("npv-play")
        self.play_btn.connect("clicked", lambda _b: on_play_pause())
        row.append(self.play_btn)

        next_btn = Gtk.Button.new_from_icon_name("media-skip-forward-symbolic")
        next_btn.set_tooltip_text("Next (Ctrl+Right)")
        next_btn.add_css_class("npv-transport-btn")
        next_btn.connect("clicked", lambda _b: on_next())
        row.append(next_btn)

        self.repeat_icon = CrossfadeIcon("media-playlist-repeat-symbolic")
        self.repeat_btn = Gtk.Button()
        self.repeat_btn.set_child(self.repeat_icon)
        self.repeat_btn.set_tooltip_text("Repeat: Off")
        self.repeat_btn.add_css_class("npv-transport-btn")
        self.repeat_btn.connect("clicked", lambda _b: on_repeat_cycle())
        row.append(self.repeat_btn)

        row.append(Gtk.Separator(orientation=Gtk.Orientation.VERTICAL))

        self.volume_icon = CrossfadeIcon("audio-volume-high-symbolic")
        self.mute_btn = Gtk.ToggleButton()
        self.mute_btn.set_child(self.volume_icon)
        self.mute_btn.set_tooltip_text("Mute")
        self.mute_btn.add_css_class("npv-transport-btn")
        self.mute_btn.connect("toggled", lambda b: on_mute_toggle(b.get_active()))
        row.append(self.mute_btn)

        self.volume_scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0.0, 1.0, 0.02)
        self.volume_scale.set_draw_value(False)
        self.volume_scale.set_size_request(96, -1)
        self.volume_scale.set_valign(Gtk.Align.CENTER)
        self.volume_scale.add_css_class("npv-volume")
        self.volume_scale.connect("value-changed", self._on_volume_changed)
        row.append(self.volume_scale)

        area.append(row)
        return area

    # ------------------------------------------------------------------
    # Callbacks
    # ------------------------------------------------------------------
    def _on_seek_changed(self, scale: Gtk.Scale) -> None:
        if not self._updating_seek:
            self._last_position = scale.get_value()
            if self._lyrics is not None:
                self._set_active_line(self._line_for_time(self._last_position))
            self._on_seek(self._last_position)

    def _on_volume_changed(self, scale: Gtk.Scale) -> None:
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
        # A late network result must never overwrite a newer track's lyrics.
        self._lyrics_generation += 1
        generation = self._lyrics_generation

        if track is None:
            self.title_label.set_text("Not Playing")
            self.artist_label.set_text("Select a track")
            self.album_label.set_text("")
            self._render_quality(None)
            self.cover.set_icon("audio-x-generic-symbolic")
            self._render_lyrics(None)
            return

        self.title_label.set_text(track.title)
        self.artist_label.set_text(track.artist_name)
        self.album_label.set_text(track.album_title)
        self._render_quality(track)
        if track.cover_path and Path(track.cover_path).exists():
            self.cover.set_from_file(track.cover_path)
        else:
            self.cover.set_icon("audio-x-generic-symbolic")

        lyrics = self._lyrics_service.get(track)
        if lyrics is not None:
            self._render_lyrics(lyrics)
            return

        providers = self._get_lyrics_providers()
        if not providers:
            self._render_lyrics(None)
            return

        self._render_lyrics(None, searching=True)
        self._lyrics_service.search_online(
            track,
            providers,
            lambda result: GLib.idle_add(self._apply_online_lyrics, generation, result),
        )

    def _apply_online_lyrics(self, generation: int, lyrics: Lyrics | None) -> bool:
        if generation == self._lyrics_generation:
            self._render_lyrics(lyrics)
        return GLib.SOURCE_REMOVE

    def set_state(self, state: PlaybackState) -> None:
        self._state = state
        self.play_icon.set_icon(_PAUSE_ICON if state == PlaybackState.PLAYING else _PLAY_ICON)

    def set_position(self, position: float, duration: float) -> None:
        if not self.get_visible():
            return
        self._updating_seek = True
        try:
            upper = max(duration, 1.0)
            self.seek_scale.set_range(0.0, upper)
            self.seek_scale.set_value(min(position, upper))
            self.pos_label.set_text(format_duration(position))
            self.dur_label.set_text(format_duration(duration))
        finally:
            self._updating_seek = False
        self._last_position = position
        index = self._line_for_time(position)
        if index != self._active_line:
            self._set_active_line(index)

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

    def set_repeat_mode(self, mode: RepeatMode) -> None:
        self.repeat_btn.remove_css_class("accent")
        if mode == RepeatMode.OFF:
            self.repeat_icon.set_icon("media-playlist-repeat-symbolic")
            self.repeat_btn.set_tooltip_text("Repeat: Off")
        elif mode == RepeatMode.ALL:
            self.repeat_icon.set_icon("media-playlist-repeat-symbolic")
            self.repeat_btn.set_tooltip_text("Repeat: All")
            self.repeat_btn.add_css_class("accent")
        else:
            self.repeat_icon.set_icon("media-playlist-repeat-song-symbolic")
            self.repeat_btn.set_tooltip_text("Repeat: One")
            self.repeat_btn.add_css_class("accent")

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

    def set_width_density(self, width: int) -> None:
        """Keep the divider left of centre while preserving lyrics space."""
        self.art.set_size_request(280 if width <= 860 else 440, -1)

    def set_compact_height(self, compact: bool) -> None:
        """Drop the large artwork on short windows so lyrics and controls fit."""
        if compact == self._compact:
            return
        self._compact = compact
        # Keep the fixed-left song info visible even in compact windows;
        # shrink the artwork and hide secondary metadata instead.
        self.cover.set_size_request(120 if compact else 300, 120 if compact else 300)
        self.album_label.set_visible(not compact)
        if compact:
            self.quality_box.set_visible(False)
        else:
            has_quality = any(
                row.get_first_child() is not None
                for row in (self.quality_primary, self.quality_secondary)
            )
            self.quality_box.set_visible(has_quality)
        self.divider.set_visible(True)

    # ------------------------------------------------------------------
    # Lyrics rendering
    # ------------------------------------------------------------------
    def _render_lyrics(self, lyrics: Lyrics | None, searching: bool = False) -> None:
        while child := self.lyrics_box.get_first_child():
            self.lyrics_box.remove(child)
        self._lyrics = lyrics
        self._line_labels = []
        self._translit_labels = []
        self._has_transliteration = False
        self._synced_times = []
        self._active_line = -1
        self._last_position = 0.0

        if lyrics is None or lyrics.is_empty:
            self._sync_translit_toggle()
            empty = Gtk.Label(
                label="Searching online lyrics…" if searching else "No lyrics for this track.",
                xalign=0.5,
                wrap=True,
            )
            empty.set_justify(Gtk.Justification.CENTER)
            empty.add_css_class("npv-lyrics-empty")
            self.lyrics_box.append(empty)
            hint = Gtk.Label(
                label=(
                    "Checking lrc.red, Zarz-LRC, LyricsPlus, BetterLyrics and LRCLIB."
                    if searching
                    else "Add a matching .lrc file next to the audio file, or embed lyrics in the track's tags."
                ),
                xalign=0.5,
                wrap=True,
            )
            hint.set_justify(Gtk.Justification.CENTER)
            hint.add_css_class("npv-lyrics-hint")
            self.lyrics_box.append(hint)
            return

        self._has_transliteration = any(
            (line.transliteration or "").strip() for line in lyrics.lines
        )
        show_translit = self.translit_btn.get_active()

        for line in lyrics.lines:
            # One timestamp is one block: the original line and its
            # transliteration move, highlight and auto-scroll together.
            block = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            block.add_css_class("npv-line-block")
            original = Gtk.Label(label=line.text, xalign=0.5)
            original.set_wrap(True)
            original.set_justify(Gtk.Justification.CENTER)
            original.add_css_class("npv-line")
            if not lyrics.synced:
                original.add_css_class("npv-line-plain")
            block.append(original)

            # x-romaji tags are a fallback when automatic transliteration
            # could not be produced for the line.
            transliteration = (line.transliteration or line.romaji or "").strip()
            if transliteration:
                translit_label = Gtk.Label(label=transliteration, xalign=0.5)
                translit_label.set_wrap(True)
                translit_label.set_justify(Gtk.Justification.CENTER)
                translit_label.add_css_class("npv-transliteration")
                translit_label.set_visible(show_translit)
                block.append(translit_label)
                self._translit_labels.append(translit_label)

            # English translation belongs to the same timestamp block, right
            # below romaji / pinyin / romaja, instead of a separate footer.
            translation = (line.translation or "").strip()
            if translation:
                translation_label = Gtk.Label(label=translation, xalign=0.5)
                translation_label.set_wrap(True)
                translation_label.set_justify(Gtk.Justification.CENTER)
                translation_label.add_css_class("npv-translation")
                block.append(translation_label)

            self.lyrics_box.append(block)
            if lyrics.synced:
                self._line_labels.append(block)
                self._synced_times.append(line.time or 0.0)

        self._sync_translit_toggle()
        if lyrics.synced:
            self._set_active_line(self._line_for_time(0.0))

    def _on_translit_toggled(self, button: Gtk.ToggleButton) -> None:
        visible = button.get_active()
        for label in self._translit_labels:
            label.set_visible(visible)
        self._sync_translit_toggle()

    def _sync_translit_toggle(self) -> None:
        available = self._has_transliteration and self._translit_labels != []
        # The button stays clickable even without CJK text: it is a display
        # preference that also applies to the next track. Only the tooltip
        # explains that this particular track has no transliteration.
        if available and self.translit_btn.get_active():
            self.translit_btn.set_tooltip_text("Hide transliteration under lyrics")
        elif available:
            self.translit_btn.set_tooltip_text("Show transliteration under each line")
        else:
            self.translit_btn.set_tooltip_text(
                "No transliteration for this track — preference applies to other tracks"
            )

    def _line_for_time(self, position: float) -> int:
        if not self._synced_times:
            return -1
        index = bisect.bisect_right(self._synced_times, position + 0.12) - 1
        return max(0, index)

    def _set_active_line(self, index: int) -> None:
        if index == self._active_line:
            return
        if 0 <= self._active_line < len(self._line_labels):
            self._line_labels[self._active_line].remove_css_class("active")
        self._active_line = index
        if 0 <= index < len(self._line_labels):
            # The whole line is the sync unit: the active line is emphasised
            # once, instead of bolding individual words from enhanced LRC.
            self._line_labels[index].add_css_class("active")
            self._queue_scroll(index)

    def _queue_scroll(self, index: int) -> None:
        self._pending_line = index
        if self._scroll_source is None:
            self._scroll_source = GLib.idle_add(self._scroll_to_active)

    def _on_user_scroll(
        self, _ctrl: Gtk.EventControllerScroll, _dx: float, _dy: float
    ) -> bool:
        # Give the user a short window to browse other lyrics without the
        # automatic scroll fighting their gesture.
        self._manual_scroll_until = time.monotonic() + 2.5
        self._cancel_scroll_anim()
        return False

    def _cancel_scroll_anim(self) -> None:
        if self._scroll_anim is not None:
            GLib.source_remove(self._scroll_anim)
            self._scroll_anim = None

    def _scroll_to_active(self) -> bool:
        self._scroll_source = None
        if time.monotonic() < self._manual_scroll_until:
            return GLib.SOURCE_REMOVE
        index = self._pending_line
        if not 0 <= index < len(self._line_labels) or not self.lyrics_scroller.get_mapped():
            return GLib.SOURCE_REMOVE
        label = self._line_labels[index]
        allocation = label.get_allocation()
        adjustment = self.lyrics_scroller.get_vadjustment()
        target = allocation.y + allocation.height / 2 - adjustment.get_page_size() / 2
        upper = max(0.0, adjustment.get_upper() - adjustment.get_page_size())
        target = max(0.0, min(target, upper))
        start_value = adjustment.get_value()
        if abs(target - start_value) < 1.0:
            return GLib.SOURCE_REMOVE
        settings = Gtk.Settings.get_default()
        animate = bool(settings.get_property("gtk-enable-animations")) if settings else True
        if not animate:
            adjustment.set_value(target)
            return GLib.SOURCE_REMOVE

        self._cancel_scroll_anim()
        start_time = time.monotonic()
        duration = 0.24

        def _tick() -> bool:
            if time.monotonic() < self._manual_scroll_until:
                self._scroll_anim = None
                return GLib.SOURCE_REMOVE
            progress = min(1.0, (time.monotonic() - start_time) / duration)
            eased = 1.0 - (1.0 - progress) ** 3
            adjustment.set_value(start_value + (target - start_value) * eased)
            if progress >= 1.0:
                self._scroll_anim = None
                return GLib.SOURCE_REMOVE
            return GLib.SOURCE_CONTINUE

        self._scroll_anim = GLib.timeout_add(16, _tick)
        return GLib.SOURCE_REMOVE
