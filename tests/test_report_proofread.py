"""Ops #65: minor spelling and grammar fixes before a report is filed."""
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.report_proofread import asks_for_original, proofread_report


def _classifier(reply=None, exc=None):
    query = AsyncMock(side_effect=exc) if exc else AsyncMock(return_value=reply)
    return SimpleNamespace(query=query)


def _answer(title, details):
    return json.dumps({"title": title, "details": details})


async def test_small_corrections_are_kept():
    c = _classifier(_answer("Login button does nothing", "When I click the login button, nothing happens."))
    out = await proofread_report(c, "Login buton does nothing", "when i click the login buton nothing happens")
    assert out.title == "Login button does nothing"
    assert out.details == "When I click the login button, nothing happens."
    _, kwargs = c.query.await_args
    assert "Never change the meaning" in kwargs["system_prompt"]


async def test_a_fenced_json_answer_is_read():
    c = _classifier("```json\n" + _answer("Crash on start", "It crashes on start.") + "\n```")
    out = await proofread_report(c, "Crash on strat", "It crashes on strat.")
    assert out == ("Crash on start", "It crashes on start.")


@pytest.mark.parametrize("reply", [
    _answer("Something else entirely", "A completely different report about billing problems."),
    _answer("Crash on start", "It crashes."),                 # too much removed
    _answer("Crash on start", "Run `npm start` and it crashes."),  # code changed
    "not json",
    json.dumps(["a list"]),
    _answer(None, "x"),
])
async def test_large_or_unreadable_changes_keep_the_original(reply):
    out = await proofread_report(_classifier(reply), "Crash on strat", "Run `npm strat` and it crashes on start.")
    assert out is None


async def test_unchanged_failed_or_skipped_gives_none():
    assert await proofread_report(_classifier(_answer("Fine", "All fine.")), "Fine", "All fine.") is None
    assert await proofread_report(_classifier(exc=RuntimeError("down")), "Fine", "All fine.") is None
    assert await proofread_report(None, "Fine", "All fine.") is None
    long = "word " * 101  # past the 500 characters the preview shows
    c = _classifier(_answer("Fine", long))
    assert await proofread_report(c, "Fine", long) is None
    c.query.assert_not_awaited()


async def test_urls_must_survive():
    c = _classifier(_answer("Broken link", "See https://example.com/b for details."))
    assert await proofread_report(c, "Broken link", "See https://example.com/a for detials.") is None


@pytest.mark.parametrize("text,expected", [
    ("orig", True), ("Original", True), ("use orig please", True), ("ORIG!", True),
    ("the original bug is worse than this one", False), ("", False), ("origin", False),
    ("use original", True), ("keep my original wording", True),
    ("what was the original?", False), ("original what", False),
    ("orig2", False), ("original_bug", False),
])
def test_asks_for_original(text, expected):
    assert asks_for_original(text) is expected


async def test_a_report_with_empty_details_is_still_proofread():
    """PR 101 review: an empty field stays empty and does not stop the
    other one from being corrected."""
    c = _classifier(_answer("Crash on start", ""))
    assert await proofread_report(c, "Crash on strat", "") == ("Crash on start", "")
    c = _classifier(_answer("Crash on start", "(nothing)"))
    assert await proofread_report(c, "Crash on strat", "") == ("Crash on start", "")


async def test_only_text_the_preview_shows_is_proofread():
    """PR 101 review: every correction must be visible before Confirm."""
    c = _classifier(_answer("Fine", "x"))
    assert await proofread_report(c, "T" * 201, "short") is None
    assert await proofread_report(c, "Fine", "y" * 501) is None
    c.query.assert_not_awaited()


async def test_a_short_title_keeps_a_small_fix():
    c = _classifier(_answer("Bug.", "It crashes on start."))
    assert await proofread_report(c, "bug", "It crashes on strat.") == ("Bug.", "It crashes on start.")


async def test_a_correction_longer_than_the_preview_is_dropped():
    """Council review: a corrected field must still fit what the preview
    shows, or the reporter could confirm text they never saw."""
    c = _classifier(_answer("Fine", "a" * 499 + " and more words"))
    assert await proofread_report(c, "Fine", "a" * 499) is None
    c = _classifier(_answer("t" * 195 + " extra words!", "Fine."))
    assert await proofread_report(c, "t" * 195, "Fine") is None


@pytest.mark.parametrize("original,corrected", [
    ("Run ``npm strat`` to reproduce it.", "Run ``npm start`` to reproduce it."),
    ("Run:\n```\nnpm strat\n```\nit crashes.", "Run:\n```\nnpm start\n```\nIt crashes."),
    ("Run ``echo `helo` now`` to reproduce.", "Run ``echo `hello` now`` to reproduce."),
])
async def test_code_with_any_backtick_count_is_kept_as_written(original, corrected):
    c = _classifier(_answer("Crash", corrected))
    assert await proofread_report(c, "Crash", original) is None


@pytest.mark.parametrize("error, token_key", [
    ("`temperature` is deprecated for this model.", "max_tokens"),
    ("'temperature' does not support 0.0; use 'max_completion_tokens'", "max_completion_tokens"),
])
async def test_classifier_query_retries_without_temperature(error, token_key):
    from app.llm_classifier import LLMClassifier

    ok = {"choices": [{"message": {"content": " fixed "}}]}
    classifier = LLMClassifier.__new__(LLMClassifier)
    classifier._litellm = SimpleNamespace(
        acompletion=AsyncMock(side_effect=[Exception(error), ok])
    )
    classifier._model = "test/model"
    classifier._timeout = 10
    classifier._api_base = None

    assert await classifier.query("hi", max_tokens=40) == "fixed"
    first, second = classifier._litellm.acompletion.await_args_list
    assert first.kwargs["temperature"] == 0.0
    assert "temperature" not in second.kwargs
    assert second.kwargs[token_key] == 40
    assert set(second.kwargs) & {"max_tokens", "max_completion_tokens"} == {token_key}


async def test_classifier_query_raises_other_errors():
    from app.llm_classifier import LLMClassifier

    classifier = LLMClassifier.__new__(LLMClassifier)
    classifier._litellm = SimpleNamespace(
        acompletion=AsyncMock(side_effect=Exception("402 Payment Required"))
    )
    classifier._model = "test/model"
    classifier._timeout = 10
    classifier._api_base = None

    with pytest.raises(Exception, match="402"):
        await classifier.query("hi")
    classifier._litellm.acompletion.assert_awaited_once()
