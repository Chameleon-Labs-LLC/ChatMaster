"""Map stored concrete model IDs to registry family refs for /llm upgrade.

Pure functions over plain data so the logic is unit-testable without Discord
or storage. The Discord layer gathers rows, calls plan_upgrades(), renders the
dry-run report, and applies approved rewrites.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import List, Optional, Tuple

from app import model_registry
from app.model_config import parse_family_ref, resolve_family_ref

log = logging.getLogger("model_upgrade")

# litellm/UI prefixes mapped to registry provider keys
_PREFIX_PROVIDERS = {
    "anthropic": "anthropic",
    "gemini": "gemini",
    "google": "gemini",
    "openai": "openai",
}


def _infer_provider(bare_id: str) -> Optional[str]:
    s = bare_id.lower()
    if s.startswith("claude"):
        return "anthropic"
    if s.startswith("gemini"):
        return "gemini"
    if s.startswith(("gpt", "o1", "o3", "o4", "chatgpt", "chat")):
        return "openai"
    return None


def _tokens(s: str) -> set:
    return {t for t in re.split(r"[-./]", s.lower()) if t}


def family_ref_for_model(model: Optional[str]) -> Optional[str]:
    """Map a concrete model string to its registry family ref.

    'claude-sonnet-4-5'         -> 'anthropic/sonnet'
    'anthropic/claude-opus-4-6' -> 'anthropic/opus'
    'gpt-5.4-mini'              -> 'openai/gpt-mini'
    'gemini/gemini-2.5-flash'   -> 'gemini/flash'

    A family matches when all of its tokens appear in the model ID's tokens;
    the family with the most tokens wins ('flash-lite' beats 'flash').
    Returns None for family refs (already tracking) and unmappable IDs.

    Note: legacy members of a family (e.g. 'gpt-4o', 'gpt-3.5-turbo') map to
    that family by design, even across generations — the registry's
    'unmatched' list only means its matcher didn't bind the ID to a family
    HEAD (older heads like 'gpt-5' appear there too), not that the ID has no
    family. The /llm upgrade dry-run shows what each proposal resolves to, so
    admins see any generation jump before applying.
    """
    if not model:
        return None
    s = model.strip()
    if parse_family_ref(s):
        return None  # already a family ref

    if "/" in s:
        prefix, bare = s.split("/", 1)
        provider = _PREFIX_PROVIDERS.get(prefix.lower()) or _infer_provider(bare)
    else:
        bare = s
        provider = _infer_provider(bare)

    try:
        families = model_registry.get_registry().get("families", {}) or {}
    except Exception:
        return None

    search = {provider: families.get(provider, {})} if provider else families
    model_tokens = _tokens(bare)

    best: Optional[Tuple[str, str]] = None
    best_len = 0
    for prov, fam_map in search.items():
        for fam in (fam_map or {}):
            fam_tokens = _tokens(fam)
            if fam_tokens and fam_tokens <= model_tokens and len(fam_tokens) > best_len:
                best = (prov, fam)
                best_len = len(fam_tokens)
    if not best:
        return None
    return f"{best[0]}/{best[1]}"


def classify_model(stored: Optional[str]) -> Tuple[str, Optional[str], Optional[str]]:
    """Classify one stored model string.

    Returns:
        (status, proposed_family_ref, resolves_to) where status is one of
        "default" (no override), "tracking" (already a family ref),
        "upgrade" (concrete ID with a known family), "unmappable".
    """
    if not stored:
        return ("default", None, None)
    if parse_family_ref(stored):
        return ("tracking", None, resolve_family_ref(stored))
    proposed = family_ref_for_model(stored)
    if proposed:
        return ("upgrade", proposed, resolve_family_ref(proposed))
    return ("unmappable", None, None)


@dataclass
class UpgradeItem:
    kind: str                    # "personality" | "multi_llm"
    label: str                   # personality name, or "#channel · alias"
    ref_id: int                  # DB row id (personality) or Discord channel snowflake (multi_llm)
    stored: Optional[str]        # current stored model string
    proposed: Optional[str]      # family ref to write, or None
    resolves_to: Optional[str]   # what the (proposed or stored) ref resolves to today
    status: str                  # "upgrade" | "tracking" | "default" | "unmappable"


def plan_upgrades(
    personalities: List[Tuple[int, str, Optional[str], Optional[str]]],
    multi_llm_configs: List[Tuple[int, str, List[dict]]],
) -> List[UpgradeItem]:
    """Build the upgrade plan.

    Args:
        personalities: (id, name, guild_id, model_override) rows from
            Storage.list_personalities_with_models().
        multi_llm_configs: (channel_id, channel_label, models_list) tuples,
            models_list being the parsed models_json list of dicts.
    """
    items: List[UpgradeItem] = []
    for pid, name, _gid, stored in personalities:
        status, proposed, resolves_to = classify_model(stored)
        items.append(UpgradeItem("personality", name, pid, stored, proposed, resolves_to, status))
    for channel_id, channel_label, models_list in multi_llm_configs:
        for entry in models_list or []:
            stored = entry.get("model")
            alias = entry.get("alias") or stored or "?"
            status, proposed, resolves_to = classify_model(stored)
            items.append(
                UpgradeItem("multi_llm", f"{channel_label} · {alias}", channel_id, stored, proposed, resolves_to, status)
            )
    return items


def apply_upgrades_to_models_list(
    models_list: List[dict], upgrades: List[UpgradeItem], channel_id: int
) -> bool:
    """Rewrite a multi-LLM models_json list in place per the upgrade items.

    Only entries whose channel and stored model match an "upgrade" item are
    touched. Returns True when anything changed.

    The ``upgrades`` items must come from a plan_upgrades() call made on the
    same (pre-mutation) models_list — ``item.stored`` is snapshotted at
    planning time. Calling this twice with the same plan is safe: after the
    first rewrite, entries hold the family ref (``item.proposed``), which an
    "upgrade" item guarantees differs from ``item.stored``, so the second
    pass matches nothing and returns False.
    """
    changed = False
    for item in upgrades:
        if item.kind != "multi_llm" or item.ref_id != channel_id or not item.proposed:
            continue
        for entry in models_list:
            if entry.get("model") == item.stored:
                entry["model"] = item.proposed
                entry["provider"] = item.proposed.split("/", 1)[0]
                changed = True
    return changed
