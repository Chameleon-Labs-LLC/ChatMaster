"""Personality model overrides may only route to supported providers.

A guild moderator sets a personality's model_override, and litellm sends a
"provider/model" string to that provider's endpoint ("ollama/x" connects to
localhost:11434). The bot's HTTP client (httpx, via litellm) then decodes
whatever that endpoint returns, and httpx's decoders have two no-fix
advisories (SNYK-PYTHON-HTTPX-23352778 / -23352826). Overrides are limited
to OpenAI, Anthropic and Gemini/Google, with no URL.
"""
from __future__ import annotations

import copy

import pytest

from app import multi_llm_pool as pool_mod
from app.model_config import is_allowed_model_override, safe_model_override


@pytest.mark.parametrize(
    "model",
    [
        "anthropic/opus",            # family ref
        "openai/gpt-5",
        "gemini/gemini-2.5-flash",
        "google/gemini-2.5-flash",   # ChatMaster's own provider name
        "gemini-2.5-flash",          # bare; resolves to gemini/
        "claude-opus-4-5",           # bare; litellm infers the provider
        "gpt-5",
    ],
)
def test_supported_overrides_are_allowed(model):
    assert is_allowed_model_override(model)
    assert safe_model_override(model) == model


@pytest.mark.parametrize(
    "model",
    [
        "huggingface/https://attacker.example",
        "https://attacker.example/v1",
        "ollama/llama3",
        "hosted_vllm/x",
        "openai_like/x",
        "xai/grok-4",
        "vertex_ai/gemini-2.5-flash",
        "anthropic/claude http://x",
        # Bare ids litellm routes to other providers from its own tables
        "anthropic.claude-3-sonnet-20240229-v1:0",   # Bedrock
        "amazon.titan-text-express-v1",              # Bedrock
        "command-r",
        "grok-3",
        "deepseek-chat",
        "no-such-model-xyz",                         # litellm can't route it
        "",
        "   ",
        None,
    ],
)
def test_unsupported_overrides_are_refused(model):
    assert not is_allowed_model_override(model)
    assert safe_model_override(model) is None


def test_padded_override_is_used_stripped():
    assert is_allowed_model_override("  openai/gpt-5 ")
    assert safe_model_override("  openai/gpt-5 ") == "openai/gpt-5"


def _pool_with_base_settings():
    class _Settings:
        model = "anthropic/claude-default"

    pool = object.__new__(pool_mod.MultiLLMPool)
    pool.settings = _Settings()
    return pool


@pytest.mark.asyncio
async def test_pool_ignores_a_disallowed_stored_override(monkeypatch):
    seen = []
    monkeypatch.setattr(pool_mod, "LLMClient", lambda settings: seen.append(copy.copy(settings)) or settings)
    pool = _pool_with_base_settings()

    p = pool_mod.PersonalityConfig(id=1, name="x", system_prompt="", model_override="ollama/llama3")
    await pool._get_personality_client(p)

    assert seen[-1].model == "anthropic/claude-default"


@pytest.mark.asyncio
async def test_pool_applies_an_allowed_override(monkeypatch):
    seen = []
    monkeypatch.setattr(pool_mod, "LLMClient", lambda settings: seen.append(copy.copy(settings)) or settings)
    pool = _pool_with_base_settings()

    p = pool_mod.PersonalityConfig(id=1, name="x", system_prompt="", model_override="openai/gpt-5")
    await pool._get_personality_client(p)

    assert seen[-1].model == "openai/gpt-5"
