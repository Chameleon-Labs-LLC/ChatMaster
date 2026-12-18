"""suspicious_offenses storage (#22)."""
from datetime import timedelta

import pytest

from app.storage import Storage
from app.time_utils import utcnow


@pytest.fixture
async def store(tmp_path):
    s = Storage(str(tmp_path / "t.sqlite3"))
    await s.init()
    return s


async def _offense(store, guild_id=1, user_id=10, snippet="looking for devs"):
    return await store.create_suspicious_offense(
        guild_id=guild_id, user_id=user_id, fingerprint="looking for devs",
        score=0.9, reasons=["scam"], jump_urls=["https://discord.com/channels/1/2/3"],
        snippet=snippet)


async def test_create_get_and_count(store):
    oid = await _offense(store)
    off = await store.get_suspicious_offense(oid)
    assert off["status"] == "open" and off["reasons"] == ["scam"]
    assert off["jump_urls"] == ["https://discord.com/channels/1/2/3"]
    assert await store.count_suspicious_offenses(1, 10) == 1


async def test_dismissed_not_counted_and_resolve_once(store):
    oid = await _offense(store)
    assert await store.resolve_suspicious_offense(oid, "dismissed", 99) is True
    assert await store.resolve_suspicious_offense(oid, "actioned", 99) is False
    assert (await store.get_suspicious_offense(oid))["status"] == "dismissed"
    assert await store.count_suspicious_offenses(1, 10) == 0


async def test_actioned_still_counts(store):
    oid = await _offense(store)
    await store.resolve_suspicious_offense(oid, "actioned", 99)
    assert await store.count_suspicious_offenses(1, 10) == 1


async def test_old_offense_not_counted(store):
    oid = await _offense(store)
    old = (utcnow() - timedelta(days=31)).isoformat().replace("+00:00", "Z")
    async with store.get_connection() as db:
        await db.execute("UPDATE suspicious_offenses SET created_at=? WHERE id=?", (old, oid))
        await db.commit()
    assert await store.count_suspicious_offenses(1, 10) == 0


async def test_other_guild_and_member_not_counted(store):
    await _offense(store, guild_id=2, user_id=10)
    await _offense(store, guild_id=1, user_id=11)
    assert await store.count_suspicious_offenses(1, 10) == 0


async def test_snippet_cut_to_80(store):
    oid = await _offense(store, snippet="x" * 200)
    assert len((await store.get_suspicious_offense(oid))["snippet"]) == 80


async def test_open_list_needs_an_alert_message(store):
    a = await _offense(store)
    b = await _offense(store)
    await store.set_suspicious_alert_message(b, 500, 600)
    ids = [o["id"] for o in await store.list_open_suspicious_offenses()]
    assert ids == [b] and a not in ids
