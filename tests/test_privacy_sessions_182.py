"""Ops #182: session-row and /privacy delete follow-ups from PR 117."""
from __future__ import annotations

import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import app.discord_client as dc
from app.conversation_router import ConversationKey
from app.discord_client import BBSBot, _Session
from tests.test_fresh_chat_isolation import _restore_fake, _saved_item

MEMBER, OTHER = 3, 7


def _live_bot(blob: str | None = None, fallback: str | None = None):
    stored = {"bot_state": blob, dc._ROW_END_FALLBACK_KEY: fallback}
    bot = SimpleNamespace(
        _sessions={}, _reaction_profiles={MEMBER: {"👍": 2}, OTHER: {"🎉": 1}},
        _route_ended_at={}, _channel_contexts={},
        storage=SimpleNamespace(
            end_llm_session=AsyncMock(),
            get_runtime_kv=AsyncMock(side_effect=lambda k: stored.get(k)),
            set_runtime_kv=AsyncMock(),
        ),
    )
    bot._forget_member_in_saved_key = (
        lambda m, k: BBSBot._forget_member_in_saved_key(bot, m, k))
    bot._mark_route_ended = lambda *a, **k: BBSBot._mark_route_ended(bot, *a, **k)
    bot._settle_pending_row = BBSBot._settle_pending_row
    bot._forget_member_in_saved_state = (
        lambda m: BBSBot._forget_member_in_saved_state(bot, m))
    return bot


def _key(user_id, thread_id=None):
    return ConversationKey(guild_id=1, channel_id=2, thread_id=thread_id, user_id=user_id)


async def test_privacy_delete_drops_live_sessions_that_hold_the_member():
    bot = _live_bot()
    own = _Session(channel_id=2, session_id=11, history=[{"role": "user", "content": "mine"}])
    shared = _Session(channel_id=9, session_id=12, speakers={MEMBER, OTHER})
    other_thread = _Session(channel_id=8, session_id=13, speakers={OTHER},
                            hushed_users={MEMBER, OTHER})
    other_thread.report_attachments = [(1.0, MEMBER, "a"), (2.0, OTHER, "b")]
    other_lane = _Session(channel_id=2, session_id=14)
    bot._sessions = {
        _key(MEMBER): own, _key(0, 9): shared, _key(0, 8): other_thread, _key(OTHER): other_lane,
    }
    await BBSBot._forget_member_live_state(bot, MEMBER)
    assert set(bot._sessions) == {_key(0, 8), _key(OTHER)}
    # The shared thread's row is ended (it starts afresh); the member's own
    # row is deleted with their data, not ended here.
    bot.storage.end_llm_session.assert_awaited_once()
    assert bot.storage.end_llm_session.await_args.args[0] == 12
    assert other_thread.hushed_users == {OTHER}
    assert [a[1] for a in other_thread.report_attachments] == [OTHER]
    assert MEMBER not in bot._reaction_profiles and OTHER in bot._reaction_profiles


async def test_privacy_delete_clears_the_members_group_context_entries():
    bot = _live_bot()
    bot._channel_contexts = {5: dc._ChannelContext(messages=[
        {"user_id": MEMBER, "content": "mine"}, {"user_id": OTHER, "content": "theirs"}])}
    await BBSBot._forget_member_live_state(bot, MEMBER)
    assert [m["content"] for m in bot._channel_contexts[5].messages] == ["theirs"]


async def test_privacy_delete_fails_when_the_snapshot_cannot_be_scrubbed():
    import pytest

    bot = _live_bot()
    bot.storage.get_runtime_kv = AsyncMock(side_effect=RuntimeError("db"))
    with pytest.raises(RuntimeError):
        await BBSBot._forget_member_live_state(bot, MEMBER)


async def test_privacy_delete_scrubs_saved_fallback_jobs():
    job = lambda uid: {"guild_id": 1, "channel_id": 2, "thread_id": None, "user_id": uid,
                       "conversation_id": f"1:2:0:{uid}#a", "ended_at": 1.0, "session_id": 9}
    bot = _live_bot(fallback=json.dumps({"jobs": [job(MEMBER), job(OTHER)]}))
    await BBSBot._forget_member_live_state(bot, MEMBER)
    key, value = bot.storage.set_runtime_kv.await_args.args
    assert key == dc._ROW_END_FALLBACK_KEY
    assert [j["user_id"] for j in json.loads(value)["jobs"]] == [OTHER]


async def test_privacy_delete_scrubs_a_stored_snapshot():
    now = time.time()
    blob = json.dumps({
        "saved_at": now,
        "sessions": [
            _saved_item(now, 1),  # the member's own lane
            _saved_item(now, 2, user_id=0, thread_id=9, speakers=[MEMBER, OTHER]),
            _saved_item(now, 3, user_id=0, thread_id=8, speakers=[OTHER],
                        hushed_users=[MEMBER, OTHER]),
        ],
        "reactions": {str(MEMBER): {"👍": 1}, str(OTHER): {"🎉": 1}},
    })
    bot = _live_bot(blob)
    await BBSBot._forget_member_live_state(bot, MEMBER)
    assert bot.storage.set_runtime_kv.await_args.args[0] == "bot_state"
    saved = json.loads(bot.storage.set_runtime_kv.await_args.args[1])
    assert [s["session_id"] for s in saved["sessions"]] == [3]
    assert saved["sessions"][0]["hushed_users"] == [OTHER]
    assert list(saved["reactions"]) == [str(OTHER)]


def test_privacy_delete_clears_live_state_under_the_lock_before_deleting():
    import inspect

    src = inspect.getsource(BBSBot)
    i = src.index("_privacy_gate.mark_deleted(int(user_id))")
    assert i < src.index("_forget_member_live_state(int(user_id))", i) < src.index(
        'DELETE FROM llm_messages WHERE user_id', i)


def test_shared_session_speakers_survive_a_snapshot():
    src = __import__("inspect").getsource(BBSBot._save_runtime_state)
    assert '"speakers"' in src


async def test_restore_keeps_speakers():
    now = time.time()
    fake = _restore_fake(json.dumps({"saved_at": now, "sessions": [
        _saved_item(now, 5, user_id=0, thread_id=9, speakers=[MEMBER])], "reactions": {}}))
    fake.storage.list_runtime_kv = AsyncMock(return_value=[])
    await BBSBot._restore_runtime_state(fake)
    assert fake._sessions[_key(0, 9)].speakers == {MEMBER}


async def test_a_failed_end_job_record_is_kept_apart_from_the_snapshot():
    """Item 1: an end job that could not be recorded is kept under its own
    key (a restart's snapshot does not overwrite it), and the next start
    ends its row and clears the key."""
    now = time.time()
    fake = _restore_fake(json.dumps({"saved_at": now, "sessions": [_saved_item(now, 12)],
                                     "reactions": {}}))
    fake.storage.route_reset_after = AsyncMock(side_effect=RuntimeError("db"))
    fake.storage.list_runtime_kv = AsyncMock(return_value=[])
    fake.storage.set_runtime_kv = AsyncMock(side_effect=[RuntimeError("db"), None, None])
    fake.storage.end_llm_session = AsyncMock()
    fake._store_route_end_marker = AsyncMock()
    fake._end_saved_row_in_background = (
        lambda *a, **k: BBSBot._end_saved_row_in_background(fake, *a, **k))
    await BBSBot._restore_runtime_state(fake)
    key, value = [c.args for c in fake.storage.set_runtime_kv.await_args_list
                  if c.args[0] == dc._ROW_END_FALLBACK_KEY][-1]
    assert [j["session_id"] for j in json.loads(value)["jobs"]] == [12]
    fake.storage.del_runtime_kv.assert_any_await("bot_state")
    assert await dc._drain_pending_end_writes(timeout=5) == 0

    # The next start (after any snapshot) ends that row and clears the key.
    nxt = _restore_fake("")
    nxt.storage.get_runtime_kv = AsyncMock(
        side_effect=lambda k: value if k == dc._ROW_END_FALLBACK_KEY else None)
    nxt.storage.list_runtime_kv = AsyncMock(return_value=[])
    await BBSBot._restore_runtime_state(nxt)
    assert nxt._sessions == {}
    assert len(nxt.background_ends) == 1 and nxt.background_ends[0][1]["session_id"] == 12
    nxt.storage.del_runtime_kv.assert_awaited_once_with(dc._ROW_END_FALLBACK_KEY)


async def test_a_pending_reset_marker_job_blocks_restore():
    """Item 3: a /llm reset whose marker is still being retried holds at
    restore as a stored reset marker would."""
    now = time.time()
    job = {"guild_id": 1, "channel_id": 2, "thread_id": None, "user_id": MEMBER,
           "conversation_id": "1:2:0:3", "ended_at": now - 5, "session_id": None,
           "marker_kind": "reset", "marker_only": True}
    fake = _restore_fake(json.dumps({"saved_at": now, "sessions": [_saved_item(now, 12)],
                                     "reactions": {}}))
    fake.storage.list_runtime_kv = AsyncMock(return_value=[(f"{dc._ROW_END_JOB_PREFIX}r1", json.dumps(job))])
    await BBSBot._restore_runtime_state(fake)
    assert _key(MEMBER) not in fake._sessions
    kinds = [k.get("marker_kind") for _, k in fake.background_ends]
    assert "reset" in kinds


async def test_a_reset_before_the_session_started_does_not_block_restore():
    now = time.time()
    job = {"guild_id": 1, "channel_id": 2, "thread_id": None, "user_id": MEMBER,
           "conversation_id": "1:2:0:3", "ended_at": now - 3600, "session_id": None,
           "marker_kind": "reset", "marker_only": True}
    fake = _restore_fake(json.dumps({"saved_at": now, "sessions": [_saved_item(now, 12)],
                                     "reactions": {}}))
    fake.storage.list_runtime_kv = AsyncMock(return_value=[(f"{dc._ROW_END_JOB_PREFIX}r1", json.dumps(job))])
    await BBSBot._restore_runtime_state(fake)
    assert _key(MEMBER) in fake._sessions


async def test_a_marker_only_job_stores_the_marker_and_clears(tmp_path):
    from app.storage import Storage

    st = Storage(str(tmp_path / "t.db"))
    await st.init()
    try:
        key = _key(MEMBER)
        fake = SimpleNamespace(storage=st)
        fake._store_route_end_marker = (
            lambda *a, **k: BBSBot._store_route_end_marker(fake, *a, **k))
        ended = time.time() - 30
        BBSBot._end_saved_row_in_background(
            fake, key, key.to_db_string(), ended, marker_kind="reset", marker_only=True)
        assert await dc._drain_pending_end_writes(timeout=5) == 0
        assert await st.list_runtime_kv(dc._ROW_END_JOB_PREFIX) == []
        assert await st.route_reset_after(1, key.to_db_string(), dc._iso_utc(ended - 10))
    finally:
        await st.close_all_connections(checkpoint=False)


def test_reset_retries_a_failed_marker():
    import inspect

    src = inspect.getsource(BBSBot)
    helper = src[src.index("async def _store_reset_marker()"):]
    helper = helper[:helper.index("old = self._sessions.pop(key, None)")]
    assert "if marker is None:" in helper
    assert 'marker_kind="reset", marker_only=True' in helper

async def test_unsaved_fallback_jobs_wait_for_the_next_snapshot_save(monkeypatch):
    """PR 119 review: when the fallback write fails at start, the snapshot
    is still dropped (keeping it would replay restored sessions), and the
    jobs are written by the next snapshot save instead of lost."""
    async def no_sleep(_s):
        return None

    monkeypatch.setattr(dc.asyncio, "sleep", no_sleep)
    job = {"route": "1:2:0:3", "ended_at": 5.0, "user_id": MEMBER}
    other = {"route": "1:2:0:7", "ended_at": 5.0, "user_id": OTHER}
    writes: list[tuple[str, str]] = []
    fail = {"on": True}

    async def set_kv(k, v):
        if fail["on"]:
            raise RuntimeError("disk")
        writes.append((k, v))

    bot = SimpleNamespace(
        _row_end_job_records=None, _row_end_job_failed=[job, other],
        _sessions={}, _reaction_profiles={},
        storage=SimpleNamespace(set_runtime_kv=AsyncMock(side_effect=set_kv),
                                del_runtime_kv=AsyncMock()),
    )
    await BBSBot._finish_runtime_restore(bot, drop_snapshot=True)
    assert bot.storage.set_runtime_kv.await_count == 3
    bot.storage.del_runtime_kv.assert_awaited_once_with("bot_state")
    assert bot._row_end_fallback_unsaved == [job, other]

    # A /privacy delete before the save drops the member's job.
    bot.storage.get_runtime_kv = AsyncMock(return_value=None)
    bot._forget_member_in_saved_key = (
        lambda m, k: BBSBot._forget_member_in_saved_key(bot, m, k))
    fail["on"] = False
    await BBSBot._forget_member_in_saved_state(bot, MEMBER)
    assert bot._row_end_fallback_unsaved == [other]

    await BBSBot._save_runtime_state(bot)
    assert [k for k, _ in writes] == [dc._ROW_END_FALLBACK_KEY, "bot_state"]
    assert json.loads(writes[0][1]) == {"jobs": [other]}
    assert bot._row_end_fallback_unsaved is None
