"""PR #132 review round 38: index checkouts and the clone lock.

Covers:
- a refresh-driven promotion (restricted -> public without a clone) deletes
  the index checkout even when its HEAD is the proven commit: the proof
  covers the commit, not how the checkout was made
- index_repository resolves the row under its final clone lock and adopts
  the row's stored URL and owner/name before any checkout is touched, so a
  row created meanwhile in another spelling is indexed (and cloned) under
  that spelling
- a refresh that waited for the clone lock while the row changed clears
  nothing (no cache invalidation, no search-clone deletion)
- a checkout whose deletion failed after /repo remove deleted its row is
  recorded and retried by the next removal (of any repository) and by the
  startup heal; a retry never deletes a checkout a row uses again
"""
from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock

import pytest

import app.repo_knowledge as rk
from tests import test_repo_visibility_review as _review
from tests.test_repo_visibility_review import (
    NAME,
    OWNER,
    URL,
    _insert_repo,
    _scripted,
    _set_row,
)

# The shared fixtures, bound by assignment so pytest finds them here.
auth_db = _review.auth_db
knowledge = _review.knowledge
no_token = _review.no_token
server_token = _review.server_token


class _SignallingLock(asyncio.Lock):
    """A clone lock that signals each acquisition attempt, so a test can
    observe a task waiting on it."""

    def __init__(self):
        super().__init__()
        self.attempted = asyncio.Event()

    async def acquire(self):
        self.attempted.set()
        return await super().acquire()


@pytest.fixture(autouse=True)
def _fresh_clone_lock(monkeypatch):
    """A fresh clone lock per test (see round 33)."""
    monkeypatch.setitem(rk._CLONE_LOCKS, f"{OWNER}/{NAME}".lower(), asyncio.Lock())


def _make_checkout(knowledge, owner=OWNER, name=NAME):
    path = knowledge.clone_dir / owner / name
    (path / ".git").mkdir(parents=True, exist_ok=True)
    (path / "main.py").write_text("def helper():\n    return 1\n", encoding="utf-8")
    return path


def _pending(knowledge):
    path = knowledge.clone_dir / rk.PENDING_CLONE_DELETIONS_FILE
    if not path.exists():
        return []
    return [(e["owner"], e["repo"]) for e in json.loads(path.read_text(encoding="utf-8"))]


# ===================================================================
# Item 1: promotion drops the index checkout whatever its HEAD
# ===================================================================


class TestPromotionDropsTheIndexCheckout:
    async def test_checkout_at_the_proven_commit_is_deleted(self, auth_db, knowledge,
                                                            no_token):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME,
                                     metadata_json=json.dumps({"id": 5}))
        checkout = _make_checkout(knowledge)
        # HEAD is exactly the proven (indexed) commit
        knowledge._get_commit_sha = AsyncMock(return_value="deadbeef")
        fake, _ = _scripted([({"private": False, "id": 5}, 200)] * 2)
        knowledge._get_repo_json = fake
        updated, _ = await knowledge.refresh_visibility(
            await knowledge.get_repository_by_id(repo_id)
        )
        assert updated.is_private is False and updated.access_level == "public"
        # The proof covers the commit, not the checkout's provenance
        assert not checkout.exists()

    async def test_absent_checkout_is_recloned_by_update(self, auth_db, knowledge, no_token,
                                                         tmp_path):
        """After the promotion deleted it, a later rebuild makes a fresh
        checkout (update_repository clones when none is on disk)."""
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME,
                                     metadata_json=json.dumps({"id": 5}))
        _make_checkout(knowledge)
        knowledge._get_commit_sha = AsyncMock(return_value="deadbeef")
        fake, _ = _scripted([({"private": False, "id": 5}, 200)] * 2)
        knowledge._get_repo_json = fake
        await knowledge.refresh_visibility(await knowledge.get_repository_by_id(repo_id))
        assert not (knowledge.clone_dir / OWNER / NAME).exists()

        fresh = tmp_path / "fresh"
        (fresh / ".git").mkdir(parents=True)
        knowledge._clone_repository_unlocked = AsyncMock(return_value=fresh)
        knowledge.index_repository = AsyncMock(return_value="reindexed")
        assert await knowledge.update_repository(repo_id) == "reindexed"
        knowledge._clone_repository_unlocked.assert_awaited_once()
        assert knowledge._clone_repository_unlocked.await_args.args[:2] == (OWNER, NAME)


# ===================================================================
# Item 2: the row found under the final clone lock decides the spelling
# ===================================================================


class TestRowResolvedUnderTheFinalLock:
    async def test_row_created_in_another_spelling_is_adopted(self, auth_db, knowledge,
                                                              server_token, tmp_path):
        lower_url = f"https://github.com/{OWNER.lower()}/{NAME.lower()}"
        created = {}

        async def user_token(user_id):
            # Between the first read (no row) and the final clone lock,
            # another index commits the row as OWNER/NAME.
            if "id" not in created:
                created["id"] = await _insert_repo(
                    auth_db, URL, OWNER, NAME, metadata_json=json.dumps({"id": 7})
                )
            return None

        knowledge._user_github_token = user_token
        checkout = tmp_path / "work"
        (checkout / ".git").mkdir(parents=True)
        (checkout / "main.py").write_text("def helper():\n    return 1\n", encoding="utf-8")
        knowledge._clone_repository_unlocked = AsyncMock(return_value=checkout)
        knowledge._get_commit_sha = AsyncMock(return_value="deadbeef")
        fake, _ = _scripted([({"private": True, "id": 7}, 200)] * 2)
        knowledge._get_repo_json = fake

        info = await knowledge.index_repository(lower_url, guild_id="1")

        # The checkout is made (and later removed) under the row's spelling
        knowledge._clone_repository_unlocked.assert_awaited_once()
        assert knowledge._clone_repository_unlocked.await_args.args[:2] == (OWNER, NAME)
        assert info.id == created["id"]
        assert (info.repo_url, info.repo_owner, info.repo_name) == (URL, OWNER, NAME)
        async with auth_db.get_connection() as db:
            async with db.execute("SELECT COUNT(*) FROM repo_index") as cur:
                assert (await cur.fetchone())[0] == 1

    async def test_no_row_keeps_the_requested_spelling(self, auth_db, knowledge,
                                                       server_token, tmp_path):
        lower_url = f"https://github.com/{OWNER.lower()}/{NAME.lower()}"
        checkout = tmp_path / "work"
        (checkout / ".git").mkdir(parents=True)
        (checkout / "main.py").write_text("x = 1\n", encoding="utf-8")
        knowledge._clone_repository_unlocked = AsyncMock(return_value=checkout)
        knowledge._get_commit_sha = AsyncMock(return_value="deadbeef")
        fake, _ = _scripted([({"private": True, "id": 7}, 200)] * 2)
        knowledge._get_repo_json = fake

        info = await knowledge.index_repository(lower_url, guild_id="1")

        assert knowledge._clone_repository_unlocked.await_args.args[:2] == (
            OWNER.lower(), NAME.lower()
        )
        assert info.repo_url == lower_url


# ===================================================================
# Item 3: a stale refresh clears nothing
# ===================================================================


class TestStaleRefreshClearsNothing:
    async def test_row_changed_while_waiting_for_the_lock(self, auth_db, knowledge, no_token,
                                                          monkeypatch):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME,
                                     metadata_json=json.dumps({"id": 5}))
        lock = _SignallingLock()
        monkeypatch.setitem(rk._CLONE_LOCKS, f"{OWNER}/{NAME}".lower(), lock)
        knowledge._drop_search_clone = AsyncMock()
        knowledge._drop_unproven_clone = AsyncMock()
        fake, _ = _scripted([({"private": False, "id": 5}, 200)] * 2)
        knowledge._get_repo_json = fake

        info = await knowledge.get_repository_by_id(repo_id)
        await lock.acquire()  # a rebuild holds the lock
        lock.attempted.clear()
        task = asyncio.create_task(knowledge.refresh_visibility(info))
        try:
            await asyncio.wait_for(lock.attempted.wait(), 5)
            # The rebuild publishes a newer generation of the row
            await _set_row(auth_db, repo_id, True, "private_filtered",
                           {"id": 5, "rebuilt": True})
        except BaseException:
            await _release_and_drain(lock, task)
            raise
        lock.release()
        updated, _ = await asyncio.wait_for(task, 5)

        knowledge.cache.invalidate_repo.assert_not_awaited()
        knowledge._drop_search_clone.assert_not_awaited()
        knowledge._drop_unproven_clone.assert_not_awaited()
        # The stale result is discarded: the rebuilt row stands
        assert updated.is_private is True
        assert updated.metadata.get("rebuilt") is True

    async def test_current_refresh_runs_every_cleanup(self, auth_db, knowledge, no_token):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME,
                                     metadata_json=json.dumps({"id": 5}))
        knowledge._drop_search_clone = AsyncMock()
        knowledge._drop_unproven_clone = AsyncMock()
        fake, _ = _scripted([({"private": False, "id": 5}, 200)] * 2)
        knowledge._get_repo_json = fake
        updated, _ = await knowledge.refresh_visibility(
            await knowledge.get_repository_by_id(repo_id)
        )
        assert updated.access_level == "public"
        knowledge.cache.invalidate_repo.assert_awaited_once_with(OWNER, NAME, strict=True)
        knowledge._drop_search_clone.assert_awaited_once_with(OWNER, NAME)
        knowledge._drop_unproven_clone.assert_awaited_once()


# ===================================================================
# Item 4: a failed checkout deletion stays retryable
# ===================================================================


async def _release_and_drain(lock, task):
    """Failure cleanup: release the lock, then cancel and await the task, so
    it cannot outlive fixture teardown (#132 review). With the lock released
    nothing blocks the child, so it is cancelled again after every timed
    wait until it has stopped, within an overall bound: a child that still
    cannot stop is reported as a deadlock instead of hanging the run
    (_cancel_and_drain, #132 review)."""
    lock.release()
    await _review._cancel_and_drain(task)


def _failing_rmtree(monkeypatch, failures):
    real = rk._rmtree_strict
    state = {"left": failures}

    async def rmtree(path):
        if state["left"] > 0:
            state["left"] -= 1
            raise PermissionError(f"locked: {path}")
        await real(path)

    monkeypatch.setattr(rk, "_rmtree_strict", rmtree)
    return state


class TestFailedCheckoutDeletionIsRetried:
    async def test_next_removal_of_another_repo_retries_it(self, auth_db, knowledge,
                                                           monkeypatch):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME)
        checkout = _make_checkout(knowledge)
        _failing_rmtree(monkeypatch, 1)

        assert await knowledge.remove_repository(repo_id) == rk.CLONE_FAILED
        assert await knowledge.get_repository_by_id(repo_id) is None
        # Still in place right before the other removal, so only that
        # removal can have retried it (round 43 review).
        assert checkout.exists()
        assert _pending(knowledge) == [(OWNER, NAME)]

        other_id = await _insert_repo(auth_db, "https://github.com/other/thing",
                                      "other", "thing")
        assert await knowledge.remove_repository(other_id, delete_clone=False) == (
            rk.CLONE_PRESERVED
        )
        assert not checkout.exists()
        assert _pending(knowledge) == []

    async def test_repeated_removal_finds_no_row(self, auth_db, knowledge, monkeypatch):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME)
        _make_checkout(knowledge)
        _failing_rmtree(monkeypatch, 1)
        assert await knowledge.remove_repository(repo_id) == rk.CLONE_FAILED
        # Repeating /repo remove for it finds no row (access stays removed)
        assert await knowledge.remove_repository(repo_id) is None

    async def test_repeated_failure_stays_recorded(self, auth_db, knowledge, monkeypatch):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME)
        checkout = _make_checkout(knowledge)
        _failing_rmtree(monkeypatch, 2)
        assert await knowledge.remove_repository(repo_id) == rk.CLONE_FAILED
        result = await knowledge.retry_pending_clone_deletions()
        assert result == {"deleted": 0, "dropped": 0, "pending": 1}
        assert checkout.exists() and _pending(knowledge) == [(OWNER, NAME)]
        result = await knowledge.retry_pending_clone_deletions()
        assert result == {"deleted": 1, "dropped": 0, "pending": 0}
        assert not checkout.exists() and _pending(knowledge) == []

    async def test_startup_heal_retries_it(self, auth_db, knowledge, monkeypatch):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME)
        checkout = _make_checkout(knowledge)
        _failing_rmtree(monkeypatch, 1)
        assert await knowledge.remove_repository(repo_id) == rk.CLONE_FAILED
        await knowledge.heal_unverified_visibility(delay_seconds=0)
        assert not checkout.exists()
        assert _pending(knowledge) == []

    async def test_checkout_used_by_a_row_again_is_not_deleted(self, auth_db, knowledge,
                                                               monkeypatch):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME)
        checkout = _make_checkout(knowledge)
        _failing_rmtree(monkeypatch, 1)
        assert await knowledge.remove_repository(repo_id) == rk.CLONE_FAILED
        # Indexed anew (another guild, or the same one) before the retry
        await _insert_repo(auth_db, URL, OWNER, NAME, guild_id="2")
        result = await knowledge.retry_pending_clone_deletions()
        assert result == {"deleted": 0, "dropped": 1, "pending": 0}
        assert checkout.exists()
        assert _pending(knowledge) == []

    async def test_retry_waits_for_the_clone_lock(self, auth_db, knowledge, monkeypatch):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME)
        checkout = _make_checkout(knowledge)
        _failing_rmtree(monkeypatch, 1)
        assert await knowledge.remove_repository(repo_id) == rk.CLONE_FAILED
        lock = _SignallingLock()
        monkeypatch.setitem(rk._CLONE_LOCKS, f"{OWNER}/{NAME}".lower(), lock)
        await lock.acquire()  # an index is running
        lock.attempted.clear()
        task = asyncio.create_task(knowledge.retry_pending_clone_deletions())
        try:
            await asyncio.wait_for(lock.attempted.wait(), 5)
            await asyncio.sleep(0)
            assert not task.done() and checkout.exists()
        except BaseException:
            await _release_and_drain(lock, task)
            raise
        lock.release()
        assert (await asyncio.wait_for(task, 5))["deleted"] == 1
        assert not checkout.exists()

    async def test_row_indexed_while_the_retry_waits_keeps_the_checkout(
        self, auth_db, knowledge, monkeypatch
    ):
        # The reference check runs under the clone lock: a row that the
        # running index publishes while the retry waits keeps its checkout
        # (#132 review).
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME)
        checkout = _make_checkout(knowledge)
        _failing_rmtree(monkeypatch, 1)
        assert await knowledge.remove_repository(repo_id) == rk.CLONE_FAILED
        lock = _SignallingLock()
        monkeypatch.setitem(rk._CLONE_LOCKS, f"{OWNER}/{NAME}".lower(), lock)
        await lock.acquire()  # an index is running
        lock.attempted.clear()
        task = asyncio.create_task(knowledge.retry_pending_clone_deletions())
        try:
            await asyncio.wait_for(lock.attempted.wait(), 5)
            await asyncio.sleep(0)
            assert not task.done()
            # The index publishes its row before it releases the lock
            await _insert_repo(auth_db, URL, OWNER, NAME, guild_id="2")
        except BaseException:
            await _release_and_drain(lock, task)
            raise
        lock.release()
        assert await asyncio.wait_for(task, 5) == {"deleted": 0, "dropped": 1, "pending": 0}
        assert checkout.exists()
