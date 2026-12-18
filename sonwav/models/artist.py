from __future__ import annotations

from dataclasses import dataclass


@dataclass(slots=True)
class Artist:
    id: int
    name: str
    track_count: int = 0
    album_count: int = 0
    duration: float = 0.0
    date_added: str = ""
