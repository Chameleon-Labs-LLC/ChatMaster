"""Project-wired accessor for the ChameleonLabs model registry.

Resolves *current* LLM model IDs (claude-*, gpt-*, gemini-*) at runtime from the
published registry instead of hardcoding IDs that go stale. The bundled
``model-registry.fallback.json`` snapshot guarantees these calls never raise even
when the network is unavailable — they fall back to the last-known-good IDs that
shipped with this deploy.

Usage::

    from app.model_registry import resolve, context_window, available

    opus  = resolve("anthropic", "opus")      # -> "claude-opus-4-8"
    gpt   = resolve("openai", "gpt")          # -> "gpt-5.5"
    flash = resolve("gemini", "flash")        # -> "gemini-3.5-flash"
    win   = context_window(opus)              # -> 200000 or None

Families (provider -> family keys):
    anthropic: opus | sonnet | haiku
    openai:    gpt | gpt-mini | gpt-nano | gpt-pro | chat
    gemini:    pro | flash | flash-lite

These helpers fetch at most once per hour (in-memory TTL cache) and honor the
``MODEL_REGISTRY_URL`` env var. The fallback path is pre-bound here so callers
never have to know about it. To refresh the bundled snapshot, run::

    curl -sf "https://chameleonlabs-model-registry.s3.us-east-1.amazonaws.com/models/latest.json" \\
        -o app/model-registry.fallback.json
"""

from __future__ import annotations

from pathlib import Path
from typing import List, Optional

from app import model_registry_client as _client

# Snapshot bundled beside this module — the last-known-good registry that ships
# with each deploy. Keeps resolve()/context_window() working when offline.
_FALLBACK_PATH = str(Path(__file__).parent / "model-registry.fallback.json")


def resolve(provider: str, family: str, channel: str = "active") -> str:
    """Resolve (provider, family) to the current model ID, e.g. ("anthropic", "opus")."""
    return _client.resolve(provider, family, channel=channel, fallback_path=_FALLBACK_PATH)


def context_window(model_id: str) -> Optional[int]:
    """Return the model's context window in tokens, or None if unknown."""
    return _client.context_window(model_id, fallback_path=_FALLBACK_PATH)


def available(provider: str) -> List[str]:
    """Return the full curated model-ID list for a provider (empty if unknown)."""
    return _client.available(provider, fallback_path=_FALLBACK_PATH)


def get_registry() -> dict:
    """Return the parsed registry dict (live, cached, or bundled fallback)."""
    return _client.get_registry(fallback_path=_FALLBACK_PATH)


__all__ = ["resolve", "context_window", "available", "get_registry"]
