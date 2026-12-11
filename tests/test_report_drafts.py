"""Tests for report draft storage operations."""

import pytest
import json

from app.storage import Storage


@pytest.mark.asyncio
async def test_create_report_draft(tmp_path):
    """Test creating a new report draft."""
    db = tmp_path / "test.sqlite3"
    store = Storage(str(db))
    await store.init()

    draft_id = await store.create_report_draft(
        guild_id=123456,
        user_id=789012,
        channel_id=111222,
    )

    assert draft_id > 0

    # Retrieve it
    draft = await store.get_report_draft(draft_id)
    assert draft is not None
    assert draft["guild_id"] == 123456
    assert draft["user_id"] == 789012
    assert draft["status"] == "active"


@pytest.mark.asyncio
async def test_update_report_draft_fields(tmp_path):
    """Test updating draft fields progressively."""
    db = tmp_path / "test.sqlite3"
    store = Storage(str(db))
    await store.init()

    draft_id = await store.create_report_draft(
        guild_id=123456,
        user_id=789012,
    )

    # Update core fields
    await store.update_report_draft(
        draft_id,
        project="ImageAI",
        category="error",
        title="Login fails",
    )

    draft = await store.get_report_draft(draft_id)
    assert draft["project"] == "ImageAI"
    assert draft["category"] == "error"
    assert draft["title"] == "Login fails"

    # Update structured fields
    await store.update_report_draft(
        draft_id,
        fields={"steps_to_reproduce": ["Step 1", "Step 2"]},
    )

    draft = await store.get_report_draft(draft_id)
    assert draft["fields"]["steps_to_reproduce"] == ["Step 1", "Step 2"]


@pytest.mark.asyncio
async def test_get_active_draft_for_user(tmp_path):
    """Test finding active draft for a user."""
    db = tmp_path / "test.sqlite3"
    store = Storage(str(db))
    await store.init()

    # No draft yet
    draft = await store.get_active_draft_for_user(123456, 789012)
    assert draft is None

    # Create one
    draft_id = await store.create_report_draft(
        guild_id=123456,
        user_id=789012,
    )

    # Now find it
    draft = await store.get_active_draft_for_user(123456, 789012)
    assert draft is not None
    assert draft["id"] == draft_id


@pytest.mark.asyncio
async def test_add_draft_attachment(tmp_path):
    """Test adding attachments to draft."""
    db = tmp_path / "test.sqlite3"
    store = Storage(str(db))
    await store.init()

    draft_id = await store.create_report_draft(
        guild_id=123456,
        user_id=789012,
    )

    await store.add_draft_attachment(
        draft_id,
        filename="error.png",
        url="https://cdn.discord.com/...",
        discord_url="https://cdn.discord.com/...",
        ai_description="Screenshot of error dialog",
    )

    draft = await store.get_report_draft(draft_id)
    assert len(draft["attachments"]) == 1
    assert draft["attachments"][0]["filename"] == "error.png"


@pytest.mark.asyncio
async def test_list_user_drafts(tmp_path):
    """Test listing drafts for a user."""
    db = tmp_path / "test.sqlite3"
    store = Storage(str(db))
    await store.init()

    # Create two drafts
    await store.create_report_draft(guild_id=123, user_id=456)
    await store.create_report_draft(guild_id=123, user_id=456)

    drafts = await store.list_user_drafts(123, 456)
    assert len(drafts) == 2


@pytest.mark.asyncio
async def test_abandon_draft(tmp_path):
    """Test abandoning a draft."""
    db = tmp_path / "test.sqlite3"
    store = Storage(str(db))
    await store.init()

    draft_id = await store.create_report_draft(guild_id=123, user_id=456)

    await store.update_draft_status(draft_id, "abandoned")

    draft = await store.get_report_draft(draft_id)
    assert draft["status"] == "abandoned"

    # Should not show as active
    active = await store.get_active_draft_for_user(123, 456)
    assert active is None


@pytest.mark.asyncio
async def test_delete_report_draft(tmp_path):
    """Test deleting a draft."""
    db = tmp_path / "test.sqlite3"
    store = Storage(str(db))
    await store.init()

    draft_id = await store.create_report_draft(guild_id=123, user_id=456)

    # Draft exists
    draft = await store.get_report_draft(draft_id)
    assert draft is not None

    # Delete it
    result = await store.delete_report_draft(draft_id)
    assert result is True

    # Draft no longer exists
    draft = await store.get_report_draft(draft_id)
    assert draft is None


@pytest.mark.asyncio
async def test_update_draft_merges_fields(tmp_path):
    """Test that updating fields merges rather than replaces."""
    db = tmp_path / "test.sqlite3"
    store = Storage(str(db))
    await store.init()

    draft_id = await store.create_report_draft(guild_id=123, user_id=456)

    # Add first field
    await store.update_report_draft(
        draft_id,
        fields={"expected_behavior": "Should work"},
    )

    # Add second field
    await store.update_report_draft(
        draft_id,
        fields={"actual_behavior": "Does not work"},
    )

    draft = await store.get_report_draft(draft_id)
    # Both fields should be present
    assert draft["fields"]["expected_behavior"] == "Should work"
    assert draft["fields"]["actual_behavior"] == "Does not work"


@pytest.mark.asyncio
async def test_add_multiple_attachments(tmp_path):
    """Test adding multiple attachments to draft."""
    db = tmp_path / "test.sqlite3"
    store = Storage(str(db))
    await store.init()

    draft_id = await store.create_report_draft(guild_id=123, user_id=456)

    await store.add_draft_attachment(
        draft_id,
        filename="error1.png",
        url="https://example.com/1",
        discord_url="https://cdn.discord.com/1",
        ai_description="First screenshot",
    )

    await store.add_draft_attachment(
        draft_id,
        filename="error2.png",
        url="https://example.com/2",
        discord_url="https://cdn.discord.com/2",
        ai_description="Second screenshot",
    )

    draft = await store.get_report_draft(draft_id)
    assert len(draft["attachments"]) == 2
    assert draft["attachments"][0]["filename"] == "error1.png"
    assert draft["attachments"][1]["filename"] == "error2.png"


@pytest.mark.asyncio
async def test_list_user_drafts_with_status_filter(tmp_path):
    """Test listing drafts with status filter."""
    db = tmp_path / "test.sqlite3"
    store = Storage(str(db))
    await store.init()

    # Create drafts with different statuses
    draft1 = await store.create_report_draft(guild_id=123, user_id=456)
    draft2 = await store.create_report_draft(guild_id=123, user_id=456)
    await store.update_draft_status(draft2, "abandoned")

    # List only active
    active_drafts = await store.list_user_drafts(123, 456, status="active")
    assert len(active_drafts) == 1
    assert active_drafts[0]["id"] == draft1

    # List only abandoned
    abandoned_drafts = await store.list_user_drafts(123, 456, status="abandoned")
    assert len(abandoned_drafts) == 1
    assert abandoned_drafts[0]["id"] == draft2


@pytest.mark.asyncio
async def test_get_active_draft_for_user_with_project(tmp_path):
    """Test finding active draft for a user filtered by project."""
    db = tmp_path / "test.sqlite3"
    store = Storage(str(db))
    await store.init()

    # Create two drafts for different projects
    draft1 = await store.create_report_draft(guild_id=123, user_id=456)
    await store.update_report_draft(draft1, project="ImageAI")

    draft2 = await store.create_report_draft(guild_id=123, user_id=456)
    await store.update_report_draft(draft2, project="ChatMaster")

    # Find by project
    imageai_draft = await store.get_active_draft_for_user(123, 456, project="ImageAI")
    assert imageai_draft is not None
    assert imageai_draft["id"] == draft1

    cm_draft = await store.get_active_draft_for_user(123, 456, project="ChatMaster")
    assert cm_draft is not None
    assert cm_draft["id"] == draft2

    # Without project filter, should return most recent
    any_draft = await store.get_active_draft_for_user(123, 456)
    assert any_draft is not None
    # The most recently updated one should be returned
    assert any_draft["id"] in [draft1, draft2]


@pytest.mark.asyncio
async def test_update_draft_increments_message_count(tmp_path):
    """Test that message count can be incremented."""
    db = tmp_path / "test.sqlite3"
    store = Storage(str(db))
    await store.init()

    draft_id = await store.create_report_draft(guild_id=123, user_id=456)

    draft = await store.get_report_draft(draft_id)
    assert draft["messages_count"] == 0

    # Increment message count
    await store.update_report_draft(draft_id, messages_count=1)
    draft = await store.get_report_draft(draft_id)
    assert draft["messages_count"] == 1

    await store.update_report_draft(draft_id, messages_count=2)
    draft = await store.get_report_draft(draft_id)
    assert draft["messages_count"] == 2


@pytest.mark.asyncio
async def test_create_report_draft_with_project_and_category(tmp_path):
    """Test seeding a draft with project/category at creation time."""
    db = tmp_path / "test.sqlite3"
    store = Storage(str(db))
    await store.init()

    draft_id = await store.create_report_draft(
        guild_id=123,
        user_id=456,
        project="ChatMaster",
        category="error",
    )

    draft = await store.get_report_draft(draft_id)
    assert draft["project"] == "ChatMaster"
    assert draft["category"] == "error"


@pytest.mark.asyncio
async def test_update_draft_increment_messages_flag(tmp_path):
    """Test increment_messages convenience flag used by interview flow."""
    db = tmp_path / "test.sqlite3"
    store = Storage(str(db))
    await store.init()

    draft_id = await store.create_report_draft(guild_id=123, user_id=456)

    await store.update_report_draft(draft_id, increment_messages=True)
    await store.update_report_draft(draft_id, increment_messages=True)

    draft = await store.get_report_draft(draft_id)
    assert draft["messages_count"] == 2


@pytest.mark.asyncio
async def test_report_start_event_lifecycle(tmp_path):
    """Test creating and marking searchable report-start events."""
    db = tmp_path / "test.sqlite3"
    store = Storage(str(db))
    await store.init()

    draft_id = await store.create_report_draft(guild_id=123, user_id=456, project="ChatMaster")

    event_id = await store.create_report_start_event(
        draft_id=draft_id,
        guild_id=123,
        user_id=456,
        channel_id=789,
        thread_id=790,
        project="ChatMaster",
        category="error",
        first_message="The login screen crashes after I click submit.",
        relevance="software",
        classification_reason="Matched software keywords: crashes, login",
    )

    event = await store.get_report_start_event_for_draft(draft_id)
    assert event is not None
    assert event["id"] >= 1
    assert event["draft_id"] == draft_id
    assert event["relevance"] == "software"
    assert event["first_message"].startswith("The login screen")

    updated = await store.mark_report_start_event_notified(
        event_id,
        notified_channel_id=999,
        notified_message_id=1001,
    )
    assert updated is True

    event = await store.get_report_start_event_for_draft(draft_id)
    assert event["notified_channel_id"] == "999"
    assert event["notified_message_id"] == "1001"

    recent = await store.list_recent_report_start_events(guild_id=123, relevance="software")
    assert len(recent) == 1
    assert recent[0]["draft_id"] == draft_id


@pytest.mark.asyncio
async def test_transition_draft_status_only_from_expected(tmp_path):
    store = Storage(str(tmp_path / "t.db"))
    await store.init()
    draft_id = await store.create_report_draft(guild_id=1, user_id=2)
    assert await store.transition_draft_status(draft_id, "active", "submitting")
    # A second claim, or a cancel, finds it no longer active
    assert not await store.transition_draft_status(draft_id, "active", "submitting")
    assert not await store.transition_draft_status(draft_id, "active", "abandoned")
    assert await store.transition_draft_status(draft_id, "submitting", "submitted")
    assert (await store.get_report_draft(draft_id))["status"] == "submitted"


@pytest.mark.asyncio
async def test_release_submitting_draft(tmp_path):
    store = Storage(str(tmp_path / "t.db"))
    await store.init()
    first = await store.create_report_draft(guild_id=1, user_id=2)
    await store.transition_draft_status(first, "active", "submitting")
    assert await store.release_submitting_draft(first)
    assert (await store.get_report_draft(first))["status"] == "active"
    # Not submitting any more: nothing to release
    assert not await store.release_submitting_draft(first)

    await store.transition_draft_status(first, "active", "submitting")
    second = await store.create_report_draft(guild_id=1, user_id=2)
    # The owner started another draft meanwhile: the first is abandoned
    assert await store.release_submitting_draft(first)
    assert (await store.get_report_draft(first))["status"] == "abandoned"
    assert (await store.get_report_draft(second))["status"] == "active"
