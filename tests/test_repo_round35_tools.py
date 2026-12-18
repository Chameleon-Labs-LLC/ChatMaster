"""PR #132 review round 35: app/tools.py, app/repo_search.py and
app/repo_cache.py.

Covers:
- overview and file-content cache entries are bound to the repository
  generation (GitHub id, visibility version, commit) they were read for
- the shared search cache key carries that generation as well
- a full GitHub URL must be the whole owner/repo URL, never a subpage
- a public overview's metadata, README and tree requests reach one repository
- a new anonymous search clone must be the indexed GitHub repository
- a trailing '/**' glob needs a descendant
- search checkouts are keyed case-insensitively
- ripgrep runs with --no-config and --no-follow
- a checkout that ages out during the origin check is re-cloned
- an unreadable search cache is a miss
"""

from __future__ import annotations

import base64
import os
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from unittest.mock import AsyncMock

import pytest

import app.repo_search as rs
import app.tools as tools_mod
from app.repo_cache import RepoCacheManager
from app.repo_search import (
    RepoSearchManager, RepositoryIdentityError, SearchResponse, _glob_matches,
)
from app.tools import ToolExecutionError

OWNER, NAME = "octo", "demo"


def _row(**kw: Any) -> Dict[str, Any]:
    meta = {"private": False, "visibility_verified": True, "visibility_version": "v1"}
    meta.update(kw.pop("meta", {}))
    row = {
        "id": 1, "repo_url": f"https://github.com/{OWNER}/{NAME}", "is_private": 0,
        "access_level": "public", "commit_sha": "a" * 40, "metadata": meta,
        "user_access": "full",
    }
    row.update(kw)
    return row


class _Resp:
    def __init__(self, status: int, body: Any = None):
        self.status = status
        self._body = body
        self.headers: Dict[str, str] = {}

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def json(self):
        return self._body

    def raise_for_status(self):
        if self.status >= 400:
            raise RuntimeError(f"HTTP {self.status}")


class _Session:
    """aiohttp.ClientSession stand-in: routes by exact URL (404 otherwise)."""

    def __init__(self, routes: Dict[str, _Resp], calls: List[str],
                 headers: Optional[List[Dict[str, str]]] = None):
        self._routes = routes
        self._calls = calls
        # When given: every session's and request's headers, in order
        self._headers = headers

    def __call__(self, *a, **k):
        if self._headers is not None:
            self._headers.append(self._seen(k.get("headers"), k.get("auth")))
        return self

    @staticmethod
    def _seen(headers, auth) -> Dict[str, str]:
        """The headers as sent, with credentials passed through ``auth=``
        recorded as an Authorization header, so a credential check sees
        both forms (#132 review)."""
        seen = dict(headers or {})
        if auth is not None:
            seen["Authorization"] = "auth="
        return seen

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def get(self, url, headers=None, auth=None, **kwargs):
        self._calls.append(url)
        if self._headers is not None:
            self._headers.append(self._seen(headers, auth))
        return self._routes.get(url, _Resp(404))


def _patch_session(monkeypatch, routes: Dict[str, _Resp],
                   headers: Optional[List[Dict[str, str]]] = None) -> List[str]:
    import aiohttp

    calls: List[str] = []
    monkeypatch.setattr(aiohttp, "ClientSession", _Session(routes, calls, headers))
    return calls


def _authorize_as(monkeypatch, row: Dict[str, Any]) -> None:
    async def authorize(repo_url, guild_id=None, user_id=None, requester=None,
                        query_type="access", query_text="", check_query_policy=False):
        # Same signature as the real one, so a call site passing the audit
        # fields still reaches the code under test.
        return dict(row)

    monkeypatch.setattr(tools_mod, "authorize_indexed_repo", authorize)


@pytest.fixture
def real_cache(tmp_path, monkeypatch):
    cache = RepoCacheManager(cache_dir=str(tmp_path / "cache"))
    monkeypatch.setattr(tools_mod, "get_cache_manager", lambda: cache)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    return cache


# ------------------------------------- 4852444798: generation-bound caches


class TestCacheBinding:
    async def test_overview_entry_needs_the_same_binding(self, tmp_path):
        cache = RepoCacheManager(cache_dir=str(tmp_path / "c"))
        await cache.set_overview(OWNER, NAME, {"formatted_output": "old"}, binding="g1")
        assert await cache.get_overview(OWNER, NAME, binding="g2") is None
        assert (await cache.get_overview(OWNER, NAME, binding="g1"))["formatted_output"] == "old"

    async def test_unbound_overview_entry_does_not_satisfy_a_bound_read(self, tmp_path):
        cache = RepoCacheManager(cache_dir=str(tmp_path / "c"))
        await cache.set_overview(OWNER, NAME, {"formatted_output": "legacy"})
        assert await cache.get_overview(OWNER, NAME, binding="g1") is None

    async def test_file_entry_needs_the_same_binding(self, tmp_path):
        cache = RepoCacheManager(cache_dir=str(tmp_path / "c"))
        await cache.set_file_content(OWNER, NAME, "a.py", "old", binding="g1")
        assert await cache.get_file_content(OWNER, NAME, "a.py", binding="g2") is None
        assert await cache.get_file_content(OWNER, NAME, "a.py", binding="g1") == "old"

    async def test_bound_entries_are_still_purged_by_name(self, tmp_path):
        cache = RepoCacheManager(cache_dir=str(tmp_path / "c"))
        await cache.set_overview(OWNER, NAME, {"formatted_output": "x"}, binding="g1")
        await cache.set_file_content(OWNER, NAME, "a.py", "x", binding="g1")
        await cache.invalidate_repo(OWNER, NAME, strict=True)
        assert await cache.get_overview(OWNER, NAME, binding="g1") is None
        assert await cache.get_file_content(OWNER, NAME, "a.py", binding="g1") is None

    def test_binding_follows_id_version_and_commit(self):
        base = tools_mod._cache_binding(_row(meta={"id": 5}))
        assert tools_mod._cache_binding(_row(meta={"id": 5})) == base
        assert tools_mod._cache_binding(_row(meta={"id": 6})) != base
        assert tools_mod._cache_binding(
            _row(meta={"id": 5, "visibility_version": "v2"})) != base
        assert tools_mod._cache_binding(_row(meta={"id": 5}, commit_sha="b" * 40)) != base

    async def test_old_generation_file_write_is_not_served_to_the_new_row(
        self, real_cache, monkeypatch
    ):
        old_row = _row(meta={"id": 5, "visibility_version": "old"})
        new_row = _row(meta={"id": 5, "visibility_version": "new"})
        # An in-flight read authorized against the old row writes after the
        # purge ...
        await real_cache.set_file_content(
            OWNER, NAME, "a.py", "stale", binding=tools_mod._cache_binding(old_row))
        _authorize_as(monkeypatch, new_row)
        body = {"type": "file", "size": 5, "sha": "s",
                "content": base64.b64encode(b"fresh\n").decode()}
        calls = _patch_session(monkeypatch, {
            "https://api.github.com/repositories/5/contents/a.py": _Resp(200, body)})
        # ... and a read for the newer row fetches instead of using it.
        out = await tools_mod.get_github_file_content(f"{OWNER}/{NAME}", "a.py")
        assert "fresh" in out and "stale" not in out
        assert calls == ["https://api.github.com/repositories/5/contents/a.py"]
        # The fresh entry is served to the new row only.
        assert await real_cache.get_file_content(
            OWNER, NAME, "a.py", binding=tools_mod._cache_binding(new_row)) == "fresh\n"
        # The old generation's entry keeps its own key (round 48): the new
        # row's write did not replace it, and it is never served to the new
        # row (above).
        assert await real_cache.get_file_content(
            OWNER, NAME, "a.py", binding=tools_mod._cache_binding(old_row)) == "stale"

    async def test_old_generation_overview_is_not_served_to_the_new_row(
        self, real_cache, monkeypatch
    ):
        old_row = _row(meta={"id": 5, "visibility_version": "old"})
        new_row = _row(meta={"id": 5, "visibility_version": "new"})
        await real_cache.set_overview(
            OWNER, NAME, {"formatted_output": "# stale overview"},
            binding=tools_mod._cache_binding(old_row))
        _authorize_as(monkeypatch, new_row)
        _patch_session(monkeypatch, {
            "https://api.github.com/repositories/5": _Resp(
                200, {"id": 5, "private": False, "description": "fresh desc"})})
        out = await tools_mod.fetch_github_info(f"{OWNER}/{NAME}")
        assert "fresh desc" in out and "stale" not in out


# ------------------------------------------ 4852444808: search cache key


class TestSearchCacheBinding:
    def test_key_changes_with_the_binding(self):
        mgr = RepoSearchManager(RepoCacheManager.__new__(RepoCacheManager))
        args = (OWNER, NAME, "q", "*", "code", 5, 3)
        unbound = mgr._get_search_cache_key(*args, require_public=True)
        g1 = mgr._get_search_cache_key(*args, require_public=True, cache_binding="g1")
        g2 = mgr._get_search_cache_key(*args, require_public=True, cache_binding="g2")
        assert len({unbound, g1, g2}) == 3
        # Still under the repo prefix, so invalidate_repo still finds it.
        assert g1.startswith(rs.search_cache_prefix(OWNER, NAME))

    async def test_old_generation_result_is_not_served(self, tmp_path, monkeypatch):
        import app.github_issues as gi
        monkeypatch.setattr(gi, "resolve_github_token", lambda *a, **k: None)
        mgr = RepoSearchManager(RepoCacheManager(cache_dir=str(tmp_path / "c")))
        answers = iter(["old", "new"])

        async def local(*a, **k):
            return SearchResponse(query="q", repo_owner=OWNER, repo_name=NAME, results=[],
                                  total_count=0, search_method=next(answers))

        mgr._search_via_ripgrep = local
        first = await mgr.search_codebase(OWNER, NAME, "q", require_public=True,
                                          cache_binding="g1")
        second = await mgr.search_codebase(OWNER, NAME, "q", require_public=True,
                                           cache_binding="g2")
        assert (first.search_method, second.search_method) == ("old", "new")

    async def test_search_repository_passes_binding_and_indexed_id(self, monkeypatch):
        row = _row(meta={"id": 77})
        _authorize_as(monkeypatch, row)
        seen: Dict[str, Any] = {}

        async def search_codebase(self, **kw):
            seen.update(kw)
            return SearchResponse(query="q", repo_owner=OWNER, repo_name=NAME, results=[],
                                  total_count=0, search_method="local_ripgrep")

        monkeypatch.setattr(RepoSearchManager, "search_codebase", search_codebase)
        monkeypatch.setattr(tools_mod, "get_cache_manager", lambda: None)
        await tools_mod.search_repository(f"{OWNER}/{NAME}", "q")
        assert seen["cache_binding"] == tools_mod._cache_binding(row)
        assert seen["indexed_repo_id"] == 77
        assert seen["use_cache"] is True and seen["require_public"] is True


# ------------------------------------------------ 4852444780: full URLs


class TestRepoUrl:
    @pytest.mark.parametrize("url", [
        "https://github.com/octo/demo", "https://github.com/octo/demo/",
        "HTTPS://GitHub.com/octo/demo", "https://github.com/octo/demo.git",
        "http://github.com/octo/demo/",
    ])
    def test_whole_repository_urls_pass(self, url):
        owner, repo = tools_mod.validate_repo_url(url)
        assert (owner.lower(), repo.lower()) == (OWNER, NAME)

    @pytest.mark.parametrize("url", [
        "https://github.com/octo/demo/tree/main", "HTTPS://github.com/octo/demo/tree/main",
        "https://github.com/octo/demo/blob/main/a.py", "https://github.com/octo/demo//",
        "https://github.com/octo/demo?tab=readme", "https://github.com/octo",
    ])
    def test_subpages_and_extras_are_refused(self, url):
        with pytest.raises(ToolExecutionError):
            tools_mod.validate_repo_url(url)


# ------------------------------------ 4852444788: one repository per overview


class TestOverviewBinding:
    async def test_confirmed_id_reads_everything_by_id_anonymously(
        self, real_cache, monkeypatch
    ):
        _authorize_as(monkeypatch, _row(meta={"id": 77}))
        monkeypatch.setenv("GITHUB_TOKEN", "test-token-not-real")
        headers: List[Dict[str, str]] = []
        calls = _patch_session(monkeypatch, {
            "https://api.github.com/repositories/77": _Resp(
                200, {"id": 77, "private": False, "description": "d"}),
            "https://api.github.com/repositories/77/readme": _Resp(
                200, {"content": base64.b64encode(b"hello readme").decode()}),
        }, headers)
        out = await tools_mod.fetch_github_info(f"{OWNER}/{NAME}")
        assert "hello readme" in out
        assert calls == [
            "https://api.github.com/repositories/77",
            "https://api.github.com/repositories/77/readme",
            "https://api.github.com/repositories/77/git/trees/HEAD?recursive=1",
        ]
        # Metadata, README and tree requests all go without the token, at
        # the session or the request level (#132 review).
        assert headers
        assert all(
            k.lower() != "authorization" for h in headers for k in h
        ), headers

    async def test_row_without_id_binds_to_the_metadata_answer(
        self, real_cache, monkeypatch
    ):
        _authorize_as(monkeypatch, _row())
        calls = _patch_session(monkeypatch, {
            f"https://api.github.com/repos/{OWNER}/{NAME}": _Resp(
                200, {"id": 91, "private": False, "description": "d"}),
        })
        await tools_mod.fetch_github_info(f"{OWNER}/{NAME}")
        assert calls == [
            f"https://api.github.com/repos/{OWNER}/{NAME}",
            "https://api.github.com/repositories/91/readme",
            "https://api.github.com/repositories/91/git/trees/HEAD?recursive=1",
        ]

    async def test_answer_without_id_gives_the_metadata_alone(
        self, real_cache, monkeypatch
    ):
        _authorize_as(monkeypatch, _row())
        calls = _patch_session(monkeypatch, {
            f"https://api.github.com/repos/{OWNER}/{NAME}": _Resp(
                200, {"private": False, "description": "only meta"}),
        })
        out = await tools_mod.fetch_github_info(f"{OWNER}/{NAME}")
        assert "only meta" in out
        assert calls == [f"https://api.github.com/repos/{OWNER}/{NAME}"]

    async def test_file_404_checks_visibility_by_id(self, real_cache, monkeypatch):
        _authorize_as(monkeypatch, _row(meta={"id": 77}))
        calls = _patch_session(monkeypatch, {
            "https://api.github.com/repositories/77": _Resp(
                200, {"id": 77, "private": False})})
        with pytest.raises(ToolExecutionError, match="File not found"):
            await tools_mod.get_github_file_content(f"{OWNER}/{NAME}", "gone.py")
        assert calls == ["https://api.github.com/repositories/77/contents/gone.py",
                         "https://api.github.com/repositories/77"]


# ------------------------------- 4852444774: search clone bound to the index


HEAD_SHA = "c" * 40
COMMIT_URL = f"https://api.github.com/repositories/5/commits/{HEAD_SHA}"


async def _fake_clone(calls: List[List[str]]):
    async def run_git(args, timeout=None, anonymous=False, **kw):
        calls.append(list(args))
        if "rev-parse" in args:
            return 0, HEAD_SHA + "\n", ""
        if "symbolic-ref" in args:
            return 0, "refs/heads/main\n", ""
        target = Path(args[-1])
        (target / ".git").mkdir(parents=True, exist_ok=True)
        return 0, "", ""
    return run_git


class TestSearchCloneIdentity:
    async def test_mismatched_id_refuses_and_keeps_nothing(self, tmp_path, monkeypatch):
        import app.repo_knowledge as rk
        clones: List[List[str]] = []
        monkeypatch.setattr(rk, "_run_git", await _fake_clone(clones))
        _patch_session(monkeypatch, {
            COMMIT_URL: _Resp(200, {"sha": HEAD_SHA}),
            f"https://api.github.com/repos/{OWNER}/{NAME}": _Resp(200, {"id": 999})})
        mgr = RepoSearchManager(RepoCacheManager(cache_dir=str(tmp_path / "c")))
        path = mgr._search_clone_path(OWNER, NAME)
        with pytest.raises(RepositoryIdentityError):
            await mgr._ensure_repo_cloned_locked(OWNER, NAME, path, indexed_repo_id=5)
        assert clones and not path.exists()

    async def test_matching_id_keeps_the_clone(self, tmp_path, monkeypatch):
        import app.repo_knowledge as rk
        clones: List[List[str]] = []
        monkeypatch.setattr(rk, "_run_git", await _fake_clone(clones))
        calls = _patch_session(monkeypatch, {
            COMMIT_URL: _Resp(200, {"sha": HEAD_SHA}),
            f"https://api.github.com/repos/{OWNER}/{NAME}": _Resp(200, {"id": 5}),
            "https://api.github.com/repositories/5/git/ref/heads/main":
                _Resp(200, {"object": {"sha": HEAD_SHA}})})
        mgr = RepoSearchManager(RepoCacheManager(cache_dir=str(tmp_path / "c")))
        path = mgr._search_clone_path(OWNER, NAME)
        assert await mgr._ensure_repo_cloned_locked(OWNER, NAME, path, indexed_repo_id=5) == path
        assert path.is_dir() and len(calls) == 3

    async def test_unanswered_lookup_fails_closed(self, tmp_path, monkeypatch):
        import app.repo_knowledge as rk
        monkeypatch.setattr(rk, "_run_git", await _fake_clone([]))
        _patch_session(monkeypatch, {
            COMMIT_URL: _Resp(200, {"sha": HEAD_SHA}),
            f"https://api.github.com/repos/{OWNER}/{NAME}": _Resp(503)})
        mgr = RepoSearchManager(RepoCacheManager(cache_dir=str(tmp_path / "c")))
        path = mgr._search_clone_path(OWNER, NAME)
        assert await mgr._ensure_repo_cloned_locked(
            OWNER, NAME, path, indexed_repo_id=5) is None
        assert not path.exists()

    async def test_recent_checkout_is_reused_without_a_lookup(self, tmp_path, monkeypatch):
        calls = _patch_session(monkeypatch, {})
        mgr = RepoSearchManager(RepoCacheManager(cache_dir=str(tmp_path / "c")))
        path = mgr._search_clone_path(OWNER, NAME)
        (path / ".git").mkdir(parents=True)
        # Admitted for id 5 (round 38: reuse needs the recorded id).
        (path / ".git" / rs.SEARCH_CLONE_ID_MARKER).write_text("5")
        mgr._verify_clone_origin = AsyncMock(return_value=True)
        assert await mgr._ensure_repo_cloned_locked(OWNER, NAME, path, indexed_repo_id=5) == path
        assert calls == []

    async def test_search_refusal_tells_the_caller_to_reindex(self, monkeypatch):
        _authorize_as(monkeypatch, _row(meta={"id": 5}))

        async def search_codebase(self, **kw):
            raise RepositoryIdentityError("id 999, not 5")

        monkeypatch.setattr(RepoSearchManager, "search_codebase", search_codebase)
        monkeypatch.setattr(tools_mod, "get_cache_manager", lambda: None)
        with pytest.raises(ToolExecutionError, match="rebuild:True") as exc:
            await tools_mod.search_repository(f"{OWNER}/{NAME}", "q")
        assert "indexed" in str(exc.value)


# ---------------------------------------------- 4852444747: trailing '/**'


class TestTrailingDoubleStar:
    def test_trailing_double_star_needs_a_descendant(self):
        assert not _glob_matches("src", "src/**")
        assert _glob_matches("src/a.py", "src/**")
        assert _glob_matches("src/a/b.py", "src/**/")

    def test_inner_double_star_still_matches_zero_directories(self):
        assert _glob_matches("src/main.ts", "src/**/*.ts")
        assert _glob_matches("src/a/b/main.ts", "src/**/*.ts")
        assert _glob_matches("main.ts", "**/*.ts")


# ----------------------------------------- 4852444764: case-folded checkouts


class TestCheckoutPathCase:
    def test_spellings_share_one_checkout(self, tmp_path):
        mgr = RepoSearchManager(RepoCacheManager(cache_dir=str(tmp_path / "c")))
        upper = mgr._search_clone_path("Octo", "Demo")
        assert upper == mgr._search_clone_path("octo", "demo")
        assert upper == rs.search_clone_path(tmp_path / "c", "OCTO", "DEMO")
        assert upper.parts[-2:] == ("octo", "demo")


# ----------------------------------------------- 4852444752: ripgrep flags


class TestRipgrepFlags:
    async def test_no_config_and_no_follow(self, tmp_path, monkeypatch):
        import asyncio
        seen: List[Tuple[str, ...]] = []
        monkeypatch.setattr(rs.shutil, "which", lambda name: "rg")

        async def exec_(*args, **kw):
            seen.append(args)
            raise RuntimeError("stop")

        monkeypatch.setattr(asyncio, "create_subprocess_exec", exec_)
        mgr = RepoSearchManager(RepoCacheManager(cache_dir=str(tmp_path / "c")))
        with pytest.raises(RuntimeError, match="stop"):
            await mgr._search_checkout(tmp_path, OWNER, NAME, "q", "*", 5, 1)
        args = list(seen[0])
        end = args.index("--")
        assert "--no-config" in args[:end] and "--no-follow" in args[:end]


# ------------------------------ additional: freshness after the origin check


class TestFreshnessRecheck:
    async def test_checkout_that_ages_out_during_the_origin_check_is_recloned(
        self, tmp_path, monkeypatch
    ):
        import app.repo_knowledge as rk
        clones: List[List[str]] = []
        monkeypatch.setattr(rk, "_run_git", await _fake_clone(clones))
        mgr = RepoSearchManager(RepoCacheManager(cache_dir=str(tmp_path / "c")))
        path = mgr._search_clone_path(OWNER, NAME)
        (path / ".git").mkdir(parents=True)

        async def verify(repo_path, owner, name):
            old = time.time() - rs.SEARCH_CLONE_MAX_AGE_SECONDS - 60
            os.utime(repo_path, (old, old))
            return True

        mgr._verify_clone_origin = verify
        assert await mgr._ensure_repo_cloned_locked(OWNER, NAME, path) == path
        assert len(clones) == 1  # re-cloned, not reused


# ------------------------------------ outside diff: unreadable search cache


class TestUnreadableSearchCache:
    async def test_exists_error_is_a_miss(self, tmp_path, monkeypatch):
        # A real entry that reads back first, so None below can only come
        # from the injected fault, not from a plain miss (#132 review).
        cache = RepoCacheManager(cache_dir=str(tmp_path / "c"))
        key = "octo__demo__" + "0" * 64
        await cache.set_search_results(key, SearchResponse(
            query="q", repo_owner=OWNER, repo_name=NAME, results=[],
            total_count=0, search_method="local_ripgrep"))
        assert await cache.get_search_results(key) is not None

        real_exists = Path.exists
        faults: List[Path] = []

        def exists(self, *a, **k):
            if self.name == f"{key}.json":
                faults.append(self)
                raise PermissionError("denied")
            return real_exists(self, *a, **k)

        monkeypatch.setattr(Path, "exists", exists)
        assert await cache.get_search_results(key) is None
        assert faults, "the reader never reached its filesystem check"
