"""Step 1B: selective, spelling-only cleanup of OCR text.

Runs **after extraction and before chunking**. Only OCR / ``mixed`` units whose
text actually looks unreliable reach the local GGUF model, with a fixed "fix
spelling only" prompt; the model's answer is accepted only when Python's safety
checks pass, and otherwise that window's raw text is kept untouched.

The cleanup is **prose only** and never a whole-page request:

* wrapped prose lines are rejoined first, so the model sees whole sentences
  instead of line fragments; a URL, file/UNC path, code/command line, standalone
  number/page counter or header is never glued onto its neighbour and is never
  sent anywhere;
* the rejoined text is split on sentence terminators, and a sentence longer than
  :data:`MAX_WINDOW_WORDS` words is cut into windows of at most that many words
  at word boundaries - no character is duplicated or dropped;
* a window that is not prose (a URL, path, command line, standalone number/page
  counter, more than :data:`MAX_SYMBOL_RATIO` symbols, fewer than
  :data:`MIN_PROSE_WORDS` words, or fewer than :data:`MIN_PROSE_ALPHABETIC_WORDS`
  letters-only words) is never sent: it counts as ``skipped_sentences`` and keeps
  its original text;
* a unit with more than :data:`SENTENCE_BATCH_SIZE` windows is walked in batches,
  always reusing the one already-loaded backend;
* one failed window never discards the whole unit: only that window keeps its raw
  text while the remaining windows are still cleaned.

Design rules:

* clean native text is never sent anywhere;
* the backend is the caller's single in-process instance - never a subprocess,
  never a second copy of the model, never loaded per window, per batch, per unit
  or per chunk;
* with enrichment disabled (unit tests only) nothing is loaded and every unit is
  reported as ``skipped``.

A unit qualifies when **any** of these holds (the gates are OR-ed):

* its mean tesseract word confidence is below :data:`MIN_MEAN_CONFIDENCE`,
* more than :data:`MAX_LOW_CONFIDENCE_FRACTION` of its words are below
  :data:`LOW_CONFIDENCE`,
* more than :data:`MAX_GARBLED_TOKEN_FRACTION` of its tokens look garbled.

A selected unit is then walked window by window, and :func:`needs_fix` decides
which windows are actually sent (v7):

* a window in a **non-Latin** script (Kannada, Devanagari, Tamil, Telugu,
  Malayalam, Bengali, Gujarati, Gurmukhi, Odia) is never sent - it is counted as
  ``skipped_sentences`` with the reason ``"non-English script"``;
* a window is sent only when it is prose-eligible **and** carries a structural
  suspect signal: a Latin diacritic inside a word (``ca\u00e9e``, ``r\u00e9sum\u00e9``),
  a digit fused inside a word (``appl1cant``), an unexpected symbol inside a word,
  three identical consecutive letters (``aaa``, ``zzz``) or a low per-token OCR
  confidence. Legitimate codes (``Qwen3``, ``9B``, ``B2B``, ``v2``), decimals
  (``3.14``), e-mails, hyphenated compounds (``well-known``) and contractions
  (``don't``) are never suspect.

v8.1 adds a token-count gate on top of the v7 signals. A window is tokenised the
same way :func:`is_prose_window` counts words, and:

* an **empty** window (no token at all) is skipped with ``"empty window"``;
* a **signature / stamp / table fragment** - a window of four or more tokens whose
  single-character tokens (excluding ``I`` / ``a``) exceed 50%, or whose
  symbol/number-heavy tokens exceed 40% - is skipped with ``"fragment, not prose"``;
* a window whose suspect tokens exceed :data:`MAX_SUSPECT_TOKEN_FRACTION` of its
  tokens is skipped with ``"too garbled to fix safely"``; a window shorter than
  :data:`MIN_PROSE_WORDS` tokens still routes to the model when it carries exactly
  one suspect token, and is only skipped as too garbled when it has two or more.

v8.2 adds a short-window fragment guard. A window shorter than
:data:`MIN_PROSE_WORDS` tokens must contain at least
:data:`MIN_SHORT_WINDOW_REAL_WORDS` **real words** - tokens that are purely ASCII
alphabetic and at least :data:`MIN_REAL_WORD_CHARS` characters long - or it is
skipped with ``"fragment, not prose"`` even when it carries a single suspect
token. This catches short OCR / signature fragments such as ``(wd 8ews20))``,
``2e)e3s rin`` and ``| Mana ire\u00e9tor``.

The pass is **no-drop**: every window that is not sent keeps its original text,
so a unit whose windows are all skipped has ``cleaned_text == raw_text`` and is
still chunked and indexed exactly like any other unit.
"""
from __future__ import annotations

import logging
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from .base import MIXED, NATIVE, OCR

logger = logging.getLogger(__name__)

#: Cleanup statuses recorded per unit in the audit file.
STATUS_SKIPPED = "skipped"
STATUS_APPLIED = "applied"
STATUS_DISCARDED = "discarded"

# --- gates ------------------------------------------------------------------
#: Mean tesseract word confidence below which a page is sent to the model.
MIN_MEAN_CONFIDENCE = 70.0
#: A word counts as "low confidence" below this value.
LOW_CONFIDENCE = 60.0
#: Share of low-confidence words above which a page is sent to the model.
MAX_LOW_CONFIDENCE_FRACTION = 0.20
#: Share of garbled tokens above which a page is sent to the model.
MAX_GARBLED_TOKEN_FRACTION = 0.15
#: Shorter tokens are never called garbled: too little to judge.
MIN_GARBLED_TOKEN_CHARS = 4

# --- safety checks ----------------------------------------------------------
#: Accepted absolute difference in word count between raw and corrected text.
MAX_WORD_COUNT_DELTA = 2
#: Accepted relative change in character length (must stay *below* this).
MAX_LENGTH_CHANGE_RATIO = 0.10

#: Fallback cap on the text of ONE sentence sent to the model; mirrors
#: ``llm_enrichment.MAX_SPELLING_CHARS`` and is used only when that module is
#: unavailable.
MAX_SPELLING_CHARS = 2400

# --- sentence / window cleanup ----------------------------------------------
#: A sentence (or segment) longer than this many words is cut into windows of at
#: most this many words, so one request never carries a huge block.
MAX_WINDOW_WORDS = 40
#: A unit with more windows than this is walked in batches of this size, so a
#: long OCR page never becomes one huge request. The batches reuse the single
#: backend the cleaner already holds - nothing is loaded or unloaded per batch.
SENTENCE_BATCH_SIZE = 20
#: A window with fewer words than this is never sent: too little to judge.
MIN_PROSE_WORDS = 5
#: A window with fewer letters-only words than this is never sent (tables, codes).
MIN_PROSE_ALPHABETIC_WORDS = 3
#: A window whose non-alphanumeric symbol share exceeds this is never sent.
MAX_SYMBOL_RATIO = 0.30
#: Per-unit sentence/window counters recorded in the logs and the audit metadata.
SENTENCES_APPLIED = "applied_sentences"
SENTENCES_SKIPPED = "skipped_sentences"
SENTENCES_DISCARDED = "discarded_sentences"
#: Why a window was skipped without being sent to the model.
PROSE_SKIP_REASON = "not prose text"
WINDOW_TOO_LONG_REASON = "window too long for the spelling pass"
#: v7: a window in a non-Latin script is never sent to the model.
NON_ENGLISH_SCRIPT_REASON = "non-English script"
#: v7: a prose window with no structural suspect signal is never sent.
NO_SUSPECT_SIGNAL_REASON = "no spelling suspect found"

# --- v7 window gate: structural suspect signals -----------------------------
#: A per-token OCR confidence below this makes a window suspect.
SUSPECT_TOKEN_CONFIDENCE = 70.0
#: Non-Latin script ranges (inclusive) Step 1B never sends to the model.
NON_LATIN_SCRIPT_RANGES = (
    (0x0900, 0x097F),   # Devanagari (Hindi, Marathi, ...)
    (0x0980, 0x09FF),   # Bengali
    (0x0A00, 0x0A7F),   # Gurmukhi (Punjabi)
    (0x0A80, 0x0AFF),   # Gujarati
    (0x0B00, 0x0B7F),   # Odia (Oriya)
    (0x0B80, 0x0BFF),   # Tamil
    (0x0C00, 0x0C7F),   # Telugu
    (0x0C80, 0x0CFF),   # Kannada
    (0x0D00, 0x0D7F),   # Malayalam
)
#: The suspect-signal labels recorded as the reason a window was sent.
SIGNAL_DIACRITIC = "Latin diacritic inside a word"
SIGNAL_FUSED_DIGIT = "digit fused inside a word"
SIGNAL_UNEXPECTED_SYMBOL = "unexpected symbol inside a word"
SIGNAL_REPEATED_LETTERS = "repeated letters"
SIGNAL_LOW_CONFIDENCE = "low OCR confidence"

# --- v8.1 window gate: token counts, fragments and too-garbled windows -------
#: A window with no word token at all is never sent.
EMPTY_WINDOW_REASON = "empty window"
#: A window with too many suspect tokens to fix safely is never sent.
TOO_GARBLED_REASON = "too garbled to fix safely"
#: A signature / stamp / table fragment is never sent.
FRAGMENT_SKIP_REASON = "fragment, not prose"
#: Share of suspect tokens above which a window is too garbled to fix.
MAX_SUSPECT_TOKEN_FRACTION = 0.30
#: A short window (< MIN_PROSE_WORDS tokens) still routes with this many suspect
#: tokens; two or more make it too garbled.
MAX_SHORT_WINDOW_SUSPECTS = 1
#: The fragment gate only applies from this many tokens up.
MIN_FRAGMENT_TOKENS = 4
#: Share of single-character tokens above which a window is a fragment.
MAX_SINGLE_CHAR_FRACTION = 0.50
#: Share of symbol/number-heavy tokens above which a window is a fragment.
MAX_SYMBOLIC_TOKEN_FRACTION = 0.40
#: Single-character tokens that are ordinary prose, never fragments.
PROSE_SINGLE_CHARS = frozenset({"i", "a"})
#: v8.2: a short window (< MIN_PROSE_WORDS tokens) needs this many real words.
MIN_SHORT_WINDOW_REAL_WORDS = 2
#: A "real word" is purely ASCII alphabetic and at least this long.
MIN_REAL_WORD_CHARS = 3
#: Punctuation stripped from the edges of a token before it is judged.
_TOKEN_TRIM_CHARS = (" \t\r\n.,;:!?()[]{}\"'*\u2018\u2019\u201c\u201d"
                     "\u2013\u2014\u2026\u00ab\u00bb")

#: Any character of a non-Latin script Step 1B leaves alone.
_NON_LATIN_SCRIPT_RE = re.compile(
    r"[\u0900-\u097F\u0980-\u09FF\u0A00-\u0A7F\u0A80-\u0AFF\u0B00-\u0B7F"
    r"\u0B80-\u0BFF\u0C00-\u0C7F\u0C80-\u0CFF\u0D00-\u0D7F]"
)
#: A Latin letter carrying a diacritic ("ca\u00e9e", "r\u00e9sum\u00e9").
_LATIN_DIACRITIC_RE = re.compile(r"[\u00C0-\u00FF\u0100-\u017F]")
#: Three identical consecutive letters ("aaa", "zzz"); "ee"/"ll"/"oo" are normal.
_REPEATED_LETTERS_RE = re.compile(r"([A-Za-z])\1\1")
#: Legitimate code / model numbers: the digit is a suffix, a prefix or a single
#: separator between single letters ("Qwen3", "v2", "9B", "B2B").
_CODE_PATTERNS = (
    re.compile(r"^[A-Za-z]+\d+$"),
    re.compile(r"^\d+[A-Za-z]+$"),
    re.compile(r"^[A-Za-z]\d+[A-Za-z]$"),
)
#: A number, a decimal or a percentage ("42", "3.14", "10%").
_DECIMAL_RE = re.compile(r"^\d+(?:[.,]\d+)?%?$")
#: An e-mail address ("user1@example.com").
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
#: Characters that are legitimate *inside* a word; anything else inside one is
#: "unexpected". Hyphens (compounds), apostrophes (contractions), periods and
#: commas (decimals, lists), slashes, at-signs (e-mails), percents and the usual
#: sentence punctuation are all deliberately allowed.
_ALLOWED_IN_WORD = frozenset("-'.,/@%&:;!?\"()\u2019")

#: One token: letters/digits plus the joiners an identifier may contain.
_TOKEN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9'\-_./]*")
#: A whitespace-delimited token that carries at least one digit.
_NUMERIC_TOKEN_RE = re.compile(r"[^\s]*\d[^\s]*")
_NUMERIC_TRIM_CHARS = " \t\r\n.,;:!?()[]{}\"'*"

#: End of a sentence: a run of terminators, any closing quotes/brackets, then the
#: whitespace that follows (or the end of the text). The whitespace stays part of
#: the sentence, so re-joining the pieces reproduces the original text exactly.
_SENTENCE_END_RE = re.compile(
    r"[.!?\u2026\u0964\u0965]+[\)\]}\"'\u2019\u201d\u00bb]*(?:[ \t\r\n]+|$)"
)
#: The whitespace at the very end of a sentence (kept out of the model request).
_TRAILING_WS_RE = re.compile(r"[ \t\r\n]+$")
#: The word ending just before a terminator ("Rs." / "no.").
_WORD_BEFORE_TERMINATOR_RE = re.compile(r"([A-Za-z][A-Za-z.]*)$")
#: Generic abbreviations: a period after one of them does not end a sentence.
_ABBREVIATIONS = frozenset({
    "mr", "mrs", "ms", "dr", "prof", "sr", "jr", "st", "vs", "etc", "eg", "ie",
    "rs", "inr", "no", "nos", "sec", "secs", "art", "arts", "ch", "chs", "cl",
    "cls", "para", "paras", "pp", "vol", "pt", "fig", "figs", "eq", "ref", "refs",
    "cf", "ed", "eds", "inc", "ltd", "co", "corp", "dept", "govt", "approx",
    "est", "al", "viz", "resp", "max", "min", "avg", "rev", "sq", "dia", "qty",
    "tel",
})

# --- non-prose line detection -----------------------------------------------
#: A URL (scheme or www.) anywhere in a line.
_URL_RE = re.compile(r"(?:https?|ftp)://\S+|www\.\S+", re.IGNORECASE)
#: A Windows drive path, a UNC path, a POSIX path or a bare file name.
_PATH_RE = re.compile(
    r"(?:^|[\s(\[])(?:[A-Za-z]:[\\/]|\\\\[^\s\\]+|"
    r"/(?:usr|etc|var|tmp|opt|home|bin|sbin|lib|mnt|media|srv|root|dev|proc)(?:/|\b))"
    r"|^\s*\.{1,2}[\\/]"
    r"|\S+\.(?:pdf|docx?|odt|rtf|txt|md|xlsx?|ods|csv|pptx?|odp|jpe?g|png|tiff?|webp|"
    r"bmp|heic|html?|zip|json|ya?ml|xml|db|sqlite|exe|bat|cmd|sh|py|java|kt|js|ts|"
    r"log|ini|cfg|properties)\b",
    re.IGNORECASE,
)
#: A shell / REPL / build command at the start of a line (lower-case, as typed).
_COMMAND_RE = re.compile(
    r"^\s*(?:[$>]\s|PS\s+[A-Za-z]:|C:\\[^>]*>|"
    r"(?:sudo|pip3?|python3?|git|npm|npx|yarn|pnpm|docker|gradle|javac?|adb|apt(?:-get)?|"
    r"brew|curl|wget|cmake|chmod|chown|powershell|bash|zsh|wsl)\b|\./|\.\\)"
)
#: A standalone number, page counter or range ("12", "- 12 -", "Page 12 of 40").
_COUNTER_RE = re.compile(
    r"^\s*(?:page\s+)?\d{1,5}\s*(?:of|/)\s*\d{1,5}\s*$"
    r"|^\s*(?:page|p|pp)\.?\s*\d{1,5}\s*$"
    r"|^\s*[-\u2013\u2014(\[]?\s*\d[\d.,%]*\s*[-\u2013\u2014)\]]?\s*$",
    re.IGNORECASE,
)
#: A whitespace-delimited word; windows are cut at these spans (never mid-word).
_WORD_SPAN_RE = re.compile(r"\S+")
#: A stripped line ending with one of these is not a wrapped line.
_CLAUSE_END_CHARS = ".!?:;"
#: A short structural title line ("Chapter 4", "TABLE 2", "Annexure A").
_HEADER_KEYWORD_RE = re.compile(
    r"^(?:APPENDIX|ANNEX(?:URE)?|SCHEDULE|CHAPTER|SECTION|PART|ARTICLE|CLAUSE|TABLE|"
    r"FIGURE|EXHIBIT|LIST|FORM|NOTE|SUMMARY|CONTENTS|GLOSSARY|INDEX|FOREWORD|PREFACE)\b",
    re.IGNORECASE,
)
#: A line that is only a continuation marker ("contd.", "continued").
_CONTINUATION_MARKER_RE = re.compile(r"^cont(?:d|inued|inuing)?\.?$", re.IGNORECASE)

#: The most frequent English words. Used only so that an ordinary word is never
#: mistaken for OCR noise - language structure, never domain vocabulary.
COMMON_WORDS = frozenset("""
a about above after again against all almost along already also although always am among an and
another any anything are around as at back be because been before being below best better between
both bring brought but by call called came can cannot come could day did different do does doing
done down during each early even ever every example first few find first for found from further get
give given go going good got great group had hand has have having he head help her here hers high him
his home house how however i if important in information into is it its itself just keep kind know
known land large last later learn leave left less let letter life light like line list little long
look made make making man many may me mean men might mind more most much must my name near need
never new next night no nor not now number of off often old on once one only open or order other our
out over own page paper part people place plan play point put read real really right room run said
same saw say school second see seem seen sentence set several she should show side since small so
some something still such sure take taken talk tell than that the their them then there these they
thing think this those though thought three through time to together too took top turn two under
until up upon us use used using very want was water way we well went were what when where which
while who why will with within without word words work world would write year years yes you your
""".split())


# ---------------------------------------------------------------------------
# Token classification: what must never be called a misspelling
# ---------------------------------------------------------------------------
def _is_protected(token: str) -> bool:
    """Numbers, codes, dates, model numbers, names and abbreviations.

    None of them is ever treated as garbled: a digit means a number, a code, a
    date or a model number; an upper-case letter means a name or an abbreviation;
    an internal ``-`` / ``'`` / ``_`` / ``.`` / ``/`` means a compound the model
    must not be asked to rewrite.
    """
    if any(ch.isdigit() for ch in token):
        return True
    if any(ch.isupper() for ch in token):
        return True
    return any(ch in "-_'./" for ch in token)


def _is_known(token: str, vocabulary: Set[str]) -> bool:
    """True when the word is in the document's vocabulary or the common list."""
    lowered = token.lower()
    if lowered in vocabulary or lowered in COMMON_WORDS:
        return True
    for suffix in ("s", "es", "ed", "ing", "ly", "er", "est"):
        if len(lowered) > len(suffix) + 2 and lowered.endswith(suffix):
            stem = lowered[: -len(suffix)]
            if stem in vocabulary or stem in COMMON_WORDS:
                return True
    return False


def garbled_token_ratio(text: str, vocabulary: Set[str]) -> float:
    """Share of tokens that look like OCR noise.

    Protected tokens (numbers, codes, dates, model numbers, names and
    abbreviations), short tokens and words the document itself uses are never
    counted; everything else is a candidate misspelling.
    """
    tokens = _TOKEN_RE.findall(text or "")
    if not tokens:
        return 0.0
    garbled = 0
    for token in tokens:
        if _is_protected(token) or len(token) < MIN_GARBLED_TOKEN_CHARS:
            continue
        if _is_known(token, vocabulary):
            continue
        garbled += 1
    return garbled / len(tokens)


def document_vocabulary(units) -> Set[str]:
    """The words the document itself uses: native tokens plus repeated tokens.

    Built from the extracted units only - never a compiled-in domain word list -
    so a word the pack writes anywhere (or writes twice) is treated as real.
    """
    counts: Dict[str, int] = {}
    vocabulary: Set[str] = set()
    for unit in units:
        text = getattr(unit, "text", "") or ""
        tokens = _TOKEN_RE.findall(text)
        for token in tokens:
            lowered = token.lower()
            counts[lowered] = counts.get(lowered, 0) + 1
        if getattr(unit, "source", "") == NATIVE:
            vocabulary.update(token.lower() for token in tokens)
    vocabulary.update(word for word, count in counts.items() if count >= 2)
    return vocabulary


def confidence_stats(confidences) -> Tuple[Optional[float], Optional[float]]:
    """``(mean confidence, share below LOW_CONFIDENCE)``, or ``(None, None)``."""
    values = []
    for value in confidences or ():
        try:
            values.append(float(value))
        except (TypeError, ValueError):
            continue
    if not values:
        return None, None
    mean = sum(values) / len(values)
    low = sum(1 for value in values if value < LOW_CONFIDENCE) / len(values)
    return mean, low


def needs_cleanup(unit, vocabulary: Set[str]) -> Tuple[bool, str]:
    """Whether ``unit`` should go to the spelling pass, and why.

    Clean native units are always skipped. OCR / ``mixed`` units are selected by
    the first gate that fires, so the reason in the audit says exactly which.
    """
    if getattr(unit, "source", "") not in (OCR, MIXED):
        return False, "clean native unit"

    mean, low_fraction = confidence_stats(getattr(unit, "confidences", ()))
    if mean is not None and mean < MIN_MEAN_CONFIDENCE:
        return True, f"mean OCR confidence {mean:.1f} < {MIN_MEAN_CONFIDENCE:.0f}"
    if low_fraction is not None and low_fraction > MAX_LOW_CONFIDENCE_FRACTION:
        return True, (f"{low_fraction:.0%} of words below "
                      f"{LOW_CONFIDENCE:.0f} confidence")

    ratio = garbled_token_ratio(getattr(unit, "text", ""), vocabulary)
    if ratio > MAX_GARBLED_TOKEN_FRACTION:
        return True, f"{ratio:.0%} of tokens look garbled"
    return False, "text looks clean"


# ---------------------------------------------------------------------------
# Python safety checks for one correction
# ---------------------------------------------------------------------------
def numeric_tokens(text: str) -> List[str]:
    """Every whitespace token carrying a digit (numbers, dates, codes, models)."""
    tokens: List[str] = []
    for token in _NUMERIC_TOKEN_RE.findall(text or ""):
        cleaned = token.strip(_NUMERIC_TRIM_CHARS)
        if cleaned:
            tokens.append(cleaned)
    return tokens


def accept_correction(raw_text: str, corrected: str) -> Tuple[bool, str]:
    """The Python safety checks for one spelling correction.

    A correction is accepted only when it keeps the word count within
    :data:`MAX_WORD_COUNT_DELTA`, still contains every numeric token of the raw
    text unchanged, and changes the character length by less than
    :data:`MAX_LENGTH_CHANGE_RATIO`. Anything else is discarded and the raw text
    is kept.
    """
    raw_text = raw_text or ""
    corrected = corrected or ""
    if not corrected.strip():
        return False, "empty correction"

    delta = abs(len(corrected.split()) - len(raw_text.split()))
    if delta > MAX_WORD_COUNT_DELTA:
        return False, f"word count changed by {delta}"

    for token in numeric_tokens(raw_text):
        if token not in corrected:
            return False, f"numeric token missing or changed: {token}"

    if raw_text:
        change = abs(len(corrected) - len(raw_text)) / len(raw_text)
        if change >= MAX_LENGTH_CHANGE_RATIO:
            return False, f"length changed by {change:.0%}"
    return True, ""


# ---------------------------------------------------------------------------
# Sentence splitting: keep every character, so re-joining rebuilds the unit
# ---------------------------------------------------------------------------
def _ends_abbreviation(text: str, terminator_index: int) -> bool:
    """True when the terminator merely closes an abbreviation ("Rs.", "no.")."""
    match = _WORD_BEFORE_TERMINATOR_RE.search(text[:terminator_index])
    if not match:
        return False
    word = match.group(1).rstrip(".").lower()
    if not word:
        return False
    if len(word) == 1 or "." in word:
        return True                      # a single initial ("A.") or "e.g"
    return word in _ABBREVIATIONS


def split_sentences(text: str) -> List[str]:
    """Split ``text`` into sentences, preserving every character exactly.

    Each piece keeps the sentence's own punctuation **and** the whitespace that
    follows it, so ``"".join(split_sentences(text)) == text`` and re-joining the
    (possibly corrected) pieces rebuilds the unit with its original line breaks
    and spacing intact. A period that only closes an abbreviation (``Rs.``,
    ``no.``, ``e.g.``) is not treated as a sentence end.
    """
    if not text:
        return []
    pieces: List[str] = []
    start = 0
    for match in _SENTENCE_END_RE.finditer(text):
        end = match.end()
        if end <= start or _ends_abbreviation(text, match.start()):
            continue
        pieces.append(text[start:end])
        start = end
    if start < len(text):
        pieces.append(text[start:])
    return pieces or [text]


def _split_trailing_whitespace(piece: str) -> Tuple[str, str]:
    """Split one sentence into ``(body, separator)`` at its trailing whitespace.

    Only the body is sent to the model; the separator (the original newlines and
    spaces) is re-attached afterwards, so the unit's formatting never changes.
    """
    match = _TRAILING_WS_RE.search(piece)
    if not match:
        return piece, ""
    return piece[: match.start()], piece[match.start():]


# ---------------------------------------------------------------------------
# Non-prose lines: never glued onto a neighbour, never sent to the model
# ---------------------------------------------------------------------------
def is_non_prose_line(text: str) -> bool:
    """True for a line that is not prose.

    A URL, a Windows/UNC/POSIX path or bare file name, a code/command line and a
    standalone number/page counter are all non-prose: they are carried through
    the cleanup exactly as extracted and never sent to the model.
    """
    stripped = (text or "").strip()
    if not stripped:
        return True
    if _URL_RE.search(stripped):
        return True
    if _PATH_RE.search(stripped):
        return True
    if _COMMAND_RE.match(stripped):
        return True
    return bool(_COUNTER_RE.match(stripped))


def _is_standalone_header(text: str) -> bool:
    """True for a short header/marker line that must not be glued onto the previous line."""
    stripped = (text or "").strip()
    if not stripped:
        return False
    if _HEADER_KEYWORD_RE.match(stripped):
        return True
    if _CONTINUATION_MARKER_RE.match(stripped):
        return True
    return is_non_prose_line(stripped)


def _starts_continuation(text: str) -> bool:
    """True when a line reads as the continuation of the previous one.

    A wrapped line continues in lower case or after a comma; an upper-case start
    (or a digit) begins something new and is never glued on.
    """
    stripped = (text or "").strip()
    if not stripped:
        return False
    return stripped[0] == "," or stripped[0].islower()


def _line_ending(line: str) -> str:
    """The line's own line break (``"\\n"``, ``"\\r\\n"`` or ``""``)."""
    return line[len(line.rstrip("\r\n")):]


# ---------------------------------------------------------------------------
# Wrapped-line rejoining: give the model whole sentences, not line fragments
# ---------------------------------------------------------------------------
def rejoin_wrapped_lines(text: str) -> str:
    """Rejoin wrapped prose lines into whole sentences.

    A line whose stripped text does not end with ``. ! ? : ;`` is a soft wrap when
    the next line continues it - it starts with a lower-case letter or a comma -
    and neither line is a URL, a file/UNC path, a code/command line, a standalone
    number/page counter or a header. The wrap is replaced by a single space; every
    other line is carried through byte for byte, so nothing is lost.
    """
    lines = text.splitlines(keepends=True)
    if len(lines) < 2:
        return text
    out: List[str] = []
    index = 0
    while index < len(lines):
        end = index
        while end + 1 < len(lines) and _wraps_into(lines, end):
            end += 1
        if end == index:
            out.append(lines[index])                  # not wrapped: byte for byte
        else:
            joined = lines[index].rstrip("\r\n").rstrip()
            for position in range(index + 1, end + 1):
                joined += " " + lines[position].strip()
            out.append(joined + _line_ending(lines[end]))
        index = end + 1
    return "".join(out)


def _wraps_into(lines: List[str], index: int) -> bool:
    """True when ``lines[index + 1]`` continues the wrapped line ``lines[index]``."""
    tail = lines[index].rstrip("\r\n").rstrip()
    nxt = lines[index + 1].strip()
    if not tail or not nxt:
        return False
    if tail[-1] in _CLAUSE_END_CHARS:
        return False                                  # the line already ended
    if not _starts_continuation(nxt):
        return False
    if is_non_prose_line(tail) or _is_standalone_header(nxt):
        return False
    return True


# ---------------------------------------------------------------------------
# Windows and the prose-only gate
# ---------------------------------------------------------------------------
def split_windows(text: str, limit: int = MAX_WINDOW_WORDS) -> List[str]:
    """Split one sentence into windows of at most ``limit`` words.

    The cuts are made at word starts and every window is a contiguous slice of
    ``text``, so ``"".join(split_windows(text)) == text`` - no character is
    duplicated or dropped, and no word is ever cut in half.
    """
    words = list(_WORD_SPAN_RE.finditer(text or ""))
    if limit <= 0 or len(words) <= limit:
        return [text]
    windows: List[str] = []
    start = 0
    for index in range(limit, len(words), limit):
        cut = words[index].start()
        if cut <= start:
            continue
        windows.append(text[start:cut])
        start = cut
    windows.append(text[start:])
    return [window for window in windows if window]


def is_prose_window(text: str) -> bool:
    """True when a window is prose worth a spelling request.

    A window is never sent when it is a URL, a path, a code/command line or a
    standalone number/page counter, when more than :data:`MAX_SYMBOL_RATIO` of its
    characters are non-alphanumeric symbols, when it has fewer than
    :data:`MIN_PROSE_WORDS` words, or when it has fewer than
    :data:`MIN_PROSE_ALPHABETIC_WORDS` letters-only words.
    """
    stripped = (text or "").strip()
    if not stripped or is_non_prose_line(stripped):
        return False
    words = stripped.split()
    if len(words) < MIN_PROSE_WORDS:
        return False
    if sum(1 for word in words if word.isalpha()) < MIN_PROSE_ALPHABETIC_WORDS:
        return False
    visible = [ch for ch in stripped if not ch.isspace()]
    symbols = sum(1 for ch in visible if not ch.isalnum())
    return symbols / len(visible) <= MAX_SYMBOL_RATIO


# ---------------------------------------------------------------------------
# v7 window gate: which windows actually reach the model
# ---------------------------------------------------------------------------
def has_non_latin_script(text: str) -> bool:
    """True when ``text`` carries a character of a non-Latin script.

    Kannada, Devanagari, Tamil, Telugu, Malayalam, Bengali, Gujarati, Gurmukhi
    (Punjabi) and Odia are the scripts Step 1B leaves entirely alone.
    """
    return bool(_NON_LATIN_SCRIPT_RE.search(text or ""))


def _is_code_or_number(token: str) -> bool:
    """True for a legitimate code / model number / number / decimal."""
    if _DECIMAL_RE.match(token):
        return True
    return any(pattern.match(token) for pattern in _CODE_PATTERNS)


def _has_latin_diacritic(token: str) -> bool:
    """True when a word carries a Latin diacritic ("ca\u00e9e", "r\u00e9sum\u00e9")."""
    return (bool(_LATIN_DIACRITIC_RE.search(token))
            and any(ch.isalpha() for ch in token))


def _has_fused_digit(token: str) -> bool:
    """True when a digit is fused inside a word ("appl1cant", "g0vernment").

    Codes (``Qwen3``, ``9B``, ``B2B``, ``v2``), decimals (``3.14``) and e-mails
    are legitimate and never count as fused; surrounding punctuation (``Qwen3.``)
    is ignored before classifying.
    """
    core = token.strip(_NUMERIC_TRIM_CHARS)
    if not any(ch.isdigit() for ch in core):
        return False
    if not any(ch.isalpha() for ch in core):
        return False
    if _EMAIL_RE.match(core) or _is_code_or_number(core):
        return False
    return True


def _has_unexpected_symbol(token: str) -> bool:
    """True when a symbol that is never part of a word sits inside one."""
    for index, ch in enumerate(token):
        if ch.isalnum() or ch in _ALLOWED_IN_WORD:
            continue
        before = any(previous.isalnum() for previous in token[:index])
        after = any(following.isalnum() for following in token[index + 1:])
        if before and after:
            return True
    return False


def _has_repeated_letters(token: str) -> bool:
    """True for three identical consecutive letters ("aaa", "zzz")."""
    return bool(_REPEATED_LETTERS_RE.search(token))


def _has_low_confidence(confidences) -> bool:
    """True when any available per-token OCR confidence is below the gate."""
    for value in confidences or ():
        try:
            if float(value) < SUSPECT_TOKEN_CONFIDENCE:
                return True
        except (TypeError, ValueError):
            continue
    return False


# ---------------------------------------------------------------------------
# v8.1 token counts: how many words a window has and how many look suspect
# ---------------------------------------------------------------------------
def window_tokens(text: str) -> List[str]:
    """The window's word tokens, matching :func:`is_prose_window`'s words.

    Whitespace-delimited, with surrounding punctuation stripped; a piece that is
    only punctuation is not a token, so an empty or punctuation-only window has
    no tokens at all.
    """
    tokens: List[str] = []
    for raw in (text or "").split():
        token = raw.strip(_TOKEN_TRIM_CHARS)
        if token:
            tokens.append(token)
    return tokens


def _is_suspect_token(token: str) -> bool:
    """True when ONE token carries a v7 structural suspect signal."""
    return (_has_latin_diacritic(token) or _has_fused_digit(token)
            or _has_unexpected_symbol(token) or _has_repeated_letters(token))


def suspect_tokens(window: str, confidences=()) -> int:
    """How many of the window's tokens carry a suspect signal (v8.1).

    The v7 structural signals are reused unchanged - no separate detector and no
    domain word list. A window-level low OCR confidence counts as a single suspect
    token (it is never a per-token claim), so an uncertain window is still routed.
    """
    count = sum(1 for token in window_tokens(window) if _is_suspect_token(token))
    if count == 0 and _has_low_confidence(confidences):
        return 1
    return count


def _is_real_word(token: str) -> bool:
    """True for a purely ASCII alphabetic word of at least three characters.

    The one-letter prose words ``I`` / ``a`` and any token carrying a digit, a
    symbol or a non-ASCII letter (``ca\u00e9e``) are all excluded by the length and
    ``isascii`` / ``isalpha`` tests.
    """
    return (token.isascii() and token.isalpha()
            and len(token) >= MIN_REAL_WORD_CHARS)


def real_words(window: str) -> int:
    """How many of the window's tokens are real ASCII words (v8.2).

    A window shorter than :data:`MIN_PROSE_WORDS` tokens is only prose when it has
    at least :data:`MIN_SHORT_WINDOW_REAL_WORDS` of these; otherwise it is an OCR
    or signature fragment.
    """
    return sum(1 for token in window_tokens(window) if _is_real_word(token))


def _is_single_char_fragment(token: str) -> bool:
    """True for a lone character that is not ordinary prose ("I" / "a")."""
    return len(token) == 1 and token.lower() not in PROSE_SINGLE_CHARS


def _is_symbolic_token(token: str) -> bool:
    """True for a symbol/number-heavy token ("42", "12/03", "3.14", "###")."""
    letters = sum(1 for ch in token if ch.isalpha())
    return letters * 2 < len(token)


def is_fragment(tokens) -> bool:
    """True when a window reads as a signature / stamp / table fragment.

    A fragment is a window of at least :data:`MIN_FRAGMENT_TOKENS` tokens whose
    single-character tokens (excluding ``I`` / ``a``) exceed
    :data:`MAX_SINGLE_CHAR_FRACTION`, or whose symbol/number-heavy tokens exceed
    :data:`MAX_SYMBOLIC_TOKEN_FRACTION`. It is never sent to the model.
    """
    total = len(tokens)
    if total < MIN_FRAGMENT_TOKENS:
        return False
    singles = sum(1 for token in tokens if _is_single_char_fragment(token))
    if singles / total > MAX_SINGLE_CHAR_FRACTION:
        return True
    symbolic = sum(1 for token in tokens if _is_symbolic_token(token))
    return symbolic / total > MAX_SYMBOLIC_TOKEN_FRACTION


def too_garbled(total: int, suspects: int) -> bool:
    """True when the suspect share makes a window unsafe to fix (v8.1).

    A window with :data:`MIN_PROSE_WORDS` tokens or more is too garbled as soon as
    more than :data:`MAX_SUSPECT_TOKEN_FRACTION` of its tokens are suspect. A
    shorter window is only too garbled when it carries at least two suspect
    tokens, so a single suspect in a short window still reaches the model.
    """
    if total <= 0:
        return False
    if total < MIN_PROSE_WORDS:
        return (suspects > MAX_SHORT_WINDOW_SUSPECTS
                and suspects / total > MAX_SUSPECT_TOKEN_FRACTION)
    return suspects / total > MAX_SUSPECT_TOKEN_FRACTION


def suspect_signal(window: str, confidences=()) -> str:
    """The first structural suspect signal in ``window``, or ``""``.

    Structural only - no domain word list is consulted. A Latin diacritic inside
    a word, a digit fused inside a word, an unexpected symbol inside a word,
    three identical consecutive letters, or a low per-token OCR confidence makes
    a window suspect; legitimate codes (``Qwen3``, ``9B``, ``B2B``, ``v2``),
    decimals (``3.14``), e-mails, hyphenated compounds (``well-known``) and
    contractions (``don't``) never do.
    """
    tokens = window_tokens(window)
    if any(_has_latin_diacritic(token) for token in tokens):
        return SIGNAL_DIACRITIC
    if any(_has_fused_digit(token) for token in tokens):
        return SIGNAL_FUSED_DIGIT
    if any(_has_unexpected_symbol(token) for token in tokens):
        return SIGNAL_UNEXPECTED_SYMBOL
    if any(_has_repeated_letters(token) for token in tokens):
        return SIGNAL_REPEATED_LETTERS
    if _has_low_confidence(confidences):
        return SIGNAL_LOW_CONFIDENCE
    return ""


def needs_fix(window: str, confidences=()) -> Tuple[bool, str]:
    """Whether ONE window should be sent to the model, and why (v8.2).

    The order is fixed:

    1. an empty window (no token at all) is never sent -
       :data:`EMPTY_WINDOW_REASON`;
    2. a non-Latin window is never sent - :data:`NON_ENGLISH_SCRIPT_REASON`;
    3. a window that fails the existing prose checks is never sent -
       :data:`PROSE_SKIP_REASON` (a window shorter than :data:`MIN_PROSE_WORDS`
       tokens is judged by the rules below instead, since it can never satisfy the
       word-count check);
    4. a signature / stamp / table fragment is never sent -
       :data:`FRAGMENT_SKIP_REASON`;
    5. a window that is too garbled to fix safely is never sent -
       :data:`TOO_GARBLED_REASON` (for a short window this always wins when it has
       two or more suspects, since the ratio gate is then exceeded);
    6. a short window (< :data:`MIN_PROSE_WORDS` tokens) with fewer than
       :data:`MIN_SHORT_WINDOW_REAL_WORDS` real words is an OCR / signature
       fragment, never sent - :data:`FRAGMENT_SKIP_REASON`;
    7. otherwise a prose-eligible window is sent when it carries at least one
       suspect token, and left untouched (:data:`NO_SUSPECT_SIGNAL_REASON`) when it
       does not.

    Nothing is ever dropped: the caller keeps the original text of every window
    this returns ``False`` for.
    """
    text = window or ""
    tokens = window_tokens(text)
    total = len(tokens)
    if total == 0:
        return False, EMPTY_WINDOW_REASON
    if has_non_latin_script(text):
        return False, NON_ENGLISH_SCRIPT_REASON
    if total >= MIN_PROSE_WORDS:
        if not is_prose_window(text):
            return False, PROSE_SKIP_REASON
    elif is_non_prose_line(text.strip()):
        return False, PROSE_SKIP_REASON
    if is_fragment(tokens):
        return False, FRAGMENT_SKIP_REASON
    suspects = suspect_tokens(text, confidences)
    if too_garbled(total, suspects):
        return False, TOO_GARBLED_REASON
    if total < MIN_PROSE_WORDS and real_words(text) < MIN_SHORT_WINDOW_REAL_WORDS:
        return False, FRAGMENT_SKIP_REASON
    if suspects > 0:
        return True, suspect_signal(text, confidences)
    return False, NO_SUSPECT_SIGNAL_REASON


# ---------------------------------------------------------------------------
# The LLM module and its backend
# ---------------------------------------------------------------------------
_LLM_MODULE_PATH = (Path(__file__).resolve().parents[3] / "creator-portal" / "backend"
                    / "app" / "services" / "llm_enrichment.py")
_LLM_MODULE: Optional[Any] = None


def load_llm_module() -> Optional[Any]:
    """Return ``llm_enrichment``: the portal's copy, else loaded by path.

    ``llm_enrichment`` is stdlib-only by design, so the standalone CLI can load
    it by path exactly like ``rebuild_pack.py`` does. When the portal already
    imported it, that instance is reused - which is what keeps the loaded
    ``LocalGGUFBackend`` singleton the single model in RAM.
    """
    global _LLM_MODULE
    if _LLM_MODULE is not None:
        return _LLM_MODULE
    existing = sys.modules.get("app.services.llm_enrichment")
    if existing is not None and hasattr(existing, "correct_spelling"):
        _LLM_MODULE = existing
        return _LLM_MODULE
    if not _LLM_MODULE_PATH.is_file():
        return None
    import importlib.util
    spec = importlib.util.spec_from_file_location("llm_enrichment", _LLM_MODULE_PATH)
    if spec is None or spec.loader is None:
        return None
    module = importlib.util.module_from_spec(spec)
    sys.modules.setdefault("llm_enrichment", module)
    try:
        spec.loader.exec_module(module)
    except Exception as exc:  # noqa: BLE001 - the pass is optional, never fatal
        logger.warning(f"Could not load llm_enrichment for the spelling pass: {exc}")
        return None
    _LLM_MODULE = module
    return _LLM_MODULE


@dataclass
class UnitCleanup:
    """The Step 1B outcome for one unit."""

    status: str
    cleaned_text: str
    reason: str = ""
    # Per-window outcome of the cleanup (all 0 for a unit never sent anywhere).
    applied_sentences: int = 0
    skipped_sentences: int = 0
    discarded_sentences: int = 0


class _FallbackConfig:
    """Used only when ``llm_enrichment`` cannot be loaded: nothing is enabled."""

    enabled = False
    max_tokens = 768


class SpellingCleaner:
    """Step 1B: selective, spelling-only cleanup of one build's OCR text.

    One instance per build. The backend is the caller's process-wide
    ``LocalGGUFBackend`` (or, standalone, the one loaded here on first use); it is
    never loaded per unit, never reloaded per chunk and never unloaded between
    units.
    """

    def __init__(self, backend: Optional[Any] = None, config: Optional[Any] = None,
                 on_log: Optional[Callable[[str], None]] = None,
                 on_window: Optional[Callable[[Dict[str, Any]], None]] = None) -> None:
        self._backend = backend
        self._backend_resolved = backend is not None
        self._config = config
        self._module: Optional[Any] = None
        self._on_log = on_log or logger.info
        # Optional live observer for the portal's Step 1B diff view: one call per
        # window that was actually corrected, with ``original``/``corrected``.
        self._on_window = on_window
        self.counters: Dict[str, int] = {
            STATUS_SKIPPED: 0, STATUS_APPLIED: 0, STATUS_DISCARDED: 0,
        }
        # Sentence-level totals, reported by summary() and the audit metadata.
        self.sentence_counters: Dict[str, int] = {
            SENTENCES_APPLIED: 0, SENTENCES_SKIPPED: 0, SENTENCES_DISCARDED: 0,
        }

    # -- configuration -----------------------------------------------------
    def _settings(self) -> Any:
        """The enrichment config: the caller's, else the env/settings defaults."""
        if self._config is None:
            module = load_llm_module()
            self._config = (module.EnrichmentConfig.from_settings(None)
                            if module is not None else _FallbackConfig())
        return self._config

    def _corrector(self) -> Optional[Callable[..., Tuple[Optional[str], str]]]:
        """The ``correct_spelling`` callable, or ``None`` when unavailable."""
        if self._module is None:
            self._module = load_llm_module()
        return getattr(self._module, "correct_spelling", None) if self._module else None

    def _resolve_backend(self) -> Optional[Any]:
        """The one backend this cleaner uses, loaded at most once."""
        if self._backend is not None:
            return self._backend
        if self._backend_resolved:
            return None
        self._backend_resolved = True
        config = self._settings()
        if not getattr(config, "enabled", False):
            # Tests only: enrichment is switched off, so no model is loaded.
            return None
        module = load_llm_module()
        if module is None:
            return None
        backend, error = module.load_local_backend(config)
        if error:
            self._on_log(f"Step 1B: the local model is unavailable ({error}); "
                         f"the raw text is kept.")
            return None
        self._backend = backend
        return backend

    def _max_chars(self) -> int:
        """The longest text one spelling request may carry."""
        module = self._module or load_llm_module()
        value = getattr(module, "MAX_SPELLING_CHARS", None) if module else None
        return int(value) if value else MAX_SPELLING_CHARS

    # -- the pass ----------------------------------------------------------
    def clean(self, units, document: str = "") -> List[UnitCleanup]:
        """Clean one document's units; one result per unit, in order."""
        units = list(units)
        if not units:
            return []
        vocabulary = document_vocabulary(units)
        return [self._clean_unit(unit, vocabulary, document) for unit in units]

    def _clean_unit(self, unit, vocabulary: Set[str], document: str = "") -> UnitCleanup:
        raw = getattr(unit, "text", "") or ""
        candidate, reason = needs_cleanup(unit, vocabulary)
        if not candidate:
            return self._record(STATUS_SKIPPED, raw, reason)

        # Resolve the corrector and the ONE backend once per unit; every window
        # and every batch below reuses them, so the model is never reloaded.
        corrector = self._corrector()
        backend = self._resolve_backend()
        if corrector is None or backend is None:
            return self._record(STATUS_SKIPPED, raw, "no local model available")

        # Rejoin wrapped prose lines first, then split into sentences, then cut any
        # sentence that is still longer than MAX_WINDOW_WORDS into windows.
        sentences = split_sentences(rejoin_wrapped_lines(raw))
        windows = [window for sentence in sentences for window in split_windows(sentence)]
        if not windows:
            return self._record(STATUS_SKIPPED, raw, "no sentence to clean")

        applied, skipped, discarded, pieces, discard_reason, skip_reason = (
            self._clean_windows(windows, getattr(unit, "confidences", ()),
                                corrector, backend, document,
                                getattr(unit, "page", 0))
        )
        if applied:
            return self._record(STATUS_APPLIED, "".join(pieces), reason,
                                applied=applied, skipped=skipped, discarded=discarded)
        if discarded:
            # A failed window keeps its raw text, and so does the whole unit when
            # no other window could be cleaned.
            return self._record(STATUS_DISCARDED, raw, discard_reason,
                                applied=applied, skipped=skipped, discarded=discarded)
        return self._record(STATUS_SKIPPED, raw, skip_reason or "no correction applied",
                            applied=applied, skipped=skipped, discarded=discarded)

    def _clean_windows(self, windows: List[str], confidences, corrector,
                       backend, document: str = "", page: int = 0
                       ) -> Tuple[int, int, int, List[str], str, str]:
        """Clean one unit's windows, never discarding more than one at a time.

        Windows are walked in batches of :data:`SENTENCE_BATCH_SIZE`; the corrector,
        the config and the backend are the single instances the caller already
        resolved, so nothing is loaded or unloaded per window or batch. Each
        window is first passed through :func:`needs_fix` (v7): a non-Latin-script
        window, a window that is not prose, a window with no structural suspect
        signal, a window that is too long, or a window whose correction fails all
        keep their own text while the remaining windows are still cleaned.

        Returns ``(applied, skipped, discarded, pieces, discard_reason,
        skip_reason)``; ``pieces`` re-joins into the cleaned unit text (and into
        the raw text when nothing was applied).
        """
        config = self._settings()
        applied = skipped = discarded = 0
        pieces: List[str] = []
        discard_reason = ""
        skip_reason = ""
        batch_count = (len(windows) + SENTENCE_BATCH_SIZE - 1) // SENTENCE_BATCH_SIZE
        for start in range(0, len(windows), SENTENCE_BATCH_SIZE):
            batch = windows[start:start + SENTENCE_BATCH_SIZE]
            if batch_count > 1:
                self._on_log(
                    f"Step 1B: window batch {start // SENTENCE_BATCH_SIZE + 1}"
                    f"/{batch_count} ({len(batch)} window(s))."
                )
            for offset, window in enumerate(batch):
                window_index = start + offset + 1
                body, separator = _split_trailing_whitespace(window)
                if not body.strip():
                    pieces.append(window)            # whitespace only: keep verbatim
                    continue
                send, reason = needs_fix(body, confidences)
                if not send:
                    skipped += 1
                    skip_reason = reason
                    pieces.append(window)            # not sent: kept verbatim
                    continue
                if len(body) > self._max_chars():
                    skipped += 1
                    skip_reason = WINDOW_TOO_LONG_REASON
                    pieces.append(window)
                    continue
                corrected, error = corrector(body, config, backend)
                if corrected is None:
                    skipped += 1
                    skip_reason = error or "no correction returned"
                    pieces.append(window)
                    continue
                accepted, why = accept_correction(body, corrected)
                if not accepted:
                    discarded += 1
                    discard_reason = why
                    pieces.append(window)
                    continue
                applied += 1
                pieces.append(corrected + separator)
                self._emit_window(
                    document=document, page=page, window=window_index,
                    window_total=len(windows), batch=start // SENTENCE_BATCH_SIZE + 1,
                    batch_total=batch_count, original=body, corrected=corrected,
                )
        return applied, skipped, discarded, pieces, discard_reason, skip_reason

    def _emit_window(self, *, document: str, page: int, window: int, window_total: int,
                     batch: int, batch_total: int, original: str,
                     corrected: str) -> None:
        """Hand one corrected window to the live observer (never fails the pass)."""
        observer = self._on_window
        if observer is None:
            return
        try:
            observer({
                "document": document, "page": page, "window": window,
                "window_total": window_total, "batch": batch,
                "batch_total": batch_total, "original": original,
                "corrected": corrected,
            })
        except Exception as exc:  # pragma: no cover - the panel is advisory only
            logger.debug(f"Step 1B window observer failed: {exc}")

    def _record(self, status: str, text: str, reason: str, *, applied: int = 0,
                skipped: int = 0, discarded: int = 0) -> UnitCleanup:
        self.counters[status] = self.counters.get(status, 0) + 1
        self.sentence_counters[SENTENCES_APPLIED] += applied
        self.sentence_counters[SENTENCES_SKIPPED] += skipped
        self.sentence_counters[SENTENCES_DISCARDED] += discarded
        if status == STATUS_DISCARDED:
            self._on_log(f"Step 1B: discarded {discarded or 1} window(s) ({reason}); "
                         f"their raw text is kept.")
        elif status == STATUS_APPLIED:
            self._on_log(f"Step 1B: cleaned {applied} window(s) "
                         f"(skipped={skipped}, discarded={discarded}).")
        return UnitCleanup(status=status, cleaned_text=text, reason=reason,
                           applied_sentences=applied, skipped_sentences=skipped,
                           discarded_sentences=discarded)

    def summary(self) -> str:
        """One log line with the unit and sentence applied / skipped / discarded counters."""
        return ("Step 1B spelling cleanup: "
                f"applied={self.counters[STATUS_APPLIED]} "
                f"skipped={self.counters[STATUS_SKIPPED]} "
                f"discarded={self.counters[STATUS_DISCARDED]} "
                f"(sentences applied={self.sentence_counters[SENTENCES_APPLIED]} "
                f"skipped={self.sentence_counters[SENTENCES_SKIPPED]} "
                f"discarded={self.sentence_counters[SENTENCES_DISCARDED]})")


@dataclass
class _OcrUnit:
    """A minimal unit for :func:`clean_ocr_text`.

    The spelling pass needs only the text, the ``OCR`` source and the per-word
    confidences, so this stands in for the extractor's unit type.
    """

    text: str
    source: str = OCR
    confidences: Tuple[float, ...] = ()


def clean_ocr_text(text: str, confidences=(), backend: Optional[Any] = None,
                   config: Optional[Any] = None,
                   on_log: Optional[Callable[[str], None]] = None) -> str:
    """Run the Step 1B spelling-only pass on one OCR text, keeping the raw text.

    This is the hook the OCR pipeline uses *after* extraction: the text is wrapped
    in an ``OCR`` unit and handed to :class:`SpellingCleaner`, so the same gates,
    window rules and safety checks apply. The raw text is returned unchanged when
    the pass is disabled, the local model is unavailable, or the cleanup fails -
    the OCR text is never dropped.
    """
    unit = _OcrUnit(text=text, source=OCR, confidences=tuple(confidences or ()))
    cleaner = SpellingCleaner(backend=backend, config=config, on_log=on_log)
    return cleaner.clean([unit])[0].cleaned_text
