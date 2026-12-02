"""Small XML helpers shared by the OOXML and OpenDocument extractors.

Everything here works on *local* tag names (the part after ``}``) so the same
walker handles ``{ns}table`` for any namespace without hard-coding URIs.
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from typing import Tuple

_DIGITS_RE = re.compile(r'(\d+)')


def local(tag: str) -> str:
    """The local name of a namespaced tag (``{ns}p`` -> ``p``)."""
    return tag.rsplit("}", 1)[-1]


def element_text(element) -> str:
    """All text under ``element`` (including nested runs), whitespace-collapsed."""
    return " ".join("".join(element.itertext()).split())


def natural_key(value) -> Tuple:
    """A sort key that orders ``sheet2`` before ``sheet10``."""
    return tuple((0, int(part)) if part.isdigit() else (1, part.lower())
                 for part in _DIGITS_RE.split(str(value)))


def parse(xml_bytes: bytes):
    """Parse XML bytes into an ElementTree root."""
    return ET.fromstring(xml_bytes)
