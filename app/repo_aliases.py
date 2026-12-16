"""Acronyms for indexed repositories (ChatMaster-ops issue 138).

People refer to a project by its initials ("IAI" for ImageAI, "QS" for
QuickStock). The acronym is derived from the repository name, so every
indexed repository gets one without anyone configuring it.

Everything here is pure and works on one list of repositories: the caller
passes the repositories of one server that the requester may use, so an
acronym never names a repository from another server.
"""
from __future__ import annotations

import re
from typing import Any, Dict, Iterable, Optional

ALIAS_MIN = 2
ALIAS_MAX = 6

_PART = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|\d+")

# Initials that are ordinary words or everyday abbreviations: an acronym
# equal to one of these would send unrelated chat to code search.
_COMMON = frozenset({
    "AI", "AM", "API", "AS", "AT", "BE", "BY", "CD", "CI", "DB", "DO", "FYI",
    "GO", "HR", "ID", "IF", "IN", "IS", "IT", "ME", "MY", "NO", "OF", "OK",
    "ON", "OR", "OS", "PC", "PM", "PR", "PS", "QA", "SO", "TO", "TODO", "TV",
    "UI", "UK", "UP", "US", "UX", "WE",
})


def derive_acronym(repo_name: str) -> Optional[str]:
    """The initials of a repository name, or None when it has no usable ones.

    The name is split at ``-``, ``_``, ``.`` and camel-case boundaries. Each
    part gives its first letter; a short all-capitals part ("AI") or a short
    number is kept whole. ChatMaster gives CM, ImageAI gives IAI,
    synth-blaster gives SB. A single-word name gives nothing.
    """
    if not isinstance(repo_name, str):
        return None
    parts = _PART.findall(repo_name)
    if len(parts) < 2:
        return None
    letters = []
    for part in parts:
        if (part.isupper() or part.isdigit()) and len(part) <= 3:
            letters.append(part)
        else:
            letters.append(part[0])
    acronym = "".join(letters).upper()
    if not ALIAS_MIN <= len(acronym) <= ALIAS_MAX or acronym in _COMMON:
        return None
    return acronym


def build_alias_map(repos: Iterable[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """Map each unambiguous acronym to its repository, for one list of repos.

    An acronym that two repositories share is dropped, and so is one that
    equals another repository's full name: either would pick a repository
    the user may not mean.
    """
    repos = [r for r in repos if isinstance(r, dict) and r.get("repo_name")]
    names = {str(r["repo_name"]).upper() for r in repos}
    claimed: Dict[str, Optional[Dict[str, Any]]] = {}
    for repo in repos:
        acronym = derive_acronym(str(repo["repo_name"]))
        if not acronym or acronym in names:
            continue
        claimed[acronym] = None if acronym in claimed else repo
    return {alias: repo for alias, repo in claimed.items() if repo is not None}


def alias_for(repo: Dict[str, Any], alias_map: Dict[str, Dict[str, Any]]) -> Optional[str]:
    """The acronym that ``alias_map`` assigns to ``repo``, if any."""
    for alias, owner in alias_map.items():
        if owner is repo:
            return alias
    return None


def find_alias(content: str, alias_map: Dict[str, Dict[str, Any]]) -> Optional[str]:
    """The first acronym written in capitals as a whole word in ``content``.

    Lower-case "cm" or "rs" is ordinary text too often to count as a
    reference to a repository.
    """
    if not content or not alias_map:
        return None
    for token in re.findall(r"(?<![A-Za-z0-9_])[A-Z0-9]{2,6}(?![A-Za-z0-9_])", content):
        if token in alias_map:
            return token
    return None
