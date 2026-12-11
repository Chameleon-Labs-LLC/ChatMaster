"""Tolerant reader for repo_index.metadata_json (#128).

Shared by app.storage, app.repo_knowledge and app.tools, so one corrupt row
can never crash a reader, a repo tool, /repo status or Storage.init().
"""
from __future__ import annotations

import json
import logging
import math
import uuid
from typing import Any, Dict

log = logging.getLogger("llm.repo_metadata")


def _finite_or_none(text: str) -> Any:
    """parse_float hook: an out-of-range number (1e999) is not kept as inf."""
    value = float(text)
    return value if math.isfinite(value) else None


def _no_constant(_name: str) -> None:
    """parse_constant hook: NaN and +/-Infinity read as null."""
    return None


def parse_metadata_json(raw: Any) -> Dict[str, Any]:
    """A repo row's metadata_json as a dict.

    Corrupt JSON, JSON null, or any non-object value (list, string, number)
    reads as {} - i.e. visibility unverified - with a logged warning, never
    as an exception. An already-parsed dict is returned as is.

    Non-finite numbers (NaN, Infinity, or a float out of range) read as
    null: Python would write them back as bare NaN/Infinity, which SQLite's
    json_valid() rejects, so a row's metadata carried forward by a refresh
    could no longer be written or granted (#132 review).
    """
    if isinstance(raw, dict):
        return raw
    if not raw:
        return {}
    try:
        value = json.loads(raw, parse_constant=_no_constant, parse_float=_finite_or_none)
    except (ValueError, TypeError, RecursionError):
        # RecursionError: deeply nested JSON exhausts the decoder's stack.
        log.warning("Ignoring unreadable repo metadata_json")
        return {}
    if not isinstance(value, dict):
        log.warning("Ignoring repo metadata_json that is not a JSON object")
        return {}
    return value


# Written only when the anonymous commit proof succeeds (#128). Older code
# set "visibility_verified" on any authenticated HTTP 200, so that marker
# alone does not mean a public row's content was proven public.
PUBLIC_PROOF_KEY = "public_proof"
PUBLIC_PROOF_VALUE = "anonymous-commit"
# The visibility migration demotes a public row that lacks this marker. When
# the proof later succeeds, the row becomes public with its old index purged
# (an older index may hold entries the proof does not cover); the next
# /repo index rebuilds it.


# A fresh random token on every write of a row's visibility (index, refresh,
# demotion, blocked cleanup). A read that later finds the repository gone
# demotes the row only if the token is still the one it read, so it never
# undoes a refresh or re-index that happened meanwhile (#128 review).
VISIBILITY_VERSION_KEY = "visibility_version"


def stamp_visibility_version(metadata: Dict[str, Any]) -> Dict[str, Any]:
    """A copy of ``metadata`` with a new VISIBILITY_VERSION_KEY token."""
    return {**metadata, VISIBILITY_VERSION_KEY: uuid.uuid4().hex}


def has_public_proof(metadata: Any) -> bool:
    """True when a row's metadata records a successful anonymous proof."""
    return metadata_dict(metadata).get(PUBLIC_PROOF_KEY) == PUBLIC_PROOF_VALUE


def metadata_dict(value: Any) -> Dict[str, Any]:
    """``value`` if it is a dict, else {} (for metadata already in memory)."""
    return value if isinstance(value, dict) else {}
