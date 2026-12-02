"""End-to-end smoke test for the creator portal backend.

Exercises the public API through FastAPI's ``TestClient`` (no live server
needed) and asserts the produced ``manifest.json`` on disk.

Run with:  python tests/test_smoke.py
"""
import io
import json
import os
import sys
import tempfile
import time
from pathlib import Path

# Isolate the test run in a temporary WORK_DIR *before* importing the app, and
# point ingestion at a hermetic stub builder that honours --source-dir/--output-dir
# (so the real heavy-dependency builder is never invoked). Under pytest these are
# already configured by ``tests/conftest.py``; the setdefaults keep the script
# form (``python tests/test_smoke.py``) working too.
_TMP = os.environ.get("WORK_DIR") or tempfile.mkdtemp(prefix="creator-portal-smoke-")
os.environ["WORK_DIR"] = _TMP
_STUB_BUILDER = Path(__file__).resolve().parent / "_stub_builder.py"
_STUB_RECORD = Path(
    os.environ.setdefault("STUB_RECORD_FILE", str(Path(_TMP) / "stub_args.jsonl"))
)
os.environ.setdefault(
    "INGESTION_COMMAND",
    f'"{sys.executable}" "{_STUB_BUILDER}" '
    f'--source-dir "{{source_dir}}" --output-dir "{{output_dir}}"',
)

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402


def _wait_for_terminal(client, job_id, timeout=30.0):
    """Poll a job until it reaches a terminal state, returning the payload."""
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        response = client.get(f"/api/jobs/{job_id}")
        assert response.status_code == 200, response.text
        last = response.json()
        if last["status"] in {"completed", "failed"}:
            return last
        time.sleep(0.1)
    raise AssertionError(f"Job did not finish in time: {last}")


def main() -> int:
    with TestClient(app) as client:
        assert client.get("/health").json()["status"] == "ok"

        # 0. The API also serves the static UI, so a shared link needs one URL.
        index = client.get("/")
        assert index.status_code == 200, index.text
        assert "Creator Knowledge-Pack Studio" in index.text, index.text[:200]
        assert client.get("/app.js").status_code == 200
        assert client.get("/styles.css").status_code == 200
        # ... while the API routes still take precedence over the static mount.
        assert client.get("/health").json()["status"] == "ok"

        # 1. Full submission with explicit manifest fields.
        files = [
            ("files", ("handbook.pdf", io.BytesIO(b"%PDF-1.4 fake"), "application/pdf")),
            ("files", ("faq.csv", io.BytesIO(b"q,a\nwhat,that\n"), "text/csv")),
        ]
        data = {
            "package_id": "handbook_v1",
            "display_name": "Team Handbook",
            "primary_subject": "HR",
            "version": "2.1.0",
            "role_persona": "You are an HR assistant.",
            "domain_rules": "Cite the handbook section numbers.",
            "sample_questions": json.dumps(["How do I request leave?"]),
        }
        created = client.post("/api/jobs", files=files, data=data)
        assert created.status_code == 202, created.text
        job_id = created.json()["job_id"]

        status = _wait_for_terminal(client, job_id)
        assert status["status"] == "completed", status
        assert status["step"] == "completed"
        assert status["progress"] == 100
        assert status["manifest"]["package_id"] == "handbook_v1"
        assert status["manifest"]["display_name"] == "Team Handbook"
        assert status["manifest"]["sample_questions"] == ["How do I request leave?"]
        assert status["output"]["output_files"] == [
            "aliases.json", "documents.json", "knowledge.db", "manifest.json"
        ], status["output"]

        # build_db_jsons.py ran during the job: aliases + document metadata.
        output_dir = Path(status["output"]["manifest_path"]).parent
        aliases = json.loads((output_dir / "aliases.json").read_text(encoding="utf-8"))
        assert {"titles", "bodyTerms", "concepts", "synonyms"} <= set(aliases), aliases
        assert aliases["schema_version"] == 2, aliases
        documents = json.loads((output_dir / "documents.json").read_text(encoding="utf-8"))
        assert [entry["filename"] for entry in documents] == ["handbook.pdf"], documents
        assert client.get(status["output"]["aliases_url"]).status_code == 200

        manifest_path = Path(status["output"]["manifest_path"])
        assert manifest_path.is_file()
        on_disk = json.loads(manifest_path.read_text(encoding="utf-8"))
        assert on_disk["primary_subject"] == "HR"
        assert on_disk["embedding_dimensions"] == 384

        job_dir = manifest_path.parent.parent
        sources = sorted(p.name for p in (job_dir / "source").iterdir())
        assert sources == ["faq.csv", "handbook.pdf"], sources

        # The built database must land in the job's output/ directory and be
        # surfaced in the response (never in app/src/main/assets/).
        database_path = Path(status["output"]["database_path"])
        assert database_path.is_file(), status["output"]
        assert database_path.parent == job_dir / "output", database_path
        assert status["output"]["database_url"].endswith("/output/knowledge.db")
        assert client.get(status["output"]["database_url"]).status_code == 200

        # The stub builder received this job's source/ and output/ directories.
        records = [
            json.loads(line)
            for line in _STUB_RECORD.read_text(encoding="utf-8").splitlines()
        ]
        assert any(r["output_dir"] == str(job_dir / "output") for r in records), records

        download = client.get(status["output"]["download_url"])
        assert download.status_code == 200
        assert download.json()["package_id"] == "handbook_v1"

        # 2. Partial submission -> safe defaults still produce a valid manifest.
        created2 = client.post(
            "/api/jobs", files=[("files", ("notes.txt", io.BytesIO(b"hello"), "text/plain"))]
        )
        assert created2.status_code == 202, created2.text
        status2 = _wait_for_terminal(client, created2.json()["job_id"])
        assert status2["status"] == "completed", status2
        manifest2 = status2["manifest"]
        assert manifest2["package_id"] == "notes"
        assert manifest2["display_name"] == "Notes"
        assert manifest2["primary_subject"] == "General"
        assert manifest2["version"] == "0.0.0"
        assert manifest2["embedding_dimensions"] == 384
        assert manifest2["sample_questions"] == []

        # 3. Unsupported extension is rejected before any state is created.
        bad = client.post(
            "/api/jobs",
            files=[("files", ("malware.exe", io.BytesIO(b"x"), "application/octet-stream"))],
        )
        assert bad.status_code == 415, bad.text

        # 4. Projects group jobs by package_id.
        projects = {p["package_id"]: p for p in client.get("/api/projects").json()}
        assert "handbook_v1" in projects and projects["handbook_v1"]["job_count"] == 1
        detail = client.get("/api/projects/handbook_v1")
        assert detail.status_code == 200 and len(detail.json()["jobs"]) == 1

        # 5. Unknown job -> 404.
        assert client.get("/api/jobs/does-not-exist").status_code == 404

        print("SMOKE TEST PASSED")
        print(f"  job_id:   {job_id}")
        print(f"  manifest: {manifest_path}")
        print(f"  database: {database_path}")
        print(f"  work_dir: {_TMP}")
    return 0


def test_job_pipeline_end_to_end() -> None:
    """pytest entry point (script form: ``python tests/test_smoke.py``)."""
    assert main() == 0


if __name__ == "__main__":
    raise SystemExit(main())
