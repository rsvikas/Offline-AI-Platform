"""Thread-safe, file-backed registry of job records.

The registry keeps job state in memory for fast reads and mirrors every change
to ``job_state.json`` inside the job directory, so status survives a restart.
"""
from __future__ import annotations

import logging
import threading
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Dict, List, Optional

from app.models.schemas import JobStatus, JobStep
from app.services import storage

logger = logging.getLogger(__name__)

#: Reason recorded when a creator cancels a job (POST /api/jobs/{id}/cancel).
CANCELLED_BY_USER_REASON = "Cancelled by the creator."
#: Reason recorded at startup for a job still RUNNING from a previous process.
CANCELLED_ON_RESTART_REASON = "Cancelled - backend restarted"


def _utc_now() -> str:
    """Return the current UTC time as an ISO-8601 string."""
    return datetime.now(timezone.utc).isoformat()


@dataclass
class JobRecord:
    """Mutable snapshot of a job's lifecycle state."""

    job_id: str
    status: str = JobStatus.QUEUED.value
    step: str = JobStep.QUEUED.value
    progress: int = 0
    logs: List[str] = field(default_factory=list)
    source_files: List[str] = field(default_factory=list)
    manifest: Optional[dict] = None
    output: Optional[dict] = None
    error: Optional[str] = None
    # True once the job was cancelled; the worker checks this between stages and
    # the API parks the job in the terminal ``cancelled`` state.
    cancelled: bool = False
    # Rich progress, filled in by the worker when the builder reports it.
    file_name: Optional[str] = None
    file_index: Optional[int] = None
    total_files: Optional[int] = None
    page_done: Optional[int] = None
    page_total: Optional[int] = None
    step_detail: Optional[str] = None
    # Live status (see JobStatusResponse): the vision reader is only "active"
    # when the extractor says so, and ``stage_note`` names the current batch.
    vision: Optional[dict] = None
    stage_note: Optional[str] = None
    text_pages: int = 0
    elapsed_seconds: Optional[float] = None
    pages_per_second: Optional[float] = None
    eta_seconds: Optional[float] = None
    created_at: str = field(default_factory=_utc_now)
    updated_at: str = field(default_factory=_utc_now)

    @property
    def package_id(self) -> Optional[str]:
        """Package id from the generated manifest, if any."""
        return (self.manifest or {}).get("package_id")

    @property
    def display_name(self) -> Optional[str]:
        """Display name from the generated manifest, if any."""
        return (self.manifest or {}).get("display_name")

    @property
    def review_before_build(self) -> bool:
        """Build mode chosen at submission (``False`` for jobs without it).

        Read from ``inputs.json`` rather than stored in ``job_state.json``, so
        jobs created before the option existed still answer ``False``.
        """
        return storage.read_review_before_build(self.job_id)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "JobRecord":
        allowed = set(cls.__dataclass_fields__.keys())
        return cls(**{key: value for key, value in data.items() if key in allowed})


class JobStore:
    """In-memory registry that mirrors each record to ``job_state.json``."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._jobs: Dict[str, JobRecord] = {}

    def create(self, job_id: str, source_files: Optional[List[str]] = None) -> JobRecord:
        """Register a new job and persist its initial state."""
        record = JobRecord(job_id=job_id, source_files=list(source_files or []))
        with self._lock:
            self._jobs[job_id] = record
            self._persist(record)
        return record

    def get(self, job_id: str) -> Optional[JobRecord]:
        """Return the record for ``job_id``, loading it from disk if needed."""
        with self._lock:
            record = self._jobs.get(job_id)
        if record is not None:
            return record
        loaded = self._load(job_id)
        if loaded is not None:
            with self._lock:
                self._jobs[job_id] = loaded
        return loaded

    def list(self) -> List[JobRecord]:
        """Return every known job, newest first."""
        self.load_all()
        with self._lock:
            return sorted(self._jobs.values(), key=lambda r: r.created_at, reverse=True)

    def update(self, job_id: str, **changes) -> JobRecord:
        """Apply ``changes`` to a job record and persist the result."""
        with self._lock:
            record = self._jobs.get(job_id) or self._load(job_id)
            if record is None:
                raise KeyError(f"Unknown job '{job_id}'")
            for key, value in changes.items():
                if key in JobRecord.__dataclass_fields__:
                    setattr(record, key, value)
            record.updated_at = _utc_now()
            self._jobs[job_id] = record
            self._persist(record)
            return record

    def append_log(self, job_id: str, message: str) -> JobRecord:
        """Append a timestamped line to the job's log and persist it."""
        line = f"[{_utc_now()}] {message}"
        with self._lock:
            record = self._jobs.get(job_id) or self._load(job_id)
            if record is None:
                raise KeyError(f"Unknown job '{job_id}'")
            record.logs.append(line)
            record.updated_at = _utc_now()
            self._jobs[job_id] = record
            self._persist(record)
            return record

    def load_all(self) -> None:
        """Load any job state files that are not yet in memory."""
        for job_id in storage.iter_job_ids():
            with self._lock:
                if job_id in self._jobs:
                    continue
            record = self._load(job_id)
            if record is not None:
                with self._lock:
                    self._jobs[job_id] = record

    # -- cancellation / recovery -------------------------------------------

    def is_cancelled(self, job_id: str) -> bool:
        """True once the job's cancelled flag is set (also after a restart)."""
        record = self.get(job_id)
        return bool(record is not None and record.cancelled)

    def cancel(self, job_id: str, reason: str = CANCELLED_BY_USER_REASON) -> JobRecord:
        """Flag a job cancelled and park it in the terminal ``cancelled`` state.

        Setting the flag is what makes an active worker stop at its next
        checkpoint; the terminal status is what stops a parked (queued / paused)
        job from being picked up again.
        """
        if self.get(job_id) is None:
            raise KeyError(f"Unknown job '{job_id}'")
        self.update(
            job_id,
            cancelled=True,
            status=JobStatus.CANCELLED.value,
            step=JobStep.CANCELLED.value,
            error=reason,
        )
        return self.append_log(job_id, reason)

    def recover_running_jobs(self) -> List[str]:
        """Cancel jobs still RUNNING from a previous process (startup recovery).

        A job only reports RUNNING while a worker thread is processing it, so a
        persisted RUNNING job means the backend stopped mid-build. Such a job is
        transitioned to ``cancelled`` with a clear reason instead of staying stuck
        on RUNNING forever. Returns the ids that were transitioned.
        """
        self.load_all()
        with self._lock:
            running = [r for r in self._jobs.values() if r.status == JobStatus.RUNNING.value]
        recovered: List[str] = []
        for record in running:
            self.update(
                record.job_id,
                cancelled=True,
                status=JobStatus.CANCELLED.value,
                step=JobStep.CANCELLED.value,
                error=CANCELLED_ON_RESTART_REASON,
            )
            self.append_log(record.job_id, f"{CANCELLED_ON_RESTART_REASON}.")
            recovered.append(record.job_id)
        return recovered

    # -- internals ---------------------------------------------------------

    def _persist(self, record: JobRecord) -> None:
        try:
            storage.write_job_state(record.job_id, record.to_dict())
        except OSError as exc:
            logger.warning("Could not persist state for job %s: %s", record.job_id, exc)

    def _load(self, job_id: str) -> Optional[JobRecord]:
        data = storage.read_job_state(job_id)
        if data is None:
            return None
        try:
            return JobRecord.from_dict(data)
        except (TypeError, ValueError) as exc:
            logger.warning("Malformed job state for %s: %s", job_id, exc)
            return None


_store: Optional[JobStore] = None
_store_lock = threading.Lock()


def get_job_store() -> JobStore:
    """Return the process-wide singleton job store."""
    global _store
    with _store_lock:
        if _store is None:
            _store = JobStore()
        return _store
