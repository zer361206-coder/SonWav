from __future__ import annotations

import base64
import binascii
import bisect
import logging
import re
from dataclasses import dataclass
from pathlib import Path

import mutagen

from sonwav.models import Track

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class LyricWord:
    time: float
    text: str


@dataclass(slots=True)
class LyricLine:
    time: float | None
    text: str
    words: list[LyricWord] | None = None
    romaji: str | None = None
    translation: str | None = None


@dataclass(slots=True)
class Lyrics:
    lines: list[LyricLine]
    synced: bool
    source: str

    @property
    def is_empty(self) -> bool:
        return not self.lines


# Standard LRC uses [mm:ss.xx] line stamps. Enhanced LRC adds <mm:ss.xx> word
# stamps, and may prefix a line with a voice marker such as "v1:".
_LRC_TIMESTAMP = re.compile(r"\[(\d{1,3}):(\d{1,2})(?:[.:](\d{1,3}))?\]")
_LRC_WORD_TIMESTAMP = re.compile(r"<(\d{1,3}):(\d{1,2})(?:[.:](\d{1,3}))?>")
_LRC_METADATA = re.compile(
    r"^\[(ar|al|ti|au|by|offset|re|ve|length|tool|x-[a-z0-9-]+):.*\]$",
    re.IGNORECASE,
)
_LRC_VOICE = re.compile(r"^v\d+:\s*", re.IGNORECASE)
# Some sources (e.g. SpotiFLAC exports) attach a Base64-encoded romaji or
# translation as a comment tag, keyed by the line's start time in milliseconds.
_LRC_AUX = re.compile(r"^\[x-(romaji|translation):([^\]:]+):(.*)\]$", re.IGNORECASE)
_LRC_CLOCK = re.compile(r"^(\d{1,3}):(\d{1,2})(?:[.:](\d{1,3}))?$")
_LYRIC_KEYS = (
    "lyrics",
    "LYRICS",
    "unsyncedlyrics",
    "UNSYNCEDLYRICS",
    "unsynced lyrics",
    "\xa9lyr",
    "\u00a9lyr",
)


def _stamp_seconds(stamp: re.Match[str]) -> float:
    minutes = int(stamp.group(1))
    seconds = int(stamp.group(2))
    fraction = stamp.group(3) or ""
    millis = int(fraction.ljust(3, "0")[:3]) if fraction else 0
    return minutes * 60 + seconds + millis / 1000.0


def _aux_time(value: str) -> float | None:
    """Parse a comment tag's timestamp (milliseconds or mm:ss.xxx)."""
    value = value.strip()
    if value.isdigit():
        return int(value) / 1000.0
    clock = _LRC_CLOCK.match(value)
    return _stamp_seconds(clock) if clock else None


def _decode_aux(value: str) -> str:
    """Decode Base64 comment payloads, leaving plain text untouched."""
    value = value.strip()
    try:
        raw = base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError):
        return value
    for encoding in ("utf-8", "latin-1"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return value


def _attach_aux(lines: list[LyricLine], aux: dict[float, dict[str, str]]) -> None:
    """Match comment tags to the closest timed lyric line."""
    timed = [index for index, line in enumerate(lines) if line.time is not None]
    if not timed or not aux:
        return
    times = [lines[index].time for index in timed]
    for stamp, values in aux.items():
        position = bisect.bisect_left(times, stamp)
        nearest: tuple[float, int] | None = None
        for candidate in (position - 1, position):
            if 0 <= candidate < len(times):
                distance = abs(times[candidate] - stamp)
                if nearest is None or distance < nearest[0]:
                    nearest = (distance, candidate)
        if nearest is None or nearest[0] > 0.25:
            continue
        line = lines[timed[nearest[1]]]
        if "romaji" in values:
            line.romaji = values["romaji"]
        if "translation" in values:
            line.translation = values["translation"]


def _split_words(text: str) -> list[LyricWord]:
    """Split an enhanced-LRC line body into timed word segments."""
    stamps = list(_LRC_WORD_TIMESTAMP.finditer(text))
    if not stamps:
        return []

    words: list[LyricWord] = []
    for index, stamp in enumerate(stamps):
        end = stamps[index + 1].start() if index + 1 < len(stamps) else len(text)
        segment = text[stamp.end() : end]
        # Some writers repeat a stamp as an end marker, leaving empty segments.
        if not segment.strip():
            continue
        words.append(LyricWord(_stamp_seconds(stamp), segment))

    if not words:
        return []
    # Keep the concatenated text identical to the displayed line while trimming
    # only the outer edges.
    words[0].text = words[0].text.lstrip()
    words[-1].text = words[-1].text.rstrip()
    return [word for word in words if word.text]


def _parse_lrc(text: str) -> tuple[list[LyricLine], bool]:
    timed: list[LyricLine] = []
    plain: list[LyricLine] = []
    aux: dict[float, dict[str, str]] = {}
    saw_timestamp = False

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue

        comment = _LRC_AUX.match(line)
        if comment:
            stamp = _aux_time(comment.group(2))
            if stamp is not None:
                aux.setdefault(stamp, {})[comment.group(1).lower()] = _decode_aux(comment.group(3))
            continue
        if _LRC_METADATA.match(line):
            continue

        line = _LRC_VOICE.sub("", line)
        line_stamps = list(_LRC_TIMESTAMP.finditer(line))
        word_stamps = list(_LRC_WORD_TIMESTAMP.finditer(line))
        if not line_stamps and not word_stamps:
            plain.append(LyricLine(None, line))
            continue

        saw_timestamp = True
        body = _LRC_VOICE.sub("", _LRC_TIMESTAMP.sub("", line))
        words = _split_words(body)
        content = (
            "".join(word.text for word in words)
            if words
            else _LRC_WORD_TIMESTAMP.sub("", body).strip()
        )
        if not content.strip():
            continue

        line_times = [_stamp_seconds(stamp) for stamp in line_stamps]
        if not line_times:
            line_times = [words[0].time] if words else []
        for line_time in line_times:
            timed.append(LyricLine(line_time, content, words or None))

    if saw_timestamp and timed:
        timed.sort(key=lambda item: item.time or 0.0)
        _attach_aux(timed, aux)
        return timed, True
    return plain, False


def _embedded_lyrics(track: Track) -> str:
    try:
        audio = mutagen.File(track.path, easy=False)
    except Exception as exc:  # unreadable or unsupported container
        logger.debug("Lyrics read skipped for %s: %s", track.path, exc)
        return ""
    if audio is None:
        return ""

    tags = getattr(audio, "tags", None)
    if tags is None:
        return ""

    # ID3 stores lyrics in USLT frames rather than a plain tag key.
    getall = getattr(tags, "getall", None)
    if callable(getall):
        try:
            frames = getall("USLT")
        except Exception:
            frames = []
        if frames:
            frames = sorted(
                frames,
                key=lambda frame: 0 if getattr(frame, "lang", "") == "eng" else 1,
            )
            for frame in frames:
                text = getattr(frame, "text", "")
                if isinstance(text, (list, tuple)):
                    text = "\n".join(str(part) for part in text)
                if str(text).strip():
                    return str(text)

    for key in _LYRIC_KEYS:
        try:
            value = tags.get(key)
        except (KeyError, ValueError, TypeError):
            continue
        if value is None:
            continue
        if isinstance(value, (list, tuple)):
            if not value:
                continue
            value = value[0]
        text = getattr(value, "text", value)
        if isinstance(text, (list, tuple)):
            text = "\n".join(str(part) for part in text)
        if str(text).strip():
            return str(text)

    # Vorbis comments may use a localized or vendor-specific key such as
    # "LYRICS:eng"; accept anything that clearly names lyrics.
    try:
        for key, value in tags.items():
            if "lyric" not in str(key).lower():
                continue
            if isinstance(value, (list, tuple)):
                value = value[0] if value else ""
            text = getattr(value, "text", value)
            if str(text).strip():
                return str(text)
    except Exception:
        pass

    return ""


def _sidecar_paths(track: Track) -> tuple[Path, ...]:
    audio_path = Path(track.path)
    parent = audio_path.parent
    return (
        audio_path.with_suffix(".lrc"),
        audio_path.with_suffix(".LRC"),
        parent / "lyrics" / f"{audio_path.stem}.lrc",
    )


class LyricsService:
    """Resolve synced lyrics from a sidecar or the track's own tags.

    The cache is keyed by path and modification time so editing a ``.lrc``
    beside a playing file is picked up without an app restart.
    """

    _MAX_CACHE = 64

    def __init__(self) -> None:
        self._cache: dict[str, tuple[float, Lyrics | None]] = {}

    def get(self, track: Track | None) -> Lyrics | None:
        if track is None:
            return None

        modified = self._signature(track)
        cached = self._cache.get(track.path)
        if cached is not None and cached[0] == modified:
            return cached[1]

        lyrics = self._load(track)
        if len(self._cache) >= self._MAX_CACHE:
            self._cache.clear()
        self._cache[track.path] = (modified, lyrics)
        return lyrics

    @staticmethod
    def _signature(track: Track) -> float:
        try:
            base = Path(track.path).stat().st_mtime
        except OSError:
            base = 0.0
        for candidate in _sidecar_paths(track):
            try:
                base = max(base, candidate.stat().st_mtime)
            except OSError:
                continue
        return base

    def _load(self, track: Track) -> Lyrics | None:
        for candidate in _sidecar_paths(track):
            if not candidate.is_file():
                continue
            try:
                text = candidate.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                try:
                    text = candidate.read_text(encoding="latin-1")
                except OSError:
                    continue
            lines, synced = _parse_lrc(text)
            if lines:
                return Lyrics(lines, synced, f"file:{candidate.name}")

        text = _embedded_lyrics(track)
        if not text:
            return None
        lines, synced = _parse_lrc(text)
        if not lines:
            return None
        return Lyrics(lines, synced, "tags")
