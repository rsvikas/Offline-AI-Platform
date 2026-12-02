"""Step 1B tests: mixed-page duplicate suppression + spelling-only cleanup.

Hermetic: the real cleanup code runs, but the local GGUF model is replaced by a
scripted stand-in, so nothing heavy is ever loaded.

Run with:  python tests/test_step1b_cleanup.py
"""
from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

import numpy as np
import pytest

BACKEND = Path(__file__).resolve().parents[1]
REPO = BACKEND.parents[1]
KNOWLEDGE_DB = REPO / "tools" / "knowledge_db"

if str(KNOWLEDGE_DB) not in sys.path:
    sys.path.insert(0, str(KNOWLEDGE_DB))
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from extractors import spelling  # noqa: E402
from extractors.base import ExtractedUnit, ExtractionResult, MIXED, NATIVE, OCR  # noqa: E402
from extractors.pdf import merge_ocr_text  # noqa: E402

import build_knowledge_db as builder  # noqa: E402

REQUIRED_PROMPT = (
    "You are a spelling corrector. Return the same text with only spelling errors fixed. "
    "Do not rephrase, do not add words, do not remove words, do not change word order, "
    "punctuation, numbers, dates, codes, model numbers, names, abbreviations. "
    "If unsure, keep original word."
)


def _unit(text: str, *, source: str = OCR, confidences=(), unit: str = "page 1",
          page: int = 1) -> ExtractedUnit:
    """A unit built directly, so the test controls text and confidences."""
    return ExtractedUnit(unit=unit, page=page, source=source, raw_text=text,
                         text=text, confidences=tuple(confidences))


class _FakeBackend:
    """A scripted stand-in for the loaded LocalGGUFBackend."""

    label = "local"
    model = "enrichment.gguf"

    def __init__(self, reply: str) -> None:
        self.reply = reply
        self.calls = []

    def complete(self, system, user, max_tokens):
        self.calls.append({"system": system, "user": user, "max_tokens": max_tokens})
        llm = spelling.load_llm_module()
        return llm.Completion(status=llm.STATUS_OK, text=self.reply)


class _ScriptedBackend:
    """Returns one queued reply per request, so sentence order is observable."""

    label = "local"
    model = "enrichment.gguf"

    def __init__(self, replies) -> None:
        self._replies = list(replies)
        self.calls = []

    def complete(self, system, user, max_tokens):
        self.calls.append({"system": system, "user": user, "max_tokens": max_tokens})
        llm = spelling.load_llm_module()
        reply = self._replies.pop(0) if self._replies else ""
        return llm.Completion(status=llm.STATUS_OK, text=reply)


class _FakeEmbedder:
    """Deterministic stand-in for the sentence-transformers model."""

    def encode(self, texts, show_progress_bar=False):
        return np.zeros((len(list(texts)), 384), dtype="float32")


# ---------------------------------------------------------------------------
# 1. Mixed-page duplicate suppression
# ---------------------------------------------------------------------------
def test_ocr_line_matching_the_text_layer_is_omitted():
    native = "1. Introduction\nThis section explains the process."
    ocr = "1.  Introduction\nThis section explains the process."
    assert merge_ocr_text(native, ocr) == native


def test_whitespace_and_case_are_normalised_before_comparing():
    native = "Karnataka Panchayat Raj Rules"
    ocr = "karnataka   panchayat\nraj   rules"
    assert merge_ocr_text(native, ocr) == native


def test_only_the_novel_sentence_of_a_line_is_appended():
    native = "The application must be filed in triplicate."
    ocr = "The application must be filed in triplicate. A late fee of Rs 100 applies."
    merged = merge_ocr_text(native, ocr)
    assert merged.startswith(native)
    assert "A late fee of Rs 100 applies." in merged
    assert merged.count("The application must be filed in triplicate.") == 1


def test_genuinely_new_ocr_text_is_appended():
    native = "Section 12 of the Act applies."
    ocr = "Appendix A lists the prescribed forms and their fees."
    merged = merge_ocr_text(native, ocr)
    assert "Appendix A lists the prescribed forms and their fees." in merged


def test_a_re_reading_of_the_whole_page_is_discarded():
    native = ("The applicant shall submit the form to the competent authority "
              "along with the prescribed fee.")
    ocr = ("The applicant shall submit the form to the competent authority "
           "along with the prescribed fee.")
    assert merge_ocr_text(native, ocr) == native


def test_empty_ocr_text_keeps_the_native_text():
    assert merge_ocr_text("native body", "") == "native body"


# ---------------------------------------------------------------------------
# 2. The cleanup gates
# ---------------------------------------------------------------------------
def test_the_system_prompt_is_the_documented_one():
    llm = spelling.load_llm_module()
    assert llm is not None
    assert llm.SPELLING_SYSTEM_PROMPT == REQUIRED_PROMPT


def test_native_units_are_never_selected():
    selected, reason = spelling.needs_cleanup(
        _unit("A clean sentence.", source=NATIVE, confidences=(10.0,)), set()
    )
    assert selected is False
    assert "native" in reason


def test_low_mean_confidence_selects_a_unit():
    selected, reason = spelling.needs_cleanup(
        _unit("some words here", confidences=(40.0, 45.0, 30.0)), set()
    )
    assert selected is True
    assert "mean OCR confidence" in reason


def test_many_low_confidence_words_select_a_unit():
    confidences = [95.0] * 7 + [10.0, 20.0, 30.0]      # 30% below 60, mean 72.5
    selected, reason = spelling.needs_cleanup(
        _unit("some words here", confidences=confidences), set()
    )
    assert selected is True
    assert "confidence" in reason


def test_garbled_tokens_select_a_unit():
    text = ("the qwertyzx applicant shall submlt the appllcation to the authonty "
            "wlth the prescrlbed fee and the competent offlcer")
    selected, reason = spelling.needs_cleanup(
        _unit(text, confidences=(95.0,)), set()
    )
    assert selected is True
    assert "garbled" in reason


def test_clean_ocr_text_with_good_confidence_is_not_selected():
    text = ("The applicant shall submit the form to the competent authority "
            "along with the prescribed fee for the application")
    vocabulary = {token.lower() for token in text.split()}
    selected, reason = spelling.needs_cleanup(
        _unit(text, confidences=(95.0, 96.0)), vocabulary
    )
    assert selected is False
    assert reason == "text looks clean"


def test_document_vocabulary_uses_native_and_repeated_tokens():
    units = [
        _unit("Alpha bravo charlie", source=NATIVE),
        _unit("alpha delta", source=OCR),
        _unit("echo foxtrot", source=OCR),
    ]
    vocabulary = spelling.document_vocabulary(units)
    assert {"alpha", "bravo", "charlie"} <= vocabulary    # native tokens
    assert "delta" not in vocabulary                      # seen once, not native
    assert "echo" not in vocabulary


def test_numbers_codes_dates_and_names_are_never_garbled():
    text = "Ref RDP-835/GPA/2020 dated 12/03/2021 for Model XYZ-9000 by Mr Sharma"
    for token in ("RDP-835/GPA/2020", "12/03/2021", "XYZ-9000", "Sharma", "Mr", "KMC"):
        assert spelling._is_protected(token) is True
    # 'dated' is the only ordinary word here, and the document uses it.
    assert spelling.garbled_token_ratio(text, {"dated"}) == 0.0


# ---------------------------------------------------------------------------
# 3. Post-LLM safety checks
# ---------------------------------------------------------------------------
def test_a_pure_spelling_fix_is_accepted():
    accepted, reason = spelling.accept_correction(
        "The govenment off India", "The government of India"
    )
    assert accepted is True
    assert reason == ""


def test_too_many_word_changes_are_rejected():
    accepted, reason = spelling.accept_correction(
        "one two three four five", "one two three four five six seven eight nine"
    )
    assert accepted is False
    assert "word count" in reason


def test_a_changed_numeric_token_is_rejected():
    accepted, reason = spelling.accept_correction(
        "Fee is Rs 100 as per RDP-835/GPA/2020", "Fee is Rs 200 as per RDP-835/GPA/2020"
    )
    assert accepted is False
    assert "numeric token" in reason


def test_a_large_length_change_is_rejected():
    accepted, reason = spelling.accept_correction(
        "short text here", "a considerably longer replacement sentence"
    )
    assert accepted is False
    assert "length changed" in reason


def test_an_empty_correction_is_rejected():
    accepted, _reason = spelling.accept_correction("some text", "   ")
    assert accepted is False


# ---------------------------------------------------------------------------
# 3b. Sentence splitting preserves the original formatting
# ---------------------------------------------------------------------------
def test_split_sentences_preserves_every_character():
    text = "First sentence. Second one!\nThird line\n\nFourth?  Done."
    pieces = spelling.split_sentences(text)

    assert "".join(pieces) == text           # re-joining rebuilds the unit exactly
    assert len(pieces) == 4
    assert pieces[0] == "First sentence. "   # punctuation + whitespace kept
    assert pieces[-1] == "Done."


def test_abbreviations_do_not_split_a_sentence():
    text = "Rs. 100 is due. The govenment collects it."
    pieces = spelling.split_sentences(text)

    assert "".join(pieces) == text
    assert len(pieces) == 2
    assert pieces[0] == "Rs. 100 is due. "


def test_split_trailing_whitespace_keeps_the_separator():
    assert spelling._split_trailing_whitespace("India.\n\n") == ("India.", "\n\n")
    assert spelling._split_trailing_whitespace("India.") == ("India.", "")


# ---------------------------------------------------------------------------
# 3c. Wrapped-line rejoining, 40-word windows and the prose-only gate
# ---------------------------------------------------------------------------
def test_rejoin_wrapped_lines_joins_a_soft_wrap():
    text = ("The applicant shall submit the form to the competent\nauthority along "
            "with the prescribed fee.")

    assert spelling.rejoin_wrapped_lines(text) == (
        "The applicant shall submit the form to the competent authority along with "
        "the prescribed fee."
    )


def test_rejoin_leaves_urls_and_paths_alone():
    text = "See the guide for details\nhttps://example.com/guide\nand the appendix"
    assert spelling.rejoin_wrapped_lines(text) == text

    path_text = "Open the report\n/usr/local/bin/tool\nand read it"
    assert spelling.rejoin_wrapped_lines(path_text) == path_text


def test_rejoin_leaves_commands_and_counters_alone():
    text = "Run the builder\ngradle assembleDebug\n12"
    assert spelling.rejoin_wrapped_lines(text) == text


def test_rejoin_respects_sentence_and_clause_punctuation():
    for punctuation in (".", "!", "?", ":", ";"):
        text = f"The form is due{punctuation}\nthe applicant shall pay"
        assert spelling.rejoin_wrapped_lines(text) == text


def test_split_windows_covers_the_text_exactly():
    text = " ".join(f"word{index}" for index in range(spelling.MAX_WINDOW_WORDS * 2 + 5))
    windows = spelling.split_windows(text)

    assert "".join(windows) == text                 # nothing duplicated or dropped
    assert [len(window.split()) for window in windows] == [40, 40, 5]


def test_prose_gate_rejects_non_prose_windows():
    assert spelling.is_prose_window("https://example.com/the/guide/page") is False
    assert spelling.is_prose_window("/usr/local/bin/tool") is False
    assert spelling.is_prose_window("report.pdf") is False
    assert spelling.is_prose_window("gradle assembleDebug") is False
    assert spelling.is_prose_window("Page 12 of 40") is False
    assert spelling.is_prose_window("42") is False
    assert spelling.is_prose_window("too short here") is False          # fewer than 5 words
    assert spelling.is_prose_window("12 34 56 78 90 11") is False       # no letters-only words
    assert spelling.is_prose_window("aaaa bbbb cccc #### $$$$ %%%% &&&&") is False
    assert spelling.is_prose_window("The applicant shall submit the form") is True


def test_prose_filtered_windows_count_as_skipped_not_discarded():
    raw = ("The govenment of India shall act now. "
           "gradle assembleDebug --stacktrace")
    backend = _ScriptedBackend(["The government of India shall act now."])
    cleaner = spelling.SpellingCleaner(backend=backend)
    unit = _unit(raw, confidences=(30.0,))

    results = cleaner.clean([unit])

    assert results[0].status == spelling.STATUS_APPLIED
    assert results[0].applied_sentences == 1
    assert results[0].skipped_sentences == 1        # the command line was filtered
    assert results[0].discarded_sentences == 0
    assert results[0].cleaned_text == (
        "The government of India shall act now. gradle assembleDebug --stacktrace"
    )
    assert len(backend.calls) == 1


def test_wrapped_lines_are_rejoined_before_sentence_splitting():
    raw = "The govenment of India shall\nact now and the fee shall be paid."
    backend = _FakeBackend(
        "The government of India shall act now and the fee shall be paid."
    )
    cleaner = spelling.SpellingCleaner(backend=backend)
    unit = _unit(raw, confidences=(30.0,))

    results = cleaner.clean([unit])

    assert results[0].status == spelling.STATUS_APPLIED
    assert results[0].cleaned_text == (
        "The government of India shall act now and the fee shall be paid."
    )
    assert len(backend.calls) == 1


# ---------------------------------------------------------------------------
# 3d. needs_fix: structural suspect signals and non-Latin scripts (v7)
# ---------------------------------------------------------------------------
def test_needs_fix_flags_a_latin_diacritic_word():
    selected, reason = spelling.needs_fix(
        "Please bring the ca\u00e9e to the meeting today."
    )
    assert selected is True
    assert reason == spelling.SIGNAL_DIACRITIC


def test_needs_fix_leaves_a_clean_prose_window_alone():
    selected, reason = spelling.needs_fix(
        "The applicant shall submit the form to the office today"
    )
    assert selected is False
    assert reason == spelling.NO_SUSPECT_SIGNAL_REASON


def test_needs_fix_never_flags_codes_decimals_or_emails():
    for text in ("The Qwen3 model and the 9B model are ready now",
                 "The B2B v2 release ships 3.14 units per box today",
                 "Please email the officer at user1@example.com about it"):
        selected, _reason = spelling.needs_fix(text)
        assert selected is False, text


def test_needs_fix_flags_a_fused_digit_but_not_a_code():
    assert spelling.needs_fix("The appl1cant shall submit the form today")[0] is True
    assert spelling.needs_fix("The Qwen3 and 9B models are ready now")[0] is False


def test_needs_fix_flags_repeated_letters_and_unexpected_symbols():
    assert spelling.needs_fix("The aaa code is printed on the form today")[0] is True
    assert spelling.needs_fix("The app|icant shall submit the form today")[0] is True


def test_needs_fix_uses_low_confidence_when_available():
    text = "The applicant shall submit the form to the office"
    assert spelling.needs_fix(text)[0] is False              # no signal, no confidence
    assert spelling.needs_fix(text, (30.0,))[0] is True       # low per-token confidence


def test_needs_fix_never_sends_a_non_latin_window():
    selected, reason = spelling.needs_fix(
        "\u0c85\u0cb0\u0ccd\u0c9c\u0cbf\u0ca6\u0cbe\u0cb0\u0cb0\u0cc1 "
        "\u0c85\u0cb0\u0ccd\u0c9c\u0cbf \u0cb8\u0cb2\u0ccd\u0cb2\u0cbf\u0cb8\u0cb2\u0ccd"
    )
    assert selected is False
    assert reason == "non-English script"
    assert spelling.has_non_latin_script("\u0c85\u0cb0\u0ccd\u0c9c\u0cbf") is True
    assert spelling.has_non_latin_script("plain ascii text") is False


def test_cleaner_skips_a_non_latin_unit_and_keeps_it_verbatim():
    raw = ("\u0c85\u0cb0\u0ccd\u0c9c\u0cbf\u0ca6\u0cbe\u0cb0\u0cb0\u0cc1 "
           "\u0c85\u0cb0\u0ccd\u0c9c\u0cbf \u0cb8\u0cb2\u0ccd\u0cb2\u0cbf\u0cb8\u0cb2\u0ccd")
    backend = _FakeBackend("never used")
    cleaner = spelling.SpellingCleaner(backend=backend)
    unit = _unit(raw, confidences=(30.0,))          # candidate, so windows are judged

    results = cleaner.clean([unit])

    assert results[0].status == spelling.STATUS_SKIPPED
    assert results[0].cleaned_text == raw           # no-drop guarantee
    assert results[0].skipped_sentences == 1
    assert results[0].reason == "non-English script"
    assert backend.calls == []                       # never sent to the model


# ---------------------------------------------------------------------------
# 3e. needs_fix v8.1: token counts, fragments and too-garbled windows
# ---------------------------------------------------------------------------
def test_window_token_and_suspect_counts():
    assert spelling.window_tokens("") == []
    assert spelling.window_tokens("   ") == []
    assert spelling.window_tokens("...") == []
    assert spelling.window_tokens("The ca\u00e9e, today.") == ["The", "ca\u00e9e", "today"]

    assert spelling.suspect_tokens("The ca\u00e9e today") == 1
    assert spelling.suspect_tokens("ca\u00e9e appl1cant today") == 2
    assert spelling.suspect_tokens("The applicant shall submit the form") == 0
    # A low OCR confidence is a window-level suspect, never a per-token claim.
    assert spelling.suspect_tokens("The applicant shall submit the form", (30.0,)) == 1


def test_needs_fix_skips_an_empty_window():
    for text in ("", "   ", "...", "\u2026 \u2026"):
        selected, reason = spelling.needs_fix(text)
        assert selected is False, text
        assert reason == spelling.EMPTY_WINDOW_REASON


def test_needs_fix_routes_a_short_window_with_one_suspect():
    # 3 tokens, 1 suspect: the short-window rule still lets it reach the model.
    selected, reason = spelling.needs_fix("The ca\u00e9e today")
    assert selected is True
    assert reason == spelling.SIGNAL_DIACRITIC


def test_needs_fix_skips_a_short_window_with_two_suspects():
    # 3 tokens, 2 suspects -> 67% > 30%: too garbled to fix safely.
    selected, reason = spelling.needs_fix("ca\u00e9e appl1cant today")
    assert selected is False
    assert reason == spelling.TOO_GARBLED_REASON


def test_needs_fix_does_not_treat_i_and_a_as_fragment_tokens():
    # "I" and "a" are ordinary prose words, never single-character fragments.
    selected, reason = spelling.needs_fix("I am a person of India and a citizen")
    assert selected is False
    assert reason == spelling.NO_SUSPECT_SIGNAL_REASON


def test_needs_fix_skips_a_signature_fragment():
    # A run of lone initials (a signature / stamp fragment), not prose.
    selected, reason = spelling.needs_fix("R K L M P Q S T U V")
    assert selected is False
    assert reason == spelling.FRAGMENT_SKIP_REASON


def test_needs_fix_skips_a_symbolic_fragment():
    # More than 40% of the tokens are number-heavy: a table / stamp fragment.
    selected, reason = spelling.needs_fix("The applicant 12 34 56 shall submit")
    assert selected is False
    assert reason == spelling.FRAGMENT_SKIP_REASON


def test_needs_fix_skips_a_40_percent_garbled_window():
    window = "ca\u00e9e appl1cant app|icant aaa the form is here now good"
    selected, reason = spelling.needs_fix(window)
    assert selected is False
    assert reason == spelling.TOO_GARBLED_REASON


def test_needs_fix_routes_a_10_percent_garbled_prose_window():
    window = "The applicant shall ca\u00e9e the form today and then"
    selected, reason = spelling.needs_fix(window)
    assert selected is True
    assert reason == spelling.SIGNAL_DIACRITIC


def test_cleaner_skips_a_fragment_and_keeps_it_verbatim():
    raw = "R K L M P Q S T U V"
    backend = _FakeBackend("never used")
    cleaner = spelling.SpellingCleaner(backend=backend)
    unit = _unit(raw, confidences=(30.0,))

    results = cleaner.clean([unit])

    assert results[0].status == spelling.STATUS_SKIPPED
    assert results[0].cleaned_text == raw            # no-drop guarantee
    assert results[0].skipped_sentences == 1
    assert results[0].reason == spelling.FRAGMENT_SKIP_REASON
    assert backend.calls == []                        # never sent to the model


# ---------------------------------------------------------------------------
# 3f. needs_fix v8.2: the short-window real-word fragment guard
# ---------------------------------------------------------------------------
def test_real_word_count_excludes_non_words():
    assert spelling.real_words("The model ca\u00e9e") == 2       # "caée" is not ASCII
    assert spelling.real_words("I am a person") == 1             # "I"/"a" are too short
    assert spelling.real_words("(wd 8ews20))") == 0
    assert spelling.real_words("2e)e3s rin") == 1
    assert spelling.real_words("| Mana ire\u00e9tor") == 1


def test_needs_fix_skips_a_short_fragment_with_no_real_word():
    selected, reason = spelling.needs_fix("(wd 8ews20))")
    assert selected is False
    assert reason == spelling.FRAGMENT_SKIP_REASON


def test_needs_fix_skips_a_short_fragment_with_one_real_word():
    selected, reason = spelling.needs_fix("2e)e3s rin")
    assert selected is False
    assert reason == spelling.FRAGMENT_SKIP_REASON


def test_needs_fix_skips_a_short_fragment_whose_only_word_is_non_ascii():
    selected, reason = spelling.needs_fix("| Mana ire\u00e9tor")
    assert selected is False
    assert reason == spelling.FRAGMENT_SKIP_REASON


def test_needs_fix_routes_a_short_real_phrase_with_one_error():
    # 3 tokens, 2 real words, 1 suspect: a real phrase still reaches the model.
    selected, reason = spelling.needs_fix("The model ca\u00e9e")
    assert selected is True
    assert reason == spelling.SIGNAL_DIACRITIC


def test_cleaner_skips_a_short_fragment_and_keeps_it_verbatim():
    raw = "(wd 8ews20))"
    backend = _FakeBackend("never used")
    cleaner = spelling.SpellingCleaner(backend=backend)
    unit = _unit(raw, confidences=(30.0,))

    results = cleaner.clean([unit])

    assert results[0].status == spelling.STATUS_SKIPPED
    assert results[0].cleaned_text == raw            # no-drop guarantee
    assert results[0].skipped_sentences == 1
    assert results[0].reason == spelling.FRAGMENT_SKIP_REASON
    assert backend.calls == []                        # never sent to the model


# ---------------------------------------------------------------------------
# 4. The cleaner: one backend, three statuses
# ---------------------------------------------------------------------------
def test_cleaner_skips_everything_when_enrichment_is_disabled(monkeypatch):
    monkeypatch.setenv("ENABLE_LLM_ENRICHMENT", "false")
    cleaner = spelling.SpellingCleaner()
    unit = _unit("The govenment of India", confidences=(30.0, 35.0))

    results = cleaner.clean([unit])

    assert results[0].status == spelling.STATUS_SKIPPED
    assert results[0].cleaned_text == unit.text        # raw text kept
    assert cleaner.counters[spelling.STATUS_SKIPPED] == 1


def test_cleaner_applies_a_correction():
    backend = _FakeBackend("The government of India shall act")
    cleaner = spelling.SpellingCleaner(backend=backend)
    unit = _unit("The govenment of India shall act", confidences=(30.0, 35.0))

    results = cleaner.clean([unit])

    assert results[0].status == spelling.STATUS_APPLIED
    assert results[0].cleaned_text == "The government of India shall act"
    assert cleaner.counters[spelling.STATUS_APPLIED] == 1
    assert len(backend.calls) == 1
    assert backend.calls[0]["system"] == REQUIRED_PROMPT


def test_cleaner_discards_a_rewrite_and_keeps_the_raw_text():
    backend = _FakeBackend("The government of India shall act and the whole wide world")
    cleaner = spelling.SpellingCleaner(backend=backend)
    unit = _unit("The govenment of India shall act", confidences=(30.0, 35.0))

    results = cleaner.clean([unit])

    assert results[0].status == spelling.STATUS_DISCARDED
    assert results[0].cleaned_text == unit.text
    assert cleaner.counters[spelling.STATUS_DISCARDED] == 1
    assert "word count" in results[0].reason


def test_cleaner_loads_the_backend_at_most_once(monkeypatch):
    llm = spelling.load_llm_module()
    monkeypatch.setattr(spelling, "_LLM_MODULE", llm)
    monkeypatch.setenv("ENABLE_LLM_ENRICHMENT", "true")
    sentinel = _FakeBackend("The government of India shall act")
    loaded = []

    def _load(config=None):
        loaded.append(config)
        return sentinel, ""

    monkeypatch.setattr(llm, "load_local_backend", _load)
    cleaner = spelling.SpellingCleaner()
    units = [_unit("The govenment of India shall act", confidences=(30.0, 35.0))
             for _ in range(3)]

    results = cleaner.clean(units)

    assert [result.status for result in results] == [spelling.STATUS_APPLIED] * 3
    assert len(loaded) == 1                 # one load for three units
    assert len(sentinel.calls) == 3         # ... one request per unit, never per chunk


def test_cleaner_skips_a_window_that_is_too_long(monkeypatch):
    backend = _FakeBackend("unused")
    cleaner = spelling.SpellingCleaner(backend=backend)
    monkeypatch.setattr(cleaner, "_max_chars", lambda: 10)
    unit = _unit("The applicant shall submit the form", confidences=(30.0,))

    results = cleaner.clean([unit])

    assert results[0].status == spelling.STATUS_SKIPPED
    assert results[0].skipped_sentences == 1
    assert "too long" in results[0].reason
    assert backend.calls == []
    assert results[0].cleaned_text == unit.text


def test_a_long_sentence_is_split_into_windows_not_skipped():
    base = ["alpha", "bravo", "charlie", "delta", "echo"]
    words = (base * 16)[: spelling.MAX_WINDOW_WORDS * 2]        # 80 words
    raw = " ".join(words) + "."
    windows = spelling.split_windows(raw)
    assert [len(window.split()) for window in windows] == [40, 40]
    backend = _ScriptedBackend([window.strip() for window in windows])
    cleaner = spelling.SpellingCleaner(backend=backend)
    unit = _unit(raw, confidences=(30.0,))

    results = cleaner.clean([unit])

    assert results[0].status == spelling.STATUS_APPLIED
    assert results[0].applied_sentences == 2
    assert results[0].cleaned_text == raw
    assert len(backend.calls) == 2          # 40 + 40 words, never one huge block


def test_only_the_failed_sentence_keeps_its_raw_text():
    raw = "The govenment of India acts now. The second sentense is wrong here."
    backend = _ScriptedBackend([
        "The government of India acts now.",                     # window 1: fixed
        "The second sentence is wrong here and much much longer than before",  # rejected
    ])
    cleaner = spelling.SpellingCleaner(backend=backend)
    unit = _unit(raw, confidences=(30.0,))

    results = cleaner.clean([unit])

    assert results[0].status == spelling.STATUS_APPLIED
    assert results[0].applied_sentences == 1
    assert results[0].discarded_sentences == 1
    assert results[0].skipped_sentences == 0
    # The fixed window is used and the failed one keeps its raw wording: one bad
    # window never discards the whole unit.
    assert results[0].cleaned_text == (
        "The government of India acts now. The second sentense is wrong here."
    )
    assert len(backend.calls) == 2


def test_a_unit_over_twenty_windows_is_processed_in_batches(monkeypatch):
    llm = spelling.load_llm_module()
    monkeypatch.setattr(spelling, "_LLM_MODULE", llm)
    monkeypatch.setenv("ENABLE_LLM_ENRICHMENT", "true")
    count = spelling.SENTENCE_BATCH_SIZE * 2 + 1          # 41 windows -> 3 batches
    sentences = [f"Sentence number {index} is here." for index in range(count)]
    backend = _ScriptedBackend(list(sentences))
    loaded = []

    def _load(config=None):
        loaded.append(config)
        return backend, ""

    monkeypatch.setattr(llm, "load_local_backend", _load)
    logs = []
    cleaner = spelling.SpellingCleaner(on_log=logs.append)
    raw = " ".join(sentences)
    unit = _unit(raw, confidences=(30.0,))

    results = cleaner.clean([unit])

    assert results[0].status == spelling.STATUS_APPLIED
    assert results[0].applied_sentences == count
    assert results[0].cleaned_text == raw
    assert len(backend.calls) == count          # one request per window
    assert len(loaded) == 1                     # one backend for every batch
    assert len([line for line in logs if "batch" in line]) == 3


# ---------------------------------------------------------------------------
# 5. Builder integration: the audit trail and the chunk text
# ---------------------------------------------------------------------------
def _fake_document(text: str) -> ExtractionResult:
    """A synthetic OCR page whose confidence trips the cleanup gate."""
    result = ExtractionResult(document="scan.pdf", format="pdf")
    result.units.append(_unit(text, source=OCR, confidences=(35.0, 40.0)))
    return result


def _run_build(tmp_path, monkeypatch, reply: str, source_text: str):
    source = tmp_path / "source"
    source.mkdir(parents=True, exist_ok=True)
    (source / "scan.pdf").write_bytes(b"%PDF-1.4 fake")
    monkeypatch.setattr(builder, "_extract_documents",
                        lambda _path: [_fake_document(source_text)])
    backend = _FakeBackend(reply)
    summary = builder.build_database(
        source, tmp_path / "output" / "knowledge.db",
        model=_FakeEmbedder(), backend=backend, on_log=lambda _message: None,
    )
    audit = json.loads(
        (tmp_path / "output" / "audit_extraction.json").read_text(encoding="utf-8")
    )
    return summary, audit, backend


def test_build_records_cleaned_text_and_status(tmp_path, monkeypatch):
    raw = "The govenment of India shall act"
    corrected = "The government of India shall act"
    summary, audit, backend = _run_build(tmp_path, monkeypatch, corrected, raw)

    assert summary["cleanup"]["applied"] == 1
    record = audit[0]
    assert record["raw_text"] == raw                    # raw text untouched
    assert record["cleaned_text"] == corrected
    assert record["cleanup_status"] == "applied"
    assert record["source"] == "ocr"
    assert len(backend.calls) == 1

    connection = sqlite3.connect(summary["database_path"])
    try:
        content = connection.execute("SELECT content FROM chunks").fetchone()[0]
    finally:
        connection.close()
    assert "government" in content                      # chunking used the cleaned text
    assert "govenment" not in content


def test_build_keeps_the_raw_text_when_a_correction_is_discarded(tmp_path, monkeypatch):
    raw = "The govenment of India shall act"
    summary, audit, _backend = _run_build(
        tmp_path, monkeypatch,
        "The government of India shall act and the whole wide world", raw,
    )

    assert summary["cleanup"]["discarded"] == 1
    record = audit[0]
    assert record["cleanup_status"] == "discarded"
    assert record["cleaned_text"] == raw
    assert record["raw_text"] == raw


def test_build_skips_native_units_without_calling_the_model(tmp_path):
    source = tmp_path / "source"
    source.mkdir(parents=True, exist_ok=True)
    (source / "notes.txt").write_text(
        "A clean native sentence that explains the whole process.", encoding="utf-8"
    )
    backend = _FakeBackend("never used")

    summary = builder.build_database(
        source, tmp_path / "output" / "knowledge.db",
        model=_FakeEmbedder(), backend=backend, on_log=lambda _message: None,
    )

    assert summary["cleanup"]["skipped"] == 1
    assert summary["cleanup"]["applied"] == 0
    assert backend.calls == []


def test_build_records_the_per_sentence_counters(tmp_path, monkeypatch):
    raw = "The govenment of India acts now. The second sentense is wrong here."
    source = tmp_path / "source"
    source.mkdir(parents=True, exist_ok=True)
    (source / "scan.pdf").write_bytes(b"%PDF-1.4 fake")
    monkeypatch.setattr(builder, "_extract_documents",
                        lambda _path: [_fake_document(raw)])
    backend = _ScriptedBackend([
        "The government of India acts now.",
        "The second sentence is wrong here and much much longer than before",
    ])

    summary = builder.build_database(
        source, tmp_path / "output" / "knowledge.db",
        model=_FakeEmbedder(), backend=backend, on_log=lambda _message: None,
    )
    audit = json.loads(
        (tmp_path / "output" / "audit_extraction.json").read_text(encoding="utf-8")
    )
    record = audit[0]

    assert record["cleanup_status"] == "applied"
    assert record["applied_sentences"] == 1
    assert record["skipped_sentences"] == 0
    assert record["discarded_sentences"] == 1
    # The unit-level counters and the sentence totals are both reported.
    assert summary["cleanup"]["applied"] == 1
    assert summary["cleanup"]["applied_sentences"] == 1
    assert summary["cleanup"]["discarded_sentences"] == 1


def test_build_preserves_and_indexes_a_non_latin_page(tmp_path, monkeypatch):
    raw = ("\u0c85\u0cb0\u0ccd\u0c9c\u0cbf\u0ca6\u0cbe\u0cb0\u0cb0\u0cc1 "
           "\u0c85\u0cb0\u0ccd\u0c9c\u0cbf \u0cb8\u0cb2\u0ccd\u0cb2\u0cbf\u0cb8\u0cb2\u0ccd "
           "\u0c85\u0cb0\u0ccd\u0c9c\u0cbf\u0ca6\u0cbe\u0cb0\u0cb0\u0cc1 "
           "\u0c85\u0cb0\u0ccd\u0c9c\u0cbf \u0cb8\u0cb2\u0ccd\u0cb2\u0cbf\u0cb8\u0cb2\u0ccd")
    source = tmp_path / "source"
    source.mkdir(parents=True, exist_ok=True)
    (source / "scan.pdf").write_bytes(b"%PDF-1.4 fake")
    monkeypatch.setattr(builder, "_extract_documents",
                        lambda _path: [_fake_document(raw)])
    backend = _FakeBackend("never used")

    summary = builder.build_database(
        source, tmp_path / "output" / "knowledge.db",
        model=_FakeEmbedder(), backend=backend, on_log=lambda _message: None,
    )
    audit = json.loads(
        (tmp_path / "output" / "audit_extraction.json").read_text(encoding="utf-8")
    )

    # Step 1B skipped it and never called the model, but nothing was dropped.
    assert summary["cleanup"]["skipped"] == 1
    assert summary["cleanup"]["applied"] == 0
    assert backend.calls == []
    assert audit[0]["raw_text"] == raw
    assert audit[0]["cleaned_text"] == raw            # preserved verbatim
    assert audit[0]["cleanup_status"] == "skipped"

    # ... and the page is still chunked and indexed exactly like any other.
    connection = sqlite3.connect(summary["database_path"])
    try:
        rows = connection.execute("SELECT content FROM chunks").fetchall()
    finally:
        connection.close()
    assert rows, "a skipped page must still be chunked and indexed"
    assert any(raw.split()[0] in row[0] for row in rows)


def main() -> int:
    """Script form (``python tests/test_step1b_cleanup.py``)."""
    return int(pytest.main([str(Path(__file__).resolve()), "-q"]))


if __name__ == "__main__":
    raise SystemExit(main())
