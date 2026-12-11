"""Cross-channel message search with configurable scope.

Provides both Discord live message history search and stored LLM conversation search.
"""
from __future__ import annotations

# DEPRECATED: Replaced by app/retrieval_service.py as of 2026-04-13
# This module is retained for reference during migration. Do not add new features here.
import logging as _dep_logging
_dep_logging.getLogger(__name__).warning(
    "channel_search.py is deprecated — use retrieval_service.py (RetrievalService)"
)
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional, List, TYPE_CHECKING

from app.time_utils import parse_stored_timestamp, to_discord_timestamp

if TYPE_CHECKING:
    import discord
    from app.storage import Storage

log = logging.getLogger("channel_search")

# Bot IDs allowed to interact with ChatMaster (mirrors discord_client.ALLOWED_BOT_IDS)
ALLOWED_BOT_IDS: set[int] = {
    1492196268208816378,  # Hermes
}


@dataclass
class SearchResult:
    """Represents a single search result."""
    message_id: int
    channel_id: int
    channel_name: str
    author_id: int
    author_name: str
    content: str
    timestamp: datetime
    jump_url: str
    score: float = 0.0
    source: str = 'discord'  # 'discord' or 'stored'


@dataclass
class SearchRequest:
    """Represents a search request."""
    query: str
    scope: str = 'current'  # 'current', 'all', or 'channels:#name1,#name2'
    from_user: Optional[int] = None
    max_results: int = 10
    include_bots: bool = False
    source: str = 'both'  # 'discord', 'stored', 'both'
    include_all: bool = False  # If True, return all results instead of top N


class ChannelSearchManager:
    """Manages cross-channel message search."""

    # Natural language search triggers
    SEARCH_TRIGGERS = [
        (r"\b(?:search\s+for|find\s+messages?\s+(?:about|containing|with))\s+(.+)", 1),
        (r"\bwho\s+said\s+(.+)", 1),
        (r"\blook\s+for\s+(.+?)(?:\s+in\s+|$)", 1),
        (r"^search:\s*(.+)", 1),  # Explicit trigger
        (r"@\w+\s+search\s+(?:for\s+)?(.+)", 1),  # @bot search query
    ]

    # Scope detection patterns
    SCOPE_PATTERNS = [
        (r"\bin\s+(?:all|every)\s+channels?\b", 'all'),
        (r"\beverywhere\b", 'all'),
        (r"\bin\s+(?:this|current|here)\s*(?:channel)?\b", 'current'),
        (r"\bhere\b", 'current'),
        (r"\bin\s+(#\w+(?:\s*,\s*#\w+)*)", 'named'),  # "in #general, #random"
    ]

    # Include all results pattern
    INCLUDE_ALL_PATTERNS = [
        r"\b(?:include|show|get)\s+all\b",
        r"\ball\s+results?\b",
        r"\bfull\s+(?:results?|list)\b",
    ]

    # Max messages to search per channel (Discord API)
    MAX_MESSAGES_PER_CHANNEL = 200
    # Max messages to search in current channel (higher limit for focused search)
    MAX_MESSAGES_CURRENT_CHANNEL = 1000
    # Max channels to search
    MAX_CHANNELS = 15
    # Default result limit
    DEFAULT_MAX_RESULTS = 10

    def __init__(self, storage: 'Storage'):
        """Initialize ChannelSearchManager.

        Args:
            storage: Storage instance for database operations
        """
        self.storage = storage
        log.info("ChannelSearchManager initialized")

    def detect_search_intent(self, message: str) -> Optional[SearchRequest]:
        """Detect if message is a search request and extract parameters.

        Args:
            message: User message to analyze

        Returns:
            SearchRequest if search intent detected, None otherwise
        """
        message_clean = message.strip()

        # Check for search triggers
        query = None
        for pattern, group_idx in self.SEARCH_TRIGGERS:
            match = re.search(pattern, message_clean, re.IGNORECASE)
            if match:
                query = match.group(group_idx).strip()
                break

        if not query:
            return None

        # Clean up the query - remove scope/modifier phrases
        query = self._clean_query(query)
        if not query or len(query) < 2:
            return None

        # Detect scope
        scope = 'current'  # Default
        for pattern, scope_type in self.SCOPE_PATTERNS:
            if re.search(pattern, message_clean, re.IGNORECASE):
                if scope_type == 'named':
                    # Extract channel names
                    match = re.search(pattern, message_clean, re.IGNORECASE)
                    if match:
                        channels = match.group(1)
                        scope = f"channels:{channels}"
                else:
                    scope = scope_type
                break

        # Check for include all
        include_all = any(
            re.search(p, message_clean, re.IGNORECASE)
            for p in self.INCLUDE_ALL_PATTERNS
        )

        log.debug("Detected search intent: query='%s', scope='%s', include_all=%s",
                  query, scope, include_all)

        return SearchRequest(
            query=query,
            scope=scope,
            include_all=include_all,
            max_results=self.DEFAULT_MAX_RESULTS if not include_all else 50
        )

    def _clean_query(self, query: str) -> str:
        """Clean up the search query by removing scope phrases."""
        # Remove scope phrases from the query
        for pattern, _ in self.SCOPE_PATTERNS:
            query = re.sub(pattern, '', query, flags=re.IGNORECASE)

        # Remove include all phrases
        for pattern in self.INCLUDE_ALL_PATTERNS:
            query = re.sub(pattern, '', query, flags=re.IGNORECASE)

        # Remove extra whitespace and punctuation
        query = re.sub(r'\s+', ' ', query).strip()
        query = re.sub(r'^[,\s]+|[,\s]+$', '', query)

        return query

    async def search_discord(
        self,
        guild: 'discord.Guild',
        user: 'discord.Member',
        request: SearchRequest,
        current_channel: 'discord.TextChannel',
        private_channel_ids: Optional[set] = None
    ) -> List[SearchResult]:
        """Search Discord message history (real-time).

        Args:
            guild: Discord guild to search in
            user: User making the request (for permission checks)
            request: SearchRequest with query and scope
            current_channel: The channel where search was initiated
            private_channel_ids: Set of private channel IDs to exclude (except current)

        Returns:
            List of SearchResult objects sorted by relevance
        """
        import discord

        results: List[SearchResult] = []
        query_lower = request.query.lower()
        query_words = set(query_lower.split())
        private_ids = private_channel_ids or set()

        # Determine channels to search
        channels_to_search: List[discord.TextChannel] = []

        if request.scope == 'current':
            channels_to_search = [current_channel]
        elif request.scope == 'all':
            # All text channels user has access to, excluding private channels
            # (but always include current channel even if private)
            # IMPORTANT: Always add current channel FIRST to ensure it's searched
            # even if MAX_CHANNELS is reached before iterating to it
            current_perms = current_channel.permissions_for(user)
            if current_perms.read_messages and current_perms.read_message_history:
                channels_to_search.append(current_channel)

            for channel in guild.text_channels:
                # Skip current channel (already added above)
                if channel.id == current_channel.id:
                    continue
                # Skip private channels (current channel is already included)
                if channel.id in private_ids:
                    continue
                perms = channel.permissions_for(user)
                if perms.read_messages and perms.read_message_history:
                    channels_to_search.append(channel)
                    if len(channels_to_search) >= self.MAX_CHANNELS:
                        break
        elif request.scope.startswith('channels:'):
            # Specific channels by name
            channel_names = request.scope[9:].replace('#', '').split(',')
            channel_names = [n.strip().lower() for n in channel_names]
            for channel in guild.text_channels:
                if channel.name.lower() in channel_names:
                    # Skip private channels (except current channel)
                    if channel.id in private_ids and channel.id != current_channel.id:
                        continue
                    perms = channel.permissions_for(user)
                    if perms.read_messages and perms.read_message_history:
                        channels_to_search.append(channel)

        log.debug("Searching %d channels for query: %s", len(channels_to_search), request.query)

        # Search each channel
        for channel in channels_to_search:
            # Use higher limit for current channel search
            msg_limit = self.MAX_MESSAGES_CURRENT_CHANNEL if channel.id == current_channel.id else self.MAX_MESSAGES_PER_CHANNEL
            try:
                async for message in channel.history(limit=msg_limit):
                    # Skip bot messages unless explicitly included or whitelisted
                    if message.author.bot and not request.include_bots and message.author.id not in ALLOWED_BOT_IDS:
                        continue

                    # Filter by user if specified
                    if request.from_user and message.author.id != request.from_user:
                        continue

                    # Check if message matches query
                    content_lower = message.content.lower()
                    if query_lower in content_lower:
                        # Calculate simple relevance score
                        score = self._calculate_relevance(content_lower, query_lower, query_words)

                        results.append(SearchResult(
                            message_id=message.id,
                            channel_id=channel.id,
                            channel_name=channel.name,
                            author_id=message.author.id,
                            author_name=message.author.display_name,
                            content=message.content[:500],  # Truncate
                            timestamp=message.created_at,
                            jump_url=message.jump_url,
                            score=score,
                            source='discord'
                        ))

                        # Early exit if we have enough results and not including all
                        if not request.include_all and len(results) >= request.max_results * 2:
                            break

            except discord.Forbidden:
                log.warning("No permission to search channel %s", channel.name)
            except Exception as e:
                log.error("Error searching channel %s: %s", channel.name, e)

        # Sort by score (descending) and timestamp (recent first)
        results.sort(key=lambda r: (-r.score, r.timestamp), reverse=True)

        # Limit results
        if not request.include_all:
            results = results[:request.max_results]

        log.info("Discord search found %d results for query: %s", len(results), request.query)
        return results

    async def search_stored(
        self,
        user_id: int,
        scope_id: int,
        request: SearchRequest,
        channel_ids: Optional[List[int]] = None
    ) -> List[SearchResult]:
        """Search the requester's own stored LLM messages via FTS5.

        Results are always restricted to the requesting user and guild;
        cross-user or cross-guild disclosure is never permitted here.

        Args:
            user_id: User ID making the request (results are limited to this user)
            scope_id: Guild ID (results are limited to this guild)
            request: SearchRequest with query and scope
            channel_ids: Optional allowlist of channel IDs the requester can
                currently read; an empty list yields no results

        Returns:
            List of SearchResult objects
        """
        results: List[SearchResult] = []

        try:
            # Search using FTS5
            limit = request.max_results * 2 if not request.include_all else 100
            rows = await self.storage.search_messages_fts(
                user_id=user_id,
                query=request.query,
                scope_id=scope_id,
                limit=limit,
                allow_cross_scope=False,
                channel_ids=channel_ids,
            )

            for row in rows:
                # row is (msg_id, created_at, role, content, bm25_score)
                msg_id, created_at, role, content, bm25_score = row

                results.append(SearchResult(
                    message_id=msg_id,
                    channel_id=0,  # Not available in stored search
                    channel_name='stored',
                    author_id=0,
                    author_name='Bot' if role == 'assistant' else 'User',
                    content=content[:500] if content else '',
                    timestamp=parse_stored_timestamp(created_at) or datetime.now(timezone.utc),
                    jump_url='',  # Not available for stored messages
                    score=abs(bm25_score) if bm25_score else 0,
                    source='stored'
                ))

        except Exception as e:
            log.error("Error in stored search: %s", e)

        # Sort by score
        results.sort(key=lambda r: -r.score)

        if not request.include_all:
            results = results[:request.max_results]

        log.info("Stored search found %d results for query: %s", len(results), request.query)
        return results

    async def combined_search(
        self,
        guild: 'discord.Guild',
        user: 'discord.Member',
        request: SearchRequest,
        current_channel: 'discord.TextChannel',
        private_channel_ids: Optional[set] = None
    ) -> List[SearchResult]:
        """Search both Discord history and stored messages, deduplicate.

        Args:
            guild: Discord guild
            user: User making request
            request: SearchRequest
            current_channel: Current channel
            private_channel_ids: Set of private channel IDs to exclude (except current)

        Returns:
            Combined and deduplicated results
        """
        results: List[SearchResult] = []

        # Search based on source preference
        if request.source in ('discord', 'both'):
            discord_results = await self.search_discord(
                guild, user, request, current_channel, private_channel_ids
            )
            results.extend(discord_results)

        if request.source in ('stored', 'both'):
            stored_results = await self.search_stored(
                user_id=user.id,
                scope_id=guild.id,
                request=request,
                channel_ids=self._readable_channel_ids(guild, user)
            )
            results.extend(stored_results)

        # Deduplicate by message_id (prefer Discord results which have jump URLs)
        seen_ids = set()
        unique_results = []
        for r in results:
            if r.message_id not in seen_ids:
                seen_ids.add(r.message_id)
                unique_results.append(r)

        # Sort by score and timestamp
        unique_results.sort(key=lambda r: (-r.score, r.timestamp), reverse=True)

        # Limit
        if not request.include_all:
            unique_results = unique_results[:request.max_results]

        return unique_results

    @staticmethod
    def _readable_channel_ids(guild: 'discord.Guild', user: 'discord.Member') -> List[int]:
        """Return IDs of channels the user can currently read.

        Covers text channels, voice-channel text chats, and active threads,
        so private-channel results are only visible to current members.
        """
        ids: List[int] = []
        channels = list(guild.text_channels) + list(guild.voice_channels) + list(guild.threads)
        for channel in channels:
            try:
                if channel.permissions_for(user).read_messages:
                    ids.append(channel.id)
            except Exception:
                continue
        return ids

    def _calculate_relevance(
        self,
        content: str,
        query: str,
        query_words: set
    ) -> float:
        """Calculate relevance score for a message.

        Args:
            content: Message content (lowercased)
            query: Search query (lowercased)
            query_words: Set of query words

        Returns:
            Relevance score (higher is better)
        """
        score = 0.0

        # Exact phrase match bonus
        if query in content:
            score += 10.0

        # Word overlap
        content_words = set(content.split())
        overlap = len(query_words & content_words)
        score += overlap * 2.0

        # Position bonus (earlier matches are better)
        pos = content.find(query)
        if pos >= 0:
            score += max(0, 5.0 - (pos / 100))

        return score

    def format_results(
        self,
        results: List[SearchResult],
        query: str,
        total_found: Optional[int] = None
    ) -> str:
        """Format search results for display.

        Args:
            results: List of SearchResult objects
            query: Original search query
            total_found: Total results found (if different from len(results))

        Returns:
            Formatted string with results
        """
        if not results:
            return f"No messages found matching \"{query}\"."

        total = total_found or len(results)
        showing = len(results)

        lines = [f"**Found {total} message{'s' if total != 1 else ''} matching \"{query}\":**\n"]

        for i, r in enumerate(results, 1):
            # Discord shows this in each reader's own time zone (#46)
            ts = to_discord_timestamp(r.timestamp)

            # Truncate content for preview
            preview = r.content[:150].replace('\n', ' ')
            if len(r.content) > 150:
                preview += "..."

            # Format line with rich formatting
            jump = f" [Jump]({r.jump_url})" if r.jump_url else ""
            lines.append(f"{i}. {ts} #{r.channel_name} — @{r.author_name}: {preview}{jump}")

        # Add note if there are more results
        if total > showing:
            lines.append(f"\n*Showing top {showing} of {total} results. Say \"include all\" to see all.*")

        return "\n".join(lines)

    def format_results_embed(
        self,
        results: List[SearchResult],
        query: str,
        total_found: Optional[int] = None
    ) -> 'discord.Embed':
        """Format search results as a Discord embed.

        Args:
            results: List of SearchResult objects
            query: Original search query
            total_found: Total results found

        Returns:
            Discord Embed object
        """
        import discord

        total = total_found or len(results)
        showing = len(results)

        embed = discord.Embed(
            title=f"Search Results: \"{query}\"",
            description=f"Found {total} message{'s' if total != 1 else ''}",
            color=discord.Color.blue()
        )

        for i, r in enumerate(results[:10], 1):  # Limit to 10 in embed
            # Timestamp markup renders in field values, not field names (#46)
            ts = to_discord_timestamp(r.timestamp)
            preview = r.content[:150].replace('\n', ' ')
            if len(r.content) > 150:
                preview += "..."

            value = f"{ts} @{r.author_name}: {preview}"
            if r.jump_url:
                value += f" [Jump]({r.jump_url})"

            embed.add_field(
                name=f"{i}. #{r.channel_name}",
                value=value,
                inline=False
            )

        if total > showing:
            embed.set_footer(text=f"Showing top {showing} of {total}. Say 'include all' for more.")

        return embed
