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
    ({"has_attachment": True}, "has_attachment"),
    ({"from_dm": True}, "from_dm"),
])
async def test_jev_scores_a_report_a_fixed_rule_keeps_private(kw, reason):
    model = Model(0.05)
    d = await decide(decision_model=model, **kw)
    assert (d.visibility, d.reason) == ("private", reason)
    assert model.calls == 1
    assert d.probabilities and set(d.probabilities.values()) == {0.05}


@pytest.mark.parametrize("kw, reason", [
    ({"text": "token " + "ghp_" + "a" * 36}, "secret_pattern"),
    ({"text": "mail me at someone@example.com"}, "personal_pattern"),
    ({"reporter_names": ["Alice"], "text": "Alice says the bot stops"}, "reporter_name"),
    ({"reporter_choice": "private"}, "reporter_choice"),
    ({"labels": ["security"]}, "security_label"),
])
async def test_what_stays_local_never_reaches_jev(kw, reason):
    model = Model()
    d = await decide(decision_model=model, **kw)
    assert d.reason == reason and model.calls == 0


async def test_restricted_repo_name_never_reaches_jev():
    from app.report_visibility import restricted_repo_names

    model = Model()
    names = restricted_repo_names([{"repo_owner": "o", "repo_name": "SecretThing", "repo_url": ""}])
    d = await decide(text="SecretThing crashes", restricted_names=names, decision_model=model)
    assert d.reason == "restricted_repo" and model.calls == 0


async def test_a_model_failure_under_a_fixed_rule_logs_a_warning(caplog):
    class Broken:
        async def decide(self, state, questions):
            raise RuntimeError("down")

    with caplog.at_level("WARNING"):
        d = await decide(has_attachment=True, decision_model=Broken())
    assert d.reason == "has_attachment"
    levels = {r.levelname for r in caplog.records if "Decision model" in r.getMessage()}
    assert levels == {"WARNING"}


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


def test_report_turn_exposure_also_marks_later_ordinary_turns():
    # Report A takes in an attachment; report B starts clean; a report the
    # model files from an ordinary turn afterwards still stays private.
    s = _session()
    note_report_turn_exposure(s, report_turn=True, attachments=True)
    s.report_shared_context = False  # report B begins
    assert report_draft_shared_context(s, report_turn=True) is False
    assert report_draft_shared_context(s, report_turn=False) is True


def test_another_members_report_turn_marks_later_ordinary_turns():
    from app.discord_client import note_report_turn_author

    s = _session()
    s.report_starter_id = 1
    note_report_turn_author(s, 2)
    assert s.chat_shared_context is True


def test_a_session_without_the_marks_counts_as_shared():
    assert report_draft_shared_context(SimpleNamespace(), report_turn=False) is True
    assert report_draft_shared_context(SimpleNamespace(), report_turn=True) is True


def test_filter_uid_is_set_before_the_history_build_can_fail():
    import inspect

    import app.discord_client as dc

    src = inspect.getsource(dc)
    at = src.index("filter_uid = None if key.thread_id or key.guild_id == 0 else key.user_id")
    after = src[at:at + 400]
    # Assigned outside the try whose failure is only logged.
    assert after.index("if hasattr(message.channel, 'history'):") < after.index("try:")


def test_report_mark_counts_for_an_ordinary_turn_too():
    s = _session()
    s.report_shared_context = True
    assert report_draft_shared_context(s, report_turn=False) is True


@pytest.mark.parametrize("text", [
    "interview me for a report",
    "Can you interview me for a bug report about ChatMaster?",
    "I want to file a report. Interview me.",
    "Interview me for a feature suggestion.",
    "for this report, interview me",
    "For this bug report, please interview me.",
    "interview me for a report about the crash in ChatMaster",
    "help me write up a bug report",
    "draft a feature request for the bot",
    "let's write a github issue",
])
def test_interview_and_write_up_requests_start_a_report(text):
    assert detect_new_report_request(text)


@pytest.mark.parametrize("text", [
    "write a report on the French revolution",
    "interview me about my day",
    "interview me about the issue I had with my landlord",
    "I have an issue, interview me",
    "interview me about my report card",
    "interview me about a report card",
    "for my report card, interview me about my day",
    "for my report card, interview me",
    "for this report on climate, interview me",
    "please don't interview me for a bug report",
    "do not interview me for a report",
    "don't  interview me for a bug report",
    "don\u2019t interview me for a bug report",
    "do not\tinterview me for a report",
    "interview me for a report on my thesis",
    "write a report on the French revolution, then interview me about it",
    "my report card came in",
    "reporting in",
])
def test_other_requests_do_not(text):
    assert not detect_new_report_request(text)


async def _round_trip(mark):
    import json
    import time

    from app.conversation_router import ConversationKey
    from app.discord_client import BBSBot, _Session
    from tests.test_fresh_chat_isolation import _restore_fake

    key = ConversationKey(guild_id=1, channel_id=2, thread_id=None, user_id=3)
    sess = _Session(channel_id=2)
    sess.chat_shared_context = bool(mark)
    saved = {}

    async def set_kv(name, value):
        saved[name] = value

    fake = SimpleNamespace(_sessions={key: sess}, _reaction_profiles={},
                           storage=SimpleNamespace(set_runtime_kv=set_kv))
    await BBSBot._save_runtime_state(fake)
    blob = saved["bot_state"]
    if mark is None:  # a snapshot saved before the mark existed
        state = json.loads(blob)
        for item in state["sessions"]:
            item.pop("chat_shared_context", None)
            item["last_active_at"] = time.time()
        blob = json.dumps(state)
    restored = _restore_fake(blob)
    await BBSBot._restore_runtime_state(restored)
    return restored._sessions[key].chat_shared_context


@pytest.mark.parametrize("mark, expected", [(False, False), (True, True), (None, True)])
async def test_session_snapshot_round_trips_the_chat_mark(mark, expected):
    assert await _round_trip(mark) is expected


def test_a_new_report_carries_the_old_reports_exposure_to_the_chat_mark():
    import inspect

    import app.discord_client as dc

    src = inspect.getsource(dc)
    at = src.index("if decision.begin_report:")
    block = src[at:at + 800]
    assert block.index("note_chat_turn_exposure(s, earlier_report=True)") < block.index(
        "s.report_shared_context = False")


async def test_a_restored_report_mark_sets_the_chat_mark():
    import json
    import time

    from app.conversation_router import ConversationKey
    from app.discord_client import BBSBot, _Session
    from tests.test_fresh_chat_isolation import _restore_fake

    key = ConversationKey(guild_id=1, channel_id=2, thread_id=None, user_id=3)
    sess = _Session(channel_id=2)
    sess.report_shared_context = True
    saved = {}

    async def set_kv(name, value):
        saved[name] = value

    fake = SimpleNamespace(_sessions={key: sess}, _reaction_profiles={},
                           storage=SimpleNamespace(set_runtime_kv=set_kv))
    await BBSBot._save_runtime_state(fake)
    state = json.loads(saved["bot_state"])
    for item in state["sessions"]:
        item["last_active_at"] = time.time()
    restored = _restore_fake(json.dumps(state))
    await BBSBot._restore_runtime_state(restored)
    assert restored._sessions[key].chat_shared_context is True
