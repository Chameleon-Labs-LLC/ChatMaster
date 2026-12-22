"""Attachment memory system for recalling images/files from conversation history.

This module searches Discord message history to find previously shared attachments
when users reference them in follow-up messages (e.g., "change the background on that image").
"""

import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import List, Optional, Tuple, Any

import discord

log = logging.getLogger(__name__)

# Patterns that suggest user is referencing a previous attachment
# NOTE: Be careful with overly broad patterns - they cause false positives
# A posting verb followed by "to/on <an outside site>" is about that site
# ("what I uploaded to YouTube"), not a file in this chat (#93). Only named
# sites are excluded: "attached to my last message" or "uploaded to you"
# still point at a file here.
_OUTSIDE_SITES = (
    r"youtube|yt|instagram|insta|ig|tiktok|twitter|x|x\.com|reddit|facebook|fb|"
    r"imgur|github|gitlab|google\s+drive|drive|dropbox|onedrive|icloud|flickr|"
    r"pinterest|deviantart|artstation|twitch|vimeo|soundcloud|spotify|bandcamp|"
    r"itch(?:\.io)?|steam|patreon|threads|bluesky|bsky|mastodon|tumblr|linkedin|"
    r"my\s+(?:website|site|blog|drive|cloud)"
)
# "on <site>" is a destination only when the site name ends the phrase
# ("uploaded on YouTube", "on YouTube yesterday"); "on steam engines" or
# "on x-ray" is a topic, so the file is still recalled (#100).
_SITE_ENDS_PHRASE = (
    r"(?![\w-])(?=\s*(?:$|[.,!?;:)\]'\"\u2019]|(?:yesterday|today|tonight|earlier|"
    r"recently|last|this|and|but|so|or|for|before|again|about|with|from|"
    r"in|at|when|then|please|pls|plz|just|now|rn|already|yet|ever|too|also|"
    # A request or remark after the site: "on YouTube can you summarize
    # it", "on YouTube lol", "on YT thx" (#100). Not pronouns or "that" /
    # "which": "on threads you made" means Discord threads, and "on steam that drives
    # turbines" or "on steam is ..." is a topic (PR 111 reviews).
    r"can|could|would|will|"
    r"lol|lmao|haha|thx|thanks|ty|tho|though|btw|ok|okay)\b|"
    r"(?:\d+|an?|one|two|three|four|five|six|seven|eight|"
    r"nine|ten|a\s+few|few|several|some)\s+(?:minutes?|mins?|seconds?|secs?|"
    r"hours?|hrs?|days?|weeks?|wks?|months?|years?|yrs?)\s+ago\b))"
)
_NOT_ELSEWHERE = (
    r"(?!\s+(?:to|onto)\s+(?:the\s+)?(?:" + _OUTSIDE_SITES + r")(?![\w-]))"
    r"(?!\s+on\s+(?:the\s+)?(?:" + _OUTSIDE_SITES + r")" + _SITE_ENDS_PHRASE + r")"
)

REFERENCE_PATTERNS = [
    # Direct references to files/images (requires file-related noun).
    # "the pic of the day" is a phrase, not a pointer (#93).
    r"\b(that|the|this)\s+(image|picture|photo|pic|file|document|pdf|attachment|screenshot|diagram|chart)\b"
    r"(?!\s+of\s+the\s+(?:day|week|month|year)\b)",
    # Action verbs + "it" in context of file operations (more specific than bare "\bit\b")
    r"\b(change|modify|edit|update|crop|resize|rotate|flip|convert|compress)\s+it\b",
    r"\b(what('s| is| does))\s+(in\s+)?(it|that)\b",  # "what's in it", "what is that"
    # Previous/earlier references
    r"\b(previous|earlier|last|above|before|my)\s+(image|picture|photo|file|document|attachment)\b",
    r"\b(image|picture|photo|pic|screenshot|file)\s+(i|we)\s+(just\s+)?(sent|shared|uploaded|posted|attached)\b"
    + _NOT_ELSEWHERE,
    # "describe what I just posted", "what I uploaded", "my screenshot"
    # (ops #172).
    # Tied to a posting verb or an upload noun so ordinary chat ("what I
    # said") does not start a history search (#67).
    r"\b(what|whatever)\s+(i|we)\s+(just\s+(posted|shared|uploaded|attached)|uploaded|attached)\b"
    + _NOT_ELSEWHERE,
    r"\bmy\s+(pic|pics|screenshot|screenshots|attachment|attachments)\b",
    # Explicit file references
    r"\bthe\s+\w+\.(png|jpg|jpeg|gif|pdf|txt|py|js|json|csv|md)\b",  # "the file.png"
]

# Short responses that likely indicate continuation of a previous topic
# These trigger attachment search if there's a recent attachment in conversation
CONTINUATION_PATTERNS = [
    r"^[1-9]$",  # Single digit choice: "1", "2", etc.
    r"^(option|choice|number)\s*[1-9]$",  # "option 1", "choice 2"
    r"^(the\s+)?(first|second|third|fourth|fifth)\s*(one)?$",  # "first", "the second one"
    r"^(yes|yeah|yep|sure|ok|okay|go|do it|please|thanks)$",  # Confirmations
    r"^(no|nope|nah|cancel|stop|nevermind)$",  # Rejections (still might need context)
]

# How far before the conversation's start attachment recall may look
# (ops #172). A user usually posts an image and then mentions the bot about
# it, so the image predates the session by a few seconds or minutes. The
# window never reaches back past the end of the requester's previous
# conversation on the same route, so a fresh chat still cannot recall a
# file from a finished one (P1-2). It also absorbs the small difference
# between the server clock and Discord's message timestamps.
ATTACHMENT_RECALL_GRACE_SECONDS = 600

# Maximum message length to consider as a "short continuation"
MAX_CONTINUATION_LENGTH = 30

# How many recent messages to check for attachments before committing to a full
# continuation search.  If no attachments exist in this window, a bare "yes" or
# "ok" almost certainly refers to the conversational topic, not a file.
CONTINUATION_PRE_CHECK_LIMIT = 5

# Patterns that indicate user wants to search ALL channels
CROSS_CHANNEL_PATTERNS = [
    r"\ball\s+(messages?|channels?|images?|files?)\b",
    r"\beverywhere\b",
    r"\bany\s+channel\b",
    r"\bacross\s+channels?\b",
    r"\bsearch\s+everything\b",
]


@dataclass
class AttachmentRef:
    """Reference to a previously shared attachment."""
    url: str
    filename: str
    content_type: Optional[str]
    size: int
    message_id: int
    channel_id: int
    author_id: int
    timestamp: Any  # datetime


# Report text that points back at images posted earlier in the chat, so
# they belong on the report: a filing verb aimed at "this"/"it" ("can you
# file this?", issue #39), "about this", or a determiner with an image noun
# ("this screenshot", "my pictures", "the image I sent", "see the
# screenshot above"). A bare noun is not enough: "the image doesn't load"
# describes a bug about images. Kept apart from REFERENCE_PATTERNS, which
# general attachment recall also uses.
_IMAGE_NOUN = r"(screenshots?|screen\s*shots?|images?|pictures?|photos?|pics?|attachments?|screencaps?)"
REPORT_REFERENCE_PATTERNS = [
    r"\b(file|report|submit|attach|include|add|send|post)\s+(this|that|it|these|those|them)\b",
    # "about it", "about this." -- but not "about this feature": a noun
    # after a demonstrative names something else. A few trailing words
    # ("about this please") and a line break still end the phrase.
    r"\b(about|showing|shows)\s+(it|them)\b",
    r"\b(about|showing|shows)\s+(this|that|these|those)\b"
    r"(?![ \t]+(?!(?:one|please|to|for|now|too|again|thanks)\b)[a-z])",
    rf"\b(this|that|these|those|my)\s+{_IMAGE_NOUN}\b",
    rf"\b{_IMAGE_NOUN}\s+(above|earlier|before|i\s+(sent|posted|shared|uploaded|attached))\b",
    rf"\b(see|attached|as\s+shown\s+in)\s+(the\s+)?{_IMAGE_NOUN}\b",
]
# "don't include the screenshot", "without images", "no attachments
# please": an explicit exclusion outweighs any reference. Each pattern
# needs an exclusion construction, so a bug description such as "no images
# load" is not one. Straight and curly apostrophes both count.
# Where a request can begin: the start of the text or of a clause, or a
# softener ("please", "just", "actually", "ok"). "Remove images" there is a
# request; "the app crashes when I remove images" is a bug description.
_CLAUSE_START = r"(?:^|[.!?,;:\n]\s*|\b(?:please|just|actually|ok|okay|and|but|so)\s+)"
_EXCLUDE_VERB = r"(?:include|attach|add|send|keep|file|use|post|upload)\b"
REPORT_EXCLUSION_PATTERNS = [
    # A request not to add images: "don't include", "please don't attach",
    # "let's not include", "I don't want to include", "no need to add",
    # "rather not attach". The negation sits right before the verb, so "I
    # could not upload photos" or "don't forget to include" is not one.
    # The "don't" must open a request or follow I/we/please, so "users who
    # don't upload photos get an error" is a bug description, not one.
    r"(?:" + _CLAUSE_START + r"|\b(?:i|we|please)\s+)"
    r"(?:don['\u2019]?t|do\s+not|never)(?:\s+(?:want|need)\s+to)?\s+"
    + _EXCLUDE_VERB + rf"(\W+\w+){{0,3}}?\W+{_IMAGE_NOUN}\b",
    r"\b(?:let['\u2019]?s\s+not|no\s+need\s+to|rather\s+not)\s+"
    + _EXCLUDE_VERB + rf"(\W+\w+){{0,3}}?\W+{_IMAGE_NOUN}\b",
    rf"\bwithout\s+(any\s+|the\s+|my\s+|those\s+|these\s+)?{_IMAGE_NOUN}\b",
    rf"\bexcluding\s+(the\s+|any\s+|my\s+|all\s+|those\s+|these\s+)?{_IMAGE_NOUN}\b",
    _CLAUSE_START + r"(?:exclude|leave\s+out|skip|ignore|omit|drop|remove)\s+"
    rf"(the\s+|any\s+|my\s+|all\s+|those\s+|these\s+)?{_IMAGE_NOUN}\b",
    rf"\bno\s+{_IMAGE_NOUN}\s*(please|attached|included|needed|[.,!;)]|$)",
]


# A message that offers its own images for a report: a filing verb aimed at
# them ("can you file this?", "report these"), or attaching them to a
# report. Narrower than REPORT_REFERENCE_PATTERNS: "what does this
# screenshot say?" refers to an image but asks for nothing to be filed.
REPORT_OFFER_PATTERNS = [
    r"\b(file|report|submit)\s+(this|that|it|these|those|them)\b",
    r"\b(attach|include|add)\s+(this|that|it|these|those|them)"
    rf"(\s+{_IMAGE_NOUN})?\s+(to|in|on)\s+"
    r"(the\s+|a\s+|my\s+)?(report|bug|issue|ticket)\b",
]


def report_excludes_attachment(content: str) -> bool:
    """True when report text says to leave images out ("don't include the
    screenshot", "without images"): then no image goes on the report."""
    text = _without_list_items((content or "").lower())
    return any(re.search(p, text) for p in REPORT_EXCLUSION_PATTERNS)


def report_references_attachment(content: str) -> bool:
    """True when report text refers back to images posted earlier, so the
    images staged before the report started belong on it."""
    text = (content or "").lower()
    if not text or report_excludes_attachment(text):
        return False
    return any(re.search(p, text) for p in REPORT_REFERENCE_PATTERNS)


# "include the screenshot after all", "actually, add the images", "please
# attach the photo": undoes an earlier exclusion. The verb must begin a
# request, and no negation may come before it, so "I can't attach images"
# or "it doesn't keep images" (bug descriptions) undo nothing.
REPORT_INCLUSION_PATTERN = (
    r"(?:^|[.!?;:]\s*|\b(?:please|actually|ok|okay|yes)\b[\s,]*)"
    r"(?:go\s+ahead\s+and\s+)?(include|attach|add|keep|use)\s+"
    r"(the\s+|my\s+|that\s+|this\s+|those\s+|these\s+|them\s+)?"
    rf"{_IMAGE_NOUN}\b"
)
_NEGATION_BEFORE_VERB = (
    r"\b(?:not|never|cannot|unable\s+to|no\s+need\s+to|"
    r"(?:can|won|don|doesn|didn|isn|wasn|shouldn|couldn|wouldn)['\u2019]?t)\b"
    r"(?:\W+\w+){0,3}?\W+(?:include|attach|add|keep|use)\b"
)


_LIST_ITEM = re.compile(r"(?:\d+[.)]|[-*\u2022])\s")


def _without_list_items(text: str) -> str:
    """The text with its numbered or bulleted lines (reproduction steps such
    as "2. remove images") left out."""
    return "\n".join(
        line for line in text.split("\n") if not _LIST_ITEM.match(line.strip() + " ")
    )


def report_includes_attachment(content: str) -> bool:
    """True when a message asks for images on the report ("include the
    screenshot"), with no exclusion in the same message."""
    text = (content or "").lower()
    if not text or report_excludes_attachment(text):
        return False
    # Judge each sentence on its own: a negation in an earlier sentence ("it
    # isn't working. Actually, include the screenshot") does not cancel a
    # request, and a numbered or bulleted step ("2. attach images") is a
    # reproduction step, not a request.
    for clause in re.split(r"[.!?;\n]+(?:\s|$)|\n", _without_list_items(text)):
        clause = clause.strip()
        if not clause:
            continue
        if re.search(_NEGATION_BEFORE_VERB, clause):
            continue
        if re.search(REPORT_INCLUSION_PATTERN, clause):
            return True
    return False


def report_offers_attachment(content: str) -> bool:
    """True when a message offers the images posted with it for a report."""
    text = (content or "").lower()
    if not text or report_excludes_attachment(text):
        return False
    return any(re.search(p, text) for p in REPORT_OFFER_PATTERNS)


def message_references_attachment(content: str) -> bool:
    """Check if message content suggests user is referencing a previous attachment."""
    if not content:
        return False
    content_lower = content.lower()
    for pattern in REFERENCE_PATTERNS:
        if re.search(pattern, content_lower):
            return True
    return False


def is_continuation_message(content: str) -> bool:
    """Check if message is a short continuation/choice that might relate to a previous attachment."""
    if not content:
        return False
    # Must be short
    if len(content) > MAX_CONTINUATION_LENGTH:
        return False
    content_lower = content.lower().strip()
    for pattern in CONTINUATION_PATTERNS:
        if re.search(pattern, content_lower):
            return True
    return False


def wants_cross_channel_search(content: str) -> bool:
    """Check if user wants to search across all channels."""
    if not content:
        return False
    content_lower = content.lower()
    for pattern in CROSS_CHANNEL_PATTERNS:
        if re.search(pattern, content_lower):
            return True
    return False


async def _has_recent_attachments(
    channel: discord.abc.Messageable,
    limit: int = CONTINUATION_PRE_CHECK_LIMIT,
    since: Optional[datetime] = None,
) -> bool:
    """Quick check whether any of the last *limit* messages have attachments.

    Used as a gate before running the heavier continuation-mode search so that
    bare confirmations like "yes" or "ok" don't trigger a deep history scan
    when the conversation isn't about files at all.

    Args:
        channel: Discord channel to check
        limit: How many recent messages to inspect
        since: If set, ignore messages created before this cutoff
    """
    try:
        async for msg in channel.history(limit=limit):
            if since is not None and msg.created_at < since:
                break
            if msg.attachments:
                return True
    except Exception:
        pass
    return False


async def find_recent_attachments(
    channel: discord.abc.Messageable,
    user_id: int,
    limit: int = 50,
    max_attachments: int = 5,
    include_all_users: bool = False,
    since: Optional[datetime] = None,
) -> List[AttachmentRef]:
    """
    Search recent channel messages for attachments.

    Args:
        channel: Discord channel to search
        user_id: User ID to filter by (only their attachments)
        limit: How many messages to search through
        max_attachments: Maximum attachments to return
        include_all_users: If True, include attachments from any user
        since: If set, only consider messages created at/after this cutoff
            (typically the active conversation's start time)

    Returns:
        List of AttachmentRef objects, most recent first
    """
    attachments = []
    try:
        async for msg in channel.history(limit=limit):
            # History is newest-first: stop at the conversation boundary
            if since is not None and msg.created_at < since:
                break
            # Filter by user unless including all
            if not include_all_users and msg.author.id != user_id:
                continue

            for ref in _attachment_refs_from(msg, channel.id):
                attachments.append(ref)
                if len(attachments) >= max_attachments:
                    return attachments
    except discord.Forbidden:
        log.warning(f"No permission to read history in channel {channel.id}")
    except Exception as e:
        log.error(f"Error searching channel history: {e}")

    return attachments


def _can_read_history(ch, who, member_of: Any = ()) -> bool:
    """View Channel and Read Message History for ``who`` now. False for a
    channel that cannot be checked (a PartialMessageable) or on any error
    (PR 106 security review). ``member_of``: ids of private threads ``who``
    is known to belong to (they just posted there)."""
    check = getattr(ch, "permissions_for", None)
    if who is None or not callable(check):
        return False
    try:
        perms = check(who)
        if not (perms.view_channel and perms.read_message_history):
            return False
        # A thread takes its parent's permissions, which ignore who belongs
        # to a private thread: there, only its owner, a member (known from
        # this turn's message, or in the thread's member cache) or someone
        # who can manage threads reads it. The gateway rarely fills that
        # cache, so a member known only to Discord is refused, which fails
        # closed (ops #180).
        if getattr(ch, "type", None) == discord.ChannelType.private_thread:
            if (
                perms.manage_threads
                or getattr(ch, "owner_id", None) == who.id
                or getattr(ch, "id", None) in member_of
            ):
                return True
            return any(getattr(m, "id", None) == who.id for m in (getattr(ch, "members", None) or ()))
        return True
    except Exception:
        log.warning("Could not check channel history access", exc_info=True)
        return False


async def _private_channel_ids(storage: Any) -> Optional[set]:
    """ChatMaster private channels. A failed read returns None so the
    search fails closed (ops #179)."""
    if storage is None or not hasattr(storage, "get_all_private_channel_ids"):
        return set()
    try:
        return set(await storage.get_all_private_channel_ids())
    except Exception:
        log.warning("Could not read private channels; cross-channel recall skipped", exc_info=True)
        return None


async def find_attachments_cross_channel(
    guild: discord.Guild,
    user_id: int,
    current_channel_id: int,
    limit_per_channel: int = 20,
    max_channels: int = 10,
    max_attachments: int = 10,
    since: Optional[datetime] = None,
    *,
    requester: discord.Member,
    private_channel_ids: Optional[set] = None,
) -> List[AttachmentRef]:
    """
    Search across multiple channels in a guild for user's attachments.

    Prioritizes:
    1. Current channel
    2. Channels user has recently sent messages in
    3. Other accessible text channels

    Args:
        guild: Discord guild to search
        user_id: User to filter by
        current_channel_id: Current channel (searched first)
        limit_per_channel: Messages to check per channel
        max_channels: Maximum channels to search
        max_attachments: Maximum total attachments to return
        since: If set, only consider messages created at/after this cutoff
        requester: The member asking (required). Only channels both the bot
            and they can read now are searched (#100). Anything that is not
            a guild member gets no results.
        private_channel_ids: ChatMaster private channels. They are left out
            unless they are the current channel, as channel search does, so
            a file from one is not answered into another channel (ops #179).

    Returns:
        List of AttachmentRef, most recent first, deduplicated
    """
    all_attachments = []
    searched_channels = set()

    # Only channels both the bot and the requester can read now. A plain
    # User (no guild roles) cannot be checked, so it fails closed.
    # The member must belong to this server and be the user searched for;
    # without the bot's own member there is nothing to check against.
    if (
        not isinstance(requester, discord.Member)
        or requester.guild.id != guild.id
        or requester.id != user_id
        or guild.me is None
    ):
        return []
    private_ids = private_channel_ids or set()
    # The member as the cache holds them now, so a role taken away before
    # the search does not fill max_channels with channels skipped later
    # (ops #180).
    live = _live_requester(guild, requester)
    if live is None:
        return []
    text_channels = [
        ch for ch in guild.text_channels
        if _can_read_history(ch, guild.me) and _can_read_history(ch, live)
        and (ch.id == current_channel_id or ch.id not in private_ids)
    ]

    # Prioritize current channel
    current = guild.get_channel(current_channel_id)
    if current and current in text_channels:
        text_channels.remove(current)
        text_channels.insert(0, current)

    for channel in text_channels[:max_channels]:
        if channel.id in searched_channels:
            continue
        searched_channels.add(channel.id)

        # Access can be taken away while an earlier channel's history read
        # waits on Discord: check again right before reading this one and
        # before keeping what it found (ops #179).
        if not _requester_can_read(guild, channel, requester):
            continue
        try:
            channel_attachments = await find_recent_attachments(
                channel,
                user_id,
                limit=limit_per_channel,
                max_attachments=max_attachments - len(all_attachments),
                since=since,
            )
            if not _requester_can_read(guild, channel, requester):
                continue
            all_attachments.extend(channel_attachments)

            if len(all_attachments) >= max_attachments:
                break
        except Exception as e:
            log.debug(f"Could not search channel {channel.name}: {e}")
            continue

    # Access to a channel searched earlier can be taken away while a later
    # one is read: keep only files from channels the requester can still
    # read now (PR 106 council review).
    # The live channel, not the snapshot: a channel deleted meanwhile is
    # gone from the guild and keeps nothing (ops #180).
    searched_ids = {ch.id for ch in text_channels}
    all_attachments = [
        a for a in all_attachments
        if a.channel_id in searched_ids
        and _requester_can_read(guild, guild.get_channel(a.channel_id), requester)
    ]

    # Sort by timestamp, most recent first
    all_attachments.sort(key=lambda a: a.timestamp, reverse=True)

    return all_attachments[:max_attachments]


def _live_requester(guild: Any, requester: Any) -> Any:
    """The requester as the member cache holds them now, so a role change
    after the message is seen counts. None if they are no longer a member
    (left, kicked or banned while recall ran): recall then keeps nothing
    (PR 106 security review). The bot runs with the members intent, so the
    cache holds every member."""
    getter = getattr(guild, "get_member", None)
    if not callable(getter):
        return requester
    live = getter(requester.id)
    return live if isinstance(live, discord.Member) else None


def _requester_can_read(guild: Any, channel: Any, requester: Any, member_of: Any = ()) -> bool:
    live = _live_requester(guild, requester)
    return live is not None and _can_read_history(channel, live, member_of)


def _guild_channel(guild: Any, channel_id: Any) -> Any:
    """A channel or thread of this server as the cache holds it now; None
    if it is gone."""
    getter = getattr(guild, "get_channel_or_thread", None) or getattr(guild, "get_channel", None)
    return getter(channel_id) if callable(getter) else None


def still_readable(guild: Any, requester: Any, channel_ids: Any, member_of: Any = ()) -> set:
    """Which of ``channel_ids`` the requester can read now. Outside a server
    (a DM) every id counts. Used right before recalled files are handed on,
    since access can be taken away while Discord is read or while the turn
    waits for its conversation lock (ops #180)."""
    ids = set(channel_ids)
    if guild is None:
        return ids
    return {
        cid for cid in ids
        if _requester_can_read(guild, _guild_channel(guild, cid), requester, member_of)
    }


def _posted_in(message: Any) -> set:
    """The channel the requester posted this turn's message in: posting in
    a private thread proves they belong to it."""
    source = _source_channel(message)
    return {source.id} if getattr(source, "id", None) is not None else set()


def drop_unreadable_recalled(message: Any, attachment_data: list) -> list:
    """``attachment_data`` without recalled files (``from_memory``) whose
    source channel the requester can no longer read. Run after the turn
    takes its conversation lock, since the files were found before it
    waited (ops #180)."""
    guild = getattr(message, "guild", None)
    recalled = {a.get("source_channel_id") for a in attachment_data if a.get("from_memory")}
    if guild is None or not recalled:
        return attachment_data
    ok = still_readable(guild, message.author, recalled, _posted_in(message))
    kept = [a for a in attachment_data if not a.get("from_memory") or a.get("source_channel_id") in ok]
    if len(kept) != len(attachment_data):
        log.info(
            "Dropped %d recalled file(s): access changed while the turn waited",
            len(attachment_data) - len(kept),
        )
    return kept


def recheck_recalled(message: Any, attachment_data: list) -> bool:
    """Drop recalled files the requester can no longer read, in place, and
    say whether any recalled file is left (for the "Memory" footer, which
    must not show for files that were dropped). Run at lock entry and again
    right before the files go into the prompt (PR 108 review)."""
    if getattr(message, "guild", None) is not None and any(
        a.get("from_memory") for a in attachment_data
    ):
        attachment_data[:] = drop_unreadable_recalled(message, attachment_data)
    return any(a.get("from_memory") for a in attachment_data)


RECALL_GONE_NOTE = (
    "[System: The file the user referred to is no longer available to them, "
    "so it was not included. Tell them briefly that you can't open it.]"
)

# Added when the user's own text stays but a file they referred to is gone.
# Reply when a recalled file the model already read goes out of the
# requester's reach mid-turn, so the turn stops (ops #180).
RECALL_STOPPED_REPLY = (
    "That file is no longer available to you, so I stopped before answering."
)

RECALL_DROPPED_NOTE = (
    "[System: A file the user referred to is no longer available to them, "
    "so it was not included.]"
)

# Sent instead of a model reply when a bare reply's only file was dropped
# before the turn started: the turn has nothing else to answer.
RECALL_GONE_REPLY = "I can't open that file for you anymore."


def recalled_files_note(names: List[str]) -> str:
    """The system note that tells the model which files were recalled."""
    return (
        f"[System: The user is referencing {len(names)} file(s) "
        f"from earlier in this conversation: {', '.join(names)}. "
        f"These have been automatically retrieved from message history.]"
    )


def insert_recalled_note(
    content: list, at: int, recalled_parts: List[Tuple[dict, dict]]
) -> Optional[dict]:
    """Put the note naming the recalled files at ``content[at]``, once the
    files are processed: it names only those whose part is in the prompt,
    never one that failed (ops #180). Returns the note, or None when no
    recalled file made it in."""
    if not recalled_parts:
        return None
    note = {
        "type": "text",
        "text": recalled_files_note([a.get("filename", "file") for a, _ in recalled_parts]),
    }
    content.insert(at, note)
    return note


@dataclass
class RecalledPromptParts:
    """Where the recalled files sit in a built user turn, so they can be
    taken out again if access goes away before the model call (ops #180)."""

    turn: dict
    # (attachment dict, prompt part) for each recalled file's part.
    parts: List[Tuple[dict, dict]]
    # The system note naming the recalled files.
    note: Optional[dict] = None
    # Whether the turn has the user's own text or other files besides them.
    has_other: bool = False


def strip_revoked_recalled(
    message: Any, attachment_data: list, recalled: Optional[RecalledPromptParts]
) -> bool:
    """Check recalled files once more right before the model call and take
    the parts of any the requester can no longer read out of the prompt.
    Several awaits run between building the prompt and sending it, and
    access can be revoked in that time (ops #180). Returns whether any
    recalled file is left (for the "Memory" footer)."""
    left = recheck_recalled(message, attachment_data)
    if recalled is None or not recalled.parts:
        return left
    kept = {id(a) for a in attachment_data}
    gone = {id(part) for att, part in recalled.parts if id(att) not in kept}
    if not gone:
        return left
    still = [(att, part) for att, part in recalled.parts if id(att) in kept]
    content = recalled.turn.get("content")
    if not isinstance(content, list):
        return left
    note = recalled.note
    new_note = None
    rebuilt: list = []
    for part in content:
        if id(part) in gone:
            continue
        if note is not None and part is note:
            if not still:
                continue
            # Name only the recalled files still in the prompt.
            part = new_note = {
                "type": "text",
                "text": recalled_files_note([a.get("filename", "file") for a, _ in still]),
            }
        rebuilt.append(part)
    if still:
        note_text = RECALL_DROPPED_NOTE
    else:
        note_text = RECALL_DROPPED_NOTE if recalled.has_other else RECALL_GONE_NOTE
    # Said once, even when this runs again before a later model call.
    if not any(isinstance(p, dict) and p.get("text") == note_text for p in rebuilt):
        rebuilt.append({"type": "text", "text": note_text})
    recalled.turn["content"] = rebuilt
    recalled.parts = still
    recalled.note = new_note
    log.info("Took %d recalled file(s) out of the prompt: access changed before the model call", len(gone))
    return left


def shared_file_names(attachment_data: list) -> List[str]:
    """Names for a message the whole channel sees: files uploaded this turn
    by name, recalled ones never (PR 108 review)."""
    return [
        "a recalled file" if a.get("from_memory") else a.get("filename", "file")
        for a in attachment_data
    ]


def _recheck(message: Any, refs: List["AttachmentRef"]) -> List["AttachmentRef"]:
    guild = getattr(message, "guild", None)
    if guild is None or not refs:
        return refs
    ok = still_readable(guild, message.author, {r.channel_id for r in refs}, _posted_in(message))
    kept = [r for r in refs if r.channel_id in ok]
    if len(kept) != len(refs):
        log.info("Dropped %d recalled file(s): access changed during recall", len(refs) - len(kept))
    return kept


def _source_channel(message: Any) -> Any:
    """The channel the user actually posted in. With thread_on_address the
    turn's message is a proxy whose .channel is the new thread; the user's
    images and the replied-to message are in the original channel."""
    original = getattr(message, "_original", None)
    return getattr(original, "channel", None) or getattr(message, "channel", None)


def _attachment_refs_from(msg: Any, channel_id: int) -> List["AttachmentRef"]:
    """Supported attachments of one message, as AttachmentRef."""
    from app.image_utils import is_supported_file, get_mime_type

    refs = []
    for att in getattr(msg, "attachments", None) or []:
        mime_type = get_mime_type(att.filename)
        if is_supported_file(mime_type):
            refs.append(AttachmentRef(
                url=att.url,
                filename=att.filename,
                content_type=att.content_type,
                size=att.size,
                message_id=msg.id,
                channel_id=channel_id,
                author_id=msg.author.id,
                timestamp=msg.created_at,
            ))
    return refs


class _IneligibleReply(Exception):
    """The reply points at a message recall must not use."""


def is_user_reply(message: Any) -> bool:
    """True for a real Discord reply. Pin notices and forwards also carry a
    message reference, but the user is not pointing at a file with them."""
    ref = getattr(message, "reference", None)
    if ref is None or not getattr(ref, "message_id", None):
        return False
    mtype = getattr(message, "type", None)
    if mtype is not None and mtype != discord.MessageType.reply:
        return False
    rtype = getattr(ref, "type", None)
    if rtype is not None and rtype != discord.MessageReferenceType.default:
        return False
    return True


def wants_attachment_lookup(content: str, message: Any) -> bool:
    """Whether a turn without its own files may look for earlier ones: it
    has words, or it is a bare reply (the reply is the pointer, ops #172).
    A sticker-only reply is a reaction, not a request about the file it
    answers, so it looks up nothing (#93)."""
    if content:
        return True
    return is_user_reply(message) and not getattr(message, "stickers", None)


async def find_reply_target_attachments(message: Any) -> List["AttachmentRef"]:
    """Attachments of the message this one replies to (ops #172).

    A Discord reply is the user pointing at one message, so no time window
    applies. Only a message in the same channel written by the requester
    counts, the same requester-only rule as history recall (P1-2). Raises
    _IneligibleReply for a reply to someone else's message with a file, or
    to another channel, so the caller recalls nothing rather than an unrelated file of
    the requester's, and likewise when the target cannot be fetched.
    """
    if not is_user_reply(message):
        return []
    ref = message.reference
    message_id = ref.message_id
    channel = _source_channel(message)
    if channel is None:
        return []
    ref_channel_id = getattr(ref, "channel_id", None)
    if ref_channel_id is not None and ref_channel_id != channel.id:
        raise _IneligibleReply()
    target = getattr(ref, "resolved", None)
    if target is None or not hasattr(target, "attachments") or not hasattr(target, "author"):
        try:
            target = await channel.fetch_message(message_id)
        except Exception as e:  # NotFound, Forbidden, HTTPException
            # The user pointed at one message; don't substitute another file.
            log.info(f"Could not fetch reply target {message_id}: {e}")
            raise _IneligibleReply()
    author = getattr(target, "author", None)
    # A forward keeps its files in message_snapshots: they still count as
    # the file the user pointed at, so recall doesn't substitute another
    # one from history (#93).
    has_files = bool(getattr(target, "attachments", None)) or any(
        getattr(snap, "attachments", None)
        for snap in (getattr(target, "message_snapshots", None) or [])
    )
    if author is None or getattr(author, "id", None) != message.author.id:
        # Pointing at someone else's file, of any type: recall nothing. A
        # reply to a message with no file (often the bot's answer) is no
        # pointer.
        if has_files:
            raise _IneligibleReply()
        return []
    refs = _attachment_refs_from(target, channel.id)
    if has_files and not refs:
        # Their own file, but not a type the bot can read: don't substitute
        # an unrelated earlier file.
        raise _IneligibleReply()
    return refs


def recall_cutoff(
    session_started_at: Optional[datetime],
    previous_conversation_ended_at: Optional[datetime] = None,
    grace_seconds: float = ATTACHMENT_RECALL_GRACE_SECONDS,
) -> Optional[datetime]:
    """The oldest time attachment recall may reach: a grace window before
    the conversation began, never before the previous conversation on the
    route ended (ops #172, P1-2)."""
    if session_started_at is None:
        return None
    cutoff = session_started_at - timedelta(seconds=max(0.0, grace_seconds))
    if previous_conversation_ended_at is not None:
        prev = previous_conversation_ended_at
        if prev.tzinfo is None:
            prev = prev.replace(tzinfo=timezone.utc)
        # Never later than the session start itself.
        cutoff = max(cutoff, min(prev, session_started_at))
    return cutoff


async def get_conversation_started_at(
    storage: Any,
    conversation_id: str,
) -> Optional[datetime]:
    """Look up the persisted start time of a conversation track.

    Uses the llm_sessions rows recorded for this conversation ID so attachment
    recall can be bounded to the active conversation instance.

    Args:
        storage: Storage instance
        conversation_id: Unique ID for the isolated conversation track

    Returns:
        Timezone-aware UTC datetime of the conversation start, or None.
    """
    try:
        async with storage.get_connection() as db:
            cur = await db.execute(
                "SELECT MIN(started_at) FROM llm_sessions WHERE conversation_id = ?",
                (conversation_id,),
            )
            row = await cur.fetchone()
        raw = row[0] if row else None
        if not raw:
            return None
        started = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        if started.tzinfo is None:
            started = started.replace(tzinfo=timezone.utc)
        return started
    except Exception as e:
        log.error(f"Error looking up conversation start for '{conversation_id}': {e}")
        return None


async def get_referenced_attachments(
    message: discord.Message,
    storage: Any = None,
    max_attachments: int = 5,
    search_limit: int = 50,
    conversation_id: str | None = None,
    session_started_at: Optional[datetime] = None,
    previous_conversation_ended_at: Optional[datetime] = None,
) -> Tuple[List[AttachmentRef], bool]:
    """
    Get attachments that user is likely referencing in their message.

    This is the main entry point for attachment memory. It:
    1. Checks if the message references previous attachments
    2. Searches appropriate scope (channel or cross-channel)
    3. Returns found attachments

    Args:
        message: The Discord message to analyze
        storage: Optional storage instance for additional context
        max_attachments: Maximum attachments to return
        search_limit: How many messages to search
        conversation_id: Unique ID for isolated conversation track
        session_started_at: Start of the active conversation; attachments older
            than this are not recalled. Falls back to the persisted conversation
            start when not provided. Recall may reach
            ATTACHMENT_RECALL_GRACE_SECONDS before it.
        previous_conversation_ended_at: When the requester's previous
            conversation on this route ended; the grace window never reaches
            past it.

    Returns:
        Tuple of (list of AttachmentRef, bool indicating cross-channel search was used)
    """
    content = message.content or ""

    # Check if message already has attachments - no need to search
    if message.attachments:
        return [], False

    # In a server the bot reads history with its own permissions, so the
    # requester must be able to read it too: in a drop box channel (post but
    # no history) a member gets nothing back (ops #179).
    # A server channel whose server is not cached arrives with no guild but
    # a guild_id: it cannot be checked, so nothing is recalled (PR 106
    # security review).
    if getattr(message, "guild", None) is None and getattr(
        getattr(message, "channel", None), "guild_id", None
    ) is not None:
        log.info("Server not cached for this message; recalling nothing")
        return [], False
    if getattr(message, "guild", None) is not None:
        author = getattr(message, "author", None)
        source = _source_channel(message)
        if (
            not isinstance(author, discord.Member)
            or source is None
            or not _requester_can_read(message.guild, source, author, _posted_in(message))
        ):
            log.info(f"Requester {getattr(author, 'id', '?')} cannot read history here; recalling nothing")
            return [], False

    # A reply to the requester's own message with a file: that file, however
    # old, whatever the wording (ops #172).
    try:
        reply_refs = await find_reply_target_attachments(message)
    except _IneligibleReply:
        log.info(f"Reply target for {message.author.id} is not theirs; recalling nothing")
        return [], False
    if reply_refs:
        log.info(
            f"Using {len(reply_refs)} attachment(s) from the replied-to message "
            f"for {message.author.id} (conv={conversation_id})"
        )
        return _recheck(message, reply_refs[:max_attachments]), False

    # Check if message explicitly references a previous attachment
    explicit_reference = message_references_attachment(content)

    # Check if message is a short continuation (like "1", "yes", "do it")
    continuation = is_continuation_message(content)

    if not explicit_reference and not continuation:
        return [], False

    if explicit_reference:
        log.info(f"Detected explicit attachment reference in message from {message.author.id} (conv={conversation_id})")
    else:
        log.info(f"Detected continuation message from {message.author.id}: '{content[:30]}' (conv={conversation_id})")

    # ── Session boundary ────────────────────────────────────────────────
    # Bound recall to the active conversation so "that image" can never pull
    # a file from an older conversation on the same route.
    # A short grace window before the start catches an image posted just
    # before the user mentioned the bot (ops #172), capped at the end of the
    # previous conversation.
    started = session_started_at
    if started is None and storage is not None and conversation_id:
        started = await get_conversation_started_at(storage, conversation_id)
    since = recall_cutoff(started, previous_conversation_ended_at)

    # ── Continuation pre-check ──────────────────────────────────────────
    # For short continuation messages ("yes", "ok", "1"), only proceed if
    # there are actual attachments in the very recent messages.
    if continuation and not explicit_reference:
        has_nearby = await _has_recent_attachments(_source_channel(message), since=since)
        if not has_nearby:
            log.info(
                f"Continuation pre-check: no attachments in last "
                f"{CONTINUATION_PRE_CHECK_LIMIT} messages, skipping search"
            )
            return [], False

    # Determine search scope
    cross_channel = wants_cross_channel_search(content) and message.guild is not None

    if cross_channel and message.guild:
        # Explicit "search everywhere" request — user-scoped and permission
        # checked in find_attachments_cross_channel, not session-bounded.
        log.info(f"Performing cross-channel attachment search for user {message.author.id}")
        private_ids = await _private_channel_ids(storage)
        # The channel the user posted in: under thread_on_address that is
        # the parent, not the new thread (PR 106 review).
        here = _source_channel(message) or message.channel
        # Inside a thread, its parent is the current channel: a thread of a
        # private channel keeps that channel (PR 106 council review).
        here_id = here.parent_id if isinstance(here, discord.Thread) else here.id
        attachments = [] if private_ids is None else await find_attachments_cross_channel(
            message.guild,
            message.author.id,
            here_id,
            limit_per_channel=search_limit // 3,
            max_attachments=max_attachments,
            requester=message.author,
            private_channel_ids=private_ids,
        )
    else:
        # Continuation or explicit reference: only the requester's own
        # attachments, within the active conversation window.
        if continuation:
            log.info("Searching recent conversation for attachments (continuation mode)")
        attachments = await find_recent_attachments(
            _source_channel(message),
            message.author.id,
            limit=search_limit,
            max_attachments=max_attachments,
            since=since,
        )

    if attachments:
        log.info(f"Found {len(attachments)} referenced attachment(s) for user {message.author.id}")
        for att in attachments:
            log.debug(f"  - {att.filename} from message {att.message_id}")
    else:
        log.info(f"No attachments found in history for user {message.author.id}")

    return _recheck(message, attachments), cross_channel
