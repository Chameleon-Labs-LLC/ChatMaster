"""PR #132 review round 48 (#128).

Covers:
- bound overview and file cache entries are stored per repository
  generation, so a late write for an older one never replaces the current
  entry; invalidation removes every generation
- the heal waits for GitHub's primary rate-limit reset (X-RateLimit-Reset),
  and the later deadline when Retry-After is also given
- a rebuild whose selected row was removed while it waited for the clone
  lock is a retryable conflict, never a rebuild of another legacy row
- a row removed during its heal lookup still stops the pass on a rate limit
- a pending clone deletion whose ledger update failed stays pending
- a local search result is not served once the API search can run
- an admitted search checkout is kept until its replacement is admitted
- the index command accepts a URL with an upper-case scheme and host
- a missing file of a public row whose visibility check was inconclusive
  is a retryable error, not "File not found"
- an overview whose README or tree failed says it is incomplete
- the unverified-row refusal names who can re-check and who can grant
"""
from __future__ import annotations

import asyncio
import json
import time
from typing import Any, Dict
from unittest.mock import AsyncMock

import pytest

import app.repo_knowledge as rk
import app.tools as tools_mod
from app.repo_cache import RepoCacheManager
from app.repo_search import (
    SEARCH_CLONE_ID_MARKER, RepoSearchManager, RepositoryIdentityError, SearchResponse,
)
from app.tools import ToolExecutionError
from tests import test_repo_visibility_review as _review
from tests.test_repo_round35_tools import _authorize_as, _patch_session, _Resp
from tests.test_repo_round35_tools import _row as _tool_row
from tests.test_repo_visibility_review import NAME, OWNER, URL, _insert_repo, _scripted
from tests.test_repo_visibility_round38 import _release_and_drain
from tests.test_repo_visibility_round43 import freeze_github_clock

# The shared fixtures, bound by assignment so pytest finds them here.
auth_db = _review.auth_db
knowledge = _review.knowledge
no_token = _review.no_token
server_token = _review.server_token


@pytest.fixture(autouse=True)
def _fresh_clone_lock(monkeypatch):
    """A fresh clone lock per test (see round 33)."""
    monkeypatch.setitem(rk._CLONE_LOCKS, f"{OWNER}/{NAME}".lower(), asyncio.Lock())


# ------------------------------- 4867973269: per-generation cache entries


class TestCachePerGeneration:
    async def test_late_overview_write_keeps_the_current_entry(self, tmp_path):
        cache = RepoCacheManager(cache_dir=str(tmp_path / "c"))
        await cache.set_overview(OWNER, NAME, {"formatted_output": "v2"}, binding="v2")
        # A request that started before the rebuild finishes last
        await cache.set_overview(OWNER, NAME, {"formatted_output": "v1"}, binding="v1")
        current = await cache.get_overview(OWNER, NAME, binding="v2")
        assert current is not None and current["formatted_output"] == "v2"

    async def test_late_file_write_keeps_the_current_entry(self, tmp_path):
        cache = RepoCacheManager(cache_dir=str(tmp_path / "c"))
        await cache.set_file_content(OWNER, NAME, "a.py", "new", binding="v2")
        await cache.set_file_content(OWNER, NAME, "a.py", "old", binding="v1")
        assert await cache.get_file_content(OWNER, NAME, "a.py", binding="v2") == "new"
        assert await cache.get_file_content(OWNER, NAME, "a.py", binding="v1") == "old"

    async def test_invalidation_removes_every_generation(self, tmp_path):
        cache = RepoCacheManager(cache_dir=str(tmp_path / "c"))
        for binding in ("v1", "v2", None):
            await cache.set_overview(OWNER, NAME, {"formatted_output": "x"}, binding=binding)
            await cache.set_file_content(OWNER, NAME, "a.py", "x", binding=binding)
        # Another repository whose name starts with this one's is kept
        await cache.set_overview(OWNER, NAME + "_overview", {"formatted_output": "y"},
                                 binding="v1")
        await cache.invalidate_repo(OWNER, NAME, strict=True)
        for binding in ("v1", "v2", None):
            assert await cache.get_overview(OWNER, NAME, binding=binding) is None
            assert await cache.get_file_content(OWNER, NAME, "a.py", binding=binding) is None
        assert await cache.get_overview(OWNER, NAME + "_overview", binding="v1") is not None


# ------------------------------- 4867973284: primary rate-limit reset


class _Headers:
    def __init__(self, status: int, headers: Dict[str, str], body: str = ""):
        self.status = status
        self.headers = headers
        self._body = body

    async def text(self):
        return self._body


def _frozen_reset(monkeypatch, seconds: int) -> str:
    """An X-RateLimit-Reset header ``seconds`` after a fixed clock, which the
    parser reads as well: the wait is exact (#132 review)."""
    now = freeze_github_clock(monkeypatch)
    return str(int(now.timestamp()) + seconds)


class TestPrimaryRateLimitReset:
    async def test_403_with_no_requests_left_waits_for_the_reset(self, monkeypatch):
        reset = _frozen_reset(monkeypatch, 2700)
        status = await rk._github_status(_Headers(403, {
            "X-RateLimit-Remaining": "0", "X-RateLimit-Reset": reset}))
        assert status == 403 and status.retry_after == 2700.0

    async def test_429_with_no_requests_left_waits_for_the_reset(self, monkeypatch):
        reset = _frozen_reset(monkeypatch, 900)
        status = await rk._github_status(_Headers(429, {
            "X-RateLimit-Remaining": "0", "X-RateLimit-Reset": reset}))
        assert status == 429 and status.retry_after == 900.0

    async def test_the_later_deadline_wins(self, monkeypatch):
        reset = _frozen_reset(monkeypatch, 900)
        later_reset = await rk._github_status(_Headers(403, {
            "X-RateLimit-Remaining": "0", "X-RateLimit-Reset": reset, "Retry-After": "60"}))
        assert later_reset.retry_after == 900.0
        later_retry = await rk._github_status(_Headers(429, {
            "X-RateLimit-Remaining": "0", "X-RateLimit-Reset": reset, "Retry-After": "3600"}))
        assert later_retry.retry_after == 3600.0

    async def test_reset_ignored_while_requests_remain(self):
        reset = str(int(time.time()) + 900)
        status = await rk._github_status(_Headers(403, {
            "X-RateLimit-Remaining": "12", "X-RateLimit-Reset": reset},
            body='{"message": "Resource not accessible"}'))
        assert rk._is_permission_denied(status)

    @pytest.mark.parametrize("reset", ["junk", "0", "inf"])
    async def test_unusable_reset_is_a_plain_status(self, reset):
        status = await rk._github_status(_Headers(403, {
            "X-RateLimit-Remaining": "0", "X-RateLimit-Reset": reset}))
        assert status == 403 and not hasattr(status, "retry_after")


# ------------------------------- 4867973286: rebuild of another legacy row


class _CountingLock(asyncio.Lock):
    """A clone lock that signals its second acquisition attempt."""

    def __init__(self):
        super().__init__()
        self.attempts = 0
        self.second_attempt = asyncio.Event()

    async def acquire(self):
        self.attempts += 1
        if self.attempts == 2:
            self.second_attempt.set()
        return await super().acquire()


class TestRebuildKeepsTheSelectedRow:
    async def test_removed_row_is_a_conflict(self, auth_db, knowledge, no_token, monkeypatch):
        upper = await _insert_repo(auth_db, "https://github.com/Org/Project", "Org", "Project")
        lower = await _insert_repo(auth_db, "https://github.com/org/project", "org", "project",
                                   metadata_json=json.dumps({"id": 9}))

        lock = _CountingLock()
        monkeypatch.setitem(rk._CLONE_LOCKS, "org/project", lock)

        async def lock_then_token(user_id):
            # /repo remove of the selected row takes the clone lock before
            # the rebuild's second acquisition (not counted as an attempt)
            await asyncio.Lock.acquire(lock)
            return None

        knowledge._user_github_token = lock_then_token
        task = asyncio.create_task(knowledge.index_repository(
            "https://github.com/Org/Project", guild_id="1", force_refresh=True))
        try:
            await asyncio.wait_for(lock.second_attempt.wait(), 5)
            await asyncio.sleep(0)
            assert not task.done()
            # The removal deletes the row while the rebuild is queued on the
            # lock (#132 review)
            async with auth_db.get_connection() as db:
                await db.execute("DELETE FROM repo_index WHERE id = ?", (upper,))
                await db.commit()
        except BaseException:
            await _release_and_drain(lock, task)
            raise
        lock.release()
        with pytest.raises(RuntimeError, match="removed or replaced"):
            await asyncio.wait_for(task, 5)
        # The other row is untouched and nothing was cloned
        other = await knowledge.get_repository_by_id(lower)
        assert other is not None and (other.metadata or {}).get("id") == 9
        knowledge._clone_repository_unlocked.assert_not_awaited()


# ------------------------------- 4867973299: removed row keeps the rate limit


class TestRemovedRowStopsTheHeal:
    async def test_rate_limited_lookup_of_a_removed_row_stops_the_pass(
        self, auth_db, knowledge, no_token
    ):
        first = await _insert_repo(auth_db, URL, OWNER, NAME)
        await _insert_repo(auth_db, URL + "2", OWNER, NAME + "2")

        async def remove_during_lookup(n):
            if n == 1:
                async with auth_db.get_connection() as db:
                    await db.execute("DELETE FROM repo_index WHERE id = ?", (first,))
                    await db.commit()

        knowledge._get_repo_json, calls = _scripted(
            [(None, rk.RateLimitedStatus(429, 600.0)), ({"private": True, "id": 5}, 200)],
            on_call=remove_during_lookup,
        )
        summary = await knowledge.heal_unverified_visibility(delay_seconds=0)
        assert summary["stopped_on"] == 429 and summary["retry_after"] == 600.0
        assert summary["checked"] == 0
        assert len(calls) == 1  # no request for the second row

    async def test_refresh_reports_removal_with_the_request_status(
        self, auth_db, knowledge, no_token
    ):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME)
        info = await knowledge.get_repository_by_id(repo_id)

        async def remove_during_lookup(_n):
            async with auth_db.get_connection() as db:
                await db.execute("DELETE FROM repo_index WHERE id = ?", (repo_id,))
                await db.commit()

        knowledge._get_repo_json, _ = _scripted(
            [(None, rk.RateLimitedStatus(429, 60.0))], on_call=remove_during_lookup)
        _, status = await knowledge.refresh_visibility(info)
        assert status == -1
        assert status.request_status == 429 and status.request_status.retry_after == 60.0

    async def test_removed_row_with_a_definite_answer_goes_on(
        self, auth_db, knowledge, no_token
    ):
        first = await _insert_repo(auth_db, URL, OWNER, NAME)
        second = await _insert_repo(auth_db, URL + "2", OWNER, NAME + "2")

        async def remove_during_lookup(n):
            if n == 1:
                async with auth_db.get_connection() as db:
                    await db.execute("DELETE FROM repo_index WHERE id = ?", (first,))
                    await db.commit()

        knowledge._get_repo_json, calls = _scripted(
            [(None, 404), ({"private": True, "id": 5}, 200)], on_call=remove_during_lookup)
        summary = await knowledge.heal_unverified_visibility(delay_seconds=0)
        assert summary["stopped_on"] is None and len(calls) == 2
        assert await knowledge.get_repository_by_id(second) is not None


# ------------------------------- 4867973302: failed ledger update stays pending


class TestLedgerUpdateFailure:
    async def test_failed_ledger_update_is_pending(self, auth_db, knowledge):
        path = knowledge.clone_dir / OWNER / NAME
        (path / ".git").mkdir(parents=True)
        assert await knowledge._add_pending_clone_deletion(OWNER, NAME)

        def broken(add, remove):
            raise OSError("read-only volume")

        knowledge._update_pending_clone_deletions = broken
        result = await knowledge.retry_pending_clone_deletions()
        assert result == {"deleted": 1, "dropped": 0, "pending": 1}
        assert not path.exists()
        # The next pass clears the entry without another deletion
        del knowledge._update_pending_clone_deletions
        result = await knowledge.retry_pending_clone_deletions()
        assert result == {"deleted": 0, "dropped": 1, "pending": 0}


# ------------------------------- 4867973311: backend-partitioned search cache


def _response(method: str) -> SearchResponse:
    return SearchResponse(query="q", repo_owner=OWNER, repo_name=NAME, results=[],
                          total_count=0, search_method=method)


class TestSearchCacheBackend:
    @pytest.fixture
    def mgr(self, tmp_path, monkeypatch):
        import app.github_issues as gi
        token: Dict[str, Any] = {"value": None}
        monkeypatch.setattr(gi, "resolve_github_token", lambda repo: token["value"])
        # No ripgrep, as the stub's built-in results say: a local result is
        # cached under the engine that produced it (round 51 review)
        import app.repo_search as rs_mod
        monkeypatch.setattr(rs_mod.shutil, "which", lambda name: None)
        m = RepoSearchManager(RepoCacheManager(cache_dir=str(tmp_path / "c")))
        m._search_via_ripgrep = AsyncMock(return_value=_response("local_builtin"))
        m._search_via_github_api = AsyncMock(return_value=_response("github_api"))
        m.token = token
        return m

    async def test_local_result_does_not_hide_a_new_token(self, mgr):
        first = await mgr.search_codebase(OWNER, NAME, "q", file_pattern="*.py")
        assert first.search_method == "local_builtin"
        mgr.token["value"] = "tok"
        second = await mgr.search_codebase(OWNER, NAME, "q", file_pattern="*.py")
        assert second.search_method == "github_api"
        mgr._search_via_github_api.assert_awaited_once()
        # The API result is cached in its own partition
        third = await mgr.search_codebase(OWNER, NAME, "q", file_pattern="*.py")
        assert third.search_method == "github_api"
        mgr._search_via_github_api.assert_awaited_once()

    async def test_fallback_result_does_not_hide_a_recovered_api(self, mgr):
        mgr.token["value"] = "tok"
        mgr._search_via_github_api.side_effect = [RuntimeError("503"), _response("github_api")]
        first = await mgr.search_codebase(OWNER, NAME, "q")
        assert first.search_method == "local_builtin"
        second = await mgr.search_codebase(OWNER, NAME, "q")
        assert second.search_method == "github_api"

    async def test_public_only_search_reuses_its_local_result(self, mgr):
        mgr.token["value"] = "tok"
        await mgr.search_codebase(OWNER, NAME, "q", require_public=True)
        await mgr.search_codebase(OWNER, NAME, "q", require_public=True)
        mgr._search_via_ripgrep.assert_awaited_once()
        mgr._search_via_github_api.assert_not_awaited()


# ------------------------------- 4867973322: keep the admitted checkout


class TestAdmittedCheckoutKept:
    def _setup(self, tmp_path, monkeypatch):
        from app.repo_search import search_clone_path

        async def clone(args, *, token=None, timeout=60, anonymous=False):
            target = args[-1]
            from pathlib import Path
            (Path(target) / ".git").mkdir(parents=True)
            (Path(target) / "new.txt").write_text("new", encoding="utf-8")
            return 0, "", ""

        monkeypatch.setattr(rk, "_run_git", clone)
        mgr = RepoSearchManager(RepoCacheManager(cache_dir=str(tmp_path / "c")))
        repo_path = search_clone_path(tmp_path / "c", OWNER, NAME)
        (repo_path / ".git").mkdir(parents=True)
        (repo_path / ".git" / SEARCH_CLONE_ID_MARKER).write_text("5", encoding="ascii")
        (repo_path / "old.txt").write_text("old", encoding="utf-8")
        mgr._check_public_identity = AsyncMock()
        mgr._check_clone_branch_head = AsyncMock()
        return mgr, repo_path

    async def test_refused_replacement_keeps_the_checkout(self, tmp_path, monkeypatch):
        mgr, repo_path = self._setup(tmp_path, monkeypatch)
        mgr._check_clone_commit = AsyncMock(side_effect=RepositoryIdentityError("other id"))
        with pytest.raises(RepositoryIdentityError):
            await mgr._ensure_repo_cloned_locked(OWNER, NAME, repo_path, indexed_repo_id=6)
        assert (repo_path / "old.txt").exists()
        assert mgr._admitted_repo_id(repo_path) == 5

    async def test_admitted_replacement_takes_its_place(self, tmp_path, monkeypatch):
        mgr, repo_path = self._setup(tmp_path, monkeypatch)
        mgr._check_clone_commit = AsyncMock()
        path = await mgr._ensure_repo_cloned_locked(OWNER, NAME, repo_path, indexed_repo_id=6)
        assert path == repo_path
        assert (repo_path / "new.txt").exists() and not (repo_path / "old.txt").exists()
        assert mgr._admitted_repo_id(repo_path) == 6


# ------------------------------- 4867973332: one URL parser


class TestIndexUrlCase:
    def test_upper_case_scheme_and_host(self, knowledge):
        assert knowledge._parse_repo_url("HTTPS://GITHUB.COM/o/r") == ("o", "r")
        assert knowledge._parse_repo_url("Https://GitHub.com/o/r.git/") == ("o", "r")

    def test_subpage_is_still_refused(self, knowledge):
        with pytest.raises(ValueError):
            knowledge._parse_repo_url("HTTPS://GITHUB.COM/o/r/tree/main")


# ------------------------------- 4867973340: inconclusive visibility check


class TestMissingFileInconclusive:
    @pytest.fixture
    def denials(self, monkeypatch):
        deny = AsyncMock(side_effect=ToolExecutionError("demoted"))
        monkeypatch.setattr(tools_mod, "_deny_stale_public", deny)
        return deny

    @pytest.fixture
    def no_cache(self, tmp_path, monkeypatch):
        cache = RepoCacheManager(cache_dir=str(tmp_path / "cache"))
        monkeypatch.setattr(tools_mod, "get_cache_manager", lambda: cache)
        monkeypatch.delenv("GITHUB_TOKEN", raising=False)
        return cache

    @pytest.mark.parametrize("lookup", [429, 503, 403])
    async def test_rate_limited_check_is_retryable(self, monkeypatch, denials, no_cache,
                                                   lookup):
        row = _tool_row(meta={"id": 77})
        _authorize_as(monkeypatch, row)
        _patch_session(monkeypatch, {
            tools_mod._github_repo_api_base(row, OWNER, NAME): _Resp(lookup)})
        with pytest.raises(ToolExecutionError) as err:
            await tools_mod.get_github_file_content(f"{OWNER}/{NAME}", "a.py")
        assert "Try again" in str(err.value) and "File not found" not in str(err.value)
        denials.assert_not_awaited()

    async def test_confirmed_public_is_not_found(self, monkeypatch, denials, no_cache):
        row = _tool_row(meta={"id": 77})
        _authorize_as(monkeypatch, row)
        _patch_session(monkeypatch, {
            tools_mod._github_repo_api_base(row, OWNER, NAME): _Resp(
                200, {"id": 77, "private": False})})
        with pytest.raises(ToolExecutionError, match="File not found"):
            await tools_mod.get_github_file_content(f"{OWNER}/{NAME}", "a.py")
        denials.assert_not_awaited()

    async def test_confirmed_gone_demotes(self, monkeypatch, denials, no_cache):
        row = _tool_row(meta={"id": 77})
        _authorize_as(monkeypatch, row)
        _patch_session(monkeypatch, {})
        with pytest.raises(ToolExecutionError, match="demoted"):
            await tools_mod.get_github_file_content(f"{OWNER}/{NAME}", "a.py")
        denials.assert_awaited_once()


# ------------------------------- 4867973346: incomplete overview notice


class TestIncompleteOverview:
    async def test_failed_tree_is_reported(self, tmp_path, monkeypatch):
        cache = RepoCacheManager(cache_dir=str(tmp_path / "cache"))
        monkeypatch.setattr(tools_mod, "get_cache_manager", lambda: cache)
        monkeypatch.delenv("GITHUB_TOKEN", raising=False)
        row = _tool_row(meta={"id": 77})
        _authorize_as(monkeypatch, row)
        base = "https://api.github.com/repositories/77"
        _patch_session(monkeypatch, {
            base: _Resp(200, {"id": 77, "private": False, "description": "d"}),
            f"{base}/git/trees/HEAD?recursive=1": _Resp(503),
        })
        out = await tools_mod.fetch_github_info(f"{OWNER}/{NAME}")
        assert "may be incomplete" in out
        assert await cache.get_overview(OWNER, NAME, binding=tools_mod._cache_binding(row)) is None

    async def test_missing_readme_is_complete(self, tmp_path, monkeypatch):
        cache = RepoCacheManager(cache_dir=str(tmp_path / "cache"))
        monkeypatch.setattr(tools_mod, "get_cache_manager", lambda: cache)
        monkeypatch.delenv("GITHUB_TOKEN", raising=False)
        row = _tool_row(meta={"id": 77})
        _authorize_as(monkeypatch, row)
        base = "https://api.github.com/repositories/77"
        _patch_session(monkeypatch, {
            base: _Resp(200, {"id": 77, "private": False, "description": "d"}),
            f"{base}/git/trees/HEAD?recursive=1": _Resp(200, {"tree": []}),
        })
        out = await tools_mod.fetch_github_info(f"{OWNER}/{NAME}")
        assert "may be incomplete" not in out


# ------------------------------- architecture note: recheck vs grant


class TestRecheckAndGrantAdvice:
    async def test_server_row_names_both_roles(self, auth_db):
        await _insert_repo(auth_db, URL, OWNER, NAME, metadata_json=json.dumps({"id": 77}))
        with pytest.raises(ToolExecutionError) as err:
            await tools_mod.authorize_indexed_repo(f"{OWNER}/{NAME}", guild_id="1",
                                                   user_id="42")
        message = str(err.value)
        assert "A moderator can re-check it" in message
        assert "If it stays private, a bot administrator can grant access" in message
        assert "or grant access" not in message

    async def test_global_row_names_the_direct_message(self, auth_db):
        await _insert_repo(auth_db, URL, OWNER, NAME, guild_id=None,
                           metadata_json=json.dumps({"id": 77}))
        with pytest.raises(ToolExecutionError) as err:
            await tools_mod.authorize_indexed_repo(f"{OWNER}/{NAME}", guild_id="1",
                                                   user_id="42")
        message = str(err.value)
        assert "If it stays private, a bot administrator can grant access" in message
        assert "direct message" in message and "A moderator" not in message

    async def test_global_row_under_guild_scope_says_it_once(self, auth_db, monkeypatch):
        # Council review (rb-0118): re-check then grant, with the server
        # note and the index step once each, and no direct message.
        monkeypatch.setattr(tools_mod, "_dm_commands_available", False)
        await _insert_repo(auth_db, URL, OWNER, NAME, guild_id=None,
                           metadata_json=json.dumps({"id": 77}))
        with pytest.raises(ToolExecutionError) as err:
            await tools_mod.authorize_indexed_repo(f"{OWNER}/{NAME}", guild_id="1",
                                                   user_id="42")
        message = str(err.value)
        assert "A moderator can re-check it" in message
        assert "If it stays private, a bot administrator can then grant access in "\
            "that server" in message
        assert message.count("its own index") == 1
        assert message.count("/repo index") == 1
        assert "direct message offers" not in message
