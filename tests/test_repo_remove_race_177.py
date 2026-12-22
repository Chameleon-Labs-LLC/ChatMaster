"""ops #177: two /repo remove requests for the same row at once.

The request that waited for the clone lock while the other removed the row
changes nothing: a keep request does not clear the deletion the other queued,
and neither request reports a checkout it did not touch.
"""
from __future__ import annotations

import asyncio

import pytest

import app.repo_knowledge as rk
from tests import test_repo_visibility_review as _review
from tests.test_repo_visibility_review import NAME, OWNER, URL, _insert_repo
from tests.test_repo_visibility_round38 import (
    _SignallingLock,
    _make_checkout,
    _pending,
    _release_and_drain,
)

auth_db = _review.auth_db
knowledge = _review.knowledge


@pytest.fixture
def held_lock(monkeypatch):
    lock = _SignallingLock()
    monkeypatch.setitem(rk._CLONE_LOCKS, f"{OWNER}/{NAME}".lower(), lock)
    return lock


async def _removed_while_waiting(auth_db, knowledge, lock, delete_clone):
    """Start a removal, let it read the row and wait for the clone lock,
    then do what a competing removal does under that lock: delete the row
    and queue its failed checkout deletion. Returns the waiting removal's
    result once the lock is free."""
    repo_id = await _insert_repo(auth_db, URL, OWNER, NAME)
    await lock.acquire()
    lock.attempted.clear()
    task = asyncio.create_task(
        knowledge.remove_repository(repo_id, delete_clone=delete_clone)
    )
    try:
        await asyncio.wait_for(lock.attempted.wait(), 5)
        await asyncio.sleep(0)
        assert not task.done()
        await knowledge.db.execute("DELETE FROM repo_index WHERE id = ?", (repo_id,))
        await knowledge.db.commit()
        assert await knowledge._add_pending_clone_deletion(OWNER, NAME)
    except BaseException:
        await _release_and_drain(lock, task)
        raise
    lock.release()
    return await asyncio.wait_for(task, 5)


async def test_keep_request_does_not_clear_the_queued_deletion(
    auth_db, knowledge, held_lock
):
    checkout = _make_checkout(knowledge)
    result = await _removed_while_waiting(auth_db, knowledge, held_lock, False)
    # "Unchanged (already removed)", not "Preserved on disk"
    assert result is None
    assert _pending(knowledge) == [(OWNER, NAME)]
    assert checkout.exists()
    # The queued retry still deletes it.
    assert (await knowledge.retry_pending_clone_deletions())["deleted"] == 1
    assert not checkout.exists()


async def test_delete_request_leaves_the_other_removal_s_checkout(
    auth_db, knowledge, held_lock
):
    checkout = _make_checkout(knowledge)
    result = await _removed_while_waiting(auth_db, knowledge, held_lock, True)
    assert result is None
    assert checkout.exists()
    assert _pending(knowledge) == [(OWNER, NAME)]


async def test_uncontended_removals_are_unchanged(auth_db, knowledge):
    repo_id = await _insert_repo(auth_db, URL, OWNER, NAME)
    _make_checkout(knowledge)
    assert await knowledge.remove_repository(repo_id, delete_clone=False) == (
        rk.CLONE_PRESERVED
    )
    repo_id = await _insert_repo(auth_db, URL, OWNER, NAME)
    assert await knowledge.remove_repository(repo_id) == rk.CLONE_DELETED
