from __future__ import annotations

from dataclasses import dataclass


@dataclass(slots=True)
class Playlist:
    id: int
    name: str
    created_at: str
    updated_at: str
    track_count: int = 0
