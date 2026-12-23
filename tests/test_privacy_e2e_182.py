"""Ops #182 item 4: chat turns driven through on_message, end to end with a
real Storage, while /privacy delete runs. Nothing of the member's may be
stored once the delete has run, wherever the turn was paused."""
from __future__ import annotations

import asyncio
import logging
import re
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.config import AppConfig
from app.discord_client import BBSBot
from app.storage import Storage

MEMBER = 200
SECRET = "hunter2"


class _Channel:
    id = 555
    name = "dm"

    def __init__(self):
        self.sent = []

    async def send(self, *a, **k):
        self.sent.append(a[0] if a else k.get("content"))
        return SimpleNamespace(id=9000 + len(self.sent), edit=AsyncMock(), delete=AsyncMock())

    @asynccontextmanager
    async def typing(self):
        yield


@pytest.fixture
async def harness(tmp_path, monkeypatch):
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(
        "discord:\n  token: x\n  guild_id: 1\n"
        "app:\n  theme: {font_mono: a, base_bg: b, base_fg: c, accent1: d, accent2: e}\n"
        "llm: {}\n",
        encoding="utf-8",
    )
    st = Storage(str(tmp_path / "t.db"))
    await st.init()
    bot = BBSBot(AppConfig.load(str(cfg_file)), st)
    bot._connection.user = SimpleNamespace(id=999, display_name="CM", name="CM",
                                           mention="<@999>", bot=True)
    bot._tool_registry = None  # the legacy model path, one call per turn
    bot.help_entries = {}
    calls = {"gate": None, "entered": asyncio.Event()}

    async def complete(*a, **k):
        calls["entered"].set()
        if calls["gate"] is not None:
            await calls["gate"].wait()
        return "the reply"

    monkeypatch.setattr(bot.llm_client, "complete", complete)
    channel = _Channel()

    def message(content=f"<@999> remember my secret: {SECRET}", mid=7001):
        return SimpleNamespace(
            id=mid, author=SimpleNamespace(id=MEMBER, bot=False, name="m",
                                           display_name="m", mention=f"<@{MEMBER}>"),
            mentions=[bot._connection.user], guild=None, channel=channel,
            content=content, attachments=[], reference=None, stickers=[], embeds=[],
            reply=AsyncMock(), jump_url="x", created_at=None, type=None,
        )

    try:
        yield SimpleNamespace(bot=bot, st=st, calls=calls, message=message, channel=channel)
    finally:
        await st.close_all_connections(checkpoint=False)


async def _stored(st):
    async with st.get_connection() as db:
        async with db.execute("SELECT role, content FROM llm_messages WHERE user_id = ?",
                              (str(MEMBER),)) as c:
            msgs = await c.fetchall()
        async with db.execute("SELECT id FROM llm_sessions WHERE user_id = ?",
                              (str(MEMBER),)) as c:
            rows = await c.fetchall()
    return msgs, rows


async def _tables_holding_secret(st):
    """Every table with a text value that holds SECRET, so a late write to
    any table (not only the two _stored reads) fails the delete tests.
    FTS5 shadow tables are skipped for now (see ops #183)."""
    found = []
    async with st.get_connection() as db:
        async with db.execute("SELECT name FROM sqlite_master WHERE type='table'") as c:
            tables = [r[0] for r in await c.fetchall()
                      if not re.search(r"_fts_(data|idx|docsize|config|content)$", r[0])]
        for table in tables:
            async with db.execute(f'PRAGMA table_info("{table}")') as c:
                cols = [r[1] for r in await c.fetchall()]
            if not cols:
                continue
            where = " OR ".join(f'instr(CAST("{col}" AS TEXT), ?) > 0' for col in cols)
            async with db.execute(f'SELECT 1 FROM "{table}" WHERE {where} LIMIT 1',
                                  (SECRET,) * len(cols)) as c:
                if await c.fetchone():
                    found.append(table)
    return found


def _held_anywhere(bot) -> bool:
    return any(SECRET in str(h.get("content")) for s in bot._sessions.values() for h in s.history)


async def test_an_ordinary_turn_stores_both_messages(harness):
    """The harness itself: with no delete, the turn is stored and answered."""
    await harness.bot.on_message(harness.message())
    msgs, rows = await _stored(harness.st)
    assert [m[0] for m in msgs] == ["user", "assistant"] and len(rows) == 1
    # A reply can carry a random flourish (an emoji) after the text.
    assert any(s.startswith("the reply") for s in harness.channel.sent)
    assert "llm_messages" in await _tables_holding_secret(harness.st)


async def test_a_turn_paused_during_the_model_call(harness):
    harness.calls["gate"] = asyncio.Event()
    turn = asyncio.create_task(harness.bot.on_message(harness.message()))
    await asyncio.wait_for(harness.calls["entered"].wait(), 10)
    await harness.bot._delete_member_data(MEMBER)
    harness.calls["gate"].set()
    await asyncio.wait_for(turn, 20)
    assert await _stored(harness.st) == ([], [])
    assert await _tables_holding_secret(harness.st) == []
    assert not _held_anywhere(harness.bot)


async def test_a_turn_paused_during_session_creation(harness, monkeypatch):
    real = harness.st.create_llm_session
    paused, release = asyncio.Event(), asyncio.Event()

    async def create(*a, **k):
        paused.set()
        await release.wait()
        return await real(*a, **k)

    monkeypatch.setattr(harness.st, "create_llm_session", create)
    turn = asyncio.create_task(harness.bot.on_message(harness.message()))
    await asyncio.wait_for(paused.wait(), 10)
    delete = asyncio.create_task(harness.bot._delete_member_data(MEMBER))
    await asyncio.sleep(0.05)
    release.set()
    await asyncio.wait_for(asyncio.gather(turn, delete), 20)
    assert await _stored(harness.st) == ([], [])
    assert await _tables_holding_secret(harness.st) == []
    assert not _held_anywhere(harness.bot)


async def test_a_turn_queued_behind_another_when_the_delete_runs(harness):
    harness.calls["gate"] = asyncio.Event()
    first = asyncio.create_task(harness.bot.on_message(harness.message()))
    await asyncio.wait_for(harness.calls["entered"].wait(), 10)
    second = asyncio.create_task(harness.bot.on_message(
        harness.message(f"<@999> and again: {SECRET}", mid=7002)))
    await asyncio.sleep(0.05)  # the second waits for the conversation
    await harness.bot._delete_member_data(MEMBER)
    harness.calls["gate"].set()
    await asyncio.wait_for(asyncio.gather(first, second), 20)
    assert await _stored(harness.st) == ([], [])
    assert await _tables_holding_secret(harness.st) == []
    assert not _held_anywhere(harness.bot)


async def test_privacy_delete_removes_the_members_retrieval_index_rows(harness):
    """The retrieval index holds raw message text; /privacy delete removes
    the member's rows in every server (and so their FTS5 mirror rows) and
    keeps everyone else's (ops #182)."""
    st = harness.st
    for mid, guild, author in (("m1", "1", MEMBER), ("m2", "2", MEMBER), ("m3", "1", 300)):
        await st.index_message(discord_message_id=mid, guild_id=guild, channel_id="5",
                               thread_id=None, author_id=str(author),
                               content=f"{SECRET} from {author}", timestamp="2026-01-01T00:00:00")
    await harness.bot._delete_member_data(MEMBER)
    async with st.get_connection() as db:
        async with db.execute("SELECT author_id FROM message_index") as c:
            assert [r[0] for r in await c.fetchall()] == ["300"]
        async with db.execute("SELECT rowid FROM message_index_fts WHERE message_index_fts MATCH ?",
                              (SECRET,)) as c:
            assert len(await c.fetchall()) == 1
