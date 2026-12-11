"""PR #132 review round 37: app/repo_search.py and app/tools.py.

Covers:
- the glob matcher reads '?' and negated classes as one UTF-8 byte, as
  ripgrep does, so every backend selects the same files ('?.py' matches
  'a.py', not 'é.py')
- a short (incomplete) GitHub page is not put down to the snippet cap
- the checkout's branch is read from the full ref (refs/heads/...), not
  git's abbreviated name
- an anonymous name lookup answering 200 without a numeric id is
  inconclusive (retryable), not an identity mismatch
- the search cache key carries indexed_repo_id as its own field
- the repository overview lists the first 30 files, not the files among
  the first 30 tree entries
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any, Dict, List

import pytest

import app.repo_search as rs
import app.tools as tools_mod
from app.repo_cache import RepoCacheManager
from app.repo_search import RepoSearchManager, RepositoryIdentityError, _glob_matches
from tests.test_repo_round35_tools import NAME, OWNER, _patch_session, _Resp
from tests.test_repo_search_round34 import _api, _file

HEAD_SHA = "e" * 40
INDEXED_ID = 5
NAME_URL = f"https://api.github.com/repos/{OWNER}/{NAME}"
REF_URL = f"https://api.github.com/repositories/{INDEXED_ID}/git/ref/heads/main"


def _mgr(tmp_path):
    return RepoSearchManager(RepoCacheManager(cache_dir=str(tmp_path / "c")))


# --------------------------------------- 4855516772: '?' is one UTF-8 byte


class TestGlobByteUnits:
    def test_question_mark_matches_one_byte(self):
        assert _glob_matches("a.py", "?.py")
        assert not _glob_matches("é.py", "?.py")  # two bytes in UTF-8
        assert _glob_matches("é.py", "??.py")
        assert _glob_matches("src/é.py", "src/??.py")

    def test_negated_class_matches_one_byte(self):
        assert _glob_matches("b.py", "[!a].py")
        assert not _glob_matches("é.py", "[!a].py")

    def test_ascii_case_folding_is_kept(self):
        assert _glob_matches("SRC/A.PY", "src/?.py")
        assert _glob_matches("deep/x/B.py", "[a-c].py")

    def test_builtin_search_selects_by_bytes(self, tmp_path):
        for name in ("é.py", "a.py"):
            (tmp_path / name).write_text("needle\n", encoding="utf-8")
        results = RepoSearchManager._search_files_python(
            tmp_path, "needle", "?.py", 10, 0, None, [])
        assert sorted(r.file_path for r in results) == ["a.py"]

    @pytest.mark.skipif(shutil.which("rg") is None, reason="ripgrep is not installed")
    async def test_ripgrep_and_builtin_agree(self, tmp_path, monkeypatch):
        repo = tmp_path / "repo"
        repo.mkdir()
        for name in ("é.py", "a.py"):
            (repo / name).write_text("needle\n", encoding="utf-8")
        mgr = _mgr(tmp_path)
        found: Dict[str, List[str]] = {}
        for pattern in ("?.py", "??.py"):
            with_rg = await mgr._search_checkout(
                repo, OWNER, NAME, "needle", pattern, 10, 0)
            assert with_rg.search_method == "local_ripgrep"
            found[pattern] = sorted(Path(r.file_path).name for r in with_rg.results)
        with monkeypatch.context() as m:
            m.setattr(rs.shutil, "which", lambda name: None)
            for pattern in ("?.py", "??.py"):
                builtin = await mgr._search_checkout(
                    repo, OWNER, NAME, "needle", pattern, 10, 0)
                assert builtin.search_method == "local_builtin"
                assert sorted(Path(r.file_path).name for r in builtin.results) \
                    == found[pattern]
        assert found == {"?.py": ["a.py"], "??.py": ["é.py"]}


# ------------------------------------ 4855516785: short page is not capped


class TestShortPageNotCapped:
    async def test_incomplete_short_page_is_partial_not_capped(self, monkeypatch):
        # Two of seven files, five snippets at max_results 5: nothing was
        # dropped, and the page was not filled, so the cap read nothing less.
        items = [_file("a.py", 3), _file("b.py", 2)]
        out = await _api(monkeypatch, items, max_results=5, total=7, incomplete=True)
        assert len(out.results) == 5
        assert out.truncated and not out.capped

    async def test_filled_page_is_still_capped(self, monkeypatch):
        items = [_file(f"f{n}.py") for n in range(5)]
        out = await _api(monkeypatch, items, max_results=5, total=7)
        assert out.truncated and out.capped

    async def test_dropped_snippet_is_still_capped(self, monkeypatch):
        out = await _api(monkeypatch, [_file("a.py", 3)], max_results=2,
                         total=7, incomplete=True)
        assert len(out.results) == 2
        assert out.truncated and out.capped


# ----------------------------------- 4855516794: full branch ref is read


def _git(ref_output: str, calls: List[List[str]]):
    async def run_git(args, timeout=None, anonymous=False, **kw):
        calls.append(list(args))
        if "rev-parse" in args:
            return 0, HEAD_SHA + "\n", ""
        if "symbolic-ref" in args:
            return 0, ref_output, ""
        return 0, "", ""
    return run_git


class TestFullBranchRef:
    async def test_full_ref_is_read_and_prefix_stripped(self, tmp_path, monkeypatch):
        import app.repo_knowledge as rk
        git: List[List[str]] = []
        monkeypatch.setattr(rk, "_run_git", _git("refs/heads/main\n", git))
        calls = _patch_session(monkeypatch, {REF_URL: _Resp(200, {"object": {"sha": HEAD_SHA}})})
        await _mgr(tmp_path)._check_clone_branch_head(tmp_path, OWNER, NAME, INDEXED_ID)
        assert calls == [REF_URL]
        ref_cmd = next(c for c in git if "symbolic-ref" in c)
        assert "--short" not in ref_cmd

    async def test_abbreviated_name_is_not_used_as_a_branch(self, tmp_path, monkeypatch):
        # Old --short output when a tag shares the branch's name: never
        # turned into a request for heads/heads/main.
        import app.repo_knowledge as rk
        monkeypatch.setattr(rk, "_run_git", _git("heads/main\n", []))
        calls = _patch_session(monkeypatch, {})
        with pytest.raises(RuntimeError) as exc:
            await _mgr(tmp_path)._check_clone_branch_head(tmp_path, OWNER, NAME, INDEXED_ID)
        assert not isinstance(exc.value, RepositoryIdentityError)
        assert calls == []

    async def test_slashed_branch_keeps_its_full_name(self, tmp_path, monkeypatch):
        import app.repo_knowledge as rk
        monkeypatch.setattr(rk, "_run_git", _git("refs/heads/release/v1\n", []))
        url = f"https://api.github.com/repositories/{INDEXED_ID}/git/ref/heads/release/v1"
        calls = _patch_session(monkeypatch, {url: _Resp(200, {"object": {"sha": HEAD_SHA}})})
        await _mgr(tmp_path)._check_clone_branch_head(tmp_path, OWNER, NAME, INDEXED_ID)
        assert calls == [url]


# ------------------------- 4855516814: a 200 without an id is inconclusive


class TestPublicIdentityNeedsAnId:
    @pytest.mark.parametrize("body", [{}, {"id": None}, {"id": "5"}, {"id": True}, [1]])
    async def test_missing_or_invalid_id_is_retryable(self, tmp_path, monkeypatch, body):
        _patch_session(monkeypatch, {NAME_URL: _Resp(200, body)})
        with pytest.raises(RuntimeError) as exc:
            await _mgr(tmp_path)._check_public_identity(OWNER, NAME, INDEXED_ID)
        assert not isinstance(exc.value, RepositoryIdentityError)

    async def test_bool_id_never_matches_id_one(self, tmp_path, monkeypatch):
        _patch_session(monkeypatch, {NAME_URL: _Resp(200, {"id": True})})
        with pytest.raises(RuntimeError) as exc:
            await _mgr(tmp_path)._check_public_identity(OWNER, NAME, 1)
        assert not isinstance(exc.value, RepositoryIdentityError)

    async def test_other_id_is_still_a_mismatch(self, tmp_path, monkeypatch):
        _patch_session(monkeypatch, {NAME_URL: _Resp(200, {"id": 6})})
        with pytest.raises(RepositoryIdentityError):
            await _mgr(tmp_path)._check_public_identity(OWNER, NAME, INDEXED_ID)

    async def test_same_id_passes(self, tmp_path, monkeypatch):
        _patch_session(monkeypatch, {NAME_URL: _Resp(200, {"id": INDEXED_ID})})
        await _mgr(tmp_path)._check_public_identity(OWNER, NAME, INDEXED_ID)


# ------------------------- 4855516823: indexed_repo_id in the cache key


class TestCacheKeyIndexedId:
    def _key(self, tmp_path, **kw):
        return _mgr(tmp_path)._get_search_cache_key(
            OWNER, NAME, "q", "*", "auto", require_public=True, **kw)

    def test_different_ids_miss(self, tmp_path):
        assert (self._key(tmp_path, indexed_repo_id=5)
                != self._key(tmp_path, indexed_repo_id=6))

    def test_same_id_hits(self, tmp_path):
        assert (self._key(tmp_path, indexed_repo_id=5)
                == self._key(tmp_path, indexed_repo_id=5))

    def test_id_is_its_own_field(self, tmp_path):
        assert (self._key(tmp_path, indexed_repo_id=5)
                != self._key(tmp_path, cache_binding="5"))
        assert self._key(tmp_path, indexed_repo_id=5) != self._key(tmp_path)

    def test_binding_behaviour_is_unchanged(self, tmp_path):
        assert (self._key(tmp_path, cache_binding="g1")
                != self._key(tmp_path, cache_binding="g2"))
        assert (self._key(tmp_path, cache_binding="g1", indexed_repo_id=5)
                != self._key(tmp_path, cache_binding="g1", indexed_repo_id=6))

    async def test_manager_does_not_serve_another_ids_results(self, tmp_path, monkeypatch):
        mgr = _mgr(tmp_path)
        seen: List[Any] = []

        async def ripgrep(self, owner, name, query, pattern, max_results, ctx,
                          indexed_repo_id=None):
            seen.append(indexed_repo_id)
            return rs.SearchResponse(query=query, repo_owner=owner, repo_name=name,
                                     results=[], total_count=0,
                                     search_method="local_builtin")

        monkeypatch.setattr(RepoSearchManager, "_search_via_ripgrep", ripgrep)
        # No ripgrep, as the stub's built-in results say: a result is cached
        # under the engine that produced it (round 51 review)
        monkeypatch.setattr(rs.shutil, "which", lambda name: None)
        monkeypatch.delenv("GITHUB_TOKEN", raising=False)
        monkeypatch.setattr(mgr, "github_token", None, raising=False)
        monkeypatch.setattr("app.github_issues.resolve_github_token", lambda repo: None)
        for repo_id in (5, 6, 5):
            await mgr.search_codebase(
                repo_owner=OWNER, repo_name=NAME, query="q", require_public=True,
                indexed_repo_id=repo_id)
        # 5 and 6 each searched; the second 5 is served from the cache, so
        # the test checks reuse for one id as well as isolation between ids.
        assert seen == [5, 6]


# --------------------------- 4855516841: 30 files, not 30 tree entries


class _TreeResp:
    def __init__(self, status: int, body: Any):
        self.status = status
        self._body = body

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def json(self):
        return self._body


class _TreeSession:
    def __init__(self, tree: List[Dict[str, str]]):
        self._tree = tree

    def get(self, url, headers=None, **kwargs):
        if url.endswith("/readme"):
            return _TreeResp(404, None)
        return _TreeResp(200, {"tree": self._tree})


class TestOverviewTreeLimit:
    async def test_directories_do_not_use_up_the_file_slots(self):
        tree = [{"type": "tree", "path": f"d{n}"} for n in range(35)]
        tree += [{"type": "blob", "path": f"f{n}.py"} for n in range(40)]
        readme, files, complete = await tools_mod._fetch_readme_and_tree(
            _TreeSession(tree), "https://api.github.com/repositories/5", {})
        assert readme == "" and complete is True  # a missing README is complete
        assert files == [f"f{n}.py" for n in range(30)]

    async def test_fewer_files_are_all_listed(self):
        tree = [{"type": "blob", "path": "a.py"}, {"type": "tree", "path": "src"},
                {"type": "blob", "path": "src/b.py"}]
        _, files, _ = await tools_mod._fetch_readme_and_tree(
            _TreeSession(tree), "https://api.github.com/repositories/5", {})
        assert files == ["a.py", "src/b.py"]
