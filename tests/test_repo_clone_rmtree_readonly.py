"""Deleting a clone on Windows clears git's read-only files first.

git marks files under .git/objects read-only, and Windows refuses to delete a
read-only file (WinError 5), so shutil.rmtree failed on every re-index that
had to reclone, and left a half-deleted clone behind."""
import asyncio
import os
import shutil
import stat

import pytest

import app.repo_knowledge as rk_mod

windows_only = pytest.mark.skipif(os.name != "nt", reason="read-only files block deletion only on Windows")


def _read_only_tree(root):
    pack = root / ".git" / "objects" / "pack"
    pack.mkdir(parents=True)
    files = [pack / "pack-1.idx", pack / "pack-1.pack", root / "README.md"]
    for f in files:
        f.write_text("x")
        os.chmod(f, stat.S_IREAD)
    os.chmod(pack, stat.S_IREAD)
    return files


@windows_only
def test_plain_rmtree_fails_on_a_read_only_tree(tmp_path):
    # The bug this guards against: without the fix the delete fails.
    root = tmp_path / "clone"
    _read_only_tree(root)
    with pytest.raises(PermissionError):
        shutil.rmtree(root)
    rk_mod._clear_readonly_tree(root)
    shutil.rmtree(root)


@windows_only
def test_rmtree_strict_deletes_read_only_files(tmp_path):
    root = tmp_path / "clone"
    _read_only_tree(root)
    asyncio.run(rk_mod._rmtree_strict(root))
    assert not root.exists()


@windows_only
def test_remove_partial_clone_deletes_read_only_files(tmp_path):
    root = tmp_path / "clone"
    _read_only_tree(root)
    rk_mod._remove_partial_clone(root)
    assert not root.exists()


@windows_only
def test_read_only_target_of_a_link_is_left_alone(tmp_path):
    outside = tmp_path / "outside.txt"
    outside.write_text("keep")
    os.chmod(outside, stat.S_IREAD)
    root = tmp_path / "clone"
    _read_only_tree(root)
    try:
        os.symlink(outside, root / "link.txt")
    except OSError:
        pytest.skip("creating a symlink needs Developer Mode or admin on Windows")
    asyncio.run(rk_mod._rmtree_strict(root))
    assert not root.exists()
    assert not os.stat(outside).st_mode & stat.S_IWRITE
    os.chmod(outside, stat.S_IWRITE)


def test_clear_readonly_tree_does_nothing_off_windows(tmp_path, monkeypatch):
    monkeypatch.setattr(rk_mod.os, "name", "posix")
    root = tmp_path / "clone"
    root.mkdir()
    (root / "f").write_text("x")
    os.chmod(root / "f", stat.S_IREAD)
    try:
        assert rk_mod._clear_readonly_tree(root) is False
        assert not os.stat(root / "f").st_mode & stat.S_IWRITE
    finally:
        os.chmod(root / "f", stat.S_IWRITE | stat.S_IREAD)


def test_permission_error_clears_read_only_and_retries_once(tmp_path, monkeypatch):
    calls = []

    def rmtree(path):
        calls.append(path)
        if len(calls) == 1:
            raise PermissionError("read-only")

    monkeypatch.setattr(shutil, "rmtree", rmtree)
    monkeypatch.setattr(rk_mod, "_clear_readonly_tree", lambda path: True)
    rk_mod._rmtree_force(tmp_path / "x")
    assert len(calls) == 2


def test_permission_error_raises_when_nothing_was_read_only(tmp_path, monkeypatch):
    def rmtree(path):
        raise PermissionError("locked by another process")

    monkeypatch.setattr(shutil, "rmtree", rmtree)
    monkeypatch.setattr(rk_mod, "_clear_readonly_tree", lambda path: False)
    with pytest.raises(PermissionError):
        rk_mod._rmtree_force(tmp_path / "x")


def test_second_failure_is_raised(tmp_path, monkeypatch):
    calls = []

    def rmtree(path):
        calls.append(path)
        raise PermissionError("still locked")

    monkeypatch.setattr(shutil, "rmtree", rmtree)
    monkeypatch.setattr(rk_mod, "_clear_readonly_tree", lambda path: True)
    with pytest.raises(PermissionError):
        rk_mod._rmtree_force(tmp_path / "x")
    assert len(calls) == 2
