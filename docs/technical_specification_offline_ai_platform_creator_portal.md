# Technical Specification — Offline AI Platform & Creator Portal

## 1. System Overview & Architectural Topology

The **Offline AI Platform** comprises two coupled subsystems that build and run offline, citation-grounded knowledge packs:

1. **Creator Portal & Ingestion Pipeline (`creator-portal/`, `tools/knowledge_db/`)**:
   * **Backend (`creator-portal/backend/`)**: FastAPI application managing asynchronous build jobs, startup readiness checks, local GGUF enrichment, candidate mining, live per-page extracted text/diff streaming, and optional isolated Android staging.
   * **Frontend (`creator-portal/frontend/`)**: Zero-build static single-page application (`index.html`, `app.js`, `styles.css`) served directly by FastAPI at `/` or standalone via `python -m http.server`.
   * **Ingestion Engine (`tools/knowledge_db/`)**: Multi-format document extractor, OCR resolver (PyMuPDF + Tesseract/Poppler), Step 1B sentence/window spelling cleaner, chunker, and SQLite/Room database builder (`all-MiniLM-L6-v2` 384-d embeddings + FTS4 index).
2. **Android Offline RAG Application (`app/`, `core/*`, `benchmark/`)**:
   * Multi-module Kotlin + Jetpack Compose + Hilt application reading pre-packaged `knowledge.db`, `manifest.json`, and `aliases.json` from assets (`app/src/main/assets/`), executing hybrid FTS4 + vector Reciprocal Rank Fusion (`RRF`) retrieval, and streaming on-device quantized GGUF inference via `llama.cpp` JNI (`libllama.so`).

### Protected Repository Assets

Portal jobs, CLI runs with explicit `--output-dir`, and automated test suites **never** mutate pre-packaged repository assets:
* `app/src/main/assets/manifest.json`
* `app/src/main/assets/aliases.json`
* `app/src/main/assets/databases/knowledge.db`

---

## 2. Local Setup, Run Commands & Deployment

### 2.1 Running the Creator Portal Locally

```bash
# 1. Start the FastAPI backend (serves both API and static frontend at /)
cd creator-portal/backend
WORK_DIR=/tmp/creator-portal-live .venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

```powershell
# Windows PowerShell equivalent
cd creator-portal\backend
$env:WORK_DIR = "$env:TEMP\creator-portal-live"
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

* **Unified Web UI**: `http://127.0.0.1:8000/`
* **OpenAPI / Swagger Docs**: `http://127.0.0.1:8000/docs`
* **Health Endpoint**: `http://127.0.0.1:8000/health`
* **Split Frontend Dev Server (optional)**:
  ```bash
  cd creator-portal/frontend
  python -m http.server 5173
  # Open http://127.0.0.1:5173 (resolves API via ?api=, localStorage, origin /health probe, or 127.0.0.1:8000)
  ```

### 2.2 Running the Test Suite & Standalone CLI Tools

```bash
# Backend & pipeline unit/integration tests
cd creator-portal/backend
.venv/bin/python -m pytest -q

# Standalone knowledge.db ingestion (always pass explicit --source-dir and --output-dir)
python tools/knowledge_db/build_knowledge_db.py \
  --source-dir /path/to/docs \
  --output-dir /tmp/pack_out

# Standalone documents.json & aliases.json generation + synonym mining
python creator-portal/backend/build_db_jsons.py \
  --source-dir /path/to/docs \
  --output-dir /tmp/pack_out
```

### 2.3 Environment Variables Reference (`app/config.py`)

| Variable | Default | Description |
| :--- | :--- | :--- |
| `WORK_DIR` | `./data` | Root directory for per-job isolated workspaces (`{WORK_DIR}/jobs/{job_id}/`). |
| `FRONTEND_DIR` | `../frontend` | Path to static frontend files served at `/` by FastAPI. |
| `INGESTION_COMMAND` | *(in-process builder)* | Optional external command template supporting `{source_dir}`, `{output_dir}`, `{job_id}`. |
| `ENABLE_ANDROID_BUILD` | `false` | Enables staged Gradle APK/AAB builds after pack generation. |
| `ANDROID_BUILD_TASK` | `debug` | Gradle build variant when Android build is enabled (`debug`, `release`, `bundleRelease`). |
| `ENABLE_LLM_ENRICHMENT` | `true` | Enables local GGUF enrichment (set `false` in unit tests via `conftest.py`). |
| `LLM_MODEL_PATH` | `backend/models/enrichment.gguf` | Path to local GGUF model file (resolved relative to `backend/` if relative). |
| `LLM_CONTEXT_TOKENS` | `2048` | Context window size (`n_ctx`) for `LocalGGUFBackend`. |
| `LLM_THREADS` | `0` (`max(1, cpu_count - 1)`) | CPU thread count for local inference. |
| `LLM_BATCH_SIZE` | `24` | Candidate batch size per LLM enrichment prompt. |
| `LLM_MAX_TOKENS` | `320`–`768` | Maximum completion tokens per call (`temperature=0.0`, `top_p=1.0`). |
| `LLM_PROMPT_CHAR_BUDGET` | `5000` | Maximum prompt character budget per batch call. |
| `LLM_MAX_CANDIDATES` | `120` | Maximum mined synonym candidates evaluated per job. |
| `LLM_SAMPLE_CHUNKS` | `6` | Number of representative chunks sampled for persona/rules grounding. |
| `LLM_MAX_DROP_RATIO` | `0.5` | Guardrail threshold flagging suspiciously high LLM drop ratios. |
| `LLM_BUDGET_SECONDS` | `300` | Inter-batch wall-clock time budget (`<= 0` disables limit). |
| `LLM_QUALITY_CHECK_ENABLED` | `true` | Enables sampled text quality assessment (`ok`, `low`, `garbled`). |
| `LLM_QUALITY_SAMPLE_PAGES` | `10` | Number of extracted pages sampled for quality assessment. |
| `TESSERACT_CMD` | *(auto-resolved)* | Explicit path to `tesseract` binary (falls back to `tools/ocr/` then `PATH`). |
| `POPPLER_PATH` | *(auto-resolved)* | Explicit path to Poppler `bin/` (`pdftoppm`) directory. |
| `ANDROID_HOME` / `ANDROID_SDK_ROOT` | *(env or `local.properties`)* | Android SDK path propagated into staged Gradle builds. |

---

## 3. Backend Services & Pipeline Architecture

### 3.1 Per-Job Directory Isolation (`app/services/storage.py`)

Each job is isolated under `{WORK_DIR}/jobs/{job_id}/`:

```text
{WORK_DIR}/jobs/{job_id}/
├── source/                  # Sanitized uploaded source files
├── output/
│   ├── manifest.json        # Pack manifest (creator fields + auto-suggestions + provenance)
│   ├── documents.json       # Per-document metadata (filename, title, pages, hash)
│   ├── aliases.json         # Titles, bodyTerms, mined synonyms, concepts, dropped blocklist
│   ├── knowledge.db         # SQLite Room v3 database (documents, chunks, embeddings, fts_chunks)
│   ├── audit_extraction.json# Raw pre-cleanup + post-Step-1B text per unit
│   ├── live_text.json       # Live per-page extraction state & Step 1B diffs
│   └── llm_enrichment.json  # Audit sidecar (excluded from output_files and APK staging)
├── inputs.json              # Submitted form fields & options
└── job_state.json           # Persisted JobRecord state
```

### 3.2 Worker Lifecycle & Startup Recovery (`app/workers/build_worker.py`, `app/main.py`)

* **Startup Recovery**: On FastAPI lifespan startup, any persisted job left in `RUNNING` state from a prior process crash is transitioned to `CANCELLED`.
* **Stage Transitions**:
  `validating_inputs` → `generating_manifest` → `ingesting_documents` → `generating_db_jsons` / `enriching_pack` → *(optional `awaiting_review` pause)* → *(optional `building_android_apk`)* → `completed` / `failed` / `cancelled`.
* **Windows `MAX_PATH` Staging (`app/services/android_builder.py`)**: Copies the repository into a compact 12-character hashed staging directory name under staging root to stay within Windows' 260-character path limit, copies `manifest.json`, `aliases.json`, `documents.json`, and `knowledge.db` into staging `app/src/main/assets/`, and runs `./gradlew` without modifying the main repository.

### 3.3 Startup Readiness Gate (`app/services/readiness.py`)

Executed at startup and on demand via `POST /health/recheck`:

1. **Python & Packages**: Python `>= 3.11` plus `llama_cpp`, `sentence_transformers`, `sqlite3`, `fitz` (PyMuPDF), `docx`, `openpyxl`, `pptx`.
2. **Android Build Toolchain** *(when `ENABLE_ANDROID_BUILD=true`)*: Java `>= 17`, `ANDROID_HOME` / `ANDROID_SDK_ROOT`, `build-tools`, and `adb`.
3. **SQLite**: Temporary database creation and write check.
4. **OCR Binaries**: `tesseract` and Poppler `pdftoppm` version checks via env vars, `tools/ocr/`, or `PATH`.
5. **Models**: `all-MiniLM-L6-v2` availability and `enrichment.gguf` readability/size check.
6. **System Resources**: Free disk space `> 2 GB` and available RAM `> 4 GB`.
7. **Singleton Lifecycle**: When readiness passes and `ENABLE_LLM_ENRICHMENT=true`, `LocalGGUFBackend` is loaded **once** into RAM (keyed by `(resolved_path, context_tokens, threads)`), reused across all jobs and Step 1B batches, and released only on portal shutdown.

### 3.4 REST API Endpoints

| Method | Path | Description |
| :--- | :--- | :--- |
| `GET` | `/health` | Returns `{ready, status, work_dir, readiness, llm}` without reloading models. |
| `POST` | `/health/recheck` | Re-evaluates readiness checks and loads `LocalGGUFBackend` singleton once if newly ready. |
| `POST` | `/api/jobs` | Creates a job from multipart `files` and form fields (`display_name`, `package_id`, `primary_subject`, `version`, `role_persona`, `role_persona_style`, `domain_rules`, `sample_questions`, `review_before_build`). |
| `GET` | `/api/jobs` | Lists persisted jobs (`JobSummary` array). |
| `GET` | `/api/jobs/{job_id}` | Returns full `JobStatusResponse` (status, step, progress metrics, ETA, VLM status, logs, manifest, outputs). |
| `GET` | `/api/jobs/{job_id}/text` | Query `?page=N`: returns `{page, engine, confidence, garbled, text_preview, text_full, final_text, step1b_diffs}` from live state first, falling back to `audit_extraction.json` / `knowledge.db`. |
| `GET` | `/api/jobs/{job_id}/review` | Returns current `manifest.json`, `aliases.json`, `documents.json`, and candidate verdicts for review. |
| `PUT` | `/api/jobs/{job_id}/review` | Persists creator edits, candidate approvals/drops (`override_drop` supported), and `bodyTermVerdicts`. |
| `POST` | `/api/jobs/{job_id}/continue-build` | Resumes a review-paused job using reviewed artifacts. |
| `POST` | `/api/jobs/{job_id}/retry-llm` | Retries failed LLM enrichment batches on a job. |
| `POST` | `/api/jobs/{job_id}/cancel` | Sets cancellation flag so the worker halts at the next checkpoint. |
| `GET` | `/api/jobs/{job_id}/output/{filename}` | Downloads generated artifacts from `output/`. |
| `GET` | `/api/projects` & `/api/projects/{package_id}` | Lists and inspects projects grouped by `package_id`. |

---

## 4. Document Ingestion, Step 1B Cleanup & Chunking (`tools/knowledge_db/`)

### 4.1 Supported Formats (24 Extensions)

* **Documents**: `.pdf`, `.docx`, `.doc`, `.odt`, `.rtf`, `.txt`, `.md`
* **Spreadsheets**: `.xlsx`, `.xls`, `.csv`, `.ods`
* **Presentations**: `.pptx`, `.ppt`, `.odp`
* **Images (OCR)**: `.jpg`, `.jpeg`, `.png`, `.tiff`, `.webp`, `.bmp`, `.heic`
* **Markup & Archives**: `.html`, `.htm`, `.zip` (with path-traversal guards and `__MACOSX`/dotfile skipping)

### 4.2 Extraction & Mojibake Repair (`tools/knowledge_db/extractors/`)

* **PDF Extraction (`pdf.py`)**: Extracts native text per 1-based page via PyMuPDF (`fitz`). Runs OCR on low-text pages and merges non-duplicate OCR lines on mixed native+image pages.
* **Encoding Repair**: `fix_mojibake()` repairs broken CP437/CP1252-decoded UTF-8 sequences (e.g., `â€™` → `’`, `Ã©` → `é`) only when mojibake character count strictly decreases.

### 4.3 Step 1B Sentence/Window Spelling Cleanup (`extractors/spelling.py`)

Step 1B runs **only** on `ocr` and `mixed` units (native units are skipped) before chunking, guaranteeing **zero dropped units or chunks** (`cleaned_text == raw_text` if all windows skip):

1. **Wrapped-Line Rejoining**: Joins soft-wrapped prose lines while keeping URLs, file/UNC paths, CLI commands/code, and standalone page counters unmerged.
2. **Sentence & 40-Word Window Splitting**: Splits on sentence terminators (preserving exact whitespace separators) and slices sentences `> 40` words at word boundaries (`MAX_WINDOW_WORDS = 40`).
3. **Structural `needs_fix(window)` Gate** *(no hardcoded domain word lists)*:
   * Skips empty windows (`"empty window"`).
   * Skips non-Latin scripts (`"non-English script"` — Kannada, Devanagari, Tamil, Telugu, Malayalam, Bengali, Gujarati, Gurmukhi, Odia).
   * Skips non-prose windows (`"not prose text"` — `< 5` words for long gate, `< 3` alphabetic words, `> 30%` symbol ratio, URLs/paths/commands).
   * Skips OCR/handwriting fragments (`"fragment, not prose"` — `> 50%` single-char tokens excluding `"I"`/`"a"`, `> 40%` symbol/number tokens, or `< 2` ASCII alphabetic words `>= 3` chars in short `< 5`-token windows).
   * Skips unrecoverable OCR noise (`"too garbled to fix safely"` — `> 30%` suspect tokens when `total_tokens >= 5`, or `>= 2` suspects and `> 30%` when `total_tokens < 5`).
   * Routes to `LocalGGUFBackend` only when structural suspect signals exist (intra-word Latin diacritics `U+00C0–U+017F`, fused digits like `appl1cant`, intra-word symbols, `3+` repeated letters, or OCR token confidence `< 70`), while excluding legitimate codes (`Qwen3`, `9B`, `B2B`, `v2`), decimals (`3.14`), hyphenated compounds, and contractions.
4. **Per-Window Post-LLM Safety Guard**: Accepts a corrected window **only** if `abs(word_delta) <= 2`, all numeric tokens are preserved unchanged, and character length delta `< 10%`; otherwise falls back to the window's raw text.

### 4.4 Step 1C Chunking & Embeddings (`build_knowledge_db.py`)

* Splits text at sentence boundaries into `~500`-token chunks with `50`-token overlap, keeps markdown/structured tables intact when within budget (or splits on row boundaries without cutting rows), carries detected section headings across chunks, and folds tiny trailing/leading fragments.
* Encodes each chunk with `sentence-transformers/all-MiniLM-L6-v2` (**locked at 384 float32 dimensions**; aborts with `EMBEDDING MODEL LOCK VIOLATION` on dimension mismatch).

---

## 5. Data Contracts & Schemas

### 5.1 SQLite / Room v3 Database Schema (`knowledge.db`)

Built with `PRAGMA journal_mode = DELETE`, `PRAGMA user_version = 3`, and verified via `PRAGMA integrity_check`:

```sql
CREATE TABLE documents (
    id TEXT PRIMARY KEY NOT NULL,
    name TEXT NOT NULL,
    page_count INTEGER NOT NULL
);

CREATE TABLE chunks (
    rowId INTEGER PRIMARY KEY AUTOINCREMENT NOT NULL,
    id TEXT NOT NULL UNIQUE,
    document_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    document_name TEXT NOT NULL,
    page_number INTEGER NOT NULL,
    content TEXT NOT NULL,
    token_count INTEGER NOT NULL
);
CREATE INDEX index_chunks_document_id ON chunks(document_id);

CREATE TABLE embeddings (
    chunk_id TEXT PRIMARY KEY NOT NULL,
    embedding BLOB NOT NULL
);

CREATE VIRTUAL TABLE fts_chunks USING fts4(
    content,
    tokenize=porter
);
-- Populated with explicit rowid parity:
INSERT INTO fts_chunks(docid, content) SELECT rowId, content FROM chunks;
```

### 5.2 `manifest.json` Schema

```json
{
  "package_id": "example_pack_v1",
  "display_name": "Example Knowledge Pack",
  "primary_subject": "General Reference",
  "version": "1.0.0",
  "description": "",
  "database_file": "databases/knowledge.db",
  "embedding_model": "all-MiniLM-L6-v2",
  "embedding_dimensions": 384,
  "role_persona": "You are a General Reference assistant. Answer clearly and concisely.",
  "role_persona_style": "Answer clearly and concisely.",
  "role_persona_source": "auto",
  "role_persona_needs_review": true,
  "role_persona_evidence": [],
  "domain_rules": "Answer only from the provided context. Cite [Document Name, Page X].",
  "domain_rules_source": "auto",
  "domain_rules_needs_review": true,
  "domain_rules_evidence": [],
  "sample_questions": []
}
```

* **Creator Precedence**: Any non-empty field supplied by the creator sets `*_source = "creator"` and `*_needs_review = false` and is never overwritten by auto-suggestions.

### 5.3 `aliases.json` Schema (v2)

```json
{
  "schema_version": 2,
  "titles": {
    "document.pdf": ["Document Title", "DT"]
  },
  "bodyTerms": {
    "document.pdf": ["distinctive phrase one", "distinctive phrase two"]
  },
  "bodyTermVerdicts": {
    "document.pdf": {
      "distinctive phrase one": "keep"
    }
  },
  "synonyms": [
    {
      "id": "syn-0001",
      "term": "sanction",
      "expands_to": ["permission", "approval"],
      "status": "approved",
      "needs_review": false,
      "edited": false,
      "pattern": "definition",
      "confidence": 0.85,
      "occurrences": 12,
      "direction": "user_to_doc",
      "evidence": [
        {
          "chunk_id": "42",
          "document": "document.pdf",
          "page": 3,
          "snippet": "...sanction means permission granted by the authority...",
          "pattern": "definition"
        }
      ],
      "llm": {
        "verdict": "keep",
        "reason": "Explicit definitional equivalence in context",
        "backend": "local",
        "model": "enrichment.gguf"
      }
    }
  ],
  "concepts": [],
  "dropped": []
}
```

* **Runtime Filtering (`LlmViewModel.kt` / `AliasTable`)**: Loads **only** entries where `status == "approved"` and `needs_review == false`. Unreviewed `"auto"` and `"dropped"` entries are excluded from query expansion.
* **Candidate Mining (`synonym_miner.py`)**: Extracts generic structural candidates (`Phrase (ABBR)`, `X means / shall mean / includes Y`, and co-occurrence pairs) with pre-checks that reject formulas, dates/versions (`24/7`, `2026/12/01`, `v1/2`), slash-joined concepts (`TCP/IP`, `A/B`), and OCR fragments.

### 5.4 `documents.json` & `audit_extraction.json`

* **`documents.json`**: Array of `{ "filename": "...", "title": "...", "pages": 12, "hash": "<sha256>" }`.
* **`audit_extraction.json`**: Array of `{ "document": "...", "unit": "page 1", "source": "native|ocr|mixed", "raw_text": "...", "cleaned_text": "...", "cleanup_status": "skipped|applied|discarded", "applied_sentences": 0, "skipped_sentences": 0, "discarded_sentences": 0 }`.

---

## 6. Android Application Architecture (`app/`, `core/*`)

* **Modules**:
  * `:app`: Jetpack Compose UI (`AnswerScreen`, document browser), `LlmViewModel`, `PromptBuilder`, `LlmOrchestrator`, `GenerateAnswerUseCase`, Hilt DI.
  * `:core:database`: `KnowledgeDatabase` (Room v3, `createFromAsset("databases/knowledge.db")`), `DocumentDao`, `ChunkDao`, `EmbeddingDao`, `ChatHistoryDao`, `HybridSearchEngine`, `OnDeviceEmbedder`.
  * `:core:document-engine`: `llama.cpp` JNI bridge (`libllama.so`, `arm64-v8a`, 16 KB page alignment via `zipalign -P 16`).
  * `:core:model-manager`: `ModelManager` & `LlamaPresets` (hardware RAM inspection via `ActivityManager.MemoryInfo` for GGUF tier selection).
  * `:core:telemetry`: `TelemetryDao` + `WorkManager` batch flush (`NetworkType.CONNECTED`) using persistent anonymous device UUID.
  * `:benchmark`: `BaselineProfileGenerator` + `profileinstaller`.
* **Hybrid Retrieval (`HybridSearchEngine.kt` / `DocumentRepository.kt`)**:
  * Runs FTS4 keyword search (`MATCH 'token*'`) and 384-d cosine vector search in parallel, fuses ranks via Reciprocal Rank Fusion (`RRF`, $k = 60$), applies numeric/reference boosts, down-ranks TOC/index chunks when body chunks exist, and enforces per-page and per-document chunk caps (`MAX_CHUNKS_PER_DOCUMENT`).
* **Grounded Generation (`LlmViewModel.kt` / `LlamaCppEngine.kt`)**:
  * Builds a context-budgeted prompt with strict grounding instructions (`[Document Name, Page X]` citation format and explicit refusal when context lacks the answer) and streams tokens asynchronously on `Dispatchers.IO` while recording TTFT (ms), tokens/sec, and peak RAM.