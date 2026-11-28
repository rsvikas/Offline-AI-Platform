"""Background worker that turns an uploaded submission into a knowledge pack.

Stages (mirrored in ``JobStep``)::

    validating_inputs -> generating_manifest -> ingesting_documents
                      -> [building_android] -> completed
                                            \\-> failed

Document ingestion is delegated to :func:`run_ingestion_step`; the optional
Android packaging stage (``ENABLE_ANDROID_BUILD=true``) is delegated to
:mod:`app.services.android_builder`, which builds from an isolated staging copy
so the repository's ``app/src/main/assets/`` is never written to.
"""
from __future__ import annotations

import logging
import shlex
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable, Dict, Optional

from app.config import settings
from app.models.schemas import JobStatus, JobStep
from app.services import android_builder, storage
from app.services.job_store import JobStore, get_job_store
from app.services.manifest_builder import build_manifest

logger = logging.getLogger(__name__)

LogFn = Callable[[str], None]

_executor: Optional[ThreadPoolExecutor] = None
_executor_lock = threading.Lock()


def _get_executor() -> ThreadPoolExecutor:
    """Lazily create the process-wide thread pool used for builds."""
    global _executor
    with _executor_lock:
        if _executor is None:
            _executor = ThreadPoolExecutor(
                max_workers=max(1, settings.max_workers),
                thread_name_prefix="build-worker",
            )
        return _executor


def submit_job(job_id: str) -> None:
    """Queue a job for background processing."""
    logger.info("Submitting job %s to the build worker.", job_id)
    _get_executor().submit(process_job, job_id)


def _ingestion_failure(log: LogFn, message: str) -> Dict[str, Optional[str]]:
    """Log an ingestion failure and return the standard result payload."""
    logger.error(message)
    log(f"ERROR: {message}")
    return {"status": "failed", "message": message, "database_path": None}


def _find_database(output: Path) -> Optional[Path]:
    """Return the built SQLite database under ``output`` (``knowledge.db`` first)."""
    preferred = output / "knowledge.db"
    if preferred.is_file():
        return preferred
    candidates = sorted(output.glob("*.db"), key=lambda p: p.stat().st_mtime, reverse=True)
    return candidates[0] if candidates else None


def _quote(value: object) -> str:
    """Double-quote an argument so paths containing spaces survive tokenisation."""
    return f'"{value}"'


def resolve_ingestion_command(source: Path, output: Path, job_id: str) -> Optional[str]:
    """Return the ingestion command to run, or ``None`` when none is available.

    ``INGESTION_COMMAND`` (with ``{source_dir}`` / ``{output_dir}`` / ``{job_id}``
    placeholders) always wins. Otherwise the in-repo knowledge-DB builder is
    invoked with explicit ``--source-dir`` / ``--output-dir`` arguments, so the
    built database lands in the job's ``output/`` directory and the Android app
    asset is never touched. Returns ``None`` when neither is available.
    """
    if settings.ingestion_command:
        return settings.ingestion_command.format(
            source_dir=str(source), output_dir=str(output), job_id=job_id
        )

    builder = Path(settings.builder_script)
    if builder.is_file():
        return (
            f"{_quote(settings.python_executable)} {_quote(builder)} "
            f"--source-dir {_quote(source)} --output-dir {_quote(output)}"
        )
    return None


def run_ingestion_step(
    job_id: str,
    source: Path,
    output: Path,
    on_log: Optional[LogFn] = None,
) -> Dict[str, Optional[str]]:
    """Integration hook that runs the knowledge-DB builder for a job.

    The command is resolved by :func:`resolve_ingestion_command`: an explicit
    ``INGESTION_COMMAND`` (with ``{source_dir}`` / ``{output_dir}`` / ``{job_id}``
    placeholders) wins, otherwise the in-repo builder is invoked with explicit
    ``--source-dir`` / ``--output-dir`` arguments so the database lands in the
    job's ``output/`` directory. When no builder is available the step is skipped
    with a clear message and the job still completes with its generated manifest.

    Returns a dict with ``status`` (``succeeded`` / ``skipped`` / ``failed``),
    a human-readable ``message`` and an optional ``database_path``.
    """
    log: LogFn = on_log or (lambda message: None)
    rendered = resolve_ingestion_command(source, output, job_id)

    if not rendered:
        message = (
            "No ingestion command configured and no in-repo builder found at "
            f"'{settings.builder_script}'. Set INGESTION_COMMAND or BUILDER_SCRIPT "
            "to enable ingestion; manifest.json was still generated."
        )
        logger.warning("Job %s: %s", job_id, message)
        log(message)
        return {"status": "skipped", "message": message, "database_path": None}

    log(f"Running ingestion command: {rendered}")
    try:
        completed = subprocess.run(
            shlex.split(rendered),
            capture_output=True,
            text=True,
            timeout=settings.ingestion_timeout_seconds,
            check=False,
        )
    except FileNotFoundError as exc:
        return _ingestion_failure(log, f"Ingestion command not found: {exc}")
    except subprocess.TimeoutExpired:
        return _ingestion_failure(
            log,
            f"Ingestion command timed out after {settings.ingestion_timeout_seconds}s.",
        )
    except OSError as exc:
        return _ingestion_failure(log, f"Could not start ingestion command: {exc}")

    for line in (completed.stdout or "").splitlines():
        log(f"ingest: {line}")
    for line in (completed.stderr or "").splitlines():
        log(f"ingest(err): {line}")

    if completed.returncode != 0:
        return _ingestion_failure(
            log, f"Ingestion command exited with code {completed.returncode}."
        )

    database_path = _find_database(output)
    message = "Document ingestion completed successfully."
    log(message)
    return {
        "status": "succeeded",
        "message": message,
        "database_path": str(database_path) if database_path else None,
    }


def process_job(job_id: str) -> None:
    """Run the full build pipeline for ``job_id`` (executed on a worker thread)."""
    store = get_job_store()
    try:
        _run_pipeline(store, job_id)
    except Exception as exc:  # noqa: BLE001 - surface any failure to the client
        logger.exception("Job %s failed.", job_id)
        try:
            store.append_log(job_id, f"ERROR: {exc}")
            store.update(
                job_id,
                status=JobStatus.FAILED.value,
                step=JobStep.FAILED.value,
                error=str(exc),
            )
        except KeyError:
            logger.error("Cannot record failure for unknown job %s.", job_id)


def _run_pipeline(store: JobStore, job_id: str) -> None:
    """Execute the pipeline stages, updating job state as it progresses."""
    source = storage.source_dir(job_id)
    output = storage.output_dir(job_id)
    output.mkdir(parents=True, exist_ok=True)

    # -- Stage 1: validating_inputs ---------------------------------------
    store.update(
        job_id,
        status=JobStatus.RUNNING.value,
        step=JobStep.VALIDATING_INPUTS.value,
        progress=5,
    )
    store.append_log(job_id, "Validating uploaded inputs.")

    files = storage.list_source_files(job_id)
    if not files:
        raise ValueError("No source files found in the job's source/ directory.")
    unsupported = [
        p.name for p in files if p.suffix.lower() not in settings.allowed_extensions
    ]
    if unsupported:
        raise ValueError(f"Unsupported source file(s): {', '.join(unsupported)}")

    file_names = [p.name for p in files]
    store.update(job_id, source_files=file_names, progress=20)
    store.append_log(job_id, f"Validated {len(file_names)} source file(s).")

    # -- Stage 2: generating_manifest -------------------------------------
    store.update(job_id, step=JobStep.GENERATING_MANIFEST.value, progress=30)
    store.append_log(job_id, "Generating manifest.json.")

    fields = storage.read_input_fields(job_id)
    manifest = build_manifest(fields, source_files=file_names)
    manifest_path = storage.write_manifest(job_id, manifest)
    store.update(job_id, manifest=manifest, progress=55)
    store.append_log(job_id, f"Wrote manifest to {manifest_path}.")

    # -- Stage 3: ingesting_documents -------------------------------------
    store.update(job_id, step=JobStep.INGESTING_DOCUMENTS.value, progress=60)
    store.append_log(job_id, "Starting document ingestion.")

    result = run_ingestion_step(
        job_id, source, output, on_log=lambda message: store.append_log(job_id, message)
    )
    if result.get("status") == "failed":
        raise RuntimeError(result.get("message") or "Document ingestion failed.")

    database_path = result.get("database_path")
    store.update(job_id, progress=70)

    # -- Stage 4: building_android (optional, opt-in) ----------------------
    android_info: Optional[Dict[str, Optional[str]]] = None
    if settings.enable_android_build:
        store.update(job_id, step=JobStep.BUILDING_ANDROID.value, progress=80)
        store.append_log(job_id, "Building Android package (ENABLE_ANDROID_BUILD=true).")
        if not database_path:
            raise RuntimeError(
                "Android packaging needs a knowledge.db, but ingestion produced none."
            )
        android_info = android_builder.build_android_package(
            job_id,
            output,
            manifest_path,
            Path(database_path),
            on_log=lambda message: store.append_log(job_id, message),
        )
    else:
        store.append_log(job_id, "Android packaging disabled (set ENABLE_ANDROID_BUILD=true).")

    # -- Stage 5: completed ------------------------------------------------
    output_files = [p.name for p in storage.list_output_files(job_id)]
    output_info = {
        "manifest_path": str(manifest_path),
        "database_path": database_path,
        "output_files": output_files,
        "download_url": f"/api/jobs/{job_id}/output/manifest.json",
        "database_url": (
            f"/api/jobs/{job_id}/output/{Path(database_path).name}"
            if database_path
            else None
        ),
        "android_artifact_path": android_info.get("artifact_path") if android_info else None,
        "android_artifact_url": (
            f"/api/jobs/{job_id}/output/{android_info['artifact_name']}"
            if android_info
            else None
        ),
        "android_build_task": android_info.get("task") if android_info else None,
    }
    store.update(
        job_id,
        status=JobStatus.COMPLETED.value,
        step=JobStep.COMPLETED.value,
        progress=100,
        output=output_info,
    )
    store.append_log(job_id, "Job completed successfully.")
