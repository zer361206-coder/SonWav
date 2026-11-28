from __future__ import annotations

import hashlib
import io
import logging
from pathlib import Path

from sonwav.paths import get_cover_cache_dir

logger = logging.getLogger(__name__)

try:
    from PIL import Image
except ImportError:
    Image = None  # type: ignore[assignment]


def _guess_extension(mime_type: str | None) -> str:
    if not mime_type:
        return "jpg"
    lowered = mime_type.lower()
    if "png" in lowered:
        return "png"
    if "webp" in lowered:
        return "webp"
    return "jpg"


def save_cover_art(image_bytes: bytes, mime_type: str | None = None) -> str | None:
    if not image_bytes:
        return None
    cache_dir = get_cover_cache_dir()
    cache_dir.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(image_bytes).hexdigest()[:24]

    if Image is not None:
        target = cache_dir / f"{digest}.jpg"
        if target.exists():
            return str(target)
        try:
            with Image.open(io.BytesIO(image_bytes)) as img:
                rgb = img.convert("RGB")
                rgb.thumbnail((512, 512))
                rgb.save(target, format="JPEG", quality=88)
            return str(target)
        except Exception as exc:
            logger.debug("Pillow resize fallback for cover art: %s", exc)

    ext = _guess_extension(mime_type)
    target = cache_dir / f"{digest}.{ext}"
    if not target.exists():
        try:
            target.write_bytes(image_bytes)
        except OSError as exc:
            logger.warning("Could not write cover cache file %s: %s", target, exc)
            return None
    return str(target)


def cleanup_unused_covers(used_paths: set[str]) -> int:
    cache_dir = get_cover_cache_dir()
    if not cache_dir.exists():
        return 0
    removed = 0
    resolved_used = {str(Path(p).resolve()) for p in used_paths if p}
    for item in cache_dir.iterdir():
        if not item.is_file():
            continue
        if str(item.resolve()) not in resolved_used:
            try:
                item.unlink()
                removed += 1
            except OSError as exc:
                logger.warning("Failed to delete unused cover %s: %s", item, exc)
    return removed


def clear_cover_cache() -> int:
    cache_dir = get_cover_cache_dir()
    if not cache_dir.exists():
        return 0
    removed = 0
    for item in cache_dir.iterdir():
        if item.is_file():
            try:
                item.unlink()
                removed += 1
            except OSError as exc:
                logger.warning("Failed to remove cover cache %s: %s", item, exc)
    return removed
