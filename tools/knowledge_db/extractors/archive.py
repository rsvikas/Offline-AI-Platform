"""ZIP archive extractor: safe temporary extraction + recursive extraction.

Every supported file inside the archive becomes its own document. The archive is
never unpacked in place:

* members are extracted into a private temporary directory that is removed
  afterwards,
* absolute paths and ``..`` traversal are rejected, and the resolved target is
  re-checked to be inside that directory,
* ``__MACOSX`` metadata, ``.DS_Store``/``Thumbs.db`` and hidden entries are
  ignored,
* only extensions a registered extractor understands are unpacked, and nested
  archives recurse (bounded by a per-member size cap).
"""
from __future__ import annotations

import logging
import shutil
import tempfile
import zipfile
from pathlib import Path
from typing import List, Tuple

from .base import Extractor, looks_like_zip, register, supported_extensions

logger = logging.getLogger(__name__)

# Metadata folders/files that carry no document content.
_IGNORED_DIRS = ("__MACOSX",)
_IGNORED_NAMES = (".ds_store", "thumbs.db", "desktop.ini")
# Guard against zip bombs: skip any single member larger than this.
MAX_MEMBER_BYTES = 200 * 1024 * 1024


def _is_ignored(normalised: str) -> bool:
    """True for macOS/hidden metadata entries that must never be extracted."""
    parts = normalised.split("/")
    if any(part in _IGNORED_DIRS for part in parts):
        return True
    base = parts[-1]
    return base.startswith(".") or base.lower() in _IGNORED_NAMES


def _safe_members(archive: zipfile.ZipFile) -> List[Tuple[zipfile.ZipInfo, str]]:
    """Members that are safe to extract and carry a supported extension."""
    supported = supported_extensions()
    safe: List[Tuple[zipfile.ZipInfo, str]] = []
    for info in archive.infolist():
        if info.is_dir():
            continue
        normalised = info.filename.replace("\\", "/")
        if normalised.startswith("/") or (len(normalised) > 1 and normalised[1] == ":"):
            logger.warning(f"Skipping absolute path in archive: {info.filename}")
            continue
        parts = [part for part in normalised.split("/") if part not in ("", ".")]
        if not parts or any(part == ".." for part in parts):
            logger.warning(f"Skipping unsafe archive entry: {info.filename}")
            continue
        if _is_ignored(normalised):
            continue
        if Path(normalised).suffix.lower() not in supported:
            continue
        if info.file_size > MAX_MEMBER_BYTES:
            logger.warning(f"Skipping oversized archive member {info.filename} "
                           f"({info.file_size:,} bytes)")
            continue
        safe.append((info, "/".join(parts)))
    return safe


def _is_within(target: Path, root: Path) -> bool:
    """True when ``target`` resolves inside ``root`` (traversal guard)."""
    try:
        target.relative_to(root)
        return True
    except ValueError:
        return False


def extract_archive(path: Path) -> list:
    """Recursively extract every supported member as its own document."""
    from . import UnsupportedFormat, extract_all   # local import avoids a cycle

    try:
        archive = zipfile.ZipFile(path)
    except (zipfile.BadZipFile, OSError) as exc:
        logger.warning(f"Failed to read archive {path}: {exc}")
        return []
    with archive:
        members = _safe_members(archive)
        if not members:
            logger.warning(f"No supported files inside archive {path.name}")
            return []
        results = []
        with tempfile.TemporaryDirectory(prefix="kb-zip-") as tmp:
            root = Path(tmp).resolve()
            for info, relative in members:
                target = (root / relative).resolve()
                if not _is_within(target, root):
                    logger.warning(f"Skipping entry outside the extraction root: {info.filename}")
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(info) as source, open(target, "wb") as handle:
                    shutil.copyfileobj(source, handle)
                try:
                    results.extend(extract_all(target))
                except UnsupportedFormat:
                    continue
                except Exception as exc:  # pragma: no cover - defensive
                    logger.warning(f"Failed to extract archive member {relative}: {exc}")
        return results


register(Extractor(
    name="archive",
    extensions=(".zip",),
    handler=extract_archive,
    sniff=looks_like_zip,
    description="ZIP archives (extracted recursively)",
))
