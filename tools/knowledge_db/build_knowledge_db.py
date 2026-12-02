#!/usr/bin/env python3
"""Universal Knowledge Database Builder.

Builds app/src/main/assets/databases/knowledge.db EXACTLY matching the
Android Room schema (KnowledgeDatabase v2):

  documents   (id TEXT PK, name, page_count)
  chunks      (rowId INTEGER PK, id TEXT, document_id, document_name,
               page_number, content, token_count) + FK + index_chunks_document_id
  embeddings  (chunk_id TEXT PK, embedding BLOB)   <- 384-dim float32 vectors
  fts_chunks  USING fts4(content, tokenize=porter) <- docid == chunks.rowId

Room schema export: core/database/schemas/com.offlineai.platform.core.database.KnowledgeDatabase/2.json
Paths are anchored to this file's location, so it is 100% repeatable from any
working directory:

  python tools/knowledge_db/build_knowledge_db.py

Optional flags redirect the input and output:

  python tools/knowledge_db/build_knowledge_db.py \
      --source-dir <documents> --output-dir <output>

Extraction is delegated to the pluggable registry in
``tools/knowledge_db/extractors/`` (one module per format family). Two extra
flags support the ingestion gate:

  --extract-only    extract every supported format and write
                    ``<output-dir>/audit_extraction.json`` (raw text per unit),
                    with no embeddings, no database and no asset write
  --audit-json      explicit path for that audit file

:func:`build_database` is the reusable, **in-process** entry point. The creator
portal calls it inside its own worker process (Runtime-2) and hands it the
embedding model and the local GGUF backend it already holds, so ingestion,
enrichment and manifest inference all share one copy of each in RAM instead of
a child interpreter loading a second one.

Step 1B runs between extraction and chunking: an OCR or ``mixed`` unit whose text
looks unreliable (low tesseract confidence, or too many garbled tokens) is
cleaned one sentence at a time by that same in-process backend, with a fixed "fix
spelling only" prompt. Only sentences of up to 100 words are sent; a longer one
is skipped and kept verbatim, and one failed sentence never discards the whole
unit. The answer is accepted only when the Python safety checks pass (word count,
numeric tokens, character length). ``raw_text`` is never rewritten - the audit
gains ``cleaned_text``, ``cleanup_status`` and the per-unit
``applied_sentences`` / ``skipped_sentences`` / ``discarded_sentences`` counters.

Step 1C chunks that cleaned text with no hard-coded document, law, authority or
form name anywhere:

* prose is cut on clean sentence boundaries up to ``CHUNK_TARGET_CHARS`` (a
  prepended heading counts towards that budget) and never mid-word - only a
  single sentence longer than the target is split, and then at word/line
  boundaries;
* tables and lists stay together while they fit, and are split at row boundaries
  only - a row is never cut;
* the active heading is tracked generically across pages and prepended to later
  chunks under that section without rewriting the body, and numbered or
  parenthetical clause sentences and prose lines are never mistaken for headings;
* fragments shorter than ``MIN_TAIL_CHARS`` are folded into a neighbouring chunk,
  keeping ``document_name`` and page/slide/sheet metadata and strict per-document
  boundaries.

Without flags the legacy behaviour is preserved: build from ``pdf_source/`` and
publish to ``app/src/main/assets/databases/knowledge.db``. When ``--output-dir``
or ``--output-db`` is supplied the built database is written only to that
location and the Android app asset is left untouched.
"""
import argparse
import json
import logging
import os
import re
import shutil
import sqlite3
import sys
import time
import traceback
from pathlib import Path

# The pluggable, per-format extractor registry lives next to this script.
# Adding the script's directory to sys.path keeps ``import extractors`` working
# however the module is loaded (as a script, by path, or from a test harness).
_PACKAGE_DIR = Path(__file__).resolve().parent
if str(_PACKAGE_DIR) not in sys.path:
    sys.path.insert(0, str(_PACKAGE_DIR))

import extractors  # noqa: E402  (pluggable format registry + audit units)
from extractors import UnsupportedFormat  # noqa: E402
from extractors import spelling  # noqa: E402  (Step 1B spelling-only OCR cleanup)
# Re-exported for the audit/verification scripts (data/step1_*): the OCR
# toolchain discovery and the text helpers now live in the extractors package.
from extractors.ocr import (OCR_POPPLER_ENV, OCR_TESSERACT_ENV,  # noqa: E402,F401
                            OCR_TOOLS_DIR, ocr_path_entries, ocr_status)
from extractors.pdf import MIN_CHARS_FOR_OCR  # noqa: E402
from extractors.textutil import fix_mojibake, normalize_text  # noqa: E402,F401

# Configure logging for the standalone CLI only: when the creator portal imports
# this module in-process (Runtime-2) the portal's own logging configuration must
# win, and its root logger already has handlers.
if not logging.getLogger().handlers:
    logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)


class BuildError(RuntimeError):
    """A build could not complete.

    Raised instead of ``SystemExit`` so the in-process caller (the portal worker)
    can report a readable failure; :func:`main` turns it into a non-zero exit code.
    """


def _log_stage_failure(stage: str, context: str) -> str:
    """Log a failed build stage with its full stack trace; returns the text.

    The trace is part of the message (not ``exc_info``), so it reaches the portal's
    job log as one multi-line entry: the UI renders every frame verbatim. The
    caller always re-raises, so logging never changes the outcome.
    """
    text = f"STAGE FAILED [{stage}] {context}\n{traceback.format_exc().rstrip()}"
    logger.error(text)
    return text


class _LogForwarder(logging.Handler):
    """Forward this module's log records to a caller-supplied callback.

    Used as a context manager: the portal attaches one for the duration of an
    in-process build so the builder's own progress lines reach the job log.

    It is attached to the ``extractors`` package logger as well as to this
    module, because the per-page / per-engine detail (native text, Tesseract
    passes, PaddleOCR-VL slices, Step 1B spelling) is logged by
    ``extractors.ocr`` / ``.pdf`` / ``.spelling``. Those child loggers propagate
    to the package logger, so one handler is enough - and a multi-line entry
    (such as a stack trace) is forwarded whole, exactly as ``getMessage()``
    returns it.
    """

    #: The package whose child loggers are forwarded alongside this module.
    EXTRACTORS_LOGGER = "extractors"

    def __init__(self, callback):
        super().__init__(level=logging.INFO)
        self._callback = callback
        self._targets = []
        self._previous_levels = []

    def emit(self, record):
        try:
            self._callback(record.getMessage())
        except Exception:  # pragma: no cover - a broken callback must not fail a build
            pass

    def __enter__(self):
        self._targets = [logger, logging.getLogger(self.EXTRACTORS_LOGGER)]
        self._previous_levels = []
        for target in self._targets:
            self._previous_levels.append((target, target.level))
            # The per-page / per-engine detail is logged at INFO. While a job log
            # is attached the builder guarantees those records are not filtered
            # out by a stricter level in the hosting process (uvicorn may raise
            # the root level after app.main configured it); the level is restored
            # as soon as the build ends.
            if target.getEffectiveLevel() > logging.INFO:
                target.setLevel(logging.INFO)
            target.addHandler(self)
        return self

    def __exit__(self, *_exc):
        for target, level in self._previous_levels:
            target.removeHandler(self)
            target.setLevel(level)
        self._targets = []
        self._previous_levels = []
        return False

# ---------------------------------------------------------------------------
# !!! EMBEDDING MODEL LOCK — NEVER CHANGE THIS MODEL !!!
# The Android app (OnDeviceEmbedder.kt) loads sentence-transformers/
# all-MiniLM-L6-v2 and the `embeddings` table stores exactly 384-dim
# float32 vectors. Changing this model invalidates EVERY stored vector and
# silently breaks vector search. If you must change it: re-embed the whole
# database AND update OnDeviceEmbedder.kt, then re-verify the cosine pipeline.
# ---------------------------------------------------------------------------
MODEL_NAME = "sentence-transformers/all-MiniLM-L6-v2"
EXPECTED_EMBEDDING_DIM = 384

# ---------------------------------------------------------------------------
# ROOM SCHEMA LOCK (KnowledgeDatabase v2 — see
# core/database/schemas/.../2.json). These DDL strings are what Room exports;
# changing them breaks the "Pre-packaged database has an invalid schema"
# validation on the device. Bump ROOM_VERSION together with the Android
# @Database(version = ...) and re-export the schema JSON.
# ---------------------------------------------------------------------------
ROOM_VERSION = 2
SQL_DOCUMENTS = ("CREATE TABLE IF NOT EXISTS documents (id TEXT NOT NULL, name TEXT NOT NULL, "
                 "page_count INTEGER NOT NULL, PRIMARY KEY(id))")
SQL_CHUNKS = ("CREATE TABLE IF NOT EXISTS chunks (rowId INTEGER NOT NULL, id TEXT NOT NULL, "
              "document_id TEXT NOT NULL, document_name TEXT NOT NULL, page_number INTEGER NOT NULL, "
              "content TEXT NOT NULL, token_count INTEGER NOT NULL, PRIMARY KEY(rowId), "
              "FOREIGN KEY(document_id) REFERENCES documents(id) ON UPDATE NO ACTION ON DELETE CASCADE)")
SQL_INDEX_CHUNKS = "CREATE INDEX IF NOT EXISTS index_chunks_document_id ON chunks(document_id)"
SQL_EMBEDDINGS = ("CREATE TABLE IF NOT EXISTS embeddings (chunk_id TEXT NOT NULL, "
                  "embedding BLOB NOT NULL, PRIMARY KEY(chunk_id))")
# EXACT SQL required by the Android FTS4 queries (FTS4 rowid == chunks.rowId)
SQL_FTS4 = "CREATE VIRTUAL TABLE IF NOT EXISTS fts_chunks USING fts4(content, tokenize=porter)"

DB_NAME = "knowledge.db"
ROOT = Path(__file__).resolve().parents[2]
SOURCE_DIR = ROOT / "pdf_source"
ASSETS_DIR = ROOT / "app" / "src" / "main" / "assets" / "databases"
DB_PATH = ROOT / DB_NAME          # working copy, rebuilt from scratch every run
FINAL_DB = ASSETS_DIR / DB_NAME   # the file the Android app reads via createFromAsset

# --- Step 1C: sentence-aware chunking ---------------------------------------
# Chunks are accumulated from whole sentences, so a cut never lands inside a word
# or a sentence; only a single sentence longer than CHUNK_TARGET_CHARS is split,
# and then at word boundaries. Tables and lists are grouped at row boundaries and
# a row is never cut. Overlap is whole trailing sentences.
CHUNK_TARGET_CHARS = 1500        # soft per-chunk target, prepended heading included
CHUNK_OVERLAP_SENTENCES = 2      # overlap: up to N whole sentences from the previous chunk
CHUNK_OVERLAP_MAX_CHARS = 500    # never duplicate more than this many chars as overlap
MIN_TAIL_CHARS = 100             # trailing chunk below this merges into the previous chunk
HEADING_MAX_CHARS = 120          # longest single line still treated as a heading
HEADING_MAX_WORDS = 12           # longest word count still treated as a heading
HEADING_TITLE_WORDS = 8          # words allowed after a "12." style marker
MAX_HEADING_CHARS = 200          # cap on the carried-over heading text
# OCR thresholds now live with the PDF extractor (extractors/pdf.py);
# MIN_CHARS_FOR_OCR is re-exported from there for the audit scripts.
# Retained from the previous revision; the sentence-aware chunker below replaces them.
CHUNK_SIZE = 2000
CHUNK_OVERLAP = 400

# The supported set is defined by the extractor registry (single source of truth),
# so a new format module is enough to add an extension everywhere.
SUPPORTED_EXTENSIONS = extractors.SUPPORTED_EXTENSIONS

# --- File extraction (delegated to the pluggable registry) -------------------
# Every format now lives in tools/knowledge_db/extractors/. These thin wrappers
# keep the historical module-level names working for the audit scripts; the
# builder itself consumes ``extractors.extract_all`` (see ``main``).


def extract_text(file_path):
    """Full text of one file, via the extractor registry (ZIP members joined)."""
    return extractors.extract_text(file_path)


def extract_docx(file_path):
    """Paragraphs AND tables of a .docx, in document order (compat wrapper)."""
    return extractors.extract_text(file_path)


def extract_pages(file_path):
    """``[(page_number, text)]`` for a file, flattened across ZIP members."""
    return extractors.extract_pages(file_path)


# --- Sentence-aware chunking ------------------------------------------------

# Generic structure words used only to recognise headings; nothing specific to a
# document, page, section, authority or form is hard-coded anywhere.
_HEADING_KEYWORD_RE = re.compile(
    r'^(?:APPENDIX|ANNEX(?:URE)?|SCHEDULE|CHAPTER|SECTION|SUBSECTION|PART|ARTICLE|'
    r'CLAUSE|PREAMBLE|FOREWORD|PREFACE|INTRODUCTION|CONCLUSION|SUMMARY|OVERVIEW|'
    r'CONTENTS|INDEX|GLOSSARY|DEFINITIONS|ABBREVIATIONS|BIBLIOGRAPHY|REFERENCES|'
    r'ACKNOWLEDGE?MENTS?|TABLE|LIST|FORM|NOTE|MEMORANDUM|DECLARATION|CERTIFICATE|'
    r'STATEMENT|SPECIFICATION|INSTRUCTION|GUIDELINE|PROCEDURE|WARNING|CAUTION|'
    r'NOTICE|TROUBLESHOOTING|ASSEMBLY|INSTALLATION|OPERATION|MAINTENANCE|SAFETY|'
    r'CUSTOMER|TECHNICAL|WARRANTY|REVISION)\b',
    re.IGNORECASE,
)
# "12. TITLE", "(3) TITLE", "IV. TITLE", "A - TITLE"
_HEADING_MARKER_RE = re.compile(
    r'^\(?(?:\d{1,3}|[IVXLCDM]{1,7}|[A-Z])\s*[.)\u2013\u2014\-:]\s*\S')
# A marker alone on its line ("II.") with its title on the next line.
_BARE_MARKER_RE = re.compile(r'^\(?(?:\d{1,3}|[IVXLCDM]{1,7}|[A-Z])[.)]$')
_LIST_ITEM_RE = re.compile(r'^(?:[-*\u2022\u00b7\u25cf\u25aa]\s+|\(?(?:\d{1,3}|[a-zA-Z])[.)]\s+)')
_SENTENCE_END_RE = re.compile(r'[.!?\u2026][)\]"\u2019\u201d]*\s+')
_SENTENCE_TAIL_RE = re.compile(r'[.!?\u2026][)\]"\u2019\u201d]*$')
_TITLE_SPLIT_RE = re.compile(r'[.:\u2013\u2014]|\s-\s')
# "ANNEXURE-C 1. TITLE" / "TABLE 3. TITLE": a self-contained heading, not a continuation.
_INLINE_MARKER_RE = re.compile(r'^(?:[A-Z][A-Za-z\-]{0,20}\s+)?\(?(?:\d{1,3}|[IVXLCDM]{1,7})[.)]')
# Digits/punctuation only ("96", "12.") or a bare marker ("XIII.", "(a)"): a page,
# item or list number, never chunk body.
_PAGE_NUMBER_RE = re.compile(r'^(?=.*\d)[\d\s.,:\-\u2013\u2014/()]+$')
_BARE_MARKER_ONLY_RE = re.compile(r'^\(?[ivxlcdmIVXLCDM]{1,7}\)?[.)]?$|^\(?[A-Za-z]\)?[.)]?$')
# Words that end with a period without ending a sentence (generic English only).
_ABBREVIATIONS = {
    'no', 'nos', 'sec', 'secs', 'art', 'arts', 'ch', 'chs', 'cl', 'cls', 'para', 'paras',
    'pp', 'vol', 'pt', 'fig', 'figs', 'eq', 'ref', 'refs', 'cf', 'ed', 'eds', 'vs', 'v',
    'mr', 'mrs', 'ms', 'dr', 'prof', 'sr', 'jr', 'st', 'inc', 'ltd', 'co', 'corp', 'dept',
    'govt', 'approx', 'est', 'al', 'etc', 'eg', 'ie', 'viz', 'resp', 'max', 'min', 'avg',
    'mm', 'cm', 'kg', 'km', 'hr', 'sq', 'dia', 'qty', 'tel', 'rev',
}
# Generic English function words that never end a real title: a "heading" that
# does is a sentence the PDF wrapped, not a heading.
_HEADING_TRAILING_FUNCTION_WORDS = {
    'a', 'an', 'and', 'as', 'at', 'be', 'by', 'for', 'from', 'in', 'into', 'is',
    'of', 'on', 'or', 'shall', 'that', 'the', 'to', 'was', 'were', 'which',
    'will', 'with',
}
# Generic English clause grammar. A mixed-case numbered line containing one of
# these reads as a clause ("(2) The permission holder shall ensure ..."), not as
# a title, so it must not become a heading that gets carried into later chunks.
_HEADING_CLAUSE_WORDS = {
    'shall', 'should', 'must', 'may', 'might', 'will', 'would', 'can', 'could',
    'is', 'are', 'was', 'were', 'has', 'have', 'had',
    'he', 'she', 'it', 'its', 'they', 'them', 'their', 'him', 'her',
}


def _reads_like_clause(text):
    """True when a line carries clause grammar (shall/may/is/they/...)."""
    words = {re.sub(r'^[^A-Za-z]+|[^A-Za-z]+$', '', word).lower() for word in text.split()}
    return bool(words & _HEADING_CLAUSE_WORDS)


def _looks_like_heading(line):
    """True for a short, title-like line: ALL CAPS, structural keyword or numbered.

    Deliberately strict, because a false heading is carried into every following
    chunk and duplicates that text. A numbered clause such as
    ``3. Appended to Schedule- VII, VIHL, IX and X: The following shall be
    appended to ...`` or a section line that already carries its body
    (``28. Power to make rules.-(1) A State Bar Council may make rules ...``) is
    prose, not a heading.
    """
    text = line.strip()
    if not text or len(text) > HEADING_MAX_CHARS:
        return False
    if len(text.split()) > HEADING_MAX_WORDS:
        return False            # too long to be a title: a clause or sentence
    if text.rstrip().endswith((',', ';')):
        return False            # a wrapped sentence, not a title
    tail_words = re.findall(r'[A-Za-z]+', text)
    if tail_words and tail_words[-1].lower() in _HEADING_TRAILING_FUNCTION_WORDS:
        return False            # ends on a function word: truncated prose
    letters = [ch for ch in text if ch.isalpha()]
    if len(letters) < 2:
        return False
    upper = sum(1 for ch in letters if ch.isupper()) / len(letters)
    marker = _HEADING_MARKER_RE.match(text)
    if marker:
        remainder = text[marker.end():].strip()
        if not remainder:
            return False        # a bare marker is handled by _is_bare_marker
        if len(_split_sentences(remainder)) > 1:
            return False        # the line already carries body text
        if upper >= 0.6:
            return True
        if _reads_like_clause(remainder):
            return False        # clause grammar: a numbered clause, not a title
        title = _TITLE_SPLIT_RE.split(remainder, maxsplit=1)[0].strip()
        if not title or not title[0].isalnum():
            return False
        return 1 <= len(title.split()) <= HEADING_TITLE_WORDS
    words = text.split()
    if upper >= 0.8 and len(words) >= 2:
        return True
    if _reads_like_clause(text):
        return False            # clause grammar: prose, not a title
    return upper >= 0.6 and bool(_HEADING_KEYWORD_RE.match(text))


def _is_bare_marker(line):
    """True for a marker alone on its line ("II.") whose title is on the next line."""
    return bool(_BARE_MARKER_RE.match(line.strip()))


def _next_line_is_heading(lines, index):
    """True when the next non-blank line looks like a heading."""
    probe = index
    while probe < len(lines) and not lines[probe].strip():
        probe += 1
    return probe < len(lines) and _looks_like_heading(lines[probe])


def _has_column_separator(line):
    """True when a line carries an explicit column separator (a tab or a pipe)."""
    return bool(re.search(r'\t|\|', line))


def _looks_like_table_row(line):
    """True for a short line that looks like a table row or list entry.

    A line longer than the chunk target only counts as a row when it carries an
    explicit column separator (a tab or a pipe). A long run of words that merely
    happens to contain numbers is prose, and treating it as a row would leave it
    uncut - the one thing a table row must never be.
    """
    text = line.strip()
    if not text:
        return False
    if len(text) > CHUNK_TARGET_CHARS and not _has_column_separator(text):
        return False
    if '\t' in line or re.search(r'\S\s{2,}\S', text):
        return True
    tokens = text.split()
    numeric = sum(1 for tok in tokens if re.fullmatch(r'[\d.,%()/\-+]+', tok))
    return len(tokens) >= 3 and numeric >= 2


def _is_table_line(line):
    """A line that must stay intact: a table row or a list entry."""
    return _looks_like_table_row(line) or bool(_LIST_ITEM_RE.match(line.strip()))


def _is_page_number_like(text):
    """True for a bare number/marker fragment (a page, item or list number).

    Such a fragment is never counted as chunk body, so a table-of-contents entry
    (heading + its page number) or a stray marker line can never become a chunk
    of its own.
    """
    stripped = text.strip()
    if not stripped:
        return False
    return bool(_PAGE_NUMBER_RE.match(stripped) or _BARE_MARKER_ONLY_RE.match(stripped))


def _split_sentences(line):
    """Split one line at sentence boundaries; the pieces re-join into ``line``."""
    pieces = []
    start = 0
    for match in _SENTENCE_END_RE.finditer(line):
        words = re.findall(r'[A-Za-z]+', line[:match.start()])
        if words and (len(words[-1]) == 1 or words[-1].lower() in _ABBREVIATIONS):
            continue
        pieces.append(line[start:match.end()])
        start = match.end()
    if start < len(line):
        pieces.append(line[start:])
    return [piece for piece in pieces if piece] or [line]


def _split_oversized(text, limit):
    """Cut text longer than ``limit`` at whitespace only (never mid-word)."""
    parts = []
    start = 0
    while start < len(text):
        if len(text) - start <= limit:
            parts.append(text[start:])
            break
        window_end = start + limit
        cut = max(text.rfind(' ', start + 1, window_end + 1),
                  text.rfind('\n', start + 1, window_end + 1),
                  text.rfind('\t', start + 1, window_end + 1))
        if cut <= start:
            cut = len(text)
            for separator in (' ', '\n', '\t'):
                position = text.find(separator, window_end)
                if position != -1:
                    cut = min(cut, position)
        parts.append(text[start:cut + 1])
        start = cut + 1
    return [part for part in parts if part.strip()] or [text]


def _split_table_block(block, limit):
    """Split a table/list block at row boundaries into pieces of <= ``limit`` chars.

    Every piece is a group of **complete** rows: a row is never cut, so a single
    row longer than ``limit`` becomes a piece of its own and is allowed to exceed
    the target rather than being broken mid-row (or mid-word).
    """
    pieces, current, current_len = [], [], 0
    for line in block.splitlines(keepends=True):
        line_len = len(line)
        if line_len > limit:
            if current:
                pieces.append(''.join(current))
                current, current_len = [], 0
            pieces.append(line)          # an over-long row stays whole
            continue
        if current and current_len + line_len > limit:
            pieces.append(''.join(current))
            current, current_len = [], 0
        current.append(line)
        current_len += line_len
    if current:
        pieces.append(''.join(current))
    return [piece for piece in pieces if piece.strip()] or [block]


def _split_unit(text, kind, limit):
    """Split one over-long unit, cutting only where its kind allows.

    * ``'block'`` (a table/list run) is cut at row boundaries only,
    * ``'row'`` (one table row or list entry) is never cut - it becomes a chunk of
      its own even when it alone exceeds the target,
    * prose (anything else) is cut at whitespace only, never mid-word.
    """
    if kind == 'block':
        return _split_table_block(text, limit)
    if kind == 'row':
        return [text]
    return _split_oversized(text, limit)


def _cap_heading(text, limit=MAX_HEADING_CHARS):
    """Trim a carried-over heading to ``limit`` characters at a word boundary."""
    if len(text) <= limit:
        return text
    cut = text.rfind(' ', 0, limit)
    return text[:cut] if cut > 0 else text[:limit]


def _can_join_heading(previous, nxt):
    """True when ``nxt`` reads as the continuation of the heading ``previous``."""
    if not previous or not nxt:
        return False
    if previous.rstrip().endswith(('.', '!', '?', ';', ':')):
        return False
    if _HEADING_MARKER_RE.match(nxt) or _is_bare_marker(nxt) or _INLINE_MARKER_RE.match(nxt):
        return False
    return len(previous) + 1 + len(nxt) <= MAX_HEADING_CHARS


def _page_units(text):
    """Split one page of text into units that are never cut inside.

    Returns ``[(unit_text, kind, is_heading)]`` where ``kind`` is ``'prose'``
    (a sentence), ``'heading'`` (a heading line), ``'block'`` (a table/list run
    kept together), ``'row'`` (one table row or list entry) or ``'sep'``
    (whitespace only). Joining every unit text reproduces ``text`` exactly.
    """
    units = []
    lines = text.splitlines(keepends=True)
    pending = []            # prose lines accumulated into one sentence unit

    def flush_pending():
        if pending:
            for piece in _split_sentences(''.join(pending)):
                units.append((piece, 'prose', False))
            pending.clear()

    index = 0
    while index < len(lines):
        line = lines[index]
        if not line.strip():
            flush_pending()
            units.append((line, 'sep', False))
            index += 1
            continue

        # A table/list run that still fits one chunk keeps header and rows together.
        run_end = index
        while run_end < len(lines) and lines[run_end].strip() and _is_table_line(lines[run_end]):
            run_end += 1
        if run_end - index >= 2:
            flush_pending()
            block = ''.join(lines[index:run_end])
            if len(block.strip()) <= CHUNK_TARGET_CHARS:
                units.append((block, 'block', False))
            else:
                # Too big for one chunk: hand each row over as its own unit so the
                # chunker can regroup them at row boundaries. A row is never cut,
                # even when it alone exceeds the target.
                units.extend((row, 'row', False) for row in lines[index:run_end])
            index = run_end
            continue

        is_heading = _looks_like_heading(line)
        if not is_heading and _is_bare_marker(line):
            is_heading = _next_line_is_heading(lines, index + 1)
        if is_heading:
            flush_pending()
            units.append((line, 'heading', True))
            index += 1
            continue

        # A lone line with an explicit column separator (a table row) that does
        # not fit the target on its own must still never be cut mid-row, so it is
        # handed over as a row unit even though it is not part of a run.
        if len(line.strip()) > CHUNK_TARGET_CHARS and _has_column_separator(line):
            flush_pending()
            units.append((line, 'row', False))
            index += 1
            continue

        # Prose lines continue into the next line until a sentence ends, so a
        # sentence the PDF wrapped over several lines stays a single unit.
        pending.append(line)
        if _SENTENCE_TAIL_RE.search(line.rstrip()):
            flush_pending()
        index += 1

    flush_pending()
    return units


def _new_heading_state():
    """Heading state shared by every page of one document (carries across pages)."""
    return {"heading": None, "heading_parts": [], "heading_open": False}


def chunk_text(text, doc_name, page_number, state=None):
    """Chunk one page at sentence/row boundaries, never mid-word.

    ``state`` carries the most recent heading across pages: pass the same dict
    for every page of a document. Every unit kind (sentence, whole table/list
    block, single table row) is accumulated up to ``CHUNK_TARGET_CHARS``, with a
    prepended heading counted towards that budget; only a unit that cannot fit is
    split, and then at row boundaries (table block) or at whitespace (prose). A
    single table row is never cut. Overlap is whole trailing sentences, and a
    trailing chunk shorter than ``MIN_TAIL_CHARS`` is merged into the previous
    chunk.
    """
    if state is None:
        state = _new_heading_state()

    chunks = []
    current = []              # [(unit_text, kind)] for the chunk being built
    current_len = 0
    current_has_heading = False
    current_has_body = False  # prose/table/list present (headings alone never emit)
    current_is_seed_only = False

    def build_content(units_in_chunk, has_heading):
        """Join the units, prepending the active heading when it is not there yet."""
        body = ''.join(unit for unit, _ in units_in_chunk).strip()
        if not body:
            return None
        heading = state.get("heading")
        if heading and not has_heading and not body.startswith(heading):
            return f"{heading}\n{body}"
        return body

    def overlap_seed(units_in_chunk):
        """Whole trailing sentences of the chunk just closed (empty if none)."""
        seed, total = [], 0
        for unit_text, kind in reversed(units_in_chunk):
            if kind == 'sep':
                continue
            if kind != 'prose' or len(unit_text) > CHUNK_OVERLAP_MAX_CHARS:
                break
            first = unit_text.lstrip()[:1]
            if not (first.isupper() or first.isdigit() or first in '"\'([\u2018\u201c'):
                break       # starts lower down the page: not a clean sentence start
            seed.insert(0, (unit_text, kind))
            total += len(unit_text)
            if len(seed) >= CHUNK_OVERLAP_SENTENCES or total >= CHUNK_OVERLAP_MAX_CHARS:
                break
        return seed

    def trim_heading_prefix():
        """Bound a heading-only prefix to the most recent MAX_HEADING_CHARS."""
        nonlocal current, current_len
        while len(current) > 1 and current_len > MAX_HEADING_CHARS:
            dropped, _ = current.pop(0)
            current_len -= len(dropped)

    def chunk_budget():
        """Max chars one chunk may hold, counting the heading that gets prepended."""
        budget = CHUNK_TARGET_CHARS
        if state.get("heading") and not current_has_heading:
            budget -= len(state["heading"]) + 1
        return max(budget, MIN_TAIL_CHARS)

    def close_chunk(with_overlap=True):
        """Emit the current chunk, then seed the next one with its tail sentences.

        A chunk without body text (headings only) is never emitted: its heading
        stays the active heading and becomes the prefix of the next chunk that
        does have body text, even when that chunk is on a later page.
        ``with_overlap=False`` starts the next chunk clean, which is what an
        over-long unit split into several pieces needs.
        """
        nonlocal current, current_len, current_has_heading, current_has_body
        nonlocal current_is_seed_only
        if not current_has_body:
            return
        closed, had_heading = current, current_has_heading
        current, current_len = [], 0
        current_has_heading = False
        current_has_body = False
        current_is_seed_only = False
        content = build_content(closed, had_heading)
        if not content:
            return
        chunks.append({"document_name": doc_name, "page_number": page_number,
                       "content": content})
        if with_overlap:
            current = overlap_seed(closed)
            current_len = sum(len(unit_text) for unit_text, _ in current)
            current_is_seed_only = bool(current)

    for unit_text, kind, is_heading in _page_units(text):
        if kind == 'sep':
            if current:
                current.append((unit_text, kind))
                current_len += len(unit_text)
            continue

        if is_heading:
            # Start a new chunk so the heading itself is never cut mid-word.
            if not current_is_seed_only and current and (
                    current_len >= MIN_TAIL_CHARS or not current_has_heading):
                close_chunk()
            if current_is_seed_only:
                # A new section never opens with the previous section's tail.
                current, current_len, current_is_seed_only = [], 0, False
            heading_text = ' '.join(unit_text.split())
            if state["heading_open"] and _can_join_heading(state["heading"], heading_text):
                state["heading_parts"].append(heading_text)
            else:
                state["heading_parts"] = [heading_text]
            state["heading"] = _cap_heading(' '.join(state["heading_parts"]))
            state["heading_open"] = True
            current.append((unit_text, kind))
            current_has_heading = True
            current_is_seed_only = False
            current_len += len(unit_text)
            if not current_has_body:
                trim_heading_prefix()
            continue

        state["heading_open"] = False
        unit_len = len(unit_text)
        # A chunk that only holds headings must never be emitted on its own.
        if not current_has_body and not current_is_seed_only:
            trim_heading_prefix()
        was_seed_only = current_is_seed_only
        is_body_unit = kind != 'prose' or not _is_page_number_like(unit_text)

        budget = chunk_budget()
        if current_len and current_len + unit_len > budget:
            if current_has_body:
                close_chunk()
            elif was_seed_only:
                current, current_len = [], 0   # a bare overlap seed is dropped
            # else: a heading-only prefix stays, it heads the next chunk
            current_is_seed_only = False
            budget = chunk_budget()

        if unit_len > budget - current_len:
            # CHUNK_TARGET_CHARS is enforced for every unit kind here: a prose
            # sentence is cut at whitespace, a table/list block at row boundaries,
            # and a single table row is never cut - it becomes a chunk of its own.
            if current_is_seed_only:
                current, current_len, current_is_seed_only = [], 0, False
            elif current_has_body:
                close_chunk()
            limit = max(chunk_budget() - current_len, MIN_TAIL_CHARS)
            for position, piece in enumerate(_split_unit(unit_text, kind, limit)):
                if position:
                    close_chunk(with_overlap=False)
                current.append((piece, kind))
                current_len += len(piece)
                if is_body_unit:
                    current_has_body = True
            continue

        current.append((unit_text, kind))
        current_len += unit_len
        if is_body_unit:
            current_has_body = True
        current_is_seed_only = False

    if current_has_body:
        content = build_content(current, current_has_heading)
        if content:
            chunks.append({"document_name": doc_name, "page_number": page_number,
                           "content": content})

    # Tiny fragments are folded into their predecessor, so a short tail (or a
    # fragment left over from a heading break) is never embedded on its own.
    merged = []
    for chunk in chunks:
        if merged and len(chunk["content"]) < MIN_TAIL_CHARS:
            merged[-1]["content"] = (merged[-1]["content"].rstrip()
                                     + "\n" + chunk["content"])
        else:
            merged.append(chunk)
    return merged


def _merge_small_chunks(chunks, min_chars=MIN_TAIL_CHARS):
    """Fold chunks shorter than ``min_chars`` into a neighbouring chunk.

    Call this once per document: chunks are never merged across documents, so a
    document boundary stays strict. Inside one document the fold runs across page
    (or slide / sheet) boundaries too, so a short fragment joins the chunk it
    belongs with instead of surviving as an orphan micro-chunk:

    * a fragment with a predecessor is appended to it, and the merged chunk keeps
      the predecessor's ``document_name`` and page number - the page a citation
      should point at;
    * a *leading* fragment has no predecessor, so it is folded forward into the
      next chunk instead; the merged chunk then keeps the next chunk's metadata,
      because that is where the bulk of its text comes from;
    * a document that is nothing but one short fragment is left as it is.

    Only ``content`` is ever rewritten (joined with a newline) - never the body
    text itself, and never the ``document_name`` / page metadata.
    """
    merged = []
    pending_lead = None
    for chunk in chunks:
        current = dict(chunk)
        if pending_lead is not None:
            current["content"] = (pending_lead["content"].rstrip()
                                  + "\n" + current["content"])
            pending_lead = None
        if len(current["content"]) < min_chars:
            if merged:
                previous = merged[-1]
                previous["content"] = (previous["content"].rstrip()
                                       + "\n" + current["content"])
            else:
                pending_lead = current     # no predecessor yet: fold it forward
            continue
        merged.append(current)
    if pending_lead is not None:
        merged.append(pending_lead)        # a document that is one short fragment
    return merged


def _make_doc_id(name, used):
    """Return a unique ``documents.id`` for ``name``, recording it in ``used``.

    The id is the lower-case, underscore-joined file stem. Two documents that
    differ only by extension (``IGR faq.docx`` / ``IGR faq.pdf``) share one stem,
    so the later ``INSERT`` used to replace the earlier document row and drop it.
    Such a collision now gets the extension appended, assigned in encounter order
    (sorted source files, then ZIP members) so the result is deterministic.
    """
    stem = os.path.splitext(name)[0].replace(" ", "_").lower()
    candidate = stem
    if candidate in used:
        ext = os.path.splitext(name)[1].lstrip(".").lower() or "file"
        candidate = f"{stem}_{ext}"
        suffix = 2
        while candidate in used:
            candidate = f"{stem}_{ext}_{suffix}"
            suffix += 1
        logger.warning(f"Duplicate document id '{stem}' for {name}; "
                       f"using '{candidate}'")
    used.add(candidate)
    return candidate


def _assign_document_ids(file_names):
    """Map every name to a unique ``documents.id`` (sorted, deterministic)."""
    used, assigned = set(), {}
    for name in sorted(file_names):
        assigned[name] = _make_doc_id(name, used)
    return assigned


def create_database(db_path):
    """Creates the exact Room v2 schema. Assumes db_path does not exist."""
    conn = sqlite3.connect(db_path)
    c = conn.cursor()
    c.execute(SQL_DOCUMENTS)
    c.execute(SQL_CHUNKS)
    c.execute(SQL_INDEX_CHUNKS)
    c.execute(SQL_EMBEDDINGS)
    c.execute(SQL_FTS4)
    conn.commit()
    return conn

def verify_database(db_path):
    """Self-check: the built DB must match the Room v2 schema exactly.
    Returns the number of failed checks."""
    failures = []
    def check(name, ok, detail=""):
        logger.info(("PASS  " if ok else "FAIL  ") + name + (f" :: {detail}" if detail and not ok else ""))
        if not ok:
            failures.append(name)

    expected_columns = {
        "documents": [("id", "TEXT", True), ("name", "TEXT", True), ("page_count", "INTEGER", True)],
        "chunks": [("rowId", "INTEGER", True), ("id", "TEXT", True),
                   ("document_id", "TEXT", True), ("document_name", "TEXT", True),
                   ("page_number", "INTEGER", True), ("content", "TEXT", True),
                   ("token_count", "INTEGER", True)],
        "embeddings": [("chunk_id", "TEXT", True), ("embedding", "BLOB", True)],
    }
    primary_keys = {"documents": "id", "chunks": "rowId", "embeddings": "chunk_id"}
    con = sqlite3.connect(db_path)
    for table, expected in expected_columns.items():
        actual = {r[1]: (r[2].upper(), bool(r[3]), r[5]) for r in con.execute(f"PRAGMA table_info({table})")}
        pk = primary_keys[table]
        for name, aff, nn in expected:
            got = actual.get(name)
            is_pk = (name == pk)
            ok = got is not None and got[0] == aff and got[1] == nn and ((name == pk) == (got[2] > 0))
            check(f"{table}.{name} [{aff} notNull={nn} pk={is_pk}]", ok, f"found={got}")
        if table == "chunks":
            check("chunks: no legacy 'embedding' column", "embedding" not in actual,
                  f"extra={sorted(set(actual) - {e[0] for e in expected})}")
            idx = {r[1] for r in con.execute("PRAGMA index_list(chunks)")}
            check("chunks: index index_chunks_document_id", "index_chunks_document_id" in idx,
                  f"have={sorted(idx)}")

    fts_sql = (con.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='fts_chunks'")
               .fetchone()[0] or "").lower()
    check("fts_chunks is FTS4 (porter), not FTS5",
          "using fts4" in fts_sql and "fts5" not in fts_sql and "tokenize=porter" in fts_sql,
          f"have={fts_sql}")

    n_chunks = con.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
    n_emb = con.execute("SELECT COUNT(*) FROM embeddings").fetchone()[0]
    fts_n = con.execute("SELECT COUNT(*) FROM fts_chunks").fetchone()[0]
    joined = con.execute("SELECT COUNT(*) FROM chunks WHERE rowid IN "
                         "(SELECT rowid FROM fts_chunks)").fetchone()[0]
    check("fts_chunks rows == chunks rows (explicit docid mapping)",
          fts_n == n_chunks and joined == n_chunks,
          f"fts={fts_n} chunks={n_chunks} joined={joined}")
    check("embeddings: one row per chunk", n_emb == n_chunks, f"embeddings={n_emb} chunks={n_chunks}")
    emb_orphans = con.execute("SELECT COUNT(*) FROM embeddings WHERE chunk_id NOT IN "
                              "(SELECT id FROM chunks)").fetchone()[0]
    check("embeddings: every chunk_id exists in chunks.id", emb_orphans == 0, f"orphans={emb_orphans}")
    uv = con.execute("PRAGMA user_version").fetchone()[0]
    check(f"user_version == {ROOM_VERSION}", uv == ROOM_VERSION, f"got={uv}")
    check("integrity_check", con.execute("PRAGMA integrity_check").fetchone()[0] == "ok")
    con.close()
    return failures

def parse_args(argv=None):
    """Parse optional CLI flags; the defaults preserve the original behaviour."""
    parser = argparse.ArgumentParser(
        description="Build the knowledge database from source documents.",
    )
    parser.add_argument(
        "--source-dir",
        type=Path,
        default=None,
        help=f"Directory containing the source documents (default: {SOURCE_DIR}).",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=None,
        help="Directory to write the built database into. When set, the Android "
             "app asset (app/src/main/assets/databases/knowledge.db) is NOT touched.",
    )
    parser.add_argument(
        "--output-db",
        type=Path,
        default=None,
        help="Explicit path for the built database. Takes precedence over "
             "--output-dir; when set, the Android app asset is NOT touched.",
    )
    parser.add_argument(
        "--db-name",
        default=DB_NAME,
        help=f"Database file name used together with --output-dir (default: {DB_NAME}).",
    )
    parser.add_argument(
        "--extract-only",
        action="store_true",
        help="Ingestion gate Step 1A: run extraction + the audit trail only. No "
             "embeddings, no database, and the Android app asset is never touched. "
             "Writes audit_extraction.json into the output directory.",
    )
    parser.add_argument(
        "--audit-json",
        type=Path,
        default=None,
        help="Path for the per-unit extraction audit (default: "
             "<output-dir>/audit_extraction.json).",
    )
    return parser.parse_args(argv)


def resolve_paths(args):
    """Return ``(source_dir, build_db, publish_db)`` for the parsed arguments.

    ``publish_db`` is ``None`` whenever an explicit output location is requested,
    which guarantees the Android app asset is never modified in that case.
    """
    source_dir = Path(args.source_dir or SOURCE_DIR).expanduser().resolve()
    if args.output_db is not None:
        build_db = Path(args.output_db).expanduser().resolve()
        publish_db = None
    elif args.output_dir is not None:
        build_db = Path(args.output_dir).expanduser().resolve() / args.db_name
        publish_db = None
    else:
        # Legacy default: build a working copy in the repo root and publish it to
        # the Android app assets folder.
        build_db = DB_PATH
        publish_db = FINAL_DB
    return source_dir, build_db, publish_db


def _audit_path(args, build_db):
    """Where the extraction audit is written (default: next to the database)."""
    if args.audit_json is not None:
        return Path(args.audit_json).expanduser().resolve()
    return Path(build_db).parent / "audit_extraction.json"


def write_audit(records, path):
    """Write the per-unit extraction audit (``document``/``unit``/``source``/``raw_text``).

    ``raw_text`` is captured before any cleanup, so the audit always shows exactly
    what the extractor produced (including OCR output and its mojibake).
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(records, handle, ensure_ascii=False, indent=2)
    logger.info(f"Extraction audit written to: {path} ({len(records)} unit(s))")


def _extract_documents(file_path):
    """Every document a source file contains (a ZIP expands to one per member)."""
    try:
        return extractors.extract_all(file_path)
    except UnsupportedFormat as exc:
        logger.warning(f"Unsupported file skipped: {exc}")
        return []
    except Exception:
        # Never lose the reason a file could not be read: the stage, the file and
        # every frame go to the log, then the failure is re-raised so the job
        # still fails loudly instead of building a silently partial database.
        _log_stage_failure("extraction", f"file={file_path}")
        raise


def _page_reporter(on_page):
    """Adapt the portal's ``on_page`` to the extractor's page sink signature.

    Returns ``None`` when the caller passed no observer, which is what clears the
    sink again - a standalone CLI build behaves exactly as before.
    """
    if on_page is None:
        return None

    def report(document, page, payload):
        data = dict(payload or {})
        data.setdefault("document", document)
        data.setdefault("page", page)
        try:
            on_page(document, page, data)
        except Exception as exc:  # noqa: BLE001 - the panel must never fail a build
            logger.debug(f"live page observer failed ({document} page {page}): {exc}")

    return report


def _emit_units(on_page, result, cleaned: bool = False) -> None:
    """Report a document's units to the portal observer (non-PDF formats too).

    A PDF page is already reported by the extractor the moment it finishes; this
    covers every other format (and is a harmless upsert for the PDFs), so the
    panel has one row per page whatever the source format was.
    """
    if on_page is None:
        return
    for unit in result.units:
        payload = {
            "document": result.document,
            "page": unit.page,
            "source": unit.source,
            "confidences": tuple(getattr(unit, "confidences", ()) or ()),
            "vlm_used": False,
        }
        if cleaned:
            payload.update({"cleaned": True, "text": unit.text})
        else:
            payload["text"] = unit.raw_text
        try:
            on_page(result.document, unit.page, payload)
        except Exception as exc:  # noqa: BLE001 - the panel must never fail a build
            logger.debug(f"live page observer failed ({result.document} {unit.page}): {exc}")


def _run_extract_only(source_files, audit_path):
    """Ingestion gate Step 1A: extract everything and write the audit trail.

    No embeddings are loaded, no database is created and the Android app asset is
    never touched - this mode only proves what each format extracts.
    """
    logger.info(f"Extraction-only run over {len(source_files)} source file(s)...")
    records, documents = [], 0
    for file_path in source_files:
        logger.info(f"Extracting: {os.path.basename(file_path)}")
        for result in _extract_documents(file_path):
            records.extend(result.audit_records())
            documents += 1
            state = "text" if result.has_text() else "EMPTY"
            logger.info(f"  {result.document}: {result.page_count} unit(s), {state}")
    write_audit(records, audit_path)
    logger.info(f"Extraction-only complete: {documents} document(s), "
                f"{len(records)} unit(s). No database written; app asset untouched.")
    return 0


def collect_source_files(source_dir):
    """Every supported file directly inside ``source_dir`` (sorted by name)."""
    source_dir = Path(source_dir)
    files = []
    for name in sorted(os.listdir(source_dir)):
        if os.path.splitext(name)[1].lower() in SUPPORTED_EXTENSIONS:
            files.append(os.path.join(source_dir, name))
    return files


def build_database(source_dir, build_db, *, audit_path=None, model=None, backend=None,
                   on_log=None, on_page=None, on_window=None):
    """Build ``build_db`` from ``source_dir`` IN-PROCESS and return a summary.

    This is the shared entry point: :func:`main` calls it for the standalone CLI,
    and the creator portal calls it inside its worker process (Runtime-2) so that
    ingestion, enrichment and manifest inference all run in one interpreter.

    ``model`` is a sentence-transformers model. When it is omitted the model is
    loaded here once, which is what the CLI does; the portal passes the model it
    already holds so no job ever loads a second copy.

    ``backend`` is the portal's already-loaded local GGUF backend. Step 1B (the
    spelling-only OCR cleanup that runs between extraction and chunking) uses it,
    so passing it means the single process-wide instance is the one in play:
    nothing is loaded per job, per unit or per chunk, and nothing is unloaded
    between them.

    ``on_log`` receives the same progress lines that are logged, which is how the
    portal streams a build into the job log. ``audit_path`` defaults to
    ``<build_db folder>/audit_extraction.json``.

    ``on_page`` / ``on_window`` are the portal's live observers (both optional):
    ``on_page(document, page_number, payload)`` fires as soon as a page is
    extracted (and again with ``{"cleaned": True, ...}`` after Step 1B), and
    ``on_window(entry)`` fires for every window Step 1B actually corrected. They
    only ever *observe* - no build behaviour depends on them.

    Returns ``{"database_path", "audit_path", "documents", "chunks",
    "source_files", "backend", "cleanup"}`` where ``cleanup`` holds the Step 1B
    ``applied`` / ``skipped`` / ``discarded`` unit counters and the
    ``applied_sentences`` / ``skipped_sentences`` / ``discarded_sentences``
    totals. Raises :class:`BuildError` on failure.
    """
    source_dir = Path(source_dir)
    build_db = Path(build_db)
    if audit_path is None:
        audit_path = build_db.parent / "audit_extraction.json"
    with _LogForwarder(on_log or (lambda _message: None)):
        return _build_database(source_dir, build_db, Path(audit_path), model, backend,
                               on_page, on_window)


def _build_database(source_dir, build_db, audit_path, model, backend,
                    on_page=None, on_window=None):
    """The body of :func:`build_database` (kept separate so the forwarder is flat)."""
    # One clear diagnostic up front: without tesseract + poppler the scanned
    # pages cannot be read, and the build must say so instead of dropping them
    # silently page by page (cached: repeated calls log once).
    ocr_status()

    source_files = collect_source_files(source_dir)
    if not source_files:
        raise BuildError(f"No supported files found in {source_dir}.")

    if backend is not None:
        logger.info("In-process ingestion is reusing the portal's loaded backend "
                    f"({getattr(backend, 'model', '') or 'local'}); no second copy in RAM.")

    if model is None:
        logger.info(f"Loading embedding model: {MODEL_NAME}")
        from sentence_transformers import SentenceTransformer
        model = SentenceTransformer(MODEL_NAME)

    # Step 1B: selective, spelling-only cleanup of OCR text, after extraction and
    # before chunking. ONE cleaner for the whole build, so the local model is
    # never loaded (or unloaded) per unit and never per chunk; the portal hands
    # over the singleton it already holds in RAM.
    cleaner = spelling.SpellingCleaner(backend=backend, on_log=logger.info,
                                       on_window=on_window)

    # The portal's live per-page observer (optional): a page is reported the
    # moment the extractor finishes it, so the panel never waits for the audit
    # file. Cleared again once extraction is done.
    extractors.base.set_page_sink(_page_reporter(on_page))

    # Fresh working copy on every run -> the output is 100% repeatable and can
    # never inherit a stale schema from a previous build.
    build_db.parent.mkdir(parents=True, exist_ok=True)
    if build_db.exists():
        build_db.unlink()

    logger.info(f"Found {len(source_files)} files. Starting processing...")
    conn = create_database(build_db)
    c = conn.cursor()
    total_chunks = 0
    chunk_row_id = 0
    total_documents = 0
    audit_records = []
    used_ids = set()

    for file_path in source_files:
        file_name = os.path.basename(file_path)
        file_started = time.perf_counter()
        logger.info(f"Processing: {file_name}")
        # The stage is tracked so a failure names exactly where it happened; the
        # handler below logs the stage, the file and the full stack trace, then
        # re-raises so the job still fails loudly.
        stage = "extraction"
        try:
            # A source file is one document, except a ZIP, which expands to one
            # document per supported member (recursively).
            for result in _extract_documents(file_path):
                # The page rows for any format that does not stream per page.
                _emit_units(on_page, result)
                # Step 1B: clean the OCR / mixed units and record what happened per
                # unit. The cleaned text is what feeds chunking; ``raw_text`` in the
                # audit trail stays exactly as the extractor produced it.
                stage = f"step1b-cleanup ({result.document})"
                logger.info(f"  {result.document}: {result.page_count} unit(s) "
                            f"extracted - running Step 1B spelling cleanup")
                cleanups = cleaner.clean(result.units, result.document)
                for unit, cleanup in zip(result.units, cleanups):
                    unit.text = cleanup.cleaned_text
                # "Final text": exactly what goes into knowledge.db, so a creator
                # can inspect a page before approving the build.
                _emit_units(on_page, result, cleaned=True)

                records = result.audit_records()
                for record, cleanup in zip(records, cleanups):
                    record["cleaned_text"] = cleanup.cleaned_text
                    record["cleanup_status"] = cleanup.status
                    # Per-sentence outcome of the cleanup (advisory audit metadata).
                    record["applied_sentences"] = cleanup.applied_sentences
                    record["skipped_sentences"] = cleanup.skipped_sentences
                    record["discarded_sentences"] = cleanup.discarded_sentences
                audit_records.extend(records)

                if not result.has_text():
                    logger.warning(f"No text extracted from {result.document}")
                    continue

                # Insert document metadata (page_count = extracted units: pages for a
                # PDF, slides for a deck, sheets for a workbook). Plain INSERT on
                # purpose: ids are unique by construction, so a collision must fail
                # loudly instead of silently replacing another document.
                stage = f"document-metadata ({result.document})"
                doc_id = _make_doc_id(result.document, used_ids)
                c.execute("INSERT INTO documents (id, name, page_count) VALUES (?, ?, ?)",
                          (doc_id, result.document, result.page_count))
                total_documents += 1

                stage = f"chunking ({result.document})"
                all_chunks = []
                heading_state = _new_heading_state()  # carries the heading across pages
                for page_number, page_text in result.pages():
                    all_chunks.extend(chunk_text(page_text, result.document,
                                                 page_number, heading_state))
                # Fold <MIN_TAIL_CHARS fragments into the previous chunk, including
                # across page boundaries, so no orphan fragment is embedded alone.
                all_chunks = _merge_small_chunks(all_chunks)
                if not all_chunks:
                    logger.warning(f"  {result.document}: no chunk produced "
                                   f"({result.page_count} unit(s))")
                    continue
                logger.info(f"  {result.document}: {len(all_chunks)} chunk(s) from "
                            f"{result.page_count} unit(s)")

                # Generate embeddings in batch
                stage = f"embedding ({result.document})"
                contents = [chunk['content'] for chunk in all_chunks]
                embeddings = model.encode(contents, show_progress_bar=False)
                if embeddings.shape[1] != EXPECTED_EMBEDDING_DIM:
                    raise BuildError(
                        f"EMBEDDING MODEL LOCK VIOLATION: '{MODEL_NAME}' produced "
                        f"{embeddings.shape[1]}-dim vectors; the Android app expects exactly "
                        f"{EXPECTED_EMBEDDING_DIM} dims. Never change the embedding model.")

                stage = f"database-insert ({result.document})"
                for i, chunk in enumerate(all_chunks):
                    chunk_row_id += 1
                    chunk_id = str(chunk_row_id)  # TEXT id referenced by embeddings.chunk_id
                    emb_blob = embeddings[i].tobytes()
                    token_count = len(chunk['content'].split())

                    c.execute('''INSERT INTO chunks
                                 (rowId, id, document_id, document_name, page_number, content, token_count)
                                 VALUES (?, ?, ?, ?, ?, ?, ?)''',
                              (chunk_row_id, chunk_id, doc_id, chunk['document_name'],
                               chunk['page_number'], chunk['content'], token_count))

                    c.execute("INSERT OR REPLACE INTO embeddings (chunk_id, embedding) VALUES (?, ?)",
                              (chunk_id, emb_blob))

                total_chunks += len(all_chunks)
        except BuildError:
            raise                     # a deliberate, already-explained failure
        except Exception:
            _log_stage_failure(
                stage,
                f"file={file_path} ({file_name}), documents={total_documents}, "
                f"chunks={total_chunks}",
            )
            raise
        logger.info(f"Processed {file_name} in "
                    f"{time.perf_counter() - file_started:.1f}s "
                    f"({total_documents} document(s), {total_chunks} chunk(s) so far)")

    # Extraction is done: no page can arrive from here on, so the live observer
    # is cleared (a later build must never report into this job).
    extractors.base.set_page_sink(None)

    # Explicit docid mapping: FTS4 rowids MUST equal chunks.rowId — this is what
    # the Android rowid-join queries (SELECT * FROM chunks WHERE rowid IN (...)) rely on.
    c.execute("INSERT INTO fts_chunks(docid, content) SELECT rowId, content FROM chunks")
    c.execute(f"PRAGMA user_version = {ROOM_VERSION}")
    conn.commit()
    conn.close()

    logger.info(cleaner.summary())

    try:
        failures = verify_database(build_db)
    except Exception:
        _log_stage_failure("schema-verification", f"database={build_db}")
        raise
    if failures:
        raise BuildError(f"Schema verification failed with {failures} check(s); "
                         f"output NOT updated.")

    try:
        write_audit(audit_records, audit_path)
    except Exception:
        _log_stage_failure("audit-write", f"audit={audit_path}")
        raise

    logger.info("=" * 50)
    logger.info("BUILD COMPLETE!")
    logger.info(f"Processed {total_documents} document(s) from {len(source_files)} "
                f"source file(s), {total_chunks} chunks.")

    return {
        "database_path": str(build_db),
        "audit_path": str(audit_path),
        "documents": total_documents,
        "chunks": total_chunks,
        "source_files": len(source_files),
        "backend": getattr(backend, "model", "") if backend is not None else "",
        "cleanup": {**cleaner.counters, **cleaner.sentence_counters},
    }


def main(argv=None):
    args = parse_args(argv)
    source_dir, build_db, publish_db = resolve_paths(args)
    audit_path = _audit_path(args, build_db)

    # Ingestion gate Step 1A: extraction + the audit trail only, then stop. The
    # embedding model is never imported here, so the gate can be checked without
    # it and the Android app asset is never touched.
    if args.extract_only:
        ocr_status()
        source_files = collect_source_files(source_dir)
        if not source_files:
            logger.error(f"No supported files found in {source_dir}.")
            return 1
        try:
            return _run_extract_only(source_files, audit_path)
        except Exception as exc:  # noqa: BLE001 - the CLI must report, not crash
            logger.error(f"EXTRACTION FAILED: {exc}\n{traceback.format_exc().rstrip()}")
            return 1

    # The build itself is in-process (Runtime-2): a caller that already holds the
    # embedding model / GGUF backend passes them to :func:`build_database`; the
    # CLI simply lets it load the embedding model lazily.
    try:
        build_database(source_dir, build_db, audit_path=audit_path)
    except BuildError as exc:
        logger.error(f"BUILD FAILED: {exc}\n{traceback.format_exc().rstrip()}")
        return 1
    except Exception as exc:  # noqa: BLE001 - the CLI must report, not crash
        logger.error(f"BUILD FAILED (unexpected): {exc}\n"
                     f"{traceback.format_exc().rstrip()}")
        return 1

    if publish_db is not None:
        # Legacy behaviour: publish to the Android app assets folder.
        ASSETS_DIR.mkdir(parents=True, exist_ok=True)
        if FINAL_DB.exists():
            shutil.copy2(FINAL_DB, ROOT / "knowledge.db.previous-build.backup")
        shutil.copy2(build_db, publish_db)
        logger.info(f"Database saved to: {publish_db} ({publish_db.stat().st_size:,} bytes)")
        logger.info("Uninstall + reinstall the app to pick up the new database.")
    else:
        logger.info(f"Database saved to: {build_db} ({build_db.stat().st_size:,} bytes)")
        logger.info("Android app asset was NOT modified (explicit output requested).")
    logger.info("=" * 50)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())