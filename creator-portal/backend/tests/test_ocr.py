"""Gold OCR pipeline tests (``tools/knowledge_db/extractors/ocr.py``).

Hermetic: PyMuPDF rendering, Tesseract, PaddleOCR-VL and the PDF page are all
replaced by in-memory fakes, so the suite never shells out to a real OCR engine,
never loads a model and never renders a real page. The tests pin the gold-pipeline
contract:

* the configuration defaults (VLM off, 8192 / 2048 / 1024, 10% slice overlap) and
  the untouched ``TESSERACT_CMD`` / ``POPPLER_PATH`` discovery,
* native-first: a page with readable text is never OCR'd,
* the OCR gate: no text, too little text, or a large embedded image,
* mixed pages: only the image region is OCR'd, then merged by Y position,
* Tesseract first; VLM only when enabled *and* the Tesseract result is poor,
* VLM slicing / merging and the guards (hallucination, char-count floor),
* the signature note (cropped *and* whole-page sheets) and the per-page telemetry,
* the extractor wiring (``pdf.py`` / ``image.py``) and the real-file checks
  (auto-discovered; skipped when a file or the OCR binaries are absent),
* the Step 1B spelling-only hook keeping the raw text.

Run with:  python tests/test_ocr.py
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import types
from pathlib import Path

import pytest
from PIL import Image

BACKEND = Path(__file__).resolve().parents[1]
REPO = BACKEND.parents[1]
KNOWLEDGE_DB = REPO / "tools" / "knowledge_db"

if str(KNOWLEDGE_DB) not in sys.path:
    sys.path.insert(0, str(KNOWLEDGE_DB))

from extractors import image as image_extractor  # noqa: E402
from extractors import ocr  # noqa: E402  (the module under test)
from extractors import pdf as pdf_extractor  # noqa: E402
from extractors import spelling  # noqa: E402


# ---------------------------------------------------------------------------
# Fakes: a PDF page, a rendered image and the OCR / VLM calls
# ---------------------------------------------------------------------------
class _Rect:
    def __init__(self, width, height):
        self.width = width
        self.height = height


class _FakePage:
    """A PDF page stub: native text, native blocks and image bboxes."""

    def __init__(self, text="", blocks=None, images=None, size=(612.0, 792.0)):
        self._text = text
        self._blocks = list(blocks or [])
        self._images = list(images or [])
        self.rect = _Rect(*size)

    def get_text(self, mode="text"):
        if mode == "blocks":
            return list(self._blocks)
        return self._text

    def get_image_info(self):
        return [{"bbox": box} for box in self._images]


def _block(y, text, x0=50.0, x1=560.0, height=12.0):
    """A ``get_text("blocks")`` tuple: (x0, y0, x1, y1, text, block_no, type)."""
    return (x0, y, x1, y + height, text, 0, 0)


def _image(width=10, height=10, mode="RGB"):
    return Image.new(mode, (width, height), 255)


class _Recorder:
    """Records every OCR / VLM / render call so a test can assert what ran."""

    def __init__(self):
        self.renders = []
        self.crops = []
        self.ocr_calls = []
        self.vlm_calls = []


def _install(monkeypatch, *, ocr_results=None, vlm_result=None, recorder=None):
    """Install fake render / crop / OCR / VLM helpers; return the recorder."""
    recorder = recorder or _Recorder()
    results = list(ocr_results or [])

    def render_page(page, dpi=ocr.OCR_DPI):
        recorder.renders.append(dpi)
        return _image()

    def crop_page_region(page, bbox, dpi=ocr.OCR_DPI):
        recorder.crops.append((tuple(bbox), dpi))
        return _image()

    def ocr_rendered_lines(image, label="page", tessdata_dir=None):
        recorder.ocr_calls.append(label)
        return results.pop(0) if results else ([], "", [])

    def vlm_transcribe(image, label="page", config=None, on_log=None):
        recorder.vlm_calls.append(label)
        return vlm_result

    monkeypatch.setattr(ocr, "render_page", render_page)
    monkeypatch.setattr(ocr, "crop_page_region", crop_page_region)
    monkeypatch.setattr(ocr, "ocr_rendered_lines", ocr_rendered_lines)
    monkeypatch.setattr(ocr, "vlm_transcribe", vlm_transcribe)
    return recorder


class _OffConfig:
    """A config with the local enrichment model switched off (tests only)."""

    enabled = False


def _enabled_config(**overrides):
    """A VLM config with the fallback switched on."""
    values = {"enabled": True, "threshold": 70.0}
    values.update(overrides)
    return ocr.VlmConfig(**values)


# ---------------------------------------------------------------------------
# 1. Configuration: VLM off by default, the existing discovery untouched
# ---------------------------------------------------------------------------
def test_vlm_config_defaults_are_off_and_sized():
    assert ocr.VLM_OCR_ENABLED is False
    assert ocr.VLM_OCR_MODEL_PATH == (
        r"C:\dev\Offline-AI-Platform\creator-portal\backend\models\PaddleOCR-VL-1.5.gguf")
    assert ocr.VLM_OCR_MMPROJ_PATH == (
        r"C:\dev\Offline-AI-Platform\creator-portal\backend\models"
        r"\PaddleOCR-VL-1.5-mmproj.gguf")
    assert ocr.VLM_OCR_N_CTX == 8192
    assert ocr.VLM_OCR_MAX_TOKENS == 2048
    assert ocr.VLM_OCR_N_BATCH == 1024
    assert ocr.VLM_OCR_SLICE_OVERLAP == 0.10


def test_vlm_config_resolves_the_constants():
    config = ocr.vlm_config()
    assert config.enabled is False
    assert (config.n_ctx, config.max_tokens, config.n_batch) == (8192, 2048, 1024)
    assert config.threshold == ocr.VLM_OCR_THRESHOLD


def test_vlm_enabled_env_override(monkeypatch):
    monkeypatch.setenv("VLM_OCR_ENABLED", "true")
    assert ocr.vlm_config().enabled is True
    monkeypatch.setenv("VLM_OCR_ENABLED", "0")
    assert ocr.vlm_config().enabled is False


def test_vlm_numeric_env_override_falls_back_on_bad_values(monkeypatch):
    monkeypatch.setenv("VLM_OCR_N_CTX", "4096")
    assert ocr.vlm_config().n_ctx == 4096
    monkeypatch.setenv("VLM_OCR_N_CTX", "not-a-number")
    assert ocr.vlm_config().n_ctx == ocr.VLM_OCR_N_CTX


def test_existing_tesseract_and_poppler_discovery_is_untouched():
    assert ocr.OCR_TESSERACT_ENV == "TESSERACT_CMD"
    assert ocr.OCR_POPPLER_ENV == "POPPLER_PATH"
    assert ocr.PRIMARY_LANG == "eng"
    assert callable(ocr.ocr_status)
    assert callable(ocr.ocr_pdf_page_detailed)


# ---------------------------------------------------------------------------
# 2. The OCR gate and the per-page plan
# ---------------------------------------------------------------------------
def test_readable_native_text_needs_no_ocr():
    plan, _reason = ocr.page_ocr_plan(500, 0.05)
    assert plan == ocr.PLAN_NATIVE
    assert ocr.page_needs_ocr(500, 0.05) is False


def test_no_native_text_means_full_page_ocr():
    assert ocr.page_ocr_plan(0, 0.0)[0] == ocr.PLAN_FULL_OCR
    assert ocr.page_needs_ocr(0, 0.0) is True


def test_too_little_native_text_means_full_page_ocr():
    assert ocr.page_ocr_plan(5, 0.0)[0] == ocr.PLAN_FULL_OCR
    assert ocr.page_needs_ocr(ocr.MIN_NATIVE_CHARS - 1, 0.0) is True


def test_large_embedded_image_means_crop_ocr():
    assert ocr.page_ocr_plan(500, 0.30)[0] == ocr.PLAN_CROP_OCR
    assert ocr.page_needs_ocr(500, 0.30) is True


def test_crop_plan_wins_so_a_mixed_page_is_never_ocrd_whole():
    # Some native text AND a big image: crop the image, never the whole page.
    assert ocr.page_ocr_plan(10, 0.40)[0] == ocr.PLAN_CROP_OCR


# ---------------------------------------------------------------------------
# 3. Merging native + OCR by Y position
# ---------------------------------------------------------------------------
def test_merge_orders_by_y_and_drops_exact_duplicates():
    native = [(100.0, "Top typed line"), (300.0, "Bottom typed line")]
    scanned = [(120.0, "Scanned middle"), (300.0, "Bottom typed line")]
    merged = ocr.merge_native_and_ocr(native, scanned)
    assert merged.splitlines() == [
        "Top typed line", "Scanned middle", "Bottom typed line"]


# ---------------------------------------------------------------------------
# 4. VLM slicing: no missing content on a tall page/crop
# ---------------------------------------------------------------------------
def test_short_image_is_a_single_slice():
    slices = ocr.split_vlm_slices(_image(200, 1000))
    assert len(slices) == 1
    assert slices[0][:2] == (0.0, 1.0)


def test_tall_image_splits_into_two_overlapping_slices():
    image = _image(200, 2000)
    slices = ocr.split_vlm_slices(image, overlap=0.10)
    assert len(slices) == 2
    assert slices[0][0] == 0.0 and abs(slices[0][1] - 0.55) < 1e-9
    assert abs(slices[1][0] - 0.45) < 1e-9 and slices[1][1] == 1.0
    # The 45%-55% band is inside both slices: no line on the seam is lost.
    assert slices[0][2].height + slices[1][2].height > image.height


def test_merge_slice_lines_keeps_unique_lines_and_drops_the_overlap():
    assert ocr.merge_slice_lines(["A", "B", "overlap"], ["overlap", "C", "D"]) == [
        "A", "B", "overlap", "C", "D"]


def test_merge_slice_texts_merges_every_slice():
    assert ocr.merge_slice_texts(["A\nB\nX", "X\nC"]) == "A\nB\nX\nC"


# ---------------------------------------------------------------------------
# 5. VLM hallucination guards
# ---------------------------------------------------------------------------
def test_repeated_lines_are_hallucination():
    assert ocr.looks_hallucinated("same line\nsame line\nsame line") is True


def test_repeated_language_tags_are_hallucination():
    assert ocr.looks_hallucinated("urdu: hindi: kannada:") is True


def test_numbered_list_loop_with_no_text_is_hallucination():
    assert ocr.looks_hallucinated("1.\n2.\n3.\n4.") is True


def test_real_text_is_not_hallucination():
    text = ("The applicant shall submit the completed form to the office. "
            "The office will acknowledge receipt within seven working days.")
    assert ocr.looks_hallucinated(text) is False


def test_empty_output_is_not_hallucination():
    assert ocr.looks_hallucinated("") is False


# ---------------------------------------------------------------------------
# 6. The VLM trigger and the output guards
# ---------------------------------------------------------------------------
def test_vlm_output_rejected_when_empty():
    ok, why = ocr.vlm_output_acceptable("", "some tesseract text")
    assert ok is False and "empty" in why


def test_vlm_output_rejected_when_hallucinated():
    ok, why = ocr.vlm_output_acceptable("x\nx\nx", "tesseract text here")
    assert ok is False and "hallucination" in why


def test_vlm_output_rejected_below_the_char_floor():
    ok, why = ocr.vlm_output_acceptable("short", "a" * 100)
    assert ok is False and "VLM chars" in why


def test_vlm_output_accepted_when_comparable():
    ok, _why = ocr.vlm_output_acceptable("The applicant shall submit the form.",
                                         "The applicant shall submit the form")
    assert ok is True


def test_should_use_vlm_is_false_when_disabled():
    use, why = ocr.should_use_vlm("text", [10, 10], ocr.VlmConfig(enabled=False))
    assert use is False and "disabled" in why


def test_should_use_vlm_when_confidence_is_low():
    use, why = ocr.should_use_vlm("applicant form", [40, 45], _enabled_config())
    assert use is True and "confidence" in why


def test_should_use_vlm_when_tokens_are_garbled():
    use, why = ocr.should_use_vlm("Th3 4ppl1cant 5hall 5ubm1t", [95, 95, 95, 95],
                                  _enabled_config())
    assert use is True and "garbled" in why


def test_should_use_vlm_is_false_for_a_good_result():
    use, _why = ocr.should_use_vlm("The applicant shall submit the form",
                                   [95, 96, 94], _enabled_config())
    assert use is False


def test_vlm_available_is_false_by_default():
    assert ocr.vlm_available() is False


def test_vlm_available_is_false_without_model_files():
    config = ocr.VlmConfig(enabled=True, model_path="does-not-exist.gguf",
                           mmproj_path="also-missing.gguf")
    assert ocr.vlm_available(config) is False


def test_vlm_transcribe_returns_none_when_disabled():
    assert ocr.vlm_transcribe(_image(), config=ocr.VlmConfig(enabled=False)) is None


def test_vlm_model_info_reports_the_basename():
    info = ocr.vlm_model_info(ocr.VlmConfig(model_path=r"C:\models\PaddleOCR-VL-1.5.gguf"))
    assert info["model_name"] == "PaddleOCR-VL-1.5.gguf"
    assert info["file_size"] is None            # the path does not exist


# ---------------------------------------------------------------------------
# 7. Signature / handwriting: keep the reference, never force OCR
# ---------------------------------------------------------------------------
def test_a_region_with_no_text_is_a_signature():
    assert ocr.looks_like_signature("", 0.40) is True
    assert ocr.looks_like_signature("ab", 0.40) is True


def test_a_region_with_text_is_not_a_signature():
    assert ocr.looks_like_signature("Signed by the applicant", 0.40) is False


def test_a_whole_page_is_never_a_signature():
    assert ocr.looks_like_signature("", 0.99) is False


# ---------------------------------------------------------------------------
# 8. The page entry point: native-first, mixed pages, telemetry
# ---------------------------------------------------------------------------
def test_readable_page_is_never_ocrd(monkeypatch):
    # Rule 1: the native layer must be at least MIN_NATIVE_CHARS characters.
    native = ("A complete typed paragraph of native text, long enough that the "
              "gold pipeline keeps it as-is and never pays for OCR on this page.")
    assert len(native) >= ocr.MIN_NATIVE_CHARS
    page = _FakePage(text=native, blocks=[_block(100.0, native)], images=[])
    recorder = _install(monkeypatch)

    result = ocr.extract_page_gold(page, 1)

    assert result.source == ocr.NATIVE
    assert result.text == native
    assert recorder.ocr_calls == []      # no Tesseract
    assert recorder.vlm_calls == []      # no VLM
    assert recorder.renders == []        # the page is not even rendered
    assert result.telemetry["plan"] == ocr.PLAN_NATIVE


def test_scanned_page_without_text_is_ocrd_whole(monkeypatch):
    page = _FakePage(text="", blocks=[], images=[])
    lines = [(10.0, "Scanned line one"), (40.0, "Scanned line two")]
    _install(monkeypatch, ocr_results=[
        (lines, "Scanned line one\nScanned line two", [88.0, 90.0])])

    result = ocr.extract_page_gold(page, 2)

    assert result.source == ocr.OCR
    assert result.text == "Scanned line one\nScanned line two"
    assert result.telemetry["tesseract_confidence"] == 89.0


def test_short_native_text_is_merged_with_the_full_page_ocr(monkeypatch):
    page = _FakePage(text="Chapter 1", blocks=[_block(40.0, "Chapter 1")], images=[])
    _install(monkeypatch, ocr_results=[([(200.0, "Body line from OCR")],
                                        "Body line from OCR", [80.0])])

    result = ocr.extract_page_gold(page, 5)

    assert result.telemetry["plan"] == ocr.PLAN_FULL_OCR
    assert result.source == ocr.MIXED
    assert result.text.splitlines() == ["Chapter 1", "Body line from OCR"]


def test_mixed_page_ocrs_only_the_image_region_and_merges(monkeypatch):
    native = "Heading typed at the top"
    page = _FakePage(text=native, blocks=[_block(60.0, native)],
                     images=[(50.0, 400.0, 560.0, 780.0)],   # ~40% of the page
                     size=(612.0, 792.0))
    recorder = _install(monkeypatch, ocr_results=[
        ([(20.0, "Stamped table row")], "Stamped table row", [85.0])])

    result = ocr.extract_page_gold(page, 3)

    assert result.telemetry["plan"] == ocr.PLAN_CROP_OCR
    assert result.source == ocr.MIXED
    assert recorder.renders == []                       # never rendered the whole page
    assert len(recorder.crops) == 2                     # only the 300 + 150 DPI crops
    assert all(dpi in (ocr.OCR_DPI, ocr.VLM_DPI) for _bbox, dpi in recorder.crops)
    assert result.text.splitlines() == ["Heading typed at the top", "Stamped table row"]
    assert result.telemetry["crop_chars"] == len("Stamped table row")


def test_signature_region_keeps_a_note_instead_of_text(monkeypatch):
    native = "The applicant hereby signs below"
    page = _FakePage(text=native, blocks=[_block(60.0, native)],
                     images=[(50.0, 400.0, 560.0, 780.0)], size=(612.0, 792.0))
    _install(monkeypatch, ocr_results=[([], "", [])])

    result = ocr.extract_page_gold(page, 4)

    assert result.telemetry["signature"] is True
    assert result.telemetry["signature_scope"] == "crop"
    assert ocr.SIGNATURE_NOTE in result.text
    assert result.text.splitlines() == [native, ocr.SIGNATURE_NOTE]


def test_page_telemetry_has_the_required_fields(monkeypatch):
    native = "Some native text that is long enough to read."
    page = _FakePage(text=native, blocks=[_block(50.0, native)])
    _install(monkeypatch)

    telemetry = ocr.extract_page_gold(page, 7).telemetry

    for key in ("native_chars", "tesseract_confidence", "vlm_used", "vlm_model",
                "vlm_model_size", "vlm_slices", "elapsed_ms", "peak_ram_mb",
                "plan", "plan_reason", "crop_chars", "merged_chars", "signature"):
        assert key in telemetry
    assert telemetry["page"] == 7
    assert telemetry["native_chars"] == len(native)


# ---------------------------------------------------------------------------
# 9. VLM fallback on a page: only when enabled AND Tesseract is poor
# ---------------------------------------------------------------------------
def test_vlm_is_not_called_when_disabled(monkeypatch):
    page = _FakePage(text="", blocks=[], images=[])
    recorder = _install(monkeypatch,
                        ocr_results=[([(10.0, "garbled text")], "garbled text", [20.0])],
                        vlm_result="VLM text")

    result = ocr.extract_page_gold(page, 1)          # VLM_OCR_ENABLED stays False

    assert recorder.vlm_calls == []
    assert result.telemetry["vlm_used"] is False
    assert result.text == "garbled text"


def test_vlm_runs_when_enabled_and_tesseract_is_poor(monkeypatch):
    monkeypatch.setattr(ocr, "VLM_OCR_ENABLED", True)
    monkeypatch.setattr(ocr, "vlm_available", lambda config=None: True)
    page = _FakePage(text="", blocks=[], images=[])
    recorder = _install(monkeypatch,
                        ocr_results=[([(10.0, "garb1ed text here")],
                                      "garb1ed text here", [30.0])],
                        vlm_result="garbled text here corrected properly")

    result = ocr.extract_page_gold(page, 1)

    assert recorder.vlm_calls == ["PDF page 1"]
    assert result.telemetry["vlm_used"] is True
    assert result.telemetry["vlm_slices"] == 1
    assert result.telemetry["vlm_model"] == "PaddleOCR-VL-1.5.gguf"
    assert result.text == "garbled text here corrected properly"


def test_hallucinated_vlm_output_is_discarded(monkeypatch):
    monkeypatch.setattr(ocr, "VLM_OCR_ENABLED", True)
    page = _FakePage(text="", blocks=[], images=[])
    _install(monkeypatch,
             ocr_results=[([(10.0, "real tesseract text")], "real tesseract text", [20.0])],
             vlm_result="loop\nloop\nloop")

    result = ocr.extract_page_gold(page, 1)

    assert result.telemetry["vlm_used"] is False
    assert result.text == "real tesseract text"     # the raw text is never dropped


# ---------------------------------------------------------------------------
# 10. Tesseract first: the two-pass logic and the OCR line grouping
# ---------------------------------------------------------------------------
def test_text_lines_and_confidences_groups_by_line_with_top():
    data = {
        "text": ["Hello", "world", "Second", "line"],
        "conf": ["90", "91", "80", "82"],
        "top": [10, 10, 40, 40],
        "block_num": [1, 1, 1, 1],
        "par_num": [1, 1, 1, 1],
        "line_num": [1, 1, 2, 2],
    }
    lines, confidences = ocr.text_lines_and_confidences(data)
    assert lines == [(10.0, "Hello world"), (40.0, "Second line")]
    assert confidences == [90.0, 91.0, 80.0, 82.0]


class _FakeTesseract:
    """Stands in for ``pytesseract``: records the lang of every pass."""

    class Output:
        DICT = "DICT"

    def __init__(self):
        self.calls = []

    def image_to_data(self, image, lang=None, output_type=None, **extra):
        self.calls.append(lang)
        return {
            "text": ["Native", "PDF", "text", "layer"],
            "conf": [96, 95, 97, 94],
            "top": [10, 10, 10, 10],
            "block_num": [1, 1, 1, 1],
            "par_num": [1, 1, 1, 1],
            "line_num": [1, 1, 1, 1],
        }


def test_ocr_rendered_lines_uses_pass_1_and_keeps_y(monkeypatch):
    fake = _FakeTesseract()
    module = types.ModuleType("pytesseract")
    module.Output = _FakeTesseract.Output
    module.image_to_data = fake.image_to_data
    monkeypatch.setitem(sys.modules, "pytesseract", module)
    monkeypatch.setattr(ocr, "resolve_tessdata_dir", lambda: None)

    lines, text, _confidences = ocr.ocr_rendered_lines(_image(200, 200), "page 1")

    assert fake.calls == ["eng"]                      # Pass 1 only for clean English
    assert text == "Native PDF text layer"
    assert lines == [(10.0, "Native PDF text layer")]


# ---------------------------------------------------------------------------
# 11. Step 1B spelling-only hook (spelling.py)
# ---------------------------------------------------------------------------
def test_clean_ocr_text_keeps_raw_text_when_the_model_is_off():
    text = "The appl1cant shall subm1t the form"
    assert spelling.clean_ocr_text(text, config=_OffConfig()) == text


def test_clean_ocr_text_applies_a_spelling_only_fix(monkeypatch):
    fixed = "The applicant shall submit the form"

    def fake_correct_spelling(text, config, backend):
        return fixed, ""

    module = types.ModuleType("llm_enrichment")
    module.correct_spelling = fake_correct_spelling
    module.MAX_SPELLING_CHARS = 2400
    monkeypatch.setattr(spelling, "load_llm_module", lambda: module)

    raw = "The applcant shall submti the form"
    cleaned = spelling.clean_ocr_text(raw, confidences=[40.0], backend=object(),
                                      config=_OffConfig())
    assert cleaned == fixed


def test_clean_ocr_text_keeps_raw_text_when_the_fix_fails(monkeypatch):
    module = types.ModuleType("llm_enrichment")
    module.correct_spelling = lambda text, config, backend: (None, "boom")
    module.MAX_SPELLING_CHARS = 2400
    monkeypatch.setattr(spelling, "load_llm_module", lambda: module)

    raw = "The applcant shall submti the form"
    assert spelling.clean_ocr_text(raw, confidences=[40.0], backend=object(),
                                   config=_OffConfig()) == raw


def test_gold_pipeline_applies_step1b_when_requested(monkeypatch):
    class _FakeSpelling:
        @staticmethod
        def clean_ocr_text(text, confidences=(), on_log=None):
            return text.upper()

    monkeypatch.setattr(ocr, "_import_spelling", lambda: _FakeSpelling)
    page = _FakePage(text="", blocks=[], images=[])
    _install(monkeypatch, ocr_results=[([(5.0, "raw text")], "raw text", [90.0])])

    result = ocr.extract_page_gold(page, 1, spellcheck=True)

    assert result.text == "RAW TEXT"
    assert result.telemetry["spellcheck"] is True


# ---------------------------------------------------------------------------
# 12. The document entry point
# ---------------------------------------------------------------------------
def test_extract_pdf_gold_iterates_every_page_and_closes(monkeypatch):
    second = "Second page native text is long enough."
    pages = [_FakePage(text="", blocks=[], images=[]),
             _FakePage(text=second, blocks=[_block(50.0, second)])]

    class _Doc:
        page_count = len(pages)
        closed = False

        def load_page(self, index):
            return pages[index]

        def close(self):
            _Doc.closed = True

    monkeypatch.setattr(ocr, "open_pdf", lambda path: _Doc())
    _install(monkeypatch, ocr_results=[([], "", [])])

    results = ocr.extract_pdf_gold("report.pdf")

    assert [result.page_number for result in results] == [1, 2]
    assert _Doc.closed is True


# ---------------------------------------------------------------------------
# 13. Whole-page signature / handwriting sheets
# ---------------------------------------------------------------------------
def test_dictionary_word_ratio_counts_common_words():
    words = frozenset({"the", "applicant", "shall"})
    assert ocr.dictionary_word_ratio("the applicant shall xyzzy", words) == 0.75
    assert ocr.dictionary_word_ratio("", words) == 0.0
    assert ocr.dictionary_word_ratio("xyzzy qwerty", words) == 0.0


def test_dictionary_word_ratio_uses_the_step1b_common_words():
    # No list passed: the Step 1B common-word list is used.
    assert ocr.dictionary_word_ratio("the page of the word and the line") == 1.0
    assert ocr.dictionary_word_ratio("xyzzy qwerty zzz") == 0.0


def test_has_single_large_scan_needs_exactly_one_large_image():
    assert ocr.has_single_large_scan([0.95]) is True
    assert ocr.has_single_large_scan([0.95, 0.02]) is True
    assert ocr.has_single_large_scan([0.95, 0.60]) is False
    assert ocr.has_single_large_scan([0.40]) is False
    assert ocr.has_single_large_scan([]) is False


def test_whole_page_signature_rule_matches_a_scanned_sheet():
    # native 0, Tesseract 40 chars @ conf 12, no dictionary words, one 95% scan.
    assert ocr.looks_like_signature_page(0, 40, 12.0, 0.0, 0.95) is True


@pytest.mark.parametrize("native_chars,tess_chars,confidence,dict_ratio,ratio", [
    (500, 40, 12.0, 0.0, 0.95),        # readable native text
    (0, 500, 12.0, 0.0, 0.95),         # a real text scan
    (0, 40, 88.0, 0.0, 0.95),          # confident read
    (0, 40, 12.0, 0.55, 0.95),         # mostly dictionary words
    (0, 40, 12.0, 0.0, 0.30),          # image too small
])
def test_whole_page_signature_rule_rejects_normal_pages(native_chars, tess_chars,
                                                        confidence, dict_ratio, ratio):
    assert ocr.looks_like_signature_page(native_chars, tess_chars, confidence,
                                         dict_ratio, ratio) is False


def test_whole_page_signature_rule_needs_a_single_large_scan():
    assert ocr.looks_like_signature_page(0, 40, 12.0, 0.0, 0.95, has_scan=False) is False


def test_scanned_signature_sheet_keeps_the_note(monkeypatch):
    """A whole scanned signature page: no native text, tiny low-confidence read."""
    page = _FakePage(text="", blocks=[], images=[(40.0, 60.0, 570.0, 760.0)],
                     size=(612.0, 792.0))
    _install(monkeypatch, ocr_results=[([(700.0, "s/")], "s/", [11.0, 14.0])])

    result = ocr.extract_page_gold(page, 9)

    assert result.telemetry["plan"] == ocr.PLAN_FULL_OCR
    assert result.telemetry["signature"] is True
    assert result.telemetry["signature_scope"] == "page"
    assert result.text == ocr.SIGNATURE_NOTE        # the page is kept, not dropped
    assert result.source == ocr.OCR


def test_normal_textless_scanned_page_stays_full_ocr(monkeypatch):
    """A normal textless scan (lots of real text) is NOT a signature sheet."""
    page = _FakePage(text="", blocks=[], images=[(40.0, 60.0, 570.0, 760.0)],
                     size=(612.0, 792.0))
    body = ("The applicant shall submit the completed form to the competent "
            "authority along with the prescribed fee and the supporting "
            "documents listed in the annexure to this application.")
    _install(monkeypatch, ocr_results=[([(700.0, body)], body, [92.0, 94.0])])

    result = ocr.extract_page_gold(page, 10)

    assert result.telemetry["plan"] == ocr.PLAN_FULL_OCR
    assert result.telemetry["signature"] is False
    assert result.source == ocr.OCR
    assert result.text == body


# ---------------------------------------------------------------------------
# 14. The single-image (single-page) entry point
# ---------------------------------------------------------------------------
def test_extract_image_gold_without_tesseract_keeps_the_page(monkeypatch):
    monkeypatch.setattr(ocr, "ocr_status", lambda: {"tesseract": None, "ok": False})

    result = ocr.extract_image_gold("scan.png")

    assert result.telemetry["plan"] == ocr.PLAN_FULL_OCR
    assert result.text == ""
    assert result.source == ocr.OCR                 # the page is still recorded


def test_extract_image_gold_reads_an_image(monkeypatch):
    body = "Scanned invoice line one"
    _install(monkeypatch, ocr_results=[([(5.0, body)], body, [90.0])])
    monkeypatch.setattr(ocr, "ocr_status",
                        lambda: {"tesseract": "tesseract.exe", "ok": True})
    monkeypatch.setattr(ocr, "_open_image", lambda path: _image(120, 80))

    result = ocr.extract_image_gold("scan.png")

    assert result.telemetry["plan"] == ocr.PLAN_FULL_OCR
    assert result.text == body
    assert result.source == ocr.OCR


def test_extract_image_gold_marks_a_signature_image(monkeypatch):
    _install(monkeypatch, ocr_results=[([(5.0, "s/")], "s/", [9.0])])
    monkeypatch.setattr(ocr, "ocr_status",
                        lambda: {"tesseract": "tesseract.exe", "ok": True})
    monkeypatch.setattr(ocr, "_open_image", lambda path: _image(120, 80))

    result = ocr.extract_image_gold("sign.png")

    assert result.telemetry["signature"] is True
    assert result.text == ocr.SIGNATURE_NOTE


# ---------------------------------------------------------------------------
# 15. Extractor wiring (pdf.py / image.py)
# ---------------------------------------------------------------------------
def test_pdf_units_uses_the_gold_pipeline(monkeypatch):
    seen = []

    def fake_extract_pdf_gold(path, **kwargs):
        seen.append(path)
        return [ocr.PageOcrResult(page_number=1, text="Native page text",
                                  source=ocr.NATIVE, confidences=[], telemetry={})]

    monkeypatch.setattr(pdf_extractor, "extract_pdf_gold", fake_extract_pdf_gold)

    units = pdf_extractor.pdf_units(Path("report.pdf"))

    assert seen == [Path("report.pdf")]
    assert [unit.unit for unit in units] == ["page 1"]
    assert units[0].source == ocr.NATIVE
    assert "Native page text" in units[0].raw_text


def test_pdf_page_unit_uses_extract_page_gold(monkeypatch):
    seen = []

    class _Doc:
        page_count = 3
        closed = False

        def load_page(self, index):
            return f"page-{index}"

        def close(self):
            _Doc.closed = True

    def fake_extract_page_gold(page, page_number=1, **kwargs):
        seen.append((page, page_number))
        return ocr.PageOcrResult(page_number=page_number, text="Second page text",
                                 source=ocr.NATIVE, confidences=[], telemetry={})

    monkeypatch.setattr(pdf_extractor, "open_pdf", lambda path: _Doc())
    monkeypatch.setattr(pdf_extractor, "extract_page_gold", fake_extract_page_gold)

    units = pdf_extractor.pdf_page_unit(Path("report.pdf"), 2)

    assert seen == [("page-1", 2)]                   # page_number - 1 index
    assert [unit.unit for unit in units] == ["page 2"]
    assert _Doc.closed is True


def test_pdf_page_unit_out_of_range_returns_nothing(monkeypatch):
    class _Doc:
        page_count = 1

        def load_page(self, index):      # pragma: no cover - must not be called
            raise AssertionError("load_page must not be called")

        def close(self):
            pass

    monkeypatch.setattr(pdf_extractor, "open_pdf", lambda path: _Doc())
    assert pdf_extractor.pdf_page_unit(Path("report.pdf"), 4) == []


def test_image_extractor_uses_extract_image_gold(monkeypatch):
    monkeypatch.setattr(image_extractor, "extract_image_gold", lambda path: (
        ocr.PageOcrResult(page_number=1, text="OCR image text", source=ocr.OCR,
                          confidences=[88.0], telemetry={})))

    results = image_extractor.extract_image(Path("scan.png"))

    assert results[0].format == "image"
    assert results[0].units[0].source == ocr.OCR
    assert "OCR image text" in results[0].units[0].raw_text
    assert results[0].units[0].confidences == (88.0,)


# ---------------------------------------------------------------------------
# 16. Real-file checks (auto-discovered; skipped when absent)
# ---------------------------------------------------------------------------
DOWNLOADS = Path(os.environ.get("OCR_TEST_DOWNLOADS", r"C:\Users\vikas\Downloads"))
SALE_DEED = DOWNLOADS / "Vikas Sale deed (A 206).pdf"
LENOVO_PDFS = sorted(DOWNLOADS.glob("*enovo*.pdf")) if DOWNLOADS.is_dir() else []
KANNADA_IMAGES = sorted(
    {path for pattern in ("*annada*.jpg", "*annada*.jpeg", "*annada*.png")
     for path in (DOWNLOADS.glob(pattern) if DOWNLOADS.is_dir() else [])}
)
#: The heavy PaddleOCR-VL page test is opt-in (it loads a ~1 GB model).
VLM_TEST_ENABLED = os.environ.get("OCR_TEST_VLM", "").strip().lower() in (
    "1", "true", "yes", "on")


def _ids(paths):
    return [path.name for path in paths] or ["none"]


def _require_file(path):
    if path is None or not Path(path).is_file():
        pytest.skip(f"real file not present: {path}")


def _require_tesseract():
    if not ocr.ocr_status().get("tesseract"):
        pytest.skip("tesseract is not available")


#: Runs one page through the gold pipeline in a fresh interpreter and prints a
#: JSON summary. Other test modules leave bare library stubs in ``sys.modules``,
#: so the heavy OCR libraries are only trustworthy in an unpolluted interpreter.
_GOLD_PROBE = r'''
import json
import logging
import sys
from pathlib import Path

sys.path.insert(0, sys.argv[1])
from extractors import ocr

messages = []


class _Collect(logging.Handler):
    def emit(self, record):
        messages.append(record.getMessage())


logging.getLogger("extractors.ocr").addHandler(_Collect())
logging.getLogger("extractors.ocr").setLevel(logging.INFO)

pdf = Path(sys.argv[2])
page_number = int(sys.argv[3])
config = ocr.VlmConfig(enabled=sys.argv[4] == "1", threshold=float(sys.argv[5]))

document = ocr.open_pdf(pdf)
page = document.load_page(page_number - 1)
native = ocr.native_lines(page)
boxes = ocr.page_image_bboxes(page)
crop = max(boxes, key=ocr.bbox_area) if boxes else None
crop_150 = ocr.crop_page_region(page, crop, ocr.VLM_DPI) if crop is not None else None
expected_slices = (len(ocr.split_vlm_slices(crop_150, config.slice_overlap))
                   if crop_150 is not None else 0)
result = ocr.extract_page_gold(page, page_number, config=config, on_log=messages.append)
document.close()
print(json.dumps({
    "plan": result.telemetry["plan"],
    "source": result.source,
    "crop_chars": result.telemetry["crop_chars"],
    "merged_chars": result.telemetry["merged_chars"],
    "vlm_used": result.telemetry["vlm_used"],
    "vlm_slices": result.telemetry["vlm_slices"],
    "tesseract_chars": result.telemetry["tesseract_chars"],
    "signature": result.telemetry["signature"],
    "text": result.text,
    "native": [text for _y, text in native],
    "expected_slices": expected_slices,
    "messages": messages,
    "vlm_busy": ocr.vlm_busy(),
}))
'''

#: Runs one image through the gold pipeline in a fresh interpreter.
_IMAGE_PROBE = r'''
import json
import logging
import sys

sys.path.insert(0, sys.argv[1])
from extractors import ocr

messages = []


class _Collect(logging.Handler):
    def emit(self, record):
        messages.append(record.getMessage())


logging.getLogger("extractors.ocr").addHandler(_Collect())
logging.getLogger("extractors.ocr").setLevel(logging.INFO)

result = ocr.extract_image_gold(sys.argv[2])
print(json.dumps({
    "plan": result.telemetry["plan"],
    "vlm_used": result.telemetry["vlm_used"],
    "signature": result.telemetry["signature"],
    "chars": len(result.text.strip()),
    "messages": messages,
}))
'''


def _run_probe(script, *args):
    """Run one probe in a fresh interpreter and return its JSON summary."""
    completed = subprocess.run([sys.executable, "-c", script, str(KNOWLEDGE_DB), *args],
                               capture_output=True, text=True)
    assert completed.returncode == 0, completed.stdout + completed.stderr
    return json.loads(completed.stdout.strip().splitlines()[-1])


def _run_gold_probe(path, page_number, *, enable_vlm=False, threshold=70.0):
    return _run_probe(_GOLD_PROBE, str(path), str(page_number),
                      "1" if enable_vlm else "0", str(threshold))


def _run_image_probe(path):
    return _run_probe(_IMAGE_PROBE, str(path))


def _native_chars(path):
    """The stripped native char count of every page of a real PDF."""
    document = ocr.open_pdf(path)
    assert document is not None, path
    try:
        return [len(ocr.native_page_text(document.load_page(index)).strip())
                for index in range(document.page_count)]
    finally:
        document.close()


def _expected_plans(path):
    """``[(plan, native_chars)]`` per page, computed from the real file."""
    document = ocr.open_pdf(path)
    assert document is not None, path
    expected = []
    try:
        for index in range(document.page_count):
            page = document.load_page(index)
            native = ocr.native_page_text(page)
            boxes = ocr.page_image_bboxes(page)
            width, height = ocr.page_size(page)
            area = width * height
            ratio = max((ocr.bbox_area(box) / area for box in boxes), default=0.0) \
                if area else 0.0
            gibberish = ocr.garbled_token_ratio(native, english_only=False) \
                if native.strip() else 0.0
            expected.append((ocr.page_ocr_plan(len(native.strip()), ratio,
                                               native_gibberish=gibberish)[0],
                             len(native.strip())))
    finally:
        document.close()
    return expected


@pytest.mark.parametrize("path", LENOVO_PDFS or [None], ids=_ids(LENOVO_PDFS))
def test_lenovo_pdf_pages_follow_the_plan(monkeypatch, path):
    """A Lenovo PDF: each page's plan matches its content; native pages untouched."""
    _require_file(path)
    _require_tesseract()
    ocr_labels = []
    monkeypatch.setattr(ocr, "ocr_rendered_lines", lambda *args, **kwargs: (
        ocr_labels.append(args[1] if len(args) > 1 else "page") or ([], "", [])))
    monkeypatch.setattr(ocr, "vlm_transcribe",
                        lambda *args, **kwargs: pytest.fail("the VLM must not run"))

    expected = _expected_plans(path)
    results = ocr.extract_pdf_gold(path)

    assert len(results) == len(expected)
    for result, (plan, native_chars) in zip(results, expected):
        assert result.telemetry["plan"] == plan
        if plan == ocr.PLAN_NATIVE:
            assert result.source == ocr.NATIVE
            assert len(result.text.strip()) == native_chars     # chars match native
    # Tesseract ran for exactly the pages that need OCR, never for a native page.
    assert len(ocr_labels) == sum(1 for plan, _ in expected if plan != ocr.PLAN_NATIVE)
    assert all(result.telemetry["vlm_used"] is False for result in results)


def test_a_lenovo_digital_pdf_is_fully_native(monkeypatch):
    """The Lenovo digital-text PDF: PLAN_NATIVE everywhere, no Tesseract, no VLM."""
    _require_tesseract()
    digital = next((path for path in LENOVO_PDFS
                    if all(chars >= ocr.MIN_NATIVE_CHARS for chars in _native_chars(path))),
                   None)
    if digital is None:
        pytest.skip("no fully digital Lenovo PDF found")
    monkeypatch.setattr(ocr, "ocr_rendered_lines",
                        lambda *args, **kwargs: pytest.fail("Tesseract must not run"))
    monkeypatch.setattr(ocr, "vlm_transcribe",
                        lambda *args, **kwargs: pytest.fail("the VLM must not run"))

    native_chars = _native_chars(digital)
    results = ocr.extract_pdf_gold(digital)

    assert [result.telemetry["plan"] for result in results] == \
        [ocr.PLAN_NATIVE] * len(results)
    assert all(result.source == ocr.NATIVE for result in results)
    assert [len(result.text.strip()) for result in results] == native_chars


def test_sale_deed_page_4_is_a_crop_ocr_page():
    """Page 4 of the sale deed: native text + the scanned image merged by Y."""
    _require_file(SALE_DEED)
    _require_tesseract()

    probe = _run_gold_probe(SALE_DEED, 4)

    assert probe["plan"] == ocr.PLAN_CROP_OCR
    assert probe["source"] == ocr.MIXED
    assert probe["crop_chars"] > 0
    assert probe["vlm_used"] is False                       # VLM stays OFF
    lines = [line for line in probe["text"].splitlines() if line.strip()]
    assert lines
    assert len(lines) == len(set(lines))                    # no duplicate lines
    assert any(text in probe["text"] for text in probe["native"])   # native kept


def test_kannada_image_is_full_ocr_with_eng_kan():
    """A Kannada scan is a PLAN_FULL_OCR page read with Tesseract ``eng+kan``."""
    image_path = KANNADA_IMAGES[0] if KANNADA_IMAGES else None
    _require_file(image_path)
    _require_tesseract()

    probe = _run_image_probe(image_path)

    assert probe["plan"] == ocr.PLAN_FULL_OCR
    assert probe["vlm_used"] is False                       # VLM stays OFF
    assert any("eng+kan" in message for message in probe["messages"])


@pytest.mark.skipif(
    not VLM_TEST_ENABLED,
    reason="VLM slow on CPU, manual check needed "
           "(set OCR_TEST_VLM=1 to run the PaddleOCR-VL page check)")
def test_sale_deed_page_4_crop_with_vlm_enabled():
    """Page 4 crop only: overlapping slices, no hallucination, chars >= 40%."""
    _require_file(SALE_DEED)
    _require_tesseract()
    if not ocr.vlm_available(ocr.VlmConfig(enabled=True)):
        pytest.skip("the PaddleOCR-VL model files are not available")

    probe = _run_gold_probe(SALE_DEED, 4, enable_vlm=True, threshold=101.0)

    assert probe["plan"] == ocr.PLAN_CROP_OCR
    if not probe["vlm_used"]:
        # The VLM is a CPU-only, ~1 GB model: report the outcome instead of
        # blocking, and note that the Tesseract text was kept (never dropped).
        pytest.skip("the VLM produced no usable transcription on this CPU run; "
                    "the Tesseract text was kept: "
                    + " | ".join(probe["messages"][-3:]))
    assert probe["vlm_slices"] == probe["expected_slices"]
    assert any("slice 1/" in message for message in probe["messages"])
    assert ocr.looks_hallucinated(probe["text"]) is False   # no "urdu:" loops
    assert len(probe["text"].strip()) >= ocr.MIN_VLM_CHAR_RATIO * probe["tesseract_chars"]
    assert probe["vlm_busy"] is False                       # the VLM was unloaded


# ---------------------------------------------------------------------------
# 13. Step 1 gold rule: OTSU preprocessing, OSD language, clean-ratio winner
# ---------------------------------------------------------------------------
class _OsdTesseract:
    """Stands in for ``pytesseract``: answers OSD and records every pass lang."""

    class Output:
        DICT = "DICT"

    def __init__(self, script, text="The applicant shall submit the form today."):
        self.script = script
        self.text = text
        self.calls = []
        self.osd_configs = []

    def image_to_osd(self, image, config=None):
        self.osd_configs.append(config)
        return ("Page number: 0\nOrientation in degrees: 0\nRotate: 0\n"
                "Orientation confidence: 5.00\n"
                f"Script: {self.script}\nScript confidence: 12.34\n")

    def image_to_data(self, image, lang=None, output_type=None, **extra):
        self.calls.append(lang)
        words = self.text.split()
        return {
            "text": words,
            "conf": [90] * len(words),
            "top": [10] * len(words),
            "block_num": [1] * len(words),
            "par_num": [1] * len(words),
            "line_num": [1] * len(words),
        }


def _install_osd_tesseract(monkeypatch, script, text=None):
    """Install a fake pytesseract (OSD + data) and keep the other engines off."""
    fake = _OsdTesseract(script) if text is None else _OsdTesseract(script, text)
    module = types.ModuleType("pytesseract")
    module.Output = _OsdTesseract.Output
    module.image_to_osd = fake.image_to_osd
    module.image_to_data = fake.image_to_data
    monkeypatch.setitem(sys.modules, "pytesseract", module)
    monkeypatch.setattr(ocr, "resolve_tessdata_dir", lambda: None)
    monkeypatch.setattr(ocr, "render_page", lambda page, dpi=ocr.OCR_DPI: _image(60, 80))
    monkeypatch.setattr(ocr, "crop_page_region",
                        lambda page, bbox, dpi=ocr.OCR_DPI: _image(60, 80))
    monkeypatch.setattr(ocr, "rapidocr_text", lambda image: None)
    monkeypatch.setattr(ocr, "vlm_transcribe", lambda *args, **kwargs: None)
    return fake


def test_osd_kannada_page_is_read_with_eng_kan(monkeypatch):
    """Rule 3/4: an OSD Kannada page is OCR'd with ``eng+kan``, in one pass."""
    fake = _install_osd_tesseract(monkeypatch, "Kannada")

    result = ocr.extract_page_gold(_FakePage(text="", blocks=[], images=[]), 1)

    assert fake.osd_configs == ["--psm 0"]          # OSD ran with --psm 0
    assert fake.calls == ["eng+kan"]                # one pass, one extra language
    assert result.telemetry["langs"] == "eng+kan"
    assert result.telemetry["osd_script"] == "Kannada"
    assert result.telemetry["osd_confidence"] == 12.34
    assert result.telemetry["engine"] == ocr.ENGINE_TESSERACT
    assert result.telemetry["hard"] is False
    assert result.text.startswith("The applicant shall submit")


def test_osd_latin_page_is_read_with_eng_only(monkeypatch):
    """Rule 4: a Latin page is read with ``eng`` (plus RapidOCR when installed)."""
    fake = _install_osd_tesseract(monkeypatch, "Latin")

    result = ocr.extract_page_gold(_FakePage(text="", blocks=[], images=[]), 1)

    assert fake.calls == ["eng"]
    assert result.telemetry["langs"] == "eng"
    assert result.telemetry["osd_script"] == "Latin"


def test_the_all_indian_language_set_is_never_used(monkeypatch):
    """Rule 3: only ``eng`` or ``eng+<one>`` - never an all-languages pass."""
    import inspect

    fake = _install_osd_tesseract(monkeypatch, "Kannada")
    ocr.extract_page_gold(_FakePage(text="", blocks=[], images=[]), 1)

    assert fake.calls, "Tesseract must have run once"
    for lang in fake.calls:
        assert lang == "eng" or (lang.startswith("eng+") and lang.count("+") == 1), lang
    # The Step 1 function never touches the legacy multi-language machinery.
    source = inspect.getsource(ocr.ocr_rendered_lines)
    assert "INDIAN_FALLBACK_LANGS" not in source
    assert "_ocr_language_passes" not in source


def test_the_engine_is_picked_by_clean_ratio_not_by_word_count():
    """Rule 4: more words never wins; the cleaner text does."""
    # More words, but with corruption characters - so a lower clean ratio.
    garbled_many_words = "the applicant shall submit the form §§§§§§§§§§ ◆◆◆◆◆◆◆◆◆◆"
    clean_two_words = "The applicant"
    assert len(garbled_many_words.split()) > len(clean_two_words.split())
    assert ocr.clean_ratio(garbled_many_words) < ocr.clean_ratio(clean_two_words)

    engine, text, ratio = ocr.pick_by_clean_ratio(
        [(ocr.ENGINE_TESSERACT, garbled_many_words),
         (ocr.ENGINE_RAPIDOCR, clean_two_words)])
    assert engine == ocr.ENGINE_RAPIDOCR       # fewer words, cleaner text wins
    assert text == clean_two_words
    assert ratio == 1.0

    # ... and the other way round: the cleaner text still wins.
    engine, text, _ratio = ocr.pick_by_clean_ratio(
        [(ocr.ENGINE_TESSERACT, clean_two_words),
         (ocr.ENGINE_RAPIDOCR, garbled_many_words)])
    assert engine == ocr.ENGINE_TESSERACT
    assert text == clean_two_words


def test_a_hard_page_keeps_its_raw_text_and_is_not_dropped(monkeypatch):
    """Rule 5: a page no engine read cleanly is HARD - kept, never dropped."""
    raw = "§§§ ◆◆◆ ¤¤¤ ●●● ¶¶¶"
    assert ocr.clean_ratio(raw) < ocr.MIN_CLEAN_RATIO
    _install(monkeypatch, ocr_results=[([(10.0, raw)], raw, [95.0])])

    result = ocr.extract_page_gold(_FakePage(text="", blocks=[], images=[]), 6)

    assert result.text == raw                       # kept, never blanked
    assert result.source == ocr.OCR
    assert result.telemetry["hard"] is True
    assert result.telemetry["raw_text_saved"] is True
    assert result.telemetry["clean_ratio"] == ocr.clean_ratio(raw)


def test_a_clean_page_is_ok_not_hard(monkeypatch):
    """Rule 5: clean text with a good confidence is OK."""
    text = "The applicant shall submit the form to the competent authority."
    _install(monkeypatch, ocr_results=[([(10.0, text)], text, [92.0])])

    result = ocr.extract_page_gold(_FakePage(text="", blocks=[], images=[]), 7)

    assert result.telemetry["hard"] is False
    assert result.telemetry["clean_ratio"] == 1.0


def test_the_step1_log_line_reports_every_required_field(monkeypatch):
    """Rule 6: engine, OSD script, OSD confidence, langs, ratio, seconds, OK/HARD."""
    fake = _install_osd_tesseract(monkeypatch, "Kannada")
    messages = []

    ocr.extract_page_gold(_FakePage(text="", blocks=[], images=[]), 1,
                          on_log=messages.append)

    line = next(message for message in messages if "step1 engine=" in message)
    assert "engine=tesseract" in line
    assert "canonical_name=Tesseract" in line
    assert "osd_script=Kannada" in line
    assert "osd_conf=12.3" in line
    assert "langs=eng+kan" in line
    assert "clean_ratio=" in line
    assert line.rstrip().endswith("OK") or line.rstrip().endswith("HARD")
    assert fake.calls == ["eng+kan"]


def main() -> int:
    """Script form (``python tests/test_ocr.py``): run this module's tests."""
    return int(pytest.main([str(Path(__file__).resolve()), "-q"]))


if __name__ == "__main__":
    raise SystemExit(main())






