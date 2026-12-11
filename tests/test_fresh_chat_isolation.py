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
