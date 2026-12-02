"""Presentation extractors: PPTX, legacy PPT and ODP.

Every slide is its own unit (``slide N``) carrying, in order, the title and body
bullets, any table rows and the speaker notes.

PPTX is read from its ZIP members with the stdlib (no third-party dependency);
ODP is walked from ``content.xml``; legacy PPT uses LibreOffice when installed
and otherwise reports a clear skip.
"""
from __future__ import annotations

import logging
import zipfile
from pathlib import Path
from typing import List, Tuple

from . import convert, odf, xmlutil
from .base import (Extractor, ExtractionResult, NATIVE, ZIP_MAGIC, make_unit,
                   read_head, register, zip_entry_names)

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# PPTX (stdlib zip + DrawingML XML)
# ---------------------------------------------------------------------------
def _paragraph_text(paragraph) -> str:
    """The visible text of one ``<a:p>`` paragraph (auto-fields excluded)."""
    parts = []
    for child in paragraph:
        name = xmlutil.local(child.tag)
        if name == "fld":
            continue                       # slide number / date auto-fields
        if name == "br":
            parts.append(" ")
            continue
        for node in child.iter():
            if xmlutil.local(node.tag) == "t":
                parts.append(node.text or "")
    return "".join(parts).strip()


def _walk_drawingml(element, lines: List[str]) -> None:
    """Emit paragraph lines and table rows from a DrawingML part, in order."""
    for child in element:
        name = xmlutil.local(child.tag)
        if name == "tbl":
            for row in child:
                if xmlutil.local(row.tag) != "tr":
                    continue
                cells = []
                for cell in row:
                    if xmlutil.local(cell.tag) != "tc":
                        continue
                    text = " ".join(_paragraph_text(para) for para in cell.iter()
                                    if xmlutil.local(para.tag) == "p").strip()
                    cells.append(text)
                if any(cells):
                    lines.append(" | ".join(cells))
        elif name == "p":
            text = _paragraph_text(child)
            if text:
                lines.append(text)
        else:
            _walk_drawingml(child, lines)


def _drawingml_lines(xml_bytes: bytes) -> List[str]:
    lines: List[str] = []
    _walk_drawingml(xmlutil.parse(xml_bytes), lines)
    return lines


def _notes_lines(xml_bytes: bytes) -> List[str]:
    """Speaker-note lines, with bare slide-number placeholders dropped."""
    return [line for line in _drawingml_lines(xml_bytes) if not line.strip().isdigit()]


def pptx_slides(path: Path) -> List[Tuple[str, List[str]]]:
    """``[(slide_label, lines)]`` for every slide, with its notes appended."""
    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
        slide_members = sorted((name for name in names
                                if name.startswith("ppt/slides/slide")
                                and name.endswith(".xml") and "/_rels/" not in name),
                               key=xmlutil.natural_key)
        slides = []
        for index, member in enumerate(slide_members, start=1):
            lines = _drawingml_lines(archive.read(member))
            notes_member = f"ppt/notesSlides/notesSlide{index}.xml"
            if notes_member in names:
                notes = _notes_lines(archive.read(notes_member))
                if notes:
                    lines.append("Notes: " + " ".join(notes))
            slides.append((f"Slide {index}", lines))
        return slides


# ---------------------------------------------------------------------------
# ODP (stdlib zip + XML)
# ---------------------------------------------------------------------------
def odp_slides(path: Path) -> List[Tuple[str, List[str]]]:
    """``[(slide_label, lines)]`` for every ODP page, in document order."""
    with zipfile.ZipFile(path) as archive:
        if "content.xml" not in archive.namelist():
            logger.warning(f"ODP {path} has no content.xml")
            return []
        xml = archive.read("content.xml")
    root = xmlutil.parse(xml)
    blocks = odf.named_blocks(root, "page")
    return [(name or f"Slide {index + 1}", lines)
            for index, (name, lines) in enumerate(blocks)]


# ---------------------------------------------------------------------------
# Legacy PPT
# ---------------------------------------------------------------------------
def ppt_slides(path: Path) -> List[Tuple[str, List[str]]]:
    """Legacy ``.ppt`` via LibreOffice when installed, else a clear skip message."""
    soffice = convert.find_soffice()
    if not soffice:
        logger.warning(f"No converter available for legacy .ppt {path.name}; the file is "
                       f"skipped. Install LibreOffice to read it.")
        return []
    text = convert.soffice_text(path, soffice)
    if text is None:
        logger.warning(f"LibreOffice could not convert legacy .ppt {path.name}")
        return []
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return [("Slide 1", lines)] if lines else []


def extract_presentation(path: Path) -> List[ExtractionResult]:
    """Extract every slide of a presentation as its own unit."""
    suffix = path.suffix.lower()
    try:
        if suffix == ".pptx":
            slides = pptx_slides(path)
        elif suffix == ".odp":
            slides = odp_slides(path)
        elif suffix == ".ppt":
            slides = ppt_slides(path)
        else:
            slides = []
    except Exception as exc:
        logger.error(f"Failed to extract {path}: {exc}")
        slides = []
    result = ExtractionResult(document=path.name, format="presentation")
    for index, (label, lines) in enumerate(slides, start=1):
        result.units.append(make_unit(f"slide {index}", index, NATIVE, "\n".join(lines)))
    return [result]


def _sniff_presentation(path: Path) -> bool:
    head = read_head(path, 16)
    if head[:4] in ZIP_MAGIC:
        names = set(zip_entry_names(path))
        if "ppt/presentation.xml" in names:
            return True
        return odf.odf_mimetype(path) == odf.MIMETYPE_PRESENTATION
    return False


register(Extractor(
    name="presentation",
    extensions=(".pptx", ".ppt", ".odp"),
    handler=extract_presentation,
    sniff=_sniff_presentation,
    description="Presentations (PPTX / PPT / ODP)",
))
