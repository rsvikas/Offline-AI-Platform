"""Shared OpenDocument (ODF) walker for ODT / ODS / ODP ``content.xml``.

The walker emits content in document order and understands the three structures
that matter for extraction: headings/paragraphs (``text:h`` / ``text:p``), tables
(``table:table`` -> rows joined by ``' | '``) and sheets/pages
(``table:table`` / ``draw:page`` with their ``name`` attribute).
"""
from __future__ import annotations

from typing import List, Tuple

from .xmlutil import element_text, local

#: Names of ODF containers we recurse into to reach headings, paragraphs, tables.
_CONTAINERS = {"body", "text", "spreadsheet", "presentation", "section", "list",
               "list-item", "frame", "text-box", "page", "table-header-rows",
               "table-rows", "table-row-group", "shape", "notes"}


def table_lines(table) -> List[str]:
    """One line per table row, cells joined by ``' | '`` (repeats expanded)."""
    lines: List[str] = []
    for row in table:
        if local(row.tag) != "table-row":
            continue
        cells: List[str] = []
        for cell in row:
            if local(cell.tag) not in ("table-cell", "covered-table-cell"):
                continue
            repeat = cell.get("{%s}number-columns-repeated" % _TABLE_NS) or cell.get(
                "number-columns-repeated")
            try:
                repeat_count = min(int(repeat), 64) if repeat else 1
            except (TypeError, ValueError):
                repeat_count = 1
            text = element_text(cell)
            cells.extend([text] * repeat_count)
        while cells and not cells[-1].strip():
            cells.pop()
        if any(cell.strip() for cell in cells):
            lines.append(" | ".join(cells))
    return lines


_TABLE_NS = "urn:oasis:names:tc:opendocument:xmlns:table:1.0"


def _walk(element, lines: List[str]) -> None:
    """Recursively emit headings, paragraphs and table rows in document order."""
    for child in element:
        name = local(child.tag)
        if name == "table":
            lines.extend(table_lines(child))
        elif name in ("h", "p"):
            text = element_text(child)
            if text:
                lines.append(text)
        elif name in _CONTAINERS:
            _walk(child, lines)


def body_lines(root) -> List[str]:
    """Every heading/paragraph/table row of an ODF document, in order."""
    lines: List[str] = []
    _walk(root, lines)
    return lines


def named_blocks(root, tag: str) -> List[Tuple[str, List[str]]]:
    """``[(name, lines)]`` for each ``tag`` block (``table`` for ODS, ``page`` for ODP)."""
    blocks: List[Tuple[str, List[str]]] = []
    for element in root.iter():
        if local(element.tag) != tag:
            continue
        name = element.get("{%s}name" % _DRAW_NS) or element.get("{%s}name" % _TABLE_NS) \
            or element.get("name") or ""
        lines: List[str] = []
        if tag == "table":
            lines.extend(table_lines(element))
        else:
            _walk(element, lines)
        blocks.append((name, lines))
    return blocks


_DRAW_NS = "urn:oasis:names:tc:opendocument:xmlns:drawing:1.0"

# OpenDocument media types carried in the ``mimetype`` ZIP entry.
MIMETYPE_TEXT = "application/vnd.oasis.opendocument.text"
MIMETYPE_SPREADSHEET = "application/vnd.oasis.opendocument.spreadsheet"
MIMETYPE_PRESENTATION = "application/vnd.oasis.opendocument.presentation"


def odf_mimetype(path) -> "str | None":
    """The ``mimetype`` ZIP entry of an OpenDocument file, or ``None``."""
    import zipfile
    try:
        with zipfile.ZipFile(path) as archive:
            if "mimetype" in archive.namelist():
                return archive.read("mimetype").decode("ascii", errors="ignore").strip()
    except Exception:
        return None
    return None
