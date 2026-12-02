"""Respect the model's drop and preserve evidence - for every reviewed table.

A ``llm.verdict == "drop"`` may never be auto-approved: the item keeps its place
in the file, becomes ``status="dropped"`` and is excluded from the approved
count. It is only kept when the request carries ``override_drop: true`` **and**
an ``override_reason``. Evidence is never wiped for an unedited item, and the
``llm`` block (verdict/reason/backend/model) survives a save.

The same rules apply to ``synonyms`` and to ``bodyTerms`` (through the advisory
``bodyTermVerdicts`` block), not to synonyms only.
"""
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from app.services import db_jsons  # noqa: E402

EVIDENCE = [
    {
        "chunk_id": "7",
        "document": "guide.pdf",
        "page": 3,
        "snippet": "a photograph and a picture are both images",
        "pattern": "definition",
    }
]


def _entry(term="photo", expansions=("picture",), status="auto", verdict="drop"):
    return {
        "term": term,
        "expands_to": list(expansions),
        "status": status,
        "needs_review": True,
        "evidence": [dict(EVIDENCE[0])],
        "llm": {
            "verdict": verdict,
            "reason": "the snippet only places the words side by side",
            "backend": "local",
            "model": "enrichment.gguf",
        },
    }


def _aliases(*entries):
    return {
        "schema_version": 2,
        "titles": {},
        "bodyTerms": {},
        "concepts": [],
        "synonyms": list(entries),
    }


def test_a_drop_is_never_auto_approved_and_keeps_its_evidence() -> None:
    """A dropped synonym stays dropped, with its evidence and its llm block."""
    aliases = _aliases(_entry(status="approved"))
    result = db_jsons.apply_review_decisions({}, aliases)

    saved = result["aliases"]["synonyms"][0]
    assert saved["status"] == "dropped"
    assert saved["needs_review"] is True
    assert saved["edited"] is False
    assert saved["evidence"] == EVIDENCE
    assert saved["llm"]["verdict"] == "drop"
    assert saved["llm"]["backend"] == "local"
    assert result["aliases"]["dropped"][0]["term"] == "photo"

    summary = db_jsons.build_review_summary({}, result["aliases"])
    assert summary["counts"]["dropped"] == 1
    assert summary["counts"]["kept"] == 0
    assert summary["dropped_items"][0]["evidence_snippet"] == EVIDENCE[0]["snippet"]
    assert summary["dropped_items"][0]["reason"]


def test_override_needs_both_the_flag_and_a_reason_and_is_never_persisted() -> None:
    """Only override_drop + override_reason keeps the item; neither is stored."""
    kept = _entry()
    kept["override_drop"] = True
    kept["override_reason"] = "the creator knows the pair is right"
    aliases = _aliases(kept)
    saved = db_jsons.apply_review_decisions({}, aliases)["aliases"]["synonyms"][0]
    assert saved["status"] == "approved"
    assert "override_drop" not in saved and "override_reason" not in saved

    # A flag without a reason is not an override.
    half = _entry()
    half["override_drop"] = True
    saved_half = db_jsons.apply_review_decisions({}, _aliases(half))["aliases"]["synonyms"][0]
    assert saved_half["status"] == "dropped"
    assert "override_drop" not in saved_half


def test_evidence_is_never_wiped_for_an_unedited_item() -> None:
    """An incoming ``evidence: []`` keeps what the file already had."""
    previous = _aliases(_entry(verdict="keep"))
    incoming = _aliases(_entry(verdict="keep"))
    incoming["synonyms"][0]["evidence"] = []

    saved = db_jsons.apply_review_decisions({}, incoming, previous)["aliases"]["synonyms"][0]
    assert saved["evidence"] == EVIDENCE
    assert saved["edited"] is False
    assert saved["llm"]["verdict"] == "keep"


def test_edited_is_true_only_when_the_creator_changed_the_item() -> None:
    """A changed term/expansion is an edit; an unchanged one is not."""
    previous = _aliases(_entry(verdict="keep"))
    unchanged = _aliases(_entry(verdict="keep"))
    assert (
        db_jsons.apply_review_decisions({}, unchanged, previous)["aliases"]["synonyms"][0][
            "edited"
        ]
        is False
    )

    changed = _aliases(_entry(term="photograph", verdict="keep"))
    assert (
        db_jsons.apply_review_decisions({}, changed, previous)["aliases"]["synonyms"][0][
            "edited"
        ]
        is True
    )


def test_body_terms_respect_the_drop_too() -> None:
    """A dropped body term is excluded from kept, exactly like a synonym."""
    aliases = {
        "schema_version": 2,
        "titles": {"guide.pdf": ["Guide"]},
        "bodyTerms": {"guide.pdf": ["filler phrase", "specific phrase"]},
        "bodyTermVerdicts": {
            "guide.pdf": {
                "filler phrase": {"verdict": "drop", "reason": "generic filler"},
                "specific phrase": {"verdict": "keep", "reason": "names the subject"},
            }
        },
        "concepts": [],
        "synonyms": [],
    }
    items = db_jsons.review_items(aliases)
    by_term = {item["term"]: item for item in items}
    assert by_term["filler phrase"]["status"] == "dropped"
    assert by_term["filler phrase"]["reason"] == "generic filler"
    assert by_term["specific phrase"]["status"] == "auto"
    assert by_term["guide.pdf"]["kind"] == "title"

    summary = db_jsons.build_review_summary({}, aliases)
    assert summary["counts"] == {"total": 3, "kept": 2, "dropped": 1}
