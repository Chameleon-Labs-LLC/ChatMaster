"""Tests for the /feedback outbox storage layer."""

import pytest

from app.storage import Storage


async def _store(tmp_path):
    db = tmp_path / "test.sqlite3"
    store = Storage(str(db))
    await store.init()
    return store


@pytest.mark.asyncio
async def test_enqueue_and_due(tmp_path):
    store = await _store(tmp_path)
    fid = await store.enqueue_feedback(
        guild_id=123, user_id=456, display_name="lg", product="quickstock",
        feedback_type="improvement", sentiment="neutral",
        title="Import flow is clunky", body="The QS import flow takes too many clicks to finish.",
        body_hash="abc123",
    )
    assert fid > 0
    due = await store.get_due_feedback()
    assert len(due) == 1
    assert due[0]["status"] == "pending"
    assert due[0]["attempts"] == 0
    assert due[0]["guild_id"] == "123"      # IDs stored as TEXT
    assert due[0]["user_id"] == "456"


@pytest.mark.asyncio
async def test_dm_feedback_has_null_guild(tmp_path):
    store = await _store(tmp_path)
    await store.enqueue_feedback(
        guild_id=None, user_id=456, display_name=None, product="general",
        feedback_type="other", sentiment=None,
        title="General thought", body="Just a general thought about the whole product family.",
        body_hash="h2",
    )
    due = await store.get_due_feedback()
    assert due[0]["guild_id"] is None


@pytest.mark.asyncio
async def test_delivered_rows_leave_the_queue(tmp_path):
    store = await _store(tmp_path)
    fid = await store.enqueue_feedback(
        guild_id=1, user_id=2, display_name=None, product="general",
        feedback_type="other", sentiment=None,
        title="Title here", body="x" * 30, body_hash="h3",
    )
    await store.mark_feedback_delivered(fid, "cl_cuid_123")
    assert await store.get_due_feedback() == []


@pytest.mark.asyncio
async def test_retry_bumps_attempts_and_defers(tmp_path):
    store = await _store(tmp_path)
    fid = await store.enqueue_feedback(
        guild_id=1, user_id=2, display_name=None, product="general",
        feedback_type="other", sentiment=None,
        title="Title here", body="x" * 30, body_hash="h4",
    )
    await store.mark_feedback_retry(fid, "2999-01-01T00:00:00+00:00")
    assert await store.get_due_feedback() == []  # deferred into the future
    # second retry lands in the past, so the row is due again and shows attempts=2
    await store.mark_feedback_retry(fid, "2000-01-01T00:00:00+00:00")
    row = (await store.get_due_feedback())[0]
    assert row["attempts"] == 2


@pytest.mark.asyncio
async def test_failed_rows_leave_the_queue(tmp_path):
    store = await _store(tmp_path)
    fid = await store.enqueue_feedback(
        guild_id=1, user_id=2, display_name=None, product="general",
        feedback_type="other", sentiment=None,
        title="Title here", body="x" * 30, body_hash="h5",
    )
    await store.mark_feedback_failed(fid)
    assert await store.get_due_feedback() == []


@pytest.mark.asyncio
async def test_rate_count_and_duplicate_guard(tmp_path):
    store = await _store(tmp_path)
    for i in range(3):
        await store.enqueue_feedback(
            guild_id=1, user_id=777, display_name=None, product="general",
            feedback_type="other", sentiment=None,
            title=f"Title {i} here", body="y" * 30, body_hash=f"hash{i}",
        )
    assert await store.count_recent_feedback(777, minutes=10) == 3
    assert await store.count_recent_feedback(999, minutes=10) == 0
    assert await store.has_recent_feedback_duplicate(777, "hash1") is True
    assert await store.has_recent_feedback_duplicate(777, "nope") is False
    assert await store.has_recent_feedback_duplicate(888, "hash1") is False


@pytest.mark.asyncio
async def test_prune_removes_only_old_terminal_rows(tmp_path):
    store = await _store(tmp_path)
    done_id = await store.enqueue_feedback(
        guild_id=1, user_id=2, display_name=None, product="general",
        feedback_type="other", sentiment=None,
        title="Old delivered row", body="x" * 30, body_hash="p1",
    )
    failed_id = await store.enqueue_feedback(
        guild_id=1, user_id=2, display_name=None, product="general",
        feedback_type="other", sentiment=None,
        title="Old failed row", body="y" * 30, body_hash="p2",
    )
    await store.enqueue_feedback(
        guild_id=1, user_id=2, display_name=None, product="general",
        feedback_type="other", sentiment=None,
        title="Pending row stays", body="z" * 30, body_hash="p3",
    )
    await store.mark_feedback_delivered(done_id, "cl_x")
    await store.mark_feedback_failed(failed_id)

    # 30-day window: nothing is old enough to prune yet
    assert await store.prune_feedback_outbox(days=30) == 0
    # 0-day window: terminal rows go, the pending row never does
    assert await store.prune_feedback_outbox(days=0) == 2
    due = await store.get_due_feedback()
    assert len(due) == 1 and due[0]["title"] == "Pending row stays"
