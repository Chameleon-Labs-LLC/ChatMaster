"""Tests for the decision model service (Jev provider). No test calls the real API."""
import asyncio
import logging

import pytest

from app import decision_model
from app.config import DecisionModelSettings
from app.decision_model import (
    DecisionModelError,
    JevDecisionModel,
    Question,
    build_decision_model,
)

QUESTIONS = {
    "secret": Question("Does it contain a credential?"),
    "personal_data": Question("Does it contain personal data?"),
}

GOOD_ANSWERS = {
    "secret": {"type": "noul", "noul": 0.02},
    "personal_data": {"type": "noul", "noul": 0.9},
}


class _Resp:
    def __init__(self, status=200, body=None, headers=None, not_json=False):
        self.status = status
        self._body = body if body is not None else {}
        self.headers = headers or {}
        self._not_json = not_json

    async def json(self, content_type=None):
        if self._not_json:
            raise ValueError("not json")
        return self._body

    async def text(self):
        return ""

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


class _Session:
    """Fake aiohttp.ClientSession; replies come from the class-level queue."""

    replies: list = []
    requests: list = []
    raise_exc = None

    def __init__(self, *a, **k):
        pass

    def post(self, url, json=None, headers=None, **k):
        _Session.requests.append({"url": url, "json": json, "headers": headers})
        if _Session.raise_exc is not None:
            raise _Session.raise_exc
        reply = _Session.replies.pop(0) if len(_Session.replies) > 1 else _Session.replies[0]
        return reply

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


def _ok(answers=None):
    return _Resp(200, {"model": "jev-latest", "answers": answers if answers is not None else GOOD_ANSWERS, "usage": {}})


@pytest.fixture
def session(monkeypatch):
    _Session.replies = [_ok()]
    _Session.requests = []
    _Session.raise_exc = None
    monkeypatch.setattr(decision_model.aiohttp, "ClientSession", _Session)
    monkeypatch.setenv("TYPESAFE_API_KEY", "test-key")

    async def _no_sleep(_s):
        return None

    monkeypatch.setattr(decision_model.asyncio, "sleep", _no_sleep)
    return _Session


@pytest.fixture
def model(session):
    return JevDecisionModel(model="jev-latest", timeout_s=8)


async def test_decide_returns_probability_per_question(model):
    assert await model.decide("text", QUESTIONS) == {"secret": 0.02, "personal_data": 0.9}


async def test_request_shape(model, session):
    await model.decide("text", QUESTIONS)
    assert len(session.requests) == 1
    sent = session.requests[0]
    assert sent["url"] == "https://api.typesafe.ai/v1/systemone"
    assert sent["headers"]["Authorization"] == "Bearer test-key"
    assert sent["json"] == {
        "model": "jev-latest",
        "state": "text",
        "questions": {
            "secret": {"type": "noul", "instructions": "Does it contain a credential?"},
            "personal_data": {"type": "noul", "instructions": "Does it contain personal data?"},
        },
    }


@pytest.mark.parametrize("answers", [
    {"secret": {"type": "noul", "noul": 0.1}},
    {"secret": {"type": "noul", "noul": "high"}, "personal_data": {"type": "noul", "noul": 0.1}},
    {"secret": {"type": "noul", "noul": float("nan")}, "personal_data": {"type": "noul", "noul": 0.1}},
    {"secret": {"type": "noul", "noul": 1.5}, "personal_data": {"type": "noul", "noul": 0.1}},
    {"secret": {"type": "noul", "noul": True}, "personal_data": {"type": "noul", "noul": 0.1}},
    {"secret": {"type": "choice", "choice": "no"}, "personal_data": {"type": "noul", "noul": 0.1}},
])
async def test_unusable_answer_raises(answers, model, session):
    session.replies = [_ok(answers)]
    with pytest.raises(DecisionModelError):
        await model.decide("text", QUESTIONS)


@pytest.mark.parametrize("status", [400, 401, 413, 422, 500])
async def test_http_error_raises_without_retry(status, model, session):
    session.replies = [_Resp(status, {"detail": "nope"})]
    with pytest.raises(DecisionModelError):
        await model.decide("text", QUESTIONS)
    assert len(session.requests) == 1


@pytest.mark.parametrize("status", [429, 529])
async def test_retries_then_succeeds(status, model, session):
    session.replies = [_Resp(status, {"detail": "busy"}, headers={"Retry-After": "1"}), _ok()]
    assert await model.decide("text", QUESTIONS) == {"secret": 0.02, "personal_data": 0.9}
    assert len(session.requests) == 2


async def test_retries_stop_after_two(model, session):
    session.replies = [_Resp(429, {"detail": "busy"})]
    with pytest.raises(DecisionModelError):
        await model.decide("text", QUESTIONS)
    assert len(session.requests) == 3


async def test_timeout_raises(model, session):
    session.raise_exc = asyncio.TimeoutError()
    with pytest.raises(DecisionModelError):
        await model.decide("text", QUESTIONS)


class _HangingResp(_Resp):
    async def __aenter__(self):
        await asyncio.Event().wait()  # never completes


async def test_total_budget_covers_a_reply_that_never_completes(session):
    session.replies = [_HangingResp()]
    model = JevDecisionModel(model="jev-latest", timeout_s=0.05)
    with pytest.raises(DecisionModelError):
        await model.decide("text", QUESTIONS)


async def test_body_not_json_raises(model, session, caplog):
    session.replies = [_Resp(200, not_json=True)]
    with caplog.at_level(logging.ERROR):
        with pytest.raises(DecisionModelError):
            await model.decide("text", QUESTIONS)
    assert "200" in caplog.text


async def test_unparseable_200_logs_status_and_sorted_keys(model, session, caplog):
    session.replies = [_Resp(200, {"zeta": 1, "alpha": 2})]
    with caplog.at_level(logging.ERROR):
        with pytest.raises(DecisionModelError):
            await model.decide("text", QUESTIONS)
    assert "['alpha', 'zeta']" in caplog.text


async def test_missing_key_raises(monkeypatch, session):
    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)
    model = JevDecisionModel(model="jev-latest", timeout_s=8)
    with pytest.raises(DecisionModelError):
        await model.decide("text", QUESTIONS)
    assert session.requests == []


async def test_key_never_in_logs_or_error(model, session, caplog):
    session.replies = [_Resp(401, {"detail": "bad key"})]
    with caplog.at_level(logging.DEBUG):
        with pytest.raises(DecisionModelError) as exc:
            await model.decide("text", QUESTIONS)
    assert "test-key" not in caplog.text
    assert "test-key" not in str(exc.value)


async def test_empty_questions_raises(model, session):
    with pytest.raises(DecisionModelError):
        await model.decide("text", {})
    assert session.requests == []


def test_build_returns_none_when_off():
    assert build_decision_model(None) is None
    assert build_decision_model(
        DecisionModelSettings(enabled=False, provider="jev", model="jev-latest", timeout_s=8)
    ) is None


def test_build_unknown_provider_returns_none_and_logs_error(caplog):
    settings = DecisionModelSettings(enabled=True, provider="nope", model="m", timeout_s=8)
    with caplog.at_level(logging.ERROR):
        assert build_decision_model(settings) is None
    assert "nope" in caplog.text


def test_build_jev():
    settings = DecisionModelSettings(enabled=True, provider="jev", model="jev-latest", timeout_s=8)
    assert isinstance(build_decision_model(settings), JevDecisionModel)


def test_is_configured_follows_the_key_variable(monkeypatch):
    assert decision_model.API_KEY_ENV == "TYPESAFE_API_KEY"
    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)
    model = JevDecisionModel(model="jev-latest", timeout_s=8)
    assert model.is_configured is False
    monkeypatch.setenv("TYPESAFE_API_KEY", "k" * 8)
    assert model.is_configured is True


@pytest.mark.parametrize("key, level, words", [
    (None, logging.WARNING, ["TYPESAFE_API_KEY", "privately"]),
    ("k" * 8, logging.INFO, ["ready"]),
])
def test_startup_state_logging(monkeypatch, caplog, key, level, words):
    if key is None:
        monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)
    else:
        monkeypatch.setenv("TYPESAFE_API_KEY", key)
    model = JevDecisionModel(model="jev-latest", timeout_s=8)
    with caplog.at_level(logging.INFO, logger="app.decision_model"):
        decision_model.log_startup_state(model)
    (record,) = [r for r in caplog.records if r.name == "app.decision_model"]
    assert record.levelno == level
    for word in words:
        assert word in record.getMessage()
    assert "k" * 8 not in caplog.text


def test_startup_state_logging_when_off(caplog):
    with caplog.at_level(logging.INFO, logger="app.decision_model"):
        decision_model.log_startup_state(None)
    (record,) = [r for r in caplog.records if r.name == "app.decision_model"]
    assert record.levelno == logging.INFO and "off" in record.getMessage()
