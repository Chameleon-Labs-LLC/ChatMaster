"""PR #132 review round 51 (#128).

Covers:
- a commit-membership check answered 401 (rejected token) or 404 (repository
  not visible to the credentials) is inconclusive: the index is kept, no id
  is recorded (grants stay blocked) and the heal goes on; a 422 naming a
  missing commit stays definite
- /repo index accepts the short reference with one trailing slash that the
  row lookup accepts, and still rejects a subpage
- /repo index sends no user id: only the server's token ever clones
- an ID-bound search with no usable token fails before the shared cache is
  read
- a local search result is cached under the engine that produced it
- a restricted (ID-bound) API search says what GitHub's search leaves out
- a restricted read accepts only a valid integer repository id
- a name-based overview sends no follow-up request to /repositories/0
- a restricted read whose token GitHub rejects reports the rejected token,
  not a missing repository or file
- a clone deletion retry re-reads the ledger under the clone lock, so a
  stale entry deletes nothing
"""
from __future__ import annotations

import asyncio
import json
from typing import Any, Dict
from unittest.mock import AsyncMock, MagicMock

import pytest

import app.repo_knowledge as rk
import app.repo_search as rs
import app.tools as tools_mod
from app.repo_cache import RepoCacheManager
from app.repo_search import RepoSearchManager, SearchResponse
from app.tools import ToolExecutionError
from tests import test_repo_visibility_review as _review
from tests.test_repo_round35_tools import _authorize_as, _patch_session, _Resp
from tests.test_repo_round35_tools import _row as _tool_row
from tests.test_repo_visibility_review import NAME, OWNER, URL, _insert_repo, _scripted

# The shared fixtures, bound by assignment so pytest finds them here.
auth_db = _review.auth_db
knowledge = _review.knowledge
no_token = _review.no_token
server_token = _review.server_token


@pytest.fixture(autouse=True)
def _fresh_clone_lock(monkeypatch):
    """A fresh clone lock per test (see round 33)."""
    monkeypatch.setitem(rk._CLONE_LOCKS, f"{OWNER}/{NAME}".lower(), asyncio.Lock())


def _session_answering(status: int, body: Any = None):
    """aiohttp.ClientSession stand-in whose every GET answers ``status``."""

    class _R:
        headers: Dict[str, str] = {}

        def __init__(self):
            self.status = status

        async def text(self):
            return json.dumps(body)

        async def json(self):
            return body

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

    class _S:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        def get(self, *a, **k):
            return _R()

    return _S


# ------------------------------- 4875959926 (Major): 401/404 inconclusive


UNRESOLVED = {"at": "2026-12-08T00:00:00+00:00", "status": 503, "definite": False,
              "reason": "commit membership check returned HTTP 503"}


class TestMembershipCheck401And404:
    @pytest.mark.parametrize("status", [401, 404])
    async def test_record_is_not_definite(self, knowledge, monkeypatch, status):
        import aiohttp
        monkeypatch.setattr(aiohttp, "ClientSession",
                            _session_answering(status, {"message": "Not Found"}))
        ok, record = await rk.RepositoryKnowledge._commit_in_repository(
            knowledge, OWNER, NAME, 77, "deadbeef" * 5, "tok")
        assert ok is False
        assert record["status"] == status and record["definite"] is False

    async def test_missing_commit_422_stays_definite(self, knowledge, monkeypatch):
        import aiohttp
        monkeypatch.setattr(aiohttp, "ClientSession", _session_answering(
            422, {"message": "No commit found for SHA: deadbeef"}))
        ok, record = await rk.RepositoryKnowledge._commit_in_repository(
            knowledge, OWNER, NAME, 77, "deadbeef" * 5, "tok")
        assert ok is False and record["definite"] is True

    @pytest.mark.parametrize("status", [401, 404])
    async def test_heal_keeps_the_index_and_goes_on(self, auth_db, knowledge, server_token,
                                                    monkeypatch, status):
        import aiohttp
        first = await _insert_repo(auth_db, URL, OWNER, NAME, metadata_json=json.dumps({
            "visibility_verified": True, "private": True,
            rk.IDENTITY_UNRESOLVED_KEY: dict(UNRESOLVED),
        }))
        symbol_id = await _review._seed_index(auth_db, first)
        second = await _insert_repo(auth_db, URL + "2", OWNER, NAME + "2")
        monkeypatch.setattr(aiohttp, "ClientSession", _session_answering(status))
        del knowledge._commit_in_repository  # the real check, against the fake session
        knowledge._get_repo_json, calls = _scripted([
            ({"private": True, "id": 77}, 200), ({"private": True, "id": 9}, 200),
        ])
        summary = await knowledge.heal_unverified_visibility(delay_seconds=0)
        assert summary["stopped_on"] is None and len(calls) == 2
        assert summary.get("retry_later") == 1
        info = await knowledge.get_repository_by_id(first)
        meta = info.metadata or {}
        # The index is kept, no id is recorded, so grants stay blocked
        assert not rk._is_github_id(meta.get("id"))
        assert meta[rk.IDENTITY_UNRESOLVED_KEY]["definite"] is False
        assert "visibility_reindex_needed" not in meta
        assert await _review._symbol_exists(auth_db, symbol_id)
        assert not await auth_db.set_repo_access(first, "42", "full", granted_by="1")
        assert (await knowledge.get_repository_by_id(second)).metadata["id"] == 9


# ------------------------------- 4875959959: owner/repo/ reference


class TestShortReferenceWithSlash:
    @pytest.mark.parametrize("ref", [f"{OWNER}/{NAME}/", f"  {OWNER}/{NAME}  ",
                                     f"https://github.com/{OWNER}/{NAME}/"])
    def test_accepted(self, knowledge, ref):
        assert knowledge._parse_repo_url(ref) == (OWNER, NAME)

    @pytest.mark.parametrize("ref", [f"{OWNER}/{NAME}/tree/main", f"{OWNER}/{NAME}//",
                                     f"{OWNER}/ {NAME}"])
    def test_subpages_and_junk_rejected(self, knowledge, ref):
        with pytest.raises(ValueError):
            knowledge._parse_repo_url(ref)

    async def test_lookup_and_rebuild_resolve_the_same_row(self, auth_db, knowledge):
        repo_id = await _insert_repo(auth_db, URL, OWNER, NAME)
        ref = f"{OWNER}/{NAME}/"
        assert (await auth_db.get_repository_by_url(ref, "1"))["id"] == repo_id
        owner, name = knowledge._parse_repo_url(ref)
        resolved = await knowledge._resolve_repository(
            f"https://github.com/{owner}/{name}", "1")
        assert resolved is not None and resolved.id == repo_id


# ------------------------------- 4875959913: no user token in /repo index


class TestIndexSendsNoUserId:
    async def test_index_call_has_no_user_id(self):
        import inspect
        from types import SimpleNamespace

        from tests.test_repo_visibility_round36 import _interaction, _repo_commands

        bot, commands = await _repo_commands()
        info = SimpleNamespace(
            repo_owner=OWNER, repo_name=NAME, repo_url=URL, indexing_mode="full",
            file_count=1, symbol_count=1, is_private=True, access_level="private_filtered",
            metadata={"private": True, "visibility_verified": True, "id": 77},
            commit_sha="deadbeef" * 5,
        )
        index = AsyncMock(return_value=info)
        bot.storage = SimpleNamespace(get_repo_knowledge=AsyncMock(
            return_value=SimpleNamespace(index_repository=index)))
        bot._wake_repo_visibility_heal = MagicMock()
        await commands["index"].callback(_interaction(), repo_url=f"{OWNER}/{NAME}")
        args, kwargs = index.await_args
        bound = inspect.signature(rk.RepositoryKnowledge.index_repository).bind(
            None, *args, **kwargs).arguments
        # The checkout and caches are shared by every guild: one person's
        # token must never make the clone.
        assert bound.get("user_id") is None


# ------------------------------- 4875959968: token guard before the cache


def _api_response() -> SearchResponse:
    return SearchResponse(query="q", repo_owner=OWNER, repo_name=NAME, results=[],
                          total_count=0, search_method="github_api")


class TestTokenGuardBeforeCache:
    async def test_cached_id_bound_result_needs_a_token(self, tmp_path, monkeypatch):
        import app.github_issues as gi
        token: Dict[str, Any] = {"value": "tok"}
        monkeypatch.setattr(gi, "resolve_github_token", lambda repo: token["value"])
        mgr = RepoSearchManager(RepoCacheManager(cache_dir=str(tmp_path / "c")))
        mgr._search_via_github_api = AsyncMock(return_value=_api_response())
        first = await mgr.search_codebase(OWNER, NAME, "needle", expected_repo_id=77)
        assert first.search_method == "github_api"
        # Control: with the token, the shared-cache hit is served
        await mgr.search_codebase(OWNER, NAME, "needle", expected_repo_id=77)
        assert mgr._search_via_github_api.await_count == 1
        token["value"] = None  # the token is gone
        mgr._get_cached_results = AsyncMock(side_effect=AssertionError("cache read"))
        with pytest.raises(RuntimeError, match="with a token"):
            await mgr.search_codebase(OWNER, NAME, "needle", expected_repo_id=77)
        mgr._get_cached_results.assert_not_awaited()


# ------------------------------- 4875959976: cache key follows the engine


def _local(method: str) -> SearchResponse:
    return SearchResponse(query="q", repo_owner=OWNER, repo_name=NAME, results=[],
                          total_count=0, search_method=method)


class TestCacheKeyFollowsTheEngine:
    @pytest.mark.parametrize("before, after", [(None, "/usr/bin/rg"), ("/usr/bin/rg", None)])
    async def test_written_under_the_producing_engine(self, tmp_path, monkeypatch,
                                                      before, after):
        import app.github_issues as gi
        monkeypatch.setattr(gi, "resolve_github_token", lambda repo: None)
        engine: Dict[str, Any] = {"rg": before}
        monkeypatch.setattr(rs.shutil, "which", lambda name: engine["rg"])
        mgr = RepoSearchManager(RepoCacheManager(cache_dir=str(tmp_path / "c")))

        async def search(*a, **k):
            # ripgrep came or went while the clone was prepared
            engine["rg"] = after
            return _local("local_ripgrep" if after else "local_builtin")

        mgr._search_via_ripgrep = AsyncMock(side_effect=search)
        await mgr.search_codebase(OWNER, NAME, "version [0-9]+", require_public=True)
        # The engine now present reuses the result it produced
        again = await mgr.search_codebase(OWNER, NAME, "version [0-9]+", require_public=True)
        assert again.search_method == ("local_ripgrep" if after else "local_builtin")
        assert mgr._search_via_ripgrep.await_count == 1
        # ... and the engine seen first does not get it
        engine["rg"] = before
        mgr._search_via_ripgrep = AsyncMock(
            return_value=_local("local_ripgrep" if before else "local_builtin"))
        await mgr.search_codebase(OWNER, NAME, "version [0-9]+", require_public=True)
        mgr._search_via_ripgrep.assert_awaited_once()


# ------------------------------- 4875959985: GitHub search coverage


class TestApiCoverageNote:
    @pytest.mark.parametrize("expected, noted", [(77, True), (None, False)])
    async def test_restricted_search_discloses_coverage(self, monkeypatch, expected, noted):
        import app.github_issues as gi
        monkeypatch.setattr(gi, "resolve_github_token", lambda repo: "tok")
        _patch_session(monkeypatch, {"https://api.github.com/search/code": _Resp(
            200, {"total_count": 0, "items": [], "incomplete_results": False})})
        mgr = RepoSearchManager(MagicMock())
        result = await mgr._search_via_github_api(
            OWNER, NAME, "needle", "*", 5, 0, expected_repo_id=expected)
        assert (rs.API_COVERAGE_NOTE in result.notes) is noted
        # Not a lower-bound note: the count is exact for what GitHub searched
        assert rs.API_COVERAGE_NOTE not in rs.LOWER_BOUND_NOTES


# ------------------------------- 4875959995: valid id before comparing


class TestBoundRepoNeedsAValidId:
    def _row(self):
        return _tool_row(is_private=1, access_level="private_filtered", github_id=4242,
                         guild_id="1", meta={"id": 4242, "private": True})

    @pytest.mark.parametrize("returned", [4242.0, "4242", None])
    def test_invalid_id_is_refused(self, returned):
        with pytest.raises(ToolExecutionError, match="no longer the repository"):
            tools_mod._check_bound_repo(self._row(), {"id": returned}, OWNER, NAME)

    def test_true_is_not_id_1(self):
        row = self._row()
        row["github_id"] = 1
        with pytest.raises(ToolExecutionError, match="no longer the repository"):
            tools_mod._check_bound_repo(row, {"id": True}, OWNER, NAME)

    def test_valid_id_passes(self):
        tools_mod._check_bound_repo(self._row(), {"id": 4242}, OWNER, NAME)


# ------------------------------- 4875960030: positive id for follow-ups


class TestNoFollowUpToIdZero:
    @pytest.mark.parametrize("found", [0, -5])
    async def test_metadata_only(self, tmp_path, monkeypatch, found):
        cache = RepoCacheManager(cache_dir=str(tmp_path / "c"))
        monkeypatch.setattr(tools_mod, "get_cache_manager", lambda: cache)
        monkeypatch.delenv("GITHUB_TOKEN", raising=False)
        row = _tool_row()  # public, no recorded id: read by name
        _authorize_as(monkeypatch, row)
        calls = _patch_session(monkeypatch, {
            f"https://api.github.com/repos/{OWNER}/{NAME}": _Resp(
                200, {"id": found, "private": False, "description": "live"}),
        })
        out = await tools_mod.fetch_github_info(f"{OWNER}/{NAME}")
        assert "live" in out
        assert calls == [f"https://api.github.com/repos/{OWNER}/{NAME}"]


# ------------------------------- 4875960004: rejected token is reported


class TestRejectedTokenIsReported:
    @pytest.fixture
    def restricted(self, monkeypatch):
        import aiohttp

        import app.github_issues as gi
        monkeypatch.setattr(gi, "resolve_github_token", lambda repo: "tok")
        monkeypatch.setattr(tools_mod, "get_cache_manager", lambda: MagicMock(
            get_overview=AsyncMock(return_value=None), set_overview=AsyncMock(),
            get_file_content=AsyncMock(return_value=None), set_file_content=AsyncMock()))
        row = _tool_row(is_private=1, access_level="private_filtered", github_id=77,
                        guild_id="1", meta={"id": 77, "private": True})
        _authorize_as(monkeypatch, row)
        calls: list = []
        # 401 with the token; 404 anonymously (GitHub hides a private repo)
        monkeypatch.setattr(aiohttp, "ClientSession", _review._fake_session_cls([], calls))
        return calls

    async def test_overview(self, restricted):
        with pytest.raises(ToolExecutionError) as err:
            await tools_mod.fetch_github_info(f"{OWNER}/{NAME}")
        assert "rejected the bot's token" in str(err.value)
        assert "not found" not in str(err.value).lower()
        assert [("Authorization" in h) for _, h in restricted] == [True, False]

    async def test_file(self, restricted):
        with pytest.raises(ToolExecutionError) as err:
            await tools_mod.get_github_file_content(f"{OWNER}/{NAME}", "main.py")
        assert "rejected the bot's token" in str(err.value)
        assert "File not found" not in str(err.value)


# ------------------------------- summary (Minor): ledger re-read under the lock


class TestRetryRereadsTheLedger:
    @pytest.mark.parametrize("recheck", ["gone", "unreadable"])
    async def test_stale_entry_deletes_nothing(self, auth_db, knowledge, recheck):
        path = knowledge.clone_dir / OWNER / NAME
        (path / ".git").mkdir(parents=True)
        assert await knowledge._add_pending_clone_deletion(OWNER, NAME)
        real = knowledge._read_pending_clone_deletions
        reads = []

        def read():
            reads.append(rk._CLONE_LOCKS[f"{OWNER}/{NAME}".lower()].locked())
            if len(reads) == 1:
                return real()  # the snapshot
            # Another pass handled the entry meanwhile (and a new checkout
            # was kept), or the ledger cannot be read now
            if recheck == "unreadable":
                raise rk.PendingLedgerUnreadable("bad JSON")
            return []

        knowledge._read_pending_clone_deletions = read
        result = await knowledge.retry_pending_clone_deletions()
        assert path.exists()  # nothing deleted
        assert reads[:2] == [False, True]  # the re-read holds the clone lock
        assert result["deleted"] == 0
        assert result["pending"] == (1 if recheck == "unreadable" else 0)
