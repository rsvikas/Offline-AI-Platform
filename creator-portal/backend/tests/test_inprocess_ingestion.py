"""Runtime-2 tests: ingestion runs in-process and reuses the loaded singletons.

Hermetic: the real ``tools/knowledge_db/build_knowledge_db.py`` is imported and
exercised in-process, but the sentence-transformers model is replaced by a tiny
deterministic stand-in, so no heavy model is ever loaded.

Run with:  python tests/test_inprocess_ingestion.py
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
from pathlib import Path

import numpy as np
import pytest

BACKEND = Path(__file__).resolve().parents[1]
REPO = BACKEND.parents[1]
BUILDER_PATH = REPO / "tools" / "knowledge_db" / "build_knowledge_db.py"
STUB_BUILDER = Path(__file__).resolve().parent / "_stub_builder.py"

if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from app.services import llm_enrichment  # noqa: E402
from app.workers import build_worker  # noqa: E402

BODY = "This handbook explains the whole process in plain words. " * 40


class _FakeEmbedder:
    """Deterministic stand-in for the sentence-transformers model."""

    def __init__(self) -> None:
        self.calls = 0

    def encode(self, texts, show_progress_bar=False):  # noqa: ARG002 - mirrors the API
        self.calls += 1
        return np.zeros((len(list(texts)), 384), dtype="float32")


class _Settings:
    """Stand-in for ``app.config.settings`` with only what the worker reads."""

    def __init__(self, ingestion_command: str = "", builder_script: Path = BUILDER_PATH):
        self.ingestion_command = ingestion_command
        self.builder_script = builder_script
        self.python_executable = sys.executable
        self.ingestion_timeout_seconds = 60
        self.ocr_tesseract_cmd = None
        self.ocr_poppler_path = None


def _job_tree(tmp_path: Path):
    """A minimal ``source/`` + ``output/`` pair with one text document."""
    source = tmp_path / "source"
    output = tmp_path / "output"
    source.mkdir(parents=True, exist_ok=True)
    output.mkdir(parents=True, exist_ok=True)
    (source / "handbook.txt").write_text(BODY, encoding="utf-8")
    return source, output


@pytest.fixture
def embedder(monkeypatch):
    """Use the real builder in-process with a fake embedding model."""
    fake = _FakeEmbedder()
    monkeypatch.setattr(build_worker, "settings", _Settings())
    monkeypatch.setattr(build_worker, "get_embedding_model", lambda name: fake)
    build_worker.reset_embedding_model()
    yield fake
    build_worker.reset_embedding_model()


def _builder_module():
    """The real builder, imported the same way the worker imports it."""
    module = build_worker._load_builder_module(BUILDER_PATH)
    assert module is not None, BUILDER_PATH
    return module


# ---------------------------------------------------------------------------
# 1. One model per process, never per job
# ---------------------------------------------------------------------------
def test_embedding_model_is_loaded_once_per_name(monkeypatch):
    build_worker.reset_embedding_model()
    loads = []
    sentinel = object()

    def _load(name):
        loads.append(name)
        return sentinel

    monkeypatch.setattr(build_worker, "_load_embedding_model", _load)
    try:
        assert build_worker.get_embedding_model("model-a") is sentinel
        assert build_worker.get_embedding_model("model-a") is sentinel
        assert build_worker.get_embedding_model("model-b") is sentinel
        assert loads == ["model-a", "model-b"]     # cached, not reloaded per call
    finally:
        build_worker.reset_embedding_model()


def test_embedding_model_is_reused_across_jobs(tmp_path, monkeypatch):
    monkeypatch.setattr(build_worker, "settings", _Settings())
    fake = _FakeEmbedder()
    loads = []

    def _load(name):
        loads.append(name)
        return fake

    monkeypatch.setattr(build_worker, "_load_embedding_model", _load)
    build_worker.reset_embedding_model()
    try:
        for index in range(2):
            source, output = _job_tree(tmp_path / f"job-{index}")
            result = build_worker.run_ingestion_step(
                f"job-{index}", source, output, on_log=lambda _m: None
            )
            assert result["status"] == "succeeded", result
        assert len(loads) == 1     # loaded once for the whole process...
        assert fake.calls == 2     # ...and both jobs embedded through that instance
    finally:
        build_worker.reset_embedding_model()


# ---------------------------------------------------------------------------
# 2. In-process ingestion keeps the same inputs and outputs
# ---------------------------------------------------------------------------
def test_ingestion_runs_in_process_and_writes_the_same_artefacts(tmp_path, embedder, monkeypatch):
    monkeypatch.setattr(build_worker, "settings", _Settings())
    source, output = _job_tree(tmp_path)
    logs = []

    result = build_worker.run_ingestion_step("job-1", source, output, on_log=logs.append)

    assert result["status"] == "succeeded", result
    database = Path(result["database_path"])
    assert database.is_file()
    assert database.parent == output                     # output/knowledge.db preserved
    assert (output / "audit_extraction.json").is_file()  # extraction audit preserved
    assert any("in-process" in line.lower() for line in logs)
    assert any("no child process" in line.lower() for line in logs)
    # The builder's own per-file / per-document progress reaches the job log, so
    # the extractor detail (per page / per engine) is not swallowed by the worker.
    assert any("Processing:" in line for line in logs), logs
    assert any("chunk(s) from" in line for line in logs), logs

    connection = sqlite3.connect(database)
    try:
        assert connection.execute("SELECT COUNT(*) FROM documents").fetchone()[0] == 1
        assert connection.execute("SELECT COUNT(*) FROM chunks").fetchone()[0] > 0
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 2
    finally:
        connection.close()


def test_in_process_ingestion_reuses_the_loaded_backend(tmp_path, embedder, monkeypatch):
    monkeypatch.setattr(build_worker, "settings", _Settings())
    sentinel_backend = object()
    monkeypatch.setattr(
        llm_enrichment, "load_local_backend", lambda config=None: (sentinel_backend, "")
    )

    module = _builder_module()
    captured = {}
    original = module.build_database

    def _spy(source, build_db, **kwargs):
        captured.update(kwargs)
        return original(source, build_db, **kwargs)

    monkeypatch.setattr(module, "build_database", _spy)

    source, output = _job_tree(tmp_path)
    result = build_worker.run_ingestion_step("job-2", source, output, on_log=lambda _m: None)

    assert result["status"] == "succeeded", result
    assert captured["backend"] is sentinel_backend    # the portal singleton, not a copy
    assert captured["model"] is embedder              # the portal's embedding model
    assert callable(captured["on_log"])


def test_build_database_raises_build_error_for_an_empty_source_dir(tmp_path):
    module = _builder_module()
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(module.BuildError):
        module.build_database(empty, tmp_path / "out" / "knowledge.db", model=_FakeEmbedder())


def test_cli_main_reports_no_supported_files(tmp_path):
    module = _builder_module()
    empty = tmp_path / "empty"
    empty.mkdir()
    code = module.main(["--source-dir", str(empty), "--output-dir", str(tmp_path / "out")])
    assert code == 1


# ---------------------------------------------------------------------------
# 3. The subprocess paths still work (external command / CLI-only builder)
# ---------------------------------------------------------------------------
def test_a_cli_only_builder_falls_back_to_a_subprocess(tmp_path, monkeypatch):
    record = tmp_path / "stub_args.jsonl"
    monkeypatch.setenv("STUB_RECORD_FILE", str(record))
    monkeypatch.setattr(build_worker, "settings", _Settings(builder_script=STUB_BUILDER))
    source, output = _job_tree(tmp_path)

    result = build_worker.run_ingestion_step("job-3", source, output, on_log=lambda _m: None)

    assert result["status"] == "succeeded", result
    assert (output / "knowledge.db").is_file()
    recorded = json.loads(record.read_text(encoding="utf-8").splitlines()[0])
    assert recorded["source_files"] == ["handbook.txt"]
    assert recorded["output_dir"] == str(output)


def test_explicit_command_still_runs_as_a_subprocess(tmp_path, monkeypatch):
    record = tmp_path / "stub_args.jsonl"
    monkeypatch.setenv("STUB_RECORD_FILE", str(record))
    command = (
        f'"{sys.executable}" "{STUB_BUILDER}" '
        f'--source-dir "{{source_dir}}" --output-dir "{{output_dir}}"'
    )
    monkeypatch.setattr(build_worker, "settings", _Settings(ingestion_command=command))
    source, output = _job_tree(tmp_path)

    result = build_worker.run_ingestion_step("job-4", source, output, on_log=lambda _m: None)

    assert result["status"] == "succeeded", result
    assert (output / "knowledge.db").is_file()
    assert record.is_file()      # the external command ran, not the in-process builder


def test_missing_builder_is_skipped(tmp_path, monkeypatch):
    monkeypatch.setattr(
        build_worker, "settings", _Settings(builder_script=tmp_path / "no-builder.py")
    )
    source, output = _job_tree(tmp_path)
    logs = []

    result = build_worker.run_ingestion_step("job-5", source, output, on_log=logs.append)

    assert result["status"] == "skipped"
    assert result["database_path"] is None
    assert "BUILDER_SCRIPT" in result["message"]
    assert any("no ingestion command" in line.lower() for line in logs)


# ---------------------------------------------------------------------------
# 4. Environment / singleton hygiene
# ---------------------------------------------------------------------------
def test_ocr_environment_is_applied_to_this_process(monkeypatch):
    """In-process ingestion puts the resolved OCR tools into os.environ."""
    monkeypatch.setattr(build_worker, "_ocr_environment_signature", None)
    monkeypatch.setattr(
        build_worker,
        "_ocr_overrides",
        lambda: {"TESSERACT_CMD": "C:/fake/tesseract.exe", "POPPLER_PATH": "C:/fake/poppler"},
    )
    previous = {key: os.environ.get(key) for key in ("TESSERACT_CMD", "POPPLER_PATH")}
    try:
        build_worker._ensure_ocr_environment()
        assert os.environ["TESSERACT_CMD"] == "C:/fake/tesseract.exe"
        assert os.environ["POPPLER_PATH"] == "C:/fake/poppler"

        # Idempotent: the same resolved overrides are not applied twice.
        os.environ["TESSERACT_CMD"] = "sentinel"
        build_worker._ensure_ocr_environment()
        assert os.environ["TESSERACT_CMD"] == "sentinel"
    finally:
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def test_enrichment_disabled_for_tests_loads_no_model(monkeypatch):
    """``enabled=False`` (tests/conftest.py) keeps the GGUF model out of RAM."""
    monkeypatch.setenv("ENABLE_LLM_ENRICHMENT", "false")
    config = build_worker._enrichment_config()
    assert config.enabled is False
    assert llm_enrichment.load_local_backend(config) == (None, "")


def main() -> int:
    """Script form (``python tests/test_inprocess_ingestion.py``)."""
    return int(pytest.main([str(Path(__file__).resolve()), "-q"]))


if __name__ == "__main__":
    raise SystemExit(main())
