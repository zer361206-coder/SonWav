from __future__ import annotations

from dataclasses import dataclass


@dataclass(slots=True)
class Track:
    id: int
    path: str
    file_name: str
    title: str
    artist_id: int | None
    artist_name: str
    album_id: int | None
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
    modified_at: float
    cover_path: str | None
    created_at: str
    updated_at: str
    missing: bool = False
    whitelisted_folder_id: int | None = None
    excluded_reason: str | None = None
