"""PDF extraction: PyMuPDF native text with an OCR fallback for scanned pages.

Per page:

* a page with no text layer (a scan) is OCR'd outright -> source ``ocr``,
* a page that mixes text with a large embedded image is OCR'd too, and only the
  OCR text the text layer does not already contain is appended -> source
  ``mixed`` (a re-reading of the same page is discarded, never duplicated),
* every other page keeps its native text -> source ``native``.

When the OCR binaries are unavailable every page simply keeps its native text.
"""
from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import List, Optional, Tuple

from .base import (Extractor, ExtractionResult, MIXED, NATIVE, OCR, make_unit,
                   read_head, register)
from .ocr import extract_page_gold, extract_pdf_gold, open_pdf

logger = logging.getLogger(__name__)

MIN_CHARS_FOR_OCR = 20
# A page that already has text is still OCR'd when one embedded image covers at
# least this share of the page (a scanned table, stamp or figure). Below the
# threshold the image is decoration and OCR would only add noise.
MIN_OCR_IMAGE_AREA_RATIO = 0.25
# OCR output whose tokens are mostly already in the text layer is a re-reading
# of the same page and is discarded instead of being appended twice.
MIN_OCR_NOVEL_TOKEN_RATIO = 0.40
MIN_OCR_LINE_CHARS = 4


def _tokens(text: str) -> List[str]:
    """Lower-case alphanumeric tokens, used for OCR/native overlap checks."""
    return re.findall(r'[a-z0-9]+', (text or '').lower())


def _page_image_ratio(page, fitz) -> float:
    """Largest embedded image as a fraction of the page area (0.0 when none)."""
    try:
        infos = page.get_image_info()
    except Exception:  # pragma: no cover - defensive for older PyMuPDF builds
        return 0.0
    if not infos:
        return 0.0
    page_area = abs(page.rect.get_area()) or 1.0
    largest = 0.0
    for info in infos:
        try:
            largest = max(largest, abs(fitz.Rect(info["bbox"]).get_area()))
        except Exception:
            continue
    return largest / page_area


def page_ocr_reason(page, native_text: str, fitz) -> Optional[str]:
    """Why this page needs OCR, or ``None`` when it does not.

    A page without a text layer always qualifies. A page that already carries
    text qualifies only when one embedded image covers a meaningful share of the
    page: that image may hold a scanned table, stamp or figure whose text never
    reached the text layer, and dropping it would lose real content.
    """
    if len(native_text.strip()) < MIN_CHARS_FOR_OCR:
        return "has no text layer"
    if _page_image_ratio(page, fitz) >= MIN_OCR_IMAGE_AREA_RATIO:
        return "mixes text with a large embedded image"
    return None


# Comparison helpers for mixed-page duplicate suppression. Whitespace is
# normalised and surrounding punctuation ignored, so "1. Introduction" from the
# text layer and "1.  Introduction" from OCR compare equal.
_WHITESPACE_RE = re.compile(r"\s+")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?\u2026])\s+")
_EDGE_CHARS = " \t\r\n\"'()[]{}<>,;:!?*-\u2013\u2014\u2026\u2018\u2019\u201c\u201d"


def _normalized(text: str) -> str:
    """Whitespace-normalised, case-folded text (the comparison basis)."""
    return _WHITESPACE_RE.sub(" ", (text or "").strip()).casefold()


def _comparison_key(text: str) -> str:
    """A normalised key with surrounding punctuation removed."""
    return _normalized(text).strip(_EDGE_CHARS)


def _split_sentences(text: str) -> List[str]:
    """Split a line at sentence boundaries (the pieces re-join into the line)."""
    return [piece for piece in _SENTENCE_SPLIT_RE.split(text or "") if piece.strip()]


def _native_keys(native: str) -> Tuple[set, set]:
    """Normalised line keys and sentence keys already present in the text layer."""
    lines, sentences = set(), set()
    for line in native.splitlines():
        key = _comparison_key(line)
        if key:
            lines.add(key)
        for sentence in _split_sentences(line):
            sentence_key = _comparison_key(sentence)
            if sentence_key:
                sentences.add(sentence_key)
    return lines, sentences


def merge_ocr_text(native_text: str, ocr_text: str) -> str:
    """Append only the genuinely new OCR text to a page's native text.

    A mixed text+image page must not lose what is only visible in the image, and
    it must not repeat itself either. Whitespace is normalised on both sides and
    surrounding punctuation is ignored when comparing, so an OCR line - or a
    single sentence inside it - that the text layer already carries is dropped.
    Lines whose tokens are mostly already present are dropped too, and the whole
    OCR result is discarded when fewer than ``MIN_OCR_NOVEL_TOKEN_RATIO`` of its
    tokens are new (OCR of a page whose image merely re-renders the same text).
    """
    ocr_text = (ocr_text or '').strip()
    if not ocr_text:
        return native_text
    native = (native_text or '').strip()
    if not native:
        return ocr_text

    native_tokens = set(_tokens(native))
    native_lines, native_sentences = _native_keys(native)

    kept_lines = []
    for raw_line in ocr_text.splitlines():
        line = " ".join(raw_line.split())
        if len(line) < MIN_OCR_LINE_CHARS:
            continue
        key = _comparison_key(line)
        if key and key in native_lines:
            continue                    # the whole line is already in the text layer
        novel = []
        for sentence in _split_sentences(line):
            sentence_key = _comparison_key(sentence)
            if not sentence_key:
                continue
            if sentence_key in native_sentences or sentence_key in native_lines:
                continue                # this sentence is already in the text layer
            novel.append(" ".join(sentence.split()))
        if novel:
            kept_lines.append(" ".join(novel))
    if not kept_lines:
        return native_text

    ocr_tokens = [token for line in kept_lines for token in _tokens(line)]
    novel_tokens = [token for token in ocr_tokens if token not in native_tokens]
    if ocr_tokens and len(novel_tokens) / len(ocr_tokens) < MIN_OCR_NOVEL_TOKEN_RATIO:
        return native_text              # a re-reading of the text layer: keep it out

    extra = []
    for line in kept_lines:
        tokens = _tokens(line)
        if not tokens:
            continue
        hits = sum(1 for token in tokens if token in native_tokens)
        if hits / len(tokens) >= 0.8:
            continue                    # already covered by the text layer
        extra.append(line)
    if not extra:
        return native_text
    return native.rstrip() + "\n" + "\n".join(extra)


def _unit_from_gold(result):
    """One ``ExtractedUnit`` from one gold-pipeline ``PageOcrResult``."""
    return make_unit(f"page {result.page_number}", result.page_number,
                     result.source, result.text, confidences=result.confidences)


def pdf_units(path: Path) -> List:
    """``[ExtractedUnit]`` for a PDF, one unit per page (gold pipeline).

    Every page goes through :func:`extract_pdf_gold`: native text first, and OCR
    (Tesseract first; the optional VLM only when it is enabled and the read is
    poor) only where the page actually needs it - a scanned page, or a page whose
    large embedded image is OCR'd on its own and merged back by Y position.
    """
    return [_unit_from_gold(result) for result in extract_pdf_gold(path)]


def pdf_page_unit(path: Path, page_number: int) -> List:
    """``[ExtractedUnit]`` for ONE PDF page (single-page extraction).

    Uses :func:`extract_page_gold` on the requested page only, so a caller that
    needs a single page never OCRs the whole document.
    """
    document = open_pdf(path)
    if document is None:
        return []
    try:
        if not 1 <= page_number <= document.page_count:
            return []
        page = document.load_page(page_number - 1)
        return [_unit_from_gold(extract_page_gold(page, page_number))]
    finally:
        try:
            document.close()
        except Exception:  # pragma: no cover - defensive
            pass


def extract_pdf(path: Path) -> List[ExtractionResult]:
    """Extract a PDF, one unit per page."""
    result = ExtractionResult(document=path.name, format="pdf")
    result.units.extend(pdf_units(path))
    return [result]


def _sniff_pdf(path: Path) -> bool:
    return read_head(path, 5).startswith(b"%PDF-")


register(Extractor(
    name="pdf",
    extensions=(".pdf",),
    handler=extract_pdf,
    sniff=_sniff_pdf,
    description="PDF (native text + OCR fallback)",
))
