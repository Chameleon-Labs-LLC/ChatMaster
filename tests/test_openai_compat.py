"""OpenAI GPT-5.6+ compat: max_completion_tokens and tools+reasoning_effort.

litellm only translates max_tokens -> max_completion_tokens for models in its
bundled DB; brand-new OpenAI ids (gpt-5.6-*) pass through and 400. The bot
must pick the param from ModelConfig.uses_max_completion_tokens itself, and
self-heal the new 5.6 restriction rejecting function tools combined with
reasoning_effort on /v1/chat/completions.
"""

import pytest

from tests.test_model_families import _make_settings


@pytest.fixture(autouse=True)
def _clear_learned_models():
    from app import llm_client

    llm_client._TOOLS_REQUIRE_EFFORT_NONE.clear()
    yield
    llm_client._TOOLS_REQUIRE_EFFORT_NONE.clear()


class TestMaxCompletionTokensParam:
    def test_openai_flagged_model_uses_max_completion_tokens(self):
        from app.llm_client import LLMClient

        client = LLMClient(_make_settings("gpt-5"))
        kwargs = client.build_llm_kwargs(model_override="gpt-5.6-sol")
        assert "max_tokens" not in kwargs
        assert kwargs["max_completion_tokens"] > 0

    def test_anthropic_model_keeps_max_tokens(self):
        from app.llm_client import LLMClient

        client = LLMClient(_make_settings("gpt-5"))
        kwargs = client.build_llm_kwargs(model_override="claude-opus-4-6")
        assert "max_completion_tokens" not in kwargs
        assert kwargs["max_tokens"] > 0

    def test_explicit_max_tokens_respects_flag(self):
        from app.llm_client import LLMClient

        client = LLMClient(_make_settings("gpt-5"))
        kwargs = client.build_llm_kwargs(model_override="gpt-5.6-terra", max_tokens=1234)
        assert kwargs["max_completion_tokens"] == 1234
        assert "max_tokens" not in kwargs


class TestAcompletionCompatOpenAI:
    @pytest.mark.asyncio
    async def test_retries_with_max_completion_tokens_on_400(self):
        from app.llm_client import LLMClient

        client = LLMClient(_make_settings("gpt-5"))
        calls = []

        class FakeLitellm:
            async def acompletion(self, **kwargs):
                calls.append(kwargs)
                if "max_tokens" in kwargs:
                    raise Exception(
                        "OpenAIException - Unsupported parameter: 'max_tokens' is "
                        "not supported with this model. Use 'max_completion_tokens' "
                        "instead."
                    )
                return {"ok": True}

        client._litellm = FakeLitellm()
        result = await client._acompletion_compat(
            model="gpt-5.7-nova", max_tokens=800, messages=[]
        )
        assert result == {"ok": True}
        assert len(calls) == 2
        assert "max_tokens" not in calls[1]
        assert calls[1]["max_completion_tokens"] == 800

    @pytest.mark.asyncio
    async def test_retries_with_reasoning_effort_none_when_tools_rejected(self):
        from app.llm_client import LLMClient

        client = LLMClient(_make_settings("gpt-5"))
        calls = []

        class FakeLitellm:
            async def acompletion(self, **kwargs):
                calls.append(kwargs)
                if "tools" in kwargs and kwargs.get("reasoning_effort") not in (None, "none"):
                    raise Exception(
                        "OpenAIException - Function tools with reasoning_effort are "
                        "not supported for gpt-5.6-sol in /v1/chat/completions. To "
                        "use function tools, use /v1/responses or set "
                        "reasoning_effort to 'none'."
                    )
                return {"ok": True}

        client._litellm = FakeLitellm()
        result = await client._acompletion_compat(
            model="gpt-5.6-sol",
            reasoning_effort="high",
            tools=[{"type": "function", "function": {"name": "search_codebase"}}],
            messages=[],
        )
        assert result == {"ok": True}
        assert len(calls) == 2
        assert calls[1]["reasoning_effort"] == "none"
        assert "tools" in calls[1]  # tools kept, thinking sacrificed


class TestToolsWithServerSideReasoningDefault:
    """GPT-5.6 has a server-side default reasoning effort, so the tools 400
    fires even when the request never included reasoning_effort (verified
    live 2026-07-12). The heal must fire on the error message alone, and the
    model id is remembered so later calls send effort 'none' proactively."""

    class _FakeLitellm:
        def __init__(self):
            self.calls = []

        async def acompletion(self, **kwargs):
            self.calls.append(kwargs)
            if "tools" in kwargs and kwargs.get("reasoning_effort") != "none":
                raise Exception(
                    "OpenAIException - Function tools with reasoning_effort are "
                    "not supported for gpt-5.6-sol in /v1/chat/completions. To "
                    "use function tools, use /v1/responses or set "
                    "reasoning_effort to 'none'."
                )
            return {"ok": True}

    @pytest.mark.asyncio
    async def test_heals_when_reasoning_effort_absent_from_request(self):
        from app.llm_client import LLMClient

        client = LLMClient(_make_settings("gpt-5"))
        fake = self._FakeLitellm()
        client._litellm = fake
        result = await client._acompletion_compat(
            model="gpt-5.6-sol", tools=[{"x": 1}], messages=[]
        )
        assert result == {"ok": True}
        assert len(fake.calls) == 2
        assert fake.calls[1]["reasoning_effort"] == "none"

    @pytest.mark.asyncio
    async def test_learned_model_sends_effort_none_proactively(self):
        from app.llm_client import LLMClient

        client = LLMClient(_make_settings("gpt-5"))
        fake = self._FakeLitellm()
        client._litellm = fake
        await client._acompletion_compat(model="gpt-5.6-sol", tools=[{"x": 1}], messages=[])
        fake.calls.clear()

        result = await client._acompletion_compat(
            model="gpt-5.6-sol", tools=[{"x": 1}], reasoning_effort="high", messages=[]
        )
        assert result == {"ok": True}
        assert len(fake.calls) == 1  # no wasted 400 round-trip
        assert fake.calls[0]["reasoning_effort"] == "none"

    @pytest.mark.asyncio
    async def test_already_none_does_not_retry_identically(self):
        from app.llm_client import LLMClient

        client = LLMClient(_make_settings("gpt-5"))

        class AlwaysRejects:
            def __init__(self):
                self.calls = 0

            async def acompletion(self, **kwargs):
                self.calls += 1
                raise Exception(
                    "Function tools with reasoning_effort are not supported for "
                    "gpt-5.6-sol in /v1/chat/completions."
                )

        fake = AlwaysRejects()
        client._litellm = fake
        with pytest.raises(Exception, match="Function tools"):
            await client._acompletion_compat(
                model="gpt-5.6-sol", tools=[{"x": 1}], reasoning_effort="none", messages=[]
            )
        assert fake.calls == 1  # identical retry would be pointless


class TestOpenAIReasoningTemperature:
    """GPT-5.6 reasoning models only accept the default temperature (1);
    sending 0.6 400s: "Unsupported value: 'temperature' does not support 0.6"."""

    def _patch_catalog(self, monkeypatch, thinking):
        from app import llm_models
        from app.llm_models import ModelCapabilities, ModelInfo

        info = ModelInfo(
            id="gpt-5.6-sol",
            display_name="GPT-5.6 Sol",
            provider="openai",
            max_output_tokens=128000,
            context_window=1050000,
            capabilities=ModelCapabilities(thinking=thinking),
        )
        monkeypatch.setattr(
            llm_models, "get_model", lambda mid: info if "gpt-5.6-sol" in mid else None
        )

    def test_catalog_openai_reasoning_model_drops_temperature(self, monkeypatch):
        from app.model_config import get_model_config

        self._patch_catalog(monkeypatch, thinking=True)
        cfg = get_model_config("gpt-5.6-sol")
        assert cfg.supports_temperature is False

    def test_catalog_openai_non_reasoning_model_keeps_temperature(self, monkeypatch):
        from app.model_config import get_model_config

        self._patch_catalog(monkeypatch, thinking=False)
        cfg = get_model_config("gpt-5.6-sol")
        assert cfg.supports_temperature is True

    @pytest.mark.asyncio
    async def test_retries_without_temperature_on_unsupported_value_400(self):
        from app.llm_client import LLMClient

        client = LLMClient(_make_settings("gpt-5"))
        calls = []

        class FakeLitellm:
            async def acompletion(self, **kwargs):
                calls.append(kwargs)
                if "temperature" in kwargs:
                    raise Exception(
                        "OpenAIException - Unsupported value: 'temperature' does "
                        "not support 0.6 with this model. Only the default (1) "
                        "value is supported."
                    )
                return {"ok": True}

        client._litellm = FakeLitellm()
        result = await client._acompletion_compat(
            model="gpt-5.7-nova", temperature=0.6, messages=[]
        )
        assert result == {"ok": True}
        assert len(calls) == 2
        assert "temperature" not in calls[1]


class TestAgentLoopSelfHealing:
    """The tool loop (tool_pipeline.AgentLoop) must go through the same
    self-healing wrapper — prod regression: discord_client handed it the raw
    litellm module, so the tools+reasoning_effort 400 bypassed the heal."""

    @pytest.mark.asyncio
    async def test_agent_loop_heals_tools_plus_reasoning_400(self):
        from app.llm_client import LLMClient
        from app.tool_pipeline import AgentLoop, ToolRegistry

        client = LLMClient(_make_settings("gpt-5"))
        calls = []

        class FakeLitellm:
            async def acompletion(self, **kwargs):
                calls.append(kwargs)
                if "tools" in kwargs and kwargs.get("reasoning_effort") not in (None, "none"):
                    raise Exception(
                        "OpenAIException - Function tools with reasoning_effort are "
                        "not supported for gpt-5.6-sol in /v1/chat/completions. To "
                        "use function tools, use /v1/responses or set "
                        "reasoning_effort to 'none'."
                    )
                return {
                    "choices": [
                        {"message": {"content": "hi", "tool_calls": []}, "finish_reason": "stop"}
                    ]
                }

        client._litellm = FakeLitellm()

        registry = ToolRegistry()

        @registry.register(
            name="dummy_tool",
            description="test tool",
            parameters={"type": "object", "properties": {}},
        )
        async def dummy_tool(**kw):
            raise AssertionError("should not be called")

        loop = AgentLoop(registry=registry, litellm_client=client.litellm_compat)
        result = await loop.run(
            messages=[{"role": "user", "content": "think hard about this"}],
            model="gpt-5.6-sol",
            reasoning_effort="high",
        )
        assert result.text == "hi"
        assert len(calls) == 2
        assert calls[1]["reasoning_effort"] == "none"
        assert "tools" in calls[1]
