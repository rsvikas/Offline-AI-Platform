"""Image extractors: OCR every supported raster image via tesseract.

OCR is the only extraction path for an image, so every unit is tagged
``source='ocr'``. When tesseract is unavailable the unit is still recorded (with
empty text) so the audit trail shows the page was attempted, never silently
dropped.
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import List

from .base import Extractor, ExtractionResult, OCR, make_unit, read_head, register
from .ocr import extract_image_gold

logger = logging.getLogger(__name__)

# HEIF/AVIF brands carried in the ISO-BMFF ``ftyp`` box.
_HEIF_BRANDS = (b"heic", b"heix", b"hevc", b"hevx", b"heim", b"heis",
                b"mif1", b"msf1", b"avif")


def _sniff_image(path: Path) -> bool:
    """Recognise the supported raster formats from their leading bytes."""
    head = read_head(path, 32)
    if head.startswith(b"\xff\xd8\xff"):                 # JPEG
        return True
    if head.startswith(b"\x89PNG\r\n\x1a\n"):            # PNG
        return True
    if head.startswith((b"GIF87a", b"GIF89a")):          # GIF
        return True
    if head.startswith(b"BM"):                           # BMP
        return True
    if head[:4] in (b"II*\x00", b"MM\x00*"):             # TIFF
        return True
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":    # WEBP
        return True
    if head[4:8] == b"ftyp" and head[8:12] in _HEIF_BRANDS:  # HEIC / HEIF / AVIF
        return True
    return False


def extract_image(path: Path) -> List[ExtractionResult]:
    """Gold-extract a single image into one unit tagged ``ocr``.

    An image has no native text layer, so it is always a full-OCR page: Tesseract
    first, the optional VLM only when it is enabled and the read is poor. A
    scanned signature / handwriting image is kept as the note instead of a forced
    read, and the unit is recorded even when tesseract is unavailable - it is
    never silently dropped.
    """
    outcome = extract_image_gold(path)
    result = ExtractionResult(document=path.name, format="image")
    result.units.append(make_unit("page 1", 1, outcome.source, outcome.text,
                                  confidences=outcome.confidences))
    return [result]


register(Extractor(
    name="image",
    extensions=(".jpg", ".jpeg", ".png", ".tiff", ".webp", ".bmp", ".heic"),
    handler=extract_image,
    sniff=_sniff_image,
    description="Raster images (OCR via tesseract)",
))
