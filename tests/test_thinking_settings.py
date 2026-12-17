"""Thinking-message settings: user choice over the bot-wide config default
(ChatMaster-ops#159)."""

from __future__ import annotations

import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import yaml

from app.config import AppConfig
from app.discord_client import BBSBot
from app.thinking_settings import clamp_delay, default_thinking, resolve_thinking


def _llm(enabled=True, delay=1.0):
    return SimpleNamespace(thinking_messages_enabled=enabled, thinking_delay_seconds=delay)


# ── resolver ──────────────────────────────────────────────────────────────


def test_no_user_row_follows_config_default_off():
    assert resolve_thinking({}, _llm(False, 0.0)) == (False, 0.0)


def test_no_user_row_follows_config_default_on():
    assert resolve_thinking({}, _llm(True, 2.5)) == (True, 2.5)


def test_user_choice_wins_over_config():
    opts = {"thinking_enabled": "1", "thinking_delay": "3"}
    assert resolve_thinking(opts, _llm(False, 0.0)) == (True, 3.0)
    assert resolve_thinking({"thinking_enabled": "0"}, _llm(True, 1.0)) == (False, 1.0)


def test_user_delay_of_zero_is_kept():
    assert resolve_thinking({"thinking_delay": "0"}, _llm(True, 2.0)) == (True, 0.0)


@pytest.mark.parametrize("raw", ["abc", "", "nan", "inf", None])
def test_unusable_user_delay_falls_back_to_config(raw):
    assert resolve_thinking({"thinking_delay": raw}, _llm(True, 2.0)) == (True, 2.0)


def test_unknown_enabled_value_falls_back_to_config():
    assert resolve_thinking({"thinking_enabled": "maybe"}, _llm(False, 1.0))[0] is False


def test_user_delay_is_clamped():
    assert resolve_thinking({"thinking_delay": "99"}, _llm())[1] == 10.0
    assert resolve_thinking({"thinking_delay": "-4"}, _llm())[1] == 0.0


def test_none_options_and_missing_config_use_built_in():
    assert resolve_thinking(None, None) == (True, 1.0)
    assert default_thinking(SimpleNamespace()) == (True, 1.0)


def test_clamp_delay_bounds():
    assert clamp_delay(-1) == 0.0
    assert clamp_delay(0.25) == 0.25
    assert clamp_delay(12) == 10.0


# ── config loading ────────────────────────────────────────────────────────

_BASE = """
discord:
  token: "file_token"
  guild_id: 1
  presence_role_filter: []
  board_channel_ids: []
app:
  db_path: "xyz.sqlite3"
  log_path: "x.log"
  theme:
    font_mono: "mono"
    base_bg: "#000"
    base_fg: "#fff"
    accent1: "#0ff"
    accent2: "#f0f"
llm:
  admin_user_ids: []
"""


def _load(tmp_path, extra=""):
    path = tmp_path / "cfg.yaml"
    path.write_text(_BASE + extra, encoding="utf-8")
    return AppConfig.load(str(path))


def test_config_defaults_when_absent(tmp_path):
    cfg = _load(tmp_path)
    assert cfg.llm.thinking_messages_enabled is True
    assert cfg.llm.thinking_delay_seconds == 1.0


def test_config_values_parsed_and_zero_delay_allowed(tmp_path):
    cfg = _load(tmp_path, "  thinking_messages_enabled: false\n  thinking_delay_seconds: 0\n")
    assert cfg.llm.thinking_messages_enabled is False
    assert cfg.llm.thinking_delay_seconds == 0.0


def test_config_delay_above_ten_is_capped(tmp_path):
    cfg = _load(tmp_path, "  thinking_delay_seconds: 30\n")
    assert cfg.llm.thinking_delay_seconds == 10.0


@pytest.mark.parametrize(
    "line, field, expected",
    [
        ('  thinking_messages_enabled: "false"\n', "thinking_messages_enabled", True),
        ("  thinking_messages_enabled: 0\n", "thinking_messages_enabled", True),
        ("  thinking_delay_seconds: -1\n", "thinking_delay_seconds", 1.0),
        ('  thinking_delay_seconds: "2"\n', "thinking_delay_seconds", 1.0),
        ("  thinking_delay_seconds: true\n", "thinking_delay_seconds", 1.0),
        ("  thinking_delay_seconds: .nan\n", "thinking_delay_seconds", 1.0),
    ],
)
def test_bad_config_values_log_error_and_use_built_in(tmp_path, caplog, line, field, expected):
    with caplog.at_level(logging.ERROR, logger="app.config"):
        cfg = _load(tmp_path, line)
    assert getattr(cfg.llm, field) == expected
    assert any(field in r.getMessage() for r in caplog.records)


def test_example_config_documents_both_keys():
    # The example has placeholder Discord ids, so read its llm section directly.
    with open("config.example.yaml", encoding="utf-8") as fh:
        llm = yaml.safe_load(fh)["llm"]
    assert llm["thinking_messages_enabled"] is True
    assert llm["thinking_delay_seconds"] == 1.0


# ── bot helper (on_message call site) ─────────────────────────────────────


def _bot(storage, llm):
    bot = object.__new__(BBSBot)
    bot.storage = storage
    bot.cfg = SimpleNamespace(llm=llm)
    return bot


@pytest.mark.asyncio
async def test_settings_for_user_uses_their_row():
    storage = SimpleNamespace(get_user_options=AsyncMock(return_value={"thinking_enabled": "1"}))
    bot = _bot(storage, _llm(False, 0.0))
    assert await bot._thinking_settings_for(7, 42) == (True, 0.0)
    storage.get_user_options.assert_awaited_once_with(7, 42)


@pytest.mark.asyncio
async def test_read_failure_uses_default_and_logs(caplog):
    """A failed read must not force messages on over the default; it logs."""
    storage = SimpleNamespace(get_user_options=AsyncMock(side_effect=RuntimeError("db locked")))
    bot = _bot(storage, _llm(False, 0.0))
    with caplog.at_level(logging.ERROR):
        result = await bot._thinking_settings_for(7, None)
    assert result == (False, 0.0)
    assert any("thinking-message options" in r.getMessage() for r in caplog.records)
