from __future__ import annotations

import logging
import re
import sys
import threading
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

# Optional, lazily imported dependencies. Missing packages must never break
# lyrics display: lines simply stay in their original script.
_import_checked = False
_load_lock = threading.Lock()
_convert_lock = threading.Lock()
_kakasi: Any = None
_lazy_pinyin: Any = None
_pinyin_style: Any = None
_romanizer_cls: Any = None


def _has_kana(text: str) -> bool:
    return any(
        0x3040 <= ord(ch) <= 0x30FF or 0xFF66 <= ord(ch) <= 0xFF9F
        for ch in text
    )


def _has_hangul(text: str) -> bool:
    return any(
        0xAC00 <= ord(ch) <= 0xD7A3
        or 0x1100 <= ord(ch) <= 0x11FF
        or 0x3130 <= ord(ch) <= 0x318F
        for ch in text
    )


def _has_han(text: str) -> bool:
    return any(
        0x3400 <= ord(ch) <= 0x4DBF
        or 0x4E00 <= ord(ch) <= 0x9FFF
        or 0xF900 <= ord(ch) <= 0xFAFF
        for ch in text
    )


def has_cjk(text: str) -> bool:
    return _has_kana(text) or _has_hangul(text) or _has_han(text)


def _ensure_converters() -> None:
    global _import_checked, _kakasi, _lazy_pinyin, _pinyin_style, _romanizer_cls
    if _import_checked:
        return
    with _load_lock:
        if _import_checked:
            return
        # The AppImage bundles the optional transliteration libraries inside
        # sonwav/vendor so romaji/pinyin/romaja work offline on systems where
        # they are not installed system-wide. Prefer system packages if present.
        vendor = str(Path(__file__).resolve().parent.parent / "vendor")
        if Path(vendor).is_dir() and vendor not in sys.path:
            sys.path.append(vendor)
        kakasi_converter: Any = None
        pinyin_func: Any = None
        pinyin_style: Any = None
        romanizer_cls: Any = None
        try:
            from pykakasi import kakasi

            kakasi_converter = kakasi()
        except Exception as exc:  # ImportError or converter init failure
            logger.info("Japanese romaji transliteration unavailable: %s", exc)
        try:
            from pypinyin import Style, lazy_pinyin

            pinyin_func = lazy_pinyin
            pinyin_style = Style.TONE
        except Exception as exc:
            logger.info("Chinese pinyin transliteration unavailable: %s", exc)
        try:
            from korean_romanizer.romanizer import Romanizer

            romanizer_cls = Romanizer
        except Exception as exc:
            logger.info("Korean romanization unavailable: %s", exc)
        _kakasi = kakasi_converter
        _lazy_pinyin = pinyin_func
        _pinyin_style = pinyin_style
        _romanizer_cls = romanizer_cls
        _import_checked = True


def _clean_spaces(value: str) -> str:
    value = re.sub(r"\s+", " ", value).strip()
    # Spacing between CJK/Latin words is useful, but punctuation should hug
    # the preceding word ("sayonara, sekai!" instead of "sayonara , sekai !").
    value = re.sub(r"\s+([,.!?;:，。！？、；：])", r"\1", value)
    value = re.sub(r"([(\[{])\s+", r"\1", value)
    return value


def _to_romaji(text: str) -> str | None:
    if _kakasi is None:
        return None
    try:
        converted = _kakasi.convert(text)
    except Exception as exc:
        logger.debug("Romaji conversion failed for %r: %s", text, exc)
        return None
    parts = [str(item.get("hepburn", "")) for item in converted if isinstance(item, dict)]
    result = _clean_spaces(" ".join(part for part in parts if part))
    if not result or result.casefold() == text.strip().casefold():
        return None
    return result


def _to_pinyin(text: str) -> str | None:
    if _lazy_pinyin is None:
        return None
    try:
        syllables = _lazy_pinyin(text, style=_pinyin_style)
    except Exception as exc:
        logger.debug("Pinyin conversion failed for %r: %s", text, exc)
        return None
    result = _clean_spaces(" ".join(str(item) for item in syllables))
    if not result or result.casefold() == text.strip().casefold():
        return None
    return result


def _to_romaja(text: str) -> str | None:
    if _romanizer_cls is None:
        return None
    try:
        result = str(_romanizer_cls(text).romanize())
    except Exception as exc:
        logger.debug("Romaja conversion failed for %r: %s", text, exc)
        return None
    result = _clean_spaces(result)
    if not result or result.casefold() == text.strip().casefold():
        return None
    return result


def detect_scripts(lines: list[str]) -> dict[str, bool]:
    """Return document-level script hints used to disambiguate Han lines."""
    return {
        "kana": any(_has_kana(line) for line in lines),
        "hangul": any(_has_hangul(line) for line in lines),
        "han": any(_has_han(line) for line in lines),
    }


def line_language(text: str, hints: dict[str, bool]) -> str | None:
    if _has_hangul(text):
        return "ko"
    if _has_kana(text):
        return "ja"
    if _has_han(text):
        # Japanese lyrics often mix kanji-only lines with kana lines; if any
        # kana exists in the song, treat Han lines as Japanese rather than
        # Mandarin Chinese.
        return "ja" if hints.get("kana") else "zh"
    return None


def transliterate_lines(texts: list[str]) -> list[str | None]:
    """Transliterate each line when it contains Japanese/Chinese/Korean text."""
    results: list[str | None] = [None] * len(texts)
    if not any(has_cjk(text) for text in texts):
        return results

    _ensure_converters()
    hints = detect_scripts(texts)
    with _convert_lock:
        for index, text in enumerate(texts):
            if not text or not has_cjk(text):
                continue
            language = line_language(text, hints)
            if language == "ja":
                result = _to_romaji(text)
            elif language == "zh":
                result = _to_pinyin(text)
            elif language == "ko":
                result = _to_romaja(text)
            else:
                result = None
            if result:
                results[index] = result
    return results
