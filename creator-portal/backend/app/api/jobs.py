"""Job submission and status endpoints."""
from __future__ import annotations

import json
import logging
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse

from app.config import settings
from app.models.schemas import (
    JobCreatedResponse,
    JobOutputInfo,
    JobStatus,
    JobStatusResponse,
    JobSummary,
)
from app.services import storage
from app.services.job_store import JobRecord, get_job_store
from app.workers import build_worker

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/jobs", tags=["jobs"])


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
) -> Dict[str, Any]:
    """Assemble the raw manifest fields submitted with the upload."""
    return {
        "package_id": package_id,
        "display_name": display_name,
        "primary_subject": primary_subject,
        "version": version,
        "role_persona": role_persona,
        "domain_rules": domain_rules,
        "sample_questions": _parse_sample_questions(sample_questions),
    }


def _to_status_response(record: JobRecord) -> JobStatusResponse:
    """Map an internal :class:`JobRecord` onto the public response model."""
    output = JobOutputInfo(**record.output) if record.output else None
    return JobStatusResponse(
        job_id=record.job_id,
        status=record.status,
        step=record.step,
        progress=record.progress,
        logs=record.logs,
        source_files=record.source_files,
        manifest=record.manifest,
        output=output,
        error=record.error,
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
    domain_rules: Optional[str] = Form(None),
    sample_questions: Optional[str] = Form(None),
) -> JobCreatedResponse:
    """Accept a multipart submission and queue it for background processing."""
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
            role_persona, domain_rules, sample_questions,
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

