from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from pathlib import Path

from gi.repository import GLib

from sonwav.database.db import Database
from sonwav.models import Track
from sonwav.services.playback_service import PlaybackService, PlaybackState
from sonwav.services.queue_service import QueueService, RepeatMode
from sonwav.utils.time_utils import utc_now_iso

logger = logging.getLogger(__name__)

_PLAYBACK_STATE_KEY = "playback_state"
_AUTOSAVE_SECONDS = 7


@dataclass(slots=True)
class RestoreResult:
    track: Track | None
    position: float
    duration: float
    queue_index: int
    shuffle: bool
    repeat: RepeatMode


class PlaybackStateService:
    """Persist and restore the last queue, track, position and play modes.

    Disk writes are event-driven (pause, track change, queue change, app close)
    plus a slow 7-second autosave while playing; the 250 ms position tick only
    updates an in-memory value.
    """

    def __init__(
        self,
        db: Database,
        queue_service: QueueService,
        playback_service: PlaybackService,
    ) -> None:
        self.db = db
        self.queue_service = queue_service
        self.playback = playback_service
        self._last_position = 0.0
        self._dirty = False
        self._restoring = False
        self._timer_source: int | None = None

    # ------------------------------------------------------------------
    # Lifecycle and event hooks
    # ------------------------------------------------------------------
    def start(self) -> None:
        if self._timer_source is None:
            self._timer_source = GLib.timeout_add_seconds(
                _AUTOSAVE_SECONDS, self._autosave_tick
            )

    def stop(self) -> None:
        if self._timer_source is not None:
            GLib.source_remove(self._timer_source)
            self._timer_source = None

    def update_position(self, position: float, _duration: float = 0.0) -> None:
        if self._restoring or self.playback.is_transitioning:
            return
        self._last_position = max(0.0, float(position))
        if self.playback.state == PlaybackState.PLAYING:
            self._dirty = True

    def on_state_changed(self, state: PlaybackState) -> None:
        if self._restoring:
            return
        if state == PlaybackState.PAUSED:
            self._sync_position_from_player()
            self.save_now()
        elif state == PlaybackState.STOPPED:
            self._dirty = True

    def on_track_changed(self, _track: Track | None) -> None:
        if self._restoring:
            return
        self._last_position = 0.0
        self._dirty = True
        # The newly started player has no meaningful position yet; using the
        # old player's timestamp here would corrupt the saved position.
        self.save_now(sync_position=False)

    def save_now(self, *, sync_position: bool = True) -> None:
        if self._restoring:
            return
        current = self.queue_service.get_current_track()
        queue_tracks = self.queue_service.get_display_tracks()
        if current is None:
            position = 0.0
            duration = 0.0
            track_id = None
        else:
            if (
                sync_position
                and self.playback.state in (PlaybackState.PLAYING, PlaybackState.PAUSED)
                and not self.playback.is_transitioning
            ):
                self._sync_position_from_player()
            position = max(0.0, float(self._last_position))
            duration = max(0.0, float(current.duration or 0.0))
            if duration > 0:
                position = min(position, max(0.0, duration - 0.25))
            track_id = current.id

        payload = {
            "track_id": track_id,
            "queue_index": self.queue_service.get_current_display_position(),
            "position": round(position, 3),
            "duration": round(duration, 3),
            "shuffle": bool(self.playback.shuffle),
            "repeat": self.playback.repeat.value,
            "queue_track_ids": [track.id for track in queue_tracks],
            "saved_at": utc_now_iso(),
        }
        try:
            self.db.set_setting(
                _PLAYBACK_STATE_KEY, json.dumps(payload, ensure_ascii=False)
            )
            self._dirty = False
        except Exception:
            logger.exception("Could not save playback state")

    def _autosave_tick(self) -> bool:
        if self._dirty and self.playback.state == PlaybackState.PLAYING:
            self.save_now()
        return GLib.SOURCE_CONTINUE

    def _sync_position_from_player(self) -> None:
        try:
            position, _duration = self.playback.get_position_duration()
        except Exception:
            return
        if position > 0.0 or self._last_position <= 0.05:
            self._last_position = max(0.0, position)

    # ------------------------------------------------------------------
    # Restore
    # ------------------------------------------------------------------
    def _read_snapshot(self) -> dict[str, object] | None:
        raw = self.db.get_setting(_PLAYBACK_STATE_KEY)
        if not raw:
            return None
        try:
            data = json.loads(raw)
        except (TypeError, ValueError):
            logger.warning("Ignoring invalid saved playback state")
            return None
        return data if isinstance(data, dict) else None

    @staticmethod
    def _parse_repeat(value: object, fallback: RepeatMode) -> RepeatMode:
        try:
            return RepeatMode(str(value))
        except ValueError:
            return fallback

    @staticmethod
    def _find_valid_index(tracks: list[Track], start: int) -> int | None:
        count = len(tracks)
        if count == 0:
            return None
        start = max(0, min(start, count - 1))
        for offset in range(count):
            index = (start + offset) % count
            if Path(tracks[index].path).is_file():
                return index
        return None

    @staticmethod
    def _clamp_position(track: Track, position: float) -> float:
        position = max(0.0, float(position or 0.0))
        if track.duration and track.duration > 0:
            position = min(position, max(0.0, track.duration - 0.25))
        return position

    @staticmethod
    def _next_valid_in_queue(
        ordered_ids: list[int],
        after_id: int,
        fresh: list[Track],
    ) -> int | None:
        """Return the fresh index of the first valid track after *after_id*.

        *ordered_ids* is the queue order saved with the snapshot, so tracks
        removed by a rescan do not shift the fallback onto the wrong item.
        """
        if not ordered_ids or after_id not in ordered_ids:
            return None
        fresh_indices = {track.id: index for index, track in enumerate(fresh)}
        start = ordered_ids.index(after_id) + 1
        for track_id in ordered_ids[start:] + ordered_ids[: start - 1]:
            index = fresh_indices.get(track_id)
            if index is not None and Path(fresh[index].path).is_file():
                return index
        return None

    def restore(self) -> RestoreResult:
        snapshot = self._read_snapshot()
        self._restoring = True
        try:
            self.queue_service.load()
            shuffle = (
                bool(snapshot.get("shuffle", False))
                if snapshot is not None
                else self.playback.shuffle
            )
            repeat = (
                self._parse_repeat(snapshot.get("repeat"), self.playback.repeat)
                if snapshot is not None
                else self.playback.repeat
            )
            saved_track_id: int | None = None
            saved_index = 0
            saved_position = 0.0
            saved_queue_ids: list[int] = []
            if snapshot is not None:
                raw_track_id = snapshot.get("track_id")
                if isinstance(raw_track_id, (int, float)):
                    saved_track_id = int(raw_track_id)
                raw_index = snapshot.get("queue_index")
                if isinstance(raw_index, (int, float)):
                    saved_index = int(raw_index)
                raw_position = snapshot.get("position")
                if isinstance(raw_position, (int, float)):
                    saved_position = float(raw_position)
                raw_queue_ids = snapshot.get("queue_track_ids")
                if isinstance(raw_queue_ids, list):
                    saved_queue_ids = [
                        int(tid)
                        for tid in raw_queue_ids
                        if isinstance(tid, (int, float))
                    ]

            saved_order: list[int] | None = None
            if shuffle and saved_queue_ids:
                id_to_index = {
                    track.id: index
                    for index, track in enumerate(self.queue_service.get_tracks())
                }
                saved_order = [
                    id_to_index[tid] for tid in saved_queue_ids if tid in id_to_index
                ]
            self.queue_service.set_shuffle(shuffle, order=saved_order)
            self.playback.set_shuffle(shuffle)
            self.playback.set_repeat(repeat)

            tracks = self.queue_service.get_display_tracks()
            if not tracks:
                self.queue_service.set_display_index(-1)
                self.playback.stop()
                self._last_position = 0.0
                return RestoreResult(None, 0.0, 0.0, -1, shuffle, repeat)

            # Without a recorded track (first run, or playback was idle when
            # the app closed) keep the saved queue visible but stay idle.
            if snapshot is None or saved_track_id is None:
                self.queue_service.set_display_index(-1)
                self.playback.stop()
                self._last_position = 0.0
                return RestoreResult(None, 0.0, 0.0, -1, shuffle, repeat)

            target_index = next(
                (
                    index
                    for index, track in enumerate(tracks)
                    if track.id == saved_track_id
                ),
                None,
            )
            if target_index is None:
                # The last track may have been marked missing by a scan before
                # restore. Walk the saved queue order to find the next valid
                # surviving track instead of landing on a shifted index.
                next_index = self._next_valid_in_queue(
                    saved_queue_ids, saved_track_id, tracks
                )
                if next_index is not None:
                    target_index = next_index
                elif 0 <= saved_index < len(tracks):
                    target_index = saved_index
                else:
                    target_index = 0

            chosen_index = self._find_valid_index(tracks, target_index)
            if chosen_index is None:
                self.queue_service.set_display_index(-1)
                self.playback.stop()
                self._last_position = 0.0
                return RestoreResult(None, 0.0, 0.0, -1, shuffle, repeat)

            chosen = tracks[chosen_index]
            self.queue_service.set_display_index(chosen_index)
            same_track = chosen.id == saved_track_id
            position = (
                self._clamp_position(chosen, saved_position)
                if same_track
                else 0.0
            )
            if not self.playback.restore_paused(chosen, position):
                self.queue_service.set_display_index(-1)
                self.playback.stop()
                self._last_position = 0.0
                return RestoreResult(None, 0.0, 0.0, -1, shuffle, repeat)

            self._last_position = position
            return RestoreResult(
                chosen, position, chosen.duration, chosen_index, shuffle, repeat
            )
        finally:
            self._restoring = False

    def revalidate_after_scan(self) -> RestoreResult | None:
        """Validate the current track against the freshly rescanned library.

        If the current file disappeared, move to the next valid queue track and
        restore it paused; if none exist, reset safely to idle. Returns a result
        only when the displayed track or queue index changed.
        """
        if self._restoring:
            return None

        state = self.playback.state
        current = self.queue_service.get_current_track()
        current_id = current.id if current is not None else None
        previous_index = self.queue_service.get_current_display_position()
        previous_tracks = self.queue_service.get_display_tracks()
        was_active = state in (PlaybackState.PLAYING, PlaybackState.PAUSED)

        self._restoring = True
        try:
            self.queue_service.load()
            shuffle = self.playback.shuffle
            self.queue_service.set_shuffle(shuffle)
            fresh = self.queue_service.get_display_tracks()
            repeat = self.playback.repeat
            position = self._last_position

            if current_id is not None:
                current_index = next(
                    (
                        index
                        for index, track in enumerate(fresh)
                        if track.id == current_id
                    ),
                    None,
                )
                if (
                    current_index is not None
                    and Path(fresh[current_index].path).is_file()
                ):
                    self.queue_service.set_display_index(current_index)
                    if was_active or state == PlaybackState.STOPPED:
                        return None
                    return RestoreResult(
                        fresh[current_index],
                        position,
                        fresh[current_index].duration,
                        current_index,
                        shuffle,
                        repeat,
                    )

            if current_id is None:
                if not was_active:
                    return None
                if not fresh:
                    self.queue_service.set_display_index(-1)
                    self.playback.stop()
                    self._last_position = 0.0
                    return RestoreResult(None, 0.0, 0.0, -1, shuffle, repeat)

            if state == PlaybackState.STOPPED:
                # Playback was stopped explicitly: a missing current track
                # becomes a safe idle state instead of starting a new track.
                self.queue_service.set_display_index(-1)
                self._last_position = 0.0
                return RestoreResult(None, 0.0, 0.0, -1, shuffle, repeat)

            if not fresh:
                self.queue_service.set_display_index(-1)
                self.playback.stop()
                self._last_position = 0.0
                return RestoreResult(None, 0.0, 0.0, -1, shuffle, repeat)

            chosen_index: int | None = None
            if current_id is not None:
                old_ids = [track.id for track in previous_tracks]
                if current_id in old_ids:
                    after = old_ids.index(current_id) + 1
                    ordered = old_ids[after:] + old_ids[:after]
                    fresh_indices = {
                        track.id: index for index, track in enumerate(fresh)
                    }
                    for track_id in ordered:
                        index = fresh_indices.get(track_id)
                        if (
                            index is not None
                            and Path(fresh[index].path).is_file()
                        ):
                            chosen_index = index
                            break
            if chosen_index is None:
                start = (
                    previous_index
                    if 0 <= previous_index < len(fresh)
                    else 0
                )
                chosen_index = self._find_valid_index(fresh, start)
            if chosen_index is None:
                self.queue_service.set_display_index(-1)
                self.playback.stop()
                self._last_position = 0.0
                return RestoreResult(None, 0.0, 0.0, -1, shuffle, repeat)

            chosen = fresh[chosen_index]
            self.queue_service.set_display_index(chosen_index)
            same_track = chosen.id == current_id
            restore_position = self._clamp_position(chosen, position) if same_track else 0.0
            if not self.playback.restore_paused(chosen, restore_position):
                self.queue_service.set_display_index(-1)
                self.playback.stop()
                self._last_position = 0.0
                return RestoreResult(None, 0.0, 0.0, -1, shuffle, repeat)
            self._last_position = restore_position
            return RestoreResult(
                chosen,
                restore_position,
                chosen.duration,
                chosen_index,
                shuffle,
                repeat,
            )
        finally:
            self._restoring = False
