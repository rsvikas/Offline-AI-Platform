"""End-to-end tests for the review-before-build pipeline option.

Both build modes are exercised through the public API (FastAPI ``TestClient``):

* ``review_before_build=false`` (the default): documents -> ``manifest.json`` +
  ``aliases.json`` + ``documents.json`` + ``knowledge.db`` -> APK, straight
  through;
* ``review_before_build=true``: the job pauses at ``awaiting_review``, the two
  JSONs are readable/editable through ``GET/PUT /api/jobs/{id}/review``, and
  ``POST /api/jobs/{id}/continue-build`` runs the staged APK build from the
  *edited* files (the staged assets must carry the edits);
* guard rails: the review/continue endpoints reject jobs that are not paused and
  invalid JSON is rejected with a clear 400.

Gradle is always stubbed, and the repository's ``app/src/main/assets/`` tree is
asserted byte-identical, so nothing outside the job's own directories is written.

Run with:  python tests/test_review_flow.py
"""
import dataclasses
import hashlib
import io
import json
import os
import sys
import tempfile
import time
import uuid
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
REPO = BACKEND.parents[1]
STUB_BUILDER = Path(__file__).resolve().parent / "_stub_builder.py"

# Isolate the run in a temporary WORK_DIR and point ingestion at the hermetic
# stub builder *before* the app (and therefore ``app.config.settings``) loads.
# Under pytest ``tests/conftest.py`` already did this; the setdefaults keep the
# script form (``python tests/test_review_flow.py``) working too.
_TMP = os.environ.get("WORK_DIR") or tempfile.mkdtemp(prefix="review-flow-")
os.environ["WORK_DIR"] = _TMP
os.environ.setdefault("STUB_RECORD_FILE", str(Path(_TMP) / "stub_args.jsonl"))
os.environ.setdefault(
    "INGESTION_COMMAND",
    f'"{sys.executable}" "{STUB_BUILDER}" '
    f'--source-dir "{{source_dir}}" --output-dir "{{output_dir}}"',
)

sys.path.insert(0, str(BACKEND))

from fastapi.testclient import TestClient  # noqa: E402

from app import config as app_config  # noqa: E402
from app.main import app  # noqa: E402
from app.services import android_builder, storage  # noqa: E402
from app.workers import build_worker  # noqa: E402

REPO_ASSETS_MANIFEST = REPO / "app" / "src" / "main" / "assets" / "manifest.json"
REPO_ASSETS_DB = REPO / "app" / "src" / "main" / "assets" / "databases" / "knowledge.db"

APK_BYTES = b"PK\x03\x04fake-apk-payload"
ORIGINAL_MANIFEST = '{"package_id": "ORIGINAL_PACK", "display_name": "Original"}\n'
ORIGINAL_DB = b"ORIGINAL-DB-BYTES-MUST-NOT-CHANGE"
TOKEN = uuid.uuid4().hex[:8]

CAPTURED = {}

PDF_TEXT = (
    "Karnataka Municipal Corporations Act. The Commissioner may grant a building "
    "licence. Every building licence application needs a sanctioned plan. The "
    "Commissioner shall inspect the building before granting the building licence."
)


def _digest(path: Path):
    """SHA-256 of a file, or ``None`` when it does not exist."""
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None


def _write_pdf(path: Path) -> bool:
    """Write a tiny real PDF with text; returns False when PyMuPDF is missing."""
    try:
        import pymupdf  # type: ignore
    except ImportError:
        try:
            import fitz as pymupdf  # type: ignore
        except ImportError:
            path.write_bytes(b"%PDF-1.4 fake")
            return False
    document = pymupdf.open()
    page = document.new_page()
    page.insert_text((72, 72), PDF_TEXT)
    document.save(str(path))
    document.close()
    return True


class _Completed:
    """Minimal ``subprocess.CompletedProcess`` stand-in."""

    def __init__(self, returncode, stdout="", stderr=""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


def _make_fake_project(root: Path) -> Path:
    """Create a minimal Gradle project mirroring the real repository layout."""
    project = root / "android-project"
    (project / "gradle" / "wrapper").mkdir(parents=True)
    (project / "gradle" / "wrapper" / "gradle-wrapper.jar").write_bytes(b"jar")
    (project / "gradlew").write_text("#!/bin/sh\n", encoding="utf-8")
    (project / "gradlew.bat").write_text("@echo off\n", encoding="utf-8")
    (project / "gradle.properties").write_text("org.gradle.jvmargs=-Xmx1g\n", encoding="utf-8")
    (project / "build.gradle.kts").write_text("// root\n", encoding="utf-8")
    fake_sdk = root / "fake-sdk"
    fake_sdk.mkdir(parents=True, exist_ok=True)
    (project / "local.properties").write_text(
        "sdk.dir=" + fake_sdk.as_posix() + "\n", encoding="utf-8"
    )
    (project / "settings.gradle.kts").write_text(
        'rootProject.name = "Fake"\ninclude(":app")\n', encoding="utf-8"
    )
    assets = project / "app" / "src" / "main" / "assets"
    (assets / "databases").mkdir(parents=True)
    (assets / "manifest.json").write_text(ORIGINAL_MANIFEST, encoding="utf-8")
    (assets / "databases" / "knowledge.db").write_bytes(ORIGINAL_DB)
    (project / "app" / "build.gradle.kts").write_text("// app\n", encoding="utf-8")
    return project


def _fake_gradle(returncode: int = 0):
    """Return a stubbed Gradle runner that records the staged assets."""

    def runner(command, cwd, timeout, env=None):
        staging = Path(cwd)
        assets = staging / "app" / "src" / "main" / "assets"
        CAPTURED["command"] = list(command)
        CAPTURED["cwd"] = str(staging)
        CAPTURED["staged_manifest"] = (assets / "manifest.json").read_text(encoding="utf-8")
        aliases = assets / "aliases.json"
        CAPTURED["staged_aliases"] = (
            aliases.read_text(encoding="utf-8") if aliases.is_file() else None
        )
        documents = assets / "documents.json"
        CAPTURED["staged_documents"] = (
            documents.read_text(encoding="utf-8") if documents.is_file() else None
        )
        CAPTURED["staged_db"] = (assets / "databases" / "knowledge.db").read_bytes()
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


def _submit(client, *, review: bool, display_name: str = "Review Flow Pack") -> str:
    """POST a job with one small PDF; returns the job id."""
    pdf_path = Path(_TMP) / f"handbook-{uuid.uuid4().hex[:6]}.pdf"
    _write_pdf(pdf_path)
    data = {
        "display_name": display_name,
        "review_before_build": "true" if review else "false",
    }
    created = client.post(
        "/api/jobs",
        files=[("files", ("handbook.pdf", io.BytesIO(pdf_path.read_bytes()), "application/pdf"))],
        data=data,
    )
    assert created.status_code == 202, created.text
    return created.json()["job_id"]


def _wait_for(client, job_id: str, *, step=None, terminal=False, timeout=60.0):
    """Poll a job until ``step`` matches, it is terminal, or the timeout hits."""
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        response = client.get(f"/api/jobs/{job_id}")
        assert response.status_code == 200, response.text
        last = response.json()
        if terminal and last["status"] in {"completed", "failed"}:
            return last
        if step is not None and last["step"] == step:
            return last
        if last["status"] == "failed":
            return last
        time.sleep(0.1)
    raise AssertionError(f"Job {job_id} did not reach {step or 'a terminal state'}: {last}")


def main() -> int:
    manifest_before = _digest(REPO_ASSETS_MANIFEST)
    db_before = _digest(REPO_ASSETS_DB)
    original_settings = app_config.settings
    original_runner = android_builder.run_gradle

    with tempfile.TemporaryDirectory(prefix="review-flow-work-") as tmp:
        root = Path(tmp)
        project = _make_fake_project(root)
        project_manifest_before = _digest(project / "app/src/main/assets/manifest.json")
        project_db_before = _digest(project / "app/src/main/assets/databases/knowledge.db")
        try:
            # ---- Case 1: direct build (packaging disabled) ----------------
            _apply_settings(enable_android_build=False)
            CAPTURED.clear()
            with TestClient(app) as client:
                job_id = _submit(client, review=False)
                status = _wait_for(client, job_id, terminal=True)
                assert status["status"] == "completed", status
                assert status["step"] == "completed", status
                # The build mode is reported back on the status payload.
                assert status["review_before_build"] is False, status
                output = status["output"]
                assert output["output_files"] == [
                    "aliases.json",
                    "documents.json",
                    "knowledge.db",
                    "manifest.json",
                ], output
                assert output["aliases_url"].endswith("/output/aliases.json"), output
                assert output["documents_url"].endswith("/output/documents.json"), output
                assert output["android_artifact_path"] is None, output

                aliases = client.get(output["aliases_url"]).json()
                assert {"titles", "bodyTerms", "concepts", "synonyms"} <= set(aliases), aliases
                assert aliases["schema_version"] == 2, aliases
                assert aliases["concepts"] == [], aliases
                documents = client.get(output["documents_url"]).json()
                assert isinstance(documents, list) and len(documents) == 1, documents
                assert set(documents[0]) == {"filename", "title", "pages", "hash"}, documents
                assert documents[0]["filename"] == "handbook.pdf", documents
                assert documents[0]["title"] == "Handbook", documents

                # Review endpoints are closed for a finished job.
                put = client.put(f"/api/jobs/{job_id}/review", json={"manifest": {"a": 1}})
                assert put.status_code == 409, put.text
                assert client.post(f"/api/jobs/{job_id}/continue-build").status_code == 409
                assert client.get("/api/jobs/does-not-exist/review").status_code == 404

            # ---- Case 2: review, edit, then continue (packaging enabled) --
            android_builder.run_gradle = _fake_gradle(0)
            _apply_settings(
                enable_android_build=True,
                android_project_dir=project,
                android_build_task="debug",
            )
            CAPTURED.clear()
            with TestClient(app) as client:
                job_id = _submit(client, review=True, display_name="Paused Pack")
                paused = _wait_for(client, job_id, step="awaiting_review")
                assert paused["status"] == "running", paused
                assert paused["step"] == "awaiting_review", paused
                assert paused["progress"] == 75, paused
                # ... and the status payload reports the chosen build mode, both
                # for this job and in the recent-jobs list.
                assert paused["review_before_build"] is True, paused
                summary = next(
                    job for job in client.get("/api/jobs").json() if job["job_id"] == job_id
                )
                assert summary["review_before_build"] is True, summary
                assert paused["output"]["output_files"] == [
                    "aliases.json",
                    "documents.json",
                    "knowledge.db",
                    "manifest.json",
                ], paused["output"]
                assert "command" not in CAPTURED, "Gradle must not run before continue-build"

                review = client.get(f"/api/jobs/{job_id}/review").json()
                assert review["editable"] is True, review
                assert review["manifest"]["display_name"] == "Paused Pack", review["manifest"]
                assert "titles" in review["aliases"], review["aliases"]

                edited_manifest = dict(review["manifest"])
                edited_manifest["display_name"] = "Edited After Review"
                edited_aliases = json.loads(json.dumps(review["aliases"]))
                edited_aliases["titles"]["Handbook"] = ["Handbook", "HB"]
                edited_aliases["concepts"] = [{"term": "leave", "maps_to": "handbook"}]

                bad = client.put(f"/api/jobs/{job_id}/review", json={"aliases": {"titles": []}})
                assert bad.status_code == 400, bad.text
                assert "aliases.json" in bad.json()["detail"], bad.text
                assert client.put(f"/api/jobs/{job_id}/review", json={}).status_code == 400

                saved = client.put(
                    f"/api/jobs/{job_id}/review",
                    json={"manifest": edited_manifest, "aliases": edited_aliases},
                )
                assert saved.status_code == 200, saved.text
                assert saved.json()["manifest"]["display_name"] == "Edited After Review"

                # The edits are persisted, not just echoed back.
                output_dir = storage.output_dir(job_id)
                on_disk = json.loads((output_dir / "manifest.json").read_text(encoding="utf-8"))
                assert on_disk["display_name"] == "Edited After Review", on_disk
                disk_aliases = json.loads((output_dir / "aliases.json").read_text(encoding="utf-8"))
                assert disk_aliases["concepts"] == [{"term": "leave", "maps_to": "handbook"}]

                resumed = client.post(f"/api/jobs/{job_id}/continue-build")
                assert resumed.status_code == 202, resumed.text
                assert resumed.json()["status"] == "running", resumed.json()
                # Claimed synchronously, so a double click cannot queue two builds.
                assert client.post(f"/api/jobs/{job_id}/continue-build").status_code == 409

                done = _wait_for(client, job_id, terminal=True)
                assert done["status"] == "completed", done
                assert done["output"]["android_build_task"] == "assembleDebug", done["output"]
                assert done["output"]["android_artifact_url"].endswith("/output/app-debug.apk")
                assert done["output"]["output_files"] == [
                    "aliases.json",
                    "app-debug.apk",
                    "documents.json",
                    "knowledge.db",
                    "manifest.json",
                ], done["output"]
                assert Path(done["output"]["android_artifact_path"]).read_bytes() == APK_BYTES

                # The APK was built from the EDITED files.
                staged_manifest = json.loads(CAPTURED["staged_manifest"])
                assert staged_manifest["display_name"] == "Edited After Review", staged_manifest
                staged_aliases = json.loads(CAPTURED["staged_aliases"])
                assert staged_aliases["concepts"] == [{"term": "leave", "maps_to": "handbook"}]
                assert json.loads(CAPTURED["staged_documents"])[0]["filename"] == "handbook.pdf"
                assert CAPTURED["staged_db"] != ORIGINAL_DB
                assert not Path(CAPTURED["cwd"]).exists(), "staging must be cleaned up"

                # ... and review is closed once the build has started.
                put_after = client.put(f"/api/jobs/{job_id}/review", json={"manifest": {"a": 1}})
                assert put_after.status_code == 409, put_after.text
        finally:
            android_builder.run_gradle = original_runner
            _restore_settings(original_settings)

        assert _digest(project / "app/src/main/assets/manifest.json") == project_manifest_before
        assert _digest(project / "app/src/main/assets/databases/knowledge.db") == project_db_before

    assert _digest(REPO_ASSETS_MANIFEST) == manifest_before, "repository manifest.json changed"
    assert _digest(REPO_ASSETS_DB) == db_before, "repository knowledge.db changed"
    print("REVIEW FLOW TESTS PASSED")
    return 0


def test_review_flow() -> None:
    """pytest entry point (script form: ``python tests/test_review_flow.py``)."""
    assert main() == 0


if __name__ == "__main__":
    raise SystemExit(main())
