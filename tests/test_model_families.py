"""Tests for registry family-ref model resolution (anthropic/opus -> claude-opus-4-8)."""

import pytest

from app import model_registry
from app.model_config import parse_family_ref, resolve_family_ref, resolve_model_name

FAKE_REGISTRY = {
    "families": {
        "anthropic": {
            "opus": "claude-opus-4-8",
            "sonnet": "claude-sonnet-4-6",
            "haiku": "claude-haiku-4-5-20251001",
            "fable": "claude-fable-5",
        },
        "openai": {
            "gpt": "gpt-5.5",
            "gpt-mini": "gpt-5.4-mini",
            "gpt-nano": "gpt-5.4-nano",
            "gpt-pro": "gpt-5.5-pro",
            "chat": "chat-latest",
        },
        "gemini": {
            "pro": "gemini-3.1-pro-preview",
            "flash": "gemini-3.5-flash",
            "flash-lite": "gemini-3.1-flash-lite",
        },
    },
    "available": {},
    "capabilities": {},
}


@pytest.fixture(autouse=True)
def fake_registry(monkeypatch):
    monkeypatch.setattr(model_registry, "get_registry", lambda: FAKE_REGISTRY)


class TestParseFamilyRef:
    def test_qualified_ref(self):
        assert parse_family_ref("anthropic/opus") == ("anthropic", "opus")

    def test_google_synonym_maps_to_gemini(self):
        assert parse_family_ref("google/flash") == ("gemini", "flash")

    def test_bare_family_unique_across_providers(self):
        assert parse_family_ref("sonnet") == ("anthropic", "sonnet")
        assert parse_family_ref("gpt-mini") == ("openai", "gpt-mini")

    def test_concrete_id_is_not_a_ref(self):
        assert parse_family_ref("claude-opus-4-6") is None
        assert parse_family_ref("anthropic/claude-opus-4-6") is None

    def test_unknown_family(self):
        assert parse_family_ref("anthropic/banana") is None

    def test_empty(self):
        assert parse_family_ref("") is None
        assert parse_family_ref(None) is None

    def test_ambiguous_bare_family_returns_none(self, monkeypatch):
        registry = {
            "families": {
                "openai": {"pro": "gpt-5.5-pro"},
                "gemini": {"pro": "gemini-3.1-pro-preview"},
            }
        }
        monkeypatch.setattr(model_registry, "get_registry", lambda: registry)
        assert parse_family_ref("pro") is None
        # Qualified form still works
        assert parse_family_ref("gemini/pro") == ("gemini", "pro")


class TestResolveFamilyRef:
    def test_anthropic_gets_prefix(self):
        assert resolve_family_ref("anthropic/opus") == "anthropic/claude-opus-4-8"

    def test_gemini_gets_prefix(self):
        assert resolve_family_ref("google/flash") == "gemini/gemini-3.5-flash"

    def test_openai_stays_bare(self):
        assert resolve_family_ref("openai/gpt-mini") == "gpt-5.4-mini"

    def test_openai_non_inferable_id_gets_prefix(self):
        # litellm can't infer a provider from bare "chat-latest" — it only
        # recognizes gpt-*/o*/chatgpt-* as OpenAI (prod bug: BadRequestError
        # "LLM Provider NOT provided ... model=chat-latest").
        assert resolve_family_ref("openai/chat") == "openai/chat-latest"

    def test_fable(self):
        assert resolve_family_ref("anthropic/fable") == "anthropic/claude-fable-5"

    def test_non_ref_returns_none(self):
        assert resolve_family_ref("claude-opus-4-6") is None


class TestResolveModelName:
    def test_family_ref_resolves(self):
        assert resolve_model_name("anthropic/opus") == "anthropic/claude-opus-4-8"

    def test_bare_family_resolves(self):
        assert resolve_model_name("sonnet") == "anthropic/claude-sonnet-4-6"

    def test_family_takes_precedence_over_stale_alias(self):
        # MODEL_ALIASES pins "opus" to claude-opus-4-6; the registry must win.
        assert resolve_model_name("opus") == "anthropic/claude-opus-4-8"

    def test_concrete_id_passthrough(self):
        assert resolve_model_name("claude-opus-4-6") == "claude-opus-4-6"

    def test_unknown_ref_shape_passthrough(self):
        assert resolve_model_name("anthropic/banana") == "anthropic/banana"

    def test_gemini_prefix_rule_still_applies(self):
        assert resolve_model_name("gemini-2.0-flash") == "gemini/gemini-2.0-flash"

    def test_empty_passthrough(self):
        assert resolve_model_name("") == ""

    def _patch_catalog(self, monkeypatch, model_id, provider):
        from app import llm_models
        from app.llm_models import ModelCapabilities, ModelInfo

        info = ModelInfo(
            id=model_id,
            display_name=model_id,
            provider=provider,
            max_output_tokens=16384,
            context_window=128000,
            capabilities=ModelCapabilities(),
        )
        monkeypatch.setattr(
            llm_models, "get_model", lambda mid: info if mid == model_id else None
        )

    def test_openai_catalog_id_without_inferable_prefix_gets_prefix(self, monkeypatch):
        # A registry-synced OpenAI id litellm can't route bare must be sent
        # as openai/<id> (prod bug with "chat-latest" picked directly).
        self._patch_catalog(monkeypatch, "chat-latest", "openai")
        assert resolve_model_name("chat-latest") == "openai/chat-latest"

    def test_openai_gpt_ids_stay_bare(self, monkeypatch):
        # litellm infers OpenAI from gpt-* — no prefix needed, keep behavior.
        self._patch_catalog(monkeypatch, "gpt-4o", "openai")
        assert resolve_model_name("gpt-4o") == "gpt-4o"

    def test_bare_chat_family_resolves_with_prefix(self):
        assert resolve_model_name("chat") == "openai/chat-latest"


def _make_settings(model: str):
    """Return a minimal LLMSettings for testing — no real API keys."""
    from app.config import LLMSettings
    return LLMSettings(
        model=model,
        api_base=None,
        openai_api_key="",
        anthropic_api_key="",
        gemini_api_key="",
        serper_api_key="",
        timeout_s=30,
        system_prompt="test",
        max_tokens=800,
        per_minute_limit=4,
        admin_user_ids=[],
        require_online=False,
        log_interactions_to_file=False,
        max_log_chars=600,
        log_sample_rate=1.0,
        max_history_chars=2000,
        pool_size=2,
        context_compression_threshold=10,
        max_context_messages=20,
        enable_memory=False,
        max_cache_size_kb=1024.0,
        session_timeout_minutes=30,
        enable_tools=False,
        max_tool_iterations=5,
        enable_context_intelligence=False,
        context_mini_model="gpt-4o-mini",
        feedback_model="anthropic/claude-haiku-4-5",
        report_model=None,
        context_cache_ttl=300,
        context_max_chars=1500,
        group_context_enabled=False,
        group_context_buffer_size=30,
        group_context_timeout_minutes=20,
    )


class TestClientWiring:
    def test_llm_client_resolves_default_model(self):
        from app.llm_client import LLMClient

        client = LLMClient(_make_settings("anthropic/opus"))
        assert client._model == "anthropic/claude-opus-4-8"

    @pytest.mark.asyncio
    async def test_complete_multi_resolves_family_refs(self, monkeypatch):
        import app.multi_llm_client as mlc_mod
        from app.multi_llm_client import MultiLLMClient

        # Stub out get_pool so the test doesn't need a thread pool
        monkeypatch.setattr(mlc_mod, "get_pool", lambda: None)

        # No API keys -> no real clients constructed
        mc = MultiLLMClient(_make_settings("gpt-5"))
        seen = {}

        class StubClient:
            _model = "untouched-default"

            async def complete(self, **kwargs):
                seen["model"] = self._model
                return "ok"

        mc.clients["anthropic"] = StubClient()

        results = []
        async for alias, resp, err in mc.complete_multi(
            models_config=[{"provider": "anthropic", "model": "anthropic/opus", "alias": "Claude"}],
            user_id=1,
            messages=[{"role": "user", "content": "hi"}],
        ):
            results.append((alias, resp, err))

        assert results == [("Claude", "ok", None)]
        assert seen["model"] == "anthropic/claude-opus-4-8"
        # _model restored after the call
        assert mc.clients["anthropic"]._model == "untouched-default"

    @pytest.mark.asyncio
    async def test_complete_multi_normalizes_google_provider(self, monkeypatch):
        import app.multi_llm_client as mlc_mod
        from app.multi_llm_client import MultiLLMClient

        # Stub out get_pool so the test doesn't need a thread pool
        monkeypatch.setattr(mlc_mod, "get_pool", lambda: None)

        mc = MultiLLMClient(_make_settings("gpt-5"))
        seen = {}

        class StubClient:
            _model = "untouched"

            async def complete(self, **kwargs):
                seen["model"] = self._model
                return "ok"

        mc.clients["gemini"] = StubClient()

        results = []
        async for alias, resp, err in mc.complete_multi(
            models_config=[{"provider": "google", "model": "google/flash", "alias": "Gem"}],
            user_id=1,
            messages=[{"role": "user", "content": "hi"}],
        ):
            results.append((alias, resp, err))

        assert results == [("Gem", "ok", None)]
        assert seen["model"] == "gemini/gemini-3.5-flash"
        # _model restored after the call
        assert mc.clients["gemini"]._model == "untouched"


class TestModelDisplay:
    def test_family_ref_shows_resolution(self):
        from app.personality_export import model_display_with_resolution
        out = model_display_with_resolution("anthropic/opus")
        assert "anthropic/opus" in out
        assert "claude-opus-4-8" in out
        assert "tracks latest" in out

    def test_concrete_id_unchanged(self):
        from app.personality_export import model_display_with_resolution
        assert model_display_with_resolution("claude-opus-4-6") == "claude-opus-4-6"

    def test_none_is_default(self):
        from app.personality_export import model_display_with_resolution
        assert model_display_with_resolution(None) == "Default"

class TestCatalogConfigFallback:
    """get_model_config consults the registry-synced catalog before generic defaults."""

    @pytest.fixture
    def fake_catalog(self, monkeypatch):
        from app import llm_models
        from app.llm_models import ModelCapabilities, ModelInfo

        flash = ModelInfo(
            id="gemini-3.5-flash",
            display_name="Gemini 3.5 Flash",
            provider="google",
            max_output_tokens=65536,
            context_window=1048576,
            capabilities=ModelCapabilities(thinking=True),
        )

        def fake_get_model(model_id):
            return flash if model_id in ("gemini-3.5-flash", "gemini/gemini-3.5-flash") else None

        monkeypatch.setattr(llm_models, "get_model", fake_get_model)
        return flash

    def test_catalog_model_gets_real_limits(self, fake_catalog):
        from app.model_config import get_model_config

        cfg = get_model_config("gemini/gemini-3.5-flash")
        assert cfg.model_id == "gemini-3.5-flash"
        assert cfg.provider == "google"
        assert cfg.max_output_tokens == 65536
        assert cfg.context_window == 1048576
        assert cfg.supports_thinking is True
        assert cfg.thinking_param == "thinkingBudget"
        assert cfg.uses_max_completion_tokens is False
        assert cfg.default_output_tokens == 8192  # min(8192, max)

    def test_static_entry_wins_over_catalog(self, monkeypatch):
        from app import llm_models
        from app.llm_models import ModelCapabilities, ModelInfo
        from app.model_config import MODEL_CONFIGS, get_model_config

        wrong = ModelInfo(
            id="gpt-5", display_name="x", provider="openai",
            max_output_tokens=1, context_window=1,
            capabilities=ModelCapabilities(),
        )
        monkeypatch.setattr(llm_models, "get_model", lambda mid: wrong)
        cfg = get_model_config("gpt-5")
        assert cfg.max_output_tokens == MODEL_CONFIGS["gpt-5"].max_output_tokens  # static wins

    def test_unknown_model_still_uses_provider_defaults(self, monkeypatch):
        from app import llm_models
        from app.model_config import get_model_config

        monkeypatch.setattr(llm_models, "get_model", lambda mid: None)
        cfg = get_model_config("claude-totally-unknown-9")
        assert cfg.provider == "anthropic"
        assert cfg.max_output_tokens == 8192  # generic anthropic default

    def test_openai_catalog_model_uses_max_completion_tokens(self, monkeypatch):
        from app import llm_models
        from app.llm_models import ModelCapabilities, ModelInfo
        from app.model_config import get_model_config

        info = ModelInfo(
            id="gpt-9-mini", display_name="GPT-9 Mini", provider="openai",
            max_output_tokens=32768, context_window=400000,
            capabilities=ModelCapabilities(thinking=False),
        )
        monkeypatch.setattr(llm_models, "get_model", lambda mid: info if "gpt-9-mini" in mid else None)
        cfg = get_model_config("gpt-9-mini")
        assert cfg.max_output_tokens == 32768  # from catalog, not generic default
        assert cfg.context_window == 400000
        assert cfg.uses_max_completion_tokens is True
        assert cfg.supports_thinking is False
        assert cfg.thinking_param is None
