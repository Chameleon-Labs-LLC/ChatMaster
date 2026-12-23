"""PR #132 review round 29: app/repo_search.py.

Covers:
- file_pattern syntax is the same for every backend: brace alternation and
  a leading '!' are refused; '[!...]' classes stay valid
- the search cache key includes the access mode (require_public and the
  granted repository id)
- the GitHub API search applies the whole glob to its results, after the
  repository-id check has seen every item
- a skipped over-long ripgrep JSON line is reported in the response notes
- a stopped ripgrep search reads its stdout to the end (bounded)
- a page cut at max_results is reported as truncated, not as the exact total
- round 32: filename: only for a literal name; GitHub's incomplete_results
  survives filtering and the count is shown as a lower bound; max_results caps
  text_matches fragments; ripgrep globs are case-insensitive; the stdout
  drain runs alongside the wait for a killed ripgrep
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import shutil
from unittest.mock import AsyncMock, MagicMock

import pytest

import app.repo_search as rs
from app.repo_cache import RepoCacheManager, search_cache_prefix
from tests.test_repo_search_round24 import _pretend_ripgrep_is_installed
from app.repo_search import (
    RepoSearchManager,
    RepositoryIdentityError,
    SearchResponse,
    SearchResult,
    validate_file_pattern,
)

OWNER, NAME = "octo", "demo"


# ------------------------------------------------------------ B: glob syntax


class TestFilePatternSyntax:
    @pytest.mark.parametrize("pattern", [
        "*", "*.py", "src/**/*.ts", "src/[ab].py", "src/[!x].py", "[!_]*.md",
    ])
    def test_shared_syntax_is_valid(self, pattern):
        validate_file_pattern(pattern)

    @pytest.mark.parametrize("pattern", ["*.{py,ts}", "src/{a,b}/*.py", "a,b", "{x}", "x}"])
    def test_brace_alternation_is_refused(self, pattern):
        with pytest.raises(ValueError, match="brace alternation"):
            validate_file_pattern(pattern)

    @pytest.mark.parametrize("pattern", ["!*.py", "!src/**"])
    def test_leading_negation_is_refused(self, pattern):
        with pytest.raises(ValueError, match="leading '!'"):
            validate_file_pattern(pattern)

    async def test_search_refuses_braces_before_searching(self):
        mgr = RepoSearchManager(MagicMock(), github_token="tok")
        mgr._search_via_github_api = AsyncMock(side_effect=AssertionError("must not search"))
        mgr._search_via_ripgrep = AsyncMock(side_effect=AssertionError("must not search"))
        with pytest.raises(ValueError, match="brace alternation"):
            await mgr.search_codebase(OWNER, NAME, "q", file_pattern="*.{py,ts}",
                                      use_cache=False)


# ------------------------------------------------- C: cache key and access mode


def _response(method="local_ripgrep", path="a.py"):
    return SearchResponse(
        query="q", repo_owner=OWNER, repo_name=NAME,
        results=[SearchResult(path, 1, "q", [], [])],
        total_count=1, search_method=method,
    )


class TestCacheKeyAccessMode:
    def test_access_mode_changes_the_key(self):
        mgr = RepoSearchManager(MagicMock())
        args = (OWNER, NAME, "q", "*.py", "code", 5, 3)
        keys = {
            mgr._get_search_cache_key(*args),
            mgr._get_search_cache_key(*args, require_public=True),
            mgr._get_search_cache_key(*args, expected_repo_id=5),
            mgr._get_search_cache_key(*args, expected_repo_id=6),
        }
        assert len(keys) == 4
        # The defaults are the credentialed, ungranted mode.
        assert mgr._get_search_cache_key(*args) == mgr._get_search_cache_key(
            *args, require_public=False, expected_repo_id=None)

    def test_key_still_matches_invalidation_naming(self):
        key = RepoSearchManager(MagicMock())._get_search_cache_key(
            OWNER, NAME, "q", "*", "code", 5, 3, require_public=True, expected_repo_id=7)
        pattern = re.escape(search_cache_prefix(OWNER, NAME)) + r"[0-9a-f]{64}\.json"
        assert re.fullmatch(pattern, f"{key}.json".lower())

    async def test_public_and_credentialed_results_never_share_an_entry(self, tmp_path, monkeypatch):
        _pretend_ripgrep_is_installed(monkeypatch)
        cache = RepoCacheManager(cache_dir=str(tmp_path / "c"))
        mgr = RepoSearchManager(cache, github_token="tok")
        mgr._search_via_ripgrep = AsyncMock(side_effect=lambda *a, **k: _response())
        mgr._search_via_github_api = AsyncMock(
            side_effect=lambda *a, **k: _response("github_api", "private.py"))

        public = await mgr.search_codebase(OWNER, NAME, "q", require_public=True)
        credentialed = await mgr.search_codebase(OWNER, NAME, "q")
        assert public.search_method == "local_ripgrep"
        assert credentialed.search_method == "github_api"  # not the public entry
        again = await mgr.search_codebase(OWNER, NAME, "q", require_public=True)
        assert again.results[0].file_path == "a.py"  # not the credentialed entry
        assert mgr._search_via_ripgrep.await_count == 1
        assert mgr._search_via_github_api.await_count == 1
        await cache.invalidate_repo(OWNER, NAME)
        assert list((tmp_path / "c" / "search").glob("*.json")) == []


# ------------------------------------------------ D: API results are filtered


def _api_session(items, total=None, seen=None, incomplete=False):
    class _Resp:
        status = 200
        headers: dict = {}

        async def json(self):
            return {"total_count": len(items) if total is None else total,
                    "incomplete_results": incomplete, "items": items}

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
            if seen is not None:
                seen.append(kwargs.get("params"))
            return _Resp()

    return _Session


def _item(path, repo_id=5):
    return {"path": path, "repository": {"id": repo_id, "full_name": f"{OWNER}/{NAME}"},
            "text_matches": [{"fragment": f"x\nneedle in {path}\ny", "property": "content"}]}


class TestApiFileFilter:
    PATTERN = "src/**/tests/**/*.py"  # two '**': no single API qualifier says this

    async def test_out_of_scope_results_are_dropped(self, monkeypatch):
        import aiohttp
        seen = []
        items = [_item("docs/x.py"), _item("src/a/tests/b/t.py"), _item("src/tests/c.txt"),
                 _item("src/tests/u.py"), _item("lib/tests/v.py")]
        monkeypatch.setattr(aiohttp, "ClientSession", _api_session(items, seen=seen))
        mgr = RepoSearchManager(MagicMock(), github_token="tok")
        out = await mgr._search_via_github_api(OWNER, NAME, "needle", self.PATTERN, 5, 1)
        assert [r.file_path for r in out.results] == ["src/a/tests/b/t.py", "src/tests/u.py"]
        assert out.total_count == 2 and not out.truncated and out.notes == []
        q = seen[0]["q"]
        assert "path:src" in q and "filename:" not in q  # wildcard name: local filter
        assert seen[0]["per_page"] == 100  # dropped files do not use up the slots

    async def test_out_of_scope_files_do_not_take_result_slots(self, monkeypatch):
        import aiohttp
        items = [_item(f"other/{i}.py") for i in range(10)] + [_item("src/tests/u.py")]
        monkeypatch.setattr(aiohttp, "ClientSession", _api_session(items))
        mgr = RepoSearchManager(MagicMock(), github_token="tok")
        out = await mgr._search_via_github_api(OWNER, NAME, "needle", self.PATTERN, 2, 0)
        assert [r.file_path for r in out.results] == ["src/tests/u.py"]

    async def test_identity_check_sees_items_the_filter_drops(self, monkeypatch):
        import aiohttp
        items = [_item("src/tests/u.py"), _item("elsewhere/x.md", repo_id=9)]
        monkeypatch.setattr(aiohttp, "ClientSession", _api_session(items))
        mgr = RepoSearchManager(MagicMock(), github_token="tok")
        with pytest.raises(RepositoryIdentityError):
            await mgr._search_via_github_api(
                OWNER, NAME, "needle", self.PATTERN, 5, 0, expected_repo_id=5)

    async def test_more_pages_mean_a_truncated_lower_bound(self, monkeypatch):
        import aiohttp
        monkeypatch.setattr(aiohttp, "ClientSession", _api_session(
            [_item("src/tests/u.py"), _item("x/y.py")], total=500))
        mgr = RepoSearchManager(MagicMock(), github_token="tok")
        out = await mgr._search_via_github_api(OWNER, NAME, "needle", self.PATTERN, 5, 0)
        assert out.total_count == 1 and out.truncated
        assert out.notes and "first page" in out.notes[0]

    async def test_unfiltered_search_is_unchanged(self, monkeypatch):
        import aiohttp
        seen = []
        monkeypatch.setattr(aiohttp, "ClientSession", _api_session(
            [_item("a.py"), _item("b/c.md")], total=40, seen=seen))
        mgr = RepoSearchManager(MagicMock(), github_token="tok")
        out = await mgr._search_via_github_api(OWNER, NAME, "needle", "*", 5, 0)
        assert [r.file_path for r in out.results] == ["a.py", "b/c.md"]
        assert out.total_count == 40 and out.truncated
        assert seen[0]["per_page"] == 5 and "path:" not in seen[0]["q"]

    @pytest.mark.parametrize("pattern, expected", [
        ("*", []),
        ("*.py", []),
        ("src/*.py", ["path:src"]),
        ("src/**/*.ts", ["path:src"]),
        ("src/lib/[ab].py", ["path:src/lib"]),
        ("**/tests/*.py", []),
        ("src/**", ["path:src"]),
        ("a?.py", []),
        ("[ab].py", []),
        ("Makefile", ["filename:Makefile"]),
        ("src/app/main.py", ["path:src/app", "filename:main.py"]),
    ])
    def test_qualifiers_never_exclude_a_match(self, pattern, expected):
        assert rs._github_qualifiers(pattern) == expected


# ------------------------------------------------------- fake ripgrep process


class _FakeRg:
    """A ripgrep process with real stream readers. ``on_kill`` is extra
    stdout fed when it is killed; ``eof_on_kill`` False keeps stdout open."""

    def __init__(self, limit, on_kill=b"", eof_on_kill=True):
        self.stdout = asyncio.StreamReader(limit=limit)
        self.stderr = asyncio.StreamReader(limit=limit)
        self.returncode = None
        self.events = []
        self._exited = asyncio.Event()
        self._code = None
        self._on_kill = on_kill
        self._eof_on_kill = eof_on_kill

    def exit(self, code, eof=True):
        self._code = code
        if eof:
            self.stdout.feed_eof()
        self.stderr.feed_eof()
        self._exited.set()

    def kill(self):
        self.events.append("kill")
        if self._on_kill:
            self.stdout.feed_data(self._on_kill)
        self.exit(-9, eof=self._eof_on_kill)

    async def wait(self):
        self.events.append("wait")
        await self._exited.wait()
        self.returncode = self._code
        return self.returncode


def _rg_line(kind, path, number, text):
    return (json.dumps({"type": kind, "data": {
        "path": {"text": path}, "line_number": number,
        "lines": {"text": text + "\n"}}}) + "\n").encode()


def _rg_event(kind, path):
    return (json.dumps({"type": kind, "data": {"path": {"text": path}}}) + "\n").encode()


@pytest.fixture
def rg_env(tmp_path, monkeypatch):
    """A manager whose ripgrep is a _FakeRg; returns (mgr, procs, options)."""
    monkeypatch.setattr(rs.shutil, "which", lambda name: "rg")
    procs, options = [], {}

    async def fake_exec(*args, **kw):
        proc = _FakeRg(kw.get("limit", 2 ** 16), **options)
        proc.args = args
        procs.append(proc)
        return proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    mgr = RepoSearchManager(RepoCacheManager(cache_dir=str(tmp_path / "c")))
    return mgr, procs, options


async def _started(procs):
    for _ in range(100):
        if procs:
            return procs[0]
        await asyncio.sleep(0)
    raise AssertionError("ripgrep was never started")


# --------------------------------------------- E: skipped over-long JSON lines


class TestSkippedLongLines:
    async def test_skipped_line_is_noted_once_and_cached(self, tmp_path, rg_env, monkeypatch):
        mgr, procs, _ = rg_env
        monkeypatch.setattr(rs, "_RG_MAX_LINE_BYTES", 300)
        task = asyncio.create_task(mgr._search_checkout(tmp_path, OWNER, NAME, "q", "*", 5, 0))
        proc = await _started(procs)
        proc.stdout.feed_data(_rg_line("match", "a.py", 1, "q" + "x" * 2000))
        proc.stdout.feed_data(_rg_line("match", "a.py", 2, "q short"))
        proc.stdout.feed_data(_rg_line("match", "a.py", 3, "q" + "y" * 2000))
        proc.exit(0)
        out = await asyncio.wait_for(task, 5)
        assert [r.line_content for r in out.results] == ["q short"]
        assert out.notes == [rs._RG_SKIPPED_NOTE]
        await mgr.cache_manager.set_search_results("k", out)
        again = await mgr.cache_manager.get_search_results("k")
        assert again.notes == [rs._RG_SKIPPED_NOTE]

    async def test_no_note_without_a_skipped_line(self, tmp_path, rg_env):
        mgr, procs, _ = rg_env
        task = asyncio.create_task(mgr._search_checkout(tmp_path, OWNER, NAME, "q", "*", 5, 0))
        proc = await _started(procs)
        proc.stdout.feed_data(_rg_line("match", "a.py", 1, "q"))
        proc.exit(0)
        assert (await asyncio.wait_for(task, 5)).notes == []


# ------------------------------------------------- F: stdout drained on stop


class TestStdoutDrained:
    async def test_stdout_is_read_to_its_end_after_an_early_stop(self, tmp_path, rg_env):
        mgr, procs, options = rg_env
        options["on_kill"] = b"".join(
            _rg_line("match", "z.py", n, "q late") for n in range(1, 2000))
        task = asyncio.create_task(mgr._search_checkout(tmp_path, OWNER, NAME, "q", "*", 1, 0))
        proc = await _started(procs)
        proc.stdout.feed_data(_rg_line("match", "a.py", 1, "q1"))
        proc.stdout.feed_data(_rg_line("match", "a.py", 2, "q2"))
        out = await asyncio.wait_for(task, 5)
        assert [r.line_content for r in out.results] == ["q1"]
        assert proc.events == ["kill", "wait"]
        assert proc.stdout.at_eof()  # everything after the stop was read and dropped

    async def test_drain_is_bounded_when_stdout_never_ends(
            self, tmp_path, rg_env, monkeypatch, caplog):
        mgr, procs, options = rg_env
        options["eof_on_kill"] = False
        monkeypatch.setattr(rs, "_RG_DRAIN_SECONDS", 0.1)
        task = asyncio.create_task(mgr._search_checkout(tmp_path, OWNER, NAME, "q", "*", 1, 0))
        proc = await _started(procs)
        proc.stdout.feed_data(_rg_line("match", "a.py", 1, "q1"))
        proc.stdout.feed_data(_rg_line("match", "a.py", 2, "q2"))
        with caplog.at_level(logging.WARNING, logger="app.repo_search"):
            out = await asyncio.wait_for(task, 5)
        assert [r.line_content for r in out.results] == ["q1"] and out.truncated
        assert not proc.stdout.at_eof()
        assert any("did not close" in r.getMessage() for r in caplog.records)


# ------------------------------------------------------ G: truncation is honest


class TestRipgrepTruncation:
    async def _run(self, rg_env, tmp_path, chunks, max_results, context, exit_code=None):
        mgr, procs, _ = rg_env
        task = asyncio.create_task(
            mgr._search_checkout(tmp_path, OWNER, NAME, "q", "*", max_results, context))
        proc = await _started(procs)
        for chunk in chunks:
            proc.stdout.feed_data(chunk)
        if exit_code is not None:
            proc.exit(exit_code)
        return await asyncio.wait_for(task, 5), proc

    async def test_exactly_max_results_is_an_exact_total(self, tmp_path, rg_env):
        chunks = [_rg_event("begin", "a.py")] + [
            _rg_line("match", "a.py", n, f"q{n}") for n in (1, 2, 3)] + [_rg_event("end", "a.py")]
        out, proc = await self._run(rg_env, tmp_path, chunks, 3, 0, exit_code=0)
        assert len(out.results) == 3 and out.total_count == 3 and not out.truncated
        assert "kill" not in proc.events

    async def test_one_more_match_means_truncated(self, tmp_path, rg_env):
        chunks = [_rg_event("begin", "a.py")] + [
            _rg_line("match", "a.py", n, f"q{n}") for n in (1, 2, 3, 4)]
        out, proc = await self._run(rg_env, tmp_path, chunks, 3, 0)  # rg never exits
        assert [r.line_content for r in out.results] == ["q1", "q2", "q3"]
        assert out.total_count == 3 and out.truncated
        assert proc.events == ["kill", "wait"]

    async def test_stops_at_the_extra_match_once_context_is_complete(self, tmp_path, rg_env):
        chunks = [
            _rg_event("begin", "a.py"),
            _rg_line("match", "a.py", 1, "q1"),
            _rg_line("context", "a.py", 2, "c2"),
            _rg_line("context", "a.py", 3, "c3"),
            _rg_line("match", "a.py", 9, "q9"),  # the extra match, outside q1's window
        ]
        out, proc = await self._run(rg_env, tmp_path, chunks, 1, 2)  # rg never exits
        assert [(r.line_number, r.context_after) for r in out.results] == [(1, ["c2", "c3"])]
        assert out.truncated and "kill" in proc.events

    async def test_extra_match_inside_the_window_finishes_the_kept_context(
            self, tmp_path, rg_env):
        chunks = [
            _rg_event("begin", "a.py"),
            _rg_line("match", "a.py", 1, "q1"),
            _rg_line("match", "a.py", 2, "q2"),  # extra, inside q1's after-window
            _rg_line("context", "a.py", 3, "c3"),
        ]
        out, _ = await self._run(rg_env, tmp_path, chunks, 1, 2)  # rg never exits
        assert [(r.line_number, r.context_after) for r in out.results] == [(1, ["q2", "c3"])]
        assert out.truncated

    def test_parser_flags_truncation(self):
        parser = rs._RipgrepJsonParser(1, 0)
        assert not parser.feed(_rg_line("match", "a.py", 1, "q"))
        assert not parser.truncated
        assert parser.feed(_rg_line("match", "a.py", 2, "q"))
        assert parser.truncated and len(parser.results) == 1


class TestBuiltinTruncation:
    @pytest.fixture
    def no_rg(self, monkeypatch):
        monkeypatch.setattr(rs.shutil, "which", lambda name: None)

    async def test_exactly_max_results_is_an_exact_total(self, tmp_path, no_rg):
        (tmp_path / "a.txt").write_text("needle\nneedle\n", encoding="utf-8")
        mgr = RepoSearchManager(RepoCacheManager(cache_dir=str(tmp_path / "c")))
        out = await mgr._search_checkout(tmp_path, OWNER, NAME, "needle", "*.txt", 2, 0)
        assert len(out.results) == 2 and out.total_count == 2 and not out.truncated

    async def test_more_than_max_results_is_truncated(self, tmp_path, no_rg):
        (tmp_path / "a.txt").write_text("needle\n" * 50, encoding="utf-8")
        mgr = RepoSearchManager(RepoCacheManager(cache_dir=str(tmp_path / "c")))
        out = await mgr._search_checkout(tmp_path, OWNER, NAME, "needle", "*.txt", 2, 0)
        assert [r.line_number for r in out.results] == [1, 2]
        assert out.total_count == 2 and out.truncated

    def test_worker_stops_after_one_extra_match(self, tmp_path):
        (tmp_path / "a.txt").write_text("needle\n" * 50, encoding="utf-8")
        hits = RepoSearchManager._search_files_python(tmp_path, "needle", "*", 3, 0)
        assert [h.line_number for h in hits] == [1, 2, 3, 4]


# ------------------------------------------- round 32: incomplete API results


class TestApiIncompleteResults:
    @pytest.mark.parametrize("pattern", ["*", "src/**/*.py"])
    async def test_incomplete_results_are_noted(self, monkeypatch, pattern):
        import aiohttp
        # total_count equals the page, so a filtered search sees a "complete"
        # page; GitHub's own flag must still survive.
        monkeypatch.setattr(aiohttp, "ClientSession", _api_session(
            [_item("src/a.py")], incomplete=True))
        mgr = RepoSearchManager(MagicMock(), github_token="tok")
        out = await mgr._search_via_github_api(OWNER, NAME, "needle", pattern, 5, 0)
        assert rs.API_INCOMPLETE_NOTE in out.notes
        assert [r.file_path for r in out.results] == ["src/a.py"]

    async def test_complete_results_have_no_note(self, monkeypatch):
        import aiohttp
        monkeypatch.setattr(aiohttp, "ClientSession", _api_session([_item("src/a.py")]))
        mgr = RepoSearchManager(MagicMock(), github_token="tok")
        out = await mgr._search_via_github_api(OWNER, NAME, "needle", "src/**/*.py", 5, 0)
        assert out.notes == []

    async def test_incomplete_note_is_cached(self, tmp_path, monkeypatch):
        import aiohttp
        monkeypatch.setattr(aiohttp, "ClientSession", _api_session([], incomplete=True))
        cache = RepoCacheManager(cache_dir=str(tmp_path / "c"))
        mgr = RepoSearchManager(cache, github_token="tok")
        out = await mgr._search_via_github_api(OWNER, NAME, "needle", "*", 5, 0)
        await cache.set_search_results("k", out)
        assert rs.API_INCOMPLETE_NOTE in (await cache.get_search_results("k")).notes


def _formatter_env(monkeypatch, response):
    import app.tools as tools_mod

    class _Mgr:
        def __init__(self, cache):
            pass

        async def search_codebase(self, **kw):
            return response

    monkeypatch.setattr(rs, "RepoSearchManager", _Mgr)
    monkeypatch.setattr(tools_mod, "get_cache_manager", lambda: MagicMock())
    monkeypatch.setattr(tools_mod, "authorize_indexed_repo", AsyncMock(
        return_value={"access_level": "public", "is_private": False}))
    return tools_mod


class TestFormatterLowerBound:
    async def test_incomplete_count_is_not_exact(self, monkeypatch):
        response = SearchResponse(
            query="needle", repo_owner=OWNER, repo_name=NAME,
            results=[SearchResult("a.py", 1, "needle", [], [])], total_count=1,
            search_method="github_api", notes=[rs.API_INCOMPLETE_NOTE])
        tools_mod = _formatter_env(monkeypatch, response)
        out = await tools_mod.search_repository(f"{OWNER}/{NAME}", "needle", max_results=5)
        assert "**Matching files:** at least 1" in out
        assert "**Matching files:** 1\n" not in out

    async def test_incomplete_zero_items_is_not_no_matches(self, monkeypatch):
        response = SearchResponse(
            query="needle", repo_owner=OWNER, repo_name=NAME, results=[], total_count=0,
            search_method="github_api", notes=[rs.API_INCOMPLETE_NOTE])
        tools_mod = _formatter_env(monkeypatch, response)
        out = await tools_mod.search_repository(f"{OWNER}/{NAME}", "needle", max_results=5)
        assert "**Matching files:** at least 0" in out
        assert "No matches found." not in out
        assert "incomplete" in out

    async def test_complete_count_stays_exact(self, monkeypatch):
        response = SearchResponse(
            query="needle", repo_owner=OWNER, repo_name=NAME, results=[], total_count=0,
            search_method="github_api")
        tools_mod = _formatter_env(monkeypatch, response)
        out = await tools_mod.search_repository(f"{OWNER}/{NAME}", "needle", max_results=5)
        # An exact zero, for what GitHub's search covers (round 51 review)
        assert "**Matching files:** 0" in out
        assert "No matches in GitHub's searchable files" in out
        assert "default branch" in out


# ------------------------------------------ round 32: fragments obey the cap


def _multi_item(path, fragments, repo_id=5):
    return {"path": path, "repository": {"id": repo_id, "full_name": f"{OWNER}/{NAME}"},
            "text_matches": [{"fragment": f"needle {n} in {path}", "property": "content"}
                             for n in range(fragments)]}


class TestFragmentCap:
    @pytest.mark.parametrize("pattern", ["*", "src/**/*.py"])
    async def test_fragments_never_exceed_max_results(self, monkeypatch, pattern):
        import aiohttp
        monkeypatch.setattr(aiohttp, "ClientSession", _api_session(
            [_multi_item("src/a.py", 4)]))
        mgr = RepoSearchManager(MagicMock(), github_token="tok")
        out = await mgr._search_via_github_api(OWNER, NAME, "needle", pattern, 2, 0)
        assert len(out.results) == 2
        assert out.truncated  # a fragment was omitted

    async def test_cap_spans_files(self, monkeypatch):
        import aiohttp
        monkeypatch.setattr(aiohttp, "ClientSession", _api_session(
            [_multi_item("a.py", 2), _multi_item("b.py", 2)]))
        mgr = RepoSearchManager(MagicMock(), github_token="tok")
        out = await mgr._search_via_github_api(OWNER, NAME, "needle", "*", 3, 0)
        assert [r.file_path for r in out.results] == ["a.py", "a.py", "b.py"]
        assert out.truncated

    async def test_exact_fit_is_not_truncated(self, monkeypatch):
        import aiohttp
        monkeypatch.setattr(aiohttp, "ClientSession", _api_session(
            [_multi_item("a.py", 2)]))
        mgr = RepoSearchManager(MagicMock(), github_token="tok")
        out = await mgr._search_via_github_api(OWNER, NAME, "needle", "*", 2, 0)
        assert len(out.results) == 2 and not out.truncated

    async def test_identity_is_checked_on_items_past_the_cap(self, monkeypatch):
        import aiohttp
        monkeypatch.setattr(aiohttp, "ClientSession", _api_session(
            [_multi_item("a.py", 3), _multi_item("b.py", 1, repo_id=9)]))
        mgr = RepoSearchManager(MagicMock(), github_token="tok")
        with pytest.raises(RepositoryIdentityError):
            await mgr._search_via_github_api(
                OWNER, NAME, "needle", "*", 1, 0, expected_repo_id=5)


# ------------------------------------- round 32: case-insensitive ripgrep globs


class TestRipgrepGlobCase:
    async def test_glob_case_insensitive_flag_is_passed(self, tmp_path, rg_env):
        mgr, procs, _ = rg_env
        task = asyncio.create_task(
            mgr._search_checkout(tmp_path, OWNER, NAME, "q", "src/*.py", 5, 0))
        proc = await _started(procs)
        proc.exit(1)
        await asyncio.wait_for(task, 5)
        args = list(proc.args)
        assert "--glob-case-insensitive" in args
        assert args.index("--glob-case-insensitive") < args.index("--glob=src/*.py")

    @pytest.mark.skipif(shutil.which("rg") is None, reason="ripgrep is not installed")
    async def test_real_ripgrep_matches_glob_case_insensitively(self, tmp_path):
        (tmp_path / "src").mkdir()
        (tmp_path / "src" / "MAIN.PY").write_text("needle here\n", encoding="utf-8")
        (tmp_path / "src" / "other.txt").write_text("needle there\n", encoding="utf-8")
        mgr = RepoSearchManager(RepoCacheManager(cache_dir=str(tmp_path / "c")))
        out = await mgr._search_checkout(tmp_path, OWNER, NAME, "needle", "src/*.py", 5, 0)
        assert out.search_method == "local_ripgrep"
        assert [r.file_path.replace("\\", "/").removeprefix("./") for r in out.results] == [
            "src/MAIN.PY"]
        # The built-in matcher agrees.
        assert rs._glob_matches("src/MAIN.PY", "src/*.py")


# ---------------------------------- round 32: drain runs alongside the wait


class _PipeBoundRg(_FakeRg):
    """A killed ripgrep whose wait() cannot resolve until its stdout has
    been read to the end (CPython 3.12: wait() waits for the pipes)."""

    def kill(self):
        self.events.append("kill")
        self.stdout.feed_data(b"".join(
            _rg_line("match", "z.py", n, "q late") for n in range(1, 500)))
        self.stdout.feed_eof()
        self.stderr.feed_eof()
        self._code = -9

    async def wait(self):
        self.events.append("wait")
        while not self.stdout.at_eof():
            await asyncio.sleep(0.01)
        self.returncode = self._code
        return self.returncode


class TestDrainAlongsideWait:
    async def test_wait_that_needs_the_drain_does_not_stall(
            self, tmp_path, monkeypatch, caplog):
        monkeypatch.setattr(rs.shutil, "which", lambda name: "rg")
        procs = []

        async def fake_exec(*args, **kw):
            proc = _PipeBoundRg(kw.get("limit", 2 ** 16))
            procs.append(proc)
            return proc

        monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
        mgr = RepoSearchManager(RepoCacheManager(cache_dir=str(tmp_path / "c")))
        task = asyncio.create_task(mgr._search_checkout(tmp_path, OWNER, NAME, "q", "*", 1, 0))
        proc = await _started(procs)
        proc.stdout.feed_data(_rg_line("match", "a.py", 1, "q1"))
        proc.stdout.feed_data(_rg_line("match", "a.py", 2, "q2"))
        loop = asyncio.get_running_loop()
        started = loop.time()
        with caplog.at_level(logging.WARNING, logger="app.repo_search"):
            # Draining only after the wait would block for the full 5 s.
            out = await asyncio.wait_for(task, 2)
        assert loop.time() - started < 2
        assert [r.line_content for r in out.results] == ["q1"] and out.truncated
        assert proc.returncode == -9 and proc.stdout.at_eof()
        assert not any("did not exit" in r.getMessage() for r in caplog.records)
