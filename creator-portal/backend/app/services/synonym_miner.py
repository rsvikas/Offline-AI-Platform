"""Auto-mines synonym candidates from a built knowledge database.

Candidates come from three generic detectors that read only the pack's own
extracted text - no domain vocabulary is compiled into this module:

* ``abbreviation``  ``Phrase (ABBR)`` and ``(ABBR) Phrase`` patterns.
* ``definition``    ``X means Y`` / ``X shall mean Y`` / ``X includes Y``.
* ``cooccurrence``  term pairs that keep appearing together and whose pack
                    embeddings are close (``sentence-transformers`` optional).
                    A pair the pack itself writes as ``A: B`` (a form field or a
                    table row) is skipped: that is a label and its value, not
                    two interchangeable words.

Everything returned here is a CANDIDATE, never ground truth: co-occurrence and
embedding similarity routinely surface related or contrasting terms rather than
true synonyms. Every candidate therefore carries ``status="auto"``,
``needs_review=True`` and the evidence (chunk id, document, page, snippet) that
produced it, so a creator can approve or reject it in the portal.
"""
from __future__ import annotations

import logging
import re
import sqlite3
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

logger = logging.getLogger("synonym_miner")

#: Mirrors ``DocumentRepository.MIN_TERM_LENGTH`` (core/database). An expansion
#: shorter than this never reaches the device FTS MATCH expression, so such a
#: candidate is flagged for the reviewer instead of being silently dropped.
MIN_TERM_LENGTH = 4

#: Co-occurrence / embedding thresholds (see the module docstring).
MIN_TOKEN_FREQUENCY = 3
MIN_COOCCURRENCE = 3
MIN_COSINE = 0.55

MAX_CANDIDATES = 200
MAX_EVIDENCE = 3
MAX_EMBEDDING_TERMS = 400
MAX_TOKENS_PER_CHUNK = 20
SNIPPET_CHARS = 160
TOP_TERMS = 12

#: Representative chunks kept for grounding persona / rules suggestions and the
#: optional page-quality check (see ``app/services/llm_enrichment.py``). One
#: chunk per document is preferred so every document is represented.
SAMPLE_CHUNKS = 6
SAMPLE_CHARS = 400

#: A definition term is a short noun phrase; anything longer is a clause the
#: regex happened to span ("... protected means of egress").
MAX_DEFINITION_TERM_WORDS = 6

EMBEDDING_MODEL = "sentence-transformers/all-MiniLM-L6-v2"

STATUS_AUTO = "auto"

#: Generic English function words - never candidate terms.
STOP_WORDS = frozenset(
    """a an and are as at be been being but by can could did do does each for from
    had has have he her his if in into is it its may must not of on or other our
    shall she should such than that the their them then there these they this
    those to under up was were what when where which who whom whose why will with
    would you your""".split()
)

#: Structural document words used only to spot citation labels - never a subject,
#: authority or title. Same class of word as ``_HEADING_KEYWORD_RE`` in
#: ``tools/knowledge_db/build_knowledge_db.py``.
_CITATION_LABEL_RE = re.compile(
    r"\b(Section|Rule|Clause|Article|Regulation|Schedule|Annexure|Part|Form)\s+\d+",
    re.IGNORECASE,
)

_ABBREVIATION_RE = re.compile(
    r"(?P<phrase>[A-Z][A-Za-z0-9&'\-]*(?:\s+(?:of|the|and|for|in|on|to|[A-Z][A-Za-z0-9&'\-]*)){0,7})"
    r"\s*\(\s*(?P<abbr>[A-Z]{2,8})\s*\)"
)
_REVERSE_ABBREVIATION_RE = re.compile(
    r"\(\s*(?P<abbr>[A-Z]{2,8})\s*\)\s*"
    r"(?P<phrase>[A-Z][A-Za-z0-9&'\-]*(?:\s+(?:of|the|and|for|in|on|to|[A-Z][A-Za-z0-9&'\-]*)){0,7})"
)
_DEFINITION_RE = re.compile(
    r"[\"“']?(?P<term>[A-Za-z][A-Za-z0-9\s\-]{2,60}?)[\"”']?\s+"
    r"(?:means|shall mean|shall be construed as|refers to|includes)\s+"
    r"(?P<body>[^.;]{5,200})",
    re.IGNORECASE,
)
_TOKEN_RE = re.compile(r"[A-Za-z][A-Za-z'\-]{2,}")
_WHITESPACE_RE = re.compile(r"\s+")

#: Bounds for the ``label: value`` colon form (see :func:`_label_value_pairs`).
MAX_LABEL_VALUE_LABEL_CHARS = 40
MAX_LABEL_VALUE_VALUE_CHARS = 60

#: ``label: value`` (``"Plan: Sanction"``). Structural only - a short label, a
#: colon and a short value on the same line. No vocabulary is compiled in: the
#: words come from the pack's own text and are only ever compared with the terms
#: this module mined from that same text.
_LABEL_VALUE_RE = re.compile(
    r"(?P<label>[^\s:][^:\n]{0,%d}?)\s*:\s*(?P<value>[^\s:][^\n:]{0,%d})"
    % (MAX_LABEL_VALUE_LABEL_CHARS - 1, MAX_LABEL_VALUE_VALUE_CHARS - 1)
)


#: A slash between two tokens is a spelling (``TCP/IP``, ``and/or``, ``A/B``),
#: never proof that the two are interchangeable. The pair is only ever *looked
#: for* here; nothing about a particular word is compiled in.
_SLASH_PAIR_RE = re.compile(r"\b([\w.-]+)\s*/\s*([\w.-]+)\b")

#: Shapes that are never a synonym pair: dates, versions, fractions, paths, URLs.
_SHAPE_RES = (
    re.compile(r"\b\d{4}\s*/\s*\d{1,2}\s*/\s*\d{1,2}\b"),  # 2026/12/01
    re.compile(r"\b\d{1,2}\s*/\s*\d{4}\b"),                # 12/2026
    re.compile(r"\bv\d+\s*/\s*\d+\b", re.IGNORECASE),      # v1/2
    re.compile(r"\b\d+\s*/\s*\d+\b"),                      # 24/7, 1/2
    re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://"),             # URLs
    re.compile(r"(?:[A-Za-z]:\\|(?:^|[\s(\"'])/(?:[\w.-]+/)+)"),  # paths
)

#: Markers of a formula, an equation or a figure/diagram label. A synonym mined
#: out of one of those is an artefact of the layout, not a meaning.
_FORMULA_MARKERS = ("=", "+", "^", "Fig.", "Fig ", "Figure", "Diagram", "Graph", "Chart")

#: Cue phrases that turn a pair into a real definition, so a slash pair written
#: next to one of them is still allowed to be a candidate.
PAIR_CUE_PHRASES = (
    "means",
    "also called",
    "aka",
    "known as",
    "stands for",
    "abbreviation",
    "is a",
    "refers to",
)

#: OCR fragment shapes (see :func:`_looks_like_ocr_fragment`).
_TRUNCATED_CODE_RE = re.compile(r"^[a-z]-.+$")
_WORD_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
_PAREN_TOKEN_RE = re.compile(r"\(\s*([A-Za-z][A-Za-z0-9]{1,9})\s*\)")


def _has_excluded_shape(text: str) -> bool:
    """True when ``text`` holds a date, version, fraction, path or URL shape."""
    return any(regex.search(text or "") for regex in _SHAPE_RES)


def _slash_pairs(text: str) -> set:
    """Return the lower-cased token pairs ``text`` joins with a slash (both ways)."""
    pairs: set = set()
    for match in _SLASH_PAIR_RE.finditer(text or ""):
        left = match.group(1).strip(".-").lower()
        right = match.group(2).strip(".-").lower()
        if left and right:
            pairs.add((left, right))
            pairs.add((right, left))
    return pairs


def _has_pair_cue(text: str) -> bool:
    """True when ``text`` states a definition instead of just joining two words."""
    lowered = (text or "").lower()
    return any(cue in lowered for cue in PAIR_CUE_PHRASES) or "(" in (text or "")


def _is_formula_context(text: str) -> bool:
    """True when the window looks like a formula, equation or figure label."""
    return any(marker in (text or "") for marker in _FORMULA_MARKERS)


def _looks_like_ocr_fragment(term: str, expansion: str, window: str) -> bool:
    """True when a candidate is a truncated / misread piece of the same text.

    Generic shape rules only (no word list):

    a) the term looks like ``x-<suffix>`` and the window writes a longer code
       ending with the same ``-<suffix>`` (a code whose first characters were
       lost);
    b) the term is one word and the window writes ``<number/code> <term>`` (the
       head of a phrase was lost);
    c) the expansion is digits while the window writes a code with the same
       digits plus letters (a ``B``/``8`` style misread).
    """
    text = window or ""
    value = (term or "").strip()
    if not value:
        return False
    if _TRUNCATED_CODE_RE.match(value):
        suffix = "-" + value[2:]
        for token in _WORD_RE.findall(text):
            lowered = token.lower()
            if len(lowered) > len(value) and lowered.endswith(suffix):
                return True
    if " " not in value:
        code_before = re.compile(r"\b[\w./-]*\d[\w./-]*\s+" + re.escape(value) + r"\b", re.I)
        if code_before.search(text):
            return True
    digits = (expansion or "").strip()
    if digits.isdigit():
        for token in _WORD_RE.findall(text):
            if token.isdigit() or not re.search(r"[A-Za-z]", token):
                continue
            if re.sub(r"\D", "", token) == digits:
                return True
    return False


def _document_casing(term: str, text: str) -> str:
    """Return the exact casing the document writes for ``term`` in ``(TERM)``."""
    value = (term or "").strip()
    if not value:
        return value
    for match in _PAREN_TOKEN_RE.finditer(text or ""):
        candidate = match.group(1)
        if candidate.lower() == value.lower() and candidate != candidate.lower():
            return candidate
    return value


def _is_noisy_pair(term: str, expansion: str, window: str) -> bool:
    """True when the window shows the pair is layout noise, not a meaning."""
    if _has_excluded_shape(window) or _is_formula_context(window):
        return True
    pair = ((term or "").lower(), (expansion or "").lower())
    if pair in _slash_pairs(window) and not _has_pair_cue(window):
        return True
    return _looks_like_ocr_fragment(term, expansion, window)


@dataclass
class MiningResult:
    """Everything one mining pass produced."""

    candidates: List[dict] = field(default_factory=list)
    citation_labels: Dict[str, int] = field(default_factory=dict)
    titles: List[str] = field(default_factory=list)
    top_terms: List[str] = field(default_factory=list)
    #: Representative chunks (``chunk_id`` / ``document`` / ``page`` /
    #: ``content``) used only for grounding suggestions and the quality check.
    sample_chunks: List[dict] = field(default_factory=list)


@dataclass
class _Candidate:
    """Mutable accumulator for one (term, expansion) pair."""

    term: str
    expansion: str
    patterns: set = field(default_factory=set)
    confidence: float = 0.0
    occurrences: int = 0
    evidence: List[dict] = field(default_factory=list)

    def add(self, pattern: str, confidence: float, evidence: dict) -> None:
        """Merge one sighting: keep the best confidence and up to MAX_EVIDENCE."""
        self.patterns.add(pattern)
        self.confidence = max(self.confidence, confidence)
        self.occurrences += 1
        if len(self.evidence) < MAX_EVIDENCE:
            self.evidence.append(evidence)


def _snippet(text: str, start: int, end: int) -> str:
    """Return a single-line window of [text] around [start]..[end]."""
    half = max(SNIPPET_CHARS // 2, 1)
    left = max(start - half, 0)
    right = min(end + half, len(text))
    window = _WHITESPACE_RE.sub(" ", text[left:right]).strip()
    return window[:SNIPPET_CHARS]


def _context_window(text: str, needles: Sequence[str]) -> str:
    """Return a snippet window of ``text`` around the first ``needles`` hit."""
    lowered = (text or "").lower()
    positions = [lowered.find(str(needle).lower()) for needle in (needles or ())]
    found = [position for position in positions if position >= 0]
    start = min(found) if found else 0
    return _snippet(text, start, start + 1)


def _normalise(text: str) -> str:
    """Collapse whitespace and strip edge punctuation (case is preserved)."""
    return _WHITESPACE_RE.sub(" ", text).strip().strip(" .,:;\"'“”‘’()[]")


def _is_term_like(text: str) -> bool:
    """True when [text] can act as a search term (not empty / numeric / stop)."""
    cleaned = _normalise(text)
    if len(cleaned) < 3:
        return False
    if cleaned.replace(" ", "").isdigit():
        return False
    words = cleaned.split()
    return any(word.lower() not in STOP_WORDS for word in words)


def _initials_match(abbreviation: str, phrase: str) -> bool:
    """True when the abbreviation's letters follow the phrase's initials in order."""
    initials = [word[0].lower() for word in phrase.split() if word and word[0].isalpha()]
    if not initials:
        return False
    letters = abbreviation.lower()
    matched = 0
    for initial in initials:
        if matched < len(letters) and initial == letters[matched]:
            matched += 1
    return matched >= max(1, len(letters) - 1)


def _head_phrase(body: str) -> str:
    """Return the short noun phrase at the start of a definition body."""
    cleaned = _WHITESPACE_RE.sub(" ", body).strip(" \"'“”‘’")
    lowered = cleaned.lower()
    for separator in (",", ";", " or ", " and ", " such as "):
        index = lowered.find(separator)
        if index > 0:
            cleaned = cleaned[:index]
            lowered = cleaned.lower()
    words = cleaned.split()
    if not words:
        return ""
    return " ".join(words[:6]).strip(" .,:;\"'“”‘’")


def _evidence(chunk: dict, snippet: str, pattern: str) -> dict:
    """Build one evidence record pointing at the chunk that produced it."""
    return {
        "chunk_id": str(chunk["rowId"]),
        "document": chunk["document_name"],
        "page": int(chunk["page_number"]),
        "snippet": snippet,
        "pattern": pattern,
    }


def _scan_abbreviations(chunk: dict, found: Dict[Tuple[str, str], "_Candidate"]) -> None:
    """Detect ``Phrase (ABBR)`` and ``(ABBR) Phrase`` pairs in one chunk."""
    text = chunk["content"]
    if "(" not in text:
        return  # cheap guard: no parenthesised form, nothing to scan
    for regex in (_ABBREVIATION_RE, _REVERSE_ABBREVIATION_RE):
        for match in regex.finditer(text):
            abbreviation = match.group("abbr").strip()
            phrase = _normalise(match.group("phrase"))
            if not abbreviation or not _is_term_like(phrase):
                continue
            if len(phrase.split()) < 2:
                continue
            window = _snippet(text, match.start(), match.end())
            if _is_noisy_pair(abbreviation, phrase, window):
                continue
            confidence = 0.90 if _initials_match(abbreviation, phrase) else 0.55
            key = (abbreviation.lower(), phrase.lower())
            found.setdefault(key, _Candidate(key[0], key[1])).add(
                "abbreviation",
                confidence,
                _evidence(chunk, _snippet(text, match.start(), match.end()), "abbreviation"),
            )


def _scan_definitions(chunk: dict, found: Dict[Tuple[str, str], "_Candidate"]) -> None:
    """Detect ``X means Y`` style definitions in one chunk."""
    text = chunk["content"]
    lowered = text.lower()
    # Cheap guard: only run the (backtracking) regex where a cue word exists.
    if not any(marker in lowered for marker in (" mean", "include", "refer")):
        return
    for match in _DEFINITION_RE.finditer(text):
        term = _normalise(match.group("term"))
        head = _normalise(_head_phrase(match.group("body")))
        if not _is_term_like(term) or not _is_term_like(head):
            continue
        # The document's own casing wins: a term written in lower case next to an
        # upper-case "(XYZ)" form is the acronym exactly as the pack spells it.
        term = _document_casing(term, text)
        window = _snippet(text, match.start(), match.end())
        if _is_noisy_pair(term, head, window):
            continue
        if len(term.split()) > MAX_DEFINITION_TERM_WORDS:
            continue
        # A head that starts with a function word is a fragment ("of egress").
        if head.split()[0].lower() in STOP_WORDS:
            continue
        if term.lower() == head.lower():
            continue
        if term.lower() in STOP_WORDS or head.lower() in STOP_WORDS:
            continue
        key = (term.lower(), head.lower())
        found.setdefault(key, _Candidate(key[0], key[1])).add(
            "definition",
            0.60,
            _evidence(chunk, _snippet(text, match.start(), match.end()), "definition"),
        )


def _load_chunks(knowledge_db: Path) -> List[dict]:
    """Return every chunk of [knowledge_db] in rowId order."""
    connection = sqlite3.connect(str(knowledge_db))
    try:
        rows = connection.execute(
            "SELECT rowId, document_name, page_number, content FROM chunks ORDER BY rowId"
        ).fetchall()
    finally:
        connection.close()
    return [
        {"rowId": row[0], "document_name": row[1], "page_number": row[2], "content": row[3]}
        for row in rows
    ]


def _load_titles(knowledge_db: Path) -> List[str]:
    """Return the pack's document names, ordered by name."""
    connection = sqlite3.connect(str(knowledge_db))
    try:
        rows = connection.execute("SELECT name FROM documents ORDER BY name").fetchall()
    except sqlite3.Error:
        rows = []
    finally:
        connection.close()
    return [row[0] for row in rows]


def _sample_chunks(chunks: List[dict]) -> List[dict]:
    """Return up to ``SAMPLE_CHUNKS`` representative chunks, one per document first.

    Only the pack's own extracted text is used (no domain vocabulary), and the
    selection is deterministic: documents in ``rowId`` order, then the remaining
    chunks in ``rowId`` order. Content is whitespace-collapsed and truncated so
    the result stays cheap to put in a prompt.
    """
    if not chunks:
        return []
    selected: List[dict] = []
    selected_ids = set()
    seen_documents = set()
    for chunk in chunks:
        document = chunk["document_name"]
        if document in seen_documents:
            continue
        seen_documents.add(document)
        selected.append(chunk)
        selected_ids.add(chunk["rowId"])
        if len(selected) >= SAMPLE_CHUNKS:
            break
    if len(selected) < SAMPLE_CHUNKS:
        for chunk in chunks:
            if chunk["rowId"] in selected_ids:
                continue
            selected.append(chunk)
            selected_ids.add(chunk["rowId"])
            if len(selected) >= SAMPLE_CHUNKS:
                break
    return [
        {
            "chunk_id": str(chunk["rowId"]),
            "document": chunk["document_name"],
            "page": int(chunk["page_number"]),
            "content": _WHITESPACE_RE.sub(" ", chunk["content"]).strip()[:SAMPLE_CHARS],
        }
        for chunk in selected
    ]


def _chunk_tokens(text: str) -> List[str]:
    """Return the distinctive, lowercased tokens of [text] in order."""
    tokens: List[str] = []
    for raw in _TOKEN_RE.findall(text):
        token = raw.lower().strip("'-")
        if len(token) < MIN_TERM_LENGTH or token in STOP_WORDS:
            continue
        tokens.append(token)
    return tokens


def _cosine(left: Sequence[float], right: Sequence[float]) -> float:
    """Cosine similarity of two equal-length vectors."""
    dot = sum(x * y for x, y in zip(left, right))
    norm_left = sum(x * x for x in left) ** 0.5
    norm_right = sum(y * y for y in right) ** 0.5
    if norm_left == 0.0 or norm_right == 0.0:
        return 0.0
    return dot / (norm_left * norm_right)


def _embed_terms(terms: List[str]) -> Optional[Dict[str, List[float]]]:
    """Embed [terms] with the pack's model, or ``None`` when unavailable."""
    try:
        from sentence_transformers import SentenceTransformer  # noqa: WPS433
    except Exception as exc:  # noqa: BLE001 - embeddings are optional
        logger.warning("Embeddings unavailable (%s); skipping co-occurrence detector.", exc)
        return None
    try:
        model = SentenceTransformer(EMBEDDING_MODEL)
        vectors = model.encode(terms, show_progress_bar=False)
    except Exception as exc:  # noqa: BLE001 - keep mining without embeddings
        logger.warning("Could not embed candidate terms (%s); skipping.", exc)
        return None
    return {term: [float(value) for value in vector] for term, vector in zip(terms, vectors)}


def _label_value_pairs(text: str) -> set:
    """Return the single-token ``(label, value)`` pairs written as ``label: value``.

    Only the shape is checked: a short label, a colon and a short value on the
    same line, with each side collapsing to exactly one token. Nothing
    domain-specific is compiled in - the pair is compared with the terms mined
    from the pack's own text, never with a compiled-in word list.

    A pair the document itself writes as ``"A: B"`` is a label and its value (a
    form field or a table row), not two interchangeable words, so
    :func:`_scan_cooccurrence` rejects a co-occurrence candidate built from it.
    """
    pairs: set = set()
    for match in _LABEL_VALUE_RE.finditer(text or ""):
        # Lower-cased to match ``_chunk_tokens``, which is what the co-occurrence
        # pairs are built from.
        label = _normalise(match.group("label")).lower()
        value = _normalise(match.group("value")).lower()
        if not label or not value:
            continue
        if len(label.split()) != 1 or len(value.split()) != 1:
            continue
        pairs.add((label, value))
    return pairs


def _scan_cooccurrence(
    chunks: List[dict],
    found: Dict[Tuple[str, str], "_Candidate"],
) -> None:
    """Detect co-occurring + embedding-similar term pairs across the pack."""
    token_frequency: Counter = Counter()
    chunk_tokens: List[List[str]] = []
    label_value_pairs: set = set()
    for chunk in chunks:
        content = chunk["content"]
        tokens = _chunk_tokens(content)
        chunk_tokens.append(tokens)
        token_frequency.update(tokens)
        label_value_pairs.update(_label_value_pairs(content))

    frequent = {token for token, count in token_frequency.items() if count >= MIN_TOKEN_FREQUENCY}
    if not frequent:
        return

    pair_counts: Counter = Counter()
    first_seen: Dict[Tuple[str, str], int] = {}
    for index, tokens in enumerate(chunk_tokens):
        kept = [token for token in dict.fromkeys(tokens) if token in frequent][:MAX_TOKENS_PER_CHUNK]
        kept.sort()
        for left_index, left in enumerate(kept):
            for right in kept[left_index + 1:]:
                pair = (left, right)
                pair_counts[pair] += 1
                first_seen.setdefault(pair, index)

    pairs = [
        pair
        for pair, count in pair_counts.items()
        if (
            count >= MIN_COOCCURRENCE
            and pair[0] not in pair[1]
            and pair[1] not in pair[0]
            # A pair the pack writes as "A: B" (or "B: A") is a label and its
            # value, not two interchangeable words, so it is not a candidate.
            and (pair[0], pair[1]) not in label_value_pairs
            and (pair[1], pair[0]) not in label_value_pairs
        )
    ]
    if not pairs:
        return

    # Deterministic order before embedding: most frequent pairs first.
    pairs.sort(key=lambda pair: (-pair_counts[pair], pair[0], pair[1]))
    vocabulary = sorted({term for pair in pairs for term in pair})
    vocabulary.sort(key=lambda term: (-token_frequency[term], term))
    vocabulary = vocabulary[:MAX_EMBEDDING_TERMS]
    vectors = _embed_terms(vocabulary)
    if vectors is None:
        return

    for left, right in pairs:
        if left not in vectors or right not in vectors:
            continue
        cosine = _cosine(vectors[left], vectors[right])
        if cosine < MIN_COSINE:
            continue
        # Heuristic: users tend to type the commoner word, documents the formal one.
        if token_frequency[left] >= token_frequency[right]:
            term, expansion = right, left
        else:
            term, expansion = left, right
        confidence = min(
            0.70,
            0.4 * min(pair_counts[(left, right)] / MIN_COOCCURRENCE, 1.0) + 0.6 * cosine,
        )
        chunk = chunks[first_seen[(left, right)]]
        # Pre-check on the pack's own text: a slash-joined token, a formula, a
        # date/version shape or an OCR fragment never becomes a candidate.
        window = _context_window(chunk["content"], (term, expansion))
        if _is_noisy_pair(term, expansion, window):
            continue
        key = (term, expansion)
        found.setdefault(key, _Candidate(term, expansion)).add(
            "cooccurrence",
            round(confidence, 4),
            _evidence(chunk, window, "cooccurrence"),
        )


def _citation_labels(chunks: List[dict]) -> Dict[str, int]:
    """Count structural citation labels (``Section 12``, ``Rule 4``, ...) in the pack."""
    counts: Counter = Counter()
    for chunk in chunks:
        for match in _CITATION_LABEL_RE.finditer(chunk["content"]):
            counts[match.group(1).capitalize()] += 1
    return {
        label: count
        for label, count in sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    }


def _top_terms(chunks: List[dict]) -> List[str]:
    """Return the pack's most frequent distinctive phrases (no domain word list)."""
    unigrams: Counter = Counter()
    bigrams: Counter = Counter()
    for chunk in chunks:
        tokens = _chunk_tokens(chunk["content"])
        unigrams.update(tokens)
        for left, right in zip(tokens, tokens[1:]):
            if left != right:
                bigrams[f"{left} {right}"] += 1
    ranked = sorted(unigrams.items(), key=lambda item: (-item[1], item[0]))[:TOP_TERMS]
    phrases = [term for term, _ in ranked]
    for phrase, count in sorted(bigrams.items(), key=lambda item: (-item[1], item[0])):
        if count < MIN_TOKEN_FREQUENCY or len(phrases) >= TOP_TERMS:
            break
        phrases.append(phrase)
    return phrases[:TOP_TERMS]


def _to_payload(candidate: "_Candidate") -> dict:
    """Turn an accumulator into the JSON candidate shape stored in aliases.json."""
    warnings: List[str] = []
    if len(candidate.expansion) < MIN_TERM_LENGTH:
        warnings.append("expansion_shorter_than_min_term_length")
    return {
        "term": candidate.term,
        "expands_to": [candidate.expansion],
        "status": STATUS_AUTO,
        "needs_review": True,
        "pattern": sorted(candidate.patterns)[0],
        "patterns": sorted(candidate.patterns),
        "confidence": round(candidate.confidence, 4),
        "occurrences": candidate.occurrences,
        "direction": "user_to_doc",
        "warnings": warnings,
        "evidence": candidate.evidence[:MAX_EVIDENCE],
    }


def mine(knowledge_db: Path) -> MiningResult:
    """Mine synonym candidates (plus generic corpus stats) from a built database.

    Returns an empty :class:`MiningResult` when the database or its ``chunks``
    table is missing, so callers stay simple. Never raises for a missing optional
    dependency (embeddings) - that detector is skipped instead.
    """
    database = Path(knowledge_db)
    if not database.is_file():
        logger.warning("Knowledge database not found at %s; no synonyms mined.", database)
        return MiningResult()

    try:
        chunks = _load_chunks(database)
    except sqlite3.Error as exc:
        logger.warning("Could not read chunks from %s: %s", database, exc)
        return MiningResult()

    result = MiningResult(
        citation_labels=_citation_labels(chunks),
        titles=_load_titles(database),
        top_terms=_top_terms(chunks),
        sample_chunks=_sample_chunks(chunks),
    )
    if not chunks:
        return result

    found: Dict[Tuple[str, str], "_Candidate"] = {}
    for chunk in chunks:
        _scan_abbreviations(chunk, found)
        _scan_definitions(chunk, found)
    _scan_cooccurrence(chunks, found)

    ordered = sorted(
        found.values(),
        key=lambda item: (-item.confidence, item.term, item.expansion),
    )[:MAX_CANDIDATES]
    result.candidates = [
        dict(_to_payload(candidate), id=f"syn-{index:04d}")
        for index, candidate in enumerate(ordered, start=1)
    ]
    logger.info(
        "Mined %d synonym candidate(s) from %d chunk(s).",
        len(result.candidates),
        len(chunks),
    )
    return result





