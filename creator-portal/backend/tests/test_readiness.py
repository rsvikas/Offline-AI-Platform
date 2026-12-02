"""Tests for the Runtime-1 readiness gate (``app/services/readiness.py``).

Hermetic: the gate is exercised with a fake settings object and monkeypatched
environment, so nothing here depends on what this particular machine happens to
have installed. The ``/health`` wiring is checked through FastAPI's TestClient.

Run with:  python tests/test_readiness.py
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
REPO = BACKEND.parents[1]
FRONTEND = REPO / "creator-portal" / "frontend"

if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from app.services import readiness  # noqa: E402

#: Every check the gate must run, in report order.
CHECK_KEYS = (
    "python", "python_packages", "sqlite", "java", "android_sdk",
    "android_build_tools", "adb", "tesseract", "poppler",
    "embedding_model", "gguf_model", "disk_space", "ram",
)


class _FakeSettings:
    """Stand-in for ``app.config.Settings`` with only what the gate reads."""

    def __init__(self, *, enabled: bool = False, work_dir: Path | None = None,
                 model_path: Path | None = None) -> None:
        self.enabled = enabled
        self.work_dir = Path(work_dir or BACKEND)
        self.model_path = model_path


# ---------------------------------------------------------------------------
# 1. The report
# ---------------------------------------------------------------------------
def test_report_runs_every_check_and_never_raises():
    report = readiness.run_readiness_checks(_FakeSettings())
    assert [check.key for check in report.checks] == list(CHECK_KEYS)
    for check in report.checks:
        assert set(vars(check)) == {"key", "label", "ok", "detail", "error"}
        assert isinstance(check.ok, bool)
        assert check.label.strip()


def test_report_ready_and_status_track_the_checks():
    report = readiness.run_readiness_checks(_FakeSettings())
    payload = report.to_dict()

    assert set(payload) == {"ready", "status", "checks", "errors"}
    assert payload["ready"] == report.ready
    assert payload["ready"] == all(check.ok for check in report.checks)
    assert payload["status"] == ("Ready to upload" if report.ready else "Not ready")
    assert len(payload["checks"]) == len(CHECK_KEYS)


def test_one_plain_english_line_per_failed_check():
    report = readiness.run_readiness_checks(_FakeSettings())
    failed = [check for check in report.checks if not check.ok]
    assert report.errors == [check.error for check in failed]
    for line in report.errors:
        assert isinstance(line, str) and line.strip()
        assert line == line.strip()
        assert "\n" not in line


def test_a_crashing_check_is_reported_instead_of_raised(monkeypatch):
    def _boom():
        raise RuntimeError("kaboom")

    monkeypatch.setattr(readiness, "_check_java", _boom)
    report = readiness.run_readiness_checks(_FakeSettings())
    assert report.ready is False
    assert any("crashed" in check.error.lower() for check in report.checks)


def test_java_failure_message_is_the_documented_one(monkeypatch):
    monkeypatch.setattr(readiness, "_java_executable", lambda: None)
    result = readiness._check_java()
    assert result.ok is False
    assert result.error == "Java not found, please install Java 17+"


@pytest.mark.parametrize("version,major", [
    ("17.0.21", 17), ("21", 21), ("11.0.2", 11), ("1.8.0_292", 8), ("junk", None),
])
def test_java_major_parsing(version, major):
    assert readiness._java_major(version) == major


@pytest.mark.parametrize("major,ok", [("17.0.1", True), ("21.0.4.1", True), ("11.0.2", False)])
def test_java_check_gates_on_major_version(monkeypatch, major, ok):
    monkeypatch.setattr(readiness, "_java_executable", lambda: "java")
    monkeypatch.setattr(readiness, "_run", lambda *a, **k: f'openjdk version "{major}"')
    result = readiness._check_java()
    assert result.ok is ok
    if not ok:
        assert "Java 17+" in result.error


# ---------------------------------------------------------------------------
# 2. Models
# ---------------------------------------------------------------------------
def test_gguf_check_is_skipped_when_enrichment_is_disabled(tmp_path):
    result = readiness._check_gguf_model(
        _FakeSettings(enabled=False, model_path=tmp_path / "missing.gguf")
    )
    assert result.ok is True
    assert "disabled" in result.detail


def test_gguf_check_reports_a_missing_model(tmp_path):
    result = readiness._check_gguf_model(
        _FakeSettings(enabled=True, model_path=tmp_path / "missing.gguf")
    )
    assert result.ok is False
    assert "not found" in result.error
    assert "LLM_MODEL_PATH" in result.error


def test_gguf_check_reports_a_truncated_model(tmp_path, monkeypatch):
    monkeypatch.setenv("LLM_MODEL_MIN_BYTES", str(1024))
    model = tmp_path / "enrichment.gguf"
    model.write_bytes(b"x" * 100)
    result = readiness._check_gguf_model(_FakeSettings(enabled=True, model_path=model))
    assert result.ok is False
    assert "incomplete" in result.error


def test_gguf_check_accepts_a_full_size_model(tmp_path, monkeypatch):
    monkeypatch.setenv("LLM_MODEL_MIN_BYTES", "10")
    monkeypatch.setenv("LLM_MODEL_MAX_BYTES", "100000")
    model = tmp_path / "enrichment.gguf"
    model.write_bytes(b"x" * 5000)
    result = readiness._check_gguf_model(_FakeSettings(enabled=True, model_path=model))
    assert result.ok is True
    assert "GB at" in result.detail


def test_gguf_default_path_is_the_backend_models_folder():
    path = readiness._gguf_model_path(_FakeSettings(model_path=None))
    assert path.name == "enrichment.gguf"
    assert path.parent.name == "models"


def test_embedding_model_check_reads_an_explicit_override(tmp_path, monkeypatch):
    model_dir = tmp_path / "all-MiniLM-L6-v2"
    model_dir.mkdir()
    (model_dir / "config.json").write_text("{}", encoding="utf-8")
    monkeypatch.setenv("EMBEDDING_MODEL_PATH", str(model_dir))
    result = readiness._check_embedding_model()
    assert result.ok is True
    assert str(model_dir) in result.detail


def test_embedding_model_check_reports_a_missing_model(tmp_path, monkeypatch):
    monkeypatch.setenv("EMBEDDING_MODEL_PATH", str(tmp_path / "nope"))
    monkeypatch.setenv("SENTENCE_TRANSFORMERS_HOME", str(tmp_path / "empty"))
    monkeypatch.setenv("HF_HOME", str(tmp_path / "empty2"))
    monkeypatch.setenv("TRANSFORMERS_CACHE", str(tmp_path / "empty3"))
    monkeypatch.setattr(readiness.Path, "home", classmethod(lambda cls: tmp_path / "home"))
    result = readiness._check_embedding_model()
    assert result.ok is False
    assert "all-MiniLM-L6-v2" in result.error


# ---------------------------------------------------------------------------
# 3. Interpreter, database, disk and RAM
# ---------------------------------------------------------------------------
def test_python_sqlite_disk_and_ram_checks_run_here(tmp_path):
    assert readiness._check_python().ok is True
    assert readiness._check_sqlite().ok is True
    assert "sqlite" in readiness._check_sqlite().detail

    disk = readiness._check_disk_space(_FakeSettings(work_dir=tmp_path))
    assert "GB" in disk.detail

    ram = readiness._check_ram()
    assert ram.ok is True or "RAM" in ram.error

    available = readiness.available_ram_bytes()
    assert available is None or available > 0


def test_sqlite_check_reports_a_failure(monkeypatch):
    def _boom(*args, **kwargs):
        raise sqlite3_error("disk I/O error")

    monkeypatch.setattr(readiness.sqlite3, "connect", _boom)
    result = readiness._check_sqlite()
    assert result.ok is False
    assert "SQLite could not create a test database" in result.error


def sqlite3_error(message: str) -> Exception:
    """An error instance of the real sqlite3 exception type."""
    return readiness.sqlite3.OperationalError(message)


# ---------------------------------------------------------------------------
# 4. OCR toolchain
# ---------------------------------------------------------------------------
def test_ocr_checks_resolve_and_report_a_version():
    if readiness._tesseract_executable() is None:
        pytest.skip("tesseract is not available on this machine")
    tesseract = readiness._check_tesseract()
    assert tesseract.ok is True
    assert "tesseract" in tesseract.detail.lower()

    if readiness._pdftoppm_executable() is None:
        pytest.skip("poppler is not available on this machine")
    poppler = readiness._check_poppler()
    assert poppler.ok is True
    assert "pdftoppm" in poppler.detail.lower()


def test_ocr_checks_fail_with_a_plain_english_line(monkeypatch, tmp_path):
    monkeypatch.setattr(readiness, "_tesseract_executable", lambda: None)
    assert "please install" in readiness._check_tesseract().error.lower()

    monkeypatch.setattr(readiness, "_pdftoppm_executable", lambda: None)
    assert "please install" in readiness._check_poppler().error.lower()


def test_ocr_env_override_points_at_the_binary(tmp_path, monkeypatch):
    fake = tmp_path / "tesseract.exe"
    fake.write_bytes(b"")
    monkeypatch.setenv("TESSERACT_CMD", str(fake))
    assert readiness._tesseract_executable() == str(fake)


# ---------------------------------------------------------------------------
# 5. /health wiring
# ---------------------------------------------------------------------------
def test_health_reports_the_gate_without_changing_liveness():
    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app) as client:
        response = client.get("/health")
        assert response.status_code == 200
        payload = response.json()

    # Liveness is unchanged: the probe still answers "ok".
    assert payload["status"] == "ok"
    assert isinstance(payload["ready"], bool)
    assert set(payload["readiness"]) == {"ready", "status", "checks", "errors"}
    assert payload["readiness"]["ready"] == payload["ready"]
    assert payload["readiness"]["status"] == (
        "Ready to upload" if payload["ready"] else "Not ready"
    )
    assert [check["key"] for check in payload["readiness"]["checks"]] == list(CHECK_KEYS)
    assert set(payload["llm"]) == {"ready", "error"}


def test_lifespan_publishes_readiness_and_llm_state():
    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app) as client:
        assert client.get("/health").status_code == 200
        assert isinstance(app.state.readiness.ready, bool)
        assert set(app.state.llm) == {"ready", "error"}


def test_lifespan_does_not_load_the_model_when_the_gate_fails(monkeypatch):
    """A failed gate must not load the 2.5 GB model (and must not crash)."""
    from fastapi.testclient import TestClient

    from app.main import app
    from app.services import llm_enrichment

    failed = readiness.ReadinessReport(
        checks=[readiness.CheckResult("java", "Java", False, "not found", "no java")]
    )
    monkeypatch.setattr(readiness, "run_readiness_checks", lambda settings=None: failed)

    calls = []

    def _spy(config=None):
        calls.append(config)
        return None, ""

    monkeypatch.setattr(llm_enrichment, "load_local_backend", _spy)

    with TestClient(app) as client:
        payload = client.get("/health").json()

    assert payload["ready"] is False
    assert payload["readiness"]["errors"] == ["no java"]
    assert calls == []                 # the model is only loaded when all checks pass
    assert app.state.llm == {"ready": False, "error": ""}


def test_lifespan_loads_the_model_once_when_the_gate_passes(monkeypatch):
    from fastapi.testclient import TestClient

    from app.main import app
    from app.services import llm_enrichment

    passed = readiness.ReadinessReport(
        checks=[readiness.CheckResult("python", "Python version", True, "3.12")]
    )
    monkeypatch.setattr(readiness, "run_readiness_checks", lambda settings=None: passed)

    calls = []

    class _Backend:
        model = "enrichment.gguf"
        threads = 2

    def _spy(config=None):
        calls.append(config)
        return _Backend(), ""

    monkeypatch.setattr(llm_enrichment, "load_local_backend", _spy)
    monkeypatch.setattr(llm_enrichment, "reset_local_backend", lambda: None)

    with TestClient(app) as client:
        payload = client.get("/health").json()

    assert payload["ready"] is True
    assert payload["readiness"]["status"] == "Ready to upload"
    assert payload["llm"] == {"ready": True, "error": ""}
    assert len(calls) == 1             # loaded exactly once, at startup


def test_shutdown_releases_the_model(monkeypatch):
    from fastapi.testclient import TestClient

    from app.main import app
    from app.services import llm_enrichment

    released = []
    monkeypatch.setattr(llm_enrichment, "load_local_backend", lambda config=None: (None, ""))
    monkeypatch.setattr(llm_enrichment, "reset_local_backend", lambda: released.append(True))

    with TestClient(app):
        pass
    assert released == [True]          # released once, on portal shutdown


# ---------------------------------------------------------------------------
# 6. Frontend wiring
# ---------------------------------------------------------------------------
def test_frontend_wires_the_readiness_gate():
    index = (FRONTEND / "index.html").read_text(encoding="utf-8")
    script = (FRONTEND / "app.js").read_text(encoding="utf-8")

    assert 'id="readinessNotice"' in index
    assert 'id="readinessList"' in index
    assert "renderReadiness" in script
    assert "payload.readiness" in script
    # Upload starts disabled and only the gate enables it.
    submit_tag = index.split('id="submitBtn"')[1].split(">")[0]
    assert "disabled" in submit_tag


def test_frontend_allowed_extensions_match_the_backend():
    from app.config import DEFAULT_ALLOWED_EXTENSIONS

    script = (FRONTEND / "app.js").read_text(encoding="utf-8")
    for extension in DEFAULT_ALLOWED_EXTENSIONS.split(","):
        extension = extension.strip()
        if extension:
            assert f'"{extension}"' in script, extension


def test_frontend_shows_readiness_without_a_recheck_button():
    """The readiness gate is shown inline; the Recheck button is gone."""
    index = (FRONTEND / "index.html").read_text(encoding="utf-8")
    script = (FRONTEND / "app.js").read_text(encoding="utf-8")

    assert 'id="readinessStatus"' in index
    assert 'id="readinessNotice"' in index
    assert 'id="readinessList"' in index
    # The Recheck button (and its endpoint) are removed.
    assert 'id="recheckBtn"' not in index
    assert "recheckReadiness" not in script
    assert '"/health/recheck"' not in script
    # The Build button still follows readiness.ready.
    assert "applyUploadGate" in script
    # A small "Backend: Ready" dot lives in the footer instead.
    assert 'id="backendDot"' in index
    assert "setBackendDot" in script


# ---------------------------------------------------------------------------
# 7. enabled=False stays tests-only
# ---------------------------------------------------------------------------
def test_enrichment_is_on_by_default_and_off_only_for_tests(monkeypatch):
    from app import config

    monkeypatch.delenv("ENABLE_LLM_ENRICHMENT", raising=False)
    assert config.Settings().enabled is True          # production default

    monkeypatch.setenv("ENABLE_LLM_ENRICHMENT", "false")
    assert config.Settings().enabled is False         # the tests-only opt-out


# ---------------------------------------------------------------------------
# 8. POST /health/recheck (on-demand re-run, no restart)
# ---------------------------------------------------------------------------
def _report(*, ok: bool, key: str = "java", error: str = "no java") -> readiness.ReadinessReport:
    """A single-check report that is either fully ready or not."""
    return readiness.ReadinessReport(
        checks=[readiness.CheckResult(key, key, ok, "detail", "" if ok else error)]
    )


def test_recheck_is_registered_as_a_post_route():
    from app.main import app

    paths = app.openapi()["paths"]
    assert set(paths["/health"]) == {"get"}            # the probe stays a GET
    assert set(paths["/health/recheck"]) == {"post"}   # the action is a POST


def test_recheck_reruns_the_gate_without_a_restart(monkeypatch):
    from fastapi.testclient import TestClient

    from app.main import app
    from app.services import llm_enrichment

    monkeypatch.setattr(readiness, "run_readiness_checks", lambda settings=None: _report(ok=False))
    monkeypatch.setattr(llm_enrichment, "load_local_backend", lambda config=None: (None, ""))
    monkeypatch.setattr(llm_enrichment, "reset_local_backend", lambda: None)

    with TestClient(app) as client:
        before = client.get("/health").json()

        monkeypatch.setattr(
            readiness, "run_readiness_checks", lambda settings=None: _report(ok=True)
        )
        rechecked = client.post("/health/recheck")
        after = client.get("/health").json()

    assert before["ready"] is False
    assert before["readiness"]["errors"] == ["no java"]

    assert rechecked.status_code == 200
    payload = rechecked.json()
    assert set(payload) == set(before)                 # exactly the /health shape
    assert payload["status"] == "ok"                   # liveness is untouched
    assert payload["ready"] is True
    assert payload["readiness"]["ready"] is True
    assert payload["readiness"]["status"] == "Ready to upload"
    assert payload["readiness"]["errors"] == []

    # The fresh report is published, so a later /health agrees without a restart.
    assert after["ready"] is True
    assert after["readiness"]["errors"] == []


def test_recheck_loads_the_model_once_and_keeps_it_in_ram(monkeypatch):
    from fastapi.testclient import TestClient

    from app import main
    from app.main import app
    from app.services import llm_enrichment

    monkeypatch.setattr(readiness, "run_readiness_checks", lambda settings=None: _report(ok=False))
    monkeypatch.setattr(
        main, "_enrichment_config",
        lambda: llm_enrichment.EnrichmentConfig(enabled=True),
    )

    loads = []
    releases = []

    class _Backend:
        model = "enrichment.gguf"
        threads = 2

    def _load(config=None):
        loads.append(config)
        return _Backend(), ""

    monkeypatch.setattr(llm_enrichment, "load_local_backend", _load)
    monkeypatch.setattr(llm_enrichment, "reset_local_backend", lambda: releases.append(True))

    with TestClient(app) as client:
        assert client.get("/health").json()["llm"]["ready"] is False
        assert loads == []                             # a failed gate loads nothing

        monkeypatch.setattr(
            readiness, "run_readiness_checks", lambda settings=None: _report(ok=True)
        )
        first = client.post("/health/recheck").json()
        second = client.post("/health/recheck").json()

        assert releases == []                          # never unloaded while running

    assert first["llm"] == {"ready": True, "error": ""}
    assert second["llm"] == {"ready": True, "error": ""}
    assert len(loads) == 1                             # the singleton, loaded once
    assert releases == [True]                          # released only on shutdown


def test_recheck_skips_the_model_when_enrichment_is_disabled(monkeypatch):
    """``enabled=False`` is strictly tests-only: a passing gate loads nothing."""
    from fastapi.testclient import TestClient

    from app import main
    from app.main import app
    from app.services import llm_enrichment

    monkeypatch.setattr(readiness, "run_readiness_checks", lambda settings=None: _report(ok=False))
    monkeypatch.setattr(
        main, "_enrichment_config",
        lambda: llm_enrichment.EnrichmentConfig(enabled=False),
    )

    loads = []

    def _load(config=None):
        loads.append(config)
        return None, ""

    monkeypatch.setattr(llm_enrichment, "load_local_backend", _load)
    monkeypatch.setattr(llm_enrichment, "reset_local_backend", lambda: None)

    with TestClient(app) as client:
        monkeypatch.setattr(
            readiness, "run_readiness_checks", lambda settings=None: _report(ok=True)
        )
        payload = client.post("/health/recheck").json()

    assert payload["ready"] is True
    assert payload["llm"] == {"ready": False, "error": ""}
    assert loads == []


def test_recheck_reports_a_model_load_failure_and_stays_up(monkeypatch):
    from fastapi.testclient import TestClient

    from app import main
    from app.main import app
    from app.services import llm_enrichment

    monkeypatch.setattr(readiness, "run_readiness_checks", lambda settings=None: _report(ok=False))
    monkeypatch.setattr(
        main, "_enrichment_config",
        lambda: llm_enrichment.EnrichmentConfig(enabled=True),
    )
    monkeypatch.setattr(
        llm_enrichment, "load_local_backend",
        lambda config=None: (None, llm_enrichment.LLM_LOAD_FAILED_MESSAGE),
    )
    monkeypatch.setattr(llm_enrichment, "reset_local_backend", lambda: None)

    with TestClient(app) as client:
        monkeypatch.setattr(
            readiness, "run_readiness_checks", lambda settings=None: _report(ok=True)
        )
        payload = client.post("/health/recheck").json()

    # The gate itself passed, so Upload is unblocked; the model failure is reported
    # separately and never turns into a 500.
    assert payload["ready"] is True
    assert payload["llm"] == {
        "ready": False, "error": llm_enrichment.LLM_LOAD_FAILED_MESSAGE,
    }
    assert "Cannot load LLM in CPU RAM" in payload["llm"]["error"]


def main() -> int:
    """Script form (``python tests/test_readiness.py``): run this module's tests."""
    return int(pytest.main([str(Path(__file__).resolve()), "-q"]))


if __name__ == "__main__":
    raise SystemExit(main())
