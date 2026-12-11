"""Native web search support for LLM providers.

Provides provider-native web search tool definitions for Anthropic and Google,
with Serper as fallback for providers that don't support native search (OpenAI).

Native search tools are executed server-side by the provider — the AgentLoop
does NOT execute them locally. They are injected into the tools array and
the provider handles everything.
"""
from __future__ import annotations

# DEPRECATED: Replaced by app/retrieval_service.py as of 2026-04-13
# This module is retained for reference during migration. Do not add new features here.
import logging as _dep_logging
_dep_logging.getLogger(__name__).warning(
    "native_search.py is deprecated — use retrieval_service.py (RetrievalService)"
)

import logging
from typing import List, Dict, Any

from app.model_config import get_model_config

log = logging.getLogger("llm.native_search")


def resolve_search_method(model: str, requested: str) -> str:
    """Determine the effective search method given a model and user preference.

    Args:
        model: LiteLLM model identifier (e.g., "anthropic/claude-opus-4-6")
        requested: User-configured preference: 'none', 'native', 'serper', or 'auto'

    Returns:
        Effective search method: 'none', 'native', or 'serper'
    """
    if requested == "none":
        return "none"

    if requested == "serper":
        return "serper"

    config = get_model_config(model)

    if requested == "native":
        if config.supports_web_search:
            return "native"
        # Model doesn't support native search — fall back to serper
        log.warning(
            "Model %s does not support native web search; falling back to serper",
            model,
        )
        return "serper"

    if requested == "auto":
        if config.supports_web_search:
            return "native"
        return "serper"

    # Unknown value — treat as none
    log.warning("Unknown search method '%s', treating as 'none'", requested)
    return "none"


def get_native_search_tools(model: str) -> List[Dict[str, Any]]:
    """Return provider-specific native search tool definitions to inject.

    These tool definitions are passed directly in the ``tools`` array to the
    LLM provider.  The provider executes them server-side; the AgentLoop does
    not need a local handler.

    Args:
        model: LiteLLM model identifier

    Returns:
        List of tool definition dicts, or empty list if model has no native search.
    """
    config = get_model_config(model)

    if not config.supports_web_search:
        return []

    if config.provider == "anthropic":
        return [
            {
                "type": "web_search_20250305",
                "name": "web_search",
                "max_uses": 5,
            }
        ]

    if config.provider == "google":
        return [
            {
                "googleSearch": {},
            }
        ]

    # OpenAI standard models don't support native search via chat completions
    return []
