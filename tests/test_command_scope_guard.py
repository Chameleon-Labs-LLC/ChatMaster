"""Guild command scope with no guild id stops startup (public issue 48).

Before, startup quietly published every command to every server.
"""
import logging
import sys
import threading
from types import SimpleNamespace

import pytest

import main
from app.config import command_scope_problem


@pytest.mark.parametrize("scope, guild_id", [
    ("guild", 0), ("guild", None), (None, 0), ("", None), ("Guild ", 0),
])
def test_guild_scope_without_id_is_a_problem(scope, guild_id):
    problem = command_scope_problem(scope, guild_id)
    assert problem and "guild_id is not set" in problem and "--scope global" in problem


@pytest.mark.parametrize("scope, guild_id", [
    ("guild", 1234), ("global", 0), ("GLOBAL", None), (None, 99),
])
def test_usable_scopes(scope, guild_id):
    assert command_scope_problem(scope, guild_id) is None


def test_unknown_scope_is_a_problem():
    assert "not 'guild' or 'global'" in command_scope_problem("everywhere", 1234)


def _run_amain(monkeypatch, cfg, **kwargs):
    started = []

    async def fake_start(c):
        started.append(c)

    monkeypatch.setattr(main, "AppConfig", SimpleNamespace(load=lambda path=None: cfg))
    monkeypatch.setattr(main, "setup_logging", lambda path: None)
    monkeypatch.setattr(main, "start_discord_bot", fake_start)
    import app.llm_pool as llm_pool
    monkeypatch.setattr(llm_pool, "initialize_pool", lambda pool_size=10: None)
    saved = (sys.excepthook, threading.excepthook, sys.unraisablehook)
    return started, saved


def _cfg(tmp_path, scope="guild", guild_id=0):
    return SimpleNamespace(
        discord=SimpleNamespace(token="t", command_scope=scope, guild_id=guild_id),
        app=SimpleNamespace(log_path=str(tmp_path / "test.log")),
        llm=SimpleNamespace(pool_size=1),
    )


async def test_amain_refuses_guild_scope_without_id(monkeypatch, tmp_path, caplog):
    started, saved = _run_amain(monkeypatch, _cfg(tmp_path))
    try:
        with caplog.at_level(logging.ERROR):
            assert await main.amain() == 1
    finally:
        sys.excepthook, threading.excepthook, sys.unraisablehook = saved
    assert started == []
    assert "guild_id is not set" in caplog.text


async def test_amain_scope_override_global_still_runs(monkeypatch, tmp_path):
    started, saved = _run_amain(monkeypatch, _cfg(tmp_path))
    try:
        assert await main.amain(scope_override="global") == 0
    finally:
        sys.excepthook, threading.excepthook, sys.unraisablehook = saved
    assert len(started) == 1


def test_null_scope_loads_as_guild(tmp_path):
    import yaml
    from pathlib import Path
    from app.config import AppConfig
    data = yaml.safe_load((Path(__file__).resolve().parents[1] / "config.example.yaml").read_text(encoding="utf-8"))
    data["discord"]["command_scope"] = None
    data["discord"]["guild_id"] = 5
    cfg_file = tmp_path / "c.yaml"
    cfg_file.write_text(yaml.safe_dump(data), encoding="utf-8")
    cfg = AppConfig.load(str(cfg_file))
    assert cfg.discord.command_scope == "guild"


def test_relay_warning_when_enabled_without_channel(caplog):
    from app.discord_client import BBSBot
    bot = SimpleNamespace(report_automation=SimpleNamespace(
        enabled=True, relay_channel_id=0, relay_thread_id=None))
    with caplog.at_level(logging.WARNING):
        BBSBot._log_report_automation_config(bot)
    assert "relay_channel_id is not set" in caplog.text
    caplog.clear()
    bot.report_automation.relay_channel_id = 77
    BBSBot._log_report_automation_config(bot)
    assert "relay_channel_id" not in caplog.text


class _Tree:
    """Just enough of discord.app_commands.CommandTree."""

    def __init__(self, global_cmds=(), guild_cmds=()):
        self.cmds = {None: list(global_cmds), "g": list(guild_cmds)}
        self.synced = []

    def _key(self, guild):
        return None if guild is None else "g"

    def get_commands(self, guild=None):
        return list(self.cmds[self._key(guild)])

    def copy_global_to(self, guild):
        self.cmds["g"] = list(self.cmds[None])

    def clear_commands(self, guild=None):
        self.cmds[self._key(guild)] = []

    async def sync(self, guild=None):
        cmds = list(self.cmds[self._key(guild)])
        self.synced.append((self._key(guild), len(cmds)))
        return cmds


def _bot(scope, guild_id, tree):
    return SimpleNamespace(
        cfg=SimpleNamespace(discord=SimpleNamespace(command_scope=scope, guild_id=guild_id)),
        tree=tree,
    )


async def test_resync_guild_scope_keeps_server_commands():
    from app.discord_client import BBSBot
    tree = _Tree(guild_cmds=["a", "b", "c"])  # after startup: global already cleared
    count, scope = await BBSBot._resync_commands(_bot("guild", 1234, tree))
    assert (count, scope) == (3, "guild")
    assert tree.synced == [("g", 3), (None, 0)]


async def test_resync_guild_scope_copies_global_commands_first():
    from app.discord_client import BBSBot
    tree = _Tree(global_cmds=["a", "b"])
    count, _ = await BBSBot._resync_commands(_bot("guild", 1234, tree))
    assert count == 2 and tree.synced[0] == ("g", 2)


async def test_resync_global_scope_clears_server_copies():
    from app.discord_client import BBSBot
    tree = _Tree(global_cmds=["a", "b"], guild_cmds=["a"])
    count, scope = await BBSBot._resync_commands(_bot("global", 1234, tree))
    assert (count, scope) == (2, "global")
    assert tree.synced == [(None, 2), ("g", 0)]


async def test_resync_refuses_guild_scope_without_id():
    from app.discord_client import BBSBot
    tree = _Tree(global_cmds=["a"])
    with pytest.raises(RuntimeError, match="guild_id is not set"):
        await BBSBot._resync_commands(_bot("guild", 0, tree))
    assert tree.synced == []
