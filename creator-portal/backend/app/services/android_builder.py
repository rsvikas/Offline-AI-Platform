"""Optional Android packaging stage (opt-in via ``ENABLE_ANDROID_BUILD``).

Takes a job's generated ``manifest.json`` + ``knowledge.db`` and turns them into
an installable Android artefact (``.apk`` / ``.aab``) inside the job's
``output/`` directory.

Isolation is the whole point of this module — the repository's
``app/src/main/assets/`` tree is **never** written to. Instead we:

1. copy the Gradle project into a per-job staging workspace outside the repo
   (``{WORK_DIR}/android-staging/<short hash>``),
2. inject the job's ``manifest.json`` and ``knowledge.db`` into that *copy*,
3. run the requested Gradle task with ``-p <staging>`` and an environment whose
   ``ANDROID_HOME`` / ``ANDROID_SDK_ROOT`` are populated from the existing
   environment or ``sdk.dir`` in ``local.properties``,
4. copy the produced artefact back into the job's ``output/`` directory, and
5. delete the staging workspace, logging a warning if anything survives.

Gradle is invoked through :func:`run_gradle`, a single seam that tests stub out,
so the automated suite never shells out to a real build.

Windows notes
-------------
* The per-job folder is a 12-character hash (see :func:`staging_name`) because
  Gradle's generated trees (``app/build/generated/ksp/...``) are deep and the
  260-character ``MAX_PATH`` limit is easy to hit; :func:`remove_staging_tree`
  also retries through the ``\\\\?\\`` extended-length prefix.
* ``ANDROID_HOME`` / ``ANDROID_SDK_ROOT`` are often unset on Windows machines
  that only have ``local.properties``; :func:`gradle_environment` fills them in.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shlex
import shutil
import subprocess
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Mapping, Optional, Tuple

from app.config import settings

logger = logging.getLogger(__name__)

LogFn = Callable[[str], None]

# Friendly build-type names -> Gradle task names.
TASK_ALIASES = {
    "debug": "assembleDebug",
    "assembledebug": "assembleDebug",
    "assemble_debug": "assembleDebug",
    "release": "assembleRelease",
    "assemblerelease": "assembleRelease",
    "assemble_release": "assembleRelease",
    "bundle": "bundleRelease",
    "aab": "bundleRelease",
    "bundlerelease": "bundleRelease",
    "bundle_release": "bundleRelease",
}

# Artefact kind -> search glob inside the staging workspace.
_ARTIFACT_GLOBS = {
    "apk": "app/build/outputs/apk/**/*.apk",
    "aab": "app/build/outputs/bundle/**/*.aab",
}

# Root files copied verbatim into the staging workspace.
_STAGED_ROOT_FILES = (
    "gradlew",
    "gradlew.bat",
    "gradle.properties",
    "settings.gradle.kts",
    "build.gradle.kts",
    "local.properties",
)

_DEFAULT_DATABASE_RELATIVE = "databases/knowledge.db"

# Windows caps paths at 260 characters and Gradle's generated trees
# (``app/build/generated/ksp/...``) already add ~150 of them, so the per-job
# staging folder is a short hash rather than the full 32-character job id.
STAGING_NAME_LENGTH = 12

# Environment variables Gradle / AGP use to locate the Android SDK.
_SDK_ENV_VARS = ("ANDROID_HOME", "ANDROID_SDK_ROOT")


def normalize_task(value: str) -> str:
    """Map a friendly build type ("debug"/"release"/"bundle") to a Gradle task."""
    key = (value or "").strip()
    task = TASK_ALIASES.get(key.lower())
    if task:
        return task
    # Fall back to treating the value as a literal Gradle task name.
    return key or "assembleDebug"


def artifact_kind(task: str) -> str:
    """Return ``"aab"`` for bundling tasks, otherwise ``"apk"``."""
    return "aab" if "bundle" in task.lower() else "apk"


def parse_included_modules(settings_file: Path) -> List[str]:
    """Return the Gradle modules declared by ``include(":a:b")`` lines.

    ``":core:database"`` becomes ``"core/database"`` (the leading colon is a
    Gradle path separator, not a filesystem root).
    """
    if not settings_file.is_file():
        return []
    text = settings_file.read_text(encoding="utf-8", errors="replace")
    return [
        match.lstrip(":").replace(":", "/")
        for match in re.findall(r'include\(\s*"(:[^"]+)"\s*\)', text)
    ]


def staging_name(job_id: str) -> str:
    """Return a compact, unique staging folder name for ``job_id``.

    A short deterministic hash keeps the staged path well clear of the Windows
    260-character ``MAX_PATH`` limit (Gradle's generated trees are deep) while
    staying collision-free across jobs. The job id is still logged alongside the
    staging path, so the mapping stays traceable.
    """
    digest = hashlib.sha256((job_id or "job").encode("utf-8")).hexdigest()
    return digest[:STAGING_NAME_LENGTH]


def _long_path(path: Path) -> str:
    """Return a Windows extended-length (``\\\\?\\``) path so >260 chars work."""
    resolved = str(Path(path).resolve())
    if os.name != "nt" or resolved.startswith("\\\\?\\"):
        return resolved
    if resolved.startswith("\\\\"):
        return "\\\\?\\UNC\\" + resolved[2:]
    return "\\\\?\\" + resolved


def _leftover_files(path: Path) -> List[Path]:
    """Return the files still present under ``path`` (long-path aware)."""
    try:
        root = Path(_long_path(path))
        return [entry for entry in root.rglob("*") if entry.is_file()]
    except OSError:
        return []


def remove_staging_tree(path: Path, log: Optional[LogFn] = None) -> bool:
    """Delete a staging workspace, coping with Windows ``MAX_PATH``.

    Tries a plain ``shutil.rmtree`` first, then retries through the
    extended-length ``\\\\?\\`` prefix that lifts the 260-character limit.
    Returns ``True`` when nothing is left. Otherwise it logs a clear warning
    (instead of silently swallowing the failure) naming what still remains.
    """
    if not path.exists():
        return True

    last_error: Optional[BaseException] = None
    for candidate in (str(path), _long_path(path)):
        try:
            shutil.rmtree(candidate)
        except OSError as exc:
            last_error = exc
            continue
        if not path.exists():
            return True

    leftovers = _leftover_files(path)
    sample = ", ".join(entry.name for entry in leftovers[:3])
    logger.warning(
        "Staging cleanup incomplete for %s (%s file(s) left): %s",
        path,
        len(leftovers),
        last_error,
    )
    if log:
        log(
            f"WARNING: could not fully remove the staging workspace {path} "
            f"({len(leftovers)} file(s) left{'; e.g. ' + sample if sample else ''}). "
            "Delete it manually, or enable Windows long-path support "
            "(see the backend README's Android packaging notes)."
        )
    return False


def _staged_wrapper(staging_dir: Path) -> Path:
    """Prefer the wrapper inside the staging copy so the build is self-contained."""
    configured = Path(settings.android_gradle_wrapper)
    staged = staging_dir / configured.name
    return staged if staged.is_file() else configured


def gradle_command(staging_dir: Path, task: str) -> List[str]:
    """Build the Gradle command line for a staged build (Windows-safe)."""
    wrapper = _staged_wrapper(staging_dir)
    args = [str(wrapper), "-p", str(staging_dir), task]
    if settings.android_extra_args.strip():
        args.extend(shlex.split(settings.android_extra_args))
    if os.name == "nt" and wrapper.suffix.lower() in {".bat", ".cmd"}:
        # CreateProcess cannot execute a .bat directly; go through cmd.exe.
        return ["cmd", "/c", *args]
    return args


def _read_sdk_dir(local_properties: Path) -> Optional[Path]:
    """Return ``sdk.dir`` from a ``local.properties`` file, when it resolves."""
    if not local_properties.is_file():
        return None
    try:
        lines = local_properties.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, _, value = stripped.partition("=")
        if key.strip() != "sdk.dir":
            continue
        # Java properties escape ':' as '\:' and '\' as '\\'.
        raw = value.strip().replace("\\:", ":").replace("\\\\", "\\")
        if raw:
            candidate = Path(raw).expanduser()
            if candidate.is_dir():
                return candidate
    return None


def resolve_android_sdk(staging_dir: Optional[Path] = None) -> Optional[Path]:
    """Locate the Android SDK from the environment or ``local.properties``.

    Prefers ``ANDROID_HOME`` / ``ANDROID_SDK_ROOT`` when they point at an
    existing directory, then falls back to ``sdk.dir`` in the staged copy's
    ``local.properties`` and finally in the source project's.
    """
    for name in _SDK_ENV_VARS:
        raw = os.environ.get(name)
        if raw and raw.strip():
            candidate = Path(raw.strip().strip('"')).expanduser()
            if candidate.is_dir():
                return candidate

    candidates: List[Path] = []
    if staging_dir is not None:
        candidates.append(Path(staging_dir) / "local.properties")
    candidates.append(Path(settings.android_project_dir) / "local.properties")
    for local_properties in candidates:
        sdk = _read_sdk_dir(local_properties)
        if sdk is not None:
            return sdk
    return None


def gradle_environment(staging_dir: Optional[Path] = None) -> Dict[str, str]:
    """Return the environment for a staged build with the SDK vars populated.

    Gradle / AGP read ``ANDROID_HOME`` and ``ANDROID_SDK_ROOT``. On machines
    where only ``local.properties`` carries ``sdk.dir``, both are set here so the
    staged build resolves the SDK even when the variables are unset.
    """
    env = dict(os.environ)
    sdk = resolve_android_sdk(staging_dir)
    if sdk is not None:
        env["ANDROID_HOME"] = str(sdk)
        env["ANDROID_SDK_ROOT"] = str(sdk)
    return env


def run_gradle(
    command: List[str],
    cwd: Path,
    timeout: int,
    env: Optional[Mapping[str, str]] = None,
):
    """Execute the Gradle wrapper (single seam, stubbed by the tests).

    ``env`` is the environment handed to the child process (see
    :func:`gradle_environment`), so the staged build always sees
    ``ANDROID_HOME`` / ``ANDROID_SDK_ROOT``.
    """
    return subprocess.run(
        command,
        cwd=str(cwd),
        env=dict(env) if env is not None else None,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def inject_assets(
    staging_dir: Path,
    manifest_path: Path,
    database_path: Path,
    extra_assets: Optional[Iterable[Path]] = None,
) -> Tuple[Path, Path]:
    """Copy the job's manifest, database and extra JSONs into the staged assets.

    ``extra_assets`` carries the generated ``aliases.json`` / ``documents.json``
    (see ``app/services/db_jsons.py``); they land next to ``manifest.json`` in
    the *staging copy* only, so the repository's ``app/src/main/assets/`` is
    never written to.
    """
    assets = staging_dir / "app" / "src" / "main" / "assets"

    staged_manifest = assets / "manifest.json"
    staged_manifest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(manifest_path, staged_manifest)

    # Honour the manifest's own database_file entry (defaults to the app path).
    relative = _DEFAULT_DATABASE_RELATIVE
    try:
        declared = json.loads(staged_manifest.read_text(encoding="utf-8")).get("database_file")
        candidate = Path(str(declared)) if declared else None
        if candidate and not candidate.is_absolute() and ".." not in candidate.parts:
            relative = candidate.as_posix()
    except (OSError, json.JSONDecodeError):
        logger.warning("Could not read database_file from the job manifest; using the default.")

    staged_database = assets / relative
    staged_database.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(database_path, staged_database)

    for extra in extra_assets or ():
        source = Path(extra)
        if not source.is_file():
            continue
        target = assets / source.name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
    return staged_manifest, staged_database


def stage_project(
    staging_dir: Path,
    project_dir: Path,
    manifest_path: Path,
    database_path: Path,
    extra_assets: Optional[Iterable[Path]] = None,
) -> List[str]:
    """Copy the Gradle project into ``staging_dir`` and inject the job assets.

    Only the modules declared in ``settings.gradle.kts`` are copied, and
    ``build`` / ``.gradle`` directories are skipped, so staging stays small.
    Returns the list of staged modules.
    """
    if staging_dir.exists():
        remove_staging_tree(staging_dir)
    staging_dir.mkdir(parents=True, exist_ok=True)

    for name in _STAGED_ROOT_FILES:
        source = project_dir / name
        if source.is_file():
            shutil.copy2(source, staging_dir / name)

    gradle_dir = project_dir / "gradle"
    if gradle_dir.is_dir():
        shutil.copytree(gradle_dir, staging_dir / "gradle", dirs_exist_ok=True)

    modules = parse_included_modules(staging_dir / "settings.gradle.kts")
    if not modules:
        raise RuntimeError(
            f"No Gradle modules found in {staging_dir / 'settings.gradle.kts'}; "
            "cannot stage an Android build."
        )

    ignore = shutil.ignore_patterns("build", ".gradle")
    for module in modules:
        source = project_dir / module
        if not source.is_dir():
            raise RuntimeError(f"Gradle module '{module}' not found at {source}.")
        shutil.copytree(source, staging_dir / module, ignore=ignore, dirs_exist_ok=True)

    inject_assets(staging_dir, manifest_path, database_path, extra_assets)
    return modules


def find_artifact(staging_dir: Path, task: str) -> Optional[Path]:
    """Return the newest ``.apk`` / ``.aab`` produced by the staged build."""
    pattern = _ARTIFACT_GLOBS[artifact_kind(task)]
    matches = [path for path in staging_dir.glob(pattern) if path.is_file()]
    if not matches:
        return None
    return max(matches, key=lambda path: path.stat().st_mtime)


def build_android_package(
    job_id: str,
    output_dir: Path,
    manifest_path: Path,
    database_path: Path,
    on_log: Optional[LogFn] = None,
    extra_assets: Optional[Iterable[Path]] = None,
) -> Dict[str, Optional[str]]:
    """Build an Android artefact for ``job_id`` and copy it into ``output_dir``.

    ``extra_assets`` are additional files staged next to ``manifest.json`` in the
    APK's assets (the generated ``aliases.json`` / ``documents.json``).
    Returns ``{"status", "task", "kind", "artifact_path", "artifact_name"}``.
    Raises ``RuntimeError`` with a clear message when the build fails; the
    staging workspace is always removed afterwards (unless
    ``ANDROID_KEEP_STAGING`` is enabled).
    """
    log: LogFn = on_log or (lambda message: None)
    task = normalize_task(settings.android_build_task)
    kind = artifact_kind(task)
    staging_dir = settings.android_staging_root / staging_name(job_id)
    staged_extras = [Path(extra) for extra in (extra_assets or ()) if Path(extra).is_file()]

    try:
        log(f"Staging an isolated Android project copy at {staging_dir} (job {job_id}).")
        modules = stage_project(
            staging_dir,
            Path(settings.android_project_dir),
            manifest_path,
            database_path,
            staged_extras,
        )
        log(
            f"Staged modules: {', '.join(modules)}. "
            "Job assets were injected into the copy only."
        )
        if staged_extras:
            log(f"Staged extra assets: {', '.join(path.name for path in staged_extras)}.")

        command = gradle_command(staging_dir, task)
        env = gradle_environment(staging_dir)
        log(f"Android SDK for the staged build: {env.get('ANDROID_HOME') or 'NOT FOUND'}")
        log(f"Running Gradle task '{task}': {' '.join(command)}")
        try:
            completed = run_gradle(
                command, staging_dir, settings.android_build_timeout_seconds, env
            )
        except FileNotFoundError as exc:
            raise RuntimeError(f"Gradle wrapper not found: {exc}") from exc
        except subprocess.TimeoutExpired:
            raise RuntimeError(
                f"Gradle build timed out after {settings.android_build_timeout_seconds}s."
            )

        for line in (completed.stdout or "").splitlines():
            log(f"gradle: {line}")
        for line in (completed.stderr or "").splitlines():
            log(f"gradle(err): {line}")

        if completed.returncode != 0:
            raise RuntimeError(
                f"Gradle task '{task}' failed with exit code {completed.returncode}."
            )

        artifact = find_artifact(staging_dir, task)
        if artifact is None:
            raise RuntimeError(
                f"Gradle task '{task}' succeeded but no .{kind} artefact was found "
                "under app/build/outputs/."
            )

        output_dir.mkdir(parents=True, exist_ok=True)
        destination = output_dir / artifact.name
        shutil.copy2(artifact, destination)
        log(
            f"Android {kind.upper()} written to {destination} "
            f"({destination.stat().st_size:,} bytes)."
        )
        return {
            "status": "succeeded",
            "task": task,
            "kind": kind,
            "artifact_path": str(destination),
            "artifact_name": destination.name,
        }
    finally:
        if settings.android_keep_staging:
            log(f"Keeping the staging workspace at {staging_dir} (ANDROID_KEEP_STAGING=true).")
        elif remove_staging_tree(staging_dir, log):
            log(f"Staging workspace removed: {staging_dir}")


