"""PR #132 review round 40.

Covers:
- expired-cache cleanup runs its file work in a worker thread
- a rebuild drops grants when the stored GitHub id is invalid, even one
  Python finds equal to the fresh id (77.0 == 77)
- the startup heal re-checks a verified restricted row with no valid id
- the promotion's "still current?" check waits for the write lock
- /repo remove records the checkout for the deletion retry when the
  sharing check fails, not only when it is cancelled
- negated glob classes never match '/' in ripgrep; positive ranges that
  span '/' are refused
- an unreadable file makes the built-in search count a lower bound, and
  that answer is not cached
- ripgrep result paths lose the './' of the explicit search path
- a commit answer without a sha is inconclusive, not an identity mismatch
- a demoted public row without a GitHub id gets identity-recheck advice
- public rows without a GitHub id bypass the shared cache
- file line ranges split lines as the local search does (LF / CRLF only)
"""
from __future__ import annotations

import contextlib
import json
import shutil
import subprocess
import threading
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import aiosqlite
import pytest

import app.repo_knowledge as rk
import app.repo_search as rs
import app.tools as tools_mod
from app.repo_cache import RepoCacheManager
from app.repo_search import (
    BUILTIN_UNREADABLE_NOTE,
    LOWER_BOUND_NOTES,
    RepoSearchManager,
    RepositoryIdentityError,
    SearchResponse,
    _glob_matches,
    _ripgrep_glob,
    validate_file_pattern,
)
from app.tools import ToolExecutionError
from tests import test_repo_visibility_review as _review
from tests.test_repo_round35_tools import _authorize_as, _patch_session, _Resp
from tests.test_repo_round35_tools import _row as _tool_row
from tests.test_repo_visibility_review import (
    NAME,
    OWNER,
    URL,
    _grant_count,
    _index_with,
    _insert_repo,
    _scripted,
)
from tests.test_repo_visibility_round39 import _grant_raw, _make_checkout, _pending

# The shared fixtures, bound by assignment so pytest finds them here.
auth_db = _review.auth_db
knowledge = _review.knowledge
no_token = _review.no_token
server_token = _review.server_token


@pytest.fixture(autouse=True)
def _fresh_clone_lock(monkeypatch):
    """A fresh clone lock per test (see round 33)."""
    import asyncio

    monkeypatch.setitem(rk._CLONE_LOCKS, f"{OWNER}/{NAME}".lower(), asyncio.Lock())


# ===================================================================
# 4861455490: expired-cache cleanup off the event loop
# ===================================================================


class TestCleanupExpiredInWorker:
    async def test_file_work_runs_in_a_worker_thread(self, tmp_path, monkeypatch):
        cache = RepoCacheManager(cache_dir=str(tmp_path / "c"))
        await cache.set_overview("o", "r", {"formatted_output": "x"})
        threads = []
        real = cache._expiry_state

        def spy(path, ttl):
            threads.append(threading.current_thread())
            return real(path, ttl)

        monkeypatch.setattr(cache, "_expiry_state", spy)
        # The unlink of the expired entry runs off the event loop too
        # (#132 review).
        loop_thread = threading.current_thread()
        unlink_threads = []
        real_unlink = Path.unlink

        def unlink_spy(self, *a, **k):
            unlink_threads.append(threading.current_thread())
            return real_unlink(self, *a, **k)

        monkeypatch.setattr(Path, "unlink", unlink_spy)
        await cache.cleanup_expired(ttl_seconds=-1)
        monkeypatch.setattr(Path, "unlink", real_unlink)
        assert threads and all(t is not threading.main_thread() for t in threads)
        assert unlink_threads and all(t is not loop_thread for t in unlink_threads)
        assert await cache.get_overview("o", "r") is None


# ===================================================================
# 4861455500: a rebuild treats an invalid stored id as an identity change
# ===================================================================


class TestRebuildInvalidStoredId:
    async def test_float_id_equal_to_fresh_drops_grants(self, auth_db, knowledge,
                                                        server_token, tmp_path):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME, access_level="private_full",
                                     metadata_json=json.dumps({"id": 77.0}))
        await _grant_raw(auth_db, repo_id)
        info = await _index_with(knowledge, tmp_path, {"private": True, "id": 77})
        assert await _grant_count(auth_db, repo_id) == 0
        assert info.access_level == "private_filtered"
        assert info.metadata["id"] == 77 and type(info.metadata["id"]) is int

    async def test_same_valid_id_keeps_grants(self, auth_db, knowledge, server_token, tmp_path):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME, access_level="private_full",
                                     metadata_json=json.dumps({"id": 77}))
        await _grant_raw(auth_db, repo_id)
        await _index_with(knowledge, tmp_path, {"private": True, "id": 77})
        assert await _grant_count(auth_db, repo_id) == 1


# ===================================================================
# 4861455523: the heal re-checks a verified restricted row with no id
# ===================================================================


class TestHealRestrictedWithoutId:
    def test_predicate(self):
        meta = {"visibility_verified": True, "private": True}
        assert rk.needs_visibility_heal(meta, restricted=True)
        assert not rk.needs_visibility_heal(dict(meta, id=9), restricted=True)
        # A public row is settled by verification alone, as before
        assert not rk.needs_visibility_heal(meta)

    async def test_verified_private_row_without_id_is_checked(self, auth_db, knowledge,
                                                              server_token):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME, metadata_json=json.dumps(
            {"visibility_verified": True, "private": True}))
        fake, calls = _scripted([({"private": True, "id": 9}, 200)])
        knowledge._get_repo_json = fake
        summary = await knowledge.heal_unverified_visibility(delay_seconds=0)
        assert len(calls) == 1 and summary["checked"] == 1
        info = await knowledge.get_repository_by_id(repo_id)
        assert info.metadata["id"] == 9


# ===================================================================
# 4861455533: the promotion's state check reads committed state
# ===================================================================


class TestStillCurrentWaitsForWriteLock:
    async def test_cleanup_check_holds_the_write_lock(self, auth_db, knowledge, no_token):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME,
                                     metadata_json=json.dumps({"id": 5}))
        knowledge._drop_search_clone = AsyncMock()
        knowledge._drop_unproven_clone = AsyncMock()
        locked = []
        real = knowledge._row_state

        async def spy(row_id):
            locked.append(knowledge._write_lock.locked())
            return await real(row_id)

        knowledge._row_state = spy
        knowledge._get_repo_json, _ = _scripted([({"private": False, "id": 5}, 200)] * 2)
        updated, _ = await knowledge.refresh_visibility(
            await knowledge.get_repository_by_id(repo_id))
        assert updated.access_level == "public"
        # Every read waits for the write lock: the snapshot taken before the
        # lookup (committed state only, the promotion's baseline), the
        # cleanup's check and the final one (#132 review).
        assert len(locked) >= 3
        assert all(locked)


# ===================================================================
# 4861455552: a failed sharing check keeps the checkout retryable
# ===================================================================


class TestSharingCheckFailure:
    async def test_database_error_records_the_checkout(self, auth_db, knowledge):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME)
        checkout = _make_checkout(knowledge)

        async def in_use(owner, name, path):
            raise aiosqlite.OperationalError("disk I/O error")

        knowledge._checkout_in_use = in_use
        with pytest.raises(aiosqlite.OperationalError):
            await knowledge.remove_repository(repo_id)
        assert await knowledge.get_repository_by_id(repo_id) is None
        assert checkout.exists() and _pending(knowledge) == [(OWNER, NAME)]
        # The retry re-checks the sharing (no other row): it deletes it.
        del knowledge._checkout_in_use
        result = await knowledge.retry_pending_clone_deletions()
        assert result["deleted"] == 1 and not checkout.exists()


# ===================================================================
# 4861455561: glob classes never match '/'
# ===================================================================


class TestGlobClassesAndSlash:
    @pytest.mark.parametrize("given,expected", [
        ("a[!x]b", "**/a[!x/]b"),
        ("a[^x]b", "**/a[^x/]b"),
        ("[!a-]x", "**/[!a/-]x"),
        ("[!]]x", "**/[!]/]x"),
        ("src/[!-]*.py", "src/[!/-]*.py"),
        ("[ab].py", "[ab].py"),
        ("*.py", "*.py"),
    ])
    def test_ripgrep_glob(self, given, expected):
        assert _ripgrep_glob(given) == expected

    @pytest.mark.parametrize("pattern", ["a[.-0]b", "[!-0]x", "[+-9].py"])
    def test_positive_range_over_slash_is_refused(self, pattern):
        if pattern.startswith("[!"):
            validate_file_pattern(pattern)  # negated: fine (rewritten for ripgrep)
            return
        with pytest.raises(ValueError, match="must not include '/'"):
            validate_file_pattern(pattern)

    def test_builtin_never_crosses_a_folder(self):
        assert not _glob_matches("a/b", "a[!x]b")
        assert _glob_matches("ayb", "a[!x]b")
        assert _glob_matches("nested/ayb", "a[!x]b")

    @pytest.mark.skipif(shutil.which("rg") is None, reason="ripgrep is not installed")
    def test_ripgrep_agrees_with_builtin(self, tmp_path):
        (tmp_path / "a").mkdir()
        (tmp_path / "a" / "b").write_text("x\n", encoding="utf-8")
        (tmp_path / "ayb").write_text("x\n", encoding="utf-8")
        (tmp_path / "nested").mkdir()
        (tmp_path / "nested" / "ayb").write_text("x\n", encoding="utf-8")
        out = subprocess.run(
            ["rg", "--no-config", "--files", "--glob-case-insensitive",
             f"--glob={_ripgrep_glob('a[!x]b')}", "."],
            cwd=tmp_path, capture_output=True, text=True,
        ).stdout
        found = sorted(p.replace("\\", "/").removeprefix("./") for p in out.split())
        assert found == ["ayb", "nested/ayb"]
        assert all(_glob_matches(p, "a[!x]b") for p in found)


# ===================================================================
# 4861455579: an unreadable file is never an exact zero
# ===================================================================


class TestUnreadableFile:
    def test_read_failure_adds_lower_bound_note(self, tmp_path, monkeypatch):
        (tmp_path / "locked.py").write_text("needle\n", encoding="utf-8")
        real = Path.read_bytes

        def read_bytes(self):
            if self.name == "locked.py":
                raise PermissionError("denied")
            return real(self)

        monkeypatch.setattr(Path, "read_bytes", read_bytes)
        notes = []
        results = RepoSearchManager._search_files_python(
            tmp_path, "needle", "*", 5, 0, notes=notes)
        assert results == []
        assert BUILTIN_UNREADABLE_NOTE in notes
        assert BUILTIN_UNREADABLE_NOTE in LOWER_BOUND_NOTES

    def test_all_files_read_keeps_exact_zero(self, tmp_path):
        (tmp_path / "a.py").write_text("nothing\n", encoding="utf-8")
        notes = []
        assert RepoSearchManager._search_files_python(
            tmp_path, "needle", "*", 5, 0, notes=notes) == []
        assert not any(n in LOWER_BOUND_NOTES for n in notes)

    @pytest.mark.parametrize("note,cached", [(BUILTIN_UNREADABLE_NOTE, False), (None, True)])
    async def test_answer_with_unreadable_file_is_not_cached(self, note, cached):
        cache = MagicMock()
        cache.get_search_results = AsyncMock(return_value=None)
        cache.set_search_results = AsyncMock()
        mgr = RepoSearchManager(cache)
        mgr._search_via_ripgrep = AsyncMock(return_value=SearchResponse(
            query="needle", repo_owner=OWNER, repo_name=NAME, results=[], total_count=0,
            search_method="local_builtin", truncated=False, capped=False,
            notes=[note] if note else [],
        ))
        await mgr.search_codebase(OWNER, NAME, "needle", require_public=True)
        assert cache.set_search_results.await_count == (1 if cached else 0)


# ===================================================================
# 4861455624: ripgrep result paths without './'
# ===================================================================


class TestRipgrepPathPrefix:
    def test_dot_slash_is_dropped(self):
        parser = rs._RipgrepJsonParser(5, 0)
        parser.feed(json.dumps({"type": "match", "data": {
            "path": {"text": "./src/main.py"}, "lines": {"text": "needle\n"},
            "line_number": 3, "submatches": []}}))
        assert [r.file_path for r in parser.results] == ["src/main.py"]
        # The result path is one get_file_content accepts
        assert tools_mod._contents_path(parser.results[0].file_path) == "src/main.py"
        with pytest.raises(ToolExecutionError):
            tools_mod._contents_path("./src/main.py")


# ===================================================================
# 4861455600: a commit answer without a sha is inconclusive
# ===================================================================


class TestCommitAnswerWithoutSha:
    SHA = "a" * 40

    async def _check(self, monkeypatch, body):
        mgr = RepoSearchManager(MagicMock())
        monkeypatch.setattr(rk, "_run_git", AsyncMock(return_value=(0, self.SHA + "\n", "")))
        _patch_session(monkeypatch, {
            f"{mgr.api_base_url}/repositories/77/commits/{self.SHA}": _Resp(200, body)})
        await mgr._check_clone_commit(Path("."), OWNER, NAME, 77)

    @pytest.mark.parametrize("body", [{}, {"sha": None}, {"sha": "zz"}, ["x"]])
    async def test_missing_sha_is_retryable(self, monkeypatch, body):
        with pytest.raises(RuntimeError) as exc:
            await self._check(monkeypatch, body)
        assert not isinstance(exc.value, RepositoryIdentityError)

    async def test_other_valid_sha_is_a_mismatch(self, monkeypatch):
        with pytest.raises(RepositoryIdentityError):
            await self._check(monkeypatch, {"sha": "b" * 40})

    async def test_same_sha_passes(self, monkeypatch):
        await self._check(monkeypatch, {"sha": self.SHA})


# ===================================================================
# 4861455615: demotion advice for a row without a GitHub id
# ===================================================================


class _FakeCursor:
    rowcount = 1


class _FakeDb:
    async def execute(self, *args):
        return _FakeCursor()

    async def commit(self):
        return None


class _FakeStorage:
    def __init__(self, *args, **kwargs):
        pass

    @contextlib.asynccontextmanager
    async def get_connection(self):
        yield _FakeDb()

    async def close_all_connections(self, checkpoint=True):
        return None


class TestDemotionAdvice:
    async def test_row_without_id_gets_identity_recheck(self, monkeypatch):
        monkeypatch.setattr("app.storage.Storage", _FakeStorage)
        row = _tool_row(guild_id="1")
        with pytest.raises(ToolExecutionError) as exc:
            await tools_mod._deny_stale_public(row, OWNER, NAME)
        msg = str(exc.value)
        assert "no confirmed GitHub repository id" in msg
        assert "rebuild:True" in msg and "`/repo access`" not in msg

    async def test_global_row_without_id_points_to_a_direct_message(self, monkeypatch):
        monkeypatch.setattr("app.storage.Storage", _FakeStorage)
        row = _tool_row(guild_id=None)
        with pytest.raises(ToolExecutionError, match="direct message"):
            await tools_mod._deny_stale_public(row, OWNER, NAME)

    async def test_row_with_id_keeps_grant_advice(self, monkeypatch):
        monkeypatch.setattr("app.storage.Storage", _FakeStorage)
        row = _tool_row(guild_id="1", meta={"id": 77})
        with pytest.raises(ToolExecutionError, match="/repo access"):
            await tools_mod._deny_stale_public(row, OWNER, NAME)


# ===================================================================
# 4861455638: public rows without a GitHub id bypass the shared cache
# ===================================================================


class TestSharedCacheNeedsId:
    def test_rule(self):
        assert not tools_mod._shared_cache_ok(_tool_row())
        assert tools_mod._shared_cache_ok(_tool_row(meta={"id": 77}))
        assert not tools_mod._shared_cache_ok(
            _tool_row(meta={"id": 77}, is_private=1, access_level="private_filtered"))

    async def test_file_read_without_id_is_not_cached(self, monkeypatch):
        import base64

        row = _tool_row()
        _authorize_as(monkeypatch, row)
        cache = MagicMock()
        cache.get_file_content = AsyncMock(return_value="cached")
        cache.set_file_content = AsyncMock()
        monkeypatch.setattr(tools_mod, "get_cache_manager", lambda: cache)
        api = tools_mod._github_repo_api_base(row, OWNER, NAME)
        body = {"type": "file", "size": 4, "sha": "s",
                "content": base64.b64encode(b"live\n").decode()}
        _patch_session(monkeypatch, {f"{api}/contents/a.txt": _Resp(200, body)})
        out = await tools_mod.get_github_file_content(f"{OWNER}/{NAME}", "a.txt")
        assert "live" in out
        cache.get_file_content.assert_not_awaited()
        cache.set_file_content.assert_not_awaited()


# ===================================================================
# 4861455644: file line ranges use the search's line boundaries
# ===================================================================


class TestFileLineBoundaries:
    def test_split_lines(self):
        assert tools_mod._split_lines("first\fneedle\r\nsecond") == ["first\fneedle", "second"]
        assert tools_mod._split_lines("a\nb\n") == ["a", "b"]
        assert tools_mod._split_lines("") == []

    async def test_cached_range_keeps_form_feed_line(self, monkeypatch):
        row = _tool_row(meta={"id": 77})
        _authorize_as(monkeypatch, row)
        cache = MagicMock()
        cache.get_file_content = AsyncMock(return_value="first\fneedle\nsecond\n")
        monkeypatch.setattr(tools_mod, "get_cache_manager", lambda: cache)
        out = await tools_mod.get_github_file_content(
            f"{OWNER}/{NAME}", "a.txt", line_start=2, line_end=2)
        assert out == "    2→second"

    async def test_live_range_keeps_form_feed_line(self, monkeypatch):
        import base64

        row = _tool_row(meta={"id": 77})
        _authorize_as(monkeypatch, row)
        cache = MagicMock()
        cache.get_file_content = AsyncMock(return_value=None)
        cache.set_file_content = AsyncMock()
        monkeypatch.setattr(tools_mod, "get_cache_manager", lambda: cache)
        api = tools_mod._github_repo_api_base(row, OWNER, NAME)
        body = {"type": "file", "size": 20, "sha": "s",
                "content": base64.b64encode(b"first\fneedle\nsecond\n").decode()}
        _patch_session(monkeypatch, {f"{api}/contents/a.txt": _Resp(200, body)})
        out = await tools_mod.get_github_file_content(
            f"{OWNER}/{NAME}", "a.txt", line_start=1, line_end=1)
        assert out == "    1→first\fneedle"
