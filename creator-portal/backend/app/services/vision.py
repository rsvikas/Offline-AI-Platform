"""Whether the OCR **vision reader** (VLM fallback) is really in play.

The portal must never claim a vision model is reading pages when it is off: the
status comes from the extractor's own configuration (``VlmConfig`` /
``vlm_available()``), not from a compiled-in assumption and not from scanning log
text. When it is off the answer is ``active: False`` and the UI says Tesseract /
local CPU spelling instead.

The value is cached for the process (the settings do not change mid-run) and can
be refreshed at the start of every job.
"""
from __future__ import annotations

import logging
import sys
import threading
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

_LOCK = threading.RLock()
_CACHE: Optional[Dict[str, Any]] = None

#: Engine names the frontend may print. ``tesseract`` is the honest default.
ENGINE_TESSERACT = "tesseract"
ENGINE_VLM = "vlm"

UNAVAILABLE = {
    "enabled": False,
    "available": False,
    "active": False,
    "engine": ENGINE_TESSERACT,
    "label": "Tesseract",
    "model": "",
    "source": "unavailable",
}


def _ocr_module(builder_module: Any = None) -> Optional[Any]:
    """The extractor's ``ocr`` module, from the builder or ``sys.modules``."""
    package = getattr(builder_module, "extractors", None) if builder_module else None
    module = getattr(package, "ocr", None) if package else None
    if module is not None:
        return module
    for name in ("extractors.ocr",):
        module = sys.modules.get(name)
        if module is not None:
            return module
    package = sys.modules.get("extractors")
    if package is not None:
        module = getattr(package, "ocr", None)
        if module is not None:
            return module
    return None


def _builder_module() -> Any:
    """Import the in-repo builder (cached) so its OCR config can be asked."""
    try:
        from app.workers import build_worker  # local import: no import cycle
        from app.config import settings
    except Exception:  # pragma: no cover - imported outside the app package
        return None
    try:
        return build_worker._load_builder_module(settings.builder_script)
    except Exception as exc:  # noqa: BLE001 - a broken builder must not break status
        logger.debug("Could not load the builder for the vision status: %s", exc)
        return None


def status(builder_module: Any = None, refresh: bool = False) -> Dict[str, Any]:
    """Report the vision-reader status (never raises, never guesses)."""
    global _CACHE
    with _LOCK:
        if _CACHE is not None and not refresh and builder_module is None:
            return dict(_CACHE)

    module = _ocr_module(builder_module) or _ocr_module(_builder_module())
    if module is None:
        result = dict(UNAVAILABLE)
    else:
        try:
            config = module.vlm_config()
            enabled = bool(getattr(config, "enabled", False))
            available = bool(module.vlm_available(config))
        except Exception as exc:  # noqa: BLE001 - report, never raise
            logger.debug("Could not read the VLM config: %s", exc)
            result = dict(UNAVAILABLE)
        else:
            active = enabled and available
            model = ""
            try:
                model = str(module.vlm_model_info(config).get("model_name") or "")
            except Exception:  # noqa: BLE001 - the name is cosmetic
                model = ""
            result = {
                "enabled": enabled,
                "available": available,
                "active": active,
                "engine": ENGINE_VLM if active else ENGINE_TESSERACT,
                "label": "VLM/AI OCR" if active else "Tesseract",
                "model": model if active else "",
                "source": "builder",
            }

    with _LOCK:
        _CACHE = dict(result)
    return dict(result)


def reset() -> None:
    """Forget the cached status (tests only)."""
    global _CACHE
    with _LOCK:
        _CACHE = None


def engine_for(source: Any, vlm_used: bool = False) -> str:
    """The engine label for one page, honouring the real vision status."""
    if vlm_used and status().get("active"):
        return "VLM/AI OCR"
    value = str(source or "").strip().lower()
    if value == "native":
        return "Native text"
    if value == "mixed":
        return "Tesseract + native"
    if value == "ocr":
        return "Tesseract"
    return ""
