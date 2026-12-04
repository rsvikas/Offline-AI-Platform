# Release Notes — Offline AI Platform & Creator Portal

This document provides a chronological record of major milestones, architectural changes, bug fixes, and feature releases across the **Android Offline RAG Application**, the **Knowledge Database Ingestion Pipeline**, and the **Creator Portal**.

---

## Phase 1 — Android Foundation & Pre-Packaged Knowledge Database

### v0.1.0 — Modular Android Scaffolding & Pre-Packaged SQLite Foundation
* **Multi-Module Architecture**: Established core modules (`:app`, `:core:database`, `:core:document-engine`, `:core:model-manager`, `:core:telemetry`, `:benchmark`) with Hilt dependency injection and Kotlin Coroutines.
* **Pre-Packaged Room Database (`KnowledgeDatabase`)**:
  * Replaced runtime PDF import pipelines on-device with pre-packaged SQLite asset loading (`createFromAsset("databases/knowledge.db")`).
  * Defined `DocumentEntity`, `ChunkEntity` (with `snake_case` `@ColumnInfo` mappings: `document_id`, `document_name`, `page_number`, `token_count`), `DocumentDao`, and `ChunkDao`.
  * Built the initial document browser (`DocumentsScreen`, `DocumentsViewModel`) displaying library stats and document metadata.

### v0.2.0 — Full-Text Search (FTS) & Keyword Ranking
* **SQLite FTS Integration & Migrations**:
  * Added `fts_chunks` virtual table (`tokenize=porter`) with rowid parity against `chunks(rowId)` and `MIGRATION_2_3` so pre-packaged databases retain indexed chunks and embeddings without destructive loss.
  * Implemented `DocumentRepositoryImpl.searchKeywords()` with stop-word filtering, numeric/reference boosts, and IDF term weighting (`Math.log(totalDocs / (df + 1.0)) + 1.0`) so rare domain terms rank above common boilerplate.
  * Added per-document and per-page diversity caps (`MAX_CHUNKS_PER_DOCUMENT`, `MAX_CHUNKS_PER_PAGE`) and index/TOC down-ranking when body chunks exist.
* **Search UI**: Added debounced search bar, bolded snippet highlighting (`HighlightParser`), and empty/loading states on `DocumentsScreen`.

### v0.3.0 — On-Device Vector Embeddings & Hybrid RRF Retrieval
* **ONNX Runtime & `all-MiniLM-L6-v2` Embeddings**:
  * Integrated `com.microsoft.onnxruntime:onnxruntime-android` (`OnDeviceEmbedder`) and `EmbeddingDao` (`chunk_id TEXT PRIMARY KEY`, `embedding BLOB` in little-endian float32, 384 dimensions).
  * Updated `tools/knowledge_db/build_knowledge_db.py` to generate embeddings and FTS tables directly during pack compilation.
* **True Reciprocal Rank Fusion (`HybridSearchEngine`)**:
  * Implemented `searchSemantic()` (cosine similarity with dimension-mismatch guards) and `searchHybrid()` combining keyword and semantic ranks via Reciprocal Rank Fusion (`RRF`, $k = 60$).
  * Added dynamic context budgeting (3 chunks for short queries, up to 5 chunks for multi-sentence queries).

---

## Phase 2 — On-Device LLM Inference, Grounding Guardrails & Release Packaging

### v0.4.0 — Hardware-Aware Model Selection & `llama.cpp` Streaming Q&A
* **Hardware-Aware Model Manager (`ModelManager.kt`)**:
  * Added `ActivityManager.MemoryInfo` inspection (`selectPreset()`, `isLlmSupported()`) to automatically map devices to quantized GGUF model tiers (4 GB+ tiers vs. retrieval-only Search & Cite fallback on `< 4 GB` devices) and respond to `ComponentCallbacks2` memory trim signals.
* **Native `llama.cpp` JNI Bridge (`LlamaCppEngine` / `libllama.so`)**:
  * Wired asynchronous token streaming callbacks on `Dispatchers.IO`, configurable sampler presets (`DETERMINISTIC_RAG` with `temperature = 0.0`, `topK = 1`, `topP = 1.0`, `repeatPenalty = 1.05`, `contextLength = 4096`), and `LlmBenchmarkLogger` (TTFT in ms, tokens/sec, peak RAM).
* **Interactive Q&A & Multi-Turn Transcript (`AnswerScreen.kt`, `LlmViewModel.kt`)**:
  * Built `AnswerScreen` with real-time token streaming, auto-scroll, progress cycling (`"Searching documents..."`, `"Reading context..."`, `"Formulating answer..."`), expandable `[Document Name, Page X]` citation cards, and Room-persisted chat history (`ChatHistoryEntity` / `ChatHistoryDao`, Room `user_version = 3`).

### v0.5.0 — Grounding Guardrails, Fallback Hardening & Retrieval Diagnostics
* **Strict Grounding & Hallucination Prevention**:
  * Enforced rules-first prompt ordering with `[Document Name, Page X]` citation rules, statutory/exact naming rules, and sentence-aware context chunk truncation.
  * Added an **empty-context early guard** (`retrieveContext(q).isEmpty()` immediately returns `FALLBACK_ANSWER` without invoking `llmEngine.generate()`), a **blank-generation guard**, and `normalizeForFallbackCheck()` (`FALLBACK_CORE_NORMALIZED`) to strip punctuation, casing, and markdown so refused turns are never saved to or leaked from conversation history.
  * Restricted `formatConversationHistory()` to prior `User:` turns only so assistant responses never bleed across turns.
  * Filtered `aliases.json` loading (`AliasTable`) to entries with `status == "approved"` and `needs_review == false` only, and expanded `MAX_QUERY_TERMS` from 8 to 16 so synonym expansions reach FTS queries.
* **Structured Diagnostics (`DiagLog`)**:
  * Added additive stage timing and summary diagnostics across `DocumentRepository`, `HybridSearchEngine`, `LlmViewModel`, `LlamaCppEngine`, and `ModelManager` (`adb logcat -s DiagLog`).

### v0.6.0 — Android 15 16 KB Alignment, Macrobenchmark & Production R8 Build
* **Android 15 Compliance**: Verified 16 KB page boundary alignment (`zipalign -P 16`) across all native `.so` libraries (`libllama.so`, `libggml.so`, `libggml-base.so`, `libomp.so`, `libonnxruntime.so`).
* **ART Baseline Profiles & Release Optimization**:
  * Added `:benchmark` module (`StartupBenchmark`, `LlmStreamBenchmark`, `BaselineProfileGenerator`) and `androidx.profileinstaller`.
  * Configured R8 minification (`isMinifyEnabled = true`), resource shrinking (`isShrinkResources = true`), ProGuard keep rules for JNI/Room/telemetry entities, and CMake `-O3` symbol stripping (`-s`).

---

## Phase 3 — Creator Portal, Multi-Format Ingestion & Local GGUF Enrichment

### v1.0.0 — Creator Portal Backend, Static Web UI & Isolated Pack Pipeline
* **CLI Flags & Asset Protection (`tools/knowledge_db/build_knowledge_db.py`)**:
  * Added `--source-dir`, `--output-dir`, `--output-db`, `--db-name`, `--extract-only`, and `--audit-json`, plus an in-process `build_database()` entry point. Explicit `--output-dir` runs never touch `app/src/main/assets/`.
* **FastAPI Backend & Zero-Build Frontend (`creator-portal/`)**:
  * Built isolated per-job workspaces (`{WORK_DIR}/jobs/{job_id}/`), `manifest_builder.py` (with creator-precedence rules), `build_db_jsons.py` (`documents.json` and `aliases.json` v2), and a zero-build static SPA (`index.html`, `app.js`, `styles.css`) served from `/` or standalone HTTP.
  * Added single-URL hosting support (auto-detecting `window.location.origin` via `/health` probe), `.dockerignore`, and tunnel/VM deployment guides.
* **Optional Isolated Android Packaging (`android_builder.py`)**:
  * Added opt-in (`ENABLE_ANDROID_BUILD=false` default) Gradle APK/AAB staging using 12-character hashed staging directory names (preventing Windows `MAX_PATH` failures), `\\?\` extended-path cleanup retries, and `ANDROID_HOME` / `local.properties` propagation.

### v1.1.0 — 24-Format Extraction Registry, Mixed-Page OCR & Step 1B Spelling Cleanup
* **24-Format Pluggable Extractors (`tools/knowledge_db/extractors/`)**:
  * Added modular extractors for PDF, DOCX/DOC/ODT/RTF, TXT/MD, XLSX/XLS/CSV/ODS, PPTX/PPT/ODP, HTML/HTM, 7 image formats (JPG, JPEG, PNG, TIFF, WEBP, BMP, HEIC), and safe ZIP archives (with path-traversal guards and `__MACOSX` filtering), plus `fix_mojibake()` encoding repair.
  * Added auto-discovery for Tesseract and Poppler (`env` → repo `tools/ocr/` → `PATH`) and mixed-page OCR merging (`MIN_OCR_IMAGE_AREA_RATIO = 0.25`, `MIN_OCR_NOVEL_TOKEN_RATIO = 0.40`).
* **Step 1B Sentence/Window Structural Spelling Cleanup (`extractors/spelling.py`)**:
  * Added structural pre-filtering (`needs_fix(window)`, `MAX_WINDOW_WORDS = 40`) for OCR and mixed pages: skips non-Latin scripts, URLs/paths/commands, codes (`Qwen3`, `B2B`, `v2`), decimals, and heavily garbled fragments without hardcoded domain word lists.
  * Enforced per-window post-LLM guards (`abs(word_delta) <= 2`, exact numeric preservation, `< 10%` character length delta) and zero dropped units/chunks, recording per-unit counts in `output/audit_extraction.json`.

### v1.2.0 — Startup Readiness Gate, Local GGUF Enrichment & Synonym Miner
* **Startup Readiness Gate (`app/services/readiness.py`)**:
  * Added startup and `POST /health/recheck` checks covering Python `>= 3.11`, required packages, Java/Android SDK (when APK builds are enabled), SQLite, Tesseract/Poppler, `all-MiniLM-L6-v2`, `enrichment.gguf`, free disk (`> 2 GB`), and available RAM (`> 4 GB`).
  * Implemented singleton `LocalGGUFBackend` lifecycle (loaded once into RAM on readiness, reused across Step 1B and enrichment batches, released on shutdown).
* **Synonym Miner & Local GGUF Enrichment (`synonym_miner.py`, `llm_enrichment.py`)**:
  * Added structural detectors for acronyms (`Phrase (ABBR)`), definitions (`X means / shall mean / includes Y`), and co-occurrence pairs with pre-checks rejecting formulas, dates/versions, slash-only pairs without context cues, and OCR fragments.
  * Added stdlib-only local GGUF enrichment (`llm_enrichment.py`) for advisory candidate verdicts (`keep`, `drop`, `unverified`), sampled text quality checks (`ok`, `low`, `garbled`), grounded persona/rules suggestions, user-first term merging, and `output/llm_enrichment.json` audit sidecars (excluded from `output_files` and APK staging).

### v1.3.0 — Human-First Review Workflow, Live Extracted Text & Wizard UX
* **Human-First Review & Override Engine (`db_jsons.py`, `jobs.py`)**:
  * Made `review_before_build` pause at `awaiting_review` with 4 distinct editable identity/rule fields (`App Name`, `Role/Subject`, `Answer Style`, `Rules`), leaked-helper suffix stripping, and creator-precedence preservation.
  * Added advisory AI drop visibility (`"Dropped by AI - not used"` collapsed section), creator `Keep anyway` overrides (`override_drop` request-only flag), persistent `dropped` blocklists so rejected pairs are not recreated, `bodyTerms` Keep/Drop/Unverified badges and filters, and `POST /api/jobs/{job_id}/re-review` + `POST /api/jobs/{job_id}/retry-llm`.
* **Live Extracted Text, Step 1B Diffs & Honest Progress (`live_text.py`, `build_worker.py`, `frontend/`)**:
  * Added per-page live text streaming (`GET /api/jobs/{job_id}/text?page=N`) with expandable full text, `"Final text"`, keyword search, and side-by-side **Original | Corrected** Step 1B spelling diffs + heartbeat logs.
  * Replaced premature ETA strings with measured-only `"About <duration> left"` vs `"Calculating..."`, added untruncated **View logs** / **Copy logs** drawer, `POST /api/jobs/{job_id}/cancel` with startup recovery of stale `RUNNING` jobs, and a gated **Developer Mode** toggle for raw JSON inspection.