"""The restart and shutdown commands let their reply go out before the
process exits, so the bot bridge's confirmation is sent (#140)."""
from __future__ import annotations

import ast
from pathlib import Path

import app.discord_client as dc

HANDLERS = {
    "admin_restart_cmd": "_do_restart",
    "admin_fast_restart_cmd": "_do_fast_exit",
    "admin_shutdown_cmd": "_do_shutdown",
}


def _functions():
    tree = ast.parse(Path(dc.__file__).read_text(encoding="utf-8"))
    found = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            found.setdefault(node.name, []).append(node)
    wanted = set(HANDLERS) | set(HANDLERS.values())
    # Each name is defined once, so the test reads the right function.
    assert all(len(found[name]) == 1 for name in wanted)
    return {name: found[name][0] for name in wanted}


def _calls_os_exit(nodes) -> bool:
    stack = list(nodes)
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            continue
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr == "_exit"):
            return True
        stack.extend(ast.iter_child_nodes(node))
    return False


def test_the_grace_period_is_short_but_real():
    assert 0.5 <= dc.EXIT_REPLY_GRACE_SECONDS <= 3


def test_no_handler_exits_before_it_returns():
    funcs = _functions()
    for handler in HANDLERS:
        assert not _calls_os_exit(funcs[handler].body), handler


def test_each_exit_task_waits_first():
    funcs = _functions()
    for exit_fn in HANDLERS.values():
        body = funcs[exit_fn].body
        # A graceful exit arms its watchdog first, then waits.
        first = body[1] if exit_fn != "_do_fast_exit" else body[0]
        assert isinstance(first, ast.Expr) and isinstance(first.value, ast.Await), exit_fn
        call = first.value.value
        assert ast.unparse(call) == "_wait_before_exit()", exit_fn


def test_a_second_exit_is_refused_while_one_is_pending():
    import asyncio

    class _Bot:
        _exit_pending = dc.BBSBot._exit_pending

    async def run():
        bot = _Bot()
        assert bot._exit_pending() is False
        gate = asyncio.Event()
        bot._exit_task = asyncio.create_task(gate.wait())
        await asyncio.sleep(0)
        assert bot._exit_pending() is True
        gate.set()
        await bot._exit_task
        assert bot._exit_pending() is False
        bot._exit_reserved = True
        assert bot._exit_pending() is True

    asyncio.run(run())


def test_each_handler_checks_for_a_pending_exit_first():
    funcs = _functions()
    for handler in HANDLERS:
        body = ast.unparse(funcs[handler])
        assert body.index("self._exit_pending()") < body.index("self._start_exit_task("), handler


def test_without_the_bridge_the_exit_waits_the_grace(monkeypatch):
    import asyncio

    slept = []

    async def fake_sleep(seconds):
        slept.append(seconds)

    monkeypatch.setattr(dc.asyncio, "sleep", fake_sleep)
    asyncio.run(dc._wait_before_exit())
    assert slept == [dc.EXIT_REPLY_GRACE_SECONDS]


def test_through_the_bridge_the_exit_waits_for_the_reply():
    import asyncio

    async def run():
        sent = asyncio.Event()
        token = dc._bridge_reply_sent.set(sent)
        try:
            # The exit task is started inside the command, so it inherits it.
            waiter = asyncio.create_task(dc._wait_before_exit())
        finally:
            dc._bridge_reply_sent.reset(token)
        await asyncio.sleep(0.05)
        assert not waiter.done()
        sent.set()
        await asyncio.wait_for(waiter, 1)

    asyncio.run(run())


def test_a_stalled_bridge_reply_does_not_block_the_exit(monkeypatch):
    import asyncio

    monkeypatch.setattr(dc, "EXIT_BRIDGE_REPLY_TIMEOUT_SECONDS", 0.05)

    async def run():
        token = dc._bridge_reply_sent.set(asyncio.Event())
        try:
            await asyncio.wait_for(dc._wait_before_exit(), 1)
        finally:
            dc._bridge_reply_sent.reset(token)

    asyncio.run(run())


def test_the_bridge_signals_once_its_reply_is_sent():
    """The bridge sets the event in a finally after sending its reply."""
    funcs = {n.name: n for n in ast.walk(ast.parse(Path(dc.__file__).read_text(encoding="utf-8")))
             if isinstance(n, ast.AsyncFunctionDef)}
    src = ast.unparse(funcs["_maybe_handle_bot_command_bridge"])
    assert src.index("_bridge_reply_sent.set(reply_sent)") < src.index("_send_bot_bridge_response(")
    assert src.index("_send_bot_bridge_response(") < src.index("reply_sent.set()")


def test_each_handler_reserves_the_exit_before_it_awaits():
    """No await between the pending check and the reservation (#140 review)."""
    funcs = _functions()
    for handler in HANDLERS:
        body = funcs[handler].body
        for i, stmt in enumerate(body):
            if "self._exit_pending()" in ast.unparse(stmt):
                break
        else:
            raise AssertionError(handler)
        nxt = body[i + 1]
        assert ast.unparse(nxt) == "self._exit_reserved = True", handler
        # The reservation is released if the confirmation fails.
        assert "self._exit_reserved = False" in ast.unparse(body[i + 2]), handler


def test_graceful_exits_arm_the_watchdog_before_anything_else():
    """A stalled restart or shutdown still ends (#140 review)."""
    funcs = _functions()
    assert ast.unparse(funcs["_do_shutdown"].body[0]) == "_arm_exit_watchdog(0)"
    restart_first = ast.unparse(funcs["_do_restart"].body[0])
    assert restart_first.startswith("_arm_exit_watchdog(101 if ")


def test_the_watchdog_forces_the_exit_code(monkeypatch):
    started = []

    class FakeTimer:
        def __init__(self, seconds, fn):
            self.seconds, self.fn, self.daemon = seconds, fn, False

        def start(self):
            started.append(self)

    exited = []
    monkeypatch.setattr(dc.threading, "Timer", FakeTimer)
    monkeypatch.setattr(dc.os, "_exit", exited.append)
    dc._arm_exit_watchdog(101)
    (timer,) = started
    assert timer.seconds == dc.EXIT_WATCHDOG_SECONDS
    assert timer.daemon is True
    timer.fn()
    assert exited == [101]
    # The watchdog outlasts the longest wait for the bridge reply.
    assert dc.EXIT_WATCHDOG_SECONDS > dc.EXIT_BRIDGE_REPLY_TIMEOUT_SECONDS


def test_a_failed_exit_task_releases_the_reservation(caplog):
    """An exit task that dies without exiting does not block later exits
    (#140 council)."""
    import asyncio

    class _Bot:
        _exit_pending = dc.BBSBot._exit_pending
        _start_exit_task = dc.BBSBot._start_exit_task

    async def boom():
        raise RuntimeError("cleanup failed")

    async def run():
        bot = _Bot()
        bot._exit_reserved = True
        bot._start_exit_task(boom())
        assert bot._exit_pending() is True
        await asyncio.gather(bot._exit_task, return_exceptions=True)
        await asyncio.sleep(0)  # let the done callback run
        assert bot._exit_reserved is False
        assert bot._exit_pending() is False

    import logging
    with caplog.at_level(logging.ERROR, logger=dc.log.name):
        asyncio.run(run())
    failed = [r for r in caplog.records if "task failed before the process exited" in r.getMessage()]
    assert failed and failed[0].exc_info[0] is RuntimeError
