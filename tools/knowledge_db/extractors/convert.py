"""Helpers for the legacy binary Office formats (.doc / .xls / .ppt).

These formats need an external converter. The helpers here run one if it is
installed and return ``None`` (never raising) when it is not, so the caller can
report a clear skip instead of failing.
"""
from __future__ import annotations

import logging
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import List, Optional

from .textutil import read_text

logger = logging.getLogger(__name__)


def run_command(command: List[str], timeout: int = 180) -> Optional[str]:
    """Run an external converter; return stdout, or ``None`` on any failure."""
    try:
        completed = subprocess.run(command, capture_output=True, timeout=timeout)
    except Exception as exc:
        logger.warning(f"Converter {command[0]} could not run: {exc}")
        return None
    if completed.returncode != 0:
        logger.warning(f"Converter {command[0]} exited {completed.returncode}: "
                       f"{completed.stderr.decode('utf-8', errors='replace')[:200]}")
        return None
    return completed.stdout.decode("utf-8", errors="replace")


def find_soffice() -> Optional[str]:
    """Locate LibreOffice's ``soffice`` (or ``libreoffice``) executable."""
    return shutil.which("soffice") or shutil.which("libreoffice")


def soffice_text(path: Path, soffice: str, target: str = "txt:Text") -> Optional[str]:
    """Convert ``path`` with LibreOffice into a temp dir, then read the result."""
    with tempfile.TemporaryDirectory(prefix="office-convert-") as tmp:
        command = [soffice, "--headless", "--convert-to", target,
                   "--outdir", tmp, str(path)]
        if run_command(command) is None:
            return None
        produced = Path(tmp) / (path.stem + ".txt")
        if produced.is_file():
            return read_text(produced)
    return None
