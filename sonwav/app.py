from __future__ import annotations

import logging

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio

from sonwav.config import APP_ID, AppConfig
from sonwav.database.db import Database
from sonwav.paths import ensure_app_dirs, get_db_path
from sonwav.services.library_scanner import LibraryScanner
from sonwav.services.playback_service import PlaybackService
from sonwav.services.playlist_service import PlaylistService
from sonwav.services.queue_service import QueueService
from sonwav.ui.icon import install_application_icon
from sonwav.ui.main_window import MainWindow
from sonwav.ui.style import install_styles

logger = logging.getLogger(__name__)


class SonWavApplication(Adw.Application):
    def __init__(self) -> None:
        super().__init__(
            application_id=APP_ID,
            flags=Gio.ApplicationFlags.FLAGS_NONE,
        )
        self.db: Database | None = None
        self.config: AppConfig | None = None
        self.scanner: LibraryScanner | None = None
        self.queue_service: QueueService | None = None
        self.playlist_service: PlaylistService | None = None
        self.playback_service: PlaybackService | None = None
        self.window: MainWindow | None = None

    def do_startup(self) -> None:
        Adw.Application.do_startup(self)
        ensure_app_dirs()
        install_application_icon()
        install_styles()

        self.db = Database(get_db_path())
        self.db.initialize()
        self.config = AppConfig(self.db)

        self.apply_theme(self.config.get_str("theme"))

        self.scanner = LibraryScanner(self.db, self.config)
        self.queue_service = QueueService(self.db)
        self.queue_service.load()
        self.playlist_service = PlaylistService(self.db)
        self.playback_service = PlaybackService(self.queue_service)

    def do_activate(self) -> None:
        if self.window is not None:
            self.window.present()
            return

        assert (
            self.db is not None
            and self.config is not None
            and self.scanner is not None
            and self.queue_service is not None
            and self.playlist_service is not None
            and self.playback_service is not None
        )

        self.window = MainWindow(
            application=self,
            db=self.db,
            config=self.config,
            scanner=self.scanner,
            queue_service=self.queue_service,
            playlist_service=self.playlist_service,
            playback_service=self.playback_service,
            on_theme_changed=self.apply_theme,
            on_quit_requested=self.quit,
        )
        self.window.present()

        if self.config.get_bool("auto_scan_on_startup"):
            self.window.start_library_scan()

    def apply_theme(self, theme: str) -> None:
        style_mgr = Adw.StyleManager.get_default()
        if theme == "light":
            style_mgr.set_color_scheme(Adw.ColorScheme.FORCE_LIGHT)
        elif theme == "dark":
            style_mgr.set_color_scheme(Adw.ColorScheme.FORCE_DARK)
        else:
            style_mgr.set_color_scheme(Adw.ColorScheme.DEFAULT)

    def do_shutdown(self) -> None:
        logger.info("Shutting down SonWav...")
        if self.playback_service is not None:
            self.playback_service.cleanup()
        if self.db is not None:
            self.db.close()
        Adw.Application.do_shutdown(self)
