"""PR #132 review round 42.

Covers:
- the anonymous public-content proof asks for the indexed commit by the
  repository's numeric id, never by owner/name, so a rename or transfer
  between the lookup and the commit request cannot bind the commit to
  another repository; a lookup without a valid id proves nothing
- /repo remove wakes the heal when a failed checkout deletion was queued
- an unreadable pending-deletion ledger is not treated as empty: a new
  failure is reported as not queued, the ledger is kept, and the heal
  reports it pending so it is read again
- cache expiry rechecks and deletes under the entry's lock, so an entry
  rewritten after the scan is kept
- a repeated leading '/' in file_pattern is refused
- the checkout's branch keeps trailing non-line-ending whitespace
- the public probe treats a non-positive id as inconclusive
- identity refusals give rebuild advice for the row's scope
- a rate-limited README or tree is not cached as the overview
"""
from __future__ import annotations

import asyncio
import json
import os
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List
from unittest.mock import AsyncMock, MagicMock

import pytest

import app.repo_knowledge as rk
import app.tools as tools_mod
from app.repo_cache import RepoCacheManager
from app.repo_knowledge import RepositoryKnowledge
from app.repo_search import validate_file_pattern
from app.tools import ToolExecutionError
from tests import test_repo_visibility_review as _review
from tests.test_repo_round35_tools import _authorize_as, _patch_session, _Resp, _row
from tests.test_repo_round37_tools import HEAD_SHA, INDEXED_ID, _git, _mgr
from tests.test_repo_round37_tools import NAME as R_NAME
from tests.test_repo_round37_tools import OWNER as R_OWNER
from tests.test_repo_visibility_review import NAME, OWNER, URL, _fake_session_cls, _insert_repo
from tests.test_repo_visibility_round36 import _field, _interaction, _repo_commands
from tests.test_repo_visibility_round38 import _failing_rmtree, _make_checkout

auth_db = _review.auth_db
knowledge = _review.knowledge

SHA = "ab" * 20


@pytest.fixture(autouse=True)
def _fresh_clone_lock(monkeypatch):
    monkeypatch.setitem(rk._CLONE_LOCKS, f"{OWNER}/{NAME}".lower(), asyncio.Lock())


# ------------------------------- 4864371672: commit proof bound to the id


class TestCommitProofIsBoundToTheId:
    async def test_recorded_id_is_the_one_asked(self, knowledge):
        knowledge._get_commit_json = AsyncMock(return_value=({"sha": SHA}, 200))
        proven, *_ = await knowledge._prove_public_content(OWNER, NAME, SHA, 77, 77)
        assert proven is True
        knowledge._get_commit_json.assert_awaited_once_with(OWNER, NAME, SHA, 77)

    async def test_row_without_an_id_is_bound_to_the_looked_up_id(self, knowledge):
        knowledge._get_commit_json = AsyncMock(return_value=({"sha": SHA}, 200))
        proven, *_ = await knowledge._prove_public_content(OWNER, NAME, SHA, None, 88)
        assert proven is True
        knowledge._get_commit_json.assert_awaited_once_with(OWNER, NAME, SHA, 88)

    @pytest.mark.parametrize("lookup_id", [None, 0, -4, True, "77", 77.0])
    async def test_no_valid_id_proves_nothing(self, knowledge, lookup_id):
        knowledge._get_commit_json = AsyncMock(side_effect=AssertionError("name-only check"))
        proven, status, reason, definite = await knowledge._prove_public_content(
            OWNER, NAME, SHA, None, lookup_id)
        assert proven is False and status == 200 and definite is False
        assert "no repository id" in reason

    async def test_changed_id_is_refused_before_any_request(self, knowledge):
        knowledge._get_commit_json = AsyncMock(side_effect=AssertionError("requested"))
        proven, _, reason, definite = await knowledge._prove_public_content(
            OWNER, NAME, SHA, 77, 78)
        assert proven is False and definite is True and "id changed" in reason

    async def test_commit_served_by_name_only_is_not_proof(self, knowledge, monkeypatch):
        """The rename race: the name now serves the commit (another public
        repository took it), the recorded repository does not. Only the
        by-id answer counts."""
        import aiohttp

        calls: List[Any] = []
        routes = [(f"/repos/{OWNER}/{NAME}/commits/{SHA}", _review._Resp(200, {"sha": SHA}))]
        monkeypatch.setattr(aiohttp, "ClientSession", _fake_session_cls(routes, calls))
        # The real request (the fixture stubs it).
        knowledge._get_commit_json = RepositoryKnowledge._get_commit_json.__get__(knowledge)
        proven, status, _, _ = await knowledge._prove_public_content(OWNER, NAME, SHA, 77, 77)
        assert proven is False and status == 404
        assert [url for url, _ in calls] == [
            f"https://api.github.com/repositories/77/commits/{SHA}"]
        assert "Authorization" not in calls[0][1]

    async def test_invalid_id_makes_no_request(self, knowledge, monkeypatch):
        import aiohttp

        calls: List[Any] = []
        monkeypatch.setattr(aiohttp, "ClientSession", _fake_session_cls([], calls))
        for bad in (None, 0, True):
            assert await RepositoryKnowledge._get_commit_json(
                knowledge, OWNER, NAME, SHA, bad) == (None, 0)
        assert calls == []


# ------------------------------- 4864371641: a queued deletion wakes the heal


class TestRemoveWakesTheHeal:
    @pytest.mark.parametrize("outcome, wakes", [
        (rk.CLONE_FAILED, True),
        (rk.CLONE_DELETED, False),
        (rk.CLONE_FAILED_UNQUEUED, False),
    ])
    async def test_queued_failure_wakes_the_heal(self, outcome, wakes):
        bot, commands = await _repo_commands()
        bot.storage = SimpleNamespace(
            get_repository_by_url=AsyncMock(return_value={
                "id": 3, "repo_owner": OWNER, "repo_name": NAME}),
            get_repo_knowledge=AsyncMock(return_value=SimpleNamespace(
                remove_repository=AsyncMock(return_value=outcome))),
        )
        bot._wake_repo_visibility_heal = MagicMock()
        interaction = _interaction()
        await commands["remove"].callback(interaction, repo_url=f"{OWNER}/{NAME}",
                                          delete_clone=True)
        assert bot._wake_repo_visibility_heal.called is wakes
        status = _field(interaction.followup.send.await_args.kwargs["embed"], "Clone Status")
        assert ("retry is queued" in status) is wakes


# ------------------------------- 4864371694: unreadable ledger is not empty


def _ledger(knowledge):
    return knowledge.clone_dir / rk.PENDING_CLONE_DELETIONS_FILE


class TestUnreadableLedger:
    @pytest.mark.parametrize("content", ["{not json", '{"owner": "o"}'])
    async def test_new_failure_is_not_queued_and_the_ledger_is_kept(
            self, auth_db, knowledge, monkeypatch, content):
        knowledge.clone_dir.mkdir(parents=True, exist_ok=True)
        _ledger(knowledge).write_text(content, encoding="utf-8")
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME)
        checkout = _make_checkout(knowledge)
        _failing_rmtree(monkeypatch, 5)
        assert await knowledge.remove_repository(repo_id) == rk.CLONE_FAILED_UNQUEUED
        assert checkout.exists()
        assert _ledger(knowledge).read_text(encoding="utf-8") == content

    async def test_heal_reports_it_pending(self, knowledge):
        knowledge.clone_dir.mkdir(parents=True, exist_ok=True)
        _ledger(knowledge).write_text("{not json", encoding="utf-8")
        result = await knowledge.retry_pending_clone_deletions()
        assert result["pending"] == 1
        assert _ledger(knowledge).read_text(encoding="utf-8") == "{not json"

    async def test_absent_ledger_is_empty(self, knowledge):
        assert knowledge._read_pending_clone_deletions() == []
        assert (await knowledge.retry_pending_clone_deletions())["pending"] == 0


# ------------------------------- 4864371664: expiry vs. a concurrent write


class TestExpiryUnderTheEntryLock:
    async def test_entry_rewritten_after_the_scan_is_kept(self, tmp_path):
        cache = RepoCacheManager(cache_dir=str(tmp_path / "c"))
        await cache.set_overview(OWNER, NAME, {"formatted_output": "old"})
        (entry,) = list((cache.cache_dir / "overview").glob("*"))
        old = time.time() - 7200
        os.utime(entry, (old, old))
        lock = cache._get_lock(entry)
        await lock.acquire()
        # Signals the cleanup's attempt to take the entry lock: polling for a
        # waiter could pass with no waiter at all when the scan is slow
        # (round 43 review).
        attempted = asyncio.Event()
        real_acquire = lock.acquire

        async def acquire():
            attempted.set()
            return await real_acquire()

        lock.acquire = acquire
        task = asyncio.create_task(cache.cleanup_expired(ttl_seconds=3600))
        try:
            # The scan found the expired entry; the deletion waits for the
            # lock the writer holds.
            try:
                await asyncio.wait_for(attempted.wait(), 5)
            except asyncio.TimeoutError:
                pytest.fail("the expiry deletion never tried to take the entry lock")
            await asyncio.sleep(0)
            assert not task.done(), "the expiry deletion did not wait for the entry lock"
            # The writer refreshes the entry while holding the lock.
            entry.write_text(json.dumps({"formatted_output": "new"}), encoding="utf-8")
        finally:
            lock.release()
            await asyncio.wait_for(task, 5)
        assert entry.exists()
        assert json.loads(entry.read_text(encoding="utf-8"))["formatted_output"] == "new"

    async def test_write_between_recheck_and_unlink_is_kept(self, tmp_path, monkeypatch):
        # A writer that arrives after the cleanup's expiry recheck but before
        # its unlink waits for the entry lock, so the unlink cannot remove
        # the replacement. A cleanup that released the lock between the two
        # would delete the new entry (#132 review).
        import threading

        cache = RepoCacheManager(cache_dir=str(tmp_path / "c"))
        await cache.set_overview(OWNER, NAME, {"formatted_output": "old"})
        (entry,) = list((cache.cache_dir / "overview").glob("*"))
        old = time.time() - 7200
        os.utime(entry, (old, old))
        rechecked, written = threading.Event(), threading.Event()
        attempted = threading.Event()
        writer_has_lock = threading.Event()
        calls = []
        held_at_attempt = []
        real_state = cache._expiry_state
        # A strong reference, so the cleanup and the writer share this lock
        # (the registry holds locks weakly).
        lock = cache._get_lock(entry)
        real_acquire = lock.acquire

        async def acquire():
            if rechecked.is_set():
                # The writer's attempt (the cleanup took the lock before its
                # recheck): record whether the cleanup still holds it.
                held_at_attempt.append(lock.locked())
                attempted.set()
                result = await real_acquire()
                writer_has_lock.set()
                return result
            return await real_acquire()

        lock.acquire = acquire

        # The state at the unlink itself (ops #145): the entry lock is held,
        # and not by the writer. A cleanup that let go of the lock between
        # its recheck and the unlink fails here even when the unlink happens
        # to run before the write.
        at_unlink = []
        real_unlink = Path.unlink

        def unlink(path, *args, **kwargs):
            if path == entry:
                at_unlink.append((lock.locked(), writer_has_lock.is_set()))
            return real_unlink(path, *args, **kwargs)

        monkeypatch.setattr(Path, "unlink", unlink)

        def state(cache_file, ttl=None):
            result = real_state(cache_file, ttl)
            calls.append(result)
            if len(calls) == 2:  # the recheck (the first call is the scan)
                rechecked.set()
                # A signal, not a timed wait (#132 review): the unlink goes
                # on only once the writer has tried to take the entry lock.
                # (The bound only keeps a broken test from hanging.)
                assert attempted.wait(5), "the writer never tried to take the entry lock"
                if not held_at_attempt[0]:
                    # Unlocked: let the write finish first, so the unlink
                    # removes the replacement and the test fails below.
                    written.wait(5)
            return result

        cache._expiry_state = state

        async def writer():
            assert await asyncio.to_thread(rechecked.wait, 5)
            await cache.set_overview(OWNER, NAME, {"formatted_output": "new"})
            written.set()

        write = asyncio.create_task(writer())
        try:
            await asyncio.wait_for(cache.cleanup_expired(ttl_seconds=3600), 10)
        finally:
            rechecked.set()
            attempted.set()
            await asyncio.wait_for(write, 10)
        # The write waited for the unlink: the cleanup held the entry lock
        assert held_at_attempt[:1] == [True]
        assert at_unlink == [(True, False)]
        assert entry.exists()
        assert '"new"' in entry.read_text(encoding="utf-8")

    async def test_entry_still_expired_is_deleted(self, tmp_path):
        cache = RepoCacheManager(cache_dir=str(tmp_path / "c"))
        await cache.set_overview(OWNER, NAME, {"formatted_output": "old"})
        (entry,) = list((cache.cache_dir / "overview").glob("*"))
        old = time.time() - 7200
        os.utime(entry, (old, old))
        await cache.cleanup_expired(ttl_seconds=3600)
        assert not entry.exists()


# ------------------------------- 4864371704: repeated leading '/'


class TestRepeatedLeadingSlash:
    @pytest.mark.parametrize("pattern", ["//src/*.py", "///a.py", "//*"])
    def test_refused(self, pattern):
        with pytest.raises(ValueError, match="repeated leading '/'"):
            validate_file_pattern(pattern)

    @pytest.mark.parametrize("pattern", ["/src/*.py", "src/*.py", "*.py"])
    def test_single_or_no_leading_slash_is_accepted(self, pattern):
        validate_file_pattern(pattern)


# ------------------------------- 4864371712: branch keeps its whitespace


class TestBranchNameWhitespace:
    @pytest.mark.parametrize("out, branch", [
        ("refs/heads/main \n", "main%C2%A0"),
        ("refs/heads/main\r\n", "main"),
        ("refs/heads/release/v1\n", "release/v1"),
    ])
    async def test_only_the_line_ending_is_removed(self, tmp_path, monkeypatch, out, branch):
        monkeypatch.setattr(rk, "_run_git", _git(out, []))
        url = f"https://api.github.com/repositories/{INDEXED_ID}/git/ref/heads/{branch}"
        calls = _patch_session(monkeypatch, {url: _Resp(200, {"object": {"sha": HEAD_SHA}})})
        await _mgr(tmp_path)._check_clone_branch_head(tmp_path, R_OWNER, R_NAME, INDEXED_ID)
        assert calls == [url]


# ------------------------------- 4864371722: non-positive id is inconclusive


@pytest.mark.public_probe
class TestProbeNeedsAPositiveId:
    @pytest.mark.parametrize("found", [0, -1, True])
    async def test_inconclusive_without_demotion(self, monkeypatch, found):
        denied: List[Any] = []

        async def deny(repo_info, owner, repo):
            denied.append(repo_info)
            raise ToolExecutionError("demoted")

        monkeypatch.setattr(tools_mod, "_deny_stale_public", deny)
        _patch_session(monkeypatch, {"https://api.github.com/repositories/77": _Resp(
            200, {"id": found, "private": False})})
        with pytest.raises(ToolExecutionError, match="Could not confirm"):
            await tools_mod._confirm_still_public(_row(meta={"id": 77}), R_OWNER, R_NAME)
        assert denied == []

    async def test_other_positive_id_still_demotes(self, monkeypatch):
        async def deny(repo_info, owner, repo):
            raise ToolExecutionError("demoted")

        monkeypatch.setattr(tools_mod, "_deny_stale_public", deny)
        _patch_session(monkeypatch, {"https://api.github.com/repositories/77": _Resp(
            200, {"id": 78, "private": False})})
        with pytest.raises(ToolExecutionError, match="demoted"):
            await tools_mod._confirm_still_public(_row(meta={"id": 77}), R_OWNER, R_NAME)


# ------------------------------- 4864371734 / 4864371749: scoped advice


def _restricted(**extra) -> Dict[str, Any]:
    row = _row(meta={"id": 5, "visibility_verified": True, "private": True}, **extra)
    row.update(is_private=1, access_level="private_filtered", github_id=5)
    return row


class TestScopedIdentityAdvice:
    @pytest.mark.parametrize("extra, who, where", [
        ({}, "A moderator", "in the server that indexed it"),
        ({"guild_id": None}, "A bot administrator", "direct message"),
    ])
    def test_bound_repo_mismatch_names_the_scope(self, extra, who, where):
        with pytest.raises(ToolExecutionError) as e:
            tools_mod._check_bound_repo(_restricted(**extra), {"id": 6}, R_OWNER, R_NAME)
        assert who in str(e.value) and where in str(e.value)
        assert "rebuild:True" in str(e.value)

    @pytest.mark.parametrize("extra, who, where", [
        ({"guild_id": "1"}, "A moderator", "in the server that indexed it"),
        ({"guild_id": None}, "A bot administrator", "direct message"),
    ])
    async def test_unbound_restricted_row_names_the_scope(self, monkeypatch, extra, who,
                                                          where):
        import app.storage as storage_mod

        row = _row(meta={"visibility_verified": False}, **extra)
        row.update(is_private=1, access_level="private_filtered")

        class _Storage:
            def __init__(self, *a, **k):
                pass

            async def get_repository_by_url(self, url, guild_id=None):
                # The server has no row of its own: the global one is used.
                if row["guild_id"] is None and guild_id is not None:
                    return None
                return dict(row)

            async def close_all_connections(self, checkpoint=True):
                pass

        monkeypatch.setattr(storage_mod, "Storage", _Storage)
        monkeypatch.setattr(tools_mod, "_resolve_db_path", lambda: "unused.db")
        with pytest.raises(ToolExecutionError) as e:
            await tools_mod.authorize_indexed_repo(
                f"{R_OWNER}/{R_NAME}", guild_id="1", user_id="42")
        text = str(e.value)
        assert "no confirmed GitHub repository id" in text
        assert who in text and where in text and "rebuild:True" in text
        # No grant can help before the id is confirmed.
        assert "/repo access" not in text


# ------------------------------- 4864371759: rate-limited overview parts


class TestRateLimitedOverviewIsNotCached:
    # The same nonempty tree for every README case, so the README status is
    # the only input that varies (#132 review); the 503 tree case is apart.
    @pytest.mark.parametrize("readme, tree, cached", [
        (_Resp(429), _Resp(200, {"tree": [{"type": "blob", "path": "a.py"}]}), False),
        (_Resp(403), _Resp(200, {"tree": [{"type": "blob", "path": "a.py"}]}), False),
        (_Resp(401), _Resp(200, {"tree": [{"type": "blob", "path": "a.py"}]}), False),
        (_Resp(404), _Resp(503), False),
        (_Resp(404), _Resp(200, {"tree": [{"type": "blob", "path": "a.py"}]}), True),
    ])
    async def test_partial_overview_is_returned_but_not_cached(
            self, tmp_path, monkeypatch, readme, tree, cached):
        cache = RepoCacheManager(cache_dir=str(tmp_path / "c"))
        monkeypatch.setattr(tools_mod, "get_cache_manager", lambda: cache)
        monkeypatch.delenv("GITHUB_TOKEN", raising=False)
        row = _row(meta={"id": 77})
        _authorize_as(monkeypatch, row)
        base = "https://api.github.com/repositories/77"
        _patch_session(monkeypatch, {
            base: _Resp(200, {"id": 77, "private": False, "description": "live"}),
            f"{base}/readme": readme,
            f"{base}/git/trees/HEAD?recursive=1": tree,
        })
        out = await tools_mod.fetch_github_info(f"{R_OWNER}/{R_NAME}")
        assert "live" in out
        entry = await cache.get_overview(R_OWNER, R_NAME, binding=tools_mod._cache_binding(row))
        assert (entry is not None) is cached
