import types
import pytest
from unittest.mock import patch, PropertyMock, AsyncMock, MagicMock
from datetime import datetime, timezone
from app.anti_spam import MsgRecord, Detection


def _stub_client():
    """Build a BBSBot-like object exercising only the methods under test."""
    from app.discord_client import BBSBot
    obj = BBSBot.__new__(BBSBot)
    return obj


def test_is_spam_exempt_admin_id():
    obj = _stub_client()
    obj.cfg = types.SimpleNamespace(
        llm=types.SimpleNamespace(admin_user_ids=[7]),
        anti_spam=types.SimpleNamespace(trusted_bot_ids=[]),
    )
    fake_user = types.SimpleNamespace(id=999)
    with patch.object(type(obj), 'user', new_callable=PropertyMock, return_value=fake_user):
        member = types.SimpleNamespace(id=7, guild_permissions=types.SimpleNamespace(
            administrator=False, manage_roles=False, manage_channels=False))
        assert obj._is_spam_exempt(member) is True


def test_is_spam_exempt_manage_channels_perm():
    obj = _stub_client()
    obj.cfg = types.SimpleNamespace(
        llm=types.SimpleNamespace(admin_user_ids=[]),
        anti_spam=types.SimpleNamespace(trusted_bot_ids=[]),
    )
    fake_user = types.SimpleNamespace(id=999)
    with patch.object(type(obj), 'user', new_callable=PropertyMock, return_value=fake_user):
        member = types.SimpleNamespace(id=8, guild_permissions=types.SimpleNamespace(
            administrator=False, manage_roles=False, manage_channels=True))
        assert obj._is_spam_exempt(member) is True


def test_is_spam_exempt_regular_user_false():
    obj = _stub_client()
    obj.cfg = types.SimpleNamespace(
        llm=types.SimpleNamespace(admin_user_ids=[]),
        anti_spam=types.SimpleNamespace(trusted_bot_ids=[]),
    )
    fake_user = types.SimpleNamespace(id=999)
    with patch.object(type(obj), 'user', new_callable=PropertyMock, return_value=fake_user):
        member = types.SimpleNamespace(id=8, guild_permissions=types.SimpleNamespace(
            administrator=False, manage_roles=False, manage_channels=False))
        assert obj._is_spam_exempt(member) is False


def _spam_env():
    """Stub BBSBot + mocked guild/channel for _handle_spam_detection."""
    from app.discord_client import BBSBot
    obj = BBSBot.__new__(BBSBot)
    obj.cfg = types.SimpleNamespace(
        anti_spam=types.SimpleNamespace(
            timeout_days=7, cross_channel_window_seconds=30, window_seconds=1),
    )
    obj._resolve_spam_alert_channel = AsyncMock(return_value=222222222222222222)
    obj._spam_buffer = types.SimpleNamespace(recent=lambda gid, uid: [], discard=MagicMock())
    obj._spam_discord_ts = lambda dt: "<t:1:R>"
    obj._safe_fetch_channel = AsyncMock(return_value=None)
    obj._spam_detector = MagicMock()
    obj.storage = types.SimpleNamespace(
        create_spam_incident=AsyncMock(return_value=1),
        set_spam_incident_alert_message=AsyncMock(),
    )

    alert_channel = MagicMock()
    alert_channel.send = AsyncMock(return_value=types.SimpleNamespace(id=555))
    obj.get_channel = MagicMock(return_value=alert_channel)

    order = []
    msg = MagicMock()
    msg.forward = AsyncMock(side_effect=lambda *a, **k: order.append("forward"))
    msg.delete = AsyncMock(side_effect=lambda *a, **k: order.append("delete"))

    src_ch = MagicMock()
    src_ch.name = "general"
    src_ch.fetch_message = AsyncMock(return_value=msg)

    member = MagicMock()
    member.timeout = AsyncMock()
    member.created_at = datetime(2020, 1, 1, tzinfo=timezone.utc)

    guild = MagicMock()
    guild.id = 1
    guild.get_channel = MagicMock(return_value=src_ch)
    guild.get_member = MagicMock(return_value=member)

    rec = MsgRecord(author_id=7, channel_id=100, message_id=200,
                    created_at=datetime(2026, 6, 25, tzinfo=timezone.utc),
                    fingerprint="h:abc", jump_url="http://j", snippet="")
    det = Detection("cross_channel", "h:abc", {7: [rec]})
    return obj, guild, det, alert_channel, msg, order


async def test_handle_spam_forwards_before_delete_and_posts():
    obj, guild, det, alert_channel, msg, order = _spam_env()
    with patch("app.discord_client.SpamBanProposalView"):
        await obj._handle_spam_detection(guild, det)
    assert msg.forward.await_count == 1
    assert alert_channel.send.await_count == 1
    assert order.index("forward") < order.index("delete")


async def test_handle_spam_forward_failure_still_posts_report():
    obj, guild, det, alert_channel, msg, order = _spam_env()
    msg.forward = AsyncMock(side_effect=Exception("boom"))
    with patch("app.discord_client.SpamBanProposalView"):
        await obj._handle_spam_detection(guild, det)
    assert alert_channel.send.await_count == 1


async def test_handle_spam_without_alert_channel_still_enforces():
    """alert_channel_id 0 means none: no channel lookup, no report, spam still removed."""
    obj, guild, det, alert_channel, msg, order = _spam_env()
    obj._resolve_spam_alert_channel = AsyncMock(return_value=0)
    with patch("app.discord_client.SpamBanProposalView"):
        await obj._handle_spam_detection(guild, det)
    obj.get_channel.assert_not_called()
    obj._safe_fetch_channel.assert_not_awaited()
    assert alert_channel.send.await_count == 0
    assert msg.forward.await_count == 0
    assert "delete" in order
    # No proposal means no Ban/Dismiss button to clear the detector, so the
    # handler must clear it or the same spam is never detected again.
    obj._spam_detector.clear.assert_called_once_with(1, 7, "h:abc")
    # The handled burst leaves the buffer, so it cannot justify a second sanction.
    obj._spam_buffer.discard.assert_called_once_with(1, 7, {200})


def test_message_buffer_discard_drops_only_handled_records():
    from app.anti_spam import MessageBuffer
    buf = MessageBuffer()
    t = datetime(2026, 6, 25, tzinfo=timezone.utc)
    for mid in (1, 2, 3):
        buf.add(9, MsgRecord(author_id=7, channel_id=100, message_id=mid, created_at=t,
                             fingerprint="h:x", jump_url="", snippet=""))
    buf.discard(9, 7, {1, 3})
    buf.discard(9, 8, {2})  # unknown author: no error
    assert [r.message_id for r in buf.recent(9, 7)] == [2]


async def test_handle_spam_missing_alert_channel_clears_detector():
    """A configured channel that no longer exists: no report, detector cleared."""
    obj, guild, det, alert_channel, msg, order = _spam_env()
    obj.get_channel = MagicMock(return_value=None)
    with patch("app.discord_client.SpamBanProposalView"):
        await obj._handle_spam_detection(guild, det)
    assert alert_channel.send.await_count == 0
    obj._spam_detector.clear.assert_called_once_with(1, 7, "h:abc")


async def test_handle_spam_with_report_leaves_detector_to_the_buttons():
    obj, guild, det, alert_channel, msg, order = _spam_env()
    with patch("app.discord_client.SpamBanProposalView"):
        await obj._handle_spam_detection(guild, det)
    obj._spam_detector.clear.assert_not_called()
    obj._spam_buffer.discard.assert_not_called()
