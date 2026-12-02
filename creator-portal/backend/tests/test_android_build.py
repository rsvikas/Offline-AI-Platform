"""Tests for the optional Android packaging stage (``ENABLE_ANDROID_BUILD``).

Covers:
  * disabled (the default): no staging directory, no Gradle call, no android
    fields in the job output;
  * enabled + mocked Gradle: the isolated staging copy receives the job's
    assets, the APK is copied into the job's ``output/``, and the staging
    workspace is removed afterwards;
  * enabled + failing Gradle: the job raises a clear error and staging is still
    cleaned up;
  * Windows reliability helpers: compact (hashed) staging folder names that keep
    the path well under ``MAX_PATH``, cleanup that warns instead of silently
    swallowing failures, and ``ANDROID_HOME`` / ``ANDROID_SDK_ROOT`` propagation
    into the Gradle environment.

Throughout, both the fake project's assets and the real repository's
``app/src/main/assets/`` are asserted byte-identical, and Gradle is never
actually executed.

Run with:  python tests/test_android_build.py
"""
import dataclasses
import hashlib
import json
import os
import sys
import tempfile
import uuid
from pathlib import Path
from unittest import mock

BACKEND = Path(__file__).resolve().parents[1]
REPO = BACKEND.parents[1]
sys.path.insert(0, str(BACKEND))

from app import config as app_config  # noqa: E402
from app.services import android_builder, storage  # noqa: E402
from app.services.job_store import get_job_store  # noqa: E402
from app.workers import build_worker  # noqa: E402

STUB_BUILDER = BACKEND / "tests" / "_stub_builder.py"
REPO_ASSETS_MANIFEST = REPO / "app" / "src" / "main" / "assets" / "manifest.json"
REPO_ASSETS_DB = REPO / "app" / "src" / "main" / "assets" / "databases" / "knowledge.db"

ORIGINAL_MANIFEST = '{"package_id": "ORIGINAL_PACK", "display_name": "Original"}\n'
ORIGINAL_DB = b"ORIGINAL-DB-BYTES-MUST-NOT-CHANGE"
APK_BYTES = b"PK\x03\x04fake-apk-payload"
TOKEN = uuid.uuid4().hex[:8]

CAPTURED = {}


class _Completed:
    """Minimal ``subprocess.CompletedProcess`` stand-in."""

    def __init__(self, returncode, stdout="", stderr=""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


def _digest(path: Path):
    """SHA-256 of a file, or ``None`` when it does not exist."""
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None


def _make_fake_project(root: Path) -> Path:
    """Create a minimal Gradle project mirroring the real repository layout."""
    project = root / "android-project"
    (project / "gradle" / "wrapper").mkdir(parents=True)
    (project / "gradle" / "wrapper" / "gradle-wrapper.jar").write_bytes(b"jar")
    (project / "gradle" / "libs.versions.toml").write_text("[versions]\n", encoding="utf-8")
    (project / "gradlew").write_text("#!/bin/sh\n", encoding="utf-8")
    (project / "gradlew.bat").write_text("@echo off\n", encoding="utf-8")
    (project / "gradle.properties").write_text("org.gradle.jvmargs=-Xmx1g\n", encoding="utf-8")
    (project / "local.properties").write_text("sdk.dir=C\\Android\\Sdk\n", encoding="utf-8")
    (project / "build.gradle.kts").write_text("// root\n", encoding="utf-8")
    # Real directories so ``sdk.dir`` / ANDROID_HOME resolve successfully.
    # (Written after the placeholder local.properties above, so this wins.)
    fake_sdk = root / "fake-sdk"
    fake_sdk.mkdir(parents=True, exist_ok=True)
    (root / "other-sdk").mkdir(parents=True, exist_ok=True)
    (project / "local.properties").write_text(
        "sdk.dir=" + fake_sdk.as_posix() + "\n", encoding="utf-8"
    )

    (project / "settings.gradle.kts").write_text(
        'rootProject.name = "Fake"\ninclude(":app")\ninclude(":core:database")\n',
        encoding="utf-8",
    )

    assets = project / "app" / "src" / "main" / "assets"
    (assets / "databases").mkdir(parents=True)
    (assets / "manifest.json").write_text(ORIGINAL_MANIFEST, encoding="utf-8")
    (assets / "databases" / "knowledge.db").write_bytes(ORIGINAL_DB)
    (project / "app" / "build.gradle.kts").write_text("// app\n", encoding="utf-8")

    (project / "core" / "database").mkdir(parents=True)
    (project / "core" / "database" / "build.gradle.kts").write_text("// core\n", encoding="utf-8")

    # A stale build output that must NOT be copied into the staging workspace.
    (project / "app" / "build" / "stale").mkdir(parents=True)
    (project / "app" / "build" / "stale" / "junk.txt").write_text("junk", encoding="utf-8")
    return project


def _fake_gradle(returncode: int = 0):
    """Return a stubbed Gradle runner that records the staging workspace state."""

    def runner(command, cwd, timeout, env=None):
        staging = Path(cwd)
        CAPTURED["command"] = list(command)
        CAPTURED["cwd"] = str(staging)
        CAPTURED["env"] = dict(env or {})
        CAPTURED["staged_manifest"] = (
            staging / "app" / "src" / "main" / "assets" / "manifest.json"
        ).read_text(encoding="utf-8")
        CAPTURED["staged_db"] = (
            staging / "app" / "src" / "main" / "assets" / "databases" / "knowledge.db"
        ).read_bytes()
        CAPTURED["staged_stale_build"] = (
            staging / "app" / "build" / "stale" / "junk.txt"
        ).is_file()

        if returncode == 0:
            target = staging / "app" / "build" / "outputs" / "apk" / "debug"
            target.mkdir(parents=True, exist_ok=True)
            (target / "app-debug.apk").write_bytes(APK_BYTES)
        return _Completed(
            returncode, "BUILD SUCCESSFUL\n", "" if returncode == 0 else "BUILD FAILED\n"
        )

    return runner


def _apply_settings(**overrides):
    """Point every module that holds a settings reference at a modified copy."""
    new = dataclasses.replace(app_config.settings, **overrides)
    app_config.settings = new
    storage.settings = new
    build_worker.settings = new
    android_builder.settings = new
    return new


def _restore_settings(original) -> None:
    app_config.settings = original
    storage.settings = original
    build_worker.settings = original
    android_builder.settings = original


def _run_job(work: Path, job_id: str, **overrides):
    """Create a job and run the pipeline with a stubbed ingestion step."""
    command = (
        f'"{sys.executable}" "{STUB_BUILDER}" '
        f'--source-dir "{{source_dir}}" --output-dir "{{output_dir}}"'
    )
    _apply_settings(work_dir=work, ingestion_command=command, **overrides)

    storage.ensure_job_dirs(job_id)
    storage.save_upload_bytes(job_id, "notes.md", b"# Notes\n\nSample text for the android test.\n")
    storage.write_input_fields(
        job_id, {"package_id": "android_test_v1", "display_name": "Android Test"}
    )

    store = get_job_store()
    store.create(job_id, source_files=["notes.md"])
    build_worker._run_pipeline(store, job_id)
    return store.get(job_id)


def main() -> int:
    repo_manifest_before = _digest(REPO_ASSETS_MANIFEST)
    repo_db_before = _digest(REPO_ASSETS_DB)
    original_settings = app_config.settings
    original_runner = android_builder.run_gradle

    job_disabled = f"job-disabled-{TOKEN}"
    job_enabled = f"job-enabled-{TOKEN}"
    job_failed = f"job-fail-{TOKEN}"

    # Keep SDK resolution deterministic regardless of the developer's machine.
    saved_env = {name: os.environ.get(name) for name in ("ANDROID_HOME", "ANDROID_SDK_ROOT")}
    for name in saved_env:
        os.environ.pop(name, None)

    with tempfile.TemporaryDirectory(prefix="android-build-") as tmp:
        root = Path(tmp)
        work = root / "work"
        work.mkdir(parents=True)
        project = _make_fake_project(root)
        staging_root = work / "android-staging"
        fake_sdk = root / "fake-sdk"
        other_sdk = root / "other-sdk"
        project_manifest_before = _digest(project / "app/src/main/assets/manifest.json")
        project_db_before = _digest(project / "app/src/main/assets/databases/knowledge.db")

        try:
            # ---- Case 0: reliability helpers (no Gradle, no staging) ------
            name_a = android_builder.staging_name(job_enabled)
            name_b = android_builder.staging_name(job_failed)
            assert len(name_a) == android_builder.STAGING_NAME_LENGTH, name_a
            assert name_a.isalnum(), name_a
            assert name_a == android_builder.staging_name(job_enabled), "must be deterministic"
            assert name_a != name_b, "staging names must differ per job"
            assert job_enabled not in name_a, "the long job id must not be in the path"
            # Comfortably inside the Windows 260-character budget.
            assert len(str(staging_root / name_a)) < 200, len(str(staging_root / name_a))

            # SDK: local.properties sdk.dir is used when the env vars are unset.
            assert android_builder.resolve_android_sdk(project) == fake_sdk
            env_from_props = android_builder.gradle_environment(project)
            assert env_from_props["ANDROID_HOME"] == str(fake_sdk), env_from_props["ANDROID_HOME"]
            assert env_from_props["ANDROID_SDK_ROOT"] == str(fake_sdk), env_from_props["ANDROID_SDK_ROOT"]

            # ... and an existing environment variable takes precedence.
            os.environ["ANDROID_HOME"] = str(other_sdk)
            env_override = android_builder.gradle_environment(project)
            assert env_override["ANDROID_HOME"] == str(other_sdk), env_override["ANDROID_HOME"]
            assert env_override["ANDROID_SDK_ROOT"] == str(other_sdk), env_override["ANDROID_SDK_ROOT"]
            os.environ.pop("ANDROID_HOME", None)

            # Cleanup must warn (never silently swallow) when files survive.
            stubborn = root / "stubborn-staging"
            (stubborn / "deep").mkdir(parents=True)
            (stubborn / "deep" / "file.bin").write_bytes(b"x")
            cleanup_logs = []
            with mock.patch.object(
                android_builder.shutil, "rmtree", side_effect=OSError("simulated lock")
            ):
                cleaned = android_builder.remove_staging_tree(stubborn, cleanup_logs.append)
            assert cleaned is False, "a failed cleanup must report False"
            assert any(
                "could not fully remove the staging workspace" in line for line in cleanup_logs
            ), cleanup_logs
            assert stubborn.is_dir(), "the simulated failure must leave the tree in place"
            assert android_builder.remove_staging_tree(stubborn, cleanup_logs.append) is True
            assert not stubborn.exists(), "a real cleanup must remove the tree"

            # ---- Case 1: disabled (the default) ---------------------------
            CAPTURED.clear()
            android_builder.run_gradle = _fake_gradle(0)  # would be used if enabled
            record = _run_job(work, job_disabled, enable_android_build=False)
            output = record.output
            assert record.status == "completed", record
            assert output["android_artifact_path"] is None, output
            assert output["android_artifact_url"] is None, output
            assert output["android_build_task"] is None, output
            assert output["output_files"] == [
                "aliases.json", "documents.json", "knowledge.db", "manifest.json"
            ], output
            assert "command" not in CAPTURED, "Gradle must not run while disabled"
            assert not (staging_root / job_disabled).exists(), "no staging while disabled"
            assert any("Android packaging disabled" in line for line in record.logs), record.logs

            # ---- Case 2: enabled + mocked Gradle -------------------------
            CAPTURED.clear()
            record = _run_job(
                work,
                job_enabled,
                enable_android_build=True,
                android_project_dir=project,
                android_build_task="debug",
            )
            output = record.output
            assert record.status == "completed", record
            assert output["android_build_task"] == "assembleDebug", output

            artifact = Path(output["android_artifact_path"])
            assert artifact.is_file() and artifact.name == "app-debug.apk", artifact
            assert artifact.parent == storage.output_dir(job_enabled), artifact
            assert artifact.read_bytes() == APK_BYTES
            assert output["android_artifact_url"].endswith("/output/app-debug.apk"), output
            assert output["output_files"] == [
                "aliases.json", "app-debug.apk", "documents.json", "knowledge.db", "manifest.json"
            ], output

            # Gradle ran against the compact, hashed staging copy.
            staging_cwd = Path(CAPTURED["cwd"])
            assert staging_cwd.parent == staging_root, staging_cwd
            assert staging_cwd.name == android_builder.staging_name(job_enabled), staging_cwd
            assert len(staging_cwd.name) == android_builder.STAGING_NAME_LENGTH, staging_cwd.name
            assert job_enabled not in staging_cwd.name, "the long job id must not be in the path"
            assert "assembleDebug" in CAPTURED["command"], CAPTURED["command"]
            assert "-p" in CAPTURED["command"], CAPTURED["command"]
            # The SDK environment is propagated into the Gradle process.
            assert CAPTURED["env"].get("ANDROID_HOME") == str(fake_sdk), CAPTURED["env"].get("ANDROID_HOME")
            assert CAPTURED["env"].get("ANDROID_SDK_ROOT") == str(fake_sdk), CAPTURED["env"].get("ANDROID_SDK_ROOT")
            # The staged copy received the JOB's assets, not the originals.
            assert json.loads(CAPTURED["staged_manifest"])["package_id"] == "android_test_v1"
            assert CAPTURED["staged_db"] != ORIGINAL_DB, "staged db must be the job's database"
            # Pre-existing build output was not carried into staging.
            assert CAPTURED["staged_stale_build"] is False
            # Staging workspace is cleaned up after the build.
            assert not staging_cwd.exists(), "staging must be cleaned up"

            # ---- Case 3: enabled + failing Gradle ------------------------
            android_builder.run_gradle = _fake_gradle(1)
            try:
                _run_job(
                    work,
                    job_failed,
                    enable_android_build=True,
                    android_project_dir=project,
                )
            except RuntimeError as exc:
                assert "failed with exit code 1" in str(exc), exc
            else:
                raise AssertionError("expected the pipeline to fail when Gradle fails")
            assert not (
                staging_root / android_builder.staging_name(job_failed)
            ).exists(), "staging cleaned after failure"
        finally:
            android_builder.run_gradle = original_runner
            _restore_settings(original_settings)
            for name, value in saved_env.items():
                if value is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = value

        # The staged project's own assets must be byte-identical.
        assert _digest(project / "app/src/main/assets/manifest.json") == project_manifest_before
        assert _digest(project / "app/src/main/assets/databases/knowledge.db") == project_db_before

    # The real repository assets must be byte-identical too.
    assert _digest(REPO_ASSETS_MANIFEST) == repo_manifest_before
    assert _digest(REPO_ASSETS_DB) == repo_db_before

    print("ANDROID BUILD TESTS PASSED")
    print(f"  disabled job : {job_disabled}")
    print(f"  enabled job  : {job_enabled} -> app-debug.apk")
    print(f"  failed job   : {job_failed} (Gradle exit 1 -> clear error)")
    return 0


def test_android_build_stage() -> None:
    """pytest entry point (script form: ``python tests/test_android_build.py``)."""
    assert main() == 0


if __name__ == "__main__":
    raise SystemExit(main())


