# Offline AI Platform - Build Instructions

## Overview
This document describes how to build the knowledge database for the Offline AI Platform, which enables full-text search of legal documents using SQLite FTS5.

## Prerequisites

1. **Python 3.8+** installed
2. **Android Studio** with SDK installed
3. **JDK 17** for Android development

## Knowledge Database Building Process

### 1. Setting up Python Dependencies

```bash
# Navigate to tools directory
cd tools

# Install required packages
pip install -r requirements.txt
```

### 2. Preparing PDF Source Files

Place all PDF legal documents in the `pdf_source/` directory:
```
pdf_source/
├── contract_document.pdf
├── legal_act.pdf
├── regulations.pdf
└── ...
```

### 3. Building the Database

#### Option A: Build with Full Processing (Recommended)
```bash
# Run the full database builder
python knowledge_db/build_knowledge_db.py
```

#### Option B: Generate Demo Database (For Testing)
```bash
# Run the demo database generator
python generate_demo_db.py
```

### 4. Database Output

The built database will be placed at:
```
app/src/main/assets/databases/knowledge.db
```

This file will be automatically included in the Android build and loaded via Room's `createFromAsset()`.

## Database Schema

### Core Tables

#### `documents`
- `id` (TEXT PRIMARY KEY): Unique document identifier
- `name` (TEXT): Document name
- `page_count` (INTEGER): Number of pages

#### `chunks`
- `id` (TEXT PRIMARY KEY): Unique chunk identifier  
- `document_name` (TEXT): Name of parent document
- `page_number` (INTEGER): Page where chunk appears
- `content` (TEXT): Text content of chunk
- `token_count` (INTEGER): Number of tokens in content
- `embedding` (BLOB): Vector embedding for semantic search

#### `fts_chunks` (Virtual Table)
FTS5 virtual table for full-text search with:
- `documentName` (TEXT): Document name for search
- `pageNumber` (UNINDEXED): Page number (not searchable)
- `content` (TEXT): Full content for search

## Search Functionality

The database supports both:
1. **FTS5 Search**: Full-text search capabilities using `fts_chunks` virtual table
2. **Semantic Search**: Vector embeddings for meaning-based matching

## Testing the Database

After building, you can test the FTS5 functionality by running SQL queries directly on the database:

```sql
-- Simple keyword search
SELECT * FROM fts_chunks WHERE fts_chunks MATCH 'section';

-- Search with snippet highlighting
SELECT c.document_name, snippet(fts_chunks, 2, char(2), char(3), '…', 24) 
FROM fts_chunks JOIN chunks c ON c.rowId = fts_chunks.rowid 
WHERE fts_chunks MATCH 'Act';
```

## Build Configuration

The Android app is configured to load the database from assets using Room:
```kotlin
// In DatabaseModule
val db = Room.databaseBuilder(
    context,
    KnowledgeDatabase::class.java,
    "knowledge.db"
).createFromAsset("databases/knowledge.db")
.build()
```

## Troubleshooting

### Common Issues

1. **Missing Dependencies**: Ensure all Python packages from `requirements.txt` are installed
2. **Permission Denied**: Check that the build script has write permissions to `app/src/main/assets/databases/`
3. **OCR Failures**: If PDF text extraction fails, OCR will attempt to process the page

### Verification

After building, verify the database contains expected data:
```bash
# Check database structure
sqlite3 app/src/main/assets/databases/knowledge.db ".schema"

# Verify FTS5 table exists
sqlite3 app/src/main/assets/databases/knowledge.db "SELECT name FROM sqlite_master WHERE type='table' AND name='fts_chunks';"

# Run test query
sqlite3 app/src/main/assets/databases/knowledge.db "SELECT * FROM fts_chunks WHERE fts_chunks MATCH 'sample' LIMIT 5;"
```

## Architecture Notes

This implementation follows the architecture described in Phase 2 of the platform design:
- Uses FTS5 for fast full-text search
- Supports pre-built database with no runtime schema modification
- Supports external content indexing via `content='chunks'`
- Maintains the clean separation between document metadata and searchable content