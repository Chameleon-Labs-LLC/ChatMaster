"""PR #132 review round 34: unresolved GitHub identity, the index fast-path
read, and the access label for rows that cannot be granted yet.

Covers:
- a private index whose commit membership check fails transiently stores no
  id but records the failure (IDENTITY_UNRESOLVED_KEY), so the heal picks
  it up; the heal's refresh re-runs the same check and, on success, records
  the id (an identity change since round 39: grants dropped; the proven
  index is kept since round 42); a transient failure again keeps the row
  without an id (grants refused) and schedules a retry; a definite failure
  takes the identity-change path (id recorded, index purged)
- a successful membership check stores the id with nothing to retry
- _commit_in_repository classifies its failures as transient or definite
- the /repo index fast path reads the row under the write lock, so it never
  returns an uncommitted refresh write
- the access label of a verified private row with no confirmed id, or a
  pending identity cleanup, tells users to ask for `/repo index` first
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
    _index_with,
    _insert_repo,
    _scripted,
)

# The shared fixtures, bound by assignment so pytest finds them here.
auth_db = _review.auth_db
knowledge = _review.knowledge
server_token = _review.server_token

TRANSIENT = {"at": "2026-12-08T00:00:00+00:00", "status": 503, "definite": False,
             "reason": "commit membership check returned HTTP 503"}


@pytest.fixture(autouse=True)
def _fresh_clone_lock(monkeypatch):
    """A fresh clone lock per test (see round 33)."""
    monkeypatch.setitem(rk._CLONE_LOCKS, f"{OWNER}/{NAME}".lower(), asyncio.Lock())


def _checkout(tmp_path):
    (tmp_path / ".git").mkdir(exist_ok=True)
    (tmp_path / "main.py").write_text("def helper():\n    return 1\n", encoding="utf-8")
    return tmp_path


async def _index_transient(knowledge, tmp_path):
    knowledge._commit_in_repository = AsyncMock(return_value=(False, dict(TRANSIENT)))
    info = await _index_with(knowledge, _checkout(tmp_path), {"private": True, "id": 77})
    knowledge._commit_in_repository.assert_awaited_once()
    return info


class TestUnresolvedIdentity:
    async def test_transient_commit_failure_records_it_and_blocks_grants(
            self, auth_db, knowledge, server_token, tmp_path):
        info = await _index_transient(knowledge, tmp_path)
        assert info.metadata["visibility_verified"] is True
        assert "id" not in info.metadata
        assert info.metadata[rk.IDENTITY_UNRESOLVED_KEY]["definite"] is False
        assert info.metadata[rk.IDENTITY_UNRESOLVED_KEY]["status"] == 503
        assert await auth_db.set_repo_access(info.id, "42", "full", granted_by="1") is False
        assert not rk.RepositoryKnowledge._heal_settled(info.metadata)

    async def test_heal_confirms_the_id_and_keeps_the_index(
            self, auth_db, knowledge, server_token, tmp_path):
        info = await _index_transient(knowledge, tmp_path)
        assert info.file_count >= 1

        async def helper_indexed():
            symbols = await knowledge.search_symbols(info.id, "helper")
            return any(sym.symbol_name == "helper" for sym in symbols)

        assert await helper_indexed()
        # A legacy grant (written before ids were checked): recording the
        # first id must revoke it, even though the index is kept (#132 review)
        async with auth_db.get_connection() as db:
            await db.execute(
                "INSERT INTO repo_access_control (repo_id, user_id, access_level) "
                "VALUES (?, '99', 'full')", (info.id,))
            await db.commit()
        # GitHub recovers: the heal re-runs the same commit check
        knowledge._get_repo_json, _ = _scripted([({"private": True, "id": 77}, 200)])
        knowledge._commit_in_repository = AsyncMock(return_value=(True, None))
        summary = await knowledge.heal_unverified_visibility(delay_seconds=0)
        async with auth_db.get_connection() as db:
            async with db.execute(
                "SELECT COUNT(*) FROM repo_access_control WHERE repo_id = ?", (info.id,)
            ) as cur:
                assert (await cur.fetchone())[0] == 0
        assert summary["checked"] == 1 and "retry_later" not in summary
        args = knowledge._commit_in_repository.await_args.args
        assert args[2:4] == (77, "deadbeef")
        healed = await knowledge.get_repository_by_id(info.id)
        assert healed.metadata["id"] == 77
        assert rk.IDENTITY_UNRESOLVED_KEY not in healed.metadata
        # Recording a first id is an identity change (grants dropped), but
        # the indexed commit is proven to be in that repository and the index
        # holds only that commit: it is kept (round 42 review).
        assert "visibility_reindex_needed" not in healed.metadata
        assert healed.file_count == info.file_count
        assert await helper_indexed()
        assert await auth_db.set_repo_access(info.id, "42", "full", granted_by="1",
                                             expected_github_id=77) is True
        # Settled: the next pass leaves it alone
        knowledge.refresh_visibility = AsyncMock(side_effect=AssertionError("settled"))
        assert (await knowledge.heal_unverified_visibility(delay_seconds=0))["checked"] == 0

    async def test_heal_transient_again_keeps_it_unresolved(
            self, auth_db, knowledge, server_token, tmp_path):
        info = await _index_transient(knowledge, tmp_path)
        knowledge._get_repo_json, _ = _scripted([({"private": True, "id": 77}, 200)])
        again = dict(TRANSIENT, status=502)
        knowledge._commit_in_repository = AsyncMock(return_value=(False, again))
        summary = await knowledge.heal_unverified_visibility(delay_seconds=0)
        assert summary["checked"] == 1 and summary["retry_later"] == 1
        row = await knowledge.get_repository_by_id(info.id)
        assert "id" not in row.metadata
        assert row.metadata[rk.IDENTITY_UNRESOLVED_KEY]["status"] == 502
        assert row.file_count == info.file_count
        assert await auth_db.set_repo_access(info.id, "42", "full", granted_by="1") is False

    async def test_heal_definite_failure_purges_and_records_the_id(
            self, auth_db, knowledge, server_token, tmp_path):
        info = await _index_transient(knowledge, tmp_path)

        async def stored(repo_id):
            # The stored rows themselves, not the counters: the files of
            # this row, and every `helper` symbol (direct, so a symbol row
            # orphaned from its file would still be seen) (#132 review).
            async with knowledge.db.execute(
                "SELECT COUNT(*) FROM repo_files WHERE repo_id = ?", (repo_id,)
            ) as cur:
                files = (await cur.fetchone())[0]
            async with knowledge.db.execute(
                "SELECT COUNT(*) FROM repo_symbols WHERE symbol_name = 'helper'"
            ) as cur:
                helpers = (await cur.fetchone())[0]
            return files, helpers

        files_before, helpers_before = await stored(info.id)
        assert files_before >= 1 and helpers_before >= 1
        assert any(sym.symbol_name == "helper"
                   for sym in await knowledge.search_symbols(info.id, "helper"))
        knowledge._get_repo_json, _ = _scripted([({"private": True, "id": 77}, 200)])
        definite = dict(TRANSIENT, status=404, definite=True)
        knowledge._commit_in_repository = AsyncMock(return_value=(False, definite))
        await knowledge.heal_unverified_visibility(delay_seconds=0)
        row = await knowledge.get_repository_by_id(info.id)
        assert row.metadata["id"] == 77
        assert rk.IDENTITY_UNRESOLVED_KEY not in row.metadata
        assert row.metadata["visibility_reindex_needed"] is True
        assert (row.file_count, row.symbol_count) == (0, 0)
        assert await stored(info.id) == (0, 0)

    async def test_recent_definite_unresolved_row_is_backed_off(self, auth_db, knowledge):
        meta = {"private": True, "visibility_verified": True,
                rk.IDENTITY_UNRESOLVED_KEY: rk.RepositoryKnowledge._failure_record(
                    404, "commit membership check returned HTTP 404")}
        await _insert_repo(auth_db, URL, OWNER, NAME, metadata_json=json.dumps(meta))
        knowledge.refresh_visibility = AsyncMock(side_effect=AssertionError("backed off"))
        summary = await knowledge.heal_unverified_visibility(delay_seconds=0)
        assert summary["skipped_recent"] == 1 and summary["checked"] == 0

    async def test_successful_check_schedules_no_retry(
            self, auth_db, knowledge, server_token, tmp_path):
        info = await _index_with(knowledge, _checkout(tmp_path), {"private": True, "id": 77})
        assert info.metadata["id"] == 77
        assert rk.IDENTITY_UNRESOLVED_KEY not in info.metadata
        assert rk.RepositoryKnowledge._heal_settled(info.metadata)

    async def test_reindex_that_proves_the_commit_clears_the_record(
            self, auth_db, knowledge, server_token, tmp_path):
        await _index_transient(knowledge, tmp_path)
        knowledge._commit_in_repository = AsyncMock(return_value=(True, None))
        info = await _index_with(knowledge, tmp_path, {"private": True, "id": 77})
        assert info.metadata["id"] == 77
        assert rk.IDENTITY_UNRESOLVED_KEY not in info.metadata


# --- the commit check's failure classification ----------------------------


def _session_returning(status=200, body=None, raise_exc=None, urls=None):
    """``urls``: when given, every requested URL is appended to it."""
    class _Resp:
        def __init__(self):
            self.status = status
            self.headers = {"X-RateLimit-Remaining": "100"}

        async def json(self):
            return body

        async def text(self):
            return ""

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

    class _Session:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        def get(self, *a, **k):
            if urls is not None:
                urls.append(a[0] if a else k.get("url"))
            if raise_exc is not None:
                raise raise_exc
            return _Resp()

    return _Session


class TestCommitCheckClassification:
    @pytest.mark.parametrize("status,body,exc,definite", [
        (503, None, None, False),
        (429, None, None, False),
        # 401/404 say nothing about the commit (a rejected token, or a
        # repository the credentials cannot see): inconclusive (round 51)
        (404, None, None, False),
        (401, None, None, False),
        # A 422 is definite only when it says the commit is missing (#132 review)
        (422, None, None, False),
        (422, {"message": "No commit found for SHA: deadbeef"}, None, True),
        (200, {"sha": "a" * 40}, None, True),
        (200, None, OSError("network down"), False),
    ])
    async def test_failure_records(self, knowledge, server_token, monkeypatch,
                                   status, body, exc, definite):
        import aiohttp
        monkeypatch.setattr(aiohttp, "ClientSession", _session_returning(status, body, exc))
        ok, failure = await rk.RepositoryKnowledge._commit_in_repository(
            knowledge, OWNER, NAME, 77, "deadbeef" * 5, None)
        assert ok is False
        assert failure["definite"] is definite
        assert failure["status"] == (0 if exc else status)

    async def test_success(self, knowledge, server_token, monkeypatch):
        import aiohttp
        urls: list = []
        monkeypatch.setattr(aiohttp, "ClientSession",
                            _session_returning(200, {"sha": "deadbeef" * 5}, urls=urls))
        assert await rk.RepositoryKnowledge._commit_in_repository(
            knowledge, OWNER, NAME, 77, "deadbeef" * 5, None) == (True, None)
        # The check asks by repository id 77, never by owner/name (round 42).
        assert urls == [f"https://api.github.com/repositories/77/commits/{'deadbeef' * 5}"]


# --- the index fast path reads committed rows only --------------------------


class TestFastPathReadsCommittedRow:
    async def test_fast_path_waits_for_a_pending_write(self, auth_db, knowledge, server_token):
        committed = {"private": True, "visibility_verified": True, "id": 5}
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME,
                                     metadata_json=json.dumps(committed))
        from tests.test_repo_visibility_round33 import _SignallingLock

        lock = _SignallingLock()
        knowledge._write_lock = lock
        task = None
        try:
            async with lock:
                # A visibility refresh's write, not committed yet
                await knowledge.db.execute(
                    "UPDATE repo_index SET metadata_json = ? WHERE id = ?",
                    (json.dumps({"private": True, "visibility_verified": True, "id": 9}),
                     repo_id))
                assert knowledge.db.in_transaction
                task = asyncio.create_task(knowledge.index_repository(URL, guild_id="1"))
                # Rolled back only once the fast path has tried the held
                # write lock (#132 review).
                await asyncio.wait_for(lock.contended.wait(), 5)
                assert not task.done(), "the fast-path read must wait for the write lock"
                await knowledge.db.rollback()  # the refresh was cancelled
            info = await asyncio.wait_for(task, 5)
            assert info.id == repo_id and info.metadata["id"] == 5
            assert not knowledge._write_lock.locked()
        finally:
            if task is not None and not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            if knowledge.db.in_transaction:
                await knowledge.db.rollback()


# --- the access label ----------------------------------------------------------


class TestAccessLabel:
    @pytest.mark.parametrize("meta", [
        {"visibility_verified": True},
        {"visibility_verified": True, "id": "77"},
        {"visibility_verified": True, "id": 77, rk.IDENTITY_CLEANUP_PENDING_KEY: True},
    ])
    def test_unconfirmed_identity_asks_for_an_index_first(self, meta):
        label = rk.repo_visibility_label(True, "private_filtered", meta, f"{OWNER}/{NAME}")
        assert f"/repo index {OWNER}/{NAME}" in label and "moderator" in label
        assert "Users need `/repo access`" not in label
        placeholder = rk.repo_visibility_label(True, "private_filtered", meta)
        assert "/repo index owner/name" in placeholder

    def test_confirmed_identity_keeps_the_grant_guidance(self):
        label = rk.repo_visibility_label(
            True, "private_full", {"visibility_verified": True, "id": 77})
        assert label == "🔒 Private (private_full). Users need `/repo access`."
