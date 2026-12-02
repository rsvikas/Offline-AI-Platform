"""Bridge between the job pipeline and ``build_db_jsons.py``.

A job build needs the same document metadata and alias table a manual run
produces, so this module loads ``creator-portal/backend/build_db_jsons.py`` by
path (it is a top-level script, not part of the ``app`` package) and calls its
:func:`generate` entry point — one implementation, two callers.

Two artefacts land in the job's ``output/`` directory:

* ``documents.json`` — one record per uploaded PDF (``filename``, ``title``,
  ``pages``, ``hash``). Deliberately *not* called ``manifest.json``: that file
  already holds the pack manifest the Android app reads, and overwriting it
  would break the staged APK build.
* ``aliases.json``   — ``titles`` (title + acronym), ``bodyTerms`` (the five most
  distinctive phrases per document), ``concepts`` (manual domain mappings) and
  ``synonyms`` (auto-mined candidates, every one ``status="auto"`` with
  ``needs_review=true`` until a creator approves it).

Both are staged into the APK's ``assets/`` during the (isolated) Android build
and can be reviewed/edited through ``/api/jobs/{job_id}/review`` before it runs.
"""
from __future__ import annotations

import importlib.util
import json
import logging
import re
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

#: ``creator-portal/backend`` — the folder holding ``build_db_jsons.py``.
BACKEND_DIR = Path(__file__).resolve().parents[2]
GENERATOR_PATH = BACKEND_DIR / "build_db_jsons.py"

#: Artefact names written into a job's ``output/`` directory.
ALIASES_NAME = "aliases.json"
DOCUMENTS_NAME = "documents.json"

#: Audit sidecar for the optional local LLM enrichment. Deliberately not a pack
#: artefact: it is never listed in ``output_files`` and never staged into the APK.
ENRICHMENT_NAME = "llm_enrichment.json"

#: Statuses a synonym candidate may carry in ``aliases.json``.
ALIAS_STATUSES = frozenset({"auto", "approved", "rejected", "dropped"})

#: The status a candidate gets when the local model asked to drop it and no
#: per-item override was given. It stays in the file (never deleted) but is
#: excluded from everything that counts as approved.
STATUS_DROPPED = "dropped"
STATUS_APPROVED = "approved"
STATUS_AUTO = "auto"

#: The verdict the local model records when the evidence does not support a pair.
LLM_DROP_VERDICT = "drop"

#: Keys that exist only in a review *request* (never persisted in the pack files).
REQUEST_ONLY_KEYS = ("override_drop", "override_reason")

#: Additive ``aliases.json`` key: the pairs the AI dropped, so a rebuild does not
#: re-create them. Ignored by the Android app.
DROPPED_KEY = "dropped"

#: Reason recorded for a dropped item when the verdict carries none.
DEFAULT_DROP_REASON = "dropped by AI"

#: How many chunks an evidence re-extraction looks at, and how wide a snippet is.
MAX_EVIDENCE = 3
SNIPPET_CHARS = 160

#: Schema versions this validator accepts (1 = legacy tables, 2 = + synonyms).
SUPPORTED_SCHEMA_VERSIONS = frozenset({1, 2})

_module = None


@dataclass
class DocumentJsonResult:
    """What :func:`generate_document_json` wrote, plus what it mined."""

    documents_path: Path
    aliases_path: Path
    document_count: int
    synonym_count: int = 0
    auto_synonym_count: int = 0
    titles: List[str] = field(default_factory=list)
    top_terms: List[str] = field(default_factory=list)
    citation_labels: Dict[str, int] = field(default_factory=dict)
    #: Representative chunks from the built database (grounding / quality check).
    sample_chunks: List[Dict[str, Any]] = field(default_factory=list)
    #: Secret-free audit of the optional local LLM enrichment (or ``None``).
    enrichment: Optional[Dict[str, Any]] = None


def _generator():
    """Import ``build_db_jsons.py`` once and cache the module."""
    global _module
    if _module is None:
        spec = importlib.util.spec_from_file_location(
            "creator_portal_build_db_jsons", GENERATOR_PATH
        )
        if spec is None or spec.loader is None:
            raise RuntimeError(f"Could not load the JSON generator at {GENERATOR_PATH}.")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _module = module
    return _module


def _mine_synonyms(knowledge_db: Path):
    """Mine synonym candidates from the built database, or ``None`` when unavailable."""
    try:
        from app.services import synonym_miner
    except ImportError:  # pragma: no cover - only when imported outside the package
        from . import synonym_miner  # type: ignore[no-redef]
    try:
        return synonym_miner.mine(Path(knowledge_db))
    except Exception as exc:  # noqa: BLE001 - mining must never fail a build
        logger.warning("Synonym mining failed for %s: %s", knowledge_db, exc)
        return None


_enrichment = None


def _enrichment_module():
    """Import ``app/services/llm_enrichment.py`` once and cache the module."""
    global _enrichment
    if _enrichment is None:
        try:
            from app.services import llm_enrichment
        except ImportError:  # pragma: no cover - only when imported outside the package
            from . import llm_enrichment  # type: ignore[no-redef]

        _enrichment = llm_enrichment
    return _enrichment


def _resolve_enrichment_config():
    """Build the enrichment config from settings *at call time* (never at import)."""
    module = _enrichment_module()
    try:
        from app import config as app_config
    except ImportError:  # pragma: no cover - imported outside the app package
        return module.EnrichmentConfig.from_settings(None)
    return module.EnrichmentConfig.from_settings(getattr(app_config, "settings", None))


def _quality_pages(mined) -> List[Dict[str, Any]]:
    """Turn the mined sample chunks into page records for the quality check."""
    pages: List[Dict[str, Any]] = []
    for chunk in getattr(mined, "sample_chunks", None) or ():
        if not isinstance(chunk, dict):
            continue
        pages.append({"page": chunk.get("page", 0), "text": chunk.get("content", "")})
    return pages


#: Retry payload written when the local model cannot check the pack. Deliberately
#: not a pack artefact: never listed in ``output_files``, never staged into the APK.
RETRY_NAME = "llm_retry.json"


class EnrichmentBlocked(RuntimeError):
    """Raised when the local model could not check the pack and the job must pause.

    Carries the message shown to the creator plus everything a retry needs, so the
    API can resume without redoing the whole build.
    """

    def __init__(self, message: str, payload: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(message)
        self.message = message
        self.payload = dict(payload or {})


def _retry_payload(blocked: Any, mined: Any) -> Dict[str, Any]:
    """Describe what failed and what a retry needs, for ``output/llm_retry.json``."""
    return {
        "message": blocked.message,
        "persona_failed": bool(getattr(blocked, "persona_failed", False)),
        "batches": list(getattr(blocked, "failed_batches", ()) or ()),
        "verdicts": dict(getattr(blocked, "verdicts", {}) or {}),
        "body_terms": dict(getattr(blocked, "body_terms", {}) or {}),
        "grounding": {
            "titles": list(mined.titles),
            "top_terms": list(mined.top_terms),
            "citation_labels": dict(mined.citation_labels),
            "sample_chunks": list(mined.sample_chunks),
        },
    }


def write_retry_payload(
    output_dir: Path, payload: Optional[Dict[str, Any]]
) -> Optional[Path]:
    """Write ``output/llm_retry.json``, or remove it when ``payload`` is falsy."""
    path = Path(output_dir) / RETRY_NAME
    if not payload:
        try:
            path.unlink()
        except OSError:
            pass
        return None
    try:
        path.write_text(
            json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
    except OSError as exc:
        logger.warning("Could not write %s: %s", path, exc)
        return None
    logger.info("Wrote %s (LLM retry payload).", path)
    return path


def read_retry_payload(output_dir: Path) -> Optional[Dict[str, Any]]:
    """Read ``output/llm_retry.json`` (``None`` when absent or unusable)."""
    path = Path(output_dir) / RETRY_NAME
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("Could not read %s: %s", path, exc)
        return None
    return payload if isinstance(payload, dict) else None


def _run_enrichment(
    mined, config, output_dir: Path
) -> "tuple[List[Dict[str, Any]], Optional[Dict[str, Any]]]":
    """Filter candidates + check page quality locally.

    Returns the candidates to write and a secret-free audit dict, or ``None`` when
    enrichment did not run. A failure the model could not resolve after every retry
    raises :class:`EnrichmentBlocked` (after writing the retry payload), so the job
    pauses instead of guessing; every other failure only logs a WARNING.
    """
    module = _enrichment_module()
    candidates = list(mined.candidates)
    if config is None or not config.enabled:
        return candidates, None

    report = None
    try:
        candidates, report = module.filter_synonym_candidates(candidates, mined, config)
    except module.EnrichmentBlockedError as exc:
        payload = _retry_payload(exc, mined)
        write_retry_payload(output_dir, payload)
        logger.warning("LLM candidate check blocked: %s", exc.message)
        raise EnrichmentBlocked(exc.message, payload) from exc
    except Exception as exc:  # noqa: BLE001 - enrichment must never fail a build
        logger.warning(
            "LLM candidate filtering failed (%s); using the mined candidates unchanged.", exc
        )
        report = module.EnrichmentReport(
            enabled=True,
            status="error",
            backend="local",
            notes=["candidate filtering failed"],
        )

    try:
        _, quality = module.assess_text_quality(_quality_pages(mined), config)
        report.quality = quality
    except Exception as exc:  # noqa: BLE001 - the quality check is optional
        logger.warning("LLM page-quality check failed (%s); skipping it.", exc)

    return candidates, module.to_audit_dict(report)


def write_enrichment_sidecar(
    output_dir: Path, audit: Optional[Dict[str, Any]]
) -> Optional[Path]:
    """Write ``output/llm_enrichment.json`` only when enrichment actually ran.

    Never written for a disabled or unconfigured backend, never listed in
    ``output_files`` and never staged into the APK. The payload comes from
    ``llm_enrichment.to_audit_dict`` (flags/counts only, no extracted text).
    """
    if not isinstance(audit, dict) or not audit.get("enabled"):
        return None
    if str(audit.get("status", "")).strip().lower() in {"disabled", "unconfigured"}:
        return None
    path = Path(output_dir) / ENRICHMENT_NAME
    try:
        path.write_text(json.dumps(audit, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    except OSError as exc:
        logger.warning("Could not write %s: %s", path, exc)
        return None
    logger.info("Wrote %s (local LLM enrichment audit).", path)
    return path


def update_enrichment_sidecar(
    output_dir: Path, audit: Optional[Dict[str, Any]]
) -> Optional[Path]:
    """Merge persona/rules flags into an existing sidecar (never creates one)."""
    if not isinstance(audit, dict):
        return None
    path = Path(output_dir) / ENRICHMENT_NAME
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        logger.warning("Could not read %s: %s", path, exc)
        return None
    if not isinstance(payload, dict):
        return None
    payload["persona_applied"] = bool(audit.get("persona_applied"))
    payload["rules_applied"] = bool(audit.get("rules_applied"))
    return write_enrichment_sidecar(output_dir, payload)


def generate_document_json(
    source_dir: Path,
    output_dir: Path,
    knowledge_db: Optional[Path] = None,
    synonyms: Optional[List[Dict[str, Any]]] = None,
    enrichment=None,
) -> DocumentJsonResult:
    """Generate ``documents.json`` + ``aliases.json`` for one job.

    ``source_dir`` is the job's uploaded-files folder, ``output_dir`` its
    ``output/`` directory. ``knowledge_db`` is the database just built for the
    pack: when given (and ``synonyms`` is not), candidates are mined from its
    chunks, so every candidate cites a real chunk id. PyMuPDF and the embedding
    model stay optional - without them only the text-pattern detectors run, but
    both files are still written.

    ``enrichment`` is an optional ``llm_enrichment.EnrichmentConfig``. When it is
    ``None`` the config is read from ``app.config.settings`` lazily (at call
    time, so tests can swap the settings object). When enabled, mined candidates
    are verified against their evidence and the sampled pages get a quality flag;
    both steps run inside ``try/except`` blocks that only log a WARNING, and the
    secret-free audit lands in ``output/llm_enrichment.json`` (never in
    ``documents.json``, never in ``output_files`` and never in the APK).
    """
    output = Path(output_dir)
    output.mkdir(parents=True, exist_ok=True)

    config = enrichment if enrichment is not None else _resolve_enrichment_config()

    mined = None
    enrichment_audit: Optional[Dict[str, Any]] = None
    if synonyms is None and knowledge_db is not None:
        mined = _mine_synonyms(Path(knowledge_db))
        synonyms = mined.candidates if mined is not None else []

    # 0. The previous run's drop blocklist: a pair the AI dropped (and a creator
    #    did not override) must never be re-created by a rebuild of the same job.
    previous_aliases = _read_aliases(output / ALIASES_NAME)
    blocklist = dropped_pairs(previous_aliases)
    blocked_count = 0
    if blocklist:
        synonyms, blocked_count = filter_blocked_candidates(synonyms, blocklist)
        if blocked_count:
            logger.info(
                "Skipped %d candidate(s) already dropped for this job.", blocked_count
            )

    # 1. Write the pack files first. They are the non-destructive baseline, so a
    #    paused model check never leaves the job without a usable aliases.json.
    evaluator = None
    if mined is not None and config is not None and config.enabled:
        evaluator = _body_term_evaluator(config)
    result = _generator().generate(
        Path(source_dir),
        output,
        manifest_name=DOCUMENTS_NAME,
        aliases_name=ALIASES_NAME,
        synonyms=synonyms or (),
        body_term_evaluator=evaluator,
    )
    if blocklist:
        # Additive key: kept so the next rebuild stays clean too.
        written = _read_aliases(result.aliases_path)
        if written is not None and DROPPED_KEY not in written:
            written[DROPPED_KEY] = blocklist
            _write_aliases(result.aliases_path, written)

    # 2. Then verify the mined candidates with the model and add the verdicts to the
    #    file that was just written. An entry is never removed, only annotated.
    if mined is not None:
        candidates, enrichment_audit = _run_enrichment(mined, config, output)
        _apply_candidate_verdicts(result.aliases_path, candidates)
        write_enrichment_sidecar(output, enrichment_audit)
    auto_count = sum(
        1 for entry in (synonyms or ()) if str(entry.get("status", "auto")).lower() == "auto"
    )
    logger.info(
        "Generated %s and %s for %d document(s) in %s (%d synonym candidate(s), %d auto).",
        result.manifest_path.name,
        result.aliases_path.name,
        result.document_count,
        output,
        len(synonyms or ()),
        auto_count,
    )
    if enrichment_audit:
        logger.info(
            "Local LLM enrichment: backend=%s model=%s status=%s kept=%s dropped=%s quality=%s.",
            enrichment_audit.get("backend"),
            enrichment_audit.get("model"),
            enrichment_audit.get("status"),
            enrichment_audit.get("kept"),
            len(enrichment_audit.get("dropped") or ()),
            (enrichment_audit.get("quality") or {}).get("status"),
        )
    return DocumentJsonResult(
        documents_path=result.manifest_path,
        aliases_path=result.aliases_path,
        document_count=result.document_count,
        synonym_count=len(synonyms or ()),
        auto_synonym_count=auto_count,
        titles=list(mined.titles) if mined else [],
        top_terms=list(mined.top_terms) if mined else [],
        citation_labels=dict(mined.citation_labels) if mined else {},
        sample_chunks=list(mined.sample_chunks) if mined else [],
        enrichment=enrichment_audit,
    )


def _body_term_evaluator(config):
    """Return the callback that has the local model judge a document's body terms."""
    module = _enrichment_module()

    def _evaluate(title: str, terms: List[str]) -> Dict[str, Dict[str, Any]]:
        return module.evaluate_body_terms(terms, config, title=title)

    return _evaluate


def _read_aliases(path: Path) -> Optional[Dict[str, Any]]:
    """Read ``aliases.json``, returning ``None`` when it is missing or unusable."""
    try:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("Could not read %s: %s", path, exc)
        return None
    return payload if isinstance(payload, dict) else None


def _write_aliases(path: Path, payload: Dict[str, Any]) -> None:
    """Write ``aliases.json`` back in the exact format ``build_db_jsons`` uses."""
    Path(path).write_text(
        json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )


def _apply_candidate_verdicts(aliases_path: Path, candidates: Any) -> int:
    """Copy each candidate's advisory ``llm`` block into the written ``aliases.json``.

    Matching is by the candidate id the miner assigned, which ``merge_synonyms``
    copies through, so the pack file keeps its own ordering and every entry stays
    exactly where it was - only the verdict is added. Returns how many entries were
    annotated.
    """
    verdicts = {
        str(candidate.get("id")): candidate["llm"]
        for candidate in candidates or ()
        if isinstance(candidate, dict) and isinstance(candidate.get("llm"), dict)
    }
    if not verdicts:
        return 0
    payload = _read_aliases(aliases_path)
    if payload is None or not isinstance(payload.get("synonyms"), list):
        return 0
    applied = 0
    for entry in payload["synonyms"]:
        if not isinstance(entry, dict):
            continue
        verdict = verdicts.get(str(entry.get("id")))
        if verdict is not None:
            entry["llm"] = verdict
            applied += 1
    if applied:
        _write_aliases(aliases_path, payload)
    return applied


def _apply_body_term_verdicts(output_dir: Path, title: str, verdicts: Any) -> int:
    """Add body-term verdicts to the ``bodyTermVerdicts`` block (terms stay put)."""
    if not isinstance(verdicts, dict) or not verdicts:
        return 0
    path = Path(output_dir) / ALIASES_NAME
    payload = _read_aliases(path)
    if payload is None:
        return 0
    block = payload.get("bodyTermVerdicts")
    if not isinstance(block, dict):
        block = {}
    # ``build_aliases`` keys by title, disambiguating a duplicate title as
    # "title [filename]"; both spellings are matched here.
    keys = [key for key in block if key == title or key.startswith(f"{title} [")]
    for key in keys or [title]:
        existing = block.get(key)
        block[key] = {**(existing if isinstance(existing, dict) else {}), **verdicts}
    payload["bodyTermVerdicts"] = block
    _write_aliases(path, payload)
    return len(verdicts)


def retry_failed_batches(output_dir: Path, config) -> Dict[str, Any]:
    """Re-run only what the model could not check, then merge it into the pack.

    Reads ``output/llm_retry.json`` (written when the job paused), re-asks the model
    for exactly the failed batches / body terms / persona, patches the verdicts into
    ``aliases.json`` and clears the payload. Raises :class:`EnrichmentBlocked` again
    when the retry fails, so the job stays paused with the same message.
    """
    module = _enrichment_module()
    output = Path(output_dir)
    payload = read_retry_payload(output)
    if payload is None:
        raise EnrichmentBlocked("Nothing to retry: no llm_retry.json was found.", {})

    grounding = payload.get("grounding") or {}
    verdicts: Dict[str, Any] = dict(payload.get("verdicts") or {})

    failed: List[Dict[str, Any]] = []
    for batch in payload.get("batches") or ():
        for candidate in (batch or {}).get("candidates") or ():
            if isinstance(candidate, dict):
                failed.append(candidate)

    if failed:
        try:
            filtered, report = module.filter_synonym_candidates(failed, grounding, config)
        except module.EnrichmentBlockedError as exc:
            raise EnrichmentBlocked(exc.message, payload) from exc
        for candidate in filtered:
            if isinstance(candidate.get("llm"), dict):
                verdicts[str(candidate.get("id"))] = candidate["llm"]
        write_enrichment_sidecar(output, module.to_audit_dict(report))

    if payload.get("body_terms"):
        evaluator = _body_term_evaluator(config)
        for title, terms in (payload.get("body_terms") or {}).items():
            try:
                body = evaluator(title, list(terms))
            except module.EnrichmentBlockedError as exc:
                raise EnrichmentBlocked(exc.message, payload) from exc
            _apply_body_term_verdicts(output, title, body)

    persona = None
    questions: List[str] = []
    if payload.get("persona_failed"):
        try:
            drafted, questions, _ = module.draft_role_persona(grounding, config)
        except module.EnrichmentBlockedError as exc:
            raise EnrichmentBlocked(exc.message, payload) from exc
        persona, _rules, validation = module.suggest_persona_and_rules(
            drafted, None, grounding, config
        )
        if not validation.get("persona_applied"):
            persona = None

    _apply_candidate_verdicts(
        output / ALIASES_NAME,
        [{"id": cid, "llm": block} for cid, block in verdicts.items()],
    )
    write_retry_payload(output, None)
    return {
        "status": "ok",
        "verdicts": verdicts,
        "persona": persona,
        "questions": questions,
        # Handed back so the caller can refresh the manifest without re-mining.
        "grounding": grounding,
    }


def validate_manifest(payload: Any) -> Dict[str, Any]:
    """Return ``payload`` when it is a usable pack manifest, else raise ``ValueError``."""
    if not isinstance(payload, dict) or not payload:
        raise ValueError("manifest.json must be a non-empty JSON object.")
    return payload


def _validate_synonym(entry: Any, index: int) -> None:
    """Raise ``ValueError`` when one synonym entry is not review-safe."""
    label = f"synonyms[{index}]"
    if not isinstance(entry, dict):
        raise ValueError(f"aliases.json {label} must be an object.")
    term = entry.get("term")
    if not isinstance(term, str) or not term.strip():
        raise ValueError(f"aliases.json {label}.term must be a non-empty string.")
    expansions = entry.get("expands_to")
    if not isinstance(expansions, list) or not expansions:
        raise ValueError(f"aliases.json {label}.expands_to must be a non-empty array.")
    for expansion in expansions:
        if not isinstance(expansion, str) or not expansion.strip():
            raise ValueError(f"aliases.json {label}.expands_to must hold non-empty strings.")
    status = entry.get("status", "auto")
    if not isinstance(status, str) or status.strip().lower() not in ALIAS_STATUSES:
        raise ValueError(
            f"aliases.json {label}.status must be one of {sorted(ALIAS_STATUSES)}."
        )
    if "needs_review" in entry and not isinstance(entry["needs_review"], bool):
        raise ValueError(f"aliases.json {label}.needs_review must be a boolean.")
    # Additive per-item flags (optional, default False) - same convention as
    # ``needs_review``. Old files without them stay valid.
    for flag in ("edited", "evidence_lost"):
        if flag in entry and not isinstance(entry[flag], bool):
            raise ValueError(f"aliases.json {label}.{flag} must be a boolean.")
    evidence = entry.get("evidence", [])
    if not isinstance(evidence, list):
        raise ValueError(f"aliases.json {label}.evidence must be an array.")
    for position, item in enumerate(evidence):
        if not isinstance(item, dict):
            raise ValueError(f"aliases.json {label}.evidence[{position}] must be an object.")


def validate_aliases(payload: Any) -> Dict[str, Any]:
    """Return ``payload`` when it is a usable aliases table, else raise ``ValueError``.

    Accepts schema version 1 (legacy ``titles`` / ``bodyTerms`` / ``concepts``)
    and version 2 (adds the ``synonyms`` candidate table). Every synonym entry
    must carry a supported ``status``, a boolean ``needs_review`` and an
    ``evidence`` array, so an edited file can never drop the review trail.
    """
    if not isinstance(payload, dict) or not payload:
        raise ValueError("aliases.json must be a non-empty JSON object.")
    for key in ("titles", "bodyTerms"):
        if not isinstance(payload.get(key), dict):
            raise ValueError(f"aliases.json needs a '{key}' object.")
    if not isinstance(payload.get("concepts"), list):
        raise ValueError("aliases.json needs a 'concepts' array.")

    version = payload.get("schema_version", 1)
    if version not in SUPPORTED_SCHEMA_VERSIONS:
        raise ValueError(
            f"aliases.json schema_version {version!r} is not supported "
            f"(expected one of {sorted(SUPPORTED_SCHEMA_VERSIONS)})."
        )

    synonyms = payload.get("synonyms", [])
    if not isinstance(synonyms, list):
        raise ValueError("aliases.json 'synonyms' must be an array.")
    for index, entry in enumerate(synonyms):
        _validate_synonym(entry, index)

    # Additive (optional) blocklist of pairs the AI dropped, so a rebuild does
    # not re-create them. Ignored by the Android app; absent in older files.
    dropped = payload.get(DROPPED_KEY, [])
    if not isinstance(dropped, list):
        raise ValueError("aliases.json 'dropped' must be an array.")
    for index, item in enumerate(dropped):
        if not isinstance(item, dict):
            raise ValueError(f"aliases.json dropped[{index}] must be an object.")
        if not isinstance(item.get("term"), str) or not item["term"].strip():
            raise ValueError(f"aliases.json dropped[{index}].term must be a non-empty string.")
    return payload


# ---------------------------------------------------------------------------
# Review mapping, drop semantics and evidence preservation
# ---------------------------------------------------------------------------
#: Field mapping shown as four separate Review lines (Tab 2 -> manifest).
REVIEW_FIELD_KEYS = (
    ("app_name", "display_name"),
    ("role_subject", "primary_subject"),
    ("answer_style", "role_persona_style"),
    ("rules", "domain_rules"),
)

_builder = None


def _text(value: Any) -> str:
    """Return a stripped string (``""`` for anything unusable)."""
    if value is None:
        return ""
    return str(value).strip()


def _pair_key(term: Any, expansions: Any) -> Tuple[str, str]:
    """Return the lower-cased ``(term, first expansion)`` identity of an item."""
    first = ""
    if isinstance(expansions, (list, tuple)):
        for item in expansions:
            if _text(item):
                first = _text(item)
                break
    elif _text(expansions):
        first = _text(expansions)
    return (_text(term).lower(), first.lower())


def _entry_expansions(entry: Dict[str, Any]) -> List[str]:
    """Return an entry's expansions as a clean list of strings."""
    raw = entry.get("expands_to")
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, (list, tuple)):
        return []
    return [_text(item) for item in raw if _text(item)]


def _llm_verdict(entry: Dict[str, Any]) -> str:
    """Return the local model's advisory verdict for one item (``""`` if none)."""
    block = entry.get("llm")
    if not isinstance(block, dict):
        return ""
    return _text(block.get("verdict")).lower()


def _llm_reason(entry: Dict[str, Any]) -> str:
    """Return the local model's reason for one item (``""`` if none)."""
    block = entry.get("llm")
    if not isinstance(block, dict):
        return ""
    return _text(block.get("reason"))


def _has_override(entry: Dict[str, Any]) -> bool:
    """True when the creator explicitly kept an item the model asked to drop."""
    return entry.get("override_drop") is True and bool(_text(entry.get("override_reason")))


def _manifest_builder():
    """Import ``app/services/manifest_builder.py`` once and cache the module."""
    global _builder
    if _builder is None:
        try:
            from app.services import manifest_builder
        except ImportError:  # pragma: no cover - imported outside the app package
            from . import manifest_builder  # type: ignore[no-redef]

        _builder = manifest_builder
    return _builder


def _needs_cleanup(text: str) -> bool:
    """True when ``text`` still carries the shape the portal normalises away.

    Only shape is checked (a run of dots, a lower-case start, a missing final
    stop, the portal's own helper copy) so an already-clean value - including a
    deterministic default - is never re-split or re-worded.
    """
    value = _text(text)
    if not value:
        return False
    if re.search(r"\.{2,}", value):
        return True
    if value[:1].islower():
        return True
    if not value.endswith((".", "!", "?")):
        return True
    return any(
        suffix.lower() in value.lower()
        for suffix in _manifest_builder().LEAKED_HELPER_SUFFIXES
    )


def creator_subject(manifest: Any) -> str:
    """Return the subject only when the creator supplied it (never the default)."""
    doc = manifest if isinstance(manifest, dict) else {}
    subject = _text(doc.get("primary_subject"))
    if not subject:
        return ""
    if _text(doc.get("primary_subject_source")).lower() == "creator":
        return subject
    if subject == _manifest_builder().DEFAULT_PRIMARY_SUBJECT:
        return ""
    return subject


def apply_manifest_mapping(manifest: Any, previous: Any = None) -> Dict[str, Any]:
    """Normalise the four creator fields and re-compose ``role_persona``.

    Mapping: App Name -> ``display_name``, Role -> ``primary_subject``, Style ->
    ``role_persona_style`` (the style part) and Rules -> ``domain_rules``. The
    final persona is ``"You are a {primary_subject}. {answer_style_clean}"`` when
    both are present, ``"You are a {primary_subject}."`` when only the subject is,
    and the style alone only when there is no subject at all.
    """
    doc = manifest if isinstance(manifest, dict) else {}
    before = previous if isinstance(previous, dict) else {}
    builder = _manifest_builder()

    style = _text(doc.get("role_persona_style"))
    if style and _needs_cleanup(style):
        style = builder.normalise_answer_style(style)
        doc["role_persona_style"] = style

    subject = creator_subject(doc)
    subject_changed = subject != creator_subject(before)
    current = _text(doc.get("role_persona"))
    if style or subject_changed or not current:
        composed = builder.compose_role_persona(subject, style)
        if composed:
            doc["role_persona"] = composed

    rules = _text(doc.get("domain_rules"))
    if rules and _needs_cleanup(rules):
        doc["domain_rules"] = builder.normalise_domain_rules(rules)
    return doc


def _effective_status(entry: Dict[str, Any]) -> str:
    """Return the status an item really has once the model's drop is respected."""
    stored = _text(entry.get("status")).lower() or STATUS_AUTO
    if _llm_verdict(entry) == LLM_DROP_VERDICT and not _has_override(entry):
        # A drop is never auto-approved, whatever the stored status says.
        return STATUS_DROPPED
    return stored


def _evidence_snippet(evidence: Any) -> str:
    """Return the first evidence snippet of an item (``""`` when there is none)."""
    if not isinstance(evidence, (list, tuple)):
        return ""
    for item in evidence:
        if isinstance(item, dict) and _text(item.get("snippet")):
            return _text(item.get("snippet"))
    return ""


def _review_item(
    kind: str,
    term: str,
    expansions: Any,
    entry: Dict[str, Any],
    index: int = 0,
    document: str = "",
) -> Dict[str, Any]:
    """Describe one reviewable item (synonym, body term, title or concept)."""
    evidence = entry.get("evidence")
    status = _effective_status(entry)
    listed = _entry_expansions(entry)
    if not listed and isinstance(expansions, list):
        listed = [_text(item) for item in expansions if _text(item)]
    return {
        "kind": kind,
        "index": index,
        "document": document,
        "term": term,
        "expands_to": listed,
        "status": status,
        "needs_review": bool(entry.get("needs_review", status == STATUS_AUTO)),
        "edited": entry.get("edited") is True,
        "evidence": list(evidence) if isinstance(evidence, list) else [],
        "evidence_lost": bool(entry.get("evidence_lost")),
        "llm": dict(entry["llm"]) if isinstance(entry.get("llm"), dict) else {},
        "reason": _llm_reason(entry),
        "evidence_snippet": _evidence_snippet(evidence),
    }


def review_items(aliases: Any) -> List[Dict[str, Any]]:
    """Return every reviewable item of an ``aliases.json`` payload.

    Covers all four tables - ``synonyms``, ``bodyTerms`` (with its advisory
    ``bodyTermVerdicts``), ``titles`` and ``concepts`` - so a model drop is
    respected everywhere and not only for synonyms.
    """
    payload = aliases if isinstance(aliases, dict) else {}
    items: List[Dict[str, Any]] = []

    for index, entry in enumerate(payload.get("synonyms") or []):
        if isinstance(entry, dict):
            items.append(
                _review_item("synonym", _text(entry.get("term")), None, entry, index)
            )

    verdicts = payload.get("bodyTermVerdicts")
    verdicts = verdicts if isinstance(verdicts, dict) else {}
    body_terms = payload.get("bodyTerms")
    for document, terms in (body_terms.items() if isinstance(body_terms, dict) else ()):
        block = verdicts.get(document)
        block = block if isinstance(block, dict) else {}
        for index, term in enumerate(terms if isinstance(terms, list) else []):
            # ``bodyTermVerdicts`` stores the same block shape as ``llm``, so it is
            # wrapped the same way and the drop rules apply identically.
            block_entry = block.get(term)
            entry = {
                "llm": dict(block_entry) if isinstance(block_entry, dict) else {},
                "status": STATUS_AUTO,
                "needs_review": True,
            }
            items.append(
                _review_item("body_term", _text(term), None, entry, index, _text(document))
            )

    titles = payload.get("titles")
    for document, aliases_list in (titles.items() if isinstance(titles, dict) else ()):
        entry = {"status": STATUS_AUTO, "needs_review": True}
        listed = aliases_list if isinstance(aliases_list, list) else []
        items.append(_review_item("title", _text(document), listed, entry))

    for index, concept in enumerate(payload.get("concepts") or []):
        if isinstance(concept, dict):
            items.append(
                _review_item("concept", _text(concept.get("term")), None, concept, index)
            )
    return items


def build_review_summary(manifest: Any, aliases: Any) -> Dict[str, Any]:
    """Return the four Review lines plus kept/dropped counts and the drop list.

    ``primary_subject`` is always one of the four lines, so the Review screen can
    never hide the Role/Subject behind the composed persona sentence.
    """
    doc = manifest if isinstance(manifest, dict) else {}
    lines = {name: _text(doc.get(key)) for name, key in REVIEW_FIELD_KEYS}
    items = review_items(aliases)
    dropped = [item for item in items if item["status"] == STATUS_DROPPED]
    return {
        "app_name": lines["app_name"],
        "role_subject": lines["role_subject"],
        "answer_style": lines["answer_style"],
        "rules": lines["rules"],
        "role_persona": _text(doc.get("role_persona")),
        "counts": {
            "total": len(items),
            "kept": len(items) - len(dropped),
            "dropped": len(dropped),
        },
        "dropped_items": dropped,
    }


def dropped_pairs(aliases: Any) -> List[Dict[str, Any]]:
    """Return the persisted drop blocklist of an ``aliases.json`` payload."""
    payload = aliases if isinstance(aliases, dict) else {}
    raw = payload.get(DROPPED_KEY)
    pairs: List[Dict[str, Any]] = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        term = _text(item.get("term"))
        if term:
            pairs.append(
                {
                    "term": term,
                    "expands_to": _entry_expansions(item),
                    "reason": _text(item.get("reason")),
                }
            )
    return pairs


def filter_blocked_candidates(candidates: Any, blocklist: Any) -> Tuple[List[Any], int]:
    """Remove candidates a previous run already dropped (never re-created)."""
    blocked = {
        _pair_key(item.get("term"), item.get("expands_to")) for item in (blocklist or ())
    }
    if not blocked:
        return list(candidates or ()), 0
    kept: List[Any] = []
    removed = 0
    for candidate in candidates or ():
        if (
            isinstance(candidate, dict)
            and _pair_key(candidate.get("term"), candidate.get("expands_to")) in blocked
        ):
            removed += 1
            continue
        kept.append(candidate)
    return kept, removed


def apply_review_decisions(
    manifest: Any, aliases: Any, previous: Any = None
) -> Dict[str, Any]:
    """Apply the review rules to a manifest/aliases pair (in place) and report.

    * the four creator fields are normalised and ``role_persona`` re-composed;
    * ``edited`` is ``True`` only when the creator changed the term, its
      expansions or its text (compared with ``previous``);
    * an item whose ``llm.verdict`` is ``"drop"`` becomes ``status="dropped"``
      unless it carries ``override_drop: true`` **and** an ``override_reason``;
    * evidence is never wiped: an unedited item that arrives with ``[]`` keeps the
      evidence the previous file had;
    * ``override_drop`` / ``override_reason`` are request-only and stripped here;
    * the dropped pairs are persisted under ``dropped`` so a rebuild cannot
      re-create them.
    """
    doc = apply_manifest_mapping(manifest, previous)
    table = aliases if isinstance(aliases, dict) else {}
    prior_table = previous if isinstance(previous, dict) else {}
    prior_entries: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for entry in prior_table.get("synonyms") or []:
        if isinstance(entry, dict):
            prior_entries[_pair_key(entry.get("term"), entry.get("expands_to"))] = entry

    dropped: List[Dict[str, Any]] = list(dropped_pairs(table))
    dropped_keys = {_pair_key(item.get("term"), item.get("expands_to")) for item in dropped}
    prior_list = [
        entry for entry in (prior_table.get("synonyms") or []) if isinstance(entry, dict)
    ]

    for index, entry in enumerate(table.get("synonyms") or []):
        if not isinstance(entry, dict):
            continue
        override = _has_override(entry)
        key = _pair_key(entry.get("term"), entry.get("expands_to"))
        # Match by identity first, then by position: the table keeps its order, so
        # a renamed term is still compared with the entry it came from.
        prior = prior_entries.get(key)
        if prior is None and index < len(prior_list):
            prior = prior_list[index]
        # ``edited`` is only ever True for a real creator change: either the
        # request says so, or the term/expansions differ from what was stored.
        changed = prior is not None and _pair_key(
            prior.get("term"), prior.get("expands_to")
        ) != key
        entry["edited"] = bool(entry.get("edited") is True or changed)

        if not entry["edited"] and not entry.get("evidence"):
            kept_evidence = prior.get("evidence") if isinstance(prior, dict) else None
            if isinstance(kept_evidence, list) and kept_evidence:
                entry["evidence"] = list(kept_evidence)

        if _llm_verdict(entry) == LLM_DROP_VERDICT and not override:
            entry["status"] = STATUS_DROPPED
            entry["needs_review"] = True
            if key not in dropped_keys:
                dropped_keys.add(key)
                dropped.append(
                    {
                        "term": _text(entry.get("term")),
                        "expands_to": _entry_expansions(entry),
                        "reason": _llm_reason(entry) or DEFAULT_DROP_REASON,
                    }
                )
        elif override and _llm_verdict(entry) == LLM_DROP_VERDICT:
            # An explicit override is the only way a dropped item is kept.
            entry["status"] = STATUS_APPROVED
            entry["needs_review"] = False

        for key_name in REQUEST_ONLY_KEYS:
            entry.pop(key_name, None)

    if dropped:
        table[DROPPED_KEY] = dropped
    return {"manifest": doc, "aliases": table, "dropped": dropped}


def find_knowledge_db(output_dir: Path) -> Optional[Path]:
    """Return the knowledge database of a job's ``output/`` folder (if any)."""
    output = Path(output_dir)
    preferred = output / "knowledge.db"
    if preferred.is_file():
        return preferred
    candidates = sorted(output.glob("*.db")) if output.is_dir() else []
    return candidates[0] if candidates else None


def _snippet(content: str, needle: str) -> str:
    """Return a one-line window of ``content`` around ``needle``."""
    text = re.sub(r"\s+", " ", content or "").strip()
    index = text.lower().find(needle.lower()) if needle else -1
    half = SNIPPET_CHARS // 2
    start = max(index - half, 0) if index >= 0 else 0
    return text[start : start + SNIPPET_CHARS].strip()


def _chunk_evidence(
    knowledge_db: Optional[Path], term: str, expansions: Any
) -> List[Dict[str, Any]]:
    """Re-extract evidence for a pair from the pack's own chunks.

    Returns an empty list when the database is missing, unreadable or holds no
    matching chunk, so the caller can mark the item ``evidence_lost`` instead of
    silently keeping ``evidence: []``.
    """
    if knowledge_db is None or not Path(knowledge_db).is_file() or not _text(term):
        return []
    listed = expansions if isinstance(expansions, list) else []
    needles = [needle for needle in [_text(term)] + [_text(item) for item in listed] if needle]
    evidence: List[Dict[str, Any]] = []
    try:
        connection = sqlite3.connect(str(knowledge_db))
    except sqlite3.Error as exc:  # pragma: no cover - only on a locked/corrupt db
        logger.warning("Could not open %s for evidence: %s", knowledge_db, exc)
        return []
    try:
        for needle in needles:
            rows = connection.execute(
                "SELECT rowId, document_name, page_number, content FROM chunks "
                "WHERE content LIKE ? ORDER BY rowId LIMIT ?",
                (f"%{needle}%", MAX_EVIDENCE),
            ).fetchall()
            for row in rows:
                evidence.append(
                    {
                        "chunk_id": str(row[0]),
                        "document": row[1],
                        "page": int(row[2] or 0),
                        "snippet": _snippet(row[3], needle),
                        "pattern": "re-extracted",
                    }
                )
            if evidence:
                break
    except sqlite3.Error as exc:
        logger.warning("Could not read chunks from %s: %s", knowledge_db, exc)
        return []
    finally:
        connection.close()
    return evidence[:MAX_EVIDENCE]


def reset_review_decisions(
    output_dir: Path, knowledge_db: Optional[Path] = None
) -> Dict[str, Any]:
    """Re-review an existing job: reset approvals the model had dropped.

    An approved item whose ``llm.verdict`` is ``"drop"`` goes back to
    ``status="dropped"`` unless the creator edited it. Evidence is *re-extracted*
    from the pack's chunks when it is empty (a status flip alone would leave
    ``[]``); when the chunks are unavailable the item is marked
    ``evidence_lost: true`` so the screen can say a re-extract is needed.
    """
    output = Path(output_dir)
    payload = _read_aliases(output / ALIASES_NAME)
    if payload is None:
        raise ValueError("No aliases.json to re-review for this job.")
    database = Path(knowledge_db) if knowledge_db is not None else find_knowledge_db(output)

    reset = 0
    restored = 0
    lost = 0
    for entry in payload.get("synonyms") or []:
        if not isinstance(entry, dict):
            continue
        if _llm_verdict(entry) != LLM_DROP_VERDICT:
            continue
        if entry.get("edited") is True:
            # A creator's own edit is never undone by a re-review.
            continue
        if _text(entry.get("status")).lower() != STATUS_DROPPED:
            entry["status"] = STATUS_DROPPED
            entry["needs_review"] = True
            reset += 1
        if not entry.get("evidence"):
            evidence = _chunk_evidence(
                database, _text(entry.get("term")), _entry_expansions(entry)
            )
            if evidence:
                entry["evidence"] = evidence
                entry["evidence_lost"] = False
                restored += 1
            else:
                entry["evidence_lost"] = True
                lost += 1
    _write_aliases(output / ALIASES_NAME, payload)
    logger.info(
        "Re-review of %s: %d reset, %d evidence restored, %d evidence lost.",
        output,
        reset,
        restored,
        lost,
    )
    return {
        "status": "ok",
        "reset": reset,
        "evidence_restored": restored,
        "evidence_lost": lost,
        "knowledge_db": str(database) if database else "",
    }


def load_review_artefacts(output_dir: Path) -> Dict[str, Optional[Dict[str, Any]]]:
    """Read ``manifest.json``, ``aliases.json`` and the enrichment audit for review.
    ``enrichment`` is the secret-free ``llm_enrichment.json`` written by
    :func:`write_enrichment_sidecar` (``None`` when no pass ran). It is read only
    so the review screen can explain an unverified candidate; it stays out of
    ``output_files`` and out of the APK.
    """
    import json

    artefacts: Dict[str, Optional[Dict[str, Any]]] = {
        "manifest": None,
        "aliases": None,
        "enrichment": None,
    }
    for key, name in (
        ("manifest", "manifest.json"),
        ("aliases", ALIASES_NAME),
        ("enrichment", ENRICHMENT_NAME),
    ):
        path = Path(output_dir) / name
        if not path.is_file():
            continue
        try:
            artefacts[key] = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("Could not read %s for review: %s", path, exc)
    return artefacts
