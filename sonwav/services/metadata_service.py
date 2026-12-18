from __future__ import annotations

import base64
import logging
from dataclasses import dataclass
from pathlib import Path

import mutagen
from mutagen.flac import Picture

from sonwav.utils.cover_art import save_cover_art

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class TrackMetadata:
    title: str
    artist: str
    album: str
    album_artist: str
    genre: str
    year: str
    track_number: int | None
    duration: float
    audio_format: str
    bitrate: int
    sample_rate: int
    bit_depth: int
    codec: str
    cover_path: str | None
    compilation: bool


def _first_str(tags: object, keys: tuple[str, ...]) -> str:
    if tags is None or not hasattr(tags, "get"):
        return ""
    for key in keys:
        try:
            val = tags.get(key)  # type: ignore[union-attr]
        except (KeyError, ValueError, TypeError):
            continue
        if val is None:
            continue
        if isinstance(val, (list, tuple)):
            if val:
                text = str(val[0]).strip()
                if text:
                    return text
        else:
            text = str(val).strip()
            if text:
                return text
    return ""


def _parse_track_number(raw: str) -> int | None:
    if not raw:
        return None
    head = raw.split("/")[0].strip()
    try:
        num = int(head)
        return num if num > 0 else None
    except ValueError:
        return None


def _truthy(value: object) -> bool:
    if isinstance(value, (list, tuple)):
        value = value[0] if value else None
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    return str(value or "").strip().lower() in {"1", "true", "yes", "y"}


def _extract_cover_bytes(audio: mutagen.FileType) -> tuple[bytes | None, str | None]:
    try:
        pictures = getattr(audio, "pictures", None)
        if pictures:
            pic = pictures[0]
            return bytes(pic.data), getattr(pic, "mime", None)

        tags = getattr(audio, "tags", None)
        if tags is None:
            return None, None

        if hasattr(tags, "getall"):
            apics = tags.getall("APIC")
            if apics:
                apic = apics[0]
                return bytes(apic.data), getattr(apic, "mime", None)

        if "covr" in tags and tags["covr"]:
            cover_item = tags["covr"][0]
            return bytes(cover_item), "image/jpeg"

        if "metadata_block_picture" in tags and tags["metadata_block_picture"]:
            raw_b64 = tags["metadata_block_picture"][0]
            pic = Picture(base64.b64decode(raw_b64))
            return bytes(pic.data), pic.mime

        if "WM/Picture" in tags and tags["WM/Picture"]:
            raw_val = bytes(tags["WM/Picture"][0].value)
            if len(raw_val) > 5:
                idx = raw_val.find(b"\xff\xd8\xff")
                if idx == -1:
                    idx = raw_val.find(b"\x89PNG")
                if idx != -1:
                    return raw_val[idx:], None
    except Exception as exc:
        logger.debug("Cover extraction skipped: %s", exc)

    return None, None


class MetadataService:
    def extract(self, file_path: Path) -> TrackMetadata | None:
        try:
            audio_easy = mutagen.File(str(file_path), easy=True)
            audio_raw = mutagen.File(str(file_path), easy=False)
        except Exception as exc:
            logger.warning("Corrupt or unreadable audio metadata (%s): %s", file_path, exc)
            return None

        if audio_raw is None and audio_easy is None:
            logger.warning("Unsupported or unrecognized audio file: %s", file_path)
            return None

        try:
            easy_tags = getattr(audio_easy, "tags", None) if audio_easy else None
            raw_tags = getattr(audio_raw, "tags", None) if audio_raw else None
            info = getattr(audio_raw, "info", None) or getattr(audio_easy, "info", None)

            title = _first_str(easy_tags, ("title",)) or _first_str(raw_tags, ("TIT2", "\xa9nam", "Title"))
            if not title:
                title = file_path.stem

            artist = _first_str(easy_tags, ("artist",)) or _first_str(raw_tags, ("TPE1", "\xa9ART", "Author"))
            if not artist:
                artist = "Unknown Artist"

            album = _first_str(easy_tags, ("album",)) or _first_str(raw_tags, ("TALB", "\xa9alb", "WM/AlbumTitle"))
            if not album:
                album = "Unknown Album"

            # Album Artist is the grouping key, so it must stay empty when the
            # file has no such tag; the scanner resolves a safe fallback.
            album_artist = _first_str(
                easy_tags, ("albumartist", "album artist")
            ) or _first_str(raw_tags, ("TPE2", "aART", "WM/AlbumArtist"))
            compilation_value = _first_str(easy_tags, ("compilation",)) or _first_str(
                raw_tags, ("TCMP", "cpil", "COMPILATION", "WM/IsCompilation")
            )
            compilation = _truthy(compilation_value)
            genre = _first_str(easy_tags, ("genre",)) or _first_str(raw_tags, ("TCON", "\xa9gen", "WM/Genre"))
            year = _first_str(easy_tags, ("date", "year")) or _first_str(raw_tags, ("TDRC", "TYER", "\xa9day", "WM/Year"))
            if len(year) > 4 and year[:4].isdigit():
                year = year[:4]

            track_raw = _first_str(easy_tags, ("tracknumber",)) or _first_str(raw_tags, ("TRCK", "trkn"))
            track_number = _parse_track_number(track_raw)

            duration = float(getattr(info, "length", 0.0) or 0.0)
            bitrate = int(getattr(info, "bitrate", 0) or 0)
            sample_rate = int(getattr(info, "sample_rate", 0) or 0)
            bit_depth = int(getattr(info, "bits_per_sample", 0) or 0)
            audio_format = file_path.suffix.lstrip(".").upper() or "AUDIO"
            # Containers such as MP4 can hold either lossy AAC or lossless
            # ALAC, so keep the codec name alongside the extension. Mutagen
            # exposes it as ``codec`` on some formats and only as a description
            # on others; falling back to the extension is enough for FLAC/WAV.
            codec = str(getattr(info, "codec", "") or "").strip().lower()
            if not codec:
                codec = str(getattr(info, "codec_description", "") or "").strip().lower()
            if not codec:
                codec = file_path.suffix.lstrip(".").lower()

            cover_path: str | None = None
            if audio_raw is not None:
                cover_bytes, mime = _extract_cover_bytes(audio_raw)
                if cover_bytes:
                    cover_path = save_cover_art(cover_bytes, mime)

            return TrackMetadata(
                title=title,
                artist=artist,
                album=album,
                album_artist=album_artist,
                genre=genre,
                year=year,
                track_number=track_number,
                duration=duration,
                audio_format=audio_format,
                bitrate=bitrate,
                sample_rate=sample_rate,
                bit_depth=bit_depth,
                codec=codec,
                cover_path=cover_path,
                compilation=compilation,
            )
        except Exception as exc:
            logger.warning("Failed to parse metadata for %s: %s", file_path, exc)
            return None
