"""PR #132 review round 34: app/repo_search.py and the search_repository
formatter in app/tools.py.

Covers:
- unclosed character classes ('[ab.py') are refused by the shared
  file-pattern validator; '[ab].py', '[]].py' and '[!]].py' stay valid
- an unfiltered API page that did not hold every matching file is partial,
  whatever the snippet cap decides; a page holding them all is complete
- the "Results truncated to N snippets" message appears only when the cap
  dropped a result (SearchResponse.capped), never for pagination alone
- only text_matches with property "content" become source snippets
"""
from __future__ import annotations

from unittest.mock import MagicMock

import pytest

import app.repo_search as rs
from app.repo_search import RepoSearchManager, SearchResponse, validate_file_pattern
from tests.test_repo_search_round29 import _api_session
from tests.test_repo_search_round33 import _format, _hit, _resp

OWNER, NAME = "octo", "demo"


def _file(path, n_fragments=1, prop="content", repo_id=5):
    return {"path": path, "repository": {"id": repo_id, "full_name": f"{OWNER}/{NAME}"},
            "text_matches": [{"fragment": f"x\nneedle {n} in {path}\ny", "property": prop}
                             for n in range(n_fragments)]}


async def _api(monkeypatch, items, pattern="*", max_results=5, **kw):
    import aiohttp
    monkeypatch.setattr(aiohttp, "ClientSession", _api_session(items, **kw))
    mgr = RepoSearchManager(MagicMock(), github_token="tok")
    return await mgr._search_via_github_api(OWNER, NAME, "needle", pattern, max_results, 0)


# ------------------------------------------- 4851447928: unclosed classes


class TestUnclosedClasses:
    @pytest.mark.parametrize("pattern", [
        "[ab.py", "src/[ab.py", "[!].py", "[].py", "a/[b/c.py", "x[",
    ])
    def test_unclosed_class_is_refused(self, pattern):
        with pytest.raises(ValueError, match="must close"):
            validate_file_pattern(pattern)

    @pytest.mark.parametrize("pattern", [
        "[ab].py", "[]].py", "[!]].py", "src/[a-c]*.py", "]x.py", "[[].py",
    ])
    def test_closed_class_stays_valid(self, pattern):
        validate_file_pattern(pattern)

    @pytest.mark.parametrize("pattern,name,expected", [
        ("[]].py", "].py", True),
        ("[!]].py", "].py", False),
        ("[!]].py", "a.py", True),
        ("[ab].py", "b.py", True),
    ])
    def test_matcher_agrees_with_validator(self, pattern, name, expected):
        validate_file_pattern(pattern)
        assert rs._glob_matches(name, pattern) is expected

    @pytest.mark.parametrize("pattern", ["[ab.py", "[!].py"])
    def test_matcher_and_validator_scan_alike(self, pattern):
        # The matcher would read the unclosed '[' as a literal character: the
        # validator refuses exactly those patterns.
        assert rs._has_unclosed_class(pattern)
        assert any(t == "[" for t in rs._glob_tokens(pattern))


# ----------------------------------------- 4851447930: unread API pages


class TestUnfilteredPagePartial:
    async def test_unread_page_beyond_30_is_partial(self, monkeypatch):
        items = [_file(f"f{n}.py") for n in range(30)]
        out = await _api(monkeypatch, items, max_results=40, total=35)
        assert len(out.results) == 30
        assert out.truncated
        assert not out.capped  # pagination, not the cap

    async def test_page_sized_by_the_cap_is_capped(self, monkeypatch):
        items = [_file(f"f{n}.py") for n in range(5)]
        out = await _api(monkeypatch, items, max_results=5, total=7)
        assert out.truncated and out.capped

    async def test_page_holding_every_file_is_complete(self, monkeypatch):
        items = [_file(f"f{n}.py") for n in range(3)]
        out = await _api(monkeypatch, items, max_results=5)
        assert not out.truncated and not out.capped

    async def test_complete_page_with_omitted_snippet_is_capped(self, monkeypatch):
        out = await _api(monkeypatch, [_file("a.py", 3)], max_results=2)
        assert len(out.results) == 2
        assert out.truncated and out.capped

    async def test_incomplete_results_are_partial(self, monkeypatch):
        out = await _api(monkeypatch, [_file("a.py")], max_results=5, incomplete=True)
        assert out.truncated and not out.capped
        assert rs.API_INCOMPLETE_NOTE in out.notes


# ------------------------------------- 4851447933: cap message vs pagination


class TestCapMessage:
    async def test_filtered_first_page_with_every_snippet_is_not_the_cap(self, monkeypatch):
        # Five matching files on a first page GitHub says is incomplete, each
        # with one snippet, at max_results 5: nothing was cut by the cap.
        items = [_file(f"src/f{n}.py") for n in range(5)]
        resp = await _api(monkeypatch, items, pattern="src/*.py", max_results=5, total=500)
        assert resp.truncated and not resp.capped and len(resp.results) == 5
        out = await _format(monkeypatch, resp, max_results=5)
        assert "truncated to" not in out
        assert "Only part of the results could be shown" in out

    async def test_cap_message_when_a_snippet_was_dropped(self, monkeypatch):
        out = await _format(monkeypatch, _resp(
            "github_api", [_hit(n=i) for i in range(1, 6)], 2, truncated=True, capped=True))
        assert "Results truncated to 5 snippets" in out

    async def test_pagination_only_at_the_cap_count_is_partial(self, monkeypatch):
        out = await _format(monkeypatch, _resp(
            "github_api", [_hit(n=i) for i in range(1, 6)], 40, truncated=True))
        assert "truncated to" not in out
        assert "Only part of the results could be shown" in out

    async def test_local_cap_message_is_unchanged(self, monkeypatch):
        out = await _format(monkeypatch, _resp("local_ripgrep", [_hit()] * 5, 5,
                                               truncated=True, capped=True))
        assert "Results truncated to 5 results" in out

    def test_capped_defaults_false(self):
        resp = SearchResponse(query="q", repo_owner=OWNER, repo_name=NAME, results=[],
                              total_count=0, search_method="github_api")
        assert resp.capped is False


# ------------------------------------------- 4851447939: path text matches


class TestPathMatches:
    async def test_path_match_is_not_a_snippet(self, monkeypatch):
        item = {"path": "src/needle.py", "repository": {"id": 5, "full_name": f"{OWNER}/{NAME}"}, "text_matches": [
            {"fragment": "src/needle.py", "property": "path"},
            {"fragment": "x\nfound needle\ny", "property": "content"},
        ]}
        out = await _api(monkeypatch, [item], max_results=1)
        assert [r.line_content for r in out.results] == ["found needle"]
        assert not out.capped and not out.truncated

    async def test_path_only_file_still_counts(self, monkeypatch):
        out = await _api(monkeypatch, [_file("src/needle.py", prop="path")], max_results=5)
        assert out.results == []
        assert out.total_count == 1
        text = await _format(monkeypatch, out, max_results=5)
        assert "GitHub reported 1 matching file(s)" in text

    async def test_missing_property_is_not_a_snippet(self, monkeypatch):
        item = {"path": "a.py", "repository": {"id": 5, "full_name": f"{OWNER}/{NAME}"},
                "text_matches": [{"fragment": "needle"}]}
        out = await _api(monkeypatch, [item])
        assert out.results == []


def test_cache_round_trip_keeps_capped(tmp_path):
    """A cached API result keeps the snippet-cap flag (#132 review)."""
    from app.repo_cache import RepoCacheManager
    from app.repo_search import SearchResponse

    cache = RepoCacheManager(cache_dir=str(tmp_path))
    for capped in (True, False):
        response = SearchResponse(
            query="needle", repo_owner="o", repo_name="r", results=[], total_count=40,
            search_method="github_api",
            truncated=True, capped=capped,
        )
        back = cache._deserialize_search_response(cache._serialize_search_response(response))
        assert back.capped is capped and back.truncated is True
