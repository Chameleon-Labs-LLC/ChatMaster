"""PR #132 review round 44 (#128).

Covers:
- the heal honours GitHub's full Retry-After wait; max_retry_delay bounds
  only the backoff
- an explicit /repo index mode that a concurrent re-index changed during
  the visibility lookup is a retryable conflict, not a success
- a commit lookup's HTTP 422 is definite only when it says the commit is
  missing; any other 422 is retried and keeps the index
- the commit-membership check's Retry-After reaches the heal
- refresh_visibility reads its snapshot under the write lock
- a non-finite stargazer count is stored as null
- GitHub code-search results show no (fragment-relative) line number
- the unverified-row hint names the row's scope
- a cold overview of an id-bound public row needs the recorded id
- UTF-16 files are decoded as the repository search reads them
- a ripgrep exit by a signal the bot did not send fails the search
"""
from __future__ import annotations

import asyncio
import base64
import dataclasses
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import app.discord_client as dc
import app.repo_knowledge as rk
import app.repo_search as rs
import app.tools as tools_mod
from app.repo_cache import RepoCacheManager
from app.repo_search import RepoSearchManager, SearchResponse, SearchResult
from app.tools import ToolExecutionError
from tests import test_repo_visibility_review as _review
from tests.test_repo_round35_tools import _authorize_as, _patch_session, _Resp
from tests.test_repo_round35_tools import _row as _tool_row
from tests.test_repo_visibility_review import NAME, OWNER, URL, _insert_repo, _scripted
from tests.test_repo_visibility_round43 import (
    _ExitedRg,
    _heal_bot,
    _rg_match,
    freeze_heal_clock,
)

# The shared fixtures, bound by assignment so pytest finds them here.
auth_db = _review.auth_db
knowledge = _review.knowledge
no_token = _review.no_token
server_token = _review.server_token


@pytest.fixture(autouse=True)
def _fresh_clone_lock(monkeypatch):
    """A fresh clone lock per test (see round 33)."""
    monkeypatch.setitem(rk._CLONE_LOCKS, f"{OWNER}/{NAME}".lower(), asyncio.Lock())


@pytest.fixture
def real_cache(tmp_path, monkeypatch):
    cache = RepoCacheManager(cache_dir=str(tmp_path / "cache"))
    monkeypatch.setattr(tools_mod, "get_cache_manager", lambda: cache)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    return cache


# ------------------------------- 4867067316: full Retry-After deadline


class TestRetryAfterIsNotCapped:
    async def test_a_day_long_wait_is_kept(self, monkeypatch):
        real_sleep = asyncio.sleep
        sleeps = []
        freeze_heal_clock(monkeypatch)

        async def sleep(delay, *a, **k):
            sleeps.append(delay)
            await real_sleep(0)

        monkeypatch.setattr(dc.asyncio, "sleep", sleep)
        bot, knowledge_ = _heal_bot([{"stopped_on": 429, "retry_after": 86400.0}, {}])
        await asyncio.wait_for(dc.BBSBot._heal_repo_visibility(
            bot, initial_delay=0, retry_delay=900), 5)
        assert knowledge_.heal_unverified_visibility.await_count == 2
        # Not cut to max_retry_delay (6 h), and exactly GitHub's wait on a
        # fixed heal clock: an early retry fails (#132 review).
        assert sleeps[1] == 86400.0


# ------------------------------- 4867067334: explicit mode vs. refreshed row


class TestExplicitModeAfterRefresh:
    async def _setup(self, auth_db, knowledge):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME)
        existing = await knowledge.get_repository_by_id(repo_id)
        assert existing.indexing_mode == "full"
        # Another /repo index committed docs_only during the lookup
        knowledge.refresh_visibility = AsyncMock(return_value=(
            dataclasses.replace(existing, indexing_mode="docs_only"), 200))

    async def test_changed_mode_is_a_retryable_conflict(self, auth_db, knowledge, no_token):
        await self._setup(auth_db, knowledge)
        with pytest.raises(RuntimeError, match="Run the index command again"):
            await knowledge.index_repository(URL, "1", None, "full")

    async def test_omitted_mode_keeps_the_current_one(self, auth_db, knowledge, no_token):
        await self._setup(auth_db, knowledge)
        info = await knowledge.index_repository(URL, "1", None, None)
        assert info.indexing_mode == "docs_only"


# ------------------------------- 4867067342: inconclusive 422


def _resp(status, body=None, headers=None):
    return SimpleNamespace(status=status, headers=headers or {},
                           json=AsyncMock(return_value=body),
                           text=AsyncMock(return_value=""))


class TestCommit422:
    async def test_422_without_a_missing_commit_is_inconclusive(self):
        status = await rk._commit_lookup_status(_resp(422, {"message": "Validation Failed"}))
        assert status == 422 and rk._is_inconclusive(status)
        assert rk.RepositoryKnowledge._failure_record(status)["definite"] is False

    async def test_unreadable_422_is_inconclusive(self):
        response = _resp(422)
        response.json = AsyncMock(side_effect=ValueError("not json"))
        assert rk._is_inconclusive(await rk._commit_lookup_status(response))

    async def test_422_naming_a_missing_commit_is_definite(self):
        status = await rk._commit_lookup_status(
            _resp(422, {"message": "No commit found for SHA: deadbeef"}))
        assert status == 422 and not rk._is_inconclusive(status)
        assert rk.RepositoryKnowledge._failure_record(status)["definite"] is True

    @pytest.mark.parametrize("status,definite", [
        (rk.InconclusiveStatus(), False), (422, True),
    ])
    async def test_anonymous_proof(self, knowledge, status, definite):
        knowledge._get_commit_json = AsyncMock(return_value=(None, status))
        proven, _, _, is_definite = await knowledge._prove_public_content(
            OWNER, NAME, "deadbeef", 77, 77)
        assert proven is False and is_definite is definite


# ------------------------------- 4867067352: Retry-After of the membership check


def _unresolved_meta():
    return {"private": True, "visibility_verified": True,
            rk.IDENTITY_UNRESOLVED_KEY: {"at": "2026-12-08T00:00:00+00:00", "status": 503,
                                         "definite": False}}


def _session_with(status, headers):
    class _R:
        def __init__(self):
            self.status = status
            self.headers = headers

        async def json(self):
            return None

        async def text(self):
            return ""

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

    class _S:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        def get(self, *a, **k):
            return _R()

    return _S


class TestMembershipRetryAfter:
    async def test_record_keeps_the_wait(self, knowledge, monkeypatch):
        import aiohttp
        monkeypatch.setattr(aiohttp, "ClientSession",
                            _session_with(429, {"Retry-After": "1800"}))
        ok, record = await rk.RepositoryKnowledge._commit_in_repository(
            knowledge, OWNER, NAME, 77, "deadbeef" * 5, "tok")
        assert ok is False and record["definite"] is False
        assert record["status"] == 429 and record["retry_after"] == 1800.0

    def test_status_from_record(self):
        status = rk._status_from_record({"status": 429, "retry_after": 1800.0})
        assert status == 429 and status.retry_after == 1800.0
        plain = rk._status_from_record({"status": 503})
        assert plain == 503 and not hasattr(plain, "retry_after")

    async def test_refresh_returns_the_typed_status(self, auth_db, knowledge, no_token):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME,
                                     metadata_json=json.dumps(_unresolved_meta()))
        knowledge._get_repo_json, _ = _scripted([({"private": False, "id": 77}, 200)])
        knowledge._get_commit_json = AsyncMock(return_value=(None, 404))
        knowledge._commit_in_repository = AsyncMock(return_value=(False, {
            "at": rk.now_iso(), "status": 429, "definite": False, "retry_after": 1800.0}))
        _, status = await knowledge.refresh_visibility(
            await knowledge.get_repository_by_id(repo_id))
        assert status == 429 and status.retry_after == 1800.0

    async def test_heal_reports_the_wait(self, auth_db, knowledge, no_token):
        await _insert_repo(auth_db, URL, OWNER, NAME,
                           metadata_json=json.dumps(_unresolved_meta()))
        knowledge._get_repo_json, _ = _scripted([({"private": False, "id": 77}, 200)])
        knowledge._get_commit_json = AsyncMock(return_value=(None, 404))
        knowledge._commit_in_repository = AsyncMock(return_value=(False, {
            "at": rk.now_iso(), "status": 429, "definite": False, "retry_after": 1800.0}))
        summary = await knowledge.heal_unverified_visibility(delay_seconds=0)
        assert summary["stopped_on"] == 429 and summary["retry_after"] == 1800.0


# ------------------------------- 4867067359: snapshot under the write lock


class TestRefreshSnapshotUnderTheWriteLock:
    async def test_waits_for_an_open_write_group(self, auth_db, knowledge, no_token):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME)
        info = await knowledge.get_repository_by_id(repo_id)
        knowledge._get_repo_json, calls = _scripted([({"private": True, "id": 5}, 200)])
        # Observed at the read itself: whether the test still held the lock
        # (an unlocked read) and whether the lock was held (#132 review).
        state = {"test_holds": True}
        reads = []
        real_row_state = knowledge._row_state

        async def row_state(repo_id):
            reads.append((state["test_holds"], knowledge._write_lock.locked()))
            return await real_row_state(repo_id)

        knowledge._row_state = row_state
        await knowledge._write_lock.acquire()
        task = None
        try:
            task = asyncio.create_task(knowledge.refresh_visibility(info))
            for _ in range(10):
                await asyncio.sleep(0)
            # No snapshot (and so no lookup) while a write group is open
            assert reads == [] and calls == [] and not task.done()
        except BaseException:
            # Release the lock, then cancel and join the refresh, so it
            # cannot outlive the fixtures (#132 review).
            state["test_holds"] = False
            knowledge._write_lock.release()
            if task is not None:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            raise
        state["test_holds"] = False
        knowledge._write_lock.release()
        _updated, status = await asyncio.wait_for(task, 5)
        assert status == 200 and len(calls) >= 1
        # The first snapshot read ran after the test released the lock, with
        # the refresh holding it.
        assert reads and reads[0] == (False, True)


# ------------------------------- 4867067362: non-finite stars


class TestNonFiniteStars:
    async def test_infinite_count_is_null(self, knowledge, server_token):
        knowledge._get_repo_json, _ = _scripted([(
            {"private": True, "id": 5, "stargazers_count": float("inf")}, 200)])
        meta, status = await knowledge._fetch_repo_metadata_with_status(
            OWNER, NAME, use_cache=False)
        assert status == 200 and meta["stars"] is None
        assert "Infinity" not in json.dumps(meta)

    async def test_finite_count_is_kept(self, knowledge, server_token):
        knowledge._get_repo_json, _ = _scripted([(
            {"private": True, "id": 5, "stargazers_count": 12}, 200)])
        meta, _ = await knowledge._fetch_repo_metadata_with_status(
            OWNER, NAME, use_cache=False)
        assert meta["stars"] == 12


# ------------------------------- 4867067371: fragment-relative lines


class TestApiResultLines:
    @pytest.mark.parametrize("method,shown", [
        ("github_api", False), ("local_ripgrep", True),
    ])
    async def test_line_shown_only_for_local_results(self, monkeypatch, method, shown):
        _authorize_as(monkeypatch, _tool_row(meta={"id": 5}))

        async def search_codebase(self, **kw):
            return SearchResponse(
                query="q", repo_owner=OWNER, repo_name=NAME,
                results=[SearchResult("src/a.py", 1, "q here", [], [])],
                total_count=1, search_method=method)

        monkeypatch.setattr(RepoSearchManager, "search_codebase", search_codebase)
        monkeypatch.setattr(tools_mod, "get_cache_manager", lambda: None)
        out = await tools_mod.search_repository(f"{OWNER}/{NAME}", "q")
        assert ("`src/a.py:1`" in out) is shown
        if not shown:
            assert "line unknown" in out


# ------------------------------- 4867067382: scoped hint for a global row


class TestUnverifiedHintScope:
    async def test_global_row_hint_names_a_bot_administrator(self, auth_db):
        await _insert_repo(auth_db, URL, OWNER, NAME, guild_id=None,
                           metadata_json=json.dumps({"id": 77}))
        with pytest.raises(ToolExecutionError) as err:
            await tools_mod.authorize_indexed_repo(f"{OWNER}/{NAME}", guild_id="1",
                                                   user_id="42")
        message = str(err.value)
        assert "bot administrator" in message and "direct message" in message
        assert "A moderator" not in message

    async def test_server_row_hint_names_a_moderator(self, auth_db):
        await _insert_repo(auth_db, URL, OWNER, NAME, metadata_json=json.dumps({"id": 77}))
        with pytest.raises(ToolExecutionError) as err:
            await tools_mod.authorize_indexed_repo(f"{OWNER}/{NAME}", guild_id="1",
                                                   user_id="42")
        assert "A moderator can re-check it" in str(err.value)

    async def test_unknown_requester_without_id_gets_no_grant_advice(self, auth_db):
        # No requester identity and no recorded id: the no-id recovery advice,
        # never grant advice, since no grant can apply (#132 review).
        await _insert_repo(auth_db, URL, OWNER, NAME)
        with pytest.raises(ToolExecutionError) as err:
            await tools_mod.authorize_indexed_repo(f"{OWNER}/{NAME}", guild_id="1",
                                                   user_id=None)
        message = str(err.value)
        assert "no confirmed GitHub repository id" in message
        assert "rebuild:True" in message and "`/repo access`" not in message

    async def test_unknown_requester_with_id_is_denied(self, auth_db):
        await _insert_repo(auth_db, URL, OWNER, NAME, metadata_json=json.dumps({"id": 77}))
        with pytest.raises(ToolExecutionError, match="identity is unavailable"):
            await tools_mod.authorize_indexed_repo(f"{OWNER}/{NAME}", guild_id="1",
                                                   user_id=None)


# ------------------------------- 4867067388: cold overview identity


class TestColdOverviewIdentity:
    async def test_another_id_demotes(self, real_cache, monkeypatch):
        _authorize_as(monkeypatch, _tool_row(meta={"id": 77}))
        deny = AsyncMock(side_effect=ToolExecutionError("demoted"))
        monkeypatch.setattr(tools_mod, "_deny_stale_public", deny)
        calls = _patch_session(monkeypatch, {
            "https://api.github.com/repositories/77": _Resp(
                200, {"id": 88, "private": False, "description": "other"})})
        with pytest.raises(ToolExecutionError, match="demoted"):
            await tools_mod.fetch_github_info(f"{OWNER}/{NAME}")
        deny.assert_awaited_once()
        assert calls == ["https://api.github.com/repositories/77"]

    @pytest.mark.parametrize("found", [None, 0, True, "77"])
    async def test_missing_id_is_inconclusive(self, real_cache, monkeypatch, found):
        _authorize_as(monkeypatch, _tool_row(meta={"id": 77}))
        deny = AsyncMock(side_effect=AssertionError("not demoted"))
        monkeypatch.setattr(tools_mod, "_deny_stale_public", deny)
        body = {"private": False, "description": "x"}
        if found is not None:
            body["id"] = found
        _patch_session(monkeypatch, {"https://api.github.com/repositories/77": _Resp(200, body)})
        with pytest.raises(ToolExecutionError, match="Could not confirm"):
            await tools_mod.fetch_github_info(f"{OWNER}/{NAME}")
        deny.assert_not_awaited()

    async def test_matching_id_is_served(self, real_cache, monkeypatch):
        _authorize_as(monkeypatch, _tool_row(meta={"id": 77}))
        _patch_session(monkeypatch, {"https://api.github.com/repositories/77": _Resp(
            200, {"id": 77, "private": False, "description": "the one"})})
        assert "the one" in await tools_mod.fetch_github_info(f"{OWNER}/{NAME}")


# ------------------------------- 4867067396: UTF-16 file reads


class TestUtf16FileContent:
    def test_decode_file_text(self):
        data = "first line\r\nhas the needle\r\n".encode("utf-16")
        assert rs.decode_file_text(data) == "first line\r\nhas the needle\r\n"
        assert rs.decode_file_text("plain\n".encode("utf-8")) == "plain\n"

    async def test_line_range_matches_the_search(self, real_cache, monkeypatch):
        _authorize_as(monkeypatch, _tool_row(meta={"id": 5}))
        raw = "first line\r\nhas the needle\r\n".encode("utf-16")
        body = {"type": "file", "size": len(raw), "sha": "s",
                "content": base64.b64encode(raw).decode()}
        _patch_session(monkeypatch, {
            "https://api.github.com/repositories/5/contents/notes.txt": _Resp(200, body)})
        out = await tools_mod.get_github_file_content(
            f"{OWNER}/{NAME}", "notes.txt", line_start=2, line_end=2)
        assert "has the needle" in out and "\0" not in out


# ------------------------------- summary (c): signal the bot did not send


class TestRipgrepSignalNotSent:
    async def _search(self, tmp_path, monkeypatch, preset):
        monkeypatch.setattr(rs.shutil, "which", lambda name: "rg")
        output = b"".join(_rg_match("a.py", n, "q here") for n in (1, 2, 3))

        async def fake_exec(*args, **kw):
            proc = _ExitedRg(output, preset, kw.get("limit", 2 ** 16))
            # Already ended (seen by the child watcher): no kill is sent.
            proc.returncode = preset

            def kill():
                raise AssertionError("an ended rg is not killed")

            proc.kill = kill
            return proc

        monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
        mgr = RepoSearchManager(RepoCacheManager(cache_dir=str(tmp_path / "c")))
        return await mgr._search_checkout(tmp_path, OWNER, NAME, "q", "*", 1, 0)

    async def test_foreign_signal_fails(self, tmp_path, monkeypatch):
        with pytest.raises(RuntimeError, match="Local repository search failed"):
            await self._search(tmp_path, monkeypatch, -11)

    @pytest.mark.parametrize("code", [0, 1])
    async def test_normal_exit_is_capped(self, tmp_path, monkeypatch, code):
        response = await self._search(tmp_path, monkeypatch, code)
        assert response.truncated and len(response.results) == 1
