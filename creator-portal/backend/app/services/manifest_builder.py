"""Builds a validated ``manifest.json`` from partial creator input.

The output mirrors the Android ``PackManifest`` contract
(``app/src/main/java/com/offlineai/platform/llm/PackManifest.kt``) so a pack
built here can be dropped into the app's assets folder unchanged. Every field
is optional: safe defaults are applied so a partial submission still yields a
valid manifest.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Iterable, List, Mapping, Optional

DEFAULT_PACKAGE_ID = "default_pack"
DEFAULT_DISPLAY_NAME = "Offline Knowledge Base"
DEFAULT_PRIMARY_SUBJECT = "General"
DEFAULT_VERSION = "0.0.0"
DEFAULT_DATABASE_FILE = "databases/knowledge.db"
DEFAULT_EMBEDDING_MODEL = "all-MiniLM-L6-v2"
DEFAULT_EMBEDDING_DIMENSIONS = 384
DEFAULT_ROLE_PERSONA = (
    "You are a helpful assistant that answers questions using the user's documents."
)
DEFAULT_DOMAIN_RULES = (
    "Prefer the exact wording used in the context and do not replace specific "
    "names or terms with vague, generic phrases."
)


def _clean_str(value: Any) -> Optional[str]:
    """Return a stripped, non-empty string or ``None``."""
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _slugify(value: str) -> str:
    """Turn free text into a lower-case, underscore-separated identifier."""
    slug = re.sub(r"[^a-z0-9]+", "_", value.lower()).strip("_")
    return slug or DEFAULT_PACKAGE_ID


def clean_sample_questions(value: Any) -> List[str]:
    """Normalize the various shapes ``sample_questions`` may arrive in.

    Accepts a list/tuple/set, a JSON-ish comma or newline separated string, or a
    single string, and always returns a list of non-empty trimmed strings.
    """
    if value is None:
        return []
    if isinstance(value, str):
        return [part.strip() for part in re.split(r"[\n,]+", value) if part.strip()]
    if isinstance(value, (list, tuple, set)):
        result: List[str] = []
        for item in value:
            text = _clean_str(item)
            if text:
                result.append(text)
        return result
    text = _clean_str(value)
    return [text] if text else []


def _derive_package_id(source_files: Iterable[str]) -> str:
    """Derive a package id from the first uploaded file's name."""
    names = [Path(name).stem for name in source_files]
    if names:
        return _slugify(names[0])
    return DEFAULT_PACKAGE_ID


def _derive_display_name(package_id: str) -> str:
    """Derive a human-readable display name from a package id."""
    pretty = package_id.replace("_", " ").strip().title()
    return pretty or DEFAULT_DISPLAY_NAME


def _clean_dimensions(value: Any) -> int:
    try:
        return int(value) if value not in (None, "") else DEFAULT_EMBEDDING_DIMENSIONS
    except (TypeError, ValueError):
        return DEFAULT_EMBEDDING_DIMENSIONS


def build_manifest(
    fields: Optional[Mapping[str, Any]] = None,
    source_files: Optional[Iterable[str]] = None,
) -> dict:
    """Return a complete, validated manifest dictionary.

    ``fields`` holds the (possibly partial) creator input; ``source_files`` is
    used to derive sensible defaults for the package id and display name.
    """
    fields = dict(fields or {})
    files = [Path(name).name for name in (source_files or [])]

    package_id = _clean_str(fields.get("package_id")) or _derive_package_id(files)
    display_name = _clean_str(fields.get("display_name")) or _derive_display_name(package_id)

    return {
        "package_id": package_id,
        "display_name": display_name,
        "primary_subject": _clean_str(fields.get("primary_subject")) or DEFAULT_PRIMARY_SUBJECT,
        "version": _clean_str(fields.get("version")) or DEFAULT_VERSION,
        "database_file": _clean_str(fields.get("database_file")) or DEFAULT_DATABASE_FILE,
        "embedding_model": _clean_str(fields.get("embedding_model")) or DEFAULT_EMBEDDING_MODEL,
        "embedding_dimensions": _clean_dimensions(fields.get("embedding_dimensions")),
        "role_persona": _clean_str(fields.get("role_persona")) or DEFAULT_ROLE_PERSONA,
        "domain_rules": _clean_str(fields.get("domain_rules")) or DEFAULT_DOMAIN_RULES,
        "sample_questions": clean_sample_questions(fields.get("sample_questions")),
    }
