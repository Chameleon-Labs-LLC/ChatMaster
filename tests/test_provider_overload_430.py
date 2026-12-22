"""Auto-report #430: a provider's temporary overload (Gemini 503 "high
demand") is retried before the turn fails, the user is told plainly, and
an outage files one auto-report an hour per server."""

import inspect
from types import SimpleNamespace

import litellm
import pytest

import app.llm_client as lc
from app.llm_client import LLMClient, is_provider_overload


def _overload(msg="This model is currently experiencing high demand."):
    return litellm.exceptions.ServiceUnavailableError(
        message=msg, llm_provider="gemini", model="gemini/gemini-x")


def test_overload_detection():
    assert is_provider_overload(_overload())
    assert is_provider_overload(SimpleNamespace(status_code=529))
    e = litellm.exceptions.InternalServerError(
        message="Overloaded", llm_provider="anthropic", model="m")
    assert is_provider_overload(e)
    assert not is_provider_overload(litellm.exceptions.RateLimitError(
        message="slow down", llm_provider="openai", model="m"))
    assert not is_provider_overload(litellm.exceptions.BadRequestError(
        message="bad", llm_provider="openai", model="m"))
    assert not is_provider_overload(ValueError("unavailable"))


def _client(results):
    calls = []

    async def acompletion(**kwargs):
        calls.append(kwargs)
        r = results.pop(0)
        if isinstance(r, BaseException):
            raise r
        return r

    c = LLMClient.__new__(LLMClient)
    c._litellm = SimpleNamespace(acompletion=acompletion, exceptions=litellm.exceptions)
    return c, calls


@pytest.fixture(autouse=True)
def _no_wait(monkeypatch):
    monkeypatch.setattr(lc, "OVERLOAD_RETRY_DELAYS", (0.0, 0.0))


async def test_overload_is_retried_and_checks_access_before_each_retry():
    c, calls = _client([_overload(), _overload(), "ok"])
    checks = []
    out = await c._acompletion_compat(model="gemini/x", messages=[], _before_retry=lambda: checks.append(1))
    assert out == "ok" and len(calls) == 3 and len(checks) == 2


async def test_overload_gives_up_after_the_retries():
    c, calls = _client([_overload(), _overload(), _overload()])
    with pytest.raises(litellm.exceptions.ServiceUnavailableError):
        await c._acompletion_compat(model="gemini/x", messages=[])
    assert len(calls) == 3


async def test_other_errors_are_not_retried():
    c, calls = _client([litellm.exceptions.RateLimitError(message="429", llm_provider="x", model="m")])
    with pytest.raises(litellm.exceptions.RateLimitError):
        await c._acompletion_compat(model="m", messages=[])
    assert len(calls) == 1


async def test_a_failed_access_check_stops_the_retry():
    c, calls = _client([_overload(), "ok"])

    def check():
        raise PermissionError("revoked")

    with pytest.raises(PermissionError):
        await c._acompletion_compat(model="m", messages=[], _before_retry=check)
    assert len(calls) == 1


async def test_the_self_healing_retry_also_survives_an_overload():
    rejected = litellm.exceptions.BadRequestError(
        message="`temperature` is deprecated for this model", llm_provider="anthropic", model="m")
    c, calls = _client([rejected, _overload(), "ok"])
    out = await c._acompletion_compat(model="m", messages=[], temperature=0.5)
    assert out == "ok" and "temperature" not in calls[-1]


def test_overload_reported_once_an_hour_per_server():
    import app.discord_client as dc

    dc._OVERLOAD_REPORTED_AT.clear()
    assert dc._overload_report_due(1, "ServiceUnavailableError", now=100.0)
    assert not dc._overload_report_due(1, "ServiceUnavailableError", now=200.0)
    assert dc._overload_report_due(2, "ServiceUnavailableError", now=200.0)
    assert dc._overload_report_due(1, "InternalServerError", now=200.0)
    assert dc._overload_report_due(1, "ServiceUnavailableError", now=100.0 + 3601)
    dc._OVERLOAD_REPORTED_AT.clear()


def test_chat_error_says_the_provider_is_overloaded():
    from app.discord_client import BBSBot

    src = inspect.getsource(BBSBot)
    at = src.index('context="LLM chat completion failed"')
    block = src[src.rindex("overloaded = is_provider_overload(e)", 0, at):at]
    assert "provider is overloaded right now" in block
    assert "_overload_report_due(" in block
