"""Tests for mapping stored concrete model IDs to registry family refs."""

import json
from pathlib import Path

import pytest

from app import model_registry
from tests.test_model_families import FAKE_REGISTRY

_FALLBACK_PATH = Path(__file__).resolve().parents[1] / "app" / "model-registry.fallback.json"


@pytest.fixture(autouse=True)
def fake_registry(monkeypatch):
    monkeypatch.setattr(model_registry, "get_registry", lambda: FAKE_REGISTRY)


class TestFamilyRefForModel:
    def test_anthropic_bare(self):
        from app.model_upgrade import family_ref_for_model
        assert family_ref_for_model("claude-sonnet-4-5") == "anthropic/sonnet"

    def test_anthropic_prefixed(self):
        from app.model_upgrade import family_ref_for_model
        assert family_ref_for_model("anthropic/claude-opus-4-6") == "anthropic/opus"

    def test_openai_mini_prefers_longest_family(self):
        from app.model_upgrade import family_ref_for_model
        assert family_ref_for_model("gpt-5.4-mini") == "openai/gpt-mini"

    def test_openai_base(self):
        from app.model_upgrade import family_ref_for_model
        assert family_ref_for_model("gpt-4o") == "openai/gpt"

    def test_openai_chat(self):
        from app.model_upgrade import family_ref_for_model
        assert family_ref_for_model("chat-latest") == "openai/chat"

    def test_gemini_prefixed(self):
        from app.model_upgrade import family_ref_for_model
        assert family_ref_for_model("gemini/gemini-2.5-flash") == "gemini/flash"

    def test_gemini_flash_lite(self):
        from app.model_upgrade import family_ref_for_model
        assert family_ref_for_model("gemini-3.1-flash-lite") == "gemini/flash-lite"

    def test_fable(self):
        from app.model_upgrade import family_ref_for_model
        assert family_ref_for_model("claude-fable-5") == "anthropic/fable"

    def test_unmappable_o_series(self):
        from app.model_upgrade import family_ref_for_model
        assert family_ref_for_model("o3-mini") is None

    def test_family_ref_already(self):
        from app.model_upgrade import family_ref_for_model
        assert family_ref_for_model("anthropic/opus") is None

    def test_empty(self):
        from app.model_upgrade import family_ref_for_model
        assert family_ref_for_model("") is None
        assert family_ref_for_model(None) is None


class TestClassifyModel:
    def test_default(self):
        from app.model_upgrade import classify_model
        assert classify_model(None) == ("default", None, None)
        assert classify_model("") == ("default", None, None)

    def test_tracking(self):
        from app.model_upgrade import classify_model
        status, proposed, resolves_to = classify_model("anthropic/opus")
        assert status == "tracking"
        assert proposed is None
        assert resolves_to == "anthropic/claude-opus-4-8"

    def test_upgrade(self):
        from app.model_upgrade import classify_model
        status, proposed, resolves_to = classify_model("claude-sonnet-4-5")
        assert status == "upgrade"
        assert proposed == "anthropic/sonnet"
        assert resolves_to == "anthropic/claude-sonnet-4-6"

    def test_unmappable(self):
        from app.model_upgrade import classify_model
        assert classify_model("o3-mini") == ("unmappable", None, None)


class TestPlanUpgrades:
    def test_mixed_plan(self):
        from app.model_upgrade import plan_upgrades

        personalities = [
            (1, "Claude", "42", "anthropic/claude-opus-4-6"),  # upgrade
            (2, "Tracker", "42", "anthropic/opus"),            # tracking
            (3, "Plain", None, None),                          # default
            (4, "Old-O", "42", "o3-mini"),                     # unmappable
        ]
        multi_llm = [
            (555, "#ai-chat", [
                {"provider": "anthropic", "model": "claude-sonnet-4-5", "alias": "Sunny"},
                {"provider": "openai", "model": "openai/gpt", "alias": "Geep"},
            ]),
        ]

        items = plan_upgrades(personalities, multi_llm)
        by_label = {i.label: i for i in items}

        assert by_label["Claude"].status == "upgrade"
        assert by_label["Claude"].proposed == "anthropic/opus"
        assert by_label["Claude"].kind == "personality"
        assert by_label["Tracker"].status == "tracking"
        assert by_label["Plain"].status == "default"
        assert by_label["Old-O"].status == "unmappable"

        assert by_label["#ai-chat · Sunny"].status == "upgrade"
        assert by_label["#ai-chat · Sunny"].proposed == "anthropic/sonnet"
        assert by_label["#ai-chat · Sunny"].ref_id == 555
        assert by_label["#ai-chat · Geep"].status == "tracking"


class TestApplyToModelsList:
    def test_rewrites_matching_entries_only(self):
        from app.model_upgrade import plan_upgrades, apply_upgrades_to_models_list

        models_list = [
            {"provider": "anthropic", "model": "claude-sonnet-4-5", "alias": "Sunny"},
            {"provider": "openai", "model": "openai/gpt", "alias": "Geep"},
        ]
        items = plan_upgrades([], [(555, "#ai-chat", models_list)])
        upgrades = [i for i in items if i.status == "upgrade"]

        changed = apply_upgrades_to_models_list(models_list, upgrades, channel_id=555)
        assert changed is True
        assert models_list[0]["model"] == "anthropic/sonnet"
        assert models_list[0]["provider"] == "anthropic"
        # Already-tracking entry untouched
        assert models_list[1]["model"] == "openai/gpt"

    def test_no_changes_returns_false(self):
        from app.model_upgrade import apply_upgrades_to_models_list

        models_list = [{"provider": "openai", "model": "openai/gpt", "alias": "Geep"}]
        assert apply_upgrades_to_models_list(models_list, [], channel_id=555) is False

    def test_second_apply_pass_is_noop(self):
        from app.model_upgrade import plan_upgrades, apply_upgrades_to_models_list

        models_list = [
            {"provider": "anthropic", "model": "claude-sonnet-4-5", "alias": "Sunny"},
        ]
        items = plan_upgrades([], [(555, "#ai-chat", models_list)])
        upgrades = [i for i in items if i.status == "upgrade"]

        assert apply_upgrades_to_models_list(models_list, upgrades, channel_id=555) is True
        # Re-applying the same plan finds nothing left to rewrite
        assert apply_upgrades_to_models_list(models_list, upgrades, channel_id=555) is False
        assert models_list[0]["model"] == "anthropic/sonnet"


class TestRealFallbackRegistry:
    """Smoke checks against the bundled fallback registry (no FAKE_REGISTRY).

    Guards against heuristic drift when the real registry's families change.
    Note: the registry's 'unmatched' list holds catalog IDs its matcher did
    not bind to a family HEAD — it includes older family members like
    'gpt-5' and 'gpt-4o', which family_ref_for_model() must still map (that
    is the whole point of /llm upgrade).
    """

    @pytest.fixture(autouse=True)
    def real_fallback(self, monkeypatch):
        data = json.loads(_FALLBACK_PATH.read_text(encoding="utf-8"))
        monkeypatch.setattr(model_registry, "get_registry", lambda: data)

    def test_claude_opus_4_6_maps_to_opus(self):
        from app.model_upgrade import family_ref_for_model
        assert family_ref_for_model("claude-opus-4-6") == "anthropic/opus"

    def test_gpt_5_maps_despite_unmatched_listing(self):
        # 'gpt-5' sits in unmatched.openai (it is not the family head) but is
        # exactly the kind of stale concrete ID /llm upgrade must rewrite.
        from app.model_upgrade import family_ref_for_model
        assert family_ref_for_model("gpt-5") == "openai/gpt"

    def test_gpt_4o_maps_to_gpt(self):
        from app.model_upgrade import family_ref_for_model
        assert family_ref_for_model("gpt-4o") == "openai/gpt"

    def test_gemini_25_flash_maps_to_flash(self):
        from app.model_upgrade import family_ref_for_model
        assert family_ref_for_model("gemini/gemini-2.5-flash") == "gemini/flash"

    def test_o_series_unmappable(self):
        from app.model_upgrade import family_ref_for_model
        assert family_ref_for_model("o3-mini") is None
        assert family_ref_for_model("o1-pro") is None

    def test_fable_mappable_in_real_registry(self):
        # The registry gained a 'fable' family in the 2026-07-11 refresh.
        from app.model_upgrade import family_ref_for_model
        assert family_ref_for_model("claude-fable-5") == "anthropic/fable"
