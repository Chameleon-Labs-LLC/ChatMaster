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
    return {node.name: node for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}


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
        first = funcs[exit_fn].body[0]
        assert isinstance(first, ast.Expr) and isinstance(first.value, ast.Await), exit_fn
        call = first.value.value
        assert ast.unparse(call) == "asyncio.sleep(EXIT_REPLY_GRACE_SECONDS)", exit_fn
