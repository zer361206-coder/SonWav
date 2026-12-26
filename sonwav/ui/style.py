"""Application-wide CSS and motion system for SonWav.

All visual polish lives here so widgets stay focused on behaviour. The
stylesheet relies on GTK's CSS transitions and on the colour names provided by
libadwaita, which keeps it correct in both light and dark themes.

Hallmark pass: app screen, density first, accent only for state. Motion is
limited to short fades and small rises on headers, because animating a whole
list page repaints hundreds of rows and is the main source of jank.
"""

from __future__ import annotations

import logging

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gdk, Gtk

logger = logging.getLogger(__name__)

APP_CSS = """
/* Hallmark · checked: 2026-11-23 · genre: modern-minimal (inferred) · scope: app
 * floor: 0 FAIL (self-checked) · fixed: 2a 4 10a 11 12 15 24 26a 27 29 48 63
 * built: the project · redesign: polish · v2.0.0 */

/* ------------------------------------------------------------------ */
/* Tokens                                                              */
/* ------------------------------------------------------------------ */
@define-color sw_surface alpha(@window_fg_color, 0.030);
@define-color sw_surface_hover alpha(@window_fg_color, 0.055);
@define-color sw_surface_active alpha(@window_fg_color, 0.085);
@define-color sw_hairline alpha(@window_fg_color, 0.090);
@define-color sw_divider alpha(@window_fg_color, 0.140);
@define-color sw_muted alpha(@window_fg_color, 0.640);
@define-color sw_accent_soft alpha(@accent_bg_color, 0.130);
@define-color sw_accent_soft_hover alpha(@accent_bg_color, 0.190);
@define-color sw_focus alpha(@accent_bg_color, 0.920);

/* ------------------------------------------------------------------ */
/* Motion: state, not decoration                                       */
/* ------------------------------------------------------------------ */
@keyframes sw-fade-in {
  from { opacity: 0; }
  to   { opacity: 1; }
}

@keyframes sw-rise {
  from { opacity: 0; transform: translateY(3px); }
  to   { opacity: 1; transform: translateY(0); }
}

@keyframes sw-cover-fade {
  from { opacity: 0.45; }
  to   { opacity: 1; }
}

@keyframes sw-aux-in {
  from { opacity: 0; transform: translateY(2px); }
  to   { opacity: 1; transform: translateY(0); }
}

/* Only opacity and transform animate: GSK composites these on the GPU
 * without re-layout, so line changes stay smooth and cheap. */
.header-enter { animation: sw-rise 220ms cubic-bezier(0.22, 0.61, 0.36, 1) both; }
.track-change { animation: sw-rise 260ms cubic-bezier(0.22, 0.61, 0.36, 1) both; }
.np-artist.track-change { animation: sw-fade-in 280ms cubic-bezier(0.22, 0.61, 0.36, 1) both; }
.swap { animation: sw-cover-fade 300ms cubic-bezier(0.22, 0.61, 0.36, 1) both; }
.aux-swap { animation: sw-aux-in 240ms cubic-bezier(0.22, 0.61, 0.36, 1) both; }

.reduce-motion .header-enter,
.reduce-motion .track-change,
.reduce-motion .swap,
.reduce-motion .aux-swap {
  animation: none;
}

/* ------------------------------------------------------------------ */
/* Interaction states                                                  */
/* ------------------------------------------------------------------ */
button,
togglebutton,
dropdown,
entry,
spinbutton,
switch,
row,
scale slider {
  transition: background-color 140ms ease-out,
              color 140ms ease-out,
              opacity 140ms ease-out,
              transform 120ms ease-out,
              box-shadow 140ms ease-out;
}

button:active,
togglebutton:active {
  transform: scale(0.98);
}

button:disabled,
entry:disabled,
scale:disabled {
  opacity: 0.50;
}

/* A focus ring appears instantly, never fades. */
button:focus-visible,
togglebutton:focus-visible,
dropdown:focus-visible,
entry:focus-visible,
spinbutton:focus-visible,
switch:focus-visible,
scale:focus-visible,
row:focus-visible,
.track-row:focus-visible,
.queue-row:focus-visible {
  outline-color: @sw_focus;
  outline-style: solid;
  outline-width: 2px;
  outline-offset: 1px;
}

.reduce-motion button,
.reduce-motion togglebutton,
.reduce-motion dropdown,
.reduce-motion entry,
.reduce-motion spinbutton,
.reduce-motion switch,
.reduce-motion row,
.reduce-motion scale slider {
  transition: none;
}

/* ------------------------------------------------------------------ */
/* Shell                                                               */
/* ------------------------------------------------------------------ */
headerbar {
  box-shadow: none;
  border-bottom: 1px solid @sw_hairline;
}

.window-title {
  transition: opacity 160ms ease-out;
}

/* ------------------------------------------------------------------ */
/* Sidebar                                                             */
/* ------------------------------------------------------------------ */
.sidebar {
  background-color: @sw_surface;
  border-right: 1px solid @sw_hairline;
}

.sidebar-row {
  border-radius: 8px;
  margin: 1px 8px;
  transition: background-color 140ms ease-out;
}

.sidebar-row:hover {
  background-color: @sw_surface_hover;
}

.sidebar-row.nav-active {
  background-color: @sw_accent_soft;
}

.sidebar-icon {
  color: alpha(@window_fg_color, 0.85);
}

.sidebar-indicator {
  background-color: @accent_bg_color;
  border-radius: 999px;
}

.sidebar-row.nav-active image {
  color: @accent_bg_color;
}

.sidebar-row.nav-active label {
  color: @accent_bg_color;
  font-weight: 600;
}

/* ------------------------------------------------------------------ */
/* Track list                                                          */
/* ------------------------------------------------------------------ */
.track-list,
.queue-list {
  background: transparent;
}

.track-row {
  border-radius: 10px;
  margin: 2px 6px;
}

.track-row:hover {
  background-color: @sw_surface_hover;
}

.track-row:selected,
listview.track-list > .track-row:selected {
  background-color: @sw_surface_active;
}

.track-row.now-playing,
.track-row.now-playing:selected {
  background-color: @sw_accent_soft;
  box-shadow: inset 3px 0 0 @accent_bg_color;
}

.track-row.now-playing .track-title {
  color: @accent_bg_color;
}

.track-title {
  font-weight: 600;
  transition: color 140ms ease-out;
}

.track-meta {
  font-size: 0.84em;
  color: @sw_muted;
}

.track-duration {
  font-feature-settings: "tnum";
  color: @sw_muted;
}

.row-actions {
  opacity: 0.38;
  transition: opacity 140ms ease-out;
}

.track-row:hover .row-actions,
.track-row.now-playing .row-actions {
  opacity: 1;
}

.row-action {
  min-width: 26px;
  min-height: 26px;
  padding: 3px;
  border-radius: 7px;
}

.row-action:hover {
  background-color: @sw_surface_hover;
}

/* Equalizer shown on the row that is currently playing. */
.eq {
  min-width: 18px;
  min-height: 16px;
}

.eq-bar {
  min-width: 3px;
  min-height: 14px;
  border-radius: 2px;
  background-color: @accent_bg_color;
  transform-origin: center bottom;
  transform: scaleY(0.40);
  transition: transform 180ms ease-out;
}

/* Discrete levels stepped by Equalizer at a low, cheap frame rate. */
.eq-l0 { transform: scaleY(0.28); }
.eq-l1 { transform: scaleY(0.44); }
.eq-l2 { transform: scaleY(0.62); }
.eq-l3 { transform: scaleY(0.80); }
.eq-l4 { transform: scaleY(1.00); }

/* ------------------------------------------------------------------ */
/* Queue and playlists                                                 */
/* ------------------------------------------------------------------ */
.queue-row,
.playlist-track-row {
  border-radius: 10px;
  margin: 2px 6px;
  transition: background-color 140ms ease-out;
}

.queue-row:hover,
.playlist-track-row:hover {
  background-color: @sw_surface_hover;
}

.queue-row.now-playing,
.playlist-track-row.now-playing {
  background-color: @sw_accent_soft;
  box-shadow: inset 3px 0 0 @accent_bg_color;
}

.queue-row.now-playing .title,
.playlist-track-row.now-playing .title {
  color: @accent_bg_color;
  font-weight: 700;
}

.playlist-row {
  border-radius: 8px;
  transition: background-color 140ms ease-out;
}

.playlist-row:hover {
  background-color: @sw_surface_hover;
}

/* ------------------------------------------------------------------ */
/* Now playing bar                                                     */
/* ------------------------------------------------------------------ */
.now-playing-bar {
  background-color: @sw_surface;
  border-top: 1px solid @sw_hairline;
  padding: 4px 14px;
}

.np-cover {
  border-radius: 8px;
  background-color: @sw_surface_active;
}

.np-title {
  font-size: 0.92em;
  font-weight: 600;
  transition: color 140ms ease-out;
}

.np-title.now-playing {
  color: @accent_bg_color;
}

.np-artist {
  font-size: 0.8em;
}

.transport-btn {
  min-width: 26px;
  min-height: 26px;
  padding: 1px;
  border-radius: 999px;
}

.transport-btn:hover {
  background-color: @sw_surface_hover;
}

.play-button {
  min-width: 30px;
  min-height: 30px;
  border-radius: 999px;
  padding: 0;
}

.np-seek {
  min-height: 14px;
}

.np-seek trough,
.np-volume trough {
  min-height: 3px;
  border-radius: 999px;
}

.np-time {
  font-size: 0.72em;
  min-width: 30px;
}

/* ------------------------------------------------------------------ */
/* Browser pages                                                       */
/* ------------------------------------------------------------------ */
.browser-page {
  background: transparent;
}

.browser-row {
  transition: background-color 140ms ease-out;
}

.browser-cover {
  border-radius: 8px;
  background-color: @sw_surface_active;
}

/* ------------------------------------------------------------------ */
/* Album / Artist detail pages                                         */
/* ------------------------------------------------------------------ */
.detail-hero {
  background-color: @sw_surface;
  border: 1px solid @sw_hairline;
  border-radius: 14px;
  padding: 14px;
}

.detail-cover {
  border-radius: 12px;
  background-color: @sw_surface_active;
}

.detail-eyebrow {
  font-size: 0.72em;
  font-weight: 700;
  color: @sw_muted;
}

.detail-title {
  font-size: 1.50em;
  font-weight: 700;
  color: @window_fg_color;
}

.detail-meta {
  font-size: 0.90em;
  color: @sw_muted;
}

.crumb-button {
  padding: 3px 6px;
  min-height: 26px;
}

.crumb-current {
  font-weight: 600;
  color: @window_fg_color;
}

/* ------------------------------------------------------------------ */
/* Multi-select mode                                                   */
/* ------------------------------------------------------------------ */
.selection-bar {
  background-color: @sw_surface;
  border: 1px solid @sw_hairline;
  border-radius: 10px;
  padding: 6px 8px;
}

.track-check {
  min-width: 20px;
  min-height: 20px;
  margin-right: 2px;
}

.select-toggle:checked {
  background-color: @sw_accent_soft;
  color: @accent_color;
}

.track-row.selected,
.track-row.selected:hover {
  background-color: @sw_accent_soft;
}

.track-row.now-playing.selected {
  background-color: @sw_accent_soft_hover;
}

.track-row.selected .track-title {
  color: @accent_color;
}

/* ------------------------------------------------------------------ */
/* Status banners and empty states                                     */
/* ------------------------------------------------------------------ */
.scan-banner {
  background-color: @sw_accent_soft;
  border-radius: 10px;
  padding: 8px 12px;
}

.empty-state {
  color: @sw_muted;
}

/* ------------------------------------------------------------------ */
/* Full screen now playing                                             */
/* ------------------------------------------------------------------ */
.npv {
  background-color: @window_bg_color;
  padding: 18px 28px 20px;
}

.npv-header {
  padding: 0 2px;
}

.npv-eyebrow {
  font-size: 0.72em;
  font-weight: 700;
  color: @sw_muted;
}

.npv-close {
  min-width: 34px;
  min-height: 34px;
  padding: 0;
  border-radius: 999px;
}

.npv-close:hover {
  background-color: @sw_surface_hover;
}

.npv-body {
  padding: 8px 0 4px;
}

/* Permanent rule between artwork and lyrics. It is a plain separator in the
   fixed split, so it cannot be dragged or collapsed by accident. */
.npv-divider {
  background-color: @sw_divider;
  min-width: 1px;
  min-height: 1px;
}

.npv-cover {
  border-radius: 14px;
  background-color: @sw_surface_active;
}

.npv-title {
  font-size: 1.72em;
  font-weight: 700;
  color: @window_fg_color;
}

.npv-artist {
  font-size: 1.02em;
  color: @sw_muted;
}

.npv-album {
  font-size: 0.86em;
  color: @sw_muted;
}

/* Audio quality badges under the artist/album. The neutral chips stay quiet;
   only the dynamic lossless/hi-res badges borrow the accent. */
.npv-quality {
  margin-top: 2px;
}

.quality-chip {
  font-size: 0.72em;
  font-weight: 600;
  padding: 2px 8px;
  border-radius: 999px;
  background-color: @sw_surface;
  color: @sw_muted;
}

.quality-chip.format {
  background-color: @sw_surface_active;
  color: @window_fg_color;
}

.quality-chip.lossless {
  background-color: @sw_surface_active;
  color: @window_fg_color;
}

.quality-chip.hires,
.quality-chip.dsd {
  background-color: @sw_accent_soft;
  color: @accent_color;
}

.npv-lyrics {
  padding-left: 40px;
}

.npv-section {
  font-size: 0.76em;
  font-weight: 700;
  color: @sw_muted;
}

.npv-lyrics-scroll {
  background: transparent;
}

/* Keep the lyrics scrollbar a thin hairline: the auto-scroll already moves
   the view, so a full track would only add visual noise. */
.npv-lyrics-scroll scrollbar,
.npv-lyrics-scroll scrollbar trough {
  background: transparent;
}

.npv-lyrics-scroll scrollbar slider {
  background-color: @sw_hairline;
  min-width: 4px;
  min-height: 36px;
  border-radius: 999px;
}

.npv-lyrics-scroll scrollbar:hover slider {
  background-color: @sw_muted;
}

.npv-lyrics-box {
  padding: 4px 10px 4px 0;
}

.npv-lyrics-header {
  padding: 0 2px;
  min-height: 30px;
}

.npv-translit-slot {
  padding-left: 8px;
}

.npv-translit-toggle {
  font-size: 0.76em;
  padding: 3px 8px;
  min-height: 24px;
  border-radius: 999px;
  color: @sw_muted;
}

.npv-translit-toggle:checked {
  background-color: @sw_accent_soft;
  color: @accent_color;
}

.npv-line-block {
  padding: 2px 26px;
  transition: opacity 160ms ease-out;
}

.npv-line {
  font-family: "Rubik", sans-serif;
  font-size: 1.30em;
  color: @sw_muted;
  transform-origin: center;
  transition: color 160ms ease-out, transform 220ms cubic-bezier(0.22, 0.61, 0.36, 1);
}

.npv-line-plain {
  color: @window_fg_color;
}

.npv-transliteration {
  font-family: "Rubik", sans-serif;
  font-size: 0.80em;
  color: alpha(@sw_muted, 0.88);
  transition: color 160ms ease-out;
}

.npv-line-block.active .npv-line {
  color: @window_fg_color;
  font-weight: 600;
  transform: scale(1.06);
}

.npv-line-block.active .npv-transliteration {
  color: alpha(@window_fg_color, 0.76);
}

.npv-translation {
  font-family: "Rubik", sans-serif;
  font-size: 0.84em;
  color: alpha(@window_fg_color, 0.82);
  transition: color 160ms ease-out;
}

.npv-line-block.active .npv-translation {
  color: @window_fg_color;
}

.npv-lyrics-empty {
  font-family: "Rubik", sans-serif;
  font-size: 1.12em;
  font-weight: 600;
  color: @window_fg_color;
}

.npv-lyrics-hint {
  font-family: "Rubik", sans-serif;
  font-size: 0.9em;
  color: @sw_muted;
}

.npv-controls {
  padding: 4px 0 0;
}

.npv-transport {
  padding: 1px 0;
}

.npv-transport separator {
  margin: 6px 2px;
  background-color: @sw_hairline;
}

.npv-transport-btn {
  min-width: 36px;
  min-height: 36px;
  padding: 2px;
  border-radius: 999px;
}

.npv-transport-btn:hover {
  background-color: @sw_surface_hover;
}

.npv-play {
  min-width: 52px;
  min-height: 52px;
  padding: 0;
  border-radius: 999px;
}

/* Active Shuffle/Repeat use the theme accent colour, matching Repeat's
   existing .accent state in both the mini bar and the full-screen view. */
.transport-btn.accent,
.transport-btn:checked,
.npv-transport-btn.accent,
.npv-transport-btn:checked {
  background-color: @accent_bg_color;
  color: @accent_fg_color;
}

.npv-time {
  font-size: 0.78em;
  min-width: 38px;
  color: @sw_muted;
}

.npv-seek,
.npv-volume {
  min-height: 22px;
}

.npv-seek trough,
.npv-volume trough {
  min-height: 4px;
  border-radius: 999px;
}

.reduce-motion .npv-line {
  transition: none;
}

/* Startup splash ------------------------------------------------------ */
.loading-screen {
  background-color: @window_bg_color;
}

.loading-phase {
  background-color: transparent;
}

.loading-title {
  font-family: "Rubik", sans-serif;
  font-size: 1.60em;
  font-weight: 700;
  color: @window_fg_color;
  animation: sw-rise 360ms cubic-bezier(0.22, 0.61, 0.36, 1) both;
}

.loading-spinner {
  color: @accent_color;
  min-width: 34px;
  min-height: 34px;
}

.reduce-motion .loading-title {
  animation: none;
}

.reduce-motion .track-row,
.reduce-motion .track-title,
.reduce-motion .npv-transliteration {
  transition: none;
}

/* ------------------------------------------------------------------ */
/* v0.1.4: quick menu, custom accent swatches, listening stats        */
/* ------------------------------------------------------------------ */
.quick-menu-box {
  padding: 6px;
  min-width: 160px;
}

.quick-menu-item {
  min-height: 34px;
  padding: 4px 10px;
  border-radius: 8px;
  font-size: 0.92em;
  transition: background-color 140ms ease-out, color 140ms ease-out;
}

.quick-menu-item:hover {
  background-color: @sw_accent_soft;
  color: @accent_color;
}

.accent-swatch {
  min-width: 24px;
  min-height: 24px;
  padding: 0;
  border-radius: 999px;
  border: 1px solid @sw_hairline;
  transition: transform 140ms ease-out;
}

.accent-swatch:hover {
  transform: scale(1.12);
}

.stats-page {
  min-width: 0;
}

.stats-card {
  background-color: @sw_surface;
  border: 1px solid @sw_hairline;
  border-radius: 12px;
  padding: 16px 18px;
}

.stats-label {
  font-size: 0.82em;
  color: @sw_muted;
}

.stats-value {
  font-family: "Rubik", sans-serif;
  font-size: 1.55em;
  font-weight: 700;
  color: @window_fg_color;
}

.reduce-motion .npv-line {
  transition: none;
}

.reduce-motion .npv-line-block.active .npv-line {
  transform: none;
}

.reduce-motion .accent-swatch {
  transition: none;
}
"""


def install_styles(display: Gdk.Display | None = None) -> None:
    """Attach the SonWav stylesheet to *display*.

    Safe to call more than once; the provider is owned by the display.
    """

    display = display or Gdk.Display.get_default()
    if display is None:
        logger.warning("No GDK display available; SonWav styles were not installed.")
        return

    provider = Gtk.CssProvider()
    provider.connect("parsing-error", _on_parsing_error)
    provider.load_from_data(APP_CSS.encode("utf-8"))
    Gtk.StyleContext.add_provider_for_display(
        display,
        provider,
        Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
    )


def _on_parsing_error(_provider: Gtk.CssProvider, section: object, error: object) -> None:
    logger.warning("SonWav CSS warning: %s", error)
