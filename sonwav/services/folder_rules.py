from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

SUPPORTED_EXTENSIONS: frozenset[str] = frozenset(
    {".mp3", ".flac", ".opus", ".ogg", ".m4a", ".aac", ".wav", ".wma"}
)


@dataclass(slots=True)
class FolderValidationResult:
    valid: bool
    normalized_path: Path | None
    error: str | None = None
    warnings: list[str] = field(default_factory=list)
    requires_root_confirmation: bool = False


def normalize_folder_path(raw_path: str | Path) -> Path:
    return Path(raw_path).expanduser().resolve()


def is_subpath(child: Path, parent: Path) -> bool:
    try:
        child.relative_to(parent)
        return True
    except ValueError:
        return False


def is_blacklisted(path: Path, blacklist_paths: list[Path]) -> bool:
    return any(is_subpath(path, bl) for bl in blacklist_paths)


def is_inside_any(path: Path, roots: list[Path]) -> bool:
    return any(is_subpath(path, root) for root in roots)


def is_hidden_relative(path: Path, root: Path) -> bool:
    try:
        rel = path.relative_to(root)
    except ValueError:
        return False
    return any(part.startswith(".") for part in rel.parts)


def is_symlink_escaping(path: Path, whitelist_roots: list[Path]) -> bool:
    if not path.is_symlink():
        return False
    try:
        target = path.resolve(strict=True)
    except OSError:
        return True
    return not is_inside_any(target, whitelist_roots)


def is_audio_file(path: Path) -> bool:
    return path.suffix.lower() in SUPPORTED_EXTENSIONS


def get_whitelist_folder_status(folder_path: str) -> str:
    p = Path(folder_path)
    if not p.exists() or not p.is_dir():
        return "Missing"
    if not os.access(p, os.R_OK | os.X_OK):
        return "No permission"
    return "Available"


def get_blacklist_folder_status(folder_path: str, whitelist_paths: list[Path]) -> str:
    p = Path(folder_path)
    if not p.exists() or not p.is_dir():
        return "Missing"
    if not is_inside_any(p, whitelist_paths):
        return "Not inside any whitelisted folder"
    return "Active"


def validate_whitelist_folder(
    raw_path: str | Path,
    existing_whitelist: list[Path],
    existing_blacklist: list[Path],
    allow_root: bool = False,
) -> FolderValidationResult:
    if not str(raw_path).strip():
        return FolderValidationResult(False, None, error="Folder path cannot be empty.")

    try:
        norm = normalize_folder_path(raw_path)
    except OSError as exc:
        return FolderValidationResult(False, None, error=f"Invalid folder path: {exc}")

    if not norm.exists():
        return FolderValidationResult(False, norm, error="Folder does not exist.")
    if not norm.is_dir():
        return FolderValidationResult(False, norm, error="Selected path is a file, not a folder.")
    if not os.access(norm, os.R_OK | os.X_OK):
        return FolderValidationResult(False, norm, error="Folder is not accessible (no read permission).")

    if norm == Path("/") and not allow_root:
        return FolderValidationResult(
            False,
            norm,
            error="Adding root '/' as a music folder is discouraged.",
            requires_root_confirmation=True,
        )

    if norm in existing_whitelist:
        return FolderValidationResult(False, norm, error="Folder is already whitelisted.")

    warnings: list[str] = []
    if is_blacklisted(norm, existing_blacklist):
        warnings.append("This whitelisted folder is inside a blacklisted folder and will not be scanned.")

    return FolderValidationResult(True, norm, warnings=warnings)


def validate_blacklist_folder(
    raw_path: str | Path,
    existing_whitelist: list[Path],
    existing_blacklist: list[Path],
) -> FolderValidationResult:
    if not str(raw_path).strip():
        return FolderValidationResult(False, None, error="Folder path cannot be empty.")

    try:
        norm = normalize_folder_path(raw_path)
    except OSError as exc:
        return FolderValidationResult(False, None, error=f"Invalid folder path: {exc}")

    if not norm.exists():
        return FolderValidationResult(False, norm, error="Folder does not exist.")
    if not norm.is_dir():
        return FolderValidationResult(False, norm, error="Selected path is a file, not a folder.")
    if not os.access(norm, os.R_OK | os.X_OK):
        return FolderValidationResult(False, norm, error="Folder is not accessible (no read permission).")

    if norm in existing_blacklist:
        return FolderValidationResult(False, norm, error="Folder is already blacklisted.")

    warnings: list[str] = []
    if is_inside_any(norm, existing_whitelist):
        warnings.append("This folder will be excluded from scanning.")
    else:
        warnings.append("This folder is not inside any whitelisted folder.")

    return FolderValidationResult(True, norm, warnings=warnings)
