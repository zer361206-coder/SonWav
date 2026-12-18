from __future__ import annotations

import base64
import binascii
import bisect
import hashlib
import json
import logging
import re
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path
from typing import Callable

import mutagen

from sonwav import __version__
from sonwav.models import Track
from sonwav.paths import get_cache_dir
from sonwav.services.transliteration import transliterate_lines

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class LyricWord:
    time: float
    text: str


@dataclass(slots=True)
class LyricLine:
    time: float | None
    text: str
    romaji: str | None = None
    translation: str | None = None
    transliteration: str | None = None


@dataclass(slots=True)
class Lyrics:
    lines: list[LyricLine]
    synced: bool

    @property
    def is_empty(self) -> bool:
        return not self.lines


@dataclass(frozen=True, slots=True)
class LyricsProvider:
    key: str
    label: str


# Search order follows the feature request: the Apple-backed sources are fast
# and word-synced, while LRCLIB is the broad community fallback.
ONLINE_PROVIDERS: tuple[LyricsProvider, ...] = (
    LyricsProvider("lrcred", "lrc.red"),
    LyricsProvider("zarz", "Zarz-LRC"),
    LyricsProvider("lyricsplus", "LyricsPlus"),
    LyricsProvider("betterlyrics", "BetterLyrics"),
    LyricsProvider("lrclib", "LRCLIB"),
)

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
_LRC_AUX = re.compile(
    r"^\[x-(romaji|translation):((?:\d+:)?\d+(?:\.\d+)?):(.*)\]$",
    re.IGNORECASE,
)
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

_USER_AGENT = f"SonWav/{__version__} (https://github.com/zer361206-coder/SonWav)"
_MAX_RESPONSE_BYTES = 2 * 1024 * 1024
_PROVIDER_TIMEOUT = 8.0
_SEARCH_BUDGET = 20.0
_ONLINE_CACHE_TTL = 30 * 60.0
_ONLINE_CACHE_MAX = 128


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
            timed.append(LyricLine(line_time, content))

    if saw_timestamp and timed:
        timed.sort(key=lambda item: item.time or 0.0)
        _attach_aux(timed, aux)
        return timed, True
    return plain, False


def _text_to_lyrics(text: str) -> Lyrics | None:
    if not text or not text.strip():
        return None
    lowered = text.lstrip().lower()
    if lowered.startswith(("<!doctype html", "<html")):
        return None
    lines, synced = _parse_lrc(text)
    if not lines:
        return None
    return Lyrics(lines, synced)


def _clock_seconds(value: str) -> float | None:
    """Parse TTML clock values such as ``27.395`` or ``00:00:27.395``."""
    value = value.strip().rstrip("s")
    if not value:
        return None
    try:
        parts = value.split(":")
        if len(parts) == 1:
            return float(parts[0])
        seconds = 0.0
        for part in parts:
            seconds = seconds * 60.0 + float(part)
        return seconds
    except ValueError:
        return None


def _parse_ttml(text: str) -> Lyrics | None:
    """Extract line-level timings from Apple-style TTML lyrics."""
    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        logger.debug("Invalid TTML lyrics: %s", exc)
        return None

    lines: list[LyricLine] = []
    for element in root.iter():
        tag = element.tag.rsplit("}", 1)[-1]
        if tag != "p":
            continue
        stamp = element.attrib.get("begin")
        if not stamp:
            for child in element.iter():
                if child.attrib.get("begin"):
                    stamp = child.attrib["begin"]
                    break
        when = _clock_seconds(stamp) if stamp else None
        if when is None:
            continue
        content = " ".join("".join(element.itertext()).split())
        if content:
            lines.append(LyricLine(when, content))

    if not lines:
        return None
    lines.sort(key=lambda line: line.time or 0.0)
    return Lyrics(lines, True)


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


# ----------------------------------------------------------------------
# Online providers
# ----------------------------------------------------------------------
def _http_get(url: str, timeout: float) -> tuple[bytes, str]:
    host = urllib.parse.urlparse(url).netloc
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": _USER_AGENT,
            "Accept": "application/json, text/html;q=0.9, */*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9,ja;q=0.8,ko;q=0.7,zh;q=0.6",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read(_MAX_RESPONSE_BYTES + 1)
            if len(body) > _MAX_RESPONSE_BYTES:
                raise ValueError(f"Lyrics response from {host} is too large")
            charset = response.headers.get_content_charset() or "utf-8"
        return body, charset
    except urllib.error.HTTPError as exc:
        logger.info("Lyrics provider %s returned HTTP %s", host, exc.code)
        raise
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        logger.info("Lyrics request to %s failed: %s", host, exc)
        raise


def _fetch_json(url: str, timeout: float) -> object:
    body, _charset = _http_get(url, timeout)
    return json.loads(body.decode("utf-8", "replace"))


def _fetch_text(url: str, timeout: float) -> str:
    body, charset = _http_get(url, timeout)
    for encoding in (charset, "utf-8", "latin-1"):
        try:
            return body.decode(encoding)
        except (LookupError, UnicodeDecodeError):
            continue
    return body.decode("utf-8", "replace")


def _normalise(text: str) -> str:
    text = unicodedata.normalize("NFKC", text or "").lower()
    text = re.sub(r"[\(\[\{].*?[\)\]\}]", " ", text)
    text = re.sub(r"\b(feat|ft|featuring|remaster(?:ed)?|version|edit)\b.*$", " ", text)
    text = re.sub(r"[^\w\s]", " ", text, flags=re.UNICODE)
    return " ".join(text.split())


def _similarity(left: str, right: str) -> float:
    left, right = _normalise(left), _normalise(right)
    if not left or not right:
        return 0.0
    if left == right:
        return 1.0
    if left in right or right in left:
        return max(0.92, SequenceMatcher(None, left, right).ratio())
    return SequenceMatcher(None, left, right).ratio()


def _score(
    track: Track,
    title: object,
    artist: object,
    duration: object,
) -> tuple[float, float]:
    title_score = _similarity(track.title, str(title or ""))
    artist_score = max(
        _similarity(track.artist_name, str(artist or "")),
        _similarity(track.album_artist or "", str(artist or "")),
    )
    if not track.artist_name:
        artist_score = 0.6
    duration_score = 1.0
    try:
        candidate_duration = float(duration)  # type: ignore[arg-type]
        if candidate_duration > 0 and track.duration > 0:
            duration_score = max(0.0, 1.0 - abs(candidate_duration - track.duration) / 15.0)
    except (TypeError, ValueError):
        duration_score = 0.6
    total = title_score * 0.60 + artist_score * 0.30 + duration_score * 0.10
    return total, title_score


def _pick_candidate(
    track: Track,
    candidates: list[tuple[object, object, object, object]],
) -> object | None:
    """Return the payload whose title/artist/duration best matches *track*."""
    best: tuple[float, object] | None = None
    for title, artist, duration, payload in candidates:
        score, title_score = _score(track, title, artist, duration)
        if title_score < 0.45:
            continue
        if best is None or score > best[0]:
            best = (score, payload)
    if best is None or best[0] < 0.52:
        return None
    return best[1]


def _fetch_lrclib(track: Track, timeout: float) -> Lyrics | None:
    query = urllib.parse.urlencode(
        {"track_name": track.title, "artist_name": track.artist_name}
    )
    payload = _fetch_json(f"https://lrclib.net/api/search?{query}", timeout)
    if not isinstance(payload, list):
        return None
    candidates = [
        (item.get("trackName"), item.get("artistName"), item.get("duration"), item)
        for item in payload
        if isinstance(item, dict)
    ]
    hit = _pick_candidate(track, candidates)
    if not isinstance(hit, dict):
        return None
    return _text_to_lyrics(str(hit.get("syncedLyrics") or hit.get("plainLyrics") or ""))


def _fetch_lrcred(track: Track, timeout: float) -> Lyrics | None:
    query = urllib.parse.urlencode({"q": f"{track.title} {track.artist_name}".strip()})
    payload = _fetch_json(f"https://lrc.red/search.json?{query}", timeout)
    hits = payload.get("hits") if isinstance(payload, dict) else None
    if not isinstance(hits, list):
        return None
    candidates = [
        (hit.get("title"), hit.get("artist"), hit.get("duration"), hit)
        for hit in hits
        if isinstance(hit, dict) and hit.get("isrc")
    ]
    best = _pick_candidate(track, candidates)
    if not isinstance(best, dict):
        return None
    isrc = urllib.parse.quote(str(best["isrc"]), safe="")
    try:
        text = _fetch_text(f"https://lrc.red/s/{isrc}.lrc", timeout)
    except urllib.error.HTTPError as exc:
        if exc.code not in {403, 404}:
            logger.debug("lrc.red .lrc unavailable for %s (HTTP %s)", isrc, exc.code)
        text = ""
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        logger.info("lrc.red .lrc fetch failed: %s", exc)
        text = ""
    if text.strip():
        lyrics = _text_to_lyrics(text)
        if lyrics is not None:
            return lyrics
    try:
        ttml = _fetch_text(f"https://lrc.red/s/{isrc}.ttml", timeout)
    except urllib.error.HTTPError as exc:
        logger.debug("lrc.red .ttml unavailable for %s (HTTP %s)", isrc, exc.code)
        return None
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        logger.info("lrc.red .ttml fetch failed: %s", exc)
        return None
    return _parse_ttml(ttml)


def _is_cjk(character: str) -> bool:
    code = ord(character)
    return (
        0x3040 <= code <= 0x30FF  # kana
        or 0x3400 <= code <= 0x9FFF  # CJK ideographs
        or 0xF900 <= code <= 0xFAFF
        or 0xFF66 <= code <= 0xFF9F  # half-width kana
    )


def _join_word_parts(parts: list[object]) -> str:
    """Join word-timed parts without spaces inside CJK runs.

    Zarz-LRC returns Apple's word spans as separate strings without whitespace.
    Latin words need a space at the boundary; Japanese spans must stay glued.
    """
    result = ""
    for part in parts:
        piece = str(part)
        if not piece:
            continue
        if (
            result
            and not result[-1].isspace()
            and not piece[0].isspace()
            and piece[0] not in ",.!?;:%)]}"
            and not (_is_cjk(result[-1]) and _is_cjk(piece[0]))
        ):
            result += " "
        result += piece
    return " ".join(result.split())


def _fetch_zarz(track: Track, timeout: float) -> Lyrics | None:
    term = urllib.parse.quote(f"{track.title} {track.artist_name}".strip())
    payload = _fetch_json(
        f"https://itunes.apple.com/search?term={term}&entity=song&limit=15",
        timeout,
    )
    results = payload.get("results") if isinstance(payload, dict) else None
    if not isinstance(results, list):
        return None
    candidates = [
        (
            item.get("trackName"),
            item.get("artistName"),
            (item.get("trackTimeMillis") or 0) / 1000.0,
            item.get("trackId"),
        )
        for item in results
        if isinstance(item, dict) and item.get("trackId")
    ]
    track_id = _pick_candidate(track, candidates)
    if track_id is None:
        return None
    raw = _fetch_json(
        f"https://api.zarz.moe/apple-music/lyrics?id={int(track_id)}&v=1",
        timeout,
    )
    content = raw.get("content") if isinstance(raw, dict) else None
    if not isinstance(content, list):
        return None

    lines: list[LyricLine] = []
    for item in content:
        if not isinstance(item, dict):
            continue
        stamp = item.get("timestamp")
        parts = item.get("text")
        if isinstance(parts, str):
            text = parts
        elif isinstance(parts, list):
            text = _join_word_parts(
                [part.get("text", "") for part in parts if isinstance(part, dict)]
            )
        else:
            continue
        text = " ".join(text.split())
        if not text:
            continue
        try:
            when = float(stamp) / 1000.0
        except (TypeError, ValueError):
            when = 0.0
        lines.append(LyricLine(when, text))

    if not lines:
        return None
    lines.sort(key=lambda line: line.time or 0.0)
    return Lyrics(lines, True)


def _fetch_lyricsplus(track: Track, timeout: float) -> Lyrics | None:
    query = urllib.parse.urlencode(
        {
            "title": track.title,
            "artist": track.artist_name,
            "duration": int(track.duration),
        }
    )
    payload: object | None = None
    last_error: Exception | None = None
    for endpoint in (
        "https://lyricsplus.prjktla.my.id/v2/lyrics/get",
        "https://lyricsplus.binimum.org/v2/lyrics/get",
    ):
        try:
            payload = _fetch_json(f"{endpoint}?{query}", timeout)
            break
        except (
            urllib.error.URLError,
            TimeoutError,
            OSError,
            json.JSONDecodeError,
            ValueError,
        ) as exc:
            last_error = exc
            logger.info("LyricsPlus endpoint %s failed: %s", endpoint, exc)
    if payload is None:
        if last_error is not None:
            logger.debug("All LyricsPlus endpoints failed: %s", last_error)
        return None
    entries = payload.get("lyrics") if isinstance(payload, dict) else None
    if not isinstance(entries, list):
        return None

    lines: list[LyricLine] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        text = entry.get("text")
        if not text and isinstance(entry.get("syllabus"), list):
            text = "".join(
                str(part.get("text", ""))
                for part in entry["syllabus"]
                if isinstance(part, dict)
            )
        text = " ".join(str(text or "").split())
        if not text:
            continue
        try:
            when = float(entry.get("time")) / 1000.0
        except (TypeError, ValueError):
            when = None
        lines.append(LyricLine(when, text))

    if not lines:
        return None
    if any(line.time is not None for line in lines):
        lines.sort(key=lambda line: line.time or 0.0)
        return Lyrics(lines, True)
    return Lyrics(lines, False)


def _fetch_betterlyrics(track: Track, timeout: float) -> Lyrics | None:
    query = urllib.parse.urlencode(
        {
            "s": track.title,
            "a": track.artist_name,
            "d": int(track.duration),
        }
    )
    payload = _fetch_json(f"https://lyrics-api.boidu.dev/getLyrics?{query}", timeout)
    if not isinstance(payload, dict):
        return None
    ttml = payload.get("ttml")
    if isinstance(ttml, str) and ttml.strip():
        lyrics = _parse_ttml(ttml)
        if lyrics is not None:
            return lyrics
    lrc = payload.get("lrc") or payload.get("lyrics")
    if isinstance(lrc, str):
        return _text_to_lyrics(lrc)
    return None


_FETCHERS: dict[str, Callable[[Track, float], Lyrics | None]] = {
    "lrcred": _fetch_lrcred,
    "zarz": _fetch_zarz,
    "lyricsplus": _fetch_lyricsplus,
    "betterlyrics": _fetch_betterlyrics,
    "lrclib": _fetch_lrclib,
}


class LyricsService:
    """Resolve lyrics from local files first, then from online providers.

    Local lookups stay synchronous because they are cheap. Online searches run
    on a worker thread and deliver their result through *on_result*, which the
    caller must marshal back to the main loop (for example with
    ``GLib.idle_add``). Successful online lyrics and their CJK transliteration
    are cached on disk so replaying a track needs neither CPU nor network.
    """

    _MAX_CACHE = 64

    def __init__(self) -> None:
        self._cache: dict[str, tuple[float, Lyrics | None]] = {}
        self._online_cache: dict[str, tuple[float, Lyrics | None]] = {}
        self._online_pending: dict[str, list[Callable[[Lyrics | None], None]]] = {}
        self._online_lock = threading.Lock()

    @staticmethod
    def online_providers(config: object) -> list[str]:
        """Return enabled provider keys from an ``AppConfig`` instance."""
        if not getattr(config, "get_bool")("online_lyrics"):
            return []
        return [
            provider.key
            for provider in ONLINE_PROVIDERS
            if getattr(config, "get_bool")(f"lyrics_provider_{provider.key}")
        ]

    # ------------------------------------------------------------------
    # Local and cached lookup
    # ------------------------------------------------------------------
    def get(self, track: Track | None) -> Lyrics | None:
        if track is None:
            return None

        modified = self._signature(track)
        cached = self._cache.get(track.path)
        if cached is not None and cached[0] == modified:
            if cached[1] is not None:
                return cached[1]
        else:
            lyrics = self._load(track)
            if lyrics is not None:
                self._apply_transliteration(lyrics)
            if len(self._cache) >= self._MAX_CACHE:
                self._cache.clear()
            self._cache[track.path] = (modified, lyrics)
            if lyrics is not None:
                return lyrics

        in_memory = self._cached_online(track.path)
        if in_memory is not None:
            return in_memory
        disk = self._load_online_cache(track)
        if disk is not None:
            with self._online_lock:
                self._online_cache[track.path] = (time.monotonic(), disk)
            return disk
        return None

    def search_online(
        self,
        track: Track,
        providers: list[str],
        on_result: Callable[[Lyrics | None], None],
    ) -> None:
        """Fetch lyrics for *track* without blocking the UI thread."""
        if not providers:
            on_result(None)
            return

        key = track.path
        cached = self._cached_online(key, allow_none=True)
        if cached is not _MISSING:
            on_result(cached)
            return

        disk = self._load_online_cache(track)
        if disk is not None:
            with self._online_lock:
                self._online_cache[key] = (time.monotonic(), disk)
            on_result(disk)
            return

        with self._online_lock:
            callbacks = self._online_pending.setdefault(key, [])
            callbacks.append(on_result)
            first = len(callbacks) == 1
        if not first:
            return

        thread = threading.Thread(
            target=self._search_worker,
            args=(track, tuple(providers), key),
            name="sonwav-lyrics",
            daemon=True,
        )
        thread.start()

    def _search_worker(self, track: Track, providers: tuple[str, ...], key: str) -> None:
        deadline = time.monotonic() + _SEARCH_BUDGET
        result: Lyrics | None = None

        for provider in providers:
            remaining = deadline - time.monotonic()
            if remaining <= 0.5:
                logger.info("Lyrics search budget exhausted for %r", track.title)
                break
            fetcher = _FETCHERS.get(provider)
            if fetcher is None:
                continue
            try:
                result = fetcher(track, min(_PROVIDER_TIMEOUT, remaining))
            except Exception as exc:
                logger.info(
                    "Lyrics provider %s failed for %r: %s: %s",
                    provider,
                    track.title,
                    type(exc).__name__,
                    exc,
                )
                result = None
            if result is not None and not result.is_empty:
                break
            result = None

        if result is not None:
            self._apply_transliteration(result)
            self._save_online_cache(track, result)

        with self._online_lock:
            self._online_cache[key] = (time.monotonic(), result)
            if len(self._online_cache) > _ONLINE_CACHE_MAX:
                oldest = sorted(
                    self._online_cache.items(), key=lambda item: item[1][0]
                )
                for old_key, _value in oldest[
                    : len(self._online_cache) - _ONLINE_CACHE_MAX
                ]:
                    self._online_cache.pop(old_key, None)
            callbacks = self._online_pending.pop(key, [])

        for callback in callbacks:
            try:
                callback(result)
            except Exception:
                logger.exception("Online lyrics callback failed")

    def _cached_online(
        self,
        key: str,
        *,
        allow_none: bool = False,
    ) -> Lyrics | None:
        with self._online_lock:
            cached = self._online_cache.get(key)
            if cached is None:
                return _MISSING if allow_none else None
            timestamp, lyrics = cached
            if time.monotonic() - timestamp > _ONLINE_CACHE_TTL:
                self._online_cache.pop(key, None)
                return _MISSING if allow_none else None
            if lyrics is None and not allow_none:
                return None
            return lyrics

    # ------------------------------------------------------------------
    # Disk cache: fetched lyrics + transliteration
    # ------------------------------------------------------------------
    @staticmethod
    def _cache_dir() -> Path | None:
        try:
            directory = get_cache_dir() / "lyrics"
            directory.mkdir(parents=True, exist_ok=True)
            return directory
        except OSError as exc:
            logger.debug("Lyrics cache directory unavailable: %s", exc)
            return None

    @staticmethod
    def _track_cache_path(track: Track) -> Path | None:
        directory = LyricsService._cache_dir()
        if directory is None:
            return None
        key_source = "|".join(
            (
                str(Path(track.path).resolve()),
                track.title or "",
                track.artist_name or "",
            )
        )
        digest = hashlib.sha1(key_source.encode("utf-8", "replace")).hexdigest()[:24]
        return directory / f"lyrics_{digest}.json"

    @staticmethod
    def _serialize_lines(lines: list[LyricLine]) -> list[dict[str, object]]:
        return [
            {
                "time": line.time,
                "text": line.text,
                "romaji": line.romaji,
                "translation": line.translation,
                "transliteration": line.transliteration,
            }
            for line in lines
        ]

    @staticmethod
    def _deserialize_lines(raw: object) -> list[LyricLine] | None:
        if not isinstance(raw, list):
            return None
        lines: list[LyricLine] = []
        for item in raw:
            if not isinstance(item, dict):
                continue
            text = item.get("text")
            if not isinstance(text, str) or not text.strip():
                continue
            raw_time = item.get("time")
            line_time: float | None
            if isinstance(raw_time, (int, float)):
                line_time = float(raw_time)
            else:
                line_time = None
            optional: dict[str, str | None] = {}
            for key in ("romaji", "translation", "transliteration"):
                value = item.get(key)
                optional[key] = str(value) if isinstance(value, str) and value.strip() else None
            lines.append(
                LyricLine(
                    line_time,
                    text,
                    romaji=optional["romaji"],
                    translation=optional["translation"],
                    transliteration=optional["transliteration"],
                )
            )
        return lines or None

    def _load_online_cache(self, track: Track) -> Lyrics | None:
        path = self._track_cache_path(track)
        if path is None or not path.is_file():
            return None
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            logger.debug("Ignoring unreadable lyrics cache %s: %s", path.name, exc)
            return None
        if not isinstance(payload, dict):
            return None
        signature = payload.get("signature")
        current_signature = self._signature(track)
        if not isinstance(signature, (int, float)) or abs(signature - current_signature) > 1e-6:
            return None
        lines = self._deserialize_lines(payload.get("lines"))
        if lines is None:
            return None
        return Lyrics(lines, bool(payload.get("synced", False)))

    def _save_online_cache(self, track: Track, lyrics: Lyrics) -> None:
        path = self._track_cache_path(track)
        if path is None or lyrics.is_empty:
            return
        payload = {
            "version": 1,
            "signature": self._signature(track),
            "synced": lyrics.synced,
            "lines": self._serialize_lines(lyrics.lines),
        }
        tmp_path = path.with_name(f"{path.name}.{threading.get_ident()}.tmp")
        try:
            tmp_path.write_text(
                json.dumps(payload, ensure_ascii=False), encoding="utf-8"
            )
            tmp_path.replace(path)
        except OSError as exc:
            logger.debug("Could not write lyrics cache %s: %s", path.name, exc)
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass

    def _apply_transliteration(self, lyrics: Lyrics) -> None:
        """Attach cached or freshly computed romaji/pinyin/romaja per line."""
        if lyrics.is_empty:
            return
        texts = [line.text for line in lyrics.lines]
        digest = hashlib.sha1("\n".join(texts).encode("utf-8")).hexdigest()[:24]
        directory = self._cache_dir()
        cache_path = directory / f"translit_{digest}.json" if directory else None
        values: list[str | None] | None = None

        if cache_path is not None and cache_path.is_file():
            try:
                raw_cached = json.loads(cache_path.read_text(encoding="utf-8"))
                if (
                    isinstance(raw_cached, list)
                    and len(raw_cached) == len(texts)
                    and all(item is None or isinstance(item, str) for item in raw_cached)
                ):
                    values = [
                        item if isinstance(item, str) and item.strip() else None
                        for item in raw_cached
                    ]
            except (OSError, ValueError) as exc:
                logger.debug("Ignoring unreadable transliteration cache: %s", exc)

        if values is None:
            try:
                values = transliterate_lines(texts)
            except Exception as exc:
                logger.info("Transliteration skipped after error: %s", exc)
                values = [None] * len(texts)
            if cache_path is not None and any(values):
                tmp_path = cache_path.with_name(
                    f"{cache_path.name}.{threading.get_ident()}.tmp"
                )
                try:
                    tmp_path.write_text(
                        json.dumps(values, ensure_ascii=False), encoding="utf-8"
                    )
                    tmp_path.replace(cache_path)
                except OSError as exc:
                    logger.debug("Could not write transliteration cache: %s", exc)
                    try:
                        tmp_path.unlink(missing_ok=True)
                    except OSError:
                        pass

        for line, value in zip(lyrics.lines, values):
            line.transliteration = value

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
                return Lyrics(lines, synced)

        text = _embedded_lyrics(track)
        if not text:
            return None
        lines, synced = _parse_lrc(text)
        if not lines:
            return None
        return Lyrics(lines, synced)


class _Missing:
    pass


_MISSING = _Missing()
