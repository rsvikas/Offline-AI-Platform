# Creator Knowledge-Pack Studio — Backend Prototype

A small, modular **FastAPI** service that turns an uploaded set of source
documents plus a few manifest fields into a validated **knowledge pack**.

Each submission becomes an isolated *job*. The job is processed in the
background through clear stages, and produces a `manifest.json` (and, once an
ingestion command is wired up, a knowledge database).

```
validating_inputs -> generating_manifest -> ingesting_documents
                  -> [building_android] -> completed
                                        \-> failed
```

`building_android` is optional and only runs when `ENABLE_ANDROID_BUILD=true`.

## Layout

```
creator-portal/backend/
├── app/
│   ├── config.py                  # env-driven settings (WORK_DIR, extensions, ...)
│   ├── main.py                    # FastAPI app + lifespan wiring
│   ├── api/
│   │   ├── jobs.py                # POST/GET /api/jobs
│   │   └── projects.py            # GET /api/projects
│   ├── models/
│   │   └── schemas.py             # Pydantic request/response models + enums
│   ├── services/
│   │   ├── storage.py             # per-job directory layout & persistence
│   │   ├── manifest_builder.py    # validated manifest.json generation
│   │   └── job_store.py           # thread-safe, file-backed job registry
│   └── workers/
│       └── build_worker.py        # background pipeline + run_ingestion_step hook
├── data/                          # created at runtime (WORK_DIR), git-ignored
├── requirements.txt
└── README.md
```

## Setup

```bash
cd creator-portal/backend
python -m venv .venv
# Windows (PowerShell):  .venv\Scripts\Activate.ps1
# macOS / Linux:         source .venv/bin/activate
pip install -r requirements.txt
```

## Run the API server locally

Start the server from the `creator-portal/backend/` directory so the `app`
package resolves:

```bash
uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

Then open the interactive docs at <http://127.0.0.1:8000/docs>.

The API also serves the creator UI, so **one URL does everything**:

| URL | What it is |
|---|---|
| <http://127.0.0.1:8000/> | the creator portal UI (static `creator-portal/frontend/`) |
| <http://127.0.0.1:8000/docs> | interactive API docs |
| <http://127.0.0.1:8000/health> | liveness probe |

The UI derives its API base from `window.location.origin` whenever the backend
serves it over HTTP(S), so a shared link works for testers on other machines
with no configuration. Running the UI from a separate static server (e.g.
`python -m http.server 5173` inside `creator-portal/frontend/`) still works — the
UI probes its own origin first and falls back to `http://127.0.0.1:8000`.
Override with `?api=https://…` or the header box.

## Hosting & sharing the portal

The backend serves both the API and the UI from one origin, so a tester needs a
single link. `ENABLE_ANDROID_BUILD` stays **`false`** by default — turn it on
(plus `ANDROID_BUILD_TASK=debug`) when you want jobs to produce an APK.

### (a) Quick share from this PC (tunnel) — for invited A/B testers

Fastest way to get a link you can send to testers while everything keeps running
on your own machine (your JDK/SDK setup is reused, so APK builds work).

1. Start the backend so it serves the UI, with Android builds enabled:

   ```powershell
   cd creator-portal/backend
   $env:ENABLE_ANDROID_BUILD = "true"     # default is false
   $env:ANDROID_BUILD_TASK   = "debug"    # or release / bundleRelease
   $env:WORK_DIR             = "$env:TEMP\creator-portal-live"
   .\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
   ```

2. In a second terminal, expose port 8000 and copy the printed `https://…` URL:

   ```powershell
   cloudflared tunnel --url http://127.0.0.1:8000   # Cloudflare quick tunnel (no account)
   ngrok http 8000                                  # …or ngrok
   ```

3. Send that URL (e.g. `https://random-words.trycloudflare.com/`) to your
   testers. They open it, submit documents, watch the job progress, and download
   `manifest.json` / `knowledge.db` / `app-debug.apk` — with no local setup.

Tunnel notes:

* Keep both `uvicorn` and the tunnel running for the whole session; closing
  either invalidates the link.
* There is **no authentication** in this prototype — treat the link as a shared
  secret and stop the tunnel when the session ends.
* APK builds run on *your* PC, so jobs are serialised by `MAX_WORKERS`
  (default `2`) and a cold build takes a few minutes.
* CORS is already permissive and the UI uses the page origin, so no extra
  configuration is required.

### (b) Deploy on a cloud VM (AWS EC2 / DigitalOcean)

Recommended when the link should stay up (and APK builds should run) without your
laptop.

1. **Pick a machine.** Android builds are CPU- and disk-hungry: at least
   **4 vCPU / 16 GB RAM / 60 GB SSD** (Ubuntu 22.04 or 24.04 LTS).

2. **Install Java 17 or 21** (AGP 9.x requires 17+):

   ```bash
   sudo apt-get update
   sudo apt-get install -y openjdk-17-jdk-headless unzip git curl
   java -version
   ```

3. **Install the Android SDK** (`platforms;android-36` + `build-tools;36.0.0`,
   matching the project's `compileSdk` and build tools):

   ```bash
   export ANDROID_HOME="$HOME/android-sdk"
   mkdir -p "$ANDROID_HOME/cmdline-tools"
   curl -fsSL -o /tmp/clt.zip \
     https://dl.google.com/android/repository/commandlinetools-linux-11076708_latest.zip
   unzip -q /tmp/clt.zip -d "$ANDROID_HOME/cmdline-tools"
   mv "$ANDROID_HOME/cmdline-tools/cmdline-tools" "$ANDROID_HOME/cmdline-tools/latest"
   yes | "$ANDROID_HOME/cmdline-tools/latest/bin/sdkmanager" --licenses
   "$ANDROID_HOME/cmdline-tools/latest/bin/sdkmanager" \
     "platforms;android-36" "build-tools;36.0.0" "platform-tools"
   ```

   Persist `ANDROID_HOME` and `ANDROID_SDK_ROOT="$ANDROID_HOME"` in `~/.bashrc`;
   the packaging stage also falls back to `sdk.dir` in `local.properties`.

4. **Clone the repo and install the Python dependencies** in a virtualenv:

   ```bash
   git clone <your-repo-url> offline-ai-platform && cd offline-ai-platform
   python3 -m venv creator-portal/backend/.venv
   creator-portal/backend/.venv/bin/pip install -r creator-portal/backend/requirements.txt
   # optional — needed for real knowledge.db generation:
   creator-portal/backend/.venv/bin/pip install pymupdf python-docx beautifulsoup4 \
     ebooklib pdf2image pillow pytesseract sentence-transformers numpy openpyxl
   ```

5. **Run it bound to all interfaces** (open port 8000 in the security group /
   firewall):

   ```bash
   cd creator-portal/backend
   WORK_DIR=/var/lib/creator-portal ENABLE_ANDROID_BUILD=true ANDROID_BUILD_TASK=debug \
     .venv/bin/python -m uvicorn app.main:app --host 0.0.0.0 --port 8000
   ```

   For a long-lived deployment, run it under `systemd` behind a TLS reverse proxy
   (nginx/Caddy) so testers get an `https://` link — the UI needs no changes
   because it uses the page origin.

6. **Keep the Gradle caches warm.** The first staged build downloads the Gradle
   distribution plus all dependencies (several minutes); later builds reuse
   `~/.gradle` and are much faster.

### (c) Docker (optional)

`creator-portal/Dockerfile` is a reference image that serves the API **and** the
UI from one origin:

```bash
docker build -f creator-portal/Dockerfile -t creator-portal .   # context = repo root
docker run --rm -p 8000:8000 -v creator-portal-data:/data creator-portal
# -> http://localhost:8000/
```

The commented block at the end of the Dockerfile adds the JDK + Android SDK
layers (`--build-arg WITH_ANDROID=true`) for in-container APK builds; the VM
route above is usually simpler. A repository-root `.dockerignore` keeps the
build context small (no `.git`, `build/`, `.venv` or `_scratch`).

## Run the tests

```bash
cd creator-portal/backend
pip install pytest          # test-only dependency
python -m pytest tests -v   # hermetic suite: temp WORK_DIR + stub builder
```

`tests/conftest.py` points the suite at a temporary `WORK_DIR` and a stub
ingestion command, so the tests never write to `./data` or to
`app/src/main/assets/`. Each test module is also runnable directly, e.g.
`python tests/test_smoke.py`.

## Configuration (environment variables)

| Variable                    | Default              | Purpose                                             |
|-----------------------------|----------------------|-----------------------------------------------------|
| `WORK_DIR`                  | `./data`             | Root folder for jobs (`{WORK_DIR}/jobs/{job_id}`).  |
| `HOST` / `PORT`             | `127.0.0.1` / `8000` | Defaults for direct uvicorn runs.                   |
| `ALLOWED_EXTENSIONS`        | see `config.py`      | Comma-separated upload whitelist.                   |
| `INGESTION_COMMAND`         | *(empty)*            | Builder command override (see below).               |
| `BUILDER_SCRIPT`            | `<repo>/tools/knowledge_db/build_knowledge_db.py` | Built-in builder used when `INGESTION_COMMAND` is unset. |
| `PYTHON_EXECUTABLE`         | current interpreter  | Interpreter used to run the built-in builder.       |
| `INGESTION_TIMEOUT_SECONDS` | `3600`               | Max runtime for a single ingestion subprocess.      |
| `MAX_WORKERS`               | `2`                  | Concurrent background jobs.                         |
| `FRONTEND_DIR`              | `creator-portal/frontend` | Static UI served by the API at `/` (single URL). |
| `ENABLE_ANDROID_BUILD`      | `false`              | Opt-in Android packaging stage (see below).         |
| `ANDROID_BUILD_TASK`        | `debug`              | `debug` / `release` / `bundleRelease` (aliases: `bundle`, `aab`). |
| `ANDROID_PROJECT_DIR`       | repo root            | Android project copied into the staging workspace.  |
| `ANDROID_GRADLE_WRAPPER`    | `<repo>/gradlew[.bat]` | Gradle wrapper used for the staged build.         |
| `ANDROID_STAGING_DIR`       | `{WORK_DIR}/android-staging` | Root of the per-job isolated build copies (each job gets a short-hash subfolder). |
| `ANDROID_EXTRA_ARGS`        | *(empty)*            | Extra arguments appended to the Gradle command.     |
| `ANDROID_BUILD_TIMEOUT_SECONDS` | `1800`           | Max runtime for a single staged Gradle build.       |
| `ANDROID_KEEP_STAGING`      | `false`              | Keep the staging workspace after the build.         |
| `ENABLE_LLM_ENRICHMENT`     | `true`               | Local GGUF enrichment pass (see below).             |
| `LLM_MODEL_PATH`            | `<backend>/models/enrichment.gguf` | GGUF model file; a relative path is resolved against `creator-portal/backend`, never the current directory. |
| `LLM_CONTEXT_TOKENS` / `LLM_THREADS` | `2048` / `0` (CPU-1) | Bounded context and llama.cpp threads.       |
| `LLM_BATCH_SIZE` / `LLM_MAX_CANDIDATES` | `24` / `120` | Candidates per call / per build.           |
| `LLM_MAX_TOKENS` / `LLM_PROMPT_CHAR_BUDGET` | `768` / `5000` | Per-call generation and prompt caps. `768` leaves room for a reasoning preamble before the JSON batch answer. |
| `LLM_SAMPLE_CHUNKS`         | `6`                  | Chunks kept for grounding and the quality check.    |
| `LLM_MAX_DROP_RATIO`        | `0.5`                | Mass-drop safety cap per batch.                     |
| `LLM_BUDGET_SECONDS`        | `300`                | Total enrichment wall clock (checked between batches). |
| `LLM_QUALITY_CHECK_ENABLED` / `LLM_QUALITY_SAMPLE_PAGES` | `true` / `10` | Page-quality flags. |

## Per-job layout

```
{WORK_DIR}/jobs/{job_id}/
├── source/               # the uploaded documents
├── output/
│   ├── manifest.json     # validated pack manifest
│   ├── aliases.json      # titles / bodyTerms / auto-mined synonym candidates
│   ├── documents.json    # one metadata record per source document
│   ├── llm_enrichment.json # local LLM audit sidecar (never staged into the APK)
│   ├── knowledge.db      # built database (when ingestion runs)
│   └── app-debug.apk     # Android artefact (when ENABLE_ANDROID_BUILD=true)
├── inputs.json           # raw manifest fields from the upload
└── job_state.json        # serialized job status (survives restarts)
```

## API reference

### `POST /api/jobs`

Multipart form upload. **Files** are required; every manifest field is optional
and falls back to a safe default.

| Field              | Type   | Notes                                               |
|--------------------|--------|-----------------------------------------------------|
| `files`            | file[] | `.pdf`, `.docx`, `.txt`, `.csv`, `.xlsx`, ...       |
| `package_id`       | string | Optional; derived from the first filename if absent.|
| `display_name`     | string | Optional; derived from `package_id` if absent.      |
| `primary_subject`  | string | Optional; inferred from the pack, else `General`.   |
| `version`          | string | Optional; defaults to `0.0.0`.                      |
| `role_persona`     | string | Optional; inferred from the pack, else generic.     |
| `domain_rules`     | string | Optional; generic grounding rules if absent.        |
| `sample_questions` | string | Optional; JSON array or newline/comma separated.    |

```bash
curl -X POST http://127.0.0.1:8000/api/jobs \
  -F "files=@handbook.pdf" \
  -F "files=@faq.csv" \
  -F "package_id=handbook_v1" \
  -F "display_name=Team Handbook" \
  -F "primary_subject=HR" \
  -F "sample_questions=[\"How do I request leave?\"]"
```

Returns `202 Accepted`:

```json
{ "job_id": "3f9c...", "status": "queued", "message": "Job accepted and queued for processing." }
```

### `GET /api/jobs/{job_id}`

Returns the current `status` (`queued` / `running` / `completed` / `failed`),
the current `step`, `progress`, `logs`, the generated `manifest`, and — once
complete — the `output` block with paths and a `download_url`.

```bash
curl http://127.0.0.1:8000/api/jobs/3f9c...
```

### `GET /api/jobs`

Lists every job (newest first) as compact summaries.

### `GET /api/jobs/{job_id}/output/{filename}`

Downloads a single artefact, e.g. `/api/jobs/{job_id}/output/manifest.json`.

### `GET /api/jobs/{job_id}/review`

Returns the job's `manifest.json` and `aliases.json` as JSON objects, with
`editable: true` while the job is paused at `awaiting_review`.

### `PUT /api/jobs/{job_id}/review`

Saves edited `manifest.json` / `aliases.json` (`{"manifest": {...}, "aliases":
{...}}`; either may be omitted). Only valid while the job is `awaiting_review`
(`409` otherwise); malformed payloads return `400` with a clear message.

### `POST /api/jobs/{job_id}/continue-build`

Runs the Android packaging stage for a job paused at `awaiting_review`, using the
saved JSONs — they are staged into the APK's `assets/` next to `manifest.json`.
Returns `202`; the job is claimed synchronously, so a second call returns `409`.

### `GET /api/projects` and `GET /api/projects/{package_id}`

Groups jobs by their manifest `package_id` so the portal can list knowledge
packs and drill into a single pack's build history.

## Wiring up real ingestion

The ingestion stage calls a single hook, `run_ingestion_step`, in
`app/workers/build_worker.py`.

**Built-in default.** When `INGESTION_COMMAND` is not set, the worker runs the
in-repo builder with the current interpreter and passes the job's directories
explicitly:

```bash
"<python>" "<repo>/tools/knowledge_db/build_knowledge_db.py" \
    --source-dir "{WORK_DIR}/jobs/{job_id}/source" \
    --output-dir "{WORK_DIR}/jobs/{job_id}/output"
```

Because `--output-dir` is passed, the database is written to the job's
`output/knowledge.db` and the Android app asset
(`app/src/main/assets/databases/knowledge.db`) is **never** modified. The built
database is surfaced in the job's `output.output_files`, `output.database_path`
and `output.database_url` (`/api/jobs/{job_id}/output/knowledge.db`).

**Override.** Set `INGESTION_COMMAND` to use a different command; it supports the
`{source_dir}`, `{output_dir}` and `{job_id}` placeholders:

```bash
# macOS / Linux
export INGESTION_COMMAND="python tools/knowledge_db/build_knowledge_db.py --source-dir {source_dir} --output-dir {output_dir}"

# Windows (PowerShell)
$env:INGESTION_COMMAND = "python tools\knowledge_db\build_knowledge_db.py --source-dir {source_dir} --output-dir {output_dir}"
```

Point `BUILDER_SCRIPT` at a different builder, or at a non-existent path to
disable the built-in default (ingestion is then skipped with a clear log
message and the job still completes with its generated `manifest.json`):

```bash
export BUILDER_SCRIPT=/path/to/other_builder.py
```

**Builder CLI.** `tools/knowledge_db/build_knowledge_db.py` accepts
`--source-dir`, `--output-dir` and `--output-db` (plus `--db-name`). Without any
of them it keeps its original behaviour: read `pdf_source/` and publish to
`app/src/main/assets/databases/knowledge.db`.

**Requirements.** Real ingestion needs the optional dependencies listed in
`requirements.txt` (`pymupdf`, `sentence-transformers`, `pytesseract`, ...). If
the command is missing, times out, or exits non-zero, the job is marked
`failed` with the reason recorded in its logs.

### RapidOCR (local models)

Models are downloaded once to `tools/ocr/models/rapidocr/` (3 `.onnx` files):
- `ch_PP-OCRv4_det_infer.onnx`
- `ch_PP-OCRv4_rec_infer.onnx`
- `ch_ppocr_mobile_v2.0_cls_infer.onnx`

At runtime the code loads from that local folder only. No download happens at runtime. The engine is loaded once and reused.
Code: `tools/knowledge_db/extractors/ocr.py` -> `_rapidocr_local_paths()` / `rapidocr_text()`, log line `RapidOCR using local models from ...`.

## Optional local LLM enrichment (llama.cpp)

`app/services/llm_enrichment.py` adds a **local-only** verification pass on top of
the deterministic mining stage. It runs on the CPU with a small quantized GGUF
model through `llama.cpp` — there are **no cloud APIs, no API keys and no network
calls**, and no model is ever downloaded.

What it does (everything stays a candidate until a creator approves it):

* **candidate verification** — mined synonyms are checked against the evidence
  snippets that produced them, in batches of `LLM_BATCH_SIZE`. A "drop" verdict
  never deletes a candidate: it stays `status="auto"` / `needs_review=true` with
  an `llm` block recording the verdict and reason.
* **page quality flags** — the first `LLM_QUALITY_SAMPLE_PAGES` sampled pages are
  flagged `ok` / `low` / `garbled` for the audit trail. Extracted text, chunking
  and embeddings are never modified.
* **persona / rules grounding** — drafted wording is only accepted when every
  term and citation label it mentions appears in the pack's own titles, top
  terms, citation labels or sample chunks.
* **role / subject inference** — the model is asked what kind of helper the pack
  needs, given only the pack's own titles, top terms and sample chunks. No role,
  no subject and no domain word is compiled into the code, and there is no
  `if the text mentions X then Y` rule: the draft is accepted only when the words
  it relies on already appear in that same evidence, and the sentence starts with
  `You are `. `primary_subject` is inferred by the same call. When the model
  cannot decide (or is unavailable), `AUTO_PERSONA_FALLBACK` and the
  `General` subject are used instead.

**Model resolution.** `LLM_MODEL_PATH` (default `<backend>/models/enrichment.gguf`,
i.e. `creator-portal/backend/models/enrichment.gguf`). A relative path is resolved
against the backend folder, never against the current working directory. Put a
0.5B–1.5B Q4_K_M GGUF file there (or point `LLM_MODEL_PATH` at one) and install
the optional binding:

```bash
creator-portal/backend/.venv/bin/pip install llama-cpp-python
```

**Fallbacks (a build never fails).** If the model file is missing, `llama_cpp` is
not installed, the model cannot be loaded, a call fails, the JSON is malformed or
the model tries to drop more than `LLM_MAX_DROP_RATIO` of a batch, the pass logs
one `WARNING` and the deterministic miner output is used unchanged; the inferred
role and subject fall back to the generic persona and `General`.
`ENABLE_LLM_ENRICHMENT=false` (or `--no-llm-enrich` in `rebuild_pack.py`) skips
the pass entirely, and `tests/conftest.py` forces it off so the hermetic suite
stays deterministic.

**Audit sidecar.** When the pass actually ran, a secret-free
`output/llm_enrichment.json` is written (backend/model labels, counts, per-page
quality flags and short reasons). It is **not** a pack artefact: it is never
listed in `output_files`, never written into `documents.json`, never staged into
the APK and never published by `rebuild_pack.py --publish-assets`.

## Optional Android packaging

Set `ENABLE_ANDROID_BUILD=true` to have a job turn its `manifest.json` +
`knowledge.db` into an installable Android artefact (off by default, so
ingestion-only jobs and the test suite are unchanged):

```bash
# Windows (PowerShell)
$env:ENABLE_ANDROID_BUILD = "true"
$env:ANDROID_BUILD_TASK   = "debug"    # or release / bundleRelease (=> .aab)
```

**How the isolation works** (`app/services/android_builder.py`):

1. the Gradle project is copied into `{WORK_DIR}/android-staging/<short-hash>`
   (only the modules declared in `settings.gradle.kts`; `build/` and `.gradle/`
   are skipped so the copy stays small),
2. the job's `manifest.json` and `knowledge.db` are copied into that **copy's**
   `app/src/main/assets/`,
3. the Gradle task runs with `-p <staging>` inside the staging workspace, using
   an environment whose `ANDROID_HOME` / `ANDROID_SDK_ROOT` are populated (see
   *Windows notes* below),
4. the produced `.apk` / `.aab` is copied into the job's `output/`, and
5. the staging workspace is deleted (set `ANDROID_KEEP_STAGING=true` to keep it).
   If anything survives, the job logs a clear `WARNING` naming the folder instead
   of failing silently.

The repository's `app/src/main/assets/databases/knowledge.db` and
`app/src/main/assets/manifest.json` are **never** written to.

### Windows notes

* **Path length (`MAX_PATH`).** Windows caps paths at 260 characters and Gradle's
  generated trees (`app/build/generated/ksp/...`) already add ~150 of them. The
  per-job staging folder is therefore a **12-character hash** of the job id
  (`{WORK_DIR}/android-staging/<hash>`) instead of the full 32-character id, and
  cleanup retries through the `\\?\` extended-length prefix. If files still
  survive, the job logs a `WARNING` naming the folder — delete it manually, or
  enable Windows long-path support (`LongPathsEnabled=1` under
  `HKLM\SYSTEM\CurrentControlSet\Control\FileSystem`).
* **Android SDK discovery.** Gradle/AGP read `ANDROID_HOME` and
  `ANDROID_SDK_ROOT`, which are often unset on Windows machines that only have
  `local.properties`. The staged build fills both in automatically from the
  existing environment variables, or from `sdk.dir` in `local.properties` (the
  staged copy's first, then the project's). Override them explicitly if your SDK
  lives somewhere unusual:

  ```powershell
  $env:ANDROID_HOME = "$env:LOCALAPPDATA\Android\Sdk"
  $env:ANDROID_SDK_ROOT = $env:ANDROID_HOME
  ```

* **Daemons.** Gradle and Kotlin compile daemons keep running after the build and
  can hold locks on the staging folder. Add
  `ANDROID_EXTRA_ARGS=--no-daemon` for a fully self-contained run.

The job response then also carries:

```json
"output": {
  "output_files": ["aliases.json", "app-debug.apk", "documents.json", "knowledge.db", "manifest.json"],
  "android_artifact_path": ".../output/app-debug.apk",
  "android_artifact_url": "/api/jobs/{job_id}/output/app-debug.apk",
  "android_build_task": "assembleDebug"
}
```

The web UI surfaces the artefact automatically (it renders a download button for
every entry in `output.output_files`). A failing Gradle task fails the job with
the reason recorded in its logs.

## Notes

- This prototype does not modify any Android/Kotlin sources, Gradle build
  files, or `app/src/main/assets/`.
- The manifest produced here mirrors the Android `PackManifest` contract
  (`app/src/main/java/com/offlineai/platform/llm/PackManifest.kt`), so a pack
  built here can be dropped into the app's assets folder unchanged.

