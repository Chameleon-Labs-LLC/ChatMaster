"""CLI parser smoke tests for main.py.

Covers every invocation form used by the shipped launchers so a parser
change can never again make a bundled launch script fail with an
unrecognized-argument error (Scripts/setup_and_run.sh,
Scripts/setup_and_run.ps1, Scripts/run_headless_loop.ps1).
"""

import sys
import threading
from types import SimpleNamespace

import pytest

import main


@pytest.mark.parametrize(
    ("argv", "expected_scope", "expected_headless"),
    [
        pytest.param([], None, False, id="bare-python-main"),
        pytest.param(["--headless"], None, True, id="setup_and_run-sh-and-ps1"),
        pytest.param(["--headless"], None, True, id="run_headless_loop-default"),
        pytest.param(
            ["--headless", "--scope", "global"], "global", True,
            id="run_headless_loop-GlobalScope",
        ),
        pytest.param(["--scope", "global"], "global", False, id="scope-override-docs"),
        pytest.param(["--scope", "guild"], "guild", False, id="scope-guild"),
    ],
)
def test_parser_accepts_launcher_invocations(argv, expected_scope, expected_headless):
    args = main.build_arg_parser().parse_args(argv)
    assert args.scope == expected_scope
    assert args.headless is expected_headless


def test_parser_rejects_unknown_arguments(capsys):
    with pytest.raises(SystemExit) as excinfo:
        main.build_arg_parser().parse_args(["--no-such-flag"])
    assert excinfo.value.code == 2


async def test_amain_missing_token_returns_nonzero(monkeypatch, tmp_path):
    cfg = SimpleNamespace(
        discord=SimpleNamespace(token="", command_scope="guild", guild_id=None),
        app=SimpleNamespace(log_path=str(tmp_path / "test.log")),
        llm=SimpleNamespace(pool_size=1),
    )
    monkeypatch.setattr(main, "AppConfig", SimpleNamespace(load=lambda path=None: cfg))
    monkeypatch.setattr(main, "setup_logging", lambda path: None)

    import app.llm_pool as llm_pool

    monkeypatch.setattr(llm_pool, "initialize_pool", lambda pool_size=10: None)

    saved_hooks = (sys.excepthook, threading.excepthook, sys.unraisablehook)
    try:
        assert await main.amain() == 1
    finally:
        sys.excepthook, threading.excepthook, sys.unraisablehook = saved_hooks
