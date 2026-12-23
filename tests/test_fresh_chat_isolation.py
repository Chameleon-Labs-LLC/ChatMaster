"""Tests for fresh-chat isolation: per-instance conversation IDs, configured
session timeouts, stale runtime-state rejection, disabled live-history fallback
for normal chat, and session-bounded attachment recall."""
from __future__ import annotations

import asyncio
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
from app.discord_client import BBSBot, _Session, _iso_utc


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
        find_llm_session_id=AsyncMock(return_value=None),
        llm_session_has_ended=AsyncMock(return_value=False),
        last_route_activity_before=AsyncMock(return_value=None),
        route_reset_after=AsyncMock(return_value=False),
    )
    fake._llm_session_has_ended = lambda scope, sid: BBSBot._llm_session_has_ended(fake, scope, sid)
    fake._route_ended_at = {}
    fake._mark_route_ended = lambda *a, **k: BBSBot._mark_route_ended(fake, *a, **k)
    fake._note_previous_conversation_end = (
        lambda k, sess: BBSBot._note_previous_conversation_end(fake, k, sess))
    fake.background_ends = []
    fake._end_saved_row_in_background = lambda *a, **k: fake.background_ends.append((a, k))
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


async def test_a_retired_instances_late_write_does_not_move_the_boundary(tmp_path):
    """#100 item 5: a turn that outlived a reset stores under the old
    instance; with the reset time known, that later write is ignored, but
    bare-route activity (multi-personality turns) still counts."""
    from app.storage import Storage

    st = Storage(str(tmp_path / "t.db"))
    await st.init()
    route = "1:2:0:3"
    reset = "2026-12-01T11:00:00.000000Z"
    async with st.get_connection() as db:
        for conv, at in (
            (f"{route}#old", "2026-12-01T10:00:00.000000Z"),
            (f"{route}#old", "2026-12-01T11:00:05.000000Z"),  # late write
        ):
            await db.execute(
                "INSERT INTO llm_messages(scope_id, channel_id, user_id, conversation_id, role, content, created_at) "
                "VALUES ('1', '2', '3', ?, 'user', 'hi', ?)",
                (conv, at),
            )
        await db.commit()
    try:
        cur = f"{route}#cur"
        # Unknown end (after a restart): every write counts, as before.
        assert await st.last_route_activity_before(1, route, cur) == "2026-12-01T11:00:05.000000Z"
        got = await st.last_route_activity_before(1, route, cur, instance_not_after=reset)
        assert got == "2026-12-01T10:00:00.000000Z"
        async with st.get_connection() as db:
            await db.execute(
                "INSERT INTO llm_messages(scope_id, channel_id, user_id, conversation_id, role, content, created_at) "
                "VALUES ('1', '2', '3', ?, 'user', 'hi', '2026-12-01T11:00:09.000000Z')",
                (route,),
            )
            await db.commit()
        got = await st.last_route_activity_before(1, route, cur, instance_not_after=reset)
        assert got == "2026-12-01T11:00:09.000000Z"
    finally:
        await st.close_all_connections(checkpoint=False)


async def test_the_lookup_passes_the_end_this_process_saw():
    lookup = AsyncMock(return_value=None)
    bot = _end_bot(lookup)
    s = _Session(channel_id=2)
    ended = s.started_at - 30
    bot._route_ended_at = {_KEY: ended}
    await bot._previous_conversation_end(_KEY, s, 1, "1:2:0:3#new")
    assert lookup.await_args.kwargs["instance_not_after"] == _iso_utc(ended)
    # With no end seen, nothing is capped.
    s2 = _Session(channel_id=2)
    bot._route_ended_at = {}
    await bot._previous_conversation_end(_KEY, s2, 1, "1:2:0:3#new2")
    assert lookup.await_args.kwargs["instance_not_after"] is None


def test_reset_and_new_session_carry_the_previous_end():
    bot = object.__new__(BBSBot)
    key = ConversationKey(guild_id=1, channel_id=2, thread_id=None, user_id=3)
    bot._mark_route_ended(key)
    s = _Session(channel_id=2)
    bot._note_previous_conversation_end(key, s)
    assert s.prev_session_ended_at is not None
    # The database is still read once (#93), and a second session racing
    # right after the reset gets the same boundary.
    assert s.prev_session_end_known is False
    other = _Session(channel_id=2)
    bot._note_previous_conversation_end(key, other)
    assert other.prev_session_ended_at == s.prev_session_ended_at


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


async def test_previous_end_keeps_an_end_seen_in_memory():
    lookup = AsyncMock(return_value=None)
    bot = _end_bot(lookup)
    bot._mark_route_ended(_KEY, ended_at=time.time() - 30)
    s = _Session(channel_id=2)  # created on a path that did not take it
    ended = await bot._previous_conversation_end(_KEY, s, 1, "c")
    assert ended is not None
    lookup.assert_awaited_once()


async def test_previous_end_takes_later_database_activity_over_memory():
    # Multi-personality turns stored under the bare route id after the
    # reset this process saw still bound the window (#93).
    mem_end = time.time() - 300
    later = datetime.fromtimestamp(mem_end + 120, tz=timezone.utc)
    lookup = AsyncMock(return_value=later.isoformat().replace("+00:00", "Z"))
    bot = _end_bot(lookup)
    bot._mark_route_ended(_KEY, ended_at=mem_end)
    s = _Session(channel_id=2)
    bot._note_previous_conversation_end(_KEY, s)
    ended = await bot._previous_conversation_end(_KEY, s, 1, "c")
    assert ended == later
    lookup.assert_awaited_once()


async def test_previous_end_keeps_memory_when_database_is_older():
    mem_end = time.time() - 60
    lookup = AsyncMock(return_value="2020-01-01T00:00:00.000000Z")
    bot = _end_bot(lookup)
    bot._mark_route_ended(_KEY, ended_at=mem_end)
    s = _Session(channel_id=2)
    ended = await bot._previous_conversation_end(_KEY, s, 1, "c")
    assert ended.timestamp() == pytest.approx(mem_end)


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
    # The stored end is the same instant as the in-memory one (#100).
    (sid,), kw = bot.storage.end_llm_session.await_args
    assert sid == 55
    assert kw["ended_at"] == _iso_utc(bot._route_ended_at[_KEY])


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


# ---------------------------------------------------------------------------
# #93: follow-ups from the PR 92 council
# ---------------------------------------------------------------------------

def _marker_storage():
    return SimpleNamespace(
        create_llm_session=AsyncMock(return_value=77),
        end_llm_session=AsyncMock(),
    )


async def test_rowless_idle_eviction_stores_an_end_marker():
    bot = object.__new__(BBSBot)
    bot.storage = _marker_storage()
    s = _Session(channel_id=2, hush=True)  # a hush placeholder: no row
    await bot._end_evicted_session(_KEY, s)
    args, kwargs = bot.storage.create_llm_session.await_args
    assert args == (3, 1, 2)
    assert kwargs["conversation_id"].startswith(f"{_KEY.to_db_string()}#end-")
    # The marker is stored ended, in one write (#100).
    assert kwargs["ended_at"] == _iso_utc(bot._route_ended_at[_KEY])
    bot.storage.end_llm_session.assert_not_awaited()


async def test_failed_end_writes_are_logged_with_detail(caplog):
    bot = object.__new__(BBSBot)
    bot.storage = SimpleNamespace(
        end_llm_session=AsyncMock(side_effect=RuntimeError("db down")),
        create_llm_session=AsyncMock(side_effect=RuntimeError("db down")),
    )
    with caplog.at_level("WARNING"):
        await bot._end_evicted_session(_KEY, _Session(channel_id=2, session_id=5))
        await bot._end_evicted_session(_KEY, _Session(channel_id=2))
    warned = [r for r in caplog.records if r.levelname == "WARNING"]
    assert len(warned) == 2
    assert all(r.exc_info for r in warned)


async def test_restore_records_the_end_of_sessions_that_expired_while_down():
    now = time.time()
    blob = json.dumps({
        "saved_at": now,
        "sessions": [
            {
                "guild_id": 1, "channel_id": 2, "thread_id": None, "user_id": 4,
                "session_channel_id": 2, "session_id": 31,
                "started_at": now - 9000, "last_active_at": now - 7200,
            },
            {
                "guild_id": 1, "channel_id": 2, "thread_id": None, "user_id": 5,
                "session_channel_id": 2, "hush": True,
                "started_at": now - 9000, "last_active_at": now - 7200,
            },
        ],
        "reactions": {},
    })
    bot = object.__new__(BBSBot)
    bot._sessions = {}
    bot._reaction_profiles = {}
    bot._session_timeout_seconds = lambda: 1800
    bot.storage = SimpleNamespace(
        get_runtime_kv=AsyncMock(return_value=blob),
        del_runtime_kv=AsyncMock(),
        **vars(_marker_storage()),
    )
    await BBSBot._restore_runtime_state(bot)
    assert bot._sessions == {}
    ended_at = datetime.fromtimestamp(now - 7200, tz=timezone.utc).isoformat().replace("+00:00", "Z")
    calls = bot.storage.end_llm_session.await_args_list
    assert any(c.args == (31,) and c.kwargs == {"ended_at": ended_at} for c in calls)
    # The rowless one got a marker, ended at its last activity.
    marker = bot.storage.create_llm_session.await_args
    assert marker.kwargs["ended_at"] == _iso_utc(now - 7200)
    key5 = ConversationKey(guild_id=1, channel_id=2, thread_id=None, user_id=5)
    # A snapshot's last activity is an estimate: it bounds recall but does
    # not cap later stored activity (PR 111 council review).
    assert bot._route_estimated_end_at[key5] == pytest.approx(now - 7200)
    assert key5 not in getattr(bot, "_route_ended_at", {})


async def test_snapshot_round_trips_the_previous_end():
    key = ConversationKey(guild_id=1, channel_id=2, thread_id=None, user_id=3)
    sess = _Session(channel_id=2)
    sess.prev_session_ended_at = time.time() - 120
    sess.prev_session_end_known = True
    saved = {}

    async def set_kv(name, value):
        saved[name] = value

    fake = SimpleNamespace(
        _sessions={key: sess}, _reaction_profiles={},
        storage=SimpleNamespace(set_runtime_kv=set_kv),
    )
    await BBSBot._save_runtime_state(fake)
    restored = _restore_fake(saved["bot_state"])
    await BBSBot._restore_runtime_state(restored)
    got = restored._sessions[key]
    assert got.prev_session_ended_at == pytest.approx(sess.prev_session_ended_at)
    assert got.prev_session_end_known is True


async def test_racing_turns_share_one_session_row():
    import asyncio

    gate = asyncio.Event()

    async def create(*a, **k):
        await gate.wait()
        return 41

    bot = object.__new__(BBSBot)
    bot.storage = SimpleNamespace(create_llm_session=AsyncMock(side_effect=create))
    s = _Session(channel_id=2)
    first = asyncio.ensure_future(bot._ensure_llm_session_row(s, 3, 1, 2, "c"))
    second = asyncio.ensure_future(bot._ensure_llm_session_row(s, 3, 1, 2, "c"))
    await asyncio.sleep(0)
    gate.set()
    await asyncio.gather(first, second)
    assert s.session_id == 41
    assert bot.storage.create_llm_session.await_count == 1
    assert s.row_pending is None


async def test_last_route_activity_counts_an_unclosed_sessions_start(tmp_path):
    from app.storage import Storage

    st = Storage(str(tmp_path / "t.db"))
    await st.init()
    route = "1:2:0:3"
    try:
        async with st.get_connection() as db:
            await db.execute(
                "INSERT INTO llm_sessions(scope_id, channel_id, user_id, conversation_id, started_at) "
                "VALUES ('1', '2', '3', ?, '2026-12-01T10:45:00.000000Z')",
                (f"{route}#crashed",),
            )
            await db.commit()
        got = await st.last_route_activity_before(1, route, f"{route}#cur")
        assert got == "2026-12-01T10:45:00.000000Z"
    finally:
        await st.close_all_connections(checkpoint=False)


async def test_a_late_insert_start_does_not_move_an_earlier_end(tmp_path):
    # A reset takes its end time, then an insert that waited on a connection
    # stores a later start; the end is the boundary (council review, PR 102).
    from app.storage import Storage

    st = Storage(str(tmp_path / "t.db"))
    await st.init()
    route = "1:2:0:3"
    try:
        sid = await st.create_llm_session(3, 1, 2, conversation_id=f"{route}#old")
        async with st.get_connection() as db:
            await db.execute(
                "UPDATE llm_sessions SET started_at = '2026-12-01T10:50:00.000000Z' WHERE id = ?",
                (sid,),
            )
            await db.commit()
        await st.end_llm_session(sid, ended_at="2026-12-01T10:45:00.000000Z")
        got = await st.last_route_activity_before(1, route, f"{route}#cur")
        assert got == "2026-12-01T10:45:00.000000Z"
    finally:
        await st.close_all_connections(checkpoint=False)


async def test_reset_marker_row_bounds_recall_but_is_not_listed(tmp_path):
    from app.storage import Storage

    st = Storage(str(tmp_path / "t.db"))
    await st.init()
    bot = object.__new__(BBSBot)
    bot.storage = st
    try:
        route = _KEY.to_db_string()
        real = await st.create_llm_session(3, 1, 2, conversation_id=f"{route}#real")
        later = time.time() + 60
        await bot._store_route_end_marker(_KEY, 3, 1, 2, kind="reset", ended_at=later)
        from app.discord_client import _iso_utc
        assert await st.last_route_activity_before(1, route, "x") == _iso_utc(later)
        await bot._store_route_end_marker(_KEY, 3, 1, 2, kind="end", ended_at=later + 60)
        assert await st.last_route_activity_before(1, route, "x") == _iso_utc(later + 60)
        async with st.get_connection() as db:
            cur = await db.execute(
                "SELECT conversation_id, ended_at FROM llm_sessions WHERE id != ?", (real,)
            )
            rows = await cur.fetchall()
        assert len(rows) == 2 and all(r[1] for r in rows)
        assert {r[0].split("#")[1].split("-")[0] for r in rows} == {"reset", "end"}
        # The boundary sees the markers (above), but the user's recent sessions, totals and stats do not.
        recent = await st.get_llm_user_recent_sessions(3)
        assert [r[0] for r in recent] == [real]
        assert await st.get_llm_all_user_totals() == [(3, 0, 0)]
    finally:
        await st.close_all_connections(checkpoint=False)


async def test_reply_to_a_forward_with_files_does_not_fall_back_to_history():
    forward = make_msg(1, NOW - timedelta(seconds=5), message_id=97)
    forward.message_snapshots = [SimpleNamespace(attachments=[SimpleNamespace(
        url="https://cdn.example/fwd.png", filename="fwd.png",
        content_type="image/png", size=100,
    )])]
    mine = make_msg(1, NOW - timedelta(seconds=20), filenames=("mine.png",), message_id=98)
    channel = FakeChannel([forward, mine])
    ref = SimpleNamespace(message_id=97, channel_id=channel.id, resolved=forward)
    refs, _ = await get_referenced_attachments(
        _ask("describe the image", channel, reference=ref), session_started_at=NOW
    )
    assert refs == []


def test_attachment_lookup_gate():
    from app.attachment_memory import wants_attachment_lookup

    channel = FakeChannel([])
    ref = SimpleNamespace(message_id=99, channel_id=channel.id, resolved=None)
    reply = _ask("", channel, reference=ref)
    assert wants_attachment_lookup("", reply)  # bare reply: the pointer
    reply.stickers = [SimpleNamespace(id=1)]
    assert not wants_attachment_lookup("", reply)  # sticker-only reply
    assert wants_attachment_lookup("what is this", reply)
    assert not wants_attachment_lookup("", _ask("", channel))


@pytest.mark.parametrize("text,expected", [
    ("what I uploaded to YouTube", False),
    ("the photo I posted on Instagram yesterday", True),  # "the photo" still points
    ("what I uploaded", True),
    ("what I uploaded to this channel", True),
    ("the pic of the day", False),
    ("describe the pic", True),
    ("what I attached to my last message", True),
    ("what I attached to the message above", True),
    ("what I just uploaded to you", True),
    ("whatever we posted on my website", False),
    ("describe what I uploaded on Monday", True),
    ("what I uploaded to my server", True),
])
def test_reference_patterns_93(text, expected):
    from app.attachment_memory import message_references_attachment

    assert message_references_attachment(text) is expected


async def test_a_cancelled_caller_does_not_lose_the_session_row():
    import asyncio

    gate = asyncio.Event()

    async def create(*a, **k):
        await gate.wait()
        return 52

    bot = object.__new__(BBSBot)
    bot.storage = SimpleNamespace(create_llm_session=AsyncMock(side_effect=create))
    s = _Session(channel_id=2)
    first = asyncio.ensure_future(bot._ensure_llm_session_row(s, 3, 1, 2, "c"))
    await asyncio.sleep(0)
    first.cancel()
    gate.set()
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    # The insert finished after its caller was cancelled: its id is kept,
    # and a later turn does not insert a second row.
    assert s.session_id == 52
    await bot._ensure_llm_session_row(s, 3, 1, 2, "c")
    assert bot.storage.create_llm_session.await_count == 1


async def test_failed_session_insert_logs_once(caplog):
    import asyncio

    bot = object.__new__(BBSBot)
    bot.storage = SimpleNamespace(create_llm_session=AsyncMock(side_effect=RuntimeError("db down")))
    s = _Session(channel_id=2)
    with caplog.at_level("WARNING"):
        await asyncio.gather(
            bot._ensure_llm_session_row(s, 3, 1, 2, "c"),
            bot._ensure_llm_session_row(s, 3, 1, 2, "c"),
        )
    assert s.session_id is None and s.row_pending is None
    assert len([r for r in caplog.records if r.levelname == "WARNING"]) == 1


def test_hush_placeholder_resume_restarts_the_window():
    bot = object.__new__(BBSBot)
    placeholder = _Session(channel_id=2, hush=True)
    placeholder.started_at -= 3600
    placeholder.prev_session_end_known = True
    bot._restart_hush_placeholder(_KEY, placeholder, 3)
    assert time.time() - placeholder.started_at < 5
    assert placeholder.prev_session_end_known is False
    # A hushed real session keeps its start.
    real = _Session(channel_id=2, hush=True, session_id=9)
    real.started_at -= 3600
    started = real.started_at
    bot._restart_hush_placeholder(_KEY, real, 3)
    assert real.started_at == started
    # A shared thread's placeholder is hushed per member (CodeRabbit, PR 98).
    thread = _Session(channel_id=2, hushed_users={3})
    thread.started_at -= 3600
    bot._restart_hush_placeholder(_KEY, thread, 3)
    assert time.time() - thread.started_at < 5


def test_iso_utc_always_has_microseconds():
    from app.discord_client import _iso_utc

    assert _iso_utc(1_800_000_000.0) == "2027-01-15T08:00:00.000000Z"
    assert _iso_utc(None) is None


async def test_a_marker_written_at_restart_is_not_activity(tmp_path):
    # A session that expired while the bot was down gets a marker ended at
    # its last activity; the marker's own start (restart time) must not
    # become the boundary (CodeRabbit, PR 98).
    from app.storage import Storage
    from app.discord_client import _iso_utc

    st = Storage(str(tmp_path / "t.db"))
    await st.init()
    bot = object.__new__(BBSBot)
    bot.storage = st
    try:
        last_active = time.time() - 7200
        await bot._store_route_end_marker(_KEY, 3, 1, 2, kind="end", ended_at=last_active)
        got = await st.last_route_activity_before(1, _KEY.to_db_string(), "x")
        assert got == _iso_utc(last_active)
    finally:
        await st.close_all_connections(checkpoint=False)


async def test_reset_ends_the_row_of_a_session_still_being_stored():
    import asyncio

    gate = asyncio.Event()

    async def create(*a, **k):
        await gate.wait()
        return 61

    bot = object.__new__(BBSBot)
    bot.storage = SimpleNamespace(
        create_llm_session=AsyncMock(side_effect=create),
        end_llm_session=AsyncMock(),
    )
    s = _Session(channel_id=2)
    turn = asyncio.ensure_future(bot._ensure_llm_session_row(s, 3, 1, 2, "c"))
    await asyncio.sleep(0)
    evict = asyncio.ensure_future(bot._end_evicted_session(_KEY, s))
    await asyncio.sleep(0)
    await asyncio.sleep(0.01)
    released_at = time.time()
    gate.set()
    await asyncio.gather(turn, evict)
    # The in-flight row is the one ended; no separate marker is written.
    # Its end was taken before the insert finished, not after (#100).
    (sid,), kw = bot.storage.end_llm_session.await_args
    assert sid == 61
    assert kw["ended_at"] == _iso_utc(bot._route_ended_at[_KEY])
    assert bot._route_ended_at[_KEY] < released_at
    bot.storage.end_llm_session.assert_awaited_once()
    assert bot.storage.create_llm_session.await_count == 1


async def test_an_insert_that_already_finished_gives_its_id_at_once():
    import asyncio

    bot = object.__new__(BBSBot)
    bot.storage = SimpleNamespace()
    s = _Session(channel_id=2)
    done = asyncio.get_running_loop().create_future()
    done.set_result(73)
    s.row_pending = done  # finished, its done callbacks not yet run
    await bot._ensure_llm_session_row(s, 3, 1, 2, "c")
    assert s.session_id == 73


@pytest.mark.parametrize("text, recalled", [
    ("summarize what i uploaded on steam engines", True),
    ("summarize file i uploaded on steam engines", True),
    ("what i uploaded on x-ray results", True),
    ("what i uploaded on threads of silk", True),
    ("describe what i uploaded on monday", True),
    ("what i uploaded to this channel", True),
    ("what i uploaded to youtube", False),
    ("what i uploaded on youtube", False),
    ("what i uploaded on youtube yesterday", False),
    ("what i uploaded to steam", False),
    ("summarize screenshot i uploaded on steam.", False),
    ("what i just posted on reddit about my bug", False),
    ("what i uploaded on youtube from my trip", False),
    ("what i uploaded on youtube\u2019s channel", False),
    ("what i uploaded to steam-powered engines", True),
    # "and" ends a site phrase, so this topic stays blocked (a trade-off).
    ("what i uploaded on steam and coal power", False),
    ("what i uploaded on youtube 2 days ago", False),
    ("what i uploaded on youtube two weeks ago", False),
    ("what i uploaded on 2 days of rain", True),
    ("show what i uploaded on youtube please", False),
    ("what i uploaded on youtube just now", False),
    # Trailing requests and remarks after the site (#100, PR 102 council).
    ("what i uploaded on youtube can you summarize it", False),
    ("what i uploaded on youtube lol", False),
    ("what i uploaded on yt thx", False),
    ("what i uploaded on youtube btw", False),
    ("what i uploaded on yt rn", False),
    ("what i uploaded on youtube 5 min ago", False),
    ("what i uploaded on youtube tho", False),
    # Discord threads, not the Threads site (PR 111 review).
    ("what i uploaded on threads you made", True),
    ("summarize what i uploaded on steam that drives turbines", True),
    ("what i uploaded on steam is it accurate", True),
])
def test_on_a_topic_is_not_an_outside_site(text, recalled):
    """#100: "on steam engines" is a topic; "on Steam" is a site."""
    import re

    from app.attachment_memory import REFERENCE_PATTERNS

    assert any(re.search(p, text) for p in REFERENCE_PATTERNS) is recalled


async def test_snapshot_waits_for_an_insert_in_flight():
    """#100: a session saved while its insert runs keeps the row id."""
    gate = asyncio.Event()

    async def create(*a, **k):
        await gate.wait()
        return 91

    bot = object.__new__(BBSBot)
    bot._sessions = {}
    bot._reaction_profiles = {}
    saved = {}

    async def set_kv(name, value):
        saved["blob"] = value

    bot.storage = SimpleNamespace(
        create_llm_session=AsyncMock(side_effect=create),
        set_runtime_kv=AsyncMock(side_effect=set_kv),
    )
    s = _Session(channel_id=2)
    bot._sessions[_KEY] = s
    turn = asyncio.ensure_future(bot._ensure_llm_session_row(s, 3, 1, 2, "c"))
    await asyncio.sleep(0)
    save = asyncio.ensure_future(BBSBot._save_runtime_state(bot))
    await asyncio.sleep(0)
    gate.set()
    await asyncio.gather(turn, save)
    assert json.loads(saved["blob"])["sessions"][0]["session_id"] == 91


async def test_snapshot_settles_a_session_started_during_the_wait():
    """PR 102 review: a session published while the snapshot waits is
    settled too before it is serialized."""
    gates = {"a": asyncio.Event(), "b": asyncio.Event()}

    async def create(*a, conversation_id=None, **k):
        await gates[conversation_id].wait()
        return {"a": 1, "b": 2}[conversation_id]

    bot = object.__new__(BBSBot)
    bot._sessions = {}
    bot._reaction_profiles = {}
    saved = {}

    async def set_kv(name, value):
        saved["blob"] = value

    bot.storage = SimpleNamespace(
        create_llm_session=AsyncMock(side_effect=create),
        set_runtime_kv=AsyncMock(side_effect=set_kv),
    )
    key_b = ConversationKey(guild_id=1, channel_id=2, thread_id=None, user_id=9)
    sa, sb = _Session(channel_id=2), _Session(channel_id=2)
    bot._sessions[_KEY] = sa
    ta = asyncio.ensure_future(bot._ensure_llm_session_row(sa, 3, 1, 2, "a"))
    await asyncio.sleep(0)
    save = asyncio.ensure_future(BBSBot._save_runtime_state(bot))
    await asyncio.sleep(0)
    bot._sessions[key_b] = sb
    tb = asyncio.ensure_future(bot._ensure_llm_session_row(sb, 9, 1, 2, "b"))
    await asyncio.sleep(0)
    gates["a"].set()
    await asyncio.sleep(0.01)
    gates["b"].set()
    await asyncio.gather(ta, tb, save)
    ids = sorted(x["session_id"] for x in json.loads(saved["blob"])["sessions"])
    assert ids == [1, 2]


async def test_cross_channel_search_skips_channels_the_requester_cannot_read(monkeypatch):
    """#100: the guild-wide search covers only channels the requester can
    read now, not every channel the bot can read."""
    from unittest.mock import MagicMock
    import discord
    from app import attachment_memory as am

    me, requester = object(), MagicMock(spec=discord.Member)
    requester.id = 7
    requester.guild = SimpleNamespace(id=50)

    def chan(cid, requester_can):
        def perms(who):
            ok = who is me or requester_can
            return SimpleNamespace(view_channel=ok, read_message_history=ok)
        return SimpleNamespace(id=cid, name=f"c{cid}", permissions_for=perms)

    open_ch, hidden = chan(1, True), chan(2, False)
    guild = SimpleNamespace(
        id=50, me=me, text_channels=[open_ch, hidden], get_channel=lambda cid: None,
    )
    searched = []

    async def fake_recent(channel, user_id, **kw):
        searched.append(channel.id)
        return []

    monkeypatch.setattr(am, "find_recent_attachments", fake_recent)
    await am.find_attachments_cross_channel(guild, 7, 1, requester=requester)
    assert searched == [1]

    # A plain User (no guild roles) cannot be checked: no channel is searched.
    searched.clear()
    user = MagicMock(spec=discord.User)
    assert await am.find_attachments_cross_channel(
        guild, 7, 1, requester=user) == []
    assert searched == []

    # A member of another server, someone other than the user searched for,
    # or a guild without the bot's member: no channel is searched (council).
    stranger = MagicMock(spec=discord.Member)
    stranger.id, stranger.guild = 7, SimpleNamespace(id=51)
    assert await am.find_attachments_cross_channel(
        guild, 7, 1, requester=stranger) == []
    assert await am.find_attachments_cross_channel(
        guild, 8, 1, requester=requester) == []
    no_me = SimpleNamespace(
        id=50, me=None, text_channels=[open_ch], get_channel=lambda cid: None)
    assert await am.find_attachments_cross_channel(
        no_me, 7, 1, requester=requester) == []
    assert searched == []


async def test_snapshot_wait_is_bounded():
    """#100: a restart stops waiting after a few passes even if new
    inserts keep starting."""
    bot = object.__new__(BBSBot)
    bot._reaction_profiles = {}
    saved = {}

    async def set_kv(name, value):
        saved["blob"] = value

    never = asyncio.get_running_loop().create_future()
    s = _Session(channel_id=2)
    s.row_pending = never
    bot._sessions = {_KEY: s}
    bot.storage = SimpleNamespace(set_runtime_kv=AsyncMock(side_effect=set_kv))

    calls = 0

    async def settle(sess):
        nonlocal calls
        calls += 1
        await asyncio.sleep(0)

    orig = BBSBot._settle_pending_row
    BBSBot._settle_pending_row = staticmethod(settle)
    try:
        await asyncio.wait_for(BBSBot._save_runtime_state(bot), 2)
    finally:
        BBSBot._settle_pending_row = staticmethod(orig)
        never.cancel()
    assert calls == 5
    assert json.loads(saved["blob"])["sessions"][0]["session_id"] is None


async def test_restore_adopts_the_row_of_a_session_saved_mid_insert(tmp_path):
    """PR 105 review: a session saved before its insert finished gets the
    row that insert left, not a second one, so its end still closes it."""
    from app.storage import Storage

    st = Storage(str(tmp_path / "t.db"))
    await st.init()
    try:
        key = ConversationKey(guild_id=1, channel_id=2, thread_id=None, user_id=3)
        sid = await st.create_llm_session(
            3, 1, 2, conversation_id=f"{key.to_db_string()}#abc123")
        now = time.time()
        item = {
            "guild_id": 1, "channel_id": 2, "thread_id": None, "user_id": 3,
            "session_channel_id": 2, "instance_id": "abc123", "session_id": None,
            "started_at": now - 60, "last_active_at": now - 10, "history": [],
        }
        assert await BBSBot._saved_session_row(st, key, item) == sid
        # Another user's lookup of the same conversation id finds nothing,
        # and neither does another server's (council review).
        conv = f"{key.to_db_string()}#abc123"
        assert await st.find_llm_session_id(1, conv, 4) is None
        assert await st.find_llm_session_id(2, conv, 3) is None
        assert await st.find_llm_session_id(2, conv, None) is None
        assert await st.find_llm_session_id(1, conv, 3) == sid
        # A saved id wins over the lookup.
        assert await BBSBot._saved_session_row(
            st, key, dict(item, session_id=77)) == 77
        # A shared thread's route has user 0; its row holds the first speaker.
        shared = ConversationKey(guild_id=1, channel_id=2, thread_id=5, user_id=0)
        shared_sid = await st.create_llm_session(
            9, 1, 2, conversation_id=f"{shared.to_db_string()}#sh1")
        assert await BBSBot._saved_session_row(st, shared, dict(
            item, thread_id=5, user_id=0, instance_id="sh1")) == shared_sid
        # Through the restore path itself.
        fake = _restore_fake(json.dumps(
            {"saved_at": now, "sessions": [item], "reactions": {}}))
        fake.storage = SimpleNamespace(
            get_runtime_kv=AsyncMock(return_value=json.dumps(
                {"saved_at": now, "sessions": [item], "reactions": {}})),
            del_runtime_kv=AsyncMock(),
            find_llm_session_id=st.find_llm_session_id,
            llm_session_has_ended=st.llm_session_has_ended,
            last_route_activity_before=st.last_route_activity_before,
        )
        await BBSBot._restore_runtime_state(fake)
        assert fake._sessions[key].session_id == sid
        # A reset ended that row during shutdown: the conversation the
        # user reset is not brought back (#100 item 9).
        await st.end_llm_session(sid)
        fake._sessions.clear()
        await BBSBot._restore_runtime_state(fake)
        assert key not in fake._sessions
        # A hushed session whose adopted row ended (a reset, or a /hush
        # after the snapshot) does not get its conversation back, but stays
        # hushed in an empty session (PR 111 council review).
        fake._sessions.clear()
        fake.storage.get_runtime_kv = AsyncMock(return_value=json.dumps(
            {"saved_at": now, "sessions": [dict(item, hush=True)], "reactions": {}}))
        await BBSBot._restore_runtime_state(fake)
        quiet = fake._sessions[key]
        assert quiet.hush is True and quiet.history == [] and quiet.instance_id != "abc123"
        # Another server's row of the same id never counts as ended.
        assert await st.llm_session_has_ended(2, sid) is False
        assert await st.llm_session_has_ended(1, sid) is True
    finally:
        await st.close_all_connections(checkpoint=False)


async def test_a_cancelled_end_lets_the_insert_end_its_own_row():
    """#100 item 6: a reset or eviction cancelled while waiting on the
    session insert still gets the stored row ended, at its end time."""
    from app import discord_client as dc

    gate = asyncio.Event()

    async def insert():
        await gate.wait()
        return 55

    s = _Session(channel_id=2)
    s.row_pending = asyncio.ensure_future(insert())
    storage = SimpleNamespace(end_llm_session=AsyncMock())
    ended = time.time() - 5
    waiter = asyncio.ensure_future(BBSBot._settle_pending_row(s, storage, ended))
    await asyncio.sleep(0)
    waiter.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiter
    storage.end_llm_session.assert_not_awaited()
    gate.set()
    await s.row_pending
    for _ in range(5):
        await asyncio.sleep(0)
    storage.end_llm_session.assert_awaited_once_with(55, ended_at=_iso_utc(ended))
    assert not dc._PENDING_END_WRITES

    # A failed insert has nothing to end; without an end time nothing is added.
    async def boom():
        raise RuntimeError("db")

    s2 = _Session(channel_id=2)
    s2.row_pending = asyncio.ensure_future(boom())
    cb = dc._end_row_when_stored(storage, ended)
    with pytest.raises(RuntimeError):
        await s2.row_pending
    cb(s2.row_pending)
    assert storage.end_llm_session.await_count == 1


def test_reset_and_eviction_pass_their_end_to_the_insert_wait():
    import inspect

    src = inspect.getsource(BBSBot)
    assert "await self._settle_pending_row(old, self.storage, ended_at)" in src
    assert "await self._settle_pending_row(session, self.storage, ended_at)" in src


async def test_the_late_write_cap_survives_the_route_map_sweep():
    """PR 111 council review: the cap on a retired instance's late writes
    comes from the session, so it holds after _route_ended_at drops it."""
    key = ConversationKey(guild_id=1, channel_id=2, thread_id=None, user_id=3)
    s = _Session(channel_id=2)
    s.started_at = time.time()
    s.prev_end_cap = s.prev_session_ended_at = s.started_at - 5
    last = AsyncMock(return_value=None)
    bot = SimpleNamespace(storage=SimpleNamespace(last_route_activity_before=last),
                          _route_ended_at={})
    bot._note_previous_conversation_end = lambda k, sess: BBSBot._note_previous_conversation_end(bot, k, sess)
    await BBSBot._previous_conversation_end(bot, key, s, 1, f"{key.to_db_string()}#{s.instance_id}")
    assert last.await_args.kwargs["instance_not_after"] is not None


def _restore_bot(st, find=None):
    """A bot stand-in for _restore_runtime_state over a real Storage."""
    bot = SimpleNamespace(
        storage=SimpleNamespace(
            get_runtime_kv=None, del_runtime_kv=AsyncMock(),
            find_llm_session_id=find or st.find_llm_session_id,
            llm_session_has_ended=st.llm_session_has_ended,
            end_llm_session=st.end_llm_session,
            create_llm_session=st.create_llm_session,
            last_route_activity_before=st.last_route_activity_before,
            route_reset_after=st.route_reset_after,
        ),
        _sessions={}, _reaction_profiles={}, _route_ended_at={},
        _session_timeout_seconds=lambda: 1800,
    )
    bot._llm_session_has_ended = lambda scope, sid: BBSBot._llm_session_has_ended(bot, scope, sid)
    bot._mark_route_ended = lambda *a, **k: BBSBot._mark_route_ended(bot, *a, **k)
    bot._note_previous_conversation_end = (
        lambda k, sess: BBSBot._note_previous_conversation_end(bot, k, sess))
    bot._end_saved_row_in_background = (
        lambda *a, **k: BBSBot._end_saved_row_in_background(bot, *a, **k))
    bot._store_route_end_marker = (
        lambda *a, **k: BBSBot._store_route_end_marker(bot, *a, **k))
    bot._end_evicted_session = AsyncMock()
    return bot


async def _drain_end_writes():
    import app.discord_client as dc
    for _ in range(200):
        if not dc._PENDING_END_WRITES:
            return
        await asyncio.sleep(0.01)
    raise AssertionError("background end writes did not finish")


@pytest.mark.parametrize("reset_during_shutdown", [True, False])
async def test_an_unchecked_saved_session_is_not_restored_and_its_row_is_ended(
        tmp_path, monkeypatch, reset_during_shutdown):
    """PR 111 council review, #100 items 9 and 10: restart saves a session
    mid-insert and the startup lookup of its row fails. Whether a reset
    ended that row is unknown, so the conversation is not restored, as a
    reset would have it. Once the database answers, the row is ended (a
    reset's end is kept), and the next conversation on the route gets a new
    id, so neither its stored chat nor its recall window comes back."""
    import app.discord_client as dc
    from app.storage import Storage

    monkeypatch.setattr(dc, "_SAVED_ROW_RETRY_DELAY", 0.01)
    st = Storage(str(tmp_path / "t.db"))
    await st.init()
    try:
        key = ConversationKey(guild_id=1, channel_id=2, thread_id=None, user_id=3)
        route = key.to_db_string()
        old_conv = f"{route}#abc123"
        sid = await st.create_llm_session(3, 1, 2, conversation_id=old_conv)
        await st.log_llm_message(sid, 3, 1, 2, "user", "the secret plan",
                                 conversation_id=old_conv)
        reset_at = time.time()
        if reset_during_shutdown:
            await st.end_llm_session(sid, ended_at=_iso_utc(reset_at))
        await asyncio.sleep(0.02)
        now = time.time()
        item = {
            "guild_id": 1, "channel_id": 2, "thread_id": None, "user_id": 3,
            "session_channel_id": 2, "instance_id": "abc123", "session_id": None,
            "started_at": now - 600, "last_active_at": now - 10,
            "history": [{"role": "user", "content": "the secret plan"}],
        }
        blob = json.dumps({"saved_at": now, "sessions": [item], "reactions": {}})
        calls = {"n": 0}

        async def flaky_find(*a):
            # Fails at startup and on the first background try.
            calls["n"] += 1
            if calls["n"] <= 2:
                raise RuntimeError("locked")
            return await st.find_llm_session_id(*a)

        bot = _restore_bot(st, flaky_find)
        bot.storage.get_runtime_kv = AsyncMock(return_value=blob)
        await BBSBot._restore_runtime_state(bot)
        assert key not in bot._sessions
        # The snapshot time bounds recall as an estimate, not as a cap on
        # the old row's own end and activity in the database.
        assert key not in bot._route_ended_at
        assert bot._route_estimated_end_at[key] == pytest.approx(now - 10)
        await _drain_end_writes()
        assert await st.llm_session_has_ended(1, sid) is True

        # The next conversation on the route is a new one.
        s = _Session(channel_id=2)
        BBSBot._note_previous_conversation_end(bot, key, s)
        new_conv = s.conversation_instance_id(route)
        assert new_conv != old_conv
        assert await st.get_llm_messages_for_channel(1, 2, conversation_id=new_conv) == []
        bot._note_previous_conversation_end = (
            lambda k, sess: BBSBot._note_previous_conversation_end(bot, k, sess))
        boundary = await BBSBot._previous_conversation_end(bot, key, s, 1, new_conv)
        # The stored end bounds recall: the reset's own time when a reset
        # ran during shutdown (kept over the later background end), else
        # the snapshot's last activity. Read from the database, not the
        # lookup's error fallback (the new session's start).
        assert boundary is not None and boundary.timestamp() < s.started_at
        if reset_during_shutdown:
            assert boundary.timestamp() == pytest.approx(reset_at, abs=0.01)
        else:
            # The old conversation's stored message, logged just before.
            assert boundary.timestamp() == pytest.approx(reset_at, abs=0.5)
            assert boundary.timestamp() <= reset_at
    finally:
        await st.close_all_connections(checkpoint=False)


async def test_a_failed_end_check_ends_the_adopted_row(tmp_path, monkeypatch):
    """PR 111 council review: when the lookup finds the row but the check
    of its end fails, the conversation is not restored and the row is
    ended rather than left open with no owner."""
    import app.discord_client as dc
    from app.storage import Storage

    monkeypatch.setattr(dc, "_SAVED_ROW_RETRY_DELAY", 0.01)
    st = Storage(str(tmp_path / "t.db"))
    await st.init()
    try:
        key = ConversationKey(guild_id=1, channel_id=2, thread_id=None, user_id=3)
        sid = await st.create_llm_session(3, 1, 2, conversation_id=f"{key.to_db_string()}#abc123")
        now = time.time()
        item = {
            "guild_id": 1, "channel_id": 2, "thread_id": None, "user_id": 3,
            "session_channel_id": 2, "instance_id": "abc123", "session_id": None,
            "started_at": now - 600, "last_active_at": now - 10, "history": [],
        }
        bot = _restore_bot(st)
        bot.storage.get_runtime_kv = AsyncMock(return_value=json.dumps(
            {"saved_at": now, "sessions": [item], "reactions": {}}))
        bot.storage.llm_session_has_ended = AsyncMock(side_effect=RuntimeError("locked"))
        await BBSBot._restore_runtime_state(bot)
        assert key not in bot._sessions
        await _drain_end_writes()
        assert await st.llm_session_has_ended(1, sid) is True
    finally:
        await st.close_all_connections(checkpoint=False)


async def test_an_unfound_saved_row_leaves_an_end_marker(tmp_path, monkeypatch):
    """When the insert never committed there is no row to end: an end
    marker keeps the conversation's boundary for recall (ops #172)."""
    import app.discord_client as dc
    from app.storage import Storage

    monkeypatch.setattr(dc, "_SAVED_ROW_RETRY_DELAY", 0.01)
    st = Storage(str(tmp_path / "t.db"))
    await st.init()
    try:
        key = ConversationKey(guild_id=1, channel_id=2, thread_id=None, user_id=3)
        ended = time.time() - 30
        bot = _restore_bot(st)
        BBSBot._end_saved_row_in_background(bot, key, f"{key.to_db_string()}#gone", ended)
        await _drain_end_writes()
        raw = await st.last_route_activity_before(1, key.to_db_string(), f"{key.to_db_string()}#new")
        assert raw is not None
    finally:
        await st.close_all_connections(checkpoint=False)


def test_the_end_check_reports_a_failure_as_unknown():
    """The restore fails closed on None (PR 111 review)."""
    bot = SimpleNamespace(storage=SimpleNamespace(
        llm_session_has_ended=AsyncMock(side_effect=RuntimeError("locked"))))
    assert asyncio.run(BBSBot._llm_session_has_ended(bot, 1, 5)) is None


async def test_a_shutdown_reset_later_than_the_snapshot_still_bounds_recall(tmp_path):
    """PR 111 council review: the late-write cap (this process's end) does
    not hide a stored end that is later, such as a reset made while the bot
    shut down after the snapshot was taken."""
    from app.storage import Storage
    from app.discord_client import _iso_utc

    st = Storage(str(tmp_path / "t.db"))
    await st.init()
    try:
        route = "1:2:0:3"
        t0 = time.time() - 100
        sid = await st.create_llm_session(3, 1, 2, conversation_id=f"{route}#old")
        reset_at = t0 + 50
        await st.end_llm_session(sid, ended_at=_iso_utc(reset_at))
        raw = await st.last_route_activity_before(
            1, route, f"{route}#new", instance_not_after=_iso_utc(t0))
        assert raw is not None and raw >= _iso_utc(reset_at)
    finally:
        await st.close_all_connections(checkpoint=False)


async def test_a_failed_marker_write_is_retried(monkeypatch):
    """PR 111 council review: a failed end-marker write is retried, not
    taken as done."""
    import app.discord_client as dc

    monkeypatch.setattr(dc, "_SAVED_ROW_RETRY_DELAY", 0.01)
    key = ConversationKey(guild_id=1, channel_id=2, thread_id=None, user_id=3)
    create = AsyncMock(side_effect=[RuntimeError("locked")] * 7 + [5])
    bot = SimpleNamespace(storage=SimpleNamespace(
        find_llm_session_id=AsyncMock(return_value=None), create_llm_session=create))
    bot._store_route_end_marker = (
        lambda *a, **k: BBSBot._store_route_end_marker(bot, *a, **k))
    BBSBot._end_saved_row_in_background(bot, key, "1:2:0:3#x", time.time())
    await _drain_end_writes()
    assert create.await_count == 8


async def test_a_hushed_session_stays_hushed_when_its_row_lookup_fails():
    """PR 111 council review: a failed lookup does not unhush the user;
    the hush is kept in a new session with none of the old conversation."""
    now = time.time()
    item = {
        "guild_id": 1, "channel_id": 2, "thread_id": None, "user_id": 3,
        "session_channel_id": 2, "instance_id": "abc123", "session_id": None,
        "started_at": now - 600, "last_active_at": now - 10, "hush": True,
        "history": [{"role": "user", "content": "old"}],
    }
    fake = _restore_fake(json.dumps({"saved_at": now, "sessions": [item], "reactions": {}}))
    fake.storage.find_llm_session_id = AsyncMock(side_effect=RuntimeError("locked"))
    fake._route_ended_at = {}
    fake._mark_route_ended = lambda *a, **k: None
    fake._note_previous_conversation_end = lambda *a: None
    fake._end_saved_row_in_background = lambda *a, **k: None
    await BBSBot._restore_runtime_state(fake)
    key = ConversationKey(guild_id=1, channel_id=2, thread_id=None, user_id=3)
    s = fake._sessions[key]
    assert s.hush is True and s.history == [] and s.instance_id != "abc123"


async def test_a_shared_thread_keeps_its_hushed_members_when_the_end_check_fails(tmp_path, monkeypatch):
    """PR 111 council review: per-member hush in a shared thread survives a
    failed end check, in a new session with nothing of the old one."""
    import app.discord_client as dc
    from app.storage import Storage

    monkeypatch.setattr(dc, "_SAVED_ROW_RETRY_DELAY", 0.01)
    st = Storage(str(tmp_path / "t.db"))
    await st.init()
    try:
        key = ConversationKey(guild_id=1, channel_id=2, thread_id=5, user_id=0)
        sid = await st.create_llm_session(9, 1, 5, conversation_id=f"{key.to_db_string()}#th1")
        now = time.time()
        item = {
            "guild_id": 1, "channel_id": 2, "thread_id": 5, "user_id": 0,
            "session_channel_id": 5, "instance_id": "th1", "session_id": None,
            "started_at": now - 600, "last_active_at": now - 10,
            "hushed_users": [42], "history": [{"role": "user", "content": "old"}],
        }
        bot = _restore_bot(st)
        bot.storage.get_runtime_kv = AsyncMock(return_value=json.dumps(
            {"saved_at": now, "sessions": [item], "reactions": {}}))
        bot.storage.llm_session_has_ended = AsyncMock(side_effect=RuntimeError("locked"))
        await BBSBot._restore_runtime_state(bot)
        s = bot._sessions[key]
        assert s.hushed_users == {42} and s.history == [] and s.instance_id != "th1"
        await _drain_end_writes()
        assert await st.llm_session_has_ended(1, sid) is True
    finally:
        await st.close_all_connections(checkpoint=False)


async def test_the_cap_ignores_a_retired_instances_late_open_row(tmp_path):
    """#100 item 5: an open row of a retired instance that started after
    this process's end does not move the boundary; with no cap it does."""
    from app.storage import Storage
    from app.discord_client import _iso_utc

    st = Storage(str(tmp_path / "t.db"))
    await st.init()
    try:
        route = "1:2:0:3"
        cap = time.time() - 60
        await st.create_llm_session(3, 1, 2, conversation_id=f"{route}#late")
        capped = await st.last_route_activity_before(
            1, route, f"{route}#new", instance_not_after=_iso_utc(cap))
        uncapped = await st.last_route_activity_before(1, route, f"{route}#new")
        assert capped is None
        assert uncapped is not None and uncapped > _iso_utc(cap)
    finally:
        await st.close_all_connections(checkpoint=False)


async def test_an_estimated_end_bounds_recall_without_capping_activity():
    """PR 111 council review: a snapshot-time end (restart) bounds recall
    while the database has nothing, but never caps later stored activity."""
    lookup = AsyncMock(return_value=None)
    bot = _end_bot(lookup)
    s = _Session(channel_id=2)
    est = s.started_at - 30
    BBSBot._mark_route_ended(bot, _KEY, est, observed=False)
    got = await bot._previous_conversation_end(_KEY, s, 1, "1:2:0:3#new")
    assert lookup.await_args.kwargs["instance_not_after"] is None
    assert got is not None and got.timestamp() == pytest.approx(est)


async def test_an_ended_row_keeps_the_hush(tmp_path):
    """PR 111 council review: a /hush after the snapshot also ends the
    adopted row, so an ended row keeps the hush (the conversation is not
    restored)."""
    from app.storage import Storage

    st = Storage(str(tmp_path / "t.db"))
    await st.init()
    try:
        key = ConversationKey(guild_id=1, channel_id=2, thread_id=None, user_id=3)
        sid = await st.create_llm_session(3, 1, 2, conversation_id=f"{key.to_db_string()}#abc123")
        await st.end_llm_session(sid)
        now = time.time()
        item = {
            "guild_id": 1, "channel_id": 2, "thread_id": None, "user_id": 3,
            "session_channel_id": 2, "instance_id": "abc123", "session_id": None,
            "started_at": now - 600, "last_active_at": now - 10, "hush": True,
            "history": [{"role": "user", "content": "old"}],
        }
        bot = _restore_bot(st)
        bot.storage.get_runtime_kv = AsyncMock(return_value=json.dumps(
            {"saved_at": now, "sessions": [item], "reactions": {}}))
        await BBSBot._restore_runtime_state(bot)
        s = bot._sessions[key]
        assert s.hush is True and s.history == [] and s.instance_id != "abc123"
    finally:
        await st.close_all_connections(checkpoint=False)


@pytest.mark.parametrize("reset_after", [True, False])
async def test_a_rowless_session_reset_during_shutdown_stays_reset(tmp_path, reset_after):
    """PR 111 council review: a saved session whose insert failed has no
    row; a reset of it stores only an end marker. Restore finds that
    marker, later than the session's last activity, and does not bring the
    conversation back. With nothing later on the route it is restored."""
    from app.storage import Storage

    st = Storage(str(tmp_path / "t.db"))
    await st.init()
    try:
        key = ConversationKey(guild_id=1, channel_id=2, thread_id=None, user_id=3)
        now = time.time()
        if reset_after:
            await st.create_llm_session(
                3, 1, 2, conversation_id=f"{key.to_db_string()}#reset-1",
                ended_at=_iso_utc(now - 5))
        item = {
            "guild_id": 1, "channel_id": 2, "thread_id": None, "user_id": 3,
            "session_channel_id": 2, "instance_id": "abc123", "session_id": None,
            "started_at": now - 600, "last_active_at": now - 10,
            "history": [{"role": "user", "content": "old"}],
        }
        bot = _restore_bot(st)
        bot.storage.get_runtime_kv = AsyncMock(return_value=json.dumps(
            {"saved_at": now, "sessions": [item], "reactions": {}}))
        await BBSBot._restore_runtime_state(bot)
        if reset_after:
            assert key not in bot._sessions
        else:
            assert bot._sessions[key].history == [{"role": "user", "content": "old"}]
    finally:
        await st.close_all_connections(checkpoint=False)


async def test_an_expired_session_whose_lookup_fails_is_ended_as_an_estimate(tmp_path, monkeypatch):
    """PR 111 council review: a session that expired while the bot was
    down and whose row lookup fails gets its row ended in the background,
    with its last activity recorded as an estimated end, not a cap."""
    import app.discord_client as dc
    from app.storage import Storage

    monkeypatch.setattr(dc, "_SAVED_ROW_RETRY_DELAY", 0.01)
    st = Storage(str(tmp_path / "t.db"))
    await st.init()
    try:
        key = ConversationKey(guild_id=1, channel_id=2, thread_id=None, user_id=3)
        sid = await st.create_llm_session(3, 1, 2, conversation_id=f"{key.to_db_string()}#old1")
        now = time.time()
        item = {
            "guild_id": 1, "channel_id": 2, "thread_id": None, "user_id": 3,
            "session_channel_id": 2, "instance_id": "old1", "session_id": None,
            "started_at": now - 9000, "last_active_at": now - 300, "history": [],
        }
        calls = {"n": 0}

        async def flaky_find(*a):
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("locked")
            return await st.find_llm_session_id(*a)

        bot = _restore_bot(st, flaky_find)
        bot._session_timeout_seconds = lambda: 60
        bot.storage.get_runtime_kv = AsyncMock(return_value=json.dumps(
            {"saved_at": now, "sessions": [item], "reactions": {}}))
        await BBSBot._restore_runtime_state(bot)
        assert key not in bot._sessions
        assert bot._route_estimated_end_at[key] == pytest.approx(now - 300)
        assert key not in bot._route_ended_at
        await _drain_end_writes()
        assert await st.llm_session_has_ended(1, sid) is True
    finally:
        await st.close_all_connections(checkpoint=False)


async def test_an_open_row_inserted_after_a_reset_is_not_restored(tmp_path):
    """PR 111 council review: a turn still running after a reset of a
    rowless session can insert the retired instance's row. Restore adopts
    that open row, but the reset marker after the session's last activity
    keeps the conversation from coming back."""
    from app.storage import Storage

    st = Storage(str(tmp_path / "t.db"))
    await st.init()
    try:
        key = ConversationKey(guild_id=1, channel_id=2, thread_id=None, user_id=3)
        now = time.time()
        await st.create_llm_session(
            3, 1, 2, conversation_id=f"{key.to_db_string()}#reset-1",
            ended_at=_iso_utc(now - 5))
        sid = await st.create_llm_session(3, 1, 2, conversation_id=f"{key.to_db_string()}#abc123")
        item = {
            "guild_id": 1, "channel_id": 2, "thread_id": None, "user_id": 3,
            "session_channel_id": 2, "instance_id": "abc123", "session_id": None,
            "started_at": now - 600, "last_active_at": now - 10,
            "history": [{"role": "user", "content": "old"}],
        }
        fake = _restore_fake(json.dumps({"saved_at": now, "sessions": [item], "reactions": {}}))
        fake.storage.find_llm_session_id = st.find_llm_session_id
        fake.storage.llm_session_has_ended = st.llm_session_has_ended
        fake.storage.last_route_activity_before = st.last_route_activity_before
        await BBSBot._restore_runtime_state(fake)
        assert key not in fake._sessions
        # The adopted open row is ended in the background.
        assert fake.background_ends and fake.background_ends[0][1]["session_id"] == sid
    finally:
        await st.close_all_connections(checkpoint=False)


async def test_a_failed_route_check_fails_closed_and_persists_the_end():
    """PR 111 council review: when the route check of a rowless saved
    session fails, the session is not restored and its end is still
    written in the background, whatever the clock says."""
    now = time.time()
    item = {
        "guild_id": 1, "channel_id": 2, "thread_id": None, "user_id": 3,
        "session_channel_id": 2, "instance_id": "abc123", "session_id": None,
        "started_at": now - 600, "last_active_at": now + 60,  # clock stepped back
        "history": [{"role": "user", "content": "old"}],
    }
    fake = _restore_fake(json.dumps({"saved_at": now, "sessions": [item], "reactions": {}}))
    fake.storage.last_route_activity_before = AsyncMock(side_effect=RuntimeError("locked"))
    await BBSBot._restore_runtime_state(fake)
    key = ConversationKey(guild_id=1, channel_id=2, thread_id=None, user_id=3)
    assert key not in fake._sessions
    assert len(fake.background_ends) == 1


def test_an_observed_end_outlives_the_grace_window_as_a_cap():
    """PR 111 council review: a session that starts after the recall grace
    window still gets the reset's end as the cap on a retired turn's late
    writes; another route's end does not sweep it."""
    bot = object.__new__(BBSBot)
    other = ConversationKey(guild_id=1, channel_id=9, thread_id=None, user_id=3)
    reset_at = time.time() - 700
    BBSBot._mark_route_ended(bot, _KEY, reset_at)
    BBSBot._mark_route_ended(bot, other)  # sweeps ends past the grace window
    s = _Session(channel_id=2)
    BBSBot._note_previous_conversation_end(bot, _KEY, s)
    assert s.prev_end_cap == pytest.approx(reset_at)


def test_an_estimated_end_after_the_start_falls_back_to_the_start():
    """PR 111 council review: with the clock stepped back across a restart,
    a snapshot time later than the session's start still bounds recall,
    at the start."""
    bot = object.__new__(BBSBot)
    s = _Session(channel_id=2)
    BBSBot._mark_route_ended(bot, _KEY, s.started_at + 60, observed=False)
    BBSBot._note_previous_conversation_end(bot, _KEY, s)
    assert s.prev_session_ended_at == pytest.approx(s.started_at)
    assert s.prev_end_cap is None


def test_a_hush_placeholder_keeps_the_routes_end():
    """PR 111 council review: a placeholder /hush creates takes the route's
    end, so it still bounds recall after the route map drops it."""
    bot = object.__new__(BBSBot)
    bot._sessions = {}
    thread = ConversationKey(guild_id=1, channel_id=2, thread_id=5, user_id=0)
    est = time.time() - 30
    BBSBot._mark_route_ended(bot, thread, est, observed=False)
    BBSBot._hush_user_sessions(bot, 1, 42, thread)
    assert bot._sessions[thread].prev_session_ended_at == pytest.approx(est)


# --- #100, PR 111 final review: end writes are awaited at shutdown ----------

import app.discord_client as dc  # noqa: E402

async def test_shutdown_waits_for_a_background_end_write():
    gate = asyncio.Event()
    written = []

    async def write():
        await gate.wait()
        written.append("end")

    t = asyncio.ensure_future(write())
    dc._PENDING_END_WRITES.add(t)
    t.add_done_callback(dc._PENDING_END_WRITES.discard)
    asyncio.get_running_loop().call_later(0.05, gate.set)
    assert await dc._drain_pending_end_writes(timeout=5) == 0
    assert written == ["end"] and not dc._PENDING_END_WRITES


async def test_shutdown_waits_for_an_end_write_started_while_waiting():
    written = []

    async def second():
        # Still running when the first write ends, so a drain that waited
        # only for the writes it saw first would return before this one.
        await asyncio.sleep(0.05)
        written.append("second")

    async def first():
        await asyncio.sleep(0.02)
        t2 = asyncio.ensure_future(second())
        dc._PENDING_END_WRITES.add(t2)
        t2.add_done_callback(dc._PENDING_END_WRITES.discard)

    t = asyncio.ensure_future(first())
    dc._PENDING_END_WRITES.add(t)
    t.add_done_callback(dc._PENDING_END_WRITES.discard)
    assert await dc._drain_pending_end_writes(timeout=5) == 0
    assert written == ["second"]


async def test_shutdown_cancels_an_end_write_that_cannot_finish(caplog):
    never = asyncio.Event()

    async def stuck():
        await never.wait()

    t = asyncio.ensure_future(stuck())
    dc._PENDING_END_WRITES.add(t)
    t.add_done_callback(dc._PENDING_END_WRITES.discard)
    with caplog.at_level("WARNING"):
        assert await dc._drain_pending_end_writes(timeout=0.05) == 1
    assert t.cancelled()
    assert "did not finish before shutdown" in caplog.text


async def test_close_finishes_end_writes_before_storage_closes(monkeypatch):
    from unittest.mock import AsyncMock
    from app import cost_audit

    order = []
    gate = asyncio.Event()

    async def write():
        await gate.wait()
        order.append("end written")

    class Store:
        async def close_all_connections(self):
            order.append("storage closed")

    t = asyncio.ensure_future(write())
    dc._PENDING_END_WRITES.add(t)
    t.add_done_callback(dc._PENDING_END_WRITES.discard)
    bot = dc.BBSBot.__new__(dc.BBSBot)
    bot._embedding_service = None
    bot._repo_visibility_heal_task = None
    bot.storage = Store()
    monkeypatch.setattr(cost_audit, "shutdown", AsyncMock())
    parent = next(c for c in dc.BBSBot.__mro__[1:] if "close" in c.__dict__)
    monkeypatch.setattr(parent, "close", AsyncMock())
    closing = asyncio.ensure_future(dc.BBSBot.close(bot))
    await asyncio.sleep(0.02)
    assert order == []
    gate.set()
    await closing
    assert order == ["end written", "storage closed"]



# --- #100, PR 111 final review: a reset during shutdown is not undone ------

def _saved_item(now, sid, **extra):
    item = {
        "guild_id": 1, "channel_id": 2, "thread_id": None, "user_id": 3,
        "session_channel_id": 2, "instance_id": "abc123", "session_id": sid,
        "started_at": now - 600, "last_active_at": now - 10,
        "history": [{"role": "user", "content": "old"}],
    }
    item.update(extra)
    return item


async def _saved_with_row(tmp_path):
    from app.storage import Storage

    st = Storage(str(tmp_path / "t.db"))
    await st.init()
    key = ConversationKey(guild_id=1, channel_id=2, thread_id=None, user_id=3)
    sid = await st.create_llm_session(3, 1, 2, conversation_id=f"{key.to_db_string()}#abc123")
    return st, key, sid


async def test_a_reset_after_the_snapshot_is_not_undone_on_restore(tmp_path):
    st, key, sid = await _saved_with_row(tmp_path)
    try:
        now = time.time()
        # The reset during shutdown ended the row and stored its marker.
        await st.end_llm_session(sid, ended_at=_iso_utc(now - 2))
        await st.create_llm_session(3, 1, 2, conversation_id=f"{key.to_db_string()}#reset-1",
                                    ended_at=_iso_utc(now - 2))
        fake = _restore_fake(json.dumps({"saved_at": now, "sessions": [_saved_item(now, sid)],
                                         "reactions": {}}))
        fake.storage.route_reset_after = st.route_reset_after
        await BBSBot._restore_runtime_state(fake)
        assert key not in fake._sessions
        # Its row is ended in the background too, in case the reset's own
        # end write failed (PR 114 council review).
        assert len(fake.background_ends) == 1
        assert fake.background_ends[0][1]["session_id"] == sid
    finally:
        await st.close_all_connections(checkpoint=False)


async def test_a_hush_after_the_snapshot_is_still_restored_hushed(tmp_path):
    st, key, sid = await _saved_with_row(tmp_path)
    try:
        now = time.time()
        await st.end_llm_session(sid, ended_at=_iso_utc(now - 2))  # /hush: no marker
        fake = _restore_fake(json.dumps({"saved_at": now, "sessions": [
            _saved_item(now, sid, hushed_users=[3])], "reactions": {}}))
        fake.storage.route_reset_after = st.route_reset_after
        await BBSBot._restore_runtime_state(fake)
        assert fake._sessions[key].session_id == sid
        assert fake._sessions[key].hushed_users == {3}
        assert fake._sessions[key].history
    finally:
        await st.close_all_connections(checkpoint=False)


async def test_a_reset_before_the_saved_activity_does_not_block_restore(tmp_path):
    st, key, sid = await _saved_with_row(tmp_path)
    try:
        now = time.time()
        await st.create_llm_session(3, 1, 2, conversation_id=f"{key.to_db_string()}#reset-1",
                                    ended_at=_iso_utc(now - 900))
        fake = _restore_fake(json.dumps({"saved_at": now, "sessions": [_saved_item(now, sid)],
                                         "reactions": {}}))
        fake.storage.route_reset_after = st.route_reset_after
        await BBSBot._restore_runtime_state(fake)
        assert fake._sessions[key].session_id == sid
    finally:
        await st.close_all_connections(checkpoint=False)


async def test_a_failed_reset_check_fails_closed_and_keeps_the_hush():
    now = time.time()
    fake = _restore_fake(json.dumps({"saved_at": now, "sessions": [
        _saved_item(now, 55, hushed_users=[3])], "reactions": {}}))
    fake.storage.find_llm_session_id = AsyncMock(return_value=55)
    fake.storage.route_reset_after = AsyncMock(side_effect=RuntimeError("locked"))
    await BBSBot._restore_runtime_state(fake)
    key = ConversationKey(guild_id=1, channel_id=2, thread_id=None, user_id=3)
    assert not fake._sessions[key].history and fake._sessions[key].hushed_users == {3}
    assert len(fake.background_ends) == 1


async def test_route_reset_after_is_scoped_to_its_server_and_route(tmp_path):
    from app.storage import Storage

    st = Storage(str(tmp_path / "t.db"))
    await st.init()
    try:
        now = time.time()
        await st.create_llm_session(3, 9, 2, conversation_id="g1:c2:u3#reset-1",
                                    ended_at=_iso_utc(now))
        await st.create_llm_session(3, 1, 2, conversation_id="g1:c2:u33#reset-1",
                                    ended_at=_iso_utc(now))
        assert not await st.route_reset_after(1, "g1:c2:u3", _iso_utc(now - 60))
        assert await st.route_reset_after(9, "g1:c2:u3", _iso_utc(now - 60))
        assert not await st.route_reset_after(9, "g1:c2:u3", _iso_utc(now + 60))
    finally:
        await st.close_all_connections(checkpoint=False)


def test_a_reset_that_ends_a_row_also_stores_its_reset_marker():
    """The marker is what tells the reset from a /hush at restore. The
    command is a nested slash-command callback, so this reads its source."""
    import inspect
    src = inspect.getsource(BBSBot)
    i = src.index("if old is not None and old.session_id is not None:")
    j = src.index('"Could not record the end of session %s on reset"', i)
    block = src[i:j]
    # The marker is stored before the row is ended (PR 114 review): with
    # only the end stored, a restart would read it as a /hush.
    assert block.index("await _store_reset_marker()") < block.index("self.storage.end_llm_session(")
    helper = src[src.index("async def _store_reset_marker()"):i]
    assert 'kind="reset"' in helper


def test_admin_restart_and_shutdown_drain_end_writes_before_storage_closes():
    """PR 114 council review: both non-supervised paths wait for the
    conversation-end writes before their first close_all_connections."""
    import inspect
    src = inspect.getsource(BBSBot)
    for marker in ("# Graceful path (non-supervised): close resources then spawn/exec",
                   "async def _do_shutdown():"):
        at = src.index(marker)
        assert src.index("await _drain_pending_end_writes()", at) < src.index(
            "await self.storage.close_all_connections()", at)



# --- #100, PR 114 review follow-ups -----------------------------------------

async def test_shutdown_drain_waits_for_an_insert_whose_caller_was_cancelled():
    """The end a cancelled reset leaves to the pending insert runs before
    storage closes: the insert itself is waited for (PR 114 review)."""
    gate = asyncio.Event()

    async def insert():
        await gate.wait()
        return 77

    s = _Session(channel_id=2)
    s.row_pending = asyncio.ensure_future(insert())
    storage = SimpleNamespace(end_llm_session=AsyncMock())
    ended = time.time() - 5
    waiter = asyncio.ensure_future(BBSBot._settle_pending_row(s, storage, ended))
    await asyncio.sleep(0)
    waiter.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiter
    assert s.row_pending in dc._PENDING_END_WRITES
    asyncio.get_running_loop().call_later(0.05, gate.set)
    assert await dc._drain_pending_end_writes(timeout=5) == 0
    storage.end_llm_session.assert_awaited_once_with(77, ended_at=_iso_utc(ended))
    await asyncio.sleep(0)
    assert not dc._PENDING_END_WRITES


async def test_an_insert_done_as_its_caller_is_cancelled_still_gets_one_end():
    """PR 117 council: the insert finishes on the same loop turn the caller
    is cancelled. The end is scheduled at once (not by a done callback that
    runs a turn later), drained before close, and written once."""
    loop = asyncio.get_running_loop()
    s = _Session(channel_id=2)
    s.row_pending = loop.create_future()
    storage = SimpleNamespace(end_llm_session=AsyncMock())
    ended = time.time() - 5
    waiter = asyncio.ensure_future(BBSBot._settle_pending_row(s, storage, ended))
    await asyncio.sleep(0)
    s.row_pending.set_result(78)
    waiter.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiter
    assert s.row_pending.done()
    assert await dc._drain_pending_end_writes(timeout=5) == 0
    storage.end_llm_session.assert_awaited_once_with(78, ended_at=_iso_utc(ended))
    await asyncio.sleep(0)
    assert not {t for t in dc._PENDING_END_WRITES if not t.done()}


async def test_privacy_delete_keeps_shared_route_markers_without_the_member(tmp_path):
    from app.storage import SHARED_ROUTE_MARKERS_ANONYMIZE_SQL, Storage

    st = Storage(str(tmp_path / "t.db"))
    await st.init()
    try:
        at = "2026-12-01T12:00:00.000000Z"
        thread_route = "1:2:9:0"
        own_route = "1:2:0:5"
        await st.create_llm_session(5, 1, 9, conversation_id=f"{thread_route}#reset-a1", ended_at=at)
        await st.create_llm_session(5, 1, 9, conversation_id=f"{thread_route}#end-b2", ended_at=at)
        await st.create_llm_session(5, 1, 9, conversation_id=f"{thread_route}#inst1")
        await st.create_llm_session(5, 1, 2, conversation_id=f"{own_route}#reset-c3", ended_at=at)
        await st.create_llm_session(6, 1, 9, conversation_id=f"{thread_route}#reset-d4", ended_at=at)
        async with st.get_connection() as db:
            await db.execute(SHARED_ROUTE_MARKERS_ANONYMIZE_SQL, ("5",))
            await db.execute("DELETE FROM llm_sessions WHERE user_id = ?", ("5",))
            await db.commit()
            cur = await db.execute("SELECT user_id, conversation_id FROM llm_sessions ORDER BY conversation_id")
            rows = [tuple(map(str, r)) for r in await cur.fetchall()]
        assert rows == [
            ("0", f"{thread_route}#end-b2"),
            ("0", f"{thread_route}#reset-a1"),
            ("6", f"{thread_route}#reset-d4"),
        ]
        assert await st.route_reset_after(1, thread_route, "2026-12-01T11:00:00.000000Z")
        assert not await st.route_reset_after(1, own_route, "2026-12-01T11:00:00.000000Z")
    finally:
        await st.close_all_connections(checkpoint=False)


def test_privacy_delete_runs_the_marker_rule_before_deleting_sessions():
    import inspect
    src = inspect.getsource(BBSBot)
    at = src.index("async def _delete_member_data(")
    assert src.index("SHARED_ROUTE_MARKERS_ANONYMIZE_SQL, (str(user_id),)", at) < src.index(
        '"DELETE FROM llm_sessions WHERE user_id = ?"', at)


async def test_a_saved_row_end_job_is_recorded_and_cleared(tmp_path):
    from app.storage import Storage

    st = Storage(str(tmp_path / "t.db"))
    await st.init()
    try:
        key = ConversationKey(guild_id=1, channel_id=2, thread_id=None, user_id=3)
        sid = await st.create_llm_session(3, 1, 2, conversation_id=f"{key.to_db_string()}#abc")
        fake = SimpleNamespace(storage=st, _row_end_job_records=[])
        ended = time.time() - 60
        BBSBot._end_saved_row_in_background(fake, key, f"{key.to_db_string()}#abc", ended, session_id=sid)
        await asyncio.gather(*fake._row_end_job_records)
        jobs = await st.list_runtime_kv(dc._ROW_END_JOB_PREFIX)
        assert len(jobs) == 1 and json.loads(jobs[0][1])["session_id"] == sid
        assert await dc._drain_pending_end_writes(timeout=5) == 0
        assert await st.list_runtime_kv(dc._ROW_END_JOB_PREFIX) == []
        assert await st.llm_session_has_ended(1, sid)
    finally:
        await st.close_all_connections(checkpoint=False)


async def test_an_unfinished_row_end_job_is_resumed_at_startup(tmp_path):
    from app.storage import Storage

    st = Storage(str(tmp_path / "t.db"))
    await st.init()
    try:
        job = {"guild_id": 1, "channel_id": 2, "thread_id": 9, "user_id": 0,
               "conversation_id": "1:2:9:0#abc", "ended_at": 1000.5, "session_id": 44}
        await st.set_runtime_kv(f"{dc._ROW_END_JOB_PREFIX}j1", json.dumps(job))
        await st.set_runtime_kv(f"{dc._ROW_END_JOB_PREFIX}bad", "not json")
        await st.set_runtime_kv("other", "x")
        fake = _restore_fake("")
        fake.storage.list_runtime_kv = st.list_runtime_kv
        fake.storage.del_runtime_kv = st.del_runtime_kv
        await BBSBot._restore_runtime_state(fake)
        assert len(fake.background_ends) == 1
        args, kwargs = fake.background_ends[0]
        assert args[0] == ConversationKey(guild_id=1, channel_id=2, thread_id=9, user_id=0)
        assert args[1:] == ("1:2:9:0#abc", 1000.5)
        assert kwargs == {"session_id": 44, "job_id": "j1"}
        # The unreadable job is dropped; other keys are untouched.
        assert [k for k, _ in await st.list_runtime_kv(dc._ROW_END_JOB_PREFIX)] == [
            f"{dc._ROW_END_JOB_PREFIX}j1"]
        assert await st.get_runtime_kv("other") == "x"
        assert fake._row_end_job_records is None
    finally:
        await st.close_all_connections(checkpoint=False)


async def test_end_jobs_are_recorded_before_the_snapshot_is_dropped():
    """A session not restored has its end job stored before the snapshot
    that names it goes (PR 114 review)."""
    order = []
    now = time.time()
    fake = _restore_fake(json.dumps({"saved_at": now, "sessions": [_saved_item(now, 12)],
                                     "reactions": {}}))
    fake.storage.route_reset_after = AsyncMock(side_effect=RuntimeError("db"))
    fake.storage.list_runtime_kv = AsyncMock(return_value=[])

    async def set_kv(k, v):
        await asyncio.sleep(0.01)
        order.append(("set", k.split(":")[0]))

    async def del_kv(k):
        order.append(("del", k))

    fake.storage.set_runtime_kv = set_kv
    fake.storage.del_runtime_kv = del_kv
    fake.storage.end_llm_session = AsyncMock()
    fake._store_route_end_marker = AsyncMock()
    fake._end_saved_row_in_background = (
        lambda *a, **k: BBSBot._end_saved_row_in_background(fake, *a, **k))
    await BBSBot._restore_runtime_state(fake)
    assert order.index(("set", "row_end_job")) < order.index(("del", "bot_state"))
    assert await dc._drain_pending_end_writes(timeout=5) == 0


async def test_privacy_delete_removes_only_the_members_row_end_jobs(tmp_path):
    """PR 117 review: a member's unfinished row-end jobs name them, so
    /privacy delete removes them, across servers like the rest of the delete.
    Other members' jobs, shared thread jobs (user 0) and other keys stay."""
    from app.storage import ROW_END_JOBS_DELETE_SQL, Storage, row_end_jobs_delete_args

    st = Storage(str(tmp_path / "t.db"))
    await st.init()
    try:
        p = dc._ROW_END_JOB_PREFIX

        def job(guild, user, route):
            return json.dumps({"guild_id": guild, "channel_id": 2, "thread_id": None, "user_id": user,
                               "conversation_id": f"{route}#x", "ended_at": 1.0, "session_id": None})

        await st.set_runtime_kv(f"{p}a", job(1, 5, "1:2:0:5"))
        await st.set_runtime_kv(f"{p}b", job(0, 5, "0:7:0:5"))   # a DM, another scope
        await st.set_runtime_kv(f"{p}c", job(1, 6, "1:2:0:6"))
        await st.set_runtime_kv(f"{p}d", job(1, 0, "1:2:9:0"))
        await st.set_runtime_kv(f"{p}e", "not json")
        await st.set_runtime_kv("bot_state", job(1, 5, "1:2:0:5"))
        async with st.get_connection() as db:
            await db.execute(ROW_END_JOBS_DELETE_SQL, row_end_jobs_delete_args(5))
            await db.commit()
        assert [k for k, _ in await st.list_runtime_kv(p)] == [f"{p}c", f"{p}d", f"{p}e"]
        assert await st.get_runtime_kv("bot_state") is not None
    finally:
        await st.close_all_connections(checkpoint=False)


def test_privacy_delete_removes_row_end_jobs_in_its_transaction():
    import inspect
    src = inspect.getsource(BBSBot)
    at = src.index("async def _delete_member_data(")
    assert src.index("ROW_END_JOBS_DELETE_SQL, row_end_jobs_delete_args(user_id)", at) < src.index(
        "await db.commit()", at)


async def test_a_running_row_end_job_writes_nothing_after_privacy_delete(tmp_path, monkeypatch):
    """PR 117 review: a job running (or resumed) when the member deletes
    their data stops, instead of storing an end marker with their id."""
    import functools
    from app.storage import ROW_END_JOBS_DELETE_SQL, Storage, row_end_jobs_delete_args

    monkeypatch.setattr(dc, "_SAVED_ROW_RETRY_DELAY", 0.01)
    st = Storage(str(tmp_path / "t.db"))
    await st.init()
    try:
        key = ConversationKey(guild_id=1, channel_id=2, thread_id=None, user_id=5)
        fake = SimpleNamespace(storage=st, _row_end_job_records=[])
        fake._store_route_end_marker = functools.partial(BBSBot._store_route_end_marker, fake)
        real_find = st.find_llm_session_id
        calls = []

        async def find(*a, **k):
            calls.append(1)
            if len(calls) == 1:
                # The member deletes their data while the end write fails.
                async with st.get_connection() as db:
                    await db.execute(ROW_END_JOBS_DELETE_SQL, row_end_jobs_delete_args(5))
                    await db.commit()
                raise RuntimeError("database is locked")
            return await real_find(*a, **k)

        st.find_llm_session_id = find
        BBSBot._end_saved_row_in_background(fake, key, f"{key.to_db_string()}#abc", time.time() - 60)
        assert await dc._drain_pending_end_writes(timeout=5) == 0
        async with st.get_connection() as db:
            cur = await db.execute("SELECT COUNT(*) FROM llm_sessions WHERE user_id = '5'")
            assert (await cur.fetchone())[0] == 0
        assert await st.list_runtime_kv(dc._ROW_END_JOB_PREFIX) == []
        assert len(calls) == 1
    finally:
        await st.close_all_connections(checkpoint=False)


async def _privacy_delete_rows(st, user_id):
    """The parts of /privacy delete that touch row-end jobs and sessions."""
    from app.storage import ROW_END_JOBS_DELETE_SQL, SHARED_ROUTE_MARKERS_ANONYMIZE_SQL, row_end_jobs_delete_args

    async with dc._privacy_write_lock(user_id):
        dc._PRIVACY_DELETE_GEN[user_id] = dc._PRIVACY_DELETE_GEN.get(user_id, 0) + 1
        async with st.get_connection() as db:
            await db.execute(SHARED_ROUTE_MARKERS_ANONYMIZE_SQL, (str(user_id),))
            await db.execute(ROW_END_JOBS_DELETE_SQL, row_end_jobs_delete_args(user_id))
            await db.execute("DELETE FROM llm_sessions WHERE user_id = ?", (str(user_id),))
            await db.commit()


def test_privacy_delete_bumps_the_generation_before_deleting():
    import inspect
    src = inspect.getsource(BBSBot)
    at = src.index("async def _delete_member_data(")
    lock = src.index("async with _privacy_write_lock(int(user_id)):", at)
    assert lock < src.index("_privacy_gate.mark_deleted(int(user_id))", at) < src.index(
        '"DELETE FROM llm_messages WHERE user_id = ?"', at)


async def test_a_job_whose_record_failed_still_stops_after_privacy_delete(tmp_path, monkeypatch):
    """PR 117 council: with no runtime_kv record, the delete cannot remove
    the job, so the in-process generation must stop it."""
    import functools
    from app.storage import Storage

    monkeypatch.setattr(dc, "_SAVED_ROW_RETRY_DELAY", 0.01)
    st = Storage(str(tmp_path / "t.db"))
    await st.init()
    try:
        key = ConversationKey(guild_id=1, channel_id=2, thread_id=None, user_id=41)
        fake = SimpleNamespace(storage=st, _row_end_job_records=[])
        fake._store_route_end_marker = functools.partial(BBSBot._store_route_end_marker, fake)
        real_set = st.set_runtime_kv

        async def no_record(k, v):
            raise RuntimeError("disk full")

        st.set_runtime_kv = no_record
        calls, deletes = [], []

        async def find(*a, **k):
            calls.append(1)
            if len(calls) == 1:
                # The delete queues on the member's lock the job holds.
                deletes.append(asyncio.ensure_future(_privacy_delete_rows(st, 41)))
                raise RuntimeError("database is locked")
            return None

        st.find_llm_session_id = find
        BBSBot._end_saved_row_in_background(fake, key, f"{key.to_db_string()}#abc", time.time() - 60)
        assert await dc._drain_pending_end_writes(timeout=5) == 0
        await deletes[0]
        st.set_runtime_kv = real_set
        async with st.get_connection() as db:
            cur = await db.execute("SELECT COUNT(*) FROM llm_sessions WHERE user_id = '41'")
            assert (await cur.fetchone())[0] == 0
        assert len(calls) == 1
    finally:
        await st.close_all_connections(checkpoint=False)


async def test_a_delete_during_the_marker_write_waits_and_removes_it(tmp_path, monkeypatch):
    """PR 117 council re-review: /privacy delete starts while the job is
    writing its marker. It waits for the member's lock, so the marker lands
    first and the delete removes it; nothing is left to clean up later."""
    import functools
    from app.storage import Storage

    monkeypatch.setattr(dc, "_SAVED_ROW_RETRY_DELAY", 0.01)
    st = Storage(str(tmp_path / "t.db"))
    await st.init()
    try:
        key = ConversationKey(guild_id=1, channel_id=2, thread_id=None, user_id=42)
        fake = SimpleNamespace(storage=st, _row_end_job_records=[])
        real_marker = functools.partial(BBSBot._store_route_end_marker, fake)
        deletes = []

        async def marker_while_deleting(*a, **k):
            deletes.append(asyncio.ensure_future(_privacy_delete_rows(st, 42)))
            for _ in range(5):
                await asyncio.sleep(0)
            assert not deletes[0].done()  # waiting on the lock
            return await real_marker(*a, **k)

        fake._store_route_end_marker = marker_while_deleting

        async def find(*a, **k):
            return None

        st.find_llm_session_id = find
        BBSBot._end_saved_row_in_background(fake, key, f"{key.to_db_string()}#abc", time.time() - 60)
        assert await dc._drain_pending_end_writes(timeout=5) == 0
        await deletes[0]
        async with st.get_connection() as db:
            cur = await db.execute("SELECT COUNT(*) FROM llm_sessions WHERE user_id = '42'")
            assert (await cur.fetchone())[0] == 0
        assert await st.list_runtime_kv(dc._ROW_END_JOB_PREFIX) == []
    finally:
        await st.close_all_connections(checkpoint=False)


async def test_a_job_recorded_after_privacy_delete_is_not_stored(tmp_path):
    """PR 117 council re-review: the delete runs before the job's record
    write. The record sees the delete and stores nothing."""
    from app.storage import Storage

    st = Storage(str(tmp_path / "t.db"))
    await st.init()
    try:
        key = ConversationKey(guild_id=1, channel_id=2, thread_id=None, user_id=43)
        fake = SimpleNamespace(storage=st, _row_end_job_records=[])
        lock = dc._privacy_write_lock(43)
        await lock.acquire()  # the delete holds the lock first
        BBSBot._end_saved_row_in_background(fake, key, f"{key.to_db_string()}#abc", time.time() - 60)
        dc._PRIVACY_DELETE_GEN[43] = dc._PRIVACY_DELETE_GEN.get(43, 0) + 1
        lock.release()
        assert await asyncio.gather(*fake._row_end_job_records) == [False]
        assert await dc._drain_pending_end_writes(timeout=5) == 0
        assert await st.list_runtime_kv(dc._ROW_END_JOB_PREFIX) == []
        async with st.get_connection() as db:
            cur = await db.execute("SELECT COUNT(*) FROM llm_sessions WHERE user_id = '43'")
            assert (await cur.fetchone())[0] == 0
    finally:
        await st.close_all_connections(checkpoint=False)
