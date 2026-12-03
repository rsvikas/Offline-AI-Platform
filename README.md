# Offline AI Platform - Document Search

This is a modular Android application for local document management with full-text search capabilities.

## Creator Portal - What it is, How to use, How to run, How to share

### What is Creator Portal?

Creator Portal is a web portal that runs on your laptop. You open it in a browser.

You upload documents, it makes a knowledge DB from them, you review it, then it builds an Android APK. That APK is a small offline app that can answer questions only from your documents, using a local LLM on the phone.

It is not only a document search app. Document search is one part inside it.

### What is it used for?

Use it when you have many documents on one subject and you want a simple app for them. Examples:
- A law book, a textbook, a manual, office rules
- User uploads the PDFs, portal makes the knowledge DB, then builds the APK
- Other people install the APK and ask questions, it answers from those documents only

It is made to be generic. You can change the documents, the same portal makes a new app for a new subject.

### How to use it - 4 steps

1. Upload documents - Upload PDF files in the portal. It does OCR, cleaning, chunking, embedding.
2. Check App Details - Give app name, role, what the app should do.
3. Review manifest / aliases / synonyms - Check what the portal found. You can add or edit, then approve. No technical JSON to read.
4. Build APK - Press Build My App. Portal builds the APK. Install it on Android phone and ask questions.

Keep 2 PowerShell windows open while testing: one for backend, one for tunnel. Do not close them.

### How to run full portal on another laptop - from Git

Use this when you want to run the same portal on a new laptop, only from 【entity-GitHub¦canonical_name=GitHub】. Do not copy the whole old folder.

What 【entity-GitHub¦canonical_name=GitHub】 has and does not have:

In Git:
- Creator Portal frontend and backend code and tests
- Android app Kotlin code
- Core engine code
- Tools code for OCR and Knowledge DB
- Test PDFs in pdf_source/

NOT in Git, install separately on new laptop:
- enrichment.gguf in creator-portal/backend/models/ - No direct link, this is your renamed 2.38 GB file. Best: copy from old laptop via pen drive. If fresh: download any 4B Q4_K_M GGUF from official ggml-org on Hugging Face, rename to enrichment.gguf.
- RapidOCR ONNX models in tools/ocr/models/ - 3 .onnx files. Best: copy whole tools/ocr/models/rapidocr/ folder from old laptop. Official list: https://github.com/RapidAI/RapidOCR/blob/main/python/rapidocr/default_models.yaml
- Poppler in tools/ocr/ - Download from https://github.com/oschwartz10612/poppler-windows/releases - unzip, put bin/pdftoppm.exe in tools/ocr/poppler/ . Or: winget install --id oschwartz10612.Poppler -e
- 【entity-Tesseract¦canonical_name=Tesseract】 in tools/ocr/ - Download from https://github.com/UB-Mannheim/tesseract/wiki - install 【entity-tesseract¦canonical_name=Tesseract】-ocr-w64-setup-5.5.3.20260724.exe . Or: winget install UB-Mannheim.TesseractOCR . Put 【entity-tesseract¦canonical_name=Tesseract】.exe in tools/ocr/【entity-tesseract¦canonical_name=Tesseract】/
- Python venv, .venv - No download for .venv. First install Python 3.11 from https://www.python.org/downloads/release/python-3.11.0/ , then make it with: python -m venv creator-portal/backend/.venv

Step 1 - Clone the code:

    git clone https://github.com/rsvikas/Offline-AI-Platform.git
    cd Offline-AI-Platform

Step 2 - Install Python and backend packages. Install Python 3.11 on the new laptop. Then in the project folder:

    python -m venv creator-portal\backend\.venv
    creator-portal\backend\.venv\Scripts\Activate.ps1
    pip install -r creator-portal\backend\requirements.txt

Step 3 - Install OCR tools. Download Poppler and 【entity-Tesseract¦canonical_name=Tesseract】 once, and put them in the same places as the old laptop:
- tools\ocr\poppler\ with pdftoppm.exe inside
- tools\ocr\【entity-tesseract¦canonical_name=Tesseract】\ with 【entity-tesseract¦canonical_name=Tesseract】.exe inside

Set POPPLER_PATH and TESSERACT_CMD to those folders. These are not in Git.

Step 4 - Copy models, do not download from Git. Git has no models. Copy from old laptop via pen drive or Drive, it is faster than downloading again:
- Copy enrichment.gguf 2.38 GB to creator-portal\backend\models\
- Copy tools\ocr\models\rapidocr\ folder if you made it

Keep only enrichment.gguf in backend/models/. Do not push GGUF files to GitHub. GitHub will fail above 100 MB. Models are loaded from local disk when needed. They are not downloaded on every session.

Step 5 - Start the portal backend. Keep this window open. In first PowerShell:

    creator-portal\backend\.venv\Scripts\Activate.ps1
    python -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --app-dir creator-portal\backend

Check it says readiness 13/13 and enrichment.gguf ready. Test in browser: http://127.0.0.1:8000

Step 6 - Start Cloudflare Tunnel. Install once on new laptop:

    winget install Cloudflare.cloudflared

Then in second PowerShell, keep it open:

    cloudflared tunnel --url http://127.0.0.1:8000

It will give you a new Quick Tunnel link like https://something.trycloudflare.com. That is your portal link for that day.

Quick Tunnel link changes on every restart. It is only for testing. For a fixed link, you need a domain plus a Named Tunnel.

### How to share it with others via tunnel

1. Keep backend window open and tunnel window open. Laptop must stay on, on charger, not sleep.
2. Copy the tunnel link from the second window.
3. Send that link to test users. Tell them: open link, upload a small PDF, check 2. App Details and 3. Build Status.
4. If you close the tunnel, the link stops. Start tunnel again to get a new link.
5. For a fixed link that does not change, buy a domain once, then point portal.yourname.com to the Tunnel. Domain is only a name, it has no CPU or storage. CPU and storage come from your laptop now, and from the VM later.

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

