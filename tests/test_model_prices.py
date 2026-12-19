"""Registry prices for the cost audit (issue 10, PR 81)."""
from __future__ import annotations

from datetime import date
from types import SimpleNamespace

import pytest

from app import cost_audit as CA
from app import model_prices as M

# The three shapes the registry's pricing/latest.json publishes.
DOC = {
    "fetched_at": "2026-12-18T11:00:29+00:00",
    "providers": {
        "openai": {"token_pricing_tables": [
            {"section": "Pricing > Flagship models > Fast",
             "columns": ["Model", "Short context Input", "Short context Cached input", "Short context Output"],
             "rows": [{"Model": "gpt-6.3-astra", "Short context Input": 16,
                       "Short context Cached input": 0.8, "Short context Output": 80}]},
            {"section": "Pricing > Flagship models > Standard",
             "columns": ["Model", "Short context Input", "Short context Cached input", "Short context Output"],
             "rows": [{"Model": "gpt-6.3-astra", "Short context Input": 8,
                       "Short context Cached input": 0.4, "Short context Output": 40}]},
            {"section": "Pricing > Specialized models > Standard",
             "columns": ["Category", "Model", "Input", "Output", "Cached input"],
             "rows": [{"Category": "Embedding", "Model": "text-embedding-3-small",
                       "Input": 0.02, "Output": "-", "Cached input": "-"}]},
        ]},
        "anthropic": {"token_pricing_tables": [
            {"section": "Pricing > Model pricing",
             "columns": ["Model", "Base tokens", "Base tokens (2)", "Prompt caching", "Prompt caching (2)",
                         "Prompt caching (3)"],
             "rows": [{"Model": "Name", "Base tokens": "Input", "Base tokens (2)": "Output",
                       "Prompt caching": "5m writes", "Prompt caching (2)": "1h writes",
                       "Prompt caching (3)": "Hits and refreshes"},
                      {"Model": "Claude Opus 5.5For long-running agentic coding", "Base tokens": "$4 / MTok",
                       "Base tokens (2)": "$20 / MTok", "Prompt caching": "$5 / MTok",
                       "Prompt caching (2)": "$8 / MTok", "Prompt caching (3)": "$0.20 / MTok"}]},
        ]},
        "google": {"token_pricing_tables": [
            {"section": "Gemini Developer API pricing > Gemini 4 Argon > Standard",
             "columns": ["Metric", "Free Tier", "Paid Tier, per 1M tokens in USD"],
             "rows": [
                 {"Metric": "Input price", "Free Tier": "Not available",
                  "Paid Tier, per 1M tokens in USD": "$2.00 through November 30, 2026. $4.00 starting December 1, 2026."},
                 {"Metric": "Output price (including thinking tokens)", "Free Tier": "Not available",
                  "Paid Tier, per 1M tokens in USD": "$10.00 through November 30, 2026. $20.00 starting December 1, 2026."},
                 {"Metric": "Context caching price", "Free Tier": "Not available",
                  "Paid Tier, per 1M tokens in USD": "$0.10 through November 30, 2026. $0.20 starting December 1, 2026."},
             ]},
            {"section": "Gemini Developer API pricing > Gemini 2.5 Pro > Standard",
             "columns": ["Metric", "Free Tier", "Paid Tier, per 1M tokens in USD"],
             "rows": [
                 {"Metric": "Input price", "Paid Tier, per 1M tokens in USD":
                  "$1.25, prompts <= 200k tokens $2.50, prompts > 200k tokens"},
                 {"Metric": "Output price", "Paid Tier, per 1M tokens in USD":
                  "$10.00, prompts <= 200k tokens $15.00, prompts > 200k"},
             ]},
        ]},
    },
}


@pytest.fixture(autouse=True)
def _no_prices():
    M.set_prices({})
    yield
    M.set_prices({})


def test_parse_reads_each_providers_shape():
    prices = M.parse(DOC, today=date(2026, 12, 18))
    assert prices["gpt-6-3-astra"] == M.Price(8, 40, 0.4)  # Standard, not Fast
    assert prices["text-embedding-3-small"] == M.Price(0.02, 0.0, None)
    assert prices["claude-opus-5-5"] == M.Price(4, 20, 0.2)
    assert prices["gemini-4-argon"] == M.Price(4, 20, 0.2)  # the price in force today
    assert prices["gemini-2-5-pro"] == M.Price(1.25, 10, None)  # the first tier
    assert M.parse(DOC, today=date(2026, 11, 1))["gemini-4-argon"] == M.Price(2, 10, 0.1)


@pytest.mark.parametrize("name", [
    "gpt-6.3-astra", "openai/gpt-6.3-astra", "anthropic/claude-opus-5-5",
    "claude-opus-5-5-20261201", "gemini/gemini-4-argon", "gemini-4-argon-latest",
])
def test_lookup_matches_the_names_litellm_uses(name):
    M.set_prices(M.parse(DOC, today=date(2026, 12, 18)))
    assert M.lookup(name) is not None
    assert M.lookup("unknown-model") is None


def test_cost_counts_cached_input_at_its_own_rate():
    price = M.Price(4, 20, 0.2)
    assert price.cost(1_000_000, 100_000, cached=500_000) == pytest.approx(2.0 + 0.1 + 2.0)
    assert M.Price(1, 2).cost(1_000_000, 0, cached=1_000_000) == pytest.approx(1.0)


def test_usage_rows_use_registry_prices_then_litellm():
    M.set_prices(M.parse(DOC, today=date(2026, 12, 18)))
    usage = SimpleNamespace(usage={"prompt_tokens": 1_000_000, "completion_tokens": 0, "total_tokens": 1_000_000})
    priced = CA.usage_row({"model": "claude-opus-5-5", "response_cost": 99}, usage, CA.UsageScope())
    assert (priced["cost_usd"], priced["price_source"]) == (pytest.approx(4.0), "registry")
    fallback = CA.usage_row({"model": "other", "response_cost": 0.5}, usage, CA.UsageScope())
    assert (fallback["cost_usd"], fallback["price_source"]) == (0.5, "litellm")
    none = CA.usage_row({"model": "other"}, usage, CA.UsageScope())
    assert (none["cost_usd"], none["price_source"]) == (None, None)


async def test_a_failed_refresh_keeps_the_last_prices(monkeypatch):
    M.set_prices({"kept": M.Price(1, 1)})

    class Broken:
        def __init__(self, *a, **k):
            raise OSError("offline")

    import aiohttp
    monkeypatch.setattr(aiohttp, "ClientSession", Broken)
    assert await M.refresh(url="https://example.invalid/latest.json") is False
    assert M.lookup("kept") == M.Price(1, 1)
