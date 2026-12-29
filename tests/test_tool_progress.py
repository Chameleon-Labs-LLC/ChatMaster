"""Compact tool progress (llm.show_tool_progress: false): one progress line
with a running count of lookups instead of a line per tool call and result."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import yaml

import app.discord_client as discord_client_module
from app.config import AppConfig
from app.discord_client import BBSBot
from app.storage import Storage
from app.tool_pipeline import AgentLoopResult, ToolResult
from app.tool_progress import record_tool_lookup, tool_progress_summary


# ── summary line ──────────────────────────────────────────────────────────


def test_first_lookup_has_no_count():
    assert tool_progress_summary(1) == "🔎 Looking things up"


def test_later_lookups_show_the_count():
    assert tool_progress_summary(2) == "🔎 Looking things up (2 lookups)"
    assert tool_progress_summary(7) == "🔎 Looking things up (7 lookups)"


def test_first_lookup_appends_one_line():
    entries = ["🧠 Loaded relevant conversation context"]
    index = record_tool_lookup(entries, None, 1)
    assert index == 1
    assert entries == ["🧠 Loaded relevant conversation context", "🔎 Looking things up"]


def test_later_lookups_rewrite_the_same_line_in_place():
    entries = []
    index = record_tool_lookup(entries, None, 1)
    entries.append("📝 another step's line")
    index = record_tool_lookup(entries, index, 2)
    index = record_tool_lookup(entries, index, 3)
    assert index == 0
    assert entries == ["🔎 Looking things up (3 lookups)", "📝 another step's line"]


def test_an_index_that_no_longer_fits_appends_instead_of_raising():
    entries = ["only line"]
    index = record_tool_lookup(entries, 5, 2)
    assert index == 1
    assert entries[-1] == "🔎 Looking things up (2 lookups)"


# ── finished message ──────────────────────────────────────────────────────


def _bot(show_tool_progress):
    bot = object.__new__(BBSBot)
    bot.cfg = SimpleNamespace(llm=SimpleNamespace(show_tool_progress=show_tool_progress))
    return bot


def test_false_leaves_out_the_finished_title_and_keeps_elapsed():
    message = _bot(False)._build_progress_message(
        phrase="💻 Give me a moment...",
        entries=["🔎 Looking things up (3 lookups)"],
        done=True,
        elapsed_seconds=4.2,
    )
    assert message.splitlines() == [
        "💻 Give me a moment...",
        "**Progress**",
        "• 🔎 Looking things up (3 lookups)",
        "Elapsed: 4.20s",
    ]


def test_false_still_shows_why_a_run_stopped():
    message = _bot(False)._build_progress_message(
        phrase=None, entries=["⏱️ Timed out while waiting for the model"], done=True
    )
    assert message.splitlines() == ["**Progress**", "• ⏱️ Timed out while waiting for the model"]


@pytest.mark.parametrize("show, count", [(True, 1), (False, 0)])
def test_finished_title_follows_the_setting_when_the_message_is_trimmed(show, count):
    entries = [f"step {i} " + "x" * 300 for i in range(12)]
    message = _bot(show)._build_progress_message(
        phrase="💻 Thinking...", entries=entries, done=True, elapsed_seconds=4.2
    )
    assert len(message) <= 1900
    assert message.count("finished this run") == count
    assert message.endswith("Elapsed: 4.20s")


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


def test_default_lists_every_tool_call(tmp_path):
    assert _load(tmp_path).llm.show_tool_progress is True


def test_false_turns_on_the_compact_line(tmp_path):
    assert _load(tmp_path, "  show_tool_progress: false\n").llm.show_tool_progress is False


@pytest.mark.parametrize("line", ['  show_tool_progress: "false"\n', "  show_tool_progress: 0\n"])
def test_non_boolean_value_logs_error_and_keeps_default(tmp_path, caplog, line):
    with caplog.at_level(logging.ERROR, logger="app.config"):
        cfg = _load(tmp_path, line)
    assert cfg.llm.show_tool_progress is True
    assert any("show_tool_progress" in r.getMessage() for r in caplog.records)


def test_example_config_documents_the_key():
    with open("config.example.yaml", encoding="utf-8") as fh:
        llm = yaml.safe_load(fh)["llm"]
    assert llm["show_tool_progress"] is True


# ── a whole chat turn through on_message ──────────────────────────────────


async def _progress_after_a_turn(tmp_path, monkeypatch, setting, *, fail=False):
    """Run one turn with two tool calls; return the last progress message."""
    # A turn reads the model catalog; don't let it sync (network, tracked file).
    monkeypatch.setattr("app.llm_models._auto_sync_attempted", True)
    st = Storage(str(tmp_path / "t.db"))
    await st.init()
    bot = BBSBot(
        _load(tmp_path, f"  show_tool_progress: {setting}\n  thinking_delay_seconds: 0\n"), st
    )
    bot._connection.user = SimpleNamespace(
        id=999, display_name="CM", name="CM", mention="<@999>", bot=True
    )
    bot.help_entries = {}
    progress = SimpleNamespace(id=9001, content="💻 Working on it...", edit=AsyncMock(), delete=AsyncMock())
    monkeypatch.setattr(bot, "_send_thinking_message", AsyncMock(return_value=progress))

    class _Loop:
        def __init__(self, *, on_tool_start, on_tool_end, **_kwargs):
            self.start, self.end = on_tool_start, on_tool_end

        async def run(self, **_kwargs):
            for query in ("one", "two"):
                await self.start("search_codebase", {"query": query})
                await self.end("search_codebase", {"query": query}, ToolResult(content="found", status="success"))
            if fail:
                raise RuntimeError("model down")
            return AgentLoopResult(
                text="the reply", deferred_actions=[], iterations=1, tool_calls_made=[]
            )

    monkeypatch.setattr(discord_client_module, "AgentLoop", _Loop)

    @asynccontextmanager
    async def typing():
        yield

    channel = SimpleNamespace(
        id=555, name="dm", typing=typing,
        send=AsyncMock(return_value=SimpleNamespace(id=9002, edit=AsyncMock(), delete=AsyncMock())),
    )
    author = SimpleNamespace(id=200, bot=False, name="m", display_name="m", mention="<@200>")
    message = SimpleNamespace(
        id=7001, author=author, mentions=[bot._connection.user], guild=None, channel=channel,
        content="<@999> where is the parser?", attachments=[], reference=None, stickers=[],
        embeds=[], reply=AsyncMock(), jump_url="x", created_at=None, type=None,
    )
    try:
        await bot.on_message(message)
    finally:
        await st.close_all_connections(checkpoint=False)
    return progress.edit.await_args.kwargs["content"]


async def test_a_turn_with_false_ends_on_the_lookup_line_and_elapsed(tmp_path, monkeypatch):
    content = await _progress_after_a_turn(tmp_path, monkeypatch, "false")
    lines = content.splitlines()
    assert lines[:3] == ["💻 Working on it...", "**Progress**", "• 🔎 Looking things up (2 lookups)"]
    assert len(lines) == 4 and lines[3].startswith("Elapsed: ")


async def test_a_turn_with_true_keeps_every_line(tmp_path, monkeypatch):
    content = await _progress_after_a_turn(tmp_path, monkeypatch, "true")
    assert content.count("Tool call:") == 2 and content.count("Tool result:") == 2
    assert "• ✍️ Finalizing response" in content
    assert "✅ **ChatMaster finished this run.**" in content


async def test_a_failed_turn_with_false_ends_on_the_error(tmp_path, monkeypatch):
    content = await _progress_after_a_turn(tmp_path, monkeypatch, "false", fail=True)
    assert content.splitlines()[-1] == "• ⚠️ Error (RuntimeError)"
