"""Plain-text extractors: TXT and Markdown.

Markdown ATX headings (``# Title``) are unwrapped to plain heading lines so the
sentence-aware chunker recognises them as headings instead of body prose.
"""
from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import List

from .base import Extractor, ExtractionResult, NATIVE, make_unit, read_head, register
from .textutil import read_text

logger = logging.getLogger(__name__)

_ATX_HEADING_RE = re.compile(r'^\s{0,3}#{1,6}\s+(.*?)\s*#*\s*$')


def _markdown_body(text: str) -> str:
    """Drop ATX ``#`` markers while keeping the heading text on its own line."""
    lines = []
    for line in text.splitlines():
        match = _ATX_HEADING_RE.match(line)
        lines.append(match.group(1) if match else line)
    return "\n".join(lines)


def _extract(path: Path, transform) -> List[ExtractionResult]:
    try:
        raw = read_text(path)
    except OSError as exc:
        logger.warning(f"Failed to read {path}: {exc}")
        raw = ""
    if transform is not None:
        raw = transform(raw)
    result = ExtractionResult(document=path.name, format="text")
    result.units.append(make_unit("page 1", 1, NATIVE, raw))
    return [result]


def extract_txt(path: Path) -> List[ExtractionResult]:
    """Extract a plain text file as a single unit."""
    return _extract(path, None)


def extract_markdown(path: Path) -> List[ExtractionResult]:
    """Extract a Markdown file as a single unit with headings unwrapped."""
    return _extract(path, _markdown_body)


def _sniff_plain_text(path: Path) -> bool:
    """Last-resort sniff: a decodable, NUL-free (mostly printable) text file."""
    head = read_head(path, 4096)
    if not head or b"\x00" in head:
        return False
    for encoding in ("utf-8", "cp1252"):
        try:
            head.decode(encoding)
            return True
        except UnicodeDecodeError:
            continue
    return False


register(Extractor(
    name="text",
    extensions=(".txt", ".md"),
    handler=lambda path: extract_markdown(path) if path.suffix.lower() == ".md"
    else extract_txt(path),
    sniff=_sniff_plain_text,
    description="Plain text and Markdown",
))
