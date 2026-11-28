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

Without flags the legacy behaviour is preserved: build from ``pdf_source/`` and
publish to ``app/src/main/assets/databases/knowledge.db``. When ``--output-dir``
or ``--output-db`` is supplied the built database is written only to that
location and the Android app asset is left untouched.
"""
import argparse
import csv
import json
import logging
import os
import re
import shutil
import sqlite3
from pathlib import Path

import docx
import fitz  # PyMuPDF
from bs4 import BeautifulSoup
from ebooklib import epub
from pdf2image import convert_from_path
from PIL import Image
import ebooklib
import pytesseract
from sentence_transformers import SentenceTransformer

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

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

CHUNK_SIZE = 2000
CHUNK_OVERLAP = 400
MIN_CHARS_FOR_OCR = 20

SUPPORTED_EXTENSIONS = {
    '.pdf', '.docx', '.txt', '.md', '.html', '.htm',
    '.csv', '.json', '.epub', '.png', '.jpg', '.jpeg'
}

def normalize_text(text):
    """Fix common OCR alphanumeric swaps."""
    text = re.sub(r'\bSect[OIl]on\b', 'Section', text, flags=re.IGNORECASE)
    text = re.sub(r'\b[OIl]wnership\b', 'Ownership', text, flags=re.IGNORECASE)
    text = re.sub(r'\bCl[OIl]ause\b', 'Clause', text, flags=re.IGNORECASE)
    return text

# --- File Extractors ---

def extract_pdf(file_path):
    text = ""
    doc = fitz.open(file_path)
    for page_num in range(len(doc)):
        page = doc[page_num]
        page_text = page.get_text()
        if len(page_text.strip()) < MIN_CHARS_FOR_OCR:
            logger.info(f"PDF page {page_num + 1} is scanned. Running OCR...")
            try:
                images = convert_from_path(file_path, first_page=page_num + 1, last_page=page_num + 1, dpi=300)
                page_text = pytesseract.image_to_string(images[0])
            except Exception as e:
                logger.warning(f"OCR failed for PDF page {page_num + 1}: {e}")
        text += page_text + "\n"
    doc.close()
    return normalize_text(text)

def extract_docx(file_path):
    doc = docx.Document(file_path)
    return normalize_text("\n".join([para.text for para in doc.paragraphs]))

def extract_text_file(file_path):
    with open(file_path, 'r', encoding='utf-8') as f:
        return normalize_text(f.read())

def extract_html(file_path):
    with open(file_path, 'r', encoding='utf-8') as f:
        soup = BeautifulSoup(f.read(), 'html.parser')
        return normalize_text(soup.get_text(separator=' '))

def extract_csv(file_path):
    with open(file_path, 'r', encoding='utf-8') as f:
        reader = csv.reader(f)
        return normalize_text("\n".join([" ".join(row) for row in reader]))

def extract_json(file_path):
    with open(file_path, 'r', encoding='utf-8') as f:
        data = json.load(f)
        return normalize_text(json.dumps(data, indent=2, ensure_ascii=False))

def extract_epub(file_path):
    book = epub.read_epub(file_path)
    text = ""
    for item in book.get_items():
        if item.get_type() == ebooklib.ITEM_DOCUMENT:
            soup = BeautifulSoup(item.get_content(), 'html.parser')
            text += soup.get_text(separator=' ') + "\n"
    return normalize_text(text)

def extract_image(file_path):
    try:
        image = Image.open(file_path)
        return normalize_text(pytesseract.image_to_string(image))
    except Exception as e:
        logger.warning(f"Image OCR failed for {file_path}: {e}")
        return ""

def extract_text(file_path):
    """Router to send files to the correct extractor."""
    ext = os.path.splitext(file_path)[1].lower()
    try:
        if ext == '.pdf': return extract_pdf(file_path)
        if ext == '.docx': return extract_docx(file_path)
        if ext in ['.txt', '.md']: return extract_text_file(file_path)
        if ext in ['.html', '.htm']: return extract_html(file_path)
        if ext == '.csv': return extract_csv(file_path)
        if ext == '.json': return extract_json(file_path)
        if ext == '.epub': return extract_epub(file_path)
        if ext in ['.png', '.jpg', '.jpeg']: return extract_image(file_path)
    except Exception as e:
        logger.error(f"Failed to extract {file_path}: {e}")
    return ""

def extract_pages(file_path):
    """Returns [(page_number, text)] with 1-based page numbers for citations.
    Non-PDF files are treated as a single page 1."""
    if os.path.splitext(file_path)[1].lower() == '.pdf':
        pages = []
        doc = fitz.open(file_path)
        for page_num in range(len(doc)):
            page_text = doc[page_num].get_text()
            if len(page_text.strip()) < MIN_CHARS_FOR_OCR:
                logger.info(f"PDF page {page_num + 1} is scanned. Running OCR...")
                try:
                    images = convert_from_path(file_path, first_page=page_num + 1, last_page=page_num + 1, dpi=300)
                    page_text = pytesseract.image_to_string(images[0])
                except Exception as e:
                    logger.warning(f"OCR failed for PDF page {page_num + 1}: {e}")
            pages.append((page_num + 1, normalize_text(page_text)))
        doc.close()
        return pages
    return [(1, extract_text(file_path))]

def chunk_text(text, doc_name, page_number):
    chunks = []
    start = 0
    while start < len(text):
        end = start + CHUNK_SIZE
        chunk_content = text[start:end]
        if chunk_content.strip():
            chunks.append({"document_name": doc_name, "page_number": page_number, "content": chunk_content})
        start += (CHUNK_SIZE - CHUNK_OVERLAP)
    return chunks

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


def main(argv=None):
    args = parse_args(argv)
    source_dir, build_db, publish_db = resolve_paths(args)

    logger.info(f"Loading embedding model: {MODEL_NAME}")
    model = SentenceTransformer(MODEL_NAME)

    source_files = []
    for f in os.listdir(source_dir):
        if os.path.splitext(f)[1].lower() in SUPPORTED_EXTENSIONS:
            source_files.append(os.path.join(source_dir, f))

    if not source_files:
        logger.error(f"No supported files found in {source_dir}.")
        return 1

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

    for file_path in source_files:
        file_name = os.path.basename(file_path)
        doc_id = os.path.splitext(file_name)[0].replace(" ", "_").lower()

        logger.info(f"Processing: {file_name}")
        pages = extract_pages(file_path)

        if not any(text.strip() for _, text in pages):
            logger.warning(f"No text extracted from {file_name}")
            continue

        # Insert document metadata (page_count = number of pages; 1 for non-PDFs)
        c.execute("INSERT OR REPLACE INTO documents (id, name, page_count) VALUES (?, ?, ?)",
                  (doc_id, file_name, len(pages)))

        all_chunks = []
        for page_number, page_text in pages:
            all_chunks.extend(chunk_text(page_text, file_name, page_number))
        if not all_chunks:
            continue

        # Generate embeddings in batch
        contents = [chunk['content'] for chunk in all_chunks]
        embeddings = model.encode(contents, show_progress_bar=False)
        if embeddings.shape[1] != EXPECTED_EMBEDDING_DIM:
            raise SystemExit(
                f"EMBEDDING MODEL LOCK VIOLATION: '{MODEL_NAME}' produced "
                f"{embeddings.shape[1]}-dim vectors; the Android app expects exactly "
                f"{EXPECTED_EMBEDDING_DIM} dims. Never change the embedding model.")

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

    # Explicit docid mapping: FTS4 rowids MUST equal chunks.rowId — this is what
    # the Android rowid-join queries (SELECT * FROM chunks WHERE rowid IN (...)) rely on.
    c.execute("INSERT INTO fts_chunks(docid, content) SELECT rowId, content FROM chunks")
    c.execute(f"PRAGMA user_version = {ROOM_VERSION}")
    conn.commit()
    conn.close()

    failures = verify_database(build_db)
    if failures:
        raise SystemExit(f"Schema verification failed with {failures} check(s); output NOT updated.")

    logger.info("=" * 50)
    logger.info("BUILD COMPLETE!")
    logger.info(f"Processed {len(source_files)} documents, {total_chunks} chunks.")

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