"""Unit tests for the optional local LLM enrichment (FakeBackend only).

Every test injects a scripted :class:`FakeBackend`, so no GGUF model is loaded,
no network call is made, nothing is downloaded and no Gradle/device work happens.
Only pytest's temporary directories are written to.
"""
from __future__ import annotations

import copy
import importlib.util
import json
import sys
import types
from pathlib import Path

import pytest

from app.services import db_jsons
from app.services import llm_enrichment as llm

BACKEND = Path(__file__).resolve().parents[1]


class FakeBackend:
    """Scripted backend: a queue of preset responses, or a callable handler.

    A preset may be a :class:`llm.Completion`, a raw text string or a callable
    ``(system, user, max_tokens) -> Completion | str``. When the queue runs out
    an empty ``results`` payload is returned, so extra calls are harmless.
    """

    label = "fake"
    model = "fake-model.gguf"

    def __init__(self, responses=None, handler=None):
        self.responses = list(responses or ())
        self.handler = handler
        self.calls = []
        self.max_tokens_seen = []

    def complete(self, system, user, max_tokens):
        """Return the next scripted completion (never touches a real model)."""
        self.calls.append(user)
        self.max_tokens_seen.append(max_tokens)
        if self.handler is not None:
            result = self.handler(system, user, max_tokens)
        elif self.responses:
            result = self.responses.pop(0)
        else:
            result = '{"results": []}'
        return self._as_completion(result)

    @staticmethod
    def _as_completion(result):
        if isinstance(result, llm.Completion):
            return result
        if isinstance(result, str):
            return llm.Completion(status="ok", text=result)
        raise TypeError(f"unsupported scripted response: {type(result)!r}")


def _load_module(path: Path, name: str):
    """Load a standalone module by path (registered so dataclasses resolve)."""
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _parse_blocks(prompt: str):
    """Return the candidate blocks rendered by the enrichment prompt."""
    blocks = []
    current = None
    for line in prompt.splitlines():
        if line.startswith("CANDIDATE "):
            current = {
                "id": line[len("CANDIDATE "):].strip(),
                "term": "",
                "expands_to": "",
            }
            blocks.append(current)
        elif current is not None and line.startswith("term: "):
            current["term"] = line[len("term: "):]
        elif current is not None and line.startswith("expands_to: "):
            current["expands_to"] = line[len("expands_to: "):]
    return blocks


def _echo_handler(keep=True, reason="evidence supports the pair", drop_ids=()):
    """Handler that echoes every candidate back with the requested verdict."""

    def handler(system, user, max_tokens):
        results = []
        for block in _parse_blocks(user):
            verdict = False if block["id"] in drop_ids else keep
            results.append(
                {
                    "id": block["id"],
                    "keep": verdict,
                    "reason": reason,
                    "term": block["term"],
                    "expands_to": block["expands_to"],
                }
            )
        return json.dumps({"results": results})

    return handler


def _candidate(cid, term="building plan", expansion="development of building", **overrides):
    """Return a miner-shaped auto candidate."""
    candidate = {
        "id": cid,
        "term": term,
        "expands_to": [expansion],
        "status": "auto",
        "needs_review": True,
        "pattern": "definition",
        "confidence": 0.6,
        "evidence": [
            {
                "chunk_id": "1",
                "document": "doc",
                "page": 1,
                "snippet": f"a snippet about {term}",
                "pattern": "definition",
            }
        ],
    }
    candidate.update(overrides)
    return candidate


def _verdict_item(cid, term, expansion, keep=True, reason="evidence supports"):
    """Return one model result item echoing the candidate fields."""
    return {
        "id": cid,
        "keep": keep,
        "reason": reason,
        "term": term,
        "expands_to": expansion,
    }


def _without_llm(entry):
    """Return a candidate without its advisory ``llm`` block (for comparison)."""
    return {key: value for key, value in entry.items() if key != "llm"}


def _run(candidates, handler, **config_kwargs):
    """Run the filter with an injected FakeBackend and return (candidates, report, backend)."""
    backend = FakeBackend(handler=handler)
    config = llm.EnrichmentConfig(enabled=True, **config_kwargs)
    filtered, report = llm.filter_synonym_candidates(candidates, None, config, backend=backend)
    return filtered, report, backend


def test_verdicts_map_back_to_candidates_by_id():
    candidates = [
        _candidate("syn-0001", term="building plan", expansion="development of building"),
        _candidate("syn-0002", term="licence", expansion="permission"),
        _candidate("syn-0003", term="sanction", expansion="approval"),
    ]
    filtered, report, backend = _run(candidates, _echo_handler())

    assert report.status == "ok", report.notes
    assert report.batches == 1 and len(backend.calls) == 1
    assert report.candidates_considered == 3 and report.kept == 3
    assert [item["id"] for item in filtered] == ["syn-0001", "syn-0002", "syn-0003"]
    for item in filtered:
        assert item["status"] == "auto" and item["needs_review"] is True
        assert item["llm"] == {
            "verdict": "keep",
            "reason": "evidence supports the pair",
            "backend": "fake",
            "model": "fake-model.gguf",
        }
    # The model can never rewrite a term or an expansion.
    assert [item["term"] for item in filtered] == ["building plan", "licence", "sanction"]
    assert [item["expands_to"] for item in filtered] == [
        ["development of building"],
        ["permission"],
        ["approval"],
    ]


def test_malformed_json_pauses_the_job_after_every_retry():
    """An unparsable answer is retried, then the job pauses - it is never guessed."""
    candidates = [
        _candidate("syn-0001"),
        _candidate("syn-0002", term="licence", expansion="permission"),
    ]
    backend = FakeBackend(handler=lambda *args: "I cannot help with that")

    with pytest.raises(llm.EnrichmentBlockedError) as excinfo:
        llm.filter_synonym_candidates(
            candidates, None, llm.EnrichmentConfig(enabled=True), backend=backend
        )

    error = excinfo.value
    assert error.message == llm.BLOCKED_CANDIDATES_MESSAGE
    assert len(backend.calls) == llm.MAX_LLM_ATTEMPTS
    assert backend.calls[0].count(llm.RETRY_JSON_SUFFIX) == 0
    assert backend.calls[1].endswith(llm.RETRY_JSON_SUFFIX)
    assert backend.calls[2].endswith(llm.RETRY_JSON_SUFFIX)
    assert error.failed_batches[0]["ids"] == ["syn-0001", "syn-0002"]
    assert "no_json" in error.failed_batches[0]["reasons"]
    assert error.verdicts == {}
    # Nothing was written onto the candidates, so a retry can re-ask cleanly.
    assert all("llm" not in candidate for candidate in candidates)


def test_partial_json_only_applies_listed_verdicts():
    candidates = [
        _candidate("syn-0001"),
        _candidate("syn-0002", term="licence", expansion="permission"),
    ]
    payload = json.dumps(
        {"results": [_verdict_item("syn-0001", "building plan", "development of building")]}
    )
    filtered, report, _ = _run(candidates, lambda *args: payload)

    assert report.unparsed_batches == 0
    assert report.status == "partial"
    assert filtered[0]["llm"]["verdict"] == "keep"
    # The candidate the model never answered is marked, not left blank.
    assert filtered[1]["llm"]["verdict"] == "unverified"
    assert filtered[1]["status"] == "auto" and filtered[1]["needs_review"] is True


def test_drop_without_reason_is_refused_and_pauses():
    """A drop with no reason is not a usable verdict, so the job pauses."""
    candidates = [_candidate("syn-0001")]
    payload = json.dumps(
        {
            "results": [
                _verdict_item(
                    "syn-0001",
                    "building plan",
                    "development of building",
                    keep=False,
                    reason="   ",
                )
            ]
        }
    )

    with pytest.raises(llm.EnrichmentBlockedError) as excinfo:
        llm.filter_synonym_candidates(
            candidates,
            None,
            llm.EnrichmentConfig(enabled=True),
            backend=FakeBackend(handler=lambda *args: payload),
        )

    assert excinfo.value.failed_batches[0]["reasons"] == ["no_verdicts"]
    assert excinfo.value.verdicts == {}
    assert "llm" not in candidates[0]


def test_valid_drop_is_kept_and_flagged():
    candidates = [_candidate("syn-0001")]
    payload = json.dumps(
        {
            "results": [
                _verdict_item(
                    "syn-0001",
                    "building plan",
                    "development of building",
                    keep=False,
                    reason="the snippet does not support it",
                )
            ]
        }
    )
    filtered, report, _ = _run(candidates, lambda *args: payload, max_drop_ratio=1.0)

    assert len(filtered) == 1, "a drop verdict must never delete the candidate"
    assert filtered[0]["status"] == "auto" and filtered[0]["needs_review"] is True
    assert filtered[0]["llm"] == {
        "verdict": "drop",
        "reason": "the snippet does not support it",
        "backend": "fake",
        "model": "fake-model.gguf",
    }
    assert report.dropped == [
        {
            "id": "syn-0001",
            "term": "building plan",
            "expands_to": "development of building",
            "reason": "the snippet does not support it",
        }
    ]
    assert report.status == "ok"


def test_mass_drop_guard_keeps_the_verdicts_for_review():
    candidates = [
        _candidate(f"syn-{index:04d}", term=f"term {index}", expansion=f"expansion {index}")
        for index in range(1, 5)
    ]
    filtered, report, _ = _run(
        candidates,
        _echo_handler(keep=False, reason="not supported"),
        batch_size=10,
        max_drop_ratio=0.5,
    )

    # A mass drop is still flagged as suspicious, but the verdicts are kept: a
    # drop is a suggestion for the human reviewer, never a deletion.
    assert report.status == "suspicious_output", report.notes
    assert report.kept == 4 and len(filtered) == 4
    assert all(item["llm"]["verdict"] == "drop" for item in filtered)
    assert len(report.dropped) == 4
    assert all(item["status"] == "auto" and item["needs_review"] is True for item in filtered)
    assert any("max_drop_ratio" in note for note in report.notes), report.notes
    assert any("not discarded" in note for note in report.notes), report.notes


def test_mass_drop_guard_uses_batch_length_not_batch_size():
    long_evidence = [
        {"chunk_id": "1", "document": "doc", "page": 1, "snippet": "a" * 300},
        {"chunk_id": "2", "document": "doc", "page": 1, "snippet": "b" * 300},
    ]
    candidates = [
        _candidate(
            "syn-0001",
            term="term number one",
            expansion="expansion number one",
            evidence=long_evidence,
        ),
        _candidate(
            "syn-0002",
            term="term number two",
            expansion="expansion number two",
            evidence=long_evidence,
        ),
    ]
    filtered, report, backend = _run(
        candidates,
        _echo_handler(keep=False, reason="not supported"),
        batch_size=24,
        prompt_char_budget=1000,
        max_drop_ratio=0.5,
    )

    # prompt_char_budget forced one candidate per batch (len(batch) == 1 < batch_size)
    assert report.batches == 2, (report.batches, len(backend.calls))
    assert len(backend.calls) == 2
    # 1/24 would stay under the ratio; 1/len(batch) is what actually counts.
    assert 1 / 24 <= 0.5 < 1 / 1
    assert report.status == "suspicious_output", report.notes
    assert len(report.dropped) == 2
    assert all(item["llm"]["verdict"] == "drop" for item in filtered)


def test_suspicious_output_is_sticky_across_batches():
    candidates = [
        _candidate("syn-0001", term="term 1", expansion="exp 1"),
        _candidate("syn-0002", term="term 2", expansion="exp 2"),
    ]
    first = json.dumps(
        {
            "results": [
                _verdict_item("syn-0001", "term 1", "exp 1", keep=False, reason="not supported")
            ]
        }
    )
    second = json.dumps(
        {"results": [_verdict_item("syn-0002", "term 2", "exp 2", keep=True, reason="supported")]}
    )
    backend = FakeBackend(responses=[first, second])
    config = llm.EnrichmentConfig(enabled=True, batch_size=1, max_drop_ratio=0.5)
    filtered, report = llm.filter_synonym_candidates(candidates, None, config, backend=backend)

    assert report.batches == 2
    assert report.status == "suspicious_output", report.notes
    assert filtered[0]["llm"]["verdict"] == "drop", "the guarded batch keeps its verdict"
    assert filtered[1]["llm"]["verdict"] == "keep", "later batches still apply"
    assert report.status != "ok"


def test_shown_expansion_uses_the_first_entry_only():
    assert llm._shown_expansion({"expands_to": ["first", "second"]}) == "first"
    assert llm._shown_expansion({"expands_to": []}) == ""
    assert llm._shown_expansion({"expands_to": [None]}) == ""
    assert llm._shown_expansion({"expands_to": "not-a-list"}) == ""
    assert llm._shown_expansion({}) == ""
    assert llm._shown_expansion(types.SimpleNamespace(expands_to=["x"])) == "x"


def test_echo_mismatches_are_refused_and_pause():
    """A verdict whose echoed term/expansion does not match the candidate is refused."""
    base = _candidate("syn-0001", term="building plan", expansion="development of building")
    base["expands_to"] = ["development of building", "plan"]

    mismatches = [
        _verdict_item("syn-0001", "another term", "development of building"),
        _verdict_item("syn-0001", "building plan", "a different expansion"),
        _verdict_item("syn-0001", "building plan", "plan"),  # echoes expands_to[1]
    ]
    for item in mismatches:
        payload = json.dumps({"results": [item]})
        candidates = [copy.deepcopy(base)]
        with pytest.raises(llm.EnrichmentBlockedError) as excinfo:
            llm.filter_synonym_candidates(
                candidates,
                None,
                llm.EnrichmentConfig(enabled=True),
                backend=FakeBackend(handler=lambda *args, payload=payload: payload),
            )
        assert excinfo.value.failed_batches[0]["reasons"] == ["no_verdicts"], item
        assert "llm" not in candidates[0], item


def test_normalize_text_order_and_cases():
    assert llm._normalize_text(None) == ""
    assert llm._normalize_text(123) == "123"
    assert llm._normalize_text("building-plan") == llm._normalize_text("building plan")
    assert llm._normalize_text("Building Plan.") == "building plan"
    assert llm._normalize_text("BUILDING,PLAN") == "building plan"
    assert llm._normalize_text("  Building—Plan  ") == "building plan"
    assert llm._normalize_text("word(one), word.two") == "word one word two"
    assert llm._normalize_text("A_B") == "a b"
    assert llm._normalize_text("") == ""


def _grounding():
    """Pack-derived grounding evidence (no domain vocabulary in the module)."""
    return {
        "titles": ["Advocates Act 1961"],
        "top_terms": ["building plan"],
        "citation_labels": ["Label 1"],
        "sample_chunks": [{"content": "the board may grant a licence"}],
    }


def test_grounding_accepts_allowed_label_with_punctuation():
    vocabulary = {"building plan"}
    allowed = {"label 1"}
    for text in (
        "Quote Label 1 exactly.",
        "Quote (Label 1), exactly.",
        "Quote label 1, exactly.",
        "Quote LABEL 1. exactly.",
    ):
        grounded, reasons = llm._validate_text(text, vocabulary, allowed)
        assert grounded is True, (text, reasons)


def test_grounding_rejects_ungrounded_terms_labels_and_numbers():
    vocabulary = {"building plan"}
    allowed = {"label 1"}

    # A plural / variant of a pack word is grounded (the generic stem rule) ...
    grounded, reasons = llm._validate_text(
        "Answer about building plans.", vocabulary, allowed, terms=["building plans"]
    )
    assert grounded is True and reasons == [], reasons

    # ... while a word the pack never uses is not.
    grounded, reasons = llm._validate_text(
        "Answer about renovation.", vocabulary, allowed, terms=["renovation"]
    )
    assert grounded is False and reasons == ["ungrounded_term:renovation"], reasons

    grounded, reasons = llm._validate_text(
        "Answer about Building-Plan.", vocabulary, allowed, terms=["building plan"]
    )
    assert grounded is True and reasons == [], reasons

    grounded, reasons = llm._validate_text("Quote Label 2 exactly.", vocabulary, allowed)
    assert grounded is False and reasons[0].startswith("ungrounded_label:"), reasons

    grounded, reasons = llm._validate_text("2024 rules apply.", vocabulary, allowed)
    assert grounded is False and reasons[0].startswith("ungrounded_number:"), reasons

    # An empty term can never be grounded.
    grounded, reasons = llm._validate_text(
        "Answer about building plan.", vocabulary, allowed, terms=["   "]
    )
    assert grounded is False and reasons == ["ungrounded_term:<empty>"], reasons


def test_ground_persona_or_rules_uses_pack_vocabulary():
    grounding = _grounding()

    grounded, reasons = llm._ground_persona_or_rules(
        "Answer questions about building plan.", ["building plan"], grounding
    )
    assert grounded is True, reasons

    # A single token taken from a sample chunk is grounded too.
    grounded, reasons = llm._ground_persona_or_rules(
        "Answer questions about the board.", ["board"], grounding
    )
    assert grounded is True, reasons

    grounded, reasons = llm._ground_persona_or_rules(
        "Answer questions about renovation.", ["renovation"], grounding
    )
    assert grounded is False, reasons

    # A plural of a pack word is grounded: the check is stem-based, not exact.
    grounded, reasons = llm._ground_persona_or_rules(
        "Answer questions about building plans.", ["building plans"], grounding
    )
    assert grounded is True, reasons

    grounded, reasons = llm._ground_persona_or_rules("Quote Label 1 exactly.", None, grounding)
    assert grounded is True, reasons

    grounded, reasons = llm._ground_persona_or_rules("Quote Label 7 exactly.", None, grounding)
    assert grounded is False, reasons


def test_suggest_persona_and_rules_validates_independently():
    grounding = _grounding()
    persona = {"text": "Answer questions about building plan.", "terms": ["building plan"]}
    rules_bad = {"text": "Quote Label 9 exactly.", "terms": ["building plan"]}

    persona_result, rules_result, audit = llm.suggest_persona_and_rules(
        persona, rules_bad, grounding
    )
    assert persona_result is not None and persona_result["grounded"] is True
    assert persona_result["terms"] == ["building plan"]
    assert rules_result is None
    assert audit["persona_applied"] is True and audit["rules_applied"] is False
    assert audit["persona_reasons"] == [] and audit["rules_reasons"]

    persona_bad = {"text": "Answer about building plan.", "terms": ["unknown phrase"]}
    rules_ok = {"text": "Quote Label 1 exactly.", "terms": ["building plan"]}
    persona_result, rules_result, audit = llm.suggest_persona_and_rules(
        persona_bad, rules_ok, grounding
    )
    assert persona_result is None
    assert rules_result is not None and rules_result["grounded"] is True
    assert audit["persona_applied"] is False and audit["rules_applied"] is True

    blank, missing, audit = llm.suggest_persona_and_rules({"text": "   "}, None, grounding)
    assert blank is None and missing is None
    assert audit["persona_reasons"] == ["blank"] and audit["rules_reasons"] == ["missing"]


def _role_grounding():
    """Pack-derived evidence for the role call (the module holds no role list)."""
    return {
        "titles": ["Hospital Safety Report 2024"],
        "top_terms": ["patient report", "medical record"],
        "citation_labels": [],
        "sample_chunks": [
            {"content": "The medical record lists the values as written in the report."},
            {"content": "Each patient report names the responsible medical officer."},
            {"content": "Report the values exactly as written."},
        ],
    }


def _role_handler(payload):
    """Return a handler that answers the role prompt with ``payload``."""
    return lambda system, user, max_tokens: json.dumps(payload)


def _role_payload(**overrides):
    """A valid role answer; overrides let a test break one field at a time."""
    payload = {
        "role_persona": (
            "You are an experienced medical assistant answering from the report given."
        ),
        "evidence_terms": ["medical", "values"],
        "sample_questions": ["What does the medical record list?"],
    }
    payload.update(overrides)
    return payload


def test_draft_role_persona_infers_a_grounded_role():
    """The model names the helper; the draft is kept only when it is grounded."""
    payload = _role_payload()
    backend = FakeBackend(handler=_role_handler(payload))
    suggestion, questions, audit = llm.draft_role_persona(
        _role_grounding(), llm.EnrichmentConfig(), backend=backend
    )

    assert suggestion == {
        "text": payload["role_persona"],
        "terms": ["medical", "values"],
        "grounded": True,
    }
    assert audit["applied"] is True and audit["reasons"] == []
    assert audit["evidence_terms"] == ["medical", "values"]
    assert audit["attempts"] == 1
    # ``primary_subject`` is inferred here, from the grounded evidence terms.
    assert audit["primary_subject"] == "medical"
    assert audit["backend"] == "fake" and audit["model"] == "fake-model.gguf"
    assert questions == ["What does the medical record list?"]
    assert audit["sample_questions"] == 1

    # The prompt carries the pack's own evidence and never a role list.
    prompt = backend.calls[0]
    assert "Hospital Safety Report 2024" in prompt
    assert "medical record" in prompt
    assert "The medical record lists the values" in prompt
    assert "What kind of helper is needed for these documents?" in prompt


def test_draft_role_persona_allows_an_inferred_role_label():
    """The role label need not appear in the pack - only its evidence must."""
    payload = _role_payload(
        role_persona="You are a meticulous custodian of the records shown.",
        evidence_terms=["medical"],
    )
    suggestion, _questions, audit = llm.draft_role_persona(
        _role_grounding(),
        llm.EnrichmentConfig(),
        backend=FakeBackend(handler=_role_handler(payload)),
    )

    assert suggestion is not None and audit["applied"] is True
    assert audit["evidence_terms"] == ["medical"]


def test_draft_role_persona_retries_an_invented_role():
    """An invented role is refused, retried, then the job pauses - never accepted."""
    payload = _role_payload(role_persona="You are a legal expert.", evidence_terms=["statute"])
    backend = FakeBackend(handler=_role_handler(payload))

    with pytest.raises(llm.EnrichmentBlockedError) as excinfo:
        llm.draft_role_persona(_role_grounding(), llm.EnrichmentConfig(), backend=backend)

    assert excinfo.value.message == llm.BLOCKED_PERSONA_MESSAGE
    assert excinfo.value.persona_failed is True
    assert len(backend.calls) == llm.MAX_LLM_ATTEMPTS
    assert backend.calls[0].count(llm.RETRY_JSON_SUFFIX) == 0
    assert backend.calls[1].endswith(llm.RETRY_JSON_SUFFIX)
    assert backend.calls[2].endswith(llm.RETRY_JSON_SUFFIX)


def test_draft_role_persona_requires_evidence_terms():
    """Without grounded evidence terms the draft cannot be checked, so it pauses."""
    payload = _role_payload(evidence_terms=[])

    with pytest.raises(llm.EnrichmentBlockedError) as excinfo:
        llm.draft_role_persona(
            _role_grounding(),
            llm.EnrichmentConfig(),
            backend=FakeBackend(handler=_role_handler(payload)),
        )

    assert excinfo.value.message == llm.BLOCKED_PERSONA_MESSAGE


def test_draft_role_persona_pauses_without_a_backend(tmp_path):
    """No model: the job pauses with the load message instead of guessing."""
    with pytest.raises(llm.EnrichmentBlockedError) as excinfo:
        llm.draft_role_persona(
            _role_grounding(), llm.EnrichmentConfig(model_path=tmp_path / "missing.gguf")
        )

    assert excinfo.value.message == llm.LLM_LOAD_FAILED_MESSAGE
    assert excinfo.value.persona_failed is True


def test_draft_role_persona_pauses_on_an_unparsable_answer():
    """Prose instead of JSON is retried and then pauses the job."""
    backend = FakeBackend(handler=lambda system, user, max_tokens: "I cannot decide")

    with pytest.raises(llm.EnrichmentBlockedError) as excinfo:
        llm.draft_role_persona(_role_grounding(), llm.EnrichmentConfig(), backend=backend)

    assert excinfo.value.message == llm.BLOCKED_PERSONA_MESSAGE
    assert len(backend.calls) == llm.MAX_LLM_ATTEMPTS


def test_subject_is_derived_from_grounded_evidence_only():
    """``primary_subject`` is inferred from grounded terms - never listed."""
    grounding = _role_grounding()

    assert llm._subject_from_terms(["medical record"], grounding) == "medical record"
    assert llm._subject_from_terms(["banking"], grounding) is None
    assert llm._subject_from_terms(["medical record of the year"], grounding) is None
    assert llm._subject_from_terms([], grounding) is None
    # Plural / variant forms still match the pack's own words (generic stem rule).
    assert llm._term_is_grounded("Medical  Records", grounding) is True
    assert llm._term_is_grounded("banking", grounding) is False


def test_defaults_use_small_batches_and_no_premature_budget():
    """The model is mandatory: small batches, no candidate cap, no time budget."""
    config = llm.EnrichmentConfig()

    assert config.batch_size == 4
    assert config.max_candidates >= 10000
    assert config.budget_seconds >= 3600


def test_bare_pair_evidence_is_dropped_structurally():
    """A bare "A / B" snippet is not proof, so no model call is spent on it."""
    candidate = _candidate("syn-0001", term="sanction", expansion="approval")
    candidate["evidence"] = [
        {"chunk_id": "1", "document": "doc", "page": 1, "snippet": "sanction / approval"}
    ]
    backend = FakeBackend(handler=lambda *args: "never called")
    filtered, report = llm.filter_synonym_candidates(
        [candidate], None, llm.EnrichmentConfig(enabled=True), backend=backend
    )

    assert backend.calls == []
    assert filtered[0]["llm"] == {
        "verdict": "drop",
        "reason": "slash alone is not proof",
        "backend": "local",
        "model": "enrichment.gguf",
    }
    # A drop never removes the entry.
    assert len(filtered) == 1
    assert filtered[0]["status"] == "auto" and filtered[0]["needs_review"] is True
    assert [entry["id"] for entry in report.dropped] == ["syn-0001"]


def test_colon_pairs_are_structural_but_sentences_are_not():
    """``A: B`` is a label/value form; a sentence around the pair is real context."""
    candidate = _candidate("syn-0001", term="plan", expansion="sanction")
    candidate["evidence"] = [
        {"chunk_id": "1", "document": "doc", "page": 1, "snippet": "Plan: Sanction"}
    ]
    assert llm._bare_pair_only(candidate) is True

    candidate["evidence"][0]["snippet"] = "the plan records the sanction that was given"
    assert llm._bare_pair_only(candidate) is False


def test_evaluate_body_terms_marks_filler_without_removing_it():
    """A generic phrase gets an advisory drop; the term itself stays."""
    terms = ["total amount", "development of building"]
    payload = json.dumps(
        {
            "results": [
                {"term": "total amount", "keep": False, "reason": "table header"},
                {"term": "development of building", "keep": True, "reason": "specific"},
            ]
        }
    )
    verdicts = llm.evaluate_body_terms(
        terms, llm.EnrichmentConfig(), backend=FakeBackend(handler=lambda *args: payload)
    )

    assert verdicts["total amount"]["verdict"] == "drop"
    assert verdicts["total amount"]["reason"] == "table header"
    assert verdicts["total amount"]["backend"] == "fake"
    assert verdicts["development of building"]["verdict"] == "keep"
    # The caller still holds every term: only the verdict is advisory.
    assert terms == ["total amount", "development of building"]


def test_evaluate_body_terms_pauses_when_the_model_cannot_answer():
    with pytest.raises(llm.EnrichmentBlockedError) as excinfo:
        llm.evaluate_body_terms(
            ["total amount"],
            llm.EnrichmentConfig(),
            backend=FakeBackend(handler=lambda *args: "no idea"),
        )

    assert excinfo.value.message == llm.BLOCKED_BODY_TERMS_MESSAGE
    assert excinfo.value.body_terms == {"": ["total amount"]}


def test_load_local_backend_reports_disabled_and_missing_model(tmp_path):
    """Readiness is cached: disabled (tests) loads nothing, a bad model reports it."""
    llm.reset_local_backend()
    try:
        assert llm.load_local_backend(llm.EnrichmentConfig(enabled=False)) == (None, "")

        backend, error = llm.load_local_backend(
            llm.EnrichmentConfig(model_path=tmp_path / "missing.gguf")
        )
        assert backend is None and error == llm.LLM_LOAD_FAILED_MESSAGE
        # Cached for the process: the second call does not try to load again.
        assert llm.load_local_backend() == (None, llm.LLM_LOAD_FAILED_MESSAGE)
    finally:
        llm.reset_local_backend()


def test_grounded_questions_drop_ungrounded_values():
    """A question may not invent a number; duplicates and blanks are dropped."""
    questions = llm._grounded_questions(
        [
            "What does the medical record list?",
            "What does Section 12 require?",
            "What does the medical record list?",
            "   ",
            "How many values are in the 2024 report?",
            "Who names the responsible officer?",
        ],
        _role_grounding(),
    )

    assert questions == [
        "What does the medical record list?",
        "Who names the responsible officer?",
    ]


def test_assess_text_quality_flags_pages_without_mutating_input():
    pages = [
        {"page": 1, "text": "readable page"},
        {"page": 2, "text": "garbled page"},
        {"page": 3, "text": "another page"},
    ]
    snapshot = copy.deepcopy(pages)
    payload = json.dumps(
        {
            "pages": [
                {"page": 1, "quality": "ok", "reason": "clear"},
                {"page": 2, "quality": "garbled", "reason": "mojibake"},
                {"page": 99, "quality": "low", "reason": "page not in input"},
            ]
        }
    )
    backend = FakeBackend(responses=[payload])
    results, block = llm.assess_text_quality(
        pages, llm.EnrichmentConfig(quality_sample_pages=2), backend=backend
    )

    assert pages == snapshot, "input pages must not be mutated"
    assert len(backend.calls) == 1
    assert [entry["page"] for entry in results] == [1, 2, 3]
    assert [entry["text"] for entry in results] == [
        "readable page",
        "garbled page",
        "another page",
    ]
    assert [entry["quality"] for entry in results] == ["ok", "garbled", "ok"]
    assert block["enabled"] is True and block["status"] == "ok"
    assert block["checked"] == 2 and block["garbled"] == 1 and block["low"] == 0
    assert [item["page"] for item in block["pages"]] == [1, 2]
    assert "text" not in json.dumps(block), "the quality block carries no extracted text"


def test_assess_text_quality_falls_back_on_malformed_and_unavailable(tmp_path):
    pages = [{"page": 1, "text": "page one"}]

    malformed, block = llm.assess_text_quality(
        pages, llm.EnrichmentConfig(), backend=FakeBackend(responses=["not json at all"])
    )
    assert [entry["quality"] for entry in malformed] == ["ok"]
    assert block["status"] == "partial" and block["low"] == 0 and block["garbled"] == 0

    unavailable, block = llm.assess_text_quality(
        pages,
        llm.EnrichmentConfig(model_path=tmp_path / "missing.gguf"),
        backend=None,
    )
    assert [entry["quality"] for entry in unavailable] == ["ok"]
    assert block["enabled"] is True and block["status"] == "unavailable"
    assert block["checked"] == 0 and block["pages"] == []


def test_assess_text_quality_disabled_skips_the_model():
    pages = [{"page": 1, "text": "page one"}]
    backend = FakeBackend(responses=['{"pages": []}'])
    results, block = llm.assess_text_quality(
        pages, llm.EnrichmentConfig(quality_check_enabled=False), backend=backend
    )

    assert backend.calls == []
    assert block["enabled"] is False and block["status"] == "disabled"
    assert [entry["quality"] for entry in results] == ["ok"]


def test_config_from_settings_coerces_booleans_and_floats():
    for value, expected in (
        ("false", False),
        ("0", False),
        (False, False),
        ("true", True),
        ("1", True),
        (True, True),
    ):
        config = llm.EnrichmentConfig.from_settings({"ENABLE_LLM_ENRICHMENT": value})
        assert config.enabled is expected, (value, config.enabled)

    assert llm.EnrichmentConfig.from_settings({"LLM_MAX_DROP_RATIO": "0.5"}).max_drop_ratio == 0.5
    assert llm.EnrichmentConfig.from_settings({"LLM_BATCH_SIZE": "7"}).batch_size == 7
    assert llm.EnrichmentConfig().enabled is True


def test_mined_shapes_produce_identical_results():
    candidates = [
        _candidate("syn-0001", evidence=[]),
        _candidate("syn-0002", term="licence", expansion="permission", evidence=[]),
    ]
    sample_chunks = [
        {"chunk_id": "1", "document": "doc", "page": 1, "content": "the board may grant a licence"}
    ]
    shapes = [
        None,
        {"sample_chunks": sample_chunks},
        types.SimpleNamespace(sample_chunks=sample_chunks),

    ]

    outputs = []
    for mined in shapes:
        backend = FakeBackend(handler=_echo_handler())
        filtered, report = llm.filter_synonym_candidates(
            candidates, mined, llm.EnrichmentConfig(enabled=True), backend=backend
        )
        outputs.append(
            (
                json.dumps(filtered, sort_keys=True),
                report.status,
                report.batches,
                len(backend.calls),
            )
        )

    assert outputs[0] == outputs[1] == outputs[2], outputs


def test_duplicate_ids_follow_first_valid_wins():
    batch = [_candidate("syn-0001", term="building plan", expansion="development of building")]
    valid = _verdict_item("syn-0001", "building plan", "development of building", reason="ok")
    invalid = dict(valid, keep="no")
    drop = dict(valid, keep=False, reason="not supported")

    first_valid = llm._parse_verdicts({"results": [valid, invalid]}, batch)
    assert first_valid["syn-0001"]["keep"] is True

    invalid_then_valid = llm._parse_verdicts({"results": [invalid, valid]}, batch)
    assert invalid_then_valid["syn-0001"]["keep"] is True

    drop_first = llm._parse_verdicts({"results": [drop, valid]}, batch)
    assert drop_first["syn-0001"]["keep"] is False
    assert drop_first["syn-0001"]["reason"] == "not supported"


def test_budget_zero_means_no_limit():
    candidates = [
        _candidate(f"syn-{index:04d}", term=f"term {index}", expansion=f"expansion {index}")
        for index in range(1, 4)
    ]
    filtered, report, backend = _run(candidates, _echo_handler(), batch_size=1, budget_seconds=0)

    assert report.batches == 3 and len(backend.calls) == 3
    assert report.status == "ok" and report.status != "budget_exhausted"
    assert all(item["llm"]["verdict"] == "keep" for item in filtered)


def test_enrichment_config_defaults_are_local_and_enabled():
    config = llm.EnrichmentConfig()

    assert config.enabled is True
    assert config.backend == "local"
    assert config.model_path is None
    assert config.context_tokens == 2048
    assert not hasattr(config, "api_key"), "local-only: no API fields"


def test_fake_settings_in_ingestion_hook_still_works():
    hook = _load_module(
        BACKEND / "tests" / "test_ingestion_hook.py", "ingestion_hook_module_for_tests"
    )
    from app.workers import build_worker

    fake = hook._FakeSettings(ingestion_command="", builder_script=Path("missing-builder.py"))
    assert not hasattr(fake, "enabled"), "the ingestion hook must not need enrichment settings"

    original = build_worker.settings
    build_worker.settings = fake
    try:
        assert build_worker.resolve_ingestion_command(Path("src"), Path("out"), "job-1") is None
    finally:
        build_worker.settings = original


def test_llm_metadata_survives_synonym_merge():
    generator = _load_module(BACKEND / "build_db_jsons.py", "build_db_jsons_for_tests")
    entry = _candidate("syn-0001")
    entry["llm"] = {
        "verdict": "keep",
        "reason": "supported",
        "backend": "fake",
        "model": "fake-model.gguf",
    }

    merged = generator.merge_synonyms([entry], set())
    assert len(merged) == 1, "merging must never drop a candidate"
    assert merged[0]["llm"] == entry["llm"]
    assert merged[0]["status"] == "auto" and merged[0]["needs_review"] is True
    assert merged[0]["term"] == entry["term"]

    reloaded = json.loads(json.dumps(merged))
    merged_again = generator.merge_synonyms(reloaded, set())
    assert len(merged_again) == 1 and merged_again[0]["llm"] == entry["llm"]


def test_sidecar_not_written_when_enrichment_is_disabled(tmp_path):
    output = tmp_path / "output"
    output.mkdir()

    assert db_jsons.write_enrichment_sidecar(output, None) is None
    assert db_jsons.write_enrichment_sidecar(output, {"enabled": False, "status": "disabled"}) is None
    assert (
        db_jsons.write_enrichment_sidecar(output, {"enabled": True, "status": "unconfigured"}) is None
    )
    assert not (output / db_jsons.ENRICHMENT_NAME).exists()

    written = db_jsons.write_enrichment_sidecar(output, {"enabled": True, "status": "ok"})
    assert written is not None and written.name == "llm_enrichment.json"


def test_module_loads_from_a_different_working_directory(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    module = _load_module(
        BACKEND / "app" / "services" / "llm_enrichment.py", "llm_enrichment_other_cwd"
    )

    assert Path.cwd() == tmp_path
    assert module._default_model_path() == BACKEND / "models" / "enrichment.gguf"
    assert module._resolve_model_path(Path("models") / "custom.gguf") == (
        BACKEND / "models" / "custom.gguf"
    )

def test_module_top_level_imports_are_stdlib_only():
    """The module must stay stdlib-only at import time and never import ``app``."""
    import ast

    tree = ast.parse(Path(llm.__file__).read_text(encoding="utf-8"))
    top_level = set()
    for node in tree.body:                       # top-level statements only
        if isinstance(node, ast.Import):
            top_level.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and not node.level and node.module:
            top_level.add(node.module.split(".")[0])

    assert "app" not in top_level, "the module must not import from the app package"
    assert "llama_cpp" not in top_level, "the GGUF runtime is imported lazily, never eagerly"
    assert not top_level & {"requests", "httpx", "openai", "anthropic", "boto3", "urllib3"}, (
        "no cloud SDK / HTTP client may be imported"
    )


def test_backend_exception_falls_back_to_defaults():
    """A backend that raises must never break a build: defaults are returned."""
    pages = [{"page": 1, "text": "page one"}, {"page": 2, "text": "page two"}]
    snapshot = copy.deepcopy(pages)

    results, block = llm.assess_text_quality(
        pages, llm.EnrichmentConfig(), backend=_RaisingBackend()
    )
    assert pages == snapshot, "input pages must not be mutated"
    assert [entry["quality"] for entry in results] == ["ok", "ok"]
    assert block["status"] == "error" and block["checked"] == 2

    candidates = [_candidate("syn-0001")]
    with pytest.raises(llm.EnrichmentBlockedError) as excinfo:
        llm.filter_synonym_candidates(
            candidates, None, llm.EnrichmentConfig(), backend=_RaisingBackend()
        )
    assert excinfo.value.message == llm.BLOCKED_CANDIDATES_MESSAGE
    assert excinfo.value.failed_batches[0]["reasons"][0].startswith("backend_error:")
    assert "llm" not in candidates[0]


class _RaisingBackend:
    """Backend whose ``complete`` always raises (offline, no model)."""

    label = "boom"
    model = "boom.gguf"

    def complete(self, system, user, max_tokens):
        raise RuntimeError("backend exploded")


def test_unverified_verdict_covers_every_eligible_candidate():
    """No candidate is left blank, including one past ``max_candidates``."""
    candidates = [
        _candidate(f"syn-{index:04d}", term=f"term {index}", expansion=f"expansion {index}")
        for index in range(1, 4)
    ]
    filtered, report, backend = _run(candidates, _echo_handler(), batch_size=1, max_candidates=2)

    assert report.candidates_considered == 3
    assert len(backend.calls) == 2, "only max_candidates are ever sent to the model"
    assert [item["llm"]["verdict"] for item in filtered] == ["keep", "keep", "unverified"]
    assert filtered[2]["llm"]["reason"] == "GGUF did not return a verdict"
    assert filtered[2]["llm"]["backend"] == "fake"
    assert filtered[2]["status"] == "auto" and filtered[2]["needs_review"] is True


def test_unverified_is_advisory_and_never_removes_a_candidate():
    """Every eligible candidate survives, whatever the verdict."""
    candidates = [
        _candidate("syn-0001", term="term one", expansion="expansion one"),
        _candidate("syn-0002", term="term two", expansion="expansion two"),
    ]
    payload = json.dumps(
        {
            "results": [
                _verdict_item(
                    "syn-0001", "term one", "expansion one", keep=False, reason="not supported"
                )
            ]
        }
    )
    filtered, report, _ = _run(candidates, lambda *args: payload, max_drop_ratio=1.0)

    assert [item["id"] for item in filtered] == ["syn-0001", "syn-0002"]
    assert [item["llm"]["verdict"] for item in filtered] == ["drop", "unverified"]
    assert all(item["status"] == "auto" and item["needs_review"] is True for item in filtered)
    assert [item["id"] for item in report.dropped] == ["syn-0001"]


def test_local_backend_loads_cpu_only(tmp_path, monkeypatch):
    """The local backend must ask llama.cpp for CPU only (``n_gpu_layers=0``)."""
    model = tmp_path / "enrichment.gguf"
    model.write_bytes(b"GGUF")
    seen = {}

    class _RecordingLlama:
        def __init__(self, **kwargs):
            seen.update(kwargs)

    monkeypatch.setitem(sys.modules, "llama_cpp", types.SimpleNamespace(Llama=_RecordingLlama))
    backend = llm.LocalGGUFBackend(model, llm.MAX_CONTEXT_TOKENS, 2)

    assert backend._load() is True
    assert seen["n_gpu_layers"] == 0, "the GGUF backend is CPU only"
    assert seen["model_path"] == str(model)
    assert seen["n_ctx"] == llm.MAX_CONTEXT_TOKENS



