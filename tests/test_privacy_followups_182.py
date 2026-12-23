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


async def test_a_delete_during_the_report_start_write_shows_no_preview():
    """Done/submit: the delete lands while the report-start entry is written,
    so the held draft is not previewed (ops #182)."""
    from app.discord_client import _PRIVACY_DRAFT_GONE_NOTE

    async def get_draft(_id):
        raise AssertionError("the draft is not read again")

    bot, msg, replies = _interview_bot(get_draft)
    msg.content = "done"

    async def start_written(*a, **k):
        _delete(MEMBER)

    async def preview(*a, **k):
        raise AssertionError("no preview of a deleted draft")

    bot._maybe_log_and_notify_report_start = start_written
    bot._show_interview_submit_preview = preview

    async def _turn():
        privacy_gate.start_turn(MEMBER)
        await BBSBot._handle_interview_message(
            bot, msg, {"id": 4, "status": "active", "title": "t", "description": "d"},
        )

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


async def test_a_multi_model_reply_after_an_interjectors_delete_is_dropped():
    """Ops #182 item 13: MEMBER interjects, then deletes their data while
    the round runs: the replies written after it are not sent or stored."""
    from unittest.mock import AsyncMock

    from app.multi_llm_pool import ConversationOrchestrator, PersonalityConfig

    storage = SimpleNamespace(
        add_user_to_conversation=AsyncMock(),
        get_conversation_state=AsyncMock(return_value={"active": True}),
        update_conversation_round=AsyncMock(),
        stop_multi_llm_conversation=AsyncMock(),
    )
    orch = ConversationOrchestrator(pool=SimpleNamespace(), storage=storage)
    orch._message_queues[7] = asyncio.Queue()

    async def _interject():
        privacy_gate.start_turn(MEMBER)
        return await orch.queue_user_message(7, MEMBER, "m", "my secret")

    assert await asyncio.create_task(_interject())
    handed: list = []

    async def on_response(name, text):
        handed.append(name)

    async def fake_round(channel_id, personalities, messages, on_response=None, **kw):
        await on_response("Claude", "before")
        _delete(MEMBER)
        await on_response("Gemini", "after")
        await on_response(None, None)  # typing still goes through
        return [("Claude", "before")]

    orch.pool = SimpleNamespace(orchestrate_conversation_round=fake_round)
    personality = PersonalityConfig(id=1, name="Claude", system_prompt="", model_override=None,
                                    temperature=None, search_method="none", enable_search=False)

    async def _loop():
        privacy_gate.start_turn(OTHER)
        await orch._conversation_loop(
            channel_id=7, personalities=[personality], initial_message="hi",
            user_id=OTHER, username="o", channel_name="c", max_rounds=1,
            compression_threshold=10, on_response=on_response)

    await asyncio.create_task(_loop())
    assert handed == ["Claude", None, "_system_notice"]  # the closing notice quotes no one


def test_the_multi_model_store_checks_before_and_after():
    src = inspect.getsource(BBSBot)
    at = src.index('f"{personality_name}: {to_store}"')
    before = src[at - 1500:at]
    assert "and not _reply_tainted()" in before
    after = src[at:at + 900]
    assert "if stored_id and _reply_tainted():" in after
    assert "await self.storage.delete_llm_message(stored_id)" in after


async def test_a_delete_during_extraction_ends_the_interview(monkeypatch):
    """Extraction finds nothing, so no draft is re-read: the delete that
    landed during the model call still ends the turn (ops #182)."""
    import app.report_interview as ri
    from app.discord_client import _PRIVACY_DRAFT_GONE_NOTE

    async def extract(content, draft, client):
        _delete(MEMBER)
        return {}

    async def follow_up(*a, **k):
        raise AssertionError("no follow-up from a deleted draft")

    monkeypatch.setattr(ri, "extract_from_message", extract)
    monkeypatch.setattr(ri, "generate_follow_up", follow_up)

    async def get_draft(_id):
        raise AssertionError("the draft is not read again")

    bot, msg, replies = _interview_bot(get_draft)

    async def _turn():
        privacy_gate.start_turn(MEMBER)
        await BBSBot._handle_interview_message(bot, msg, {"id": 4, "status": "active"})

    await asyncio.create_task(_turn())
    assert replies == [_PRIVACY_DRAFT_GONE_NOTE]


async def test_a_follow_up_written_during_a_delete_is_not_posted(monkeypatch):
    import app.report_interview as ri
    from app.discord_client import _PRIVACY_DRAFT_GONE_NOTE

    async def extract(content, draft, client):
        return {}

    async def follow_up(*a, **k):
        _delete(MEMBER)
        return "What happens after it crashes on start?"

    monkeypatch.setattr(ri, "extract_from_message", extract)
    monkeypatch.setattr(ri, "generate_follow_up", follow_up)

    async def get_draft(_id):
        raise AssertionError("the draft is not read again")

    bot, msg, replies = _interview_bot(get_draft)

    async def _turn():
        privacy_gate.start_turn(MEMBER)
        await BBSBot._handle_interview_message(bot, msg, {"id": 4, "status": "active"})

    await asyncio.create_task(_turn())
    assert replies == [_PRIVACY_DRAFT_GONE_NOTE]


async def test_a_quick_report_waits_out_a_delete_and_is_not_filed():
    """The delete holds the reporter's lock when the save starts: the save
    waits for it, sees the delete, and files nothing (ops #182)."""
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
    lock = privacy_gate.write_lock(OTHER)
    await lock.acquire()  # the delete is running

    async def _turn():
        privacy_gate.start_turn(OTHER)
        return await BBSBot._execute_report_creation(
            bot, req, SimpleNamespace(id=1), user, message=None,
            skip_confirmation=True, origin_session=_Session(channel_id=9))

    task = asyncio.create_task(_turn())
    for _ in range(20):
        await asyncio.sleep(0)
    privacy_gate.mark_deleted(OTHER)
    privacy_gate.finish_delete(OTHER)
    lock.release()
    assert await task == _REPORT_DATA_DELETED_NOTE
    create.assert_not_awaited()


async def test_a_quick_report_whose_source_resets_during_the_wait_is_not_filed():
    """Another member's delete resets the source conversation while the save
    waits for the reporter's lock (ops #182)."""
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
    source = _Session(channel_id=9)
    lock = privacy_gate.write_lock(OTHER)
    await lock.acquire()  # unrelated work holds the reporter's lock

    async def _turn():
        privacy_gate.start_turn(OTHER)
        return await BBSBot._execute_report_creation(
            bot, req, SimpleNamespace(id=1), user, message=None,
            skip_confirmation=True, origin_session=source)

    task = asyncio.create_task(_turn())
    for _ in range(20):
        await asyncio.sleep(0)
    source.cleared_by_delete = True  # MEMBER's delete reset it meanwhile
    lock.release()
    assert await task == _REPORT_DATA_DELETED_NOTE
    create.assert_not_awaited()


async def test_a_quick_report_whose_source_resets_during_the_save_is_removed():
    """Another member's delete takes their own lock, so it can reset the
    source while the report row is saved: the row goes again and nothing is
    filed (PR 122 council)."""
    from unittest.mock import AsyncMock

    from app.discord_client import _REPORT_DATA_DELETED_NOTE

    source = _Session(channel_id=9)

    async def create_report(**k):
        source.cleared_by_delete = True  # MEMBER's delete lands mid-save
        return 41

    removed = AsyncMock(return_value=True)
    filed = AsyncMock(side_effect=AssertionError("nothing is filed"))
    bot = SimpleNamespace(
        _report_block_reason=lambda *a, **k: None,
        storage=SimpleNamespace(
            get_report_repo=AsyncMock(return_value=(1, "ChatMaster", "u", "bug", 1)),
            create_report=create_report,
            delete_new_report=removed,
            update_report_target_repo=filed,
        ),
    )
    req = SimpleNamespace(project="ChatMaster", category="bug", title="t",
                          details="d", extra_labels=None)
    user = SimpleNamespace(id=OTHER, name="o", display_name="o", discriminator="0")

    async def _turn():
        privacy_gate.start_turn(OTHER)
        return await BBSBot._execute_report_creation(
            bot, req, SimpleNamespace(id=1), user, message=None,
            skip_confirmation=True, origin_session=source)

    assert await asyncio.create_task(_turn()) == _REPORT_DATA_DELETED_NOTE
    removed.assert_awaited_once_with(41)
    filed.assert_not_awaited()


async def test_delete_new_report_removes_only_a_bare_new_row(tmp_path, monkeypatch):
    from app.storage import Storage

    path = str(tmp_path / "r.sqlite3")
    monkeypatch.setenv("DB_PATH", path)
    st = Storage(path)
    await st.init()
    try:
        bare = await st.create_report(guild_id=1, user_id=OTHER, category="error", title="t", details="d")
        filed = await st.create_report(guild_id=1, user_id=OTHER, category="error", title="t2", details="d")
        await st.update_report_github_url(filed, "https://example.invalid/1")
        assert await st.delete_new_report(bare) is True
        assert await st.delete_new_report(filed) is False
        assert await st.get_report(filed) is not None
    finally:
        await st.close_all_connections()


async def test_a_queued_interjection_deleted_while_it_waits_is_not_sent():
    """MEMBER interjects, then deletes their data before the loop drains the
    queue: the text never reaches the models, and the loop goes on for the
    others (ops #182)."""
    from unittest.mock import AsyncMock

    from app.multi_llm_pool import ConversationOrchestrator, PersonalityConfig

    storage = SimpleNamespace(
        add_user_to_conversation=AsyncMock(),
        get_conversation_state=AsyncMock(return_value={"active": True}),
        update_conversation_round=AsyncMock(),
        stop_multi_llm_conversation=AsyncMock(),
    )
    orch = ConversationOrchestrator(pool=SimpleNamespace(), storage=storage)
    orch._message_queues[7] = asyncio.Queue()

    async def _interject():
        privacy_gate.start_turn(MEMBER)
        return await orch.queue_user_message(7, MEMBER, "m", "my secret")

    assert await asyncio.create_task(_interject())
    _delete(MEMBER)  # before the loop takes it
    seen: list = []
    handed: list = []

    async def on_response(name, text):
        handed.append(name)

    async def fake_round(channel_id, personalities, messages, on_response=None, **kw):
        seen.extend(m["content"] for m in messages)
        await on_response("Claude", "reply")
        return [("Claude", "reply")]

    orch.pool = SimpleNamespace(orchestrate_conversation_round=fake_round)
    personality = PersonalityConfig(id=1, name="Claude", system_prompt="", model_override=None,
                                    temperature=None, search_method="none", enable_search=False)

    async def _loop():
        privacy_gate.start_turn(OTHER)
        await orch._conversation_loop(
            channel_id=7, personalities=[personality], initial_message="hi",
            user_id=OTHER, username="o", channel_name="c", max_rounds=1,
            compression_threshold=10, on_response=on_response)

    await asyncio.create_task(_loop())
    assert not any("my secret" in c for c in seen)
    assert "Claude" in handed  # not tainted by a message it never used


async def test_a_refused_draft_write_after_the_delete_says_the_draft_is_gone():
    """A screenshot description outlasts the delete, so the attachment write
    is refused: the reply says the draft was deleted, not that it is being
    submitted (ops #182)."""
    from app.discord_client import _PRIVACY_DRAFT_GONE_NOTE

    async def refused(*a, **k):
        raise AssertionError("no status lookup for a deleted draft")

    bot, msg, replies = _interview_bot(lambda _id: None)
    bot._draft_refused_reply = refused

    async def _turn():
        privacy_gate.start_turn(MEMBER)
        _delete(MEMBER)
        await BBSBot._reply_draft_edit_not_saved(bot, msg, {"id": 4}, attachments_saved=1)

    await asyncio.create_task(_turn())
    assert replies == [_PRIVACY_DRAFT_GONE_NOTE]


async def _relay(event_after_lookup):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, MagicMock

    from app.discord_client import BBSBot

    bot = MagicMock()
    bot.storage.get_report_start_event_for_draft = AsyncMock(side_effect=[None, event_after_lookup])
    bot.storage.create_report_start_event = AsyncMock(return_value=1)
    bot.storage.mark_report_start_event_notified = AsyncMock()
    bot.report_automation = SimpleNamespace(enabled=True, notify_only_verified_software_reports=False)
    destination = MagicMock()
    destination.send = AsyncMock()
    bot._get_report_relay_destination = AsyncMock(return_value=destination)
    bot._format_report_start_notification = MagicMock(return_value="relay")
    message = MagicMock()
    message.content = "the app crashes"
    message.author.id = MEMBER
    draft = {"id": 5, "guild_id": 1, "user_id": str(MEMBER), "project": "p", "category": "error"}
    await BBSBot._maybe_log_and_notify_report_start(bot, message, draft)
    return destination.send


async def test_the_report_start_relay_is_not_sent_once_the_draft_is_deleted():
    """The member's delete removed the draft and its start entry while the
    relay destination was looked up: their name and words are not relayed
    (ops #182)."""
    send = await _relay(None)
    send.assert_not_awaited()
    send = await _relay({"id": 1})
    send.assert_awaited_once()


async def test_the_report_start_relay_waits_out_a_running_delete_and_is_not_sent():
    """The member's delete holds their lock when the relay is about to go:
    the check and the send wait for it, then see it (PR 123 council)."""
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, MagicMock

    from app.discord_client import BBSBot

    bot = MagicMock()
    bot.storage.get_report_start_event_for_draft = AsyncMock(side_effect=[None, {"id": 1}])
    bot.storage.create_report_start_event = AsyncMock(return_value=1)
    bot.storage.mark_report_start_event_notified = AsyncMock()
    bot.report_automation = SimpleNamespace(enabled=True, notify_only_verified_software_reports=False)
    destination = MagicMock()
    destination.send = AsyncMock()
    bot._get_report_relay_destination = AsyncMock(return_value=destination)
    bot._format_report_start_notification = MagicMock(return_value="relay")
    message = MagicMock()
    message.content = "the app crashes"
    message.author.id = MEMBER
    draft = {"id": 5, "guild_id": 1, "user_id": str(MEMBER), "project": "p", "category": "error"}
    lock = privacy_gate.write_lock(MEMBER)
    await lock.acquire()  # the delete is running

    async def _turn():
        privacy_gate.start_turn(MEMBER)
        await BBSBot._maybe_log_and_notify_report_start(bot, message, draft)

    task = asyncio.create_task(_turn())
    for _ in range(20):
        await asyncio.sleep(0)
    destination.send.assert_not_awaited()
    privacy_gate.mark_deleted(MEMBER)
    privacy_gate.finish_delete(MEMBER)
    lock.release()
    await task
    destination.send.assert_not_awaited()


async def test_the_report_start_relay_sends_under_the_members_lock():
    """A delete that starts while the relay is sending waits for the send
    (PR 123 council)."""
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, MagicMock

    from app.discord_client import BBSBot

    held = []

    async def _send(text):
        held.append(privacy_gate.write_lock(MEMBER).locked())

    bot = MagicMock()
    bot.storage.get_report_start_event_for_draft = AsyncMock(side_effect=[None, {"id": 1}])
    bot.storage.create_report_start_event = AsyncMock(return_value=1)
    bot.storage.mark_report_start_event_notified = AsyncMock()
    bot.report_automation = SimpleNamespace(enabled=True, notify_only_verified_software_reports=False)
    destination = MagicMock()
    destination.send = _send
    bot._get_report_relay_destination = AsyncMock(return_value=destination)
    bot._format_report_start_notification = MagicMock(return_value="relay")
    message = MagicMock()
    message.content = "the app crashes"
    message.author.id = MEMBER
    draft = {"id": 5, "guild_id": 1, "user_id": str(MEMBER), "project": "p", "category": "error"}

    async def _turn():
        privacy_gate.start_turn(MEMBER)
        await BBSBot._maybe_log_and_notify_report_start(bot, message, draft)

    await asyncio.create_task(_turn())
    assert held == [True]


async def test_a_delete_during_an_attachment_download_sends_nothing_to_a_model(monkeypatch):
    """The member deletes their data while their screenshot downloads: it is
    not described, and the message is not sent for extraction (ops #182)."""
    import app.report_interview as ri
    import app.screenshot_describer as sd
    from app.discord_client import _PRIVACY_DRAFT_GONE_NOTE

    from unittest.mock import MagicMock

    no_describer = MagicMock()

    async def extract(*a, **k):
        raise AssertionError("nothing is extracted after the delete")

    monkeypatch.setattr(sd, "get_screenshot_describer", no_describer)
    monkeypatch.setattr(ri, "extract_from_message", extract)

    async def read():
        _delete(MEMBER)
        return b"png"

    bot, msg, replies = _interview_bot(None)
    msg.attachments = [SimpleNamespace(size=10, filename="shot.png", content_type="image/png",
                                       url="u", read=read)]

    async def _turn():
        privacy_gate.start_turn(MEMBER)
        await BBSBot._handle_interview_message(bot, msg, {"id": 4, "status": "active"})

    await asyncio.create_task(_turn())
    assert replies == [_PRIVACY_DRAFT_GONE_NOTE]
    # Asserted here: the handler would catch an error raised inside it.
    no_describer.assert_not_called()


async def test_a_delete_during_the_attachment_reaction_sends_nothing_to_the_model(monkeypatch):
    import app.report_interview as ri
    from app.discord_client import _PRIVACY_DRAFT_GONE_NOTE

    async def extract(*a, **k):
        raise AssertionError("nothing is extracted after the delete")

    monkeypatch.setattr(ri, "extract_from_message", extract)

    async def react(_emoji):
        _delete(MEMBER)

    bot, msg, replies = _interview_bot(None)
    bot.storage.add_draft_attachment = lambda *a, **k: _noop()
    msg.attachments = [SimpleNamespace(size=10, filename="notes.txt", content_type="text/plain",
                                       url="u")]
    msg.add_reaction = react

    async def _turn():
        privacy_gate.start_turn(MEMBER)
        await BBSBot._handle_interview_message(bot, msg, {"id": 4, "status": "active"})

    await asyncio.create_task(_turn())
    assert replies == [_PRIVACY_DRAFT_GONE_NOTE]


async def test_a_delete_during_the_describe_call_sends_no_image_and_saves_nothing(monkeypatch):
    """The member deletes their data while the model call is being prepared:
    the hook right before the send stops it, and no description is written
    to the draft (ops #182)."""
    import app.report_interview as ri
    import app.screenshot_describer as sd
    from app.discord_client import _PRIVACY_DRAFT_GONE_NOTE

    sent = []

    class _Client:
        async def complete(self, user_id, messages, **kw):
            await asyncio.sleep(0)
            _delete(MEMBER)  # lands during the call's own awaits
            if kw.get("before_send") is not None:
                kw["before_send"]()
            sent.append(messages)
            return "a description"

    async def extract(*a, **k):
        raise AssertionError("nothing is extracted after the delete")

    monkeypatch.setattr(sd, "get_screenshot_describer", lambda _c: sd.ScreenshotDescriber(_Client()))
    monkeypatch.setattr(ri, "extract_from_message", extract)
    sd._rate_limit_cache.pop(MEMBER, None)

    async def read():
        return b"png"

    writes = []

    async def no_write(*a, **k):
        writes.append(k)  # recorded: the handler catches what is raised here
        return True

    bot, msg, replies = _interview_bot(None)
    bot.storage.add_draft_attachment = no_write
    msg.attachments = [SimpleNamespace(size=10, filename="shot.png", content_type="image/png",
                                       url="u", read=read)]

    async def _turn():
        privacy_gate.start_turn(MEMBER)
        await BBSBot._handle_interview_message(bot, msg, {"id": 4, "status": "active"})

    await asyncio.create_task(_turn())
    assert sent == []
    assert writes == []
    assert replies == [_PRIVACY_DRAFT_GONE_NOTE]


async def test_an_image_over_the_describer_size_limit_is_not_sent():
    import app.screenshot_describer as sd

    calls = []

    class _Client:
        async def complete(self, *a, **k):
            calls.append(a)  # recorded: the describer catches what is raised here
            return "a description"

    sd._rate_limit_cache.pop(OTHER, None)
    desc, err = await sd.ScreenshotDescriber(_Client()).describe_screenshot(
        b"x" * (sd.MAX_FILE_SIZE + 1), "image/png", OTHER)
    assert desc is None and err
    assert calls == []
    assert OTHER not in sd._rate_limit_cache or not sd._rate_limit_cache[OTHER]
