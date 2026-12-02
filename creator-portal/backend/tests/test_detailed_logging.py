"""Detailed per-page / per-engine job logging, and full stack-trace capture.

The job log is the only window a creator has into a slow or failing build, so it
has to say *what* happened on *which* page with *which* engine - and it has to
keep the complete stack trace of every failure, as one multi-line entry that is
never truncated.

Everything here is hermetic: PyMuPDF, the renderer, Tesseract and the VLM are all
fakes, so nothing shells out and no model is loaded.

Run with:  python tests/test_detailed_logging.py
"""
from __future__ import annotations

import logging
import sys
import types
import uuid
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
REPO = BACKEND.parents[1]
KNOWLEDGE_DB = REPO / "tools" / "knowledge_db"
FRONTEND = REPO / "creator-portal" / "frontend"

if str(KNOWLEDGE_DB) not in sys.path:
    sys.path.insert(0, str(KNOWLEDGE_DB))
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from extractors import ocr  # noqa: E402  (the module under test)

import build_knowledge_db  # noqa: E402  (the builder's log forwarder)


# ---------------------------------------------------------------------------
# Fakes: a page, a document, the renderer and the OCR / VLM calls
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


class _FakeDocument:
    """A PyMuPDF document stub with ``page_count`` pages and a close flag."""

    def __init__(self, pages):
        self._pages = list(pages)
        self.page_count = len(self._pages)
        self.closed = False

    def load_page(self, index):
        return self._pages[index]

    def close(self):
        self.closed = True


def _block(y, text, x0=50.0, x1=560.0, height=12.0):
    """A ``get_text("blocks")`` tuple: (x0, y0, x1, y1, text, block_no, type)."""
    return (x0, y, x1, y + height, text, 0, 0)


def _image(width=10, height=10):
    from PIL import Image
    return Image.new("RGB", (width, height), 255)


def _install(monkeypatch, *, ocr_text="", ocr_lines=None, confidences=(88.0,),
             render_error=None):
    """Fake the renderer / cropper / Tesseract, returning the call recorder."""
    recorder = {"renders": [], "crops": [], "ocr": []}

    def render_page(page, dpi=ocr.OCR_DPI):
        recorder["renders"].append(dpi)
        if render_error is not None:
            raise render_error
        return _image()

    def crop_page_region(page, bbox, dpi=ocr.OCR_DPI):
        recorder["crops"].append((tuple(bbox), dpi))
        return _image()

    def ocr_rendered_lines(image, label="page", tessdata_dir=None):
        recorder["ocr"].append(label)
        return list(ocr_lines or []), ocr_text, list(confidences)

    def vlm_transcribe(image, label="page", config=None, on_log=None):
        return None

    monkeypatch.setattr(ocr, "render_page", render_page)
    monkeypatch.setattr(ocr, "crop_page_region", crop_page_region)
    monkeypatch.setattr(ocr, "ocr_rendered_lines", ocr_rendered_lines)
    monkeypatch.setattr(ocr, "vlm_transcribe", vlm_transcribe)
    return recorder


def _joined(messages):
    return "\n".join(str(message) for message in messages)


# ---------------------------------------------------------------------------
# 1. Per-page, per-engine detail
# ---------------------------------------------------------------------------
def test_page_log_names_the_page_plan_and_every_engine(monkeypatch):
    """A scanned page logs 'page X of Y', the plan, both engines and their time."""
    _install(monkeypatch, ocr_text="", ocr_lines=[], confidences=())
    messages = []

    result = ocr.extract_page_gold(
        _FakePage(), 3, total_pages=12, on_log=messages.append
    )

    text = _joined(messages)
    assert "page 3 of 12" in text, text           # the 1-based page, with the total
    assert "plan=full_ocr" in text, text          # what is happening on this page
    assert "native=0 chars" in text, text         # the native character count
    assert "Tesseract starting" in text, text
    assert "Tesseract finished" in text and "chars=" in text, text
    assert "mean_conf=" in text and "garbled=" in text, text
    assert "VLM fallback not used" in text, text  # VLM stays OFF by default
    assert "engine=tesseract" in text, text       # which engine ran
    assert "done in" in text and "source=" in text, text
    # Every engine line carries its own timing.
    assert any(" ms" in message for message in messages), messages
    assert result.telemetry["plan"] == ocr.PLAN_FULL_OCR


def test_mixed_page_logs_each_crop_region(monkeypatch):
    """A mixed page logs every image region it OCRs, and the Y-position merge."""
    _install(monkeypatch, ocr_text="stamped row", ocr_lines=[(10.0, "stamped row")],
             confidences=(85.0,))
    page = _FakePage(text="A" * 200, blocks=[_block(20.0, "A" * 200)],
                     images=[(0.0, 0.0, 612.0, 600.0)])
    messages = []

    result = ocr.extract_page_gold(page, 2, total_pages=5, on_log=messages.append)

    text = _joined(messages)
    assert "plan=crop_ocr" in text, text
    assert "crop 1/1" in text, text               # the region counter
    assert "bbox=" in text and "area=" in text, text
    assert "PDF page 2 region 1" in text, text    # the region label
    assert "merged" in text and "native line(s)" in text, text
    assert result.telemetry["plan"] == ocr.PLAN_CROP_OCR


def test_pdf_logs_the_file_start_and_every_page(monkeypatch):
    """The document log opens with the file and its page count, then each page."""
    _install(monkeypatch, ocr_text="", ocr_lines=[], confidences=())
    document = _FakeDocument([_FakePage(), _FakePage()])
    monkeypatch.setattr(ocr, "open_pdf", lambda _path: document)
    messages = []

    results = ocr.extract_pdf_gold(Path("sample.pdf"), on_log=messages.append)

    text = _joined(messages)
    assert "PDF start: sample.pdf - 2 page(s)" in text, text
    assert "page 1 of 2" in text and "page 2 of 2" in text, text
    assert "PDF done: sample.pdf - 2/2 page(s)" in text, text
    assert len(results) == 2
    assert document.closed is True


def test_step1b_counts_are_logged_per_page(monkeypatch):
    """Step 1B logs applied / skipped / discarded and its own time per page."""
    fake = types.SimpleNamespace()

    def clean_ocr_text(text, confidences=(), on_log=None):
        if on_log is not None:
            on_log("Step 1B: cleaned 2 window(s) (skipped=1, discarded=1).")
        return text.upper()

    fake.clean_ocr_text = clean_ocr_text
    monkeypatch.setattr(ocr, "_import_spelling", lambda: fake)
    messages = []

    cleaned = ocr._apply_spelling("raw text", (80.0,), messages.append,
                                  label="PDF page 4")

    assert cleaned == "RAW TEXT"
    summary = [m for m in messages if "Step 1B spelling applied=" in m]
    assert summary, messages
    assert "applied=2" in summary[-1] and "skipped=1" in summary[-1]
    assert "discarded=1" in summary[-1]
    assert "chars 8 -> 8" in summary[-1], summary[-1]
    assert " ms" in summary[-1], summary[-1]
    assert "PDF page 4" in summary[-1], summary[-1]


# ---------------------------------------------------------------------------
# 2. Full stack traces, kept as one multi-line job-log entry
# ---------------------------------------------------------------------------
def test_page_failure_logs_a_full_stack_trace(monkeypatch):
    """A page that explodes keeps the earlier pages and logs every frame."""
    _install(monkeypatch, render_error=RuntimeError("render boom"))
    document = _FakeDocument([_FakePage()])
    monkeypatch.setattr(ocr, "open_pdf", lambda _path: document)
    messages = []

    results = ocr.extract_pdf_gold(Path("broken.pdf"), on_log=messages.append)

    text = _joined(messages)
    assert results == []                                    # nothing extracted
    assert "Traceback (most recent call last)" in text, text
    assert "RuntimeError: render boom" in text, text
    assert "page 1 of 1 failed" in text, text               # page context
    assert "broken.pdf" in text, text                       # file context
    # The trace is ONE entry, not split into lines: the job log stores it whole.
    assert any("\n" in message and "Traceback" in message for message in messages)


def test_step1b_failure_keeps_the_text_and_logs_a_trace(monkeypatch):
    """A failing spelling pass never loses the page, and logs its traceback."""
    fake = types.SimpleNamespace()

    def clean_ocr_text(text, confidences=(), on_log=None):
        raise ValueError("bad cleanup")

    fake.clean_ocr_text = clean_ocr_text
    monkeypatch.setattr(ocr, "_import_spelling", lambda: fake)
    messages = []

    kept = ocr._apply_spelling("raw ocr text", (60.0,), messages.append,
                               label="PDF page 7")

    text = _joined(messages)
    assert kept == "raw ocr text"                           # the raw text is kept
    assert "Step 1B spelling pass failed" in text, text
    assert "ValueError: bad cleanup" in text, text
    assert "Traceback (most recent call last)" in text, text
    assert "PDF page 7" in text, text
    assert any("\n" in message and "Traceback" in message for message in messages)


def test_build_worker_job_log_has_stage_context_and_trace(monkeypatch):
    """A pipeline failure lands in the job log with stage context and its trace."""
    from app.services import storage
    from app.services.job_store import get_job_store
    from app.workers import build_worker

    store = get_job_store()
    job_id = f"logtrace-{uuid.uuid4().hex[:8]}"
    storage.ensure_job_dirs(job_id)
    store.create(job_id, source_files=["handbook.txt"])

    def _explode(_job_id):
        raise RuntimeError("disk gone")

    monkeypatch.setattr(build_worker.storage, "list_source_files", _explode)
    build_worker.process_job(job_id)

    record = store.get(job_id)
    assert record.status == "failed", record.status
    assert record.error == "disk gone", record.error

    text = _joined(record.logs)
    assert "ERROR: disk gone" in text, text
    assert "Context: stage=" in text, text                  # stage context
    assert "Traceback (most recent call last)" in text, text
    assert "RuntimeError: disk gone" in text, text
    # Multi-line entries survive in the job log exactly as written.
    assert any("\n" in line and "Traceback" in line for line in record.logs)


# ---------------------------------------------------------------------------
# 3. The builder forwards extractor detail into the job log, verbatim
# ---------------------------------------------------------------------------
def test_log_forwarder_carries_extractor_lines_and_multiline_traces():
    """extractors.* log lines (per page / per engine) reach the job log."""
    lines = []
    with build_knowledge_db._LogForwarder(lines.append):
        logging.getLogger("extractors.ocr").info(
            "PDF page 1 of 2: Tesseract finished in 812 ms - chars=1200"
        )
        logging.getLogger("extractors.ocr").warning(
            "PDF page 1 of 2 failed\nTraceback (most recent call last):\n"
            '  File "ocr.py", line 1, in <module>\nRuntimeError: boom'
        )
    logging.getLogger("extractors.ocr").info("after the context manager")

    text = _joined(lines)
    assert "PDF page 1 of 2: Tesseract finished" in text, lines
    assert "RuntimeError: boom" in text, lines
    assert any("\n" in line and "Traceback" in line for line in lines), lines
    assert "after the context manager" not in text, lines    # handler removed


def test_frontend_keeps_multi_line_logs_verbatim():
    """The UI joins the log entries with newlines and never truncates them."""
    script = (FRONTEND / "app.js").read_text(encoding="utf-8")
    assert 'lines.join("\\n")' in script
    assert "logsBox.textContent = text" in script
