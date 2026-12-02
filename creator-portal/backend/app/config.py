"""Central configuration for the creator knowledge-pack studio backend.

Every value can be overridden through environment variables so the same code
runs unchanged in local development, CI and (eventually) a container image.
"""
from __future__ import annotations

import os
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Set

DEFAULT_ALLOWED_EXTENSIONS = (
    ".pdf,.docx,.doc,.odt,.rtf,.txt,.md,.xlsx,.xls,.csv,.ods,.pptx,.ppt,.odp,"
    ".jpg,.jpeg,.png,.tiff,.webp,.bmp,.heic,.html,.htm,.zip"
)

# Repository root, i.e. <repo>/creator-portal/backend/app/config.py -> parents[3].
_REPO_ROOT = Path(__file__).resolve().parents[3]

# Backend package root, i.e. <repo>/creator-portal/backend -> parents[1].
_BACKEND_DIR = Path(__file__).resolve().parents[1]

# Repo-relative OCR toolchain bundled for the ingestion step (optional binaries,
# resolved exactly like tools/knowledge_db/build_knowledge_db.py does).
_OCR_TOOLS_DIR = _REPO_ROOT / "tools" / "ocr"
_TESSERACT_NAMES = ("tesseract.exe", "tesseract")
_PDFTOPPM_NAMES = ("pdftoppm.exe", "pdftoppm")
_POPPLER_BIN_DIRS = (("poppler", "Library", "bin"), ("poppler", "bin"))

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


def _env_float(name: str, default: float) -> float:
    """Return a float environment value, falling back to ``default``."""
    try:
        return float(_env_str(name, str(default)))
    except ValueError:
        return default


def _env_path_optional(name: str) -> Optional[Path]:
    """Return a path from the environment, or ``None`` when unset/blank.

    The value is deliberately *not* resolved here: a relative model path is
    resolved against ``creator-portal/backend`` by
    ``app/services/llm_enrichment.py``, never against the current directory.
    """
    value = os.getenv(name)
    if value is None or not value.strip():
        return None
    return Path(value.strip()).expanduser()



def _env_bool(name: str, default: bool) -> bool:
    """Return a boolean environment value (1/true/yes/on), else ``default``."""
    value = os.getenv(name)
    if value is None or not value.strip():
        return default
    return value.strip().lower() in {"1", "true", "yes", "y", "on"}


def _first_which(names, path: Optional[str] = None) -> Optional[str]:
    """Return the first ``shutil.which`` hit for ``names`` (``.exe`` aware)."""
    for name in names:
        found = shutil.which(name, path=path)
        if found:
            return found
    return None


def _default_python_executable() -> str:
    """Prefer the backend virtualenv interpreter, else the current interpreter."""
    for candidate in (
        _BACKEND_DIR / ".venv" / "Scripts" / "python.exe",   # Windows layout
        _BACKEND_DIR / ".venv" / "bin" / "python",           # POSIX layout
    ):
        if candidate.is_file():
            return str(candidate)
    return sys.executable


def _repo_tesseract_cmd() -> Optional[str]:
    """Repo-relative tesseract binary (``tools/ocr/tesseract``), or ``None``."""
    directory = _OCR_TOOLS_DIR / "tesseract"
    for name in _TESSERACT_NAMES:
        candidate = directory / name
        if candidate.is_file():
            return str(candidate)
    return None


def _repo_poppler_bin() -> Optional[Path]:
    """Repo-relative poppler ``bin`` directory holding pdftoppm, or ``None``."""
    for parts in _POPPLER_BIN_DIRS:
        directory = _OCR_TOOLS_DIR.joinpath(*parts)
        if any((directory / name).is_file() for name in _PDFTOPPM_NAMES):
            return directory
    return None


def _resolve_tesseract_cmd() -> Optional[str]:
    """TESSERACT_CMD -> repo ``tools/ocr/tesseract`` -> ``PATH``."""
    override = os.getenv("TESSERACT_CMD", "").strip()
    if override:
        candidate = Path(override).expanduser()
        if candidate.is_dir():
            return _first_which(_TESSERACT_NAMES, path=str(candidate)) or str(candidate)
        return str(candidate)
    return _repo_tesseract_cmd() or _first_which(("tesseract",))


def _resolve_poppler_path() -> Optional[str]:
    """POPPLER_PATH -> repo ``tools/ocr/poppler/<bin>`` -> parent of PATH hit."""
    override = os.getenv("POPPLER_PATH", "").strip()
    if override:
        candidate = Path(override).expanduser()
        directory = candidate if candidate.is_dir() else candidate.parent
        if _first_which(_PDFTOPPM_NAMES, path=str(directory)):
            return str(directory)
    repo_bin = _repo_poppler_bin()
    if repo_bin is not None:
        return str(repo_bin)
    which = _first_which(("pdftoppm",))
    return str(Path(which).parent) if which else None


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

    # Interpreter used to run the built-in builder: the backend virtualenv when
    # it exists (it has the document/embedding dependencies), else this process.
    python_executable: str = field(
        default_factory=lambda: _env_str("PYTHON_EXECUTABLE", _default_python_executable())
    )

    # OCR toolchain handed to the ingestion subprocess (see ocr_environment).
    # Resolved once: explicit env override -> repo tools/ocr bundle -> PATH.
    ocr_tesseract_cmd: Optional[str] = field(default_factory=_resolve_tesseract_cmd)
    ocr_poppler_path: Optional[str] = field(default_factory=_resolve_poppler_path)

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

    # ------------------------------------------------------------------
    # Optional local LLM enrichment (llama.cpp GGUF only, no cloud APIs).
    # These attribute names are read by
    # ``app/services/llm_enrichment.EnrichmentConfig.from_settings()``.
    #
    # The local model is MANDATORY for portal builds: the backend loads it once at
    # startup and refuses to start a build when it cannot be loaded
    # (``Cannot load LLM in CPU RAM, cannot continue.``). ``enabled=False`` exists
    # ONLY so the hermetic unit tests never load the 2.5 GB model - it is set by
    # ``tests/conftest.py`` and is never a production setting. There are no API-key
    # or cloud-endpoint settings anywhere.
    # ------------------------------------------------------------------
    enabled: bool = field(default_factory=lambda: _env_bool("ENABLE_LLM_ENRICHMENT", True))
    model_path: Optional[Path] = field(
        default_factory=lambda: _env_path_optional("LLM_MODEL_PATH")
    )
    context_tokens: int = field(default_factory=lambda: _env_int("LLM_CONTEXT_TOKENS", 2048))
    threads: int = field(default_factory=lambda: _env_int("LLM_THREADS", 0))
    batch_size: int = field(default_factory=lambda: _env_int("LLM_BATCH_SIZE", 4))
    max_tokens: int = field(default_factory=lambda: _env_int("LLM_MAX_TOKENS", 768))
    prompt_char_budget: int = field(
        default_factory=lambda: _env_int("LLM_PROMPT_CHAR_BUDGET", 5000)
    )
    max_candidates: int = field(default_factory=lambda: _env_int("LLM_MAX_CANDIDATES", 120))
    sample_chunks: int = field(default_factory=lambda: _env_int("LLM_SAMPLE_CHUNKS", 6))
    max_drop_ratio: float = field(
        default_factory=lambda: _env_float("LLM_MAX_DROP_RATIO", 0.5)
    )
    budget_seconds: int = field(default_factory=lambda: _env_int("LLM_BUDGET_SECONDS", 300))
    quality_check_enabled: bool = field(
        default_factory=lambda: _env_bool("LLM_QUALITY_CHECK_ENABLED", True)
    )
    quality_sample_pages: int = field(
        default_factory=lambda: _env_int("LLM_QUALITY_SAMPLE_PAGES", 10)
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

    def ocr_environment(self) -> Dict[str, str]:
        """Environment overrides so the ingestion subprocess finds the OCR tools.

        ``TESSERACT_CMD`` / ``POPPLER_PATH`` point the builder at the resolved
        binaries, and both directories are prepended to ``PATH`` so the binaries
        resolve their own helper executables and DLLs as well.
        """
        env: Dict[str, str] = {}
        directories: List[str] = []
        if self.ocr_tesseract_cmd:
            env["TESSERACT_CMD"] = self.ocr_tesseract_cmd
            directories.append(str(Path(self.ocr_tesseract_cmd).parent))
        if self.ocr_poppler_path:
            env["POPPLER_PATH"] = self.ocr_poppler_path
            directories.append(self.ocr_poppler_path)
        if directories:
            existing = os.environ.get("PATH", "")
            env["PATH"] = os.pathsep.join(directories + ([existing] if existing else []))
        return env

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
