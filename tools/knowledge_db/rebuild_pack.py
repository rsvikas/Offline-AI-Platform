#!/usr/bin/env python3
"""Rebuild a knowledge pack from scratch: database + aliases + manifest.

One command, three artefacts, in the order that matters::

    python tools/knowledge_db/rebuild_pack.py \
        --source-dir pdf_source --output-dir data/packs/my_pack

    1. archive   copy the previous pack's artefacts into ``_archive/<UTC>/``
    2. database  ``build_knowledge_db.py --source-dir ... --output-dir ...``
    3. enrich    optional local GGUF pass (``llm_enrichment.py``): candidate
                 verification, page-quality flags and ``llm_enrichment.json``
    4. aliases   ``build_db_jsons.generate`` + auto-mined synonym candidates
    5. manifest  ``manifest_builder.suggest_manifest`` (persona/rules candidates)
    6. meta      ``_meta/build.json`` (timestamps + counts + enrichment summary)

Reset semantics
---------------
``aliases.json`` and ``manifest.json`` are **regenerated from the new documents**:
old titles, body terms, auto/approved synonyms and persona wording never carry
over. The one exception is an explicit rejection - a ``(term, expands_to)`` pair
a creator marked ``status="rejected"`` stays rejected, so a re-review cannot
resurrect it as ``auto``.

Nothing under ``app/src/main/assets/`` is touched unless ``--publish-assets`` is
passed, and even then the current assets are archived first.

The enrichment pass is **local only**: a quantized GGUF model through
``llama.cpp`` (``LLM_MODEL_PATH``, default ``<backend>/models/enrichment.gguf``).
There are no cloud APIs, API keys or network calls, and a missing model or a
missing ``llama_cpp`` install only logs a WARNING. ``--no-llm-enrich`` turns the
pass off; ``--llm-enrich`` forces it on. The ``llm_enrichment.json`` sidecar is an
audit artefact only - it is never archived with the pack and never published.

Every synonym and persona produced here is a CANDIDATE: ``status="auto"`` and
``needs_review=true``. The app ignores unapproved candidates, so a rebuild can
never silently change retrieval.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import logging
import shutil
import subprocess
import sys
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from types import ModuleType
from typing import Optional, Sequence

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
logger = logging.getLogger("rebuild_pack")

ROOT = Path(__file__).resolve().parents[2]
BUILDER = Path(__file__).resolve().parent / "build_knowledge_db.py"
BACKEND = ROOT / "creator-portal" / "backend"
ASSETS_DIR = ROOT / "app" / "src" / "main" / "assets"

ALIASES_NAME = "aliases.json"
MANIFEST_NAME = "manifest.json"
DOCUMENTS_NAME = "documents.json"
DB_NAME = "knowledge.db"
ARCHIVE_DIR = "_archive"
META_DIR = "_meta"

#: Artefacts that make up one pack (archived together, published together).
PACK_FILES = (ALIASES_NAME, MANIFEST_NAME, DOCUMENTS_NAME, DB_NAME)

#: Audit sidecar for the optional local LLM enrichment. Never a pack artefact: it
#: is not archived with the pack and never staged into the APK.
ENRICHMENT_NAME = "llm_enrichment.json"


def _load_module(path: Path, name: str) -> ModuleType:
    """Import a standalone module by path, so no package install is required."""
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Could not load module from {path}")
    module = importlib.util.module_from_spec(spec)
    # Register before executing: dataclasses (and pickle) resolve the defining
    # module through sys.modules, and fail to load when it is missing.
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _stamp() -> str:
    """UTC timestamp used only for archive directory names, never inside JSON."""
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def archive_previous(output_dir: Path) -> Optional[Path]:
    """Copy the previous pack's artefacts into ``_archive/<UTC>/``.

    The files are *copied*, not moved: ``build_db_jsons.generate`` reads the old
    ``aliases.json`` to keep creator rejections, and the builder overwrites the
    working database itself.
    """
    existing = [output_dir / name for name in PACK_FILES if (output_dir / name).is_file()]
    if not existing:
        logger.info("No previous pack found in %s; nothing to archive.", output_dir)
        return None

    base = output_dir / ARCHIVE_DIR / _stamp()
    target = base
    counter = 1
    while target.exists():
        target = base.with_name(f"{base.name}-{counter}")
        counter += 1
    target.mkdir(parents=True, exist_ok=True)
    for path in existing:
        shutil.copy2(path, target / path.name)
    logger.info("Archived %d previous artefact(s) to %s", len(existing), target)
    return target


def build_database(source_dir: Path, output_dir: Path, python_executable: str) -> Path:
    """Run the knowledge-DB builder into ``output_dir`` (never into app assets)."""
    command = [
        python_executable,
        str(BUILDER),
        "--source-dir",
        str(source_dir),
        "--output-dir",
        str(output_dir),
    ]
    logger.info("Building database: %s", " ".join(command))
    completed = subprocess.run(command, text=True, check=False)
    if completed.returncode != 0:
        raise SystemExit(f"Database build failed with exit code {completed.returncode}.")
    database = output_dir / DB_NAME
    if not database.is_file():
        raise SystemExit(f"Builder did not produce {database}.")
    return database


def mine_synonyms(miner: Optional[ModuleType], database: Path):
    """Mine candidates from the freshly built database (``None`` when unavailable)."""
    if miner is None:
        return None
    try:
        return miner.mine(database)
    except Exception as exc:  # noqa: BLE001 - mining must never fail a rebuild
        logger.warning("Synonym mining failed (%s); aliases will carry no candidates.", exc)
        return None


def enrichment_config(module: Optional[ModuleType], enabled_flag: Optional[bool]):
    """Return the local enrichment config, or ``None`` when unavailable.

    ``enabled_flag`` comes from ``--llm-enrich`` / ``--no-llm-enrich``; ``None``
    keeps the environment default (``ENABLE_LLM_ENRICHMENT``, on by default).
    """
    if module is None:
        return None
    try:
        config = module.EnrichmentConfig.from_settings(None)
    except Exception as exc:  # noqa: BLE001 - enrichment is optional
        logger.warning("Could not read LLM enrichment settings (%s); disabling it.", exc)
        return None
    if enabled_flag is None:
        return config
    return replace(config, enabled=bool(enabled_flag))


def _quality_pages(mined) -> list:
    """Turn the mined sample chunks into page records for the quality check."""
    pages = []
    for chunk in getattr(mined, "sample_chunks", None) or ():
        if not isinstance(chunk, dict):
            continue
        pages.append({"page": chunk.get("page", 0), "text": chunk.get("content", "")})
    return pages


def write_enrichment_sidecar(output_dir: Path, audit) -> Optional[Path]:
    """Write ``llm_enrichment.json`` when enrichment actually ran (audit only)."""
    if not isinstance(audit, dict) or not audit.get("enabled"):
        return None
    if str(audit.get("status", "")).strip().lower() in {"disabled", "unconfigured"}:
        return None
    path = output_dir / ENRICHMENT_NAME
    path.write_text(json.dumps(audit, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    logger.info("Wrote %s (local LLM enrichment audit).", path.name)
    return path


def run_enrichment(module: Optional[ModuleType], mined, config, output_dir: Path):
    """Filter candidates + flag page quality; returns ``(candidates, audit)``.

    Any failure only logs a WARNING: the mined candidates are returned unchanged
    and the rebuild continues deterministically.
    """
    if mined is None:
        return [], None
    candidates = list(mined.candidates)
    if module is None or config is None or not config.enabled:
        return candidates, None

    report = None
    try:
        candidates, report = module.filter_synonym_candidates(candidates, mined, config)
    except Exception as exc:  # noqa: BLE001 - enrichment must never fail a rebuild
        logger.warning("LLM candidate filtering failed (%s); using the mined candidates.", exc)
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

    audit = module.to_audit_dict(report)
    write_enrichment_sidecar(output_dir, audit)
    return candidates, audit


def enrichment_suggestions(module: Optional[ModuleType], mined, config, audit):
    """Infer the role + ground persona/rules drafts; ``None`` when nothing applies.

    The persona is named by the local model from the pack's own titles, top terms
    and sample chunks (``draft_role_persona``); no domain keyword list is involved.
    """
    if module is None or config is None or not config.enabled or mined is None:
        return None
    grounding = {
        "titles": list(mined.titles),
        "top_terms": list(mined.top_terms),
        "citation_labels": dict(mined.citation_labels),
        "sample_chunks": list(mined.sample_chunks),
    }
    try:
        drafted, questions, role_audit = module.draft_role_persona(grounding, config)
    except Exception as exc:  # noqa: BLE001 - the draft must never fail a rebuild
        logger.warning("LLM role inference failed (%s); keeping the deterministic values.", exc)
        drafted, questions, role_audit = None, [], {}
    try:
        persona, rules, _ = module.suggest_persona_and_rules(drafted, None, grounding, config)
    except Exception as exc:  # noqa: BLE001 - grounding must never fail a rebuild
        logger.warning(
            "LLM persona/rules grounding failed (%s); keeping the deterministic values.", exc
        )
        persona, rules = None, None
    logger.info(
        "Role inference: applied=%s role_words=%s primary_subject=%r reasons=%s.",
        persona is not None,
        (persona or {}).get("terms") or [],
        role_audit.get("primary_subject") or "",
        list(role_audit.get("reasons") or ()),
    )
    if persona is None and rules is None and not questions:
        return None
    info = audit or {}
    return {
        "persona": persona,
        "rules": rules,
        "primary_subject": role_audit.get("primary_subject") or "",
        "sample_questions": questions,
        "backend": info.get("backend", ""),
        "model": info.get("model", ""),
    }


def generate_aliases(
    source_dir: Path,
    output_dir: Path,
    generator: ModuleType,
    mined,
    candidates=None,
):
    """Write ``documents.json`` + ``aliases.json`` with the mined candidates."""
    synonyms = (
        list(candidates)
        if candidates is not None
        else (list(mined.candidates) if mined else [])
    )
    result = generator.generate(
        source_dir,
        output_dir,
        manifest_name=DOCUMENTS_NAME,
        aliases_name=ALIASES_NAME,
        synonyms=synonyms,
    )
    auto = sum(1 for entry in synonyms if str(entry.get("status", "auto")).lower() == "auto")
    logger.info(
        "Wrote %s and %s: %d synonym candidate(s), %d auto.",
        result.manifest_path.name,
        result.aliases_path.name,
        len(synonyms),
        auto,
    )
    return result


def generate_manifest(
    output_dir: Path,
    source_files: Sequence[str],
    mined,
    manifest_builder: ModuleType,
    fields: Optional[dict] = None,
    suggestions: Optional[dict] = None,
):
    """Write ``manifest.json`` with auto-suggested persona/rules candidates."""
    manifest = manifest_builder.suggest_manifest(
        fields or {},
        source_files=list(source_files),
        titles=list(mined.titles) if mined else [],
        top_terms=list(mined.top_terms) if mined else [],
        citation_labels=dict(mined.citation_labels) if mined else {},
        suggestions=suggestions,
    )
    path = output_dir / MANIFEST_NAME
    path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    logger.info(
        "Wrote %s: role_persona=%s domain_rules=%s",
        path.name,
        manifest.get("role_persona_source"),
        manifest.get("domain_rules_source"),
    )
    return path, manifest


def write_meta(
    output_dir: Path,
    archive_dir: Optional[Path],
    mined,
    manifest: dict,
    enrichment: Optional[dict] = None,
) -> Path:
    """Record build facts in ``_meta/build.json`` so the JSONs stay deterministic."""
    meta_dir = output_dir / META_DIR
    meta_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "built_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "archived_to": str(archive_dir) if archive_dir else None,
        "synonym_candidates": len(mined.candidates) if mined else 0,
        "role_persona_source": manifest.get("role_persona_source"),
        "domain_rules_source": manifest.get("domain_rules_source"),
        # Secret-free summary of the optional local enrichment pass (or ``None``).
        "llm_enrichment": enrichment,
    }
    path = meta_dir / "build.json"
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


def publish_assets(output_dir: Path) -> None:
    """Copy the pack into ``app/src/main/assets/``, archiving the current copies first."""
    backup = ASSETS_DIR / ARCHIVE_DIR / _stamp()
    targets = {
        ALIASES_NAME: ASSETS_DIR / ALIASES_NAME,
        MANIFEST_NAME: ASSETS_DIR / MANIFEST_NAME,
        DB_NAME: ASSETS_DIR / "databases" / DB_NAME,
    }
    for name, target in targets.items():
        if target.is_file():
            backup.mkdir(parents=True, exist_ok=True)
            shutil.copy2(target, backup / name)
    for name, target in targets.items():
        source = output_dir / name
        if not source.is_file():
            logger.warning("Cannot publish %s: %s is missing.", name, source)
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
    logger.info("Published pack to %s (previous copies archived in %s).", ASSETS_DIR, backup)


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    """Parse the command line (see the module docstring for an example)."""
    parser = argparse.ArgumentParser(
        description="Rebuild a knowledge pack: database + aliases.json + manifest.json.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("--source-dir", required=True, help="Folder holding the source documents.")
    parser.add_argument("--output-dir", required=True, help="Folder to write the pack into.")
    parser.add_argument(
        "--publish-assets",
        action="store_true",
        help="Copy the finished pack into app/src/main/assets/ (archives the old copies).",
    )
    parser.add_argument(
        "--python-executable",
        default=sys.executable,
        help="Interpreter used to run the knowledge-DB builder.",
    )
    enrich_group = parser.add_mutually_exclusive_group()
    enrich_group.add_argument(
        "--llm-enrich",
        dest="llm_enrich",
        action="store_true",
        default=None,
        help="Force the local GGUF enrichment pass on (default: environment / on).",
    )
    enrich_group.add_argument(
        "--no-llm-enrich",
        dest="llm_enrich",
        action="store_false",
        help="Skip the local GGUF enrichment pass entirely.",
    )
    return parser.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Archive, rebuild, regenerate the JSONs, optionally publish; returns an exit code."""
    args = parse_args(argv)
    source_dir = Path(args.source_dir).expanduser().resolve()
    output_dir = Path(args.output_dir).expanduser().resolve()

    if not source_dir.is_dir():
        logger.error("Source folder not found: %s", source_dir)
        return 1
    output_dir.mkdir(parents=True, exist_ok=True)

    generator = _load_module(BACKEND / "build_db_jsons.py", "rebuild_build_db_jsons")
    manifest_builder = _load_module(
        BACKEND / "app" / "services" / "manifest_builder.py", "rebuild_manifest_builder"
    )
    try:
        miner = _load_module(
            BACKEND / "app" / "services" / "synonym_miner.py", "rebuild_synonym_miner"
        )
    except Exception as exc:  # noqa: BLE001 - mining is optional
        logger.warning("Synonym miner unavailable (%s); continuing without candidates.", exc)
        miner = None

    # Loaded by path with the same helper: the module is stdlib-only at import
    # time and never imports from the ``app`` package.
    try:
        enrichment = _load_module(
            BACKEND / "app" / "services" / "llm_enrichment.py", "rebuild_llm_enrichment"
        )
    except Exception as exc:  # noqa: BLE001 - enrichment is optional
        logger.warning("LLM enrichment unavailable (%s); continuing without it.", exc)
        enrichment = None

    enrich_config = enrichment_config(enrichment, args.llm_enrich)

    archive_dir = archive_previous(output_dir)
    database = build_database(source_dir, output_dir, args.python_executable)

    source_files = sorted(path.name for path in source_dir.iterdir() if path.is_file())
    mined = mine_synonyms(miner, database)
    candidates, enrich_audit = run_enrichment(
        enrichment, mined, enrich_config, output_dir
    )
    suggestions = enrichment_suggestions(enrichment, mined, enrich_config, enrich_audit)
    generate_aliases(source_dir, output_dir, generator, mined, candidates)
    _, manifest = generate_manifest(
        output_dir, source_files, mined, manifest_builder, suggestions=suggestions
    )
    write_meta(output_dir, archive_dir, mined, manifest, enrich_audit)

    logger.info("Pack rebuilt in %s", output_dir)
    if args.publish_assets:
        publish_assets(output_dir)
    else:
        logger.info("app/src/main/assets/ was NOT touched (pass --publish-assets to publish).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


