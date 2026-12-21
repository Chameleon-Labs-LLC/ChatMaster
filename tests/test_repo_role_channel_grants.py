"""ChatMaster-ops issue 140, part 2: a private repository can be granted to a
role or a channel, checked against the requester's live roles and channel."""
from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

import aiosqlite
import pytest

from app.repo_access import (
    RepoRequester, best_grant, channel_key, parse_principal, principal_mention,
    requester_from_channel, role_key,
)
from app.storage import Storage
from app.time_utils import utcnow
from app.tool_pipeline import ToolContext
from app.tools import (
    FETCH_GITHUB_REPO_TOOL, GET_FILE_CONTENT_TOOL, LIST_SYMBOLS_TOOL, SEARCH_CODEBASE_TOOL,
    ToolExecutionError, authorize_indexed_repo, get_pipeline_registry, usable_indexed_repos,
)

GUILD = "1"
URL = "https://github.com/owner/priv"


@pytest.fixture
async def db(tmp_path, monkeypatch):
    path = str(tmp_path / "grants.sqlite3")
    monkeypatch.setenv("DB_PATH", path)
    storage = Storage(path)
    await storage.init()
    yield storage
    await storage.close_all_connections()


async def _repo(storage, guild_id=GUILD, url=URL, name="priv") -> int:
    async with storage.get_connection() as conn:
        cur = await conn.execute(
            "INSERT INTO repo_index (guild_id, repo_url, repo_owner, repo_name, indexed_at, "
            "is_private, access_level, metadata_json) "
            "VALUES (?, ?, 'owner', ?, ?, 1, 'private_filtered', '{\"id\": 4242}')",
            (guild_id, url, name, utcnow().isoformat()),
        )
        await conn.commit()
        return cur.lastrowid


def _who(user="42", guild=GUILD, roles=(), channels=()):
    return RepoRequester(
        user_id=user, guild_id=guild, role_ids=frozenset(roles), channel_ids=tuple(channels))


async def _auth(requester, guild=GUILD, user="42"):
    return await authorize_indexed_repo("owner/priv", guild_id=guild, user_id=user, requester=requester)


# --- role grants -----------------------------------------------------------

async def test_role_grant_allows_a_member_with_the_role(db):
    repo_id = await _repo(db)
    assert await db.set_repo_access(repo_id, role_key(900), "filtered", granted_by="1")
    info = await _auth(_who(roles=[900, 901]))
    assert info["user_access"] == "filtered"


async def test_role_grant_denies_a_member_without_the_role(db):
    repo_id = await _repo(db)
    await db.set_repo_access(repo_id, role_key(900), "full", granted_by="1")
    with pytest.raises(ToolExecutionError, match="do not have access"):
        await _auth(_who(roles=[901]))


async def test_role_grant_needs_live_roles(db):
    """No requester facts (legacy tool path, unresolved member): fail closed."""
    repo_id = await _repo(db)
    await db.set_repo_access(repo_id, role_key(900), "full", granted_by="1")
    with pytest.raises(ToolExecutionError, match="do not have access"):
        await _auth(None)


async def test_a_user_id_equal_to_a_role_id_does_not_match_the_role_grant(db):
    repo_id = await _repo(db)
    await db.set_repo_access(repo_id, role_key(900), "full", granted_by="1")
    with pytest.raises(ToolExecutionError, match="do not have access"):
        await _auth(_who(user="900"), user="900")


# --- channel grants --------------------------------------------------------

async def test_channel_grant_allows_the_channel_and_its_threads_only(db):
    repo_id = await _repo(db)
    await db.set_repo_access(repo_id, channel_key(500), "filtered", granted_by="1")
    assert (await _auth(_who(channels=[500])))["user_access"] == "filtered"
    # A thread: its own id first, then the parent channel.
    assert (await _auth(_who(channels=[777, 500])))["user_access"] == "filtered"
    with pytest.raises(ToolExecutionError, match="do not have access"):
        await _auth(_who(channels=[501]))


# --- shared rules ----------------------------------------------------------

async def test_highest_matching_level_wins(db):
    repo_id = await _repo(db)
    await db.set_repo_access(repo_id, "42", "filtered", granted_by="1")
    await db.set_repo_access(repo_id, role_key(900), "full", granted_by="1")
    assert (await _auth(_who(roles=[900])))["user_access"] == "full"
    assert (await _auth(_who()))["user_access"] == "filtered"


async def test_expired_grants_are_denied_for_every_type(db):
    repo_id = await _repo(db)
    past = (utcnow() - timedelta(hours=1)).isoformat()
    for key in ("42", role_key(900), channel_key(500)):
        await db.set_repo_access(repo_id, key, "full", granted_by="1", expires_at=past)
    with pytest.raises(ToolExecutionError, match="has expired"):
        await _auth(_who(roles=[900], channels=[500]))


async def test_revoke_works_per_principal(db):
    repo_id = await _repo(db)
    await db.set_repo_access(repo_id, role_key(900), "full", granted_by="1")
    await db.set_repo_access(repo_id, channel_key(500), "filtered", granted_by="1")
    assert await db.revoke_repo_access(repo_id, role_key(900), expected_github_id=4242)
    who = _who(roles=[900], channels=[500])
    assert (await _auth(who))["user_access"] == "filtered"  # the channel grant is left
    await db.revoke_repo_access(repo_id, channel_key(500), expected_github_id=4242)
    with pytest.raises(ToolExecutionError, match="do not have access"):
        await _auth(who)


async def test_grants_never_cross_guilds(db):
    """The same role and channel ids, presented from another guild, do not
    open a repository that guild does not own."""
    repo_id = await _repo(db)
    await db.set_repo_access(repo_id, role_key(900), "full", granted_by="1")
    await db.set_repo_access(repo_id, channel_key(500), "full", granted_by="1")
    with pytest.raises(ToolExecutionError):
        await _auth(_who(guild="2", roles=[900], channels=[500]), guild="2")
    # Asked in the owning guild, but with facts read from another guild.
    with pytest.raises(ToolExecutionError, match="do not have access"):
        await _auth(_who(guild="2", roles=[900], channels=[500]), guild=GUILD)


async def test_global_row_ignores_role_and_channel_grants(db):
    repo_id = await _repo(db, guild_id=None)
    await db.set_repo_access(repo_id, role_key(900), "full", granted_by="1")
    with pytest.raises(ToolExecutionError, match="do not have access"):
        await _auth(_who(roles=[900]))


async def test_facts_about_someone_else_are_not_used(db):
    repo_id = await _repo(db)
    await db.set_repo_access(repo_id, role_key(900), "full", granted_by="1")
    with pytest.raises(ToolExecutionError, match="do not have access"):
        await _auth(_who(user="7", roles=[900]), user="42")


async def test_grant_is_dropped_with_the_row_identity(db):
    """A role grant is bound to the GitHub id like a user grant: read for
    another id, it does not apply."""
    repo_id = await _repo(db)
    await db.set_repo_access(repo_id, role_key(900), "full", granted_by="1")
    assert await db.get_repo_access_entries(repo_id, [role_key(900)], expected_github_id=4242)
    assert await db.get_repo_access_entries(repo_id, [role_key(900)], expected_github_id=9999) == []
    assert await db.get_repo_access_entries(repo_id, [role_key(900)], expected_github_id=None) == []
    assert await db.get_repo_access_entries(repo_id, []) == []


async def test_usable_repos_lists_a_role_granted_repository(db):
    repo_id = await _repo(db)
    await db.set_repo_access(repo_id, role_key(900), "filtered", granted_by="1")
    repos = await db.list_indexed_repositories(GUILD)
    assert await usable_indexed_repos(db, repos, "42") == []
    usable = await usable_indexed_repos(db, repos, "42", requester=_who(roles=[900]))
    assert [r["id"] for r in usable] == [repo_id]


async def test_check_access_uses_the_same_rule(db, tmp_path):
    from app.repo_knowledge import RepositoryInfo, RepositoryKnowledge

    repo_id = await _repo(db)
    await db.set_repo_access(repo_id, channel_key(500), "filtered", granted_by="1")
    conn = await aiosqlite.connect(db.db_path)
    try:
        knowledge = RepositoryKnowledge(
            db=conn, cache_manager=MagicMock(), clone_dir=str(tmp_path / "clones"))
        info = RepositoryInfo(
            id=repo_id, guild_id=GUILD, repo_url=URL, repo_owner="owner", repo_name="priv",
            commit_sha=None, indexed_at=utcnow().isoformat(), last_updated=None,
            is_private=True, access_level="private_filtered", indexing_mode="full",
            file_count=0, symbol_count=0, metadata={"id": 4242},
        )
        allowed, _, level = await knowledge.check_access(
            info, "42", "find foo", "search", guild_id=GUILD, requester=_who(channels=[500]))
        assert (allowed, level) == (True, "filtered")
        denied, reason, _ = await knowledge.check_access(
            info, "42", "find foo", "search", guild_id=GUILD)
        assert denied is False and "No access" in reason
        # Facts about another user are dropped, as in the tools' readers.
        foreign, _, level = await knowledge.check_access(
            info, "42", "find foo", "search", guild_id=GUILD,
            requester=_who(user="999", channels=[500]))
        assert foreign is False and level == "none"
    finally:
        await conn.close()


# --- reading the live facts ------------------------------------------------

class _Guild:
    def __init__(self, gid, members=None, fetchable=None):
        self.id = gid
        self._members = members or {}
        self._fetchable = fetchable or {}

    def get_member(self, uid):
        return self._members.get(uid)

    async def fetch_member(self, uid):
        if uid in self._fetchable:
            return self._fetchable[uid]
        raise LookupError("unknown member")


def _member(*role_ids):
    return SimpleNamespace(roles=[SimpleNamespace(id=r) for r in role_ids])


async def test_requester_reads_roles_and_thread_parent():
    guild = _Guild(1, members={42: _member(1, 900, 901)})
    thread = SimpleNamespace(id=777, parent_id=500, guild=guild)
    who = await requester_from_channel(thread, 42)
    assert who.guild_id == "1"
    assert who.role_ids == frozenset({900, 901})  # @everyone (the guild id) left out
    assert who.channel_ids == (777, 500)
    assert who.principal_keys("1") == ["42", "role:900", "role:901", "channel:777", "channel:500"]
    assert who.principal_keys("2") == ["42"]
    assert who.principal_keys(None) == ["42"]


async def test_requester_falls_back_to_fetch_and_fails_closed():
    fetched = await requester_from_channel(
        SimpleNamespace(id=500, guild=_Guild(1, fetchable={42: _member(900)})), 42)
    assert fetched.role_ids == frozenset({900}) and fetched.channel_ids == (500,)
    unknown = await requester_from_channel(SimpleNamespace(id=500, guild=_Guild(1)), 42)
    assert unknown.role_ids == frozenset() and unknown.channel_ids == ()
    dm = await requester_from_channel(SimpleNamespace(id=500), 42)
    assert dm.guild_id is None and dm.principal_keys("1") == ["42"]


def test_best_grant_reasons():
    future = (utcnow() + timedelta(hours=1)).isoformat()
    past = (utcnow() - timedelta(hours=1)).isoformat()
    assert best_grant([]) == (None, "none")
    assert best_grant([{"access_level": "none"}]) == (None, "revoked")
    assert best_grant([{"access_level": "full", "expires_at": past}]) == (None, "expired")
    assert best_grant([{"access_level": "full", "expires_at": "garbage"}]) == (None, "expired")
    assert best_grant([{"access_level": "weird"}]) == (None, "revoked")
    assert best_grant([
        {"access_level": "none"},
        {"access_level": "filtered", "expires_at": future},
        {"access_level": "full", "expires_at": past},
    ]) == ("filtered", "")


def test_principal_keys_round_trip():
    assert parse_principal(role_key(5)) == ("role", "5")
    assert parse_principal(channel_key("6")) == ("channel", "6")
    assert parse_principal("42") == ("user", "42")
    assert principal_mention("role:5") == "<@&5>"
    assert principal_mention("channel:6") == "<#6>"
    assert principal_mention("42") == "<@42>"
    assert principal_mention("role:@everyone") == "unknown"
    with pytest.raises(ValueError):
        role_key("5; DROP")


@pytest.mark.parametrize("target, tool, args", [
    ("fetch_github_info", FETCH_GITHUB_REPO_TOOL["name"], {"repo_url": "owner/priv"}),
    ("get_github_file_content", GET_FILE_CONTENT_TOOL["name"],
     {"repo_url": "owner/priv", "file_path": "main.py"}),
    ("search_repository", SEARCH_CODEBASE_TOOL["name"],
     {"repo_url": "owner/priv", "query": "foo"}),
    ("list_repository_symbols", LIST_SYMBOLS_TOOL["name"], {"repo_url": "owner/priv"}),
])
async def test_pipeline_handlers_pass_the_requester(monkeypatch, target, tool, args):
    """Each repository handler hands the requester's Discord facts to its
    reader; without them role and channel grants would silently never match."""
    marker = object()
    seen = {}

    async def fake_requester(ctx):
        return marker

    async def fake_reader(*a, **kw):
        seen.update(kw)
        return "OK"

    monkeypatch.setattr("app.tools._ctx_requester", fake_requester)
    monkeypatch.setattr(f"app.tools.{target}", fake_reader)
    result = await get_pipeline_registry().execute(
        tool, args, ToolContext(channel_id=1, guild_id=1, user_id=42))
    assert result.status == "success"
    assert seen.get("requester") is marker



async def test_a_reply_naming_a_listed_private_repository_takes_its_mark(db):
    """Ops #167: the prompt lists usable restricted repositories by name, so
    a reply can repeat one with no tool read; it is stored with the mark."""
    from app.tools import restricted_marks_named_in

    repo_id = await _repo(db, name="secret-project", url="https://github.com/owner/secret-project")
    await db.set_repo_access(repo_id, role_key(900), "filtered", granted_by="1")
    repos = await db.list_indexed_repositories(GUILD)
    usable = await usable_indexed_repos(db, repos, "42", requester=_who(roles=[900]))
    mark = (repo_id, 4242, "filtered")
    for text in (
        "I can search owner/secret-project for you.",
        "See https://github.com/owner/secret-project/blob/main/x.py",
        "Secret-Project has a parser.",
    ):
        assert restricted_marks_named_in(text, usable) == {mark}, text
    for text in ("a secret project", "owner/secret-projects", "my-secret-project", "", None):
        assert restricted_marks_named_in(text, usable) == set(), text
    # A public row carries no mark and is never matched.
    assert restricted_marks_named_in("owner/secret-project", [{"repo_name": "secret-project"}]) == set()
