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

# Extra names for a repository, set in config ``repo_aliases`` (ops #64):
# alias -> an acronym or repository name already in the list. Maestro is
# part of the Chameleon Labs website, which lives in the CL repository.
DEFAULT_EXTRA_ALIASES: Dict[str, str] = {"MA": "CL", "Maestro": "CL"}

_TOKEN_ALIAS = re.compile(r"[A-Z0-9]{2,6}")
_EXTRA_ALIAS = re.compile(r"[A-Za-z0-9][A-Za-z0-9 _.-]{0,38}[A-Za-z0-9]")
# An acronym or a repository name (GitHub allows 1-100 of these characters).
_ALIAS_TARGET = re.compile(r"(?!\.+$)[A-Za-z0-9._-]{1,100}")


def is_token_alias(alias: str) -> bool:
    """An acronym-style alias (2-6 capitals or digits): matched only as
    written in capitals. Any other alias is a word, matched in any case."""
    return bool(_TOKEN_ALIAS.fullmatch(alias or ""))


def alias_pattern(alias: str) -> "re.Pattern[str]":
    """The whole-word pattern that finds ``alias`` in chat text."""
    flags = 0 if is_token_alias(alias) else re.IGNORECASE
    return re.compile(rf"(?<![A-Za-z0-9_]){re.escape(alias)}(?![A-Za-z0-9_])", flags)


def parse_extra_aliases(raw: Any) -> Optional[Dict[str, str]]:
    """Config ``repo_aliases`` as a clean mapping, or None when it is not a
    mapping of short names. An all-capitals key stays an acronym; any other
    key is a word."""
    if not isinstance(raw, dict):
        return None
    out: Dict[str, str] = {}
    for key, target in raw.items():
        key, target = str(key).strip(), str(target).strip()
        if not _EXTRA_ALIAS.fullmatch(key) or not _ALIAS_TARGET.fullmatch(target):
            return None
        if key.upper() == key and not is_token_alias(key):
            return None  # capitals but not 2-6 long: neither kind
        out[key] = target
    return out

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


def _resolve_target(target: str, acronyms: Dict[str, Dict[str, Any]],
                    repos: list) -> Optional[Dict[str, Any]]:
    """The repository an extra alias points at: an acronym in this list, or
    the one repository with that name."""
    if target.upper() in acronyms:
        return acronyms[target.upper()]
    named = [r for r in repos if str(r["repo_name"]).lower() == target.lower()]
    return named[0] if len(named) == 1 else None


def build_alias_map(
    repos: Iterable[Dict[str, Any]], extra: Optional[Dict[str, str]] = None
) -> Dict[str, Dict[str, Any]]:
    """Map each unambiguous alias to its repository, for one list of repos.

    An acronym that two repositories share is dropped, and so is one that
    equals another repository's full name: either would pick a repository
    the user may not mean. ``extra`` (config ``repo_aliases``) adds names
    for a repository in this list, by its acronym or name; one that points
    at nothing here, or clashes with an acronym or a name, is left out.
    """
    repos = [r for r in repos if isinstance(r, dict) and r.get("repo_name")]
    names = {str(r["repo_name"]).upper() for r in repos}
    claimed: Dict[str, Optional[Dict[str, Any]]] = {}
    for repo in repos:
        acronym = derive_acronym(str(repo["repo_name"]))
        if not acronym or acronym in names:
            continue
        claimed[acronym] = None if acronym in claimed else repo
    out = {alias: repo for alias, repo in claimed.items() if repo is not None}
    taken = {a.upper() for a in claimed} | names
    for alias, target in (extra or {}).items():
        repo = _resolve_target(target, out, repos)
        if repo is None or alias.upper() in taken:
            continue
        taken.add(alias.upper())
        out[alias] = repo
    return out


def alias_for(repo: Dict[str, Any], alias_map: Dict[str, Dict[str, Any]]) -> Optional[str]:
    """The first alias that ``alias_map`` assigns to ``repo``, if any."""
    for alias, owner in alias_map.items():
        if owner is repo:
            return alias
    return None


def aliases_for(repo: Dict[str, Any], alias_map: Dict[str, Dict[str, Any]]) -> list:
    """Every alias that ``alias_map`` assigns to ``repo``: its acronym first."""
    return [alias for alias, owner in alias_map.items() if owner is repo]


def find_alias(content: str, alias_map: Dict[str, Dict[str, Any]]) -> Optional[str]:
    """The first acronym written in capitals as a whole word in ``content``,
    else the first word alias (any case) in it.

    Lower-case "cm" or "rs" is ordinary text too often to count as a
    reference to a repository; a word alias such as "Maestro" is not.
    """
    if not content or not alias_map:
        return None
    for token in re.findall(r"(?<![A-Za-z0-9_])[A-Z0-9]{2,6}(?![A-Za-z0-9_])", content):
        if token in alias_map and is_token_alias(token):
            return token
    for alias in alias_map:
        if not is_token_alias(alias) and alias_pattern(alias).search(content):
            return alias
    return None
