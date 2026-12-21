"""Regression tests for multi-LLM conversation orchestration (issue #97 logs).

Covers the Anthropic "assistant message prefill" failure: newer Claude models
reject any request whose message history ends with an assistant turn, so the
orchestrator must flatten personality responses into user-role transcript
lines instead of assistant-role messages.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import app.multi_llm_pool as multi_llm_pool_module
from app.multi_llm_pool import ConversationOrchestrator, MultiLLMPool, PersonalityConfig


def make_personality(name: str) -> PersonalityConfig:
    return PersonalityConfig(id=1, name=name, system_prompt=f"You are {name}.")


def make_pool() -> MultiLLMPool:
    pool = object.__new__(MultiLLMPool)
    pool.settings = SimpleNamespace(context_compression_threshold=10)
    pool.storage = SimpleNamespace(get_conversation_state=AsyncMock(return_value=None))
    pool.pool_size = 2
    pool._semaphore = asyncio.Semaphore(2)
    return pool


@pytest.fixture(autouse=True)
def no_delays(monkeypatch):
    monkeypatch.setattr(multi_llm_pool_module.random, "uniform", lambda a, b: 0.0)


@pytest.mark.asyncio
async def test_round_history_never_ends_with_assistant_message():
    """Within a round, the second personality must not receive a history
    ending in an assistant message (Anthropic rejects that as prefill)."""
    pool = make_pool()
    seen_histories: list[list[dict]] = []

    async def fake_get_response(personality, messages, **kwargs):
        seen_histories.append([dict(m) for m in messages])
        return f"reply from {personality.name}"

    pool.get_response = fake_get_response

    await pool.orchestrate_conversation_round(
        channel_id=123,
        personalities=[make_personality("Claude"), make_personality("Einstein")],
        messages=[{"role": "user", "content": "leland: hello Claude and Einstein"}],
        user_id=42,
        username="leland",
        channel_name="multi-bot",
    )

    assert len(seen_histories) == 2
    second_history = seen_histories[1]
    assert second_history[-1]["role"] == "user", (
        "History sent to the second personality ends with an assistant message; "
        "Claude models reject this with 'assistant message prefill' (issue #97 logs)"
    )
    # Attribution must survive the role flattening
    assert "Claude: reply from Claude" in second_history[-1]["content"]


@pytest.mark.asyncio
async def test_cross_round_history_never_ends_with_assistant_message():
    """Round N+1 must not open with a history ending in an assistant message.

    Reproduces the production failure: single 'Claude' personality, round 1
    succeeds, rounds 2-3 got 400 'assistant message prefill'.
    """
    orchestrator = object.__new__(ConversationOrchestrator)
    orchestrator.storage = SimpleNamespace(
        get_conversation_state=AsyncMock(return_value={"active": True}),
        update_conversation_round=AsyncMock(),
        stop_multi_llm_conversation=AsyncMock(),
    )
    orchestrator._message_queues = {}
    orchestrator._extra_rounds = {}
    orchestrator._active_conversations = {}
    orchestrator._finishing = {}
    orchestrator._channel_locks = {}
    round_histories: list[list[dict]] = []

    async def fake_round(channel_id, personalities, messages, **kwargs):
        round_histories.append([dict(m) for m in messages])
        return [(p.name, f"round reply from {p.name}") for p in personalities]

    orchestrator.pool = SimpleNamespace(orchestrate_conversation_round=fake_round)

    await orchestrator._conversation_loop(
        channel_id=123,
        personalities=[make_personality("Claude")],
        initial_message="hello Claude",
        user_id=42,
        username="leland",
        channel_name="multi-bot",
        max_rounds=2,
        compression_threshold=10,
        on_response=None,
    )

    assert len(round_histories) == 2
    second_round_history = round_histories[1]
    assert second_round_history[-1]["role"] == "user", (
        "Round 2 opens with a trailing assistant message; Claude rejects it "
        "with 'assistant message prefill' (issue #97 logs)"
    )
    assert "Claude: round reply from Claude" in second_round_history[-1]["content"]



@pytest.mark.asyncio
async def test_interjection_marks_reach_the_loop_that_reads_them():
    """Ops #169: a member whose session read a private repository interjects;
    the loop that reads the interjection into a round adds its marks to the
    starter session's set, which the stored replies use."""
    storage = SimpleNamespace(
        add_user_to_conversation=AsyncMock(),
        get_conversation_state=AsyncMock(return_value={"active": True}),
        update_conversation_round=AsyncMock(),
        stop_multi_llm_conversation=AsyncMock(),
    )
    orchestrator = ConversationOrchestrator(pool=SimpleNamespace(), storage=storage)
    orchestrator._message_queues[7] = asyncio.Queue()
    starter_marks: set = set()
    mark = (5, 99, "full")
    assert await orchestrator.queue_user_message(7, 2, "alice", "quoting my answer",
                                                 marks={mark})
    assert await orchestrator.queue_user_message(7, 3, "carol", "hi", marks=set())
    # Accepted but not yet read: the starter's set is untouched.
    assert starter_marks == set()

    seen: list = []
    before_reply: list = []

    async def fake_round(channel_id, personalities, messages, on_response=None, **kwargs):
        # Not applied at dequeue (#91): only once a reply is stored.
        before_reply.append(set(starter_marks))
        await on_response(None, None)  # typing indicator: not a reply
        assert starter_marks == set()
        await on_response("Claude", "reply")
        seen.append(set(starter_marks))
        return [("Claude", "reply")]

    orchestrator.pool = SimpleNamespace(orchestrate_conversation_round=fake_round)
    await orchestrator._conversation_loop(
        channel_id=7, personalities=[make_personality("Claude")],
        initial_message="hello", user_id=1, username="bob", channel_name="c",
        max_rounds=1, compression_threshold=10, on_response=None, marks=starter_marks,
    )
    assert before_reply == [set()]
    assert seen == [{mark}]


@pytest.mark.asyncio
async def test_interjection_to_an_ended_conversation_is_refused():
    orchestrator = None

    async def end_during_write(channel_id, user_id):
        orchestrator._message_queues.pop(channel_id, None)

    storage = SimpleNamespace(add_user_to_conversation=AsyncMock(side_effect=end_during_write))
    orchestrator = ConversationOrchestrator(pool=SimpleNamespace(), storage=storage)
    orchestrator._message_queues[7] = asyncio.Queue()
    assert not await orchestrator.queue_user_message(7, 2, "alice", "quote",
                                                     marks={(5, 99, "full")})


# ---------------------------------------------------------------------------
# #91: one conversation instance per channel; marks applied at reply
# ---------------------------------------------------------------------------

class _ConvStorage:
    """Just enough conversation state for start/stop/queue."""

    def __init__(self):
        self.active = False
        self.stops = 0
        self.participants = []
        self.load_gate = None

    async def get_conversation_settings(self, channel_id):
        return {"max_rounds": 1, "compression_threshold": 10}

    async def get_personality_by_name(self, name, guild_id=None):
        if self.load_gate is not None:
            gate, self.load_gate = self.load_gate, None
            await gate.wait()
        return (1, name, "", "", None, 0.7, "none", 0, 0, None, None)

    async def start_multi_llm_conversation(self, **kwargs):
        self.active = True

    async def stop_multi_llm_conversation(self, channel_id):
        self.active = False
        self.stops += 1

    async def get_conversation_state(self, channel_id):
        return {"active": self.active}

    async def update_conversation_round(self, channel_id):
        pass

    async def add_user_to_conversation(self, channel_id, user_id):
        self.participants.append(user_id)


class _HeldPool:
    """A round that waits until released, recording what it was given."""

    def __init__(self):
        self.release = asyncio.Event()
        self.rounds: list[list[str]] = []

    async def orchestrate_conversation_round(self, channel_id, personalities, messages, on_response=None, **kwargs):
        self.rounds.append([m["content"] for m in messages])
        await self.release.wait()
        await on_response(personalities[0].name, "reply")
        return [(personalities[0].name, "reply")]


async def _start(orch, initial="hi", **kwargs):
    await orch.start_conversation(
        channel_id=7, mentioned_personalities=["Claude"], initial_message=initial,
        user_id=1, username="bob", channel_name="c", **kwargs,
    )


@pytest.mark.asyncio
async def test_overlapping_starts_leave_one_conversation():
    storage = _ConvStorage()
    pool = _HeldPool()
    orch = ConversationOrchestrator(pool=pool, storage=storage)
    gate = storage.load_gate = asyncio.Event()
    first = asyncio.create_task(_start(orch, "first"))
    await asyncio.sleep(0)  # first is stalled loading personalities
    second = asyncio.create_task(_start(orch, "second"))
    await asyncio.sleep(0)
    gate.set()
    await asyncio.gather(first, second)
    await asyncio.sleep(0)
    # The second start replaced the first; only one loop is registered
    # and it is running the second conversation.
    task = orch._active_conversations[7]
    assert not task.done()
    assert [r[0] for r in pool.rounds][-1] == "bob: second"
    pool.release.set()
    await task
    assert 7 not in orch._active_conversations
    assert 7 not in orch._message_queues


@pytest.mark.asyncio
async def test_an_old_loop_leaves_the_replacement_alone():
    storage = SimpleNamespace(
        get_conversation_state=AsyncMock(return_value={"active": True}),
        update_conversation_round=AsyncMock(),
        stop_multi_llm_conversation=AsyncMock(),
    )
    pool = _HeldPool()
    orch = ConversationOrchestrator(pool=pool, storage=storage)
    old_queue: asyncio.Queue = asyncio.Queue()
    orch._message_queues[7] = old_queue
    old = asyncio.create_task(orch._conversation_loop(
        channel_id=7, personalities=[make_personality("Claude")],
        initial_message="hello", user_id=1, username="bob", channel_name="c",
        max_rounds=2, compression_threshold=10, on_response=None, queue=old_queue,
    ))
    await asyncio.sleep(0)
    # A newer conversation takes the channel while the old round runs.
    new_queue: asyncio.Queue = asyncio.Queue()
    new_task = asyncio.create_task(asyncio.sleep(60))
    orch._message_queues[7] = new_queue
    orch._active_conversations[7] = new_task
    await new_queue.put({"username": "carol", "content": "for the new one", "marks": None})
    pool.release.set()
    await old
    try:
        assert orch._message_queues[7] is new_queue
        assert orch._active_conversations[7] is new_task
        assert new_queue.qsize() == 1  # not drained by the old loop
        storage.stop_multi_llm_conversation.assert_not_awaited()
        assert len(pool.rounds) == 1  # the old loop stopped after its round
    finally:
        new_task.cancel()


@pytest.mark.asyncio
async def test_interjection_refused_when_its_conversation_was_replaced():
    orch = None

    async def replace_during_write(channel_id, user_id):
        orch._message_queues[channel_id] = asyncio.Queue()

    storage = SimpleNamespace(add_user_to_conversation=AsyncMock(side_effect=replace_during_write))
    orch = ConversationOrchestrator(pool=SimpleNamespace(), storage=storage)
    orch._message_queues[7] = asyncio.Queue()
    assert not await orch.queue_user_message(7, 2, "alice", "quote", marks={(5, 99, "full")})
    assert orch._message_queues[7].empty()


@pytest.mark.asyncio
async def test_marks_dropped_when_stopped_before_any_reply():
    storage = _ConvStorage()
    pool = _HeldPool()
    orch = ConversationOrchestrator(pool=pool, storage=storage)
    starter: set = set()
    await _start(orch, marks=starter)
    await asyncio.sleep(0)
    # Interject while round 1 runs; round 1 ends with max_rounds=1, so the
    # interjection waits for the closing round, which we stop.
    assert await orch.queue_user_message(7, 2, "alice", "quote", marks={(5, 99, "full")})
    pool.release.clear()
    await orch.stop_conversation(7)
    assert starter == set()


@pytest.mark.asyncio
async def test_late_interjection_gets_a_closing_round():
    storage = _ConvStorage()
    pool = _HeldPool()
    orch = ConversationOrchestrator(pool=pool, storage=storage)
    starter: set = set()
    replies: list = []

    async def on_response(name, text):
        if name not in (None, "_system_notice"):
            replies.append(set(starter))

    await _start(orch, marks=starter, on_response=on_response)
    task = orch._active_conversations[7]
    await asyncio.sleep(0)
    # Arrives during the last (only) round.
    assert await orch.queue_user_message(7, 2, "alice", "late", marks={(5, 99, "full")})
    pool.release.set()
    await task
    assert len(pool.rounds) == 2
    assert "alice: late" in pool.rounds[1]
    # The closing round's reply read the interjection, so it has its marks.
    assert replies == [set(), {(5, 99, "full")}]
    assert storage.stops == 2  # the start's own clean-up, then the natural end


@pytest.mark.asyncio
async def test_interjection_waiting_for_the_lock_never_joins_a_replacement():
    """PR 99 review: the target queue is taken before waiting for the lock."""
    storage = SimpleNamespace(add_user_to_conversation=AsyncMock())
    orch = ConversationOrchestrator(pool=SimpleNamespace(), storage=storage)
    orch._message_queues[7] = asyncio.Queue()
    async with orch._lock(7):
        pending = asyncio.ensure_future(orch.queue_user_message(7, 2, "alice", "hi"))
        await asyncio.sleep(0)
        orch._message_queues[7] = replacement = asyncio.Queue()
    assert await pending is False
    assert replacement.empty()
    storage.add_user_to_conversation.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_starters_stop_never_cancels_someone_elses_conversation():
    """PR 99 review: a non-moderator's stop is checked under the lock."""
    storage = SimpleNamespace(
        get_conversation_state=AsyncMock(return_value={"active": True, "started_by": 3}),
        stop_multi_llm_conversation=AsyncMock(),
    )
    orch = ConversationOrchestrator(pool=SimpleNamespace(), storage=storage)
    orch._message_queues[7] = asyncio.Queue()
    assert await orch.stop_conversation(7, started_by=2) is False
    assert 7 in orch._message_queues
    storage.stop_multi_llm_conversation.assert_not_awaited()
    assert await orch.stop_conversation(7, started_by=3) is True
    assert 7 not in orch._message_queues
