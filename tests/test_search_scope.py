"""User search text stays scoped to the bot's own repository.

Covers:
- literal_search_terms quotes scope qualifiers (repo:, org:, user:, ...) and
  keeps the narrowing code-search qualifiers the caller allows
- the code search sends a query whose only repo: qualifier is the bot's, and
  refuses a result from another repository even without a recorded id
- the issue search quotes every qualifier and drops other repositories' issues
"""
from __future__ import annotations

import re
from unittest.mock import MagicMock

import pytest

from app.github_issues import (
    NARROWING_CODE_QUALIFIERS,
    GitHubIssueClient,
    literal_search_terms,
)
from app.repo_search import RepoSearchManager, RepositoryIdentityError

OWNER, NAME = "octo", "demo"


def _unquoted_qualifiers(q: str) -> list[str]:
    """The qualifier keys GitHub would read in ``q`` (words outside quotes)."""
    outside = re.sub(r'"[^"]*"', " ", q)
    return [m.group(1).lower() for m in re.finditer(r"(?:^|[\s()])-?([A-Za-z_]+):", outside)]


class TestLiteralSearchTerms:
    @pytest.mark.parametrize("query", [
        "needle repo:other/secret",
        "needle org:someorg",
        "needle user:someone",
        "needle -repo:x/y",
        'needle "x repo:other/secret"',
        'needle " repo:other/secret "',
        'needle "repo:other/secret',
        # council review: smuggled behind an allowed qualifier, a quote
        # escaped by a backslash, and operators that join or negate scope
        "needle path:x)OR(repo:other/secret",
        "needle in:file(repo:other/secret)",
        "needle repo:other/secret\\",
        'needle path:"a" repo:"other/secret"',
    ])
    def test_scope_qualifiers_become_literal(self, query):
        out = literal_search_terms(query, NARROWING_CODE_QUALIFIERS)
        assert not {"repo", "org", "user"} & set(_unquoted_qualifiers(out))
        assert "needle" in out

    @pytest.mark.parametrize("query", [
        "needle NOT", "needle OR", "needle AND", "a ( b",
        # second council pass: a quote or backslash that splits one token
        "needle\\NOT", "hello\\NOT\\world", 'needle"OR"', 'a\\OR\\b', 'x"(repo:o/s"',
    ])
    def test_operators_and_groups_become_literal(self, query):
        out = literal_search_terms(query, NARROWING_CODE_QUALIFIERS)
        outside = re.sub(r'"[^"]*"', " ", out)
        assert not re.search(r"\b(AND|OR|NOT)\b|[()]", outside)

    def test_no_backslash_reaches_the_query(self):
        out = literal_search_terms('repo:x\\ "a\\" b\\', NARROWING_CODE_QUALIFIERS)
        assert "\\" not in out and out.count('"') % 2 == 0

    def test_phrases_and_quoted_values_are_kept(self):
        out = literal_search_terms('"exact phrase" path:"my dir" fork:true',
                                   NARROWING_CODE_QUALIFIERS)
        assert out == '"exact phrase" path:"my dir" fork:true'

    def test_narrowing_qualifiers_are_kept(self):
        out = literal_search_terms("needle in:file language:python -path:tests",
                                   NARROWING_CODE_QUALIFIERS)
        assert out == "needle in:file language:python -path:tests"

    def test_nothing_is_allowed_by_default(self):
        assert literal_search_terms("needle label:bug") == 'needle "label:bug"'

    def test_plain_text_is_unchanged(self):
        assert literal_search_terms("  find   this  ") == "find this"

    def test_colon_inside_code_is_literal(self):
        out = literal_search_terms("std::vector", NARROWING_CODE_QUALIFIERS)
        assert out == '"std::vector"'


def _session(items, seen):
    class _Resp:
        status = 200
        headers: dict = {}

        async def json(self):
            return {"total_count": len(items), "incomplete_results": False, "items": items}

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
            seen.append(kwargs.get("params"))
            return _Resp()

    return _Session


def _code_item(path, full_name=f"{OWNER}/{NAME}"):
    return {"path": path, "repository": {"id": 5, "full_name": full_name},
            "text_matches": [{"fragment": f"needle in {path}", "property": "content"}]}


class TestCodeSearchScope:
    async def test_only_the_bots_repo_qualifier_is_sent(self, monkeypatch):
        import aiohttp
        seen = []
        monkeypatch.setattr(aiohttp, "ClientSession", _session([_code_item("a.py")], seen))
        mgr = RepoSearchManager(MagicMock(), github_token="tok")
        await mgr._search_via_github_api(OWNER, NAME, "needle repo:other/secret org:x", "*", 5, 0)
        q = seen[0]["q"]
        assert _unquoted_qualifiers(q).count("repo") == 1
        assert "org" not in _unquoted_qualifiers(q)
        assert q.endswith(f"repo:{OWNER}/{NAME}")

    async def test_foreign_result_is_refused_without_a_recorded_id(self, monkeypatch):
        import aiohttp
        items = [_code_item("a.py"), _code_item("b.py", full_name="other/secret")]
        monkeypatch.setattr(aiohttp, "ClientSession", _session(items, []))
        mgr = RepoSearchManager(MagicMock(), github_token="tok")
        with pytest.raises(RepositoryIdentityError):
            await mgr._search_via_github_api(OWNER, NAME, "needle", "*", 5, 0)

    async def test_own_results_pass_case_insensitively(self, monkeypatch):
        import aiohttp
        monkeypatch.setattr(aiohttp, "ClientSession",
                            _session([_code_item("a.py", full_name="Octo/Demo")], []))
        mgr = RepoSearchManager(MagicMock(), github_token="tok")
        out = await mgr._search_via_github_api(OWNER, NAME, "needle", "*", 5, 0)
        assert [r.file_path for r in out.results] == ["a.py"]


def _issue(number, repo):
    return {"number": number, "title": f"issue {number}", "state": "open",
            "html_url": f"https://github.com/{repo}/issues/{number}",
            "repository_url": f"https://api.github.com/repos/{repo}",
            "user": {"login": "u"}, "created_at": "2026-01-01T00:00:00Z", "labels": []}


class TestIssueSearchScope:
    async def test_query_qualifiers_are_quoted(self, monkeypatch):
        import aiohttp
        seen = []
        monkeypatch.setattr(aiohttp, "ClientSession", _session([], seen))
        client = GitHubIssueClient(repo=f"{OWNER}/{NAME}", token="tok")
        await client.search_issues("crash repo:other/secret", state="all")
        q = seen[0]["q"]
        assert _unquoted_qualifiers(q).count("repo") == 1
        assert f"repo:{OWNER}/{NAME}" in q

    async def test_other_repositories_issues_are_dropped(self, monkeypatch):
        import aiohttp
        items = [_issue(1, f"{OWNER}/{NAME}"), _issue(2, "other/secret")]
        monkeypatch.setattr(aiohttp, "ClientSession", _session(items, []))
        client = GitHubIssueClient(repo=f"{OWNER}/{NAME}", token="tok")
        results = await client.search_issues("crash", state="all")
        assert [r["number"] for r in results] == [1]


class TestSearchCacheKeyVersion:
    """A search cached by the code before this fix could hold another
    repository's snippets (a ``repo:`` in the query, no identity check), and
    the cache is checked before the identity check runs. The key carries a
    version, so no entry written under the old key shape is read back."""

    @staticmethod
    def _pre_fix_key(owner, name, query, backend="api"):
        import hashlib
        import json

        from app.repo_cache import search_cache_prefix

        parts = json.dumps(
            [f"{owner}/{name}", "code", "*", 5, 3, query, False, None]
            + [{"backend": backend}],
            ensure_ascii=False,
        )
        return search_cache_prefix(owner, name) + hashlib.sha256(
            parts.encode("utf-8", errors="surrogatepass")).hexdigest()

    def test_pre_fix_entries_are_never_matched(self):
        mgr = RepoSearchManager(MagicMock())
        query = "needle repo:other/private"
        key = mgr._get_search_cache_key(
            OWNER, NAME, query, "*", "code", 5, 3, backend="api")
        assert key != self._pre_fix_key(OWNER, NAME, query)

    def test_version_stays_inside_the_hash(self):
        from app.repo_cache import search_cache_prefix

        key = RepoSearchManager(MagicMock())._get_search_cache_key(
            OWNER, NAME, "q", "*", "code", 5, 3, backend="api")
        assert re.fullmatch(
            re.escape(search_cache_prefix(OWNER, NAME)) + r"[0-9a-f]{64}", key)


class TestSnippetFallbackUsesLiteralTerms:
    """A fragment without match metadata is placed by the terms GitHub was
    asked for: an operator word the user typed is a literal term there
    (#144 review)."""

    @staticmethod
    def _item():
        return {"path": "a.py", "repository": {"id": 5, "full_name": f"{OWNER}/{NAME}"},
                "text_matches": [{"fragment": "x = 1\nif a NOT b:\ny = 2",
                                  "property": "content"}]}

    async def test_quoted_phrase_keeps_its_operator_word(self, monkeypatch):
        # "foo NOT bar" is one phrase to GitHub: the line holding the whole
        # phrase is the match, not an earlier line holding only foo.
        import aiohttp
        item = {"path": "a.py", "repository": {"id": 5, "full_name": f"{OWNER}/{NAME}"},
                "text_matches": [{"fragment": "foo = 1\nx = foo NOT bar\ny = 2",
                                  "property": "content"}]}
        monkeypatch.setattr(aiohttp, "ClientSession", _session([item], []))
        mgr = RepoSearchManager(MagicMock(), github_token="tok")
        out = await mgr._search_via_github_api(OWNER, NAME, '"foo NOT bar"', "*", 5, 0)
        assert [(r.line_number, r.line_content) for r in out.results] == [
            (2, "x = foo NOT bar")]

    async def test_punctuation_github_ignores_still_finds_the_line(self, monkeypatch):
        # needle() is sent as the literal "needle()"; GitHub ignores the
        # parentheses, so a fragment holding needle(value) is a real match
        # and must keep its snippet (#144 review).
        import aiohttp
        item = {"path": "a.py", "repository": {"id": 5, "full_name": f"{OWNER}/{NAME}"},
                "text_matches": [{"fragment": "import os\ndef needle(value):\n    pass",
                                  "property": "content"}]}
        monkeypatch.setattr(aiohttp, "ClientSession", _session([item], []))
        mgr = RepoSearchManager(MagicMock(), github_token="tok")
        out = await mgr._search_via_github_api(OWNER, NAME, "needle()", "*", 5, 0)
        assert [(r.line_number, r.line_content) for r in out.results] == [
            (2, "def needle(value):")]

    @pytest.mark.parametrize("query", ["NOT", '"NOT"'])
    async def test_operator_word_finds_its_snippet(self, monkeypatch, query):
        import aiohttp
        monkeypatch.setattr(aiohttp, "ClientSession", _session([self._item()], []))
        mgr = RepoSearchManager(MagicMock(), github_token="tok")
        out = await mgr._search_via_github_api(OWNER, NAME, query, "*", 5, 0)
        assert [(r.line_number, r.line_content) for r in out.results] == [(2, "if a NOT b:")]
