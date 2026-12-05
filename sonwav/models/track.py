from __future__ import annotations

from dataclasses import dataclass


@dataclass(slots=True)
class Track:
    id: int
    path: str
    title: str
    artist_name: str
    album_title: str
    album_artist: str
    genre: str
    year: str
    track_number: int | None
    duration: float
    format: str
    bitrate: int
    sample_rate: int
    bit_depth: int
    codec: str
    file_size: int
    cover_path: str | None
