"""PR #132 review round 49 (#128).

Covers:
- the cache lock registry keeps a lock only while it is held or awaited
- a clone deletion retry clears its ledger entry before it releases the
  clone lock
- stored metadata with a bare NaN is rewritten at startup, so a restricted
  row's confirmed id can be granted
- ripgrep paths printed with Windows separators open with the file tool
- a built-in (literal) local search result is not served once ripgrep is
  available
- the anonymous follow-up to a missing file is classified by its body
- a permission refusal of the commit membership check keeps the index and
  the unconfirmed identity, and the heal goes on to the next row
"""
from __future__ import annotations

import asyncio
import gc
import json
from typing import Any, Dict
from unittest.mock import AsyncMock

import pytest

import app.repo_knowledge as rk
import app.repo_search as rs
import app.tools as tools_mod
from app.repo_cache import RepoCacheManager
from app.repo_search import RepoSearchManager, SearchResponse
from app.tools import ToolExecutionError
from tests import test_repo_visibility_review as _review
from tests.test_repo_round35_tools import _authorize_as, _patch_session, _Resp
from tests.test_repo_round35_tools import _row as _tool_row
from tests.test_repo_visibility_review import NAME, OWNER, URL, _insert_repo, _scripted

# The shared fixtures, bound by assignment so pytest finds them here.
auth_db = _review.auth_db
knowledge = _review.knowledge
no_token = _review.no_token
server_token = _review.server_token


@pytest.fixture(autouse=True)
def _fresh_clone_lock(monkeypatch):
    """A fresh clone lock per test (see round 33)."""
    monkeypatch.setitem(rk._CLONE_LOCKS, f"{OWNER}/{NAME}".lower(), asyncio.Lock())


# ------------------------------- 4868871350: weak cache-lock registry


class TestCacheLockRegistry:
    async def test_unused_locks_are_not_kept(self, tmp_path):
        cache = RepoCacheManager(cache_dir=str(tmp_path / "c"))
        for generation in ("g1", "g2", "g3"):
            await cache.set_overview(OWNER, NAME, {"formatted_output": "x"},
                                     binding=generation)
            await cache.set_file_content(OWNER, NAME, "a.py", "x", binding=generation)
        gc.collect()
        assert len(cache._locks) == 0

    async def test_a_held_lock_is_shared(self, tmp_path):
        cache = RepoCacheManager(cache_dir=str(tmp_path / "c"))
        path = tmp_path / "c" / "files" / "entry.txt"
        lock = cache._get_lock(path)
        await lock.acquire()
        try:
            gc.collect()
            # A second caller waits on the same lock, file deleted or not
            assert cache._get_lock(path) is lock
        finally:
            lock.release()


# ------------------------------- 4868871362: ledger cleared under the clone lock


class TestRetryClearsTheEntryUnderTheCloneLock:
    async def test_ledger_update_holds_the_clone_lock(self, auth_db, knowledge):
        path = knowledge.clone_dir / OWNER / NAME
        (path / ".git").mkdir(parents=True)
        assert await knowledge._add_pending_clone_deletion(OWNER, NAME)
        real = knowledge._update_pending_clone_deletions
        held = []

        def spy(add, remove):
            if remove is not None:
                held.append(rk._CLONE_LOCKS[f"{OWNER}/{NAME}".lower()].locked())
            return real(add, remove)

        knowledge._update_pending_clone_deletions = spy
        result = await knowledge.retry_pending_clone_deletions()
        assert result == {"deleted": 1, "dropped": 0, "pending": 0}
        assert held == [True]
        assert knowledge._read_pending_clone_deletions() == []


# ------------------------------- 4868871370: NaN metadata and grants


class TestNonStandardMetadataIsRewritten:
    async def test_restricted_row_with_nan_can_be_granted(self, auth_db):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME,
                                     metadata_json='{"id": 5, "stars": NaN}')
        # Control: SQLite cannot read the stored text, so no grant is written
        assert not await auth_db.set_repo_access(
            repo_id, "42", "full", granted_by="1", expected_github_id=5)
        async with auth_db.get_connection() as db:
            await auth_db._migrate_repo_index_visibility(db)
        _, level, meta, _ = await _review._row(auth_db, repo_id)
        assert level == "private_filtered"  # still restricted
        assert meta == {"id": 5, "stars": None}
        assert await auth_db.set_repo_access(
            repo_id, "42", "full", granted_by="1", expected_github_id=5)

    async def test_unreadable_text_is_left_alone(self, auth_db):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME, metadata_json="{not json")
        async with auth_db.get_connection() as db:
            await auth_db._migrate_repo_index_visibility(db)
            async with db.execute(
                "SELECT metadata_json FROM repo_index WHERE id = ?", (repo_id,)
            ) as cur:
                assert (await cur.fetchone())[0] == "{not json"


# ------------------------------- 4868871376: Windows separators


class TestWindowsRipgrepPaths:
    def test_backslash_path_is_normalized(self, monkeypatch):
        parser = rs._RipgrepJsonParser(max_results=5, context_lines=0)
        line = json.dumps({"type": "match", "data": {
            "path": {"text": ".\\src\\main.py"}, "lines": {"text": "needle\n"},
            "line_number": 3}})
        with monkeypatch.context() as m:
            m.setattr(rs.os, "sep", "\\")
            parser.feed(line)
        assert [r.file_path for r in parser.results] == ["src/main.py"]

    def test_unix_path_is_unchanged(self):
        parser = rs._RipgrepJsonParser(max_results=5, context_lines=0)
        parser.feed(json.dumps({"type": "match", "data": {
            "path": {"text": "./src/main.py"}, "lines": {"text": "needle\n"},
            "line_number": 3}}))
        assert [r.file_path for r in parser.results] == ["src/main.py"]


# ------------------------------- 4868871427: local engine in the cache key


def _response(method: str) -> SearchResponse:
    return SearchResponse(query="q", repo_owner=OWNER, repo_name=NAME, results=[],
                          total_count=0, search_method=method)


class TestLocalEngineCachePartition:
    async def test_builtin_result_is_not_served_to_ripgrep(self, tmp_path, monkeypatch):
        import app.github_issues as gi
        monkeypatch.setattr(gi, "resolve_github_token", lambda repo: None)
        engine: Dict[str, Any] = {"rg": None}
        monkeypatch.setattr(rs.shutil, "which", lambda name: engine["rg"])
        mgr = RepoSearchManager(RepoCacheManager(cache_dir=str(tmp_path / "c")))
        mgr._search_via_ripgrep = AsyncMock(side_effect=lambda *a, **k: _response(
            "local_ripgrep" if engine["rg"] else "local_builtin"))
        first = await mgr.search_codebase(OWNER, NAME, "version [0-9]+", require_public=True)
        assert first.search_method == "local_builtin"
        engine["rg"] = "/usr/bin/rg"
        second = await mgr.search_codebase(OWNER, NAME, "version [0-9]+", require_public=True)
        assert second.search_method == "local_ripgrep"
        # Each engine's own result is still reused
        third = await mgr.search_codebase(OWNER, NAME, "version [0-9]+", require_public=True)
        assert third.search_method == "local_ripgrep"
        assert mgr._search_via_ripgrep.await_count == 2


# ------------------------------- 4868871440: follow-up classified by its body


class TestMissingFileFollowUp:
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

    def _lookup(self, monkeypatch, body):
        row = _tool_row(meta={"id": 77})
        _authorize_as(monkeypatch, row)
        _patch_session(monkeypatch, {
            tools_mod._github_repo_api_base(row, OWNER, NAME): _Resp(200, body)})

    @pytest.mark.parametrize("body", [{}, None, {"id": 77}, {"private": False},
                                      {"id": True, "private": False}])
    async def test_incomplete_answer_is_retryable(self, monkeypatch, denials, no_cache, body):
        self._lookup(monkeypatch, body)
        with pytest.raises(ToolExecutionError) as err:
            await tools_mod.get_github_file_content(f"{OWNER}/{NAME}", "a.py")
        assert "Try again" in str(err.value) and "File not found" not in str(err.value)
        denials.assert_not_awaited()

    @pytest.mark.parametrize("body", [{"id": 77, "private": True},
                                      {"id": 78, "private": False}])
    async def test_non_public_answer_demotes(self, monkeypatch, denials, no_cache, body):
        self._lookup(monkeypatch, body)
        with pytest.raises(ToolExecutionError, match="demoted"):
            await tools_mod.get_github_file_content(f"{OWNER}/{NAME}", "a.py")
        denials.assert_awaited_once()

    async def test_confirmed_public_is_not_found(self, monkeypatch, denials, no_cache):
        self._lookup(monkeypatch, {"id": 77, "private": False})
        with pytest.raises(ToolExecutionError, match="File not found"):
            await tools_mod.get_github_file_content(f"{OWNER}/{NAME}", "a.py")
        denials.assert_not_awaited()


# ------------------------------- summary (Major): permission-refused commit check


def _denying_session():
    class _R:
        status = 403
        headers = {"X-RateLimit-Remaining": "4000"}

        async def text(self):
            return '{"message": "Resource not accessible by personal access token"}'

        async def json(self):
            return json.loads(await self.text())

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


UNRESOLVED = {"at": "2026-12-08T00:00:00+00:00", "status": 503, "definite": False,
              "reason": "commit membership check returned HTTP 503"}


class TestPermissionRefusedMembershipCheck:
    async def test_record_is_not_definite(self, knowledge, monkeypatch):
        import aiohttp
        monkeypatch.setattr(aiohttp, "ClientSession", _denying_session())
        # The real check (the fixture stubs it on the instance)
        ok, record = await rk.RepositoryKnowledge._commit_in_repository(
            knowledge, OWNER, NAME, 77, "deadbeef" * 5, "tok")
        assert ok is False
        assert record["definite"] is False and record["permission_denied"] is True
        assert rk._is_permission_denied(rk._status_from_record(record))

    async def test_heal_keeps_the_index_and_goes_on(self, auth_db, knowledge, server_token,
                                                    monkeypatch):
        import aiohttp
        first = await _insert_repo(auth_db, URL, OWNER, NAME, metadata_json=json.dumps({
            "visibility_verified": True, "private": True,
            rk.IDENTITY_UNRESOLVED_KEY: dict(UNRESOLVED),
        }))
        symbol_id = await _review._seed_index(auth_db, first)
        second = await _insert_repo(auth_db, URL + "2", OWNER, NAME + "2")
        monkeypatch.setattr(aiohttp, "ClientSession", _denying_session())
        del knowledge._commit_in_repository  # the real check, against the fake session
        knowledge._get_repo_json, calls = _scripted([
            ({"private": True, "id": 77}, 200), ({"private": True, "id": 9}, 200),
        ])
        summary = await knowledge.heal_unverified_visibility(delay_seconds=0)
        # The refusal does not stop the pass: the next row is checked
        assert summary["stopped_on"] is None and len(calls) == 2
        assert summary.get("forbidden") == 1 and summary.get("retry_later") == 1
        # The index is kept, no id is recorded, so grants stay blocked
        info = await knowledge.get_repository_by_id(first)
        assert not rk._is_github_id((info.metadata or {}).get("id"))
        assert (info.metadata or {}).get(rk.IDENTITY_UNRESOLVED_KEY)
        assert await _review._symbol_exists(auth_db, symbol_id)
        assert not await auth_db.set_repo_access(first, "42", "full", granted_by="1")
        assert (await knowledge.get_repository_by_id(second)).metadata["id"] == 9
