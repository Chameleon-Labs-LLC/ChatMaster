"""PR #132 review round 41.

Covers:
- a checkout whose deletion failed, and whose retry could not be recorded,
  is reported for manual cleanup
- a '-' that ends a range in a negated class keeps its meaning for ripgrep
- clone preparation is shared per checkout path, not across cache roots
- a cancelled ripgrep search holds the cancellation until rg is reaped
- a directory the built-in search cannot list makes the count a lower bound
- identity checks: only a 200 naming another id (name lookup) or a 422
  naming a missing commit (commit probe) is a mismatch
- a public row without a GitHub id is refused before any search
- rebuild and grant advice names the row's scope (global or server)
"""

from __future__ import annotations

import asyncio
import os
import subprocess
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import app.repo_knowledge as rk
import app.repo_search as rs
import app.tools as tools_mod
from app.repo_cache import RepoCacheManager
from app.repo_search import (
    BUILTIN_UNREADABLE_NOTE, RepoSearchManager, RepositoryIdentityError,
)
from app.tools import ToolExecutionError
from tests import test_repo_visibility_review as _review
from tests.test_repo_round35_tools import _authorize_as, _patch_session, _Resp, _row
from tests.test_repo_round36_tools import COMMIT_URL, HEAD_SHA, NAME_URL, _fake_git
from tests.test_repo_visibility_review import NAME, OWNER, URL, _insert_repo
from tests.test_repo_visibility_round36 import _field, _interaction, _repo_commands
from tests.test_repo_visibility_round38 import _failing_rmtree, _make_checkout, _pending

auth_db = _review.auth_db
knowledge = _review.knowledge

R_OWNER, R_NAME = "octo", "demo"  # the names the round 35/36 URLs use


@pytest.fixture(autouse=True)
def _fresh_clone_lock(monkeypatch):
    monkeypatch.setitem(rk._CLONE_LOCKS, f"{OWNER}/{NAME}".lower(), asyncio.Lock())


# ------------------------------- 4863081902: cleanup that was not queued


class TestUnqueuedCheckoutCleanup:
    async def test_ledger_failure_reports_manual_cleanup(self, auth_db, knowledge,
                                                         monkeypatch):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME)
        checkout = _make_checkout(knowledge)
        _failing_rmtree(monkeypatch, 1)

        def no_ledger(add=None, remove=None):
            raise OSError("volume is read-only")

        monkeypatch.setattr(knowledge, "_update_pending_clone_deletions", no_ledger)
        assert await knowledge.remove_repository(repo_id) == rk.CLONE_FAILED_UNQUEUED
        assert await knowledge.get_repository_by_id(repo_id) is None
        assert checkout.exists() and _pending(knowledge) == []

    async def test_recorded_failure_keeps_the_retry_outcome(self, auth_db, knowledge,
                                                            monkeypatch):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME)
        _make_checkout(knowledge)
        _failing_rmtree(monkeypatch, 1)
        assert await knowledge.remove_repository(repo_id) == rk.CLONE_FAILED
        assert _pending(knowledge) == [(OWNER, NAME)]

    async def test_remove_command_says_to_delete_by_hand(self):
        bot, commands = await _repo_commands()
        bot.storage = SimpleNamespace(
            get_repository_by_url=AsyncMock(return_value={
                "id": 3, "repo_owner": OWNER, "repo_name": NAME}),
            get_repo_knowledge=AsyncMock(return_value=SimpleNamespace(
                remove_repository=AsyncMock(return_value=rk.CLONE_FAILED_UNQUEUED))),
        )
        interaction = _interaction()
        await commands["remove"].callback(interaction, repo_url=f"{OWNER}/{NAME}",
                                          delete_clone=True)
        status = _field(interaction.followup.send.await_args.kwargs["embed"], "Clone Status")
        assert "by hand" in status and "Unknown" not in status


# ------------------------------- 4863081912: '-' ending a negated range


class TestNegatedRangeEndingInHyphen:
    @pytest.mark.parametrize("pattern, expected", [
        ("a[!---]b", "**/a[!---/]b"),     # a range '-'..'-': '/' goes after it
        ("a[!x-]b", "**/a[!x/-]b"),       # a standalone '-' stays last
        ("a[!a-c-]b", "**/a[!a-c/-]b"),   # range, then a standalone '-'
        ("a[!-]b", "**/a[!/-]b"),
        ("a[!a-c]b", "**/a[!a-c/]b"),
    ])
    def test_rewrite(self, pattern, expected):
        rs.validate_file_pattern(pattern)
        assert rs._ripgrep_glob(pattern) == expected

    def test_builtin_reading_is_unchanged(self):
        # The built-in and API filters read '---' as the range '-'..'-',
        # as the rewritten ripgrep class '[!---/]' does.
        assert rs._glob_matches("a.b", "a[!---]b")
        assert rs._glob_matches("axb", "a[!---]b")
        assert not rs._glob_matches("a-b", "a[!---]b")


# ------------------------------- 4863081929: clone task per checkout path


class TestCloneTaskPerCheckoutPath:
    async def test_other_cache_root_prepares_independently(self, tmp_path, monkeypatch):
        mgr1 = RepoSearchManager(RepoCacheManager(cache_dir=str(tmp_path / "a")))
        mgr2 = RepoSearchManager(RepoCacheManager(cache_dir=str(tmp_path / "b")))
        p1 = mgr1._search_clone_path(R_OWNER, R_NAME)
        p2 = mgr2._search_clone_path(R_OWNER, R_NAME)
        gate = asyncio.Event()

        async def ensure(self, owner, name, path, indexed_repo_id=None):
            await gate.wait()
            return None if path == p1 else path  # the first root cannot clone

        monkeypatch.setattr(RepoSearchManager, "_ensure_repo_cloned_locked", ensure)
        t1 = mgr1._prepare_search_clone(R_OWNER, R_NAME, p1, 5)
        t1_again = t2 = None
        try:
            t1_again = mgr1._prepare_search_clone(R_OWNER, R_NAME, p1, 5)
            t2 = mgr2._prepare_search_clone(R_OWNER, R_NAME, p2, 5)
            assert t1 is t1_again  # same path and id: shared
            assert t2 is not t1    # another checkout path: its own preparation
            gate.set()
            assert await asyncio.wait_for(t1, 5) is None
            assert await asyncio.wait_for(t2, 5) == p2
        finally:
            # A failed assertion above must not leave a preparation waiting
            # on the gate: release it and join every distinct task (#132
            # review).
            gate.set()
            distinct = {id(t): t for t in (t1, t1_again, t2) if t is not None}
            await asyncio.wait_for(
                asyncio.gather(*distinct.values(), return_exceptions=True), 5)


# ------------------------------- 4863081944: cancelled ripgrep reap


class _BlockingStdout:
    def __init__(self):
        self.reading = asyncio.Event()
        # Set by the test's cleanup: a regression that shields readline()
        # from cancellation still ends (#132 review).
        self.release = asyncio.Event()

    async def readline(self):
        self.reading.set()
        await self.release.wait()  # rg never prints; cancellation (or cleanup) ends it
        return b""

    async def read(self, n=-1):
        return b""

    def at_eof(self):
        return True


class _EmptyStderr:
    async def read(self, n=-1):
        return b""


class _SlowToDieProc:
    def __init__(self):
        self.returncode = None
        self.killed = False
        self.exited = asyncio.Event()
        self.stdout = _BlockingStdout()
        self.stderr = _EmptyStderr()

    def kill(self):
        self.killed = True

    async def wait(self):
        await self.exited.wait()
        self.returncode = -9
        return -9


class TestCancelledRipgrepIsReaped:
    async def test_cancellation_waits_for_the_killed_rg(self, tmp_path, monkeypatch):
        proc = _SlowToDieProc()

        async def spawn(*args, **kwargs):
            assert kwargs.get("stdout") == subprocess.PIPE
            return proc

        monkeypatch.setattr(rs.shutil, "which", lambda name: "rg")
        monkeypatch.setattr(rs.asyncio, "create_subprocess_exec", spawn)
        mgr = RepoSearchManager(RepoCacheManager(cache_dir=str(tmp_path / "c")))
        task = asyncio.create_task(
            mgr._search_checkout(tmp_path, R_OWNER, R_NAME, "q", "*", 5, 1))
        try:
            await asyncio.wait_for(proc.stdout.reading.wait(), 5)
            task.cancel()
            await asyncio.sleep(0.05)
            task.cancel()  # a second cancellation is held as well
            await asyncio.sleep(0.05)
            # rg is killed but still running: the search has not returned,
            # so the caller still holds the checkout lock.
            assert proc.killed and not task.done()
            proc.exited.set()
            done, _ = await asyncio.wait({task}, timeout=5)
            assert task in done and task.cancelled()
        finally:
            # Both gates open on every path, then the search is drained.
            proc.stdout.release.set()
            proc.exited.set()
            if not task.done():
                task.cancel()
            done, _ = await asyncio.wait({task}, timeout=5)
            assert task in done, "the search did not drain after cleanup"


# ------------------------------- 4863081968: unreadable directory


class TestUnlistableDirectory:
    def test_walk_error_makes_the_count_a_lower_bound(self, tmp_path, monkeypatch):
        (tmp_path / "src").mkdir()
        (tmp_path / "top.txt").write_text("nothing\n")
        real_walk = os.walk

        def walk(top, *args, onerror=None, **kwargs):
            # As os.walk does for a directory it cannot list
            if onerror is not None:
                onerror(PermissionError(13, "denied", str(tmp_path / "src")))
            return real_walk(top, *args, onerror=onerror, **kwargs)

        monkeypatch.setattr(rs.os, "walk", walk)
        notes = []
        results = RepoSearchManager._search_files_python(
            tmp_path, "needle", "*", 5, 0, None, notes)
        assert results == [] and BUILTIN_UNREADABLE_NOTE in notes

    def test_complete_walk_stays_exact(self, tmp_path):
        (tmp_path / "top.txt").write_text("nothing\n")
        notes = []
        assert RepoSearchManager._search_files_python(
            tmp_path, "needle", "*", 5, 0, None, notes) == []
        assert BUILTIN_UNREADABLE_NOTE not in notes


# ------------------------------- 4863081981 / summary: identity outcomes


def _is_plain_runtime_error(exc):
    return isinstance(exc, RuntimeError) and not isinstance(exc, RepositoryIdentityError)


class TestNameLookupOutcomes:
    @pytest.mark.parametrize("resp", [
        _Resp(404),                       # went private or renamed away
        _Resp(200, {"id": 0}),            # no positive id
        _Resp(200, {"id": -5}),
    ])
    async def test_inconclusive_answers_give_no_rebuild_advice(self, tmp_path,
                                                               monkeypatch, resp):
        _patch_session(monkeypatch, {NAME_URL: resp})
        mgr = RepoSearchManager(RepoCacheManager(cache_dir=str(tmp_path / "c")))
        with pytest.raises(RuntimeError) as exc:
            await mgr._check_public_identity(R_OWNER, R_NAME, 5)
        assert _is_plain_runtime_error(exc.value)

    async def test_another_id_is_a_mismatch(self, tmp_path, monkeypatch):
        _patch_session(monkeypatch, {NAME_URL: _Resp(200, {"id": 6})})
        mgr = RepoSearchManager(RepoCacheManager(cache_dir=str(tmp_path / "c")))
        with pytest.raises(RepositoryIdentityError):
            await mgr._check_public_identity(R_OWNER, R_NAME, 5)


class TestCommitProbe422:
    @pytest.mark.parametrize("body", [
        None, {}, {"message": "Validation Failed"},
        {"message": "API rate limit exceeded"},
    ])
    async def test_422_without_a_missing_commit_is_inconclusive(self, tmp_path,
                                                               monkeypatch, body):
        monkeypatch.setattr(rk, "_run_git", _fake_git([]))
        _patch_session(monkeypatch, {COMMIT_URL: _Resp(422, body)})
        mgr = RepoSearchManager(RepoCacheManager(cache_dir=str(tmp_path / "c")))
        with pytest.raises(RuntimeError) as exc:
            await mgr._check_clone_commit(tmp_path, R_OWNER, R_NAME, 5)
        assert _is_plain_runtime_error(exc.value)

    async def test_422_naming_a_missing_commit_is_a_mismatch(self, tmp_path, monkeypatch):
        monkeypatch.setattr(rk, "_run_git", _fake_git([]))
        _patch_session(monkeypatch, {COMMIT_URL: _Resp(
            422, {"message": f"No commit found for SHA: {HEAD_SHA}"})})
        mgr = RepoSearchManager(RepoCacheManager(cache_dir=str(tmp_path / "c")))
        with pytest.raises(RepositoryIdentityError):
            await mgr._check_clone_commit(tmp_path, R_OWNER, R_NAME, 5)


# ------------------------------- 4863082014: no id, no search


class TestPublicRowWithoutIdIsNotSearched:
    @pytest.mark.public_probe
    @pytest.mark.parametrize("extra, where", [
        ({}, "in the server that indexed it"),
        ({"guild_id": None}, "direct message"),
    ])
    async def test_refused_before_search(self, monkeypatch, extra, where):
        _authorize_as(monkeypatch, _row(**extra))  # public, no GitHub id
        search = AsyncMock(side_effect=AssertionError("searched"))
        monkeypatch.setattr(RepoSearchManager, "search_codebase", search)
        monkeypatch.setattr(tools_mod, "get_cache_manager", lambda: None)
        with pytest.raises(ToolExecutionError, match="no confirmed GitHub repository id") as e:
            await tools_mod.search_repository(f"{R_OWNER}/{R_NAME}", "q")
        assert where in str(e.value)
        search.assert_not_awaited()


# ------------------------------- 4863082001 / architecture: scoped advice


class TestScopedAdvice:
    @pytest.mark.parametrize("restricted", [False, True])
    @pytest.mark.parametrize("extra, who, where", [
        ({}, "A moderator", "in the server that indexed it"),
        ({"guild_id": None}, "A bot administrator", "direct message"),
    ])
    async def test_identity_refusal_names_the_scope(self, monkeypatch, restricted,
                                                    extra, who, where):
        row = _row(meta={"id": 5}, **extra)
        if restricted:
            row.update(is_private=1, access_level="private_filtered", github_id=5)
        _authorize_as(monkeypatch, row)

        async def search(self, **kwargs):
            raise RepositoryIdentityError("another repository")

        monkeypatch.setattr(RepoSearchManager, "search_codebase", search)
        monkeypatch.setattr(tools_mod, "get_cache_manager", lambda: None)
        with pytest.raises(ToolExecutionError) as e:
            await tools_mod.search_repository(f"{R_OWNER}/{R_NAME}", "q")
        assert who in str(e.value) and where in str(e.value)
        assert "rebuild:True" in str(e.value)

    @pytest.mark.public_probe
    async def test_symbol_listing_without_id_names_the_global_scope(self):
        with pytest.raises(ToolExecutionError) as e:
            await tools_mod._confirm_still_public(_row(guild_id=None), R_OWNER, R_NAME)
        assert "bot administrator" in str(e.value) and "direct message" in str(e.value)

    @pytest.mark.parametrize("extra, expected, absent", [
        ({}, "A bot administrator can grant access with `/repo access` in the server",
         "direct message"),
        ({"guild_id": None}, "A bot administrator can grant access with `/repo access` "
         "in a direct message", "A moderator"),
    ])
    async def test_grant_handoff_after_demotion_names_the_scope(self, monkeypatch, extra,
                                                                expected, absent):
        import app.storage as storage_mod

        class _Cur:
            rowcount = 1

        class _DB:
            async def execute(self, *a, **k):
                return _Cur()

            async def commit(self):
                pass

        class _Conn:
            async def __aenter__(self):
                return _DB()

            async def __aexit__(self, *exc):
                return False

        class _Storage:
            def __init__(self, *a, **k):
                pass

            def get_connection(self):
                return _Conn()

            async def close_all_connections(self, checkpoint=True):
                pass

        monkeypatch.setattr(storage_mod, "Storage", _Storage)
        monkeypatch.setattr(tools_mod, "_resolve_db_path", lambda: "unused.db")
        with pytest.raises(ToolExecutionError) as e:
            await tools_mod._deny_stale_public(_row(meta={"id": 5}, **extra), R_OWNER, R_NAME)
        assert expected in str(e.value) and absent not in str(e.value)
