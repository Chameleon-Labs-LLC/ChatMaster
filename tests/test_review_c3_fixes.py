"""Regression tests for channel-search cache isolation
and /multi_llm continue actually extending the running conversation."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace

from app.discord_client import BBSBot
from app.multi_llm_pool import ConversationOrchestrator, PersonalityConfig


# ---------------------------------------------------------------------------
# Channel-search cache isolation (requester access fingerprint in cache key)
# ---------------------------------------------------------------------------

_READ_PERMS = SimpleNamespace(read_messages=True, read_message_history=True)
_NO_PERMS = SimpleNamespace(read_messages=False, read_message_history=False)


class FakeChannel:
    def __init__(self, channel_id: int, name: str, messages: list, readers: set[int]):
        self.id = channel_id
        self.name = name
        self._messages = messages
        self._readers = readers

    def permissions_for(self, member):
        if getattr(member, "is_bot_member", False):
            return _READ_PERMS
        return _READ_PERMS if member.id in self._readers else _NO_PERMS

    def history(self, **kwargs):
        messages = self._messages

        async def _gen():
            for msg in messages:
                yield msg

        return _gen()


def _msg(content: str) -> SimpleNamespace:
    return SimpleNamespace(
        author=SimpleNamespace(bot=False, display_name="Alice", name="alice", id=1),
        content=content,
        created_at=datetime.now(timezone.utc),
        jump_url="https://discord.com/channels/1/2/3",
    )


def _search_request(query: str) -> SimpleNamespace:
    return SimpleNamespace(
        query=query,
        scope="all_channels",
        from_user=None,
        max_results=5,
        since_date=None,
        until_date=None,
        channel_name=None,
        search_type="keyword",
    )


def _make_search_bot() -> BBSBot:
    bot = object.__new__(BBSBot)
    bot._search_cache = {}
    return bot


async def test_channel_search_cache_not_shared_across_access_levels():
    privileged = SimpleNamespace(id=10)
    restricted = SimpleNamespace(id=20)
    public = FakeChannel(100, "general", [_msg("zebra in public")], readers={10, 20})
    secret = FakeChannel(200, "secret", [_msg("zebra secret plan")], readers={10})
    guild = SimpleNamespace(
        text_channels=[public, secret],
        me=SimpleNamespace(is_bot_member=True),
    )
    bot = _make_search_bot()

    result_privileged = await bot._execute_channel_search(
        _search_request("zebra"), channel=public, guild=guild, member=privileged
    )
    assert "zebra secret plan" in result_privileged

    result_restricted = await bot._execute_channel_search(
        _search_request("zebra"), channel=public, guild=guild, member=restricted
    )
    assert "zebra secret plan" not in result_restricted
    assert "zebra in public" in result_restricted

    # Two distinct cache entries: one per access fingerprint
    assert len(bot._search_cache) == 2


async def test_channel_search_cache_still_hits_for_same_access():
    member = SimpleNamespace(id=10)
    channel = FakeChannel(100, "general", [_msg("zebra one")], readers={10})
    guild = SimpleNamespace(
        text_channels=[channel],
        me=SimpleNamespace(is_bot_member=True),
    )
    bot = _make_search_bot()

    first = await bot._execute_channel_search(
        _search_request("zebra"), channel=channel, guild=guild, member=member
    )
    # Change the underlying history; a cache hit returns the original result
    channel._messages = [_msg("zebra two")]
    second = await bot._execute_channel_search(
        _search_request("zebra"), channel=channel, guild=guild, member=member
    )
    assert second == first


# ---------------------------------------------------------------------------
# /multi_llm continue extends the running conversation loop
# ---------------------------------------------------------------------------


class FakeConversationStorage:
    def __init__(self, max_rounds: int = 2):
        self.active = True
        self.max_rounds = max_rounds
        self.rounds_recorded = 0

    async def get_conversation_state(self, channel_id):
        return {
            "active": self.active,
            "max_rounds": self.max_rounds,
            "started_by": 1,
            "active_user_ids": [],
        }

    async def update_conversation_round(self, channel_id):
        self.rounds_recorded += 1

    async def stop_multi_llm_conversation(self, channel_id):
        self.active = False


class FakeGatedPool:
    def __init__(self):
        self.calls = 0
        self.gate = asyncio.Event()

    async def orchestrate_conversation_round(self, **kwargs):
        self.calls += 1
        await self.gate.wait()
        return []


def _personality() -> PersonalityConfig:
    return PersonalityConfig(id=1, name="Tester", system_prompt="test")


async def test_continue_conversation_extends_running_loop():
    storage = FakeConversationStorage(max_rounds=2)
    pool = FakeGatedPool()
    orchestrator = ConversationOrchestrator(pool=pool, storage=storage)

    task = asyncio.create_task(orchestrator._conversation_loop(
        channel_id=1,
        personalities=[_personality()],
        initial_message="hello",
        user_id=1,
        username="tester",
        channel_name="general",
        max_rounds=2,
        compression_threshold=10,
        on_response=None,
    ))
    orchestrator._active_conversations[1] = task

    # Wait until the loop is inside round 1
    while pool.calls < 1:
        await asyncio.sleep(0.01)

    assert await orchestrator.continue_conversation(1, additional_rounds=2) is True
    pool.gate.set()
    await task

    assert pool.calls == 4
    assert storage.rounds_recorded == 4
    assert 1 not in orchestrator._extra_rounds


async def test_continue_conversation_false_when_no_running_task():
    storage = FakeConversationStorage()
    orchestrator = ConversationOrchestrator(pool=FakeGatedPool(), storage=storage)

    assert await orchestrator.continue_conversation(1, additional_rounds=2) is False


async def test_continue_conversation_false_when_inactive():
    storage = FakeConversationStorage()
    storage.active = False
    orchestrator = ConversationOrchestrator(pool=FakeGatedPool(), storage=storage)
    orchestrator._active_conversations[1] = asyncio.create_task(asyncio.sleep(60))

    try:
        assert await orchestrator.continue_conversation(1, additional_rounds=2) is False
    finally:
        orchestrator._active_conversations[1].cancel()
