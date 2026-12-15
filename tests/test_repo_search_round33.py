"""PR #132 review round 33: app/repo_search.py and the search_repository
formatter in app/tools.py.

Covers:
- descending character ranges ('[z-a]') are refused by the shared
  file-pattern validator, ascending ones stay valid
- ripgrep's base64 ``bytes`` paths and lines are decoded, kept apart by
  identity, and noted when they could not be displayed
- before-context only holds lines inside the match's own window
- the API converter picks the snippet line from GitHub's match metadata
  (or the query without qualifiers), not from the raw request text
- skipped ripgrep output makes the count a lower bound, never an exact zero
- API counts are labelled as matching files; the snippets shown are counted;
  an incomplete page is told apart from the snippet cap
"""

from __future__ import annotations

import asyncio
import base64
import json
from unittest.mock import AsyncMock, MagicMock

import pytest

import app.repo_search as rs
from app.repo_cache import RepoCacheManager
from app.repo_search import RepoSearchManager, SearchResponse, SearchResult, validate_file_pattern

from tests.test_repo_search_round29 import _FakeRg, _api_session, _rg_event, _started

OWNER, NAME = "octo", "demo"


# --------------------------------------------------- 4850453865: glob ranges


class TestDescendingRanges:
    @pytest.mark.parametrize("pattern", [
        "src/[z-a].py", "[9-0]*", "src/[!z-a]/x.py", "a/b/[ab-a]c",
    ])
    def test_descending_range_is_refused(self, pattern):
        with pytest.raises(ValueError, match="must ascend"):
            validate_file_pattern(pattern)

    @pytest.mark.parametrize("pattern", [
        "src/[a-z].py", "[0-9]*", "[A-Z]*.md", "[!a-c].py", "[a-]x", "[a-a].py",
        # Ascending as written: ranges keep their original endpoints, as in
        # ripgrep (#132 review, round 38).
        "[Z-a].py",
    ])
    def test_ascending_range_is_valid(self, pattern):
        validate_file_pattern(pattern)

    async def test_search_refuses_before_any_backend(self):
        mgr = RepoSearchManager(MagicMock(), github_token="tok")
        mgr._search_via_github_api = AsyncMock(side_effect=AssertionError("must not search"))
        mgr._search_via_ripgrep = AsyncMock(side_effect=AssertionError("must not search"))
        with pytest.raises(ValueError, match="must ascend"):
            await mgr.search_codebase(OWNER, NAME, "q", file_pattern="src/[z-a].py",
                                      use_cache=False)


# ----------------------------------------------- 4850453885: base64 bytes


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def _rg_raw(kind, path, number, line):
    """An rg --json line; ``path``/``line`` as str (text) or bytes (base64)."""
    def field(value):
        return {"bytes": _b64(value)} if isinstance(value, bytes) else {"text": value}
    return json.dumps({"type": kind, "data": {
        "path": field(path), "line_number": number, "lines": field(line)}})


class TestRipgrepBytes:
    def test_bytes_path_and_line_are_decoded(self):
        parser = rs._RipgrepJsonParser(5, 0)
        parser.feed(_rg_raw("match", b"caf\xc3\xa9.py", 1, b"needle \xc3\xa9\n"))
        [r] = parser.results
        assert r.file_path == "café.py" and r.line_content == "needle é"
        assert parser.notes == []  # valid UTF-8 after all: nothing replaced

    def test_undecodable_bytes_are_replaced_and_noted(self):
        parser = rs._RipgrepJsonParser(5, 0)
        parser.feed(_rg_raw("match", b"bad\xff.py", 1, b"needle \xfe here\n"))
        parser.feed(_rg_raw("match", "ok.py", 1, "needle\n"))
        assert [r.file_path for r in parser.results] == ["bad�.py", "ok.py"]
        assert parser.results[0].line_content == "needle � here"
        assert parser.notes == [rs.RG_UNDECODABLE_NOTE]

    def test_paths_that_display_alike_stay_distinct(self):
        # Both names display as "�.py"; context of one is not the other's.
        parser = rs._RipgrepJsonParser(5, 1)
        parser.feed(_rg_raw("match", b"\xff.py", 1, "needle one\n"))
        parser.feed(_rg_raw("context", b"\xfe.py", 2, "other file\n"))
        parser.feed(_rg_raw("match", b"\xfe.py", 3, "needle two\n"))
        first, second = parser.results
        assert first.file_path == second.file_path == "�.py"
        assert first.context_after == []
        assert second.context_before == ["other file"]

    def test_text_field_still_wins(self):
        parser = rs._RipgrepJsonParser(5, 0)
        parser.feed(json.dumps({"type": "match", "data": {
            "path": {"text": "a.py"}, "line_number": 1, "lines": {"text": "needle\n"}}}))
        assert [(r.file_path, r.line_content) for r in parser.results] == [("a.py", "needle")]

    async def test_note_reaches_the_response(self, tmp_path, monkeypatch):
        monkeypatch.setattr(rs.shutil, "which", lambda name: "rg")
        procs = []

        async def fake_exec(*args, **kw):
            proc = _FakeRg(kw.get("limit", 2 ** 16))
            procs.append(proc)
            return proc

        monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
        mgr = RepoSearchManager(RepoCacheManager(cache_dir=str(tmp_path / "c")))
        task = asyncio.create_task(mgr._search_checkout(tmp_path, OWNER, NAME, "q", "*", 5, 0))
        proc = await _started(procs)
        proc.stdout.feed_data((_rg_raw("match", b"x\xff.py", 1, "q\n") + "\n").encode())
        proc.exit(0)
        out = await asyncio.wait_for(task, 5)
        assert out.notes == [rs.RG_UNDECODABLE_NOTE]
        assert out.results[0].file_path == "x�.py"


# ------------------------------------------- 4850453893: before-context window


class TestBeforeContextWindow:
    def test_stale_context_is_not_before_context_of_a_distant_match(self):
        parser = rs._RipgrepJsonParser(5, 1)
        parser.feed(_rg_raw("match", "a.py", 1, "needle 1\n"))
        parser.feed(_rg_raw("context", "a.py", 2, "after 1\n"))
        parser.feed(_rg_raw("match", "a.py", 5, "needle 5\n"))
        first, second = parser.results
        assert first.context_after == ["after 1"]
        assert second.context_before == []

    def test_only_lines_inside_the_window_are_kept(self):
        parser = rs._RipgrepJsonParser(5, 2)
        parser.feed(_rg_raw("match", "a.py", 1, "needle 1\n"))
        parser.feed(_rg_raw("context", "a.py", 2, "c2\n"))
        parser.feed(_rg_raw("context", "a.py", 3, "c3\n"))
        parser.feed(_rg_raw("match", "a.py", 5, "needle 5\n"))  # line 4 missing
        assert parser.results[1].context_before == ["c3"]

    def test_adjacent_context_and_matches_still_work(self):
        parser = rs._RipgrepJsonParser(5, 2)
        parser.feed(_rg_raw("context", "a.py", 1, "c1\n"))
        parser.feed(_rg_raw("match", "a.py", 2, "needle 2\n"))
        parser.feed(_rg_raw("match", "a.py", 3, "needle 3\n"))
        parser.feed(_rg_raw("context", "a.py", 4, "c4\n"))
        first, second = parser.results
        assert first.context_before == ["c1"]
        assert first.context_after == ["needle 3", "c4"]
        assert second.context_before == ["c1", "needle 2"]
        assert second.context_after == ["c4"]

    def test_file_boundary_still_clears_the_buffer(self):
        parser = rs._RipgrepJsonParser(5, 1)
        parser.feed(_rg_raw("context", "a.py", 1, "a1\n"))
        parser.feed(_rg_event("end", "a.py"))
        parser.feed(_rg_raw("match", "b.py", 2, "needle\n"))
        assert parser.results[0].context_before == []


# --------------------------------------------- 4850453904: API match metadata


def _tm(fragment, matches=None):
    entry = {"fragment": fragment, "property": "content"}
    if matches is not None:
        entry["matches"] = matches
    return entry


def _meta_item(path, text_matches, repo_id=5):
    return {"path": path, "repository": {"id": repo_id, "full_name": f"{OWNER}/{NAME}"}, "text_matches": text_matches}


class TestApiMatchMetadata:
    async def _run(self, monkeypatch, items, query, max_results=5, context=1, **kw):
        import aiohttp
        monkeypatch.setattr(aiohttp, "ClientSession", _api_session(items, **kw))
        mgr = RepoSearchManager(MagicMock(), github_token="tok")
        return await mgr._search_via_github_api(OWNER, NAME, query, "*", max_results, context)

    async def test_qualified_query_uses_the_match_indices(self, monkeypatch):
        fragment = "first\nsecond needle\nthird"
        start = fragment.index("needle")
        items = [_meta_item("docs/a.md", [_tm(fragment, [
            {"text": "needle", "indices": [start, start + 6]}])])]
        out = await self._run(monkeypatch, items, "needle in:file")
        [r] = out.results
        assert r.line_content == "second needle" and r.line_number == 2
        assert r.context_before == ["first"] and r.context_after == ["third"]

    async def test_match_text_is_used_when_indices_are_off(self, monkeypatch):
        items = [_meta_item("a.py", [_tm("x\ny NEEDLE z", [
            {"text": "needle", "indices": [0, 6]}])])]  # points at "x\ny NE"
        out = await self._run(monkeypatch, items, "needle in:file")
        assert [r.line_content for r in out.results] == ["y NEEDLE z"]

    async def test_without_metadata_qualifiers_are_stripped(self, monkeypatch):
        items = [_meta_item("a.py", [_tm("x\nfound needle here\ny")])]
        out = await self._run(monkeypatch, items, "needle in:file language:python")
        assert [r.line_content for r in out.results] == ["found needle here"]

    async def test_words_are_tried_when_the_phrase_is_absent(self, monkeypatch):
        items = [_meta_item("a.py", [_tm("x\nalpha only\ny")])]
        out = await self._run(monkeypatch, items, "alpha beta path:src")
        assert [r.line_content for r in out.results] == ["alpha only"]

    async def test_cap_applies_after_conversion(self, monkeypatch):
        frags = [_tm(f"l{n} needle", [{"text": "needle", "indices": [3, 9]}])
                 for n in range(3)]
        out = await self._run(monkeypatch, [_meta_item("a.py", frags)], "needle in:file", 2, 0)
        assert len(out.results) == 2 and out.truncated

    async def test_identity_check_still_runs_first(self, monkeypatch):
        import aiohttp
        items = [_meta_item("a.py", [_tm("needle", [{"text": "needle", "indices": [0, 6]}])],
                            repo_id=9)]
        monkeypatch.setattr(aiohttp, "ClientSession", _api_session(items))
        mgr = RepoSearchManager(MagicMock(), github_token="tok")
        with pytest.raises(rs.RepositoryIdentityError):
            await mgr._search_via_github_api(OWNER, NAME, "needle in:file", "*", 5, 0,
                                             expected_repo_id=5)

    def test_query_terms(self):
        assert rs._query_terms("needle in:file") == ["needle"]
        assert rs._query_terms('"foo bar" -path:x NOT baz') == ["foo bar baz", "foo bar",
                                                                 "baz", "foo", "bar"]
        # A quoted phrase is one term: its operator word stays (#144 review).
        assert rs._query_terms('"foo NOT bar"') == ["foo NOT bar", "foo", "NOT", "bar"]
        assert rs._query_terms('path:"src dir" needle') == ["needle"]
        assert rs._query_terms("in:file") == []
        # Not qualifiers: kept as text, then without the punctuation GitHub
        # ignores, as later fallbacks (#144 review).
        assert rs._query_terms("std::vector") == ["std::vector", "std vector",
                                                  "std", "vector"]
        assert rs._query_terms("http://x") == ["http://x", "http x", "http", "x"]
        assert rs._query_terms('"needle()"') == ["needle()", "needle"]


# ------------------------------------------------------------ formatter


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


def _resp(method, results, total, truncated=False, notes=(), capped=False):
    return SearchResponse(query="needle", repo_owner=OWNER, repo_name=NAME,
                          results=results, total_count=total, search_method=method,
                          truncated=truncated, capped=capped, notes=list(notes))


def _hit(path="a.py", n=1):
    return SearchResult(path, n, "needle", [], [])


async def _format(monkeypatch, response, max_results=5):
    tools_mod = _formatter_env(monkeypatch, response)
    return await tools_mod.search_repository(f"{OWNER}/{NAME}", "needle",
                                             max_results=max_results)


class TestFormatterSkippedOutput:
    async def test_skipped_output_is_not_an_exact_zero(self, monkeypatch):
        out = await _format(monkeypatch, _resp("local_ripgrep", [], 0,
                                               notes=[rs.RG_SKIPPED_NOTE]))
        assert "**Total matches:** at least 0" in out
        assert "**Total matches:** 0" not in out
        assert "No matches found." not in out
        assert "incomplete" in out

    async def test_skipped_output_with_matches_is_a_lower_bound(self, monkeypatch):
        out = await _format(monkeypatch, _resp("local_ripgrep", [_hit()], 1,
                                               notes=[rs.RG_SKIPPED_NOTE]))
        assert "**Total matches:** at least 1" in out

    async def test_clean_local_search_keeps_exact_zero(self, monkeypatch):
        out = await _format(monkeypatch, _resp("local_ripgrep", [], 0))
        assert "**Total matches:** 0" in out and "No matches found." in out
        assert "at least" not in out


class TestFormatterApiCounts:
    async def test_api_count_is_matching_files_and_snippets_are_counted(self, monkeypatch):
        out = await _format(monkeypatch, _resp(
            "github_api", [_hit("a.py", 1), _hit("a.py", 2)], 1))
        assert "**Matching files:** 1" in out
        assert "**Showing:** 2 snippets" in out
        assert "Total matches" not in out

    async def test_snippet_cap_says_truncated(self, monkeypatch):
        out = await _format(monkeypatch, _resp(
            "github_api", [_hit(n=i) for i in range(1, 3)], 7, truncated=True, capped=True),
            max_results=2)
        assert "Results truncated to 2 snippets" in out
        assert "**Showing:** 2 snippets" in out

    async def test_incomplete_page_is_not_the_snippet_cap(self, monkeypatch):
        out = await _format(monkeypatch, _resp(
            "github_api", [], 0, truncated=True, notes=[rs.API_FIRST_PAGE_NOTE]))
        assert "truncated to" not in out
        assert "Only part of the results could be shown" in out
        assert "**Matching files:** at least 0" in out
        assert "**Showing:** 0 snippets" in out

    async def test_fewer_snippets_than_the_cap_is_not_the_cap(self, monkeypatch):
        out = await _format(monkeypatch, _resp(
            "github_api", [_hit()], 40, truncated=True), max_results=5)
        assert "truncated to" not in out
        assert "Only part of the results could be shown" in out
        assert "**Matching files:** 40" in out and "**Showing:** 1 snippets" in out

    async def test_files_without_a_snippet_are_not_no_matches(self, monkeypatch):
        out = await _format(monkeypatch, _resp("github_api", [], 3))
        assert "No matches found." not in out
        assert "GitHub reported 3 matching file(s)" in out

    async def test_local_wording_is_unchanged(self, monkeypatch):
        # As the local backends emit it: an extra match sets both flags.
        out = await _format(monkeypatch, _resp("local_builtin", [_hit()] * 5, 5,
                                               truncated=True, capped=True))
        assert "**Total matches:** more than 5" in out
        assert "Results truncated to 5 results" in out
