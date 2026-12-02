"""Builds a validated ``manifest.json`` from partial creator input.

The output mirrors the Android ``PackManifest`` contract
(``app/src/main/java/com/offlineai/platform/llm/PackManifest.kt``) so a pack
built here can be dropped into the app's assets folder unchanged. Every field
is optional: safe defaults are applied so a partial submission still yields a
valid manifest.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional

DEFAULT_PACKAGE_ID = "default_pack"
DEFAULT_DISPLAY_NAME = "Offline Knowledge Base"
DEFAULT_PRIMARY_SUBJECT = "General"
DEFAULT_VERSION = "0.0.0"
DEFAULT_DATABASE_FILE = "databases/knowledge.db"
DEFAULT_EMBEDDING_MODEL = "all-MiniLM-L6-v2"
DEFAULT_EMBEDDING_DIMENSIONS = 384
# The generic persona is ``AUTO_PERSONA_FALLBACK`` below: one sentence for both
# the low-level builder and the auto-suggested manifest, so there is never a
# second, competing generic wording.
DEFAULT_DOMAIN_RULES = (
    "Prefer the exact wording used in the context and do not replace specific "
    "names or terms with vague, generic phrases."
)

#: Marks a value guessed from the pack's own corpus that still needs a human
#: decision in the portal.
SOURCE_AUTO = "auto"

#: Marks a value the creator supplied (or explicitly approved).
SOURCE_CREATOR = "creator"

#: Generic persona used when the pack's own evidence yields no grounded role.
#: Domain-neutral by construction: it names no subject, so it can never imply a
#: domain the documents do not support.
AUTO_PERSONA_FALLBACK = "You are a precise assistant answering only from the documents given."

#: Generic grounding rule. The citation sentence is appended only when the pack
#: itself uses numbered labels, so nothing domain-specific is compiled in.
AUTO_DOMAIN_RULES_BASE = (
    "Use the exact names, titles and reference numbers as written in the context; "
    "never substitute a vague phrase for a specific one."
)
AUTO_DOMAIN_RULES_CITATION = " Cite {label} numbers exactly as written."

#: Fallback subject when the pack has no distinctive terms yet.
AUTO_SUBJECT_FALLBACK = "the provided documents"

#: How many distinctive phrases make up the suggested subject.
MAX_SUBJECT_TERMS = 3

#: Structural document labels only - never a subject, authority or title.
_CITATION_LABEL_RE = re.compile(
    r"\b(Section|Rule|Clause|Article|Regulation|Schedule|Annexure|Part|Form)\s+\d+",
    re.IGNORECASE,
)


def _clean_str(value: Any) -> Optional[str]:
    """Return a stripped, non-empty string or ``None``."""
    if value is None:
        return None
    text = str(value).strip()
    return text or None


#: Helper copy the portal prints under a blank field. It is UI text, never a
#: rule, so an exact (case-insensitive) copy pasted back is stripped instead of
#: being saved as if the creator had written it.
LEAKED_HELPER_SUFFIXES = ("If blank, we add safe rules.",)

#: Sentence cleanup: a run of dots ("..", "...") collapses to one full stop and a
#: clause separator is a full stop, a semicolon, a line break or a comma.
_ELLIPSIS_RE = re.compile(r"\.{2,}")
_CLAUSE_SPLIT_RE = re.compile(r"[.;\n]+|,(?=\s)")


def strip_leaked_helper(text: Any) -> str:
    """Remove the portal's own helper copy from ``text`` (case-insensitive)."""
    cleaned = str(text or "")
    for suffix in LEAKED_HELPER_SUFFIXES:
        cleaned = re.sub(re.escape(suffix), " ", cleaned, flags=re.IGNORECASE)
    return cleaned


def _sentences(text: Any) -> List[str]:
    """Split ``text`` into capitalised, punctuation-free clauses."""
    body = _ELLIPSIS_RE.sub(".", strip_leaked_helper(_clean_str(text) or ""))
    clauses: List[str] = []
    for raw in _CLAUSE_SPLIT_RE.split(body):
        clause = raw.strip(" .,;:\t")
        if clause:
            clauses.append(clause[:1].upper() + clause[1:])
    return clauses


def normalise_sentences(text: Any) -> str:
    """Return ``text`` as capitalised sentences, each ending with a full stop.

    Generic by construction: no word list and no rewrite - only runs of dots,
    stray punctuation and the portal's own helper copy are cleaned away, so a
    creator's wording is never replaced.
    """
    return " ".join(f"{clause}." for clause in _sentences(text))


def normalise_answer_style(text: Any) -> str:
    """Normalise the creator's "how should it answer" text (style part only)."""
    return normalise_sentences(text)


def normalise_domain_rules(text: Any) -> str:
    """Normalise the creator's rules text without erasing any of their rules."""
    return normalise_sentences(text)


def compose_role_persona(primary_subject: Any, answer_style: Any) -> str:
    """Return the persona sentence from the creator's own subject + style.

    ``"You are a {subject}. {style}"`` when both are present, ``"You are a
    {subject}."`` when only the subject is, and the style alone only when there
    is no subject at all (an empty string when neither is present).
    """
    subject = _clean_str(primary_subject)
    style = _clean_str(answer_style)
    if subject and style:
        return f"You are a {subject}. {style}"
    if subject:
        return f"You are a {subject}."
    return style or ""


def _slugify(value: str) -> str:
    """Turn free text into a lower-case, underscore-separated identifier."""
    slug = re.sub(r"[^a-z0-9]+", "_", value.lower()).strip("_")
    return slug or DEFAULT_PACKAGE_ID


def clean_sample_questions(value: Any) -> List[str]:
    """Normalize the various shapes ``sample_questions`` may arrive in.

    Accepts a list/tuple/set, a JSON-ish comma or newline separated string, or a
    single string, and always returns a list of non-empty trimmed strings.
    """
    if value is None:
        return []
    if isinstance(value, str):
        return [part.strip() for part in re.split(r"[\n,]+", value) if part.strip()]
    if isinstance(value, (list, tuple, set)):
        result: List[str] = []
        for item in value:
            text = _clean_str(item)
            if text:
                result.append(text)
        return result
    text = _clean_str(value)
    return [text] if text else []


def _derive_package_id(source_files: Iterable[str]) -> str:
    """Derive a package id from the first uploaded file's name."""
    names = [Path(name).stem for name in source_files]
    if names:
        return _slugify(names[0])
    return DEFAULT_PACKAGE_ID


def _derive_display_name(package_id: str) -> str:
    """Derive a human-readable display name from a package id."""
    pretty = package_id.replace("_", " ").strip().title()
    return pretty or DEFAULT_DISPLAY_NAME


def _clean_dimensions(value: Any) -> int:
    try:
        return int(value) if value not in (None, "") else DEFAULT_EMBEDDING_DIMENSIONS
    except (TypeError, ValueError):
        return DEFAULT_EMBEDDING_DIMENSIONS


def build_manifest(
    fields: Optional[Mapping[str, Any]] = None,
    source_files: Optional[Iterable[str]] = None,
) -> dict:
    """Return a complete, validated manifest dictionary.

    ``fields`` holds the (possibly partial) creator input; ``source_files`` is
    used to derive sensible defaults for the package id and display name.
    """
    fields = dict(fields or {})
    files = [Path(name).name for name in (source_files or [])]

    package_id = _clean_str(fields.get("package_id")) or _derive_package_id(files)
    display_name = _clean_str(fields.get("display_name")) or _derive_display_name(package_id)

    # Field mapping (Tab 2 -> manifest -> Review):
    #   App Name -> display_name, Role -> primary_subject,
    #   Style -> role_persona_style (the style part), Rules -> domain_rules.
    # The persona is composed from the creator's own subject + style; a
    # creator-supplied role_persona still wins so old API callers keep working.
    answer_style = normalise_answer_style(
        fields.get("role_persona_style") or fields.get("answer_style")
    )
    role_persona = (
        _clean_str(fields.get("role_persona"))
        or compose_role_persona(fields.get("primary_subject"), answer_style)
        or AUTO_PERSONA_FALLBACK
    )

    manifest = {
        "package_id": package_id,
        "display_name": display_name,
        "primary_subject": _clean_str(fields.get("primary_subject")) or DEFAULT_PRIMARY_SUBJECT,
        # The free-text description is its own field and is never copied from
        # ``primary_subject``; a submission without one stays empty.
        "description": _clean_str(fields.get("description")) or "",
        "version": _clean_str(fields.get("version")) or DEFAULT_VERSION,
        "database_file": _clean_str(fields.get("database_file")) or DEFAULT_DATABASE_FILE,
        "embedding_model": _clean_str(fields.get("embedding_model")) or DEFAULT_EMBEDDING_MODEL,
        "embedding_dimensions": _clean_dimensions(fields.get("embedding_dimensions")),
        "role_persona": role_persona,
        "domain_rules": normalise_domain_rules(fields.get("domain_rules"))
        or DEFAULT_DOMAIN_RULES,
        "sample_questions": clean_sample_questions(fields.get("sample_questions")),
    }
    if answer_style:
        # Additive and optional: old manifests simply do not have it.
        manifest["role_persona_style"] = answer_style
    return manifest


def _subject_phrase(titles: Iterable[str], top_terms: Iterable[str]) -> str:
    """Return the subject wording for the suggested persona, from the pack's own text."""
    terms = [str(term).strip() for term in (top_terms or ()) if str(term).strip()]
    if terms:
        return ", ".join(terms[:MAX_SUBJECT_TERMS])
    cleaned_titles = [str(title).strip() for title in (titles or ()) if str(title).strip()]
    if cleaned_titles:
        return " and ".join(cleaned_titles[:2])
    return AUTO_SUBJECT_FALLBACK


def detect_citation_labels(texts: Iterable[str]) -> Dict[str, int]:
    """Count structural citation labels (``Section 12``, ``Rule 4``, ...) in [texts]."""
    counts: Dict[str, int] = {}
    for text in texts or ():
        for match in _CITATION_LABEL_RE.finditer(text or ""):
            label = match.group(1).capitalize()
            counts[label] = counts.get(label, 0) + 1
    return {
        label: count
        for label, count in sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    }


def _dominant_label(citation_labels: Mapping[str, int]) -> Optional[str]:
    """Return the pack's most frequent citation label, or ``None`` when there is none."""
    for label, count in (citation_labels or {}).items():
        if count > 0:
            return label
    return None


def _grounded_suggestion(value: Any) -> Optional[str]:
    """Return a suggestion's text when it is grounded, else ``None``.

    A suggestion must be a mapping with ``grounded is True`` and a non-blank
    ``text``; anything else is ignored so the deterministic wording stands.
    """
    if not isinstance(value, Mapping):
        return None
    if value.get("grounded") is not True:
        return None
    return _clean_str(value.get("text"))


def suggest_manifest(
    fields: Optional[Mapping[str, Any]] = None,
    source_files: Optional[Iterable[str]] = None,
    titles: Iterable[str] = (),
    top_terms: Iterable[str] = (),
    citation_labels: Optional[Mapping[str, int]] = None,
    suggestions: Optional[Mapping[str, Any]] = None,
) -> dict:
    """Return a complete manifest whose persona/rules may be auto-suggested.

    Only fields the creator left blank are guessed; a creator value always wins
    and is marked ``*_source="creator"``. Everything guessed is marked
    ``*_source="auto"`` and ``*_needs_review=True`` so the portal can present it
    as a candidate with its evidence. No domain wording is compiled in - the
    subject and the citation label both come from the pack's own extracted text.

    The persona therefore has exactly two possible sources: the pack's own top
    terms (or its document titles when it has none) and, when one is supplied,
    the grounded local suggestion. A blank field with neither source keeps
    ``AUTO_PERSONA_FALLBACK``. ``primary_subject`` follows the same rule: the
    creator's value wins, otherwise a grounded inferred subject is used, otherwise
    ``DEFAULT_PRIMARY_SUBJECT`` stands.

    There is no compiled-in domain vocabulary anywhere in this module - no word
    list of any kind, and no rule that maps a word to a subject or a role.

    ``suggestions`` carries optional grounded drafts (``{"persona": {"text",
    "grounded": True}, "rules": {...}, "primary_subject": "...",
    "sample_questions": [...], "backend": ..., "model": ...}``) produced by the
    local enrichment pass. A grounded suggestion
    replaces the deterministic wording for a field the creator left blank and
    records ``*_evidence = {"llm": {"backend", "model", "grounded": True}}``; a
    blank creator field without a grounded suggestion keeps the deterministic
    wording. ``sample_questions`` arrives already grounded by the caller (it is
    only ever produced by ``llm_enrichment.draft_role_persona``) and is used only
    when the creator supplied none.

    The inferred persona is always marked ``role_persona_needs_review=True`` and
    ``role_persona_source="auto"``, so a creator still has to check it.

    The Android ``PackManifest`` loader reads only its known keys, so the extra
    ``*_source`` / ``*_needs_review`` / ``*_evidence`` fields are ignored at
    runtime and cannot break the app.
    """
    fields = dict(fields or {})
    manifest = build_manifest(fields, source_files)
    labels = dict(citation_labels or {})
    title_list = [str(title).strip() for title in (titles or ()) if str(title).strip()]
    term_list = [str(term).strip() for term in (top_terms or ()) if str(term).strip()]

    suggestion_map = dict(suggestions or {})
    llm_info = {
        "backend": _clean_str(suggestion_map.get("backend")) or "",
        "model": _clean_str(suggestion_map.get("model")) or "",
        "grounded": True,
    }
    persona_suggestion = _grounded_suggestion(suggestion_map.get("persona"))
    rules_suggestion = _grounded_suggestion(suggestion_map.get("rules"))
    subject_suggestion = _clean_str(suggestion_map.get("primary_subject"))
    creator_subject = _clean_str(fields.get("primary_subject"))
    # The style part is the creator's own text and is never guessed.
    answer_style = normalise_answer_style(
        fields.get("role_persona_style") or fields.get("answer_style")
    )
    # A persona the creator supplied, or one composed from their own subject and
    # style, is a creator value: the model may never replace it.
    creator_persona = _clean_str(fields.get("role_persona")) or compose_role_persona(
        creator_subject, answer_style
    )

    if creator_persona:
        manifest["role_persona"] = creator_persona
        manifest["role_persona_source"] = SOURCE_CREATOR
        manifest["role_persona_needs_review"] = False
    elif persona_suggestion:
        manifest["role_persona"] = persona_suggestion
        manifest["role_persona_source"] = SOURCE_AUTO
        manifest["role_persona_needs_review"] = True
        manifest["role_persona_evidence"] = {"llm": dict(llm_info)}
    else:
        # No grounded role: fall back to the generic sentence. The pack's own
        # subject stays in the evidence so a creator can see what was available.
        subject = _subject_phrase(title_list, term_list)
        inferred = None if creator_subject else subject_suggestion
        manifest["role_persona"] = (
            compose_role_persona(inferred, answer_style) or AUTO_PERSONA_FALLBACK
        )
        manifest["role_persona_source"] = SOURCE_AUTO
        manifest["role_persona_needs_review"] = True
        manifest["role_persona_evidence"] = {
            "subject": subject,
            "terms": term_list[:MAX_SUBJECT_TERMS],
            "titles": title_list[:MAX_SUBJECT_TERMS],
        }

    if answer_style:
        # Additive: the style part keeps its own value + source so Review can show
        # it as its own line instead of hiding it inside the persona sentence.
        manifest["role_persona_style"] = answer_style
        manifest["role_persona_style_source"] = (
            SOURCE_CREATOR if _clean_str(fields.get("role_persona_style")
                                         or fields.get("answer_style")) else SOURCE_AUTO
        )

    # The subject is inferred by the same local model call and is only used when
    # the creator left it blank; a refused/unavailable inference leaves the
    # generic default from ``build_manifest`` in place.
    if _clean_str(fields.get("primary_subject")):
        manifest["primary_subject_source"] = SOURCE_CREATOR
        manifest["primary_subject_needs_review"] = False
    elif subject_suggestion:
        manifest["primary_subject"] = subject_suggestion
        manifest["primary_subject_source"] = SOURCE_AUTO
        manifest["primary_subject_needs_review"] = True
        manifest["primary_subject_evidence"] = {"llm": dict(llm_info)}

    if _clean_str(fields.get("domain_rules")):
        manifest["domain_rules_source"] = SOURCE_CREATOR
        manifest["domain_rules_needs_review"] = False
    elif rules_suggestion:
        manifest["domain_rules"] = rules_suggestion
        manifest["domain_rules_source"] = SOURCE_AUTO
        manifest["domain_rules_needs_review"] = True
        manifest["domain_rules_evidence"] = {"llm": dict(llm_info)}
    else:
        rules = AUTO_DOMAIN_RULES_BASE
        label = _dominant_label(labels)
        if label:
            rules += AUTO_DOMAIN_RULES_CITATION.format(label=label)
        manifest["domain_rules"] = rules
        manifest["domain_rules_source"] = SOURCE_AUTO
        manifest["domain_rules_needs_review"] = True
        manifest["domain_rules_evidence"] = {"citation_labels": labels}

    # Sample questions follow the same rule: a creator's own list always wins,
    # otherwise the grounded draft is used, otherwise the field stays as built.
    question_suggestion = clean_sample_questions(suggestion_map.get("sample_questions"))
    if manifest["sample_questions"]:
        manifest["sample_questions_source"] = SOURCE_CREATOR
        manifest["sample_questions_needs_review"] = False
    elif question_suggestion:
        manifest["sample_questions"] = question_suggestion
        manifest["sample_questions_source"] = SOURCE_AUTO
        manifest["sample_questions_needs_review"] = True
        manifest["sample_questions_evidence"] = {"llm": dict(llm_info)}

    return manifest
