"""Tests for the /feedback outbox delivery worker (network fully stubbed)."""

from unittest.mock import AsyncMock, MagicMock

import pytest

from app.feedback import BACKOFF_SECONDS, MAX_ATTEMPTS, MAX_BACKOFF, deliver_due_feedback, next_backoff


class _StubResp:
    def __init__(self, status, body=None):
        self.status = status
        self._body = body or {}

    async def json(self):
        return self._body

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False


class _StubSession:
    def __init__(self, resp):
        self._resp = resp
        self.calls = []

    def post(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return self._resp

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False


def _row(**over):
    row = {
        "id": 1, "guild_id": "42", "user_id": "777", "display_name": "lg",
        "product": "quickstock", "feedback_type": "improvement", "sentiment": "negative",
        "title": "Import flow needs fewer clicks",
        "body": "The QS import flow takes too many clicks to finish a batch.",
        "attempts": 0,
    }
    row.update(over)
    return row


def _storage(rows):
    st = MagicMock()
    st.get_due_feedback = AsyncMock(return_value=rows)
    st.mark_feedback_delivered = AsyncMock()
    st.mark_feedback_retry = AsyncMock()
    st.mark_feedback_failed = AsyncMock()
    return st


@pytest.mark.asyncio
async def test_success_marks_delivered_and_sends_contract_payload():
    session = _StubSession(_StubResp(200, {"success": True, "id": "cl_abc"}))
    st = _storage([_row()])
    n = await deliver_due_feedback(st, "https://x/ingest", "sekrit", session_factory=lambda: session)
    assert n == 1
    st.mark_feedback_delivered.assert_awaited_once_with(1, "cl_abc")
    url, kwargs = session.calls[0]
    assert url == "https://x/ingest"
    assert kwargs["headers"]["X-Ingest-Secret"] == "sekrit"
    payload = kwargs["json"]
    assert payload["suggestionType"] == "improvement"
    assert payload["discordUserId"] == "777"
    assert payload["discordGuildId"] == "42"
    assert "description" in payload and "title" in payload


@pytest.mark.asyncio
async def test_none_fields_are_omitted_not_null():
    session = _StubSession(_StubResp(200, {"success": True, "id": "cl_abc"}))
    st = _storage([_row(guild_id=None, sentiment=None, display_name=None)])
    await deliver_due_feedback(st, "https://x/ingest", "s", session_factory=lambda: session)
    payload = session.calls[0][1]["json"]
    assert "discordGuildId" not in payload
    assert "sentiment" not in payload
    assert "name" not in payload


@pytest.mark.asyncio
async def test_4xx_fast_fails_but_429_retries():
    st = _storage([_row()])
    await deliver_due_feedback(st, "u", "s", session_factory=lambda: _StubSession(_StubResp(401)))
    st.mark_feedback_failed.assert_awaited_once_with(1)

    st2 = _storage([_row()])
    await deliver_due_feedback(st2, "u", "s", session_factory=lambda: _StubSession(_StubResp(429)))
    st2.mark_feedback_failed.assert_not_awaited()
    st2.mark_feedback_retry.assert_awaited_once()


@pytest.mark.asyncio
async def test_5xx_and_network_error_schedule_retry():
    st = _storage([_row()])
    await deliver_due_feedback(st, "u", "s", session_factory=lambda: _StubSession(_StubResp(500)))
    st.mark_feedback_retry.assert_awaited_once()

    class _BoomSession:
        async def __aenter__(self):
            raise ConnectionError("down")

        async def __aexit__(self, *args):
            return False

    st2 = _storage([_row()])
    await deliver_due_feedback(st2, "u", "s", session_factory=lambda: _BoomSession())
    st2.mark_feedback_retry.assert_awaited_once()


@pytest.mark.asyncio
async def test_attempt_cap_marks_failed():
    st = _storage([_row(attempts=MAX_ATTEMPTS - 1)])
    await deliver_due_feedback(st, "u", "s", session_factory=lambda: _StubSession(_StubResp(500)))
    st.mark_feedback_failed.assert_awaited_once_with(1)
    st.mark_feedback_retry.assert_not_awaited()


def test_backoff_schedule_grows_then_caps():
    assert [next_backoff(i) for i in range(len(BACKOFF_SECONDS))] == BACKOFF_SECONDS
    assert next_backoff(len(BACKOFF_SECONDS)) == MAX_BACKOFF
    assert next_backoff(49) == MAX_BACKOFF
