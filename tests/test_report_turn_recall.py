"""A report turn never recalls earlier channel messages (#44).

The recall reads the channel's latest stored messages, whoever wrote them,
and a confirmed chat report's draft may be posted publicly.
"""
from __future__ import annotations

import pytest

from app.discord_client import history_recall_request


@pytest.mark.parametrize("content", [
    "error for Proj: this worked before the update",
    "remember what Bob said? file a bug for Proj",
    "more",
])
def test_report_turn_never_recalls(content):
    assert history_recall_request(content, report_turn=True) == (False, False)


def test_ordinary_turn_still_recalls():
    assert history_recall_request("what did we talk about earlier?", report_turn=False) == (True, False)
    assert history_recall_request("show more", report_turn=False) == (False, True)
    assert history_recall_request("hello there", report_turn=False) == (False, False)


def test_more_needs_a_short_message():
    long = "please continue explaining the thing in a lot more detail than that, thanks"
    assert history_recall_request(long, report_turn=False) == (False, False)


# --- which drafting turns may have seen other people's content -------------

from app.discord_client import REPORT_PUBLIC_SAFE_TOOLS, report_turn_shares_context  # noqa: E402


def test_non_report_turn_is_shared():
    assert report_turn_shares_context([], report_turn=False)
    assert report_turn_shares_context(["create_report"], report_turn=False)


def test_report_turn_with_safe_tools_only_is_not_shared():
    assert not report_turn_shares_context([], report_turn=True)
    assert not report_turn_shares_context(["create_report", "web_search"], report_turn=True)


@pytest.mark.parametrize("tool", [
    "search_channel_messages", "search_thread_messages", "search_support_history",
    "search_codebase", "get_file_content", "read_attachment_content", "some_mcp_tool",
])
def test_report_turn_with_another_tool_is_shared(tool):
    assert tool not in REPORT_PUBLIC_SAFE_TOOLS
    assert report_turn_shares_context(["create_report", tool], report_turn=True)


# --- the report's shared-context mark (fail closed, sticky) -----------------

from types import SimpleNamespace  # noqa: E402

from app.discord_client import note_report_turn_author, note_report_turn_exposure  # noqa: E402


def _session():
    return SimpleNamespace(report_shared_context=False)


@pytest.mark.parametrize("exposure", [
    {"attachments": True},
    {"group_context": True},
    {"legacy_path": True},
    {"tool_names": ["search_channel_messages"]},
])
def test_report_turn_exposure_latches(exposure):
    s = _session()
    note_report_turn_exposure(s, report_turn=True, **exposure)
    assert s.report_shared_context is True


def test_report_turn_from_another_member_latches():
    """A thread's session is shared: a report turn from anyone but the
    member who started the report puts their words in the draft."""
    s = SimpleNamespace(report_shared_context=False, report_starter_id=1)
    note_report_turn_author(s, 1)
    assert s.report_shared_context is False
    note_report_turn_author(s, 2)
    assert s.report_shared_context is True
    note_report_turn_author(s, 1)
    assert s.report_shared_context is True


def test_report_turn_with_no_known_starter_latches():
    s = SimpleNamespace(report_shared_context=False, report_starter_id=None)
    note_report_turn_author(s, 1)
    assert s.report_shared_context is True


def test_combined_exposures_latch_and_group_context_never_clears():
    s = _session()
    note_report_turn_exposure(s, report_turn=True, group_context=True, attachments=True)
    assert s.report_shared_context is True
    note_report_turn_exposure(s, report_turn=True, group_context=False)
    assert s.report_shared_context is True


def test_clean_report_turn_does_not_latch():
    s = _session()
    note_report_turn_exposure(s, report_turn=True, tool_names=["create_report", "web_search"])
    assert s.report_shared_context is False


def test_mark_sticks_across_later_clean_turns():
    s = _session()
    note_report_turn_exposure(s, report_turn=True, attachments=True)
    note_report_turn_exposure(s, report_turn=True, tool_names=["create_report"])
    assert s.report_shared_context is True


def test_non_report_turn_leaves_the_mark_alone():
    s = _session()
    note_report_turn_exposure(s, report_turn=False, attachments=True, legacy_path=True)
    assert s.report_shared_context is False


# ── A code search of a public repository keeps a report eligible ──────────

from app.discord_client import report_exposing_tool_names  # noqa: E402
from app.tool_pipeline import ToolCallRecord  # noqa: E402


def _call(name, public=False, status="success"):
    return ToolCallRecord(name=name, arguments={}, result_status=status, duration_ms=1.0, public_repo_read=public)


def test_public_repo_reads_do_not_count_against_a_public_report():
    calls = [_call("search_codebase", public=True), _call("get_file_content", public=True), _call("create_report")]
    s = SimpleNamespace(report_shared_context=False)
    note_report_turn_exposure(s, report_turn=True, tool_names=report_exposing_tool_names(calls))
    assert s.report_shared_context is False


@pytest.mark.parametrize("calls", [
    [_call("search_codebase", public=False)],                       # restricted or failed read
    [_call("search_codebase", public=True), _call("list_symbols")],  # one restricted read among public ones
    [_call("search_channel_messages", public=True)],                # the flag means nothing on other tools
    [_call("read_attachment_content")],
    [_call("search_codebase", public=True, status="error")],        # a failed read never counts as public
])
def test_other_reads_still_keep_a_report_private(calls):
    s = SimpleNamespace(report_shared_context=False)
    note_report_turn_exposure(s, report_turn=True, tool_names=report_exposing_tool_names(calls))
    assert s.report_shared_context is True


def test_the_reason_a_report_goes_private_is_logged_once(caplog):
    s = SimpleNamespace(report_shared_context=False)
    with caplog.at_level("INFO"):
        note_report_turn_exposure(s, report_turn=True, tool_names=["create_report", "search_channel_messages"])
        note_report_turn_exposure(s, report_turn=True, attachments=True)
    lines = [r.getMessage() for r in caplog.records if "shared context" in r.getMessage()]
    assert len(lines) == 1 and "tools=search_channel_messages" in lines[0]
