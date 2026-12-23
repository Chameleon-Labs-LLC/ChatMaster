"""Ops #182: a chat turn in flight during /privacy delete stores nothing for
the member afterwards, and shared sessions restored from an older snapshot
are still found by the delete."""
from __future__ import annotations

import asyncio
import json
import logging
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import app.discord_client as dc
from app import privacy_gate
from app.discord_client import BBSBot, _Session
from tests.test_fresh_chat_isolation import _restore_fake, _saved_item
from tests.test_privacy_sessions_182 import MEMBER, OTHER, _key, _live_bot


def _delete(member: int) -> None:
    privacy_gate.DELETE_GEN[member] = privacy_gate.DELETE_GEN.get(member, 0) + 1


async def _in_turn(member, coro_fn):
    """Run coro_fn in its own task, as discord.py runs each on_message."""
    async def _turn():
        privacy_gate.start_turn(member)
        return await coro_fn()
    return await asyncio.create_task(_turn())


async def test_the_bot_and_storage_share_one_generation_and_lock():
    assert dc._PRIVACY_DELETE_GEN is privacy_gate.DELETE_GEN
    assert dc._privacy_write_lock(MEMBER) is privacy_gate.write_lock(MEMBER)


async def test_a_turn_write_is_skipped_after_a_delete():
    async def _check():
        async with privacy_gate.turn_write_allowed(MEMBER) as before:
            pass
        _delete(MEMBER)
        async with privacy_gate.turn_write_allowed(MEMBER) as after:
            pass
        async with privacy_gate.turn_write_allowed(OTHER) as other:
            pass
        return before, after, other, privacy_gate.deleted_since_turn(MEMBER)
    assert await _in_turn(MEMBER, _check) == (True, False, True, True)
    # Outside a turn nothing is held back.
    async with privacy_gate.turn_write_allowed(MEMBER) as allowed:
        assert allowed


async def test_a_turn_write_waits_for_a_delete_holding_the_lock():
    """The check and the write happen under the member's lock: a write that
    starts while the delete runs sees the delete when it gets the lock."""
    order = []

    async def _write():
        async with privacy_gate.turn_write_allowed(MEMBER) as allowed:
            order.append(("write", allowed))

    async def _turn():
        privacy_gate.start_turn(MEMBER)
        async with privacy_gate.write_lock(MEMBER):
            task = asyncio.create_task(_write())  # inherits the turn
            await asyncio.sleep(0)
            _delete(MEMBER)
            order.append(("delete", None))
        await task

    await asyncio.create_task(_turn())
    assert order == [("delete", None), ("write", False)]


async def test_leave_turn_stops_the_checks():
    async def _check():
        _delete(MEMBER)
        privacy_gate.leave_turn()
        async with privacy_gate.turn_write_allowed(MEMBER) as allowed:
            return allowed
    assert await _in_turn(MEMBER, _check) is True


async def test_storage_stores_nothing_for_the_member_after_a_delete(tmp_path):
    from app.storage import MemberDataDeleted, Storage

    st = Storage(str(tmp_path / "t.db"))
    await st.init()
    try:
        async def _turn():
            sid = await st.create_llm_session(MEMBER, 1, 2, conversation_id="c")
            first = await st.log_llm_message(sid, MEMBER, 1, 2, "user", "before")
            _delete(MEMBER)
            late_msg = await st.log_llm_message(sid, MEMBER, 1, 2, "user", "after")
            late_reply = await st.log_llm_message(sid, MEMBER, 1, 2, "assistant", "reply")
            late_log = await st.log_bot_interaction(MEMBER, 1, 2, "chat", None)
            with pytest.raises(MemberDataDeleted):
                await st.create_llm_session(MEMBER, 1, 2, conversation_id="d")
            # Another member's write in the same turn is not held back.
            other = await st.log_llm_message(sid, OTHER, 1, 2, "user", "theirs")
            return first, late_msg, late_reply, late_log, other

        first, late_msg, late_reply, late_log, other = await _in_turn(MEMBER, _turn)
        assert first and other
        assert late_msg is None and late_reply is None and late_log is None
        async with st.get_connection() as db:
            cur = await db.execute("SELECT content FROM llm_messages ORDER BY id")
            assert [r[0] for r in await cur.fetchall()] == ["before", "theirs"]
            cur = await db.execute("SELECT COUNT(*) FROM llm_sessions")
            assert (await cur.fetchone())[0] == 1
            cur = await db.execute("SELECT COUNT(*) FROM bot_interactions")
            assert (await cur.fetchone())[0] == 0
    finally:
        await st.close_all_connections(checkpoint=False)


async def test_a_turn_cannot_index_the_members_message_after_a_delete(tmp_path):
    """The retrieval index takes nothing of the member's once their delete
    ran during the turn; another member's message still goes in (ops #182)."""
    from app.storage import Storage

    st = Storage(str(tmp_path / "t.db"))
    await st.init()
    kw = dict(guild_id="1", channel_id="2", thread_id=None, timestamp="t")
    try:
        async def _turn():
            first = await st.index_message("a", author_id=str(MEMBER), content="before", **kw)
            _delete(MEMBER)
            late = await st.index_message("b", author_id=str(MEMBER), content="after", **kw)
            other = await st.index_message("c", author_id=str(OTHER), content="theirs", **kw)
            return first, late, other

        first, late, other = await _in_turn(MEMBER, _turn)
        assert first and other and late is None
        async with st.get_connection() as db:
            cur = await db.execute("SELECT content FROM message_index ORDER BY id")
            assert [r[0] for r in await cur.fetchall()] == ["before", "theirs"]
    finally:
        await st.close_all_connections(checkpoint=False)


def test_on_message_starts_a_turn_and_lock_holders_leave_it():
    import inspect

    head = inspect.getsource(BBSBot.on_message)[:600]
    assert "_privacy_gate.start_turn(" in head
    src = inspect.getsource(BBSBot._end_saved_row_in_background)
    assert src.count("_privacy_gate.leave_turn()") == 2
    bot_src = inspect.getsource(BBSBot)
    at = bot_src.index("_privacy_gate.leave_turn()\n        async with _privacy_write_lock(int(user_id)):")
    assert at > 0


# --- shared sessions restored from a snapshot without speakers ---------------

async def test_restore_rebuilds_speakers_from_stored_messages():
    now = time.time()
    fake = _restore_fake(json.dumps({"saved_at": now, "sessions": [
        _saved_item(now, 5, user_id=0, thread_id=9)], "reactions": {}}))
    fake.storage.list_runtime_kv = AsyncMock(return_value=[])
    fake.storage.llm_session_speakers = AsyncMock(return_value={MEMBER, OTHER})
    await BBSBot._restore_runtime_state(fake)
    s = fake._sessions[_key(0, 9)]
    # Stored rows cannot prove the list complete: still unknown.
    assert s.speakers == {MEMBER, OTHER} and s.speakers_unknown
    fake.storage.llm_session_speakers.assert_awaited_once_with(1, 5)


async def test_restore_marks_speakers_unknown_when_nothing_is_stored():
    now = time.time()
    fake = _restore_fake(json.dumps({"saved_at": now, "sessions": [
        _saved_item(now, 5, user_id=0, thread_id=9),
        _saved_item(now, 6, thread_id=8),  # a member's own lane: no rebuild
    ], "reactions": {}}))
    fake.storage.list_runtime_kv = AsyncMock(return_value=[])
    fake.storage.llm_session_speakers = AsyncMock(return_value=set())
    await BBSBot._restore_runtime_state(fake)
    assert fake._sessions[_key(0, 9)].speakers_unknown
    assert not fake._sessions[_key(3, 8)].speakers_unknown
    fake.storage.llm_session_speakers.assert_awaited_once()


async def test_a_delete_resets_a_shared_session_with_unknown_speakers(caplog):
    bot = _live_bot()
    unknown = _Session(channel_id=9, session_id=12, speakers_unknown=True,
                       history=[{"role": "user", "content": "[someone]: hi"}])
    known = _Session(channel_id=8, session_id=13, speakers={OTHER})
    lane = _Session(channel_id=2, session_id=14)
    bot._sessions = {_key(0, 9): unknown, _key(0, 8): known, _key(OTHER): lane}
    with caplog.at_level(logging.INFO, logger=dc.log.name):
        await BBSBot._forget_member_live_state(bot, MEMBER)
    # Only the shared session whose speakers are unknown goes; other
    # members' conversations stay.
    assert set(bot._sessions) == {_key(0, 8), _key(OTHER)}
    assert bot.storage.end_llm_session.await_args.args[0] == 12
    assert "speakers are unknown" in caplog.text


async def test_unknown_speakers_survive_a_snapshot_and_its_scrub():
    import inspect

    assert '"speakers_unknown"' in inspect.getsource(BBSBot._save_runtime_state)
    blob = json.dumps({"saved_at": time.time(), "sessions": [
        _saved_item(time.time(), 5, user_id=0, thread_id=9, speakers=[], speakers_unknown=True),
        _saved_item(time.time(), 6, user_id=0, thread_id=8, speakers=[OTHER]),
    ]})
    bot = _live_bot(blob=blob)
    await BBSBot._forget_member_live_state(bot, MEMBER)
    written = json.loads(bot.storage.set_runtime_kv.await_args.args[1])
    assert [i["session_id"] for i in written["sessions"]] == [6]


async def test_privacy_delete_settles_the_members_pending_insert_without_deadlock(tmp_path):
    """The delete holds the member's lock while their own session insert is
    in flight. It does not wait for the insert, which waits for the lock
    and then stores nothing."""
    from types import SimpleNamespace

    from app.storage import Storage

    st = Storage(str(tmp_path / "g.db"))
    await st.init()
    try:
        go = asyncio.Event()

        async def insert():
            privacy_gate.start_turn(MEMBER)  # the turn began before the delete
            await go.wait()
            return await st.create_llm_session(MEMBER, 1, 2, conversation_id="c")

        pending = asyncio.create_task(insert())
        await asyncio.sleep(0)
        bot = _live_bot()
        bot.storage = SimpleNamespace(
            end_llm_session=AsyncMock(), get_runtime_kv=AsyncMock(return_value=None),
            set_runtime_kv=AsyncMock())
        async with dc._privacy_write_lock(MEMBER):
            _delete(MEMBER)
            go.set()
            own = _Session(channel_id=2)
            own.row_pending = pending
            bot._sessions = {_key(MEMBER): own}
            await asyncio.wait_for(BBSBot._forget_member_live_state(bot, MEMBER), 2)
        # The insert waited for the member's lock, then saw the delete.
        from app.storage import MemberDataDeleted
        with pytest.raises(MemberDataDeleted):
            await pending
        assert own.session_id is None
        async with st.get_connection() as db:
            cur = await db.execute("SELECT COUNT(*) FROM llm_sessions")
            assert (await cur.fetchone())[0] == 0
    finally:
        await st.close_all_connections(checkpoint=False)


async def test_privacy_delete_clears_bot_replies_to_the_member_and_short_caches():
    from app import tools
    from app.context_intelligence import QueryCache

    bot = _live_bot()
    bot._channel_contexts = {5: dc._ChannelContext(messages=[
        {"user_id": 99, "reply_to_user_id": MEMBER, "content": "reply to them"},
        {"user_id": 99, "reply_to_user_id": OTHER, "content": "reply to other"},
    ])}
    tools.cache_attachment(5, "a.txt", b"mine", "text/plain", owner_id=MEMBER)
    tools.cache_attachment(5, "b.txt", b"theirs", "text/plain", owner_id=OTHER)
    cache = QueryCache(max_size=10, ttl_seconds=300)
    cache.set(MEMBER, "q", "detect", "x")
    cache.set(OTHER, "q", "detect", "y")
    bot.context_intelligence = type("CI", (), {"_cache": cache})()
    preview = type("V", (), {"stopped": False, "stop": lambda self: setattr(self, "stopped", True)})()
    keep = type("V", (), {"stopped": False, "stop": lambda self: setattr(self, "stopped", True)})()
    bot._proofread_previews = {(5, MEMBER): preview, (5, OTHER): keep}
    try:
        await BBSBot._forget_member_live_state(bot, MEMBER)
        assert [m["content"] for m in bot._channel_contexts[5].messages] == ["reply to other"]
        owners = {v[4] for v in tools._attachment_cache.values()}
        assert MEMBER not in owners and OTHER in owners
        assert cache.get(MEMBER, "q", "detect") is None and cache.get(OTHER, "q", "detect") == "y"
        assert preview.stopped and not keep.stopped
        assert set(bot._proofread_previews) == {(5, OTHER)}
    finally:
        tools._attachment_cache.clear()


# --- second council round ------------------------------------------------------

async def test_a_session_row_insert_marks_its_member_as_a_speaker_first():
    """A shared thread the member has not spoken in yet is found by the
    delete as soon as their turn asks for its row, before any await."""
    from types import SimpleNamespace

    seen = {}

    async def create(user_id, *a, **k):
        seen["speakers"] = set(s.speakers)
        return 77

    bot = SimpleNamespace(storage=SimpleNamespace(create_llm_session=create))
    s = _Session(channel_id=2)
    await BBSBot._ensure_llm_session_row(bot, s, MEMBER, 1, 2, "c")
    assert seen["speakers"] == {MEMBER} and s.session_id == 77


async def test_a_queued_turn_is_dropped_after_its_authors_delete():
    """The turn waited for the conversation lock while its author ran
    /privacy delete: it adds nothing. Their own empty session goes; a mark
    on a shared session stays (a newer turn of theirs may have spoken)."""
    from types import SimpleNamespace

    async def _turn():
        privacy_gate.start_turn(MEMBER)
        bot = SimpleNamespace(_sessions={})
        shared = _Session(channel_id=9, speakers={MEMBER, OTHER},
                          history=[{"role": "user", "content": "[o]: hi"}])
        own = _Session(channel_id=2, speakers={MEMBER})
        bot._sessions = {_key(0, 9): shared, _key(MEMBER): own}
        assert not BBSBot._drop_turn_after_delete(bot, MEMBER, _key(0, 9), shared)
        _delete(MEMBER)
        assert BBSBot._drop_turn_after_delete(bot, MEMBER, _key(0, 9), shared)
        assert BBSBot._drop_turn_after_delete(bot, MEMBER, _key(MEMBER), own)
        return bot, shared

    bot, shared = await asyncio.create_task(_turn())
    assert shared.speakers == {MEMBER, OTHER} and set(bot._sessions) == {_key(0, 9)}


def test_on_message_drops_the_turn_at_the_lock_and_gates_group_context():
    import inspect

    src = inspect.getsource(BBSBot.on_message)
    at = src.index("async with self._conversation_turn(conversation_lock, key, s):")
    assert "self._drop_turn_after_delete(message.author.id, key, s)" in src[at:at + 200]
    assert src.count("_privacy_gate.deleted_since_turn(message.author.id)") == 8


async def test_short_caches_take_nothing_for_a_deleted_member_in_a_turn():
    from app import tools
    from app.context_intelligence import QueryCache

    cache = QueryCache(max_size=10, ttl_seconds=300)

    async def _turn():
        privacy_gate.start_turn(MEMBER)
        _delete(MEMBER)
        tools.cache_attachment(5, "a.txt", b"mine", "text/plain", owner_id=MEMBER)
        cache.set(MEMBER, "q", "detect", "x")

    try:
        await asyncio.create_task(_turn())
        assert not any(v[4] == MEMBER for v in tools._attachment_cache.values())
        assert cache.get(MEMBER, "q", "detect") is None
    finally:
        tools._attachment_cache.clear()


async def test_preferences_are_deleted_and_a_late_turn_cannot_store_one(tmp_path):
    import inspect

    from app.storage import Storage

    src = inspect.getsource(BBSBot)
    assert 'DELETE FROM user_preferences WHERE user_id = ?' in src
    st = Storage(str(tmp_path / "p.db"))
    await st.init()
    try:
        async def _turn():
            privacy_gate.start_turn(MEMBER)
            _delete(MEMBER)
            return await st.store_preference(MEMBER, 1, "name", "Sam")
        assert await asyncio.create_task(_turn()) is None
        assert await st.get_user_preferences(MEMBER, 1) == []
    finally:
        await st.close_all_connections(checkpoint=False)


def test_privacy_delete_does_not_log_itself_and_commands_are_turns():
    import inspect

    delete = SimpleNamespace(command=SimpleNamespace(qualified_name="privacy delete"))
    other = SimpleNamespace(command=SimpleNamespace(qualified_name="llm history"))
    raw = SimpleNamespace(command=None, data={"name": "privacy", "options": [{"name": "delete", "type": 1}]})
    assert dc._command_log_skipped(delete) and dc._command_log_skipped(raw)
    assert not dc._command_log_skipped(other)
    assert "_command_log_skipped(interaction)" in inspect.getsource(BBSBot.on_app_command_completion)
    assert "_command_log_skipped(interaction)" in inspect.getsource(BBSBot.on_app_command_error)
    assert "_privacy_gate.start_turn(interaction.user.id)" in inspect.getsource(BBSBot)


async def test_a_job_scheduled_by_a_turn_is_held_to_the_turns_start():
    """A /llm reset's retried marker scheduled after the member's delete
    (by a turn that began before it) is withdrawn."""
    async def _turn():
        privacy_gate.start_turn(MEMBER)
        _delete(MEMBER)
        return privacy_gate.turn_gen(MEMBER)
    assert await asyncio.create_task(_turn()) == privacy_gate.DELETE_GEN[MEMBER] - 1
    import inspect
    assert "gen = _privacy_gate.turn_gen(member)" in inspect.getsource(
        BBSBot._end_saved_row_in_background)


async def test_the_interaction_log_takes_nothing_after_a_delete_in_the_turn():
    flt = privacy_gate.TurnDeletedFilter()

    async def _turn():
        privacy_gate.start_turn(MEMBER)
        before = flt.filter(None)
        _delete(MEMBER)
        return before, flt.filter(None)
    assert await asyncio.create_task(_turn()) == (True, False)
    assert any(isinstance(f, privacy_gate.TurnDeletedFilter)
               for f in logging.getLogger("llm.interactions").filters)


def test_a_preview_confirmed_after_the_delete_saves_nothing():
    import inspect

    src = inspect.getsource(BBSBot)
    gen = src.index("_preview_gen = _privacy_gate.turn_gen(user.id)")
    check = src.index("!= _preview_gen", gen)
    assert check < src.index("report_id = await _self.storage.create_report(", check)



def test_a_confirmed_preview_is_saved_under_the_reporters_lock():
    """The Confirm save holds the reporter's delete lock and checks the
    generation and the source conversation again inside it; a source reset
    during the save removes the row before anything is filed (ops #182)."""
    import inspect

    src = inspect.getsource(BBSBot)
    gen = src.index("_preview_gen = _privacy_gate.turn_gen(user.id)")
    lock = src.index("async with _privacy_write_lock(int(_user.id)):", gen)
    recheck = src.index("== _preview_gen", lock)
    save = src.index("report_id = await _self.storage.create_report(", lock)
    assert lock < recheck < save
    assert src.index("await _self.storage.delete_new_report(report_id)", save) < src.index(
        "await _self.storage.update_report_target_repo(report_id, _repo_name)", save)


def test_on_message_publishes_nothing_after_a_delete():
    import inspect

    src = inspect.getsource(BBSBot.on_message)
    at = src.index("conversation_lock = await self.conversation_router.get_lock(key)\n        if _privacy_gate.deleted_since_turn(message.author.id):")
    assert at < src.index("self._sessions[key] = s", at)


def test_access_is_checked_again_after_consent():
    import inspect

    sub = inspect.getsource(BBSBot._submit_interview_with_consent)
    consent = sub.index("_decide_report(")
    assert sub.index("self._draft_block_reason(", consent) < sub.index("_submit_interview_draft(", consent)
    chat = inspect.getsource(BBSBot._file_chat_report_issue)
    assert "self._report_block_reason(" in chat and "access_read = resolve" in chat


def test_a_pre_upgrade_saved_shared_session_names_anyone():
    assert dc._saved_item_names({"user_id": 0, "history": []}, MEMBER)
    assert not dc._saved_item_names({"user_id": 0, "speakers": [OTHER]}, MEMBER)
    # A shared end job is no session: it names nobody.
    assert not dc._saved_item_names({"user_id": 0, "conversation_id": "x"}, MEMBER)


# --- fourth council round ------------------------------------------------------

def test_slash_commands_are_turns_without_cost_auditing():
    import inspect

    src = inspect.getsource(BBSBot._install_privacy_turns)
    assert "_privacy_gate.start_turn(interaction.user.id)" in src
    init = inspect.getsource(BBSBot)
    assert init.index("self._install_privacy_turns()") < init.index("self._install_cost_audit()")
    assert "start_turn" not in inspect.getsource(BBSBot._install_cost_audit)


async def test_installed_privacy_turn_check_records_the_member():
    seen = {}

    async def inner(interaction):
        seen["turn"] = dict(privacy_gate._TURN.get() or {})
        return True

    bot = SimpleNamespace(tree=SimpleNamespace(interaction_check=inner))
    BBSBot._install_privacy_turns(bot)

    async def _cmd():
        return await bot.tree.interaction_check(SimpleNamespace(user=SimpleNamespace(id=MEMBER)))

    assert await asyncio.create_task(_cmd())
    assert MEMBER in seen["turn"]


async def test_profile_plan_and_away_writes_stop_after_a_delete(tmp_path):
    from app.storage import Storage

    st = Storage(str(tmp_path / "w.db"))
    await st.init()
    try:
        async def _turn():
            privacy_gate.start_turn(MEMBER)
            _delete(MEMBER)
            return (await st.set_location(MEMBER, 1, "Paris"),
                    await st.set_user_plan(MEMBER, 1, "plan"),
                    await st.set_away(MEMBER, 1, "out"))
        assert await asyncio.create_task(_turn()) == (False, False, False)
        assert await st.set_location(OTHER, 1, "Rome") is True
        async with st.get_connection() as db:
            for table in ("profiles", "user_plans", "user_away"):
                async with db.execute(f"SELECT COUNT(*) FROM {table} WHERE user_id = ?",
                                      (str(MEMBER),)) as cur:
                    assert (await cur.fetchone())[0] == 0, table
    finally:
        await st.close_all_connections(checkpoint=False)


async def test_a_bridged_command_joins_the_requesters_turn():
    import inspect

    async def _turn():
        privacy_gate.start_turn(OTHER)
        privacy_gate.join_turn(MEMBER)
        _delete(MEMBER)
        return privacy_gate.deleted_since_turn(MEMBER), privacy_gate.deleted_since_turn(OTHER)

    assert await asyncio.create_task(_turn()) == (True, False)
    assert "_privacy_gate.join_turn(requester_id)" in inspect.getsource(BBSBot)


def test_a_stale_hush_recreates_nothing():
    privacy_gate.start_turn(MEMBER)
    try:
        _delete(MEMBER)
        bot = SimpleNamespace(_sessions={})
        assert BBSBot._hush_user_sessions(bot, 1, MEMBER, _key(MEMBER)) == []
        assert bot._sessions == {}
    finally:
        privacy_gate.leave_turn()


async def test_an_eviction_end_marker_is_a_turn_for_its_member():
    seen = {}

    async def now(key, session, ended_at, observed):
        seen["turn"] = dict(privacy_gate._TURN.get() or {})

    bot = SimpleNamespace(_end_evicted_session_now=now)
    await BBSBot._end_evicted_session(bot, _key(MEMBER), _Session(channel_id=2))
    assert MEMBER in seen["turn"] and privacy_gate._TURN.get() is None


async def test_a_reset_shared_session_is_emptied_for_turns_holding_it():
    shared = _Session(channel_id=9, speakers={MEMBER, OTHER},
                      history=[{"role": "user", "content": "[m]: secret"}])
    fake = _live_bot()
    fake._sessions = {_key(0, 9): shared}
    await BBSBot._forget_member_live_state(fake, MEMBER)
    assert shared.history == [] and _key(0, 9) not in fake._sessions


async def test_multi_model_conversations_with_the_member_stop():
    from app.multi_llm_pool import ConversationOrchestrator

    stopped = []
    orch = object.__new__(ConversationOrchestrator)
    orch._active_conversations = {1: None, 2: None, 3: None}
    states = {1: {"active_user_ids": [str(MEMBER)], "started_by": OTHER},
              2: {"active_user_ids": [], "started_by": MEMBER},
              3: {"active_user_ids": [str(OTHER)], "started_by": OTHER}}

    async def get_state(cid):
        return states[cid]

    async def stop(cid, started_by=None):
        stopped.append(cid)
        return True

    orch.storage = SimpleNamespace(get_conversation_state=get_state)
    orch._channel_locks = {}

    async def stop_locked(cid):
        await stop(cid)
    orch._stop_locked = stop_locked
    await orch.forget_member(MEMBER)
    assert stopped == [1, 2]


# --- fifth council round -------------------------------------------------------

async def test_a_deleted_starter_or_interjection_reaches_no_conversation():
    from app.multi_llm_pool import ConversationOrchestrator

    orch = object.__new__(ConversationOrchestrator)
    orch._message_queues = {}
    orch._active_conversations = {}
    orch._channel_locks = {}
    q = asyncio.Queue()
    orch._message_queues[5] = q

    async def add_user(cid, uid):
        _delete(MEMBER)  # the delete lands while the participant is added

    forgot = []

    async def forget(cid, uid):
        forgot.append((cid, uid))

    orch.storage = SimpleNamespace(add_user_to_conversation=add_user,
                                   forget_conversation_member=forget)

    async def stop_locked(cid):
        orch._message_queues.pop(cid, None)
    orch._stop_locked = stop_locked

    async def _turn():
        privacy_gate.start_turn(MEMBER)
        return await orch.queue_user_message(5, MEMBER, "m", "secret")

    assert await asyncio.create_task(_turn()) is False and q.empty()
    # Added while the delete ran: their id comes off the row again.
    assert forgot == [(5, MEMBER)]


def test_the_start_and_reply_appends_check_the_deletion():
    import inspect

    from app.multi_llm_pool import ConversationOrchestrator

    start = inspect.getsource(ConversationOrchestrator.start_conversation)
    gate = start.index("privacy_gate.deleted_since_turn(user_id)",
                       start.index("await self.storage.start_multi_llm_conversation("))
    refused = start.index("return", gate)
    assert refused < start.index("self._message_queues[channel_id] = queue")
    # No await between the check and the registration on the path that goes on.
    assert "await " not in start[refused:start.index("self._active_conversations[channel_id] = task")]
    src = inspect.getsource(BBSBot)
    at = src.index('s.history.append({"role": "assistant", "content": history_reply})')
    assert "_privacy_gate.deleted_since_turn(message.author.id)" in src[at - 300:at]


# --- sixth council round -------------------------------------------------------

def test_background_work_begun_during_a_delete_writes_nothing():
    privacy_gate.mark_deleted(MEMBER)
    try:
        with privacy_gate.turn_for(MEMBER):
            assert privacy_gate.deleted_since_turn(MEMBER)
    finally:
        privacy_gate.finish_delete(MEMBER)
    with privacy_gate.turn_for(MEMBER):
        assert not privacy_gate.deleted_since_turn(MEMBER)
    import inspect
    src = inspect.getsource(BBSBot)
    at = src.index("_privacy_gate.mark_deleted(int(user_id))")
    assert src.index("finally:", at) < src.index("_privacy_gate.finish_delete(int(user_id))", at)


async def test_one_failed_stop_does_not_leave_other_conversations_running():
    from app.multi_llm_pool import ConversationOrchestrator

    orch = object.__new__(ConversationOrchestrator)
    tasks = {c: asyncio.create_task(asyncio.sleep(30)) for c in (1, 2)}
    orch._active_conversations = dict(tasks)
    orch._message_queues = {1: asyncio.Queue(), 2: asyncio.Queue()}
    stopped = []

    async def get_state(cid):
        return {"active_user_ids": [str(MEMBER)], "started_by": OTHER}

    async def stop(cid, started_by=None):
        if cid == 1:
            raise OSError("db busy")
        stopped.append(cid)
        orch._active_conversations.pop(cid, None)
        tasks[cid].cancel()

    orch.storage = SimpleNamespace(get_conversation_state=get_state)
    orch._channel_locks = {}

    async def stop_locked(cid):
        await stop(cid)
    orch._stop_locked = stop_locked
    with pytest.raises(RuntimeError):
        await orch.forget_member(MEMBER)
    await asyncio.sleep(0)
    assert stopped == [2] and orch._active_conversations == {}
    assert all(t.cancelled() or t.done() for t in tasks.values())


async def test_a_replacement_conversation_is_not_stopped_for_the_member():
    """Read and stop happen under the channel lock: a conversation that
    replaced the member's while the delete waited is left alone."""
    from app.multi_llm_pool import ConversationOrchestrator

    orch = object.__new__(ConversationOrchestrator)
    orch._channel_locks = {}
    orch._active_conversations = {1: None}
    orch._message_queues = {}
    state = {"active_user_ids": [str(MEMBER)], "started_by": OTHER}
    stopped = []

    async def get_state(cid):
        return dict(state)

    async def stop_locked(cid):
        stopped.append(cid)

    orch.storage = SimpleNamespace(get_conversation_state=get_state)
    orch._stop_locked = stop_locked
    lock = orch._lock(1)
    await lock.acquire()
    run = asyncio.create_task(orch.forget_member(MEMBER))
    await asyncio.sleep(0)
    # A replacement by OTHER lands while the delete waits for the lock.
    state.update(active_user_ids=[], started_by=OTHER)
    lock.release()
    await run
    assert stopped == []


# --- Greptile review on b71942a -----------------------------------------------

async def test_a_multi_model_row_written_during_the_delete_loses_the_member(tmp_path):
    import json as _json

    from app.storage import Storage

    st = Storage(str(tmp_path / "m.db"))
    await st.init()
    try:
        await st.start_multi_llm_conversation(7, ["a", "b"], MEMBER, max_rounds=3)
        await st.add_user_to_conversation(7, OTHER)
        await st.forget_conversation_member(7, MEMBER)
        state = await st.get_conversation_state(7)
        assert state["started_by"] == 0 and not state["active"]
        assert [str(u) for u in state["active_user_ids"]] == [str(OTHER)]
        await st.start_multi_llm_conversation(8, ["a"], OTHER, max_rounds=3)
        await st.add_user_to_conversation(8, MEMBER)
        await st.forget_conversation_member(8, MEMBER)
        state = await st.get_conversation_state(8)
        assert state["active"] and state["started_by"] == OTHER
        assert _json.dumps([str(u) for u in state["active_user_ids"]]) == _json.dumps([str(OTHER)])
    finally:
        await st.close_all_connections(checkpoint=False)


def test_the_multi_model_start_checks_before_and_after_its_row():
    import inspect

    from app.multi_llm_pool import ConversationOrchestrator

    start = inspect.getsource(ConversationOrchestrator.start_conversation)
    write = start.index("await self.storage.start_multi_llm_conversation(")
    assert "privacy_gate.deleted_since_turn(user_id)" in start[write - 300:write]
    assert "forget_conversation_member(channel_id, user_id)" in start[write:]
    queue = inspect.getsource(ConversationOrchestrator.queue_user_message)
    add = queue.index("await self.storage.add_user_to_conversation(")
    assert "privacy_gate.deleted_since_turn(user_id)" in queue[add - 200:add]


async def test_a_reply_written_from_a_reset_conversation_is_not_kept():
    """B's turn copied A's lines into its prompt; A's delete reset the
    session meanwhile. The reply is replaced by a neutral note."""
    import inspect

    shared = _Session(channel_id=9, speakers={MEMBER, OTHER},
                      history=[{"role": "user", "content": "[m]: secret"}])
    fake = _live_bot()
    fake._sessions = {_key(0, 9): shared}
    await BBSBot._forget_member_live_state(fake, MEMBER)
    assert shared.cleared_by_delete and shared.history == []
    src = inspect.getsource(BBSBot.on_message)
    at = src.index("reply_discarded = bool(s is not None and s.cleared_by_delete)")
    assert src.index("reply = PRIVACY_RESET_REPLY", at) < src.index(
        's.history.append({"role": "assistant", "content": history_reply})', at)
    assert "someone in it deleted their data" in dc.PRIVACY_RESET_REPLY


# --- council on the combined head ------------------------------------------------

async def test_a_late_interjection_stops_the_conversation_before_dropping_the_id():
    """A was already a participant: their later interjection meets their
    delete. The conversation (holding A's earlier words) is stopped under
    the lock before A's id comes off the row, so nothing keeps running."""
    from app.multi_llm_pool import ConversationOrchestrator

    orch = object.__new__(ConversationOrchestrator)
    orch._channel_locks = {}
    q = asyncio.Queue()
    orch._message_queues = {5: q}
    orch._active_conversations = {5: None}
    calls = []

    async def add_user(cid, uid):
        _delete(MEMBER)

    async def forget(cid, uid):
        calls.append(("forget", cid))

    async def stop_locked(cid):
        calls.append(("stop", cid))
        orch._message_queues.pop(cid, None)

    async def get_state(cid):
        return {"active_user_ids": [str(MEMBER)], "started_by": OTHER}

    orch.storage = SimpleNamespace(add_user_to_conversation=add_user,
                                   forget_conversation_member=forget,
                                   get_conversation_state=get_state)
    orch._stop_locked = stop_locked

    async def _turn():
        privacy_gate.start_turn(MEMBER)
        return await orch.queue_user_message(5, MEMBER, "m", "again")

    assert await asyncio.create_task(_turn()) is False
    assert calls == [("stop", 5), ("forget", 5)] and q.empty()


async def test_a_start_event_for_a_deleted_draft_returns_none(tmp_path):
    from app.storage import Storage

    st = Storage(str(tmp_path / "e.db"))
    await st.init()
    try:
        kw = dict(guild_id=1, user_id=MEMBER, channel_id=2, thread_id=None, project=None,
                  category="bug", first_message="hi", relevance="high")
        assert await st.create_report_start_event(draft_id=424242, **kw) is None
    finally:
        await st.close_all_connections(checkpoint=False)


def test_only_a_filed_draft_survives_the_delete():
    """A draft still being filed goes too: a failed submit would otherwise
    put it back to active (PR 119 council)."""
    from app.storage import UNFILED_DRAFTS_DELETE_SQL, UNFILED_DRAFT_EVENTS_DELETE_SQL

    for sql in (UNFILED_DRAFTS_DELETE_SQL, UNFILED_DRAFT_EVENTS_DELETE_SQL):
        assert "'submitting'" not in sql and "status != 'submitted'" in sql


async def test_a_command_stopped_by_the_delete_is_not_reported():
    from discord import app_commands

    from app.storage import MemberDataDeleted

    sent = []
    bot = SimpleNamespace(storage=SimpleNamespace(log_bot_interaction=AsyncMock()),
                          _auto_report_error=AsyncMock())
    itx = SimpleNamespace(
        user=SimpleNamespace(id=MEMBER), guild=None, channel=None, data={"name": "report"},
        command=SimpleNamespace(name="report", qualified_name="report start"),
        response=SimpleNamespace(is_done=lambda: False,
                                 send_message=AsyncMock(side_effect=lambda m, **k: sent.append(m))),
    )
    err = app_commands.CommandInvokeError(SimpleNamespace(name="report", qualified_name="report start"),
                                          MemberDataDeleted("gone"))
    await BBSBot.on_app_command_error(bot, itx, err)
    assert sent and "nothing was saved" in sent[0]
    bot._auto_report_error.assert_not_awaited()
    bot.storage.log_bot_interaction.assert_not_awaited()
    assert await BBSBot._auto_report_error(SimpleNamespace(), error=MemberDataDeleted("x"),
                                           context="c") is None


async def test_component_callbacks_are_turns():
    from discord.ui import Modal
    from discord.ui.view import BaseView

    seen = {}
    orig = BaseView._scheduled_task, Modal._scheduled_task
    try:
        async def fake_view_task(self, item, interaction):
            seen["view"] = dict(privacy_gate._TURN.get() or {})

        async def fake_modal_task(self, interaction, *a, **k):
            seen["modal"] = dict(privacy_gate._TURN.get() or {})

        BaseView._scheduled_task = fake_view_task
        Modal._scheduled_task = fake_modal_task
        BBSBot._install_component_privacy_turns()
        itx = SimpleNamespace(user=SimpleNamespace(id=MEMBER))
        await asyncio.create_task(BaseView._scheduled_task(object(), None, itx))
        await asyncio.create_task(Modal._scheduled_task(object(), itx, [], {}))
        assert MEMBER in seen["view"] and MEMBER in seen["modal"]
    finally:
        BaseView._scheduled_task, Modal._scheduled_task = orig


def test_the_reply_is_checked_again_after_the_waits_and_before_storing():
    import inspect

    src = inspect.getsource(BBSBot.on_message)
    sleep = src.index("await asyncio.sleep(thinking_delay)")
    recheck = src.index("if s is not None and s.cleared_by_delete and not reply_discarded:", sleep)
    assert recheck < src.index("formatted_reply = _format_discord_markdown(reply)", sleep)
    assert src.count("if not is_excluded_channel and not s.cleared_by_delete:") == 2
    assert "file_requests = []  # generated from it too" in src
    full = inspect.getsource(BBSBot)
    assert "_origin_session.cleared_by_delete" in full


async def test_a_closing_conversation_is_stopped_and_a_replacement_left_alone():
    from app.multi_llm_pool import ConversationOrchestrator

    orch = object.__new__(ConversationOrchestrator)
    orch._channel_locks = {}
    orch._active_conversations = {5: None}  # closing: its queue already gone
    orch._message_queues = {}
    calls = []
    rows = {"active_user_ids": [str(MEMBER)], "started_by": OTHER}

    async def get_state(cid):
        return dict(rows)

    async def forget(cid, uid):
        calls.append("forget")

    async def stop_locked(cid):
        calls.append("stop")

    orch.storage = SimpleNamespace(get_conversation_state=get_state,
                                   forget_conversation_member=forget)
    orch._stop_locked = stop_locked
    await orch.drop_deleted_participant(5, MEMBER)
    assert calls == ["stop", "forget"]
    calls.clear()
    rows.update(active_user_ids=[str(OTHER)])  # a replacement without them
    await orch.drop_deleted_participant(5, MEMBER)
    assert calls == ["forget"]


async def test_a_reply_stored_as_the_reset_lands_is_removed():
    from types import SimpleNamespace as NS

    s = _Session(channel_id=9)
    deleted = []

    async def log_msg(*a, **k):
        s.cleared_by_delete = True  # the reset lands during the write
        return 77

    async def delete(mid):
        deleted.append(mid)

    bot = NS(cfg=NS(llm=NS(max_log_chars=600)),
             storage=NS(log_llm_message=log_msg, delete_llm_message=delete))
    await BBSBot._log_assistant_reply(
        bot, session_id=5, user_id=OTHER, scope_id=1, channel_id=2, reply="quoting m",
        reply_message_id=None, is_report_context=False, conversation_id=None, session=s)
    assert deleted == [77]


async def test_the_conversation_they_wrote_to_stops_even_if_the_list_lost_them():
    from app.multi_llm_pool import ConversationOrchestrator

    orch = object.__new__(ConversationOrchestrator)
    orch._channel_locks = {}
    task = object()
    orch._active_conversations = {5: task}
    calls = []

    async def get_state(cid):
        return {"active_user_ids": [str(OTHER)], "started_by": OTHER}  # lost update

    async def forget(cid, uid):
        calls.append("forget")

    async def stop_locked(cid):
        calls.append("stop")

    orch.storage = SimpleNamespace(get_conversation_state=get_state,
                                   forget_conversation_member=forget)
    orch._stop_locked = stop_locked
    await orch.drop_deleted_participant(5, MEMBER, instance=task)
    assert calls == ["stop", "forget"]
    calls.clear()
    await orch.drop_deleted_participant(5, MEMBER, instance=object())  # replaced
    assert calls == ["forget"]


async def test_every_reset_session_is_flagged_before_the_first_await():
    """A reply stored while the delete awaits on an earlier session finds
    its own session already flagged (PR 119 review)."""
    first = _Session(channel_id=9, speakers={MEMBER, OTHER}, session_id=11,
                     history=[{"role": "user", "content": "[m]: one"}])
    later = _Session(channel_id=8, speakers={MEMBER}, session_id=12,
                     history=[{"role": "user", "content": "[m]: two"}])
    other = _Session(channel_id=7, speakers={OTHER}, session_id=13, history=[{"role": "user", "content": "x"}])
    fake = _live_bot()
    fake._sessions = {_key(0, 9): first, _key(0, 8): later, _key(0, 7): other}
    seen = []

    async def end(sid, **k):
        seen.append((sid, later.cleared_by_delete, later.history == []))

    fake.storage.end_llm_session = end
    await BBSBot._forget_member_live_state(fake, MEMBER)
    assert seen[0] == (11, True, True)
    assert not other.cleared_by_delete and other.history
