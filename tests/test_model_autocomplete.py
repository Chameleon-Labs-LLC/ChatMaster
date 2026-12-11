"""Tests for provider-name filtering in model autocomplete (resolve_provider_filter).

Typing a provider name like "anthropic" in a model picker must act as a
provider filter — Anthropic model ids are claude-*, so a plain substring
match would hide every concrete Anthropic model (issue: Fable missing from
/personality edit).
"""

from app.llm_models import resolve_provider_filter


class TestResolveProviderFilter:
    def test_full_provider_names(self):
        assert resolve_provider_filter("anthropic") == "anthropic"
        assert resolve_provider_filter("openai") == "openai"
        assert resolve_provider_filter("gemini") == "gemini"

    def test_google_maps_to_gemini(self):
        assert resolve_provider_filter("google") == "gemini"

    def test_prefixes(self):
        assert resolve_provider_filter("ant") == "anthropic"
        assert resolve_provider_filter("anthro") == "anthropic"
        assert resolve_provider_filter("ope") == "openai"
        assert resolve_provider_filter("goo") == "gemini"
        assert resolve_provider_filter("gem") == "gemini"

    def test_trailing_slash(self):
        assert resolve_provider_filter("anthropic/") == "anthropic"

    def test_too_short_or_empty(self):
        assert resolve_provider_filter("an") is None
        assert resolve_provider_filter("") is None
        assert resolve_provider_filter(None) is None

    def test_model_text_is_not_a_provider(self):
        assert resolve_provider_filter("claude") is None
        assert resolve_provider_filter("gpt-5") is None
        assert resolve_provider_filter("fable") is None
        assert resolve_provider_filter("anthropic/opus") is None

    def test_case_and_whitespace(self):
        assert resolve_provider_filter(" Anthropic ") == "anthropic"
