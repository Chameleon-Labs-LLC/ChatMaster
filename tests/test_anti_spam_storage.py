import pytest
from app.storage import Storage


@pytest.fixture
async def store(tmp_path):
    s = Storage(str(tmp_path / "t.sqlite3"))
    await s.init()          # Storage.init() applies SCHEMA (storage.py:1077)
    return s


async def test_create_and_get(store):
    iid = await store.create_spam_incident(
        guild_id=1, fingerprint="free nitro", trigger_type="cross_channel",
        account_ids=[7, 8], sample_content="free nitro", channels_hit=[100, 101, 102],
        deleted_message_count=6, other_messages={"7": [{"channel_id": 100, "jump_url": "u", "snippet": "s"}]},
        timeout_expires_at="2026-06-27T12:00:00Z", alert_channel_id=999,
    )
    inc = await store.get_spam_incident(iid)
    assert inc["account_ids"] == [7, 8]
    assert inc["channels_hit"] == [100, 101, 102]
    assert inc["other_messages"]["7"][0]["jump_url"] == "u"
    assert inc["status"] == "pending"


async def test_set_alert_and_pending(store):
    iid = await store.create_spam_incident(
        guild_id=1, fingerprint="x", trigger_type="single_channel",
        account_ids=[7], sample_content="x", channels_hit=[100],
        deleted_message_count=5, other_messages={},
        timeout_expires_at="2026-06-27T12:00:00Z", alert_channel_id=999,
    )
    await store.set_spam_incident_alert_message(iid, 999, 555)
    pending = await store.get_pending_spam_incidents()
    assert any(p["id"] == iid and p["alert_message_id"] == 555 for p in pending)


async def test_resolve(store):
    iid = await store.create_spam_incident(
        guild_id=1, fingerprint="x", trigger_type="single_channel",
        account_ids=[7], sample_content="x", channels_hit=[100],
        deleted_message_count=5, other_messages={},
        timeout_expires_at="2026-06-27T12:00:00Z", alert_channel_id=999,
    )
    await store.resolve_spam_incident(iid, "banned", 42)
    inc = await store.get_spam_incident(iid)
    assert inc["status"] == "banned" and inc["resolved_by"] == 42
    assert all(p["id"] != iid for p in await store.get_pending_spam_incidents())
