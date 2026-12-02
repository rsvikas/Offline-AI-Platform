"""Step 1C tests: chunking boundaries, heading carry-over, tiny-tail merging.

Hermetic: the real chunker runs on synthetic text, and the end-to-end cases use a
tiny fake embedder, so no model is ever loaded.

Run with:  python tests/test_step1c_chunking.py
"""
from __future__ import annotations

import os
import re
import sqlite3
import sys
from pathlib import Path

import numpy as np
import pytest

# Script form safety: never load the GGUF model outside pytest (conftest.py sets
# this for the test suite). Native units are skipped by Step 1B anyway.
os.environ.setdefault("ENABLE_LLM_ENRICHMENT", "false")

BACKEND = Path(__file__).resolve().parents[1]
REPO = BACKEND.parents[1]
KNOWLEDGE_DB = REPO / "tools" / "knowledge_db"

if str(KNOWLEDGE_DB) not in sys.path:
    sys.path.insert(0, str(KNOWLEDGE_DB))

import build_knowledge_db as builder  # noqa: E402
from extractors.base import ExtractionResult, NATIVE, make_unit  # noqa: E402

HEADING = "SECTION 12 POWERS OF THE COMPETENT AUTHORITY"


def _sentences(count: int, prefix: str = "Sentence") -> str:
    """``count`` complete sentences, each ending on a period."""
    return " ".join(f"{prefix} {i} explains the process in detail."
                    for i in range(1, count + 1))


# ---------------------------------------------------------------------------
# 1. Prose is cut at sentence boundaries, never mid-word
# ---------------------------------------------------------------------------
def test_prose_is_cut_at_sentence_boundaries_within_the_target():
    chunks = builder.chunk_text(_sentences(60), "doc.pdf", 1)

    assert len(chunks) > 1
    for chunk in chunks:
        assert len(chunk["content"]) <= builder.CHUNK_TARGET_CHARS
        assert chunk["content"].rstrip().endswith(".")     # a clean sentence end
        assert chunk["document_name"] == "doc.pdf"
        assert chunk["page_number"] == 1


def test_no_word_is_cut_in_half():
    text = _sentences(60)
    page_words = set(text.split())

    for chunk in builder.chunk_text(text, "doc.pdf", 1):
        assert set(chunk["content"].split()) <= page_words


def test_a_single_over_long_sentence_is_split_at_word_boundaries():
    sentence = " ".join(["word"] * 500) + "."

    chunks = builder.chunk_text(sentence, "doc.pdf", 1)

    assert len(chunks) > 1
    assert all(len(chunk["content"]) <= builder.CHUNK_TARGET_CHARS for chunk in chunks)
    for chunk in chunks:
        assert all(token in {"word", "word."} for token in chunk["content"].split())


def test_a_short_page_stays_a_single_chunk():
    chunks = builder.chunk_text(_sentences(4), "doc.pdf", 1)

    assert len(chunks) == 1
    assert chunks[0]["content"] == _sentences(4)


# ---------------------------------------------------------------------------
# 2. Tables and lists keep their rows intact
# ---------------------------------------------------------------------------
def test_a_table_that_fits_the_budget_stays_in_one_chunk():
    rows = [f"Item {i} | Description {i} | {i * 10}" for i in range(1, 6)]
    table = "\n".join(rows)

    chunks = builder.chunk_text(table, "doc.pdf", 1)

    assert len(chunks) == 1
    assert chunks[0]["content"].strip() == table


def test_an_oversized_table_is_split_only_at_row_boundaries():
    rows = [f"Row {i} | value {i} | {i}" for i in range(1, 121)]
    table = "\n".join(rows)

    chunks = builder.chunk_text(table, "doc.pdf", 1)

    assert len(chunks) > 1
    for chunk in chunks:
        assert len(chunk["content"]) <= builder.CHUNK_TARGET_CHARS
        for line in chunk["content"].splitlines():
            assert line in rows          # every line is a whole original row


def test_a_single_over_long_row_is_never_cut():
    # The neighbours are ordinary prose lines, so the long row stands alone; it
    # must still never be cut mid-row.
    long_row = " | ".join(str(i) for i in range(1, 800))
    rows = ["Header | Row", long_row, "Tail | Row"]

    chunks = builder.chunk_text("\n".join(rows), "doc.pdf", 1)

    assert len(long_row) > builder.CHUNK_TARGET_CHARS
    assert any(long_row in chunk["content"] for chunk in chunks)
    for chunk in chunks:
        for line in chunk["content"].splitlines():
            assert line in rows          # no fragment of the long row exists


def test_an_oversized_table_keeps_a_long_row_intact():
    long_row = "9 | " + " | ".join(str(i) for i in range(1, 800))
    rows = ["1 | Header | 2", long_row, "3 | Tail | 4"]

    chunks = builder.chunk_text("\n".join(rows), "doc.pdf", 1)

    assert len(long_row) > builder.CHUNK_TARGET_CHARS
    assert any(long_row in chunk["content"] for chunk in chunks)
    for chunk in chunks:
        for line in chunk["content"].splitlines():
            assert line in rows


# ---------------------------------------------------------------------------
# 3. Headings: generic detection, carry-over, and no body rewriting
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("title", [
    "SECTION 12 POWERS OF THE COMPETENT AUTHORITY",
    "CHAPTER VI",
    "12. Rain Water Harvesting",
    "ANNEXURE-C 1. TITLE",
])
def test_real_titles_are_headings(title):
    assert builder._looks_like_heading(title) is True


@pytest.mark.parametrize("line", [
    "(2) The permission holder shall ensure provision of the required parking space.",
    "28. Power to make rules.-(1) A State Bar Council may make rules to carry out",
    "3. Appended to Schedule- VII, VIHL, IX and X: The following shall be appended",
    "The application must be filed before the due date.",
    "Quarterly revenue grew by twelve percent this year.",
])
def test_clause_sentences_and_prose_are_not_headings(line):
    assert builder._looks_like_heading(line) is False


def test_the_carried_heading_counts_towards_the_chunk_budget():
    chunks = builder.chunk_text(f"{HEADING}\n{_sentences(60)}", "doc.pdf", 1)

    assert chunks[0]["content"].startswith(HEADING)
    for chunk in chunks:
        assert len(chunk["content"]) <= builder.CHUNK_TARGET_CHARS


def test_the_active_heading_is_carried_across_pages():
    state = builder._new_heading_state()

    chunks = builder.chunk_text(f"{HEADING}\n{_sentences(40)}", "doc.pdf", 1, state)
    chunks += builder.chunk_text(_sentences(40, prefix="More sentence"), "doc.pdf", 2, state)

    assert chunks[0]["content"].startswith(HEADING)
    on_page_two = [chunk for chunk in chunks if chunk["page_number"] == 2]
    assert on_page_two
    assert all(chunk["content"].startswith(HEADING) for chunk in on_page_two)


def test_the_body_text_is_never_rewritten_or_summarised():
    body = _sentences(40)

    chunks = builder.chunk_text(f"{HEADING}\n{body}", "doc.pdf", 1)

    for sentence in re.findall(r"Sentence \d+ explains the process in detail\.", body):
        assert any(sentence in chunk["content"] for chunk in chunks)


def test_a_heading_break_does_not_emit_a_heading_only_chunk():
    # A heading with no body of its own must not become a chunk on its own.
    page = f"{HEADING}\n\n{_sentences(3)}"

    chunks = builder.chunk_text(page, "doc.pdf", 1)

    assert len(chunks) == 1
    assert chunks[0]["content"].startswith(HEADING)


# ---------------------------------------------------------------------------
# 4. Tiny fragments are folded into a neighbour, never indexed alone
# ---------------------------------------------------------------------------
def test_merge_small_chunks_folds_a_trailing_fragment_back():
    chunks = [
        {"document_name": "d.pdf", "page_number": 1, "content": "A" * 120},
        {"document_name": "d.pdf", "page_number": 2, "content": "short tail"},
    ]

    merged = builder._merge_small_chunks(chunks)

    assert len(merged) == 1
    assert merged[0]["document_name"] == "d.pdf"
    assert merged[0]["page_number"] == 1        # the predecessor's page
    assert merged[0]["content"].endswith("short tail")


def test_merge_small_chunks_folds_a_leading_fragment_forward():
    chunks = [
        {"document_name": "d.pdf", "page_number": 1, "content": "short head"},
        {"document_name": "d.pdf", "page_number": 2, "content": "B" * 120},
    ]

    merged = builder._merge_small_chunks(chunks)

    assert len(merged) == 1
    assert merged[0]["page_number"] == 2        # the dominant chunk's page
    assert merged[0]["content"].startswith("short head")


def test_merge_small_chunks_keeps_a_lone_fragment_and_its_metadata():
    merged = builder._merge_small_chunks(
        [{"document_name": "tiny.pdf", "page_number": 3, "content": "tiny"}]
    )

    assert len(merged) == 1
    assert merged[0]["content"] == "tiny"
    assert merged[0]["document_name"] == "tiny.pdf"
    assert merged[0]["page_number"] == 3


def test_merge_small_chunks_does_not_mutate_its_input():
    chunks = [
        {"document_name": "d.pdf", "page_number": 1, "content": "A" * 120},
        {"document_name": "d.pdf", "page_number": 2, "content": "tail"},
    ]

    builder._merge_small_chunks(chunks)

    assert len(chunks) == 2
    assert chunks[0]["content"] == "A" * 120


# ---------------------------------------------------------------------------
# 5. End to end: the chunk rows in knowledge.db
# ---------------------------------------------------------------------------
class _FakeEmbedder:
    """Deterministic stand-in for the sentence-transformers model."""

    def encode(self, texts, show_progress_bar=False):
        return np.zeros((len(list(texts)), 384), dtype="float32")


def _document(name: str, pages) -> ExtractionResult:
    """A synthetic document whose units are natively extracted pages."""
    result = ExtractionResult(document=name, format="pdf")
    for index, text in enumerate(pages, start=1):
        result.units.append(make_unit(f"page {index}", index, NATIVE, text))
    return result


def _build(tmp_path, monkeypatch, documents):
    """Build a database from ``documents`` and return ``(summary, chunk rows)``."""
    source = tmp_path / "source"
    source.mkdir(parents=True, exist_ok=True)
    (source / "input.pdf").write_bytes(b"%PDF-1.4 fake")
    monkeypatch.setattr(builder, "_extract_documents", lambda _path: documents)

    summary = builder.build_database(
        source, tmp_path / "output" / "knowledge.db",
        model=_FakeEmbedder(), on_log=lambda _message: None,
    )
    connection = sqlite3.connect(summary["database_path"])
    try:
        rows = connection.execute(
            "SELECT document_name, page_number, content FROM chunks ORDER BY rowId"
        ).fetchall()
    finally:
        connection.close()
    return summary, rows


def test_chunk_rows_keep_document_and_page_metadata(tmp_path, monkeypatch):
    documents = [_document("manual.pdf", [_sentences(60), _sentences(60, prefix="Second")])]

    summary, rows = _build(tmp_path, monkeypatch, documents)

    assert rows
    assert summary["documents"] == 1
    assert all(name == "manual.pdf" for name, _page, _content in rows)
    assert {page for _name, page, _content in rows} == {1, 2}


def test_indexed_chunks_respect_the_target_and_sentence_boundaries(tmp_path, monkeypatch):
    documents = [_document("manual.pdf", [_sentences(80)])]

    _summary, rows = _build(tmp_path, monkeypatch, documents)

    page_words = set(_sentences(80).split())
    assert len(rows) > 1
    for _name, _page, content in rows:
        # A tiny-tail fold can add at most one sub-100-char fragment.
        assert len(content) <= builder.CHUNK_TARGET_CHARS + builder.MIN_TAIL_CHARS
        assert set(content.split()) <= page_words
        assert content.rstrip().endswith(".")


def test_no_indexed_chunk_is_an_orphan_micro_chunk(tmp_path, monkeypatch):
    documents = [_document("mix.pdf", [_sentences(60), "The end."])]

    _summary, rows = _build(tmp_path, monkeypatch, documents)

    assert rows
    assert all(len(content) >= builder.MIN_TAIL_CHARS for _name, _page, content in rows)
    assert any("The end." in content for _name, _page, content in rows)


def test_chunks_never_cross_document_boundaries(tmp_path, monkeypatch):
    documents = [
        _document("one.pdf", ["Alpha short body."]),
        _document("two.pdf", ["Beta short body."]),
    ]

    summary, rows = _build(tmp_path, monkeypatch, documents)

    assert summary["documents"] == 2
    for _name, _page, content in rows:
        assert ("Alpha" in content) != ("Beta" in content)


def test_the_active_heading_does_not_leak_between_documents(tmp_path, monkeypatch):
    documents = [
        _document("one.pdf", [f"{HEADING}\n{_sentences(30)}"]),
        _document("two.pdf", [_sentences(30, prefix="Other")]),
    ]

    _summary, rows = _build(tmp_path, monkeypatch, documents)

    second = [content for name, _page, content in rows if name == "two.pdf"]
    assert second
    assert all(HEADING not in content for content in second)


def main() -> int:
    """Script form (``python tests/test_step1c_chunking.py``)."""
    return int(pytest.main([str(Path(__file__).resolve()), "-q"]))


if __name__ == "__main__":
    raise SystemExit(main())
