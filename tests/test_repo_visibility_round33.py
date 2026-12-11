"""PR #132 review round 33: heal resilience, commit outcome on cancellation,
committed-only heal reads, permission 403s, stored-id grants, and the clone
lock held from cleanup to publication.

Covers:
- the startup heal task retries a pass that raised; cancellation propagates
- a rebuild cancelled during its commit keeps the checkout when the commit
  went through, and discards it when the commit failed
- the heal's eligibility reads (initial scan and per-row recheck) wait for
  the write lock, so an uncommitted index write is never seen
- a 403 that is not a rate limit is a per-row refusal: the row stays
  restricted with a definite failure and the pass continues; a rate-limit
  403 still stops it
- set_repo_access without an expected id still needs a numeric stored id
- refresh_visibility holds the clone lock from cleanup through the commit
  that makes a row public
"""
from __future__ import annotations

import asyncio
import json
import sqlite3
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import app.repo_knowledge as rk
from tests import test_repo_visibility_review as _review
from tests.test_repo_visibility_review import (
    NAME,
    OWNER,
    URL,
    _grant_count,
    _insert_repo,
    _row,
    _scripted,
)

# The shared fixtures, bound by assignment so pytest finds them here.
auth_db = _review.auth_db
knowledge = _review.knowledge
no_token = _review.no_token
server_token = _review.server_token


def _clone_lock():
    return rk._CLONE_LOCKS.setdefault(f"{OWNER}/{NAME}".lower(), asyncio.Lock())


@pytest.fixture(autouse=True)
def _fresh_clone_lock(monkeypatch):
    """A fresh clone lock per test: the module-level lock may be bound to an
    earlier test's event loop once it has been contended."""
    monkeypatch.setitem(rk._CLONE_LOCKS, f"{OWNER}/{NAME}".lower(), asyncio.Lock())


# ===================================================================
# The startup heal task survives a failed pass
# ===================================================================


class TestHealTaskRetriesFailedPass:
    async def test_pass_that_raises_is_retried(self):
        from app.discord_client import BBSBot

        heal = AsyncMock(side_effect=[RuntimeError("database is locked"), {}])
        knowledge_ = SimpleNamespace(heal_unverified_visibility=heal)
        storage = SimpleNamespace(get_repo_knowledge=AsyncMock(return_value=knowledge_))
        # An independent deadline: a heal that kept retrying after a
        # successful pass would otherwise never reach the assertion
        # (#132 review).
        await asyncio.wait_for(BBSBot._heal_repo_visibility(
            SimpleNamespace(storage=storage), initial_delay=0, retry_delay=0), 5)
        assert heal.await_count == 2

    async def test_get_repo_knowledge_failure_is_retried(self):
        from app.discord_client import BBSBot

        heal = AsyncMock(return_value={})
        knowledge_ = SimpleNamespace(heal_unverified_visibility=heal)
        storage = SimpleNamespace(get_repo_knowledge=AsyncMock(
            side_effect=[OSError("disk"), knowledge_]))
        await asyncio.wait_for(BBSBot._heal_repo_visibility(
            SimpleNamespace(storage=storage), initial_delay=0, retry_delay=0), 5)
        assert storage.get_repo_knowledge.await_count == 2
        heal.assert_awaited_once()

    async def test_cancellation_propagates(self):
        from app.discord_client import BBSBot

        heal = AsyncMock(side_effect=asyncio.CancelledError())
        knowledge_ = SimpleNamespace(heal_unverified_visibility=heal)
        storage = SimpleNamespace(get_repo_knowledge=AsyncMock(return_value=knowledge_))
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(BBSBot._heal_repo_visibility(
                SimpleNamespace(storage=storage), initial_delay=0, retry_delay=0), 5)
        heal.assert_awaited_once()


# ===================================================================
# A rebuild cancelled during its commit
# ===================================================================


class TestRebuildCommitOutcome:
    async def _start_rebuild(self, knowledge, tmp_path, commit_behaviour):
        checkout = tmp_path / "checkout"
        (checkout / ".git").mkdir(parents=True)
        (checkout / "main.py").write_text("x = 1\n", encoding="utf-8")
        knowledge._clone_repository_unlocked = AsyncMock(return_value=checkout)
        knowledge._get_commit_sha = AsyncMock(return_value="deadbeef")
        knowledge._discard_clone = AsyncMock()
        fake, _ = _scripted([({"private": True, "id": 7}, 200)] * 4)
        knowledge._get_repo_json = fake

        real_commit = knowledge.db.commit
        started = asyncio.Event()
        # Holds the commit until the rebuild is cancelled, so the outcome is
        # produced after the cancellation (#132 review).
        gate = asyncio.Event()

        async def commit():
            started.set()
            await gate.wait()
            await commit_behaviour(real_commit)

        knowledge.db.commit = commit
        task = asyncio.create_task(
            knowledge.index_repository(URL, guild_id="1", reclone=True))
        try:
            await asyncio.wait_for(started.wait(), 5)
            task.cancel()
            await asyncio.sleep(0)  # the cancellation reaches the rebuild first
            gate.set()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, 5)
        finally:
            gate.set()
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            knowledge.db.commit = real_commit
        return task

    async def test_commit_that_went_through_keeps_the_checkout(
            self, auth_db, knowledge, server_token, tmp_path):
        async def ok(real_commit):
            await real_commit()

        await self._start_rebuild(knowledge, tmp_path, ok)
        # The commit finished despite the cancellation: the index is current
        row = await knowledge.get_repository(URL, "1")
        assert row is not None and row.metadata.get("id") == 7
        knowledge._discard_clone.assert_not_called()

    async def test_failed_commit_discards_the_checkout(
            self, auth_db, knowledge, server_token, tmp_path):
        async def fail(real_commit):
            raise sqlite3.OperationalError("disk I/O error")

        await self._start_rebuild(knowledge, tmp_path, fail)
        knowledge._discard_clone.assert_awaited_once_with(OWNER, NAME)
        try:
            # The rebuild itself rolled back: no transaction is left open and
            # its row is gone, before any rollback by this test (#132 review).
            assert not knowledge.db.in_transaction
            assert await knowledge.get_repository(URL, "1") is None
        finally:
            if knowledge.db.in_transaction:
                await knowledge.db.rollback()  # cleanup only, after the asserts


# ===================================================================
# The heal reads committed rows only
# ===================================================================


async def _uncommitted_verified(knowledge, repo_id):
    """Write visibility_verified on the shared connection without committing,
    as an index in the middle of its transaction does."""
    await knowledge.db.execute(
        "UPDATE repo_index SET metadata_json = ? WHERE id = ?",
        (json.dumps({"id": 5, "visibility_verified": True}), repo_id),
    )
    assert knowledge.db.in_transaction


class _SignallingLock(asyncio.Lock):
    """Sets ``contended`` when an acquire finds the lock held."""

    def __init__(self):
        super().__init__()
        self.contended = asyncio.Event()

    async def acquire(self):
        if self.locked():
            self.contended.set()
        return await super().acquire()


class TestHealReadsCommittedRows:
    async def test_initial_scan_waits_for_a_pending_write(self, auth_db, knowledge):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME,
                                     metadata_json=json.dumps({"id": 5}))
        knowledge.refresh_visibility = AsyncMock(side_effect=lambda info: (info, 200))
        lock = _SignallingLock()
        knowledge._write_lock = lock
        task = None
        try:
            async with lock:
                await _uncommitted_verified(knowledge, repo_id)
                task = asyncio.create_task(
                    knowledge.heal_unverified_visibility(delay_seconds=0))
                # The transaction stays open until the scan has tried the
                # held write lock (#132 review).
                await asyncio.wait_for(lock.contended.wait(), 5)
                assert not task.done()
                knowledge.refresh_visibility.assert_not_called()
                await knowledge.db.rollback()  # the index failed
            await asyncio.wait_for(task, 5)
        finally:
            if task is not None and not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            if knowledge.db.in_transaction:
                await knowledge.db.rollback()
        knowledge.refresh_visibility.assert_awaited_once()
        assert knowledge.refresh_visibility.await_args.args[0].id == repo_id

    async def test_recheck_waits_for_a_pending_write(self, auth_db, knowledge):
        a = await _insert_repo(auth_db, "https://github.com/o/a", "o", "a",
                               metadata_json=json.dumps({"id": 4}))
        b = await _insert_repo(auth_db, "https://github.com/o/b", "o", "b",
                               metadata_json=json.dumps({"id": 5}))

        lock = _SignallingLock()
        knowledge._write_lock = lock
        holding = asyncio.Event()
        release = asyncio.Event()
        writers = []

        async def writer():
            async with knowledge._write_lock:
                await _uncommitted_verified(knowledge, b)
                holding.set()
                # The uncommitted write stays open until the test has seen
                # the heal's recheck block on the lock (#132 review).
                await release.wait()
                await knowledge.db.rollback()

        async def refresh(info):
            if info.id == a:
                writers.append(asyncio.create_task(writer()))
                await holding.wait()
            return info, 200

        knowledge.refresh_visibility = AsyncMock(side_effect=refresh)
        heal = asyncio.create_task(knowledge.heal_unverified_visibility(delay_seconds=0))
        try:
            # The recheck of b tries the write lock while the writer holds it
            await asyncio.wait_for(lock.contended.wait(), 5)
            await asyncio.sleep(0.05)
            assert not heal.done(), "the recheck must wait for the pending write"
            assert [c.args[0].id for c in knowledge.refresh_visibility.await_args_list] == [a]
            assert knowledge.db.in_transaction
            release.set()  # the writer rolls back (the index failed)
            await asyncio.wait_for(heal, 5)
            assert [c.args[0].id for c in knowledge.refresh_visibility.await_args_list] == [a, b]
        finally:
            release.set()
            if not heal.done():
                heal.cancel()
            await asyncio.gather(heal, *writers, return_exceptions=True)
            if knowledge.db.in_transaction:
                await knowledge.db.rollback()


# ===================================================================
# A permission 403 is per row; a rate-limit 403 stops the pass
# ===================================================================


class _ForbiddenResp:
    def __init__(self, headers, body="", status=403):
        self.status = status
        self.headers = headers
        self._body = body

    async def text(self):
        return self._body


class TestGithubStatus:
    @pytest.mark.parametrize("headers,body", [
        ({"X-RateLimit-Remaining": "4999"}, '{"message": "Repository access blocked"}'),
        ({"X-RateLimit-Remaining": "12"},
         '{"message": "Resource protected by organization SAML enforcement."}'),
    ])
    async def test_permission_403(self, headers, body):
        status = await rk._github_status(_ForbiddenResp(headers, body))
        assert rk._is_permission_denied(status)
        assert status == 403 and f"{status}" == "403" and json.dumps(status) == "403"

    @pytest.mark.parametrize("headers,body", [
        ({"X-RateLimit-Remaining": "0"}, '{"message": "API rate limit exceeded"}'),
        ({"X-RateLimit-Remaining": "0"}, ""),
        ({"X-RateLimit-Remaining": "50", "Retry-After": "60"}, ""),
        ({"X-RateLimit-Remaining": "50"},
         '{"message": "You have exceeded a secondary rate limit."}'),
        ({}, '{"message": "Forbidden"}'),  # no rate-limit headers: not provable
    ])
    async def test_rate_limit_or_unknown_403_stays_plain(self, headers, body):
        status = await rk._github_status(_ForbiddenResp(headers, body))
        assert status == 403 and not rk._is_permission_denied(status)

    async def test_other_statuses_unchanged(self):
        status = await rk._github_status(_ForbiddenResp({}, "", status=404))
        assert status == 404 and not rk._is_permission_denied(status)

    async def test_get_repo_json_returns_the_permission_status(self, knowledge, monkeypatch):
        import aiohttp
        resp = _ForbiddenResp({"X-RateLimit-Remaining": "100"}, '{"message": "blocked"}')

        class _Session:
            def __init__(self, *a, **k):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

            def get(self, url, headers=None, **kw):
                class _Ctx:
                    async def __aenter__(self):
                        return resp

                    async def __aexit__(self, *exc):
                        return False
                return _Ctx()

        monkeypatch.setattr(aiohttp, "ClientSession", _Session)
        data, status = await rk.RepositoryKnowledge._get_repo_json(knowledge, OWNER, NAME, {})
        assert data is None and rk._is_permission_denied(status)
        data, status = await rk.RepositoryKnowledge._get_commit_json(
            knowledge, OWNER, NAME, "deadbeef", 5)
        assert data is None and rk._is_permission_denied(status)

    async def test_proof_refused_by_permission_is_definite(self, knowledge):
        knowledge._get_commit_json = AsyncMock(return_value=(None, rk.PermissionDeniedStatus()))
        proven, status, _, definite = await knowledge._prove_public_content(
            OWNER, NAME, "deadbeef", None, 5)
        assert proven is False and status == 403 and definite is True
        knowledge._get_commit_json = AsyncMock(return_value=(None, 403))
        _, _, _, definite = await knowledge._prove_public_content(
            OWNER, NAME, "deadbeef", None, 5)
        assert definite is False


class TestHealPermission403:
    async def test_refused_row_does_not_stop_the_pass(self, auth_db, knowledge, server_token):
        a = await _insert_repo(auth_db, "https://github.com/o/a", "o", "a",
                               metadata_json=json.dumps({"id": 4}))
        b = await _insert_repo(auth_db, "https://github.com/o/b", "o", "b",
                               metadata_json=json.dumps({"id": 7}))
        fake, calls = _scripted([(None, rk.PermissionDeniedStatus()),
                                 ({"private": True, "id": 7}, 200)])
        knowledge._get_repo_json = fake
        summary = await knowledge.heal_unverified_visibility(delay_seconds=0)
        assert summary["stopped_on"] is None
        assert summary["forbidden"] == 1
        assert summary["checked"] == 2
        assert len(calls) == 2
        # The refused row stays restricted, with a definite failure recorded
        is_private, level, meta, _ = await _row(auth_db, a)
        assert (is_private, level) == (1, "private_filtered")
        failed = meta["visibility_check_failed"]
        assert failed["status"] == 403 and failed["definite"] is True
        assert failed["permission_denied"] is True
        # The next row was checked
        _, _, meta_b, _ = await _row(auth_db, b)
        assert meta_b["visibility_verified"] is True
        assert "retry_later" not in summary

        # The refusal backs off like any definite failure
        fake, calls = _scripted([])
        knowledge._get_repo_json = fake
        summary = await knowledge.heal_unverified_visibility(delay_seconds=0)
        assert summary["skipped_recent"] == 1 and calls == []

    async def test_rate_limit_403_still_stops_the_pass(self, auth_db, knowledge, server_token):
        a = await _insert_repo(auth_db, "https://github.com/o/a", "o", "a",
                               metadata_json=json.dumps({"id": 4}))
        await _insert_repo(auth_db, "https://github.com/o/b", "o", "b",
                           metadata_json=json.dumps({"id": 7}))
        fake, calls = _scripted([(None, 403)])
        knowledge._get_repo_json = fake
        summary = await knowledge.heal_unverified_visibility(delay_seconds=0)
        assert summary["stopped_on"] == 403 and type(summary["stopped_on"]) is int
        assert len(calls) == 1
        assert summary.get("forbidden") is None
        _, _, meta, _ = await _row(auth_db, a)
        assert meta["visibility_check_failed"]["definite"] is False
        assert "permission_denied" not in meta["visibility_check_failed"]


# ===================================================================
# set_repo_access needs a numeric stored id, expected id or not
# ===================================================================


class TestSetRepoAccessStoredId:
    @pytest.mark.parametrize("meta", [{}, {"id": "5"}, {"id": True}, {"id": 5.5}, {"id": None}])
    async def test_omitted_expected_id_needs_numeric_stored_id(self, auth_db, meta):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME, guild_id=None,
                                     metadata_json=json.dumps(meta))
        assert await auth_db.set_repo_access(repo_id, "42", "full", granted_by="1") is False
        assert await _grant_count(auth_db, repo_id) == 0

    async def test_invalid_metadata_json_is_refused(self, auth_db):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME, guild_id=None,
                                     metadata_json="not json")
        assert await auth_db.set_repo_access(repo_id, "42", "full", granted_by="1") is False
        assert await _grant_count(auth_db, repo_id) == 0

    async def test_omitted_expected_id_with_stored_id_succeeds(self, auth_db):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME, guild_id=None,
                                     metadata_json=json.dumps({"id": 5}))
        assert await auth_db.set_repo_access(repo_id, "42", "full", granted_by="1") is True
        assert await _grant_count(auth_db, repo_id) == 1

    async def test_expected_id_still_must_match(self, auth_db):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME, guild_id=None,
                                     metadata_json=json.dumps({"id": 5}))
        assert await auth_db.set_repo_access(repo_id, "42", "full", granted_by="1",
                                             expected_github_id=6) is False
        assert await auth_db.set_repo_access(repo_id, "42", "full", granted_by="1",
                                             expected_github_id=5) is True

    async def test_pending_cleanup_still_refused(self, auth_db):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME, guild_id=None,
                                     metadata_json=json.dumps(
                                         {"id": 5, rk.IDENTITY_CLEANUP_PENDING_KEY: True}))
        assert await auth_db.set_repo_access(repo_id, "42", "full", granted_by="1") is False


# ===================================================================
# The clone lock is held from cleanup to the public commit
# ===================================================================


class TestRefreshHoldsCloneLock:
    async def test_lock_held_through_the_public_commit(self, auth_db, knowledge, no_token):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME,
                                     metadata_json=json.dumps({"id": 5}))
        lock = _clone_lock()
        real_tx = knowledge._write_tx
        held = []

        @asynccontextmanager
        async def spy_tx():
            held.append(lock.locked())
            async with real_tx():
                yield

        knowledge._write_tx = spy_tx
        # The lock must still be held when the public row is committed, not
        # only when the write group begins (#132 review).
        real_commit = knowledge.db.commit
        at_commit = []

        async def spy_commit():
            at_commit.append(lock.locked())
            await real_commit()

        knowledge.db.commit = spy_commit
        fake, _ = _scripted([({"private": False, "id": 5}, 200)])
        knowledge._get_repo_json = fake
        # Bounded: a refresh that waits on the clone lock it holds fails
        # instead of hanging (#132 review)
        updated, _ = await asyncio.wait_for(knowledge.refresh_visibility(
            await knowledge.get_repository_by_id(repo_id)), 5)
        assert updated.is_private is False
        assert held == [True]
        assert at_commit and all(at_commit), at_commit
        assert not lock.locked()

    async def test_index_waiting_on_the_lock_sees_the_published_row(
            self, auth_db, knowledge, no_token):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME,
                                     metadata_json=json.dumps({"id": 5}))
        lock = _clone_lock()
        seen = []
        contenders = []

        async def contender():
            # Stands in for a /repo index: it takes the clone lock as soon as
            # it can and looks at the committed row.
            async with lock:
                seen.append((await _row(auth_db, repo_id))[0])

        async def invalidate(*a, **k):
            contenders.append(asyncio.create_task(contender()))
            await asyncio.sleep(0)

        knowledge.cache.invalidate_repo = AsyncMock(side_effect=invalidate)
        fake, _ = _scripted([({"private": False, "id": 5}, 200)])
        knowledge._get_repo_json = fake
        try:
            # Bounded, as above (#132 review)
            await asyncio.wait_for(knowledge.refresh_visibility(
                await knowledge.get_repository_by_id(repo_id)), 5)
            await asyncio.wait_for(asyncio.gather(*contenders), 5)
        finally:
            # A failed refresh must not leave a contender running
            for task in contenders:
                task.cancel()
            await asyncio.gather(*contenders, return_exceptions=True)
        # The index got the lock only after the public row was committed
        assert seen == [0]

    async def test_cleanup_failure_releases_the_lock(self, auth_db, knowledge, no_token):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME,
                                     metadata_json=json.dumps({"id": 5}))
        knowledge.cache.invalidate_repo = AsyncMock(side_effect=OSError("disk"))
        fake, _ = _scripted([({"private": False, "id": 5}, 200)])
        knowledge._get_repo_json = fake
        with pytest.raises(OSError):
            # Bounded, as above: a regression that holds the write lock
            # here fails instead of hanging (#132 review)
            await asyncio.wait_for(knowledge.refresh_visibility(
                await knowledge.get_repository_by_id(repo_id)), 5)
        assert not _clone_lock().locked()
        assert (await _row(auth_db, repo_id))[0] == 1  # still restricted

    async def test_identity_change_cleanup_failure_blocks_under_the_lock(
            self, auth_db, knowledge, server_token):
        # The block write (_write_tx) runs inside the clone lock: same order
        # as index_repository, and it completes (no deadlock).
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME,
                                     metadata_json=json.dumps({"id": 5}))
        knowledge.cache.invalidate_repo = AsyncMock(side_effect=OSError("disk"))
        fake, _ = _scripted([({"private": True, "id": 9}, 200)])
        knowledge._get_repo_json = fake
        # The fallback (block) write commits while the clone lock is held
        # (#132 review).
        lock = _clone_lock()
        real_commit = knowledge.db.commit
        at_commit = []

        async def spy_commit():
            at_commit.append(lock.locked())
            await real_commit()

        knowledge.db.commit = spy_commit
        real_block = knowledge._block_after_failed_identity_cleanup
        at_block = []

        async def spy_block(*args, **kwargs):
            at_block.append(lock.locked())
            await real_block(*args, **kwargs)

        knowledge._block_after_failed_identity_cleanup = spy_block
        with pytest.raises(OSError):
            await asyncio.wait_for(knowledge.refresh_visibility(
                await knowledge.get_repository_by_id(repo_id)), 5)
        assert at_block == [True]
        assert at_commit and all(at_commit), at_commit
        _, _, meta, _ = await _row(auth_db, repo_id)
        assert meta.get(rk.IDENTITY_CLEANUP_PENDING_KEY) is True
        assert not _clone_lock().locked()

    async def test_refresh_without_clone_drop_does_not_wait_for_an_index(
            self, auth_db, knowledge, server_token):
        # A verified same-id private refresh (with a token: a tokenless
        # private:True answer stays unverified) changes only the row.
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME,
                                     metadata_json=json.dumps({"id": 5}))
        fake, _ = _scripted([({"private": True, "id": 5}, 200)])
        knowledge._get_repo_json = fake
        async with _clone_lock():  # a long-running index holds it
            updated, status = await asyncio.wait_for(knowledge.refresh_visibility(
                await knowledge.get_repository_by_id(repo_id)), 5)
        assert status == 200 and updated.is_private is True
        assert updated.metadata.get("visibility_verified") is True
