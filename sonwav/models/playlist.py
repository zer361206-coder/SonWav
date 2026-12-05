from __future__ import annotations

from dataclasses import dataclass


@dataclass(slots=True)
class Playlist:
    id: int
    name: str
    track_count: int = 0
