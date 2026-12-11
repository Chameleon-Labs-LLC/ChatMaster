"""Shared group context for channel lanes (issue #59).

The group-context block must hold only what the current user's lane history
lacks: other people's messages and the bot's replies to them. The user's own
turns (including the message being answered) and the bot's replies to that
user are already sent as chat history, so repeating them would bring back the
duplicate-turn bug fixed in PR #106.
"""

import asyncio
import time
from types import SimpleNamespace

import pytest

from app.conversation_router import ConversationKey
from app.discord_client import BBSBot, _ChannelContext
from app.group_context import (
    ENTRY_MAX_CHARS,
    append_entry,
    BLOCK_END,
    BLOCK_START,
    SYSTEM_NOTE,
    build_group_context_text,
    mark_in_lane,
    prepend_to_user_content,
    others_entries,
)
from app.storage import Storage

LELAND, RICK, BOT = 1, 2, 99


def _buffer():
    msgs: list[dict] = []
    # Every human message here was addressed to the bot, so it is in its
    # author's lane history (in_lane=True).
    for uid, name, text, reply_to in [
        (LELAND, "Leland", "Should we sign the NDA with AI-Tester?", None),
        (BOT, "ChatMaster", "Here is what the NDA covers...", LELAND),
        (RICK, "Rick", "I read it, clause 4 worries me", None),
        (BOT, "ChatMaster", "Clause 4 is the non-compete.", RICK),
        (LELAND, "Leland", "What did Rick say about it?", None),  # current message
    ]:
        msgs = append_entry(msgs, user_id=uid, username=name, content=text,
                            timestamp=0.0, buffer_size=30, reply_to_user_id=reply_to,
                            in_lane=reply_to is None)
    return msgs


def test_own_turns_and_replies_to_self_are_left_out():
    kept = others_entries(_buffer(), LELAND)
    assert [m["content"] for m in kept] == [
        "I read it, clause 4 worries me",
        "Clause 4 is the non-compete.",
    ]


def test_current_message_never_appears_in_group_context():
    text = build_group_context_text(_buffer(), LELAND, "Leland")
    assert "What did Rick say about it?" not in text
    assert "Should we sign the NDA" not in text
    assert "Here is what the NDA covers" not in text


def test_other_people_and_bot_replies_to_them_are_attributed():
    text = build_group_context_text(_buffer(), LELAND, "Leland")
    assert "[Rick]: I read it, clause 4 worries me" in text
    assert "[ChatMaster → Rick]: Clause 4 is the non-compete." in text
    assert text.startswith(BLOCK_START) and text.endswith(BLOCK_END)


def test_other_users_view_mirrors_it():
    text = build_group_context_text(_buffer(), RICK, "Rick")
    assert "[Leland]: What did Rick say about it?" in text
    assert "[ChatMaster → Leland]: Here is what the NDA covers..." in text
    assert "clause 4 worries me" not in text


def test_own_chat_the_bot_never_took_stays_in_context():
    # Leland and Rick talk to each other first; only then does Leland ask the
    # bot. Leland's earlier line never reached his lane history, so the bot
    # must still see it alongside Rick's.
    msgs = []
    msgs = append_entry(msgs, user_id=LELAND, username="Leland", content="I think clause 4 is fine",
                        timestamp=0, buffer_size=30)
    msgs = append_entry(msgs, user_id=RICK, username="Rick", content="I disagree, it's too broad",
                        timestamp=0, buffer_size=30)
    current = None
    msgs = append_entry(msgs, user_id=LELAND, username="Leland", content="Bot, who is right?",
                        timestamp=0, buffer_size=30)
    current = msgs[-1]
    mark_in_lane(current)  # on_message does this when it adds the turn to lane history

    text = build_group_context_text(msgs, LELAND, "Leland")
    assert "[Leland]: I think clause 4 is fine" in text
    assert "[Rick]: I disagree, it's too broad" in text
    assert "Bot, who is right?" not in text
    assert text.startswith(BLOCK_START) and text.endswith(BLOCK_END)


def test_only_own_unanswered_chat_is_not_a_group():
    msgs = []
    msgs = append_entry(msgs, user_id=LELAND, username="Leland", content="talking to myself",
                        timestamp=0, buffer_size=30)
    assert build_group_context_text(msgs, LELAND) == ""


def test_one_person_alone_gets_no_block():
    msgs = []
    msgs = append_entry(msgs, user_id=LELAND, username="Leland", content="hi", timestamp=0,
                        buffer_size=30, in_lane=True)
    msgs = append_entry(msgs, user_id=BOT, username="ChatMaster", content="hello", timestamp=0,
                        buffer_size=30, reply_to_user_id=LELAND)
    assert build_group_context_text(msgs, LELAND) == ""


def test_buffer_trims_and_truncates():
    msgs = []
    for i in range(5):
        msgs = append_entry(msgs, user_id=RICK, username="Rick", content="x" * 1000 + str(i),
                            timestamp=0, buffer_size=3)
    assert len(msgs) == 3
    assert all(len(m["content"]) == ENTRY_MAX_CHARS for m in msgs)


def test_block_is_capped_keeping_newest():
    msgs = []
    for i in range(40):
        msgs = append_entry(msgs, user_id=RICK, username="Rick", content=f"msg{i:02d} " + "y" * 200,
                            timestamp=0, buffer_size=100)
    text = build_group_context_text(msgs, LELAND, max_chars=1000)
    assert len(text) <= 1000  # markers count against the budget
    assert "msg39" in text
    assert "msg00" not in text
    # A budget too small for the markers plus one line yields no block at all
    assert build_group_context_text(msgs, LELAND, max_chars=len(BLOCK_START) + 5) == ""


def test_reply_keeps_recipient_after_their_message_leaves_the_buffer():
    msgs = []
    msgs = append_entry(msgs, user_id=RICK, username="Rick", content="question", timestamp=0, buffer_size=3)
    msgs = append_entry(msgs, user_id=BOT, username="ChatMaster", content="answer", timestamp=0,
                        buffer_size=3, reply_to_user_id=RICK, reply_to_username="Rick")
    msgs = append_entry(msgs, user_id=3, username="Bob", content="hi all", timestamp=0, buffer_size=3)
    msgs = append_entry(msgs, user_id=LELAND, username="Leland", content="now", timestamp=0,
                        buffer_size=3, in_lane=True)
    assert all(m["user_id"] != RICK for m in msgs)  # Rick's message was trimmed
    assert "[ChatMaster → Rick]: answer" in build_group_context_text(msgs, LELAND)


def test_block_rides_in_the_user_turn_not_the_system_prompt():
    block = build_group_context_text(_buffer(), LELAND)
    # The system note is fixed text: no participant content can reach it
    assert "clause 4" not in SYSTEM_NOTE
    assert prepend_to_user_content("What did Rick say?", block) == f"{block}\n\nWhat did Rick say?"
    parts = [{"type": "image_url", "image_url": {"url": "x"}}]
    out = prepend_to_user_content(parts, block)
    assert out[0] == {"type": "text", "text": block} and out[1:] == parts
    assert prepend_to_user_content("hi", "") == "hi"


# ── Bot wiring ────────────────────────────────────────────────────────────

def _bot(enabled_globally=False, channel_on=False):
    async def is_on(guild_id, channel_id):
        return channel_on

    bot = SimpleNamespace(
        cfg=SimpleNamespace(llm=SimpleNamespace(group_context_enabled=enabled_globally,
                                                group_context_timeout_minutes=20)),
        storage=SimpleNamespace(is_group_context_channel=is_on),
        _channel_contexts={},
    )
    return bot


def _msg(guild=True):
    return SimpleNamespace(guild=SimpleNamespace(id=10) if guild else None, channel=SimpleNamespace(id=20))


@pytest.mark.parametrize("glob,chan,expected", [(False, False, False), (False, True, True), (True, False, True)])
async def test_active_for_channel_lane(glob, chan, expected):
    key = ConversationKey(guild_id=10, channel_id=20, thread_id=None, user_id=LELAND)
    assert await BBSBot._group_context_active(_bot(glob, chan), _msg(), key) is expected


async def test_never_active_in_threads_or_dms():
    thread_key = ConversationKey(guild_id=10, channel_id=20, thread_id=30, user_id=0)
    assert await BBSBot._group_context_active(_bot(True, True), _msg(), thread_key) is False
    dm_key = ConversationKey(guild_id=0, channel_id=20, thread_id=None, user_id=LELAND)
    assert await BBSBot._group_context_active(_bot(True, True), _msg(guild=False), dm_key) is False


def test_build_group_context_uses_filtered_buffer_and_timeout():
    bot = _bot()
    ctx = _ChannelContext(messages=_buffer())
    bot._channel_contexts[20] = ctx
    text = BBSBot._build_group_context(bot, 20, LELAND, "Leland")
    assert "[Rick]" in text and "What did Rick say" not in text

    ctx.last_active = time.monotonic() - 21 * 60
    assert BBSBot._build_group_context(bot, 20, LELAND, "Leland") == ""
    assert ctx.messages == []


# ── Storage: per-channel opt-in, guild-scoped ─────────────────────────────

@pytest.fixture
async def store(tmp_path):
    s = Storage(str(tmp_path / "t.sqlite3"))
    await s.init()
    return s


async def test_channel_toggle_round_trip_and_guild_isolation(store):
    assert await store.is_group_context_channel(1, 100) is False
    assert await store.set_group_context_channel(1, 100, True) is True
    assert await store.set_group_context_channel(1, 100, True) is False  # already on
    assert await store.set_group_context_channel(1, 101, True) is True
    assert await store.list_group_context_channels(1) == [100, 101]
    # Another guild never sees guild 1's channels
    assert await store.is_group_context_channel(2, 100) is False

    assert await store.set_group_context_channel(1, 100, False) is True
    assert await store.list_group_context_channels(1) == [101]
    assert await store.set_group_context_channel(1, 101, False) is True
    assert await store.get_setting(1, "group_context_channels") is None


async def test_concurrent_toggles_do_not_lose_each_others_change(store):
    # Channel A on; one moderator turns A off while another turns B on.
    await store.set_group_context_channel(1, 100, True)
    await asyncio.gather(
        store.set_group_context_channel(1, 100, False),
        store.set_group_context_channel(1, 200, True),
    )
    assert await store.list_group_context_channels(1) == [200]
