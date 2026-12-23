"""
Context Intelligence - Human-like memory retrieval using mini-LLM.

This module provides intelligent context retrieval by using a fast mini-LLM
(like gpt-4o-mini) to detect references to past conversations and retrieve
relevant context to make the bot feel more human-like.
"""
# DEPRECATED: Replaced by app/retrieval_service.py as of 2026-04-13
# This module is retained for reference during migration. Do not add new features here.
import logging as _dep_logging
_dep_logging.getLogger(__name__).warning(
    "context_intelligence.py is deprecated — use retrieval_service.py (RetrievalService)"
)

import hashlib
import json
import logging
import re
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

from app.config import LLMSettings
from app.model_registry import resolve

log = logging.getLogger("context_intelligence")
log_interactions = logging.getLogger("llm.interactions")


# -----------------------------------------------------------------------------
# Prompt Templates
# -----------------------------------------------------------------------------

REFERENCE_DETECTION_PROMPT = """Analyze if this message references past conversations.

Message: "{message}"
Recent context: {recent_context}

Output JSON only:
{{"references_past": true, "confidence": 0.0, "type": "explicit"}}

Types:
- explicit: "remember when", "you said", "we talked about"
- implicit: "that thing", "like before", anaphoric pronouns referring to past topics
- topic: returning to a previously discussed subject without explicit reference
- none: no reference to past conversations

Respond with ONLY valid JSON, nothing else."""

QUERY_GENERATION_PROMPT = """Generate 1-3 search queries to find relevant past conversation context.

User's message: "{message}"
Reference type: {reference_type}

Output a JSON array of search queries. Focus on:
1. Core topics/entities the user is referencing
2. Implied past topics they might be referring to
3. Related concepts that would help answer them

Example output: ["user's cat Whiskers", "pet health discussion", "vet appointment"]

Respond with ONLY a valid JSON array, nothing else."""

RELEVANCE_FILTER_PROMPT = """Select the most relevant context for the current message.

User's message: "{message}"

Candidates (id, content, age):
{candidates}

Output JSON: {{"selected_ids": [1, 2], "summaries": {{"1": "brief summary", "2": "brief summary"}}}}

Select up to {max_count} items that are genuinely relevant to help answer the user.
Create brief summaries (5-10 words) of why each is relevant.

The bot should subtly use this context in its response WITHOUT explicitly saying
"you mentioned X earlier" or "as we discussed before".

Respond with ONLY valid JSON, nothing else."""


# -----------------------------------------------------------------------------
# Caching
# -----------------------------------------------------------------------------

class QueryCache:
    """LRU cache for mini-LLM query results to reduce API calls."""

    def __init__(self, max_size: int = 500, ttl_seconds: int = 300):
        self._cache: Dict[str, Tuple[Any, float]] = {}
        self._max_size = max_size
        self._ttl = ttl_seconds

    def _make_key(
        self, user_id: int, message_hash: str, operation: str, context_key: str
    ) -> str:
        """Generate cache key scoped to user, operation, and retrieval context."""
        return f"{operation}:{user_id}:{context_key}:{message_hash}"

    def _hash_message(self, message: str) -> str:
        """Create a short hash of the message for cache key."""
        return hashlib.md5(message[:100].encode()).hexdigest()[:16]

    def forget_user(self, user_id: int) -> int:
        """Drop a member's cached results (/privacy delete, ops #182)."""
        uid = str(int(user_id))
        gone = [k for k in self._cache if k.split(":", 2)[1:2] == [uid]]
        for k in gone:
            self._cache.pop(k, None)
        return len(gone)

    def get(
        self, user_id: int, message: str, operation: str, context_key: str = ""
    ) -> Optional[Any]:
        """Get cached result if not expired."""
        key = self._make_key(user_id, self._hash_message(message), operation, context_key)
        if key in self._cache:
            value, timestamp = self._cache[key]
            if time.time() - timestamp < self._ttl:
                return value
            else:
                del self._cache[key]
        return None

    def set(
        self, user_id: int, message: str, operation: str, value: Any, context_key: str = ""
    ) -> None:
        """Cache a result with timestamp."""
        from app import privacy_gate

        if privacy_gate.deleted_since_turn(user_id):
            return  # the member ran /privacy delete during this turn (ops #182)
        # Evict oldest if at capacity
        if len(self._cache) >= self._max_size:
            oldest_key = min(self._cache, key=lambda k: self._cache[k][1])
            del self._cache[oldest_key]

        key = self._make_key(user_id, self._hash_message(message), operation, context_key)
        self._cache[key] = (value, time.time())


# -----------------------------------------------------------------------------
# Reference Detection Patterns (Fast regex pre-check)
# -----------------------------------------------------------------------------

# Explicit reference patterns - high confidence
EXPLICIT_PATTERNS = [
    r"\bremember\s+(?:when|that|what|how)\b",
    r"\bremember\s+(?:the|our|that|my)\s+\w+",  # "remember the project", "remember our discussion"
    r"\bremember\s+[A-Z][a-zA-Z]+",  # "remember ImageAI", "remember ChatMaster" (capitalized words)
    r"\bdo\s+you\s+remember\b",  # "do you remember X?"
    r"\bcan\s+you\s+recall\b",  # "can you recall..."
    r"\brecall\s+(?:the|our|that|when|what)\b",  # "recall the discussion"
    r"\byou\s+(?:said|told|mentioned|asked)\b",
    r"\bwe\s+(?:talked|discussed|mentioned|spoke)\s+about\b",
    r"\bwhat\s+(?:did\s+)?(?:i|we|you)\s+(?:say|tell|discuss)\b",
    r"\bearlier\s+(?:i|we|you)\b",
    r"\blast\s+time\b",
    r"\bpreviously\b",
    r"\bbefore\s+(?:i|we|you)\b",
    r"\blike\s+i\s+(?:said|mentioned|told)\b",
]

# Implicit reference patterns - medium confidence
IMPLICIT_PATTERNS = [
    r"\bthat\s+(?:thing|idea|project|code|feature|bug|issue)\b",
    r"\bthe\s+(?:same|other)\s+(?:one|thing|issue|problem)\b",
    r"\blike\s+before\b",
    r"\b(?:again|still|yet)\b.*\?",  # Questions with continuity
    r"\bwhat\s+(?:about|happened\s+(?:to|with))\b",
    r"\bdid\s+(?:we|you|i)\s+(?:ever|already)\b",
]

# Topic continuation patterns - lower confidence
TOPIC_PATTERNS = [
    r"\banyway(?:s)?\b",
    r"\bso\s+(?:about|regarding)\b",
    r"\bback\s+to\b",
    r"\bgoing\s+back\b",
]


@dataclass
class ReferenceDetection:
    """Result of reference detection."""
    has_reference: bool
    confidence: float
    reference_type: str  # 'explicit', 'implicit', 'topic', 'none'


# -----------------------------------------------------------------------------
# Main Class
# -----------------------------------------------------------------------------

class ContextIntelligence:
    """Mini-LLM powered memory retrieval for human-like context."""

    def __init__(
        self,
        storage,  # Storage instance
        settings: LLMSettings,
        mini_model: Optional[str] = None,
        cache_ttl_seconds: int = 300,
    ):
        self.storage = storage
        self.settings = settings
        self.mini_model = mini_model or resolve("openai", "gpt-mini")
        self._cache = QueryCache(max_size=500, ttl_seconds=cache_ttl_seconds)

        # Initialize litellm
        try:
            import litellm  # type: ignore
            self._litellm = litellm
            self._litellm.drop_params = True
            self._litellm.suppress_debug_info = True
        except Exception as e:
            log.error("litellm not installed: %s", e)
            self._litellm = None

        # Set API keys from settings
        import os
        if settings.openai_api_key and not os.environ.get("OPENAI_API_KEY"):
            os.environ["OPENAI_API_KEY"] = settings.openai_api_key
        if settings.anthropic_api_key and not os.environ.get("ANTHROPIC_API_KEY"):
            os.environ["ANTHROPIC_API_KEY"] = settings.anthropic_api_key
        if settings.gemini_api_key and not os.environ.get("GEMINI_API_KEY"):
            os.environ["GEMINI_API_KEY"] = settings.gemini_api_key

    async def build_smart_context(
        self,
        user_id: int,
        user_message: str,
        channel_id: int,
        scope_id: int,
        recent_history: Optional[List[Dict[str, str]]] = None,
        max_chars: int = 1500,
        discord_search_callback: Optional[Any] = None,
        allowed_channel_ids: Optional[List[int]] = None,
        conversation_id: str | None = None,
        allow_broad_public_search: bool = False,
    ) -> Optional[str]:
        """
        Main entry point - builds intelligent context for LLM.

        Search strategy: DB first, then Discord channel history as fallback.

        Args:
            user_id: Discord user ID
            user_message: Current message from user
            channel_id: Current channel ID
            scope_id: Guild ID (or 0 for DMs)
            recent_history: Optional recent conversation history
            max_chars: Maximum characters for context output
            allowed_channel_ids: If set, restrict semantic search to these channels
            conversation_id: Unique ID for isolated conversation track

        Returns:
            Formatted context string or None if no relevant context found
        """
        if not user_message or not user_message.strip():
            return None

        log.info("Context Intelligence: processing message from user %d (len=%d) conv=%s", user_id, len(user_message), conversation_id)

        context_key = self._retrieval_context_key(
            scope_id=scope_id,
            channel_id=channel_id,
            conversation_id=conversation_id,
            allowed_channel_ids=allowed_channel_ids,
            allow_broad_public_search=allow_broad_public_search,
        )

        # Step 1: Detect if user is referencing past conversations
        recent_context = self._format_recent_history(recent_history) if recent_history else ""
        detection = await self._detect_past_references(
            user_message, recent_context, user_id, context_key
        )
        log.info("Context Intelligence: detection result=%s, confidence=%.2f, type=%s",
                 detection.has_reference, detection.confidence, detection.reference_type)

        # If no reference detected and low confidence, skip expensive retrieval
        if not detection.has_reference and detection.confidence < 0.3:
            log.debug("No past reference detected (confidence: %.2f)", detection.confidence)
            return None

        # Step 2: Generate search queries
        queries = await self._generate_search_queries(
            user_message, detection.reference_type, user_id, context_key
        )
        log.info("Context Intelligence: generated %d search queries: %s", len(queries), queries[:3] if queries else [])

        if not queries:
            log.info("Context Intelligence: no search queries generated, skipping FTS")
            return None

        # Step 3: Search for candidates - DB first, then Discord fallback
        # Pass channel_id and conversation_id to enable channel/track-first search strategy
        candidates = await self._search_for_candidates(
            user_id,
            queries,
            scope_id,
            channel_id=channel_id,
            conversation_id=conversation_id,
            limit=20,
            allowed_channel_ids=allowed_channel_ids,
            allow_broad_public_search=allow_broad_public_search,
        )
        log.info("Context Intelligence: DB search returned %d candidates for user %d, scope %d, channel %d",
                 len(candidates), user_id, scope_id, channel_id)

        # Step 3b: Discord channel history fallback if DB has no results
        if not candidates and discord_search_callback:
            log.info("Context Intelligence: No DB results, trying Discord channel history fallback")
            try:
                discord_results = await discord_search_callback(queries)
                if discord_results:
                    # Convert Discord results to candidate format
                    for result in discord_results[:20]:
                        candidates.append({
                            "id": result.get("message_id", 0),
                            "type": "discord",
                            "content": result.get("content", ""),
                            "created_at": result.get("timestamp", ""),
                            "role": "user",  # Discord messages are from users
                            "score": result.get("score", 0),
                            "author": result.get("author_name", ""),
                        })
                    log.info("Context Intelligence: Discord fallback returned %d results", len(candidates))
            except Exception as e:
                log.warning("Discord search fallback failed: %s", e)

        if not candidates:
            log.info("Context Intelligence: no candidates found in DB or Discord")
            return None

        # Step 4: Filter relevant context using mini-LLM
        relevant = await self._filter_relevant_context(
            user_message, candidates, max_results=5, user_id=user_id,
            context_key=context_key,
        )

        if not relevant:
            log.debug("No relevant context after filtering")
            return None

        # Step 5: Format context subtly
        context = self._format_context_subtly(relevant, max_chars)

        log.info(
            "Context intelligence: detected=%s, queries=%d, candidates=%d, relevant=%d",
            detection.reference_type, len(queries), len(candidates), len(relevant)
        )

        return context

    @staticmethod
    def _retrieval_context_key(
        scope_id: int,
        channel_id: Optional[int],
        conversation_id: Optional[str],
        allowed_channel_ids: Optional[List[int]],
        allow_broad_public_search: bool,
    ) -> str:
        """Build a cache-key component binding results to the retrieval context.

        Includes guild scope, channel, conversation instance, and retrieval
        policy so cached results never leak across those boundaries.
        """
        allowed = ",".join(str(c) for c in sorted(allowed_channel_ids)) if allowed_channel_ids else ""
        raw = (
            f"{scope_id}:{channel_id or 0}:{conversation_id or ''}"
            f":{allowed}:{int(allow_broad_public_search)}"
        )
        return hashlib.md5(raw.encode()).hexdigest()[:16]

    def _format_recent_history(self, history: List[Dict[str, str]]) -> str:
        """Format recent history for context."""
        if not history:
            return "None"

        lines = []
        for msg in history[-4:]:  # Last 4 messages
            role = msg.get("role", "user")
            content = msg.get("content", "")[:200]
            lines.append(f"{role}: {content}")
        return "\n".join(lines)

    async def _detect_past_references(
        self,
        message: str,
        recent_context: str,
        user_id: int,
        context_key: str = "",
    ) -> ReferenceDetection:
        """
        Detect if user is referencing past conversations.

        Uses fast regex first, then mini-LLM for ambiguous cases.
        """
        message_lower = message.lower()

        # Fast path: Check explicit patterns
        for pattern in EXPLICIT_PATTERNS:
            if re.search(pattern, message_lower):
                return ReferenceDetection(
                    has_reference=True,
                    confidence=0.9,
                    reference_type="explicit"
                )

        # Check implicit patterns
        for pattern in IMPLICIT_PATTERNS:
            if re.search(pattern, message_lower):
                return ReferenceDetection(
                    has_reference=True,
                    confidence=0.7,
                    reference_type="implicit"
                )

        # Check topic patterns
        for pattern in TOPIC_PATTERNS:
            if re.search(pattern, message_lower):
                return ReferenceDetection(
                    has_reference=True,
                    confidence=0.5,
                    reference_type="topic"
                )

        # If no regex match but message seems like it could reference past,
        # use mini-LLM for deeper analysis
        if self._litellm and self._might_need_context(message):
            # Check cache first
            cached = self._cache.get(user_id, message, "detect", context_key)
            if cached:
                return cached

            try:
                result = await self._call_mini_llm(
                    REFERENCE_DETECTION_PROMPT.format(
                        message=message[:500],
                        recent_context=recent_context[:500]
                    ),
                    max_tokens=100,
                )

                # Parse JSON response
                detection = self._parse_detection_response(result)
                self._cache.set(user_id, message, "detect", detection, context_key)
                return detection

            except Exception as e:
                log.warning("Mini-LLM detection failed: %s", e)

        # Default: no reference
        return ReferenceDetection(
            has_reference=False,
            confidence=0.1,
            reference_type="none"
        )

    def _might_need_context(self, message: str) -> bool:
        """Quick heuristic to check if message might benefit from context lookup."""
        # Questions often need context
        if "?" in message:
            return True
        # Short messages with pronouns might be follow-ups
        if len(message.split()) < 10:
            pronouns = ["it", "that", "this", "they", "them", "those"]
            if any(p in message.lower().split() for p in pronouns):
                return True
        return False

    def _parse_detection_response(self, response: str) -> ReferenceDetection:
        """Parse JSON response from detection mini-LLM call."""
        try:
            # Clean up response - sometimes mini-LLM adds markdown
            clean = response.strip()
            if clean.startswith("```"):
                clean = clean.split("```")[1]
                if clean.startswith("json"):
                    clean = clean[4:]
            clean = clean.strip()

            data = json.loads(clean)
            return ReferenceDetection(
                has_reference=bool(data.get("references_past", False)),
                confidence=float(data.get("confidence", 0.5)),
                reference_type=str(data.get("type", "none"))
            )
        except Exception:
            return ReferenceDetection(
                has_reference=False,
                confidence=0.3,
                reference_type="none"
            )

    async def _generate_search_queries(
        self,
        message: str,
        reference_type: str,
        user_id: int,
        context_key: str = "",
    ) -> List[str]:
        """Generate semantic search queries from user message.

        HYBRID APPROACH: Always combines keyword-based queries with LLM queries
        to ensure user's actual words are searched, not just LLM interpretations.
        """
        # Check cache
        cached = self._cache.get(user_id, message, "queries", context_key)
        if cached:
            return cached

        # ALWAYS extract keyword-based queries first - these are grounded in actual message
        keyword_queries = self._extract_keyword_queries(message)

        # If no mini-LLM, use keyword queries only
        if not self._litellm:
            self._cache.set(user_id, message, "queries", keyword_queries, context_key)
            return keyword_queries

        # Try to get LLM-enhanced queries
        llm_queries = []
        try:
            result = await self._call_mini_llm(
                QUERY_GENERATION_PROMPT.format(
                    message=message[:500],
                    reference_type=reference_type
                ),
                max_tokens=150,
            )
            llm_queries = self._parse_queries_response(result)
        except Exception as e:
            log.warning("Mini-LLM query generation failed: %s", e)

        # HYBRID: Combine keyword queries (priority) with LLM queries
        # Keyword queries go first because they're grounded in actual user words
        combined = keyword_queries + [q for q in llm_queries if q not in keyword_queries]

        # Deduplicate while preserving order
        seen = set()
        unique_queries = []
        for q in combined:
            q_lower = q.lower().strip()
            if q_lower and q_lower not in seen:
                seen.add(q_lower)
                unique_queries.append(q)

        # Limit to 5 queries max
        final_queries = unique_queries[:5]
        self._cache.set(user_id, message, "queries", final_queries, context_key)
        return final_queries

    def _extract_keyword_queries(self, message: str) -> List[str]:
        """Extract keyword-based queries from user's actual message.

        Prioritizes:
        1. Proper nouns (capitalized words like ImageAI, ChatMaster)
        2. Technical terms and domain-specific words
        3. Significant word phrases from the message
        """
        queries = []

        # Extended stopwords
        stopwords = {
            "i", "me", "my", "we", "you", "your", "the", "a", "an", "is", "are",
            "was", "were", "be", "been", "being", "have", "has", "had", "do", "does",
            "did", "will", "would", "could", "should", "can", "may", "might",
            "what", "when", "where", "how", "why", "which", "that", "this", "it",
            "to", "of", "in", "for", "on", "with", "at", "by", "from", "into",
            "and", "or", "but", "if", "then", "so", "just", "also", "about",
            "like", "know", "want", "think", "see", "get", "got", "make", "made",
            "tell", "told", "said", "say", "ask", "asked", "talk", "talked",
            "remember", "recall", "earlier", "before", "previously", "ago",
            "something", "anything", "thing", "things", "stuff", "way", "time",
            "hey", "hello", "hi", "thanks", "thank", "please", "okay", "yes", "no"
        }

        # 1. Extract proper nouns (capitalized words that aren't at start of sentence)
        # These are often project names, technical terms, etc.
        proper_nouns = []
        words = message.split()
        for i, word in enumerate(words):
            # Clean punctuation
            clean_word = re.sub(r'[^\w]', '', word)
            if not clean_word:
                continue

            # Check if it's capitalized (but not first word or after punctuation)
            if len(clean_word) >= 2 and clean_word[0].isupper():
                # Skip if it's the first word or follows sentence-ending punctuation
                if i > 0:
                    prev = words[i-1] if i > 0 else ""
                    if not prev.endswith(('.', '!', '?', ':')):
                        proper_nouns.append(clean_word)
                # Also include if it's a CamelCase or has unusual capitalization
                if re.search(r'[a-z][A-Z]', clean_word) or clean_word.isupper():
                    proper_nouns.append(clean_word)

        # Add proper nouns as queries (highest priority)
        for noun in proper_nouns[:2]:
            if noun.lower() not in stopwords:
                queries.append(noun)

        # 2. Extract significant words from the message
        all_words = re.findall(r'\b[a-zA-Z]{3,}\b', message.lower())
        significant = [w for w in all_words if w not in stopwords]

        # 3. Build phrase queries from significant words
        if significant:
            # First query: up to 4 significant words together
            phrase1 = " ".join(significant[:4])
            if phrase1 and phrase1 not in [q.lower() for q in queries]:
                queries.append(phrase1)

            # Second query: individual important words (for broader matching)
            if len(significant) > 2:
                # Pick the 2-3 most unique/important words
                word_query = " ".join(significant[:3])
                if word_query not in [q.lower() for q in queries]:
                    queries.append(word_query)

        # 4. Extract quoted phrases (user explicitly marked as important)
        quoted = re.findall(r'"([^"]+)"', message)
        for q in quoted[:1]:  # Max 1 quoted phrase
            if q.strip() and q.strip().lower() not in [x.lower() for x in queries]:
                queries.append(q.strip())

        return queries[:4]  # Return max 4 keyword queries

    def _extract_simple_queries(self, message: str) -> List[str]:
        """Legacy fallback - redirects to improved keyword extraction."""
        return self._extract_keyword_queries(message)

    def _parse_queries_response(self, response: str) -> List[str]:
        """Parse JSON array response from query generation."""
        try:
            clean = response.strip()
            if clean.startswith("```"):
                clean = clean.split("```")[1]
                if clean.startswith("json"):
                    clean = clean[4:]
            clean = clean.strip()

            queries = json.loads(clean)
            if isinstance(queries, list):
                return [str(q) for q in queries[:3]]
        except Exception:
            pass
        return []

    async def _search_for_candidates(
        self,
        user_id: int,
        queries: List[str],
        scope_id: int,
        channel_id: int | None = None,
        conversation_id: str | None = None,
        limit: int = 20,
        allowed_channel_ids: Optional[List[int]] = None,
        allow_broad_public_search: bool = False,
    ) -> List[Dict]:
        """Search for candidate messages using hybrid or FTS-only strategy.

        When an embedding service is available on the storage instance,
        uses hybrid search (FTS5 + semantic). Otherwise falls back to FTS-only.
        When channel_id/conversation_id is provided, searches
        current channel/track first, then widens to scope-level if needed.

        Args:
            allowed_channel_ids: If set, restrict semantic search to these channels
            conversation_id: Unique ID for isolated conversation track
        """
        candidates = []
        seen_ids = set()

        # Check if hybrid search is available
        embedding_svc = getattr(self.storage, '_embedding_service', None)
        use_hybrid = (
            embedding_svc is not None
            and hasattr(embedding_svc, 'hybrid_search')
            and (allow_broad_public_search or conversation_id is None)
        )

        for query in queries:
            try:
                if use_hybrid:
                    log.info("Context Intelligence: hybrid search query='%s' user=%d scope=%d channel=%s conv=%s",
                             query[:50], user_id, scope_id, channel_id, conversation_id)
                    results = await embedding_svc.hybrid_search(
                        query=query,
                        user_id=user_id,
                        scope_id=scope_id,
                        channel_id=channel_id,
                        limit=limit,
                        allowed_channel_ids=allowed_channel_ids,
                        # Note: hybrid search might need update to support conversation_id filter
                    )
                    log.info("Context Intelligence: hybrid search returned %d results", len(results))
                    for r in results:
                        if r.message_id not in seen_ids:
                            seen_ids.add(r.message_id)
                            candidates.append({
                                "id": r.message_id,
                                "type": "message",
                                "content": r.content,
                                "created_at": r.created_at,
                                "role": r.role,
                                "score": r.score,
                            })
                else:
                    # FTS-only fallback
                    log.info("Context Intelligence: searching FTS with query='%s' user=%d scope=%d channel=%s conv=%s",
                             query[:50], user_id, scope_id, channel_id, conversation_id)
                    messages = await self.storage.search_messages_fts(
                        user_id=user_id,
                        query=query,
                        scope_id=scope_id,
                        channel_id=channel_id,
                        limit=limit,
                        conversation_id=None if allow_broad_public_search else conversation_id,
                        allow_cross_scope=allow_broad_public_search,
                    )
                    log.info("Context Intelligence: FTS query returned %d results", len(messages) if messages else 0)
                    for msg_id, created_at, role, content, score in messages:
                        if msg_id not in seen_ids:
                            seen_ids.add(msg_id)
                            candidates.append({
                                "id": msg_id,
                                "type": "message",
                                "content": content,
                                "created_at": created_at,
                                "role": role,
                                "score": score,
                            })
            except Exception as e:
                log.warning("Search failed for query '%s': %s", query[:30], e, exc_info=True)

            # Note: Memory search removed - system now only stores user preferences,
            # not conversation memories. Preferences are injected separately via
            # PreferenceManager.get_context()

        # Sort: for hybrid results higher score is better; for FTS lower is better
        if use_hybrid:
            candidates.sort(key=lambda x: x.get("score", 0), reverse=True)
        else:
            candidates.sort(key=lambda x: x.get("score", 0))

        return candidates[:limit]

    @staticmethod
    def _candidate_identity(candidate: Dict) -> str:
        """Stable identity for a candidate within a retrieval result set."""
        return f"{candidate.get('type', '')}:{candidate.get('id', '')}"

    async def _filter_relevant_context(
        self,
        message: str,
        candidates: List[Dict],
        max_results: int = 5,
        user_id: int = 0,
        context_key: str = "",
    ) -> List[Dict]:
        """Use mini-LLM to filter and select most relevant context.

        Caches only the classification output (selected candidate identities
        and summaries), never the retrieved content itself; results are
        rebuilt from the current candidate set on a cache hit.
        """
        if not candidates:
            return []

        # If only a few candidates, return all
        if len(candidates) <= max_results:
            return candidates

        # Bind the cache entry to the exact candidate set and retrieval context
        identities = [self._candidate_identity(c) for c in candidates]
        candidates_hash = hashlib.md5("|".join(identities).encode()).hexdigest()[:16]
        filter_context_key = f"{context_key}:{candidates_hash}"

        # Check cache
        cached = self._cache.get(user_id, message, "filter", filter_context_key)
        if cached:
            by_identity = {self._candidate_identity(c): c for c in candidates}
            rebuilt: List[Dict] = []
            for identity, summary in cached:
                source = by_identity.get(identity)
                if source is None:
                    rebuilt = []
                    break
                item = source.copy()
                if summary is not None:
                    item["summary"] = summary
                rebuilt.append(item)
            if rebuilt:
                return rebuilt

        if not self._litellm:
            # Without LLM, return top by score
            return candidates[:max_results]

        # Format candidates for LLM
        formatted = []
        for i, c in enumerate(candidates[:15], 1):  # Max 15 candidates to LLM
            age = self._format_age(c.get("created_at", ""))
            content = c.get("content", "")[:150]
            formatted.append(f"{i}. [{c['type']}] {content} (age: {age})")

        candidates_text = "\n".join(formatted)

        try:
            result = await self._call_mini_llm(
                RELEVANCE_FILTER_PROMPT.format(
                    message=message[:500],
                    candidates=candidates_text,
                    max_count=max_results
                ),
                max_tokens=300,
            )

            selected = self._parse_filter_response(result, candidates)
            selection = [
                (self._candidate_identity(c), c.get("summary")) for c in selected
            ]
            self._cache.set(user_id, message, "filter", selection, filter_context_key)
            return selected

        except Exception as e:
            log.warning("Mini-LLM filtering failed: %s", e)
            return candidates[:max_results]

    def _format_age(self, timestamp: str) -> str:
        """Format timestamp as human-readable age."""
        if not timestamp:
            return "unknown"
        try:
            from datetime import datetime
            from app.time_utils import utcnow

            # Parse ISO timestamp
            dt = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
            now = utcnow()
            delta = now - dt

            if delta.days == 0:
                hours = delta.seconds // 3600
                if hours == 0:
                    return "just now"
                return f"{hours}h ago"
            elif delta.days == 1:
                return "yesterday"
            elif delta.days < 7:
                return f"{delta.days} days ago"
            else:
                return f"{delta.days // 7} weeks ago"
        except Exception:
            return "unknown"

    def _parse_filter_response(
        self,
        response: str,
        candidates: List[Dict]
    ) -> List[Dict]:
        """Parse JSON response from relevance filtering."""
        try:
            clean = response.strip()
            if clean.startswith("```"):
                clean = clean.split("```")[1]
                if clean.startswith("json"):
                    clean = clean[4:]
            clean = clean.strip()

            data = json.loads(clean)
            selected_ids = data.get("selected_ids", [])
            summaries = data.get("summaries", {})

            result = []
            for idx in selected_ids:
                # idx is 1-based from prompt
                candidate_idx = int(idx) - 1
                if 0 <= candidate_idx < len(candidates):
                    candidate = candidates[candidate_idx].copy()
                    # Add summary if provided
                    if str(idx) in summaries:
                        candidate["summary"] = summaries[str(idx)]
                    result.append(candidate)

            return result if result else candidates[:5]

        except Exception:
            return candidates[:5]

    def _format_context_subtly(
        self,
        items: List[Dict],
        max_chars: int = 1500
    ) -> str:
        """
        Format context for subtle use by main LLM.

        Instead of explicit quotes, format as background knowledge that
        the LLM can naturally weave into responses.
        """
        if not items:
            return ""

        lines = ["Background context from past conversations:"]

        total_chars = len(lines[0])
        for item in items:
            # Use summary if available, otherwise truncate content
            if "summary" in item:
                line = f"- {item['summary']}"
            else:
                content = item.get("content", "")[:200]
                item_type = item.get("type", "context")
                if item_type == "memory":
                    line = f"- User fact: {content}"
                else:
                    role = item.get("role", "user")
                    line = f"- Previous {role}: {content}"

            if total_chars + len(line) + 1 > max_chars - 100:  # Leave room for instruction
                break

            lines.append(line)
            total_chars += len(line) + 1

        # Add instruction for subtle use
        lines.append("")
        lines.append(
            "Use this context naturally in your response. "
            "Do NOT explicitly say 'you mentioned earlier' or 'as we discussed'."
        )

        return "\n".join(lines)

    async def _call_mini_llm(self, prompt: str, max_tokens: int = 100) -> str:
        """Call the mini-LLM for classification/generation tasks."""
        if not self._litellm:
            raise RuntimeError("litellm not available")

        messages = [
            {"role": "user", "content": prompt}
        ]

        kwargs = {
            "model": self.mini_model,
            "messages": messages,
            "timeout": 10,  # Short timeout for mini calls
            "max_tokens": max_tokens,
            "temperature": 0.1,  # Low temperature for consistent results
        }

        log_interactions.debug("CONTEXT_INTEL mini_model=%s prompt_len=%d", self.mini_model, len(prompt))

        resp = await self._litellm.acompletion(**kwargs)
        content = resp["choices"][0]["message"]["content"].strip()

        log_interactions.debug("CONTEXT_INTEL response_len=%d", len(content))

        return content
