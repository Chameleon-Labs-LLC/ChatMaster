"""Jev evaluates every report; ordinary chat turns are judged on what they
actually took in; interview requests start report mode (2026-12-30)."""
from types import SimpleNamespace

import pytest

from app.discord_client import (
    note_chat_turn_exposure,
    note_report_turn_exposure,
    report_draft_shared_context,
)
from app.message_intent import detect_new_report_request
from app.report_visibility import ReportTarget, decide_report_visibility

PUBLIC = ReportTarget(repo="o/pub", public=True, private_repo="o/priv")


class Model:
    def __init__(self, value=0.0):
        self.value, self.calls = value, 0

    async def decide(self, state, questions):
        self.calls += 1
        return {n: self.value for n in questions}


async def decide(**kw):
    args = dict(
        target=PUBLIC, text="The bot stops answering", reporter_choice=None, labels=[],
        has_attachment=False, from_dm=False, from_thread=False, can_ask_consent=True,
        decision_model=Model(0.05),
    )
    args.update(kw)
    return await decide_report_visibility(**args)


@pytest.mark.parametrize("kw, reason", [
    ({"from_thread": True}, "shared_context"),
    ({"can_ask_consent": False}, "no_consent"),
    ({"reporter_choice": "private"}, "reporter_choice"),
    ({"labels": ["security"]}, "security_label"),
    ({"has_attachment": True}, "has_attachment"),
    ({"from_dm": True}, "from_dm"),
    ({"reporter_names": ["Alice"], "text": "Alice says the bot stops"}, "reporter_name"),
])
async def test_jev_scores_a_report_a_fixed_rule_keeps_private(kw, reason):
    model = Model(0.05)
    d = await decide(decision_model=model, **kw)
    assert (d.visibility, d.reason) == ("private", reason)
    assert model.calls == 1
    assert d.probabilities and set(d.probabilities.values()) == {0.05}


async def test_secrets_never_reach_jev():
    model = Model()
    d = await decide(text="token " + "ghp_" + "a" * 36, decision_model=model)
    assert d.reason == "secret_pattern" and model.calls == 0


async def test_private_target_is_not_sent_to_jev():
    model = Model()
    d = await decide(target=ReportTarget("o/r", False, None), decision_model=model)
    assert d.reason == "target_private" and model.calls == 0


async def test_a_fixed_rule_outranks_a_model_failure():
    d = await decide(from_thread=True, decision_model=None)
    assert d.reason == "shared_context"


def _session():
    return SimpleNamespace(report_shared_context=False, chat_shared_context=False)


def test_clean_ordinary_turns_leave_the_draft_to_jev():
    s = _session()
    note_report_turn_exposure(s, report_turn=False, tool_names=("create_report", "web_search"))
    assert report_draft_shared_context(s, report_turn=False) is False


@pytest.mark.parametrize("kw", [
    {"attachments": True}, {"group_context": True}, {"legacy_path": True},
    {"tool_names": ("read_channel_messages",)},
])
def test_ordinary_turn_exposure_latches_the_chat_mark(kw):
    s = _session()
    note_report_turn_exposure(s, report_turn=False, **kw)
    assert s.chat_shared_context is True and s.report_shared_context is False
    assert report_draft_shared_context(s, report_turn=False) is True
    # A report turn uses its own isolated history.
    assert report_draft_shared_context(s, report_turn=True) is False


def test_chat_mark_from_other_sources():
    s = _session()
    note_chat_turn_exposure(s, channel_search=True)
    assert report_draft_shared_context(s, report_turn=False) is True


def test_report_mark_counts_for_an_ordinary_turn_too():
    s = _session()
    s.report_shared_context = True
    assert report_draft_shared_context(s, report_turn=False) is True


@pytest.mark.parametrize("text", [
    "interview me for a report",
    "Can you interview me for a bug report about ChatMaster?",
    "I want to file a report. Interview me.",
    "help me write up a bug report",
    "draft a feature request for the bot",
    "let's write a github issue",
])
def test_interview_and_write_up_requests_start_a_report(text):
    assert detect_new_report_request(text)


@pytest.mark.parametrize("text", [
    "write a report on the French revolution",
    "interview me about my day",
    "my report card came in",
    "reporting in",
])
def test_other_requests_do_not(text):
    assert not detect_new_report_request(text)


def test_session_snapshot_keeps_the_chat_mark():
    import inspect

    import app.discord_client as dc

    src = inspect.getsource(dc)
    assert '"chat_shared_context": bool(sess.chat_shared_context)' in src
    assert 'item.get("chat_shared_context", True)' in src
