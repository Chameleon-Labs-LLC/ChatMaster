"""
Automatic thread creation for support channels.

Creates Discord threads for support requests in configured channels, managing
support thread metadata in SQLite for tracking and similar-thread lookups.
"""

import logging
import time
from dataclasses import dataclass
from typing import Optional, Protocol

import discord

from app.time_utils import utcnow, now_iso

log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Thread name prefixes by intent
# ---------------------------------------------------------------------------

THREAD_PREFIXES = {
    'bug_report': '[BUG]',
    'support_request': '[HELP]',
    'feature_request': '[FEAT]',
    'question': '[Q]',
}

INTENT_TO_THREAD_TYPE = {
    'bug_report': 'bug',
    'support_request': 'question',
    'feature_request': 'request',
}

# Discord limits thread names to 100 characters.
MAX_THREAD_NAME_LENGTH = 100


# ---------------------------------------------------------------------------
# Intent protocol – callers pass any object that satisfies this shape.
# ---------------------------------------------------------------------------

class IntentResult(Protocol):
    """Minimal protocol for the intent object passed to maybe_create_thread."""
    intent: str
    metadata: dict


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------

@dataclass
class SupportThread:
    """Metadata for a support thread stored in SQLite."""
    thread_id: str
    channel_id: str
    guild_id: str
    author_id: str
    thread_type: str             # bug, question, request, other
    status: str                  # open, investigating, waiting, resolved, closed
    summary: str | None
    suspected_project: str | None
    linked_report_id: int | None
    linked_github_url: str | None
    created_at: str
    updated_at: str


# ---------------------------------------------------------------------------
# Manager
# ---------------------------------------------------------------------------

class AutoThreadManager:
    """Create and track Discord threads for support channels."""

    def __init__(
        self,
        storage,
        support_channels: list[str],
        support_categories: list[str],
        debounce_seconds: int = 120,
        thread_name_prefix: bool = True,
        auto_similar_search: bool = True,
        max_similar_results: int = 3,
        thread_on_address_channels: list[str] | None = None,
        thread_on_address_categories: list[str] | None = None,
    ):
        self.storage = storage
        self.support_channels: set[str] = set(support_channels)
        self.support_categories: set[str] = set(support_categories)
        self.thread_on_address_channels: set[str] = set(thread_on_address_channels or [])
        self.thread_on_address_categories: set[str] = set(thread_on_address_categories or [])
        self.debounce_seconds = debounce_seconds
        self.thread_name_prefix = thread_name_prefix
        self.auto_similar_search = auto_similar_search
        self.max_similar_results = max_similar_results
        # user_id -> monotonic timestamp of last thread creation
        self._recent_threads: dict[str, float] = {}

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _cleanup_debounce(self) -> None:
        """Remove stale debounce entries (older than 2x debounce_seconds)."""
        cutoff = time.monotonic() - (self.debounce_seconds * 2)
        stale = [uid for uid, ts in self._recent_threads.items() if ts < cutoff]
        for uid in stale:
            del self._recent_threads[uid]

    def _is_debounced(self, user_id: str) -> bool:
        """Return True if the user created a thread too recently."""
        last = self._recent_threads.get(user_id)
        if last is None:
            return False
        return (time.monotonic() - last) < self.debounce_seconds

    def is_support_channel(self, channel: discord.abc.GuildChannel) -> bool:
        """Check whether *channel* is a monitored support channel.

        A channel qualifies if its ID is in ``support_channels`` **or** its
        parent category ID is in ``support_categories``.
        """
        if str(channel.id) in self.support_channels:
            return True
        category_id = getattr(channel, 'category_id', None)
        if category_id is not None and str(category_id) in self.support_categories:
            return True
        return False

    def is_thread_on_address_channel(self, channel: discord.abc.GuildChannel) -> bool:
        """Return True when addressed messages in *channel* should be handed off to a thread."""
        if not self.thread_on_address_channels and not self.thread_on_address_categories:
            return True
        if str(channel.id) in self.thread_on_address_channels:
            return True
        category_id = getattr(channel, 'category_id', None)
        if category_id is not None and str(category_id) in self.thread_on_address_categories:
            return True
        return False

    @staticmethod
    def _normalize_thread_title(text: str, *, fallback: str) -> str:
        title = ' '.join((text or '').split())
        if len(title) > MAX_THREAD_NAME_LENGTH:
            title = title[:MAX_THREAD_NAME_LENGTH - 1] + '\u2026'
        return title or fallback

    def build_addressed_thread_name(self, message: discord.Message) -> str:
        """Build a Discord-safe thread name for explicit address-based handoff."""
        return self._normalize_thread_title(message.content, fallback='Conversation Thread')

    @staticmethod
    def _build_thread_name(intent_name: str, message_content: str,
                           keywords: list[str], use_prefix: bool) -> str:
        """Build a Discord-safe thread name (max 100 chars)."""
        prefix = THREAD_PREFIXES.get(intent_name, '') if use_prefix else ''

        if keywords:
            title = ' '.join(keywords)
        else:
            title = message_content[:50]

        # Combine prefix and title, then truncate
        if prefix:
            name = f"{prefix} {title}"
        else:
            name = title

        # Strip control characters and excessive whitespace
        name = ' '.join(name.split())

        if len(name) > MAX_THREAD_NAME_LENGTH:
            name = name[:MAX_THREAD_NAME_LENGTH - 1] + '\u2026'

        return name or 'Support Thread'

    @staticmethod
    def _row_to_support_thread(row: dict) -> SupportThread:
        """Convert a database row (dict) to a SupportThread dataclass."""
        return SupportThread(
            thread_id=row['thread_id'],
            channel_id=row['channel_id'],
            guild_id=row['guild_id'],
            author_id=row['author_id'],
            thread_type=row.get('thread_type', 'other'),
            status=row.get('status', 'open'),
            summary=row.get('summary'),
            suspected_project=row.get('suspected_project'),
            linked_report_id=row.get('linked_report_id'),
            linked_github_url=row.get('linked_github_url'),
            created_at=row.get('created_at', ''),
            updated_at=row.get('updated_at', ''),
        )

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def maybe_create_thread(
        self,
        message: discord.Message,
        intent: IntentResult,
    ) -> Optional[discord.Thread]:
        """Create a support thread for *message* if conditions are met.

        Returns the new :class:`discord.Thread`, or ``None`` when no thread
        was created (wrong channel, debounced, already in a thread, etc.).
        """
        # Housekeeping
        self._cleanup_debounce()

        # Must be in a guild text channel
        if message.guild is None:
            return None

        # Already inside a thread – don't nest
        if isinstance(message.channel, discord.Thread):
            return None

        # Channel must be a support channel
        if not self.is_support_channel(message.channel):
            return None

        user_id = str(message.author.id)

        # Debounce – one thread per user per debounce window
        if self._is_debounced(user_id):
            log.debug(
                "Debounce: skipping thread creation for user %s in channel %s",
                user_id, message.channel.id,
            )
            return None

        intent_name = getattr(intent, 'intent', 'other')
        metadata = getattr(intent, 'metadata', {}) or {}
        keywords = metadata.get('keywords', [])

        thread_name = self._build_thread_name(
            intent_name, message.content, keywords, self.thread_name_prefix,
        )
        thread_type = INTENT_TO_THREAD_TYPE.get(intent_name, 'other')

        # Create the Discord thread
        try:
            thread = await message.create_thread(name=thread_name)
            log.info(
                "Created support thread %s (%s) for user %s in #%s [guild %s]",
                thread.id, thread_name, user_id,
                message.channel.name, message.guild.id,
            )
        except discord.HTTPException as exc:
            log.error(
                "Failed to create thread for message %s: %s", message.id, exc,
            )
            return None

        # Persist metadata
        try:
            await self.storage.store_support_thread(
                thread_id=str(thread.id),
                channel_id=str(message.channel.id),
                guild_id=str(message.guild.id),
                author_id=user_id,
                thread_type=thread_type,
                status='open',
                suspected_project=metadata.get('project'),
            )
        except Exception:
            log.exception(
                "Failed to store support thread metadata for thread %s", thread.id,
            )

        # Update debounce tracker
        self._recent_threads[user_id] = time.monotonic()

        return thread

    async def ensure_addressed_thread(self, message: discord.Message) -> Optional[discord.Thread]:
        """Create a thread immediately for an explicitly addressed message when configured."""
        if message.guild is None:
            return None
        if isinstance(message.channel, discord.Thread):
            return None
        if not self.is_thread_on_address_channel(message.channel):
            return None

        thread_name = self.build_addressed_thread_name(message)
        try:
            return await message.create_thread(name=thread_name)
        except discord.HTTPException as exc:
            log.error("Failed to create addressed thread for message %s: %s", message.id, exc)
            return None

    async def update_thread_status(
        self,
        thread_id: str,
        status: str,
        summary: str | None = None,
    ) -> None:
        """Update the status (and optional summary) of a support thread.

        Attempts to edit the Discord thread's name to reflect the new status
        but does not raise on API errors.
        """
        try:
            await self.storage.update_support_thread(
                thread_id, status=status, summary=summary,
            )
            log.info("Updated thread %s status to '%s'", thread_id, status)
        except Exception:
            log.exception("Failed to update support thread %s in storage", thread_id)

        # Best-effort Discord update – not critical if it fails
        try:
            # The storage layer doesn't give us a discord.Thread object, so we
            # skip the Discord API call here.  The caller (discord_client) has
            # access to the bot and can edit the thread directly if needed.
            pass
        except Exception:
            log.debug("Could not update Discord thread %s topic", thread_id)

    async def get_thread_metadata(self, thread_id: str) -> Optional[SupportThread]:
        """Return :class:`SupportThread` for *thread_id*, or ``None``."""
        try:
            row = await self.storage.get_support_thread(thread_id)
        except Exception:
            log.exception("Failed to fetch support thread %s", thread_id)
            return None

        if row is None:
            return None

        try:
            return self._row_to_support_thread(row)
        except (KeyError, TypeError):
            log.exception("Malformed support thread row for %s", thread_id)
            return None

    async def find_similar_threads(
        self,
        content: str,
        guild_id: str,
        limit: int = 3,
    ) -> list[SupportThread]:
        """Search the message index for threads with similar content.

        Returns up to *limit* :class:`SupportThread` objects.
        """
        try:
            results = await self.storage.search_message_index(
                content, guild_id, limit=limit,
            )
        except Exception:
            log.exception("search_message_index failed for guild %s", guild_id)
            return []

        # Extract unique thread IDs from search results
        seen: set[str] = set()
        threads: list[SupportThread] = []
        for row in results:
            tid = str(row.get('thread_id', ''))
            if not tid or tid in seen:
                continue
            seen.add(tid)

            meta = await self.get_thread_metadata(tid)
            if meta is not None:
                threads.append(meta)
            if len(threads) >= limit:
                break

        return threads
