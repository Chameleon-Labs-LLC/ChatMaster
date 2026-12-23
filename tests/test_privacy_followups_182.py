"""Ops #182 follow-ups after PR 119: commands caught by the member's own
delete say nothing was saved, a refused multi-model start leaves the running
conversation alone, and a reset session's report state ends with it."""
from __future__ import annotations

import asyncio
import inspect
from types import SimpleNamespace

from app import privacy_gate
from app.discord_client import BBSBot, _PRIVACY_SKIPPED_NOTE, _Session
from tests.test_privacy_sessions_182 import MEMBER, OTHER, _key, _live_bot
from tests.test_privacy_turn_gate_182 import _delete


def test_location_plan_and_away_check_the_save_before_confirming():
    src = inspect.getsource(BBSBot)
    for call, ok in (
        ("await self.storage.set_location(", '"Location updated."'),
        ("await self.storage.set_user_plan(", 'f"Plan updated: {clean_status}"'),
        ("await self.storage.set_away(", 'f"Away status set: {clean_msg}"'),
    ):
        at = src.index(call)
        assert src[at - 30:at].rstrip().endswith("saved ="), call
        between = src[at:src.index(ok, at)]
        assert "if saved is False:" in between, call
        assert "_PRIVACY_SKIPPED_NOTE" in between, call
        assert "return" in between, call
    assert "data was deleted" in _PRIVACY_SKIPPED_NOTE


async def test_a_deleted_starter_does_not_stop_the_running_conversation():
    from app.multi_llm_pool import ConversationOrchestrator

    orch = object.__new__(ConversationOrchestrator)
    running = object()
    orch._active_conversations = {5: running}
    orch._message_queues = {5: asyncio.Queue()}
    orch._channel_locks = {}
    stopped = []

    async def stop_locked(cid):
        stopped.append(cid)
    orch._stop_locked = stop_locked
    orch.storage = SimpleNamespace()  # any storage call would fail the test

    async def _turn():
        privacy_gate.start_turn(MEMBER)
        _delete(MEMBER)  # the delete lands before the start gets the lock
        await orch.start_conversation(5, ["A", "B"], "hi", MEMBER, "m", "general")

    await asyncio.create_task(_turn())
    assert stopped == []
    assert orch._active_conversations == {5: running}


async def test_a_reset_session_ends_the_report_under_way():
    bot = _live_bot()
    start = {"role": "user", "content": "[m]: report this"}
    shared = _Session(channel_id=9, speakers={MEMBER, OTHER}, history=[start],
                      in_report=True, report_start_turn=start,
                      report_starter_id=MEMBER, report_shared_context=True)
    kept_start = {"role": "user", "content": "[o]: mine"}
    other = _Session(channel_id=8, speakers={OTHER}, history=[kept_start],
                     in_report=True, report_start_turn=kept_start,
                     report_starter_id=OTHER)
    bot._sessions = {_key(0, 9): shared, _key(0, 8): other}
    await BBSBot._forget_member_live_state(bot, MEMBER)
    assert shared.cleared_by_delete
    assert (shared.in_report, shared.report_start_turn, shared.report_starter_id,
            shared.report_shared_context) == (False, None, None, False)
    # A session the member never spoke in keeps its report.
    assert other.in_report and other.report_start_turn is kept_start
    assert other.report_starter_id == OTHER


def _interview_bot(get_draft):
    replies = []
    bot = SimpleNamespace(
        storage=SimpleNamespace(get_report_draft=get_draft),
        llm_client=object(),
    )
    bot._reply_draft_deleted = lambda m: BBSBot._reply_draft_deleted(bot, m)
    bot._maybe_log_and_notify_report_start = lambda *a, **k: _noop()
    bot._draft_write_after_submit = lambda *a, **k: _true()
    msg = SimpleNamespace(
        content="it crashes on start", attachments=[], guild=None,
        author=SimpleNamespace(id=MEMBER),
        reply=lambda text, **k: _record(replies, text),
    )
    return bot, msg, replies


async def _noop():
    return None


async def _true():
    return True


async def _record(replies, text):
    replies.append(text)


async def test_an_interview_message_after_the_delete_uses_no_stale_draft():
    from app.discord_client import _PRIVACY_DRAFT_GONE_NOTE

    async def get_draft(_id):
        raise AssertionError("the draft is not read again")

    bot, msg, replies = _interview_bot(get_draft)

    async def _turn():
        privacy_gate.start_turn(MEMBER)
        _delete(MEMBER)
        await BBSBot._handle_interview_message(bot, msg, {"id": 4, "status": "active"})

    await asyncio.create_task(_turn())
    assert replies == [_PRIVACY_DRAFT_GONE_NOTE]


async def test_a_draft_removed_during_the_turn_ends_it(monkeypatch):
    import app.report_interview as ri
    from app.discord_client import _PRIVACY_DRAFT_GONE_NOTE

    async def extract(content, draft, client):
        return {"description": "it crashes"}

    async def follow_up(*a, **k):
        raise AssertionError("no follow-up from a deleted draft")

    monkeypatch.setattr(ri, "extract_from_message", extract)
    monkeypatch.setattr(ri, "generate_follow_up", follow_up)

    async def get_draft(_id):
        return None  # the delete removed the row meanwhile

    bot, msg, replies = _interview_bot(get_draft)

    async def _turn():
        privacy_gate.start_turn(MEMBER)
        await BBSBot._handle_interview_message(bot, msg, {"id": 4, "status": "active"})

    await asyncio.create_task(_turn())
    assert replies == [_PRIVACY_DRAFT_GONE_NOTE]


async def test_a_quick_report_from_a_reset_conversation_is_not_filed():
    from unittest.mock import AsyncMock

    from app.discord_client import _REPORT_DATA_DELETED_NOTE

    create = AsyncMock(side_effect=AssertionError("nothing is filed"))
    bot = SimpleNamespace(
        _report_block_reason=lambda *a, **k: None,
        storage=SimpleNamespace(
            get_report_repo=AsyncMock(return_value=(1, "ChatMaster", "u", "bug", 1)),
            create_report=create,
        ),
    )
    req = SimpleNamespace(project="ChatMaster", category="bug", title="t",
                          details="d", extra_labels=None)
    user = SimpleNamespace(id=OTHER, name="o", display_name="o", discriminator="0")
    guild = SimpleNamespace(id=1)
    reset = _Session(channel_id=9)
    reset.cleared_by_delete = True

    async def _turn(session):
        privacy_gate.start_turn(OTHER)
        return await BBSBot._execute_report_creation(
            bot, req, guild, user, message=None, skip_confirmation=True,
            origin_session=session)

    assert await asyncio.create_task(_turn(reset)) == _REPORT_DATA_DELETED_NOTE

    async def _own_delete():
        privacy_gate.start_turn(OTHER)
        _delete(OTHER)
        return await BBSBot._execute_report_creation(
            bot, req, guild, user, message=None, skip_confirmation=True,
            origin_session=_Session(channel_id=9))

    assert await asyncio.create_task(_own_delete()) == _REPORT_DATA_DELETED_NOTE
    create.assert_not_awaited()
