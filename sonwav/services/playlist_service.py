from __future__ import annotations

from sonwav.database.db import Database
from sonwav.models import Playlist, Track


class PlaylistService:
    def __init__(self, db: Database) -> None:
        self.db = db

    def get_playlists(self) -> list[Playlist]:
        return self.db.get_playlists()

    def create_playlist(self, name: str) -> int:
        return self.db.create_playlist(name)

    def rename_playlist(self, playlist_id: int, new_name: str) -> None:
        self.db.rename_playlist(playlist_id, new_name)

    def delete_playlist(self, playlist_id: int) -> None:
        self.db.delete_playlist(playlist_id)

    def get_tracks(self, playlist_id: int) -> list[Track]:
        return self.db.get_playlist_tracks(playlist_id)

    def add_track(self, playlist_id: int, track_id: int) -> None:
        self.db.add_track_to_playlist(playlist_id, track_id)

    def add_tracks(self, playlist_id: int, track_ids: list[int]) -> tuple[int, int]:
        return self.db.add_tracks_to_playlist(playlist_id, track_ids)

    def remove_track_at(self, playlist_id: int, position: int) -> None:
        self.db.remove_track_from_playlist(playlist_id, position)
