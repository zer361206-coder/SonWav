"""Human-readable audio quality tags derived from stored track metadata.

The database keeps the raw facts (extension, codec, bitrate, sample rate and
bit depth); this module turns them into the small badges shown under the
artist in the full-screen Now Playing view. Everything is computed on demand,
so a rescan that changes a file's properties updates the badges automatically.
"""

from __future__ import annotations

from dataclasses import dataclass

from sonwav.models import Track

# Extensions that always carry lossless audio. M4A/MP4 are checked separately
# because the same container may hold either ALAC or lossy AAC.
_LOSSLESS_EXTENSIONS = {
    "flac",
    "wav",
    "wave",
    "aiff",
    "aif",
    "aifc",
    "ape",
    "wv",
    "tta",
    "dsf",
    "dff",
}
_DSD_EXTENSIONS = {"dsf", "dff"}


@dataclass(slots=True, frozen=True)
class QualityTag:
    text: str
    css_class: str
    tooltip: str = ""


def _extension(track: Track) -> str:
    return (track.format or "").strip().lower()


def _codec(track: Track) -> str:
    return (track.codec or "").strip().lower()


def format_label(track: Track) -> str:
    """Return the container/codec name shown in the first badge."""
    ext = _extension(track)
    codec = _codec(track)
    if ext in {"m4a", "mp4", "m4b"}:
        if "alac" in codec or "lossless" in codec:
            return "ALAC"
        if codec.startswith("mp4a") or "aac" in codec:
            return "AAC"
    if ext in {"ogg", "oga", "opus"}:
        if "opus" in codec:
            return "OPUS"
        if "flac" in codec:
            return "FLAC"
        if "vorbis" in codec:
            return "VORBIS"
    if ext in {"wav", "wave"}:
        return "WAV"
    if ext in {"aiff", "aif", "aifc"}:
        return "AIFF"
    return ext.upper() or "AUDIO"


def is_dsd(track: Track) -> bool:
    return _extension(track) in _DSD_EXTENSIONS


def is_lossless(track: Track) -> bool:
    ext = _extension(track)
    codec = _codec(track)
    if ext in _LOSSLESS_EXTENSIONS:
        return True
    if ext in {"m4a", "mp4", "m4b"}:
        return "alac" in codec or "lossless" in codec
    if ext in {"ogg", "oga"}:
        return "flac" in codec
    return False


def is_hires(track: Track) -> bool:
    """Hi-res means lossless audio above CD quality.

    DSD is always treated as hi-res. For PCM, either a sample rate above
    48 kHz or a bit depth above 16 bits qualifies (so 24-bit/44.1 kHz and
    24-bit/48 kHz files are included, while plain CD audio is not).
    """
    if is_dsd(track):
        return True
    if not is_lossless(track):
        return False
    return (track.sample_rate or 0) > 48000 or (track.bit_depth or 0) > 16


def format_bitrate(bitrate: int) -> str:
    if bitrate <= 0:
        return ""
    kbps = bitrate / 1000
    if kbps >= 1000:
        return f"{kbps:,.0f} kbps"
    return f"{kbps:.0f} kbps"


def format_sample_rate(sample_rate: int) -> str:
    if sample_rate <= 0:
        return ""
    if sample_rate >= 1_000_000:
        text = f"{sample_rate / 1_000_000:.4f}".rstrip("0").rstrip(".")
        return f"{text} MHz"
    text = f"{sample_rate / 1000:.1f}".rstrip("0").rstrip(".")
    return f"{text} kHz"


def quality_tags(track: Track) -> list[QualityTag]:
    """Build the ordered badge list for a track."""
    tags: list[QualityTag] = []

    label = format_label(track)
    ext = _extension(track).upper() or "AUDIO"
    codec = _codec(track)
    tooltip = ext
    if codec and codec not in {ext.lower(), label.lower()}:
        tooltip = f"{ext} · {codec}"
    tags.append(QualityTag(label, "format", tooltip))

    if track.bit_depth > 0:
        tags.append(QualityTag(f"{track.bit_depth}-bit", "depth"))

    rate = format_sample_rate(track.sample_rate)
    if rate:
        tags.append(QualityTag(rate, "rate"))

    bitrate = format_bitrate(track.bitrate)
    if bitrate:
        tags.append(QualityTag(bitrate, "bitrate"))

    if is_dsd(track):
        tags.append(QualityTag("DSD", "dsd", "Direct Stream Digital"))

    # Lossless and Hi-Res are mutually exclusive on purpose: Hi-Res already
    # implies lossless, so a hi-res track shows only the stronger badge
    # instead of stacking both.
    if is_hires(track):
        detail = " / ".join(part for part in (f"{track.bit_depth}-bit" if track.bit_depth else "", rate) if part)
        tooltip = f"Hi-Res Audio · {detail}" if detail else "Hi-Res Audio"
        tags.append(QualityTag("Hi-Res", "hires", tooltip))
    elif is_lossless(track):
        tags.append(QualityTag("Lossless", "lossless", "Lossless audio"))

    return tags
