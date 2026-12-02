"""Runtime-1: the full environment & startup readiness gate.

Every prerequisite the portal needs to ingest documents, run the local model and
package an APK is checked here, ONCE, before the Upload button is enabled. Nothing
in this module installs, downloads or mutates anything: it only inspects the
machine and reports.

The result is a :class:`ReadinessReport`:

* ``ready`` - ``True`` only when every check passed,
* ``status`` - ``"Ready to upload"`` / ``"Not ready"``,
* ``checks`` - one :class:`CheckResult` per check (factual detail, pass/fail),
* ``errors`` - one clear plain-English line per failed check, e.g.
  ``"Java not found, please install Java 17+"``.

Failures are reported, never raised: a broken check can never crash startup.
"""
from __future__ import annotations

import importlib.util
import logging
import os
import platform
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

#: Minimum interpreter for the backend (matches the dependency wheels).
MIN_PYTHON = (3, 11)

#: Third-party / stdlib modules the ingestion + enrichment pipeline imports.
REQUIRED_PACKAGES: Tuple[Tuple[str, str], ...] = (
    ("llama_cpp", "llama_cpp"),
    ("sentence_transformers", "sentence_transformers"),
    ("sqlite3", "sqlite3"),
    ("fitz", "PyMuPDF (fitz)"),
    ("docx", "python-docx"),
    ("openpyxl", "openpyxl"),
    ("pptx", "python-pptx"),
)

#: The embedding model the Android app and the builder both lock to.
EMBEDDING_MODEL = "sentence-transformers/all-MiniLM-L6-v2"
EMBEDDING_MODEL_SHORT = "all-MiniLM-L6-v2"

#: Conventional local GGUF location (never guessed from the pack).
GGUF_MODEL_FILENAME = "enrichment.gguf"

#: Sanity bounds for the GGUF file: below this it is a truncated download, above
#: it is not a model this portal can run in CPU RAM.
MIN_GGUF_BYTES = 1 * 1024 ** 3        # 1 GiB
MAX_GGUF_BYTES = 16 * 1024 ** 3       # 16 GiB

#: Head-room thresholds the portal refuses to start below.
MIN_FREE_DISK_BYTES = 2 * 1024 ** 3   # > 2 GB
MIN_FREE_RAM_BYTES = 4 * 1024 ** 3    # > 4 GB

MIN_JAVA_MAJOR = 17

#: <repo>/creator-portal/backend - the folder holding ``models/``.
_BACKEND_DIR = Path(__file__).resolve().parents[2]
_REPO_ROOT = _BACKEND_DIR.parents[1]

_TESSERACT_NAMES = ("tesseract.exe", "tesseract")
_PDFTOPPM_NAMES = ("pdftoppm.exe", "pdftoppm")
_POPPLER_BIN_DIRS = (("poppler", "Library", "bin"), ("poppler", "bin"))
_OCR_TOOLS_DIR = _REPO_ROOT / "tools" / "ocr"

_JAVA_VERSION_RE = re.compile(r'version "([^"]+)"')
_SEMVER_RE = re.compile(r"(\d+\.\d+(?:\.\d+)?)")


@dataclass(frozen=True)
class CheckResult:
    """The outcome of one readiness check (never raises, always reports)."""

    key: str
    label: str
    ok: bool
    detail: str = ""
    error: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {"key": self.key, "label": self.label, "ok": self.ok,
                "detail": self.detail, "error": self.error}


@dataclass
class ReadinessReport:
    """Every check plus the one-line-per-failure summary the UI shows."""

    checks: List[CheckResult] = field(default_factory=list)

    @property
    def ready(self) -> bool:
        return bool(self.checks) and all(check.ok for check in self.checks)

    @property
    def status(self) -> str:
        return "Ready to upload" if self.ready else "Not ready"

    @property
    def errors(self) -> List[str]:
        return [check.error for check in self.checks if not check.ok and check.error]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "ready": self.ready,
            "status": self.status,
            "checks": [check.to_dict() for check in self.checks],
            "errors": self.errors,
        }


def _env_int(name: str, default: int) -> int:
    """An integer environment override, falling back to ``default``."""
    value = os.getenv(name)
    if value is None or not value.strip():
        return default
    try:
        return int(value.strip())
    except ValueError:
        return default


def _run(command: List[str], timeout: int = 20) -> Optional[str]:
    """Run ``command`` and return stdout+stderr, or ``None`` when it cannot run."""
    try:
        completed = subprocess.run(
            command, capture_output=True, timeout=timeout, check=False
        )
    except (OSError, subprocess.SubprocessError) as exc:
        logger.debug("command %s failed: %s", command, exc)
        return None
    output = (completed.stdout or b"") + (completed.stderr or b"")
    return output.decode("utf-8", errors="replace").strip()


# ---------------------------------------------------------------------------
# Individual checks
# ---------------------------------------------------------------------------
def _check_python() -> CheckResult:
    """Python interpreter version (>= 3.11)."""
    version = ".".join(str(part) for part in sys.version_info[:3])
    ok = sys.version_info[:2] >= MIN_PYTHON
    required = ".".join(str(part) for part in MIN_PYTHON)
    error = "" if ok else (
        f"Python {required}+ is required, found {version}. "
        f"Please install a newer Python."
    )
    return CheckResult("python", "Python version", ok, version, error)


def _module_available(name: str) -> bool:
    """True when ``name`` can be imported (never raises)."""
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError, AttributeError):
        return False


def _check_packages() -> CheckResult:
    """Every Python package the ingestion + enrichment pipeline imports."""
    missing = [label for module, label in REQUIRED_PACKAGES if not _module_available(module)]
    ok = not missing
    detail = "all present" if ok else "missing: " + ", ".join(missing)
    error = "" if ok else (
        f"Missing Python package(s): {', '.join(missing)}. "
        f"Please install the backend requirements."
    )
    return CheckResult("python_packages", "Python packages", ok, detail, error)


def _check_sqlite() -> CheckResult:
    """SQLite must be able to create, write and read a real database file."""
    path = None
    try:
        handle, path = tempfile.mkstemp(prefix="readiness-", suffix=".db")
        os.close(handle)
        connection = sqlite3.connect(path)
        try:
            connection.execute("CREATE TABLE probe (value TEXT NOT NULL)")
            connection.execute("INSERT INTO probe (value) VALUES (?)", ("ok",))
            connection.commit()
            row = connection.execute("SELECT value FROM probe").fetchone()
        finally:
            connection.close()
        ok = bool(row) and row[0] == "ok"
        error = "" if ok else "SQLite could not write a test database, please reinstall Python."
        return CheckResult("sqlite", "SQLite database", ok,
                           f"sqlite {sqlite3.sqlite_version}", error)
    except Exception as exc:  # noqa: BLE001 - any sqlite failure is a failed check
        return CheckResult(
            "sqlite", "SQLite database", False, str(exc),
            f"SQLite could not create a test database: {exc}",
        )
    finally:
        if path:
            try:
                os.remove(path)
            except OSError:
                pass


def _gb(value: float) -> str:
    """Format a byte count as GB with one decimal."""
    return f"{value / 1024 ** 3:.1f}"


def _existing_ancestor(path: Path) -> Path:
    """The nearest existing directory at or above ``path``."""
    candidate = path
    while not candidate.exists() and candidate != candidate.parent:
        candidate = candidate.parent
    return candidate


def _check_disk_space(settings: Any) -> CheckResult:
    """Free disk space where the jobs (and the APK staging) are written."""
    required = _env_int("MIN_FREE_DISK_BYTES", MIN_FREE_DISK_BYTES)
    work_dir = Path(getattr(settings, "work_dir", None) or _BACKEND_DIR)
    try:
        usage = shutil.disk_usage(_existing_ancestor(work_dir))
    except OSError as exc:
        return CheckResult(
            "disk_space", "Free disk space", False, str(exc),
            f"Could not read free disk space: {exc}",
        )
    ok = usage.free > required
    detail = f"{_gb(usage.free)} GB free (need > {_gb(required)} GB)"
    error = "" if ok else (
        f"Not enough free disk space: {_gb(usage.free)} GB available, "
        f"at least {_gb(required)} GB is required."
    )
    return CheckResult("disk_space", "Free disk space", ok, detail, error)


def available_ram_bytes() -> Optional[int]:
    """Physically available RAM in bytes, or ``None`` when it cannot be read."""
    system = platform.system()
    if system == "Windows":
        try:
            import ctypes

            class _MemoryStatusEx(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            status = _MemoryStatusEx()
            status.dwLength = ctypes.sizeof(_MemoryStatusEx)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                return int(status.ullAvailPhys)
        except Exception as exc:  # noqa: BLE001 - fall through to the POSIX path
            logger.debug("Windows RAM probe failed: %s", exc)
        return None
    if system == "Linux":
        try:
            for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) * 1024
        except (OSError, ValueError, IndexError) as exc:
            logger.debug("Linux RAM probe failed: %s", exc)
        return None
    # macOS / other POSIX: available physical pages.
    try:
        return int(os.sysconf("SC_AVPHYS_PAGES")) * int(os.sysconf("SC_PAGE_SIZE"))
    except (ValueError, OSError, AttributeError) as exc:
        logger.debug("POSIX RAM probe failed: %s", exc)
        return None


def _check_ram() -> CheckResult:
    """Available RAM must exceed 4 GB (the GGUF model lives in CPU RAM)."""
    required = _env_int("MIN_FREE_RAM_BYTES", MIN_FREE_RAM_BYTES)
    available = available_ram_bytes()
    if available is None:
        # Cannot measure it on this platform: do not fail the gate on a guess.
        return CheckResult("ram", "Available RAM", True, "could not be measured", "")
    ok = available > required
    detail = f"{_gb(available)} GB available (need > {_gb(required)} GB)"
    error = "" if ok else (
        f"Not enough free RAM: {_gb(available)} GB available, "
        f"at least {_gb(required)} GB is required."
    )
    return CheckResult("ram", "Available RAM", ok, detail, error)


# ---------------------------------------------------------------------------
# Java / Android toolchain
# ---------------------------------------------------------------------------
def _java_executable() -> Optional[str]:
    """``JAVA_HOME/bin/java`` when set, else ``java`` from ``PATH``."""
    home = (os.getenv("JAVA_HOME") or "").strip()
    if home:
        for name in ("java.exe", "java"):
            candidate = Path(home) / "bin" / name
            if candidate.is_file():
                return str(candidate)
    return shutil.which("java")


def _java_major(version: str) -> Optional[int]:
    """Major version from ``17.0.21`` / ``1.8.0_292`` / ``21`` (or ``None``)."""
    parts = version.replace("_", ".").split(".")
    try:
        if parts[0] == "1" and len(parts) > 1:
            return int(parts[1])      # legacy "1.8.0_292" -> 8
        return int(parts[0])
    except (ValueError, IndexError):
        return None


def _check_java() -> CheckResult:
    """Java 17+ (the Gradle Android build needs it)."""
    executable = _java_executable()
    if executable is None:
        return CheckResult("java", "Java", False, "not found",
                           "Java not found, please install Java 17+")
    output = _run([executable, "-version"])
    version = ""
    if output:
        match = _JAVA_VERSION_RE.search(output)
        version = match.group(1) if match else output.splitlines()[0]
    major = _java_major(version) if version else None
    if major is None:
        return CheckResult("java", "Java", False, version or "unknown",
                           "Could not read the Java version, please install Java 17+")
    ok = major >= MIN_JAVA_MAJOR
    error = "" if ok else (
        f"Java {MIN_JAVA_MAJOR}+ is required, found Java {major}. Please install Java 17+."
    )
    return CheckResult("java", "Java", ok, f"Java {version}", error)


def _android_sdk_root() -> Optional[Path]:
    """The Android SDK root: env vars, then ``local.properties``, then defaults."""
    for name in ("ANDROID_HOME", "ANDROID_SDK_ROOT"):
        value = (os.getenv(name) or "").strip()
        if value and Path(value).is_dir():
            return Path(value)
    props = _REPO_ROOT / "local.properties"
    if props.is_file():
        try:
            for line in props.read_text(encoding="utf-8").splitlines():
                key, _, raw = line.partition("=")
                if key.strip() == "sdk.dir":
                    value = raw.strip().replace("\\\\", "\\")
                    if value and Path(value).is_dir():
                        return Path(value)
        except OSError:
            pass
    candidates: List[Path] = []
    local_app_data = (os.getenv("LOCALAPPDATA") or "").strip()
    if local_app_data:
        candidates.append(Path(local_app_data) / "Android" / "Sdk")
    candidates.append(Path.home() / "Android" / "Sdk")
    candidates.append(Path.home() / "Library" / "Android" / "sdk")
    candidates.append(Path("/usr/lib/android-sdk"))
    for candidate in candidates:
        if candidate.is_dir():
            return candidate
    return None


def _check_android_sdk() -> CheckResult:
    """The Android SDK root must be discoverable."""
    root = _android_sdk_root()
    if root is None:
        return CheckResult(
            "android_sdk", "Android SDK", False, "not found",
            "Android SDK not found, please install the Android SDK and set "
            "ANDROID_HOME (or ANDROID_SDK_ROOT) to its folder.",
        )
    return CheckResult("android_sdk", "Android SDK", True, str(root))


def _version_key(value: str) -> Tuple:
    """Sort key for version folder names such as ``34.0.0`` or ``34.0.0-rc1``."""
    return tuple(int(part) if part.isdigit() else 0 for part in re.split(r"[.\-]", value))


def _check_build_tools() -> CheckResult:
    """At least one ``build-tools/<version>`` folder inside the SDK."""
    root = _android_sdk_root()
    if root is None:
        return CheckResult(
            "android_build_tools", "Android build-tools", False, "no Android SDK",
            "Android build-tools not found, please install the Android SDK first.",
        )
    directory = root / "build-tools"
    versions = sorted(
        (entry.name for entry in directory.iterdir() if entry.is_dir()),
        key=_version_key,
    ) if directory.is_dir() else []
    ok = bool(versions)
    error = "" if ok else (
        "Android build-tools not found in the SDK, please install them with "
        'sdkmanager "build-tools;34.0.0".'
    )
    detail = versions[-1] if versions else f"none under {directory}"
    return CheckResult("android_build_tools", "Android build-tools", ok, detail, error)


def _adb_executable() -> Optional[str]:
    """``<sdk>/platform-tools/adb`` when present, else ``adb`` from ``PATH``."""
    root = _android_sdk_root()
    if root is not None:
        for name in ("adb.exe", "adb"):
            candidate = root / "platform-tools" / name
            if candidate.is_file():
                return str(candidate)
    return shutil.which("adb")


def _check_adb() -> CheckResult:
    """The Android debug bridge must be available."""
    executable = _adb_executable()
    if executable is None:
        return CheckResult("adb", "Android adb", False, "not found",
                           "adb not found, please install the Android platform-tools.")
    output = _run([executable, "version"])
    version = ""
    if output:
        match = _SEMVER_RE.search(output)
        version = match.group(1) if match else output.splitlines()[0]
    return CheckResult("adb", "Android adb", True, f"adb {version}".strip())


# ---------------------------------------------------------------------------
# OCR toolchain (env override -> repo tools/ocr -> PATH)
# ---------------------------------------------------------------------------
def _tesseract_executable() -> Optional[str]:
    """``TESSERACT_CMD`` -> ``tools/ocr/tesseract`` -> ``PATH``."""
    override = (os.getenv("TESSERACT_CMD") or "").strip()
    if override:
        candidate = Path(override).expanduser()
        if candidate.is_dir():
            for name in _TESSERACT_NAMES:
                if (candidate / name).is_file():
                    return str(candidate / name)
        elif candidate.is_file():
            return str(candidate)
    directory = _OCR_TOOLS_DIR / "tesseract"
    for name in _TESSERACT_NAMES:
        if (directory / name).is_file():
            return str(directory / name)
    return shutil.which("tesseract")


def _check_tesseract() -> CheckResult:
    """Tesseract OCR must be resolvable and report a version."""
    executable = _tesseract_executable()
    if executable is None:
        return CheckResult(
            "tesseract", "Tesseract OCR", False, "not found",
            "Tesseract OCR not found, please install Tesseract or set TESSERACT_CMD "
            "(the repo bundle lives in tools/ocr/tesseract).",
        )
    output = _run([executable, "--version"])
    version = ""
    if output:
        match = _SEMVER_RE.search(output)
        version = match.group(1) if match else output.splitlines()[0]
    return CheckResult("tesseract", "Tesseract OCR", True,
                       f"tesseract {version}".strip())


def _pdftoppm_executable() -> Optional[str]:
    """``POPPLER_PATH`` -> ``tools/ocr/poppler/<bin>`` -> ``PATH``."""
    override = (os.getenv("POPPLER_PATH") or "").strip()
    if override:
        candidate = Path(override).expanduser()
        directory = candidate if candidate.is_dir() else candidate.parent
        for name in _PDFTOPPM_NAMES:
            if (directory / name).is_file():
                return str(directory / name)
    for parts in _POPPLER_BIN_DIRS:
        directory = _OCR_TOOLS_DIR.joinpath(*parts)
        for name in _PDFTOPPM_NAMES:
            if (directory / name).is_file():
                return str(directory / name)
    return shutil.which("pdftoppm")


def _check_poppler() -> CheckResult:
    """Poppler's ``pdftoppm`` must be resolvable and report a version."""
    executable = _pdftoppm_executable()
    if executable is None:
        return CheckResult(
            "poppler", "Poppler (pdftoppm)", False, "not found",
            "Poppler (pdftoppm) not found, please install Poppler or set POPPLER_PATH "
            "(the repo bundle lives in tools/ocr/poppler).",
        )
    output = _run([executable, "-v"])
    version = ""
    if output:
        match = _SEMVER_RE.search(output)
        version = match.group(1) if match else output.splitlines()[0]
    return CheckResult("poppler", "Poppler (pdftoppm)", True,
                       f"pdftoppm {version}".strip())


# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------
def _looks_like_model_dir(path: Path) -> bool:
    """True for a directory that holds a usable sentence-transformers model."""
    if not path.is_dir():
        return False
    if (path / "config.json").is_file() or (path / "modules.json").is_file():
        return True
    snapshots = path / "snapshots"
    return snapshots.is_dir() and any(child.is_dir() for child in snapshots.iterdir())


def _embedding_model_dir() -> Optional[Path]:
    """A local copy of ``all-MiniLM-L6-v2`` (HF / sentence-transformers caches)."""
    override = (os.getenv("EMBEDDING_MODEL_PATH") or "").strip()
    if override and _looks_like_model_dir(Path(override).expanduser()):
        return Path(override).expanduser()

    roots: List[Path] = []
    for name in ("SENTENCE_TRANSFORMERS_HOME", "HF_HOME", "TRANSFORMERS_CACHE"):
        value = (os.getenv(name) or "").strip()
        if value:
            roots.append(Path(value).expanduser())
    roots.append(Path.home() / ".cache" / "torch" / "sentence_transformers")
    roots.append(Path.home() / ".cache" / "huggingface" / "hub")

    candidates = [
        Path.home() / ".cache" / "torch" / "sentence_transformers"
        / "sentence-transformers_all-MiniLM-L6-v2",
        Path.home() / ".cache" / "huggingface" / "hub"
        / "models--sentence-transformers--all-MiniLM-L6-v2",
        _BACKEND_DIR / "models" / "all-MiniLM-L6-v2",
    ]
    for root in roots:
        if root.is_dir():
            candidates.append(root / "sentence-transformers_all-MiniLM-L6-v2")
            candidates.append(root / "models--sentence-transformers--all-MiniLM-L6-v2")
    for candidate in candidates:
        if _looks_like_model_dir(candidate):
            return candidate
    return None


def _check_embedding_model() -> CheckResult:
    """The builder locks to ``all-MiniLM-L6-v2``, so a local copy must exist."""
    directory = _embedding_model_dir()
    ok = directory is not None
    error = "" if ok else (
        f"Embedding model '{EMBEDDING_MODEL_SHORT}' is not available offline, "
        f"please download it once so the builder can embed document chunks."
    )
    return CheckResult("embedding_model", "Embedding model", ok,
                       str(directory) if directory else "not found", error)


def _gguf_model_path(settings: Any) -> Path:
    """The enrichment GGUF path, resolved exactly like the LLM service does."""
    configured = getattr(settings, "model_path", None)
    if configured is None:
        return _BACKEND_DIR / "models" / GGUF_MODEL_FILENAME
    path = Path(configured).expanduser()
    if not path.is_absolute():
        path = _BACKEND_DIR / path
    return path


def _check_gguf_model(settings: Any) -> CheckResult:
    """The mandatory enrichment model: present, readable and the right size."""
    if not getattr(settings, "enabled", False):
        # Tests only: enrichment is switched off, so no model is required.
        return CheckResult("gguf_model", "Enrichment model", True,
                           "not required (enrichment disabled - tests only)")
    path = _gguf_model_path(settings)
    if not path.is_file():
        return CheckResult(
            "gguf_model", "Enrichment model", False, f"missing at {path}",
            f"Enrichment model '{GGUF_MODEL_FILENAME}' not found at {path}, "
            f"please place the GGUF model there or set LLM_MODEL_PATH.",
        )
    try:
        with open(path, "rb") as handle:
            handle.read(1)
        size = path.stat().st_size
    except OSError as exc:
        return CheckResult(
            "gguf_model", "Enrichment model", False, str(exc),
            f"Enrichment model '{GGUF_MODEL_FILENAME}' is not readable: {exc}",
        )
    minimum = _env_int("LLM_MODEL_MIN_BYTES", MIN_GGUF_BYTES)
    maximum = _env_int("LLM_MODEL_MAX_BYTES", MAX_GGUF_BYTES)
    ok = minimum <= size <= maximum
    error = "" if ok else (
        f"Enrichment model '{GGUF_MODEL_FILENAME}' looks incomplete "
        f"({_gb(size)} GB; expected {_gb(minimum)}-{_gb(maximum)} GB), "
        f"please copy the full model file."
    )
    return CheckResult("gguf_model", "Enrichment model", ok,
                       f"{_gb(size)} GB at {path}", error)


# ---------------------------------------------------------------------------
# The gate
# ---------------------------------------------------------------------------
def run_readiness_checks(settings: Any = None) -> ReadinessReport:
    """Run every prerequisite check once and return the report (never raises)."""
    if settings is None:
        from app.config import settings as default_settings

        settings = default_settings

    report = ReadinessReport()
    checks = (
        _check_python,
        _check_packages,
        _check_sqlite,
        _check_java,
        _check_android_sdk,
        _check_build_tools,
        _check_adb,
        _check_tesseract,
        _check_poppler,
        _check_embedding_model,
        lambda: _check_gguf_model(settings),
        lambda: _check_disk_space(settings),
        _check_ram,
    )
    for check in checks:
        try:
            report.checks.append(check())
        except Exception as exc:  # noqa: BLE001 - a check must never crash startup
            logger.exception("readiness check failed unexpectedly")
            report.checks.append(CheckResult(
                "unknown", "Readiness check", False, str(exc),
                f"A readiness check crashed: {exc}",
            ))

    passed = sum(1 for check in report.checks if check.ok)
    logger.info("Readiness gate: %s (%d/%d checks passed).",
                report.status, passed, len(report.checks))
    for line in report.errors:
        logger.error("Readiness problem: %s", line)
    return report
