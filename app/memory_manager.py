"""Memory management system for bot conversations.

Provides:
- In-memory caching of conversation memories
- Session tracking with configurable timeout
- Natural language "remember" detection
- Cross-bot memory references
- Cache size monitoring and auditing
"""
from __future__ import annotations

# DEPRECATED: Replaced by app/session_state.py as of 2026-04-13
# This module is retained for reference during migration. Do not add new features here.
import logging as _logging
_logging.getLogger(__name__).warning(
    "memory_manager.py is deprecated — use session_state.py (SessionStateManager)"
)

import asyncio
import logging
import random
import re
import sys
from datetime import datetime, timedelta
from app.time_utils import utcnow, now_iso
from typing import Optional, Dict, List, Tuple

log = logging.getLogger("memory")


class Memory:
    """Represents a single memory entry."""

    def __init__(
        self,
        id: int,
        user_id: int,
        personality_id: Optional[int],
        channel_id: int,
        scope_id: int,
        content: str,
        is_explicit: bool,
        memory_type: str,
        created_at: str
    ):
        self.id = id
        self.user_id = user_id
        self.personality_id = personality_id
        self.channel_id = channel_id
        self.scope_id = scope_id
        self.content = content
        self.is_explicit = is_explicit
        self.memory_type = memory_type
        self.created_at = created_at

    def get_size_bytes(self) -> int:
        """Estimate memory size in bytes."""
        return sys.getsizeof(self.content) + sys.getsizeof(self.created_at) + 64  # overhead


class UserSession:
    """Tracks a user's session state."""

    def __init__(self, user_id: int, session_timeout_minutes: int = 30):
        self.user_id = user_id
        self.session_timeout_minutes = session_timeout_minutes
        self.last_activity = utcnow()
        self.session_start = utcnow()
        self.cache: List[Memory] = []
        self.is_first_message = True  # Track if this is user's first message in session
        self.message_count = 0  # Track messages in session for infrequent preference injection

    def is_online(self) -> bool:
        """Check if user is still considered online based on last activity."""
        timeout = timedelta(minutes=self.session_timeout_minutes)
        return utcnow() - self.last_activity < timeout

    def update_activity(self):
        """Update last activity timestamp."""
        self.last_activity = utcnow()
        self.message_count += 1
        if self.is_first_message:
            self.is_first_message = False

    def add_memory(self, memory: Memory):
        """Add a memory to the session cache."""
        self.cache.append(memory)

    def get_cache_size_kb(self) -> float:
        """Calculate total cache size in KB."""
        total_bytes = sum(m.get_size_bytes() for m in self.cache)
        return total_bytes / 1024.0

    def get_num_memories(self) -> int:
        """Get number of memories in cache."""
        return len(self.cache)


class MemoryManager:
    """Manages memory system for bot conversations."""

    # Creative phrases for cross-bot memory references
    CROSS_BOT_PHRASES = [
        "Let me check with {personality}...",
        "I recall {personality} mentioning something about this...",
        "{personality} said something interesting about this earlier...",
        "If I remember correctly, {personality} discussed this...",
        "I believe {personality} had an insightful perspective on this...",
        "This reminds me of what {personality} was saying...",
        "{personality} brought up a good point about this before...",
        "I should consult with {personality} on this...",
        "According to {personality}, ...",
        "{personality} has some thoughts on this topic...",
        "Let me recall what {personality} mentioned...",
        "I think {personality} would want to add to this...",
        "{personality} shared some wisdom about this...",
        "Drawing from {personality}'s earlier comments...",
        "As {personality} noted previously...",
    ]

    # Patterns for detecting "remember" intent
    REMEMBER_PATTERNS = [
        r"\bremember\s+this\b",
        r"\bremember\s+that\b",
        r"\bdon'?t\s+forget\b",
        r"\bkeep\s+in\s+mind\b",
        r"\bmake\s+a\s+note\b",
        r"\bstore\s+this\b",
        r"\bsave\s+this\b",
        r"\bplease\s+remember\b",
    ]

    # Patterns for detecting "always call me X" preferences
    PREFERENCE_PATTERNS = [
        r"\balways\s+call\s+me\b",
        r"\balways\s+refer\s+to\s+me\s+as\b",
        r"\bcall\s+me\b.*\balways\b",
        r"\brefer\s+to\s+me\s+as\b.*\balways\b",
        r"\bmy\s+name\s+is\b",
        r"\bi\s+(?:go\s+by|prefer)\b",
    ]

    # Patterns for detecting goodbye/leaving
    GOODBYE_PATTERNS = [
        r"\b(?:bye|goodbye|see\s+ya|see\s+you|later|gtg|gotta\s+go)\b",
        r"\bi'?m\s+(?:leaving|going|out|off)\b",
        r"\btalk\s+(?:later|soon|tomorrow)\b",
    ]

    def __init__(self, storage, max_cache_size_kb: float = 1024.0, session_timeout_minutes: int = 30):
        """Initialize MemoryManager.

        Args:
            storage: Storage instance for database operations
            max_cache_size_kb: Maximum cache size in KB before forcing flush
            session_timeout_minutes: Minutes of inactivity before considering user offline
        """
        self.storage = storage
        self.max_cache_size_kb = max_cache_size_kb
        self.session_timeout_minutes = session_timeout_minutes
        self.sessions: Dict[int, UserSession] = {}
        self._cleanup_task: Optional[asyncio.Task] = None
        self._uncertainty_log: List[Tuple[datetime, int, str, str]] = []  # (timestamp, user_id, content, context)
        self._last_admin_summary: Optional[datetime] = None
        log.info(
            "MemoryManager initialized (max_cache_size_kb=%.1f, session_timeout=%d min)",
            max_cache_size_kb,
            session_timeout_minutes
        )

    async def start(self):
        """Start background cleanup task."""
        if self._cleanup_task is None:
            self._cleanup_task = asyncio.create_task(self._cleanup_loop())
            log.info("MemoryManager cleanup task started")

    async def stop(self):
        """Stop background cleanup task and flush all sessions."""
        if self._cleanup_task is not None:
            self._cleanup_task.cancel()
            try:
                await self._cleanup_task
            except asyncio.CancelledError:
                pass
            self._cleanup_task = None

        # Flush all active sessions
        for user_id in list(self.sessions.keys()):
            await self._flush_session(user_id, force=True)

        log.info("MemoryManager stopped and all sessions flushed")

    async def _cleanup_loop(self):
        """Background task to periodically clean up inactive sessions."""
        while True:
            try:
                await asyncio.sleep(60)  # Check every minute
                await self._cleanup_inactive_sessions()
            except asyncio.CancelledError:
                break
            except Exception as e:
                log.error("Error in cleanup loop: %s", e, exc_info=True)

    async def _cleanup_inactive_sessions(self):
        """Flush and remove inactive sessions."""
        inactive_users = []
        for user_id, session in self.sessions.items():
            if not session.is_online():
                inactive_users.append(user_id)

        for user_id in inactive_users:
            await self._flush_session(user_id)
            log.info("Flushed inactive session for user %d", user_id)

    async def _flush_session(self, user_id: int, force: bool = False):
        """Flush session cache to database.

        Args:
            user_id: User ID
            force: Force flush even if user is still online
        """
        session = self.sessions.get(user_id)
        if not session:
            return

        if not force and session.is_online():
            # Only flush if cache exceeds size limit
            if session.get_cache_size_kb() < self.max_cache_size_kb:
                return

        # Log cache stats
        if session.get_num_memories() > 0:
            try:
                await self.storage.log_cache_stats(
                    user_id=user_id,
                    cache_size_kb=session.get_cache_size_kb(),
                    num_memories=session.get_num_memories(),
                    session_start=session.session_start.isoformat(),
                    session_end=utcnow().isoformat()
                )
                log.info(
                    "Logged cache stats for user %d: %.2f KB, %d memories",
                    user_id,
                    session.get_cache_size_kb(),
                    session.get_num_memories()
                )
            except Exception as e:
                log.error("Failed to log cache stats for user %d: %s", user_id, e)

        # Clear cache
        session.cache.clear()

        # Remove session if user is offline
        if not session.is_online() or force:
            del self.sessions[user_id]
            log.debug("Removed session for user %d", user_id)
        else:
            # Reset session start for next period
            session.session_start = utcnow()

    def _get_or_create_session(self, user_id: int) -> UserSession:
        """Get or create a user session."""
        if user_id not in self.sessions:
            self.sessions[user_id] = UserSession(user_id, self.session_timeout_minutes)
        else:
            self.sessions[user_id].update_activity()
        return self.sessions[user_id]

    def detect_remember_intent(self, message: str) -> bool:
        """Detect if message contains "remember" intent.

        Args:
            message: User message to analyze

        Returns:
            True if message contains remember intent
        """
        message_lower = message.lower()
        for pattern in self.REMEMBER_PATTERNS:
            if re.search(pattern, message_lower, re.IGNORECASE):
                return True
        return False

    def detect_preference_memory(self, message: str) -> bool:
        """Detect if message contains a user preference (e.g., 'always call me X').

        Args:
            message: User message to analyze

        Returns:
            True if message contains preference pattern
        """
        message_lower = message.lower()
        for pattern in self.PREFERENCE_PATTERNS:
            if re.search(pattern, message_lower, re.IGNORECASE):
                return True
        return False

    def detect_goodbye(self, message: str) -> bool:
        """Detect if message indicates user is leaving.

        Args:
            message: User message to analyze

        Returns:
            True if message contains goodbye pattern
        """
        message_lower = message.lower()
        for pattern in self.GOODBYE_PATTERNS:
            if re.search(pattern, message_lower, re.IGNORECASE):
                return True
        return False

    def should_include_preferences(self, user_id: int, is_goodbye: bool = False) -> bool:
        """Determine if user preferences should be included in context.

        Preferences included:
        - First message in session
        - When user says goodbye
        - Randomly every ~10 messages (10% chance per message)

        Args:
            user_id: User ID
            is_goodbye: True if this is a goodbye message

        Returns:
            True if preferences should be included
        """
        session = self.sessions.get(user_id)
        if not session:
            return True  # First message, include preferences

        # Always include on first message or goodbye
        if session.is_first_message or is_goodbye:
            return True

        # Infrequently: 10% chance per message, but at least once every 10 messages
        import random
        if session.message_count % 10 == 0 or random.random() < 0.1:
            return True

        return False

    async def store_memory(
        self,
        user_id: int,
        channel_id: int,
        scope_id: int,
        content: str,
        personality_id: Optional[int] = None,
        is_explicit: bool = False,
        memory_type: str = 'conversation'
    ) -> int:
        """Store a memory both in cache and database.

        Args:
            user_id: User ID
            channel_id: Channel ID
            scope_id: Guild ID or 0 for DMs
            content: Memory content
            personality_id: Bot personality ID (None for user messages)
            is_explicit: True if user explicitly requested to remember
            memory_type: Type of memory

        Returns:
            Memory ID
        """
        # Store in database
        memory_id = await self.storage.store_memory(
            user_id=user_id,
            channel_id=channel_id,
            scope_id=scope_id,
            content=content,
            personality_id=personality_id,
            is_explicit=is_explicit,
            memory_type=memory_type
        )

        # Add to cache
        session = self._get_or_create_session(user_id)
        memory = Memory(
            id=memory_id,
            user_id=user_id,
            personality_id=personality_id,
            channel_id=channel_id,
            scope_id=scope_id,
            content=content,
            is_explicit=is_explicit,
            memory_type=memory_type,
            created_at=utcnow().isoformat()
        )
        session.add_memory(memory)

        # Check if we need to flush due to size
        if session.get_cache_size_kb() >= self.max_cache_size_kb:
            await self._flush_session(user_id)

        return memory_id

    async def get_relevant_memories(
        self,
        user_id: int,
        current_context: str,
        limit: int = 10,
        include_explicit: bool = True
    ) -> List[Tuple[Memory, str]]:
        """Get relevant memories for current context.

        Args:
            user_id: User ID
            current_context: Current conversation context
            limit: Maximum memories to return
            include_explicit: Include explicitly marked memories

        Returns:
            List of (Memory, personality_name) tuples, sorted by relevance
        """
        # Get all memories for user from database
        db_memories = await self.storage.get_all_memories(user_id=user_id, limit=100)

        # Convert to Memory objects
        memories: List[Memory] = []
        for mem in db_memories:
            memory = Memory(
                id=mem[0],
                user_id=mem[1],
                personality_id=mem[2],
                channel_id=mem[3],
                scope_id=mem[4],
                content=mem[5],
                is_explicit=mem[6],
                memory_type=mem[7],
                created_at=mem[8]
            )
            memories.append(memory)

        # Simple relevance scoring (can be improved with embeddings)
        scored_memories: List[Tuple[float, Memory]] = []
        context_lower = current_context.lower()
        context_words = set(context_lower.split())

        for memory in memories:
            score = 0.0

            # Explicit memories always get high score
            if memory.is_explicit and include_explicit:
                score += 10.0

            # Word overlap scoring
            memory_words = set(memory.content.lower().split())
            overlap = len(context_words & memory_words)
            score += overlap * 0.5

            # Recency bonus (more recent = higher score)
            try:
                created = datetime.fromisoformat(memory.created_at)
                age_hours = (utcnow() - created).total_seconds() / 3600
                recency_score = max(0, 5.0 - (age_hours / 24))  # Decay over days
                score += recency_score
            except Exception:
                pass

            if score > 0:
                scored_memories.append((score, memory))

        # Sort by score and limit
        scored_memories.sort(key=lambda x: -x[0])
        top_memories = scored_memories[:limit]

        # Get personality names for memories
        result: List[Tuple[Memory, str]] = []
        for score, memory in top_memories:
            personality_name = None
            if memory.personality_id is not None:
                try:
                    profile = await self.storage.get_personality(memory.personality_id)
                    if profile:
                        personality_name = profile[1]  # name is at index 1
                except Exception as e:
                    log.error("Failed to get personality %d: %s", memory.personality_id, e)

            result.append((memory, personality_name or "Unknown"))

        return result

    def generate_cross_bot_reference(self, personality_name: str) -> str:
        """Generate a creative cross-bot memory reference phrase.

        Args:
            personality_name: Name of the personality being referenced

        Returns:
            Formatted reference phrase
        """
        template = random.choice(self.CROSS_BOT_PHRASES)
        return template.format(personality=personality_name)

    async def build_memory_context(
        self,
        user_id: int,
        current_message: str,
        max_chars: int = 2000
    ) -> str:
        """Build memory context string for LLM injection.

        Smart filtering:
        - Preferences (always call me X): Only on first message, goodbye, or infrequently
        - Other explicit memories: Only if contextually relevant
        - Regular memories: Always check relevance

        Args:
            user_id: User ID
            current_message: Current user message
            max_chars: Maximum context characters

        Returns:
            Formatted memory context string
        """
        # Check if this is a goodbye
        is_goodbye = self.detect_goodbye(current_message)

        # Determine if we should include preferences
        include_prefs = self.should_include_preferences(user_id, is_goodbye)

        # Get all relevant memories
        all_relevant = await self.get_relevant_memories(
            user_id=user_id,
            current_context=current_message,
            limit=20
        )

        if not all_relevant:
            return ""

        # Filter memories based on type and context
        context_parts = []
        preferences = []
        contextual_memories = []

        for memory, personality_name in all_relevant:
            # Check if this is a preference memory
            is_preference = self.detect_preference_memory(memory.content)

            if is_preference:
                preferences.append((memory, personality_name))
            else:
                # For explicit non-preference memories, check if contextually relevant
                if memory.is_explicit:
                    # Check relevance WITHOUT the explicit bonus (pure word overlap)
                    # Must have at least 2 words in common to be considered relevant
                    relevance = self._calculate_word_overlap(memory, current_message)
                    if relevance >= 2.0:
                        contextual_memories.append((memory, personality_name))
                    else:
                        # Log uncertainty for admin summary
                        self._log_uncertainty(user_id, memory.content, current_message)
                else:
                    # Regular memories always considered if they passed relevance filtering
                    contextual_memories.append((memory, personality_name))

        # Build context
        if include_prefs and preferences:
            context_parts.append("# User Preferences:")
            for memory, personality_name in preferences[:2]:  # Max 2 preferences
                entry = f"- {memory.content}"
                context_parts.append(entry)

        if contextual_memories:
            if context_parts:  # Add separator if we have preferences
                context_parts.append("")
            context_parts.append("# Relevant Context:")

            current_length = sum(len(p) + 1 for p in context_parts)
            for memory, personality_name in contextual_memories:
                # Format memory entry
                if memory.personality_id is not None:
                    entry = f"- {personality_name}: {memory.content}"
                else:
                    entry = f"- User: {memory.content}"

                # Add cross-bot reference for bot memories
                if memory.personality_id is not None and random.random() < 0.3:  # 30% chance
                    reference = self.generate_cross_bot_reference(personality_name)
                    entry = f"- {reference} {memory.content}"

                if current_length + len(entry) + 1 > max_chars:
                    break

                context_parts.append(entry)
                current_length += len(entry) + 1

        return "\n".join(context_parts) if context_parts else ""

    def _calculate_relevance(self, memory: Memory, current_context: str) -> float:
        """Calculate relevance score for a memory.

        Args:
            memory: Memory to score
            current_context: Current conversation context

        Returns:
            Relevance score (higher = more relevant)
        """
        score = 0.0
        context_lower = current_context.lower()
        context_words = set(context_lower.split())
        memory_words = set(memory.content.lower().split())

        # Word overlap
        overlap = len(context_words & memory_words)
        score += overlap * 0.5

        # Explicit bonus (for initial ranking only)
        if memory.is_explicit:
            score += 3.0

        return score

    def _calculate_word_overlap(self, memory: Memory, current_context: str) -> float:
        """Calculate pure word overlap score (no bonuses).

        Args:
            memory: Memory to score
            current_context: Current conversation context

        Returns:
            Word overlap count
        """
        context_lower = current_context.lower()
        context_words = set(context_lower.split())
        memory_words = set(memory.content.lower().split())

        # Just word overlap, no bonuses
        overlap = len(context_words & memory_words)
        return float(overlap)

    def _log_uncertainty(self, user_id: int, memory_content: str, current_context: str):
        """Log uncertain memory relevance for admin review.

        Args:
            user_id: User ID
            memory_content: The memory content
            current_context: Current message context
        """
        self._uncertainty_log.append((
            utcnow(),
            user_id,
            memory_content,
            current_context
        ))
        log.debug(f"Logged uncertainty for user {user_id}: {memory_content[:50]}...")

    async def get_and_clear_uncertainty_log(self) -> List[Tuple[datetime, int, str, str]]:
        """Get and clear the uncertainty log for admin summary.

        Returns:
            List of (timestamp, user_id, memory_content, current_context)
        """
        result = self._uncertainty_log.copy()
        self._uncertainty_log.clear()
        return result

    def should_send_admin_summary(self) -> bool:
        """Check if it's time to send daily admin summary.

        Returns:
            True if summary should be sent
        """
        if not self._last_admin_summary:
            self._last_admin_summary = utcnow()
            return len(self._uncertainty_log) > 0

        # Send once per day if there are logged uncertainties
        time_since = utcnow() - self._last_admin_summary
        if time_since.total_seconds() >= 86400 and len(self._uncertainty_log) > 0:  # 24 hours
            self._last_admin_summary = utcnow()
            return True

        return False

    async def get_memory_summary(self, user_id: int) -> Dict[str, any]:
        """Get summary statistics for user's memories.

        Args:
            user_id: User ID

        Returns:
            Dictionary with memory statistics
        """
        total, explicit = await self.storage.get_memory_stats(user_id)

        # Get session stats if active
        session = self.sessions.get(user_id)
        cached_memories = session.get_num_memories() if session else 0
        cache_size_kb = session.get_cache_size_kb() if session else 0.0

        return {
            'total_memories': total,
            'explicit_memories': explicit,
            'cached_memories': cached_memories,
            'cache_size_kb': cache_size_kb,
            'is_online': session.is_online() if session else False
        }
