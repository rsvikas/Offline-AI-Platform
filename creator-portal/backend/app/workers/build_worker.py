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

import importlib.util
import logging
import os
import re
import shlex
import subprocess
import sys
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from app.config import settings
from app.models.schemas import JobStatus, JobStep
from app.services import (
    android_builder,
    db_jsons,
    live_text,
    llm_enrichment,
    storage,
    vision,
)
from app.services.job_store import JobStore, get_job_store
from app.services.manifest_builder import suggest_manifest

logger = logging.getLogger(__name__)

LogFn = Callable[[str], None]

_executor: Optional[ThreadPoolExecutor] = None
_executor_lock = threading.Lock()


class _JobCancelled(Exception):
    """Internal signal that a job's cancelled flag was set mid-run.

    Never reaches the client: the cancel endpoint (or startup recovery) already
    parked the job in the terminal ``cancelled`` state.
    """


def _is_cancelled(store: JobStore, job_id: str) -> bool:
    """True when the job's cancelled flag is set (also true after a restart)."""
    try:
        record = store.get(job_id)
    except Exception:  # noqa: BLE001 - a lookup failure must not crash the worker
        return False
    return bool(record is not None and record.cancelled)


def _raise_if_cancelled(store: JobStore, job_id: str) -> None:
    """Stop the current stage when the job has been cancelled."""
    if _is_cancelled(store, job_id):
        raise _JobCancelled(job_id)


# ---------------------------------------------------------------------------
# Failure reporting: every backend failure reaches the job log with its frames
# ---------------------------------------------------------------------------
def _failure_context(record: Optional[JobRecord]) -> str:
    """A one-line context for a failure: stage, file and page."""
    if record is None:
        return "stage=unknown"
    bits = [f"stage={record.step or 'unknown'}"]
    if record.file_name:
        bits.append(f"file={record.file_name}")
    if record.file_index and record.total_files:
        bits.append(f"file {record.file_index} of {record.total_files}")
    if record.page_done or record.page_total:
        bits.append(f"page={record.page_done or 0} of {record.page_total or '?'}")
    if record.step_detail:
        bits.append(f"detail={record.step_detail}")
    return ", ".join(bits)


def _log_failure_with_trace(
    store: JobStore,
    job_id: str,
    message: str,
    exc: Optional[BaseException] = None,
    *,
    stage: str = "",
) -> str:
    """Append a failure entry WITH its full stack trace to the job log.

    The trace is embedded in the message text rather than passed as
    ``exc_info``: the job log stores ``record.getMessage()``, so an ``exc_info``
    traceback would never reach the UI. The entry is a single multi-line log line
    (stored and rendered verbatim, never truncated) and it names the stage, the
    file and the page the backend was on.
    """
    trace = traceback.format_exc()
    if not trace.strip() or trace.strip() == "NoneType: None":
        if exc is not None:
            try:
                trace = "".join(
                    traceback.format_exception(type(exc), exc, exc.__traceback__)
                ).rstrip()
            except Exception:  # pragma: no cover - a hostile traceback must not fail a job
                trace = ""
        else:
            trace = ""
    try:
        record = store.get(job_id)
    except Exception:  # noqa: BLE001 - the context is best effort
        record = None
    context = _failure_context(record)
    if stage:
        context = f"stage={stage}, {context}"
    text = f"ERROR: {message}\nContext: {context}"
    if trace:
        text = f"{text}\n{trace}"
    logger.error("Job %s failed: %s", job_id, text)
    try:
        store.append_log(job_id, text)
    except KeyError:
        logger.error("Cannot record failure for unknown job %s.", job_id)
    return text


def _stage_done(store: JobStore, job_id: str, stage: str, started: float) -> None:
    """Log how long one pipeline stage took (part of the per-step detail)."""
    try:
        store.append_log(
            job_id, f"Stage {stage} finished in {time.perf_counter() - started:.1f}s."
        )
    except KeyError:  # pragma: no cover - the job always exists while it runs
        pass


# ---------------------------------------------------------------------------
# Rich progress: the builder reports the file/page it is on through its log
# lines, so each line is folded into a tracker and the derived fields are
# mirrored onto the job record (file_name, page_done, step_detail, ETA, ...).
# ---------------------------------------------------------------------------
#: Stage wording, in pipeline order (the first match in a line wins).
_STEP_DETAIL_PATTERNS = (
    (re.compile(r"\bextract(?:ing|ion)?\b", re.IGNORECASE), "Extracting"),
    (re.compile(r"\bocr\b", re.IGNORECASE), "OCR"),
    (re.compile(r"\bspell(?:ing|check|checking)?\b", re.IGNORECASE), "Spelling"),
    (re.compile(r"\bchunk(?:ing|s|ed)?\b", re.IGNORECASE), "Chunking"),
    (re.compile(r"\bembed(?:ding|dings)?\b", re.IGNORECASE), "Embedding"),
)
_PAGE_RE = re.compile(r"page\s+(\d+)\s*(?:of|/)\s*(\d+)", re.IGNORECASE)
_FILE_RE = re.compile(r"file\s+(\d+)\s+of\s+(\d+)\s*[:\-]\s*(.+?)(?:\s+-\s+|$)", re.IGNORECASE)


class _ProgressTracker:
    """Derives the rich progress fields from the builder's plain log lines.

    Every field is optional: a line that cannot be parsed leaves the previous
    value in place. ``elapsed_seconds`` / ``pages_per_second`` / ``eta_seconds``
    are computed from ``page_done`` and the wall-clock time since the tracker was
    created, so ``eta_seconds`` is ``remaining_pages / rate`` while the rate is
    positive.
    """

    def __init__(self, total_files: int = 0) -> None:
        self.total_files: Optional[int] = total_files or None
        self.file_name: Optional[str] = None
        self.file_index: Optional[int] = None
        self.page_done: Optional[int] = None
        self.page_total: Optional[int] = None
        self.step_detail: Optional[str] = None
        self.started_at = time.monotonic()

    def observe(self, message: str) -> bool:
        """Fold one log line in; returns ``True`` when a field changed."""
        text = (message or "").strip()
        if not text:
            return False
        lowered = text.lower()
        changed = False

        # The OCR toolchain banner merely names the tools; it is not a progress
        # line, so it must never set the current step.
        if "toolchain" not in lowered:
            for pattern, label in _STEP_DETAIL_PATTERNS:
                if self.step_detail != label and pattern.search(text):
                    self.step_detail = label
                    changed = True
                    break

        page = _PAGE_RE.search(text)
        if page:
            done, total = int(page.group(1)), int(page.group(2))
            if total > 0 and (self.page_done, self.page_total) != (done, total):
                self.page_done, self.page_total = done, total
                changed = True

        match = _FILE_RE.search(text)
        if match:
            index, total, name = int(match.group(1)), int(match.group(2)), match.group(3).strip()
            if total > 0 and self.total_files != total:
                self.total_files = total
                changed = True
            if name and (self.file_index, self.file_name) != (index, name):
                self.file_index, self.file_name = index, name
                changed = True
        return changed

    def snapshot(self) -> Dict[str, Any]:
        """Return the progress fields to persist (elapsed/rate/ETA included)."""
        elapsed = max(0.0, time.monotonic() - self.started_at)
        rate: Optional[float] = None
        eta: Optional[float] = None
        if self.page_done and self.page_done > 0 and elapsed > 0:
            rate = self.page_done / elapsed
            if rate > 0 and self.page_total and self.page_total > self.page_done:
                eta = (self.page_total - self.page_done) / rate
        return {
            "file_name": self.file_name,
            "file_index": self.file_index,
            "total_files": self.total_files,
            "page_done": self.page_done,
            "page_total": self.page_total,
            "step_detail": self.step_detail,
            "elapsed_seconds": round(elapsed, 1),
            "pages_per_second": round(rate, 3) if rate else None,
            "eta_seconds": round(eta, 1) if eta is not None else None,
        }


def _progress_logger(store: JobStore, job_id: str, tracker: _ProgressTracker) -> LogFn:
    """Append each log line to the job and fold it into the progress tracker.

    The same line also feeds the live extracted-text store (metadata only: page
    starts, Step 1B batches - never page text) and the progress bar, so the bar
    moves with pages/batches instead of sitting still at one number.
    """

    def log(message: str) -> None:
        _raise_if_cancelled(store, job_id)
        store.append_log(job_id, message)
        changed = tracker.observe(message)
        if live_text.observe_log(job_id, message):
            changed = True
        if changed:
            store.update(job_id, **tracker.snapshot(), **_live_progress(store, job_id, tracker))

    return log


#: The ingestion step owns this slice of the overall progress bar.
INGESTION_PROGRESS_START = 60
INGESTION_PROGRESS_END = 74


def _ingestion_progress(tracker: _ProgressTracker, fraction: Optional[float]) -> int:
    """Overall progress (60-74) from the page/batch fraction of ingestion.

    A bar that only jumps 60 -> 70 looks stuck; this makes it advance with every
    finished page and every Step 1B window, and it never exceeds the step's slice.
    """
    start, end = INGESTION_PROGRESS_START, INGESTION_PROGRESS_END
    if fraction is None:
        done = int(tracker.page_done or 0)
        total = int(tracker.page_total or 0)
        fraction = (done / total) if total else 0.0
    fraction = max(0.0, min(1.0, float(fraction or 0.0)))
    return int(round(start + (end - start) * fraction))


def _live_progress(
    store: JobStore, job_id: str, tracker: _ProgressTracker
) -> Dict[str, Any]:
    """The live fields a log line may refresh (progress, note, page count).

    The bar is only moved while the job is actually ingesting documents: a later
    stage that happens to mention "page" or "chunk" must never pull the progress
    back into the ingestion slice.
    """
    fields: Dict[str, Any] = {
        "stage_note": live_text.stage_note(job_id) or None,
        "text_pages": len(live_text.pages(job_id)),
    }
    try:
        record = store.get(job_id)
    except Exception:  # noqa: BLE001 - a lookup failure must not stop a build
        record = None
    if record is not None and record.step == JobStep.INGESTING_DOCUMENTS.value:
        fields["progress"] = _ingestion_progress(
            tracker, live_text.progress_fraction(job_id)
        )
    return fields

#: The embedding model the builder and the Android app both lock to.
DEFAULT_EMBEDDING_MODEL = "sentence-transformers/all-MiniLM-L6-v2"

# ---------------------------------------------------------------------------
# Runtime-2: one process, one copy of each model.
#
# Ingestion runs IN-PROCESS here, so the embedding model is loaded once for the
# whole portal and reused by every job - the old subprocess ingestion made a
# child interpreter load its own copy for every single build. The local GGUF
# backend is the other process-wide singleton (``llm_enrichment``); ingestion,
# enrichment and manifest inference all share these two objects, and neither is
# unloaded per job or per chunk.
# ---------------------------------------------------------------------------
_embedding_models: Dict[str, Any] = {}
_embedding_models_lock = threading.Lock()

#: Imported builder modules, keyed by resolved script path (import once, reuse).
_builder_modules: Dict[str, Any] = {}
_builder_modules_lock = threading.Lock()


def _load_embedding_model(model_name: str):
    """Import sentence-transformers and load the model (the one slow step)."""
    from sentence_transformers import SentenceTransformer

    return SentenceTransformer(model_name)


def get_embedding_model(model_name: str):
    """Return the process-wide embedding model, loading it once per name.

    Never unloaded per job (or per chunk): like the GGUF backend loaded at
    startup, it stays in RAM for the whole portal lifetime.
    """
    with _embedding_models_lock:
        model = _embedding_models.get(model_name)
        if model is None:
            logger.info("Loading embedding model into RAM (once): %s", model_name)
            model = _load_embedding_model(model_name)
            _embedding_models[model_name] = model
        return model


def reset_embedding_model() -> None:
    """Forget the cached embedding model (tests only)."""
    with _embedding_models_lock:
        _embedding_models.clear()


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


def _enrichment_config():
    """Return the local LLM enrichment config from settings (never raises)."""
    try:
        return llm_enrichment.EnrichmentConfig.from_settings(settings)
    except Exception as exc:  # noqa: BLE001 - enrichment is optional
        logger.warning(
            "Could not read the LLM enrichment settings (%s); enrichment stays off.", exc
        )
        return llm_enrichment.EnrichmentConfig(enabled=False)


def _enrichment_suggestions(generated, config):
    """Infer the role + ground persona/rules drafts; returns ``(suggestions, audit)``.

    The persona is named by the local model from the pack's own titles, top terms
    and sample chunks (``llm_enrichment.draft_role_persona``) - the pipeline holds
    no domain keyword list, and no rule maps a word to a role. A draft that is not
    grounded in that evidence is dropped, so the deterministic manifest wording
    (or ``manifest_builder``'s generic template) stands instead.
    """
    if config is None or not config.enabled:
        return None, None
    grounding = {
        "titles": list(generated.titles),
        "top_terms": list(generated.top_terms),
        "citation_labels": dict(generated.citation_labels),
        "sample_chunks": list(generated.sample_chunks),
    }
    try:
        drafted, questions, role_audit = llm_enrichment.draft_role_persona(grounding, config)
    except llm_enrichment.EnrichmentBlockedError as exc:
        # The persona could not be inferred: pause the job instead of shipping a
        # generic persona. The payload carries what a retry needs.
        raise db_jsons.EnrichmentBlocked(
            exc.message,
            {"message": exc.message, "persona_failed": True, "grounding": grounding},
        ) from exc
    except Exception as exc:  # noqa: BLE001 - the draft must never fail a build
        logger.warning("LLM role inference failed (%s); keeping the deterministic values.", exc)
        drafted, questions, role_audit = None, [], {}
    try:
        persona, rules, audit = llm_enrichment.suggest_persona_and_rules(
            drafted, None, grounding, config
        )
    except Exception as exc:  # noqa: BLE001 - grounding must never fail a build
        logger.warning(
            "LLM persona/rules grounding failed (%s); keeping the deterministic values.", exc
        )
        persona, rules, audit = None, None, {}

    # The role audit explains *why* a persona was or was not applied. It is kept
    # for the operator log and the sidecar's flags - never in a pack artefact.
    audit = dict(audit or {})
    audit["role_backend"] = role_audit.get("backend", "")
    audit["role_model"] = role_audit.get("model", "")
    audit["role_reasons"] = list(role_audit.get("reasons") or ())
    audit["primary_subject"] = role_audit.get("primary_subject") or ""
    audit["sample_questions"] = len(questions)
    logger.info(
        "Role inference: applied=%s role_words=%s primary_subject=%r reasons=%s.",
        persona is not None,
        (persona or {}).get("terms") or [],
        audit.get("primary_subject") or "",
        audit["role_reasons"],
    )

    if persona is None and rules is None and not questions:
        return None, audit
    audit_info = generated.enrichment or {}
    suggestions = {
        "persona": persona,
        "rules": rules,
        "primary_subject": audit.get("primary_subject") or "",
        "sample_questions": questions,
        "backend": audit_info.get("backend", ""),
        "model": audit_info.get("model", ""),
    }
    return suggestions, audit


def _quote(value: object) -> str:
    """Double-quote an argument so paths containing spaces survive tokenisation."""
    return f'"{value}"'


def _ocr_overrides() -> Dict[str, str]:
    """The OCR environment overrides resolved from settings.

    ``TESSERACT_CMD`` / ``POPPLER_PATH`` come from the resolved settings (explicit
    env override -> repo-relative ``tools/ocr`` bundle -> PATH), and both tool
    directories are prepended to ``PATH`` so the builder and the binaries it
    launches find each other without any machine-specific path.

    The lookup is defensive (``getattr``): a settings stand-in without the OCR
    fields simply leaves the environment untouched.
    """
    overrides: Dict[str, str] = {}
    tesseract = getattr(settings, "ocr_tesseract_cmd", None)
    poppler = getattr(settings, "ocr_poppler_path", None)
    directories: List[str] = []
    if tesseract:
        overrides["TESSERACT_CMD"] = str(tesseract)
        directories.append(str(Path(tesseract).parent))
    if poppler:
        overrides["POPPLER_PATH"] = str(poppler)
        directories.append(str(poppler))
    if directories:
        existing = os.environ.get("PATH", "")
        overrides["PATH"] = os.pathsep.join(directories + ([existing] if existing else []))
    return overrides


def _ingestion_environment() -> Dict[str, str]:
    """Environment for the ingestion subprocess: OCR toolchain + PATH."""
    env = dict(os.environ)
    env.update(_ocr_overrides())
    return env


#: Signature of the OCR overrides last applied to this process (see below).
_ocr_environment_signature: Optional[tuple] = None


def _ensure_ocr_environment() -> None:
    """Apply the resolved OCR toolchain to THIS process (in-process ingestion).

    A subprocess receives the overrides through ``env=``; an in-process build has
    to put them in ``os.environ`` so the extractors' own tesseract/poppler
    discovery - and the binaries they launch - see exactly the same tools.
    Idempotent, and re-applied when the resolved overrides change.
    """
    global _ocr_environment_signature
    overrides = _ocr_overrides()
    signature = tuple(sorted(overrides.items()))
    if signature == _ocr_environment_signature:
        return
    for key, value in overrides.items():
        os.environ[key] = value
    _ocr_environment_signature = signature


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


def _module_file(module: Any) -> Optional[str]:
    """The resolved ``__file__`` of an imported module, or ``None``."""
    path = getattr(module, "__file__", None)
    if not path:
        return None
    try:
        return str(Path(path).resolve())
    except OSError:  # pragma: no cover - defensive
        return None


def _load_builder_module(builder: Path) -> Optional[Any]:
    """Import the in-repo builder in-process, or ``None`` when it cannot load.

    Runtime-2: importing the builder here (instead of running it as a child
    process) is what lets ingestion reuse the portal's already-loaded models. A
    builder that only offers a CLI is still supported - the caller falls back to
    the subprocess path when this returns a module without ``build_database``.
    """
    builder = Path(builder)
    if not builder.is_file():
        return None
    key = str(builder.resolve())
    with _builder_modules_lock:
        cached = _builder_modules.get(key)
        if cached is not None:
            return cached

    name = builder.stem or "portal_ingestion_builder"
    module: Optional[Any] = None
    existing = sys.modules.get(name)
    if existing is not None and _module_file(existing) == key:
        module = existing
    else:
        try:
            spec = importlib.util.spec_from_file_location(name, builder)
            if spec is not None and spec.loader is not None:
                module = importlib.util.module_from_spec(spec)
                sys.modules[name] = module
                spec.loader.exec_module(module)
        except Exception as exc:  # noqa: BLE001 - a broken builder must not crash the worker
            logger.warning("Could not import the in-process builder %s: %s", builder, exc)
            sys.modules.pop(name, None)
            module = None

    if module is not None:
        with _builder_modules_lock:
            _builder_modules[key] = module
    return module


def _builder_callbacks(module: Any, job_id: str) -> Dict[str, Any]:
    """The live-text callbacks the builder actually accepts (signature-checked)."""
    import inspect

    hooks = live_text.callbacks(job_id)
    try:
        parameters = inspect.signature(module.build_database).parameters
    except (TypeError, ValueError):  # pragma: no cover - exotic callables
        return {}
    return {name: hook for name, hook in hooks.items() if name in parameters}


def _run_builder_in_process(
    job_id: str, source: Path, output: Path, module: Any, log: LogFn
) -> Dict[str, Optional[str]]:
    """Run the in-repo builder inside THIS process (Runtime-2, no subprocess).

    The builder receives the portal's process-wide embedding model and the GGUF
    backend loaded at startup, so a build never loads a second copy of either.
    """
    log("Running ingestion in-process: the loaded models are reused (no child process).")
    _ensure_ocr_environment()
    log(
        "OCR toolchain: tesseract={} poppler={}".format(
            os.environ.get("TESSERACT_CMD") or "not found",
            os.environ.get("POPPLER_PATH") or "not found",
        )
    )

    model_name = str(getattr(module, "MODEL_NAME", DEFAULT_EMBEDDING_MODEL))
    try:
        model = get_embedding_model(model_name)
    except Exception as exc:  # noqa: BLE001 - a missing dependency fails the step
        return _ingestion_failure(
            log,
            f"Could not load the embedding model ({model_name}): {exc}\n"
            f"{traceback.format_exc().rstrip()}",
        )

    # The same singleton enrichment and manifest inference use: nothing is loaded
    # (or unloaded) per job. ``enabled=False`` (tests only) returns (None, "").
    backend, llm_error = llm_enrichment.load_local_backend(_enrichment_config())
    if llm_error:
        log(f"WARNING: the local model is unavailable ({llm_error}); ingestion continues.")

    db_name = str(getattr(module, "DB_NAME", "knowledge.db"))
    # Live per-page text + Step 1B diffs, but only for a builder that offers the
    # hooks (an older/foreign builder simply gets no extra keyword arguments).
    extra = _builder_callbacks(module, job_id)
    try:
        summary = module.build_database(
            source, output / db_name, model=model, backend=backend, on_log=log, **extra
        )
    except Exception as exc:  # noqa: BLE001 - any builder failure fails the step
        return _ingestion_failure(
            log,
            f"In-process ingestion failed: {exc}\n{traceback.format_exc().rstrip()}",
        )

    database_path = _find_database(output)
    if database_path is None:
        return _ingestion_failure(
            log, f"In-process ingestion produced no {db_name} in {output}."
        )
    counts = summary if isinstance(summary, dict) else {}
    message = (
        "Document ingestion completed successfully (in-process): "
        f"{counts.get('documents', 0)} document(s), {counts.get('chunks', 0)} chunk(s)."
    )
    log(message)
    return {"status": "succeeded", "message": message, "database_path": str(database_path)}


def run_ingestion_step(
    job_id: str,
    source: Path,
    output: Path,
    on_log: Optional[LogFn] = None,
) -> Dict[str, Optional[str]]:
    """Integration hook that runs the knowledge-DB builder for a job.

    Runtime-2: the in-repo builder runs **in this process**, so the embedding model
    and the local GGUF backend are loaded once and shared by ingestion, enrichment
    and manifest inference - a child interpreter would hold a second copy of both
    in RAM for every build. An explicit ``INGESTION_COMMAND`` still runs as a
    subprocess, and a builder script that only offers a CLI falls back to one too.

    Returns a dict with ``status`` (``succeeded`` / ``skipped`` / ``failed``),
    a human-readable ``message`` and an optional ``database_path``.
    """
    log: LogFn = on_log or (lambda message: None)

    # 1. An explicit command is an arbitrary external program: always a subprocess.
    if settings.ingestion_command:
        return _run_ingestion_command(job_id, source, output, log)

    # 2. The in-repo builder: prefer the in-process entry point when it has one.
    builder = Path(settings.builder_script)
    module = _load_builder_module(builder)
    if module is not None and callable(getattr(module, "build_database", None)):
        return _run_builder_in_process(job_id, source, output, module, log)

    # 3. A builder that only offers a CLI: run it as a subprocess (unchanged).
    if builder.is_file():
        return _run_ingestion_command(job_id, source, output, log)

    message = (
        "No ingestion command configured and no in-repo builder found at "
        f"'{settings.builder_script}'. Set INGESTION_COMMAND or BUILDER_SCRIPT "
        "to enable ingestion; manifest.json was still generated."
    )
    logger.warning("Job %s: %s", job_id, message)
    log(message)
    return {"status": "skipped", "message": message, "database_path": None}


def _run_ingestion_command(
    job_id: str, source: Path, output: Path, log: LogFn
) -> Dict[str, Optional[str]]:
    """Run the resolved ingestion command as a subprocess (external / CLI-only).

    Kept for an explicit ``INGESTION_COMMAND`` and for a builder script that only
    offers a command line: both need their own interpreter, so they cannot share
    this process's loaded models.
    """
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
    ingestion_env = _ingestion_environment()
    log(
        "OCR toolchain: tesseract={} poppler={}".format(
            ingestion_env.get("TESSERACT_CMD") or "not found",
            ingestion_env.get("POPPLER_PATH") or "not found",
        )
    )
    try:
        completed = subprocess.run(
            shlex.split(rendered),
            capture_output=True,
            text=True,
            timeout=settings.ingestion_timeout_seconds,
            check=False,
            env=ingestion_env,
        )
    except FileNotFoundError as exc:
        return _ingestion_failure(log, f"Ingestion command not found: {exc}")
    except subprocess.TimeoutExpired:
        return _ingestion_failure(
            log,
            f"Ingestion command timed out after {settings.ingestion_timeout_seconds}s.",
        )
    except OSError as exc:
        return _ingestion_failure(
            log,
            f"Could not start ingestion command: {exc}\n"
            f"{traceback.format_exc().rstrip()}",
        )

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
    except _JobCancelled:
        logger.info("Job %s stopped: cancelled by the creator.", job_id)
    except Exception as exc:  # noqa: BLE001 - surface any failure to the client
        if _is_cancelled(store, job_id):
            # The builder may have wrapped the cancellation signal; the job is
            # already parked as cancelled, so never overwrite it with a failure.
            logger.info("Job %s stopped after cancellation: %s", job_id, exc)
            return
        logger.error("Job %s failed.", job_id)
        try:
            # The full stack trace goes into the job log (multi-line, verbatim),
            # together with the stage / file / page the backend was on.
            _log_failure_with_trace(store, job_id, str(exc), exc)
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
    # A job cancelled while it was still queued must not flip back to RUNNING.
    _raise_if_cancelled(store, job_id)
    source = storage.source_dir(job_id)
    output = storage.output_dir(job_id)
    output.mkdir(parents=True, exist_ok=True)

    # -- Stage 1: validating_inputs ---------------------------------------
    stage_started = time.perf_counter()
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
    # The builder reports the file/page it is on through its log lines; folding
    # them into the tracker is what produces the rich progress fields.
    tracker = _ProgressTracker(total_files=len(file_names))
    log = _progress_logger(store, job_id, tracker)
    store.update(
        job_id, source_files=file_names, total_files=len(file_names), progress=20
    )
    store.append_log(job_id, f"Validated {len(file_names)} source file(s).")
    _stage_done(store, job_id, "validating_inputs", stage_started)
    _raise_if_cancelled(store, job_id)

    # -- Stage 2: generating_manifest -------------------------------------
    stage_started = time.perf_counter()
    store.update(job_id, step=JobStep.GENERATING_MANIFEST.value, progress=30)
    store.append_log(job_id, "Generating manifest.json.")

    fields = storage.read_input_fields(job_id)
    manifest = suggest_manifest(fields, source_files=file_names)
    manifest_path = storage.write_manifest(job_id, manifest)
    store.update(job_id, manifest=manifest, progress=55)
    store.append_log(job_id, f"Wrote manifest to {manifest_path}.")
    store.append_log(
        job_id,
        "Manifest candidates: "
        f"role_persona={manifest.get('role_persona_source')} "
        f"domain_rules={manifest.get('domain_rules_source')} "
        "(auto values are suggestions until reviewed).",
    )
    _stage_done(store, job_id, "generating_manifest", stage_started)
    _raise_if_cancelled(store, job_id)

    # -- Stage 3: ingesting_documents -------------------------------------
    stage_started = time.perf_counter()
    store.update(job_id, step=JobStep.INGESTING_DOCUMENTS.value, progress=60)
    store.append_log(
        job_id,
        f"Starting document ingestion: {len(file_names)} file(s) - "
        "per-page and per-engine detail follows.",
    )
    _raise_if_cancelled(store, job_id)

    # Fresh live-text state for this build, mirrored into the job's output folder
    # so the panel can read it even after a restart. The vision status comes from
    # the extractor's own configuration - the UI never has to guess it.
    live_text.reset(job_id)
    live_text.attach_store_dir(job_id, storage.job_dir(job_id))
    store.update(job_id, vision=vision.status(refresh=True), stage_note=None, text_pages=0)
    live_text.start_heartbeat(job_id, log)
    try:
        result = run_ingestion_step(job_id, source, output, on_log=log)
    finally:
        live_text.stop_heartbeat(job_id)
        live_text.persist(job_id)
    _stage_done(store, job_id, "ingesting_documents", stage_started)
    # A cancellation mid-ingestion may surface as a wrapped builder failure, so
    # check the flag before trusting the result.
    _raise_if_cancelled(store, job_id)
    if result.get("status") == "failed":
        raise RuntimeError(result.get("message") or "Document ingestion failed.")

    database_path = result.get("database_path")
    store.update(job_id, progress=70)

    # -- Stage 4: documents.json + aliases.json (build_db_jsons.py) --------
    # The database built above is the mining source, so every synonym candidate
    # cites a real chunk id. Candidates land as status="auto" and are ignored by
    # the app until a creator approves them.
    store.append_log(job_id, "Generating documents.json and aliases.json.")
    enrichment_config = _enrichment_config()
    _raise_if_cancelled(store, job_id)
    try:
        generated = db_jsons.generate_document_json(
            source,
            output,
            knowledge_db=Path(database_path) if database_path else None,
            enrichment=enrichment_config,
        )
    except db_jsons.EnrichmentBlocked as exc:
        # The model could not check the pack: pause instead of guessing.
        _pause_for_llm_retry(store, job_id, exc)
        return
    _raise_if_cancelled(store, job_id)
    store.append_log(
        job_id,
        f"Wrote {generated.documents_path.name} ({generated.document_count} document(s)) "
        f"and {generated.aliases_path.name}: {generated.synonym_count} synonym candidate(s), "
        f"{generated.auto_synonym_count} auto.",
    )
    if generated.enrichment:
        store.append_log(
            job_id,
            "Local LLM enrichment: "
            f"status={generated.enrichment.get('status')} "
            f"backend={generated.enrichment.get('backend')} "
            f"model={generated.enrichment.get('model')} "
            f"kept={generated.enrichment.get('kept')} "
            f"flagged={len(generated.enrichment.get('dropped') or [])} "
            f"quality={(generated.enrichment.get('quality') or {}).get('status')}.",
        )

    # Persona / rules suggestions get better once the corpus exists: re-run them
    # with the mined terms and citation labels, then rewrite the manifest. A
    # creator-supplied value is never overwritten (see manifest_builder), and a
    # grounding failure only logs a WARNING.
    try:
        suggestions, suggestion_audit = _enrichment_suggestions(generated, enrichment_config)
    except db_jsons.EnrichmentBlocked as exc:
        # The persona could not be inferred: pause instead of shipping a generic one.
        _pause_for_llm_retry(store, job_id, exc)
        return
    enriched = suggest_manifest(
        fields,
        source_files=file_names,
        titles=generated.titles,
        top_terms=generated.top_terms,
        citation_labels=generated.citation_labels,
        suggestions=suggestions,
    )
    if enriched != manifest:
        manifest = enriched
        manifest_path = storage.write_manifest(job_id, manifest)
        store.update(job_id, manifest=manifest)
        store.append_log(
            job_id,
            "Manifest candidates refreshed from the corpus: "
            f"role_persona={manifest.get('role_persona_source')} "
            f"domain_rules={manifest.get('domain_rules_source')}.",
        )
    # Only updates an existing audit sidecar; never creates one when enrichment
    # never ran, and never stages it into the APK.
    db_jsons.update_enrichment_sidecar(output, suggestion_audit)
    store.update(job_id, progress=74)
    _raise_if_cancelled(store, job_id)

    # -- Stage 5: optional review pause ------------------------------------
    # ``review_before_build`` lets a creator inspect/edit manifest.json and
    # aliases.json before the (slow) Android packaging stage runs; the job
    # resumes through POST /api/jobs/{job_id}/continue-build.
    if _wants_review(fields):
        store.update(
            job_id,
            status=JobStatus.RUNNING.value,
            step=JobStep.AWAITING_REVIEW.value,
            progress=75,
            output=_build_output_info(job_id, manifest_path, database_path),
        )
        store.append_log(
            job_id,
            "Paused for review. Edit manifest.json / aliases.json via "
            f"PUT /api/jobs/{job_id}/review, then POST /api/jobs/{job_id}/continue-build.",
        )
        return

    # -- Stage 6: Android packaging (optional) + completion -----------------
    _finish_build(store, job_id)


def _wants_review(fields: Dict[str, Any]) -> bool:
    """True when the submission asked to review the JSONs before packaging."""
    return storage.wants_review(fields)


def _pause_for_llm_retry(
    store: JobStore, job_id: str, exc: "db_jsons.EnrichmentBlocked"
) -> None:
    """Pause a job whose local-model check could not finish (it never guesses).

    The retry payload is written first so ``POST /api/jobs/{job_id}/retry-llm`` can
    re-run *only* the failed work; the review endpoints stay open meanwhile so a
    creator can also edit the JSONs by hand.
    """
    _raise_if_cancelled(store, job_id)
    output = storage.output_dir(job_id)
    db_jsons.write_retry_payload(output, exc.payload)
    manifest_path = output / "manifest.json"
    found = _find_database(output)
    store.update(
        job_id,
        status=JobStatus.RUNNING.value,
        step=JobStep.AWAITING_LLM_RETRY.value,
        progress=72,
        error=exc.message,
        output=_build_output_info(job_id, manifest_path, str(found) if found else None),
    )
    store.append_log(
        job_id,
        f"{exc.message} POST /api/jobs/{job_id}/retry-llm retries only the failed "
        "work; the review endpoints stay open so the JSONs can be edited by hand.",
    )


def _build_output_info(
    job_id: str,
    manifest_path: Path,
    database_path: Optional[str],
    android_info: Optional[Dict[str, Optional[str]]] = None,
) -> Dict[str, Optional[str]]:
    """Describe the artefacts produced so far for ``job_id``."""
    output = storage.output_dir(job_id)
    aliases_path = output / db_jsons.ALIASES_NAME
    documents_path = output / db_jsons.DOCUMENTS_NAME
    return {
        "manifest_path": str(manifest_path),
        "database_path": database_path,
        "aliases_path": str(aliases_path) if aliases_path.is_file() else None,
        "aliases_url": (
            f"/api/jobs/{job_id}/output/{aliases_path.name}" if aliases_path.is_file() else None
        ),
        "documents_path": str(documents_path) if documents_path.is_file() else None,
        "documents_url": (
            f"/api/jobs/{job_id}/output/{documents_path.name}"
            if documents_path.is_file()
            else None
        ),
        # The LLM enrichment sidecar is an audit artefact, not a pack artefact:
        # it is never advertised in ``output_files`` (and never staged into the APK).
        "output_files": [
            name
            for name in (p.name for p in storage.list_output_files(job_id))
            if name != db_jsons.ENRICHMENT_NAME
        ],
        "download_url": f"/api/jobs/{job_id}/output/manifest.json",
        "database_url": (
            f"/api/jobs/{job_id}/output/{Path(database_path).name}" if database_path else None
        ),
        "android_artifact_path": android_info.get("artifact_path") if android_info else None,
        "android_artifact_url": (
            f"/api/jobs/{job_id}/output/{android_info['artifact_name']}" if android_info else None
        ),
        "android_build_task": android_info.get("task") if android_info else None,
    }


def _finish_build(store: JobStore, job_id: str) -> None:
    """Run the optional Android packaging stage, then mark the job completed.

    Shared by the straight-through pipeline and the post-review
    :func:`continue_build`, so both paths package (or skip) identically.
    """
    _raise_if_cancelled(store, job_id)
    output = storage.output_dir(job_id)
    manifest_path = output / "manifest.json"
    # ``output`` is JSON-serialized in the job state, so keep the path a string.
    found_database = _find_database(output)
    database_path = str(found_database) if found_database else None

    android_info: Optional[Dict[str, Optional[str]]] = None
    if settings.enable_android_build:
        store.update(job_id, step=JobStep.BUILDING_ANDROID.value, progress=80)
        store.append_log(job_id, "Building Android package (ENABLE_ANDROID_BUILD=true).")
        if not database_path:
            raise RuntimeError(
                "Android packaging needs a knowledge.db, but ingestion produced none."
            )
        if not manifest_path.is_file():
            raise RuntimeError(
                f"Android packaging needs {manifest_path}, but it is missing."
            )
        extras = [
            output / name
            for name in (db_jsons.ALIASES_NAME, db_jsons.DOCUMENTS_NAME)
            if (output / name).is_file()
        ]
        stage_started = time.perf_counter()
        try:
            android_info = android_builder.build_android_package(
                job_id,
                output,
                manifest_path,
                Path(database_path),
                on_log=lambda message: store.append_log(job_id, message),
                extra_assets=extras,
            )
        except Exception as exc:  # noqa: BLE001 - report it, then fail the job
            _log_failure_with_trace(
                store, job_id, f"Android packaging failed: {exc}", exc,
                stage="building_android",
            )
            raise
        _stage_done(store, job_id, "building_android", stage_started)
    else:
        store.append_log(job_id, "Android packaging disabled (set ENABLE_ANDROID_BUILD=true).")

    store.update(
        job_id,
        status=JobStatus.COMPLETED.value,
        step=JobStep.COMPLETED.value,
        progress=100,
        output=_build_output_info(job_id, manifest_path, database_path, android_info),
    )
    store.append_log(job_id, "Job completed successfully.")


def submit_continue_build(job_id: str) -> None:
    """Queue the stage that follows a review pause."""
    logger.info("Submitting continue-build for job %s to the build worker.", job_id)
    _get_executor().submit(continue_build, job_id)


def submit_llm_retry(job_id: str) -> None:
    """Queue the retry of a job paused at ``awaiting_llm_retry``."""
    logger.info("Submitting LLM retry for job %s to the build worker.", job_id)
    _get_executor().submit(retry_llm, job_id)


def _refresh_manifest_from_retry(
    store: JobStore, job_id: str, fields: Dict[str, Any], result: Dict[str, Any]
) -> None:
    """Rewrite the manifest with the persona/questions the retry produced."""
    grounding = result.get("grounding") or {}
    info = storage.read_output_json(job_id, db_jsons.ENRICHMENT_NAME) or {}
    manifest = storage.read_manifest(job_id) or suggest_manifest(fields)
    enriched = suggest_manifest(
        fields,
        source_files=[path.name for path in storage.list_source_files(job_id)],
        titles=grounding.get("titles") or [],
        top_terms=grounding.get("top_terms") or [],
        citation_labels=grounding.get("citation_labels") or {},
        suggestions={
            "persona": result.get("persona"),
            "sample_questions": result.get("questions") or [],
            "backend": info.get("backend", ""),
            "model": info.get("model", ""),
        },
    )
    if enriched != manifest:
        storage.write_manifest(job_id, enriched)
        store.update(job_id, manifest=enriched)
        store.append_log(
            job_id,
            "Manifest refreshed from the retried model answer: "
            f"role_persona={enriched.get('role_persona_source')} "
            f"primary_subject={enriched.get('primary_subject_source')}.",
        )


def retry_llm(job_id: str) -> None:
    """Re-run only the failed local-model checks (runs on a worker thread)."""
    store = get_job_store()
    try:
        record = store.get(job_id)
        if record is None:
            raise KeyError(f"Unknown job '{job_id}'")
        # The API claims the job (status -> running) before queueing this task, so
        # both the paused and the just-claimed state are valid here.
        if record.step not in {
            JobStep.AWAITING_LLM_RETRY.value,
            JobStep.INGESTING_DOCUMENTS.value,
        }:
            raise RuntimeError(
                f"Job {job_id} is not awaiting an LLM retry (step={record.step})."
            )

        _raise_if_cancelled(store, job_id)
        store.update(job_id, status=JobStatus.RUNNING.value, progress=72)
        store.append_log(job_id, "Retrying the failed LLM checks.")
        result = db_jsons.retry_failed_batches(
            storage.output_dir(job_id), _enrichment_config()
        )

        fields = storage.read_input_fields(job_id)
        if result.get("persona") or result.get("questions"):
            _refresh_manifest_from_retry(store, job_id, fields, result)
        store.append_log(
            job_id,
            f"LLM retry succeeded ({len(result.get('verdicts') or {})} verdict(s) applied).",
        )

        output = storage.output_dir(job_id)
        manifest_path = output / "manifest.json"
        found = _find_database(output)
        if _wants_review(fields):
            store.update(
                job_id,
                status=JobStatus.RUNNING.value,
                step=JobStep.AWAITING_REVIEW.value,
                progress=75,
                error=None,
                output=_build_output_info(
                    job_id, manifest_path, str(found) if found else None
                ),
            )
            store.append_log(job_id, "Retry complete; paused for review.")
            return
        _finish_build(store, job_id)
    except _JobCancelled:
        logger.info("Job %s stopped during the LLM retry: cancelled.", job_id)
    except db_jsons.EnrichmentBlocked as exc:
        logger.warning("Job %s is still blocked: %s", job_id, exc.message)
        _pause_for_llm_retry(store, job_id, exc)
    except Exception as exc:  # noqa: BLE001 - surface any failure to the client
        if _is_cancelled(store, job_id):
            logger.info("Job %s stopped after cancellation: %s", job_id, exc)
            return
        logger.error("Job %s failed during the LLM retry.", job_id)
        try:
            _log_failure_with_trace(store, job_id, str(exc), exc, stage="retry-llm")
            store.update(
                job_id,
                status=JobStatus.FAILED.value,
                step=JobStep.FAILED.value,
                error=str(exc),
            )
        except KeyError:
            logger.error("Cannot record failure for unknown job %s.", job_id)


def continue_build(job_id: str) -> None:
    """Resume a job paused at ``awaiting_review`` (runs on a worker thread)."""
    store = get_job_store()
    try:
        record = store.get(job_id)
        if record is None:
            raise KeyError(f"Unknown job '{job_id}'")
        # The API claims the job (step -> building_android) before queueing this
        # task, so both the paused and the just-claimed state are valid here.
        if record.step not in {JobStep.AWAITING_REVIEW.value, JobStep.BUILDING_ANDROID.value}:
            raise RuntimeError(f"Job {job_id} is not awaiting review (step={record.step}).")
        _raise_if_cancelled(store, job_id)
        store.update(job_id, status=JobStatus.RUNNING.value, progress=78)
        store.append_log(job_id, "Review saved; continuing with the Android packaging stage.")
        _finish_build(store, job_id)
    except _JobCancelled:
        logger.info("Job %s stopped after review: cancelled.", job_id)
    except Exception as exc:  # noqa: BLE001 - surface any failure to the client
        if _is_cancelled(store, job_id):
            logger.info("Job %s stopped after cancellation: %s", job_id, exc)
            return
        logger.error("Job %s failed after review.", job_id)
        try:
            _log_failure_with_trace(store, job_id, str(exc), exc, stage="continue-build")
            store.update(
                job_id,
                status=JobStatus.FAILED.value,
                step=JobStep.FAILED.value,
                error=str(exc),
            )
        except KeyError:
            logger.error("Cannot record failure for unknown job %s.", job_id)
