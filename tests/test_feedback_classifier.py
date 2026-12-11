"""Tests for the /feedback mini-LLM classifier (LLM fully mocked)."""

import json
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.feedback import FeedbackClassification, classify_feedback


def _llm(reply: str):
    client = MagicMock()
    client.chat_simple = AsyncMock(return_value=reply)
    return client


GOOD = json.dumps({
    "product": "quickstock", "type": "improvement", "sentiment": "negative",
    "title": "Import flow needs fewer clicks",
    "looks_like_repo_bug": False, "matched_project": None,
})


@pytest.mark.asyncio
async def test_valid_json_is_parsed():
    c = await classify_feedback(_llm(GOOD), "claude-haiku-4-5", "The import flow is clunky", ["ImageAI"])
    assert c.product == "quickstock"
    assert c.feedback_type == "improvement"
    assert c.sentiment == "negative"
    assert c.title == "Import flow needs fewer clicks"
    assert c.looks_like_repo_bug is False


@pytest.mark.asyncio
async def test_fenced_json_is_parsed():
    c = await classify_feedback(_llm(f"```json\n{GOOD}\n```"), "m", "text goes here", [])
    assert c.product == "quickstock"


@pytest.mark.asyncio
async def test_malformed_json_falls_back_to_defaults():
    c = await classify_feedback(_llm("not json at all"), "m", "This thing is broken somehow", [])
    assert c.product == "general"
    assert c.feedback_type == "other"
    assert c.sentiment == "neutral"
    assert c.title.startswith("This thing is broken")


@pytest.mark.asyncio
async def test_llm_exception_falls_back_to_defaults():
    client = MagicMock()
    client.chat_simple = AsyncMock(side_effect=RuntimeError("api down"))
    c = await classify_feedback(client, "m", "Some feedback body here", [])
    assert c.product == "general"


@pytest.mark.asyncio
async def test_invalid_enum_values_are_replaced():
    bad = json.dumps({"product": "winamp", "type": "rant", "sentiment": "furious",
                      "title": "ok title here", "looks_like_repo_bug": False, "matched_project": None})
    c = await classify_feedback(_llm(bad), "m", "whatever the user wrote", [])
    assert c.product == "general" and c.feedback_type == "other" and c.sentiment == "neutral"


@pytest.mark.asyncio
async def test_matched_project_must_be_in_registered_list():
    hallucinated = json.dumps({"product": "chatmaster", "type": "bug", "sentiment": "negative",
                               "title": "Crash on startup maybe", "looks_like_repo_bug": True,
                               "matched_project": "NotARealProject"})
    c = await classify_feedback(_llm(hallucinated), "m", "it crashes", ["ImageAI", "QuickStock"])
    assert c.matched_project is None
    assert c.looks_like_repo_bug is False  # nudge requires a verified project

    legit = json.dumps({"product": "chatmaster", "type": "bug", "sentiment": "negative",
                        "title": "Crash on startup maybe", "looks_like_repo_bug": True,
                        "matched_project": "ImageAI"})
    c2 = await classify_feedback(_llm(legit), "m", "it crashes", ["ImageAI", "QuickStock"])
    assert c2.matched_project == "ImageAI" and c2.looks_like_repo_bug is True


@pytest.mark.asyncio
async def test_title_is_clamped_and_never_too_short():
    long_title = json.dumps({"product": "general", "type": "other", "sentiment": "neutral",
                             "title": "x" * 500, "looks_like_repo_bug": False, "matched_project": None})
    c = await classify_feedback(_llm(long_title), "m", "some body text here at least", [])
    assert 5 <= len(c.title) <= 200


@pytest.mark.asyncio
async def test_single_line_fenced_json_is_parsed():
    c = await classify_feedback(_llm(f"```json{GOOD}```"), "m", "text goes here", [])
    assert c.product == "quickstock"
    c2 = await classify_feedback(_llm(f"```{GOOD}```"), "m", "text goes here", [])
    assert c2.product == "quickstock"
