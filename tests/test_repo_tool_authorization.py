"""Authorization tests for repository tools and support tools.

Covers:
- authorize_indexed_repo: indexed-repo gating, private-repo default deny,
  ACL expiry, guild binding (P0-4)
- RepositoryKnowledge.check_access: default-deny ACL, expiry, guild ownership (P0-4)
- search_support_history channel-access filtering (P1-7)
- update_thread_status guild/ownership/moderator enforcement (P1-7)
"""
from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from app.storage import Storage
from app.time_utils import utcnow
from app.tool_pipeline import ToolContext
from app.tools import ToolExecutionError, authorize_indexed_repo, get_pipeline_registry


def _iso(dt) -> str:
    return dt.isoformat()


async def _insert_repo(
    storage: Storage,
    repo_url: str,
    owner: str,
    name: str,
    guild_id: str | None = None,
    is_private: bool = False,
    access_level: str = "public",
) -> int:
    async with storage.get_connection() as db:
        cur = await db.execute(
            """
            INSERT INTO repo_index (
                guild_id, repo_url, repo_owner, repo_name,
                indexed_at, is_private, access_level, metadata_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, '{"id": 4242}')
            """,
            (guild_id, repo_url, owner, name, _iso(utcnow()), int(is_private), access_level),
        )
        await db.commit()
        return cur.lastrowid


@pytest.fixture
async def auth_db(tmp_path, monkeypatch):
    db_path = str(tmp_path / "auth_test.sqlite3")
    monkeypatch.setenv("DB_PATH", db_path)
    storage = Storage(db_path)
    await storage.init()
    yield storage
    await storage.close_all_connections()


# ===================================================================
# P0-4 — authorize_indexed_repo
# ===================================================================


class TestAuthorizeIndexedRepo:
    @pytest.mark.asyncio
    async def test_unindexed_repo_denied(self, auth_db):
        with pytest.raises(ToolExecutionError, match="not indexed"):
            await authorize_indexed_repo("owner/unindexed", guild_id="1", user_id="42")

    @pytest.mark.asyncio
    async def test_public_global_repo_allowed(self, auth_db):
        await _insert_repo(
            auth_db, "https://github.com/owner/pub", "owner", "pub",
            guild_id=None, is_private=False, access_level="public",
        )
        info = await authorize_indexed_repo("owner/pub", guild_id="1", user_id="42")
        assert info["repo_name"] == "pub"

    @pytest.mark.asyncio
    async def test_guild_scoped_repo_allowed_in_own_guild(self, auth_db):
        await _insert_repo(
            auth_db, "https://github.com/owner/guildrepo", "owner", "guildrepo",
            guild_id="1", is_private=False, access_level="public",
        )
        info = await authorize_indexed_repo("owner/guildrepo", guild_id="1", user_id="42")
        assert info["guild_id"] == "1"

    @pytest.mark.asyncio
    async def test_guild_scoped_repo_denied_in_other_guild(self, auth_db):
        await _insert_repo(
            auth_db, "https://github.com/owner/guildrepo", "owner", "guildrepo",
            guild_id="1", is_private=False, access_level="public",
        )
        with pytest.raises(ToolExecutionError, match="not indexed"):
            await authorize_indexed_repo("owner/guildrepo", guild_id="2", user_id="42")

    @pytest.mark.asyncio
    async def test_private_repo_denied_without_requester(self, auth_db):
        await _insert_repo(
            auth_db, "https://github.com/owner/priv", "owner", "priv",
            guild_id=None, is_private=True, access_level="private_filtered",
        )
        with pytest.raises(ToolExecutionError, match="[Aa]ccess denied"):
            await authorize_indexed_repo("owner/priv", guild_id="1", user_id=None)

    @pytest.mark.asyncio
    async def test_private_repo_denied_without_acl(self, auth_db):
        await _insert_repo(
            auth_db, "https://github.com/owner/priv", "owner", "priv",
            guild_id=None, is_private=True, access_level="private_filtered",
        )
        with pytest.raises(ToolExecutionError, match="do not have access"):
            await authorize_indexed_repo("owner/priv", guild_id="1", user_id="42")

    @pytest.mark.asyncio
    async def test_private_repo_denied_with_none_acl(self, auth_db):
        repo_id = await _insert_repo(
            auth_db, "https://github.com/owner/priv", "owner", "priv",
            guild_id=None, is_private=True, access_level="private_filtered",
        )
        await auth_db.set_repo_access(repo_id, "42", "none", granted_by="1")
        with pytest.raises(ToolExecutionError, match="do not have access"):
            await authorize_indexed_repo("owner/priv", guild_id="1", user_id="42")

    @pytest.mark.asyncio
    async def test_private_repo_denied_with_expired_acl(self, auth_db):
        repo_id = await _insert_repo(
            auth_db, "https://github.com/owner/priv", "owner", "priv",
            guild_id=None, is_private=True, access_level="private_filtered",
        )
        expired = _iso(utcnow() - timedelta(hours=1))
        await auth_db.set_repo_access(repo_id, "42", "full", granted_by="1", expires_at=expired)
        with pytest.raises(ToolExecutionError, match="expired"):
            await authorize_indexed_repo("owner/priv", guild_id="1", user_id="42")

    @pytest.mark.asyncio
    async def test_private_repo_allowed_with_valid_acl(self, auth_db):
        repo_id = await _insert_repo(
            auth_db, "https://github.com/owner/priv", "owner", "priv",
            guild_id=None, is_private=True, access_level="private_filtered",
        )
        future = _iso(utcnow() + timedelta(days=1))
        await auth_db.set_repo_access(repo_id, "42", "full", granted_by="1", expires_at=future)
        info = await authorize_indexed_repo("owner/priv", guild_id="1", user_id="42")
        assert info["id"] == repo_id

    @pytest.mark.asyncio
    async def test_nonpublic_access_level_requires_acl_even_if_not_private(self, auth_db):
        await _insert_repo(
            auth_db, "https://github.com/owner/filt", "owner", "filt",
            guild_id=None, is_private=False, access_level="private_filtered",
        )
        with pytest.raises(ToolExecutionError, match="do not have access"):
            await authorize_indexed_repo("owner/filt", guild_id="1", user_id="42")


# ===================================================================
# P0-4 — RepositoryKnowledge.check_access
# ===================================================================


class TestCheckAccess:
    @pytest.fixture(autouse=True)
    async def _close_connections(self):
        self._conns = []
        yield
        for conn in self._conns:
            await conn.close()

    async def _make_knowledge(self, storage: Storage, tmp_path: Path):
        import aiosqlite

        from app.repo_knowledge import RepositoryKnowledge

        # A real connection, as Storage.get_repo_knowledge() builds it (it has
        # no .path; check_access reads the ACL on this connection, #128 review)
        db = await aiosqlite.connect(storage.db_path)
        self._conns.append(db)
        return RepositoryKnowledge(
            db=db,
            cache_manager=MagicMock(),
            clone_dir=str(tmp_path / "clones"),
        )

    def _repo_info(self, repo_id: int, guild_id: str | None, is_private: bool, access_level: str,
                   metadata: dict | None = None):
        from app.repo_knowledge import RepositoryInfo

        return RepositoryInfo(
            id=repo_id,
            guild_id=guild_id,
            repo_url="https://github.com/owner/repo",
            repo_owner="owner",
            repo_name="repo",
            commit_sha=None,
            indexed_at=_iso(utcnow()),
            last_updated=None,
            is_private=is_private,
            access_level=access_level,
            indexing_mode="full",
            file_count=0,
            symbol_count=0,
            metadata=metadata if metadata is not None else {},
        )

    @pytest.mark.asyncio
    async def test_public_repo_allowed(self, auth_db, tmp_path):
        knowledge = await self._make_knowledge(auth_db, tmp_path)
        info = self._repo_info(1, None, False, "public")
        allowed, reason, level = await knowledge.check_access(info, "42", "find foo", "search")
        assert allowed is True
        assert level == "full"

    @pytest.mark.asyncio
    async def test_guild_owned_repo_denied_from_other_guild(self, auth_db, tmp_path):
        knowledge = await self._make_knowledge(auth_db, tmp_path)
        info = self._repo_info(1, "1", False, "public")
        allowed, reason, level = await knowledge.check_access(
            info, "42", "find foo", "search", guild_id="2"
        )
        assert allowed is False
        assert level == "none"

    @pytest.mark.asyncio
    async def test_guild_owned_repo_denied_without_guild_context(self, auth_db, tmp_path):
        knowledge = await self._make_knowledge(auth_db, tmp_path)
        info = self._repo_info(1, "1", False, "public")
        allowed, _, _ = await knowledge.check_access(info, "42", "find foo", "search")
        assert allowed is False

    @pytest.mark.asyncio
    async def test_private_repo_absent_acl_denied(self, auth_db, tmp_path):
        repo_id = await _insert_repo(
            auth_db, "https://github.com/owner/repo", "owner", "repo",
            guild_id=None, is_private=True, access_level="private_filtered",
        )
        knowledge = await self._make_knowledge(auth_db, tmp_path)
        # A confirmed GitHub id, so the denial comes from the absent ACL
        # entry, not from the missing identity
        info = self._repo_info(repo_id, None, True, "private_filtered", {"id": 4242})
        allowed, reason, level = await knowledge.check_access(info, "42", "find foo", "search")
        assert allowed is False
        assert level == "none"
        assert "GitHub identity" not in (reason or "")
        assert "No access granted" in (reason or "")

    @pytest.mark.asyncio
    async def test_private_repo_expired_acl_denied(self, auth_db, tmp_path):
        repo_id = await _insert_repo(
            auth_db, "https://github.com/owner/repo", "owner", "repo",
            guild_id=None, is_private=True, access_level="private_filtered",
        )
        expired = _iso(utcnow() - timedelta(minutes=5))
        await auth_db.set_repo_access(repo_id, "42", "full", granted_by="1", expires_at=expired)
        knowledge = await self._make_knowledge(auth_db, tmp_path)
        # The row's confirmed GitHub id (as _insert_repo stores it), so the
        # grant itself is what is checked
        info = self._repo_info(repo_id, None, True, "private_filtered", {"id": 4242})
        allowed, reason, _ = await knowledge.check_access(info, "42", "find foo", "search")
        assert allowed is False
        assert "expired" in (reason or "")

    @pytest.mark.asyncio
    async def test_private_repo_valid_acl_allowed(self, auth_db, tmp_path):
        repo_id = await _insert_repo(
            auth_db, "https://github.com/owner/repo", "owner", "repo",
            guild_id=None, is_private=True, access_level="private_filtered",
        )
        await auth_db.set_repo_access(repo_id, "42", "full", granted_by="1")
        knowledge = await self._make_knowledge(auth_db, tmp_path)
        info = self._repo_info(repo_id, None, True, "private_filtered", {"id": 4242})
        allowed, reason, level = await knowledge.check_access(info, "42", "find foo", "search")
        assert allowed is True
        assert level == "full"


# ===================================================================
# P1-7 — support tool handlers
# ===================================================================


class _FakePerms:
    def __init__(self, view_channel: bool = True):
        self.view_channel = view_channel


class _FakeChannel:
    def __init__(self, visible: bool):
        self._visible = visible

    def permissions_for(self, member):
        return _FakePerms(view_channel=self._visible)


class _FakeGuild:
    def __init__(self, members: dict, channels: dict):
        self._members = members
        self._channels = channels

    def get_member(self, user_id):
        return self._members.get(user_id)

    def get_channel_or_thread(self, channel_id):
        return self._channels.get(channel_id)


def _make_member(administrator=False, manage_roles=False, manage_channels=False):
    return SimpleNamespace(
        guild_permissions=SimpleNamespace(
            administrator=administrator,
            manage_roles=manage_roles,
            manage_channels=manage_channels,
        )
    )


class _FakeSearchStorage:
    def __init__(self, rows):
        self._rows = rows

    async def search_message_index(self, **kwargs):
        return self._rows


class _FakeThreadStorage:
    def __init__(self, thread_record):
        self._record = thread_record
        self.updates = []

    async def get_support_thread(self, thread_id):
        if self._record and self._record["thread_id"] == str(thread_id):
            return self._record
        return None

    async def update_support_thread(self, thread_id, **kwargs):
        self.updates.append((thread_id, kwargs))
        return True


class TestSearchSupportHistoryAuthorization:
    def _rows(self):
        return [
            {
                "thread_id": None, "channel_id": "100", "author_id": "9",
                "timestamp": "2026-01-01", "content": "visible message", "jump_url": "",
            },
            {
                "thread_id": None, "channel_id": "200", "author_id": "9",
                "timestamp": "2026-01-02", "content": "restricted message", "jump_url": "",
            },
        ]

    def _ctx(self, guild, storage, user_id=42, guild_id=1):
        channel = SimpleNamespace(guild=guild)
        return ToolContext(
            channel_id=100,
            guild_id=guild_id,
            user_id=user_id,
            discord_channel=channel,
            storage=storage,
        )

    @pytest.mark.asyncio
    async def test_requires_guild_context(self):
        registry = get_pipeline_registry()
        ctx = ToolContext(storage=_FakeSearchStorage([]), guild_id=None)
        result = await registry.execute("search_support_history", {"query": "foo"}, ctx)
        assert result.status == "error"

    @pytest.mark.asyncio
    async def test_denied_when_member_unresolvable(self):
        registry = get_pipeline_registry()
        guild = _FakeGuild(members={}, channels={})
        ctx = self._ctx(guild, _FakeSearchStorage(self._rows()))
        result = await registry.execute("search_support_history", {"query": "message"}, ctx)
        assert result.status == "error"

    @pytest.mark.asyncio
    async def test_filters_out_inaccessible_channels(self):
        registry = get_pipeline_registry()
        member = _make_member()
        guild = _FakeGuild(
            members={42: member},
            channels={100: _FakeChannel(visible=True), 200: _FakeChannel(visible=False)},
        )
        ctx = self._ctx(guild, _FakeSearchStorage(self._rows()))
        result = await registry.execute("search_support_history", {"query": "message"}, ctx)
        assert result.status == "success"
        assert "visible message" in result.content
        assert "restricted message" not in result.content

    @pytest.mark.asyncio
    async def test_unresolvable_channel_rows_excluded(self):
        registry = get_pipeline_registry()
        member = _make_member()
        guild = _FakeGuild(members={42: member}, channels={})
        ctx = self._ctx(guild, _FakeSearchStorage(self._rows()))
        result = await registry.execute("search_support_history", {"query": "message"}, ctx)
        assert result.status == "success"
        assert "No support history found" in result.content


class TestUpdateThreadStatusAuthorization:
    def _record(self, guild_id="1", author_id="42"):
        return {
            "thread_id": "555",
            "guild_id": guild_id,
            "author_id": author_id,
            "status": "open",
        }

    def _ctx(self, storage, guild=None, user_id=42, guild_id=1):
        channel = SimpleNamespace(guild=guild)
        return ToolContext(
            channel_id=100,
            guild_id=guild_id,
            user_id=user_id,
            discord_channel=channel,
            storage=storage,
        )

    @pytest.mark.asyncio
    async def test_requires_guild_and_user(self):
        registry = get_pipeline_registry()
        storage = _FakeThreadStorage(self._record())
        ctx = ToolContext(storage=storage, guild_id=None, user_id=None)
        result = await registry.execute(
            "update_thread_status", {"thread_id": "555", "status": "resolved"}, ctx
        )
        assert result.status == "error"
        assert storage.updates == []

    @pytest.mark.asyncio
    async def test_unknown_thread_denied(self):
        registry = get_pipeline_registry()
        storage = _FakeThreadStorage(None)
        ctx = self._ctx(storage)
        result = await registry.execute(
            "update_thread_status", {"thread_id": "555", "status": "resolved"}, ctx
        )
        assert result.status == "error"
        assert storage.updates == []

    @pytest.mark.asyncio
    async def test_thread_in_other_guild_denied(self):
        registry = get_pipeline_registry()
        storage = _FakeThreadStorage(self._record(guild_id="999"))
        ctx = self._ctx(storage)
        result = await registry.execute(
            "update_thread_status", {"thread_id": "555", "status": "resolved"}, ctx
        )
        assert result.status == "error"
        assert storage.updates == []

    @pytest.mark.asyncio
    async def test_non_moderator_non_owner_denied(self):
        registry = get_pipeline_registry()
        storage = _FakeThreadStorage(self._record(author_id="777"))
        member = _make_member()
        guild = _FakeGuild(members={42: member}, channels={})
        ctx = self._ctx(storage, guild=guild)
        result = await registry.execute(
            "update_thread_status", {"thread_id": "555", "status": "resolved"}, ctx
        )
        assert result.status == "error"
        assert storage.updates == []

    @pytest.mark.asyncio
    async def test_thread_owner_allowed(self):
        registry = get_pipeline_registry()
        storage = _FakeThreadStorage(self._record(author_id="42"))
        member = _make_member()
        guild = _FakeGuild(members={42: member}, channels={})
        ctx = self._ctx(storage, guild=guild)
        result = await registry.execute(
            "update_thread_status", {"thread_id": "555", "status": "resolved"}, ctx
        )
        assert result.status == "success"
        assert storage.updates == [("555", {"status": "resolved"})]

    @pytest.mark.asyncio
    async def test_moderator_allowed_for_any_thread(self):
        registry = get_pipeline_registry()
        storage = _FakeThreadStorage(self._record(author_id="777"))
        member = _make_member(manage_channels=True)
        guild = _FakeGuild(members={42: member}, channels={})
        ctx = self._ctx(storage, guild=guild)
        result = await registry.execute(
            "update_thread_status",
            {"thread_id": "555", "status": "closed", "summary": "done"},
            ctx,
        )
        assert result.status == "success"
        assert storage.updates == [("555", {"status": "closed", "summary": "done"})]


# ===================================================================
# Repository tool results say whether they read public repositories only
# ===================================================================


class TestPublicRepoReadMark:
    async def _run(self, monkeypatch, repo_url, *, fail=False):
        import app.tools as tools

        async def fake_search(repo_url, *a, guild_id=None, user_id=None, requester=None, **k):
            await authorize_indexed_repo(repo_url, guild_id=guild_id, user_id=user_id, requester=requester)
            if fail:
                raise ToolExecutionError("search failed")
            return "results"

        monkeypatch.setattr(tools, "search_repository", fake_search)
        registry = get_pipeline_registry()
        ctx = ToolContext(guild_id=1, user_id=42)
        return await registry.execute("search_codebase", {"repo_url": repo_url, "query": "x"}, ctx)

    @pytest.mark.asyncio
    async def test_public_row_is_marked(self, auth_db, monkeypatch):
        await _insert_repo(auth_db, "https://github.com/owner/pub", "owner", "pub")
        result = await self._run(monkeypatch, "owner/pub")
        assert result.status == "success" and result.metadata == {"public_repo_read": True}

    @pytest.mark.asyncio
    async def test_failed_public_read_is_not_marked(self, auth_db, monkeypatch):
        await _insert_repo(auth_db, "https://github.com/owner/pub", "owner", "pub")
        result = await self._run(monkeypatch, "owner/pub", fail=True)
        assert result.status == "error" and not (result.metadata or {}).get("public_repo_read")

    @pytest.mark.asyncio
    async def test_restricted_row_is_not_marked_even_when_allowed(self, auth_db, monkeypatch):
        import app.tools as tools

        await _insert_repo(
            auth_db, "https://github.com/owner/priv", "owner", "priv",
            guild_id="1", is_private=True, access_level="private",
        )

        async def allow(*a, **k):
            return None

        monkeypatch.setattr(tools, "_authorize_restricted", allow)
        result = await self._run(monkeypatch, "owner/priv")
        assert result.status == "success" and result.metadata == {"public_repo_read": False}

    @pytest.mark.asyncio
    async def test_unindexed_repo_is_not_marked(self, auth_db, monkeypatch):
        result = await self._run(monkeypatch, "owner/nope")
        assert result.status == "error" and not (result.metadata or {}).get("public_repo_read")

    @pytest.mark.asyncio
    @pytest.mark.parametrize("tool,func,args", [
        ("fetch_github_repo", "fetch_github_info", {"repo_url": "owner/pub"}),
        ("get_file_content", "get_github_file_content", {"repo_url": "owner/pub", "file_path": "a.py"}),
        ("list_symbols", "list_repository_symbols", {"repo_url": "owner/pub"}),
    ])
    async def test_every_repository_tool_carries_the_mark(self, auth_db, monkeypatch, tool, func, args):
        import app.tools as tools

        await _insert_repo(auth_db, "https://github.com/owner/pub", "owner", "pub")

        async def fake(repo_url, *a, guild_id=None, user_id=None, requester=None, **k):
            await authorize_indexed_repo(repo_url, guild_id=guild_id, user_id=user_id, requester=requester)
            return "ok"

        monkeypatch.setattr(tools, func, fake)
        result = await get_pipeline_registry().execute(tool, args, ToolContext(guild_id=1, user_id=42))
        assert result.status == "success" and result.metadata == {"public_repo_read": True}

    @pytest.mark.asyncio
    async def test_row_that_is_not_private_but_not_public_level_is_not_marked(self, auth_db, monkeypatch):
        import app.tools as tools

        await _insert_repo(
            auth_db, "https://github.com/owner/odd", "owner", "odd",
            guild_id="1", is_private=False, access_level="restricted",
        )

        async def allow(*a, **k):
            return None

        monkeypatch.setattr(tools, "_authorize_restricted", allow)
        result = await self._run(monkeypatch, "owner/odd")
        assert result.metadata == {"public_repo_read": False}

    @pytest.mark.asyncio
    async def test_restricted_guild_row_shadows_a_public_global_row(self, auth_db, monkeypatch):
        import app.tools as tools

        await _insert_repo(auth_db, "https://github.com/owner/both", "owner", "both")
        await _insert_repo(
            auth_db, "https://github.com/owner/both", "owner", "both",
            guild_id="1", is_private=True, access_level="private",
        )

        async def allow(*a, **k):
            return None

        monkeypatch.setattr(tools, "_authorize_restricted", allow)
        result = await self._run(monkeypatch, "owner/both")
        assert result.metadata == {"public_repo_read": False}

    @pytest.mark.asyncio
    async def test_no_authorization_and_mixed_reads_are_not_public(self):
        import app.tools as tools

        async def no_auth():
            return "x"

        async def mixed():
            tools._repo_reads.get().extend([True, False])
            return "x"

        async def boom():
            tools._repo_reads.get().append(True)
            raise ValueError("unexpected")

        assert (await tools._repo_tool_result(no_auth())).metadata == {"public_repo_read": False}
        assert (await tools._repo_tool_result(mixed())).metadata == {"public_repo_read": False}
        with pytest.raises(ValueError):
            await tools._repo_tool_result(boom())
        assert tools._repo_reads.get() is None  # reset even after an unexpected error
