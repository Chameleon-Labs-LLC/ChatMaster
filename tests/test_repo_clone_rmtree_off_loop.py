"""Deleting a mismatched or partial clone never runs on the event loop
(ChatMaster-ops issue 139): a large checkout takes seconds to delete, and
the loop serves every guild's heartbeat."""
import asyncio
import shutil
import threading

import aiosqlite
import pytest

import app.repo_knowledge as rk_mod
from app.repo_cache import RepoCacheManager
from app.repo_knowledge import RepositoryKnowledge


@pytest.fixture
async def knowledge(tmp_path):
    db = await aiosqlite.connect(":memory:")
    cache = RepoCacheManager(cache_dir=str(tmp_path / ".repo_cache"))
    rk = RepositoryKnowledge(
        db, cache, clone_dir=str(tmp_path / ".repo_cache" / "clones")
    )
    try:
        yield rk
    finally:
        await db.close()


@pytest.fixture
def rmtree_threads(monkeypatch):
    """Record the thread every shutil.rmtree call runs on (and still delete)."""
    real = shutil.rmtree
    threads = []

    def spy(path, *args, **kwargs):
        threads.append(threading.current_thread())
        return real(path, *args, **kwargs)

    monkeypatch.setattr(shutil, "rmtree", spy)
    return threads


def _partial_clone(knowledge):
    path = knowledge._safe_clone_path("owner", "repo")
    (path / ".git").mkdir(parents=True)
    (path / "file.py").write_text("x = 1\n")
    return path


@pytest.mark.asyncio
async def test_mismatched_clone_deleted_off_loop(knowledge, rmtree_threads, monkeypatch):
    clone_path = _partial_clone(knowledge)

    async def not_ours(*_args):
        return False

    async def clone_ok(self, owner, repo, url, path, token, anonymous=False):
        assert not path.exists(), "old checkout must be gone before recloning"
        return 0, ""

    monkeypatch.setattr(knowledge, "_verify_clone_origin", not_ours)
    monkeypatch.setattr(RepositoryKnowledge, "_git_clone_once", clone_ok)

    result = await knowledge._clone_repository_unlocked("owner", "repo", token="t")
    assert result == clone_path
    assert rmtree_threads, "the mismatched checkout was not deleted"
    assert all(t is not threading.main_thread() for t in rmtree_threads)


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["failed", "timeout", "error"])
async def test_partial_clone_removed_off_loop(knowledge, rmtree_threads, monkeypatch, outcome):
    clone_path = _partial_clone(knowledge)

    async def fake_run_git(*_args, **_kwargs):
        if outcome == "timeout":
            raise asyncio.TimeoutError()
        if outcome == "error":
            raise OSError("boom")
        return 128, "", "fatal: something"

    monkeypatch.setattr(rk_mod, "_run_git", fake_run_git)

    if outcome == "failed":
        rc, _err = await knowledge._git_clone_once(
            "owner", "repo", "https://github.com/owner/repo.git", clone_path, None
        )
        assert rc == 128
    else:
        with pytest.raises((RuntimeError, OSError)):
            await knowledge._git_clone_once(
                "owner", "repo", "https://github.com/owner/repo.git", clone_path, None
            )

    assert not clone_path.exists()
    assert rmtree_threads
    assert all(t is not threading.main_thread() for t in rmtree_threads)
