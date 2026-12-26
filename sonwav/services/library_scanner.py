from __future__ import annotations

import logging
import os
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from gi.repository import GLib

from sonwav.config import AppConfig
from sonwav.database.db import Database, TrackScanIndex, normalize_group_key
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

# Bumped when album grouping changes so the next incremental scan reparses old
# rows once instead of leaving them in the previous grouping.
_SCAN_VERSION = "3"
_SCAN_VERSION_KEY = "library_scan_version"


@dataclass(slots=True)
class ScanProgress:
    status: str
    tracks_found: int
    skipped_blacklisted: int
    errors_count: int
    message: str


@dataclass(slots=True)
class _FileRecord:
    wl_id: int
    path: Path
    resolved_path: str
    stat: os.stat_result
    existing: TrackScanIndex | None
    meta: TrackMetadata | None
    artist: str
    album: str
    album_artist: str = ""
    album_artist_explicit: bool = False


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

    # ------------------------------------------------------------------
    # Scan pipeline
    # ------------------------------------------------------------------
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
                ScanProgress("Scanning…", 0, 0, 0, "Scanning…"),
            )

            whitelist_entries = self.db.get_whitelisted_folders()
            blacklist_entries = self.db.get_blacklisted_folders()
            include_hidden = self.config.get_bool("include_hidden_folders")
            auto_remove_missing = self.config.get_bool("auto_remove_missing")

            whitelist_roots = [normalize_folder_path(w.path) for w in whitelist_entries if w.enabled]
            blacklist_roots = [normalize_folder_path(b.path) for b in blacklist_entries if b.enabled]

            existing_index = self.db.get_track_scan_index()
            force_reparse = self.db.get_setting(_SCAN_VERSION_KEY) != _SCAN_VERSION
            seen_paths: set[str] = set()
            records: list[_FileRecord] = []
            parsed_count = 0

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

                        resolved_path = fpath.resolve()
                        resolved_str = str(resolved_path)
                        seen_paths.add(resolved_str)
                        tracks_found += 1

                        existing = existing_index.get(resolved_str)
                        unchanged = False
                        if existing is not None and not force_reparse:
                            unchanged = (
                                abs(existing.modified_at - st.st_mtime) < 1e-6
                                and existing.file_size == int(st.st_size)
                                and not existing.missing
                                and existing.excluded_reason is None
                                and existing.whitelisted_folder_id == wl_entry.id
                            )

                        if unchanged and existing is not None:
                            records.append(
                                _FileRecord(
                                    wl_id=wl_entry.id,
                                    path=resolved_path,
                                    resolved_path=resolved_str,
                                    stat=st,
                                    existing=existing,
                                    meta=None,
                                    artist=existing.artist_name or "Unknown Artist",
                                    album=existing.album_title or "Unknown Album",
                                    album_artist=existing.album_artist,
                                    album_artist_explicit=existing.album_artist_explicit,
                                )
                            )
                            continue

                        meta = self._parse_file(resolved_path)
                        if meta is None:
                            errors_count += 1
                            if existing is not None:
                                records.append(
                                    _FileRecord(
                                        wl_id=wl_entry.id,
                                        path=resolved_path,
                                        resolved_path=resolved_str,
                                        stat=st,
                                        existing=existing,
                                        meta=None,
                                        artist=existing.artist_name or "Unknown Artist",
                                        album=existing.album_title or "Unknown Album",
                                        album_artist=existing.album_artist,
                                        album_artist_explicit=existing.album_artist_explicit,
                                    )
                                )
                            continue

                        records.append(
                            _FileRecord(
                                wl_id=wl_entry.id,
                                path=resolved_path,
                                resolved_path=resolved_str,
                                stat=st,
                                existing=existing,
                                meta=meta,
                                artist=meta.artist or "Unknown Artist",
                                album=meta.album or "Unknown Album",
                                album_artist=meta.album_artist.strip(),
                                album_artist_explicit=bool(meta.album_artist.strip())
                                or meta.compilation,
                            )
                        )
                        parsed_count += 1
                        if parsed_count % 50 == 0:
                            self._emit(
                                on_progress,
                                ScanProgress(
                                    "Scanning…",
                                    tracks_found,
                                    skipped_blacklisted,
                                    errors_count,
                                    f"Found {tracks_found} tracks",
                                ),
                            )

            self._resolve_album_grouping(records)
            errors_count += self._apply_records(
                records,
                on_progress=on_progress,
                tracks_found=tracks_found,
                skipped_blacklisted=skipped_blacklisted,
                errors_count=errors_count,
            )

            missing_ids: list[int] = []
            for path_str, existing in existing_index.items():
                if path_str in seen_paths:
                    continue
                if is_blacklisted(Path(path_str), blacklist_roots):
                    continue
                if existing.excluded_reason == "blacklisted":
                    continue
                missing_ids.append(existing.id)

            if missing_ids:
                if auto_remove_missing:
                    self.db.delete_tracks_by_ids(missing_ids)
                else:
                    self.db.mark_tracks_missing(missing_ids)

            self.db.delete_orphan_albums()
            cleanup_unused_covers(self.db.get_used_cover_paths())
            self.db.set_setting(_SCAN_VERSION_KEY, _SCAN_VERSION)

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
                message=f"Scan failed: {exc}",
            )
            self._emit(on_complete, err_progress)
        finally:
            with self._scan_lock:
                self._scanning = False

    def _parse_file(self, fpath: Path) -> TrackMetadata | None:
        try:
            with fpath.open("rb") as fh:
                fh.read(16)
            meta = self.metadata_service.extract(fpath)
        except Exception as exc:
            logger.warning("Skipping unreadable/corrupt file %s: %s", fpath, exc)
            return None
        if meta is None:
            return None
        return meta

    @staticmethod
    def _resolve_album_grouping(records: list[_FileRecord]) -> None:
        """Resolve one album artist per normalized Album Name.

        v0.1.4 groups same-name albums into a single entry even when track or
        Album Artist tags differ, using "Various Artists" for multi-artist
        releases. An explicit, consistent Album Artist tag is still honoured.
        """
        resolved: dict[str, set[str]] = {}
        explicit_names: dict[str, set[str]] = {}

        for rec in records:
            key = normalize_group_key(rec.album or "Unknown Album")
            explicit = ""
            if rec.meta is not None:
                explicit = rec.meta.album_artist.strip()
                if not explicit and rec.meta.compilation:
                    explicit = "Various Artists"
            elif rec.album_artist_explicit:
                explicit = rec.album_artist.strip()
            artist_name = explicit or rec.artist or "Unknown Artist"
            resolved.setdefault(key, set()).add(normalize_group_key(artist_name))
            if explicit:
                explicit_names.setdefault(key, set()).add(explicit)

        for rec in records:
            key = normalize_group_key(rec.album or "Unknown Album")
            explicit = ""
            if rec.meta is not None:
                explicit = rec.meta.album_artist.strip()
                if not explicit and rec.meta.compilation:
                    explicit = "Various Artists"
            elif rec.album_artist_explicit:
                explicit = rec.album_artist.strip()

            candidates = explicit_names.get(key) or resolved.get(key) or set()
            if explicit and len(explicit_names.get(key, set())) == 1:
                rec.album_artist = next(iter(explicit_names[key]))
                rec.album_artist_explicit = True
            elif len(candidates) > 1 or len(resolved.get(key, set())) > 1:
                rec.album_artist = "Various Artists"
                rec.album_artist_explicit = True
            else:
                rec.album_artist = explicit or rec.artist or "Unknown Artist"
                rec.album_artist_explicit = bool(explicit)

    def _apply_records(
        self,
        records: list[_FileRecord],
        *,
        on_progress: Callable[[ScanProgress], None] | None,
        tracks_found: int,
        skipped_blacklisted: int,
        errors_count: int,
    ) -> int:
        apply_errors = 0
        batch_size = 100
        for start in range(0, len(records), batch_size):
            batch = records[start : start + batch_size]
            now = utc_now_iso()
            with self.db.transaction() as conn:
                for rec in batch:
                    try:
                        if rec.meta is not None:
                            self._upsert_parsed_record(conn, rec, now)
                            continue

                        existing = rec.existing
                        if existing is None:
                            continue
                        desired_explicit = 1 if rec.album_artist_explicit else 0
                        if (
                            existing.album_artist == rec.album_artist
                            and int(existing.album_artist_explicit) == desired_explicit
                        ):
                            continue
                        artist_id = existing.artist_id or self.db.get_or_create_artist(
                            conn, rec.artist
                        )
                        album_id = self.db.get_or_create_album(
                            conn,
                            title=rec.album,
                            album_artist=rec.album_artist,
                            year=existing.year,
                            cover_path=existing.cover_path,
                        )
                        conn.execute(
                            """
                            UPDATE tracks
                            SET artist_id = ?, album_id = ?, album_artist = ?,
                                album_artist_explicit = ?, updated_at = ?
                            WHERE id = ?
                            """,
                            (
                                artist_id,
                                album_id,
                                rec.album_artist,
                                desired_explicit,
                                now,
                                existing.id,
                            ),
                        )
                    except Exception as exc:
                        apply_errors += 1
                        errors_count += 1
                        logger.warning(
                            "Skipping track %s due to DB error: %s",
                            rec.resolved_path,
                            exc,
                        )
            if batch_size and (start + batch_size) % 100 == 0:
                self._emit(
                    on_progress,
                    ScanProgress(
                        "Scanning…",
                        tracks_found,
                        skipped_blacklisted,
                        errors_count,
                        f"Updating {min(start + batch_size, len(records))} of {len(records)} tracks",
                    ),
                )
        return apply_errors

    def _upsert_parsed_record(
        self,
        conn: object,
        rec: _FileRecord,
        now: str,
    ) -> None:
        meta = rec.meta
        if meta is None:
            return
        assert isinstance(conn, object)
        artist_id = self.db.get_or_create_artist(conn, rec.artist)  # type: ignore[arg-type]
        album_id = self.db.get_or_create_album(
            conn,  # type: ignore[arg-type]
            title=rec.album,
            album_artist=rec.album_artist,
            year=meta.year,
            cover_path=meta.cover_path,
        )
        conn.execute(  # type: ignore[attr-defined]
            """
            INSERT INTO tracks (
                path, file_name, title, artist_id, album_id, album_artist,
                album_artist_explicit, genre, year, track_number, duration, format,
                bitrate, sample_rate, bit_depth, codec, file_size, modified_at,
                cover_path, created_at, updated_at, missing, whitelisted_folder_id,
                excluded_reason
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, NULL)
            ON CONFLICT(path) DO UPDATE SET
                file_name = excluded.file_name,
                title = excluded.title,
                artist_id = excluded.artist_id,
                album_id = excluded.album_id,
                album_artist = excluded.album_artist,
                album_artist_explicit = excluded.album_artist_explicit,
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
                rec.resolved_path,
                rec.path.name,
                meta.title,
                artist_id,
                album_id,
                rec.album_artist,
                1 if rec.album_artist_explicit else 0,
                meta.genre,
                meta.year,
                meta.track_number,
                meta.duration,
                meta.audio_format,
                meta.bitrate,
                meta.sample_rate,
                meta.bit_depth,
                meta.codec,
                int(rec.stat.st_size),
                float(rec.stat.st_mtime),
                meta.cover_path,
                now,
                now,
                rec.wl_id,
            ),
        )

    def apply_blacklist_now(self, blacklist_path: Path) -> int:
        affected = self.db.exclude_tracks_under_prefix(str(blacklist_path), reason="blacklisted")
        cleanup_unused_covers(self.db.get_used_cover_paths())
        return affected

    def remove_whitelist_and_tracks(self, whitelist_id: int, folder_path: Path) -> int:
        removed = self.db.delete_tracks_for_whitelist(whitelist_id, str(folder_path))
        self.db.remove_whitelisted_folder(whitelist_id)
        self.db.delete_orphan_albums()
        cleanup_unused_covers(self.db.get_used_cover_paths())
        return removed
