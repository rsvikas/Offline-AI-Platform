"""Filesystem layout and persistence helpers for build jobs.

Every job is fully isolated in its own directory::

    {WORK_DIR}/jobs/{job_id}/
        source/          # uploaded documents
        output/          # manifest.json (+ the built knowledge database)
        inputs.json      # raw manifest fields supplied with the upload
        job_state.json   # serialized job status (survives restarts)
"""
from __future__ import annotations

import json
import logging
import shutil
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

from app.config import settings

logger = logging.getLogger(__name__)

_UNSAFE_CHARS = set('<>:"/\\|?*')


def job_dir(job_id: str) -> Path:
    """Root directory for a single job."""
    return settings.jobs_dir / job_id


def source_dir(job_id: str) -> Path:
    """Directory that holds the uploaded source documents."""
    return job_dir(job_id) / "source"


def output_dir(job_id: str) -> Path:
    """Directory that holds generated artefacts (manifest, database)."""
    return job_dir(job_id) / "output"


def inputs_file(job_id: str) -> Path:
    """File that holds the raw manifest fields supplied with the upload."""
    return job_dir(job_id) / "inputs.json"


def state_file(job_id: str) -> Path:
    """File that holds the serialized job status."""
    return job_dir(job_id) / "job_state.json"


def ensure_job_dirs(job_id: str) -> Tuple[Path, Path]:
    """Create (if needed) and return the ``(source, output)`` directories."""
    src = source_dir(job_id)
    out = output_dir(job_id)
    src.mkdir(parents=True, exist_ok=True)
    out.mkdir(parents=True, exist_ok=True)
    return src, out


def _safe_filename(filename: str) -> str:
    """Strip path components and characters that are unsafe on Windows."""
    name = Path(filename or "").name
    name = "".join("_" if ch in _UNSAFE_CHARS else ch for ch in name)
    name = name.strip().strip(".")
    return name or "upload.bin"


def _unique_path(directory: Path, filename: str) -> Path:
    """Return a path inside ``directory`` that does not collide with a file."""
    candidate = directory / filename
    if not candidate.exists():
        return candidate
    stem, suffix = candidate.stem, candidate.suffix
    index = 1
    while True:
        candidate = directory / f"{stem}_{index}{suffix}"
        if not candidate.exists():
            return candidate
        index += 1


def save_upload_stream(job_id: str, filename: str, stream: Any) -> Path:
    """Persist a binary stream (e.g. ``UploadFile.file``) under ``source/``."""
    src = source_dir(job_id)
    src.mkdir(parents=True, exist_ok=True)
    target = _unique_path(src, _safe_filename(filename))
    with open(target, "wb") as handle:
        shutil.copyfileobj(stream, handle)
    return target


def save_upload_bytes(job_id: str, filename: str, content: bytes) -> Path:
    """Persist raw bytes under ``source/`` (handy for tests and scripts)."""
    src = source_dir(job_id)
    src.mkdir(parents=True, exist_ok=True)
    target = _unique_path(src, _safe_filename(filename))
    target.write_bytes(content)
    return target


def list_source_files(job_id: str) -> List[Path]:
    """Return the uploaded files for a job, sorted by name."""
    src = source_dir(job_id)
    if not src.is_dir():
        return []
    return sorted(p for p in src.iterdir() if p.is_file())


def list_output_files(job_id: str) -> List[Path]:
    """Return the generated artefacts for a job, sorted by name."""
    out = output_dir(job_id)
    if not out.is_dir():
        return []
    return sorted(p for p in out.iterdir() if p.is_file())


def write_input_fields(job_id: str, fields: Dict[str, Any]) -> Path:
    """Persist the raw manifest fields supplied with the upload."""
    path = inputs_file(job_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(fields, indent=2, ensure_ascii=False), encoding="utf-8")
    return path


def read_input_fields(job_id: str) -> Dict[str, Any]:
    """Read the raw manifest fields, returning ``{}`` when absent or corrupt."""
    path = inputs_file(job_id)
    if not path.is_file():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("Could not read inputs.json for job %s: %s", job_id, exc)
        return {}


def wants_review(fields: Mapping[str, Any]) -> bool:
    """True when a job's input fields asked for review-before-build.

    Accepts a real bool (what the API stores) or the strings a browser form
    sends ("true"/"1"/"yes"/"on"); anything else counts as ``False``.
    """
    value = fields.get("review_before_build")
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "y", "on"}
    return bool(value)


def read_review_before_build(job_id: str) -> bool:
    """Build mode recorded in ``inputs.json`` (``False`` for older jobs)."""
    return wants_review(read_input_fields(job_id))


def write_manifest(job_id: str, manifest: Dict[str, Any]) -> Path:
    """Write the validated manifest to ``output/manifest.json``."""
    path = output_dir(job_id) / "manifest.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    return path


def read_manifest(job_id: str) -> Optional[Dict[str, Any]]:
    """Read ``output/manifest.json``, returning ``None`` when absent or corrupt."""
    path = output_dir(job_id) / "manifest.json"
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("Could not read manifest for job %s: %s", job_id, exc)
        return None


def output_file(job_id: str, filename: str) -> Path:
    """Return the path of a named artefact inside the job's ``output/``."""
    return output_dir(job_id) / Path(filename).name


def write_output_json(job_id: str, filename: str, payload: Any) -> Path:
    """Write ``payload`` as indented UTF-8 JSON into the job's ``output/``."""
    path = output_file(job_id, filename)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


def read_output_json(job_id: str, filename: str) -> Optional[Any]:
    """Read a JSON artefact from the job's ``output/`` (``None`` when unusable)."""
    path = output_file(job_id, filename)
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("Could not read %s for job %s: %s", filename, job_id, exc)
        return None


def write_job_state(job_id: str, state: Dict[str, Any]) -> None:
    """Persist the serialized job state so it survives a restart."""
    path = state_file(job_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")


def read_job_state(job_id: str) -> Optional[Dict[str, Any]]:
    """Read the serialized job state, returning ``None`` when absent or corrupt."""
    path = state_file(job_id)
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("Could not read job_state.json for job %s: %s", job_id, exc)
        return None


def iter_job_ids() -> Iterable[str]:
    """Yield the ids of every job directory currently on disk."""
    jobs_root = settings.jobs_dir
    if not jobs_root.is_dir():
        return []
    return sorted(p.name for p in jobs_root.iterdir() if p.is_dir())


def delete_job(job_id: str) -> None:
    """Remove a job directory and everything in it."""
    target = job_dir(job_id)
    if target.exists():
        shutil.rmtree(target, ignore_errors=True)
