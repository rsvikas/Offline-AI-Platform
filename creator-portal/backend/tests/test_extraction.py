"""Extraction tests for the ingestion gate (``tools/knowledge_db/extractors``).

Hermetic by default: sample files for every stdlib-readable format are generated
in a temporary directory, so no network, model or binary is needed. The heavy
formats (PDF / DOCX / image OCR) are exercised only when their libraries are
importable (``pytest.importorskip``). The ``--extract-only`` CLI mode is run in a
subprocess so the audit trail is verified end to end.

Run with:  python tests/test_extraction.py
"""
from __future__ import annotations

import json
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
REPO = BACKEND.parents[1]
KNOWLEDGE_DB = REPO / "tools" / "knowledge_db"
BUILDER_PATH = KNOWLEDGE_DB / "build_knowledge_db.py"
ASSETS_DB = REPO / "app" / "src" / "main" / "assets" / "databases" / "knowledge.db"

if str(KNOWLEDGE_DB) not in sys.path:
    sys.path.insert(0, str(KNOWLEDGE_DB))

import extractors  # noqa: E402  (the registry under test)

# The exact extension set Step 1A must support.
EXPECTED_EXTENSIONS = {
    ".pdf", ".docx", ".doc", ".odt", ".rtf", ".txt", ".md",
    ".xlsx", ".xls", ".csv", ".ods", ".pptx", ".ppt", ".odp",
    ".jpg", ".jpeg", ".png", ".tiff", ".webp", ".bmp", ".heic",
    ".html", ".htm", ".zip",
}

AUDIT_FIELDS = {"document", "unit", "source", "raw_text"}


def _write_zip(path, members):
    """Write a ZIP with the given ``{name: text}`` members."""
    with zipfile.ZipFile(path, "w") as archive:
        for name, content in members.items():
            archive.writestr(name, content)


# --- OpenDocument samples --------------------------------------------------
ODT_XML = """<?xml version="1.0" encoding="UTF-8"?>
<office:document-content
    xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0"
    xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0"
    xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0">
  <office:body><office:text>
    <text:h>Annual Report</text:h>
    <text:p>First paragraph body.</text:p>
    <table:table table:name="T1">
      <table:table-row>
        <table:table-cell><text:p>Head A</text:p></table:table-cell>
        <table:table-cell><text:p>Head B</text:p></table:table-cell>
      </table:table-row>
      <table:table-row>
        <table:table-cell><text:p>alpha</text:p></table:table-cell>
        <table:table-cell><text:p>beta</text:p></table:table-cell>
      </table:table-row>
    </table:table>
  </office:text></office:body>
</office:document-content>"""

ODS_XML = """<?xml version="1.0" encoding="UTF-8"?>
<office:document-content
    xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0"
    xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0"
    xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0">
  <office:body><office:spreadsheet>
    <table:table table:name="Budget">
      <table:table-row>
        <table:table-cell><text:p>Item</text:p></table:table-cell>
        <table:table-cell><text:p>Cost</text:p></table:table-cell>
      </table:table-row>
      <table:table-row>
        <table:table-cell><text:p>Rent</text:p></table:table-cell>
        <table:table-cell><text:p>100</text:p></table:table-cell>
      </table:table-row>
    </table:table>
  </office:spreadsheet></office:body>
</office:document-content>"""

ODP_XML = """<?xml version="1.0" encoding="UTF-8"?>
<office:document-content
    xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0"
    xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0"
    xmlns:draw="urn:oasis:names:tc:opendocument:xmlns:drawing:1.0">
  <office:body><office:presentation>
    <draw:page draw:name="Intro">
      <text:p>Welcome slide</text:p>
      <text:p>Agenda item one</text:p>
    </draw:page>
  </office:presentation></office:body>
</office:document-content>"""

RTF_DOC = (r"{\rtf1\ansi\deff0{\fonttbl{\f0 Arial;}}\f0\fs20 "
           r"Hello \b World\b0\par Second \'e9 line.}")


# --- OOXML samples ---------------------------------------------------------
XLSX_WORKBOOK = """<?xml version="1.0"?>
<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
  <sheets><sheet name="Data" sheetId="1"/></sheets>
</workbook>"""

XLSX_SHARED = """<?xml version="1.0"?>
<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
  <si><t>Name</t></si><si><t>Qty</t></si><si><t>Widget</t></si>
</sst>"""

XLSX_SHEET = """<?xml version="1.0"?>
<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
  <sheetData>
    <row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c></row>
    <row r="2"><c r="A2" t="s"><v>2</v></c><c r="B2"><v>7</v></c></row>
  </sheetData>
</worksheet>"""

PPTX_PRESENTATION = """<?xml version="1.0"?>
<p:presentation xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"/>"""

PPTX_SLIDE = """<?xml version="1.0"?>
<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"
       xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">
  <p:cSld><p:spTree>
    <p:sp><p:txBody>
      <a:p><a:r><a:t>Quarterly Review</a:t></a:r></a:p>
      <a:p><a:r><a:t>Revenue up 10%</a:t></a:r></a:p>
    </p:txBody></p:sp>
    <a:tbl>
      <a:tr>
        <a:tc><a:txBody><a:p><a:r><a:t>Region</a:t></a:r></a:p></a:txBody></a:tc>
        <a:tc><a:txBody><a:p><a:r><a:t>Sales</a:t></a:r></a:p></a:txBody></a:tc>
      </a:tr>
    </a:tbl>
  </p:spTree></p:cSld>
</p:sld>"""

PPTX_NOTES = """<?xml version="1.0"?>
<p:notes xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"
         xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">
  <p:cSld><p:spTree>
    <p:sp><p:txBody><a:p><a:r><a:t>Remember the Q3 caveat.</a:t></a:r></a:p></p:txBody></p:sp>
  </p:spTree></p:cSld>
</p:notes>"""


def _write_odf(path, mimetype, body_xml):
    _write_zip(path, {"mimetype": mimetype, "content.xml": body_xml})


def _write_xlsx(path):
    _write_zip(path, {
        "xl/workbook.xml": XLSX_WORKBOOK,
        "xl/sharedStrings.xml": XLSX_SHARED,
        "xl/worksheets/sheet1.xml": XLSX_SHEET,
    })


def _write_pptx(path):
    _write_zip(path, {
        "ppt/presentation.xml": PPTX_PRESENTATION,
        "ppt/slides/slide1.xml": PPTX_SLIDE,
        "ppt/notesSlides/notesSlide1.xml": PPTX_NOTES,
    })


def _sample_tree(root: Path) -> Path:
    """Create one sample per stdlib-readable format and return the source dir."""
    source = root / "source"
    source.mkdir(parents=True, exist_ok=True)
    (source / "handbook.txt").write_text("Page one body text.\n", encoding="utf-8")
    (source / "guide.md").write_text("# Overview\n\nSome markdown body.\n", encoding="utf-8")
    (source / "page.html").write_text(
        "<html><head><title>t</title></head><body><h1>Heading One</h1>"
        "<p>Intro text.</p><table><tr><td>A</td><td>B</td></tr></table>"
        "<script>ignoreMe()</script></body></html>", encoding="utf-8")
    (source / "table.csv").write_text("Name,Qty\nWidget,7\n", encoding="utf-8")
    (source / "letter.rtf").write_text(RTF_DOC, encoding="utf-8")
    _write_odf(source / "notes.odt",
               "application/vnd.oasis.opendocument.text", ODT_XML)
    _write_odf(source / "budget.ods",
               "application/vnd.oasis.opendocument.spreadsheet", ODS_XML)
    _write_odf(source / "deck.odp",
               "application/vnd.oasis.opendocument.presentation", ODP_XML)
    _write_xlsx(source / "book.xlsx")
    _write_pptx(source / "talk.pptx")
    _write_zip(source / "bundle.zip", {
        "docs/report.txt": "Report body inside the archive.\n",
        "notes/readme.md": "Read me inside the archive.\n",
        "__MACOSX/._report.txt": "macos metadata",
        "../escape.txt": "must never be extracted",
    })
    # An unsupported extension must be ignored (JSON/EPUB are out of scope here).
    (source / "extra.json").write_text('{"a": 1}', encoding="utf-8")
    return source


# ---------------------------------------------------------------------------
# 1. Registry + format detection
# ---------------------------------------------------------------------------
def test_registry_covers_exactly_the_required_extensions():
    assert extractors.SUPPORTED_EXTENSIONS == EXPECTED_EXTENSIONS


def test_config_allowed_extensions_are_aligned(monkeypatch):
    from app import config

    default = {ext.strip().lower() for ext in config.DEFAULT_ALLOWED_EXTENSIONS.split(",")
               if ext.strip()}
    assert default == extractors.SUPPORTED_EXTENSIONS

    # A freshly built Settings (no env override) must expose the same set.
    monkeypatch.delenv("ALLOWED_EXTENSIONS", raising=False)
    assert config.Settings().allowed_extensions == extractors.SUPPORTED_EXTENSIONS


@pytest.mark.parametrize("extension,family", [
    (".pdf", "pdf"), (".docx", "word"), (".doc", "word"), (".odt", "word"),
    (".rtf", "word"), (".txt", "text"), (".md", "text"), (".xlsx", "spreadsheet"),
    (".xls", "spreadsheet"), (".csv", "spreadsheet"), (".ods", "spreadsheet"),
    (".pptx", "presentation"), (".ppt", "presentation"), (".odp", "presentation"),
    (".jpg", "image"), (".jpeg", "image"), (".png", "image"), (".tiff", "image"),
    (".webp", "image"), (".bmp", "image"), (".heic", "image"),
    (".html", "html"), (".htm", "html"), (".zip", "archive"),
])
def test_detect_by_extension(extension, family):
    assert extractors.detect_format(f"sample{extension}") == family


def test_detect_by_content_sniffing(tmp_path):
    pdf = tmp_path / "mystery_pdf"
    pdf.write_bytes(b"%PDF-1.7\n%stuff")
    assert extractors.detect_format(pdf) == "pdf"

    docx = tmp_path / "mystery_docx"
    _write_zip(docx, {"word/document.xml": "<w:document/>"})
    assert extractors.detect_format(docx) == "word"

    plain = tmp_path / "mystery_text"
    plain.write_text("just some plain text\n", encoding="utf-8")
    assert extractors.detect_format(plain) == "text"

    archive = tmp_path / "mystery_zip"
    _write_zip(archive, {"a.txt": "hello"})
    assert extractors.detect_format(archive) == "archive"


def test_unknown_binary_is_unsupported(tmp_path):
    blob = tmp_path / "blob.bin"
    blob.write_bytes(b"\x00\x01\x02\x03")
    with pytest.raises(extractors.UnsupportedFormat):
        extractors.extract_all(blob)


# ---------------------------------------------------------------------------
# 2. Per-format extraction
# ---------------------------------------------------------------------------
def _extract_one(path):
    """Extract a single-document file and return its result."""
    results = extractors.extract_all(path)
    assert len(results) == 1, results
    return results[0]


def test_txt_extraction(tmp_path):
    path = tmp_path / "a.txt"
    path.write_text("Hello world.\n", encoding="utf-8")
    result = _extract_one(path)
    assert result.document == "a.txt"
    assert result.page_count == 1
    assert result.units[0].unit == "page 1"
    assert result.units[0].source == "native"
    # raw_text is captured verbatim (only the platform newline may differ).
    assert result.units[0].raw_text.replace("\r\n", "\n") == "Hello world.\n"
    assert "Hello world." in result.text()


def test_markdown_headings_are_unwrapped(tmp_path):
    path = tmp_path / "a.md"
    path.write_text("# Overview\n\nBody text.\n", encoding="utf-8")
    text = _extract_one(path).text()
    assert "Overview" in text
    assert "#" not in text


def test_html_keeps_headings_and_tables_and_drops_scripts(tmp_path):
    path = tmp_path / "a.html"
    path.write_text("<html><body><h1>Title One</h1><p>Body.</p>"
                    "<table><tr><td>A</td><td>B</td></tr></table>"
                    "<script>evil()</script></body></html>", encoding="utf-8")
    text = _extract_one(path).text()
    assert "Title One" in text
    assert "A | B" in text
    assert "evil" not in text


def test_csv_extraction(tmp_path):
    path = tmp_path / "a.csv"
    path.write_text("Name,Qty\nWidget,7\n", encoding="utf-8")
    result = _extract_one(path)
    assert result.units[0].unit.startswith("sheet 1")
    assert "Name | Qty" in result.text()
    assert "Widget | 7" in result.text()


def test_rtf_extraction(tmp_path):
    path = tmp_path / "a.rtf"
    path.write_text(RTF_DOC, encoding="utf-8")
    text = _extract_one(path).text()
    assert "Hello World" in text
    assert "Second" in text and "\u00e9" in text
    assert "Arial" not in text          # the font table is skipped


def test_odt_extraction(tmp_path):
    path = tmp_path / "a.odt"
    _write_odf(path, "application/vnd.oasis.opendocument.text", ODT_XML)
    text = _extract_one(path).text()
    assert "Annual Report" in text
    assert "First paragraph body." in text
    assert "Head A | Head B" in text
    assert "alpha | beta" in text


def test_ods_extraction(tmp_path):
    path = tmp_path / "a.ods"
    _write_odf(path, "application/vnd.oasis.opendocument.spreadsheet", ODS_XML)
    result = _extract_one(path)
    assert result.units[0].unit == "sheet 1: Budget"
    assert "Item | Cost" in result.text()
    assert "Rent | 100" in result.text()


def test_odp_extraction(tmp_path):
    path = tmp_path / "a.odp"
    _write_odf(path, "application/vnd.oasis.opendocument.presentation", ODP_XML)
    result = _extract_one(path)
    assert result.units[0].unit == "slide 1"
    assert "Welcome slide" in result.text()


def test_xlsx_extraction(tmp_path):
    path = tmp_path / "a.xlsx"
    _write_xlsx(path)
    result = _extract_one(path)
    assert result.units[0].unit == "sheet 1: Data"
    assert "Name | Qty" in result.text()
    assert "Widget | 7" in result.text()


def test_pptx_extraction_includes_tables_and_notes(tmp_path):
    path = tmp_path / "a.pptx"
    _write_pptx(path)
    result = _extract_one(path)
    assert result.units[0].unit == "slide 1"
    text = result.text()
    assert "Quarterly Review" in text
    assert "Revenue up 10%" in text
    assert "Region | Sales" in text
    assert "Remember the Q3 caveat." in text


# ---------------------------------------------------------------------------
# 3. Encoding fix (mojibake): numbers / codes / names must survive
# ---------------------------------------------------------------------------
def test_mojibake_is_repaired():
    from extractors.textutil import fix_mojibake
    assert fix_mojibake("ΓÇ£quotedΓÇ¥ and ΓÇª end") == "\u201cquoted\u201d and \u2026 end"
    assert fix_mojibake("â€™") == "\u2019"
    assert fix_mojibake("Ã©") == "\u00e9"


def test_mojibake_fix_leaves_clean_text_and_codes_alone():
    from extractors.textutil import fix_mojibake
    clean = "Reference 12/2024, code AB-19, name Fran\u00e7ois."
    assert fix_mojibake(clean) == clean
    assert fix_mojibake("") == ""
    # Digits and identifiers survive even next to mojibake.
    assert "12/2024" in fix_mojibake("Ref 12/2024 ΓÇª")


def test_mojibake_fix_is_applied_during_extraction(tmp_path):
    path = tmp_path / "a.txt"
    path.write_text("Section 5 ΓÇª see ΓÇ£Annex AΓÇ¥.", encoding="utf-8")
    unit = _extract_one(path).units[0]
    assert unit.raw_text == "Section 5 ΓÇª see ΓÇ£Annex AΓÇ¥."   # raw kept verbatim
    assert "\u2026" in unit.text and "\u201c" in unit.text and "\u201d" in unit.text
    assert "Section 5" in unit.text


# ---------------------------------------------------------------------------
# 4. ZIP: recursion, traversal guard, metadata filtering
# ---------------------------------------------------------------------------
def test_safe_members_rejects_traversal_and_metadata(tmp_path):
    from extractors.archive import _safe_members
    path = tmp_path / "a.zip"
    _write_zip(path, {
        "keep.txt": "x",
        "../up.txt": "x",
        "/abs.txt": "x",
        "__MACOSX/._keep.txt": "x",
        ".DS_Store": "x",
        "noext": "x",
    })
    with zipfile.ZipFile(path) as archive:
        names = sorted(relative for _, relative in _safe_members(archive))
    assert names == ["keep.txt"]


def test_zip_extracts_every_supported_member(tmp_path):
    path = tmp_path / "bundle.zip"
    _write_zip(path, {
        "docs/report.txt": "Report body.",
        "notes/readme.md": "Read me.",
        "__MACOSX/._report.txt": "metadata",
        ".hidden": "hidden",
        "picture.xyz": "unsupported",
    })
    results = extractors.extract_all(path)
    assert sorted(result.document for result in results) == ["readme.md", "report.txt"]


def test_zip_path_traversal_is_blocked(tmp_path):
    path = tmp_path / "evil.zip"
    _write_zip(path, {"../escape.txt": "should not appear", "ok.txt": "fine"})
    results = extractors.extract_all(path)
    assert [result.document for result in results] == ["ok.txt"]
    assert all("should not appear" not in result.text() for result in results)


def test_nested_zip_recurses(tmp_path):
    inner = tmp_path / "inner.zip"
    _write_zip(inner, {"deep.txt": "nested content"})
    outer = tmp_path / "outer.zip"
    with zipfile.ZipFile(outer, "w") as archive:
        archive.writestr("inner.zip", inner.read_bytes())
    results = extractors.extract_all(outer)
    assert [result.document for result in results] == ["deep.txt"]
    assert "nested content" in results[0].text()


# ---------------------------------------------------------------------------
# 5. Heavy formats (PDF / DOCX) generated in a clean subprocess
# ---------------------------------------------------------------------------
# ``tests/test_builder_cli.py`` registers bare module stubs in ``sys.modules``
# and overwrites attributes on the real modules (``docx.Document`` and friends),
# so the heavy libraries are only trustworthy in a fresh interpreter. The samples
# are therefore generated (and later extracted) in a subprocess.
_HEAVY_SAMPLE_SCRIPT = r'''
import sys
from pathlib import Path

source = Path(sys.argv[1])
made = []

try:
    import fitz
    document = fitz.open()
    page = document.new_page()
    page.insert_text((72, 72), "Native PDF text layer.")
    document.save(str(source / "report.pdf"))
    document.close()
    made.append("report.pdf")
except Exception:
    pass

try:
    import docx
    document = docx.Document()
    document.add_paragraph("First paragraph.")
    table = document.add_table(rows=1, cols=2)
    table.cell(0, 0).text = "Left"
    table.cell(0, 1).text = "Right"
    document.save(str(source / "doc.docx"))
    made.append("doc.docx")
except Exception:
    pass

print("\n".join(made))
'''


def _write_heavy_samples(source):
    """Create the PDF/DOCX samples in a subprocess; return the names created."""
    completed = subprocess.run([sys.executable, "-c", _HEAVY_SAMPLE_SCRIPT, str(source)],
                               capture_output=True, text=True)
    assert completed.returncode == 0, completed.stdout + completed.stderr
    return {name for name in completed.stdout.split() if name}


# ---------------------------------------------------------------------------
# 6. --extract-only end to end: audit trail + app asset untouched
# ---------------------------------------------------------------------------
def _run_extract_only(source, output):
    return subprocess.run(
        [sys.executable, str(BUILDER_PATH),
         "--source-dir", str(source), "--output-dir", str(output), "--extract-only"],
        capture_output=True, text=True, cwd=str(REPO),
    )


def test_extract_only_writes_audit_and_touches_nothing(tmp_path):
    source = _sample_tree(tmp_path)
    heavy = _write_heavy_samples(source)
    output = tmp_path / "output"
    assets_before = ASSETS_DB.stat().st_mtime_ns if ASSETS_DB.is_file() else None

    completed = _run_extract_only(source, output)
    assert completed.returncode == 0, completed.stdout + completed.stderr

    audit = output / "audit_extraction.json"
    assert audit.is_file(), (list(output.iterdir()) if output.exists() else "no output dir")
    records = json.loads(audit.read_text(encoding="utf-8"))
    assert isinstance(records, list) and records
    assert all(set(record) == AUDIT_FIELDS for record in records)
    assert all(record["source"] in {"native", "ocr", "mixed"} for record in records)
    assert all(isinstance(record["raw_text"], str) for record in records)

    documents = {record["document"] for record in records}
    expected = {"handbook.txt", "guide.md", "page.html", "table.csv", "letter.rtf",
                "notes.odt", "budget.ods", "deck.odp", "book.xlsx", "talk.pptx",
                "report.txt", "readme.md"} | heavy
    assert expected <= documents
    assert "extra.json" not in documents          # unsupported extension ignored

    units = {record["unit"] for record in records}
    assert "page 1" in units and "slide 1" in units
    assert any(unit.startswith("sheet 1") for unit in units)

    # Heavy formats, when the libraries were available to generate the samples.
    by_document = {}
    for record in records:
        by_document.setdefault(record["document"], []).append(record)
    if "report.pdf" in heavy:
        pdf_units = by_document["report.pdf"]
        assert [unit["unit"] for unit in pdf_units] == ["page 1"]
        assert pdf_units[0]["source"] in {"native", "mixed"}
        assert "Native PDF text layer." in pdf_units[0]["raw_text"]
    if "doc.docx" in heavy:
        docx_raw = " ".join(unit["raw_text"] for unit in by_document["doc.docx"])
        assert "First paragraph." in docx_raw
        assert "Left | Right" in docx_raw

    # extract-only never creates a database and never touches the app asset.
    assert not (output / "knowledge.db").exists()
    assets_after = ASSETS_DB.stat().st_mtime_ns if ASSETS_DB.is_file() else None
    assert assets_before == assets_after


def main() -> int:
    """Script form (``python tests/test_extraction.py``): run this module's tests."""
    return int(pytest.main([str(Path(__file__).resolve()), "-q"]))


if __name__ == "__main__":
    raise SystemExit(main())
