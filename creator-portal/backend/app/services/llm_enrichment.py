"""Optional, local-only LLM enrichment for knowledge-pack generation.

This module is deliberately self-contained: it imports only the Python standard
library at module level and never imports anything from the ``app`` package, so
it can be loaded by path from the standalone tool
(``tools/knowledge_db/rebuild_pack.py``) exactly like ``synonym_miner.py`` and
``manifest_builder.py`` are.

Scope of this step
------------------
* :class:`EnrichmentConfig` - env/settings driven knobs, all optional.
* :class:`EnrichmentReport` - what one enrichment pass did (counts only).
* :class:`OffBackend` / :class:`LocalGGUFBackend` - a pluggable completion
  backend. Only a **local** GGUF model through ``llama_cpp`` is supported: no
  cloud endpoints, no API keys, no network calls, no model downloads and no
  filename guessing.
* :func:`filter_synonym_candidates` - verifies mined candidates against the
  evidence that produced them, in batches.

Grounding and review rules
--------------------------
Every candidate arrives from :mod:`app.services.synonym_miner` as a CANDIDATE
(``status="auto"``, ``needs_review=True``). The model may only decide whether
the evidence supports a candidate:

* it can never add, rename or rewrite a term or an expansion;
* a ``keep=False`` verdict **never deletes** the candidate - the entry is kept
  with ``status="auto"`` / ``needs_review=True`` and a ``llm`` block recording
  the verdict, so a creator still reviews it;
* approved / rejected entries are not sent to the model at all;
* every eligible candidate ends up with an ``llm`` block: a batch the model did
  not answer (malformed, partial, unparsable, suspicious mass drop, out of
  budget or past ``max_candidates``) is recorded as ``verdict="unverified"``
  instead of being left blank;
* output that is malformed, partial, unparsable, suspicious (mass drops) or
  unavailable only ever adds that advisory block - the candidates themselves
  stay exactly as the miner produced them.

The prompts contain no domain vocabulary: ids, terms, expansions, patterns and
evidence snippets are copied from the pack's own mined data at runtime, and the
system prompt is fixed, domain-neutral text.
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Protocol, Tuple

logger = logging.getLogger("llm_enrichment")

#: Enrichment statuses (see :class:`EnrichmentReport`).
STATUS_DISABLED = "disabled"
STATUS_OK = "ok"
STATUS_PARTIAL = "partial"
STATUS_UNCONFIGURED = "unconfigured"
STATUS_UNAVAILABLE = "unavailable"
STATUS_ERROR = "error"
STATUS_BUDGET_EXHAUSTED = "budget_exhausted"
STATUS_SUSPICIOUS_OUTPUT = "suspicious_output"
#: The model could not answer after every retry: the job is paused instead of
#: guessing (see :class:`EnrichmentBlockedError`).
STATUS_BLOCKED = "blocked"

#: Worst-wins ordering, so ``suspicious_output`` / ``blocked`` / ``error`` are
#: never overwritten by a later, happier batch.
_STATUS_RANK: Dict[str, int] = {
    STATUS_OK: 0,
    STATUS_PARTIAL: 1,
    STATUS_BUDGET_EXHAUSTED: 2,
    STATUS_ERROR: 3,
    STATUS_SUSPICIOUS_OUTPUT: 4,
    STATUS_BLOCKED: 5,
    STATUS_UNAVAILABLE: 6,
    STATUS_UNCONFIGURED: 6,
    STATUS_DISABLED: 6,
}

#: Context is deliberately bounded: a small quantized model is enough to verify
#: "does this snippet support this pair" and keeping it small keeps a CPU build
#: predictable.
MAX_CONTEXT_TOKENS = 2048

#: A small quantized model may spend a few hundred tokens on a reasoning preamble
#: before it emits the JSON object, so the cap has to leave room for that preamble
#: *and* the batch answer: 320 truncated multi-candidate batches mid-JSON.
DEFAULT_MAX_TOKENS = 768
MAX_COMPLETION_TOKENS = 768
PROMPT_CHAR_BUDGET = 5000
PROMPT_OVERHEAD_CHARS = 600
SNIPPET_CHARS = 160
MAX_SNIPPETS_PER_CANDIDATE = 2
MAX_JSON_CHARS = 16000
REASON_CHARS = 240

#: Verdict recorded for a candidate the model never answered (see
#: :func:`filter_synonym_candidates`). Like the other verdicts it is advisory:
#: the entry keeps ``status="auto"`` / ``needs_review=True``, is still reviewed
#: by hand, and is never removed.
UNVERIFIED_VERDICT = "unverified"
UNVERIFIED_REASON = "GGUF did not return a verdict"

#: How many times one request is sent before the job is paused for a human
#: decision. Attempts 2 and 3 append :data:`RETRY_JSON_SUFFIX` (see
#: :func:`_call_with_retries`).
MAX_LLM_ATTEMPTS = 3

#: Appended to the prompt on attempts 2 and 3.
RETRY_JSON_SUFFIX = "Return JSON only, no extra text."

#: The *structural* verdict: a snippet that is only ``A / B`` or ``A: B`` with no
#: sentence around it is a label and its value (or two words a table happens to
#: place side by side), never proof that the two are interchangeable. No model
#: call is spent on it. The backend/model labels match the documented local
#: convention so the audit trail stays complete.
STRUCTURAL_BACKEND = "local"
STRUCTURAL_MODEL = "enrichment.gguf"
STRUCTURAL_DROP_REASON = "slash alone is not proof"

#: Pause messages surfaced through the job's ``error`` field. The job stops with
#: these instead of guessing: a creator can retry or edit manually in Review.
BLOCKED_CANDIDATES_MESSAGE = "LLM failed to check candidates, press Retry."
BLOCKED_PERSONA_MESSAGE = "Could not infer persona, press Retry or edit manually in Review."
BLOCKED_BODY_TERMS_MESSAGE = "LLM failed to check body terms, press Retry."
LLM_LOAD_FAILED_MESSAGE = "Cannot load LLM in CPU RAM, cannot continue."


class EnrichmentBlockedError(RuntimeError):
    """Raised when the model cannot answer after :data:`MAX_LLM_ATTEMPTS` attempts.

    Nothing is guessed and nothing is marked ``unverified``: the caller pauses the
    job with :attr:`message` and persists what is needed to retry *only* the work
    that failed.

    Attributes:
        message: the pause message shown to the creator.
        failed_batches: one entry per batch that failed, each
            ``{"batch": int, "ids": [...], "candidates": [...], "reasons": [...]}``.
        verdicts: the ``{candidate id: llm block}`` already obtained from the
            batches that *did* answer, so a retry does not have to ask again.
        persona_failed: ``True`` when the role/subject inference is what failed.
        body_terms: the ``{title: [term, ...]}`` entries that could not be checked.
    """

    def __init__(
        self,
        message: str,
        failed_batches: Optional[List[Dict[str, Any]]] = None,
        verdicts: Optional[Dict[str, Dict[str, Any]]] = None,
        persona_failed: bool = False,
        body_terms: Optional[Dict[str, List[str]]] = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.failed_batches = list(failed_batches or ())
        self.verdicts = dict(verdicts or {})
        self.persona_failed = bool(persona_failed)
        self.body_terms = dict(body_terms or {})

#: Fixed, domain-neutral system prompt (see the module docstring).
SYSTEM_PROMPT = (
    "You are a strict verifier for a document pack. For each candidate you receive an id, "
    "a term, an expansion and the evidence snippets that produced it. Decide only whether "
    "the evidence supports the pair. You may NOT add, rename or rewrite anything. "
    "Answer with JSON only."
)

#: Output contract shown to the model. The echoed ``term`` / ``expands_to`` are
#: verified against the candidate before a verdict is accepted, which keeps the
#: mapping exact even when a small model reorders or repeats items.
RESULT_SCHEMA_HINT = (
    'Return JSON only, exactly like: {"results": [{"id": "<candidate id>", "keep": true, '
    '"reason": "<short reason quoting the evidence>", "term": "<term as shown>", '
    '"expands_to": "<expansion as shown>"}]}. Omit a candidate when the evidence is not enough.'
)

_TRUE_VALUES = frozenset({"1", "true", "yes", "y", "on", "enable", "enabled"})
_FALSE_VALUES = frozenset({"0", "false", "no", "n", "off", "disable", "disabled", ""})


# ---------------------------------------------------------------------------
# Small, defensive value coercion (settings may be an object, a dict or None)
# ---------------------------------------------------------------------------
def _as_bool(value: Any, default: bool = False) -> bool:
    """Return ``value`` as a boolean, falling back to ``default``.

    ``bool("false")`` is ``True`` in Python, so string values are matched
    against explicit true/false spellings instead of being coerced blindly.
    """
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    if isinstance(value, (int, float)):
        return value != 0
    text = str(value).strip().lower()
    if text in _TRUE_VALUES:
        return True
    if text in _FALSE_VALUES:
        return False
    return default


def _as_int(value: Any, default: int = 0) -> int:
    """Return ``value`` as an integer, falling back to ``default``."""
    if value is None:
        return default
    try:
        return int(str(value).strip()) if isinstance(value, str) else int(value)
    except (TypeError, ValueError):
        return default


def _as_float(value: Any, default: float = 0.0) -> float:
    """Return ``value`` as a float, falling back to ``default``."""
    if value is None:
        return default
    try:
        return float(str(value).strip()) if isinstance(value, str) else float(value)
    except (TypeError, ValueError):
        return default


def _as_str(value: Any, default: str = "") -> str:
    """Return ``value`` as a stripped string, or ``default`` when blank."""
    if value is None:
        return default
    text = str(value).strip()
    return text or default


def _as_path(value: Any) -> Optional[Path]:
    """Return ``value`` as a :class:`Path`, or ``None`` when unset/blank."""
    if value is None:
        return None
    if isinstance(value, Path):
        return value
    text = str(value).strip()
    if not text:
        return None
    try:
        return Path(text).expanduser()
    except (OSError, ValueError):  # pragma: no cover - Path() rarely raises
        return None


def _safe_get(container: Any, key: str) -> Any:
    """Read ``key`` from a dict, an object or ``None`` without ever raising."""
    if container is None:
        return None
    if isinstance(container, dict):
        try:
            return container.get(key)
        except Exception:  # noqa: BLE001 - a broken mapping must not break a build
            return None
    try:
        return getattr(container, key, None)
    except Exception:  # noqa: BLE001 - a raising property must not break a build
        return None


def _settings_value(settings: Any, key: str) -> Any:
    """Read ``key`` from a settings object or mapping, or ``None``."""
    return _safe_get(settings, key)



def _get_setting(settings: Any, env_name: str, attr_name: str, default: Any = None) -> Any:
    """Resolve one knob: settings attribute -> settings key -> env var -> default.

    ``settings`` may be an object (``app.config.Settings``), a plain ``dict``
    (e.g. ``{"ENABLE_LLM_ENRICHMENT": "false"}``) or ``None``. ``None`` values
    fall through to the environment variable and then to ``default``.
    """
    value = _settings_value(settings, attr_name)
    if value is None:
        value = _settings_value(settings, env_name)
    if value is None:
        value = os.environ.get(env_name)
    return default if value is None else value


# ---------------------------------------------------------------------------
# Model path resolution - never relative to the current working directory
# ---------------------------------------------------------------------------
def _backend_dir() -> Path:
    """Return ``creator-portal/backend`` (the folder holding ``models/``)."""
    return Path(__file__).resolve().parent.parent.parent


def _default_model_path() -> Path:
    """Return the conventional local model location.

    ``<backend>/models/enrichment.gguf`` - a convention only. Nothing is ever
    downloaded, and the file name is never guessed from the pack.
    """
    backend_dir = Path(__file__).resolve().parent.parent.parent
    return backend_dir / "models" / "enrichment.gguf"


def _resolve_model_path(model_path: Any) -> Path:
    """Resolve ``model_path`` against the backend folder, never the CWD."""
    if model_path is None:
        return _default_model_path()
    if isinstance(model_path, str) and not model_path.strip():
        return _default_model_path()
    path = Path(model_path).expanduser()
    if not path.is_absolute():
        path = _backend_dir() / path
    return path


# ---------------------------------------------------------------------------
# Backend protocol
# ---------------------------------------------------------------------------
@dataclass
class Completion:
    """One backend reply: ``ok`` plus text, or a status and a redacted error."""

    status: str = STATUS_OK
    text: str = ""
    error: str = ""


class Backend(Protocol):
    """Minimal completion interface the enrichment pipeline needs."""

    label: str
    model: str

    def complete(self, system: str, user: str, max_tokens: int) -> Completion:
        """Return one completion for ``system`` + ``user`` (bounded tokens)."""


class OffBackend:
    """Backend used when enrichment is switched off; never loads anything."""

    label = "off"
    model = ""

    def complete(self, system: str, user: str, max_tokens: int) -> Completion:
        """Return a ``disabled`` completion without doing any work."""
        return Completion(status=STATUS_DISABLED, error="enrichment backend is off")


class LocalGGUFBackend:
    """Local CPU backend backed by a quantized GGUF model through llama.cpp.

    One instance is cached per ``(model path, context tokens, threads)`` so
    concurrent job builds share a single loaded model instead of duplicating its
    memory. Loading is lazy and failure is never fatal: a missing file, a missing
    ``llama_cpp`` install or a broken model only logs one ``WARNING`` and makes
    the backend unavailable.

    ``budget_seconds`` is enforced by :func:`filter_synonym_candidates` between
    batches (a blocking llama.cpp call cannot be interrupted safely).
    """

    label = "local"

    _instances: Dict[Tuple[str, int, int], "LocalGGUFBackend"] = {}
    _unavailable: Dict[Tuple[str, int, int], str] = {}
    _warned: set = set()
    _lock = threading.Lock()

    def __init__(self, model_path: Path, context_tokens: int, threads: int) -> None:
        self.model_path = Path(model_path)
        self.context_tokens = max(
            1, min(_as_int(context_tokens, MAX_CONTEXT_TOKENS), MAX_CONTEXT_TOKENS)
        )
        self.threads = _as_int(threads, 0)
        if self.threads <= 0:
            self.threads = max(1, (os.cpu_count() or 1) - 1)
        self.model = self.model_path.name
        self.prompt_char_budget = PROMPT_CHAR_BUDGET
        self.unavailable_reason = ""
        self._llama: Any = None

    # -- construction ------------------------------------------------------
    @classmethod
    def get_instance(
        cls,
        model_path: Path,
        context_tokens: int,
        threads: int,
    ) -> Optional["LocalGGUFBackend"]:
        """Return the cached backend, or ``None`` when it cannot be loaded."""
        resolved = Path(model_path)
        key = (str(resolved), _as_int(context_tokens, MAX_CONTEXT_TOKENS), _as_int(threads, 0))
        with cls._lock:
            existing = cls._instances.get(key)
            if existing is not None:
                return existing
            if key in cls._unavailable:
                return None
            candidate = cls(resolved, context_tokens, threads)
            if not candidate._load():
                cls._unavailable[key] = candidate.unavailable_reason
                if key not in cls._warned:
                    cls._warned.add(key)
                    logger.warning(
                        "Local LLM enrichment unavailable (%s); candidates stay unchanged.",
                        candidate.unavailable_reason,
                    )
                return None
            cls._instances[key] = candidate
            return candidate

    @classmethod
    def _reset_instances_for_tests(cls) -> None:
        """Drop every cached model (tests only; closes handles when possible)."""
        with cls._lock:
            for instance in cls._instances.values():
                instance._close()
            cls._instances.clear()
            cls._unavailable.clear()
            cls._warned.clear()

    def _close(self) -> None:
        """Release the llama.cpp handle, ignoring a broken close."""
        handle = self._llama
        self._llama = None
        closer = getattr(handle, "close", None)
        if callable(closer):
            try:
                closer()
            except Exception:  # noqa: BLE001 - cleanup is best effort
                pass

    def _load(self) -> bool:
        """Load the model once; return ``False`` (with a reason) on any failure."""
        if not self.model_path.is_file():
            self.unavailable_reason = f"model file not found: {self.model_path}"
            return False
        try:
            import llama_cpp  # noqa: WPS433 - optional dependency, imported lazily
        except Exception as exc:  # noqa: BLE001 - llama_cpp is optional
            self.unavailable_reason = f"llama_cpp is not installed ({exc})"
            return False
        try:
            self._llama = llama_cpp.Llama(
                model_path=str(self.model_path),
                n_ctx=self.context_tokens,
                n_threads=self.threads,
                n_batch=256,
                # CPU only: no GPU offload is ever requested, so the same
                # quantized model gives the same verdicts on every machine.
                n_gpu_layers=0,
                seed=0,
                verbose=False,
            )
        except Exception as exc:  # noqa: BLE001 - a bad model must not fail a build
            self._llama = None
            self.unavailable_reason = f"could not load model ({exc})"
            return False
        return True

    # -- generation --------------------------------------------------------
    def complete(self, system: str, user: str, max_tokens: int) -> Completion:
        """Run one deterministic, bounded completion on the local model."""
        if self._llama is None:
            return Completion(status=STATUS_UNAVAILABLE, error="model is not loaded")
        cap = max(1, min(_as_int(max_tokens, DEFAULT_MAX_TOKENS), MAX_COMPLETION_TOKENS))
        prompt = _truncate(str(user or ""), self.prompt_char_budget)
        try:
            if hasattr(self._llama, "create_chat_completion"):
                response = self._llama.create_chat_completion(
                    messages=[
                        {"role": "system", "content": str(system or "")},
                        {"role": "user", "content": prompt},
                    ],
                    temperature=0.0,
                    top_p=1.0,
                    max_tokens=cap,
                )
            else:  # pragma: no cover - very old llama-cpp-python builds
                response = self._llama(
                    f"{system}\n\n{prompt}\n",
                    temperature=0.0,
                    top_p=1.0,
                    max_tokens=cap,
                )
        except Exception as exc:  # noqa: BLE001 - fall back instead of failing
            return Completion(status=STATUS_ERROR, error=_short_error(exc))
        text = _completion_text(response)
        if not text:
            return Completion(status=STATUS_ERROR, error="empty completion")
        return Completion(status=STATUS_OK, text=text)


# ---------------------------------------------------------------------------
# Configuration and report
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class EnrichmentConfig:
    """Knobs for one enrichment pass (all optional, all local-only)."""

    enabled: bool = True
    backend: str = "local"
    model_path: Optional[Path] = None
    context_tokens: int = 2048
    threads: int = 0
    batch_size: int = 4
    max_tokens: int = 768
    prompt_char_budget: int = 5000
    #: No candidate is left unchecked because of a cap: the model is mandatory, so
    #: the portal waits for it instead of silently dropping work.
    max_candidates: int = 100000
    sample_chunks: int = 6
    max_drop_ratio: float = 0.5
    #: Effectively "no budget": the portal waits for the model to finish rather
    #: than leaving candidates unverified. Set a smaller value only for a
    #: deliberately time-boxed run.
    budget_seconds: int = 86400
    quality_check_enabled: bool = True
    quality_sample_pages: int = 10

    @classmethod
    def from_settings(cls, settings: Any = None) -> "EnrichmentConfig":
        """Build a config from a settings object/mapping plus environment vars.

        ``settings`` may be ``app.config.Settings`` (attribute names below), a
        plain ``dict`` keyed by the environment names, or ``None`` (env only).
        """
        defaults = cls()
        return cls(
            enabled=_as_bool(
                _get_setting(settings, "ENABLE_LLM_ENRICHMENT", "enabled", defaults.enabled),
                defaults.enabled,
            ),
            backend=_as_str(
                _get_setting(settings, "LLM_ENRICHMENT_BACKEND", "backend", defaults.backend),
                defaults.backend,
            ),
            model_path=_as_path(
                _get_setting(settings, "LLM_MODEL_PATH", "model_path", defaults.model_path)
            ),
            context_tokens=_as_int(
                _get_setting(settings, "LLM_CONTEXT_TOKENS", "context_tokens", defaults.context_tokens),
                defaults.context_tokens,
            ),
            threads=_as_int(
                _get_setting(settings, "LLM_THREADS", "threads", defaults.threads),
                defaults.threads,
            ),
            batch_size=_as_int(
                _get_setting(settings, "LLM_BATCH_SIZE", "batch_size", defaults.batch_size),
                defaults.batch_size,
            ),
            max_tokens=_as_int(
                _get_setting(settings, "LLM_MAX_TOKENS", "max_tokens", defaults.max_tokens),
                defaults.max_tokens,
            ),
            prompt_char_budget=_as_int(
                _get_setting(
                    settings,
                    "LLM_PROMPT_CHAR_BUDGET",
                    "prompt_char_budget",
                    defaults.prompt_char_budget,
                ),
                defaults.prompt_char_budget,
            ),
            max_candidates=_as_int(
                _get_setting(settings, "LLM_MAX_CANDIDATES", "max_candidates", defaults.max_candidates),
                defaults.max_candidates,
            ),
            sample_chunks=_as_int(
                _get_setting(settings, "LLM_SAMPLE_CHUNKS", "sample_chunks", defaults.sample_chunks),
                defaults.sample_chunks,
            ),
            max_drop_ratio=_as_float(
                _get_setting(settings, "LLM_MAX_DROP_RATIO", "max_drop_ratio", defaults.max_drop_ratio),
                defaults.max_drop_ratio,
            ),
            budget_seconds=_as_int(
                _get_setting(settings, "LLM_BUDGET_SECONDS", "budget_seconds", defaults.budget_seconds),
                defaults.budget_seconds,
            ),
            quality_check_enabled=_as_bool(
                _get_setting(
                    settings,
                    "LLM_QUALITY_CHECK_ENABLED",
                    "quality_check_enabled",
                    defaults.quality_check_enabled,
                ),
                defaults.quality_check_enabled,
            ),
            quality_sample_pages=_as_int(
                _get_setting(
                    settings,
                    "LLM_QUALITY_SAMPLE_PAGES",
                    "quality_sample_pages",
                    defaults.quality_sample_pages,
                ),
                defaults.quality_sample_pages,
            ),
        )


@dataclass
class EnrichmentReport:
    """What one enrichment pass did - counts and notes only, no secrets."""

    enabled: bool = False
    status: str = STATUS_DISABLED
    backend: str = ""
    model: str = ""
    batches: int = 0
    candidates_considered: int = 0
    kept: int = 0
    dropped: List[Dict[str, str]] = field(default_factory=list)
    unparsed_batches: int = 0
    persona_applied: bool = False
    rules_applied: bool = False
    #: Quality block from :func:`assess_text_quality` when it ran, else ``None``.
    quality: Optional[Dict[str, Any]] = None
    notes: List[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Text helpers
# ---------------------------------------------------------------------------
def _normalize_text(text: Any) -> str:
    """Lowercase, strip non ``[a-z0-9 ]`` characters and collapse whitespace."""
    if text is None:
        return ""
    if not isinstance(text, str):
        text = str(text)
    lower = text.lower()
    step2 = re.sub(r"[^a-z0-9\s]", " ", lower)
    step3 = re.sub(r"\s+", " ", step2)
    return step3.strip()


#: The regular English inflectional endings stripped by :func:`_stem`. This is a
#: *rule*, not a word list: nothing here names a subject, a role or a domain, so
#: plural/variant forms of the pack's own words still match.
_STEM_SUFFIXES = (("ies", "y"), ("es", ""), ("s", ""))


def _stem(token: Any) -> str:
    """Return a token's generic stem so plurals and simple variants match.

    Only the regular endings in :data:`_STEM_SUFFIXES` are considered, the result
    is never shorter than three characters and a doubled ``s`` is left alone, so
    the rule stays predictable for both sides of a comparison.
    """
    text = _as_str(token, "").lower()
    if len(text) <= 3 or text.endswith("ss"):
        return text
    for suffix, replacement in _STEM_SUFFIXES:
        if text.endswith(suffix) and len(text) - len(suffix) >= 3:
            return text[: -len(suffix)] + replacement
    return text


def _one_line(text: Any, limit: int) -> str:
    """Collapse whitespace and truncate to ``limit`` characters."""
    cleaned = re.sub(r"\s+", " ", str(text or "")).strip()
    return cleaned[:limit]


def _truncate(text: str, limit: int) -> str:
    """Truncate ``text`` to ``limit`` characters (``<= 0`` keeps everything)."""
    if limit is None:
        return text
    cap = _as_int(limit, 0)
    if cap <= 0:
        return text
    return text[:cap]


def _short_error(exc: BaseException) -> str:
    """Return a one-line, bounded description of ``exc``."""
    return _one_line(f"{type(exc).__name__}: {exc}", REASON_CHARS)


def _completion_text(response: Any) -> str:
    """Extract generated text from a llama.cpp chat/completion response."""
    if isinstance(response, str):
        return response.strip()
    if not isinstance(response, dict):
        return ""
    choices = response.get("choices")
    if not isinstance(choices, list) or not choices:
        return ""
    first = choices[0]
    if not isinstance(first, dict):
        return ""
    message = first.get("message")
    if isinstance(message, dict):
        content = message.get("content")
        if isinstance(content, str):
            return content.strip()
    text = first.get("text")
    return text.strip() if isinstance(text, str) else ""


def _candidate_id(candidate: Any) -> str:
    """Return the candidate's stable id (``""`` when absent)."""
    value = candidate.get("id") if isinstance(candidate, dict) else getattr(candidate, "id", None)
    return "" if value is None else str(value)


def _candidate_term(candidate: Any) -> str:
    """Return the candidate's term (``""`` when absent)."""
    value = candidate.get("term") if isinstance(candidate, dict) else getattr(candidate, "term", None)
    return "" if value is None else str(value)


def _shown_expansion(candidate: Any) -> str:
    """Return the single expansion shown to the model (first list entry)."""
    value = (
        candidate.get("expands_to")
        if isinstance(candidate, dict)
        else getattr(candidate, "expands_to", None)
    )
    if isinstance(value, list) and len(value) > 0:
        first = value[0]
        return "" if first is None else str(first)
    return ""


def _candidate_pattern(candidate: Any) -> str:
    """Return the candidate's detector label (``""`` when absent)."""
    value = (
        candidate.get("pattern") if isinstance(candidate, dict) else getattr(candidate, "pattern", None)
    )
    return "" if value is None else str(value)


def _is_eligible(candidate: Any) -> bool:
    """True for auto candidates a creator has not reviewed yet."""
    if not isinstance(candidate, dict):
        return False
    if not _candidate_id(candidate):
        return False
    status = _as_str(candidate.get("status"), "auto").lower()
    if status != "auto":
        return False
    return candidate.get("needs_review") is not False


def _evidence_snippets(candidate: Any, sample_chunks: List[dict], limit: int) -> List[str]:
    """Return up to ``limit`` short evidence snippets for ``candidate``."""
    snippets: List[str] = []
    evidence = (
        candidate.get("evidence")
        if isinstance(candidate, dict)
        else getattr(candidate, "evidence", None)
    )
    if isinstance(evidence, (list, tuple)):
        for item in evidence:
            text = item.get("snippet") if isinstance(item, dict) else None
            if text:
                snippets.append(_one_line(text, SNIPPET_CHARS))
            if len(snippets) >= limit:
                return snippets
    for chunk in sample_chunks:
        content = chunk.get("content") if isinstance(chunk, dict) else None
        if content:
            snippets.append(_one_line(content, SNIPPET_CHARS))
        if len(snippets) >= limit:
            break
    return snippets[:limit]


def _candidate_block(candidate: dict, sample_chunks: List[dict]) -> str:
    """Render one candidate as a compact, evidence-only prompt block."""
    lines = [
        f"CANDIDATE {_candidate_id(candidate)}",
        f"term: {_candidate_term(candidate)}",
        f"expands_to: {_shown_expansion(candidate)}",
        f"pattern: {_candidate_pattern(candidate)}",
    ]
    for snippet in _evidence_snippets(candidate, sample_chunks, MAX_SNIPPETS_PER_CANDIDATE):
        lines.append(f"evidence: {snippet}")
    return "\n".join(lines) + "\n"


def _build_user_prompt(blocks: List[str]) -> str:
    """Compose the user message for one batch of candidate blocks."""
    return RESULT_SCHEMA_HINT + "\n\n" + "\n".join(blocks)


def _extract_sample_chunks(mined: Any) -> List[dict]:
    """Return ``mined``'s sample chunks defensively (``None``/dict/list/object)."""
    if mined is None:
        return []
    if isinstance(mined, (list, tuple)):
        return [dict(item) for item in mined if isinstance(item, dict)]
    value: Any = None
    try:
        if isinstance(mined, dict):
            value = mined.get("sample_chunks")
        else:
            value = getattr(mined, "sample_chunks", None)
            if value is None:
                getter = getattr(mined, "get", None)
                if callable(getter):
                    value = getter("sample_chunks")
    except Exception:  # noqa: BLE001 - a broken container must not break a build
        return []
    if not isinstance(value, (list, tuple)):
        return []
    return [dict(item) for item in value if isinstance(item, dict)]


# ---------------------------------------------------------------------------
# Response parsing
# ---------------------------------------------------------------------------
def _balanced_object(text: str, start: int) -> Optional[str]:
    """Return the balanced ``{...}`` slice starting at ``start``, or ``None``."""
    depth = 0
    in_string = False
    escaped = False
    for index in range(start, len(text)):
        char = text[index]
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return text[start : index + 1]
    return None


def _extract_json_object(text: Any) -> Optional[dict]:
    """Return the first JSON object in ``text``, or ``None`` when there is none.

    A strict ``json.loads`` is tried first; a small model often wraps its answer
    in prose or code fences, so the first balanced ``{...}`` is tried next.
    """
    if text is None:
        return None
    raw = str(text)
    if not raw.strip():
        return None
    if len(raw) > MAX_JSON_CHARS:
        raw = raw[:MAX_JSON_CHARS]
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        parsed = None
    if isinstance(parsed, dict):
        return parsed
    start = raw.find("{")
    while start != -1:
        candidate = _balanced_object(raw, start)
        if candidate is not None:
            try:
                parsed = json.loads(candidate)
            except (TypeError, ValueError):
                parsed = None
            if isinstance(parsed, dict):
                return parsed
        start = raw.find("{", start + 1)
    return None


def _call_with_retries(
    chosen: Any,
    system: str,
    prompt: str,
    max_tokens: int,
    validate: Any,
) -> Tuple[Any, int, List[str]]:
    """Send one request until ``validate`` accepts the answer, or attempts run out.

    Up to :data:`MAX_LLM_ATTEMPTS` attempts are made. Attempts 2 and 3 append
    :data:`RETRY_JSON_SUFFIX` to the prompt, and the first balanced ``{...}``
    object is extracted even when the model wraps it in prose (a small model
    often does). ``validate`` is called with the parsed object and returns
    ``(accepted_payload, reasons)``; returning ``(None, ...)`` retries.

    Returns ``(accepted, attempts, reasons)``; ``accepted`` is ``None`` when every
    attempt was refused, and ``reasons`` then explains the last refusal.
    """
    reasons: List[str] = ["no_attempt"]
    for attempt in range(1, max(1, _as_int(MAX_LLM_ATTEMPTS, 3)) + 1):
        text = prompt if attempt == 1 else f"{prompt}\n{RETRY_JSON_SUFFIX}"
        try:
            completion = chosen.complete(system, text, max_tokens)
        except Exception as exc:  # noqa: BLE001 - retried, then reported
            reasons = ["backend_error:" + _short_error(exc)]
            continue
        if completion.status != STATUS_OK:
            reasons = ["completion_" + _as_str(completion.status, "error")]
            continue
        parsed = _extract_json_object(completion.text)
        if not isinstance(parsed, dict):
            reasons = ["no_json"]
            continue
        accepted, why = validate(parsed)
        if accepted is not None:
            return accepted, attempt, []
        reasons = list(why or ["rejected"])
    return None, max(1, _as_int(MAX_LLM_ATTEMPTS, 3)), reasons


def _parse_verdicts(parsed: Any, batch: Any) -> Dict[str, Dict[str, Any]]:
    """Map exact candidate ids to validated verdicts (invalid items ignored).

    A verdict is accepted only when the item carries the candidate's id, a
    strictly boolean ``keep``, a string ``reason`` (non-empty for a drop) and
    echoed ``term`` / ``expands_to`` that normalise to the candidate's own
    values. Unknown ids, id/pair mismatches and duplicate valid ids (first one
    wins) are ignored; an invalid item never blocks a later valid item.
    """
    candidates: List[Any] = []
    for item in batch or ():
        candidates.append(item[0] if isinstance(item, tuple) and item else item)
    by_id: Dict[str, Any] = {}
    for candidate in candidates:
        cid = _candidate_id(candidate)
        if cid and cid not in by_id:
            by_id[cid] = candidate

    payload = _extract_json_object(parsed) if isinstance(parsed, str) else parsed
    if not isinstance(payload, dict):
        return {}
    results = payload.get("results")
    if not isinstance(results, list):
        return {}

    verdicts: Dict[str, Dict[str, Any]] = {}
    for item in results:
        if not isinstance(item, dict):
            continue
        cid = item.get("id")
        if not isinstance(cid, str) or cid not in by_id:
            continue
        if cid in verdicts:
            continue
        keep = item.get("keep")
        if not isinstance(keep, bool):
            continue
        reason = item.get("reason")
        if not isinstance(reason, str):
            continue
        if keep is False and not reason.strip():
            continue
        term = item.get("term")
        expansion = item.get("expands_to")
        if not isinstance(term, str) or not isinstance(expansion, str):
            continue
        candidate = by_id[cid]
        if _normalize_text(term) != _normalize_text(_candidate_term(candidate)):
            continue
        if _normalize_text(expansion) != _normalize_text(_shown_expansion(candidate)):
            continue
        verdicts[cid] = {"keep": keep, "reason": _one_line(reason, REASON_CHARS)}
    return verdicts


# ---------------------------------------------------------------------------
# Batching and budget
# ---------------------------------------------------------------------------
def _pack_batches(
    blocks: List[Tuple[dict, str]], config: EnrichmentConfig
) -> List[List[Tuple[dict, str]]]:
    """Pack candidate blocks into batches bounded by count and prompt chars."""
    budget = max(
        400,
        _as_int(config.prompt_char_budget, PROMPT_CHAR_BUDGET) - PROMPT_OVERHEAD_CHARS,
    )
    size = max(1, _as_int(config.batch_size, 24))
    batches: List[List[Tuple[dict, str]]] = []
    current: List[Tuple[dict, str]] = []
    current_chars = 0
    for candidate, block in blocks:
        if len(block) > budget:
            if current:
                batches.append(current)
                current = []
                current_chars = 0
            batches.append([(candidate, block[:budget])])
            continue
        if current and (len(current) >= size or current_chars + len(block) > budget):
            batches.append(current)
            current = []
            current_chars = 0
        current.append((candidate, block))
        current_chars += len(block)
    if current:
        batches.append(current)
    return batches


def _budget_spent(start: float, budget_seconds: Any) -> bool:
    """True when ``budget_seconds`` is positive and has elapsed since ``start``."""
    budget = _as_float(budget_seconds, 0.0)
    if budget <= 0:
        return False
    return (time.monotonic() - start) > budget


def _raise_status(report: EnrichmentReport, status: str) -> None:
    """Escalate ``report.status`` to ``status`` when it is worse."""
    if _STATUS_RANK.get(status, 0) > _STATUS_RANK.get(report.status, 0):
        report.status = status


# ---------------------------------------------------------------------------
# Backend selection
# ---------------------------------------------------------------------------
def _build_backend(config: EnrichmentConfig) -> Optional[Backend]:
    """Return the local backend for ``config``, or ``None`` when unavailable."""
    if not config.enabled:
        return None
    name = _as_str(config.backend, "local").lower()
    if name in {"off", "none", "disabled"}:
        return None
    if name not in {"local", "auto"}:
        logger.warning(
            "Unsupported LLM enrichment backend %r; only a local GGUF model is supported.",
            config.backend,
        )
        return None
    backend = LocalGGUFBackend.get_instance(
        _resolve_model_path(config.model_path),
        config.context_tokens,
        config.threads,
    )
    if backend is None:
        return None
    budget = _as_int(config.prompt_char_budget, PROMPT_CHAR_BUDGET)
    if budget > 0:
        backend.prompt_char_budget = budget
    return backend


def _copy_candidates(candidates: Any) -> List[Any]:
    """Return a new list with shallow copies of every candidate dict."""
    copies: List[Any] = []
    for item in candidates or ():
        copies.append(dict(item) if isinstance(item, dict) else item)
    return copies


#: A snippet that is only two operands joined by ``/`` or ``:`` - no sentence
#: around it. Both operands are single tokens, so a real sentence never matches.
_BARE_PAIR_RE = re.compile(r"^[^\s/:]{1,80}\s*[/:]\s*[^\s/:]{1,80}$")

#: Words that turn ``A / B`` into a real definition. When one of them is present
#: the snippet is no longer a bare pair, so the model - not this structural rule -
#: decides (generic cue words only; no domain vocabulary).
PAIR_CUE_PHRASES = (
    "means",
    "also called",
    "aka",
    "known as",
    "stands for",
    "abbreviation",
    "(",
    "is a",
    "refers to",
    "means:",
)


def _has_pair_cue(snippet: str) -> bool:
    """True when ``snippet`` states a definition instead of joining two words."""
    lowered = (snippet or "").lower()
    return any(cue in lowered for cue in PAIR_CUE_PHRASES)


def _bare_pair_only(candidate: Any) -> bool:
    """True when every evidence snippet of ``candidate`` is a bare ``A / B`` pair.

    A pair with no sentence context and no defining cue word is a label and its
    value (or two words a table happens to place side by side), which is not proof
    that the two are interchangeable - so it is dropped structurally, without a
    model call. ``slash alone is not proof`` is the recorded reason.
    """
    evidence = (
        candidate.get("evidence") if isinstance(candidate, dict) else getattr(candidate, "evidence", None)
    )
    if not isinstance(evidence, (list, tuple)) or not evidence:
        return False
    snippets: List[str] = []
    for item in evidence:
        text = item.get("snippet") if isinstance(item, dict) else None
        if text:
            snippets.append(_one_line(text, SNIPPET_CHARS))
    if not snippets:
        return False
    return all(
        _BARE_PAIR_RE.match(snippet) and not _has_pair_cue(snippet) for snippet in snippets
    )


# ---------------------------------------------------------------------------
# Mandatory model readiness (loaded once, shared by every job)
# ---------------------------------------------------------------------------
_local_backend: Optional[Any] = None
_local_backend_error: str = ""
_local_backend_checked = False


def load_local_backend(
    config: Optional[EnrichmentConfig] = None,
) -> Tuple[Optional[Any], str]:
    """Load the local GGUF backend once; return ``(backend, error)``.

    The backend is a process-wide singleton held in CPU RAM: the portal loads it at
    startup and every job shares that one instance, so the 2.5 GB model is never
    loaded twice. ``LocalGGUFBackend`` keeps its own per-(path, context, threads)
    cache, so repeated calls return the same object.

    When enrichment is disabled (tests only - see ``tests/conftest.py``) nothing is
    loaded and no error is reported, so the suite never blocks. A missing model
    file, a missing ``llama_cpp`` or a failed load reports
    ``LLM_LOAD_FAILED_MESSAGE``, which is what the portal surfaces and blocks on.
    """
    global _local_backend, _local_backend_error, _local_backend_checked
    config = config or EnrichmentConfig()
    if not config.enabled:
        # Tests only: no model, no error, no blocked build.
        return None, ""
    if _local_backend_checked:
        return _local_backend, _local_backend_error
    _local_backend = _build_backend(config)
    if _local_backend is None:
        _local_backend_error = LLM_LOAD_FAILED_MESSAGE
        logger.error(
            "%s (model=%s)", LLM_LOAD_FAILED_MESSAGE, _resolve_model_path(config.model_path)
        )
    _local_backend_checked = True
    return _local_backend, _local_backend_error


def reset_local_backend() -> None:
    """Forget the cached readiness and drop the loaded model (tests only)."""
    global _local_backend, _local_backend_error, _local_backend_checked
    _local_backend = None
    _local_backend_error = ""
    _local_backend_checked = False
    LocalGGUFBackend._reset_instances_for_tests()


# ---------------------------------------------------------------------------
# Verdict plumbing
# ---------------------------------------------------------------------------
def _record_verdict(candidate: Any, verdict: str, reason: str, backend: str, model: str) -> None:
    """Attach the advisory ``llm`` block to ``candidate`` (never removes it)."""
    if isinstance(candidate, dict):
        candidate["llm"] = {
            "verdict": verdict,
            "reason": _one_line(reason, REASON_CHARS),
            "backend": backend,
            "model": model,
        }


def _failed_batch(index: int, candidates: List[Any], reasons: List[str]) -> Dict[str, Any]:
    """Describe one batch that could not be checked, for the retry payload."""
    return {
        "batch": index,
        "ids": [_candidate_id(candidate) for candidate in candidates],
        "candidates": [dict(candidate) for candidate in candidates if isinstance(candidate, dict)],
        "reasons": list(reasons or ()),
    }


def _accept_verdicts(parsed: Any, batch: List[Any]) -> Tuple[Any, List[str]]:
    """Return a batch's verdicts, or ``(None, reasons)`` to trigger a retry."""
    verdicts = _parse_verdicts(parsed, [(candidate, "") for candidate in batch])
    if not verdicts:
        return None, ["no_verdicts"]
    return verdicts, []


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------
def filter_synonym_candidates(
    candidates: Any,
    mined: Any,
    config: Optional[EnrichmentConfig] = None,
    backend: Optional[Backend] = None,
) -> Tuple[List[dict], EnrichmentReport]:
    """Verify mined candidates against their own evidence; never delete one.

    Returns ``(candidates, report)`` where ``candidates`` is a new list holding
    shallow copies of the input entries. A candidate is left unchanged unless a
    valid ``keep=True`` / ``keep=False`` verdict was produced for it, and even
    then only an ``llm`` block is added: ``status`` stays ``"auto"`` and
    ``needs_review`` stays ``True`` so a creator still reviews every candidate.
    An eligible candidate the model did not answer gets an ``llm`` block with
    ``verdict="unverified"``, so no candidate is ever left without a verdict.

    ``backend`` is an injection seam for offline tests; when omitted the local
    GGUF backend is built from ``config`` and simply reported as unavailable when
    it cannot be loaded. Disabled, unavailable, malformed, partial and suspicious
    output all fall back to the miner's original candidates.
    """
    config = config or EnrichmentConfig()
    report = EnrichmentReport(
        enabled=bool(config.enabled),
        status=STATUS_OK if config.enabled else STATUS_DISABLED,
    )
    copies = _copy_candidates(candidates)

    if not config.enabled:
        report.status = STATUS_DISABLED
        report.backend = "off"
        report.kept = len(copies)
        return copies, report

    chosen = backend if backend is not None else _build_backend(config)
    if chosen is None:
        report.status = STATUS_UNAVAILABLE
        report.backend = _as_str(config.backend, "local")
        report.kept = len(copies)
        return copies, report
    if isinstance(chosen, OffBackend):
        report.status = STATUS_DISABLED
        report.backend = chosen.label
        report.kept = len(copies)
        return copies, report

    report.backend = _as_str(getattr(chosen, "label", ""), "local")
    report.model = _as_str(getattr(chosen, "model", ""), "")
    report.kept = len(copies)

    eligible = [candidate for candidate in copies if _is_eligible(candidate)]
    report.candidates_considered = len(eligible)
    if not eligible:
        report.status = STATUS_OK
        return copies, report

    limit = max(1, _as_int(config.max_candidates, 120))
    eligible = eligible[:limit]
    sample_limit = max(0, _as_int(config.sample_chunks, 6))
    sample_chunks = _extract_sample_chunks(mined)[:sample_limit] if sample_limit else []

    blocks = [(candidate, _candidate_block(candidate, sample_chunks)) for candidate in eligible]
    batches = _pack_batches(blocks, config)
    max_tokens = _as_int(config.max_tokens, DEFAULT_MAX_TOKENS)
    start = time.monotonic()
    partial = False
    applied: Dict[str, Dict[str, Any]] = {}
    failed: List[Dict[str, Any]] = []

    for index, batch in enumerate(batches, start=1):
        report.batches = index
        batch_candidates = [candidate for candidate, _ in batch]

        if _budget_spent(start, config.budget_seconds):
            _raise_status(report, STATUS_BUDGET_EXHAUSTED)
            report.notes.append(
                f"Batch {index} was not checked (time budget exhausted); "
                "the job is paused instead of guessing."
            )
            failed.append(_failed_batch(index, batch_candidates, ["budget_exhausted"]))
            continue

        # Structural rule first: a snippet that is only "A / B" or "A: B" has no
        # sentence context, so it is not proof - dropped without a model call. The
        # entry stays in the file and keeps status="auto" / needs_review=True.
        structural = [candidate for candidate in batch_candidates if _bare_pair_only(candidate)]
        remaining = [candidate for candidate in batch_candidates if not _bare_pair_only(candidate)]
        for candidate in structural:
            _record_verdict(
                candidate, "drop", STRUCTURAL_DROP_REASON, STRUCTURAL_BACKEND, STRUCTURAL_MODEL
            )
            applied[_candidate_id(candidate)] = dict(candidate["llm"])
            report.dropped.append(
                {
                    "id": _candidate_id(candidate),
                    "term": _candidate_term(candidate),
                    "expands_to": _shown_expansion(candidate),
                    "reason": STRUCTURAL_DROP_REASON,
                }
            )
        if not remaining:
            report.notes.append(
                f"Batch {index}: {len(structural)} bare pair(s) dropped structurally."
            )
            continue

        blocks_for_batch = [
            (candidate, _candidate_block(candidate, sample_chunks)) for candidate in remaining
        ]
        prompt = _build_user_prompt([block for _, block in blocks_for_batch])
        verdicts, attempts, reasons = _call_with_retries(
            chosen,
            SYSTEM_PROMPT,
            prompt,
            max_tokens,
            lambda parsed, _batch=remaining: _accept_verdicts(parsed, _batch),
        )
        if verdicts is None:
            # Never guess: collect the batch and pause once every batch was tried.
            if "no_json" in reasons:
                report.unparsed_batches += 1
            report.notes.append(
                f"Batch {index} could not be checked after {attempts} attempt(s) "
                f"({', '.join(reasons)}); the job will pause for a retry."
            )
            _raise_status(report, STATUS_BLOCKED)
            failed.append(_failed_batch(index, remaining, reasons))
            continue

        drop_count = sum(1 for verdict in verdicts.values() if verdict["keep"] is False)
        drop_ratio = drop_count / len(remaining) if remaining else 0.0
        if drop_count and drop_ratio > _as_float(config.max_drop_ratio, 0.5):
            # A mass drop is suspicious, so the pass is flagged and recorded as
            # incomplete - but the verdicts are *kept*: a drop never deletes a
            # candidate, it only asks a human to look at it first.
            report.notes.append(
                f"Batch {index} asked to drop {drop_count}/{len(remaining)} "
                f"candidates (max_drop_ratio={config.max_drop_ratio}); "
                "verdicts kept for human review, not discarded."
            )
            _raise_status(report, STATUS_SUSPICIOUS_OUTPUT)
            partial = True

        for candidate in remaining:
            cid = _candidate_id(candidate)
            verdict = verdicts.get(cid)
            if verdict is None:
                # The batch answered, but not about this candidate.
                partial = True
                continue
            keep = verdict["keep"]
            _record_verdict(
                candidate,
                "keep" if keep else "drop",
                verdict["reason"],
                report.backend,
                report.model,
            )
            applied[cid] = dict(candidate["llm"])
            if not keep:
                report.dropped.append(
                    {
                        "id": cid,
                        "term": _candidate_term(candidate),
                        "expands_to": _shown_expansion(candidate),
                        "reason": verdict["reason"],
                    }
                )

    if report.status == STATUS_OK and partial:
        report.status = STATUS_PARTIAL

    if failed:
        # No silent fallback: the job pauses and only these batches are retried.
        raise EnrichmentBlockedError(
            BLOCKED_CANDIDATES_MESSAGE,
            failed_batches=failed,
            verdicts=applied,
        )

    # A batch that answered but omitted a candidate leaves that candidate
    # ``unverified``, so the portal can tell "checked and kept" from "not
    # checked". A whole batch that failed never reaches this point (it raises
    # above). Like every other verdict this only adds the ``llm`` block - the
    # entry keeps ``status="auto"`` / ``needs_review=True`` and is never removed.
    for candidate in copies:
        if not _is_eligible(candidate) or "llm" in candidate:
            continue
        candidate["llm"] = {
            "verdict": UNVERIFIED_VERDICT,
            "reason": UNVERIFIED_REASON,
            "backend": report.backend,
            "model": report.model,
        }

    return copies, report


# ---------------------------------------------------------------------------
# Optional page-quality check
# ---------------------------------------------------------------------------
#: Fixed, domain-neutral system prompt for the page-quality check.
QUALITY_SYSTEM_PROMPT = (
    "You are a strict quality checker. For each page you receive a page number and a text "
    "snippet. Decide only whether the snippet is readable, low quality, or garbled. "
    "You may NOT rewrite anything. Answer with JSON only."
)

#: Output contract for the page-quality check (page numbers are echoed back only).
QUALITY_SCHEMA_HINT = (
    'Return JSON only, exactly like: {"pages": [{"page": 1, "quality": "ok|low|garbled", '
    '"reason": "<short reason>"}]}. Only echo page numbers that were given to you.'
)

#: Allowed quality flags.
QUALITY_VALUES = frozenset({"ok", "low", "garbled"})

#: Per-page snippet cap for the quality prompt (keeps a whole pack inside n_ctx).
MAX_QUALITY_SNIPPET_CHARS = 1200

#: A sample chunk longer than this contributes only its first characters to the
#: grounding vocabulary.
MAX_GROUNDING_CHUNK_CHARS = 400

#: Notes kept in the audit file are bounded (and redacted).
AUDIT_NOTE_CHARS = 480


def _as_list(value: Any) -> List[Any]:
    """Return ``value`` as a list (mapping keys, tuples/sets and scalars too)."""
    if value is None:
        return []
    if isinstance(value, (list, tuple, set)):
        return list(value)
    if isinstance(value, dict):
        return list(value.keys())
    return [value]


def _page_number(page: Any) -> int:
    """Return a page record's page number as an int (``0`` when absent)."""
    try:
        return int(_safe_get(page, "page"))
    except (TypeError, ValueError):
        return 0


def _page_text(page: Any) -> str:
    """Return a page record's extracted text (``""`` when absent)."""
    value = _safe_get(page, "text")
    return "" if value is None else str(value)


def _quality_page_entry(page: Any, quality: str = "ok", reason: str = "") -> dict:
    """Return a fresh page record; the caller's page object is never mutated."""
    return {
        "page": _page_number(page),
        "text": _page_text(page),
        "quality": quality,
        "reason": reason,
    }


def _parse_quality_verdicts(parsed: Any, sampled: List[dict]) -> Dict[int, Dict[str, str]]:
    """Map echoed page numbers to validated quality verdicts.

    Items are ignored when the page was not part of the sample, the quality is
    not one of ``ok`` / ``low`` / ``garbled`` or the reason is not a string. A
    page without a valid verdict simply stays ``ok``.
    """
    payload = _extract_json_object(parsed) if isinstance(parsed, str) else parsed
    if not isinstance(payload, dict):
        return {}
    items = payload.get("pages")
    if not isinstance(items, list):
        return {}

    known = {entry.get("page") for entry in sampled}
    verdicts: Dict[int, Dict[str, str]] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        page = item.get("page")
        if isinstance(page, bool):
            continue
        if not isinstance(page, int):
            try:
                page = int(page)
            except (TypeError, ValueError):
                continue
        if page not in known or page in verdicts:
            continue
        quality = item.get("quality")
        if not isinstance(quality, str):
            continue
        quality = quality.strip().lower()
        if quality not in QUALITY_VALUES:
            continue
        reason = item.get("reason")
        if not isinstance(reason, str):
            continue
        verdicts[page] = {"quality": quality, "reason": _one_line(reason, REASON_CHARS)}
    return verdicts


def assess_text_quality(
    pages: Any,
    config: Optional[EnrichmentConfig] = None,
    backend: Optional[Backend] = None,
) -> Tuple[List[dict], dict]:
    """Flag unreadable / low-quality / garbled pages with a local LLM.

    ``pages`` is any sequence of dicts or objects carrying ``page`` and ``text``
    (read through a safe getter). The input is never mutated: a new list of
    ``{"page", "text", "quality", "reason"}`` records is returned and the
    extracted text is copied verbatim - nothing here touches chunking or
    embeddings.

    At most ``config.quality_sample_pages`` pages are checked, in input order;
    the rest are reported as ``ok`` without a model call. The returned block is
    an audit-friendly summary (``enabled``, ``status``, ``checked``, ``low``,
    ``garbled`` and one ``{"page", "quality", "reason"}`` entry per checked
    page) and deliberately contains no extracted text.

    Malformed JSON, an unavailable backend or a failed call all degrade to
    "everything is ok" - the quality check can never block a pack build.
    """
    config = config or EnrichmentConfig()
    items = list(pages or ())
    results = [_quality_page_entry(page) for page in items]
    block: Dict[str, Any] = {
        "enabled": bool(config.quality_check_enabled),
        "status": STATUS_OK,
        "checked": 0,
        "low": 0,
        "garbled": 0,
        "pages": [],
    }

    if not config.quality_check_enabled:
        block["status"] = STATUS_DISABLED
        return results, block

    chosen = backend if backend is not None else _build_backend(config)
    if chosen is None:
        block["status"] = STATUS_UNAVAILABLE
        return results, block
    if isinstance(chosen, OffBackend):
        block["status"] = STATUS_DISABLED
        return results, block

    sample_limit = max(0, _as_int(config.quality_sample_pages, 10))
    sampled = results[:sample_limit]
    if not sampled:
        return results, block

    budget = max(
        400,
        _as_int(config.prompt_char_budget, PROMPT_CHAR_BUDGET) - PROMPT_OVERHEAD_CHARS,
    )
    per_page = max(200, budget // len(sampled))
    lines = [QUALITY_SCHEMA_HINT, ""]
    for entry in sampled:
        snippet = _one_line(entry["text"], min(per_page, MAX_QUALITY_SNIPPET_CHARS))
        lines.append(f"PAGE {entry['page']}")
        lines.append(f"text: {snippet}")
        lines.append("")
    prompt = "\n".join(lines)

    try:
        completion = chosen.complete(
            QUALITY_SYSTEM_PROMPT, prompt, _as_int(config.max_tokens, DEFAULT_MAX_TOKENS)
        )
    except Exception as exc:  # noqa: BLE001 - the check can never block a pack build
        logger.warning("Page-quality check raised (%s); treating every page as ok.", exc)
        block["status"] = STATUS_ERROR
        block["checked"] = len(sampled)
        return results, block
    block["checked"] = len(sampled)

    parsed = None
    if completion.status == STATUS_OK:
        parsed = _extract_json_object(completion.text)
    if parsed is None:
        block["status"] = (
            STATUS_PARTIAL
            if completion.status == STATUS_OK
            else (STATUS_ERROR if completion.status == STATUS_ERROR else STATUS_UNAVAILABLE)
        )
        return results, block

    verdicts = _parse_quality_verdicts(parsed, sampled)
    for entry in sampled:
        verdict = verdicts.get(entry["page"])
        if verdict is not None:
            entry["quality"] = verdict["quality"]
            entry["reason"] = verdict["reason"]
        block["pages"].append(
            {
                "page": entry["page"],
                "quality": entry["quality"],
                "reason": entry["reason"],
            }
        )

    block["low"] = sum(1 for entry in sampled if entry["quality"] == "low")
    block["garbled"] = sum(1 for entry in sampled if entry["quality"] == "garbled")
    block["status"] = STATUS_OK if len(verdicts) == len(sampled) else STATUS_PARTIAL
    return results, block


# ---------------------------------------------------------------------------
# Grounding helpers (deterministic, no domain vocabulary compiled in)
# ---------------------------------------------------------------------------
#: A "label" is any word immediately followed by a number ("Section 12",
#: "Rule 4", "Form 3", ...). Nothing domain-specific is enumerated here: the
#: label is only accepted when the pack itself uses that label + number.
_LABEL_NUMBER_RE = re.compile(r"(?P<label>[^\W\d_]+)\.?\s+(?P<number>\d+)", re.UNICODE)

#: A number that is not part of a recognised label is ungrounded.
_STANDALONE_DIGIT_RE = re.compile(r"\b\d+\b")


def _extract_label_tokens(text: Any) -> List[str]:
    """Return every ``label + number`` token in ``text``, normalised.

    Surrounding punctuation is ignored (``"(Section 12),"`` -> ``"section 12"``)
    and the result goes through :func:`_normalize_text`, so it can be compared
    with the pack's own citation labels.
    """
    if text is None:
        return []
    tokens: List[str] = []
    for match in _LABEL_NUMBER_RE.finditer(str(text)):
        token = _normalize_text(f"{match.group('label')} {match.group('number')}")
        if token:
            tokens.append(token)
    return tokens


def _strip_label_tokens(text: str, allowed_labels: Any) -> str:
    """Remove every *allowed* ``label + number`` span from ``text``."""
    allowed = {_normalize_text(label) for label in _as_list(allowed_labels)}
    allowed.discard("")

    def _replace(match: "re.Match[str]") -> str:
        token = _normalize_text(f"{match.group('label')} {match.group('number')}")
        return " " if token in allowed else match.group(0)

    return _LABEL_NUMBER_RE.sub(_replace, text)


def _validate_text(
    text: Any,
    vocabulary: Any,
    allowed_labels: Any,
    terms: Any = None,
) -> Tuple[bool, List[str]]:
    """Return ``(grounded, reasons)`` for a drafted persona / rules sentence.

    Rules, in order:

    1. every ``label + number`` token must be one of ``allowed_labels`` (labels
       the pack itself uses);
    2. once the allowed label spans are removed, no standalone number may remain
       (so an invented "Section 42" or a stray year is rejected);
    3. when ``terms`` is supplied, every word of each term must appear in the
       vocabulary once both sides are reduced with :func:`_stem`, so plurals and
       simple variants of the pack's own words still match. Nothing here is a word
       list: the check only ever compares against the pack's own text.

    ``vocabulary`` and ``allowed_labels`` are expected to be iterables of strings
    (they are normalised here). An empty/blank term is never grounded.
    """
    reasons: List[str] = []
    raw = "" if text is None else str(text)
    normalised_vocabulary = {
        normalized
        for normalized in (_normalize_text(entry) for entry in _as_list(vocabulary))
        if normalized
    }
    normalised_labels = {
        normalized
        for normalized in (_normalize_text(entry) for entry in _as_list(allowed_labels))
        if normalized
    }

    unknown = [
        token for token in _extract_label_tokens(raw) if token not in normalised_labels
    ]
    if unknown:
        reasons.append("ungrounded_label:" + unknown[0])
        return False, reasons

    remaining = _strip_label_tokens(raw, normalised_labels)
    leftover_numbers = _STANDALONE_DIGIT_RE.findall(remaining)
    if leftover_numbers:
        reasons.append("ungrounded_number:" + leftover_numbers[0])
        return False, reasons

    if terms is not None:
        stemmed_vocabulary = {
            _stem(token) for entry in normalised_vocabulary for token in entry.split()
        }
        stemmed_vocabulary.update(_stem(entry) for entry in normalised_vocabulary)
        for term in _as_list(terms):
            normalized = _normalize_text(term)
            if not normalized:
                reasons.append("ungrounded_term:<empty>")
                return False, reasons
            tokens = [_stem(token) for token in normalized.split()]
            if not tokens or any(token not in stemmed_vocabulary for token in tokens):
                reasons.append("ungrounded_term:" + normalized)
                return False, reasons

    return True, reasons


def _pack_vocabulary(grounding: Any) -> set:
    """Return the words the pack itself uses: titles, top terms and chunk tokens."""
    vocabulary: set = set()
    for title in _as_list(_safe_get(grounding, "titles")):
        normalized = _normalize_text(title)
        if normalized:
            vocabulary.add(normalized)
    for term in _as_list(_safe_get(grounding, "top_terms")):
        normalized = _normalize_text(term)
        if normalized:
            vocabulary.add(normalized)
    for chunk in _as_list(_safe_get(grounding, "sample_chunks")):
        content = _safe_get(chunk, "content")
        if content is None:
            continue
        normalized = _normalize_text(str(content))[:MAX_GROUNDING_CHUNK_CHARS]
        for token in normalized.split():
            if token:
                vocabulary.add(token)
    return vocabulary


def _grounding_vocabulary(grounding: Any) -> set:
    """Return the pack's own vocabulary, reduced with :func:`_stem`.

    Built from titles, top terms and sample-chunk tokens only - never a compiled-in
    word list - so an ``evidence_term`` is accepted when the pack itself writes it,
    in the singular or the plural, somewhere in that evidence.
    """
    stems: set = set()
    for entry in _pack_vocabulary(grounding):
        for token in entry.split():
            stems.add(_stem(token))
    return stems


def _term_is_grounded(term: Any, grounding: Any) -> bool:
    """True when every word of ``term`` appears in the pack's own vocabulary."""
    normalized = _normalize_text(term)
    if not normalized:
        return False
    vocabulary = _grounding_vocabulary(grounding)
    if not vocabulary:
        return False
    return all(_stem(token) in vocabulary for token in normalized.split())


def _allowed_labels(grounding: Any) -> set:
    """Return the citation labels the pack itself uses - the only allowed ones."""
    return {
        normalized
        for normalized in (
            _normalize_text(label)
            for label in _as_list(_safe_get(grounding, "citation_labels"))
        )
        if normalized
    }


def _ground_persona_or_rules(
    candidate_text: Any,
    candidate_terms: Any,
    grounding: Any,
) -> Tuple[bool, List[str]]:
    """Check a drafted persona / rules sentence against the pack's own text.

    ``grounding`` is a dict or object with ``titles``, ``top_terms``,
    ``citation_labels`` and ``sample_chunks`` (all read through a safe getter).
    The vocabulary is built from those values only - there is no compiled-in
    domain wording - and ``citation_labels`` provides the only allowed labels.
    """
    vocabulary = _pack_vocabulary(grounding)
    allowed_labels = _allowed_labels(grounding)

    terms = None if candidate_terms is None else _as_list(candidate_terms)
    return _validate_text(candidate_text, vocabulary, allowed_labels, terms=terms)


def _validated_suggestion(
    candidate: Any,
    grounding: Any,
) -> Tuple[Optional[dict], List[str]]:
    """Validate one drafted persona/rules candidate; return ``(suggestion, reasons)``."""
    if candidate is None:
        return None, ["missing"]
    text = _as_str(_safe_get(candidate, "text"), "")
    if not text:
        return None, ["blank"]
    terms_value = _safe_get(candidate, "terms")
    terms = None if terms_value is None else _as_list(terms_value)
    grounded, reasons = _ground_persona_or_rules(text, terms, grounding)
    if not grounded:
        return None, reasons or ["ungrounded"]
    normalised_terms = [
        normalized
        for normalized in (_normalize_text(term) for term in (terms or []))
        if normalized
    ]
    return {"text": text, "terms": normalised_terms, "grounded": True}, []


def suggest_persona_and_rules(
    persona_candidate: Any,
    rules_candidate: Any,
    grounding: Any,
    config: Optional[EnrichmentConfig] = None,
    backend: Optional[Backend] = None,
) -> Tuple[Optional[dict], Optional[dict], dict]:
    """Ground drafted persona/rules text and return only the validated halves.

    ``persona_candidate`` and ``rules_candidate`` are each ``None`` or a mapping
    with ``text`` and ``terms`` (drafted elsewhere - this function never invents
    wording and never calls the model). ``grounding`` is the pack's own evidence
    (``titles``, ``top_terms``, ``citation_labels``, ``sample_chunks``).

    The two halves are validated independently: a blank or ungrounded persona
    never blocks a valid rules draft, and vice versa. A passing half comes back
    as ``{"text", "terms", "grounded": True}`` with its terms normalised to the
    vocabulary entries that were actually verified.

    Creator-supplied values are **not** touched here - the caller applies a
    returned suggestion only where the corresponding creator field is blank.
    ``config`` / ``backend`` are accepted for call-site symmetry with the other
    entry points; grounding is deterministic and needs no model call.

    Returns ``(persona, rules, audit)`` with ``audit`` holding
    ``persona_applied``, ``rules_applied``, ``persona_reasons`` and
    ``rules_reasons``.
    """
    persona, persona_reasons = _validated_suggestion(persona_candidate, grounding)
    rules, rules_reasons = _validated_suggestion(rules_candidate, grounding)
    audit = {
        "persona_applied": persona is not None,
        "rules_applied": rules is not None,
        "persona_reasons": persona_reasons,
        "rules_reasons": rules_reasons,
    }
    return persona, rules, audit


# ---------------------------------------------------------------------------
# Role inference: the local model names the helper, this module names no domain
# ---------------------------------------------------------------------------
#: Fixed, domain-neutral system prompt for the role-inference call. No role, no
#: subject and no domain word is enumerated here - every one of them is read off
#: the pack's own titles and chunks at runtime - so this module holds no domain
#: vocabulary of any kind and no "if the text mentions X then Y" rule.
ROLE_SYSTEM_PROMPT = (
    "You read a document pack and name the kind of helper it needs. Infer the role "
    "from the content you are given, never from a list. Use only words and ideas "
    "that appear in the titles and text shown. Do not invent a role that is not in "
    "the documents. Start the sentence with 'You are '. Answer with JSON only."
)

#: Output contract for the role-inference call. ``evidence_terms`` is what makes the
#: draft checkable: they must be words the pack itself uses (see
#: :func:`draft_role_persona`). The role label itself is *inferred* and may be any
#: wording the model finds suitable - it is never required to appear verbatim in the
#: pack, and no list of allowed labels exists. Every field is a placeholder - no
#: example role and no example subject is given, so nothing here can steer the model
#: to a domain.
ROLE_SCHEMA_HINT = (
    "Return JSON only, exactly like: {\"role_persona\": \"<one sentence naming the "
    "helper, using only words from the text>\", \"evidence_terms\": [\"<word copied "
    "from the text that justifies the role>\"], \"sample_questions\": "
    "[\"<plain question>\", \"<plain question>\", \"<plain question>\"]}. If the "
    "documents do not support any role, return {\"role_persona\": \"\"}."
)

#: Bounds for the inferred subject (structural only - no word list is consulted).
MAX_SUBJECT_CHARS = 60
MAX_SUBJECT_WORDS = 3

#: Generic, domain-neutral fallback used when the model cannot decide or its
#: draft is not grounded in the pack's own evidence.
FALLBACK_PERSONA = "You are a precise assistant answering only from the documents given."

#: Evidence caps for the role prompt and its answer.
MAX_ROLE_TITLES = 12
MAX_ROLE_TERMS = 12
MAX_ROLE_CHUNKS = 3
MAX_ROLE_CHUNK_CHARS = 400
MAX_ROLE_PERSONA_CHARS = 240
MAX_SAMPLE_QUESTIONS = 3
MAX_SAMPLE_QUESTION_CHARS = 160


def _role_prompt(grounding: Any) -> str:
    """Compose the role-inference prompt from the pack's own evidence."""
    lines = [ROLE_SCHEMA_HINT, ""]
    titles = [
        _one_line(title, REASON_CHARS)
        for title in _as_list(_safe_get(grounding, "titles"))
        if _as_str(title, "")
    ]
    if titles:
        lines.append("TITLES: " + " | ".join(titles[:MAX_ROLE_TITLES]))
    terms = [
        _one_line(term, REASON_CHARS)
        for term in _as_list(_safe_get(grounding, "top_terms"))
        if _as_str(term, "")
    ]
    if terms:
        lines.append("TERMS: " + " | ".join(terms[:MAX_ROLE_TERMS]))
    for index, chunk in enumerate(
        _as_list(_safe_get(grounding, "sample_chunks"))[:MAX_ROLE_CHUNKS], start=1
    ):
        content = _safe_get(chunk, "content")
        if content is None:
            continue
        lines.append(f"TEXT {index}: {_one_line(content, MAX_ROLE_CHUNK_CHARS)}")
    lines.append("")
    lines.append(
        "What kind of helper is needed for these documents? Return one role_persona sentence."
    )
    return _truncate("\n".join(lines), PROMPT_CHAR_BUDGET)


def _evidence_terms(value: Any) -> List[str]:
    """Return the non-blank evidence terms of a parsed model answer."""
    return [_one_line(term, REASON_CHARS) for term in _as_list(value) if _as_str(term, "")]


def _grounded_questions(value: Any, grounding: Any) -> List[str]:
    """Return up to ``MAX_SAMPLE_QUESTIONS`` plain questions grounded in the pack.

    A question is kept only when it is non-blank and carries no number and no
    ``label + number`` the pack does not use - the same rule the persona obeys,
    so a question can never invent a value. A question that fails is dropped on
    its own; it never voids the persona.
    """
    allowed_labels = _allowed_labels(grounding)
    questions: List[str] = []
    seen: set = set()
    for item in _as_list(value):
        text = _one_line(_as_str(item, ""), MAX_SAMPLE_QUESTION_CHARS)
        if not text:
            continue
        grounded, _ = _validate_text(text, (), allowed_labels)
        if not grounded:
            continue
        key = _normalize_text(text)
        if not key or key in seen:
            continue
        seen.add(key)
        questions.append(text)
        if len(questions) >= MAX_SAMPLE_QUESTIONS:
            break
    return questions


def _subject_from_terms(evidence_terms: List[str], grounding: Any) -> Optional[str]:
    """Derive ``primary_subject`` from the grounded evidence terms.

    The subject is *inferred*, never listed: it is the first evidence term the pack
    itself uses, at most ``MAX_SUBJECT_WORDS`` words and free of invented numbers.
    Nothing is compiled in, so a pack about anything at all gets its own subject.
    """
    for term in evidence_terms:
        candidate = _one_line(term, MAX_SUBJECT_CHARS)
        tokens = _normalize_text(candidate).split()
        if not candidate or not tokens or len(tokens) > MAX_SUBJECT_WORDS:
            continue
        if not _term_is_grounded(candidate, grounding):
            continue
        grounded, _ = _validate_text(
            candidate, _pack_vocabulary(grounding), _allowed_labels(grounding)
        )
        if grounded:
            return candidate
    return None


def draft_role_persona(
    grounding: Any,
    config: Optional[EnrichmentConfig] = None,
    backend: Optional[Backend] = None,
) -> Tuple[Optional[dict], List[str], dict]:
    """Ask the local model what kind of helper this pack needs.

    The prompt carries the pack's own titles, top terms and at most
    ``MAX_ROLE_CHUNKS`` sample chunks, and the model is told to infer the role from
    that text rather than from a list. Nothing domain-specific is compiled into this
    module: there is no domain vocabulary of any kind, no list of allowed role
    labels, and no rule that maps a word to a role.

    The answer is ``{role_persona, evidence_terms, sample_questions}``:

    * the **role label is inferred** - it is *not* required to appear verbatim in
      the pack, and no list of allowed labels exists;
    * every **evidence term** must appear in the pack's own vocabulary (titles + top
      terms + sample chunk tokens, compared through :func:`_stem` so plurals match),
      which is what keeps an invented role out;
    * the sentence must carry no ``label + number`` the pack does not use and no
      stray number (:func:`_validate_text`).

    The request is retried up to :data:`MAX_LLM_ATTEMPTS` times whenever the answer
    is unparsable or the evidence terms are missing/ungrounded - an ungrounded
    persona is never accepted. When every attempt fails this raises
    :class:`EnrichmentBlockedError` so the caller pauses the job with
    ``BLOCKED_PERSONA_MESSAGE`` instead of silently falling back to a generic
    persona.

    ``primary_subject`` is derived here - never in ``manifest_builder`` - from the
    grounded evidence terms, so it is grounded by construction.

    Returns ``(suggestion, questions, audit)`` where ``suggestion`` is
    ``{"text", "terms", "grounded": True}`` (the shape
    :func:`suggest_persona_and_rules` consumes), ``questions`` are up to
    ``MAX_SAMPLE_QUESTIONS`` grounded questions in plain words, and ``audit``
    records ``applied``, ``backend``, ``model``, ``reasons``, ``attempts``,
    ``evidence_terms``, ``primary_subject`` and the question count.
    """
    config = config or EnrichmentConfig()
    audit: Dict[str, Any] = {
        "applied": False,
        "backend": "",
        "model": "",
        "reasons": [],
        "attempts": 0,
        "evidence_terms": [],
        "primary_subject": "",
        "sample_questions": 0,
    }

    chosen = backend if backend is not None else _build_backend(config)
    if chosen is None:
        # The portal treats an unloadable model as fatal: block instead of guessing.
        raise EnrichmentBlockedError(LLM_LOAD_FAILED_MESSAGE, persona_failed=True)
    audit["backend"] = _as_str(getattr(chosen, "label", ""), "local")
    audit["model"] = _as_str(getattr(chosen, "model", ""), "")

    def _validate(parsed: Dict[str, Any]) -> Tuple[Any, List[str]]:
        """Accept only a grounded persona with grounded evidence terms."""
        text = _one_line(_as_str(parsed.get("role_persona"), ""), MAX_ROLE_PERSONA_CHARS)
        if not text:
            return None, ["no_persona"]
        terms = _evidence_terms(parsed.get("evidence_terms"))
        if not terms:
            return None, ["no_evidence_terms"]
        ungrounded = [term for term in terms if not _term_is_grounded(term, grounding)]
        if ungrounded:
            # An invented role shows up here: its justification is not in the pack.
            return None, ["ungrounded_evidence_term:" + ungrounded[0]]
        # The role label itself is *not* checked against the pack (it is inferred);
        # only invented numbers / labels are refused.
        grounded, reasons = _validate_text(
            text, _pack_vocabulary(grounding), _allowed_labels(grounding)
        )
        if not grounded:
            return None, reasons or ["ungrounded"]
        return {
            "text": text,
            "terms": terms,
            "questions": _grounded_questions(parsed.get("sample_questions"), grounding),
        }, []

    accepted, attempts, reasons = _call_with_retries(
        chosen,
        ROLE_SYSTEM_PROMPT,
        _role_prompt(grounding),
        _as_int(config.max_tokens, DEFAULT_MAX_TOKENS),
        _validate,
    )
    audit["attempts"] = attempts
    if accepted is None:
        # No silent generic fallback: pause and let a creator retry or edit.
        audit["reasons"] = list(reasons or ["rejected"])
        raise EnrichmentBlockedError(BLOCKED_PERSONA_MESSAGE, persona_failed=True)

    terms = [
        normalized
        for normalized in (_normalize_text(term) for term in accepted["terms"])
        if normalized
    ]
    questions = accepted["questions"]
    subject = _subject_from_terms(accepted["terms"], grounding)
    audit["applied"] = True
    audit["evidence_terms"] = terms
    audit["primary_subject"] = subject or ""
    audit["sample_questions"] = len(questions)
    return {"text": accepted["text"], "terms": terms, "grounded": True}, questions, audit


# ---------------------------------------------------------------------------
# Body-term check: content that retrieves something specific vs generic filler
# ---------------------------------------------------------------------------
#: Fixed, domain-neutral system prompt for the body-term check. Nothing about any
#: subject is enumerated: the model judges the pack's own phrases.
BODY_TERM_SYSTEM_PROMPT = (
    "You review the phrases a document pack uses. For each phrase decide only "
    "whether it points at specific content in the pack or is generic filler such as "
    "a table header, a column title or a structural label. Judge the phrase itself - "
    "never a list. Answer with JSON only."
)

#: Output contract for the body-term check.
BODY_TERM_SCHEMA_HINT = (
    "Return JSON only, exactly like: {\"results\": [{\"term\": \"<term as shown>\", "
    "\"keep\": true, \"reason\": \"<short reason>\"}]}. Set \"keep\" to false only for "
    "a phrase that is generic filler rather than specific content."
)

#: How many phrases one body-term request carries.
MAX_BODY_TERMS_PER_CALL = 20


def _body_term_prompt(terms: List[str]) -> str:
    """Compose the body-term prompt from the pack's own phrases."""
    lines = [BODY_TERM_SCHEMA_HINT, ""]
    for index, term in enumerate(terms, start=1):
        lines.append(f"TERM {index}: {_one_line(term, REASON_CHARS)}")
    lines.append("")
    lines.append(
        "Which of these phrases point at specific content, and which are generic filler?"
    )
    return _truncate("\n".join(lines), PROMPT_CHAR_BUDGET)


def _parse_body_term_verdicts(parsed: Any, terms: List[str]) -> Dict[str, Dict[str, Any]]:
    """Map exact terms to validated verdicts (invalid items are ignored)."""
    wanted = {_normalize_text(term): term for term in terms}
    results = parsed.get("results") if isinstance(parsed, dict) else None
    if not isinstance(results, list):
        return {}
    verdicts: Dict[str, Dict[str, Any]] = {}
    for item in results:
        if not isinstance(item, dict):
            continue
        key = _normalize_text(item.get("term"))
        if not key or key not in wanted or key in verdicts:
            continue
        keep = item.get("keep")
        if not isinstance(keep, bool):
            continue
        reason = item.get("reason")
        if not isinstance(reason, str):
            continue
        if keep is False and not reason.strip():
            continue
        verdicts[key] = {"keep": keep, "reason": _one_line(reason, REASON_CHARS)}
    return verdicts


def evaluate_body_terms(
    terms: Any,
    config: Optional[EnrichmentConfig] = None,
    backend: Optional[Backend] = None,
    title: str = "",
) -> Dict[str, Dict[str, Any]]:
    """Ask the local model which body terms retrieve specific content.

    Returns ``{term: {"verdict": "keep"|"drop", "reason", "backend", "model"}}``. A
    ``drop`` verdict is advisory and never removes the term: the entry stays in
    ``aliases.json`` and only gains the verdict (``keep=False`` is non-destructive).

    Like every other call this is retried up to :data:`MAX_LLM_ATTEMPTS` times, and
    when every attempt fails the job is paused through
    :class:`EnrichmentBlockedError` rather than leaving the terms unchecked.
    """
    wanted = [_one_line(term, REASON_CHARS) for term in _as_list(terms) if _as_str(term, "")]
    if not wanted:
        return {}
    config = config or EnrichmentConfig()
    chosen = backend if backend is not None else _build_backend(config)
    if chosen is None:
        raise EnrichmentBlockedError(LLM_LOAD_FAILED_MESSAGE, body_terms={title: wanted})
    backend_label = _as_str(getattr(chosen, "label", ""), "local")
    model_label = _as_str(getattr(chosen, "model", ""), "")

    verdicts: Dict[str, Dict[str, Any]] = {}
    for start in range(0, len(wanted), MAX_BODY_TERMS_PER_CALL):
        chunk = wanted[start : start + MAX_BODY_TERMS_PER_CALL]
        accepted, _, _ = _call_with_retries(
            chosen,
            BODY_TERM_SYSTEM_PROMPT,
            _body_term_prompt(chunk),
            _as_int(config.max_tokens, DEFAULT_MAX_TOKENS),
            lambda parsed, _chunk=chunk: (
                _parse_body_term_verdicts(parsed, _chunk) or None,
                ["no_verdicts"],
            ),
        )
        if accepted is None:
            raise EnrichmentBlockedError(BLOCKED_BODY_TERMS_MESSAGE, body_terms={title: chunk})
        for key, verdict in accepted.items():
            original = next((term for term in chunk if _normalize_text(term) == key), key)
            verdicts[original] = {
                "verdict": "keep" if verdict["keep"] else "drop",
                "reason": verdict["reason"],
                "backend": backend_label,
                "model": model_label,
            }
    return verdicts


# ---------------------------------------------------------------------------
# Spelling-only cleanup (Step 1B)
# ---------------------------------------------------------------------------
#: Fixed system prompt for the spelling-only pass. It is deliberately literal:
#: the model may only repair spelling, and the caller's Python safety checks
#: discard any answer that rephrases, reorders, adds or drops anything.
SPELLING_SYSTEM_PROMPT = (
    "You are a spelling corrector. Return the same text with only spelling errors fixed. "
    "Do not rephrase, do not add words, do not remove words, do not change word order, "
    "punctuation, numbers, dates, codes, model numbers, names, abbreviations. "
    "If unsure, keep original word."
)

#: Longest text one spelling request carries. A small model cannot hold a whole
#: page, and a truncated prompt comes back truncated; a unit longer than this is
#: left untouched by the caller instead.
MAX_SPELLING_CHARS = 2400

_CODE_FENCE_RE = re.compile(r"^```[A-Za-z0-9]*\s*\n?(.*?)\n?```$", re.DOTALL)


def _unwrap_completion_text(text: Any) -> str:
    """Drop a code fence a chat model may wrap the answer in."""
    value = str(text or "").strip()
    fenced = _CODE_FENCE_RE.match(value)
    if fenced:
        value = fenced.group(1).strip()
    return value


def correct_spelling(
    text: Any,
    config: Optional[EnrichmentConfig] = None,
    backend: Optional[Backend] = None,
) -> Tuple[Optional[str], str]:
    """Ask the local model to fix spelling only; returns ``(corrected, error)``.

    ``backend`` is the caller's already-loaded local backend; when it is omitted
    one is built from ``config`` and cached process-wide by
    :class:`LocalGGUFBackend`, so the model is never loaded twice and never
    loaded per chunk. Nothing is retried here: a refusal simply means the caller
    keeps its raw text, which is always safe.

    The answer is returned as-is. The caller is responsible for the safety
    checks (word count, numeric tokens, character length) before accepting it.
    """
    raw = str(text or "").strip()
    if not raw:
        return None, "empty text"
    config = config or EnrichmentConfig()
    chosen = backend if backend is not None else _build_backend(config)
    if chosen is None:
        return None, LLM_LOAD_FAILED_MESSAGE
    try:
        completion = chosen.complete(
            SPELLING_SYSTEM_PROMPT,
            _truncate(raw, MAX_SPELLING_CHARS),
            _as_int(config.max_tokens, DEFAULT_MAX_TOKENS),
        )
    except Exception as exc:  # noqa: BLE001 - the caller keeps its raw text
        return None, "backend_error:" + _short_error(exc)
    if completion.status != STATUS_OK:
        return None, "completion_" + _as_str(completion.status, "error")
    corrected = _unwrap_completion_text(completion.text)
    if not corrected:
        return None, "empty completion"
    return corrected, ""


# ---------------------------------------------------------------------------
# Audit output
# ---------------------------------------------------------------------------
_REDACTION_PATTERNS = (
    (re.compile(r"(?i)\b(bearer)\s+[A-Za-z0-9._\-]+"), r"\1 [redacted]"),
    (re.compile(r"(?i)\b(api[_-]?key|token|secret|password)\b\s*[:=]\s*\S+"), r"\1=[redacted]"),
    (re.compile(r"\bsk-[A-Za-z0-9_\-]{8,}"), "[redacted]"),
)


def _redact_note(text: Any) -> str:
    """Return a bounded, one-line note with anything secret-looking removed."""
    cleaned = _one_line(text, AUDIT_NOTE_CHARS)
    for pattern, replacement in _REDACTION_PATTERNS:
        cleaned = pattern.sub(replacement, cleaned)
    return cleaned


def _sanitize_quality_block(block: Any) -> Optional[dict]:
    """Return an audit-safe copy of a quality block (flags only, no page text)."""
    if not isinstance(block, dict):
        return None
    pages: List[dict] = []
    for item in _as_list(block.get("pages")):
        if not isinstance(item, dict):
            continue
        pages.append(
            {
                "page": _as_int(item.get("page"), 0),
                "quality": _as_str(item.get("quality"), "ok"),
                "reason": _redact_note(item.get("reason")),
            }
        )
    return {
        "enabled": bool(block.get("enabled")),
        "status": _as_str(block.get("status"), ""),
        "checked": _as_int(block.get("checked"), 0),
        "low": _as_int(block.get("low"), 0),
        "garbled": _as_int(block.get("garbled"), 0),
        "pages": pages,
    }


def to_audit_dict(report: Optional[EnrichmentReport]) -> dict:
    """Return a JSON-safe audit summary of ``report`` for ``llm_enrichment.json``.

    Only flags, counts and short reasons survive: dropped items are reduced to
    ``{id, term, expands_to, reason}``, notes are redacted and bounded, and the
    quality block is copied without any extracted page text. No secrets and no
    full candidate payloads are ever included.
    """
    if report is None:
        return {
            "enabled": False,
            "status": STATUS_DISABLED,
            "backend": "",
            "model": "",
            "batches": 0,
            "considered": 0,
            "kept": 0,
            "dropped": [],
            "unparsed_batches": 0,
            "persona_applied": False,
            "rules_applied": False,
            "quality": None,
            "notes": [],
        }

    dropped: List[dict] = []
    for item in _as_list(getattr(report, "dropped", None)):
        if not isinstance(item, dict):
            continue
        dropped.append(
            {
                "id": _as_str(item.get("id"), ""),
                "term": _as_str(item.get("term"), ""),
                "expands_to": _as_str(item.get("expands_to"), ""),
                "reason": _redact_note(item.get("reason")),
            }
        )

    return {
        "enabled": bool(getattr(report, "enabled", False)),
        "status": _as_str(getattr(report, "status", ""), STATUS_DISABLED),
        "backend": _as_str(getattr(report, "backend", ""), ""),
        "model": _as_str(getattr(report, "model", ""), ""),
        "batches": _as_int(getattr(report, "batches", 0), 0),
        "considered": _as_int(getattr(report, "candidates_considered", 0), 0),
        "kept": _as_int(getattr(report, "kept", 0), 0),
        "dropped": dropped,
        "unparsed_batches": _as_int(getattr(report, "unparsed_batches", 0), 0),
        "persona_applied": bool(getattr(report, "persona_applied", False)),
        "rules_applied": bool(getattr(report, "rules_applied", False)),
        "quality": _sanitize_quality_block(getattr(report, "quality", None)),
        "notes": [_redact_note(note) for note in _as_list(getattr(report, "notes", None))],
    }


# ---------------------------------------------------------------------------
# User-first merge: a creator's own wording always wins; the model fills gaps
# ---------------------------------------------------------------------------
#: The plain-language fields the portal's "Tell your app what it is" form
#: collects, and the manifest key each one feeds. The API contract is unchanged -
#: these are only the friendly names for keys the backend already understands.
FORM_FIELD_KEYS: Tuple[Tuple[str, str], ...] = (
    ("app_name", "display_name"),
    ("about", "description"),
    ("answer_style", "role_persona"),
    ("role", "primary_subject"),
    ("rules", "domain_rules"),
)


def _dedupe_terms(terms: Any) -> List[str]:
    """Return the non-blank terms in order, dropping exact (normalised) repeats."""
    result: List[str] = []
    seen: set = set()
    for item in _as_list(terms):
        text = _as_str(item, "")
        if not text:
            continue
        key = _normalize_text(text)
        if not key or key in seen:
            continue
        seen.add(key)
        result.append(text)
    return result


def merge_user_first(user_terms: Any, llm_terms: Any) -> Tuple[List[str], Dict[str, int]]:
    """Merge a creator's terms with the model's, keeping the creator first.

    The creator's own entries are always kept, in the order they were given, and
    are never rewritten. A model term is appended only when it is genuinely new:
    an exact (normalised) match against a user term - or against a term already
    merged - is dropped. This one rule backs synonyms, abbreviations and the
    common-term list, so the model can only ever add, never overwrite.

    Returns ``(merged, counts)`` where ``counts`` holds ``user_terms``,
    ``llm_added`` and ``merged``; the same numbers are logged so a build records
    exactly how much the model contributed.
    """
    user_list = _dedupe_terms(user_terms)
    merged = list(user_list)
    seen = {_normalize_text(term) for term in merged if _normalize_text(term)}
    llm_added = 0
    for term in _as_list(llm_terms):
        text = _as_str(term, "")
        if not text:
            continue
        key = _normalize_text(text)
        if not key or key in seen:
            continue
        seen.add(key)
        merged.append(text)
        llm_added += 1
    counts = {
        "user_terms": len(user_list),
        "llm_added": llm_added,
        "merged": len(merged),
    }
    logger.info(
        "User-first merge: user_terms=%d llm_added=%d merged=%d.",
        counts["user_terms"],
        counts["llm_added"],
        counts["merged"],
    )
    return merged, counts


def merge_user_first_fields(user_fields: Any, llm_fields: Any) -> Dict[str, Any]:
    """Merge creator field values with model drafts; a user value always wins.

    Every field the creator filled in keeps its value verbatim; a field the
    creator left blank takes the model's draft when there is one, otherwise it
    stays blank. Neither side is ever rewritten, so the model can only fill gaps.
    """
    user_map = dict(user_fields or {})
    llm_map = dict(llm_fields or {})
    merged: Dict[str, Any] = {}
    for key, value in user_map.items():
        text = _as_str(value, "")
        merged[key] = text if text else _as_str(llm_map.get(key), "")
    for key, value in llm_map.items():
        if key in merged:
            continue
        text = _as_str(value, "")
        if text:
            merged[key] = text
    return merged


def merge_user_first_aliases(
    user_aliases: Any,
    llm_aliases: Any,
) -> Tuple[List[Dict[str, Any]], Dict[str, int]]:
    """Merge creator alias/synonym/abbreviation entries with mined ones, user first.

    Each entry is a mapping with a ``term`` and an ``expands_to`` list (a plain
    string is accepted as a single expansion). A creator entry is kept exactly as
    given; a mined entry is added only when its term is new (an exact normalised
    match against an already-merged term is dropped). The creator's own entries
    therefore come first and can never be rewritten by the model.

    Returns ``(merged, counts)`` with the same ``user_terms`` / ``llm_added`` /
    ``merged`` numbers :func:`merge_user_first` logs.
    """

    def _normalise(entry: Any) -> Optional[Tuple[str, List[str]]]:
        """Return ``(term, expansions)`` for one entry, or ``None`` when blank."""
        if isinstance(entry, str):
            text = _as_str(entry, "")
            return (text, [text]) if text else None
        if not isinstance(entry, dict):
            return None
        term = _as_str(entry.get("term"), "")
        if not term:
            return None
        expansions = [_as_str(item, "") for item in _as_list(entry.get("expands_to"))]
        expansions = [item for item in expansions if item]
        return term, (expansions or [term])

    merged: List[Dict[str, Any]] = []
    seen: set = set()
    for entry in _as_list(user_aliases):
        normalised = _normalise(entry)
        if normalised is None:
            continue
        term, expansions = normalised
        key = _normalize_text(term)
        if not key or key in seen:
            continue
        seen.add(key)
        merged.append({"term": term, "expands_to": list(expansions)})
    user_count = len(merged)

    llm_added = 0
    for entry in _as_list(llm_aliases):
        normalised = _normalise(entry)
        if normalised is None:
            continue
        term, expansions = normalised
        key = _normalize_text(term)
        if not key or key in seen:
            continue
        seen.add(key)
        merged.append({"term": term, "expands_to": list(expansions)})
        llm_added += 1

    counts = {
        "user_terms": user_count,
        "llm_added": llm_added,
        "merged": len(merged),
    }
    logger.info(
        "User-first alias merge: user_terms=%d llm_added=%d merged=%d.",
        counts["user_terms"],
        counts["llm_added"],
        counts["merged"],
    )
    return merged, counts


def serialize_form_fields(form_fields: Any) -> Dict[str, str]:
    """Map the plain-language form fields onto their manifest keys.

    Only the fields the creator actually filled in are returned, so a blank
    field is left for the model / defaults to draft. The API contract is
    unchanged: this just renames the friendly form keys to the manifest keys the
    backend already understands.
    """
    source = dict(form_fields or {})
    result: Dict[str, str] = {}
    for form_key, manifest_key in FORM_FIELD_KEYS:
        text = _as_str(source.get(form_key), "")
        if text:
            result[manifest_key] = text
    return result


def deserialize_form_fields(manifest: Any) -> Dict[str, str]:
    """Map a manifest back onto the plain-language form fields (blanks when absent)."""
    source = dict(manifest or {})
    return {
        form_key: _as_str(source.get(manifest_key), "")
        for form_key, manifest_key in FORM_FIELD_KEYS
    }

