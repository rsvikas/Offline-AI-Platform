# Creator Portal - Frontend

A small, dependency-free web UI for the knowledge-pack backend. You add your
documents, describe the app in plain words, then watch the build - and approve
what was found - without ever reading JSON.

There is **no build step and no `npm install`**: plain HTML, CSS and JavaScript.
You only need a browser and Python (already required for the backend).

```
creator-portal/frontend/
  index.html   # page structure: top bar, 3-step wizard, Profile modals
  styles.css   # all styling
  app.js       # talks to the API: submit, poll, render, download
  README.md    # this file
```

---

## 1. Start the backend first

In one terminal:

```bash
cd creator-portal/backend
python -m venv .venv
# Windows:  .venv\Scripts\Activate.ps1
# macOS/Linux:  source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Check it is alive: <http://127.0.0.1:8000/health> should return
`{"status":"ok","work_dir":"..."}`.

> The backend allows browser requests from any origin (`CORS` is wide open in
> this prototype), so the UI can run on a different port.

## 2. Serve the frontend

The page uses JavaScript modules and `fetch`, which browsers block on the
`file://` protocol - so serve the folder over HTTP. Pick whichever you have:

```bash
# Option A - Python (no install needed)
cd creator-portal/frontend
python -m http.server 5173
```

```bash
# Option B - Node, if you have it
cd creator-portal/frontend
npx serve -l 5173
```

## 3. Open it

Go to <http://127.0.0.1:5173>. The small dot in the footer reads **Ready**,
**Not ready** or **Offline**; the top bar itself never shows a server status.

---

## The page at a glance

### Minimal top bar

- **Left:** the application name only (`Creator Knowledge-Pack Studio`).
- **Right:** the version (`v1.0.0`) and the date the page was updated
  (`Updated <date>`). There is **no** server-health / status pill here.
- **Profile** (top right) opens a menu with exactly two items:
  **Recent Jobs** and **Settings**. There is **no Logout**.

#### Profile -> Recent Jobs

Every past build, from `GET /api/jobs`, with these columns:

| Column | Meaning |
|---|---|
| **Job Name** | `display_name`, else `package_id`, else a short job id |
| **Build Date** | when the job was created (`created_at`) |
| **Status** | the same plain words the status card uses |
| **View Details** | opens that job in step 3 (Build Status) |
| **Download APK** | downloads the job's `.apk` (or `.aab`) from `output.output_files` |

Below the table, **Build History / Download Previous APKs** lists the app of
every finished build with its own **Download** button.

#### Profile -> Settings

One switch: **Developer Mode** (default **OFF**, remembered between visits).

- Turning it **ON** first asks
  *"Are you sure you want to enable Developer Mode?"*; if you decline it stays OFF.
- Enabling or disabling it never interrupts a running job - polling, the live
  clock and Cancel Job keep working.
- While it is OFF the **Technical Details** step does not exist at all.

### The strict 3-step wizard

The wizard has three steps:

1. **1. Upload Documents**
2. **2. App Details**
3. **3. Build Status**

plus a fourth, **Technical Details**, which only exists while Developer Mode is ON.

The tab headers are **disabled on purpose**: you never jump between steps by
clicking a header. Each step has the buttons that move you:

| Step | Buttons |
|---|---|
| 1. Upload Documents | **Continue** (enabled once at least one valid document is added), **Clear All** |
| 2. App Details | **Back**, **Build App** (exactly two buttons) |
| 3. Build Status | **View logs**, **Cancel Job**, **Back**, **Rebuild App**, plus the review-pause buttons |

## Tab 1 - Upload Documents

- **Drag & drop** files onto the drop zone, or click **browse**.
- **File list** - every chosen file with its size and a validation status
  (`Ready`, `Not allowed`, `Empty file`), and a per-file **x** to remove it.
- **Clear All** empties the list and the App Details form.
- **Continue** stays disabled until at least one valid document is present, then
  moves you to step 2.
- Allowed types: `pdf, docx, doc, odt, rtf, txt, md, xlsx, xls, csv, ods, pptx,
  ppt, odp, jpg, jpeg, png, tiff, webp, bmp, heic, html, htm, zip` (the same
  whitelist the backend enforces).
- The readiness line under the buttons says whether this computer can build;
  a missing Java/SDK or a missing local model blocks **Build App** and the
  reasons are listed inline.

## Tab 2 - App Details

Plain-language fields. Leave any of them blank and the backend fills it from
your documents; your own entry is never overwritten.

| Field | Feeds |
|---|---|
| **App name** | `manifest.display_name` |
| **What is this app about?** | `manifest.description` |
| **How should it answer questions?** | `manifest.role_persona` |
| **What role should the app take on?** | `manifest.primary_subject` |
| **What rules should the app follow?** | `manifest.domain_rules` |
| **Synonyms - other words for the same thing** (`photo = picture`) | `aliases.synonyms` |
| **Aliases - short forms people use** (`ID = Identity Document`) | `aliases.synonyms` |

Each field can also show a **Suggested from documents** line with an **Approve**
button; approving only ever fills a blank field.

There are **no** model-selection or advanced-settings controls. The step ends
with exactly two buttons:

- **Back** - return to step 1.
- **Build App** - uploads the files and the fields, starts the job and moves you
  to step 3. It is disabled while a build is active, so a second click can never
  start a second job.

## Tab 3 - Build Status

Everything about the running job lives here.

- **Live clock** - **Time so far** and **Time left**, ticking every second while
  the job is active; a paused job shows *Paused* and a finished one *Finished*.
- **Stage / progress** - the plain-word stage, what is happening right now, file
  and page progress, a rough estimate that refines as work continues, and the
  reassurance line.
- **View logs** - opens the full, untruncated log inside `#logsDrawer`
  (multi-line entries, errors and stack traces included). It is available to
  everyone and never requires Developer Mode.
- **Copy logs** - copies exactly what the drawer shows, using the Clipboard API
  with a hidden-textarea `execCommand("copy")` fallback.
- **Cancel Job** - the only cancel control in the whole UI, and it lives here.
  It asks for confirmation, stops the job at its next checkpoint and parks it as
  `cancelled`.

### Review pause

When the pack is ready the job pauses and the review block appears with four
plain-language fields: **Role**, **Rules**, **Synonyms** and **Aliases**
(comma-separated lists such as `photo = picture, image`; the backend stores them
as the JSON alias table). There is **no Reject button**.

- The fields are **read-only** until you press **Edit**.
- After **Edit** you must press **Save** before **Approve & Continue** becomes
  available again.
- If you never press **Edit**, **Approve & Continue** can be pressed straight away.
- **Compare with Original** is an optional helper that shows the details as they
  were loaded next to your current ones.
- With **Developer Mode ON** the same block also offers raw `manifest.json` /
  `aliases.json` editors (**Save raw JSON**).

**Approve & Continue** saves (`PUT /api/jobs/{id}/review`) and starts packaging
(`POST /api/jobs/{id}/continue-build`).

### After a cancel or a failure

- While a job is running or queued, **Back** is deactivated so you cannot wander
  off mid-build.
- The moment you press **Cancel Job**, or the job fails, both **Back** and
  **Rebuild App** are enabled immediately:
  - **Back** returns you to step 2 (and step 1) to change your inputs.
  - **Rebuild App** starts a fresh build straight away with the same files and the
    same form, without pressing Back first. A still-active job is cancelled first,
    so two jobs never overlap.

## Technical Details (Developer Mode only)

While **Settings -> Developer Mode** is ON, a **Technical Details** button appears
in step 3 and a fourth tab header becomes visible. The step shows the raw job
payload JSON, the produced output files, and the current `manifest.json` and
`aliases.json`.

**Back to Build Status** returns to step 3. Turn Developer Mode OFF and the step
disappears immediately (you are moved back to step 3 if you were on it).

---

## Pointing at a different backend

There is no URL box on the page any more. The API base is resolved in this order:

1. the `?api=` query parameter - e.g.
   <http://127.0.0.1:5173/?api=http://127.0.0.1:9000>
2. a value saved in `localStorage` under the key `apiBase`
3. **auto-detected:** this page's own origin, when it answers `GET /health` like
   the backend - this is what makes one shared link work for testers elsewhere
4. otherwise `http://127.0.0.1:8000` (the separate-dev-server setup above)

> **Single-URL mode.** The backend also serves this folder at `/`, so you can skip
> step 2 entirely and just open <http://127.0.0.1:8000/> (or your tunnel/VM URL).
> See *Hosting & sharing the portal* in `creator-portal/backend/README.md`.

## API endpoints used

| Action | Request |
|---|---|
| Backend + model readiness | `GET /health` |
| Submit job | `POST /api/jobs` - multipart: repeated `files`, the form fields and `review_before_build=true` |
| Poll status | `GET /api/jobs/{job_id}` |
| Recent jobs | `GET /api/jobs` |
| Download artefact (APK) | `GET /api/jobs/{job_id}/output/{filename}` |
| Read review JSONs | `GET /api/jobs/{job_id}/review` |
| Save review JSONs | `PUT /api/jobs/{job_id}/review` - `{"manifest": {...}, "aliases": {...}}` |
| Build APK after review | `POST /api/jobs/{job_id}/continue-build` |
| Retry the failed model checks | `POST /api/jobs/{job_id}/retry-llm` |
| Cancel / end a job | `POST /api/jobs/{job_id}/cancel` |

## Troubleshooting

- **Footer dot says *Offline*** - the backend is not running, or it is on a
  different port. Start uvicorn (step 1) or pass `?api=http://host:port`.
- **"Skipped file(s) we cannot read"** - that file extension is not in the
  whitelist. Convert the document (for example to PDF/DOCX/TXT) and re-add it.
- **Build App is greyed out** - read the reason under the buttons: no document
  added, this computer is not ready (the missing checks are listed), or a job is
  already running or paused.
- **Job ends as `failed`** - read the error box and press **View logs**. A common
  cause is that the optional ingestion dependencies (`pymupdf`,
  `sentence-transformers`, ...) are not installed, so the knowledge-DB builder
  cannot run. `manifest.json` is still generated; install the optional
  dependencies listed in `creator-portal/backend/requirements.txt`. See the
  backend README for `INGESTION_COMMAND` / `BUILDER_SCRIPT`.
- **The page loads but nothing happens / module errors** - you opened
  `index.html` directly from disk. Serve it over HTTP (step 2).
- **The Technical Details tab is missing** - that is by design: enable
  **Settings -> Developer Mode** first.

## Notes

- Everything runs locally; nothing is uploaded anywhere except to your own
  backend on `127.0.0.1`.
- The UI never writes to the repository - job data lives under the backend's
  `WORK_DIR` (default `creator-portal/backend/data/jobs/...`).
- The page keeps auto-checking the job (5s while active, 10s while idle or
  paused) and refreshes `/health` every 10s; the timers tick locally once per
  second.
