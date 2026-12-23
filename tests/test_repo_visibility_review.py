"""Review-council follow-ups for issue #128 (public repos stored as private).

Covers:
- fail-closed parsing: a tokenless 200 must say "private": false exactly;
  null / missing / non-dict bodies never verify; no anonymous retry after a
  failed request (status 0); a cached entry with a non-bool "private" is
  ignored
- the shared-connection write lock: a visibility refresh never commits an
  /repo index transaction half-way, and a failed index write is rolled back
- stale reads: the heal pass re-reads each row after its pause, and a
  refresh re-reads the row before writing (no revert of a concurrent verify,
  no private_full downgrade); last_updated is left alone
- back-off for rows that cannot be verified (404), but not for 403/429
- corrupt metadata_json (bad JSON, null, list) never crashes heal or index
- clone/pull and the GitHub API tools retry without a stale token
- index_repository/check_access/log_access work on a plain aiosqlite
  connection (no ``.path``) and leak no Storage connections
- BBSBot.close waits for the cancelled heal task before closing storage
"""
from __future__ import annotations

import asyncio
import base64
import json
import os
import sqlite3
import sys
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import aiosqlite
import pytest

import app.repo_knowledge as rk
from app.repo_knowledge import RepositoryKnowledge
from app.storage import Storage
from app.time_utils import utcnow

OWNER, NAME = "SensoriumEmbedded", "TeensyROM"
URL = f"https://github.com/{OWNER}/{NAME}"
TOKEN = "ghp_reviewtoken456"


async def _insert_repo(storage, repo_url, owner, name, guild_id="1", is_private=True,
                       access_level="private_filtered", metadata_json="{}",
                       last_updated=None) -> int:
    async with storage.get_connection() as db:
        cur = await db.execute(
            """
            INSERT INTO repo_index (
                guild_id, repo_url, repo_owner, repo_name, commit_sha,
                indexed_at, last_updated, is_private, access_level, metadata_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (guild_id, repo_url, owner, name, "deadbeef", utcnow().isoformat(),
             last_updated, int(is_private), access_level, metadata_json),
        )
        await db.commit()
        return cur.lastrowid


async def _row(storage, repo_id):
    async with storage.get_connection() as db:
        async with db.execute(
            "SELECT is_private, access_level, metadata_json, last_updated FROM repo_index WHERE id = ?",
            (repo_id,),
        ) as cur:
            r = await cur.fetchone()
    return r[0], r[1], json.loads(r[2]) if r[2] else {}, r[3]


async def _set_row(storage, repo_id, is_private, level, meta):
    async with storage.get_connection() as db:
        await db.execute(
            "UPDATE repo_index SET is_private = ?, access_level = ?, metadata_json = ? WHERE id = ?",
            (int(is_private), level, json.dumps(meta), repo_id),
        )
        await db.commit()


@pytest.fixture
async def auth_db(tmp_path, monkeypatch):
    db_path = str(tmp_path / "review.sqlite3")
    monkeypatch.setenv("DB_PATH", db_path)
    storage = Storage(db_path)
    # A failed init still closes the pooled connection it opened.
    try:
        await storage.init()
        yield storage
    finally:
        await storage.close_all_connections()


@pytest.fixture
async def knowledge(auth_db, tmp_path):
    # A plain connection, as Storage.get_repo_knowledge() builds it: no .path.
    # The context manager closes it after a failed setup as well.
    async with aiosqlite.connect(auth_db.db_path) as db:
        assert not hasattr(db, "path")
        cache = MagicMock()
        cache.get_metadata = AsyncMock(return_value=None)
        cache.set_metadata = AsyncMock()
        cache.invalidate_repo = AsyncMock()
        k = RepositoryKnowledge(db=db, cache_manager=cache, clone_dir=str(tmp_path / "clones"))
        k._clone_repository = AsyncMock(side_effect=AssertionError("must not clone"))
        k._clone_repository_unlocked = AsyncMock(side_effect=AssertionError("must not clone"))
        # The indexed commit ("deadbeef") is publicly reachable unless a test says otherwise
        k._get_commit_json = AsyncMock(return_value=({"sha": "deadbeef" + "0" * 32}, 200))
        # ...and is in the repository with the looked-up id
        k._commit_in_repository = AsyncMock(return_value=(True, None))
        # Test checkouts are plain directories, not git work trees
        k._reset_worktree = AsyncMock()
        yield k


@pytest.fixture
def no_token(monkeypatch):
    import app.github_issues as gi
    monkeypatch.setattr(gi, "resolve_github_token", lambda repo: None)


@pytest.fixture
def server_token(monkeypatch):
    import app.github_issues as gi
    monkeypatch.setattr(gi, "resolve_github_token", lambda repo: "tok")


def _scripted(responses, on_call=None):
    calls = []
    queue = list(responses)

    async def fake(owner, repo, headers):
        calls.append(dict(headers))
        if on_call:
            await on_call(len(calls))
        return queue.pop(0)

    return fake, calls


# ===================================================================
# Fail-closed metadata parsing (F4)
# ===================================================================


class TestFailClosedParsing:
    @pytest.mark.parametrize("body", [{"private": True}, {}, {"private": None}, {"private": "false"}, []])
    async def test_tokenless_200_without_explicit_false_is_unverified(self, knowledge, no_token, body):
        fake, calls = _scripted([(body, 200)])
        knowledge._get_repo_json = fake
        meta, status = await knowledge._fetch_repo_metadata_with_status(OWNER, NAME)
        assert meta["private"] is True
        assert meta["visibility_verified"] is False
        assert len(calls) == 1
        knowledge.cache.set_metadata.assert_not_awaited()

    async def test_tokenless_explicit_false_is_public(self, knowledge, no_token):
        # Tokenless "public" also needs a valid numeric GitHub id (#132 review)
        fake, _ = _scripted([({"private": False, "id": 5}, 200)])
        knowledge._get_repo_json = fake
        meta, _ = await knowledge._fetch_repo_metadata_with_status(OWNER, NAME)
        assert meta["private"] is False and meta["visibility_verified"] is True
        assert meta["id"] == 5

    @pytest.mark.parametrize("body", [{"private": None}, {}, ["not", "a", "dict"], {"private": 0}])
    async def test_authenticated_non_bool_private_never_verifies_or_falls_back(
        self, knowledge, body
    ):
        # A malformed token answer is not rescued by an anonymous lookup any
        # more: no second call, the token's own status (200), unverified.
        fake, calls = _scripted([(body, 200)])
        knowledge._get_repo_json = fake
        meta, status = await knowledge._fetch_repo_metadata_with_status(OWNER, NAME, "tok")
        assert meta["private"] is True
        assert meta["visibility_verified"] is False
        assert status == 200
        assert len(calls) == 1
        assert calls[0]["Authorization"] == "token tok"

    async def test_authenticated_garbage_is_not_rescued_by_anonymous_public(self, knowledge):
        # Token says "private": None (no ids anywhere); a would-be anonymous
        # "public" answer must never be asked for, let alone trusted.
        fake, calls = _scripted([({"private": None}, 200), ({"private": False}, 200)])
        knowledge._get_repo_json = fake
        meta, status = await knowledge._fetch_repo_metadata_with_status(OWNER, NAME, "tok")
        assert meta["private"] is True and meta["visibility_verified"] is False
        assert status == 200
        assert len(calls) == 1
        knowledge.cache.set_metadata.assert_not_awaited()

    async def test_token_and_anonymous_public_with_same_id_is_public(self, knowledge):
        fake, calls = _scripted([
            ({"private": False, "id": 5}, 200),
            ({"private": False, "id": 5}, 200),
        ])
        knowledge._get_repo_json = fake
        meta, status = await knowledge._fetch_repo_metadata_with_status(OWNER, NAME, "tok")
        assert meta["private"] is False and meta["visibility_verified"] is True
        assert meta["id"] == 5 and status == 200
        assert len(calls) == 2
        assert calls[0]["Authorization"] == "token tok"
        assert "Authorization" not in calls[1]

    async def test_no_anonymous_retry_after_failed_request(self, knowledge):
        fake, calls = _scripted([(None, 0)])
        knowledge._get_repo_json = fake
        meta, status = await knowledge._fetch_repo_metadata_with_status(OWNER, NAME, "tok")
        assert status == 0 and len(calls) == 1
        assert meta["visibility_verified"] is False

    async def test_cached_entry_with_non_bool_private_is_ignored(self, knowledge, no_token):
        knowledge.cache.get_metadata = AsyncMock(
            return_value={"private": None, "visibility_verified": True}
        )
        fake, calls = _scripted([(None, 404)])
        knowledge._get_repo_json = fake
        meta, _ = await knowledge._fetch_repo_metadata_with_status(OWNER, NAME)
        assert len(calls) == 1
        assert meta["private"] is True and meta["visibility_verified"] is False


# ===================================================================
# Shared connection: write lock and rollback (F1)
# ===================================================================


class TestSharedConnectionWrites:
    async def test_refresh_waits_for_index_transaction_and_never_commits_it(
        self, auth_db, knowledge, server_token
    ):
        indexing = await _insert_repo(auth_db, "https://github.com/o/idx", "o", "idx")
        # A verified private row re-confirmed with the same id: no promotion
        # cleanup and no committed-state check, so the only lock request is
        # the visibility write itself (#132 review).
        other = await _insert_repo(auth_db, URL, OWNER, NAME, metadata_json=json.dumps(
            {"id": 7, "private": True, "visibility_verified": True}))
        inserted = asyncio.Event()
        release = asyncio.Event()

        async def slow_failing_index(repo_id, clone_path, mode):
            await knowledge.db.execute(
                "INSERT INTO repo_files (repo_id, file_path, file_type) VALUES (?, ?, ?)",
                (repo_id, "half.py", "code"),
            )
            inserted.set()
            await release.wait()
            raise RuntimeError("indexing failed mid-way")

        knowledge._index_files_and_symbols_unlocked = slow_failing_index

        # The refresh is paused in its GitHub lookup, after its snapshot read
        # (which also takes the write lock), so the lock request signalled
        # below is its visibility write (#132 review).
        lookup_started = asyncio.Event()
        lookup_release = asyncio.Event()

        async def pause_lookup(_n):
            lookup_started.set()
            await lookup_release.wait()

        fake, _ = _scripted([({"private": True, "id": 7}, 200)], on_call=pause_lookup)
        knowledge._get_repo_json = fake

        index_task = None
        refresh_task = None
        try:
            info = await knowledge.get_repository_by_id(other)
            refresh_task = asyncio.create_task(knowledge.refresh_visibility(info))
            await _wait_started(lookup_started, refresh_task, release=lookup_release)

            # Signal the moment the refresh asks for the write lock again,
            # instead of yielding a fixed number of times.
            refresh_wants_lock = asyncio.Event()
            real_lock = knowledge._write_lock

            class _SignallingLock:
                def locked(self):
                    return real_lock.locked()

                async def acquire(self):
                    if asyncio.current_task() is refresh_task:
                        refresh_wants_lock.set()
                    return await real_lock.acquire()

                def release(self):
                    real_lock.release()

                async def __aenter__(self):
                    await self.acquire()

                async def __aexit__(self, *exc):
                    self.release()
                    return False

            knowledge._write_lock = _SignallingLock()
            index_task = asyncio.create_task(
                knowledge._index_files_and_symbols(indexing, None, "full")
            )
            # Inside the cleanup scope: if the insert never happens, the index
            # writer is still released and drained (#132 review).
            await _wait_started(inserted, index_task, release=release)
            lookup_release.set()
            waiter = asyncio.create_task(refresh_wants_lock.wait())
            await asyncio.wait(
                {waiter, refresh_task}, timeout=5.0, return_when=asyncio.FIRST_COMPLETED
            )
            waiter.cancel()
            assert refresh_wants_lock.is_set(), "refresh never reached the write lock"
            assert knowledge._write_lock.locked()
            assert not refresh_task.done(), "refresh must wait for the index write group"
        finally:
            release.set()
            lookup_release.set()
            tasks = [t for t in (index_task, refresh_task) if t is not None]
            results = await asyncio.wait_for(
                asyncio.gather(*tasks, return_exceptions=True), timeout=5.0
            )
        index_result, refresh_result = results
        assert isinstance(index_result, RuntimeError)
        assert not isinstance(refresh_result, BaseException), refresh_result
        updated, _ = refresh_result
        assert updated.is_private is True
        assert updated.metadata["visibility_verified"] is True

        async with auth_db.get_connection() as db:
            async with db.execute("SELECT COUNT(*) FROM repo_files") as cur:
                assert (await cur.fetchone())[0] == 0
        is_private, _level, meta, _ = await _row(auth_db, other)
        assert is_private == 1 and meta["id"] == 7 and meta["visibility_verified"] is True

    async def test_lookup_runs_outside_the_lock(self, auth_db, knowledge, no_token):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME)

        async def check_unlocked(_n):
            assert not knowledge._write_lock.locked()

        fake, _ = _scripted([({"private": False, "id": 5}, 200)], on_call=check_unlocked)
        knowledge._get_repo_json = fake
        await knowledge.refresh_visibility(await knowledge.get_repository_by_id(repo_id))


# ===================================================================
# Stale reads (F2) and last_updated / back-off (heal rewrites)
# ===================================================================


class TestStaleReads:
    async def test_failed_check_does_not_revert_concurrent_verify(self, auth_db, knowledge, no_token):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME)
        stale = await knowledge.get_repository_by_id(repo_id)

        async def verify_meanwhile(_n):
            await _set_row(auth_db, repo_id, False, "public",
                           {"private": False, "visibility_verified": True})

        fake, _ = _scripted([(None, 429)], on_call=verify_meanwhile)
        knowledge._get_repo_json = fake
        updated, status = await knowledge.refresh_visibility(stale)
        assert status == 429
        assert updated.is_private is False
        is_private, level, meta, _ = await _row(auth_db, repo_id)
        assert (is_private, level) == (0, "public")
        assert meta["visibility_verified"] is True

    async def test_private_full_set_during_lookup_is_kept(self, auth_db, knowledge, server_token):
        # A verified private answer (the stored id, private: True), so the
        # stale-result check is what keeps the setting, not an unverified
        # lookup that changes nothing (round 43 review).
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME,
                                     metadata_json=json.dumps({"id": 9}))
        stale = await knowledge.get_repository_by_id(repo_id)

        async def admin_sets_full(_n):
            await _set_row(auth_db, repo_id, True, "private_full", {"id": 9})

        fake, _ = _scripted([({"private": True, "id": 9}, 200)], on_call=admin_sets_full)
        knowledge._get_repo_json = fake
        await knowledge.refresh_visibility(stale)
        assert (await _row(auth_db, repo_id))[:2] == (1, "private_full")

    async def test_heal_rereads_row_after_pause(self, auth_db, knowledge, no_token):
        a = await _insert_repo(auth_db, "https://github.com/o/a", "o", "a")
        b = await _insert_repo(auth_db, "https://github.com/o/b", "o", "b")

        async def verify_b_meanwhile(_n):
            await _set_row(auth_db, b, False, "public", {"private": False, "visibility_verified": True})

        fake, calls = _scripted([(None, 404)], on_call=verify_b_meanwhile)
        knowledge._get_repo_json = fake
        summary = await knowledge.heal_unverified_visibility(delay_seconds=0)
        assert len(calls) == 1
        assert summary["checked"] == 1
        assert (await _row(auth_db, a))[:2] == (1, "private_filtered")
        assert (await _row(auth_db, b))[:2] == (0, "public")

    async def test_refresh_leaves_last_updated_alone(self, auth_db, knowledge, no_token):
        stamp = "2026-01-01T00:00:00+00:00"
        ok = await _insert_repo(auth_db, URL, OWNER, NAME, last_updated=stamp)
        bad = await _insert_repo(auth_db, "https://github.com/o/gone", "o", "gone", last_updated=stamp)
        fake, _ = _scripted([({"private": False, "id": 5}, 200), (None, 404)])
        knowledge._get_repo_json = fake
        await knowledge.refresh_visibility(await knowledge.get_repository_by_id(ok))
        await knowledge.refresh_visibility(await knowledge.get_repository_by_id(bad))
        assert (await _row(auth_db, ok))[3] == stamp
        assert (await _row(auth_db, bad))[3] == stamp


class TestBackoff:
    async def test_404_row_is_skipped_on_next_pass(self, auth_db, knowledge, no_token):
        gone = await _insert_repo(auth_db, "https://github.com/o/gone", "o", "gone")
        fake, calls = _scripted([(None, 404)])
        knowledge._get_repo_json = fake
        await knowledge.heal_unverified_visibility(delay_seconds=0)
        meta = (await _row(auth_db, gone))[2]
        assert meta["visibility_check_failed"]["status"] == 404

        knowledge._get_repo_json = AsyncMock(side_effect=AssertionError("backed off"))
        summary = await knowledge.heal_unverified_visibility(delay_seconds=0)
        assert summary["skipped_recent"] == 1 and summary["checked"] == 0

    async def test_backoff_expires(self, auth_db, knowledge, no_token):
        old = (utcnow() - timedelta(days=2)).isoformat()
        await _insert_repo(
            auth_db, "https://github.com/o/gone", "o", "gone",
            metadata_json=json.dumps({"visibility_check_failed": {"at": old, "status": 404}}),
        )
        fake, calls = _scripted([(None, 404)])
        knowledge._get_repo_json = fake
        summary = await knowledge.heal_unverified_visibility(delay_seconds=0)
        assert len(calls) == 1 and summary["skipped_recent"] == 0

    @pytest.mark.parametrize("status", [0, 403, 429, 502])
    async def test_transient_failures_do_not_back_off(self, auth_db, knowledge, no_token, status):
        await _insert_repo(
            auth_db, URL, OWNER, NAME,
            metadata_json=json.dumps(
                {"visibility_check_failed": {"at": utcnow().isoformat(), "status": status}}
            ),
        )
        fake, calls = _scripted([({"private": False, "id": 5}, 200)])
        knowledge._get_repo_json = fake
        summary = await knowledge.heal_unverified_visibility(delay_seconds=0)
        assert len(calls) == 1 and summary["made_public"] == 1

    async def test_index_command_ignores_backoff_and_success_clears_it(self, auth_db, knowledge, no_token):
        repo_id = await _insert_repo(
            auth_db, URL, OWNER, NAME,
            metadata_json=json.dumps(
                {"visibility_check_failed": {"at": utcnow().isoformat(), "status": 404}}
            ),
        )
        fake, calls = _scripted([({"private": False, "id": 5}, 200)])
        knowledge._get_repo_json = fake
        info = await knowledge.index_repository(URL, guild_id="1")
        assert len(calls) == 1
        assert info.is_private is False
        assert "visibility_check_failed" not in (await _row(auth_db, repo_id))[2]


# ===================================================================
# Corrupt metadata_json (F6)
# ===================================================================


class TestCorruptMetadata:
    @pytest.mark.parametrize("raw", ["not json {", "null", "[]", '"a string"', "42"])
    async def test_row_reads_as_empty_metadata(self, auth_db, knowledge, raw):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME, metadata_json=raw)
        info = await knowledge.get_repository_by_id(repo_id)
        assert info.metadata == {}

    async def test_heal_pass_survives_corrupt_rows(self, auth_db, knowledge, no_token):
        ids = []
        for i, raw in enumerate(["not json {", "null", "[]"]):
            ids.append(await _insert_repo(auth_db, f"https://github.com/o/r{i}", "o", f"r{i}",
                                          metadata_json=raw))
        fake, calls = _scripted([({"private": False, "id": 100 + i}, 200) for i in range(3)])
        knowledge._get_repo_json = fake
        summary = await knowledge.heal_unverified_visibility(delay_seconds=0)
        assert summary["checked"] == 3 and summary["made_public"] == 3
        for repo_id in ids:
            assert (await _row(auth_db, repo_id))[:2] == (0, "public")

    async def test_index_heals_row_with_null_metadata(self, auth_db, knowledge, no_token):
        await _insert_repo(auth_db, URL, OWNER, NAME, metadata_json="null")
        fake, _ = _scripted([({"private": False, "id": 5}, 200)])
        knowledge._get_repo_json = fake
        info = await knowledge.index_repository(URL, guild_id="1")
        assert info.is_private is False


# ===================================================================
# No Storage(self.db.path) (F7)
# ===================================================================


class TestOwnConnection:
    async def _store_user_token(self, auth_db, user_id, token):
        async with auth_db.get_connection() as db:
            await db.execute(
                "INSERT INTO github_tokens (user_id, encrypted_token, created_at, updated_at) "
                "VALUES (?, ?, ?, ?)",
                (user_id, token, utcnow().isoformat(), utcnow().isoformat()),
            )
            await db.commit()

    async def test_index_with_user_id_on_verified_row(self, auth_db, knowledge, monkeypatch):
        await _insert_repo(auth_db, URL, OWNER, NAME, is_private=False, access_level="public",
                           metadata_json=json.dumps({"private": False, "visibility_verified": True}))
        knowledge._get_repo_json = AsyncMock(side_effect=AssertionError("no fetch"))
        info = await knowledge.index_repository(URL, guild_id="1", user_id="42")
        assert info.access_level == "public"

    async def test_index_with_user_id_uses_the_users_token_for_the_recheck(self, auth_db, knowledge):
        await self._store_user_token(auth_db, "42", "user-token")
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME)
        fake, calls = _scripted([({"private": True, "id": 7}, 200)])
        knowledge._get_repo_json = fake
        # Recording the first id clears the index, and the refreshed row is
        # verified private, so the same command goes on to rebuild it (with
        # the user's token); the clone is stopped here (#132 review).
        knowledge._clone_repository_unlocked = AsyncMock(side_effect=RuntimeError("stop"))
        with pytest.raises(RuntimeError, match="stop"):
            await knowledge.index_repository(URL, guild_id="1", user_id="42")
        assert calls[0]["Authorization"] == "token user-token"
        knowledge._clone_repository_unlocked.assert_awaited_once()
        assert "user-token" in knowledge._clone_repository_unlocked.await_args.args
        info = await knowledge.get_repository_by_id(repo_id)
        assert info.metadata["visibility_verified"] is True

    async def test_check_access_and_log_access_without_path(self, auth_db, knowledge):
        # A grant only works on a row whose GitHub identity is confirmed
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME, guild_id=None,
                                     metadata_json=json.dumps({"visibility_verified": True,
                                                               "id": 5}))
        async with auth_db.get_connection() as db:
            await db.execute(
                "INSERT INTO repo_access_control (repo_id, user_id, access_level, granted_by, granted_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (repo_id, "42", "filtered", "mod", utcnow().isoformat()),
            )
            await db.commit()
        info = await knowledge.get_repository_by_id(repo_id)
        allowed, reason, level = await knowledge.check_access(info, "42", "list functions", "search")
        assert allowed is True and level == "filtered"
        denied, reason, _ = await knowledge.check_access(info, "7", "list functions", "search")
        assert denied is False and "private repository" in reason

        await knowledge.log_access(info, "42", None, "list functions", "search", False, None, 3)
        async with auth_db.get_connection() as db:
            async with db.execute(
                "SELECT user_id, results_count FROM repo_audit_log WHERE repo_id = ?", (repo_id,)
            ) as cur:
                assert await cur.fetchall() == [("42", 3)]


# ===================================================================
# Clone / pull / API tools retry without a stale token (F3)
# ===================================================================


@pytest.fixture
def manager(tmp_path, monkeypatch):
    m = object.__new__(rk.RepositoryKnowledge)
    monkeypatch.setattr(m, "_safe_clone_path", lambda owner, repo: tmp_path / owner / repo, raising=False)
    return m


class TestGitTokenFallback:
    async def test_clone_retries_without_refused_token(self, manager, monkeypatch, caplog):
        calls = []

        async def fake_run_git(args, *, token=None, timeout=60, **_kw):
            calls.append((args, token))
            if token:
                return 128, "", f"remote: Invalid username or token. {TOKEN}\nfatal: Authentication failed"
            return 0, "", ""

        monkeypatch.setattr(rk, "_run_git", fake_run_git)
        caplog.set_level("DEBUG")
        path = await manager._clone_repository(OWNER, NAME, token=TOKEN)
        assert path.name == NAME
        assert [t for _, t in calls] == [TOKEN, None]
        assert calls[1][0][-2] == f"https://github.com/{OWNER}/{NAME}.git"
        assert TOKEN not in caplog.text

    async def test_clone_does_not_retry_other_errors(self, manager, monkeypatch):
        calls = []

        async def fake_run_git(args, *, token=None, timeout=60, **_kw):
            calls.append(token)
            return 128, "", "fatal: early EOF"

        monkeypatch.setattr(rk, "_run_git", fake_run_git)
        with pytest.raises(RuntimeError):
            await manager._clone_repository(OWNER, NAME, token=TOKEN)
        assert calls == [TOKEN]

    async def test_private_repo_still_fails_with_token_message(self, manager, monkeypatch):
        async def fake_run_git(args, *, token=None, timeout=60, **_kw):
            return 128, "", "remote: Repository not found.\nfatal: repository not found"

        monkeypatch.setattr(rk, "_run_git", fake_run_git)
        with pytest.raises(RuntimeError) as exc:
            await manager._clone_repository(OWNER, NAME, token=TOKEN)
        assert "token" in str(exc.value) and TOKEN not in str(exc.value)

    async def test_pull_retries_without_refused_token(self, manager, monkeypatch, tmp_path, caplog):
        calls = []

        async def fake_run_git(args, *, token=None, timeout=60, **_kw):
            calls.append((args, token))
            if args[-1] == "pull" and token:
                return 1, "", "fatal: Authentication failed for 'https://github.com/o/r.git/'"
            return 0, "", ""

        import app.github_issues as gh
        monkeypatch.setattr(gh, "resolve_github_token", lambda repo: TOKEN)
        monkeypatch.setattr(rk, "_run_git", fake_run_git)
        caplog.set_level("DEBUG")
        await manager._pull_repository(tmp_path, "o", "r")
        pulls = [t for a, t in calls if a[-1] == "pull"]
        assert pulls == [TOKEN, None]
        assert TOKEN not in caplog.text


class _Resp:
    def __init__(self, status, data=None):
        self.status = status
        self._data = data
        self.headers = {}

    async def json(self):
        return self._data

    def raise_for_status(self):
        if self.status >= 400:
            raise RuntimeError(f"HTTP {self.status}")

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


def _fake_session_cls(routes, calls):
    class _Session:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        def get(self, url, headers=None, **kwargs):
            headers = dict(headers or {})
            calls.append((url, headers))
            if "Authorization" in headers:
                return _Resp(401, {"message": "Bad credentials"})
            for suffix, resp in routes:
                if suffix in url:
                    return resp
            return _Resp(404)

    return _Session


class TestToolsTokenFallback:
    # Only reads of granted (restricted) rows carry the token; public rows
    # are read anonymously.
    async def _public_row(self, auth_db):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME, guild_id=None,
                                     metadata_json=json.dumps({"id": 5}))
        await auth_db.set_repo_access(repo_id, "42", "full", granted_by="1")

    def _cache(self, monkeypatch):
        import app.tools as tools_mod
        cache = MagicMock()
        cache.get_overview = AsyncMock(return_value=None)
        cache.set_overview = AsyncMock()
        cache.get_file_content = AsyncMock(return_value=None)
        cache.set_file_content = AsyncMock()
        monkeypatch.setattr(tools_mod, "get_cache_manager", lambda: cache)

    async def test_fetch_github_info_retries_without_stale_token(self, auth_db, monkeypatch):
        import aiohttp

        import app.tools as tools_mod
        await self._public_row(auth_db)
        self._cache(monkeypatch)
        monkeypatch.setenv("GITHUB_TOKEN", TOKEN)
        calls = []
        routes = [("/readme", _Resp(404)), ("/git/trees", _Resp(404)),
                  ("/repositories/5", _Resp(200, {"description": "retro", "language": "C",
                                                  "private": False, "id": 5}))]
        monkeypatch.setattr(aiohttp, "ClientSession", _fake_session_cls(routes, calls))
        out = await tools_mod.fetch_github_info(f"{OWNER}/{NAME}", guild_id="1", user_id="42")
        assert "retro" in out
        assert "Authorization" in calls[0][1]
        assert all("/repositories/5" in u for u, _ in calls)
        # every later request (retry, README, tree) goes without the stale token
        assert all("Authorization" not in h for _, h in calls[1:])

    async def test_get_github_file_content_retries_without_stale_token(self, auth_db, monkeypatch):
        import aiohttp

        import app.tools as tools_mod
        await self._public_row(auth_db)
        self._cache(monkeypatch)
        monkeypatch.setenv("GITHUB_TOKEN", TOKEN)
        calls = []
        body = {"type": "file", "size": 10, "sha": "abc",
                "content": base64.b64encode(b"print('hi')\n").decode()}
        monkeypatch.setattr(aiohttp, "ClientSession",
                            _fake_session_cls([("/contents/main.py", _Resp(200, body))],
                                              calls))
        out = await tools_mod.get_github_file_content(f"{OWNER}/{NAME}", "main.py",
                                                      guild_id="1", user_id="42")
        assert "print('hi')" in out
        # The read by id retries once without the rejected token.
        assert [("Authorization" in h) for _, h in calls] == [True, False]
        assert all(u.startswith("https://api.github.com/repositories/5/contents/")
                   for u, _ in calls)


# ===================================================================
# Shutdown order (F5)
# ===================================================================


class TestShutdown:
    async def test_close_awaits_heal_task_before_closing_storage(self, monkeypatch):
        from app.discord_client import BBSBot

        order = []
        started = asyncio.Event()

        async def heal():
            try:
                started.set()
                await asyncio.sleep(3600)
            finally:
                await asyncio.sleep(0)  # unwinding takes a loop turn
                order.append("heal unwound")

        async def close_storage():
            order.append("storage closed")

        bot = BBSBot.__new__(BBSBot)
        bot._repo_visibility_heal_task = asyncio.create_task(heal())
        bot._embedding_service = None
        bot.storage = SimpleNamespace(close_all_connections=close_storage)
        parent = next(c for c in BBSBot.__mro__[1:] if "close" in c.__dict__)
        monkeypatch.setattr(parent, "close", AsyncMock())
        await started.wait()

        await BBSBot.close(bot)
        assert order == ["heal unwound", "storage closed"]
        assert bot._repo_visibility_heal_task.cancelled()

    async def test_wake_during_shutdown_starts_no_heal(self, monkeypatch):
        # A /repo index wake that arrives while close() awaits the storage
        # shutdown, or after it, starts no new heal (round 43 review).
        from app.discord_client import BBSBot

        started = asyncio.Event()

        async def heal():
            started.set()
            await asyncio.sleep(3600)

        bot = BBSBot.__new__(BBSBot)
        bot._repo_visibility_heal_wake = asyncio.Event()
        bot._repo_visibility_heal_task = asyncio.create_task(heal())
        first = bot._repo_visibility_heal_task
        bot._embedding_service = None
        spawned = []

        def no_heal(*a, **k):
            spawned.append(a)
            raise AssertionError("a heal was started during shutdown")

        monkeypatch.setattr(BBSBot, "_heal_repo_visibility", no_heal)

        async def close_storage():
            # The heal is stopped by now; an index callback wakes it.
            assert first.done()
            BBSBot._wake_repo_visibility_heal(bot)

        bot.storage = SimpleNamespace(close_all_connections=close_storage)
        parent = next(c for c in BBSBot.__mro__[1:] if "close" in c.__dict__)
        monkeypatch.setattr(parent, "close", AsyncMock())
        await started.wait()

        await BBSBot.close(bot)
        BBSBot._wake_repo_visibility_heal(bot)
        assert spawned == []
        assert bot._repo_visibility_heal_task is first


# ===================================================================
# Adversarial re-review 1: a public name is not proof of public content
# ===================================================================


class TestPublicContentProof:
    async def test_replaced_repo_with_new_id_stays_private(self, auth_db, knowledge, no_token):
        repo_id = await _insert_repo(
            auth_db, URL, OWNER, NAME,
            metadata_json=json.dumps({"id": 111, "description": "old private"}),
        )
        fake, _ = _scripted([({"private": False, "id": 222}, 200)])
        knowledge._get_repo_json = fake
        updated, _ = await knowledge.refresh_visibility(await knowledge.get_repository_by_id(repo_id))
        assert updated.is_private is True
        is_private, level, meta, _ = await _row(auth_db, repo_id)
        assert (is_private, level) == (1, "private_filtered")
        assert meta["visibility_verified"] is False
        # The replacement's id is recorded (its grants and the old index
        # were dropped with it); the other stored metadata is kept.
        assert meta["id"] == 222 and meta["description"] == "old private"
        assert meta["visibility_reindex_needed"] is True
        assert meta["visibility_check_failed"]["definite"] is True
        assert "id changed" in meta["visibility_check_failed"]["reason"]
        knowledge._get_commit_json.assert_not_awaited()

    async def test_indexed_commit_not_public_stays_private_and_backs_off(
        self, auth_db, knowledge, no_token
    ):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME)
        knowledge._get_commit_json = AsyncMock(return_value=(None, 404))
        fake, _ = _scripted([({"private": False, "id": 7}, 200)])
        knowledge._get_repo_json = fake
        summary = await knowledge.heal_unverified_visibility(delay_seconds=0)
        assert summary["made_public"] == 0
        is_private, _, meta, _ = await _row(auth_db, repo_id)
        assert is_private == 1 and meta["visibility_verified"] is False
        assert meta["visibility_check_failed"]["status"] == 404
        knowledge._get_commit_json.assert_awaited_once_with(OWNER, NAME, "deadbeef", 7)

        knowledge._get_repo_json = AsyncMock(side_effect=AssertionError("backed off"))
        summary = await knowledge.heal_unverified_visibility(delay_seconds=0)
        assert summary["skipped_recent"] == 1

    async def test_commit_check_rate_limited_stops_heal_without_backoff(
        self, auth_db, knowledge, no_token
    ):
        a = await _insert_repo(auth_db, "https://github.com/o/a", "o", "a")
        await _insert_repo(auth_db, "https://github.com/o/b", "o", "b")
        knowledge._get_commit_json = AsyncMock(return_value=(None, 429))
        fake, calls = _scripted([({"private": False, "id": 5}, 200)])
        knowledge._get_repo_json = fake
        summary = await knowledge.heal_unverified_visibility(delay_seconds=0)
        assert summary["stopped_on"] == 429 and len(calls) == 1
        meta = (await _row(auth_db, a))[2]
        assert meta["visibility_check_failed"]["definite"] is False

    async def test_row_without_commit_stays_private(self, auth_db, knowledge, no_token):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME)
        async with auth_db.get_connection() as db:
            await db.execute("UPDATE repo_index SET commit_sha = NULL WHERE id = ?", (repo_id,))
            await db.commit()
        fake, _ = _scripted([({"private": False, "id": 5}, 200)])
        knowledge._get_repo_json = fake
        updated, _ = await knowledge.refresh_visibility(await knowledge.get_repository_by_id(repo_id))
        assert updated.is_private is True
        knowledge._get_commit_json.assert_not_awaited()

    async def test_matching_id_and_public_commit_becomes_public(self, auth_db, knowledge, no_token):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME, metadata_json=json.dumps({"id": 5}))
        fake, _ = _scripted([({"private": False, "id": 5}, 200)])
        knowledge._get_repo_json = fake
        updated, _ = await knowledge.refresh_visibility(await knowledge.get_repository_by_id(repo_id))
        assert updated.is_private is False and updated.access_level == "public"

    async def test_index_command_heal_needs_the_proof_too(self, auth_db, knowledge, no_token,
                                                          tmp_path):
        await _insert_repo(auth_db, URL, OWNER, NAME)
        knowledge._get_commit_json = AsyncMock(return_value=(None, 404))
        # The refresh records the first id and clears the index; the row is
        # still unverified, so the same command rebuilds it (#132 review
        # round 35), and the rebuilt commit needs the proof too.
        knowledge._clone_repository_unlocked = AsyncMock(return_value=tmp_path)
        knowledge._get_commit_sha = AsyncMock(return_value="cafe" * 10)
        fake, _ = _scripted([({"private": False, "id": 5}, 200)] * 2)
        knowledge._get_repo_json = fake
        info = await knowledge.index_repository(URL, guild_id="1")
        assert info.is_private is True and info.access_level == "private_filtered"
        assert knowledge._get_commit_json.await_count == 2

    async def test_metadata_lookup_stores_github_repo_id(self, knowledge, no_token):
        fake, _ = _scripted([({"private": False, "id": 42}, 200)])
        knowledge._get_repo_json = fake
        meta = await knowledge._fetch_repo_metadata(OWNER, NAME)
        assert meta["id"] == 42

    async def test_full_index_of_reused_private_clone_stays_private(
        self, auth_db, knowledge, no_token, tmp_path
    ):
        clone = tmp_path / "reused"
        clone.mkdir()
        knowledge._clone_repository_unlocked = AsyncMock(return_value=clone)
        knowledge._get_commit_sha = AsyncMock(return_value="cafe" * 10)
        knowledge._get_commit_json = AsyncMock(return_value=(None, 404))
        fake, _ = _scripted([({"private": False, "id": 9}, 200)])
        knowledge._get_repo_json = fake
        info = await knowledge.index_repository(URL, guild_id="1", indexing_mode="docs_only")
        assert info.is_private is True and info.access_level == "private_filtered"
        assert info.metadata["visibility_verified"] is False
        knowledge._get_commit_json.assert_awaited_once_with(OWNER, NAME, "cafe" * 10, 9)

    async def test_commit_check_is_anonymous(self, knowledge, monkeypatch):
        import aiohttp

        calls = []
        sha = "ab" * 20
        routes = [(f"/commits/{sha}", _Resp(200, {"sha": sha}))]
        monkeypatch.setattr(aiohttp, "ClientSession", _fake_session_cls(routes, calls))
        data, status = await RepositoryKnowledge._get_commit_json(
            knowledge, OWNER, NAME, sha, 12345
        )
        assert status == 200 and data["sha"] == sha
        # Bound to the numeric id, not owner/repo (#132 review).
        assert calls == [(f"https://api.github.com/repositories/12345/commits/{sha}",
                          {"Accept": "application/vnd.github.v3+json"})]


# ===================================================================
# Adversarial re-review 2: a stale successful lookup never wins
# ===================================================================


class TestOptimisticConcurrency:
    async def test_public_result_that_finishes_last_is_discarded(
        self, auth_db, knowledge, server_token
    ):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME)
        release_first = asyncio.Event()
        first_in_proof = asyncio.Event()
        # The first refresh gets a valid public answer (token and anonymous
        # agree on id 5); the second gets "private" from the token.
        fake, calls = _scripted([
            ({"private": False, "id": 5}, 200),
            ({"private": False, "id": 5}, 200),
            ({"private": True, "id": 5}, 200),
        ])
        knowledge._get_repo_json = fake

        async def paused_commit_check(owner, repo, sha, gh_id):
            # Only the first refresh reaches the public-content proof.
            first_in_proof.set()
            await release_first.wait()
            return {"sha": "deadbeef" + "0" * 32}, 200

        knowledge._get_commit_json = AsyncMock(side_effect=paused_commit_check)
        info = await knowledge.get_repository_by_id(repo_id)
        first = asyncio.create_task(knowledge.refresh_visibility(info))
        second_task = None
        try:
            # Bounded: an early failure of the first refresh surfaces here.
            await _wait_started(first_in_proof, first, release=release_first)
            assert len(calls) == 2 and "Authorization" not in calls[1]
            # The second refresh runs as a task with its own deadline: a
            # regression that makes it wait on the paused first refresh
            # fails here instead of hanging (#132 review).
            second_task = asyncio.create_task(knowledge.refresh_visibility(info))
            done, _ = await asyncio.wait({second_task}, timeout=5)
            assert second_task in done, "second refresh blocked behind the first"
            second, _ = second_task.result()
            assert second.is_private is True and second.metadata["visibility_verified"] is True
        except BaseException:
            # Bounded cleanup: release the first proof before draining both,
            # so neither refresh outlives the test.
            release_first.set()
            pending = {t for t in (first, second_task) if t is not None and not t.done()}
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.wait(pending, timeout=5)
            raise
        release_first.set()
        result, _ = await asyncio.wait_for(first, timeout=5)
        # The first refresh did prove its (public) answer...
        knowledge._get_commit_json.assert_awaited_once_with(OWNER, NAME, "deadbeef", 5)
        # ...but the row changed under it, so the stale result is discarded.
        assert result.is_private is True
        is_private, level, meta, _ = await _row(auth_db, repo_id)
        assert (is_private, level) == (1, "private_filtered")
        assert meta["visibility_verified"] is True and meta["private"] is True
        assert rk.PUBLIC_PROOF_KEY not in meta

    async def test_any_concurrent_change_discards_the_result(self, auth_db, knowledge, no_token):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME)

        async def admin_edits(_n):
            await _set_row(auth_db, repo_id, True, "private_full", {"note": "admin"})

        fake, _ = _scripted([({"private": False, "id": 5}, 200)], on_call=admin_edits)
        knowledge._get_repo_json = fake
        await knowledge.refresh_visibility(await knowledge.get_repository_by_id(repo_id))
        is_private, level, meta, _ = await _row(auth_db, repo_id)
        assert (is_private, level, meta) == (1, "private_full", {"note": "admin"})


# ===================================================================
# Council round 3, finding 1/2: the tokenless retry is truly anonymous
# ===================================================================


class TestAnonymousGit:
    def test_inherited_git_config_env_is_dropped(self, monkeypatch):
        monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
        monkeypatch.setenv("GIT_CONFIG_KEY_0", "credential.helper")
        monkeypatch.setenv("GIT_CONFIG_VALUE_0", "store")
        monkeypatch.setenv("GIT_CONFIG_PARAMETERS", "'credential.helper'='store'")
        env = rk._git_env(None)
        seeded = ("GIT_CONFIG_COUNT", "GIT_CONFIG_KEY_0", "GIT_CONFIG_VALUE_0", "GIT_CONFIG_PARAMETERS")
        assert not any(k in env for k in seeded)
        anon = rk._git_env(None, anonymous=True)
        assert anon["GIT_CONFIG_COUNT"] == "1"
        assert (anon["GIT_CONFIG_KEY_0"], anon["GIT_CONFIG_VALUE_0"]) == ("credential.helper", "")
        assert "GIT_CONFIG_PARAMETERS" not in anon

    def test_anonymous_env_disables_every_credential_source(self, monkeypatch):
        import os
        # An inherited header injection must not survive into the git config
        monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
        monkeypatch.setenv("GIT_CONFIG_KEY_0", "http.https://github.com/.extraheader")
        monkeypatch.setenv("GIT_CONFIG_VALUE_0", "AUTHORIZATION: basic aW5oZXJpdGVk")
        env = rk._git_env(None, anonymous=True)
        assert env["GIT_TERMINAL_PROMPT"] == "0"
        assert env["GIT_ASKPASS"] == "" and env["SSH_ASKPASS"] == ""
        assert env["GIT_CONFIG_NOSYSTEM"] == "1"
        assert env["GIT_CONFIG_GLOBAL"] == os.devnull
        # Only the effective GIT_CONFIG_* entries reach git's config
        count = int(env["GIT_CONFIG_COUNT"])
        entries = [(env[f"GIT_CONFIG_KEY_{i}"], env[f"GIT_CONFIG_VALUE_{i}"])
                   for i in range(count)]
        assert entries == [("credential.helper", "")]
        assert not any("extraheader" in key.lower() for key, _ in entries)
        assert not any("authorization" in value.lower() for _, value in entries)
        assert "GIT_CONFIG_PARAMETERS" not in env

    def test_token_env_has_exactly_one_extraheader_entry(self):
        # Positive control for the check above: a token does add the header
        env = rk._git_env("tok", anonymous=False)
        count = int(env["GIT_CONFIG_COUNT"])
        keys = [env[f"GIT_CONFIG_KEY_{i}"] for i in range(count)]
        assert sum("extraheader" in key.lower() for key in keys) == 1

    def test_token_env_also_disables_helpers(self):
        env = rk._git_env(TOKEN)
        keys = {env[f"GIT_CONFIG_KEY_{i}"]: env[f"GIT_CONFIG_VALUE_{i}"]
                for i in range(int(env["GIT_CONFIG_COUNT"]))}
        assert keys["credential.helper"] == ""
        assert "http.https://github.com/.extraheader" in keys
        assert env["GIT_ASKPASS"] == ""

    async def test_run_git_anonymous_argv_and_env(self, monkeypatch):
        seen = {}

        class _Proc:
            returncode = 0
            pid = 1

            async def communicate(self):
                return b"", b""

        async def fake_exec(*args, env=None, **kwargs):
            seen["args"], seen["env"] = args, env
            return _Proc()

        monkeypatch.setattr(rk.asyncio, "create_subprocess_exec", fake_exec)
        await rk._run_git(["clone", "https://github.com/o/r.git", "dest"], anonymous=True)
        assert seen["args"][:4] == ("git", "-c", "credential.helper=", "clone")
        assert seen["env"]["GIT_CONFIG_NOSYSTEM"] == "1"
        assert seen["env"]["GIT_CONFIG_KEY_0"] == "credential.helper"

    async def test_clone_and_pull_retries_are_anonymous(self, manager, monkeypatch, tmp_path):
        calls = []

        async def fake_run_git(args, *, token=None, timeout=60, anonymous=False):
            calls.append((args[0] if args[0] != "-C" else args[2], token, anonymous))
            if token:
                return 128, "", "fatal: Authentication failed"
            return 0, "", ""

        import app.github_issues as gh
        monkeypatch.setattr(gh, "resolve_github_token", lambda repo: TOKEN)
        monkeypatch.setattr(rk, "_run_git", fake_run_git)
        await manager._clone_repository(OWNER, NAME, token=TOKEN)
        assert calls == [("clone", TOKEN, False), ("clone", None, True)]
        calls.clear()
        await manager._pull_repository(tmp_path, "o", "r")
        pulls = [c for c in calls if c[0] == "pull"]
        assert pulls == [("pull", TOKEN, False), ("pull", None, True)]

    @pytest.mark.skipif(__import__("shutil").which("git") is None, reason="git not installed")
    def test_git_gets_no_stored_credentials(self):
        # Real git: with helpers reset and prompts off, `credential fill`
        # cannot produce a login, whatever helpers this machine has. Its
        # output is discarded, so no credential could be printed.
        import subprocess
        for env in (rk._git_env(None, anonymous=True), rk._git_env(TOKEN)):
            r = subprocess.run(
                ["git", "credential", "fill"], input="protocol=https\nhost=github.com\n\n",
                env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                text=True, timeout=30,
            )
            assert r.returncode != 0


# ===================================================================
# Council round 3, finding 3: one tolerant metadata parser everywhere
# ===================================================================

BAD_METADATA = ["not json {", "null", "[]", "[1]", '"a string"', "42"]


class TestStorageMetadataReaders:
    @pytest.mark.parametrize("raw", BAD_METADATA)
    async def test_list_indexed_repositories(self, auth_db, raw):
        await _insert_repo(auth_db, URL, OWNER, NAME, metadata_json=raw)
        repos = await auth_db.list_indexed_repositories("1")
        assert repos[0]["metadata"] == {}

    @pytest.mark.parametrize("raw", BAD_METADATA)
    async def test_get_repository_by_url(self, auth_db, raw):
        await _insert_repo(auth_db, URL, OWNER, NAME, metadata_json=raw)
        info = await auth_db.get_repository_by_url(f"{OWNER}/{NAME}", "1")
        assert info["metadata"] == {}

    @pytest.mark.parametrize("raw", BAD_METADATA)
    async def test_authorize_indexed_repo_gives_the_gate_message(self, auth_db, raw):
        from app.tools import ToolExecutionError, authorize_indexed_repo
        await _insert_repo(auth_db, URL, OWNER, NAME, metadata_json=raw)
        with pytest.raises(ToolExecutionError) as exc:
            await authorize_indexed_repo(f"{OWNER}/{NAME}", guild_id="1", user_id="42")
        assert "could not be confirmed" in str(exc.value)

    @pytest.mark.parametrize("meta", [None, [], [1], "x", 42])
    def test_visibility_label_tolerates_non_dict(self, meta):
        from app.repo_knowledge import repo_visibility_label
        assert "could not be verified" in repo_visibility_label(True, "private_filtered", meta)

    @pytest.mark.parametrize("raw", BAD_METADATA)
    async def test_storage_init_migration_survives(self, auth_db, raw):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME, is_private=False,
                                     access_level="public", metadata_json=raw)
        await auth_db.init()  # re-runs the visibility migration
        assert (await _row_raw(auth_db, repo_id))[:2] == (1, "private_filtered")

    @pytest.mark.parametrize("raw", BAD_METADATA)
    def test_parser(self, raw):
        from app.repo_metadata import parse_metadata_json
        assert parse_metadata_json(raw) == {}


async def _row_raw(storage, repo_id):
    async with storage.get_connection() as db:
        async with db.execute(
            "SELECT is_private, access_level FROM repo_index WHERE id = ?", (repo_id,)
        ) as cur:
            return tuple(await cur.fetchone())


# ===================================================================
# Council round 3, finding 4: every write group rolls back on failure
# ===================================================================


class TestWriteGroupRollback:
    @staticmethod
    def _failing_commit(knowledge, monkeypatch):
        commit = AsyncMock(side_effect=sqlite3.OperationalError("disk I/O error"))
        monkeypatch.setattr(knowledge.db, "commit", commit)
        return commit

    async def test_refresh_visibility(self, auth_db, knowledge, monkeypatch, no_token):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME)
        fake, _ = _scripted([({"private": False, "id": 5}, 200)])
        knowledge._get_repo_json = fake
        info = await knowledge.get_repository_by_id(repo_id)
        commit = self._failing_commit(knowledge, monkeypatch)
        with pytest.raises(sqlite3.OperationalError, match="disk I/O error"):
            await knowledge.refresh_visibility(info)
        commit.assert_awaited()
        assert knowledge.db.in_transaction is False
        assert not knowledge._write_lock.locked()
        assert (await _row_raw(auth_db, repo_id)) == (1, "private_filtered")

    async def test_remove_repository(self, auth_db, knowledge, monkeypatch):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME)
        commit = self._failing_commit(knowledge, monkeypatch)
        with pytest.raises(sqlite3.OperationalError, match="disk I/O error"):
            await knowledge.remove_repository(repo_id, delete_clone=False)
        commit.assert_awaited()
        assert knowledge.db.in_transaction is False
        assert (await _row_raw(auth_db, repo_id)) == (1, "private_filtered")

    async def test_log_access(self, auth_db, knowledge, monkeypatch):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME)
        info = await knowledge.get_repository_by_id(repo_id)
        commit = self._failing_commit(knowledge, monkeypatch)
        with pytest.raises(sqlite3.OperationalError, match="disk I/O error"):
            await knowledge.log_access(info, "42", None, "q", "search", False, None, 0)
        commit.assert_awaited()
        assert knowledge.db.in_transaction is False

    async def test_cancelled_write_group_rolls_back(self, auth_db, knowledge):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME)
        with pytest.raises(asyncio.CancelledError):
            async with knowledge._write_tx():
                await knowledge.db.execute("DELETE FROM repo_index WHERE id = ?", (repo_id,))
                assert knowledge.db.in_transaction is True
                raise asyncio.CancelledError()  # cancelled between execute and commit
        assert knowledge.db.in_transaction is False
        assert not knowledge._write_lock.locked()
        assert (await _row_raw(auth_db, repo_id)) == (1, "private_filtered")


# ===================================================================
# Council round 3, finding 5: README examples use real indexing modes
# ===================================================================


def test_readme_repo_index_examples_use_valid_modes():
    import re
    from pathlib import Path
    readme = (Path(__file__).resolve().parent.parent / "README.md").read_text(encoding="utf-8")
    modes = re.findall(r"/repo index [^\n`]*?indexing_mode:(\w+)", readme)
    assert modes, "README has /repo index examples"
    assert set(modes) <= {"full", "docs_only", "structure_only"}


# ===================================================================
# Council round 4: a row made public keeps nothing older than the proof
# ===================================================================


async def _seed_index(storage, repo_id):
    """One file with one symbol and one README doc, as an earlier index left
    them. Returns the symbol's id, so a test can look for it directly."""
    async with storage.get_connection() as db:
        cur = await db.execute(
            "INSERT INTO repo_files (repo_id, file_path, file_type) VALUES (?, ?, ?)",
            (repo_id, "secret.py", "code"),
        )
        sym = await db.execute(
            "INSERT INTO repo_symbols (file_id, symbol_type, symbol_name) VALUES (?, ?, ?)",
            (cur.lastrowid, "function", "private_helper"),
        )
        symbol_id = sym.lastrowid
        await db.execute(
            "INSERT INTO repo_docs (repo_id, doc_type, content) VALUES (?, ?, ?)",
            (repo_id, "readme", "private README"),
        )
        await db.execute(
            "UPDATE repo_index SET file_count = 1, symbol_count = 1 WHERE id = ?", (repo_id,)
        )
        await db.commit()
    return symbol_id


async def _symbol_exists(storage, symbol_id):
    """Whether the symbol row itself is still there, whatever became of its
    file: a purge that deletes the file but leaves the symbol is incomplete
    (#132 review)."""
    async with storage.get_connection() as db:
        async with db.execute("SELECT 1 FROM repo_symbols WHERE id = ?", (symbol_id,)) as cur:
            return await cur.fetchone() is not None


async def _index_counts(storage, repo_id):
    async with storage.get_connection() as db:
        out = []
        for sql in (
            "SELECT COUNT(*) FROM repo_files WHERE repo_id = ?",
            # The repo's symbols, plus any orphan whose file is gone: a purge
            # that leaves symbols behind must not count as complete.
            "SELECT COUNT(*) FROM repo_symbols WHERE file_id IN "
            "(SELECT id FROM repo_files WHERE repo_id = ?) "
            "OR file_id NOT IN (SELECT id FROM repo_files)",
            "SELECT COUNT(*) FROM repo_docs WHERE repo_id = ?",
            "SELECT file_count + symbol_count FROM repo_index WHERE id = ?",
        ):
            async with db.execute(sql, (repo_id,)) as cur:
                out.append((await cur.fetchone())[0])
    return tuple(out)


class TestPromotionPurge:
    async def test_promotion_drops_older_index_and_caches(self, auth_db, knowledge, no_token):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME, metadata_json=json.dumps({"id": 5}))
        symbol_id = await _seed_index(auth_db, repo_id)
        knowledge._drop_unproven_clone = AsyncMock()
        fake, _ = _scripted([({"private": False, "id": 5}, 200)])
        knowledge._get_repo_json = fake
        updated, _ = await knowledge.refresh_visibility(await knowledge.get_repository_by_id(repo_id))
        assert updated.is_private is False and updated.access_level == "public"
        assert await _index_counts(auth_db, repo_id) == (0, 0, 0, 0)
        assert not await _symbol_exists(auth_db, symbol_id)
        assert updated.metadata["visibility_reindex_needed"] is True
        knowledge.cache.invalidate_repo.assert_awaited_once_with(OWNER, NAME, strict=True)
        knowledge._drop_unproven_clone.assert_awaited_once()
        args, kwargs = knowledge._drop_unproven_clone.await_args
        # Promotion drops the index checkout whatever its HEAD (#132 review).
        assert args == (OWNER, NAME, "")
        # The refresh passes its stale-snapshot check down (#132 review)
        assert callable(kwargs["still_current"])

    async def test_public_row_rechecked_keeps_its_index(self, auth_db, knowledge, no_token):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME, is_private=False,
                                     access_level="public", metadata_json=json.dumps({"id": 5}))
        await _seed_index(auth_db, repo_id)
        fake, _ = _scripted([({"private": False, "id": 5}, 200)])
        knowledge._get_repo_json = fake
        updated, _ = await knowledge.refresh_visibility(await knowledge.get_repository_by_id(repo_id))
        assert updated.is_private is False
        assert await _index_counts(auth_db, repo_id) == (1, 1, 1, 2)
        assert "visibility_reindex_needed" not in updated.metadata
        knowledge.cache.invalidate_repo.assert_not_awaited()

    async def test_unproven_promotion_keeps_row_private_and_index(self, auth_db, knowledge, no_token):
        # Same GitHub id as stored: only the commit proof fails, no identity change
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME, metadata_json=json.dumps({"id": 5}))
        symbol_id = await _seed_index(auth_db, repo_id)
        knowledge._get_commit_json = AsyncMock(return_value=(None, 404))
        fake, _ = _scripted([({"private": False, "id": 5}, 200)])
        knowledge._get_repo_json = fake
        updated, _ = await knowledge.refresh_visibility(await knowledge.get_repository_by_id(repo_id))
        assert updated.is_private is True
        assert await _index_counts(auth_db, repo_id) == (1, 1, 1, 2)
        assert await _symbol_exists(auth_db, symbol_id)

    async def test_index_command_rebuilds_a_promoted_row(self, auth_db, knowledge, no_token):
        await _insert_repo(auth_db, URL, OWNER, NAME, is_private=False, access_level="public",
                           metadata_json=json.dumps({"visibility_verified": True,
                                                     "visibility_reindex_needed": True}))
        knowledge._clone_repository_unlocked = AsyncMock(side_effect=RuntimeError("cloned"))
        with pytest.raises(RuntimeError, match="cloned"):
            await knowledge.index_repository(URL, guild_id="1")

    async def test_reindex_promotion_purges_everything_first(self, auth_db, knowledge, no_token, tmp_path):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME)
        await _seed_index(auth_db, repo_id)
        knowledge._clone_repository_unlocked = AsyncMock(return_value=tmp_path)
        knowledge._get_commit_sha = AsyncMock(return_value="deadbeef")
        fake, _ = _scripted([({"private": False, "id": 7}, 200)])
        knowledge._get_repo_json = fake
        # docs_only rebuilds no files, yet the private-era files must go
        info = await knowledge.index_repository(
            URL, guild_id="1", indexing_mode="docs_only", force_refresh=True
        )
        assert info.is_private is False
        files, symbols, _docs, _ = await _index_counts(auth_db, repo_id)
        assert (files, symbols) == (0, 0)
        knowledge.cache.invalidate_repo.assert_awaited_once_with(OWNER, NAME, strict=True)

    async def test_private_reindex_replaces_docs_instead_of_appending(
        self, auth_db, knowledge, server_token, tmp_path
    ):
        # Seeded under the id the lookup returns (#132 review): a first
        # recorded id would purge the old index before the rebuild, and the
        # test would pass whatever the same-id rebuild did with the old doc.
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME,
                                     metadata_json=json.dumps({"id": 7}))
        await _seed_index(auth_db, repo_id)
        (tmp_path / "README.md").write_text("new README", encoding="utf-8")
        knowledge._clone_repository_unlocked = AsyncMock(return_value=tmp_path)
        knowledge._get_commit_sha = AsyncMock(return_value="deadbeef")
        fake, _ = _scripted([({"private": True, "id": 7}, 200)])
        knowledge._get_repo_json = fake
        await knowledge.index_repository(URL, guild_id="1", indexing_mode="docs_only",
                                         force_refresh=True)
        files, _symbols, docs, _ = await _index_counts(auth_db, repo_id)
        assert docs == 1 and files == 0  # docs rebuilt once; older files dropped
        # ... and the one doc is the new README, not the old one left as is
        async with auth_db.get_connection() as db:
            async with db.execute(
                "SELECT content FROM repo_docs WHERE repo_id = ?", (repo_id,)
            ) as cur:
                contents = [row[0] for row in await cur.fetchall()]
        assert len(contents) == 1 and "new README" in contents[0]
        assert "private README" not in contents[0]
        knowledge.cache.invalidate_repo.assert_not_awaited()


class TestDropUnprovenClone:
    async def test_clone_ahead_of_proven_commit_is_deleted(self, knowledge, tmp_path):
        clone = tmp_path / "clones" / OWNER / NAME
        clone.mkdir(parents=True)
        knowledge._get_commit_sha = AsyncMock(return_value="feedface" * 5)
        await knowledge._drop_unproven_clone(OWNER, NAME, "deadbeef")
        assert not clone.exists()

    async def test_clone_at_proven_commit_is_kept(self, knowledge, tmp_path):
        clone = tmp_path / "clones" / OWNER / NAME
        clone.mkdir(parents=True)
        knowledge._get_commit_sha = AsyncMock(return_value="deadbeef" * 5)
        await knowledge._drop_unproven_clone(OWNER, NAME, "deadbeef")
        assert clone.exists()


class TestTokenlessGitIsAnonymous:
    async def test_clone_and_pull_without_a_token_are_anonymous(self, manager, monkeypatch, tmp_path):
        calls = []

        async def fake_run_git(args, *, token=None, timeout=60, anonymous=False):
            calls.append((args[0] if args[0] != "-C" else args[2], token, anonymous))
            return 0, "", ""

        import app.github_issues as gh
        monkeypatch.setattr(gh, "resolve_github_token", lambda repo: None)
        monkeypatch.setattr(rk, "_run_git", fake_run_git)
        await manager._clone_repository(OWNER, NAME)
        assert calls == [("clone", None, True)]
        calls.clear()
        await manager._pull_repository(tmp_path, "o", "r")
        assert [c for c in calls if c[0] == "pull"] == [("pull", None, True)]


class TestRestrictedRowsSkipSharedCache:
    async def test_search_without_cache_never_reads_or_writes_it(self):
        from app.repo_search import RepoSearchManager, SearchResponse
        cache = MagicMock()
        cache.get_search_results = AsyncMock(return_value="stale private hit")
        cache.set_search_results = AsyncMock()
        mgr = RepoSearchManager(cache, github_token="tok")
        response = MagicMock(spec=SearchResponse)
        mgr._search_via_github_api = AsyncMock(return_value=response)
        out = await mgr.search_codebase(OWNER, NAME, "q", use_cache=False)
        assert out is response
        cache.get_search_results.assert_not_awaited()
        cache.set_search_results.assert_not_awaited()

    async def test_search_tool_passes_restriction_to_search(self, auth_db, monkeypatch):
        import aiohttp

        import app.repo_search as rs
        import app.tools as tools_mod
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME, guild_id=None,
                                     metadata_json=json.dumps({"id": 5}))
        await auth_db.set_repo_access(repo_id, "42", "full", granted_by="1")
        monkeypatch.delenv("GITHUB_TOKEN", raising=False)
        monkeypatch.setattr(aiohttp, "ClientSession", _fake_session_cls(
            [(f"/repos/{OWNER}/{NAME}", _Resp(200, {"id": 5}))], []))
        seen = {}

        class _Mgr:
            def __init__(self, cache):
                pass

            async def search_codebase(self, **kw):
                seen.update(kw)
                raise RuntimeError("stop")

        monkeypatch.setattr(rs, "RepoSearchManager", _Mgr)
        monkeypatch.setattr(tools_mod, "get_cache_manager", lambda: MagicMock())
        with pytest.raises(Exception):
            await tools_mod.search_repository(f"{OWNER}/{NAME}", "loop", guild_id="1", user_id="42")
        assert seen["use_cache"] is False
        assert seen["expected_repo_id"] == 5

    async def test_private_file_content_is_fetched_live_and_not_cached(self, auth_db, monkeypatch):
        import aiohttp

        import app.tools as tools_mod
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME, guild_id=None,
                                     metadata_json=json.dumps({"id": 5}))
        await auth_db.set_repo_access(repo_id, "42", "full", granted_by="1")
        cache = MagicMock()
        cache.get_file_content = AsyncMock(return_value="stale cached content")
        cache.set_file_content = AsyncMock()
        monkeypatch.setattr(tools_mod, "get_cache_manager", lambda: cache)
        monkeypatch.delenv("GITHUB_TOKEN", raising=False)
        body = {"type": "file", "size": 10, "sha": "abc",
                "content": base64.b64encode(b"print('live')\n").decode()}
        monkeypatch.setattr(aiohttp, "ClientSession",
                            _fake_session_cls([("/contents/main.py", _Resp(200, body)),
                                               (f"/repos/{OWNER}/{NAME}", _Resp(200, {"id": 5}))],
                                              []))
        out = await tools_mod.get_github_file_content(f"{OWNER}/{NAME}", "main.py",
                                                      guild_id="1", user_id="42")
        assert "print('live')" in out and "stale" not in out
        cache.get_file_content.assert_not_awaited()
        cache.set_file_content.assert_not_awaited()


# ===================================================================
# Council round 5: cleanup before public, one-transaction re-index,
# anonymous search clone, per-repo search cache
# ===================================================================


class TestRound5:
    async def test_failed_cleanup_keeps_row_restricted(self, auth_db, knowledge, no_token):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME, metadata_json=json.dumps({"id": 5}))
        await _seed_index(auth_db, repo_id)
        knowledge._clear_before_public = AsyncMock(side_effect=OSError("disk"))
        fake, _ = _scripted([({"private": False, "id": 5}, 200)])
        knowledge._get_repo_json = fake
        with pytest.raises(OSError):
            await knowledge.refresh_visibility(await knowledge.get_repository_by_id(repo_id))
        is_private, level, _meta, _ = await _row(auth_db, repo_id)
        assert (is_private, level) == (1, "private_filtered")
        assert await _index_counts(auth_db, repo_id) == (1, 1, 1, 2)

    async def test_cleanup_runs_before_the_row_turns_public(self, auth_db, knowledge, no_token):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME, metadata_json=json.dumps({"id": 5}))
        seen = {}

        async def clear(owner, repo, sha, *, drop_index_clone, still_current=None,
                        clone_lock_held=False):
            seen["state"] = await _row(auth_db, repo_id)
            seen["drop_index_clone"] = drop_index_clone
            # The row has not changed yet, so the refresh's snapshot is current
            seen["still_current"] = await still_current()
            seen["clone_lock_held"] = clone_lock_held

        knowledge._clear_before_public = clear
        fake, _ = _scripted([({"private": False, "id": 5}, 200)])
        knowledge._get_repo_json = fake
        updated, _ = await knowledge.refresh_visibility(await knowledge.get_repository_by_id(repo_id))
        assert seen["state"][0] == 1  # still private while cleaning up
        assert seen["drop_index_clone"] is True
        assert seen["clone_lock_held"] is True
        assert seen["still_current"] is True
        assert updated.is_private is False

    async def test_failed_reindex_keeps_the_previous_index(self, auth_db, knowledge, server_token, tmp_path):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME)
        symbol_id = await _seed_index(auth_db, repo_id)
        knowledge._clone_repository_unlocked = AsyncMock(return_value=tmp_path)
        knowledge._get_commit_sha = AsyncMock(return_value="deadbeef")
        knowledge._index_files_and_symbols_unlocked = AsyncMock(side_effect=RuntimeError("boom"))
        fake, _ = _scripted([({"private": True, "id": 7}, 200)])
        knowledge._get_repo_json = fake
        with pytest.raises(RuntimeError, match="boom"):
            await knowledge.index_repository(URL, guild_id="1", force_refresh=True)
        assert await _index_counts(auth_db, repo_id) == (1, 1, 1, 2)
        # The rollback kept that very symbol, not just a count (#132 review)
        assert await _symbol_exists(auth_db, symbol_id)
        assert knowledge.db.in_transaction is False

    async def test_failed_rebuild_of_promoted_row_keeps_the_flag(self, auth_db, knowledge, no_token, tmp_path):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME, is_private=False, access_level="public",
                                     metadata_json=json.dumps({"visibility_verified": True,
                                                               "visibility_reindex_needed": True}))
        knowledge._clone_repository_unlocked = AsyncMock(return_value=tmp_path)
        knowledge._get_commit_sha = AsyncMock(return_value="deadbeef")
        knowledge._index_files_and_symbols_unlocked = AsyncMock(side_effect=RuntimeError("boom"))
        fake, _ = _scripted([({"private": False, "id": 7}, 200)])
        knowledge._get_repo_json = fake
        # The injected failure itself, after the rebuild reached indexing:
        # not a refusal before it (#132 review).
        with pytest.raises(RuntimeError, match="boom"):
            await knowledge.index_repository(URL, guild_id="1")
        knowledge._index_files_and_symbols_unlocked.assert_awaited()
        _p, _l, meta, _ = await _row(auth_db, repo_id)
        assert meta.get("visibility_reindex_needed") is True

    async def test_search_clone_is_dropped(self, knowledge, tmp_path):
        knowledge.cache.cache_dir = tmp_path / "cache"
        clone = tmp_path / "cache" / "repos" / OWNER / NAME
        clone.mkdir(parents=True)
        (clone / "f.txt").write_text("x")
        await knowledge._drop_search_clone(OWNER, NAME)
        assert not clone.exists()

    async def test_private_metadata_is_not_cached(self, knowledge, server_token):
        fake, _ = _scripted([({"private": True, "id": 7}, 200)])
        knowledge._get_repo_json = fake
        meta, _ = await knowledge._fetch_repo_metadata_with_status(OWNER, NAME, "tok")
        assert meta["private"] is True
        knowledge.cache.set_metadata.assert_not_awaited()

    def test_label_tells_moderator_to_rebuild(self):
        label = rk.repo_visibility_label(False, "public", {"visibility_verified": True,
                                                            "visibility_reindex_needed": True})
        assert "/repo index" in label and "cleared" in label


class TestSearchCacheScope:
    async def test_invalidate_repo_removes_its_search_results(self, tmp_path):
        from app.repo_cache import RepoCacheManager, search_cache_prefix
        cache = RepoCacheManager(cache_dir=str(tmp_path / "c"))
        mine = tmp_path / "c" / "search" / f"{search_cache_prefix(OWNER, NAME)}{'a' * 64}.json"
        other = tmp_path / "c" / "search" / f"{search_cache_prefix('other', 'repo')}{'a' * 64}.json"
        legacy = tmp_path / "c" / "search" / "0123abcd.json"
        for f in (mine, other, legacy):
            f.write_text("{}")
        await cache.invalidate_repo(OWNER, NAME)
        assert not mine.exists() and other.exists()

    def test_search_keys_carry_the_repo_prefix(self):
        from app.repo_cache import search_cache_prefix
        from app.repo_search import RepoSearchManager
        key = RepoSearchManager(MagicMock())._get_search_cache_key(OWNER, NAME, "q", "*", "code")
        assert key.startswith(search_cache_prefix(OWNER, NAME))

    async def test_search_clone_is_anonymous(self, tmp_path, monkeypatch):
        from app.repo_cache import RepoCacheManager
        from app.repo_search import RepoSearchManager
        calls = []

        async def fake_run_git(args, *, token=None, timeout=60, anonymous=False):
            calls.append((args[0], token, anonymous))
            if args[0] == "clone":
                Path(args[-1]).mkdir(parents=True, exist_ok=True)
            return 0, "", ""

        monkeypatch.setattr(rk, "_run_git", fake_run_git)
        mgr = RepoSearchManager(RepoCacheManager(cache_dir=str(tmp_path / "c")))
        assert await mgr._ensure_repo_cloned(OWNER, NAME) is not None
        assert calls == [("clone", None, True)]


# ===================================================================
# Council round 6: cleanup fails closed; one clone lock; row re-check
# ===================================================================


class TestRound6:
    async def test_strict_invalidation_raises_on_failure(self, tmp_path, monkeypatch):
        from pathlib import Path as _P

        from app.repo_cache import RepoCacheManager
        cache = RepoCacheManager(cache_dir=str(tmp_path / "c"))
        await cache.set_overview(OWNER, NAME, {"formatted_output": "x"})
        real_unlink = _P.unlink

        def boom(self, *a, **k):
            if "overview" in str(self):
                raise PermissionError("locked")
            return real_unlink(self, *a, **k)

        monkeypatch.setattr(_P, "unlink", boom)
        with pytest.raises(OSError):
            await cache.invalidate_repo(OWNER, NAME, strict=True)
        await cache.invalidate_repo(OWNER, NAME)  # non-strict only logs

    async def test_cleanup_failure_is_logged_and_raised(self, knowledge, caplog):
        knowledge.cache.invalidate_repo = AsyncMock(side_effect=OSError("disk"))
        with pytest.raises(OSError):
            await knowledge._clear_before_public(OWNER, NAME, "deadbeef", drop_index_clone=False)
        assert "stays restricted" in caplog.text

    async def test_rmtree_strict_waits_for_worker_on_cancel(self, tmp_path, monkeypatch):
        import shutil
        import threading
        started, release, finished = threading.Event(), threading.Event(), threading.Event()

        def slow_rmtree(path):
            started.set()
            release.wait()  # only the test ends the worker (#132 review)
            finished.set()

        monkeypatch.setattr(shutil, "rmtree", slow_rmtree)
        target = tmp_path / "gone"
        task = asyncio.create_task(rk._rmtree_strict(target))
        try:
            await _wait_started(started, task, release=release)
            task.cancel()
            await asyncio.sleep(0.05)
            assert not task.done()  # still waiting for the worker
        finally:
            release.set()
            (result,) = await asyncio.wait_for(
                asyncio.gather(task, return_exceptions=True), timeout=5.0
            )
        assert isinstance(result, asyncio.CancelledError)
        assert finished.is_set()

    async def test_index_holds_one_lock_from_clone_to_index(self, auth_db, knowledge, server_token, tmp_path):
        lock = rk._CLONE_LOCKS.setdefault(f"{OWNER}/{NAME}".lower(), asyncio.Lock())
        held = []

        async def clone(owner, repo, token=None):
            held.append(lock.locked())
            return tmp_path

        async def sha(path):
            held.append(lock.locked())
            return "deadbeef" * 5

        knowledge._clone_repository_unlocked = clone
        knowledge._get_commit_sha = sha
        fake, _ = _scripted([({"private": True, "id": 7}, 200)])
        knowledge._get_repo_json = fake
        await knowledge.index_repository(URL, guild_id="1")
        assert held == [True, True]

    async def test_missing_head_indexes_nothing(self, auth_db, knowledge, server_token, tmp_path):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME)
        await _seed_index(auth_db, repo_id)
        knowledge._clone_repository_unlocked = AsyncMock(return_value=tmp_path)
        knowledge._get_commit_sha = AsyncMock(return_value="")
        with pytest.raises(RuntimeError, match="nothing was indexed"):
            await knowledge.index_repository(URL, guild_id="1", force_refresh=True)
        assert await _index_counts(auth_db, repo_id) == (1, 1, 1, 2)

    async def test_row_changed_during_index_aborts(self, auth_db, knowledge, server_token, tmp_path):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME)
        await _seed_index(auth_db, repo_id)
        knowledge._clone_repository_unlocked = AsyncMock(return_value=tmp_path)
        knowledge._get_commit_sha = AsyncMock(return_value="deadbeef")
        real_get = knowledge.get_repository
        calls = {"n": 0}

        async def get_repository(url, guild_id=None):
            calls["n"] += 1
            row = await real_get(url, guild_id)
            if calls["n"] == 2:
                # Another writer changes the row after the index re-read it
                # and before its write transaction (BEGIN IMMEDIATE keeps
                # everyone else out once that transaction has begun).
                await _set_row(auth_db, repo_id, False, "public", {})
            return row

        knowledge.get_repository = get_repository
        fake, _ = _scripted([({"private": True, "id": 7}, 200)])
        knowledge._get_repo_json = fake
        with pytest.raises(RuntimeError, match="changed while"):
            await knowledge.index_repository(URL, guild_id="1", force_refresh=True)
        assert await _index_counts(auth_db, repo_id) == (1, 1, 1, 2)

    async def test_failed_lookup_keeps_stored_metadata(self, auth_db, knowledge, no_token, tmp_path):
        await _insert_repo(
            auth_db, URL, OWNER, NAME,
            metadata_json=json.dumps({"id": 5, "description": "retro", "private": True,
                                      "visibility_verified": True}),
        )
        # The checkout is known to be id 5's, so the stored id still names it.
        (tmp_path / ".git").mkdir()
        (tmp_path / ".git" / rk.CHECKOUT_ID_FILE).write_text("5\n", encoding="ascii")
        knowledge._clone_repository_unlocked = AsyncMock(return_value=tmp_path)
        knowledge._get_commit_sha = AsyncMock(return_value="deadbeef")
        fake, _ = _scripted([(None, 503)])
        knowledge._get_repo_json = fake
        info = await knowledge.index_repository(URL, guild_id="1", force_refresh=True)
        assert info.metadata["id"] == 5 and info.metadata["description"] == "retro"
        assert info.metadata["visibility_verified"] is False and info.is_private is True

    async def test_drop_search_clone_removes_current_and_legacy(self, knowledge, tmp_path):
        knowledge.cache.cache_dir = tmp_path / "cache"
        paths = [tmp_path / "cache" / d / OWNER / NAME for d in (rk.SEARCH_CLONE_DIR, "repos")]
        for path in paths:
            path.mkdir(parents=True)
        await knowledge._drop_search_clone(OWNER, NAME)
        assert not any(path.exists() for path in paths)

    async def test_drop_search_clone_finds_the_lowercased_checkout(self, knowledge, tmp_path):
        # Round 35: the search checkout is keyed by the lowercased owner/repo,
        # so cleanup given another spelling must still remove it.
        from app.repo_search import search_clone_path
        knowledge.cache.cache_dir = tmp_path / "cache"
        checkout = search_clone_path(tmp_path / "cache", "Some-Owner", "Mixed-Case")
        checkout.mkdir(parents=True)
        await knowledge._drop_search_clone("Some-Owner", "Mixed-Case")
        assert not checkout.exists()
        assert checkout.parts[-2:] == ("some-owner", "mixed-case")

    async def test_search_never_reads_the_legacy_clone_folder(self, tmp_path, monkeypatch):
        from app.repo_cache import RepoCacheManager
        from app.repo_search import RepoSearchManager
        legacy = tmp_path / "c" / "repos" / OWNER / NAME
        legacy.mkdir(parents=True)

        async def fake_run_git(args, *, token=None, timeout=60, anonymous=False):
            Path(args[-1]).mkdir(parents=True, exist_ok=True)
            return 0, "", ""

        monkeypatch.setattr(rk, "_run_git", fake_run_git)
        mgr = RepoSearchManager(RepoCacheManager(cache_dir=str(tmp_path / "c")))
        path = await mgr._ensure_repo_cloned(OWNER, NAME)
        assert rk.SEARCH_CLONE_DIR in path.parts and path != legacy


# ===================================================================
# Council round 7: no listing error, casing or second cancel slips past
# ===================================================================


class TestRound7:
    async def test_first_public_row_clears_shared_caches(self, auth_db, knowledge, no_token, tmp_path):
        knowledge._clone_repository_unlocked = AsyncMock(return_value=tmp_path)
        knowledge._get_commit_sha = AsyncMock(return_value="deadbeef")
        fake, _ = _scripted([({"private": False, "id": 5}, 200)])
        knowledge._get_repo_json = fake
        info = await knowledge.index_repository(URL, guild_id="1")
        assert info.is_private is False
        knowledge.cache.invalidate_repo.assert_awaited_once_with(OWNER, NAME, strict=True)

    async def test_unreadable_cache_directory_fails_strict(self, tmp_path, monkeypatch):
        import app.repo_cache as rc
        cache = rc.RepoCacheManager(cache_dir=str(tmp_path / "c"))
        await cache.set_file_content(OWNER, NAME, "a.py", "x")
        real_scandir = rc.os.scandir

        def scandir(path):
            if str(path).endswith("files"):
                raise PermissionError("denied")
            return real_scandir(path)

        monkeypatch.setattr(rc.os, "scandir", scandir)
        with pytest.raises(OSError):
            await cache.invalidate_repo(OWNER, NAME, strict=True)

    async def test_invalidation_ignores_name_casing(self, tmp_path):
        from app.repo_cache import RepoCacheManager
        cache = RepoCacheManager(cache_dir=str(tmp_path / "c"))
        await cache.set_overview(OWNER.upper(), NAME.upper(), {"formatted_output": "x"})
        await cache.set_file_content(OWNER.upper(), NAME.upper(), "a.py", "secret")
        await cache.invalidate_repo(OWNER.lower(), NAME.lower(), strict=True)
        left = [p for p in (tmp_path / "c").rglob("*") if p.is_file()]
        assert left == []

    async def test_second_cancel_still_waits_for_worker(self, tmp_path, monkeypatch):
        import shutil
        import threading
        started, release, finished = threading.Event(), threading.Event(), threading.Event()

        def slow_rmtree(path):
            started.set()
            release.wait()  # only the test ends the worker (#132 review)
            finished.set()

        monkeypatch.setattr(shutil, "rmtree", slow_rmtree)
        task = asyncio.create_task(rk._rmtree_strict(tmp_path / "gone"))
        try:
            await _wait_started(started, task, release=release)
            task.cancel()
            await asyncio.sleep(0.05)
            task.cancel()
            await asyncio.sleep(0.05)
            assert not task.done()
        finally:
            release.set()
            (result,) = await asyncio.wait_for(
                asyncio.gather(task, return_exceptions=True), timeout=5.0
            )
        assert isinstance(result, asyncio.CancelledError)
        assert finished.is_set()

    async def test_heal_skips_a_row_whose_cleanup_fails(self, auth_db, knowledge, no_token):
        first = await _insert_repo(auth_db, URL, OWNER, NAME)
        second = await _insert_repo(auth_db, URL, OWNER, NAME, guild_id="2")
        calls = []

        async def refresh(info):
            calls.append(info.id)
            if info.id == first:
                raise OSError("cache locked")
            return info, 200

        knowledge.refresh_visibility = refresh
        summary = await knowledge.heal_unverified_visibility(delay_seconds=0)
        assert calls == [first, second]
        assert summary["cleanup_failed"] == 1 and summary["stopped_on"] is None

    async def test_remove_keeps_a_clone_another_guild_uses(self, auth_db, knowledge, tmp_path):
        mine = await _insert_repo(auth_db, URL, OWNER, NAME)
        theirs = await _insert_repo(auth_db, URL, OWNER, NAME, guild_id="2")
        clone = knowledge._safe_clone_path(OWNER, NAME)
        clone.mkdir(parents=True)
        await knowledge.remove_repository(mine)
        assert clone.exists()
        await knowledge.remove_repository(theirs)
        assert not clone.exists()

    def test_row_identity_covers_metadata(self):
        from types import SimpleNamespace
        row = SimpleNamespace(id=1, is_private=True, access_level="private_filtered",
                              commit_sha="a", metadata={"id": 5})
        changed = SimpleNamespace(**{**vars(row), "metadata": {"id": 5, "description": "x"}})
        assert rk._row_identity(row) != rk._row_identity(changed)

    async def test_failed_search_clone_leaves_nothing_reusable(self, tmp_path, monkeypatch):
        from app.repo_cache import RepoCacheManager
        from app.repo_search import RepoSearchManager

        from app.repo_search import search_clone_path

        destinations = []

        async def half_clone(args, *, token=None, timeout=60, anonymous=False):
            target = Path(args[-1])
            destinations.append(target)
            (target / ".git").mkdir(parents=True)  # git sets origin first
            return 128, "", "timed out"

        monkeypatch.setattr(rk, "_run_git", half_clone)
        mgr = RepoSearchManager(RepoCacheManager(cache_dir=str(tmp_path / "c")))
        assert await mgr._ensure_repo_cloned(OWNER, NAME) is None
        # The fake ran, and neither the directory it was given (the staging
        # checkout) nor the canonical final checkout is left (#132 review).
        assert destinations, "the fake clone never ran"
        for target in destinations:
            assert not target.exists(), target
        assert not search_clone_path(tmp_path / "c", OWNER, NAME).exists()

    async def test_search_clone_moves_into_place_on_success(self, tmp_path, monkeypatch):
        from app.repo_cache import RepoCacheManager
        from app.repo_search import RepoSearchManager

        async def clone(args, *, token=None, timeout=60, anonymous=False):
            (Path(args[-1]) / ".git").mkdir(parents=True)
            return 0, "", ""

        monkeypatch.setattr(rk, "_run_git", clone)
        mgr = RepoSearchManager(RepoCacheManager(cache_dir=str(tmp_path / "c")))
        path = await mgr._ensure_repo_cloned(OWNER, NAME)
        assert path is not None and (path / ".git").is_dir()
        staging = tmp_path / "c" / f"{rk.SEARCH_CLONE_DIR}.staging"
        # The clone stages under the lowercased owner/name (#132 review)
        assert not (staging / OWNER.lower() / NAME.lower()).exists()


# ===================================================================
# Round 8 (CodeRabbit and council on #132): public rows are read
# anonymously, anonymous-proof marker and migration, real rebuild,
# uncached re-checks, staging root, decode status
# ===================================================================


class _RoutedSession:
    """aiohttp.ClientSession stand-in that answers by URL suffix, token or not."""

    def __init__(self, routes, calls):
        self._routes, self._calls = routes, calls

    def __call__(self, *a, **k):
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def get(self, url, headers=None, **kwargs):
        self._calls.append((url, dict(headers or {})))
        for suffix, resp in self._routes:
            if url.endswith(suffix):
                return resp
        return _Resp(404)


@pytest.fixture
def tool_cache(monkeypatch):
    import app.tools as tools_mod
    cache = MagicMock()
    cache.get_overview = AsyncMock(return_value=None)
    cache.set_overview = AsyncMock()
    cache.get_file_content = AsyncMock(return_value=None)
    cache.set_file_content = AsyncMock()
    monkeypatch.setattr(tools_mod, "get_cache_manager", lambda: cache)
    return cache


class TestPublicRowsReadAnonymously:
    async def _public_row(self, auth_db):
        return await _insert_repo(
            auth_db, URL, OWNER, NAME, guild_id=None, is_private=False, access_level="public",
            metadata_json=json.dumps({"private": False, "visibility_verified": True}),
        )

    async def test_overview_sends_no_token(self, auth_db, tool_cache, monkeypatch):
        import aiohttp

        import app.tools as tools_mod
        await self._public_row(auth_db)
        monkeypatch.setenv("GITHUB_TOKEN", TOKEN)
        calls = []
        routes = [(f"/repos/{OWNER}/{NAME}", _Resp(200, {"private": False, "description": "d"}))]
        monkeypatch.setattr(aiohttp, "ClientSession", _RoutedSession(routes, calls))
        out = await tools_mod.fetch_github_info(f"{OWNER}/{NAME}", guild_id="1", user_id="42")
        assert "d" in out
        assert calls and all("Authorization" not in h for _, h in calls)

    async def test_file_read_sends_no_token(self, auth_db, tool_cache, monkeypatch):
        import aiohttp

        import app.tools as tools_mod
        await self._public_row(auth_db)
        monkeypatch.setenv("GITHUB_TOKEN", TOKEN)
        calls = []
        body = {"type": "file", "size": 10, "sha": "abc",
                "content": base64.b64encode(b"x = 1\n").decode()}
        monkeypatch.setattr(aiohttp, "ClientSession",
                            _RoutedSession([("/contents/main.py", _Resp(200, body))], calls))
        out = await tools_mod.get_github_file_content(f"{OWNER}/{NAME}", "main.py",
                                                      guild_id="1", user_id="42")
        assert "x = 1" in out
        assert [h.get("Authorization") for _, h in calls] == [None]

    async def test_granted_private_row_still_uses_token(self, auth_db, tool_cache, monkeypatch):
        import aiohttp

        import app.tools as tools_mod
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME, guild_id=None,
                                     metadata_json=json.dumps({"id": 5}))
        await auth_db.set_repo_access(repo_id, "42", "full", granted_by="1")
        # Whichever way the server token is resolved, it is TOKEN: an
        # owner-specific token in the developer's environment must not
        # change the header checked below (#132 review).
        import app.github_issues as gh_issues
        monkeypatch.setenv("GITHUB_TOKEN", TOKEN)
        monkeypatch.delenv("GITHUB_TOKEN_CL", raising=False)
        monkeypatch.delenv("GITHUB_TOKEN_PE", raising=False)
        monkeypatch.setattr(gh_issues, "resolve_github_token", lambda repo=None: TOKEN)
        monkeypatch.setattr(tools_mod, "resolve_github_token", lambda repo=None: TOKEN,
                            raising=False)
        calls = []
        body = {"type": "file", "size": 10, "sha": "abc",
                "content": base64.b64encode(b"y = 2\n").decode()}
        monkeypatch.setattr(aiohttp, "ClientSession",
                            _RoutedSession([("/contents/main.py", _Resp(200, body))], calls))
        await tools_mod.get_github_file_content(f"{OWNER}/{NAME}", "main.py",
                                                guild_id="1", user_id="42")
        assert [h.get("Authorization") for _, h in calls] == [f"token {TOKEN}"]
        assert [u for u, _ in calls] == [
            "https://api.github.com/repositories/5/contents/main.py"]

    async def test_vanished_public_repo_is_denied_and_demoted(
        self, auth_db, tool_cache, monkeypatch
    ):
        import aiohttp

        import app.tools as tools_mod
        from app.repo_metadata import PUBLIC_PROOF_KEY, PUBLIC_PROOF_VALUE
        repo_id = await _insert_repo(
            auth_db, URL, OWNER, NAME, guild_id=None, is_private=False, access_level="public",
            metadata_json=json.dumps({"private": False, "visibility_verified": True, "id": 5,
                                      PUBLIC_PROOF_KEY: PUBLIC_PROOF_VALUE}),
        )
        calls = []
        monkeypatch.setattr(aiohttp, "ClientSession", _RoutedSession([], calls))  # all 404
        with pytest.raises(tools_mod.ToolExecutionError, match="no longer publicly available"):
            await tools_mod.fetch_github_info(f"{OWNER}/{NAME}", guild_id="1", user_id="42")
        is_private, level, meta, _ = await _row(auth_db, repo_id)
        assert (is_private, level) == (1, "private_filtered")
        assert len(meta.pop("visibility_version")) == 32
        assert meta == {"private": True, "visibility_verified": False, "id": 5}
        tool_cache.set_overview.assert_not_awaited()

    async def test_demotion_survives_corrupt_metadata(self, auth_db):
        import app.tools as tools_mod
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME, guild_id=None, is_private=False,
                                     access_level="public", metadata_json="not json")
        async with auth_db.get_connection() as db:
            async with db.execute("SELECT commit_sha, indexed_at, last_updated FROM repo_index "
                                  "WHERE id = ?", (repo_id,)) as cur:
                version = await cur.fetchone()
            await db.execute(tools_mod._DEMOTE_PUBLIC_ROW_SQL, (repo_id, *version, None))
            await db.commit()
        is_private, level, meta, extra = await _row(auth_db, repo_id)
        assert len(meta.pop("visibility_version")) == 32
        assert (is_private, level, meta, extra) == (
            1, "private_filtered", {"private": True, "visibility_verified": False}, None)

    async def test_public_search_never_uses_the_api(self, monkeypatch):
        from app.repo_search import RepoSearchManager, SearchResponse
        mgr = RepoSearchManager(MagicMock(), github_token="tok")
        mgr._search_via_github_api = AsyncMock(side_effect=AssertionError("token search"))
        local = MagicMock(spec=SearchResponse)
        mgr._search_via_ripgrep = AsyncMock(return_value=local)
        out = await mgr.search_codebase(OWNER, NAME, "q", use_cache=False, require_public=True)
        assert out is local

    async def test_granted_search_may_use_the_api(self):
        from app.repo_search import RepoSearchManager, SearchResponse
        mgr = RepoSearchManager(MagicMock(), github_token="tok")
        api = MagicMock(spec=SearchResponse)
        mgr._search_via_github_api = AsyncMock(return_value=api)
        out = await mgr.search_codebase(OWNER, NAME, "q", use_cache=False)
        assert out is api

    async def test_search_tool_marks_public_rows(self, auth_db, monkeypatch):
        import app.repo_search as rs
        import app.tools as tools_mod
        await self._public_row(auth_db)
        seen = {}

        class _Mgr:
            def __init__(self, cache):
                pass

            async def search_codebase(self, **kw):
                seen.update(kw)
                raise RuntimeError("stop")

        monkeypatch.setattr(rs, "RepoSearchManager", _Mgr)
        monkeypatch.setattr(tools_mod, "get_cache_manager", lambda: MagicMock())
        with pytest.raises(tools_mod.ToolExecutionError):
            await tools_mod.search_repository(f"{OWNER}/{NAME}", "loop", guild_id="1", user_id="42")
        assert seen["require_public"] is True


class TestPublicProofMarker:
    async def test_migration_demotes_unproven_public_rows(self, auth_db):
        from app.repo_metadata import PUBLIC_PROOF_KEY, PUBLIC_PROOF_VALUE
        unproven = await _insert_repo(auth_db, URL, OWNER, NAME, is_private=False,
                                      access_level="public",
                                      metadata_json=json.dumps({"visibility_verified": True,
                                                                "visibility_check_failed": {}}))
        proven = await _insert_repo(auth_db, URL + "2", OWNER, NAME + "2", is_private=False,
                                    access_level="public",
                                    metadata_json=json.dumps({"visibility_verified": True,
                                                              PUBLIC_PROOF_KEY: PUBLIC_PROOF_VALUE,
                                                              "id": 5}))
        # A complete proof needs the GitHub id and the indexed commit
        # ("deadbeef", set by _insert_repo) as well as the marker (#132 review).
        async with auth_db.get_connection() as db:
            await auth_db._migrate_repo_index_visibility(db)
        is_private, level, meta, _ = await _row(auth_db, unproven)
        assert (is_private, level) == (1, "private_filtered")
        assert meta["visibility_verified"] is False and meta["private"] is True
        assert "visibility_check_failed" not in meta
        assert (await _row(auth_db, proven))[:2] == (0, "public")

    async def test_proven_refresh_sets_marker(self, auth_db, knowledge, no_token):
        from app.repo_metadata import PUBLIC_PROOF_KEY, PUBLIC_PROOF_VALUE
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME, metadata_json=json.dumps({"id": 5}))
        knowledge._drop_unproven_clone = AsyncMock()
        fake, _ = _scripted([({"private": False, "id": 5}, 200)])
        knowledge._get_repo_json = fake
        updated, _ = await knowledge.refresh_visibility(await knowledge.get_repository_by_id(repo_id))
        assert updated.metadata[PUBLIC_PROOF_KEY] == PUBLIC_PROOF_VALUE

    async def test_private_refresh_drops_marker(self, auth_db, knowledge, server_token):
        from app.repo_metadata import PUBLIC_PROOF_KEY, PUBLIC_PROOF_VALUE
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME, is_private=False,
                                     access_level="public",
                                     metadata_json=json.dumps({"id": 5, "visibility_verified": True,
                                                               PUBLIC_PROOF_KEY: PUBLIC_PROOF_VALUE}))
        fake, _ = _scripted([({"private": True, "id": 5}, 200)])
        knowledge._get_repo_json = fake
        updated, _ = await knowledge.refresh_visibility(await knowledge.get_repository_by_id(repo_id))
        assert updated.is_private is True
        assert PUBLIC_PROOF_KEY not in updated.metadata

    async def test_migrated_row_proven_later_is_purged(self, auth_db, knowledge, no_token):
        # The old index may hold entries from earlier private revisions that
        # the proof of the current commit does not cover.
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME, is_private=False,
                                     access_level="public",
                                     metadata_json=json.dumps({"id": 5, "visibility_verified": True}))
        await _seed_index(auth_db, repo_id)
        async with auth_db.get_connection() as db:
            await auth_db._migrate_repo_index_visibility(db)
        knowledge._drop_unproven_clone = AsyncMock()
        fake, _ = _scripted([({"private": False, "id": 5}, 200)])
        knowledge._get_repo_json = fake
        updated, _ = await knowledge.refresh_visibility(await knowledge.get_repository_by_id(repo_id))
        assert updated.is_private is False
        assert await _index_counts(auth_db, repo_id) == (0, 0, 0, 0)
        assert updated.metadata["visibility_reindex_needed"] is True


class TestRebuildAndFreshChecks:
    async def test_refresh_ignores_cached_public_metadata(self, auth_db, knowledge, server_token):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME, is_private=False,
                                     access_level="public",
                                     metadata_json=json.dumps({"id": 5, "visibility_verified": True}))
        knowledge.cache.get_metadata = AsyncMock(
            return_value={"private": False, "visibility_verified": True, "id": 5}
        )
        fake, calls = _scripted([({"private": True, "id": 5}, 200)])
        knowledge._get_repo_json = fake
        updated, _ = await knowledge.refresh_visibility(await knowledge.get_repository_by_id(repo_id))
        assert calls, "the re-check must ask GitHub"
        assert updated.is_private is True and updated.metadata["visibility_verified"] is True
        knowledge.cache.get_metadata.assert_not_awaited()
        knowledge.cache.set_metadata.assert_awaited_with(OWNER, NAME, {"visibility_verified": False})

    async def test_reclone_deletes_the_old_clone_first(self, auth_db, knowledge, no_token, tmp_path):
        clone = knowledge._safe_clone_path(OWNER, NAME)
        (clone / ".git").mkdir(parents=True)
        (clone / "stale.txt").write_text("old", encoding="utf-8")
        order = []

        async def clone_fresh(owner, repo, token=None):
            order.append(clone.exists())
            raise RuntimeError("cloned")

        knowledge._clone_repository_unlocked = clone_fresh
        with pytest.raises(RuntimeError, match="cloned"):
            await knowledge.index_repository(URL, guild_id="1", reclone=True)
        assert order == [False]

    async def test_reclone_rebuilds_an_indexed_row(self, auth_db, knowledge, no_token):
        await _insert_repo(auth_db, URL, OWNER, NAME, is_private=False, access_level="public",
                           metadata_json=json.dumps({"visibility_verified": True,
                                                     "public_proof": "anonymous-commit"}))
        knowledge._clone_repository_unlocked = AsyncMock(side_effect=RuntimeError("cloned"))
        with pytest.raises(RuntimeError, match="cloned"):
            await knowledge.index_repository(URL, guild_id="1", reclone=True)

    def test_repo_index_command_rebuild_reclones(self):
        import inspect

        import app.discord_client as dc
        src = inspect.getsource(dc)
        assert "rebuild: bool = False" in src
        assert "reclone=rebuild" in src


class TestRound8Misc:
    def test_metadata_parse_survives_deep_nesting(self):
        from app.repo_metadata import parse_metadata_json
        assert parse_metadata_json("[" * 100000 + "]" * 100000) == {}

    async def test_undecodable_metadata_keeps_http_status(self, knowledge, monkeypatch):
        import aiohttp

        class _BadJson(_Resp):
            async def json(self):
                raise ValueError("not json")

        monkeypatch.setattr(aiohttp, "ClientSession",
                            _RoutedSession([(f"/repos/{OWNER}/{NAME}", _BadJson(200))], []))
        assert await RepositoryKnowledge._get_repo_json(knowledge, OWNER, NAME, {}) == (None, 200)

    def test_repo_url_scheme_is_case_insensitive(self):
        from app.tools import validate_repo_url
        assert validate_repo_url(f"HTTPS://GitHub.com/{OWNER}/{NAME}") == (OWNER, NAME)
        assert validate_repo_url("http-tools/widget") == ("http-tools", "widget")

    async def test_index_fast_path_reads_row_under_clone_lock(self, auth_db, knowledge, no_token):
        await _insert_repo(auth_db, URL, OWNER, NAME, is_private=False, access_level="public",
                           metadata_json=json.dumps({"visibility_verified": True}))
        lock = rk._CLONE_LOCKS.setdefault(f"{OWNER}/{NAME}".lower(), asyncio.Lock())
        real_get = knowledge.get_repository
        held = []

        async def spy(*a, **k):
            held.append(lock.locked())
            return await real_get(*a, **k)

        knowledge.get_repository = spy
        await knowledge.index_repository(URL, guild_id="1")
        assert held and held[0] is True


class TestSecondCouncilPass:
    async def test_stale_search_clone_is_recloned(self, tmp_path, monkeypatch):
        import os

        import app.repo_search as rs
        from app.repo_cache import RepoCacheManager
        from app.repo_search import RepoSearchManager

        clones = []

        async def clone(args, *, token=None, timeout=60, anonymous=False):
            clones.append(args[-1])
            (Path(args[-1]) / ".git").mkdir(parents=True)
            return 0, "", ""

        monkeypatch.setattr(rk, "_run_git", clone)
        mgr = RepoSearchManager(RepoCacheManager(cache_dir=str(tmp_path / "c")))
        mgr._verify_clone_origin = AsyncMock(return_value=True)
        path = await mgr._ensure_repo_cloned(OWNER, NAME)
        assert await mgr._ensure_repo_cloned(OWNER, NAME) == path and len(clones) == 1
        old = path.stat().st_mtime - rs.SEARCH_CLONE_MAX_AGE_SECONDS - 60
        os.utime(path, (old, old))
        assert await mgr._ensure_repo_cloned(OWNER, NAME) == path and len(clones) == 2

    async def test_search_without_ripgrep_uses_builtin(self, tmp_path, monkeypatch):
        from app.repo_search import RepoSearchManager
        (tmp_path / "src").mkdir()
        (tmp_path / "src" / "a.py").write_text("x = 1\ndef Loop():\n    pass\n", encoding="utf-8")
        (tmp_path / "b.bin").write_bytes(b"loop\0\0")
        (tmp_path / ".git").mkdir()
        (tmp_path / ".git" / "loop.txt").write_text("loop", encoding="utf-8")
        import app.repo_search as rs
        from app.repo_cache import RepoCacheManager
        mgr = RepoSearchManager(RepoCacheManager(cache_dir=str(tmp_path / "c")))
        mgr._ensure_repo_cloned_locked = AsyncMock(return_value=tmp_path)
        monkeypatch.setattr(rs.shutil, "which", lambda name: None)
        out = await mgr._search_via_ripgrep(OWNER, NAME, "loop", "*.py", 5, 1)
        assert out.search_method == "local_builtin"
        assert [(r.file_path, r.line_number) for r in out.results] == [("src/a.py", 2)]
        assert out.results[0].context_before == ["x = 1"]

    async def test_ripgrep_failure_raises_instead_of_empty(self, tmp_path, monkeypatch):
        from app.repo_search import RepoSearchManager
        import app.repo_search as rs
        from app.repo_cache import RepoCacheManager
        mgr = RepoSearchManager(RepoCacheManager(cache_dir=str(tmp_path / "c")))
        mgr._ensure_repo_cloned_locked = AsyncMock(return_value=tmp_path)
        monkeypatch.setattr(rs.shutil, "which", lambda name: "rg")

        class _Proc:
            returncode = 2

            def __init__(self):
                self.stdout, self.stderr = asyncio.StreamReader(), asyncio.StreamReader()
                self.stdout.feed_eof()
                self.stderr.feed_data(b"regex parse error")
                self.stderr.feed_eof()

            async def wait(self):
                return self.returncode

        async def bad_rg(*a, **k):
            return _Proc()

        monkeypatch.setattr(asyncio, "create_subprocess_exec", bad_rg)
        with pytest.raises(RuntimeError, match="Local repository search failed"):
            await mgr._search_via_ripgrep(OWNER, NAME, "(", "*", 5, 1)

    async def test_forced_public_reindex_clears_search_clone_and_caches(
        self, auth_db, knowledge, no_token, tmp_path
    ):
        await _insert_repo(auth_db, URL, OWNER, NAME, is_private=False, access_level="public",
                           metadata_json=json.dumps({"visibility_verified": True, "id": 7,
                                                     "public_proof": "anonymous-commit"}))
        knowledge._clone_repository_unlocked = AsyncMock(return_value=tmp_path)
        knowledge._get_commit_sha = AsyncMock(return_value="deadbeef")
        knowledge._clear_before_public = AsyncMock()
        fake, _ = _scripted([({"private": False, "id": 7}, 200)])
        knowledge._get_repo_json = fake
        await knowledge.index_repository(URL, guild_id="1", indexing_mode="docs_only",
                                         force_refresh=True)
        knowledge._clear_before_public.assert_awaited_once()

    async def test_failed_fresh_lookup_replaces_cached_public_entry(self, knowledge, no_token):
        fake, _ = _scripted([(None, 404)])
        knowledge._get_repo_json = fake
        meta, status = await knowledge._fetch_repo_metadata_with_status(
            OWNER, NAME, use_cache=False)
        assert status == 404 and not meta.get("visibility_verified")
        knowledge.cache.set_metadata.assert_awaited_with(OWNER, NAME, {"visibility_verified": False})

    async def test_failed_reindex_lookup_drops_stale_failure_record(
        self, auth_db, knowledge, no_token, tmp_path
    ):
        repo_id = await _insert_repo(
            auth_db, URL, OWNER, NAME,
            metadata_json=json.dumps({"id": 7, "visibility_check_failed": {
                "at": "2026-01-01T00:00:00", "status": 404, "definite": True,
                "reason": "indexed commit is not publicly reachable (HTTP 404)"}}))
        knowledge._clone_repository_unlocked = AsyncMock(return_value=tmp_path)
        knowledge._get_commit_sha = AsyncMock(return_value="deadbeef")
        fake, _ = _scripted([(None, 0), (None, 0)])
        knowledge._get_repo_json = fake
        await knowledge.index_repository(URL, guild_id="1", indexing_mode="docs_only",
                                         force_refresh=True)
        _p, _l, meta, _ = await _row(auth_db, repo_id)
        assert "commit" not in (meta.get("visibility_check_failed") or {}).get("reason", "")


class TestThirdCouncilPass:
    async def test_builtin_search_is_literal(self, tmp_path):
        from app.repo_search import RepoSearchManager
        (tmp_path / "a.txt").write_text("a" * 40 + "!\nx(a+)+$y\n", encoding="utf-8")
        hits = RepoSearchManager._search_files_python(tmp_path, "(A+)+$", "*", 5, 0)
        assert [(h.file_path, h.line_number) for h in hits] == [("a.txt", 2)]

    async def test_rg_query_and_glob_cannot_be_options(self, tmp_path, monkeypatch):
        import app.repo_search as rs
        from app.repo_cache import RepoCacheManager
        from app.repo_search import RepoSearchManager
        mgr = RepoSearchManager(RepoCacheManager(cache_dir=str(tmp_path / "c")))
        mgr._ensure_repo_cloned_locked = AsyncMock(return_value=tmp_path)
        monkeypatch.setattr(rs.shutil, "which", lambda name: "rg")
        seen = []

        class _Proc:
            returncode = 1

            def __init__(self):
                self.stdout, self.stderr = asyncio.StreamReader(), asyncio.StreamReader()
                self.stdout.feed_eof()
                self.stderr.feed_eof()

            async def wait(self):
                return self.returncode

        async def fake_exec(*args, **kw):
            seen.extend(args)
            return _Proc()

        monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
        await mgr._search_via_ripgrep(OWNER, NAME, "-f/etc/passwd", "--no-ignore", 5, 1)
        assert "--regexp=-f/etc/passwd" in seen and "--glob=--no-ignore" in seen
        assert "-f/etc/passwd" not in seen and seen[-2:] == ["--", "."]

    async def test_search_holds_clone_lock_while_reading(self, tmp_path, monkeypatch):
        from app.repo_cache import RepoCacheManager
        from app.repo_search import RepoSearchManager
        mgr = RepoSearchManager(RepoCacheManager(cache_dir=str(tmp_path / "c")))
        mgr._ensure_repo_cloned_locked = AsyncMock(return_value=tmp_path)
        lock = rk.search_clone_lock(OWNER, NAME)
        held = []

        async def search(*a, **k):
            held.append(lock.locked())
            return "done"

        mgr._search_checkout = search
        assert await mgr._search_via_ripgrep(OWNER, NAME, "q", "*", 5, 1) == "done"
        assert held == [True]

    async def test_missing_checkout_raises(self, tmp_path):
        from app.repo_cache import RepoCacheManager
        from app.repo_search import RepoSearchManager
        mgr = RepoSearchManager(RepoCacheManager(cache_dir=str(tmp_path / "c")))
        mgr._ensure_repo_cloned_locked = AsyncMock(return_value=tmp_path / "gone")
        with pytest.raises(RuntimeError, match="Failed to clone"):
            await mgr._search_via_ripgrep(OWNER, NAME, "q", "*", 5, 1)

    async def test_symbol_read_needs_the_authorized_row_state(self, auth_db, knowledge):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME, is_private=False,
                                     access_level="public")
        await _seed_index(auth_db, repo_id)
        assert len(await knowledge.search_symbols(repo_id, commit_sha="deadbeef",
                                                  require_public=True)) == 1
        # A rebuild that changed the commit, or made the row private, since
        # the caller authorized: nothing comes back.
        assert await knowledge.search_symbols(repo_id, commit_sha="cafef00d") == []
        await _set_row(auth_db, repo_id, True, "private_filtered", {})
        assert await knowledge.search_symbols(repo_id, require_public=True) == []

    async def test_symbol_tool_passes_authorized_state(self, auth_db, monkeypatch):
        import app.tools as tools_mod
        await _insert_repo(auth_db, URL, OWNER, NAME, guild_id=None, is_private=False,
                           access_level="public")
        seen = {}

        class _Knowledge:
            async def search_symbols(self, **kw):
                seen.update(kw)
                return []

        async def fake_get_repo_knowledge(self):
            return _Knowledge()

        monkeypatch.setattr(Storage, "get_repo_knowledge", fake_get_repo_knowledge)
        await tools_mod.list_repository_symbols(f"{OWNER}/{NAME}", guild_id="1", user_id="42")
        assert seen["commit_sha"] == "deadbeef" and seen["require_public"] is True


class TestFourthCouncilPass:
    async def test_granted_rows_use_api_for_every_search_type(self):
        from app.repo_search import RepoSearchManager, SearchResponse
        mgr = RepoSearchManager(MagicMock(), github_token="tok")
        api = MagicMock(spec=SearchResponse)
        mgr._search_via_github_api = AsyncMock(return_value=api)
        mgr._search_via_ripgrep = AsyncMock(side_effect=AssertionError("anonymous clone"))
        for kind in ("code", "docs", "symbols"):
            assert await mgr.search_codebase(OWNER, NAME, "q", search_type=kind,
                                             use_cache=False) is api

    def test_builtin_glob_handles_double_star(self):
        from app.repo_search import _glob_matches
        assert _glob_matches("src/main.ts", "src/**/*.ts")
        assert _glob_matches("src/a/b/main.ts", "src/**/*.ts")
        assert not _glob_matches("lib/main.ts", "src/**/*.ts")
        assert _glob_matches("deep/dir/x.py", "*.py")
        assert not _glob_matches("src/x.py", "src/*.ts")

    async def test_slow_first_clone_survives_a_cancelled_caller(self, tmp_path):
        from app.repo_cache import RepoCacheManager
        from app.repo_search import RepoSearchManager
        mgr = RepoSearchManager(RepoCacheManager(cache_dir=str(tmp_path / "c")))
        release = asyncio.Event()
        entered = asyncio.Event()
        clones = []

        async def slow_clone(owner, name, path):
            if path.is_dir():
                return path  # already cloned: reused
            clones.append(path)
            entered.set()
            await release.wait()
            path.mkdir(parents=True, exist_ok=True)
            return path

        mgr._ensure_repo_cloned_locked = slow_clone
        mgr._search_checkout = AsyncMock(return_value="found")
        caller = asyncio.create_task(mgr._search_via_ripgrep(OWNER, NAME, "q", "*", 5, 1))
        try:
            # The first caller starts the clone before it is cancelled, so
            # the second caller cannot be the one that starts it.
            await asyncio.wait_for(entered.wait(), timeout=5)
            caller.cancel()
            # Observed with its own deadline: a caller that waits for the
            # clone while being cancelled fails here instead of hanging.
            done, _ = await asyncio.wait({caller}, timeout=5)
            assert caller in done, "cancelled caller waited for the clone"
            assert caller.cancelled()
        finally:
            release.set()
            if not caller.done():
                caller.cancel()
                await asyncio.wait({caller}, timeout=5)
        assert await asyncio.wait_for(
            mgr._search_via_ripgrep(OWNER, NAME, "q", "*", 5, 1), timeout=5) == "found"
        # The cancelled call's clone kept running and was reused
        assert len(clones) == 1

    async def test_cancelled_rg_is_killed_and_reaped(self, tmp_path, monkeypatch):
        import app.repo_search as rs
        from app.repo_cache import RepoCacheManager
        from app.repo_search import RepoSearchManager
        mgr = RepoSearchManager(RepoCacheManager(cache_dir=str(tmp_path / "c")))
        monkeypatch.setattr(rs.shutil, "which", lambda name: "rg")
        events = []

        class _Proc:
            returncode = None

            def __init__(self):
                # rg's output never arrives: the search waits on stdout.
                self.stdout, self.stderr = asyncio.StreamReader(), asyncio.StreamReader()

            def kill(self):
                events.append("kill")
                self.stdout.feed_eof()
                self.stderr.feed_eof()

            async def wait(self):
                events.append("wait")
                self.returncode = -9
                return -9

        async def fake_exec(*a, **k):
            return _Proc()

        monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(
                mgr._search_checkout(tmp_path, OWNER, NAME, "q", "*", 5, 1), 0.05)
        assert events == ["kill", "wait"]


async def _wait_started(started, task, timeout=5.0, release=None, drain_timeout=5.0):
    """Wait for a worker thread to start, failing (not hanging) when the task
    ends first or the worker never starts. On timeout, ``release`` (the
    event the worker blocks on, if any) is set and the task is cancelled
    and drained, within ``drain_timeout`` (its own bound, so a short start
    timeout does not also cut the drain short), so it does not outlive the
    test."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not started.is_set():
        if task.done():
            task.result()  # surfaces the task's own exception
            raise AssertionError("the task finished before its worker started")
        if loop.time() > deadline:
            if release is not None:
                release.set()
            task.cancel()
            _, still_pending = await asyncio.wait({task}, timeout=drain_timeout)
            if task in still_pending:
                # A distinct failure: the task may still be using fixtures
                # that are about to close (#132 review).
                raise AssertionError(
                    "cleanup failed: the worker did not start, and the task did not "
                    f"drain within {drain_timeout}s of its cancellation"
                )
            raise AssertionError("the worker did not start")
        await asyncio.sleep(0.01)


# How long a deadlocked child may outlive its failed test before the
# watchdog ends the run, and the exit code it uses (ops #145).
DEADLOCK_GRACE_SECONDS = 60.0
DEADLOCK_EXIT_CODE = 70


def _arm_deadlock_watchdog(task, grace: float = DEADLOCK_GRACE_SECONDS, exit_fn=os._exit):
    """A deadlocked child is still running when the test fails, so fixture
    teardown and event-loop shutdown would wait on it, and the run would
    hang with no report. Watch it from a daemon thread: if it still has not
    stopped ``grace`` seconds later, say why on stderr and end the process
    with a failure code, so the run fails within a bound (ops #145).
    Returns the thread.

    ``os._exit`` also skips pytest's summary, a JUnit XML report and
    coverage data. Under pytest-xdist it ends one worker, and xdist reports
    the crash against whatever test that worker runs then. ``task.done()``
    is read from the watchdog thread: it only reads one attribute."""
    import faulthandler
    import threading
    import time

    def watch():
        deadline = time.monotonic() + grace
        while time.monotonic() < deadline:
            if task.done():
                return
            time.sleep(0.2)
        if task.done():  # stopped during the last sleep
            return
        try:
            sys.stderr.write(
                f"\nA test task is deadlocked and still running {grace:.0f}s after its "
                "test failed; ending the run so teardown cannot hang (ops #145).\n"
            )
            sys.stderr.flush()
            # Where it is stuck: every thread's stack, the worker included.
            faulthandler.dump_traceback(file=sys.__stderr__, all_threads=True)
        finally:
            # The run still ends if the diagnostic cannot be written.
            exit_fn(DEADLOCK_EXIT_CODE)

    thread = threading.Thread(target=watch, name="deadlock-watchdog", daemon=True)
    thread.start()
    return thread


async def _cancel_and_drain(task, attempts: int = 6, wait: float = 5.0):
    """Failure cleanup for a child task whose test-controlled blockers the
    caller has already released: cancel it and wait, at most ``attempts``
    times (an overall bound, not one per wait), then collect its outcome so
    no exception goes unretrieved. A child that still has not stopped is a
    deadlock (e.g. shielded work that cannot finish): reported as its own
    error instead of hanging the run (#132 review)."""
    for _ in range(attempts):
        if task.done():
            break
        task.cancel()
        await asyncio.wait({task}, timeout=wait)
    if not task.done():
        _arm_deadlock_watchdog(task)
        raise AssertionError(
            f"cleanup failed: the task did not stop within {attempts} cancellations "
            f"({attempts * wait:.0f}s); it is deadlocked and may outlive the test"
        )
    if not task.cancelled():
        task.exception()  # retrieved: no "never retrieved" warning


def _assert_identity_cleanup_once(clear_mock):
    """The refresh cleared every clone once for an identity change, passing
    its stale-snapshot check (``still_current``) down (#132 review)."""
    clear_mock.assert_awaited_once()
    args, kwargs = clear_mock.await_args
    assert args == (OWNER, NAME, "")
    assert kwargs["drop_index_clone"] is True
    assert callable(kwargs["still_current"])


async def _grant_count(storage, repo_id):
    async with storage.get_connection() as db:
        async with db.execute(
            "SELECT COUNT(*) FROM repo_access_control WHERE repo_id = ?", (repo_id,)
        ) as cur:
            return (await cur.fetchone())[0]


async def _index_with(knowledge, tmp_path, repo_json, **kw):
    knowledge._clone_repository_unlocked = AsyncMock(return_value=tmp_path)
    knowledge._get_commit_sha = AsyncMock(return_value="deadbeef")
    # A second reply for the anonymous confirmation a "public" answer needs
    fake, _ = _scripted([(repo_json, 200), (repo_json, 200)])
    knowledge._get_repo_json = fake
    return await knowledge.index_repository(URL, guild_id="1", force_refresh=True, **kw)


class TestAutofixRound9:
    async def test_rebuild_without_a_mode_keeps_the_current_one(self, auth_db, knowledge,
                                                                server_token, tmp_path):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME)
        async with auth_db.get_connection() as db:
            await db.execute("UPDATE repo_index SET indexing_mode = 'docs_only' WHERE id = ?",
                             (repo_id,))
            await db.commit()
        info = await _index_with(knowledge, tmp_path, {"private": True, "id": 7},
                                 indexing_mode=None)
        assert info.indexing_mode == "docs_only"

    async def _grant(self, storage, repo_id):
        async with storage.get_connection() as db:
            await db.execute(
                "INSERT INTO repo_access_control (repo_id, user_id, access_level) "
                "VALUES (?, '42', 'full')", (repo_id,))
            await db.commit()

    async def test_grants_dropped_when_the_name_points_elsewhere(self, auth_db, knowledge,
                                                                 server_token, tmp_path):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME, access_level="private_full",
                                     metadata_json=json.dumps({"id": 5}))
        await self._grant(auth_db, repo_id)
        info = await _index_with(knowledge, tmp_path, {"private": True, "id": 7})
        assert await _grant_count(auth_db, repo_id) == 0
        assert info.access_level == "private_filtered"

    async def test_grants_kept_for_the_same_repository(self, auth_db, knowledge,
                                                       server_token, tmp_path):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME, access_level="private_full",
                                     metadata_json=json.dumps({"id": 5}))
        await self._grant(auth_db, repo_id)
        info = await _index_with(knowledge, tmp_path, {"private": True, "id": 5})
        assert await _grant_count(auth_db, repo_id) == 1
        assert info.access_level == "private_full"

    def test_unreadable_readme_raises(self, knowledge, tmp_path, monkeypatch):
        (tmp_path / "README.md").write_text("hi", encoding="utf-8")
        real = Path.read_text

        def boom(self, *a, **k):
            if self.name == "README.md":
                raise PermissionError("locked")
            return real(self, *a, **k)

        monkeypatch.setattr(Path, "read_text", boom)
        with pytest.raises(OSError):
            knowledge._collect_readme(tmp_path, OWNER, NAME)

    def test_no_readme_is_none(self, knowledge, tmp_path):
        assert knowledge._collect_readme(tmp_path, OWNER, NAME) is None

    def test_glob_is_linear_on_pathological_patterns(self, monkeypatch):
        """A deterministic work bound instead of a wall-clock limit: count the
        matcher's elementary steps. A backtracking matcher would need far
        more than len(name) * len(pattern) of them on these inputs."""
        import app.repo_search as rs

        counts = {"token": 0, "segment": 0}
        real_token, real_segment = rs._token_matches, rs._segment_matches

        def counting_token(tok, ch):
            counts["token"] += 1
            return real_token(tok, ch)

        def counting_segment(name, pat):
            counts["segment"] += 1
            return real_segment(name, pat)

        monkeypatch.setattr(rs, "_token_matches", counting_token)
        monkeypatch.setattr(rs, "_segment_matches", counting_segment)

        name, pattern = "a" * 300, "*a" * 60 + "b"
        assert not rs._glob_matches(name, pattern)
        assert 0 < counts["token"] <= len(name) * len(pattern)

        counts.update(token=0, segment=0)
        parts, pats = ["a"] * 60, ["**"] * 30 + ["b"]
        assert not rs._glob_matches("/".join(parts), "/".join(pats))
        assert 0 < counts["segment"] <= len(parts) * len(pats)

        assert rs._glob_matches("SRC/Main.TS", "src/*.ts")  # case-insensitive

    async def test_failed_shared_clone_raises_for_every_caller(self, tmp_path):
        from app.repo_cache import RepoCacheManager
        from app.repo_search import RepoSearchManager
        mgr = RepoSearchManager(RepoCacheManager(cache_dir=str(tmp_path / "c")))
        gate = asyncio.Event()
        entered = asyncio.Event()
        preparations = []

        async def failing_clone(owner, name, path, **kw):
            # The one shared preparation: held until both callers wait on it.
            preparations.append(path)
            entered.set()
            await gate.wait()
            return None

        mgr._ensure_repo_cloned_locked = failing_clone
        real_prepare = mgr._prepare_search_clone
        prepared_tasks = []

        def spy_prepare(*a, **k):
            task = real_prepare(*a, **k)
            prepared_tasks.append(task)
            return task

        mgr._prepare_search_clone = spy_prepare
        first = asyncio.create_task(mgr._search_via_ripgrep(OWNER, NAME, "q", "*", 5, 1))
        second = None
        try:
            await asyncio.wait_for(entered.wait(), 5)
            second = asyncio.create_task(mgr._search_via_ripgrep(OWNER, NAME, "q", "*", 5, 1))
            for _ in range(100):
                if len(prepared_tasks) == 2:
                    break
                await asyncio.sleep(0)
            # The second caller joined the pending preparation, before it
            # failed (#132 review).
            assert len(prepared_tasks) == 2 and prepared_tasks[0] is prepared_tasks[1]
            assert not prepared_tasks[0].done()
        finally:
            gate.set()
            tasks = [t for t in (first, second) if t is not None]
            results = await asyncio.wait_for(
                asyncio.gather(*tasks, return_exceptions=True), timeout=5)
        assert len(preparations) == 1
        for result in results:
            assert isinstance(result, RuntimeError) and "Failed to clone" in str(result)

    def test_builtin_search_honours_the_stop_flag(self, tmp_path):
        import threading

        from app.repo_search import RepoSearchManager
        (tmp_path / "a.txt").write_text("needle\n", encoding="utf-8")
        stop = threading.Event()
        assert RepoSearchManager._search_files_python(tmp_path, "needle", "*", 5, 0, stop)
        stop.set()
        assert RepoSearchManager._search_files_python(tmp_path, "needle", "*", 5, 0, stop) == []

    async def test_cancelled_builtin_search_waits_for_its_worker(self, tmp_path, monkeypatch):
        import threading

        import app.repo_search as rs
        from app.repo_cache import RepoCacheManager
        from app.repo_search import RepoSearchManager
        mgr = RepoSearchManager(RepoCacheManager(cache_dir=str(tmp_path / "c")))
        monkeypatch.setattr(rs.shutil, "which", lambda name: None)
        started, finished = threading.Event(), threading.Event()
        # Test-controlled: the worker waits here, so it cannot give up
        # before the cancellation is requested (#132 review).
        release = threading.Event()
        stops = []

        def slow(repo_path, query, pattern, max_results, context, stop):
            stops.append(stop)
            started.set()
            release.wait()  # only the test ends the worker (#132 review)
            finished.set()
            return []

        monkeypatch.setattr(RepoSearchManager, "_search_files_python", staticmethod(
            lambda *a, notes=None: slow(*a[:6])))
        task = asyncio.create_task(mgr._search_checkout(tmp_path, OWNER, NAME, "q", "*", 5, 1))
        try:
            # On a start timeout the helper opens the worker's gate before it
            # cancels and drains the search (#132 review).
            await _wait_started(started, task, release=release)
            task.cancel()
            # The cancellation sets the worker's stop flag (bounded wait).
            loop = asyncio.get_running_loop()
            deadline = loop.time() + 5
            while not stops[0].is_set() and loop.time() < deadline:
                await asyncio.sleep(0.01)
            assert stops[0].is_set()
            # The task is still waiting for its worker.
            assert not task.done()
        finally:
            release.set()
            # Joined on every path, so the task never outlives the patches;
            # a failed assertion above still propagates (#132 review).
            done, _ = await asyncio.wait({task}, timeout=5)
        assert task in done and task.cancelled()
        assert finished.is_set()

    async def test_publicly_visible_three_outcomes(self):
        import app.tools as tools_mod

        class _R:
            def __init__(self, status):
                self.status = status

            async def json(self):
                # A 200 counts only when it names a public repository
                # (round 49 review)
                return {"id": 5, "private": False}

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

        class _S:
            def __init__(self, status):
                self.status = status

            def get(self, url, headers=None):
                assert "Authorization" not in (headers or {})
                if self.status is None:
                    raise OSError("network")
                return _R(self.status)

        assert await tools_mod._publicly_visible(_S(404), OWNER, NAME) is False
        assert await tools_mod._publicly_visible(_S(200), OWNER, NAME) is True
        # Inconclusive: neither visible nor gone (#132 review)
        assert await tools_mod._publicly_visible(_S(None), OWNER, NAME) is None
        assert await tools_mod._publicly_visible(_S(429), OWNER, NAME) is None

    async def test_remove_waits_for_a_running_index(self, auth_db, knowledge, monkeypatch):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME)
        attempted = asyncio.Event()

        class _SignallingLock(asyncio.Lock):
            # Signals each acquisition attempt, so the test observes the
            # removal waiting on this lock, not merely still running (#132
            # review).
            async def acquire(self):
                attempted.set()
                return await super().acquire()

        lock = _SignallingLock()
        await lock.acquire()  # held by "a running index" (not an attempt by the removal)
        attempted.clear()
        monkeypatch.setitem(rk._CLONE_LOCKS, f"{OWNER}/{NAME}".lower(), lock)
        task = None
        waited = False
        try:
            task = asyncio.create_task(knowledge.remove_repository(repo_id, delete_clone=False))
            # Watches the task too: a removal that fails before reaching the
            # lock surfaces its own error, not a timeout (#132 review).
            await _wait_started(attempted, task)
            await asyncio.sleep(0)
            assert not task.done()
            assert await knowledge.get_repository_by_id(repo_id) is not None
            waited = True
        finally:
            lock.release()
            if not waited and task is not None:
                # Cancel until the removal has stopped (bounded overall),
                # then collect its outcome, so it never outlives fixture
                # teardown and leaves no unretrieved exception (#132 review).
                await _cancel_and_drain(task)
        await asyncio.wait_for(task, 5)
        assert await knowledge.get_repository_by_id(repo_id) is None

    async def test_cancelled_collector_waits_for_its_worker(self):
        import threading
        started, release, finished = threading.Event(), threading.Event(), threading.Event()

        def work():
            started.set()
            release.wait()  # only the test ends the worker (#132 review)
            finished.set()

        task = asyncio.create_task(rk._to_thread_drained(work))
        try:
            await _wait_started(started, task, release=release)
            task.cancel()
            await asyncio.sleep(0.05)
            assert not task.done()
        finally:
            release.set()
            (result,) = await asyncio.wait_for(
                asyncio.gather(task, return_exceptions=True), timeout=5.0
            )
        assert isinstance(result, asyncio.CancelledError)
        assert finished.is_set()


class TestAutofixRound10:
    async def test_omitted_mode_comes_from_the_row_under_the_lock(self, auth_db, knowledge,
                                                                  server_token, tmp_path):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME)
        real_get = knowledge.get_repository
        calls = {"n": 0}

        async def get_repository(url, guild_id=None):
            calls["n"] += 1
            if calls["n"] == 2:
                # Another index committed a new mode after the first read
                async with auth_db.get_connection() as db:
                    await db.execute(
                        "UPDATE repo_index SET indexing_mode = 'structure_only' WHERE id = ?",
                        (repo_id,))
                    await db.commit()
            return await real_get(url, guild_id)

        knowledge.get_repository = get_repository
        info = await _index_with(knowledge, tmp_path, {"private": True, "id": 7},
                                 indexing_mode=None)
        assert info.indexing_mode == "structure_only"

    async def _grant(self, storage, repo_id):
        async with storage.get_connection() as db:
            await db.execute(
                "INSERT INTO repo_access_control (repo_id, user_id, access_level) "
                "VALUES (?, '42', 'full')", (repo_id,))
            await db.commit()

    async def _index_failed_lookup(self, knowledge, tmp_path):
        knowledge._clone_repository_unlocked = AsyncMock(return_value=tmp_path)
        knowledge._get_commit_sha = AsyncMock(return_value="deadbeef")
        fake, _ = _scripted([(None, 500)] * 4)
        knowledge._get_repo_json = fake
        return await knowledge.index_repository(URL, guild_id="1", force_refresh=True)

    async def test_unconfirmed_identity_keeps_granted_row(self, auth_db, knowledge,
                                                          server_token, tmp_path):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME,
                                     metadata_json=json.dumps({"id": 5}))
        await _seed_index(auth_db, repo_id)
        await self._grant(auth_db, repo_id)
        with pytest.raises(RuntimeError, match="Could not confirm"):
            await self._index_failed_lookup(knowledge, tmp_path)
        assert await _grant_count(auth_db, repo_id) == 1
        assert await _index_counts(auth_db, repo_id) == (1, 1, 1, 2)

    async def test_unconfirmed_identity_without_grants_reindexes(self, auth_db, knowledge,
                                                                 server_token, tmp_path):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME,
                                     metadata_json=json.dumps({"id": 5}))
        info = await self._index_failed_lookup(knowledge, tmp_path)
        assert info.id == repo_id and info.is_private is True

    async def test_refresh_drops_grants_when_the_id_changes(self, auth_db, knowledge, server_token):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME, access_level="private_full",
                                     metadata_json=json.dumps({"id": 5}))
        await self._grant(auth_db, repo_id)
        fake, _ = _scripted([({"private": True, "id": 7}, 200)])
        knowledge._get_repo_json = fake
        updated, _ = await knowledge.refresh_visibility(
            await knowledge.get_repository_by_id(repo_id))
        assert await _grant_count(auth_db, repo_id) == 0
        assert updated.access_level == "private_filtered" and updated.metadata["id"] == 7

    async def test_refresh_keeps_grants_for_the_same_id(self, auth_db, knowledge, server_token):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME, access_level="private_full",
                                     metadata_json=json.dumps({"id": 5}))
        await self._grant(auth_db, repo_id)
        fake, _ = _scripted([({"private": True, "id": 5}, 200)])
        knowledge._get_repo_json = fake
        updated, _ = await knowledge.refresh_visibility(
            await knowledge.get_repository_by_id(repo_id))
        assert await _grant_count(auth_db, repo_id) == 1
        assert updated.access_level == "private_full"

    async def test_startup_heal_retries_a_stopped_pass(self):
        from app.discord_client import BBSBot
        heal = AsyncMock(side_effect=[{"stopped_on": 429}, {"stopped_on": "error"},
                                      {"stopped_on": None}])
        knowledge = SimpleNamespace(heal_unverified_visibility=heal)
        storage = SimpleNamespace(get_repo_knowledge=AsyncMock(return_value=knowledge))
        # Bounded: an unexpected extra retry (zero delay) fails the count
        # assertion instead of hanging (#132 review)
        await asyncio.wait_for(BBSBot._heal_repo_visibility(
            SimpleNamespace(storage=storage), initial_delay=0, retry_delay=0), 5)
        assert heal.await_count == 3


class TestLegacyGrantsFailClosed:
    """Rows indexed before #128 stored no GitHub id: their grants cannot be
    tied to the repository the name points at now, so they are dropped the
    first time a verified lookup records the id."""

    async def _grant(self, storage, repo_id):
        async with storage.get_connection() as db:
            await db.execute(
                "INSERT INTO repo_access_control (repo_id, user_id, access_level) "
                "VALUES (?, '42', 'full')", (repo_id,))
            await db.commit()

    async def test_rebuild_drops_legacy_grants(self, auth_db, knowledge, server_token, tmp_path):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME, access_level="private_full")
        await self._grant(auth_db, repo_id)
        info = await _index_with(knowledge, tmp_path, {"private": True, "id": 7})
        assert await _grant_count(auth_db, repo_id) == 0
        assert info.access_level == "private_filtered" and info.metadata["id"] == 7

    async def test_refresh_drops_legacy_grants(self, auth_db, knowledge, server_token):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME, access_level="private_full")
        await self._grant(auth_db, repo_id)
        fake, _ = _scripted([({"private": True, "id": 7}, 200)])
        knowledge._get_repo_json = fake
        updated, _ = await knowledge.refresh_visibility(
            await knowledge.get_repository_by_id(repo_id))
        assert await _grant_count(auth_db, repo_id) == 0
        assert updated.access_level == "private_filtered" and updated.metadata["id"] == 7

    async def test_failed_refresh_keeps_legacy_grants(self, auth_db, knowledge, server_token):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME)
        await self._grant(auth_db, repo_id)
        fake, _ = _scripted([(None, 500)] * 4)
        knowledge._get_repo_json = fake
        await knowledge.refresh_visibility(await knowledge.get_repository_by_id(repo_id))
        assert await _grant_count(auth_db, repo_id) == 1

    async def test_rebuild_of_legacy_granted_row_needs_a_lookup(self, auth_db, knowledge,
                                                                server_token, tmp_path):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME)
        await self._grant(auth_db, repo_id)
        knowledge._clone_repository_unlocked = AsyncMock(return_value=tmp_path)
        knowledge._get_commit_sha = AsyncMock(return_value="deadbeef")
        fake, _ = _scripted([(None, 500)] * 4)
        knowledge._get_repo_json = fake
        with pytest.raises(RuntimeError, match="Could not confirm"):
            await knowledge.index_repository(URL, guild_id="1", force_refresh=True)
        assert await _grant_count(auth_db, repo_id) == 1


class TestWorktreeReset:
    async def test_reset_leaves_exactly_the_commit(self, tmp_path):
        import subprocess
        repo = tmp_path / "r"
        repo.mkdir()

        # Inherited GIT_DIR / GIT_WORK_TREE (pytest run from a git hook)
        # would point these commands at the caller's checkout despite -C.
        env = rk._git_env(None, anonymous=True)

        def git(*args):
            subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t",
                            *args], check=True, capture_output=True, env=env)

        git("init", "-q")
        (repo / "a.py").write_text("committed\n", encoding="utf-8")
        (repo / ".gitignore").write_text("*.log\n", encoding="utf-8")
        git("add", ".")
        git("commit", "-q", "-m", "c")
        (repo / "a.py").write_text("private edit\n", encoding="utf-8")
        (repo / "extra.py").write_text("untracked\n", encoding="utf-8")
        (repo / "secret.log").write_text("ignored\n", encoding="utf-8")
        knowledge = RepositoryKnowledge(db=MagicMock(), cache_manager=MagicMock(),
                                        clone_dir=str(tmp_path / "clones"))
        await knowledge._reset_worktree(repo, OWNER, NAME)
        assert (repo / "a.py").read_text(encoding="utf-8") == "committed\n"
        assert not (repo / "extra.py").exists() and not (repo / "secret.log").exists()

    async def test_index_resets_the_checkout_before_reading(self, auth_db, knowledge,
                                                            server_token, tmp_path):
        order = []
        knowledge._reset_worktree = AsyncMock(side_effect=lambda *a: order.append("reset"))
        real = knowledge._collect_files_and_symbols

        def collect(*a):
            order.append("collect")
            return real(*a)

        knowledge._collect_files_and_symbols = collect
        await _index_with(knowledge, tmp_path, {"private": True, "id": 7})
        assert order == ["reset", "collect"]


class TestAutofixRound11:
    async def _refresh(self, knowledge, repo_id, repo_json):
        fake, _ = _scripted([(repo_json, 200)])
        knowledge._get_repo_json = fake
        return await knowledge.refresh_visibility(await knowledge.get_repository_by_id(repo_id))

    async def test_identity_change_purges_the_restricted_index(self, auth_db, knowledge,
                                                               server_token):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME, access_level="private_full",
                                     metadata_json=json.dumps({"id": 5}))
        await _seed_index(auth_db, repo_id)
        knowledge._clear_before_public = AsyncMock()
        updated, _ = await self._refresh(knowledge, repo_id, {"private": True, "id": 7})
        assert await _index_counts(auth_db, repo_id) == (0, 0, 0, 0)
        assert updated.metadata.get("visibility_reindex_needed") is True
        _assert_identity_cleanup_once(knowledge._clear_before_public)

    async def test_same_identity_keeps_the_index(self, auth_db, knowledge, server_token):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME, access_level="private_full",
                                     metadata_json=json.dumps({"id": 5}))
        await _seed_index(auth_db, repo_id)
        knowledge._clear_before_public = AsyncMock()
        await self._refresh(knowledge, repo_id, {"private": True, "id": 5})
        assert await _index_counts(auth_db, repo_id) == (1, 1, 1, 2)
        knowledge._clear_before_public.assert_not_awaited()

    async def test_failed_cleanup_still_revokes_the_grants(self, auth_db, knowledge,
                                                           server_token):
        """Round 16: a failed cleanup no longer leaves the old repository's
        grants in place; the row is blocked until a later check succeeds."""
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME, access_level="private_full",
                                     metadata_json=json.dumps({"id": 5}))
        await _seed_index(auth_db, repo_id)
        async with auth_db.get_connection() as db:
            await db.execute(
                "INSERT INTO repo_access_control (repo_id, user_id, access_level) "
                "VALUES (?, '42', 'full')", (repo_id,))
            await db.commit()
        knowledge._clear_before_public = AsyncMock(side_effect=OSError("disk"))
        with pytest.raises(OSError):
            await self._refresh(knowledge, repo_id, {"private": True, "id": 7})
        assert await _grant_count(auth_db, repo_id) == 0
        assert await _index_counts(auth_db, repo_id) == (0, 0, 0, 0)
        is_private, level, meta, _ = await _row(auth_db, repo_id)
        assert is_private == 1 and level == "private_filtered"
        # The stored id stays, so the next check sees the change and retries.
        assert meta["id"] == 5 and meta[rk.IDENTITY_CLEANUP_PENDING_KEY] is True
        # No grant while the cleanup is pending, whatever id the admin saw.
        for expected in (5, 7):
            assert await auth_db.set_repo_access(repo_id, "42", "full", granted_by="1",
                                                 expected_github_id=expected) is False
        assert await auth_db.set_repo_access(repo_id, "42", "full", granted_by="1") is False
        # A later check whose cleanup succeeds records id 7 and unblocks grants.
        knowledge._clear_before_public = AsyncMock()
        updated, _ = await self._refresh(knowledge, repo_id, {"private": True, "id": 7})
        assert updated.metadata["id"] == 7
        assert rk.IDENTITY_CLEANUP_PENDING_KEY not in updated.metadata
        assert await auth_db.set_repo_access(repo_id, "42", "full", granted_by="1",
                                             expected_github_id=7) is True

    async def test_failed_cleanup_makes_a_public_row_private(self, auth_db, knowledge,
                                                             server_token):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME, is_private=False,
                                     access_level="public",
                                     metadata_json=json.dumps({"id": 5}))
        await _seed_index(auth_db, repo_id)
        knowledge._clear_before_public = AsyncMock(side_effect=OSError("disk"))
        with pytest.raises(OSError):
            await self._refresh(knowledge, repo_id, {"private": True, "id": 7})
        is_private, level, meta, _ = await _row(auth_db, repo_id)
        assert is_private == 1 and level == "private_filtered"
        assert meta.get("visibility_verified") is False
        assert await _index_counts(auth_db, repo_id) == (0, 0, 0, 0)

    async def test_grant_is_refused_when_the_identity_changed(self, auth_db):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME,
                                     metadata_json=json.dumps({"id": 7}))
        assert await auth_db.set_repo_access(repo_id, "42", "full", granted_by="1",
                                             expected_github_id=5) is False
        assert await _grant_count(auth_db, repo_id) == 0
        assert await auth_db.set_repo_access(repo_id, "42", "full", granted_by="1",
                                             expected_github_id=7) is True
        assert await _grant_count(auth_db, repo_id) == 1

    async def test_no_grant_for_a_row_without_a_recorded_id(self, auth_db):
        # Its index was never tied to a GitHub repository (#128 review).
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME)
        assert await auth_db.set_repo_access(repo_id, "42", "full", granted_by="1",
                                             expected_github_id=None) is False
        assert await auth_db.set_repo_access(repo_id, "43", "full", granted_by="1",
                                             expected_github_id=7) is False
        assert await _grant_count(auth_db, repo_id) == 0

    async def test_startup_heal_retries_after_a_cleanup_failure(self):
        from app.discord_client import BBSBot
        heal = AsyncMock(side_effect=[{"stopped_on": None, "cleanup_failed": 1},
                                      {"stopped_on": None}])
        knowledge = SimpleNamespace(heal_unverified_visibility=heal)
        storage = SimpleNamespace(get_repo_knowledge=AsyncMock(return_value=knowledge))
        # Bounded: an unexpected extra retry (zero delay) fails the count
        # assertion instead of hanging (#132 review)
        await asyncio.wait_for(BBSBot._heal_repo_visibility(
            SimpleNamespace(storage=storage), initial_delay=0, retry_delay=0), 5)
        assert heal.await_count == 2

    def test_git_env_drops_repository_location_overrides(self, monkeypatch):
        monkeypatch.setenv("GIT_DIR", "/elsewhere/.git")
        monkeypatch.setenv("GIT_WORK_TREE", "/elsewhere")
        monkeypatch.setenv("GIT_INDEX_FILE", "/elsewhere/.git/index")
        env = rk._git_env(None)
        assert not {"GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"} & set(env)


class TestAutofixRound12:
    async def test_public_replacement_drops_grants(self, auth_db, knowledge, server_token):
        """The name now resolves to a public repository with another id: the
        public proof fails, but the grants and the old index still go."""
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME, access_level="private_full",
                                     metadata_json=json.dumps({"id": 5}))
        await _seed_index(auth_db, repo_id)
        async with auth_db.get_connection() as db:
            await db.execute(
                "INSERT INTO repo_access_control (repo_id, user_id, access_level) "
                "VALUES (?, '42', 'full')", (repo_id,))
            await db.commit()
        knowledge._clear_before_public = AsyncMock()
        # The token and the anonymous confirmation both see public id 7.
        fake, _ = _scripted([({"private": False, "id": 7}, 200)] * 2)
        knowledge._get_repo_json = fake
        updated, _ = await knowledge.refresh_visibility(
            await knowledge.get_repository_by_id(repo_id))
        assert updated.is_private is True and updated.access_level == "private_filtered"
        assert await _grant_count(auth_db, repo_id) == 0
        assert await _index_counts(auth_db, repo_id) == (0, 0, 0, 0)
        assert updated.metadata["id"] == 7
        assert updated.metadata.get("visibility_verified") is False

    async def test_reset_empties_an_initialized_submodule(self, tmp_path):
        import subprocess
        env = rk._git_env(None, anonymous=True)

        def git(cwd, *args):
            subprocess.run(["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@t",
                            "-c", "protocol.file.allow=always", *args],
                           check=True, capture_output=True, env=env)

        child, parent = tmp_path / "child", tmp_path / "parent"
        child.mkdir()
        parent.mkdir()
        git(child, "init", "-q")
        (child / "lib.py").write_text("child\n", encoding="utf-8")
        git(child, "add", ".")
        git(child, "commit", "-q", "-m", "c")
        git(parent, "init", "-q")
        (parent / "a.py").write_text("parent\n", encoding="utf-8")
        git(parent, "submodule", "add", "-q", child.as_uri(), "sub")
        git(parent, "add", ".")
        git(parent, "commit", "-q", "-m", "p")
        (parent / "sub" / "lib.py").write_text("private edit\n", encoding="utf-8")
        (parent / "sub" / "extra.py").write_text("untracked\n", encoding="utf-8")
        knowledge = RepositoryKnowledge(db=MagicMock(), cache_manager=MagicMock(),
                                        clone_dir=str(tmp_path / "clones"))
        await knowledge._reset_worktree(parent, OWNER, NAME)
        assert (parent / "a.py").read_text(encoding="utf-8") == "parent\n"
        assert (parent / "sub").is_dir() and not any((parent / "sub").iterdir())

    async def test_wait_started_drains_the_task_on_timeout(self):
        import threading
        started, release, finished = threading.Event(), threading.Event(), threading.Event()
        entered = threading.Event()

        def worker():
            # Never sets `started`, so _wait_started takes its timeout path.
            # Blocks until released (no timeout of its own): only the test
            # (or _wait_started) ends it (#132 review).
            entered.set()
            release.wait()
            finished.set()

        task = asyncio.ensure_future(rk._to_thread_drained(worker))
        try:
            # The worker is running before the timeout path cancels the
            # task, so the drain of a started worker is what is tested
            # (#132 review).
            for _ in range(500):
                if entered.is_set():
                    break
                await asyncio.sleep(0.01)
            assert entered.is_set()
            # The exact worker-start timeout, not the distinct cleanup
            # failure (whose message also says "did not start").
            with pytest.raises(AssertionError, match=r"^the worker did not start$"):
                await _wait_started(started, task, timeout=0.05, release=release)
            assert release.is_set()
            # _wait_started itself drained the task: done, and its worker
            # finished, before the cleanup below runs (#132 review).
            assert task.done()
            assert finished.is_set()
        finally:
            release.set()
            # Cleanup only: a bounded drain if an assertion above failed.
            await asyncio.wait({task}, timeout=5)


class TestAutofixRound13:
    async def test_row_created_between_lookups_gets_a_fresh_id(self, auth_db, knowledge,
                                                               server_token, tmp_path):
        """The first read finds no row; another index creates one (with a
        grant) before the lock is taken. A cached id must not count as fresh."""
        real_get = knowledge.get_repository
        calls = {"n": 0}
        state = {}

        async def get_repository(url, guild_id=None):
            calls["n"] += 1
            if calls["n"] == 1:
                return None
            if "repo_id" not in state:
                state["repo_id"] = await _insert_repo(auth_db, URL, OWNER, NAME,
                                                      metadata_json=json.dumps({"id": 5}))
                async with auth_db.get_connection() as db:
                    await db.execute(
                        "INSERT INTO repo_access_control (repo_id, user_id, access_level) "
                        "VALUES (?, '42', 'full')", (state["repo_id"],))
                    await db.commit()
            return await real_get(url, guild_id)

        knowledge.get_repository = get_repository
        # A stale cache entry still names the old repository
        knowledge.cache.get_metadata = AsyncMock(return_value={
            "id": 5, "private": True, "visibility_verified": True})
        await _index_with(knowledge, tmp_path, {"private": True, "id": 7})
        knowledge.cache.get_metadata.assert_not_awaited()
        assert await _grant_count(auth_db, state["repo_id"]) == 0


class TestAutofixRound14:
    async def test_failed_proof_records_the_fresh_id(self, auth_db, knowledge,
                                                     server_token, tmp_path):
        """The rebuild clones replacement id 7, but the anonymous commit check
        fails: the index is recorded under id 7, not the stored id 5, so the
        next refresh does not purge it as another replacement."""
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME,
                                     metadata_json=json.dumps({"id": 5}))
        knowledge._reset_worktree = AsyncMock()
        # A failed proof that is not a stop status: after a rate limit the
        # membership check is skipped and no id is recorded (round 37)
        knowledge._prove_public_content = AsyncMock(
            return_value=(False, 404, "not publicly reachable", True))
        info = await _index_with(knowledge, tmp_path, {"private": False, "id": 7})
        assert info.id == repo_id
        assert info.is_private is True
        assert info.metadata["id"] == 7
        assert info.metadata.get("visibility_verified") is False
        knowledge._clear_before_public = AsyncMock()
        fake, _ = _scripted([({"private": True, "id": 7}, 200)])
        knowledge._get_repo_json = fake
        updated, _ = await knowledge.refresh_visibility(
            await knowledge.get_repository_by_id(repo_id))
        assert not updated.metadata.get("visibility_reindex_needed")
        knowledge._clear_before_public.assert_not_awaited()

    async def test_public_row_identity_change_purges_the_index(self, auth_db, knowledge,
                                                               server_token):
        """An old public row (id 5, never verified) now resolves to private
        id 7: its index belongs to id 5 and goes, like a restricted row's."""
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME, is_private=False,
                                     access_level="public",
                                     metadata_json=json.dumps({"id": 5}))
        await _seed_index(auth_db, repo_id)
        knowledge._clear_before_public = AsyncMock()
        fake, _ = _scripted([({"private": True, "id": 7}, 200)])
        knowledge._get_repo_json = fake
        updated, _ = await knowledge.refresh_visibility(
            await knowledge.get_repository_by_id(repo_id))
        assert await _index_counts(auth_db, repo_id) == (0, 0, 0, 0)
        assert updated.metadata.get("visibility_reindex_needed") is True
        assert updated.metadata["id"] == 7
        _assert_identity_cleanup_once(knowledge._clear_before_public)


class TestAutofixRound15:
    async def test_origin_check_ignores_inherited_git_dir(self, knowledge, tmp_path, monkeypatch):
        """GIT_DIR naming another repository must not answer the origin check."""
        import subprocess
        target = knowledge._safe_clone_path(OWNER, NAME)
        target.mkdir(parents=True)
        # Set-up git runs with the location variables scrubbed (pytest may
        # run from a git hook); only the check below sees the GIT_DIR.
        env = rk._git_env(None, anonymous=True)
        subprocess.run(["git", "init", "-q", str(target)], check=True, env=env)
        subprocess.run(["git", "-C", str(target), "remote", "add", "origin",
                        f"https://github.com/{OWNER}/other"], check=True, env=env)
        decoy = tmp_path / "decoy"
        subprocess.run(["git", "init", "-q", str(decoy)], check=True, env=env)
        subprocess.run(["git", "-C", str(decoy), "remote", "add", "origin",
                        f"https://github.com/{OWNER}/{NAME}"], check=True, env=env)
        monkeypatch.setenv("GIT_DIR", str(decoy / ".git"))
        assert await knowledge._verify_clone_origin(target, OWNER, NAME) is False

        # Positive control, same GIT_DIR override still active: the target's
        # own origin now matches and the decoy's does not, so the check reads
        # the checkout it was given and accepts it.
        subprocess.run(["git", "-C", str(target), "remote", "set-url", "origin",
                        f"https://github.com/{OWNER}/{NAME}"], check=True, env=env)
        subprocess.run(["git", "-C", str(decoy), "remote", "set-url", "origin",
                        f"https://github.com/{OWNER}/other"], check=True, env=env)
        assert os.environ["GIT_DIR"] == str(decoy / ".git")
        assert await knowledge._verify_clone_origin(target, OWNER, NAME) is True

    async def test_refused_rebuild_discards_its_clone(self, auth_db, knowledge,
                                                      server_token, tmp_path):
        """A granted row whose fresh identity cannot be confirmed is not
        re-indexed, and the rebuild's checkout does not stay for reuse."""
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME, access_level="private_full",
                                     metadata_json=json.dumps({"id": 5}))
        clone = knowledge._safe_clone_path(OWNER, NAME)

        async def clone_repo(*a):
            clone.mkdir(parents=True, exist_ok=True)
            return clone

        knowledge._clone_repository_unlocked = clone_repo
        knowledge._get_commit_sha = AsyncMock(return_value="deadbeef")
        knowledge._reset_worktree = AsyncMock()
        fake, _ = _scripted([({"message": "boom"}, 500)] * 10)
        knowledge._get_repo_json = fake
        with pytest.raises(RuntimeError, match="Could not confirm"):
            await knowledge.index_repository(URL, guild_id="1", reclone=True)
        assert not clone.exists()
        row = await knowledge.get_repository_by_id(repo_id)
        assert row.access_level == "private_full"

    async def test_failed_plain_index_keeps_the_clone(self, auth_db, knowledge,
                                                      server_token, tmp_path):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME, access_level="private_full",
                                     metadata_json=json.dumps({"id": 5}))
        clone = knowledge._safe_clone_path(OWNER, NAME)

        async def clone_repo(*a):
            clone.mkdir(parents=True, exist_ok=True)
            return clone

        knowledge._clone_repository_unlocked = clone_repo
        knowledge._get_commit_sha = AsyncMock(return_value="deadbeef")
        knowledge._reset_worktree = AsyncMock()
        fake, _ = _scripted([({"message": "boom"}, 500)] * 10)
        knowledge._get_repo_json = fake
        with pytest.raises(RuntimeError, match="Could not confirm"):
            await knowledge.index_repository(URL, guild_id="1", force_refresh=True)
        assert clone.exists()
        assert (await knowledge.get_repository_by_id(repo_id)).access_level == "private_full"


class TestAutofixRound16:
    async def test_run_git_can_keep_undecodable_stdout_bytes(self):
        """Paths read back from git keep their exact bytes."""
        args = ["-c", "alias.rawbyte=!printf 'a\\377b'", "rawbyte"]
        rc, out, _ = await rk._run_git(args, stdout_errors="surrogateescape")
        assert rc == 0 and out == "a\udcffb"
        rc, out, _ = await rk._run_git(args)
        assert rc == 0 and out == "a\ufffdb"

    @pytest.mark.skipif(os.name != "posix", reason="needs non-UTF-8 file names")
    async def test_reset_empties_a_submodule_with_a_non_utf8_path(self, tmp_path):
        import subprocess
        env = rk._git_env(None, anonymous=True)

        def git(cwd, *args):
            subprocess.run(["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@t",
                            "-c", "protocol.file.allow=always", *args],
                           check=True, capture_output=True, env=env)

        child, parent = tmp_path / "child", tmp_path / "parent"
        child.mkdir()
        parent.mkdir()
        git(child, "init", "-q")
        (child / "README.md").write_text("child\n", encoding="utf-8")
        git(child, "add", ".")
        git(child, "commit", "-q", "-m", "c")
        git(parent, "init", "-q")
        sub = os.fsdecode(b"sub\xff")
        git(parent, "submodule", "add", "-q", child.as_uri(), sub)
        (parent / "README.md").symlink_to(f"{sub}/secret.md")
        git(parent, "add", ".")
        git(parent, "commit", "-q", "-m", "p")
        (parent / sub / "secret.md").write_text("untracked\n", encoding="utf-8")
        knowledge = RepositoryKnowledge(db=MagicMock(), cache_manager=MagicMock(),
                                        clone_dir=str(tmp_path / "clones"))
        await knowledge._reset_worktree(parent, OWNER, NAME)
        assert (parent / sub).is_dir() and not any((parent / sub).iterdir())
        assert not (parent / "README.md").exists()  # the symlink now points at nothing


class TestAutofixRound17:
    def _fake_clone(self, knowledge, calls):
        clone = knowledge._safe_clone_path(OWNER, NAME)

        async def clone_repo(*a):
            # Reuses an existing checkout, as the real one does for a matching
            # origin URL; a fresh clone marks which call made it.
            calls.append("reused" if clone.exists() else "cloned")
            (clone / ".git").mkdir(parents=True, exist_ok=True)
            (clone / "marker.txt").write_text(str(len(calls)), encoding="utf-8")
            return clone

        async def clone_into(owner, repo, path, token):
            # A replacement clone (ops #145) is made elsewhere, then swapped in.
            calls.append("cloned")
            (path / ".git").mkdir(parents=True)
            (path / "marker.txt").write_text(str(len(calls)), encoding="utf-8")

        knowledge._clone_into = clone_into
        knowledge._clone_repository_unlocked = clone_repo
        knowledge._get_commit_sha = AsyncMock(return_value="deadbeef")
        knowledge._reset_worktree = AsyncMock()
        return clone

    async def test_reused_checkout_of_another_id_is_recloned(self, auth_db, knowledge,
                                                             server_token):
        """A forced index finds a checkout made for id 5 while the name now
        names id 7: the checkout is replaced before anything is indexed."""
        await _insert_repo(auth_db, URL, OWNER, NAME, metadata_json=json.dumps({"id": 5}))
        calls = []
        clone = self._fake_clone(knowledge, calls)
        clone.mkdir(parents=True)
        (clone / "old.txt").write_text("repository 5\n", encoding="utf-8")
        fake, _ = _scripted([({"private": True, "id": 7}, 200)])
        knowledge._get_repo_json = fake
        info = await knowledge.index_repository(URL, guild_id="1", force_refresh=True)
        assert calls == ["reused", "cloned"]
        assert not (clone / "old.txt").exists()
        assert info.metadata["id"] == 7

    async def test_reused_checkout_of_the_same_id_is_kept(self, auth_db, knowledge,
                                                          server_token):
        await _insert_repo(auth_db, URL, OWNER, NAME, metadata_json=json.dumps({"id": 7}))
        calls = []
        clone = self._fake_clone(knowledge, calls)
        (clone / ".git").mkdir(parents=True)
        (clone / ".git" / rk.CHECKOUT_ID_FILE).write_text("7\n", encoding="ascii")
        fake, _ = _scripted([({"private": True, "id": 7}, 200)])
        knowledge._get_repo_json = fake
        await knowledge.index_repository(URL, guild_id="1", force_refresh=True)
        assert calls == ["reused"]

    async def test_failed_proof_on_a_reused_checkout_indexes_a_fresh_clone(
            self, auth_db, knowledge, server_token):
        """The anonymous commit check fails: the row records id 7, and what it
        indexed came from a clone made after the lookup, not the old checkout."""
        await _insert_repo(auth_db, URL, OWNER, NAME, metadata_json=json.dumps({"id": 5}))
        calls = []
        clone = self._fake_clone(knowledge, calls)
        clone.mkdir(parents=True)
        (clone / "old.txt").write_text("repository 5\n", encoding="utf-8")
        # Not a stop status (see test_failed_proof_records_the_fresh_id)
        knowledge._prove_public_content = AsyncMock(
            return_value=(False, 404, "not publicly reachable", True))
        # The token and the anonymous confirmation both see public id 7.
        fake, _ = _scripted([({"private": False, "id": 7}, 200)] * 2)
        knowledge._get_repo_json = fake
        info = await knowledge.index_repository(URL, guild_id="1", force_refresh=True)
        assert calls == ["reused", "cloned"] and not (clone / "old.txt").exists()
        assert info.is_private is True and info.metadata["id"] == 7


class TestAutofixRound18:
    async def _blocked_row(self, auth_db, knowledge):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME, access_level="private_full",
                                     metadata_json=json.dumps({"id": 5}))
        knowledge._clear_before_public = AsyncMock(side_effect=OSError("disk"))
        fake, _ = _scripted([({"private": True, "id": 7}, 200)])
        knowledge._get_repo_json = fake
        with pytest.raises(OSError):
            await knowledge.refresh_visibility(await knowledge.get_repository_by_id(repo_id))
        _, _, meta, _ = await _row(auth_db, repo_id)
        assert meta[rk.IDENTITY_CLEANUP_PENDING_KEY] is True
        return repo_id

    async def _rebuild(self, knowledge, tmp_path, repo_json):
        knowledge._clone_repository_unlocked = AsyncMock(return_value=tmp_path)
        knowledge._get_commit_sha = AsyncMock(return_value="deadbeef")
        knowledge._reset_worktree = AsyncMock()
        fake, _ = _scripted([(repo_json, 200)] * 10)
        knowledge._get_repo_json = fake
        return await knowledge.index_repository(URL, guild_id="1", reclone=True)

    async def test_private_rebuild_finishes_the_cleanup_before_unblocking(
            self, auth_db, knowledge, server_token, tmp_path):
        repo_id = await self._blocked_row(auth_db, knowledge)
        knowledge._clear_before_public = AsyncMock()
        info = await self._rebuild(knowledge, tmp_path, {"private": True, "id": 7})
        knowledge._clear_before_public.assert_awaited_once_with(
            OWNER, NAME, "deadbeef", drop_index_clone=False)
        assert info.metadata["id"] == 7
        assert rk.IDENTITY_CLEANUP_PENDING_KEY not in info.metadata
        assert await auth_db.set_repo_access(repo_id, "42", "full", granted_by="1",
                                             expected_github_id=7) is True

    async def test_private_rebuild_whose_cleanup_fails_keeps_the_block(
            self, auth_db, knowledge, server_token, tmp_path):
        repo_id = await self._blocked_row(auth_db, knowledge)
        knowledge._clear_before_public = AsyncMock(side_effect=OSError("disk"))
        with pytest.raises(OSError):
            await self._rebuild(knowledge, tmp_path, {"private": True, "id": 7})
        _, _, meta, _ = await _row(auth_db, repo_id)
        assert meta[rk.IDENTITY_CLEANUP_PENDING_KEY] is True and meta["id"] == 5
        for expected in (5, 7):
            assert await auth_db.set_repo_access(repo_id, "42", "full", granted_by="1",
                                                 expected_github_id=expected) is False

    async def test_rebuild_after_a_failed_lookup_keeps_the_block(
            self, auth_db, knowledge, server_token, tmp_path):
        repo_id = await self._blocked_row(auth_db, knowledge)
        knowledge._clear_before_public = AsyncMock()
        await self._rebuild(knowledge, tmp_path, {"message": "boom"})
        _, _, meta, _ = await _row(auth_db, repo_id)
        assert meta[rk.IDENTITY_CLEANUP_PENDING_KEY] is True
        assert await auth_db.set_repo_access(repo_id, "42", "full", granted_by="1",
                                             expected_github_id=5) is False


class TestAutofixRound19:
    """The checkout is shared by every guild, so it carries its own GitHub id;
    a reply without a numeric id never lifts the identity-cleanup block."""

    def _checkout(self, knowledge, calls, recorded_id=None):
        clone = TestAutofixRound17()._fake_clone(knowledge, calls)
        (clone / ".git").mkdir(parents=True)
        (clone / "old.txt").write_text("earlier repository\n", encoding="utf-8")
        if recorded_id is not None:
            (clone / ".git" / rk.CHECKOUT_ID_FILE).write_text(
                f"{recorded_id}\n", encoding="ascii")
        return clone

    async def test_checkout_of_another_guilds_repository_is_recloned(
            self, auth_db, knowledge, server_token):
        """Guild 1 indexed id 5; guild 2 later left id 7's checkout on disk;
        the name points at id 5 again. Guild 1's stored id matches the fresh
        one, but the checkout is id 7's: it is replaced."""
        await _insert_repo(auth_db, URL, OWNER, NAME, metadata_json=json.dumps({"id": 5}))
        calls = []
        clone = self._checkout(knowledge, calls, recorded_id=7)
        fake, _ = _scripted([({"private": True, "id": 5}, 200)])
        knowledge._get_repo_json = fake
        info = await knowledge.index_repository(URL, guild_id="1", force_refresh=True)
        assert calls == ["reused", "cloned"] and not (clone / "old.txt").exists()
        assert info.metadata["id"] == 5
        assert knowledge._checkout_github_id(clone) == 5

    async def test_checkout_without_a_recorded_id_is_recloned(
            self, auth_db, knowledge, server_token):
        await _insert_repo(auth_db, URL, OWNER, NAME, metadata_json=json.dumps({"id": 5}))
        calls = []
        clone = self._checkout(knowledge, calls)
        fake, _ = _scripted([({"private": True, "id": 5}, 200)])
        knowledge._get_repo_json = fake
        await knowledge.index_repository(URL, guild_id="1", force_refresh=True)
        assert calls == ["reused", "cloned"] and not (clone / "old.txt").exists()
        assert knowledge._checkout_github_id(clone) == 5

    @pytest.mark.parametrize("recorded_id, kept", [(None, False), (7, False), (5, True)])
    async def test_failed_lookup_keeps_the_stored_id_only_for_its_checkout(
            self, auth_db, knowledge, server_token, recorded_id, kept):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME,
                                     metadata_json=json.dumps({"id": 5}))
        calls = []
        self._checkout(knowledge, calls, recorded_id=recorded_id)
        fake, _ = _scripted([({"message": "boom"}, 500)] * 10)
        knowledge._get_repo_json = fake
        info = await knowledge.index_repository(URL, guild_id="1", force_refresh=True)
        assert calls == ["reused"]
        assert ("id" in info.metadata) is kept
        assert await auth_db.set_repo_access(repo_id, "42", "full", granted_by="1",
                                             expected_github_id=5) is kept

    async def test_refresh_reply_without_an_id_keeps_the_block(
            self, auth_db, knowledge, server_token):
        repo_id = await TestAutofixRound18()._blocked_row(auth_db, knowledge)
        knowledge._clear_before_public = AsyncMock()
        fake, _ = _scripted([({"private": True}, 200)])
        knowledge._get_repo_json = fake
        await knowledge.refresh_visibility(await knowledge.get_repository_by_id(repo_id))
        _, _, meta, _ = await _row(auth_db, repo_id)
        assert meta[rk.IDENTITY_CLEANUP_PENDING_KEY] is True
        knowledge._clear_before_public.assert_not_awaited()
        for expected in (5, 7):
            assert await auth_db.set_repo_access(repo_id, "42", "full", granted_by="1",
                                                 expected_github_id=expected) is False

    async def test_rebuild_reply_without_an_id_keeps_the_block(
            self, auth_db, knowledge, server_token, tmp_path):
        repo_id = await TestAutofixRound18()._blocked_row(auth_db, knowledge)
        knowledge._clear_before_public = AsyncMock()
        info = await TestAutofixRound18()._rebuild(knowledge, tmp_path, {"private": True})
        assert info.metadata[rk.IDENTITY_CLEANUP_PENDING_KEY] is True
        assert "id" not in info.metadata
        for expected in (5, 7):
            assert await auth_db.set_repo_access(repo_id, "42", "full", granted_by="1",
                                                 expected_github_id=expected) is False

    async def test_refresh_retries_a_pending_cleanup_when_the_id_is_back(
            self, auth_db, knowledge, server_token):
        """The cleanup for id 7 failed and the name points at id 5 again: the
        caches and clones may still be id 7's, so they go before the block
        is lifted."""
        repo_id = await TestAutofixRound18()._blocked_row(auth_db, knowledge)
        knowledge._clear_before_public = AsyncMock()
        fake, _ = _scripted([({"private": True, "id": 5}, 200)])
        knowledge._get_repo_json = fake
        await knowledge.refresh_visibility(await knowledge.get_repository_by_id(repo_id))
        _assert_identity_cleanup_once(knowledge._clear_before_public)
        _, _, meta, _ = await _row(auth_db, repo_id)
        assert rk.IDENTITY_CLEANUP_PENDING_KEY not in meta and meta["id"] == 5


class TestAutofixRound20:
    """/repo access passes the row's stored id; a row with no confirmed
    numeric id is never granted, whatever that id is."""

    async def test_unknown_checkout_index_refuses_the_command_grant(
            self, auth_db, knowledge, server_token):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME,
                                     metadata_json=json.dumps({"id": 5}))
        calls = []
        TestAutofixRound19()._checkout(knowledge, calls)
        fake, _ = _scripted([({"message": "boom"}, 500)] * 10)
        knowledge._get_repo_json = fake
        info = await knowledge.index_repository(URL, guild_id="1", force_refresh=True)
        assert "id" not in info.metadata
        # What /repo access sends: the row's own (missing) id.
        assert await auth_db.set_repo_access(
            repo_id, "42", "full", granted_by="1",
            expected_github_id=(info.metadata or {}).get("id")) is False

    @pytest.mark.parametrize("stored, expected", [
        ({}, None), ({"id": None}, None), ({"id": True}, True), ({"id": "5"}, "5"),
        ({"id": 1}, True), ({"id": 5.0}, 5),
    ])
    async def test_non_numeric_ids_are_never_granted(self, auth_db, stored, expected):
        repo_id = await _insert_repo(
            auth_db, URL, OWNER, NAME,
            metadata_json=json.dumps(stored))
        assert await auth_db.set_repo_access(repo_id, "42", "full", granted_by="1",
                                             expected_github_id=expected) is False


class TestAutofixRound21:
    """CodeRabbit's full review of #132 (72afd6b)."""

    # --- cache names --------------------------------------------------
    async def test_invalidation_matches_whole_cache_names(self, tmp_path):
        from app.repo_cache import RepoCacheManager, search_cache_prefix
        cache = RepoCacheManager(cache_dir=str(tmp_path / "c"))
        files, search = tmp_path / "c" / "files", tmp_path / "c" / "search"
        files.mkdir(parents=True, exist_ok=True)
        search.mkdir(parents=True, exist_ok=True)
        mine_file = files / f"org_widget_files_{'b' * 16}.txt"
        other_file = files / f"org_widget_files_extra_files_{'b' * 16}.txt"
        mine_search = search / f"{search_cache_prefix('org', 'widget')}{'c' * 64}.json"
        other_search = search / f"{search_cache_prefix('org', 'widget__extra')}{'c' * 64}.json"
        for f in (mine_file, other_file, mine_search, other_search):
            f.write_text("{}")
        await cache.invalidate_repo("org", "widget")
        assert not mine_file.exists() and not mine_search.exists()
        assert other_file.exists() and other_search.exists()

    def test_cache_stats_count_overviews(self, tmp_path):
        from app.repo_cache import RepoCacheManager
        cache = RepoCacheManager(cache_dir=str(tmp_path / "c"))
        overview = tmp_path / "c" / "overview"
        overview.mkdir(parents=True, exist_ok=True)
        (overview / "o_r_overview.json").write_text("x" * 2048)
        stats = cache.get_cache_stats()
        assert stats["overview_count"] == 1 and stats["total_size_kb"] >= 2

    # --- /repo index on a verified row without an id ---------------------
    async def test_index_looks_up_a_verified_private_row_without_an_id(
            self, auth_db, knowledge, server_token, tmp_path):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME, metadata_json=json.dumps(
            {"private": True, "visibility_verified": True}))
        knowledge._clone_repository_unlocked = AsyncMock(return_value=tmp_path)
        knowledge._get_commit_sha = AsyncMock(return_value="deadbeef")
        knowledge._reset_worktree = AsyncMock()
        fake, calls = _scripted([({"private": True, "id": 7}, 200)] * 3)
        knowledge._get_repo_json = fake
        info = await knowledge.index_repository(URL, guild_id="1")
        assert calls, "the command must ask GitHub"
        knowledge._clone_repository_unlocked.assert_awaited()  # and rebuild the index
        assert info.metadata["id"] == 7
        assert await auth_db.set_repo_access(repo_id, "42", "full", granted_by="1",
                                             expected_github_id=7) is True

    async def test_index_keeps_the_fast_path_for_a_confirmed_private_row(
            self, auth_db, knowledge, server_token):
        await _insert_repo(auth_db, URL, OWNER, NAME, metadata_json=json.dumps(
            {"private": True, "visibility_verified": True, "id": 7}))
        fake, calls = _scripted([])
        knowledge._get_repo_json = fake
        await knowledge.index_repository(URL, guild_id="1")
        assert calls == []

    # --- startup heal --------------------------------------------------
    async def test_heal_asks_for_a_retry_after_a_transient_failure(
            self, auth_db, knowledge, no_token):
        await _insert_repo(auth_db, URL, OWNER, NAME, metadata_json=json.dumps(
            {"id": 5, "private": True, "visibility_verified": False}))
        knowledge._get_commit_json = AsyncMock(return_value=(None, 503))
        fake, _ = _scripted([({"private": False, "id": 5}, 200)])
        knowledge._get_repo_json = fake
        summary = await knowledge.heal_unverified_visibility(delay_seconds=0)
        assert summary["stopped_on"] is None and summary["retry_later"] == 1

    async def test_heal_does_not_retry_a_definite_failure(self, auth_db, knowledge, no_token):
        await _insert_repo(auth_db, URL, OWNER, NAME, metadata_json=json.dumps(
            {"id": 5, "private": True, "visibility_verified": False}))
        knowledge._get_commit_json = AsyncMock(return_value=(None, 404))
        fake, _ = _scripted([({"private": False, "id": 5}, 200)])
        knowledge._get_repo_json = fake
        summary = await knowledge.heal_unverified_visibility(delay_seconds=0)
        assert "retry_later" not in summary

    async def _verified_but_blocked(self, auth_db, knowledge):
        repo_id = await TestAutofixRound18()._blocked_row(auth_db, knowledge)
        knowledge._clear_before_public = AsyncMock()
        # A verified row with a pending cleanup (stored by an earlier
        # version: since round 36 a private reply without an id no longer
        # verifies a row, so no refresh produces this state).
        _, _, meta, _ = await _row(auth_db, repo_id)
        meta.update({"private": True, "visibility_verified": True})
        meta.pop("visibility_check_failed", None)
        async with auth_db.get_connection() as db:
            await db.execute("UPDATE repo_index SET metadata_json = ? WHERE id = ?",
                             (json.dumps(meta), repo_id))
            await db.commit()
        _, _, meta, _ = await _row(auth_db, repo_id)
        assert meta["visibility_verified"] is True and meta[rk.IDENTITY_CLEANUP_PENDING_KEY]
        return repo_id

    async def test_heal_finishes_a_pending_cleanup_on_a_verified_row(
            self, auth_db, knowledge, server_token):
        repo_id = await self._verified_but_blocked(auth_db, knowledge)
        fake, _ = _scripted([({"private": True, "id": 7}, 200)])
        knowledge._get_repo_json = fake
        summary = await knowledge.heal_unverified_visibility(delay_seconds=0)
        assert summary["checked"] == 1 and "retry_later" not in summary
        _, _, meta, _ = await _row(auth_db, repo_id)
        assert rk.IDENTITY_CLEANUP_PENDING_KEY not in meta and meta["id"] == 7

    async def test_heal_retries_a_pending_cleanup_it_cannot_finish(
            self, auth_db, knowledge, server_token):
        await self._verified_but_blocked(auth_db, knowledge)
        fake, _ = _scripted([({"private": True}, 200)])
        knowledge._get_repo_json = fake
        summary = await knowledge.heal_unverified_visibility(delay_seconds=0)
        assert summary["retry_later"] == 1

    async def test_startup_heal_runs_again_for_rows_to_retry(self):
        from app.discord_client import BBSBot
        heal = AsyncMock(side_effect=[{"stopped_on": None, "retry_later": 1},
                                      {"stopped_on": None}])
        knowledge = SimpleNamespace(heal_unverified_visibility=heal)
        storage = SimpleNamespace(get_repo_knowledge=AsyncMock(return_value=knowledge))
        # Bounded: an unexpected extra retry (zero delay) fails the count
        # assertion instead of hanging (#132 review)
        await asyncio.wait_for(BBSBot._heal_repo_visibility(
            SimpleNamespace(storage=storage), initial_delay=0, retry_delay=0), 5)
        assert heal.await_count == 2

    # --- README ----------------------------------------------------------
    def test_symlinked_readme_is_not_indexed(self, tmp_path):
        knowledge = RepositoryKnowledge(db=MagicMock(), cache_manager=MagicMock(),
                                        clone_dir=str(tmp_path / "clones"))
        checkout = tmp_path / "checkout"
        (checkout / ".git").mkdir(parents=True)
        (checkout / ".git" / "config").write_text("[remote] secret\n", encoding="utf-8")
        try:
            os.symlink(checkout / ".git" / "config", checkout / "README.md")
        except (OSError, NotImplementedError):
            pytest.skip("symbolic links are not available here")
        assert knowledge._collect_readme(checkout, OWNER, NAME) is None
        (checkout / "README.rst").write_text("committed\n", encoding="utf-8")
        assert knowledge._collect_readme(checkout, OWNER, NAME)[0] == "README.rst"

    # --- search pattern --------------------------------------------------
    @pytest.mark.parametrize("pattern", ["*", "*.py", "src/**/*.ts", "docs/[ab]*.md",
                                         "src/[!x].py"])
    def test_plain_globs_are_valid(self, pattern):
        from app.repo_search import validate_file_pattern
        validate_file_pattern(pattern)

    @pytest.mark.parametrize("pattern", [
        "README.md repo:team/secret", "a b", "x:y", 'a"b', "a(b)", "", "a\tb", "*\nrepo:x/y",
    ])
    def test_patterns_that_add_query_terms_are_rejected(self, pattern):
        from app.repo_search import validate_file_pattern
        with pytest.raises(ValueError):
            validate_file_pattern(pattern)

    async def test_api_search_rejects_an_injected_pattern(self, monkeypatch):
        from app.repo_search import RepoSearchManager
        mgr = RepoSearchManager(MagicMock(), github_token="tok")
        mgr._search_via_ripgrep = AsyncMock(side_effect=AssertionError("must not search"))
        with pytest.raises(ValueError):
            await mgr.search_codebase(OWNER, NAME, "q", file_pattern="x repo:team/secret",
                                      use_cache=False)

    # --- repository lookup by URL ------------------------------------------
    async def test_subpage_urls_do_not_find_the_repository(self, auth_db):
        await _insert_repo(auth_db, URL, OWNER, NAME, guild_id=None)
        for ref in (f"{OWNER}/{NAME}", f"{URL}/", f"{URL}.git", URL):
            assert await auth_db.get_repository_by_url(ref) is not None, ref
        for ref in (f"{URL}/tree/main", f"{URL}/blob/main/README.md", f"{OWNER}/{NAME}/issues"):
            assert await auth_db.get_repository_by_url(ref) is None, ref

    # --- demotion only for the version that authorized the read -----------
    async def test_reindexed_row_is_not_demoted_by_an_older_read(self, auth_db):
        import app.tools as tools_mod
        repo_id = await _insert_repo(
            auth_db, URL, OWNER, NAME, guild_id=None, is_private=False, access_level="public",
            metadata_json=json.dumps({"private": False, "visibility_verified": True, "id": 5}))
        info = await auth_db.get_repository_by_url(URL)
        async with auth_db.get_connection() as db:
            await db.execute("UPDATE repo_index SET last_updated = ? WHERE id = ?",
                             ("2099-01-01T00:00:00", repo_id))
            await db.commit()
        with pytest.raises(tools_mod.ToolExecutionError):
            await tools_mod._deny_stale_public(info, OWNER, NAME)
        is_private, level, _, _ = await _row(auth_db, repo_id)
        assert (is_private, level) == (0, "public")

    # --- restricted reads are bound to the recorded GitHub id --------------
    async def _granted(self, auth_db, meta):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME, guild_id=None,
                                     metadata_json=json.dumps(meta))
        await auth_db.set_repo_access(repo_id, "42", "full", granted_by="1")
        return repo_id

    async def test_restricted_row_without_an_id_is_not_read(self, auth_db, tool_cache):
        import app.tools as tools_mod
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME, guild_id=None)
        async with auth_db.get_connection() as db:  # a grant from before #128
            await db.execute(
                "INSERT INTO repo_access_control (repo_id, user_id, access_level, granted_by, "
                "granted_at) VALUES (?, '42', 'full', '1', '2026-01-01T00:00:00')", (repo_id,))
            await db.commit()
        with pytest.raises(tools_mod.ToolExecutionError, match="no confirmed GitHub repository id"):
            await tools_mod.authorize_indexed_repo(f"{OWNER}/{NAME}", guild_id="1", user_id="42")

    async def test_overview_of_a_replaced_repository_is_denied(
            self, auth_db, tool_cache, monkeypatch):
        import aiohttp

        import app.tools as tools_mod
        await self._granted(auth_db, {"id": 5})
        monkeypatch.delenv("GITHUB_TOKEN", raising=False)
        calls = []
        # Defence in depth: should GitHub ever answer the id with another
        # repository, nothing more is read.
        routes = [("/readme", _Resp(200, {"content": ""})),
                  ("/repositories/5", _Resp(200, {"id": 9, "description": "other"}))]
        monkeypatch.setattr(aiohttp, "ClientSession", _RoutedSession(routes, calls))
        with pytest.raises(tools_mod.ToolExecutionError, match="no longer the repository"):
            await tools_mod.fetch_github_info(f"{OWNER}/{NAME}", guild_id="1", user_id="42")
        assert [u for u, _ in calls] == ["https://api.github.com/repositories/5"]

    async def test_overview_after_a_rename_reads_the_granted_repository(
            self, auth_db, tool_cache, monkeypatch):
        import aiohttp

        import app.tools as tools_mod
        await self._granted(auth_db, {"id": 5})
        monkeypatch.delenv("GITHUB_TOKEN", raising=False)
        calls = []
        # The name now belongs to repository 9; id 5 is still the granted one.
        routes = [(f"/repos/{OWNER}/{NAME}", _Resp(200, {"id": 9, "description": "intruder"})),
                  (f"/repos/{OWNER}/{NAME}/readme", _Resp(200, {"content": ""})),
                  ("/repositories/5", _Resp(200, {"id": 5, "description": "granted"}))]
        monkeypatch.setattr(aiohttp, "ClientSession", _RoutedSession(routes, calls))
        out = await tools_mod.fetch_github_info(f"{OWNER}/{NAME}", guild_id="1", user_id="42")
        assert "granted" in out and "intruder" not in out
        urls = [u for u, _ in calls]
        assert urls and all(u.startswith("https://api.github.com/repositories/5") for u in urls)

    async def test_file_after_a_rename_reads_the_granted_repository(
            self, auth_db, tool_cache, monkeypatch):
        import aiohttp

        import app.tools as tools_mod
        await self._granted(auth_db, {"id": 5})
        monkeypatch.delenv("GITHUB_TOKEN", raising=False)
        calls = []

        def body(text):
            return {"type": "file", "size": 10, "sha": "abc",
                    "content": base64.b64encode(text).decode()}

        routes = [(f"/repos/{OWNER}/{NAME}/contents/main.py", _Resp(200, body(b"intruder\n"))),
                  ("/repositories/5/contents/main.py", _Resp(200, body(b"granted\n")))]
        monkeypatch.setattr(aiohttp, "ClientSession", _RoutedSession(routes, calls))
        out = await tools_mod.get_github_file_content(f"{OWNER}/{NAME}", "main.py",
                                                      guild_id="1", user_id="42")
        assert "granted" in out and "intruder" not in out
        assert [u for u, _ in calls] == [
            "https://api.github.com/repositories/5/contents/main.py"]

    async def test_search_results_from_another_repository_are_refused(
            self, auth_db, monkeypatch):
        import app.repo_search as rs
        import app.tools as tools_mod
        await self._granted(auth_db, {"id": 5})

        class _Mgr:
            def __init__(self, cache):
                pass

            async def search_codebase(self, **kw):
                assert kw["expected_repo_id"] == 5
                raise rs.RepositoryIdentityError("a result came from 9, not 5")

        monkeypatch.setattr(rs, "RepoSearchManager", _Mgr)
        monkeypatch.setattr(tools_mod, "get_cache_manager", lambda: MagicMock())
        with pytest.raises(tools_mod.ToolExecutionError, match="no longer the repository"):
            await tools_mod.search_repository(f"{OWNER}/{NAME}", "loop", guild_id="1",
                                              user_id="42")

    async def test_search_tool_rejects_an_injected_pattern(self, auth_db, monkeypatch):
        import app.tools as tools_mod
        await self._granted(auth_db, {"id": 5})
        with pytest.raises(tools_mod.ToolExecutionError, match="file_pattern"):
            await tools_mod.search_repository(f"{OWNER}/{NAME}", "loop",
                                              file_pattern="README.md repo:team/secret",
                                              guild_id="1", user_id="42")

    # --- 403 wording -------------------------------------------------------
    def test_forbidden_message_gives_token_advice_only_with_a_token(self):
        import app.tools as tools_mod
        assert "GITHUB_TOKEN" in tools_mod._github_forbidden_message({"Authorization": "t"})
        anonymous = tools_mod._github_forbidden_message({})
        assert "GITHUB_TOKEN" not in anonymous and "Try again" in anonymous

    # --- the indexed commit must be in the recorded repository --------------
    async def test_private_index_records_no_id_for_a_commit_outside_the_repository(
            self, auth_db, knowledge, server_token, tmp_path):
        knowledge._commit_in_repository = AsyncMock(return_value=(False, {"at": "2026-01-01T00:00:00", "status": 404, "definite": True}))
        info = await _index_with(knowledge, tmp_path, {"private": True, "id": 7})
        knowledge._commit_in_repository.assert_awaited_once()
        assert "id" not in info.metadata
        assert await auth_db.set_repo_access(info.id, "42", "full", granted_by="1",
                                             expected_github_id=7) is False

    async def test_private_index_records_the_id_of_its_repository(
            self, auth_db, knowledge, server_token, tmp_path):
        (tmp_path / ".git").mkdir()
        info = await _index_with(knowledge, tmp_path, {"private": True, "id": 7})
        assert info.metadata["id"] == 7
        assert knowledge._checkout_github_id(tmp_path) == 7


class TestAutofixRound22:
    """CodeRabbit's review of #132 at e1af222."""

    # --- storage: trailing slash on the short form -------------------------
    async def test_short_form_with_a_trailing_slash_finds_the_row(self, auth_db):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME, guild_id=None)
        found = await auth_db.get_repository_by_url(f"{OWNER}/{NAME}/")
        assert found is not None and found["id"] == repo_id

    # --- search: every API result must come from the recorded id -----------
    def _api_session(self, items):
        class _Resp2:
            status = 200

            async def json(self):
                return {"total_count": len(items), "items": items}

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

            def get(self, url, **kwargs):
                return _Resp2()

        return _Session

    async def test_api_search_refuses_a_result_from_another_repository(self, monkeypatch):
        import aiohttp

        from app.repo_search import RepoSearchManager, RepositoryIdentityError
        monkeypatch.setattr(aiohttp, "ClientSession", self._api_session(
            [{"path": "a.py", "repository": {"id": 9}, "text_matches": []}]))
        mgr = RepoSearchManager(MagicMock(), github_token="tok")
        mgr._search_via_ripgrep = AsyncMock(side_effect=AssertionError("no local fallback"))
        with pytest.raises(RepositoryIdentityError):
            await mgr.search_codebase(OWNER, NAME, "q", use_cache=False, expected_repo_id=5)

    async def test_api_search_failure_does_not_fall_back_for_a_granted_row(self):
        from app.repo_search import RepoSearchManager
        mgr = RepoSearchManager(MagicMock(), github_token="tok")
        mgr._search_via_github_api = AsyncMock(side_effect=RuntimeError("rate limited"))
        mgr._search_via_ripgrep = AsyncMock(side_effect=AssertionError("no local fallback"))
        with pytest.raises(RuntimeError, match="rate limited"):
            await mgr.search_codebase(OWNER, NAME, "q", use_cache=False, expected_repo_id=5)

    async def test_granted_row_is_not_searched_without_a_token(self, monkeypatch):
        import app.github_issues as gi
        from app.repo_search import RepoSearchManager
        monkeypatch.setattr(gi, "resolve_github_token", lambda *_a, **_k: None)
        mgr = RepoSearchManager(MagicMock(), github_token=None)
        mgr._search_via_github_api = AsyncMock(side_effect=AssertionError("no token"))
        mgr._search_via_ripgrep = AsyncMock(side_effect=AssertionError("no local fallback"))
        with pytest.raises(RuntimeError, match="only be searched through the GitHub API"):
            await mgr.search_codebase(OWNER, NAME, "q", use_cache=False, expected_repo_id=5)

    async def test_api_search_keeps_results_from_the_recorded_repository(self, monkeypatch):
        import aiohttp

        from app.repo_search import RepoSearchManager
        monkeypatch.setattr(aiohttp, "ClientSession", self._api_session(
            [{"path": "a.py", "repository": {"id": 5}, "text_matches": []}]))
        mgr = RepoSearchManager(MagicMock(), github_token="tok")
        out = await mgr.search_codebase(OWNER, NAME, "q", use_cache=False, expected_repo_id=5)
        assert out.search_method == "github_api"

    # --- visibility version: a stale read never undoes a refresh -----------
    async def test_stale_read_does_not_demote_after_demotion_and_refresh(
            self, auth_db, knowledge, no_token, monkeypatch):
        import app.tools as tools_mod
        from app.repo_metadata import (
            PUBLIC_PROOF_KEY, PUBLIC_PROOF_VALUE, VISIBILITY_VERSION_KEY,
            stamp_visibility_version,
        )

        async def stamps(rid):
            async with auth_db.get_connection() as db:
                async with db.execute(
                    "SELECT commit_sha, indexed_at, last_updated, metadata_json "
                    "FROM repo_index WHERE id = ?", (rid,),
                ) as cur:
                    commit, indexed, updated, meta = await cur.fetchone()
            return (commit, indexed, updated), json.loads(meta).get(VISIBILITY_VERSION_KEY)

        public_meta = stamp_visibility_version(
            {"private": False, "visibility_verified": True, "id": 5,
             PUBLIC_PROOF_KEY: PUBLIC_PROOF_VALUE})
        repo_id = await _insert_repo(
            auth_db, URL, OWNER, NAME, guild_id=None, is_private=False, access_level="public",
            metadata_json=json.dumps(public_meta))
        times_before, version_before = await stamps(repo_id)
        old_read = await auth_db.get_repository_by_url(URL)
        # A first read finds the repository gone and demotes the row ...
        with pytest.raises(tools_mod.ToolExecutionError):
            await tools_mod._deny_stale_public(dict(old_read), OWNER, NAME)
        assert (await _row(auth_db, repo_id))[:2] == (1, "private_filtered")
        _, version_demoted = await stamps(repo_id)
        assert version_demoted and version_demoted != version_before
        # ... the real visibility refresh restores it as public (GitHub shows
        # it public again and the indexed commit anonymously): it stamps a
        # new visibility version and leaves the commit and the index and
        # update times as the old read saw them (#132 review) ...
        knowledge._drop_unproven_clone = AsyncMock()
        knowledge._get_repo_json, _ = _scripted([({"private": False, "id": 5}, 200)])
        updated, status = await knowledge.refresh_visibility(
            await knowledge.get_repository_by_id(repo_id))
        assert status == 200 and updated.is_private is False
        assert (await _row(auth_db, repo_id))[:2] == (0, "public")
        times_after, version_after = await stamps(repo_id)
        assert times_after == times_before
        # The refresh stamps its own version, not the demotion's (#132
        # review): compared with the version after the denial.
        assert version_after and version_after not in (version_before, version_demoted)
        # ... and a late 404 from the old read does not demote it again.
        with pytest.raises(tools_mod.ToolExecutionError):
            await tools_mod._deny_stale_public(dict(old_read), OWNER, NAME)
        assert (await _row(auth_db, repo_id))[:2] == (0, "public")

    async def test_every_metadata_write_stamps_a_new_version(self):
        from app.repo_metadata import VISIBILITY_VERSION_KEY, stamp_visibility_version
        a = stamp_visibility_version({"private": True})
        b = stamp_visibility_version(a)
        assert a[VISIBILITY_VERSION_KEY] != b[VISIBILITY_VERSION_KEY]
        assert {k: v for k, v in b.items() if k != VISIBILITY_VERSION_KEY} == {"private": True}


class TestAutofixRound24:
    """CodeRabbit's full review of #132 at 49e884c."""

    # --- repo_cache: an entry removed between checks is a miss ------------
    def test_vanished_cache_entry_is_expired(self, tmp_path):
        from app.repo_cache import RepoCacheManager
        cache = RepoCacheManager(cache_dir=str(tmp_path / "c"))
        assert cache._is_expired(tmp_path / "c" / "gone.json") is True

    # --- _rmtree_strict: cancellation wins over a worker failure ----------
    async def test_cancellation_propagates_when_the_deletion_also_fails(
            self, tmp_path, monkeypatch):
        import shutil
        import threading

        import app.repo_knowledge as rk
        started, release = threading.Event(), threading.Event()

        def failing_rmtree(path):
            started.set()
            release.wait()  # only the test ends the worker (#132 review)
            raise PermissionError("locked")

        monkeypatch.setattr(shutil, "rmtree", failing_rmtree)
        task = asyncio.create_task(rk._rmtree_strict(tmp_path / "x"))
        try:
            await _wait_started(started, task, release=release)
            task.cancel()
            await asyncio.sleep(0.05)
        finally:
            release.set()
            (result,) = await asyncio.wait_for(
                asyncio.gather(task, return_exceptions=True), timeout=5.0
            )
        assert isinstance(result, asyncio.CancelledError)

    async def test_deletion_failure_still_raises_without_cancellation(
            self, tmp_path, monkeypatch):
        import shutil

        import app.repo_knowledge as rk

        def failing_rmtree(path):
            raise PermissionError("locked")

        monkeypatch.setattr(shutil, "rmtree", failing_rmtree)
        with pytest.raises(PermissionError):
            await rk._rmtree_strict(tmp_path / "x")

    # --- index fast path: a row removed during the refresh ----------------
    async def test_row_removed_during_the_refresh_is_not_an_index_result(
            self, auth_db, knowledge, server_token):
        await _insert_repo(auth_db, URL, OWNER, NAME, metadata_json=json.dumps(
            {"private": True, "visibility_verified": False}))

        async def removed(info, token=None):
            return info, -1

        knowledge.refresh_visibility = removed
        with pytest.raises(RuntimeError, match="was removed while it was being checked"):
            await knowledge.index_repository(URL, guild_id="1")

    # --- a failed commit check drops the id, whatever the checkout says ----
    async def test_failed_commit_check_drops_an_id_the_checkout_marker_repeats(
            self, auth_db, knowledge, server_token, tmp_path):
        (tmp_path / ".git").mkdir()
        first = await _index_with(knowledge, tmp_path, {"private": True, "id": 7})
        assert first.metadata["id"] == 7 and knowledge._checkout_github_id(tmp_path) == 7
        knowledge._commit_in_repository = AsyncMock(return_value=(False, {"at": "2026-01-01T00:00:00", "status": 404, "definite": True}))
        again = await _index_with(knowledge, tmp_path, {"private": True, "id": 7})
        assert "id" not in again.metadata
        assert await auth_db.set_repo_access(again.id, "42", "full", granted_by="1",
                                             expected_github_id=7) is False

    # --- malformed commit JSON is not a transport failure -----------------
    async def test_unreadable_commit_body_keeps_the_http_status(self, knowledge, monkeypatch):
        import aiohttp

        class _Bad:
            status = 200

            async def json(self):
                raise ValueError("not json")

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
                return _Bad()

        monkeypatch.setattr(aiohttp, "ClientSession", _Session)
        from app.repo_knowledge import RepositoryKnowledge
        result = await RepositoryKnowledge._get_commit_json(knowledge, OWNER, NAME, "a" * 40, 5)
        assert result == (None, 200)

    # --- the heal retries a pending identity cleanup despite a backoff ----
    async def test_pending_cleanup_is_not_skipped_by_the_backoff(self, auth_db, knowledge):
        from app.repo_knowledge import IDENTITY_CLEANUP_PENDING_KEY
        from app.time_utils import now_iso
        failed = {"at": now_iso(), "status": 404, "definite": True}
        await _insert_repo(auth_db, URL, OWNER, NAME, metadata_json=json.dumps({
            "private": True, "visibility_verified": True, "id": 5,
            IDENTITY_CLEANUP_PENDING_KEY: True, "visibility_check_failed": failed}))
        seen = []

        async def refresh(info, token=None):
            seen.append(info.id)
            return info, 404

        knowledge.refresh_visibility = refresh
        summary = await knowledge.heal_unverified_visibility(delay_seconds=0)
        assert summary["skipped_recent"] == 0
        assert seen

    # --- usable repos match what can be read --------------------------------
    async def test_restricted_row_without_an_id_is_not_listed_as_usable(self, auth_db):
        import app.tools as tools_mod
        with_id = await _insert_repo(auth_db, URL, OWNER, NAME, guild_id=None,
                                     metadata_json=json.dumps({"id": 5}))
        without_id = await _insert_repo(auth_db, f"https://github.com/{OWNER}/legacy", OWNER,
                                        "legacy", guild_id=None)
        async with auth_db.get_connection() as db:
            for rid in (with_id, without_id):
                await db.execute(
                    "INSERT INTO repo_access_control (repo_id, user_id, access_level, "
                    "granted_by, granted_at) VALUES (?, '42', 'full', '1', "
                    "'2026-01-01T00:00:00')", (rid,))
            await db.commit()
        rows = [await auth_db.get_repository_by_url(URL),
                await auth_db.get_repository_by_url(f"{OWNER}/legacy")]
        usable = await tools_mod.usable_indexed_repos(auth_db, rows, "42")
        assert [r["id"] for r in usable] == [with_id]

    # --- file paths stay inside the granted repository ---------------------
    @pytest.mark.parametrize("path", [
        "../5/contents/x", "src/../../9/contents/secret.py", "./main.py", "/main.py",
        "src//main.py", "", "src\\..\\x",
    ])
    async def test_file_path_with_dot_segments_is_refused(
            self, auth_db, tool_cache, monkeypatch, path):
        import aiohttp

        import app.tools as tools_mod
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME, guild_id=None,
                                     metadata_json=json.dumps({"id": 5}))
        await auth_db.set_repo_access(repo_id, "42", "full", granted_by="1")
        calls = []
        monkeypatch.setattr(aiohttp, "ClientSession", _RoutedSession([], calls))
        with pytest.raises(tools_mod.ToolExecutionError, match="Invalid file path"):
            await tools_mod.get_github_file_content(f"{OWNER}/{NAME}", path,
                                                    guild_id="1", user_id="42")
        assert calls == []

    async def test_file_path_segments_are_encoded_as_data(
            self, auth_db, tool_cache, monkeypatch):
        import aiohttp

        import app.tools as tools_mod
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME, guild_id=None,
                                     metadata_json=json.dumps({"id": 5}))
        await auth_db.set_repo_access(repo_id, "42", "full", granted_by="1")
        calls = []
        body = {"type": "file", "size": 10, "sha": "abc",
                "content": base64.b64encode(b"ok\n").decode()}
        monkeypatch.setattr(aiohttp, "ClientSession",
                            _RoutedSession([("/contents/src/a%3Fb.py", _Resp(200, body))], calls))
        out = await tools_mod.get_github_file_content(f"{OWNER}/{NAME}", "src/a?b.py",
                                                      guild_id="1", user_id="42")
        assert "ok" in out
        assert [u for u, _ in calls] == [
            "https://api.github.com/repositories/5/contents/src/a%3Fb.py"]


class TestAutofixRound25:
    """CodeRabbit's follow-up on #132 at 4aa85e7."""

    async def _removed_during_lookup(self, auth_db, knowledge):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME, metadata_json=json.dumps(
            {"private": True, "visibility_verified": False}))

        async def remove(_n):
            async with auth_db.get_connection() as db:
                await db.execute("DELETE FROM repo_index WHERE id = ?", (repo_id,))
                await db.commit()

        fake, _ = _scripted([({"private": True, "id": 5}, 200)], on_call=remove)
        knowledge._get_repo_json = fake
        return repo_id

    async def test_refresh_reports_a_row_removed_after_its_snapshot(
            self, auth_db, knowledge, server_token):
        repo_id = await self._removed_during_lookup(auth_db, knowledge)
        info = await knowledge.get_repository_by_id(repo_id)
        _, status = await knowledge.refresh_visibility(info)
        assert status == -1
        assert await knowledge.get_repository_by_id(repo_id) is None

    async def test_index_does_not_return_a_row_removed_during_the_lookup(
            self, auth_db, knowledge, server_token):
        await self._removed_during_lookup(auth_db, knowledge)
        with pytest.raises(RuntimeError, match="was removed while it was being checked"):
            await knowledge.index_repository(URL, guild_id="1")

    async def test_heal_skips_a_row_removed_during_the_lookup(
            self, auth_db, knowledge, server_token):
        await self._removed_during_lookup(auth_db, knowledge)
        summary = await knowledge.heal_unverified_visibility(delay_seconds=0)
        assert summary["checked"] == 0 and not summary.get("retry_later")
        assert summary["stopped_on"] is None


class TestAutofixRound26:
    """CodeRabbit's follow-ups on #132 at ef59043."""

    # --- an unreadable commit body schedules another heal pass -------------
    async def test_unreadable_commit_body_is_retried_by_the_heal(
            self, auth_db, knowledge, no_token):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME)
        knowledge._get_commit_json = AsyncMock(return_value=(None, 200))
        fake, _ = _scripted([({"private": False, "id": 7}, 200)])
        knowledge._get_repo_json = fake
        summary = await knowledge.heal_unverified_visibility(delay_seconds=0)
        assert summary["stopped_on"] is None and summary["retry_later"] == 1
        is_private, _, meta, _ = await _row(auth_db, repo_id)
        assert is_private == 1 and meta["visibility_check_failed"]["definite"] is False
        # The next pass checks it again (no definite-failure backoff).
        knowledge._get_commit_json = AsyncMock(
            return_value=({"sha": "deadbeef" + "0" * 32}, 200))
        fake, _ = _scripted([({"private": False, "id": 7}, 200)])
        knowledge._get_repo_json = fake
        summary = await knowledge.heal_unverified_visibility(delay_seconds=0)
        assert summary["skipped_recent"] == 0 and summary["made_public"] == 1

    # --- built-in search: say when a query was not run as a regex ----------
    def test_unsafe_regex_is_reported_not_silently_literal(self, tmp_path):
        from app.repo_search import RepoSearchManager
        (tmp_path / "a.txt").write_text("version 42\n")
        notes = []
        hits = RepoSearchManager._search_files_python(
            tmp_path, "version ([0-9]+)+", "*", 5, 0, None, notes)
        assert hits == []
        assert notes and "matched as literal text" in notes[0]

    def test_plain_literal_needs_no_note(self, tmp_path):
        from app.repo_search import RepoSearchManager
        (tmp_path / "a.txt").write_text("a needle here\n")
        notes = []
        assert RepoSearchManager._search_files_python(
            tmp_path, "needle", "*", 5, 0, None, notes)
        assert notes == []

    def test_literal_match_late_in_a_long_line_is_found(self, tmp_path):
        from app.repo_search import RepoSearchManager
        (tmp_path / "a.txt").write_text("x" * 5000 + " needle\n")
        assert RepoSearchManager._search_files_python(tmp_path, "needle", "*", 5, 0)

    def test_regex_syntax_late_in_a_long_line_is_matched_literally(self, tmp_path):
        from app.repo_search import RepoSearchManager
        (tmp_path / "a.txt").write_text(
            "x" * 5000 + " version 42\n" + "x" * 5000 + " version [0-9]+\n")
        notes = []
        hits = RepoSearchManager._search_files_python(
            tmp_path, "version [0-9]+", "*", 5, 0, None, notes)
        assert [h.line_number for h in hits] == [2]
        assert len(notes) == 1 and "literal text" in notes[0]

    async def test_notes_reach_the_response_and_the_cache(self, tmp_path, monkeypatch):
        import app.repo_search as rs
        from app.repo_cache import RepoCacheManager
        from app.repo_search import RepoSearchManager
        cache = RepoCacheManager(cache_dir=str(tmp_path / "c"))
        mgr = RepoSearchManager(cache)
        monkeypatch.setattr(rs.shutil, "which", lambda name: None)
        (tmp_path / "r").mkdir()
        (tmp_path / "r" / "a.txt").write_text("version 42\n")
        resp = await mgr._search_checkout(tmp_path / "r", OWNER, NAME, "version ([0-9]+)+",
                                          "*", 5, 0)
        assert resp.notes and "literal text" in resp.notes[0]
        await cache.set_search_results("k", resp)
        again = await cache.get_search_results("k")
        assert again.notes == resp.notes


class TestAutofixRound27:
    """Rounds 27-28 on #132 bounded the built-in search's regex windows; the
    built-in search is now literal-only, so anchors are plain text there."""

    @pytest.mark.parametrize("query", ["needle$", r"needle\b", "^needle"])
    def test_anchors_are_literal_text(self, tmp_path, query):
        from app.repo_search import RepoSearchManager
        (tmp_path / "a.txt").write_text("needle\n" + "x" * 594 + " needle\n")
        notes = []
        assert RepoSearchManager._search_files_python(
            tmp_path, query, "*", 5, 0, None, notes) == []
        assert notes
        (tmp_path / "b.txt").write_text("x" * 20000 + " " + query + " y\n")
        hits = RepoSearchManager._search_files_python(tmp_path, query, "*", 5, 0)
        assert [(h.file_path, h.line_number) for h in hits] == [("b.txt", 1)]

    def test_long_line_with_a_costly_pattern_runs_no_regex(self, tmp_path, monkeypatch):
        """A deterministic bound instead of a wall-clock limit: the costly
        pattern is never handed to a regex engine (the built-in search is a
        linear substring test), so it cannot backtrack."""
        import re

        from app.repo_search import RepoSearchManager
        (tmp_path / "a.txt").write_text("a" * 30000 + "x\n")
        assert RepoSearchManager._search_files_python(tmp_path, "aaax", "*", 5, 0)

        def no_regex(*_a, **_k):
            raise AssertionError("the built-in search ran a regular expression")

        notes = []
        with monkeypatch.context() as m:
            for fn in ("compile", "search", "match", "fullmatch", "finditer", "findall",
                       "sub", "subn", "split"):
                m.setattr(re, fn, no_regex)
            hits = RepoSearchManager._search_files_python(
                tmp_path, "a{500,}a{500,}b|a+$", "*", 5, 0, None, notes)
        assert hits == []
        assert notes and "literal text" in notes[0]


class TestOps145:
    """Ops #145 items 3 and 4: a checkout is never lost to a failed
    replacement, and one kept on removal is never deleted by a stale queue."""

    async def test_failed_replacement_clone_keeps_the_old_checkout(
            self, auth_db, knowledge, server_token):
        await _insert_repo(auth_db, URL, OWNER, NAME, metadata_json=json.dumps({"id": 5}))
        calls = []
        clone = TestAutofixRound19()._checkout(knowledge, calls)  # no recorded id

        async def failing_clone(owner, repo, path, token):
            calls.append("clone failed")
            raise RuntimeError("Git clone failed")

        knowledge._clone_into = failing_clone
        fake, _ = _scripted([({"private": True, "id": 5}, 200)])
        knowledge._get_repo_json = fake
        with pytest.raises(RuntimeError, match="Git clone failed"):
            await knowledge.index_repository(URL, guild_id="1", force_refresh=True)
        assert calls == ["reused", "clone failed"]
        assert (clone / "old.txt").read_text(encoding="utf-8") == "earlier repository\n"
        assert not any((knowledge.clone_dir / rk.RECLONE_STAGING_DIR).iterdir())

    async def test_failed_swap_puts_the_old_checkout_back(
            self, auth_db, knowledge, server_token, monkeypatch):
        """PR 99 review: when the new clone cannot be moved into place, the
        old checkout (already moved into staging) is restored, not deleted."""
        await _insert_repo(auth_db, URL, OWNER, NAME, metadata_json=json.dumps({"id": 5}))
        calls = []
        clone = TestAutofixRound19()._checkout(knowledge, calls)  # no recorded id

        async def good_clone(owner, repo, path, token):
            calls.append("cloned")
            (path / ".git").mkdir(parents=True)

        knowledge._clone_into = good_clone
        fake, _ = _scripted([({"private": True, "id": 5}, 200)])
        knowledge._get_repo_json = fake
        real_replace = os.replace

        def replace(src, dst):
            if Path(src).name == "new":
                raise OSError("swap failed")
            return real_replace(src, dst)

        monkeypatch.setattr(rk.os, "replace", replace)
        with pytest.raises(OSError, match="swap failed"):
            await knowledge.index_repository(URL, guild_id="1", force_refresh=True)
        assert (clone / "old.txt").read_text(encoding="utf-8") == "earlier repository\n"
        assert not any((knowledge.clone_dir / rk.RECLONE_STAGING_DIR).iterdir())

    async def test_keeping_a_checkout_clears_its_queued_deletion(self, auth_db, knowledge):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME)
        clone = knowledge._safe_clone_path(OWNER, NAME)
        clone.mkdir(parents=True)
        assert await knowledge._add_pending_clone_deletion(OWNER, NAME)
        # The retry at the start of the removal must not delete it either:
        # the row still uses it.
        assert await knowledge.remove_repository(repo_id, delete_clone=False) == rk.CLONE_PRESERVED
        assert clone.exists()
        assert knowledge._read_pending_clone_deletions() == []
        summary = await knowledge.retry_pending_clone_deletions()
        assert summary["deleted"] == 0 and clone.exists()

    async def test_keeping_fails_and_keeps_the_row_when_the_queue_cannot_be_cleared(
            self, auth_db, knowledge, monkeypatch):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME)
        clone = knowledge._safe_clone_path(OWNER, NAME)
        clone.mkdir(parents=True)
        assert await knowledge._add_pending_clone_deletion(OWNER, NAME)

        def broken_write(entries):
            raise OSError("read-only volume")

        monkeypatch.setattr(knowledge, "_write_pending_clone_deletions", broken_write)
        with pytest.raises(rk.RepoRemovalBlocked, match="was not removed"):
            await knowledge.remove_repository(repo_id, delete_clone=False)
        assert await knowledge.get_repository_by_id(repo_id) is not None
        assert clone.exists()


class TestOps145DeadlockWatchdog:
    """Ops #145 item 1: a child that never stops ends the run within a bound
    instead of hanging teardown."""

    async def test_a_deadlocked_child_ends_the_run_after_the_grace(self):
        import threading

        release = threading.Event()
        exited = []
        task = asyncio.create_task(asyncio.to_thread(release.wait))
        try:
            thread = _arm_deadlock_watchdog(task, grace=0.3, exit_fn=exited.append)
            await asyncio.to_thread(thread.join, 5)
            assert exited == [DEADLOCK_EXIT_CODE]
        finally:
            release.set()
            await task

    async def test_a_child_that_stops_in_time_is_left_alone(self):
        exited = []
        task = asyncio.create_task(asyncio.sleep(0.05))
        thread = _arm_deadlock_watchdog(task, grace=5, exit_fn=exited.append)
        await task
        await asyncio.to_thread(thread.join, 5)
        assert not thread.is_alive() and exited == []

    async def test_a_child_that_stops_during_the_last_sleep_is_left_alone(self):
        class Flips:
            """Not done at the first check, done by the one after the loop."""
            def __init__(self):
                self.calls = 0

            def done(self):
                self.calls += 1
                return self.calls > 1

        exited = []
        thread = _arm_deadlock_watchdog(Flips(), grace=0.1, exit_fn=exited.append)
        await asyncio.to_thread(thread.join, 5)
        assert exited == []

    async def test_it_still_ends_the_run_when_stderr_fails(self, monkeypatch):
        import threading

        class Broken:
            def write(self, *_):
                raise OSError("closed")

            def flush(self):
                pass

        monkeypatch.setattr(sys, "stderr", Broken())
        release = threading.Event()
        exited = []
        task = asyncio.create_task(asyncio.to_thread(release.wait))
        try:
            thread = _arm_deadlock_watchdog(task, grace=0.1, exit_fn=exited.append)
            await asyncio.to_thread(thread.join, 5)
            assert exited == [DEADLOCK_EXIT_CODE]
        finally:
            release.set()
            await task

    async def test_cancel_and_drain_arms_it_for_a_child_that_cannot_stop(self, monkeypatch):
        import threading

        armed = []
        monkeypatch.setattr(
            sys.modules[__name__], "_arm_deadlock_watchdog", lambda t, **k: armed.append(t)
        )
        release = threading.Event()

        async def stubborn():
            while not release.is_set():
                try:
                    await asyncio.sleep(0.01)
                except asyncio.CancelledError:
                    pass  # swallows every cancellation: a deadlock

        task = asyncio.create_task(stubborn())
        await asyncio.sleep(0.02)  # started: a cancel before its first step would end it
        try:
            with pytest.raises(AssertionError, match="deadlocked"):
                await _cancel_and_drain(task, attempts=2, wait=0.05)
            assert armed == [task]
        finally:
            release.set()
            # A cancellation may still be pending: wait without raising it.
            await asyncio.wait({task}, timeout=5)
            assert task.done()
