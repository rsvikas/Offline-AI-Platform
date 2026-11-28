"""Pydantic request/response models for the job and project APIs."""
from __future__ import annotations

from enum import Enum
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field


class JobStatus(str, Enum):
    """High-level lifecycle state of a build job."""

    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"


class JobStep(str, Enum):
    """Fine-grained stage a job is currently executing."""

    QUEUED = "queued"
    VALIDATING_INPUTS = "validating_inputs"
    GENERATING_MANIFEST = "generating_manifest"
    INGESTING_DOCUMENTS = "ingesting_documents"
    BUILDING_ANDROID = "building_android"
    COMPLETED = "completed"
    FAILED = "failed"


class JobCreatedResponse(BaseModel):
    """Returned immediately after a job is accepted for background processing."""

    job_id: str
    status: JobStatus
    message: str


class JobOutputInfo(BaseModel):
    """Where the produced artefacts live once a job completes."""

    manifest_path: Optional[str] = None
    database_path: Optional[str] = None
    output_files: List[str] = Field(default_factory=list)
    download_url: Optional[str] = None
    database_url: Optional[str] = None
    # Populated only when the optional Android packaging stage ran.
    android_artifact_path: Optional[str] = None
    android_artifact_url: Optional[str] = None
    android_build_task: Optional[str] = None


class JobStatusResponse(BaseModel):
    """Full status payload returned by ``GET /api/jobs/{job_id}``."""

    job_id: str
    status: JobStatus
    step: JobStep
    progress: int = Field(default=0, ge=0, le=100)
    logs: List[str] = Field(default_factory=list)
    source_files: List[str] = Field(default_factory=list)
    manifest: Optional[Dict[str, Any]] = None
    output: Optional[JobOutputInfo] = None
    error: Optional[str] = None
    created_at: Optional[str] = None
    updated_at: Optional[str] = None


class JobSummary(BaseModel):
    """Compact job representation used by the list and project endpoints."""

    job_id: str
    package_id: Optional[str] = None
    display_name: Optional[str] = None
    status: JobStatus
    step: JobStep
    created_at: Optional[str] = None
    updated_at: Optional[str] = None


class ProjectSummary(BaseModel):
    """A knowledge pack aggregated across all of its build jobs."""

    package_id: str
    display_name: Optional[str] = None
    primary_subject: Optional[str] = None
    version: Optional[str] = None
    job_count: int = 0
    latest_job_id: Optional[str] = None
    latest_status: Optional[JobStatus] = None


class ProjectDetail(ProjectSummary):
    """Project summary plus every job that contributed to it."""

    jobs: List[JobSummary] = Field(default_factory=list)
