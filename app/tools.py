"""Tool calling support for LLM chatbots.

Provides universal web search via third-party APIs (Serper, Bing, etc.)
that work with any LLM model.

Also supports file generation via create_file tool and GitHub repository access.
"""
from __future__ import annotations
import asyncio
import contextvars
import hashlib
import json
import logging
import os
import re
import time
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from app.errors import UserFacingError, safe_error_text
from app.repo_cache import RepoCacheManager
from app.repo_security import RepoSecurityFilter
from app.retrieval_service import RetrievalService, RetrievalContext, SearchResult

from app.tool_pipeline import ToolContext, ToolRegistry, ToolResult

from app.github_issues import label_choices_text, resolve_labels
from app.report_interview import report_category

log = logging.getLogger("llm.tools")

# SQLite path used by tool handlers; set from the app config at bot startup so
# a custom app.db_path doesn't silently fail-closed repo tools. Env var is the
# fallback for standalone/script use.
_default_db_path: Optional[str] = None


def configure_db_path(db_path: str) -> None:
    global _default_db_path
    _default_db_path = db_path


def _resolve_db_path() -> str:
    return _default_db_path or os.getenv("DB_PATH", "bbs_app.sqlite3")


# Whether the bot's slash commands are offered in direct messages: False when
# they are registered in one server only (command_scope "guild" with a
# guild_id, see BBSBot.setup_hook). Under global scope a global row is
# re-indexed and granted from a direct message; under guild scope, in the
# server where the commands are registered (#132 review, rb-0118).
_dm_commands_available: bool = True


def configure_command_scope(scope: Optional[str], guild_id: Any) -> None:
    """Record the command registration mode (set by BBSBot.setup_hook)."""
    global _dm_commands_available
    _dm_commands_available = not (
        (scope or "guild").lower() == "guild" and bool(guild_id)
    )


# Under guild scope a direct message offers no commands, so advice for a
# global row points at a server instead: `/repo index` there creates that
# server's own row, which every lookup in that server prefers to the global
# one (the server row is read first; get_repository_by_url matches guild_id
# exactly). `/repo remove` in a server never reaches the global row, so the
# advice does not name it (#132 review 7568471620, runbook rb-0118).
_SERVER_COPY_NOTE = (
    "(it is a global index, shared by every server; this gives that server its own index, "
    "which it then uses instead of the shared one, so ask again in that server: "
    "a direct message still reads the shared one)"
)


async def _resolve_member(guild, user_id):
    """Resolve a guild member, falling back to an API fetch when the member
    cache is cold. Returns None (fail closed) when the member can't be found."""
    if not guild or not user_id:
        return None
    member = guild.get_member(user_id)
    if member is not None:
        return member
    try:
        return await guild.fetch_member(user_id)
    except Exception:
        return None


async def _ctx_requester(ctx: Any):
    """The requester's roles and channel for a repository tool call, read
    live from Discord, so role and channel grants can match (ops #140).
    None when the call has no Discord channel: only a user grant applies."""
    channel = getattr(ctx, "discord_channel", None)
    user_id = getattr(ctx, "user_id", None)
    if channel is None or user_id is None:
        return None
    from app.repo_access import requester_from_channel

    return await requester_from_channel(channel, user_id)


# Shared security filter for repository tool output (redaction + query policy)
_repo_security_filter = RepoSecurityFilter()

# Bot IDs allowed to interact with ChatMaster (mirrors discord_client.ALLOWED_BOT_IDS)
ALLOWED_BOT_IDS: set[int] = {
    1492196268208816378,  # Hermes
}

# Global cache manager instance
_cache_manager: Optional[RepoCacheManager] = None

# Attachment content cache for lazy loading
# Key: (channel_id, filename, owner, source_channel_id) -> (file_data,
# mime_type, timestamp, source_channel_id, owner_id, recalled, copy_id).
# The source is part of
# the key, so one member's posted file and their recalled file of the same
# name are two entries (ops #180). A cached file is readable only by the member
# whose turn cached it (ops #179): the channel may be post-only, and anyone
# else who asks about the file goes through recall and its permission checks
# on their own turn. Only an entry with no owner, posted in this channel, is
# shared (callers that predate owners).
_attachment_cache: Dict[
    Tuple[int, str, Optional[int], int], Tuple[bytes, str, float, int, Optional[int], bool, str]
] = {}
ATTACHMENT_CACHE_TTL = 300  # 5 minutes
# Most characters one read_attachment_content call returns (about 15k tokens).
ATTACHMENT_READ_MAX_CHARS = 60_000


def forget_attachment_owner(owner_id: int) -> int:
    """Drop the cached files a member brought (/privacy delete, ops #182).
    Returns how many were dropped."""
    gone = [k for k, v in _attachment_cache.items()
            if v[4] is not None and int(v[4]) == int(owner_id)]
    for k in gone:
        _attachment_cache.pop(k, None)
    return len(gone)


def get_cache_manager() -> RepoCacheManager:
    """Get or create the global cache manager instance."""
    global _cache_manager
    if _cache_manager is None:
        # Load config from environment or use defaults
        cache_dir = os.getenv("REPO_CACHE_DIR", ".repo_cache")
        cache_ttl = int(os.getenv("REPO_CACHE_TTL_SECONDS", "3600"))
        _cache_manager = RepoCacheManager(cache_dir=cache_dir, default_ttl_seconds=cache_ttl)
    return _cache_manager


def cache_attachment(
    channel_id: int, filename: str, file_data: bytes, mime_type: str,
    source_channel_id: Optional[int] = None, owner_id: Optional[int] = None,
    recalled: bool = False,
) -> None:
    """Cache attachment data for later retrieval by LLM tool.
    ``source_channel_id`` is where the file was posted (default: this
    channel); ``owner_id`` is who brought it here. ``recalled`` marks a file
    found in message history rather than uploaded this turn: its owner
    reads it only while they can still read its source (PR 108 review)."""
    global _attachment_cache
    from app import privacy_gate

    if owner_id is not None and privacy_gate.deleted_since_turn(owner_id):
        # The owner ran /privacy delete during this turn (PR 119 council).
        return
    # Clean up expired entries (lazy cleanup)
    now = time.time()
    expired = [k for k, v in _attachment_cache.items() if now - v[2] > ATTACHMENT_CACHE_TTL]
    for k in expired:
        del _attachment_cache[k]

    source = channel_id if source_channel_id is None else source_channel_id
    if source != channel_id and owner_id is None:
        # A file from another channel with no owner could only be shared or
        # unreadable: keep it out of the cache (PR 106 council review).
        log.warning(f"Not caching {filename}: recalled from another channel without an owner")
        return
    recalled = bool(recalled) or source != channel_id
    # The copy id is computed once here, not on every continued read (#100).
    _attachment_cache[(channel_id, filename, owner_id, source)] = (
        file_data, mime_type, now, source, owner_id, recalled,
        attachment_copy_id(file_data),
    )
    log.debug(f"Cached attachment {filename} for channel {channel_id} ({len(file_data)} bytes)")


def _cache_entry_visible(
    entry: tuple, channel_id: int, reader_id: Optional[int],
    can_read_here: Optional[Callable[[int], bool]] = None,
    home_ids: Optional[Set[int]] = None,
    can_read_source: Optional[Callable[[int, int], bool]] = None,
) -> bool:
    """Who may read a cached file (ops #179, PR 106 security review):
    - the member whose turn cached it; for a file recalled from another
      channel, only while they can still read that channel
      (``can_read_source``, ops #180);
    - for a file posted in this channel, anyone who can read this channel's
      history now (``can_read_here``), so a shared thread keeps working but
      a post-only channel does not hand files to members without history;
    - an entry with no owner, posted here (callers that predate owners).
    ``home_ids`` are other channels that count as this one: a thread's
    parent, so a file recalled from the parent into a thread opened for the
    reply is shared in that thread like a file posted there (ops #180)."""
    source, owner = entry[3], entry[4]
    recalled = entry[5] if len(entry) > 5 else source != channel_id
    posted_here = source == channel_id or (home_ids is not None and source in home_ids)
    if owner is not None and reader_id is not None and reader_id == owner:
        if not recalled:
            return True
        # A recalled file, from this channel, a thread's parent or elsewhere:
        # its owner must still read the source now; with no check, nothing
        # (PR 108 review).
        return can_read_source is not None and bool(can_read_source(source, reader_id))
    if not posted_here:
        return False
    if owner is None:
        return True
    return reader_id is not None and can_read_here is not None and bool(can_read_here(reader_id))


def _visible_entries(channel_id, reader_id, can_read_here, filename=None,
                     home_ids=None, can_read_source=None):
    now = time.time()
    for key, entry in list(_attachment_cache.items()):
        cid, fn = key[0], key[1]
        if cid != channel_id or (filename is not None and fn != filename):
            continue
        if now - entry[2] > ATTACHMENT_CACHE_TTL:
            del _attachment_cache[key]
        elif _cache_entry_visible(
            entry, channel_id, reader_id, can_read_here, home_ids, can_read_source
        ):
            yield fn, entry


def attachment_copy_id(file_data: bytes) -> str:
    """A short id for one copy of a cached file, by its content. A read cut
    in parts names it, so the next part comes from the same copy even when
    another file of that name is cached meanwhile (#100)."""
    return hashlib.sha256(file_data).hexdigest()[:12]


def _entry_copy_id(entry: tuple) -> str:
    return entry[6] if len(entry) > 6 else attachment_copy_id(entry[0])


_COPY_ID_RE = re.compile(r"[0-9a-f]{12}")


def _normalize_copy_id(copy: Any) -> Optional[str]:
    """The copy id in a tool argument, tolerating the punctuation a model
    may carry over from the cut note (``abc123def456.``); None when absent.
    Anything else is kept as given, so it matches no copy (#100)."""
    if copy is None:
        return None
    text = str(copy).strip().lower()
    if not text:
        return None
    found = _COPY_ID_RE.search(text)
    return found.group(0) if found else text


def get_cached_attachment(
    channel_id: int, filename: str, reader_id: Optional[int] = None,
    can_read_here: Optional[Callable[[int], bool]] = None,
    home_ids: Optional[Set[int]] = None,
    can_read_source: Optional[Callable[[int, int], bool]] = None,
    copy: Optional[str] = None,
) -> Optional[Tuple[bytes, str]]:
    """Retrieve cached attachment data the reader may see: the newest copy
    of that name they may read, so an old recalled copy never hides a file
    uploaded since (PR 106 council review). With ``copy``, only the copy with
    that id (``attachment_copy_id``), or None when the reader can no longer
    see it (#100)."""
    best = _newest_visible_entry(
        channel_id, filename, reader_id, can_read_here, home_ids, can_read_source, copy
    )
    return (best[0], best[1]) if best else None


def _newest_visible_entry(channel_id, filename, reader_id, can_read_here, home_ids,
                          can_read_source, copy=None):
    best = None
    for _, entry in _visible_entries(
        channel_id, reader_id, can_read_here, filename, home_ids, can_read_source
    ):
        if copy is not None and _entry_copy_id(entry) != copy:
            continue
        if best is None or entry[2] > best[2] or (
            entry[2] == best[2] and entry[4] == reader_id
        ):
            best = entry
    return best


def _entry_still_visible(entry, channel_id, reader_id, can_read_here, home_ids, can_read_source) -> bool:
    """The entry that was read is unexpired and still visible to the reader
    now. A refresh of its cache slot is not a revocation, so the check is
    on the entry itself, not on its place in the cache (PR 108 review)."""
    if time.time() - entry[2] > ATTACHMENT_CACHE_TTL:
        return False
    return _cache_entry_visible(entry, channel_id, reader_id, can_read_here, home_ids, can_read_source)


def list_cached_attachments(
    channel_id: int, reader_id: Optional[int] = None,
    can_read_here: Optional[Callable[[int], bool]] = None,
    home_ids: Optional[Set[int]] = None,
    can_read_source: Optional[Callable[[int, int], bool]] = None,
) -> List[str]:
    """List filenames of cached attachments for a channel that the reader
    may see."""
    return sorted({
        fn for fn, _ in _visible_entries(
            channel_id, reader_id, can_read_here, None, home_ids, can_read_source
        )
    })


def channel_home_ids(channel: Any) -> Set[int]:
    """Channels whose files count as posted in ``channel``: a thread's
    parent (ops #180). Empty for anything else."""
    import discord

    parent_id = getattr(channel, "parent_id", None)
    if isinstance(channel, discord.Thread) and parent_id:
        return {parent_id}
    return set()


def channel_source_reader(
    channel: Any, poster_id: Optional[int] = None,
) -> Optional[Callable[[int, int], bool]]:
    """A check that a user can still read a recalled file's source channel
    now (ops #180): a current member of this channel's server with View
    Channel and Read Message History there. A source the server no longer
    has, or a user who left, reads nothing; so does an archived thread
    that is not in the cache, and a private thread whose member cache does
    not list the user (both fail closed). None outside a server."""
    if channel is None:
        return None
    guild = getattr(channel, "guild", None)
    if guild is None:
        if getattr(channel, "guild_id", None) is not None:
            return None  # a server channel whose server is not cached
        # A DM holds only its participants, and recall there reads only it.
        here = getattr(channel, "id", None)
        return lambda source_id, uid: source_id == here
    from app.attachment_memory import _can_read_history

    def can_read(source_id: int, uid: int) -> bool:
        try:
            getter = getattr(guild, "get_channel_or_thread", None) or guild.get_channel
            # This turn's poster belongs to the channel they posted in, a
            # private thread included, whatever the partial member cache
            # says (PR 108 review).
            member_of = (
                {channel.id} if poster_id is not None and uid == poster_id
                and source_id == getattr(channel, "id", None) else ()
            )
            return _can_read_history(getter(source_id), guild.get_member(uid), member_of)
        except Exception:
            log.warning("Could not check a recalled file's source channel", exc_info=True)
            return False

    return can_read


def channel_history_reader(
    channel: Any, poster_id: Optional[int] = None,
) -> Optional[Callable[[int], bool]]:
    """A check that a user can read this channel's history now: a guild
    member with View Channel and Read Message History, and in a private
    thread a member of it (ops #180). ``poster_id`` posted this turn's
    message here, which proves their membership. A channel outside a server
    (a DM) holds only its participants. None if there is no channel."""
    if channel is None:
        return None
    guild = getattr(channel, "guild", None)
    if guild is None:
        if getattr(channel, "guild_id", None) is not None:
            return None  # a server channel whose server is not cached
        return lambda uid: True
    if not callable(getattr(channel, "permissions_for", None)):
        # A PartialMessageable (uncached thread) cannot be checked: only the
        # owner reads (PR 106 security review).
        return None

    from app.attachment_memory import _can_read_history

    def can_read(uid: int) -> bool:
        try:
            member = guild.get_member(uid)
            if member is None:
                return False
            member_of = {channel.id} if poster_id is not None and uid == poster_id else ()
            return _can_read_history(channel, member, member_of)
        except Exception:
            log.warning("Could not check channel history access", exc_info=True)
            return False

    return can_read


def _attachment_text(
    filename: str,
    file_data: bytes,
    mime_type: str,
    need_line: int = 1,
    need_chars: int = 0,
    end_line: Optional[int] = None,
) -> Tuple[str, str]:
    """Text of one cached attachment and a note ("" unless the text is
    partial). Raises ToolExecutionError for a file that cannot be read as
    text; raw binary is never returned.

    Runs in a worker thread: it touches no shared state. A PDF is extracted
    only until it holds line ``need_line`` and then either ``end_line`` or
    ``need_chars`` characters past ``need_line``, whichever comes first, so a
    huge PDF is not parsed in full on every read.
    """
    mime_lower = (mime_type or "").split(";", 1)[0].strip().lower()

    if mime_lower in (
        'application/vnd.oasis.opendocument.text',
        'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
    ):
        from app.image_utils import (
            _unreadable_document_reason,
            extract_docx_text,
            extract_odt_text,
        )
        extract = (
            extract_odt_text if mime_lower == 'application/vnd.oasis.opendocument.text'
            else extract_docx_text
        )
        try:
            return extract(file_data), ""
        except Exception as e:
            reason = _unreadable_document_reason(e)
            log.warning("Attachment %s could not be read: %s", filename, reason)
            raise ToolExecutionError(
                f"This file cannot be read: {reason}. Reading it again will fail the "
                f"same way. Ask the user for a different copy: re-saved, or exported "
                f"as PDF or plain text."
            ) from e

    if mime_lower == 'application/pdf':
        # Parsed in a separate, memory-capped process with a time limit
        # (app/pdf_guard.py): a hostile file cannot exhaust the bot's memory
        # or crash it. This function already runs in a worker thread.
        from app.pdf_guard import MAX_PDF_TEXT_CHARS, PdfRefused, extract_pdf_text
        try:
            result = extract_pdf_text(
                file_data, need_line=need_line, need_chars=need_chars, end_line=end_line,
            )
        except PdfRefused as refused:
            log.warning("PDF attachment %s was not read: %s", filename, refused.kind)
            if refused.retry or refused.kind == "unavailable":
                raise ToolExecutionError(
                    f"This PDF was not read: {refused.user_reason}. Tell the user so."
                ) from None
            raise ToolExecutionError(
                f"This PDF cannot be read: {refused.user_reason}. Reading it again will "
                f"fail the same way. Tell the user so, and ask for a smaller or simpler "
                f"copy, or the text pasted or saved as plain text."
            ) from None
        pages: List[str] = [f"--- Page {n} ---\n{t}" for n, t in result.pages]
        total_pages = result.total_pages
        stopped_after = result.stopped_after
        if not pages:
            raise ToolExecutionError(
                "This PDF has no text layer (it may be scanned images), so there is "
                "no text to read. Ask the user for a text version."
            )
        if result.limit_reached:
            # The bot's text limit ended the read: a later start_line cannot
            # reach past it, so do not promise that (PR council).
            note = (
                f"PDF text stops at page {stopped_after} of {total_pages}: the bot "
                f"reads at most the first {MAX_PDF_TEXT_CHARS:,} characters of a PDF, "
                f"so text after that point cannot be read. Tell the user if they "
                f"asked about later pages"
            )
        elif stopped_after:
            note = (
                f"PDF text read through page {stopped_after} of {total_pages}; later "
                f"pages are read when a later start_line asks for them"
            )
        else:
            note = ""
        return "\n\n".join(pages), note

    textual = (
        mime_lower.startswith('text/')
        or mime_lower in ('application/json', 'application/xml')
    )
    if textual:
        try:
            return file_data.decode('utf-8'), ""
        except UnicodeDecodeError:
            # A text file in a legacy encoding; latin-1 maps every byte.
            return file_data.decode('latin-1'), ""

    # Any other type is read only if it is clean UTF-8 text (source files
    # often arrive as application/octet-stream); binary is refused.
    try:
        content = file_data.decode('utf-8')
    except UnicodeDecodeError:
        content = None
    if content is None or '\x00' in content:
        raise ToolExecutionError(
            f"File '{filename}' ({mime_type or 'unknown type'}) is binary and cannot "
            f"be read as text."
        )
    return content, ""


def _fence_for(content: str) -> str:
    """A backtick fence longer than any run of backticks inside ``content``."""
    longest = max((len(m) for m in re.findall(r"`+", content)), default=0)
    return "`" * max(3, longest + 1)


def _parse_line_range(start_line: Any, end_line: Any) -> Tuple[Optional[int], Optional[int]]:
    """Validated 1-based bounds; None means the bound was left out."""
    try:
        first = int(start_line) if start_line is not None else None
        last = int(end_line) if end_line is not None else None
    except (TypeError, ValueError):
        raise ToolExecutionError("start_line and end_line must be whole numbers.")
    if (first is not None and first < 1) or (last is not None and last < 1):
        raise ToolExecutionError("start_line and end_line must be 1 or more.")
    if first is not None and last is not None and last < first:
        raise ToolExecutionError(
            f"end_line ({last}) must be greater than or equal to start_line ({first})."
        )
    return first, last


async def read_cached_attachment_text(
    channel_id: int,
    filename: str,
    start_line: Optional[int] = None,
    end_line: Optional[int] = None,
    start_char: Optional[int] = None,
    reader_id: Optional[int] = None,
    can_read_here: Optional[Callable[[int], bool]] = None,
    home_ids: Optional[Set[int]] = None,
    can_read_source: Optional[Callable[[int, int], bool]] = None,
    copy: Optional[str] = None,
) -> str:
    """Full text of an attachment cached for this channel, optionally a line
    range. ``start_char`` skips that many characters of the first line, so a
    read can resume inside a line longer than one read's cap. ``copy`` (from
    a cut read's note) keeps a continuation on the copy it started on (#100). Shared by the pipeline tool and the legacy ``execute_tool`` branch.

    The cache lookup runs on the event loop (the cache is a plain dict that
    cache_attachment() also changes there); only extraction runs in a worker
    thread. Raises ToolExecutionError when the file is not cached or cannot be
    read as text. An ODT/DOCX that cannot be read says so in the same words as
    its preview, because reading it again fails the same way (ops #136).
    """
    first, last = _parse_line_range(start_line, end_line)
    try:
        skip = int(start_char) if start_char is not None else 0
    except (TypeError, ValueError):
        raise ToolExecutionError("start_char must be a whole number.")
    if skip < 0:
        raise ToolExecutionError("start_char must be 0 or more.")

    copy = _normalize_copy_id(copy)
    entry = _newest_visible_entry(
        channel_id, filename, reader_id, can_read_here, home_ids, can_read_source, copy
    )
    if not entry and copy is not None:
        raise ToolExecutionError(
            f"The copy of '{filename}' this read started on is no longer available. "
            "Read the file again from the start, without copy."
        )
    if not entry:
        available = list_cached_attachments(
            channel_id, reader_id, can_read_here, home_ids, can_read_source
        )
        if available:
            raise ToolExecutionError(
                f"File '{filename}' not found in cache. Available files: {', '.join(available)}"
            )
        raise ToolExecutionError(
            f"File '{filename}' not found. No attachments are cached for this channel "
            f"(they are kept for {ATTACHMENT_CACHE_TTL // 60} minutes after upload)."
        )

    file_data, mime_type = entry[0], entry[1]
    need_line = first or 1

    def _still_readable() -> bool:
        return _entry_still_visible(
            entry, channel_id, reader_id, can_read_here, home_ids, can_read_source
        )

    # Access can be taken away while the text is extracted: check the same
    # entry again before anything read from the file, an error included,
    # goes back (PR 108 review). Cancellation passes through untouched.
    try:
        content, partial_note = await asyncio.to_thread(
            _attachment_text, filename, file_data, mime_type,
            need_line, skip + ATTACHMENT_READ_MAX_CHARS, last,
        )
    except Exception:
        if not _still_readable():
            raise ToolExecutionError(f"File '{filename}' is no longer available.") from None
        raise
    if not _still_readable():
        raise ToolExecutionError(f"File '{filename}' is no longer available.")

    lines = content.split('\n')
    total_lines = len(lines)
    start_idx = 0
    if first or last or skip:
        if (first or 1) > total_lines:
            raise ToolExecutionError(
                f"start_line {first} is past the end: the text has {total_lines} lines"
                + (f" so far ({partial_note})." if partial_note else ".")
            )
        start_idx = (first or 1) - 1
        end_idx = min(total_lines, last or total_lines)
        selected = lines[start_idx:end_idx]
        if skip:
            if skip >= len(selected[0]):
                raise ToolExecutionError(
                    f"start_char {skip} is past the end of line {start_idx + 1} "
                    f"({len(selected[0])} characters)."
                )
            selected[0] = selected[0][skip:]
        content = '\n'.join(selected)
        line_info = f" (lines {start_idx + 1}-{end_idx} of {total_lines})"
        if skip:
            line_info += f" from character {skip} of line {start_idx + 1}"
    else:
        line_info = ""
    if partial_note:
        line_info += f" [{partial_note}]"

    note = ""
    if len(content) > ATTACHMENT_READ_MAX_CHARS:
        # One read must not flood the model's context; the rest stays
        # reachable through start_line/end_line. Line numbers are the file's.
        content = content[:ATTACHMENT_READ_MAX_CHARS]
        newlines = content.count('\n')
        next_line = start_idx + newlines + 1  # the line the cut falls in
        # Characters of that line already shown (plus any skipped before).
        shown_of_line = len(content) - (content.rfind('\n') + 1)
        if newlines == 0:
            shown_of_line += skip
        if shown_of_line >= len(lines[next_line - 1]):
            # The cut fell exactly at the end of a line: resume at the next.
            next_line += 1
            shown_of_line = 0
        resume = f"start_line={next_line}"
        if shown_of_line:
            resume += f" and start_char={shown_of_line}"
        resume += f" and copy={_entry_copy_id(entry)}"
        note = (
            f"\n[... cut at {ATTACHMENT_READ_MAX_CHARS:,} characters, in line "
            f"{next_line} of {total_lines}. Continue with {resume}"
            + (f" (and end_line={last})" if last else "")
            + ".]"
        )

    log.info("Read attachment: %s%s (%d chars)", filename, line_info, len(content))
    fence = _fence_for(content)
    return f"📄 **Full content of {filename}**{line_info}:\n{fence}\n{content}\n{fence}{note}"


class ToolExecutionError(UserFacingError):
    """Raised when a tool fails to execute. Its message goes back to the
    model, which may repeat it in a reply, so it never carries another
    exception's text (#142)."""


class FileGenerationRequest:
    """Container for file generation requests from LLM."""
    def __init__(self, filename: str, content: str, description: str = ""):
        self.filename = filename
        self.content = content
        self.description = description


class ChannelSearchRequest:
    """Container for channel message search requests that need Discord context."""
    def __init__(self, query: str, scope: str = "current_channel",
                 from_user: str | None = None, max_results: int = 10,
                 since_date: str | None = None, until_date: str | None = None,
                 channel_name: str | None = None,
                 search_type: str = "keyword"):
        self.query = query  # Can be "*" to match all messages
        self.scope = scope  # "current_channel", "all_channels", or "specific"
        self.from_user = from_user
        self.max_results = min(max_results, 50)  # Cap at 50 for date-based retrieval
        self.since_date = since_date  # ISO date string like "2025-12-25"
        self.until_date = until_date  # ISO date string upper bound
        self.channel_name = channel_name  # Specific channel name to search
        self.search_type = search_type  # "keyword" or "semantic" (prep for Phase 3)


_REPORT_LABEL_CHOICES = label_choices_text()


class ReportCreationRequest:
    """Container for report creation requests that need Discord context (guild_id, user_id)."""
    def __init__(self, project: str, category: str, title: str, details: str,
                 extra_labels: list[str] | None = None):
        self.project = project  # Project/repo display name (e.g., "ImageAI", "ChatMaster")
        # "error" or "suggestion"; anything else becomes "suggestion".
        self.category = report_category(category)
        self.title = title[:200]  # Truncate to 200 chars
        self.details = details[:3000]  # Truncate to 3000 chars
        # Optional user-selected labels (e.g., priority). The model supplies
        # these: keep only labels a user may pick, so a typo or an internal
        # label ("test", "wontfix") is never created or applied.
        self.extra_labels = resolve_labels(extra_labels) or None


async def web_search(query: str, max_results: int = 3) -> List[str]:
    """Perform web search using Serper API and return text snippets.

    Args:
        query: Search query
        max_results: Maximum number of results to return

    Returns:
        List of text snippets from search results

    Raises:
        ToolExecutionError: If search fails
    """
    import aiohttp

    api_key = os.getenv("SERPER_API_KEY")
    if not api_key:
        raise ToolExecutionError("SERPER_API_KEY not configured")

    url = "https://google.serper.dev/search"
    headers = {
        "X-API-KEY": api_key,
        "Content-Type": "application/json"
    }
    payload = {
        "q": query,
        "num": max_results
    }

    try:
        async with aiohttp.ClientSession() as session:
            async with session.post(url, json=payload, headers=headers) as response:
                response.raise_for_status()
                data = await response.json()

        snippets = []
        for item in data.get("organic", [])[:max_results]:
            title = item.get("title", "")
            snippet = item.get("snippet", "")
            link = item.get("link", "")
            if title and snippet:
                snippets.append(f"**{title}**\n{snippet}\nSource: {link}")

        return snippets
    except Exception as e:
        log.error("Web search failed: %s", e, exc_info=True)
        raise ToolExecutionError(f"Search failed ({type(e).__name__}).")


def validate_repo_url(repo_url: str) -> tuple[str, str]:
    """Validate and parse GitHub repository URL.

    Args:
        repo_url: Repository URL in format 'https://github.com/owner/repo' or 'owner/repo'

    Returns:
        Tuple of (owner, repo) strings

    Raises:
        ToolExecutionError: If URL format is invalid
    """
    import re

    # Support both full URLs and short format. Match the scheme, not an
    # "http" prefix: an owner may be named "http-tools".
    if re.match(r"https?://", repo_url, re.IGNORECASE):
        # The whole URL: owner/repo with an optional trailing slash, never a
        # subpage such as /tree/main (#132 review).
        match = re.fullmatch(r"https?://github\.com/([^/]+)/([^/]+?)/?", repo_url, re.IGNORECASE)
        if not match:
            raise ToolExecutionError("Invalid GitHub repository URL format")
        owner, repo = match.groups()
    else:
        # Support 'owner/repo' format
        parts = repo_url.split("/")
        if len(parts) != 2:
            raise ToolExecutionError("Repository must be in format 'owner/repo' or full GitHub URL")
        owner, repo = parts

    # Clean up repo name
    repo = repo.removesuffix('.git')

    # Validate owner and repo names
    # The message never repeats the input: it reaches the model and users,
    # and a pasted URL can carry a token (#142).
    if not re.fullmatch(r'[a-zA-Z0-9_.-]+', owner):
        raise ToolExecutionError(
            "Invalid repository owner: GitHub owner names use letters, digits and hyphens.")
    if not re.fullmatch(r'[a-zA-Z0-9_.-]+', repo):
        raise ToolExecutionError(
            "Invalid repository name: use owner/repo or https://github.com/owner/repo.")

    return owner, repo


def _repo_is_restricted(repo_info: Dict[str, Any]) -> bool:
    """True when a repo row needs a per-user ACL entry (not verified public)."""
    return bool(repo_info.get("is_private")) or repo_info.get("access_level") != "public"


# While a repository tool runs, every registry row its authorization reached
# is noted here (True for a verified public row), so the tool result can say
# whether it read public repositories only.
_repo_reads: contextvars.ContextVar[Optional[List[bool]]] = contextvars.ContextVar(
    "repo_reads", default=None)

# Issue 42: the turn's restricted-repository marks (see app.repo_access).
from app.repo_access import _restricted_reads  # noqa: E402


def track_restricted_reads(marks: Optional[set]) -> contextvars.Token:
    """Send this context's restricted-repository reads into ``marks``. The
    returned token undoes it (``_restricted_reads.reset(token)``)."""
    return _restricted_reads.set(marks)


# ToolResult.metadata key: the call succeeded and read verified public
# repositories only. A chat report may then still be filed publicly.
PUBLIC_REPO_READ = "public_repo_read"


def _transient_failure(cause: Optional[BaseException]) -> bool:
    """A timeout or lost connection, which the same turn may try again
    (ops #157). aiohttp's connection errors are not ConnectionError
    subclasses, so they are named here."""
    import aiohttp

    return isinstance(cause, (TimeoutError, ConnectionError, aiohttp.ClientConnectionError))


async def _repo_tool_result(call) -> ToolResult:
    """Run one repository tool call and say whether it read only public
    repositories. A failed call, or one that reached a restricted row
    (allowed or denied), is not a public read."""
    marks: List[bool] = []
    token = _repo_reads.set(marks)
    try:
        content = await call
    except ToolExecutionError as exc:
        # A timeout or lost connection underneath may be tried again in the
        # same turn (ops #157).
        return ToolResult(
            content=str(exc), status="error",
            retryable=_transient_failure(exc.__cause__),
        )
    finally:
        _repo_reads.reset(token)
    return ToolResult(
        content=content, status="success",
        metadata={PUBLIC_REPO_READ: bool(marks) and all(marks)},
    )


def _shared_cache_ok(repo_info: Dict[str, Any]) -> bool:
    """True when results for this repo may go in, and come from, the shared
    cache. That cache is keyed by owner/repo only, so content fetched while a
    row needs a per-user grant must never land there: it would be served to
    everyone once the row is public (#128)."""
    # A public row with no recorded GitHub id cannot pass the fresh check a
    # cache hit needs (_confirm_still_public), so its reads go to GitHub
    # live and are not cached (#132 review).
    return not _repo_is_restricted(repo_info) and _recorded_github_id(repo_info) is not None


# The largest file a line-range read may come from: GitHub's contents API
# returns a file's content inline only up to 1 MB. The per-read limit
# (MAX_FILE_SIZE_KB) still applies to the lines returned (ops issue 160).
MAX_RANGED_FILE_KB = 1024


def _whole_file_too_large(size_kb: float, max_kb: int) -> str:
    return (
        f"File too large to read whole: {size_kb:.1f}KB (max {max_kb}KB per read). "
        "Read it in parts with line_start and line_end."
    )


def _check_read_size(text: str, max_kb: int, *, ranged: bool) -> None:
    """Refuse a read whose text is over the per-read limit."""
    size_kb = len(text.encode("utf-8")) / 1024
    if size_kb <= max_kb:
        return
    if ranged:
        raise ToolExecutionError(
            f"Those lines are {size_kb:.1f}KB (max {max_kb}KB per read). "
            "Ask for fewer lines."
        )
    raise ToolExecutionError(_whole_file_too_large(size_kb, max_kb))


def _numbered_file_slice(text: str, line_start: Optional[int], line_end: Optional[int],
                         max_kb: int) -> str:
    """Lines line_start..line_end of ``text``, numbered, within the
    per-read limit."""
    lines = _split_lines(text)
    start_idx = (line_start - 1) if line_start else 0
    end_idx = line_end if line_end else len(lines)
    part = lines[start_idx:end_idx]
    _check_read_size("\n".join(part), max_kb, ranged=True)
    return "\n".join(f"{i + start_idx + 1:5d}→{line}" for i, line in enumerate(part))


def _split_lines(text: str) -> List[str]:
    """``text`` split at LF only, a CRLF counting as one break, as the
    local search counts lines (form feeds and other separators that
    str.splitlines() breaks at do not split). An unterminated last line is
    kept (#132 review)."""
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    return [s[:-1] if s.endswith("\r") else s for s in lines]


# Fail-closed demotion of one public row: restricted, unverified, no proof.
_DEMOTE_PUBLIC_ROW_SQL = """
UPDATE repo_index
SET is_private = 1,
    access_level = 'private_filtered',
    metadata_json = CASE
        WHEN json_valid(metadata_json) AND json_type(metadata_json) = 'object'
        THEN json_remove(
            json_set(metadata_json, '$.private', json('true'),
                     '$.visibility_verified', json('false'),
                     '$.visibility_version', lower(hex(randomblob(16)))),
            '$.public_proof', '$.visibility_check_failed')
        ELSE json_object('private', json('true'), 'visibility_verified', json('false'),
                         'visibility_version', lower(hex(randomblob(16))))
    END
WHERE id = ? AND (is_private = 0 OR access_level = 'public')
  AND commit_sha IS ? AND indexed_at IS ? AND last_updated IS ?
  AND (CASE WHEN json_valid(metadata_json) AND json_type(metadata_json) = 'object'
       THEN json_extract(metadata_json, '$.visibility_version') END) IS ?
"""


def _visibility_version(repo_info: Dict[str, Any]) -> Optional[str]:
    """The row's visibility version token as read (None when absent)."""
    from app.repo_metadata import VISIBILITY_VERSION_KEY, metadata_dict

    value = metadata_dict(repo_info.get("metadata")).get(VISIBILITY_VERSION_KEY)
    return value if isinstance(value, str) else None


def _is_global_row(repo_info: Dict[str, Any]) -> bool:
    """A global row (guild_id NULL): the fallback for every server."""
    return "guild_id" in repo_info and repo_info["guild_id"] is None


def _rebuild_scope(repo_info: Dict[str, Any]) -> Tuple[str, str]:
    """Who can re-index ``repo_info``'s row, and where. `/repo index` (and
    `/repo access`) in a server reach only that server's row, so a global
    row is handled from a direct message with the bot, by a bot
    administrator (#132 review). When commands are registered in one server
    only, a direct message offers none, so a moderator indexes the
    repository in a server instead, giving that server its own row
    (rb-0118)."""
    if _is_global_row(repo_info):
        if not _dm_commands_available:
            return "a moderator", f"in the server where the bot's commands are available {_SERVER_COPY_NOTE}"
        return (
            "a bot administrator",
            "in a direct message with the bot (it is a global index, shared by every "
            "server; the same command in a server reaches only that server's copy)",
        )
    return "a moderator", "in the server that indexed it"


def _grant_handoff(repo_info: Dict[str, Any], *, after_index: bool = False) -> str:
    """Who can grant access to ``repo_info``'s row, and where. `/repo access`
    needs a bot administrator (not a moderator), and in a server reaches only
    that server's row, so a global row's grants are made from a direct
    message with the bot (#132 review). Under guild scope a direct message
    offers no commands, so the server first gets its own row (rb-0118).
    ``after_index``: the message has already told a moderator to index it
    in a server (_rebuild_scope), so only the grant step follows (council
    review)."""
    if _is_global_row(repo_info):
        if not _dm_commands_available:
            if after_index:
                return (
                    "A bot administrator can then grant access in that server "
                    "with `/repo access`."
                )
            return (
                "A moderator can first index it with `/repo index` in the server where "
                "the bot's commands are available "
                f"{_SERVER_COPY_NOTE}; a bot administrator can then grant access "
                "there with `/repo access`."
            )
        return (
            "A bot administrator can grant access with `/repo access` in a direct "
            "message with the bot (it is indexed for every server)."
        )
    return (
        "A bot administrator can grant access with `/repo access` in the server "
        "that indexed it."
    )


async def _deny_stale_public(repo_info: Dict[str, Any], owner: str, repo: str) -> None:
    """Refuse a read of a public row that GitHub no longer shows anonymously.

    Demotes the row to restricted and unverified in one conditional UPDATE
    (demotion only ever narrows access, so it needs no read-then-write
    state check, and it cannot race another connection into publishing
    anything), then always raises. The startup heal, or a
    `/repo index ... rebuild:True` (a plain re-index returns a verified row
    as stored), re-checks the row. A refused read reports the row as now
    private only when the demotion matched it. Only the row version that authorized this read is
    demoted: a re-index or visibility refresh that committed since (new
    commit, index or update time, or visibility version token) is left as
    it is, and the read is still refused (#128 review).
    """
    log.warning(
        "Repository %s/%s (row %s) is stored as public but GitHub no longer shows it "
        "publicly; "
        "denying the read and re-checking the row",
        owner, repo, repo_info.get("id"),
    )
    repo_id = repo_info.get("id")
    # None: the demotion was not attempted or failed; False: it matched no
    # row (the row changed since this read, or is already restricted). Only
    # a matched UPDATE confirms the stored state changed (#132 review).
    demoted: Optional[bool] = None
    if repo_id is not None:
        from app.storage import Storage

        storage = Storage(_resolve_db_path())
        try:
            async with storage.get_connection() as db:
                cur = await db.execute(
                    _DEMOTE_PUBLIC_ROW_SQL,
                    (
                        int(repo_id),
                        repo_info.get("commit_sha"),
                        repo_info.get("indexed_at"),
                        repo_info.get("last_updated"),
                        _visibility_version(repo_info),
                    ),
                )
                await db.commit()
                demoted = cur.rowcount > 0
        except Exception:
            log.exception("Could not demote %s/%s (row %s)", owner, repo, repo_id)
            demoted = None
        finally:
            # Per-request cleanup: no database-wide WAL checkpoint, which
            # could wait on an index writer (#132 review); shutdown keeps it.
            await storage.close_all_connections(checkpoint=False)
    if demoted and _recorded_github_id(repo_info) is None:
        # A grant cannot apply to a restricted row without a confirmed id
        # (authorize_indexed_repo refuses it first): the identity has to be
        # re-checked in the scope that owns the row (#132 review).
        who, where = _rebuild_scope(repo_info)
        raise ToolExecutionError(
            f"'{owner}/{repo}' is no longer publicly available on GitHub, so it is now "
            "treated as private. Access denied. It has no confirmed GitHub repository "
            f"id, so access grants cannot apply to it yet; {who} can confirm it "
            f"by running `/repo index repo_url:{owner}/{repo} rebuild:True` {where}."
        )
    if demoted:
        # `/repo access` needs a bot administrator and, in a server, finds
        # only that server's row (see _grant_handoff).
        grant = _grant_handoff(repo_info)
        raise ToolExecutionError(
            f"'{owner}/{repo}' is no longer publicly available on GitHub, so it is now "
            f"treated as private. Access denied. {grant}"
        )
    if demoted is False:
        log.info(
            "Stale-public demotion of %s/%s (row %s) matched no row: it changed since "
            "this read", owner, repo, repo_id,
        )
    if _is_global_row(repo_info):
        # A global row (the fallback for every server): `/repo index` in a
        # server indexes only that server's row and would leave this one as
        # it is; the global row is rebuilt from a direct message with the
        # bot, by a bot administrator (#132 review). Under guild scope a
        # direct message offers no commands, so _rebuild_scope gives the
        # server route instead (rb-0118).
        who, where = _rebuild_scope(repo_info)
        raise ToolExecutionError(
            f"'{owner}/{repo}' is not publicly available on GitHub right now, so this "
            "read was refused. Its stored access was not confirmed as changed. "
            f"{who[0].upper()}{who[1:]} can re-check it on GitHub by running "
            f"`/repo index repo_url:{owner}/{repo} rebuild:True` {where}."
        )
    raise ToolExecutionError(
        f"'{owner}/{repo}' is not publicly available on GitHub right now, so this read "
        "was refused. Its stored access was not confirmed as changed; a moderator can "
        "re-check it on GitHub by rebuilding its index: "
        f"`/repo index repo_url:{owner}/{repo} rebuild:True`."
    )


async def _confirm_still_public(repo_info: Dict[str, Any], owner: str, repo: str) -> None:
    """Before content of a public row is returned without a live GitHub read
    (a shared-cache hit, a symbol listing, a search of a reused checkout):
    confirm that the row's repository, looked up by its recorded GitHub id,
    is still public (#132 review).

    A fresh anonymous GET /repositories/{id} on every such read, with no
    token and no reuse of an earlier answer, so a repository made private is
    withheld from the very next read (#132 review):
    - 200 naming the recorded id with ``private: false``: allowed;
    - ``private: true``, another id, or a 404: the repository is not public,
      so the row is demoted through _deny_stale_public (which raises);
    - anything else (network error, timeout, 403/429 including an exhausted
      anonymous rate limit, 5xx, unreadable answer): the content is withheld
      with a retryable error, and nothing is demoted.
    A row with no recorded id cannot be looked up by id and is refused (a
    lookup by name could find another repository that took the name). A
    restricted row needs no check: its reads are authorized by a grant.
    Raises ToolExecutionError whenever the read must not proceed."""
    import aiohttp

    if _repo_is_restricted(repo_info):
        return
    gh_id = _recorded_github_id(repo_info)
    if gh_id is None:
        who, where = _rebuild_scope(repo_info)
        raise ToolExecutionError(
            f"'{owner}/{repo}' has no confirmed GitHub repository id, so its stored "
            f"content cannot be checked against GitHub and was not returned. {who[0].upper()}"
            f"{who[1:]} can record it with `/repo index repo_url:{owner}/{repo} "
            f"rebuild:True` {where}."
        )
    url = f"https://api.github.com/repositories/{gh_id}"
    # Anonymous on purpose: the answer must be what anyone would see.
    headers = {"Accept": "application/vnd.github.v3+json"}
    status: Optional[int] = None
    data: Any = None
    failure: Optional[BaseException] = None
    try:
        async with aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=30),
        ) as session:
            async with session.get(url, headers=headers) as response:
                status = response.status
                data = await response.json() if status == 200 else None
    except Exception as e:
        log.warning("Could not confirm that %s/%s (id %s) is still public: %s",
                    owner, repo, gh_id, e)
        status, data, failure = None, None, e
    if status == 200 and isinstance(data, dict):
        found = data.get("id")
        private = data.get("private")
        # Only a positive integer names a repository; 0, a negative id or a
        # bool is inconclusive, never "another repository" (#132 review).
        found_ok = isinstance(found, int) and not isinstance(found, bool) and found > 0
        if found_ok and found == gh_id and private is False:
            return
        if (found_ok and found != gh_id) or private is True:
            await _deny_stale_public(repo_info, owner, repo)
    elif status == 404:
        await _deny_stale_public(repo_info, owner, repo)
    # Chained only for a timeout or lost connection, so that stays
    # retryable in the same turn (ops #157); an HTTP answer does not.
    raise ToolExecutionError(
        f"Could not confirm with GitHub that '{owner}/{repo}' is still public "
        f"({'HTTP ' + str(status) if status is not None else 'no answer'}), so its "
        "stored content was not returned. Try again in a few minutes."
    ) from (failure if _transient_failure(failure) else None)


async def _publicly_visible(
    session: Any, owner: str, repo: str, api_url: Optional[str] = None,
    expected_id: Optional[int] = None,
) -> Optional[bool]:
    """What an anonymous lookup of the repository shows, classified as
    _confirm_still_public does (#132 review): True only for HTTP 200 naming
    a repository (``expected_id`` when the row records one) with
    ``private: false``; False when it is definitely not public (HTTP 404,
    which GitHub also answers for a private repository, ``private: true``,
    or another repository's id); None when the answer is inconclusive (a
    rate limit, a 5xx, a network error, a body without that information):
    the caller then neither reports a missing file nor demotes the row.
    ``api_url``: the repository's API URL (by id) when the read used one."""
    try:
        async with session.get(
            api_url or f"https://api.github.com/repos/{owner}/{repo}",
            headers={"Accept": "application/vnd.github.v3+json"},
        ) as response:
            if response.status == 404:
                return False
            if response.status != 200:
                return None
            data = await response.json()
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    found = data.get("id")
    private = data.get("private")
    found_ok = isinstance(found, int) and not isinstance(found, bool) and found > 0
    if private is True or (found_ok and expected_id is not None and found != expected_id):
        return False
    if found_ok and private is False and (expected_id is None or found == expected_id):
        return True
    return None


def _check_bound_repo(repo_info: Dict[str, Any], repo_data: Any, owner: str, repo: str) -> None:
    """For a restricted row: the repository GitHub returned for this name
    must be the one the row (and so its grants) is recorded for. Names can
    be reused by another repository, which the server token may also be
    able to read (#128 review). Raises ToolExecutionError otherwise."""
    if not _repo_is_restricted(repo_info):
        return
    returned = repo_data.get("id") if isinstance(repo_data, dict) else None
    # A valid id only, as the public probe requires: 4242.0 == 4242 and
    # True == 1 in Python, so a bare comparison would accept a reply that
    # names no repository (#132 review).
    returned_ok = (
        isinstance(returned, int) and not isinstance(returned, bool) and returned > 0
    )
    if not returned_ok or returned != repo_info.get("github_id"):
        log.warning(
            "Refusing a read of %s/%s (row %s): GitHub repository id %s is not the "
            "recorded id %s",
            owner, repo, repo_info.get("id"), returned, repo_info.get("github_id"),
        )
        who, where = _rebuild_scope(repo_info)
        raise ToolExecutionError(
            f"'{owner}/{repo}' on GitHub is no longer the repository your access was "
            f"granted for. Access denied. {who[0].upper()}{who[1:]} can re-check it with "
            f"`/repo index repo_url:{owner}/{repo} rebuild:True` {where}."
        )


def _contents_path(file_path: str) -> str:
    """``file_path`` as a URL path under a repository's Contents API
    endpoint: repository-relative, no empty, '.' or '..' segments, and each
    segment percent-encoded as data, so the request (which may carry the
    token) cannot be normalized out of the granted repository (#128 review).
    Raises ToolExecutionError otherwise."""
    from urllib.parse import quote

    if not isinstance(file_path, str):
        raise ToolExecutionError("Invalid file path.")
    segments = file_path.split("/")
    if (
        not file_path
        or len(file_path) > 1024
        or any(seg in ("", ".", "..") for seg in segments)
        or any("\\" in seg or any(ord(ch) < 32 or ord(ch) == 127 for ch in seg)
               for seg in segments)
    ):
        raise ToolExecutionError(
            f"Invalid file path '{file_path}': give a path inside the repository, "
            "such as src/main.py, without '.' or '..' parts."
        )
    return "/".join(quote(seg, safe="") for seg in segments)


def _github_repo_api_base(repo_info: Dict[str, Any], owner: str, repo: str) -> str:
    """API base URL for reads of an authorized repository. A restricted row
    is read by its recorded numeric id (/repositories/{id}), so every
    request reaches the repository its grants were issued for even if the
    name now belongs to another one (#128 review). A public row is read
    anonymously, by its confirmed id when it has one, so every request of
    one read reaches the same repository (#132 review); a row with no
    confirmed id is read by name (fetch_github_info then binds its later
    requests to the id the first one returns)."""
    if _repo_is_restricted(repo_info):
        return f"https://api.github.com/repositories/{int(repo_info['github_id'])}"
    gh_id = _recorded_github_id(repo_info)
    if gh_id is not None:
        return f"https://api.github.com/repositories/{gh_id}"
    return f"https://api.github.com/repos/{owner}/{repo}"


def _cache_binding(repo_info: Dict[str, Any]) -> str:
    """The repository generation a shared-cache entry is read and written
    for: the row's confirmed GitHub id, visibility version token and indexed
    commit. Every index write and visibility change stamps a new version
    token, so an entry written by a read that began before a rebuild or
    purge never satisfies a read authorized against the newer row
    (#132 review)."""
    return json.dumps(
        [_recorded_github_id(repo_info), _visibility_version(repo_info),
         repo_info.get("commit_sha")],
        separators=(",", ":"),
    )


def _github_read_headers(
    repo_info: Dict[str, Any], owner: str, repo: str
) -> Dict[str, str]:
    """Headers for a GitHub API read of an authorized repository.

    The server token goes only with reads of restricted rows, which a
    per-user grant authorizes. A public row is read anonymously: it is
    authorized only because the repo is public, and an anonymous read can
    only ever see public content, so a repo made private since it was indexed
    is never read with the bot's credentials (#128). A separate "still
    public?" check before a credentialed read would race with the change.

    The token is the owner's (resolve_github_token), the same one
    `/repo index` and repository search use, so a private repository that
    indexes also reads (#132 deep review).
    """
    from app.github_issues import resolve_github_token

    headers = {"Accept": "application/vnd.github.v3+json"}
    github_token = resolve_github_token(f"{owner}/{repo}")
    if github_token and _repo_is_restricted(repo_info):
        headers["Authorization"] = f"token {github_token}"
    return headers


def _recorded_github_id(repo_info: Dict[str, Any]) -> Optional[int]:
    """The row's confirmed numeric GitHub repository id, or None. A
    restricted row is read under a grant only with one (#128 review)."""
    from app.repo_metadata import metadata_dict

    gh_id = metadata_dict(repo_info.get("metadata")).get("id")
    if not isinstance(gh_id, int) or isinstance(gh_id, bool) or gh_id <= 0:
        return None
    return gh_id


async def _effective_grant(
    storage: Any, repo_info: Dict[str, Any], gh_id: int,
    user_id: Any, requester: Optional[Any],
) -> Tuple[Optional[str], str]:
    """The requester's best current grant on a restricted row: ``(level,
    reason)`` from app.repo_access.best_grant. Looks at the user's own grant
    and, when ``requester`` carries live Discord facts for the guild that
    owns the row, at grants to their roles and to the channel (ops #140).
    Entries are read for the GitHub id the row named when it was read
    (#132 review)."""
    from app.repo_access import RepoRequester, best_grant

    who = requester
    if who is None or str(who.user_id) != str(user_id):
        # No live facts, or facts about someone else: the user grant only.
        who = RepoRequester(user_id=str(user_id))
    keys = who.principal_keys(repo_info.get("guild_id"))
    entries = await storage.get_repo_access_entries(
        repo_info["id"], keys, expected_github_id=gh_id
    )
    return best_grant(entries)


async def can_view_restricted_marks(
    storage: Any, marks: Any, viewer_id: Any, requester: Optional[Any],
    cache: Optional[Dict[Tuple[int, int, str], bool]] = None,
) -> bool:
    """True when ``viewer_id`` may read a stored reply carrying ``marks``
    (issue 42): for every repository named, a current grant at the stored
    level or higher, for the GitHub id it named then. Fails closed: an
    unreadable mark, a removed row or a row now naming another GitHub
    repository hides the reply. A row since made public still needs a grant.
    ``cache`` is shared within one command run."""
    from app.repo_access import UNKNOWN_MARK, level_covers

    for mark in marks or ():
        if mark == UNKNOWN_MARK:
            return False
        if cache is not None and mark in cache:
            ok = cache[mark]
        else:
            repo_id, gh_id, needed = mark
            ok = False
            try:
                row = await storage.get_repository_by_id(repo_id)
                # A repository since made public does not count: the reply
                # may quote a private revision that was never published.
                if row is not None and _recorded_github_id(row) == gh_id:
                    if viewer_id is not None:
                        level, _why = await _effective_grant(
                            storage, row, gh_id, viewer_id, requester)
                        ok = level_covers(level, needed)
            except Exception:
                log.warning("restricted mark check failed for row %s", repo_id, exc_info=True)
                ok = False
            if cache is not None:
                cache[mark] = ok
        if not ok:
            return False
    return True


# Shown in place of a stored reply the viewer may not read (#42). It names no
# repository, so it does not tell the viewer what was read.
HIDDEN_RESTRICTED_TEXT = "[Hidden: built from a private repository you cannot read]"


async def redact_marked_rows(
    storage: Any, rows: List[tuple], viewer_id: Any, requester: Optional[Any],
    viewer_is_admin: bool, authors: Optional[List[Any]] = None,
) -> Tuple[List[tuple], int]:
    """Rows from Storage.get_llm_messages_for_user_range(with_marks=True)
    as (created_at, role, scope_id, channel_id, content) tuples, with the
    content of each marked row the viewer may not read replaced by
    HIDDEN_RESTRICTED_TEXT (#42). A bot admin sees everything. ``authors``,
    aligned with ``rows``, names each row's user: a viewer always sees the
    messages they typed themselves (role 'user'). Returns the rows and how
    many were hidden."""
    from app.repo_access import decode_restricted_marks

    out: List[tuple] = []
    hidden = 0
    cache: Dict[Tuple[int, int, str], bool] = {}
    for i, (created_at, role, scope_id, channel_id, content, marks_text) in enumerate(rows):
        marks = decode_restricted_marks(marks_text)
        own = (
            role == "user" and authors is not None and viewer_id is not None
            and str(authors[i]) == str(viewer_id)
        )
        if marks and not own and not viewer_is_admin and not await can_view_restricted_marks(
            storage, marks, viewer_id, requester, cache
        ):
            content = HIDDEN_RESTRICTED_TEXT
            hidden += 1
        out.append((created_at, role, scope_id, channel_id, content))
    return out, hidden


async def usable_indexed_repos(
    storage: Any, repos: List[Dict[str, Any]], user_id: Optional[Any],
    requester: Optional[Any] = None,
) -> List[Dict[str, Any]]:
    """Filter indexed repo rows to the ones ``user_id`` may use (#128).

    Mirrors authorize_indexed_repo: public rows always pass; restricted rows
    need a confirmed GitHub id and a current, non-'none' ACL entry for the
    user, one of their roles or the channel (``requester``, ops #140).
    """
    usable: List[Dict[str, Any]] = []
    for repo in repos:
        if not _repo_is_restricted(repo):
            usable.append(repo)
            continue
        gh_id = _recorded_github_id(repo)
        if user_id is None or gh_id is None:
            continue
        # Only a grant issued while the row names this GitHub id (#132 review).
        level, _why = await _effective_grant(storage, repo, gh_id, user_id, requester)
        if level is not None:
            # The mark a reply naming this repository takes (ops #167).
            # A copy, so the requester's mark never rides on a shared row.
            usable.append({**repo, RESTRICTED_MARK_KEY: (int(repo["id"]), int(gh_id), level)})
    return usable


# Key on a usable_indexed_repos row: the (repo_index id, GitHub id, level)
# mark of a restricted repository the requester may use.
RESTRICTED_MARK_KEY = "_restricted_mark"


def restricted_marks_named_in(text: Optional[str], repos: List[Dict[str, Any]]) -> set:
    """Marks of the restricted repositories in ``repos`` (rows from
    usable_indexed_repos) that ``text`` names, by owner/name, URL or
    repository name (ops #167).

    The system prompt lists these repositories by name, so a reply can
    repeat a private name without any tool read. A reply that names one is
    stored with its mark, and /llm history shows it only to viewers who may
    read that repository. Matching is case-insensitive on word boundaries;
    a short or common repository name can over-mark, the safe direction.
    Short names (acronyms and configured aliases) are not matched: they are
    too short to tell apart from ordinary words, and on their own they do
    not reveal the repository's name.
    """
    found: set = set()
    if not text:
        return found
    low = text.lower()
    for repo in repos or ():
        mark = repo.get(RESTRICTED_MARK_KEY)
        if not mark:
            continue
        owner = str(repo.get("repo_owner") or "").strip().lower()
        name = str(repo.get("repo_name") or "").strip().lower()
        url = str(repo.get("repo_url") or "").strip().lower().rstrip("/")
        needles = [n for n in (url, f"{owner}/{name}" if owner and name else "", name) if n]
        for needle in needles:
            if re.search(r"(?<![\w.-])" + re.escape(needle) + r"(?![\w-])", low):
                found.add(mark)
                break
    return found


async def authorize_indexed_repo(
    repo_url: str,
    guild_id: Optional[Any] = None,
    user_id: Optional[Any] = None,
    requester: Optional[Any] = None,
    query_type: str = "access",
    query_text: str = "",
    check_query_policy: bool = False,
) -> Dict[str, Any]:
    """Authorize a repository tool call against the indexed-repo registry.

    Only repositories indexed for the current guild (or indexed globally)
    may be accessed with the server's GitHub credentials. Private or
    non-public repositories additionally require an explicit, unexpired
    ACL entry for the requesting user, one of their roles or the channel
    the request came from; absent or expired entries are denied.

    Args:
        repo_url: Repository URL or 'owner/repo' as supplied by the LLM
        guild_id: Guild the request originates from (None for DMs)
        user_id: Discord user ID of the requester (None if unknown)
        requester: Optional app.repo_access.RepoRequester holding the
            requester's roles and channel, read live from Discord. Without
            it only a grant to the user can match (ops #140)
        query_type: What the call does ('info', 'file_fetch', 'search',
            'symbol_lookup'), recorded in repo_audit_log
        query_text: The file path or query, recorded in repo_audit_log
        check_query_policy: Refuse a credential-fishing ``query_text`` on a
            non-public repository here, so a refused search is one audit row

    Every allowed or denied call on a restricted repository is written to
    repo_audit_log, which /repo audit reads; public repositories are not
    recorded.

    Returns:
        The repo_index row dict for the authorized repository, with a
        'user_access' key ('full' or 'filtered') describing the
        requester's effective access level

    Raises:
        ToolExecutionError: If the repository is not indexed for this
            guild or the requester lacks access
    """
    from app.storage import Storage

    owner, repo = validate_repo_url(repo_url)
    normalized_url = f"https://github.com/{owner}/{repo}"

    storage = Storage(_resolve_db_path())
    try:
        repo_info = None
        if guild_id is not None:
            repo_info = await storage.get_repository_by_url(
                normalized_url, guild_id=str(guild_id)
            )
        if repo_info is None:
            repo_info = await storage.get_repository_by_url(
                normalized_url, guild_id=None
            )
        if repo_info is None:
            raise ToolExecutionError(
                f"Repository '{owner}/{repo}' is not indexed for this server. "
                f"Ask a moderator to index it first with `/repo index {owner}/{repo}`."
            )

        marks = _repo_reads.get()
        if marks is not None:
            marks.append(not _repo_is_restricted(repo_info))
        if _repo_is_restricted(repo_info):
            try:
                await _authorize_restricted(
                    storage, repo_info, owner, repo, guild_id, user_id, requester
                )
                if check_query_policy:
                    _enforce_repo_query_policy(query_text, repo_info)
            except ToolExecutionError as denied:
                await _audit_repo_access(
                    storage, repo_info, user_id, guild_id, query_type, query_text,
                    blocked=True, reason=str(denied),
                )
                raise
            await _audit_repo_access(
                storage, repo_info, user_id, guild_id, query_type, query_text,
            )
        else:
            repo_info["user_access"] = "full"
            if check_query_policy:
                _enforce_repo_query_policy(query_text, repo_info)
        return repo_info
    finally:
        # Per-request cleanup: no database-wide WAL checkpoint (#132 review).
        await storage.close_all_connections(checkpoint=False)


async def _audit_repo_access(
    storage, repo_info: Dict[str, Any], user_id: Optional[Any], guild_id: Optional[Any],
    query_type: str, query_text: str, *, blocked: bool = False, reason: Optional[str] = None,
) -> None:
    """Write one repo_audit_log row; a failed write is logged, never raised."""
    from app.repo_metadata import metadata_dict

    try:
        await storage.log_repo_access(
            repo_info["id"], str(user_id) if user_id is not None else "unknown",
            str(guild_id) if guild_id is not None else None,
            (query_text or "")[:500], query_type, blocked,
            (reason or "")[:300] or None, 0,
            repo_url=repo_info.get("repo_url") or None,
            repo_github_id=metadata_dict(repo_info.get("metadata")).get("id"),
        )
    except Exception:
        log.warning("repo audit write failed for row %s", repo_info.get("id"), exc_info=True)


async def _authorize_restricted(
    storage, repo_info: Dict[str, Any], owner: str, repo: str,
    guild_id: Optional[Any], user_id: Optional[Any], requester: Optional[Any],
) -> None:
    """The access check for a restricted repository; raises when denied."""
    # Issue #128: only call the repo private when GitHub confirmed it.
    from app.repo_metadata import metadata_dict
    verified = bool(metadata_dict(repo_info.get("metadata")).get("visibility_verified"))
    if verified:
        subject = f"the private repository '{owner}/{repo}'"
        hint = ""
    else:
        subject = f"'{owner}/{repo}'"
        # Scoped like the no-id advice below: in a server, the
        # commands reach only that server's row, so a global row
        # (reached as a fallback) is, under global scope, for a bot
        # administrator in a
        # direct message (#132 review).
        who, where = _rebuild_scope(repo_info)
        # Who can re-check (who, where) is not who can grant: a
        # moderator can run /repo index, only a bot administrator
        # /repo access (#132 review).
        grant = _grant_handoff(repo_info, after_index=True)
        hint = (
            " Its GitHub visibility could not be confirmed, so it is treated as "
            f"private. {who[0].upper()}{who[1:]} can re-check it with "
            f"`/repo index {owner}/{repo}` {where}. If it stays private, "
            f"{grant[0].lower()}{grant[1:]}"
        )
    gh_id = _recorded_github_id(repo_info)
    if gh_id is None:
        # Reads go to GitHub by name; with no recorded id they cannot
        # be tied to the repository the grant was issued for (#128
        # review). The advice names the row's scope, and leaves out
        # the grant hint: no grant applies before the id is confirmed
        # (#132 review).
        who, where = _rebuild_scope(repo_info)
        unverified = "" if verified else (
            " Its GitHub visibility could not be confirmed, so it is treated "
            "as private."
        )
        raise ToolExecutionError(
            f"You do not have access to {subject}: it has no confirmed GitHub "
            f"repository id, so no grant can be tied to it.{unverified} "
            f"{who[0].upper()}{who[1:]} can confirm it with `/repo index "
            f"repo_url:{owner}/{repo} rebuild:True` {where}."
        )
    # Checked after the id: a row with no confirmed id gets the
    # no-id recovery advice above, never grant advice (#132 review).
    if user_id is None:
        raise ToolExecutionError(
            f"Access to {subject} needs a per-user grant and the requester "
            f"identity is unavailable. Access denied.{hint}"
        )
    # The grant is read for the GitHub id this row named when it was
    # read, which is the id the content read uses: a grant issued
    # for a replacement repository after the row was rebound does
    # not match it (#132 review).
    level, why = await _effective_grant(
        storage, repo_info, gh_id, user_id, requester
    )
    if level is None:
        log.info(
            "repo access denied: %s/%s (row %s) user %s guild %s: %s",
            owner, repo, repo_info.get("id"), user_id, guild_id, why,
        )
        if why == "expired":
            raise ToolExecutionError(f"Your access to {subject} has expired.{hint}")
        raise ToolExecutionError(f"You do not have access to {subject}.{hint}")
    repo_info["github_id"] = gh_id
    repo_info["user_access"] = level
    used = _restricted_reads.get()
    if used is not None:
        used.add((int(repo_info["id"]), int(gh_id), level))


def _filter_repo_content(content: str, repo_info: Dict[str, Any]) -> str:
    """Redact sensitive patterns from repository content for filtered access.

    Users holding a 'filtered' grant on a non-public repository get
    security-filtered output; 'full' grants and public repositories
    receive the content unchanged.
    """
    access_level = repo_info.get("access_level") or "public"
    user_access = repo_info.get("user_access") or "none"
    if _repo_security_filter.should_filter_content(access_level, user_access):
        return _repo_security_filter.filter_content(content, access_level)
    return content


def _enforce_repo_query_policy(query: str, repo_info: Dict[str, Any]) -> None:
    """Block credential-fishing queries against non-public repositories.

    Raises:
        ToolExecutionError: If the query is disallowed for this repository
    """
    access_level = repo_info.get("access_level") or "public"
    should_block, reason = _repo_security_filter.should_block_query(query, access_level)
    if should_block:
        raise ToolExecutionError(_repo_security_filter.get_block_message(reason))


def _github_forbidden_message(headers: Dict[str, str]) -> str:
    """The user-facing text for a GitHub 403. A public row is read without
    the token whatever is configured, so token advice applies only to a
    request that carried one (#128 review)."""
    if "Authorization" in headers:
        return (
            "GitHub API rate limit exceeded or access forbidden. "
            "Try again later or check the GITHUB_TOKEN setting."
        )
    return (
        "GitHub refused the anonymous request (rate limit or access). "
        "Try again in a few minutes."
    )


def _github_header_attempts(headers: Dict[str, str]):
    """Request headers to try, in order: as configured, then, when a token is
    set, the same without it. Callers move on only on HTTP 401: a stale or
    revoked GITHUB_TOKEN must not lock the bot out of public repos (#128).
    The token only ever goes to api.github.com (the callers' fixed URLs)."""
    yield headers
    if "Authorization" in headers:
        yield {k: v for k, v in headers.items() if k != "Authorization"}


def _retry_without_token(status: int, headers: Dict[str, str]) -> bool:
    """True when GitHub rejected the token (401) and a tokenless retry is left."""
    if status == 401 and "Authorization" in headers:
        log.warning("GitHub rejected GITHUB_TOKEN (HTTP 401); retrying without a token")
        return True
    return False


def _token_rejected_error(owner: str, repo: str) -> "ToolExecutionError":
    """The error for a read whose token GitHub rejected (401) and whose
    anonymous retry then got 404. Only restricted rows send the token, and
    GitHub answers 404 for a private repository it will not show
    anonymously, so "not found" would hide the credential failure
    (#132 review)."""
    log.warning(
        "GitHub rejected the token for %s/%s (HTTP 401) and the anonymous retry "
        "returned 404", owner, repo,
    )
    return ToolExecutionError(
        f"GitHub rejected the bot's token for '{owner}/{repo}' (HTTP 401), so the "
        "repository could not be read. The bot owner needs to renew the GitHub token."
    )


async def check_github_rate_limit(headers: Dict[str, str]) -> Dict[str, Any]:
    """Check GitHub API rate limit from response headers.

    Args:
        headers: Response headers containing X-RateLimit-* fields

    Returns:
        Dict with rate limit info: remaining, limit, reset_time
    """
    rate_info = {
        "limit": int(headers.get("X-RateLimit-Limit", 0)),
        "remaining": int(headers.get("X-RateLimit-Remaining", 0)),
        "reset": int(headers.get("X-RateLimit-Reset", 0)),
    }

    # Warn if running low on API quota
    threshold = int(os.getenv("GITHUB_RATE_LIMIT_THRESHOLD", "10"))
    if 0 < rate_info["remaining"] < threshold:
        log.warning(
            f"GitHub API rate limit low: {rate_info['remaining']}/{rate_info['limit']} requests remaining. "
            f"Resets at {rate_info['reset']}"
        )

    return rate_info


def _retryable_status(status: int) -> bool:
    """A GitHub answer that says nothing about the resource: a rejected token
    (401, e.g. revoked after the metadata request), a rate limit or refusal
    (403/429) or a server error. A missing README (404) is an ordinary
    answer (#132 review)."""
    return status in (401, 403, 429) or status >= 500


async def _fetch_readme_and_tree(
    session: Any, api_base: str, headers: Dict[str, str]
) -> Tuple[str, List[str], bool]:
    """The README text and the first files of the tree of the repository at
    ``api_base`` (empty when GitHub has none), and whether both answers were
    conclusive. A rejected (401), rate-limited (403/429) or failed (5xx) request leaves its
    part empty and the result incomplete, so the caller does not cache it as
    the overview; a missing README stays an ordinary, complete answer (#132
    review)."""
    import base64

    complete = True
    readme_content = ""
    async with session.get(f"{api_base}/readme", headers=headers) as response:
        if _retryable_status(response.status):
            complete = False
        if response.status == 200:
            readme_data = await response.json()
            # Decode base64 content
            content = readme_data.get("content", "")
            if content:
                readme_content = base64.b64decode(content).decode("utf-8", errors="ignore")

    # Get repository tree (file structure)
    tree_data: List[str] = []
    async with session.get(f"{api_base}/git/trees/HEAD?recursive=1", headers=headers) as response:
        if _retryable_status(response.status):
            complete = False
        if response.status == 200:
            data = await response.json()
            tree = data.get("tree", [])
            # First 30 files for the overview: directories are skipped
            # before the limit, so they never use up its slots (#132 review).
            for item in tree:
                if len(tree_data) >= 30:
                    break
                if item["type"] == "blob":
                    tree_data.append(item["path"])
    return readme_content, tree_data, complete


async def fetch_github_info(
    repo_url: str,
    guild_id: Optional[Any] = None,
    user_id: Optional[Any] = None,
    requester: Optional[Any] = None,
) -> str:
    """Fetch information about a GitHub repository with caching.

    Args:
        repo_url: GitHub repository URL (e.g., https://github.com/owner/repo or owner/repo)
        guild_id: Guild the request originates from (for authorization)
        user_id: Discord user ID of the requester (for authorization)

    Returns:
        Repository information including README content and structure

    Raises:
        ToolExecutionError: If fetch fails or access is denied
    """
    import aiohttp

    # Authorize against the indexed-repo registry before touching GitHub
    repo_info = await authorize_indexed_repo(
        repo_url, guild_id=guild_id, user_id=user_id, requester=requester, query_type="info"
    )

    # Validate and parse repository URL
    owner, repo = validate_repo_url(repo_url)

    # Try to get from cache first
    cache = get_cache_manager()
    # Separate cache entry from the indexer's visibility metadata (#128):
    # sharing one key made this read the indexer's entry and return "".
    use_cache = _shared_cache_ok(repo_info)
    binding = _cache_binding(repo_info)
    cached_data = (
        await cache.get_overview(owner, repo, binding=binding) if use_cache else None
    )
    if cached_data and cached_data.get("formatted_output"):
        # The entry was written while the repository was public; it is
        # served only while GitHub, asked by the row's recorded id, still
        # says so. A row with no recorded id cannot be confirmed, so its hit
        # is refused (#132 review).
        await _confirm_still_public(repo_info, owner, repo)
        log.info(f"Using cached data for {owner}/{repo}")
        return _filter_repo_content(cached_data["formatted_output"], repo_info)

    try:
        async with aiohttp.ClientSession() as session:
            # Fetch repository info using GitHub API
            api_base = _github_repo_api_base(repo_info, owner, repo)
            api_url = api_base
            headers = _github_read_headers(repo_info, owner, repo)

            # Get repo info (without the token if GitHub rejects it, #128)
            token_rejected = False
            for attempt_headers in _github_header_attempts(headers):
                async with session.get(api_url, headers=attempt_headers) as response:
                    if _retry_without_token(response.status, attempt_headers):
                        token_rejected = True
                        continue
                    if response.status == 404 and token_rejected:
                        # The anonymous retry cannot see a private
                        # repository: report the rejected token, not a
                        # missing repository (#132 review).
                        raise _token_rejected_error(owner, repo)
                    if response.status == 404:
                        if not _repo_is_restricted(repo_info):
                            # Read anonymously: gone private, renamed or deleted
                            await _deny_stale_public(repo_info, owner, repo)
                        raise ToolExecutionError("Repository not found")
                    elif response.status == 403:
                        raise ToolExecutionError(_github_forbidden_message(attempt_headers))
                    response.raise_for_status()
                    repo_data = await response.json()

                    # Check rate limit
                    await check_github_rate_limit(response.headers)
                headers = attempt_headers
                break

            # A public row authorizes only a public repo (#128). Only an
            # answer that says "private" demotes the row; an unreadable one
            # (no dict, no boolean ``private``) withholds the content with a
            # retryable error and leaves the row alone, as the warm-cache
            # check does (#132 review).
            if not _repo_is_restricted(repo_info):
                if isinstance(repo_data, dict) and repo_data.get("private") is True:
                    await _deny_stale_public(repo_info, owner, repo)
                # A row bound to an id: the answer must name that id, as on
                # the warm path (_confirm_still_public). Another valid id
                # demotes the row; a missing or invalid one is inconclusive.
                # A legacy row with no id stays a live, uncached read
                # (#132 review).
                bound_id = _recorded_github_id(repo_info)
                found = repo_data.get("id") if isinstance(repo_data, dict) else None
                found_ok = isinstance(found, int) and not isinstance(found, bool) and found > 0
                if bound_id is not None and found_ok and found != bound_id:
                    await _deny_stale_public(repo_info, owner, repo)
                if (not isinstance(repo_data, dict) or repo_data.get("private") is not False
                        or (bound_id is not None and not found_ok)):
                    raise ToolExecutionError(
                        f"Could not confirm with GitHub that '{owner}/{repo}' is still public "
                        "(the answer was incomplete), so its stored content was not returned. "
                        "Try again in a few minutes."
                    )
            # A restricted row only the repository its grants were issued for.
            _check_bound_repo(repo_info, repo_data, owner, repo)
            if api_base.startswith("https://api.github.com/repos/"):
                # Read by name (a public row with no confirmed id): the README
                # and tree requests go to the id this answer names, so all
                # three describe one repository even if the name changes
                # hands meanwhile (#132 review).
                found_id = repo_data.get("id") if isinstance(repo_data, dict) else None
                # A positive id only: /repositories/0 names no repository
                # (#132 review).
                if isinstance(found_id, int) and not isinstance(found_id, bool) and found_id > 0:
                    api_base = f"https://api.github.com/repositories/{found_id}"
                else:
                    # No id to bind to: the overview is the metadata alone.
                    log.warning(
                        "GitHub metadata for %s/%s has no repository id; skipping "
                        "its README and file tree", owner, repo,
                    )
                    api_base = None

            # Get README content
            readme_content = ""
            tree_data = []
            complete = True
            if api_base is not None:
                readme_content, tree_data, complete = await _fetch_readme_and_tree(
                    session, api_base, headers
                )

            # Format the response
            result = f"# GitHub Repository: {owner}/{repo}\n\n"
            result += f"**Description:** {repo_data.get('description', 'No description')}\n"
            result += f"**Language:** {repo_data.get('language', 'Unknown')}\n"
            result += f"**Stars:** {repo_data.get('stargazers_count', 0)}\n"
            result += f"**Forks:** {repo_data.get('forks_count', 0)}\n"
            result += f"**Last Updated:** {repo_data.get('updated_at', 'Unknown')}\n\n"

            if readme_content:
                # Truncate README if too long
                if len(readme_content) > 3000:
                    readme_content = readme_content[:3000] + "\n\n[README truncated...]"
                result += f"## README Content\n\n{readme_content}\n\n"

            if tree_data:
                result += f"## Repository Structure (first 30 files)\n\n"
                result += "```\n"
                for path in tree_data:
                    result += f"{path}\n"
                result += "```\n"

            # Cache the result
            cache_data = {
                "repo_data": repo_data,
                "readme_content": readme_content,
                "tree_data": tree_data,
                "formatted_output": result,
            }
            if use_cache and not complete:
                # A rate-limited README or tree: the partial overview is
                # returned but not cached, so a later read fetches it whole.
                log.warning(
                    "README or file tree of %s/%s was rate-limited or failed; "
                    "not caching the partial overview", owner, repo,
                )
            elif use_cache:
                await cache.set_overview(owner, repo, cache_data, binding=binding)
                log.info(f"Cached repository info for {owner}/{repo}")
            if not complete:
                # Say so: an empty README or tree section would otherwise
                # read as a repository without one (#132 review).
                result += (
                    "\n_Note: GitHub did not return the README or the file tree "
                    "(rate limit or server error), so this overview may be incomplete. "
                    "Try again in a few minutes._\n"
                )

            return _filter_repo_content(result, repo_info)

    except ToolExecutionError:
        raise
    except Exception as e:
        log.error("GitHub fetch failed: %s", e, exc_info=True)
        raise ToolExecutionError(f"Failed to fetch repository ({type(e).__name__}).")


async def get_github_file_content(
    repo_url: str,
    file_path: str,
    line_start: Optional[int] = None,
    line_end: Optional[int] = None,
    guild_id: Optional[Any] = None,
    user_id: Optional[Any] = None,
    requester: Optional[Any] = None,
) -> str:
    """Fetch specific file content from a GitHub repository with caching.

    Args:
        repo_url: GitHub repository URL (e.g., https://github.com/owner/repo or owner/repo)
        file_path: Path to file in repository (e.g., 'src/main.py')
        line_start: Optional starting line number for partial retrieval (1-indexed)
        line_end: Optional ending line number for partial retrieval (inclusive)
        guild_id: Guild the request originates from (for authorization)
        user_id: Discord user ID of the requester (for authorization)

    Returns:
        File content with line numbers

    Raises:
        ToolExecutionError: If fetch fails, file is too large, or access is denied
    """
    import aiohttp
    import base64

    # Authorize against the indexed-repo registry before touching GitHub
    repo_info = await authorize_indexed_repo(
        repo_url, guild_id=guild_id, user_id=user_id, requester=requester, query_type="file_fetch",
        query_text=file_path
    )

    # Validate and parse repository URL
    owner, repo = validate_repo_url(repo_url)
    contents_path = _contents_path(file_path)

    # Get max file size from config
    max_file_size_kb = int(os.getenv("MAX_FILE_SIZE_KB", "100"))

    # Try to get from cache first
    cache = get_cache_manager()
    use_cache = _shared_cache_ok(repo_info)
    binding = _cache_binding(repo_info)
    cached_content = (
        await cache.get_file_content(owner, repo, file_path, binding=binding)
        if use_cache else None
    )
    if cached_content:
        # Served only while GitHub still shows the repository publicly (as
        # in fetch_github_info, #132 review).
        await _confirm_still_public(repo_info, owner, repo)
        log.info(f"Using cached file content: {owner}/{repo}/{file_path}")
        cached_content = _filter_repo_content(cached_content, repo_info)
        # Apply line range if specified
        if line_start or line_end:
            return _numbered_file_slice(cached_content, line_start, line_end, max_file_size_kb)
        # A whole-file read keeps the per-read limit: a file fetched for a
        # line range may be larger than it.
        _check_read_size(cached_content, max_file_size_kb, ranged=False)
        return cached_content

    try:
        async with aiohttp.ClientSession() as session:
            # Fetch file content using GitHub API
            repo_api = _github_repo_api_base(repo_info, owner, repo)
            contents_base = f"{repo_api}/contents/"
            api_url = f"{contents_base}{contents_path}"
            from yarl import URL

            if not URL(api_url).path.startswith(URL(contents_base).path):
                raise ToolExecutionError(f"Invalid file path '{file_path}'.")
            headers = _github_read_headers(repo_info, owner, repo)

            # Without the token if GitHub rejects it (#128)
            token_rejected = False
            for attempt_headers in _github_header_attempts(headers):
                async with session.get(api_url, headers=attempt_headers) as response:
                    if _retry_without_token(response.status, attempt_headers):
                        token_rejected = True
                        continue
                    if response.status == 404 and token_rejected:
                        # The anonymous retry cannot see a private file:
                        # report the rejected token, not a missing file.
                        raise _token_rejected_error(owner, repo)
                    if response.status == 404:
                        if not _repo_is_restricted(repo_info):
                            visible = await _publicly_visible(
                                session, owner, repo, api_url=repo_api,
                                expected_id=_recorded_github_id(repo_info),
                            )
                            if visible is False:
                                # GitHub answers 404 for a private repo too
                                await _deny_stale_public(repo_info, owner, repo)
                            if visible is None:
                                # The 404 may hide a repository that is no
                                # longer public: neither "not found" nor a
                                # demotion, a retry (#132 review).
                                raise ToolExecutionError(
                                    f"GitHub did not return '{file_path}' from '{owner}/{repo}' "
                                    "and could not confirm that the repository is still "
                                    "public. Try again in a few minutes."
                                )
                        raise ToolExecutionError(f"File not found: {file_path}")
                    elif response.status == 403:
                        raise ToolExecutionError(_github_forbidden_message(attempt_headers))
                    response.raise_for_status()
                    file_data = await response.json()

                    # Check rate limit
                    await check_github_rate_limit(response.headers)

                    # Check if it's a file (not directory)
                    if file_data.get("type") != "file":
                        raise ToolExecutionError(f"Path is not a file: {file_path}")

                    # Check file size. A line range may come from a larger
                    # file (up to what GitHub returns inline); the limit
                    # then applies to the lines returned.
                    file_size_kb = file_data.get("size", 0) / 1024
                    ranged = bool(line_start or line_end)
                    ranged_max_kb = max(MAX_RANGED_FILE_KB, max_file_size_kb)
                    if file_size_kb > ranged_max_kb:
                        raise ToolExecutionError(
                            f"File too large: {file_size_kb:.1f}KB. Files over "
                            f"{ranged_max_kb}KB cannot be read, even in parts; use "
                            "search_codebase to find what you need in it."
                        )
                    if file_size_kb > max_file_size_kb and not ranged:
                        raise ToolExecutionError(_whole_file_too_large(
                            file_size_kb, max_file_size_kb))

                    # Decode base64 content
                    content = file_data.get("content", "")
                    if not content:
                        raise ToolExecutionError("File has no content")

                    # UTF-16 with a byte-order mark is decoded as the
                    # repository search reads it, so line ranges match its
                    # line numbers (#132 review).
                    from app.repo_search import decode_file_text
                    file_content = decode_file_text(
                        base64.b64decode(content), errors="ignore")
                    content_hash = file_data.get("sha")

                    # Cache the full file content
                    if use_cache:
                        await cache.set_file_content(
                            owner, repo, file_path, file_content, content_hash,
                            binding=binding,
                        )
                        log.info(f"Cached file content: {owner}/{repo}/{file_path}")

                    file_content = _filter_repo_content(file_content, repo_info)

                    # Apply line range if specified
                    if line_start or line_end:
                        return _numbered_file_slice(
                            file_content, line_start, line_end, max_file_size_kb)

                    # The decoded text can be larger than the file (UTF-16):
                    # the per-read limit applies to what is returned.
                    _check_read_size(file_content, max_file_size_kb, ranged=False)

                    # Return with line numbers
                    lines = _split_lines(file_content)
                    numbered_lines = [f"{i + 1:5d}→{line}" for i, line in enumerate(lines)]
                    return "\n".join(numbered_lines)

    except ToolExecutionError:
        raise
    except Exception as e:
        log.error("GitHub file fetch failed: %s", e, exc_info=True)
        raise ToolExecutionError(f"Failed to fetch file ({type(e).__name__}).")


async def search_repository(
    repo_url: str,
    query: str,
    file_pattern: str = "*",
    search_type: str = "code",
    max_results: int = 5,
    guild_id: Optional[Any] = None,
    user_id: Optional[Any] = None,
    requester: Optional[Any] = None,
) -> str:
    """Search code in a GitHub repository with caching.

    Args:
        repo_url: GitHub repository URL (e.g., https://github.com/owner/repo or owner/repo)
        query: Search query (code snippet, function name, pattern, etc.)
        file_pattern: File pattern filter (e.g., '*.py', 'src/**/*.ts')
        search_type: Type of search ('code', 'symbols', 'docs')
        max_results: Maximum number of results to return
        guild_id: Guild the request originates from (for authorization)
        user_id: Discord user ID of the requester (for authorization)

    Returns:
        Formatted search results as markdown

    Raises:
        ToolExecutionError: If search fails or access is denied
    """
    from app.repo_search import LOWER_BOUND_NOTES, RepoSearchManager, RepositoryIdentityError

    # Authorize against the indexed-repo registry before touching GitHub
    repo_info = await authorize_indexed_repo(
        repo_url, guild_id=guild_id, user_id=user_id, requester=requester, query_type="search",
        query_text=query, check_query_policy=True,
    )
    from app.repo_search import validate_file_pattern
    try:
        validate_file_pattern(file_pattern)
    except ValueError as e:
        raise ToolExecutionError(str(e))

    # Validate and parse repository URL
    owner, repo = validate_repo_url(repo_url)
    if not _repo_is_restricted(repo_info) and _recorded_github_id(repo_info) is None:
        # Its results would be refused after the search anyway (no id to
        # confirm it is still public): refuse before cloning or scanning
        # (#132 review). Raises.
        await _confirm_still_public(repo_info, owner, repo)

    try:
        # Initialize search manager
        cache = get_cache_manager()
        # No explicit token: let RepoSearchManager resolve a per-owner
        # fine-grained token per request (it falls back to GITHUB_TOKEN).
        search_manager = RepoSearchManager(cache)

        # Perform search
        result = await search_manager.search_codebase(
            repo_owner=owner,
            repo_name=repo,
            query=query,
            file_pattern=file_pattern,
            search_type=search_type,
            max_results=max_results,
            context_lines=3,
            use_cache=_shared_cache_ok(repo_info),
            require_public=not _repo_is_restricted(repo_info),
            # GitHub code search goes by name: every result of a restricted
            # row must come from the repository its grants were issued for.
            expected_repo_id=(
                repo_info.get("github_id") if _repo_is_restricted(repo_info) else None
            ),
            # The shared cache key carries the row's generation, so a search
            # in flight during a cleanup writes under a key no later read
            # uses (#132 review).
            cache_binding=_cache_binding(repo_info),
            # A new anonymous search clone must be the indexed repository.
            indexed_repo_id=(
                None if _repo_is_restricted(repo_info) else _recorded_github_id(repo_info)
            ),
        )
        # A public row's results may come from the shared cache or a reused
        # checkout, neither of which asks GitHub: they are returned only
        # while GitHub still shows the repository publicly (#132 review).
        await _confirm_still_public(repo_info, owner, repo)

        # Format results as markdown
        output = []
        output.append(f"# Search Results for '{query}' in {owner}/{repo}\n")
        output.append(f"**Method:** {result.search_method}")
        notes = list(getattr(result, "notes", None) or [])
        for note in notes:
            output.append(f"⚠️ {note}")
        # GitHub stopped early, only its first page was filtered, ripgrep
        # output was skipped, or the built-in search skipped a large file:
        # the count is what was seen, a lower bound (#132 review).
        lower_bound = any(note in LOWER_BOUND_NOTES for note in notes)
        is_local = str(result.search_method or "").startswith("local")
        # GitHub's total_count counts matching files; one file can give
        # several snippets, or none (#132 review).
        count_label = "Total matches" if is_local else "Matching files"
        unit = "results" if is_local else "snippets"
        shown = len(result.results)
        if result.truncated and is_local:
            # A local search stops at the cap: the true total is unknown
            # (#132 review).
            output.append(f"**{count_label}:** more than {result.total_count}")
        elif lower_bound:
            output.append(f"**{count_label}:** at least {result.total_count}")
        else:
            output.append(f"**{count_label}:** {result.total_count}")
        # The cap message only when the cap itself dropped a result; a page
        # cut short by pagination or an incomplete search gets the partial
        # message. A local search stops only at the cap (#132 review).
        capped = (result.truncated and shown >= max_results) if is_local else bool(
            getattr(result, "capped", False))
        if capped:
            output.append(f"⚠️ Results truncated to {max_results} {unit}")
        elif result.truncated:
            # Cut short before the snippet limit (an incomplete or filtered
            # page), not by it.
            output.append("⚠️ Only part of the results could be shown; more may exist.")
        output.append(f"**Showing:** {shown} {unit}\n")

        if not result.results:
            if lower_bound:
                if result.search_method == "local_builtin":
                    source = "the files the built-in search could read"
                elif is_local:
                    source = "the output ripgrep could read"
                else:
                    source = "the results GitHub returned"
                output.append(
                    f"\n❌ No matches in {source}; the search was "
                    "incomplete, so matches may still exist.")
            elif not is_local and result.total_count:
                output.append(
                    f"\n❌ GitHub reported {result.total_count} matching file(s), but "
                    "no snippet of them could be shown.")
            elif not is_local:
                # GitHub searches only the default branch and skips files
                # above its size limit, without saying so: a zero is a zero
                # for what it searched, not for the repository (#132 review).
                output.append(
                    "\n❌ No matches in GitHub's searchable files (the default branch; "
                    "files above GitHub's size limit are not searched).")
            else:
                output.append("\n❌ No matches found.")
            return "\n".join(output)

        output.append("\n---\n")

        for i, match in enumerate(result.results, 1):
            if is_local:
                output.append(f"## Result {i}: `{match.file_path}:{match.line_number}`\n")
            else:
                # GitHub code search gives offsets within its fragment, not
                # the line in the file: no line number is shown (#132 review).
                output.append(
                    f"## Result {i}: `{match.file_path}` (line unknown: GitHub "
                    "search snippet)\n")
            output.append("```")

            # Show context before
            if match.context_before:
                for ctx_line in match.context_before[-2:]:  # Show last 2 lines
                    output.append(f"  {ctx_line}")

            # Show matching line (highlighted)
            output.append(f"→ {match.line_content}")

            # Show context after
            if match.context_after:
                for ctx_line in match.context_after[:2]:  # Show first 2 lines
                    output.append(f"  {ctx_line}")

            output.append("```\n")

        output.append("---")
        output.append(f"\n💡 Use `get_file_content` tool to see full file content")

        return _filter_repo_content("\n".join(output), repo_info)

    except ToolExecutionError:
        raise
    except RepositoryIdentityError as e:
        log.warning("Refusing search results for %s/%s: %s", owner, repo, e)
        # Named by the authorized row's scope: a rebuild in a server would
        # leave an inherited global row unreconciled (#132 review).
        who, where = _rebuild_scope(repo_info)
        who = who[0].upper() + who[1:]
        if not _repo_is_restricted(repo_info):
            raise ToolExecutionError(
                f"'{owner}/{repo}' on GitHub is no longer the repository that was "
                f"indexed, so it was not searched. {who} can re-index it with "
                f"`/repo index repo_url:{owner}/{repo} rebuild:True` {where}."
            )
        raise ToolExecutionError(
            f"'{owner}/{repo}' on GitHub is no longer the repository your access was "
            f"granted for. Access denied. {who} can re-check it with "
            f"`/repo index repo_url:{owner}/{repo} rebuild:True` {where}."
        )
    except Exception as e:
        log.error("Repository search failed: %s", e, exc_info=True)
        # Chained, so a timeout or lost connection stays retryable (ops #157).
        raise ToolExecutionError(f"Failed to search repository ({type(e).__name__}).") from e


# ============================================================================
# Repository tool schemas (shared by the pipeline registry and the legacy
# litellm tool path so both expose identical definitions)
# ============================================================================

FETCH_GITHUB_REPO_TOOL: Dict[str, Any] = {
    "name": "fetch_github_repo",
    "description": "Fetch and analyze a GitHub repository. Use this when the user shares a GitHub URL or asks you to review, explain, or analyze a GitHub project. Returns README, file structure, and repo metadata.",
    "parameters": {
        "type": "object",
        "properties": {
            "repo_url": {
                "type": "string",
                "description": "GitHub repository URL (e.g., 'https://github.com/owner/repo' or 'owner/repo')"
            }
        },
        "required": ["repo_url"]
    }
}

GET_FILE_CONTENT_TOOL: Dict[str, Any] = {
    "name": "get_file_content",
    "description": "Retrieve the content of a specific file from a GitHub repository. Use this when you need to see the full content of a file or specific lines of code.",
    "parameters": {
        "type": "object",
        "properties": {
            "repo_url": {
                "type": "string",
                "description": "GitHub repository URL (e.g., 'https://github.com/owner/repo' or 'owner/repo')"
            },
            "file_path": {
                "type": "string",
                "description": "Path to the file within the repository (e.g., 'src/main.py', 'README.md')"
            },
            "line_start": {
                "type": "integer",
                "description": (
                    "Optional: Starting line number for partial file retrieval (1-indexed). "
                    "A file too large to read whole can be read in parts this way."
                )
            },
            "line_end": {
                "type": "integer",
                "description": "Optional: Ending line number for partial file retrieval (inclusive)"
            }
        },
        "required": ["repo_url", "file_path"]
    }
}

SEARCH_CODEBASE_TOOL: Dict[str, Any] = {
    "name": "search_codebase",
    "description": "Search code in a GitHub repository. Use this when users ask about specific code, functions, classes, or patterns in a project. Searches using GitHub API (with token) or local ripgrep (fallback).",
    "parameters": {
        "type": "object",
        "properties": {
            "repo_url": {
                "type": "string",
                "description": "GitHub repository URL (e.g., 'https://github.com/owner/repo' or 'owner/repo')"
            },
            "query": {
                "type": "string",
                "description": "Search query (code snippet, function name, class name, pattern, etc.)"
            },
            "file_pattern": {
                "type": "string",
                "description": "File pattern filter (e.g., '*.py', 'src/**/*.ts'). Default: all files (*)"
            },
            "search_type": {
                "type": "string",
                "enum": ["code", "symbols", "docs"],
                "description": "Type of search: 'code' (default) for code content, 'symbols' for functions/classes, 'docs' for documentation"
            },
            "max_results": {
                "type": "integer",
                "description": "Maximum number of results to return (default: 5, max: 20)"
            }
        },
        "required": ["repo_url", "query"]
    }
}

LIST_SYMBOLS_TOOL: Dict[str, Any] = {
    "name": "list_symbols",
    "description": "List all functions, classes (also C structs, enums and typedefs), methods, or macros (C #define, assembly EQU and MACRO) in an indexed repository. Use this for API discovery and understanding code structure. Works only on a repository that has been indexed.",
    "parameters": {
        "type": "object",
        "properties": {
            "repo_url": {
                "type": "string",
                "description": "GitHub repository URL (e.g., 'https://github.com/owner/repo' or 'owner/repo')"
            },
            "symbol_type": {
                "type": "string",
                "enum": ["all", "function", "class", "method", "macro"],
                "description": "Type of symbols to list: 'all' (default), 'function', 'class', 'method', or 'macro'"
            },
            "symbol_name": {
                "type": "string",
                "description": "Optional: Filter symbols by name pattern (supports wildcards with %)"
            },
            "limit": {
                "type": "integer",
                "description": "Maximum number of symbols to return (default: 50, max: 200)"
            }
        },
        "required": ["repo_url"]
    }
}

_REPO_TOOL_SPECS: List[Dict[str, Any]] = [
    FETCH_GITHUB_REPO_TOOL,
    GET_FILE_CONTENT_TOOL,
    SEARCH_CODEBASE_TOOL,
    LIST_SYMBOLS_TOOL,
]


# ============================================================================
# Pipeline Tool Registry (new tool pipeline)
# ============================================================================


def get_pipeline_registry() -> ToolRegistry:
    """Create a fresh ToolRegistry with all migrated pipeline tools registered.

    Returns a registry containing:
    - web_search (inline): Web search via Serper API
    - search_channel_messages (inline): Search current Discord channel history
    - create_file (deferred): Generate a file attachment
    - read_attachment_content (inline): Read a cached attachment
    - create_report (deferred): Create a bug report / feature suggestion
    - search_thread_messages / search_support_history / update_thread_status
      (inline): Support modernization tools
    - fetch_github_repo / get_file_content / search_codebase / list_symbols
      (inline): Repository tools with authorization bound to the ToolContext
      requester and guild
    """
    registry = ToolRegistry()

    # ------------------------------------------------------------------
    # 1. web_search (inline)
    # ------------------------------------------------------------------
    @registry.register(
        name="web_search",
        description=(
            "Search the web for current information. Returns text snippets "
            "from top search results. Useful for recent events, documentation, "
            "or anything not in the conversation context."
        ),
        parameters={
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "The search query to look up on the web",
                },
                "max_results": {
                    "type": "integer",
                    "description": "Maximum number of results to return (default: 3)",
                },
            },
            "required": ["query"],
        },
        execution_mode="inline",
    )
    async def _web_search_handler(
        *, query: str, max_results: int = 3, ctx: ToolContext
    ) -> ToolResult:
        api_key = os.getenv("SERPER_API_KEY")
        if not api_key:
            return ToolResult(
                content="Web search is not configured (SERPER_API_KEY missing).",
                status="error",
            )
        try:
            snippets = await web_search(query, max_results=max_results)
            if not snippets:
                return ToolResult(
                    content=f"No results found for: {query}", status="success"
                )
            return ToolResult(content="\n\n".join(snippets), status="success")
        except ToolExecutionError as exc:
            return ToolResult(content=str(exc), status="error")

    # ------------------------------------------------------------------
    # 2. search_channel_messages (inline)
    # ------------------------------------------------------------------
    @registry.register(
        name="search_channel_messages",
        description=(
            "Search or retrieve Discord channel message history. Use for finding "
            "specific messages OR summarizing conversations. Searches the current "
            "channel by keyword matching."
        ),
        parameters={
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": (
                        "Keywords to search for in channel messages"
                    ),
                },
                "max_results": {
                    "type": "integer",
                    "description": "Maximum number of results to return (default: 10, max: 50)",
                },
            },
            "required": ["query"],
        },
        execution_mode="inline",
    )
    async def _search_channel_messages_handler(
        *, query: str, max_results: int = 10, ctx: ToolContext
    ) -> ToolResult:
        channel = ctx.discord_channel
        if channel is None:
            return ToolResult(
                content="No Discord channel available for message search.",
                status="error",
            )

        max_results = min(max(1, max_results), 50)
        keywords = query.lower().split()
        matches: list[str] = []

        try:
            async for msg in channel.history(limit=200):
                if msg.author.bot and msg.author.id not in ALLOWED_BOT_IDS:
                    continue
                content_lower = msg.content.lower()
                if any(kw in content_lower for kw in keywords):
                    ts = msg.created_at.strftime("%Y-%m-%d %H:%M")
                    display = msg.author.display_name
                    snippet = msg.content[:300]
                    matches.append(f"[{ts}] {display}: {snippet}")
                    if len(matches) >= max_results:
                        break
        except Exception as exc:
            log.error("search_channel_messages failed: %s", exc, exc_info=True)
            return ToolResult(
                content=f"Failed to search channel: {safe_error_text(exc)}", status="error"
            )

        if not matches:
            return ToolResult(
                content=f"No messages found matching: {query}", status="success"
            )
        return ToolResult(content="\n".join(matches), status="success")

    # ------------------------------------------------------------------
    # 3. create_file (deferred)
    # ------------------------------------------------------------------
    @registry.register(
        name="create_file",
        description=(
            "Create a file attachment to send to the user. Use this to generate "
            "code files, config files, scripts, or any other text-based files the "
            "user requests."
        ),
        parameters={
            "type": "object",
            "properties": {
                "filename": {
                    "type": "string",
                    "description": (
                        "Name of the file including extension "
                        "(e.g., 'script.py', 'config.json', 'README.md')"
                    ),
                },
                "content": {
                    "type": "string",
                    "description": (
                        "Full content of the file. This should be the complete, "
                        "working file content."
                    ),
                },
                "description": {
                    "type": "string",
                    "description": (
                        "Brief description of what the file contains and how to "
                        "use it (1-2 sentences)"
                    ),
                },
            },
            "required": ["filename", "content"],
        },
        execution_mode="deferred",
    )
    async def _create_file_handler(
        *, filename: str, content: str, description: str = "", ctx: ToolContext
    ) -> ToolResult:
        request = FileGenerationRequest(
            filename=filename, content=content, description=description
        )
        return ToolResult(
            content=f"File '{filename}' ready to send.",
            status="success",
            deferred_action=request,
        )

    # ------------------------------------------------------------------
    # 4. read_attachment_content (inline)
    # ------------------------------------------------------------------
    @registry.register(
        name="read_attachment_content",
        description=(
            "Read the full content of a file attachment that was previously "
            "shown as a preview. Use this when you need to see the complete "
            "content of a file that was truncated or shown as metadata only."
        ),
        parameters={
            "type": "object",
            "properties": {
                "filename": {
                    "type": "string",
                    "description": (
                        "Name of the file to read (exactly as shown in the "
                        "preview, e.g., 'script.py', 'data.json')"
                    ),
                },
                "start_line": {
                    "type": "integer",
                    "description": "Optional first line to read (1-based).",
                },
                "end_line": {
                    "type": "integer",
                    "description": "Optional last line to read (inclusive).",
                },
                "start_char": {
                    "type": "integer",
                    "description": (
                        "Optional characters of start_line to skip, to continue "
                        "inside a very long line (as a cut result says)."
                    ),
                },
                "copy": {
                    "type": "string",
                    "description": (
                        "When continuing a cut read, the copy id the cut result "
                        "names, so the rest comes from the same file."
                    ),
                },
            },
            "required": ["filename"],
        },
        execution_mode="inline",
    )
    async def _read_attachment_handler(
        *,
        filename: str,
        ctx: ToolContext,
        start_line: Optional[int] = None,
        end_line: Optional[int] = None,
        start_char: Optional[int] = None,
        copy: Optional[str] = None,
    ) -> ToolResult:
        cache = ctx.attachment_cache
        if cache is None:
            # Production path: attachments are cached per channel by
            # cache_attachment() when the preview is built (ops #136).
            filename = (filename or "").strip()
            if not filename:
                return ToolResult(content="Filename is required.", status="error")
            if not ctx.channel_id:
                return ToolResult(
                    content="Channel context not available for attachment retrieval.",
                    status="error",
                )
            try:
                text = await read_cached_attachment_text(
                    ctx.channel_id, filename, start_line, end_line, start_char,
                    reader_id=ctx.user_id,
                    can_read_here=channel_history_reader(ctx.discord_channel, ctx.user_id),
                    home_ids=channel_home_ids(ctx.discord_channel),
                    can_read_source=channel_source_reader(ctx.discord_channel, ctx.user_id),
                    copy=copy,
                )
            except ToolExecutionError as e:
                return ToolResult(content=str(e), status="error")
            return ToolResult(content=text, status="success")
        if filename not in cache:
            available = list(cache.keys())
            if available:
                return ToolResult(
                    content=(
                        f"File '{filename}' not found in cache. "
                        f"Available files: {', '.join(available)}"
                    ),
                    status="error",
                )
            return ToolResult(
                content=f"File '{filename}' not found. No attachments are cached.",
                status="error",
            )
        return ToolResult(content=cache[filename], status="success")

    # ------------------------------------------------------------------
    # 5. create_report (deferred)
    # ------------------------------------------------------------------
    @registry.register(
        name="create_report",
        description=(
            "File a bug report or feature suggestion for a project as a "
            "GitHub issue. Call it when the user has asked to report a bug, "
            "error or issue, or to suggest a feature, in this message or "
            "earlier in the same report conversation (for example, they "
            "asked to file a bug and are now answering your question about "
            "it). Do not call it for problems the user only mentions in "
            "passing. Once you know the project, category, title and "
            "details, call it right away instead of only saying that you "
            "filed it: the report is not filed unless you call this tool. "
            "The user usually sees a confirmation before it is submitted; "
            "a complete quick report is filed directly. "
            "Call it once per report."
        ),
        parameters={
            "type": "object",
            "properties": {
                "project": {
                    "type": "string",
                    "description": (
                        "Name of the project to report for "
                        "(e.g., 'ImageAI', 'ChatMaster', 'RealtyShield', 'QuickStock'). "
                        "Ask the user which project if not specified."
                    ),
                },
                "category": {
                    "type": "string",
                    "enum": ["error", "suggestion"],
                    "description": (
                        "Type of report: 'error' for bugs/issues, "
                        "'suggestion' for feature requests and general feedback."
                    ),
                },
                "title": {
                    "type": "string",
                    "description": "Brief summary title for the report (max 200 chars).",
                },
                "details": {
                    "type": "string",
                    "description": (
                        "The full description of the issue or suggestion in the "
                        "user's own words: everything they said about it, not "
                        "just the title (max 3000 chars)."
                    ),
                },
                "extra_labels": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": (
                        "Optional labels the user asked for, e.g. a priority. "
                        + _REPORT_LABEL_CHOICES
                        + " If the user asks which labels exist, list these."
                    ),
                },
            },
            "required": ["project", "category", "title", "details"],
        },
        execution_mode="deferred",
    )
    async def _create_report_handler(
        *,
        project: str,
        category: str,
        title: str,
        details: str,
        extra_labels: list[str] | None = None,
        ctx: ToolContext,
    ) -> ToolResult:
        request = ReportCreationRequest(
            project=project,
            category=category,
            title=title,
            details=details,
            extra_labels=extra_labels,
        )
        return ToolResult(
            content=(
                f"Report '{request.title}' for {project} is queued for "
                "filing. Do not call create_report again for this report."
            ),
            status="success",
            deferred_action=request,
        )

    # ------------------------------------------------------------------
    # 6. search_thread_messages (inline) — Support Modernization
    # ------------------------------------------------------------------
    @registry.register(
        name="search_thread_messages",
        description=(
            "Search messages in the current Discord thread using the indexed "
            "message store. Returns matching messages with author, timestamp, "
            "and content. Use this before search_channel_messages for thread context."
        ),
        parameters={
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Keywords to search for in thread messages",
                },
                "max_results": {
                    "type": "integer",
                    "description": "Maximum results to return (default: 10)",
                },
            },
            "required": ["query"],
        },
        execution_mode="inline",
    )
    async def _search_thread_messages_handler(
        *, query: str, max_results: int = 10, ctx: ToolContext
    ) -> ToolResult:
        if not ctx.storage:
            return ToolResult(content="Storage not available.", status="error")
        channel = ctx.discord_channel
        if channel is None:
            return ToolResult(content="No channel context available.", status="error")

        import discord
        thread_id = str(channel.id) if isinstance(channel, discord.Thread) else None
        if not thread_id:
            return ToolResult(
                content="Not in a thread. Use search_channel_messages instead.",
                status="error",
            )

        try:
            results = await ctx.storage.search_message_index(
                query=query,
                guild_id=str(ctx.guild_id) if ctx.guild_id else "0",
                thread_id=thread_id,
                limit=min(max(1, max_results), 30),
            )
            if not results:
                return ToolResult(
                    content=f"No thread messages found matching: {query}",
                    status="success",
                )
            lines = []
            for row in results:
                author = row.get("author_id", "unknown")
                ts = row.get("timestamp", "")
                content = (row.get("content", ""))[:300]
                lines.append(f"[{ts}] {author}: {content}")
            return ToolResult(content="\n".join(lines), status="success")
        except Exception as exc:
            log.error("search_thread_messages failed: %s", exc, exc_info=True)
            return ToolResult(content=f"Search failed: {safe_error_text(exc)}", status="error")

    # ------------------------------------------------------------------
    # 7. search_support_history (inline) — Support Modernization
    # ------------------------------------------------------------------
    @registry.register(
        name="search_support_history",
        description=(
            "Search past support threads and conversations across the guild. "
            "Use this to find previous discussions, similar issues, prior "
            "workarounds, or what was decided about a topic."
        ),
        parameters={
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Keywords to search for in support history",
                },
                "max_results": {
                    "type": "integer",
                    "description": "Maximum results to return (default: 5)",
                },
            },
            "required": ["query"],
        },
        execution_mode="inline",
    )
    async def _search_support_history_handler(
        *, query: str, max_results: int = 5, ctx: ToolContext
    ) -> ToolResult:
        if not ctx.storage:
            return ToolResult(content="Storage not available.", status="error")
        if not ctx.guild_id:
            return ToolResult(
                content="Support history search is only available inside a server.",
                status="error",
            )

        guild = getattr(ctx.discord_channel, "guild", None)
        member = await _resolve_member(guild, ctx.user_id)
        if member is None:
            return ToolResult(
                content="Cannot verify your channel access; support history search denied.",
                status="error",
            )

        def _requester_can_view(row: Dict[str, Any]) -> bool:
            for key in ("thread_id", "channel_id"):
                raw_id = row.get(key)
                if not raw_id:
                    continue
                try:
                    channel = guild.get_channel_or_thread(int(raw_id))
                except (TypeError, ValueError):
                    return False
                if channel is not None:
                    return bool(channel.permissions_for(member).view_channel)
            return False

        max_results = min(max(1, max_results), 20)
        try:
            results = await ctx.storage.search_message_index(
                query=query,
                guild_id=str(ctx.guild_id),
                limit=50,
            )
            visible = [row for row in results if _requester_can_view(row)]
            visible = visible[:max_results]
            if not visible:
                return ToolResult(
                    content=f"No support history found matching: {query}",
                    status="success",
                )
            lines = []
            for row in visible:
                thread_id = row.get("thread_id", "")
                author = row.get("author_id", "unknown")
                ts = row.get("timestamp", "")
                content = (row.get("content", ""))[:200]
                jump = row.get("jump_url", "")
                line = f"[{ts}] {author}: {content}"
                if jump:
                    line += f"\n  Link: {jump}"
                if thread_id:
                    line += f"\n  Thread: {thread_id}"
                lines.append(line)
            return ToolResult(content="\n\n".join(lines), status="success")
        except Exception as exc:
            log.error("search_support_history failed: %s", exc, exc_info=True)
            return ToolResult(content=f"Search failed: {safe_error_text(exc)}", status="error")

    # ------------------------------------------------------------------
    # 8. update_thread_status (inline) — Support Modernization
    # ------------------------------------------------------------------
    @registry.register(
        name="update_thread_status",
        description=(
            "Update the status of a support thread. Use when a moderator or "
            "the bot determines the thread status should change (e.g., from "
            "'open' to 'investigating', 'waiting', 'resolved', or 'closed')."
        ),
        parameters={
            "type": "object",
            "properties": {
                "thread_id": {
                    "type": "string",
                    "description": "Discord thread ID to update",
                },
                "status": {
                    "type": "string",
                    "enum": ["open", "investigating", "waiting", "resolved", "closed"],
                    "description": "New status for the thread",
                },
                "summary": {
                    "type": "string",
                    "description": "Optional updated summary of the thread",
                },
            },
            "required": ["thread_id", "status"],
        },
        execution_mode="inline",
    )
    async def _update_thread_status_handler(
        *, thread_id: str, status: str, summary: Optional[str] = None, ctx: ToolContext
    ) -> ToolResult:
        if not ctx.storage:
            return ToolResult(content="Storage not available.", status="error")

        valid_statuses = {"open", "investigating", "waiting", "resolved", "closed"}
        if status not in valid_statuses:
            return ToolResult(
                content=f"Invalid status '{status}'. Must be one of: {', '.join(sorted(valid_statuses))}",
                status="error",
            )

        if not ctx.guild_id or not ctx.user_id:
            return ToolResult(
                content="Thread status can only be updated from inside a server.",
                status="error",
            )

        try:
            thread_record = await ctx.storage.get_support_thread(thread_id)
        except Exception as exc:
            log.error("update_thread_status lookup failed: %s", exc, exc_info=True)
            return ToolResult(content=f"Update failed: {safe_error_text(exc)}", status="error")

        if not thread_record or str(thread_record.get("guild_id")) != str(ctx.guild_id):
            return ToolResult(
                content=f"Thread {thread_id} was not found in this server.",
                status="error",
            )

        guild = getattr(ctx.discord_channel, "guild", None)
        member = await _resolve_member(guild, ctx.user_id)
        perms = getattr(member, "guild_permissions", None)
        is_moderator = bool(
            perms
            and (perms.administrator or perms.manage_roles or perms.manage_channels)
        )
        is_owner = str(thread_record.get("author_id")) == str(ctx.user_id)
        if not (is_moderator or is_owner):
            return ToolResult(
                content=(
                    "Only moderators or the thread owner can update this "
                    "thread's status."
                ),
                status="error",
            )

        try:
            kwargs = {"status": status}
            if summary:
                kwargs["summary"] = summary
            await ctx.storage.update_support_thread(thread_id, **kwargs)
            return ToolResult(
                content=f"Thread {thread_id} status updated to '{status}'.",
                status="success",
            )
        except Exception as exc:
            log.error("update_thread_status failed: %s", exc, exc_info=True)
            return ToolResult(content=f"Update failed: {safe_error_text(exc)}", status="error")

    # ------------------------------------------------------------------
    # 9. fetch_github_repo (inline) — repository tools bind authorization
    #    to the requesting user and guild from the ToolContext
    # ------------------------------------------------------------------
    @registry.register(
        name=FETCH_GITHUB_REPO_TOOL["name"],
        description=FETCH_GITHUB_REPO_TOOL["description"],
        parameters=FETCH_GITHUB_REPO_TOOL["parameters"],
        execution_mode="inline",
    )
    async def _fetch_github_repo_handler(
        *, repo_url: str, ctx: ToolContext
    ) -> ToolResult:
        return await _repo_tool_result(fetch_github_info(
                repo_url, guild_id=ctx.guild_id, user_id=ctx.user_id,
                requester=await _ctx_requester(ctx),
        ))

    # ------------------------------------------------------------------
    # 10. get_file_content (inline)
    # ------------------------------------------------------------------
    @registry.register(
        name=GET_FILE_CONTENT_TOOL["name"],
        description=GET_FILE_CONTENT_TOOL["description"],
        parameters=GET_FILE_CONTENT_TOOL["parameters"],
        execution_mode="inline",
    )
    async def _get_file_content_handler(
        *,
        repo_url: str,
        file_path: str,
        line_start: Optional[int] = None,
        line_end: Optional[int] = None,
        ctx: ToolContext,
    ) -> ToolResult:
        return await _repo_tool_result(get_github_file_content(
                repo_url, file_path, line_start, line_end,
                guild_id=ctx.guild_id, user_id=ctx.user_id,
                requester=await _ctx_requester(ctx),
        ))

    # ------------------------------------------------------------------
    # 11. search_codebase (inline)
    # ------------------------------------------------------------------
    @registry.register(
        name=SEARCH_CODEBASE_TOOL["name"],
        description=SEARCH_CODEBASE_TOOL["description"],
        parameters=SEARCH_CODEBASE_TOOL["parameters"],
        execution_mode="inline",
    )
    async def _search_codebase_handler(
        *,
        repo_url: str,
        query: str,
        file_pattern: str = "*",
        search_type: str = "code",
        max_results: int = 5,
        ctx: ToolContext,
    ) -> ToolResult:
        max_results = min(max(1, max_results), 20)
        return await _repo_tool_result(search_repository(
                repo_url, query, file_pattern, search_type, max_results,
                guild_id=ctx.guild_id, user_id=ctx.user_id,
                requester=await _ctx_requester(ctx),
        ))

    # ------------------------------------------------------------------
    # 12. list_symbols (inline)
    # ------------------------------------------------------------------
    @registry.register(
        name=LIST_SYMBOLS_TOOL["name"],
        description=LIST_SYMBOLS_TOOL["description"],
        parameters=LIST_SYMBOLS_TOOL["parameters"],
        execution_mode="inline",
    )
    async def _list_symbols_handler(
        *,
        repo_url: str,
        symbol_type: str = "all",
        symbol_name: Optional[str] = None,
        limit: int = 50,
        ctx: ToolContext,
    ) -> ToolResult:
        limit = min(max(1, limit), 200)
        return await _repo_tool_result(list_repository_symbols(
                repo_url, symbol_type, symbol_name, limit,
                guild_id=ctx.guild_id, user_id=ctx.user_id,
                requester=await _ctx_requester(ctx),
        ))

    return registry


# ============================================================================
# Legacy Tool Definitions (for litellm native tool calling)
# ============================================================================

def get_available_tools() -> List[Dict[str, Any]]:
    """Return legacy tool definitions for litellm (non-migrated tools only).

    These are OpenAI-style function definitions that litellm will pass to
    the LLM. When the LLM wants to use a tool, it returns a tool_call in
    the response.

    NOTE: create_file, search_channel_messages, read_attachment_content, and
    create_report have been migrated to the pipeline registry. Use
    get_pipeline_registry() for those tools.
    """
    return [{"type": "function", "function": spec} for spec in _REPO_TOOL_SPECS]


async def execute_tool(
    tool_name: str,
    tool_args: Dict[str, Any],
    channel_id: Optional[int] = None,
    guild_id: Optional[int] = None,
    user_id: Optional[int] = None,
) -> Any:
    """Execute a tool call from the LLM.

    Args:
        tool_name: Name of the tool to execute
        tool_args: Arguments passed by the LLM
        channel_id: Optional channel ID for context-aware tools
        guild_id: Optional guild ID binding repository authorization
        user_id: Optional requester ID binding repository authorization

    Returns:
        Tool execution result (varies by tool)

    Raises:
        ToolExecutionError: If tool execution fails
    """
    if tool_name == "create_file":
        # Validate arguments
        filename = tool_args.get("filename", "").strip()
        content = tool_args.get("content", "")
        description = tool_args.get("description", "")

        if not filename:
            raise ToolExecutionError("Filename is required")
        if not content:
            raise ToolExecutionError("File content cannot be empty")

        # Sanitize filename (prevent path traversal)
        import re
        # Remove path separators and dangerous characters
        safe_filename = re.sub(r'[/\\:*?"<>|]', '_', filename)
        if safe_filename != filename:
            log.warning(f"Sanitized filename: {filename} -> {safe_filename}")

        # Check file size (Discord limit: 25MB for nitro, 8MB standard)
        max_size_kb = 1024  # 1MB limit for safety
        content_size_kb = len(content.encode('utf-8')) / 1024
        if content_size_kb > max_size_kb:
            raise ToolExecutionError(f"File too large ({content_size_kb:.1f}KB > {max_size_kb}KB limit)")

        # Return FileGenerationRequest for Discord client to handle
        log.info(f"File generation request: {safe_filename} ({content_size_kb:.1f}KB)")
        return FileGenerationRequest(safe_filename, content, description)

    elif tool_name == "fetch_github_repo":
        # Validate arguments
        repo_url = tool_args.get("repo_url", "").strip()
        if not repo_url:
            raise ToolExecutionError("Repository URL is required")

        # Call the fetch function
        log.info(f"Fetching GitHub repository: {repo_url}")
        result = await fetch_github_info(repo_url, guild_id=guild_id, user_id=user_id)
        return result

    elif tool_name == "get_file_content":
        # Validate arguments
        repo_url = tool_args.get("repo_url", "").strip()
        file_path = tool_args.get("file_path", "").strip()
        line_start = tool_args.get("line_start")
        line_end = tool_args.get("line_end")

        if not repo_url:
            raise ToolExecutionError("Repository URL is required")
        if not file_path:
            raise ToolExecutionError("File path is required")

        # Call the fetch function
        log.info(f"Fetching file content: {repo_url}/{file_path}")
        result = await get_github_file_content(
            repo_url, file_path, line_start, line_end,
            guild_id=guild_id, user_id=user_id,
        )
        return result

    elif tool_name == "search_codebase":
        # Validate arguments
        repo_url = tool_args.get("repo_url", "").strip()
        query = tool_args.get("query", "").strip()
        file_pattern = tool_args.get("file_pattern", "*")
        search_type = tool_args.get("search_type", "code")
        max_results = tool_args.get("max_results", 5)

        if not repo_url:
            raise ToolExecutionError("Repository URL is required")
        if not query:
            raise ToolExecutionError("Search query is required")

        # Validate max_results
        max_results = min(max(1, max_results), 20)  # Clamp between 1-20

        # Call the search function
        log.info(f"Searching codebase: {repo_url} for '{query}' (pattern: {file_pattern}, type: {search_type})")
        result = await search_repository(
            repo_url, query, file_pattern, search_type, max_results,
            guild_id=guild_id, user_id=user_id,
        )
        return result

    elif tool_name == "list_symbols":
        # Validate arguments
        repo_url = tool_args.get("repo_url", "").strip()
        symbol_type = tool_args.get("symbol_type", "all")
        symbol_name = tool_args.get("symbol_name")
        limit = tool_args.get("limit", 50)

        if not repo_url:
            raise ToolExecutionError("Repository URL is required")

        # Validate limit
        limit = min(max(1, limit), 200)  # Clamp between 1-200

        # Call the list symbols function
        log.info(f"Listing symbols in repository: {repo_url} (type: {symbol_type}, limit: {limit})")
        result = await list_repository_symbols(
            repo_url, symbol_type, symbol_name, limit,
            guild_id=guild_id, user_id=user_id,
        )
        return result

    elif tool_name == "search_channel_messages":
        # This tool requires Discord context - return a request object
        # that the Discord client will handle
        query = tool_args.get("query", "").strip()
        since_date = tool_args.get("since_date", "").strip()
        until_date = tool_args.get("until_date", "").strip()
        channel_name = tool_args.get("channel_name", "").strip()
        search_type = tool_args.get("search_type", "keyword").strip()

        # Require either a query or since_date
        if not query and not since_date:
            return "I'd like to search messages for you, but I need either keywords to search for OR a date to retrieve messages since. What would you like me to look for?"

        # Default to "*" (all messages) when only since_date is provided
        if not query and since_date:
            query = "*"

        # If channel_name specified, use "specific" scope
        scope = tool_args.get("scope", "current_channel")
        if channel_name:
            scope = "specific"

        from_user = tool_args.get("from_user")
        # Increase default max when doing date-based retrieval
        default_max = 30 if since_date else 10
        max_results = tool_args.get("max_results", default_max)

        log.info(f"Channel search request: query='{query}', since={since_date}, until={until_date}, "
                 f"channel={channel_name}, scope={scope}, type={search_type}, max={max_results}")
        return ChannelSearchRequest(
            query=query,
            scope=scope,
            from_user=from_user,
            max_results=max_results,
            since_date=since_date if since_date else None,
            until_date=until_date if until_date else None,
            channel_name=channel_name if channel_name else None,
            search_type=search_type,
        )

    elif tool_name == "read_attachment_content":
        # Read full content of a cached attachment
        filename = tool_args.get("filename", "").strip()
        start_line = tool_args.get("start_line")
        end_line = tool_args.get("end_line")

        if not filename:
            raise ToolExecutionError("Filename is required")

        if not channel_id:
            raise ToolExecutionError("Channel context not available for attachment retrieval")

        # No Discord channel here to check a recalled file's source against:
        # files recalled from another channel are refused (ops #180).
        return await read_cached_attachment_text(
            channel_id, filename, start_line, end_line, tool_args.get("start_char"),
            reader_id=user_id,
            can_read_source=lambda source, uid: False,
            copy=tool_args.get("copy"),
        )

    elif tool_name == "create_report":
        # Create a report/issue for a project
        project = tool_args.get("project", "").strip()
        category = report_category(tool_args.get("category"))
        title = tool_args.get("title", "").strip()
        details = tool_args.get("details", "").strip()

        if not project:
            raise ToolExecutionError("Project name is required. Ask the user which project this report is for.")
        if not title:
            raise ToolExecutionError("Report title is required. Ask the user for a brief summary of the issue or suggestion.")
        if not details:
            raise ToolExecutionError("Report details are required. Ask the user to describe the issue or suggestion in more detail.")

        log.info(f"Report creation request: project={project}, category={category}, title={title[:50]}...")
        return ReportCreationRequest(
            project=project,
            category=category,
            title=title,
            details=details,
            extra_labels=tool_args.get("extra_labels"),
        )

    else:
        raise ToolExecutionError(f"Unknown tool: {tool_name}")


async def list_repository_symbols(
    repo_url: str,
    symbol_type: str = "all",
    symbol_name: Optional[str] = None,
    limit: int = 50,
    guild_id: Optional[Any] = None,
    user_id: Optional[Any] = None,
    requester: Optional[Any] = None,
) -> str:
    """List symbols from an indexed repository.

    Args:
        repo_url: GitHub repository URL
        symbol_type: Symbol type filter ('all', 'function', 'class', 'method', 'macro')
        symbol_name: Optional name pattern filter
        limit: Maximum number of results
        guild_id: Guild the request originates from (for authorization)
        user_id: Discord user ID of the requester (for authorization)

    Returns:
        Formatted string with symbol listing

    Raises:
        ToolExecutionError: If repository not indexed, access denied, or error occurs
    """
    from app.storage import Storage
    import os

    try:
        # Authorize against the indexed-repo registry
        repo_info = await authorize_indexed_repo(
            repo_url, guild_id=guild_id, user_id=user_id, requester=requester,
            query_type="symbol_lookup", query_text=symbol_name or symbol_type,
        )
        owner, repo = repo_info["repo_owner"], repo_info["repo_name"]

        # Get database connection; closed on every return and error below
        # (#132 review)
        storage = Storage(_resolve_db_path())
        try:
            return await _list_symbols_with(
                storage, repo_info, owner, repo, symbol_type, symbol_name, limit
            )
        finally:
            # No WAL checkpoint: a database-wide TRUNCATE would wait on any
            # running writer (an index) for up to the busy timeout on every
            # listing. The shutdown close still checkpoints (#132 review).
            await storage.close_all_connections(checkpoint=False)

    except ToolExecutionError:
        raise
    except Exception as e:
        log.error(f"Error listing symbols: {e}", exc_info=True)
        raise ToolExecutionError(f"Failed to list symbols ({type(e).__name__}).")


async def _list_symbols_with(
    storage: Any,
    repo_info: Dict[str, Any],
    owner: str,
    repo: str,
    symbol_type: str,
    symbol_name: Optional[str],
    limit: int,
) -> str:
    """list_repository_symbols' body, with a storage the caller closes."""
    # Get repository knowledge manager
    repo_knowledge = await storage.get_repo_knowledge()

    # Search symbols
    type_filter = None if symbol_type == "all" else symbol_type
    symbols = await repo_knowledge.search_symbols(
        repo_id=repo_info['id'],
        symbol_name=symbol_name,
        symbol_type=type_filter,
        limit=limit,
        # Read only while the row is still what was authorized (#128)
        commit_sha=repo_info.get("commit_sha"),
        require_public=not _repo_is_restricted(repo_info),
        # ...and still bound to the GitHub repository and visibility
        # version it was authorized under, checked in the same SELECT
        # (#132 review)
        bind_row=True,
        github_id=_recorded_github_id(repo_info),
        visibility_version=_visibility_version(repo_info),
    )
    # Symbols are read from the local index only: for a public row, nothing
    # is returned unless GitHub still shows the repository publicly; a
    # repository that is no longer public has its row demoted here, with no
    # checkout needed (#132 review).
    await _confirm_still_public(repo_info, owner, repo)

    if not symbols:
        filter_desc = f" matching '{symbol_name}'" if symbol_name else ""
        type_desc = f" of type '{symbol_type}'" if symbol_type != "all" else ""
        return f"No symbols found{type_desc}{filter_desc} in {owner}/{repo}"

    # Format results
    result_lines = [f"# Symbols in {owner}/{repo}\n"]
    if symbol_type != "all":
        result_lines.append(f"**Type:** {symbol_type}")
    if symbol_name:
        result_lines.append(f"**Filter:** {symbol_name}")
    result_lines.append(f"**Found:** {len(symbols)} symbol{'s' if len(symbols) != 1 else ''}\n")

    # Group by file. Each symbol carries its file's path from the same
    # SELECT, so a purge after that read cannot leave a group without its
    # path, and no per-file query is needed (#132 review).
    from collections import defaultdict
    by_file = defaultdict(list)
    file_cache: Dict[int, str] = {}
    for symbol in symbols:
        by_file[symbol.file_id].append(symbol)
        if symbol.file_path is not None:
            file_cache[symbol.file_id] = symbol.file_path

    # Format symbols grouped by file
    for file_id, file_symbols in sorted(by_file.items(), key=lambda x: file_cache.get(x[0], "")):
        file_path = file_cache.get(file_id, "unknown")
        result_lines.append(f"\n## {file_path}")

        for sym in sorted(file_symbols, key=lambda s: s.line_start):
            # Format symbol entry
            type_icon = {"function": "ƒ", "class": "C", "method": "m", "property": "p", "macro": "#"}.get(sym.symbol_type, "•")
            line_range = f"{sym.line_start}"
            if sym.line_end and sym.line_end != sym.line_start:
                line_range += f"-{sym.line_end}"

            # Use qualified name if available
            name = sym.qualified_name or sym.symbol_name

            result_lines.append(f"- **{type_icon} {name}** (line {line_range})")

            # Add signature if available
            if sym.signature:
                result_lines.append(f"  ```\n  {sym.signature}\n  ```")

            # Add docstring if available (truncated)
            if sym.docstring:
                docstring_preview = sym.docstring[:100]
                if len(sym.docstring) > 100:
                    docstring_preview += "..."
                result_lines.append(f"  _{docstring_preview}_")

    if len(symbols) >= limit:
        result_lines.append(f"\n_Showing first {limit} results. Refine your search for more specific results._")

    return _filter_repo_content("\n".join(result_lines), repo_info)
