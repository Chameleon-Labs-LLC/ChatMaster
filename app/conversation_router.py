"""
Conversation Router - Routes messages to isolated conversation tracks.

Uses ConversationKey (frozen dataclass) instead of string-based IDs.
"""
import asyncio
import logging
from dataclasses import dataclass
from typing import Dict, Optional, Set

log = logging.getLogger("conversation_router")


@dataclass(frozen=True)
class ConversationKey:
    """Composite key identifying a unique conversation.

    - guild_id: Guild ID, or 0 for DMs
    - channel_id: Real channel ID (parent channel for threads)
    - thread_id: Thread ID if inside a thread, else None
    - user_id: Message author ID, or 0 for shared thread sessions
    """
    guild_id: int
    channel_id: int
    thread_id: Optional[int]
    user_id: int

    def to_db_string(self) -> str:
        """Deterministic string for DB conversation_id column."""
        return f"{self.guild_id}:{self.channel_id}:{self.thread_id or 0}:{self.user_id}"


class ConversationRouter:
    """Routes messages to isolated conversation tracks using ConversationKey."""

    def __init__(self):
        self._locks: Dict[ConversationKey, asyncio.Lock] = {}
        self._lock_access_lock = asyncio.Lock()

    async def get_lock(self, key: ConversationKey) -> asyncio.Lock:
        """Get or create an asyncio.Lock for a conversation key."""
        async with self._lock_access_lock:
            if key not in self._locks:
                self._locks[key] = asyncio.Lock()
            return self._locks[key]

    def get_key(self, message) -> ConversationKey:
        """Produce a ConversationKey for the given message.

        Routing rules:
        1. Thread -> shared session (user_id=0), keyed by parent channel + thread
        2. DM -> guild_id=0, keyed by DM channel + user
        3. Channel -> lane per user

        Reply chains (formerly track:) fall through to the channel lane.
        """
        guild_id = message.guild.id if message.guild else 0

        # 1. Thread — duck-type: has parent_id (discord.Thread)
        if hasattr(message.channel, 'parent_id'):
            parent_id = message.channel.parent_id or message.channel.id
            return ConversationKey(
                guild_id=guild_id,
                channel_id=parent_id,
                thread_id=message.channel.id,
                user_id=0,
            )

        # 2. DM — duck-type: no guild means DM
        if not message.guild:
            return ConversationKey(
                guild_id=0,
                channel_id=message.channel.id,
                thread_id=None,
                user_id=message.author.id,
            )

        # 3. Standard channel lane (replies fall through here too)
        return ConversationKey(
            guild_id=guild_id,
            channel_id=message.channel.id,
            thread_id=None,
            user_id=message.author.id,
        )

    def is_busy(self, key: ConversationKey) -> bool:
        """True while a turn holds this conversation's lock."""
        lock = self._locks.get(key)
        return lock is not None and lock.locked()

    def cleanup_locks(self, active_keys: Set[ConversationKey]) -> int:
        """Remove locks for conversations no longer in active sessions.

        Args:
            active_keys: Set of ConversationKeys currently in _sessions.

        Returns:
            Number of locks removed.
        """
        # A held lock belongs to a running turn: dropping it would let a
        # second turn for the same conversation start beside it.
        stale = [
            k for k, lock in self._locks.items()
            if k not in active_keys and not lock.locked()
        ]
        for k in stale:
            del self._locks[k]
        return len(stale)
