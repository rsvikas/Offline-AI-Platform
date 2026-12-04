# Functional Specification — Offline AI Platform & Creator Portal

## 1. Purpose & Target Personas

The **Offline AI Platform** enables creators and end users to transform raw document collections into self-contained, offline mobile knowledge applications that answer questions strictly from source material with verifiable page citations.

* **Pack Creator / Operator**: Uses the **Creator Portal** (web UI or REST API) to upload source documents, monitor extraction and spelling cleanup in real time, review and approve auto-mined synonyms and pack rules, and export `knowledge.db`, JSON configuration artifacts, or a staged Android APK/AAB.
* **End User (Android App)**: Searches and browses indexed documents offline on a mobile device, asks natural-language questions, inspects streaming answers with `[Document Name, Page X]` citations and source excerpts, and revisits persisted chat history without internet connectivity.

---

## 2. Creator Portal Functional Workflows

### 2.1 Startup Readiness & Environment Gate

Before accepting uploads, the Creator Portal verifies that the host environment can execute the pipeline:

* **Ready State**: When all required tools, Python packages, models, disk space (`> 2 GB`), and RAM (`> 4 GB`) pass checks, the portal displays **"Ready to upload"** and enables the upload workflow.
* **Blocked State**: If any prerequisite is missing or invalid (e.g., missing Java 17+, missing Android SDK when APK builds are enabled, missing `enrichment.gguf`, or low memory/disk), the portal keeps Upload disabled and displays one plain-English action item per failed check alongside a **Recheck** button (`POST /health/recheck`) so operators can re-verify after fixing the environment without restarting the server.

### 2.2 Step 1 — Document Upload & Pack Configuration

1. **Multi-Format File Upload**:
   * Creators select or drag-and-drop files across 24 supported formats (PDF, Word, Excel/CSV, PowerPoint, HTML, plain text/Markdown, images, and ZIP archives).
   * Unsupported extensions are rejected immediately with clear validation feedback; individual files or the entire selection can be cleared before submission.
2. **Pack Identity & Behavior Fields** *(all optional with safe defaults)*:
   * **App Name (`display_name`)**: Human-readable title shown in the Android app (auto-derived from uploaded filenames if left blank).
   * **Role / Subject (`primary_subject`)**: Domain focus of the pack (e.g., `"Legal Reference"`, `"Technical Manual"`).
   * **Answer Style (`role_persona_style`)**: Tone and formatting preference (e.g., `"Answer short and precise."`). Combined with Role/Subject to form `role_persona`.
   * **Rules (`domain_rules`)**: Grounding constraints (defaults to strict context-only answering and page citation rules if left blank).
   * **Sample Questions (`sample_questions`)**: Starter prompts surfaced to end users in the Android app.
3. **Build Mode Selection**:
   * **Review Before Build (`review_before_build = true`)**: Pauses the pipeline after extraction, JSON generation, and local LLM enrichment so the creator can inspect and approve terms and persona/rules before final packaging.
   * **Direct Build (`review_before_build = false`)**: Runs end-to-end without pausing for manual review.

### 2.3 Step 2 — Live Build Monitoring, Text Inspection & Controls

During an active build job, the portal provides transparent, real-time visibility:

* **Stage Progress & Honest Time Remaining**:
  * Displays the active pipeline stage (`Validating inputs`, `Generating manifest`, `Ingesting documents`, `Generating JSONs & enrichment`, `Building Android APK`), processed file/page counts, and elapsed time.
  * Displays a numeric time remaining estimate (e.g., `"About 1 min left"`) only once sufficient per-page timing samples exist; otherwise displays `"Calculating..."` with batch/page progress (never premature `"Almost done"` messages).
  * Accurately reports the active OCR/cleanup engine (`Tesseract / local CPU` when VLM is off; `VLM / AI OCR` only when enabled).
* **Live Extracted Text Panel**:
  * Streams per-page extraction cards (`Page 1`, `Page 2`, …) as each page completes without waiting for the entire document to finish.
  * Collapsed rows display page number, extraction engine, OCR confidence, garbled percentage, and a 500-character preview; expanding a row reveals the full untruncated text and post-Step-1B `"Final text"`.
  * Includes a live keyword search box to locate specific words across extracted pages.
* **Step 1B — Spelling Diff View & Heartbeats**:
  * Displays a side-by-side **Original | Corrected** diff view highlighting spelling fixes applied to OCR/mixed pages, along with total correction counts and windows completed/total.
  * Emits periodic heartbeat messages (`Step 1B still running, batch X/Y, window A/B, elapsed Xs`) during long OCR cleanup runs.
* **Log Drawer & Cancellation**:
  * **View logs** opens an untruncated log drawer with one-click **Copy logs** support.
  * **Cancel Job** stops an active build cleanly at the next safe checkpoint.

### 2.4 Step 3 — Human-First Review & Approval

When a job pauses at `awaiting_review`, the creator reviews all auto-generated metadata before finalizing:

1. **Pack Identity & Rules Review**:
   * Displays **App Name**, **Role/Subject**, **Answer Style**, and **Rules** as four distinct editable fields alongside Kept/Dropped summary counts.
   * Preserves creator-entered values intact and auto-normalizes punctuation/whitespace without leaking placeholder helper text.
2. **Candidate Synonyms, Titles & Body Terms Review**:
   * Displays auto-mined acronyms, definitions, co-occurrence synonym candidates, and per-document distinctive phrases (`bodyTerms`) with source document, page number, and text snippet evidence.
   * **Advisory LLM Verdicts**: Local GGUF enrichment flags noisy or non-synonymous candidates as `"Suggest Drop"` with a plain-English reason, while keeping them visible in a collapsed **"Dropped by AI — not used"** section rather than silently deleting them.
   * **Creator Override & Persistence**: Creators can approve, reject, edit, or override AI drops (`Keep anyway`). Rejected pairs are recorded in the job's `dropped` blocklist so re-running does not recreate them, while edited items retain their manual changes across resets.
3. **Extracted Text Verification & Re-Review**:
   * Creators can open **"View extracted text"** per file and page directly from the Review screen to verify page accuracy before approving.
   * Creators can click **Approve & Continue** to finish the build, **Retry LLM** if an enrichment batch failed, or **Re-review / Reset** to restore AI-dropped items back to unapproved state.

### 2.5 Step 4 — Outputs, Recent Jobs & Developer Mode

* **Artifact Downloads**: Completed jobs provide direct download links for `manifest.json`, `aliases.json`, `documents.json`, `knowledge.db`, and the staged `.apk` / `.aab` file (when Android packaging is enabled).
* **Recent Jobs**: Accessible from the header/Profile menu to reload, inspect, or download artifacts from previous runs.
* **Developer Mode**: Off by default (requiring explicit confirmation to enable); unlocks raw JSON inspection/editing for `manifest.json` and `aliases.json` without interrupting active jobs.

---

## 3. Android Application Functional Capabilities

### 3.1 Offline Document Library & Search

* **Zero-Network Startup**: Opens the bundled `knowledge.db` locally on first launch so all documents, pages, and chunks are immediately accessible offline.
* **Document Browsing & Keyword Search**: Users can browse indexed documents, inspect page counts and content chunks, and run fast on-device keyword queries with snippet highlighting and page numbers.

### 3.2 Grounded Question Answering & Citations

* **Hybrid Context Retrieval**: Combines keyword matching (including approved user-to-document synonym expansions from `aliases.json`) and on-device semantic vector search to retrieve the most relevant document passages.
* **Streaming Cited Answers**: Generates answers locally on the device's CPU/NPU, streaming tokens progressively into the chat interface with `[Document Name, Page X]` inline citations.
* **Expandable Source Cards**: Every answer attaches interactive citation cards showing the exact document title, page number, and underlying passage excerpt so users can verify every claim.
* **Strict Hallucination Guardrail**: When the indexed documents do not contain sufficient evidence to answer a question, the assistant declines to guess and states that the answer is not found in the provided documents.
* **Persistent Local Chat History**: Stores user questions, assistant answers, and citation references locally on the device across app restarts.

---

## 4. Operational Guardrails & Guarantees

* **No Silent Data Loss**: Pages or windows skipped during Step 1B spelling cleanup (such as non-Latin scripts, tables, codes, or noisy fragments) always retain their original extracted text and are still chunked and indexed into `knowledge.db`.
* **No Cloud Data Egress**: Neither the Creator Portal nor the Android application sends source documents, extracted text, or user queries to external cloud LLM APIs.
* **Isolated Build Execution**: Every portal job runs in its own isolated job folder and stages Android builds in temporary directories so repository baseline assets remain untouched.