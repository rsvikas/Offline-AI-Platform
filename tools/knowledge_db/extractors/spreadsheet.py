"""Spreadsheet extractors: XLSX, legacy XLS, CSV and ODS.

Every sheet becomes its own unit (``sheet N: <name>``) so a citation points at
the sheet it came from. Each sheet's rows are emitted in order, one row per line
with cells joined by ``' | '`` and the header row first.

XLSX and ODS are read from their ZIP members with the stdlib (no third-party
dependency); legacy XLS uses ``xlrd`` when it is installed and otherwise reports
clearly that the file was skipped.
"""
from __future__ import annotations

import csv
import io
import logging
import zipfile
from pathlib import Path
from typing import List, Tuple

from . import odf, xmlutil
from .base import (Extractor, ExtractionResult, NATIVE, ZIP_MAGIC, make_unit,
                   read_head, register, zip_entry_names)
from .textutil import read_text

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# XLSX (stdlib zip + XML)
# ---------------------------------------------------------------------------
def _xlsx_shared_strings(archive) -> List[str]:
    if "xl/sharedStrings.xml" not in archive.namelist():
        return []
    root = xmlutil.parse(archive.read("xl/sharedStrings.xml"))
    strings = []
    for item in root:
        if xmlutil.local(item.tag) != "si":
            continue
        strings.append("".join(node.text or "" for node in item.iter()
                               if xmlutil.local(node.tag) == "t"))
    return strings


def _xlsx_cell_value(cell, shared: List[str]) -> str:
    """Resolve one ``<c>`` cell to text (shared string, inline string or value)."""
    cell_type = cell.get("t")
    for child in cell:
        name = xmlutil.local(child.tag)
        if name == "is":
            return "".join(node.text or "" for node in child.iter()
                           if xmlutil.local(node.tag) == "t")
        if name == "v":
            raw = child.text or ""
            if cell_type == "s":
                try:
                    return shared[int(raw)]
                except (ValueError, IndexError):
                    return raw
            return raw
    return ""


def _xlsx_sheet_lines(xml_bytes: bytes, shared: List[str]) -> List[str]:
    root = xmlutil.parse(xml_bytes)
    lines = []
    for row in root.iter():
        if xmlutil.local(row.tag) != "row":
            continue
        cells = [_xlsx_cell_value(cell, shared) for cell in row
                 if xmlutil.local(cell.tag) == "c"]
        while cells and not cells[-1].strip():
            cells.pop()
        if any(cell.strip() for cell in cells):
            lines.append(" | ".join(cells))
    return lines


def _xlsx_sheet_titles(archive) -> List[str]:
    if "xl/workbook.xml" not in archive.namelist():
        return []
    root = xmlutil.parse(archive.read("xl/workbook.xml"))
    return [element.get("name") or "" for element in root.iter()
            if xmlutil.local(element.tag) == "sheet"]


def xlsx_sheets(path: Path) -> List[Tuple[str, List[str]]]:
    """``[(sheet_name, lines)]`` for every worksheet, in workbook order."""
    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
        shared = _xlsx_shared_strings(archive)
        titles = _xlsx_sheet_titles(archive)
        members = sorted((name for name in names
                          if name.startswith("xl/worksheets/") and name.endswith(".xml")
                          and "/_rels/" not in name),
                         key=xmlutil.natural_key)
        sheets = []
        for index, member in enumerate(members):
            title = titles[index] if index < len(titles) and titles[index] else f"Sheet{index + 1}"
            sheets.append((title, _xlsx_sheet_lines(archive.read(member), shared)))
        return sheets


# ---------------------------------------------------------------------------
# ODS (stdlib zip + XML)
# ---------------------------------------------------------------------------
def ods_sheets(path: Path) -> List[Tuple[str, List[str]]]:
    """``[(sheet_name, lines)]`` for every ODS table, in document order."""
    with zipfile.ZipFile(path) as archive:
        if "content.xml" not in archive.namelist():
            logger.warning(f"ODS {path} has no content.xml")
            return []
        xml = archive.read("content.xml")
    root = xmlutil.parse(xml)
    blocks = odf.named_blocks(root, "table")
    return [(name or f"Sheet{index + 1}", lines)
            for index, (name, lines) in enumerate(blocks)]


# ---------------------------------------------------------------------------
# CSV
# ---------------------------------------------------------------------------
def csv_sheets(path: Path) -> List[Tuple[str, List[str]]]:
    """The whole CSV file as one sheet, delimiter auto-detected."""
    text = read_text(path)
    try:
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t|")
        reader = csv.reader(io.StringIO(text), dialect)
    except csv.Error:
        reader = csv.reader(io.StringIO(text))
    lines = []
    for row in reader:
        cells = [cell.strip() for cell in row]
        while cells and not cells[-1]:
            cells.pop()
        if any(cells):
            lines.append(" | ".join(cells))
    return [(path.stem, lines)]


# ---------------------------------------------------------------------------
# Legacy XLS
# ---------------------------------------------------------------------------
def xls_sheets(path: Path) -> List[Tuple[str, List[str]]]:
    """Legacy ``.xls`` via ``xlrd`` when installed, else a clear skip message."""
    try:
        import xlrd
    except Exception:
        logger.warning(f"xlrd is not installed; legacy .xls {path.name} is skipped. "
                       f"Install xlrd or re-save the workbook as .xlsx.")
        return []
    try:
        book = xlrd.open_workbook(str(path))
    except Exception as exc:
        logger.warning(f"Failed to open legacy .xls {path}: {exc}")
        return []
    sheets = []
    for sheet in book.sheets():
        lines = []
        for row_index in range(sheet.nrows):
            cells = [str(value).strip() for value in sheet.row_values(row_index)]
            while cells and not cells[-1]:
                cells.pop()
            if any(cells):
                lines.append(" | ".join(cells))
        sheets.append((sheet.name or "", lines))
    return sheets


def extract_spreadsheet(path: Path) -> List[ExtractionResult]:
    """Extract every sheet of a workbook as its own unit."""
    suffix = path.suffix.lower()
    try:
        if suffix == ".xlsx":
            sheets = xlsx_sheets(path)
        elif suffix == ".ods":
            sheets = ods_sheets(path)
        elif suffix == ".csv":
            sheets = csv_sheets(path)
        elif suffix == ".xls":
            sheets = xls_sheets(path)
        else:
            sheets = []
    except Exception as exc:
        logger.error(f"Failed to extract {path}: {exc}")
        sheets = []
    result = ExtractionResult(document=path.name, format="spreadsheet")
    for index, (title, lines) in enumerate(sheets, start=1):
        label = f"sheet {index}: {title}" if title else f"sheet {index}"
        result.units.append(make_unit(label, index, NATIVE, "\n".join(lines)))
    return [result]


def _sniff_spreadsheet(path: Path) -> bool:
    head = read_head(path, 16)
    if head[:4] in ZIP_MAGIC:
        names = set(zip_entry_names(path))
        if "xl/workbook.xml" in names:
            return True
        return odf.odf_mimetype(path) == odf.MIMETYPE_SPREADSHEET
    return False


register(Extractor(
    name="spreadsheet",
    extensions=(".xlsx", ".xls", ".csv", ".ods"),
    handler=extract_spreadsheet,
    sniff=_sniff_spreadsheet,
    description="Spreadsheets (XLSX / XLS / CSV / ODS)",
))
