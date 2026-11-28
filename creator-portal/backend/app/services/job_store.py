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
