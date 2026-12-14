"""A chat reply has no time limit (#13). These cover what that needs around
the tool loop: the dead-connection guard on a model call, and sessions and
locks that survive a turn longer than the idle cutoff."""

import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import app.llm_client as llm_client_mod
from app.conversation_router import ConversationKey, ConversationRouter
from app.discord_client import BBSBot
from app.llm_client import LLMClient
from tests.test_model_families import _make_settings

KEY = ConversationKey(guild_id=42, channel_id=777, thread_id=None, user_id=7)


class _FakeTimeout(Exception):
    def __init__(self, message, model, llm_provider):
        super().__init__(message)
        self.model = model


def _client_with(acompletion):
    client = LLMClient(_make_settings("gpt-5"))
    client._litellm = SimpleNamespace(
        acompletion=acompletion, exceptions=SimpleNamespace(Timeout=_FakeTimeout)
    )
    return client


def test_chat_calls_do_not_use_the_configured_timeout():
    client = LLMClient(_make_settings("gpt-5"))  # timeout_s=30 in these settings
    assert client._timeout == llm_client_mod.LLM_HANG_GUARD_SECONDS == 600


async def test_guard_covers_the_whole_call_including_retries(monkeypatch):
    """Each attempt stays under its own limit, but together they never answer:
    the one guard around the call ends it."""
    monkeypatch.setattr(llm_client_mod, "LLM_HANG_GUARD_SECONDS", 0.05)
    attempts = 0

    async def retrying_forever(**kwargs):
        nonlocal attempts
        while True:
            attempts += 1
            await asyncio.sleep(0.02)

    client = _client_with(retrying_forever)
    with pytest.raises(_FakeTimeout) as err:
        await client.litellm_compat.acompletion(model="gpt-5", messages=[])
    assert err.value.model == "gpt-5"
    assert attempts >= 2


async def test_guard_leaves_an_answering_call_alone(monkeypatch):
    monkeypatch.setattr(llm_client_mod, "LLM_HANG_GUARD_SECONDS", 5)

    async def answers(**kwargs):
        await asyncio.sleep(0.05)
        return {"choices": [{"message": {"content": "hi"}}]}

    client = _client_with(answers)
    resp = await client.litellm_compat.acompletion(model="gpt-5", messages=[])
    assert resp["choices"][0]["message"]["content"] == "hi"


async def test_router_reports_a_running_turn_and_keeps_its_lock():
    router = ConversationRouter()
    assert router.is_busy(KEY) is False
    lock = await router.get_lock(KEY)
    assert router.is_busy(KEY) is False
    async with lock:
        assert router.is_busy(KEY) is True
        # No session is registered, but the lock is held: it must stay.
        assert router.cleanup_locks(set()) == 0
        assert await router.get_lock(KEY) is lock
    assert router.cleanup_locks(set()) == 1


def _cleanup_bot(session):
    bot = object.__new__(BBSBot)
    bot._connection = SimpleNamespace(user=SimpleNamespace(id=999, display_name="ChatMaster"))
    bot.conversation_router = ConversationRouter()
    bot._sessions = {KEY: session}
    bot.cfg = SimpleNamespace(llm=SimpleNamespace(session_timeout_minutes=1))
    bot.get_guild = lambda guild_id: None
    bot._update_bot_status = AsyncMock()
    return bot


async def test_cleanup_keeps_a_session_whose_reply_is_still_running():
    session = SimpleNamespace(last_active=time.monotonic() - 10_000, last_active_at=0.0)
    bot = _cleanup_bot(session)
    lock = await bot.conversation_router.get_lock(KEY)

    async with lock:
        await BBSBot._cleanup_chatting_roles.coro(bot)
        assert bot._sessions[KEY] is session
        assert await bot.conversation_router.get_lock(KEY) is lock

    # Once the turn is over, the same idle session is evicted as before.
    await BBSBot._cleanup_chatting_roles.coro(bot)
    assert KEY not in bot._sessions


async def test_a_finished_turn_counts_as_activity():
    session = SimpleNamespace(last_active=time.monotonic() - 10_000, last_active_at=0.0)
    bot = _cleanup_bot(session)
    lock = await bot.conversation_router.get_lock(KEY)

    async with bot._conversation_turn(lock, KEY, session):
        assert lock.locked()
    assert not lock.locked()
    assert time.monotonic() - session.last_active < 5
    # The wall-clock copy, which a restart snapshot keeps, is refreshed too.
    assert time.time() - session.last_active_at < 5

    await BBSBot._cleanup_chatting_roles.coro(bot)
    assert bot._sessions[KEY] is session


async def test_cleanup_spares_a_session_that_wakes_while_cleanup_awaits():
    """A message that arrives while cleanup is fetching the member makes the
    session active again; cleanup must not delete it or take its role."""
    session = SimpleNamespace(last_active=time.monotonic() - 10_000, last_active_at=0.0)
    bot = _cleanup_bot(session)
    bot._remove_chatting_role = AsyncMock()

    async def fetch_member(user_id):
        session.last_active = time.monotonic()  # the user spoke meanwhile
        return SimpleNamespace(id=user_id)

    bot.get_guild = lambda guild_id: SimpleNamespace(fetch_member=fetch_member)
    await BBSBot._cleanup_chatting_roles.coro(bot)

    assert bot._sessions[KEY] is session
    bot._remove_chatting_role.assert_not_awaited()


async def test_cleanup_does_not_delete_a_session_replaced_while_it_awaits():
    session = SimpleNamespace(last_active=time.monotonic() - 10_000, last_active_at=0.0)
    bot = _cleanup_bot(session)
    replacement = SimpleNamespace(last_active=time.monotonic())

    async def remove_role(member):
        bot._sessions[KEY] = replacement

    async def fetch_member(user_id):
        return SimpleNamespace(id=user_id)

    bot._remove_chatting_role = remove_role
    bot.get_guild = lambda guild_id: SimpleNamespace(fetch_member=fetch_member)
    await BBSBot._cleanup_chatting_roles.coro(bot)

    assert bot._sessions[KEY] is replacement


async def test_a_finished_turn_does_not_revive_a_reset_session():
    session = SimpleNamespace(last_active=123.0, last_active_at=1.0)
    bot = _cleanup_bot(session)
    lock = await bot.conversation_router.get_lock(KEY)

    async with bot._conversation_turn(lock, KEY, session):
        del bot._sessions[KEY]  # /llm reset during the reply
    assert session.last_active == 123.0
    assert KEY not in bot._sessions

    replacement = SimpleNamespace(last_active=456.0, last_active_at=2.0)
    async with bot._conversation_turn(lock, KEY, session):
        bot._sessions[KEY] = replacement
    assert replacement.last_active == 456.0


async def test_a_failed_turn_releases_the_lock_and_counts_as_activity():
    session = SimpleNamespace(last_active=0.0, last_active_at=0.0)
    bot = _cleanup_bot(session)
    lock = await bot.conversation_router.get_lock(KEY)

    with pytest.raises(RuntimeError):
        async with bot._conversation_turn(lock, KEY, session):
            raise RuntimeError("boom")
    assert not lock.locked()
    assert session.last_active > 0.0
