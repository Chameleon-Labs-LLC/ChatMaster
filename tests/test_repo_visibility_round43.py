"""PR #132 review round 43.

Covers:
- advice for a global row names a direct message only when commands are
  offered there; with guild-scoped commands it sends a moderator to index
  the repository in a server instead (rb-0118)
- a /repo index wake that arrives during or after shutdown starts no heal
- GitHub's Retry-After (429, or 403 with the header) reaches the heal
  summary, and the bot waits at least that long before the next pass, by
  the timer and after a wake
- ripgrep that exits with an error after the cap was reached is a failure
- the built-in search reads BOM-marked UTF-16 files as text
- stored metadata never carries NaN or Infinity forward
- a cancellation that arrives while a failed checkout deletion is recorded
  propagates from /repo remove
- an index that promotes a restricted row to public deletes its index
  checkout before the public row is committed (and fails closed)
- the probe tests' session fake sees session-level credentials
"""
from __future__ import annotations

import asyncio
import email.utils
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Dict
from unittest.mock import AsyncMock

import pytest

import app.discord_client as dc
import app.repo_knowledge as rk
import app.repo_search as rs
import app.tools as tools_mod
from app.repo_cache import RepoCacheManager
from app.repo_metadata import parse_metadata_json
from app.repo_search import RepoSearchManager
from app.tools import ToolExecutionError
from tests import test_repo_visibility_review as _review
from tests.test_repo_visibility_review import NAME, OWNER, URL, _insert_repo, _row, _scripted
from tests.test_repo_visibility_round38 import _failing_rmtree, _make_checkout, _pending

auth_db = _review.auth_db
knowledge = _review.knowledge
no_token = _review.no_token
server_token = _review.server_token


FROZEN_NOW = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)


def freeze_github_clock(monkeypatch, now: datetime = FROZEN_NOW) -> datetime:
    """Fix the clock repo_knowledge reads Retry-After and X-RateLimit-Reset
    deadlines against (its ``datetime.now``); returns that time."""

    class _FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return now if tz is not None else now.replace(tzinfo=None)

    monkeypatch.setattr(rk, "datetime", _FixedDatetime)
    return now


@pytest.fixture(autouse=True)
def _fresh_state(monkeypatch):
    monkeypatch.setitem(rk._CLONE_LOCKS, f"{OWNER}/{NAME}".lower(), asyncio.Lock())
    monkeypatch.setattr(tools_mod, "_dm_commands_available", True)


# ------------------------------- 4866263096: DM advice follows the scope


class TestScopeAwareDmAdvice:
    @pytest.mark.parametrize("scope, guild_id, dm", [
        ("guild", 123, False),
        ("GUILD", 123, False),
        ("guild", None, True),   # no guild to register in: commands are global
        ("global", 123, True),
        (None, 123, False),      # the config default is "guild"
    ])
    def test_configure(self, scope, guild_id, dm):
        tools_mod.configure_command_scope(scope, guild_id)
        assert tools_mod._dm_commands_available is dm

    def test_global_scope_keeps_the_dm_advice(self):
        tools_mod.configure_command_scope("global", 123)
        who, where = tools_mod._rebuild_scope({"guild_id": None})
        assert who == "a bot administrator"
        assert "in a direct message" in where
        assert "--scope global" not in where

    def test_guild_scope_points_at_a_server(self):
        # rb-0118: a direct message offers no commands under guild scope, so
        # a moderator indexes the repository in a server, giving it its own
        # row; the advice names neither a direct message nor /repo remove.
        tools_mod.configure_command_scope("guild", 123)
        who, where = tools_mod._rebuild_scope({"guild_id": None})
        assert who == "a moderator"
        assert where.startswith("in the server where the bot's commands are available ")
        assert "its own index" in where
        for absent in ("in a direct message with the bot", "--scope global", "/repo remove"):
            assert absent not in where

    @pytest.mark.parametrize("scope, dm", [("global", True), ("guild", False)])
    def test_global_row_grant_follows_the_scope(self, scope, dm):
        tools_mod.configure_command_scope(scope, 123)
        grant = tools_mod._grant_handoff({"guild_id": None})
        assert ("in a direct message with the bot" in grant) is dm
        assert "/repo access" in grant
        if not dm:
            assert grant.startswith("A moderator can first index it with `/repo index` in the "
                                    "server where the bot's commands are available")
            assert "a bot administrator can then grant access there" in grant
            assert "/repo remove" not in grant
            assert "ask again in that server" in grant

    def test_after_index_grant_skips_the_index_step(self):
        tools_mod.configure_command_scope("guild", 123)
        assert tools_mod._grant_handoff({"guild_id": None}, after_index=True) == (
            "A bot administrator can then grant access in that server with "
            "`/repo access`.")
        tools_mod.configure_command_scope("global", 123)
        assert tools_mod._grant_handoff({"guild_id": None}, after_index=True) == (
            tools_mod._grant_handoff({"guild_id": None}))

    @pytest.mark.parametrize("scope", ["global", "guild"])
    def test_server_row_grant_is_unchanged(self, scope):
        tools_mod.configure_command_scope(scope, 123)
        assert tools_mod._grant_handoff({"guild_id": "1"}) == (
            "A bot administrator can grant access with `/repo access` in the server "
            "that indexed it."
        )

    @pytest.mark.parametrize("scope, hint", [("global", False), ("guild", True)])
    def test_server_row_advice_is_unchanged(self, scope, hint):
        tools_mod.configure_command_scope(scope, 123)
        assert tools_mod._rebuild_scope({"guild_id": "1"}) == (
            "a moderator", "in the server that indexed it")

    @pytest.mark.parametrize("scope, dm", [("global", True), ("guild", False)])
    async def test_refused_global_read(self, scope, dm):
        # No row id: nothing is demoted, the global-row refusal is raised.
        tools_mod.configure_command_scope(scope, 123)
        with pytest.raises(ToolExecutionError) as e:
            await tools_mod._deny_stale_public({"guild_id": None}, "o", "r")
        text = str(e.value)
        assert ("in a direct message with the bot" in text) is dm
        assert "--scope global" not in text
        assert "`/repo index repo_url:o/r rebuild:True`" in text
        if not dm:
            assert "A moderator can re-check it" in text
            assert "commands are available (it is a global index, shared by every server" in text


# ------------------------------- 4866263122: no heal after shutdown began


class TestWakeAfterShutdown:
    def test_wake_after_close_starts_nothing(self, monkeypatch):
        bot = dc.BBSBot.__new__(dc.BBSBot)
        bot._repo_visibility_heal_closed = True
        bot._repo_visibility_heal_wake = asyncio.Event()
        bot._repo_visibility_heal_task = None
        monkeypatch.setattr(dc.asyncio, "create_task", AssertionError)
        dc.BBSBot._wake_repo_visibility_heal(bot)
        assert bot._repo_visibility_heal_task is None
        assert not bot._repo_visibility_heal_wake.is_set()


# ------------------------------- summary (a): Retry-After


def _response(status, headers=None, body=""):
    return SimpleNamespace(status=status, headers=headers or {},
                           text=AsyncMock(return_value=body))


class TestRetryAfterStatus:
    async def test_429_carries_the_wait(self):
        status = await rk._github_status(_response(429, {"Retry-After": "1800"}))
        assert status == 429 and status.retry_after == 1800.0

    async def test_403_with_retry_after_is_a_rate_limit(self):
        status = await rk._github_status(_response(
            403, {"Retry-After": "120", "X-RateLimit-Remaining": "10"}, "forbidden"))
        assert status == 403 and status.retry_after == 120.0
        assert not rk._is_permission_denied(status)

    async def test_http_date(self, monkeypatch):
        # A fixed clock for the parser: the exact wait, whatever the wall
        # clock does meanwhile (#132 review).
        now = freeze_github_clock(monkeypatch)
        when = now + timedelta(seconds=600)
        status = await rk._github_status(_response(
            429, {"Retry-After": email.utils.format_datetime(when, usegmt=True)}))
        assert status.retry_after == 600.0

    @pytest.mark.parametrize("headers", [{}, {"Retry-After": "soon"}, {"Retry-After": "0"},
                                         {"Retry-After": "nan"}])
    async def test_no_usable_wait_is_a_plain_status(self, headers):
        status = await rk._github_status(_response(429, headers))
        assert status == 429 and not hasattr(status, "retry_after")

    async def test_permission_refusal_is_unchanged(self):
        status = await rk._github_status(_response(
            403, {"X-RateLimit-Remaining": "10"}, "Resource not accessible"))
        assert rk._is_permission_denied(status)

    async def test_heal_summary_reports_it(self, auth_db, knowledge, no_token):
        for n in ("a", "b"):
            await _insert_repo(auth_db, f"https://github.com/o/{n}", "o", n)
        fake, calls = _scripted([(None, rk.RateLimitedStatus(429, 1800.0))])
        knowledge._get_repo_json = fake
        summary = await knowledge.heal_unverified_visibility(delay_seconds=0)
        assert len(calls) == 1
        assert summary["stopped_on"] == 429 and summary["retry_after"] == 1800.0

    async def test_heal_summary_without_header(self, auth_db, knowledge, no_token):
        await _insert_repo(auth_db, "https://github.com/o/a", "o", "a")
        knowledge._get_repo_json, _ = _scripted([(None, 429)])
        summary = await knowledge.heal_unverified_visibility(delay_seconds=0)
        assert summary["stopped_on"] == 429 and "retry_after" not in summary


def _heal_bot(summaries, wake=None):
    knowledge = SimpleNamespace(heal_unverified_visibility=AsyncMock(side_effect=summaries))
    bot = SimpleNamespace(storage=SimpleNamespace(
        get_repo_knowledge=AsyncMock(return_value=knowledge)))
    if wake is not None:
        bot._repo_visibility_heal_wake = wake
    return bot, knowledge


def freeze_heal_clock(monkeypatch, start: float = 1000.0) -> Dict[str, float]:
    """Fix the monotonic clock the heal loop measures Retry-After on
    (dc._heal_clock), never the running loop's; returns the mutable clock,
    so a test advances it explicitly (#132 review)."""
    clock = {"now": start}
    monkeypatch.setattr(dc, "_heal_clock", lambda: clock["now"])
    return clock


class TestHealWaitsForRetryAfter:
    async def test_timer(self, monkeypatch):
        real_sleep = asyncio.sleep
        sleeps = []
        freeze_heal_clock(monkeypatch)

        async def sleep(delay, *a, **k):
            sleeps.append(delay)
            await real_sleep(0)

        monkeypatch.setattr(dc.asyncio, "sleep", sleep)
        bot, knowledge = _heal_bot([{"stopped_on": 429, "retry_after": 1800.0}, {}])
        await asyncio.wait_for(dc.BBSBot._heal_repo_visibility(
            bot, initial_delay=0, retry_delay=900), 5)
        assert knowledge.heal_unverified_visibility.await_count == 2
        # Exactly GitHub's wait: an early retry (even by seconds) fails
        assert sleeps == [0, 1800.0]

    async def test_timer_keeps_the_backoff_without_header(self, monkeypatch):
        real_sleep = asyncio.sleep
        sleeps = []

        async def sleep(delay, *a, **k):
            sleeps.append(delay)
            await real_sleep(0)

        monkeypatch.setattr(dc.asyncio, "sleep", sleep)
        bot, _ = _heal_bot([{"stopped_on": 429}, {}])
        await asyncio.wait_for(dc.BBSBot._heal_repo_visibility(
            bot, initial_delay=0, retry_delay=900), 5)
        assert sleeps == [0, 900]

    # Woken at once, or 600 s into the 1800 s wait: the pause after the wake
    # is exactly what is left of the server's wait, never less (#132 review).
    @pytest.mark.parametrize("woken_after, left", [(0.0, 1800.0), (600.0, 1200.0)])
    async def test_wake(self, monkeypatch, woken_after, left):
        real_sleep, real_wait_for = asyncio.sleep, asyncio.wait_for
        sleeps, timeouts = [], []
        clock = freeze_heal_clock(monkeypatch)

        async def sleep(delay, *a, **k):
            sleeps.append(delay)
            await real_sleep(0)

        async def wait_for(aw, timeout):
            # The retry wait is woken by /repo index after woken_after s.
            timeouts.append(timeout)
            aw.close()
            clock["now"] += woken_after
            return True

        monkeypatch.setattr(dc.asyncio, "sleep", sleep)
        monkeypatch.setattr(dc.asyncio, "wait_for", wait_for)
        bot, knowledge = _heal_bot(
            [{"stopped_on": 429, "retry_after": 1800.0}, {}], wake=asyncio.Event())
        await real_wait_for(dc.BBSBot._heal_repo_visibility(
            bot, initial_delay=30, retry_delay=900), 5)
        assert knowledge.heal_unverified_visibility.await_count == 2
        assert timeouts == [1800.0]
        assert sleeps == [30, left]


# ------------------------------- 4866263092: rg failure after the cap


class _ExitedRg:
    """A ripgrep process that has already exited (code ``code``) with
    ``output`` on stdout; kill() on it changes nothing, as on a real
    process that has ended."""

    def __init__(self, output, code, limit):
        self.stdout = asyncio.StreamReader(limit=limit)
        self.stderr = asyncio.StreamReader(limit=limit)
        self.stdout.feed_data(output)
        self.stdout.feed_eof()
        self.stderr.feed_data(b"rg: a.py: Permission denied\n")
        self.stderr.feed_eof()
        self.returncode = None
        self._code = code

    def kill(self):
        if self._code is None:
            self._code = -9

    async def wait(self):
        self.returncode = self._code
        return self.returncode


def _rg_match(path, number, text):
    return (json.dumps({"type": "match", "data": {
        "path": {"text": path}, "line_number": number,
        "lines": {"text": text + "\n"}}}) + "\n").encode()


class TestRipgrepStatusAfterTheCap:
    async def _search(self, tmp_path, monkeypatch, code):
        monkeypatch.setattr(rs.shutil, "which", lambda name: "rg")
        output = b"".join(_rg_match("a.py", n, "q here") for n in (1, 2, 3))

        async def fake_exec(*args, **kw):
            return _ExitedRg(output, code, kw.get("limit", 2 ** 16))

        monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
        mgr = RepoSearchManager(RepoCacheManager(cache_dir=str(tmp_path / "c")))
        return await mgr._search_checkout(tmp_path, OWNER, NAME, "q", "*", 1, 0)

    async def test_error_exit_fails(self, tmp_path, monkeypatch):
        with pytest.raises(RuntimeError, match="Local repository search failed"):
            await self._search(tmp_path, monkeypatch, 2)

    @pytest.mark.parametrize("code", [None, 0, 1])  # None: still running, then killed
    async def test_stopped_or_clean_exit_is_capped(self, tmp_path, monkeypatch, code):
        response = await self._search(tmp_path, monkeypatch, code)
        assert response.truncated and len(response.results) == 1


# ------------------------------- summary (b): UTF-16 in the built-in search


class TestBuiltinUtf16:
    @pytest.mark.parametrize("data", [
        "first line\r\nhas the needle\r\n".encode("utf-16"),                 # BOM, LE
        b"\xfe\xff" + "first line\nhas the needle\n".encode("utf-16-be"),     # BOM, BE
    ])
    def test_bom_marked_utf16_is_searched(self, tmp_path, data):
        (tmp_path / "notes.txt").write_bytes(data)
        results = RepoSearchManager._search_files_python(tmp_path, "needle", "*", 5, 0)
        assert [(r.file_path, r.line_number, r.line_content) for r in results] == [
            ("notes.txt", 2, "has the needle")]

    def test_binary_is_still_skipped(self, tmp_path):
        (tmp_path / "blob.bin").write_bytes(b"needle\0\0\0needle")
        (tmp_path / "utf32.txt").write_bytes("needle".encode("utf-32"))
        assert RepoSearchManager._search_files_python(tmp_path, "needle", "*", 5, 0) == []


# ------------------------------- summary (d): non-finite metadata numbers


class TestNonFiniteMetadata:
    def test_nan_and_infinity_read_as_null(self):
        meta = parse_metadata_json(
            '{"id": 5, "stars": NaN, "a": Infinity, "b": -Infinity, "c": 1e999, "d": 1.5}')
        assert meta == {"id": 5, "stars": None, "a": None, "b": None, "c": None, "d": 1.5}
        # What a refresh writes back is valid JSON for SQLite
        con = sqlite3.connect(":memory:")
        try:
            assert con.execute("SELECT json_valid(?)", (json.dumps(meta),)).fetchone()[0] == 1
        finally:
            con.close()

    def test_valid_metadata_is_unchanged(self):
        raw = '{"id": 5, "private": true, "stars": 12, "ratio": 0.25, "x": null}'
        assert parse_metadata_json(raw) == json.loads(raw)


# ------------------------------- 4866263085: cancellation while recording


class TestCancelWhileRecordingTheRetry:
    async def test_remove_propagates_the_cancellation(self, auth_db, knowledge,
                                                      monkeypatch):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME)
        _make_checkout(knowledge)
        _failing_rmtree(monkeypatch, 5)
        entered, gate = asyncio.Event(), asyncio.Event()
        real = knowledge._add_pending_clone_deletion

        async def gated(owner, name):
            entered.set()
            await gate.wait()
            return await real(owner, name)

        knowledge._add_pending_clone_deletion = gated
        task = asyncio.create_task(knowledge.remove_repository(repo_id))
        try:
            await asyncio.wait_for(entered.wait(), 5)
            task.cancel()
            await asyncio.sleep(0)
            gate.set()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, 5)
        finally:
            # Also when entered.wait() timed out: the removal must not block
            # on the gate during fixture teardown (#132 review).
            gate.set()
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        # The record was still completed before the cancellation propagated
        assert _pending(knowledge) == [(OWNER, NAME)]

    async def test_without_cancellation_reports_the_failure(self, auth_db, knowledge,
                                                            monkeypatch):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME)
        _make_checkout(knowledge)
        _failing_rmtree(monkeypatch, 5)
        assert await knowledge.remove_repository(repo_id) == rk.CLONE_FAILED


# ------------------------------- 4866263081: index promotion drops the checkout


def _promotion_setup(knowledge):
    checkout = _make_checkout(knowledge)

    async def clone(*a, **k):
        # The identity check before the rebuild drops the old checkout:
        # each clone makes a fresh one at the same path.
        return _make_checkout(knowledge)

    knowledge._clone_repository_unlocked = AsyncMock(side_effect=clone)
    new_sha = "cafef00d" + "0" * 32
    knowledge._get_commit_sha = AsyncMock(return_value=new_sha)
    knowledge._get_repo_json, _ = _scripted([({"private": False, "id": 9}, 200)] * 4)
    knowledge._get_commit_json = AsyncMock(side_effect=[
        (None, 404), ({"sha": new_sha}, 200),
    ])
    return checkout


_PROMOTION_META = {
    "private": True, "visibility_verified": False, "id": 9,
    "visibility_reindex_needed": True,
    "visibility_check_failed": rk.RepositoryKnowledge._failure_record(
        200, "GitHub repository id changed (renamed or replaced)", True),
}


def _spy_deletions_after_collect(knowledge, monkeypatch, auth_db, repo_id, fail):
    """Once the rebuilt index has read the checkout, every checkout deletion
    first reads the row through a separate connection (what readers see at
    that moment), then deletes (or raises when ``fail``). Returns the list
    of (path, row state) seen."""
    seen = []
    collect = knowledge._collect_files_and_symbols
    real_rmtree = rk._rmtree_strict

    def collect_then_spy(*a, **k):
        prepared = collect(*a, **k)

        async def rmtree(path):
            seen.append((path, (await _row(auth_db, repo_id))[:2]))
            if fail:
                raise PermissionError(f"locked: {path}")
            await real_rmtree(path)

        monkeypatch.setattr(rk, "_rmtree_strict", rmtree)
        return prepared

    knowledge._collect_files_and_symbols = collect_then_spy
    return seen


class TestIndexPromotionDropsTheCheckout:
    async def test_checkout_is_deleted_and_the_index_kept(self, auth_db, knowledge,
                                                          server_token, monkeypatch):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME,
                                     metadata_json=json.dumps(_PROMOTION_META))
        checkout = _promotion_setup(knowledge)
        seen = _spy_deletions_after_collect(knowledge, monkeypatch, auth_db, repo_id, False)
        info = await knowledge.index_repository(URL, guild_id="1")
        assert info.id == repo_id
        assert info.is_private is False and info.access_level == "public"
        assert info.file_count >= 1  # read before the checkout went
        assert not checkout.exists()
        # Publication order: readers still saw the restricted row while the
        # checkout was being deleted (#132 review).
        assert [p for p, _ in seen][:1] == [checkout]
        assert all(state == (1, "private_filtered") for _, state in seen)

    async def test_failed_deletion_keeps_the_row_restricted(self, auth_db, knowledge,
                                                            server_token, monkeypatch):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME,
                                     metadata_json=json.dumps(_PROMOTION_META))
        # The previous index: it must survive a promotion that fails (#132
        # review).
        symbol_id = await _review._seed_index(auth_db, repo_id)
        checkout = _promotion_setup(knowledge)
        # Deletions fail only once the rebuilt index has read the checkout:
        # the promotion's own deletion is the one that fails.
        seen = _spy_deletions_after_collect(knowledge, monkeypatch, auth_db, repo_id, True)
        with pytest.raises(OSError):
            await knowledge.index_repository(URL, guild_id="1")
        assert [p for p, _ in seen][:1] == [checkout]
        # Restricted when the deletion started, not only after the failure
        # (#132 review).
        assert all(state == (1, "private_filtered") for _, state in seen)
        assert (await _row(auth_db, repo_id))[:2] == (1, "private_filtered")
        assert checkout.exists()
        # Read through a separate connection: the old file, symbol and doc
        # are still there, and none of the rebuilt entries was committed.
        assert await _review._symbol_exists(auth_db, symbol_id)
        async with auth_db.get_connection() as db:
            async with db.execute(
                "SELECT file_path FROM repo_files WHERE repo_id = ?", (repo_id,)
            ) as cur:
                assert [r[0] for r in await cur.fetchall()] == ["secret.py"]
            async with db.execute(
                "SELECT content FROM repo_docs WHERE repo_id = ?", (repo_id,)
            ) as cur:
                assert [r[0] for r in await cur.fetchall()] == ["private README"]


# ------------------------------- 4866263104: the session fake sees credentials


def test_token_session_fake_sees_session_credentials():
    from tests.test_repo_round38_tools import _TokenSession

    calls, ctor = [], []
    fake = _TokenSession({}, calls, ctor)
    fake(headers={"authorization": "token x"}).get("u")
    fake(auth=object()).get("u")
    fake().get("u", headers={"AUTHORIZATION": "token x"})
    fake().get("u", auth=object())
    fake(headers={"Accept": "json"}).get("u", headers={"Accept": "json"})
    assert [authed for _, authed in calls] == [True, True, True, True, False]
