"""Tests for app.retrieval_service -- unified ranked retrieval."""

import pytest
from unittest.mock import AsyncMock, MagicMock, PropertyMock
from datetime import datetime, timezone

import discord

from app.retrieval_service import RetrievalService, RetrievalContext, SearchResult


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_index_row(
    content: str = "test content",
    author_id: str = "1",
    channel_id: str = "100",
    thread_id: str | None = None,
    guild_id: str = "999",
    timestamp: str = "2026-04-13T12:00:00",
    jump_url: str | None = None,
):
    return {
        "id": 1,
        "discord_message_id": "msg_1",
        "guild_id": guild_id,
        "channel_id": channel_id,
        "thread_id": thread_id,
        "author_id": author_id,
        "content": content,
        "timestamp": timestamp,
        "jump_url": jump_url,
        "attachment_metadata": None,
        "tags": None,
    }


def _make_context(
    guild_id: str = "999",
    channel_id: str = "100",
    thread_id: str | None = None,
    user_id: str = "1",
):
    return RetrievalContext(
        guild_id=guild_id,
        channel_id=channel_id,
        thread_id=thread_id,
        user_id=user_id,
    )


# ---------------------------------------------------------------------------
# retrieve
# ---------------------------------------------------------------------------

class TestRetrievalServiceRetrieve:

    @pytest.mark.asyncio
    async def test_returns_results_from_thread_search_layer1(self):
        storage = MagicMock()
        rows = [_make_index_row(content="found in thread", thread_id="t1")]
        storage.search_message_index = AsyncMock(return_value=rows)

        service = RetrievalService(storage=storage, min_results=1, max_results=10)
        context = _make_context(thread_id="t1")

        results = await service.retrieve("crash", context)

        assert len(results) >= 1
        assert results[0].content == "found in thread"
        assert results[0].source_type == "thread"

    @pytest.mark.asyncio
    async def test_cascades_to_channel_search_when_thread_insufficient(self):
        storage = MagicMock()
        # Thread search returns nothing; channel search returns a result
        storage.search_message_index = AsyncMock(
            side_effect=[
                [],                                             # Layer 1 thread
                [_make_index_row(content="found in channel")],  # Layer 2 channel
            ]
        )

        service = RetrievalService(storage=storage, min_results=1, max_results=10)
        context = _make_context(thread_id="t1")

        results = await service.retrieve("crash", context)

        assert len(results) >= 1
        assert results[0].content == "found in channel"
        assert results[0].source_type == "channel"
        assert storage.search_message_index.await_count == 2

    @pytest.mark.asyncio
    async def test_early_exits_when_min_results_met(self):
        storage = MagicMock()
        rows = [
            _make_index_row(content="result 1"),
            _make_index_row(content="result 2"),
            _make_index_row(content="result 3"),
        ]
        storage.search_message_index = AsyncMock(return_value=rows)

        service = RetrievalService(storage=storage, min_results=3, max_results=10)
        context = _make_context(thread_id="t1")

        results = await service.retrieve("crash", context)

        # Should have stopped after Layer 1 since min_results was met
        storage.search_message_index.assert_awaited_once()
        assert len(results) == 3


# ---------------------------------------------------------------------------
# should_index
# ---------------------------------------------------------------------------

class TestShouldIndex:

    def test_returns_false_for_bot_messages(self):
        service = RetrievalService(storage=MagicMock())
        message = MagicMock()
        message.author.bot = True
        message.channel.id = 42

        assert service.should_index(message) is False

    def test_returns_true_for_support_channel_message(self):
        service = RetrievalService(storage=MagicMock())
        message = MagicMock()
        message.author.bot = False
        message.channel.id = 42

        result = service.should_index(
            message,
            index_support=True,
            support_channels={"42"},
        )
        assert result is True

    def test_returns_false_for_non_support_channel_without_index_all(self):
        service = RetrievalService(storage=MagicMock())
        message = MagicMock()
        message.author.bot = False
        message.channel.id = 99

        result = service.should_index(
            message,
            index_support=True,
            support_channels={"42"},
        )
        assert result is False

    def test_returns_true_for_any_non_bot_when_index_all(self):
        service = RetrievalService(storage=MagicMock())
        message = MagicMock()
        message.author.bot = False
        message.channel.id = 99

        result = service.should_index(message, index_all=True)
        assert result is True

    def test_returns_true_for_thread_when_parent_is_support_channel(self):
        service = RetrievalService(storage=MagicMock())
        parent = MagicMock()
        parent.id = 42
        parent.category_id = None
        message = MagicMock()
        message.author.bot = False
        message.channel = MagicMock(spec=discord.Thread)
        message.channel.id = 999
        message.channel.parent = parent

        result = service.should_index(
            message,
            index_support=True,
            support_channels={"42"},
        )

        assert result is True

    def test_returns_true_for_thread_when_parent_category_is_support_category(self):
        service = RetrievalService(storage=MagicMock())
        parent = MagicMock()
        parent.id = 42
        parent.category_id = 500
        message = MagicMock()
        message.author.bot = False
        message.channel = MagicMock(spec=discord.Thread)
        message.channel.id = 999
        message.channel.parent = parent

        result = service.should_index(
            message,
            index_support=True,
            support_channels=set(),
            support_categories={"500"},
        )

        assert result is True


# ---------------------------------------------------------------------------
# index_message
# ---------------------------------------------------------------------------

class TestIndexMessage:

    @pytest.mark.asyncio
    async def test_calls_storage_with_correct_fields(self):
        storage = MagicMock()
        storage.index_message = AsyncMock(return_value=1)

        service = RetrievalService(storage=storage)

        message = MagicMock()
        message.id = 555
        message.guild = MagicMock()
        message.guild.id = 999
        message.channel = MagicMock(spec=discord.TextChannel)
        message.channel.id = 100
        message.author = MagicMock()
        message.author.id = 1
        message.content = "test message content"
        message.created_at = datetime(2026, 4, 13, 12, 0, tzinfo=timezone.utc)
        message.jump_url = "https://discord.com/channels/999/100/555"
        message.attachments = []

        await service.index_message(message)

        storage.index_message.assert_awaited_once()
        call_kwargs = storage.index_message.call_args.kwargs
        assert call_kwargs["discord_message_id"] == "555"
        assert call_kwargs["guild_id"] == "999"
        assert call_kwargs["channel_id"] == "100"
        assert call_kwargs["thread_id"] is None  # not a thread
        assert call_kwargs["author_id"] == "1"
        assert call_kwargs["content"] == "test message content"

    @pytest.mark.asyncio
    async def test_index_message_in_thread_sets_thread_id(self):
        storage = MagicMock()
        storage.index_message = AsyncMock(return_value=1)

        service = RetrievalService(storage=storage)

        message = MagicMock()
        message.id = 556
        message.guild = MagicMock()
        message.guild.id = 999
        message.channel = MagicMock(spec=discord.Thread)
        message.channel.id = 200
        message.author = MagicMock()
        message.author.id = 1
        message.content = "reply in thread"
        message.created_at = datetime(2026, 4, 13, 12, 0, tzinfo=timezone.utc)
        message.jump_url = "https://discord.com/channels/999/200/556"
        message.attachments = []

        await service.index_message(message)

        call_kwargs = storage.index_message.call_args.kwargs
        assert call_kwargs["thread_id"] == "200"
