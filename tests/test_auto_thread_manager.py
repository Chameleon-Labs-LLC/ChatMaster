"""Tests for app.auto_thread_manager -- automatic thread creation for support channels."""

import time
import pytest
from unittest.mock import AsyncMock, MagicMock, PropertyMock, patch

import discord

from app.auto_thread_manager import (
    AutoThreadManager,
    THREAD_PREFIXES,
    MAX_THREAD_NAME_LENGTH,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_mock_channel(channel_id: int, category_id=None, is_thread=False):
    """Create a mock Discord channel or thread."""
    if is_thread:
        channel = MagicMock(spec=discord.Thread)
    else:
        channel = MagicMock(spec=discord.TextChannel)

    channel.id = channel_id
    channel.name = f"channel-{channel_id}"
    channel.category_id = category_id
    return channel


def _make_mock_message(
    author_id: int,
    channel,
    guild_id: int = 100,
    content: str = "test message",
):
    """Create a mock Discord message."""
    message = MagicMock(spec=discord.Message)
    message.id = 999
    message.content = content
    message.channel = channel
    message.author = MagicMock()
    message.author.id = author_id
    message.guild = MagicMock()
    message.guild.id = guild_id

    # create_thread returns an AsyncMock that resolves to a mock Thread
    mock_thread = MagicMock(spec=discord.Thread)
    mock_thread.id = 12345
    mock_thread.name = "test-thread"
    message.create_thread = AsyncMock(return_value=mock_thread)

    return message, mock_thread


def _make_intent(intent: str = "bug_report", keywords=None, project=None):
    """Create a mock IntentResult matching the Protocol."""
    mock = MagicMock()
    mock.intent = intent
    metadata = {}
    if keywords:
        metadata["keywords"] = keywords
    if project:
        metadata["project"] = project
    mock.metadata = metadata
    return mock


# ---------------------------------------------------------------------------
# is_support_channel
# ---------------------------------------------------------------------------

class TestIsSupportChannel:
    def test_returns_true_for_configured_channel(self):
        storage = MagicMock()
        manager = AutoThreadManager(
            storage=storage,
            support_channels=["42"],
            support_categories=[],
        )
        channel = _make_mock_channel(42)
        assert manager.is_support_channel(channel) is True

    def test_returns_false_for_non_configured_channel(self):
        storage = MagicMock()
        manager = AutoThreadManager(
            storage=storage,
            support_channels=["42"],
            support_categories=[],
        )
        channel = _make_mock_channel(99)
        assert manager.is_support_channel(channel) is False

    def test_returns_true_for_channel_in_support_category(self):
        storage = MagicMock()
        manager = AutoThreadManager(
            storage=storage,
            support_channels=[],
            support_categories=["500"],
        )
        channel = _make_mock_channel(42, category_id=500)
        assert manager.is_support_channel(channel) is True

    def test_returns_false_for_channel_in_other_category(self):
        storage = MagicMock()
        manager = AutoThreadManager(
            storage=storage,
            support_channels=[],
            support_categories=["500"],
        )
        channel = _make_mock_channel(42, category_id=600)
        assert manager.is_support_channel(channel) is False


class TestThreadOnAddressChannel:
    def test_returns_true_for_all_channels_when_no_address_filters_are_configured(self):
        manager = AutoThreadManager(
            storage=MagicMock(),
            support_channels=[],
            support_categories=[],
            thread_on_address_channels=[],
            thread_on_address_categories=[],
        )

        assert manager.is_thread_on_address_channel(_make_mock_channel(42)) is True

    def test_returns_true_for_configured_address_channel(self):
        manager = AutoThreadManager(
            storage=MagicMock(),
            support_channels=[],
            support_categories=[],
            thread_on_address_channels=["42"],
            thread_on_address_categories=[],
        )

        assert manager.is_thread_on_address_channel(_make_mock_channel(42)) is True

    def test_returns_true_for_channel_in_address_category(self):
        manager = AutoThreadManager(
            storage=MagicMock(),
            support_channels=[],
            support_categories=[],
            thread_on_address_channels=[],
            thread_on_address_categories=["500"],
        )

        assert manager.is_thread_on_address_channel(_make_mock_channel(42, category_id=500)) is True

    def test_returns_false_for_unconfigured_address_channel(self):
        manager = AutoThreadManager(
            storage=MagicMock(),
            support_channels=[],
            support_categories=[],
            thread_on_address_channels=["42"],
            thread_on_address_categories=[],
        )

        assert manager.is_thread_on_address_channel(_make_mock_channel(99)) is False


# ---------------------------------------------------------------------------
# maybe_create_thread
# ---------------------------------------------------------------------------

class TestMaybeCreateThread:

    @pytest.mark.asyncio
    async def test_creates_thread_for_valid_bug_report(self):
        storage = MagicMock()
        storage.store_support_thread = AsyncMock(return_value=1)
        manager = AutoThreadManager(
            storage=storage,
            support_channels=["42"],
            support_categories=[],
        )

        channel = _make_mock_channel(42)
        message, mock_thread = _make_mock_message(
            author_id=1, channel=channel, content="Bot crashes on login",
        )
        intent = _make_intent("bug_report", keywords=["crash", "login"])

        thread = await manager.maybe_create_thread(message, intent)

        assert thread is mock_thread
        message.create_thread.assert_awaited_once()
        storage.store_support_thread.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_returns_none_when_not_in_support_channel(self):
        storage = MagicMock()
        manager = AutoThreadManager(
            storage=storage,
            support_channels=["42"],
            support_categories=[],
        )

        channel = _make_mock_channel(99)  # not a support channel
        message, _ = _make_mock_message(author_id=1, channel=channel)
        intent = _make_intent("bug_report")

        result = await manager.maybe_create_thread(message, intent)
        assert result is None

    @pytest.mark.asyncio
    async def test_returns_none_when_already_in_thread(self):
        storage = MagicMock()
        manager = AutoThreadManager(
            storage=storage,
            support_channels=["42"],
            support_categories=[],
        )

        channel = _make_mock_channel(42, is_thread=True)
        message, _ = _make_mock_message(author_id=1, channel=channel)
        intent = _make_intent("bug_report")

        result = await manager.maybe_create_thread(message, intent)
        assert result is None

    @pytest.mark.asyncio
    async def test_returns_none_when_no_guild(self):
        storage = MagicMock()
        manager = AutoThreadManager(
            storage=storage,
            support_channels=["42"],
            support_categories=[],
        )

        channel = _make_mock_channel(42)
        message, _ = _make_mock_message(author_id=1, channel=channel)
        message.guild = None
        intent = _make_intent("bug_report")

        result = await manager.maybe_create_thread(message, intent)
        assert result is None

    @pytest.mark.asyncio
    async def test_debounce_blocks_second_call(self):
        storage = MagicMock()
        storage.store_support_thread = AsyncMock(return_value=1)
        manager = AutoThreadManager(
            storage=storage,
            support_channels=["42"],
            support_categories=[],
            debounce_seconds=120,
        )

        channel = _make_mock_channel(42)
        message1, mock_thread1 = _make_mock_message(
            author_id=1, channel=channel, content="first bug",
        )
        intent = _make_intent("bug_report", keywords=["crash"])

        # First call should succeed
        result1 = await manager.maybe_create_thread(message1, intent)
        assert result1 is mock_thread1

        # Second call from same user should be debounced
        message2, _ = _make_mock_message(
            author_id=1, channel=channel, content="second bug",
        )
        result2 = await manager.maybe_create_thread(message2, intent)
        assert result2 is None


class TestEnsureAddressedThread:

    @pytest.mark.asyncio
    async def test_creates_thread_for_addressed_message_in_configured_channel(self):
        manager = AutoThreadManager(
            storage=MagicMock(),
            support_channels=[],
            support_categories=[],
            thread_on_address_channels=["42"],
            thread_on_address_categories=[],
        )

        channel = _make_mock_channel(42)
        message, mock_thread = _make_mock_message(
            author_id=1,
            channel=channel,
            content="<@999> can you help with the login crash please?",
        )

        thread = await manager.ensure_addressed_thread(message)

        assert thread is mock_thread
        message.create_thread.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_returns_none_when_addressed_message_is_already_in_thread(self):
        manager = AutoThreadManager(
            storage=MagicMock(),
            support_channels=[],
            support_categories=[],
            thread_on_address_channels=["42"],
            thread_on_address_categories=[],
        )

        channel = _make_mock_channel(42, is_thread=True)
        message, _ = _make_mock_message(author_id=1, channel=channel)

        result = await manager.ensure_addressed_thread(message)

        assert result is None

    def test_build_addressed_thread_name_is_discord_safe(self):
        manager = AutoThreadManager(
            storage=MagicMock(),
            support_channels=[],
            support_categories=[],
            thread_on_address_channels=["42"],
            thread_on_address_categories=[],
        )
        message = MagicMock(spec=discord.Message)
        message.content = "   Need   help   with\nlogin crash   and weird whitespace   " * 5

        name = manager.build_addressed_thread_name(message)

        assert name
        assert len(name) <= MAX_THREAD_NAME_LENGTH
        assert "  " not in name


# ---------------------------------------------------------------------------
# Thread naming
# ---------------------------------------------------------------------------

class TestBuildThreadName:

    def test_prefix_plus_keywords(self):
        name = AutoThreadManager._build_thread_name(
            "bug_report", "some message", ["crash", "startup"], use_prefix=True,
        )
        assert name == "[BUG] crash startup"

    def test_no_prefix(self):
        name = AutoThreadManager._build_thread_name(
            "bug_report", "some message", ["crash"], use_prefix=False,
        )
        assert name == "crash"

    def test_falls_back_to_message_content_when_no_keywords(self):
        name = AutoThreadManager._build_thread_name(
            "support_request", "My bot won't start and I need help", [], use_prefix=True,
        )
        assert name.startswith("[HELP]")
        assert "My bot won't start" in name

    def test_truncates_long_names(self):
        keywords = ["word"] * 50  # very long
        name = AutoThreadManager._build_thread_name(
            "bug_report", "", keywords, use_prefix=True,
        )
        assert len(name) <= MAX_THREAD_NAME_LENGTH

    def test_empty_yields_fallback_name(self):
        name = AutoThreadManager._build_thread_name(
            "unknown", "", [], use_prefix=False,
        )
        assert name == "Support Thread"
