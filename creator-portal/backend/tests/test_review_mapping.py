"""Review field mapping: App Name / Role-Subject / Answer Style / Rules.

Both golden examples are used as *test data only*: no production rule in
``app/`` names a subject, a role or a domain, so the same code path has to work
for any corpus. What is asserted here is the mapping and the normalisation:

    Tab 2 App Name -> display_name       -> Review "App Name"
    Tab 2 Role     -> primary_subject    -> Review "Role / Subject"
    Tab 2 Style    -> role_persona_style -> Review "Answer Style"
    Tab 2 Rules    -> domain_rules       -> Review "Rules"

and the final ``manifest.role_persona``:

    "You are a {primary_subject}. {answer_style_clean}"   (both present)
    "You are a {primary_subject}."                        (subject only)
    never the style alone while a primary_subject exists.
"""
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from app.services import db_jsons, manifest_builder, synonym_miner  # noqa: E402

# Golden example A (test data only).
LAPTOP_FIELDS = {
    "display_name": "laptop assistant",
    "primary_subject": "computer technical assistant",
    "role_persona_style": "short and precise.. elaborate only configuration details",
    "domain_rules": (
        "only answer from documents, do not guess, show source. "
        "If blank, we add safe rules."
    ),
}


def test_golden_example_a_maps_the_four_fields_and_composes_the_persona() -> None:
    """App Name, Role, Style and Rules stay four separate values."""
    manifest = manifest_builder.build_manifest(LAPTOP_FIELDS, ["guide.pdf"])
    summary = db_jsons.build_review_summary(manifest, {"synonyms": []})

    assert summary["app_name"] == "laptop assistant"
    assert summary["role_subject"] == "computer technical assistant"
    assert summary["rules"] == "Only answer from documents. Do not guess. Show source."
    # The style keeps its own line (the persona is composed, never a substitute).
    assert summary["answer_style"].startswith("Short and precise.")
    assert ".." not in summary["answer_style"]
    assert summary["answer_style"].endswith(".")
    # Composed persona, exactly as the contract states.
    assert manifest["role_persona"] == (
        "You are a computer technical assistant. " + summary["answer_style"]
    )
    assert manifest["role_persona_style"] == summary["answer_style"]


def test_leaked_helper_copy_is_stripped_without_erasing_the_creator_rules() -> None:
    """Only the exact helper suffix goes; the creator's own rules stay."""
    rules = manifest_builder.normalise_domain_rules(
        "only answer from documents, do not guess, show source. "
        "IF BLANK, WE ADD SAFE RULES."
    )
    assert rules == "Only answer from documents. Do not guess. Show source."
    assert "safe rules" not in rules.lower()
    assert rules.count(".") == 3

    # A blank field falls back to the safe default - never to the helper copy.
    blank = manifest_builder.build_manifest({"domain_rules": "If blank, we add safe rules."})
    assert blank["domain_rules"] == manifest_builder.DEFAULT_DOMAIN_RULES
    assert "safe rules" not in blank["domain_rules"].lower()


def test_persona_never_becomes_the_style_alone_when_a_subject_exists() -> None:
    """Both, subject only, and style only (no subject) are the three cases."""
    both = manifest_builder.build_manifest(
        {"primary_subject": "records clerk", "role_persona_style": "be brief"}
    )
    assert both["role_persona"] == "You are a records clerk. Be brief."

    subject_only = manifest_builder.build_manifest({"primary_subject": "records clerk"})
    assert subject_only["role_persona"] == "You are a records clerk."

    style_only = manifest_builder.build_manifest({"role_persona_style": "be brief"})
    assert style_only["role_persona"] == "Be brief."
    assert "You are a" not in style_only["role_persona"]



def test_review_save_normalises_without_overwriting_creator_values() -> None:
    """A save re-composes the persona but never replaces the creator's wording."""
    previous = {
        "display_name": "laptop assistant",
        "primary_subject": "computer technical assistant",
        "role_persona": "You are a computer technical assistant.",
        "domain_rules": "Only answer from documents.",
        "primary_subject_source": "creator",
    }
    incoming = {
        "display_name": "laptop assistant",
        "primary_subject": "computer technical assistant",
        "role_persona_style": "short and precise.. elaborate only configuration details",
        "domain_rules": "Only answer from documents.",
    }
    db_jsons.apply_manifest_mapping(incoming, previous)

    assert incoming["role_persona"] == (
        "You are a computer technical assistant. "
        "Short and precise. Elaborate only configuration details."
    )
    assert incoming["domain_rules"] == "Only answer from documents."


def test_golden_example_b_page_keeps_every_field_visible() -> None:
    """A page of formulas, dates and slash tokens yields no synonym candidates.

    The field mapping still shows all four lines, so the review screen never hides
    the subject even when the pack produced nothing to approve.
    """
    page = (
        "velocity / speed   F = ma   v = u + at   Fig. 3.2 / Diagram   "
        "A/B testing   TCP/IP   24/7   2026/12/01   12/2026   v1/2"
    )
    assert synonym_miner._slash_pairs(page)  # the slash shapes really are there
    for term, expansion in (
        ("velocity", "speed"),
        ("tcp", "ip"),
        ("a", "b"),
        ("24", "7"),
        ("v1", "2"),
    ):
        assert synonym_miner._is_noisy_pair(term, expansion, page) is True

    manifest = manifest_builder.build_manifest(
        {
            "display_name": "field notes",
            "primary_subject": "study helper",
            "role_persona_style": "answer briefly",
            "domain_rules": "only answer from documents",
        }
    )
    summary = db_jsons.build_review_summary(manifest, {"synonyms": []})
    assert set(summary) >= {"app_name", "role_subject", "answer_style", "rules"}
    assert summary["counts"] == {"total": 0, "kept": 0, "dropped": 0}
