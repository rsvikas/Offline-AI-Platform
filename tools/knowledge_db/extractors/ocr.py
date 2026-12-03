"""Repo-relative OCR toolchain discovery (tesseract + poppler) and OCR calls.

Lookup order, with nothing machine specific hard-coded:

  1. an explicit ``TESSERACT_CMD`` / ``POPPLER_PATH`` environment override,
  2. the repo-relative bundle under ``<repo>/tools/ocr/``,
  3. the normal ``PATH`` search.

The heavy OCR imports (``pytesseract``, ``pdf2image``, ``PIL``) are performed
lazily inside the OCR functions so importing this package never requires them.
"""
from __future__ import annotations

import logging
import os
import re
import shutil
import threading
import time
import traceback
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

try:  # the extractor's unit sources (same strings when base is unavailable)
    from .base import MIXED, NATIVE, OCR
except Exception:  # pragma: no cover - ocr.py imported outside the package
    NATIVE, OCR, MIXED = "native", "ocr", "mixed"

try:  # the live per-page observer (the portal's "Live Extracted Text" panel)
    from .base import emit_page
except Exception:  # pragma: no cover - the hook is optional
    def emit_page(document, page, payload):  # type: ignore[misc]
        """No-op fallback when the extractor package is used standalone."""
        return None

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Failure logging: a full stack trace, in the module log AND in the job log
# ---------------------------------------------------------------------------
def format_traceback(exc: Optional[BaseException] = None) -> str:
    """The complete stack trace for the current (or the given) exception.

    ``traceback.format_exc()`` only works inside an ``except`` block; when it has
    nothing (or the caller passes an exception outside one) the trace is rebuilt
    from ``exc`` so a failure is never logged without its frames.
    """
    text = traceback.format_exc()
    if text and text.strip() and text.strip() != "NoneType: None":
        return text.rstrip()
    if exc is not None:
        try:
            return "".join(
                traceback.format_exception(type(exc), exc, exc.__traceback__)
            ).rstrip()
        except Exception:  # pragma: no cover - a hostile __traceback__ must not fail a page
            return ""
    return ""


def log_failure(message: str, exc: Optional[BaseException] = None, *, log=None,
                level: str = "warning") -> str:
    """Log a failure WITH its full stack trace (module log + optional job log).

    The trace is embedded in the message text, not passed as ``exc_info``: the
    portal's job log stores ``record.getMessage()``, so an ``exc_info`` traceback
    would never reach the job. Every line of the trace is kept as-is - the job
    log stores one multi-line entry and the UI renders it verbatim.
    """
    trace = format_traceback(exc)
    text = f"{message}\n{trace}" if trace else message
    getattr(logger, level, logger.warning)(text)
    if log is not None:
        try:
            log(text)
        except Exception:  # pragma: no cover - a broken callback must not fail a page
            pass
    return text


def page_label(page_number: Optional[int], total_pages: int = 0) -> str:
    """``page 3 of 12`` when the total is known, else ``page 3``."""
    if page_number is None:
        return "page ?"
    if total_pages and total_pages > 0:
        return f"page {page_number} of {total_pages}"
    return f"page {page_number}"


def _page_number_of(page) -> Optional[int]:
    """The 1-based page number of a PyMuPDF page, or ``None`` when unknown."""
    number = getattr(page, "number", None)
    try:
        return int(number) + 1 if number is not None else None
    except (TypeError, ValueError):
        return None


def _image_size(image) -> str:
    """``"1240x1754px"`` for a PIL image, or ``"?"`` when the size is unknown."""
    size = getattr(image, "size", None)
    try:
        width, height = size
        return f"{int(width)}x{int(height)}px"
    except (TypeError, ValueError):
        return "?"

OCR_TESSERACT_ENV = "TESSERACT_CMD"   # optional: full path to the tesseract binary
OCR_POPPLER_ENV = "POPPLER_PATH"      # optional: directory holding pdftoppm

# <repo>/tools/knowledge_db/extractors/ocr.py -> parents[3] is the repo root.
_REPO_ROOT = Path(__file__).resolve().parents[3]
OCR_TOOLS_DIR = _REPO_ROOT / "tools" / "ocr"

TESSERACT_BINARY_NAMES = ("tesseract.exe", "tesseract")
PDFTOPPM_BINARY_NAMES = ("pdftoppm.exe", "pdftoppm")
# Poppler ships its binaries in different sub-directories depending on the
# distribution (the Windows "poppler/Library/bin" layout, or a plain "bin").
POPPLER_BIN_CANDIDATES = (("poppler", "Library", "bin"), ("poppler", "bin"))

# --- Two-pass OCR language selection ----------------------------------------
#: Pass 1: English only. Fast, and correct for the common English document.
PRIMARY_LANG = "eng"
#: Pass 2: English + Kannada, tried only when ``kan.traineddata`` is installed.
KANNADA_LANG = "eng+kan"
#: Indian languages offered to the final multi-language fallback, in order.
INDIAN_FALLBACK_LANGS = ("kan", "hin", "tam", "tel", "mal", "ben", "mar", "guj",
                         "pan", "ori")
#: Optional override for the tesseract ``tessdata`` directory.
OCR_TESSDATA_ENV = "TESSDATA_PREFIX"

#: A pass whose mean word confidence is below this is retried with a wider set.
MIN_MEAN_CONFIDENCE = 70.0
#: A pass with more than this share of garbled / non-ASCII / noisy tokens is
#: retried with a wider set.
MAX_GARBLED_TOKEN_FRACTION = 0.10
#: Tokens shorter than this are never called noisy: too little to judge.
MIN_GARBLED_TOKEN_CHARS = 4
#: A token whose non-alphanumeric symbol share exceeds this is called noisy.
MAX_TOKEN_SYMBOL_RATIO = 0.30

# --- Mixed English + non-Latin page: the Latin-gibberish signal (Pass 1 only)
#: A non-Latin page (Kannada, say) misread as Latin by the ``eng`` model leaves
#: confident Latin gibberish ("jSBLLSIN", a long consonant run, a vowel-less
#: token). Any such token makes Pass 1 unreliable even when the mean confidence
#: and the overall garbled ratio look perfectly fine.
#: A token this long or more that hides a lowercase letter before 2+ uppercase
#: letters is gibberish; short known prefixes ("iOS", "macOS") fall below this
#: and standard CamelCase ("camelCase") has a single internal uppercase.
MIXED_CASE_MIN_CHARS = 6
#: An alphabetic token this long or more with no vowel is gibberish; short
#: acronyms ("RTI", "PDF", "CPU") fall below this.
VOWELLESS_MIN_CHARS = 5
#: The vowels the gibberish signal recognises ("y" counts as a vowel here).
VOWELS = frozenset("aeiouy")
#: A lowercase letter followed by two or more uppercase letters ("jSBLLSIN").
_MIXED_CASE_RE = re.compile(r"[a-z][A-Z]{2,}")
#: Five or more consecutive consonants ("y" is a vowel, so it never extends one).
_CONSONANT_RUN_RE = re.compile(r"[bcdfghjklmnpqrstvwxz]{5,}", re.IGNORECASE)

# --- Gold OCR pipeline: native-first, Tesseract-first, optional VLM ----------
# The optional PaddleOCR-VL fallback runs only *after* Tesseract and only for the
# single page/crop whose Tesseract result is poor. It is OFF by default, so a
# build behaves exactly as before until it is switched on.
#: Master switch for the optional PaddleOCR-VL fallback (default: off).
# --- Local model folders, relative to repo root, never hardcoded C:\... ---
# ocr.py is at tools/knowledge_db/extractors/ocr.py, so repo root is 4 levels up.
_RAPIDOCR_MODEL_DIR = _REPO_ROOT / "tools" / "ocr" / "models" / "rapidocr"
_BACKEND_MODELS_DIR = _REPO_ROOT / "creator-portal" / "backend" / "models"
_RAPIDOCR_ENGINE = None
VLM_OCR_ENABLED = False
#: The PaddleOCR-VL GGUF model (``llama.cpp``) used for the fallback.
VLM_OCR_MODEL_PATH = str(_BACKEND_MODELS_DIR / "PaddleOCR-VL-1.5.gguf")
#: The matching multimodal projector (``mmproj``) for the same model.
VLM_OCR_MMPROJ_PATH = str(_BACKEND_MODELS_DIR / "PaddleOCR-VL-1.5-mmproj.gguf")
#: A Tesseract result whose mean word confidence is below this goes to VLM.
VLM_OCR_THRESHOLD = 70.0
#: VLM context window (tokens) - deliberately large, a full page needs it.
VLM_OCR_N_CTX = 8192
#: VLM answer cap (tokens).
VLM_OCR_MAX_TOKENS = 2048
#: VLM prompt batch size (tokens).
VLM_OCR_N_BATCH = 1024
#: Share of the page height two VLM slices overlap (0.10 = 10%).
VLM_OCR_SLICE_OVERLAP = 0.10
#: The one transcription prompt: no additions, no paraphrase, tables as lines.
VLM_OCR_PROMPT = "Transcribe exact text, do not add, do not rephrase, keep tables as lines"

# --- Gold pipeline page / crop rules ----------------------------------------
#: Rule 1: native text at least this long (and with little gibberish) is kept
#: as-is and never OCR'd. Below it the page goes through Step 1.
MIN_NATIVE_CHARS = 100
#: An embedded image covering at least this share of the page area is "large".
LARGE_IMAGE_AREA_RATIO = 0.25
#: A page/crop image taller than this is split into overlapping VLM slices.
VLM_SLICE_HEIGHT = 1500
#: A Tesseract result with more than this share of garbled tokens goes to VLM.
VLM_GARBLED_RATIO = 0.30
#: A VLM result shorter than this share of the Tesseract text is discarded.
MIN_VLM_CHAR_RATIO = 0.40
#: Tesseract/OCR render resolution (DPI) for pages and crops.
OCR_DPI = 300
#: VLM render resolution (DPI) - lower, so the image costs fewer tokens.
VLM_DPI = 150
#: Deskew search: the largest angle (degrees) and the step between candidates.
DESKEW_MAX_ANGLE = 5.0
DESKEW_STEP = 0.5
#: The deskew search runs on a copy no wider than this many pixels.
DESKEW_SAMPLE_WIDTH = 800
#: Below this many characters a page/crop is a signature, not a transcription.
SIGNATURE_MIN_CHARS = 3
#: ... and only when the region is not (almost) the whole page: a whole-page scan
#: with no text is a blank/scanned page, not a signature.
MAX_SIGNATURE_AREA_RATIO = 0.95
#: The note kept in place of a transcribed signature / handwriting.
SIGNATURE_NOTE = "Signature, not transcribed"
# --- Whole-page signature / handwriting rule --------------------------------
#: A page with fewer native characters than this may be a scanned signature sheet.
SIGNATURE_PAGE_MAX_NATIVE_CHARS = 20
#: ... whose whole-page Tesseract read is this small ...
SIGNATURE_PAGE_MAX_TESS_CHARS = 100
#: ... this low-confidence ...
SIGNATURE_PAGE_MAX_CONFIDENCE = 30.0
#: ... and this free of dictionary words ...
SIGNATURE_PAGE_MAX_DICT_RATIO = 0.20
#: ... on a single large scan covering at least this share of the page.
SIGNATURE_PAGE_MIN_IMAGE_RATIO = 0.50
# --- Hallucination markers in VLM output ------------------------------------
#: A line repeated this many times reads as a VLM loop.
HALLUCINATION_REPEAT_LINES = 3
#: This many repeated language tags ("urdu:", "text:") read as a VLM loop.
HALLUCINATION_TAG_REPEAT = 3
#: The number-loop / non-word gates only apply from this many lines / tokens.
HALLUCINATION_MIN_LINES = 4
HALLUCINATION_MIN_TOKENS = 10
#: A VLM answer with fewer alphabetic tokens than this share reads as fabrication.
HALLUCINATION_MIN_ALPHA_RATIO = 0.20
#: Page OCR plans returned by :func:`page_ocr_plan`.
PLAN_NATIVE = "native"
PLAN_FULL_OCR = "full_ocr"
PLAN_CROP_OCR = "crop_ocr"

# --- Step 1 gold OCR rule: native gate, OSD language, clean-ratio winner -----
# Rule 1: a native text layer of MIN_NATIVE_CHARS+ characters with little
# gibberish is used as-is; everything else goes through Step 1.
# Rule 1: more gibberish than this means the native layer is not readable. It is
# deliberately the same 10% the module already treats as "too garbled to trust"
# (``MAX_GARBLED_TOKEN_FRACTION``): a real digital invoice with part numbers sits
# at 2.6-5.5%, so a tighter cap would OCR pages that are perfectly readable.
MAX_NATIVE_GIBBERISH = 0.10
# Rule 2: preprocessing is grey + OTSU threshold only (no upscale by default).
#: Rule 5: the clean ratio a page needs; below it (or with low confidence) the
#: page is HARD - kept with its raw text, never dropped.
MIN_CLEAN_RATIO = 0.90
#: Rule 5: a mean word confidence below this also makes the page HARD.
MIN_OK_CONFIDENCE = 60.0
#: Rule 3: the entity label written in the per-page Step 1 log line.
TESSERACT_ENTITY = "【entity-Tesseract¦canonical_name=Tesseract】"
#: Rule 3: OSD ``Script:`` -> Tesseract language code. Generic table only: it
#: names no document and no default language, and never builds a "all languages"
#: string. Unknown scripts fall back to ``eng`` (see :func:`step1_languages`).
OSD_SCRIPT_TO_LANG = {
    "kannada": "kan",
    "devanagari": "hin",
    "tamil": "tam",
    "telugu": "tel",
    "malayalam": "mal",
    "bengali": "ben",
    "gujarati": "guj",
    "gurmukhi": "pan",
    "oriya": "ori",
    "odia": "ori",
    "latin": "eng",
    "arabic": "ara",
    "chinese": "chi_sim",
    "han": "chi_sim",
    "hans": "chi_sim",
    "hant": "chi_tra",
    "japanese": "jpn",
    "korean": "kor",
    "thai": "tha",
    "cyrillic": "rus",
    "greek": "ell",
    "hebrew": "heb",
    "urdu": "urd",
    "sinhala": "sin",
    "myanmar": "mya",
    "khmer": "khm",
    "lao": "lao",
    "tibetan": "bod",
    "georgian": "kat",
    "armenian": "hye",
    "ethiopic": "amh",
    "cherokee": "chr",
    "nepali": "nep",
}
#: Rule 4: the scripts that are the Latin model's job (``eng`` + RapidOCR).
LATIN_SCRIPTS = frozenset({"latin"})
#: Rule 4: the two engines compared by clean ratio on a Latin page.
ENGINE_TESSERACT = "tesseract"
ENGINE_RAPIDOCR = "rapidocr"
#: Characters that count as "normal" in :func:`clean_ratio` (letters and digits
#: are counted with ``str.isalnum``, so every script is covered).
NORMAL_PUNCTUATION = frozenset(".,;:!?'\"()[]{}<>/\\|-_=+*&%$#@~^`\u2013\u2014\u2018\u2019\u201c\u201d")
#: Rule 6: the OSD invocation (script detection only).
OSD_CONFIG = "--psm 0"
# --- Optional environment overrides (the constants above are the defaults) ---
VLM_OCR_ENABLED_ENV = "VLM_OCR_ENABLED"
VLM_OCR_MODEL_ENV = "VLM_OCR_MODEL_PATH"
VLM_OCR_MMPROJ_ENV = "VLM_OCR_MMPROJ_PATH"
VLM_OCR_THRESHOLD_ENV = "VLM_OCR_THRESHOLD"
VLM_OCR_N_CTX_ENV = "VLM_OCR_N_CTX"
VLM_OCR_MAX_TOKENS_ENV = "VLM_OCR_MAX_TOKENS"
VLM_OCR_N_BATCH_ENV = "VLM_OCR_N_BATCH"
VLM_OCR_SLICE_OVERLAP_ENV = "VLM_OCR_SLICE_OVERLAP"

#: A line that is only a language / field tag ("urdu:", "text:", "answer:").
_VLM_TAG_RE = re.compile(r"^\s*\w{2,20}\s*:\s*$", re.MULTILINE)
#: A named language tag anywhere in the text ("urdu:", "kannada:").
_VLM_LANGUAGE_TAG_RE = re.compile(
    r"\b(?:urdu|hindi|english|kannada|tamil|telugu|malayalam|bengali|marathi|"
    r"gujarati|punjabi|arabic|chinese|japanese|korean|spanish|french|german|"
    r"russian|portuguese|italian)\s*:",
    re.IGNORECASE,
)
#: A numbered-list line carrying no real text ("1.", "2)", "- 3", "•").
_VLM_NUMBER_ONLY_RE = re.compile(r"^\s*(?:[-*\u2022]|\d+[.)])?\s*\d*[.)]?\s*$")

_OCR_STATE: Optional[Dict[str, object]] = None


def _first_which(names, path: Optional[str] = None) -> Optional[str]:
    """Return the first ``shutil.which`` hit for ``names`` (``.exe`` aware)."""
    for name in names:
        found = shutil.which(name, path=path)
        if found:
            return found
    return None


def repo_tesseract_cmd() -> Optional[str]:
    """Repo-relative tesseract binary (``tools/ocr/tesseract``), or ``None``."""
    directory = OCR_TOOLS_DIR / "tesseract"
    for name in TESSERACT_BINARY_NAMES:
        candidate = directory / name
        if candidate.is_file():
            return str(candidate)
    return None


def repo_poppler_bin() -> Optional[Path]:
    """Repo-relative poppler ``bin`` directory holding pdftoppm, or ``None``."""
    for parts in POPPLER_BIN_CANDIDATES:
        directory = OCR_TOOLS_DIR.joinpath(*parts)
        if any((directory / name).is_file() for name in PDFTOPPM_BINARY_NAMES):
            return directory
    return None


def _resolve_ocr_tools() -> Dict[str, object]:
    """Locate tesseract/pdftoppm: env override -> repo tools/ocr -> PATH."""
    tesseract = os.environ.get(OCR_TESSERACT_ENV, "").strip()
    if tesseract:
        candidate = Path(tesseract).expanduser()
        if candidate.is_dir():
            tesseract = _first_which(TESSERACT_BINARY_NAMES, path=str(candidate)) or tesseract
        elif candidate.is_file():
            tesseract = str(candidate)
    if not tesseract:
        tesseract = repo_tesseract_cmd()
    if not tesseract:
        tesseract = _first_which(("tesseract",))

    poppler_override = os.environ.get(OCR_POPPLER_ENV, "").strip()
    poppler_dir = None
    pdftoppm = None
    if poppler_override:
        candidate = Path(poppler_override).expanduser()
        poppler_dir = str(candidate if candidate.is_dir() else candidate.parent)
        pdftoppm = _first_which(PDFTOPPM_BINARY_NAMES, path=poppler_dir)
    if not pdftoppm:
        repo_bin = repo_poppler_bin()
        if repo_bin is not None:
            poppler_dir = str(repo_bin)
            pdftoppm = _first_which(PDFTOPPM_BINARY_NAMES, path=poppler_dir)
    if not pdftoppm:
        pdftoppm = _first_which(("pdftoppm",))
        if pdftoppm:
            poppler_dir = str(Path(pdftoppm).parent)

    problems = []
    if not tesseract:
        problems.append(
            f"tesseract not found (set {OCR_TESSERACT_ENV} or place it in tools/ocr/tesseract)")
    if not pdftoppm:
        problems.append(
            f"pdftoppm/poppler not found (set {OCR_POPPLER_ENV} or place it in tools/ocr/poppler)")
    return {"tesseract": tesseract, "pdftoppm": pdftoppm, "poppler_path": poppler_dir,
            "problems": problems, "ok": not problems}


def ocr_path_entries(status: Optional[Dict[str, object]] = None) -> List[str]:
    """Directories to prepend to PATH so child processes find the OCR binaries."""
    status = status or ocr_status()
    entries: List[str] = []
    if status["tesseract"]:
        entries.append(str(Path(str(status["tesseract"])).parent))
    if status["poppler_path"]:
        entries.append(str(status["poppler_path"]))
    seen, unique = set(), []
    for entry in entries:
        key = os.path.normcase(os.path.abspath(entry))
        if key not in seen:
            seen.add(key)
            unique.append(entry)
    return unique


def ocr_status() -> Dict[str, object]:
    """Cached OCR discovery; logs exactly one clear diagnostic per process."""
    global _OCR_STATE
    if _OCR_STATE is not None:
        return _OCR_STATE
    _OCR_STATE = _resolve_ocr_tools()
    if _OCR_STATE["tesseract"]:
        try:
            import pytesseract
            pytesseract.pytesseract.tesseract_cmd = str(_OCR_STATE["tesseract"])
        except Exception as exc:  # pragma: no cover - pytesseract missing
            logger.debug(f"pytesseract not importable while configuring tesseract: {exc}")
    if _OCR_STATE["ok"]:
        logger.info(f"OCR available: tesseract={_OCR_STATE['tesseract']}, "
                    f"pdftoppm={_OCR_STATE['pdftoppm']}")
    else:
        logger.warning("OCR unavailable - scanned/image-only pages will be left empty: "
                       + "; ".join(_OCR_STATE["problems"]))  # type: ignore[arg-type]
    return _OCR_STATE


def _column(data: Dict[str, object], name: str) -> list:
    """One ``image_to_data`` column, or an empty list when it is missing."""
    column = data.get(name)
    return column if isinstance(column, list) else []


def _at(column: list, index: int) -> object:
    """``column[index]`` or ``0`` when the column is short."""
    return column[index] if index < len(column) else 0


def _as_confidence(value: object) -> Optional[float]:
    """A tesseract word confidence (0-100), or ``None`` for a non-word row."""
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return number if number >= 0 else None


def text_and_confidences(data: Dict[str, object]) -> Tuple[str, List[float]]:
    """Rebuild the OCR text line by line, plus its per-word confidences.

    ``pytesseract.image_to_data`` returns words in reading order, grouped by
    block / paragraph / line. Joining the words of a line with a single space and
    the lines with newlines reproduces the same text ``image_to_string`` would
    give, and the confidences come from the very same OCR pass (so Step 1B never
    pays for a second one).
    """
    words = _column(data, "text")
    confidences = _column(data, "conf")
    blocks = _column(data, "block_num")
    paragraphs = _column(data, "par_num")
    line_numbers = _column(data, "line_num")

    lines: "OrderedDict[Tuple[int, int, int], List[str]]" = OrderedDict()
    values: List[float] = []
    for index, raw in enumerate(words):
        word = str(raw or "").strip()
        if not word:
            continue
        key = (int(_at(blocks, index) or 0), int(_at(paragraphs, index) or 0),
               int(_at(line_numbers, index) or 0))
        lines.setdefault(key, []).append(word)
        confidence = _as_confidence(_at(confidences, index))
        if confidence is not None:
            values.append(confidence)
    text = "\n".join(" ".join(parts) for parts in lines.values())
    return text, values


def text_lines_and_confidences(
        data: Dict[str, object]) -> Tuple[List[Tuple[float, str]], List[float]]:
    """Rebuild the OCR lines with their top Y, plus the per-word confidences.

    The same word grouping as :func:`text_and_confidences`, but every line also
    keeps the smallest ``top`` of its words, so the gold pipeline can merge the
    OCR text with the native text blocks by Y position (top-to-bottom reading
    order).
    """
    words = _column(data, "text")
    confidences = _column(data, "conf")
    tops = _column(data, "top")
    blocks = _column(data, "block_num")
    paragraphs = _column(data, "par_num")
    line_numbers = _column(data, "line_num")

    lines: "OrderedDict[Tuple[int, int, int], Dict[str, object]]" = OrderedDict()
    values: List[float] = []
    for index, raw in enumerate(words):
        word = str(raw or "").strip()
        if not word:
            continue
        key = (int(_at(blocks, index) or 0), int(_at(paragraphs, index) or 0),
               int(_at(line_numbers, index) or 0))
        top = float(_at(tops, index) or 0)
        entry = lines.get(key)
        if entry is None:
            entry = {"top": top, "words": []}
            lines[key] = entry
        elif top < float(entry["top"]):
            entry["top"] = top
        entry["words"].append(word)  # type: ignore[union-attr]
        confidence = _as_confidence(_at(confidences, index))
        if confidence is not None:
            values.append(confidence)
    result = [(float(entry["top"]), " ".join(entry["words"]))  # type: ignore[arg-type]
              for entry in lines.values()]
    return result, values


def _image_pass_lines(image, lang: str) -> Tuple[List[Tuple[float, str]], List[float]]:
    """One tesseract pass over an opened image, as ``(lines_with_y, confidences)``."""
    import pytesseract
    data = pytesseract.image_to_data(image, lang=lang,
                                     output_type=pytesseract.Output.DICT)
    return text_lines_and_confidences(data)


def resolve_tessdata_dir() -> Optional[Path]:
    """The tesseract ``tessdata`` directory, or ``None`` when it cannot be found.

    ``TESSDATA_PREFIX`` wins when set; otherwise the directory next to the
    resolved tesseract binary is used (the repo bundle ships
    ``tools/ocr/tesseract/tessdata``).
    """
    override = os.environ.get(OCR_TESSDATA_ENV, "").strip()
    if override:
        candidate = Path(override).expanduser()
        for directory in (candidate, candidate / "tessdata"):
            if (directory / f"{PRIMARY_LANG}.traineddata").is_file():
                return directory
        if candidate.is_dir():
            return candidate
    tesseract = ocr_status().get("tesseract")
    if tesseract:
        candidate = Path(str(tesseract)).resolve().parent / "tessdata"
        if candidate.is_dir():
            return candidate
    return None


def available_language_passes(tessdata_dir=None) -> List[str]:
    """The OCR language strings to try, most specific first.

    Pass 1 is always ``eng``. ``eng+kan`` is added only when
    ``kan.traineddata`` is present. The final multi-language pass is added only
    when at least one Indian ``.traineddata`` is present: it lists the languages
    that actually exist, and every missing one is logged.
    """
    directory = tessdata_dir if tessdata_dir is not None else resolve_tessdata_dir()
    passes = [PRIMARY_LANG]
    if directory is None:
        logger.info("OCR: tessdata directory not found; using pass 1 (eng) only.")
        return passes
    present = [lang for lang in INDIAN_FALLBACK_LANGS
               if (directory / f"{lang}.traineddata").is_file()]
    missing = [lang for lang in INDIAN_FALLBACK_LANGS if lang not in present]
    if missing:
        logger.info("OCR: fallback traineddata not installed: " + ", ".join(missing))
    if "kan" in present:
        passes.append(KANNADA_LANG)
    if present:
        multi = "+".join([PRIMARY_LANG] + present)
        if multi not in passes:
            passes.append(multi)
    return passes


def _mean_confidence(confidences) -> Optional[float]:
    """Mean of the per-word confidences (0-100), or ``None`` when there are none."""
    values = []
    for value in confidences or ():
        try:
            values.append(float(value))
        except (TypeError, ValueError):
            continue
    if not values:
        return None
    return sum(values) / len(values)


def _is_noisy_token(token: str, *, count_non_ascii: bool) -> bool:
    """True for a token that reads as OCR noise rather than a real word.

    ``count_non_ascii`` is set for the English-only pass, where a foreign code
    point means the ``eng`` model leaked a script it cannot read.
    """
    if count_non_ascii and any(ord(ch) > 127 for ch in token):
        return True
    if len(token) < MIN_GARBLED_TOKEN_CHARS:
        return False
    # A non-ASCII character belongs to a word in its own script (its combining
    # vowel signs are not "symbols"), so it counts as a letter here.
    letters = sum(1 for ch in token
                  if ch.isalpha() or (ord(ch) > 127 and not ch.isdigit()))
    digits = sum(1 for ch in token if ch.isdigit())
    symbols = len(token) - letters - digits
    if symbols / len(token) > MAX_TOKEN_SYMBOL_RATIO:
        return True
    return letters >= 2 and digits >= 2


def garbled_token_ratio(text: str, *, english_only: bool) -> float:
    """Share of tokens that look garbled / non-ASCII / noisy.

    Non-ASCII characters count as noise only for the English-only pass: an
    ``eng`` pass on a non-Latin script leaks foreign code points, while a wider
    pass is expected to produce them (a Kannada page is not garbled just because
    it is Kannada).
    """
    tokens = (text or "").split()
    if not tokens:
        return 0.0
    garbled = sum(1 for token in tokens
                  if _is_noisy_token(token, count_non_ascii=english_only))
    return garbled / len(tokens)


def _has_mixed_case_gibberish(token: str) -> bool:
    """True for a token like ``jSBLLSIN``: a lowercase letter before 2+ uppercase.

    Standard CamelCase (``camelCase``) has a single internal uppercase and is not
    matched; short known prefixes (``iOS``, ``macOS``) are excluded by length.
    """
    return (len(token) >= MIXED_CASE_MIN_CHARS
            and bool(_MIXED_CASE_RE.search(token)))


def _has_long_consonant_run(token: str) -> bool:
    """True for a run of five or more consecutive consonants inside a token.

    ``y`` counts as a vowel, so it never extends a run, and ordinary
    four-consonant words (``through``, ``application``) stay below the gate.
    """
    return bool(_CONSONANT_RUN_RE.search(token))


def _has_vowelless_token(token: str) -> bool:
    """True for an alphabetic token of length >= 5 with no vowel at all.

    Short acronyms (``RTI``, ``PDF``, ``CPU``) are below the length gate.
    """
    return (len(token) >= VOWELLESS_MIN_CHARS and token.isalpha()
            and not any(ch in VOWELS for ch in token.lower()))


def mixed_page_gibberish(text: str) -> str:
    """The first Latin-misread token in ``text``, or ``""``.

    A non-Latin page (Kannada, say) OCR'd with the English model can come back as
    confident Latin gibberish: ``jSBLLSIN``-style mixed case, a run of five or
    more consonants, or a long vowel-less token. Any one of them means Pass 1
    read the wrong script even though the confidence and garbled ratio look fine.
    """
    for token in (text or "").split():
        if (_has_mixed_case_gibberish(token) or _has_long_consonant_run(token)
                or _has_vowelless_token(token)):
            return token
    return ""


def _looks_unreliable(text: str, confidences, *, english_only: bool) -> Tuple[bool, str]:
    """Whether an OCR result is too poor to trust, and the reason why.

    The long-standing gates are the mean confidence and the garbled / non-ASCII
    ratio. For Pass 1 (``english_only``) a third gate runs: Latin-gibberish
    tokens that mean the ``eng`` model read a non-Latin page - a mixed
    English + Kannada page can score well on both old gates yet still be wrong
    (see :func:`mixed_page_gibberish`).
    """
    mean = _mean_confidence(confidences)
    if mean is not None and mean < MIN_MEAN_CONFIDENCE:
        return True, f"mean confidence {mean:.1f} < {MIN_MEAN_CONFIDENCE:.0f}"
    ratio = garbled_token_ratio(text, english_only=english_only)
    if ratio > MAX_GARBLED_TOKEN_FRACTION:
        return True, f"{ratio:.0%} of tokens garbled/non-ASCII"
    if english_only:
        token = mixed_page_gibberish(text)
        if token:
            return True, f"mixed-script gibberish token {token!r}"
    return False, ""


def _pass_label(lang: str, passes: List[str]) -> str:
    """The human label for the pass that was kept (``pass 1`` / ``pass 2`` / fallback)."""
    if lang == PRIMARY_LANG:
        return f"pass 1: {lang}"
    if lang == KANNADA_LANG:
        return f"pass 2: {lang}"
    index = passes.index(lang) + 1 if lang in passes else 0
    return f"multi-lang fallback (pass {index}): {lang}"


def _image_pass(image, lang: str) -> Tuple[str, List[float]]:
    """One tesseract pass over an opened image, as ``(text, confidences)``."""
    import pytesseract
    data = pytesseract.image_to_data(image, lang=lang,
                                     output_type=pytesseract.Output.DICT)
    return text_and_confidences(data)


def _ocr_language_passes(ocr_pass, label: str,
                         tessdata_dir=None) -> Tuple[str, List[float]]:
    """Run the OCR language passes for one page and keep the usable result.

    ``ocr_pass(lang) -> (text, confidences)`` performs one tesseract pass with
    the given language string. Pass 1 (``eng``) always runs; a wider pass runs
    only while the previous result looks unreliable (low mean confidence or too
    many garbled / non-ASCII / noisy tokens). The pass that was kept is logged
    per page as ``pass 1: eng``, ``pass 2: eng+kan`` or the multi-lang fallback.
    """
    passes = available_language_passes(tessdata_dir)
    text: str = ""
    confidences: List[float] = []
    kept = passes[0]
    succeeded = False
    for index, lang in enumerate(passes):
        started = time.perf_counter()
        try:
            text, confidences = ocr_pass(lang)
        except Exception as exc:
            log_failure(f"{label}: OCR pass {index + 1} ({lang}) failed after "
                        f"{(time.perf_counter() - started) * 1000.0:.0f} ms: {exc}", exc)
            continue
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        succeeded = True
        kept = lang
        mean = _mean_confidence(confidences)
        mean_text = "n/a" if mean is None else f"{mean:.1f}"
        garbled = garbled_token_ratio(text, english_only=(lang == PRIMARY_LANG))
        logger.info(
            f"{label}: Tesseract pass {index + 1} ({lang}) done in {elapsed_ms:.0f} ms - "
            f"chars={len((text or '').strip())}, mean_conf={mean_text}, "
            f"garbled={garbled:.0%}"
        )
        unreliable, reason = _looks_unreliable(
            text, confidences, english_only=(lang == PRIMARY_LANG))
        if not unreliable:
            break
        if index + 1 < len(passes):
            logger.info(f"{label}: pass {index + 1} ({lang}) unreliable "
                        f"({reason}); retrying with a wider language set")
        else:
            logger.info(f"{label}: pass {index + 1} ({lang}) unreliable "
                        f"({reason}); no wider language set available")
    if not succeeded:
        logger.warning(f"{label}: every Tesseract language pass failed; "
                       f"no OCR text for this page/region")
        return "", []
    logger.info(f"{label}: OCR used {_pass_label(kept, passes)}")
    return text, confidences


def ocr_image_detailed(path) -> Tuple[str, List[float]]:
    """OCR one image file; returns ``(text, per-word confidences)``, never raises."""
    status = ocr_status()
    if not status["tesseract"]:
        logger.warning(f"Image OCR skipped for {os.path.basename(str(path))}: tesseract "
                       f"not available (set {OCR_TESSERACT_ENV} to override)")
        return "", []
    try:
        from PIL import Image
        with Image.open(path) as image:
            return _ocr_language_passes(
                lambda lang: _image_pass(image, lang),
                label=f"Image {os.path.basename(str(path))}")
    except Exception as exc:
        log_failure(f"Image OCR failed for {path}: {exc}", exc)
        return "", []


def ocr_pdf_page_detailed(file_path, page_number: int) -> Tuple[str, List[float]]:
    """OCR one PDF page; returns ``(text, per-word confidences)``, never raises."""
    status = ocr_status()
    if not status["ok"]:
        return "", []
    try:
        from pdf2image import convert_from_path
        images = convert_from_path(str(file_path), first_page=page_number,
                                   last_page=page_number, dpi=300,
                                   poppler_path=status["poppler_path"])
        if not images:
            return "", []
        image = images[0]
        return _ocr_language_passes(
            lambda lang: _image_pass(image, lang),
            label=f"PDF page {page_number}")
    except Exception as exc:
        log_failure(f"OCR failed for {file_path} page {page_number}: {exc}", exc)
        return "", []


def ocr_image(path) -> str:
    """OCR one image file and return just its text."""
    return ocr_image_detailed(path)[0]


def ocr_pdf_page(file_path, page_number: int) -> str:
    """OCR one PDF page and return just its text."""
    return ocr_pdf_page_detailed(file_path, page_number)[0]


# ===========================================================================
# Gold OCR pipeline: native-first, Tesseract-first, optional PaddleOCR-VL
# ---------------------------------------------------------------------------
# Nothing above changes: the classic ``ocr_pdf_page`` / ``ocr_image`` entry
# points and the two-pass language selection keep their exact behaviour. This
# section adds a page-level extractor that
#
#   * reads the native text layer first (PyMuPDF) and OCRs only when the page has
#     no text, too little text, or a large embedded image;
#   * crops the scanned region of a mixed page instead of OCRing the whole page;
#   * runs Tesseract first and, only when it is enabled *and* the Tesseract result
#     is poor, falls back to PaddleOCR-VL (``MTMDChatHandler``) for that single
#     page/crop, unloading the model immediately afterwards.
#
# The VLM fallback is OFF by default (``VLM_OCR_ENABLED = False``) and the VLM is
# never loaded while the Qwen enrichment backend is in use: it is a short-lived
# instance created per page/crop and closed in a ``finally`` block.
# ===========================================================================
def _env_flag(name: str, default: bool) -> bool:
    """An optional ``"1"/"true"/"yes"/"on"`` environment override of a bool."""
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


def _env_number(name: str, default, cast):
    """An optional numeric environment override; the default on any bad value."""
    value = os.environ.get(name)
    if value is None or not value.strip():
        return default
    try:
        return cast(value)
    except (TypeError, ValueError):
        logger.warning(f"Ignoring invalid {name}={value!r}; using {default!r}")
        return default


@dataclass
class VlmConfig:
    """The resolved PaddleOCR-VL fallback settings (constants + env overrides)."""

    enabled: bool = VLM_OCR_ENABLED
    model_path: str = VLM_OCR_MODEL_PATH
    mmproj_path: str = VLM_OCR_MMPROJ_PATH
    threshold: float = VLM_OCR_THRESHOLD
    n_ctx: int = VLM_OCR_N_CTX
    max_tokens: int = VLM_OCR_MAX_TOKENS
    n_batch: int = VLM_OCR_N_BATCH
    slice_overlap: float = VLM_OCR_SLICE_OVERLAP


def vlm_config() -> VlmConfig:
    """The VLM fallback settings: the module constants, overridable by env."""
    return VlmConfig(
        enabled=_env_flag(VLM_OCR_ENABLED_ENV, VLM_OCR_ENABLED),
        model_path=os.environ.get(VLM_OCR_MODEL_ENV, VLM_OCR_MODEL_PATH),
        mmproj_path=os.environ.get(VLM_OCR_MMPROJ_ENV, VLM_OCR_MMPROJ_PATH),
        threshold=_env_number(VLM_OCR_THRESHOLD_ENV, VLM_OCR_THRESHOLD, float),
        n_ctx=_env_number(VLM_OCR_N_CTX_ENV, VLM_OCR_N_CTX, int),
        max_tokens=_env_number(VLM_OCR_MAX_TOKENS_ENV, VLM_OCR_MAX_TOKENS, int),
        n_batch=_env_number(VLM_OCR_N_BATCH_ENV, VLM_OCR_N_BATCH, int),
        slice_overlap=_env_number(VLM_OCR_SLICE_OVERLAP_ENV, VLM_OCR_SLICE_OVERLAP, float),
    )


def vlm_model_info(config: Optional[VlmConfig] = None) -> Dict[str, object]:
    """The VLM model name and file size recorded in the per-page telemetry."""
    config = config or vlm_config()
    path = config.model_path or ""
    size: Optional[int] = None
    try:
        size = os.path.getsize(path)
    except OSError:
        size = None
    return {"model_name": os.path.basename(path), "file_size": size}


def vlm_available(config: Optional[VlmConfig] = None) -> bool:
    """True when the VLM fallback is enabled *and* usable (files + llama_cpp)."""
    config = config or vlm_config()
    if not config.enabled:
        return False
    if not os.path.isfile(config.model_path) or not os.path.isfile(config.mmproj_path):
        logger.info("VLM OCR is enabled but the model files are missing: "
                    f"{config.model_path} / {config.mmproj_path}")
        return False
    try:
        import llama_cpp  # noqa: F401 - the import is the availability check
    except Exception as exc:  # pragma: no cover - llama_cpp missing
        logger.info(f"VLM OCR is enabled but llama_cpp is unavailable: {exc}")
        logger.debug("VLM import traceback", exc_info=True)
        return False
    return True


# --- process / peak RAM (best effort: psutil, else resource, else nothing) ---
_PEAK_RAM_MB = 0.0


def _current_ram_mb() -> Optional[float]:
    """The process RSS in MB, or ``None`` when no source is available."""
    try:
        import psutil
        return psutil.Process(os.getpid()).memory_info().rss / (1024.0 * 1024.0)
    except Exception:
        pass
    try:
        import resource  # POSIX only
        return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0
    except Exception:
        return None


def peak_ram_mb() -> Optional[float]:
    """The highest process RSS seen so far, in MB (``None`` when unavailable)."""
    global _PEAK_RAM_MB
    value = _current_ram_mb()
    if value is None:
        return None
    if value > _PEAK_RAM_MB:
        _PEAK_RAM_MB = value
    return round(_PEAK_RAM_MB, 1)


# --- hallucination markers ---------------------------------------------------
def looks_hallucinated(text: str) -> bool:
    """True when a VLM answer shows the usual fabrication markers.

    A repeated line (a decode loop), repeated language / field tags (``urdu:``),
    a numbered-list loop with no real text, or an answer that is almost entirely
    non-words. Such an answer is discarded and the Tesseract text is kept.
    """
    stripped = (text or "").strip()
    if not stripped:
        return False
    lines = [line.strip() for line in stripped.splitlines() if line.strip()]
    counts: Dict[str, int] = {}
    for line in lines:
        counts[line] = counts.get(line, 0) + 1
    if counts and max(counts.values()) >= HALLUCINATION_REPEAT_LINES:
        return True
    if len(_VLM_LANGUAGE_TAG_RE.findall(stripped)) >= HALLUCINATION_TAG_REPEAT:
        return True
    if len(_VLM_TAG_RE.findall(stripped)) >= HALLUCINATION_TAG_REPEAT:
        return True
    if len(lines) >= HALLUCINATION_MIN_LINES:
        numbered = sum(1 for line in lines if _VLM_NUMBER_ONLY_RE.match(line))
        if numbered >= len(lines) - 1:
            return True
    tokens = stripped.split()
    if len(tokens) >= HALLUCINATION_MIN_TOKENS:
        real = sum(1 for token in tokens if any(ch.isalpha() for ch in token))
        if real / len(tokens) < HALLUCINATION_MIN_ALPHA_RATIO:
            return True
    return False


# --- VLM slicing (no missing content on a tall page/crop) --------------------
def _crop_fraction(image, start: float, end: float):
    """Crop a vertical ``start..end`` fraction of ``image`` (always non-empty)."""
    width, height = image.size
    top = int(round(height * max(0.0, min(1.0, start))))
    bottom = int(round(height * max(0.0, min(1.0, end))))
    bottom = max(bottom, top + 1)
    return image.crop((0, top, width, bottom))


def split_vlm_slices(image, overlap: float = VLM_OCR_SLICE_OVERLAP,
                     height_threshold: int = VLM_SLICE_HEIGHT):
    """Split a tall page/crop into overlapping VLM slices.

    A page/crop taller than ``height_threshold`` is split into two slices: the top
    55% and the bottom 55%, so the two overlap by ``overlap`` (10% by default) and
    no line on the 45%-55% seam is lost. A shorter image is a single slice, so the
    common case costs exactly one VLM call.

    Returns ``(start_fraction, end_fraction, image)`` triples, top slice first.
    """
    _width, height = image.size
    if height <= height_threshold:
        return [(0.0, 1.0, image)]
    half = max(0.0, min(0.5, float(overlap) / 2.0))
    return [
        (0.0, 0.5 + half, _crop_fraction(image, 0.0, 0.5 + half)),
        (0.5 - half, 1.0, _crop_fraction(image, 0.5 - half, 1.0)),
    ]


def merge_slice_lines(top_lines: Sequence[str], bottom_lines: Sequence[str]) -> List[str]:
    """Merge two slices, keeping Slice 1 full and Slice 2 after the overlap band.

    A line that already appears in Slice 1 (the overlap band, or an exact repeat)
    is not repeated; every line unique to either slice is kept.
    """
    top = [str(line) for line in top_lines]
    seen = set(top)
    return top + [str(line) for line in bottom_lines if str(line) not in seen]


def merge_slice_texts(texts: Iterable[str]) -> str:
    """Merge the per-slice VLM texts into one, dropping only overlap duplicates."""
    merged: List[str] = []
    for text in texts:
        lines = [line for line in (text or "").splitlines() if line.strip()]
        merged = merge_slice_lines(merged, lines)
    return "\n".join(merged)


# --- VLM output guards -------------------------------------------------------
def vlm_output_acceptable(vlm_text: str, tesseract_text: str) -> Tuple[bool, str]:
    """Whether a VLM answer may replace the Tesseract text, and why not.

    The VLM answer is discarded (Tesseract text kept) when it is empty, shows
    hallucination markers, or is shorter than :data:`MIN_VLM_CHAR_RATIO` of the
    Tesseract character count - a VLM answer that lost most of the page is worse
    than the raw Tesseract text.
    """
    text = (vlm_text or "").strip()
    if not text:
        return False, "empty VLM output"
    if looks_hallucinated(text):
        return False, "VLM hallucination markers"
    baseline = len((tesseract_text or "").strip())
    if baseline and len(text) < MIN_VLM_CHAR_RATIO * baseline:
        return False, (f"VLM chars {len(text)} < {MIN_VLM_CHAR_RATIO:.0%} of "
                       f"Tesseract chars {baseline}")
    return True, ""


def should_use_vlm(text: str, confidences, config: Optional[VlmConfig] = None
                   ) -> Tuple[bool, str]:
    """Whether the Tesseract result is poor enough for the VLM fallback.

    True only when the fallback is enabled *and* the Tesseract mean word
    confidence is below ``config.threshold`` or more than
    :data:`VLM_GARBLED_RATIO` of the tokens look garbled.
    """
    config = config or vlm_config()
    if not config.enabled:
        return False, "VLM disabled"
    mean = _mean_confidence(confidences)
    if mean is not None and mean < config.threshold:
        return True, f"Tesseract mean confidence {mean:.1f} < {config.threshold:.0f}"
    ratio = garbled_token_ratio(text, english_only=True)
    if ratio > VLM_GARBLED_RATIO:
        return True, f"{ratio:.0%} of tokens garbled > {VLM_GARBLED_RATIO:.0%}"
    return False, "Tesseract result is good enough"


def _image_data_uri(image, image_format: str = "PNG") -> str:
    """A ``data:image/png;base64,...`` URI for one PIL image."""
    import base64
    import io
    buffer = io.BytesIO()
    image.save(buffer, format=image_format)
    return f"data:image/{image_format.lower()};base64," + base64.b64encode(
        buffer.getvalue()).decode("ascii")


def _chat_text(response: Any) -> str:
    """The assistant text of a chat completion response (``""`` on any shape)."""
    try:
        return str(response["choices"][0]["message"]["content"] or "")
    except Exception:
        return ""


#: Guards the VLM so exactly one instance exists at a time (never alongside the
#: Qwen enrichment backend): the lock is held for the whole load/run/close cycle.
_VLM_LOCK = threading.Lock()
_VLM_ACTIVE = False


def vlm_busy() -> bool:
    """True while a PaddleOCR-VL instance is loaded (Qwen enrichment must wait)."""
    return _VLM_ACTIVE


# ---------------------------------------------------------------------------
# Page geometry and native text (PyMuPDF)
# ---------------------------------------------------------------------------
@dataclass
class TextBlock:
    """One native text block: its top Y, its text and its page bbox."""

    y: float
    text: str
    bbox: Tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0)


@dataclass
class PageOcrResult:
    """The gold pipeline outcome for one PDF page."""

    page_number: int
    text: str
    source: str
    confidences: List[float]
    telemetry: Dict[str, object]


def open_pdf(file_path):
    """Open a PDF with PyMuPDF, or ``None`` when PyMuPDF/the file is unusable."""
    try:
        import pymupdf
    except Exception:
        try:
            import fitz as pymupdf  # type: ignore[no-redef]
        except Exception as exc:
            log_failure(f"PyMuPDF is unavailable for native text on {file_path}: {exc}", exc)
            return None
    try:
        return pymupdf.open(str(file_path))
    except Exception as exc:
        log_failure(f"Could not open {file_path} with PyMuPDF: {exc}", exc)
        return None


def page_size(page) -> Tuple[float, float]:
    """The page width/height in points, or ``(0.0, 0.0)`` when unavailable."""
    rect = getattr(page, "rect", None)
    if rect is None:
        return 0.0, 0.0
    try:
        return float(rect.width), float(rect.height)
    except Exception:
        try:
            return float(rect[2]), float(rect[3])
        except Exception:
            return 0.0, 0.0


def native_page_text(page) -> str:
    """The page's native text layer, or ``""`` when there is none."""
    try:
        return page.get_text("text") or ""
    except Exception as exc:
        log_failure(f"Native text extraction failed on "
                    f"{page_label(_page_number_of(page))}: {exc}", exc)
        return ""


def native_page_blocks(page) -> List[TextBlock]:
    """The page's native text blocks with their bboxes (``get_text("blocks")``)."""
    blocks: List[TextBlock] = []
    try:
        raw = page.get_text("blocks") or []
    except Exception as exc:
        log_failure(f"Native block extraction failed on "
                    f"{page_label(_page_number_of(page))}: {exc}", exc)
        return blocks
    for item in raw:
        try:
            x0, y0, x1, y1, text = item[0], item[1], item[2], item[3], item[4]
        except (TypeError, IndexError):
            continue
        content = str(text or "").strip()
        if not content:
            continue
        blocks.append(TextBlock(y=float(y0), text=content,
                                bbox=(float(x0), float(y0), float(x1), float(y1))))
    return blocks


def native_lines(page) -> List[Tuple[float, str]]:
    """The page's native text as ``(y, line)`` pairs, in top-to-bottom order."""
    lines: List[Tuple[float, str]] = []
    for block in native_page_blocks(page):
        for line in block.text.splitlines():
            content = line.strip()
            if content:
                lines.append((block.y, content))
    return lines


def page_image_bboxes(page) -> List[Tuple[float, float, float, float]]:
    """Every embedded image's page bbox (``get_image_info``), in page order."""
    boxes: List[Tuple[float, float, float, float]] = []
    try:
        infos = page.get_image_info() or []
    except Exception as exc:
        log_failure(f"Image bbox lookup failed on "
                    f"{page_label(_page_number_of(page))}: {exc}", exc)
        return boxes
    for info in infos:
        bbox = info.get("bbox") if isinstance(info, dict) else None
        if not bbox:
            continue
        try:
            boxes.append((float(bbox[0]), float(bbox[1]),
                          float(bbox[2]), float(bbox[3])))
        except (TypeError, IndexError, ValueError):
            continue
    return boxes


def bbox_area(bbox) -> float:
    """The area of ``(x0, y0, x1, y1)`` in points (``0.0`` on any bad input)."""
    try:
        x0, y0, x1, y1 = bbox
        return max(0.0, float(x1) - float(x0)) * max(0.0, float(y1) - float(y0))
    except (TypeError, ValueError):
        return 0.0


def largest_image_area_ratio(page) -> float:
    """The largest embedded image's share of the page area (0.0 when none)."""
    width, height = page_size(page)
    page_area = width * height
    if page_area <= 0:
        return 0.0
    return max((bbox_area(box) / page_area for box in page_image_bboxes(page)),
               default=0.0)


def page_ocr_plan(native_chars: int, image_area_ratio: float, *,
                  min_native_chars: int = MIN_NATIVE_CHARS,
                  large_ratio: float = LARGE_IMAGE_AREA_RATIO,
                  native_gibberish: Optional[float] = None
                  ) -> Tuple[str, str]:
    """Decide how a page is handled, and why.

    Rule 1: ``PLAN_NATIVE`` keeps the readable native text and never OCRs it -
    the text layer must be at least :data:`MIN_NATIVE_CHARS` characters *and* its
    gibberish share must stay at or below :data:`MAX_NATIVE_GIBBERISH`.
    ``PLAN_FULL_OCR`` OCRs the whole page (no native text, too little, or too much
    gibberish). ``PLAN_CROP_OCR`` OCRs only the large embedded image's region and
    merges it with the native text by Y position - a half-typed / half-scanned
    page is never OCR'd whole.
    """
    if native_chars <= 0:
        return PLAN_FULL_OCR, "no extractable native text"
    if image_area_ratio >= large_ratio:
        return PLAN_CROP_OCR, f"large embedded image ({image_area_ratio:.0%} of page)"
    if native_chars < min_native_chars:
        return PLAN_FULL_OCR, (f"native text too short "
                               f"({native_chars} < {min_native_chars})")
    if native_gibberish is not None and native_gibberish > MAX_NATIVE_GIBBERISH:
        return PLAN_FULL_OCR, (f"native text is {native_gibberish:.0%} gibberish "
                               f"(> {MAX_NATIVE_GIBBERISH:.0%})")
    return PLAN_NATIVE, "readable native text"


def page_needs_ocr(native_chars: int, image_area_ratio: float, *,
                   min_native_chars: int = MIN_NATIVE_CHARS,
                   large_ratio: float = LARGE_IMAGE_AREA_RATIO,
                   native_gibberish: Optional[float] = None) -> bool:
    """The OCR gate: no native text, too little, too garbled, or a large image."""
    plan, _reason = page_ocr_plan(native_chars, image_area_ratio,
                                  min_native_chars=min_native_chars,
                                  large_ratio=large_ratio,
                                  native_gibberish=native_gibberish)
    return plan != PLAN_NATIVE


def merge_native_and_ocr(native_lines_in, ocr_lines_in) -> str:
    """Merge native and OCR ``(y, line)`` pairs by Y, dropping exact duplicates.

    The lines are sorted top-to-bottom (a stable sort keeps the native line first
    when both share a Y) and exact-matching lines are kept only once, so a line
    that the native text layer and the OCR both produced is not duplicated.
    """
    combined = [(float(y), str(text).strip())
                for y, text in list(native_lines_in) + list(ocr_lines_in)
                if str(text).strip()]
    combined.sort(key=lambda item: item[0])
    seen = set()
    merged: List[str] = []
    for _y, text in combined:
        if text in seen:
            continue
        seen.add(text)
        merged.append(text)
    return "\n".join(merged)


# ---------------------------------------------------------------------------
# Rendering, cropping and OCR preprocessing
# ---------------------------------------------------------------------------
def render_page(page, dpi: int = OCR_DPI):
    """Render one PDF page to a PIL RGB image at ``dpi``."""
    from PIL import Image
    pixmap = page.get_pixmap(dpi=dpi, alpha=False)
    return Image.frombytes("RGB", (pixmap.width, pixmap.height), pixmap.samples)


def crop_page_region(page, bbox, dpi: int = OCR_DPI):
    """Render only ``bbox`` (page points) of one page to a PIL image at ``dpi``.

    PyMuPDF's ``clip`` renders the region directly (no full-page render, no pixel
    arithmetic); a manual crop of the full-page render is the fallback.
    """
    x0, y0, x1, y1 = (float(value) for value in bbox)
    try:
        import pymupdf
        clip = pymupdf.Rect(x0, y0, x1, y1)
        pixmap = page.get_pixmap(dpi=dpi, clip=clip, alpha=False)
        from PIL import Image
        return Image.frombytes("RGB", (pixmap.width, pixmap.height), pixmap.samples)
    except Exception as exc:
        logger.debug(f"Clip render failed ({exc}); cropping the page render instead")
    scale = dpi / 72.0
    image = render_page(page, dpi)
    return image.crop((int(x0 * scale), int(y0 * scale),
                       int(x1 * scale), int(y1 * scale)))


def upscale_to_dpi(image, target_dpi: int, source_dpi: int):
    """Upscale ``image`` from ``source_dpi`` to ``target_dpi`` (no-op if already)."""
    if source_dpi <= 0 or target_dpi <= source_dpi:
        return image
    from PIL import Image
    factor = target_dpi / source_dpi
    width = max(1, int(round(image.width * factor)))
    height = max(1, int(round(image.height * factor)))
    return image.resize((width, height), Image.LANCZOS)


def deskew_image(image, max_angle: float = DESKEW_MAX_ANGLE,
                 step: float = DESKEW_STEP):
    """Best-effort deskew: rotate by the small angle that sharpens the text rows.

    The angle is estimated on a narrow grayscale copy (a horizontal projection
    profile is sharpest when the text rows are level) and then applied to the full
    image. Without numpy, or on any failure, the image is returned unchanged.
    """
    try:
        import numpy as np
        from PIL import Image
    except Exception:
        return image
    try:
        sample = image if image.mode == "L" else image.convert("L")
        if sample.width > DESKEW_SAMPLE_WIDTH:
            factor = DESKEW_SAMPLE_WIDTH / sample.width
            sample = sample.resize(
                (DESKEW_SAMPLE_WIDTH, max(1, int(round(sample.height * factor)))))
        best_angle, best_score = 0.0, -1.0
        angle = -max_angle
        while angle <= max_angle + 1e-9:
            rotated = sample.rotate(angle, resample=Image.BILINEAR, fillcolor=255)
            rows = np.asarray(rotated, dtype=np.float32).sum(axis=1)
            score = float(((rows[1:] - rows[:-1]) ** 2).sum())
            if score > best_score:
                best_score, best_angle = score, angle
            angle += step
        if abs(best_angle) < 1e-9:
            return image
        return image.rotate(best_angle, resample=Image.BILINEAR,
                            fillcolor=255, expand=False)
    except Exception as exc:
        logger.debug(f"Deskew skipped ({exc})", exc_info=True)
        return image


# ---------------------------------------------------------------------------
# Step 1 gold rule: grey + OTSU, OSD language, clean-ratio winner, HARD pages
# ---------------------------------------------------------------------------
def otsu_threshold(image) -> int:
    """The OTSU threshold of a grayscale image, computed from its histogram.

    OTSU picks the grey level that best separates ink from paper, so the page is
    binarised without any per-document constant. Pure PIL: the histogram is all
    that is needed, so no numpy is required.
    """
    histogram = list(image.histogram())[:256]
    total = sum(histogram)
    if total <= 0:
        return 127
    weighted_total = sum(index * count for index, count in enumerate(histogram))
    weight_background = 0
    sum_background = 0.0
    best_variance = -1.0
    best_threshold = 127
    for index, count in enumerate(histogram):
        weight_background += count
        if weight_background == 0:
            continue
        weight_foreground = total - weight_background
        if weight_foreground == 0:
            break
        sum_background += index * count
        mean_background = sum_background / weight_background
        mean_foreground = (weighted_total - sum_background) / weight_foreground
        variance = weight_background * weight_foreground * (
            mean_background - mean_foreground) ** 2
        if variance > best_variance:
            best_variance = variance
            best_threshold = index
    return best_threshold


def parse_osd(raw) -> Tuple[Optional[str], Optional[float], str]:
    """Parse one OSD report into ``(script, confidence, raw_text)``.

    Tesseract's OSD output carries ``Script: Kannada`` and ``Script confidence:
    12.34``; a missing or unparsable field is reported as ``None``, never guessed.
    """
    text = str(raw or "")
    script: Optional[str] = None
    confidence: Optional[float] = None
    match = re.search(r"^Script:\s*(.+?)\s*$", text, re.MULTILINE | re.IGNORECASE)
    if match:
        script = match.group(1).strip() or None
    match = re.search(r"Script confidence:\s*([\d.]+)", text, re.IGNORECASE)
    if match:
        try:
            confidence = float(match.group(1))
        except ValueError:  # pragma: no cover - a malformed number
            confidence = None
    return script, confidence, text


def run_osd(image) -> Tuple[Optional[str], Optional[float], str]:
    """Rule 3: run Tesseract OSD (--psm 0) and return the script it reports.

    Returns (script, confidence, note). Any failure reports (None, None, reason)
    so the caller falls back to eng instead of inventing a language.
    If OSD says Latin with low confidence, try Tesseract CLI --psm 0 as fallback:
    CLI returns a Script: line where image_to_osd can miss a non-Latin script.
    Generic: works for any language, no hard-coded language.
    """
    try:
        import pytesseract
    except Exception as exc:
        return None, None, f"pytesseract unavailable ({exc})"
    try:
        if hasattr(pytesseract, "image_to_osd"):
            raw = pytesseract.image_to_osd(image, config=OSD_CONFIG)
        else:
            raw = pytesseract.image_to_string(image, config=OSD_CONFIG)
    except Exception as exc:
        return None, None, f"OSD failed ({exc})"
    script, confidence, _text = parse_osd(raw)
    # CLI fallback when Latin + low confidence
    key = str(script or "").strip().lower()
    is_latin = (not key) or key in LATIN_SCRIPTS
    low_conf = (confidence is None) or (confidence < 2.0)
    if is_latin and low_conf:
        try:
            import subprocess as _sp, tempfile as _tf, pathlib as _pl2
            cmd = _resolve_tesseract_cmd() or "tesseract"
            with _tf.NamedTemporaryFile(suffix=".png", delete=False) as _f:
                _tmp = _f.name
            try:
                image.save(_tmp)
                r = _sp.run([str(cmd), _tmp, "stdout", "--psm", "0"], capture_output=True, text=True, timeout=30)
                out = (r.stdout or "") + "\n" + (r.stderr or "")
                s2, c2, _t2 = parse_osd(out)
                k2 = str(s2 or "").strip().lower()
                if k2 and k2 not in LATIN_SCRIPTS:
                    return s2, c2, "CLI --psm 0"
            finally:
                try:
                    _pl2.Path(_tmp).unlink(missing_ok=True)
                except Exception:
                    pass
        except Exception:
            pass
    return script, confidence, "" if script else "OSD reported no script"

def script_to_lang(script) -> Optional[str]:
    """Rule 3: map an OSD script name to a Tesseract language code.

    Only the generic :data:`OSD_SCRIPT_TO_LANG` table is consulted - nothing is
    hard-coded for one document - and an unknown script returns ``None`` (the
    caller then uses ``eng`` alone).
    """
    key = str(script or "").strip().lower()
    if not key:
        return None
    if key in OSD_SCRIPT_TO_LANG:
        return OSD_SCRIPT_TO_LANG[key]
    # "HanS" / "Han (simplified)" / "Latin script": try the first word too.
    first = re.split(r"[\s_/(,;]+", key)[0]
    return OSD_SCRIPT_TO_LANG.get(first)


def step1_languages(script) -> str:
    """Rule 4: ``eng`` for Latin/unknown, ``eng+<lang>`` for any other script.

    Never returns an "all languages" string: at most one extra language is added,
    and it comes from the OSD script only.
    """
    key = str(script or "").strip().lower()
    if not key or key in LATIN_SCRIPTS:
        return PRIMARY_LANG
    lang = script_to_lang(key)
    if not lang or lang == PRIMARY_LANG:
        return PRIMARY_LANG
    return f"{PRIMARY_LANG}+{lang}"


def clean_ratio(text) -> float:
    """Rule 4/5: normal letters/numbers/punctuation divided by total characters.

    Whitespace counts as normal (it is not corruption). An empty page is ``0.0``
    so it can never pass the :data:`MIN_CLEAN_RATIO` gate.
    """
    body = str(text or "").strip()
    if not body:
        return 0.0
    clean = sum(1 for char in body
                if char.isalnum() or char.isspace() or char in NORMAL_PUNCTUATION)
    return round(clean / len(body), 4)


def pick_by_clean_ratio(candidates) -> Tuple[str, str, float]:
    """Rule 4: keep the candidate with the best clean ratio.

    candidates is [(engine, text), ...]. Primary check is clean_ratio -
    never word count. If clean ratios tie, garbled_token_ratio (word check)
    breaks the tie, so garbage made of normal letters does not win by tie.
    """
    best_engine, best_text, best_ratio = "", "", -1.0
    best_garbled = 999.0
    for engine, text in candidates:
        ratio = clean_ratio(text)
        try:
            garbled = garbled_token_ratio(text, english_only=True)
        except Exception:
            garbled = 0.0
        if ratio > best_ratio + 0.0001 or (abs(ratio - best_ratio) <= 0.0001 and garbled < best_garbled):
            best_engine, best_text, best_ratio, best_garbled = engine, str(text or ""), ratio, garbled
    return best_engine, best_text, max(best_ratio, 0.0)

def rapidocr_available() -> bool:
    """True when a RapidOCR package is importable (the Latin second engine)."""
    for module_name in ("rapidocr_onnxruntime", "rapidocr"):
        try:
            __import__(module_name)
            return True
        except Exception:
            continue
    return False

def _rapidocr_local_paths():
    """Return local RapidOCR .onnx paths if all 3 exist, else None."""
    det = _RAPIDOCR_MODEL_DIR / "ch_PP-OCRv4_det_infer.onnx"
    rec = _RAPIDOCR_MODEL_DIR / "ch_PP-OCRv4_rec_infer.onnx"
    cls = _RAPIDOCR_MODEL_DIR / "ch_ppocr_mobile_v2.0_cls_infer.onnx"
    if det.is_file() and rec.is_file() and cls.is_file():
        return {"det": str(det), "rec": str(rec), "cls": str(cls)}
    return None

def rapidocr_text(image) -> Optional[str]:
    """Rule 4: the RapidOCR read of one page, or ``None`` when it cannot run.

    Uses local models in tools/ocr/models/rapidocr/ when all 3 .onnx files
    exist, else falls back to RapidOCR() as before. Engine is loaded once
    and reused for all pages.
    """
    global _RAPIDOCR_ENGINE
    if _RAPIDOCR_ENGINE is not None:
        engine = _RAPIDOCR_ENGINE
    else:
        try:
            from rapidocr_onnxruntime import RapidOCR
            local = _rapidocr_local_paths()
            if local is not None:
                logger.info(f"RapidOCR using local models from {_RAPIDOCR_MODEL_DIR}")
                try:
                    engine = RapidOCR(det_model_path=local["det"], rec_model_path=local["rec"], cls_model_path=local["cls"])
                except TypeError:
                    engine = RapidOCR()
            else:
                engine = RapidOCR()
        except Exception:
            try:
                from rapidocr import RapidOCR  # pragma: no cover - alt package name
                local = _rapidocr_local_paths()
                if local is not None:
                    try:
                        engine = RapidOCR(det_model_path=local["det"], rec_model_path=local["rec"], cls_model_path=local["cls"])
                    except TypeError:
                        engine = RapidOCR()
                else:
                    engine = RapidOCR()
            except Exception as exc:
                logger.info(f"RapidOCR unavailable ({exc}); Tesseract text stands")
                return None
        _RAPIDOCR_ENGINE = engine
    try:
        import numpy as np
        result, _elapsed = engine(np.array(image.convert("RGB")))
    except Exception as exc:
        logger.info(f"RapidOCR failed ({exc}); Tesseract text stands")
        return None
    lines: List[str] = []
    for item in result or []:
        try:
            lines.append(str(item[1]))
        except (IndexError, TypeError):
            continue
    merged = "\n".join(line.strip() for line in lines if line.strip())
    return merged or None


def step1_is_hard(text, confidences) -> bool:
    """Rule 5: a page is HARD when its clean ratio is low or its confidence is."""
    if clean_ratio(text) < MIN_CLEAN_RATIO:
        return True
    mean = _mean_confidence(confidences)
    return mean is not None and mean < MIN_OK_CONFIDENCE


#: Rule 6: the last Step 1 outcome of THIS thread, so the page telemetry and the
#: per-page log line can report it without running OSD twice. OCR runs page by
#: page inside one worker thread, so a thread-local record is exact.
_STEP1_LOCAL = threading.local()


def _record_step1(**info) -> None:
    """Store the Step 1 outcome of the page that just ran on this thread."""
    _STEP1_LOCAL.info = dict(info)


def last_step1_info() -> Dict[str, object]:
    """The Step 1 outcome of the last page on this thread (empty when none)."""
    return dict(getattr(_STEP1_LOCAL, "info", {}) or {})


def preprocess_for_ocr(image, dpi: int = OCR_DPI, source_dpi: Optional[int] = None,
                       upscale: bool = False):
    """Rule 2: grey + OTSU threshold only - no upscale by default.

    ``dpi`` / ``source_dpi`` are kept for API compatibility; the page is only
    rescaled when the caller explicitly asks for ``upscale=True``. Denoise,
    autocontrast and deskew are deliberately gone: OTSU already separates ink
    from paper, and every extra step costs time on a CPU-only machine.
    """
    work = image
    if upscale and source_dpi is not None and source_dpi < dpi:
        work = upscale_to_dpi(work, dpi, source_dpi)
    if work.mode != "L":
        work = work.convert("L")
    try:
        threshold = otsu_threshold(work)
        return work.point(lambda value: 255 if value > threshold else 0, mode="L")
    except Exception as exc:  # pragma: no cover - PIL always supports point()
        logger.debug(f"OTSU threshold failed ({exc}); keeping the grey image")
        return work


def looks_like_signature(text: str, region_area_ratio: float,
                         min_chars: int = SIGNATURE_MIN_CHARS,
                         max_area: float = MAX_SIGNATURE_AREA_RATIO) -> bool:
    """True when a region yielded too little text to be a real text block.

    A crop/stamp whose OCR produced (almost) nothing is kept as an image reference
    with the note :data:`SIGNATURE_NOTE` instead of a forced guess. A region that
    covers (almost) the whole page is a blank/scanned page, never a signature.
    """
    stripped = (text or "").strip()
    if len(stripped) >= min_chars:
        return False
    return region_area_ratio <= max_area


def dictionary_word_ratio(text: str, words=None) -> float:
    """Share of alphabetic tokens that are ordinary dictionary words (0.0-1.0).

    Uses the same common-word list Step 1B uses (``spelling.COMMON_WORDS``), so no
    new word list is introduced. Returns ``0.0`` when the list is unavailable, so
    the caller's other gates still decide.
    """
    if words is None:
        module = _import_spelling()
        words = getattr(module, "COMMON_WORDS", None) if module else None
    words = words or frozenset()
    tokens = re.findall(r"[A-Za-z]+", text or "")
    if not tokens or not words:
        return 0.0
    return sum(1 for token in tokens if token.lower() in words) / len(tokens)


def has_single_large_scan(image_area_ratios, min_ratio: float = SIGNATURE_PAGE_MIN_IMAGE_RATIO
                          ) -> bool:
    """True when exactly ONE embedded image covers at least ``min_ratio`` of the page.

    A scanned sheet is a single large scan; a text page that merely embeds a
    couple of figures is not.
    """
    return sum(1 for ratio in image_area_ratios or () if ratio >= min_ratio) == 1


def looks_like_signature_page(native_chars: int, tesseract_chars: int,
                              confidence: Optional[float], dict_ratio: float,
                              image_area_ratio: float, *, has_scan: bool = True,
                              max_native_chars: int = SIGNATURE_PAGE_MAX_NATIVE_CHARS,
                              max_tess_chars: int = SIGNATURE_PAGE_MAX_TESS_CHARS,
                              max_confidence: float = SIGNATURE_PAGE_MAX_CONFIDENCE,
                              max_dict_ratio: float = SIGNATURE_PAGE_MAX_DICT_RATIO,
                              min_image_ratio: float = SIGNATURE_PAGE_MIN_IMAGE_RATIO
                              ) -> bool:
    """The whole-page signature / handwriting rule.

    A full page is a scanned signature / handwriting sheet - kept as an image
    reference with the note :data:`SIGNATURE_NOTE` instead of a forced (garbage)
    OCR read - only when ALL of these hold: it has (almost) no native text, its
    whole-page Tesseract read is tiny, low-confidence and almost free of
    dictionary words, and the page is a single large scan (one embedded image
    covering at least half the page). Any other textless scan stays a normal
    ``PLAN_FULL_OCR`` page.
    """
    if not has_scan or image_area_ratio < min_image_ratio:
        return False
    if native_chars >= max_native_chars:
        return False
    if tesseract_chars >= max_tess_chars:
        return False
    if confidence is not None and confidence >= max_confidence:
        return False
    if dict_ratio >= max_dict_ratio:
        return False
    return True


# ---------------------------------------------------------------------------
# Tesseract first, optional PaddleOCR-VL fallback (per page/crop)
# ---------------------------------------------------------------------------
def ocr_rendered_lines(image, label: str = "page", tessdata_dir=None):
    """Step 1 for one rendered page/crop: OTSU, OSD language, then the engines.

    The exact rule, in order:

    1. preprocess with grey + OTSU only (no upscale);
    2. run Tesseract OSD (``--psm 0``) and map the reported script through the
       generic table (:data:`OSD_SCRIPT_TO_LANG`) - never a hard-coded language
       and never an "all languages" string;
    3. a non-Latin script is read with ``eng+<detected>``; a Latin (or unknown)
       page is read with ``eng`` and, when RapidOCR is installed, with RapidOCR
       too, keeping the text with the better :func:`clean_ratio` (never the one
       with more words);
    4. the outcome (engine, script, OSD confidence, languages, clean ratio, time
       and the HARD/OK verdict) is recorded for :func:`last_step1_info`, so the
       page telemetry and the per-page log line can report it.

    Returns ``(lines_with_y, text, confidences)``; a page that no engine could
    read comes back as ``([], "", [])`` and is never dropped here.
    """
    started = time.perf_counter()
    prepared = preprocess_for_ocr(image, dpi=OCR_DPI)
    logger.info(f"{label}: preprocessed (grey + OTSU, no upscale) in "
                f"{(time.perf_counter() - started) * 1000.0:.0f} ms "
                f"({_image_size(image)} -> {_image_size(prepared)})")

    script, osd_confidence, osd_note = run_osd(image)  # v5: OSD on original, not thresholded
    langs = step1_languages(script)
    script_text = script or "unknown"
    osd_text = "n/a" if osd_confidence is None else f"{osd_confidence:.1f}"
    logger.info(f"{label}: OSD script={script_text} conf={osd_text} -> langs={langs}"
                + (f" ({osd_note})" if osd_note else ""))

    lines: List[Tuple[float, str]] = []
    text = ""
    confidences: List[float] = []
    try:
        lines, confidences = _image_pass_lines(prepared, langs)
        text = "\n".join(line for _y, line in lines)
    except Exception as exc:
        log_failure(f"{label}: Tesseract failed (langs={langs}): {exc}", exc)

    # v6: Step1 two-pass - if eng pass looks unreliable, try wider passes.
    if langs == PRIMARY_LANG:
        try:
            _unrel, _reason = _looks_unreliable(text, confidences, english_only=True)
        except Exception:
            _unrel, _reason = False, ""
        if _unrel:
            logger.info(f"{label}: pass 1 (eng) unreliable ({_reason}); trying wider passes")
            for _next_lang in available_language_passes()[1:]:
                try:
                    _lines2, _conf2 = _image_pass_lines(prepared, _next_lang)
                    _text2 = "\n".join(line for _y, line in _lines2)
                except Exception as _exc2:
                    logger.info(f"{label}: wider pass {_next_lang} failed: {_exc2}")
                    continue
                try:
                    _unrel2, _reason2 = _looks_unreliable(_text2, _conf2, english_only=False)
                except Exception:
                    _unrel2 = False
                    _reason2 = ""
                _has_script = any(ord(c) > 127 for c in _text2)
                # v7: if pass found script chars, keep it. Do not try wider pass.
                if _has_script or not _unrel2:
                    lines, confidences, text, langs = _lines2, _conf2, _text2, _next_lang
                    logger.info(f"{label}: kept wider pass {_next_lang}")
                    break
                logger.info(f"{label}: wider pass {_next_lang} still unreliable ({_reason2}); trying next")
            else:
                logger.info(f"{label}: all wider passes unreliable; keeping pass 1 (eng)")

    engine = ENGINE_TESSERACT
    ratio = clean_ratio(text)
    if langs == PRIMARY_LANG and (not script or script.strip().lower() in LATIN_SCRIPTS):
        rapid = rapidocr_text(prepared)
        if rapid:
            engine, text, ratio = pick_by_clean_ratio(
                [(ENGINE_TESSERACT, text), (ENGINE_RAPIDOCR, rapid)])
            if engine == ENGINE_RAPIDOCR:
                # RapidOCR gives no Y positions and no word confidences.
                lines = [(0.0, line.strip()) for line in text.splitlines() if line.strip()]
                confidences = []
            logger.info(f"{label}: Latin page - clean_ratio tesseract vs rapidocr, "
                        f"kept engine={engine} clean_ratio={ratio:.3f}")

    seconds = time.perf_counter() - started
    hard = step1_is_hard(text, confidences)
    _record_step1(
        engine=engine, osd_script=script, osd_confidence=osd_confidence,
        langs=langs, clean_ratio=ratio, hard=hard, seconds=round(seconds, 3),
    )
    return lines, text, confidences


def _load_vlm(config: VlmConfig):
    """Create the one PaddleOCR-VL instance (``MTMDChatHandler`` + ``Llama``)."""
    from llama_cpp import Llama
    from llama_cpp.llama_chat_format import MTMDChatHandler
    handler = MTMDChatHandler(clip_model_path=config.mmproj_path, verbose=False)
    return Llama(model_path=config.model_path, chat_handler=handler,
                 n_ctx=config.n_ctx, n_batch=config.n_batch,
                 n_gpu_layers=0, verbose=False)


def _vlm_transcribe_slice(llm, image, config: VlmConfig,
                          prompt: str = VLM_OCR_PROMPT) -> str:
    """One VLM transcription of one slice image (the one fixed prompt)."""
    response = llm.create_chat_completion(
        messages=[{"role": "user", "content": [
            {"type": "text", "text": prompt},
            {"type": "image_url", "image_url": {"url": _image_data_uri(image)}},
        ]}],
        max_tokens=config.max_tokens,
        temperature=0.0,
    )
    return _chat_text(response)


def vlm_transcribe(image, label: str = "page", config: Optional[VlmConfig] = None,
                   on_log=None) -> Optional[str]:
    """Transcribe one page/crop with PaddleOCR-VL, or ``None`` on any failure.

    A tall page/crop is split into overlapping slices (see
    :func:`split_vlm_slices`) and the slices are merged without dropping content.
    The model is loaded here and closed in a ``finally`` block, so its KV cache and
    memory never accumulate across pages; a lock guarantees only one instance
    exists at a time (the Qwen enrichment backend must not run alongside it).

    Every step is logged for the job log: the model/mode that runs, each slice
    (band, chars, tokens, time), the load and total time, and - on failure - the
    full stack trace.
    """
    global _VLM_ACTIVE
    config = config or vlm_config()
    log = on_log or logger.info
    if not vlm_available(config):
        log(f"VLM {label}: skipped - the fallback is disabled or unavailable "
            f"(enabled={config.enabled})")
        return None
    slices = split_vlm_slices(image, config.slice_overlap)
    mode = "single-page" if len(slices) == 1 else f"slice-ocr ({len(slices)} slices)"
    info = vlm_model_info(config)
    started = time.perf_counter()
    with _VLM_LOCK:
        _VLM_ACTIVE = True
        llm = None
        try:
            load_started = time.perf_counter()
            log(f"VLM {label}: loading {info['model_name']} "
                f"({info['file_size']} bytes) for {mode}, {_image_size(image)}")
            llm = _load_vlm(config)
            log(f"VLM {label}: model loaded in "
                f"{(time.perf_counter() - load_started) * 1000.0:.0f} ms")
            texts: List[str] = []
            for index, (start, end, slice_image) in enumerate(slices):
                slice_started = time.perf_counter()
                raw = _vlm_transcribe_slice(llm, slice_image, config)
                elapsed = time.perf_counter() - slice_started
                log(f"VLM {label}: slice {index + 1}/{len(slices)} "
                    f"({start:.0%}-{end:.0%}) chars={len(raw.strip())} "
                    f"tokens~{len(raw.split())} elapsed={elapsed:.2f}s")
                texts.append(raw)
            merged = merge_slice_texts(texts)
            log(f"VLM {label}: done in {time.perf_counter() - started:.2f}s - "
                f"{len(slices)} slice(s), {len(merged.strip())} chars merged")
            return merged
        except Exception as exc:
            log_failure(f"VLM OCR failed for {label} ({mode}, "
                        f"{_image_size(image)}) after "
                        f"{time.perf_counter() - started:.2f}s: {exc}", exc, log=log)
            return None
        finally:
            if llm is not None:
                try:
                    llm.close()
                except Exception as exc:  # pragma: no cover - cleanup is best effort
                    logger.debug(f"VLM {label}: close failed: {exc}", exc_info=True)
            _VLM_ACTIVE = False


# ---------------------------------------------------------------------------
# Tesseract then (optionally) VLM for ONE rendered page/crop
# ---------------------------------------------------------------------------
def tesseract_then_vlm(image_300, image_150, label: str, *, tessdata_dir=None,
                       config: Optional[VlmConfig] = None, telemetry=None,
                       on_log=None):
    """OCR one page/crop with Tesseract, then fall back to the VLM if needed.

    ``image_300`` is the 300 DPI render Tesseract sees; ``image_150`` is the
    separate 150 DPI render the VLM sees (lower image-token cost). The VLM runs
    only when it is enabled *and* the Tesseract result is poor; its answer replaces
    the Tesseract text only when it passes every guard.

    Returns ``(lines_with_y, text, confidences, used_vlm)``.
    """
    config = config or vlm_config()
    log = on_log or logger.info
    started = time.perf_counter()
    log(f"{label}: Tesseract starting ({_image_size(image_300)}, {OCR_DPI} DPI)")
    _record_step1()          # forget the previous page's outcome (thread-local)
    lines, text, confidences = ocr_rendered_lines(image_300, label, tessdata_dir)
    tesseract_ms = (time.perf_counter() - started) * 1000.0
    chars = len((text or "").strip())
    mean = _mean_confidence(confidences)
    mean_text = "n/a" if mean is None else f"{mean:.1f}"
    garbled = garbled_token_ratio(text, english_only=True)
    log(f"{label}: Tesseract finished in {tesseract_ms:.0f} ms - chars={chars}, "
        f"mean_conf={mean_text}, garbled={garbled:.0%}")
    if telemetry is not None:
        telemetry["tesseract_chars"] = (int(telemetry.get("tesseract_chars", 0))
                                        + len((text or "").strip()))

    # Rule 6: one line per page with the engine, the OSD script and confidence,
    # the languages, the clean ratio, the time and the HARD/OK verdict. The
    # values come from the Step 1 run itself; when a test replaces
    # ``ocr_rendered_lines`` they are derived from its text instead.
    step1 = last_step1_info()
    ratio = float(step1.get("clean_ratio", clean_ratio(text)))
    osd_script = step1.get("osd_script")
    osd_confidence = step1.get("osd_confidence")
    langs = str(step1.get("langs") or "")
    engine = str(step1.get("engine") or ENGINE_TESSERACT)
    hard = bool(step1["hard"]) if "hard" in step1 else step1_is_hard(text, confidences)
    step1_seconds = float(step1.get("seconds") or tesseract_ms / 1000.0)
    osd_text = ("n/a" if osd_confidence is None else f"{float(osd_confidence):.1f}")
    log(f"{label}: step1 engine={engine} {TESSERACT_ENTITY} "
        f"osd_script={osd_script or 'unknown'} osd_conf={osd_text} "
        f"langs={langs or 'n/a'} clean_ratio={ratio:.3f} "
        f"{step1_seconds:.2f}s {'HARD' if hard else 'OK'}")
    if telemetry is not None:
        telemetry["engine"] = engine
        telemetry["osd_script"] = osd_script
        telemetry["osd_confidence"] = osd_confidence
        telemetry["langs"] = langs
        telemetry["clean_ratio"] = ratio
        telemetry["hard"] = hard
        telemetry["step1_seconds"] = round(step1_seconds, 3)
        # Rule 5: a HARD page keeps its raw text - it is written to the audit
        # (and the live text store) before Step 1B and is never dropped.
        telemetry["raw_text_saved"] = True
    use_vlm, reason = should_use_vlm(text, confidences, config)
    if telemetry is not None:
        telemetry["vlm_reason"] = reason
    log(f"{label}: VLM fallback {'selected' if use_vlm else 'not used'} ({reason})")
    if not use_vlm:
        log(f"{label}: engine=tesseract, total {(time.perf_counter() - started) * 1000.0:.0f} ms")
        return lines, text, confidences, False
    vlm_started = time.perf_counter()
    vlm_text = vlm_transcribe(image_150, label, config, log)
    vlm_ms = (time.perf_counter() - vlm_started) * 1000.0
    if vlm_text is None:
        log(f"{label}: VLM returned nothing after {vlm_ms:.0f} ms - "
            f"keeping the Tesseract text")
        return lines, text, confidences, False
    if telemetry is not None:
        info = vlm_model_info(config)
        telemetry["vlm_model"] = info["model_name"]
        telemetry["vlm_model_size"] = info["file_size"]
        telemetry["vlm_slices"] = len(split_vlm_slices(image_150, config.slice_overlap))
    ok, why = vlm_output_acceptable(vlm_text, text)
    if not ok:
        if telemetry is not None:
            telemetry["vlm_reason"] = why
        log(f"{label}: VLM answer discarded after {vlm_ms:.0f} ms ({why}) - "
            f"keeping the Tesseract text")
        return lines, text, confidences, False
    if telemetry is not None:
        telemetry["vlm_used"] = True
    log(f"{label}: engine=PaddleOCR-VL, answer accepted in {vlm_ms:.0f} ms "
        f"({len(vlm_text.strip())} chars vs {chars} Tesseract chars)")
    vlm_lines = [(0.0, line.strip()) for line in vlm_text.splitlines() if line.strip()]
    return vlm_lines, vlm_text, [], True


def _import_spelling():
    """Import the sibling ``spelling`` module (Step 1B), or ``None``."""
    try:
        from . import spelling
        return spelling
    except Exception:
        pass
    try:
        import spelling  # type: ignore[no-redef]
        return spelling
    except Exception as exc:
        logger.debug(f"spelling module unavailable: {exc}")
        return None


#: The Step 1B per-unit summary line, parsed back into the per-page counts:
#: ``Step 1B: cleaned 3 window(s) (skipped=1, discarded=2).``
_STEP1B_COUNTS_RE = re.compile(
    r"cleaned\s+(\d+)\s+window\(s\)\s*\(skipped=(\d+),\s*discarded=(\d+)\)",
    re.IGNORECASE)
#: ``Step 1B: discarded 2 window(s) (reason); their raw text is kept.``
_STEP1B_DISCARDED_RE = re.compile(r"discarded\s+(\d+)\s+window\(s\)", re.IGNORECASE)


def step1b_counts(messages) -> Dict[str, int]:
    """The applied / skipped / discarded window counts from Step 1B's own lines.

    The cleaner reports every window it touched through ``on_log``; this folds
    those lines into the three counters the per-page summary logs. A message that
    does not match is simply ignored, so a reworded note never breaks a page.
    """
    counts = {"applied": 0, "skipped": 0, "discarded": 0}
    for message in messages or ():
        text = str(message)
        match = _STEP1B_COUNTS_RE.search(text)
        if match:
            counts["applied"] += int(match.group(1))
            counts["skipped"] += int(match.group(2))
            counts["discarded"] += int(match.group(3))
            continue
        match = _STEP1B_DISCARDED_RE.search(text)
        if match:
            counts["discarded"] += int(match.group(1))
    return counts


def _apply_spelling(text: str, confidences, log, label: str = "page") -> str:
    """Apply the Step 1B spelling-only pass; keep the raw text on any failure.

    The pass's own lines are forwarded unchanged (they explain every window), and
    one summary line records the per-page counts and the time, so the job log
    shows exactly why a page changed - or why it was slow. A failure is logged
    with its full stack trace and the raw OCR text is kept.
    """
    if not text.strip():
        return text
    module = _import_spelling()
    if module is None or not hasattr(module, "clean_ocr_text"):
        log(f"{label}: Step 1B skipped - the spelling module is unavailable")
        return text
    captured: List[str] = []

    def _forward(message: str) -> None:
        captured.append(str(message))
        try:
            log(message)
        except Exception:  # pragma: no cover - a broken callback must not fail a page
            pass

    started = time.perf_counter()
    try:
        cleaned = module.clean_ocr_text(text, confidences=tuple(confidences),
                                        on_log=_forward)
    except Exception as exc:
        log_failure(f"{label}: Step 1B spelling pass failed; keeping the raw OCR "
                    f"text: {exc}", exc, log=log)
        return text
    counts = step1b_counts(captured)
    elapsed_ms = (time.perf_counter() - started) * 1000.0
    log(f"{label}: Step 1B spelling applied={counts['applied']} "
        f"skipped={counts['skipped']} discarded={counts['discarded']}, "
        f"chars {len(text.strip())} -> {len((cleaned or '').strip())}, "
        f"{elapsed_ms:.0f} ms")
    return cleaned


# ---------------------------------------------------------------------------
# The page and document entry points
# ---------------------------------------------------------------------------
def extract_page_gold(page, page_number: int = 1, *, total_pages: int = 0,
                      tessdata_dir=None,
                      config: Optional[VlmConfig] = None, spellcheck: bool = False,
                      on_log=None) -> PageOcrResult:
    """Extract one PDF page with the gold pipeline (native first, OCR last).

    A page with readable native text is never OCR'd. A page with no text (or far
    too little) is OCR'd whole. A page with readable text *and* a large embedded
    image is a mixed page: only the image region is OCR'd, then merged with the
    native text by Y position. Every step is recorded in the returned telemetry.

    ``total_pages`` (when known) makes every log line say ``page X of Y``. The log
    names what happens on the page: the native character count, the plan and its
    reason, each crop/slice, which engine ran with its confidence and time, and
    every fallback or skip reason.

    Step 1 (for every page/crop that needs OCR) follows one fixed rule: grey +
    OTSU preprocessing, Tesseract OSD (``--psm 0``) to pick the language
    (``eng`` for Latin, ``eng+<detected>`` otherwise, never an all-languages set),
    RapidOCR as the second engine on a Latin page with the winner chosen by
    :func:`clean_ratio`, and a HARD verdict when neither read is clean enough -
    a HARD page keeps its raw text and is never dropped.
    """
    started = time.perf_counter()
    config = config or vlm_config()
    log = on_log or logger.info
    label = f"PDF page {page_number}"
    position = page_label(page_number, total_pages)

    native = native_page_text(page)
    native_chars = len(native.strip())
    native_block_lines = native_lines(page)
    images = page_image_bboxes(page)
    width, height = page_size(page)
    page_area = width * height
    ratios = [bbox_area(box) / page_area for box in images] if page_area > 0 else []
    image_ratio = max(ratios, default=0.0)
    large_boxes = [box for box, ratio in zip(images, ratios)
                   if ratio >= LARGE_IMAGE_AREA_RATIO]

    log(f"{label} ({position}): start - native={native_chars} chars, "
        f"{len(native_block_lines)} native line(s), {len(images)} image(s) "
        f"(largest {image_ratio:.0%} of the page), "
        f"page={width:.0f}x{height:.0f}pt")

    plan, reason = page_ocr_plan(native_chars, image_ratio,
                                 native_gibberish=garbled_token_ratio(
                                     native, english_only=False) if native_chars else 0.0)
    if plan == PLAN_NATIVE:
        plan_detail = "keeping the native text layer, no OCR"
    elif plan == PLAN_CROP_OCR:
        plan_detail = (f"OCR only the {len(large_boxes)} large image region(s) and "
                       f"merge them with the native text")
    else:
        plan_detail = (f"OCR the whole page (render {OCR_DPI} DPI for Tesseract, "
                       f"{VLM_DPI} DPI for the VLM)")
    log(f"{label}: plan={plan} ({reason}) - {plan_detail}")
    telemetry: Dict[str, object] = {
        "page": page_number,
        "native_chars": native_chars,
        "image_area_ratio": round(image_ratio, 4),
        "plan": plan,
        "plan_reason": reason,
        "tesseract_chars": 0,
        "tesseract_confidence": None,
        "crop_chars": 0,
        "merged_chars": native_chars,
        "vlm_used": False,
        "vlm_model": None,
        "vlm_model_size": None,
        "vlm_slices": 0,
        "vlm_reason": "",
        "signature": False,
        "signature_scope": "",
        "dict_ratio": 0.0,
        "spellcheck": spellcheck,
        "elapsed_ms": 0.0,
        "peak_ram_mb": peak_ram_mb(),
        # Step 1 rule 5/6: engine, OSD script/confidence, languages, clean
        # ratio and the HARD verdict (a HARD page is kept, never dropped).
        "engine": None,
        "osd_script": None,
        "osd_confidence": None,
        "langs": "",
        "clean_ratio": None,
        "hard": False,
        "raw_text_saved": False,
        "step1_seconds": 0.0,
    }

    confidences: List[float] = []
    source = NATIVE
    text = native

    if plan == PLAN_FULL_OCR:
        log(f"{label}: no usable native text - running the full-page OCR engines")
        lines, ocr_text, confidences, _used = tesseract_then_vlm(
            render_page(page, OCR_DPI), render_page(page, VLM_DPI), label,
            tessdata_dir=tessdata_dir, config=config, telemetry=telemetry, on_log=log)
        ocr_text = ocr_text or ""
        # A scanned signature / handwriting sheet reads as tiny, low-confidence,
        # dictionary-free text on a single large scan: keep the image reference and
        # the note instead of the garbage read. The page is still kept, chunked and
        # indexed. Any other textless scan stays a normal full-page OCR result.
        dict_ratio = dictionary_word_ratio(ocr_text)
        telemetry["dict_ratio"] = round(dict_ratio, 4)
        if looks_like_signature_page(
                native_chars, len(ocr_text.strip()), _mean_confidence(confidences),
                dict_ratio, image_ratio, has_scan=has_single_large_scan(ratios)):
            text, source = SIGNATURE_NOTE, OCR
            telemetry["signature"] = True
            telemetry["signature_scope"] = "page"
            log(f"{label}: looks like a scanned signature / handwriting sheet "
                f"(ocr={len(ocr_text.strip())} chars, "
                f"conf={_mean_confidence(confidences)}, dict={dict_ratio:.0%}, "
                f"image={image_ratio:.0%}) - keeping {SIGNATURE_NOTE!r}")
        elif native_block_lines:
            text = merge_native_and_ocr(native_block_lines, lines or [])
            source = MIXED
            log(f"{label}: mixed page - merged {len(native_block_lines)} native "
                f"line(s) with {len(lines or [])} OCR line(s) by Y position")
        else:
            text = ocr_text
            source = OCR
            log(f"{label}: source=ocr ({len(ocr_text.strip())} chars, no native text)")
    elif plan == PLAN_CROP_OCR:
        scale = OCR_DPI / 72.0
        crop_lines: List[Tuple[float, str]] = []
        crop_chars = 0
        log(f"{label}: mixed page - {len(large_boxes)} large image region(s) to OCR")
        for index, box in enumerate(large_boxes):
            region_label = f"{label} region {index + 1}"
            ratio = bbox_area(box) / page_area if page_area > 0 else 0.0
            log(f"{region_label}: crop {index + 1}/{len(large_boxes)} "
                f"bbox=({box[0]:.0f},{box[1]:.0f},{box[2]:.0f},{box[3]:.0f}) "
                f"area={ratio:.0%} of the page")
            region_started = time.perf_counter()
            lines, region_text, region_conf, _used = tesseract_then_vlm(
                crop_page_region(page, box, OCR_DPI),
                crop_page_region(page, box, VLM_DPI), region_label,
                tessdata_dir=tessdata_dir, config=config, telemetry=telemetry,
                on_log=log)
            region_ms = (time.perf_counter() - region_started) * 1000.0
            confidences += region_conf
            crop_chars += len((region_text or "").strip())
            if looks_like_signature(region_text, ratio):
                crop_lines.append((float(box[1]), SIGNATURE_NOTE))
                telemetry["signature"] = True
                telemetry["signature_scope"] = "crop"
                log(f"{region_label}: too little text for a real block "
                    f"({len((region_text or '').strip())} chars in {region_ms:.0f} ms) "
                    f"- keeping {SIGNATURE_NOTE!r}")
            else:
                for y_px, line in lines or []:
                    crop_lines.append((float(box[1]) + float(y_px) / scale, line))
                log(f"{region_label}: {len((region_text or '').strip())} char(s), "
                    f"{len(lines or [])} line(s) in {region_ms:.0f} ms - merged into "
                    f"the page by Y position")
        telemetry["crop_chars"] = crop_chars
        text = merge_native_and_ocr(native_block_lines, crop_lines)
        source = MIXED
        log(f"{label}: merged {len(native_block_lines)} native line(s) with "
            f"{len(crop_lines)} crop line(s) ({crop_chars} crop chars)")

    if spellcheck:
        text = _apply_spelling(text, confidences, log, label=label)

    telemetry["tesseract_confidence"] = _mean_confidence(confidences)
    telemetry["merged_chars"] = len(text.strip())
    telemetry["elapsed_ms"] = round((time.perf_counter() - started) * 1000.0, 1)
    telemetry["peak_ram_mb"] = peak_ram_mb()
    log(f"Gold OCR page {page_number}: plan={plan} ({reason}), "
        f"native={native_chars} chars, crop={telemetry['crop_chars']} chars, "
        f"merged={telemetry['merged_chars']} chars, "
        f"tesseract_conf={telemetry['tesseract_confidence']}, "
        f"vlm={'yes' if telemetry['vlm_used'] else 'no'}, "
        f"slices={telemetry['vlm_slices']}, "
        f"signature={'yes' if telemetry['signature'] else 'no'}, "
        f"{telemetry['elapsed_ms']:.0f} ms, peak_ram={telemetry['peak_ram_mb']} MB")
    log(f"{label} ({position}): done in {telemetry['elapsed_ms']:.0f} ms - "
        f"source={source}, {telemetry['merged_chars']} char(s) kept")
    return PageOcrResult(page_number=page_number, text=text, source=source,
                         confidences=confidences, telemetry=telemetry)


def extract_pdf_gold(file_path, *, tessdata_dir=None,
                     config: Optional[VlmConfig] = None, spellcheck: bool = False,
                     on_log=None) -> List[PageOcrResult]:
    """Run the gold pipeline over every page of a PDF, in page order.

    Pages are handled one at a time (native-first, OCR only where needed) and the
    document is closed in a ``finally`` block. The log opens with the file and its
    page count, announces each 1-based page (``page X of Y``), and keeps every page
    already extracted when a page fails - the failure is logged with its full
    stack trace and the page/file context.
    """
    log = on_log or logger.info
    name = os.path.basename(str(file_path))
    document = open_pdf(file_path)
    if document is None:
        log_failure(f"PDF extraction skipped for {name}: PyMuPDF could not open "
                    f"{file_path}", log=on_log)
        return []
    results: List[PageOcrResult] = []
    try:
        total_pages = int(getattr(document, "page_count", 0) or 0)
    except Exception as exc:
        log_failure(f"PDF {name}: could not read the page count: {exc}", exc, log=on_log)
        total_pages = 0
    log(f"PDF start: {name} - {total_pages} page(s) to process")
    started = time.perf_counter()
    page_number = 0
    try:
        for index in range(total_pages):
            page_number = index + 1
            log(f"PDF {name}: page {page_number} of {total_pages} - starting")
            page = document.load_page(index)
            results.append(extract_page_gold(
                page, page_number, total_pages=total_pages,
                tessdata_dir=tessdata_dir, config=config,
                spellcheck=spellcheck, on_log=on_log))
            # The page is finished: hand it to the live observer immediately, so
            # the portal can show its text without waiting for the audit file.
            done = results[-1]
            emit_page(name, page_number, {
                "document": name,
                "page": page_number,
                "text": getattr(done, "text", "") or "",
                "source": getattr(done, "source", "") or "",
                "confidences": tuple(getattr(done, "confidences", ()) or ()),
                "vlm_used": bool((getattr(done, "telemetry", {}) or {}).get("vlm_used")),
            })
    except Exception as exc:
        log_failure(f"PDF {name}: page {page_number} of {total_pages} failed - "
                    f"keeping the {len(results)} page(s) already extracted: {exc}",
                    exc, log=on_log)
    finally:
        try:
            document.close()
        except Exception as exc:  # pragma: no cover - close is best effort
            logger.debug(f"PDF {name}: close failed: {exc}", exc_info=True)
    log(f"PDF done: {name} - {len(results)}/{total_pages} page(s) extracted in "
        f"{time.perf_counter() - started:.2f}s")
    return results


#: The widest a VLM render may be (an A4 page at 150 DPI): keeps image tokens low.
VLM_MAX_WIDTH = 1240


def _vlm_render(image):
    """A lower-resolution copy for the VLM (at most :data:`VLM_MAX_WIDTH` px wide)."""
    if image.width <= VLM_MAX_WIDTH:
        return image
    from PIL import Image
    factor = VLM_MAX_WIDTH / image.width
    return image.resize((VLM_MAX_WIDTH, max(1, int(round(image.height * factor)))),
                        Image.LANCZOS)


def _open_image(path):
    """Open a raster image as an RGB PIL image, or ``None`` when unreadable."""
    try:
        from PIL import Image
        with Image.open(path) as opened:
            return opened.convert("RGB")
    except Exception as exc:
        log_failure(f"Could not read image {path}: {exc}", exc)
        return None


def extract_image_gold(path, *, tessdata_dir=None, config: Optional[VlmConfig] = None,
                       spellcheck: bool = False, on_log=None) -> PageOcrResult:
    """Gold extraction for one raster image (a single-page scan).

    An image has no native text layer, so it is always a ``PLAN_FULL_OCR`` page:
    Tesseract first (two-pass), the optional VLM only when it is enabled *and* the
    Tesseract result is poor, and a scanned signature / handwriting sheet kept as
    the note :data:`SIGNATURE_NOTE`. The image is never dropped.
    """
    started = time.perf_counter()
    config = config or vlm_config()
    log = on_log or logger.info
    label = f"Image {os.path.basename(str(path))}"
    telemetry: Dict[str, object] = {
        "page": 1,
        "native_chars": 0,
        "image_area_ratio": 1.0,
        "plan": PLAN_FULL_OCR,
        "plan_reason": "no extractable native text",
        "tesseract_chars": 0,
        "tesseract_confidence": None,
        "crop_chars": 0,
        "merged_chars": 0,
        "vlm_used": False,
        "vlm_model": None,
        "vlm_model_size": None,
        "vlm_slices": 0,
        "vlm_reason": "",
        "signature": False,
        "signature_scope": "",
        "dict_ratio": 0.0,
        "spellcheck": spellcheck,
        "elapsed_ms": 0.0,
        "peak_ram_mb": peak_ram_mb(),
        # Step 1 rule 5/6: engine, OSD script/confidence, languages, clean
        # ratio and the HARD verdict (a HARD page is kept, never dropped).
        "engine": None,
        "osd_script": None,
        "osd_confidence": None,
        "langs": "",
        "clean_ratio": None,
        "hard": False,
        "raw_text_saved": False,
        "step1_seconds": 0.0,
    }
    confidences: List[float] = []
    text = ""
    log(f"{label}: start - raster scan, no native text layer (plan=full_ocr)")
    if not ocr_status().get("tesseract"):
        telemetry["plan_reason"] = "tesseract unavailable"
        log(f"{label}: OCR skipped - tesseract is not available "
            f"(set {OCR_TESSERACT_ENV} or place it in tools/ocr/tesseract)")
    else:
        image = _open_image(path)
        if image is None:
            log(f"{label}: OCR skipped - the image could not be read")
        else:
            log(f"{label}: image opened ({_image_size(image)}), "
                f"Tesseract first at {OCR_DPI} DPI")
            lines, ocr_text, confidences, _used = tesseract_then_vlm(
                image, _vlm_render(image), label, tessdata_dir=tessdata_dir,
                config=config, telemetry=telemetry, on_log=log)
            ocr_text = ocr_text or ""
            dict_ratio = dictionary_word_ratio(ocr_text)
            telemetry["dict_ratio"] = round(dict_ratio, 4)
            if looks_like_signature_page(
                    0, len(ocr_text.strip()), _mean_confidence(confidences),
                    dict_ratio, 1.0, has_scan=True):
                text = SIGNATURE_NOTE
                telemetry["signature"] = True
                telemetry["signature_scope"] = "page"
                log(f"{label}: looks like a signature / handwriting sheet "
                    f"({len(ocr_text.strip())} chars, dict={dict_ratio:.0%}) - "
                    f"keeping {SIGNATURE_NOTE!r}")
            else:
                text = ocr_text
    if spellcheck:
        text = _apply_spelling(text, confidences, log, label=label)
    telemetry["tesseract_confidence"] = _mean_confidence(confidences)
    telemetry["merged_chars"] = len(text.strip())
    telemetry["elapsed_ms"] = round((time.perf_counter() - started) * 1000.0, 1)
    telemetry["peak_ram_mb"] = peak_ram_mb()
    log(f"Gold OCR image {os.path.basename(str(path))}: plan={telemetry['plan']} "
        f"({telemetry['plan_reason']}), merged={telemetry['merged_chars']} chars, "
        f"tesseract_conf={telemetry['tesseract_confidence']}, "
        f"vlm={'yes' if telemetry['vlm_used'] else 'no'}, "
        f"slices={telemetry['vlm_slices']}, "
        f"signature={'yes' if telemetry['signature'] else 'no'}, "
        f"{telemetry['elapsed_ms']:.0f} ms, peak_ram={telemetry['peak_ram_mb']} MB")
    return PageOcrResult(page_number=1, text=text, source=OCR,
                         confidences=confidences, telemetry=telemetry)

# --- Folded clean OCR helpers ---
def _resolve_tesseract_cmd():
    """Find Tesseract binary: TESSERACT_CMD env, then repo tools/ocr/tesseract/tesseract.exe."""
    import os as _os, pathlib as _pl
    try:
        import pytesseract as _pt
    except Exception:
        return None
    _env = _os.environ.get("TESSERACT_CMD", "").strip()
    if _env and _pl.Path(_env).exists():
        _pt.pytesseract.tesseract_cmd = _env
        return _env
    try:
        _here = _pl.Path(__file__).resolve()
        for _p in [_here, *_here.parents]:
            _cand = _p / "tools" / "ocr" / "tesseract" / "tesseract.exe"
            if _cand.exists():
                _pt.pytesseract.tesseract_cmd = str(_cand)
                return str(_cand)
            _cand2 = _p / "tesseract" / "tesseract.exe"
            if _cand2.exists():
                _pt.pytesseract.tesseract_cmd = str(_cand2)
                return str(_cand2)
    except Exception:
        pass
    return getattr(_pt.pytesseract, "tesseract_cmd", None)

try:
    _resolved_tesseract = _resolve_tesseract_cmd()
except Exception:
    _resolved_tesseract = None
# Folded clean OCR: v2-v7 patches folded into run_osd, pick_by_clean_ratio, Step1 two-pass.
# --- End folded clean OCR helpers ---
