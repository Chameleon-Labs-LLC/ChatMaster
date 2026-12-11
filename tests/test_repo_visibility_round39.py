"""PR #132 review round 39.

Covers:
- a refresh that records a valid GitHub id where none (or an invalid one)
  was stored drops the row's grants on the commit-proven path as on the
  unproven one; the index is purged only on the unproven path (round 42)
- grants need a positive integer GitHub id (set, read, revoke)
- a plain /repo index whose refresh leaves a cleared index verified private
  rebuilds it in the same command; an index that was not cleared is not
- a cold overview read demotes a public row only on ``private: true``; an
  unreadable answer is a retryable error that leaves the row alone
- /repo remove cancelled while its commit is queued records the checkout
  for the deletion retry when the row deletion committed, and leaves it
  when it rolled back
- pending-deletion ledger I/O and cache invalidation run in worker threads
- the startup heal reports checkout deletions whose retry failed again, and
  the heal task schedules another pass for them
- chained glob ranges are refused; the built-in search counts lines by LF
  only and matches local file names by their raw bytes
"""
from __future__ import annotations

import asyncio
import copy
import json
import os
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List
from unittest.mock import AsyncMock

import pytest

import app.repo_knowledge as rk
import app.tools as tools_mod
from app.repo_cache import RepoCacheManager
from app.repo_search import RepoSearchManager, _glob_matches, validate_file_pattern
from app.time_utils import utcnow
from app.tools import ToolExecutionError
from tests import test_repo_visibility_review as _review
from tests.test_repo_round35_tools import _authorize_as, _patch_session, _Resp
from tests.test_repo_round35_tools import _row as _tool_row
from tests.test_repo_visibility_review import (
    NAME,
    OWNER,
    URL,
    _insert_repo,
    _scripted,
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


def _make_checkout(knowledge, owner=OWNER, name=NAME):
    path = knowledge.clone_dir / owner / name
    (path / ".git").mkdir(parents=True, exist_ok=True)
    (path / "main.py").write_text("def helper():\n    return 1\n", encoding="utf-8")
    return path


async def _join(task):
    """Cancel and join ``task`` if it still runs, so it cannot outlive the
    test's fixtures; a task that never stops fails the test (#132 review)."""
    for _ in range(3):
        if task.done():
            break
        task.cancel()
        await asyncio.wait({task}, timeout=5)
    assert task.done(), "the removal task did not stop after cancellation"
    if not task.cancelled():
        task.exception()  # retrieved: no "never retrieved" warning


def _pending(knowledge):
    path = knowledge.clone_dir / rk.PENDING_CLONE_DELETIONS_FILE
    if not path.exists():
        return []
    return [(e["owner"], e["repo"]) for e in json.loads(path.read_text(encoding="utf-8"))]


async def _grant_raw(storage, repo_id, user_id="42"):
    """A grant written straight to the table, as one created before grants
    required a GitHub id would be."""
    async with storage.get_connection() as db:
        await db.execute(
            "INSERT INTO repo_access_control (repo_id, user_id, access_level, granted_by, "
            "granted_at) VALUES (?, ?, ?, ?, ?)",
            (repo_id, user_id, "full", "mod", utcnow().isoformat()),
        )
        await db.commit()


async def _grant_count(storage, repo_id):
    async with storage.get_connection() as db:
        async with db.execute(
            "SELECT COUNT(*) FROM repo_access_control WHERE repo_id = ?", (repo_id,)
        ) as cur:
            return (await cur.fetchone())[0]


async def _set_counts(storage, repo_id, files, symbols):
    async with storage.get_connection() as db:
        await db.execute(
            "UPDATE repo_index SET file_count = ?, symbol_count = ? WHERE id = ?",
            (files, symbols, repo_id),
        )
        await db.commit()


# ===================================================================
# 4859687592: a newly recorded id drops legacy grants and the index
# ===================================================================


UNRESOLVED = {"at": "2026-12-08T00:00:00+00:00", "status": 503, "definite": False,
              "reason": "commit membership check returned HTTP 503"}


class TestNewIdDropsLegacyGrants:
    async def test_commit_proven_first_id(self, auth_db, knowledge, server_token):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME, metadata_json=json.dumps({
            "visibility_verified": True, "private": True,
            rk.IDENTITY_UNRESOLVED_KEY: dict(UNRESOLVED),
        }))
        # Real index rows, not just counters: a purge of the proven index
        # would remove them (#132 review).
        symbol_id = await _review._seed_index(auth_db, repo_id)
        await _grant_raw(auth_db, repo_id)
        knowledge._get_repo_json, _ = _scripted([({"private": True, "id": 77}, 200)])
        knowledge._commit_in_repository = AsyncMock(return_value=(True, None))
        updated, _ = await knowledge.refresh_visibility(
            await knowledge.get_repository_by_id(repo_id))
        knowledge._commit_in_repository.assert_awaited_once()
        assert updated.metadata["id"] == 77
        assert await _grant_count(auth_db, repo_id) == 0
        # The proven index is kept (round 42 review); the grants still go.
        assert "visibility_reindex_needed" not in updated.metadata
        assert (updated.file_count, updated.symbol_count) == (1, 1)
        assert await _review._symbol_exists(auth_db, symbol_id)
        async with auth_db.get_connection() as db:
            async with db.execute(
                "SELECT COUNT(*) FROM repo_files WHERE repo_id = ?", (repo_id,)
            ) as cur:
                assert (await cur.fetchone())[0] == 1
            async with db.execute(
                "SELECT COUNT(*) FROM repo_docs WHERE repo_id = ?", (repo_id,)
            ) as cur:
                assert (await cur.fetchone())[0] == 1
        assert updated.is_private is True

    @pytest.mark.parametrize("stored", [0, -3, True, "77", None])
    async def test_unproven_path_with_absent_or_invalid_id(
            self, auth_db, knowledge, server_token, stored):
        meta: Dict[str, Any] = {"visibility_verified": True, "private": True}
        if stored is not None:
            meta["id"] = stored
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME, metadata_json=json.dumps(meta))
        # Real rows as well as counters: a refresh that resets the counters
        # but leaves the old content must fail (#132 review).
        symbol_id = await _review._seed_index(auth_db, repo_id)
        await _set_counts(auth_db, repo_id, 3, 4)
        await _grant_raw(auth_db, repo_id)
        knowledge._get_repo_json, _ = _scripted([({"private": True, "id": 77}, 200)])
        updated, _ = await knowledge.refresh_visibility(
            await knowledge.get_repository_by_id(repo_id))
        assert updated.metadata["id"] == 77
        assert await _grant_count(auth_db, repo_id) == 0
        assert updated.metadata.get("visibility_reindex_needed") is True
        assert (updated.file_count, updated.symbol_count) == (0, 0)
        assert await _review._index_counts(auth_db, repo_id) == (0, 0, 0, 0)
        assert not await _review._symbol_exists(auth_db, symbol_id)

    # Invalid stored ids that Python finds equal to the fetched id.
    EQUAL_INVALID = [(True, 1), (77.0, 77), (1.0, 1)]

    @pytest.mark.parametrize("stored,fetched", EQUAL_INVALID)
    async def test_numerically_equal_invalid_id_unproven(
            self, auth_db, knowledge, server_token, stored, fetched):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME, metadata_json=json.dumps(
            {"visibility_verified": True, "private": True, "id": stored}))
        symbol_id = await _review._seed_index(auth_db, repo_id)  # real rows (#132 review)
        await _set_counts(auth_db, repo_id, 3, 4)
        await _grant_raw(auth_db, repo_id)
        knowledge._get_repo_json, _ = _scripted([({"private": True, "id": fetched}, 200)])
        updated, _ = await knowledge.refresh_visibility(
            await knowledge.get_repository_by_id(repo_id))
        assert updated.metadata["id"] == fetched
        assert type(updated.metadata["id"]) is int
        assert await _grant_count(auth_db, repo_id) == 0
        assert updated.metadata.get("visibility_reindex_needed") is True
        assert (updated.file_count, updated.symbol_count) == (0, 0)
        assert await _review._index_counts(auth_db, repo_id) == (0, 0, 0, 0)
        assert not await _review._symbol_exists(auth_db, symbol_id)

    @pytest.mark.parametrize("stored,fetched", EQUAL_INVALID)
    async def test_numerically_equal_invalid_id_commit_proven(
            self, auth_db, knowledge, server_token, stored, fetched):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME, metadata_json=json.dumps({
            "visibility_verified": True, "private": True, "id": stored,
            rk.IDENTITY_UNRESOLVED_KEY: dict(UNRESOLVED),
        }))
        await _set_counts(auth_db, repo_id, 3, 4)
        await _grant_raw(auth_db, repo_id)
        knowledge._get_repo_json, _ = _scripted([({"private": True, "id": fetched}, 200)])
        knowledge._commit_in_repository = AsyncMock(return_value=(True, None))
        updated, _ = await knowledge.refresh_visibility(
            await knowledge.get_repository_by_id(repo_id))
        # The membership check ran, for the fetched id and the indexed
        # commit: the proven path, not the unproven one (round 42 review).
        knowledge._commit_in_repository.assert_awaited_once()
        args = knowledge._commit_in_repository.await_args.args
        assert args[2:4] == (fetched, "deadbeef") and type(args[2]) is int
        assert updated.metadata["id"] == fetched
        assert type(updated.metadata["id"]) is int
        assert await _grant_count(auth_db, repo_id) == 0
        # The proven index is kept (round 42 review); the grants still go.
        assert "visibility_reindex_needed" not in updated.metadata
        assert (updated.file_count, updated.symbol_count) == (3, 4)

    async def test_same_valid_id_keeps_grants(self, auth_db, knowledge, server_token):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME, metadata_json=json.dumps(
            {"visibility_verified": True, "private": True, "id": 77}))
        await _set_counts(auth_db, repo_id, 3, 4)
        await _grant_raw(auth_db, repo_id)
        knowledge._get_repo_json, _ = _scripted([({"private": True, "id": 77}, 200)])
        updated, _ = await knowledge.refresh_visibility(
            await knowledge.get_repository_by_id(repo_id))
        assert await _grant_count(auth_db, repo_id) == 1
        assert "visibility_reindex_needed" not in updated.metadata
        assert (updated.file_count, updated.symbol_count) == (3, 4)


# ===================================================================
# 4859687471: grants need a positive integer id
# ===================================================================


class TestPositiveGithubId:
    @pytest.mark.parametrize("bad", [0, -1])
    async def test_stored_non_positive_id_is_not_granted(self, auth_db, bad):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME,
                                     metadata_json=json.dumps({"id": bad}))
        assert await auth_db.set_repo_access(repo_id, "42", "full", granted_by="1") is False
        assert await auth_db.set_repo_access(repo_id, "42", "full", granted_by="1",
                                             expected_github_id=bad) is False
        assert await _grant_count(auth_db, repo_id) == 0

    @pytest.mark.parametrize("bad", [0, -1])
    async def test_read_and_revoke_treat_it_as_no_id(self, auth_db, bad):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME,
                                     metadata_json=json.dumps({"id": bad}))
        await _grant_raw(auth_db, repo_id)
        assert await auth_db.get_repo_access(repo_id, "42", expected_github_id=bad) is None
        # An invalid stored id matches "no id", as an absent one does
        assert await auth_db.revoke_repo_access(repo_id, "42", expected_github_id=None) is True
        assert await _grant_count(auth_db, repo_id) == 0

    async def test_valid_id_still_matches(self, auth_db):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME,
                                     metadata_json=json.dumps({"id": 77}))
        assert await auth_db.set_repo_access(repo_id, "42", "full", granted_by="1",
                                             expected_github_id=77) is True
        assert await auth_db.get_repo_access(repo_id, "42", expected_github_id=77) is not None
        assert await auth_db.get_repo_access(repo_id, "42", expected_github_id=78) is None
        assert await auth_db.revoke_repo_access(repo_id, "42", expected_github_id=None) is False
        assert await auth_db.revoke_repo_access(repo_id, "42", expected_github_id=77) is True

    def test_knowledge_rule(self):
        assert rk._is_github_id(1) and not rk._is_github_id(0)
        assert not rk._is_github_id(-5) and not rk._is_github_id(True)


# ===================================================================
# 4859687358: a cleared index that the refresh verifies private is rebuilt
# ===================================================================


class TestRefreshThenRebuild:
    async def test_cleared_index_verified_private_is_rebuilt_now(
            self, auth_db, knowledge, server_token):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME, metadata_json=json.dumps({
            "id": 77, "visibility_verified": False, "private": True,
            "visibility_reindex_needed": True,
        }))
        knowledge._get_repo_json, _ = _scripted([({"private": True, "id": 77}, 200)])
        knowledge._clone_repository_unlocked = AsyncMock(side_effect=RuntimeError("stop"))
        with pytest.raises(RuntimeError, match="stop"):
            await knowledge.index_repository(URL, guild_id="1")
        knowledge._clone_repository_unlocked.assert_awaited_once()
        info = await knowledge.get_repository_by_id(repo_id)
        assert info.metadata["visibility_verified"] is True

    async def test_index_not_cleared_is_not_rebuilt(self, auth_db, knowledge, server_token):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME, metadata_json=json.dumps(
            {"id": 77, "visibility_verified": False, "private": True}))
        knowledge._get_repo_json, _ = _scripted([({"private": True, "id": 77}, 200)])
        knowledge._clone_repository_unlocked = AsyncMock(side_effect=AssertionError("clone"))
        info = await knowledge.index_repository(URL, guild_id="1")
        assert info.id == repo_id and info.metadata["visibility_verified"] is True
        knowledge._clone_repository_unlocked.assert_not_awaited()

    async def test_refreshed_row_with_cleanup_pending_is_not_cloned(
            self, auth_db, knowledge, server_token):
        # Unbound before the refresh (verified private, no id); the refresh
        # (or a concurrent one) leaves the index cleared and a cleanup
        # pending: no clone until the cleanup succeeds.
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME, metadata_json=json.dumps(
            {"visibility_verified": True, "private": True}))
        before = await knowledge.get_repository_by_id(repo_id)
        after = copy.deepcopy(before)
        after.metadata = dict(before.metadata, id=77, visibility_reindex_needed=True,
                              **{rk.IDENTITY_CLEANUP_PENDING_KEY: True})
        knowledge.refresh_visibility = AsyncMock(return_value=(after, 200))
        knowledge._clone_repository_unlocked = AsyncMock(side_effect=AssertionError("clone"))
        info = await knowledge.index_repository(URL, guild_id="1")
        knowledge.refresh_visibility.assert_awaited_once()
        knowledge._clone_repository_unlocked.assert_not_awaited()
        assert info.metadata[rk.IDENTITY_CLEANUP_PENDING_KEY] is True


# ===================================================================
# 4859687492: an unreadable cold overview answer does not demote
# ===================================================================


@pytest.fixture
def denials(monkeypatch) -> List[Dict[str, Any]]:
    seen: List[Dict[str, Any]] = []

    async def deny(repo_info, owner, repo):
        seen.append(repo_info)
        raise ToolExecutionError("now treated as private")

    monkeypatch.setattr(tools_mod, "_deny_stale_public", deny)
    return seen


@pytest.fixture
def empty_cache(tmp_path, monkeypatch):
    c = RepoCacheManager(cache_dir=str(tmp_path / "cache"))
    monkeypatch.setattr(tools_mod, "get_cache_manager", lambda: c)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    return c


class TestColdOverview:
    @pytest.mark.parametrize("body", [{"id": 77}, {"id": 77, "private": None}, ["x"]])
    async def test_unreadable_answer_is_retryable(self, monkeypatch, denials, empty_cache,
                                                   body):
        row = _tool_row(meta={"id": 77})
        _authorize_as(monkeypatch, row)
        _patch_session(monkeypatch, {
            tools_mod._github_repo_api_base(row, OWNER, NAME): _Resp(200, body)})
        with pytest.raises(ToolExecutionError, match="Try again"):
            await tools_mod.fetch_github_info(f"{OWNER}/{NAME}")
        assert denials == []

    async def test_private_answer_demotes(self, monkeypatch, denials, empty_cache):
        row = _tool_row(meta={"id": 77})
        _authorize_as(monkeypatch, row)
        _patch_session(monkeypatch, {
            tools_mod._github_repo_api_base(row, OWNER, NAME):
                _Resp(200, {"id": 77, "private": True})})
        with pytest.raises(ToolExecutionError, match="now treated as private"):
            await tools_mod.fetch_github_info(f"{OWNER}/{NAME}")
        assert len(denials) == 1


# ===================================================================
# 4859687373: /repo remove cancelled during its commit
# ===================================================================


class TestRemoveCancelledDuringCommit:
    async def _cancel_during_commit(self, knowledge, monkeypatch, repo_id, fail=False):
        entered, gate = asyncio.Event(), asyncio.Event()
        real_commit = knowledge.db.commit
        state = {"first": True}

        async def slow_commit():
            if state["first"]:
                state["first"] = False
                entered.set()
                await gate.wait()
                if fail:
                    raise RuntimeError("commit failed")
            return await real_commit()

        monkeypatch.setattr(knowledge.db, "commit", slow_commit)
        task = asyncio.create_task(knowledge.remove_repository(repo_id))
        try:
            await asyncio.wait_for(entered.wait(), 5)
            task.cancel()
            await asyncio.sleep(0)
            gate.set()
            done, _ = await asyncio.wait({task}, timeout=5)
            assert task in done
            assert task.cancelled()
        finally:
            # Every exit: open the gate, then cancel and join a surviving
            # task before the fixtures are torn down (#132 review).
            gate.set()
            await _join(task)

    async def test_committed_removal_records_the_checkout(self, auth_db, knowledge,
                                                          monkeypatch):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME)
        checkout = _make_checkout(knowledge)
        await self._cancel_during_commit(knowledge, monkeypatch, repo_id)
        assert await knowledge.get_repository_by_id(repo_id) is None
        assert checkout.exists()
        assert _pending(knowledge) == [(OWNER, NAME)]
        result = await knowledge.retry_pending_clone_deletions()
        assert result == {"deleted": 1, "dropped": 0, "pending": 0}
        assert not checkout.exists()

    async def test_rolled_back_removal_keeps_the_checkout(self, auth_db, knowledge,
                                                          monkeypatch):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME)
        checkout = _make_checkout(knowledge)
        await self._cancel_during_commit(knowledge, monkeypatch, repo_id, fail=True)
        assert await knowledge.get_repository_by_id(repo_id) is not None
        assert checkout.exists()
        assert _pending(knowledge) == []

    async def test_cancelled_during_sharing_check_records_it(self, auth_db, knowledge,
                                                             monkeypatch):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME)
        checkout = _make_checkout(knowledge)
        entered = asyncio.Event()
        # Only the cancellation should end the fake; the test can still
        # release it, so a regression cannot leave the task running into
        # fixture teardown (#132 review).
        release = asyncio.Event()

        async def in_use(owner, name, path):
            entered.set()
            await release.wait()
            return False

        knowledge._checkout_in_use = in_use
        # A test-controlled ledger worker: the cancelled removal waits for it,
        # and the cleanup can always release it (#132 review).
        ledger_entered, ledger_release = threading.Event(), threading.Event()
        real_update = knowledge._update_pending_clone_deletions

        def update(add, remove):
            ledger_entered.set()
            ledger_release.wait(10)
            return real_update(add, remove)

        knowledge._update_pending_clone_deletions = update
        task = asyncio.create_task(knowledge.remove_repository(repo_id))
        try:
            await asyncio.wait_for(entered.wait(), 5)
            task.cancel()
            loop = asyncio.get_running_loop()
            deadline = loop.time() + 5
            while not ledger_entered.is_set() and loop.time() < deadline:
                await asyncio.sleep(0.01)
            assert ledger_entered.is_set()
            # The cancelled removal waits for its ledger record.
            assert not task.done()
            ledger_release.set()
            done, _ = await asyncio.wait({task}, timeout=5)
            assert task in done and task.cancelled()
            assert await knowledge.get_repository_by_id(repo_id) is None
            assert checkout.exists() and _pending(knowledge) == [(OWNER, NAME)]
        finally:
            release.set()
            ledger_release.set()
            await _join(task)


# ===================================================================
# 4859687392 / 4859687344: blocking file I/O runs in worker threads
# ===================================================================


class TestWorkerThreads:
    async def test_ledger_io_is_off_the_event_loop(self, auth_db, knowledge, monkeypatch):
        threads: List[threading.Thread] = []
        real_read = rk.RepositoryKnowledge._read_pending_clone_deletions

        def read(self):
            threads.append(threading.current_thread())
            return real_read(self)

        monkeypatch.setattr(rk.RepositoryKnowledge, "_read_pending_clone_deletions", read)
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME)
        _make_checkout(knowledge)
        state = {"left": 1}
        real_rmtree = rk._rmtree_strict

        async def rmtree(path):
            if state["left"]:
                state["left"] -= 1
                raise PermissionError("locked")
            await real_rmtree(path)

        monkeypatch.setattr(rk, "_rmtree_strict", rmtree)
        assert await knowledge.remove_repository(repo_id) == rk.CLONE_FAILED
        assert _pending(knowledge) == [(OWNER, NAME)]
        await knowledge.retry_pending_clone_deletions()
        assert _pending(knowledge) == []
        assert threads and all(t is not threading.main_thread() for t in threads)

    async def test_cache_invalidation_is_off_the_event_loop(self, tmp_path, monkeypatch):
        cache = RepoCacheManager(cache_dir=str(tmp_path / "cache"))
        threads: List[threading.Thread] = []
        real_sweep = RepoCacheManager._sweep_repo_entries

        def sweep(self, owner, repo):
            threads.append(threading.current_thread())
            return real_sweep(self, owner, repo)

        monkeypatch.setattr(RepoCacheManager, "_sweep_repo_entries", sweep)
        await cache.set_overview(OWNER, NAME, {"formatted_output": "x"})
        await cache.invalidate_repo(OWNER, NAME, strict=True)
        assert await cache.get_overview(OWNER, NAME) is None
        assert threads and threads[0] is not threading.main_thread()

    async def test_strict_invalidation_failure_propagates(self, tmp_path, monkeypatch):
        cache = RepoCacheManager(cache_dir=str(tmp_path / "cache"))
        monkeypatch.setattr(RepoCacheManager, "_sweep_repo_entries",
                            lambda self, owner, repo: [tmp_path / "stuck"])
        with pytest.raises(OSError):
            await cache.invalidate_repo(OWNER, NAME, strict=True)
        await cache.invalidate_repo(OWNER, NAME)  # lenient: logged only


# ===================================================================
# 4859687627: a failed startup retry schedules another heal pass
# ===================================================================


class TestHealRetriesFailedDeletions:
    async def test_startup_retry_failure_is_reported(self, auth_db, knowledge, monkeypatch):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME)
        checkout = _make_checkout(knowledge)

        attempts = []

        async def always_fails(path):
            attempts.append(path)
            raise PermissionError("locked")

        monkeypatch.setattr(rk, "_rmtree_strict", always_fails)
        assert await knowledge.remove_repository(repo_id) == rk.CLONE_FAILED
        before = len(attempts)
        summary = await knowledge.heal_unverified_visibility(delay_seconds=0)
        # The heal retried the deletion itself, not only reported the entry
        # (#132 review)
        assert [Path(p).resolve() for p in attempts[before:]] == [checkout.resolve()]
        assert summary["clone_deletions_pending"] == 1
        assert checkout.exists() and _pending(knowledge) == [(OWNER, NAME)]

    async def test_heal_task_schedules_another_pass(self):
        from app.discord_client import BBSBot

        knowledge = SimpleNamespace(heal_unverified_visibility=AsyncMock(side_effect=[
            {"checked": 0, "stopped_on": None, "clone_deletions_pending": 1},
            {"checked": 0, "stopped_on": None, "clone_deletions_pending": 0},
        ]))
        storage = SimpleNamespace(get_repo_knowledge=AsyncMock(return_value=knowledge))
        await asyncio.wait_for(BBSBot._heal_repo_visibility(
            SimpleNamespace(storage=storage), initial_delay=0, retry_delay=0), 5)
        assert knowledge.heal_unverified_visibility.await_count == 2


# ===================================================================
# 4859687404 / 4859687418 / 4859687437: built-in search agrees with ripgrep
# ===================================================================


class TestGlobAndLines:
    @pytest.mark.parametrize("pattern", ["[a-c-e].py", "src/[!a-c-e]x.py", "[0-3-9]*"])
    def test_chained_ranges_are_refused(self, pattern):
        with pytest.raises(ValueError, match="chained"):
            validate_file_pattern(pattern)

    @pytest.mark.parametrize("pattern", ["[a-c].py", "[a-c-].py", "[-a].py", "[a-ce-g].py"])
    def test_ordinary_classes_stay_valid(self, pattern):
        validate_file_pattern(pattern)

    def test_local_names_match_by_raw_bytes(self):
        # API paths are text: 'é' is two UTF-8 bytes
        assert not _glob_matches("é.py", "?.py")
        assert _glob_matches("é.py", "??.py", local=True)
        if os.name != "nt":
            # A non-UTF-8 POSIX name arrives surrogate-escaped: one raw byte
            assert _glob_matches("\udcff.py", "?.py", local=True)
            assert not _glob_matches("\udcff.py", "??.py", local=True)

    def test_line_numbers_count_lf_only(self, tmp_path):
        (tmp_path / "a.txt").write_bytes(b"first\x0cneedle\r\nsecond\r\nlast needle")
        results = RepoSearchManager._search_files_python(tmp_path, "needle", "*", 10, 1)
        assert [(r.line_number, r.line_content) for r in results] == [
            (1, "first\x0cneedle"), (3, "last needle")]
        assert results[0].context_after == ["second"]
        assert results[1].context_before == ["second"]
