"""Ephemeral session state management for bot conversations.

Provides:
- Per-user session tracking with configurable timeout
- First-message and message-count tracking for context injection decisions
- Natural language intent detection (remember, preference, goodbye)
- Preference injection scheduling

This module replaces the durable-memory parts of memory_manager.py.
Durable storage is handled by PreferenceManager (for preferences) and
RetrievalService (for message recall).
"""
from __future__ import annotations

import asyncio
import logging
import random
import re
from datetime import timedelta
from typing import Dict, Optional

from app.time_utils import utcnow

log = logging.getLogger("session_state")


class UserSession:
    """Tracks a user's ephemeral session state."""

    def __init__(self, user_id: int, session_timeout_minutes: int = 30):
        self.user_id = user_id
        self.session_timeout_minutes = session_timeout_minutes
        self.last_activity = utcnow()
        self.session_start = utcnow()
        self.is_first_message = True
        self.message_count = 0

    def is_online(self) -> bool:
        """Check if user is still considered online based on last activity."""
        timeout = timedelta(minutes=self.session_timeout_minutes)
        return utcnow() - self.last_activity < timeout

    def update_activity(self):
        """Update last activity timestamp and increment message count."""
        self.last_activity = utcnow()
        self.message_count += 1
        if self.is_first_message:
            self.is_first_message = False


class SessionStateManager:
    """Manages ephemeral session state for bot conversations.

    Tracks per-user session activity (online status, message counts, first-message flags)
    for context injection decisions. Does NOT store durable memories -- that's handled by
    PreferenceManager (for preferences) and RetrievalService (for message recall).
    """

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

    def __init__(self, session_timeout_minutes: int = 30):
        """Initialize SessionStateManager.

        Args:
            session_timeout_minutes: Minutes of inactivity before considering user offline.
        """
        self.session_timeout_minutes = session_timeout_minutes
        self.sessions: Dict[int, UserSession] = {}
        self._cleanup_task: Optional[asyncio.Task] = None
        log.info(
            "SessionStateManager initialized (session_timeout=%d min)",
            session_timeout_minutes,
        )

    async def start(self):
        """Start background cleanup task."""
        if self._cleanup_task is None:
            self._cleanup_task = asyncio.create_task(self._cleanup_loop())
            log.info("SessionStateManager cleanup task started")

    async def stop(self):
        """Stop background cleanup task and discard all sessions."""
        if self._cleanup_task is not None:
            self._cleanup_task.cancel()
            try:
                await self._cleanup_task
            except asyncio.CancelledError:
                pass
            self._cleanup_task = None

        self.sessions.clear()
        log.info("SessionStateManager stopped and all sessions cleared")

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
        """Remove inactive sessions."""
        inactive_users = [
            user_id
            for user_id, session in self.sessions.items()
            if not session.is_online()
        ]
        for user_id in inactive_users:
            del self.sessions[user_id]
            log.debug("Removed inactive session for user %d", user_id)

    def _get_or_create_session(self, user_id: int) -> UserSession:
        """Get an existing session or create a new one.

        If the session already exists, its activity timestamp is updated.

        Args:
            user_id: Discord user ID.

        Returns:
            The user's session.
        """
        if user_id not in self.sessions:
            self.sessions[user_id] = UserSession(user_id, self.session_timeout_minutes)
        else:
            self.sessions[user_id].update_activity()
        return self.sessions[user_id]

    # ------------------------------------------------------------------
    # Session context
    # ------------------------------------------------------------------

    def get_session_context(self, user_id: int) -> dict:
        """Get ephemeral session context for a user.

        Returns:
            Dict with session info: is_first_message, message_count,
            is_online, session_duration_minutes.
        """
        session = self.sessions.get(user_id)
        if not session:
            return {
                "is_first_message": True,
                "message_count": 0,
                "is_online": False,
                "session_duration_minutes": 0,
            }
        duration = (utcnow() - session.session_start).total_seconds() / 60
        return {
            "is_first_message": session.is_first_message,
            "message_count": session.message_count,
            "is_online": session.is_online(),
            "session_duration_minutes": round(duration, 1),
        }

    # ------------------------------------------------------------------
    # Intent detection
    # ------------------------------------------------------------------

    def detect_remember_intent(self, message: str) -> bool:
        """Detect if message contains a "remember" intent.

        When this returns True the caller should route to PreferenceManager
        rather than storing a durable memory directly.

        Args:
            message: User message to analyze.

        Returns:
            True if message contains a remember intent.
        """
        message_lower = message.lower()
        for pattern in self.REMEMBER_PATTERNS:
            if re.search(pattern, message_lower, re.IGNORECASE):
                return True
        return False

    def detect_preference_memory(self, message: str) -> bool:
        """Detect if message contains a user preference (e.g., 'always call me X').

        Args:
            message: User message to analyze.

        Returns:
            True if message contains a preference pattern.
        """
        message_lower = message.lower()
        for pattern in self.PREFERENCE_PATTERNS:
            if re.search(pattern, message_lower, re.IGNORECASE):
                return True
        return False

    def detect_goodbye(self, message: str) -> bool:
        """Detect if message indicates the user is leaving.

        Args:
            message: User message to analyze.

        Returns:
            True if message contains a goodbye pattern.
        """
        message_lower = message.lower()
        for pattern in self.GOODBYE_PATTERNS:
            if re.search(pattern, message_lower, re.IGNORECASE):
                return True
        return False

    # ------------------------------------------------------------------
    # Preference injection scheduling
    # ------------------------------------------------------------------

    def should_include_preferences(self, user_id: int, is_goodbye: bool = False) -> bool:
        """Determine if user preferences should be included in context.

        Preferences are included when:
        - This is the user's first message in the session.
        - The user is saying goodbye.
        - Randomly every ~10 messages (10% chance per message).

        Args:
            user_id: Discord user ID.
            is_goodbye: True if this is a goodbye message.

        Returns:
            True if preferences should be included.
        """
        session = self.sessions.get(user_id)
        if not session:
            return True  # First message -- include preferences

        # Always include on first message or goodbye
        if session.is_first_message or is_goodbye:
            return True

        # Infrequently: 10% chance per message, but at least once every 10 messages
        if session.message_count % 10 == 0 or random.random() < 0.1:
            return True

        return False
