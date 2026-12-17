"""/repo list shows every repository, and a file too large to read whole
can be read in parts (private tracker issue 160)."""
from __future__ import annotations

import base64

import pytest

import app.discord_client as dc
import app.tools as tools_mod
from app.tools import ToolExecutionError
from tests.test_repo_round35_tools import (
    NAME, OWNER, _authorize_as, _patch_session, _Resp, _row, real_cache,  # noqa: F401
)

CONTENTS = "https://api.github.com/repositories/5/contents/big.py"
REPO = "https://api.github.com/repositories/5"


def _repo(i: int) -> dict:
    return {"repo_owner": "owner", "repo_name": f"repo-{i:03d}", "indexing_mode": "full",
            "file_count": 10, "symbol_count": 20, "indexed_at": "2026-12-01T00:00:00"}


# ------------------------------------------------------------- /repo list


def test_one_repository():
    pages = dc.repo_list_pages([_repo(1)])
    assert pages == [
        "Found 1 indexed repository\n"
        "`owner/repo-001` · full · 10 files, 20 symbols · indexed 2026-12-01"
    ]


def test_more_than_ten_are_all_listed():
    repos = [_repo(i) for i in range(25)]
    text = "\n".join(dc.repo_list_pages(repos))
    assert text.startswith("Found 25 indexed repositories")
    for i in range(25):
        assert f"`owner/repo-{i:03d}`" in text


def test_long_lists_split_into_pages_that_fit_an_embed():
    repos = [_repo(i) for i in range(200)]
    pages = dc.repo_list_pages(repos)
    assert len(pages) > 1
    assert all(len(p) <= 4096 for p in pages)
    text = "\n".join(pages)
    assert all(f"`owner/repo-{i:03d}`" in text for i in range(200))
    assert "more, not shown" not in text


def test_page_cap_says_how_many_were_left_out():
    repos = [_repo(i) for i in range(1000)]
    pages = dc.repo_list_pages(repos)
    assert len(pages) == dc.REPO_LIST_MAX_PAGES
    assert all(len(p) <= 4096 for p in pages)
    shown = sum(p.count("`owner/repo-") for p in pages)
    assert pages[-1].endswith(f"… and {1000 - shown} more, not shown")


def test_missing_fields_do_not_break_the_list():
    pages = dc.repo_list_pages([{"repo_owner": "o", "repo_name": "r"}])
    assert "`o/r` · None · 0 files, 0 symbols · indexed unknown" in pages[0]


# ------------------------------------------------------ file read limits


def _file_body(text: str) -> dict:
    raw = text.encode()
    return {"type": "file", "size": len(raw), "sha": "s",
            "content": base64.b64encode(raw).decode()}


BIG = "".join(f"line {i:06d} " + "x" * 80 + "\n" for i in range(2000))  # ~180 KB


@pytest.fixture
def big_file(real_cache, monkeypatch):  # noqa: F811
    monkeypatch.setenv("MAX_FILE_SIZE_KB", "100")
    _authorize_as(monkeypatch, _row(meta={"id": 5}))
    return _patch_session(monkeypatch, {
        CONTENTS: _Resp(200, _file_body(BIG)),
        REPO: _Resp(200, {"id": 5, "private": False}),
    })


async def test_whole_large_file_says_to_read_in_parts(big_file):
    with pytest.raises(ToolExecutionError) as err:
        await tools_mod.get_github_file_content(f"{OWNER}/{NAME}", "big.py")
    assert "Read it in parts with line_start and line_end" in str(err.value)
    assert "max_file_size_kb" not in str(err.value)


async def test_line_range_of_a_large_file_is_read(big_file):
    out = await tools_mod.get_github_file_content(
        f"{OWNER}/{NAME}", "big.py", line_start=1500, line_end=1502)
    assert out.splitlines()[0].startswith(" 1500→line 001499 ")
    assert len(out.splitlines()) == 3


async def test_cached_large_file_keeps_the_limits(big_file):
    # The ranged read above caches the whole file: a later whole read from
    # the cache is still refused, and a later range is served from it.
    await tools_mod.get_github_file_content(f"{OWNER}/{NAME}", "big.py", line_start=1, line_end=2)
    with pytest.raises(ToolExecutionError, match="Read it in parts"):
        await tools_mod.get_github_file_content(f"{OWNER}/{NAME}", "big.py")
    out = await tools_mod.get_github_file_content(
        f"{OWNER}/{NAME}", "big.py", line_start=10, line_end=10)
    assert out.startswith("   10→line 000009 ")
    assert big_file.count(CONTENTS) == 1


async def test_range_over_the_limit_asks_for_fewer_lines(big_file):
    with pytest.raises(ToolExecutionError, match="Ask for fewer lines"):
        await tools_mod.get_github_file_content(
            f"{OWNER}/{NAME}", "big.py", line_start=1, line_end=2000)


async def test_file_over_the_inline_limit_cannot_be_read(real_cache, monkeypatch):  # noqa: F811
    _authorize_as(monkeypatch, _row(meta={"id": 5}))
    body = {"type": "file", "size": 2 * 1024 * 1024, "sha": "s", "content": ""}
    _patch_session(monkeypatch, {CONTENTS: _Resp(200, body)})
    with pytest.raises(ToolExecutionError, match="cannot be read, even in parts"):
        await tools_mod.get_github_file_content(
            f"{OWNER}/{NAME}", "big.py", line_start=1, line_end=5)


async def test_small_file_reads_as_before(real_cache, monkeypatch):  # noqa: F811
    _authorize_as(monkeypatch, _row(meta={"id": 5}))
    _patch_session(monkeypatch, {CONTENTS: _Resp(200, _file_body("a\nb\n"))})
    out = await tools_mod.get_github_file_content(f"{OWNER}/{NAME}", "big.py")
    assert out == "    1→a\n    2→b"


async def test_whole_read_of_a_file_over_the_inline_limit_is_not_sent_to_parts(
        real_cache, monkeypatch):  # noqa: F811
    _authorize_as(monkeypatch, _row(meta={"id": 5}))
    body = {"type": "file", "size": 2 * 1024 * 1024, "sha": "s", "content": ""}
    _patch_session(monkeypatch, {CONTENTS: _Resp(200, body)})
    with pytest.raises(ToolExecutionError) as err:
        await tools_mod.get_github_file_content(f"{OWNER}/{NAME}", "big.py")
    assert "cannot be read, even in parts" in str(err.value)
    assert "Read it in parts" not in str(err.value)


async def test_decoded_text_over_the_limit_is_refused(real_cache, monkeypatch):  # noqa: F811
    # UTF-16: 78 KB on GitHub, 117 KB once decoded to UTF-8.
    monkeypatch.setenv("MAX_FILE_SIZE_KB", "100")
    _authorize_as(monkeypatch, _row(meta={"id": 5}))
    raw = b"\xff\xfe" + ("\u4e00" * 40000).encode("utf-16-le")
    body = {"type": "file", "size": len(raw), "sha": "s",
            "content": base64.b64encode(raw).decode()}
    _patch_session(monkeypatch, {CONTENTS: _Resp(200, body)})
    with pytest.raises(ToolExecutionError, match="Read it in parts"):
        await tools_mod.get_github_file_content(f"{OWNER}/{NAME}", "big.py")
