# Release Notes — Offline AI Platform & Creator Portal

Welcome to the chronological release notes for the **Offline AI Platform** (Mobile App) and the **Creator Portal** (Web App). Each milestone highlights what changed from a **user experience (UI/UX)** and **functional** perspective.

---

## Part 1 — Offline AI Mobile App (Android)

### v0.1.0 — Instant Offline Document Library
* **What's New**:
  * **Ready-to-Use Offline Library**: Open the app and immediately browse your pre-packaged document collection—no file importing, account login, or internet connection required.
  * **Library Overview**: View total document counts, page counts, and document titles right from the home screen, and tap any document to read its extracted sections.

### v0.2.0 — Fast Keyword Search & Highlighted Snippets
* **What's New**:
  * **Instant Search Bar**: Type keywords, acronyms, or section numbers at the top of the screen to search across all indexed documents in milliseconds.
  * **Highlighted Matches**: Matching terms appear in **bold** inside each result snippet along with the exact document title and page number.
  * **One-Tap Clear**: Clear the search bar at any time to return immediately to a clean home screen.

### v0.3.0 — Smart Meaning-Based Search (Hybrid Retrieval)
* **What's New**:
  * **Finds Answers Even When Wording Differs**: Search now combines exact keyword matching with semantic meaning understanding—so asking a question in everyday words still surfaces the right passages even if your exact phrasing does not appear verbatim.
  * **Balanced Results**: Results automatically avoid repeating the same page over and over, giving you broader coverage across relevant documents.

### v0.4.0 — Ask AI Offline with Streaming Answers & Citations
* **What's New**:
  * **Dedicated "Ask AI" Experience**: Tap the chat button to ask natural-language questions and watch answers stream word-by-word directly on your device—100% private and offline.
  * **Verifiable Page Citations**: Every answer includes interactive source citation cards (`[Document Name, Page X]`) that you can expand to read the exact passage used to generate the answer.
  * **Automatic Device Adaptation**: The app automatically selects the right on-device AI model tier for your phone's memory so responses stay reliable without crashing.
  * **Saved Conversation History**: Your questions, answers, and source citations stay saved on your phone across app restarts.

### v0.5.0 — Reassuring Loading Experience & Strict Accuracy Guardrails
* **UI/UX & Functional Improvements**:
  * **Clear Progress Feedback While Thinking**: While the phone generates an answer offline, the screen stays awake and cycles through reassuring status messages (*"Searching your documents..."*, *"Reading relevant sections..."*, *"Drafting answer on device..."*) alongside an explanation that local on-device generation may take up to a minute.
  * **Zero Guessing When Information Is Missing**: If your documents do not contain the answer to a question, the assistant clearly states *"I cannot find the answer in the documents"* instead of guessing or inventing details.
  * **Clean Conversation Context**: Follow-up questions stay focused on your current topic without accidentally pulling in unrelated answers from earlier questions.
  * **Domain-Neutral Assistant**: Removed hardcoded subject assumptions so the assistant adapts cleanly to whatever document pack you load (manuals, guides, policies, reference books, or personal records).

### v0.6.0 — Faster Startup, Smoother Streaming & Smaller App Size
* **UI/UX & Performance Improvements**:
  * **20–40% Faster App Launch**: Pre-compiled startup paths make opening the app and loading your library noticeably snappier.
  * **Smoother Text Streaming**: Reduced UI stutter while long answers stream onto the screen.
  * **Android 15 Compatibility & Smaller Download**: Updated for full Android 15 compatibility and trimmed unused assets for a lighter app footprint.

---

## Part 2 — Creator Portal (Web App)

### v1.0.0 — Turn Any Documents into an Offline Knowledge App
* **What's New**:
  * **Simple Web Workflow**: Open the Creator Portal in your browser (from a single shared link or locally), upload your documents, and generate a complete offline knowledge pack (`knowledge.db` and configuration files) or a ready-to-install Android APK.
  * **Safe & Isolated Builds**: Every build runs in its own workspace without overwriting your existing repository or starter app files.

### v1.1.0 — 24 File Formats, Smarter Scanned-Page Reading & Automatic Spelling Cleanup
* **What's New**:
  * **Upload Almost Any File Type**: Drag and drop PDFs, Word documents, Excel spreadsheets, PowerPoint decks, HTML pages, plain text/Markdown files, images (JPG, PNG, TIFF, WEBP, BMP, HEIC), or ZIP archives.
  * **Mixed-Page Scan Support**: Pages that combine typed text with scanned images or stamps are automatically read and merged without duplicating text.
  * **Automatic OCR Spelling Cleanup**: Garbled characters and common scan typos on scanned pages are automatically cleaned up before indexing—while keeping numbers, codes, tables, and non-English scripts completely intact.

### v1.2.0 — Environment Readiness Check & AI-Assisted Pack Setup
* **UI/UX & Functional Improvements**:
  * **Clear "Ready to Upload" Gate**: Before you start, the portal checks your computer's setup (storage, memory, OCR tools, and local AI model) and shows plain-English instructions if anything needs attention, plus a one-click **Recheck** button.
  * **Automatic Term & Summary Suggestions**: The local AI model reads your uploaded documents to suggest helpful synonyms, abbreviations, and assistant rules—while always keeping any text you typed yourself untouched.

### v1.3.0 — Guided 3-Step Wizard, Plain-Language Controls & Live Page Inspection
* **Major UI/UX Redesign**:
  * **Clean, Distraction-Free 3-Step Wizard**: Replaced cluttered multi-column screens and raw JSON editors with a clean, button-driven flow:
    1. **Upload Documents** — Drag-and-drop files, check validation badges, remove individual files or **Clear All**, and click **Continue**.
    2. **App Details** — Fill in plain-language fields (*App Name*, *What this app is about*, *Answer Style*, *Role*, *Rules*, *Synonyms*, *Aliases*) with domain-neutral examples, then click **Back** or **Build App**.
    3. **Build Status** — Monitor your build with a live **Time so far** and **Time left** clock, plain-language activity descriptions, **View logs** (with one-click **Copy logs**), and **Cancel Job**.
  * **Minimal Top Bar & Profile Menu**: Shows your app name, version, and last-updated date at the top, with a **Profile** menu for **Recent Jobs** (view past builds and download previous APKs) and **Settings** (where **Developer Mode** is safely tucked away OFF by default).
  * **Honest Progress & Live Extracted Text**:
    * Replaced vague *"Almost done"* messages with real measured time estimates (`"About X min left"` or `"Calculating..."`).
    * Inspect extracted text **live page-by-page** as documents are processed, search across extracted pages, and view a side-by-side **Original | Corrected** spelling diff.
  * **Human-First Review & Approval**:
    * Before packaging your app, review and edit your app's name, role, rules, and discovered terms in plain language, verify extracted page text, inspect AI-flagged terms (which are never silently deleted and can be kept with one click), and click **Approve & Continue**—or **Rebuild App** immediately if a job was cancelled or failed.