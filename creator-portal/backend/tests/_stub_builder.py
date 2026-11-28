"""Minimal stand-in for the knowledge-DB builder used by the tests.

Accepts the same ``--source-dir`` / ``--output-dir`` / ``--output-db`` flags as
``tools/knowledge_db/build_knowledge_db.py``, writes a tiny ``knowledge.db`` into
the output directory, and (when ``STUB_RECORD_FILE`` is set) appends the received
arguments as one JSON object per line so tests can assert what the hook passed.

This lets the ingestion hook be tested end-to-end without the heavy optional
document/embedding dependencies.
"""
import argparse
import json
import os
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser(description="Stub knowledge-DB builder.")
    parser.add_argument("--source-dir", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--output-db", type=Path, default=None)
    args = parser.parse_args()

    db_path = args.output_db or (args.output_dir / "knowledge.db")
    db_path.parent.mkdir(parents=True, exist_ok=True)
    db_path.write_bytes(b"SQLite format 3\x00")

    record_path = os.environ.get("STUB_RECORD_FILE")
    if record_path:
        record = {
            "source_dir": str(args.source_dir),
            "output_dir": str(args.output_dir),
            "output_db": str(args.output_db) if args.output_db else None,
            "source_files": sorted(p.name for p in args.source_dir.iterdir() if p.is_file()),
        }
        with open(record_path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(record) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
