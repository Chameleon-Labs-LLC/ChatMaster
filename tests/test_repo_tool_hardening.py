"""End-to-end hardening tests for repository tool authorization (P0-4).

Covers the call-site wiring and filtering gaps on top of
tests/test_repo_tool_authorization.py:
- repo tools registered in the pipeline registry with ToolContext-bound auth
- execute_tool / LLMClient.complete forwarding requester identity
- RepoSecurityFilter enforcement ('filtered' grants get redacted content,
  credential-fishing queries blocked) in the tools path
- repo_index visibility migration for pre-fix rows
- _update_repo_index re-validating visibility on refresh
"""
from __future__ import annotations

import base64
import json
from unittest.mock import MagicMock

import aiohttp
import pytest

from app.storage import Storage
from app.time_utils import utcnow
from app.tool_pipeline import ToolContext
from app.tools import (
    ToolExecutionError,
    authorize_indexed_repo,
    execute_tool,
    get_available_tools,
    get_github_file_content,
    get_pipeline_registry,
    search_repository,
)

REPO_TOOL_NAMES = {"fetch_github_repo", "get_file_content", "search_codebase", "list_symbols"}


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
    metadata_json: str | None = None,
) -> int:
    if metadata_json is None and (is_private or access_level != "public"):
        # A restricted row is read only under its recorded GitHub id (#128).
        metadata_json = '{"id": 4242}'
    async with storage.get_connection() as db:
        cur = await db.execute(
            """
            INSERT INTO repo_index (
                guild_id, repo_url, repo_owner, repo_name,
                indexed_at, is_private, access_level, metadata_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                guild_id, repo_url, owner, name, _iso(utcnow()),
                int(is_private), access_level, metadata_json,
            ),
        )
        await db.commit()
        return cur.lastrowid


@pytest.fixture
async def auth_db(tmp_path, monkeypatch):
    db_path = str(tmp_path / "hardening_test.sqlite3")
    monkeypatch.setenv("DB_PATH", db_path)
    storage = Storage(db_path)
    await storage.init()
    yield storage
    await storage.close_all_connections()


class _FakeCacheManager:
    """In-memory stand-in for the global RepoCacheManager."""

    def __init__(self, file_content: str | None = None, metadata: dict | None = None):
        self._file_content = file_content
        self._metadata = metadata

    async def get_metadata(self, owner, repo):
        return self._metadata

    async def set_metadata(self, owner, repo, data):
        self._metadata = data

    async def get_file_content(self, owner, repo, file_path, binding=None):
        return self._file_content

    async def set_file_content(self, owner, repo, file_path, content, content_hash=None,
                               binding=None):
        self._file_content = content


# ===================================================================
# Pipeline registry: repo tools exist and bind auth to the ToolContext
# ===================================================================


class TestPipelineRepoTools:
    def test_repo_tools_registered(self):
        registry = get_pipeline_registry()
        assert REPO_TOOL_NAMES <= set(registry.tools)

    def test_pipeline_schemas_match_legacy_definitions(self):
        registry = get_pipeline_registry()
        legacy = {
            t["function"]["name"]: t["function"] for t in get_available_tools()
        }
        assert set(legacy) == REPO_TOOL_NAMES
        for name, spec in legacy.items():
            tool_def = registry.tools[name]
            assert tool_def.description == spec["description"]
            assert tool_def.parameters == spec["parameters"]

    @pytest.mark.asyncio
    async def test_search_codebase_denied_for_unindexed_repo(self, auth_db):
        registry = get_pipeline_registry()
        ctx = ToolContext(channel_id=1, guild_id=1, user_id=42)
        result = await registry.execute(
            "search_codebase", {"repo_url": "owner/unindexed", "query": "foo"}, ctx
        )
        assert result.status == "error"
        assert "not indexed" in result.content

    @pytest.mark.asyncio
    async def test_get_file_content_denied_without_acl(self, auth_db):
        await _insert_repo(
            auth_db, "https://github.com/owner/priv", "owner", "priv",
            guild_id=None, is_private=True, access_level="private_filtered",
        )
        registry = get_pipeline_registry()
        ctx = ToolContext(channel_id=1, guild_id=1, user_id=42)
        result = await registry.execute(
            "get_file_content",
            {"repo_url": "owner/priv", "file_path": "main.py"},
            ctx,
        )
        assert result.status == "error"
        assert "do not have access" in result.content

    @pytest.mark.asyncio
    async def test_handler_forwards_ctx_identity(self, monkeypatch):
        seen: dict = {}

        async def fake_search(repo_url, query, file_pattern, search_type, max_results,
                              guild_id=None, user_id=None, requester=None):
            seen.update(guild_id=guild_id, user_id=user_id, repo_url=repo_url)
            return "OK"

        monkeypatch.setattr("app.tools.search_repository", fake_search)
        registry = get_pipeline_registry()
        ctx = ToolContext(channel_id=1, guild_id=123, user_id=456)
        result = await registry.execute(
            "search_codebase", {"repo_url": "owner/repo", "query": "foo"}, ctx
        )
        assert result.status == "success"
        assert seen["guild_id"] == 123
        assert seen["user_id"] == 456


# ===================================================================
# execute_tool and LLMClient.complete identity wiring
# ===================================================================


class TestIdentityWiring:
    @pytest.mark.asyncio
    async def test_execute_tool_forwards_identity(self, monkeypatch):
        seen: dict = {}

        async def fake_search(repo_url, query, file_pattern, search_type, max_results,
                              guild_id=None, user_id=None):
            seen.update(guild_id=guild_id, user_id=user_id)
            return "OK"

        monkeypatch.setattr("app.tools.search_repository", fake_search)
        result = await execute_tool(
            "search_codebase",
            {"repo_url": "owner/repo", "query": "foo"},
            channel_id=1,
            guild_id=9,
            user_id=8,
        )
        assert result == "OK"
        assert seen == {"guild_id": 9, "user_id": 8}

    @pytest.mark.asyncio
    async def test_complete_forwards_identity_to_execute_tool(self, monkeypatch):
        from app.llm_client import LLMClient
        from tests.test_model_families import _make_settings

        client = LLMClient(_make_settings("gpt-5"))
        seen: dict = {}

        async def fake_execute_tool(tool_name, tool_args, channel_id=None,
                                    guild_id=None, user_id=None):
            seen.update(
                tool_name=tool_name,
                channel_id=channel_id,
                guild_id=guild_id,
                user_id=user_id,
            )
            return "TOOL RESULT"

        async def fake_acompletion(**kwargs):
            return {
                "choices": [
                    {
                        "message": {
                            "content": "",
                            "tool_calls": [
                                {
                                    "function": {
                                        "name": "search_codebase",
                                        "arguments": json.dumps(
                                            {"repo_url": "owner/repo", "query": "foo"}
                                        ),
                                    }
                                }
                            ],
                        },
                        "finish_reason": "tool_calls",
                    }
                ]
            }

        monkeypatch.setattr("app.llm_client.execute_tool", fake_execute_tool)
        monkeypatch.setattr(client, "_acompletion_compat", fake_acompletion)

        result = await client.complete(
            user_id=777,
            messages=[{"role": "user", "content": "search my repo"}],
            channel_id=555,
            guild_id=888,
            enable_tools=True,
        )
        assert "TOOL RESULT" in result
        assert seen["tool_name"] == "search_codebase"
        assert seen["channel_id"] == 555
        assert seen["guild_id"] == 888
        assert seen["user_id"] == 777


# ===================================================================
# Filtered-access enforcement in the tools path
# ===================================================================


class TestFilteredAccessEnforcement:
    SECRET_LINE = 'api_key = "hunter2hunter2"'

    @pytest.mark.asyncio
    async def test_filtered_grant_gets_redacted_file_content(self, auth_db, monkeypatch):
        repo_id = await _insert_repo(
            auth_db, "https://github.com/owner/priv", "owner", "priv",
            guild_id=None, is_private=True, access_level="private_filtered",
        )
        await auth_db.set_repo_access(repo_id, "42", "filtered", granted_by="1")
        # A restricted repo never uses the shared cache (#128): the content
        # comes from GitHub on every call, and is redacted on the way out.
        cache = _FakeCacheManager(file_content="stale shared-cache content")
        monkeypatch.setattr("app.tools._cache_manager", cache)
        # A dummy server token: a restricted row is read with it, and the
        # fake session below refuses the read without it.
        monkeypatch.setenv("GITHUB_TOKEN", "dummy-test-token")
        body = {
            # "id" also answers the identity check of the restricted row
            "type": "file", "size": 40, "sha": "abc", "id": 4242,
            "content": base64.b64encode(
                f"{self.SECRET_LINE}\nprint('hello')\n".encode()
            ).decode(),
        }

        class _Resp:
            status = 200
            headers: dict = {}

            async def json(self):
                return body

            def raise_for_status(self):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

        requested = []

        class _Session:
            def __init__(self, *a, **k):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

            def get(self, url, headers=None, **kwargs):
                # A restricted row is read by its recorded GitHub id, never by
                # name (the name may now belong to another repository).
                requested.append(str(url))
                if "/repositories/4242/contents/" not in str(url):
                    raise AssertionError(f"restricted read not scoped to the repo id: {url}")
                if (headers or {}).get("Authorization") != "token dummy-test-token":
                    raise AssertionError("restricted read sent without the server token")
                return _Resp()

        monkeypatch.setattr(aiohttp, "ClientSession", _Session)
        result = await get_github_file_content(
            "owner/priv", "config.py", guild_id="1", user_id="42"
        )
        assert requested and all("/repositories/4242/contents/" in u for u in requested)
        assert requested[0].endswith("/repositories/4242/contents/config.py")
        assert "stale" not in result
        assert cache._file_content == "stale shared-cache content"  # never written
        assert "hunter2hunter2" not in result
        assert "[REDACTED]" in result
        assert "hello" in result

    @pytest.mark.asyncio
    async def test_public_repo_content_not_redacted(self, auth_db, monkeypatch):
        await _insert_repo(
            auth_db, "https://github.com/owner/pub", "owner", "pub",
            guild_id=None, is_private=False, access_level="public",
            # A public row uses the shared cache only with a recorded
            # GitHub id (#132 review)
            metadata_json='{"id": 4242}',
        )
        monkeypatch.setattr(
            "app.tools._cache_manager",
            _FakeCacheManager(file_content=f"{self.SECRET_LINE}\nprint('hello')"),
        )
        result = await get_github_file_content(
            "owner/pub", "config.py", guild_id="1", user_id="42"
        )
        assert "hunter2hunter2" in result

    @pytest.mark.asyncio
    async def test_credential_query_blocked_for_private_repo(self, auth_db):
        repo_id = await _insert_repo(
            auth_db, "https://github.com/owner/priv", "owner", "priv",
            guild_id=None, is_private=True, access_level="private_filtered",
        )
        await auth_db.set_repo_access(repo_id, "42", "filtered", granted_by="1")
        with pytest.raises(ToolExecutionError, match="blocked"):
            await search_repository(
                "owner/priv", "what is the api key",
                guild_id="1", user_id="42",
            )

    @pytest.mark.asyncio
    async def test_authorize_reports_user_access_level(self, auth_db):
        repo_id = await _insert_repo(
            auth_db, "https://github.com/owner/priv", "owner", "priv",
            guild_id=None, is_private=True, access_level="private_filtered",
        )
        await auth_db.set_repo_access(repo_id, "42", "filtered", granted_by="1")
        info = await authorize_indexed_repo("owner/priv", guild_id="1", user_id="42")
        assert info["user_access"] == "filtered"

        await _insert_repo(
            auth_db, "https://github.com/owner/pub", "owner", "pub",
            guild_id=None, is_private=False, access_level="public",
        )
        info = await authorize_indexed_repo("owner/pub", guild_id="1", user_id="42")
        assert info["user_access"] == "full"

    @pytest.mark.asyncio
    async def test_global_public_repo_accessible_from_dm(self, auth_db):
        await _insert_repo(
            auth_db, "https://github.com/owner/pub", "owner", "pub",
            guild_id=None, is_private=False, access_level="public",
        )
        info = await authorize_indexed_repo("owner/pub", guild_id=None, user_id="42")
        assert info["repo_name"] == "pub"


# ===================================================================
# Legacy-data migration and visibility re-validation
# ===================================================================


class TestVisibilityMigration:
    @pytest.mark.asyncio
    async def test_unverified_public_rows_fail_closed(self, auth_db):
        legacy_id = await _insert_repo(
            auth_db, "https://github.com/owner/legacy", "owner", "legacy",
            guild_id=None, is_private=False, access_level="public",
            metadata_json=json.dumps({"private": False}),
        )
        # A complete proof: the marker, a numeric GitHub id and the indexed
        # commit the anonymous proof covered (#132 review).
        verified_id = await _insert_repo(
            auth_db, "https://github.com/owner/verified", "owner", "verified",
            guild_id=None, is_private=False, access_level="public",
            metadata_json=json.dumps({"private": False, "visibility_verified": True,
                                      "public_proof": "anonymous-commit", "id": 4242}),
        )
        async with auth_db.get_connection() as db:
            await db.execute("UPDATE repo_index SET commit_sha = ? WHERE id = ?",
                             ("deadbeef" * 5, verified_id))
            await db.commit()
        # The marker alone (no GitHub id, no indexed commit) is not a proof.
        marker_only_id = await _insert_repo(
            auth_db, "https://github.com/owner/markeronly", "owner", "markeronly",
            guild_id=None, is_private=False, access_level="public",
            metadata_json=json.dumps({"private": False, "visibility_verified": True,
                                      "public_proof": "anonymous-commit"}),
        )
        # Verified by an authenticated lookup only: no proof that the indexed
        # content is public, so it is re-checked too (#132 review).
        unproven_id = await _insert_repo(
            auth_db, "https://github.com/owner/unproven", "owner", "unproven",
            guild_id=None, is_private=False, access_level="public",
            metadata_json=json.dumps({"private": False, "visibility_verified": True}),
        )
        already_private_id = await _insert_repo(
            auth_db, "https://github.com/owner/priv", "owner", "priv",
            guild_id=None, is_private=True, access_level="private_full",
            metadata_json=None,
        )

        await auth_db.init()

        async with auth_db.get_connection() as db:
            async with db.execute(
                "SELECT id, is_private, access_level FROM repo_index"
            ) as cur:
                rows = {row[0]: (row[1], row[2]) for row in await cur.fetchall()}

        assert rows[legacy_id] == (1, "private_filtered")
        assert rows[verified_id] == (0, "public")
        assert rows[marker_only_id] == (1, "private_filtered")
        assert rows[unproven_id] == (1, "private_filtered")
        assert rows[already_private_id] == (1, "private_full")

    @pytest.mark.asyncio
    async def test_migrated_legacy_repo_requires_acl(self, auth_db):
        await _insert_repo(
            auth_db, "https://github.com/owner/legacy", "owner", "legacy",
            guild_id=None, is_private=False, access_level="public",
            metadata_json=json.dumps({"private": False}),
        )
        await auth_db.init()
        with pytest.raises(ToolExecutionError, match="do not have access"):
            await authorize_indexed_repo("owner/legacy", guild_id="1", user_id="42")

    @pytest.mark.asyncio
    async def test_update_repo_index_revalidates_visibility(self, auth_db, tmp_path):
        import aiosqlite

        from app.repo_knowledge import RepositoryKnowledge

        repo_id = await _insert_repo(
            auth_db, "https://github.com/owner/legacy", "owner", "legacy",
            guild_id=None, is_private=True, access_level="private_filtered",
        )

        db = await aiosqlite.connect(auth_db.db_path)
        try:
            knowledge = RepositoryKnowledge(
                db=db,
                cache_manager=MagicMock(),
                clone_dir=str(tmp_path / "clones"),
            )
            metadata = {"private": False, "visibility_verified": True}
            await knowledge._update_repo_index(
                repo_id, "abc123", "full", metadata,
                is_private=False, access_level="public",
            )
            async with db.execute(
                "SELECT is_private, access_level FROM repo_index WHERE id = ?",
                (repo_id,),
            ) as cur:
                row = await cur.fetchone()
        finally:
            await db.close()

        assert row == (0, "public")
