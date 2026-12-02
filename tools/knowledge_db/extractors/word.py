"""Word-processor extractors: DOCX, legacy DOC, ODT and RTF.

* **DOCX** is read with ``python-docx``; paragraphs *and* tables are emitted in
  document order, each table row as one line with cells joined by ``' | '``.
* **ODT** is an OpenDocument ZIP: ``content.xml`` is walked in order, emitting
  headings, paragraphs and table rows.
* **RTF** is converted with a small stdlib control-word parser.
* **DOC** (legacy OLE) is converted with ``antiword``/``catdoc``/LibreOffice when
  one is installed; otherwise the failure is logged loudly instead of being
  swallowed, and an empty unit is returned so the file is visibly skipped.
"""
from __future__ import annotations

import logging
import shutil
import zipfile
from pathlib import Path
from typing import List

from . import convert, odf, xmlutil
from .base import (Extractor, ExtractionResult, NATIVE, OLE_MAGIC, ZIP_MAGIC,
                   make_unit, read_head, register, zip_entry_names)

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# DOCX
# ---------------------------------------------------------------------------
try:  # python-docx exposes these as submodules; a stubbed install may not have them.
    from docx.table import Table
    from docx.text.paragraph import Paragraph
except Exception:  # pragma: no cover - keeps the package importable without python-docx
    # ``isinstance(x, ())`` is always False, so the docx walker simply finds no
    # paragraphs/tables instead of raising at import time.
    Table = Paragraph = ()


def _docx_blocks(parent_element, parent):
    """Yield Paragraph/Table objects for the body children, in document order."""
    for child in parent_element.iterchildren():
        tag = child.tag.rsplit("}", 1)[-1]
        if tag == "p":
            yield Paragraph(child, parent)
        elif tag == "tbl":
            yield Table(child, parent)


def _docx_cell_text(cell) -> str:
    """Flatten one table cell (paragraphs and nested tables) into a single line."""
    parts = []
    for block in _docx_blocks(cell._tc, cell):
        if isinstance(block, Paragraph):
            text = " ".join(block.text.split())
            if text:
                parts.append(text)
        else:
            parts.extend(_docx_table_lines(block))
    return " ".join(parts)


def _docx_table_lines(table) -> List[str]:
    """One line per table row, cells joined by ' | '; merged cells de-duplicated."""
    lines = []
    for row in table.rows:
        seen, cells = set(), []
        for cell in row.cells:
            marker = id(cell._tc)
            if marker in seen:      # a horizontally merged cell repeats the same <w:tc>
                continue
            seen.add(marker)
            text = _docx_cell_text(cell)
            if text:
                cells.append(text)
        if cells:
            lines.append(" | ".join(cells))
    return lines


def docx_text(path: Path) -> str:
    """Paragraphs AND tables in document order (never silently empty).

    ``doc.paragraphs`` ignores table content, so a table-heavy .docx (a form, a
    FAQ grid) used to extract as empty text and be skipped entirely. Walking
    ``doc.element.body`` keeps the original reading order.
    """
    import docx
    document = docx.Document(str(path))
    parts: List[str] = []
    for block in _docx_blocks(document.element.body, document):
        if isinstance(block, Paragraph):
            parts.append(block.text)
        else:
            parts.extend(_docx_table_lines(block))
    return "\n".join(parts)


# ---------------------------------------------------------------------------
# ODT
# ---------------------------------------------------------------------------
def odt_text(path: Path) -> str:
    """Extract an ODT ``content.xml`` (headings, paragraphs, tables) in order."""
    try:
        with zipfile.ZipFile(path) as archive:
            if "content.xml" not in archive.namelist():
                logger.warning(f"ODT {path} has no content.xml")
                return ""
            xml = archive.read("content.xml")
    except (zipfile.BadZipFile, OSError) as exc:
        logger.warning(f"Failed to open ODT {path}: {exc}")
        return ""
    try:
        root = xmlutil.parse(xml)
    except Exception as exc:
        logger.warning(f"Failed to parse ODT {path}: {exc}")
        return ""
    return "\n".join(odf.body_lines(root))


# ---------------------------------------------------------------------------
# RTF
# ---------------------------------------------------------------------------
# Destinations whose contents are metadata/formatting, never document text.
_RTF_SKIP_DESTINATIONS = {
    "fonttbl", "colortbl", "stylesheet", "info", "pict", "object", "header",
    "footer", "headerl", "headerr", "footerl", "footerr", "footnote", "endnote",
    "xmlnstbl", "themedata", "datastore", "latentstyles", "listtable",
    "listoverridetable", "rsidtbl", "generator", "filetbl", "revtbl", "upr",
    "nonshppict", "shppict",
}
# Control words that become whitespace / characters in the text stream.
_RTF_SPECIAL = {"par": "\n", "line": "\n", "pard": "\n", "sect": "\n", "page": "\n",
                "tab": "\t", "emdash": "\u2014", "endash": "\u2013",
                "lquote": "\u2018", "rquote": "\u2019", "ldblquote": "\u201c",
                "rdblquote": "\u201d", "bullet": "\u2022", "enspace": " ",
                "emspace": " ", "nbspace": "\u00a0"}


def rtf_text(data: bytes) -> str:
    """Convert RTF bytes to plain text with a small stdlib control-word parser."""
    text = data.decode("latin-1")   # RTF is ASCII with ``\\'hh`` byte escapes
    out: List[str] = []
    skip_stack = [False]
    index, length = 0, len(text)
    while index < length:
        char = text[index]
        if char == "{":
            skip = skip_stack[-1]
            if not skip:
                probe = index + 1
                if probe < length and text[probe] == "\\":
                    cursor = probe + 1
                    if cursor < length and text[cursor] == "*":
                        skip = True
                    elif cursor < length and text[cursor].isalpha():
                        end = cursor
                        while end < length and text[end].isalpha():
                            end += 1
                        if text[cursor:end] in _RTF_SKIP_DESTINATIONS:
                            skip = True
            skip_stack.append(skip)
            index += 1
            continue
        if char == "}":
            if len(skip_stack) > 1:
                skip_stack.pop()
            index += 1
            continue
        if skip_stack[-1]:
            index += 1
            continue
        if char == "\\":
            index, piece = _rtf_control(text, index)
            out.append(piece)
            continue
        if char in "\r\n":
            index += 1
            continue
        out.append(char)
        index += 1
    return "".join(out)


def _rtf_control(text: str, index: int):
    """Handle one ``\\...`` control word/symbol; return ``(new_index, text)``."""
    length = len(text)
    index += 1
    if index >= length:
        return index, ""
    char = text[index]
    if char.isalpha():
        end = index
        while end < length and text[end].isalpha():
            end += 1
        word = text[index:end]
        cursor = end
        sign = ""
        if cursor < length and text[cursor] == "-":
            sign, cursor = "-", cursor + 1
        start = cursor
        while cursor < length and text[cursor].isdigit():
            cursor += 1
        number = text[start:cursor]
        if cursor < length and text[cursor] == " ":
            cursor += 1
        if word == "u" and number:
            try:
                code = int(sign + number)
            except ValueError:
                return cursor, ""
            if code < 0:
                code += 65536
            # Skip the single fallback character RTF places after \uN.
            if cursor < length and text[cursor] == "?":
                cursor += 1
            return cursor, chr(code)
        return cursor, _RTF_SPECIAL.get(word, "")
    if char == "'":                         # \'hh : one byte in the code page
        pair = text[index + 1:index + 3]
        try:
            return index + 3, bytes([int(pair, 16)]).decode("cp1252")
        except (ValueError, UnicodeDecodeError):
            return index + 3, ""
    if char in "\\{}":
        return index + 1, char
    if char == "~":
        return index + 1, "\u00a0"
    if char == "_":
        return index + 1, "-"
    if char == "*":
        return index + 1, ""
    return index + 1, ""


# ---------------------------------------------------------------------------
# Legacy DOC
# ---------------------------------------------------------------------------
def doc_text(path: Path) -> str:
    """Legacy ``.doc``: use antiword / catdoc / LibreOffice when installed.

    When no converter is available the file is reported loudly and skipped - it
    is never silently dropped as an empty document.
    """
    for tool in ("antiword", "catdoc"):
        executable = shutil.which(tool)
        if not executable:
            continue
        output = convert.run_command([executable, str(path)])
        if output is not None:
            logger.info(f"Extracted legacy .doc {path.name} with {tool}")
            return output
    soffice = convert.find_soffice()
    if soffice:
        output = convert.soffice_text(path, soffice)
        if output is not None:
            logger.info(f"Extracted legacy .doc {path.name} with LibreOffice")
            return output
    logger.warning(f"No converter available for legacy .doc {path.name}; the file is "
                   f"skipped. Install antiword, catdoc or LibreOffice to read it.")
    return ""


def extract_word(path: Path) -> List[ExtractionResult]:
    """Route a Word-family file to its reader, always returning one unit."""
    suffix = path.suffix.lower()
    try:
        if suffix == ".docx":
            raw = docx_text(path)
        elif suffix == ".odt":
            raw = odt_text(path)
        elif suffix == ".rtf":
            raw = rtf_text(path.read_bytes())
        elif suffix == ".doc":
            raw = doc_text(path)
        else:
            raw = ""
    except Exception as exc:
        logger.error(f"Failed to extract {path}: {exc}")
        raw = ""
    result = ExtractionResult(document=path.name, format="word")
    result.units.append(make_unit("page 1", 1, NATIVE, raw))
    return [result]


def _sniff_word(path: Path) -> bool:
    head = read_head(path, 16)
    if head.startswith(OLE_MAGIC):
        return True                      # legacy OLE container (.doc/.xls/.ppt)
    if head.lstrip().startswith(b"{\\rtf"):
        return True
    if head[:4] in ZIP_MAGIC:
        names = set(zip_entry_names(path))
        if "word/document.xml" in names:
            return True
        return odf.odf_mimetype(path) == odf.MIMETYPE_TEXT
    return False


register(Extractor(
    name="word",
    extensions=(".docx", ".doc", ".odt", ".rtf"),
    handler=extract_word,
    sniff=_sniff_word,
    description="Word processors (DOCX / DOC / ODT / RTF)",
))
