from __future__ import annotations

import logging
import math
import sqlite3

from sonwav.database.db import Database
from sonwav.models import Track
from sonwav.utils.time_utils import utc_now_iso

logger = logging.getLogger(__name__)

_MAX_DELTA = 2.0
_MIN_DELTA = 0.05
_QUALIFY_SECONDS = 30.0
_TOP_LIMIT = 5


class ListeningStatsService:
    """Track per-session listening time and aggregate lifetime statistics.

    A session is opened lazily on the first real playback tick, so skipped
    tracks never leave empty rows. Pause/resume continues the same session by
    re-aligning the last seen position instead of restarting qualification.
    """

    def __init__(self, db: Database) -> None:
        self.db = db
        self._current_id: int | None = None
        self._pending_track: Track | None = None
        self._track_id: int | None = None
        self._seconds: float = 0.0
        self._last_position: float = 0.0
        self._duration: float = 0.0
        self._qualified: bool = False
        self._dirty: bool = False

    def _prepare(self, track: Track | None) -> None:
        self._pending_track = track
        self._track_id = track.id if track is not None else None
        self._seconds = 0.0
        self._last_position = 0.0
        self._duration = float(track.duration or 0.0) if track is not None else 0.0
        self._qualified = False
        self._dirty = False

    def _ensure_started(self) -> None:
        if self._current_id is not None or self._pending_track is None:
            return
        track = self._pending_track
        now = utc_now_iso()
        try:
            with self.db.transaction() as conn:
                cur = conn.execute(
                    """
                    INSERT INTO listening_sessions (
                        track_id, track_title, artist_name, album_title,
                        seconds, qualified, started_at, updated_at
                    )
                    VALUES (?, ?, ?, ?, 0.0, 0, ?, ?)
                    """,
                    (
                        track.id,
                        track.title,
                        track.artist_name,
                        track.album_title,
                        now,
                        now,
                    ),
                )
                self._current_id = int(cur.lastrowid)
                self._pending_track = None
        except Exception:
            logger.exception("Could not start listening session")

    def start_session(self, track: Track | None) -> None:
        """Begin a fresh deferred session for *track*."""
        self.end_session()
        self._prepare(track)

    def on_track_changed(self, track: Track | None) -> None:
        """Switch sessions only when the playing track identity changes."""
        new_id = track.id if track is not None else None
        if new_id == self._track_id:
            # PlaybackState changed to PLAYING before on_track_changed fired;
            # keep the session prepared by the state hook.
            return
        self.end_session()
        self._prepare(track)

    def on_state_changed(self, state: object, track: Track | None, position: float = 0.0) -> None:
        """React to transport state changes without duplicating sessions."""
        name = getattr(state, "value", str(state))
        if name == "playing":
            new_id = track.id if track is not None else None
            if new_id != self._track_id or (
                self._current_id is None and self._pending_track is None
            ):
                self.end_session()
                self._prepare(track)
            # Re-align on resume so a jump in position is not counted as play time.
            try:
                self._last_position = max(0.0, float(position or 0.0))
            except (TypeError, ValueError):
                self._last_position = 0.0
        elif name == "paused":
            self.flush()
        elif name == "stopped":
            self.end_session()

    def update(self, position: float, duration: float) -> None:
        """Accumulate played time from a position tick during playback."""
        if self._track_id is None:
            return
        try:
            pos = max(0.0, float(position))
            dur = float(duration)
        except (TypeError, ValueError):
            return
        if not math.isfinite(pos) or not math.isfinite(dur):
            return

        delta = min(_MAX_DELTA, max(0.0, pos - self._last_position))
        self._last_position = pos
        if delta <= _MIN_DELTA:
            return

        self._ensure_started()
        if self._current_id is None:
            return

        self._duration = max(0.0, dur)
        self._seconds += delta
        if not self._qualified and (
            self._seconds >= _QUALIFY_SECONDS
            or (self._duration > 0 and self._seconds >= self._duration * 0.5)
        ):
            self._qualified = True
        self._dirty = True

    def flush(self) -> None:
        """Persist accumulated seconds and qualification for the current session."""
        if self._current_id is None or not self._dirty:
            return
        try:
            with self.db.transaction() as conn:
                conn.execute(
                    """
                    UPDATE listening_sessions
                    SET seconds = ?, qualified = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        round(self._seconds, 3),
                        int(self._qualified),
                        utc_now_iso(),
                        self._current_id,
                    ),
                )
            self._dirty = False
        except Exception:
            logger.exception("Could not flush listening session")

    def end_session(self) -> None:
        """Flush and clear the current session state."""
        self.flush()
        self._current_id = None
        self._pending_track = None
        self._track_id = None
        self._seconds = 0.0
        self._last_position = 0.0
        self._duration = 0.0
        self._qualified = False
        self._dirty = False

    @staticmethod
    def _top_grouped(conn: sqlite3.Connection, column: str) -> list[dict[str, object]]:
        rows = conn.execute(
            f"""
            SELECT {column} AS name,
                   COUNT(*) AS plays,
                   COALESCE(SUM(seconds), 0.0) AS seconds
            FROM listening_sessions
            WHERE qualified = 1
            GROUP BY {column}
            ORDER BY plays DESC, seconds DESC
            LIMIT ?
            """,
            (_TOP_LIMIT,),
        ).fetchall()
        return [
            {
                "name": str(row["name"] or ""),
                "plays": int(row["plays"]),
                "seconds": float(row["seconds"] or 0.0),
            }
            for row in rows
        ]

    def get_summary(self) -> dict:
        """Return total listening time, qualified plays and top grouped counts."""
        try:
            with self.db._lock:
                conn = self.db.connect()
                totals = conn.execute(
                    """
                    SELECT COALESCE(SUM(seconds), 0.0) AS total_seconds,
                           COALESCE(SUM(CASE WHEN qualified = 1 THEN 1 ELSE 0 END), 0) AS total_plays
                    FROM listening_sessions
                    """
                ).fetchone()
                top_tracks = [
                    {
                        "name": f"{row['track_title']} — {row['artist_name']}",
                        "plays": int(row["plays"]),
                        "seconds": float(row["seconds"] or 0.0),
                    }
                    for row in conn.execute(
                        """
                        SELECT track_title, artist_name,
                               COUNT(*) AS plays,
                               COALESCE(SUM(seconds), 0.0) AS seconds
                        FROM listening_sessions
                        WHERE qualified = 1
                        GROUP BY track_title, artist_name
                        ORDER BY plays DESC, seconds DESC
                        LIMIT ?
                        """,
                        (_TOP_LIMIT,),
                    ).fetchall()
                ]
                return {
                    "total_seconds": float(totals["total_seconds"] or 0.0),
                    "total_plays": int(totals["total_plays"] or 0),
                    "top_tracks": top_tracks,
                    "top_artists": self._top_grouped(conn, "artist_name"),
                    "top_albums": self._top_grouped(conn, "album_title"),
                }
        except Exception:
            logger.exception("Could not load listening statistics")
            return {
                "total_seconds": 0.0,
                "total_plays": 0,
                "top_tracks": [],
                "top_artists": [],
                "top_albums": [],
            }

    def close(self) -> None:
        """Flush the active session on shutdown."""
        self.end_session()
