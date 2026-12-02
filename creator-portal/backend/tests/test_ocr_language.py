"""Two-pass OCR language selection tests (``tools/knowledge_db/extractors/ocr.py``).

Hermetic: ``pytesseract``, ``PIL`` and ``pdf2image`` are replaced by in-memory
fakes and the tessdata directory is a temporary folder, so the suite never
shells out to a real OCR engine. The tests pin the language-selection contract:

* an English page is OCR'd once with ``lang='eng'`` (Pass 1 only),
* a low-confidence / garbled / non-ASCII page falls back to ``lang='eng+kan'``
  (Pass 2) when ``kan.traineddata`` is present, and
* a page still unreliable after ``eng+kan`` falls back to the available Indian
  language set (the multi-language fallback).

Run with:  python tests/test_ocr_language.py
"""
from __future__ import annotations

import sys
import types
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
REPO = BACKEND.parents[1]
KNOWLEDGE_DB = REPO / "tools" / "knowledge_db"

if str(KNOWLEDGE_DB) not in sys.path:
    sys.path.insert(0, str(KNOWLEDGE_DB))

from extractors import ocr  # noqa: E402  (the module under test)

# ``(text, confidences)`` - what one OCR pass returns.
ENGLISH_TEXT = "The applicant shall submit the form"
ENGLISH_CONF = [95, 92, 90, 93, 96, 94]
KANNADA_TEXT = "\u0c85\u0cb0\u0ccd\u0c9c\u0cbf\u0ca6\u0cbe\u0cb0\u0cb0\u0cc1 \u0caa\u0ca0\u0ccd\u0caf"
KANNADA_CONF = [88, 90]
GARBLED_TEXT = "Th3 4ppl1cant 5hall"
GARBLED_CONF = [40, 38, 35]

# ``(words, confidences)`` - what a fake ``image_to_data`` DICT carries.
ENGLISH_WORDS = ENGLISH_TEXT.split()
KANNADA_WORDS = KANNADA_TEXT.split()
GARBLED_WORDS = GARBLED_TEXT.split()


def _tessdata(tmp_path, *languages):
    """Create a temporary ``tessdata`` dir holding the given ``.traineddata``."""
    directory = tmp_path / "tessdata"
    directory.mkdir(exist_ok=True)
    for language in languages:
        (directory / f"{language}.traineddata").write_bytes(b"")
    return directory


def _data(words, confidences):
    """A minimal ``image_to_data`` DICT: every word on one line."""
    count = len(words)
    return {
        "text": list(words),
        "conf": list(confidences),
        "block_num": [1] * count,
        "par_num": [1] * count,
        "line_num": [1] * count,
    }


class _FakeTesseract:
    """Stands in for ``pytesseract``: records the lang and kwargs of every call."""

    class Output:
        DICT = "DICT"

    def __init__(self, responses):
        self._responses = responses       # {lang: (words, confidences)}
        self.calls = []                   # the lang of every image_to_data call
        self.kwargs = []                  # the kwargs of every image_to_data call

    def image_to_data(self, image, lang=None, output_type=None, **extra):
        self.calls.append(lang)
        self.kwargs.append({"lang": lang, "output_type": output_type, **extra})
        words, confidences = self._responses[lang]
        return _data(words, confidences)


class _FakeImage:
    """A context-manager image stub; the OCR pass never looks inside it."""

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _FakeImageModule:
    """Stands in for ``PIL.Image`` (``open`` returns the context-manager stub)."""

    @staticmethod
    def open(path):
        return _FakeImage()


def _install_fakes(monkeypatch, responses, tessdata):
    """Install the fake OCR libraries and a fixed tessdata dir; return the fake."""
    tesseract = _FakeTesseract(responses)

    pytesseract = types.ModuleType("pytesseract")
    pytesseract.Output = _FakeTesseract.Output
    pytesseract.image_to_data = tesseract.image_to_data

    pil = types.ModuleType("PIL")
    pil.Image = _FakeImageModule
    pil_image = types.ModuleType("PIL.Image")
    pil_image.open = _FakeImageModule.open

    pdf2image = types.ModuleType("pdf2image")
    pdf2image.convert_from_path = lambda *args, **kwargs: [_FakeImage()]

    monkeypatch.setitem(sys.modules, "pytesseract", pytesseract)
    monkeypatch.setitem(sys.modules, "PIL", pil)
    monkeypatch.setitem(sys.modules, "PIL.Image", pil_image)
    monkeypatch.setitem(sys.modules, "pdf2image", pdf2image)
    monkeypatch.setattr(ocr, "ocr_status", lambda: {
        "tesseract": "tesseract.exe", "pdftoppm": "pdftoppm.exe",
        "poppler_path": None, "problems": [], "ok": True})
    monkeypatch.setattr(ocr, "resolve_tessdata_dir", lambda: tessdata)
    return tesseract


# ---------------------------------------------------------------------------
# 1. Which language passes exist (filtered to installed .traineddata)
# ---------------------------------------------------------------------------
def test_passes_are_english_only_without_fallback_data(tmp_path):
    assert ocr.available_language_passes(_tessdata(tmp_path, "eng")) == ["eng"]


def test_passes_add_kannada_when_present(tmp_path):
    tessdata = _tessdata(tmp_path, "eng", "kan")
    assert ocr.available_language_passes(tessdata) == ["eng", "eng+kan"]


def test_passes_add_the_full_indian_set_when_present(tmp_path):
    tessdata = _tessdata(tmp_path, "eng", *ocr.INDIAN_FALLBACK_LANGS)
    assert ocr.available_language_passes(tessdata) == [
        "eng", "eng+kan", "eng+kan+hin+tam+tel+mal+ben+mar+guj+pan+ori"]


def test_passes_skip_kannada_when_missing_and_log_it(tmp_path, caplog):
    tessdata = _tessdata(tmp_path, "eng", "hin", "tam")
    with caplog.at_level("INFO"):
        passes = ocr.available_language_passes(tessdata)
    assert passes == ["eng", "eng+hin+tam"]           # no eng+kan without kan
    assert "kan" in caplog.text                        # the missing one is logged


def test_passes_are_english_only_without_a_tessdata_dir(monkeypatch):
    monkeypatch.setattr(ocr, "resolve_tessdata_dir", lambda: None)
    assert ocr.available_language_passes() == ["eng"]


# ---------------------------------------------------------------------------
# 2. The pass runner: English stops at Pass 1, garbled falls back
# ---------------------------------------------------------------------------
def test_english_result_is_accepted_on_pass_1(tmp_path):
    tessdata = _tessdata(tmp_path, "eng", "kan")
    calls = []

    def run(lang):
        calls.append(lang)
        return ENGLISH_TEXT, ENGLISH_CONF

    text, confidences = ocr._ocr_language_passes(run, "test", tessdata)
    assert calls == ["eng"]
    assert text == ENGLISH_TEXT
    assert confidences


def test_low_confidence_falls_back_to_pass_2(tmp_path):
    tessdata = _tessdata(tmp_path, "eng", "kan")
    calls = []

    def run(lang):
        calls.append(lang)
        if lang == "eng":
            return GARBLED_TEXT, GARBLED_CONF
        return KANNADA_TEXT, KANNADA_CONF

    text, _ = ocr._ocr_language_passes(run, "test", tessdata)
    assert calls == ["eng", "eng+kan"]
    assert text == KANNADA_TEXT


def test_non_ascii_on_pass_1_falls_back_even_at_high_confidence(tmp_path):
    # ``eng`` leaking non-ASCII is the "wrong script" signal for Pass 1.
    tessdata = _tessdata(tmp_path, "eng", "kan")
    calls = []

    def run(lang):
        calls.append(lang)
        if lang == "eng":
            return KANNADA_TEXT, [90, 91]              # high confidence, wrong script
        return KANNADA_TEXT, KANNADA_CONF

    text, _ = ocr._ocr_language_passes(run, "test", tessdata)
    assert calls == ["eng", "eng+kan"]
    assert text == KANNADA_TEXT


def test_still_unreliable_after_kannada_uses_multi_lang(tmp_path):
    tessdata = _tessdata(tmp_path, "eng", "kan", "hin")
    calls = []

    def run(lang):
        calls.append(lang)
        if lang == "eng":
            return GARBLED_TEXT, GARBLED_CONF
        if lang == "eng+kan":
            return "xq zz", [35, 33]
        return "\u0906\u0935\u0947\u0926\u0915 \u092b\u0949\u0930\u094d\u092e", [91, 92]

    text, _ = ocr._ocr_language_passes(run, "test", tessdata)
    assert calls == ["eng", "eng+kan", "eng+kan+hin"]
    assert text == "\u0906\u0935\u0947\u0926\u0915 \u092b\u0949\u0930\u094d\u092e"


def test_kannada_missing_means_no_pass_2_retry(tmp_path):
    calls = []

    def run(lang):
        calls.append(lang)
        return GARBLED_TEXT, GARBLED_CONF

    ocr._ocr_language_passes(run, "test", _tessdata(tmp_path, "eng"))
    assert calls == ["eng"]                            # no wider set installed


# ---------------------------------------------------------------------------
# 2b. Mixed English + Kannada pages: the Latin-gibberish signal (Pass 1 only)
# ---------------------------------------------------------------------------
MIXED_TEXT = "The applicant shall jSBLLSIN submit the form"
MIXED_CONF = [95, 92, 90, 93, 96, 94, 91]          # every word is above 85


def test_mixed_page_gibberish_detects_misread_tokens():
    assert ocr.mixed_page_gibberish(MIXED_TEXT) == "jSBLLSIN"
    assert ocr.mixed_page_gibberish("bcdfg htm") == "bcdfg"      # 5 consonants
    assert ocr.mixed_page_gibberish("The application uses RTI") == ""
    assert ocr.mixed_page_gibberish("camelCase and macOS and iOS") == ""


def test_high_confidence_mixed_page_retries_with_eng_kan(tmp_path):
    tessdata = _tessdata(tmp_path, "eng", "kan")
    calls = []

    def run(lang):
        calls.append(lang)
        if lang == "eng":
            return MIXED_TEXT, MIXED_CONF                # mean 93, no garbled tokens
        return KANNADA_TEXT, KANNADA_CONF

    text, _ = ocr._ocr_language_passes(run, "test", tessdata)
    assert calls == ["eng", "eng+kan"]
    assert text == KANNADA_TEXT


def test_clean_english_and_acronyms_stay_on_pass_1(tmp_path):
    tessdata = _tessdata(tmp_path, "eng", "kan")
    calls = []

    def run(lang):
        calls.append(lang)
        return "The application uses RTI and PDF and CPU data", [96, 95, 94, 93, 92, 91, 90]

    text, _ = ocr._ocr_language_passes(run, "test", tessdata)
    assert calls == ["eng"]                              # nothing suspect: no retry
    assert text == "The application uses RTI and PDF and CPU data"


def test_mixed_page_signal_drives_the_image_entry_point(tmp_path, monkeypatch):
    responses = {"eng": (MIXED_TEXT.split(), MIXED_CONF),
                 "eng+kan": (KANNADA_WORDS, KANNADA_CONF)}
    tesseract = _install_fakes(monkeypatch, responses,
                               _tessdata(tmp_path, "eng", "kan"))
    text, _ = ocr.ocr_image_detailed(tmp_path / "page.png")
    assert tesseract.calls == ["eng", "eng+kan"]
    assert text == KANNADA_TEXT


def test_mixed_page_signal_is_pass_1_only(tmp_path):
    # The Latin-gibberish gate runs for ``eng`` only: a wider pass that returns
    # such a token is accepted rather than retried again.
    tessdata = _tessdata(tmp_path, "eng", "kan")
    calls = []

    def run(lang):
        calls.append(lang)
        if lang == "eng":
            return MIXED_TEXT, MIXED_CONF
        return "jSBLLSIN", [90]

    text, _ = ocr._ocr_language_passes(run, "test", tessdata)
    assert calls == ["eng", "eng+kan"]
    assert text == "jSBLLSIN"


# ---------------------------------------------------------------------------
# 3. Per-page logging of the pass that was used
# ---------------------------------------------------------------------------
def test_pass_1_is_logged_for_an_english_page(tmp_path, caplog):
    def run(lang):
        return ENGLISH_TEXT, ENGLISH_CONF

    with caplog.at_level("INFO"):
        ocr._ocr_language_passes(run, "PDF page 1", _tessdata(tmp_path, "eng", "kan"))
    assert "pass 1: eng" in caplog.text


def test_multi_lang_fallback_is_logged(tmp_path, caplog):
    def run(lang):
        if lang == "eng":
            return GARBLED_TEXT, GARBLED_CONF
        if lang == "eng+kan":
            return "xq zz", [35, 33]
        return "\u0906\u0935\u0947\u0926\u0915", [91]

    with caplog.at_level("INFO"):
        ocr._ocr_language_passes(run, "PDF page 2",
                                 _tessdata(tmp_path, "eng", "kan", "hin"))
    assert "multi-lang fallback" in caplog.text


# ---------------------------------------------------------------------------
# 4. The OCR entry points (image + PDF page) run the same pass logic
# ---------------------------------------------------------------------------
def test_english_image_uses_pass_1_only(tmp_path, monkeypatch):
    tesseract = _install_fakes(monkeypatch, {"eng": (ENGLISH_WORDS, ENGLISH_CONF)},
                               _tessdata(tmp_path, "eng", "kan"))
    text, confidences = ocr.ocr_image_detailed(tmp_path / "page.png")
    assert tesseract.calls == ["eng"]
    assert text == ENGLISH_TEXT
    assert confidences


def test_garbled_image_falls_back_to_eng_kan(tmp_path, monkeypatch):
    responses = {"eng": (GARBLED_WORDS, GARBLED_CONF),
                 "eng+kan": (KANNADA_WORDS, KANNADA_CONF)}
    tesseract = _install_fakes(monkeypatch, responses,
                               _tessdata(tmp_path, "eng", "kan"))
    text, _ = ocr.ocr_image_detailed(tmp_path / "page.png")
    assert tesseract.calls == ["eng", "eng+kan"]
    assert text == KANNADA_TEXT


def test_image_ocr_passes_lang_only_no_psm_or_config(tmp_path, monkeypatch):
    tesseract = _install_fakes(monkeypatch, {"eng": (ENGLISH_WORDS, ENGLISH_CONF)},
                               _tessdata(tmp_path, "eng"))
    ocr.ocr_image_detailed(tmp_path / "page.png")
    kwargs = tesseract.kwargs[0]
    assert kwargs["lang"] == "eng"
    assert kwargs["output_type"] == _FakeTesseract.Output.DICT
    assert "config" not in kwargs and "psm" not in kwargs


def test_english_pdf_page_uses_pass_1_only(tmp_path, monkeypatch):
    responses = {"eng": (["Native", "PDF", "text", "layer"], [96, 95, 97, 94])}
    tesseract = _install_fakes(monkeypatch, responses,
                               _tessdata(tmp_path, "eng", "kan"))
    text, _ = ocr.ocr_pdf_page_detailed(tmp_path / "report.pdf", 1)
    assert tesseract.calls == ["eng"]
    assert text == "Native PDF text layer"


def test_garbled_pdf_page_falls_back_to_eng_kan(tmp_path, monkeypatch):
    responses = {"eng": (GARBLED_WORDS, GARBLED_CONF),
                 "eng+kan": (KANNADA_WORDS, KANNADA_CONF)}
    tesseract = _install_fakes(monkeypatch, responses,
                               _tessdata(tmp_path, "eng", "kan"))
    text, _ = ocr.ocr_pdf_page_detailed(tmp_path / "scan.pdf", 2)
    assert tesseract.calls == ["eng", "eng+kan"]
    assert text == KANNADA_TEXT


def main() -> int:
    """Script form (``python tests/test_ocr_language.py``): run this module's tests."""
    return int(pytest.main([str(Path(__file__).resolve()), "-q"]))


if __name__ == "__main__":
    raise SystemExit(main())

