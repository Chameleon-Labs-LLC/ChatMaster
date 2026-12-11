"""PR #132 review round 37: case variants in /repo index, committed reads
for the rebuild baselines, no membership request after a rate-limited
proof during indexing, cache cleanup with an unknown expiry, and symbol
listings without a WAL checkpoint or per-file path queries.

Covers:
- /repo index (rebuild included) spelled in another case than the guild's
  existing row indexes that row under its stored URL, owner/name and id,
  never a second row; several legacy rows that differ only in case and none
  matching exactly are refused (the exact spelling is required)
- every row read of the rebuild path (first read, baseline, re-read, final
  comparison) runs under the write lock
- an index whose anonymous public proof ends on a stop status (429, failed
  request) sends no membership request: the row stays restricted, with no
  grantable id and a deferred (non-definite) identity record
- cleanup_expired() deletes only entries confirmed expired; a stat error is
  a miss for readers and leaves the entry in place
- list_repository_symbols closes its Storage without a WAL checkpoint, on
  every path; close_all_connections() still checkpoints by default
- search_symbols returns each symbol's file path from the same SELECT, and
  the listing makes no per-file repo_files query
"""
from __future__ import annotations

import asyncio
import os
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import app.repo_knowledge as rk
from app.repo_cache import RepoCacheManager
from tests import test_repo_visibility_review as _review
from tests.test_repo_visibility_review import (
    NAME,
    OWNER,
    URL,
    _insert_repo,
    _row,
    _scripted,
)

# The shared fixtures, bound by assignment so pytest finds them here.
auth_db = _review.auth_db
knowledge = _review.knowledge
no_token = _review.no_token
server_token = _review.server_token

LOWER_URL = URL.lower()


@pytest.fixture(autouse=True)
def _fresh_clone_lock(monkeypatch):
    """A fresh clone lock per test (see round 33)."""
    monkeypatch.setitem(rk._CLONE_LOCKS, f"{OWNER}/{NAME}".lower(), asyncio.Lock())


def _checkout(tmp_path):
    (tmp_path / ".git").mkdir(exist_ok=True)
    (tmp_path / "main.py").write_text("def helper():\n    return 1\n", encoding="utf-8")
    return tmp_path


async def _index(knowledge, tmp_path, url, repo_json, **kw):
    knowledge._clone_repository_unlocked = AsyncMock(return_value=_checkout(tmp_path))
    knowledge._get_commit_sha = AsyncMock(return_value="deadbeef")
    knowledge._get_repo_json, calls = _scripted([(repo_json, 200), (repo_json, 200)])
    info = await knowledge.index_repository(url, guild_id="1", **kw)
    return info, calls


async def _guild_rows(storage, guild_id="1"):
    async with storage.get_connection() as db:
        async with db.execute(
            "SELECT id, repo_url FROM repo_index WHERE guild_id IS ? ORDER BY id", (guild_id,)
        ) as cur:
            return [tuple(r) for r in await cur.fetchall()]


# --- 1. case variants resolve to the existing row ---------------------------


class TestIndexCaseVariant:
    @pytest.mark.parametrize("kw", [{"force_refresh": True}, {"reclone": True}])
    async def test_other_spelling_rebuilds_the_existing_row(
            self, auth_db, knowledge, server_token, tmp_path, kw):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME)
        info, _ = await _index(knowledge, tmp_path, LOWER_URL, {"private": True, "id": 7}, **kw)
        assert info.id == repo_id
        assert info.repo_url == URL
        assert (info.repo_owner, info.repo_name) == (OWNER, NAME)
        assert await _guild_rows(auth_db) == [(repo_id, URL)]
        # The checkout used is the stored spelling's
        knowledge._clone_repository_unlocked.assert_awaited()
        assert knowledge._clone_repository_unlocked.await_args.args[:2] == (OWNER, NAME)

    async def test_owner_repo_form_in_another_case(
            self, auth_db, knowledge, server_token, tmp_path):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME)
        info, _ = await _index(knowledge, tmp_path, f"{OWNER.upper()}/{NAME.lower()}",
                               {"private": True, "id": 7}, force_refresh=True)
        assert info.id == repo_id and info.repo_url == URL
        assert len(await _guild_rows(auth_db)) == 1

    async def test_several_case_variants_require_the_exact_spelling(
            self, auth_db, knowledge, server_token, tmp_path):
        first = await _insert_repo(auth_db, URL, OWNER, NAME)
        upper = URL.replace(OWNER, OWNER.upper())
        second = await _insert_repo(auth_db, upper, OWNER.upper(), NAME)
        with pytest.raises(ValueError, match="exact spelling"):
            await _index(knowledge, tmp_path, LOWER_URL, {"private": True, "id": 7},
                         force_refresh=True)
        assert await _guild_rows(auth_db) == [(first, URL), (second, upper)]
        # The exact stored spelling still works, and indexes that row
        info, _ = await _index(knowledge, tmp_path, URL, {"private": True, "id": 7},
                               force_refresh=True)
        assert info.id == first
        assert len(await _guild_rows(auth_db)) == 2

    async def test_other_guilds_row_is_not_used(
            self, auth_db, knowledge, server_token, tmp_path):
        other = await _insert_repo(auth_db, URL, OWNER, NAME, guild_id="2")
        info, _ = await _index(knowledge, tmp_path, LOWER_URL, {"private": True, "id": 7},
                               force_refresh=True)
        assert info.id != other
        assert await _guild_rows(auth_db, "2") == [(other, URL)]

    async def test_resolver_matches_storage_lookup(self, auth_db, knowledge):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME)
        row = await knowledge._resolve_repository(LOWER_URL, "1")
        stored = await auth_db.get_repository_by_url(LOWER_URL, "1")
        assert row.id == repo_id == stored["id"]
        assert await knowledge._resolve_repository(LOWER_URL, "2") is None


# --- 2. rebuild baselines read committed state ------------------------------


class TestRebuildReadsUnderWriteLock:
    @pytest.mark.parametrize("kw", [{"force_refresh": True}, {"reclone": True}])
    async def test_every_row_read_holds_the_write_lock(
            self, auth_db, knowledge, server_token, tmp_path, kw):
        await _insert_repo(auth_db, URL, OWNER, NAME)
        real = knowledge._resolve_repository
        held = []

        async def spy(url, guild_id=None):
            held.append(knowledge._write_lock.locked())
            return await real(url, guild_id)

        knowledge._resolve_repository = spy
        # Network and filesystem work runs without the write lock
        real_clone_lock_state = []

        async def clone(owner, repo, token):
            real_clone_lock_state.append(knowledge._write_lock.locked())
            return _checkout(tmp_path)

        knowledge._get_commit_sha = AsyncMock(return_value="deadbeef")
        knowledge._get_repo_json, _ = _scripted([({"private": True, "id": 7}, 200)] * 2)
        knowledge._clone_repository_unlocked = clone
        await knowledge.index_repository(URL, guild_id="1", **kw)
        # First read, baseline, re-read, final comparison
        assert len(held) == 4 and all(held), held
        assert real_clone_lock_state == [False]


# --- 3. no membership request after a rate-limited proof (index) ------------


class TestIndexProofStopSkipsMembership:
    @pytest.mark.parametrize("proof_status", [429, 0])
    async def test_tokenless_index_defers_the_identity(
            self, auth_db, knowledge, no_token, tmp_path, proof_status):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME)
        knowledge._get_commit_json = AsyncMock(return_value=(None, proof_status))
        knowledge._commit_in_repository = AsyncMock(
            side_effect=AssertionError("no membership request after a stop status"))
        info, _ = await _index(knowledge, tmp_path, URL, {"private": False, "id": 77},
                               force_refresh=True)
        knowledge._commit_in_repository.assert_not_awaited()
        assert info.id == repo_id
        is_private, level, meta, _ = await _row(auth_db, repo_id)
        assert (is_private, level) == (1, "private_filtered")
        assert "id" not in meta
        record = meta[rk.IDENTITY_UNRESOLVED_KEY]
        assert record["status"] == proof_status and record["definite"] is False
        assert not rk.RepositoryKnowledge._heal_settled(meta)
        assert await auth_db.set_repo_access(repo_id, "42", "full", granted_by="1") is False

    async def test_definite_proof_failure_still_checks_membership(
            self, auth_db, knowledge, no_token, tmp_path):
        await _insert_repo(auth_db, URL, OWNER, NAME)
        knowledge._get_commit_json = AsyncMock(return_value=(None, 404))
        knowledge._commit_in_repository = AsyncMock(return_value=(True, None))
        await _index(knowledge, tmp_path, URL, {"private": False, "id": 77},
                     force_refresh=True)
        knowledge._commit_in_repository.assert_awaited_once()


# --- 4. cache cleanup with an unknown expiry --------------------------------


class TestCacheCleanupUnknownExpiry:
    async def test_stat_error_is_a_miss_but_not_deleted(self, tmp_path, monkeypatch):
        cache = RepoCacheManager(cache_dir=str(tmp_path / "cache"), default_ttl_seconds=60)
        fresh = cache.cache_dir / "metadata" / "fresh.json"
        fresh.write_text("{}", encoding="utf-8")
        old = cache.cache_dir / "metadata" / "old.json"
        old.write_text("{}", encoding="utf-8")
        past = time.time() - 3600
        os.utime(old, (past, past))

        real_stat = Path.stat

        def stat(self, *args, **kwargs):
            if self.name == "fresh.json":
                raise PermissionError("denied")
            return real_stat(self, *args, **kwargs)

        monkeypatch.setattr(Path, "stat", stat)
        assert cache._is_expired(fresh) is True  # readers: a miss
        await cache.cleanup_expired()
        monkeypatch.setattr(Path, "stat", real_stat)
        assert fresh.exists()  # unknown expiry: kept
        assert not old.exists()  # confirmed expired: removed

    @staticmethod
    def _freeze_cache_clock(monkeypatch, now: float) -> None:
        """Fix the clock RepoCacheManager reads ages against (its
        ``datetime.now``), so a slow runner cannot expire an entry between
        the write and the checks (#132 review)."""
        import datetime as _dt

        import app.repo_cache as cache_mod

        class _FixedDatetime(_dt.datetime):
            @classmethod
            def now(cls, tz=None):
                return _dt.datetime.fromtimestamp(now, tz)

        monkeypatch.setattr(cache_mod, "datetime", _FixedDatetime)

    @pytest.mark.parametrize("age, kept", [(30, True), (61, False)])
    async def test_fresh_entry_is_kept(self, tmp_path, monkeypatch, age, kept):
        # The expired entry is the opposite control: same clock, older mtime.
        now = 1_800_000_000.0
        self._freeze_cache_clock(monkeypatch, now)
        cache = RepoCacheManager(cache_dir=str(tmp_path / "cache"), default_ttl_seconds=60)
        entry = cache.cache_dir / "metadata" / "fresh.json"
        entry.write_text("{}", encoding="utf-8")
        os.utime(entry, (now - age, now - age))
        assert cache._is_expired(entry) is (not kept)
        await cache.cleanup_expired()
        assert entry.exists() is kept


# --- 5. symbol listings close without a WAL checkpoint ----------------------


class TestListingCloseWithoutCheckpoint:
    @pytest.mark.parametrize("outcome", ["ok", "error"])
    async def test_listing_closes_without_checkpoint(self, monkeypatch, outcome):
        import app.storage as storage_mod
        import app.tools as tools

        closes = []

        class FakeStorage:
            def __init__(self, path):
                pass

            async def close_all_connections(self, checkpoint=True):
                closes.append(checkpoint)

        async def authorize(*a, **k):
            return {"id": 1, "repo_owner": OWNER, "repo_name": NAME}

        async def body(*a, **k):
            if outcome == "error":
                raise RuntimeError("boom")
            return "listing"

        monkeypatch.setattr(storage_mod, "Storage", FakeStorage)
        monkeypatch.setattr(tools, "authorize_indexed_repo", authorize)
        monkeypatch.setattr(tools, "_list_symbols_with", body)
        if outcome == "ok":
            assert await tools.list_repository_symbols(URL) == "listing"
        else:
            with pytest.raises(tools.ToolExecutionError):
                await tools.list_repository_symbols(URL)
        assert closes == [False]

    async def test_close_skips_checkpoint_only_when_asked(self, auth_db):
        async with auth_db.get_connection() as db:
            await db.execute("SELECT 1")
        conn = auth_db._pool[0]
        real_execute = conn.execute
        sql = []

        def execute(query, *args, **kwargs):
            sql.append(query)
            return real_execute(query, *args, **kwargs)

        conn.execute = execute
        await auth_db.close_all_connections(checkpoint=False)
        assert not any("wal_checkpoint" in q for q in sql)
        assert not auth_db._pool

        # The default (shutdown) still checkpoints
        async with auth_db.get_connection() as db:
            await db.execute("SELECT 1")
        conn = auth_db._pool[0]
        real_execute2 = conn.execute

        def execute2(query, *args, **kwargs):
            sql.append(query)
            return real_execute2(query, *args, **kwargs)

        conn.execute = execute2
        await auth_db.close_all_connections()
        assert any("wal_checkpoint" in q for q in sql)


# --- 6. symbol paths from the same SELECT -----------------------------------


class TestSymbolPathsInOneSelect:
    async def test_search_symbols_returns_file_path(
            self, auth_db, knowledge, server_token, tmp_path):
        info, _ = await _index(knowledge, tmp_path, URL, {"private": True, "id": 7},
                               force_refresh=True)
        symbols = await knowledge.search_symbols(info.id, "helper")
        assert symbols and all(s.file_path == "main.py" for s in symbols)

    async def test_listing_needs_no_per_file_query(
            self, auth_db, knowledge, server_token, tmp_path, monkeypatch):
        import app.tools as tools

        # Symbols in two files, so a per-file lookup would show up
        (tmp_path / "util.py").write_text("def helper_two():\n    return 2\n",
                                          encoding="utf-8")
        info, _ = await _index(knowledge, tmp_path, URL, {"private": True, "id": 7},
                               force_refresh=True)
        repo_info = await auth_db.get_repository_by_url(URL, "1")
        assert repo_info["id"] == info.id

        def no_connection():
            raise AssertionError("no per-file repo_files query")

        # The listing's own connection is knowledge.db: record its SQL too
        # (#132 review).
        sql = []
        real_execute = knowledge.db.execute

        def execute(query, *args, **kwargs):
            sql.append(query)
            return real_execute(query, *args, **kwargs)

        monkeypatch.setattr(knowledge.db, "execute", execute)
        storage = SimpleNamespace(get_repo_knowledge=AsyncMock(return_value=knowledge),
                                  get_connection=no_connection)
        text = await tools._list_symbols_with(
            storage, repo_info, OWNER, NAME, "all", "helper", 50)
        assert "## main.py" in text and "## util.py" in text
        assert "unknown" not in text
        # One SELECT for the symbols with their paths, none per file
        assert len(sql) == 1, sql
