"""/repo index clone: token handling and error text (#28)."""
import base64
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import app.repo_knowledge as rk
from app.repo_knowledge import _clone_failure_message, _git_env

TOKEN = "ghp_exampletoken123"


def test_git_env_passes_token_as_header_not_url():
    env = _git_env(TOKEN)
    assert env["GIT_TERMINAL_PROMPT"] == "0"
    assert env["GIT_CONFIG_KEY_0"] == "http.https://github.com/.extraheader"
    expected = base64.b64encode(f"x-access-token:{TOKEN}".encode()).decode()
    assert env["GIT_CONFIG_VALUE_0"] == f"AUTHORIZATION: basic {expected}"


def test_git_env_without_token_sets_no_header():
    assert "GIT_CONFIG_COUNT" not in _git_env(None)


def test_denied_with_token_blames_the_token():
    msg = _clone_failure_message("o", "r", "remote: Repository not found.\nfatal: ...", True)
    assert "token" in msg and "o/r" in msg and "fatal" not in msg


def test_denied_without_token_says_none_is_set():
    msg = _clone_failure_message("o", "r", "fatal: could not read Username: terminal prompts disabled", False)
    assert "no GitHub token" in msg


def test_other_errors_keep_git_text():
    assert "disk full" in _clone_failure_message("o", "r", "fatal: disk full", True)


@pytest.fixture
def manager(tmp_path, monkeypatch):
    m = object.__new__(rk.RepositoryKnowledge)
    monkeypatch.setattr(m, "_safe_clone_path", lambda owner, repo: tmp_path / owner / repo, raising=False)
    return m


async def test_clone_keeps_token_out_of_args(manager, monkeypatch):
    calls = []

    async def fake_run_git(args, *, token=None, timeout=60, **_kw):
        calls.append((args, token))
        return 0, "", ""

    monkeypatch.setattr(rk, "_run_git", fake_run_git)
    await manager._clone_repository("o", "r", token=TOKEN)
    args, token = calls[0]
    assert token == TOKEN
    assert all(TOKEN not in a for a in args)
    assert "https://github.com/o/r.git" in args


async def test_clone_failure_raises_friendly_redacted_message(manager, monkeypatch):
    async def fake_run_git(args, *, token=None, timeout=60, **_kw):
        return 128, "", f"remote: Repository not found. {TOKEN}\n"

    monkeypatch.setattr(rk, "_run_git", fake_run_git)
    with pytest.raises(RuntimeError) as exc:
        await manager._clone_repository("o", "r", token=TOKEN)
    assert "refused access" in str(exc.value)
    assert TOKEN not in str(exc.value)


def test_redact_covers_token_header_and_old_urls():
    basic = base64.b64encode(f"x-access-token:{TOKEN}".encode()).decode()
    text = f"t={TOKEN} h={basic} url=https://ghp_old999@github.com/o/r.git"
    out = rk._redact(text, TOKEN)
    assert TOKEN not in out and basic not in out and "ghp_old999" not in out


def test_bare_status_numbers_are_not_access_denials():
    msg = _clone_failure_message("o", "r", "fatal: pack has 4031 objects; disk full", True)
    assert msg.startswith("Git clone failed")
    denied = _clone_failure_message("o", "r", "fatal: unable to access: The requested URL returned error: 403", True)
    assert "refused access" in denied


async def test_generic_clone_error_is_redacted(manager, monkeypatch):
    async def fake_run_git(args, *, token=None, timeout=60, **_kw):
        return 128, "", f"fatal: weird failure near {TOKEN}"

    monkeypatch.setattr(rk, "_run_git", fake_run_git)
    with pytest.raises(RuntimeError) as exc:
        await manager._clone_repository("o", "r", token=TOKEN)
    assert "weird failure" in str(exc.value) and TOKEN not in str(exc.value)


async def test_failed_clone_leaves_no_partial_directory(manager, monkeypatch, tmp_path):
    async def fake_run_git(args, *, token=None, timeout=60, **_kw):
        dest = tmp_path / "o" / "r"
        (dest / ".git").mkdir(parents=True)  # what git leaves mid-clone
        return 128, "", "fatal: early EOF"

    monkeypatch.setattr(rk, "_run_git", fake_run_git)
    with pytest.raises(RuntimeError):
        await manager._clone_repository("o", "r", token=TOKEN)
    assert not (tmp_path / "o" / "r").exists()


async def test_pull_scrubs_origin_and_sends_token(manager, monkeypatch, tmp_path):
    calls = []

    async def fake_run_git(args, *, token=None, timeout=60, **_kw):
        calls.append((args, token))
        return 0, "", ""

    import app.github_issues as gh
    monkeypatch.setattr(gh, "resolve_github_token", lambda repo: TOKEN)
    monkeypatch.setattr(rk, "_run_git", fake_run_git)
    await manager._pull_repository(tmp_path, "o", "r")
    assert calls[0][0][-3:] == ["set-url", "origin", "https://github.com/o/r.git"]
    assert calls[1] == (["-C", str(tmp_path), "pull"], TOKEN)


async def test_run_git_kills_the_process_on_timeout(monkeypatch):
    import asyncio

    class _Proc:
        pid = 4242
        returncode = None
        killed = False

        async def communicate(self):
            await asyncio.sleep(10)

        def kill(self):
            _Proc.killed = True

        async def wait(self):
            return -9

    async def fake_exec(*a, **k):
        return _Proc()

    def fake_killpg(pid, sig):
        _Proc.killed = True

    monkeypatch.setattr(rk.os, "killpg", fake_killpg, raising=False)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    with pytest.raises(asyncio.TimeoutError):
        await rk._run_git(["status"], timeout=0.05)
    assert _Proc.killed  # by kill() on Windows, by killpg() on POSIX


def test_kill_git_stops_the_whole_group_on_posix(monkeypatch):
    killed = []
    monkeypatch.setattr(rk.os, "killpg", lambda pid, sig: killed.append((pid, sig)), raising=False)
    proc = type("P", (), {"pid": 4242, "kill": lambda self: killed.append("proc")})()
    rk._kill_git(proc, group=True)
    assert killed == [(4242, 9)]
    rk._kill_git(proc, group=False)
    assert killed[-1] == "proc"


def test_kill_git_tolerates_an_exited_process(monkeypatch):
    def gone(pid, sig):
        raise ProcessLookupError

    monkeypatch.setattr(rk.os, "killpg", gone, raising=False)
    rk._kill_git(type("P", (), {"pid": 1})(), group=True)  # no exception


async def test_update_waits_for_a_clone_in_progress(manager, monkeypatch, tmp_path):
    import asyncio

    info = SimpleNamespace(repo_owner="o", repo_name="r", repo_url="https://github.com/o/r",
                           guild_id="1", indexing_mode="full")
    events = []

    async def get_by_id(repo_id):
        return info

    async def fake_pull(path, owner, repo, *, token=None):
        events.append(("pull", token))

    async def fake_index(*a, **k):
        events.append(("index", a[2]))
        return info

    monkeypatch.setattr(manager, "get_repository_by_id", get_by_id, raising=False)
    monkeypatch.setattr(manager, "_pull_repository", fake_pull, raising=False)
    monkeypatch.setattr(manager, "index_repository", fake_index, raising=False)
    monkeypatch.setattr(manager, "_verify_clone_origin", AsyncMock(return_value=True),
                        raising=False)
    (tmp_path / "o" / "r").mkdir(parents=True)

    lock = rk._CLONE_LOCKS.setdefault("o/r", asyncio.Lock())
    await lock.acquire()  # a clone of o/r is running
    task = asyncio.create_task(manager.update_repository(7))
    await asyncio.sleep(0.05)
    assert events == []  # the update waited for the clone
    lock.release()
    await task
    assert events == [("pull", None), ("index", None)]


async def test_run_git_starts_its_own_process_group_on_posix(monkeypatch):
    import asyncio

    seen = {}

    class _Proc:
        pid = 1
        returncode = 0

        async def communicate(self):
            return b"", b""

    async def fake_exec(*a, **k):
        seen.update(k)
        return _Proc()

    monkeypatch.setattr(rk.os, "name", "posix")
    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    await rk._run_git(["status"])
    assert seen.get("start_new_session") is True


def _helper_is_running(pid: int) -> bool:
    """Whether ``pid`` is alive. A zombie (killed, not yet reaped by its
    parent, as in containers whose PID 1 does not reap) counts as stopped."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    try:
        with open(f"/proc/{pid}/stat") as stat:
            # The state field follows the parenthesized command name.
            state = stat.read().rsplit(") ", 1)[1].split()[0]
    except (FileNotFoundError, ProcessLookupError):
        # The process can exit and be reaped between the signal check and
        # the read. Where /proc exists, a missing entry means it has gone.
        return not os.path.isdir("/proc/self")
    except IndexError:
        return True  # unexpected stat format: rely on the signal check alone
    return state != "Z"


@pytest.mark.skipif(os.name != "posix", reason="process groups are POSIX")
async def test_timeout_stops_git_helper_processes(tmp_path):
    """A child git starts (like git-remote-https) dies with it on timeout."""
    import asyncio
    import time

    pidfile = tmp_path / "child.pid"
    alias = f"alias.hang=!sh -c 'sleep 30 & echo $! > {pidfile}; wait'"
    with pytest.raises(asyncio.TimeoutError):
        await rk._run_git(["-C", str(tmp_path), "-c", alias, "hang"], timeout=1)
    child = int(pidfile.read_text().strip())
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if not _helper_is_running(child):
            return
        await asyncio.sleep(0.1)
    pytest.fail(f"helper process {child} outlived the timeout")
