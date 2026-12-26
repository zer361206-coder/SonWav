from __future__ import annotations

import logging
import sqlite3
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

from sonwav.models import Album, Artist, Playlist, Track
from sonwav.utils.time_utils import utc_now_iso

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class FolderEntry:
    id: int
    path: str
    enabled: bool


@dataclass(slots=True)
class TrackScanIndex:
    id: int
    path: str
    modified_at: float
    file_size: int
    missing: bool
    excluded_reason: str | None
    whitelisted_folder_id: int | None
    artist_id: int | None
    album_id: int | None
    artist_name: str
    album_title: str
    album_artist: str
    album_artist_explicit: bool
    year: str
    cover_path: str | None


def normalize_group_key(value: str) -> str:
    """Case-insensitive, trimmed key for album/artist grouping."""
    return " ".join((value or "").strip().split()).casefold()


class Database:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self._lock = threading.RLock()
        self._conn: sqlite3.Connection | None = None

    def connect(self) -> sqlite3.Connection:
        with self._lock:
            if self._conn is None:
                self.db_path.parent.mkdir(parents=True, exist_ok=True)
                conn = sqlite3.connect(
                    str(self.db_path),
                    check_same_thread=False,
                    timeout=30.0,
                )
                conn.row_factory = sqlite3.Row
                conn.execute("PRAGMA foreign_keys = ON;")
                conn.execute("PRAGMA journal_mode = WAL;")
                self._conn = conn
            return self._conn

    def initialize(self) -> None:
        schema_path = Path(__file__).with_name("schema.sql")
        schema_sql = schema_path.read_text(encoding="utf-8")
        with self._lock:
            conn = self.connect()
            conn.executescript(schema_sql)
            self._migrate_tracks_table(conn)
            self._migrate_albums_table(conn)
            conn.commit()
            logger.info("SQLite database initialized at %s", self.db_path)

    @staticmethod
    def _migrate_tracks_table(conn: sqlite3.Connection) -> None:
        """Add columns introduced after the original tracks table."""
        columns = {
            str(row["name"])
            for row in conn.execute("PRAGMA table_info(tracks)").fetchall()
        }
        additions = {
            "bit_depth": "INTEGER NOT NULL DEFAULT 0",
            "codec": "TEXT NOT NULL DEFAULT ''",
            "album_artist_explicit": "INTEGER NOT NULL DEFAULT 0",
        }
        for name, definition in additions.items():
            if name not in columns:
                conn.execute(f"ALTER TABLE tracks ADD COLUMN {name} {definition}")

    @staticmethod
    def _migrate_albums_table(conn: sqlite3.Connection) -> None:
        """Add grouping keys used to keep albums from different artists apart."""
        columns = {
            str(row["name"])
            for row in conn.execute("PRAGMA table_info(albums)").fetchall()
        }
        if "title_key" not in columns:
            conn.execute("ALTER TABLE albums ADD COLUMN title_key TEXT NOT NULL DEFAULT ''")
        if "album_artist_key" not in columns:
            conn.execute(
                "ALTER TABLE albums ADD COLUMN album_artist_key TEXT NOT NULL DEFAULT ''"
            )

        rows = conn.execute(
            """
            SELECT al.id, al.title, al.title_key, al.album_artist_key, ar.name AS artist_name
            FROM albums al
            LEFT JOIN artists ar ON ar.id = al.artist_id
            """
        ).fetchall()
        for row in rows:
            title_key = str(row["title_key"] or "") or normalize_group_key(
                str(row["title"] or "Unknown Album")
            )
            album_artist_key = str(row["album_artist_key"] or "") or normalize_group_key(
                str(row["artist_name"] or "Unknown Artist")
            )
            if (
                title_key != str(row["title_key"] or "")
                or album_artist_key != str(row["album_artist_key"] or "")
            ):
                conn.execute(
                    "UPDATE albums SET title_key = ?, album_artist_key = ? WHERE id = ?",
                    (title_key, album_artist_key, int(row["id"])),
                )
        # v0.1.4 groups by normalized Album Name only. Collapse legacy rows
        # that share a title_key before the scanner reparses, so reassigning
        # tracks never hits UNIQUE(title, artist_id).
        groups = conn.execute(
            """
            SELECT title_key, COUNT(*) AS cnt FROM albums
            WHERE title_key != '' GROUP BY title_key HAVING cnt > 1
            """
        ).fetchall()
        for group in groups:
            keep = conn.execute(
                "SELECT MIN(id) FROM albums WHERE title_key = ?",
                (group["title_key"],),
            ).fetchone()[0]
            dup_ids = [
                int(r["id"])
                for r in conn.execute(
                    "SELECT id FROM albums WHERE title_key = ? AND id != ?",
                    (group["title_key"], keep),
                ).fetchall()
            ]
            placeholders = ",".join("?" for _ in dup_ids)
            conn.execute(
                f"UPDATE tracks SET album_id = ? WHERE album_id IN ({placeholders})",
                [keep, *dup_ids],
            )
            conn.execute(
                f"DELETE FROM albums WHERE id IN ({placeholders})", dup_ids
            )
        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_albums_group_key
            ON albums(title_key, album_artist_key)
            """
        )

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            conn = self.connect()
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                logger.exception("Database transaction rolled back")
                raise

    # ------------------------------------------------------------------
    # Settings
    # ------------------------------------------------------------------
    def get_setting(self, key: str) -> str | None:
        with self._lock:
            row = self.connect().execute(
                "SELECT value FROM settings WHERE key = ?",
                (key,),
            ).fetchone()
            return str(row["value"]) if row else None

    def get_all_settings(self) -> dict[str, str]:
        with self._lock:
            rows = self.connect().execute("SELECT key, value FROM settings").fetchall()
            return {str(r["key"]): str(r["value"]) for r in rows}

    def set_setting(self, key: str, value: str) -> None:
        now = utc_now_iso()
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT INTO settings (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
                """,
                (key, value, now),
            )

    # ------------------------------------------------------------------
    # Whitelist / Blacklist Folders
    # ------------------------------------------------------------------
    def get_whitelisted_folders(self) -> list[FolderEntry]:
        with self._lock:
            rows = self.connect().execute(
                "SELECT id, path, enabled FROM whitelisted_folders ORDER BY path ASC"
            ).fetchall()
            return [
                FolderEntry(
                    id=int(r["id"]),
                    path=str(r["path"]),
                    enabled=bool(r["enabled"]),
                )
                for r in rows
            ]

    def add_whitelisted_folder(self, path: str) -> int:
        now = utc_now_iso()
        with self.transaction() as conn:
            cur = conn.execute(
                """
                INSERT INTO whitelisted_folders (path, enabled, created_at, updated_at)
                VALUES (?, 1, ?, ?)
                """,
                (path, now, now),
            )
            return int(cur.lastrowid)

    def remove_whitelisted_folder(self, folder_id: int) -> None:
        with self.transaction() as conn:
            conn.execute("DELETE FROM whitelisted_folders WHERE id = ?", (folder_id,))

    def get_blacklisted_folders(self) -> list[FolderEntry]:
        with self._lock:
            rows = self.connect().execute(
                "SELECT id, path, enabled FROM blacklisted_folders ORDER BY path ASC"
            ).fetchall()
            return [
                FolderEntry(
                    id=int(r["id"]),
                    path=str(r["path"]),
                    enabled=bool(r["enabled"]),
                )
                for r in rows
            ]

    def add_blacklisted_folder(self, path: str) -> int:
        now = utc_now_iso()
        with self.transaction() as conn:
            cur = conn.execute(
                """
                INSERT INTO blacklisted_folders (path, enabled, created_at, updated_at)
                VALUES (?, 1, ?, ?)
                """,
                (path, now, now),
            )
            return int(cur.lastrowid)

    def remove_blacklisted_folder(self, folder_id: int) -> None:
        with self.transaction() as conn:
            conn.execute("DELETE FROM blacklisted_folders WHERE id = ?", (folder_id,))

    def count_tracks_in_whitelist(self, whitelist_id: int) -> int:
        with self._lock:
            row = self.connect().execute(
                """
                SELECT COUNT(*) AS cnt FROM tracks
                WHERE whitelisted_folder_id = ? AND missing = 0 AND excluded_reason IS NULL
                """,
                (whitelist_id,),
            ).fetchone()
            return int(row["cnt"]) if row else 0

    def count_excluded_tracks_under_prefix(self, prefix_path: str) -> int:
        prefix = prefix_path.rstrip("/") + "/%"
        with self._lock:
            row = self.connect().execute(
                """
                SELECT COUNT(*) AS cnt FROM tracks
                WHERE (path = ? OR path LIKE ?) AND excluded_reason = 'blacklisted'
                """,
                (prefix_path, prefix),
            ).fetchone()
            return int(row["cnt"]) if row else 0

    # ------------------------------------------------------------------
    # Artists & Albums
    # ------------------------------------------------------------------
    def get_or_create_artist(self, conn: sqlite3.Connection, name: str) -> int:
        clean = name.strip() or "Unknown Artist"
        row = conn.execute(
            "SELECT id FROM artists WHERE name = ? COLLATE NOCASE ORDER BY id LIMIT 1",
            (clean,),
        ).fetchone()
        if row:
            return int(row["id"])
        cur = conn.execute(
            "INSERT INTO artists (name, created_at) VALUES (?, ?)",
            (clean, utc_now_iso()),
        )
        return int(cur.lastrowid)

    def get_or_create_album(
        self,
        conn: sqlite3.Connection,
        title: str,
        album_artist: str,
        year: str = "",
        cover_path: str | None = None,
    ) -> int:
        clean_title = title.strip() or "Unknown Album"
        clean_artist = album_artist.strip() or "Unknown Artist"
        title_key = normalize_group_key(clean_title)
        album_artist_key = normalize_group_key(clean_artist)
        row = conn.execute(
            """
            SELECT al.id, al.title, al.cover_path, al.year,
                   COALESCE(ar.name, '') AS artist_name
            FROM albums al
            LEFT JOIN artists ar ON ar.id = al.artist_id
            WHERE al.title_key = ?
            ORDER BY CASE WHEN COALESCE(ar.name, '') = ? THEN 0 ELSE 1 END, al.id
            LIMIT 1
            """,
            (title_key, clean_artist),
        ).fetchone()
        if row:
            updates: list[str] = []
            params: list[object] = []
            if cover_path and not row["cover_path"]:
                updates.append("cover_path = ?")
                params.append(cover_path)
            if year and not row["year"]:
                updates.append("year = ?")
                params.append(year)
            if clean_artist and normalize_group_key(str(row["artist_name"])) != album_artist_key:
                target_artist_id = self.get_or_create_artist(conn, clean_artist)
                conflict = conn.execute(
                    """
                    SELECT 1 FROM albums
                    WHERE title = ? AND artist_id = ? AND id != ? LIMIT 1
                    """,
                    (row["title"], target_artist_id, int(row["id"])),
                ).fetchone()
                if conflict is None:
                    updates.append("artist_id = ?")
                    updates.append("album_artist_key = ?")
                    params.append(target_artist_id)
                    params.append(album_artist_key)
            if updates:
                params.append(int(row["id"]))
                conn.execute(
                    f"UPDATE albums SET {', '.join(updates)} WHERE id = ?", params
                )
            return int(row["id"])
        artist_id = self.get_or_create_artist(conn, clean_artist)
        cur = conn.execute(
            """
            INSERT INTO albums (
                title, title_key, artist_id, album_artist_key, year, cover_path, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                clean_title,
                title_key,
                artist_id,
                album_artist_key,
                year,
                cover_path,
                utc_now_iso(),
            ),
        )
        return int(cur.lastrowid)

    def get_artists(self, sort_by: str = "title") -> list[Artist]:
        order_map = {
            "title": "a.name COLLATE NOCASE ASC",
            "artist": "a.name COLLATE NOCASE ASC",
            "name": "a.name COLLATE NOCASE ASC",
            "duration": "total_duration DESC, a.name COLLATE NOCASE ASC",
            "date_added": "date_added DESC, a.name COLLATE NOCASE ASC",
        }
        order_clause = order_map.get(sort_by, order_map["title"])
        with self._lock:
            rows = self.connect().execute(
                f"""
                SELECT a.id, a.name,
                       COUNT(DISTINCT t.id) AS track_count,
                       COUNT(DISTINCT t.album_id) AS album_count,
                       COALESCE(SUM(t.duration), 0.0) AS total_duration,
                       COALESCE(MAX(t.created_at), '') AS date_added
                FROM artists a
                JOIN tracks t ON t.artist_id = a.id
                WHERE t.missing = 0 AND t.excluded_reason IS NULL
                GROUP BY a.id
                ORDER BY {order_clause}
                """
            ).fetchall()
            return [
                Artist(
                    id=int(r["id"]),
                    name=str(r["name"]),
                    track_count=int(r["track_count"]),
                    album_count=int(r["album_count"]),
                    duration=float(r["total_duration"] or 0.0),
                    date_added=str(r["date_added"] or ""),
                )
                for r in rows
            ]

    def get_artist(self, artist_id: int) -> Artist | None:
        with self._lock:
            row = self.connect().execute(
                """
                SELECT a.id, a.name,
                       COUNT(DISTINCT t.id) AS track_count,
                       COUNT(DISTINCT t.album_id) AS album_count,
                       COALESCE(SUM(t.duration), 0.0) AS total_duration,
                       COALESCE(MAX(t.created_at), '') AS date_added
                FROM artists a
                LEFT JOIN tracks t
                    ON t.artist_id = a.id
                   AND t.missing = 0
                   AND t.excluded_reason IS NULL
                WHERE a.id = ?
                GROUP BY a.id
                """,
                (artist_id,),
            ).fetchone()
            if row is None:
                return None
            return Artist(
                id=int(row["id"]),
                name=str(row["name"]),
                track_count=int(row["track_count"]),
                album_count=int(row["album_count"]),
                duration=float(row["total_duration"] or 0.0),
                date_added=str(row["date_added"] or ""),
            )

    def get_albums(self, sort_by: str = "title") -> list[Album]:
        order_map = {
            "title": "al.title COLLATE NOCASE ASC, artist_name COLLATE NOCASE ASC",
            "artist": "artist_name COLLATE NOCASE ASC, al.title COLLATE NOCASE ASC",
            "duration": "total_duration DESC, al.title COLLATE NOCASE ASC",
            "date_added": "date_added DESC, al.title COLLATE NOCASE ASC",
        }
        order_clause = order_map.get(sort_by, order_map["title"])
        with self._lock:
            rows = self.connect().execute(
                f"""
                SELECT al.id, al.title,
                       COALESCE(ar.name, 'Unknown Artist') AS artist_name,
                       al.year, al.cover_path,
                       COUNT(t.id) AS track_count,
                       COALESCE(SUM(t.duration), 0.0) AS total_duration,
                       COALESCE(MAX(t.created_at), '') AS date_added
                FROM albums al
                LEFT JOIN artists ar ON ar.id = al.artist_id
                JOIN tracks t ON t.album_id = al.id
                WHERE t.missing = 0 AND t.excluded_reason IS NULL
                GROUP BY al.id
                ORDER BY {order_clause}
                """
            ).fetchall()
            return [
                Album(
                    id=int(r["id"]),
                    title=str(r["title"]),
                    artist_name=str(r["artist_name"]),
                    year=str(r["year"] or ""),
                    cover_path=str(r["cover_path"]) if r["cover_path"] else None,
                    track_count=int(r["track_count"]),
                    duration=float(r["total_duration"] or 0.0),
                    date_added=str(r["date_added"] or ""),
                )
                for r in rows
            ]

    def get_album(self, album_id: int) -> Album | None:
        with self._lock:
            row = self.connect().execute(
                """
                SELECT al.id, al.title,
                       COALESCE(ar.name, 'Unknown Artist') AS artist_name,
                       al.year, al.cover_path,
                       COUNT(t.id) AS track_count,
                       COALESCE(SUM(t.duration), 0.0) AS total_duration,
                       COALESCE(MAX(t.created_at), '') AS date_added
                FROM albums al
                LEFT JOIN artists ar ON ar.id = al.artist_id
                LEFT JOIN tracks t
                    ON t.album_id = al.id
                   AND t.missing = 0
                   AND t.excluded_reason IS NULL
                WHERE al.id = ?
                GROUP BY al.id
                """,
                (album_id,),
            ).fetchone()
            if row is None:
                return None
            return Album(
                id=int(row["id"]),
                title=str(row["title"]),
                artist_name=str(row["artist_name"]),
                year=str(row["year"] or ""),
                cover_path=str(row["cover_path"]) if row["cover_path"] else None,
                track_count=int(row["track_count"]),
                duration=float(row["total_duration"] or 0.0),
                date_added=str(row["date_added"] or ""),
            )

    # ------------------------------------------------------------------
    # Tracks
    # ------------------------------------------------------------------
    def _row_to_track(self, r: sqlite3.Row) -> Track:
        return Track(
            id=int(r["id"]),
            path=str(r["path"]),
            title=str(r["title"]),
            artist_name=str(r["artist_name"] or "Unknown Artist"),
            album_title=str(r["album_title"] or "Unknown Album"),
            album_artist=str(r["album_artist"] or ""),
            genre=str(r["genre"] or ""),
            year=str(r["year"] or ""),
            track_number=int(r["track_number"]) if r["track_number"] is not None else None,
            duration=float(r["duration"] or 0.0),
            format=str(r["format"] or ""),
            bitrate=int(r["bitrate"] or 0),
            sample_rate=int(r["sample_rate"] or 0),
            bit_depth=int(r["bit_depth"] or 0),
            codec=str(r["codec"] or ""),
            file_size=int(r["file_size"] or 0),
            cover_path=str(r["cover_path"]) if r["cover_path"] else None,
        )

    def get_tracks(
        self,
        search: str = "",
        artist_id: int | None = None,
        album_id: int | None = None,
        sort_by: str = "title",
        include_missing: bool = False,
    ) -> list[Track]:
        sort_map = {
            "title": "t.title COLLATE NOCASE ASC",
            "artist": "artist_name COLLATE NOCASE ASC, album_title COLLATE NOCASE ASC, t.track_number ASC",
            "album": "album_title COLLATE NOCASE ASC, t.track_number IS NULL ASC, t.track_number ASC, t.title COLLATE NOCASE ASC",
            "track_number": "t.track_number IS NULL ASC, t.track_number ASC, t.title COLLATE NOCASE ASC",
            "duration": "t.duration DESC",
            "date_added": "t.created_at DESC",
            "release_year": "t.year = '' ASC, CAST(t.year AS INTEGER) DESC, album_title COLLATE NOCASE ASC, t.track_number IS NULL ASC, t.track_number ASC, t.title COLLATE NOCASE ASC",
        }
        order_clause = sort_map.get(sort_by, sort_map["title"])

        conditions = ["t.excluded_reason IS NULL"]
        params: list[object] = []

        if not include_missing:
            conditions.append("t.missing = 0")
        if artist_id is not None:
            conditions.append("t.artist_id = ?")
            params.append(artist_id)
        if album_id is not None:
            conditions.append("t.album_id = ?")
            params.append(album_id)
        if search.strip():
            like = f"%{search.strip()}%"
            conditions.append(
                "(t.title LIKE ? OR COALESCE(ar.name, '') LIKE ? OR COALESCE(al.title, '') LIKE ?)"
            )
            params.extend([like, like, like])

        where_sql = " AND ".join(conditions)
        sql = f"""
            SELECT t.*,
                   COALESCE(ar.name, 'Unknown Artist') AS artist_name,
                   COALESCE(al.title, 'Unknown Album') AS album_title
            FROM tracks t
            LEFT JOIN artists ar ON ar.id = t.artist_id
            LEFT JOIN albums al ON al.id = t.album_id
            WHERE {where_sql}
            ORDER BY {order_clause}
        """
        with self._lock:
            rows = self.connect().execute(sql, params).fetchall()
            return [self._row_to_track(r) for r in rows]

    def get_track_scan_index(self) -> dict[str, TrackScanIndex]:
        with self._lock:
            rows = self.connect().execute(
                """
                SELECT t.id, t.path, t.modified_at, t.file_size, t.missing,
                       t.excluded_reason, t.whitelisted_folder_id,
                       t.artist_id, t.album_id, t.album_artist,
                       t.album_artist_explicit,
                       COALESCE(ar.name, '') AS artist_name,
                       COALESCE(al.title, '') AS album_title,
                       COALESCE(t.year, '') AS year,
                       t.cover_path
                FROM tracks t
                LEFT JOIN artists ar ON ar.id = t.artist_id
                LEFT JOIN albums al ON al.id = t.album_id
                """
            ).fetchall()
            return {
                str(r["path"]): TrackScanIndex(
                    id=int(r["id"]),
                    path=str(r["path"]),
                    modified_at=float(r["modified_at"] or 0.0),
                    file_size=int(r["file_size"] or 0),
                    missing=bool(r["missing"]),
                    excluded_reason=(
                        str(r["excluded_reason"]) if r["excluded_reason"] else None
                    ),
                    whitelisted_folder_id=(
                        int(r["whitelisted_folder_id"])
                        if r["whitelisted_folder_id"] is not None
                        else None
                    ),
                    artist_id=int(r["artist_id"]) if r["artist_id"] is not None else None,
                    album_id=int(r["album_id"]) if r["album_id"] is not None else None,
                    artist_name=str(r["artist_name"] or ""),
                    album_title=str(r["album_title"] or ""),
                    album_artist=str(r["album_artist"] or ""),
                    album_artist_explicit=bool(r["album_artist_explicit"]),
                    year=str(r["year"] or ""),
                    cover_path=str(r["cover_path"]) if r["cover_path"] else None,
                )
                for r in rows
            }

    def delete_orphan_albums(self) -> None:
        with self.transaction() as conn:
            conn.execute(
                """
                DELETE FROM albums
                WHERE id NOT IN (
                    SELECT DISTINCT album_id FROM tracks WHERE album_id IS NOT NULL
                )
                """
            )

    def mark_tracks_missing(self, track_ids: list[int]) -> None:
        if not track_ids:
            return
        now = utc_now_iso()
        with self.transaction() as conn:
            conn.executemany(
                "UPDATE tracks SET missing = 1, excluded_reason = 'missing', updated_at = ? WHERE id = ?",
                [(now, tid) for tid in track_ids],
            )

    def delete_tracks_by_ids(self, track_ids: list[int]) -> None:
        if not track_ids:
            return
        with self.transaction() as conn:
            conn.executemany("DELETE FROM tracks WHERE id = ?", [(tid,) for tid in track_ids])

    def exclude_tracks_under_prefix(self, prefix_path: str, reason: str = "blacklisted") -> int:
        prefix = prefix_path.rstrip("/") + "/%"
        now = utc_now_iso()
        with self.transaction() as conn:
            cur = conn.execute(
                """
                UPDATE tracks
                SET excluded_reason = ?, updated_at = ?
                WHERE (path = ? OR path LIKE ?) AND (excluded_reason IS NULL OR excluded_reason != ?)
                """,
                (reason, now, prefix_path, prefix, reason),
            )
            return int(cur.rowcount)

    def delete_tracks_for_whitelist(self, whitelist_id: int, folder_path: str) -> int:
        prefix = folder_path.rstrip("/") + "/%"
        with self.transaction() as conn:
            cur = conn.execute(
                "DELETE FROM tracks WHERE whitelisted_folder_id = ? OR path = ? OR path LIKE ?",
                (whitelist_id, folder_path, prefix),
            )
            return int(cur.rowcount)

    def get_used_cover_paths(self) -> set[str]:
        with self._lock:
            rows = self.connect().execute(
                "SELECT DISTINCT cover_path FROM tracks WHERE cover_path IS NOT NULL"
            ).fetchall()
            return {str(r["cover_path"]) for r in rows if r["cover_path"]}

    # ------------------------------------------------------------------
    # Playlists
    # ------------------------------------------------------------------
    def get_playlists(self) -> list[Playlist]:
        with self._lock:
            rows = self.connect().execute(
                """
                SELECT p.id, p.name,
                       COUNT(pt.id) AS track_count
                FROM playlists p
                LEFT JOIN playlist_tracks pt ON pt.playlist_id = p.id
                GROUP BY p.id
                ORDER BY p.name COLLATE NOCASE ASC
                """
            ).fetchall()
            return [
                Playlist(
                    id=int(r["id"]),
                    name=str(r["name"]),
                    track_count=int(r["track_count"]),
                )
                for r in rows
            ]

    def create_playlist(self, name: str) -> int:
        now = utc_now_iso()
        with self.transaction() as conn:
            cur = conn.execute(
                "INSERT INTO playlists (name, created_at, updated_at) VALUES (?, ?, ?)",
                (name.strip(), now, now),
            )
            return int(cur.lastrowid)

    def rename_playlist(self, playlist_id: int, new_name: str) -> None:
        with self.transaction() as conn:
            conn.execute(
                "UPDATE playlists SET name = ?, updated_at = ? WHERE id = ?",
                (new_name.strip(), utc_now_iso(), playlist_id),
            )

    def delete_playlist(self, playlist_id: int) -> None:
        with self.transaction() as conn:
            conn.execute("DELETE FROM playlists WHERE id = ?", (playlist_id,))

    def get_playlist_tracks(self, playlist_id: int) -> list[Track]:
        with self._lock:
            rows = self.connect().execute(
                """
                SELECT t.*,
                       COALESCE(ar.name, 'Unknown Artist') AS artist_name,
                       COALESCE(al.title, 'Unknown Album') AS album_title
                FROM playlist_tracks pt
                JOIN tracks t ON t.id = pt.track_id
                LEFT JOIN artists ar ON ar.id = t.artist_id
                LEFT JOIN albums al ON al.id = t.album_id
                WHERE pt.playlist_id = ? AND t.missing = 0 AND t.excluded_reason IS NULL
                ORDER BY pt.position ASC
                """,
                (playlist_id,),
            ).fetchall()
            return [self._row_to_track(r) for r in rows]

    def add_track_to_playlist(self, playlist_id: int, track_id: int) -> None:
        self.add_tracks_to_playlist(playlist_id, [track_id])

    def add_tracks_to_playlist(
        self, playlist_id: int, track_ids: list[int]
    ) -> tuple[int, int]:
        """Append tracks in one transaction; return (added, skipped duplicates)."""
        if not track_ids:
            return 0, 0
        now = utc_now_iso()
        with self.transaction() as conn:
            existing_rows = conn.execute(
                "SELECT track_id FROM playlist_tracks WHERE playlist_id = ?",
                (playlist_id,),
            ).fetchall()
            existing = {int(row["track_id"]) for row in existing_rows}
            row = conn.execute(
                "SELECT COALESCE(MAX(position), -1) + 1 AS next_pos FROM playlist_tracks WHERE playlist_id = ?",
                (playlist_id,),
            ).fetchone()
            next_pos = int(row["next_pos"]) if row else 0
            added = 0
            skipped = 0
            seen: set[int] = set()
            for track_id in track_ids:
                if track_id in existing or track_id in seen:
                    skipped += 1
                    continue
                conn.execute(
                    """
                    INSERT INTO playlist_tracks (playlist_id, track_id, position, added_at)
                    VALUES (?, ?, ?, ?)
                    """,
                    (playlist_id, track_id, next_pos, now),
                )
                seen.add(track_id)
                next_pos += 1
                added += 1
            if added:
                conn.execute(
                    "UPDATE playlists SET updated_at = ? WHERE id = ?",
                    (now, playlist_id),
                )
            return added, skipped

    def remove_track_from_playlist(self, playlist_id: int, position: int) -> None:
        with self.transaction() as conn:
            rows = conn.execute(
                "SELECT id FROM playlist_tracks WHERE playlist_id = ? ORDER BY position ASC",
                (playlist_id,),
            ).fetchall()
            if 0 <= position < len(rows):
                target_id = int(rows[position]["id"])
                conn.execute("DELETE FROM playlist_tracks WHERE id = ?", (target_id,))
                remaining = conn.execute(
                    "SELECT id FROM playlist_tracks WHERE playlist_id = ? ORDER BY position ASC",
                    (playlist_id,),
                ).fetchall()
                for idx, rem in enumerate(remaining):
                    conn.execute(
                        "UPDATE playlist_tracks SET position = ? WHERE id = ?",
                        (idx, int(rem["id"])),
                    )

    # ------------------------------------------------------------------
    # Queue
    # ------------------------------------------------------------------
    def get_queue_tracks(self) -> list[Track]:
        with self._lock:
            rows = self.connect().execute(
                """
                SELECT t.*,
                       COALESCE(ar.name, 'Unknown Artist') AS artist_name,
                       COALESCE(al.title, 'Unknown Album') AS album_title
                FROM queue q
                JOIN tracks t ON t.id = q.track_id
                LEFT JOIN artists ar ON ar.id = t.artist_id
                LEFT JOIN albums al ON al.id = t.album_id
                WHERE t.missing = 0 AND t.excluded_reason IS NULL
                ORDER BY q.position ASC
                """
            ).fetchall()
            return [self._row_to_track(r) for r in rows]

    def replace_queue(self, track_ids: list[int]) -> None:
        now = utc_now_iso()
        with self.transaction() as conn:
            conn.execute("DELETE FROM queue")
            conn.executemany(
                "INSERT INTO queue (track_id, position, added_at) VALUES (?, ?, ?)",
                [(tid, idx, now) for idx, tid in enumerate(track_ids)],
            )

    def add_to_queue(self, track_id: int) -> None:
        with self.transaction() as conn:
            row = conn.execute("SELECT COALESCE(MAX(position), -1) + 1 AS next_pos FROM queue").fetchone()
            next_pos = int(row["next_pos"]) if row else 0
            conn.execute(
                "INSERT INTO queue (track_id, position, added_at) VALUES (?, ?, ?)",
                (track_id, next_pos, utc_now_iso()),
            )

    def clear_queue(self) -> None:
        with self.transaction() as conn:
            conn.execute("DELETE FROM queue")

    # ------------------------------------------------------------------
    # Scan state & Reset
    # ------------------------------------------------------------------
    def update_scan_state(
        self,
        status: str,
        tracks_found: int,
        skipped_blacklisted: int,
        errors_count: int,
        message: str,
    ) -> None:
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT INTO scan_state (id, last_scan_at, status, tracks_found, skipped_blacklisted, errors_count, message)
                VALUES (1, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    last_scan_at = excluded.last_scan_at,
                    status = excluded.status,
                    tracks_found = excluded.tracks_found,
                    skipped_blacklisted = excluded.skipped_blacklisted,
                    errors_count = excluded.errors_count,
                    message = excluded.message
                """,
                (utc_now_iso(), status, tracks_found, skipped_blacklisted, errors_count, message),
            )

    def reset_library_data(self) -> None:
        """Clear scanned tracks, albums, artists, playlists, queue, and scan state."""
        with self.transaction() as conn:
            conn.execute("DELETE FROM queue")
            conn.execute("DELETE FROM playlist_tracks")
            conn.execute("DELETE FROM playlists")
            conn.execute("DELETE FROM tracks")
            conn.execute("DELETE FROM albums")
            conn.execute("DELETE FROM artists")
            conn.execute("DELETE FROM scan_state")
            conn.execute("DELETE FROM settings WHERE key = 'playback_state'")
