"""
Retrieval Service - Unified ranked retrieval for ChatMaster.

Replaces the existing ContextIntelligence, ChannelSearchManager, and direct
FTS calls with a single cascading search path:

  Layer 1: Current thread (message_index scoped to thread_id)
  Layer 2: Current channel (message_index scoped to channel_id)
  Layer 3: Guild-wide index (FTS5 across all of guild_id)
  Layer 4: Semantic search (placeholder for future embedding-based search)
  Layer 5: Discord live fallback (channel.history keyword matching)

Each layer is tried in order; the cascade stops as soon as min_results
are accumulated.  Final results are capped at max_results and sorted by
relevance_score descending.
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional

import discord

from app.time_utils import utcnow, now_iso

log = logging.getLogger("retrieval_service")


# ---------------------------------------------------------------------------
# Enums
# ---------------------------------------------------------------------------

class RetrievalIntent(Enum):
    FIND_MESSAGE = "find_message"
    SUMMARIZE_THREAD = "summarize_thread"
    WHAT_WAS_DECIDED = "what_decided"
    HAS_THIS_HAPPENED = "happened_before"
    WHO_SAID = "who_said"
    FIND_WORKAROUND = "find_workaround"
    RECENT_DISCUSSION = "recent_discussion"
    RELATED_REPORTS = "related_reports"
    GENERAL = "general"


# ---------------------------------------------------------------------------
# Dataclasses
# ---------------------------------------------------------------------------

@dataclass
class SearchResult:
    source_type: str          # thread, channel, index, semantic, discord_live
    channel_name: str
    thread_name: str | None
    author: str
    timestamp: str
    content: str
    jump_url: str | None
    relevance_score: float


@dataclass
class RetrievalContext:
    guild_id: str
    channel_id: str
    thread_id: str | None
    user_id: str
    discord_channel: Any = None  # discord.TextChannel for live fallback


@dataclass
class ThreadSummary:
    thread_id: str
    problem: str
    current_understanding: str
    attempted_fixes: str
    next_step: str
    resolution: str | None


# ---------------------------------------------------------------------------
# Prompt templates
# ---------------------------------------------------------------------------

_CLASSIFY_INTENT_SYSTEM = (
    "You classify search queries into retrieval intents. "
    'Respond with JSON: {"intent": "..."}\n'
    "Intents: find_message, summarize_thread, what_decided, happened_before, "
    "who_said, find_workaround, recent_discussion, related_reports, general"
)

_SUMMARIZE_THREAD_SYSTEM = (
    "Summarize this support thread. Respond with JSON:\n"
    '{"problem": "...", "current_understanding": "...", '
    '"attempted_fixes": "...", "next_step": "...", "resolution": "...or null"}'
)


# ---------------------------------------------------------------------------
# Service
# ---------------------------------------------------------------------------

class RetrievalService:
    """Unified ranked retrieval across multiple sources."""

    def __init__(
        self,
        storage: Any,
        retrieval_model: str = "gpt-5.4-mini",
        min_results: int = 3,
        max_results: int = 10,
        semantic_enabled: bool = False,
        discord_fallback_enabled: bool = True,
        discord_fallback_limit: int = 200,
    ) -> None:
        self.storage = storage
        self.retrieval_model = retrieval_model
        self.min_results = min_results
        self.max_results = max_results
        self.semantic_enabled = semantic_enabled
        self.discord_fallback_enabled = discord_fallback_enabled
        self.discord_fallback_limit = discord_fallback_limit

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def retrieve(
        self, query: str, context: RetrievalContext,
    ) -> list[SearchResult]:
        """Cascading ranked retrieval.

        Walks layers 1-5 until *min_results* are accumulated, then
        returns at most *max_results* sorted by relevance descending.
        """
        results: list[SearchResult] = []

        # Layer 1 - current thread
        if context.thread_id:
            results.extend(
                await self._search_index(
                    query, context.guild_id,
                    channel_id=None, thread_id=context.thread_id,
                    source_type="thread",
                )
            )
            if len(results) >= self.min_results:
                return self._finalise(results)

        # Layer 2 - current channel
        results.extend(
            await self._search_index(
                query, context.guild_id,
                channel_id=context.channel_id, thread_id=None,
                source_type="channel",
            )
        )
        if len(results) >= self.min_results:
            return self._finalise(results)

        # Layer 3 - guild-wide FTS
        results.extend(
            await self._search_index(
                query, context.guild_id,
                channel_id=None, thread_id=None,
                source_type="index",
            )
        )
        if len(results) >= self.min_results:
            return self._finalise(results)

        # Layer 4 - semantic (placeholder)
        if self.semantic_enabled:
            log.info("semantic search not yet implemented")

        # Layer 5 - Discord live fallback
        if self.discord_fallback_enabled and context.discord_channel is not None:
            live = await self._search_discord_live(
                query, context.discord_channel, self.discord_fallback_limit,
            )
            results.extend(live)

        return self._finalise(results)

    async def classify_intent(self, query: str) -> RetrievalIntent:
        """Classify a user query into a RetrievalIntent via a short LLM call."""
        try:
            import litellm  # type: ignore

            resp = await litellm.acompletion(
                model=self.retrieval_model,
                messages=[
                    {"role": "system", "content": _CLASSIFY_INTENT_SYSTEM},
                    {"role": "user", "content": query},
                ],
                max_tokens=60,
                temperature=0.0,
            )
            raw = resp.choices[0].message.content.strip()
            data = json.loads(raw)
            intent_value = data.get("intent", "general")
            return RetrievalIntent(intent_value)
        except Exception:
            log.exception("classify_intent failed, falling back to GENERAL")
            return RetrievalIntent.GENERAL

    async def summarize_thread(self, thread_id: str) -> ThreadSummary:
        """Fetch all indexed messages for *thread_id*, ask the LLM to
        summarize, persist via storage, and return a ThreadSummary.
        """
        # Gather messages
        messages_text = await self._fetch_thread_messages(thread_id)

        # LLM summarisation
        summary_data = await self._llm_summarize(messages_text)

        problem = summary_data.get("problem", "")
        current_understanding = summary_data.get("current_understanding", "")
        attempted_fixes = summary_data.get("attempted_fixes", "")
        next_step = summary_data.get("next_step", "")
        resolution = summary_data.get("resolution")

        # Persist
        try:
            await self.storage.store_thread_summary(
                thread_id=thread_id,
                summary_type="rolling",
                problem=problem,
                current_understanding=current_understanding,
                attempted_fixes=attempted_fixes,
                next_step=next_step,
                resolution=resolution,
            )
        except Exception:
            log.exception("Failed to store thread summary for %s", thread_id)

        return ThreadSummary(
            thread_id=thread_id,
            problem=problem,
            current_understanding=current_understanding,
            attempted_fixes=attempted_fixes,
            next_step=next_step,
            resolution=resolution,
        )

    async def index_message(self, message: Any) -> None:
        """Extract fields from a discord.Message and persist to message_index."""
        try:
            guild_id = str(message.guild.id) if message.guild else "0"
            channel_id = str(message.channel.id)
            thread_id = (
                str(message.channel.id)
                if isinstance(message.channel, discord.Thread)
                else None
            )
            attachment_metadata: str | None = None
            if message.attachments:
                attachment_metadata = json.dumps(
                    [
                        {
                            "filename": a.filename,
                            "size": a.size,
                            "url": a.url,
                        }
                        for a in message.attachments
                    ]
                )

            await self.storage.index_message(
                discord_message_id=str(message.id),
                guild_id=guild_id,
                channel_id=channel_id,
                thread_id=thread_id,
                author_id=str(message.author.id),
                content=message.content,
                timestamp=message.created_at.isoformat(),
                jump_url=message.jump_url,
                attachment_metadata=attachment_metadata,
                tags=None,
            )
        except Exception:
            log.exception(
                "Failed to index message %s", getattr(message, "id", "?"),
            )

    def should_index(
        self,
        message: Any,
        index_support: bool = True,
        index_all: bool = False,
        support_channels: set | None = None,
        support_categories: set | None = None,
    ) -> bool:
        """Decide whether a discord.Message should be indexed.

        Args:
            message: A discord.Message instance.
            index_support: If True, index messages from support channels.
            index_all: If True, index every non-bot message.
            support_channels: Set of channel ID strings considered support channels.
            support_categories: Set of category ID strings considered support categories.

        Returns:
            True if the message should be indexed.
        """
        if message.author.bot:
            return False
        if index_all:
            return True
        if not index_support:
            return False

        support_channels = support_channels or set()
        support_categories = support_categories or set()
        channel = message.channel
        if str(channel.id) in support_channels:
            return True
        category_id = getattr(channel, "category_id", None)
        if category_id is not None and str(category_id) in support_categories:
            return True

        if isinstance(channel, discord.Thread):
            parent = getattr(channel, "parent", None)
            if parent is not None:
                if str(getattr(parent, "id", "")) in support_channels:
                    return True
                parent_category_id = getattr(parent, "category_id", None)
                if parent_category_id is not None and str(parent_category_id) in support_categories:
                    return True
        return False

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _finalise(self, results: list[SearchResult]) -> list[SearchResult]:
        """De-duplicate, sort by relevance, and cap at max_results."""
        seen: set[str] = set()
        unique: list[SearchResult] = []
        for r in results:
            key = f"{r.source_type}:{r.author}:{r.timestamp}:{r.content[:80]}"
            if key not in seen:
                seen.add(key)
                unique.append(r)
        unique.sort(key=lambda r: -r.relevance_score)
        return unique[: self.max_results]

    async def _search_index(
        self,
        query: str,
        guild_id: str,
        channel_id: str | None,
        thread_id: str | None,
        source_type: str,
    ) -> list[SearchResult]:
        """Search the message_index via storage and convert rows to
        SearchResult instances.
        """
        try:
            rows = await self.storage.search_message_index(
                query=query,
                guild_id=guild_id,
                channel_id=channel_id,
                thread_id=thread_id,
                limit=self.max_results,
            )
        except Exception:
            log.exception(
                "search_message_index failed (source=%s, guild=%s)",
                source_type, guild_id,
            )
            return []

        results: list[SearchResult] = []
        for idx, row in enumerate(rows):
            # FTS5 rank is negative (lower = better); convert to 0-1 score.
            # We don't receive the raw rank from storage, so approximate
            # relevance from position.
            score = 1.0 - (idx / max(len(rows), 1))
            results.append(
                SearchResult(
                    source_type=source_type,
                    channel_name=row.get("channel_id", "unknown"),
                    thread_name=row.get("thread_id"),
                    author=row.get("author_id", "unknown"),
                    timestamp=row.get("timestamp", ""),
                    content=row.get("content", "")[:500],
                    jump_url=row.get("jump_url"),
                    relevance_score=score,
                )
            )
        return results

    async def _search_discord_live(
        self,
        query: str,
        channel: Any,
        limit: int,
    ) -> list[SearchResult]:
        """Search live Discord channel history as fallback."""
        results: list[SearchResult] = []
        query_lower = query.lower()
        query_words = set(query_lower.split())

        try:
            async for msg in channel.history(limit=limit):
                if msg.author.bot:
                    continue
                content_lower = msg.content.lower()
                matches = sum(1 for w in query_words if w in content_lower)
                if matches > 0:
                    score = matches / len(query_words) if query_words else 0.0
                    results.append(
                        SearchResult(
                            source_type="discord_live",
                            channel_name=getattr(channel, "name", "unknown"),
                            thread_name=(
                                channel.name
                                if isinstance(channel, discord.Thread)
                                else None
                            ),
                            author=str(msg.author.display_name),
                            timestamp=msg.created_at.isoformat(),
                            content=msg.content[:500],
                            jump_url=msg.jump_url,
                            relevance_score=score,
                        )
                    )
        except Exception:
            log.exception("Discord live search failed for channel %s", getattr(channel, "id", "?"))

        results.sort(key=lambda r: -r.relevance_score)
        return results

    async def _fetch_thread_messages(self, thread_id: str) -> str:
        """Return a formatted text block of all indexed messages for a thread."""
        try:
            rows = await self.storage.list_thread_messages(
                thread_id=thread_id,
                limit=200,
            )
        except Exception:
            log.exception("Failed to fetch messages for thread %s", thread_id)
            rows = []

        if not rows:
            return "(no messages found)"

        lines: list[str] = []
        for row in rows:
            author = row.get("author_id", "?")
            ts = row.get("timestamp", "")
            content = row.get("content", "")
            lines.append(f"[{ts}] {author}: {content}")
        return "\n".join(lines)

    async def _llm_summarize(self, messages_text: str) -> Dict[str, Any]:
        """Ask the retrieval model to produce a structured thread summary."""
        try:
            import litellm  # type: ignore

            resp = await litellm.acompletion(
                model=self.retrieval_model,
                messages=[
                    {"role": "system", "content": _SUMMARIZE_THREAD_SYSTEM},
                    {"role": "user", "content": messages_text},
                ],
                max_tokens=500,
                temperature=0.0,
            )
            raw = resp.choices[0].message.content.strip()
            return json.loads(raw)
        except Exception:
            log.exception("LLM thread summarization failed")
            return {
                "problem": "Unable to generate summary",
                "current_understanding": "",
                "attempted_fixes": "",
                "next_step": "",
                "resolution": None,
            }
