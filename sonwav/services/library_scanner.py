from __future__ import annotations

import logging
import os
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from gi.repository import GLib

from sonwav.config import AppConfig
from sonwav.database.db import Database
from sonwav.services.folder_rules import (
    is_audio_file,
    is_blacklisted,
    is_hidden_relative,
    is_symlink_escaping,
    normalize_folder_path,
)
from sonwav.services.metadata_service import MetadataService, TrackMetadata
from sonwav.utils.cover_art import cleanup_unused_covers
from sonwav.utils.time_utils import utc_now_iso

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class ScanProgress:
    status: str
    tracks_found: int
    skipped_blacklisted: int
    errors_count: int
    completed: bool
    message: str


class LibraryScanner:
    def __init__(self, db: Database, config: AppConfig) -> None:
        self.db = db
        self.config = config
        self.metadata_service = MetadataService()
        self._scan_lock = threading.Lock()
        self._scanning = False

    @property
    def is_scanning(self) -> bool:
        return self._scanning

    def start_scan(
        self,
        on_progress: Callable[[ScanProgress], None] | None = None,
        on_complete: Callable[[ScanProgress], None] | None = None,
    ) -> bool:
        with self._scan_lock:
            if self._scanning:
                return False
            self._scanning = True

        worker = threading.Thread(
            target=self._run_scan,
            args=(on_progress, on_complete),
            daemon=True,
            name="SonWavLibraryScanner",
        )
        worker.start()
        return True

    def _emit(
        self,
        callback: Callable[[ScanProgress], None] | None,
        progress: ScanProgress,
    ) -> None:
        if callback is not None:
            GLib.idle_add(callback, progress)

    def _run_scan(
        self,
        on_progress: Callable[[ScanProgress], None] | None,
        on_complete: Callable[[ScanProgress], None] | None,
    ) -> None:
        tracks_found = 0
        skipped_blacklisted = 0
        errors_count = 0

        try:
            self._emit(
                on_progress,
                ScanProgress("Scanning…", 0, 0, 0, False, "Scanning…"),
            )

            whitelist_entries = self.db.get_whitelisted_folders()
            blacklist_entries = self.db.get_blacklisted_folders()
            include_hidden = self.config.get_bool("include_hidden_folders")
            auto_remove_missing = self.config.get_bool("auto_remove_missing")

            whitelist_roots = [normalize_folder_path(w.path) for w in whitelist_entries if w.enabled]
            blacklist_roots = [normalize_folder_path(b.path) for b in blacklist_entries if b.enabled]

            existing_index = self.db.get_all_track_index_for_scan()
            seen_paths: set[str] = set()
            pending_upserts: list[tuple[int, Path, os.stat_result]] = []

            for wl_entry in whitelist_entries:
                if not wl_entry.enabled:
                    continue
                wl_root = Path(wl_entry.path)
                if not wl_root.exists() or not wl_root.is_dir():
                    logger.warning("Whitelisted folder missing: %s", wl_root)
                    continue
                if not os.access(wl_root, os.R_OK | os.X_OK):
                    logger.warning("Whitelisted folder not readable: %s", wl_root)
                    continue
                if is_blacklisted(wl_root, blacklist_roots):
                    skipped_blacklisted += 1
                    logger.info("Whitelisted folder skipped due to blacklist: %s", wl_root)
                    continue

                for dirpath, dirnames, filenames in os.walk(wl_root, followlinks=False):
                    current_dir = Path(dirpath)

                    kept_dirs: list[str] = []
                    for dname in dirnames:
                        sub = current_dir / dname
                        if not include_hidden and dname.startswith("."):
                            continue
                        if is_symlink_escaping(sub, whitelist_roots):
                            continue
                        if is_blacklisted(sub, blacklist_roots):
                            skipped_blacklisted += 1
                            continue
                        kept_dirs.append(dname)
                    dirnames[:] = kept_dirs

                    for fname in filenames:
                        fpath = current_dir / fname
                        if not is_audio_file(fpath):
                            continue
                        if not include_hidden and is_hidden_relative(fpath, wl_root):
                            continue
                        if is_symlink_escaping(fpath, whitelist_roots):
                            continue
                        if is_blacklisted(fpath, blacklist_roots):
                            skipped_blacklisted += 1
                            continue

                        try:
                            st = fpath.stat()
                        except OSError as exc:
                            errors_count += 1
                            logger.warning("Cannot stat audio file %s: %s", fpath, exc)
                            continue

                        if st.st_size == 0:
                            continue

                        resolved_str = str(fpath.resolve())
                        seen_paths.add(resolved_str)
                        tracks_found += 1

                        existing = existing_index.get(resolved_str)
                        needs_parse = True
                        if existing is not None:
                            _, old_mtime, was_missing, old_excluded, old_wl_id = existing
                            if (
                                abs(old_mtime - st.st_mtime) < 1e-6
                                and not was_missing
                                and old_excluded is None
                                and old_wl_id == wl_entry.id
                            ):
                                needs_parse = False

                        if needs_parse:
                            pending_upserts.append((wl_entry.id, fpath.resolve(), st))

                        if len(pending_upserts) >= 50:
                            errors_count += self._flush_upserts(pending_upserts)
                            pending_upserts.clear()
                            self._emit(
                                on_progress,
                                ScanProgress(
                                    "Scanning…",
                                    tracks_found,
                                    skipped_blacklisted,
                                    errors_count,
                                    False,
                                    f"Found {tracks_found} tracks",
                                ),
                            )

            if pending_upserts:
                errors_count += self._flush_upserts(pending_upserts)
                pending_upserts.clear()

            missing_ids: list[int] = []
            for path_str, (track_id, _, _, excluded_reason, _) in existing_index.items():
                if path_str in seen_paths:
                    continue
                if is_blacklisted(Path(path_str), blacklist_roots):
                    continue
                if excluded_reason == "blacklisted":
                    continue
                missing_ids.append(track_id)

            if missing_ids:
                if auto_remove_missing:
                    self.db.delete_tracks_by_ids(missing_ids)
                else:
                    self.db.mark_tracks_missing(missing_ids)

            cleanup_unused_covers(self.db.get_used_cover_paths())

            summary = f"Completed: {tracks_found} tracks found"
            if skipped_blacklisted > 0:
                summary += f" (Skipped {skipped_blacklisted} blacklisted items)"

            self.db.update_scan_state(
                status="completed",
                tracks_found=tracks_found,
                skipped_blacklisted=skipped_blacklisted,
                errors_count=errors_count,
                message=summary,
            )

            done = ScanProgress(
                status="Completed",
                tracks_found=tracks_found,
                skipped_blacklisted=skipped_blacklisted,
                errors_count=errors_count,
                completed=True,
                message=summary,
            )
            self._emit(on_complete, done)

        except Exception as exc:
            logger.exception("Library scan failed")
            self.db.update_scan_state(
                status="error",
                tracks_found=tracks_found,
                skipped_blacklisted=skipped_blacklisted,
                errors_count=errors_count + 1,
                message=str(exc),
            )
            err_progress = ScanProgress(
                status="Error",
                tracks_found=tracks_found,
                skipped_blacklisted=skipped_blacklisted,
                errors_count=errors_count + 1,
                completed=True,
                message=f"Scan failed: {exc}",
            )
            self._emit(on_complete, err_progress)
        finally:
            with self._scan_lock:
                self._scanning = False

    def _flush_upserts(self, batch: list[tuple[int, Path, os.stat_result]]) -> int:
        errors = 0
        parsed_rows: list[tuple[int, Path, os.stat_result, TrackMetadata]] = []
        for wl_id, fpath, st in batch:
            try:
                with fpath.open("rb") as fh:
                    fh.read(16)
                meta = self.metadata_service.extract(fpath)
            except Exception as exc:
                logger.warning("Skipping unreadable/corrupt file %s: %s", fpath, exc)
                errors += 1
                continue

            if meta is None:
                errors += 1
                continue
            parsed_rows.append((wl_id, fpath, st, meta))

        if not parsed_rows:
            return errors

        now = utc_now_iso()
        with self.db.transaction() as conn:
            for wl_id, fpath, st, meta in parsed_rows:
                try:
                    artist_id = self.db.get_or_create_artist(conn, meta.artist)
                    album_artist_id = (
                        artist_id
                        if meta.album_artist == meta.artist
                        else self.db.get_or_create_artist(conn, meta.album_artist)
                    )
                    album_id = self.db.get_or_create_album(
                        conn,
                        title=meta.album,
                        artist_id=album_artist_id,
                        year=meta.year,
                        cover_path=meta.cover_path,
                    )
                    conn.execute(
                        """
                        INSERT INTO tracks (
                            path, file_name, title, artist_id, album_id, album_artist,
                            genre, year, track_number, duration, format, bitrate,
                            sample_rate, bit_depth, codec, file_size, modified_at, cover_path,
                            created_at, updated_at, missing, whitelisted_folder_id, excluded_reason
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, NULL)
                        ON CONFLICT(path) DO UPDATE SET
                            file_name = excluded.file_name,
                            title = excluded.title,
                            artist_id = excluded.artist_id,
                            album_id = excluded.album_id,
                            album_artist = excluded.album_artist,
                            genre = excluded.genre,
                            year = excluded.year,
                            track_number = excluded.track_number,
                            duration = excluded.duration,
                            format = excluded.format,
                            bitrate = excluded.bitrate,
                            sample_rate = excluded.sample_rate,
                            bit_depth = excluded.bit_depth,
                            codec = excluded.codec,
                            file_size = excluded.file_size,
                            modified_at = excluded.modified_at,
                            cover_path = excluded.cover_path,
                            updated_at = excluded.updated_at,
                            missing = 0,
                            whitelisted_folder_id = excluded.whitelisted_folder_id,
                            excluded_reason = NULL
                        """,
                        (
                            str(fpath),
                            fpath.name,
                            meta.title,
                            artist_id,
                            album_id,
                            meta.album_artist,
                            meta.genre,
                            meta.year,
                            meta.track_number,
                            meta.duration,
                            meta.audio_format,
                            meta.bitrate,
                            meta.sample_rate,
                            meta.bit_depth,
                            meta.codec,
                            int(st.st_size),
                            float(st.st_mtime),
                            meta.cover_path,
                            now,
                            now,
                            wl_id,
                        ),
                    )
                except Exception as exc:
                    logger.warning("Skipping track %s due to DB error: %s", fpath, exc)
                    errors += 1
        return errors

    def apply_blacklist_now(self, blacklist_path: Path) -> int:
        affected = self.db.exclude_tracks_under_prefix(str(blacklist_path), reason="blacklisted")
        cleanup_unused_covers(self.db.get_used_cover_paths())
        return affected

    def remove_whitelist_and_tracks(self, whitelist_id: int, folder_path: Path) -> int:
        removed = self.db.delete_tracks_for_whitelist(whitelist_id, str(folder_path))
        self.db.remove_whitelisted_folder(whitelist_id)
        cleanup_unused_covers(self.db.get_used_cover_paths())
        return removed
