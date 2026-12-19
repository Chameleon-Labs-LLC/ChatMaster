"""Model prices from the ChameleonLabs model registry (issue 10).

The registry publishes the providers' own pricing pages as tables in
``pricing/latest.json``. This module turns them into a price per million
tokens for each model and works out what a call cost from its token counts.
The cost audit uses it first; litellm's estimate is the fallback for a model
the registry has no price for, and a call is unpriced when neither has one.

Prices are held in memory and refreshed once a day. A fetch that fails keeps
the last good prices, so a network blip never stops a reply or a usage row.
"""
from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Any, Optional

log = logging.getLogger(__name__)

DEFAULT_URL = "https://chameleonlabs-model-registry.s3.us-east-1.amazonaws.com/pricing/latest.json"
PRICE_SOURCE = "registry"


@dataclass(frozen=True)
class Price:
    """US dollars per million tokens."""
    input: float
    output: float
    cached_input: Optional[float] = None

    def cost(self, prompt: int, completion: int, cached: int = 0) -> float:
        cached = max(0, min(int(cached or 0), int(prompt or 0)))
        cached_rate = self.input if self.cached_input is None else self.cached_input
        return ((int(prompt or 0) - cached) * self.input + cached * cached_rate
                + int(completion or 0) * self.output) / 1_000_000


_prices: dict[str, Price] = {}
_fetched_at: Optional[str] = None

_MONEY = re.compile(r"\$\s*([0-9][0-9,]*(?:\.[0-9]+)?)")
_DATED = re.compile(r"\$\s*([0-9][0-9,]*(?:\.[0-9]+)?)[^$]*?starting\s+([A-Z][a-z]+ \d{1,2}, \d{4})")
_DATE_SUFFIX = re.compile(r"-(?:\d{8}|\d{4}-\d{2}-\d{2})$")


def normalize(model: str) -> str:
    """One spelling for a model name, whatever wrote it: ``anthropic/claude-opus-5.5``,
    ``Claude Opus 5.5`` and ``claude-opus-5-5-20261201`` all give ``claude-opus-5-5``."""
    name = str(model or "").strip().lower()
    if "/" in name:
        name = name.rsplit("/", 1)[1]
    name = re.sub(r"[\s_.]+", "-", name)
    name = _DATE_SUFFIX.sub("", name)
    return name.strip("-")


def _money(text: Any, today: date) -> Optional[float]:
    """A dollar amount in a table cell: a number, ``$4 / MTok``, or a dated
    change such as ``$2.00 through November 30, 2026. $4.00 starting
    December 1, 2026.`` (the one in force today). Tiered text such as
    ``$1.25, prompts <= 200k tokens`` gives the first (smallest prompt) tier."""
    if isinstance(text, bool) or text is None:
        return None
    if isinstance(text, (int, float)):
        return float(text) if text >= 0 else None
    text = str(text)
    chosen = None
    for amount, when in _DATED.findall(text):
        try:
            starts = datetime.strptime(when, "%B %d, %Y").date()
        except ValueError:
            continue
        if starts <= today:
            chosen = amount
    if chosen is None:
        found = _MONEY.search(text)
        if not found:
            return None
        chosen = found.group(1)
    try:
        return float(chosen.replace(",", ""))
    except ValueError:
        return None


def _column(columns: list[str], *must: str, avoid: tuple[str, ...] = ()) -> Optional[str]:
    for col in columns:
        low = col.lower()
        if all(m in low for m in must) and not any(a in low for a in avoid):
            return col
    return None


def _model_tables(tables: list[dict], today: date) -> dict[str, Price]:
    """Tables with a ``Model`` column (OpenAI, Anthropic). Standard tiers win
    over batch, flex, priority or fast ones; the first price seen is kept."""
    out: dict[str, Price] = {}
    ordered = sorted(tables, key=lambda t: 0 if "standard" in str(t.get("section", "")).lower() else 1)
    for table in ordered:
        section = str(table.get("section", "")).lower()
        if any(word in section for word in ("batch", "flex", "priority", "fast", "regional", "long context")):
            continue
        columns = [str(c) for c in table.get("columns") or []]
        rows = table.get("rows") or []
        if "Model" not in columns or not rows:
            continue
        inp = _column(columns, "input", avoid=("cached", "cache"))
        cached = _column(columns, "cached") or _column(columns, "hits")
        out_col = _column(columns, "output")
        header = rows[0] if isinstance(rows[0], dict) else {}
        if inp is None and str(header.get("Model", "")).lower() == "name":
            # Anthropic: the first row names the columns (Input, Output, ...).
            names = {c: str(header.get(c, "")).lower() for c in columns}
            inp = next((c for c, n in names.items() if n == "input"), None)
            out_col = next((c for c, n in names.items() if n == "output"), None)
            cached = next((c for c, n in names.items() if "hit" in n), None)
            rows = rows[1:]
        if inp is None or out_col is None:
            continue
        for row in rows:
            if not isinstance(row, dict):
                continue
            name = str(row.get("Model", ""))
            # "Claude Opus 5.5For long-running agentic coding": keep the name.
            match = re.match(r"(claude\s+[a-z]+\s+[\d.]+)", name, re.I)
            key = normalize(match.group(1) if match else name)
            if not key or key in out:
                continue
            i, o = _money(row.get(inp), today), _money(row.get(out_col), today)
            if o is None and str(row.get(out_col, "")).strip() in ("-", ""):
                o = 0.0  # an embedding model: input only
            if i is None or o is None:
                continue
            out[key] = Price(i, o, _money(row.get(cached), today) if cached else None)
    return out


def _metric_tables(tables: list[dict], today: date) -> dict[str, Price]:
    """Google: one table per model and tier, section ``... > Gemini 4 Argon >
    Standard``, rows by metric (Input price, Output price, Context caching)."""
    out: dict[str, Price] = {}
    for table in tables:
        parts = [p.strip() for p in str(table.get("section", "")).split(">")]
        if len(parts) < 3 or parts[-1].lower() != "standard":
            continue
        key = normalize(parts[-2])
        if not key or key in out:
            continue
        columns = [str(c) for c in table.get("columns") or []]
        paid = _column(columns, "paid")
        if paid is None:
            continue
        metrics = {str(r.get("Metric", "")).lower(): r.get(paid)
                   for r in table.get("rows") or [] if isinstance(r, dict)}
        inp = next((v for k, v in metrics.items() if k.startswith("input price")), None)
        outp = next((v for k, v in metrics.items() if k.startswith("output price")), None)
        cache = next((v for k, v in metrics.items() if k.startswith("context caching")), None)
        i, o = _money(inp, today), _money(outp, today)
        if i is None or o is None:
            continue
        out[key] = Price(i, o, _money(cache, today))
    return out


def parse(document: dict, today: Optional[date] = None) -> dict[str, Price]:
    """Prices per normalised model name from a ``pricing/latest.json`` document."""
    today = today or datetime.now(timezone.utc).date()
    prices: dict[str, Price] = {}
    for provider in (document.get("providers") or {}).values():
        if not isinstance(provider, dict):
            continue
        tables = [t for t in provider.get("token_pricing_tables") or [] if isinstance(t, dict)]
        for key, price in {**_metric_tables(tables, today), **_model_tables(tables, today)}.items():
            prices.setdefault(key, price)
    return prices


def lookup(model: str) -> Optional[Price]:
    """The registry price of ``model``, or None when it has none."""
    if not _prices or not model:
        return None
    key = normalize(model)
    if key in _prices:
        return _prices[key]
    # A provider's alias such as ``gemini-4-argon-latest`` or ``gpt-6-3-astra-2026``.
    for suffix in ("-latest", "-preview"):
        if key.endswith(suffix) and key[: -len(suffix)] in _prices:
            return _prices[key[: -len(suffix)]]
    return None


def set_prices(prices: dict[str, Price], fetched_at: Optional[str] = None) -> None:
    global _prices, _fetched_at
    _prices = dict(prices)
    _fetched_at = fetched_at


async def refresh(url: Optional[str] = None, timeout: float = 30.0) -> bool:
    """Fetch and parse the registry's prices. False (and the last good prices
    kept) when the fetch or the parse fails. Runs off the reply path."""
    import aiohttp

    target = url or os.environ.get("MODEL_PRICING_URL") or DEFAULT_URL
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout)) as session:
            async with session.get(target) as resp:
                resp.raise_for_status()
                document = await resp.json(content_type=None)
        prices = parse(document)
    except Exception:
        log.warning("Could not refresh model prices from the registry; keeping the last good ones",
                    exc_info=True)
        return False
    if not prices:
        log.warning("The registry's pricing document had no prices; keeping the last good ones")
        return False
    set_prices(prices, str(document.get("fetched_at") or ""))
    log.info("Loaded registry prices for %d models", len(prices))
    return True
