"""PR #132 review round: app/repo_search.py.

Covers:
- the built-in glob matcher honours '[...]' character classes, as ripgrep does
- one search-cache key (pattern, type, max_results, context_lines) for both
  the read and the write, still found by RepoCacheManager.invalidate_repo
- ripgrep output is streamed: reading stops at max_results, rg is killed and
  reaped, stderr is drained and bounded, exit code 1 means no matches
- the built-in search (no ripgrep) matches the query as literal text and
  says so when the query has regex syntax (regex matching there was removed:
  Python's backtracking engine could be made to stall the bot)
- the search clone's origin check runs git with the clone's anonymous env
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

import app.repo_search as rs
from app.repo_cache import RepoCacheManager, search_cache_prefix
from app.repo_search import (
    RepoSearchManager,
    SearchResponse,
    SearchResult,
    _glob_matches,
    _is_plain_literal,
)

OWNER, NAME = "octo", "demo"


# ---------------------------------------------------------------- finding 1


class TestGlobCharacterClasses:
    def test_classes_ranges_and_negation(self):
        assert _glob_matches("src/a.py", "src/[ab].py")
        assert _glob_matches("src/b.py", "src/[ab].py")
        assert not _glob_matches("src/c.py", "src/[ab].py")
        assert _glob_matches("deep/x/b.py", "[a-c].py")
        assert not _glob_matches("deep/x/d.py", "[a-c].py")
        assert _glob_matches("c.py", "[!ab].py") and not _glob_matches("a.py", "[!ab].py")
        assert _glob_matches("c.py", "[^ab].py") and not _glob_matches("b.py", "[^ab].py")
        assert _glob_matches("v1/x.ts", "v[0-9]/*.ts")
        assert _glob_matches("SRC/A.PY", "src/[ab].py")  # still case-insensitive

    def test_bracket_edge_cases(self):
        # ']' first in a class is a member; an unterminated '[' is literal.
        assert _glob_matches("].py", "[]].py")
        assert _glob_matches("[ab.py", "[ab.py")
        assert not _glob_matches("a.py", "[ab.py")

    def test_plain_globs_still_work(self):
        assert _glob_matches("deep/dir/x.py", "*.py")
        assert _glob_matches("src/a/b/main.ts", "src/**/*.ts")
        assert _glob_matches("src/main.ts", "src/**/*.ts")
        assert not _glob_matches("lib/main.ts", "src/**/*.ts")

    def test_class_glob_is_bounded(self):
        start = time.monotonic()
        assert not _glob_matches("a" * 300, "*[a]" * 60 + "b")
        assert time.monotonic() - start < 2

    def test_builtin_search_filters_by_class_glob(self, tmp_path):
        (tmp_path / "src").mkdir()
        for name in ("a.py", "b.py", "c.py"):
            (tmp_path / "src" / name).write_text("needle\n", encoding="utf-8")
        hits = RepoSearchManager._search_files_python(tmp_path, "needle", "src/[ab].py", 10, 0)
        assert sorted(h.file_path for h in hits) == ["src/a.py", "src/b.py"]


# ---------------------------------------------------------------- finding 2


def _pretend_ripgrep_is_installed(monkeypatch):
    """The mocked search answers as ripgrep, and the cache key names the
    engine ``shutil.which("rg")`` finds, so pin it: without rg on the host
    (a CI runner) the read key would name the built-in engine (#132)."""
    import app.repo_search as rs
    real_which = rs.shutil.which
    monkeypatch.setattr(rs.shutil, "which",
                        lambda cmd, *a, **k: "/usr/bin/rg" if cmd == "rg" else real_which(cmd, *a, **k))


def _response(query="q"):
    return SearchResponse(
        query=query, repo_owner=OWNER, repo_name=NAME,
        results=[SearchResult("a.py", 1, "q", [], [])],
        total_count=1, search_method="local_ripgrep",
    )


class TestSearchCacheKey:
    def test_key_covers_every_result_parameter(self):
        mgr = RepoSearchManager(MagicMock())
        base = ("q", "*.py", "code", 5, 3)
        keys = {
            mgr._get_search_cache_key(OWNER, NAME, *args)
            for args in (
                base,
                ("q", "*.ts", "code", 5, 3),
                ("q", "*.py", "docs", 5, 3),
                ("q", "*.py", "code", 6, 3),
                ("q", "*.py", "code", 5, 0),
                ("q2", "*.py", "code", 5, 3),
            )
        }
        assert len(keys) == 6
        assert mgr._get_search_cache_key(OWNER, NAME, *base) == \
            mgr._get_search_cache_key(OWNER, NAME, *base)

    def test_key_matches_invalidation_naming(self):
        key = RepoSearchManager(MagicMock())._get_search_cache_key(
            OWNER, NAME, "a:b", "*", "code", 5, 3)
        # The exact shape RepoCacheManager.invalidate_repo fullmatches.
        pattern = re.escape(search_cache_prefix(OWNER, NAME)) + r"[0-9a-f]{64}\.json"
        assert re.fullmatch(pattern, f"{key}.json".lower())

    async def test_write_and_read_share_the_key(self, tmp_path, monkeypatch):
        import app.github_issues as gi
        monkeypatch.setattr(gi, "resolve_github_token", lambda *a, **k: None)
        _pretend_ripgrep_is_installed(monkeypatch)
        cache = RepoCacheManager(cache_dir=str(tmp_path / "c"))
        mgr = RepoSearchManager(cache)
        local = AsyncMock(side_effect=lambda *a, **k: _response())
        mgr._search_via_ripgrep = local
        kw = dict(file_pattern="*.py", search_type="docs", max_results=2, context_lines=1)

        first = await mgr.search_codebase(OWNER, NAME, "q", **kw)
        second = await mgr.search_codebase(OWNER, NAME, "q", **kw)
        assert local.await_count == 1  # the second call was served from the cache
        assert second.results[0].file_path == first.results[0].file_path

        # Other max_results / context_lines are different searches.
        await mgr.search_codebase(OWNER, NAME, "q", **{**kw, "max_results": 3})
        await mgr.search_codebase(OWNER, NAME, "q", **{**kw, "context_lines": 0})
        assert local.await_count == 3

        # And the entries are still found by repository invalidation.
        await cache.invalidate_repo(OWNER, NAME)
        assert list((tmp_path / "c" / "search").glob("*.json")) == []

    async def test_api_results_cached_under_the_request_key(self, tmp_path):
        cache = RepoCacheManager(cache_dir=str(tmp_path / "c"))
        mgr = RepoSearchManager(cache, github_token="tok")
        api = AsyncMock(side_effect=lambda *a, **k: _response())
        mgr._search_via_github_api = api
        await mgr.search_codebase(OWNER, NAME, "q", file_pattern="src/*.py", max_results=4)
        await mgr.search_codebase(OWNER, NAME, "q", file_pattern="src/*.py", max_results=4)
        assert api.await_count == 1


# ---------------------------------------------------------------- finding 3


class _FakeRg:
    """A ripgrep process with real stream readers for stdout and stderr."""

    def __init__(self, limit):
        self.stdout = asyncio.StreamReader(limit=limit)
        self.stderr = asyncio.StreamReader(limit=limit)
        self.returncode = None
        self.events = []
        self._exited = asyncio.Event()
        self._code = None

    def exit(self, code):
        self._code = code
        self.stdout.feed_eof()
        self.stderr.feed_eof()
        self._exited.set()

    def kill(self):
        self.events.append("kill")
        self.exit(-9)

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
    """A manager whose ripgrep is a _FakeRg; returns (mgr, procs, seen_args)."""
    monkeypatch.setattr(rs.shutil, "which", lambda name: "rg")
    procs, seen = [], []

    async def fake_exec(*args, **kw):
        seen.append((args, kw))
        proc = _FakeRg(kw.get("limit", 2 ** 16))
        procs.append(proc)
        return proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    mgr = RepoSearchManager(RepoCacheManager(cache_dir=str(tmp_path / "c")))
    return mgr, procs, seen


async def _started(procs):
    for _ in range(100):
        if procs:
            return procs[0]
        await asyncio.sleep(0)
    raise AssertionError("ripgrep was never started")


class TestRipgrepStreaming:
    async def test_stops_reading_at_max_results_and_reaps(self, tmp_path, rg_env):
        mgr, procs, seen = rg_env
        task = asyncio.create_task(mgr._search_checkout(tmp_path, OWNER, NAME, "q", "*", 2, 0))
        proc = await _started(procs)
        # Far more output than wanted, and rg never exits by itself: the
        # search must stop on its own after two matches.
        proc.stdout.feed_data(_rg_event("begin", "a.py"))
        for n in range(1, 1001):
            proc.stdout.feed_data(_rg_line("match", "a.py", n, f"q{n}"))
        out = await asyncio.wait_for(task, 5)
        assert [r.line_content for r in out.results] == ["q1", "q2"]
        assert proc.events == ["kill", "wait"] and proc.returncode == -9
        assert seen[0][1]["limit"] == rs._RG_MAX_LINE_BYTES

    async def test_context_lines_are_collected_before_stopping(self, tmp_path, rg_env):
        mgr, procs, _ = rg_env
        task = asyncio.create_task(mgr._search_checkout(tmp_path, OWNER, NAME, "q", "*", 2, 1))
        proc = await _started(procs)
        for chunk in (
            _rg_event("begin", "a.py"),
            _rg_line("context", "a.py", 1, "one"),
            _rg_line("match", "a.py", 2, "q two"),
            _rg_line("match", "a.py", 3, "q three"),
            _rg_line("context", "a.py", 4, "four"),
            _rg_line("context", "a.py", 9, "nine"),
            _rg_line("match", "a.py", 10, "q ten"),
        ):
            proc.stdout.feed_data(chunk)
        out = await asyncio.wait_for(task, 5)
        assert [(r.line_number, r.context_before, r.context_after) for r in out.results] == [
            (2, ["one"], ["q three"]),
            (3, ["q two"], ["four"]),
        ]
        assert proc.events == ["kill", "wait"]

    async def test_end_of_file_closes_the_last_window(self, tmp_path, rg_env):
        mgr, procs, _ = rg_env
        task = asyncio.create_task(mgr._search_checkout(tmp_path, OWNER, NAME, "q", "*", 1, 3))
        proc = await _started(procs)
        for chunk in (
            _rg_event("begin", "a.py"),
            _rg_line("match", "a.py", 1, "q"),
            _rg_line("context", "a.py", 2, "after"),
            _rg_event("end", "a.py"),
            # A match past max_results (in another file) ends the search.
            _rg_event("begin", "b.py"),
            _rg_line("match", "b.py", 7, "q again"),
        ):
            proc.stdout.feed_data(chunk)
        out = await asyncio.wait_for(task, 5)
        assert out.results[0].context_after == ["after"]
        assert [r.file_path for r in out.results] == ["a.py"] and out.truncated
        assert "kill" in proc.events

    async def test_exit_code_one_is_no_matches(self, tmp_path, rg_env):
        mgr, procs, _ = rg_env
        task = asyncio.create_task(mgr._search_checkout(tmp_path, OWNER, NAME, "q", "*", 5, 1))
        proc = await _started(procs)
        proc.exit(1)
        out = await asyncio.wait_for(task, 5)
        assert out.results == [] and out.search_method == "local_ripgrep"
        assert "kill" not in proc.events

    async def test_failure_raises_with_bounded_stderr(self, tmp_path, rg_env, caplog):
        mgr, procs, _ = rg_env
        task = asyncio.create_task(mgr._search_checkout(tmp_path, OWNER, NAME, "(", "*", 5, 1))
        proc = await _started(procs)
        proc.stderr.feed_data(b"E" * 200_000)  # more than a pipe buffer
        proc.exit(2)
        with caplog.at_level(logging.ERROR, logger="app.repo_search"):
            with pytest.raises(RuntimeError, match="Local repository search failed"):
                await asyncio.wait_for(task, 5)
        logged = "".join(r.getMessage() for r in caplog.records)
        assert "EEEE" in logged and logged.count("E") <= rs._RG_STDERR_KEEP + 10

    async def test_over_long_json_line_is_skipped(self, tmp_path, rg_env, monkeypatch):
        mgr, procs, _ = rg_env
        monkeypatch.setattr(rs, "_RG_MAX_LINE_BYTES", 300)
        task = asyncio.create_task(mgr._search_checkout(tmp_path, OWNER, NAME, "q", "*", 5, 0))
        proc = await _started(procs)
        proc.stdout.feed_data(_rg_line("match", "a.py", 1, "q" + "x" * 2000))
        proc.stdout.feed_data(_rg_line("match", "a.py", 2, "q short"))
        proc.exit(0)
        out = await asyncio.wait_for(task, 5)
        assert [r.line_content for r in out.results] == ["q short"]

    async def test_cancelled_search_kills_and_reaps(self, tmp_path, rg_env):
        mgr, procs, _ = rg_env
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(
                mgr._search_checkout(tmp_path, OWNER, NAME, "q", "*", 5, 1), 0.05)
        assert procs[0].events == ["kill", "wait"]

    async def test_query_and_glob_cannot_be_options(self, tmp_path, rg_env):
        mgr, procs, seen = rg_env
        task = asyncio.create_task(
            mgr._search_checkout(tmp_path, OWNER, NAME, "-f/etc/passwd", "--no-ignore", 5, 1))
        proc = await _started(procs)
        proc.exit(1)
        await asyncio.wait_for(task, 5)
        args = seen[0][0]
        assert "--regexp=-f/etc/passwd" in args and "--glob=--no-ignore" in args
        assert "-f/etc/passwd" not in args and args[-2:] == ("--", ".")

    def test_parse_wrapper_matches_streaming(self):
        out = b"".join((
            _rg_event("begin", "a.py"),
            _rg_line("match", "a.py", 1, "q1"),
            _rg_line("context", "a.py", 2, "c2"),
            _rg_line("match", "a.py", 5, "q5"),
            _rg_event("end", "a.py"),
        )).decode()
        results = RepoSearchManager(MagicMock())._parse_ripgrep_output(out, 5, 1)
        assert [(r.line_number, r.context_after) for r in results] == [(1, ["c2"]), (5, [])]

    @pytest.mark.skipif(shutil.which("rg") is None, reason="ripgrep is not installed")
    async def test_real_ripgrep_stops_at_max_results(self, tmp_path):
        lines = "\n".join(f"needle {i}" for i in range(5000)) + "\n"
        (tmp_path / "big.txt").write_text(lines, encoding="utf-8")
        mgr = RepoSearchManager(RepoCacheManager(cache_dir=str(tmp_path / "c")))
        out = await mgr._search_checkout(tmp_path, OWNER, NAME, "needle", "*", 3, 1)
        assert [r.line_number for r in out.results] == [1, 2, 3]
        assert out.results[1].context_before == ["needle 0"]
        assert out.results[1].context_after == ["needle 2"]


# ---------------------------------------------------------------- finding 4


class TestBuiltinLiteral:
    def test_regex_syntax_is_matched_as_literal_text(self, tmp_path):
        (tmp_path / "a.txt").write_text(
            "version 12\nversion [0-9]+ is a regex\n", encoding="utf-8")
        notes = []
        hits = RepoSearchManager._search_files_python(
            tmp_path, "version [0-9]+", "*", 5, 0, None, notes)
        assert [h.line_number for h in hits] == [2]
        assert len(notes) == 1 and "matched as literal text" in notes[0]

    def test_plain_literal_query_unchanged(self, tmp_path):
        (tmp_path / "a.txt").write_text("a Needle here\nnothing\n", encoding="utf-8")
        notes = []
        hits = RepoSearchManager._search_files_python(tmp_path, "needle", "*", 5, 0, None, notes)
        assert [h.line_number for h in hits] == [1]
        assert notes == []

    def test_invalid_regex_is_literal_with_a_note(self, tmp_path):
        (tmp_path / "a.txt").write_text("call foo(x)\n", encoding="utf-8")
        notes = []
        hits = RepoSearchManager._search_files_python(tmp_path, "foo(", "*", 5, 0, None, notes)
        assert [h.line_number for h in hits] == [1]
        assert notes

    @pytest.mark.parametrize("query", [
        "(a+)+$", "(a|aa)*b", r"(\w)\1", "a*a*a*b", "(?:(?=a)){100000000}",
        r"foo\.bar", "get|set", "x" * 201 + "+",
    ])
    def test_regex_syntax_is_detected(self, query):
        assert not _is_plain_literal(query)

    @pytest.mark.parametrize("query", ["needle", "def main", "x" * 300, "a-b_c/d"])
    def test_plain_text_is_literal(self, query):
        assert _is_plain_literal(query)

    def test_pathological_regex_is_never_run(self, tmp_path):
        # Just under the built-in search's 1,000,000-byte file limit.
        (tmp_path / "a.txt").write_text(("a" * 5000 + "\n") * 190, encoding="utf-8")
        # Positive control: the file is searched at all.
        assert RepoSearchManager._search_files_python(tmp_path, "aaaa", "*", 1, 0)
        # In a subprocess with a timeout: a regex that stalls holds the GIL,
        # so only a separate process can be stopped (#132 review).
        script = (
            "import sys\n"
            "from pathlib import Path\n"
            "from app.repo_search import RepoSearchManager\n"
            "for query in ('(a+)+$', '(?:(?=a)){100000000}', 'a{500,}a{500,}b'):\n"
            "    notes = []\n"
            "    found = RepoSearchManager._search_files_python(\n"
            "        Path(sys.argv[1]), query, '*', 5, 0, None, notes)\n"
            "    assert found == [] and notes, (query, found, notes)\n"
            "print('ok')\n"
        )
        root = Path(__file__).resolve().parents[1]
        env = {**os.environ, "PYTHONPATH": str(root)}
        try:
            proc = subprocess.run(
                [sys.executable, "-c", script, str(tmp_path)], cwd=root, env=env,
                capture_output=True, text=True, timeout=30,
            )
        except subprocess.TimeoutExpired:
            pytest.fail("the built-in search stalled on a pathological pattern")
        assert proc.returncode == 0, proc.stderr
        assert proc.stdout.strip() == "ok"


# ---------------------------------------------------------------- finding 5


# Inherited variables that would point a fixture's git call at another
# repository (or another object store, index or namespace).
_GIT_FIXTURE_STRIP = frozenset({
    "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_COMMON_DIR", "GIT_NAMESPACE",
    "GIT_CEILING_DIRECTORIES", "GIT_DISCOVERY_ACROSS_FILESYSTEM", "GIT_PREFIX",
})


class TestOriginCheckEnv:
    async def test_origin_check_uses_anonymous_git_env(self, tmp_path, monkeypatch):
        (tmp_path / ".git").mkdir()
        seen = {}

        class _Proc:
            returncode = 0

            async def communicate(self):
                return f"https://github.com/{OWNER}/{NAME}.git\n".encode(), b""

        async def fake_exec(*args, **kw):
            seen.update(kw)
            return _Proc()

        monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
        mgr = RepoSearchManager(MagicMock())
        assert await mgr._verify_clone_origin(tmp_path, OWNER, NAME) is True
        env = seen["env"]
        assert env["GIT_CONFIG_NOSYSTEM"] == "1"
        assert env["GIT_CONFIG_GLOBAL"] == os.devnull
        assert env["GIT_TERMINAL_PROMPT"] == "0"

    @pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")
    async def test_host_instead_of_rewrite_is_ignored(self, tmp_path, monkeypatch):
        repo = tmp_path / "clone"
        repo.mkdir()
        # One base env for the fixture's git calls: inherited repository-
        # location and config-injection variables (e.g. GIT_DIR set by a
        # git hook that runs pytest) are dropped, so every call works on
        # this temporary clone and nothing else.
        for var in _GIT_FIXTURE_STRIP:
            monkeypatch.delenv(var, raising=False)
        base_env = {
            k: v for k, v in os.environ.items()
            if k.upper() not in _GIT_FIXTURE_STRIP and not k.upper().startswith("GIT_CONFIG")
        }
        # --template=: no host template (GIT_TEMPLATE_DIR, init.templateDir)
        # can preconfigure the checkout, e.g. with an origin remote.
        subprocess.run(["git", "init", "-q", "--template=", str(repo)], check=True,
                       env=base_env)
        subprocess.run(["git", "-C", str(repo), "remote", "add", "origin",
                        f"https://github.com/{OWNER}/{NAME}.git"], check=True, env=base_env)
        gitconfig = tmp_path / "global.gitconfig"
        gitconfig.write_text(
            '[url "https://mirror.example.com/"]\n\tinsteadOf = https://github.com/\n',
            encoding="utf-8")
        # Control: with the rewrite in its global config (and only for this
        # command), git does rewrite the URL ...
        rewritten = subprocess.run(
            ["git", "-C", str(repo), "remote", "get-url", "origin"],
            capture_output=True, text=True, check=True,
            env={**base_env, "GIT_CONFIG_GLOBAL": str(gitconfig)}).stdout
        assert "mirror.example.com" in rewritten
        # ... but the search clone's check does not see the rewrite, even
        # with the same global config in the bot's own environment.
        monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(gitconfig))
        assert await RepoSearchManager(MagicMock())._verify_clone_origin(repo, OWNER, NAME)


@pytest.mark.skipif(shutil.which("rg") is None, reason="needs ripgrep")
async def test_query_that_is_not_a_regex_is_searched_as_plain_text(tmp_path):
    """A query such as "def check_access(" is no regular expression (an
    unclosed group): it is searched again as plain text instead of failing."""
    (tmp_path / "a.py").write_text("def check_access(user):\n    return True\n")
    mgr = rs.RepoSearchManager(MagicMock())
    out = await mgr._search_checkout(tmp_path, OWNER, NAME, "def check_access(", "*", 5, 0)
    assert [r.file_path for r in out.results] == ["a.py"]
    assert out.notes[0] == rs.RG_LITERAL_RETRY_NOTE
    # A valid regular expression is still run as one, with no note.
    out = await mgr._search_checkout(tmp_path, OWNER, NAME, r"check_\w+\(", "*", 5, 0)
    assert [r.file_path for r in out.results] == ["a.py"] and rs.RG_LITERAL_RETRY_NOTE not in out.notes
