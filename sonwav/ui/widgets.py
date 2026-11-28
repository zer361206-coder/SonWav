"""Reusable animated widgets used across SonWav's UI."""

from __future__ import annotations

import math

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GdkPixbuf, GLib, Gtk


def action_row(title: str = "", subtitle: str = "") -> Adw.ActionRow:
    """Build an ActionRow that shows text literally instead of Pango markup.

    Adw.ActionRow parses titles/subtitles as markup by default, so values like
    ``Peaky & Peaky`` or Japanese titles containing ``&`` silently render as
    empty rows. Disabling markup keeps every track, artist and folder name
    readable.
    """

    row = Adw.ActionRow()
    row.set_use_markup(False)
    row.set_title(title)
    row.set_subtitle(subtitle)
    return row


class CoverArt(Gtk.Overlay):
    """A square cover that masks its artwork to the container's radius.

    Artwork is pre-scaled to the box size and drawn by a ``Gtk.Picture``;
    ``Gtk.Overflow.HIDDEN`` gives it the same rounded edge as the surrounding
    surface, with no extra ring or border drawn on top of it.

    The artwork lives in the overlay's main child, which always receives the
    full square. Keeping the child non-expanding (instead of using hexpand)
    stops the cover from expanding inside ``Adw.ActionRow``, where it would
    shove the album list out of alignment.
    """

    def __init__(self, size: int = 42, css_class: str = "cover-art") -> None:
        super().__init__()
        self._size = size
        self.set_size_request(size, size)
        self.set_valign(Gtk.Align.CENTER)
        self.set_halign(Gtk.Align.CENTER)
        self.set_overflow(Gtk.Overflow.HIDDEN)
        self.add_css_class(css_class)
        self.set_icon("audio-x-generic-symbolic")

    def set_icon(self, icon_name: str) -> None:
        image = Gtk.Image.new_from_icon_name(icon_name)
        image.set_pixel_size(max(16, round(self._size * 0.44)))
        image.set_halign(Gtk.Align.FILL)
        image.set_valign(Gtk.Align.FILL)
        self._replace(image)

    def set_from_file(self, path: str) -> None:
        try:
            pixbuf = GdkPixbuf.Pixbuf.new_from_file_at_scale(
                path, self._size, self._size, True
            )
        except (GLib.Error, ValueError):
            self.set_icon("audio-x-generic-symbolic")
            return

        picture = Gtk.Picture.new_for_pixbuf(pixbuf)
        picture.set_content_fit(Gtk.ContentFit.COVER)
        picture.set_can_shrink(True)
        # A Picture's natural size follows the image file. Pre-scaling gives it
        # the box's size instead, and filling the box stops COVER from cropping
        # the artwork off-centre. No hexpand here: an expanding child would
        # make CoverArt expand inside Adw.ActionRow and misalign album covers.
        picture.set_halign(Gtk.Align.FILL)
        picture.set_valign(Gtk.Align.FILL)
        self._replace(picture)

    def _replace(self, child: Gtk.Widget) -> None:
        if self.get_child() is not None:
            self.set_child(None)
        self.set_child(child)


class Equalizer(Gtk.Box):
    """Three bars that pulse while a track is playing.

    A CSS keyframe animation is smooth but redraws at 60 fps for as long as
    playback lasts. Stepping a handful of discrete levels on a slow timer
    looks just as lively and costs a fraction of the CPU.
    """

    _LEVEL_CLASSES = ("eq-l0", "eq-l1", "eq-l2", "eq-l3", "eq-l4")
    _IDLE_LEVEL = 1
    _INTERVAL_MS = 90

    def __init__(self) -> None:
        super().__init__(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
        self.add_css_class("eq")
        self.set_valign(Gtk.Align.CENTER)
        self.set_halign(Gtk.Align.CENTER)

        self._bars: list[Gtk.Box] = []
        self._levels = [self._IDLE_LEVEL] * 3
        self._active = False
        self._timer_id: int | None = None
        self._phase = 0

        for _ in range(3):
            bar = Gtk.Box()
            bar.add_css_class("eq-bar")
            bar.add_css_class(self._LEVEL_CLASSES[self._IDLE_LEVEL])
            bar.set_size_request(3, 14)
            bar.set_valign(Gtk.Align.END)
            self.append(bar)
            self._bars.append(bar)

    def set_active(self, active: bool) -> None:
        """Animate only while this indicator is the visible, playing row."""

        if active == self._active:
            return
        self._active = active

        settings = Gtk.Settings.get_default()
        animations_enabled = settings is None or settings.get_property("gtk-enable-animations")

        if active and animations_enabled:
            self._phase = 0
            self._timer_id = GLib.timeout_add(self._INTERVAL_MS, self._tick)
        else:
            if self._timer_id is not None:
                GLib.source_remove(self._timer_id)
                self._timer_id = None
            self._set_levels((self._IDLE_LEVEL,) * 3)

    def _tick(self) -> bool:
        self._phase += 1
        levels = (
            self._quantize(abs(math.sin(self._phase * 0.55))),
            self._quantize(abs(math.sin(self._phase * 0.37 + 1.1))),
            self._quantize(abs(math.sin(self._phase * 0.47 + 2.3))),
        )
        self._set_levels(levels)
        return GLib.SOURCE_CONTINUE

    def _quantize(self, value: float) -> int:
        return min(len(self._LEVEL_CLASSES) - 1, int(value * len(self._LEVEL_CLASSES)))

    def _set_levels(self, levels: tuple[int, int, int]) -> None:
        for bar, level, previous in zip(self._bars, levels, self._levels):
            if level == previous:
                continue
            bar.remove_css_class(self._LEVEL_CLASSES[previous])
            bar.add_css_class(self._LEVEL_CLASSES[level])
        self._levels = list(levels)


class PlaybackIndicator(Gtk.Stack):
    """Swaps between a track number and an animated equalizer."""

    def __init__(self, number: str = "") -> None:
        super().__init__()
        self.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self.set_transition_duration(180)
        self.set_size_request(24, -1)

        self._number = Gtk.Label(label=number, xalign=0.5)
        self._number.add_css_class("numeric")
        self._number.add_css_class("dim-label")

        self._equalizer = Equalizer()

        self.add_named(self._number, "number")
        self.add_named(self._equalizer, "eq")
        self.set_visible_child_name("number")

    def set_number(self, number: str) -> None:
        self._number.set_text(number)

    def set_state(self, now_playing: bool, playing: bool) -> None:
        # Only the active, playing row animates; hidden equalizers are inert.
        self._equalizer.set_active(now_playing and playing)
        self.set_visible_child_name("eq" if now_playing else "number")


class CrossfadeIcon(Gtk.Stack):
    """A small icon that crossfades whenever its icon name changes."""

    def __init__(self, icon_name: str, pixel_size: int = 16) -> None:
        super().__init__()
        self.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self.set_transition_duration(150)
        self.set_valign(Gtk.Align.CENTER)
        self.set_halign(Gtk.Align.CENTER)

        self._pixel_size = pixel_size
        self._icons: dict[str, Gtk.Image] = {}
        self._current = ""

        self.set_icon(icon_name, animate=False)

    def set_icon(self, icon_name: str, animate: bool = True) -> bool:
        """Show *icon_name* and report whether the icon actually changed."""

        if icon_name == self._current:
            return False

        image = self._icons.get(icon_name)
        if image is None:
            image = Gtk.Image.new_from_icon_name(icon_name)
            image.set_pixel_size(self._pixel_size)
            self.add_named(image, icon_name)
            self._icons[icon_name] = image

        self._current = icon_name
        if not animate:
            self.set_transition_type(Gtk.StackTransitionType.NONE)
            self.set_visible_child_name(icon_name)
            self.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        else:
            self.set_visible_child_name(icon_name)
        return True


def flat_icon_button(icon_name: str, tooltip: str, css_class: str = "row-action") -> Gtk.Button:
    """Build a compact, flat icon button used inside list rows."""

    button = Gtk.Button.new_from_icon_name(icon_name)
    button.set_tooltip_text(tooltip)
    button.set_valign(Gtk.Align.CENTER)
    button.add_css_class("flat")
    button.add_css_class(css_class)
    return button
