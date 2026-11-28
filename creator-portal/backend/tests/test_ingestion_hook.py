"""Unit tests for the ingestion hook (``run_ingestion_step``).

Verifies the hook runs the builder against a temporary ``source`` folder and
writes the database into the matching temporary ``output`` folder, without ever
touching the Android app asset. Covers: the built-in default builder, an explicit
``INGESTION_COMMAND`` override, the skipped path (no builder available) and the
failed path (command cannot be started).

Run with:  python tests/test_ingestion_hook.py
"""
import json
import os
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

from app.workers import build_worker  # noqa: E402

STUB_BUILDER = BACKEND / "tests" / "_stub_builder.py"
# The Android asset the hook must never modify.
ASSETS_DB = BACKEND.parents[1] / "app" / "src" / "main" / "assets" / "databases" / "knowledge.db"

@dataclass
class _FakeSettings:
    """Stand-in for ``app.config.settings`` with a configurable builder."""

    ingestion_command: str
    builder_script: Path
    python_executable: str = sys.executable
    ingestion_timeout_seconds: int = 60


def _run(command: str, builder: Path, root: Path, record: Path):
    """Run the hook against fresh temporary ``source`` / ``output`` folders."""
    source = root / "source"
    output = root / "output"
    source.mkdir(parents=True, exist_ok=True)
    output.mkdir(parents=True, exist_ok=True)
    (source / "handbook.txt").write_text("hello world", encoding="utf-8")

    # Swap in the fake settings (and the stub record path) for this call only,
    # then restore them so nothing leaks into other tests in the same session.
    original_settings = build_worker.settings
    original_record = os.environ.get("STUB_RECORD_FILE")
    os.environ["STUB_RECORD_FILE"] = str(record)
    build_worker.settings = _FakeSettings(ingestion_command=command, builder_script=builder)
    logs = []
    try:
        result = build_worker.run_ingestion_step("job-1", source, output, on_log=logs.append)
    finally:
        build_worker.settings = original_settings
        if original_record is None:
            os.environ.pop("STUB_RECORD_FILE", None)
        else:
            os.environ["STUB_RECORD_FILE"] = original_record
    return result, logs, source, output


def main() -> int:
    assets_before = ASSETS_DB.stat().st_mtime_ns if ASSETS_DB.is_file() else None

    with tempfile.TemporaryDirectory(prefix="ingest-hook-") as tmp:
        root = Path(tmp)

        # 1. Built-in default: no INGESTION_COMMAND -> the configured builder is
        #    invoked with explicit --source-dir / --output-dir arguments.
        record = root / "default.jsonl"
        result, logs, source, output = _run("", STUB_BUILDER, root / "default", record)
        assert result["status"] == "succeeded", result
        database = output / "knowledge.db"
        assert database.is_file(), sorted(p.name for p in output.iterdir())
        assert result["database_path"] == str(database), result
        recorded = json.loads(record.read_text(encoding="utf-8").splitlines()[0])
        assert recorded["source_dir"] == str(source), recorded
        assert recorded["output_dir"] == str(output), recorded
        assert recorded["source_files"] == ["handbook.txt"], recorded
        assert recorded["output_db"] is None, recorded

        # 2. Explicit INGESTION_COMMAND override with placeholders.
        record = root / "override.jsonl"
        command = (
            f'"{sys.executable}" "{STUB_BUILDER}" '
            f'--source-dir "{{source_dir}}" --output-dir "{{output_dir}}"'
        )
        result, logs, source, output = _run(command, Path("unused"), root / "override", record)
        assert result["status"] == "succeeded", result
        assert (output / "knowledge.db").is_file()
        recorded = json.loads(record.read_text(encoding="utf-8").splitlines()[0])
        assert recorded["output_dir"] == str(output), recorded

        # 3. No builder available -> skipped with a clear message.
        result, logs, _, _ = _run(
            "", root / "missing-builder.py", root / "skipped", root / "skip.jsonl"
        )
        assert result["status"] == "skipped", result
        assert result["database_path"] is None
        assert "BUILDER_SCRIPT" in result["message"], result
        assert any("no ingestion command" in line.lower() for line in logs), logs

        # 4. Unstartable command -> failed with the reason recorded.
        result, logs, _, _ = _run(
            "definitely-not-a-real-binary-xyz", Path("x"), root / "failed", root / "fail.jsonl"
        )
        assert result["status"] == "failed", result
        assert "not found" in result["message"].lower(), result
        assert any(line.startswith("ERROR:") for line in logs), logs

    # The Android app asset must never be touched by any of the above.
    assets_after = ASSETS_DB.stat().st_mtime_ns if ASSETS_DB.is_file() else None
    assert assets_before == assets_after, (assets_before, assets_after)

    print("INGESTION HOOK TESTS PASSED")
    return 0


def test_run_ingestion_step() -> None:
    """pytest entry point (script form: ``python tests/test_ingestion_hook.py``)."""
    assert main() == 0


if __name__ == "__main__":
    raise SystemExit(main())
