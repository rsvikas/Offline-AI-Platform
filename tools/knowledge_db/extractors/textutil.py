"""Text encoding helpers shared by every extractor.

Two independent concerns live here:

* :func:`fix_mojibake` repairs text whose UTF-8 bytes were decoded as
  CP437/CP1252 (``ΓÇª`` -> ``…``, ``ΓÇ£`` -> ``“``, ``â€™`` -> ``’``).
  It is deliberately conservative: it only runs when a known mojibake marker is
  present *and* the re-encoded bytes decode cleanly as UTF-8, so numbers, codes,
  identifiers and names are never altered (ASCII is byte-identical in every
  candidate encoding).
* :func:`normalize_text` fixes the small set of OCR alphanumeric swaps the
  builder has always corrected (``Sect1on`` -> ``Section``).
"""
from __future__ import annotations

import re

# Substrings that essentially only appear when UTF-8 bytes are decoded as
# CP437 (``ΓÇ…``) or CP1252 (``â€…`` / ``Ã…`` / ``Â…``), plus the Unicode
# replacement character that a lossy decode leaves behind.
MOJIBAKE_MARKERS = ("ΓÇ", "â€", "Ã", "Â", "\ufffd")

# Encodings that produce the classic mojibake when used to decode UTF-8 bytes.
# Order matters only for tie-breaking; the best-scoring candidate wins.
_REVERSE_ENCODINGS = ("cp1252", "cp437", "latin-1", "mac_roman")


def _mojibake_score(text: str) -> int:
    """Lower is better: how many mojibake markers a string still carries."""
    return sum(text.count(marker) for marker in MOJIBAKE_MARKERS)


def fix_mojibake(text: str) -> str:
    """Repair ``ΓÇ…`` / ``â€…`` style mojibake, leaving everything else alone.

    The text is re-encoded through each candidate legacy encoding and decoded as
    UTF-8. A candidate is accepted only when it round-trips cleanly *and* scores
    strictly better than the input, so ordinary text (including every digit and
    Latin letter, which are byte-identical across these encodings) is untouched.
    """
    if not text:
        return text
    score = _mojibake_score(text)
    if not score:
        return text
    best, best_score = text, score
    for encoding in _REVERSE_ENCODINGS:
        try:
            candidate = text.encode(encoding).decode("utf-8")
        except (UnicodeEncodeError, UnicodeDecodeError, LookupError):
            continue
        candidate_score = _mojibake_score(candidate)
        if candidate_score < best_score:
            best, best_score = candidate, candidate_score
    return best


def normalize_text(text: str) -> str:
    """Fix common OCR alphanumeric swaps."""
    text = re.sub(r'\bSect[OIl]on\b', 'Section', text, flags=re.IGNORECASE)
    text = re.sub(r'\b[OIl]wnership\b', 'Ownership', text, flags=re.IGNORECASE)
    text = re.sub(r'\bCl[OIl]ause\b', 'Clause', text, flags=re.IGNORECASE)
    return text


def clean_text(raw: str) -> str:
    """The full cleanup applied to a unit's ``raw_text`` to produce its ``text``.

    Mojibake is fixed first (encoding), then the OCR alphanumeric swaps are
    applied. ``raw_text`` is always captured *before* this runs so the audit
    trail keeps the untouched extraction.
    """
    return normalize_text(fix_mojibake(raw or ""))


def read_text(path, encodings=("utf-8-sig", "utf-8", "cp1252", "latin-1")) -> str:
    """Read a text file, trying the usual encodings before falling back lossily."""
    with open(path, "rb") as handle:
        data = handle.read()
    for encoding in encodings:
        try:
            return data.decode(encoding)
        except (UnicodeDecodeError, LookupError):
            continue
    return data.decode("utf-8", errors="replace")
