"""
Centralized LLM provider and model definitions for ChatMaster.
Single source of truth for available LLM models and their capabilities.

This file maintains a catalog of models that can be:
- Listed via /llm models
- Searched via /llm models search
- Refreshed via /llm models_refresh (admin/mod)

The catalog syncs from the ChameleonLabs model registry (which publishes
curated model IDs plus per-model capabilities sourced from litellm's model
database). Sync happens automatically when the cached catalog is older than
24 hours, and on demand via /llm models_refresh. The hand-written defaults
below are only the last-resort fallback when both the registry and the
bundled registry snapshot are unavailable.

Updated: 2026-06-10
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field, asdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional, Any, Tuple

from app.model_registry import get_registry

log = logging.getLogger("llm.models")

# Path to persistent model data file
MODELS_FILE = Path(__file__).parent.parent / "data" / "llm_models.json"


@dataclass
class ModelCapabilities:
    """Capabilities of a specific LLM model."""
    thinking: bool = False          # Extended thinking/reasoning (o-series, Claude 4+, Gemini 2.5)
    vision: bool = False            # Image input support
    multimodal: bool = False        # Combined text/image/audio
    function_calling: bool = False  # Native tool/function support
    json_mode: bool = False         # Structured JSON output
    streaming: bool = True          # Streaming response support
    code_execution: bool = False    # Can execute code (rare)
    web_search: bool = False        # Built-in web search


@dataclass
class ModelInfo:
    """Information about a specific LLM model."""
    id: str                                     # Model identifier (e.g., "gpt-5")
    display_name: str                           # Human-readable name
    provider: str                               # Provider ID (openai, anthropic, google)
    max_output_tokens: int = 4096               # Maximum output tokens
    context_window: int = 128000                # Context window size
    capabilities: ModelCapabilities = field(default_factory=ModelCapabilities)
    description: str = ""                       # Short description
    released: str = ""                          # Release date (YYYY-MM or YYYY-MM-DD)
    deprecated: bool = False                    # If model is deprecated
    notes: str = ""                             # Additional notes


@dataclass
class LLMProvider:
    """LLM provider with available models."""
    id: str
    display_name: str
    models: List[str] = field(default_factory=list)  # Model IDs (ordered newest first)
    enabled: bool = True
    api_key_env: str = ""          # Environment variable for API key
    prefix: str = ""               # LiteLLM prefix (e.g., 'anthropic/')
    website: str = ""              # Provider website


# ============================================================================
# Default Model Registry (December 2025)
# ============================================================================

DEFAULT_PROVIDERS: Dict[str, LLMProvider] = {
    "openai": LLMProvider(
        id="openai",
        display_name="OpenAI",
        models=[
            "gpt-5",
            "gpt-5-chat-latest",
            "o3",
            "o3-pro",
            "o3-mini",
            "o4-mini",
            "o1",
            "o1-pro",
            "gpt-4.1",
            "gpt-4.1-mini",
            "gpt-4.1-nano",
            "gpt-4o",
            "gpt-4o-mini",
        ],
        api_key_env="OPENAI_API_KEY",
        prefix="",
        website="https://platform.openai.com",
    ),
    "anthropic": LLMProvider(
        id="anthropic",
        display_name="Anthropic",
        models=[
            "claude-opus-4-8",
            "claude-opus-4-6",
            "claude-opus-4-5-20251101",
            "claude-opus-4-20250514",
            "claude-sonnet-4-6",
            "claude-haiku-4-5-20251001",
        ],
        api_key_env="ANTHROPIC_API_KEY",
        prefix="anthropic/",
        website="https://console.anthropic.com",
    ),
    "google": LLMProvider(
        id="google",
        display_name="Google",
        models=[
            "gemini-3",
            "gemini-2.5-pro",
            "gemini-2.5-flash",
            "gemini-2.5-flash-lite",
            "gemini-2.0-pro",
            "gemini-2.0-flash",
            "gemini-2.0-flash-lite",
            "gemini-1.5-pro",
            "gemini-1.5-flash",
        ],
        api_key_env="GEMINI_API_KEY",
        prefix="gemini/",
        website="https://ai.google.dev",
    ),
}

DEFAULT_MODELS: Dict[str, ModelInfo] = {
    # -------------------------------------------------------------------------
    # OpenAI Models
    # -------------------------------------------------------------------------
    "gpt-5": ModelInfo(
        id="gpt-5",
        display_name="GPT-5",
        provider="openai",
        max_output_tokens=16384,
        context_window=128000,
        capabilities=ModelCapabilities(
            thinking=False, vision=True, multimodal=True,
            function_calling=True, json_mode=True
        ),
        description="OpenAI's flagship model (2025)",
        released="2025-05",
    ),
    "gpt-5-chat-latest": ModelInfo(
        id="gpt-5-chat-latest",
        display_name="GPT-5 Chat Latest",
        provider="openai",
        max_output_tokens=16384,
        context_window=128000,
        capabilities=ModelCapabilities(
            thinking=False, vision=True, multimodal=True,
            function_calling=True, json_mode=True
        ),
        description="Latest GPT-5 chat variant",
        released="2025-05",
    ),
    # GPT-5.2 series (December 2025)
    "gpt-5.2": ModelInfo(
        id="gpt-5.2",
        display_name="GPT-5.2 Thinking",
        provider="openai",
        max_output_tokens=16384,
        context_window=128000,
        capabilities=ModelCapabilities(
            thinking=True, vision=True, multimodal=True,
            function_calling=True, json_mode=True
        ),
        description="GPT-5.2 with reasoning support",
        released="2025-12",
    ),
    "gpt-5.2-chat-latest": ModelInfo(
        id="gpt-5.2-chat-latest",
        display_name="GPT-5.2 Instant",
        provider="openai",
        max_output_tokens=16384,
        context_window=128000,
        capabilities=ModelCapabilities(
            thinking=False, vision=True, multimodal=True,
            function_calling=True, json_mode=True
        ),
        description="Fast, cheap GPT-5.2 for quick tasks",
        released="2025-12",
    ),
    "gpt-5.2-pro": ModelInfo(
        id="gpt-5.2-pro",
        display_name="GPT-5.2 Pro",
        provider="openai",
        max_output_tokens=32768,
        context_window=200000,
        capabilities=ModelCapabilities(
            thinking=True, vision=True, multimodal=True,
            function_calling=True, json_mode=True
        ),
        description="Maximum capability GPT-5.2",
        released="2025-12",
    ),
    "o3": ModelInfo(
        id="o3",
        display_name="o3",
        provider="openai",
        max_output_tokens=100000,
        context_window=200000,
        capabilities=ModelCapabilities(
            thinking=True, vision=True, multimodal=True,
            function_calling=True, json_mode=True
        ),
        description="OpenAI reasoning model with extended thinking",
        released="2025-04",
    ),
    "o3-pro": ModelInfo(
        id="o3-pro",
        display_name="o3 Pro",
        provider="openai",
        max_output_tokens=100000,
        context_window=200000,
        capabilities=ModelCapabilities(
            thinking=True, vision=True, multimodal=True,
            function_calling=True, json_mode=True
        ),
        description="Enhanced o3 with more compute budget",
        released="2025-04",
    ),
    "o3-mini": ModelInfo(
        id="o3-mini",
        display_name="o3 Mini",
        provider="openai",
        max_output_tokens=100000,
        context_window=200000,
        capabilities=ModelCapabilities(
            thinking=True, vision=False, multimodal=False,
            function_calling=True, json_mode=True
        ),
        description="Smaller, faster reasoning model",
        released="2025-01",
    ),
    "o4-mini": ModelInfo(
        id="o4-mini",
        display_name="o4 Mini",
        provider="openai",
        max_output_tokens=100000,
        context_window=200000,
        capabilities=ModelCapabilities(
            thinking=True, vision=True, multimodal=True,
            function_calling=True, json_mode=True
        ),
        description="Latest mini reasoning model",
        released="2025-04",
    ),
    "o1": ModelInfo(
        id="o1",
        display_name="o1",
        provider="openai",
        max_output_tokens=100000,
        context_window=200000,
        capabilities=ModelCapabilities(
            thinking=True, vision=True, multimodal=True,
            function_calling=True, json_mode=True
        ),
        description="First-gen reasoning model",
        released="2024-12",
    ),
    "o1-pro": ModelInfo(
        id="o1-pro",
        display_name="o1 Pro",
        provider="openai",
        max_output_tokens=100000,
        context_window=200000,
        capabilities=ModelCapabilities(
            thinking=True, vision=True, multimodal=True,
            function_calling=True, json_mode=True
        ),
        description="Enhanced o1 with more compute",
        released="2024-12",
    ),
    "gpt-4.1": ModelInfo(
        id="gpt-4.1",
        display_name="GPT-4.1",
        provider="openai",
        max_output_tokens=32768,
        context_window=1000000,
        capabilities=ModelCapabilities(
            thinking=False, vision=True, multimodal=True,
            function_calling=True, json_mode=True
        ),
        description="GPT-4.1 with 1M context",
        released="2025-04",
    ),
    "gpt-4.1-mini": ModelInfo(
        id="gpt-4.1-mini",
        display_name="GPT-4.1 Mini",
        provider="openai",
        max_output_tokens=32768,
        context_window=1000000,
        capabilities=ModelCapabilities(
            thinking=False, vision=True, multimodal=True,
            function_calling=True, json_mode=True
        ),
        description="Smaller GPT-4.1 variant",
        released="2025-04",
    ),
    "gpt-4.1-nano": ModelInfo(
        id="gpt-4.1-nano",
        display_name="GPT-4.1 Nano",
        provider="openai",
        max_output_tokens=16384,
        context_window=128000,
        capabilities=ModelCapabilities(
            thinking=False, vision=False, multimodal=False,
            function_calling=True, json_mode=True
        ),
        description="Fastest GPT-4.1 variant",
        released="2025-04",
    ),
    "gpt-4o": ModelInfo(
        id="gpt-4o",
        display_name="GPT-4o",
        provider="openai",
        max_output_tokens=16384,
        context_window=128000,
        capabilities=ModelCapabilities(
            thinking=False, vision=True, multimodal=True,
            function_calling=True, json_mode=True
        ),
        description="GPT-4 Omni - fast multimodal",
        released="2024-05",
    ),
    "gpt-4o-mini": ModelInfo(
        id="gpt-4o-mini",
        display_name="GPT-4o Mini",
        provider="openai",
        max_output_tokens=16384,
        context_window=128000,
        capabilities=ModelCapabilities(
            thinking=False, vision=True, multimodal=True,
            function_calling=True, json_mode=True
        ),
        description="Smaller GPT-4o variant",
        released="2024-07",
    ),

    # -------------------------------------------------------------------------
    # Anthropic Models
    # -------------------------------------------------------------------------
    "claude-opus-4-6": ModelInfo(
        id="claude-opus-4-6",
        display_name="Claude Opus 4.6",
        provider="anthropic",
        max_output_tokens=128000,
        context_window=200000,
        capabilities=ModelCapabilities(
            thinking=True, vision=True, multimodal=True,
            function_calling=True, json_mode=True
        ),
        description="Most capable Claude model with adaptive thinking (Feb 2026)",
        released="2026-02",
    ),
    "claude-opus-4-5-20251101": ModelInfo(
        id="claude-opus-4-5-20251101",
        display_name="Claude Opus 4.5",
        provider="anthropic",
        max_output_tokens=64000,
        context_window=200000,
        capabilities=ModelCapabilities(
            thinking=True, vision=True, multimodal=True,
            function_calling=True, json_mode=True
        ),
        description="Most capable Claude model (Nov 2025)",
        released="2025-11",
    ),
    "claude-sonnet-4-6": ModelInfo(
        id="claude-sonnet-4-6",
        display_name="Claude Sonnet 4.5",
        provider="anthropic",
        max_output_tokens=64000,
        context_window=200000,
        capabilities=ModelCapabilities(
            thinking=True, vision=True, multimodal=True,
            function_calling=True, json_mode=True
        ),
        description="Balanced Claude 4.5 model",
        released="2025-09",
    ),
    "claude-opus-4-20250514": ModelInfo(
        id="claude-opus-4-20250514",
        display_name="Claude Opus 4",
        provider="anthropic",
        max_output_tokens=64000,
        context_window=200000,
        capabilities=ModelCapabilities(
            thinking=True, vision=True, multimodal=True,
            function_calling=True, json_mode=True
        ),
        description="Claude 4 Opus with thinking",
        released="2025-05",
    ),
    "claude-sonnet-4-6": ModelInfo(
        id="claude-sonnet-4-6",
        display_name="Claude Sonnet 4",
        provider="anthropic",
        max_output_tokens=64000,
        context_window=200000,
        capabilities=ModelCapabilities(
            thinking=True, vision=True, multimodal=True,
            function_calling=True, json_mode=True
        ),
        description="Claude 4 Sonnet with thinking",
        released="2025-05",
    ),
    "claude-sonnet-4-6": ModelInfo(
        id="claude-sonnet-4-6",
        display_name="Claude 3.5 Sonnet",
        provider="anthropic",
        max_output_tokens=8192,
        context_window=200000,
        capabilities=ModelCapabilities(
            thinking=False, vision=True, multimodal=True,
            function_calling=True, json_mode=True
        ),
        description="Claude 3.5 Sonnet (Oct 2024)",
        released="2024-10",
    ),
    "claude-haiku-4-5-20251001": ModelInfo(
        id="claude-haiku-4-5-20251001",
        display_name="Claude 3.5 Haiku",
        provider="anthropic",
        max_output_tokens=8192,
        context_window=200000,
        capabilities=ModelCapabilities(
            thinking=False, vision=True, multimodal=True,
            function_calling=True, json_mode=True
        ),
        description="Fast Claude 3.5 model",
        released="2024-10",
    ),

    # -------------------------------------------------------------------------
    # Google Models
    # -------------------------------------------------------------------------
    "gemini-3": ModelInfo(
        id="gemini-3",
        display_name="Gemini 3",
        provider="google",
        max_output_tokens=65536,
        context_window=1000000,
        capabilities=ModelCapabilities(
            thinking=True, vision=True, multimodal=True,
            function_calling=True, json_mode=True
        ),
        description="Google's most intelligent model (Nov 2025)",
        released="2025-11",
    ),
    "gemini-2.5-pro": ModelInfo(
        id="gemini-2.5-pro",
        display_name="Gemini 2.5 Pro",
        provider="google",
        max_output_tokens=65536,
        context_window=1000000,
        capabilities=ModelCapabilities(
            thinking=True, vision=True, multimodal=True,
            function_calling=True, json_mode=True
        ),
        description="Gemini 2.5 Pro with thinking",
        released="2025-03",
    ),
    "gemini-2.5-flash": ModelInfo(
        id="gemini-2.5-flash",
        display_name="Gemini 2.5 Flash",
        provider="google",
        max_output_tokens=65536,
        context_window=1000000,
        capabilities=ModelCapabilities(
            thinking=True, vision=True, multimodal=True,
            function_calling=True, json_mode=True
        ),
        description="Fast Gemini 2.5 with thinking",
        released="2025-03",
    ),
    "gemini-2.5-flash-lite": ModelInfo(
        id="gemini-2.5-flash-lite",
        display_name="Gemini 2.5 Flash Lite",
        provider="google",
        max_output_tokens=65536,
        context_window=1000000,
        capabilities=ModelCapabilities(
            thinking=True, vision=True, multimodal=True,
            function_calling=True, json_mode=True
        ),
        description="Fastest/cheapest Gemini 2.5",
        released="2025-03",
    ),
    "gemini-2.0-pro": ModelInfo(
        id="gemini-2.0-pro",
        display_name="Gemini 2.0 Pro",
        provider="google",
        max_output_tokens=8192,
        context_window=2000000,
        capabilities=ModelCapabilities(
            thinking=False, vision=True, multimodal=True,
            function_calling=True, json_mode=True
        ),
        description="Gemini 2.0 Pro (2M context)",
        released="2024-12",
    ),
    "gemini-2.0-flash": ModelInfo(
        id="gemini-2.0-flash",
        display_name="Gemini 2.0 Flash",
        provider="google",
        max_output_tokens=8192,
        context_window=1000000,
        capabilities=ModelCapabilities(
            thinking=False, vision=True, multimodal=True,
            function_calling=True, json_mode=True
        ),
        description="Fast Gemini 2.0",
        released="2024-12",
    ),
    "gemini-2.0-flash-lite": ModelInfo(
        id="gemini-2.0-flash-lite",
        display_name="Gemini 2.0 Flash Lite",
        provider="google",
        max_output_tokens=8192,
        context_window=1000000,
        capabilities=ModelCapabilities(
            thinking=False, vision=True, multimodal=True,
            function_calling=True, json_mode=True
        ),
        description="Fastest Gemini 2.0",
        released="2024-12",
    ),
    "gemini-1.5-pro": ModelInfo(
        id="gemini-1.5-pro",
        display_name="Gemini 1.5 Pro",
        provider="google",
        max_output_tokens=8192,
        context_window=2000000,
        capabilities=ModelCapabilities(
            thinking=False, vision=True, multimodal=True,
            function_calling=True, json_mode=True
        ),
        description="Gemini 1.5 Pro (legacy)",
        released="2024-02",
    ),
    "gemini-1.5-flash": ModelInfo(
        id="gemini-1.5-flash",
        display_name="Gemini 1.5 Flash",
        provider="google",
        max_output_tokens=8192,
        context_window=1000000,
        capabilities=ModelCapabilities(
            thinking=False, vision=True, multimodal=True,
            function_calling=True, json_mode=True
        ),
        description="Gemini 1.5 Flash (legacy)",
        released="2024-05",
    ),
}


# ============================================================================
# Runtime State
# ============================================================================

# These get populated from file or defaults
_providers: Dict[str, LLMProvider] = {}
_models: Dict[str, ModelInfo] = {}
_last_updated: Optional[datetime] = None


def _ensure_data_dir():
    """Ensure the data directory exists."""
    MODELS_FILE.parent.mkdir(parents=True, exist_ok=True)


def _load_from_file() -> bool:
    """Load model data from JSON file. Returns True if loaded successfully."""
    global _providers, _models, _last_updated

    if not MODELS_FILE.exists():
        return False

    try:
        with open(MODELS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)

        # Load providers
        _providers = {}
        for pid, pdata in data.get("providers", {}).items():
            _providers[pid] = LLMProvider(
                id=pdata["id"],
                display_name=pdata["display_name"],
                models=pdata.get("models", []),
                enabled=pdata.get("enabled", True),
                api_key_env=pdata.get("api_key_env", ""),
                prefix=pdata.get("prefix", ""),
                website=pdata.get("website", ""),
            )

        # Load models
        _models = {}
        for mid, mdata in data.get("models", {}).items():
            caps_data = mdata.get("capabilities", {})
            caps = ModelCapabilities(
                thinking=caps_data.get("thinking", False),
                vision=caps_data.get("vision", False),
                multimodal=caps_data.get("multimodal", False),
                function_calling=caps_data.get("function_calling", False),
                json_mode=caps_data.get("json_mode", False),
                streaming=caps_data.get("streaming", True),
                code_execution=caps_data.get("code_execution", False),
                web_search=caps_data.get("web_search", False),
            )
            _models[mid] = ModelInfo(
                id=mdata["id"],
                display_name=mdata["display_name"],
                provider=mdata["provider"],
                max_output_tokens=mdata.get("max_output_tokens", 4096),
                context_window=mdata.get("context_window", 128000),
                capabilities=caps,
                description=mdata.get("description", ""),
                released=mdata.get("released", ""),
                deprecated=mdata.get("deprecated", False),
                notes=mdata.get("notes", ""),
            )

        # Load metadata
        if "last_updated" in data:
            _last_updated = datetime.fromisoformat(data["last_updated"])

        log.info(f"Loaded {len(_providers)} providers and {len(_models)} models from {MODELS_FILE}")
        return True

    except Exception as e:
        log.warning(f"Failed to load models from file: {e}")
        return False


def _save_to_file() -> bool:
    """Save current model data to JSON file. Returns True if saved successfully."""
    global _last_updated

    try:
        _ensure_data_dir()
        _last_updated = datetime.now()

        # Convert to serializable format
        data = {
            "last_updated": _last_updated.isoformat(),
            "providers": {},
            "models": {},
        }

        for pid, provider in _providers.items():
            data["providers"][pid] = {
                "id": provider.id,
                "display_name": provider.display_name,
                "models": provider.models,
                "enabled": provider.enabled,
                "api_key_env": provider.api_key_env,
                "prefix": provider.prefix,
                "website": provider.website,
            }

        for mid, model in _models.items():
            data["models"][mid] = {
                "id": model.id,
                "display_name": model.display_name,
                "provider": model.provider,
                "max_output_tokens": model.max_output_tokens,
                "context_window": model.context_window,
                "capabilities": asdict(model.capabilities),
                "description": model.description,
                "released": model.released,
                "deprecated": model.deprecated,
                "notes": model.notes,
            }

        with open(MODELS_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)

        log.info(f"Saved {len(_providers)} providers and {len(_models)} models to {MODELS_FILE}")
        return True

    except Exception as e:
        log.error(f"Failed to save models to file: {e}")
        return False


def _init_defaults():
    """Initialize with default providers and models."""
    global _providers, _models, _last_updated
    _providers = {k: LLMProvider(**asdict(v)) for k, v in DEFAULT_PROVIDERS.items()}
    _models = {}
    for k, v in DEFAULT_MODELS.items():
        caps = ModelCapabilities(**asdict(v.capabilities))
        _models[k] = ModelInfo(
            id=v.id,
            display_name=v.display_name,
            provider=v.provider,
            max_output_tokens=v.max_output_tokens,
            context_window=v.context_window,
            capabilities=caps,
            description=v.description,
            released=v.released,
            deprecated=v.deprecated,
            notes=v.notes,
        )
    _last_updated = datetime.now()
    log.info(f"Initialized with {len(_providers)} default providers and {len(_models)} models")


_auto_sync_attempted = False


def ensure_loaded():
    """Ensure model data is loaded (from file or defaults).

    On first access per process, if the cached catalog is older than 24 hours,
    syncs from the model registry. The registry client never raises (it falls
    back to its bundled snapshot), and the sync itself is best-effort.
    """
    global _auto_sync_attempted

    if not _providers or not _models:
        if not _load_from_file():
            _init_defaults()
            _save_to_file()

    if not _auto_sync_attempted:
        _auto_sync_attempted = True
        stale = _last_updated is None or (datetime.now() - _last_updated) > timedelta(hours=24)
        if stale:
            try:
                refresh_models_from_registry()
            except Exception as e:
                log.warning(f"Auto-sync from model registry failed (using cached catalog): {e}")


# ============================================================================
# Public API
# ============================================================================

def get_all_providers() -> List[LLMProvider]:
    """Get all LLM providers."""
    ensure_loaded()
    return list(_providers.values())


def get_provider(provider_id: str) -> Optional[LLMProvider]:
    """Get a specific provider by ID."""
    ensure_loaded()
    return _providers.get(provider_id.lower())


def get_all_models() -> List[ModelInfo]:
    """Get all model information."""
    ensure_loaded()
    return list(_models.values())


def get_model(model_id: str) -> Optional[ModelInfo]:
    """Get information about a specific model."""
    ensure_loaded()
    return _models.get(model_id)


def get_models_by_provider(provider_id: str) -> List[ModelInfo]:
    """Get all models for a provider."""
    ensure_loaded()
    provider = _providers.get(provider_id.lower())
    if not provider:
        return []
    return [_models[mid] for mid in provider.models if mid in _models]


def _query_matches(query: str, text: str) -> bool:
    """Whether ``text`` matches a model search query.

    The query is plain text, matched case-insensitively anywhere in ``text``.
    ``*`` stands for any run of characters, a leading ``^`` anchors the
    query to the start and a trailing ``$`` to the end. Nothing else is
    special. Matching walks the text once per ``*``-separated piece with
    ``str.find``, so its cost stays linear in the query and the text."""
    query, text = query.lower(), text.lower()
    anchored_start = query.startswith("^")
    anchored_end = query.endswith("$") and len(query) > (1 if anchored_start else 0)
    if anchored_start:
        query = query[1:]
    if anchored_end:
        query = query[:-1]
    pieces = query.split("*")
    if len(pieces) == 1:
        if anchored_start and anchored_end:
            return text == query
        if anchored_start:
            return text.startswith(query)
        if anchored_end:
            return text.endswith(query)
        return query in text

    first, middle, last = pieces[0], pieces[1:-1], pieces[-1]
    if anchored_start:
        if not text.startswith(first):
            return False
        pos = len(first)
    else:
        found = text.find(first)
        if found < 0:
            return False
        pos = found + len(first)
    for piece in middle:
        found = text.find(piece, pos)
        if found < 0:
            return False
        pos = found + len(piece)
    if anchored_end:
        return text.endswith(last) and len(text) - len(last) >= pos
    return text.find(last, pos) >= 0


def search_models(
    pattern: str,
    provider_id: Optional[str] = None,
    capability: Optional[str] = None,
) -> List[ModelInfo]:
    """
    Search models by a plain-text query.

    Args:
        pattern: Text to find in the model ID or display name, ignoring
            case. ``*`` matches any run of characters; a leading ``^`` or
            trailing ``$`` anchors the query (see :func:`_query_matches`).
            The query never reaches a regex engine.
        provider_id: Optional provider filter
        capability: Optional capability filter (e.g., "thinking", "vision")

    Returns:
        List of matching ModelInfo objects
    """
    ensure_loaded()

    results = []
    for model in _models.values():
        if provider_id and model.provider.lower() != provider_id.lower():
            continue
        if capability and not getattr(model.capabilities, capability, None):
            continue
        if _query_matches(pattern, model.id) or _query_matches(pattern, model.display_name):
            results.append(model)
    return results

def get_models_with_capability(capability: str) -> List[ModelInfo]:
    """Get all models with a specific capability."""
    ensure_loaded()
    results = []
    for model in _models.values():
        if getattr(model.capabilities, capability, False):
            results.append(model)
    return results


def get_last_updated() -> Optional[datetime]:
    """Get when the model list was last updated."""
    ensure_loaded()
    return _last_updated


def get_capabilities_list() -> List[str]:
    """Get list of all capability names."""
    return [
        "thinking",
        "vision",
        "multimodal",
        "function_calling",
        "json_mode",
        "streaming",
        "code_execution",
        "web_search",
    ]


def fit_model_table(
    models: List[ModelInfo],
    budget: int,
    full_width: bool = False,
) -> Tuple[str, int]:
    """The longest :func:`format_model_table` of the first models in
    ``models`` that fits in ``budget`` characters, and how many models it
    shows. Shows at least one model, so the caller can still say how many
    more there are."""
    table = format_model_table(models, full_width=full_width)
    if len(table) <= budget or len(models) <= 1:
        return table, len(models)
    low, high = 1, len(models) - 1  # find the most rows that fit
    while low < high:
        mid = (low + high + 1) // 2
        if len(format_model_table(models[:mid], full_width=full_width)) <= budget:
            low = mid
        else:
            high = mid - 1
    return format_model_table(models[:low], full_width=full_width), low


def format_model_table(
    models: List[ModelInfo],
    show_capabilities: bool = True,
    full_width: bool = False
) -> str:
    """
    Format models as a text table for Discord display.

    Args:
        models: List of models to display
        show_capabilities: Whether to show capability columns
        full_width: If True, show full model ID and description without truncation

    Returns:
        Formatted table string
    """
    if not models:
        return "No models found."

    lines = []

    if show_capabilities:
        if full_width:
            # Full width: show display name, model ID, description, and capabilities
            lines.append("```")
            lines.append(f"{'Display Name':<25} {'Model ID':<30} {'Description':<40} {'Think':>5} {'Vis':>4} {'Ctx':>8}")
            lines.append("-" * 120)

            for m in models:
                think = "Yes" if m.capabilities.thinking else "-"
                vision = "Yes" if m.capabilities.vision else "-"
                ctx = f"{m.context_window // 1000}K"
                desc = m.description[:40] if m.description else "-"
                lines.append(f"{m.display_name:<25} {m.id:<30} {desc:<40} {think:>5} {vision:>4} {ctx:>8}")
            lines.append("```")
        else:
            # Standard width: compact display
            lines.append("```")
            lines.append(f"{'Model':<22} {'ID':<28} {'Think':>5} {'Vis':>4} {'Ctx':>8}")
            lines.append("-" * 75)

            for m in models:
                think = "Yes" if m.capabilities.thinking else "-"
                vision = "Yes" if m.capabilities.vision else "-"
                ctx = f"{m.context_window // 1000}K"
                # Truncate display name if needed
                name = m.display_name[:20] + ".." if len(m.display_name) > 22 else m.display_name
                # Show model ID (truncate if too long)
                mid = m.id[:26] + ".." if len(m.id) > 28 else m.id
                lines.append(f"{name:<22} {mid:<28} {think:>5} {vision:>4} {ctx:>8}")
            lines.append("```")
    else:
        # Simple list with ID and description
        lines.append("```")
        for m in models:
            desc = f" - {m.description}" if m.description else ""
            if full_width:
                lines.append(f"{m.display_name} ({m.id}){desc}")
            else:
                # Truncate for compact display
                text = f"{m.display_name} ({m.id})"
                if len(text) > 50:
                    text = text[:48] + ".."
                lines.append(text)
        lines.append("```")

    return "\n".join(lines)


def format_capabilities_table() -> str:
    """Format the capabilities reference as a table."""
    lines = [
        "**LLM Capabilities Reference**",
        "```",
        f"{'Capability':<18} {'Description'}",
        "-" * 50,
        f"{'thinking':<18} Extended reasoning (o-series, Claude 4+, Gemini 2.5)",
        f"{'vision':<18} Image input support",
        f"{'multimodal':<18} Combined text/image/audio",
        f"{'function_calling':<18} Native tool/function support",
        f"{'json_mode':<18} Structured JSON output",
        f"{'streaming':<18} Streaming response support",
        f"{'code_execution':<18} Can execute code",
        f"{'web_search':<18} Built-in web search",
        "```",
    ]
    return "\n".join(lines)


# Registry provider key -> local provider id (the bot calls Google's provider "google")
_REGISTRY_PROVIDER_MAP = {
    "openai": "openai",
    "anthropic": "anthropic",
    "gemini": "google",
}

# Modes that are usable as conversational chat models. The registry publishes
# litellm's `mode` per model; tts/transcribe/image/embedding variants are
# excluded from the catalog. "responses" covers responses-API-only models
# like gpt-pro.
_CONVERSATIONAL_MODES = {"chat", "responses"}

# Family display order per registry provider — family heads lead each
# provider's model list (the registry's `available` lists are alphabetical).
_FAMILY_ORDER = {
    "anthropic": ["opus", "sonnet", "haiku"],
    "openai": ["gpt", "gpt-mini", "gpt-nano", "gpt-pro", "chat"],
    "gemini": ["pro", "flash", "flash-lite"],
}


def _display_name_from_id(model_id: str) -> str:
    """Derive a human-readable display name from a model ID."""
    mid = model_id
    date_suffix = ""
    m = re.search(r"-(\d{8})$", mid)
    if m:
        d = m.group(1)
        date_suffix = f" ({d[:4]}-{d[4:6]}-{d[6:]})"
        mid = mid[: m.start()]

    if mid.startswith("claude-"):
        words, nums = [], []
        for part in mid.split("-")[1:]:
            (nums if part.isdigit() else words).append(part)
        name = "Claude " + " ".join(w.capitalize() for w in words)
        if nums:
            name += " " + ".".join(nums)
        return name + date_suffix
    if mid.startswith("gpt-"):
        rest = mid[4:].split("-")
        name = "GPT-" + rest[0]
        if len(rest) > 1:
            name += " " + " ".join(w.capitalize() for w in rest[1:])
        return name + date_suffix
    if re.match(r"^o\d", mid):
        parts = mid.split("-")
        name = parts[0]
        if len(parts) > 1:
            name += " " + " ".join(w.capitalize() for w in parts[1:])
        return name + date_suffix
    if mid.startswith("gemini-"):
        parts = mid.split("-")[1:]
        return "Gemini " + " ".join(p if p[0].isdigit() else p.capitalize() for p in parts) + date_suffix
    return " ".join(w.capitalize() for w in mid.split("-")) + date_suffix


def refresh_models_from_registry() -> Dict[str, Any]:
    """
    Sync the model catalog from the ChameleonLabs model registry.

    Model IDs come from the registry's curated `available` lists; per-model
    capabilities (vision, reasoning, function calling, max output, context
    window, mode) come from the registry's `capabilities` map. Deterministic
    and offline-safe: the registry client serves its cache or the bundled
    snapshot when the network is unavailable, so this never raises for
    network reasons.

    Returns:
        Dict with refresh results (same shape the /llm models_refresh
        command renders: success, providers_checked, models_added,
        models_updated, errors).
    """
    global _providers, _models

    results = {
        "success": False,
        "providers_checked": [],
        "models_added": [],
        "models_updated": [],
        "errors": [],
    }

    ensure_loaded()

    try:
        registry = get_registry()
    except Exception as e:
        log.warning("Model registry unavailable: %s", e, exc_info=True)
        results["errors"].append(f"model registry unavailable ({type(e).__name__})")
        return results

    caps_map = registry.get("capabilities", {}) or {}
    available = registry.get("available", {}) or {}
    families = registry.get("families", {}) or {}

    for reg_provider, model_ids in available.items():
        provider_id = _REGISTRY_PROVIDER_MAP.get(reg_provider)
        if not provider_id or provider_id not in _providers:
            continue
        results["providers_checked"].append(provider_id)

        provider_families = families.get(reg_provider, {}) or {}
        family_heads = set(provider_families.values())

        kept: List[str] = []
        for model_id in model_ids:
            caps = caps_map.get(model_id) or {}
            mode = caps.get("mode")
            # Models without a published mode are kept only when they head a
            # family (e.g. "chat-latest") — unknown non-family IDs may be
            # image/audio models.
            if mode is None:
                if model_id not in family_heads:
                    continue
            elif mode not in _CONVERSATIONAL_MODES:
                continue
            kept.append(model_id)

            existing = _models.get(model_id)
            capabilities = ModelCapabilities(
                thinking=bool(caps.get("supports_reasoning", existing.capabilities.thinking if existing else False)),
                vision=bool(caps.get("supports_vision", existing.capabilities.vision if existing else False)),
                multimodal=bool(caps.get("supports_vision", existing.capabilities.multimodal if existing else False)),
                function_calling=bool(caps.get("supports_function_calling", existing.capabilities.function_calling if existing else True)),
                json_mode=bool(caps.get("supports_function_calling", existing.capabilities.json_mode if existing else True)),
                streaming=existing.capabilities.streaming if existing else True,
                code_execution=existing.capabilities.code_execution if existing else False,
                web_search=existing.capabilities.web_search if existing else False,
            )

            if existing:
                existing.capabilities = capabilities
                existing.display_name = _display_name_from_id(model_id)
                if caps.get("max_output_tokens"):
                    existing.max_output_tokens = int(caps["max_output_tokens"])
                if caps.get("context_window"):
                    existing.context_window = int(caps["context_window"])
                existing.deprecated = False
                results["models_updated"].append(model_id)
            else:
                _models[model_id] = ModelInfo(
                    id=model_id,
                    display_name=_display_name_from_id(model_id),
                    provider=provider_id,
                    max_output_tokens=int(caps.get("max_output_tokens") or 4096),
                    context_window=int(caps.get("context_window") or 128000),
                    capabilities=capabilities,
                    description=f"Added from model registry {datetime.now().strftime('%Y-%m-%d')}",
                )
                results["models_added"].append(model_id)

        # Family heads first (in family order), then the rest alphabetically.
        heads = [provider_families[f] for f in _FAMILY_ORDER.get(reg_provider, [])
                 if provider_families.get(f) in kept]
        rest = sorted(mid for mid in kept if mid not in heads)
        _providers[provider_id].models = heads + rest

        # Catalog entries the registry no longer lists are marked deprecated
        # (not deleted — sessions may still reference them).
        kept_set = set(kept)
        for mid, info in _models.items():
            if info.provider == provider_id and mid not in kept_set:
                info.deprecated = True

    if results["providers_checked"]:
        _save_to_file()
        results["success"] = True
    else:
        results["errors"].append("registry returned no recognized providers")

    return results


async def refresh_models_from_web(llm_client: Any) -> Dict[str, Any]:
    """
    Refresh model information (legacy entry point).

    Historically this asked an LLM to web-search for current models and
    parsed JSON out of the response. It now delegates to the deterministic
    model-registry sync; the llm_client argument is accepted for backward
    compatibility and ignored.
    """
    return refresh_models_from_registry()


# ============================================================================
# Backward Compatibility Layer
# (Preserve old API from original llm_models.py)
# ============================================================================

# Legacy LLM_MODELS dict for backward compatibility
LLM_MODELS = {
    "openai": [
        "gpt-5", "gpt-5-chat-latest",
        "gpt-5.2", "gpt-5.2-chat-latest", "gpt-5.2-pro",
        "o3", "o3-pro", "o3-mini", "o4-mini",
        "o1", "o1-pro", "gpt-4.1", "gpt-4.1-mini", "gpt-4.1-nano",
        "gpt-4o", "gpt-4o-mini",
    ],
    "anthropic": [
        "claude-opus-4-8", "claude-opus-4-6",
        "claude-opus-4-5-20251101",
        "claude-opus-4-20250514", "claude-sonnet-4-6",
        "claude-haiku-4-5-20251001",
    ],
    "google": [
        "gemini-3",
        "gemini-2.5-pro", "gemini-2.5-flash", "gemini-2.5-flash-lite",
        "gemini-2.0-pro", "gemini-2.0-flash", "gemini-2.0-flash-lite",
        "gemini-1.5-pro", "gemini-1.5-flash",
    ],
}

PROVIDER_ALIASES = {
    "gemini": "google",
}


def normalize_provider(provider: str) -> str:
    """Normalize provider name (handle aliases)."""
    if not provider:
        return provider
    provider = provider.lower().strip()
    return PROVIDER_ALIASES.get(provider, provider)


def resolve_provider_filter(text: Optional[str]) -> Optional[str]:
    """If text names a provider (full name or a >=3-char prefix, optional
    trailing '/'), return the autocomplete provider id ('gemini' for google).

    Lets users type e.g. "anthropic" in a model picker to mean "show me
    Anthropic models" — a plain substring match would hide them all, since
    Anthropic model ids are claude-*, not anthropic-*.
    """
    t = (text or "").lower().strip().rstrip("/")
    if len(t) < 3:
        return None
    for name in ("anthropic", "openai", "google", "gemini"):
        if name.startswith(t):
            return "gemini" if name in ("google", "gemini") else name
    return None


def get_models_for_provider(provider: str) -> List[str]:
    """Get list of valid models for a provider (legacy API)."""
    ensure_loaded()
    provider = normalize_provider(provider)
    p = _providers.get(provider)
    return p.models if p else []


def is_valid_provider(provider: str) -> bool:
    """Check if provider is valid."""
    ensure_loaded()
    provider = normalize_provider(provider)
    return provider in _providers


def is_valid_model(provider: str, model: str) -> bool:
    """Check if model is valid for the given provider."""
    ensure_loaded()
    provider = normalize_provider(provider)
    p = _providers.get(provider)
    return model in p.models if p else False


def validate_provider_model(provider: str, model: str) -> Tuple[bool, str]:
    """Validate provider/model combination."""
    if not provider:
        return False, "Provider is required"

    provider = normalize_provider(provider)

    if not is_valid_provider(provider):
        valid_providers = ", ".join(sorted(_providers.keys()))
        return False, f"Invalid provider '{provider}'. Valid providers: {valid_providers}"

    if not model:
        return False, "Model is required"

    if not is_valid_model(provider, model):
        valid_models = get_models_for_provider(provider)
        models_str = ", ".join(valid_models[:5])
        if len(valid_models) > 5:
            models_str += f", ... ({len(valid_models)} total)"
        return False, f"Invalid model '{model}' for provider '{provider}'. Valid models: {models_str}"

    return True, ""
