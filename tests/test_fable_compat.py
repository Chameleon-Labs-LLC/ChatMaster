"""Tests for Anthropic 4.7+/Fable 5 API compatibility.

These models removed sampling params (`temperature` returns a 400) and reject
`thinking.type.enabled` (litellm's reasoning_effort translation) — thinking
must be adaptive, with depth controlled via output_config.effort.
"""

import pytest

from app.model_config import (
    get_model_config,
    get_thinking_params,
    _model_supports_temperature,
)
from tests.test_model_families import _make_settings


class TestSupportsTemperature:
    def test_fable_rejects_temperature(self):
        assert get_model_config("claude-fable-5").supports_temperature is False
        assert get_model_config("anthropic/claude-fable-5").supports_temperature is False

    def test_opus_4_7_and_4_8_reject_temperature(self):
        assert get_model_config("claude-opus-4-7").supports_temperature is False
        assert get_model_config("anthropic/claude-opus-4-8").supports_temperature is False

    def test_opus_4_6_and_sonnet_still_accept_temperature(self):
        assert get_model_config("claude-opus-4-6").supports_temperature is True
        assert get_model_config("claude-sonnet-4-6").supports_temperature is True

    def test_openai_and_google_unaffected(self):
        assert get_model_config("gpt-5").supports_temperature is True
        assert get_model_config("gemini-2.5-pro").supports_temperature is True

    def test_heuristic_covers_future_anthropic_models(self):
        assert _model_supports_temperature("anthropic", "claude-mythos-5") is False
        assert _model_supports_temperature("anthropic", "claude-opus-4-9") is False
        assert _model_supports_temperature("anthropic", "claude-haiku-4-5-20251001") is True
        assert _model_supports_temperature("openai", "gpt-5") is True


class TestFableModelConfig:
    def test_fable_config(self):
        cfg = get_model_config("claude-fable-5")
        assert cfg.provider == "anthropic"
        assert cfg.supports_thinking is True
        assert cfg.thinking_param == "adaptive_thinking"
        assert cfg.max_output_tokens == 128000
        assert cfg.context_window == 1000000


class TestAdaptiveThinkingParams:
    def test_adaptive_models_get_thinking_adaptive_plus_effort(self):
        for model in ("claude-fable-5", "claude-opus-4-8", "claude-opus-4-6"):
            params = get_thinking_params(model, "high")
            assert params["thinking"] == {"type": "adaptive"}, model
            assert params["output_config"] == {"effort": "high"}, model
            assert "reasoning_effort" not in params, model
            assert "budget_tokens" not in params, model

    def test_ultra_maps_to_max_effort(self):
        params = get_thinking_params("claude-fable-5", "ultra")
        assert params["output_config"] == {"effort": "max"}

    def test_legacy_anthropic_models_keep_budget_tokens(self):
        params = get_thinking_params("claude-opus-4-5-20251101", "high")
        assert "budget_tokens" in params
        assert "thinking" not in params


class TestTemperatureGating:
    def test_build_llm_kwargs_omits_temperature_for_fable(self):
        from app.llm_client import LLMClient

        client = LLMClient(_make_settings("gpt-5"))
        kwargs = client.build_llm_kwargs(
            model_override="anthropic/claude-fable-5", temperature=0.7
        )
        assert "temperature" not in kwargs
        assert kwargs["model"] == "anthropic/claude-fable-5"

    def test_build_llm_kwargs_keeps_temperature_for_supported_models(self):
        from app.llm_client import LLMClient

        client = LLMClient(_make_settings("gpt-5"))
        kwargs = client.build_llm_kwargs(
            model_override="claude-opus-4-6", temperature=0.7
        )
        assert kwargs["temperature"] == 0.7


class TestAcompletionCompat:
    @pytest.mark.asyncio
    async def test_retries_without_temperature_on_400(self):
        from app.llm_client import LLMClient

        client = LLMClient(_make_settings("gpt-5"))
        calls = []

        class FakeLitellm:
            async def acompletion(self, **kwargs):
                calls.append(kwargs)
                if "temperature" in kwargs:
                    raise Exception(
                        'AnthropicException - {"type":"error","error":{"type":'
                        '"invalid_request_error","message":"`temperature` is '
                        'deprecated for this model."}}'
                    )
                return {"ok": True}

        client._litellm = FakeLitellm()
        result = await client._acompletion_compat(
            model="anthropic/claude-newmodel-6", temperature=0.7, messages=[]
        )
        assert result == {"ok": True}
        assert len(calls) == 2
        assert "temperature" not in calls[1]

    @pytest.mark.asyncio
    async def test_retries_with_adaptive_thinking_on_400(self):
        from app.llm_client import LLMClient

        client = LLMClient(_make_settings("gpt-5"))
        calls = []

        class FakeLitellm:
            async def acompletion(self, **kwargs):
                calls.append(kwargs)
                if kwargs.get("thinking") != {"type": "adaptive"}:
                    raise Exception(
                        '"thinking.type.enabled" is not supported for this model. '
                        'Use "thinking.type.adaptive" and "output_config.effort"'
                    )
                return {"ok": True}

        client._litellm = FakeLitellm()
        result = await client._acompletion_compat(
            model="anthropic/claude-newmodel-6",
            reasoning_effort="high",
            messages=[],
        )
        assert result == {"ok": True}
        assert len(calls) == 2
        assert "reasoning_effort" not in calls[1]

    @pytest.mark.asyncio
    async def test_unrelated_errors_propagate(self):
        from app.llm_client import LLMClient

        client = LLMClient(_make_settings("gpt-5"))

        class FakeLitellm:
            async def acompletion(self, **kwargs):
                raise Exception("rate limit exceeded")

        client._litellm = FakeLitellm()
        with pytest.raises(Exception, match="rate limit"):
            await client._acompletion_compat(model="gpt-5", temperature=0.7, messages=[])
