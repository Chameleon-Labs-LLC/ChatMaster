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


def _bot(storage):
    from app.discord_client import BBSBot

    bot = SimpleNamespace(storage=storage, _spam_backfill_locks={})
    bot._spam_backfill_lock = lambda guild_id: BBSBot._spam_backfill_lock(bot, guild_id)
    return bot


async def _post(storage, channel, guild_id=1, limit=10):
    return await BBSBot._post_unreported_spam_incidents(
        _bot(storage), SimpleNamespace(id=guild_id), channel, limit=limit)


async def test_unreported_incident_is_posted_and_becomes_reviewable(db):
    iid = await _incident(db)
    assert await db.get_pending_spam_incidents() == []  # the bug: nothing to act on
    channel = _Channel()

    assert await _post(db, channel) == (1, 0)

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
    assert await _post(db, channel) == (0, 0)
    assert len(channel.sent) == 1


async def test_other_guild_and_resolved_incidents_are_left_alone(db):
    mine = await _incident(db, guild_id=1)
    other = await _incident(db, guild_id=2)
    done = await _incident(db, guild_id=1)
    await db.resolve_spam_incident(done, "dismissed", 42)
    channel = _Channel()

    assert await _post(db, channel, guild_id=1) == (1, 0)

    assert channel.sent[0]["view"].incident_id == mine
    assert (await db.get_spam_incident(other))["alert_message_id"] is None
    assert (await db.get_spam_incident(done))["alert_message_id"] is None
    assert await db.count_unreported_spam_incidents(2) == 1


async def test_limit_leaves_the_rest_waiting_oldest_first(db):
    ids = [await _incident(db) for _ in range(3)]
    channel = _Channel()
    assert await _post(db, channel, limit=2) == (2, 1)
    assert [s["view"].incident_id for s in channel.sent] == ids[:2]
    assert await _post(db, channel, limit=2) == (1, 0)


async def test_send_failure_keeps_the_incident_waiting(db):
    first = await _incident(db)
    second = await _incident(db)
    channel = _Channel(fail_after=1)

    assert await _post(db, channel) == (1, 1)

    assert (await db.get_spam_incident(first))["alert_message_id"] is not None
    assert (await db.get_spam_incident(second))["alert_message_id"] is None


async def test_bad_stored_expiry_still_posts(db):
    iid = await _incident(db)
    async with db.get_connection() as conn:
        await conn.execute("UPDATE spam_incidents SET timeout_expires_at='nonsense' WHERE id=?", (iid,))
        await conn.commit()
    channel = _Channel()
    assert await _post(db, channel) == (1, 0)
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


def test_live_alert_and_backfill_share_one_lock_per_guild():
    """The live alert send holds the lock the backfill takes, so an incident
    whose alert is being sent is not posted a second time."""
    import inspect

    from app.discord_client import BBSBot

    bot = BBSBot.__new__(BBSBot)
    assert bot._spam_backfill_lock(1) is bot._spam_backfill_lock(1)
    assert bot._spam_backfill_lock(1) is not bot._spam_backfill_lock(2)
    live = inspect.getsource(BBSBot._handle_spam_detection)
    held = live.index("self._spam_backfill_lock(guild.id)")
    assert held < live.index("create_spam_incident") < live.index("set_spam_incident_alert_message")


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

    member = SimpleNamespace(timeout=AsyncMock())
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
    member.timeout.assert_awaited_once()
    client._spam_detector.clear.assert_called_once()


async def test_ban_of_an_old_incident_deletes_no_message_history():
    view, client, interaction, _member, guild = _review(_stored_incident("2020-01-01T00:00:00Z"))
    await view.ban_btn.callback(interaction)
    assert guild.ban.await_args.kwargs["delete_message_seconds"] == 0
    client._spam_detector.clear.assert_not_called()

    view, _client, interaction, _member, guild = _review(_stored_incident("2999-01-01T00:00:00Z"))
    await view.ban_btn.callback(interaction)
    assert guild.ban.await_args.kwargs["delete_message_seconds"] == 7 * 86400
