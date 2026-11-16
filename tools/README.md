# Tools Directory

This directory contains tools for building and managing the knowledge database.

## Files

### `knowledge_db/build_knowledge_db.py`
Python script to build the SQLite database with FTS5 search capabilities and vector embeddings.

**Features:**
- Processes PDF files from `./pdf_source/`
- Extracts text using PyMuPDF with OCR fallback
- Splits text into overlapping chunks
- Computes 384-dimensional vector embeddings
- Creates SQLite database with FTS5 virtual table
- Builds database with proper schema and indices

**Requirements:**
- Python 3.8+
- PyMuPDF (`pip install pymupdf`)
- sentence-transformers (`pip install sentence-transformers`)
- pytesseract (`pip install pytesseract`)
- pdf2image (`pip install pdf2image`)

**Usage:**
1. Place PDF files in `./pdf_source/`
2. Run: `python build_knowledge_db.py`
3. Database will be created at `app/src/main/assets/databases/knowledge.db`

### `knowledge-db-contract.md`
Documentation describing the database schema and search capabilities.

### `sample_data.txt`
Sample text content for testing and demonstration purposes.