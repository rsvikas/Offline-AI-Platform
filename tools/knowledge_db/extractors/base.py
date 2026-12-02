"""Shared types, format detection and the pluggable extractor registry.

Every supported format family lives in its own module under this package and
registers exactly one :class:`Extractor` with :func:`register`. Adding a new
format is therefore one new module plus a ``register`` call: the builder, the
audit trail and every other consumer stay unchanged.

Detection is "content sniffing + extension": the file extension is authoritative
when it is known, otherwise the registered ``sniff`` predicates inspect the
leading bytes (and, for ZIP containers, the member names) to classify the file.
"""
from __future__ import annotations

import logging
import zipfile
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional, Set, Tuple

from .textutil import clean_text

logger = logging.getLogger(__name__)

#: Text came from the file's own text layer (or a natively textual format).
NATIVE = "native"
#: Text came from OCR (a scanned page or an image).
OCR = "ocr"
#: Text came from the text layer *and* OCR of a large embedded image.
MIXED = "mixed"

ZIP_MAGIC = (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")
OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"


class UnsupportedFormat(Exception):
    """Raised when no registered extractor recognises a file."""


@dataclass
class ExtractedUnit:
    """One extracted unit: a page, slide, sheet, row or whole document.

    ``raw_text`` is captured *before* any cleanup, so the audit trail always
    records exactly what the extractor produced. ``text`` is what feeds chunking:
    Step 1B may replace it with a spelling-only correction while ``raw_text``
    stays untouched. ``confidences`` carries the per-word OCR confidences (0-100)
    when the unit came from OCR - that is what Step 1B gates on.
    """

    unit: str
    page: int
    source: str
    raw_text: str
    text: str
    confidences: Tuple[float, ...] = ()

    def audit_record(self, document: str) -> Dict[str, str]:
        """The ``output/audit_extraction.json`` record for this unit."""
        return {"document": document, "unit": self.unit,
                "source": self.source, "raw_text": self.raw_text}


def make_unit(unit: str, page: int, source: str, raw_text: str,
              confidences: Iterable[float] = ()) -> ExtractedUnit:
    """Build one unit, keeping ``raw_text`` and cleaning it into ``text``."""
    return ExtractedUnit(unit=unit, page=page, source=source,
                         raw_text=raw_text, text=clean_text(raw_text),
                         confidences=tuple(confidences or ()))


# ---------------------------------------------------------------------------
# Live page sink (the creator portal's "Live Extracted Text" panel)
# ---------------------------------------------------------------------------
#: An optional observer, set per build, that receives one page the moment the
#: extractor finishes it: ``sink(document, page_number, payload)``. It is a plain
#: module-level hook so no extractor signature changes and a build that never sets
#: it behaves exactly as before.
_PAGE_SINK: Optional[Callable[[str, int, Dict[str, object]], None]] = None


def set_page_sink(sink: Optional[Callable[[str, int, Dict[str, object]], None]]) -> None:
    """Install (or clear, with ``None``) the live per-page observer."""
    global _PAGE_SINK
    _PAGE_SINK = sink


def current_page_sink() -> Optional[Callable[[str, int, Dict[str, object]], None]]:
    """The observer installed for this build, or ``None``."""
    return _PAGE_SINK


def emit_page(document: str, page: int, payload: Dict[str, object]) -> None:
    """Report one finished page to the sink; a broken sink never fails a build."""
    sink = _PAGE_SINK
    if sink is None:
        return
    try:
        sink(document, page, payload)
    except Exception as exc:  # pragma: no cover - the panel must never break a build
        logger.debug("page sink failed for %s page %s: %s", document, page, exc)


@dataclass
class ExtractionResult:
    """The extraction of one document (a source file, or a ZIP entry)."""

    document: str
    format: str
    units: List[ExtractedUnit] = field(default_factory=list)

    @property
    def page_count(self) -> int:
        """Number of units (pages / slides / sheets); the DB's ``page_count``."""
        return len(self.units)

    def pages(self) -> List[Tuple[int, str]]:
        """``[(page_number, text)]`` with 1-based numbers, ready for chunking."""
        return [(unit.page, unit.text) for unit in self.units]

    def text(self) -> str:
        """Every unit's text joined with newlines."""
        return "\n".join(unit.text for unit in self.units)

    def has_text(self) -> bool:
        """True when at least one unit carries non-blank text."""
        return any(unit.text.strip() for unit in self.units)

    def audit_records(self) -> List[Dict[str, str]]:
        """One audit record per unit, tagged with this document's name."""
        return [unit.audit_record(self.document) for unit in self.units]


@dataclass(frozen=True)
class Extractor:
    """A pluggable format family.

    ``handler`` receives a path and returns one or more
    :class:`ExtractionResult` (ZIP returns one per supported member). ``sniff``
    optionally recognises the format from its content when the extension is
    unknown or missing.
    """

    name: str
    extensions: Tuple[str, ...]
    handler: Callable[[Path], List[ExtractionResult]]
    sniff: Optional[Callable[[Path], bool]] = None
    description: str = ""


_REGISTRY: "OrderedDict[str, Extractor]" = OrderedDict()
_EXTENSION_INDEX: Dict[str, Extractor] = {}


def register(extractor: Extractor) -> Extractor:
    """Register one extractor; the first registration order drives sniffing."""
    if extractor.name in _REGISTRY:
        raise ValueError(f"duplicate extractor name: {extractor.name}")
    for extension in extractor.extensions:
        key = extension.lower()
        if not key.startswith("."):
            raise ValueError(f"extension must start with '.': {extension!r}")
        if key in _EXTENSION_INDEX:
            raise ValueError(f"duplicate extension {key!r} for {extractor.name}")
    _REGISTRY[extractor.name] = extractor
    for extension in extractor.extensions:
        _EXTENSION_INDEX[extension.lower()] = extractor
    return extractor


def registered_extractors() -> List[Extractor]:
    """Every registered extractor, in registration (sniffing) order."""
    return list(_REGISTRY.values())


def supported_extensions() -> Set[str]:
    """Lower-case extensions with a leading dot, e.g. ``{'.pdf', '.docx', ...}``."""
    return set(_EXTENSION_INDEX)


def get_extractor(name: str) -> Optional[Extractor]:
    """Look one extractor up by its family name."""
    return _REGISTRY.get(name)


def read_head(path, size: int = 8192) -> bytes:
    """The leading bytes of a file (empty when it cannot be read)."""
    try:
        with open(path, "rb") as handle:
            return handle.read(size)
    except OSError:
        return b""


def looks_like_zip(path) -> bool:
    """True when the file starts with a ZIP local/central-directory signature."""
    return read_head(path, 4) in ZIP_MAGIC


def zip_entry_names(path) -> List[str]:
    """The member names of a ZIP container (empty when it is not a valid ZIP)."""
    try:
        with zipfile.ZipFile(path) as archive:
            return archive.namelist()
    except (zipfile.BadZipFile, OSError):
        return []


def _sniff_ok(sniff: Callable[[Path], bool], path: Path) -> bool:
    """Run a sniff predicate defensively: a broken file must not break routing."""
    try:
        return bool(sniff(path))
    except Exception as exc:  # pragma: no cover - defensive
        logger.debug(f"sniff for {path} failed: {exc}")
        return False


def detect_extractor(path) -> Optional[Extractor]:
    """Classify a file by extension first, then by content sniffing."""
    path = Path(path)
    extractor = _EXTENSION_INDEX.get(path.suffix.lower())
    if extractor is not None:
        return extractor
    for candidate in _REGISTRY.values():
        if candidate.sniff and _sniff_ok(candidate.sniff, path):
            return candidate
    return None
