"""PR #132 review round 36: app/repo_search.py and app/tools.py.

Covers:
- a file_pattern ending in '/' is refused (ripgrep and the built-in matcher
  read it differently)
- the built-in search notes a file skipped for size, and the count it
  reports is then a lower bound
- a new search clone is admitted only when its HEAD commit is a commit of
  the indexed repository id
- a restricted repository's identity mismatch points the moderator at a
  rebuild
"""

from __future__ import annotations

from pathlib import Path
from typing import List

import pytest

import app.repo_search as rs
import app.tools as tools_mod
from app.repo_cache import RepoCacheManager
from app.repo_search import (
    BUILTIN_SKIPPED_NOTE, LOWER_BOUND_NOTES, RepoSearchManager,
    RepositoryIdentityError, SearchResponse, validate_file_pattern,
)
from app.tools import ToolExecutionError
from tests.test_repo_round35_tools import (
    NAME, OWNER, _authorize_as, _patch_session, _Resp, _row,
)

HEAD_SHA = "d" * 40
INDEXED_ID = 5
COMMIT_URL = f"https://api.github.com/repositories/{INDEXED_ID}/commits/{HEAD_SHA}"
NAME_URL = f"https://api.github.com/repos/{OWNER}/{NAME}"
REF_URL = f"https://api.github.com/repositories/{INDEXED_ID}/git/ref/heads/main"


# ------------------------------------------- 4853749677: trailing '/' globs


class TestTrailingSlashGlob:
    @pytest.mark.parametrize("pattern", ["src/**/", "src/", "src//", "a/b/"])
    def test_trailing_slash_is_refused_with_a_hint(self, pattern):
        with pytest.raises(ValueError, match=r"trailing '/'") as exc:
            validate_file_pattern(pattern)
        assert "src/**" in str(exc.value)

    def test_hint_names_the_folder(self):
        with pytest.raises(ValueError, match=r"'a/b/\*\*'"):
            validate_file_pattern("a/b/")
        with pytest.raises(ValueError, match=r"'src/\*\*'"):
            validate_file_pattern("src/**/")

    @pytest.mark.parametrize("pattern", ["src/**/*.ts", "src/**", "*.py", "*"])
    def test_file_globs_stay_valid(self, pattern):
        validate_file_pattern(pattern)

    async def test_search_tool_refuses_it(self, monkeypatch):
        _authorize_as(monkeypatch, _row(meta={"id": INDEXED_ID}))
        with pytest.raises(ToolExecutionError, match="trailing"):
            await tools_mod.search_repository(f"{OWNER}/{NAME}", "q", file_pattern="src/**/")


# ------------------------------- 4853749688: built-in search size-skip note


class TestBuiltinSizeSkipNote:
    def test_skipped_large_file_adds_a_lower_bound_note(self, tmp_path, monkeypatch):
        monkeypatch.setattr(rs, "_PY_SEARCH_MAX_FILE_BYTES", 100)
        (tmp_path / "big.txt").write_text("needle\n" + "x" * 200)
        (tmp_path / "small.txt").write_text("nothing here\n")
        notes: List[str] = []
        results = RepoSearchManager._search_files_python(
            tmp_path, "needle", "*", 5, 0, None, notes)
        assert results == []
        assert notes == [BUILTIN_SKIPPED_NOTE]
        assert BUILTIN_SKIPPED_NOTE in LOWER_BOUND_NOTES

    def test_note_is_added_once(self, tmp_path, monkeypatch):
        monkeypatch.setattr(rs, "_PY_SEARCH_MAX_FILE_BYTES", 10)
        for i in range(3):
            (tmp_path / f"big{i}.txt").write_text("y" * 50)
        notes: List[str] = []
        RepoSearchManager._search_files_python(tmp_path, "needle", "*", 5, 0, None, notes)
        assert notes == [BUILTIN_SKIPPED_NOTE]

    def test_search_without_skips_has_no_note(self, tmp_path):
        (tmp_path / "small.txt").write_text("nothing here\n")
        notes: List[str] = []
        assert RepoSearchManager._search_files_python(
            tmp_path, "needle", "*", 5, 0, None, notes) == []
        assert notes == []

    def test_file_outside_the_pattern_is_not_counted_as_skipped(self, tmp_path, monkeypatch):
        monkeypatch.setattr(rs, "_PY_SEARCH_MAX_FILE_BYTES", 10)
        (tmp_path / "big.md").write_text("needle" * 20)
        (tmp_path / "a.py").write_text("nothing\n")
        notes: List[str] = []
        RepoSearchManager._search_files_python(tmp_path, "needle", "*.py", 5, 0, None, notes)
        assert notes == []

    async def test_note_reaches_the_response(self, tmp_path, monkeypatch):
        monkeypatch.setattr(rs, "_PY_SEARCH_MAX_FILE_BYTES", 10)
        monkeypatch.setattr(rs.shutil, "which", lambda name: None)
        (tmp_path / "big.txt").write_text("needle" * 20)
        mgr = RepoSearchManager(RepoCacheManager(cache_dir=str(tmp_path / "c")))
        out = await mgr._search_checkout(tmp_path, OWNER, NAME, "needle", "*", 5, 0)
        assert out.search_method == "local_builtin"
        assert out.results == [] and BUILTIN_SKIPPED_NOTE in out.notes

    async def test_formatter_reports_a_lower_bound(self, monkeypatch):
        _authorize_as(monkeypatch, _row(meta={"id": INDEXED_ID}))

        async def search_codebase(self, **kw):
            return SearchResponse(
                query="q", repo_owner=OWNER, repo_name=NAME, results=[],
                total_count=0, search_method="local_builtin",
                notes=[BUILTIN_SKIPPED_NOTE],
            )

        monkeypatch.setattr(RepoSearchManager, "search_codebase", search_codebase)
        monkeypatch.setattr(tools_mod, "get_cache_manager", lambda: None)
        out = await tools_mod.search_repository(f"{OWNER}/{NAME}", "q")
        assert "at least 0" in out
        assert "built-in search could read" in out
        assert "No matches found" not in out


# ---------------------------- 4853749700: admission bound to the cloned commit


def _fake_git(calls: List[List[str]], sha: str = HEAD_SHA, rev_rc: int = 0):
    async def run_git(args, timeout=None, anonymous=False, **kw):
        calls.append(list(args))
        if "rev-parse" in args:
            return rev_rc, (sha + "\n") if rev_rc == 0 else "", ""
        if "symbolic-ref" in args:
            return 0, "refs/heads/main\n", ""
        (Path(args[-1]) / ".git").mkdir(parents=True, exist_ok=True)
        return 0, "", ""
    return run_git


def _mgr(tmp_path):
    mgr = RepoSearchManager(RepoCacheManager(cache_dir=str(tmp_path / "c")))
    return mgr, mgr._search_clone_path(OWNER, NAME)


class TestCloneCommitIdentity:
    async def test_commit_in_indexed_repo_admits_the_clone(self, tmp_path, monkeypatch):
        import app.repo_knowledge as rk
        git: List[List[str]] = []
        monkeypatch.setattr(rk, "_run_git", _fake_git(git))
        calls = _patch_session(monkeypatch, {
            COMMIT_URL: _Resp(200, {"sha": HEAD_SHA}),
            NAME_URL: _Resp(200, {"id": INDEXED_ID}),
            REF_URL: _Resp(200, {"object": {"sha": HEAD_SHA}}),
        })
        mgr, path = _mgr(tmp_path)
        assert await mgr._ensure_repo_cloned_locked(
            OWNER, NAME, path, indexed_repo_id=INDEXED_ID) == path
        # The commit and the branch head are looked up by repository id.
        assert calls == [COMMIT_URL, NAME_URL, REF_URL]
        assert any("rev-parse" in c for c in git)

    @pytest.mark.parametrize("status", [422])
    async def test_commit_not_in_indexed_repo_is_a_mismatch(
        self, tmp_path, monkeypatch, status
    ):
        # The name maps to the indexed id again after the clone (a rename
        # during it), but the cloned commit is not the indexed repository's.
        import app.repo_knowledge as rk
        monkeypatch.setattr(rk, "_run_git", _fake_git([]))
        _patch_session(monkeypatch, {
            # GitHub's answer for a commit the repository does not have
            COMMIT_URL: _Resp(status, {"message": f"No commit found for SHA: {HEAD_SHA}"}),
            NAME_URL: _Resp(200, {"id": INDEXED_ID}),
        })
        mgr, path = _mgr(tmp_path)
        with pytest.raises(RepositoryIdentityError):
            await mgr._ensure_repo_cloned_locked(
                OWNER, NAME, path, indexed_repo_id=INDEXED_ID)
        assert not path.exists()

    async def test_answer_for_another_sha_is_a_mismatch(self, tmp_path, monkeypatch):
        import app.repo_knowledge as rk
        monkeypatch.setattr(rk, "_run_git", _fake_git([]))
        _patch_session(monkeypatch, {
            COMMIT_URL: _Resp(200, {"sha": "e" * 40}),
            NAME_URL: _Resp(200, {"id": INDEXED_ID}),
        })
        mgr, path = _mgr(tmp_path)
        with pytest.raises(RepositoryIdentityError):
            await mgr._ensure_repo_cloned_locked(
                OWNER, NAME, path, indexed_repo_id=INDEXED_ID)
        assert not path.exists()

    # 404: an anonymous lookup of a repository that went private (same id)
    # is not evidence of another repository; no rebuild hint (#132 review).
    @pytest.mark.parametrize("status", [404, 429, 500, 503, 403])
    async def test_unanswered_commit_lookup_is_inconclusive(
        self, tmp_path, monkeypatch, status
    ):
        import app.repo_knowledge as rk
        monkeypatch.setattr(rk, "_run_git", _fake_git([]))
        _patch_session(monkeypatch, {
            COMMIT_URL: _Resp(status),
            NAME_URL: _Resp(200, {"id": INDEXED_ID}),
        })
        mgr, path = _mgr(tmp_path)
        # A generic failure (None), never a RepositoryIdentityError, so the
        # caller gives no rebuild hint for a transient answer.
        assert await mgr._ensure_repo_cloned_locked(
            OWNER, NAME, path, indexed_repo_id=INDEXED_ID) is None
        assert not path.exists()

    async def test_network_error_is_inconclusive(self, tmp_path, monkeypatch):
        import aiohttp
        import app.repo_knowledge as rk
        monkeypatch.setattr(rk, "_run_git", _fake_git([]))

        def boom(*a, **k):
            raise aiohttp.ClientError("down")

        monkeypatch.setattr(aiohttp, "ClientSession", boom)
        mgr, path = _mgr(tmp_path)
        assert await mgr._ensure_repo_cloned_locked(
            OWNER, NAME, path, indexed_repo_id=INDEXED_ID) is None
        assert not path.exists()

    @pytest.mark.parametrize("sha,rc", [("", 0), ("not-a-sha", 0), (HEAD_SHA, 128)])
    async def test_unreadable_head_is_refused(self, tmp_path, monkeypatch, sha, rc):
        import app.repo_knowledge as rk
        monkeypatch.setattr(rk, "_run_git", _fake_git([], sha=sha, rev_rc=rc))
        calls = _patch_session(monkeypatch, {})
        mgr, path = _mgr(tmp_path)
        assert await mgr._ensure_repo_cloned_locked(
            OWNER, NAME, path, indexed_repo_id=INDEXED_ID) is None
        assert calls == [] and not path.exists()

    @pytest.mark.parametrize("ref", [
        _Resp(200, {"object": {"sha": "f" * 40}}),  # a fork's head / branch moved
        _Resp(404),                                  # no such branch in the indexed repo
        _Resp(200, {"object": {}}),                  # unreadable answer
        _Resp(503),
    ])
    async def test_branch_head_must_be_the_cloned_commit(self, tmp_path, monkeypatch, ref):
        # Round 36 follow-up: the name pointed at a fork during the clone and
        # back after. The fork's commit is served through the indexed id (same
        # fork network) and the name check passes, but the indexed
        # repository's branch is not at that commit: nothing is kept, and the
        # refusal is retryable (no rebuild hint).
        import app.repo_knowledge as rk
        monkeypatch.setattr(rk, "_run_git", _fake_git([]))
        _patch_session(monkeypatch, {
            COMMIT_URL: _Resp(200, {"sha": HEAD_SHA}),
            NAME_URL: _Resp(200, {"id": INDEXED_ID}),
            REF_URL: ref,
        })
        mgr, path = _mgr(tmp_path)
        assert await mgr._ensure_repo_cloned_locked(
            OWNER, NAME, path, indexed_repo_id=INDEXED_ID) is None
        assert not path.exists()

    async def test_branch_with_slash_is_looked_up_by_its_full_name(self, tmp_path, monkeypatch):
        import app.repo_knowledge as rk

        async def run_git(args, timeout=None, anonymous=False, **kw):
            if "rev-parse" in args:
                return 0, HEAD_SHA + "\n", ""
            if "symbolic-ref" in args:
                return 0, "refs/heads/release/v1\n", ""
            (Path(args[-1]) / ".git").mkdir(parents=True, exist_ok=True)
            return 0, "", ""

        monkeypatch.setattr(rk, "_run_git", run_git)
        ref = f"https://api.github.com/repositories/{INDEXED_ID}/git/ref/heads/release/v1"
        calls = _patch_session(monkeypatch, {
            COMMIT_URL: _Resp(200, {"sha": HEAD_SHA}),
            NAME_URL: _Resp(200, {"id": INDEXED_ID}),
            ref: _Resp(200, {"object": {"sha": HEAD_SHA}}),
        })
        mgr, path = _mgr(tmp_path)
        assert await mgr._ensure_repo_cloned_locked(
            OWNER, NAME, path, indexed_repo_id=INDEXED_ID) == path
        assert calls[-1] == ref

    async def test_no_identity_check_without_an_indexed_id(self, tmp_path, monkeypatch):
        import app.repo_knowledge as rk
        git: List[List[str]] = []
        monkeypatch.setattr(rk, "_run_git", _fake_git(git))
        calls = _patch_session(monkeypatch, {})
        mgr, path = _mgr(tmp_path)
        assert await mgr._ensure_repo_cloned_locked(OWNER, NAME, path) == path
        assert calls == [] and not any("rev-parse" in c for c in git)


# ------------------- 4853749730: restricted identity mismatch needs a rebuild


class TestRestrictedMismatchGuidance:
    async def test_search_mismatch_tells_the_moderator_to_rebuild(self, monkeypatch):
        _authorize_as(monkeypatch, _row(
            is_private=1, access_level="private_full", github_id=INDEXED_ID,
            meta={"private": True, "id": INDEXED_ID}))

        async def search_codebase(self, **kw):
            raise RepositoryIdentityError("id 999, not 5")

        monkeypatch.setattr(RepoSearchManager, "search_codebase", search_codebase)
        monkeypatch.setattr(tools_mod, "get_cache_manager", lambda: None)
        with pytest.raises(ToolExecutionError) as exc:
            await tools_mod.search_repository(f"{OWNER}/{NAME}", "q")
        msg = str(exc.value)
        assert "Access denied" in msg
        assert f"/repo index repo_url:{OWNER}/{NAME} rebuild:True" in msg

    def test_read_mismatch_tells_the_moderator_to_rebuild(self):
        info = _row(is_private=1, access_level="private_full", github_id=INDEXED_ID)
        with pytest.raises(ToolExecutionError) as exc:
            tools_mod._check_bound_repo(info, {"id": 999}, OWNER, NAME)
        assert f"/repo index repo_url:{OWNER}/{NAME} rebuild:True" in str(exc.value)
