"""Unit tests for the builder CLI flags in ``tools/knowledge_db``.

Loads the real builder module with its heavy document/embedding dependencies
stubbed out, then asserts that ``--source-dir`` / ``--output-dir`` / ``--output-db``
are wired correctly and that the default (no-flag) behaviour is preserved.

Run with:  python tests/test_builder_cli.py
"""
import importlib.util
import sys
import tempfile
import types
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
BUILDER_PATH = BACKEND.parents[1] / "tools" / "knowledge_db" / "build_knowledge_db.py"

_STUB_MODULES = (
    "docx",
    "fitz",
    "bs4",
    "ebooklib",
    "ebooklib.epub",
    "pdf2image",
    "PIL",
    "PIL.Image",
    "pytesseract",
    "sentence_transformers",
)


def _install_stubs() -> None:
    """Register lightweight stand-ins for the builder's optional imports."""
    for name in _STUB_MODULES:
        sys.modules.setdefault(name, types.ModuleType(name))
    sys.modules["docx"].Document = object
    sys.modules["bs4"].BeautifulSoup = object
    sys.modules["ebooklib"].epub = sys.modules["ebooklib.epub"]
    sys.modules["ebooklib.epub"].read_epub = lambda *a, **k: None
    sys.modules["pdf2image"].convert_from_path = lambda *a, **k: []
    sys.modules["PIL"].Image = sys.modules["PIL.Image"]
    sys.modules["PIL.Image"].open = lambda *a, **k: None
    sys.modules["pytesseract"].image_to_string = lambda *a, **k: ""
    sys.modules["sentence_transformers"].SentenceTransformer = object


def _load_builder():
    """Import the builder module by path, with the heavy deps stubbed.

    Bytecode caching is disabled for this load so we never litter
    ``tools/knowledge_db/__pycache__`` with a new ``.pyc``.
    """
    _install_stubs()
    spec = importlib.util.spec_from_file_location("build_knowledge_db_under_test", BUILDER_PATH)
    module = importlib.util.module_from_spec(spec)
    previous = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = previous
    return module


def main() -> int:
    builder = _load_builder()

    # Sanity check: the asset the builder must protect lives under app assets.
    assert "assets" in str(builder.FINAL_DB), builder.FINAL_DB

    # 1. Defaults preserve the legacy behaviour: pdf_source -> assets publish.
    source, build_db, publish_db = builder.resolve_paths(builder.parse_args([]))
    assert source == builder.SOURCE_DIR, source
    assert build_db == builder.DB_PATH, build_db
    assert publish_db == builder.FINAL_DB, publish_db

    with tempfile.TemporaryDirectory(prefix="builder-cli-") as tmp:
        tmp_path = Path(tmp)

        # 2. --output-dir writes knowledge.db there and never publishes to assets.
        output_dir = tmp_path / "output"
        args = builder.parse_args(
            ["--source-dir", str(tmp_path / "src"), "--output-dir", str(output_dir)]
        )
        source, build_db, publish_db = builder.resolve_paths(args)
        assert source == (tmp_path / "src").resolve(), source
        assert build_db == (output_dir / "knowledge.db").resolve(), build_db
        assert publish_db is None, publish_db

        # 3. --db-name customises the file name inside --output-dir.
        args = builder.parse_args(["--output-dir", str(output_dir), "--db-name", "pack.db"])
        _, build_db, publish_db = builder.resolve_paths(args)
        assert build_db == (output_dir / "pack.db").resolve(), build_db
        assert publish_db is None, publish_db

        # 4. --output-db takes precedence and also never publishes to assets.
        explicit = tmp_path / "custom" / "exact.db"
        args = builder.parse_args(
            ["--output-dir", str(output_dir), "--output-db", str(explicit)]
        )
        _, build_db, publish_db = builder.resolve_paths(args)
        assert build_db == explicit.resolve(), build_db
        assert publish_db is None, publish_db

    print("BUILDER CLI TESTS PASSED")
    return 0


def test_builder_cli_flags() -> None:
    """pytest entry point (script form: ``python tests/test_builder_cli.py``)."""
    assert main() == 0


if __name__ == "__main__":
    raise SystemExit(main())
