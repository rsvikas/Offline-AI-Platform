"""Slash pairs, dates/versions, formulas and OCR fragments never become synonyms.

Every rule is shape-based: a slash, a date/number shape, a formula marker or an
OCR fragment pattern. No word list is compiled in, so the same code has to work
for any corpus.
"""
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from app.services import llm_enrichment, synonym_miner  # noqa: E402


def _chunk(text: str) -> dict:
    """One chunk row, shaped like the miner's own input."""
    return {"rowId": 1, "document_name": "page.pdf", "page_number": 1, "content": text}


def _found_pairs(text: str) -> set:
    """Run the two text-pattern detectors and return the (term, expansion) pairs."""
    found: dict = {}
    synonym_miner._scan_abbreviations(_chunk(text), found)
    synonym_miner._scan_definitions(_chunk(text), found)
    return {(candidate.term, candidate.expansion) for candidate in found.values()}


def test_slash_alone_is_not_proof() -> None:
    """A bare ``A / B`` is a spelling, not a meaning; a cue word changes that."""
    assert synonym_miner._is_noisy_pair("tcp", "ip", "TCP/IP routes packets") is True
    assert synonym_miner._is_noisy_pair("client", "server", "client/server model") is True
    assert synonym_miner._is_noisy_pair("velocity", "speed", "velocity / speed") is True
    # With a real defining cue the pair is a candidate again.
    assert (
        synonym_miner._is_noisy_pair(
            "tcp", "ip", "TCP/IP stands for Transmission Control Protocol"
        )
        is False
    )


def test_date_version_and_path_shapes_are_never_candidates() -> None:
    """24/7, 2026/12/01, 12/2026, v1/2 and URLs/paths are shapes, not words."""
    for window in (
        "open 24/7",
        "dated 2026/12/01",
        "issued 12/2026",
        "release v1/2",
        "see https://example.test/page",
        r"stored at C:\data\page",
    ):
        assert synonym_miner._has_excluded_shape(window) is True, window
        assert synonym_miner._is_noisy_pair("alpha", "beta", window) is True, window


def test_formulas_and_figure_labels_never_emit_a_synonym() -> None:
    """``=``, ``+``, ``^``, Fig./Figure/Diagram/Graph/Chart exclude the candidate."""
    for window in (
        "F = ma where force and mass",
        "v = u + at",
        "x ^ 2 growth",
        "Fig. 3.2 force and mass",
        "Figure 4 force and mass",
        "Diagram of force and mass",
        "Graph of force and mass",
        "Chart of force and mass",
    ):
        assert synonym_miner._is_noisy_pair("force", "mass", window) is True, window

    # A plain definition with no formula marker still produces a candidate.
    pairs = _found_pairs("Velocity means speed of an object.")
    assert any(term == "velocity" for term, _ in pairs)


def test_ocr_fragments_are_dropped_by_shape() -> None:
    """Truncated codes, truncated phrases and digit misreads are all dropped."""
    # a) a code whose first characters were lost
    assert synonym_miner._looks_like_ocr_fragment("b-a3b", "dense", "the 35B-A3B model") is True
    # b) one generic word, the head of the phrase lost
    assert synonym_miner._looks_like_ocr_fragment("dense", "layer", "a 98 dense layer") is True
    # c) digits that are an OCR misread of a code in the same text
    assert synonym_miner._looks_like_ocr_fragment("code", "358", "the 35B code") is True
    # A clean pair is not an OCR fragment.
    assert synonym_miner._looks_like_ocr_fragment("photo", "picture", "a photo is a picture") is False


def test_acronym_keeps_the_casing_the_document_uses() -> None:
    """``(XYZ)`` in the text wins over the lower-cased mined term."""
    assert synonym_miner._document_casing("xyz", "the xyz (XYZ) register") == "XYZ"
    assert synonym_miner._document_casing("rms", "the rms (RMS) value") == "RMS"
    # No upper-case parenthesised form: the term is left exactly as mined.
    assert synonym_miner._document_casing("photo", "a photo is a picture") == "photo"


def test_llm_structural_drop_needs_a_bare_pair_without_a_cue() -> None:
    """The advisory drop only applies to a bare pair with no defining cue."""
    bare = {"evidence": [{"snippet": "photo / picture"}]}
    assert llm_enrichment._bare_pair_only(bare) is True

    for snippet in (
        "photo / picture means the same image",
        "photo, also called picture, is a file",
        "photo is a picture",
        "see the photo on the page",
    ):
        assert llm_enrichment._bare_pair_only({"evidence": [{"snippet": snippet}]}) is False
