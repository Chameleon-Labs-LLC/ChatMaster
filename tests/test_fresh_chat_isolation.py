"""Tests for fresh-chat isolation: per-instance conversation IDs, configured
session timeouts, stale runtime-state rejection, disabled live-history fallback
for normal chat, and session-bounded attachment recall."""
from __future__ import annotations

import json
import time
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.attachment_memory import (
    find_recent_attachments,
    get_conversation_started_at,
    get_referenced_attachments,
)
from app.conversation_router import ConversationKey
from app.discord_client import BBSBot, _Session


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

class FakeChannel:
    def __init__(self, messages, channel_id: int = 123):
        self._messages = messages  # newest first, like discord.py history
        self.id = channel_id

    def history(self, limit=None, before=None):
        messages = self._messages if limit is None else self._messages[:limit]

        async def gen():
            for m in messages:
                yield m

        return gen()


def make_msg(author_id: int, created_at: datetime, filenames=(), message_id: int = 1):
    attachments = [
        SimpleNamespace(
            url=f"https://cdn.example/{name}",
            filename=name,
            content_type="image/png",
            size=100,
        )
        for name in filenames
    ]
    return SimpleNamespace(
        id=message_id,
        author=SimpleNamespace(id=author_id),
        created_at=created_at,
        attachments=attachments,
    )


NOW = datetime.now(timezone.utc)


# ---------------------------------------------------------------------------
# P1-1: per-instance conversation IDs
# ---------------------------------------------------------------------------

def test_session_instance_ids_are_unique():
    a = _Session(channel_id=1)
    b = _Session(channel_id=1)
    assert a.instance_id != b.instance_id


def test_conversation_instance_id_separates_route_from_instance():
    key = ConversationKey(guild_id=1, channel_id=2, thread_id=None, user_id=3)
    route_id = key.to_db_string()
    s1 = _Session(channel_id=2)
    s2 = _Session(channel_id=2)
    cid1 = s1.conversation_instance_id(route_id)
    cid2 = s2.conversation_instance_id(route_id)
    assert cid1.startswith(f"{route_id}#")
    assert cid1 != cid2


def test_session_tracks_wall_clock_times():
    before = time.time()
    s = _Session(channel_id=1)
    after = time.time()
    assert before <= s.started_at <= after
    assert before <= s.last_active_at <= after


# ---------------------------------------------------------------------------
# P1-1: configured session timeout
# ---------------------------------------------------------------------------

def test_session_timeout_uses_configured_minutes():
    fake = SimpleNamespace(cfg=SimpleNamespace(llm=SimpleNamespace(session_timeout_minutes=5)))
    assert BBSBot._session_timeout_seconds(fake) == 300


def test_session_timeout_defaults_when_llm_config_missing():
    fake = SimpleNamespace(cfg=SimpleNamespace(llm=None))
    assert BBSBot._session_timeout_seconds(fake) == 30 * 60


# ---------------------------------------------------------------------------
# P1-1: stale runtime-state restores are rejected
# ---------------------------------------------------------------------------

def _restore_fake(blob: str):
    fake = SimpleNamespace()
    fake._sessions = {}
    fake._reaction_profiles = {}
    fake._session_timeout_seconds = lambda: 1800
    fake.storage = SimpleNamespace(
        get_runtime_kv=AsyncMock(return_value=blob),
        del_runtime_kv=AsyncMock(),
    )
    return fake


async def test_restore_skips_stale_sessions_and_keeps_fresh_ones():
    now = time.time()
    blob = json.dumps({
        "saved_at": now,
        "sessions": [
            {
                "guild_id": 1, "channel_id": 2, "thread_id": None, "user_id": 3,
                "session_channel_id": 2, "instance_id": "abc123",
                "started_at": now - 60, "last_active_at": now - 10,
                "history": [{"role": "user", "content": "hi"}],
            },
            {
                "guild_id": 1, "channel_id": 2, "thread_id": None, "user_id": 4,
                "session_channel_id": 2, "instance_id": "stale99",
                "started_at": now - 9000, "last_active_at": now - 7200,
                "history": [{"role": "user", "content": "old"}],
            },
        ],
        "reactions": {},
    })
    fake = _restore_fake(blob)
    await BBSBot._restore_runtime_state(fake)

    fresh_key = ConversationKey(guild_id=1, channel_id=2, thread_id=None, user_id=3)
    stale_key = ConversationKey(guild_id=1, channel_id=2, thread_id=None, user_id=4)
    assert fresh_key in fake._sessions
    assert stale_key not in fake._sessions
    restored = fake._sessions[fresh_key]
    assert restored.instance_id == "abc123"
    assert restored.history == [{"role": "user", "content": "hi"}]


async def test_restore_rejects_sessions_without_age_information():
    blob = json.dumps({
        "sessions": [
            {
                "guild_id": 1, "channel_id": 2, "thread_id": None, "user_id": 3,
                "session_channel_id": 2,
                "history": [{"role": "user", "content": "hi"}],
            },
        ],
        "reactions": {},
    })
    fake = _restore_fake(blob)
    await BBSBot._restore_runtime_state(fake)
    assert fake._sessions == {}


# ---------------------------------------------------------------------------
# P1-1: live channel-history fallback disabled for normal chat
# ---------------------------------------------------------------------------

def _builder_fake(db_messages):
    class ExplodingChannel:
        id = 123

        def history(self, *args, **kwargs):
            raise AssertionError("live channel history must not be fetched")

    fake = SimpleNamespace()
    fake.storage = SimpleNamespace(
        get_llm_messages_for_channel=AsyncMock(return_value=db_messages)
    )
    fake.cfg = SimpleNamespace(llm=SimpleNamespace(channel_history_fetch_limit=150))
    fake.user = SimpleNamespace(id=999)
    return fake, ExplodingChannel()


async def test_build_conversation_without_fallback_returns_empty_for_new_track():
    fake, channel = _builder_fake(db_messages=[])
    current = SimpleNamespace(
        guild=SimpleNamespace(id=1),
        channel=SimpleNamespace(id=123),
    )
    result = await BBSBot._build_conversation_from_channel(
        fake,
        channel=channel,
        current_message=current,
        model_name="gpt-4o",
        conversation_id="1:123:0:3#abc",
    )
    assert result == []


async def test_build_conversation_uses_db_track_when_present():
    fake, channel = _builder_fake(
        db_messages=[("2026-07-11T00:00:01Z", "assistant", "hello"),
                     ("2026-07-11T00:00:00Z", "user", "hi")]
    )
    current = SimpleNamespace(
        guild=SimpleNamespace(id=1),
        channel=SimpleNamespace(id=123),
    )
    result = await BBSBot._build_conversation_from_channel(
        fake,
        channel=channel,
        current_message=current,
        model_name="gpt-4o",
        conversation_id="1:123:0:3#abc",
    )
    assert result == [
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": "hello"},
    ]


# ---------------------------------------------------------------------------
# P1-2: attachment recall respects the session-start cutoff
# ---------------------------------------------------------------------------

async def test_find_recent_attachments_stops_at_since_cutoff():
    cutoff = NOW - timedelta(minutes=5)
    channel = FakeChannel([
        make_msg(1, NOW, filenames=("new.png",), message_id=10),
        make_msg(1, NOW - timedelta(minutes=30), filenames=("old.png",), message_id=9),
    ])
    refs = await find_recent_attachments(channel, user_id=1, since=cutoff)
    assert [r.filename for r in refs] == ["new.png"]


async def test_find_recent_attachments_without_cutoff_keeps_old_behavior():
    channel = FakeChannel([
        make_msg(1, NOW, filenames=("new.png",), message_id=10),
        make_msg(1, NOW - timedelta(minutes=30), filenames=("old.png",), message_id=9),
    ])
    refs = await find_recent_attachments(channel, user_id=1)
    assert [r.filename for r in refs] == ["new.png", "old.png"]


async def test_referenced_attachments_exclude_previous_conversation():
    cutoff = NOW - timedelta(minutes=5)
    channel = FakeChannel([
        make_msg(1, NOW - timedelta(minutes=30), filenames=("old.png",), message_id=9),
    ])
    message = SimpleNamespace(
        content="edit that image",
        attachments=[],
        author=SimpleNamespace(id=1),
        channel=channel,
        guild=None,
    )
    refs, cross = await get_referenced_attachments(message, session_started_at=cutoff)
    assert refs == []
    assert cross is False


async def test_continuation_only_returns_requester_attachments():
    cutoff = NOW - timedelta(minutes=5)
    channel = FakeChannel([
        make_msg(2, NOW, filenames=("other-user.png",), message_id=11),
        make_msg(1, NOW - timedelta(minutes=1), filenames=("mine.png",), message_id=10),
    ])
    message = SimpleNamespace(
        content="yes",
        attachments=[],
        author=SimpleNamespace(id=1),
        channel=channel,
        guild=None,
    )
    refs, _ = await get_referenced_attachments(message, session_started_at=cutoff)
    assert [r.filename for r in refs] == ["mine.png"]
    assert all(r.author_id == 1 for r in refs)


async def test_get_conversation_started_at_uses_persisted_session():
    class FakeCursor:
        async def fetchone(self):
            return ("2026-07-11T10:00:00.000000Z",)

    class FakeDB:
        async def execute(self, sql, params):
            assert "llm_sessions" in sql
            assert params == ("1:2:0:3#abc",)
            return FakeCursor()

    @asynccontextmanager
    async def get_connection():
        yield FakeDB()

    storage = SimpleNamespace(get_connection=get_connection)
    started = await get_conversation_started_at(storage, "1:2:0:3#abc")
    assert started == datetime(2026, 7, 11, 10, 0, tzinfo=timezone.utc)


# ---------------------------------------------------------------------------
# Ops #172: an image posted just before the mention, and reply targets
# ---------------------------------------------------------------------------

def _ask(content, channel, author_id=1, reference=None):
    return SimpleNamespace(
        content=content,
        attachments=[],
        author=SimpleNamespace(id=author_id),
        channel=channel,
        guild=None,
        reference=reference,
    )


async def test_image_posted_just_before_the_mention_is_recalled():
    started = NOW
    channel = FakeChannel([
        make_msg(1, NOW - timedelta(seconds=30), filenames=("just-posted.png",), message_id=10),
    ])
    refs, _ = await get_referenced_attachments(
        _ask("describe the image", channel), session_started_at=started
    )
    assert [r.filename for r in refs] == ["just-posted.png"]


async def test_grace_window_stops_at_previous_conversation_end():
    started = NOW
    prev_end = NOW - timedelta(seconds=60)
    channel = FakeChannel([
        make_msg(1, NOW - timedelta(seconds=30), filenames=("after-end.png",), message_id=11),
        make_msg(1, NOW - timedelta(seconds=90), filenames=("old-chat.png",), message_id=10),
    ])
    refs, _ = await get_referenced_attachments(
        _ask("describe the image", channel),
        session_started_at=started,
        previous_conversation_ended_at=prev_end,
    )
    assert [r.filename for r in refs] == ["after-end.png"]


async def test_grace_window_excludes_other_members_images():
    channel = FakeChannel([
        make_msg(2, NOW - timedelta(seconds=20), filenames=("theirs.png",), message_id=11),
    ])
    refs, _ = await get_referenced_attachments(
        _ask("describe the image", channel), session_started_at=NOW
    )
    assert refs == []


def test_recall_cutoff_never_later_than_session_start():
    from app.attachment_memory import recall_cutoff

    cutoff = recall_cutoff(NOW, NOW + timedelta(minutes=5))
    assert cutoff == NOW
    assert recall_cutoff(None) is None
    assert recall_cutoff(NOW) == NOW - timedelta(seconds=600)


async def test_reply_to_own_image_recalls_it_however_old():
    old = make_msg(1, NOW - timedelta(days=3), filenames=("old.png",), message_id=77)
    channel = FakeChannel([])
    channel.fetch_message = AsyncMock(return_value=old)
    ref = SimpleNamespace(message_id=77, channel_id=channel.id, resolved=None)
    refs, cross = await get_referenced_attachments(
        _ask("what's this?", channel, reference=ref), session_started_at=NOW
    )
    assert [r.filename for r in refs] == ["old.png"]
    assert cross is False
    channel.fetch_message.assert_awaited_once_with(77)


async def test_reply_uses_resolved_message_without_a_fetch():
    target = make_msg(1, NOW - timedelta(hours=2), filenames=("resolved.png",), message_id=78)
    channel = FakeChannel([])
    channel.fetch_message = AsyncMock()
    ref = SimpleNamespace(message_id=78, channel_id=channel.id, resolved=target)
    refs, _ = await get_referenced_attachments(
        _ask("hmm", channel, reference=ref), session_started_at=NOW
    )
    assert [r.filename for r in refs] == ["resolved.png"]
    channel.fetch_message.assert_not_awaited()


async def test_reply_to_another_members_image_recalls_nothing():
    theirs = make_msg(2, NOW - timedelta(seconds=10), filenames=("theirs.png",), message_id=79)
    channel = FakeChannel([theirs])
    ref = SimpleNamespace(message_id=79, channel_id=channel.id, resolved=theirs)
    refs, _ = await get_referenced_attachments(
        _ask("describe the image", channel, reference=ref), session_started_at=NOW
    )
    assert refs == []


async def test_reply_target_that_cannot_be_fetched_recalls_nothing():
    channel = FakeChannel([
        make_msg(1, NOW - timedelta(seconds=5), filenames=("recent.png",), message_id=12),
    ])
    channel.fetch_message = AsyncMock(side_effect=Exception("NotFound"))
    ref = SimpleNamespace(message_id=99, channel_id=channel.id, resolved=None)
    refs, _ = await get_referenced_attachments(
        _ask("describe the image", channel, reference=ref), session_started_at=NOW
    )
    assert refs == []


async def test_reply_in_another_channel_is_ignored():
    target = make_msg(1, NOW, filenames=("elsewhere.png",), message_id=80)  # never used
    channel = FakeChannel([])
    ref = SimpleNamespace(message_id=80, channel_id=999, resolved=target)
    refs, _ = await get_referenced_attachments(
        _ask("hello there", channel, reference=ref), session_started_at=NOW
    )
    assert refs == []


@pytest.mark.parametrize("text", [
    "describe what I just posted",
    "what I uploaded earlier",
    "can you see my screenshot?",
    "look at the pic",
    "the screenshot I just sent",
])
def test_new_reference_phrasings(text):
    from app.attachment_memory import message_references_attachment

    assert message_references_attachment(text)


@pytest.mark.parametrize("text", [
    "what I said earlier was wrong",
    "my point is simple",
    "I just posted in general",
    "what I posted was a typo",
    "my upload speed is 10 Mbps",
    "the upload keeps failing",
    "rewrite what I sent to the client",
    "rewrite what I just sent to the client",
])
def test_ordinary_chat_is_not_an_attachment_reference(text):
    from app.attachment_memory import message_references_attachment

    assert not message_references_attachment(text)


async def test_last_route_activity_before_scopes_to_route_and_server(tmp_path):
    from app.storage import Storage

    st = Storage(str(tmp_path / "t.db"))
    await st.init()
    route = "1:2:0:3"
    async with st.get_connection() as db:
        rows = [
            ("1", f"{route}#old", "2026-12-01T10:00:00.000000Z"),
            ("1", f"{route}#cur", "2026-12-01T12:00:00.000000Z"),
            ("1", "1:2:0:30#x", "2026-12-01T13:00:00.000000Z"),  # another route
            ("9", f"{route}#y", "2026-12-01T14:00:00.000000Z"),  # another server
        ]
        for scope, conv, at in rows:
            await db.execute(
                "INSERT INTO llm_messages(scope_id, channel_id, user_id, conversation_id, role, content, created_at) "
                "VALUES (?, '2', '3', ?, 'user', 'hi', ?)",
                (scope, conv, at),
            )
        await db.execute(
            "INSERT INTO llm_sessions(scope_id, channel_id, user_id, conversation_id, started_at, ended_at) "
            "VALUES ('1', '2', '3', ?, '2026-12-01T09:00:00.000000Z', '2026-12-01T11:00:00.000000Z')",
            (f"{route}#old",),
        )
        await db.commit()
    try:
        got = await st.last_route_activity_before(1, route, f"{route}#cur")
        assert got == "2026-12-01T11:00:00.000000Z"
        assert await st.last_route_activity_before(1, "5:5:0:5", "5:5:0:5#z") is None
    finally:
        await st.close_all_connections(checkpoint=False)


def test_reset_and_new_session_carry_the_previous_end():
    bot = object.__new__(BBSBot)
    key = ConversationKey(guild_id=1, channel_id=2, thread_id=None, user_id=3)
    bot._mark_route_ended(key)
    s = _Session(channel_id=2)
    bot._note_previous_conversation_end(key, s)
    assert s.prev_session_end_known is True
    assert s.prev_session_ended_at is not None
    assert key not in bot._route_ended_at


async def test_thread_on_address_searches_the_channel_the_user_posted_in():
    parent = FakeChannel([
        make_msg(1, NOW - timedelta(seconds=20), filenames=("posted.png",), message_id=13),
    ], channel_id=123)
    thread = FakeChannel([], channel_id=456)
    original = _ask("describe the image", parent)
    proxy = SimpleNamespace(
        _original=original, channel=thread, content=original.content,
        attachments=[], author=original.author, guild=None, reference=None,
    )
    refs, _ = await get_referenced_attachments(proxy, session_started_at=NOW)
    assert [r.filename for r in refs] == ["posted.png"]


async def test_thread_on_address_reply_target_uses_the_original_channel():
    target = make_msg(1, NOW - timedelta(days=1), filenames=("old.png",), message_id=81)
    parent = FakeChannel([], channel_id=123)
    thread = FakeChannel([], channel_id=456)
    ref = SimpleNamespace(message_id=81, channel_id=123, resolved=target)
    original = _ask("what is this", parent, reference=ref)
    proxy = SimpleNamespace(
        _original=original, channel=thread, content=original.content,
        attachments=[], author=original.author, guild=None, reference=ref,
    )
    refs, _ = await get_referenced_attachments(proxy, session_started_at=NOW)
    assert [r.filename for r in refs] == ["old.png"]


def _end_bot(lookup):
    bot = object.__new__(BBSBot)
    bot.storage = SimpleNamespace(last_route_activity_before=lookup)
    return bot


_KEY = ConversationKey(guild_id=1, channel_id=2, thread_id=None, user_id=3)


async def test_previous_end_lookup_runs_once_per_session():
    lookup = AsyncMock(return_value="2026-12-01T11:00:00.000000Z")
    bot = _end_bot(lookup)
    s = _Session(channel_id=2)
    first = await bot._previous_conversation_end(_KEY, s, 1, "1:2:0:3#cur")
    second = await bot._previous_conversation_end(_KEY, s, 1, "1:2:0:3#cur")
    assert first == second == datetime(2026, 12, 1, 11, 0, tzinfo=timezone.utc)
    lookup.assert_awaited_once()


async def test_previous_end_none_means_full_grace_window():
    bot = _end_bot(AsyncMock(return_value=None))
    s = _Session(channel_id=2)
    assert await bot._previous_conversation_end(_KEY, s, 1, "c") is None


@pytest.mark.parametrize("lookup", [
    AsyncMock(side_effect=RuntimeError("db down")),
    AsyncMock(return_value="not a time"),
])
async def test_previous_end_fails_closed(lookup):
    bot = _end_bot(lookup)
    s = _Session(channel_id=2)
    ended = await bot._previous_conversation_end(_KEY, s, 1, "c")
    assert ended == datetime.fromtimestamp(s.started_at, tz=timezone.utc)


async def test_previous_end_prefers_an_end_seen_in_memory():
    lookup = AsyncMock(return_value=None)
    bot = _end_bot(lookup)
    bot._mark_route_ended(_KEY)
    s = _Session(channel_id=2)  # created on a path that did not take it
    ended = await bot._previous_conversation_end(_KEY, s, 1, "c")
    assert ended is not None
    lookup.assert_not_awaited()


async def test_reply_to_another_members_image_does_not_fall_back_to_own_file():
    theirs = make_msg(2, NOW - timedelta(seconds=10), filenames=("theirs.png",), message_id=82)
    mine = make_msg(1, NOW - timedelta(seconds=20), filenames=("mine.png",), message_id=83)
    channel = FakeChannel([theirs, mine])
    ref = SimpleNamespace(message_id=82, channel_id=channel.id, resolved=theirs)
    refs, _ = await get_referenced_attachments(
        _ask("describe the image", channel, reference=ref), session_started_at=NOW
    )
    assert refs == []


async def test_cross_channel_reply_does_not_fall_back_to_own_file():
    mine = make_msg(1, NOW - timedelta(seconds=20), filenames=("mine.png",), message_id=84)
    channel = FakeChannel([mine])
    ref = SimpleNamespace(message_id=85, channel_id=999, resolved=None)
    refs, _ = await get_referenced_attachments(
        _ask("describe the image", channel, reference=ref), session_started_at=NOW
    )
    assert refs == []


async def test_reply_to_a_message_without_a_file_still_searches_history():
    bot_answer = make_msg(42, NOW - timedelta(seconds=5), message_id=86)
    mine = make_msg(1, NOW - timedelta(seconds=20), filenames=("mine.png",), message_id=87)
    channel = FakeChannel([bot_answer, mine])
    ref = SimpleNamespace(message_id=86, channel_id=channel.id, resolved=bot_answer)
    refs, _ = await get_referenced_attachments(
        _ask("describe the image", channel, reference=ref), session_started_at=NOW
    )
    assert [r.filename for r in refs] == ["mine.png"]


async def test_last_route_activity_includes_bare_route_rows(tmp_path):
    from app.storage import Storage

    st = Storage(str(tmp_path / "t.db"))
    await st.init()
    route = "1:2:0:3"
    try:
        async with st.get_connection() as db:
            await db.execute(
                "INSERT INTO llm_messages(scope_id, channel_id, user_id, conversation_id, role, content, created_at) "
                "VALUES ('1', '2', '3', ?, 'assistant', 'hi', '2026-12-01T10:30:00.000000Z')",
                (route,),
            )
            await db.commit()
        got = await st.last_route_activity_before(1, route, f"{route}#cur")
        assert got == "2026-12-01T10:30:00.000000Z"
    finally:
        await st.close_all_connections(checkpoint=False)


async def test_idle_eviction_end_is_stored():
    bot = object.__new__(BBSBot)
    bot.storage = SimpleNamespace(end_llm_session=AsyncMock())
    s = _Session(channel_id=2, session_id=55)
    await bot._end_evicted_session(_KEY, s)
    bot.storage.end_llm_session.assert_awaited_once_with(55)
    assert _KEY in bot._route_ended_at


def _file_msg(author_id, filename, message_id, created_at=None):
    msg = make_msg(author_id, created_at or NOW - timedelta(seconds=10), message_id=message_id)
    msg.attachments = [SimpleNamespace(
        url=f"https://cdn.example/{filename}", filename=filename,
        content_type="application/zip", size=100,
    )]
    return msg


async def test_reply_to_another_members_unsupported_file_recalls_nothing():
    theirs = _file_msg(2, "archive.zip", 90)
    mine = make_msg(1, NOW - timedelta(seconds=20), filenames=("mine.png",), message_id=91)
    channel = FakeChannel([theirs, mine])
    ref = SimpleNamespace(message_id=90, channel_id=channel.id, resolved=theirs)
    refs, _ = await get_referenced_attachments(
        _ask("describe the file", channel, reference=ref), session_started_at=NOW
    )
    assert refs == []


async def test_reply_to_own_unsupported_file_recalls_nothing():
    zipped = _file_msg(1, "archive.zip", 92)
    mine = make_msg(1, NOW - timedelta(seconds=20), filenames=("mine.png",), message_id=93)
    channel = FakeChannel([zipped, mine])
    ref = SimpleNamespace(message_id=92, channel_id=channel.id, resolved=zipped)
    refs, _ = await get_referenced_attachments(
        _ask("describe the file", channel, reference=ref), session_started_at=NOW
    )
    assert refs == []


async def test_bare_reply_with_no_words_uses_the_reply_target():
    target = make_msg(1, NOW - timedelta(hours=1), filenames=("pic.png",), message_id=94)
    channel = FakeChannel([])
    ref = SimpleNamespace(message_id=94, channel_id=channel.id, resolved=target)
    refs, _ = await get_referenced_attachments(
        _ask("", channel, reference=ref), session_started_at=NOW
    )
    assert [r.filename for r in refs] == ["pic.png"]


async def test_no_window_when_previous_end_is_the_session_start():
    # What a thread_on_address turn passes: the search starts at the mention.
    channel = FakeChannel([
        make_msg(1, NOW - timedelta(seconds=20), filenames=("before.png",), message_id=95),
    ])
    refs, _ = await get_referenced_attachments(
        _ask("describe the image", channel),
        session_started_at=NOW,
        previous_conversation_ended_at=NOW,
    )
    assert refs == []


async def test_end_llm_session_moves_a_resumed_sessions_end_forward(tmp_path):
    from app.storage import Storage

    st = Storage(str(tmp_path / "t.db"))
    await st.init()
    try:
        sid = await st.create_llm_session(3, 1, 2, conversation_id="1:2:0:3#a")
        async with st.get_connection() as db:
            await db.execute(
                "UPDATE llm_sessions SET ended_at = '2020-01-01T00:00:00.000000Z' WHERE id = ?", (sid,)
            )
            await db.commit()
        await st.end_llm_session(sid)
        got = await st.last_route_activity_before(1, "1:2:0:3", "1:2:0:3#b")
        assert got > "2020-01-01T00:00:00.000000Z"
    finally:
        await st.close_all_connections(checkpoint=False)


@pytest.mark.parametrize("mtype,rtype", [
    ("pins_add", None),
    ("reply", "forward"),
])
async def test_pin_notices_and_forwards_are_not_replies(mtype, rtype):
    import discord
    from app.attachment_memory import is_user_reply

    target = make_msg(1, NOW - timedelta(days=2), filenames=("pinned.png",), message_id=96)
    channel = FakeChannel([])
    ref = SimpleNamespace(
        message_id=96, channel_id=channel.id, resolved=target,
        type=getattr(discord.MessageReferenceType, rtype) if rtype else discord.MessageReferenceType.default,
    )
    msg = _ask("", channel, reference=ref)
    msg.type = getattr(discord.MessageType, mtype)
    assert is_user_reply(msg) is False
    refs, _ = await get_referenced_attachments(msg, session_started_at=NOW)
    assert refs == []


async def test_a_real_reply_is_a_reply():
    import discord
    from app.attachment_memory import is_user_reply

    ref = SimpleNamespace(message_id=97, channel_id=123, resolved=None,
                          type=discord.MessageReferenceType.default)
    msg = _ask("", FakeChannel([]), reference=ref)
    msg.type = discord.MessageType.reply
    assert is_user_reply(msg) is True
