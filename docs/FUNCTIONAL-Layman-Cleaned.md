# Creator Portal - What it does, in simple words (Cleaned from FUNCTIONAL)

This is the cleaned layman version of the FUNCTIONAL file. Technical lines removed. Only what you see and what you do is kept.

* **Recent Jobs List**: A list shows previously submitted jobs with their current status for quick reference.
* **Health Check**: The page includes a health check button that verifies the app is running and responsive.


- User clicks download buttons for `list of topics`, `knowledge`, or other output files using their respective URLs


- The Android packaging stage is now available as an optional feature in the Creator Portal.
- Users can enable or disable Android builds via configuration settings, which default to off for existing jobs.


### Verification Setup
* Set `ANDROID_BUILD_TASK=debug`.

### Build Execution
* Wait for completion of `building_android` phase.

### Output Verification
* Confirm no errors occurred during the build process.


- Staged assets were verified to be present in the job's output directory.
- Environment check shows the machine can build, though ANDROID_HOME and ANDROID_SDK_ROOT are unset (masked by local.properties).


* **Silent Errors**: Using `ignore_errors=True` during directory removal swallows errors; the system reports success even if cleanup is incomplete.

### Environment Configuration
* **Unset Variables**: `ANDROID_HOME` and `ANDROID_SDK_ROOT` are unset by default; they must be explicitly set in the environment passed to the build command.

### Verification & Testing
* **Test Coverage Added**: New unit tests verify short staging directory paths, cleanup failure logging, and SDK environment propagation.
* **Build Validation**: All the app tests now pass, confirming the fixes for reliability on Windows systems.


- **Android build tests pass** with new cleanup warnings and SDK propagation


### Single-URL Configuration

### Hosting & Deployment
* **Tunnel Sharing**: Users can share the portal locally via a tunnel (e.g., Cloudflare Tunnel or ngrok) by starting the server with specific flags and running the tunnel command to generate an HTTPS link.

### Verification & Testing
* **Single-URL Validation**: The system confirms that all routes are served from a single origin without requiring separate configuration for the screen or the app.


* If a page contains fewer than 20 characters of plain text, the system automatically runs reading your papers (using `pdf2image` and `pytesseract`) to replace that page's text layer.

* Text is split into fixed-width small parts of **2000 characters** with a **400-character overlap** between adjacent small parts to ensure continuity.
* The splitting rule uses pure character slicing (stride of 1600) and cuts through words, potentially breaking terms like "beta" into "be" and "ta".
* small parts are generated sequentially without semantic awareness; headings are not detected or separated from body text.


- After editing and rebuilding, paste the exact rebuild command used.
- Paste the app small parts samples (before vs after) for building_bye_laws_2017.pdf containing "DETAILS OF PLANS AND OTHER PARTICULARS".
- Paste the app small parts samples (before vs after) for The Karnataka Apartment Ownership Act, 1972.pdf containing "no property shall be submitted".
- Confirm each after-sample starts with a full word (not partial fragments like "ULARS" or "roperty") and includes its heading.


- Build completed successfully with all schema checks PASS, processing 30 papers and generating 7287 small parts.
- small parts are accumulated from whole sentences; only a single sentence longer than the target is split, occurring at word boundaries.
- Overlap includes up to N whole sentences from the previous small parts to maintain context continuity.
- The system recognizes headings using generic structure words (e.g., APPENDIX, CHAPTER, SECTION) and numbered markers (e.g., "1.", "II.") without hard-coding papers-specific terms.
- Short lines with high uppercase letter density or structural keywords are identified as headings; longer lines are treated as content.
- Bare markers (e.g., "II.") on their own line indicate the title is on the next line, allowing correct small parts separation.
- List items are identified by bullet characters or numbered patterns to ensure they do not trigger heading detection.
- The system handles abbreviations (e.g., "sec", "vol") that end with a period but do not end a sentence, preventing false positive heading detection.


- When a heading appears at the end of a page without a body on that same page, the system retains the active heading in memory and prepends it to the next body small parts found on the subsequent page.
- If a heading appears at the very end of the papers with no following body text anywhere, the system does not emit a standalone heading-only small parts.
- The fix ensures that every emitted small parts contains both the heading and its associated body text to maximize retrieval slots and improve answer accuracy.


- System automatically detects bare markers (e.g., "II.") on their own line to separate them from subsequent titles, ensuring clean papers segmentation without manual intervention.


- The system identifies small parts based on keywords and semantic relevance to the query "who should approve the building plan sanction for an apartment?"
- small parts p.115 from `building_bye_laws_2017.pdf` is flagged as index-like due to containing "APPENDIX-II", triggering a 0.5x score penalty
- small parts p.59 from `RERA_REGULATIONS_2022.pdf` matches all query terms and ranks higher due to better term overlap
- Users see search results ranked by relevance score where penalized index small parts are demoted compared to body content


### **257. User Plan Mode**
- ****
- User enters "PLAN MODE ONLY" with specific constraints (no edits, no rebuilds).
- System displays instructions to prove findings via code inspection and real retrieval traces.
- Required outputs include exact file paths/line numbers for penalties, real retrieval scores, and generic conditions separating substantive content from index pages.

### **258. Assistant Analysis**
- ****
- Code inspection reveals `INDEX_MARKERS` does not include "appendix" or similar terms.
- No hardcoded papers names found in penalty conditions.

### **266. Assistant Key Finding**
- ****
- `INDEX_MARKERS` list excludes "appendix", "annexure", etc.
- Penalty applies strictly to content matching predefined index-like markers, not substantive appendices.

### **270. Assistant Scoring step**
- ****

### **274. Assistant Retrieval Logic**
- ****
- Issue identified regarding plural term matching ("apartments" vs "apartment").

### **276. Assistant Candidate Limit**
- ****

### **278. Assistant SQL Query**
- ****
- SQL query lacks ORDER BY, relying on physical storage order for candidate selection.
- small parts at positions beyond the limit (e.g., position 1002) are excluded from initial ranking.

### **280. Assistant Final Ranking**
- ****
- Diversity filtering and score penalties further impact final ranking order.


- **Query Input**: User enters `"who should approve the building plan sanction for an apartment?"`
- **small parts Visibility**:
- **Index Handling**: No penalty applied to `APPENDIX-II` as "appendix" is not in `INDEX_MARKERS`
- **User Action**: User can click on any visible small parts result to view full content details


- **No differences** between databases

- **Query**: "who should approve the building plan sanction for an apartment?"


### **3. FINAL RANK AFTER DIVERSITY SELECTION**


### **5. KEY FINDINGS**
- Top small parts DO address plan sanction (e.g., rowids 542, 540, 657)


- A diversity filter limits the final candidate pool from each source to 15 small parts before combining them.
- The final result set is capped at 5 small parts per page, ensuring no single papers exceeds two small parts unless it is the top-ranked papers in which case three may appear.


- User initiates Act Mode by approving the plan and providing specific instructions to edit `DocumentRepository.kt` and remove `HybridSearchEngine.kt`.
- User directs editing of `DocumentRepositoryImpl.searchHybrid` to change candidate fetch size from `limit * 3` (15) to `100` for both keyword and semantic searches.
- User requests deletion of `HybridSearchEngine.kt` or its removal from the build.


### Search Configuration & Behavior
* **Candidate Limits**: The system now enforces a hybrid candidate limit of 100 before processing to ensure diverse results are captured without excessive redundancy.
* **Diversity Handling**: When diversity is enabled, the search engine selects diverse candidates from the top N; when disabled, it uses the raw top-N list for fusion to maximize overlap detection.

### Search Results & Ranking

### Verification & Testing


- The stated acceptance test cannot pass while keeping the caps at `3/2` and page cap `1`. I need your call before touching anything else.

### Plan / Preview Only — Do Not Edit Files Yet
- **Mode**: PLAN / PREVIEW ONLY — DO NOT EDIT FILES YET.
- **Action**: Proceed with Option 3 (test offline/in-plan and show the top-5 before editing), keeping everything domain-agnostic (no hard-coded law/act/section/authority names).

### Step 1: Ranked Results for "Who Should Approve the Building Plan Sanction for an Apartment?"

### Step 2: Cap Comparison (Target Query)

### Step 3: Other 5 Questions — Top-5 per Option
- **Q2**: FinalRERA p25, the_registration_act p16, p5, RERA p20, RERA p19 (docs 3).
- **Q3**: building p68, MUNICIPAL p181, p182, KAOR p9, building p31 (docs 3).
- **Q4**: KAOA p12, KAOA p5, KAOR p16, KAOA p8, building p37 (docs 3) vs Option C (introduces dupe page).
- **Q5**: KSRA p4, KSRA p3, Real_Estate_Act p5, FinalRERA p28, IGR faq p2 (docs 4) vs Option C (introduces dupe page).
- **Q6**: KAOR p9, p19, p4, IGR faq p1, building p19 (docs 3) vs Option B/C (reduces diversity to 2).
- **Trade-off Verdict**: Option A (current caps) is the best — highest papers diversity (3–4 docs), no same-page duplicates.

### Step 4: Finding & Proposed Next Step
- **Finding**: The premise that cap relaxation surfaces `p27 (3.15.1 Sanction by the Authority)` is not achievable via caps.
- **Proposed Next Step**: Prototype P1 (redundancy-aware fusion re-rank) using this same harness, before any edit.
- **Recommendation**: Keep Option A caps (do not adopt B/C) and let me prototype P1 and report its top-5 across all 6 questions for your approval before touching `DocumentRepository.kt`.
- **Status**: I have not edited any files this turn. Please approve either (a) prototype P1, or (b) keep Option A and stop.


### Search Configuration
* **Diversification**: Enabled by default; if enabled, the system selects diverse results rather than just the top-ranked ones.
* **papers Caps**: Fixed caps of 3 for target papers and 2 for others are active.
* **Page Cap**: Limited to 1 page per papers.

* **Query Input**: User types a query string into the search bar.
* **Result Display**: The top 5 relevant papers are displayed in the results list.

### User Actions & Feedback
* **Clicking Results**: Users can click on any papers in the top 5 to view its details or content.
* `DiagLog: hybrid[result] ... limit=5` (Confirms the final result set).
* `DiagLog: gen[diversity] docCap=3(top)/2(others) pageCap=1` (Confirms caps are applied correctly).

### Expected Outcomes
* **Result Consistency**: For the query "who should approve the building plan sanction for an apartment?", the expected top 5 papers are:
* `building_bye_laws_2017.pdf` (pages 93, 9, 98)
* `Karnataka Apartment Ownership Rules (1).pdf` (page 11)
* `RERA_REGULATIONS_2022.pdf` (page 59)


* **Edit Applied:** The conflicting instruction in `LlmViewModel.kt` regarding answer formatting was removed and merged into the new grounding rules; no other format instructions were found or modified.
* **Grounding Rules Updated:** New rules enforce Quote-first grounding, requiring the answer to use only names/terms/numbers from the specific verbatim excerpt in the `Quote` field; fallback text is now "I cannot find the answer in the papers".
* **Verification Confirmed:** The term "Housing Commissioner" does not appear in any of the five retrieved small parts for the plan-sanction query, ensuring it will no longer be used in the answer unless explicitly present in the `Quote`.
* **History Leakage Fixed:** Recent conversation context now includes only prior User messages; all prior Assistant messages and generated Quote/Provision/Answer blocks are omitted to prevent reuse of association data.
* **Rule Merged:** The verbatim grounding requirement was merged into existing Rule 2 in the prompt; no duplicate rules were added.


- The `Recent conversation` block now emits **only User lines** (e.g., `"User: ${it.question}"`) instead of including Assistant turns; prior Assistant turns and their associated Quote/Provision/Answer blocks can never enter the prompt.
- Rule 2 now includes a merged instruction: if no passage in the Context directly names the actor/action, output only `"<FALLBACK_ANSWER>"` and do not pick a closest-keyword passage.
- Rule 3 Provision line now requires `<section / rule / clause number as written inside the Quote text itself, or "none" if the Quote contains no such number>`; papers names are removed from the Provision output.
- Rule 2 now allows an Answer to be given even if Provision is "none", provided the Quote directly answers the question.
- A new instruction forbids copying the Provision into the Answer; the Answer must be the actor/action/term that answers the question, not the citation.
- The header remains unchanged and vacuous since no answers are included in the history block.
- Rule 2's fallback (`"<FALLBACK_ANSWER>"`) is retained for cases where no passage names the actor/action.
- No new numbered rule was added; rules 4 and 5 retain their existing numbers.


* **Truncation Verified**: The small parts containing the answer (#556) is 1473 characters long; the specific sentence sits at offset 989–1013, which was cut off by the 700-character prompt cap.
* **Correction Withdrawn**: The claim that the model found plan-sanction answers from small parts #556 is withdrawn; the expected outcome remains refusal unless a visible passage names the actor.
* **Verification Required**: User must run Q1 on-device and check the new `PROMPT>>>` output for the "ULB/DA" sentence to confirm it is no longer truncated.


- Display 3–4 sample small parts from different papers/pages showing papers name, page number, start/end text, and verification that headings carry cleanly with body text.


- Report is now complete and accurate; final step — verify Android assets are byte-identical and confirm what changed in the repo
- Assets are byte-identical (hashes + mtimes unchanged)
- Corpus probe is clean: 30 supported files / 2,052 pages / ~5.34M native chars; full corpus run into isolated subfolder for authoritative parity/skip numbers
- Full-corpus build completed: 27 papers / 6,756 small parts / integrity ok
- Page-count parity: 0 mismatches (5/5 OK) for sample; 2,037/2,041 pages produced small parts in full corpus
- small parts stats: min 22–23 chars, avg 772.7–860.1 chars, max 2,900 chars (target 1,500); 271 tiny small parts (<100 chars)
- No garbled characters (`\ufffd`, `???`, `Ã©`, `â€`) found in sample or full corpus
- Heading detection false positives identified (numbered prose treated as headings); 3,358 small parts carry a heading across page boundary
- Heading detection tightened so numbered prose/clauses are not treated as headings; reduces unnecessary cross-page carries
- Fragment small parts (<100 chars) merged into preceding small parts across pages when appropriate instead of leaving orphan fragments behind


* Inspect updated small parts length statistics including min/avg/max char lengths, `<100`-char small parts count, and verify no numbered prose clauses are carried as headings.


- **papers Processing**: 30 scanned files resulted in 28 unique papers; previously skipped image-only pages are now processed with empty content if reading your papers fails.
- **small parts Statistics**: Total small parts reduced to 6,230 (down from 6,756); average small parts size increased to 914.2 chars; zero invalid characters (`\ufffd`) remain.


* **Mixed-Page reading your papers Logic**: When reading your papers binaries are available, the system identifies pages containing both text and image blocks; it renders these pages to images and runs reading your papers on them to capture content from embedded images that might be missed by standard text extraction.


### reading your papers Discovery & Configuration
* System resolves the mixed text+image page handling logic for the assistant interface.

### reading your papers Build & Execution
* User initiates a build process with mixed-page reading your papers enabled, which processes approximately 180 pages.
* User observes the detached chain running while the test suite executes in parallel to avoid blocking.

### Error Handling & Verification
* User verifies the detached reading your papers build completes successfully after fixing error termination logic.


- The retrieval system searches papers using a hybrid method with a maximum of 5 context small parts per query; if the search fails, it returns an empty list and displays a grounded refusal message indicating no context was retrieved.
- All retrieved small parts are mapped to citations displaying papers and page information, not just those used in the prompt.
- The system filters other names for same topic by status "approved" and needs_review false before query expansion.
- Query expansion behavior includes logging the expanded query, retrieval stage, budget, and other name for same topic details when changes occur.


### Search Functionality
* If a query contains specific terms, the system may expand them with similar words if those terms appear in fewer than 3 distinct papers among the top results.
* Expansion is disabled if the initial keyword search returns no literal small parts, preventing other name for same topic expansion for pure user wording queries.

* All papers in the system have associated small parts, ensuring complete coverage of the content library.

### Retrieval Limits & Diversity
* The final result set is limited to a maximum of 5 items, with a page cap of 1 and a papers cap of 3 for the top-ranked item.
* A diversity filter ensures that if the top-ranked papers has multiple relevant passages, only the best one is shown, while other papers contribute up to two passages each.

### Diagnostics & Logging
* Every fused candidate displays a diagnostic line showing retrieval rank, papers/page info, and various scoring metrics.
* The log output can be extensive (up to ~200 lines per query), including prompt dumps, requiring specific filtering for readability.

### Risks & Constraints
* Expansion logic may flood candidates with common words, potentially pushing the correct page out of the top 5 results.
* Numeric tokens are boosted significantly, which could cause years or numbers to outrank relevant sections in certain contexts.
* The system currently uses two fusion implementations where one is inactive, creating potential confusion if re-enabled.


- **UI States:** The UI must display three states: explicit "keep/drop" badges for parsed verdicts, and an "unverified" state (no badge) when the `llm` block is absent.
- **No Deletion:** The "drop" verdict never deletes a candidate; it only flags it for human review while keeping `status="auto"` and `needs_review=True`.
- **Manual Editing Gap:** Hand-editing the list in the raw textarea does not automatically refresh the candidate list or update the new badges.


- **Act Mode Activation**: User switches from plan mode to act mode; system continues with approved plan.
- **similar words Miner Updates**: Co-occurrence pairs appearing as "A: B" or "B: A" in text are rejected; no domain keyword lists used.
- **Candidate Display Updates**: the screen shows LLM verdicts (keep/drop/unverified) between meta and evidence; unverified candidates display "not verified - no verdict returned".
- **Filtering Controls**: Users can filter candidates by All, Keep, Suggest Drop, or Unverified; filters preserve original index and do not modify file data.
- **Dropped Rows Visibility**: Dropped rows remain visible (greyed/collapsed) with Approve/Reject buttons; never hidden or deleted.
- **Disclaimer Display**: One sentence appears under the candidate list stating local model verdicts are advisory and drops do not remove candidates until approved.
- **Manual Editing Refresh**: Debounced input listener on reviewAliases re-renders candidates when users hand-edit list to update badges.


- In the UI, batch notes now surface correctly as "unverified" instead of "left unchanged", reflecting that candidates without an LLM verdict are flagged for human review rather than being discarded.
- The interface displays a summary line indicating how many candidates were flagged by the local model versus those marked unverified, with filters available to sort or hide these entries without re-sorting the file.
- Dropped rows are visually greyed out with reduced opacity but remain fully visible on screen, while their Approve and Reject buttons step normally.
- The system saves the inferred role persona and supporting evidence from the LLM call into the list of topics while keeping the needs_review flag active for user verification.


- The system now infers the role persona dynamically from papers content rather than using a hardcoded list or template.
- When creating a pack, the tool prompts the local model to determine the appropriate helper role based on titles and text provided.
- If the model cannot infer a suitable role or fails, a generic fallback sentence is used instead of a domain-specific placeholder.
- The review screen displays evidence of how the role was determined, including which papers were analyzed.
- No manual selection of domain keywords (medical, legal, financial) is required; the system relies solely on the provided content.
-


- **Domain word list audit**: the app production code scanned for medical/legal/financial/technical terms; zero hits found in `app/` directory.
- **Role keyword check**: No hardcoded domain keywords or role mapping logic detected in the app source code.
- **Neutral prompt enforced**: Updated `ROLE_SYSTEM_PROMPT` to instruct the model to infer roles solely from papers content without using predefined lists or inventing roles.
- **Safety features retained**: Structural citation detectors and safety validation checks remain unchanged as they pertain to papers structure rather than domain classification.
- **Test suite updated**: New tests verify that the system refuses words not present in the pack and correctly handles ungrounded subjects while preserving generic persona fallbacks.


- the app tests passed; Android unit tests skipped due to no test source set for modified module
- Modified LlmOrchestrator to accept rolePersona from pack list of topics and pass it to PromptBuilder


* **Acronym & Short-Form Handling**: The system evaluates body terms to determine if they are generic structural fillers or content-retrieval helpers, marking non-essential items for drop while keeping them in the file; acronym short forms are dropped unless verified as appearing in papers text.
* **LLM Retry & Error Handling**: The system retries LLM verification up to three times with specific prompts for list-only output on parse failures; if all attempts fail, the build pauses and requires manual retry or editing.
* **Test Configuration**: Unit tests remain disabled for LLM loading to save resources while portal builds always execute with full LLM functionality enabled.


- **Single flow enforced**: The process now strictly follows `Upload -> Review -> Approve -> Build your app`, pausing at the Review step with no direct build call from the home page.
- **No direct build text**: All visible text referencing "Build the your app directly" or "DIRECT your app BUILD" has been removed.
- **Startup/build error handling**: Startup and build blocking errors are surfaced cleanly when the CPU LLM cannot be loaded.
- **No domain word lists**: Logic remains domain-agnostic with no hardcoded word lists or examples in the screen.


### Direct Build Mode Removed
- **Build mode radio group**: Completely deleted from the interface; no longer visible or selectable.
- **Status badge**: Replaced with a static "Flow" badge displaying the sequence: `Upload then Review then Approve then Build your app`.
- **Packaging instruction**: A note now explains that packaging runs "from exactly what you approve".

### User Flow Changes
- **Submission behavior**: Clicking submit always sends the flag for "Review before build" as true.
- **Process enforcement**: The system pauses at the Review step and never triggers packaging automatically on the home page.
- **Manual intervention**: Users can still manually edit files or save to continue building, but this is no longer a default flow option.

### UI Elements and Controls
- **Review Panel**: Displays a friendly form with filters (`All`, `Keep`, `Suggest Drop`, `Unverified`) and candidate counts.
- **Advanced Toggle**: A "Show advanced file" / "Hide advanced file" button reveals raw list textareas for the candidate list while keeping the approve/reject functionality intact.
- **list of topics Form**: An editable form allows users to input:
- **Health Status Banner**: If the model is not ready, a red banner states "Cannot load LLM in CPU RAM, cannot continue." and disables the Build knowledge pack.

### the app Compatibility


- **Text Processing (TXT/MD)**: Preserves headings and structure cleanly.
- **Spreadsheet Processing (XLSX/XLS/CSV/ODS)**: Extracts sheet name, header row, and rows in order.
- **Excluded Formats**: Does not add EPUB, list, XML, EML, audio, or video in this step.
- **Encoding Fix**: Fixes mojibake (e.g., `ΓÇª`, `ΓÇ£`) during extraction without altering numbers, codes, identifiers, or names.


* **Shared XML/ODF Helpers**: Created shared utilities before finalizing word papers processing
* **Spreadsheet Support**: Added support for XLSX, XLS, CSV, and ODS formats
* **Presentation Module**: Created shared converter helper then finalized presentation module
* **Archive Module**: Implemented safe ZIP extraction with recursion capabilities
* **Package Cleanup**: Removed unused imports and validated clean package imports
* **Legacy Code Removal**: Executed a patch script to replace legacy extraction code with registry wrappers
* **Patch Repair**: Inspected duplicated regions from the patch and wrote a correct repair script


* **Dashboard**: Displays extraction status with a summary of processed files and detected formats.
* **Processing Progress**: Shows real-time updates on file scanning, reading your papers detection, and extraction status with a visual progress bar.
* **Results View**: Displays extracted content organized by format; users can view raw text or preview images directly in the interface.
* **Audit Log**: Provides a downloadable log of all extraction activities, including timestamps and file paths processed.


- Runtime-1 readiness gate implemented with startup environment & readiness checks before enabling Upload
- Checks include free disk space (> 2 GB) and available RAM (> 4 GB)
- Keeps `enabled = False` isolated strictly to unit tests


### Runtime-1 Environment & Startup Readiness Gate
* **the app Loading**: If all checks pass, the AI model loads once into memory at startup. If any check fails, the model does not load, and errors are logged instead of propagating.

### the screen Interface & Upload Gate
* **Readiness Notice**: A new section on the screen displays specific failure lines if the system is not ready, allowing users to see exactly what is missing.
* **Upload Button State**: The upload button starts in a disabled state. It only becomes enabled when the readiness check passes and the app is confirmed online.
* **File Selection**: Users can select files from a list aligned with 24 supported extensions. If the system is not ready, the file type list remains visible but the upload action is blocked.
* **Error Feedback**: When the user attempts to upload while the system is "Not ready", the interface lists all failure reasons and indicates the app is unreachable if offline.


- Mixed-page duplicate suppression normalizes whitespace on both sides and ignores surrounding punctuation before comparing, and dedupes at two granularities: native lines and sentences. An reading your papers line equal to a native line is dropped; otherwise each sentence is checked individually, so a line that repeats the text layer but adds one new sentence keeps only the new sentence.
- If any safety check fails, the correction is discarded, keeping `raw_text` and incrementing a logged `discarded` counter. The audit file keeps `raw_text` untouched and writes `cleaned_text` + `cleanup_status` (`skipped` | `applied` | `discarded`).


- **Heading carry-over** — active section titles are tracked generically and prepended to subsequent small parts without rewriting body text; numbered/parenthetical clauses are not misclassified as headings.
- **Tiny-tail merging** — fragments under 100 chars are folded into the preceding small parts instead of indexing as orphans; metadata (document_name, page/slide/sheet) is preserved strictly per-papers.


- **Extension Verification**: All three extension lists (`DEFAULT_ALLOWED_EXTENSIONS`, `ALLOWED_EXTENSIONS`, and the screen `accept` attribute) contain exactly 24 entries in identical order with `jpeg` present alongside `jpg`; no changes required.
- **File Integrity**: All modified files confirmed to be valid UTF-8 with original characters intact despite console output anomalies.


### Readiness Recheck Feature
- **New UI Element**: A visible `#readinessBar` appears above the existing readiness notice, displaying a "Recheck" button and current status line.
- **Button Action**: Clicking the "Recheck" button triggers an immediate system check without requiring a page reload or restart.
- **Status Update**: The interface updates to reflect the latest machine state (e.g., "Ready to upload", "Not ready — N problem(s)", or "the app unreachable").
- **Failure Handling**: If the recheck fails, the Upload feature remains disabled and an error message confirms the computer is not yet ready.
- **Model Loading**: The system attempts to load a local AI model only if the readiness check passes and the feature is enabled; this happens once during the first successful check and persists until shutdown.
- **Verification**: Users can verify the new functionality by observing the updated status bar, confirming the "Recheck" button works, and ensuring the upload gate responds correctly to system state changes.


- **Retry banner logic**: The retry banner displays only when the step is "awaiting_llm_retry" with the actual the app error message, never showing an empty pink bar during "awaiting_review".
- **Review body terms filters**: Users can filter Review bodyTerms using "All", "Keep", "Suggest Drop", or "Unverified" controls alongside Keep/Drop/Unverified badges for each term.
- **Test coverage**: New tests verify job retry, pause/resume, cancellation behavior, and startup recovery logic including progress tracking.


- **Wrapped-line rejoining**: The system joins wrapped prose lines before splitting if the line lacks sentence-ending punctuation (`.`, `!`, `?`, `:`, `;`) and the next line continues it with lowercase letters or commas, excluding URLs, paths, code, or standalone counters.
- **Sentence splitting & windows**: Text splits on sentence terminators while preserving separators; any segment over 40 words is split into 40-word windows at word boundaries without breaking words or duplicating characters.
- **Prose-only gate**: The system skips LLM calls for windows that are URLs, paths, code lines, standalone numbers, contain >30% non-alphabetic symbols, have <5 words, or have <3 alphabetic words; these remain as `skipped_sentences`.
- **Safety checks**: Per-window safety checks (word count delta ≤ 2, numeric tokens preserved, length change < 10%) apply with a fallback to original text if validation fails.


* **Wrapped-line rejoining**: The system automatically joins lines that are part of a continuous sentence (e.g., a line ending in punctuation followed by a lower-case letter or comma on the next line), preserving original formatting for all other lines.
* **Sentence splitting**: Text is split into sentences using standard terminators (`.`, `!`, `?`) while preserving separators exactly.
* **40-word windows**: Sentences are divided into contiguous small parts of up to 40 words; long sentences are split into multiple windows rather than being skipped entirely.
* **Prose-only gate**: Windows containing URLs, file paths, commands, or counters are excluded from processing and marked as "not prose text".
* **Window filtering**: Windows with fewer than 5 words, fewer than 3 letters-only words, or over 30% non-alphanumeric symbols are filtered out and counted as skipped sentences.
* **Safety checks**: Each window is validated against character count deltas (≤2), numeric token preservation, and length changes (<10%) before correction; failing windows retain their original text while others proceed.
* **Status reporting**: The system tracks applied sentences, skipped sentences (for prose filters), and discarded sentences in the unit status report.


* System runs a two-pass reading your papers process on English PDFs to ensure speed and accuracy.
* If the first pass (English) shows low confidence or garbled text, the system automatically retries with an enhanced language model.


* User verifies duplicate signature line in `39. assistant` and replaces it with remaining helpers plus a single signature line.
* User rewrites step bodies for `41. assistant` to correct logic.
* User verifies complete file and checks compilation in `46. assistant`.
* User writes shell output to a file instead of capturing unreliable shell output in `51. assistant`.
* User creates hermetic test file in small parts using the identified venv in `57. assistant`.
* User runs new test file with the app venv, capturing output to a file in `64. assistant`.
* User recreates test file with header, helpers, fakes, groups 1-2, groups 3-4, and main step in `71`, `73`, and `75. assistant`.
* User re-runs new tests writing UTF-8 output to a file in `77. assistant`.
* User waits for locked file and checks result in `85. assistant`.
* User verifies final state of changes and cleans up scratch files after full suite passes with **260 passed** in `89. assistant`.


* Both runs report **260 passed** for the reading your papers language selection tests.
* New tests verify `caée` triggers a skip, Kannada is skipped but preserved, and `Qwen3`/`9B` are excluded.
* All existing 243 tests pass after adding new test coverage for the updated logic.


- Step 1B tests validated with full suite running **269 passed**
- Refinement implemented to exclude e-mails and trailing punctuation on codes (e.g. `Qwen3.`) from the fused-digit signal
- Full suite re-run confirmed **269 passed** after refinement
- Final verification read of changed regions completed with all changes verified


- **Detection of non-Latin gibberish**: The system identifies alphabetic tokens with length ≥ 5 containing no vowels (e.g., `jSBLLSIN`) that resemble misread non-Latin text like Kannada.
- **Retry behavior**: When this signal triggers, the system retries reading your papers with `lang='eng+kan'` if Kannada training data is available, while keeping the wider pass active.
- **Existing gates preserved**: The retry condition remains unchanged for mean confidence < 70 or > 10% garbled tokens; these gates are unaffected by this new signal.
- **Test validation**: Unit tests verify that pages with high confidence (> 85) containing gibberish tokens retry to `eng+kan`, while clean English pages and standard acronyms (e.g., `RTI`, `PDF`) remain on Pass 1 (`eng`).


- **Empty Window Handling**: If `total_tokens` equals zero, the system returns `needs_fix = False` with the reason `"empty window"` and does not call the LLM.
- **Short-Window Rules**: For windows under 5 tokens, a single suspect token allows routing to the LLM if prose-eligible; skipping occurs only when suspects equal or exceed two and the ratio exceeds 30%.
- **Long-Window Rules**: For windows with five or more tokens, the system skips calling the LLM if the suspect ratio exceeds 30%, marking the text as `"too garbled to fix safely"`.
- **Fragment Skip Logic**: When a window has four or more tokens, it is skipped without LLM processing if single-character tokens (excluding "I" and "a") exceed 50% of the total or symbol/number-heavy tokens exceed 40%. The reason is `"fragment, not prose"`.
- **Processing Order**: The system enforces a strict sequence: empty window check, existing prose eligibility checks, new too-garbled/fragment skips, and finally routing to fix only when eligible.
- **Contract Preservation**: All existing return values and skip reasons are maintained; only two new reasons (`"too garbled to fix safely"` and `"fragment, not prose"`) were added.


- Step 1B v8.2 short-window fragment guard implemented in spelling extractor: windows with fewer than 5 tokens are now filtered by real word count; fragments with 0 or 1 pure ASCII alphabetic words (length ≥3) are skipped without LLM processing, preventing false positives on short reading your papers/signature fragments like "(wd 8ews20))" or "2e)e3s rin".
- All existing prose checks remain unchanged; the guard only applies to windows with total tokens < 5, preserving the original logic for longer windows and ensuring the 3-word window rule still routes valid phrases like "The model caée" to the LLM.
- Unit tests added to verify the new fragment detection logic, confirming that short fragments are skipped while legitimate short prose with spelling errors is correctly routed for correction.
- No code commits were made; all changes remain uncommitted in the repository as per instructions.


- Job Status displays current stage, plain-language activity, elapsed/remaining time, and file/page progress with calm reassurance
- Outputs section features two tabs: "Your content" (default) and "Technical details"
- User-facing flow copy reads: "1. Upload your papers 2. Check what we found 3. Approve 4. Build your app"
- papers list shows name, page count, and status in readable format within the "Your content" tab


* **Technical Toggle Button**: The `technicalToggleBtn` attribute is now a contiguous string for testing purposes.
* **Interface Layout**: The Technical details tab, Recent jobs section, and footer are appended to the interface.
* **Job Rendering**: Plain-language constants are added, and the `renderJob` step is rewritten using new helpers.
* **Review System**: The review show/hide feature is refactored into a tab-based system with an approval gate.
* **Content Loading**: The `loadReview` and `saveAndBuild` step are updated to handle plain-language copy and safe similar words sanitising.
* **Retry and Tabs**: Retry copy functionality is implemented alongside tab switching capabilities.
* **Editing Tools**: "Topics" and "Other names" editors are added, including the `writeAliases` step and topics editor interface.
* **other name for same topic Rows**: Editor rows for "Other names for same thing" are implemented.
* **Stylesheet Updates**: The stylesheet is updated to append styles for the new interface structure.
* **JS Verification**: JavaScript wiring is verified to ensure no stale references exist and all required strings are present.
* **Data Capture**: Node availability issues are addressed by capturing check results to a file for review.
* **Editor Sync**: "Your content" editors are kept in sync with the raw list textarea and initialized to an empty state.
* **Test Suite Execution**: The full test suite is run to verify system functionality.
* **Test Results**: The full suite passes with 290 successful tests.


### the screen Flow Update
- **Plain-language flow** replaces technical copy with a four-step strip: 1. Upload your papers · 2. Check what we found · 3. Approve · 4. Build your app.
- **Job status** displays current stage in plain words, a "what's happening right now" line, elapsed/remaining time, and file/page progress with a calm reassurance message.
- **Outputs section** features two tabs:
- **Your content**: Shows App name, description, role persona, Topics (add/remove), Other names for same thing (add/remove rows), and papers (name, page count, status). Includes "Approve & build my app" button and "Download your app" link.

### User Actions and Interactions
- Users click **"Approve & build my app"** to proceed to the next stage.
- Users click **"Download your app"** to retrieve the built application.
- Users add or remove Topics via the editor in the **Your content** tab.
- Users add or remove rows of "Other names" for same thing via the editor in the **Your content** tab.

### Verification Results
- All 290 existing tests pass, including the screen-wiring checks for job status elements, technical details toggles, copy buttons, readiness IDs, and step labels.


- Add `VLM_OCR_ENABLED=False` by default, plus model paths and thresholds for VLM usage
- Extract native text first with PyMuPDF; only run reading your papers if page has no extractable native text or large embedded image >= 25% area
- Handle Mixed PDFs (different pages) and Mixed Pages (same page with readable + scanned sections) by cropping only the image region
- Split tall VLM images (>1500px) into overlapping slices before processing to avoid missing content
- Log native chars, image bbox, crop chars, merged chars, and telemetry per page including peak RAM


### Test Execution and Debugging
* Created a new test file to verify functionality.
* Ran the new test file to check results.
* Confirmed all 51 new tests pass in the full suite.
* Identified that the test log was UTF-16 and stalled during execution.
* Detected the test suite stalling at 21% of completion.
* Located the hanging test within the collection order.
* Verified that the isolated file passes when run individually.
* Checked for stray processes from interrupted runs.
* Ran the full suite again in a bounded background job.
* Isolated the specific region where the suite stalls by running files together.
* Ran suspect files individually with per-file timeouts to find the hang.
* Confirmed individual files pass when tested one at a time.
* Ran the full suite in a blocking command to read the file after completion.


### 149. assistant
- Implemented native-first logic: reading your papers only triggers if no native text exists, native chars < 20, or embedded image ≥25% area.
- Conditional VLM fallback: Activates if enabled and mean confidence < threshold or garbled ratio > 30%; ensures single-threaded execution via Lock.
- Slicing logic: Splits images >1500px into top/bottom halves with 10% overlap; merges slices preserving unique lines.

### 150. user
- **Action Required**: Wire Gold reading your papers into extractor + extend signature check + run real-file tests.
- **Wiring Scope**: Call `extract_pdf_gold` for PDF pages and `extract_page_gold` for single-page extraction in the main extractor module.
- **Test Coverage**: Add unit tests for cropped signatures, whole-page handwriting sheets, and normal textless scanned pages (must remain `PLAN_FULL_OCR`).
- **Real-File Validation (VLM OFF)**: Verify Lenovo files (native only), Sale deed Page 4 (crop merge), and Kannada JPEG (full reading your papers).
- **Real-File Validation (VLM ON)**: Test Sale deed Page 4 crop with overlapping slices; verify no missing lines or hallucinations.
- **Telemetry Logging**: Ensure per-page logging includes plan type, char counts, VLM status, slices, elapsed time, and RAM.

### 151. assistant
- **Next Step**: Locate actual extractor module within the `extractors/` package and identify real test files to proceed with wiring and testing.

### 153. assistant


-
- **File Discovery and Validation**: Tests are configured to automatically discover available files in the Downloads folder and skip execution if specific papers (e.g., Kannada JPEG) are missing.
-
- **Signature Rule Configuration**: Users can configure a whole-page signature rule within the reading your papers settings to detect signatures across full papers pages.
-
- **Telemetry and Logging**: Enhanced logging capabilities are available to provide richer telemetry data during extraction processes.
-
-
- **PDF Integration**: The PDF extractor is wired into the gold processing pipeline while maintaining compatibility with existing consumers via `merge_ocr_text` and `MIN_CHARS_FOR_OCR`.
-
- **Image Extraction Wiring**: The image extractor is now fully integrated into the gold pipeline for consistent processing.
-
-
- **Crop Test Adjustments**: Tests have been refined to account for specific crop sizes and slice counts based on detected papers properties.
-


* VLM-ON test status is optional; if running, it may take over 5 minutes due to model loading on CPU.


- **the screen UI Updates**: Added upfront summary display showing file count, total pages/items, and initial time estimate upon job start; updated progress screen to show elapsed time, remaining time (with fallback message), current step/page progress, build mode selection, and expected outputs.
- **Interactive Elements**: Maintained auto-checking feature always active; added prominent, always-visible "Check status" button.


### Job Status Card UI Changes
* **Estimate Block**: Displays plain language upfront estimate with label "Rough estimate. It refines as pages and steps finish, so it may change."
* **Timing Row**: Shows "Time so far" and "Time left"; displays exact time if measured, otherwise shows "Estimating remaining time…"
* **Build Mode Summary**: Displays mode type (e.g., "Direct your app build") alongside expected outputs in a separate Outputs card
* **Status Badges**: Uses plain language badges ("Getting ready", "Working", "Done", "Stopped") instead of percentages or technical terms

### User Actions and Interactions
* **Check Status Button**: Clicking the prominent "Check status" button triggers health checks, loads recent jobs, and refreshes polling without stopping it
* **Cancel Button**: Clicking Cancel no longer stops the auto-checking polling process
* **Progress Bar**: The progress bar includes `role="progressbar"` and `aria-valuenow` for assistive technology support

### Verification Results


- **Balanced Layout**: Tighten margins, card padding, and form spacing for a crisp workspace without large empty gaps.
- **Left Column (Add papers)**: Compact dropzone bar + selected files list + submit button.
- **Left Column (Tell App What It Is)**: Pure plain-language form fields for app name, summary, answer style, role, rules, common terms, and abbreviations; show user entry + suggested papers terms with an Approve action.
- **Mobile Layout**: Stack components in order: Add your papers then Job status then Tell your app what it is & Outputs then Recent jobs for screens under 900px.
- **Remove Raw list**: Delete all raw list textareas, previews, and Technical details tab from the screen; keep list strictly in the app.
- **User-First Merge**: If user enters a value, keep it as primary; LLM only adds missing terms/similar words/abbreviations and never overwrites user text.
- **Blank Field Drafting**: If user leaves a field blank, LLM drafts it from papers context.
- **Merge Logic**: Combine other names for same topic/similar words/abbreviations with user terms first and deduplicated LLM terms (exact match only).
- **Logging**: Log counts for user_terms, llm_added, and merged entries.


- User clicks "View logs" next to the health badge to open a drawer containing system activity history.
- User navigates to the main dashboard which displays a two-column grid layout for desktop and stacks vertically on mobile.
- User clicks "Approve & build" in the left card to submit a new job using plain text fields.
- User types instructions into the seven plain input fields and submits them for processing.
- User views recent jobs in the right column to track job status and history.
- User sees papers cards in the left section representing available resources.


### the screen Development Status
* Assistant creates `styles.css` (part 1)
* Assistant deletes temp files and verifies real files with `node --check`
* Assistant checks test output file status and reads results properly
* Assistant polls the output file while the detached run progresses
* Assistant cleans up temp files and performs final verification of the screen


- **Log drawer display**: The log output area is a scrollable monospace container preserving all exception/error messages, tracebacks, step/stage/engine/model details
- **Main UI preserved**: Job status card remains in plain language only (no technical codes like `polling`, `queued`, `list of topics`, `other names for same topic`, or percentages)
- **Existing hooks intact**: All the screen wiring, test hooks (`ALLOWED_EXTENSIONS`, `LAYMAN_STEPS`, `PAUSED_STEP_LABELS`, `HEALTH_POLL_INTERVAL_MS`), and the 7 plain-language form fields remain unchanged


- Updated toolbar and log area styles in the Creator Portal the screen.
- Verified no stale references remain in the JavaScript code.
- Validated JS balance and executed the app test suite successfully.
- Confirmed the test suite passed with 364 tests green and 2 skipped.
- Ensured the main Job status card remains plain language only, with technical details residing exclusively in the hidden #logsDrawer.

## What I changed

- Made the log pane keyboard-scrollable and focusable with `tabindex="0"` and `aria-label="Full progress log"`.

- Implemented **new `buildLogText(job)`** to produce a full, untruncated block containing details header (Job id, Status/Step, Stage detail, File x of y, Pages, Timing, and full `job.error`) followed by every raw log line verbatim.
- Updated `renderLogs(job)` to take the whole job and re-render on any text change using a text-based guard instead of count-based logic.


## Guardrails kept intact
- The main Job status card stays plain language only; technical details live exclusively inside the hidden #logsDrawer.

## Verification
- JS bracket-balance check confirmed BALANCED OK (1643 lines).


- The system displays a complete job interface with a status area, live row, and footer dot.
- Users can submit jobs via the main form; the Submit button is disabled until readiness gates are met.
- Clicking "Cancel / End job" ends the current session and displays an empty state with a timestamp.
- After a job is submitted, users see a live row updating with progress and status indicators.
- Mobile layout adjusts the order of panels to ensure accessibility on smaller screens.
- Users can check their job status in the footer dot; clicking it reveals detailed information.
- The system displays a confirmation message after successful submission, indicating the job is being processed.


### 314. assistant
- **the screen UI Update**: The interface now features a compact header with the title on the left and a health badge on the right; the app URL input has been removed from the view.
- **Step 1 (Add papers)**: Users see a dropzone to upload files, followed by a "Continue" button and a "Clear all" option; readiness status is displayed inline without a recheck button.
- **Step 2 (App Identity)**: Users fill out seven plain fields with generic examples (e.g., photo = picture) and can skip this step if needed.
- **Step 3 (Build App)**: A single "Build my app" button is always visible but initially disabled; a build reason line and review message appear during the process.
- **Recent Jobs**: The recent jobs list now displays only information and view details; the ability to cancel jobs directly from this list has been removed.
- **Footer Status**: A small indicator in the footer shows the app connectivity (Ready, Not ready, Offline, or Checking).
- **Removed Controls**: Buttons for reloading, saving the app URLs, checking status, approving builds, and resetting have been removed from the interface.
- **Live Clock**: A live clock updates every second to reflect the last updated time of job activities.


- **Settings** — Profile menu opens Settings page with Developer Mode toggle (default OFF); enabling asks confirmation; close button hides only Settings modal.
- **Initial load** — No modals auto-open on page load; both start hidden (`display: none`).
- **Esc key** — Pressing Esc closes the currently open modal.
- **Backdrop click** — Clicking dark backdrop closes only that specific modal without affecting others.


* **Initial State**: The Profile dropdown menu is hidden and closed by default on page load; the "Profile" button shows `aria-expanded="false"`.
* **Opening Action**: Clicking the "Profile" button opens the dropdown menu, displaying options for "Recent Jobs" and "Settings"; the button updates to show `aria-expanded="true"`.
* **Closing Actions**: Clicking outside the dropdown or pressing the Escape key closes the dropdown; selecting an option ("Recent Jobs" or "Settings") also closes it.
* **Visual Feedback**: The dropdown container uses a `hidden` attribute and `aria-hidden="true"` to ensure it is not visible until explicitly opened by the user.


- **Profile Dropdown State**: The dropdown menu starts closed on page load and only opens when the "Profile" button is clicked; it closes automatically via outside clicks, pressing Escape, or selecting menu items like "Recent Jobs" or "Settings".
- **Dropdown Styling**: The menu displays as a fixed-position absolute box with rounded corners and shadow when open; it is hidden by default using CSS classes and inline styles to prevent rendering errors.
- **Modal Interaction**: Modal dialogs remain unaffected by the profile dropdown fix, retaining their own close handlers, backdrop dismissal, and Escape key functionality.
- **Test Verification**: All the screen tests pass confirming the dropdown starts closed, opens on click, and closes via specified interactions; the app tests verify detailed logging output.


- **Tab 3 Status Display**: The bottom status line ("Sent — we will start soon as this computer is free") was removed from the screen; only the top status line remains visible showing "Working / Done / Failed / Cancelled" along with stage and elapsed time.
- **Job Execution**: The system continues to run one build at a time; a second build is blocked while the first runs, and there is no queue mechanism.
- **Status Logic**: The top status line accurately reflects the current job state (Working, Done, Failed, or Cancelled) without conflicting information from a removed bottom status line.
- **Testing**: Updated tests verify that only a single status display is shown and confirm the removal of the second status line does not break functionality.


- **Elapsed clock** displays a single stable time anchored to the job's start moment; it never resets or drifts between polls.
- **Tab 2** shows only factual data: file count, page count (from PDF metadata), and file size; no estimated time or timeline is displayed.
- **Tab 3** displays "Starting..." with the live elapsed clock until at least 2–3 pages complete, then switches to a real-time remaining estimate based on actual measured page speeds.
- **Tab 3** never shows fake estimates or stage-1 time guesses; all timing is derived from real measurements after the initial pages finish.
- Clicking **Back**, **Rebuild App**, or **Cancel Job** in Tab 3 returns to the input form without showing duplicate status lines or queue messages.
- The interface displays only one status line at the top (Working / Done / Failed / Cancelled) and buttons below it; no separate bottom status notice exists.


### the screen Behavior & UI Changes
* **Tab 2 (Facts Panel):** Displays "papers", "Total size", and "Pages: not known yet" initially; updates page count only after real metadata confirms it; no time estimates or progress bars shown here.
* **Tab 3 (Estimate Panel):** Shows "Starting..." with a live elapsed clock until at least 2 pages are measured; then displays "Remaining ≈ X" based on actual measurements per page; shows "All pages read — finishing up" when complete.
* **Clock Logic:** Uses a single anchored clock reset only when switching to a new job; updates every second during processing.
* **Status Messages:** Updates headline dynamically based on progress: "Starting...", "Remaining ≈ X", "All pages read — finishing up", "Paused", or "Finished".
* **No Invented Estimates:** All previous rough estimates and constants are removed; only real-time measurements drive the display.


- **LLM Drop & Evidence Preservation**: Applies drop logic to similar words, bodyTerms, titles, and concepts (not just similar words); preserves evidence if edited=false; shows "Dropped by AI - not used" with reason + evidence snippet + "Keep anyway" checkbox unless overridden; bulk approve skips dropped items unless overridden.
- **Noisy Slash Pairs & reading your papers Filtering**: Pre-checks slash-joined concepts (e.g., TCP/IP) and drops them if no context exists; excludes date/version/shape patterns (e.g., 24/7, v1/2); drops truncated reading your papers fragments (e.g., "b-a3b" in "35B-A3B") or single generic words with numbers; enforces exact acronym casing from snippets.


### Status & Timing Display
* **Time Estimates**: Never display "Almost done", "Finishing up", or "Almost there". Show a real estimate (e.g., "About 1 min left") only when timing samples exist; otherwise show "Calculating..." with current stage/batch and elapsed time.
* **Progress Indicator**: Advance the progress indicator with batch/step progress instead of leaving it stuck at 75%.

### Live Extracted Text Panel (Tab 3 Build Status)
* **Structure**: Collapsible per-page rows (Page 1, Page 2... Page N) with a search box to find words across pages.

### Step 1B Spelling Diff & Heartbeats
* **Spelling View**: Displays a "Step 1B - Spelling" view with two columns (`Original` | `Corrected`), highlighted changes, total corrections count, and windows done/total. Emits per-window diff entries `{window, original, corrected, changes: [{old, new}]}`.
* **Heartbeats**: Emits a log heartbeat roughly every 30 seconds during Step 1B showing "Step 1B still running, batch X/Y, window A/B, elapsed Xs".

### Review Screen Extracted Text View
* **Location**: Added to the Review screen.
* **Functionality**: Allows viewing extracted text per file and per page.


- `tabHeaderTechnical` is now enabled (removes `disabled`, `aria-disabled="true"`, and `tabIndex="-1"` when Developer Mode is ON)
- A click listener on `tabHeaderTechnical` opens the Technical tab only when Developer Mode is ON
- Developer Mode does not auto-switch to the Technical tab; it only enables the header, requiring a manual click to open it
- The `renderTechnicalDetails()` step remains guarded by `if (!developerMode) return` and preserves the Compare state when returning with "Back to Build Status"


* **Step 1 Gold reading your papers Logic**: Native text is checked first; if it contains ≥100 characters and low gibberish, native text is used without reading your papers. Otherwise, the image is preprocessed using only grey scaling and OTSU thresholding (no upscales or autocontrast).
* **Test Suite Updates**: New tests verify that native text is prioritized over reading your papers for readable papers, that specific language combinations are used correctly, that word count does not influence engine selection, and that HARD pages retain their raw text.


### System Status & Configuration

### reading your papers Functionality
* RapidOCR is optional and currently not installed in this environment.
