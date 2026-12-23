"""User preference management for bot conversations.

Simplified from the original memory_manager.py to focus only on user preferences
(name, pronouns, etc.) rather than full conversation memories.

Supports semantic intent detection:
- STORE: "call me Leland" -> stores the preference
- RETRIEVE: "remember what to call me?" -> retrieves stored preference
"""
from __future__ import annotations
import logging
import re
from dataclasses import dataclass
from enum import Enum
from typing import Optional, TYPE_CHECKING

if TYPE_CHECKING:
    from app.storage import Storage
    from app.llm_classifier import LLMClassifier

log = logging.getLogger("preferences")


class PreferenceIntent(Enum):
    """Intent classification for preference-related messages."""
    STORE = "store"              # User explicitly asks to remember (e.g., "remember to call me X")
    RETRIEVE = "retrieve"        # User wants to recall stored info (e.g., "what should you call me?")
    INFORMATIONAL = "info"       # User shares info but doesn't ask to store (e.g., "call me X")
    UNKNOWN = "unknown"          # No preference-related intent detected


@dataclass
class Preference:
    """Represents a single user preference."""
    id: int
    user_id: int
    scope_id: int
    key: str
    value: str
    created_at: str
    updated_at: str


@dataclass
class PreferenceIntentResult:
    """Result of semantic intent detection for preferences."""
    intent: PreferenceIntent
    key: Optional[str] = None      # Preference key (e.g., 'name', 'pronouns')
    value: Optional[str] = None    # Value to store (only for STORE intent)
    confidence: float = 0.0        # Confidence score (0.0 - 1.0)


class PreferenceManager:
    """Manages user preferences for bot conversations.

    This is a simplified replacement for MemoryManager that only handles
    user preferences like preferred name, pronouns, etc.

    Supports semantic intent detection to distinguish:
    - STORE: "call me Leland" -> stores preference
    - RETRIEVE: "what should you call me?" -> retrieves stored preference
    """

    # EXPLICIT STORE patterns - ONLY triggered when user explicitly asks to remember
    # User must say "remember" or "don't forget" to trigger storage
    # Each tuple is (pattern, preference_key, group_index for value)
    STORE_PATTERNS = [
        # Explicit "remember to call me X" patterns
        (r"\bremember\s+to\s+call\s+me\s+([A-Za-z][A-Za-z0-9_-]*)", 'name', 1),
        (r"\bremember\s+(?:that\s+)?my\s+name\s+is\s+([A-Za-z][A-Za-z0-9_-]*)", 'name', 1),
        (r"\bremember\s+(?:that\s+)?i\s+(?:go\s+by|am\s+called)\s+([A-Za-z][A-Za-z0-9_-]*)", 'name', 1),
        (r"\bremember\s+(?:that\s+)?my\s+pronouns?\s+(?:are|is)\s+(\S+(?:/\S+)?)", 'pronouns', 1),
        (r"\bdon't\s+forget\s+(?:to\s+)?call\s+me\s+([A-Za-z][A-Za-z0-9_-]*)", 'name', 1),
        (r"\bplease\s+remember\s+(?:to\s+)?call\s+me\s+([A-Za-z][A-Za-z0-9_-]*)", 'name', 1),
        (r"\bplease\s+remember\s+(?:that\s+)?my\s+name\s+is\s+([A-Za-z][A-Za-z0-9_-]*)", 'name', 1),
        (r"\bplease\s+remember\s+(?:that\s+)?my\s+pronouns?\s+(?:are|is)\s+(\S+(?:/\S+)?)", 'pronouns', 1),
        # "save" or "store" my preference
        (r"\b(?:save|store)\s+(?:that\s+)?(?:my\s+name\s+is|to\s+call\s+me)\s+([A-Za-z][A-Za-z0-9_-]*)", 'name', 1),
        (r"\b(?:save|store)\s+(?:that\s+)?my\s+pronouns?\s+(?:as|are|is)\s+(\S+(?:/\S+)?)", 'pronouns', 1),
    ]

    # RETRIEVE patterns - user wants to recall stored preference info
    # Kept narrow: general conversation recall ("remember our conversation",
    # "do you remember when...") is handled by Context Intelligence, not here.
    # Each tuple is (pattern, preference_key) - no value extraction needed
    RETRIEVE_PATTERNS = [
        # Name retrieval
        (r"\b(?:what|how)\s+(?:should\s+you|do\s+you|to)\s+call\s+me", 'name'),
        (r"\bremember\s+(?:what\s+to\s+call\s+me|my\s+name)", 'name'),
        (r"\bwhat(?:'s|\s+is)\s+my\s+(?:preferred\s+)?name", 'name'),
        (r"\bwhat\s+(?:did\s+i\s+(?:say|tell)\s+you\s+to\s+)?call\s+me", 'name'),
        (r"\bdo\s+you\s+(?:remember|know)\s+(?:what\s+to\s+call\s+me|my\s+name)", 'name'),
        (r"\bwhat\s+(?:do\s+you\s+)?(?:have|know)\s+(?:about\s+)?my\s+name", 'name'),
        (r"\bremind\s+me\s+(?:of\s+)?(?:what\s+)?(?:to\s+call\s+me|my\s+name)", 'name'),
        # Pronoun retrieval
        (r"\bwhat(?:'s|\s+is|\s+are)\s+my\s+pronouns?", 'pronouns'),
        (r"\bremember\s+my\s+pronouns?", 'pronouns'),
        (r"\bdo\s+you\s+(?:remember|know)\s+my\s+pronouns?", 'pronouns'),
        (r"\bwhat\s+pronouns?\s+(?:do\s+i\s+use|should\s+you\s+use)", 'pronouns'),
        # Generic preference/memory retrieval
        (r"\bwhat\s+(?:do\s+you\s+)?(?:know|remember)\s+about\s+me", None),
        (r"\bwhat\s+(?:are\s+)?my\s+preferences?", None),
        (r"\bdo\s+you\s+remember\s+anything\s+about\s+me", None),
    ]

    # INFORMATIONAL patterns - user is telling us info but NOT asking to store
    # These are detected but NOT stored unless paired with explicit "remember"
    # Used for context understanding, not automatic storage
    INFORMATIONAL_PATTERNS = [
        (r"\bcall\s+me\s+([A-Za-z][A-Za-z0-9_-]*)", 'name', 1),
        (r"\bmy\s+name\s+is\s+([A-Za-z][A-Za-z0-9_-]*)", 'name', 1),
        (r"\bi\s+go\s+by\s+([A-Za-z][A-Za-z0-9_-]*)", 'name', 1),
        (r"\bi(?:'m|\s+am)\s+called\s+([A-Za-z][A-Za-z0-9_-]*)", 'name', 1),
        (r"\brefer\s+to\s+me\s+as\s+([A-Za-z][A-Za-z0-9_-]*)", 'name', 1),
        (r"\bmy\s+pronouns?\s+(?:are|is)\s+(\S+(?:/\S+)?)", 'pronouns', 1),
        (r"\buse\s+(\S+(?:/\S+)?)\s+pronouns?\s+for\s+me", 'pronouns', 1),
        (r"\bi\s+use\s+(\S+(?:/\S+)?)\s+pronouns?", 'pronouns', 1),
    ]

    # Legacy alias - now points to explicit STORE patterns only
    PREFERENCE_PATTERNS = STORE_PATTERNS
    # Keep old REMEMBER_STORE_PATTERNS for backwards compat (same as STORE_PATTERNS now)
    REMEMBER_STORE_PATTERNS = STORE_PATTERNS

    def __init__(self, storage: 'Storage'):
        """Initialize PreferenceManager.

        Args:
            storage: Storage instance for database operations
        """
        self.storage = storage
        log.info("PreferenceManager initialized")

    def detect_preference(self, message: str) -> Optional[tuple[str, str]]:
        """Detect if message contains a preference statement and extract it.

        Args:
            message: User message to analyze

        Returns:
            Tuple of (preference_key, preference_value) if found, None otherwise
        """
        for pattern, key, group_idx in self.PREFERENCE_PATTERNS:
            match = re.search(pattern, message, re.IGNORECASE)
            if match:
                value = match.group(group_idx).strip()
                # Clean up the value - remove trailing punctuation
                value = re.sub(r'[.,!?;:]+$', '', value)
                if value:
                    log.debug("Detected preference: %s = %s", key, value)
                    return (key, value)
        return None

    def detect_intent(self, message: str) -> PreferenceIntentResult:
        """Detect user's intent regarding preferences with semantic parsing.

        Distinguishes between:
        - STORE: User explicitly asks to remember (e.g., "remember to call me Leland")
        - RETRIEVE: User asks to recall stored info (e.g., "what should you call me?")
        - INFORMATIONAL: User shares info but doesn't ask to store (e.g., "call me Leland")

        Only STORE intent triggers actual database storage. INFORMATIONAL is detected
        but not stored - the LLM can use it in context for the current conversation.

        Args:
            message: User message to analyze

        Returns:
            PreferenceIntentResult with intent type, key, value, and confidence
        """
        # Priority 1: Check explicit STORE patterns (user must say "remember", "save", etc.)
        for pattern, key, group_idx in self.STORE_PATTERNS:
            match = re.search(pattern, message, re.IGNORECASE)
            if match:
                value = match.group(group_idx).strip()
                value = re.sub(r'[.,!?;:]+$', '', value)
                if value:
                    log.info("Intent: STORE (explicit) key=%s value=%s", key, value)
                    return PreferenceIntentResult(
                        intent=PreferenceIntent.STORE,
                        key=key,
                        value=value,
                        confidence=0.95
                    )

        # Priority 2: Check RETRIEVE patterns
        # "what should you call me?", "remember what to call me", "what are my pronouns?"
        for pattern, key in self.RETRIEVE_PATTERNS:
            match = re.search(pattern, message, re.IGNORECASE)
            if match:
                log.info("Intent: RETRIEVE key=%s", key)
                return PreferenceIntentResult(
                    intent=PreferenceIntent.RETRIEVE,
                    key=key,
                    value=None,
                    confidence=0.9
                )

        # Priority 3: Check INFORMATIONAL patterns (detected but NOT stored)
        # "call me Leland", "my name is Alex" - useful for context but user didn't ask to remember
        for pattern, key, group_idx in self.INFORMATIONAL_PATTERNS:
            match = re.search(pattern, message, re.IGNORECASE)
            if match:
                value = match.group(group_idx).strip()
                value = re.sub(r'[.,!?;:]+$', '', value)
                if value:
                    log.info("Intent: INFORMATIONAL (not stored) key=%s value=%s", key, value)
                    return PreferenceIntentResult(
                        intent=PreferenceIntent.INFORMATIONAL,
                        key=key,
                        value=value,
                        confidence=0.7
                    )

        # No preference-related intent detected
        return PreferenceIntentResult(
            intent=PreferenceIntent.UNKNOWN,
            key=None,
            value=None,
            confidence=0.0
        )

    async def detect_intent_with_llm(
        self,
        message: str,
        classifier: Optional['LLMClassifier'] = None
    ) -> PreferenceIntentResult:
        """Detect intent with optional LLM fallback for ambiguous cases.

        First tries regex patterns, then falls back to LLM classification
        for messages that seem preference-related but don't match patterns.

        Args:
            message: User message to analyze
            classifier: Optional LLM classifier for ambiguous cases

        Returns:
            PreferenceIntentResult with intent type, key, value, and confidence
        """
        # First try regex-based detection
        result = self.detect_intent(message)

        # If we got a clear result, return it
        if result.intent != PreferenceIntent.UNKNOWN:
            return result

        # If no classifier, can't do deeper analysis
        if not classifier:
            return result

        # Check if message might be preference-related using heuristics
        lower_msg = message.lower()
        preference_hints = [
            "remember", "recall", "call me", "my name", "pronouns",
            "prefer", "know about me", "what do you know"
        ]

        if not any(hint in lower_msg for hint in preference_hints):
            return result  # Message doesn't seem preference-related

        # Use LLM to classify ambiguous cases
        try:
            # Check if it's a RETRIEVE intent
            retrieve_answer = await classifier.classify(
                question="Is the user asking the bot to recall or retrieve information about themselves (like their name, preferences, or what the bot knows about them)?",
                context=f"User message: {message}"
            )

            if retrieve_answer == "YES":
                # Determine what preference they're asking about
                if any(w in lower_msg for w in ["name", "call"]):
                    key = "name"
                elif "pronoun" in lower_msg:
                    key = "pronouns"
                else:
                    key = None  # General "what do you know about me"

                log.info("Intent: RETRIEVE (LLM classified) key=%s", key)
                return PreferenceIntentResult(
                    intent=PreferenceIntent.RETRIEVE,
                    key=key,
                    value=None,
                    confidence=0.75
                )

            # Check if it's a STORE intent
            store_answer = await classifier.classify(
                question="Is the user telling the bot to remember or store a preference about themselves (like their preferred name or pronouns)?",
                context=f"User message: {message}"
            )

            if store_answer == "YES":
                # Try to extract the key and value
                if any(w in lower_msg for w in ["name", "call"]):
                    key = "name"
                elif "pronoun" in lower_msg:
                    key = "pronouns"
                else:
                    key = None

                # For STORE we need a value - can't determine without pattern match
                # Return as RETRIEVE-ish to prompt user for clarification
                log.info("Intent: STORE detected by LLM but no value extracted, key=%s", key)
                return PreferenceIntentResult(
                    intent=PreferenceIntent.STORE,
                    key=key,
                    value=None,  # LLM detected intent but couldn't extract value
                    confidence=0.6
                )

        except Exception as e:
            log.warning("LLM classification failed: %s", e)

        return result

    async def handle_intent(
        self,
        user_id: int,
        scope_id: int,
        message: str,
        classifier: Optional['LLMClassifier'] = None
    ) -> Optional[str]:
        """Handle preference intent and return appropriate context injection.

        For STORE: Stores the preference and returns confirmation context
        For RETRIEVE: Returns the stored preference as context for LLM
        For INFORMATIONAL: Returns context without storing (user didn't ask to remember)

        Args:
            user_id: User ID
            scope_id: Guild ID or 0 for DMs
            message: User message to analyze
            classifier: Optional LLM classifier for ambiguous cases

        Returns:
            Context string to inject into LLM prompt, or None if no action needed
        """
        # Use LLM-enhanced detection if classifier is provided
        if classifier:
            intent_result = await self.detect_intent_with_llm(message, classifier)
        else:
            intent_result = self.detect_intent(message)

        if intent_result.intent == PreferenceIntent.UNKNOWN:
            return None

        if intent_result.intent == PreferenceIntent.STORE:
            # User explicitly asked to remember - store the preference
            if intent_result.key and intent_result.value:
                try:
                    stored = await self.storage.store_preference(
                        user_id=user_id,
                        scope_id=scope_id,
                        preference_key=intent_result.key,
                        preference_value=intent_result.value
                    )
                    if stored is None:
                        # The member deleted their data during this turn
                        # (PR 119 council): nothing was saved.
                        return None
                    log.info("Stored preference for user %d: %s = %s",
                             user_id, intent_result.key, intent_result.value)
                    # Return context so LLM knows to acknowledge the storage
                    return f"[SYSTEM: User explicitly asked you to remember their {intent_result.key}: '{intent_result.value}'. This has been saved. Acknowledge this naturally.]"
                except Exception as e:
                    log.error("Failed to store preference: %s", e)
            return None

        if intent_result.intent == PreferenceIntent.RETRIEVE:
            # User wants to recall stored info - check DB first
            if intent_result.key:
                # User asked about a specific preference
                value = await self.storage.get_preference(user_id, scope_id, intent_result.key)
                if value:
                    return f"[SYSTEM: User is asking about their {intent_result.key}. You have stored: {intent_result.key} = '{value}'. Include this in your response.]"
                else:
                    return f"[SYSTEM: User is asking about their {intent_result.key}, but no preference is stored. Let them know you don't have that information stored yet, but they can ask you to remember it.]"
            else:
                # User asked about preferences in general
                context = await self.storage.get_preference_context(user_id, scope_id)
                if context:
                    return f"[SYSTEM: User is asking what you know about them. Here are their stored preferences: {context}]"
                else:
                    return "[SYSTEM: User is asking what you know about them, but no preferences are stored yet. Let them know they can ask you to remember things with phrases like 'remember to call me X'.]"

        if intent_result.intent == PreferenceIntent.INFORMATIONAL:
            # User shared info but didn't ask to remember - provide context but DON'T store
            # This allows LLM to use the info in current conversation only
            if intent_result.key and intent_result.value:
                log.info("Informational preference detected (not stored): %s = %s",
                         intent_result.key, intent_result.value)
                return f"[SYSTEM: User mentioned their {intent_result.key} is '{intent_result.value}' in this conversation. Use this for this conversation, but note: it was NOT saved to memory. If you think they want you to remember this permanently, you can mention they can say 'remember to call me {intent_result.value}'.]"

        return None

    async def detect_and_store(
        self,
        user_id: int,
        scope_id: int,
        message: str
    ) -> Optional[Preference]:
        """Detect and store a preference from a message.

        Args:
            user_id: User ID
            scope_id: Guild ID or 0 for DMs
            message: User message to analyze

        Returns:
            The stored Preference if one was detected, None otherwise
        """
        detected = self.detect_preference(message)
        if not detected:
            return None

        key, value = detected

        try:
            pref_id = await self.storage.store_preference(
                user_id=user_id,
                scope_id=scope_id,
                preference_key=key,
                preference_value=value
            )
            if pref_id is None:
                return None  # deleted during this turn (PR 119 council)
            log.info("Stored preference for user %d: %s = %s", user_id, key, value)

            # Get the full preference to return
            prefs = await self.storage.get_user_preferences(user_id, scope_id)
            for p in prefs:
                if p[1] == key:  # p[1] is preference_key
                    return Preference(
                        id=p[0],
                        user_id=user_id,
                        scope_id=scope_id,
                        key=p[1],
                        value=p[2],
                        created_at=p[3],
                        updated_at=p[4]
                    )

            return None
        except Exception as e:
            log.error("Failed to store preference for user %d: %s", user_id, e)
            return None

    async def get_context(self, user_id: int, scope_id: int) -> str:
        """Get formatted preference context for LLM injection.

        This returns a concise string suitable for including in the LLM system prompt.

        Args:
            user_id: User ID
            scope_id: Guild ID or 0 for DMs

        Returns:
            Formatted preference context string, or empty string if no preferences
        """
        return await self.storage.get_preference_context(user_id, scope_id)

    async def list_preferences(
        self,
        user_id: int,
        scope_id: Optional[int] = None
    ) -> list[Preference]:
        """List all preferences for a user.

        Args:
            user_id: User ID
            scope_id: Guild ID to filter by, or None for all scopes

        Returns:
            List of Preference objects
        """
        if scope_id is not None:
            rows = await self.storage.get_user_preferences(user_id, scope_id)
            return [
                Preference(
                    id=r[0],
                    user_id=user_id,
                    scope_id=scope_id,
                    key=r[1],
                    value=r[2],
                    created_at=r[3],
                    updated_at=r[4]
                )
                for r in rows
            ]

        # Storage's get_user_preferences() does not return the scope column,
        # so query it directly to preserve real per-row scope metadata.
        async with self.storage.get_connection() as db:
            async with db.execute(
                """
                SELECT id, scope_id, preference_key, preference_value, created_at, updated_at
                FROM user_preferences
                WHERE user_id = ?
                ORDER BY scope_id, preference_key
                """,
                (str(user_id),)
            ) as cur:
                rows = await cur.fetchall()
        return [
            Preference(
                id=int(r[0]),
                user_id=user_id,
                scope_id=int(r[1]),
                key=str(r[2]),
                value=str(r[3]),
                created_at=str(r[4]),
                updated_at=str(r[5])
            )
            for r in rows
        ]

    async def delete_preference(self, user_id: int, preference_id: int) -> bool:
        """Delete a specific preference.

        Args:
            user_id: User ID (for ownership check)
            preference_id: Preference ID to delete

        Returns:
            True if deleted, False if not found or not owned by user
        """
        return await self.storage.delete_preference(preference_id, user_id)

    async def delete_all(self, user_id: int) -> int:
        """Delete all preferences for a user.

        Args:
            user_id: User ID

        Returns:
            Number of preferences deleted
        """
        return await self.storage.delete_all_preferences(user_id)

    async def get_preference(
        self,
        user_id: int,
        scope_id: int,
        key: str
    ) -> Optional[str]:
        """Get a specific preference value.

        Args:
            user_id: User ID
            scope_id: Guild ID or 0 for DMs
            key: Preference key (e.g., 'name', 'pronouns')

        Returns:
            The preference value or None if not found
        """
        return await self.storage.get_preference(user_id, scope_id, key)
