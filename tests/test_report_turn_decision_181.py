"""Ops #181 follow-ups: the start-of-turn report decision as a pure helper
(item 4), and /report hidden from the reply when chat refuses (item 3)."""
from __future__ import annotations

import inspect

import pytest

from app.message_intent import decide_report_turn

A, B = 1, 2


def _d(**kw):
    base = dict(in_report=False, starter_id=None, author_id=A, requested=False,
                blocked=None, starts_new=False)
    base.update(kw)
    return decide_report_turn(**base)


def test_ordinary_chat_is_not_a_report_turn():
    d = _d()
    assert not (d.leave_report or d.begin_report or d.replaces_report or d.in_report
                or d.is_report_context or d.report_refused_turn)


def test_a_request_starts_a_report():
    d = _d(requested=True)
    assert d.begin_report and d.in_report and d.is_report_context
    assert not d.replaces_report and not d.report_refused_turn


def test_please_file_it_continues_the_active_report():
    d = _d(in_report=True, starter_id=A, requested=True, starts_new=False)
    assert not d.begin_report and not d.replaces_report
    assert d.in_report and d.is_report_context


def test_a_new_project_replaces_the_active_report():
    d = _d(in_report=True, starter_id=A, requested=True, starts_new=True)
    assert d.begin_report and d.replaces_report and d.in_report


def test_a_reply_inside_a_report_is_a_report_turn():
    d = _d(in_report=True, starter_id=B, author_id=A)
    assert d.is_report_context and d.in_report and not d.begin_report


@pytest.mark.parametrize("why", ["limited", "unknown"])
def test_a_refused_request_is_ordinary_chat(why):
    d = _d(requested=True, blocked=why)
    assert d.report_refused_turn
    assert not (d.begin_report or d.in_report or d.is_report_context or d.leave_report)


@pytest.mark.parametrize("why", ["limited", "unknown"])
def test_a_refused_starter_leaves_their_report(why):
    d = _d(in_report=True, starter_id=A, blocked=why)
    assert d.leave_report and d.report_refused_turn
    assert not (d.in_report or d.is_report_context or d.begin_report)


def test_a_refused_starter_asking_again_does_not_restart_it():
    d = _d(in_report=True, starter_id=A, requested=True, blocked="limited", starts_new=True)
    assert d.leave_report and not d.begin_report and not d.in_report


def test_a_refused_member_in_someone_elses_report_stays_in_it():
    """A shared thread: B's report goes on; A's reply is refused but the
    session stays in B's report."""
    d = _d(in_report=True, starter_id=B, author_id=A, blocked="unknown")
    assert not d.leave_report and d.report_refused_turn
    assert d.in_report and d.is_report_context and not d.begin_report


def test_a_refused_turn_hides_report_from_the_reply():
    from app.discord_client import BBSBot

    src = inspect.getsource(BBSBot)
    # PR 128: read once, before any prompt text is built.
    at = src.index("hidden_commands: set[str] = self._hidden_commands_for_message(message)")
    tail = src[at:src.index("get_command_awareness_prompt(", at)]
    assert 'if report_blocked:' in tail
    assert 'hidden_commands = set(hidden_commands) | {"report"}' in tail
    # Outside the cached-member branch, at the level of the read itself: an
    # uncached member is refused too.
    def indent(pos):
        start = src.rfind("\n", 0, pos) + 1
        return pos - start
    assert indent(at + tail.index("if report_blocked:")) == indent(at)

def test_the_reply_filter_drops_report_lines_when_hidden():
    from app.command_validator import filter_unauthorized_commands

    out = filter_unauthorized_commands(
        "Sure!\nUse /report bug to file it.\nAnything else?",
        is_admin=False, is_moderator=False, hidden={"report"})
    assert "/report" not in out and "Sure!" in out and "Anything else?" in out
