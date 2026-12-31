"""Model search: member regexes run with a time budget, else as plain text."""
import time
from types import SimpleNamespace

import pytest

from app import llm_models


def _model(model_id, name=None, provider="test"):
    return SimpleNamespace(id=model_id, display_name=name or model_id, provider=provider,
                           capabilities=SimpleNamespace(thinking=False, vision=False))


@pytest.fixture
def models(monkeypatch):
    fake = {m.id: m for m in [
        _model("claude-opus-5", "Claude Opus 5", "anthropic"),
        _model("claude-sonnet-5", "Claude Sonnet 5", "anthropic"),
        _model("gpt-5", "GPT-5", "openai"),
    ] + [_model("a" * 40 + f"-{i}") for i in range(20)]}
    monkeypatch.setattr(llm_models, "_models", fake)
    monkeypatch.setattr(llm_models, "ensure_loaded", lambda: None)
    return fake


def test_ordinary_regex_still_works(models):
    results, as_text = llm_models.search_models_checked("claude.*opus")
    assert [m.id for m in results] == ["claude-opus-5"] and as_text is False
    assert [m.id for m in llm_models.search_models("(opus|sonnet)+")] == ["claude-opus-5", "claude-sonnet-5"]


def test_provider_filter_applies(models):
    assert [m.id for m in llm_models.search_models("5", provider_id="openai")] == ["gpt-5"]


@pytest.mark.parametrize("pattern", [r"(a|aa)+$", r"(\w|\w\w)+$", r"(?x)(a|aa) +$"])
def test_slow_pattern_is_cut_off_and_matched_as_plain_text(models, pattern):
    start = time.monotonic()
    results, as_text = llm_models.search_models_checked(pattern)
    assert time.monotonic() - start < llm_models._SEARCH_TIME_BUDGET + 0.5
    assert as_text is True and results == []


def test_long_pattern_is_matched_as_plain_text(models):
    results, as_text = llm_models.search_models_checked("claude-opus-5" + "x" * 60)
    assert as_text is True and results == []
    results, as_text = llm_models.search_models_checked("(" * 70)  # not compiled at all
    assert as_text is True and results == []


def test_invalid_pattern_returns_nothing(models):
    assert llm_models.search_models_checked("(unclosed") == ([], False)
