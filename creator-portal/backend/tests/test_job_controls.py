"""Job controls: cancel, startup recovery, rich progress and the LLM retry.

Drives the public API through FastAPI's ``TestClient`` against the same hermetic
stub builder the other end-to-end tests use, so no heavy dependency is loaded:

* the review pause / continue-build resume path;
* ``POST /api/jobs/{id}/retry-llm`` (a paused job resumes and the retry endpoint
  then refuses a second attempt);
* ``POST /api/jobs/{id}/cancel`` (the job is parked as ``cancelled``, review and
  continue-build are refused afterwards);
* startup recovery (a persisted ``running`` job becomes ``cancelled`` with the
  ``"Cancelled - backend restarted"`` reason);
* the rich progress tracker that turns the builder's log lines into
  ``file_name`` / ``page_done`` / ``step_detail`` / ETA.

Run with:  python tests/test_job_controls.py
"""
from __future__ import annotations

import io
import os
import sys
import tempfile
import time
import uuid
from pathlib import Path

# Isolate the run in a temporary WORK_DIR and point ingestion at the hermetic stub
# builder *before* the app (and therefore ``app.config.settings``) loads. Under
# pytest ``tests/conftest.py`` already did this; the setdefaults keep the script
# form (``python tests/test_job_controls.py``) working too.
_TMP = os.environ.get("WORK_DIR") or tempfile.mkdtemp(prefix="job-controls-")
os.environ["WORK_DIR"] = _TMP
_STUB_BUILDER = Path(__file__).resolve().parent / "_stub_builder.py"
os.environ.setdefault("STUB_RECORD_FILE", str(Path(_TMP) / "stub_args.jsonl"))
os.environ.setdefault(
    "INGESTION_COMMAND",
    f'"{sys.executable}" "{_STUB_BUILDER}" '
    f'--source-dir "{{source_dir}}" --output-dir "{{output_dir}}"',
)

BACKEND = Path(__file__).resolve().parents[1]
REPO = BACKEND.parents[1]
FRONTEND = REPO / "creator-portal" / "frontend"
sys.path.insert(0, str(BACKEND))

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402
from app.models.schemas import JobStatus, JobStep  # noqa: E402
from app.services import db_jsons, storage  # noqa: E402
from app.services.job_store import (  # noqa: E402
    CANCELLED_ON_RESTART_REASON,
    JobStore,
    get_job_store,
)
from app.workers import build_worker  # noqa: E402


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def _submit(client, *, review: bool = True, name: str = "Controls Pack") -> str:
    """POST a one-file job through the API; returns the job id."""
    created = client.post(
        "/api/jobs",
        files=[("files", ("handbook.txt", io.BytesIO(b"hello world"), "text/plain"))],
        data={"display_name": name, "review_before_build": "true" if review else "false"},
    )
    assert created.status_code == 202, created.text
    return created.json()["job_id"]


def _wait_for(client, job_id: str, *, step=None, terminal: bool = False, timeout: float = 30.0):
    """Poll a job until ``step`` matches, it is terminal, or the timeout hits."""
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        response = client.get(f"/api/jobs/{job_id}")
        assert response.status_code == 200, response.text
        last = response.json()
        if terminal and last["status"] in {"completed", "failed", "cancelled"}:
            return last
        if step is not None and last["step"] == step:
            return last
        if last["status"] in {"failed", "cancelled"}:
            return last
        time.sleep(0.05)
    raise AssertionError(f"Job {job_id} did not reach {step or 'a terminal state'}: {last}")


# ---------------------------------------------------------------------------
# 1. Review pause -> continue-build resume
# ---------------------------------------------------------------------------
def test_review_pause_then_continue_build() -> None:
    with TestClient(app) as client:
        job_id = _submit(client)
        paused = _wait_for(client, job_id, step=JobStep.AWAITING_REVIEW.value)

        # Paused for review: the step is the pause, and the payload reports the
        # build mode so the UI can show "Waiting for review" instead of "running".
        assert paused["step"] == JobStep.AWAITING_REVIEW.value
        assert paused["status"] == JobStatus.RUNNING.value
        assert paused["progress"] == 75, paused
        assert paused["cancelled"] is False, paused
        assert client.get(f"/api/jobs/{job_id}/review").json()["editable"] is True

        resumed = client.post(f"/api/jobs/{job_id}/continue-build")
        assert resumed.status_code == 202, resumed.text
        assert resumed.json()["status"] == JobStatus.RUNNING.value

        done = _wait_for(client, job_id, terminal=True)
        assert done["status"] == JobStatus.COMPLETED.value, done
        assert done["step"] == JobStep.COMPLETED.value, done


# ---------------------------------------------------------------------------
# 2. POST /api/jobs/{id}/retry-llm
# ---------------------------------------------------------------------------
def test_retry_llm_resumes_only_the_failed_checks(monkeypatch) -> None:
    with TestClient(app) as client:
        job_id = _submit(client)
        _wait_for(client, job_id, step=JobStep.AWAITING_REVIEW.value)

        # Put the job back into the model-retry pause with a retry payload, exactly
        # as the worker's _pause_for_llm_retry leaves it.
        store = get_job_store()
        store.update(
            job_id,
            status=JobStatus.RUNNING.value,
            step=JobStep.AWAITING_LLM_RETRY.value,
            error="The local model did not answer.",
        )
        monkeypatch.setattr(db_jsons, "read_retry_payload", lambda output: {"message": "retry"})
        calls: list = []
        monkeypatch.setattr(
            db_jsons,
            "retry_failed_batches",
            lambda output, config: (calls.append(True), {"status": "ok", "grounding": {}})[1],
        )

        retried = client.post(f"/api/jobs/{job_id}/retry-llm")
        assert retried.status_code == 202, retried.text
        assert retried.json()["status"] == JobStatus.RUNNING.value

        # The retry cleared the pause and parked the job back at review.
        after = _wait_for(client, job_id, step=JobStep.AWAITING_REVIEW.value)
        assert after["error"] is None, after
        assert calls == [True], calls

        # A second retry is refused: the job is not awaiting a retry any more.
        again = client.post(f"/api/jobs/{job_id}/retry-llm")
        assert again.status_code == 409, again.text

        # ... and so is retrying an unknown job.
        assert client.post("/api/jobs/does-not-exist/retry-llm").status_code == 404


# ---------------------------------------------------------------------------
# 3. POST /api/jobs/{id}/cancel
# ---------------------------------------------------------------------------
def test_cancel_parks_the_job_and_is_refused_once_terminal() -> None:
    with TestClient(app) as client:
        job_id = _submit(client)
        _wait_for(client, job_id, step=JobStep.AWAITING_REVIEW.value)

        cancelled = client.post(f"/api/jobs/{job_id}/cancel")
        assert cancelled.status_code == 200, cancelled.text
        payload = cancelled.json()
        assert payload["status"] == JobStatus.CANCELLED.value, payload
        assert payload["step"] == JobStep.CANCELLED.value, payload
        assert payload["cancelled"] is True, payload
        assert "cancel" in (payload["error"] or "").lower(), payload

        # The status endpoint agrees, and the job is no longer editable/resumable.
        status = client.get(f"/api/jobs/{job_id}").json()
        assert status["status"] == JobStatus.CANCELLED.value, status
        assert status["cancelled"] is True, status
        put = client.put(f"/api/jobs/{job_id}/review", json={"manifest": {"a": 1}})
        assert put.status_code == 409, put.text
        assert client.post(f"/api/jobs/{job_id}/continue-build").status_code == 409

        # A cancelled job cannot be cancelled again, and unknown jobs are 404.
        assert client.post(f"/api/jobs/{job_id}/cancel").status_code == 409
        assert client.post("/api/jobs/does-not-exist/cancel").status_code == 404


def test_cancel_after_completion_is_a_conflict() -> None:
    with TestClient(app) as client:
        job_id = _submit(client, review=False)
        done = _wait_for(client, job_id, terminal=True)
        assert done["status"] == JobStatus.COMPLETED.value, done
        assert client.post(f"/api/jobs/{job_id}/cancel").status_code == 409


# ---------------------------------------------------------------------------
# 4. Startup recovery
# ---------------------------------------------------------------------------
def test_recover_running_jobs_cancels_interrupted_jobs() -> None:
    """A persisted ``running`` job becomes ``cancelled`` when the backend restarts."""
    running_id = f"recover-{uuid.uuid4().hex[:8]}"
    storage.ensure_job_dirs(running_id)
    store = JobStore()
    store.create(running_id, source_files=["handbook.txt"])
    store.update(
        running_id,
        status=JobStatus.RUNNING.value,
        step=JobStep.INGESTING_DOCUMENTS.value,
        progress=60,
    )

    # A brand-new store (as created after a restart) reads the persisted state...
    fresh = JobStore()
    assert fresh.get(running_id).status == JobStatus.RUNNING.value

    recovered = fresh.recover_running_jobs()
    assert running_id in recovered, recovered

    after = fresh.get(running_id)
    assert after.status == JobStatus.CANCELLED.value, after
    assert after.step == JobStep.CANCELLED.value, after
    assert after.cancelled is True, after
    assert after.error == CANCELLED_ON_RESTART_REASON, after

    # A finished job is left exactly as it was.
    done_id = f"done-{uuid.uuid4().hex[:8]}"
    storage.ensure_job_dirs(done_id)
    fresh.create(done_id)
    fresh.update(done_id, status=JobStatus.COMPLETED.value, step=JobStep.COMPLETED.value)
    assert done_id not in fresh.recover_running_jobs()


# ---------------------------------------------------------------------------
# 5. Rich progress
# ---------------------------------------------------------------------------
def test_progress_tracker_derives_pages_steps_and_eta() -> None:
    tracker = build_worker._ProgressTracker(total_files=3)
    changed = tracker.observe("File 2 of 3: chat_about_model_in_my_pc.pdf - page 45 of 104 - OCR")
    assert changed is True

    snapshot = tracker.snapshot()
    assert snapshot["file_index"] == 2 and snapshot["total_files"] == 3
    assert snapshot["file_name"] == "chat_about_model_in_my_pc.pdf"
    assert snapshot["page_done"] == 45 and snapshot["page_total"] == 104
    assert snapshot["step_detail"] == "OCR"
    assert snapshot["elapsed_seconds"] >= 0
    # With pages remaining, an ETA and a positive rate are reported.
    assert snapshot["pages_per_second"] is None or snapshot["pages_per_second"] > 0
    assert snapshot["eta_seconds"] is None or snapshot["eta_seconds"] > 0

    # The OCR toolchain banner is informational and must not set the step.
    assert tracker.observe("OCR toolchain: tesseract=missing poppler=missing") is False

    # A line with nothing to parse leaves the tracker untouched.
    assert tracker.observe("Document ingestion completed successfully.") is False


def test_status_payload_exposes_the_rich_progress_fields() -> None:
    with TestClient(app) as client:
        job_id = _submit(client)
        _wait_for(client, job_id, step=JobStep.AWAITING_REVIEW.value)
        payload = client.get(f"/api/jobs/{job_id}").json()
        for key in (
            "file_name",
            "file_index",
            "total_files",
            "page_done",
            "page_total",
            "step_detail",
            "elapsed_seconds",
            "pages_per_second",
            "eta_seconds",
            "cancelled",
        ):
            assert key in payload, key
        assert payload["total_files"] == 1, payload


# ---------------------------------------------------------------------------
# 6. Frontend wiring (static: no browser needed)
# ---------------------------------------------------------------------------
def test_frontend_wires_progress_cancel_and_plain_language_form() -> None:
    """The page shows plain-language progress only; the raw JSON views are gone."""
    index = (FRONTEND / "index.html").read_text(encoding="utf-8")
    script = (FRONTEND / "app.js").read_text(encoding="utf-8")

    # The layman view: a plain-word step line, and no raw JSON by default.
    assert 'id="laymanStatus"' in index
    assert 'id="progressDetail"' in index
    assert "LAYMAN_STEPS" in script and "Step 1 of 4" in script

    # Raw progress logs sit behind a small "View logs" button next to the status
    # badge, in a drawer that stays hidden until it is clicked.
    assert 'id="statusBadge"' in index
    assert 'id="viewLogsBtn"' in index
    assert 'aria-expanded="false" aria-controls="logsDrawer"' in index
    assert 'id="logsDrawer"' in index
    assert 'id="logs"' in index
    assert "setLogsVisible" in script

    # "View logs" + "Copy logs" never need Developer Mode: the clipboard call and
    # its legacy fallback, and the untruncated textContent render, stay intact.
    assert 'id="copyLogsBtn"' in index
    assert "copyToClipboard" in script
    assert "legacyCopy" in script
    assert 'document.execCommand("copy")' in script
    assert "logsBox.textContent = text" in script
    assert "currentLogText = text" in script

    # No raw manifest JSON editor by default; the old technical ids stay gone.
    assert 'id="reviewManifest"' not in index
    for gone in (
        "manifestPreview",
        "technicalToggleBtn", "yourContentTab", "candidatesList", "bodyTermsList",
        "showManifestFileBtn", "showAliasesFileBtn", "copyManifestBtn",
    ):
        assert gone not in index, gone
        assert gone not in script, gone

    # The "App Details" step: plain-language fields, in order.
    assert "App Details" in index
    for field_id in (
        "fieldAppName", "fieldAbout", "fieldAnswerStyle", "fieldRole",
        "fieldRules", "fieldCommonTerms", "fieldAbbreviations",
    ):
        assert 'id="%s"' % field_id in index, field_id
    # Each field offers a "Suggested from documents" value with an Approve action,
    # and a creator entry is never overwritten.
    assert "Suggested from documents" in script
    assert "approveSuggestion" in script
    assert "if (!input.value.trim()) input.value = value;" in script
    # Placeholders stay domain-neutral: generic examples only.
    assert 'placeholder="photo = picture"' in index
    assert 'placeholder="ID = Identity Document"' in index
    for forbidden in ("BBMP", "Bruhat", "medical", "Medical", "legal", "billing"):
        assert forbidden not in index, forbidden

    # Step 1: upload + Clear All + Continue (two buttons only).
    tab1 = index.split('id="tab1"')[1].split("</section>")[0]
    assert tab1.count("<button") == 2, tab1
    assert 'id="continueBtn"' in tab1 and 'id="clearAllBtn"' in tab1
    assert "Clear All" in tab1
    assert 'id="fileList"' in tab1 and 'id="uploadValidation"' in tab1

    # Step 2 has exactly two buttons: Back and Build App.
    tab2 = index.split('id="tab2"')[1].split("</section>")[0]
    assert tab2.count("<button") == 2, tab2
    assert 'id="backToUploadBtn"' in tab2 and 'id="submitBtn"' in tab2
    assert "Build App" in tab2
    assert "Cancel" not in tab2
    assert "Skip" not in tab2
    assert 'id="skipBtn"' not in index

    # Cancel Job lives in step 3 only, and nowhere else.
    assert index.count('id="cancelJobBtn"') == 1
    assert 'id="cancelJobBtn"' in index.split('id="tab3"')[1]
    assert "Cancel Job" in index
    assert "Cancel / End job" not in index
    assert '"/cancel"' in script

    # A paused job is never shown as RUNNING.
    assert "Waiting for review" in script
    assert "PAUSED_STEP_LABELS" in script

    # The live clock and the model retry.
    assert 'id="liveIndicator"' in index and 'id="lastUpdated"' in index
    assert "LIVE_CLOCK_INTERVAL_MS = 1000" in script
    assert "startLiveClock" in script
    assert 'id="retryJobBtn"' in index

    # 10-second silent health polling: no health pill is rebuilt in the top bar.
    assert "HEALTH_POLL_INTERVAL_MS = 10000" in script
    assert "checkHealth({ silent: true })" in script

    # The loose controls are gone for good.
    for gone in (
        "reloadReviewBtn", "llmRetryBox", "retryLlmBtn", "saveBuildBtn",
        "recheckBtn", "checkStatusBtn", "saveApi", "resetBtn", "resumeBtn",
    ):
        assert gone not in index, gone
        assert gone not in script, gone


def test_frontend_is_a_button_driven_wizard_with_a_gated_technical_tab() -> None:
    """Three steps reached by buttons only, plus a Developer-Mode-only step."""
    index = (FRONTEND / "index.html").read_text(encoding="utf-8")
    script = (FRONTEND / "app.js").read_text(encoding="utf-8")

    # The three steps, in order.
    for label in ("1. Upload Documents", "2. App Details", "3. Build Status"):
        assert label in index, label
    assert "Technical Details" in index

    # Every tab header starts disabled: a step is reached through buttons only.
    for header in ("tabHeader1", "tabHeader2", "tabHeader3", "tabHeaderTechnical"):
        tag = index.split('id="%s"' % header)[1].split(">")[0]
        assert "disabled" in tag, header
        assert 'aria-disabled="true"' in tag, header
    # Steps 1-3 never get a click listener at all; the Technical header has
    # exactly one, and app.js gates it on Developer Mode.
    for header in ("tabHeader1", "tabHeader2", "tabHeader3"):
        assert header + ".addEventListener" not in script, header
    assert 'technicalTabHeader.addEventListener("click"' in script
    assert "TAB_HEADERS" in script

    # The minimal top bar: app name, version, date updated and a Profile menu.
    assert "Creator Knowledge-Pack Studio" in index
    assert 'id="appVersion"' in index and 'id="appUpdated"' in index
    assert 'id="healthBadge"' not in index        # no server health / status pill
    assert "healthBadge" not in script
    assert 'id="profileBtn"' in index
    assert "Recent Jobs" in index and "Settings" in index
    assert "Logout" not in index

    # Recent Jobs: the five required columns, plus the build history.
    for column in ("Job Name", "Build Date", "Status", "View Details", "Download APK"):
        assert column in index, column
    assert "Build History / Download Previous APKs" in index
    assert "renderBuildHistory" in script
    assert "renderRecentJobsTable" in script

    # Settings → Developer Mode: default OFF, confirmed before it turns ON, and
    # the Technical Details step exists only while it is ON.
    assert 'id="devModeToggle"' in index
    assert "Developer Mode" in index
    assert "let developerMode = false" in script
    assert 'DEV_MODE_CONFIRM = "Are you sure you want to enable Developer Mode?"' in script
    assert "window.confirm(DEV_MODE_CONFIRM)" in script
    assert "applyDeveloperMode" in script
    assert 'tabId === "tabTechnical" && !developerMode' in script
    # The gated step is opened/closed with buttons only, never a header click.
    technical_btn = index.split('id="openTechnicalBtn"')[1].split(">")[0]
    assert "hidden" in technical_btn
    assert 'id="backFromTechnicalBtn"' in index
    assert "openTechnicalBtn.hidden = !developerMode" in script
    assert 'openTechnicalBtn.addEventListener("click", () => showTab("tabTechnical"))' in script

    # The review pause: four plain-language fields, Edit/Save/Approve, no Reject.
    for field_id in ("reviewRole", "reviewRules", "reviewSynonyms", "reviewAliases"):
        assert 'id="%s"' % field_id in index, field_id
    assert "Approve &amp; Continue" in index
    assert "Compare with Original" in index
    assert 'id="editReviewBtn"' in index and 'id="saveReviewBtn"' in index
    assert "Reject" not in index and "Reject" not in script
    # Raw JSON view/edit is a Developer Mode extra only.
    assert 'id="reviewRawJson"' in index and 'id="rawManifestJson"' in index
    assert 'id="rawAliasesJson"' in index
    assert 'id="saveRawJsonBtn"' in index

    # Post-cancel / post-fail: Back plus Rebuild App, and a rebuild stops the old
    # job first so two jobs never overlap.
    assert 'id="backFromStatusBtn"' in index
    assert 'id="rebuildBtn"' in index and "Rebuild App" in index
    assert "renderStatusNav" in script
    assert "async function rebuildNow()" in script
    assert "await requestCancel(currentJob.job_id)" in script
    assert "backFromStatusBtn.disabled = active" in script


def test_frontend_modal_manager_never_stacks_two_overlays() -> None:
    """Only one Profile modal can be open, and each control closes just its own."""
    index = (FRONTEND / "index.html").read_text(encoding="utf-8")
    script = (FRONTEND / "app.js").read_text(encoding="utf-8")
    css = (FRONTEND / "styles.css").read_text(encoding="utf-8")

    # 1. Both overlays start closed in the markup itself: the boolean `hidden`
    #    attribute plus an inline display:none, so nothing can stack before
    #    app.js has even run.
    for modal_id in ("recentJobsModal", "settingsModal"):
        tag = index.split('id="%s"' % modal_id)[1].split(">")[0]
        assert "hidden style=" in tag, modal_id
        assert 'style="display: none"' in tag, modal_id

    # 2. No modal is auto-opened on load: init() closes them all instead.
    init_body = script.split("async function init()")[1].split("\n}\n")[0]
    assert "closeAllModals()" in init_body
    assert "openModal(" not in init_body

    # 3. The stylesheet closes a modal by default; only .open shows it. `hidden`
    #    stays a hard guard (!important), because a plain `.modal { display:grid }`
    #    would override the browser's own [hidden] rule - the original bug.
    assert ".modal.open { display: grid; }" in css
    assert ".modal[hidden] { display: none !important; }" in css
    modal_rule = css.split(".modal {")[1].split("}")[0]
    assert "position: fixed" in modal_rule            # the real base rule
    assert "display: none" in modal_rule
    assert "display: grid" not in modal_rule
    # Safety net: Settings paints above Recent Jobs.
    assert "#recentJobsModal { z-index: 40; }" in css
    assert "#settingsModal { z-index: 50; }" in css

    # 4. One modal manager: openModal() closes EVERY modal before it shows the
    #    requested one, so two display:grid overlays cannot coexist.
    assert "const MODALS = {" in script
    assert "function openModal(name)" in script
    assert "function closeAllModals()" in script
    assert "function isModalOpen(modal)" in script
    assert "function setModalOpen" not in script      # the old shared helper is gone
    open_body = script.split("function openModal(name)")[1].split("\n}\n")[0]
    assert "closeAllModals()" in open_body
    assert open_body.index("closeAllModals()") < open_body.index(
        'modal.style.display = "grid"'
    )
    close_body = script.split("function closeModal(nameOrElement)")[1].split("\n}\n")[0]
    assert 'modal.classList.remove("open")' in close_body
    assert "modal.hidden = true" in close_body
    assert 'modal.style.display = "none"' in close_body

    # 5. Opening one from the Profile menu closes the other and the menu itself.
    recent_handler = script.split("recentJobsMenuBtn.addEventListener")[1].split("});")[0]
    assert 'openModal("recentJobs")' in recent_handler
    assert "setProfileMenuOpen(false)" in recent_handler
    settings_handler = script.split("settingsMenuBtn.addEventListener")[1].split("});")[0]
    assert 'openModal("settings")' in settings_handler
    assert "setProfileMenuOpen(false)" in settings_handler

    # 6. Each Close button has its OWN handler that closes only its own modal.
    recent_close = script.split("recentJobsModalClose.addEventListener")[1].split("});")[0]
    assert 'closeModal("recentJobsModal")' in recent_close
    assert "settingsModal" not in recent_close
    settings_close = script.split("settingsModalClose.addEventListener")[1].split("});")[0]
    assert 'closeModal("settingsModal")' in settings_close
    assert "recentJobsModal" not in settings_close

    # 7. Esc closes the modal that is open (and never touches a running job).
    esc_handler = script.split('event.key !== "Escape"')[1].split("});")[0]
    assert "openModalName()" in esc_handler
    assert "closeModal(open)" in esc_handler

    # 8. A click on the dark backdrop closes only that modal; a click inside the
    #    card bubbles up with event.target on an inner node and is ignored.
    assert "event.target !== modal" in script
    assert "a click inside .modal-card is ignored" in script
    assert 'class="modal-card"' in index


def test_frontend_profile_dropdown_starts_closed_and_opens_on_click() -> None:
    """The Profile menu is hidden on load and only the Profile button opens it."""
    index = (FRONTEND / "index.html").read_text(encoding="utf-8")
    script = (FRONTEND / "app.js").read_text(encoding="utf-8")
    css = (FRONTEND / "styles.css").read_text(encoding="utf-8")

    # 1. Markup: the dropdown is closed before any JavaScript runs, and the
    #    Profile button reports the collapsed state.
    menu_tag = index.split('id="profileMenu"')[1].split(">")[0]
    assert "hidden style=" in menu_tag
    assert 'aria-hidden="true"' in menu_tag
    assert 'style="display: none"' in menu_tag
    button_tag = index.split('id="profileBtn"')[1].split(">")[0]
    assert 'aria-expanded="false"' in button_tag
    assert 'aria-controls="profileMenu"' in button_tag

    # 2. CSS: closed by default, only .open shows it, and [hidden] always wins
    #    (an author `display: flex` used to override the browser's own rule and
    #    left the dropdown open on load).
    menu_rule = css.split(".profile-menu {")[1].split("}")[0]
    assert "position: absolute" in menu_rule          # the real base rule
    assert "display: none" in menu_rule
    assert "display: flex" not in menu_rule
    assert ".profile-menu.open { display: flex; }" in css
    assert ".profile-menu[hidden] { display: none !important; }" in css

    # 3. One toggle helper keeps hidden / class / aria / inline style in step.
    assert "function setProfileMenuOpen(open)" in script
    assert "function isProfileMenuOpen()" in script
    toggle_body = script.split("function setProfileMenuOpen(open)")[1].split("\n}\n")[0]
    assert "profileMenu.hidden = !visible" in toggle_body
    assert 'profileMenu.classList.toggle("open", visible)' in toggle_body
    assert 'profileMenu.style.display = visible ? "flex" : "none"' in toggle_body
    assert 'profileBtn.setAttribute("aria-expanded"' in toggle_body

    # 4. init() closes it, so the page never loads with the menu open.
    init_body = script.split("async function init()")[1].split("\n}\n")[0]
    assert "setProfileMenuOpen(false)" in init_body
    assert "setProfileMenuOpen(true)" not in init_body
    # The single-modal fix stays intact: no modal is opened on load.
    assert "closeAllModals()" in init_body
    assert "openModal(" not in init_body

    # 5. Only the Profile button opens it; an outside click, Esc and choosing an
    #    item close it again.
    button_handler = script.split("profileBtn.addEventListener")[1].split("});")[0]
    assert "setProfileMenuOpen(!isProfileMenuOpen())" in button_handler
    outside = script.split(
        "A click anywhere else closes the Profile dropdown"
    )[1].split("});")[0]
    assert "setProfileMenuOpen(false)" in outside
    esc_handler = script.split('event.key !== "Escape"')[1].split("});")[0]
    assert "setProfileMenuOpen(false)" in esc_handler
    for handler in ("recentJobsMenuBtn.addEventListener", "settingsMenuBtn.addEventListener"):
        body = script.split(handler)[1].split("});")[0]
        assert "setProfileMenuOpen(false)" in body, handler


def test_tab3_shows_one_status_line_and_buttons_only_below_it() -> None:
    """Step 3 has ONE status line at the top; the bottom row is buttons only."""
    index = (FRONTEND / "index.html").read_text(encoding="utf-8")
    script = (FRONTEND / "app.js").read_text(encoding="utf-8")

    tab3 = index.split('id="tab3"')[1].split('id="tabTechnical"')[0]

    # 1. The single status lives at the top of the card: the headline plus the
    #    live stage / elapsed / remaining clock.
    assert tab3.count('id="laymanStatus"') == 1
    assert tab3.count('id="statusActivity"') == 1
    assert 'id="elapsedTime"' in tab3 and 'id="remainingTime"' in tab3
    assert 'id="statusBadge"' in tab3

    # 2. The bottom status text is gone - from the markup AND from the script.
    assert 'id="buildNotice"' not in index
    assert "buildNotice" not in script
    assert "setBuildNotice" not in script
    for gone in (
        "Sent \u2014", "Sent -",
        "as this computer is free", "will start as soon as",
        "Waiting for previous build",
    ):
        assert gone not in index, gone
        assert gone not in script, gone

    # 3. The bottom row keeps every button and no status text after it.
    tail = tab3.split('id="backFromStatusBtn"')[1]
    assert "<p" not in tail, tail
    for button_id in ("viewLogsBtn", "copyLogsBtn", "cancelJobBtn",
                      "backFromStatusBtn", "rebuildBtn"):
        assert 'id="%s"' % button_id in tab3, button_id

    # 4. One build at a time: there is no queue, and a second build is blocked.
    assert "A build is running" in script
    assert "wait for it to finish" in script
    assert "startingBuild = true" in script


def test_frontend_elapsed_clock_is_anchored_once_per_job() -> None:
    """Elapsed time is anchored once per job from the backend start and never reset."""
    index = (FRONTEND / "index.html").read_text(encoding="utf-8")
    script = (FRONTEND / "app.js").read_text(encoding="utf-8")

    # One anchor per job: the job id is remembered and never re-anchored.
    assert "let clockJobId = null" in script
    assert "let clockStartedMs = 0" in script
    assert "function anchorJobClock(job)" in script
    assert "if (job.job_id === clockJobId) return;" in script
    assert "clockJobId = job.job_id;" in script

    # The backend start time wins; created_at / measured elapsed are fallbacks.
    assert "function jobStartMs(job)" in script
    assert "[job.started_at, job.created_at]" in script
    assert "job.elapsed_seconds" in script

    # One 1-second tick computes the whole seconds, never negative.
    assert "LIVE_CLOCK_INTERVAL_MS = 1000" in script
    assert "Math.max(0, Math.floor((Date.now() - clockStartedMs) / 1000))" in script
    assert "setInterval(tickLiveClock, LIVE_CLOCK_INTERVAL_MS)" in script
    assert script.count("setInterval(") == 2      # the clock + the health poll only

    # renderJob anchors the clock before it renders the timers.
    render_body = script.split("function renderJob(job)")[1].split("\n}\n")[0]
    assert "anchorJobClock(job);" in render_body
    assert render_body.index("anchorJobClock(job);") < render_body.index("renderTiming(job);")

    # The two timers still exist in step 3.
    tab3 = index.split('id="tab3"')[1].split('id="tabTechnical"')[0]
    assert 'id="elapsedTime"' in tab3 and 'id="remainingTime"' in tab3


def test_frontend_tab2_shows_facts_only_and_no_time_estimate() -> None:
    """Step 2 lists documents / size / page count - and never a time estimate."""
    index = (FRONTEND / "index.html").read_text(encoding="utf-8")
    script = (FRONTEND / "app.js").read_text(encoding="utf-8")
    tab2 = index.split('id="tab2"')[1].split('id="tab3"')[0]

    # The facts block is in step 2 and is fed from real values only.
    assert 'id="detailsFacts"' in tab2
    for fact_id in ("factFileCount", "factFileSize", "factPageCount"):
        assert 'id="%s"' % fact_id in tab2, fact_id
    assert "function renderDetailsFacts()" in script
    assert "function formatFileSize(bytes)" in script
    # The page count comes from document metadata, never from a guess.
    assert "function knownPageCount()" in script
    assert "documentsCache.pages[file.name]" in script
    assert "Pages: not known yet" in script

    # No estimate, no timeline, no "estimated ... min" anywhere in step 2.
    assert 'id="estimateBox"' not in tab2
    assert 'id="estimateHeadline"' not in tab2
    assert "estimate" not in tab2.lower()
    assert "estimated " not in script.lower()     # the invented wording is gone
    assert "min left" not in tab2.lower()


def test_frontend_tab3_estimate_waits_for_measured_pages() -> None:
    """Step 3 shows 'Starting...' until real page timings exist, then the measured one."""
    index = (FRONTEND / "index.html").read_text(encoding="utf-8")
    script = (FRONTEND / "app.js").read_text(encoding="utf-8")

    # The estimate box lives in step 3 only.
    assert index.count('id="estimateBox"') == 1
    assert 'id="estimateBox"' in index.split('id="tab3"')[1]
    assert 'id="estimateBox"' not in index.split('id="tab2"')[1].split('id="tab3"')[0]

    # Nothing is invented: no upfront constants, no file-size guesses.
    for gone in ("ESTIMATE_OVERHEAD_SECONDS", "ESTIMATE_SECONDS_PER_FILE",
                 "ESTIMATE_SECONDS_PER_MB", "ESTIMATE_SECONDS_PER_PAGE",
                 "ESTIMATE_MAX_SECONDS", "estimateFromFiles", "estimateFromJob"):
        assert gone not in script, gone

    # At least two finished pages are needed before a pace exists.
    assert "MIN_MEASURED_PAGES = 2" in script
    assert "if (done < MIN_MEASURED_PAGES) return null;" in script
    # The pace is measured from real numbers the backend reports.
    assert "function measuredSecondsPerPage(job)" in script
    assert "1 / rate" in script and "job.pages_per_second" in script
    assert "measured / done" in script
    # Remaining = measured sec/page x pages left, clamped at 0.
    assert "function measuredRemaining(job)" in script
    assert "const left = Math.max(0, total - done);" in script
    assert "seconds: Math.max(0, perPage * left)," in script
    # Before that: "Calculating…" plus the live elapsed clock, never a fake number.
    # (It is never a vague "nearly finished": the estimate is either measured or
    # it says it is still calculating, with the stage/batch and elapsed time.)
    assert '"Calculating…"' in script
    estimate_body = script.split("function renderEstimate(job)")[1].split("\n}\n")[0]
    timing_body = script.split("function renderTiming(job)")[1].split("\n}\n")[0]
    assert '"Calculating…"' in estimate_body
    assert '"Calculating…"' in timing_body
    assert "All pages read" not in script      # never a vague "nearly finished"
    assert "Almost done" not in script and "Finishing up" not in script



def main() -> int:
    """Script form (``python tests/test_job_controls.py``)."""
    import pytest

    return int(pytest.main([str(Path(__file__).resolve()), "-q"]))


if __name__ == "__main__":
    raise SystemExit(main())



