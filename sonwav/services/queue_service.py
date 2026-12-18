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
    def __init__(self, db: Database) -> None:
        self.db = db
        self._tracks: list[Track] = []
        self._current_index: int = -1

    def load(self) -> None:
        self._tracks = self.db.get_queue_tracks()
        if not self._tracks:
            self._current_index = -1
        elif self._current_index < 0 or self._current_index >= len(self._tracks):
            self._current_index = 0

    def get_tracks(self) -> list[Track]:
        return list(self._tracks)

    def get_current_index(self) -> int:
        return self._current_index

    def get_current_track(self) -> Track | None:
        if 0 <= self._current_index < len(self._tracks):
            return self._tracks[self._current_index]
        return None

    def set_current_index(self, index: int) -> Track | None:
        if index == -1:
            self._current_index = -1
            return None
        if 0 <= index < len(self._tracks):
            self._current_index = index
            return self._tracks[index]
        return None

    def set_queue(self, tracks: list[Track], start_index: int = 0) -> Track | None:
        self._tracks = list(tracks)
        self.db.replace_queue([t.id for t in self._tracks])
        if not self._tracks:
            self._current_index = -1
            return None
        self._current_index = max(0, min(start_index, len(self._tracks) - 1))
        return self._tracks[self._current_index]

    def enqueue(self, track: Track) -> None:
        self._tracks.append(track)
        self.db.add_to_queue(track.id)
        if self._current_index == -1:
            self._current_index = 0

    def remove_at(self, index: int) -> None:
        if not (0 <= index < len(self._tracks)):
            return
        self._tracks.pop(index)
        self.db.replace_queue([t.id for t in self._tracks])
        if not self._tracks:
            self._current_index = -1
        elif index < self._current_index:
            self._current_index -= 1
        elif self._current_index >= len(self._tracks):
            self._current_index = len(self._tracks) - 1

    def clear(self) -> None:
        self._tracks.clear()
        self._current_index = -1
        self.db.clear_queue()

    def next_index(self, shuffle: bool, repeat: RepeatMode, auto_advance: bool = False) -> int | None:
        count = len(self._tracks)
        if count == 0:
            return None
        if auto_advance and repeat == RepeatMode.ONE and 0 <= self._current_index < count:
            return self._current_index
        if shuffle:
            if count == 1:
                return 0 if repeat != RepeatMode.OFF or not auto_advance else None
            choices = [i for i in range(count) if i != self._current_index]
            return random.choice(choices)
        nxt = self._current_index + 1
        if nxt < count:
            return nxt
        if repeat in (RepeatMode.ALL, RepeatMode.ONE):
            return 0
        return None

    def previous_index(self, shuffle: bool, repeat: RepeatMode) -> int | None:
        count = len(self._tracks)
        if count == 0:
            return None
        if shuffle and count > 1:
            choices = [i for i in range(count) if i != self._current_index]
            return random.choice(choices)
        prev = self._current_index - 1
        if prev >= 0:
            return prev
        if repeat in (RepeatMode.ALL, RepeatMode.ONE):
            return count - 1
        return 0
