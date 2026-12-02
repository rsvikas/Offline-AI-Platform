"""Additive schema compatibility, re-review and the drop blocklist.

``schema_version`` stays ``2`` and every new key is optional, so an old
``aliases.json`` still loads and an Android build that ignores unknown keys is
unaffected. The re-review endpoint re-*extracts* evidence (a status flip alone
would leave ``[]``) and the drop blocklist keeps a rebuild from re-creating a
pair the AI already dropped.
"""
import json
import re
import sqlite3
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
FRONTEND = BACKEND.parent / "frontend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from app.services import db_jsons, llm_enrichment  # noqa: E402

OLD_V1 = {
    "schema_version": 1,
    "titles": {"guide.pdf": ["Guide"]},
    "bodyTerms": {"guide.pdf": ["page"]},
    "concepts": [],
}

OLD_V2 = {
    "schema_version": 2,
    "titles": {"guide.pdf": ["Guide"]},
    "bodyTerms": {"guide.pdf": ["page"]},
    "concepts": [],
    "synonyms": [
        {
            "term": "photo",
            "expands_to": ["picture"],
            "status": "auto",
            "needs_review": True,
            "evidence": [],
        }
    ],
}


def test_an_old_aliases_file_still_loads() -> None:
    """Version 1 (no synonyms) and version 2 (no new keys) both validate."""
    assert db_jsons.validate_aliases(dict(OLD_V1))["schema_version"] == 1
    validated = db_jsons.validate_aliases(json.loads(json.dumps(OLD_V2)))
    assert validated["schema_version"] == 2
    # An old file has no drop block, no edited flag and no evidence_lost flag.
    assert "dropped" not in validated
    assert db_jsons.dropped_pairs(validated) == []


def test_new_fields_are_optional_and_additive() -> None:
    """``dropped`` / ``edited`` / ``evidence_lost`` validate and stay version 2."""
    payload = json.loads(json.dumps(OLD_V2))
    payload["synonyms"][0]["edited"] = False
    payload["synonyms"][0]["evidence_lost"] = True
    payload["dropped"] = [{"term": "photo", "expands_to": ["picture"], "reason": "no proof"}]
    validated = db_jsons.validate_aliases(payload)
    assert validated["schema_version"] == 2
    assert db_jsons.dropped_pairs(validated)[0]["term"] == "photo"


def test_a_review_save_keeps_schema_version_2() -> None:
    """A save never bumps or drops ``schema_version``."""
    payload = json.loads(json.dumps(OLD_V2))
    saved = db_jsons.apply_review_decisions({}, payload)["aliases"]
    assert saved["schema_version"] == 2


def _write_aliases(output: Path, payload: dict) -> Path:
    """Write ``aliases.json`` into a job-style output folder."""
    output.mkdir(parents=True, exist_ok=True)
    path = output / db_jsons.ALIASES_NAME
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return path


def _write_chunks(output: Path, content: str) -> Path:
    """Create a minimal ``knowledge.db`` with one chunk row."""
    output.mkdir(parents=True, exist_ok=True)
    database = output / "knowledge.db"
    connection = sqlite3.connect(str(database))
    try:
        connection.execute(
            "CREATE TABLE chunks (rowId INTEGER PRIMARY KEY, document_name TEXT, "
            "page_number INTEGER, content TEXT)"
        )
        connection.execute(
            "INSERT INTO chunks (rowId, document_name, page_number, content) "
            "VALUES (1, 'guide.pdf', 2, ?)",
            (content,),
        )
        connection.commit()
    finally:
        connection.close()
    return database


def _dropped_entry(term="photo", edited=False) -> dict:
    return {
        "term": term,
        "expands_to": ["picture"],
        "status": "approved",
        "needs_review": False,
        "edited": edited,
        "evidence": [],
        "llm": {"verdict": "drop", "reason": "no proof", "backend": "local", "model": "m.gguf"},
    }



def test_re_review_resets_a_dropped_approval_and_re_extracts_evidence(tmp_path) -> None:
    """An approved item the model dropped goes back to dropped WITH evidence."""
    output = tmp_path / "output"
    _write_chunks(output, "a photo is a picture of the same page")
    payload = json.loads(json.dumps(OLD_V2))
    payload["synonyms"] = [_dropped_entry(), _dropped_entry("signature", edited=True)]
    _write_aliases(output, payload)

    result = db_jsons.reset_review_decisions(output)
    assert result["reset"] == 1
    assert result["evidence_restored"] == 1
    assert result["evidence_lost"] == 0

    saved = json.loads((output / db_jsons.ALIASES_NAME).read_text(encoding="utf-8"))
    first, second = saved["synonyms"]
    assert first["status"] == "dropped"
    assert first["evidence"], "evidence must be re-extracted, not left empty"
    assert "photo" in first["evidence"][0]["snippet"]
    assert first["evidence_lost"] is False
    # A creator edit is never undone by a re-review.
    assert second["status"] == "approved"


def test_re_review_marks_evidence_lost_when_the_chunks_are_gone(tmp_path) -> None:
    """No database: the item says a re-extract is needed instead of hiding it."""
    output = tmp_path / "output"
    payload = json.loads(json.dumps(OLD_V2))
    payload["synonyms"] = [_dropped_entry()]
    _write_aliases(output, payload)

    result = db_jsons.reset_review_decisions(output)
    assert result["evidence_lost"] == 1
    saved = json.loads((output / db_jsons.ALIASES_NAME).read_text(encoding="utf-8"))
    assert saved["synonyms"][0]["evidence_lost"] is True
    assert saved["synonyms"][0]["evidence"] == []


def test_the_drop_blocklist_stops_a_rebuild_re_creating_a_pair(tmp_path) -> None:
    """``dropped`` survives a re-run and the same pair is never mined again."""
    source = tmp_path / "source"
    output = tmp_path / "output"
    source.mkdir()
    _write_aliases(
        output,
        {
            "schema_version": 2,
            "titles": {},
            "bodyTerms": {},
            "concepts": [],
            "synonyms": [],
            "dropped": [{"term": "photo", "expands_to": ["picture"], "reason": "no proof"}],
        },
    )
    candidates = [
        {"term": "photo", "expands_to": ["picture"], "status": "auto", "needs_review": True},
        {"term": "invoice", "expands_to": ["bill"], "status": "auto", "needs_review": True},
    ]

    result = db_jsons.generate_document_json(
        source,
        output,
        synonyms=candidates,
        enrichment=llm_enrichment.EnrichmentConfig(enabled=False),
    )
    saved = json.loads(result.aliases_path.read_text(encoding="utf-8"))
    assert [entry["term"] for entry in saved["synonyms"]] == ["invoice"]
    assert saved["schema_version"] == 2
    assert db_jsons.dropped_pairs(saved)[0]["term"] == "photo"


#: Exact phrases that must never appear in production code (tests and fixtures
#: may use them as example inputs). Deliberately an exact-phrase list, so generic
#: words such as "table" or "check" are never flagged.
FORBIDDEN_PHRASES = (
    "laptop assistant",
    "computer technical assistant",
    "b-a3b",
    "bengaluru",
)


def test_production_code_has_no_hardcoded_content_terms() -> None:
    """Only ``app/`` and ``frontend/`` are scanned - never tests or fixtures."""
    targets = [
        path for path in (BACKEND / "app").rglob("*.py") if "__pycache__" not in path.parts
    ]
    targets += [path for path in FRONTEND.glob("*.js") if path.is_file()]
    targets += [path for path in FRONTEND.glob("*.html") if path.is_file()]
    assert targets, "no production files were found to scan"

    for path in targets:
        text = path.read_text(encoding="utf-8", errors="ignore")
        lowered = text.lower()
        for phrase in FORBIDDEN_PHRASES:
            assert phrase not in lowered, f"{phrase!r} in {path}"
        # The acronym only counts when it is written as an upper-case word.
        assert re.search(r"\bSIR\b", text) is None, f"hardcoded acronym in {path}"
