# Knowledge Database Contract

This document describes the schema and contract for the SQLite database used in the Offline AI Platform for legal document search.

## Database Structure

### Tables

#### `documents`
Stores metadata about legal documents.

| Column | Type | Description |
|--------|------|-------------|
| id | TEXT PRIMARY KEY | Unique identifier for the document |
| name | TEXT | Name of the document |
| page_count | INTEGER | Number of pages in the document |

#### `chunks`
Stores processed text chunks from legal documents with their metadata.

| Column | Type | Description |
|--------|------|-------------|
| id | TEXT PRIMARY KEY | Unique identifier for the chunk |
| document_name | TEXT | Name of the document this chunk belongs to |
| page_number | INTEGER | Page number where this chunk appears |
| content | TEXT | The text content of the chunk |
| token_count | INTEGER | Number of tokens in the content |
| embedding | BLOB | Vector embedding for semantic search |

#### `fts_chunks` (Virtual Table)
FTS5 virtual table for full-text search.

| Column | Type | Description |
|--------|------|-------------|
| documentName | TEXT | Document name for search |
| pageNumber | UNINDEXED | Page number (not searchable) |
| content | TEXT | Full content for search |

## FTS5 Configuration

The `fts_chunks` virtual table is configured with:
- Tokenizer: `unicode61 remove_diacritics 2`
- Content: `chunks` table
- Content rowid: `rowId` (maps to `chunks.id`)
- Column `pageNumber` is marked as `UNINDEXED` to prevent false matches

## Search Capabilities

### FTS5 Queries
Search across document names, page numbers, and content using the `fts_chunks` table:
```sql
SELECT c.id, c.document_name, c.page_number, 
       snippet(fts_chunks, 2, char(2), char(3), '…', 24) AS snippet,
       bm25(fts_chunks, 5.0, 0.0, 1.0) AS score
FROM fts_chunks JOIN chunks c ON c.rowId = fts_chunks.rowid
WHERE fts_chunks MATCH ?
ORDER BY score, c.rowId
LIMIT ?
```

## Indexing Strategy

### Page Number Handling
Page numbers are stored but not indexed. This prevents queries like "3" from matching all chunks on page 3.

### Content Indexing
All searchable content is indexed through the FTS5 virtual table with `unicode61` tokenizer.

### Document Name Boosting
Document names are boosted by a factor of 5 in BM25 ranking calculations.

## Query Guidance

### Best Practices
1. Search terms should be space-separated for AND logic
2. Phrases should be enclosed in quotes for exact matching
3. Use wildcards with asterisk (*) for prefix matching
4. Avoid overusing special characters in queries

### Example Queries
- `"Section 3(a)"` - Exact phrase match
- `"Section" "3"` - Both terms present
- `"Section"*` - Prefix matching
- `term1 term2` - AND logic between terms

## Sample Data Structure

The database expects:
1. PDF files in `./pdf_source/` directory
2. Each PDF is processed into chunks of ~500 tokens with 50-token overlap
3. Each chunk gets an embedding vector computed with `all-MiniLM-L6-v2` model
4. Document metadata is preserved for display purposes

## Asset Packaging

The final database file `knowledge.db` should be placed in:
`app/src/main/assets/databases/`