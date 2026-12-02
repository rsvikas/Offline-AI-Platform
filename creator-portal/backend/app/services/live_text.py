"""Live per-page extracted text and the Step 1B spelling diff, per job.

The portal must be able to show what the extractor actually produced *while* a
build runs - before ``audit_extraction.json`` exists - and it must never put page
text into the job log. This module is the one place that holds that state:

* :func:`record_page` - one row per finished page: document, page number, engine,
  OCR confidence, garbled share, a short preview and the **full** text.
* :func:`record_step1b_window` - one Step 1B diff entry
  ``{window, original, corrected, changes: [{old, new}]}``.
* :func:`observe_log` - reads the builder's own progress lines (never the text)
  so rows appear as soon as a page *starts* and the engine/VLM facts stay true.
* :func:`heartbeat_line` - the exact ``Step 1B still running ...`` sentence, so a
  long spelling pass is never silent.

State lives in memory and is mirrored to ``<job>/live_text.json`` (a job temp
file next to ``job_state.json`` - never a pack artefact, never in ``output/`` and
never staged into the APK). Everything is additive: a job that never emits a page
simply has no rows.
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger(__name__)

#: Characters kept in the collapsed row preview (the full text stays available).
PREVIEW_CHARS = 500
#: Step 1B diff entries kept in memory / on disk (the newest ones win).
MAX_STEP1B_WINDOWS = 400
#: Longest single window text kept in a diff entry.
MAX_WINDOW_CHARS = 1200

#: Engine labels. ``Tesseract`` and the vision reader are named only when that
#: engine really ran - the vision label is set from the extractor's own
#: ``vlm_used`` telemetry, never guessed.
ENGINE_NATIVE = "Native text"
ENGINE_TESSERACT = "Tesseract"
ENGINE_MIXED = "Tesseract + native"
ENGINE_VLM = "VLM/AI OCR"
ENGINE_PENDING = "reading…"

#: Statuses of one page row.
STATUS_READING = "reading"
STATUS_READ = "read"
STATUS_FAILED = "failed"

#: ``PDF name.pdf: page 4 of 14 - starting``
_PAGE_START_RE = re.compile(r"page\s+(\d+)\s+of\s+(\d+)\s*-\s*starting", re.IGNORECASE)
#: ``Gold OCR page 4: plan=full_ocr (...), ... vlm=yes ...``
_PAGE_OCR_RE = re.compile(r"Gold OCR page\s+(\d+)\s*:(.*)", re.IGNORECASE)
#: ``PDF name.pdf: page 4 of 14 failed``
_PAGE_FAILED_RE = re.compile(r"page\s+(\d+)\s+of\s+\d+\s+failed", re.IGNORECASE)
#: ``Step 1B: window batch 2/4 (20 window(s)).``
_BATCH_RE = re.compile(r"window batch\s+(\d+)\s*/\s*(\d+)", re.IGNORECASE)
#: ``  doc.pdf: 14 unit(s) extracted - running Step 1B spelling cleanup``
_STEP1B_START_RE = re.compile(
    r"^(?P<document>.+?):\s*(?P<units>\d+)\s+unit\(s\)\s+extracted\s*-\s*running Step 1B",
    re.IGNORECASE,
)
#: ``Step 1B spelling cleanup: applied=...``
_STEP1B_END_RE = re.compile(r"Step 1B spelling cleanup:", re.IGNORECASE)
#: A VLM mention is only trusted from the extractor's own per-page telemetry.
_VLM_USED_RE = re.compile(r"\bvlm\s*=\s*yes\b", re.IGNORECASE)

_LOCK = threading.RLock()
_STORE: Dict[str, Dict[str, Any]] = {}
#: Where each job mirrors its live state (the job folder, never ``output/``: a
#: stray file there could be staged into the APK).
_STORES: Dict[str, Path] = {}
_HEARTBEATS: Dict[str, "_Heartbeat"] = {}



# ---------------------------------------------------------------------------
# Small pure helpers (directly testable)
# ---------------------------------------------------------------------------
def preview(text: Any, limit: int = PREVIEW_CHARS) -> str:
    """Return a single-line, whitespace-collapsed preview of ``text``."""
    flat = re.sub(r"\s+", " ", str(text or "")).strip()
    return flat[:limit]


def mean_confidence(confidences: Any) -> Optional[float]:
    """Mean of the OCR confidences (0-100), or ``None`` when there are none."""
    values: List[float] = []
    for value in confidences or ():
        try:
            number = float(value)
        except (TypeError, ValueError):
            continue
        if 0.0 <= number <= 100.0:
            values.append(number)
    if not values:
        return None
    return round(sum(values) / len(values), 1)


def garbled_share(confidences: Any) -> float:
    """Garbled share in percent, derived from the real OCR confidences.

    ``None`` (no OCR confidence at all - a native page) reports ``0.0``: nothing
    is known to be garbled, so nothing is claimed.
    """
    confidence = mean_confidence(confidences)
    if confidence is None:
        return 0.0
    return round(max(0.0, 100.0 - confidence), 1)


def engine_label(source: Any, vlm_used: bool = False, engine: str = "") -> str:
    """The engine name shown for one page (only engines that really ran)."""
    explicit = str(engine or "").strip()
    if explicit:
        return explicit
    if vlm_used:
        return ENGINE_VLM
    value = str(source or "").strip().lower()
    if value == "native":
        return ENGINE_NATIVE
    if value == "mixed":
        return ENGINE_MIXED
    if value == "ocr":
        return ENGINE_TESSERACT
    return ENGINE_PENDING


def diff_changes(original: Any, corrected: Any) -> List[Dict[str, str]]:
    """Return the word-level ``[{old, new}]`` changes between two texts."""
    before = str(original or "").split()
    after = str(corrected or "").split()
    if not before or not after or before == after:
        return []
    changes: List[Dict[str, str]] = []
    matcher = SequenceMatcher(a=before, b=after, autojunk=False)
    for tag, start_a, end_a, start_b, end_b in matcher.get_opcodes():
        if tag == "equal":
            continue
        old = " ".join(before[start_a:end_a])
        new = " ".join(after[start_b:end_b])
        if old or new:
            changes.append({"old": old, "new": new})
    return changes


def heartbeat_line(progress: Dict[str, Any], elapsed_seconds: float) -> str:
    """The Step 1B heartbeat sentence (one format, used by the log and tests)."""
    batch = int(progress.get("batch") or 0)
    batch_total = int(progress.get("batch_total") or 0)
    window = int(progress.get("window") or 0)
    window_total = int(progress.get("window_total") or 0)
    elapsed = max(0, int(round(float(elapsed_seconds or 0))))
    return (
        f"Step 1B still running, batch {batch}/{batch_total or '?'}, "
        f"window {window}/{window_total or '?'}, elapsed {elapsed}s"
    )


# ---------------------------------------------------------------------------
# Store plumbing
# ---------------------------------------------------------------------------
def _job(job_id: str) -> Dict[str, Any]:
    """The mutable state for one job (created on first use)."""
    state = _STORE.get(job_id)
    if state is None:
        state = {
            "pages": {},      # "document|page" -> row
            "order": [],      # keys in first-seen order
            "step1b": {
                "active": False,
                "document": "",
                "batch": 0,
                "batch_total": 0,
                "window": 0,
                "window_total": 0,
                "done": 0,
                "total": 0,
                "corrections": 0,
                "windows": [],
                "started": 0.0,
            },
        }
        _STORE[job_id] = state
    return state


def _page_key(document: str, page: int) -> str:
    return f"{document or ''}|{int(page)}"


def attach_store_dir(job_id: str, directory: Optional[Path]) -> None:
    """Remember the job folder where the live state is mirrored to disk."""
    if directory:
        _STORES[job_id] = Path(directory)


def reset(job_id: str) -> None:
    """Forget every live row for ``job_id`` (a fresh build)."""
    with _LOCK:
        _STORE.pop(job_id, None)
        _STORES.pop(job_id, None)
        _last_persist.pop(job_id, None)
    stop_heartbeat(job_id)


# ---------------------------------------------------------------------------
# Page rows
# ---------------------------------------------------------------------------
def record_page(
    job_id: str,
    *,
    document: str,
    page: int,
    text: str = "",
    source: str = "",
    confidences: Any = None,
    vlm_used: bool = False,
    engine: str = "",
    status: str = STATUS_READ,
) -> Dict[str, Any]:
    """Record (or update) one page's extracted text and return the public row."""
    try:
        number = int(page)
    except (TypeError, ValueError):
        number = 0
    with _LOCK:
        state = _job(job_id)
        key = _page_key(document, number)
        row = state["pages"].get(key)
        if row is None:
            row = {"document": document or "", "page": number}
            state["pages"][key] = row
            state["order"].append(key)
        body = str(text or "")
        if body:
            row["text_full"] = body
            row["text_preview"] = preview(body)
            row["chars"] = len(body)
        elif "text_full" not in row:
            row["text_full"] = ""
            row["text_preview"] = ""
            row["chars"] = 0
        if source:
            row["source"] = str(source)
        if confidences is not None:
            row["confidence"] = mean_confidence(confidences)
            row["garbled"] = garbled_share(confidences)
        else:
            row.setdefault("confidence", None)
            row.setdefault("garbled", 0.0)
        if vlm_used:
            row["vlm_used"] = True
        row["engine"] = engine_label(row.get("source", source), bool(row.get("vlm_used")), engine)
        if status == STATUS_FAILED:
            row["status"] = STATUS_FAILED
        elif body or row.get("status") not in (STATUS_READING, STATUS_FAILED):
            row["status"] = STATUS_READ
        else:
            row.setdefault("status", STATUS_READING)
        row["updated_at"] = time.time()
    _persist_soon(job_id)
    return _public_row(row)


def record_cleaned_page(job_id: str, *, document: str, page: int, text: str) -> None:
    """Store the post-Step-1B text of one page (what feeds ``knowledge.db``)."""
    with _LOCK:
        state = _job(job_id)
        key = _page_key(document, page)
        row = state["pages"].get(key)
        if row is None:
            row = {"document": document or "", "page": int(page or 0)}
            state["pages"][key] = row
            state["order"].append(key)
        cleaned = str(text or "")
        row["final_full"] = cleaned
        row["final_preview"] = preview(cleaned)
        row["final_chars"] = len(cleaned)
        row["updated_at"] = time.time()
    _persist_soon(job_id)


def _public_row(row: Dict[str, Any]) -> Dict[str, Any]:
    """One page row without the full text (what the panel lists)."""
    return {
        "document": row.get("document", ""),
        "page": row.get("page", 0),
        "engine": row.get("engine", ENGINE_PENDING),
        "source": row.get("source", ""),
        "confidence": row.get("confidence"),
        "garbled": row.get("garbled", 0.0),
        "chars": row.get("chars", 0),
        "text_preview": row.get("text_preview", ""),
        "final_preview": row.get("final_preview", ""),
        "final_chars": row.get("final_chars", 0),
        "status": row.get("status", STATUS_READING),
        "vlm_used": bool(row.get("vlm_used")),
    }


def pages(job_id: str) -> List[Dict[str, Any]]:
    """Every page row of a job, in the order the pages were first seen."""
    with _LOCK:
        state = _STORE.get(job_id)
        if state is None:
            return []
        return [
            _public_row(state["pages"][key])
            for key in state["order"]
            if key in state["pages"]
        ]


def page_text(
    job_id: str, page: Optional[int] = None, document: Optional[str] = None
) -> Optional[Dict[str, Any]]:
    """Full (untruncated) text of one page, or ``None`` when it is not known."""
    with _LOCK:
        state = _STORE.get(job_id)
        if state is None:
            return None
        rows = [state["pages"][key] for key in state["order"] if key in state["pages"]]
        if page is not None:
            wanted = [row for row in rows if int(row.get("page") or 0) == int(page)]
            if document:
                exact = [row for row in wanted if row.get("document") == document]
                wanted = exact or wanted
            rows = wanted
        elif document:
            rows = [row for row in rows if row.get("document") == document]
        if not rows:
            return None
        row = rows[0]
        return {
            **_public_row(row),
            "text": row.get("text_full", ""),
            "final_text": row.get("final_full", ""),
            "text_full": row.get("text_full", ""),
            "final_full": row.get("final_full", ""),
        }


def final_text(job_id: str, page: Optional[int] = None) -> str:
    """The post-Step-1B text of one page (or of every page, joined)."""
    with _LOCK:
        state = _STORE.get(job_id)
        if state is None:
            return ""
        rows = [state["pages"][key] for key in state["order"] if key in state["pages"]]
        if page is not None:
            rows = [row for row in rows if int(row.get("page") or 0) == int(page)]
        return "\n".join(row.get("final_full", "") for row in rows if row.get("final_full"))


# ---------------------------------------------------------------------------
# Step 1B diff
# ---------------------------------------------------------------------------
def record_step1b_window(
    job_id: str,
    *,
    original: str,
    corrected: str,
    document: str = "",
    page: int = 0,
    window: int = 0,
    window_total: int = 0,
    batch: int = 0,
    batch_total: int = 0,
) -> Dict[str, Any]:
    """Record one Step 1B window and its ``{old, new}`` changes."""
    entry = {
        "window": int(window or 0),
        "window_total": int(window_total or 0),
        "batch": int(batch or 0),
        "batch_total": int(batch_total or 0),
        "document": document or "",
        "page": int(page or 0),
        "original": str(original or "")[:MAX_WINDOW_CHARS],
        "corrected": str(corrected or "")[:MAX_WINDOW_CHARS],
        "changes": diff_changes(original, corrected),
    }
    with _LOCK:
        block = _job(job_id)["step1b"]
        block["active"] = True
        if not block["started"]:
            block["started"] = time.monotonic()
        block["windows"].append(entry)
        if len(block["windows"]) > MAX_STEP1B_WINDOWS:
            del block["windows"][: len(block["windows"]) - MAX_STEP1B_WINDOWS]
        block["corrections"] = block.get("corrections", 0) + len(entry["changes"])
        block["batch"] = entry["batch"] or block.get("batch", 0)
        block["batch_total"] = entry["batch_total"] or block.get("batch_total", 0)
        block["window"] = entry["window"] or block.get("window", 0)
        block["window_total"] = entry["window_total"] or block.get("window_total", 0)
        block["done"] = block.get("done", 0) + 1
        if entry["window_total"]:
            block["total"] = max(block.get("total", 0), entry["window_total"])
    _persist_soon(job_id)
    return entry


def record_step1b_progress(
    job_id: str,
    *,
    batch: int = 0,
    batch_total: int = 0,
    window: int = 0,
    window_total: int = 0,
    document: str = "",
    total: int = 0,
) -> None:
    """Update the Step 1B batch/window counters (no diff entry)."""
    with _LOCK:
        block = _job(job_id)["step1b"]
        block["active"] = True
        if not block["started"]:
            block["started"] = time.monotonic()
        if batch:
            block["batch"] = int(batch)
        if batch_total:
            block["batch_total"] = int(batch_total)
        if window:
            block["window"] = int(window)
        if window_total:
            block["window_total"] = int(window_total)
        if document:
            block["document"] = document
        if total:
            block["total"] = int(total)


def note_step1b_start(job_id: str, document: str = "", total: int = 0) -> None:
    """Mark Step 1B active (called from the builder's own log line)."""
    with _LOCK:
        block = _job(job_id)["step1b"]
        block["active"] = True
        block["started"] = block["started"] or time.monotonic()
        if document:
            block["document"] = document
        if total:
            block["total"] = int(total)


def note_step1b_end(job_id: str) -> None:
    """Mark Step 1B finished (the pass summary line arrived)."""
    with _LOCK:
        block = _job(job_id)["step1b"]
        block["active"] = False
        block["elapsed"] = round(
            max(0.0, time.monotonic() - (block["started"] or time.monotonic())), 1
        )


def step1b(job_id: str) -> Dict[str, Any]:
    """The Step 1B block: counters plus the (bounded) window diffs."""
    empty = {
        "active": False,
        "batch": 0,
        "batch_total": 0,
        "window": 0,
        "window_total": 0,
        "done": 0,
        "total": 0,
        "corrections": 0,
        "windows": [],
        "elapsed": 0.0,
    }
    with _LOCK:
        state = _STORE.get(job_id)
        if state is None:
            return empty
        block = dict(state["step1b"])
        block["windows"] = [dict(entry) for entry in block.get("windows", [])]
        block["elapsed"] = (
            round(max(0.0, time.monotonic() - block["started"]), 1)
            if block.get("started")
            else 0.0
        )
        return block


# ---------------------------------------------------------------------------
# Log folding (metadata only - never page text)
# ---------------------------------------------------------------------------
def observe_log(job_id: str, message: str) -> bool:
    """Fold one builder log line into the live state; ``True`` when it changed."""
    text = str(message or "").strip()
    if not text:
        return False

    start = _STEP1B_START_RE.search(text)
    if start:
        note_step1b_start(job_id, start.group("document").strip(), int(start.group("units")))
        return True

    batch = _BATCH_RE.search(text)
    if batch:
        record_step1b_progress(
            job_id, batch=int(batch.group(1)), batch_total=int(batch.group(2))
        )
        return True

    if _STEP1B_END_RE.search(text):
        note_step1b_end(job_id)
        return True

    failed = _PAGE_FAILED_RE.search(text)
    if failed:
        changed = False
        with _LOCK:
            state = _job(job_id)
            for key in state["order"]:
                row = state["pages"][key]
                if int(row.get("page") or 0) == int(failed.group(1)):
                    row["status"] = STATUS_FAILED
                    changed = True
        return changed

    ocr = _PAGE_OCR_RE.search(text)
    if ocr:
        changed = False
        with _LOCK:
            state = _job(job_id)
            for key in state["order"]:
                row = state["pages"][key]
                if int(row.get("page") or 0) != int(ocr.group(1)):
                    continue
                # Only the extractor's own "vlm=yes" telemetry may claim vision.
                if _VLM_USED_RE.search(text):
                    row["vlm_used"] = True
                    row["engine"] = ENGINE_VLM
                    changed = True
        return changed

    page_start = _PAGE_START_RE.search(text)
    if page_start:
        number = int(page_start.group(1))
        with _LOCK:
            state = _job(job_id)
            known = any(
                int(state["pages"][key].get("page") or 0) == number for key in state["order"]
            )
            if not known:
                key = _page_key("", number)
                state["pages"][key] = {
                    "document": "",
                    "page": number,
                    "engine": ENGINE_PENDING,
                    "status": STATUS_READING,
                    "text_full": "",
                    "text_preview": "",
                    "chars": 0,
                    "confidence": None,
                    "garbled": 0.0,
                }
                state["order"].append(key)
                return True
    return False


def stage_note(job_id: str) -> str:
    """One short line: what the build is doing right now (Step 1B / page)."""
    with _LOCK:
        state = _STORE.get(job_id)
        if state is None:
            return ""
        block = state["step1b"]
        if block.get("active"):
            batch = block.get("batch") or 0
            batch_total = block.get("batch_total") or 0
            window = block.get("window") or 0
            window_total = block.get("window_total") or 0
            parts = ["Step 1B spelling"]
            if batch or batch_total:
                parts.append(f"batch {batch}/{batch_total or '?'}")
            if window or window_total:
                parts.append(f"window {window}/{window_total or '?'}")
            elif block.get("done"):
                parts.append(f"{block['done']} window(s) done")
            return " · ".join(parts)
        rows = [state["pages"][key] for key in state["order"] if key in state["pages"]]
        reading = [row for row in rows if row.get("status") == STATUS_READING]
        if reading:
            return f"reading page {reading[-1].get('page')}"
        return ""


def progress_fraction(job_id: str) -> Optional[float]:
    """How far the ingestion phase is (0..1), or ``None`` when unknown."""
    with _LOCK:
        state = _STORE.get(job_id)
        if state is None:
            return None
        block = state["step1b"]
        if block.get("active") or block.get("total"):
            total = int(block.get("total") or 0)
            done = int(block.get("done") or 0)
            if total > 0:
                return max(0.0, min(1.0, done / total))
        rows = [state["pages"][key] for key in state["order"] if key in state["pages"]]
        read = [row for row in rows if row.get("status") in (STATUS_READ, STATUS_FAILED)]
        total = len(rows)
        if total:
            return max(0.0, min(1.0, len(read) / total))
        return None


# ---------------------------------------------------------------------------
# Heartbeat (a long spelling pass must never look silent)
# ---------------------------------------------------------------------------
class _Heartbeat:
    """Daemon thread that logs the Step 1B heartbeat every ``interval`` seconds."""

    def __init__(self, job_id: str, log_fn: Callable[[str], None], interval: float) -> None:
        self.job_id = job_id
        self.log_fn = log_fn
        self.interval = max(1.0, float(interval))
        self._stop = threading.Event()
        self._thread = threading.Thread(
            target=self._run, name=f"step1b-heartbeat-{job_id[:8]}", daemon=True
        )
        self._last_line = ""

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        while not self._stop.wait(self.interval):
            try:
                block = step1b(self.job_id)
                if not block.get("active"):
                    continue
                line = heartbeat_line(block, block.get("elapsed") or 0.0)
                if line == self._last_line:
                    continue
                self._last_line = line
                self.log_fn(line)
            except Exception as exc:  # noqa: BLE001 - a heartbeat must never fail a job
                logger.debug("Step 1B heartbeat failed: %s", exc)
                return


def start_heartbeat(
    job_id: str, log_fn: Callable[[str], None], interval: float = 30.0
) -> None:
    """Start the 30s Step 1B heartbeat for a job (idempotent)."""
    with _LOCK:
        if job_id in _HEARTBEATS:
            return
        beat = _Heartbeat(job_id, log_fn, interval)
        _HEARTBEATS[job_id] = beat
    beat.start()


def stop_heartbeat(job_id: str) -> None:
    """Stop the heartbeat for a job (safe when none is running)."""
    with _LOCK:
        beat = _HEARTBEATS.pop(job_id, None)
    if beat is not None:
        beat.stop()


# ---------------------------------------------------------------------------
# Disk mirror (job temp output) and builder callbacks
# ---------------------------------------------------------------------------
def _payload(job_id: str) -> Dict[str, Any]:
    """Everything that is mirrored to ``live_text.json``."""
    with _LOCK:
        state = _STORE.get(job_id) or {}
        rows = [
            dict(state.get("pages", {}).get(key, {}))
            for key in state.get("order", [])
            if key in state.get("pages", {})
        ]
        block = dict(state.get("step1b", {}))
    return {"job_id": job_id, "pages": rows, "step1b": block, "saved_at": time.time()}


def persist(job_id: str, store_dir: Optional[Path] = None) -> Optional[Path]:
    """Write the job's live text to ``<job>/live_text.json`` (best effort)."""
    target = Path(store_dir) if store_dir is not None else _STORES.get(job_id)
    if target is None:
        return None
    try:
        target.mkdir(parents=True, exist_ok=True)
        path = target / "live_text.json"
        path.write_text(json.dumps(_payload(job_id), ensure_ascii=False), encoding="utf-8")
        return path
    except OSError as exc:  # pragma: no cover - the mirror is best effort
        logger.warning("Could not write live text for job %s: %s", job_id, exc)
        return None


_last_persist: Dict[str, float] = {}


def _persist_soon(job_id: str, min_interval: float = 0.5) -> None:
    """Mirror to disk at most every ``min_interval`` seconds."""
    now = time.monotonic()
    if now - _last_persist.get(job_id, 0.0) < min_interval:
        return
    _last_persist[job_id] = now
    persist(job_id)


def load(job_id: str, store_dir: Optional[Path] = None) -> bool:
    """Load ``<job>/live_text.json`` into memory; ``True`` when it was read."""
    target = Path(store_dir) if store_dir is not None else _STORES.get(job_id)
    if target is None:
        return False
    path = Path(target) / "live_text.json"
    if not path.is_file():
        return False
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        logger.warning("Could not read live text for job %s: %s", job_id, exc)
        return False
    rows = payload.get("pages") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        return False
    with _LOCK:
        state = _job(job_id)
        for row in rows:
            if not isinstance(row, dict):
                continue
            key = _page_key(str(row.get("document") or ""), int(row.get("page") or 0))
            state["pages"][key] = dict(row)
            if key not in state["order"]:
                state["order"].append(key)
        block = payload.get("step1b")
        if isinstance(block, dict):
            state["step1b"].update(block)
            state["step1b"]["active"] = False
    return True


def callbacks(job_id: str) -> Dict[str, Callable[..., None]]:
    """The builder callbacks for one job (``on_page`` / ``on_window``)."""

    def on_page(document: str, page: int, payload: Any) -> None:
        data = payload if isinstance(payload, dict) else {}
        if data.get("cleaned"):
            # The post-Step-1B text of this page: what feeds knowledge.db.
            record_cleaned_page(
                job_id,
                document=str(document or data.get("document") or ""),
                page=int(page or data.get("page") or 0),
                text=str(data.get("text") or ""),
            )
            return
        record_page(
            job_id,
            document=str(document or data.get("document") or ""),
            page=int(page or data.get("page") or 0),
            text=data.get("text", ""),
            source=data.get("source", ""),
            confidences=data.get("confidences"),
            vlm_used=bool(data.get("vlm_used")),
            engine=str(data.get("engine") or ""),
        )

    def on_window(entry: Any) -> None:
        data = entry if isinstance(entry, dict) else {}
        record_step1b_window(
            job_id,
            original=data.get("original", ""),
            corrected=data.get("corrected", ""),
            document=str(data.get("document") or ""),
            page=int(data.get("page") or 0),
            window=int(data.get("window") or 0),
            window_total=int(data.get("window_total") or 0),
            batch=int(data.get("batch") or 0),
            batch_total=int(data.get("batch_total") or 0),
        )

    return {"on_page": on_page, "on_window": on_window}
