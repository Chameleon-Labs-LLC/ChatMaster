"""Compact tool progress (llm.show_tool_progress: false): one progress line
with a running count of lookups instead of a line per tool call and result."""

from __future__ import annotations

import logging

import pytest
import yaml

from app.config import AppConfig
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
