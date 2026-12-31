"""Jev evaluates every report; ordinary chat turns are judged on what they
actually took in; interview requests start report mode (2026-12-30)."""
import json
import time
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
    # Other people's words or restricted content reached the draft: they never
    # agreed to an outside service (current default, pending Leland's answer).
    ({"from_thread": True}, "shared_context"),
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
    "There is no workaround. Interview me for a bug report.",
    "Nothing else helped, not even a restart! Interview me for a report.",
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
    "dont interview me for a bug report",
    "don't ever interview me for a bug report",
    "please, do not, ever, interview me for a report",
    "no need to interview me for a bug report",
    "don't. interview me for a bug report",
    "don't, for any reason at all, interview me for a bug report",
    "interview me for a report on my thesis",
    "write a report on the French revolution, then interview me about it",
    "my report card came in",
    "reporting in",
])
def test_other_requests_do_not(text):
    assert not detect_new_report_request(text)


async def _round_trip(mark, *, stored_after=False, snapshot_id=True):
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

    async def max_id():
        if not snapshot_id:
            raise RuntimeError("storage closed")
        return 41

    fake = SimpleNamespace(_sessions={key: sess}, _reaction_profiles={},
                           storage=SimpleNamespace(set_runtime_kv=set_kv, max_llm_message_id=max_id))
    await BBSBot._save_runtime_state(fake)
    blob = saved["bot_state"]
    if mark is None:  # a snapshot saved before the mark existed
        state = json.loads(blob)
        for item in state["sessions"]:
            item.pop("chat_shared_context", None)
            item["last_active_at"] = time.time()
        blob = json.dumps(state)
    restored = _restore_fake(blob)
    after_calls = []

    async def llm_messages_after(**kw):
        after_calls.append(kw)
        return stored_after

    restored.storage.llm_messages_after = llm_messages_after
    await BBSBot._restore_runtime_state(restored)
    if mark is False and snapshot_id:
        (call,) = after_calls
        assert call["after_id"] == 41 and call["scope_id"] == 1
        assert call["conversation_id"] == f"1:2:0:3#{sess.instance_id}"
    return restored._sessions[key].chat_shared_context


@pytest.mark.parametrize("mark, expected", [(False, False), (True, True), (None, True)])
async def test_session_snapshot_round_trips_the_chat_mark(mark, expected):
    assert await _round_trip(mark) is expected


async def test_a_reply_stored_after_the_snapshot_counts_as_exposure():
    # A turn still running at the snapshot latched its mark after the copy
    # and stored its reply under a higher row id: fail closed.
    assert await _round_trip(False, stored_after=True) is True


async def test_a_snapshot_without_the_last_message_id_fails_closed():
    assert await _round_trip(False, snapshot_id=False) is True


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

    async def max_id():
        return 41

    async def nothing_after(**kw):
        return False  # only the saved report mark can set the chat mark

    fake = SimpleNamespace(_sessions={key: sess}, _reaction_profiles={},
                           storage=SimpleNamespace(set_runtime_kv=set_kv, max_llm_message_id=max_id))
    await BBSBot._save_runtime_state(fake)
    state = json.loads(saved["bot_state"])
    assert state["sessions"][0]["chat_shared_context"] is False
    for item in state["sessions"]:
        item["last_active_at"] = time.time()

    async def restore(state):
        restored = _restore_fake(json.dumps(state))
        restored.storage.llm_messages_after = nothing_after
        await BBSBot._restore_runtime_state(restored)
        return restored._sessions[key].chat_shared_context

    assert await restore(state) is True
    # The same snapshot without the report mark restores clean, so the
    # assertion above rests on the report mark alone.
    for item in state["sessions"]:
        item["report_shared_context"] = False
    assert await restore(state) is False


async def test_storage_tells_a_row_stored_after_the_snapshot(tmp_path):
    from app.storage import Storage

    store = Storage(str(tmp_path / "t.db"))
    await store.init()
    try:
        await store.log_llm_message(
            session_id=None, scope_id=1, channel_id=2, user_id=3, role="user",
            content="hi", conversation_id="1:2:0:3#a",
        )
        last = await store.max_llm_message_id()
        assert last > 0
        assert not await store.llm_messages_after(scope_id=1, conversation_id="1:2:0:3#a", after_id=last)
        await store.log_llm_message(
            session_id=None, scope_id=1, channel_id=2, user_id=3, role="assistant",
            content="hello", conversation_id="1:2:0:3#a",
        )
        assert await store.llm_messages_after(scope_id=1, conversation_id="1:2:0:3#a", after_id=last)
        # Another server's conversation is not counted.
        assert not await store.llm_messages_after(scope_id=9, conversation_id="1:2:0:3#a", after_id=last)
    finally:
        await store.close_all_connections()


def test_the_reporter_and_server_have_no_default():
    # A caller that forgets them would skip the reporter-name and the
    # server-restricted-name checks silently (council, PR 166).
    import inspect

    from app.discord_client import BBSBot

    for fn in (BBSBot._decide_report, BBSBot._decide_and_file_report):
        params = inspect.signature(fn).parameters
        names = ("reporter", "guild_id") if fn is BBSBot._decide_report else ("reporter",)
        for name in names:
            assert params[name].kind is inspect.Parameter.KEYWORD_ONLY
            assert params[name].default is inspect.Parameter.empty, (fn.__name__, name)


def test_restricted_repository_content_in_the_session_marks_any_draft():
    s = _session()
    s.restricted_repos = {("acme/secret", 1, "read")}
    assert report_draft_shared_context(s, report_turn=False) is True
    assert report_draft_shared_context(s, report_turn=True) is True


async def test_a_turn_finishing_during_the_snapshot_keeps_its_exposure(tmp_path):
    # A running turn latches its mark and stores its reply after the snapshot
    # has copied the marks (here, while the snapshot is being written). The
    # restored session must still count as exposed.
    from app.conversation_router import ConversationKey
    from app.discord_client import BBSBot, _Session
    from app.storage import Storage
    from tests.test_fresh_chat_isolation import _restore_fake

    store = Storage(str(tmp_path / "t.db"))
    await store.init()
    try:
        key = ConversationKey(guild_id=1, channel_id=2, thread_id=None, user_id=3)
        sess = _Session(channel_id=2)
        conv = sess.conversation_instance_id(key.to_db_string())
        await store.log_llm_message(session_id=None, scope_id=1, channel_id=2, user_id=3,
                                    role="user", content="hi", conversation_id=conv)
        saved = {}

        async def set_kv(name, value):
            # The turn finishes now: its mark comes too late for the copy.
            sess.chat_shared_context = True
            await store.log_llm_message(session_id=None, scope_id=1, channel_id=2, user_id=3,
                                        role="assistant", content="shared", conversation_id=conv)
            saved[name] = value

        fake = SimpleNamespace(_sessions={key: sess}, _reaction_profiles={},
                               storage=SimpleNamespace(set_runtime_kv=set_kv,
                                                       max_llm_message_id=store.max_llm_message_id))
        await BBSBot._save_runtime_state(fake)
        state = json.loads(saved["bot_state"])
        assert state["sessions"][0]["chat_shared_context"] is False  # copied before the turn ended
        for item in state["sessions"]:
            item["last_active_at"] = time.time()
        restored = _restore_fake(json.dumps(state))
        restored.storage.llm_messages_after = store.llm_messages_after
        await BBSBot._restore_runtime_state(restored)
        assert restored._sessions[key].chat_shared_context is True
    finally:
        await store.close_all_connections()


async def test_a_dm_report_is_screened_against_the_reporters_servers():
    from app.discord_client import BBSBot
    from app.report_visibility import RestrictedNames

    seen = []

    async def names(guild, target=None):
        seen.append(guild)
        return RestrictedNames(names=(f"repo{guild}",)) if guild else RestrictedNames(names=("globalrepo",))

    fake = SimpleNamespace(_restricted_report_names=names,
                           guilds=[SimpleNamespace(id=5, chunked=True), SimpleNamespace(id=7, chunked=True)])
    reporter = SimpleNamespace(mutual_guilds=[SimpleNamespace(id=7), SimpleNamespace(id=5)])
    got = await BBSBot._report_restricted_names(fake, None, reporter, None)
    assert seen == [None, 5, 7]
    assert got.found_in("see repo7 crash") and got.found_in("globalrepo") and not got.unavailable


async def test_a_dm_report_fails_closed_when_servers_cannot_be_read():
    from app.discord_client import BBSBot

    async def names(guild, target=None):
        raise AssertionError("not reached")

    fake = SimpleNamespace(_restricted_report_names=names)
    got = await BBSBot._report_restricted_names(fake, None, SimpleNamespace(), None)
    assert got.unavailable and got.found_in("anything")


async def test_a_server_report_reads_only_that_server():
    from app.discord_client import BBSBot
    from app.report_visibility import RestrictedNames

    seen = []

    async def names(guild, target=None):
        seen.append(guild)
        return RestrictedNames()

    fake = SimpleNamespace(_restricted_report_names=names)
    reporter = SimpleNamespace(mutual_guilds=[SimpleNamespace(id=7)])
    await BBSBot._report_restricted_names(fake, 42, reporter, None)
    assert seen == [42]


@pytest.mark.parametrize("mutual, chunked", [
    ([], True),                                   # an uncached member
    ([SimpleNamespace(id=7)], False),             # startup chunking not done
])
async def test_a_dm_report_screens_every_server_when_the_cache_cannot_tell(mutual, chunked):
    from app.discord_client import BBSBot
    from app.report_visibility import RestrictedNames

    calls = []

    async def names(guild, target=None, *, every_server=False):
        calls.append((guild, every_server))
        return RestrictedNames(names=("otherserverrepo",))

    fake = SimpleNamespace(_restricted_report_names=names,
                           guilds=[SimpleNamespace(id=7, chunked=True), SimpleNamespace(id=8, chunked=chunked)])
    got = await BBSBot._report_restricted_names(fake, None, SimpleNamespace(mutual_guilds=mutual), None)
    assert calls == [(None, True)]
    assert got.found_in("otherserverrepo breaks")


async def test_every_server_screening_reads_all_restricted_rows(tmp_path):
    from app.discord_client import BBSBot
    from app.storage import Storage

    store = Storage(str(tmp_path / "t.db"))
    await store.init()
    try:
        async with store.get_connection() as db:
            for gid, name in (("11", "alphasecret"), ("22", "betasecret"), (None, "gammasecret")):
                await db.execute(
                    "INSERT INTO repo_index (guild_id, repo_url, repo_owner, repo_name, is_private, "
                    "access_level, indexing_mode, indexed_at, last_updated) "
                    "VALUES (?, ?, 'org', ?, 1, 'private', 'full', datetime('now'), datetime('now'))",
                    (gid, f"https://github.com/org/{name}", name),
                )
            await db.commit()
        rows = await store.list_indexed_repositories_every_server()
        assert {r["repo_name"] for r in rows} == {"alphasecret", "betasecret", "gammasecret"}
        fake = SimpleNamespace(storage=store, _repo_aliases={})
        got = await BBSBot._restricted_report_names(fake, None, None, every_server=True)
        assert got.found_in("betasecret fails") and got.found_in("alphasecret") and got.found_in("gammasecret")
        only_global = await BBSBot._restricted_report_names(fake, None, None)
        assert not only_global.found_in("betasecret fails")
    finally:
        await store.close_all_connections()
