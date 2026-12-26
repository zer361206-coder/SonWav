from __future__ import annotations

import random
from enum import Enum

from sonwav.database.db import Database
from sonwav.models import Track


class RepeatMode(str, Enum):
    OFF = "off"
    ALL = "all"
    ONE = "one"


class QueueService:
    """Playback queue with an explicit display/playback order and history.

    ``_tracks`` keeps the original queue as stored in the database, while
    ``_order`` holds indices into ``_tracks`` in the current playback order.
    With Shuffle OFF the two are identical; with Shuffle ON ``_order`` is a
    deterministic shuffled sequence pinned at the current track, so the Queue
    tab and actual advancement always agree. ``_history`` remembers the
    original indices of played tracks so Previous can step back through them.
    """

    def __init__(self, db: Database) -> None:
        self.db = db
        self._tracks: list[Track] = []
        self._order: list[int] = []
        self._position: int = -1
        self._history: list[int] = []
        self._shuffle: bool = False

    @property
    def shuffle(self) -> bool:
        return self._shuffle

    def load(self) -> None:
        self._tracks = self.db.get_queue_tracks()
        self._order = list(range(len(self._tracks)))
        self._position = 0 if self._tracks else -1
        self._history = []

    def get_tracks(self) -> list[Track]:
        return list(self._tracks)

    def get_display_tracks(self) -> list[Track]:
        return [self._tracks[index] for index in self._order]

    def get_current_index(self) -> int:
        """Original ``_tracks`` index of the current track, or -1."""
        if 0 <= self._position < len(self._order):
            return self._order[self._position]
        return -1

    def get_current_display_position(self) -> int:
        """Position of the current track in the displayed queue, or -1."""
        return self._position

    def track_index_at_display(self, display_pos: int) -> int | None:
        if 0 <= display_pos < len(self._order):
            return self._order[display_pos]
        return None

    def get_current_track(self) -> Track | None:
        index = self.get_current_index()
        if 0 <= index < len(self._tracks):
            return self._tracks[index]
        return None

    def set_current_index(self, index: int) -> Track | None:
        if index == -1:
            self._position = -1
            return None
        if not 0 <= index < len(self._tracks):
            return None
        if index in self._order:
            self._position = self._order.index(index)
        else:
            self._order.append(index)
            self._position = len(self._order) - 1
        return self._tracks[index]

    def select_index(self, index: int) -> Track | None:
        """Explicit user selection; resets Shuffle history to this point."""
        track = self.set_current_index(index)
        if track is not None:
            self._history = []
        return track

    def set_display_index(self, display_pos: int) -> Track | None:
        if display_pos == -1:
            self._position = -1
            return None
        if not 0 <= display_pos < len(self._order):
            return None
        self._position = display_pos
        return self._tracks[self._order[display_pos]]

    def set_shuffle(self, enabled: bool, order: list[int] | None = None) -> None:
        enabled = bool(enabled)
        if enabled == self._shuffle and order is None and (
            not enabled or self._order != list(range(len(self._tracks)))
        ):
            return
        current = self.get_current_index()
        self._shuffle = enabled
        self._history = []
        self._rebuild_order(current, order)

    def _rebuild_order(self, current: int, order: list[int] | None = None) -> None:
        original = list(range(len(self._tracks)))
        if self._shuffle and order is not None:
            clean = [i for i in order if 0 <= i < len(self._tracks)]
            clean += [i for i in original if i not in clean]
            self._order = clean
        elif self._shuffle and len(original) > 2:
            rest = [index for index in original if index != current]
            random.shuffle(rest)
            self._order = ([current] if current >= 0 else []) + rest
        else:
            self._order = original
        if current >= 0 and current in self._order:
            self._position = self._order.index(current)
        elif current < 0:
            self._position = -1
        else:
            self._position = 0 if self._order else -1

    def set_queue(
        self,
        tracks: list[Track],
        start_index: int = 0,
        shuffle: bool | None = None,
    ) -> Track | None:
        self._tracks = list(tracks)
        if shuffle is not None:
            self._shuffle = bool(shuffle)
        self._order = list(range(len(self._tracks)))
        self._position = (
            max(0, min(start_index, len(self._tracks) - 1))
            if self._tracks
            else -1
        )
        self._history = []
        self.db.replace_queue([track.id for track in self._tracks])
        if self._shuffle:
            self._rebuild_order(self.get_current_index())
        return self.get_current_track()

    def enqueue(self, track: Track) -> None:
        index = len(self._tracks)
        self._tracks.append(track)
        self._order.append(index)
        if self._position == -1:
            self._position = 0
        self.db.add_to_queue(track.id)

    def remove_at(self, index: int) -> None:
        """Remove a track by its original ``_tracks`` index."""
        if not 0 <= index < len(self._tracks):
            return
        old_current = self.get_current_index()
        old_position = self._position
        was_current = old_current == index
        old_to_new = {
            old: new
            for new, old in enumerate(
                i for i in range(len(self._tracks)) if i != index
            )
        }
        self._tracks.pop(index)
        self._order = [old_to_new[i] for i in self._order if i != index]
        self._history = [old_to_new[i] for i in self._history if i in old_to_new]
        if was_current:
            # Keep a sensible current track so playback state and the UI stay
            # consistent even if the playing item is removed from the queue.
            self._position = (
                min(max(old_position, 0), len(self._order) - 1)
                if self._order
                else -1
            )
        else:
            new_current = old_to_new.get(old_current, -1)
            self._position = (
                self._order.index(new_current)
                if new_current in self._order
                else -1
            )
        self.db.replace_queue([track.id for track in self._tracks])

    def remove_display_at(self, display_pos: int) -> None:
        index = self.track_index_at_display(display_pos)
        if index is not None:
            self.remove_at(index)

    def clear(self) -> None:
        self._tracks.clear()
        self._order.clear()
        self._position = -1
        self._history = []
        self.db.clear_queue()

    def next_index(
        self,
        shuffle: bool,
        repeat: RepeatMode,
        auto_advance: bool = False,
    ) -> int | None:
        count = len(self._order)
        if count == 0:
            return None
        current = self.get_current_index()
        if auto_advance and repeat == RepeatMode.ONE and current >= 0:
            return current
        if self._position + 1 < count:
            next_pos = self._position + 1
        elif repeat in (RepeatMode.ALL, RepeatMode.ONE):
            next_pos = 0
        else:
            return None
        if current >= 0:
            self._history.append(current)
        self._position = next_pos
        return self._order[next_pos]

    def previous_index(self, shuffle: bool, repeat: RepeatMode) -> int | None:
        count = len(self._order)
        if count == 0:
            return None
        if self._history:
            previous = self._history.pop()
            if previous in self._order:
                self._position = self._order.index(previous)
            return previous
        if self._position > 0:
            return self._order[self._position - 1]
        if repeat in (RepeatMode.ALL, RepeatMode.ONE):
            return self._order[-1]
        return self._order[0]
