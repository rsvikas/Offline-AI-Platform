/**
 * Creator Knowledge-Pack Studio — frontend logic.
 *
 * Plain JavaScript: no build step and no dependencies. It talks to the FastAPI
 * backend:
 *
 *   POST /api/jobs                           start a build (multipart + files)
 *   GET  /api/jobs/{job_id}                  poll status / step / progress / logs
 *   GET  /api/jobs                           recent jobs
 *   GET  /api/jobs/{job_id}/review           read the pack details to review
 *   PUT  /api/jobs/{job_id}/review           save the reviewed pack details
 *   POST /api/jobs/{job_id}/continue-build   make the app after review
 *   POST /api/jobs/{job_id}/retry-llm        retry only the failed model checks
 *   POST /api/jobs/{job_id}/cancel           cancel / end a job
 *   GET  /api/jobs/{job_id}/output/{name}    download a produced file (the APK)
 *   GET  /health                             backend + CPU-model readiness
 *
 * Layout: a strict, button-driven three-step wizard — 1. Upload Documents,
 * 2. App Details, 3. Build Status — plus a Technical Details step that exists
 * only while Developer Mode is ON. The tab headers are deliberately disabled:
 * a step is reached through the buttons inside a step (Continue / Back /
 * Build App / Rebuild App). The top bar is minimal: the app name, the version,
 * the date updated and a Profile menu (Recent Jobs + Settings).
 *
 * Serve this folder over HTTP (see README.md) — browsers block ES modules and
 * cross-origin fetches on the file:// protocol.
 */

/* ------------------------------------------------------------------ config */

// Used only when the page is NOT served over http(s) (e.g. opened via file://)
// or when a separate static dev server hosts the UI. When the backend serves
// this page itself (single-URL hosting), the API lives at the page origin.
const FALLBACK_API_BASE = "http://127.0.0.1:8000";
// The live clock ticks the timers and relative times every second, locally and
// independently of the network. Polling refreshes the job at 5s (active) / 10s
// (idle), and the health probe at 10s.
// The clock ticks once per second. Elapsed time is anchored once per job and
// never re-anchored while that job is showing; remaining time is only shown once
// real page timings exist (see measuredRemaining below).
const LIVE_CLOCK_INTERVAL_MS = 1000;
const POLL_INTERVAL_MS = 5000;
const IDLE_POLL_INTERVAL_MS = 10000;
const HEALTH_POLL_INTERVAL_MS = 10000;
const TERMINAL_STATUSES = new Set(["completed", "failed", "cancelled"]);
// Statuses a job can still be cancelled from (see POST .../cancel).
const CANCELLABLE_STATUSES = new Set(["queued", "running"]);
// Steps where the job waits for a human: polling slows until the creator acts.
const PAUSED_STEPS = new Set(["awaiting_review", "awaiting_llm_retry"]);
// A paused step is never shown as "running" — it is waiting for the creator.
const PAUSED_STEP_LABELS = {
  awaiting_review: "Waiting for review",
  awaiting_llm_retry: "Waiting for model retry",
};
// Plain-word status for the layman view: one line, no raw JSON or logs.
const LAYMAN_STEPS = {
  queued: "Step 1 of 4: Waiting to start",
  validating_inputs: "Step 2 of 4: Checking your files",
  generating_manifest: "Step 2 of 4: Preparing your app",
  ingesting_documents: "Step 2 of 4: Reading your documents",
  awaiting_review: "Step 3 of 4: Waiting for your review",
  awaiting_llm_retry: "Step 3 of 4: Waiting for the model",
  building_android: "Step 4 of 4: Making your app",
  completed: "Step 4 of 4: Done",
  failed: "Stopped",
  cancelled: "Cancelled",
};
// Plain-language "what is happening right now" for the Job status card.
const ACTIVITY_TEXT = {
  queued: "Getting ready to start…",
  validating_inputs: "Looking at the files you uploaded.",
  generating_manifest: "Writing a short summary of your app.",
  ingesting_documents: "Reading through your documents.",
  awaiting_review: "Waiting for you to check what we found.",
  awaiting_llm_retry: "Waiting to try the last check again.",
  building_android: "Making your app.",
  completed: "All done — your app is ready.",
  failed: "Something went wrong — see the message below.",
  cancelled: "Stopped.",
};
// The status badge, in plain words: never the raw backend status word.
const PLAIN_STATUS = {
  queued: "Getting ready",
  running: "Working",
  completed: "Done",
  failed: "Stopped",
  cancelled: "Cancelled",
};
// The backend's ``step_detail`` values are technical; the status area shows these
// instead. The raw value stays behind the "View logs" button.
const PLAIN_STEP_DETAIL = {
  Extracting: "reading your documents",
  OCR: "reading scanned pages",
  Spelling: "checking spelling",
  Chunking: "splitting into passages",
  Embedding: "making the search index",
};
// One plain-language sentence per pipeline stage.
const PLAIN_STAGES = {
  queued: "Waiting for a free slot on this computer.",
  validating_inputs: "Checking that every file is one we can read.",
  generating_manifest: "Writing a short summary of your app.",
  ingesting_documents: "Reading your documents.",
  awaiting_review: "Paused for you — nothing is made until you approve it.",
  awaiting_llm_retry: "Paused while the local model is tried again.",
  building_android: "Packaging your app.",
  completed: "Finished — your app is ready.",
  failed: "Stopped because of a problem.",
  cancelled: "Stopped at your request.",
};
// A short stage phrase, for the compact recent-jobs table.
const PLAIN_STAGE_SHORT = {
  queued: "Waiting",
  validating_inputs: "Checking files",
  generating_manifest: "Preparing summary",
  ingesting_documents: "Reading documents",
  awaiting_review: "Waiting for you",
  awaiting_llm_retry: "Waiting for the model",
  building_android: "Making your app",
  completed: "Done",
  failed: "Stopped",
  cancelled: "Cancelled",
};
// Remaining time is measured, never guessed: at least this many pages must have
// finished before a per-page pace (and therefore a remaining time) exists.
const MIN_MEASURED_PAGES = 2;
// The exact question asked before Developer Mode may be switched on.
const DEV_MODE_CONFIRM = "Are you sure you want to enable Developer Mode?";
// Developer Mode is remembered between visits (default OFF).
const DEV_MODE_KEY = "creatorPortalDeveloperMode";
const APP_VERSION = "v1.0.0";
// Mirrors DEFAULT_ALLOWED_EXTENSIONS in creator-portal/backend/app/config.py.
const ALLOWED_EXTENSIONS = [
  ".pdf", ".docx", ".doc", ".odt", ".rtf", ".txt", ".md",
  ".xlsx", ".xls", ".csv", ".ods", ".pptx", ".ppt", ".odp",
  ".jpg", ".jpeg", ".png", ".tiff", ".webp", ".bmp", ".heic",
  ".html", ".htm", ".zip",
];

/* --------------------------------------------------------------- DOM refs */

const $ = (id) => document.getElementById(id);

const apiInput = $("apiBase");
const appVersion = $("appVersion");
const appUpdated = $("appUpdated");
const profileBtn = $("profileBtn");
const profileMenu = $("profileMenu");
const recentJobsMenuBtn = $("recentJobsMenuBtn");
const settingsMenuBtn = $("settingsMenuBtn");
const settingsModal = $("settingsModal");
const settingsModalClose = $("settingsModalClose");
const devModeToggle = $("devModeToggle");
const devModeNote = $("devModeNote");
const recentJobsModal = $("recentJobsModal");
const recentJobsModalClose = $("recentJobsModalClose");
const recentJobsMessage = $("recentJobsMessage");
const buildHistoryList = $("buildHistoryList");
const fileInput = $("files");
const dropZone = $("dropZone");
const fileList = $("fileList");
const uploadValidation = $("uploadValidation");
const formMessage = $("formMessage");
const continueBtn = $("continueBtn");
const clearAllBtn = $("clearAllBtn");
const backToUploadBtn = $("backToUploadBtn");
const submitBtn = $("submitBtn");
const buildReason = $("buildReason");
const factFileCount = $("factFileCount");
const factFileSize = $("factFileSize");
const factPageCount = $("factPageCount");
const reviewMessage = $("reviewMessage");
const statusBadge = $("statusBadge");
const progressBar = $("progressBar");
const progressText = $("progressText");
const progressDetail = $("progressDetail");
const errorBox = $("errorBox");
const logsBox = $("logs");
const viewLogsBtn = $("viewLogsBtn");
const logsDrawer = $("logsDrawer");
const closeLogsBtn = $("closeLogsBtn");
const copyLogsBtn = $("copyLogsBtn");
const liveTextPanel = $("liveTextPanel");
const liveTextSummary = $("liveTextSummary");
const liveTextSearch = $("liveTextSearch");
const liveTextMessage = $("liveTextMessage");
const liveTextPages = $("liveTextPages");
const step1bBlock = $("step1bBlock");
const step1bCounts = $("step1bCounts");
const step1bProgress = $("step1bProgress");
const step1bRows = $("step1bRows");
const reviewTextViewBtn = $("reviewTextViewBtn");
const reviewTextBlock = $("reviewTextBlock");
const reviewTextSearch = $("reviewTextSearch");
const reviewTextMessage = $("reviewTextMessage");
const reviewTextPages = $("reviewTextPages");
const reviewTextBody = $("reviewTextBody");
const recentJobsBody = $("recentJobs");
const downloadAppBtn = $("downloadAppBtn");
const readinessNotice = $("readinessNotice");
const readinessNoticeText = $("readinessNoticeText");
const readinessList = $("readinessList");
const readinessStatus = $("readinessStatus");
const laymanStatus = $("laymanStatus");
const statusActivity = $("statusActivity");
const reassurance = $("reassurance");
const cancelJobBtn = $("cancelJobBtn");
const retryJobBtn = $("retryJobBtn");
const estimateBox = $("estimateBox");
const estimateHeadline = $("estimateHeadline");
const estimateDetail = $("estimateDetail");
const elapsedTime = $("elapsedTime");
const remainingTime = $("remainingTime");
const stageList = $("stageList");
const lastUpdated = $("lastUpdated");
const backendDot = $("backendDot");
const backendDotText = $("backendDotText");
const backFromStatusBtn = $("backFromStatusBtn");
const rebuildBtn = $("rebuildBtn");
const openTechnicalBtn = $("openTechnicalBtn");
const backFromTechnicalBtn = $("backFromTechnicalBtn");
const reviewPause = $("reviewPause");
const reviewPauseNote = $("reviewPauseNote");
const reviewAppName = $("reviewAppName");
const reviewRole = $("reviewRole");
const reviewAnswerStyle = $("reviewAnswerStyle");
const reviewRules = $("reviewRules");
const reviewSynonyms = $("reviewSynonyms");
const reviewAliases = $("reviewAliases");
const reviewCounts = $("reviewCounts");
const reviewDroppedBlock = $("reviewDroppedBlock");
const reviewDroppedCount = $("reviewDroppedCount");
const reviewDroppedList = $("reviewDroppedList");
const reReviewBtn = $("reReviewBtn");
const editReviewBtn = $("editReviewBtn");
const saveReviewBtn = $("saveReviewBtn");
const approveReviewBtn = $("approveReviewBtn");
const compareReviewBtn = $("compareReviewBtn");
const reviewCompare = $("reviewCompare");
const reviewRawJson = $("reviewRawJson");
const rawManifestJson = $("rawManifestJson");
const rawAliasesJson = $("rawAliasesJson");
const saveRawJsonBtn = $("saveRawJsonBtn");
const rawJsonMessage = $("rawJsonMessage");
const devJobJson = $("devJobJson");
const devOutputs = $("devOutputs");
const devManifestView = $("devManifestView");
const devAliasesView = $("devAliasesView");

// The "App Details" step: every field is plain language, and the form's own key
// maps to the manifest key the backend already understands.
const FORM_FIELDS = [
  { id: "fieldAppName", suggest: "suggestAppName", key: "display_name" },
  { id: "fieldAbout", suggest: "suggestAbout", key: "description" },
  { id: "fieldAnswerStyle", suggest: "suggestAnswerStyle", key: "role_persona_style" },
  { id: "fieldRole", suggest: "suggestRole", key: "primary_subject" },
  { id: "fieldRules", suggest: "suggestRules", key: "domain_rules" },
];
// Terms and aliases feed the alias table (user terms always come first).
const TERM_FIELDS = ["fieldCommonTerms", "fieldAbbreviations"];
// Every editable App Details field, as {id} records (used for enable/disable).
const ALL_FORM_FIELDS = FORM_FIELDS.concat(TERM_FIELDS.map((id) => ({ id: id })));
// The review-pause fields: the four creator fields (App Name / Role-Subject /
// Answer Style / Rules) plus the two alias lists. Each is its own line so the
// Role/Subject is never hidden inside the composed persona sentence.
const REVIEW_MANIFEST_FIELDS = [
  { id: "reviewAppName", key: "display_name" },
  { id: "reviewRole", key: "primary_subject" },
  { id: "reviewAnswerStyle", key: "role_persona_style" },
  { id: "reviewRules", key: "domain_rules" },
];
const REVIEW_TERM_FIELDS = ["reviewSynonyms", "reviewAliases"];
// The tab panels and their (disabled) headers, in wizard order.
const TAB_HEADERS = {
  tab1: "tabHeader1",
  tab2: "tabHeader2",
  tab3: "tabHeader3",
  tabTechnical: "tabHeaderTechnical",
};

/* ------------------------------------------------------------------- state */

let detectedApiBase = null; // set by resolveApiBase() after probing the page origin
let selectedFiles = [];     // File[] chosen by the user
let currentJobId = null;    // job currently shown in the status panel
let currentJob = null;      // the last job payload shown (null = no build yet)
let pollTimer = null;       // setTimeout handle
let liveClockTimer = null;  // 1-second live clock handle
let lastUpdatedAt = 0;      // when currentJob was last refreshed
let renderedLogText = null; // avoids re-rendering an identical log block
let currentLogText = "";    // the full log text last shown (copied by "Copy logs")
let copyFlashTimer = null;  // restores the "Copy logs" label after a moment
let reviewLoadedFor = null; // job id whose pack details are loaded into the form
let backendReady = false;   // Runtime-1 readiness gate result
let llmBlocked = false;     // true while the CPU model is required but unavailable
let blockedReason = "";     // why the Build button is disabled ("" when it is free)
let currentManifest = {};   // pack details loaded for the paused job (the baseline)
let currentAliases = {};    // alias table loaded for the paused job (the baseline)
let suggestedValues = {};   // per-field "suggested from documents" text
let developerMode = false;  // Developer Mode toggle (default OFF)
let activeTab = "tab1";     // the step currently shown
let startingBuild = false;  // guards against a duplicate build request
let rebuildInFlight = false;// guards against a duplicate rebuild request
let reviewEditing = false;  // true between Edit and Save in the review pause
let reviewSaving = false;   // true while a review save is in flight
let reviewOriginal = { manifest: null, aliases: null }; // "Compare with Original"
let reviewSummary = null;   // four Review lines + Total/Kept/Dropped + dropped items
let droppedOverrides = {};  // pair key -> true for every "Keep anyway" the creator ticked
// Live extracted text (Tab 3) and the review-screen text view. Both read
// GET /api/jobs/{id}/text - never the log.
let liveText = { jobId: null, pages: [], step1b: null, vision: null, source: "", at: 0 };
let liveTextLoading = false;
let liveFullText = {};      // "document|page" -> full text already fetched
let reviewText = { jobId: null, pages: [], loaded: false };
let reviewTextFull = {};    // page -> full text already fetched for the review view
let recentJobsCache = [];   // the last /api/jobs list (used by build history)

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

/** Default backend base URL (the page origin, else the local backend). */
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
 *   * otherwise -> the UI is served separately, so use the local backend.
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

/** True when ``value`` is a usable finite number. */
function isNumber(value) {
  return typeof value === "number" && Number.isFinite(value);
}

function setMessage(text, kind) {
  formMessage.textContent = text || "";
  formMessage.className = "message" + (kind ? " " + kind : "");
}

function setReviewMessage(text, kind) {
  reviewMessage.textContent = text || "";
  reviewMessage.className = "message" + (kind ? " " + kind : "");
}

function setRawJsonMessage(text, kind) {
  rawJsonMessage.textContent = text || "";
  rawJsonMessage.className = "message" + (kind ? " " + kind : "");
}

function showError(text) {
  errorBox.hidden = !text;
  errorBox.textContent = text || "";
}

async function safeJson(response) {
  try {
    return await response.json();
  } catch {
    return null;
  }
}

/** Turn an error response into a readable message (FastAPI uses `detail`). */
function describeError(response, payload) {
  let detail = payload && (payload.detail || payload.message);
  if (Array.isArray(detail)) detail = detail.map((item) => item.msg || JSON.stringify(item)).join("; ");
  return detail ? String(detail) : "Request failed with HTTP " + response.status + ".";
}

/** Mirror the backend's ``_normalize_text``: lower-case, strip punctuation. */
function normalizeTerm(value) {
  return String(value || "")
    .toLowerCase()
    .replace(/[^a-z0-9\s]/g, " ")
    .replace(/\s+/g, " ")
    .trim();
}

/* ------------------------------------------------------- job-state helpers */

/** True when the job is waiting for the creator (a pause, not active work). */
function isPaused(job) {
  return Boolean(job) && PAUSED_STEPS.has(job.step);
}

/** True when the job is actively working (running and NOT paused). */
function isActiveRun(job) {
  return Boolean(job) && job.status === "running" && !isPaused(job);
}

function isFailed(job) {
  return Boolean(job) && job.status === "failed";
}

function isCancelled(job) {
  return Boolean(job) && job.status === "cancelled";
}

function isSucceeded(job) {
  return Boolean(job) && job.status === "completed";
}

/** A job is "active" while it is queued, running, or starting a build here. */
function jobIsActive(job) {
  if (startingBuild || rebuildInFlight) return true;
  if (!job) return false;
  return job.status === "queued" || isActiveRun(job);
}

function hasFiles() {
  return selectedFiles.length > 0;
}

/* -------------------------------------------------------------------- tabs */

/**
 * Show one wizard step. The tab headers are disabled, so this is only ever
 * called by a button inside a step (Continue / Back / Build App / Rebuild App).
 */
function showTab(tabId) {
  // Technical Details simply does not exist while Developer Mode is OFF.
  const wanted = tabId === "tabTechnical" && !developerMode ? "tab3" : tabId;
  activeTab = wanted;
  Object.keys(TAB_HEADERS).forEach((panelId) => {
    const panel = $(panelId);
    if (panel) panel.hidden = panelId !== wanted;
    const header = $(TAB_HEADERS[panelId]);
    if (!header) return;
    const selected = panelId === wanted;
    header.setAttribute("aria-selected", selected ? "true" : "false");
    header.classList.toggle("active", selected);
  });
  if (wanted === "tabTechnical") renderTechnicalDetails(currentJob);
  if (wanted === "tab2") renderDetailsFacts();   // facts refresh on entry
}

/* ------------------------------------------------------------ Developer Mode */

/** Read the remembered Developer Mode flag (default OFF). */
function loadDeveloperMode() {
  try {
    developerMode = window.localStorage.getItem(DEV_MODE_KEY) === "true";
  } catch {
    developerMode = false;
  }
}

/** Remember the Developer Mode flag for the next visit. */
function persistDeveloperMode() {
  try {
    window.localStorage.setItem(DEV_MODE_KEY, developerMode ? "true" : "false");
  } catch {
    /* a blocked localStorage must never break the page */
  }
}

/**
 * Apply Developer Mode to the page: the Technical Details tab (and the raw JSON
 * editor in the review pause) only exist while it is ON. This never touches a
 * running job — polling, the clock and the cancel path are left untouched.
 */
function applyDeveloperMode() {
  const header = $("tabHeaderTechnical");
  if (header) {
    header.hidden = !developerMode;
    // The Technical Details header is the ONE header a creator may click, and
    // only while Developer Mode is ON. Turning the mode ON never switches the
    // step for them: they stay exactly where they were.
    header.disabled = !developerMode;
    header.setAttribute("aria-disabled", developerMode ? "false" : "true");
    header.tabIndex = developerMode ? 0 : -1;
  }
  // Steps 1-3 stay disabled forever: they are reached through their buttons.
  ["tabHeader1", "tabHeader2", "tabHeader3"].forEach((stepId) => {
    const stepHeader = $(stepId);
    if (!stepHeader) return;
    stepHeader.disabled = true;
    stepHeader.setAttribute("aria-disabled", "true");
    stepHeader.tabIndex = -1;
  });
  if (openTechnicalBtn) openTechnicalBtn.hidden = !developerMode;
  if (!developerMode && activeTab === "tabTechnical") showTab("tab3");
  const technical = $("tabTechnical");
  if (technical && !developerMode) technical.hidden = true;
  if (reviewRawJson) reviewRawJson.hidden = !developerMode;
  if (devModeToggle) devModeToggle.checked = developerMode;
  if (devModeNote) {
    devModeNote.textContent = developerMode
      ? "Developer Mode is ON. The Technical Details tab is visible."
      : "Developer Mode is OFF. The Technical Details tab is hidden.";
  }
  renderRawJsonEditors();
  renderTechnicalDetails(currentJob);
}

/**
 * Settings → Developer Mode. Turning it ON asks for confirmation first; turning
 * it OFF is immediate. Either way a running job keeps running.
 */
function onDeveloperModeToggle() {
  const wantsOn = Boolean(devModeToggle && devModeToggle.checked);
  if (wantsOn && !window.confirm(DEV_MODE_CONFIRM)) {
    devModeToggle.checked = false;   // the creator said no: stay OFF
    developerMode = false;
    persistDeveloperMode();
    applyDeveloperMode();
    return;
  }
  developerMode = wantsOn;
  persistDeveloperMode();
  applyDeveloperMode();
}

/** True when the Profile dropdown is really showing (class, hidden and style agree). */
function isProfileMenuOpen() {
  if (!profileMenu) return false;
  return (
    profileMenu.classList.contains("open") &&
    !profileMenu.hidden &&
    profileMenu.style.display !== "none"
  );
}

/**
 * Open/close the Profile dropdown. The hidden flag, the .open class, the inline
 * display and aria-expanded are always kept in step, so the menu is closed on
 * load and never inherits a stale state from the stylesheet.
 */
function setProfileMenuOpen(open) {
  if (!profileMenu) return;
  const visible = Boolean(open);
  profileMenu.hidden = !visible;
  profileMenu.classList.toggle("open", visible);
  profileMenu.setAttribute("aria-hidden", visible ? "false" : "true");
  profileMenu.style.display = visible ? "flex" : "none";
  if (profileBtn) profileBtn.setAttribute("aria-expanded", visible ? "true" : "false");
}

/* ------------------------------------------------------------ modal manager */

// Every overlay on the page. Exactly ONE may be open at a time: openModal()
// closes all the others first, so two backdrops can never stack on top of
// each other (that was the bug: both had display=grid and z-index 40).
const MODALS = {
  recentJobs: "recentJobsModal",
  settings: "settingsModal",
};

/** Every modal element on the page, in document order. */
function allModals() {
  return Object.values(MODALS).map((id) => $(id)).filter(Boolean);
}

/** True when a modal is really showing: class, hidden flag and style agree. */
function isModalOpen(modal) {
  if (!modal) return false;
  return (
    modal.classList.contains("open") &&
    !modal.hidden &&
    modal.style.display !== "none"
  );
}

/** Hide ONE modal and clear every open/hidden flag it carries. */
function closeModal(nameOrElement) {
  const modal = typeof nameOrElement === "string" ? $(nameOrElement) : nameOrElement;
  if (!modal) return;
  modal.classList.remove("open");
  modal.hidden = true;
  modal.setAttribute("aria-hidden", "true");
  modal.style.display = "none";
}

/** Hide every modal (the page starts with all of them closed). */
function closeAllModals() {
  allModals().forEach((modal) => closeModal(modal));
}

/** The id of the modal that is currently open, or "" when none is. */
function openModalName() {
  const open = allModals().find((modal) => isModalOpen(modal));
  return open ? open.id : "";
}

/**
 * Open exactly one modal. Every other modal is closed first (display: none),
 * then the requested one is shown (display: grid) — two modals can never be
 * open at the same time.
 */
function openModal(name) {
  const id = MODALS[name] || name;
  closeAllModals();               // never allow two open overlays
  setProfileMenuOpen(false);      // the Profile dropdown closes with the click
  const modal = $(id);
  if (!modal) return;
  modal.hidden = false;
  modal.removeAttribute("aria-hidden");
  modal.classList.add("open");
  modal.style.display = "grid";
}

/* --------------------------------------------------------- file selection */

function extensionOf(name) {
  const dot = name.lastIndexOf(".");
  return dot === -1 ? "" : name.slice(dot).toLowerCase();
}

/** One file's validation state: ``{ok, label}`` (plain words, no jargon). */
function fileValidation(file) {
  if (!file) return { ok: false, label: "Missing" };
  if (!ALLOWED_EXTENSIONS.includes(extensionOf(file.name))) {
    return { ok: false, label: "Not allowed" };
  }
  if (!file.size) return { ok: false, label: "Empty file" };
  return { ok: true, label: "Ready" };
}

/** The files that passed validation (only these are ever uploaded). */
function validFiles() {
  return selectedFiles.filter((file) => fileValidation(file).ok);
}

function addFiles(fileListLike) {
  const rejected = [];
  for (const file of Array.from(fileListLike)) {
    const state = fileValidation(file);
    if (!state.ok) rejected.push(file.name);
    const duplicate = selectedFiles.some((f) => f.name === file.name && f.size === file.size);
    if (!duplicate) selectedFiles.push(file);
  }
  renderFileList();
  if (rejected.length) {
    setMessage("Skipped file(s) we cannot read: " + rejected.join(", "), "error");
  }
}

function renderFileList() {
  fileList.innerHTML = "";
  selectedFiles.forEach((file, index) => {
    const state = fileValidation(file);
    const item = document.createElement("li");
    item.className = state.ok ? "file-ok" : "file-bad";

    const label = document.createElement("span");
    label.className = "file-name";
    label.textContent = file.name + " (" + Math.max(1, Math.round(file.size / 1024)) + " KB)";

    const status = document.createElement("span");
    status.className = "file-status";
    status.textContent = state.label;

    const remove = document.createElement("button");
    remove.type = "button";
    remove.className = "remove";
    remove.textContent = "✕";
    remove.title = "Remove " + file.name;
    remove.addEventListener("click", () => {
      selectedFiles.splice(index, 1);
      renderFileList();
    });

    item.append(label, status, remove);
    fileList.append(item);
  });

  const valid = validFiles().length;
  uploadValidation.textContent = selectedFiles.length
    ? valid + " of " + selectedFiles.length + " document(s) ready to upload."
    : "No documents added yet.";

  renderDetailsFacts();     // step 2 shows the facts only (never a time guess)
  updateStepFields();
  updateBuildButton();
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

/* ---------------------------------------------- step 1 / step 2 navigation */

/**
 * Step 2 is active once Step 1 has files; its fields are editable before a build
 * starts, but disabled while a job is actively running.
 */
function updateStepFields() {
  const editable = hasFiles() && !jobIsActive(currentJob);
  ALL_FORM_FIELDS.forEach((field) => {
    const input = $(field.id);
    if (input) input.disabled = !editable;
  });
  continueBtn.disabled = validFiles().length === 0;
}

/** Why the Build App button is disabled right now ("" when it is ready). */
function buildDisabledReason() {
  if (startingBuild) return "Starting your build…";
  if (!backendReady || llmBlocked) return blockedReason || "This computer is not ready yet";
  if (validFiles().length === 0) return "Add a document to build";
  if (jobIsActive(currentJob)) return "A build is running — wait for it to finish";
  if (currentJob && currentJob.step === "awaiting_review") {
    return "Approve the review in step 3 to keep building";
  }
  if (currentJob && currentJob.step === "awaiting_llm_retry") {
    return "Retry the model check in step 3 to keep building";
  }
  return "";
}

/** Keep the single Build App button (and its disabled reason) in step. */
function updateBuildButton() {
  const reason = buildDisabledReason();
  submitBtn.disabled = Boolean(reason);
  submitBtn.title = reason || "Build App";
  buildReason.textContent = reason;
  buildReason.hidden = !reason;
  continueBtn.disabled = validFiles().length === 0;
}

/** The readiness gate and the job state both feed the same Build button. */
function applyUploadGate() {
  updateBuildButton();
}

continueBtn.addEventListener("click", () => {
  if (validFiles().length === 0) {
    setMessage("Add a document first.", "error");
    return;
  }
  setMessage("");
  showTab("tab2");
});

backToUploadBtn.addEventListener("click", () => showTab("tab1"));

clearAllBtn.addEventListener("click", () => {
  selectedFiles = [];
  ALL_FORM_FIELDS.forEach((field) => {
    const input = $(field.id);
    if (input) input.value = "";
  });
  suggestedValues = {};
  renderSuggestions();
  setMessage("");
  showError("");
  renderFileList();
});

/* --------------------------------------------------------- build actions */

// The plain-language fields whose value the backend already accepts on upload.
// Everything else (the summary, synonyms, aliases) is applied at review.
// Tab 2 "How should it answer questions?" is the STYLE part only
// (role_persona_style); the backend composes role_persona from it + the role.
const SUBMIT_FIELDS = [
  ["display_name", "fieldAppName"],
  ["role_persona_style", "fieldAnswerStyle"],
  ["primary_subject", "fieldRole"],
  ["domain_rules", "fieldRules"],
];

/**
 * Start a brand-new build from the chosen files and the form, then move to
 * step 3 (Build Status). A second click can never start a second job.
 */
async function startNewJob() {
  if (startingBuild) return;
  const files = validFiles();
  if (!files.length) return;

  showError("");
  setMessage("");
  startingBuild = true;
  updateBuildButton();
  updateStepFields();
  renderStatusNav(currentJob);

  const form = new FormData();
  files.forEach((file) => form.append("files", file, file.name));
  SUBMIT_FIELDS.forEach(([name, id]) => {
    const value = $(id).value.trim();
    if (value) form.append(name, value); // blank fields fall back to backend defaults
  });
  form.append("review_before_build", "true");

  showTab("tab3");                 // the single status line lives there
  try {
    const response = await fetch(apiUrl("/api/jobs"), { method: "POST", body: form });
    const payload = await safeJson(response);
    if (!response.ok) throw new Error(describeError(response, payload));
    // From here the one status line (Working / Done / Failed / Cancelled) is the
    // only thing that reports progress - there is no second, "queued" status.
    startPolling(payload.job_id);
    loadRecentJobs();
  } catch (error) {
    showError("Could not start the build: " + String(error.message || error));
  } finally {
    startingBuild = false;
    updateBuildButton();
    updateStepFields();
    renderStatusNav(currentJob);
  }
}

submitBtn.addEventListener("click", () => { startNewJob(); });

/**
 * Ask the backend to stop a job (POST /api/jobs/{id}/cancel). The backend sets
 * the cancelled flag, so an active run stops at its next checkpoint and the job
 * parks in the terminal ``cancelled`` state. Returns true when the job is
 * stopped (a 409 means it already finished).
 */
async function requestCancel(jobId) {
  if (!jobId) return false;
  try {
    const response = await fetch(apiUrl("/api/jobs/" + jobId + "/cancel"), { method: "POST" });
    const payload = await safeJson(response);
    if (!response.ok) {
      if (response.status === 409) return true;   // already finished: nothing to stop
      throw new Error(describeError(response, payload));
    }
    if (currentJobId === jobId) {
      renderJob(payload);   // enables Back + Rebuild App straight away
      pollOnce();           // keep checking, even after a cancel
    }
    return true;
  } catch (error) {
    showError("Could not cancel the job: " + (error.message || error));
    return false;
  }
}

/** The Cancel Job button (step 3 only). */
async function cancelJob(jobId) {
  if (!jobId) return;
  if (!window.confirm("Cancel this job? Any work in progress will stop.")) return;
  const stopped = await requestCancel(jobId);
  if (stopped) {
    // The status card already says "Cancelled" and Back / Rebuild App appear -
    // no second status line is written.
    loadRecentJobs();
  }
}

cancelJobBtn.addEventListener("click", () => { cancelJob(currentJobId); });

/**
 * Rebuild App: stop a still-active job first, then start a fresh build with the
 * same files and the same form — two jobs never overlap.
 */
async function rebuildNow() {
  if (rebuildInFlight || startingBuild) return;
  if (!validFiles().length) {
    showError("Add your documents again, then rebuild.");
    return;
  }
  rebuildInFlight = true;
  updateBuildButton();
  renderStatusNav(currentJob);
  try {
    if (currentJob && CANCELLABLE_STATUSES.has(currentJob.status) && !currentJob.cancelled) {
      const stopped = await requestCancel(currentJob.job_id);
      if (!stopped) {
        showError("Could not stop the previous job, so the rebuild was not started.");
        return;
      }
    }
    await startNewJob();
  } finally {
    rebuildInFlight = false;
    updateBuildButton();
    renderStatusNav(currentJob);
  }
}

rebuildBtn.addEventListener("click", () => { rebuildNow(); });

/** Back from step 3 (only once the job is not active any more). */
backFromStatusBtn.addEventListener("click", () => {
  if (jobIsActive(currentJob)) return;
  showTab("tab2");
});

/** The Developer Mode only step is opened and closed with buttons too. */
openTechnicalBtn.addEventListener("click", () => showTab("tabTechnical"));
backFromTechnicalBtn.addEventListener("click", () => showTab("tab3"));

/**
 * The Technical Details header itself is clickable while Developer Mode is ON
 * (it is enabled by applyDeveloperMode and disabled again when the mode is OFF).
 * Steps 1-3 stay disabled, so their headers never open a step.
 */
const technicalTabHeader = $("tabHeaderTechnical");
if (technicalTabHeader) {
  technicalTabHeader.addEventListener("click", () => {
    if (!developerMode) return;      // defensive: the header is disabled anyway
    showTab("tabTechnical");
  });
}

/** Retry only the checks the CPU model could not finish, then resume. */
async function retryLlm() {
  if (!currentJobId) return;
  retryJobBtn.disabled = true;
  try {
    const response = await fetch(apiUrl("/api/jobs/" + currentJobId + "/retry-llm"), {
      method: "POST",
    });
    const payload = await safeJson(response);
    if (!response.ok) throw new Error(describeError(response, payload));
    // The status card reports the pause ending on its own - no second line.
    startPolling(currentJobId);
    loadRecentJobs();
  } catch (error) {
    showError("Could not retry: " + (error.message || error));
  } finally {
    retryJobBtn.disabled = false;
  }
}

retryJobBtn.addEventListener("click", () => { retryLlm(); });

/* ----------------------------------------------------------------- polling */

function startPolling(jobId) {
  currentJobId = jobId;
  renderedLogText = null;
  // A different job starts a fresh review: reload its pack and its page counts.
  if (reviewLoadedFor !== jobId) {
    reviewLoadedFor = null;
    documentsCache = { jobId: null, pages: {} };
  }
  pollOnce();
}

/** Queue the next automatic check. Auto-checking never stops. */
function schedulePoll(delayMs) {
  if (pollTimer) clearTimeout(pollTimer);
  pollTimer = setTimeout(pollOnce, delayMs);
}

async function pollOnce() {
  if (!currentJobId) return;

  let delay = POLL_INTERVAL_MS;
  try {
    const response = await fetch(apiUrl("/api/jobs/" + currentJobId));
    if (response.status === 404) {
      showError("Job not found on the backend (was the server restarted?).");
      delay = IDLE_POLL_INTERVAL_MS;
    } else {
      if (!response.ok) throw new Error("HTTP " + response.status);
      const job = await response.json();
      renderJob(job);

      if (TERMINAL_STATUSES.has(job.status) || PAUSED_STEPS.has(job.step)) {
        // Finished, or waiting for a person: keep checking, just gently, so the
        // page stays in step without hammering the backend.
        delay = IDLE_POLL_INTERVAL_MS;
        loadRecentJobs();
      }
    }
  } catch (error) {
    showError("Lost contact with the backend: " + (error.message || error));
    delay = POLL_INTERVAL_MS * 2; // back off, then keep trying
  }
  schedulePoll(delay); // auto-checking is always on
}

/* ---------------------------------------------------------- the live clock */

/** The 1-second clock: ticks the timers and the "Last updated" line locally. */
function tickLiveClock() {
  renderTiming(currentJob);
  updateLastUpdated();
}

function startLiveClock() {
  if (liveClockTimer) return;
  liveClockTimer = setInterval(tickLiveClock, LIVE_CLOCK_INTERVAL_MS);
}

/** "Last updated <clock time> (<n>s ago)" for the last job refresh. */
function updateLastUpdated() {
  if (!lastUpdatedAt) {
    lastUpdated.textContent = "Last updated —";
    return;
  }
  const secs = Math.max(0, Math.round((Date.now() - lastUpdatedAt) / 1000));
  const clock = new Date(lastUpdatedAt).toLocaleTimeString();
  lastUpdated.textContent =
    "Last updated " + clock + (secs <= 1 ? " (just now)" : " (" + secs + "s ago)");
}

/* --------------------------------------------------------------- rendering */

/** The status a creator should see: plain words, and a paused step is never "running". */
function displayStatus(job) {
  if (!job) return "Waiting";
  return PAUSED_STEP_LABELS[job.step] || PLAIN_STATUS[job.status] || "Working";
}

/** The badge class for a job (paused steps reuse the "running" badge look). */
function statusBadgeClass(job) {
  if (!job) return "badge-idle";
  if (PAUSED_STEP_LABELS[job.step]) return "badge-running";
  // A cancelled job has no dedicated stylesheet rule, so reuse the failed look.
  if (job.status === "cancelled") return "badge-failed";
  return "badge-" + job.status;
}

/** The plain-language headline for each Job status state. */
function laymanHeadline(job) {
  if (!job) return "No build yet - add documents and build";
  if (job.status === "failed") {
    return "Stopped — " + (job.error || "something went wrong");
  }
  if (job.status === "cancelled") return "Cancelled";
  if (job.step === "awaiting_review") return "Paused - waiting for you to check your app";
  if (job.step === "awaiting_llm_retry") return "Paused - waiting for the model";
  if (job.status === "completed") return "Your app is ready";
  return LAYMAN_STEPS[job.step] || "Working";
}

/** Format a duration in seconds as "45s" / "2 min 5s" / "1h 10 min". */
function formatDuration(seconds) {
  const total = Math.max(0, Math.round(Number(seconds) || 0));
  if (total < 60) return total + "s";
  const minutes = Math.floor(total / 60);
  const secs = total % 60;
  if (minutes < 60) return secs ? minutes + " min " + secs + "s" : minutes + " min";
  const hours = Math.floor(minutes / 60);
  return hours + "h " + (minutes % 60) + " min";
}

/**
 * The rich progress line, e.g.
 * "File 2 of 3: handbook.pdf - Page 45 of 104 - reading scanned pages".
 * Only the fields the backend reported are shown, and the technical
 * ``step_detail`` value is translated into plain words.
 */
function progressDetailText(job) {
  if (!job) return "";
  const parts = [];
  if (job.file_name || job.file_index || job.total_files) {
    let fileBit = "File";
    if (job.file_index && job.total_files) fileBit += " " + job.file_index + " of " + job.total_files;
    else if (job.total_files) fileBit += " (" + job.total_files + " total)";
    if (job.file_name) fileBit += ": " + job.file_name;
    parts.push(fileBit);
  }
  if (job.page_done && job.page_total) parts.push("Page " + job.page_done + " of " + job.page_total);
  const detail = PLAIN_STEP_DETAIL[job.step_detail];
  if (detail) parts.push(detail);
  return parts.join(" - ");
}

/* ------------------------------------------------- clock & measured estimate */

/**
 * The elapsed clock is anchored ONCE per job and then only read. The backend's
 * own start time wins (`started_at`, else `created_at`); a job without one is
 * anchored from the elapsed time the backend measured. Polling and re-rendering
 * never move the anchor, so the clock only ever moves forward - and only a brand
 * new job id resets it.
 */
let clockJobId = null;     // the job the anchor belongs to
let clockStartedMs = 0;    // Date.now() value of that job's start

/** The backend's start time for a job, in ms, or null when it cannot be read. */
function jobStartMs(job) {
  if (!job) return null;
  for (const value of [job.started_at, job.created_at]) {
    if (!value) continue;
    const ms = new Date(value).getTime();
    if (Number.isFinite(ms)) return ms;
  }
  return null;
}

/** Anchor the clock for `job`; the same job keeps the anchor it already has. */
function anchorJobClock(job) {
  if (!job || !job.job_id) {
    clockJobId = null;
    clockStartedMs = 0;
    return;
  }
  if (job.job_id === clockJobId) return;      // same job: never re-anchor
  clockJobId = job.job_id;
  const backendStart = jobStartMs(job);
  if (backendStart !== null) {
    clockStartedMs = backendStart;
    return;
  }
  // No backend timestamp: anchor from the elapsed time it measured (or now).
  const measured = Number(job.elapsed_seconds);
  const measuredMs = Number.isFinite(measured) && measured > 0 ? measured * 1000 : 0;
  clockStartedMs = Date.now() - measuredMs;
}

/** Whole seconds since the anchored start: never negative, never reset. */
function elapsedSeconds(job) {
  if (!job) return 0;
  if (job.job_id !== clockJobId) anchorJobClock(job);
  if (!clockStartedMs) return 0;
  return Math.max(0, Math.floor((Date.now() - clockStartedMs) / 1000));
}

/**
 * The measured pace, from pages that actually finished: the backend's own rate
 * (`pages_per_second`) or its measured elapsed time over completed pages. Before
 * MIN_MEASURED_PAGES pages have finished there is nothing to measure, so this
 * returns null and the UI says "Starting..." instead of inventing a number.
 */
function measuredSecondsPerPage(job) {
  if (!job) return null;
  const done = Number(job.page_done) || 0;
  if (done < MIN_MEASURED_PAGES) return null;
  const rate = Number(job.pages_per_second);
  if (Number.isFinite(rate) && rate > 0) return 1 / rate;
  const measured = Number(job.elapsed_seconds);
  if (Number.isFinite(measured) && measured > 0) return measured / done;
  return null;
}

/**
 * True while Step 1B (the spelling pass) is what is running. Page pace says
 * nothing about that pass, so no page-based "time left" is shown while it runs.
 */
function isStep1bActive(job) {
  if (!job) return false;
  if (/step\s*1b/i.test(String(job.stage_note || ""))) return true;
  const block = liveText.jobId === job.job_id ? liveText.step1b : null;
  return Boolean(block && block.active);
}

/**
 * The current stage/batch, in one short line: the backend's own ``stage_note``
 * when it has one ("Step 1B spelling · batch 2/4 · window 7/20"), else the live
 * Step 1B counters, else the page the build is on.
 */
function stageProgressText(job) {
  if (!job) return "";
  const note = String(job.stage_note || "").trim();
  if (note) return note;
  const block = liveText.jobId === job.job_id ? liveText.step1b : null;
  if (block && block.active) {
    const parts = ["Step 1B spelling"];
    if (block.batch || block.batch_total) parts.push("batch " + (block.batch || 0) + "/" + (block.batch_total || "?"));
    if (block.window || block.window_total) parts.push("window " + (block.window || 0) + "/" + (block.window_total || "?"));
    return parts.join(" · ");
  }
  if (job.page_done && job.page_total) return "page " + job.page_done + " of " + job.page_total;
  return "";
}

/**
 * The engine sentence. The vision reader is named ONLY when the backend reports
 * it active; otherwise the copy is Tesseract / local CPU spelling.
 */
function visionCopy(job) {
  const status = (job && job.vision)
    || (job && liveText.jobId === job.job_id ? liveText.vision : null)
    || {};
  if (status && status.active) return "Vision reader (VLM/AI OCR)";
  return "Tesseract on this computer's CPU";
}

/**
 * The real remaining time: measured seconds per page x pages left, clamped at 0
 * so it can never go negative. Null until the pace can actually be measured, and
 * null while Step 1B runs (that pass has no page pace to measure).
 */
function measuredRemaining(job) {
  if (!job) return null;
  if (isStep1bActive(job)) return null;
  const done = Number(job.page_done) || 0;
  const total = Number(job.page_total) || 0;
  if (!total || done >= total) return null;    // nothing left to measure
  const perPage = measuredSecondsPerPage(job);
  if (perPage === null) return null;
  const left = Math.max(0, total - done);
  return {
    perPage: perPage,
    done: done,
    total: total,
    left: left,
    seconds: Math.max(0, perPage * left),
  };
}

/**
 * The Tab 3 estimate box. It says "Calculating…" (with the current stage/batch
 * and the live elapsed clock) until real page timings exist, then the measured
 * remaining time. It never claims the build is nearly finished.
 */
function renderEstimate(job) {
  if (!estimateBox) return;
  if (!job) {
    estimateBox.hidden = true;
    return;
  }
  estimateBox.hidden = false;
  if (TERMINAL_STATUSES.has(job.status)) {
    estimateHeadline.textContent = "Finished — no time left to estimate.";
    estimateDetail.textContent = "";
    return;
  }
  if (isPaused(job)) {
    estimateHeadline.textContent = "Paused — the clock is stopped.";
    estimateDetail.textContent = "";
    return;
  }
  const measured = measuredRemaining(job);
  if (measured === null) {
    const bits = [];
    const stage = stageProgressText(job);
    if (stage) bits.push(stage);
    const done = Number(job.page_done) || 0;
    const total = Number(job.page_total) || 0;
    if (total && done < MIN_MEASURED_PAGES) bits.push(done + " of " + total + " page(s) done");
    bits.push("elapsed " + formatDuration(elapsedSeconds(job)));
    estimateHeadline.textContent = "Calculating…";
    estimateDetail.textContent = bits.join(" · ");
    return;
  }
  estimateHeadline.textContent = "Remaining ≈ " + formatDuration(measured.seconds);
  estimateDetail.textContent =
    "Measured " + measured.perPage.toFixed(2) + " s per page from " +
    measured.done + " finished page(s); " + measured.left + " left.";
}

/** Elapsed (anchored) and remaining (measured) time, ticked once per second. */
function renderTiming(job) {
  if (!job) {
    elapsedTime.textContent = "—";
    remainingTime.textContent = "—";
    return;
  }
  elapsedTime.textContent = formatDuration(elapsedSeconds(job));
  if (isPaused(job)) {
    remainingTime.textContent = "Paused";
    return;
  }
  if (TERMINAL_STATUSES.has(job.status)) {
    remainingTime.textContent = "Finished";
    return;
  }
  const measured = measuredRemaining(job);
  if (measured === null) {
    // Never a vague "nearly finished": the honest answer is that the estimate is
    // still being measured, with the stage/batch and the elapsed time next to it.
    remainingTime.textContent = "Calculating…";
    const bits = [];
    const stage = stageProgressText(job);
    if (stage) bits.push(stage);
    bits.push("elapsed " + formatDuration(elapsedSeconds(job)));
    remainingTime.title = bits.join(" · ");
    return;
  }
  remainingTime.textContent = "About " + formatDuration(measured.seconds) + " left";
  remainingTime.title = "";
}

/* ------------------------------------------- live extracted text (step 3) */

/** One page key ("document|page"), used to cache the full text. */
function pageKey(page) {
  return String((page && page.document) || "") + "|" + String((page && page.page) || 0);
}

/** A row title: "Page 4 · deed.pdf". */
function pageTitle(page) {
  const document = String((page && page.document) || "").trim();
  return "Page " + ((page && page.page) || "?") + (document ? " · " + document : "");
}

/** The engine / confidence / garbled / size sentence for one row. */
function pageQuality(page) {
  const bits = [String((page && page.engine) || "reading…")];
  const confidence = Number(page && page.confidence);
  if (Number.isFinite(confidence) && confidence > 0) bits.push("conf " + confidence.toFixed(0) + "%");
  const garbled = Number(page && page.garbled);
  if (Number.isFinite(garbled) && garbled > 0) bits.push("garbled " + garbled.toFixed(0) + "%");
  const chars = Number(page && page.chars) || 0;
  if (chars) bits.push(chars.toLocaleString() + " chars");
  return bits.join(" · ");
}

/** Append `text` to `node`, wrapping every occurrence of `term` in a <mark>. */
function appendHighlighted(node, text, term) {
  const body = String(text || "");
  const needle = String(term || "").trim();
  if (!needle) {
    node.append(document.createTextNode(body));
    return;
  }
  const lowered = body.toLowerCase();
  const wanted = needle.toLowerCase();
  let index = 0;
  let found = lowered.indexOf(wanted);
  while (found !== -1) {
    if (found > index) node.append(document.createTextNode(body.slice(index, found)));
    const mark = document.createElement("mark");
    mark.textContent = body.slice(found, found + needle.length);
    node.append(mark);
    index = found + needle.length;
    found = lowered.indexOf(wanted, index);
  }
  if (index < body.length) node.append(document.createTextNode(body.slice(index)));
}

/** True when a page row (or its already-loaded full text) contains `term`. */
function pageMatches(page, term) {
  const wanted = String(term || "").trim().toLowerCase();
  if (!wanted) return true;
  const haystack = [
    page.text_preview,
    page.final_preview,
    liveFullText[pageKey(page)],
  ].join("\n").toLowerCase();
  return haystack.includes(wanted);
}

/** Show/hide the live panel and redraw the page rows. */
function renderLiveText() {
  if (!liveTextPanel) return;
  const job = currentJob;
  const relevant = job && (
    job.step === "ingesting_documents"
    || job.step === "awaiting_review"
    || TERMINAL_STATUSES.has(job.status)
  );
  const pages = Array.isArray(liveText.pages) ? liveText.pages : [];
  liveTextPanel.hidden = !relevant || !pages.length;
  renderStep1b();
  if (liveTextPanel.hidden) return;

  const term = liveTextSearch ? liveTextSearch.value : "";
  const matches = pages.filter((page) => pageMatches(page, term));
  if (liveTextSummary) {
    liveTextSummary.textContent =
      pages.length + " page(s)" + (liveText.source ? " · " + liveText.source : "");
  }
  if (liveTextPages) {
    liveTextPages.textContent = "";
    matches.forEach((page) => liveTextPages.append(pageRowNode(page, term)));
  }
  if (liveTextMessage) {
    liveTextMessage.textContent = String(term || "").trim()
      ? matches.length + " page(s) match \u201c" + String(term).trim() + "\u201d"
      : "";
  }
}

/** One collapsible page row: metadata + preview, full text when expanded. */
function pageRowNode(page, term) {
  const row = document.createElement("details");
  row.className = "page-row";
  const summary = document.createElement("summary");
  summary.append(document.createTextNode(pageTitle(page)));
  const meta = document.createElement("span");
  meta.className = "page-meta";
  meta.textContent = " — " + pageQuality(page);
  summary.append(meta);
  row.append(summary);

  const preview = document.createElement("p");
  preview.className = "page-preview";
  const text = page.text_preview || page.final_preview || "(no text read yet)";
  appendHighlighted(preview, text, term);
  row.append(preview);

  row.addEventListener("toggle", () => {
    if (row.open) loadFullPage(page, row);
  });
  return row;
}

/** Fetch and show the FULL (untruncated) text of one page inside its row. */
async function loadFullPage(page, row) {
  if (!row || !currentJobId) return;
  const key = pageKey(page);
  let detail = liveFullText[key];
  if (!detail) {
    try {
      const query = "?page=" + encodeURIComponent(page.page || 0)
        + (page.document ? "&document=" + encodeURIComponent(page.document) : "");
      const response = await fetch(apiUrl("/api/jobs/" + currentJobId + "/text" + query));
      const payload = await safeJson(response);
      if (!response.ok) throw new Error(describeError(response, payload));
      detail = payload;
      liveFullText[key] = detail;
    } catch (error) {
      const failure = document.createElement("p");
      failure.className = "field-help";
      failure.textContent = "Could not load this page's text: " + (error.message || error);
      row.append(failure);
      return;
    }
  }
  let block = row.querySelector("pre.page-text");
  if (!block) {
    block = document.createElement("pre");
    block.className = "page-text";
    row.append(block);
  }
  const raw = String(detail.text || "");
  const final = String(detail.final_text || "");
  block.textContent = final
    ? "Final text (after Step 1B):\n" + final +
      (raw && raw !== final ? "\n\n---\nAs extracted:\n" + raw : "")
    : raw || "(no text)";
}

/** The Step 1B view: original vs corrected, with the changes highlighted. */
function renderStep1b() {
  if (!step1bBlock) return;
  const block = liveText.step1b || {};
  const windows = Array.isArray(block.windows) ? block.windows : [];
  const active = Boolean(block.active);
  step1bBlock.hidden = !active && !windows.length;
  if (step1bBlock.hidden) return;

  const done = Number(block.done) || 0;
  const total = Number(block.total) || Number(block.window_total) || 0;
  if (step1bCounts) {
    step1bCounts.textContent =
      (Number(block.corrections) || 0) + " correction(s) · " +
      done + "/" + (total || "?") + " windows";
  }
  if (step1bProgress) {
    const bits = [active ? "running" : "finished"];
    if (block.batch || block.batch_total) {
      bits.push("batch " + (block.batch || 0) + "/" + (block.batch_total || "?"));
    }
    if (block.elapsed) bits.push(Math.round(Number(block.elapsed) || 0) + "s");
    step1bProgress.textContent = bits.join(" · ");
  }
  if (!step1bRows) return;
  step1bRows.textContent = "";
  windows.slice(-50).forEach((entry) => step1bRows.append(step1bRowNode(entry)));
}

/** One Step 1B window: two columns plus the explicit old -> new changes. */
function step1bRowNode(entry) {
  const row = document.createElement("div");
  const pair = document.createElement("div");
  pair.className = "step1b-pair";
  const changes = Array.isArray(entry.changes) ? entry.changes : [];

  const original = document.createElement("div");
  original.className = "step1b-col";
  const originalHead = document.createElement("h4");
  originalHead.textContent = "Original" + (entry.page ? " · page " + entry.page : "");
  original.append(originalHead, document.createTextNode(String(entry.original || "")));

  const corrected = document.createElement("div");
  corrected.className = "step1b-col";
  const correctedHead = document.createElement("h4");
  correctedHead.textContent = "Corrected";
  corrected.append(correctedHead);
  // Highlight every changed word in the corrected column.
  const wanted = new Set(
    changes.map((change) => String(change.new || "").toLowerCase()).filter(Boolean)
  );
  String(entry.corrected || "").split(/(\s+)/).forEach((piece) => {
    if (piece.trim() && wanted.has(piece.trim().toLowerCase())) {
      const mark = document.createElement("mark");
      mark.textContent = piece;
      corrected.append(mark);
    } else {
      corrected.append(document.createTextNode(piece));
    }
  });

  pair.append(original, corrected);
  row.append(pair);
  if (changes.length) {
    const line = document.createElement("p");
    line.className = "step1b-changes";
    line.textContent = changes
      .map((change) => (change.old || "∅") + " → " + (change.new || "∅"))
      .join(" · ");
    row.append(line);
  }
  return row;
}

/** Load the live text + Step 1B state for a job (GET /api/jobs/{id}/text). */
async function loadLiveText(jobId) {
  if (!jobId || liveTextLoading) return;
  liveTextLoading = true;
  try {
    const response = await fetch(apiUrl("/api/jobs/" + jobId + "/text"));
    const payload = await safeJson(response);
    if (!response.ok) throw new Error(describeError(response, payload));
    if (liveText.jobId !== jobId) {
      liveFullText = {};
      liveText.jobId = jobId;
    }
    liveText.pages = Array.isArray(payload.pages) ? payload.pages : [];
    liveText.step1b = payload.step1b && typeof payload.step1b === "object" ? payload.step1b : null;
    liveText.vision = payload.vision || null;
    liveText.source = payload.source || "";
    liveText.at = Date.now();
    renderLiveText();
  } catch (error) {
    if (liveTextMessage) {
      liveTextMessage.textContent = "Could not load extracted text yet: " + (error.message || error);
    }
  } finally {
    liveTextLoading = false;
  }
}

/** Load the live text when it can have changed (cheap, and never blocks). */
function maybeLoadLiveText(job) {
  if (!job || !job.job_id) return;
  const relevant = job.step === "ingesting_documents"
    || job.step === "awaiting_review"
    || TERMINAL_STATUSES.has(job.status);
  if (!relevant) return;
  if (liveText.jobId !== job.job_id || Date.now() - liveText.at > 2500) {
    loadLiveText(job.job_id);
  } else {
    renderLiveText();
  }
}

/* --------------------------------------------------- Tab 2: the plain facts */

/** A human file size ("12 B" / "1.4 MB"). */
function formatFileSize(bytes) {
  const total = Math.max(0, Number(bytes) || 0);
  if (total < 1024) return total + " B";
  if (total < 1024 * 1024) return (total / 1024).toFixed(1) + " KB";
  return (total / (1024 * 1024)).toFixed(1) + " MB";
}

/** True when the job was built from exactly the files chosen now. */
function sameFilesAsJob(job) {
  const names = Array.isArray(job && job.source_files) ? job.source_files : [];
  if (!names.length || !selectedFiles.length) return false;
  const wanted = selectedFiles.map((file) => file.name).sort().join("|");
  return names.slice().sort().join("|") === wanted;
}

/** The page count that is actually known (document metadata), or null. */
function knownPageCount() {
  const fromJob = Number(currentJob && currentJob.page_total);
  if (sameFilesAsJob(currentJob) && Number.isFinite(fromJob) && fromJob > 0) {
    return fromJob;
  }
  let total = 0;
  let known = false;
  selectedFiles.forEach((file) => {
    const value = Number(documentsCache.pages[file.name]);
    if (Number.isFinite(value) && value > 0) {
      total += value;
      known = true;
    }
  });
  return known ? total : null;
}

/**
 * Tab 2 shows FACTS only - how many documents, how big they are, and the page
 * count when the document metadata actually reports one. Timings are never
 * guessed in this step; the measured remaining time lives in step 3.
 */
function renderDetailsFacts() {
  if (!factFileCount) return;
  const files = validFiles();
  const bytes = files.reduce((sum, file) => sum + (Number(file.size) || 0), 0);
  factFileCount.textContent =
    files.length + (files.length === 1 ? " document" : " documents");
  factFileSize.textContent = formatFileSize(bytes);
  const pages = knownPageCount();
  factPageCount.textContent = pages === null
    ? "Pages: not known yet"
    : "Pages: " + pages;
}

/** A short, plain progress measure (no raw percentage in the status area). */
function progressMeasure(job) {
  if (!job) return "Not started";
  if (job.page_done && job.page_total) return "Page " + job.page_done + " of " + job.page_total;
  if (job.file_index && job.total_files) return "File " + job.file_index + " of " + job.total_files;
  if (job.status === "completed") return "Finished";
  if (TERMINAL_STATUSES.has(job.status)) return "Stopped";
  return "Working";
}

/**
 * Plain-language notes about what is running on this computer, and why it can
 * take time. The raw log lines are only *read* here (never shown): the status
 * area gets a translation, and the raw logs stay behind "View logs".
 */
function stageMessages(job) {
  if (!job) {
    return ["Nothing is running yet. Once you start, this list explains each step."];
  }
  const messages = [];
  const stage = PLAIN_STAGES[job.step];
  if (stage) messages.push(stage);

  const detail = PLAIN_STEP_DETAIL[job.step_detail];
  // The engine copy comes from the backend's own status - never from the log and
  // never hard-coded: with the vision reader off it is Tesseract / local CPU.
  const visionActive = Boolean(job.vision && job.vision.active);
  const step1b = isStep1bActive(job);
  const engine = visionCopy(job);

  if (job.step === "ingesting_documents") {
    if (detail === PLAIN_STEP_DETAIL.OCR) {
      messages.push(
        "Some pages are scans, so " + engine + " is reading them. " +
        "Scanned pages take longer than pages that already contain text."
      );
    } else if (detail === PLAIN_STEP_DETAIL.Extracting) {
      messages.push(
        "Your documents already contain text, so we are reading it directly — " +
        "this part is quick."
      );
    }
  }
  if (visionActive) {
    messages.push(
      "A hard-to-read scan is being read by the vision reader. It is a vision " +
      "model running on this computer's CPU, so each page can take extra time."
    );
  }
  if (step1b) {
    const stage = stageProgressText(job);
    messages.push(
      "Step 1B is checking the spelling of the extracted text with the local " +
      "model on this computer's CPU" + (stage ? " (" + stage + ")" : "") +
      ". It reports progress every 30 seconds."
    );
  }
  if (detail === PLAIN_STEP_DETAIL.Spelling) {
    messages.push(
      "The local model is checking spelling and drafting your app details on " +
      "this computer's CPU. It runs on CPU, so it can be slow."
    );
  }
  if (detail === PLAIN_STEP_DETAIL.Chunking) {
    messages.push("We are splitting your documents into small passages for search.");
  }
  if (detail === PLAIN_STEP_DETAIL.Embedding) {
    messages.push("We are building the search index your app uses, on this computer's CPU.");
  }
  if (job.step === "building_android") {
    messages.push(
      "Packaging your app. This is usually the slowest step, and it runs entirely " +
      "on this computer."
    );
  }
  messages.push(
    "Everything runs on this computer — nothing is sent to the internet, which is " +
    "why large jobs take time."
  );
  return messages;
}

/** Redraw the plain-language "what is happening on this computer" list. */
function renderStageNotice(job) {
  stageList.textContent = "";
  stageMessages(job).forEach((message) => {
    const item = document.createElement("li");
    item.textContent = message;
    stageList.append(item);
  });
}

/** The message for the pink error bar: only a real failure. */
function realError(job) {
  if (!job || job.status !== "failed") return "";
  return job.error || "";
}

/** Plain-language "what is happening right now" for the Job status card. */
function activityText(job) {
  if (!job) return "";
  const base = ACTIVITY_TEXT[job.step] || "Working…";
  if (job.step === "ingesting_documents" && job.file_name) {
    return base + " (" + job.file_name + ")";
  }
  return base;
}

/** A calm, reassuring line: nothing here needs the creator to do anything. */
function reassuranceText(job) {
  if (!job) return "";
  if (job.status === "failed") {
    return "Nothing was lost — press Rebuild App to try again, or go Back to change your inputs.";
  }
  if (job.status === "cancelled") {
    return "Stopped. You can go Back to change your inputs, or rebuild with the same files.";
  }
  if (job.step === "awaiting_review") {
    return "Take your time — nothing is made until you approve it.";
  }
  if (job.step === "awaiting_llm_retry") {
    return "Your edits are safe. Try the check again, or edit by hand.";
  }
  if (TERMINAL_STATUSES.has(job.status)) {
    return "All done. You can close this page now.";
  }
  return "You can leave this page open — we will keep working.";
}

/* ---------------------------------------------- your documents: page counts */

// documents.json (filename -> page count) is fetched once per job; a missing or
// unreadable file simply leaves the page counts out.
let documentsCache = { jobId: null, pages: {} };

async function loadDocumentPages(job) {
  const url = job && job.output && job.output.documents_url;
  if (!url || documentsCache.jobId === job.job_id) return;
  documentsCache = { jobId: job.job_id, pages: {} };
  try {
    const response = await fetch(apiUrl(url), { cache: "no-store" });
    if (!response.ok) return;
    const payload = await response.json();
    const records = Array.isArray(payload)
      ? payload
      : Array.isArray(payload && payload.documents)
        ? payload.documents
        : [];
    records.forEach((record) => {
      if (!record || typeof record !== "object") return;
      const name = record.filename || record.name;
      const pages = record.pages != null ? record.pages : record.page_count;
      if (name) documentsCache.pages[name] = pages;
    });
  } catch {
    /* page counts are a nicety: never let them break the page */
  }
  renderDetailsFacts();            // a real page count just became available
}

/** The APK/AAB file name for a job payload, or "" when there is none. */
function apkFileName(job) {
  const files = (job && job.output && job.output.output_files) || [];
  return files.find((name) => name.endsWith(".apk") || name.endsWith(".aab")) || "";
}

/** The download URL for one output file of a job. */
function outputUrl(jobId, name) {
  return apiUrl("/api/jobs/" + jobId + "/output/" + encodeURIComponent(name));
}

/** A friendly "Download your app" button, without ever showing a raw filename. */
function renderDownloadApp(job) {
  const app = apkFileName(job);
  if (!app) {
    downloadAppBtn.hidden = true;
    delete downloadAppBtn.dataset.url;
    return;
  }
  downloadAppBtn.hidden = false;
  downloadAppBtn.dataset.url = outputUrl(job.job_id, app);
}

downloadAppBtn.addEventListener("click", () => {
  const url = downloadAppBtn.dataset.url;
  if (url) window.open(url, "_blank", "noopener");
});

/* --------------------------------------------------------- full log detail */

/**
 * Build the complete, untruncated log text for a job.
 *
 * It opens with the step/stage/engine details that are present, then appends
 * every raw log line exactly as the backend wrote it - multi-line entries, error
 * messages and stack traces included - with nothing condensed or clipped.
 */
function buildLogText(job) {
  if (!job) return "No log lines yet…";
  const lines = Array.isArray(job.logs) ? job.logs : [];

  const details = [];
  details.push("Job: " + (job.job_id || "—"));
  details.push("Status: " + (job.status || "—") + "    Step: " + (job.step || "—"));
  if (job.step_detail) details.push("Stage detail: " + job.step_detail);
  if (job.file_name || job.file_index || job.total_files) {
    let fileBit = "File";
    if (job.file_index && job.total_files) fileBit += " " + job.file_index + " of " + job.total_files;
    else if (job.total_files) fileBit += " (" + job.total_files + " total)";
    if (job.file_name) fileBit += ": " + job.file_name;
    details.push(fileBit);
  }
  if (job.page_done || job.page_total) {
    details.push("Pages: " + (job.page_done || 0) + " of " + (job.page_total || "?"));
  }
  const timing = [];
  if (isNumber(job.elapsed_seconds)) timing.push("elapsed " + job.elapsed_seconds + "s");
  if (isNumber(job.eta_seconds)) timing.push("eta " + job.eta_seconds + "s");
  if (isNumber(job.pages_per_second)) timing.push("rate " + job.pages_per_second + " pps");
  if (timing.length) details.push("Timing: " + timing.join(", "));
  // The full error text (may carry a traceback) is never shortened.
  if (job.error) details.push("Error: " + job.error);

  const body = lines.length ? lines.join("\n") : "(no log lines yet)";
  return (
    "===== Job details =====\n" +
    details.join("\n") +
    "\n\n===== Log (" + lines.length + " line(s)) =====\n" +
    body
  );
}

/** Redraw the full log text (shown only while the logs drawer is open). */
function renderLogs(job) {
  const text = buildLogText(job);
  currentLogText = text; // "Copy logs" always copies exactly what is shown
  if (text === renderedLogText) return; // nothing new to show
  renderedLogText = text;
  logsBox.textContent = text;           // textContent preserves every line break
  if (!logsDrawer.hidden) logsBox.scrollTop = logsBox.scrollHeight;
}

/** Show/hide the full log drawer behind the "View logs" button. */
function setLogsVisible(visible) {
  logsDrawer.hidden = !visible;
  viewLogsBtn.setAttribute("aria-expanded", visible ? "true" : "false");
  if (visible) {
    logsBox.scrollTop = logsBox.scrollHeight; // newest lines are at the bottom
  }
}

/* ---------------------------------------------------------- copy the logs */

/**
 * Copy ``text`` with the async Clipboard API, falling back to the legacy
 * ``textarea`` + ``document.execCommand("copy")`` path when that is missing or
 * blocked (for example on the ``file://`` protocol).
 */
async function copyToClipboard(text) {
  const value = text || "";
  try {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      await navigator.clipboard.writeText(value);
      return true;
    }
  } catch {
    /* the Clipboard API can be denied: fall through to the legacy path */
  }
  return legacyCopy(value);
}

/** Fallback copy: a hidden ``textarea`` selected and copied with execCommand. */
function legacyCopy(value) {
  try {
    const area = document.createElement("textarea");
    area.value = value;
    area.setAttribute("readonly", "");
    area.style.position = "fixed";
    area.style.top = "-1000px";
    area.style.left = "-1000px";
    area.style.opacity = "0";
    document.body.append(area);
    area.focus();
    area.select();
    const ok = document.execCommand("copy");
    area.remove();
    return Boolean(ok);
  } catch {
    return false;
  }
}

/** Copy the complete log text, then flash a short confirmation on the button. */
async function copyLogs() {
  const text = currentLogText || (logsBox ? logsBox.textContent : "");
  const ok = await copyToClipboard(text);
  const original = copyLogsBtn.dataset.label || "Copy logs";
  copyLogsBtn.dataset.label = original;
  copyLogsBtn.textContent = ok ? "Copied" : "Copy failed";
  if (copyFlashTimer) clearTimeout(copyFlashTimer);
  copyFlashTimer = setTimeout(() => {
    copyLogsBtn.textContent = original;
  }, 1500);
}

viewLogsBtn.addEventListener("click", () => setLogsVisible(logsDrawer.hidden));
closeLogsBtn.addEventListener("click", () => setLogsVisible(false));
if (copyLogsBtn) copyLogsBtn.addEventListener("click", copyLogs);

/* ------------------------------------------------------------- job render */

/** Show/hide the Job status actions for the current state. */
function renderJobControls(job) {
  const pausedRetry = Boolean(job) && job.step === "awaiting_llm_retry";
  const hasJob = Boolean(job);

  // View logs is available whenever a job exists (running / paused / done) and
  // never needs Developer Mode.
  viewLogsBtn.hidden = !hasJob;
  if (!hasJob) setLogsVisible(false);

  // The model retry only applies to the retry pause.
  retryJobBtn.hidden = !pausedRetry;

  // Cancel Job lives in step 3 only, and only while the job can still stop.
  const cancellable = hasJob && CANCELLABLE_STATUSES.has(job.status);
  cancelJobBtn.hidden = !cancellable;
  cancelJobBtn.disabled = !cancellable;
}

/**
 * The post-cancel / post-fail navigation: Back stays deactivated while a job is
 * active, and Rebuild App appears the moment the job is cancelled or failed.
 */
function renderStatusNav(job) {
  const active = jobIsActive(job);
  const stopped = Boolean(job) && (isFailed(job) || isCancelled(job));
  backFromStatusBtn.disabled = active;
  rebuildBtn.hidden = !stopped;
  rebuildBtn.disabled = !stopped || active || validFiles().length === 0;
}

/** Everything the Technical Details step shows (Developer Mode only). */
function renderTechnicalDetails(job) {
  if (!developerMode) return;   // the whole step is hidden
  if (devJobJson) devJobJson.textContent = job ? JSON.stringify(job, null, 2) : "No job yet.";
  if (devOutputs) {
    devOutputs.textContent = "";
    const files = (job && job.output && job.output.output_files) || [];
    const names = files.length ? files : ["No output files yet."];
    names.forEach((name) => {
      const item = document.createElement("li");
      item.textContent = name;
      devOutputs.append(item);
    });
  }
  if (devManifestView) {
    devManifestView.textContent = Object.keys(currentManifest || {}).length
      ? JSON.stringify(currentManifest, null, 2)
      : "Not loaded yet.";
  }
  if (devAliasesView) {
    devAliasesView.textContent = Object.keys(currentAliases || {}).length
      ? JSON.stringify(currentAliases, null, 2)
      : "Not loaded yet.";
  }
}

function renderJob(job) {
  currentJob = job;
  lastUpdatedAt = job ? Date.now() : 0;
  // The elapsed clock is anchored once per job id and never moved again.
  anchorJobClock(job);

  statusBadge.textContent = displayStatus(job);
  statusBadge.className = "badge " + statusBadgeClass(job);

  const progress = job && Number.isFinite(job.progress) ? job.progress : 0;
  progressBar.style.width = progress + "%";
  // The bar keeps the number for assistive tech; the visible status area shows a
  // plain measure instead of a bare percentage.
  progressBar.setAttribute("aria-valuenow", String(progress));
  progressText.textContent = progressMeasure(job);
  progressBar.title = progressMeasure(job);
  progressDetail.textContent = progressDetailText(job);

  // Job status stays human: the current stage in plain words, what is happening
  // right now, and a calm line so nothing feels like it needs attention.
  laymanStatus.textContent = laymanHeadline(job);
  statusActivity.textContent = activityText(job);
  reassurance.textContent = reassuranceText(job);
  reassurance.hidden = !reassurance.textContent;

  renderEstimate(job);
  renderTiming(job);
  renderStageNotice(job);
  renderDetailsFacts();            // step 2's facts follow the job's metadata

  showError(realError(job));
  renderLogs(job);
  maybeLoadLiveText(job);          // live per-page text + Step 1B diff
  renderJobControls(job);
  renderDownloadApp(job);
  loadDocumentPages(job);

  updateStepFields();
  updateBuildButton();
  updateLastUpdated();
  renderStatusNav(job);
  renderTechnicalDetails(job);

  // A paused job loads its pack details into the review pause once.
  if (isPaused(job)) {
    loadReviewOnce(job);
  } else {
    renderReviewPause(job);
  }
}

/* ------------------------------------------- review pause (step 3) */

/** A deep copy of a JSON object (never throws). */
function cloneJson(value) {
  try {
    return JSON.parse(JSON.stringify(value || {}));
  } catch {
    return {};
  }
}

/** Load a paused job's pack details into the review pause once. */
async function loadReviewOnce(job) {
  if (reviewLoadedFor === job.job_id) return;
  reviewLoadedFor = job.job_id;
  setReviewMessage("Loading what we found…");
  await loadReview(job.job_id);
}

async function loadReview(jobId) {
  try {
    const response = await fetch(apiUrl("/api/jobs/" + jobId + "/review"));
    const payload = await safeJson(response);
    if (!response.ok) throw new Error(describeError(response, payload));
    currentManifest = payload.manifest && typeof payload.manifest === "object" ? payload.manifest : {};
    currentAliases = payload.aliases && typeof payload.aliases === "object" ? payload.aliases : {};
    reviewSummary = payload.summary && typeof payload.summary === "object" ? payload.summary : null;
    reviewOriginal = { manifest: cloneJson(currentManifest), aliases: cloneJson(currentAliases) };
    droppedOverrides = {};
    fillReviewFields(currentManifest, currentAliases);
    renderReviewSummary(reviewSummary);
    buildSuggestions(currentManifest, currentAliases);
    renderSuggestions();
    renderRawJsonEditors();
    renderTechnicalDetails(currentJob);
    renderReviewPause(currentJob);
    // The review screen can show every page's extracted text (never the log).
    if (reviewTextBlock && !reviewTextBlock.hidden) loadReviewText(jobId);
    setReviewMessage("Check what we found, then press Approve & Continue.", "ok");
  } catch (error) {
    setReviewMessage("Could not load what we found: " + (error.message || error), "error");
  }
}

/**
 * Fill the four plain-language review fields, one per line: App Name,
 * Role/Subject, Answer Style and Rules. Synonyms and aliases are two views of
 * the same alias table: short forms (an acronym or a dotted form) land in
 * "Aliases", everything else in "Synonyms", and saving merges both back.
 */
function fillReviewFields(manifest, aliases) {
  const doc = manifest && typeof manifest === "object" ? manifest : {};
  reviewAppName.value = typeof doc.display_name === "string" ? doc.display_name : "";
  reviewRole.value = typeof doc.primary_subject === "string" ? doc.primary_subject : "";
  reviewAnswerStyle.value =
    typeof doc.role_persona_style === "string" ? doc.role_persona_style : "";
  reviewRules.value = typeof doc.domain_rules === "string" ? doc.domain_rules : "";
  const groups = splitAliasPairs(aliases && aliases.synonyms);
  reviewSynonyms.value = formatSynonyms(groups.synonyms);
  reviewAliases.value = formatSynonyms(groups.aliases);
}

/** True when a term looks like a short form (acronym / dotted) rather than a word. */
function looksLikeAliasTerm(term) {
  const text = String(term || "").trim();
  if (!text || text.includes(" ")) return false;
  if (text.includes(".")) return true;
  if (text.length <= 4) return true;
  return text === text.toUpperCase() && /[A-Z]/.test(text);
}

/** Split an alias table into the Synonyms and Aliases groups. */
function splitAliasPairs(synonyms) {
  const groups = { synonyms: [], aliases: [] };
  (Array.isArray(synonyms) ? synonyms : []).forEach((entry) => {
    if (!entry || typeof entry !== "object") return;
    const term = typeof entry.term === "string" ? entry.term.trim() : "";
    const expansions = Array.isArray(entry.expands_to)
      ? entry.expands_to.filter((item) => typeof item === "string" && item.trim())
      : [];
    if (!term || !expansions.length) return;
    const pair = { term: term, expands_to: expansions };
    (looksLikeAliasTerm(term) ? groups.aliases : groups.synonyms).push(pair);
  });
  return groups;
}

/** Show the Total/Kept/Dropped counts and the "Dropped by AI - not used" block. */
function renderReviewSummary(summary) {
  const data = summary && typeof summary === "object" ? summary : {};
  const counts = data.counts && typeof data.counts === "object" ? data.counts : {};
  const total = Number.isFinite(counts.total) ? counts.total : 0;
  const kept = Number.isFinite(counts.kept) ? counts.kept : 0;
  const dropped = Number.isFinite(counts.dropped) ? counts.dropped : 0;
  if (reviewCounts) {
    reviewCounts.textContent = "Total " + total + " · Kept " + kept + " · Dropped " + dropped;
  }
  const items = Array.isArray(data.dropped_items) ? data.dropped_items : [];
  if (reviewDroppedCount) reviewDroppedCount.textContent = String(items.length);
  if (reviewDroppedBlock) reviewDroppedBlock.hidden = !items.length;
  if (!reviewDroppedList) return;
  reviewDroppedList.textContent = "";
  items.forEach((item) => reviewDroppedList.append(droppedItemNode(item)));
}

/** The stable key of one alias pair (mirrors the backend's identity). */
function pairKey(term, expansions) {
  const first = Array.isArray(expansions) && expansions.length ? expansions[0] : "";
  return (String(term || "") + "=" + String(first || "")).toLowerCase();
}

/** One dropped item: what it was, why it was dropped, its evidence, "Keep anyway". */
function droppedItemNode(item) {
  const row = document.createElement("li");
  const entry = item && typeof item === "object" ? item : {};
  const expansions = Array.isArray(entry.expands_to) ? entry.expands_to : [];
  const label = String(entry.term || "") + (expansions.length ? " = " + expansions.join(", ") : "");
  const head = document.createElement("span");
  head.textContent = label;
  row.append(head);

  const reason = document.createElement("p");
  reason.className = "field-help";
  reason.textContent =
    "Reason: " +
    (entry.reason || "not supported by the evidence") +
    (entry.evidence_snippet ? " · Evidence: " + entry.evidence_snippet : "") +
    (entry.evidence_lost ? " · Evidence lost - re-extract needed" : "");
  row.append(reason);

  if (entry.kind === "synonym") {
    const label2 = document.createElement("label");
    const box = document.createElement("input");
    box.type = "checkbox";
    const key = pairKey(entry.term, expansions);
    box.checked = Boolean(droppedOverrides[key]);
    box.addEventListener("change", () => {
      if (box.checked) droppedOverrides[key] = true;
      else delete droppedOverrides[key];
      // Persist the override straight away so Approve & Continue honours it.
      if (!reviewEditing) saveReview();
    });
    label2.append(box, document.createTextNode(" Keep anyway"));
    row.append(label2);
  }
  return row;
}

/** The persona the backend composes from the creator's own subject + style. */
function composePersona(subject, style) {
  const role = String(subject || "").trim();
  const how = String(style || "").trim();
  if (role && how) return "You are a " + role + ". " + how;
  if (role) return "You are a " + role + ".";
  return how;
}

/** Show/hide the review pause, and keep its buttons in step with the job. */
function renderReviewPause(job) {
  const paused = isPaused(job);
  if (reviewPause) reviewPause.hidden = !paused;
  if (!paused) {
    reviewEditing = false;
    setReviewEditing(false);
    reviewCompare.hidden = true;
    setReviewMessage("");
    return;
  }
  if (reviewPauseNote) {
    reviewPauseNote.textContent =
      job.step === "awaiting_llm_retry"
        ? "The local model could not check everything. Retry the model check, or edit the details and approve."
        : "Check the details below, then approve to keep building.";
  }
  setReviewEditing(reviewEditing);
  renderReviewSummary(reviewSummary);
  renderRawJsonEditors();
}

/** Fields stay read-only until Edit; Save appears and Approve waits for it. */
function setReviewEditing(on) {
  reviewEditing = Boolean(on);
  [
    reviewAppName,
    reviewRole,
    reviewAnswerStyle,
    reviewRules,
    reviewSynonyms,
    reviewAliases,
  ].forEach((input) => {
    if (input) input.disabled = !reviewEditing;
  });
  if (editReviewBtn) editReviewBtn.hidden = reviewEditing;
  if (saveReviewBtn) saveReviewBtn.hidden = !reviewEditing;
  if (approveReviewBtn) approveReviewBtn.disabled = reviewEditing || reviewSaving;
}

/** The manifest the review fields describe (the creator's values win). */
function reviewManifest() {
  const manifest = cloneJson(currentManifest);
  REVIEW_MANIFEST_FIELDS.forEach((field) => {
    const input = $(field.id);
    const value = input ? input.value.trim() : "";
    if (value) manifest[field.key] = value;
  });
  // Same composition the backend applies, so Compare/raw JSON show what will be
  // saved: never the style alone while a Role/Subject exists.
  const persona = composePersona(manifest.primary_subject, manifest.role_persona_style);
  if (persona) manifest.role_persona = persona;
  return manifest;
}

/** The alias table the review fields describe, user terms first. */
function reviewAliasesDoc() {
  const aliases = cloneJson(currentAliases);
  const userPairs = [];
  REVIEW_TERM_FIELDS.forEach((id) => {
    const input = $(id);
    if (!input) return;
    parseTermPairs(input.value).forEach((pair) => userPairs.push(pair));
  });
  aliases.synonyms = mergeUserTerms(userPairs, aliases.synonyms);
  // A ticked "Keep anyway" is the only per-item override that may keep an item
  // the model dropped; the backend records it and strips the request-only keys.
  (Array.isArray(aliases.synonyms) ? aliases.synonyms : []).forEach((entry) => {
    if (!entry || typeof entry !== "object") return;
    if (!droppedOverrides[pairKey(entry.term, entry.expands_to)]) return;
    entry.override_drop = true;
    entry.override_reason = entry.override_reason || "Kept by the creator in Review.";
  });
  return aliases;
}

/** Show/hide the Developer Mode raw JSON editors (they mirror the review pack). */
function renderRawJsonEditors() {
  if (!developerMode) return;
  if (rawManifestJson) rawManifestJson.value = JSON.stringify(currentManifest || {}, null, 2);
  if (rawAliasesJson) rawAliasesJson.value = JSON.stringify(currentAliases || {}, null, 2);
}

/**
 * Save the review fields (PUT /review). The plain-language fields are converted
 * to the JSON the backend validates: manifest values plus the alias table.
 */
async function saveReview() {
  if (!currentJobId || reviewSaving) return false;
  reviewSaving = true;
  setReviewEditing(reviewEditing);   // Approve stays disabled while saving
  setReviewMessage("Saving your changes…");
  try {
    const response = await fetch(apiUrl("/api/jobs/" + currentJobId + "/review"), {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ manifest: reviewManifest(), aliases: reviewAliasesDoc() }),
    });
    const payload = await safeJson(response);
    if (!response.ok) throw new Error(describeError(response, payload));
    currentManifest = payload && payload.manifest ? payload.manifest : reviewManifest();
    currentAliases = payload && payload.aliases ? payload.aliases : reviewAliasesDoc();
    reviewSummary = payload && payload.summary ? payload.summary : reviewSummary;
    reviewEditing = false;
    droppedOverrides = {};
    fillReviewFields(currentManifest, currentAliases);
    renderReviewSummary(reviewSummary);
    renderRawJsonEditors();
    renderTechnicalDetails(currentJob);
    setReviewMessage("Saved. You can approve now.", "ok");
    return true;
  } catch (error) {
    setReviewMessage("Could not save: " + (error.message || error), "error");
    return false;
  } finally {
    reviewSaving = false;
    setReviewEditing(reviewEditing);
  }
}

/** Approve the review and continue into packaging (POST /continue-build). */
async function approveReview() {
  if (!currentJobId || reviewSaving) return;
  if (reviewEditing) {
    setReviewMessage("Press Save before approving.", "error");
    return;
  }
  approveReviewBtn.disabled = true;
  setReviewMessage("Making your app…");
  try {
    const response = await fetch(apiUrl("/api/jobs/" + currentJobId + "/continue-build"), {
      method: "POST",
    });
    const payload = await safeJson(response);
    if (!response.ok) throw new Error(describeError(response, payload));
    setReviewMessage("Making your app now.", "ok");
    startPolling(currentJobId);
    loadRecentJobs();
  } catch (error) {
    setReviewMessage("Could not continue: " + (error.message || error), "error");
  } finally {
    approveReviewBtn.disabled = reviewEditing;
  }
}

/** Re-review: reset approvals the model dropped and re-extract missing evidence. */
async function reReview() {
  if (!currentJobId || reviewSaving) return;
  reviewSaving = true;
  setReviewEditing(reviewEditing);
  setReviewMessage("Re-reviewing what the AI dropped…");
  try {
    const response = await fetch(apiUrl("/api/jobs/" + currentJobId + "/re-review"), {
      method: "POST",
    });
    const payload = await safeJson(response);
    if (!response.ok) throw new Error(describeError(response, payload));
    currentManifest = payload && payload.manifest ? payload.manifest : currentManifest;
    currentAliases = payload && payload.aliases ? payload.aliases : currentAliases;
    reviewSummary = payload && payload.summary ? payload.summary : reviewSummary;
    droppedOverrides = {};
    fillReviewFields(currentManifest, currentAliases);
    renderReviewSummary(reviewSummary);
    renderRawJsonEditors();
    renderTechnicalDetails(currentJob);
    setReviewMessage("Re-review done. Dropped items are listed below.", "ok");
  } catch (error) {
    setReviewMessage("Could not re-review: " + (error.message || error), "error");
  } finally {
    reviewSaving = false;
    setReviewEditing(reviewEditing);
  }
}

/* --------------------------------- review screen: view the extracted text */

/** Show/hide the review-screen extracted-text view (and load it once). */
function toggleReviewText() {
  if (!reviewTextBlock) return;
  const open = reviewTextBlock.hidden;
  reviewTextBlock.hidden = !open;
  if (reviewTextViewBtn) reviewTextViewBtn.setAttribute("aria-expanded", String(open));
  if (open && currentJobId) loadReviewText(currentJobId);
}

/** Load the per-page list for the review view (never from the log). */
async function loadReviewText(jobId) {
  if (!jobId) return;
  if (reviewText.jobId !== jobId) {
    reviewText = { jobId: jobId, pages: [], loaded: false };
    reviewTextFull = {};
  }
  if (reviewText.loaded) {
    renderReviewTextPages();
    return;
  }
  if (reviewTextMessage) reviewTextMessage.textContent = "Loading the extracted text…";
  try {
    const response = await fetch(apiUrl("/api/jobs/" + jobId + "/text"));
    const payload = await safeJson(response);
    if (!response.ok) throw new Error(describeError(response, payload));
    reviewText.pages = Array.isArray(payload.pages) ? payload.pages : [];
    reviewText.loaded = true;
    renderReviewTextPages();
  } catch (error) {
    if (reviewTextMessage) {
      reviewTextMessage.textContent = "Could not load the extracted text: " + (error.message || error);
    }
  }
}

/** One button per page (and per file), filtered by the search box. */
function renderReviewTextPages() {
  if (!reviewTextPages) return;
  const term = reviewTextSearch ? reviewTextSearch.value : "";
  const pages = reviewText.pages.filter((page) => pageMatches(page, term));
  reviewTextPages.textContent = "";
  pages.forEach((page) => {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "ghost small";
    button.textContent = pageTitle(page) + " — " + pageQuality(page);
    button.addEventListener("click", () => showReviewPage(page.page, page.document));
    reviewTextPages.append(button);
  });
  if (reviewTextMessage) {
    reviewTextMessage.textContent = pages.length
      ? pages.length + " page(s)" + (String(term).trim() ? " match \u201c" + String(term).trim() + "\u201d" : "")
      : "No page text is available for this job yet.";
  }
}

/** Show one page's FULL text in the review view. */
async function showReviewPage(pageNumber, document) {
  if (!currentJobId || !reviewTextBody) return;
  const cacheKey = String(document || "") + "|" + String(pageNumber);
  let detail = reviewTextFull[cacheKey];
  if (!detail) {
    try {
      const query = "?page=" + encodeURIComponent(pageNumber)
        + (document ? "&document=" + encodeURIComponent(document) : "");
      const response = await fetch(apiUrl("/api/jobs/" + currentJobId + "/text" + query));
      const payload = await safeJson(response);
      if (!response.ok) throw new Error(describeError(response, payload));
      detail = payload;
      reviewTextFull[cacheKey] = detail;
    } catch (error) {
      if (reviewTextMessage) {
        reviewTextMessage.textContent = "Could not load page " + pageNumber + ": " + (error.message || error);
      }
      return;
    }
  }
  const head = [
    "Page " + pageNumber + (document ? " · " + document : ""),
    detail.engine || "",
    Number.isFinite(Number(detail.confidence)) && Number(detail.confidence) > 0
      ? "confidence " + Number(detail.confidence).toFixed(0) + "%"
      : "",
    Number(detail.garbled) > 0 ? "garbled " + Number(detail.garbled).toFixed(0) + "%" : "",
  ].filter(Boolean).join(" · ");
  const raw = String(detail.text || "");
  const final = String(detail.final_text || "");
  reviewTextBody.hidden = false;
  reviewTextBody.textContent = head + "\n\n" + (final || raw || "(no text)");
}

/** The optional helper: show the original details next to the current ones. */
function compareReview() {
  if (!reviewCompare.hidden) {
    reviewCompare.hidden = true;
    return;
  }
  const original = reviewOriginal.manifest || reviewOriginal.aliases
    ? JSON.stringify(reviewOriginal, null, 2)
    : "Nothing was loaded yet.";
  reviewCompare.textContent =
    "Original details:\n" +
    original +
    "\n\nYour current details:\n" +
    JSON.stringify({ manifest: reviewManifest(), aliases: reviewAliasesDoc() }, null, 2);
  reviewCompare.hidden = false;
}

/** Developer Mode only: save the raw JSON exactly as typed. */
async function saveRawJson() {
  if (!developerMode) return;
  if (!currentJobId) {
    setRawJsonMessage("There is no job to save yet.", "error");
    return;
  }
  let manifest;
  let aliases;
  try {
    manifest = JSON.parse(rawManifestJson.value || "{}");
    aliases = JSON.parse(rawAliasesJson.value || "{}");
  } catch (error) {
    setRawJsonMessage("That is not valid JSON: " + (error.message || error), "error");
    return;
  }
  saveRawJsonBtn.disabled = true;
  setRawJsonMessage("Saving raw JSON…");
  try {
    const response = await fetch(apiUrl("/api/jobs/" + currentJobId + "/review"), {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ manifest: manifest, aliases: aliases }),
    });
    const payload = await safeJson(response);
    if (!response.ok) throw new Error(describeError(response, payload));
    currentManifest = payload && payload.manifest ? payload.manifest : manifest;
    currentAliases = payload && payload.aliases ? payload.aliases : aliases;
    fillReviewFields(currentManifest, currentAliases);
    renderTechnicalDetails(currentJob);
    setRawJsonMessage("Saved.", "ok");
  } catch (error) {
    setRawJsonMessage("Could not save: " + (error.message || error), "error");
  } finally {
    saveRawJsonBtn.disabled = false;
  }
}

editReviewBtn.addEventListener("click", () => {
  setReviewEditing(true);
  setReviewMessage("Edit the details, then press Save.");
});

saveReviewBtn.addEventListener("click", () => { saveReview(); });
approveReviewBtn.addEventListener("click", () => { approveReview(); });
reReviewBtn.addEventListener("click", () => { reReview(); });
compareReviewBtn.addEventListener("click", compareReview);
if (reviewTextViewBtn) reviewTextViewBtn.addEventListener("click", toggleReviewText);
if (reviewTextSearch) reviewTextSearch.addEventListener("input", renderReviewTextPages);
if (liveTextSearch) liveTextSearch.addEventListener("input", renderLiveText);
saveRawJsonBtn.addEventListener("click", () => { saveRawJson(); });

/* ------------------------------------------- "App Details" form suggestions */

/** A compact "term = expansion" list from an aliases.synonyms array. */
function formatSynonyms(synonyms) {
  const entries = Array.isArray(synonyms) ? synonyms : [];
  const parts = [];
  entries.forEach((entry) => {
    if (!entry || typeof entry !== "object") return;
    const term = typeof entry.term === "string" ? entry.term.trim() : "";
    const expansions = Array.isArray(entry.expands_to)
      ? entry.expands_to.filter((item) => typeof item === "string" && item.trim())
      : [];
    if (term && expansions.length) parts.push(term + " = " + expansions.join(", "));
  });
  return parts.join("\n");
}

/** Collect the "suggested from documents" text for each field (never overwrites). */
function buildSuggestions(manifest, aliases) {
  suggestedValues = {};
  FORM_FIELDS.forEach((field) => {
    const value = manifest[field.key];
    if (typeof value === "string" && value.trim()) suggestedValues[field.id] = value.trim();
  });
  const synonymText = formatSynonyms(aliases && aliases.synonyms);
  if (synonymText) suggestedValues.fieldCommonTerms = synonymText;
}

/** Redraw the per-field "Suggested from documents" rows with an Approve action. */
function renderSuggestions() {
  ALL_FORM_FIELDS.forEach((field) => {
    const input = $(field.id);
    if (!input) return;
    const node = $(suggestIdFor(field.id));
    if (!node) return;
    const value = suggestedValues[field.id] || "";
    // A suggestion equal to the creator's own entry adds nothing: hide it.
    if (!value || value === input.value.trim()) {
      node.hidden = true;
      node.textContent = "";
      return;
    }
    node.hidden = false;
    node.textContent = "Suggested from documents: " + value + " ";
    const approve = document.createElement("button");
    approve.type = "button";
    approve.className = "ghost small";
    approve.textContent = "Approve";
    approve.addEventListener("click", () => approveSuggestion(field.id));
    node.append(approve);
  });
}

/** The id of a field's "suggested" paragraph. */
function suggestIdFor(fieldId) {
  const map = {
    fieldAppName: "suggestAppName",
    fieldAbout: "suggestAbout",
    fieldAnswerStyle: "suggestAnswerStyle",
    fieldRole: "suggestRole",
    fieldRules: "suggestRules",
    fieldCommonTerms: "suggestCommonTerms",
    fieldAbbreviations: "suggestAbbreviations",
  };
  return map[fieldId] || "";
}

/** Accept a suggestion, filling ONLY a blank field — a user entry is never overwritten. */
function approveSuggestion(fieldId) {
  const input = $(fieldId);
  const value = suggestedValues[fieldId] || "";
  if (!input || !value) return;
  if (!input.value.trim()) input.value = value;
  renderSuggestions();
}

/** Parse "term = expansion" / "term: expansion" lines into alias pairs. */
function parseTermPairs(text) {
  const pairs = [];
  String(text || "").split(/\r?\n/).forEach((line) => {
    const trimmed = line.trim();
    if (!trimmed) return;
    const parts = trimmed.split(/[=:]/);
    const term = parts[0].trim();
    const expansions = parts.slice(1).join("=").split(",").map((s) => s.trim()).filter(Boolean);
    if (term && expansions.length) pairs.push({ term: term, expands_to: expansions });
  });
  return pairs;
}

/** User terms first, then every existing entry whose term is genuinely new. */
function mergeUserTerms(userPairs, existing) {
  const seen = new Set();
  const merged = [];
  userPairs.forEach((pair) => {
    const key = normalizeTerm(pair.term);
    if (!key || seen.has(key)) return;
    seen.add(key);
    merged.push({
      term: pair.term,
      expands_to: pair.expands_to,
      status: "approved",
      needs_review: false,
      evidence: [],
    });
  });
  (Array.isArray(existing) ? existing : []).forEach((entry) => {
    if (!entry || typeof entry !== "object") return;
    const key = normalizeTerm(entry.term);
    if (!key || seen.has(key)) return;
    seen.add(key);
    merged.push(entry);
  });
  return merged;
}

/* --------------------------------- Profile: Recent Jobs & build history */

/** The name shown for a job (never a bare id when a name exists). */
function jobDisplayName(job) {
  return job.display_name || job.package_id || shortId(job.job_id);
}

/** One table row per recent job: name, build date, status, details, APK. */
function renderRecentJobsTable(jobs) {
  recentJobsBody.textContent = "";
  if (!jobs.length) {
    const row = document.createElement("tr");
    const cell = document.createElement("td");
    cell.colSpan = 5;
    cell.className = "muted";
    cell.textContent = "No jobs yet.";
    row.append(cell);
    recentJobsBody.append(row);
    return;
  }
  jobs.slice(0, 25).forEach((job) => {
    const row = document.createElement("tr");

    const nameCell = document.createElement("td");
    nameCell.textContent = jobDisplayName(job);

    const dateCell = document.createElement("td");
    dateCell.textContent = formatTime(job.created_at || job.updated_at);

    const statusCell = document.createElement("td");
    const badge = document.createElement("span");
    badge.className = "badge " + statusBadgeClass(job);
    badge.textContent = displayStatus(job);
    statusCell.append(badge);

    const viewCell = document.createElement("td");
    const viewBtn = document.createElement("button");
    viewBtn.type = "button";
    viewBtn.className = "ghost small";
    viewBtn.textContent = "View Details";
    viewBtn.addEventListener("click", () => {
      closeModal(recentJobsModal);
      showTab("tab3");
      startPolling(job.job_id);
    });
    viewCell.append(viewBtn);

    const apkCell = document.createElement("td");
    const apkBtn = document.createElement("button");
    apkBtn.type = "button";
    apkBtn.className = "primary small";
    apkBtn.textContent = "Download APK";
    apkBtn.addEventListener("click", () => downloadApk(job.job_id));
    apkCell.append(apkBtn);

    row.append(nameCell, dateCell, statusCell, viewCell, apkCell);
    recentJobsBody.append(row);
  });
}

/** Download the APK of a past job (the URL comes from the job's own outputs). */
async function downloadApk(jobId) {
  if (!jobId) return;
  recentJobsMessage.textContent = "Looking for the app…";
  recentJobsMessage.className = "message";
  try {
    const response = await fetch(apiUrl("/api/jobs/" + jobId));
    const job = await safeJson(response);
    if (!response.ok) throw new Error(describeError(response, job));
    const app = apkFileName(job);
    if (!app) {
      recentJobsMessage.textContent = "This job has no app to download yet.";
      recentJobsMessage.className = "message error";
      return;
    }
    recentJobsMessage.textContent = "Downloading the app…";
    recentJobsMessage.className = "message ok";
    window.open(outputUrl(jobId, app), "_blank", "noopener");
  } catch (error) {
    recentJobsMessage.textContent = "Could not download: " + (error.message || error);
    recentJobsMessage.className = "message error";
  }
}

/** Build History / Download Previous APKs: every finished build that has one. */
async function renderBuildHistory(jobs) {
  buildHistoryList.textContent = "";
  const candidates = jobs.filter((job) => job.status === "completed").slice(0, 10);
  if (!candidates.length) {
    const item = document.createElement("li");
    item.className = "muted";
    item.textContent = "No finished builds yet.";
    buildHistoryList.append(item);
    return;
  }
  const details = await Promise.all(
    candidates.map(async (job) => {
      try {
        const response = await fetch(apiUrl("/api/jobs/" + job.job_id));
        return response.ok ? await response.json() : null;
      } catch {
        return null;
      }
    })
  );
  const entries = details
    .filter(Boolean)
    .map((job) => ({ job: job, app: apkFileName(job) }))
    .filter((entry) => entry.app);
  if (!entries.length) {
    const item = document.createElement("li");
    item.className = "muted";
    item.textContent = "No apps were produced by the finished builds yet.";
    buildHistoryList.append(item);
    return;
  }
  entries.forEach((entry) => {
    const item = document.createElement("li");
    const meta = document.createElement("span");
    meta.className = "history-meta";
    meta.textContent =
      jobDisplayName(entry.job) +
      " · " +
      formatTime(entry.job.created_at || entry.job.updated_at) +
      " · " +
      entry.app;
    const download = document.createElement("button");
    download.type = "button";
    download.className = "ghost small";
    download.textContent = "Download";
    download.addEventListener("click", () =>
      window.open(outputUrl(entry.job.job_id, entry.app), "_blank", "noopener")
    );
    item.append(meta, download);
    buildHistoryList.append(item);
  });
}

/** Refresh the recent-jobs table and the build history in the Profile modal. */
async function loadRecentJobs() {
  try {
    const response = await fetch(apiUrl("/api/jobs"));
    if (!response.ok) throw new Error("HTTP " + response.status);
    const jobs = await response.json();
    recentJobsCache = Array.isArray(jobs) ? jobs : [];
    renderRecentJobsTable(recentJobsCache);
    // The build history costs one detail request per finished job, so it is only
    // rebuilt while the Recent Jobs modal is actually open.
    if (isModalOpen(recentJobsModal)) renderBuildHistory(recentJobsCache);
  } catch (error) {
    recentJobsBody.textContent = "";
    const row = document.createElement("tr");
    const cell = document.createElement("td");
    cell.colSpan = 5;
    cell.className = "muted";
    cell.textContent = "Could not load jobs: " + String(error.message || error);
    row.append(cell);
    recentJobsBody.append(row);
    buildHistoryList.textContent = "";
    const item = document.createElement("li");
    item.className = "muted";
    item.textContent = "Could not load the build history.";
    buildHistoryList.append(item);
  }
}

/* ------------------------------------------------------------- health check */

/**
 * Render the Runtime-1 readiness gate reported by /health: one plain-English line
 * per failed check. While it is not ready the Build App button stays disabled.
 *
 * With ``options.silent`` (the background poll) only the status text and the
 * Build gate are refreshed — the failure list and the notice box are left as
 * they are, so the page never re-renders itself while it is simply idle.
 */
function renderReadiness(readinessBlock, llm, offlineLine, options) {
  const silent = Boolean(options && options.silent);
  const block = readinessBlock && typeof readinessBlock === "object" ? readinessBlock : null;
  backendReady = Boolean(block && block.ready);

  const llmError = llm && typeof llm.error === "string" ? llm.error.trim() : "";
  llmBlocked = Boolean(llmError);

  const lines = [];
  if (offlineLine) lines.push(offlineLine);
  if (block && Array.isArray(block.errors)) {
    block.errors.filter(Boolean).forEach((line) => lines.push(line));
  }
  if (llmError && !lines.includes(llmError)) lines.push(llmError);

  if (!silent) {
    readinessList.textContent = "";
    lines.forEach((line) => {
      const item = document.createElement("li");
      item.textContent = line;
      readinessList.append(item);
    });
    readinessNotice.hidden = lines.length === 0;
    if (!lines.length) {
      readinessNoticeText.textContent = "";
    } else if (offlineLine) {
      readinessNoticeText.textContent = "Backend unreachable:";
    } else {
      readinessNoticeText.textContent =
        "This computer is not ready yet. Fix the following to build:";
    }
  }
  // The one-line status always mirrors the last check result.
  readinessStatus.textContent = offlineLine
    ? "Backend unreachable"
    : lines.length
      ? "Not ready — " + lines.length + " problem(s)"
      : "Ready to build";
  blockedReason = lines.join(" ");

  setBackendDot(offlineLine ? "offline" : backendReady && !llmBlocked ? "ready" : "not-ready");
  applyUploadGate();
}

/** The small footer dot: Ready / Not ready / Offline / Checking. */
function setBackendDot(state) {
  if (!backendDot) return;
  const map = {
    ready: ["dot-ok", "Ready"],
    "not-ready": ["dot-warn", "Not ready"],
    offline: ["dot-off", "Offline"],
    checking: ["dot-idle", "Checking…"],
  };
  const [cls, text] = map[state] || map.checking;
  backendDot.className = "dot " + cls;
  backendDotText.textContent = text;
}

/**
 * Refresh the readiness gate (and, on the first/explicit check, the failure
 * list). Background polling passes ``{silent: true}`` so only the status text
 * and the Build gate are touched.
 */
async function checkHealth(options) {
  const silent = Boolean(options && options.silent);
  if (!silent) setBackendDot("checking");
  try {
    const response = await fetch(apiUrl("/health"), { cache: "no-store" });
    if (!response.ok) throw new Error("HTTP " + response.status);
    const payload = await response.json();
    renderReadiness(payload.readiness, payload.llm, null, { silent: silent });
  } catch {
    if (!silent) {
      renderReadiness(
        null,
        null,
        "Backend unreachable — start it with: uvicorn app.main:app --port 8000"
      );
    }
  }
}

/* -------------------------------------------------------- Profile wiring */

profileBtn.addEventListener("click", (event) => {
  event.stopPropagation();
  setProfileMenuOpen(!isProfileMenuOpen());   // only Profile toggles the menu
});

recentJobsMenuBtn.addEventListener("click", () => {
  setProfileMenuOpen(false);        // the dropdown closes with the click
  openModal("recentJobs");          // closes Settings first, if it was open
  loadRecentJobs();
});

settingsMenuBtn.addEventListener("click", () => {
  setProfileMenuOpen(false);        // the dropdown closes with the click
  openModal("settings");            // closes Recent Jobs first, if it was open
});

// Each Close button has its OWN handler and closes only its own modal.
recentJobsModalClose.addEventListener("click", () => {
  // Dedicated to Recent Jobs only: it never touches the other overlay.
  closeModal("recentJobsModal");
});

settingsModalClose.addEventListener("click", () => {
  // Dedicated to Settings only: it never touches the other overlay.
  closeModal("settingsModal");
});

devModeToggle.addEventListener("change", onDeveloperModeToggle);

// A click on the dark backdrop closes THAT modal; a click inside .modal-card
// bubbles up with event.target on an inner node, so it is ignored.
allModals().forEach((modal) => {
  modal.addEventListener("click", (event) => {
    if (event.target !== modal) return;   // a click inside .modal-card is ignored
    closeModal(modal);
  });
});

// A click anywhere else closes the Profile dropdown.
document.addEventListener("click", (event) => {
  if (!isProfileMenuOpen()) return;
  if (profileMenu.contains(event.target) || event.target === profileBtn) return;
  setProfileMenuOpen(false);
});

// Escape closes the Profile dropdown and the modal that is currently open
// (it never touches a running job).
document.addEventListener("keydown", (event) => {
  if (event.key !== "Escape") return;
  setProfileMenuOpen(false);
  const open = openModalName();     // Esc closes the modal that is showing
  if (open) closeModal(open);
});

/* --------------------------------------------------------------------- init */

async function init() {
  await resolveApiBase();          // single-URL hosting vs. a separate dev server
  apiInput.value = getApiBase();   // kept for ?api= / localStorage (input is hidden)
  closeAllModals();                // nothing is auto-opened on load
  setProfileMenuOpen(false);       // the Profile dropdown starts closed too
  if (appVersion) appVersion.textContent = APP_VERSION;
  if (appUpdated) {
    const raw = document.lastModified;
    const parsed = raw ? new Date(raw) : null;
    const stamp = parsed && !Number.isNaN(parsed.getTime()) ? parsed : new Date();
    appUpdated.textContent = "Updated " + stamp.toLocaleString();
  }
  loadDeveloperMode();             // default OFF, remembered between visits
  applyDeveloperMode();            // hides the Technical Details step while OFF
  showTab("tab1");                 // step 1 is the only way in
  renderJob(null);                 // the "no build yet" state
  renderSuggestions();
  renderDetailsFacts();            // step 2 starts from real facts only
  startLiveClock();                // the 1-second live clock
  checkHealth();                   // also blocks Build while the CPU model is missing
  loadRecentJobs();
  // Background polling only refreshes the status text, so the page does not
  // flicker while it is idle.
  setInterval(() => checkHealth({ silent: true }), HEALTH_POLL_INTERVAL_MS);
}

init();
