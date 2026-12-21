"""ChatMaster-ops issue 146: a spam incident saved while no alert channel was
usable is posted for review once a channel is set."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.anti_spam import build_backfill_payload
from app.discord_client import BBSBot, SpamBanProposalView
from app.storage import Storage


@pytest.fixture
async def db(tmp_path, monkeypatch):
    path = str(tmp_path / "backfill.sqlite3")
    monkeypatch.setenv("DB_PATH", path)
    storage = Storage(path)
    await storage.init()
    yield storage
    await storage.close_all_connections()


async def _incident(storage, guild_id=1, accounts=(7,), **kw) -> int:
    return await storage.create_spam_incident(
        guild_id=guild_id, fingerprint="free nitro", trigger_type="cross_channel",
        account_ids=list(accounts), sample_content="free `nitro`", channels_hit=[100, 101],
        deleted_message_count=4,
        other_messages={"7": [{"channel_name": "general", "jump_url": "u", "snippet": "hi"}]},
        timeout_expires_at="2026-06-27T12:00:00Z", alert_channel_id=0, **kw,
    )


class _Channel:
    def __init__(self, cid=555, fail_after=None):
        self.id = cid
        self.sent = []
        self.fail_after = fail_after

    async def send(self, **kwargs):
        if self.fail_after is not None and len(self.sent) >= self.fail_after:
            raise RuntimeError("Missing Permissions")
        self.sent.append(kwargs)
        return SimpleNamespace(id=9000 + len(self.sent))


def _bot(storage, alert_channel_ids=None, user_id=None):
    """A stub bot. `alert_channel_ids` lists what the alert channel setting
    reads on each check (the last value repeats); by default it is the
    channel being posted to."""
    from app.discord_client import BBSBot

    bot = SimpleNamespace(storage=storage, _spam_backfill_locks={},
                          user=SimpleNamespace(id=user_id) if user_id else None)
    bot._spam_backfill_lock = lambda guild_id: BBSBot._spam_backfill_lock(bot, guild_id)
    bot._posted_review_messages = (
        lambda channel, incs: BBSBot._posted_review_messages(bot, channel, incs))
    from unittest.mock import MagicMock
    bot.add_view = MagicMock()
    reads = list(alert_channel_ids or [])

    async def resolve(guild_id):
        if not reads:
            return bot._target
        return reads.pop(0) if len(reads) > 1 else reads[0]

    bot._resolve_spam_alert_channel = resolve
    return bot


async def _post(storage, channel, guild_id=1, limit=10, bot=None):
    bot = bot or _bot(storage)
    bot._target = channel.id
    return await BBSBot._post_unreported_spam_incidents(
        bot, SimpleNamespace(id=guild_id), channel, limit=limit)


async def test_unreported_incident_is_posted_and_becomes_reviewable(db):
    iid = await _incident(db)
    assert await db.get_pending_spam_incidents() == []  # the bug: nothing to act on
    channel = _Channel()

    assert await _post(db, channel) == (1, 0, None)

    sent = channel.sent[0]
    assert isinstance(sent["view"], SpamBanProposalView)
    assert sent["view"].incident_id == iid
    assert "<@7>" in sent["embed"].description
    inc = await db.get_spam_incident(iid)
    assert inc["alert_channel_id"] == 555 and inc["alert_message_id"] == 9001
    # Now picked up by the startup re-registration of the buttons.
    assert [p["id"] for p in await db.get_pending_spam_incidents()] == [iid]


async def test_second_run_posts_nothing(db):
    await _incident(db)
    channel = _Channel()
    await _post(db, channel)
    assert await _post(db, channel) == (0, 0, None)
    assert len(channel.sent) == 1


async def test_other_guild_and_resolved_incidents_are_left_alone(db):
    mine = await _incident(db, guild_id=1)
    other = await _incident(db, guild_id=2)
    done = await _incident(db, guild_id=1)
    await db.resolve_spam_incident(done, "dismissed", 42)
    channel = _Channel()

    assert await _post(db, channel, guild_id=1) == (1, 0, None)

    assert channel.sent[0]["view"].incident_id == mine
    assert (await db.get_spam_incident(other))["alert_message_id"] is None
    assert (await db.get_spam_incident(done))["alert_message_id"] is None
    assert await db.count_unreported_spam_incidents(2) == 1


async def test_limit_leaves_the_rest_waiting_oldest_first(db):
    ids = [await _incident(db) for _ in range(3)]
    channel = _Channel()
    assert await _post(db, channel, limit=2) == (2, 1, None)
    assert [s["view"].incident_id for s in channel.sent] == ids[:2]
    assert await _post(db, channel, limit=2) == (1, 0, None)


async def test_send_failure_keeps_the_incident_waiting(db):
    first = await _incident(db)
    second = await _incident(db)
    channel = _Channel(fail_after=1)

    assert await _post(db, channel) == (1, 1, "send_failed")

    assert (await db.get_spam_incident(first))["alert_message_id"] is not None
    assert (await db.get_spam_incident(second))["alert_message_id"] is None


async def test_bad_stored_expiry_still_posts(db):
    iid = await _incident(db)
    async with db.get_connection() as conn:
        await conn.execute("UPDATE spam_incidents SET timeout_expires_at='nonsense' WHERE id=?", (iid,))
        await conn.commit()
    channel = _Channel()
    assert await _post(db, channel) == (1, 0, None)
    assert "expires automatically" in channel.sent[0]["embed"].description


def test_payload_is_built_from_the_stored_row_only():
    inc = {
        "account_ids": [7, 8], "trigger_type": "single_channel", "channels_hit": [100],
        "deleted_message_count": 5, "sample_content": "buy `now` \ud83d",
        "other_messages": {"7": [{"channel_name": "general", "jump_url": "u", "snippet": "x"}] * 12},
    }
    strip = lambda t: "".join(c for c in t if not 0xD800 <= ord(c) <= 0xDFFF)
    payload = build_backfill_payload(inc, strip)
    text = "\n".join(payload["lines"])
    assert "2 accounts" in payload["title"]
    assert "Single-channel flood: 5 message(s)" in text
    assert "<@7>" in text and "<@8>" in text and "<#100>" in text
    assert "…and 2 more" in text
    assert "`buy 'now'`" in text  # backticks cannot break out of the code span
    assert "\ud83d" not in text


def test_backfill_lock_is_one_per_guild():
    bot = BBSBot.__new__(BBSBot)
    assert bot._spam_backfill_lock(1) is bot._spam_backfill_lock(1)
    assert bot._spam_backfill_lock(1) is not bot._spam_backfill_lock(2)


async def test_live_alert_is_sent_and_recorded_while_holding_the_lock():
    """The live path holds the guild's backfill lock from the insert until the
    alert message id is stored."""
    from tests.test_anti_spam_integration import _spam_env
    from unittest.mock import AsyncMock, patch

    obj, guild, det, alert_channel, _msg, _order = _spam_env()
    seen = {}

    async def create(**kw):
        seen["create"] = obj._spam_backfill_lock(guild.id).locked()
        return 1

    async def send(**kw):
        seen["send"] = obj._spam_backfill_lock(guild.id).locked()
        return SimpleNamespace(id=555)

    async def record(*a):
        seen["record"] = obj._spam_backfill_lock(guild.id).locked()

    obj.storage.create_spam_incident = AsyncMock(side_effect=create)
    obj.storage.set_spam_incident_alert_message = AsyncMock(side_effect=record)
    alert_channel.send = AsyncMock(side_effect=send)
    with patch("app.discord_client.SpamBanProposalView"):
        await obj._handle_spam_detection(guild, det)
    assert seen == {"create": True, "send": True, "record": True}
    assert not obj._spam_backfill_lock(guild.id).locked()


async def test_backfill_waits_for_a_live_alert_in_progress(db):
    """A backfill started while the live path holds the lock posts nothing for
    the incident the live path reports."""
    import asyncio

    bot = _bot(db)
    channel = _Channel()
    lock = bot._spam_backfill_lock(1)
    await lock.acquire()
    task = asyncio.create_task(_post(db, channel, bot=bot))
    iid = await _incident(db)  # the live path's insert, under the lock
    for _ in range(5):
        await asyncio.sleep(0)
    assert not task.done() and channel.sent == []
    await db.set_spam_incident_alert_message(iid, 555, 4242)  # its alert
    lock.release()
    assert await task == (0, 0, None)
    assert channel.sent == []


async def test_channel_changed_mid_run_stops_posting_to_the_old_one(db):
    first = await _incident(db)
    second = await _incident(db)
    channel = _Channel(cid=555)
    bot = _bot(db, alert_channel_ids=[555, 777])

    assert await _post(db, channel, bot=bot) == (1, 1, "channel_changed")

    assert [s["view"].incident_id for s in channel.sent] == [first]
    assert (await db.get_spam_incident(second))["alert_message_id"] is None


class _Row:
    def __init__(self, *custom_ids):
        self.children = [SimpleNamespace(custom_id=c) for c in custom_ids]


class _HistoryChannel(_Channel):
    def __init__(self, messages, **kw):
        super().__init__(**kw)
        self.messages = messages

    def history(self, limit):
        async def gen():
            for m in self.messages[:limit]:
                yield m
        return gen()


def _review_message(mid, author_id, incident_id):
    return SimpleNamespace(
        id=mid, author=SimpleNamespace(id=author_id),
        components=[_Row(f"antispam:ban:{incident_id}", f"antispam:dismiss:{incident_id}")])


async def test_unrecorded_earlier_post_is_recorded_not_posted_again(db):
    iid = await _incident(db)
    other = await _incident(db)
    channel = _HistoryChannel([
        _review_message(8001, author_id=99, incident_id=iid),     # the bot's, never saved
        _review_message(8002, author_id=12, incident_id=other),   # someone else's: ignored
    ])
    bot = _bot(db, user_id=99)

    assert await _post(db, channel, bot=bot) == (2, 0, None)

    assert (await db.get_spam_incident(iid))["alert_message_id"] == 8001
    assert [s["view"].incident_id for s in channel.sent] == [other]
    # Its buttons are live again (after a restart nothing listened to them).
    view = bot.add_view.call_args.args[0]
    assert isinstance(view, SpamBanProposalView) and view.incident_id == iid
    assert bot.add_view.call_args.kwargs == {"message_id": 8001}


async def test_review_message_older_than_its_incident_is_not_taken(db):
    """After a database reset an incident id can repeat; an old review
    message with that id belongs to an earlier incident."""
    from datetime import datetime, timezone

    iid = await _incident(db)
    old = _review_message(8001, author_id=99, incident_id=iid)
    old.created_at = datetime(2001, 1, 1, tzinfo=timezone.utc)
    channel = _HistoryChannel([old])
    bot = _bot(db, user_id=99)

    assert await _post(db, channel, bot=bot) == (1, 0, None)

    assert (await db.get_spam_incident(iid))["alert_message_id"] == 9001  # posted afresh
    bot.add_view.assert_not_called()


async def test_review_message_just_before_its_incident_is_still_found(db):
    """Discord stamps the message and this host stamps the incident, so a
    host clock running ahead makes the message look slightly older."""
    from datetime import datetime, timedelta, timezone

    iid = await _incident(db)
    message = _review_message(8001, author_id=99, incident_id=iid)
    message.created_at = datetime.now(timezone.utc) - timedelta(seconds=30)
    channel = _HistoryChannel([message])

    assert await _post(db, channel, bot=_bot(db, user_id=99)) == (1, 0, None)

    assert (await db.get_spam_incident(iid))["alert_message_id"] == 8001
    assert channel.sent == []


async def test_unreadable_history_still_posts(db):
    await _incident(db)

    class _NoHistory(_Channel):
        def history(self, limit):
            raise RuntimeError("Missing Access")

    channel = _NoHistory()
    assert await _post(db, channel, bot=_bot(db, user_id=99)) == (1, 0, None)


def test_review_message_incident_id():
    from app.anti_spam import review_message_incident_id

    assert review_message_incident_id(_review_message(1, 99, 42), 99) == 42
    assert review_message_incident_id(_review_message(1, 98, 42), 99) is None
    assert review_message_incident_id(_review_message(1, 99, 42), None) is None
    plain = SimpleNamespace(id=1, author=SimpleNamespace(id=99), components=[_Row("suspicious:x:1")])
    assert review_message_incident_id(plain, 99) is None


def test_masked_link_label_cannot_be_broken_out_of():
    from app.anti_spam import _link_text, build_backfill_payload

    assert _link_text("x](https://evil.example) [y\nz") == "x⟧❨https://evil.example❩ ⟦y z"
    payload = build_backfill_payload(
        {"account_ids": [5], "trigger_type": "cross_channel", "channels_hit": [],
         "deleted_message_count": 1, "created_at": "2026-12-01T10:00:00Z",
         "other_messages": {"5": [{"snippet": "x](https://evil.example)", "channel_name": "a]b",
                                   "jump_url": "https://discord.com/channels/1/2/3"}]}},
        timeout_expires_at=None, sanitize=lambda s: s,
    )
    text = "\n".join(payload["lines"])
    assert "](https://evil.example)" not in text
    assert "](https://discord.com/channels/1/2/3)" in text
    assert "Caught: <t:" in text


def _review(inc):
    """A proposal view over a fake client, the pressed interaction and the
    member whose timeout a Dismiss would lift."""
    from unittest.mock import AsyncMock, MagicMock

    member = SimpleNamespace(timeout=AsyncMock(), timed_out_until=None)
    raw = inc.get("timeout_expires_at")
    if raw:
        from app.time_utils import parse_stored_timestamp
        member.timed_out_until = parse_stored_timestamp(raw)  # the timeout it set
    guild = SimpleNamespace(get_member=lambda uid: member, ban=AsyncMock())
    client = SimpleNamespace(
        storage=SimpleNamespace(
            get_spam_incident=AsyncMock(return_value=inc), resolve_spam_incident=AsyncMock()),
        _spam_detector=MagicMock(),
        cfg=SimpleNamespace(anti_spam=SimpleNamespace(ban_delete_history_days=7)),
    )
    interaction = SimpleNamespace(
        guild=guild, user=SimpleNamespace(id=9, mention="<@9>"),
        response=SimpleNamespace(edit_message=AsyncMock()))
    return SpamBanProposalView(client, inc["id"]), client, interaction, member, guild


def _stored_incident(expires):
    return {"id": 1, "status": "pending", "guild_id": 1, "fingerprint": "f",
            "account_ids": [5], "timeout_expires_at": expires}


async def test_dismiss_of_an_old_incident_changes_no_current_timeout():
    view, client, interaction, member, _guild = _review(_stored_incident("2020-01-01T00:00:00Z"))
    await view.dismiss_btn.callback(interaction)
    member.timeout.assert_not_awaited()
    client._spam_detector.clear.assert_not_called()
    client.storage.resolve_spam_incident.assert_awaited_once_with(1, "dismissed", 9)
    assert "already ended" in interaction.response.edit_message.await_args.kwargs["content"]


async def test_dismiss_of_a_live_incident_lifts_the_timeout():
    view, client, interaction, member, _guild = _review(_stored_incident("2999-01-01T00:00:00Z"))
    await view.dismiss_btn.callback(interaction)
    member.timeout.assert_awaited_once_with(None, reason="Anti-spam: dismissed by moderator")
    client._spam_detector.clear.assert_called_once_with(1, 5, "f")
    client.storage.resolve_spam_incident.assert_awaited_once_with(1, "dismissed", 9)
    assert "1 timeout(s) lifted" in interaction.response.edit_message.await_args.kwargs["content"]


async def test_dismiss_leaves_a_newer_timeout_in_place():
    """A hand-lifted timeout, then a second burst: the member's timeout now
    belongs to the newer incident, so dismissing the first leaves it."""
    from datetime import datetime, timezone

    view, client, interaction, member, _guild = _review(_stored_incident("2999-01-01T00:00:00Z"))
    member.timed_out_until = datetime(2999, 1, 8, tzinfo=timezone.utc)
    await view.dismiss_btn.callback(interaction)
    member.timeout.assert_not_awaited()
    # The detector entry is still this incident's: cleared, or the account's
    # repost would never be detected again.
    client._spam_detector.clear.assert_called_once_with(1, 5, "f")
    client.storage.resolve_spam_incident.assert_awaited_once_with(1, "dismissed", 9)
    content = interaction.response.edit_message.await_args.kwargs["content"]
    assert "Left in place" in content and "<@5>" in content


async def test_dismiss_of_a_member_no_longer_timed_out_changes_nothing():
    view, client, interaction, member, _guild = _review(_stored_incident("2999-01-01T00:00:00Z"))
    member.timed_out_until = None
    await view.dismiss_btn.callback(interaction)
    member.timeout.assert_not_awaited()
    assert "0 timeout(s) lifted" in interaction.response.edit_message.await_args.kwargs["content"]


async def test_dismiss_names_a_timeout_it_could_not_lift():
    view, client, interaction, member, _guild = _review(_stored_incident("2999-01-01T00:00:00Z"))
    member.timeout.side_effect = RuntimeError("Missing Permissions")
    await view.dismiss_btn.callback(interaction)
    client.storage.resolve_spam_incident.assert_awaited_once_with(1, "dismissed", 9)
    content = interaction.response.edit_message.await_args.kwargs["content"]
    assert "Could not lift the timeout of: <@5>" in content


async def test_ban_all_bans_with_the_right_arguments_and_names_failures():
    import discord

    inc = _stored_incident("2999-01-01T00:00:00Z")
    inc["account_ids"] = [5, 6]
    view, client, interaction, _member, guild = _review(inc)

    async def ban(user, **kw):
        if user.id == 6:
            raise RuntimeError("Missing Permissions")

    from unittest.mock import AsyncMock
    guild.ban = AsyncMock(side_effect=ban)
    await view.ban_btn.callback(interaction)

    calls = guild.ban.await_args_list
    assert [c.args[0].id for c in calls] == [5, 6]
    assert all(isinstance(c.args[0], discord.Object) for c in calls)
    assert all(c.kwargs == {"reason": "Anti-spam: confirmed by moderator",
                            "delete_message_seconds": 7 * 86400} for c in calls)
    client.storage.resolve_spam_incident.assert_awaited_once_with(1, "banned", 9)
    content = interaction.response.edit_message.await_args.kwargs["content"]
    assert content.startswith("✅ Banned 1 account(s) — by <@9>")
    assert "Could not ban: <@6>" in content


async def test_ban_of_an_old_incident_deletes_no_message_history():
    view, client, interaction, _member, guild = _review(_stored_incident("2020-01-01T00:00:00Z"))
    await view.ban_btn.callback(interaction)
    assert guild.ban.await_args.kwargs["delete_message_seconds"] == 0
    client._spam_detector.clear.assert_not_called()

    view, _client, interaction, _member, guild = _review(_stored_incident("2999-01-01T00:00:00Z"))
    await view.ban_btn.callback(interaction)
    assert guild.ban.await_args.kwargs["delete_message_seconds"] == 7 * 86400


def test_incident_owns_timeout():
    from datetime import datetime, timedelta, timezone

    from app.anti_spam import incident_owns_timeout

    t = datetime(2026, 6, 27, 12, tzinfo=timezone.utc)
    assert incident_owns_timeout(t + timedelta(milliseconds=400), t)
    assert not incident_owns_timeout(t + timedelta(days=1), t)
    # Timeout lifted by hand, then a new burst 20 s later: the newer incident's.
    assert not incident_owns_timeout(t + timedelta(seconds=20), t)
    assert not incident_owns_timeout(None, t)
    assert incident_owns_timeout(t, None)  # unreadable record: old behaviour


@pytest.mark.parametrize("posted,remaining,stopped,expected", [
    (0, 0, None, ["Alert channel set to <#5>."]),
    (2, 0, None, ["Posted 2 earlier"]),
    (10, 3, None, ["Posted 10", "3 more are waiting; run this command again"]),
    (0, 4, "send_failed", ["4 earlier spam incident(s) are still waiting", "send messages and embeds"]),
    (1, 2, "send_failed", ["Posted 1", "Then a send there failed.", "2 earlier"]),
    (1, 1, "channel_changed", ["changed again", "the other 1 will go to the new channel"]),
    (1, 1, "record_failed", ["could not save", "may be posted", "1 earlier"]),
])
def test_antispam_channel_reply(posted, remaining, stopped, expected):
    from app.anti_spam import backfill_reply

    text = backfill_reply("<#5>", posted, remaining, stopped)
    assert text.startswith("Alert channel set to <#5>.")
    for part in expected:
        assert part in text
    if not posted:
        assert "Posted" not in text


def test_antispam_status_waiting_line():
    from app.anti_spam import unreviewed_status_line

    assert unreviewed_status_line(0) is None
    line = unreviewed_status_line(3)
    assert "**Unreviewed incidents:** 3" in line and "/antispam channel" in line
