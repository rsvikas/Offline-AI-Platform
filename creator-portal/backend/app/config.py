"""Central configuration for the creator knowledge-pack studio backend.

Every value can be overridden through environment variables so the same code
runs unchanged in local development, CI and (eventually) a container image.
"""
from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Set

DEFAULT_ALLOWED_EXTENSIONS = ".pdf,.docx,.txt,.md,.html,.htm,.csv,.json,.xlsx,.epub"

# Repository root, i.e. <repo>/creator-portal/backend/app/config.py -> parents[3].
_REPO_ROOT = Path(__file__).resolve().parents[3]

# In-repo knowledge-DB builder, resolved relative to this file
# (<repo-root>/tools/knowledge_db/build_knowledge_db.py).
DEFAULT_BUILDER_SCRIPT = str(_REPO_ROOT / "tools" / "knowledge_db" / "build_knowledge_db.py")

# Optional Android packaging stage defaults (see ENABLE_ANDROID_BUILD below).
DEFAULT_ANDROID_PROJECT_DIR = str(_REPO_ROOT)
DEFAULT_ANDROID_GRADLE_WRAPPER = str(
    _REPO_ROOT / ("gradlew.bat" if os.name == "nt" else "gradlew")
)
DEFAULT_ANDROID_BUILD_TASK = "debug"

# Static UI served by the API so testers only need one URL.
DEFAULT_FRONTEND_DIR = str(_REPO_ROOT / "creator-portal" / "frontend")


def _env_str(name: str, default: str) -> str:
    """Return a non-blank environment value, otherwise ``default``."""
    value = os.getenv(name)
    if value is None or not value.strip():
        return default
    return value.strip()


def _env_path(name: str, default: str) -> Path:
    """Return an absolute, resolved path from an environment variable."""
    return Path(_env_str(name, default)).expanduser().resolve()


def _env_int(name: str, default: int) -> int:
    """Return an integer environment value, falling back to ``default``."""
    try:
        return int(_env_str(name, str(default)))
    except ValueError:
        return default


def _env_bool(name: str, default: bool) -> bool:
    """Return a boolean environment value (1/true/yes/on), else ``default``."""
    value = os.getenv(name)
    if value is None or not value.strip():
        return default
    return value.strip().lower() in {"1", "true", "yes", "y", "on"}


@dataclass(frozen=True)
class Settings:
    """Runtime settings resolved once at import time."""

    # Root directory holding one isolated folder per job
    # (``{work_dir}/jobs/{job_id}`` by default).
    work_dir: Path = field(default_factory=lambda: _env_path("WORK_DIR", "./data"))

    # Host/port used when the server is started directly with uvicorn.
    host: str = field(default_factory=lambda: _env_str("HOST", "127.0.0.1"))
    port: int = field(default_factory=lambda: _env_int("PORT", 8000))

    # Extensions accepted by the upload endpoint (lower-case, leading dot).
    allowed_extensions: Set[str] = field(
        default_factory=lambda: {
            ext.strip().lower()
            for ext in _env_str("ALLOWED_EXTENSIONS", DEFAULT_ALLOWED_EXTENSIONS).split(",")
            if ext.strip()
        }
    )

    # Optional external ingestion command (the knowledge-DB builder hook).
    # Supports {source_dir}, {output_dir} and {job_id} placeholders. When set it
    # takes precedence over the built-in builder below.
    ingestion_command: str = field(
        default_factory=lambda: _env_str("INGESTION_COMMAND", "")
    )

    # In-repo knowledge-DB builder used automatically (with ``python_executable``)
    # when INGESTION_COMMAND is not set and this file exists. Point it at a
    # non-existent path to disable the built-in default (ingestion is skipped).
    builder_script: Path = field(
        default_factory=lambda: _env_path("BUILDER_SCRIPT", DEFAULT_BUILDER_SCRIPT)
    )

    # Interpreter used to run the built-in builder.
    python_executable: str = field(
        default_factory=lambda: _env_str("PYTHON_EXECUTABLE", sys.executable)
    )

    # Maximum wall-clock seconds a single ingestion subprocess may run.
    ingestion_timeout_seconds: int = field(
        default_factory=lambda: _env_int("INGESTION_TIMEOUT_SECONDS", 3600)
    )

    # ------------------------------------------------------------------
    # Optional Android packaging stage (opt-in, disabled by default).
    # When False, jobs stop after ingestion and Gradle is never invoked, so
    # ingestion-only runs and the test suite stay fast and unchanged.
    # ------------------------------------------------------------------
    enable_android_build: bool = field(
        default_factory=lambda: _env_bool("ENABLE_ANDROID_BUILD", False)
    )

    # "debug" -> assembleDebug (.apk) | "release" -> assembleRelease (.apk)
    # "bundle" / "bundleRelease" / "aab" -> bundleRelease (.aab)
    android_build_task: str = field(
        default_factory=lambda: _env_str("ANDROID_BUILD_TASK", DEFAULT_ANDROID_BUILD_TASK)
    )

    # Android/Gradle project copied into the isolated staging workspace.
    android_project_dir: Path = field(
        default_factory=lambda: _env_path("ANDROID_PROJECT_DIR", DEFAULT_ANDROID_PROJECT_DIR)
    )

    # Gradle wrapper used for the staged build.
    android_gradle_wrapper: Path = field(
        default_factory=lambda: _env_path("ANDROID_GRADLE_WRAPPER", DEFAULT_ANDROID_GRADLE_WRAPPER)
    )

    # Extra arguments appended to the Gradle command line.
    android_extra_args: str = field(
        default_factory=lambda: _env_str("ANDROID_EXTRA_ARGS", "")
    )

    # Maximum wall-clock seconds a single staged Gradle build may run.
    android_build_timeout_seconds: int = field(
        default_factory=lambda: _env_int("ANDROID_BUILD_TIMEOUT_SECONDS", 1800)
    )

    # Keep the staging workspace after the build (debugging aid; default cleans up).
    android_keep_staging: bool = field(
        default_factory=lambda: _env_bool("ANDROID_KEEP_STAGING", False)
    )

    # Static UI served by the API itself, so a shared link only needs one URL.
    frontend_dir: Path = field(
        default_factory=lambda: _env_path("FRONTEND_DIR", DEFAULT_FRONTEND_DIR)
    )

    # Number of jobs processed concurrently in the background.
    max_workers: int = field(default_factory=lambda: _env_int("MAX_WORKERS", 2))

    @property
    def jobs_dir(self) -> Path:
        """Directory that contains one sub-directory per job."""
        return self.work_dir / "jobs"

    @property
    def android_staging_root(self) -> Path:
        """Root under which each job gets its own isolated Android build copy.

        Defaults to ``{WORK_DIR}/android-staging`` (outside the repository) so a
        staged build can never touch the real ``app/src/main/assets/`` tree.
        """
        override = os.getenv("ANDROID_STAGING_DIR")
        if override and override.strip():
            return Path(override.strip()).expanduser().resolve()
        return self.work_dir / "android-staging"


settings = Settings()
