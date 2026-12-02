"""Pytest configuration for the creator-portal backend test suite.

Configures an isolated temporary ``WORK_DIR`` and a hermetic stub ingestion
command *before* any test module is imported (and therefore before
``app.config.settings`` is first created). This keeps the suite deterministic
regardless of which test file pytest imports first, and guarantees the tests
never write to ``./data`` in the repository or to ``app/src/main/assets/``.
"""
import os
import shutil
import sys
import tempfile
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
BACKEND = TESTS_DIR.parent
STUB_BUILDER = TESTS_DIR / "_stub_builder.py"

# A single temporary WORK_DIR shared by the whole session. Only remove it at the
# end when we created it ourselves (never delete a caller-provided WORK_DIR).
_OWN_TEMP = os.environ.get("WORK_DIR") is None
_WORK_DIR = os.environ.get("WORK_DIR") or tempfile.mkdtemp(prefix="creator-portal-tests-")
os.environ["WORK_DIR"] = _WORK_DIR

# Legacy tests must stay deterministic: the local LLM enrichment is on (and
# mandatory) for real portal builds, but the hermetic suite never loads the model.
# This opt-out exists for TESTS ONLY - a portal build always runs with the model
# enabled, and the backend refuses to start a build when it cannot be loaded.
os.environ.setdefault("ENABLE_LLM_ENRICHMENT", "false")

os.environ.setdefault("STUB_RECORD_FILE", str(Path(_WORK_DIR) / "stub_args.jsonl"))
os.environ.setdefault(
    "INGESTION_COMMAND",
    f'"{sys.executable}" "{STUB_BUILDER}" '
    f'--source-dir "{{source_dir}}" --output-dir "{{output_dir}}"',
)

if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))


def pytest_sessionfinish(session, exitstatus) -> None:
    """Remove the temporary WORK_DIR so the repository stays tidy."""
    if _OWN_TEMP:
        shutil.rmtree(_WORK_DIR, ignore_errors=True)
