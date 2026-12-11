"""PR #132 review round 29: repo_cache, repo_knowledge and tools.

Covers:
- an unreadable cache entry (PermissionError on stat) is a cache miss
- the public-content proof treats a commit body without a valid ``sha``
  string as unreadable (retry later), a valid but different sha as definite
- a token's "public" needs an anonymous lookup that agrees, for the same
  GitHub id; a rate-limited confirmation leaves the row unverified with a
  non-definite status
- anonymous git runs with an empty HOME, so libcurl reads no .netrc
- an explicit indexing_mode that differs from the stored one rebuilds the
  index in that mode; an omitted or equal mode keeps the row as it is
- a row that changes while its rebuild is being proven fails the rebuild
- a symbol read is bound to the authorized GitHub id and visibility version
- a local search that stops at the cap shows its total as a lower bound
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

import app.repo_knowledge as rk
from app.repo_cache import RepoCacheManager
from tests import test_repo_visibility_review as _review
from tests.test_repo_visibility_review import (
    NAME,
    OWNER,
    URL,
    _insert_repo,
    _scripted,
    _seed_index,
)

# The shared fixtures, bound by assignment so pytest finds them here.
auth_db = _review.auth_db
knowledge = _review.knowledge
server_token = _review.server_token

SHA = "deadbeef" + "0" * 32


# --- repo_cache -----------------------------------------------------------


class TestUnreadableCache:
    @pytest.mark.parametrize("entry", ["metadata", "overview"])
    async def test_permission_error_on_stat_is_a_miss(self, tmp_path, monkeypatch, entry):
        cache = RepoCacheManager(cache_dir=str(tmp_path / "cache"))
        # Both entries exist and are readable first, so a miss below can only
        # come from the refused stat, not from an absent file (#132 review).
        await cache.set_metadata(OWNER, NAME, {"id": 5})
        await cache.set_overview(OWNER, NAME, {"formatted": "x"})
        assert await cache.get_metadata(OWNER, NAME) == {"id": 5}
        assert await cache.get_overview(OWNER, NAME) == {"formatted": "x"}

        target = cache._get_cache_path(cache._get_cache_key(OWNER, NAME, entry))
        assert target.exists()
        real_stat = Path.stat
        refused = []

        def denied(self, *a, **kw):
            if self == target:
                refused.append(self)
                raise PermissionError("denied")
            return real_stat(self, *a, **kw)

        monkeypatch.setattr(Path, "stat", denied)
        metadata = await cache.get_metadata(OWNER, NAME)
        overview = await cache.get_overview(OWNER, NAME)
        assert refused, "the refused entry was stat'ed"
        if entry == "metadata":
            assert metadata is None and overview == {"formatted": "x"}
        else:
            assert overview is None and metadata == {"id": 5}


# --- public-content proof --------------------------------------------------


class TestCommitShaValidation:
    @pytest.mark.parametrize("body", [{}, {"sha": None}, {"sha": 12}, {"sha": "not-a-sha"},
                                      {"sha": "deadbeef"}])
    async def test_body_without_a_valid_sha_is_unreadable(self, knowledge, body):
        knowledge._get_commit_json = AsyncMock(return_value=(body, 200))
        proven, status, reason, definite = await knowledge._prove_public_content(
            OWNER, NAME, SHA, None, 77)
        assert (proven, status, definite) == (False, 200, False)
        assert "unreadable" in reason

    async def test_valid_other_sha_is_definite(self, knowledge):
        knowledge._get_commit_json = AsyncMock(return_value=({"sha": "a" * 40}, 200))
        proven, _status, reason, definite = await knowledge._prove_public_content(
            OWNER, NAME, SHA, None, 77)
        assert proven is False and definite is True
        assert "another commit" in reason

    async def test_matching_sha_proves(self, knowledge):
        knowledge._get_commit_json = AsyncMock(return_value=({"sha": SHA.upper()}, 200))
        proven, *_ = await knowledge._prove_public_content(OWNER, NAME, SHA, None, 77)
        assert proven is True


# --- anonymous confirmation of "public" -------------------------------------


class TestAnonymousConfirmation:
    async def test_agreeing_anonymous_lookup_makes_it_public(self, knowledge, server_token):
        fake, calls = _scripted([({"private": False, "id": 5}, 200),
                                 ({"private": False, "id": 5}, 200)])
        knowledge._get_repo_json = fake
        meta, status = await knowledge._fetch_repo_metadata_with_status(
            OWNER, NAME, use_cache=False)
        assert status == 200
        assert meta["visibility_verified"] is True and meta["private"] is False
        assert meta["id"] == 5
        assert "Authorization" in calls[0] and "Authorization" not in calls[1]

    async def test_another_id_anonymously_is_not_public(self, knowledge, server_token):
        fake, calls = _scripted([({"private": False, "id": 5}, 200),
                                 ({"private": False, "id": 6}, 200)])
        knowledge._get_repo_json = fake
        meta, _status = await knowledge._fetch_repo_metadata_with_status(
            OWNER, NAME, use_cache=False)
        assert meta["visibility_verified"] is False and meta["private"] is True
        assert "id" not in meta
        assert len(calls) == 2  # no third (anonymous retry) request

    @pytest.mark.parametrize("authed_id,anon_id", [
        (None, None), (5, None), (None, 5), ("5", "5"), (True, True), (5.0, 5.0), (5, "5"),
        # Asymmetric pairs that compare equal in Python: each reply's id is
        # validated on its own (#132 review)
        (1, True), (True, 1), (5, 5.0), (5.0, 5),
    ])
    async def test_missing_or_invalid_ids_never_confirm(
            self, knowledge, server_token, authed_id, anon_id):
        def body(gh_id):
            return {"private": False} if gh_id is None else {"private": False, "id": gh_id}

        fake, calls = _scripted([(body(authed_id), 200), (body(anon_id), 200)])
        knowledge._get_repo_json = fake
        meta, _status = await knowledge._fetch_repo_metadata_with_status(
            OWNER, NAME, use_cache=False)
        assert meta["visibility_verified"] is False and meta["private"] is True
        assert len(calls) == 2

    @pytest.mark.parametrize("anon_status", [429, 403, 404, 500])
    async def test_failed_anonymous_lookup_is_unverified_with_its_status(
            self, knowledge, server_token, anon_status):
        fake, calls = _scripted([({"private": False, "id": 5}, 200), (None, anon_status)])
        knowledge._get_repo_json = fake
        meta, status = await knowledge._fetch_repo_metadata_with_status(
            OWNER, NAME, use_cache=False)
        assert status == anon_status
        assert meta["visibility_verified"] is False and meta["private"] is True
        assert len(calls) == 2
        # A rate limit is not definite: the heal checks the row again later.
        record = knowledge._failure_record(status)
        assert record["definite"] is (anon_status == 404)

    async def test_token_private_needs_no_anonymous_lookup(self, knowledge, server_token):
        fake, calls = _scripted([({"private": True, "id": 5}, 200)])
        knowledge._get_repo_json = fake
        meta, _ = await knowledge._fetch_repo_metadata_with_status(OWNER, NAME, use_cache=False)
        assert meta["visibility_verified"] is True and meta["private"] is True
        assert len(calls) == 1

    async def test_rate_limited_confirmation_keeps_the_row_restricted(
            self, auth_db, knowledge, server_token):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME,
                                     metadata_json=json.dumps({"id": 5}))
        fake, _ = _scripted([({"private": False, "id": 5}, 200), (None, 429)])
        knowledge._get_repo_json = fake
        updated, status = await knowledge.refresh_visibility(
            await knowledge.get_repository_by_id(repo_id))
        assert status == 429
        assert updated.is_private is True
        failure = updated.metadata["visibility_check_failed"]
        assert failure["definite"] is False


# --- anonymous git environment ----------------------------------------------


class TestAnonymousGitHome:
    def test_anonymous_env_has_an_empty_home(self, monkeypatch, tmp_path):
        real_home = tmp_path / "home"
        real_home.mkdir()
        (real_home / ".netrc").write_text("machine github.com login x password y\n")
        monkeypatch.setenv("HOME", str(real_home))
        monkeypatch.setenv("USERPROFILE", str(real_home))
        monkeypatch.setenv("NETRC", str(real_home / ".netrc"))
        env = rk._git_env(None, anonymous=True)
        assert env["HOME"] != str(real_home)
        assert os.path.isdir(env["HOME"]) and os.listdir(env["HOME"]) == []
        assert "NETRC" not in env
        if os.name == "nt":
            assert env["USERPROFILE"] == env["HOME"]

    def test_authenticated_env_keeps_home(self, monkeypatch, tmp_path):
        monkeypatch.setenv("HOME", str(tmp_path))
        assert rk._git_env("tok")["HOME"] == str(tmp_path)


# --- index_repository -------------------------------------------------------


def _prepare_index(knowledge, tmp_path, responses):
    knowledge._clone_repository_unlocked = AsyncMock(return_value=tmp_path)
    knowledge._get_commit_sha = AsyncMock(return_value="deadbeef")
    fake, calls = _scripted(responses)
    knowledge._get_repo_json = fake
    return calls


async def _set_mode(storage, repo_id, mode):
    async with storage.get_connection() as db:
        await db.execute("UPDATE repo_index SET indexing_mode = ? WHERE id = ?", (mode, repo_id))
        await db.commit()


class TestExplicitIndexingMode:
    async def _verified_row(self, auth_db):
        repo_id = await _insert_repo(
            auth_db, URL, OWNER, NAME,
            metadata_json=json.dumps({"private": True, "visibility_verified": True, "id": 7}))
        await _set_mode(auth_db, repo_id, "docs_only")
        return repo_id

    async def test_a_different_mode_rebuilds_in_that_mode(self, auth_db, knowledge,
                                                          server_token, tmp_path):
        repo_id = await self._verified_row(auth_db)
        _prepare_index(knowledge, tmp_path, [({"private": True, "id": 7}, 200)])
        info = await knowledge.index_repository(URL, guild_id="1", indexing_mode="full")
        assert info.id == repo_id
        assert info.indexing_mode == "full"
        knowledge._clone_repository_unlocked.assert_awaited()

    @pytest.mark.parametrize("mode", [None, "docs_only"])
    async def test_an_omitted_or_equal_mode_keeps_the_row(self, auth_db, knowledge,
                                                          server_token, tmp_path, mode):
        await self._verified_row(auth_db)
        info = await knowledge.index_repository(URL, guild_id="1", indexing_mode=mode)
        assert info.indexing_mode == "docs_only"
        # The fixture's clone mock raises: nothing was cloned or rebuilt.


class TestRebuildRace:
    async def test_row_changed_during_the_proof_fails_the_rebuild(
            self, auth_db, knowledge, server_token, tmp_path):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME,
                                     metadata_json=json.dumps({"id": 7}))
        _prepare_index(knowledge, tmp_path, [({"private": False, "id": 7}, 200),
                                             ({"private": False, "id": 7}, 200)])
        knowledge._clear_before_public = AsyncMock()

        async def proof_while_a_refresh_commits(*_a, **_kw):
            # A visibility refresh (no clone lock) records the repo as
            # private while the anonymous proof is in flight.
            async with auth_db.get_connection() as db:
                await db.execute(
                    "UPDATE repo_index SET metadata_json = ? WHERE id = ?",
                    (json.dumps({"id": 7, "private": True, "visibility_verified": True}),
                     repo_id))
                await db.commit()
            return True, 200, "", True

        knowledge._prove_public_content = proof_while_a_refresh_commits
        with pytest.raises(RuntimeError, match="changed while it was being indexed"):
            await knowledge.index_repository(URL, guild_id="1", force_refresh=True)
        info = await knowledge.get_repository_by_id(repo_id)
        assert info.is_private is True and info.access_level == "private_filtered"
        knowledge._clear_before_public.assert_not_called()


# --- symbol reads ------------------------------------------------------------


class TestSymbolReadBinding:
    async def _row(self, auth_db):
        repo_id = await _insert_repo(
            auth_db, URL, OWNER, NAME,
            metadata_json=json.dumps({"id": 5, "visibility_version": "v1"}))
        await _seed_index(auth_db, repo_id)
        return repo_id

    async def test_bound_read_returns_symbols_for_the_authorized_row(self, auth_db, knowledge):
        repo_id = await self._row(auth_db)
        found = await knowledge.search_symbols(
            repo_id, commit_sha="deadbeef", bind_row=True, github_id=5,
            visibility_version="v1")
        assert [s.symbol_name for s in found] == ["private_helper"]

    @pytest.mark.parametrize("gh_id,version", [(6, "v1"), (5, "v2"), (5, None), (None, "v1")])
    async def test_another_identity_or_version_returns_nothing(
            self, auth_db, knowledge, gh_id, version):
        repo_id = await self._row(auth_db)
        found = await knowledge.search_symbols(
            repo_id, commit_sha="deadbeef", bind_row=True, github_id=gh_id,
            visibility_version=version)
        assert found == []

    async def test_tool_binds_the_read(self, auth_db, monkeypatch, tmp_path):
        import app.tools as tools_mod
        # The real get_repo_knowledge builds its cache and clone folders:
        # both under tmp_path, never the developer's .repo_cache (#132 review).
        monkeypatch.setenv("REPO_CACHE_DIR", str(tmp_path / "repo_cache"))
        real_init = rk.RepositoryKnowledge.__init__

        def init(self, *args, **kwargs):
            kwargs["clone_dir"] = str(tmp_path / "clones")
            real_init(self, *args, **kwargs)

        monkeypatch.setattr(rk.RepositoryKnowledge, "__init__", init)
        repo_id = await self._row(auth_db)
        await auth_db.set_repo_access(repo_id, "42", "full", granted_by="1")
        seen = {}
        real = rk.RepositoryKnowledge.search_symbols

        async def spy(self, *a, **kw):
            seen.update(kw)
            return await real(self, *a, **kw)

        monkeypatch.setattr(rk.RepositoryKnowledge, "search_symbols", spy)
        await tools_mod.list_repository_symbols(f"{OWNER}/{NAME}", guild_id="1", user_id="42")
        assert seen["bind_row"] is True
        assert seen["github_id"] == 5 and seen["visibility_version"] == "v1"


# --- search display ------------------------------------------------------------


class TestLowerBoundTotal:
    """Local backends only (the GitHub backend's incomplete-results wording
    is covered with its own formatter changes)."""

    async def _search(self, auth_db, monkeypatch, method, count, truncated):
        import app.repo_search as rs
        import app.tools as tools_mod
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME, guild_id=None,
                                     is_private=False, access_level="public",
                                     metadata_json=json.dumps({"id": 5}))
        assert repo_id
        hits = [rs.SearchResult(file_path="a.py", line_number=i, line_content="loop",
                                context_before=[], context_after=[])
                for i in range(1, count + 1)]

        class _Mgr:
            def __init__(self, cache):
                pass

            async def search_codebase(self, **kw):
                return rs.SearchResponse(query="loop", repo_owner=OWNER, repo_name=NAME,
                                         results=hits, total_count=count,
                                         search_method=method, truncated=truncated)

        monkeypatch.setattr(rs, "RepoSearchManager", _Mgr)
        monkeypatch.setattr(tools_mod, "get_cache_manager", lambda: MagicMock())
        return await tools_mod.search_repository(f"{OWNER}/{NAME}", "loop", guild_id="1",
                                                 user_id="42", max_results=5)

    @pytest.mark.parametrize("method", ["local_builtin", "local_ripgrep"])
    async def test_truncated_local_search_shows_more_than(self, auth_db, monkeypatch, method):
        out = await self._search(auth_db, monkeypatch, method, 5, True)
        assert f"**Method:** {method}" in out
        assert "**Total matches:** more than 5" in out

    @pytest.mark.parametrize("method", ["local_builtin", "local_ripgrep"])
    async def test_untruncated_local_search_shows_the_exact_count(
            self, auth_db, monkeypatch, method):
        out = await self._search(auth_db, monkeypatch, method, 3, False)
        assert "**Total matches:** 3" in out
        assert "more than" not in out and "at least" not in out
        assert "**Showing:** 3 results" in out
