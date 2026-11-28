"""FastAPI application entry point for the creator knowledge-pack studio."""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from app.api import jobs, projects
from app.config import settings
from app.services.job_store import get_job_store

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(name)s - %(message)s",
)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Prepare the work directory and re-hydrate persisted job state."""
    settings.jobs_dir.mkdir(parents=True, exist_ok=True)
    get_job_store().load_all()
    logger.info("Creator portal backend ready. WORK_DIR=%s", settings.work_dir)
    yield
    logger.info("Creator portal backend shutting down.")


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


@app.get("/health", tags=["meta"])
def health() -> dict:
    """Lightweight liveness probe that also reports the active work directory."""
    return {"status": "ok", "work_dir": str(settings.work_dir)}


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
