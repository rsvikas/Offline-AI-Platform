#!/usr/bin/env python3
"""Build-time ``manifest.json`` / ``aliases.json`` generator for a knowledge DB.

Scans a folder of PDFs (default ``<repo>/pdf_source``) and writes two
review-friendly JSON files next to them, so a knowledge-DB build has a
machine-readable document list plus a hand-editable alias table::

    python creator-portal/backend/build_db_jsons.py
    python creator-portal/backend/build_db_jsons.py --source-dir pdf_source --output-dir out

``manifest.json`` — one record per PDF, ordered by file name::

    [{"filename": "advocates act 1961.pdf",
      "title": "Advocates Act 1961",
      "pages": 12,
      "hash": "<sha256 hex of the file bytes>"}]

``aliases.json`` — the parts a human reviews and extends by hand::

    {"schema_version": 2,
     "titles":    {"Advocates Act 1961": ["Advocates Act 1961", "AA"]},
     "bodyTerms": {"Advocates Act 1961": ["bar council", "advocate general"]},
     "concepts":  [],
     "synonyms":  [{"term": "...", "expands_to": ["..."],
                    "status": "auto", "needs_review": true, ...}]}

How the derived values are computed — deterministic, so the same folder always
produces byte-identical JSON (no timestamps, no random ordering):

* ``title``     the file name with separators and download markers such as
  ``(1)`` removed. Words already written in capitals or mixed case keep their
  spelling ("KCSA 1959" survives); everything else is title-cased.
* ``hash``      SHA-256 of the file bytes, so a changed PDF is easy to spot.
* ``pages``     the PDF page count (``null`` when PyMuPDF is not installed).
* ``titles``    the title plus an acronym built from the initials of its words,
  skipping small words (``of``, ``and``, ``the``, ...); an acronym shorter than
  two letters is dropped because it would only add noise.
* ``bodyTerms`` the five phrases that occur most often in this document
  *relative to the other documents* (term frequency x inverse document
  frequency, one- and two-word phrases), for manual review.
* ``concepts``  always ``[]`` — manual domain mappings per DB.
* ``synonyms``  auto-mined candidates supplied by the caller (see
  ``app/services/synonym_miner.py``). Every one starts ``status="auto"`` with
  ``needs_review=true``; a pair the creator already rejected stays ``rejected``
  across rebuilds instead of being resurrected.


Only ``.pdf`` files are scanned, and nothing outside ``--output-dir`` is written.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
import math
import re
from collections import Counter
from pathlib import Path
from typing import Callable, Dict, List, NamedTuple, Optional, Sequence, Tuple

try:  # PyMuPDF >= 1.24 exposes the modern module name.
    import pymupdf as fitz  # type: ignore
except ImportError:  # pragma: no cover - older PyMuPDF only ships ``fitz``
    try:
        import fitz  # type: ignore
    except ImportError:  # pragma: no cover - PyMuPDF is optional
        fitz = None

logger = logging.getLogger("build_db_jsons")

# <repo>/creator-portal/backend/build_db_jsons.py -> parents[2] == <repo>.
ROOT = Path(__file__).resolve().parents[2]
DEFAULT_SOURCE_DIR = ROOT / "pdf_source"
DEFAULT_MANIFEST_NAME = "manifest.json"
DEFAULT_ALIASES_NAME = "aliases.json"

#: Body-term mining knobs (see :func:`top_body_terms`).
DEFAULT_TOP_TERMS = 5
DEFAULT_SAMPLE_PAGES = 40
MIN_TERM_CHARS = 4
MIN_TERM_OCCURRENCES = 2
BIGRAM_BONUS = 1.5

#: An acronym shorter than this is not worth listing as an alias.
MIN_ACRONYM_CHARS = 2

#: Version written into ``aliases.json``. Version 2 adds the ``synonyms`` table
#: of auto-mined candidates (see ``app/services/synonym_miner.py``).
ALIASES_SCHEMA_VERSION = 2

#: A candidate the creator has not reviewed yet.
STATUS_AUTO = "auto"

#: A candidate the creator explicitly rejected. A rejected pair is never
#: resurrected as "auto" when the pack is regenerated.
STATUS_REJECTED = "rejected"

#: Small words skipped when building an acronym ("of", "and", "the", ...).
SMALL_WORDS = frozenset(
    """a an and as at by for from in into of on or the to under with without""".split()
)

#: Words ignored when mining body terms (small words plus common filler).
STOP_WORDS = SMALL_WORDS | frozenset(
    """all any are be been but can did do does each had has have he her his if is
    it its may no not other shall she should such than that their them then there
    these they this those was were which who whom whose will would you your""".split()
)

#: Download-duplicate markers stripped from a title ("Rules (1)", "Act (copy)").
_COPY_MARKER = re.compile(r"\s*\((?:copy|final|\d+)\)\s*$", re.IGNORECASE)
_WORD = re.compile(r"[a-z][a-z'-]+")

#: Hyphenation fragments that are not words ("...tion" split across a line break).
FRAGMENT_WORDS = frozenset(
    """tion sion ment ings ance ence ally tions sions ments""".split()
)


def _title_case_word(word: str) -> str:
    """Title-case a lower-case word; leave capitals and mixed case untouched."""
    if word.isupper() or (not word.islower() and any(ch.isupper() for ch in word)):
        return word
    return word[:1].upper() + word[1:].lower()


def derive_title(filename: str) -> str:
    """Return a human-readable title derived from ``filename``.

    Download markers ("... (1)") are dropped and separators become spaces, so
    ``the_registration_act,1908.pdf`` becomes ``The Registration Act 1908`` and
    ``KCSA 1959.pdf`` keeps its acronym.
    """
    stem = _COPY_MARKER.sub("", Path(filename).stem.strip())
    stem = re.sub(r"[_\-.,;:]+", " ", stem)
    stem = re.sub(r"[^\w\s]+", " ", stem)
    words = [word for word in re.sub(r"\s+", " ", stem).split() if word]
    return " ".join(_title_case_word(word) for word in words) or Path(filename).stem


def derive_acronym(title: str) -> str:
    """Initials of the title's words, skipping small words.

    ``Advocates Act 1961`` -> ``AA``; ``The Karnataka Town and Country Planning
    Act 1961`` -> ``KTCPA`` (numbers have no initial).
    """
    return "".join(
        word[0].upper()
        for word in re.findall(r"[A-Za-z]+", title)
        if word.lower() not in SMALL_WORDS
    )


def iter_pdfs(source_dir: Path) -> List[Path]:
    """Return every ``.pdf`` in ``source_dir``, ordered by file name."""
    return sorted(
        (path for path in source_dir.iterdir() if path.is_file() and path.suffix.lower() == ".pdf"),
        key=lambda path: path.name.lower(),
    )


def file_hash(path: Path, chunk_size: int = 1 << 20) -> str:
    """Return the SHA-256 hex digest of ``path``'s bytes."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(chunk_size), b""):
            digest.update(block)
    return digest.hexdigest()


def pdf_page_count(path: Path) -> Optional[int]:
    """Return the PDF's page count, or ``None`` when it cannot be read."""
    if fitz is None:
        return None
    try:
        document = fitz.open(path)
    except Exception as exc:  # noqa: BLE001 - keep going on a single bad file
        logger.warning("Could not open %s for page counting: %s", path.name, exc)
        return None
    try:
        return int(document.page_count)
    finally:
        document.close()

def _is_form_label_line(line: str) -> bool:
    """True for a form-field line like 'Label: short value'.

    Works for any domain: 'Gender: Female', 'Contract Date: 12 Jan 2024',
    'Product Code: ABC123'. It checks shape only, never the word itself:
    1 to 3 words, a colon, and a short value. Long prose lines are never
    treated as labels.
    """
    if "://" in line:
        return False
    if ":" not in line:
        return False
    label, value = line.split(":", 1)
    label_words = label.strip().split()
    if not 1 <= len(label_words) <= 3:
        return False
    if len(value.strip()) > 60:
        return False
    if len(line.strip()) > 80:
        return False
    return True

def extract_text(path: Path, sample_pages: int = DEFAULT_SAMPLE_PAGES) -> str:
    """Return the text of the first ``sample_pages`` pages (``0`` = every page)."""
    if fitz is None:
        return ""
    try:
        document = fitz.open(path)
    except Exception as exc:  # noqa: BLE001 - keep going on a single bad file
        logger.warning("Could not open %s for text extraction: %s", path.name, exc)
        return ""
    try:
        limit = document.page_count if sample_pages <= 0 else min(sample_pages, document.page_count)
        lines: list[str] = []
        for index in range(limit):
            for line in document[index].get_text().splitlines():
                if _is_form_label_line(line):
                    continue
                lines.append(line)
        return "\n".join(lines)
    except Exception as exc:  # noqa: BLE001 - text mining is best effort
        logger.warning("Could not read text from %s: %s", path.name, exc)
        return ""
    finally:
        document.close()


def candidate_phrases(text: str) -> Counter:
    """Count candidate one- and two-word phrases in ``text``.

    Words shorter than [MIN_TERM_CHARS], pure numbers and stop words are dropped
    so the counts describe the document's vocabulary rather than its grammar.
    """
    words = _WORD.findall(text.lower())
    counts: Counter = Counter()
    for word in words:
        if len(word) < MIN_TERM_CHARS or word in STOP_WORDS or word in FRAGMENT_WORDS:
            continue
        counts[word] += 1
    for first, second in zip(words, words[1:]):
        if first == second:
            continue
        if first in STOP_WORDS or second in STOP_WORDS:
            continue
        if first in FRAGMENT_WORDS or second in FRAGMENT_WORDS:
            continue
        if len(first) < MIN_TERM_CHARS or len(second) < MIN_TERM_CHARS:
            continue
        counts[f"{first} {second}"] += 1
    return counts


def top_body_terms(
    counts: Counter,
    document_frequency: Counter,
    document_count: int,
    top_n: int = DEFAULT_TOP_TERMS,
) -> List[str]:
    """Return the ``top_n`` most distinctive phrases of a single document.

    A phrase scores high when it is frequent *here* but rare in the other
    documents (term frequency x inverse document frequency), so wording shared
    by the whole corpus never wins. Two-word phrases get a small bonus because
    they read better as reviewable terms. Ties break deterministically.
    """
    total = sum(counts.values())
    if total <= 0 or document_count <= 0:
        return []
    scored: List[Tuple[float, int, str]] = []
    for phrase, count in counts.items():
        if count < MIN_TERM_OCCURRENCES:
            continue
        frequency = count / total
        inverse_document_frequency = math.log(
            (document_count + 1) / (document_frequency.get(phrase, 1) + 0.5)
        )
        score = frequency * inverse_document_frequency * (BIGRAM_BONUS if " " in phrase else 1.0)
        scored.append((score, count, phrase))
    scored.sort(key=lambda item: (-item[0], -item[1], item[2]))
    return [phrase for _, _, phrase in scored[:top_n]]


def _unique_key(existing: Dict[str, List[str]], title: str, filename: str) -> str:
    """Return ``title`` as the alias key, disambiguating a duplicate title."""
    if title not in existing:
        return title
    fallback = f"{title} [{filename}]"
    logger.warning("Duplicate title %r; keying %s as %r.", title, filename, fallback)
    return fallback


def _read_json(path: Path) -> Dict[str, object]:
    """Read [path] as a JSON object, returning ``{}`` when absent or invalid."""
    if not path.is_file():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("Could not read %s: %s", path, exc)
        return {}
    return payload if isinstance(payload, dict) else {}


def rejected_pairs(payload: Optional[Dict[str, object]]) -> set:
    """Return the ``{(term, expansion)}`` pairs a creator already rejected.

    Reading the previous ``aliases.json`` before regenerating keeps a rejected
    candidate rejected instead of silently resurrecting it as ``auto``.
    """
    pairs = set()
    entries = payload.get("synonyms") if isinstance(payload, dict) else None
    if not isinstance(entries, list):
        return pairs
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        if str(entry.get("status", "")).strip().lower() != STATUS_REJECTED:
            continue
        term = str(entry.get("term", "")).strip().lower()
        expansions = entry.get("expands_to")
        if not term or not isinstance(expansions, list):
            continue
        for expansion in expansions:
            text = str(expansion).strip().lower()
            if text:
                pairs.add((term, text))
    return pairs


def merge_synonyms(
    candidates: Sequence[Dict[str, object]],
    rejected: Optional[set] = None,
) -> List[Dict[str, object]]:
    """Normalise, de-duplicate and deterministically sort mined candidates."""
    rejected = rejected or set()
    merged: Dict[tuple, Dict[str, object]] = {}
    for raw in candidates or ():
        if not isinstance(raw, dict):
            continue
        term = str(raw.get("term", "")).strip()
        expansions = [
            str(item).strip() for item in raw.get("expands_to", []) if str(item).strip()
        ]
        if not term or not expansions:
            continue
        entry = dict(raw)
        entry["term"] = term
        entry["expands_to"] = expansions
        key = (term.lower(), expansions[0].lower())
        current = merged.get(key)
        if current is None or float(entry.get("confidence", 0.0)) > float(
            current.get("confidence", 0.0)
        ):
            merged[key] = entry

    result: List[Dict[str, object]] = []
    for (term_lower, expansion_lower), entry in sorted(merged.items()):
        status = str(entry.get("status", STATUS_AUTO)).strip().lower() or STATUS_AUTO
        if (term_lower, expansion_lower) in rejected:
            status = STATUS_REJECTED
            entry["needs_review"] = False
        entry["status"] = status
        entry.setdefault("needs_review", status == STATUS_AUTO)
        result.append(entry)
    return result


def acronym_in_text(acronym: str, tokens: Optional[set]) -> bool:
    """True when ``acronym`` itself appears in the document's own text.

    ``tokens`` holds the document's lower-cased words. An initialism built only
    from a title's first letters is a *guess*: it is kept as an alias only when the
    document actually writes it, so a fabricated short form never ships.
    """
    needle = (acronym or "").strip().lower()
    if not needle or not tokens:
        return False
    return needle in tokens


def build_aliases(
    records: List[Dict[str, object]],
    phrase_counts: Dict[str, Counter],
    document_frequency: Counter,
    top_terms: int = DEFAULT_TOP_TERMS,
    synonyms: Sequence[Dict[str, object]] = (),
    rejected: Optional[set] = None,
    body_term_evaluator: Optional[
        Callable[[str, List[str]], Dict[str, Dict[str, object]]]
    ] = None,
    document_tokens: Optional[Dict[str, set]] = None,
) -> Dict[str, object]:
    """Assemble the ``aliases.json`` payload for the scanned documents.

    ``body_term_evaluator`` is an optional callback ``(title, terms) -> {term:
    verdict}`` supplied by the caller (the Creator Portal passes the local model
    check). Its verdicts land in the additive ``bodyTermVerdicts`` block: the terms
    themselves stay in ``bodyTerms`` untouched, because a "drop" is advisory and
    never removes an entry.

    ``document_tokens`` holds each document's own lower-cased words, used only to
    decide whether an initialism is real (see :func:`acronym_in_text`). When it is
    omitted the mined phrase counts are used instead.
    """
    titles: Dict[str, List[str]] = {}
    body_terms: Dict[str, List[str]] = {}
    body_term_verdicts: Dict[str, Dict[str, Dict[str, object]]] = {}
    document_count = len(records)
    for record in records:
        title = str(record["title"])
        filename = str(record["filename"])
        key = _unique_key(titles, title, filename)

        aliases = [title]
        acronym = derive_acronym(title)
        tokens = (document_tokens or {}).get(filename)
        if tokens is None:
            tokens = set(phrase_counts.get(filename, Counter()).keys())
        # A short form that is merely the title's initials is dropped unless the
        # document itself writes it.
        if (
            len(acronym) >= MIN_ACRONYM_CHARS
            and acronym not in aliases
            and acronym_in_text(acronym, tokens)
        ):
            aliases.append(acronym)
        titles[key] = aliases

        terms = top_body_terms(
            phrase_counts.get(filename, Counter()),
            document_frequency,
            document_count,
            top_terms,
        )
        body_terms[key] = terms
        if body_term_evaluator is not None and terms:
            verdicts = body_term_evaluator(title, list(terms)) or {}
            if verdicts:
                body_term_verdicts[key] = verdicts

    payload: Dict[str, object] = {
        "schema_version": ALIASES_SCHEMA_VERSION,
        "titles": titles,
        "bodyTerms": body_terms,
        "concepts": [],
        "synonyms": merge_synonyms(synonyms, rejected),
    }
    if body_term_verdicts:
        # Additive block: a "drop" verdict is advisory and never removes a term
        # from ``bodyTerms``, so nothing here changes the pack's behaviour.
        payload["bodyTermVerdicts"] = body_term_verdicts
    return payload


def write_json(path: Path, payload: object) -> Path:
    """Write ``payload`` as UTF-8 JSON (2-space indent) and return the path."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    """Parse the command line (see the module docstring for examples)."""
    parser = argparse.ArgumentParser(
        description="Generate manifest.json and aliases.json from a folder of PDFs.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument(
        "--source-dir",
        default=str(DEFAULT_SOURCE_DIR),
        help="Folder holding the knowledge-DB source PDFs.",
    )
    parser.add_argument(
        "--output-dir",
        default=None,
        help="Where to write the JSON files (default: the source folder).",
    )
    parser.add_argument("--manifest-name", default=DEFAULT_MANIFEST_NAME, help="Manifest file name.")
    parser.add_argument("--aliases-name", default=DEFAULT_ALIASES_NAME, help="Aliases file name.")
    parser.add_argument(
        "--top-terms",
        type=int,
        default=DEFAULT_TOP_TERMS,
        help="Distinctive phrases kept per document.",
    )
    parser.add_argument(
        "--sample-pages",
        type=int,
        default=DEFAULT_SAMPLE_PAGES,
        help="Pages sampled per PDF when mining body terms (0 = every page).",
    )
    return parser.parse_args(argv)


class GenerationResult(NamedTuple):
    """Paths written by :func:`generate` plus how many PDFs were scanned."""

    manifest_path: Path
    aliases_path: Path
    document_count: int


def generate(
    source_dir: Path,
    output_dir: Optional[Path] = None,
    *,
    manifest_name: str = DEFAULT_MANIFEST_NAME,
    aliases_name: str = DEFAULT_ALIASES_NAME,
    top_terms: int = DEFAULT_TOP_TERMS,
    sample_pages: int = DEFAULT_SAMPLE_PAGES,
    synonyms: Sequence[Dict[str, object]] = (),
    body_term_evaluator: Optional[
        Callable[[str, List[str]], Dict[str, Dict[str, object]]]
    ] = None,
) -> GenerationResult:
    """Scan ``source_dir`` and write both JSON files; returns what was written.

    This is the shared entry point: the CLI below and the Creator Portal pipeline
    (``app/services/db_jsons.py``) both call it, so a job build produces exactly
    the same files as a manual run. ``output_dir`` defaults to ``source_dir``.

    ``synonyms`` are auto-mined candidates (``app/services/synonym_miner.py``);
    they are written with ``status="auto"`` unless the previous ``aliases.json``
    already rejected the same pair, which keeps rejections across rebuilds.

    ``body_term_evaluator`` is an optional callback ``(title, terms) -> {term:
    verdict}`` the caller can supply to have each document's mined body terms
    judged (the Creator Portal passes the local model check). Its verdicts land in
    the additive ``bodyTermVerdicts`` block and never remove a term.
    """
    source = Path(source_dir)
    output = Path(output_dir) if output_dir is not None else source
    if not source.is_dir():
        raise ValueError(f"Source folder not found: {source}")

    if fitz is None:
        logger.warning("PyMuPDF is not installed: 'pages' will be null and bodyTerms empty.")

    pdfs = iter_pdfs(source)
    if not pdfs:
        logger.warning("No .pdf files found in %s - writing empty JSON files.", source)

    records: List[Dict[str, object]] = []
    phrase_counts: Dict[str, Counter] = {}
    document_tokens: Dict[str, set] = {}
    document_frequency: Counter = Counter()
    for path in pdfs:
        records.append(
            {
                "filename": path.name,
                "title": derive_title(path.name),
                "pages": pdf_page_count(path),
                "hash": file_hash(path),
            }
        )
        text = extract_text(path, sample_pages)
        counts = candidate_phrases(text)
        phrase_counts[path.name] = counts
        # Every word the document itself writes, so a title's initials can be
        # checked against the real text before they ever become an alias.
        document_tokens[path.name] = set(_WORD.findall(text.lower()))
        document_frequency.update(counts.keys())
        logger.info("scanned %s (%s pages, %d phrases)", path.name, records[-1]["pages"], len(counts))

    # Read the previous table first: a candidate the creator rejected must stay
    # rejected when the pack is regenerated, never come back as "auto".
    aliases_target = output / aliases_name
    rejected = rejected_pairs(_read_json(aliases_target))

    manifest_path = write_json(output / manifest_name, records)
    aliases_path = write_json(
        aliases_target,
        build_aliases(
            records,
            phrase_counts,
            document_frequency,
            top_terms,
            synonyms=synonyms,
            rejected=rejected,
            body_term_evaluator=body_term_evaluator,
            document_tokens=document_tokens,
        ),
    )
    logger.info("Wrote %s (%d document(s)).", manifest_path, len(records))
    logger.info("Wrote %s.", aliases_path)
    return GenerationResult(
        manifest_path=manifest_path,
        aliases_path=aliases_path,
        document_count=len(records),
    )


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Scan the source folder and write both JSON files; returns an exit code."""
    args = parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")

    source = Path(args.source_dir).expanduser().resolve()
    if not source.is_dir():
        logger.error("Source folder not found: %s", source)
        return 1
    output = Path(args.output_dir).expanduser().resolve() if args.output_dir else source

    generate(
        source,
        output,
        manifest_name=args.manifest_name,
        aliases_name=args.aliases_name,
        top_terms=args.top_terms,
        sample_pages=args.sample_pages,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
