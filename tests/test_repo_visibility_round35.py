"""PR #132 review round 35: unreadable commit-membership replies, waking the
heal after /repo index, the heal's stop status, rebuilding a cleared index,
and the access label of rows whose grants are blocked.

Covers:
- an HTTP 200 commit-membership reply without a valid ``sha`` string is a
  transient (retried) failure, so a refresh keeps the index; only a valid
  SHA for another commit is a definite mismatch
- /repo index wakes the visibility heal for a row it leaves unsettled: a
  waiting heal task re-checks at once, a finished one is started again, and
  a wake during a pass runs another pass
- a 429 from the anonymous commit proof stops the heal pass, and (round 36)
  the membership check is not sent after it
- a plain /repo index rebuilds an index a refresh cleared (public
  replacement, row left unverified on the old commit) instead of returning
  the empty index; an unverified row whose index was not cleared still
  returns without a clone
- the unverified labels do not recommend `/repo access` for a row whose
  grants are refused, and keep the rebuild instruction
"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import app.repo_knowledge as rk
from tests import test_repo_visibility_review as _review
from tests.test_repo_visibility_review import (
    NAME,
    OWNER,
    URL,
    _insert_repo,
    _row,
    _scripted,
)
from tests.test_repo_visibility_round34 import _index_transient, _session_returning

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


def _unresolved_meta():
    return {"private": True, "visibility_verified": True,
            rk.IDENTITY_UNRESOLVED_KEY: dict(TRANSIENT)}


# --- 1. an unreadable membership reply is retried, not a mismatch -----------


class TestUnreadableMembershipReply:
    @pytest.mark.parametrize("body", [
        {}, {"sha": None}, {"sha": 5}, {"sha": ""}, {"sha": "not-a-sha"}, [], None,
    ])
    async def test_missing_or_malformed_sha_is_transient(
            self, knowledge, server_token, monkeypatch, body):
        import aiohttp
        monkeypatch.setattr(aiohttp, "ClientSession", _session_returning(200, body))
        ok, failure = await rk.RepositoryKnowledge._commit_in_repository(
            knowledge, OWNER, NAME, 77, "deadbeef" * 5, None)
        assert ok is False
        assert failure["definite"] is False and failure["status"] == 200

    async def test_valid_other_sha_is_still_definite(self, knowledge, server_token, monkeypatch):
        import aiohttp
        monkeypatch.setattr(aiohttp, "ClientSession", _session_returning(200, {"sha": "a" * 40}))
        ok, failure = await rk.RepositoryKnowledge._commit_in_repository(
            knowledge, OWNER, NAME, 77, "deadbeef" * 5, None)
        assert ok is False and failure["definite"] is True

    async def test_refresh_keeps_the_index_on_an_empty_reply(
            self, auth_db, knowledge, server_token, monkeypatch):
        import aiohttp
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME,
                                     metadata_json=json.dumps(_unresolved_meta()))
        # A populated index, so a purge that runs only when files exist would
        # be caught (#132 review)
        symbol_id = await _review._seed_index(auth_db, repo_id)
        # The real membership check, answering HTTP 200 with {}
        del knowledge._commit_in_repository
        monkeypatch.setattr(aiohttp, "ClientSession", _session_returning(200, {}))
        knowledge._get_repo_json, _ = _scripted([({"private": True, "id": 77}, 200)])
        knowledge._purge_indexed_content_unlocked = AsyncMock(
            side_effect=AssertionError("the index must be kept"))
        updated, _status = await knowledge.refresh_visibility(
            await knowledge.get_repository_by_id(repo_id))
        assert "id" not in updated.metadata
        assert "visibility_reindex_needed" not in updated.metadata
        record = updated.metadata[rk.IDENTITY_UNRESOLVED_KEY]
        assert record["definite"] is False and record["status"] == 200
        assert await _review._index_counts(auth_db, repo_id) == (1, 1, 1, 2)
        assert await _review._symbol_exists(auth_db, symbol_id)


# --- 2. /repo index wakes the heal ------------------------------------------


class TestHealWake:
    async def test_wake_cuts_the_retry_wait_short(self):
        from app.discord_client import BBSBot

        wake = asyncio.Event()
        heal = AsyncMock(side_effect=[{"retry_later": 1}, {}])
        knowledge_ = SimpleNamespace(heal_unverified_visibility=heal)
        bot = SimpleNamespace(
            storage=SimpleNamespace(get_repo_knowledge=AsyncMock(return_value=knowledge_)),
            _repo_visibility_heal_wake=wake,
        )
        task = asyncio.create_task(BBSBot._heal_repo_visibility(
            bot, initial_delay=0, retry_delay=3600))
        try:
            for _ in range(500):
                if heal.await_count == 1:
                    break
                await asyncio.sleep(0.01)
            assert heal.await_count == 1 and not task.done()
            wake.set()  # /repo index left a row for the heal
            await asyncio.wait_for(task, 5)
            assert heal.await_count == 2
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    async def test_wake_during_a_pass_runs_another_pass(self):
        from app.discord_client import BBSBot

        wake = asyncio.Event()
        calls = []

        async def heal_pass():
            calls.append(1)
            if len(calls) == 1:
                wake.set()  # the row was written after this pass's scan
            return {}

        knowledge_ = SimpleNamespace(heal_unverified_visibility=heal_pass)
        bot = SimpleNamespace(
            storage=SimpleNamespace(get_repo_knowledge=AsyncMock(return_value=knowledge_)),
            _repo_visibility_heal_wake=wake,
        )
        await asyncio.wait_for(BBSBot._heal_repo_visibility(
            bot, initial_delay=0, retry_delay=3600), 5)
        assert len(calls) == 2

    async def test_wake_restarts_a_finished_heal(self):
        from app.discord_client import BBSBot

        ran = asyncio.Event()

        async def heal(initial_delay):
            ran.set()

        done = asyncio.get_running_loop().create_future()
        done.set_result(None)
        bot = SimpleNamespace(_repo_visibility_heal_wake=asyncio.Event(),
                              _repo_visibility_heal_task=done,
                              _heal_repo_visibility=heal)
        BBSBot._wake_repo_visibility_heal(bot)
        assert bot._repo_visibility_heal_wake.is_set()
        assert bot._repo_visibility_heal_task is not done
        await asyncio.wait_for(ran.wait(), 5)

    async def test_wake_leaves_a_running_heal_alone(self):
        from app.discord_client import BBSBot

        running = asyncio.create_task(asyncio.sleep(3600))
        try:
            bot = SimpleNamespace(
                _repo_visibility_heal_wake=asyncio.Event(),
                _repo_visibility_heal_task=running,
                _heal_repo_visibility=AsyncMock(side_effect=AssertionError("no new task")),
            )
            BBSBot._wake_repo_visibility_heal(bot)
            # No second heal was scheduled (checked before any new task
            # could run) (#132 review)
            bot._heal_repo_visibility.assert_not_called()
            assert bot._repo_visibility_heal_task is running
            assert bot._repo_visibility_heal_wake.is_set()
        finally:
            running.cancel()
            await asyncio.gather(running, return_exceptions=True)

    async def test_transient_index_failure_needs_the_heal(
            self, auth_db, knowledge, server_token, tmp_path):
        info = await _index_transient(knowledge, tmp_path)
        assert rk.needs_visibility_heal(info.metadata)
        assert not rk.needs_visibility_heal({"visibility_verified": True, "id": 77})


# --- 3. a 429 from the anonymous proof still stops the pass -----------------


class TestProofRateLimitStopsThePass:
    async def test_proof_429_stops_the_pass_without_a_membership_request(
            self, auth_db, knowledge, server_token):
        first = await _insert_repo(auth_db, URL, OWNER, NAME,
                                   metadata_json=json.dumps(_unresolved_meta()))
        second = await _insert_repo(auth_db, "https://github.com/o/b", "o", "b",
                                    metadata_json=json.dumps({"id": 5}))
        # Public now (token and anonymous lookups agree on id 77)...
        knowledge._get_repo_json, _ = _scripted([({"private": False, "id": 77}, 200)] * 2)
        # ...but the anonymous commit proof is rate-limited...
        knowledge._get_commit_json = AsyncMock(return_value=(None, 429))
        # ...so the membership check (same anonymous quota) is not sent
        # (round 36)
        knowledge._commit_in_repository = AsyncMock(
            side_effect=AssertionError("no membership request after a 429"))
        real_refresh = knowledge.refresh_visibility
        refreshed = []

        async def refresh(info, token=None):
            refreshed.append(info.id)
            return await real_refresh(info, token)

        knowledge.refresh_visibility = refresh
        summary = await knowledge.heal_unverified_visibility(delay_seconds=0)
        assert summary["stopped_on"] == 429
        assert refreshed == [first]  # the later row waits for the next pass
        assert second not in refreshed
        _, _, meta, _ = await _row(auth_db, first)
        # The identity stays deferred with the proof's 429, not definite
        assert meta[rk.IDENTITY_UNRESOLVED_KEY]["status"] == 429
        assert meta[rk.IDENTITY_UNRESOLVED_KEY]["definite"] is False
        assert meta["visibility_check_failed"]["status"] == 429
        assert "id" not in meta


# --- 4. plain /repo index rebuilds a cleared index --------------------------


class TestPlainIndexRebuildsClearedIndex:
    async def test_cleared_unverified_row_is_rebuilt(
            self, auth_db, knowledge, server_token, tmp_path):
        meta = {
            "private": True, "visibility_verified": False, "id": 9,
            "visibility_reindex_needed": True,
            "visibility_check_failed": rk.RepositoryKnowledge._failure_record(
                200, "GitHub repository id changed (renamed or replaced)", True),
        }
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME,
                                     metadata_json=json.dumps(meta))
        (tmp_path / ".git").mkdir()
        (tmp_path / "main.py").write_text("def helper():\n    return 1\n", encoding="utf-8")
        knowledge._clone_repository_unlocked = AsyncMock(return_value=tmp_path)
        new_sha = "cafef00d" + "0" * 32
        knowledge._get_commit_sha = AsyncMock(return_value=new_sha)
        # The refresh and the rebuild each look up (token + anonymous)
        knowledge._get_repo_json, _ = _scripted([({"private": False, "id": 9}, 200)] * 4)
        # The old commit is not in the replacement; the new clone's commit is
        knowledge._get_commit_json = AsyncMock(side_effect=[
            (None, 404), ({"sha": new_sha}, 200),
        ])
        info = await knowledge.index_repository(URL, guild_id="1")
        knowledge._clone_repository_unlocked.assert_awaited()
        assert info.id == repo_id
        assert info.is_private is False and info.access_level == "public"
        assert info.metadata["visibility_verified"] is True
        assert "visibility_reindex_needed" not in info.metadata
        assert info.file_count >= 1

    async def test_unverified_row_with_its_index_returns_without_a_clone(
            self, auth_db, knowledge, server_token):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME, metadata_json=json.dumps(
            {"private": True, "visibility_verified": False, "id": 9}))
        # A populated index: a plain index after a 503 must return it as it
        # is, not rebuild it (round 43 review).
        symbol_id = await _review._seed_index(auth_db, repo_id)
        knowledge._get_repo_json, _ = _scripted([(None, 503)])
        # The fixture's clone mocks raise if a clone is attempted
        info = await knowledge.index_repository(URL, guild_id="1")
        assert info.id == repo_id and info.metadata["visibility_verified"] is False
        assert info.file_count == 1 and info.symbol_count == 1
        assert await _review._symbol_exists(auth_db, symbol_id)
        async with auth_db.get_connection() as db:
            async with db.execute(
                "SELECT content FROM repo_docs WHERE repo_id = ?", (repo_id,)
            ) as cur:
                assert [r[0] for r in await cur.fetchall()] == ["private README"]

    async def test_pending_cleanup_returns_without_a_clone(
            self, auth_db, knowledge, server_token):
        meta = {"private": True, "visibility_verified": False, "id": 9,
                "visibility_reindex_needed": True, rk.IDENTITY_CLEANUP_PENDING_KEY: True}
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME, metadata_json=json.dumps(meta))
        knowledge._get_repo_json, _ = _scripted([(None, 503)])
        info = await knowledge.index_repository(URL, guild_id="1")
        assert info.id == repo_id
        assert info.metadata.get(rk.IDENTITY_CLEANUP_PENDING_KEY) is True


# --- 5. labels for rows whose grants are refused ----------------------------


class TestUnverifiedLabelGrantGuidance:
    COMMIT_FAILURE = {"definite": True, "reason": "indexed commit is not publicly reachable",
                      "status": 404}

    @pytest.mark.parametrize("extra", [
        {rk.IDENTITY_CLEANUP_PENDING_KEY: True, "id": 5},
        {},  # no confirmed id
    ])
    def test_commit_label_keeps_rebuild_without_grant_advice(self, extra):
        meta = {"visibility_verified": False,
                "visibility_check_failed": self.COMMIT_FAILURE, **extra}
        label = rk.repo_visibility_label(True, "private_filtered", meta)
        assert "/repo index rebuild:True" in label
        assert "users need `/repo access`" not in label
        assert "grants are refused" in label

    def test_unverified_label_without_grant_advice_when_blocked(self):
        meta = {"visibility_verified": False, rk.IDENTITY_CLEANUP_PENDING_KEY: True, "id": 5}
        label = rk.repo_visibility_label(True, "private_filtered", meta)
        assert "could not be verified" in label
        assert "users need `/repo access`" not in label
        assert "grants are refused" in label

    def test_grantable_rows_keep_the_grant_advice(self):
        commit = rk.repo_visibility_label(True, "private_filtered", {
            "visibility_verified": False, "id": 5,
            "visibility_check_failed": self.COMMIT_FAILURE})
        assert "/repo index rebuild:True" in commit
        assert "users need `/repo access`" in commit
        plain = rk.repo_visibility_label(True, "private_filtered",
                                         {"visibility_verified": False, "id": 5})
        assert "users need `/repo access`" in plain
