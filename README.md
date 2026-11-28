# Offline AI Platform - Document Search

This is a modular Android application for local document management with full-text search capabilities.

## Project Structure

### Core Modules

1. **`core/database`** - Room database with FTS5 search
   - Document and Chunk entities with FTS5 virtual table support
   - DAO with search query support
   - FTS5 query builder and snippet builder

2. **`core/document-engine`** - PDF processing and text extraction
   - PDF text extraction with PdfBox-Android
   - Text chunking with 500-token windows and 50-token overlap
   - Document ingestion pipeline

3. **`app`** - User interface with search capabilities
   - Jetpack Compose UI for document management
   - Search functionality with search bar and results
   - Import PDF capability

## FTS5 Search Implementation

### Features
- Full-text search using SQLite FTS5 virtual table
- BM25 ranking algorithm for relevance scoring
- Case-insensitive search with Unicode support
- Tokenized text with stemming disabled for exact matches
- Search snippets with highlighted matches

### Database Schema
- The `chunks` table has a `rowId` field for FTS5 external content support
- Virtual table `fts_chunks` built with FTS5
- Triggers to maintain synchronization between `chunks` and `fts_chunks`
- Migration from v1 to v2 that creates the FTS5 table

### Usage
1. Import PDF documents using the "Import PDF" button
2. Search with the text field at the top of the screen
3. View search results with document name, page number and content snippets

## Key Components

### Database
- `Fts5QueryBuilder.kt` - Builds FTS5 MATCH queries with sanitized terms
- `SnippetBuilder.kt` - Creates content snippets for search results
- `DocumentRepositoryImpl` - Provides searchKeywords() method
- `AppDatabase.kt` - Added migration to v2 with FTS5 support
- `DocumentDao.kt` - Added searchChunks() method with RawQuery

### UI
- `DocumentsViewModel` - Manages search queries and results
- `DocumentsScreen` - Displays search bar and results
- `SearchResultItem` - Data class for search results

## Search Functionality

### Search Terms
- Supports multi-word search with AND logic: "court case" finds documents with both terms
- Terms are sanitized to escape FTS5 special characters
- Results are ranked using BM25 with configurable weights

### Content Display
- Snippets show approximately 160 characters around matched terms
- Matches are highlighted in results
- Full document metadata (name and page number) is shown

## Building & Testing

To compile this project:
1. Install Android Studio with JDK 17
2. Open the project in Android Studio
3. Run `./gradlew build` to test the compilation

## Dependencies

- Room Database
- Hilt for dependency injection
- PdfBox-Android for PDF text extraction
- Jetpack Compose for UI
- JUnit for unit tests

## Files Created

### Core Modules
- `DocumentRepositoryImpl.kt` - Added searchKeywords() functionality
- `Fts5QueryBuilder.kt` - FTS5 query builder and sanitizer
- `SnippetBuilder.kt` - Content snippet generation
- `AppDatabase.kt` - Added FTS5 v2 migration
- `DocumentDao.kt` - Added searchChunks() method

### Client UI
- `DocumentsViewModel.kt` - Added search state and functionality
- `DocumentsUiState.kt` - Added search result types
- `DocumentsScreen.kt` - Added search UI components

### Tests
- `Fts5QueryBuilderTest.kt` - Tests for query builder
- `SnippetBuilderTest.kt` - Tests for snippet generation
- `DocumentRepositoryImplTest.kt` - Tests for repository search
- `TextChunkerTest.kt` - Tests for text chunking (Phase 1 requirement)

## Known Limitations

- The FTS5 library needs to be compatible with the Android SQLite version 
- FTS5 results might show differences across Android versions
- The search functionality only searches document content, not names directly