from __future__ import annotations

from dataclasses import dataclass


@dataclass(slots=True)
class Album:
    id: int
    title: str
    artist_name: str
    year: str
    cover_path: str | None
    track_count: int = 0
    duration: float = 0.0
    date_added: str = ""
