"""HTML/HTM extractors: strip tags while preserving headings and tables.

A small stdlib :class:`html.parser.HTMLParser` subclass walks the document in
source order and emits:

* one line per heading (``<h1>``..``<h6>``) and per block (``<p>``, ``<li>``,
  ``<div>``, ``<br>``),
* one line per table row, cells separated by ``' | '``,
* no ``<script>`` / ``<style>`` / ``<head>`` content.

Using the stdlib keeps the extractor dependency-free and deterministic.
"""
from __future__ import annotations

from html.parser import HTMLParser
from pathlib import Path
from typing import List

from .base import Extractor, ExtractionResult, NATIVE, make_unit, read_head, register
from .textutil import read_text

_BLOCK_TAGS = {"p", "div", "section", "article", "header", "footer", "blockquote",
               "pre", "ul", "ol", "dl", "dt", "dd", "tr", "table", "figure",
               "figcaption", "main", "aside", "nav", "hr"}
_HEADING_TAGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
_SKIP_TAGS = {"script", "style", "head", "title", "meta", "link", "noscript"}
_CELL_TAGS = {"td", "th"}


class _HtmlTextCollector(HTMLParser):
    """Collect readable text from HTML, keeping headings and tables in order."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._lines: List[str] = []
        self._buffer: List[str] = []
        self._cell: List[str] = []
        self._row: List[str] = []
        self._in_cell = False
        self._skip_depth = 0

    # -- buffer helpers ----------------------------------------------------
    def _flush(self) -> None:
        text = " ".join("".join(self._buffer).split())
        self._buffer.clear()
        if text:
            self._lines.append(text)

    def _flush_row(self) -> None:
        cells = [cell for cell in self._row if cell]
        self._row.clear()
        if cells:
            self._lines.append(" | ".join(cells))

    def text(self) -> str:
        return "\n".join(self._lines)

    # -- HTMLParser hooks --------------------------------------------------
    def handle_starttag(self, tag, attrs) -> None:
        tag = tag.lower()
        if tag in _SKIP_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth:
            return
        if tag in _CELL_TAGS:
            self._flush()
            self._in_cell = True
            self._cell = []
        elif tag == "br":
            self._flush()
        elif tag in _HEADING_TAGS or tag in _BLOCK_TAGS:
            self._flush()

    def handle_endtag(self, tag) -> None:
        tag = tag.lower()
        if tag in _SKIP_TAGS:
            self._skip_depth = max(0, self._skip_depth - 1)
            return
        if self._skip_depth:
            return
        if tag in _CELL_TAGS:
            self._flush()
            self._row.append(" ".join("".join(self._cell).split()))
            self._cell = []
            self._in_cell = False
        elif tag == "tr":
            self._flush()
            self._flush_row()
        elif tag in _HEADING_TAGS or tag in _BLOCK_TAGS:
            self._flush()

    def handle_data(self, data) -> None:
        if self._skip_depth or not data:
            return
        if self._in_cell:
            self._cell.append(data)
        else:
            self._buffer.append(data)

    def close(self) -> None:
        super().close()
        self._flush()
        self._flush_row()


def _html_to_text(markup: str) -> str:
    parser = _HtmlTextCollector()
    parser.feed(markup)
    parser.close()
    return parser.text()


def extract_html(path: Path) -> List[ExtractionResult]:
    try:
        markup = read_text(path)
    except OSError as exc:
        from .base import logger
        logger.warning(f"Failed to read {path}: {exc}")
        markup = ""
    result = ExtractionResult(document=path.name, format="html")
    result.units.append(make_unit("page 1", 1, NATIVE, _html_to_text(markup)))
    return [result]


def _sniff_html(path: Path) -> bool:
    head = read_head(path, 4096).lstrip().lower()
    return (head.startswith(b"<!doctype html") or head.startswith(b"<html")
            or head.startswith(b"<head") or (head.startswith(b"<?xml") and b"<html" in head))


register(Extractor(
    name="html",
    extensions=(".html", ".htm"),
    handler=extract_html,
    sniff=_sniff_html,
    description="HTML documents",
))
