"""Offline tests for the local-LLM enrichment wiring.

Everything here is hermetic: a scripted in-process backend stands in for the
GGUF model (no llama.cpp, no model file, no network), the JSON generator is
stubbed, and only pytest's ``tmp_path`` is written to.
"""
from __future__ import annotations

import importlib.util
import json
import re
import sqlite3
import sys
from collections import Counter
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

from app.services import db_jsons, manifest_builder, synonym_miner
from app.services import llm_enrichment as llm

BACKEND = Path(__file__).resolve().parents[1]
REPO = BACKEND.parents[1]


class ScriptedBackend:
    """In-process backend: answers by prompt kind, records every call."""

    label = "fake"
    model = "fake-model.gguf"

    def __init__(self, handler=None):
        self.handler = handler or (lambda system, user, max_tokens: '{"results": []}')
        self.calls = []

    def complete(self, system, user, max_tokens):
        self.calls.append(user)
        return llm.Completion(status="ok", text=self.handler(system, user, max_tokens))


class RaisingBackend:
    """Backend that always raises, to prove the fallbacks hold."""

    label = "boom"
    model = "boom.gguf"

    def complete(self, system, user, max_tokens):
        raise RuntimeError("backend exploded")


def _candidate_blocks(user):
    """Return the ``(id, term, expands_to)`` triples of a candidate prompt."""
    blocks = []
    current = None
    for line in user.splitlines():
        if line.startswith("CANDIDATE "):
            current = {"id": line[len("CANDIDATE "):].strip(), "term": "", "expands_to": ""}
            blocks.append(current)
        elif current is not None and line.startswith("term: "):
            current["term"] = line[len("term: "):]
        elif current is not None and line.startswith("expands_to: "):
            current["expands_to"] = line[len("expands_to: "):]
    return blocks


def _both_kinds(system, user, max_tokens):
    """Answer every prompt kind with a valid payload (offline, no model)."""
    if "PAGE " in user:
        return '{"pages": []}'
    if "role_persona" in user:
        return json.dumps(
            {
                "role_persona": (
                    "You are an experienced licence assistant answering from the documents."
                ),
                "evidence_terms": ["licence"],
                "sample_questions": ["What does a licence mean?"],
            }
        )
    if "TERM 1:" in user:
        terms = re.findall(r"^TERM \d+: (.+)$", user, re.MULTILINE)
        return json.dumps(
            {"results": [{"term": term, "keep": True, "reason": "specific"} for term in terms]}
        )
    return json.dumps(
        {
            "results": [
                {
                    "id": block["id"],
                    "keep": True,
                    "reason": "the evidence supports the pair",
                    "term": block["term"],
                    "expands_to": block["expands_to"],
                }
                for block in _candidate_blocks(user)
            ]
        }
    )


def _chunk_db(tmp_path: Path) -> Path:
    """Create a tiny Room-v2-shaped database with two documents and three chunks."""
    database = tmp_path / "knowledge.db"
    connection = sqlite3.connect(database)
    connection.execute("CREATE TABLE documents (id TEXT PRIMARY KEY, name TEXT, page_count INTEGER)")
    connection.execute(
        "CREATE TABLE chunks (rowId INTEGER PRIMARY KEY, document_name TEXT, "
        "page_number INTEGER, content TEXT)"
    )
    connection.executemany(
        "INSERT INTO documents VALUES (?, ?, ?)",
        [("a", "alpha.pdf", 2), ("b", "beta.pdf", 1)],
    )
    connection.executemany(
        "INSERT INTO chunks VALUES (?, ?, ?, ?)",
        [
            (1, "alpha.pdf", 1, "The Board may grant a licence for development of building."),
            (2, "alpha.pdf", 2, "Section 12 requires an application for development of building."),
            (3, "beta.pdf", 1, "A licence means a permission granted by the Board."),
            (4, "beta.pdf", 1, "The Building Plan (BP) is approved by the Board."),
        ],
    )
    connection.commit()
    connection.close()
    return database


class _FakeGenerator(ModuleType):
    """Stand-in for ``build_db_jsons`` so no PyMuPDF work happens."""

    def __init__(self):
        super().__init__("fake_build_db_jsons")
        self.calls = []

    def generate(
        self,
        source_dir,
        output_dir,
        manifest_name,
        aliases_name,
        synonyms,
        body_term_evaluator=None,
    ):
        self.calls.append(list(synonyms))
        self.evaluator = body_term_evaluator
        manifest = Path(output_dir) / manifest_name
        aliases = Path(output_dir) / aliases_name
        manifest.write_text("[]", encoding="utf-8")
        # A realistic-enough aliases payload: the enrichment verdicts are patched
        # in by candidate id, exactly as the real generator's output is.
        aliases.write_text(
            json.dumps(
                {
                    "schema_version": 2,
                    "titles": {},
                    "bodyTerms": {},
                    "concepts": [],
                    "synonyms": [
                        {
                            "id": entry.get("id"),
                            "term": entry.get("term"),
                            "expands_to": entry.get("expands_to"),
                            "status": "auto",
                            "needs_review": True,
                        }
                        for entry in synonyms
                        if isinstance(entry, dict)
                    ],
                }
            ),
            encoding="utf-8",
        )
        return SimpleNamespace(
            manifest_path=manifest, aliases_path=aliases, document_count=2
        )


def _prepare(tmp_path: Path, monkeypatch):
    """Wire a stubbed generator + scripted backend; returns (database, source, out)."""
    database = _chunk_db(tmp_path)
    source = tmp_path / "source"
    source.mkdir()
    monkeypatch.setattr(db_jsons, "_module", _FakeGenerator())
    monkeypatch.setattr(llm, "_build_backend", lambda config: ScriptedBackend(_both_kinds))
    return database, source, tmp_path / "output"


def test_mining_result_exposes_sample_chunks(tmp_path):
    result = synonym_miner.mine(_chunk_db(tmp_path))

    assert result.sample_chunks, "the miner must expose representative chunks"
    assert {chunk["document"] for chunk in result.sample_chunks} == {"alpha.pdf", "beta.pdf"}
    for chunk in result.sample_chunks:
        assert {"chunk_id", "document", "page", "content"} <= set(chunk)
        assert isinstance(chunk["page"], int) and chunk["content"]


def _chunks(text: str, count: int = 4):
    """Return [count] identical single-line chunks carrying [text]."""
    return [
        {"rowId": index, "document_name": "a.pdf", "page_number": 1, "content": text}
        for index in range(1, count + 1)
    ]


def test_colon_label_value_pairs_are_not_cooccurrence_candidates(monkeypatch):
    """A pair the pack writes as ``A: B`` is a label and its value, not a synonym."""
    monkeypatch.setattr(
        synonym_miner, "_embed_terms", lambda terms: {term: [1.0] for term in terms}
    )

    found = {}
    synonym_miner._scan_cooccurrence(_chunks("Plan: Sanction"), found)
    assert found == {}, "a label/value colon form is never a co-occurrence candidate"

    found = {}
    synonym_miner._scan_cooccurrence(_chunks("Sanction : Plan"), found)
    assert found == {}, "the reversed colon form is rejected too"

    # The same two words in prose (no colon) are still mined as a pair.
    found = {}
    synonym_miner._scan_cooccurrence(
        _chunks("the plan and the sanction are decided together"), found
    )
    assert found, "a plain co-occurrence must still be mined"


def test_label_value_pairs_keeps_only_single_token_forms():
    assert synonym_miner._label_value_pairs("Plan: Sanction") == {("plan", "sanction")}
    assert synonym_miner._label_value_pairs("plan : sanction") == {("plan", "sanction")}
    # Multi-word sides are prose, not a label/value form.
    assert synonym_miner._label_value_pairs("Building Plan: Sanction") == set()
    assert synonym_miner._label_value_pairs("Plan: the sanction applies") == set()
    assert synonym_miner._label_value_pairs("no colon here") == set()


def test_generate_document_json_exposes_samples_and_writes_sidecar(tmp_path, monkeypatch):
    database, source, output = _prepare(tmp_path, monkeypatch)

    result = db_jsons.generate_document_json(
        source, output, knowledge_db=database, enrichment=llm.EnrichmentConfig()
    )

    mined = synonym_miner.mine(database)
    assert result.sample_chunks == mined.sample_chunks
    assert isinstance(result.enrichment, dict) and result.enrichment["enabled"] is True
    assert result.enrichment["status"] not in {"disabled", "unconfigured"}

    sidecar = output / db_jsons.ENRICHMENT_NAME
    assert sidecar.is_file(), "an active enrichment pass writes the audit sidecar"
    payload = json.loads(sidecar.read_text(encoding="utf-8"))
    assert "text" not in json.dumps(payload), "the sidecar must carry no extracted text"
    assert payload["backend"] == "fake"


def test_sidecar_written_only_when_enrichment_is_active(tmp_path, monkeypatch):
    database, source, _ = _prepare(tmp_path, monkeypatch)

    disabled_out = tmp_path / "disabled"
    disabled = db_jsons.generate_document_json(
        source, disabled_out, knowledge_db=database, enrichment=llm.EnrichmentConfig(enabled=False)
    )
    assert disabled.enrichment is None
    assert not (disabled_out / db_jsons.ENRICHMENT_NAME).exists()

    monkeypatch.setattr(
        llm, "to_audit_dict", lambda report: {"enabled": True, "status": "unconfigured"}
    )
    unconfigured_out = tmp_path / "unconfigured"
    unconfigured = db_jsons.generate_document_json(
        source, unconfigured_out, knowledge_db=database, enrichment=llm.EnrichmentConfig()
    )
    assert unconfigured.enrichment == {"enabled": True, "status": "unconfigured"}
    assert not (unconfigured_out / db_jsons.ENRICHMENT_NAME).exists()



def test_generate_document_json_resolves_settings_lazily(tmp_path, monkeypatch):
    """``enrichment=None`` must read the settings at call time, not at import time."""
    from app import config as app_config

    database, source, _ = _prepare(tmp_path, monkeypatch)

    monkeypatch.setattr(app_config, "settings", SimpleNamespace(enabled=False))
    off = db_jsons.generate_document_json(source, tmp_path / "off", knowledge_db=database)
    assert off.enrichment is None
    assert not (tmp_path / "off" / db_jsons.ENRICHMENT_NAME).exists()

    monkeypatch.setattr(app_config, "settings", SimpleNamespace(enabled=True))
    on = db_jsons.generate_document_json(source, tmp_path / "on", knowledge_db=database)
    assert on.enrichment is not None and on.enrichment["enabled"] is True
    assert (tmp_path / "on" / db_jsons.ENRICHMENT_NAME).is_file()


def test_generate_document_json_pauses_when_the_backend_raises(tmp_path, monkeypatch):
    """A backend that always raises is never guessed around: the job pauses."""
    database, source, output = _prepare(tmp_path, monkeypatch)
    monkeypatch.setattr(llm, "_build_backend", lambda config: RaisingBackend())

    with pytest.raises(db_jsons.EnrichmentBlocked) as excinfo:
        db_jsons.generate_document_json(
            source, output, knowledge_db=database, enrichment=llm.EnrichmentConfig()
        )

    assert excinfo.value.message == llm.BLOCKED_CANDIDATES_MESSAGE
    # The pack files were still written first, so the pause loses nothing.
    assert (output / db_jsons.ALIASES_NAME).is_file()
    assert (output / db_jsons.DOCUMENTS_NAME).is_file()
    # ... and the retry payload names exactly what could not be checked.
    payload = db_jsons.read_retry_payload(output)
    assert payload and payload["batches"], payload
    assert payload["batches"][0]["reasons"], payload["batches"][0]


def test_suggest_manifest_applies_grounded_suggestions_to_blank_fields_only():
    suggestions = {
        "persona": {"text": "Answer using the pack's own terms.", "grounded": True},
        "rules": {"text": "Quote every label exactly as written.", "grounded": True},
        "backend": "local",
        "model": "enrichment.gguf",
    }

    blank = manifest_builder.suggest_manifest({}, [], suggestions=suggestions)
    assert blank["role_persona"] == "Answer using the pack's own terms."
    assert blank["role_persona_source"] == "auto"
    assert blank["role_persona_needs_review"] is True
    assert blank["role_persona_evidence"]["llm"] == {
        "backend": "local",
        "model": "enrichment.gguf",
        "grounded": True,
    }
    assert blank["domain_rules"] == "Quote every label exactly as written."
    assert blank["domain_rules_source"] == "auto"
    assert blank["domain_rules_evidence"]["llm"]["model"] == "enrichment.gguf"

    creator = manifest_builder.suggest_manifest(
        {"role_persona": "Creator persona.", "domain_rules": "Creator rules."},
        [],
        suggestions=suggestions,
    )
    assert creator["role_persona"] == "Creator persona."
    assert creator["role_persona_source"] == "creator"
    assert creator["role_persona_needs_review"] is False
    assert "role_persona_evidence" not in creator
    assert creator["domain_rules"] == "Creator rules."
    assert creator["domain_rules_source"] == "creator"

    ungrounded = manifest_builder.suggest_manifest(
        {}, [], suggestions={"persona": {"text": "Invented wording.", "grounded": False}}
    )
    assert ungrounded["role_persona"] != "Invented wording."
    assert ungrounded["role_persona_source"] == "auto"
    assert ungrounded["role_persona"] == manifest_builder.AUTO_PERSONA_FALLBACK


# The role, body-term and candidate prompts are all answered by ``_both_kinds``.
_role_and_pack_kinds = _both_kinds


def test_inferred_role_persona_and_questions_reach_the_manifest(tmp_path, monkeypatch):
    """The portal path: the model names the role and the manifest carries it."""
    from app.workers import build_worker

    database, source, output = _prepare(tmp_path, monkeypatch)
    monkeypatch.setattr(llm, "_build_backend", lambda config: ScriptedBackend(_role_and_pack_kinds))
    generated = db_jsons.generate_document_json(
        source, output, knowledge_db=database, enrichment=llm.EnrichmentConfig()
    )

    suggestions, audit = build_worker._enrichment_suggestions(generated, llm.EnrichmentConfig())

    assert suggestions["persona"]["text"].startswith("You are an experienced licence assistant")
    assert suggestions["persona"]["grounded"] is True
    assert suggestions["primary_subject"] == "licence"
    assert suggestions["sample_questions"] == ["What does a licence mean?"]
    assert audit["role_reasons"] == [] and audit["persona_applied"] is True

    manifest = manifest_builder.suggest_manifest(
        {},
        [],
        titles=generated.titles,
        top_terms=generated.top_terms,
        citation_labels=generated.citation_labels,
        suggestions=suggestions,
    )
    assert manifest["role_persona"] == suggestions["persona"]["text"]
    assert manifest["role_persona_source"] == "auto"
    assert manifest["role_persona_needs_review"] is True
    assert manifest["role_persona_evidence"]["llm"]["backend"] == "fake"
    assert manifest["primary_subject"] == "licence"
    assert manifest["primary_subject_source"] == "auto"
    assert manifest["primary_subject_needs_review"] is True
    assert manifest["sample_questions"] == suggestions["sample_questions"]
    assert manifest["sample_questions_needs_review"] is True

    # A creator's own values always win over the inferred ones.
    creator = manifest_builder.suggest_manifest(
        {
            "role_persona": "Creator persona.",
            "primary_subject": "Creator subject",
            "sample_questions": ["Creator question?"],
        },
        [],
        titles=generated.titles,
        top_terms=generated.top_terms,
        citation_labels=generated.citation_labels,
        suggestions=suggestions,
    )
    assert creator["role_persona"] == "Creator persona."
    assert creator["role_persona_source"] == "creator"
    assert creator["role_persona_needs_review"] is False
    assert creator["primary_subject"] == "Creator subject"
    assert creator["primary_subject_source"] == "creator"
    assert creator["primary_subject_needs_review"] is False
    assert creator["sample_questions"] == ["Creator question?"]
    assert creator["sample_questions_source"] == "creator"
    assert creator["sample_questions_needs_review"] is False


def test_role_persona_pauses_when_the_model_is_unavailable(tmp_path, monkeypatch):
    """No usable model: the job pauses instead of shipping a generic persona."""
    from app.workers import build_worker

    database, source, output = _prepare(tmp_path, monkeypatch)
    monkeypatch.setattr(llm, "_build_backend", lambda config: None)
    generated = db_jsons.generate_document_json(
        source, output, knowledge_db=database, enrichment=llm.EnrichmentConfig()
    )

    with pytest.raises(db_jsons.EnrichmentBlocked) as excinfo:
        build_worker._enrichment_suggestions(generated, llm.EnrichmentConfig())

    assert excinfo.value.message == llm.LLM_LOAD_FAILED_MESSAGE
    assert excinfo.value.payload["persona_failed"] is True


def test_grounded_acronyms_only_when_the_document_writes_them():
    """A title's initials become an alias only when the text itself uses them."""
    generator = _load_by_path(BACKEND / "build_db_jsons.py", "build_db_jsons_acronyms")
    records = [
        {"filename": "a.pdf", "title": "Karnataka Town Planning", "pages": 1, "hash": "x"}
    ]
    counts = {"a.pdf": Counter({"planning": 3})}

    without = generator.build_aliases(
        records,
        counts,
        Counter({"planning": 1}),
        document_tokens={"a.pdf": {"planning"}},
    )
    assert without["titles"]["Karnataka Town Planning"] == ["Karnataka Town Planning"]

    with_text = generator.build_aliases(
        records,
        counts,
        Counter({"planning": 1}),
        document_tokens={"a.pdf": {"ktp", "planning"}},
    )
    assert with_text["titles"]["Karnataka Town Planning"] == ["Karnataka Town Planning", "KTP"]


def test_body_term_verdicts_are_recorded_without_removing_terms():
    """The verdict is written beside the terms; ``bodyTerms`` keeps every entry."""
    generator = _load_by_path(BACKEND / "build_db_jsons.py", "build_db_jsons_bodyterms")
    records = [{"filename": "a.pdf", "title": "Doc", "pages": 1, "hash": "x"}]
    counts = {"a.pdf": Counter({"development": 3, "building": 3})}

    payload = generator.build_aliases(
        records,
        counts,
        Counter({"development": 1, "building": 1}),
        body_term_evaluator=lambda title, terms: {
            terms[0]: {"verdict": "drop", "reason": "filler"}
        },
    )

    terms = payload["bodyTerms"]["Doc"]
    assert terms, payload["bodyTerms"]
    assert payload["bodyTermVerdicts"]["Doc"] == {
        terms[0]: {"verdict": "drop", "reason": "filler"}
    }
    # The term is still listed: a drop is advisory, never a deletion.
    assert terms[0] in payload["bodyTerms"]["Doc"]


def test_retry_failed_batches_merges_verdicts_and_clears_the_payload(tmp_path, monkeypatch):
    """The retry re-asks only what failed, patches it in, then clears the payload."""
    database, source, output = _prepare(tmp_path, monkeypatch)
    monkeypatch.setattr(llm, "_build_backend", lambda config: RaisingBackend())

    with pytest.raises(db_jsons.EnrichmentBlocked):
        db_jsons.generate_document_json(
            source, output, knowledge_db=database, enrichment=llm.EnrichmentConfig()
        )
    assert db_jsons.read_retry_payload(output) is not None

    # The second attempt answers, so the job can resume.
    monkeypatch.setattr(llm, "_build_backend", lambda config: ScriptedBackend(_both_kinds))
    result = db_jsons.retry_failed_batches(output, llm.EnrichmentConfig())

    assert result["status"] == "ok" and result["grounding"]
    aliases = json.loads((output / db_jsons.ALIASES_NAME).read_text(encoding="utf-8"))
    assert aliases["synonyms"], aliases
    assert all(entry["llm"]["verdict"] == "keep" for entry in aliases["synonyms"])
    assert all(entry["status"] == "auto" for entry in aliases["synonyms"])
    assert db_jsons.read_retry_payload(output) is None


def test_retry_failed_batches_stays_blocked_when_the_model_still_fails(tmp_path, monkeypatch):
    """A retry that fails again keeps the job paused with the same payload."""
    database, source, output = _prepare(tmp_path, monkeypatch)
    monkeypatch.setattr(llm, "_build_backend", lambda config: RaisingBackend())

    with pytest.raises(db_jsons.EnrichmentBlocked):
        db_jsons.generate_document_json(
            source, output, knowledge_db=database, enrichment=llm.EnrichmentConfig()
        )

    with pytest.raises(db_jsons.EnrichmentBlocked) as excinfo:
        db_jsons.retry_failed_batches(output, llm.EnrichmentConfig())

    assert excinfo.value.message == llm.BLOCKED_CANDIDATES_MESSAGE
    assert db_jsons.read_retry_payload(output) is not None


def _load_by_path(path: Path, name: str):
    """Import a standalone module by path (registered so dataclasses resolve)."""
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def test_rebuild_pack_enrichment_flags(monkeypatch):
    module = _load_by_path(REPO / "tools" / "knowledge_db" / "rebuild_pack.py", "rebuild_pack_under_test")

    base = ["--source-dir", "src", "--output-dir", "out"]
    assert module.parse_args(base).llm_enrich is None, "the default follows the environment"
    assert module.parse_args(base + ["--llm-enrich"]).llm_enrich is True
    assert module.parse_args(base + ["--no-llm-enrich"]).llm_enrich is False

    assert module.enrichment_config(llm, False).enabled is False
    assert module.enrichment_config(llm, True).enabled is True
    assert module.enrichment_config(None, True) is None
    assert module.ENRICHMENT_NAME not in module.PACK_FILES, "the sidecar is not a pack artefact"

    # With no flag the environment decides, and enrichment defaults to on.
    monkeypatch.setenv("ENABLE_LLM_ENRICHMENT", "true")
    assert module.enrichment_config(llm, None).enabled is True
    monkeypatch.setenv("ENABLE_LLM_ENRICHMENT", "false")
    assert module.enrichment_config(llm, None).enabled is False


def test_enrichment_sidecar_never_appears_in_output_files(tmp_path, monkeypatch):
    from app.workers import build_worker

    output = tmp_path / "output"
    output.mkdir()
    for name, payload in (
        ("manifest.json", "{}"),
        (db_jsons.ALIASES_NAME, "{}"),
        (db_jsons.DOCUMENTS_NAME, "[]"),
        (db_jsons.ENRICHMENT_NAME, "{}"),
    ):
        (output / name).write_text(payload, encoding="utf-8")
    (output / "knowledge.db").write_bytes(b"SQLite format 3\x00")

    monkeypatch.setattr(
        build_worker,
        "storage",
        SimpleNamespace(
            output_dir=lambda job_id: output,
            list_output_files=lambda job_id: sorted(output.iterdir()),
        ),
    )
    info = build_worker._build_output_info(
        "job-1", output / "manifest.json", str(output / "knowledge.db")
    )

    assert db_jsons.ENRICHMENT_NAME not in info["output_files"]
    assert "knowledge.db" in info["output_files"]
    assert "manifest.json" in info["output_files"]
