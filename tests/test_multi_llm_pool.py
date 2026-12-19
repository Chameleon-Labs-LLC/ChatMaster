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
    orchestrator._conversation_marks = {}
    orchestrator._active_conversations = {}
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
async def test_interjection_marks_reach_the_starter_session_set():
    """Ops #169: a member whose session read a private repository interjects;
    the conversation's stored replies (which use the starter session's mark
    set) must carry those marks."""
    storage = SimpleNamespace(add_user_to_conversation=AsyncMock(),
                              stop_multi_llm_conversation=AsyncMock())
    orchestrator = ConversationOrchestrator(pool=SimpleNamespace(), storage=storage)
    starter_marks: set = set()
    orchestrator._message_queues[7] = asyncio.Queue()
    orchestrator._conversation_marks[7] = starter_marks

    mark = (5, 99, "full")
    assert await orchestrator.queue_user_message(7, 2, "alice", "quoting my answer",
                                                 marks={mark})
    assert starter_marks == {mark}
    # An unmarked interjection adds nothing.
    assert await orchestrator.queue_user_message(7, 3, "carol", "hi", marks=set())
    assert starter_marks == {mark}

    await orchestrator.stop_conversation(7)
    assert 7 not in orchestrator._conversation_marks


@pytest.mark.asyncio
async def test_interjection_marks_follow_a_replaced_conversation():
    """If the conversation is replaced while the participant write is
    pending, the marks go to the replacement that receives the message, and
    an ended conversation takes neither."""
    old_marks: set = set()
    new_marks: set = set()
    orchestrator = None

    async def replace_during_write(channel_id, user_id):
        orchestrator._message_queues[channel_id] = asyncio.Queue()
        orchestrator._conversation_marks[channel_id] = new_marks

    storage = SimpleNamespace(add_user_to_conversation=AsyncMock(side_effect=replace_during_write))
    orchestrator = ConversationOrchestrator(pool=SimpleNamespace(), storage=storage)
    orchestrator._message_queues[7] = asyncio.Queue()
    orchestrator._conversation_marks[7] = old_marks
    mark = (5, 99, "full")
    assert await orchestrator.queue_user_message(7, 2, "alice", "quote", marks={mark})
    assert new_marks == {mark} and old_marks == set()
    assert orchestrator._message_queues[7].qsize() == 1

    async def end_during_write(channel_id, user_id):
        orchestrator._message_queues.pop(channel_id, None)
        orchestrator._conversation_marks.pop(channel_id, None)

    storage.add_user_to_conversation = AsyncMock(side_effect=end_during_write)
    assert not await orchestrator.queue_user_message(7, 2, "alice", "quote", marks={mark})
    assert 7 not in orchestrator._conversation_marks
