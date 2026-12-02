"""Pluggable, format-aware extraction for the knowledge-DB builder.

Adding a format is one new module in this package that calls
:func:`~extractors.base.register`; nothing else has to change. Consumers only
need :func:`extract_all` (every document a path contains, ZIP included) or
:func:`extract_text` / :func:`extract_pages` for the simple cases.

Each extracted unit records the ``source`` it came from (``native`` / ``ocr`` /
``mixed``) and its ``raw_text`` *before* any cleanup, so
``output/audit_extraction.json`` can show exactly what the extractor produced.
"""
from __future__ import annotations

from pathlib import Path
from typing import List, Optional, Set, Tuple

from .base import (MIXED, NATIVE, OCR, ExtractedUnit, Extractor, ExtractionResult,
                   UnsupportedFormat, detect_extractor, get_extractor,
                   registered_extractors, supported_extensions)

# Importing a family registers it. The order below defines content-sniffing
# priority: the most specific magic-byte sniff first, the generic ZIP and
# plain-text fallbacks last, so a PDF / OOXML / ODF file is never misread as a
# plain archive or as plain text.
from . import (pdf, image, html, word, spreadsheet,  # noqa: E402,F401
               presentation, archive, text)

#: Every extension a registered extractor understands (lower-case, dotted).
SUPPORTED_EXTENSIONS: Set[str] = supported_extensions()

__all__ = [
    "MIXED", "NATIVE", "OCR", "SUPPORTED_EXTENSIONS",
    "ExtractedUnit", "Extractor", "ExtractionResult", "UnsupportedFormat",
    "detect_extractor", "detect_format", "extract_all", "extract_document",
    "extract_pages", "extract_text", "get_extractor", "registered_extractors",
    "supported_extensions",
]


def detect_format(path) -> Optional[str]:
    """The registered family name for a file, or ``None`` when unrecognised."""
    extractor = detect_extractor(path)
    return extractor.name if extractor is not None else None


def extract_all(path) -> List[ExtractionResult]:
    """Extract every document contained in ``path``.

    A normal file yields one result; a ZIP archive yields one result per
    supported member (recursively). Raises :class:`UnsupportedFormat` when no
    extractor recognises the file.
    """
    extractor = detect_extractor(path)
    if extractor is None:
        raise UnsupportedFormat(f"no extractor for {path}")
    return extractor.handler(Path(path))


def extract_document(path) -> ExtractionResult:
    """The first document a path contains (a ZIP's first member when archived)."""
    results = extract_all(path)
    if not results:
        return ExtractionResult(document=Path(path).name, format="unknown")
    return results[0]


def extract_text(path) -> str:
    """The concatenated text of every document a path contains."""
    return "\n".join(result.text() for result in extract_all(path))


def extract_pages(path) -> List[Tuple[int, str]]:
    """``[(page_number, text)]`` for every unit a path contains, in order."""
    pages: List[Tuple[int, str]] = []
    for result in extract_all(path):
        pages.extend(result.pages())
    return pages
