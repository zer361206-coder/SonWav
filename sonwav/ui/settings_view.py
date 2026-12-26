from __future__ import annotations

import logging
from pathlib import Path
from typing import Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk

from sonwav.config import AppConfig
from sonwav.database.db import Database, FolderEntry
from sonwav.paths import remove_all_app_data
from sonwav.services.folder_rules import (
    get_blacklist_folder_status,
    get_whitelist_folder_status,
    normalize_folder_path,
    validate_blacklist_folder,
    validate_whitelist_folder,
)
from sonwav.services.library_scanner import LibraryScanner
from sonwav.services.lyrics_service import ONLINE_PROVIDERS
from sonwav.ui.animations import restart_animation
from sonwav.ui.widgets import action_row
from sonwav.utils.cover_art import clear_cover_cache
from sonwav.utils.file_utils import open_in_file_manager

logger = logging.getLogger(__name__)


def pick_folder(parent: Gtk.Window | None, title: str, on_selected: Callable[[Path], None]) -> None:
    if hasattr(Gtk, "FileDialog"):
        dialog = Gtk.FileDialog(title=title, modal=True)

        def _on_finish(dlg: Gtk.FileDialog, res: Gio.AsyncResult) -> None:
            try:
                gfile = dlg.select_folder_finish(res)
                if gfile and gfile.get_path():
                    on_selected(Path(gfile.get_path()))
            except GLib.Error as err:
                if err.code != Gtk.DialogError.DISMISSED:
                    logger.warning("Folder dialog error: %s", err)

        dialog.select_folder(parent, None, _on_finish)
    else:
        chooser = Gtk.FileChooserNative(
            title=title,
            transient_for=parent,
            action=Gtk.FileChooserAction.SELECT_FOLDER,
            modal=True,
        )

        def _on_resp(dlg: Gtk.FileChooserNative, resp: int) -> None:
            if resp == Gtk.ResponseType.ACCEPT:
                gfile = dlg.get_file()
                if gfile and gfile.get_path():
                    on_selected(Path(gfile.get_path()))
            dlg.destroy()

        chooser.connect("response", _on_resp)
        chooser.show()


class SettingsView(Gtk.ScrolledWindow):
    def __init__(
        self,
        db: Database,
        config: AppConfig,
        scanner: LibraryScanner,
        on_rescan: Callable[[], None],
        on_library_changed: Callable[[], None],
        on_theme_changed: Callable[[str], None],
        on_volume_default_changed: Callable[[float], None],
        on_crossfade_changed: Callable[[float], None],
        on_crossfade_enabled_changed: Callable[[bool], None],
        on_accent_changed: Callable[[str | None], None],
        on_toast: Callable[[str], None],
        on_app_data_removed: Callable[[], None],
        get_parent_window: Callable[[], Gtk.Window | None],
    ) -> None:
        super().__init__(vexpand=True, hexpand=True)
        self.db = db
        self.config = config
        self.scanner = scanner
        self._on_rescan = on_rescan
        self._on_library_changed = on_library_changed
        self._on_theme_changed = on_theme_changed
        self._on_volume_default_changed = on_volume_default_changed
        self._on_crossfade_changed = on_crossfade_changed
        self._on_crossfade_enabled_changed = on_crossfade_enabled_changed
        self._on_accent_changed = on_accent_changed
        self._on_toast = on_toast
        self._on_app_data_removed = on_app_data_removed
        self._get_parent_window = get_parent_window

        self._interactive_buttons: list[Gtk.Widget] = []
        self._suppress_switches = False
        self._folders_dirty = True

        clamp = Adw.Clamp(maximum_size=820)
        container = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        container.add_css_class("settings-page")
        container.set_margin_top(18)
        container.set_margin_bottom(24)
        container.set_margin_start(16)
        container.set_margin_end(16)

        self.header_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        page_title = Gtk.Label(label="Settings", xalign=0.0)
        page_title.add_css_class("title-1")
        page_title.set_wrap(True)
        page_subtitle = Gtk.Label(
            label="Library folders, playback and maintenance.",
            xalign=0.0,
        )
        page_subtitle.add_css_class("dim-label")
        page_subtitle.set_wrap(True)
        self.header_box.append(page_title)
        self.header_box.append(page_subtitle)
        container.append(self.header_box)

        # Banner status scanning
        self.scan_status_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.scan_status_box.add_css_class("scan-banner")
        self.scan_spinner = Gtk.Spinner()
        self.scan_status_label = Gtk.Label(xalign=0.0)
        self.scan_status_box.append(self.scan_spinner)
        self.scan_status_box.append(self.scan_status_label)
        self.scan_status_box.set_visible(False)
        container.append(self.scan_status_box)

        # --------------------------------------------------------------
        # Section 1: Whitelisted Music Folders
        # --------------------------------------------------------------
        self.wl_group = Adw.PreferencesGroup(
            title="Whitelisted Music Folders",
            description="Only folders added here will be scanned for music files.",
        )
        wl_header_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.wl_add_btn = Gtk.Button(label="Add Folder")
        self.wl_add_btn.add_css_class("suggested-action")
        self.wl_add_btn.connect("clicked", lambda _b: self._pick_add_whitelist())

        self.wl_rescan_btn = Gtk.Button(label="Rescan")
        self.wl_rescan_btn.connect("clicked", lambda _b: self._on_rescan())

        wl_header_box.append(self.wl_add_btn)
        wl_header_box.append(self.wl_rescan_btn)
        self.wl_group.set_header_suffix(wl_header_box)
        self._interactive_buttons.extend([self.wl_add_btn, self.wl_rescan_btn])

        self.wl_listbox = Gtk.ListBox()
        self.wl_listbox.set_selection_mode(Gtk.SelectionMode.NONE)
        self.wl_listbox.add_css_class("boxed-list")
        self.wl_group.add(self.wl_listbox)
        container.append(self.wl_group)

        # --------------------------------------------------------------
        # Section 2: Blacklisted Folders
        # --------------------------------------------------------------
        self.bl_group = Adw.PreferencesGroup(
            title="Blacklisted Folders",
            description="Folders added here and their subfolders will be excluded from scanning.",
        )
        bl_header_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.bl_add_btn = Gtk.Button(label="Add Blacklist Folder")
        self.bl_add_btn.connect("clicked", lambda _b: self._pick_add_blacklist())
        bl_header_box.append(self.bl_add_btn)
        self.bl_group.set_header_suffix(bl_header_box)
        self._interactive_buttons.append(self.bl_add_btn)

        self.bl_listbox = Gtk.ListBox()
        self.bl_listbox.set_selection_mode(Gtk.SelectionMode.NONE)
        self.bl_listbox.add_css_class("boxed-list")
        self.bl_group.add(self.bl_listbox)
        container.append(self.bl_group)

        # --------------------------------------------------------------
        # Section 3: General Settings
        # --------------------------------------------------------------
        gen_group = Adw.PreferencesGroup(title="General &amp; Library Behavior")

        self.hidden_switch = self._add_switch_row(
            gen_group,
            title="Include hidden folders",
            subtitle="Scan folders starting with '.' such as .hidden",
            on_toggled=self._on_hidden_toggled,
        )
        self.remove_missing_switch = self._add_switch_row(
            gen_group,
            title="Remove missing tracks automatically",
            subtitle="Delete tracks from SQLite when files disappear during scan",
            on_toggled=self._on_missing_toggled,
        )
        self.autoscan_switch = self._add_switch_row(
            gen_group,
            title="Auto scan on startup",
            subtitle="Automatically scan whitelisted folders when SonWav launches",
            on_toggled=self._on_autoscan_toggled,
        )

        self.theme_row = Adw.ComboRow(
            title="Theme",
            model=Gtk.StringList.new(["System", "Light", "Dark"]),
        )
        self.theme_row.connect("notify::selected", self._on_theme_selected)
        gen_group.add(self.theme_row)

        accent_row = action_row(
            "Custom accent color",
            "Choose a preset or pick any colour, independent of Light/Dark mode",
        )
        self.accent_system_btn = Gtk.Button(label="System")
        self.accent_system_btn.add_css_class("flat")
        self.accent_system_btn.set_tooltip_text("Use the system accent colour")
        self.accent_system_btn.connect("clicked", lambda _b: self._set_accent(""))
        accent_row.add_suffix(self.accent_system_btn)

        self.accent_picker = Gtk.ColorDialogButton(
            dialog=Gtk.ColorDialog(title="Choose accent colour")
        )
        self.accent_picker.set_tooltip_text("Pick a custom accent colour")
        self.accent_picker.connect("notify::rgba", self._on_accent_picked)
        accent_row.add_suffix(self.accent_picker)
        gen_group.add(accent_row)

        presets_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        presets_box.set_valign(Gtk.Align.CENTER)
        for hex_color in (
            "#8b5cf6", "#3b82f6", "#06b6d4", "#10b981",
            "#f59e0b", "#ec4899", "#ef4444",
        ):
            swatch = Gtk.Button()
            swatch.add_css_class("accent-swatch")
            swatch.set_tooltip_text(hex_color)
            provider = Gtk.CssProvider()
            provider.load_from_data(
                f".accent-swatch {{ background-color: {hex_color}; }}".encode()
            )
            swatch.get_style_context().add_provider(
                provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
            )
            swatch.connect(
                "clicked", lambda _b, value=hex_color: self._set_accent(value)
            )
            presets_box.append(swatch)
        presets_row = action_row("Accent presets", "Quick colour choices")
        presets_row.add_suffix(presets_box)
        gen_group.add(presets_row)

        self.close_row = Adw.ComboRow(
            title="Behavior on close",
            model=Gtk.StringList.new(["Stop playback & quit", "Keep running in background"]),
        )
        self.close_row.connect("notify::selected", self._on_close_behavior_selected)
        gen_group.add(self.close_row)

        vol_row = action_row("Default volume")
        self.default_vol_scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0.0, 1.0, 0.05)
        self.default_vol_scale.set_size_request(160, -1)
        self.default_vol_scale.set_draw_value(True)
        self.default_vol_scale.set_valign(Gtk.Align.CENTER)
        self.default_vol_scale.connect("value-changed", self._on_default_vol_changed)
        vol_row.add_suffix(self.default_vol_scale)
        gen_group.add(vol_row)

        container.append(gen_group)

        # --------------------------------------------------------------
        # Playback & online lyrics
        # --------------------------------------------------------------
        playback_group = Adw.PreferencesGroup(
            title="Playback &amp; Lyrics",
            description="Crossfade and the providers used when a track has no local lyrics.",
        )

        self.crossfade_enabled_switch = self._add_switch_row(
            playback_group,
            title="Enable crossfade",
            subtitle="Overlap the end of one track with the start of the next",
            on_toggled=self._on_crossfade_enabled_toggled,
        )

        self.crossfade_row = Adw.SpinRow.new_with_range(1.0, 5.0, 0.5)
        self.crossfade_row.set_title("Crossfade duration")
        self.crossfade_row.set_subtitle("Overlap between tracks when crossfade is enabled (1–5 seconds)")
        self.crossfade_row.set_digits(1)
        self.crossfade_row.connect("notify::value", self._on_crossfade_selected)
        playback_group.add(self.crossfade_row)

        self.online_lyrics_switch = self._add_switch_row(
            playback_group,
            title="Search online lyrics",
            subtitle="Look up lyrics when no sidecar file or embedded tag exists",
            on_toggled=self._on_online_lyrics_toggled,
        )

        self.provider_switches: dict[str, Gtk.Switch] = {}
        for provider in ONLINE_PROVIDERS:
            switch = self._add_switch_row(
                playback_group,
                title=provider.label,
                subtitle="Use this provider when searching online",
                on_toggled=lambda sw, _pspec, key=provider.key: self._on_provider_toggled(sw, key),
            )
            self.provider_switches[provider.key] = switch

        container.append(playback_group)

        # --------------------------------------------------------------
        # Section 4: Reset & XDG Data Removal
        # --------------------------------------------------------------
        data_group = Adw.PreferencesGroup(
            title="Storage &amp; Maintenance",
            description="All settings, database, cover art cache, and logs are stored in XDG directories.",
        )

        clear_cache_row = action_row(
            "Clear Library Cache",
            "Remove cached cover art thumbnails",
        )
        clear_cache_btn = Gtk.Button(label="Clear Cache")
        clear_cache_btn.set_valign(Gtk.Align.CENTER)
        clear_cache_btn.connect("clicked", lambda _b: self._clear_cache())
        clear_cache_row.add_suffix(clear_cache_btn)
        data_group.add(clear_cache_row)

        reset_row = action_row(
            "Reset Library",
            "Clear scanned tracks, playlists, queue, and cover cache, then rescan",
        )
        reset_btn = Gtk.Button(label="Reset Library")
        reset_btn.add_css_class("destructive-action")
        reset_btn.set_valign(Gtk.Align.CENTER)
        reset_btn.connect("clicked", lambda _b: self._confirm_reset_library())
        reset_row.add_suffix(reset_btn)
        data_group.add(reset_row)

        remove_all_row = action_row(
            "Remove All App Data",
            "Delete all SonWav config, database, cache, and log directories from XDG",
        )
        remove_all_btn = Gtk.Button(label="Remove All App Data")
        remove_all_btn.add_css_class("destructive-action")
        remove_all_btn.set_valign(Gtk.Align.CENTER)
        remove_all_btn.connect("clicked", lambda _b: self._confirm_remove_all_data())
        remove_all_row.add_suffix(remove_all_btn)
        data_group.add(remove_all_row)

        container.append(data_group)

        self._sections = [self.wl_group, self.bl_group, gen_group, playback_group, data_group]
        for section in self._sections:
            section.add_css_class("settings-section")

        clamp.set_child(container)
        self.set_child(clamp)

        self.refresh()

    def _add_switch_row(
        self,
        group: Adw.PreferencesGroup,
        title: str,
        subtitle: str,
        on_toggled: Callable[[Gtk.Switch, object], None],
    ) -> Gtk.Switch:
        row = action_row(title, subtitle)
        sw = Gtk.Switch(valign=Gtk.Align.CENTER)
        sw.connect("notify::active", on_toggled)
        row.add_suffix(sw)
        row.set_activatable_widget(sw)
        group.add(row)
        return sw

    def play_enter_animation(self) -> None:
        # Only the compact header animates: the preferences groups below can be
        # tall, and transforming them repaints the whole scroll surface.
        restart_animation(self.header_box, "header-enter")

    def set_scanning_state(self, scanning: bool, message: str = "") -> None:
        for widget in self._interactive_buttons:
            widget.set_sensitive(not scanning)
        self.scan_status_box.set_visible(scanning or bool(message))
        if scanning:
            self.scan_spinner.start()
        else:
            self.scan_spinner.stop()
        self.scan_status_label.set_text(message)
        if not scanning:
            self.refresh_folder_lists()

    def refresh(self) -> None:
        self._suppress_switches = True
        try:
            self.hidden_switch.set_active(self.config.get_bool("include_hidden_folders"))
            self.remove_missing_switch.set_active(self.config.get_bool("auto_remove_missing"))
            self.autoscan_switch.set_active(self.config.get_bool("auto_scan_on_startup"))

            theme_map = {"system": 0, "light": 1, "dark": 2}
            self.theme_row.set_selected(theme_map.get(self.config.get_str("theme"), 0))

            close_val = self.config.get_str("close_behavior")
            self.close_row.set_selected(1 if close_val == "background" else 0)

            self.default_vol_scale.set_value(self.config.get_float("default_volume", 0.8))
            self._sync_accent_picker()

            crossfade = self.config.get_float("crossfade_seconds", 1.0)
            self.crossfade_row.set_value(max(1.0, min(5.0, crossfade)))
            self.crossfade_enabled_switch.set_active(
                self.config.get_bool("crossfade_enabled")
            )
            self.online_lyrics_switch.set_active(self.config.get_bool("online_lyrics"))
            for key, switch in self.provider_switches.items():
                switch.set_active(self.config.get_bool(f"lyrics_provider_{key}"))
        finally:
            self._suppress_switches = False
        self._update_crossfade_sensitivity()
        self._update_provider_sensitivity()

        if self._folders_dirty:
            self.refresh_folder_lists()

    def mark_dirty(self) -> None:
        self._folders_dirty = True

    def refresh_folder_lists(self) -> None:
        self._folders_dirty = False
        while child := self.wl_listbox.get_first_child():
            self.wl_listbox.remove(child)
        while child := self.bl_listbox.get_first_child():
            self.bl_listbox.remove(child)

        whitelists = self.db.get_whitelisted_folders()
        blacklists = self.db.get_blacklisted_folders()
        wl_paths = [normalize_folder_path(w.path) for w in whitelists]

        if not whitelists:
            self.wl_listbox.append(
                Adw.ActionRow(title="No whitelisted folders", subtitle="Click 'Add Folder' to add music folders.")
            )
        else:
            for entry in whitelists:
                self._add_whitelist_row(entry)

        if not blacklists:
            self.bl_listbox.append(
                Adw.ActionRow(title="No blacklisted folders", subtitle="Add folders here to exclude them from scan.")
            )
        else:
            for entry in blacklists:
                self._add_blacklist_row(entry, wl_paths)

    def _add_whitelist_row(self, entry: FolderEntry) -> None:
        status = get_whitelist_folder_status(entry.path)
        count = self.db.count_tracks_in_whitelist(entry.id)
        row = action_row(
            entry.path,
            f"Status: {status} — {count} tracks",
        )
        gesture = Gtk.GestureClick()
        gesture.connect("released", lambda _g, n, _x, _y, p=entry.path: open_in_file_manager(Path(p)) if n == 2 else None)
        row.add_controller(gesture)

        rem_btn = Gtk.Button.new_from_icon_name("user-trash-symbolic")
        rem_btn.set_tooltip_text("Remove folder from whitelist")
        rem_btn.add_css_class("flat")
        rem_btn.set_valign(Gtk.Align.CENTER)
        rem_btn.set_sensitive(not self.scanner.is_scanning)
        rem_btn.connect("clicked", lambda _b, e=entry: self._confirm_remove_whitelist(e))
        row.add_suffix(rem_btn)
        self.wl_listbox.append(row)

    def _add_blacklist_row(self, entry: FolderEntry, wl_paths: list[Path]) -> None:
        status = get_blacklist_folder_status(entry.path, wl_paths)
        skipped = self.db.count_excluded_tracks_under_prefix(entry.path)
        row = action_row(
            entry.path,
            f"Status: {status} — {skipped} excluded tracks",
        )

        rem_btn = Gtk.Button.new_from_icon_name("user-trash-symbolic")
        rem_btn.set_tooltip_text("Remove folder from blacklist")
        rem_btn.add_css_class("flat")
        rem_btn.set_valign(Gtk.Align.CENTER)
        rem_btn.set_sensitive(not self.scanner.is_scanning)
        rem_btn.connect("clicked", lambda _b, e=entry: self._remove_blacklist(e))
        row.add_suffix(rem_btn)
        self.bl_listbox.append(row)

    def _pick_add_whitelist(self) -> None:
        pick_folder(self._get_parent_window(), "Select Music Folder", self._handle_add_whitelist)

    def _handle_add_whitelist(self, selected: Path, allow_root: bool = False) -> None:
        existing_wl = [normalize_folder_path(w.path) for w in self.db.get_whitelisted_folders()]
        existing_bl = [normalize_folder_path(b.path) for b in self.db.get_blacklisted_folders()]
        res = validate_whitelist_folder(selected, existing_wl, existing_bl, allow_root=allow_root)

        if res.requires_root_confirmation:
            dlg = Adw.MessageDialog(
                transient_for=self._get_parent_window(),
                heading="Add root '/' to whitelist?",
                body="Scanning the entire filesystem '/' may be very slow and read system folders. Continue anyway?",
            )
            dlg.add_response("cancel", "Cancel")
            dlg.add_response("confirm", "Add Root")
            dlg.set_response_appearance("confirm", Adw.ResponseAppearance.DESTRUCTIVE)
            dlg.connect("response", lambda _d, r: self._handle_add_whitelist(selected, True) if r == "confirm" else None)
            dlg.present()
            return

        if not res.valid or res.normalized_path is None:
            self._on_toast(res.error or "Folder is not accessible.")
            return

        self.db.add_whitelisted_folder(str(res.normalized_path))
        self.refresh_folder_lists()
        self._on_toast("Folder added to whitelist.")
        for w in res.warnings:
            self._on_toast(w)

    def _confirm_remove_whitelist(self, entry: FolderEntry) -> None:
        dialog = Adw.MessageDialog(
            transient_for=self._get_parent_window(),
            heading="Remove whitelisted folder?",
            body="Removing this folder will remove all tracks inside it from your library. Your music files will not be deleted.",
        )
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("remove", "Remove")
        dialog.set_response_appearance("remove", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("cancel")

        def on_resp(_d: Adw.MessageDialog, resp: str) -> None:
            if resp == "remove":
                self.scanner.remove_whitelist_and_tracks(entry.id, Path(entry.path))
                self.refresh_folder_lists()
                self._on_library_changed()
                self._on_toast("Folder removed from whitelist.")

        dialog.connect("response", on_resp)
        dialog.present()

    def _pick_add_blacklist(self) -> None:
        pick_folder(self._get_parent_window(), "Select Folder to Blacklist", self._confirm_add_blacklist)

    def _confirm_add_blacklist(self, selected: Path) -> None:
        existing_wl = [normalize_folder_path(w.path) for w in self.db.get_whitelisted_folders()]
        existing_bl = [normalize_folder_path(b.path) for b in self.db.get_blacklisted_folders()]
        res = validate_blacklist_folder(selected, existing_wl, existing_bl)

        if not res.valid or res.normalized_path is None:
            self._on_toast(res.error or "Folder is not accessible.")
            return

        norm = res.normalized_path
        dialog = Adw.MessageDialog(
            transient_for=self._get_parent_window(),
            heading="Add folder to blacklist?",
            body="All music files inside this folder and its subfolders will be excluded from your library.",
        )
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("add", "Add")
        dialog.set_response_appearance("add", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("cancel")

        def on_resp(_d: Adw.MessageDialog, resp: str) -> None:
            if resp == "add":
                self.db.add_blacklisted_folder(str(norm))
                affected = self.scanner.apply_blacklist_now(norm)
                self.refresh_folder_lists()
                self._on_library_changed()
                self._on_toast("Folder added to blacklist.")
                for w in res.warnings:
                    self._on_toast(w)
                if affected > 0:
                    self._on_toast(f"{affected} tracks removed because of blacklist.")

        dialog.connect("response", on_resp)
        dialog.present()

    def _remove_blacklist(self, entry: FolderEntry) -> None:
        self.db.remove_blacklisted_folder(entry.id)
        self.refresh_folder_lists()
        self._on_toast("Folder removed from blacklist.")
        self._on_rescan()

    def _on_hidden_toggled(self, sw: Gtk.Switch, _pspec: object) -> None:
        if not self._suppress_switches:
            self.config.set_bool("include_hidden_folders", sw.get_active())

    def _on_missing_toggled(self, sw: Gtk.Switch, _pspec: object) -> None:
        if not self._suppress_switches:
            self.config.set_bool("auto_remove_missing", sw.get_active())

    def _on_autoscan_toggled(self, sw: Gtk.Switch, _pspec: object) -> None:
        if not self._suppress_switches:
            self.config.set_bool("auto_scan_on_startup", sw.get_active())

    def _sync_accent_picker(self) -> None:
        raw = self.config.get_str("custom_accent").strip()
        rgba = Gdk.RGBA()
        previous = self._suppress_switches
        self._suppress_switches = True
        try:
            if raw and rgba.parse(raw):
                self.accent_picker.set_rgba(rgba)
                self.accent_system_btn.set_sensitive(True)
            else:
                default = Gdk.RGBA()
                default.parse("#8b5cf6")
                self.accent_picker.set_rgba(default)
                self.accent_system_btn.set_sensitive(False)
        finally:
            self._suppress_switches = previous

    def _set_accent(self, hex_color: str) -> None:
        if self._suppress_switches:
            return
        self._on_accent_changed(hex_color or None)
        self._sync_accent_picker()

    def _on_accent_picked(self, button: Gtk.ColorDialogButton, _pspec: object) -> None:
        if self._suppress_switches:
            return
        rgba = button.get_rgba()
        hex_color = (
            f"#{round(rgba.red * 255):02x}"
            f"{round(rgba.green * 255):02x}"
            f"{round(rgba.blue * 255):02x}"
        )
        self._set_accent(hex_color)

    def _on_theme_selected(self, row: Adw.ComboRow, _pspec: object) -> None:
        if self._suppress_switches:
            return
        idx = row.get_selected()
        themes = ["system", "light", "dark"]
        theme = themes[idx] if 0 <= idx < len(themes) else "system"
        self.config.set_str("theme", theme)
        self._on_theme_changed(theme)

    def _on_close_behavior_selected(self, row: Adw.ComboRow, _pspec: object) -> None:
        if self._suppress_switches:
            return
        val = "background" if row.get_selected() == 1 else "stop"
        self.config.set_str("close_behavior", val)

    def _on_default_vol_changed(self, scale: Gtk.Scale) -> None:
        if self._suppress_switches:
            return
        vol = scale.get_value()
        self.config.set_float("default_volume", vol)
        self._on_volume_default_changed(vol)

    def _on_crossfade_enabled_toggled(self, sw: Gtk.Switch, _pspec: object) -> None:
        if self._suppress_switches:
            return
        enabled = sw.get_active()
        self.config.set_bool("crossfade_enabled", enabled)
        self._on_crossfade_enabled_changed(enabled)
        self._update_crossfade_sensitivity()

    def _update_crossfade_sensitivity(self) -> None:
        self.crossfade_row.set_sensitive(self.crossfade_enabled_switch.get_active())

    def _on_crossfade_selected(self, row: Adw.SpinRow, _pspec: object) -> None:
        if self._suppress_switches:
            return
        seconds = max(1.0, min(5.0, row.get_value()))
        self.config.set_float("crossfade_seconds", seconds)
        self._on_crossfade_changed(seconds)

    def _on_online_lyrics_toggled(self, sw: Gtk.Switch, _pspec: object) -> None:
        if self._suppress_switches:
            return
        self.config.set_bool("online_lyrics", sw.get_active())
        self._update_provider_sensitivity()

    def _on_provider_toggled(self, sw: Gtk.Switch, key: str) -> None:
        if self._suppress_switches:
            return
        self.config.set_bool(f"lyrics_provider_{key}", sw.get_active())

    def _update_provider_sensitivity(self) -> None:
        enabled = self.config.get_bool("online_lyrics")
        for switch in self.provider_switches.values():
            switch.set_sensitive(enabled)

    def _clear_cache(self) -> None:
        removed = clear_cover_cache()
        self._on_toast(f"Cleared {removed} cached cover files.")

    def _confirm_reset_library(self) -> None:
        dialog = Adw.MessageDialog(
            transient_for=self._get_parent_window(),
            heading="Reset library?",
            body="This will remove all scanned tracks, playlists, queue, and cached cover art. Your music files will not be deleted.",
        )
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("reset", "Reset")
        dialog.set_response_appearance("reset", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("cancel")

        def on_resp(_d: Adw.MessageDialog, resp: str) -> None:
            if resp == "reset":
                self.db.reset_library_data()
                clear_cover_cache()
                self._on_library_changed()
                self._on_toast("Library reset. Rescanning…")
                self._on_rescan()

        dialog.connect("response", on_resp)
        dialog.present()

    def _confirm_remove_all_data(self) -> None:
        dialog = Adw.MessageDialog(
            transient_for=self._get_parent_window(),
            heading="Remove all app data?",
            body="This will permanently delete SonWav's configuration, SQLite database, cover art cache, and local logs from your XDG folders, then close the application.",
        )
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("delete", "Delete All Data")
        dialog.set_response_appearance("delete", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("cancel")

        def on_resp(_d: Adw.MessageDialog, resp: str) -> None:
            if resp == "delete":
                self.db.close()
                remove_all_app_data()
                self._on_app_data_removed()

        dialog.connect("response", on_resp)
        dialog.present()
