"""Tests for Support Bot Modernization storage CRUD methods."""

import pytest

from app.storage import Storage


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
async def storage(tmp_path):
    db_path = str(tmp_path / "test.sqlite3")
    s = Storage(db_path)
    await s.init()
    yield s


# ---------------------------------------------------------------------------
# support_threads
# ---------------------------------------------------------------------------

class TestSupportThreads:

    @pytest.mark.asyncio
    async def test_store_and_get_round_trip(self, storage):
        row_id = await storage.store_support_thread(
            thread_id="t100",
            channel_id="c200",
            guild_id="g300",
            author_id="a400",
            thread_type="bug",
            status="open",
            suspected_project="ChatMaster",
        )
        assert row_id > 0

        thread = await storage.get_support_thread("t100")
        assert thread is not None
        assert thread["thread_id"] == "t100"
        assert thread["channel_id"] == "c200"
        assert thread["guild_id"] == "g300"
        assert thread["author_id"] == "a400"
        assert thread["thread_type"] == "bug"
        assert thread["status"] == "open"
        assert thread["suspected_project"] == "ChatMaster"

    @pytest.mark.asyncio
    async def test_get_returns_none_for_missing_thread(self, storage):
        result = await storage.get_support_thread("nonexistent")
        assert result is None

    @pytest.mark.asyncio
    async def test_update_changes_status(self, storage):
        await storage.store_support_thread(
            thread_id="t100",
            channel_id="c200",
            guild_id="g300",
            author_id="a400",
        )

        updated = await storage.update_support_thread("t100", status="resolved")
        assert updated is True

        thread = await storage.get_support_thread("t100")
        assert thread["status"] == "resolved"

    @pytest.mark.asyncio
    async def test_update_changes_summary(self, storage):
        await storage.store_support_thread(
            thread_id="t100",
            channel_id="c200",
            guild_id="g300",
            author_id="a400",
        )

        await storage.update_support_thread("t100", summary="Fixed the crash bug")
        thread = await storage.get_support_thread("t100")
        assert thread["summary"] == "Fixed the crash bug"

    @pytest.mark.asyncio
    async def test_update_returns_false_for_missing_thread(self, storage):
        result = await storage.update_support_thread("nonexistent", status="closed")
        assert result is False


# ---------------------------------------------------------------------------
# message_index
# ---------------------------------------------------------------------------

class TestMessageIndex:

    @pytest.mark.asyncio
    async def test_index_and_search_round_trip(self, storage):
        await storage.index_message(
            discord_message_id="msg_1",
            guild_id="g300",
            channel_id="c200",
            thread_id=None,
            author_id="a400",
            content="The bot crashes when I type /help",
            timestamp="2026-04-13T12:00:00",
            jump_url="https://discord.com/channels/g300/c200/msg_1",
        )

        results = await storage.search_message_index(
            query="crashes",
            guild_id="g300",
        )

        assert len(results) >= 1
        assert "crashes" in results[0]["content"]

    @pytest.mark.asyncio
    async def test_index_message_ignores_duplicates(self, storage):
        row1 = await storage.index_message(
            discord_message_id="msg_dup",
            guild_id="g300",
            channel_id="c200",
            thread_id=None,
            author_id="a400",
            content="duplicate message",
            timestamp="2026-04-13T12:00:00",
        )
        row2 = await storage.index_message(
            discord_message_id="msg_dup",
            guild_id="g300",
            channel_id="c200",
            thread_id=None,
            author_id="a400",
            content="duplicate message",
            timestamp="2026-04-13T12:00:00",
        )

        assert row1 is not None
        assert row2 is None  # duplicate, not inserted

    @pytest.mark.asyncio
    async def test_search_scoped_to_thread(self, storage):
        await storage.index_message(
            discord_message_id="msg_t1",
            guild_id="g300",
            channel_id="c200",
            thread_id="thread_A",
            author_id="a400",
            content="crash in thread A",
            timestamp="2026-04-13T12:00:00",
        )
        await storage.index_message(
            discord_message_id="msg_t2",
            guild_id="g300",
            channel_id="c200",
            thread_id="thread_B",
            author_id="a400",
            content="crash in thread B",
            timestamp="2026-04-13T12:01:00",
        )

        results = await storage.search_message_index(
            query="crash",
            guild_id="g300",
            thread_id="thread_A",
        )

        assert len(results) == 1
        assert results[0]["thread_id"] == "thread_A"


# ---------------------------------------------------------------------------
# thread_summaries
# ---------------------------------------------------------------------------

class TestThreadSummaries:

    @pytest.mark.asyncio
    async def test_store_and_get_round_trip(self, storage):
        # Need a support thread first due to FK constraint
        await storage.store_support_thread(
            thread_id="t100",
            channel_id="c200",
            guild_id="g300",
            author_id="a400",
        )

        row_id = await storage.store_thread_summary(
            thread_id="t100",
            summary_type="rolling",
            problem="Bot crashes on /help",
            current_understanding="Null pointer in handler",
            attempted_fixes="Added null check",
            next_step="Deploy and verify",
            resolution=None,
        )
        assert row_id > 0

        summary = await storage.get_thread_summary("t100")
        assert summary is not None
        assert summary["thread_id"] == "t100"
        assert summary["problem"] == "Bot crashes on /help"
        assert summary["current_understanding"] == "Null pointer in handler"
        assert summary["attempted_fixes"] == "Added null check"
        assert summary["next_step"] == "Deploy and verify"
        assert summary["resolution"] is None

    @pytest.mark.asyncio
    async def test_get_returns_none_for_missing_thread(self, storage):
        result = await storage.get_thread_summary("nonexistent")
        assert result is None


# ---------------------------------------------------------------------------
# duplicate_links
# ---------------------------------------------------------------------------

class TestDuplicateLinks:

    @pytest.mark.asyncio
    async def test_store_and_get_round_trip(self, storage):
        row_id = await storage.store_duplicate_link(
            thread_id="t100",
            similar_thread_id="t200",
            similarity_score=0.85,
            link_type="similar",
        )
        assert row_id > 0

        links = await storage.get_similar_threads("t100")
        assert len(links) == 1
        assert links[0]["thread_id"] == "t100"
        assert links[0]["similar_thread_id"] == "t200"
        assert links[0]["similarity_score"] == 0.85
        assert links[0]["link_type"] == "similar"

    @pytest.mark.asyncio
    async def test_get_similar_threads_finds_reverse_direction(self):
        """get_similar_threads should return links where the thread is on either side."""
        import tempfile, os
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "test.sqlite3")
            s = Storage(db_path)
            await s.init()

            await s.store_duplicate_link(
                thread_id="t200",
                similar_thread_id="t100",
                similarity_score=0.75,
            )

            # Query from t100's perspective -- should find the link
            links = await s.get_similar_threads("t100")
            assert len(links) == 1
            assert links[0]["similar_thread_id"] == "t100"

    @pytest.mark.asyncio
    async def test_returns_empty_list_for_no_links(self, storage):
        links = await storage.get_similar_threads("nonexistent")
        assert links == []
