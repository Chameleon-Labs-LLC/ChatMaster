"""Issue 42: a stored reply built from a restricted repository is marked, and
/llm history and /llm export hide it from a moderator who cannot read that
repository.

The `llm` group is harvested by running BBSBot.setup_hook on a bare bot with a
recording command tree (as in tests/test_report_admin_visibility.py). Storage
is a real Storage, so the marks round-trip through SQLite.
"""
from __future__ import annotations

import csv
import io
import json
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import aiosqlite
import pytest
from discord import app_commands

from app.repo_access import (
    UNKNOWN_MARK, decode_restricted_marks, encode_restricted_marks, role_key, channel_key,
    viewer_requester,
)
from app.storage import Storage
from app.time_utils import utcnow
from app.tools import (
    HIDDEN_RESTRICTED_TEXT, _restricted_reads, authorize_indexed_repo,
    can_view_restricted_marks, redact_marked_rows, track_restricted_reads,
)

GUILD = 4242
GH_ID = 4242000
MEMBER = 1001
MOD = 2002
BOT_ADMIN = 7
ROLE = 900
URL = "https://github.com/owner/priv"


@pytest.fixture
async def db(tmp_path, monkeypatch):
    path = str(tmp_path / "marks.sqlite3")
    monkeypatch.setenv("DB_PATH", path)
    storage = Storage(path)
    await storage.init()
    yield storage
    await storage.close_all_connections()


async def _repo(storage, *, gh_id=GH_ID, guild_id=str(GUILD), private=True) -> int:
    async with storage.get_connection() as conn:
        cur = await conn.execute(
            "INSERT INTO repo_index (guild_id, repo_url, repo_owner, repo_name, indexed_at, "
            "is_private, access_level, metadata_json) VALUES (?, ?, 'owner', 'priv', ?, ?, ?, ?)",
            (guild_id, URL, utcnow().isoformat(), 1 if private else 0,
             "private_filtered" if private else "public",
             json.dumps({"id": gh_id, "visibility_verified": True})),
        )
        await conn.commit()
        return cur.lastrowid


# --- marks encoding ---------------------------------------------------------

def test_marks_round_trip_and_fail_closed():
    marks = {(3, 99, "full"), (1, 7, "filtered")}
    text = encode_restricted_marks(marks)
    assert decode_restricted_marks(text) == frozenset(marks)
    assert encode_restricted_marks(set()) is None
    assert decode_restricted_marks(None) == frozenset()
    for bad in ("not json", "[]", '[{"repo_id": "1", "github_id": 2, "level": "full"}]',
                '[{"repo_id": 1, "github_id": 2, "level": "owner"}]', '{"a": 1}'):
        assert decode_restricted_marks(bad) == frozenset({UNKNOWN_MARK}), bad


# --- capture ----------------------------------------------------------------

async def test_an_allowed_restricted_read_is_captured_and_a_public_one_is_not(db):
    repo_id = await _repo(db)
    await db.set_repo_access(repo_id, str(MEMBER), "filtered", granted_by="1")
    marks: set = set()
    token = _restricted_reads.set(None)
    try:
        track_restricted_reads(marks)
        await authorize_indexed_repo("owner/priv", guild_id=str(GUILD), user_id=str(MEMBER))
    finally:
        _restricted_reads.reset(token)
    assert marks == {(repo_id, GH_ID, "filtered")}


async def test_a_denied_read_is_not_captured(db):
    await _repo(db)
    marks: set = set()
    token = _restricted_reads.set(marks)
    try:
        with pytest.raises(Exception):
            await authorize_indexed_repo("owner/priv", guild_id=str(GUILD), user_id=str(MEMBER))
    finally:
        _restricted_reads.reset(token)
    assert marks == set()


# --- storage ----------------------------------------------------------------

async def test_marks_are_stored_and_returned(db):
    mark = (5, GH_ID, "full")
    await db.log_llm_message(1, MEMBER, GUILD, 55, "assistant", "secret answer",
                             restricted_repos={mark}, conversation_id="r#1")
    await db.log_llm_message(1, MEMBER, GUILD, 55, "user", "a question", conversation_id="r#1")
    rows = await db.get_llm_messages_for_user_range(MEMBER, None, None, 10, scope_id=GUILD,
                                                    with_marks=True)
    by_content = {r[4]: r[5] for r in rows}
    assert decode_restricted_marks(by_content["secret answer"]) == {mark}
    assert by_content["a question"] is None
    # The plain form keeps its five items for other callers.
    assert all(len(r) == 5 for r in await db.get_llm_messages_for_user_range(
        MEMBER, None, None, 10, scope_id=GUILD))
    # Reloading the rows hands their marks to the session.
    into: set = set()
    await db.get_llm_messages_for_channel(GUILD, 55, conversation_id="r#1", marks_into=into)
    assert into == {mark}


async def test_migration_adds_the_column_to_an_old_table(tmp_path):
    path = str(tmp_path / "old.sqlite3")
    async with aiosqlite.connect(path) as conn:
        await conn.execute(
            "CREATE TABLE llm_messages (id INTEGER PRIMARY KEY AUTOINCREMENT, session_id INTEGER, "
            "scope_id TEXT NOT NULL, channel_id TEXT NOT NULL, user_id TEXT NOT NULL, "
            "conversation_id TEXT, role TEXT NOT NULL, content TEXT, created_at TEXT NOT NULL)")
        await conn.execute(
            "INSERT INTO llm_messages (scope_id, channel_id, user_id, role, content, created_at) "
            "VALUES ('4242', '55', '1001', 'assistant', 'old reply', '2026-01-01T00:00:00')")
        await conn.commit()
    storage = Storage(path)
    await storage.init()
    try:
        rows = await storage.get_llm_messages_for_user_range(MEMBER, None, None, 10, with_marks=True)
        assert rows[0][4] == "old reply" and rows[0][5] is None
    finally:
        await storage.close_all_connections()


# --- viewer check -----------------------------------------------------------

def _viewer(user_id=MOD, roles=()):
    guild = SimpleNamespace(id=GUILD)
    member = SimpleNamespace(id=user_id, roles=[SimpleNamespace(id=r) for r in roles])
    return viewer_requester(member, guild)


async def test_viewer_needs_a_covering_user_or_role_grant(db):
    repo_id = await _repo(db)
    full = {(repo_id, GH_ID, "full")}
    filtered = {(repo_id, GH_ID, "filtered")}
    assert not await can_view_restricted_marks(db, full, MOD, _viewer())
    await db.set_repo_access(repo_id, str(MOD), "filtered", granted_by="1")
    assert await can_view_restricted_marks(db, filtered, MOD, _viewer())
    # A filtered grant does not open content produced under full.
    assert not await can_view_restricted_marks(db, full, MOD, _viewer())
    await db.set_repo_access(repo_id, role_key(ROLE), "full", granted_by="1")
    assert await can_view_restricted_marks(db, full, MOD, _viewer(roles=[ROLE]))


async def test_a_channel_grant_does_not_let_a_viewer_read(db):
    repo_id = await _repo(db)
    await db.set_repo_access(repo_id, channel_key(55), "full", granted_by="1")
    requester = _viewer()
    assert requester.channel_ids == ()
    assert not await can_view_restricted_marks(db, {(repo_id, GH_ID, "filtered")}, MOD, requester)


async def test_expired_grant_removed_row_and_rebound_id_hide(db):
    repo_id = await _repo(db)
    past = (utcnow() - timedelta(hours=1)).isoformat()
    await db.set_repo_access(repo_id, str(MOD), "full", granted_by="1", expires_at=past)
    assert not await can_view_restricted_marks(db, {(repo_id, GH_ID, "full")}, MOD, _viewer())
    # A row that no longer exists.
    assert not await can_view_restricted_marks(db, {(9999, GH_ID, "full")}, MOD, _viewer())
    # The row now names another GitHub repository.
    await db.set_repo_access(repo_id, str(MOD), "full", granted_by="1")
    assert not await can_view_restricted_marks(db, {(repo_id, GH_ID + 1, "full")}, MOD, _viewer())
    # An unreadable mark.
    assert not await can_view_restricted_marks(db, {UNKNOWN_MARK}, MOD, _viewer())


async def test_a_row_since_made_public_is_shown(db):
    repo_id = await _repo(db, private=False)
    assert await can_view_restricted_marks(db, {(repo_id, GH_ID, "full")}, MOD, _viewer())


async def test_redact_marked_rows_hides_and_counts(db):
    repo_id = await _repo(db)
    marked = encode_restricted_marks({(repo_id, GH_ID, "filtered")})
    rows = [
        ("t2", "assistant", GUILD, 55, "private answer", marked),
        ("t1", "user", GUILD, 55, "question", None),
    ]
    out, hidden = await redact_marked_rows(db, rows, MOD, _viewer(), viewer_is_admin=False)
    assert hidden == 1
    assert out == [("t2", "assistant", GUILD, 55, HIDDEN_RESTRICTED_TEXT),
                   ("t1", "user", GUILD, 55, "question")]
    out, hidden = await redact_marked_rows(db, rows, BOT_ADMIN, _viewer(BOT_ADMIN), viewer_is_admin=True)
    assert hidden == 0 and out[0][4] == "private answer"


# --- the commands -----------------------------------------------------------

_HARVEST: dict = {}


async def _commands():
    if _HARVEST:
        return _HARVEST["bot"], _HARVEST["llm"]
    import app.llm_models as llm_models
    import app.model_registry as model_registry
    from app.discord_client import BBSBot

    class _Stop(Exception):
        pass

    class _Tree:
        def __init__(self):
            self.added = []

        def add_command(self, command, guild=None):
            self.added.append(command)

        async def sync(self, *args, **kwargs):
            raise _Stop()

        def command(self, *args, **kwargs):
            keep = {k: v for k, v in kwargs.items() if k in ("name", "description")}
            return app_commands.command(**keep)

        def __getattr__(self, name):
            return MagicMock()

    saved = (llm_models.ensure_loaded, model_registry.get_registry)
    llm_models.ensure_loaded = lambda: None
    model_registry.get_registry = lambda: None
    try:
        bot = object.__new__(BBSBot)
        tree = _Tree()
        bot._BotBase__tree = tree
        bot.cfg = MagicMock()
        bot.cfg.discord.command_scope = "global"
        bot.cfg.discord.guild_id = None
        bot.cfg.llm.admin_user_ids = []
        bot.llm_client = None
        try:
            await bot.setup_hook()
        except _Stop:
            pass
    finally:
        llm_models.ensure_loaded, model_registry.get_registry = saved
    group = next(c for c in tree.added if getattr(c, "name", None) == "llm")
    _HARVEST.update(bot=bot, llm={c.name: c for c in group.commands})
    return bot, _HARVEST["llm"]


def _interaction(user_id, roles=()):
    guild = SimpleNamespace(id=GUILD, get_channel=lambda cid: None)
    user = SimpleNamespace(id=user_id, roles=[SimpleNamespace(id=r) for r in roles])
    response = SimpleNamespace(send_message=AsyncMock(), is_done=lambda: False)
    return SimpleNamespace(user=user, guild=guild, guild_id=GUILD, channel_id=55,
                           response=response)


@pytest.fixture
async def env(db):
    bot, commands = await _commands()
    bot.storage = db
    bot.get_effective_permissions = lambda user_id, interaction=None: (user_id == BOT_ADMIN, True)
    repo_id = await _repo(db)
    await db.log_llm_message(1, MEMBER, GUILD, 55, "user", "what does auth.py do?")
    await db.log_llm_message(1, MEMBER, GUILD, 55, "assistant", "PRIVATE-CODE-EXCERPT",
                             restricted_repos={(repo_id, GH_ID, "filtered")})
    target = SimpleNamespace(id=MEMBER, display_name="member")
    yield SimpleNamespace(bot=bot, history=commands["history"], export=commands["export"],
                          storage=db, repo_id=repo_id, target=target)


def _embed_text(call) -> str:
    emb = call.kwargs["embed"]
    return "\n".join(f.value for f in emb.fields)


def _csv_text(call) -> str:
    return call.kwargs["file"].fp.getvalue().decode("utf-8")


async def _audit(storage, command) -> dict:
    async with storage.get_connection() as conn:
        async with conn.execute(
            "SELECT options_json FROM bot_interactions WHERE command = ? ORDER BY id DESC LIMIT 1",
            (command,),
        ) as cur:
            return json.loads((await cur.fetchone())[0])


async def test_history_hides_a_marked_reply_from_a_moderator_without_a_grant(env):
    inter = _interaction(MOD)
    await env.history.callback(inter, env.target)
    text = _embed_text(inter.response.send_message.await_args)
    assert "PRIVATE-CODE-EXCERPT" not in text
    assert HIDDEN_RESTRICTED_TEXT in text
    assert "what does auth.py do?" in text
    assert (await _audit(env.storage, "llm history"))["hidden"] == 1


async def test_export_hides_a_marked_reply_from_a_moderator_without_a_grant(env):
    inter = _interaction(MOD)
    await env.export.callback(inter, env.target)
    text = _csv_text(inter.response.send_message.await_args)
    assert "PRIVATE-CODE-EXCERPT" not in text
    assert HIDDEN_RESTRICTED_TEXT in text
    assert (await _audit(env.storage, "llm export"))["hidden"] == 1


async def test_a_bot_admin_and_a_grant_holder_see_the_reply(env):
    inter = _interaction(BOT_ADMIN)
    await env.export.callback(inter, env.target)
    assert "PRIVATE-CODE-EXCERPT" in _csv_text(inter.response.send_message.await_args)

    await env.storage.set_repo_access(env.repo_id, role_key(ROLE), "filtered", granted_by="1")
    inter = _interaction(MOD, roles=[ROLE])
    await env.history.callback(inter, env.target)
    assert "PRIVATE-CODE-EXCERPT" in _embed_text(inter.response.send_message.await_args)
