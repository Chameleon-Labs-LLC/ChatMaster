"""PR #132 review round 38: app/tools.py and app/repo_search.py.

Covers:
- _confirm_still_public: a public row's content that is returned without a
  live GitHub read (shared-cache hit, symbol listing, search) is returned
  only while GitHub, asked by the row's recorded id, still shows the
  repository publicly; a confirmed non-public answer demotes the row
  through _deny_stale_public, anything inconclusive withholds the content
  without demoting; every read asks GitHub afresh, anonymously (round 39)
- a refused read of a global (fallback) row names the global index, not a
  server-local rebuild
- character classes keep their original range endpoints under case
  folding, as ripgrep does ('[A-z]' keeps '_', '[a-z]' matches 'B')
- ripgrep searches the same files as the built-in search (hidden and
  ignored files, never .git)
- a search checkout records the GitHub id it was admitted for, and an
  id-bound search reuses only a checkout with that id
- the anonymous name lookup during clone admission has a 30 s deadline
"""

from __future__ import annotations

import asyncio
import shutil
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest

import app.repo_search as rs
import app.tools as tools_mod
from app.repo_cache import RepoCacheManager
from app.repo_search import (
    RepoSearchManager, RepositoryIdentityError, SearchResponse, SearchResult,
    _glob_matches, validate_file_pattern,
)
from app.tools import ToolExecutionError
from tests.test_repo_round35_tools import (
    COMMIT_URL, HEAD_SHA, NAME, OWNER, _authorize_as, _fake_clone, _patch_session,
    _Resp, _row,
)

# The real _confirm_still_public (tests/conftest.py stubs it elsewhere).
pytestmark = pytest.mark.public_probe

GH_ID = 77
PROBE_URL = f"https://api.github.com/repositories/{GH_ID}"


class _Denied(Exception):
    """Raised by the stubbed _deny_stale_public."""


@pytest.fixture(autouse=True)
def _a_token_is_configured(monkeypatch):
    # The probe must stay anonymous even when the bot has a token.
    monkeypatch.setenv("GITHUB_TOKEN", "test-token-not-real")


@pytest.fixture
def denials(monkeypatch) -> List[Dict[str, Any]]:
    seen: List[Dict[str, Any]] = []

    async def deny(repo_info, owner, repo):
        seen.append(repo_info)
        raise _Denied(f"{owner}/{repo}")

    monkeypatch.setattr(tools_mod, "_deny_stale_public", deny)
    return seen


def _has_authorization(headers) -> bool:
    """Any Authorization header, in any letter case."""
    return any(str(k).lower() == "authorization" for k in (headers or {}))


class _TokenSession:
    """ClientSession stand-in that answers per (url, with-token) pair and
    records the session's constructor kwargs and each request's headers.
    Credentials count wherever they are set: the request's headers, the
    session's default headers, or an ``auth`` on either (round 43 review)."""

    def __init__(self, routes, calls, ctor_kwargs):
        self._routes = routes
        self._calls = calls
        self._ctor_kwargs = ctor_kwargs

    def __call__(self, *a, **k):
        self._ctor_kwargs.append(k)
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def get(self, url, headers=None, **kwargs):
        session = self._ctor_kwargs[-1] if self._ctor_kwargs else {}
        authed = (
            _has_authorization(headers)
            or _has_authorization(session.get("headers"))
            or kwargs.get("auth") is not None
            or session.get("auth") is not None
        )
        self._calls.append((url, authed))
        answer = self._routes.get((url, authed), _Resp(404))
        if isinstance(answer, BaseException):
            raise answer
        return answer


def _patch_token_session(monkeypatch, routes):
    import aiohttp

    calls: List[Any] = []
    ctor: List[Dict[str, Any]] = []
    monkeypatch.setattr(aiohttp, "ClientSession", _TokenSession(routes, calls, ctor))
    return calls, ctor


# --------------------------------------------- 4857231585 / 4857231595: probe


class TestConfirmStillPublic:
    async def test_every_read_asks_afresh_and_anonymously(self, monkeypatch, denials):
        calls, ctor = _patch_token_session(monkeypatch, {
            (PROBE_URL, False): _Resp(200, {"id": GH_ID, "private": False})})
        row = _row(meta={"id": GH_ID})
        await tools_mod._confirm_still_public(row, OWNER, NAME)
        await tools_mod._confirm_still_public(row, OWNER, NAME)
        # No reuse of the first answer, and never the token.
        assert calls == [(PROBE_URL, False), (PROBE_URL, False)]
        assert denials == []
        assert ctor[0]["timeout"].total == 30

    async def test_made_private_right_after_a_confirmation_is_denied(
        self, monkeypatch, denials
    ):
        # Public at the first read; private (anonymous 404) one second later,
        # well inside any earlier reuse window: the next read is denied.
        routes = {(PROBE_URL, False): _Resp(200, {"id": GH_ID, "private": False})}
        calls, _ = _patch_token_session(monkeypatch, routes)
        row = _row(meta={"id": GH_ID})
        await tools_mod._confirm_still_public(row, OWNER, NAME)
        routes[(PROBE_URL, False)] = _Resp(404)
        with pytest.raises(_Denied):
            await tools_mod._confirm_still_public(row, OWNER, NAME)
        assert denials == [row]
        assert calls == [(PROBE_URL, False), (PROBE_URL, False)]

    async def test_private_flag_denies(self, monkeypatch, denials):
        _patch_token_session(monkeypatch, {
            (PROBE_URL, False): _Resp(200, {"id": GH_ID, "private": True})})
        row = _row(meta={"id": GH_ID})
        with pytest.raises(_Denied):
            await tools_mod._confirm_still_public(row, OWNER, NAME)
        assert denials == [row]

    async def test_anonymous_404_denies(self, monkeypatch, denials):
        _patch_session(monkeypatch, {})
        with pytest.raises(_Denied):
            await tools_mod._confirm_still_public(_row(meta={"id": GH_ID}), OWNER, NAME)
        assert len(denials) == 1

    @pytest.mark.parametrize("failure", [
        "timeout", "connection",
    ])
    async def test_a_lost_connection_stays_retryable(self, monkeypatch, denials, failure):
        # PR 99 review: the probe's timeout or dropped connection is the
        # error's cause, so the tool result says it may be tried again.
        import aiohttp

        cause = (TimeoutError() if failure == "timeout"
                 else aiohttp.ClientConnectionError("reset"))
        _patch_token_session(monkeypatch, {(PROBE_URL, False): cause})
        with pytest.raises(tools_mod.ToolExecutionError) as err:
            await tools_mod._confirm_still_public(_row(meta={"id": GH_ID}), OWNER, NAME)
        assert err.value.__cause__ is cause
        assert denials == []

        async def call():
            raise err.value

        result = await tools_mod._repo_tool_result(call())
        assert result.status == "error" and result.retryable

    async def test_an_http_refusal_is_not_retried_in_the_turn(self, monkeypatch, denials):
        _patch_token_session(monkeypatch, {(PROBE_URL, False): _Resp(503)})
        with pytest.raises(tools_mod.ToolExecutionError) as err:
            await tools_mod._confirm_still_public(_row(meta={"id": GH_ID}), OWNER, NAME)
        assert err.value.__cause__ is None

        async def call():
            raise err.value

        assert not (await tools_mod._repo_tool_result(call())).retryable

    async def test_a_token_only_answer_is_never_used(self, monkeypatch, denials):
        # GitHub would show the repository to the token but not anonymously.
        calls, _ = _patch_token_session(monkeypatch, {
            (PROBE_URL, True): _Resp(200, {"id": GH_ID, "private": False}),
            (PROBE_URL, False): _Resp(404)})
        with pytest.raises(_Denied):
            await tools_mod._confirm_still_public(_row(meta={"id": GH_ID}), OWNER, NAME)
        assert calls == [(PROBE_URL, False)]

    async def test_other_id_denies(self, monkeypatch, denials):
        _patch_session(monkeypatch, {PROBE_URL: _Resp(200, {"id": 78, "private": False})})
        with pytest.raises(_Denied):
            await tools_mod._confirm_still_public(_row(meta={"id": GH_ID}), OWNER, NAME)

    @pytest.mark.parametrize("answer", [
        _Resp(503), _Resp(429), _Resp(403), _Resp(200, [1]), _Resp(200, {"id": GH_ID}),
        _Resp(200, {"id": True, "private": False}),
        _Resp(200, {"id": GH_ID, "private": "false"}),
    ])
    async def test_inconclusive_withholds_without_demoting(
        self, monkeypatch, denials, answer
    ):
        calls = _patch_session(monkeypatch, {PROBE_URL: answer})
        row = _row(meta={"id": GH_ID})
        with pytest.raises(ToolExecutionError, match="Try again"):
            await tools_mod._confirm_still_public(row, OWNER, NAME)
        assert denials == []
        # The next read asks again.
        with pytest.raises(ToolExecutionError):
            await tools_mod._confirm_still_public(row, OWNER, NAME)
        assert calls == [PROBE_URL, PROBE_URL]

    async def test_network_error_withholds(self, monkeypatch, denials):
        _patch_token_session(monkeypatch, {
            (PROBE_URL, False): asyncio.TimeoutError()})
        with pytest.raises(ToolExecutionError, match="no answer"):
            await tools_mod._confirm_still_public(_row(meta={"id": GH_ID}), OWNER, NAME)
        assert denials == []

    async def test_restricted_row_is_not_probed(self, monkeypatch, denials):
        calls = _patch_session(monkeypatch, {})
        row = _row(is_private=1, access_level="private_filtered", meta={"id": GH_ID})
        await tools_mod._confirm_still_public(row, OWNER, NAME)
        assert calls == []

    async def test_row_without_id_is_refused_without_a_request(self, monkeypatch, denials):
        calls = _patch_session(monkeypatch, {})
        with pytest.raises(ToolExecutionError, match="no confirmed GitHub repository id"):
            await tools_mod._confirm_still_public(_row(), OWNER, NAME)
        assert calls == [] and denials == []


# ------------------------------------------------- probe on shared cache hits


@pytest.fixture
def cache(tmp_path, monkeypatch):
    c = RepoCacheManager(cache_dir=str(tmp_path / "cache"))
    monkeypatch.setattr(tools_mod, "get_cache_manager", lambda: c)
    return c


def _probe_recorder(monkeypatch, outcome=None) -> List[str]:
    seen: List[str] = []

    async def probe(repo_info, owner, repo):
        seen.append(f"{owner}/{repo}")
        if outcome is not None:
            raise outcome

    monkeypatch.setattr(tools_mod, "_confirm_still_public", probe)
    return seen


class TestCacheHitsAreConfirmed:
    async def test_overview_hit_is_returned_after_confirmation(self, cache, monkeypatch):
        row = _row(meta={"id": GH_ID})
        _authorize_as(monkeypatch, row)
        await cache.set_overview(OWNER, NAME, {"formatted_output": "cached overview"},
                                 binding=tools_mod._cache_binding(row))
        seen = _probe_recorder(monkeypatch)
        calls = _patch_session(monkeypatch, {})
        assert await tools_mod.fetch_github_info(f"{OWNER}/{NAME}") == "cached overview"
        assert seen == [f"{OWNER}/{NAME}"] and calls == []

    async def test_overview_hit_is_withheld_when_not_confirmed(self, cache, monkeypatch):
        row = _row(meta={"id": GH_ID})
        _authorize_as(monkeypatch, row)
        await cache.set_overview(OWNER, NAME, {"formatted_output": "cached overview"},
                                 binding=tools_mod._cache_binding(row))
        _probe_recorder(monkeypatch, ToolExecutionError("no longer public"))
        with pytest.raises(ToolExecutionError, match="no longer public"):
            await tools_mod.fetch_github_info(f"{OWNER}/{NAME}")

    async def test_file_hit_is_withheld_when_not_confirmed(self, cache, monkeypatch):
        row = _row(meta={"id": GH_ID})
        _authorize_as(monkeypatch, row)
        await cache.set_file_content(OWNER, NAME, "a.py", "secret = 1",
                                     binding=tools_mod._cache_binding(row))
        _probe_recorder(monkeypatch, ToolExecutionError("no longer public"))
        with pytest.raises(ToolExecutionError, match="no longer public"):
            await tools_mod.get_github_file_content(f"{OWNER}/{NAME}", "a.py")

    async def test_file_hit_is_returned_after_confirmation(self, cache, monkeypatch):
        row = _row(meta={"id": GH_ID})
        _authorize_as(monkeypatch, row)
        await cache.set_file_content(OWNER, NAME, "a.py", "x = 1",
                                     binding=tools_mod._cache_binding(row))
        seen = _probe_recorder(monkeypatch)
        out = await tools_mod.get_github_file_content(f"{OWNER}/{NAME}", "a.py")
        assert out == "x = 1" and seen == [f"{OWNER}/{NAME}"]

    async def test_row_without_id_never_reads_the_cache(self, cache, monkeypatch):
        # No recorded id: a cache hit could not be confirmed by id, so the
        # shared cache is bypassed and the read goes to GitHub live (round
        # 40, #132 review); the stale entry is never served.
        row = _row()
        _authorize_as(monkeypatch, row)
        await cache.set_overview(OWNER, NAME, {"formatted_output": "stale"},
                                 binding=tools_mod._cache_binding(row))
        by_name = f"https://api.github.com/repos/{OWNER}/{NAME}"
        calls = _patch_session(monkeypatch, {
            by_name: _Resp(200, {"id": GH_ID, "private": False, "description": "live"})})
        out = await tools_mod.fetch_github_info(f"{OWNER}/{NAME}")
        assert "stale" not in out and "live" in out
        assert calls and calls[0] == by_name

    async def test_probe_demotes_through_the_real_path(self, cache, monkeypatch):
        """End to end: a cache hit for a row whose repository is now private
        reaches _deny_stale_public, which demotes the authorizing row."""
        row = _row(meta={"id": GH_ID})
        _authorize_as(monkeypatch, row)
        await cache.set_overview(OWNER, NAME, {"formatted_output": "cached overview"},
                                 binding=tools_mod._cache_binding(row))
        denied: List[Dict[str, Any]] = []

        async def deny(repo_info, owner, repo):
            denied.append(repo_info)
            raise ToolExecutionError("now treated as private")

        monkeypatch.setattr(tools_mod, "_deny_stale_public", deny)
        _patch_session(monkeypatch, {})  # anonymous 404
        with pytest.raises(ToolExecutionError, match="now treated as private"):
            await tools_mod.fetch_github_info(f"{OWNER}/{NAME}")
        assert denied and denied[0]["id"] == row["id"]


# ------------------------------------------------------ probe on search results


def _search_response() -> SearchResponse:
    return SearchResponse(
        query="needle", repo_owner=OWNER, repo_name=NAME,
        results=[SearchResult(file_path="a.py", line_number=1,
                              line_content="needle = 'secret'",
                              context_before=[], context_after=[])],
        total_count=1, search_method="local_ripgrep")


class TestSearchIsConfirmed:
    async def test_public_results_withheld_when_not_confirmed(self, monkeypatch):
        _authorize_as(monkeypatch, _row(meta={"id": GH_ID}))

        async def search_codebase(self, **kw):
            return _search_response()

        monkeypatch.setattr(RepoSearchManager, "search_codebase", search_codebase)
        monkeypatch.setattr(tools_mod, "get_cache_manager", lambda: None)
        _probe_recorder(monkeypatch, ToolExecutionError("no longer public"))
        with pytest.raises(ToolExecutionError, match="no longer public"):
            await tools_mod.search_repository(f"{OWNER}/{NAME}", "needle")

    async def test_public_results_returned_after_confirmation(self, monkeypatch):
        _authorize_as(monkeypatch, _row(meta={"id": GH_ID}))

        async def search_codebase(self, **kw):
            return _search_response()

        monkeypatch.setattr(RepoSearchManager, "search_codebase", search_codebase)
        monkeypatch.setattr(tools_mod, "get_cache_manager", lambda: None)
        seen = _probe_recorder(monkeypatch)
        out = await tools_mod.search_repository(f"{OWNER}/{NAME}", "needle")
        assert "a.py:1" in out and seen == [f"{OWNER}/{NAME}"]

    async def test_probe_runs_after_the_search(self, monkeypatch):
        """GitHub shows the repository publicly until the search runs, then
        no longer: the real probe, made after the awaited search, sees the
        404 and the snippets are withheld. A probe made before the search
        would have seen the 200 and returned them (#132 review)."""
        _authorize_as(monkeypatch, _row(meta={"id": GH_ID}))
        routes = {PROBE_URL: _Resp(200, {"id": GH_ID, "private": False})}
        calls = _patch_session(monkeypatch, routes)
        denied: List[Dict[str, Any]] = []

        async def deny(repo_info, owner, repo):
            denied.append(repo_info)
            raise ToolExecutionError("now treated as private")

        monkeypatch.setattr(tools_mod, "_deny_stale_public", deny)

        async def search_codebase(self, **kw):
            routes.pop(PROBE_URL)  # now an anonymous 404
            return _search_response()

        monkeypatch.setattr(RepoSearchManager, "search_codebase", search_codebase)
        monkeypatch.setattr(tools_mod, "get_cache_manager", lambda: None)
        with pytest.raises(ToolExecutionError, match="now treated as private"):
            await tools_mod.search_repository(f"{OWNER}/{NAME}", "needle")
        assert calls == [PROBE_URL] and len(denied) == 1


# ------------------------------------------------------ probe on symbol reads


class _Knowledge:
    def __init__(self, symbols):
        self.symbols = symbols

    async def search_symbols(self, **kw):
        return self.symbols


class _Storage:
    def __init__(self, symbols):
        self._k = _Knowledge(symbols)

    async def get_repo_knowledge(self):
        return self._k


def _symbol() -> SimpleNamespace:
    return SimpleNamespace(
        file_id=1, file_path="src/secret.py", symbol_type="function",
        symbol_name="leak", qualified_name="leak", line_start=1, line_end=2,
        signature="def leak()", docstring="private details")


class TestSymbolsAreConfirmed:
    async def test_symbols_withheld_when_not_confirmed(self, monkeypatch):
        _probe_recorder(monkeypatch, ToolExecutionError("no longer public"))
        with pytest.raises(ToolExecutionError, match="no longer public"):
            await tools_mod._list_symbols_with(
                _Storage([_symbol()]), _row(meta={"id": GH_ID}), OWNER, NAME,
                "all", None, 50)

    async def test_symbols_withheld_once_made_private_after_a_listing(
        self, monkeypatch, denials
    ):
        # Real probe: public for the first listing, private one second later.
        routes = {(PROBE_URL, False): _Resp(200, {"id": GH_ID, "private": False})}
        _patch_token_session(monkeypatch, routes)
        row = _row(meta={"id": GH_ID})
        out = await tools_mod._list_symbols_with(
            _Storage([_symbol()]), row, OWNER, NAME, "all", None, 50)
        assert "leak" in out
        routes[(PROBE_URL, False)] = _Resp(200, {"id": GH_ID, "private": True})
        with pytest.raises(_Denied):
            await tools_mod._list_symbols_with(
                _Storage([_symbol()]), row, OWNER, NAME, "all", None, 50)
        assert denials == [row]

    async def test_symbols_returned_after_confirmation(self, monkeypatch):
        seen = _probe_recorder(monkeypatch)
        out = await tools_mod._list_symbols_with(
            _Storage([_symbol()]), _row(meta={"id": GH_ID}), OWNER, NAME, "all", None, 50)
        assert "leak" in out and seen == [f"{OWNER}/{NAME}"]

    async def test_row_without_id_lists_nothing(self, monkeypatch, denials):
        calls = _patch_session(monkeypatch, {})
        with pytest.raises(ToolExecutionError, match="no confirmed GitHub repository id"):
            await tools_mod._list_symbols_with(
                _Storage([_symbol()]), _row(), OWNER, NAME, "all", None, 50)
        assert calls == []

    async def test_restricted_row_needs_no_probe(self, monkeypatch):
        calls = _patch_session(monkeypatch, {})
        row = _row(is_private=1, access_level="private_filtered", meta={"id": GH_ID},
                   user_access="full")
        out = await tools_mod._list_symbols_with(
            _Storage([_symbol()]), row, OWNER, NAME, "all", None, 50)
        assert "leak" in out and calls == []


# ------------------------------------- summary: global fallback row recovery


class TestGlobalRowRecovery:
    async def test_global_row_refusal_names_the_global_index(self):
        # No row id: the demotion is not attempted, so the recovery hint shows.
        row = _row(id=None, guild_id=None)
        with pytest.raises(ToolExecutionError, match="global index") as exc:
            await tools_mod._deny_stale_public(row, OWNER, NAME)
        assert "rebuild:True" in str(exc.value) and "direct message" in str(exc.value)

    async def test_server_row_refusal_names_the_rebuild(self):
        row = _row(id=None, guild_id="123")
        with pytest.raises(ToolExecutionError, match="rebuild:True") as exc:
            await tools_mod._deny_stale_public(row, OWNER, NAME)
        assert "global index" not in str(exc.value)


# ------------------------------------------- 4857231536: class range folding


class TestRangeFolding:
    @pytest.mark.parametrize("path,pattern,expected", [
        ("_.py", "[A-z].py", True),
        ("`.py", "[A-z].py", True),
        ("B.py", "[a-z].py", True),
        ("b.py", "[A-Z].py", True),
        ("B.py", "[!a-z].py", False),
        ("_.py", "[!a-z].py", True),
        ("_.py", "[!A-z].py", False),
        ("z.py", "[Z-a].py", True),
        ("A.py", "[Z-a].py", True),
        ("^.py", "[Z-a].py", True),
        ("b.py", "[Z-a].py", False),
        ("SRC/X.PY", "src/x.py", True),
    ])
    def test_matches_like_ripgrep(self, path, pattern, expected):
        assert _glob_matches(path, pattern) is expected

    def test_range_ascending_as_written_is_valid(self):
        validate_file_pattern("[Z-a].py")
        validate_file_pattern("[A-z].py")
        with pytest.raises(ValueError, match="must ascend"):
            validate_file_pattern("[a-Z].py")

    @pytest.mark.skipif(shutil.which("rg") is None, reason="ripgrep not installed")
    @pytest.mark.parametrize("pattern", ["[A-z].py", "[a-z].py", "[!a-z].py", "[Z-a].py"])
    def test_same_files_as_ripgrep(self, tmp_path, pattern):
        import subprocess

        # Distinct names only: the test host's file system may fold case.
        names = ["_.py", "B.py", "c.py", "^.py", "1.py", "z.py"]
        for name in names:
            (tmp_path / name).write_text("needle\n", encoding="utf-8")
        out = subprocess.run(
            ["rg", "--no-config", "--glob-case-insensitive", f"--glob={pattern}",
             "--files", "--", "."],
            cwd=tmp_path, capture_output=True, text=True, check=False).stdout
        rg_found = {Path(line).name for line in out.splitlines() if line.strip()}
        ours = {name for name in names if _glob_matches(name, pattern)}
        assert ours == rg_found


# ------------------------------------- 4857231550: one file scope for both


class TestRipgrepFileScope:
    async def _args(self, tmp_path, monkeypatch, pattern):
        seen: List[Any] = []
        monkeypatch.setattr(rs.shutil, "which", lambda name: "rg")

        async def exec_(*args, **kw):
            seen.append(args)
            raise RuntimeError("stop")

        monkeypatch.setattr(asyncio, "create_subprocess_exec", exec_)
        mgr = RepoSearchManager(RepoCacheManager(cache_dir=str(tmp_path / "c")))
        with pytest.raises(RuntimeError, match="stop"):
            await mgr._search_checkout(tmp_path, OWNER, NAME, "q", pattern, 5, 1)
        args = list(seen[0])
        return args[:args.index("--")]

    async def test_default_includes_hidden_and_ignored_but_not_git(
        self, tmp_path, monkeypatch
    ):
        opts = await self._args(tmp_path, monkeypatch, "*")
        assert {"--hidden", "--no-ignore", "--no-follow"} <= set(opts)
        assert opts[-1] == "--glob=!.git"

    async def test_git_exclusion_wins_over_the_callers_glob(self, tmp_path, monkeypatch):
        opts = await self._args(tmp_path, monkeypatch, "**")
        assert opts.index("--glob=**") < opts.index("--glob=!.git")
        assert "--glob-case-insensitive" in opts

    @pytest.mark.skipif(shutil.which("rg") is None, reason="ripgrep not installed")
    async def test_both_backends_find_the_same_files(self, tmp_path, monkeypatch):
        repo = tmp_path / "repo"
        (repo / ".github" / "workflows").mkdir(parents=True)
        (repo / ".github" / "workflows" / "test.yml").write_text("needle\n")
        (repo / "build").mkdir()
        (repo / "build" / "out.txt").write_text("needle\n")
        (repo / ".gitignore").write_text("build/\n")
        (repo / "src.py").write_text("needle\n")
        (repo / ".git").mkdir()
        (repo / ".git" / "config").write_text("needle\n")
        mgr = RepoSearchManager(RepoCacheManager(cache_dir=str(tmp_path / "c")))
        via_rg = await mgr._search_checkout(repo, OWNER, NAME, "needle", "*", 20, 0)
        monkeypatch.setattr(rs.shutil, "which", lambda name: None)
        builtin = await mgr._search_checkout(repo, OWNER, NAME, "needle", "*", 20, 0)

        def files(resp):
            paths = (r.file_path.replace("\\", "/") for r in resp.results)
            return {p[2:] if p.startswith("./") else p for p in paths}

        expected = {".github/workflows/test.yml", "build/out.txt", "src.py"}
        assert files(builtin) == expected
        assert files(via_rg) == expected


# ------------------------- 4857231560: the admitted id travels with a checkout


def _ok_routes(gh_id: int) -> Dict[str, _Resp]:
    return {
        f"https://api.github.com/repositories/{gh_id}/commits/{HEAD_SHA}":
            _Resp(200, {"sha": HEAD_SHA}),
        f"https://api.github.com/repos/{OWNER}/{NAME}": _Resp(200, {"id": gh_id}),
        f"https://api.github.com/repositories/{gh_id}/git/ref/heads/main":
            _Resp(200, {"object": {"sha": HEAD_SHA}}),
    }


class TestAdmittedIdOnCheckout:
    async def _setup(self, tmp_path, monkeypatch):
        import app.repo_knowledge as rk
        clones: List[List[str]] = []
        monkeypatch.setattr(rk, "_run_git", await _fake_clone(clones))
        mgr = RepoSearchManager(RepoCacheManager(cache_dir=str(tmp_path / "c")))

        async def origin_ok(*a):
            return True

        mgr._verify_clone_origin = origin_ok
        return mgr, mgr._search_clone_path(OWNER, NAME), clones

    async def test_new_checkout_records_its_id(self, tmp_path, monkeypatch):
        mgr, path, _ = await self._setup(tmp_path, monkeypatch)
        _patch_session(monkeypatch, _ok_routes(5))
        assert await mgr._ensure_repo_cloned_locked(OWNER, NAME, path, indexed_repo_id=5)
        assert mgr._admitted_repo_id(path) == 5
        assert (path / ".git" / rs.SEARCH_CLONE_ID_MARKER).is_file()

    async def test_same_id_reuses_without_a_request(self, tmp_path, monkeypatch):
        mgr, path, clones = await self._setup(tmp_path, monkeypatch)
        _patch_session(monkeypatch, _ok_routes(5))
        await mgr._ensure_repo_cloned_locked(OWNER, NAME, path, indexed_repo_id=5)
        clones.clear()
        calls = _patch_session(monkeypatch, {})
        assert await mgr._ensure_repo_cloned_locked(
            OWNER, NAME, path, indexed_repo_id=5) == path
        assert calls == [] and clones == []

    async def test_other_id_is_admitted_afresh(self, tmp_path, monkeypatch):
        mgr, path, clones = await self._setup(tmp_path, monkeypatch)
        _patch_session(monkeypatch, _ok_routes(5))
        await mgr._ensure_repo_cloned_locked(OWNER, NAME, path, indexed_repo_id=5)
        clones.clear()
        # The name now reports id 5, not 6: the id-6 search must not reuse
        # the id-5 checkout. The refused replacement leaves it in place for
        # later id-5 searches (round 48, #132 review).
        _patch_session(monkeypatch, {
            f"https://api.github.com/repositories/6/commits/{HEAD_SHA}":
                _Resp(200, {"sha": HEAD_SHA}),
            f"https://api.github.com/repos/{OWNER}/{NAME}": _Resp(200, {"id": 5})})
        with pytest.raises(RepositoryIdentityError):
            await mgr._ensure_repo_cloned_locked(OWNER, NAME, path, indexed_repo_id=6)
        assert clones and mgr._admitted_repo_id(path) == 5

    async def test_checkout_without_a_record_is_admitted_afresh(
        self, tmp_path, monkeypatch
    ):
        mgr, path, clones = await self._setup(tmp_path, monkeypatch)
        (path / ".git").mkdir(parents=True)  # an older checkout: no record
        calls = _patch_session(monkeypatch, _ok_routes(5))
        assert await mgr._ensure_repo_cloned_locked(
            OWNER, NAME, path, indexed_repo_id=5) == path
        assert clones and calls and mgr._admitted_repo_id(path) == 5

    async def test_unbound_request_reuses_any_recent_checkout(self, tmp_path, monkeypatch):
        mgr, path, clones = await self._setup(tmp_path, monkeypatch)
        (path / ".git").mkdir(parents=True)
        assert await mgr._ensure_repo_cloned_locked(OWNER, NAME, path) == path
        assert clones == []

    def test_unreadable_record_is_none(self, tmp_path):
        (tmp_path / ".git").mkdir()
        (tmp_path / ".git" / rs.SEARCH_CLONE_ID_MARKER).write_text("not-an-id")
        assert RepoSearchManager._admitted_repo_id(tmp_path) is None


# ----------------------------- 4857231575: the name lookup has a deadline


class TestNameLookupDeadline:
    async def test_session_has_a_30s_total_timeout(self, tmp_path, monkeypatch):
        name_url = f"https://api.github.com/repos/{OWNER}/{NAME}"
        _, ctor = _patch_token_session(monkeypatch, {
            (name_url, False): _Resp(200, {"id": 5})})
        mgr = RepoSearchManager(RepoCacheManager(cache_dir=str(tmp_path / "c")))
        await mgr._check_public_identity(OWNER, NAME, 5)
        assert ctor[0]["timeout"].total == 30

    async def test_timeout_is_retryable_and_keeps_nothing(self, tmp_path, monkeypatch):
        import app.repo_knowledge as rk
        monkeypatch.setattr(rk, "_run_git", await _fake_clone([]))
        name_url = f"https://api.github.com/repos/{OWNER}/{NAME}"
        calls, _ = _patch_token_session(monkeypatch, {
            (COMMIT_URL, False): _Resp(200, {"sha": HEAD_SHA}),
            (name_url, False): asyncio.TimeoutError()})
        mgr = RepoSearchManager(RepoCacheManager(cache_dir=str(tmp_path / "c")))
        path = mgr._search_clone_path(OWNER, NAME)
        # A RuntimeError (retryable), not an identity mismatch: the clone
        # preparation gives None and the staging folder is gone.
        assert await mgr._ensure_repo_cloned_locked(
            OWNER, NAME, path, indexed_repo_id=5) is None
        # The name lookup was reached (after the commit check) and timed
        # out: no earlier failure produced the None (#132 review).
        urls = [url for url, _authed in calls]
        assert COMMIT_URL in urls and name_url in urls
        assert urls.index(COMMIT_URL) < urls.index(name_url)
        staging = (tmp_path / "c" / f"{rk.SEARCH_CLONE_DIR}.staging"
                   / OWNER.lower() / NAME.lower())
        assert not path.exists() and not staging.exists()
