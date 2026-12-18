"""The running version of ChatMaster, read once at import from ``VERSION``.

``VERSION`` (repository root) is the only place the number lives: the
release tool writes it there with the changelog. This module only reads it,
so there is no second copy to keep in step. Read once, before the event
loop starts, so it never blocks the loop; a bot keeps reporting the version
it started with, which is the code it is running.
"""
from __future__ import annotations

import logging
from pathlib import Path

_VERSION_FILE = Path(__file__).resolve().parent.parent / "VERSION"


def read_version(path: Path = _VERSION_FILE) -> str:
    """The version in ``path``, or ``"unknown"`` if it is missing or empty."""
    try:
        text = path.read_text(encoding="utf-8").strip()
    except OSError:
        logging.getLogger(__name__).warning("VERSION file not found at %s", path)
        return "unknown"
    return text or "unknown"


VERSION = read_version()
