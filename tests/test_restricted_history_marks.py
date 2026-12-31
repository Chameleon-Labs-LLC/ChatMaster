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


async def test_a_row_since_made_public_still_needs_a_grant(db):
    # The reply may quote a private revision that was never published.
    repo_id = await _repo(db, private=False)
    assert not await can_view_restricted_marks(db, {(repo_id, GH_ID, "full")}, MOD, _viewer())
    await db.set_repo_access(repo_id, str(MOD), "full", granted_by="1")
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
            deco = app_commands.command(**keep)

            def wrap(func):
                cmd = deco(func)
                self.added.append(cmd)
                return cmd
            return wrap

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
    _HARVEST["chat_export"] = next(
        c for c in tree.added if getattr(c, "name", None) == "chat_export")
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
    bot.get_effective_permissions = lambda user_id, interaction=None, **_kw: (user_id == BOT_ADMIN, True)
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


# --- marks follow recalled text (review of PR 85) ---------------------------

async def _marked_and_plain(db):
    mark = (5, GH_ID, "full")
    await db.log_llm_message(1, MEMBER, GUILD, 55, "assistant", "the auth token lives in vault",
                             restricted_repos={mark}, conversation_id="r#1")
    await db.log_llm_message(1, MEMBER, GUILD, 55, "assistant", "the weather is sunny",
                             conversation_id="r#1")
    return mark


async def test_fts_recall_adds_the_marks_of_the_rows_it_returns(db):
    mark = await _marked_and_plain(db)
    marks: set = set()
    token = track_restricted_reads(marks)
    try:
        hits = await db.search_messages_fts(MEMBER, "vault", scope_id=GUILD)
        assert hits and "vault" in hits[0][3]
        assert marks == {mark}
        await db.search_messages_fts(MEMBER, "sunny", scope_id=GUILD)
        assert marks == {mark}
    finally:
        _restricted_reads.reset(token)


async def test_fts_recall_of_unmarked_rows_adds_nothing_and_untracked_reads_work(db):
    await _marked_and_plain(db)
    marks: set = set()
    token = track_restricted_reads(marks)
    try:
        assert await db.search_messages_fts(MEMBER, "sunny", scope_id=GUILD)
        assert marks == set()
    finally:
        _restricted_reads.reset(token)
    # No turn tracking (a slash command): the read still works.
    assert await db.search_messages_fts(MEMBER, "vault", scope_id=GUILD)


async def test_history_reload_adds_marks_to_the_turn_without_marks_into(db):
    mark = await _marked_and_plain(db)
    marks: set = set()
    token = track_restricted_reads(marks)
    try:
        await db.get_llm_messages_for_channel(GUILD, 55)
    finally:
        _restricted_reads.reset(token)
    assert marks == {mark}


async def test_semantic_recall_adds_marks_of_returned_results_only(db):
    import numpy as np
    from app.embedding_service import EmbeddingService

    mark = await _marked_and_plain(db)
    other = (6, GH_ID + 1, "filtered")
    await db.log_llm_message(1, MEMBER, GUILD, 55, "assistant", "unrelated private note",
                             restricted_repos={other}, conversation_id="r#1")
    svc = EmbeddingService(db, dimensions=3)
    await svc.ensure_table()
    async with db.get_connection() as conn:
        async with conn.execute("SELECT id, content FROM llm_messages ORDER BY id") as cur:
            rows = await cur.fetchall()
    vecs = {"vault": [1.0, 0.0, 0.0], "sunny": [0.9, 0.1, 0.0], "unrelated": [0.0, 0.0, 1.0]}
    for msg_id, content in rows:
        key = next(k for k in vecs if k in content)
        await svc.store_embedding(msg_id, GUILD, 55, np.array(vecs[key], dtype=np.float32), "2026-01-01")
    svc.embed_text = AsyncMock(return_value=np.array([1.0, 0.0, 0.0], dtype=np.float32))
    marks: set = set()
    token = track_restricted_reads(marks)
    try:
        results = await svc.search_similar("vault", GUILD, limit=5, threshold=0.5,
                                            user_id=MEMBER)
    finally:
        _restricted_reads.reset(token)
    assert {r.content for r in results} == {"the auth token lives in vault", "the weather is sunny"}
    assert marks == {mark}


async def test_session_marks_survive_a_restart():
    import time
    from app.conversation_router import ConversationKey
    from app.discord_client import BBSBot, _Session

    key = ConversationKey(guild_id=GUILD, channel_id=55, thread_id=None, user_id=MEMBER)
    sess = _Session(channel_id=55)
    sess.history = [{"role": "assistant", "content": "private answer"}]
    sess.restricted_repos = {(5, GH_ID, "full")}
    sess.last_active_at = time.time()
    saved = {}

    async def set_kv(name, value):
        saved[name] = value

    fake = SimpleNamespace(
        _sessions={key: sess}, _reaction_profiles={},
        storage=SimpleNamespace(set_runtime_kv=set_kv),
    )
    await BBSBot._save_runtime_state(fake)
    restored = SimpleNamespace(
        _sessions={}, _reaction_profiles={}, _session_timeout_seconds=lambda: 1800,
        storage=SimpleNamespace(get_runtime_kv=AsyncMock(return_value=saved["bot_state"]),
                                del_runtime_kv=AsyncMock(),
                                # No row stored yet: an unchecked one is not restored.
                                find_llm_session_id=AsyncMock(return_value=None),
                                last_route_activity_before=AsyncMock(return_value=None)),
    )
    await BBSBot._restore_runtime_state(restored)
    assert restored._sessions[key].restricted_repos == {(5, GH_ID, "full")}

    # A mark that cannot be read back keeps the history hidden (fail closed).
    state = json.loads(saved["bot_state"])
    state["sessions"][0]["restricted_repos"] = "garbage"
    restored.storage.get_runtime_kv = AsyncMock(return_value=json.dumps(state))
    restored._sessions = {}
    await BBSBot._restore_runtime_state(restored)
    assert restored._sessions[key].restricted_repos == {UNKNOWN_MARK}


async def test_multi_llm_rounds_run_without_repository_tools():
    import asyncio
    from app.multi_llm_pool import MultiLLMPool, PersonalityConfig

    pool = object.__new__(MultiLLMPool)
    pool._semaphore = asyncio.Semaphore(1)
    client = SimpleNamespace(complete=AsyncMock(return_value="hello"))
    pool._get_personality_client = AsyncMock(return_value=client)
    await pool.get_response(
        PersonalityConfig(id=1, name="Claude", system_prompt="x"),
        [{"role": "user", "content": "hi"}], user_id=1, username="u", channel_name="c",
    )
    assert client.complete.await_args.kwargs["enable_tools"] is False


def test_a_chat_turn_tracks_marks_before_recall_and_tools_run():
    """The turn starts tracking before Context Intelligence recall, the
    'remember' reload and the tool paths, so all of them can mark the reply."""
    import inspect
    from app.discord_client import BBSBot

    src = inspect.getsource(BBSBot.on_message)
    start = src.index("track_restricted_reads(s.restricted_repos)")
    assert src.count("track_restricted_reads(") == 1
    for later in ("build_smart_context(", "get_llm_messages_for_channel(", "Tool pipeline vs legacy path"):
        assert start < src.index(later), later


async def test_a_failed_marks_migration_stops_startup():
    """Every message write and history read uses the column."""
    from contextlib import asynccontextmanager

    class Cur:
        async def fetchall(self):
            return [(0, "id"), (1, "content")]

    class FakeDb:
        rolled_back = False

        def execute(self, sql, *a):
            if sql.startswith("ALTER"):
                raise RuntimeError("disk full")

            @asynccontextmanager
            async def cm():
                yield Cur()
            return cm()

        async def rollback(self):
            FakeDb.rolled_back = True

    with pytest.raises(RuntimeError):
        await Storage._migrate_llm_messages_restricted_repos(object.__new__(Storage), FakeDb())
    assert FakeDb.rolled_back



async def test_chat_export_hides_a_marked_reply_from_a_moderator_without_a_grant(env):
    """/chat_export reads every user's rows in the channel (council, PR 85)."""
    cmd = _HARVEST["chat_export"]
    env.bot.llm_client = MagicMock()
    try:
        for viewer, visible in ((MOD, False), (BOT_ADMIN, True)):
            inter = _interaction(viewer)
            inter.channel = SimpleNamespace(id=55, name="general")
            inter.guild.fetch_member = AsyncMock(side_effect=Exception("no member"))
            inter.response.defer = AsyncMock()
            inter.followup = SimpleNamespace(send=AsyncMock())
            await cmd.callback(inter, limit=50, format="json")
            data = json.loads(inter.followup.send.await_args.kwargs["file"].fp.getvalue())
            contents = [m["content"] for m in data["messages"]]
            assert ("PRIVATE-CODE-EXCERPT" in contents) is visible
            assert (HIDDEN_RESTRICTED_TEXT in contents) is not visible
            assert "what does auth.py do?" in contents
    finally:
        env.bot.llm_client = None


async def test_user_rows_after_a_restricted_read_are_stored_marked():
    """A member may quote the private answer back (council, PR 85)."""
    import inspect
    from app.discord_client import BBSBot

    src = inspect.getsource(BBSBot.on_message)
    call = src[src.index('stored_user_msg_id = await self.storage.log_llm_message('):]
    call = call[:call.index("\n                        )")]
    assert "restricted_repos=s.restricted_repos" in call


def test_group_context_never_shows_restricted_messages_to_others():
    from app.group_context import append_entry, build_group_context_text, others_entries

    buf: list = []
    buf = append_entry(buf, user_id=MEMBER, username="a", content="what is in auth.py?",
                       timestamp=1.0, buffer_size=30, restricted=True)
    buf = append_entry(buf, user_id=99, username="bot", content="PRIVATE-CODE-EXCERPT",
                       timestamp=2.0, buffer_size=30, reply_to_user_id=MEMBER,
                       reply_to_username="a", restricted=True)
    buf = append_entry(buf, user_id=MEMBER, username="a", content="nice weather",
                       timestamp=3.0, buffer_size=30)
    assert [m["content"] for m in others_entries(buf, MOD)] == ["nice weather"]
    text = build_group_context_text(buf, MOD, "mod")
    assert "PRIVATE-CODE-EXCERPT" not in text and "auth.py" not in text


async def test_a_concurrent_column_add_is_not_a_failed_migration():
    """Two processes starting together: the second ALTER fails with a
    duplicate column, which is success (council, PR 85)."""
    from contextlib import asynccontextmanager

    calls = {"pragma": 0}

    class Cur:
        def __init__(self, cols):
            self.cols = cols

        async def fetchall(self):
            return [(i, c) for i, c in enumerate(self.cols)]

    class FakeDb:
        def execute(self, sql, *a):
            if sql.startswith("ALTER"):
                raise RuntimeError("duplicate column name: restricted_repos")
            calls["pragma"] += 1
            cols = ["id", "content"] + (["restricted_repos"] if calls["pragma"] > 1 else [])

            @asynccontextmanager
            async def cm():
                yield Cur(cols)
            return cm()

        async def rollback(self):
            pass

    await Storage._migrate_llm_messages_restricted_repos(object.__new__(Storage), FakeDb())
    assert calls["pragma"] == 2


def test_group_context_follows_the_live_session_marks():
    """A message buffered before its conversation reads a private repository
    (a turn still running, or a fresh session) turns restricted once it does
    (council re-check, PR 85). The author still sees their own lines."""
    from app.group_context import append_entry, others_entries

    session_marks: set = set()
    buf = append_entry([], user_id=MEMBER, username="a", content="quote: secret",
                       timestamp=1.0, buffer_size=30, marks=session_marks)
    assert [m["content"] for m in others_entries(buf, MOD)] == ["quote: secret"]
    session_marks.add((5, GH_ID, "full"))
    assert others_entries(buf, MOD) == []
    assert [m["content"] for m in others_entries(buf, MEMBER)] == ["quote: secret"]


async def test_a_viewer_always_sees_the_messages_they_typed(db):
    """A marked user row is the viewer's own text (council re-check, PR 85)."""
    repo_id = await _repo(db)
    marks = encode_restricted_marks({(repo_id, GH_ID, "full")})
    rows = [("t1", "user", GUILD, 55, "my own words", marks),
            ("t2", "assistant", GUILD, 55, "private answer", marks),
            ("t3", "user", GUILD, 55, "someone else's words", marks)]
    out, hidden = await redact_marked_rows(db, rows, MOD, _viewer(MOD), False,
                                           authors=[MOD, MOD, MEMBER])
    assert [r[4] for r in out] == ["my own words", HIDDEN_RESTRICTED_TEXT, HIDDEN_RESTRICTED_TEXT]
    assert hidden == 2


async def _embedded_service(db):
    import numpy as np
    from app.embedding_service import EmbeddingService

    svc = EmbeddingService(db, dimensions=3)
    await svc.ensure_table()
    async with db.get_connection() as conn:
        async with conn.execute("SELECT id, scope_id, channel_id FROM llm_messages") as cur:
            rows = await cur.fetchall()
    for msg_id, scope, channel in rows:
        await svc.store_embedding(msg_id, int(scope), int(channel),
                                  np.array([1.0, 0.0, 0.0], dtype=np.float32), "2026-01-01")
    svc.embed_text = AsyncMock(return_value=np.array([1.0, 0.0, 0.0], dtype=np.float32))
    return svc


async def test_semantic_recall_never_gives_another_member_a_marked_row(db):
    """Ops #168: member B's recall leaves out member A's private answer."""
    await _marked_and_plain(db)
    svc = await _embedded_service(db)
    other_member = MEMBER + 1
    for kwargs in ({"user_id": other_member}, {}, {"user_id": other_member,
                                                   "allowed_channel_ids": [55]}):
        results = await svc.search_similar("vault", GUILD, limit=5, threshold=0.5, **kwargs)
        assert "the auth token lives in vault" not in {r.content for r in results}
        assert "the weather is sunny" in {r.content for r in results}
    own = await svc.search_similar("vault", GUILD, limit=5, threshold=0.5, user_id=MEMBER)
    assert "the auth token lives in vault" in {r.content for r in own}


async def test_semantic_recall_in_direct_messages_searches_only_own_rows(db):
    """Ops #168: every DM shares scope 0, so recall there is the member's own."""
    other_member = MEMBER + 1
    await db.log_llm_message(1, MEMBER, 0, 901, "user", "my dm about vaults",
                             conversation_id="dm#1")
    await db.log_llm_message(2, other_member, 0, 902, "user", "their dm about vaults",
                             conversation_id="dm#2")
    svc = await _embedded_service(db)
    mine = await svc.search_similar("vaults", 0, limit=5, threshold=0.5, user_id=MEMBER)
    assert {r.content for r in mine} == {"my dm about vaults"}
    assert await svc.search_similar("vaults", 0, limit=5, threshold=0.5) == []
