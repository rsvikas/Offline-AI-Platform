"""Live extracted text, the Step 1B diff, the heartbeat and the honest status copy.

Everything here is fast and deterministic: no model is loaded, no page is OCR'd
and no build is run. The endpoint tests use the live job state (and the audit /
database fallbacks) exactly as the running portal does.
"""
import json
import sqlite3
import sys
import uuid
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
FRONTEND = BACKEND.parent / "frontend"
KNOWLEDGE_DB = BACKEND.parents[1] / "tools" / "knowledge_db"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))
if str(KNOWLEDGE_DB) not in sys.path:
    sys.path.insert(0, str(KNOWLEDGE_DB))

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402
from app.services import job_store, live_text, storage, vision  # noqa: E402
from app.workers import build_worker  # noqa: E402

LONG_TEXT = "Page four of the deed: " + ("transfer of the scheduled property " * 60)


def _new_job() -> str:
    """A real, empty job (its own source/ and output/ folders)."""
    job_id = uuid.uuid4().hex
    storage.ensure_job_dirs(job_id)
    job_store.get_job_store().create(job_id)
    return job_id


def _client() -> TestClient:
    return TestClient(app)


# ---------------------------------------------------------------------------
# GET /api/jobs/{id}/text
# ---------------------------------------------------------------------------
def test_full_page_text_is_available_before_the_audit_file_exists() -> None:
    """The endpoint answers from the live state, with the FULL text."""
    job_id = _new_job()
    try:
        live_text.record_page(
            job_id, document="deed.pdf", page=4, text=LONG_TEXT,
            source="ocr", confidences=[91, 89],
        )
        assert not (storage.output_dir(job_id) / "audit_extraction.json").exists()

        response = _client().get(f"/api/jobs/{job_id}/text", params={"page": 4})
        assert response.status_code == 200
        payload = response.json()
        assert payload["text"] == LONG_TEXT            # untruncated
        assert payload["source"] == "live"
        assert payload["engine"] == "Tesseract"
        assert payload["confidence"] == 90.0
        assert payload["garbled"] == 10.0
        assert payload["chars"] == len(LONG_TEXT)
    finally:
        live_text.reset(job_id)


def test_page_text_is_never_read_from_or_written_to_the_log() -> None:
    """Page text travels in the job state; the log only carries metadata."""
    job_id = _new_job()
    try:
        store = job_store.get_job_store()
        store.append_log(job_id, "PDF deed.pdf: page 4 of 14 - starting")
        live_text.record_page(job_id, document="deed.pdf", page=4, text=LONG_TEXT,
                              source="native")
        payload = _client().get(f"/api/jobs/{job_id}/text", params={"page": 4}).json()
        assert payload["text"] == LONG_TEXT
        assert all("transfer of the scheduled property" not in line
                   for line in store.get(job_id).logs)
    finally:
        live_text.reset(job_id)


def test_the_page_list_returns_previews_only() -> None:
    job_id = _new_job()
    try:
        live_text.record_page(job_id, document="deed.pdf", page=1, text=LONG_TEXT,
                              source="ocr", confidences=[80])
        listing = _client().get(f"/api/jobs/{job_id}/text").json()
        assert listing["count"] == 1
        row = listing["pages"][0]
        assert len(row["text_preview"]) <= live_text.PREVIEW_CHARS
        assert "text" not in row and "text_full" not in row
        assert listing["available"] is True
    finally:
        live_text.reset(job_id)


def test_an_unknown_page_is_a_404() -> None:
    job_id = _new_job()
    try:
        live_text.record_page(job_id, document="deed.pdf", page=1, text="hello")
        response = _client().get(f"/api/jobs/{job_id}/text", params={"page": 99})
        assert response.status_code == 404
    finally:
        live_text.reset(job_id)


def test_completed_jobs_fall_back_to_the_audit_file_then_the_database() -> None:
    job_id = _new_job()
    try:
        output = storage.output_dir(job_id)
        (output / "audit_extraction.json").write_text(
            json.dumps([
                {"document": "deed.pdf", "unit": "page 4", "source": "ocr",
                 "raw_text": "audit page four", "cleaned_text": "audit page four cleaned"},
            ]),
            encoding="utf-8",
        )
        payload = _client().get(f"/api/jobs/{job_id}/text", params={"page": 4}).json()
        assert payload["text"] == "audit page four"
        assert payload["final_text"] == "audit page four cleaned"
        assert payload["source"] == "audit"

        (output / "audit_extraction.json").unlink()
        connection = sqlite3.connect(str(output / "knowledge.db"))
        try:
            connection.execute(
                "CREATE TABLE chunks (rowId INTEGER PRIMARY KEY, document_name TEXT, "
                "page_number INTEGER, content TEXT)"
            )
            connection.execute(
                "INSERT INTO chunks (document_name, page_number, content) VALUES (?, ?, ?)",
                ("deed.pdf", 14, "database page fourteen"),
            )
            connection.commit()
        finally:
            connection.close()
        payload = _client().get(f"/api/jobs/{job_id}/text", params={"page": 14}).json()
        assert payload["text"] == "database page fourteen"
        assert payload["source"] == "database"
    finally:
        live_text.reset(job_id)


# ---------------------------------------------------------------------------
# Step 1B diff
# ---------------------------------------------------------------------------
def test_a_step1b_window_carries_original_corrected_and_changes() -> None:
    job_id = _new_job()
    try:
        entry = live_text.record_step1b_window(
            job_id,
            original="teh applicant shall submitt the form",
            corrected="the applicant shall submit the form",
            document="deed.pdf",
            page=4,
            window=1,
            window_total=3,
            batch=1,
            batch_total=2,
        )
        assert entry["window"] == 1 and entry["window_total"] == 3
        assert entry["original"].startswith("teh applicant")
        assert entry["corrected"].startswith("the applicant")
        assert {"old": "teh", "new": "the"} in entry["changes"]
        assert {"old": "submitt", "new": "submit"} in entry["changes"]

        block = live_text.step1b(job_id)
        assert block["active"] is True
        assert block["done"] == 1
        assert block["total"] == 3
        assert block["corrections"] == len(entry["changes"])
        assert block["windows"][0]["original"] == entry["original"]
    finally:
        live_text.reset(job_id)


def test_diff_changes_covers_replace_insert_and_delete() -> None:
    assert live_text.diff_changes("a b", "a c") == [{"old": "b", "new": "c"}]
    assert live_text.diff_changes("a", "a b") == [{"old": "", "new": "b"}]
    assert live_text.diff_changes("a b", "a") == [{"old": "b", "new": ""}]
    assert live_text.diff_changes("same text", "same text") == []


def test_the_final_text_is_the_post_step1b_text() -> None:
    job_id = _new_job()
    try:
        live_text.record_page(job_id, document="deed.pdf", page=4, text="teh deed")
        live_text.record_cleaned_page(job_id, document="deed.pdf", page=4, text="the deed")
        assert live_text.final_text(job_id, page=4) == "the deed"
        payload = _client().get(f"/api/jobs/{job_id}/text", params={"page": 4}).json()
        assert payload["text"] == "teh deed"
        assert payload["final_text"] == "the deed"
    finally:
        live_text.reset(job_id)


# ---------------------------------------------------------------------------
# Heartbeat + progress
# ---------------------------------------------------------------------------
def test_the_step1b_heartbeat_line_has_the_documented_format() -> None:
    line = live_text.heartbeat_line(
        {"batch": 2, "batch_total": 4, "window": 7, "window_total": 20}, 95.4
    )
    assert line == "Step 1B still running, batch 2/4, window 7/20, elapsed 95s"
    unknown = live_text.heartbeat_line({"batch": 1}, 3)
    assert unknown == "Step 1B still running, batch 1/?, window 0/?, elapsed 3s"


def test_the_builder_batch_line_feeds_the_heartbeat() -> None:
    job_id = _new_job()
    try:
        assert live_text.observe_log(job_id, "Step 1B: window batch 2/4 (20 window(s)).")
        block = live_text.step1b(job_id)
        assert block["active"] is True
        assert (block["batch"], block["batch_total"]) == (2, 4)
        assert live_text.observe_log(
            job_id, "  deed.pdf: 14 unit(s) extracted - running Step 1B spelling cleanup"
        )
        assert live_text.step1b(job_id)["total"] == 14
        assert live_text.stage_note(job_id).startswith("Step 1B spelling")
        assert live_text.observe_log(job_id, "Step 1B spelling cleanup: applied=3 skipped=1")
        assert live_text.step1b(job_id)["active"] is False
    finally:
        live_text.reset(job_id)


def test_the_heartbeat_thread_registers_and_stops_cleanly() -> None:
    job_id = _new_job()
    try:
        live_text.start_heartbeat(job_id, lambda _line: None, interval=30.0)
        live_text.start_heartbeat(job_id, lambda _line: None, interval=30.0)  # idempotent
        live_text.stop_heartbeat(job_id)
        live_text.stop_heartbeat(job_id)                                     # safe twice
    finally:
        live_text.reset(job_id)


def test_the_progress_bar_advances_with_pages_and_batches() -> None:
    tracker = build_worker._ProgressTracker(total_files=1)
    assert build_worker._ingestion_progress(
        tracker, 0.0
    ) == build_worker.INGESTION_PROGRESS_START
    assert build_worker._ingestion_progress(tracker, 0.5) == 67
    assert build_worker._ingestion_progress(
        tracker, 1.0
    ) == build_worker.INGESTION_PROGRESS_END
    tracker.observe("File 1 of 1: deed.pdf - page 7 of 14 - OCR")
    assert build_worker._ingestion_progress(tracker, None) == 67


# ---------------------------------------------------------------------------
# TIME LEFT copy + the vision status
# ---------------------------------------------------------------------------
def test_time_left_never_claims_the_build_is_almost_done() -> None:
    script = (FRONTEND / "app.js").read_text(encoding="utf-8")
    for phrase in ("Almost done", "Finishing up", "Almost there"):
        assert phrase not in script, phrase
    # The honest answers: a measured estimate, else "Calculating…".
    assert 'remainingTime.textContent = "Calculating…"' in script
    assert '"About " + formatDuration(measured.seconds) + " left"' in script
    # Step 1B has no page pace, so it never produces a page-based estimate.
    assert "if (isStep1bActive(job)) return null;" in script
    assert 'estimateHeadline.textContent = "Calculating…"' in script


def test_vision_copy_appears_only_when_the_backend_reports_it_active() -> None:
    script = (FRONTEND / "app.js").read_text(encoding="utf-8")
    assert 'if (status && status.active) return "Vision reader (VLM/AI OCR)";' in script
    assert 'return "Tesseract on this computer\'s CPU";' in script
    # The engine sentence comes from the job status, not from the log text.
    assert "job.vision && job.vision.active" in script
    assert "paddleocr" not in script.lower()

    vision.reset()
    status = vision.status()
    assert status["active"] is False
    assert status["label"] == "Tesseract"
    assert vision.engine_for("ocr") == "Tesseract"
    assert vision.engine_for("native") == "Native text"
    # A page flagged vlm_used is still Tesseract while the reader is off.
    assert vision.engine_for("ocr", vlm_used=True) == "Tesseract"


def test_the_live_panel_and_the_review_view_exist_in_the_markup() -> None:
    index = (FRONTEND / "index.html").read_text(encoding="utf-8")
    for element in (
        "liveTextPanel", "liveTextSearch", "liveTextPages",
        "step1bBlock", "step1bRows", "reviewTextViewBtn", "reviewTextBlock",
        "reviewTextSearch", "reviewTextBody",
    ):
        assert 'id="%s"' % element in index, element
    # The panel lives in the Build Status step, below the logs.
    tab3 = index.split('id="tab3"')[1].split('id="tabTechnical"')[0]
    assert 'id="liveTextPanel"' in tab3
    assert tab3.index('id="logsDrawer"') < tab3.index('id="liveTextPanel"')


# ---------------------------------------------------------------------------
# The builder hooks really emit (extractor page sink + Step 1B window observer)
# ---------------------------------------------------------------------------
def test_the_extractor_page_sink_reports_a_page_without_changing_a_build() -> None:
    from extractors import base

    seen = []
    base.set_page_sink(lambda document, page, payload: seen.append((document, page, payload)))
    try:
        base.emit_page("deed.pdf", 4, {"text": "page four", "source": "ocr"})
    finally:
        base.set_page_sink(None)
    assert seen == [("deed.pdf", 4, {"text": "page four", "source": "ocr"})]

    # With no sink installed the extractor behaves exactly as before.
    base.emit_page("deed.pdf", 5, {"text": "ignored"})
    assert len(seen) == 1


def test_the_spelling_cleaner_reports_each_corrected_window() -> None:
    """A real Step 1B pass hands every correction to the diff observer."""
    from extractors import spelling
    from extractors.base import ExtractedUnit

    class _Backend:
        label = "local"
        model = "enrichment.gguf"

        def complete(self, system, user, max_tokens):
            llm = spelling.load_llm_module()
            return llm.Completion(status=llm.STATUS_OK, text="The applicant shall submit the form.")

    windows = []
    cleaner = spelling.SpellingCleaner(backend=_Backend(), on_window=windows.append)
    unit = ExtractedUnit(
        unit="page 4", page=4, source="ocr",
        raw_text="The applicant shall submitt the form.",
        text="The applicant shall submitt the form.", confidences=(30.0,),
    )
    results = cleaner.clean([unit], "deed.pdf")

    assert results[0].status == spelling.STATUS_APPLIED
    assert windows, "a corrected window must reach the Step 1B diff observer"
    entry = windows[0]
    assert entry["original"].endswith("submitt the form.")
    assert entry["corrected"].endswith("submit the form.")
    assert entry["document"] == "deed.pdf" and entry["page"] == 4
    assert entry["window"] == 1 and entry["window_total"] == 1
