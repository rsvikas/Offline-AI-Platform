"""Job submission and status endpoints."""
from __future__ import annotations

import json
import logging
import re
import sqlite3
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse

from app.config import settings
from app.models.schemas import (
    JobCreatedResponse,
    JobOutputInfo,
    JobReviewResponse,
    JobStatus,
    JobStatusResponse,
    JobStep,
    JobSummary,
    ReviewUpdateRequest,
)
from app.services import db_jsons, live_text, llm_enrichment, storage, vision
from app.services.job_store import (
    CANCELLED_BY_USER_REASON,
    JobRecord,
    get_job_store,
)
from app.workers import build_worker

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/jobs", tags=["jobs"])

#: Statuses a job cannot leave again (used to refuse a late cancel).
_TERMINAL_STATUSES = {
    JobStatus.COMPLETED.value,
    JobStatus.FAILED.value,
    JobStatus.CANCELLED.value,
}


def _enrichment_config():
    """Local-model config from settings (never raises)."""
    try:
        return llm_enrichment.EnrichmentConfig.from_settings(settings)
    except Exception:  # noqa: BLE001 - a broken settings object must not block a build
        return llm_enrichment.EnrichmentConfig(enabled=False)


def _require_llm_ready() -> None:
    """Refuse to start a build when the mandatory local model is not loaded.

    The model is loaded once at portal startup; when it could not be loaded the
    portal answers 503 with "Cannot load LLM in CPU RAM, cannot continue." instead
    of starting a build it cannot finish. Enrichment disabled (tests only) reports
    no error, so the suite is unaffected.
    """
    _backend, llm_error = llm_enrichment.load_local_backend(_enrichment_config())
    if llm_error:
        raise HTTPException(status_code=503, detail=llm_error)


def _parse_sample_questions(raw: Optional[str]) -> List[str]:
    """Accept a JSON array or newline/comma separated ``sample_questions``."""
    if not raw or not raw.strip():
        return []
    text = raw.strip()
    if text.startswith("["):
        try:
            parsed = json.loads(text)
            if isinstance(parsed, list):
                return [str(item).strip() for item in parsed if str(item).strip()]
        except json.JSONDecodeError:
            logger.warning("sample_questions was not valid JSON; splitting on separators.")
    parts: List[str] = []
    for chunk in text.replace("\r", "\n").split("\n"):
        parts.extend(chunk.split(","))
    return [part.strip() for part in parts if part.strip()]


def _collect_fields(
    package_id: Optional[str],
    display_name: Optional[str],
    primary_subject: Optional[str],
    version: Optional[str],
    role_persona: Optional[str],
    domain_rules: Optional[str],
    sample_questions: Optional[str],
    review_before_build: bool = False,
    role_persona_style: Optional[str] = None,
) -> Dict[str, Any]:
    """Assemble the raw manifest fields submitted with the upload.

    ``role_persona_style`` is Tab 2's "How should it answer questions?" field: it
    is the *style part* only, and the manifest's ``role_persona`` is composed from
    it plus ``primary_subject`` (see ``manifest_builder.build_manifest``).
    """
    return {
        "package_id": package_id,
        "display_name": display_name,
        "primary_subject": primary_subject,
        "version": version,
        "role_persona": role_persona,
        "role_persona_style": role_persona_style,
        "domain_rules": domain_rules,
        "sample_questions": _parse_sample_questions(sample_questions),
        # Pipeline option: pause after the JSONs/database exist so a creator can
        # review manifest.json + aliases.json before the APK build runs.
        "review_before_build": bool(review_before_build),
    }


def _to_status_response(record: JobRecord) -> JobStatusResponse:
    """Map an internal :class:`JobRecord` onto the public response model."""
    output = JobOutputInfo(**record.output) if record.output else None
    return JobStatusResponse(
        job_id=record.job_id,
        status=record.status,
        step=record.step,
        progress=record.progress,
        file_name=record.file_name,
        file_index=record.file_index,
        total_files=record.total_files,
        page_done=record.page_done,
        page_total=record.page_total,
        step_detail=record.step_detail,
        vision=record.vision,
        stage_note=record.stage_note,
        text_pages=record.text_pages,
        elapsed_seconds=record.elapsed_seconds,
        pages_per_second=record.pages_per_second,
        eta_seconds=record.eta_seconds,
        review_before_build=record.review_before_build,
        logs=record.logs,
        source_files=record.source_files,
        manifest=record.manifest,
        output=output,
        error=record.error,
        cancelled=record.cancelled,
        created_at=record.created_at,
        updated_at=record.updated_at,
    )


def _to_summary(record: JobRecord) -> JobSummary:
    return JobSummary(
        job_id=record.job_id,
        package_id=record.package_id,
        display_name=record.display_name,
        status=record.status,
        step=record.step,
        review_before_build=record.review_before_build,
        cancelled=record.cancelled,
        created_at=record.created_at,
        updated_at=record.updated_at,
    )


@router.post("", response_model=JobCreatedResponse, status_code=202)
async def create_job(
    files: List[UploadFile] = File(..., description="Source documents to ingest."),
    package_id: Optional[str] = Form(None),
    display_name: Optional[str] = Form(None),
    primary_subject: Optional[str] = Form(None),
    version: Optional[str] = Form(None),
    role_persona: Optional[str] = Form(None),
    role_persona_style: Optional[str] = Form(None),
    domain_rules: Optional[str] = Form(None),
    sample_questions: Optional[str] = Form(None),
    review_before_build: bool = Form(False),
) -> JobCreatedResponse:
    """Accept a multipart submission and queue it for background processing."""
    # The local model is mandatory: refuse to start a build the portal cannot
    # finish. With enrichment disabled (tests only) this never blocks.
    _require_llm_ready()
    uploads = [upload for upload in files if upload and upload.filename]
    if not uploads:
        raise HTTPException(status_code=400, detail="At least one file must be uploaded.")

    rejected = [
        upload.filename
        for upload in uploads
        if Path(upload.filename or "").suffix.lower() not in settings.allowed_extensions
    ]
    if rejected:
        allowed = ", ".join(sorted(settings.allowed_extensions))
        raise HTTPException(
            status_code=415,
            detail=f"Unsupported file type(s): {', '.join(rejected)}. Allowed: {allowed}",
        )

    job_id = uuid.uuid4().hex
    storage.ensure_job_dirs(job_id)
    store = get_job_store()

    try:
        saved = [storage.save_upload_stream(job_id, upload.filename or "", upload.file).name
                 for upload in uploads]
        fields = _collect_fields(
            package_id, display_name, primary_subject, version,
            role_persona, domain_rules, sample_questions, review_before_build,
            role_persona_style=role_persona_style,
        )
        storage.write_input_fields(job_id, fields)
    except Exception as exc:  # noqa: BLE001 - report storage failures to the client
        logger.exception("Failed to persist upload for job %s", job_id)
        storage.delete_job(job_id)
        raise HTTPException(status_code=500, detail=f"Could not store upload: {exc}") from exc

    store.create(job_id, source_files=saved)
    store.append_log(job_id, f"Queued job with {len(saved)} file(s).")
    build_worker.submit_job(job_id)

    return JobCreatedResponse(
        job_id=job_id,
        status=JobStatus.QUEUED,
        message="Job accepted and queued for processing.",
    )


@router.get("", response_model=List[JobSummary])
def list_jobs() -> List[JobSummary]:
    """List every known job, newest first."""
    return [_to_summary(record) for record in get_job_store().list()]


@router.get("/{job_id}", response_model=JobStatusResponse)
def get_job(job_id: str) -> JobStatusResponse:
    """Return the current status, logs and outputs for a job."""
    record = get_job_store().get(job_id)
    if record is None:
        raise HTTPException(status_code=404, detail=f"Job '{job_id}' not found.")
    return _to_status_response(record)


@router.post("/{job_id}/cancel", response_model=JobStatusResponse)
def cancel_job(job_id: str) -> JobStatusResponse:
    """Cancel a job: stop it if it is active, or end it if it is parked.

    Sets the job's cancelled flag, which the worker checks between stages so an
    active build stops cleanly, and parks the job in the terminal ``cancelled``
    state (``review`` and ``continue-build`` are refused afterwards). Cancelling
    a job that already finished is a conflict, not a silent no-op.
    """
    store = get_job_store()
    record = _require_job(job_id)
    if record.status in _TERMINAL_STATUSES:
        raise HTTPException(
            status_code=409,
            detail=f"Job '{job_id}' is already {record.status}; nothing to cancel.",
        )
    updated = store.cancel(job_id, CANCELLED_BY_USER_REASON)
    logger.info("Job %s cancelled by the creator.", job_id)
    return _to_status_response(updated)


@router.get("/{job_id}/output/{filename}")
def download_output(job_id: str, filename: str) -> FileResponse:
    """Download a single artefact from the job's ``output/`` directory."""
    record = get_job_store().get(job_id)
    if record is None:
        raise HTTPException(status_code=404, detail=f"Job '{job_id}' not found.")

    safe_name = Path(filename).name
    path = storage.output_dir(job_id) / safe_name
    if not path.is_file():
        raise HTTPException(status_code=404, detail=f"Output file '{safe_name}' not found.")
    return FileResponse(path, filename=safe_name)


def _require_job(job_id: str) -> JobRecord:
    """Return the job record or raise a 404."""
    record = get_job_store().get(job_id)
    if record is None:
        raise HTTPException(status_code=404, detail=f"Job '{job_id}' not found.")
    return record


# ---------------------------------------------------------------------------
# Extracted text: live job state -> audit_extraction.json -> knowledge.db
# ---------------------------------------------------------------------------
#: The extractor's own audit trail (written once the build finishes).
AUDIT_NAME = "audit_extraction.json"
_UNIT_PAGE_RE = re.compile(r"(\d+)\s*$")


def _page_from_unit(unit: Any) -> int:
    """The 1-based page number of an audit ``unit`` string (``"page 4"``)."""
    match = _UNIT_PAGE_RE.search(str(unit or ""))
    return int(match.group(1)) if match else 0


def _row(
    document: str,
    page: int,
    text: str,
    *,
    source: str = "",
    engine: str = "",
    confidence: Optional[float] = None,
    garbled: float = 0.0,
    cleaned: str = "",
    status: str = "read",
) -> Dict[str, Any]:
    """One page row in the shape the panel and the review screen expect."""
    body = str(text or "")
    final = str(cleaned or "")
    return {
        "document": document,
        "page": int(page or 0),
        "engine": engine or (vision.engine_for(source) or "Stored text"),
        "source": source,
        "confidence": confidence,
        "garbled": garbled,
        "chars": len(body),
        "text_preview": live_text.preview(body),
        "text": body,
        "text_full": body,
        "final_preview": live_text.preview(final),
        "final_chars": len(final),
        "final_text": final,
        "final_full": final,
        "status": status,
    }


def _audit_pages(output_dir: Path) -> List[Dict[str, Any]]:
    """Per-page rows from ``audit_extraction.json`` (raw + cleaned text)."""
    path = Path(output_dir) / AUDIT_NAME
    if not path.is_file():
        return []
    try:
        records = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("Could not read %s: %s", path, exc)
        return []
    if not isinstance(records, list):
        return []
    rows: List[Dict[str, Any]] = []
    counters: Dict[str, int] = {}
    for record in records:
        if not isinstance(record, dict):
            continue
        document = str(record.get("document") or "")
        page = _page_from_unit(record.get("unit"))
        if not page:
            counters[document] = counters.get(document, 0) + 1
            page = counters[document]
        rows.append(
            _row(
                document,
                page,
                str(record.get("raw_text") or ""),
                source=str(record.get("source") or ""),
                cleaned=str(record.get("cleaned_text") or ""),
            )
        )
    return rows


def _database_pages(output_dir: Path) -> List[Dict[str, Any]]:
    """Per-page rows assembled from the built ``knowledge.db`` chunks."""
    database = db_jsons.find_knowledge_db(Path(output_dir))
    if database is None:
        return []
    try:
        connection = sqlite3.connect(str(database))
    except sqlite3.Error as exc:  # pragma: no cover - only on a locked db
        logger.warning("Could not open %s for text: %s", database, exc)
        return []
    try:
        records = connection.execute(
            "SELECT document_name, page_number, content FROM chunks ORDER BY rowId"
        ).fetchall()
    except sqlite3.Error as exc:
        logger.warning("Could not read chunks from %s: %s", database, exc)
        return []
    finally:
        connection.close()
    grouped: Dict[Any, List[str]] = {}
    for document, page, content in records:
        key = (str(document or ""), int(page or 0))
        grouped.setdefault(key, []).append(str(content or ""))
    return [
        _row(document, page, "\n".join(pieces), source="", engine="Stored text")
        for (document, page), pieces in grouped.items()
    ]


def _all_page_rows(job_id: str, _loaded: bool = False) -> "tuple[List[Dict[str, Any]], str]":
    """Page rows for a job plus where they came from (live -> audit -> db)."""
    output = storage.output_dir(job_id)
    rows = live_text.pages(job_id)
    if rows:
        full = []
        for row in rows:
            detail = live_text.page_text(
                job_id, row.get("page"), row.get("document") or None
            ) or {}
            full.append({**row, **detail, "source_kind": "live"})
        return full, "live"
    # A restarted portal keeps the rows in the job folder (never in output/).
    if not _loaded and live_text.load(job_id, storage.job_dir(job_id)):
        return _all_page_rows(job_id, _loaded=True)
    audit = _audit_pages(output)
    if audit:
        return [{**row, "source_kind": "audit"} for row in audit], "audit"
    database = _database_pages(output)
    if database:
        return [{**row, "source_kind": "database"} for row in database], "database"
    return [], "none"


@router.get("/{job_id}/text")
def get_extracted_text(
    job_id: str,
    page: Optional[int] = None,
    document: Optional[str] = None,
) -> Dict[str, Any]:
    """Return the extracted text of a job - per page, and never from the log.

    While a build runs the answer comes from the live job state (in memory, then
    the job folder's ``live_text.json``); once it finished it falls back to
    ``audit_extraction.json`` and finally to the built ``knowledge.db``. With
    ``?page=N`` the **full, untruncated** page text is returned; without it the
    page list (previews only) plus the Step 1B diff and the vision status are.
    """
    _require_job(job_id)
    rows, source_kind = _all_page_rows(job_id)
    block = live_text.step1b(job_id)
    vision_status = vision.status()

    if page is not None:
        wanted = [row for row in rows if int(row.get("page") or 0) == int(page)]
        if document:
            exact = [row for row in wanted if row.get("document") == document]
            wanted = exact or wanted
        if not wanted:
            raise HTTPException(
                status_code=404,
                detail=f"Page {page} of job '{job_id}' has no extracted text yet.",
            )
        row = wanted[0]
        return {
            "job_id": job_id,
            "source": source_kind,
            "vision": vision_status,
            "page": row.get("page"),
            "document": row.get("document", ""),
            "engine": row.get("engine", ""),
            "confidence": row.get("confidence"),
            "garbled": row.get("garbled", 0.0),
            "chars": row.get("chars", 0),
            "text": row.get("text", ""),
            "final_text": row.get("final_text", ""),
            "status": row.get("status", ""),
            "available": True,
        }

    pages = [
        {
            key: row.get(key)
            for key in (
                "document",
                "page",
                "engine",
                "source",
                "confidence",
                "garbled",
                "chars",
                "text_preview",
                "final_preview",
                "final_chars",
                "status",
                "vlm_used",
            )
        }
        for row in rows
    ]
    final_preview = ""
    for row in rows:
        if row.get("final_text"):
            final_preview = live_text.preview(row["final_text"])
            break
    return {
        "job_id": job_id,
        "source": source_kind,
        "vision": vision_status,
        "pages": pages,
        "count": len(pages),
        "step1b": block,
        "final_text_preview": final_preview,
        "available": bool(pages),
    }


def _review_response(job_id: str, record: JobRecord) -> JobReviewResponse:
    """Build the review payload from the job's on-disk artefacts.

    ``enrichment`` is the secret-free ``llm_enrichment.json`` audit when one was
    written, so the review screen can explain why a candidate is unverified. It
    is read-only context: never listed in ``output_files``, never in the APK.

    ``summary`` carries the four Review lines (App Name / Role-Subject / Answer
    Style / Rules) plus the Total/Kept/Dropped counts and the dropped items, so the
    screen shows every field on its own line and never hides ``primary_subject``.
    """
    artefacts = db_jsons.load_review_artefacts(storage.output_dir(job_id))
    manifest = artefacts.get("manifest")
    aliases = artefacts.get("aliases")
    return JobReviewResponse(
        job_id=job_id,
        status=record.status,
        step=record.step,
        # Editing stays open while an LLM retry is pending too, so a creator can
        # fix the manifest by hand instead of waiting for the model.
        editable=record.step
        in {JobStep.AWAITING_REVIEW.value, JobStep.AWAITING_LLM_RETRY.value},
        manifest=manifest,
        aliases=aliases,
        enrichment=artefacts.get("enrichment"),
        summary=db_jsons.build_review_summary(manifest, aliases),
    )


@router.get("/{job_id}/review", response_model=JobReviewResponse)
def get_review(job_id: str) -> JobReviewResponse:
    """Return the job's ``manifest.json`` and ``aliases.json`` for review."""
    record = _require_job(job_id)
    return _review_response(job_id, record)


@router.put("/{job_id}/review", response_model=JobReviewResponse)
def update_review(job_id: str, payload: ReviewUpdateRequest) -> JobReviewResponse:
    """Save edited ``manifest.json`` / ``aliases.json`` while a job awaits review."""
    store = get_job_store()
    record = _require_job(job_id)
    if record.step not in {JobStep.AWAITING_REVIEW.value, JobStep.AWAITING_LLM_RETRY.value}:
        raise HTTPException(
            status_code=409,
            detail=f"Job '{job_id}' is not awaiting review (step={record.step}).",
        )
    if payload.manifest is None and payload.aliases is None:
        raise HTTPException(
            status_code=400, detail="Nothing to save: send 'manifest' and/or 'aliases'."
        )

    saved: List[str] = []
    previous = db_jsons.load_review_artefacts(storage.output_dir(job_id))
    if payload.manifest is not None:
        try:
            manifest = db_jsons.validate_manifest(payload.manifest)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=f"Invalid manifest.json: {exc}") from exc
        # Field mapping + normalisation: App Name / Role / Answer Style / Rules
        # stay separate, and ``role_persona`` is re-composed from the creator's
        # own subject + style (a creator value is never replaced by model text).
        db_jsons.apply_manifest_mapping(manifest, previous.get("manifest"))
        storage.write_output_json(job_id, "manifest.json", manifest)
        store.update(job_id, manifest=manifest)
        saved.append("manifest.json")
    if payload.aliases is not None:
        try:
            aliases = db_jsons.validate_aliases(payload.aliases)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=f"Invalid aliases.json: {exc}") from exc
        # Drop semantics: a model "drop" stays dropped unless the request carries
        # override_drop + override_reason, evidence is never wiped, and the
        # request-only override keys are stripped before the file is written.
        db_jsons.apply_review_decisions(
            payload.manifest if payload.manifest is not None else {},
            aliases,
            previous.get("aliases"),
        )
        storage.write_output_json(job_id, db_jsons.ALIASES_NAME, aliases)
        saved.append(db_jsons.ALIASES_NAME)

    store.append_log(job_id, f"Review saved: {', '.join(saved)}.")
    return _review_response(job_id, store.get(job_id) or record)


@router.post("/{job_id}/re-review", response_model=JobReviewResponse)
def re_review(job_id: str) -> JobReviewResponse:
    """Re-review / reset approvals on an existing job.

    An approved item the local model had dropped goes back to ``dropped`` (an item
    the creator edited is left untouched) and its evidence is *re-extracted* from
    the pack's chunks when it is empty - a status flip alone would leave ``[]``.
    When the chunks are unavailable the item is marked ``evidence_lost`` so the
    screen can ask for a re-extract instead of pretending the trail is intact.
    """
    store = get_job_store()
    record = _require_job(job_id)
    output = storage.output_dir(job_id)
    try:
        result = db_jsons.reset_review_decisions(output)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    store.append_log(
        job_id,
        "Re-review: "
        f"{result['reset']} reset, {result['evidence_restored']} evidence restored, "
        f"{result['evidence_lost']} evidence lost.",
    )
    return _review_response(job_id, store.get(job_id) or record)


@router.post("/{job_id}/continue-build", response_model=JobCreatedResponse, status_code=202)
def continue_build(job_id: str) -> JobCreatedResponse:
    """Run the Android packaging stage for a job paused at ``awaiting_review``."""
    store = get_job_store()
    record = _require_job(job_id)
    if record.step not in {JobStep.AWAITING_REVIEW.value, JobStep.AWAITING_LLM_RETRY.value}:
        raise HTTPException(
            status_code=409,
            detail=(
                f"Job '{job_id}' is not awaiting review (step={record.step}); "
                "continue-build only applies to jobs submitted with "
                "review_before_build=true (or paused for an LLM retry)."
            ),
        )
    # Claim the job synchronously so a double click cannot queue two builds.
    store.update(
        job_id,
        status=JobStatus.RUNNING.value,
        step=JobStep.BUILDING_ANDROID.value,
        progress=78,
    )
    store.append_log(job_id, "Continue-build requested; queued for Android packaging.")
    build_worker.submit_continue_build(job_id)
    return JobCreatedResponse(
        job_id=job_id,
        status=JobStatus.RUNNING,
        message="Build resumed after review.",
    )


@router.post("/{job_id}/retry-llm", response_model=JobCreatedResponse, status_code=202)
def retry_llm(job_id: str) -> JobCreatedResponse:
    """Retry only the local-model checks a paused job could not finish.

    A job pauses at ``awaiting_llm_retry`` when the model could not answer after
    every retry (see ``app/services/llm_enrichment.py``). This re-runs exactly the
    failed batches, body terms and/or persona, merges the verdicts into the pack
    and resumes the pipeline: nothing is re-ingested, no candidate is deleted and
    the review endpoints stay usable throughout.
    """
    store = get_job_store()
    record = _require_job(job_id)
    if record.step != JobStep.AWAITING_LLM_RETRY.value:
        raise HTTPException(
            status_code=409,
            detail=(
                f"Job '{job_id}' is not awaiting an LLM retry (step={record.step}); "
                "retry-llm only applies to jobs paused with "
                f"'{JobStep.AWAITING_LLM_RETRY.value}'."
            ),
        )
    if db_jsons.read_retry_payload(storage.output_dir(job_id)) is None:
        raise HTTPException(
            status_code=409,
            detail=f"Job '{job_id}' has no retry payload to resume from.",
        )
    # Claim the job synchronously so a double click cannot queue two retries.
    store.update(job_id, status=JobStatus.RUNNING.value, progress=72)
    store.append_log(job_id, "LLM retry requested; queued for the build worker.")
    build_worker.submit_llm_retry(job_id)
    return JobCreatedResponse(
        job_id=job_id,
        status=JobStatus.RUNNING,
        message="Retrying the failed LLM checks.",
    )

