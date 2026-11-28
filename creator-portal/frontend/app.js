/**
 * Creator Knowledge-Pack Studio — frontend logic.
 *
 * Plain JavaScript: no build step and no dependencies. It talks to the FastAPI
 * backend:
 *
 *   POST /api/jobs              submit a job (multipart form + files)
 *   GET  /api/jobs/{job_id}     poll status / step / progress / logs / output
 *   GET  /api/jobs              recent jobs
 *   GET  /health                backend reachability
 *
 * Serve this folder over HTTP (see README.md) — browsers block ES modules and
 * cross-origin fetches on the file:// protocol.
 */

/* ------------------------------------------------------------------ config */

// Used only when the page is NOT served over http(s) (e.g. opened via file://)
// or when a separate static dev server hosts the UI. When the backend serves
// this page itself (single-URL hosting), the API lives at the page origin.
const FALLBACK_API_BASE = "http://127.0.0.1:8000";
const POLL_INTERVAL_MS = 1000;            // how often to refresh a running job
const POLL_TIMEOUT_MS = 15 * 60 * 1000;   // give up polling after 15 minutes
const TERMINAL_STATUSES = new Set(["completed", "failed"]);
const ALLOWED_EXTENSIONS = [
  ".pdf", ".docx", ".txt", ".md", ".html", ".htm", ".csv", ".json", ".xlsx", ".epub",
];

/* --------------------------------------------------------------- DOM refs */

const $ = (id) => document.getElementById(id);

const apiInput = $("apiBase");
const healthBadge = $("healthBadge");
const jobForm = $("jobForm");
const fileInput = $("files");
const dropZone = $("dropZone");
const fileList = $("fileList");
const submitBtn = $("submitBtn");
const resetBtn = $("resetBtn");
const formMessage = $("formMessage");
const jobIdLine = $("jobIdLine");
const statusBadge = $("statusBadge");
const stepText = $("stepText");
const progressBar = $("progressBar");
const progressText = $("progressText");
const errorBox = $("errorBox");
const outputsBox = $("outputs");
const manifestPreview = $("manifestPreview");
const logsBox = $("logs");
const refreshBtn = $("refreshBtn");
const recentJobsBody = $("recentJobs");

/* ------------------------------------------------------------------- state */

let detectedApiBase = null; // set by resolveApiBase() after probing the page origin
let selectedFiles = [];     // File[] chosen by the user
let currentJobId = null;    // job currently shown in the status panel
let pollTimer = null;       // setTimeout handle
let pollStartedAt = 0;      // ms timestamp of the first poll
let renderedLogCount = -1;  // avoids re-rendering an identical log list

/* ---------------------------------------------------------------- helpers */

/** `?api=…` from the query string (no trailing slash), or null. */
function queryApiBase() {
  const value = new URLSearchParams(window.location.search).get("api");
  return value && value.trim() ? value.trim().replace(/\/+$/, "") : null;
}

/** A previously saved base URL from localStorage (no trailing slash), or null. */
function storedApiBase() {
  const value = window.localStorage.getItem("apiBase");
  return value && value.trim() ? value.trim().replace(/\/+$/, "") : null;
}

/** The origin this page is served from, or null on the file:// protocol. */
function pageOrigin() {
  const { protocol, origin } = window.location;
  return protocol === "http:" || protocol === "https:" ? origin : null;
}

/**
 * Default backend base URL.
 *
 * When the API serves this page itself (single-URL hosting, e.g. a shared
 * tunnel link) the API sits on the same origin, so we must NOT hardcode
 * 127.0.0.1:8000 — that would break for anyone opening the link from another
 * machine.
 */
function defaultApiBase() {
  return detectedApiBase || pageOrigin() || FALLBACK_API_BASE;
}

/** Backend base URL: ?api=… > localStorage > auto-detected default. */
function getApiBase() {
  return (queryApiBase() || storedApiBase() || defaultApiBase()).replace(/\/+$/, "");
}

/** True when `origin` answers /health the way this backend does. */
async function originServesApi(origin) {
  try {
    const response = await fetch(origin + "/health", { cache: "no-store" });
    if (!response.ok) return false;
    const payload = await response.json();
    return Boolean(payload) && payload.status === "ok";
  } catch {
    return false;
  }
}

/**
 * Decide the API base on first load (only when nothing explicit is configured):
 *   * the page origin answers /health -> single-URL hosting, keep the origin;
 *   * otherwise -> the UI is served separately (e.g. `python -m http.server
 *     5173`), so fall back to the local backend at 127.0.0.1:8000.
 */
async function resolveApiBase() {
  if (queryApiBase() || storedApiBase()) return;   // explicit config always wins
  const origin = pageOrigin();
  if (!origin) return;                             // file:// -> fallback
  if (await originServesApi(origin)) return;       // served by the API itself
  detectedApiBase = FALLBACK_API_BASE;
}

function apiUrl(path) {
  return getApiBase() + path;
}

function formatTime(iso) {
  if (!iso) return "—";
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? iso : date.toLocaleString();
}

function shortId(id) {
  return id ? id.slice(0, 8) + "…" : "—";
}

/** Render "generating_manifest" as "Generating manifest". */
function humanise(value) {
  if (!value) return "—";
  const spaced = String(value).replace(/_/g, " ");
  return spaced.charAt(0).toUpperCase() + spaced.slice(1);
}

function setMessage(text, kind) {
  formMessage.textContent = text || "";
  formMessage.className = "message" + (kind ? " " + kind : "");
}

function showError(text) {
  errorBox.hidden = !text;
  errorBox.textContent = text || "";
}

/** Read a named form field's trimmed value ("" when missing). */
function fieldValue(name) {
  const node = jobForm.querySelector('[name="' + name + '"]');
  return node && typeof node.value === "string" ? node.value.trim() : "";
}

async function safeJson(response) {
  try {
    return await response.json();
  } catch {
    return null;
  }
}

/* --------------------------------------------------------- file selection */

function extensionOf(name) {
  const dot = name.lastIndexOf(".");
  return dot === -1 ? "" : name.slice(dot).toLowerCase();
}

function addFiles(fileListLike) {
  const rejected = [];
  for (const file of Array.from(fileListLike)) {
    if (!ALLOWED_EXTENSIONS.includes(extensionOf(file.name))) {
      rejected.push(file.name);
      continue;
    }
    const duplicate = selectedFiles.some((f) => f.name === file.name && f.size === file.size);
    if (!duplicate) selectedFiles.push(file);
  }
  renderFileList();
  if (rejected.length) {
    setMessage("Skipped unsupported file(s): " + rejected.join(", "), "error");
  }
}

function renderFileList() {
  fileList.innerHTML = "";
  selectedFiles.forEach((file, index) => {
    const item = document.createElement("li");

    const label = document.createElement("span");
    label.textContent = file.name + " (" + Math.max(1, Math.round(file.size / 1024)) + " KB)";

    const remove = document.createElement("button");
    remove.type = "button";
    remove.className = "remove";
    remove.textContent = "✕";
    remove.title = "Remove " + file.name;
    remove.addEventListener("click", () => {
      selectedFiles.splice(index, 1);
      renderFileList();
    });

    item.append(label, remove);
    fileList.append(item);
  });
}

fileInput.addEventListener("change", () => {
  addFiles(fileInput.files);
  fileInput.value = ""; // let the user re-pick the same file
});

["dragenter", "dragover"].forEach((type) =>
  dropZone.addEventListener(type, (event) => {
    event.preventDefault();
    dropZone.classList.add("dragover");
  })
);
["dragleave", "drop"].forEach((type) =>
  dropZone.addEventListener(type, (event) => {
    event.preventDefault();
    dropZone.classList.remove("dragover");
  })
);
dropZone.addEventListener("drop", (event) => {
  if (event.dataTransfer && event.dataTransfer.files) addFiles(event.dataTransfer.files);
});

/* ------------------------------------------------------------ submit a job */

const MANIFEST_FIELDS = [
  "package_id", "display_name", "primary_subject",
  "version", "role_persona", "domain_rules", "sample_questions",
];

async function submitJob(event) {
  event.preventDefault();
  showError("");
  setMessage("");

  if (selectedFiles.length === 0) {
    setMessage("Please add at least one document.", "error");
    return;
  }

  // Build the multipart body the backend expects: repeated "files" + fields.
  const form = new FormData();
  selectedFiles.forEach((file) => form.append("files", file, file.name));
  MANIFEST_FIELDS.forEach((name) => {
    const value = fieldValue(name);
    if (value) form.append(name, value); // empty fields fall back to backend defaults
  });

  submitBtn.disabled = true;
  setMessage("Uploading " + selectedFiles.length + " file(s)…");

  try {
    const response = await fetch(apiUrl("/api/jobs"), { method: "POST", body: form });
    const payload = await safeJson(response);
    if (!response.ok) throw new Error(describeError(response, payload));

    setMessage("Job " + shortId(payload.job_id) + " queued.", "ok");
    jobForm.reset();
    selectedFiles = [];
    renderFileList();
    startPolling(payload.job_id);
    loadRecentJobs();
  } catch (error) {
    setMessage("Could not submit the job.", "error");
    showError(String(error.message || error));
  } finally {
    submitBtn.disabled = false;
  }
}

/** Turn an error response into a readable message (FastAPI uses `detail`). */
function describeError(response, payload) {
  let detail = payload && (payload.detail || payload.message);
  if (Array.isArray(detail)) detail = detail.map((item) => item.msg || JSON.stringify(item)).join("; ");
  return detail ? String(detail) : "Request failed with HTTP " + response.status + ".";
}

jobForm.addEventListener("submit", submitJob);

resetBtn.addEventListener("click", () => {
  selectedFiles = [];
  renderFileList();
  setMessage("");
  showError("");
});

/* ----------------------------------------------------------------- polling */

function startPolling(jobId) {
  currentJobId = jobId;
  renderedLogCount = -1;
  pollStartedAt = Date.now();
  jobIdLine.textContent = "Job ID: " + jobId;
  if (pollTimer) clearTimeout(pollTimer);
  pollOnce();
}

function stopPolling() {
  if (pollTimer) clearTimeout(pollTimer);
  pollTimer = null;
}

async function pollOnce() {
  if (!currentJobId) return;

  try {
    const response = await fetch(apiUrl("/api/jobs/" + currentJobId));
    if (response.status === 404) {
      showError("Job not found on the backend (was the server restarted?).");
      stopPolling();
      return;
    }
    if (!response.ok) throw new Error("HTTP " + response.status);

    const job = await response.json();
    renderJob(job);

    if (TERMINAL_STATUSES.has(job.status)) {
      stopPolling();
      loadRecentJobs();
      return;
    }
    if (Date.now() - pollStartedAt > POLL_TIMEOUT_MS) {
      showError("Stopped polling after 15 minutes — press Refresh to check again.");
      stopPolling();
      return;
    }
    pollTimer = setTimeout(pollOnce, POLL_INTERVAL_MS);
  } catch (error) {
    showError("Lost contact with the backend: " + (error.message || error));
    pollTimer = setTimeout(pollOnce, POLL_INTERVAL_MS * 3); // back off and retry
  }
}

/* --------------------------------------------------------------- rendering */

function renderJob(job) {
  jobIdLine.textContent = "Job ID: " + job.job_id;

  statusBadge.textContent = job.status;
  statusBadge.className = "badge badge-" + job.status;

  stepText.textContent = "step: " + humanise(job.step);

  const progress = Number.isFinite(job.progress) ? job.progress : 0;
  progressBar.style.width = progress + "%";
  progressText.textContent = progress + "%";

  showError(job.error || "");
  renderLogs(job.logs || []);
  renderOutputs(job);
  renderManifest(job.manifest);
}

function renderLogs(lines) {
  if (lines.length === renderedLogCount) return; // nothing new to show
  renderedLogCount = lines.length;
  logsBox.textContent = lines.length ? lines.join("\n") : "No log lines yet…";
  logsBox.scrollTop = logsBox.scrollHeight; // keep the newest line visible
}

function renderOutputs(job) {
  outputsBox.innerHTML = "";
  const output = job.output;

  if (!output) {
    outputsBox.innerHTML = '<p class="muted">No outputs yet.</p>';
    return;
  }

  const links = [];
  if (output.download_url) {
    links.push({ url: output.download_url, label: "manifest.json", tag: "manifest" });
  }
  if (output.database_url) {
    links.push({ url: output.database_url, label: "knowledge.db", tag: "database" });
  }

  // Show any extra artefacts the job produced (skip the two above).
  const known = new Set(["manifest.json", "knowledge.db"]);
  (output.output_files || []).forEach((name) => {
    if (!known.has(name)) {
      links.push({
        url: "/api/jobs/" + job.job_id + "/output/" + encodeURIComponent(name),
        label: name,
        tag: "file",
      });
    }
  });

  if (links.length === 0) {
    outputsBox.innerHTML = '<p class="muted">Ingestion produced no downloadable files.</p>';
    return;
  }

  links.forEach((link) => {
    const anchor = document.createElement("a");
    anchor.className = "download";
    anchor.href = apiUrl(link.url);
    anchor.target = "_blank";      // FileResponse sends Content-Disposition: attachment
    anchor.rel = "noopener";

    const name = document.createElement("span");
    name.textContent = link.label;
    const tag = document.createElement("span");
    tag.className = "tag";
    tag.textContent = link.tag;

    anchor.append(document.createTextNode("⬇ "), name, document.createTextNode(" "), tag);
    outputsBox.append(anchor);
  });
}

function renderManifest(manifest) {
  if (!manifest) {
    manifestPreview.textContent = "—";
    manifestPreview.classList.add("muted");
    return;
  }
  manifestPreview.classList.remove("muted");
  manifestPreview.textContent = JSON.stringify(manifest, null, 2);
}

refreshBtn.addEventListener("click", () => {
  if (!currentJobId) return;
  if (pollTimer) clearTimeout(pollTimer);
  pollOnce();
});

/* ------------------------------------------------------------- recent jobs */

async function loadRecentJobs() {
  try {
    const response = await fetch(apiUrl("/api/jobs"));
    if (!response.ok) throw new Error("HTTP " + response.status);
    const jobs = await response.json();

    recentJobsBody.innerHTML = "";
    if (!jobs.length) {
      recentJobsBody.innerHTML = '<tr><td colspan="6" class="muted">No jobs yet.</td></tr>';
      return;
    }

    jobs.slice(0, 25).forEach((job) => {
      const row = document.createElement("tr");

      const idCell = document.createElement("td");
      const code = document.createElement("code");
      code.textContent = shortId(job.job_id);
      code.title = job.job_id;
      idCell.append(code);

      const packageCell = document.createElement("td");
      packageCell.textContent = job.package_id || job.display_name || "—";

      const statusCell = document.createElement("td");
      const badge = document.createElement("span");
      badge.className = "badge badge-" + job.status;
      badge.textContent = job.status;
      statusCell.append(badge);

      const stepCell = document.createElement("td");
      stepCell.textContent = humanise(job.step);

      const updatedCell = document.createElement("td");
      updatedCell.textContent = formatTime(job.updated_at);

      const actionCell = document.createElement("td");
      const viewBtn = document.createElement("button");
      viewBtn.type = "button";
      viewBtn.className = "ghost small";
      viewBtn.textContent = "View";
      viewBtn.addEventListener("click", () => startPolling(job.job_id));
      actionCell.append(viewBtn);

      row.append(idCell, packageCell, statusCell, stepCell, updatedCell, actionCell);
      recentJobsBody.append(row);
    });
  } catch (error) {
    recentJobsBody.innerHTML =
      '<tr><td colspan="6" class="muted">Could not load jobs: ' +
      String(error.message || error) +
      "</td></tr>";
  }
}

/* ------------------------------------------------------------- health check */

async function checkHealth() {
  healthBadge.className = "badge badge-unknown";
  healthBadge.textContent = "checking…";
  try {
    const response = await fetch(apiUrl("/health"));
    if (!response.ok) throw new Error("HTTP " + response.status);
    const payload = await response.json();
    healthBadge.className = "badge badge-completed";
    healthBadge.textContent = "connected";
    healthBadge.title = "work dir: " + (payload.work_dir || "unknown");
  } catch {
    healthBadge.className = "badge badge-failed";
    healthBadge.textContent = "offline";
    healthBadge.title = "Start the backend with: uvicorn app.main:app --port 8000";
  }
}

/* --------------------------------------------------------- backend URL UI */

apiInput.value = getApiBase();

function saveApiBase() {
  window.localStorage.setItem("apiBase", apiInput.value.trim().replace(/\/+$/, ""));
}

apiInput.addEventListener("change", () => {
  saveApiBase();
  checkHealth();
  loadRecentJobs();
});

$("saveApi").addEventListener("click", () => {
  saveApiBase();
  setMessage("Backend URL saved.", "ok");
  checkHealth();
  loadRecentJobs();
});

/* --------------------------------------------------------------------- init */

async function init() {
  await resolveApiBase();          // single-URL hosting vs. a separate dev server
  apiInput.value = getApiBase();
  checkHealth();
  loadRecentJobs();
  setInterval(checkHealth, 15000); // keep the connection badge honest
}

init();



