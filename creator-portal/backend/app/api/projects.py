"""Read-only project (knowledge-pack) views derived from the job registry."""
from __future__ import annotations

from typing import Dict, List

from fastapi import APIRouter, HTTPException

from app.models.schemas import JobSummary, ProjectDetail, ProjectSummary
from app.services.job_store import JobRecord, get_job_store

router = APIRouter(prefix="/api/projects", tags=["projects"])


def _job_summary(record: JobRecord) -> JobSummary:
    return JobSummary(
        job_id=record.job_id,
        package_id=record.package_id,
        display_name=record.display_name,
        status=record.status,
        step=record.step,
        review_before_build=record.review_before_build,
        created_at=record.created_at,
        updated_at=record.updated_at,
    )


def _group_by_package() -> Dict[str, List[JobRecord]]:
    """Group every job by its manifest ``package_id`` (falling back to job id)."""
    groups: Dict[str, List[JobRecord]] = {}
    for record in get_job_store().list():
        key = record.package_id or record.job_id
        groups.setdefault(key, []).append(record)
    return groups


def _summarize(package_id: str, records: List[JobRecord]) -> ProjectSummary:
    latest = max(records, key=lambda record: record.updated_at)
    manifest = latest.manifest or {}
    return ProjectSummary(
        package_id=package_id,
        display_name=manifest.get("display_name") or latest.display_name,
        primary_subject=manifest.get("primary_subject"),
        version=manifest.get("version"),
        job_count=len(records),
        latest_job_id=latest.job_id,
        latest_status=latest.status,
    )


@router.get("", response_model=List[ProjectSummary])
def list_projects() -> List[ProjectSummary]:
    """List every knowledge pack that has at least one build job."""
    summaries = [
        _summarize(package_id, records)
        for package_id, records in _group_by_package().items()
    ]
    return sorted(summaries, key=lambda summary: summary.package_id)


@router.get("/{package_id}", response_model=ProjectDetail)
def get_project(package_id: str) -> ProjectDetail:
    """Return a single project together with every job that contributed to it."""
    records = _group_by_package().get(package_id)
    if not records:
        raise HTTPException(status_code=404, detail=f"Project '{package_id}' not found.")
    summary = _summarize(package_id, records)
    return ProjectDetail(
        **summary.model_dump(),
        jobs=[_job_summary(record) for record in
              sorted(records, key=lambda record: record.created_at, reverse=True)],
    )
