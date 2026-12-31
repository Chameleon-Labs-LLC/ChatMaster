"""Model search: plain-text queries with * wildcards; no regex engine."""
import time
from types import SimpleNamespace

import pytest

from app import llm_models
from app.llm_models import _query_matches


@pytest.mark.parametrize("query,text,expected", [
    ("claude", "Claude Opus 5", True),
    ("OPUS", "claude-opus-5", True),
    ("claude*opus", "claude-opus-5", True),
    ("opus*claude", "claude-opus-5", False),
    ("^gpt", "gpt-5", True),
    ("^gpt", "chatgpt-5", False),
    ("5$", "gpt-5", True),
    ("^gpt-5$", "gpt-5", True),
    ("^gpt-5$", "gpt-5-mini", False),
    ("^gemini*flash$", "gemini-2.5-flash", True),
    ("^gemini*flash$", "gemini-2.5-flash-lite", False),
    ("^a*a$", "a", False),  # the two pieces can't share one character
    ("*", "anything", True),
    ("", "anything", True),
    ("gpt.*5", "gpt-5", False),  # regex syntax is plain text now
    ("flash|pro", "gemini-pro", False),
    ("(a+)+$", "(a+)+", True),
])
def test_query_matching(query, text, expected):
    assert _query_matches(query, text) is expected


@pytest.mark.parametrize("query", [
    "a{1000000000}",          # would expand while compiling as a regex
    "(?zz)abc",               # a bad inline flag
    "(unclosed",
    "(a|aa)+$",
    ".*" * 30 + "b",
    "*a" * 500 + "b",          # many wildcards
    "x" * 6000,                # a long query is not truncated
])
def test_hostile_queries_are_fast_and_safe(query):
    text = "a" * 40 + "-claude-sonnet-4-5-20250929"
    start = time.monotonic()
    for _ in range(200):
        _query_matches(query, text)
    assert time.monotonic() - start < 0.5


def test_long_query_is_matched_in_full():
    name = "x" * 100
    assert _query_matches("x" * 100, name)
    assert not _query_matches("x" * 100 + "y", name)  # not cut down to a prefix


@pytest.fixture
def models(monkeypatch):
    def model(model_id, name, provider):
        return SimpleNamespace(id=model_id, display_name=name, provider=provider,
                               capabilities=SimpleNamespace(thinking=False, vision=False))
    fake = {m.id: m for m in [
        model("claude-opus-5", "Claude Opus 5", "anthropic"),
        model("claude-sonnet-5", "Claude Sonnet 5", "anthropic"),
        model("gpt-5", "GPT-5", "openai"),
    ]}
    monkeypatch.setattr(llm_models, "_models", fake)
    monkeypatch.setattr(llm_models, "ensure_loaded", lambda: None)
    return fake


def test_search_models_uses_the_plain_text_query(models):
    assert [m.id for m in llm_models.search_models("claude*5")] == ["claude-opus-5", "claude-sonnet-5"]
    assert [m.id for m in llm_models.search_models("Sonnet 5")] == ["claude-sonnet-5"]  # display name
    assert [m.id for m in llm_models.search_models("5", provider_id="openai")] == ["gpt-5"]
    assert llm_models.search_models("a{1000000000}") == []


@pytest.mark.parametrize("full_width", [False, True])
def test_fit_model_table_caps_rows_to_the_budget(full_width):
    llm_models.ensure_loaded()
    every = llm_models.search_models("*")
    assert len(every) > 30
    table, shown = llm_models.fit_model_table(every, 3900, full_width=full_width)
    assert len(table) <= 3900 and 0 < shown < len(every)
    assert table.rstrip().endswith("```")  # the code block stays closed
    # one more row would not fit
    assert len(llm_models.format_model_table(every[:shown + 1], full_width=full_width)) > 3900


def test_fit_model_table_keeps_a_small_result_whole():
    llm_models.ensure_loaded()
    few = llm_models.search_models("^gpt-5$")
    table, shown = llm_models.fit_model_table(few, 3900)
    assert shown == len(few) and table == llm_models.format_model_table(few)
