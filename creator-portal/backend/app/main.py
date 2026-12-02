"""FastAPI application entry point for the creator knowledge-pack studio."""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from app.api import jobs, projects
from app.config import settings
from app.services import llm_enrichment, readiness
from app.services.job_store import get_job_store

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(name)s - %(message)s",
)
logger = logging.getLogger(__name__)


def _enrichment_config() -> "llm_enrichment.EnrichmentConfig":
    """Local-model config from settings (never raises)."""
    try:
        return llm_enrichment.EnrichmentConfig.from_settings(settings)
    except Exception:  # noqa: BLE001 - a broken settings object must not block startup
        return llm_enrichment.EnrichmentConfig(enabled=False)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Run the readiness gate, prepare state and load the local model once."""
    settings.jobs_dir.mkdir(parents=True, exist_ok=True)
    store = get_job_store()
    store.load_all()
    # A job only reports RUNNING while a worker thread is processing it, so any
    # persisted RUNNING job was interrupted by the previous shutdown: park it as
    # cancelled instead of leaving it stuck on RUNNING forever.
    recovered = store.recover_running_jobs()
    if recovered:
        logger.warning(
            "Startup recovery: marked %d interrupted job(s) as cancelled: %s",
            len(recovered),
            ", ".join(recovered),
        )

    # Runtime-1: the full environment & startup readiness gate. Every prerequisite
    # is checked once, here, before Upload is enabled. A failure keeps Upload
    # disabled and is reported one plain-English line at a time (see /health).
    report = readiness.run_readiness_checks(settings)
    app.state.readiness = report
    app.state.llm = {"ready": False, "error": ""}

    if not report.ready:
        logger.error(
            "Readiness gate FAILED (%d problem(s)); Upload stays disabled until "
            "they are fixed.", len(report.errors),
        )
    else:
        # The local model is mandatory for portal builds, so it is loaded ONCE
        # here, in CPU RAM, and shared by every job for the whole process life
        # (never per job, and never unloaded between jobs). When it cannot be
        # loaded the portal reports "Cannot load LLM in CPU RAM, cannot continue."
        # and refuses to start a build. Enrichment disabled (tests only) loads
        # nothing and blocks nothing.
        backend, llm_error = llm_enrichment.load_local_backend(_enrichment_config())
        app.state.llm = {"ready": backend is not None, "error": llm_error}
        if llm_error:
            logger.error("Local LLM unavailable: %s", llm_error)
        elif backend is not None:
            logger.info(
                "Local LLM ready in RAM: model=%s threads=%s.", backend.model, backend.threads
            )
        else:
            logger.info("Local LLM enrichment is disabled (tests only); no model was loaded.")
        logger.info("Creator portal ready: %s.", report.status)

    logger.info("Creator portal backend started. WORK_DIR=%s", settings.work_dir)
    try:
        yield
    finally:
        # Release the singleton cleanly, exactly once, on portal shutdown - never
        # per job, because the model must stay in RAM from startup to shutdown.
        llm_enrichment.reset_local_backend()
        app.state.llm = {"ready": False, "error": ""}
        logger.info("Creator portal backend shutting down; local model released.")


app = FastAPI(
    title="Creator Knowledge-Pack Studio API",
    version="0.1.0",
    description=(
        "Prototype backend that ingests creator documents and produces a "
        "knowledge pack (manifest.json + optional knowledge database)."
    ),
    lifespan=lifespan,
)

# The creator portal front-end may run on a different origin during local
# development; the prototype keeps CORS permissive.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(jobs.router)
app.include_router(projects.router)


def _llm_state(app: FastAPI) -> dict:
    """The local-model state published by the lifespan (never ``None``)."""
    return getattr(app.state, "llm", None) or {"ready": False, "error": ""}


def _health_payload(request: Request) -> dict:
    """The ``/health`` body: liveness, the readiness gate and the local model.

    ``status`` stays ``"ok"`` (the process is alive). ``ready`` / ``readiness``
    carry the environment gate: while ``ready`` is false the frontend keeps Upload
    disabled and shows ``readiness.errors`` - one plain-English line per failed
    check. ``llm`` keeps its original shape for the Build button: ``ready`` plus
    the ``"Cannot load LLM in CPU RAM, cannot continue."`` error when the model
    could not be loaded (empty when enrichment is disabled for tests).
    """
    report = getattr(request.app.state, "readiness", None)
    if report is None:
        # No lifespan ran (e.g. a bare TestClient): evaluate the gate on demand.
        report = readiness.run_readiness_checks(settings)
        request.app.state.readiness = report
    llm = _llm_state(request.app)
    return {
        "status": "ok",
        "work_dir": str(settings.work_dir),
        "ready": report.ready,
        "readiness": report.to_dict(),
        "llm": {"ready": bool(llm.get("ready")), "error": llm.get("error", "")},
    }


@app.get("/health", tags=["meta"])
def health(request: Request) -> dict:
    """Liveness probe plus the Runtime-1 readiness gate result."""
    return _health_payload(request)


@app.post("/health/recheck", tags=["meta"])
def recheck(request: Request) -> dict:
    """Re-run the readiness gate on demand, without restarting the server.

    The creator fixes a problem (installs Java 17+, frees RAM, drops the GGUF model
    into place) and presses Recheck instead of restarting the backend. Every
    environment check runs again, ``app.state.readiness`` is replaced with the
    fresh report, and the response has exactly the ``/health`` shape so the UI can
    redraw the status line and the failure list from it.

    When every check now passes and the local model is not yet in RAM (with model
    enrichment enabled), the ``LocalGGUFBackend`` singleton is loaded here - once,
    into this process - and kept for the whole process life: every job reuses it
    and only shutdown releases it. Nothing is loaded per job or per request, and
    nothing is unloaded here.
    """
    report = readiness.run_readiness_checks(settings)
    request.app.state.readiness = report

    config = _enrichment_config()
    llm = _llm_state(request.app)
    if report.ready and not llm.get("ready") and config.enabled:
        backend, llm_error = llm_enrichment.load_local_backend(config)
        llm = {"ready": backend is not None, "error": llm_error}
        request.app.state.llm = llm
        if llm_error:
            logger.error("Local LLM unavailable after recheck: %s", llm_error)
        elif backend is not None:
            logger.info(
                "Local LLM ready in RAM after recheck: model=%s threads=%s.",
                backend.model, backend.threads,
            )

    logger.info("Readiness recheck: %s (%d problem(s)).", report.status, len(report.errors))
    return _health_payload(request)


# ---------------------------------------------------------------------------
# Static UI (mounted last so /api/*, /health, /docs and /openapi.json win).
# Serving the front-end from the API origin means a shared link needs one URL.
# ---------------------------------------------------------------------------
if settings.frontend_dir.is_dir():
    app.mount(
        "/",
        StaticFiles(directory=str(settings.frontend_dir), html=True),
        name="frontend",
    )
    logger.info("Serving the creator UI from %s at /", settings.frontend_dir)
else:
    logger.warning(
        "Frontend directory not found at %s; only the API will be served.",
        settings.frontend_dir,
    )
