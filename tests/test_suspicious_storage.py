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


async def _alerted(store, **kw):
    oid = await _offense(store, **kw)
    await store.set_suspicious_alert_message(oid, 500, oid + 600)
    return oid


async def test_create_get_and_count(store):
    oid = await _alerted(store)
    assert await store.get_suspicious_offense(oid, 2) is None  # other guild
    off = await store.get_suspicious_offense(oid, 1)
    assert off["status"] == "open" and off["reasons"] == ["scam"]
    assert off["jump_urls"] == ["https://discord.com/channels/1/2/3"]
    assert await store.count_suspicious_offenses(1, 10) == 1


async def test_dismissed_not_counted_and_transition_once(store):
    oid = await _alerted(store)
    assert await store.transition_suspicious_offense(oid, 1, ("open",), "dismissed", 99) is True
    assert await store.transition_suspicious_offense(oid, 1, ("open",), "acting", 99) is False
    assert (await store.get_suspicious_offense(oid, 1))["status"] == "dismissed"
    assert await store.count_suspicious_offenses(1, 10) == 0


async def test_transition_refuses_another_guild(store):
    oid = await _alerted(store)
    assert await store.transition_suspicious_offense(oid, 2, ("open",), "dismissed", 99) is False
    assert (await store.get_suspicious_offense(oid, 1))["status"] == "open"


async def test_actioned_still_counts(store):
    oid = await _alerted(store)
    await store.transition_suspicious_offense(oid, 1, ("open",), "actioned", 99)
    assert await store.count_suspicious_offenses(1, 10) == 1


async def test_unalerted_offense_not_counted(store):
    await _offense(store)
    assert await store.count_suspicious_offenses(1, 10) == 0


async def test_old_offense_not_counted(store):
    oid = await _alerted(store)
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
    assert len((await store.get_suspicious_offense(oid, 1))["snippet"]) == 80


async def test_open_list_needs_an_alert_message_and_resets_acting(store):
    a = await _offense(store)
    b = await _alerted(store)
    c = await _alerted(store)
    d = await _alerted(store)
    await store.transition_suspicious_offense(c, 1, ("open",), "acting", 99)
    await store.transition_suspicious_offense(d, 1, ("open",), "dismissed", 99)
    rows = {o["id"]: o["status"] for o in await store.recover_and_list_open_suspicious_offenses()}
    # A row left mid-action is treated as possibly done, never acted on twice.
    assert rows == {b: "open", c: "actioned"} and a not in rows


async def test_recent_offense_for_the_same_post(store):
    await _offense(store)
    # An offense whose alert never posted does not count (#83).
    assert not await store.has_recent_suspicious_offense(1, 10, "looking for devs")
    await _alerted(store)
    assert await store.has_recent_suspicious_offense(1, 10, "looking for devs")
    assert not await store.has_recent_suspicious_offense(1, 10, "other")
    assert not await store.has_recent_suspicious_offense(2, 10, "looking for devs")


async def test_prune_deletes_only_old_offenses(store):
    old_id, new_id = await _alerted(store), await _alerted(store)
    old = (utcnow() - timedelta(days=91)).isoformat().replace("+00:00", "Z")
    async with store.get_connection() as db:
        await db.execute("UPDATE suspicious_offenses SET created_at=? WHERE id=?", (old, old_id))
        await db.commit()
    assert await store.prune_suspicious_offenses(days=90) == 1
    assert await store.get_suspicious_offense(old_id, 1) is None
    assert await store.get_suspicious_offense(new_id, 1) is not None
