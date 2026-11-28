# Creator Portal — Frontend

A small, dependency-free web UI for the knowledge-pack backend. It lets you
submit build jobs (documents + manifest fields), watch the job's live status,
progress and logs, and download the generated `manifest.json` and `knowledge.db`.

There is **no build step and no `npm install`** — it is plain HTML, CSS and
JavaScript. You only need a browser and Python (already required for the backend).

```
creator-portal/frontend/
├── index.html   # page structure (form + status panel + recent jobs)
├── styles.css   # all styling
├── app.js       # talks to the API: submit, poll, render, download
└── README.md    # this file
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
`file://` protocol — so serve the folder over HTTP. Pick whichever you have:

```bash
# Option A — Python (no install needed)
cd creator-portal/frontend
python -m http.server 5173
```

```bash
# Option B — Node, if you have it
cd creator-portal/frontend
npx serve -l 5173
```

## 3. Open it

Go to <http://127.0.0.1:5173>. The badge in the top-right shows **connected**
when the backend is reachable, or **offline** (hover it for a hint) when it is not.

---

## Using the UI

1. **Add documents.** Drag files onto the drop zone or click *browse*. At least
   one file is required. Allowed types: `pdf, docx, txt, md, html, htm, csv,
   json, xlsx, epub` (the same whitelist the backend enforces).
2. **Fill in manifest fields** (all optional — the backend applies safe defaults
   when a field is empty):

   | Field | Example | Notes |
   |---|---|---|
   | `package_id` | `handbook_v1` | Stable pack id. Derived from the first filename if omitted. |
   | `display_name` | `Team Handbook` | Shown in the app UI. |
   | `primary_subject` | `HR` | Broad subject area. |
   | `version` | `1.0.0` | Pack version. |
   | `role_persona` | `You are a precise HR assistant…` | System persona. |
   | `domain_rules` | `Quote exact section names…` | Answering rules. |
   | `sample_questions` | one question per line | Sent as newline-separated text. |

3. **Click *Build knowledge pack*.** The job is queued and the right-hand panel
   starts polling `GET /api/jobs/{job_id}` about once per second.
4. **Watch the job.** The panel shows the `status` badge
   (`queued → running → completed` / `failed`), the current `step`
   (`validating_inputs → generating_manifest → ingesting_documents`), a progress
   bar, the log lines, a preview of the generated `manifest`, and the error
   message if the job failed.
5. **Download the outputs.** Once available, buttons appear for
   `manifest.json` (`output.download_url`) and `knowledge.db`
   (`output.database_url`), plus any other files in `output.output_files`.
6. **Recent jobs** (bottom of the page) lists previous builds from
   `GET /api/jobs`; click *View* to re-open one in the status panel.

---

## Pointing at a different backend

The **Backend URL** box in the header controls where requests go. It is resolved in
this order:

1. `?api=` query parameter — e.g. <http://127.0.0.1:5173/?api=http://127.0.0.1:9000>
2. the value saved in `localStorage` (use the **Save** button)
3. **auto-detected:** this page's own origin (`window.location.origin`) when it
   answers `GET /health` like the backend — this is what makes one shared link
   work for testers on other machines
4. otherwise `http://127.0.0.1:8000` (the separate-dev-server setup above)

> **Single-URL mode.** The backend also serves this folder at `/`, so you can skip
> step 2 entirely and just open <http://127.0.0.1:8000/> (or your tunnel/VM URL).
> See *Hosting & sharing the portal* in `creator-portal/backend/README.md`.

## API endpoints used

| Action | Request |
|---|---|
| Backend check | `GET /health` |
| Submit job | `POST /api/jobs` — multipart: repeated `files` + the manifest fields |
| Poll status | `GET /api/jobs/{job_id}` |
| Recent jobs | `GET /api/jobs` |
| Download artefact | `GET /api/jobs/{job_id}/output/{filename}` |

## Troubleshooting

- **Badge says *offline*** — the backend is not running, or it is on a different
  port. Start uvicorn (step 1) and/or correct the Backend URL.
- **"Skipped unsupported file(s)"** — that file extension is not in the backend
  whitelist. Convert the document (e.g. save as PDF/DOCX/TXT) and re-add it.
- **Job ends as `failed`** — read the error box and the log lines. A common cause
  is that the optional ingestion dependencies (`pymupdf`,
  `sentence-transformers`, …) are not installed, so the knowledge-DB builder
  cannot run. `manifest.json` is still generated; install the optional
  dependencies listed in `creator-portal/backend/requirements.txt` for real
  ingestion. See the backend README for `INGESTION_COMMAND` / `BUILDER_SCRIPT`.
- **The page loads but nothing happens / module errors** — you opened
  `index.html` directly from disk. Serve it over HTTP (step 2).

## Notes

- Everything runs locally; nothing is uploaded anywhere except to your own
  backend on `127.0.0.1`.
- The UI never writes to the repository — job data lives under the backend's
  `WORK_DIR` (default `creator-portal/backend/data/jobs/…`).

