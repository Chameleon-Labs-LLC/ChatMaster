import aiosqlite
import asyncio
import json
import os
import re
import shutil
import logging
from typing import Optional, Tuple, List, Any, Dict, Union, AsyncIterator, NamedTuple
from datetime import datetime, timedelta, timezone
from contextlib import asynccontextmanager
from app.time_utils import utcnow, now_iso
from app.cost_audit import stamp as usage_stamp
from app import privacy_gate


class MemberDataDeleted(RuntimeError):
    """A chat turn's write for a member who ran /privacy delete after the
    turn began: not stored (ops #182)."""

# llm_sessions rows that only record where a route's conversation ended
# (``/llm reset`` with no session, an idle or stale session that never got a
# row). Attachment recall reads them as boundaries (ops #172); listings and
# counts of real sessions leave them out (#93).
ROUTE_END_MARKERS = ("#reset-", "#end-")
_NOT_ROUTE_END_MARKER = (
    "(conversation_id IS NULL OR ("
    + " AND ".join(f"conversation_id NOT LIKE '%{m}%'" for m in ROUTE_END_MARKERS)
    + "))"
)

# /privacy delete keeps a member's end markers on routes they share with
# others (thread routes, stored with route user 0), with the member's id
# removed: the marker holds no content, and other members' saved
# conversations need it so a reset or end still holds after a restart
# (#100, PR 114 review).
SHARED_ROUTE_MARKERS_ANONYMIZE_SQL = (
    "UPDATE llm_sessions SET user_id = '0' WHERE user_id = ? AND ("
    + " OR ".join(f"conversation_id LIKE '%:0{m}%'" for m in ROUTE_END_MARKERS)
    + ")"
)

# runtime_kv keys of saved-row end jobs not yet done (#100, PR 114 review).
ROW_END_JOB_PREFIX = "row_end_job:"

# /privacy delete removes a member's report drafts that were not filed, and
# the first-message log entries of those drafts, in every server: the drafts
# hold the member's own words. A filed draft stays as the audit record of its
# report (PR 119 review).
UNFILED_DRAFT_EVENTS_DELETE_SQL = (
    "DELETE FROM report_start_events WHERE draft_id IN "
    "(SELECT id FROM report_drafts WHERE user_id = ? AND status != 'submitted')"
)
UNFILED_DRAFTS_DELETE_SQL = (
    "DELETE FROM report_drafts WHERE user_id = ? AND status != 'submitted'"
)


async def _embeddings_table_exists(db) -> bool:
    """The vector table exists only where semantic search was turned on."""
    async with db.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'message_embeddings'"
    ) as cur:
        return await cur.fetchone() is not None


async def delete_orphan_embeddings(db) -> int:
    """Remove vectors whose message is gone, whatever removed it (ops #182)."""
    if not await _embeddings_table_exists(db):
        return 0
    cur = await db.execute(
        "DELETE FROM message_embeddings "
        "WHERE message_id NOT IN (SELECT id FROM llm_messages)"
    )
    return cur.rowcount


# A member's semantic-search vectors, removed before their messages (ops #182).
MESSAGE_EMBEDDINGS_DELETE_SQL = (
    "DELETE FROM message_embeddings WHERE message_id IN "
    "(SELECT id FROM llm_messages WHERE user_id = ?)"
)


async def delete_message_embeddings(db, user_id) -> int:
    """Remove the semantic-search vectors of a member's llm_messages rows,
    before those rows are deleted (ops #182). Without the vector table
    there is nothing to remove."""
    if not await _embeddings_table_exists(db):
        return 0
    cur = await db.execute(MESSAGE_EMBEDDINGS_DELETE_SQL, (str(user_id),))
    return cur.rowcount


# /privacy delete removes the member's messages from the retrieval index
# (message_index); the message_index_ad trigger removes them from its FTS5
# mirror (ops #182).
MESSAGE_INDEX_DELETE_SQL = "DELETE FROM message_index WHERE author_id = ?"


# Startup copies of these tables (_backup_tables) protect a migration and are
# dropped once every migration has committed (rb-0161), so they outlast a
# start only when a migration failed. /privacy delete still removes the
# member's rows from them should they remain (ops #183). The copies are made
# with CREATE TABLE AS SELECT, so they exist only on a database that was
# migrated.
MEMBER_BACKUP_TABLES = ("llm_messages_backup", "llm_sessions_backup")

# Every startup copy _backup_tables makes, by exact name. Only these are
# dropped after a successful start: never a name pattern (rb-0161).
STARTUP_BACKUP_TABLES = (
    "user_keys_backup",
    "private_channels_backup",
    "llm_sessions_backup",
    "llm_messages_backup",
)


async def delete_member_backup_rows(db, user_id) -> int:
    """Delete a member's rows from the startup backup tables (ops #183)."""
    removed = 0
    for table in MEMBER_BACKUP_TABLES:
        async with db.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
        ) as cur:
            if await cur.fetchone() is None:
                continue
        cur = await db.execute(f"DELETE FROM {table} WHERE user_id = ?", (str(user_id),))
        removed += max(cur.rowcount, 0)
    if removed:
        # The backup tables have no triggers (they are recreated at each
        # start): schedule the nightly cleanup here.
        await mark_compaction_pending(db)
    return removed


class CompactionStopped(Exception):
    """A privacy compaction run ended early for shutdown; its pending flag
    stays, so the next start runs it again (ops #183)."""


async def mark_compaction_pending(db) -> None:
    """Set the nightly compaction's pending flag, in the caller's
    transaction (ops #183)."""
    await db.execute(
        "INSERT INTO runtime_kv(key, value, updated_at) "
        "VALUES ('privacy_compaction:pending', '1', datetime('now')) "
        "ON CONFLICT(key) DO UPDATE SET value = '1', updated_at = excluded.updated_at"
    )


# Full-text indexes whose deleted entries stay in index segments until a
# merge. The nightly compaction merges them (ops #183).
FTS_TABLES = ("llm_messages_fts", "memories_fts", "message_index_fts")
# runtime_kv keys of the compaction: when it last ran, and whether the
# one-time VACUUM that clears free pages left by older deletions is done.
COMPACTION_LAST_RUN_KEY = "privacy_compaction:last_run"
COMPACTION_VACUUMED_KEY = "privacy_compaction:vacuumed"
# Set by the *_compaction_* triggers whenever indexed text is deleted or
# rewritten; cleared when a compaction starts (ops #183).
COMPACTION_PENDING_KEY = "privacy_compaction:pending"
# VACUUM in WAL mode writes a copy of the database and the whole copy again
# through the WAL, so it runs only when twice the file size, plus this
# margin, is free on the disk.
VACUUM_FREE_MARGIN_BYTES = 100 * 1024 * 1024


_COMPACTION_TZ_WARNED: set = set()


def compaction_now(timezone_name: str) -> datetime:
    """The current time in the compaction's time zone: ``timezone_name`` (an
    IANA name), or the server's local time when it is empty or unknown
    (logged once per name; Windows needs the tzdata package for IANA names)."""
    if timezone_name:
        try:
            from zoneinfo import ZoneInfo
            return datetime.now(ZoneInfo(timezone_name))
        except Exception:
            if timezone_name not in _COMPACTION_TZ_WARNED:
                _COMPACTION_TZ_WARNED.add(timezone_name)
                log.warning("Unknown compaction_timezone %r; using the server's local time",
                            timezone_name)
    return datetime.now().astimezone()


def compaction_zone(timezone_name: str):
    """The IANA zone named by compaction_timezone, or None for the server's
    local time (empty, unknown, or no time zone data)."""
    if not timezone_name:
        return None
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(timezone_name)
    except Exception:
        return None


def compaction_due(last_run_iso: Optional[str], now_local: datetime, *,
                   system_local: bool = False) -> bool:
    """Whether the nightly compaction should run now: its last run fell on an
    earlier calendar day than ``now_local`` in the same time zone. Comparing
    dates, not a computed midnight, keeps DST days right: a skipped or
    repeated hour can't make it run twice or not at all. With the server's
    local time (a fixed-offset ``now_local``), the last run is converted with
    the system's rules for its own moment (``system_local``). Checked hourly and at startup, so
    a night the bot was down is caught up at its next start (ops #183)."""
    if not last_run_iso:
        return True
    try:
        last = datetime.fromisoformat(last_run_iso)
    except ValueError:
        return True
    if last.tzinfo is None:
        last = last.replace(tzinfo=timezone.utc)
    if system_local:
        last_local = last.astimezone()
    else:
        last_local = last.astimezone(now_local.tzinfo)
    return last_local.date() < now_local.date()


# /privacy delete removes a member's unfinished row-end jobs: each names the
# member (user id, conversation id). A job on a shared thread route (user 0)
# names no member and is kept (PR 117 review).
ROW_END_JOBS_DELETE_SQL = (
    "DELETE FROM runtime_kv WHERE key >= ? AND key < ? AND "
    "CASE WHEN json_valid(value) THEN CAST(json_extract(value, '$.user_id') AS TEXT) END = ?"
)


def row_end_jobs_delete_args(user_id: int) -> tuple[str, str, str]:
    hi = ROW_END_JOB_PREFIX[:-1] + chr(ord(ROW_END_JOB_PREFIX[-1]) + 1)
    return (ROW_END_JOB_PREFIX, hi, str(int(user_id)))


_last_draft_stamp = ""


def _draft_stamp() -> str:
    """``now_iso()`` for a report draft's ``updated_at``, strictly later than
    the last one this process wrote, so two writes within one clock tick
    still differ (the interview's submit claim compares it)."""
    global _last_draft_stamp
    stamp = now_iso()
    if stamp <= _last_draft_stamp:
        last = datetime.fromisoformat(_last_draft_stamp.replace("Z", "+00:00"))
        stamp = (last + timedelta(microseconds=1)).isoformat().replace("+00:00", "Z")
    _last_draft_stamp = stamp
    return stamp

log = logging.getLogger(__name__)


class _FailureWatch(logging.Handler):
    """Notes whether a warning or worse was logged while attached."""

    def __init__(self) -> None:
        super().__init__(level=logging.WARNING)
        self.seen = False

    def emit(self, record: logging.LogRecord) -> None:
        self.seen = True

# Marks an optional argument that was not passed (None is a meaningful value).
_UNSET = object()

# A row's stored GitHub repository id as SQL: NULL unless metadata ``id`` is
# a positive JSON integer, the same rule as _valid_github_id (#132 review).
_STORED_GITHUB_ID_SQL = (
    "(CASE WHEN json_valid(metadata_json) "
    "AND json_type(metadata_json, '$.id') = 'integer' "
    "AND json_extract(metadata_json, '$.id') > 0 "
    "THEN json_extract(metadata_json, '$.id') END)"
)

# One repo_audit_log row. Parameters: repo_id, user_id, guild_id, query_text,
# query_type, blocked, block_reason, results_count, timestamp, then repo_url
# and repo_id, repo_github_id and repo_id. A URL the caller does not pass is
# taken from the index row as it is now (#72); its GitHub id is taken from the
# index only when the URL is too, and the URL only when the id is too, so a
# row never pairs one repository's URL with another's id (PR 99 review and
# council). Only an index row of the same server, or a global one, is read.
# Parameters are numbered where one is read twice.
REPO_AUDIT_INSERT_SQL = (
    "INSERT INTO repo_audit_log "
    "(repo_id, user_id, guild_id, query_text, query_type, blocked, "
    "block_reason, results_count, timestamp, repo_url, repo_github_id) "
    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, "
    "COALESCE(?10, CASE WHEN ?12 IS NULL THEN (SELECT repo_url FROM repo_index "
    "WHERE id = ?11 AND (guild_id IS NULL OR guild_id IS ?3)) END), "
    "COALESCE(?12, CASE WHEN ?10 IS NULL THEN (SELECT " + _STORED_GITHUB_ID_SQL
    + " FROM repo_index WHERE id = ?13 AND (guild_id IS NULL OR guild_id IS ?3)) END))"
)


# A report draft with contributors: only /report from-thread writes them.
_HAS_CONTRIBUTORS_SQL = (
    "(json_valid(contributors) AND json_type(contributors) = 'array' "
    "AND json_array_length(contributors) > 0)"
)


def _stored_categories(raw: object) -> list[str]:
    """A project's stored report categories. The retired "other" is read as
    "suggestion" (general feedback is filed as one now), so a project that
    listed it keeps receiving that feedback."""
    import json
    try:
        values = json.loads(raw) if raw else []
    except (TypeError, ValueError):
        return []
    if not isinstance(values, list):
        return []
    out: list[str] = []
    for value in values:
        key = "suggestion" if value == "other" else value
        if isinstance(key, str) and key not in out:
            out.append(key)
    return out


def _stored_public(value: object) -> object:
    """A stored ``public`` flag: 0 or 1 as a bool; any other value unchanged,
    so the caller blocks the target instead of guessing."""
    if isinstance(value, int) and not isinstance(value, bool) and value in (0, 1):
        return bool(value)
    return value


def _stored_private_repo(value: object) -> object:
    """A stored ``private_repo``: NULL or empty is None, a string is kept; any
    other value unchanged, so the caller blocks the target instead of reading
    it as "not set"."""
    if value is None or value == "":
        return None
    return value


def _draft_from_thread(value: object) -> bool:
    """A draft's stored ``from_thread``: NULL means unknown (a draft made
    before the column existed) and is treated as from a thread, so it is
    never filed publicly."""
    return True if value is None else bool(value)


def _valid_github_id(value: object) -> bool:
    """True for a GitHub repository id: a positive int (bool excluded)."""
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


class SelectablePersonality(NamedTuple):
    """One row of the /be personality list (see list_selectable_personalities)."""

    id: int
    name: str
    description: Optional[str]
    model_override: Optional[str]
    temperature: Optional[float]
    enable_search: bool
    enable_tools: bool


_SELECTABLE_COLS = "id, name, description, model_override, temperature, enable_search, enable_tools"


def _selectable_personalities_query(
    guild_id: Optional[int], columns: str = _SELECTABLE_COLS
) -> tuple[str, tuple]:
    """SQL for the personalities /be lists, in /be order (issue #127).

    One source for /be, its autocomplete, /be <n> resolution, the chat
    prompt roster and ``compare:``, so their lists cannot drift apart. Global
    rows plus this guild's rows, never another guild's; DMs get global rows
    only. NULL guild_id sorts first, so globals come before guild rows.
    ``columns`` is a fixed, code-supplied column list, never user input.
    """
    cols = f"SELECT {columns} FROM personality_profiles "
    not_deleted = "(deleted IS NULL OR deleted = 0)"
    if guild_id:
        return (
            cols + f"WHERE (guild_id IS NULL OR guild_id = ?) AND {not_deleted} ORDER BY guild_id, id",
            (str(guild_id),),
        )
    return cols + f"WHERE guild_id IS NULL AND {not_deleted} ORDER BY id", ()


def _selectable_row(r) -> SelectablePersonality:
    return SelectablePersonality(
        int(r[0]), r[1], r[2], r[3], r[4],
        bool(r[5]) if r[5] is not None else False,
        bool(r[6]) if r[6] is not None else True,
    )

# Command groups for category leaderboards
COMMAND_GROUPS: dict[str, list[str]] = {
    "bbs": ["location", "where", "post", "leaders", "contest_list", "contest_view",
            "contest_standing", "scan", "subscribe", "unsubscribe", "search"],
    "social": ["finger", "who", "profile", "away", "page", "reply", "tell",
               "whisper", "whispers", "plan", "plans", "wall"],
    "games": ["fortune", "roll", "eightball", "quote"],
    "private": ["create", "transfer", "set_category", "category"],
    "channel": ["exclude", "include", "list_excluded", "list_included",
                "require_key", "remove_key", "check", "join"],
    "llm": ["stats", "history", "export", "be", "personalities", "hush",
            "continue", "stop", "add", "remove", "list", "clear", "channels", "guide"],
    "personality": ["create", "show", "edit", "delete", "restore", "default"],
    "memory": ["list", "delete", "export"],
    "privacy": ["info", "export", "delete", "compliance"],
    "repo": ["index", "list", "remove", "status", "access", "audit"],
    "utility": ["ping", "stats", "options", "time", "motd", "help", "report",
                "toggleaccess", "invite_server", "invite_channel", "uninvite_channel",
                "register", "chat_export"],
    "news": ["view", "edit", "delete", "list"],
    "keys": ["grant", "revoke", "list", "mine"],
    "poll": ["vote", "polls"],  # User-level poll commands
}

# Moderator/Admin-only commands - excluded from contest stats
# These are commands that regular users cannot use
# Also includes private channel commands which are excluded from contests
MOD_ADMIN_ONLY_COMMANDS: set[str] = {
    # Private channel commands (excluded from contests, not mod/admin-only)
    "private create",
    # Moderator-only
    "private category", "invite_channel", "uninvite_channel",
    "llm history", "llm export", "wall", "channel check",
    "bbs_admin contest_create", "bbs_admin contest_edit", "bbs_admin contest_end",
    "bbs_admin contest_create_goal",
    "bbs_admin recurring_create", "bbs_admin recurring_list", "bbs_admin recurring_delete",
    "channel exclude", "channel include", "channel require_key", "channel remove_key",
    "repo index", "emulate",
    # Admin-only
    "private set_category", "private transfer",
    "channel list_excluded", "channel list_included",
    "key grant", "key revoke",
    "asset_upload",
    "multi_llm add", "multi_llm remove", "multi_llm clear",
    "personality create", "personality edit", "personality delete", "personality restore", "personality default",
    "news edit", "news delete", "news list",
    "repo remove", "repo access", "repo audit",
    "admin_restart", "admin_fast_restart", "admin_shutdown", "admin_resync_commands",
    # Poll admin commands (moderator+)
    "poll create", "poll add_image", "poll remove_image", "poll publish",
    "poll edit", "poll close", "poll delete", "poll results", "poll list",
}

# Milestone thresholds for achievements
MILESTONE_THRESHOLDS = [100, 250, 500, 1000, 2500, 5000, 10000]

# Streak milestone thresholds
STREAK_MILESTONES = [7, 30, 60, 100, 365]

SCHEMA = """
CREATE TABLE IF NOT EXISTS profiles (
    user_id TEXT NOT NULL,
    guild_id TEXT NOT NULL DEFAULT '0',
    location TEXT,
    updated_at TEXT,
    PRIMARY KEY (user_id, guild_id)
);
CREATE TABLE IF NOT EXISTS boards (
    channel_id TEXT PRIMARY KEY,
    bound_at TEXT
);
CREATE TABLE IF NOT EXISTS private_channels (
    channel_id TEXT PRIMARY KEY,
    owner_id TEXT,
    created_at TEXT
);
CREATE TABLE IF NOT EXISTS settings (
    guild_id TEXT,
    key TEXT,
    value TEXT,
    PRIMARY KEY (guild_id, key)
);
CREATE TABLE IF NOT EXISTS spam_incidents (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id TEXT NOT NULL,
    fingerprint TEXT,
    trigger_type TEXT NOT NULL,
    account_ids TEXT NOT NULL,
    sample_content TEXT,
    channels_hit TEXT,
    deleted_message_count INTEGER DEFAULT 0,
    other_messages TEXT,
    timeout_expires_at TEXT,
    alert_channel_id TEXT,
    alert_message_id TEXT,
    status TEXT NOT NULL DEFAULT 'pending',
    resolved_by TEXT,
    resolved_at TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_spam_incidents_guild ON spam_incidents(guild_id);
CREATE INDEX IF NOT EXISTS idx_spam_incidents_status ON spam_incidents(status);
CREATE TABLE IF NOT EXISTS suspicious_offenses (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    fingerprint TEXT,
    score REAL,
    reasons TEXT,
    jump_urls TEXT,
    snippet TEXT,
    status TEXT NOT NULL DEFAULT 'open',
    alert_channel_id TEXT,
    alert_message_id TEXT,
    resolved_by TEXT,
    resolved_at TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_suspicious_offenses_member ON suspicious_offenses(guild_id, user_id);
CREATE TABLE IF NOT EXISTS user_keys (
    user_id TEXT,
    guild_id TEXT,
    key TEXT,
    uses_remaining INTEGER,
    expires_at TEXT,
    created_at TEXT,
    PRIMARY KEY (user_id, guild_id, key)
);
CREATE TABLE IF NOT EXISTS channel_requirements (
    channel_id TEXT PRIMARY KEY,
    required_key TEXT NOT NULL,
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS llm_sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    scope_id TEXT NOT NULL,
    channel_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    conversation_id TEXT, -- Unique ID for isolated conversation track
    started_at TEXT NOT NULL,
    ended_at TEXT,
    user_chats INTEGER NOT NULL DEFAULT 0,
    bot_replies INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_llm_sessions_user ON llm_sessions(user_id);
CREATE INDEX IF NOT EXISTS idx_llm_sessions_scope ON llm_sessions(scope_id);
CREATE INDEX IF NOT EXISTS idx_llm_sessions_conv ON llm_sessions(conversation_id);
CREATE TABLE IF NOT EXISTS llm_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER,
    scope_id TEXT NOT NULL,
    channel_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    conversation_id TEXT, -- Track which conversation this message belongs to
    role TEXT NOT NULL, -- 'user' or 'assistant'
    content TEXT,
    created_at TEXT NOT NULL,
    is_report_context INTEGER DEFAULT 0, -- Flag for report context isolation
    restricted_repos TEXT -- JSON marks: built from a restricted repository (#42)
);
CREATE INDEX IF NOT EXISTS idx_llm_messages_user ON llm_messages(user_id);
CREATE INDEX IF NOT EXISTS idx_llm_messages_session ON llm_messages(session_id);
CREATE INDEX IF NOT EXISTS idx_llm_messages_conv ON llm_messages(conversation_id);
CREATE INDEX IF NOT EXISTS idx_llm_messages_created_at ON llm_messages(created_at);
CREATE TABLE IF NOT EXISTS bot_interactions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    user_id TEXT NOT NULL,
    scope_id TEXT,
    channel_id TEXT,
    command TEXT NOT NULL,
    options_json TEXT,
    success INTEGER,
    error TEXT
);
CREATE INDEX IF NOT EXISTS idx_bot_interactions_user ON bot_interactions(user_id);
CREATE INDEX IF NOT EXISTS idx_bot_interactions_scope ON bot_interactions(scope_id);
-- One row per model call: tokens and cost, never message content (issue 10)
CREATE TABLE IF NOT EXISTS llm_usage (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    scope_id TEXT NOT NULL,
    channel_id TEXT,
    user_id TEXT NOT NULL,
    feature TEXT NOT NULL,
    provider TEXT,
    model TEXT NOT NULL,
    prompt_tokens INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    cached_tokens INTEGER NOT NULL DEFAULT 0,
    reasoning_tokens INTEGER NOT NULL DEFAULT 0,
    total_tokens INTEGER NOT NULL DEFAULT 0,
    cost_usd REAL,
    price_source TEXT
);
CREATE INDEX IF NOT EXISTS idx_llm_usage_scope_created ON llm_usage(scope_id, created_at);
CREATE INDEX IF NOT EXISTS idx_llm_usage_user ON llm_usage(user_id);
-- Rate limiting table
CREATE TABLE IF NOT EXISTS rate_limits (
    user_id TEXT NOT NULL,
    guild_id TEXT NOT NULL,
    timestamp TEXT NOT NULL,
    PRIMARY KEY (user_id, guild_id, timestamp)
);
CREATE INDEX IF NOT EXISTS idx_rate_limits_user ON rate_limits(user_id);
CREATE INDEX IF NOT EXISTS idx_rate_limits_guild ON rate_limits(guild_id);
CREATE INDEX IF NOT EXISTS idx_rate_limits_timestamp ON rate_limits(timestamp);
-- BBS user plans (Unix-style plan files)
CREATE TABLE IF NOT EXISTS user_plans (
    user_id TEXT NOT NULL,
    guild_id TEXT NOT NULL,
    plan_text TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (user_id, guild_id)
);
CREATE INDEX IF NOT EXISTS idx_user_plans_guild ON user_plans(guild_id);
-- User away status
CREATE TABLE IF NOT EXISTS user_away (
    user_id TEXT NOT NULL,
    guild_id TEXT NOT NULL,
    away_message TEXT,
    set_at TEXT NOT NULL,
    PRIMARY KEY (user_id, guild_id)
);
CREATE INDEX IF NOT EXISTS idx_user_away_guild ON user_away(guild_id);
-- User pages (BBS-style paging system)
CREATE TABLE IF NOT EXISTS user_pages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    from_user_id TEXT NOT NULL,
    to_user_id TEXT NOT NULL,
    guild_id TEXT NOT NULL,
    message TEXT NOT NULL,
    timestamp TEXT NOT NULL,
    read INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_user_pages_to ON user_pages(to_user_id);
CREATE INDEX IF NOT EXISTS idx_user_pages_from ON user_pages(from_user_id);
CREATE INDEX IF NOT EXISTS idx_user_pages_guild ON user_pages(guild_id);
-- Message of the day cache
CREATE TABLE IF NOT EXISTS motd_cache (
    guild_id TEXT PRIMARY KEY,
    content TEXT NOT NULL,
    generated_date TEXT NOT NULL
);
-- News/announcements
CREATE TABLE IF NOT EXISTS news_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id TEXT NOT NULL,
    title TEXT NOT NULL,
    content TEXT NOT NULL,
    posted_by TEXT NOT NULL,
    posted_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_news_guild ON news_items(guild_id);
CREATE INDEX IF NOT EXISTS idx_news_posted_at ON news_items(posted_at);
-- Daily fortune cache (per-user per-guild)
CREATE TABLE IF NOT EXISTS fortune_cache (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    guild_id TEXT NOT NULL,
    fortune_text TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_fortune_user_date ON fortune_cache(user_id, guild_id, date(created_at));
-- Board subscriptions
CREATE TABLE IF NOT EXISTS board_subscriptions (
    user_id TEXT NOT NULL,
    guild_id TEXT NOT NULL,
    channel_id TEXT NOT NULL,
    subscribed_at TEXT NOT NULL,
    PRIMARY KEY (user_id, guild_id, channel_id)
);
CREATE INDEX IF NOT EXISTS idx_board_subs_user ON board_subscriptions(user_id);
CREATE INDEX IF NOT EXISTS idx_board_subs_channel ON board_subscriptions(channel_id);
    -- Assets and versioned content storage
CREATE TABLE IF NOT EXISTS assets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id TEXT,
    name TEXT NOT NULL,
    type TEXT NOT NULL,
    current_version INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    created_by TEXT NOT NULL,
    UNIQUE(guild_id, name, type)
);
CREATE TABLE IF NOT EXISTS asset_versions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    asset_id INTEGER NOT NULL,
    version INTEGER NOT NULL,
    content BLOB,
    mime_type TEXT,
    note TEXT,
    updated_by TEXT NOT NULL,
    sha256 TEXT,
    created_at TEXT NOT NULL,
    FOREIGN KEY(asset_id) REFERENCES assets(id) ON DELETE CASCADE,
    UNIQUE(asset_id, version)
    );
    -- Runtime key-value store for transient state across restarts
    CREATE TABLE IF NOT EXISTS runtime_kv (
        key TEXT PRIMARY KEY,
        value TEXT,
        updated_at TEXT
    );
    -- User reports / feedback
    CREATE TABLE IF NOT EXISTS reports (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        guild_id TEXT,
        user_id TEXT NOT NULL,
        category TEXT NOT NULL, -- 'error', 'suggestion', 'other'
        title TEXT NOT NULL,
        details TEXT,
        status TEXT NOT NULL DEFAULT 'open', -- 'open','ack','in_progress','fixed','closed','duplicate'
        duplicate_of INTEGER,
        github_issue_url TEXT, -- GitHub issue URL if auto-created
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        visibility TEXT, -- 'public' or 'private': where the GitHub issue was filed
        visibility_reason TEXT -- why a report was routed private
    );
    -- Whisper messages queue
    CREATE TABLE IF NOT EXISTS whispers (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        from_user_id TEXT NOT NULL,
        to_user_id TEXT NOT NULL,
        guild_id TEXT,
        message TEXT NOT NULL,
        created_at TEXT NOT NULL,
        read_at TEXT,
        notified INTEGER NOT NULL DEFAULT 0
    );
    CREATE INDEX IF NOT EXISTS idx_whispers_to ON whispers(to_user_id);
    CREATE INDEX IF NOT EXISTS idx_whispers_from ON whispers(from_user_id);
    CREATE INDEX IF NOT EXISTS idx_whispers_unread ON whispers(to_user_id, read_at);
    CREATE INDEX IF NOT EXISTS idx_reports_guild ON reports(guild_id);
    CREATE INDEX IF NOT EXISTS idx_reports_category ON reports(category);
    CREATE INDEX IF NOT EXISTS idx_reports_status ON reports(status);
    CREATE INDEX IF NOT EXISTS idx_reports_updated ON reports(updated_at);
    CREATE TABLE IF NOT EXISTS report_comments (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        report_id INTEGER NOT NULL,
        user_id TEXT NOT NULL,
        comment TEXT NOT NULL,
        created_at TEXT NOT NULL,
        FOREIGN KEY(report_id) REFERENCES reports(id) ON DELETE CASCADE
    );
    CREATE INDEX IF NOT EXISTS idx_report_comments_report ON report_comments(report_id);
    CREATE TABLE IF NOT EXISTS report_supports (
        report_id INTEGER NOT NULL,
        user_id TEXT NOT NULL,
        created_at TEXT NOT NULL,
        PRIMARY KEY(report_id, user_id),
        FOREIGN KEY(report_id) REFERENCES reports(id) ON DELETE CASCADE
    );
    -- Per-guild GitHub repository configuration for /report command
    CREATE TABLE IF NOT EXISTS report_repos (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        guild_id TEXT NOT NULL,
        name TEXT NOT NULL,           -- Display name (e.g., "ImageAI")
        repo TEXT NOT NULL,           -- GitHub owner/repo (e.g., "lelandg/ImageAI")
        categories TEXT NOT NULL,     -- JSON array: ["error", "suggestion"]
        enabled INTEGER DEFAULT 1,
        created_at TEXT NOT NULL,
        investigate INTEGER DEFAULT 1, -- 0 = add [skip-agent] so auto-investigation ignores issues
        public INTEGER DEFAULT 0, -- 1 = the repo is public, so issues are filed in redacted form
        private_repo TEXT, -- owner/repo that receives the full report for a public target
        UNIQUE(guild_id, name)
    );
    CREATE INDEX IF NOT EXISTS idx_report_repos_guild ON report_repos(guild_id);
    -- One row per GitHub issue the bot files (or is filing) from a report.
    -- Backs the per-user and per-guild daily caps on issue creation.
    CREATE TABLE IF NOT EXISTS report_issue_log (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        guild_id TEXT NOT NULL,       -- '0' for DMs
        user_id TEXT NOT NULL,
        repo TEXT,
        issue_url TEXT,
        created_at TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_report_issue_log_guild ON report_issue_log(guild_id, created_at);
    CREATE INDEX IF NOT EXISTS idx_report_issue_log_user ON report_issue_log(guild_id, user_id, created_at);
    -- Report attachments (screenshots) with AI descriptions
    CREATE TABLE IF NOT EXISTS report_attachments (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        report_id INTEGER NOT NULL,
        filename TEXT NOT NULL,
        url TEXT NOT NULL,           -- Discord CDN URL
        content_type TEXT,           -- image/png, image/jpeg, etc.
        file_size INTEGER,
        ai_description TEXT,         -- LLM-generated description
        created_at TEXT NOT NULL,
        FOREIGN KEY(report_id) REFERENCES reports(id) ON DELETE CASCADE
    );
    CREATE INDEX IF NOT EXISTS idx_report_attachments_report ON report_attachments(report_id);
    -- User reports (for reporting other users, not projects/repos)
    CREATE TABLE IF NOT EXISTS user_reports (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        guild_id TEXT NOT NULL,
        reporter_id TEXT NOT NULL,       -- User who submitted the report
        reported_user_id TEXT NOT NULL,  -- User being reported
        reason TEXT NOT NULL,            -- 'harassment', 'spam', 'inappropriate', 'other'
        details TEXT,                    -- Optional additional context
        status TEXT NOT NULL DEFAULT 'open',  -- 'open', 'reviewed', 'dismissed', 'actioned'
        reviewed_by TEXT,                -- Admin who reviewed
        reviewed_at TEXT,
        review_notes TEXT,               -- Admin notes on resolution
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_user_reports_guild ON user_reports(guild_id);
    CREATE INDEX IF NOT EXISTS idx_user_reports_status ON user_reports(status);
    CREATE INDEX IF NOT EXISTS idx_user_reports_reporter ON user_reports(reporter_id);
    CREATE INDEX IF NOT EXISTS idx_user_reports_reported ON user_reports(reported_user_id);
    -- Report notification preferences (for admins/mods to subscribe/unsubscribe from DM alerts)
    CREATE TABLE IF NOT EXISTS report_notification_prefs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        guild_id TEXT NOT NULL,
        user_id TEXT NOT NULL,
        notify_project_reports INTEGER DEFAULT NULL,  -- NULL = use default, 1 = on, 0 = off
        notify_user_reports INTEGER DEFAULT NULL,     -- NULL = use default, 1 = on, 0 = off
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        UNIQUE(guild_id, user_id)
    );
    CREATE INDEX IF NOT EXISTS idx_report_notif_prefs_guild_user ON report_notification_prefs(guild_id, user_id);
    -- Report interview drafts (multi-message report building)
    CREATE TABLE IF NOT EXISTS report_drafts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        guild_id TEXT NOT NULL,
        user_id TEXT NOT NULL,
        channel_id TEXT,
        thread_id TEXT,
        project TEXT,
        category TEXT,
        title TEXT,
        description TEXT,
        fields JSON,
        attachments JSON DEFAULT '[]',
        contributors JSON DEFAULT '[]',
        status TEXT DEFAULT 'active',
        messages_count INTEGER DEFAULT 0,
        last_extraction JSON,
        missing_fields JSON,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        from_thread INTEGER -- 1 = built from a Discord thread, 0 = not; NULL = unknown (made before the column), treated as 1
    );
    CREATE INDEX IF NOT EXISTS idx_report_drafts_user ON report_drafts(guild_id, user_id);
    CREATE INDEX IF NOT EXISTS idx_report_drafts_status ON report_drafts(status);
    CREATE INDEX IF NOT EXISTS idx_report_drafts_updated ON report_drafts(updated_at);
    -- Searchable report-start log entries for Hermes/report follow-up workflows
    CREATE TABLE IF NOT EXISTS report_start_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        draft_id INTEGER NOT NULL UNIQUE,
        guild_id TEXT NOT NULL,
        user_id TEXT NOT NULL,
        channel_id TEXT,
        thread_id TEXT,
        project TEXT,
        category TEXT,
        first_message TEXT NOT NULL,
        relevance TEXT NOT NULL,           -- 'software', 'non_software', 'uncertain'
        classification_reason TEXT,
        notified_channel_id TEXT,
        notified_message_id TEXT,
        notified_at TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        FOREIGN KEY(draft_id) REFERENCES report_drafts(id) ON DELETE CASCADE
    );
    CREATE INDEX IF NOT EXISTS idx_report_start_events_guild ON report_start_events(guild_id, created_at DESC);
    CREATE INDEX IF NOT EXISTS idx_report_start_events_user ON report_start_events(user_id, created_at DESC);
    CREATE INDEX IF NOT EXISTS idx_report_start_events_relevance ON report_start_events(relevance, created_at DESC);
    -- Feedback outbox: /feedback submissions queued for delivery to the
    -- ChameleonLabs VOC ingest API (Plans/Feedback_VOC_Integration.md)
    CREATE TABLE IF NOT EXISTS feedback_outbox (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        guild_id TEXT,
        user_id TEXT NOT NULL,
        display_name TEXT,
        product TEXT NOT NULL,
        feedback_type TEXT NOT NULL,
        sentiment TEXT,
        title TEXT NOT NULL,
        body TEXT NOT NULL,
        body_hash TEXT NOT NULL,
        status TEXT DEFAULT 'pending',
        attempts INTEGER DEFAULT 0,
        next_attempt_at TEXT,
        cl_suggestion_id TEXT,
        created_at TEXT NOT NULL,
        delivered_at TEXT
    );
    CREATE INDEX IF NOT EXISTS idx_feedback_outbox_due ON feedback_outbox(status, next_attempt_at);
    CREATE INDEX IF NOT EXISTS idx_feedback_outbox_user ON feedback_outbox(user_id, created_at);
    -- Multi-LLM channel configurations
    CREATE TABLE IF NOT EXISTS multi_llm_channels (
        channel_id TEXT PRIMARY KEY,
        models_json TEXT NOT NULL,
        created_by TEXT NOT NULL,
        created_at TEXT NOT NULL
    );
    -- Personality profiles for multi-LLM conversations
    CREATE TABLE IF NOT EXISTS personality_profiles (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        guild_id TEXT,
        name TEXT NOT NULL,
        description TEXT,
        system_prompt TEXT NOT NULL,
        model_override TEXT,
        temperature REAL DEFAULT 0.7,
        search_method TEXT DEFAULT 'none',
        enable_search INTEGER DEFAULT 0,
        enable_tools INTEGER DEFAULT 1,
        created_by TEXT NOT NULL,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        deleted INTEGER DEFAULT 0,
        deleted_at TEXT,
        UNIQUE(guild_id, name)
    );
    CREATE INDEX IF NOT EXISTS idx_personality_name ON personality_profiles(name);
    -- User personality preferences
    CREATE TABLE IF NOT EXISTS user_personalities (
        user_id TEXT,
        guild_id TEXT,
        profile_id INTEGER NOT NULL,
        set_at TEXT NOT NULL,
        PRIMARY KEY(user_id, guild_id),
        FOREIGN KEY(profile_id) REFERENCES personality_profiles(id) ON DELETE CASCADE
    );
    -- Guild-wide default personality override
    CREATE TABLE IF NOT EXISTS guild_personality_override (
        guild_id TEXT PRIMARY KEY,
        profile_id INTEGER NOT NULL,
        set_by TEXT NOT NULL,
        set_at TEXT NOT NULL,
        FOREIGN KEY(profile_id) REFERENCES personality_profiles(id) ON DELETE CASCADE
    );
    -- Multi-LLM conversation state tracking
    CREATE TABLE IF NOT EXISTS multi_llm_conversations (
        channel_id TEXT PRIMARY KEY,
        active INTEGER DEFAULT 0,
        current_round INTEGER DEFAULT 0,
        max_rounds INTEGER DEFAULT 3,
        mentioned_personalities TEXT,
        active_user_ids TEXT,
        started_by TEXT,
        started_at TEXT,
        last_reply_at TEXT
    );
    -- Per-channel conversation settings
    CREATE TABLE IF NOT EXISTS channel_conversation_settings (
        channel_id TEXT PRIMARY KEY,
        max_rounds INTEGER DEFAULT 3,
        compression_threshold INTEGER DEFAULT 10,
        created_at TEXT NOT NULL
    );
    -- Memory system for bot conversations
    CREATE TABLE IF NOT EXISTS memories (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id TEXT NOT NULL,
        personality_id INTEGER,
        channel_id TEXT NOT NULL,
        scope_id TEXT NOT NULL,
        content TEXT NOT NULL,
        is_explicit INTEGER DEFAULT 0,
        memory_type TEXT DEFAULT 'conversation',
        created_at TEXT NOT NULL,
        FOREIGN KEY(personality_id) REFERENCES personality_profiles(id) ON DELETE SET NULL
    );
    CREATE INDEX IF NOT EXISTS idx_memories_user ON memories(user_id);
    CREATE INDEX IF NOT EXISTS idx_memories_personality ON memories(personality_id);
    CREATE INDEX IF NOT EXISTS idx_memories_channel ON memories(channel_id);
    CREATE INDEX IF NOT EXISTS idx_memories_type ON memories(memory_type);
    CREATE INDEX IF NOT EXISTS idx_memories_explicit ON memories(is_explicit);
    -- Memory cache statistics
    CREATE TABLE IF NOT EXISTS memory_cache_stats (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id TEXT NOT NULL,
        cache_size_kb REAL NOT NULL,
        num_memories INTEGER NOT NULL,
        session_start TEXT NOT NULL,
        session_end TEXT,
        logged_at TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_cache_stats_user ON memory_cache_stats(user_id);
    CREATE INDEX IF NOT EXISTS idx_cache_stats_logged ON memory_cache_stats(logged_at);
    -- User preferences (simplified from full memory system)
    CREATE TABLE IF NOT EXISTS user_preferences (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id TEXT NOT NULL,
        scope_id TEXT NOT NULL,
        preference_key TEXT NOT NULL,
        preference_value TEXT NOT NULL,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        UNIQUE(user_id, scope_id, preference_key)
    );
    CREATE INDEX IF NOT EXISTS idx_prefs_user ON user_preferences(user_id);
    CREATE INDEX IF NOT EXISTS idx_prefs_scope ON user_preferences(scope_id);
    -- Compliance: AI Disclosure tracking (SB-243, EU AI Act)
    CREATE TABLE IF NOT EXISTS ai_disclosures (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id TEXT NOT NULL,
        guild_id TEXT,
        channel_id TEXT,
        disclosure_type TEXT NOT NULL, -- 'first_dm', 'first_guild', 'persona_switch', 'help_command'
        language TEXT NOT NULL DEFAULT 'en',
        acknowledged INTEGER DEFAULT 0,
        shown_at TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_disclosures_user ON ai_disclosures(user_id);
    CREATE INDEX IF NOT EXISTS idx_disclosures_guild ON ai_disclosures(guild_id);
    -- Compliance: Crisis event tracking (SB-243, UK Online Safety Act)
    CREATE TABLE IF NOT EXISTS crisis_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id TEXT NOT NULL,
        guild_id TEXT,
        channel_id TEXT NOT NULL,
        message_content TEXT,
        risk_score REAL NOT NULL, -- 0.0-1.0 risk level
        risk_level TEXT NOT NULL, -- 'low', 'medium', 'high'
        detection_method TEXT NOT NULL, -- 'keyword', 'llm_classifier', 'combined'
        hotline_clicked INTEGER DEFAULT 0,
        escalated INTEGER DEFAULT 0,
        escalated_to TEXT, -- admin user IDs notified
        response_sent TEXT, -- response message content (template used)
        detected_at TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_crisis_user ON crisis_events(user_id);
    CREATE INDEX IF NOT EXISTS idx_crisis_channel ON crisis_events(channel_id);
    CREATE INDEX IF NOT EXISTS idx_crisis_level ON crisis_events(risk_level);
    CREATE INDEX IF NOT EXISTS idx_crisis_escalated ON crisis_events(escalated);
    -- Compliance: User privacy settings (GDPR, CCPA/CPRA)
    CREATE TABLE IF NOT EXISTS user_privacy_settings (
        user_id TEXT PRIMARY KEY,
        gpc_enabled INTEGER DEFAULT 0, -- Global Privacy Control
        consent_analytics INTEGER DEFAULT 0,
        age_bracket TEXT, -- 'under_13', '13_17', '18_plus', 'unknown'
        age_signal_source TEXT, -- 'discord', 'os', 'manual', null
        last_updated TEXT NOT NULL
    );
    -- Compliance: Minor warnings (AB-56, UK Online Safety Act)
    CREATE TABLE IF NOT EXISTS minor_warnings (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id TEXT NOT NULL,
        guild_id TEXT,
        warning_type TEXT NOT NULL, -- 'daily_first_use', 'long_session', 'break_reminder'
        session_duration_minutes INTEGER,
        shown_at TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_minor_warnings_user ON minor_warnings(user_id);
    CREATE INDEX IF NOT EXISTS idx_minor_warnings_type ON minor_warnings(warning_type);
    -- Compliance: Security incidents (SB-446, GDPR)
    CREATE TABLE IF NOT EXISTS security_incidents (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        incident_type TEXT NOT NULL, -- 'data_breach', 'unauthorized_access', 'ddos', 'other'
        severity TEXT NOT NULL, -- 'low', 'medium', 'high', 'critical'
        description TEXT NOT NULL,
        affected_users TEXT, -- comma-separated user IDs
        detected_at TEXT NOT NULL,
        resolved_at TEXT,
        notified INTEGER DEFAULT 0, -- whether users/authorities notified
        notification_sent_at TEXT
    );
    CREATE INDEX IF NOT EXISTS idx_incidents_severity ON security_incidents(severity);
    CREATE INDEX IF NOT EXISTS idx_incidents_notified ON security_incidents(notified);
    -- Compliance: Metrics collection (for OSP reporting, audits)
    CREATE TABLE IF NOT EXISTS compliance_metrics (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        metric_type TEXT NOT NULL, -- 'crisis_triggers', 'hotline_clicks', 'escalations', etc.
        metric_value REAL NOT NULL,
        period_start TEXT NOT NULL,
        period_end TEXT NOT NULL,
        metadata TEXT, -- JSON for additional context
        recorded_at TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_metrics_type ON compliance_metrics(metric_type);
    CREATE INDEX IF NOT EXISTS idx_metrics_period ON compliance_metrics(period_start, period_end);

    -- Repository Support: Indexed GitHub repositories
    CREATE TABLE IF NOT EXISTS repo_index (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        guild_id TEXT,                    -- NULL for global repos
        repo_url TEXT NOT NULL,
        repo_owner TEXT NOT NULL,
        repo_name TEXT NOT NULL,
        commit_sha TEXT,
        indexed_at TEXT NOT NULL,
        last_updated TEXT,
        is_private INTEGER DEFAULT 0,
        access_level TEXT DEFAULT 'public',  -- 'public', 'private_filtered', 'private_full'
        allow_indexing INTEGER DEFAULT 1, -- Explicitly allow/deny indexing (owner control)
        indexing_mode TEXT DEFAULT 'full', -- 'full', 'docs_only', 'structure_only'
        file_count INTEGER DEFAULT 0,
        symbol_count INTEGER DEFAULT 0,
        metadata_json TEXT,               -- JSON: languages, stars, description, etc.
        UNIQUE(guild_id, repo_url)
    );
    CREATE INDEX IF NOT EXISTS idx_repo_index_guild ON repo_index(guild_id);
    CREATE INDEX IF NOT EXISTS idx_repo_index_owner_name ON repo_index(repo_owner, repo_name);
    CREATE TABLE IF NOT EXISTS repo_files (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        repo_id INTEGER NOT NULL,
        file_path TEXT NOT NULL,
        file_type TEXT,                   -- 'code', 'docs', 'config', 'test', 'other'
        language TEXT,                     -- 'python', 'javascript', 'csharp', etc.
        content_hash TEXT,
        line_count INTEGER,
        indexed_at TEXT,
        FOREIGN KEY(repo_id) REFERENCES repo_index(id) ON DELETE CASCADE,
        UNIQUE(repo_id, file_path)
    );
    CREATE INDEX IF NOT EXISTS idx_repo_files_repo ON repo_files(repo_id);
    CREATE INDEX IF NOT EXISTS idx_repo_files_type ON repo_files(file_type);
    CREATE TABLE IF NOT EXISTS repo_symbols (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        file_id INTEGER NOT NULL,
        symbol_type TEXT NOT NULL,        -- 'function', 'class', 'method', 'property', 'variable'
        symbol_name TEXT NOT NULL,
        qualified_name TEXT,              -- e.g., 'MyClass.my_method'
        line_start INTEGER,
        line_end INTEGER,
        signature TEXT,                   -- Function/method signature
        docstring TEXT,                   -- Extracted documentation
        parent_symbol_id INTEGER,         -- For methods within classes
        FOREIGN KEY(file_id) REFERENCES repo_files(id) ON DELETE CASCADE,
        FOREIGN KEY(parent_symbol_id) REFERENCES repo_symbols(id) ON DELETE CASCADE
    );
    CREATE INDEX IF NOT EXISTS idx_repo_symbols_file ON repo_symbols(file_id);
    CREATE INDEX IF NOT EXISTS idx_repo_symbols_name ON repo_symbols(symbol_name);
    CREATE INDEX IF NOT EXISTS idx_repo_symbols_type ON repo_symbols(symbol_type);
    CREATE TABLE IF NOT EXISTS repo_docs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        repo_id INTEGER NOT NULL,
        doc_type TEXT,                    -- 'readme', 'guide', 'api', 'reference'
        file_path TEXT,
        title TEXT,
        content TEXT,
        indexed_at TEXT,
        FOREIGN KEY(repo_id) REFERENCES repo_index(id) ON DELETE CASCADE
    );
    CREATE INDEX IF NOT EXISTS idx_repo_docs_repo ON repo_docs(repo_id);
    CREATE INDEX IF NOT EXISTS idx_repo_docs_type ON repo_docs(doc_type);

    -- Repository Security: Audit log for repository access. No foreign key
    -- to repo_index: removing an index keeps its rows, and each row records
    -- the repository it was written for (repo_url, repo_github_id), since an
    -- index row can later be bound to another repository (#72).
    CREATE TABLE IF NOT EXISTS repo_audit_log (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        repo_id INTEGER NOT NULL,     -- repo_index id at write time (not a reference)
        user_id TEXT NOT NULL,
        guild_id TEXT,
        query_text TEXT NOT NULL,
        query_type TEXT,              -- 'search', 'file_fetch', 'symbol_lookup'
        blocked INTEGER DEFAULT 0,
        block_reason TEXT,
        results_count INTEGER,
        timestamp TEXT NOT NULL,
        repo_url TEXT,                -- the repository's URL when written
        repo_github_id INTEGER        -- GitHub repository id when known
    );
    CREATE INDEX IF NOT EXISTS idx_audit_log_repo ON repo_audit_log(repo_id);
    CREATE INDEX IF NOT EXISTS idx_audit_log_user ON repo_audit_log(user_id);
    CREATE INDEX IF NOT EXISTS idx_audit_log_timestamp ON repo_audit_log(timestamp);
    CREATE INDEX IF NOT EXISTS idx_audit_log_blocked ON repo_audit_log(blocked);

    -- Repository Security: Access control for private repositories
    CREATE TABLE IF NOT EXISTS repo_access_control (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        repo_id INTEGER NOT NULL,
        user_id TEXT NOT NULL,
        access_level TEXT NOT NULL,   -- 'none', 'filtered', 'full'
        granted_by TEXT,
        granted_at TEXT,
        expires_at TEXT,
        FOREIGN KEY(repo_id) REFERENCES repo_index(id) ON DELETE CASCADE,
        UNIQUE(repo_id, user_id)
    );
    CREATE INDEX IF NOT EXISTS idx_access_control_repo ON repo_access_control(repo_id);
    CREATE INDEX IF NOT EXISTS idx_access_control_user ON repo_access_control(user_id);
    CREATE INDEX IF NOT EXISTS idx_access_control_expires ON repo_access_control(expires_at);

    -- GitHub Authentication Tokens
    CREATE TABLE IF NOT EXISTS github_tokens (
        user_id TEXT PRIMARY KEY,
        encrypted_token TEXT NOT NULL,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );

    -- BBS Leaderboard Statistics
    CREATE TABLE IF NOT EXISTS bbs_stats (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id TEXT NOT NULL,
        guild_id TEXT,
        channel_id TEXT,
        command TEXT NOT NULL,
        bot_name TEXT,
        timestamp TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_bbs_stats_user ON bbs_stats(user_id);
    CREATE INDEX IF NOT EXISTS idx_bbs_stats_guild ON bbs_stats(guild_id);
    CREATE INDEX IF NOT EXISTS idx_bbs_stats_command ON bbs_stats(command);
    CREATE INDEX IF NOT EXISTS idx_bbs_stats_timestamp ON bbs_stats(timestamp);

    -- Contest Events
    CREATE TABLE IF NOT EXISTS contest_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        guild_id TEXT NOT NULL,
        title TEXT NOT NULL,
        description TEXT NOT NULL,
        start_date TEXT NOT NULL,
        end_date TEXT,
        prizes TEXT,
        is_active INTEGER DEFAULT 1,
        created_by TEXT NOT NULL,
        created_at TEXT NOT NULL,
        goal_type TEXT,
        goal_target TEXT,
        winner_id TEXT,
        completed_at TEXT
    );
    CREATE INDEX IF NOT EXISTS idx_contest_events_guild ON contest_events(guild_id);
    CREATE INDEX IF NOT EXISTS idx_contest_events_active ON contest_events(is_active);

    -- User display options (per-user preferences)
    CREATE TABLE IF NOT EXISTS user_options (
        user_id TEXT NOT NULL,
        guild_id TEXT,
        option_key TEXT NOT NULL,
        option_value TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        PRIMARY KEY (user_id, guild_id, option_key)
    );
    CREATE INDEX IF NOT EXISTS idx_user_options_user ON user_options(user_id);

    -- Registered customers (links Discord user to ChameleonLabs account)
    CREATE TABLE IF NOT EXISTS registered_customers (
        discord_user_id TEXT PRIMARY KEY,
        chameleon_user_id TEXT NOT NULL,
        email TEXT NOT NULL,
        name TEXT,
        company TEXT,
        registered_at TEXT NOT NULL,
        last_verified TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_registered_customers_email ON registered_customers(email);
    CREATE INDEX IF NOT EXISTS idx_registered_customers_chameleon ON registered_customers(chameleon_user_id);

    -- User Streaks (daily command usage tracking)
    CREATE TABLE IF NOT EXISTS user_streaks (
        user_id TEXT NOT NULL,
        guild_id TEXT NOT NULL,
        current_streak INTEGER DEFAULT 0,
        longest_streak INTEGER DEFAULT 0,
        last_active_date TEXT,
        total_active_days INTEGER DEFAULT 0,
        updated_at TEXT NOT NULL,
        PRIMARY KEY (user_id, guild_id)
    );
    CREATE INDEX IF NOT EXISTS idx_user_streaks_guild ON user_streaks(guild_id);
    CREATE INDEX IF NOT EXISTS idx_user_streaks_current ON user_streaks(current_streak DESC);

    -- User Achievements/Badges
    CREATE TABLE IF NOT EXISTS user_achievements (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id TEXT NOT NULL,
        guild_id TEXT NOT NULL,
        achievement_type TEXT NOT NULL,
        achievement_name TEXT NOT NULL,
        achievement_value INTEGER,
        earned_at TEXT NOT NULL,
        UNIQUE(user_id, guild_id, achievement_type, achievement_name)
    );
    CREATE INDEX IF NOT EXISTS idx_user_achievements_user ON user_achievements(user_id);
    CREATE INDEX IF NOT EXISTS idx_user_achievements_guild ON user_achievements(guild_id);
    CREATE INDEX IF NOT EXISTS idx_user_achievements_type ON user_achievements(achievement_type);

    -- Recurring Contest Configuration
    CREATE TABLE IF NOT EXISTS recurring_contests (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        guild_id TEXT NOT NULL,
        title_template TEXT NOT NULL,
        description_template TEXT NOT NULL,
        frequency TEXT NOT NULL,
        prizes TEXT,
        is_active INTEGER DEFAULT 1,
        last_created_at TEXT,
        next_run_at TEXT,
        created_by TEXT NOT NULL,
        created_at TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_recurring_contests_guild ON recurring_contests(guild_id);
    CREATE INDEX IF NOT EXISTS idx_recurring_contests_active ON recurring_contests(is_active);
    CREATE INDEX IF NOT EXISTS idx_recurring_contests_next ON recurring_contests(next_run_at);

    -- Self-Assignable Roles (for onboarding roles users can join/leave)
    CREATE TABLE IF NOT EXISTS self_assignable_roles (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        guild_id TEXT NOT NULL,
        role_id TEXT NOT NULL,
        role_name TEXT NOT NULL,                 -- Cached for display when role not found
        description TEXT,                         -- Optional description for /role list
        added_by TEXT,                           -- User who added this role
        created_at TEXT NOT NULL,
        UNIQUE(guild_id, role_id)
    );
    CREATE INDEX IF NOT EXISTS idx_self_assignable_guild ON self_assignable_roles(guild_id);

    -- FTS5 Full-Text Search for intelligent memory retrieval
    -- FTS5 virtual table for llm_messages (content-sync mode)
    CREATE VIRTUAL TABLE IF NOT EXISTS llm_messages_fts USING fts5(
        content,
        content='llm_messages',
        content_rowid='id'
    );

    -- FTS5 virtual table for memories table
    CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5(
        content,
        content='memories',
        content_rowid='id'
    );

    -- Triggers to keep llm_messages_fts in sync
    CREATE TRIGGER IF NOT EXISTS llm_messages_fts_ai AFTER INSERT ON llm_messages BEGIN
        INSERT INTO llm_messages_fts(rowid, content) VALUES (new.id, new.content);
    END;
    CREATE TRIGGER IF NOT EXISTS llm_messages_fts_ad AFTER DELETE ON llm_messages BEGIN
        INSERT INTO llm_messages_fts(llm_messages_fts, rowid, content) VALUES('delete', old.id, old.content);
    END;
    CREATE TRIGGER IF NOT EXISTS llm_messages_fts_au AFTER UPDATE ON llm_messages BEGIN
        INSERT INTO llm_messages_fts(llm_messages_fts, rowid, content) VALUES('delete', old.id, old.content);
        INSERT INTO llm_messages_fts(rowid, content) VALUES (new.id, new.content);
    END;

    -- Triggers to keep memories_fts in sync
    CREATE TRIGGER IF NOT EXISTS memories_fts_ai AFTER INSERT ON memories BEGIN
        INSERT INTO memories_fts(rowid, content) VALUES (new.id, new.content);
    END;
    CREATE TRIGGER IF NOT EXISTS memories_fts_ad AFTER DELETE ON memories BEGIN
        INSERT INTO memories_fts(memories_fts, rowid, content) VALUES('delete', old.id, old.content);
    END;
    CREATE TRIGGER IF NOT EXISTS memories_fts_au AFTER UPDATE ON memories BEGIN
        INSERT INTO memories_fts(memories_fts, rowid, content) VALUES('delete', old.id, old.content);
        INSERT INTO memories_fts(rowid, content) VALUES (new.id, new.content);
    END;

    -- Poll System
    CREATE TABLE IF NOT EXISTS polls (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        guild_id TEXT NOT NULL,
        channel_id TEXT NOT NULL,
        message_id TEXT,                       -- Announcement message (images persist here)
        creator_id TEXT NOT NULL,
        title TEXT NOT NULL,
        description TEXT,
        poll_type TEXT DEFAULT 'single',       -- 'single', 'multiple', 'ranked'
        allow_change INTEGER DEFAULT 0,
        anonymous INTEGER DEFAULT 0,
        show_results TEXT DEFAULT 'after_vote', -- 'always', 'after_vote', 'after_close'
        min_choices INTEGER DEFAULT 1,
        max_choices INTEGER DEFAULT 1,
        allowed_roles TEXT,                    -- JSON array of role IDs, NULL = all
        created_at TEXT NOT NULL,
        ends_at TEXT,
        closed_at TEXT,
        is_active INTEGER DEFAULT 1,
        status TEXT DEFAULT 'draft'            -- 'draft', 'published', 'closed'
    );
    CREATE INDEX IF NOT EXISTS idx_polls_guild ON polls(guild_id);
    CREATE INDEX IF NOT EXISTS idx_polls_active ON polls(is_active, status);
    CREATE INDEX IF NOT EXISTS idx_polls_ends ON polls(ends_at);

    CREATE TABLE IF NOT EXISTS poll_options (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        poll_id INTEGER NOT NULL,
        option_number INTEGER NOT NULL,
        option_text TEXT NOT NULL,
        emoji TEXT,
        image_data BLOB,                       -- Temp storage during draft (binary)
        image_filename TEXT,                   -- Original filename
        image_url TEXT,                        -- Discord CDN URL after publish
        FOREIGN KEY(poll_id) REFERENCES polls(id) ON DELETE CASCADE
    );
    CREATE INDEX IF NOT EXISTS idx_poll_options_poll ON poll_options(poll_id);

    CREATE TABLE IF NOT EXISTS poll_votes (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        poll_id INTEGER NOT NULL,
        option_id INTEGER NOT NULL,
        voter_id TEXT NOT NULL,
        rank INTEGER,                          -- For ranked choice: 1=first, 2=second, etc.
        voted_at TEXT NOT NULL,
        changed_at TEXT,
        guild_id TEXT NOT NULL,
        UNIQUE(poll_id, voter_id, option_id),
        FOREIGN KEY(poll_id) REFERENCES polls(id) ON DELETE CASCADE
    );
    CREATE INDEX IF NOT EXISTS idx_poll_votes_poll ON poll_votes(poll_id);
    CREATE INDEX IF NOT EXISTS idx_poll_votes_voter ON poll_votes(voter_id);

    -- Support Bot Modernization: Support thread metadata
    CREATE TABLE IF NOT EXISTS support_threads (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        thread_id TEXT NOT NULL UNIQUE,
        channel_id TEXT NOT NULL,
        guild_id TEXT NOT NULL,
        author_id TEXT NOT NULL,
        thread_type TEXT DEFAULT 'question',
        status TEXT DEFAULT 'open',
        summary TEXT,
        suspected_project TEXT,
        linked_report_id INTEGER,
        linked_github_url TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_support_threads_guild ON support_threads(guild_id, status);
    CREATE INDEX IF NOT EXISTS idx_support_threads_channel ON support_threads(channel_id);

    -- Support Bot Modernization: Thread summaries
    CREATE TABLE IF NOT EXISTS thread_summaries (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        thread_id TEXT NOT NULL,
        summary_type TEXT DEFAULT 'rolling',
        problem TEXT,
        current_understanding TEXT,
        attempted_fixes TEXT,
        next_step TEXT,
        resolution TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        FOREIGN KEY (thread_id) REFERENCES support_threads(thread_id)
    );

    -- Support Bot Modernization: Message index for retrieval
    CREATE TABLE IF NOT EXISTS message_index (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        discord_message_id TEXT UNIQUE,
        guild_id TEXT NOT NULL,
        channel_id TEXT NOT NULL,
        thread_id TEXT,
        author_id TEXT NOT NULL,
        content TEXT NOT NULL,
        timestamp TEXT NOT NULL,
        jump_url TEXT,
        attachment_metadata TEXT,
        tags TEXT,
        created_at TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_message_index_guild ON message_index(guild_id, timestamp);
    CREATE INDEX IF NOT EXISTS idx_message_index_thread ON message_index(thread_id);
    CREATE INDEX IF NOT EXISTS idx_message_index_author ON message_index(author_id);

    -- Support Bot Modernization: FTS5 for message search
    CREATE VIRTUAL TABLE IF NOT EXISTS message_index_fts USING fts5(
        content,
        tags,
        content=message_index,
        content_rowid=id
    );

    -- FTS5 triggers for auto-sync
    CREATE TRIGGER IF NOT EXISTS message_index_ai AFTER INSERT ON message_index BEGIN
        INSERT INTO message_index_fts(rowid, content, tags) VALUES (new.id, new.content, new.tags);
    END;
    CREATE TRIGGER IF NOT EXISTS message_index_ad AFTER DELETE ON message_index BEGIN
        INSERT INTO message_index_fts(message_index_fts, rowid, content, tags) VALUES('delete', old.id, old.content, old.tags);
    END;
    CREATE TRIGGER IF NOT EXISTS message_index_au AFTER UPDATE ON message_index BEGIN
        INSERT INTO message_index_fts(message_index_fts, rowid, content, tags) VALUES('delete', old.id, old.content, old.tags);
        INSERT INTO message_index_fts(rowid, content, tags) VALUES (new.id, new.content, new.tags);
    END;

    -- Ops #183: any path that deletes or rewrites indexed text (/privacy
    -- delete, data retention, memory deletes, edits) marks the nightly
    -- compaction as pending; it skips nights with nothing marked. Once the
    -- flag is "1", further rows only read it (a bulk delete writes it once);
    -- a run in progress marks it "running", which a new deletion sets back.
    CREATE TRIGGER IF NOT EXISTS llm_messages_compaction_ad AFTER DELETE ON llm_messages BEGIN
        INSERT INTO runtime_kv(key, value, updated_at)
        SELECT 'privacy_compaction:pending', '1', datetime('now')
        WHERE NOT EXISTS (SELECT 1 FROM runtime_kv
                          WHERE key = 'privacy_compaction:pending' AND value = '1')
        ON CONFLICT(key) DO UPDATE SET value = '1', updated_at = excluded.updated_at;
    END;
    CREATE TRIGGER IF NOT EXISTS llm_messages_compaction_au AFTER UPDATE OF content ON llm_messages BEGIN
        INSERT INTO runtime_kv(key, value, updated_at)
        SELECT 'privacy_compaction:pending', '1', datetime('now')
        WHERE NOT EXISTS (SELECT 1 FROM runtime_kv
                          WHERE key = 'privacy_compaction:pending' AND value = '1')
        ON CONFLICT(key) DO UPDATE SET value = '1', updated_at = excluded.updated_at;
    END;
    CREATE TRIGGER IF NOT EXISTS memories_compaction_ad AFTER DELETE ON memories BEGIN
        INSERT INTO runtime_kv(key, value, updated_at)
        SELECT 'privacy_compaction:pending', '1', datetime('now')
        WHERE NOT EXISTS (SELECT 1 FROM runtime_kv
                          WHERE key = 'privacy_compaction:pending' AND value = '1')
        ON CONFLICT(key) DO UPDATE SET value = '1', updated_at = excluded.updated_at;
    END;
    CREATE TRIGGER IF NOT EXISTS memories_compaction_au AFTER UPDATE OF content ON memories BEGIN
        INSERT INTO runtime_kv(key, value, updated_at)
        SELECT 'privacy_compaction:pending', '1', datetime('now')
        WHERE NOT EXISTS (SELECT 1 FROM runtime_kv
                          WHERE key = 'privacy_compaction:pending' AND value = '1')
        ON CONFLICT(key) DO UPDATE SET value = '1', updated_at = excluded.updated_at;
    END;
    CREATE TRIGGER IF NOT EXISTS message_index_compaction_ad AFTER DELETE ON message_index BEGIN
        INSERT INTO runtime_kv(key, value, updated_at)
        SELECT 'privacy_compaction:pending', '1', datetime('now')
        WHERE NOT EXISTS (SELECT 1 FROM runtime_kv
                          WHERE key = 'privacy_compaction:pending' AND value = '1')
        ON CONFLICT(key) DO UPDATE SET value = '1', updated_at = excluded.updated_at;
    END;
    CREATE TRIGGER IF NOT EXISTS message_index_compaction_au AFTER UPDATE OF content, tags ON message_index BEGIN
        INSERT INTO runtime_kv(key, value, updated_at)
        SELECT 'privacy_compaction:pending', '1', datetime('now')
        WHERE NOT EXISTS (SELECT 1 FROM runtime_kv
                          WHERE key = 'privacy_compaction:pending' AND value = '1')
        ON CONFLICT(key) DO UPDATE SET value = '1', updated_at = excluded.updated_at;
    END;

    -- Support Bot Modernization: Duplicate/similarity links
    CREATE TABLE IF NOT EXISTS duplicate_links (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        thread_id TEXT NOT NULL,
        similar_thread_id TEXT NOT NULL,
        similarity_score REAL,
        link_type TEXT DEFAULT 'similar',
        created_at TEXT NOT NULL
    );
"""


def _py_lower(value: Optional[str]) -> Optional[str]:
    """SQLite function: Python's ``str.lower()``, matching the Python-side
    name comparison in ``resolve_personality_id`` (non-ASCII included)."""
    return value.lower() if isinstance(value, str) else value


def _personality_scope(guild_id: Optional[int]) -> Optional[str]:
    """``personality_profiles.guild_id`` value for an owner scope: the guild ID
    as TEXT, or ``None`` for a global row. Compare with ``guild_id IS ?`` so
    ``None`` matches only global rows."""
    return str(guild_id) if guild_id is not None else None


class Storage:
    def __init__(self, db_path: str):
        self.db_path = db_path
        self._pool: list[aiosqlite.Connection] = []
        self._pool_lock = asyncio.Lock()
        # Serializes read-modify-write of the group_context_channels setting
        self._group_context_lock = asyncio.Lock()
        self._pool_size = 5
        self._active_connections = 0
        # Bumped by close_all_connections: a connection checked out before
        # a close is closed on return, never pooled again (CodeRabbit on PR
        # 81: a usage write that outlived shutdown's wait).
        self._pool_generation = 0
        self._embedding_service = None  # Set externally when semantic search enabled
        self._repo_knowledge: Optional[Any] = None  # Cached RepositoryKnowledge instance

    async def init(self):
        """Initialize database with proper migrations preserving data.

        A failed migration raises out of here, after the pooled connections
        are closed: an open connection's thread would otherwise keep the
        process alive, hanging instead of failing."""
        try:
            await self._init_schema()
        except Exception:
            try:
                await self.close_all_connections(checkpoint=False)
            except Exception:
                log.warning("Failed to close DB connections after a failed init", exc_info=True)
            raise

    async def _init_schema(self):
        # Some migrations log a failure and carry on instead of raising: a
        # warning or error logged here during the migrations keeps the
        # startup copies (rb-0161).
        watch = _FailureWatch()
        log.addHandler(watch)
        try:
            await self._run_migrations()
        finally:
            log.removeHandler(watch)
        try:
            await self._drop_startup_backups(failed=watch.seen)
        except Exception:
            # The copies are only kept longer: never fail a start over them.
            log.exception("Could not drop the startup backup tables; they stay until the next start")

    async def _run_migrations(self):
        self._backups_made: set[str] = set()
        async with self.get_connection() as db:
            # Check if this is a fresh database
            async with db.execute("SELECT name FROM sqlite_master WHERE type='table'") as cur:
                existing_tables = [r[0] for r in await cur.fetchall()]

            if existing_tables:
                # Backup critical tables before migration
                await self._backup_tables(db, existing_tables)

                # Run multi-guild migrations BEFORE schema to handle column additions
                # These must run first because SCHEMA creates indexes on guild_id columns
                await self._migrate_profiles_for_guild(db)
                await self._migrate_rate_limits_for_guild(db)
                await self._migrate_fortune_cache_for_guild(db)

            # Migrate for conversation isolation support (must run BEFORE schema
            # so that new indexes on conversation_id don't fail on existing tables)
            await self._migrate_conversation_isolation(db)

            # Apply schema (creates tables if not exist, creates indexes)
            await db.executescript(SCHEMA)

            # Migrate user_keys table preserving data
            await self._migrate_user_keys(db)

            # Migrate personality_profiles table for soft-delete support
            await self._migrate_personality_profiles(db)

            # Migrate contest_events table for prizes column
            await self._migrate_contest_events(db)

            # Migrate reports table for GitHub issue URL
            await self._migrate_reports_github_issue(db)

            # Migrate report_repos for the per-repo investigation toggle
            await self._migrate_report_repos_investigate(db)

            # Migrate report visibility (public/private targets and outcomes)
            await self._migrate_report_repos_visibility(db)
            await self._migrate_reports_visibility(db)
            await self._migrate_report_drafts_from_thread(db)

            # Migrate llm_messages for report context isolation
            await self._migrate_llm_messages_report_context(db)
            await self._migrate_llm_messages_restricted_repos(db)

            # Migration: add deprecated column to memories table
            await self._migrate_memories_deprecated(db)

            # Migration: fail-close repo_index rows with unverified visibility
            await self._migrate_repo_index_visibility(db)

            # Migration: audit rows outlive their index and record the
            # repository they were written for (#72)
            await self._migrate_repo_audit_log_identity(db)

            # Clean up old rate limit entries periodically
            await self._cleanup_old_rate_limits(db)

            # Report issue-cap rows only matter for 24h; keep 30 days for review
            try:
                cutoff = (utcnow() - timedelta(days=30)).isoformat()
                await db.execute("DELETE FROM report_issue_log WHERE created_at < ?", (cutoff,))
            except Exception:
                log.exception("report_issue_log cleanup failed")

            await db.commit()

    async def _drop_startup_backups(self, *, failed: bool = False) -> int:
        """Drop the startup backup tables this start made, by exact name
        (rb-0161), once every migration has committed. Kept when a migration
        raised (this is never reached) or logged a failure (``failed``).
        A copy left by an earlier start that this one could not remake is
        kept too. Returns how many were dropped."""
        made = [t for t in STARTUP_BACKUP_TABLES if t in getattr(self, "_backups_made", set())]
        if failed:
            if made:
                log.warning("A warning was logged during the migrations: keeping the startup backup tables")
            return 0
        if not made:
            return 0
        async with self.get_connection() as db:
            # Schedule the nightly cleanup first, so its WAL checkpoint runs
            # even if the start ends part way through the drops. With
            # secure_delete on, the dropped pages are overwritten.
            await mark_compaction_pending(db)
            await db.commit()
            for table in made:
                await db.execute(f"DROP TABLE IF EXISTS {table}")
            await db.commit()
        log.info("Dropped %d startup backup table(s) after a successful migration", len(made))
        return len(made)

    async def _backup_tables(self, db: aiosqlite.Connection, tables: list[str]):
        """Create a fresh backup of critical tables before migration."""
        critical_tables = [name[: -len("_backup")] for name in STARTUP_BACKUP_TABLES]
        for table in critical_tables:
            if table in tables:
                try:
                    await db.execute(f"DROP TABLE IF EXISTS {table}_backup")
                    await db.execute(f"CREATE TABLE {table}_backup AS SELECT * FROM {table}")
                    if not hasattr(self, "_backups_made"):
                        self._backups_made = set()
                    self._backups_made.add(f"{table}_backup")
                except Exception:
                    log.exception("Failed to back up table %s before migration", table)

    async def _migrate_user_keys(self, db: aiosqlite.Connection):
        """Migrate user_keys table to include guild_id, preserving existing data."""
        async with db.execute("PRAGMA table_info(user_keys)") as cur:
            cols = [r[1] for r in await cur.fetchall()]

        if not cols or "guild_id" in cols:
            return

        async with db.execute("SELECT COUNT(*) FROM user_keys") as cur:
            count = (await cur.fetchone())[0]

        try:
            await db.execute("ALTER TABLE user_keys RENAME TO user_keys_old")
            await db.execute(
                """
                CREATE TABLE user_keys (
                    user_id TEXT,
                    guild_id TEXT,
                    key TEXT,
                    uses_remaining INTEGER,
                    expires_at TEXT,
                    created_at TEXT,
                    PRIMARY KEY (user_id, guild_id, key)
                )
                """
            )
            # Migrate data, assuming guild_id = 0 for old global keys
            await db.execute(
                "INSERT INTO user_keys(user_id, guild_id, key, uses_remaining, expires_at, created_at) "
                "SELECT user_id, '0', key, uses_remaining, expires_at, created_at FROM user_keys_old"
            )
            async with db.execute("SELECT COUNT(*) FROM user_keys") as cur:
                migrated = (await cur.fetchone())[0]
            if migrated != count:
                raise RuntimeError(
                    f"user_keys migration copied {migrated} of {count} rows"
                )
            async with db.execute("PRAGMA table_info(user_keys)") as cur:
                new_cols = [r[1] for r in await cur.fetchall()]
            if "guild_id" not in new_cols:
                raise RuntimeError("user_keys migration produced a schema without guild_id")
            await db.execute("DROP TABLE user_keys_old")
        except Exception:
            log.exception("user_keys migration failed; rolling back")
            try:
                await db.rollback()
            except Exception:
                pass
            raise

    async def _migrate_personality_profiles(self, db: aiosqlite.Connection):
        """Add soft-delete, model override, and search columns to personality_profiles if missing."""
        try:
            # Check which columns exist
            async with db.execute("PRAGMA table_info(personality_profiles)") as cur:
                cols = [r[1] for r in await cur.fetchall()]

            # Add soft-delete columns if missing
            if "deleted" not in cols:
                await db.execute("ALTER TABLE personality_profiles ADD COLUMN deleted INTEGER DEFAULT 0")
                await db.execute("ALTER TABLE personality_profiles ADD COLUMN deleted_at TEXT")
                await db.execute("CREATE INDEX IF NOT EXISTS idx_personality_deleted ON personality_profiles(deleted)")

            # Add model override column if missing
            if "model_override" not in cols:
                await db.execute("ALTER TABLE personality_profiles ADD COLUMN model_override TEXT")

            # Add temperature column if missing
            if "temperature" not in cols:
                await db.execute("ALTER TABLE personality_profiles ADD COLUMN temperature REAL DEFAULT 0.7")

            # Add search columns if missing
            if "search_method" not in cols:
                await db.execute("ALTER TABLE personality_profiles ADD COLUMN search_method TEXT DEFAULT 'none'")

            if "enable_search" not in cols:
                await db.execute("ALTER TABLE personality_profiles ADD COLUMN enable_search INTEGER DEFAULT 0")

            # Add tools column if missing
            if "enable_tools" not in cols:
                await db.execute("ALTER TABLE personality_profiles ADD COLUMN enable_tools INTEGER DEFAULT 1")

            await db.commit()
        except Exception:
            pass  # Table might not exist yet or migration already applied

    async def _migrate_contest_events(self, db: aiosqlite.Connection):
        """Add new columns to contest_events if missing."""
        try:
            async with db.execute("PRAGMA table_info(contest_events)") as cur:
                cols = [r[1] for r in await cur.fetchall()]
            if not cols:
                return  # Table doesn't exist yet
            # Add prizes column (legacy migration)
            if "prizes" not in cols:
                await db.execute("ALTER TABLE contest_events ADD COLUMN prizes TEXT")
            # Add goal-based contest columns
            if "goal_type" not in cols:
                await db.execute("ALTER TABLE contest_events ADD COLUMN goal_type TEXT")
            if "goal_target" not in cols:
                await db.execute("ALTER TABLE contest_events ADD COLUMN goal_target TEXT")
            if "winner_id" not in cols:
                await db.execute("ALTER TABLE contest_events ADD COLUMN winner_id TEXT")
            if "completed_at" not in cols:
                await db.execute("ALTER TABLE contest_events ADD COLUMN completed_at TEXT")
            await db.commit()
        except Exception:
            pass  # Table might not exist yet or migration already applied

    async def _migrate_report_repos_investigate(self, db: aiosqlite.Connection):
        """Add the investigate column to report_repos if missing (default on)."""
        try:
            async with db.execute("PRAGMA table_info(report_repos)") as cur:
                cols = [r[1] for r in await cur.fetchall()]
            if cols and "investigate" not in cols:
                await db.execute("ALTER TABLE report_repos ADD COLUMN investigate INTEGER DEFAULT 1")
                await db.commit()
        except Exception:
            log.exception("report_repos investigate migration failed")

    async def _migrate_report_repos_visibility(self, db: aiosqlite.Connection):
        """Add public and private_repo columns to report_repos if missing.

        Fails loudly (rollback, then raise), like ``_migrate_user_keys``: the
        bot must not run on a half-migrated schema that has no place to keep
        a target's protection."""
        try:
            async with db.execute("PRAGMA table_info(report_repos)") as cur:
                cols = [r[1] for r in await cur.fetchall()]
            if not cols:
                return
            if "public" not in cols:
                await db.execute("ALTER TABLE report_repos ADD COLUMN public INTEGER DEFAULT 0")
            if "private_repo" not in cols:
                await db.execute("ALTER TABLE report_repos ADD COLUMN private_repo TEXT")
            await db.commit()
        except Exception:
            log.exception("report_repos visibility migration failed; rolling back")
            try:
                await db.rollback()
            except Exception:
                pass
            raise

    async def _migrate_reports_visibility(self, db: aiosqlite.Connection):
        """Add visibility and visibility_reason columns to reports if missing.
        Fails loudly (rollback, then raise), like ``_migrate_user_keys``."""
        try:
            async with db.execute("PRAGMA table_info(reports)") as cur:
                cols = [r[1] for r in await cur.fetchall()]
            if not cols:
                return
            if "visibility" not in cols:
                await db.execute("ALTER TABLE reports ADD COLUMN visibility TEXT")
            if "visibility_reason" not in cols:
                await db.execute("ALTER TABLE reports ADD COLUMN visibility_reason TEXT")
            await db.commit()
        except Exception:
            log.exception("reports visibility migration failed; rolling back")
            try:
                await db.rollback()
            except Exception:
                pass
            raise

    async def _migrate_report_drafts_from_thread(self, db: aiosqlite.Connection):
        """Add the from_thread column to report_drafts if missing, and mark
        drafts known to come from /report from-thread.

        Drafts made before the column cannot all be told apart: the column is
        added with no default, so their value is NULL (unknown), which reads
        as from a thread (never public). New drafts store an explicit 0.

        A draft with contributors came from /report from-thread (the only
        writer of that column), so it is marked 1 on every start: this also
        corrects a draft an earlier build stored with 0. Idempotent; each
        guild's rows are updated on their own and only from their own data.

        The backfill is one transaction: all of it or none. A failure rolls
        back and raises, like ``_migrate_user_keys``, so the bot never runs
        with drafts it cannot tell apart."""
        try:
            async with db.execute("PRAGMA table_info(report_drafts)") as cur:
                cols = [r[1] for r in await cur.fetchall()]
            if not cols:
                return
            if "from_thread" not in cols:
                await db.execute("ALTER TABLE report_drafts ADD COLUMN from_thread INTEGER")
                await db.commit()
            async with db.execute("SELECT DISTINCT guild_id FROM report_drafts") as cur:
                guild_ids = [r[0] for r in await cur.fetchall()]
            for guild_id in guild_ids:
                await db.execute(
                    "UPDATE report_drafts SET from_thread = 1 WHERE guild_id = ? "
                    "AND from_thread IS NOT 1 AND " + _HAS_CONTRIBUTORS_SQL,
                    (guild_id,),
                )
            await db.commit()
        except Exception:
            log.exception("report_drafts from_thread migration failed; rolling back")
            try:
                await db.rollback()
            except Exception:
                pass
            raise

    async def _migrate_reports_github_issue(self, db: aiosqlite.Connection):
        """Add github_issue_url and target_repo columns to reports table if missing."""
        try:
            async with db.execute("PRAGMA table_info(reports)") as cur:
                cols = [r[1] for r in await cur.fetchall()]
            if not cols:
                return  # Table doesn't exist yet
            if "github_issue_url" not in cols:
                await db.execute("ALTER TABLE reports ADD COLUMN github_issue_url TEXT")
            if "target_repo" not in cols:
                await db.execute("ALTER TABLE reports ADD COLUMN target_repo TEXT")
            await db.commit()
        except Exception:
            pass  # Table might not exist yet or migration already applied

    async def _migrate_llm_messages_report_context(self, db: aiosqlite.Connection):
        """Add is_report_context column to llm_messages for report context isolation."""
        try:
            async with db.execute("PRAGMA table_info(llm_messages)") as cur:
                cols = [r[1] for r in await cur.fetchall()]
            if not cols:
                return  # Table doesn't exist yet
            if "is_report_context" not in cols:
                await db.execute("ALTER TABLE llm_messages ADD COLUMN is_report_context INTEGER DEFAULT 0")
                await db.commit()
        except Exception:
            # Logged at warning so the startup copies are kept (rb-0161).
            log.warning("Adding llm_messages.is_report_context failed", exc_info=True)

    async def _migrate_llm_messages_restricted_repos(self, db: aiosqlite.Connection):
        """Add restricted_repos to llm_messages (#42). Rows stored before it
        stay unmarked: nothing links an old reply to a repository read."""
        try:
            async with db.execute("PRAGMA table_info(llm_messages)") as cur:
                cols = [r[1] for r in await cur.fetchall()]
            if not cols:
                return  # Table doesn't exist yet
            if "restricted_repos" not in cols:
                await db.execute("ALTER TABLE llm_messages ADD COLUMN restricted_repos TEXT")
                await db.commit()
        except Exception:
            try:
                await db.rollback()
            except Exception:
                pass
            # Another process may have added the column between the check and
            # the ALTER ("duplicate column name"): that is success.
            try:
                async with db.execute("PRAGMA table_info(llm_messages)") as cur:
                    if "restricted_repos" in [r[1] for r in await cur.fetchall()]:
                        return
            except Exception:
                pass
            # Every message write and history read uses the column, so the
            # bot must not start without it.
            log.error("llm_messages.restricted_repos migration failed", exc_info=True)
            raise

    async def _migrate_memories_deprecated(self, db: aiosqlite.Connection):
        """Add deprecated column to memories table and mark existing rows."""
        try:
            async with db.execute("PRAGMA table_info(memories)") as cur:
                cols = [r[1] for r in await cur.fetchall()]
            if not cols:
                return  # Table doesn't exist yet
            if "deprecated" not in cols:
                await db.execute("ALTER TABLE memories ADD COLUMN deprecated INTEGER DEFAULT 0")
                await db.execute("UPDATE memories SET deprecated = 1")
                await db.commit()
        except Exception:
            pass  # Column already exists or table not ready

    async def _migrate_repo_index_visibility(self, db: aiosqlite.Connection):
        """Fail-close repo_index rows whose GitHub visibility was never verified.

        Rows indexed before visibility was fetched from the GitHub API were
        recorded as public unconditionally, and later ones were marked
        ``visibility_verified`` on any authenticated HTTP 200, without proof
        that the indexed content is public. Any row still marked public
        without a complete proof is re-marked private (filtered) and
        unverified: the anonymous proof marker (``public_proof``, #128), a
        numeric GitHub repository id and the indexed commit it proved are all
        required, so a marker alone (say, copied into hand-edited or partial
        metadata) never keeps a row public (#132 review). The startup heal then
        re-proves it; a proven row becomes public with its old index purged
        (older indexes may hold entries from private revisions), and the next
        /repo index rebuilds it.
        """
        from app.repo_metadata import (
            has_public_proof, parse_metadata_json, stamp_visibility_version,
        )

        # Any row (restricted ones included) whose metadata Python reads but
        # SQLite's json_valid() rejects (a bare NaN or Infinity written by
        # older code): rewritten as the parsed object, so the grant and
        # read guards, which read the stored text, see the same id as the
        # display (#132 review). Unreadable text is left as it is.
        try:
            async with db.execute(
                "SELECT id, metadata_json FROM repo_index "
                "WHERE metadata_json IS NOT NULL AND metadata_json != '' "
                "AND NOT json_valid(metadata_json)"
            ) as cur:
                invalid = await cur.fetchall()
        except Exception:
            return  # Table doesn't exist yet
        normalized: list[tuple[str, int]] = []
        for row_id, metadata_json in invalid:
            meta = parse_metadata_json(metadata_json)
            if meta:
                normalized.append((json.dumps(meta, allow_nan=False), row_id))
        if normalized:
            await db.executemany(
                "UPDATE repo_index SET metadata_json = ? WHERE id = ?", normalized
            )
            await db.commit()
            log.warning(
                "repo_index metadata migration: %d rows with non-standard JSON rewritten",
                len(normalized),
            )

        try:
            async with db.execute(
                "SELECT id, metadata_json, commit_sha FROM repo_index "
                "WHERE is_private = 0 OR access_level = 'public'"
            ) as cur:
                rows = await cur.fetchall()
        except Exception:
            return  # Table doesn't exist yet

        updates: list[tuple[str, int]] = []
        for row_id, metadata_json, commit_sha in rows:
            meta = parse_metadata_json(metadata_json)
            gh_id = meta.get("id")
            if (
                has_public_proof(meta)
                and _valid_github_id(gh_id)
                and isinstance(commit_sha, str)
                and re.fullmatch(r"[0-9a-fA-F]{7,64}", commit_sha.strip())
            ):
                continue
            meta = {**meta, "private": True, "visibility_verified": False}
            meta.pop("visibility_check_failed", None)  # heal it now, no back-off
            updates.append((json.dumps(stamp_visibility_version(meta)), row_id))

        if updates:
            await db.executemany(
                "UPDATE repo_index SET is_private = 1, access_level = 'private_filtered', "
                "metadata_json = ? WHERE id = ?",
                updates,
            )
            await db.commit()
            log.warning(
                "repo_index visibility migration: %d public repositories without a "
                "public-content proof re-marked private; the startup heal re-checks them",
                len(updates),
            )

    async def _migrate_repo_audit_log_identity(self, db: aiosqlite.Connection):
        """Rebuild repo_audit_log without the cascade to repo_index (#72).

        The old table deleted every audit row of a repository when its index
        was removed, and recorded only the index id, which a rebuild can bind
        to another repository. The rows are copied into a table with no
        foreign key and two identity columns, filled from the index each row
        points at now (the same repository /repo audit showed for it), then
        swapped in, in one transaction. A copy that loses a row rolls back
        and fails startup, leaving the old table as it was.
        """
        # The index row an audit row points at, only when it belongs to the
        # same server or is global: a rebound or reused index id never lends
        # another server's repository to a row (PR 99 council, item 11).
        same_scope = "(r.guild_id IS NULL OR r.guild_id IS a.guild_id)"

        async def schema() -> tuple[list, list]:
            # A read error raises: running on the old table would fail every
            # audit read and write (PR 99 council, item 4).
            async with db.execute("PRAGMA table_info(repo_audit_log)") as cur:
                cols = [r[1] for r in await cur.fetchall()]
            async with db.execute("PRAGMA foreign_key_list(repo_audit_log)") as cur:
                fks = await cur.fetchall()
            return cols, fks

        def migrated(cols: list, fks: list) -> bool:
            return {"repo_url", "repo_github_id"} <= set(cols) and not fks

        cols, foreign_keys = await schema()
        if not cols:
            return
        gh_idx = _STORED_GITHUB_ID_SQL.replace("metadata_json", "r.metadata_json")
        if migrated(cols, foreign_keys):
            await self._fill_repo_audit_identity(db, same_scope, gh_idx)
            return

        await db.commit()  # end any implicit transaction before BEGIN
        try:
            await db.execute("BEGIN IMMEDIATE")
            # Read again under the write lock: another process may have
            # migrated the table since the first read (PR 99 council, item 3).
            cols, foreign_keys = await schema()
            if migrated(cols, foreign_keys):
                await db.commit()
                await self._fill_repo_audit_identity(db, same_scope, gh_idx)
                return
            # Both identity fields from the index only when the row has
            # neither, so a row never pairs one repository's URL with
            # another's id (PR 99 council, item 10).
            if "repo_url" in cols and "repo_github_id" in cols:
                url_src = ("COALESCE(a.repo_url, CASE WHEN a.repo_github_id IS NULL "
                           "THEN r.repo_url END)")
                gh_src = (f"COALESCE(a.repo_github_id, CASE WHEN a.repo_url IS NULL "
                          f"THEN {gh_idx} END)")
            elif "repo_url" in cols:
                url_src = "COALESCE(a.repo_url, r.repo_url)"
                gh_src = f"CASE WHEN a.repo_url IS NULL THEN {gh_idx} END"
            else:
                url_src, gh_src = "r.repo_url", gh_idx
            async with db.execute("SELECT COUNT(*) FROM repo_audit_log") as cur:
                count = (await cur.fetchone())[0]
            await db.execute("DROP TABLE IF EXISTS repo_audit_log_new")
            await db.execute(
                """
                CREATE TABLE repo_audit_log_new (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    repo_id INTEGER NOT NULL,
                    user_id TEXT NOT NULL,
                    guild_id TEXT,
                    query_text TEXT NOT NULL,
                    query_type TEXT,
                    blocked INTEGER DEFAULT 0,
                    block_reason TEXT,
                    results_count INTEGER,
                    timestamp TEXT NOT NULL,
                    repo_url TEXT,
                    repo_github_id INTEGER
                )
                """
            )
            await db.execute(
                f"""
                INSERT INTO repo_audit_log_new
                (id, repo_id, user_id, guild_id, query_text, query_type, blocked,
                 block_reason, results_count, timestamp, repo_url, repo_github_id)
                SELECT a.id, a.repo_id, a.user_id, a.guild_id, a.query_text,
                       a.query_type, a.blocked, a.block_reason, a.results_count,
                       a.timestamp, {url_src}, {gh_src}
                FROM repo_audit_log a
                LEFT JOIN repo_index r ON r.id = a.repo_id AND {same_scope}
                """
            )
            async with db.execute("SELECT COUNT(*) FROM repo_audit_log_new") as cur:
                copied = (await cur.fetchone())[0]
            if copied != count:
                raise RuntimeError(
                    f"repo_audit_log migration copied {copied} of {count} rows"
                )
            # AUTOINCREMENT never reuses an id: carry the old high-water mark
            # over, so ids of rows the cascade deleted are not handed out again.
            await db.execute(
                "INSERT INTO sqlite_sequence(name, seq) "
                "SELECT 'repo_audit_log_new', seq FROM sqlite_sequence "
                "WHERE name = 'repo_audit_log' AND NOT EXISTS ("
                "SELECT 1 FROM sqlite_sequence WHERE name = 'repo_audit_log_new')"
            )
            await db.execute(
                "UPDATE sqlite_sequence SET seq = MAX(seq, COALESCE("
                "(SELECT seq FROM sqlite_sequence WHERE name = 'repo_audit_log'), 0)) "
                "WHERE name = 'repo_audit_log_new'"
            )
            await db.execute("DROP TABLE repo_audit_log")
            await db.execute("ALTER TABLE repo_audit_log_new RENAME TO repo_audit_log")
            for name, column in (
                ("idx_audit_log_repo", "repo_id"),
                ("idx_audit_log_user", "user_id"),
                ("idx_audit_log_timestamp", "timestamp"),
                ("idx_audit_log_blocked", "blocked"),
            ):
                await db.execute(
                    f"CREATE INDEX IF NOT EXISTS {name} ON repo_audit_log({column})"
                )
            await db.commit()
        except Exception:
            log.exception("repo_audit_log migration failed; rolling back")
            try:
                await db.rollback()
            except Exception:
                pass
            raise
        log.warning(
            "repo_audit_log migration: %d rows kept; rows now outlive their index "
            "and record their repository", count,
        )

    @staticmethod
    async def _fill_repo_audit_identity(db, same_scope: str, gh_idx: str) -> None:
        """Fill audit rows that have no recorded repository (written by an
        older version after a rollback) from the index they point at, while
        it is there and in the same scope. Rows with any identity are never
        touched (PR 99 council, item 1)."""
        # No table alias in UPDATE (older SQLite builds lack it).
        scope = same_scope.replace("a.guild_id", "repo_audit_log.guild_id")
        join = f"FROM repo_index r WHERE r.id = repo_audit_log.repo_id AND {scope}"
        try:
            await db.execute(
                "UPDATE repo_audit_log SET "
                f"repo_url = (SELECT r.repo_url {join}), "
                f"repo_github_id = (SELECT {gh_idx} {join}) "
                "WHERE repo_url IS NULL AND repo_github_id IS NULL "
                f"AND EXISTS (SELECT 1 {join})"
            )
            await db.commit()
        except Exception:
            log.exception("Could not fill repository identity on older audit rows")

    async def _migrate_conversation_isolation(self, db: aiosqlite.Connection):
        """Add conversation_id column to llm_sessions and llm_messages if missing."""
        try:
            # Update llm_sessions
            async with db.execute("PRAGMA table_info(llm_sessions)") as cur:
                cols = [r[1] for r in await cur.fetchall()]
            if cols and "conversation_id" not in cols:
                await db.execute("ALTER TABLE llm_sessions ADD COLUMN conversation_id TEXT")
                await db.execute("CREATE INDEX IF NOT EXISTS idx_llm_sessions_conv ON llm_sessions(conversation_id)")

            # Update llm_messages
            async with db.execute("PRAGMA table_info(llm_messages)") as cur:
                cols = [r[1] for r in await cur.fetchall()]
            if cols and "conversation_id" not in cols:
                await db.execute("ALTER TABLE llm_messages ADD COLUMN conversation_id TEXT")
                await db.execute("CREATE INDEX IF NOT EXISTS idx_llm_messages_conv ON llm_messages(conversation_id)")

            await db.commit()
        except Exception as e:
            log.warning(f"Conversation isolation migration failed: {e}")

    async def _migrate_profiles_for_guild(self, db: aiosqlite.Connection):
        """Migrate profiles table to include guild_id for multi-guild support."""
        try:
            async with db.execute("PRAGMA table_info(profiles)") as cur:
                cols = [r[1] for r in await cur.fetchall()]

            if "guild_id" not in cols:
                # Old schema: user_id as primary key. Need to migrate.
                async with db.execute("SELECT COUNT(*) FROM profiles") as cur:
                    count = (await cur.fetchone())[0]

                if count > 0:
                    # Preserve data: assign existing profiles to a placeholder guild '0'
                    await db.execute("ALTER TABLE profiles RENAME TO profiles_old")
                    await db.executescript("""
                        CREATE TABLE IF NOT EXISTS profiles (
                            user_id TEXT NOT NULL,
                            guild_id TEXT NOT NULL,
                            location TEXT,
                            updated_at TEXT,
                            PRIMARY KEY (user_id, guild_id)
                        );
                        CREATE INDEX IF NOT EXISTS idx_profiles_guild ON profiles(guild_id);
                    """)
                    await db.execute(
                        "INSERT INTO profiles(user_id, guild_id, location, updated_at) "
                        "SELECT user_id, '0', location, updated_at FROM profiles_old"
                    )
                    await db.execute("DROP TABLE profiles_old")
                    await db.commit()
        except Exception:
            pass

    async def _migrate_rate_limits_for_guild(self, db: aiosqlite.Connection):
        """Migrate rate_limits table to include guild_id for multi-guild support."""
        try:
            async with db.execute("PRAGMA table_info(rate_limits)") as cur:
                cols = [r[1] for r in await cur.fetchall()]

            if "guild_id" not in cols:
                # Old schema without guild_id. Drop and recreate (rate limits are ephemeral).
                await db.execute("DROP TABLE IF EXISTS rate_limits")
                await db.executescript("""
                    CREATE TABLE IF NOT EXISTS rate_limits (
                        user_id TEXT NOT NULL,
                        guild_id TEXT NOT NULL,
                        timestamp TEXT NOT NULL,
                        PRIMARY KEY (user_id, guild_id, timestamp)
                    );
                    CREATE INDEX IF NOT EXISTS idx_rate_limits_user ON rate_limits(user_id);
                    CREATE INDEX IF NOT EXISTS idx_rate_limits_guild ON rate_limits(guild_id);
                    CREATE INDEX IF NOT EXISTS idx_rate_limits_timestamp ON rate_limits(timestamp);
                """)
                await db.commit()
        except Exception:
            pass

    async def _migrate_fortune_cache_for_guild(self, db: aiosqlite.Connection):
        """Migrate fortune_cache table to include guild_id for multi-guild support."""
        try:
            async with db.execute("PRAGMA table_info(fortune_cache)") as cur:
                cols = [r[1] for r in await cur.fetchall()]

            if "guild_id" not in cols:
                # Old schema without guild_id. Drop and recreate (fortune cache is ephemeral).
                await db.execute("DROP TABLE IF EXISTS fortune_cache")
                await db.executescript("""
                    CREATE TABLE IF NOT EXISTS fortune_cache (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        user_id TEXT NOT NULL,
                        guild_id TEXT NOT NULL,
                        fortune_text TEXT NOT NULL,
                        created_at TEXT NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS idx_fortune_user_date ON fortune_cache(user_id, guild_id, date(created_at));
                """)
                await db.commit()
        except Exception:
            pass

    async def _cleanup_old_rate_limits(self, db: aiosqlite.Connection):
        """Clean up rate limit entries older than 2 minutes."""
        try:
            cutoff = (utcnow() - timedelta(minutes=2)).isoformat()
            await db.execute("DELETE FROM rate_limits WHERE timestamp < ?", (cutoff,))
        except Exception:
            pass

    async def _create_connection(self) -> aiosqlite.Connection:
        """Create a new database connection with proper settings."""
        conn = await aiosqlite.connect(self.db_path)
        # Set busy timeout to 30 seconds to avoid "database is locked" errors
        await conn.execute("PRAGMA busy_timeout = 30000")
        # Use WAL mode for better concurrency (reads don't block writes)
        await conn.execute("PRAGMA journal_mode = WAL")
        # Enforce declared foreign keys (off by default in SQLite)
        await conn.execute("PRAGMA foreign_keys = ON")
        # Overwrite deleted content with zeros, so text a member deleted
        # does not stay in free space in the database file (ops #183).
        await conn.execute("PRAGMA secure_delete = ON")
        # Python's str.lower() for name comparisons that must match the
        # Python-side rule (see copy_global_personality_to_guild).
        await conn.create_function("py_lower", 1, _py_lower, deterministic=True)
        return conn

    @asynccontextmanager
    async def get_connection(self) -> AsyncIterator[aiosqlite.Connection]:
        """Get a connection from the pool or create a new one."""
        overflow = False
        async with self._pool_lock:
            generation = self._pool_generation
            # Try to reuse an existing connection from the pool
            while self._pool:
                conn = self._pool.pop()
                # Check if connection is still valid
                try:
                    await conn.execute("SELECT 1")
                    self._active_connections += 1
                    break
                except Exception:
                    # Connection is dead, try next one
                    try:
                        await conn.close()
                    except Exception:
                        pass
                    continue
            else:
                # No valid connections in pool, create new one if under limit
                if self._active_connections < self._pool_size:
                    conn = await self._create_connection()
                    self._active_connections += 1
                else:
                    # Pool exhausted, create temporary overflow connection
                    overflow = True
                    conn = await self._create_connection()

        try:
            yield conn
        finally:
            # Rollback any uncommitted transaction before returning to pool
            # This prevents "database is locked" errors from stale transactions
            try:
                await conn.rollback()
            except Exception:
                pass
            if overflow:
                # Overflow connections are never pooled or counted
                try:
                    await conn.close()
                except Exception:
                    pass
            else:
                # Return connection to pool
                async with self._pool_lock:
                    if generation != self._pool_generation:
                        # Checked out before close_all_connections: closed,
                        # not pooled, and not counted (the close reset the
                        # count). Compared under the lock the close takes.
                        try:
                            await conn.close()
                        except Exception:
                            pass
                    else:
                        if len(self._pool) < self._pool_size:
                            self._pool.append(conn)
                        else:
                            # A failed close must not surface as a failure of the
                            # work this connection already committed.
                            try:
                                await conn.close()
                            except Exception:
                                log.warning("Failed to close surplus DB connection", exc_info=True)
                        self._active_connections = max(0, self._active_connections - 1)

    async def close_all_connections(self, checkpoint: bool = True):
        """Close all pooled connections, after checkpointing WAL by default.

        Args:
            checkpoint: Run ``PRAGMA wal_checkpoint(TRUNCATE)`` first (shutdown).
                A short-lived instance (a tool call's Storage) passes False:
                the database-wide checkpoint waits on any other writer for up
                to the busy timeout, which a per-call close must not do
                (#132 review).
        """
        if self._repo_knowledge is not None:
            try:
                await self._repo_knowledge.db.close()
            except Exception:
                log.exception("Failed to close RepositoryKnowledge connection")
            self._repo_knowledge = None
        async with self._pool_lock:
            # Checkpoint WAL before closing to merge it into the main DB
            if checkpoint and self._pool:
                try:
                    await self._pool[0].execute("PRAGMA wal_checkpoint(TRUNCATE)")
                    log.info("WAL checkpoint completed on shutdown")
                except Exception:
                    log.exception("WAL checkpoint failed on shutdown")
            for conn in self._pool:
                try:
                    await conn.close()
                except Exception:
                    pass
            self._pool.clear()
            self._active_connections = 0
            self._pool_generation += 1

    # -------------------- Rate Limiting --------------------
    async def record_rate_limit(self, user_id: int, guild_id: int) -> None:
        """Record a rate limit event for a user in a guild."""
        async with self.get_connection() as db:
            now = now_iso()
            await db.execute(
                "INSERT INTO rate_limits(user_id, guild_id, timestamp) VALUES (?, ?, ?)",
                (str(user_id), str(guild_id), now)
            )
            await db.commit()

    async def get_rate_limit_count(self, user_id: int, guild_id: int, minutes: int = 1) -> int:
        """Get the count of rate limit events for a user in a guild in the last N minutes."""
        async with self.get_connection() as db:
            cutoff = (utcnow() - timedelta(minutes=minutes)).isoformat()
            async with db.execute(
                "SELECT COUNT(*) FROM rate_limits WHERE user_id = ? AND guild_id = ? AND timestamp > ?",
                (str(user_id), str(guild_id), cutoff)
            ) as cur:
                row = await cur.fetchone()
                return int(row[0]) if row else 0

    async def cleanup_old_rate_limits(self, minutes: int = 2) -> None:
        """Clean up rate limit entries older than N minutes."""
        async with self.get_connection() as db:
            cutoff = (utcnow() - timedelta(minutes=minutes)).isoformat()
            await db.execute("DELETE FROM rate_limits WHERE timestamp < ?", (cutoff,))
            await db.commit()

    # -------------------- Asset storage (versioned) --------------------
    async def upsert_asset_version(
        self,
        *,
        guild_id: int | None,
        name: str,
        type: str,
        content: bytes,
        mime_type: str | None,
        updated_by: int,
        note: str | None = None,
    ) -> tuple[int, int]:
        """Create a new version for an asset, creating the asset if needed.

        Returns (asset_id, version).
        """
        import hashlib
        now = now_iso()
        gid = str(guild_id) if guild_id is not None else None
        async with self.get_connection() as db:
            # Find or create asset
            async with db.execute(
                "SELECT id, current_version FROM assets WHERE guild_id IS ? AND name = ? AND type = ?",
                (gid, name, type),
            ) as cur:
                row = await cur.fetchone()
            if row is None:
                cur2 = await db.execute(
                    "INSERT INTO assets(guild_id, name, type, current_version, created_at, updated_at, created_by) VALUES (?, ?, ?, 1, ?, ?, ?)",
                    (gid, name, type, now, now, str(updated_by)),
                )
                asset_id = int(cur2.lastrowid)
                version = 1
            else:
                asset_id = int(row[0])
                version = int(row[1]) + 1
                await db.execute(
                    "UPDATE assets SET current_version = ?, updated_at = ? WHERE id = ?",
                    (version, now, asset_id),
                )

            sha = hashlib.sha256(content or b"").hexdigest()
            await db.execute(
                """
                INSERT INTO asset_versions(asset_id, version, content, mime_type, note, updated_by, sha256, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (asset_id, version, content, mime_type, note, str(updated_by), sha, now),
            )
            await db.commit()
            return asset_id, version

    async def get_asset_latest(
        self,
        *,
        guild_id: int | None,
        name: str,
        type: str,
    ) -> tuple[int, int, bytes | None, str | None] | None:
        """Fetch latest version of an asset.

        Returns (asset_id, version, content, mime_type) or None.
        """
        gid = str(guild_id) if guild_id is not None else None
        async with self.get_connection() as db:
            async with db.execute(
                "SELECT id, current_version FROM assets WHERE guild_id IS ? AND name = ? AND type = ?",
                (gid, name, type),
            ) as cur:
                row = await cur.fetchone()
            if not row:
                return None
            asset_id = int(row[0])
            ver = int(row[1])
            async with db.execute(
                "SELECT content, mime_type FROM asset_versions WHERE asset_id = ? AND version = ?",
                (asset_id, ver),
            ) as cur2:
                r2 = await cur2.fetchone()
            if not r2:
                return (asset_id, ver, None, None)
            return (asset_id, ver, r2[0], r2[1])

    async def list_assets(
        self, *, guild_id: int | None, type: str | None = None, limit: int = 100
    ) -> list[tuple[int, str, str, int, str, str]]:
        """List assets with latest version. Returns (id, name, type, current_version, created_at, updated_at)."""
        gid = str(guild_id) if guild_id is not None else None
        async with self.get_connection() as db:
            if type:
                async with db.execute(
                    """
                    SELECT id, name, type, current_version, created_at, updated_at
                    FROM assets
                    WHERE guild_id IS ? AND type = ?
                    ORDER BY updated_at DESC
                    LIMIT ?
                    """,
                    (gid, type, int(limit)),
                ) as cur:
                    rows = await cur.fetchall()
            else:
                async with db.execute(
                    """
                    SELECT id, name, type, current_version, created_at, updated_at
                    FROM assets
                    WHERE guild_id IS ?
                    ORDER BY updated_at DESC
                    LIMIT ?
                    """,
                    (gid, int(limit)),
                ) as cur:
                    rows = await cur.fetchall()
            out: list[tuple[int, str, str, int, str, str]] = []
            for r in rows:
                out.append((int(r[0]), str(r[1]), str(r[2]), int(r[3]), str(r[4]), str(r[5])))
            return out

    async def get_asset_version(
        self, *, asset_id: int, version: int
    ) -> tuple[bytes | None, str | None, str | None, str | None] | None:
        """Return (content, mime_type, note, created_at) for a specific version."""
        async with self.get_connection() as db:
            async with db.execute(
                "SELECT content, mime_type, note, created_at FROM asset_versions WHERE asset_id = ? AND version = ?",
                (asset_id, version),
            ) as cur:
                row = await cur.fetchone()
            if not row:
                return None
            return (row[0], row[1], row[2], row[3])

    async def get_asset_meta_and_versions(
        self, *, guild_id: int | None, name: str, type: str
    ) -> tuple[int, str, str, int, str, str, str, list[tuple[int, str, str, str | None, str | None]]] | None:
        """
        Return asset metadata and version history.

        Returns (asset_id, name, type, current_version, created_at, updated_at, created_by,
                 versions[(version, created_at, updated_by, note, sha256)]) or None
        """
        gid = str(guild_id) if guild_id is not None else None
        async with self.get_connection() as db:
            async with db.execute(
                "SELECT id, name, type, current_version, created_at, updated_at, created_by FROM assets WHERE guild_id IS ? AND name = ? AND type = ?",
                (gid, name, type),
            ) as cur:
                row = await cur.fetchone()
            if not row:
                return None
            asset_id = int(row[0])
            async with db.execute(
                "SELECT version, created_at, updated_by, note, sha256 FROM asset_versions WHERE asset_id = ? ORDER BY version DESC",
                (asset_id,),
            ) as cur2:
                vers = await cur2.fetchall()
            versions = [(int(v[0]), str(v[1]), str(v[2]), (v[3] if v[3] is not None else None), (v[4] if v[4] is not None else None)) for v in vers]
            return (
                asset_id, str(row[1]), str(row[2]), int(row[3]), str(row[4]), str(row[5]), str(row[6]), versions
            )

    # -------------------- Runtime KV (transient state) --------------------
    async def compact_deleted_text(self) -> dict:
        """Remove what deleted rows leave behind in the database file
        (ops #183), for the nightly compaction.

        Each full-text index is merged with FTS5 ``optimize``, which drops
        the entries of deleted rows; with ``secure_delete`` on, the freed
        space is overwritten. A one-time VACUUM rebuilds the file to clear
        free pages left by deletions made before ``secure_delete`` was on;
        it runs only when the disk has room for it, and is tried again on
        later runs until it succeeds. Last, a TRUNCATE checkpoint empties
        the WAL file. Returns what ran."""
        result = {"optimized": [], "vacuumed": False, "vacuum_skipped": None,
                  "checkpoint_busy": False}
        self._compaction_stop = False
        async with self.get_connection() as db:
            self._compaction_db = db
            try:
                return await self._compact_on(db, result)
            finally:
                self._compaction_db = None

    async def interrupt_compaction(self) -> None:
        """Abort a compaction run in progress (shutdown, ops #183): SQLite
        rolls back its open statement (a VACUUM included), the run raises,
        and its pending flag stays for the next start."""
        # Also checked between steps: SQLite ignores an interrupt when no
        # statement is running, so one sent between steps would be lost.
        self._compaction_stop = True
        db = getattr(self, "_compaction_db", None)
        if db is not None:
            try:
                await db.interrupt()
            except Exception:
                log.warning("Could not interrupt the privacy compaction", exc_info=True)

    def _check_compaction_stop(self) -> None:
        if getattr(self, "_compaction_stop", False):
            raise CompactionStopped("privacy compaction stopped for shutdown")

    async def _compact_on(self, db, result: dict) -> dict:
        # The pending flag is marked "running", not deleted: it is
        # removed only when this run finishes, so a failure or a crash
        # leaves it for the next run. A deletion made meanwhile sets it
        # back to "1" (the triggers), and the next night runs again.
        # An upsert, not an update: the first run (owed only the VACUUM)
        # has no flag yet, and a crash before its checkpoint must still
        # leave one.
        await db.execute(
            "INSERT INTO runtime_kv(key, value, updated_at) VALUES (?, 'running', datetime('now')) "
            "ON CONFLICT(key) DO UPDATE SET value = 'running', updated_at = excluded.updated_at",
            (COMPACTION_PENDING_KEY,),
        )
        await db.commit()
        for table in FTS_TABLES:
            async with db.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
            ) as cur:
                if await cur.fetchone() is None:
                    continue
            self._check_compaction_stop()
            await db.execute(f"INSERT INTO {table}({table}) VALUES('optimize')")
            await db.commit()
            result["optimized"].append(table)

        async with db.execute(
            "SELECT value FROM runtime_kv WHERE key = ?", (COMPACTION_VACUUMED_KEY,)
        ) as cur:
            vacuumed = await cur.fetchone() is not None
        if not vacuumed:
            self._check_compaction_stop()
            reason = await asyncio.to_thread(self._vacuum_room_problem)
            self._check_compaction_stop()
            if reason:
                result["vacuum_skipped"] = reason
            else:
                try:
                    await db.execute("VACUUM")
                except Exception as exc:
                    # Stopped for shutdown: end the run here, flag kept.
                    self._check_compaction_stop()
                    # A busy database or a full temp disk: tried again
                    # at the next run; the checkpoint below still runs.
                    log.warning("Privacy compaction: VACUUM failed", exc_info=True)
                    result["vacuum_skipped"] = f"VACUUM failed ({type(exc).__name__})"
                else:
                    result["vacuumed"] = True
                    now = utcnow().isoformat()
                    await db.execute(
                        "INSERT INTO runtime_kv(key, value, updated_at) VALUES (?, ?, ?) "
                        "ON CONFLICT(key) DO UPDATE SET value = excluded.value, "
                        "updated_at = excluded.updated_at",
                        (COMPACTION_VACUUMED_KEY, now, now),
                    )
                    await db.commit()
        # The WAL file holds copies of changed pages until a checkpoint
        # writes them back; TRUNCATE then empties it. A reader keeping
        # the checkpoint from finishing reports busy (first column 1).
        self._check_compaction_stop()
        async with db.execute("PRAGMA wal_checkpoint(TRUNCATE)") as cur:
            row = await cur.fetchone()
        result["checkpoint_busy"] = bool(row and row[0])
        if result["checkpoint_busy"]:
            # Run again next night, even when this run had no flag (the
            # first run, owed only the VACUUM).
            await mark_compaction_pending(db)
            await db.commit()
        else:
            await db.execute(
                "DELETE FROM runtime_kv WHERE key = ? AND value = 'running'",
                (COMPACTION_PENDING_KEY,),
            )
            await db.commit()
        return result

    def _vacuum_room_problem(self) -> str | None:
        """Why the one-time VACUUM can't run now, or None if the disk has
        room for it. Blocking: run in a thread."""
        try:
            size = os.path.getsize(self.db_path)
            if os.path.exists(self.db_path + "-wal"):
                size += os.path.getsize(self.db_path + "-wal")
            free = shutil.disk_usage(os.path.dirname(os.path.abspath(self.db_path))).free
        except OSError:
            log.warning("Privacy compaction: could not measure the disk", exc_info=True)
            return "could not measure the disk"
        needed = 2 * size + VACUUM_FREE_MARGIN_BYTES
        if free < needed:
            return f"{free // (1024 * 1024)} MB free, {needed // (1024 * 1024)} MB needed"
        return None

    async def compaction_needed(self) -> bool:
        """Whether a compaction has work: indexed text was deleted or
        rewritten since the last one, or the one-time VACUUM is not done."""
        async with self.get_connection() as db:
            async with db.execute(
                "SELECT key FROM runtime_kv WHERE key IN (?, ?)",
                (COMPACTION_PENDING_KEY, COMPACTION_VACUUMED_KEY),
            ) as cur:
                keys = {r[0] for r in await cur.fetchall()}
        return COMPACTION_PENDING_KEY in keys or COMPACTION_VACUUMED_KEY not in keys

    async def set_runtime_kv(self, key: str, value: str) -> None:
        async with self.get_connection() as db:
            await db.execute(
                "INSERT INTO runtime_kv(key, value, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                (key, value, now_iso()),
            )
            await db.commit()

    async def get_runtime_kv(self, key: str) -> Optional[str]:
        async with self.get_connection() as db:
            async with db.execute("SELECT value FROM runtime_kv WHERE key = ?", (key,)) as cur:
                row = await cur.fetchone()
                return str(row[0]) if row else None

    async def del_runtime_kv(self, key: str) -> None:
        async with self.get_connection() as db:
            await db.execute("DELETE FROM runtime_kv WHERE key = ?", (key,))
            await db.commit()

    async def list_runtime_kv(self, prefix: str) -> list[tuple[str, str]]:
        """(key, value) for every runtime_kv key that starts with ``prefix``."""
        hi = prefix[:-1] + chr(ord(prefix[-1]) + 1) if prefix else None
        async with self.get_connection() as db:
            if hi is None:
                sql, args = "SELECT key, value FROM runtime_kv ORDER BY key", ()
            else:
                sql, args = ("SELECT key, value FROM runtime_kv WHERE key >= ? AND key < ? "
                             "ORDER BY key", (prefix, hi))
            async with db.execute(sql, args) as cur:
                return [(str(k), str(v)) for k, v in await cur.fetchall()]

    # -------------------- Reports / Suggestions --------------------
    async def create_report(
        self,
        *,
        guild_id: int | None,
        user_id: int,
        category: str,
        title: str,
        details: str | None,
    ) -> int:
        async with self.get_connection() as db:
            now = now_iso()
            cur = await db.execute(
                """
                INSERT INTO reports(guild_id, user_id, category, title, details, status, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, 'open', ?, ?)
                """,
                (str(guild_id) if guild_id is not None else None, str(user_id), category, title, details or None, now, now),
            )
            await db.commit()
            return int(cur.lastrowid)

    async def add_report_comment(self, report_id: int, user_id: int, comment: str) -> int | None:
        """Store a comment on a report. Returns its id, or None when the
        report no longer exists (nothing is stored then)."""
        async with self.get_connection() as db:
            now = now_iso()
            cur = await db.execute(
                "INSERT INTO report_comments(report_id, user_id, comment, created_at) "
                "SELECT ?, ?, ?, ? WHERE EXISTS (SELECT 1 FROM reports WHERE id = ?)",
                (int(report_id), str(user_id), comment, now, int(report_id)),
            )
            stored = cur.rowcount > 0
            comment_id = int(cur.lastrowid) if stored else None
            if stored:
                await db.execute("UPDATE reports SET updated_at = ? WHERE id = ?", (now, int(report_id)))
            await db.commit()
            return comment_id

    async def add_report_support(self, report_id: int, user_id: int) -> bool:
        """Record ``user_id``'s support of a report.

        Returns True when the support is stored (now or already), False when
        it is not, as when the report no longer exists. The caller must not
        tell the user it worked on False.
        """
        async with self.get_connection() as db:
            now = now_iso()
            try:
                await db.execute(
                    "INSERT OR IGNORE INTO report_supports(report_id, user_id, created_at) "
                    "SELECT ?, ?, ? WHERE EXISTS (SELECT 1 FROM reports WHERE id = ?)",
                    (int(report_id), str(user_id), now, int(report_id)),
                )
                await db.commit()
                cur = await db.execute(
                    "SELECT 1 FROM report_supports WHERE report_id = ? AND user_id = ?",
                    (int(report_id), str(user_id)),
                )
                return await cur.fetchone() is not None
            except Exception:
                log.exception("Could not store support for report %s", report_id)
                return False

    async def update_report_status(self, report_id: int, status: str, duplicate_of: int | None = None) -> None:
        async with self.get_connection() as db:
            now = now_iso()
            await db.execute(
                "UPDATE reports SET status = ?, duplicate_of = ?, updated_at = ? WHERE id = ?",
                (status, int(duplicate_of) if duplicate_of is not None else None, now, int(report_id)),
            )
            await db.commit()

    async def delete_unfiled_report(self, report_id: int, draft_id: int) -> bool:
        """Remove the report row of a submit that filed nothing, so a retry
        of the same draft does not leave two rows (issue 17).

        Everything is checked in the one DELETE, so nothing can change
        between the checks and the removal. The row goes only when:

        - it has no GitHub issue link;
        - draft ``draft_id`` is ``active`` again, so its owner can retry it
          (a draft abandoned instead keeps its report row);
        - it has no comment and no support, anyone's: those were confirmed
          to a user and a retry would not bring them back.

        Its attachments go with it. Returns True if a row was deleted.
        """
        async with self.get_connection() as db:
            cur = await db.execute(
                """DELETE FROM reports
                   WHERE id = ? AND github_issue_url IS NULL
                     AND EXISTS (SELECT 1 FROM report_drafts d
                                 WHERE d.id = ? AND d.status = 'active')
                     AND NOT EXISTS (SELECT 1 FROM report_supports s WHERE s.report_id = reports.id)
                     AND NOT EXISTS (SELECT 1 FROM report_comments c WHERE c.report_id = reports.id)""",
                (report_id, draft_id),
            )
            await db.commit()
            return cur.rowcount > 0

    async def delete_new_report(self, report_id: int) -> bool:
        """Remove a report row just saved, before anything was filed or
        attached to it: its source was deleted while it was saved (ops
        #182). Nothing goes if it has an issue link, a comment, support or
        an attachment. Returns True if a row was deleted."""
        async with self.get_connection() as db:
            cur = await db.execute(
                """DELETE FROM reports
                   WHERE id = ? AND github_issue_url IS NULL
                     AND NOT EXISTS (SELECT 1 FROM report_supports s WHERE s.report_id = reports.id)
                     AND NOT EXISTS (SELECT 1 FROM report_comments c WHERE c.report_id = reports.id)
                     AND NOT EXISTS (SELECT 1 FROM report_attachments a WHERE a.report_id = reports.id)""",
                (int(report_id),),
            )
            await db.commit()
            return cur.rowcount > 0

    async def update_report_github_url(self, report_id: int, github_url: str) -> None:
        """Update the GitHub issue URL for a report."""
        async with self.get_connection() as db:
            await db.execute(
                "UPDATE reports SET github_issue_url = ? WHERE id = ?",
                (github_url, int(report_id)),
            )
            await db.commit()

    async def set_report_visibility(self, report_id: int, visibility: str, reason: str) -> None:
        """Record where a report's issue was filed ('public' or 'private') and why."""
        async with self.get_connection() as db:
            await db.execute(
                "UPDATE reports SET visibility = ?, visibility_reason = ? WHERE id = ?",
                (visibility, reason, int(report_id)),
            )
            await db.commit()

    async def list_user_report_issue_urls(self, guild_id: int, user_id: int) -> list[str]:
        """GitHub issue URLs of this user's reports in this guild, oldest first."""
        async with self.get_connection() as db:
            async with db.execute(
                "SELECT github_issue_url FROM reports WHERE guild_id = ? AND user_id = ? "
                "AND github_issue_url IS NOT NULL AND github_issue_url != '' ORDER BY id",
                (str(guild_id), str(user_id)),
            ) as cur:
                rows = await cur.fetchall()
        return [str(r[0]) for r in rows]

    async def get_report(self, report_id: int) -> tuple[int, int | None, int, str, str, str | None, str, str | None, str]:
        async with self.get_connection() as db:
            async with db.execute(
                "SELECT id, CAST(guild_id AS INTEGER), CAST(user_id AS INTEGER), category, title, details, status, duplicate_of, updated_at FROM reports WHERE id = ?",
                (int(report_id),),
            ) as cur:
                r = await cur.fetchone()
                if not r:
                    raise ValueError("Report not found")
                return (int(r[0]), int(r[1]) if r[1] is not None else None, int(r[2]), str(r[3]), str(r[4]), r[5] if r[5] is not None else None, str(r[6]), (str(r[7]) if r[7] is not None else None), str(r[8]))

    async def get_report_comment_count(self, report_id: int) -> int:
        async with self.get_connection() as db:
            async with db.execute("SELECT COUNT(1) FROM report_comments WHERE report_id = ?", (int(report_id),)) as cur:
                row = await cur.fetchone()
                return int(row[0]) if row else 0

    async def get_report_support_count(self, report_id: int) -> int:
        async with self.get_connection() as db:
            async with db.execute("SELECT COUNT(1) FROM report_supports WHERE report_id = ?", (int(report_id),)) as cur:
                row = await cur.fetchone()
                return int(row[0]) if row else 0

    async def list_report_comments(self, report_id: int, limit: int = 10) -> list[tuple[int, int, str, str]]:
        async with self.get_connection() as db:
            async with db.execute(
                "SELECT CAST(user_id AS INTEGER), comment, created_at, id FROM report_comments WHERE report_id = ? ORDER BY id DESC LIMIT ?",
                (int(report_id), int(limit)),
            ) as cur:
                rows = await cur.fetchall()
                return [(int(r[0]), str(r[1]), str(r[2]), int(r[3])) for r in rows]

    async def search_reports(
        self,
        *,
        guild_id: int | None,
        category: str | None,
        query: str,
        target_repo: str | None = None,
        limit: int = 5,
    ) -> list[tuple[int, str, str, str, int, int]]:
        """Return [(id, category, title, updated_at, supports, comments)] loosely matching query.
        Ranking is computed in Python via simple token matching.
        """
        gid = str(guild_id) if guild_id is not None else None
        tokens = [t for t in (query or "").lower().split() if len(t) >= 3][:6]
        async with self.get_connection() as db:
            # Fetch recent candidates (cap 100) then rank in Python
            # Build WHERE clause based on filters
            conditions = ["(guild_id IS ? OR guild_id IS NULL)"]
            params: list = [gid]
            if category:
                conditions.append("category = ?")
                params.append(category)
            if target_repo:
                conditions.append("target_repo = ?")
                params.append(target_repo)
            where_clause = " AND ".join(conditions)
            sql = f"SELECT id, category, title, COALESCE(details,''), updated_at FROM reports WHERE {where_clause} ORDER BY updated_at DESC LIMIT 100"
            async with db.execute(sql, tuple(params)) as cur:
                candidates = await cur.fetchall()
            # Compute a naive score
            scored: list[tuple[float, tuple[int, str, str, str]]] = []
            for r in candidates:
                rid, cat, title, det, upd = int(r[0]), str(r[1]), str(r[2]), str(r[3]), str(r[4])
                text = f"{title.lower()} {det.lower()}"
                score = 0.0
                for t in tokens:
                    if t in text:
                        score += 1.0 + (0.5 if t in title.lower() else 0.0)
                if score > 0.0 or not tokens:
                    scored.append((score, (rid, cat, title, upd)))
            scored.sort(key=lambda x: (-x[0], x[1][3]), reverse=False)
            top = [s[1] for s in scored[:limit]]
            # Get counts
            out: list[tuple[int, str, str, str, int, int]] = []
            for rid, cat, title, upd in top:
                # counts
                async with db.execute("SELECT COUNT(1) FROM report_supports WHERE report_id = ?", (rid,)) as c1:
                    sup = int((await c1.fetchone())[0])
                async with db.execute("SELECT COUNT(1) FROM report_comments WHERE report_id = ?", (rid,)) as c2:
                    com = int((await c2.fetchone())[0])
                out.append((rid, cat, title, upd, sup, com))
            return out

    async def list_reports(
        self,
        *,
        guild_id: int | None,
        category: str | None = None,
        status: str | None = None,
        order_by: str = "updated_desc",
        limit: int = 25,
    ) -> list[tuple[int, str, str, str, str, int, int, int]]:
        """List reports with counts: (id, category, status, title, updated_at, supports, comments, user_id)."""
        gid = str(guild_id) if guild_id is not None else None
        where = ["(guild_id IS ? OR guild_id IS NULL)"]
        params: list = [gid]
        if category:
            where.append("category = ?")
            params.append(category)
        if status:
            where.append("status = ?")
            params.append(status)
        order_sql = {
            "updated_desc": "updated_at DESC",
            "updated_asc": "updated_at ASC",
            "newest": "id DESC",
            "oldest": "id ASC",
        }.get(order_by, "updated_at DESC")
        async with self.get_connection() as db:
            sql = f"SELECT id, category, status, title, updated_at, user_id FROM reports WHERE {' AND '.join(where)} ORDER BY {order_sql} LIMIT ?"
            params2 = params + [int(limit)]
            async with db.execute(sql, params2) as cur:
                rows = await cur.fetchall()
            out: list[tuple[int, str, str, str, str, int, int, int]] = []
            for r in rows:
                rid = int(r[0])
                user_id = int(r[5]) if r[5] else 0
                async with db.execute("SELECT COUNT(1) FROM report_supports WHERE report_id = ?", (rid,)) as c1:
                    sup = int((await c1.fetchone())[0])
                async with db.execute("SELECT COUNT(1) FROM report_comments WHERE report_id = ?", (rid,)) as c2:
                    com = int((await c2.fetchone())[0])
                out.append((rid, str(r[1]), str(r[2]), str(r[3]), str(r[4]), sup, com, user_id))
            return out

    # -------------------- Report Repos (per-guild GitHub repo config) --------------------
    async def add_report_repo(
        self,
        *,
        guild_id: int,
        name: str,
        repo: str,
        categories: list[str] | None = None,
        public: bool | None = None,
        private_repo: str | None = None,
    ) -> int:
        """Add a GitHub repo for /report command in this guild. Returns row id.

        On a fresh insert an omitted ``public``/``private_repo`` means not
        public / no private repo. On conflict an omitted value keeps the stored
        one, so re-adding a target never silently makes it non-public.
        """
        import json
        cats = json.dumps(categories or ["error", "suggestion"])
        async with self.get_connection() as db:
            now = now_iso()
            cur = await db.execute(
                """
                INSERT INTO report_repos(guild_id, name, repo, categories, enabled, created_at,
                                         public, private_repo)
                VALUES (?, ?, ?, ?, 1, ?, ?, ?)
                ON CONFLICT(guild_id, name) DO UPDATE SET repo=excluded.repo, categories=excluded.categories,
                    public=COALESCE(?, public), private_repo=COALESCE(?, private_repo)
                """,
                (
                    str(guild_id), name, repo, cats, now,
                    1 if public else 0, private_repo,
                    None if public is None else (1 if public else 0), private_repo,
                ),
            )
            await db.commit()
            return int(cur.lastrowid)

    async def remove_report_repo(self, guild_id: int, name: str) -> bool:
        """Remove a repo from guild's report config. Returns True if deleted."""
        async with self.get_connection() as db:
            cur = await db.execute(
                "DELETE FROM report_repos WHERE guild_id = ? AND name = ?",
                (str(guild_id), name),
            )
            await db.commit()
            return cur.rowcount > 0

    async def list_report_repos(self, guild_id: int) -> list[tuple[int, str, str, list[str], bool]]:
        """List all repos for guild: [(id, name, repo, categories, enabled)]."""
        import json
        async with self.get_connection() as db:
            async with db.execute(
                "SELECT id, name, repo, categories, enabled FROM report_repos WHERE guild_id = ? ORDER BY name",
                (str(guild_id),),
            ) as cur:
                rows = await cur.fetchall()
        return [
            (int(r[0]), str(r[1]), str(r[2]), _stored_categories(r[3]), bool(r[4]))
            for r in rows
        ]

    async def get_report_repo(self, guild_id: int, name: str) -> tuple[int, str, str, list[str], bool] | None:
        """Get a specific repo config by name: (id, name, repo, categories, enabled) or None."""
        import json
        async with self.get_connection() as db:
            async with db.execute(
                "SELECT id, name, repo, categories, enabled FROM report_repos WHERE guild_id = ? AND name = ?",
                (str(guild_id), name),
            ) as cur:
                r = await cur.fetchone()
        if not r:
            return None
        return (int(r[0]), str(r[1]), str(r[2]), _stored_categories(r[3]), bool(r[4]))

    async def update_report_repo(
        self,
        guild_id: int,
        name: str,
        *,
        new_name: str | None = None,
        repo: str | None = None,
        categories: list[str] | None = None,
        enabled: bool | None = None,
        investigate: bool | None = None,
        public: bool | None = None,
        private_repo: str | None = None,
        clear_private_repo: bool = False,
    ) -> bool:
        """Update repo config fields. Returns True if updated."""
        import json
        sets: list[str] = []
        params: list = []
        if new_name is not None:
            sets.append("name = ?")
            params.append(new_name)
        if repo is not None:
            sets.append("repo = ?")
            params.append(repo)
        if categories is not None:
            sets.append("categories = ?")
            params.append(json.dumps(categories))
        if enabled is not None:
            sets.append("enabled = ?")
            params.append(1 if enabled else 0)
        if investigate is not None:
            sets.append("investigate = ?")
            params.append(1 if investigate else 0)
        if public is not None:
            sets.append("public = ?")
            params.append(1 if public else 0)
        if clear_private_repo:
            sets.append("private_repo = NULL")
        elif private_repo is not None:
            sets.append("private_repo = ?")
            params.append(private_repo)
        if not sets:
            return False
        params.extend([str(guild_id), name])
        async with self.get_connection() as db:
            cur = await db.execute(
                f"UPDATE report_repos SET {', '.join(sets)} WHERE guild_id = ? AND name = ?",
                params,
            )
            await db.commit()
            return cur.rowcount > 0

    async def get_report_repo_visibility_or_none(
        self, guild_id: int, name: str
    ) -> tuple[bool, str | None] | None:
        """Return (public, private_repo) for a report target; None when it has no row.

        Converted as ``list_report_target_rows`` does: ``public`` 0 or 1 is a
        bool and a NULL or empty ``private_repo`` is None; any other value is
        returned unchanged, never converted."""
        async with self.get_connection() as db:
            async with db.execute(
                "SELECT COALESCE(public, 0), private_repo FROM report_repos WHERE guild_id = ? AND name = ?",
                (str(guild_id), name),
            ) as cur:
                r = await cur.fetchone()
        if not r:
            return None
        return (_stored_public(r[0]), _stored_private_repo(r[1]))

    async def list_report_target_rows(
        self, guild_id: int
    ) -> list[tuple[str, str, bool, list[str], bool, str | None]]:
        """Every report target of this guild, read in a single query so a
        target and the policies of the targets sharing its repository come
        from one snapshot, ordered by name:
        [(name, repo, enabled, categories, public, private_repo)].

        ``public`` 0 or 1 is returned as a bool and a NULL ``private_repo`` as
        None. A value of any other type (written to the table by hand) is
        returned unchanged, never converted, so the caller blocks the target
        instead of reading it as "not set"."""
        import json
        async with self.get_connection() as db:
            async with db.execute(
                "SELECT name, repo, enabled, categories, COALESCE(public, 0), private_repo "
                "FROM report_repos WHERE guild_id = ? ORDER BY name",
                (str(guild_id),),
            ) as cur:
                rows = await cur.fetchall()
        return [
            (
                str(r[0]), str(r[1]), bool(r[2]), _stored_categories(r[3]),
                _stored_public(r[4]), _stored_private_repo(r[5]),
            )
            for r in rows
        ]

    async def report_repo_protected_anywhere(
        self, repo: str, *, exclude_guild_id: int | None = None,
    ) -> bool:
        """Whether any server's report target names ``repo`` (ignoring case and
        surrounding spaces) with ``public`` set or a non-blank private
        repository. ``exclude_guild_id`` leaves one server's own targets out
        (an admin command: that server's targets bind each other anyway).

        A deliberate cross-guild read (see Docs/Instructions/db-schema.md): it
        answers only yes or no, never which server or which settings, so a DM
        or a server without its own target never sends a full report into a
        repository another server protects."""
        if not (repo or "").strip():
            return False
        sql = (
            "SELECT 1 FROM report_repos WHERE lower(trim(repo)) = lower(trim(?)) "
            "AND (COALESCE(public, 0) <> 0 OR trim(COALESCE(private_repo, '')) <> '')"
        )
        params: tuple = (repo,)
        if exclude_guild_id is not None:
            sql += " AND guild_id <> ?"
            params = (repo, str(exclude_guild_id))
        async with self.get_connection() as db:
            async with db.execute(sql + " LIMIT 1", params) as cur:
                return await cur.fetchone() is not None

    async def report_repo_named_elsewhere(
        self, repo: str, *, exclude_guild_id: int, unprotected_only: bool = False,
    ) -> bool:
        """Whether any other server's report target names ``repo`` (ignoring
        case and surrounding spaces). With ``unprotected_only``, only a target
        with ``public`` off and no private repository counts.

        A deliberate cross-guild read (see Docs/Instructions/db-schema.md),
        for an admin removing a target's protection: it answers only yes or
        no, never which server, which project or which settings."""
        if not (repo or "").strip():
            return False
        sql = "SELECT 1 FROM report_repos WHERE lower(trim(repo)) = lower(trim(?)) AND guild_id <> ?"
        if unprotected_only:
            sql += (
                " AND COALESCE(public, 0) = 0 AND trim(COALESCE(private_repo, '')) = ''"
            )
        async with self.get_connection() as db:
            async with db.execute(sql + " LIMIT 1", (repo, str(exclude_guild_id))) as cur:
                return await cur.fetchone() is not None

    async def get_report_repo_visibility(self, guild_id: int, name: str) -> tuple[bool, str | None]:
        """Return (public, private_repo) for a report target; (False, None) when it has no row."""
        found = await self.get_report_repo_visibility_or_none(guild_id, name)
        return found if found is not None else (False, None)

    async def is_report_repo_investigable(self, guild_id: int | None, repo: str) -> bool:
        """Whether bot-filed issues for ``repo`` in this guild may be auto-investigated.

        Keyed by the owner/repo string because that is what every issue-creation
        path holds. If several display names in the guild point at the same repo,
        any one of them turned off wins. A repo with no row (the legacy
        single-repo config) defaults to investigable.
        """
        async with self.get_connection() as db:
            async with db.execute(
                "SELECT MIN(COALESCE(investigate, 1)) FROM report_repos "
                "WHERE guild_id = ? AND lower(repo) = lower(?)",
                (str(guild_id or 0), repo),
            ) as cur:
                row = await cur.fetchone()
        if not row or row[0] is None:
            return True
        return bool(row[0])

    async def list_report_repos_not_investigable(self, guild_id: int) -> set[str]:
        """Display names of this guild's repos whose issues get ``[skip-agent]``.

        Matches ``is_report_repo_investigable``: when any name pointing at a
        repo has investigation off, every name for that repo is affected.
        """
        async with self.get_connection() as db:
            async with db.execute(
                "SELECT name FROM report_repos WHERE guild_id = ? AND lower(repo) IN ("
                "  SELECT lower(repo) FROM report_repos WHERE guild_id = ? AND investigate = 0)",
                (str(guild_id), str(guild_id)),
            ) as cur:
                rows = await cur.fetchall()
        return {str(r[0]) for r in rows}

    # -------------------- Report issue caps --------------------
    async def reserve_report_issue_slot(
        self,
        *,
        guild_id: int | None,
        user_id: int,
        repo: str | None,
        user_cap: int,
        guild_cap: int,
        window_hours: int = 24,
    ) -> tuple[int | None, str | None]:
        """Atomically claim one issue-creation slot under both daily caps.

        Returns ``(slot_id, None)`` when a slot was claimed, or
        ``(None, "user" | "guild")`` naming the cap that is full. A cap of 0
        or less means unlimited. The check and the insert are one SQL
        statement, so two reports racing each other cannot both slip past
        the last slot. Release the slot with ``release_report_issue_slot`` if
        the GitHub call then fails, so failures do not use up the quota.
        """
        gid = str(guild_id or 0)
        uid = str(user_id)
        now = utcnow()
        cutoff = (now - timedelta(hours=window_hours)).isoformat()
        # SQLite INTEGER max stands in for "unlimited".
        unlimited = 2**62
        ucap = user_cap if user_cap and user_cap > 0 else unlimited
        gcap = guild_cap if guild_cap and guild_cap > 0 else unlimited
        async with self.get_connection() as db:
            cur = await db.execute(
                """
                INSERT INTO report_issue_log(guild_id, user_id, repo, created_at)
                SELECT ?, ?, ?, ?
                WHERE (SELECT COUNT(*) FROM report_issue_log
                       WHERE guild_id = ? AND user_id = ? AND created_at > ?) < ?
                  AND (SELECT COUNT(*) FROM report_issue_log
                       WHERE guild_id = ? AND created_at > ?) < ?
                """,
                (gid, uid, repo, now.isoformat(),
                 gid, uid, cutoff, ucap,
                 gid, cutoff, gcap),
            )
            await db.commit()
            if cur.rowcount and cur.rowcount > 0:
                return int(cur.lastrowid), None
            async with db.execute(
                "SELECT COUNT(*) FROM report_issue_log WHERE guild_id = ? AND user_id = ? AND created_at > ?",
                (gid, uid, cutoff),
            ) as c2:
                row = await c2.fetchone()
            user_count = int(row[0]) if row else 0
        return None, ("user" if user_count >= ucap else "guild")

    async def release_report_issue_slot(self, slot_id: int) -> None:
        """Give back a slot whose GitHub issue was never created."""
        async with self.get_connection() as db:
            await db.execute(
                "DELETE FROM report_issue_log WHERE id = ? AND issue_url IS NULL",
                (slot_id,),
            )
            await db.commit()

    async def complete_report_issue_slot(self, slot_id: int, issue_url: str) -> None:
        """Record the issue URL on a claimed slot.

        The rolling window counts from when the issue was filed, so the
        timestamp moves from reservation to completion.
        """
        async with self.get_connection() as db:
            await db.execute(
                "UPDATE report_issue_log SET issue_url = ?, created_at = ? WHERE id = ?",
                (issue_url, now_iso(), slot_id),
            )
            await db.commit()

    async def count_report_issues(
        self, guild_id: int | None, *, user_id: int | None = None, window_hours: int = 24,
    ) -> int:
        """Issues filed in this guild (optionally by one user) in the window."""
        cutoff = (utcnow() - timedelta(hours=window_hours)).isoformat()
        sql = "SELECT COUNT(*) FROM report_issue_log WHERE guild_id = ? AND created_at > ?"
        params: list = [str(guild_id or 0), cutoff]
        if user_id is not None:
            sql += " AND user_id = ?"
            params.append(str(user_id))
        async with self.get_connection() as db:
            async with db.execute(sql, params) as cur:
                row = await cur.fetchone()
        return int(row[0]) if row else 0

    async def cleanup_old_report_issue_log(self, days: int = 30) -> None:
        """Drop cap-tracking rows older than N days."""
        cutoff = (utcnow() - timedelta(days=days)).isoformat()
        async with self.get_connection() as db:
            await db.execute("DELETE FROM report_issue_log WHERE created_at < ?", (cutoff,))
            await db.commit()

    # -------------------- Report Attachments (screenshots) --------------------
    async def add_report_attachment(
        self,
        *,
        report_id: int,
        filename: str,
        url: str,
        content_type: str | None = None,
        file_size: int | None = None,
        ai_description: str | None = None,
    ) -> int:
        """Add an attachment to a report. Returns attachment id."""
        async with self.get_connection() as db:
            now = now_iso()
            cur = await db.execute(
                """
                INSERT INTO report_attachments(report_id, filename, url, content_type, file_size, ai_description, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (int(report_id), filename, url, content_type, file_size, ai_description, now),
            )
            await db.commit()
            return int(cur.lastrowid)

    async def get_report_attachments(self, report_id: int) -> list[tuple[int, str, str, str | None, int | None, str | None]]:
        """Get all attachments for a report: [(id, filename, url, content_type, file_size, ai_description)]."""
        async with self.get_connection() as db:
            async with db.execute(
                "SELECT id, filename, url, content_type, file_size, ai_description FROM report_attachments WHERE report_id = ? ORDER BY id",
                (int(report_id),),
            ) as cur:
                rows = await cur.fetchall()
        return [
            (int(r[0]), str(r[1]), str(r[2]), r[3], r[4], r[5])
            for r in rows
        ]

    async def update_report_target_repo(self, report_id: int, target_repo: str) -> bool:
        """Update the target_repo field on a report."""
        async with self.get_connection() as db:
            cur = await db.execute(
                "UPDATE reports SET target_repo = ? WHERE id = ?",
                (target_repo, int(report_id)),
            )
            await db.commit()
            return cur.rowcount > 0

    async def update_report_details(self, report_id: int, details: str) -> bool:
        """Replace a report's details text."""
        async with self.get_connection() as db:
            cur = await db.execute(
                "UPDATE reports SET details = ?, updated_at = ? WHERE id = ?",
                (details, now_iso(), int(report_id)),
            )
            await db.commit()
            return cur.rowcount > 0

    # -------------------- User Reports (reporting other users) --------------------
    async def create_user_report(
        self,
        guild_id: int,
        reporter_id: int,
        reported_user_id: int,
        reason: str,
        details: str | None = None,
    ) -> int:
        """Create a report about a user and return the report ID."""
        async with self.get_connection() as db:
            now = now_iso()
            cur = await db.execute(
                """INSERT INTO user_reports
                   (guild_id, reporter_id, reported_user_id, reason, details, status, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, 'open', ?, ?)""",
                (str(guild_id), str(reporter_id), str(reported_user_id), reason, details, now, now),
            )
            await db.commit()
            return int(cur.lastrowid)

    async def get_user_report(
        self, report_id: int
    ) -> tuple[int, int, int, int, str, str | None, str, str | None, str | None, str | None, str, str] | None:
        """Get a user report by ID.

        Returns: (id, guild_id, reporter_id, reported_user_id, reason, details, status,
                  reviewed_by, reviewed_at, review_notes, created_at, updated_at) or None.
        """
        async with self.get_connection() as db:
            cur = await db.execute(
                """SELECT id, guild_id, reporter_id, reported_user_id, reason, details, status,
                          reviewed_by, reviewed_at, review_notes, created_at, updated_at
                   FROM user_reports WHERE id = ?""",
                (int(report_id),),
            )
            row = await cur.fetchone()
            if not row:
                return None
            return (
                int(row[0]), int(row[1]), int(row[2]), int(row[3]),
                str(row[4]), row[5], str(row[6]),
                row[7], row[8], row[9],
                str(row[10]), str(row[11])
            )

    async def list_user_reports(
        self,
        guild_id: int,
        status: str | None = None,
        reported_user_id: int | None = None,
        reporter_id: int | None = None,
        limit: int = 25,
        offset: int = 0,
    ) -> list[tuple[int, int, int, str, str | None, str, str, str]]:
        """List user reports with optional filters.

        Returns: list of (id, reporter_id, reported_user_id, reason, details, status, created_at, updated_at)
        """
        query = "SELECT id, reporter_id, reported_user_id, reason, details, status, created_at, updated_at FROM user_reports WHERE guild_id = ?"
        params: list = [str(guild_id)]

        if status:
            query += " AND status = ?"
            params.append(status)
        if reported_user_id:
            query += " AND reported_user_id = ?"
            params.append(str(reported_user_id))
        if reporter_id:
            query += " AND reporter_id = ?"
            params.append(str(reporter_id))

        query += " ORDER BY created_at DESC LIMIT ? OFFSET ?"
        params.extend([limit, offset])

        async with self.get_connection() as db:
            cur = await db.execute(query, params)
            rows = await cur.fetchall()
        return [
            (int(r[0]), int(r[1]), int(r[2]), str(r[3]), r[4], str(r[5]), str(r[6]), str(r[7]))
            for r in rows
        ]

    async def update_user_report_status(
        self,
        report_id: int,
        status: str,
        reviewed_by: int | None = None,
        review_notes: str | None = None,
    ) -> bool:
        """Update a user report's status and resolution details."""
        async with self.get_connection() as db:
            now = now_iso()
            if reviewed_by:
                cur = await db.execute(
                    """UPDATE user_reports
                       SET status = ?, reviewed_by = ?, reviewed_at = ?, review_notes = ?, updated_at = ?
                       WHERE id = ?""",
                    (status, str(reviewed_by), now, review_notes, now, int(report_id)),
                )
            else:
                cur = await db.execute(
                    """UPDATE user_reports SET status = ?, updated_at = ? WHERE id = ?""",
                    (status, now, int(report_id)),
                )
            await db.commit()
            return cur.rowcount > 0

    async def count_user_reports(
        self, guild_id: int, status: str | None = None, reported_user_id: int | None = None
    ) -> int:
        """Count user reports matching filters."""
        query = "SELECT COUNT(*) FROM user_reports WHERE guild_id = ?"
        params: list = [str(guild_id)]
        if status:
            query += " AND status = ?"
            params.append(status)
        if reported_user_id:
            query += " AND reported_user_id = ?"
            params.append(str(reported_user_id))
        async with self.get_connection() as db:
            cur = await db.execute(query, params)
            row = await cur.fetchone()
            return int(row[0]) if row else 0

    # -------------------- Report Notification Preferences --------------------
    async def get_report_notification_prefs(
        self, guild_id: int, user_id: int
    ) -> tuple[bool | None, bool | None]:
        """Get notification preferences for a user.

        Returns: (notify_project_reports, notify_user_reports)
        - None means use default behavior
        - True/False means explicit preference
        """
        async with self.get_connection() as db:
            cur = await db.execute(
                "SELECT notify_project_reports, notify_user_reports FROM report_notification_prefs WHERE guild_id = ? AND user_id = ?",
                (str(guild_id), str(user_id)),
            )
            row = await cur.fetchone()
            if row:
                # Convert 0/1/NULL to False/True/None
                proj = None if row[0] is None else bool(row[0])
                user = None if row[1] is None else bool(row[1])
                return (proj, user)
            return (None, None)

    async def set_report_notification_pref(
        self,
        guild_id: int,
        user_id: int,
        notify_project_reports: bool | None = None,
        notify_user_reports: bool | None = None,
    ) -> bool:
        """Set notification preferences for a user.

        Pass None to reset to default behavior, True/False for explicit preference.
        """
        async with self.get_connection() as db:
            now = now_iso()
            # Check if record exists
            cur = await db.execute(
                "SELECT id FROM report_notification_prefs WHERE guild_id = ? AND user_id = ?",
                (str(guild_id), str(user_id)),
            )
            existing = await cur.fetchone()

            # Convert bool/None to int/None
            proj_val = None if notify_project_reports is None else (1 if notify_project_reports else 0)
            user_val = None if notify_user_reports is None else (1 if notify_user_reports else 0)

            if existing:
                await db.execute(
                    """UPDATE report_notification_prefs
                       SET notify_project_reports = COALESCE(?, notify_project_reports),
                           notify_user_reports = COALESCE(?, notify_user_reports),
                           updated_at = ?
                       WHERE guild_id = ? AND user_id = ?""",
                    (proj_val, user_val, now, str(guild_id), str(user_id)),
                )
            else:
                await db.execute(
                    """INSERT INTO report_notification_prefs
                       (guild_id, user_id, notify_project_reports, notify_user_reports, created_at, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?)""",
                    (str(guild_id), str(user_id), proj_val, user_val, now, now),
                )
            await db.commit()
            return True

    async def reset_report_notification_pref(
        self, guild_id: int, user_id: int, pref_type: str
    ) -> bool:
        """Reset a specific preference to default (NULL).

        pref_type: 'project' or 'user'
        """
        col = "notify_project_reports" if pref_type == "project" else "notify_user_reports"
        async with self.get_connection() as db:
            now = now_iso()
            await db.execute(
                f"UPDATE report_notification_prefs SET {col} = NULL, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                (now, str(guild_id), str(user_id)),
            )
            await db.commit()
            return True

    # -------------------- Feedback Outbox (/feedback -> CL VOC pipeline) --------------------
    async def enqueue_feedback(
        self,
        guild_id: int | None,
        user_id: int,
        display_name: str | None,
        product: str,
        feedback_type: str,
        sentiment: str | None,
        title: str,
        body: str,
        body_hash: str,
    ) -> int:
        """Queue a /feedback submission for delivery to the CL VOC ingest API.

        Returns the new feedback_outbox row ID.
        """
        async with self.get_connection() as db:
            now = now_iso()
            cur = await db.execute(
                """INSERT INTO feedback_outbox
                   (guild_id, user_id, display_name, product, feedback_type, sentiment,
                    title, body, body_hash, status, attempts, next_attempt_at, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', 0, ?, ?)""",
                (
                    str(guild_id) if guild_id is not None else None,
                    str(user_id),
                    display_name,
                    product,
                    feedback_type,
                    sentiment,
                    title,
                    body,
                    body_hash,
                    now,
                    now,
                ),
            )
            await db.commit()
            return int(cur.lastrowid)

    async def count_recent_feedback(self, user_id: int, minutes: int) -> int:
        """Count all /feedback submissions (any status) by this user in the last `minutes`."""
        async with self.get_connection() as db:
            cutoff = (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat()
            cur = await db.execute(
                "SELECT COUNT(*) FROM feedback_outbox WHERE user_id = ? AND created_at > ?",
                (str(user_id), cutoff),
            )
            row = await cur.fetchone()
            return int(row[0]) if row else 0

    async def has_recent_feedback_duplicate(self, user_id: int, body_hash: str, hours: int = 24) -> bool:
        """Check if this user submitted the same feedback body in the last `hours`."""
        async with self.get_connection() as db:
            cutoff = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
            cur = await db.execute(
                "SELECT COUNT(*) FROM feedback_outbox WHERE user_id = ? AND body_hash = ? AND created_at > ?",
                (str(user_id), body_hash, cutoff),
            )
            row = await cur.fetchone()
            return bool(row and row[0] > 0)

    async def get_due_feedback(self, limit: int = 10) -> list[dict]:
        """Get pending feedback_outbox rows whose next_attempt_at has arrived."""
        async with self.get_connection() as db:
            now = now_iso()
            async with db.execute(
                """SELECT id, guild_id, user_id, display_name, product, feedback_type, sentiment,
                          title, body, body_hash, status, attempts, next_attempt_at, cl_suggestion_id,
                          created_at, delivered_at
                   FROM feedback_outbox WHERE status = 'pending' AND next_attempt_at <= ?
                   ORDER BY id LIMIT ?""",
                (now, limit),
            ) as cur:
                rows = await cur.fetchall()
                columns = [desc[0] for desc in cur.description]
                return [dict(zip(columns, row)) for row in rows]

    async def mark_feedback_delivered(self, feedback_id: int, cl_suggestion_id: str) -> None:
        """Mark a feedback_outbox row as successfully delivered to CL."""
        async with self.get_connection() as db:
            now = now_iso()
            await db.execute(
                "UPDATE feedback_outbox SET status = 'delivered', cl_suggestion_id = ?, delivered_at = ? WHERE id = ?",
                (cl_suggestion_id, now, feedback_id),
            )
            await db.commit()

    async def mark_feedback_retry(self, feedback_id: int, next_attempt_at: str) -> None:
        """Bump attempts and defer a feedback_outbox row for a later retry."""
        async with self.get_connection() as db:
            await db.execute(
                "UPDATE feedback_outbox SET attempts = attempts + 1, next_attempt_at = ? WHERE id = ?",
                (next_attempt_at, feedback_id),
            )
            await db.commit()

    async def mark_feedback_failed(self, feedback_id: int) -> None:
        """Mark a feedback_outbox row as permanently failed (leaves the delivery queue)."""
        async with self.get_connection() as db:
            await db.execute(
                "UPDATE feedback_outbox SET status = 'failed' WHERE id = ?",
                (feedback_id,),
            )
            await db.commit()

    async def prune_feedback_outbox(self, days: int = 30) -> int:
        """Delete delivered/failed feedback rows older than `days`.

        Pending rows are never touched. The window must stay comfortably above
        the 24h duplicate-guard / rate-count lookbacks, which read all statuses.
        Returns the number of rows deleted.
        """
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat().replace("+00:00", "Z")
        async with self.get_connection() as db:
            cursor = await db.execute(
                "DELETE FROM feedback_outbox WHERE status IN ('delivered', 'failed') AND created_at < ?",
                (cutoff,),
            )
            await db.commit()
            return cursor.rowcount

    # -------------------- Report Drafts (Interview System) --------------------
    async def create_report_draft(
        self,
        guild_id: int,
        user_id: int,
        channel_id: int | None = None,
        thread_id: int | None = None,
        project: str | None = None,
        category: str | None = None,
        *,
        title: str | None = None,
        description: str | None = None,
        fields: dict | None = None,
        contributors: list | None = None,
        from_thread: bool = False,
        messages_count: int | None = None,
        closed: bool = False,
    ) -> int:
        """Create a new report draft for the interview system.

        ``title``, ``description``, ``fields``, ``contributors`` and
        ``from_thread`` are stored by the same insert that creates the draft,
        so a draft made from known content (a seed text, a thread synthesis)
        is never active and empty: no Submit can claim it before its content
        is there, and the privacy marker is never written after the text.

        ``closed`` creates the draft already ``submitted``, with its title and
        description, for a record that never takes part in an interview (the
        audit record of a report filed from chat). Such a draft is never
        active, so nobody can abandon or claim it before it is filled.

        Returns the draft ID. Raises MemberDataDeleted for a turn whose
        member ran /privacy delete after it began: checked and written under
        the member's lock, as session rows are (PR 119 review).
        """
        async with privacy_gate.turn_write_allowed(user_id) as allowed:
            if not allowed:
                raise MemberDataDeleted("member data deleted during this turn")
            return await self._insert_report_draft(
                guild_id, user_id, channel_id, thread_id, project, category,
                title=title, description=description, fields=fields,
                contributors=contributors, from_thread=from_thread,
                messages_count=messages_count, closed=closed,
            )

    async def _insert_report_draft(
        self,
        guild_id: int,
        user_id: int,
        channel_id: int | None,
        thread_id: int | None,
        project: str | None,
        category: str | None,
        *,
        title: str | None,
        description: str | None,
        fields: dict | None,
        contributors: list | None,
        from_thread: bool,
        messages_count: int | None,
        closed: bool,
    ) -> int:
        import json
        async with self.get_connection() as db:
            now = _draft_stamp()
            cur = await db.execute(
                """INSERT INTO report_drafts
                   (guild_id, user_id, channel_id, thread_id, project, category, title, description,
                    fields, attachments,
                    contributors, status, messages_count, created_at, updated_at, from_thread)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    str(guild_id),
                    str(user_id),
                    str(channel_id) if channel_id else None,
                    str(thread_id) if thread_id else None,
                    project,
                    category,
                    title,
                    description,
                    json.dumps(fields or {}),
                    json.dumps([]),  # attachments
                    json.dumps(contributors or []),
                    "submitted" if closed else "active",
                    messages_count if messages_count is not None else (1 if closed else 0),
                    now,
                    now,
                    1 if from_thread else 0,  # 0: not from a thread (NULL means unknown)
                ),
            )
            await db.commit()
            return int(cur.lastrowid)

    async def get_report_draft(self, draft_id: int) -> dict | None:
        """Get a report draft by ID.

        Returns dict with all draft fields, or None if not found.
        """
        import json
        async with self.get_connection() as db:
            cur = await db.execute(
                """SELECT id, guild_id, user_id, channel_id, thread_id, project,
                          category, title, description, fields, attachments,
                          contributors, status, messages_count, last_extraction,
                          missing_fields, created_at, updated_at, from_thread
                   FROM report_drafts WHERE id = ?""",
                (draft_id,),
            )
            row = await cur.fetchone()
            if not row:
                return None
            return {
                "id": int(row[0]),
                "guild_id": int(row[1]),
                "user_id": int(row[2]),
                "channel_id": int(row[3]) if row[3] else None,
                "thread_id": int(row[4]) if row[4] else None,
                "project": row[5],
                "category": row[6],
                "title": row[7],
                "description": row[8],
                "fields": json.loads(row[9]) if row[9] else {},
                "attachments": json.loads(row[10]) if row[10] else [],
                "contributors": json.loads(row[11]) if row[11] else [],
                "status": row[12],
                "messages_count": int(row[13]) if row[13] else 0,
                "last_extraction": json.loads(row[14]) if row[14] else None,
                "missing_fields": json.loads(row[15]) if row[15] else None,
                "created_at": row[16],
                "updated_at": row[17],
                "from_thread": _draft_from_thread(row[18]),
            }

    async def update_report_draft(self, draft_id: int, **kwargs) -> bool:
        """Update a report draft with provided fields.

        Supported fields: project, category, title, description, fields,
                         messages_count, last_extraction, missing_fields, thread_id, from_thread,
                         contributors

        The 'fields' parameter is MERGED with existing fields, not replaced.
        Only an active draft is written; returns False when nothing was saved.
        With ``expected_updated_at`` the write also requires that the draft
        was not written since that stamp was read (#53), in the same
        statement, so a check made on that copy still holds when it lands.
        A falsy 'fields' value (None or {}) is a no-op: it is dropped so it can
        neither raise on the merge nor wipe the stored fields.
        """
        import json
        if not kwargs:
            return False

        increment_messages = bool(kwargs.pop("increment_messages", False))
        expected_updated_at = kwargs.pop("expected_updated_at", _UNSET)

        # Nothing to merge -> drop it entirely (never clears existing fields)
        if "fields" in kwargs and not kwargs["fields"]:
            kwargs.pop("fields")

        if not kwargs and not increment_messages:
            return False

        async with self.get_connection() as db:
            now = _draft_stamp()

            # Handle fields merging specially
            if "fields" in kwargs:
                # Get current fields and merge
                cur = await db.execute(
                    "SELECT fields FROM report_drafts WHERE id = ?",
                    (draft_id,),
                )
                row = await cur.fetchone()
                if row:
                    current_fields = json.loads(row[0]) if row[0] else {}
                    current_fields.update(kwargs["fields"])
                    kwargs["fields"] = current_fields

            # Build update query dynamically
            allowed_fields = {
                "project", "category", "title", "description", "fields",
                "messages_count", "last_extraction", "missing_fields", "thread_id", "from_thread",
                "contributors",
            }
            updates = []
            values = []

            for key, value in kwargs.items():
                if key in allowed_fields:
                    updates.append(f"{key} = ?")
                    # JSON serialize dict/list fields
                    if key in ("fields", "last_extraction", "missing_fields", "contributors"):
                        values.append(json.dumps(value) if value is not None else None)
                    elif key == "thread_id":
                        values.append(str(value) if value else None)
                    else:
                        values.append(value)

            if increment_messages:
                updates.append("messages_count = messages_count + 1")

            if not updates:
                return False

            updates.append("updated_at = ?")
            values.append(now)
            values.append(draft_id)

            # Only an active draft takes a write. Once Submit has claimed the
            # draft (or it was filed or abandoned) a late edit would be saved
            # but never filed, so it is refused and the caller tells the user.
            query = (
                f"UPDATE report_drafts SET {', '.join(updates)} "
                "WHERE id = ? AND status = 'active'"
            )
            if expected_updated_at is not _UNSET:
                query += " AND updated_at IS ?"
                values.append(expected_updated_at)
            cur = await db.execute(query, tuple(values))
            await db.commit()
            return cur.rowcount > 0

    async def bind_draft_thread(self, draft_id: int, thread_id: int) -> bool:
        """Record the Discord thread a draft's interview continues in.

        The thread is where messages are routed, not report content, so it is
        also stored while Submit holds the draft (``submitting``): a submit
        that files nothing hands the draft back, and replies in that thread
        must still reach it. A filed or abandoned draft is left alone. The last
        write wins, as before: when two addressed messages open two threads for
        one draft, the later thread is the one that keeps working. Returns
        True if it was stored.
        """
        async with self.get_connection() as db:
            cur = await db.execute(
                """UPDATE report_drafts SET thread_id = ?, updated_at = ?
                   WHERE id = ? AND status IN ('active', 'submitting')""",
                (str(thread_id), _draft_stamp(), draft_id),
            )
            await db.commit()
            return cur.rowcount > 0

    async def get_active_draft_for_user(
        self, guild_id: int, user_id: int, project: str | None = None,
        *, include_submitting: bool = False,
    ) -> dict | None:
        """Get the active draft for a user, optionally filtered by project.

        Returns the most recently updated active draft. With
        ``include_submitting``, a draft a Submit holds counts too, after any
        active one: a message sent meanwhile belongs to it (#53).
        """
        import json
        # Two placeholders either way; without include_submitting both are 'active'.
        statuses = ("active", "submitting" if include_submitting else "active")
        async with self.get_connection() as db:
            if project:
                cur = await db.execute(
                    """SELECT id, guild_id, user_id, channel_id, thread_id, project,
                              category, title, description, fields, attachments,
                              contributors, status, messages_count, last_extraction,
                              missing_fields, created_at, updated_at, from_thread
                       FROM report_drafts
                       WHERE guild_id = ? AND user_id = ? AND status IN (?, ?) AND project = ?
                       ORDER BY CASE status WHEN 'active' THEN 0 ELSE 1 END, updated_at DESC LIMIT 1""",
                    (str(guild_id), str(user_id), *statuses, project),
                )
            else:
                cur = await db.execute(
                    """SELECT id, guild_id, user_id, channel_id, thread_id, project,
                              category, title, description, fields, attachments,
                              contributors, status, messages_count, last_extraction,
                              missing_fields, created_at, updated_at, from_thread
                       FROM report_drafts
                       WHERE guild_id = ? AND user_id = ? AND status IN (?, ?)
                       ORDER BY CASE status WHEN 'active' THEN 0 ELSE 1 END, updated_at DESC LIMIT 1""",
                    (str(guild_id), str(user_id), *statuses),
                )
            row = await cur.fetchone()
            if not row:
                return None
            return {
                "id": int(row[0]),
                "guild_id": int(row[1]),
                "user_id": int(row[2]),
                "channel_id": int(row[3]) if row[3] else None,
                "thread_id": int(row[4]) if row[4] else None,
                "project": row[5],
                "category": row[6],
                "title": row[7],
                "description": row[8],
                "fields": json.loads(row[9]) if row[9] else {},
                "attachments": json.loads(row[10]) if row[10] else [],
                "contributors": json.loads(row[11]) if row[11] else [],
                "status": row[12],
                "messages_count": int(row[13]) if row[13] else 0,
                "last_extraction": json.loads(row[14]) if row[14] else None,
                "missing_fields": json.loads(row[15]) if row[15] else None,
                "created_at": row[16],
                "updated_at": row[17],
                "from_thread": _draft_from_thread(row[18]),
            }

    async def add_draft_attachment(
        self,
        draft_id: int,
        filename: str,
        url: str,
        discord_url: str,
        ai_description: str | None = None,
    ) -> bool:
        """Add an attachment to an active report draft.

        Returns False when nothing was saved: the draft is gone or is no
        longer active (it is being submitted, was filed, or was abandoned).
        """
        import json
        async with self.get_connection() as db:
            now = _draft_stamp()
            # Get current attachments
            cur = await db.execute(
                "SELECT attachments FROM report_drafts WHERE id = ?",
                (draft_id,),
            )
            row = await cur.fetchone()
            if not row:
                return False

            attachments = json.loads(row[0]) if row[0] else []
            attachments.append({
                "filename": filename,
                "url": url,
                "discord_url": discord_url,
                "ai_description": ai_description,
                "added_at": now,
            })

            cur = await db.execute(
                "UPDATE report_drafts SET attachments = ?, updated_at = ? "
                "WHERE id = ? AND status = 'active'",
                (json.dumps(attachments), now, draft_id),
            )
            await db.commit()
            return cur.rowcount > 0

    async def list_user_drafts(
        self,
        guild_id: int,
        user_id: int,
        status: str | None = None,
        limit: int = 10,
    ) -> list[dict]:
        """List drafts for a user, optionally filtered by status."""
        import json
        async with self.get_connection() as db:
            if status:
                cur = await db.execute(
                    """SELECT id, guild_id, user_id, channel_id, thread_id, project,
                              category, title, description, fields, attachments,
                              contributors, status, messages_count, last_extraction,
                              missing_fields, created_at, updated_at, from_thread
                       FROM report_drafts
                       WHERE guild_id = ? AND user_id = ? AND status = ?
                       ORDER BY updated_at DESC LIMIT ?""",
                    (str(guild_id), str(user_id), status, limit),
                )
            else:
                cur = await db.execute(
                    """SELECT id, guild_id, user_id, channel_id, thread_id, project,
                              category, title, description, fields, attachments,
                              contributors, status, messages_count, last_extraction,
                              missing_fields, created_at, updated_at, from_thread
                       FROM report_drafts
                       WHERE guild_id = ? AND user_id = ?
                       ORDER BY updated_at DESC LIMIT ?""",
                    (str(guild_id), str(user_id), limit),
                )
            rows = await cur.fetchall()
            return [
                {
                    "id": int(r[0]),
                    "guild_id": int(r[1]),
                    "user_id": int(r[2]),
                    "channel_id": int(r[3]) if r[3] else None,
                    "thread_id": int(r[4]) if r[4] else None,
                    "project": r[5],
                    "category": r[6],
                    "title": r[7],
                    "description": r[8],
                    "fields": json.loads(r[9]) if r[9] else {},
                    "attachments": json.loads(r[10]) if r[10] else [],
                    "contributors": json.loads(r[11]) if r[11] else [],
                    "status": r[12],
                    "messages_count": int(r[13]) if r[13] else 0,
                    "last_extraction": json.loads(r[14]) if r[14] else None,
                    "missing_fields": json.loads(r[15]) if r[15] else None,
                    "created_at": r[16],
                    "updated_at": r[17],
                    "from_thread": _draft_from_thread(r[18]),
                }
                for r in rows
            ]

    async def update_draft_status(self, draft_id: int, status: str) -> bool:
        """Update the status of a report draft.

        Valid statuses: active, submitting, abandoned, submitted
        """
        async with self.get_connection() as db:
            now = _draft_stamp()
            cur = await db.execute(
                "UPDATE report_drafts SET status = ?, updated_at = ? WHERE id = ?",
                (status, now, draft_id),
            )
            await db.commit()
            return cur.rowcount > 0

    async def transition_draft_status(
        self, draft_id: int, from_status: str, to_status: str,
    ) -> bool:
        """Move a draft from one status to another, only if it is in ``from_status``.

        Atomic, so of two concurrent callers only one succeeds. Returns True
        when this call made the change.
        """
        async with self.get_connection() as db:
            cur = await db.execute(
                "UPDATE report_drafts SET status = ?, updated_at = ? WHERE id = ? AND status = ?",
                (to_status, _draft_stamp(), draft_id, from_status),
            )
            await db.commit()
            return cur.rowcount > 0

    async def claim_draft_if_unchanged(self, draft_id: int, updated_at: str | None) -> bool:
        """Move an active draft to ``submitting`` only if its ``updated_at``
        is still ``updated_at`` (no edit, attachment or status change since
        it was read). One statement, so nothing can land between the check
        and the claim. Returns True when this call claimed it."""
        async with self.get_connection() as db:
            cur = await db.execute(
                "UPDATE report_drafts SET status = 'submitting', updated_at = ? "
                "WHERE id = ? AND status = 'active' AND updated_at IS ?",
                (_draft_stamp(), draft_id, updated_at),
            )
            await db.commit()
            return cur.rowcount > 0

    async def release_submitting_draft(self, draft_id: int) -> bool:
        """Hand a draft back after a submit that filed nothing.

        In one statement, so no other write can land between the check and
        the update: the draft goes back to ``active``, or to ``abandoned`` if
        its owner already has another active draft in the same guild (two
        active drafts would confuse where their messages go). Returns True if
        it released the draft, False if the draft was not ``submitting``.
        """
        async with self.get_connection() as db:
            cur = await db.execute(
                """UPDATE report_drafts
                   SET status = CASE WHEN EXISTS (
                           SELECT 1 FROM report_drafts o
                           WHERE o.guild_id = report_drafts.guild_id
                             AND o.user_id = report_drafts.user_id
                             AND o.status = 'active' AND o.id != report_drafts.id
                       ) THEN 'abandoned' ELSE 'active' END,
                       updated_at = ?
                   WHERE id = ? AND status = 'submitting'""",
                (_draft_stamp(), draft_id),
            )
            changed = cur.rowcount > 0
            await db.commit()
            # Nothing runs after the commit, so an exception here always means
            # the release did not happen and a retry cannot undo a later claim.
            return changed

    async def delete_report_draft(self, draft_id: int) -> bool:
        """Delete a report draft permanently."""
        async with self.get_connection() as db:
            cur = await db.execute(
                "DELETE FROM report_drafts WHERE id = ?",
                (draft_id,),
            )
            await db.commit()
            return cur.rowcount > 0

    async def create_report_start_event(
        self,
        *,
        draft_id: int,
        guild_id: int,
        user_id: int,
        channel_id: int | None,
        thread_id: int | None,
        project: str | None,
        category: str | None,
        first_message: str,
        relevance: str,
        classification_reason: str | None = None,
    ) -> int | None:
        """Create or replace the searchable first-message log for a report draft.
        Returns the entry's id, or None when nothing was stored.

        Written only while the draft exists: /privacy delete removes an
        unfiled draft and its entry, so an entry a turn writes afterwards
        finds no draft and stores nothing (PR 119 review)."""
        async with self.get_connection() as db:
            now = now_iso()
            cur = await db.execute(
                """
                INSERT INTO report_start_events(
                    draft_id, guild_id, user_id, channel_id, thread_id, project, category,
                    first_message, relevance, classification_reason, created_at, updated_at
                ) SELECT ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
                  WHERE EXISTS (SELECT 1 FROM report_drafts WHERE id = ?)
                ON CONFLICT(draft_id) DO UPDATE SET
                    project=excluded.project,
                    category=excluded.category,
                    first_message=excluded.first_message,
                    relevance=excluded.relevance,
                    classification_reason=excluded.classification_reason,
                    updated_at=excluded.updated_at
                """,
                (
                    int(draft_id),
                    str(guild_id),
                    str(user_id),
                    str(channel_id) if channel_id else None,
                    str(thread_id) if thread_id else None,
                    project,
                    category,
                    first_message,
                    relevance,
                    classification_reason,
                    now,
                    now,
                    int(draft_id),
                ),
            )
            await db.commit()
            if not cur.rowcount:
                # No draft any more: nothing stored, and a stale
                # last-insert id must not be handed back (PR 119 council).
                return None
            async with db.execute(
                "SELECT id FROM report_start_events WHERE draft_id = ?", (int(draft_id),)
            ) as sel:
                row = await sel.fetchone()
            return int(row[0]) if row else None

    async def get_report_start_event_for_draft(self, draft_id: int) -> dict | None:
        """Get the saved report-start event for a draft, if any."""
        async with self.get_connection() as db:
            cur = await db.execute(
                """
                SELECT id, draft_id, guild_id, user_id, channel_id, thread_id, project, category,
                       first_message, relevance, classification_reason, notified_channel_id,
                       notified_message_id, notified_at, created_at, updated_at
                FROM report_start_events
                WHERE draft_id = ?
                """,
                (int(draft_id),),
            )
            row = await cur.fetchone()
            if not row:
                return None
            return {
                "id": int(row[0]),
                "draft_id": int(row[1]),
                "guild_id": int(row[2]),
                "user_id": int(row[3]),
                "channel_id": int(row[4]) if row[4] else None,
                "thread_id": int(row[5]) if row[5] else None,
                "project": row[6],
                "category": row[7],
                "first_message": row[8],
                "relevance": row[9],
                "classification_reason": row[10],
                "notified_channel_id": row[11],
                "notified_message_id": row[12],
                "notified_at": row[13],
                "created_at": row[14],
                "updated_at": row[15],
            }

    async def mark_report_start_event_notified(
        self,
        event_id: int,
        *,
        notified_channel_id: int | None,
        notified_message_id: int | None,
    ) -> bool:
        """Mark a report-start event as relayed to Hermes."""
        async with self.get_connection() as db:
            now = now_iso()
            cur = await db.execute(
                """
                UPDATE report_start_events
                SET notified_channel_id = ?, notified_message_id = ?, notified_at = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    str(notified_channel_id) if notified_channel_id else None,
                    str(notified_message_id) if notified_message_id else None,
                    now,
                    now,
                    int(event_id),
                ),
            )
            await db.commit()
            return cur.rowcount > 0

    async def list_recent_report_start_events(
        self,
        *,
        guild_id: int | None = None,
        relevance: str | None = None,
        limit: int = 50,
    ) -> list[dict]:
        """List recent searchable report-start events for follow-up tooling."""
        conditions = []
        params: list = []
        if guild_id is not None:
            conditions.append("guild_id = ?")
            params.append(str(guild_id))
        if relevance:
            conditions.append("relevance = ?")
            params.append(relevance)
        where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""

        async with self.get_connection() as db:
            cur = await db.execute(
                f"""
                SELECT id, draft_id, guild_id, user_id, channel_id, thread_id, project, category,
                       first_message, relevance, classification_reason, notified_channel_id,
                       notified_message_id, notified_at, created_at, updated_at
                FROM report_start_events
                {where_clause}
                ORDER BY created_at DESC
                LIMIT ?
                """,
                tuple(params + [int(limit)]),
            )
            rows = await cur.fetchall()

        return [
            {
                "id": int(r[0]),
                "draft_id": int(r[1]),
                "guild_id": int(r[2]),
                "user_id": int(r[3]),
                "channel_id": int(r[4]) if r[4] else None,
                "thread_id": int(r[5]) if r[5] else None,
                "project": r[6],
                "category": r[7],
                "first_message": r[8],
                "relevance": r[9],
                "classification_reason": r[10],
                "notified_channel_id": r[11],
                "notified_message_id": r[12],
                "notified_at": r[13],
                "created_at": r[14],
                "updated_at": r[15],
            }
            for r in rows
        ]

    # -------------------- LLM session / stats --------------------
    async def create_llm_session(
        self, user_id: int, scope_id: int, channel_id: int,
        conversation_id: str | None = None, ended_at: str | None = None,
    ) -> int:
        """Store a session row. ``ended_at`` stores an already-ended row in
        the same write (a route-end marker, #100).

        Raises MemberDataDeleted for a turn whose member ran /privacy delete
        after it began: checked and written under the member's lock, so the
        row lands before a delete (which removes it) or not at all (ops
        #182, PR 119 council)."""
        async with privacy_gate.turn_write_allowed(user_id) as allowed:
            if not allowed:
                raise MemberDataDeleted("member data deleted during this turn")
            return await self._insert_llm_session(
                user_id, scope_id, channel_id, conversation_id, ended_at)

    async def _insert_llm_session(
        self, user_id: int, scope_id: int, channel_id: int,
        conversation_id: str | None, ended_at: str | None,
    ) -> int:
        async with self.get_connection() as db:
            now = now_iso()
            cur = await db.execute(
                "INSERT INTO llm_sessions(scope_id, channel_id, user_id, conversation_id, started_at, ended_at) VALUES (?, ?, ?, ?, ?, ?)",
                (str(scope_id), str(channel_id), str(user_id), conversation_id, now, ended_at),
            )
            await db.commit()
            return int(cur.lastrowid)

    async def find_llm_session_id(
        self, scope_id: int, conversation_id: str, user_id: int | None,
    ) -> int | None:
        """The row stored for this conversation instance, if any. A restart
        that saved a session before its insert finished adopts the row the
        insert left, instead of storing a second one (#100). ``user_id``
        None matches any member: a shared thread's route has no user, and
        its row holds whoever spoke first. Scoped to one server (scope_id),
        like every llm_sessions query."""
        sql = "SELECT id FROM llm_sessions WHERE scope_id = ? AND conversation_id = ?"
        params: tuple = (str(scope_id), conversation_id)
        if user_id is not None:
            sql += " AND user_id = ?"
            params += (str(user_id),)
        async with self.get_connection() as db:
            cur = await db.execute(sql + " ORDER BY id LIMIT 1", params)
            row = await cur.fetchone()
            return int(row[0]) if row else None

    async def llm_session_has_ended(self, scope_id: int, session_id: int) -> bool:
        """Whether this server's session row has an end recorded."""
        async with self.get_connection() as db:
            cur = await db.execute(
                "SELECT ended_at FROM llm_sessions WHERE id = ? AND scope_id = ?",
                (session_id, str(scope_id)),
            )
            row = await cur.fetchone()
            return bool(row and row[0])

    async def route_reset_after(self, scope_id: int, route_id: str, after: str) -> bool:
        """Whether ``/llm reset`` on this route stored its reset marker with
        an end later than ``after`` (ISO-8601, UTC). A reset records one even
        when it ends a stored row, so a restart can tell it from a /hush,
        which ends the row only (#100, PR 111 final review). Scoped to one
        server (scope_id)."""
        lo, hi = f"{route_id}#reset-", f"{route_id}#reset."  # '.' sorts after '-'
        async with self.get_connection() as db:
            cur = await db.execute(
                "SELECT 1 FROM llm_sessions WHERE scope_id = ? "
                "AND conversation_id >= ? AND conversation_id < ? AND ended_at > ? LIMIT 1",
                (str(scope_id), lo, hi, after),
            )
            return await cur.fetchone() is not None

    async def llm_session_speakers(self, scope_id: int, session_id: int) -> set[int]:
        """The members whose messages are stored for this session (ops
        #182: rebuilds a shared session's speakers from a snapshot saved
        before they were tracked). Scoped to one server (scope_id)."""
        async with self.get_connection() as db:
            cur = await db.execute(
                "SELECT DISTINCT user_id FROM llm_messages"
                " WHERE scope_id = ? AND session_id = ? AND role = 'user'",
                (str(scope_id), int(session_id)),
            )
            rows = await cur.fetchall()
        out: set[int] = set()
        for (uid,) in rows:
            try:
                if int(uid):
                    out.add(int(uid))
            except (TypeError, ValueError):
                continue
        return out

    async def end_llm_session(self, session_id: int, ended_at: str | None = None):
        """Record a session's end. ``ended_at`` (ISO-8601, UTC) defaults to
        now; a restart passes the session's last activity instead (#93)."""
        async with self.get_connection() as db:
            now = ended_at or now_iso()
            # Keep the latest end: a hushed session is resumed under the same
            # id, and its later reset or expiry must move the end forward
            # (ops #172 recall boundary).
            await db.execute(
                "UPDATE llm_sessions SET ended_at = ? "
                "WHERE id = ? AND (ended_at IS NULL OR ended_at < ?)",
                (now, session_id, now),
            )
            await db.commit()

    async def last_route_activity_before(
        self, scope_id: int, route_id: str, exclude_conversation_id: str,
        instance_not_after: str | None = None,
    ) -> str | None:
        """When the latest earlier conversation on a route last saw activity
        (ops #172): the newest of its stored messages and its recorded end.

        Conversation ids are ``route_id#instance`` (or the bare route id,
        as multi-personality turns store); a range on that prefix uses
        idx_llm_sessions_conv / idx_llm_messages_conv. Scoped to one
        server (scope_id). Returns an ISO-8601 string, or None.

        ``instance_not_after`` (ISO-8601 UTC, the end this process recorded
        for the route) ignores later activity of ``route_id#instance`` rows:
        a turn still running when a reset retired its session stores its
        messages under the old instance, and they must not move the next
        session's boundary (#100 item 5). Bare-route rows still count.
        Stored ends are not capped: an end is written with the time it
        happened, so a reset stored later than this process's end (one
        made while the bot shut down) still wins (PR 111 council). The
        cap applies to the open-row start below, which the PR 102
        council added so an insert landing after a reset moves the boundary:
        with the reset time known, that start counts only up to the reset.
        """
        lo, hi = f"{route_id}#", f"{route_id}$"  # '$' sorts right after '#'

        def scope(col: str, capped: bool = True) -> str:
            limit = f" AND {col} <= ?" if instance_not_after and capped else ""
            return (
                "WHERE scope_id = ? AND (conversation_id = ? OR "
                f"(conversation_id >= ? AND conversation_id < ?{limit})) "
                "AND conversation_id != ?"
            )

        params: tuple = (str(scope_id), route_id, lo, hi) + (
            (instance_not_after,) if instance_not_after else ()
        ) + (exclude_conversation_id,)
        uncapped: tuple = (str(scope_id), route_id, lo, hi, exclude_conversation_id)
        async with self.get_connection() as db:
            cur = await db.execute(
                "SELECT MAX(created_at) FROM llm_messages " + scope("created_at"),
                params,
            )
            row = await cur.fetchone()
            last_msg = row[0] if row else None
            cur = await db.execute(
                "SELECT MAX(ended_at) FROM llm_sessions " + scope("ended_at", capped=False),
                uncapped,
            )
            row = await cur.fetchone()
            last_end = row[0] if row else None
            # A session's start also proves the route was active: after a
            # crash an earlier row can have no end and no messages (#93).
            # Not an end marker's: it was written when the end was stored
            # (a restart, for a session that expired while down), which is
            # not activity; its ended_at is the boundary. Only rows with no
            # end count: an ended row's ended_at is its boundary, and a row
            # whose insert waited on a connection past a reset can carry a
            # start later than that end (council review, PR 102).
            cur = await db.execute(
                "SELECT MAX(started_at) FROM llm_sessions " + scope("started_at")
                + " AND ended_at IS NULL AND " + _NOT_ROUTE_END_MARKER,
                params,
            )
            row = await cur.fetchone()
            last_start = row[0] if row else None
        found = [v for v in (last_msg, last_end, last_start) if v]
        return max(found) if found else None

    async def incr_llm_user_chat(self, session_id: int):
        async with self.get_connection() as db:
            await db.execute(
                "UPDATE llm_sessions SET user_chats = user_chats + 1 WHERE id = ?",
                (session_id,),
            )
            await db.commit()

    async def incr_llm_bot_reply(self, session_id: int):
        async with self.get_connection() as db:
            await db.execute(
                "UPDATE llm_sessions SET bot_replies = bot_replies + 1 WHERE id = ?",
                (session_id,),
            )
            await db.commit()

    async def get_llm_user_totals(self, user_id: int) -> tuple[int, int]:
        async with self.get_connection() as db:
            async with db.execute(
                "SELECT COALESCE(SUM(user_chats),0), COALESCE(SUM(bot_replies),0) FROM llm_sessions WHERE user_id = ?",
                (str(user_id),),
            ) as cur:
                row = await cur.fetchone()
                if not row:
                    return 0, 0
                return int(row[0] or 0), int(row[1] or 0)

    async def get_llm_user_recent_sessions(self, user_id: int, limit: int = 5) -> list[tuple[int, int, int, str, str | None, int, int]]:
        async with self.get_connection() as db:
            async with db.execute(
                """
                SELECT id, scope_id, channel_id, started_at, ended_at, user_chats, bot_replies
                FROM llm_sessions
                WHERE user_id = ? AND """ + _NOT_ROUTE_END_MARKER + """
                ORDER BY id DESC
                LIMIT ?
                """,
                (str(user_id), int(limit)),
            ) as cur:
                rows = await cur.fetchall()
                out: list[tuple[int, int, int, str, str | None, int, int]] = []
                for r in rows:
                    out.append((int(r[0]), int(r[1]), int(r[2]), str(r[3]), r[4], int(r[5]), int(r[6])))
                return out

    async def get_llm_all_user_totals(self, limit: int = 50) -> list[tuple[int, int, int]]:
        async with self.get_connection() as db:
            async with db.execute(
                """
                SELECT user_id, COALESCE(SUM(user_chats),0) AS chats, COALESCE(SUM(bot_replies),0) AS replies
                FROM llm_sessions
                WHERE """ + _NOT_ROUTE_END_MARKER + """
                GROUP BY user_id
                ORDER BY chats DESC
                LIMIT ?
                """,
                (int(limit),),
            ) as cur:
                rows = await cur.fetchall()
                return [(int(r[0]), int(r[1]), int(r[2])) for r in rows]

    async def get_llm_global_totals(self) -> tuple[int, int]:
        async with self.get_connection() as db:
            async with db.execute(
                "SELECT COALESCE(SUM(user_chats),0), COALESCE(SUM(bot_replies),0) FROM llm_sessions"
            ) as cur:
                row = await cur.fetchone()
                if not row:
                    return 0, 0
                return int(row[0] or 0), int(row[1] or 0)

    async def log_llm_message(
        self,
        session_id: int | None,
        user_id: int,
        scope_id: int,
        channel_id: int,
        role: str,
        content: str,
        message_id: int | None = None,  # Discord message ID for tracing
        is_report_context: bool = False,  # Flag for report context isolation
        conversation_id: str | None = None, # Track which conversation track this belongs to
        restricted_repos: Any = None,  # Marks of restricted repositories read (#42)
    ) -> int | None:
        """Store one message. None, and nothing stored, for a chat turn
        whose member ran /privacy delete after it began (ops #182)."""
        async with privacy_gate.turn_write_allowed(user_id) as allowed:
            if not allowed:
                return None
            return await self._log_llm_message(
                session_id, user_id, scope_id, channel_id, role, content,
                message_id=message_id, is_report_context=is_report_context,
                conversation_id=conversation_id, restricted_repos=restricted_repos,
            )

    async def delete_llm_message(self, msg_id: int) -> None:
        """Remove one stored message by id (a reply written from a
        conversation a /privacy delete reset while it was stored, PR 119
        council)."""
        async with self.get_connection() as db:
            await db.execute("DELETE FROM llm_messages WHERE id = ?", (int(msg_id),))
            await db.commit()
            # Then its search vector. The message is gone whatever happens
            # here; a vector left by a failure goes with the next purge's
            # orphan sweep (ops #182).
            try:
                if await _embeddings_table_exists(db):
                    await db.execute(
                        "DELETE FROM message_embeddings WHERE message_id = ?", (int(msg_id),)
                    )
                    await db.commit()
            except Exception:
                log.warning("Could not remove the search vector of message %s", msg_id,
                            exc_info=True)

    async def _log_llm_message(
        self,
        session_id: int | None,
        user_id: int,
        scope_id: int,
        channel_id: int,
        role: str,
        content: str,
        message_id: int | None = None,
        is_report_context: bool = False,
        conversation_id: str | None = None,
        restricted_repos: Any = None,
    ) -> int:
        from app.repo_access import encode_restricted_marks
        async with self.get_connection() as db:
            now = now_iso()
            cur = await db.execute(
                """
                INSERT INTO llm_messages(session_id, scope_id, channel_id, user_id, role, content, created_at, is_report_context, conversation_id, restricted_repos)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    int(session_id) if session_id is not None else None,
                    str(scope_id),
                    str(channel_id),
                    str(user_id),
                    role,
                    content,
                    now,
                    1 if is_report_context else 0,
                    conversation_id,
                    encode_restricted_marks(restricted_repos),
                ),
            )
            await db.commit()
            msg_id = int(cur.lastrowid)

            # Queue for semantic indexing if embedding service is available
            if (self._embedding_service is not None
                    and not is_report_context
                    and content and len(content.strip()) >= 10):
                self._embedding_service.queue_message(
                    msg_id, scope_id, channel_id, content, now
                )

            return msg_id

    async def max_llm_message_id(self) -> int:
        """The highest ``llm_messages`` row id, or 0 with none. A restart
        snapshot records it so a row stored after the snapshot can be told
        apart (``llm_messages_after``). Read across every server: it is a
        single number and returns no row content."""
        async with self.get_connection() as db:
            async with db.execute("SELECT COALESCE(MAX(id), 0) FROM llm_messages") as cur:
                row = await cur.fetchone()
        return int(row[0] or 0) if row else 0

    async def llm_messages_after(
        self, *, scope_id: int, conversation_id: str, after_id: int,
    ) -> bool:
        """Whether the conversation has a row with an id above ``after_id``
        (stored after a restart snapshot recorded ``max_llm_message_id``)."""
        async with self.get_connection() as db:
            async with db.execute(
                "SELECT 1 FROM llm_messages WHERE scope_id = ? "
                "AND conversation_id = ? AND id > ? LIMIT 1",
                (str(scope_id), conversation_id, int(after_id)),
            ) as cur:
                return await cur.fetchone() is not None

    async def get_llm_messages_for_channel(
        self, scope_id: int, channel_id: int, limit: int = 20, before_timestamp: str | None = None,
        exclude_report_context: bool = True, conversation_id: str | None = None,
        exclude_id: int | None = None, route_id: str | None = None,
        marks_into: set | None = None,
    ) -> list[tuple[str, str, str]]:
        """Fetch recent messages for a specific channel (for 'remember' context).

        Args:
            scope_id: Guild ID or 0 for DMs
            channel_id: Channel ID
            limit: Max messages to fetch
            before_timestamp: Optional ISO timestamp to fetch messages before
            exclude_report_context: If True (default), exclude messages flagged as report context
            conversation_id: Optional conversation ID to filter by
            exclude_id: Optional llm_messages row id to leave out (the current
                message, which the caller already appends itself)
            route_id: Optional conversation route (``ConversationKey.to_db_string()``):
                only rows of that route, from any of its sessions
                (``<route>`` or ``<route>#<instance>``). A channel lane's route
                names its user, so one user never reads another's lane (#55).
                Rows with no conversation ID are left out.
            marks_into: Optional set that receives the restricted-repository
                marks of the rows returned (#42), so a reply built from them
                is marked too.

        Returns:
            List of (created_at, role, content) tuples, ordered by created_at DESC
        """
        async with self.get_connection() as db:
            # Build WHERE clause based on parameters
            report_filter = " AND (is_report_context IS NULL OR is_report_context = 0)" if exclude_report_context else ""
            conv_filter = " AND conversation_id = ?" if conversation_id else ""
            id_filter = " AND id != ?" if exclude_id is not None else ""
            route_filter = (
                " AND (conversation_id = ? OR substr(conversation_id, 1, ?) = ?)"
                if route_id else ""
            )

            params = [str(scope_id), str(channel_id)]
            if conversation_id:
                params.append(conversation_id)
            if route_id:
                params.extend([route_id, len(route_id) + 1, f"{route_id}#"])
            if exclude_id is not None:
                params.append(int(exclude_id))
            if before_timestamp:
                params.append(before_timestamp)
            params.append(limit)

            sql = f"""
                SELECT created_at, role, content, restricted_repos
                FROM llm_messages
                WHERE scope_id = ? AND channel_id = ?{report_filter}{conv_filter}{route_filter}{id_filter}
                { "AND created_at < ?" if before_timestamp else "" }
                ORDER BY created_at DESC
                LIMIT ?
            """
            
            async with db.execute(sql, tuple(params)) as cur:
                rows = await cur.fetchall()
            from app.repo_access import decode_restricted_marks, note_restricted_marks
            if marks_into is not None:
                for r in rows:
                    marks_into.update(decode_restricted_marks(r[3]) or ())
            note_restricted_marks(r[3] for r in rows)
            return [(r[0], r[1], r[2]) for r in rows]

    async def get_llm_messages_for_user(self, user_id: int, limit: int = 50) -> list[tuple[str, str, int, int, str]]:
        async with self.get_connection() as db:
            async with db.execute(
                """
                SELECT created_at, role, CAST(scope_id AS INTEGER), CAST(channel_id AS INTEGER), COALESCE(content, '')
                FROM llm_messages
                WHERE user_id = ?
                ORDER BY id DESC
                LIMIT ?
                """,
                (str(user_id), int(limit)),
            ) as cur:
                rows = await cur.fetchall()
                out: list[tuple[str, str, int, int, str]] = []
                for r in rows:
                    out.append((str(r[0]), str(r[1]), int(r[2]), int(r[3]), str(r[4])))
                return out

    async def get_llm_messages_for_user_range(
        self, user_id: int, start_iso: str | None, end_iso: str | None, limit: int,
        scope_id: int | None = None, with_marks: bool = False,
    ) -> list[tuple]:
        """A user's llm_messages rows, newest first, as (created_at, role,
        scope_id, channel_id, content), plus the stored restricted-repository
        marks text (or None) as a sixth item when ``with_marks`` (#42)."""
        async with self.get_connection() as db:
            # Use static queries with CASE statements to avoid dynamic SQL construction
            # This is safer and prevents any potential SQL injection risks
            query = """
                SELECT created_at, role, CAST(scope_id AS INTEGER), CAST(channel_id AS INTEGER), COALESCE(content, ''),
                       restricted_repos
                FROM llm_messages
                WHERE user_id = ?
                  AND (? IS NULL OR created_at >= ?)
                  AND (? IS NULL OR created_at <= ?)
                  AND (? IS NULL OR CAST(scope_id AS INTEGER) = ?)
                ORDER BY id DESC
                LIMIT ?
            """
            params = [
                str(user_id),
                start_iso, start_iso,  # Pass start_iso twice for NULL check
                end_iso, end_iso,      # Pass end_iso twice for NULL check
                scope_id, scope_id,    # Pass scope_id twice for NULL check
                int(limit)
            ]
            async with db.execute(query, params) as cur:
                rows = await cur.fetchall()
                if with_marks:
                    return [(str(r[0]), str(r[1]), int(r[2]), int(r[3]), str(r[4]), r[5]) for r in rows]
                return [(str(r[0]), str(r[1]), int(r[2]), int(r[3]), str(r[4])) for r in rows]

    async def get_chat_export_data(
        self,
        scope_id: int,
        channel_id: int,
        limit: int = 500,
        with_marks: bool = False,
    ) -> list[tuple]:
        """Get chat export data for a channel including all users.

        Args:
            scope_id: Guild ID or 0 for DMs
            channel_id: Channel ID
            limit: Maximum messages to retrieve

        Returns:
            List of (created_at, role, user_id, content) tuples ordered by
            created_at ASC, plus the stored restricted-repository marks text
            (or None) as a fifth item when ``with_marks`` (#42)
        """
        async with self.get_connection() as db:
            async with db.execute(
                """
                SELECT created_at, role, CAST(user_id AS INTEGER), COALESCE(content, ''),
                       restricted_repos
                FROM llm_messages
                WHERE scope_id = ? AND channel_id = ?
                ORDER BY created_at ASC
                LIMIT ?
                """,
                (str(scope_id), str(channel_id), int(limit)),
            ) as cur:
                rows = await cur.fetchall()
                if with_marks:
                    return [(str(r[0]), str(r[1]), int(r[2]), str(r[3]), r[4]) for r in rows]
                return [(str(r[0]), str(r[1]), int(r[2]), str(r[3])) for r in rows]

    def _prepare_fts_query(self, query: str) -> tuple[str, str]:
        """Prepare FTS5 query with proper escaping and alternatives.

        Returns:
            Tuple of (primary_query, fallback_or_query) where fallback uses OR between terms.
        """
        import re

        # Clean and normalize the query
        query = query.strip()
        if not query:
            return "", ""

        # FTS5 special characters that need handling: " * - + ( ) : ^
        # We'll escape double quotes and use them for phrase matching

        # Primary query: double-quote the entire phrase for exact matching
        # Escape any existing double quotes
        escaped = query.replace('"', '""')
        primary = f'"{escaped}"'

        # Fallback: OR between individual words (for when phrase matching fails)
        # Extract words, escape special chars, join with OR
        words = re.findall(r'\b\w+\b', query.lower())
        if len(words) > 1:
            # Create OR query: "word1" OR "word2" OR "word3"
            or_terms = [f'"{w}"' for w in words if len(w) >= 2]
            fallback = " OR ".join(or_terms) if or_terms else primary
        else:
            # Single word - use prefix match
            fallback = f'"{words[0]}"*' if words else primary

        return primary, fallback

    async def search_messages_fts(
        self,
        user_id: int,
        query: str,
        scope_id: int | None = None,
        channel_id: int | None = None,
        limit: int = 20,
        since_date: str | None = None,
        before_date: str | None = None,
        conversation_id: str | None = None,
        allow_cross_scope: bool = False,
        channel_ids: list[int] | None = None,
    ) -> list[tuple[int, str, str, str, float]]:
        """Search messages using FTS5 with BM25 ranking.

        Uses a multi-strategy approach:
        1. First tries exact phrase matching (optionally filtered by channel)
        2. Falls back to OR-based keyword matching if no results
        3. If channel_id provided but no results, widens to scope-level search

        Args:
            user_id: User ID to search messages for (None only for explicitly
                authorized administrative searches; never for ordinary users)
            query: Search query (supports FTS5 syntax)
            scope_id: Optional guild ID filter (None for all)
            channel_id: Optional channel ID filter for channel-first search
            limit: Maximum results
            since_date: Optional ISO date lower bound (YYYY-MM-DD)
            before_date: Optional ISO date upper bound (YYYY-MM-DD)
            conversation_id: Optional conversation track filter.
            allow_cross_scope: When False (default), never widen past the
                provided channel/scope. Widening also requires a concrete
                user_id so cross-scope results stay limited to that user.
            channel_ids: Optional allowlist of channel IDs; results outside
                these channels are excluded. An empty list matches nothing.

        Returns:
            List of (id, created_at, role, content, bm25_score) tuples
        """
        if not query or not query.strip():
            return []

        import logging
        log = logging.getLogger("storage.fts")

        # Prepare both exact and fallback queries
        primary_query, fallback_query = self._prepare_fts_query(query)

        async with self.get_connection() as db:
            # Phase 1: If channel_id provided, try channel-first search
            if channel_id is not None:
                log.debug(f"FTS: trying channel-first search (channel={channel_id})")
                results = await self._execute_fts_search(
                    db, primary_query, user_id, scope_id, channel_id, limit,
                    since_date=since_date, before_date=before_date,
                    conversation_id=conversation_id, channel_ids=channel_ids,
                )
                if not results and fallback_query != primary_query:
                    results = await self._execute_fts_search(
                        db, fallback_query, user_id, scope_id, channel_id, limit,
                        since_date=since_date, before_date=before_date,
                        conversation_id=conversation_id, channel_ids=channel_ids,
                    )
                if results:
                    log.debug(f"FTS: found {len(results)} results in current channel")
                    return results
                if not allow_cross_scope:
                    log.debug("FTS: channel-first search restricted to current scope")
                    return []
                log.debug("FTS: no results in current channel, widening to scope")

            # Phase 2: Search at scope level (guild-wide)
            results = await self._execute_fts_search(
                db, primary_query, user_id, scope_id, None, limit,
                since_date=since_date, before_date=before_date,
                conversation_id=conversation_id, channel_ids=channel_ids,
            )

            # If no results and we have a different fallback query, try it
            if not results and fallback_query != primary_query:
                log.debug(f"FTS primary query returned 0, trying fallback OR query")
                results = await self._execute_fts_search(
                    db, fallback_query, user_id, scope_id, None, limit,
                    since_date=since_date, before_date=before_date,
                    conversation_id=conversation_id, channel_ids=channel_ids,
                )

            if not allow_cross_scope or user_id is None:
                return results

            # Phase 3: If still no results, try searching without scope restriction
            # (user may have talked about this topic in another channel).
            # Only reachable with explicit opt-in and a concrete user_id, so
            # results never cross user boundaries.
            if not results and scope_id is not None:
                log.debug(f"FTS scoped search returned 0, trying cross-channel search")
                results = await self._execute_fts_search(
                    db, primary_query, user_id, None, None, limit,
                    since_date=since_date, before_date=before_date,
                    conversation_id=None, channel_ids=channel_ids,
                )
                if not results and fallback_query != primary_query:
                    results = await self._execute_fts_search(
                        db, fallback_query, user_id, None, None, limit,
                        since_date=since_date, before_date=before_date,
                        conversation_id=None, channel_ids=channel_ids,
                    )

            return results

    async def _execute_fts_search(
        self,
        db,
        fts_query: str,
        user_id: int,
        scope_id: int | None,
        channel_id: int | None,
        limit: int,
        since_date: str | None = None,
        before_date: str | None = None,
        conversation_id: str | None = None,
        channel_ids: list[int] | None = None,
    ) -> list[tuple[int, str, str, str, float]]:
        """Execute a single FTS search query.

        Args:
            db: Database connection
            fts_query: FTS5 query string
            user_id: User ID to filter by
            scope_id: Optional guild ID filter
            channel_id: Optional channel ID filter (for channel-first search)
            limit: Maximum results
            since_date: Optional ISO date lower bound (YYYY-MM-DD)
            before_date: Optional ISO date upper bound (YYYY-MM-DD)
            conversation_id: Optional conversation track filter
            channel_ids: Optional channel allowlist; empty list matches nothing
        """
        if channel_ids is not None and not channel_ids:
            return []

        # Build query based on filter specificity
        # Note: Exclude report context messages to prevent report conversations from polluting search results
        report_filter = "AND (m.is_report_context IS NULL OR m.is_report_context = 0)"

        channel_list_filter = ""
        channel_list_params: list[str] = []
        if channel_ids is not None:
            placeholders = ",".join("?" for _ in channel_ids)
            channel_list_filter = f" AND m.channel_id IN ({placeholders})"
            channel_list_params = [str(c) for c in channel_ids]

        # Build date filters
        date_filter = ""
        date_params = []
        if since_date:
            date_filter += " AND m.created_at >= ?"
            date_params.append(since_date)
        if before_date:
            date_filter += " AND m.created_at < ?"
            date_params.append(before_date)

        conversation_filter = ""
        conversation_params = []
        if conversation_id is not None:
            conversation_filter = " AND m.conversation_id = ?"
            conversation_params.append(conversation_id)

        # Use recency-weighted scoring: combine BM25 with recency bonus
        # julianday('now') - julianday(created_at) gives days ago; invert for recency
        score_expr = "bm25(llm_messages_fts) - (1.0 / (1.0 + julianday('now') - julianday(m.created_at)))"

        if channel_id is not None and scope_id is not None:
            # Most specific: search within a specific channel
            user_filter = "AND m.user_id = ? " if user_id is not None else ""
            sql = f"""
                SELECT m.id, m.created_at, m.role, m.content, {score_expr} as score, m.restricted_repos
                FROM llm_messages_fts fts
                JOIN llm_messages m ON fts.rowid = m.id
                WHERE llm_messages_fts MATCH ? {user_filter}AND m.scope_id = ? AND m.channel_id = ?
                {channel_list_filter}{conversation_filter}{report_filter}{date_filter}
                ORDER BY score
                LIMIT ?
            """
            params = [fts_query]
            if user_id is not None:
                params.append(str(user_id))
            params.extend([str(scope_id), str(channel_id)])
            params.extend(channel_list_params)
            params.extend(conversation_params)
            params.extend(date_params)
            params.append(limit)
        elif scope_id is not None:
            # Guild-wide search
            user_filter = "AND m.user_id = ? " if user_id is not None else ""
            sql = f"""
                SELECT m.id, m.created_at, m.role, m.content, {score_expr} as score, m.restricted_repos
                FROM llm_messages_fts fts
                JOIN llm_messages m ON fts.rowid = m.id
                WHERE llm_messages_fts MATCH ? {user_filter}AND m.scope_id = ?
                {channel_list_filter}{conversation_filter}{report_filter}{date_filter}
                ORDER BY score
                LIMIT ?
            """
            params = [fts_query]
            if user_id is not None:
                params.append(str(user_id))
            params.append(str(scope_id))
            params.extend(channel_list_params)
            params.extend(conversation_params)
            params.extend(date_params)
            params.append(limit)
        else:
            # Cross-guild search (all user messages)
            user_filter = "AND m.user_id = ? " if user_id is not None else ""
            sql = f"""
                SELECT m.id, m.created_at, m.role, m.content, {score_expr} as score, m.restricted_repos
                FROM llm_messages_fts fts
                JOIN llm_messages m ON fts.rowid = m.id
                WHERE llm_messages_fts MATCH ? {user_filter}
                {channel_list_filter}{conversation_filter}{report_filter}{date_filter}
                ORDER BY score
                LIMIT ?
            """
            params = [fts_query]
            if user_id is not None:
                params.append(str(user_id))
            params.extend(channel_list_params)
            params.extend(conversation_params)
            params.extend(date_params)
            params.append(limit)

        try:
            async with db.execute(sql, tuple(params)) as cur:
                rows = await cur.fetchall()
            # Recalled text keeps its restricted-repository marks (#42).
            from app.repo_access import note_restricted_marks
            note_restricted_marks(r[5] for r in rows)
            return [(int(r[0]), str(r[1]), str(r[2]), str(r[3]) if r[3] else "", float(r[4])) for r in rows]
        except Exception as e:
            # FTS5 query syntax error or no FTS index
            import logging
            logging.getLogger("storage.fts").debug(f"FTS query error for '{fts_query[:30]}...': {e}")
            return []

    async def search_memories_fts(
        self,
        user_id: int,
        query: str,
        limit: int = 10
    ) -> list[tuple[int, str, float]]:
        """Search memories using FTS5 with BM25 ranking.

        Args:
            user_id: User ID to search memories for
            query: Search query (supports FTS5 syntax)
            limit: Maximum results

        Returns:
            List of (id, content, bm25_score) tuples
        """
        if not query or not query.strip():
            return []

        safe_query = query.strip()

        async with self.get_connection() as db:
            sql = """
                SELECT m.id, m.content, bm25(memories_fts) as score
                FROM memories_fts fts
                JOIN memories m ON fts.rowid = m.id
                WHERE memories_fts MATCH ? AND m.user_id = ?
                ORDER BY score
                LIMIT ?
            """
            try:
                async with db.execute(sql, (safe_query, str(user_id), limit)) as cur:
                    rows = await cur.fetchall()
                    return [(int(r[0]), str(r[1]), float(r[2])) for r in rows]
            except Exception:
                # FTS5 query syntax error or no FTS index - return empty
                return []

    async def migrate_to_fts(self) -> tuple[int, int]:
        """Populate FTS tables from existing data.

        Should be called once after upgrading to FTS-enabled schema.
        Safe to call multiple times (idempotent).

        Returns:
            Tuple of (messages_migrated, memories_migrated)
        """
        messages_count = 0
        memories_count = 0

        async with self.get_connection() as db:
            # Check if FTS tables exist
            async with db.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='llm_messages_fts'"
            ) as cur:
                if not await cur.fetchone():
                    return (0, 0)

            # Populate llm_messages_fts from llm_messages
            # Use INSERT OR IGNORE to be idempotent
            try:
                await db.execute("""
                    INSERT INTO llm_messages_fts(rowid, content)
                    SELECT id, content FROM llm_messages
                    WHERE id NOT IN (SELECT rowid FROM llm_messages_fts)
                    AND content IS NOT NULL
                """)
                messages_count = db.total_changes
            except Exception:
                pass  # FTS already populated or other issue

            # Populate memories_fts from memories
            try:
                await db.execute("""
                    INSERT INTO memories_fts(rowid, content)
                    SELECT id, content FROM memories
                    WHERE id NOT IN (SELECT rowid FROM memories_fts)
                    AND content IS NOT NULL
                """)
                memories_count = db.total_changes - messages_count
            except Exception:
                pass

            await db.commit()

        return (messages_count, memories_count)

    async def log_bot_interaction(
        self,
        user_id: int,
        scope_id: int | None,
        channel_id: int | None,
        command: str,
        options_json: str | None,
        success: int | None = None,
        error: str | None = None,
    ) -> int | None:
        """None, and nothing stored, for a chat turn whose member ran
        /privacy delete after it began (ops #182)."""
        async with privacy_gate.turn_write_allowed(user_id) as allowed:
            if not allowed:
                return None
            return await self._log_bot_interaction(
                user_id, scope_id, channel_id, command, options_json,
                success=success, error=error,
            )

    async def _log_bot_interaction(
        self,
        user_id: int,
        scope_id: int | None,
        channel_id: int | None,
        command: str,
        options_json: str | None,
        success: int | None = None,
        error: str | None = None,
    ) -> int:
        async with self.get_connection() as db:
            from datetime import datetime
            now = now_iso()
            cur = await db.execute(
                """
                INSERT INTO bot_interactions(created_at, user_id, scope_id, channel_id, command, options_json, success, error)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    now,
                    str(user_id),
                    str(scope_id or 0),
                    str(channel_id or 0),
                    command,
                    options_json or None,
                    success,
                    error,
                ),
            )
            await db.commit()
            return int(cur.lastrowid)

    async def get_bot_interactions_for_user(self, user_id: int, limit: int = 50) -> list[tuple[str, str, str, int, int, str | None]]:
        async with self.get_connection() as db:
            async with db.execute(
                """
                SELECT created_at, command, options_json, CAST(scope_id AS INTEGER), CAST(channel_id AS INTEGER), error
                FROM bot_interactions
                WHERE user_id = ?
                ORDER BY id DESC
                LIMIT ?
                """,
                (str(user_id), int(limit)),
            ) as cur:
                rows = await cur.fetchall()
                return [
                    (str(r[0]), str(r[1]), str(r[2]) if r[2] is not None else None, int(r[3]), int(r[4]), r[5])
                    for r in rows
                ]

    async def set_location(self, user_id: int, guild_id: int, location: str) -> bool:
        """Gated: a turn whose member ran /privacy delete meanwhile stores
        nothing and returns False (PR 119 council)."""
        async with privacy_gate.turn_write_allowed(user_id) as allowed:
            if not allowed:
                return False
            await self._set_location(user_id, guild_id, location)
            return True

    async def _set_location(self, user_id: int, guild_id: int, location: str):
        async with self.get_connection() as db:
            await db.execute(
                "INSERT INTO profiles(user_id, guild_id, location, updated_at) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(user_id, guild_id) DO UPDATE SET location=excluded.location, updated_at=excluded.updated_at",
                (str(user_id), str(guild_id), location, now_iso())
            )
            await db.commit()

    async def get_location(self, user_id: int, guild_id: int) -> Optional[str]:
        async with self.get_connection() as db:
            async with db.execute(
                "SELECT location FROM profiles WHERE user_id = ? AND guild_id = ?",
                (str(user_id), str(guild_id))
            ) as cur:
                row = await cur.fetchone()
                return row[0] if row else None

    async def bind_board(self, channel_id: int):
        async with self.get_connection() as db:
            await db.execute(
                "INSERT INTO boards(channel_id, bound_at) VALUES (?, ?) "
                "ON CONFLICT(channel_id) DO NOTHING",
                (str(channel_id), now_iso())
            )
            await db.commit()

    async def list_boards(self) -> list[int]:
        async with self.get_connection() as db:
            async with db.execute("SELECT channel_id FROM boards") as cur:
                return [int(r[0]) for r in await cur.fetchall()]

    async def unbind_board(self, channel_id: int):
        """Remove channel from boards table."""
        async with self.get_connection() as db:
            await db.execute(
                "DELETE FROM boards WHERE channel_id = ?",
                (str(channel_id),)
            )
            await db.commit()

    # Private channel ownership
    async def record_private_channel(self, owner_id: int, channel_id: int):
        async with self.get_connection() as db:
            await db.execute(
                "INSERT INTO private_channels(channel_id, owner_id, created_at) VALUES (?, ?, ?) "
                "ON CONFLICT(channel_id) DO UPDATE SET owner_id=excluded.owner_id",
                (str(channel_id), str(owner_id), now_iso()),
            )
            await db.commit()

    async def list_private_channels(self, owner_id: int) -> list[int]:
        async with self.get_connection() as db:
            async with db.execute(
                "SELECT channel_id FROM private_channels WHERE owner_id = ?",
                (str(owner_id),),
            ) as cur:
                return [int(r[0]) for r in await cur.fetchall()]

    async def get_all_private_channel_ids(self) -> set[int]:
        """Get all private channel IDs across all owners.

        Returns:
            Set of all private channel IDs for exclusion from searches.
        """
        async with self.get_connection() as db:
            async with db.execute("SELECT channel_id FROM private_channels") as cur:
                return {int(r[0]) for r in await cur.fetchall()}

    async def count_private_channels(self, owner_id: int) -> int:
        async with self.get_connection() as db:
            async with db.execute(
                "SELECT COUNT(1) FROM private_channels WHERE owner_id = ?",
                (str(owner_id),),
            ) as cur:
                row = await cur.fetchone()
                return int(row[0]) if row else 0

    async def is_owner(self, owner_id: int, channel_id: int) -> bool:
        async with self.get_connection() as db:
            async with db.execute(
                "SELECT 1 FROM private_channels WHERE owner_id = ? AND channel_id = ?",
                (str(owner_id), str(channel_id)),
            ) as cur:
                return (await cur.fetchone()) is not None

    # Settings API (per guild)
    async def set_setting(self, guild_id: int, key: str, value: str):
        async with self.get_connection() as db:
            await db.execute(
                "INSERT INTO settings(guild_id, key, value) VALUES (?, ?, ?) "
                "ON CONFLICT(guild_id, key) DO UPDATE SET value=excluded.value",
                (str(guild_id), key, value),
            )
            await db.commit()

    async def get_setting(self, guild_id: int, key: str) -> Optional[str]:
        async with self.get_connection() as db:
            async with db.execute(
                "SELECT value FROM settings WHERE guild_id = ? AND key = ?",
                (str(guild_id), key),
            ) as cur:
                row = await cur.fetchone()
                return row[0] if row else None

    # Spam incidents API
    async def create_spam_incident(
        self, *, guild_id: int, fingerprint: str, trigger_type: str,
        account_ids: list[int], sample_content: str, channels_hit: list[int],
        deleted_message_count: int, other_messages: dict,
        timeout_expires_at: str, alert_channel_id: int,
    ) -> int:
        async with self.get_connection() as db:
            cur = await db.execute(
                """
                INSERT INTO spam_incidents(
                    guild_id, fingerprint, trigger_type, account_ids, sample_content,
                    channels_hit, deleted_message_count, other_messages,
                    timeout_expires_at, alert_channel_id, status, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?)
                """,
                (str(guild_id), fingerprint, trigger_type,
                 json.dumps([str(x) for x in account_ids]), sample_content,
                 json.dumps([str(x) for x in channels_hit]), int(deleted_message_count),
                 json.dumps(other_messages), timeout_expires_at,
                 str(alert_channel_id), now_iso()),
            )
            await db.commit()
            return int(cur.lastrowid)

    async def set_spam_incident_alert_message(
        self, incident_id: int, channel_id: int, message_id: int
    ) -> None:
        async with self.get_connection() as db:
            await db.execute(
                "UPDATE spam_incidents SET alert_channel_id=?, alert_message_id=? WHERE id=?",
                (str(channel_id), str(message_id), int(incident_id)),
            )
            await db.commit()

    def _row_to_incident(self, row) -> dict:
        return {
            "id": int(row[0]),
            "guild_id": int(row[1]),
            "fingerprint": row[2],
            "trigger_type": row[3],
            "account_ids": [int(x) for x in json.loads(row[4] or "[]")],
            "sample_content": row[5],
            "channels_hit": [int(x) for x in json.loads(row[6] or "[]")],
            "deleted_message_count": int(row[7] or 0),
            "other_messages": json.loads(row[8] or "{}"),
            "timeout_expires_at": row[9],
            "alert_channel_id": int(row[10]) if row[10] else None,
            "alert_message_id": int(row[11]) if row[11] else None,
            "status": row[12],
            "resolved_by": int(row[13]) if row[13] else None,
            "resolved_at": row[14],
            "created_at": row[15],
        }

    async def get_spam_incident(self, incident_id: int) -> dict | None:
        async with self.get_connection() as db:
            async with db.execute(
                "SELECT id, guild_id, fingerprint, trigger_type, account_ids, "
                "sample_content, channels_hit, deleted_message_count, other_messages, "
                "timeout_expires_at, alert_channel_id, alert_message_id, status, "
                "resolved_by, resolved_at, created_at FROM spam_incidents WHERE id=?",
                (int(incident_id),),
            ) as cur:
                row = await cur.fetchone()
                return self._row_to_incident(row) if row else None

    async def resolve_spam_incident(self, incident_id: int, status: str, resolved_by: int) -> None:
        async with self.get_connection() as db:
            await db.execute(
                "UPDATE spam_incidents SET status=?, resolved_by=?, resolved_at=? WHERE id=?",
                (status, str(resolved_by), now_iso(), int(incident_id)),
            )
            await db.commit()

    async def get_pending_spam_incidents(self) -> list[dict]:
        async with self.get_connection() as db:
            async with db.execute(
                "SELECT id, guild_id, fingerprint, trigger_type, account_ids, "
                "sample_content, channels_hit, deleted_message_count, other_messages, "
                "timeout_expires_at, alert_channel_id, alert_message_id, status, "
                "resolved_by, resolved_at, created_at FROM spam_incidents "
                "WHERE status='pending' AND alert_message_id IS NOT NULL",
            ) as cur:
                rows = await cur.fetchall()
                return [self._row_to_incident(r) for r in rows]

    async def get_unreported_spam_incidents(self, guild_id: int, limit: int = 10) -> list[dict]:
        """One guild's pending incidents that never got a review message
        (no alert channel was usable when they happened), oldest first."""
        async with self.get_connection() as db:
            async with db.execute(
                "SELECT id, guild_id, fingerprint, trigger_type, account_ids, "
                "sample_content, channels_hit, deleted_message_count, other_messages, "
                "timeout_expires_at, alert_channel_id, alert_message_id, status, "
                "resolved_by, resolved_at, created_at FROM spam_incidents "
                "WHERE guild_id=? AND status='pending' AND alert_message_id IS NULL "
                "ORDER BY id LIMIT ?",
                (str(guild_id), int(limit)),
            ) as cur:
                rows = await cur.fetchall()
                return [self._row_to_incident(r) for r in rows]

    async def count_unreported_spam_incidents(self, guild_id: int) -> int:
        async with self.get_connection() as db:
            async with db.execute(
                "SELECT COUNT(*) FROM spam_incidents "
                "WHERE guild_id=? AND status='pending' AND alert_message_id IS NULL",
                (str(guild_id),),
            ) as cur:
                row = await cur.fetchone()
                return int(row[0]) if row else 0

    # Suspicious-poster offenses (#22); every read but the startup list is per guild
    _SUSPICIOUS_COLS = (
        "id, guild_id, user_id, fingerprint, score, reasons, jump_urls, snippet, "
        "status, alert_channel_id, alert_message_id, resolved_by, resolved_at, created_at"
    )

    @staticmethod
    def _row_to_offense(row) -> dict:
        return {
            "id": int(row[0]),
            "guild_id": int(row[1]),
            "user_id": int(row[2]),
            "fingerprint": row[3],
            "score": float(row[4]) if row[4] is not None else None,
            "reasons": json.loads(row[5] or "[]"),
            "jump_urls": json.loads(row[6] or "[]"),
            "snippet": row[7],
            "status": row[8],
            "alert_channel_id": int(row[9]) if row[9] else None,
            "alert_message_id": int(row[10]) if row[10] else None,
            "resolved_by": int(row[11]) if row[11] else None,
            "resolved_at": row[12],
            "created_at": row[13],
        }

    async def create_suspicious_offense(
        self, *, guild_id: int, user_id: int, fingerprint: str, score: float,
        reasons: list[str], jump_urls: list[str], snippet: str,
    ) -> int:
        async with self.get_connection() as db:
            cur = await db.execute(
                "INSERT INTO suspicious_offenses(guild_id, user_id, fingerprint, score, "
                "reasons, jump_urls, snippet, status, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, 'open', ?)",
                (str(guild_id), str(user_id), fingerprint, float(score),
                 json.dumps(list(reasons)), json.dumps(list(jump_urls)),
                 (snippet or "")[:80], now_iso()),
            )
            await db.commit()
            return int(cur.lastrowid)

    async def set_suspicious_alert_message(
        self, offense_id: int, channel_id: int, message_id: int
    ) -> None:
        async with self.get_connection() as db:
            await db.execute(
                "UPDATE suspicious_offenses SET alert_channel_id=?, alert_message_id=? WHERE id=?",
                (str(channel_id), str(message_id), int(offense_id)),
            )
            await db.commit()

    async def get_suspicious_offense(self, offense_id: int, guild_id: int) -> dict | None:
        """One offense, only if it belongs to this guild."""
        async with self.get_connection() as db:
            async with db.execute(
                f"SELECT {self._SUSPICIOUS_COLS} FROM suspicious_offenses WHERE id=? AND guild_id=?",
                (int(offense_id), str(guild_id)),
            ) as cur:
                row = await cur.fetchone()
                return self._row_to_offense(row) if row else None

    async def count_suspicious_offenses(self, guild_id: int, user_id: int, days: int = 30) -> int:
        """Offenses in the last `days` days that moderators were shown (an alert
        was posted) and have not dismissed. An offense whose alert never
        posted cannot be reviewed, so it does not count toward an action."""
        cutoff = (utcnow() - timedelta(days=days)).isoformat().replace("+00:00", "Z")
        async with self.get_connection() as db:
            async with db.execute(
                "SELECT COUNT(*) FROM suspicious_offenses WHERE guild_id=? AND user_id=? "
                "AND status != 'dismissed' AND alert_message_id IS NOT NULL AND created_at >= ?",
                (str(guild_id), str(user_id), cutoff),
            ) as cur:
                row = await cur.fetchone()
                return int(row[0]) if row else 0

    async def has_recent_suspicious_offense(
        self, guild_id: int, user_id: int, fingerprint: str, hours: int = 24,
    ) -> bool:
        """Whether this member already has an offense for the same post (its
        digest) in the last `hours` hours. Keeps duplicates out across restarts.
        Only an offense whose alert was posted counts: one that never reached
        moderators must not hide the next copy of the post (#83)."""
        cutoff = (utcnow() - timedelta(hours=hours)).isoformat().replace("+00:00", "Z")
        async with self.get_connection() as db:
            async with db.execute(
                "SELECT 1 FROM suspicious_offenses WHERE guild_id=? AND user_id=? "
                "AND fingerprint=? AND alert_message_id IS NOT NULL "
                "AND created_at >= ? LIMIT 1",
                (str(guild_id), str(user_id), fingerprint, cutoff),
            ) as cur:
                return await cur.fetchone() is not None

    async def transition_suspicious_offense(
        self, offense_id: int, guild_id: int, from_statuses: tuple[str, ...],
        to_status: str, by_user_id: int,
    ) -> bool:
        """Move an offense from one of `from_statuses` to `to_status` in one
        UPDATE. False when it was in another status (someone else got there
        first) or belongs to another guild."""
        marks = ", ".join("?" for _ in from_statuses)
        async with self.get_connection() as db:
            cur = await db.execute(
                "UPDATE suspicious_offenses SET status=?, resolved_by=?, resolved_at=? "
                f"WHERE id=? AND guild_id=? AND status IN ({marks})",
                (to_status, str(by_user_id), now_iso(), int(offense_id), str(guild_id),
                 *from_statuses),
            )
            await db.commit()
            return cur.rowcount > 0

    async def prune_suspicious_offenses(self, days: int = 90) -> int:
        """Delete offenses older than `days`, in every guild. Keep this well
        above the 30-day counting window. Returns the number deleted."""
        cutoff = (utcnow() - timedelta(days=days)).isoformat().replace("+00:00", "Z")
        async with self.get_connection() as db:
            cur = await db.execute("DELETE FROM suspicious_offenses WHERE created_at < ?", (cutoff,))
            await db.commit()
            return cur.rowcount

    async def recover_and_list_open_suspicious_offenses(self) -> list[dict]:
        """For startup: mark offenses a restart left in 'acting' as 'actioned'
        (outcome unknown), then list those whose alert still has live buttons."""
        async with self.get_connection() as db:
            # A row still 'acting' was mid-action when the bot stopped: Discord may
            # or may not have applied it. Treat it as possibly done, so it is
            # never offered for a second action; Dismiss still works.
            await db.execute("UPDATE suspicious_offenses SET status='actioned' WHERE status='acting'")
            await db.commit()
            async with db.execute(
                f"SELECT {self._SUSPICIOUS_COLS} FROM suspicious_offenses "
                "WHERE status IN ('open', 'actioned') AND alert_message_id IS NOT NULL",
            ) as cur:
                return [self._row_to_offense(r) for r in await cur.fetchall()]

    # Excluded channels API (bot ignores messages in these channels)
    async def exclude_channel(self, guild_id: int, channel_id: int):
        """Add a channel to the exclusion list for a guild."""
        async with self.get_connection() as db:
            # Get existing excluded channels
            excluded = await self.get_setting(guild_id, "excluded_channels")
            excluded_list = excluded.split(",") if excluded else []

            # Add if not already excluded
            channel_str = str(channel_id)
            if channel_str not in excluded_list:
                excluded_list.append(channel_str)
                await self.set_setting(guild_id, "excluded_channels", ",".join(excluded_list))

    async def include_channel(self, guild_id: int, channel_id: int):
        """Remove a channel from the exclusion list for a guild."""
        async with self.get_connection() as db:
            # Get existing excluded channels
            excluded = await self.get_setting(guild_id, "excluded_channels")
            if not excluded:
                return

            excluded_list = excluded.split(",")
            channel_str = str(channel_id)

            # Remove if present
            if channel_str in excluded_list:
                excluded_list.remove(channel_str)
                if excluded_list:
                    await self.set_setting(guild_id, "excluded_channels", ",".join(excluded_list))
                else:
                    # Remove setting if no channels excluded
                    await db.execute(
                        "DELETE FROM settings WHERE guild_id = ? AND key = ?",
                        (str(guild_id), "excluded_channels"),
                    )
                    await db.commit()

    async def is_channel_excluded(self, guild_id: int, channel_id: int) -> bool:
        """Check if a channel is excluded from bot responses."""
        excluded = await self.get_setting(guild_id, "excluded_channels")
        if not excluded:
            return False

        excluded_list = excluded.split(",")
        return str(channel_id) in excluded_list

    async def list_excluded_channels(self, guild_id: int) -> list[int]:
        """Get list of excluded channel IDs for a guild."""
        excluded = await self.get_setting(guild_id, "excluded_channels")
        if not excluded:
            return []

        return [int(cid) for cid in excluded.split(",") if cid.strip()]

    # Group-context channels API (shared group conversation context, issue #59)
    # Stored like excluded_channels: one comma-separated settings row per guild.
    async def set_group_context_channel(self, guild_id: int, channel_id: int, enabled: bool) -> bool:
        """Turn shared group context on or off for one channel in a guild.

        Returns True if the stored state changed. The read and the write run
        under one lock so two moderators toggling different channels at once
        cannot overwrite each other's change (the bot is a single process).
        """
        async with self._group_context_lock:
            current = await self.list_group_context_channels(guild_id)
            cid = int(channel_id)
            if enabled == (cid in current):
                return False
            if enabled:
                current.append(cid)
            else:
                current = [c for c in current if c != cid]
            if current:
                await self.set_setting(guild_id, "group_context_channels", ",".join(str(c) for c in current))
            else:
                async with self.get_connection() as db:
                    await db.execute(
                        "DELETE FROM settings WHERE guild_id = ? AND key = ?",
                        (str(guild_id), "group_context_channels"),
                    )
                    await db.commit()
            return True

    async def is_group_context_channel(self, guild_id: int, channel_id: int) -> bool:
        """Check whether shared group context is turned on for this channel."""
        return int(channel_id) in await self.list_group_context_channels(guild_id)

    async def list_group_context_channels(self, guild_id: int) -> list[int]:
        """Channel IDs in this guild with shared group context turned on."""
        raw = await self.get_setting(guild_id, "group_context_channels")
        if not raw:
            return []
        return [int(c) for c in raw.split(",") if c.strip()]

    # Key issuance API (MajorBBS-like access keys)
    async def grant_key(self, user_id: int, key: str, uses: int, expires_at: Optional[str], guild_id: Optional[int] = None):
        async with self.get_connection() as db:
            await db.execute(
                "INSERT INTO user_keys(user_id, guild_id, key, uses_remaining, expires_at, created_at) VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(user_id, guild_id, key) DO UPDATE SET uses_remaining=excluded.uses_remaining, expires_at=excluded.expires_at",
                (str(user_id), str(guild_id or 0), key, uses, expires_at, now_iso()),
            )
            await db.commit()

    async def revoke_key(self, user_id: int, key: str, guild_id: Optional[int] = None):
        async with self.get_connection() as db:
            await db.execute(
                "DELETE FROM user_keys WHERE user_id = ? AND key = ? AND guild_id = ?",
                (str(user_id), key, str(guild_id or 0)),
            )
            await db.commit()

    async def list_keys(self, user_id: int, guild_id: Optional[int] = None, include_global: bool = True) -> list[tuple[str, int, Optional[str], bool]]:
        async with self.get_connection() as db:
            rows: list[tuple[str, int, Optional[str], bool]] = []
            # Per-guild keys
            if guild_id is not None:
                async with db.execute(
                    "SELECT key, uses_remaining, expires_at FROM user_keys WHERE user_id = ? AND guild_id = ?",
                    (str(user_id), str(guild_id)),
                ) as cur:
                    rows += [(r[0], int(r[1]), r[2], False) for r in await cur.fetchall()]
            # Global keys
            if include_global:
                async with db.execute(
                    "SELECT key, uses_remaining, expires_at FROM user_keys WHERE user_id = ? AND guild_id = '0'",
                    (str(user_id),),
                ) as cur:
                    rows += [(r[0], int(r[1]), r[2], True) for r in await cur.fetchall()]
            return rows

    async def _is_key_valid_row(self, uses: int, expires_at: Optional[str]) -> bool:
        if uses is not None and uses <= 0:
            return False
        if expires_at:
            try:
                return utcnow() <= datetime.fromisoformat(expires_at)
            except Exception:
                return False
        return True

    async def has_key(self, user_id: int, key: str, guild_id: Optional[int] = None, include_global: bool = True) -> bool:
        async with self.get_connection() as db:
            # Check per-guild first
            if guild_id is not None:
                async with db.execute(
                    "SELECT uses_remaining, expires_at FROM user_keys WHERE user_id = ? AND key = ? AND guild_id = ?",
                    (str(user_id), key, str(guild_id)),
                ) as cur:
                    row = await cur.fetchone()
                    if row:
                        uses, exp = int(row[0]), row[1]
                        if await self._is_key_valid_row(uses, exp):
                            return True
            if include_global:
                async with db.execute(
                    "SELECT uses_remaining, expires_at FROM user_keys WHERE user_id = ? AND key = ? AND guild_id = '0'",
                    (str(user_id), key),
                ) as cur:
                    row = await cur.fetchone()
                    if not row:
                        return False
                    uses, exp = int(row[0]), row[1]
                    return await self._is_key_valid_row(uses, exp)
            return False

    async def use_key(self, user_id: int, key: str, guild_id: Optional[int] = None, include_global: bool = True) -> bool:
        async with self.get_connection() as db:
            # Try per-guild consumption first
            target_gid = None
            if guild_id is not None:
                async with db.execute(
                    "SELECT uses_remaining, expires_at FROM user_keys WHERE user_id = ? AND key = ? AND guild_id = ?",
                    (str(user_id), key, str(guild_id)),
                ) as cur:
                    row = await cur.fetchone()
                    if row:
                        uses, exp = int(row[0]), row[1]
                        if await self._is_key_valid_row(uses, exp):
                            target_gid = str(guild_id)
                            new_uses = uses - 1 if uses is not None else uses
                            await db.execute(
                                "UPDATE user_keys SET uses_remaining = ? WHERE user_id = ? AND key = ? AND guild_id = ?",
                                (new_uses, str(user_id), key, target_gid),
                            )
                            await db.commit()
                            return True
            if include_global:
                async with db.execute(
                    "SELECT uses_remaining, expires_at FROM user_keys WHERE user_id = ? AND key = ? AND guild_id = '0'",
                    (str(user_id), key),
                ) as cur:
                    row = await cur.fetchone()
                    if not row:
                        return False
                    uses, exp = int(row[0]), row[1]
                    if not await self._is_key_valid_row(uses, exp):
                        return False
                    new_uses = uses - 1 if uses is not None else uses
                await db.execute(
                    "UPDATE user_keys SET uses_remaining = ? WHERE user_id = ? AND key = ? AND guild_id = '0'",
                    (new_uses, str(user_id), key),
                )
                await db.commit()
                return True
            return False

    async def get_private_owner(self, channel_id: int) -> Optional[int]:
        async with self.get_connection() as db:
            async with db.execute(
                "SELECT owner_id FROM private_channels WHERE channel_id = ?",
                (str(channel_id),),
            ) as cur:
                row = await cur.fetchone()
                return int(row[0]) if row else None

    # Personality profile resolution
    async def resolve_personality_id(self, name_or_id: str, guild_id: Optional[int] = None) -> Optional[int]:
        """
        Resolve personality name or ID to actual profile ID.
        If name is 'default', checks settings table for default_personality_id.
        Returns None if not found.
        """
        async with self.get_connection() as db:
            # Special handling for "default" alias
            if name_or_id.lower() == "default":
                # Check guild-specific default
                if guild_id:
                    async with db.execute(
                        "SELECT value FROM settings WHERE guild_id = ? AND key = 'default_personality_id'",
                        (str(guild_id),),
                    ) as cur:
                        row = await cur.fetchone()
                        if row:
                            try:
                                return int(row[0])
                            except (ValueError, TypeError):
                                pass

                # Check global default
                async with db.execute(
                    "SELECT value FROM settings WHERE guild_id IS NULL AND key = 'default_personality_id'",
                ) as cur:
                    row = await cur.fetchone()
                    if row:
                        try:
                            return int(row[0])
                        except (ValueError, TypeError):
                            pass

            # Every remaining lookup resolves only within the list /be shows:
            # global rows plus this guild's, never another guild's, never
            # deleted (issue #127; guild isolation).
            sql, params = _selectable_personalities_query(guild_id, "id, name, guild_id")
            async with db.execute(sql, params) as cur:
                profiles = await cur.fetchall()

            def _by_name(wanted: str) -> Optional[int]:
                # A guild's own personality wins over a global one of the same name.
                matches = [r for r in profiles if (r[1] or "").lower() == wanted.lower()]
                own = [r for r in matches if r[2] is not None]
                # An exact-case match wins a tie, then the oldest row: the
                # same rule as get_personality_by_name, so /be and
                # /personality edit pick the same row.
                pick = sorted(own or matches, key=lambda r: ((r[1] or "") != wanted, int(r[0])))[:1]
                return int(pick[0][0]) if pick else None

            if name_or_id.lower() == "default":
                # Fallback: a selectable profile named "default" (case-insensitive)
                return _by_name("default")

            # "#<record id>" is what the /be autocomplete submits: exact and
            # stable, but still only within this list.
            if re.fullmatch(r"#[0-9]+", name_or_id):
                rid = int(name_or_id[1:])
                return rid if any(int(r[0]) == rid for r in profiles) else None

            # Try parsing as integer (could be sequential number or actual ID)
            try:
                num = int(name_or_id)
            except ValueError:
                num = None
            if num is not None:
                # First, as a 1-based index over the same list and order /be shows.
                if 1 <= num <= len(profiles):
                    return int(profiles[num - 1][0])
                # Otherwise as a record ID (backwards compatibility), still scoped.
                return num if any(int(r[0]) == num for r in profiles) else None

            # Look up by name (case-insensitive)
            return _by_name(name_or_id)

    async def get_personality_prompt(self, profile_id: int) -> Optional[str]:
        """Get system prompt for a personality profile ID."""
        async with self.get_connection() as db:
            async with db.execute(
                "SELECT system_prompt FROM personality_profiles WHERE id = ? AND deleted = 0",
                (profile_id,),
            ) as cur:
                row = await cur.fetchone()
                return row[0] if row else None

    # Guild invite link management
    async def get_or_create_invite(self, guild_id: int, invite_url: str) -> str:
        """
        Get stored invite URL for guild, or store new one if not exists.
        Returns the invite URL.
        """
        existing = await self.get_setting(guild_id, "server_invite_url")
        if existing:
            return existing

        await self.set_setting(guild_id, "server_invite_url", invite_url)
        return invite_url

    async def get_invite_url(self, guild_id: int) -> Optional[str]:
        """Get stored invite URL for guild."""
        return await self.get_setting(guild_id, "server_invite_url")

    # Channel key requirements
    async def set_channel_requirement(self, channel_id: int, required_key: str, created_by: int):
        """Set or update the required key for a channel."""
        async with self.get_connection() as db:
            await db.execute(
                "INSERT INTO channel_requirements(channel_id, required_key, created_by, created_at) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(channel_id) DO UPDATE SET required_key=excluded.required_key, created_by=excluded.created_by, created_at=excluded.created_at",
                (str(channel_id), required_key, str(created_by), now_iso())
            )
            await db.commit()

    async def get_channel_requirement(self, channel_id: int) -> Optional[str]:
        """Get the required key for a channel, if any."""
        async with self.get_connection() as db:
            async with db.execute(
                "SELECT required_key FROM channel_requirements WHERE channel_id = ?",
                (str(channel_id),)
            ) as cur:
                row = await cur.fetchone()
                return row[0] if row else None

    async def remove_channel_requirement(self, channel_id: int):
        """Remove the key requirement from a channel."""
        async with self.get_connection() as db:
            await db.execute("DELETE FROM channel_requirements WHERE channel_id = ?", (str(channel_id),))
            await db.commit()

    async def check_channel_access(self, user_id: int, channel_id: int, guild_id: Optional[int] = None) -> tuple[bool, Optional[str]]:
        """
        Check if a user has the required key to access a channel.
        Returns (has_access, required_key_name).
        """
        required_key = await self.get_channel_requirement(channel_id)
        if not required_key:
            # No key requirement
            return True, None

        # Check if user has the required key
        has_access = await self.has_key(user_id, required_key, guild_id=guild_id, include_global=True)
        return has_access, required_key

    # -------------------- Registered Customers (ChameleonLabs Integration) --------------------

    async def register_customer(
        self,
        discord_user_id: int,
        chameleon_user_id: str,
        email: str,
        name: Optional[str] = None,
        company: Optional[str] = None,
    ) -> bool:
        """
        Register a Discord user as a verified ChameleonLabs customer.

        Args:
            discord_user_id: Discord user ID
            chameleon_user_id: ChameleonLabs user ID
            email: Verified email address
            name: User's display name (optional)
            company: User's company (optional)

        Returns:
            True if registration successful.
        """
        now = now_iso()
        async with self.get_connection() as db:
            await db.execute(
                """
                INSERT INTO registered_customers(discord_user_id, chameleon_user_id, email, name, company, registered_at, last_verified)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(discord_user_id) DO UPDATE SET
                    chameleon_user_id=excluded.chameleon_user_id,
                    email=excluded.email,
                    name=excluded.name,
                    company=excluded.company,
                    last_verified=excluded.last_verified
                """,
                (str(discord_user_id), chameleon_user_id, email, name, company, now, now)
            )
            await db.commit()
            return True

    async def get_registered_customer(self, discord_user_id: int) -> Optional[Dict[str, Any]]:
        """
        Get registration info for a Discord user.

        Returns:
            Dict with customer info or None if not registered.
        """
        async with self.get_connection() as db:
            async with db.execute(
                """
                SELECT discord_user_id, chameleon_user_id, email, name, company, registered_at, last_verified
                FROM registered_customers WHERE discord_user_id = ?
                """,
                (str(discord_user_id),)
            ) as cur:
                row = await cur.fetchone()
                if row:
                    return {
                        'discord_user_id': row[0],
                        'chameleon_user_id': row[1],
                        'email': row[2],
                        'name': row[3],
                        'company': row[4],
                        'registered_at': row[5],
                        'last_verified': row[6],
                    }
                return None

    async def get_customer_by_email(self, email: str) -> Optional[Dict[str, Any]]:
        """
        Look up a registered customer by email.

        Returns:
            Dict with customer info or None if not found.
        """
        async with self.get_connection() as db:
            async with db.execute(
                """
                SELECT discord_user_id, chameleon_user_id, email, name, company, registered_at, last_verified
                FROM registered_customers WHERE LOWER(email) = LOWER(?)
                """,
                (email,)
            ) as cur:
                row = await cur.fetchone()
                if row:
                    return {
                        'discord_user_id': row[0],
                        'chameleon_user_id': row[1],
                        'email': row[2],
                        'name': row[3],
                        'company': row[4],
                        'registered_at': row[5],
                        'last_verified': row[6],
                    }
                return None

    async def update_customer_verification(self, discord_user_id: int) -> bool:
        """Update the last_verified timestamp for a customer."""
        async with self.get_connection() as db:
            result = await db.execute(
                "UPDATE registered_customers SET last_verified = ? WHERE discord_user_id = ?",
                (now_iso(), str(discord_user_id))
            )
            await db.commit()
            return result.rowcount > 0

    # -------------------- Multi-LLM Channel Configuration --------------------
    async def set_multi_llm_config(self, channel_id: int, models_list: list[dict], created_by: int):
        """Set multi-LLM configuration for a channel.

        Args:
            channel_id: Discord channel ID
            models_list: List of dicts with keys: provider, model, alias
                        e.g., [{"provider": "openai", "model": "gpt-5-chat-latest", "alias": "GPT5"}]
            created_by: User ID who created the config
        """
        import json
        async with self.get_connection() as db:
            now = now_iso()
            models_json = json.dumps(models_list)
            await db.execute(
                "INSERT INTO multi_llm_channels(channel_id, models_json, created_by, created_at) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(channel_id) DO UPDATE SET models_json=excluded.models_json, created_by=excluded.created_by, created_at=excluded.created_at",
                (str(channel_id), models_json, str(created_by), now)
            )
            await db.commit()

    async def get_multi_llm_config(self, channel_id: int) -> Optional[list[dict]]:
        """Get multi-LLM configuration for a channel.

        Returns:
            List of model configs or None if channel not configured
        """
        import json
        async with self.get_connection() as db:
            async with db.execute(
                "SELECT models_json FROM multi_llm_channels WHERE channel_id = ?",
                (str(channel_id),)
            ) as cur:
                row = await cur.fetchone()
                if not row:
                    return None
                try:
                    return json.loads(row[0])
                except Exception:
                    return None

    async def remove_multi_llm_config(self, channel_id: int):
        """Remove multi-LLM configuration from a channel."""
        async with self.get_connection() as db:
            await db.execute("DELETE FROM multi_llm_channels WHERE channel_id = ?", (str(channel_id),))
            await db.commit()

    async def list_multi_llm_channels(self) -> list[tuple[int, list[dict]]]:
        """List all multi-LLM configured channels.

        Returns:
            List of (channel_id, models_list) tuples
        """
        import json
        async with self.get_connection() as db:
            async with db.execute("SELECT channel_id, models_json FROM multi_llm_channels") as cur:
                rows = await cur.fetchall()
                result = []
                for row in rows:
                    try:
                        channel_id = int(row[0])
                        models = json.loads(row[1])
                        result.append((channel_id, models))
                    except Exception:
                        continue
                return result

    # -------------------- Personality Profiles --------------------
    async def create_personality(
        self,
        name: str,
        system_prompt: str,
        created_by: int,
        guild_id: Optional[int] = None,
        description: Optional[str] = None,
        model_override: Optional[str] = None,
        temperature: float = 0.7,
        search_method: str = 'none',
        enable_search: bool = False,
        enable_tools: bool = True
    ) -> int:
        """Create a new personality profile.

        Returns:
            The ID of the created personality
        """
        async with self.get_connection() as db:
            now = now_iso()
            gid = str(guild_id) if guild_id is not None else None
            cur = await db.execute(
                """
                INSERT INTO personality_profiles(guild_id, name, description, system_prompt, model_override, temperature, search_method, enable_search, enable_tools, created_by, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (gid, name, description, system_prompt, model_override, temperature, search_method, 1 if enable_search else 0, 1 if enable_tools else 0, str(created_by), now, now)
            )
            await db.commit()
            return int(cur.lastrowid)

    async def update_personality(
        self,
        personality_id: int,
        *,
        guild_id: Optional[int],
        name: Optional[str] = None,
        description: Optional[str] = None,
        system_prompt: Optional[str] = None,
        model_override: Optional[str] = None,
        temperature: Optional[float] = None,
        search_method: Optional[str] = None,
        enable_search: Optional[bool] = None,
        enable_tools: Optional[bool] = None
    ) -> bool:
        """Update an existing personality profile owned by ``guild_id``.

        Args:
            personality_id: The profile ID.
            guild_id: The scope that must own the row: a guild ID for that
                server's personality, or ``None`` for a global (shared) one.
                The ``WHERE`` clause enforces it, so a caller cannot rewrite
                another server's or a global row by ID (issue #130). Only an
                owner-level caller may pass ``None``.

        Returns:
            True if updated, False if not found in that scope
        """
        async with self.get_connection() as db:
            # Build dynamic update query
            updates = []
            params = []
            if name is not None:
                updates.append("name = ?")
                params.append(name)
            if description is not None:
                updates.append("description = ?")
                params.append(description)
            if system_prompt is not None:
                updates.append("system_prompt = ?")
                params.append(system_prompt)
            if model_override is not None:
                updates.append("model_override = ?")
                params.append(model_override)
            if temperature is not None:
                updates.append("temperature = ?")
                params.append(temperature)
            if search_method is not None:
                updates.append("search_method = ?")
                params.append(search_method)
            if enable_search is not None:
                updates.append("enable_search = ?")
                params.append(1 if enable_search else 0)
            if enable_tools is not None:
                updates.append("enable_tools = ?")
                params.append(1 if enable_tools else 0)

            if not updates:
                return False

            now = now_iso()
            updates.append("updated_at = ?")
            params.append(now)
            params.append(personality_id)
            params.append(_personality_scope(guild_id))

            cur = await db.execute(
                f"UPDATE personality_profiles SET {', '.join(updates)} WHERE id = ? AND guild_id IS ? AND deleted = 0",
                params
            )
            await db.commit()
            return cur.rowcount > 0

    async def delete_personality(self, personality_id: int, *, guild_id: Optional[int]) -> bool:
        """Soft-delete a personality profile owned by ``guild_id``.

        ``guild_id`` is the owning scope (``None`` = global), enforced in the
        ``WHERE`` clause; see ``update_personality``.

        Returns:
            True if deleted, False if not found in that scope
        """
        async with self.get_connection() as db:
            now = now_iso()
            cur = await db.execute(
                "UPDATE personality_profiles SET deleted = 1, deleted_at = ? "
                "WHERE id = ? AND guild_id IS ? AND deleted = 0",
                (now, personality_id, _personality_scope(guild_id))
            )
            await db.commit()
            return cur.rowcount > 0

    async def restore_personality(self, personality_id: int, *, guild_id: Optional[int]) -> bool:
        """Restore a soft-deleted personality profile owned by ``guild_id``.

        ``guild_id`` is the owning scope (``None`` = global), enforced in the
        ``WHERE`` clause; see ``update_personality``.

        Returns:
            True if restored, False if not found in that scope or not deleted
        """
        async with self.get_connection() as db:
            cur = await db.execute(
                "UPDATE personality_profiles SET deleted = 0, deleted_at = NULL "
                "WHERE id = ? AND guild_id IS ? AND deleted = 1",
                (personality_id, _personality_scope(guild_id))
            )
            await db.commit()
            return cur.rowcount > 0

    async def get_personality(self, personality_id: int, include_deleted: bool = False) -> Optional[tuple[int, str, Optional[str], str, Optional[str], float, str, bool, bool, str, str]]:
        """Get a personality profile by ID.

        Args:
            personality_id: The profile ID
            include_deleted: If True, include soft-deleted personalities

        Returns:
            (id, name, description, system_prompt, model_override, temperature, search_method, enable_search, enable_tools, created_at, updated_at) or None
        """
        async with self.get_connection() as db:
            deleted_filter = "" if include_deleted else "AND deleted = 0"
            async with db.execute(
                f"SELECT id, name, description, system_prompt, model_override, temperature, search_method, enable_search, enable_tools, created_at, updated_at FROM personality_profiles WHERE id = ? {deleted_filter}",
                (personality_id,)
            ) as cur:
                row = await cur.fetchone()
                if not row:
                    return None
                return (int(row[0]), str(row[1]), row[2], str(row[3]), row[4], float(row[5]), str(row[6] or 'none'), bool(row[7]), bool(row[8]), str(row[9]), str(row[10]))

    async def get_personality_by_name(self, name: str, guild_id: Optional[int] = None, include_deleted: bool = False, include_global: bool = True) -> Optional[tuple[int, str, Optional[str], str, Optional[str], float, str, bool, bool, str, str]]:
        """Get a personality profile by name (case-insensitive).

        Args:
            name: The personality name
            guild_id: Optional guild ID to filter by
            include_deleted: If True, include soft-deleted personalities
            include_global: If False, never fall back to a global row. Use it
                for lookups that lead to a write by a non-owner (issue #130).

        Returns:
            (id, name, description, system_prompt, model_override, temperature, search_method, enable_search, enable_tools, created_at, updated_at) or None
        """
        async with self.get_connection() as db:
            gid = str(guild_id) if guild_id is not None else None
            deleted_filter = "" if include_deleted else "AND deleted = 0"

            # Names match with Python's str.lower() (py_lower, registered on
            # every pooled connection): the rule /be's resolver and the copy
            # guard use. SQLite's LOWER() folds only ASCII. An exact-case
            # match wins a tie, then the oldest row.
            # Try guild-specific first, then global (guild_id IS NULL)
            if guild_id is not None:
                async with db.execute(
                    f"SELECT id, name, description, system_prompt, model_override, temperature, search_method, enable_search, enable_tools, created_at, updated_at FROM personality_profiles WHERE py_lower(name) = py_lower(?) AND guild_id = ? {deleted_filter} ORDER BY (name = ?) DESC, id LIMIT 1",
                    (name, gid, name)
                ) as cur:
                    row = await cur.fetchone()
                    if row:
                        return (int(row[0]), str(row[1]), row[2], str(row[3]), row[4], float(row[5]), str(row[6] or 'none'), bool(row[7]), bool(row[8]), str(row[9]), str(row[10]))
            if not include_global:
                return None
            # Fall back to global
            async with db.execute(
                f"SELECT id, name, description, system_prompt, model_override, temperature, search_method, enable_search, enable_tools, created_at, updated_at FROM personality_profiles WHERE py_lower(name) = py_lower(?) AND guild_id IS NULL {deleted_filter} ORDER BY (name = ?) DESC, id LIMIT 1",
                (name, name)
            ) as cur:
                row = await cur.fetchone()
                if not row:
                    return None
                return (int(row[0]), str(row[1]), row[2], str(row[3]), row[4], float(row[5]), str(row[6] or 'none'), bool(row[7]), bool(row[8]), str(row[9]), str(row[10]))

    async def find_personality_for_write(
        self, name: str, guild_id: Optional[int], *, include_global: bool
    ) -> Optional[tuple[tuple[int, str, Optional[str], str, Optional[str], float, str, bool, bool, str, str], Optional[int]]]:
        """Resolve a personality name for an edit or delete.

        Looks in ``guild_id``'s own personalities first; falls back to the
        global row only when ``include_global`` is True (owner-level callers).

        Returns:
            ``(profile, owner_scope)`` where ``owner_scope`` is the guild ID
            that owns the row or ``None`` for a global row; pass it to
            ``update_personality`` / ``delete_personality``. ``None`` when no
            writable row matches.
        """
        if guild_id is not None:
            row = await self.get_personality_by_name(name, guild_id, include_global=False)
            if row:
                return row, guild_id
        if include_global:
            row = await self.get_personality_by_name(name, None)
            if row:
                return row, None
        return None

    async def copy_global_personality_to_guild(
        self, source_id: int, guild_id: int, created_by: int
    ) -> Optional[int]:
        """Copy a live global personality into ``guild_id`` so that server can
        customise its own copy (issue #130).

        Returns:
            The new row's ID, or ``None`` when the source is not a live global
            row or the server already has a personality with that name.
        """
        # One INSERT ... SELECT, so the source check (live global row) and the
        # destination check (no same-name row in the server, any case, deleted
        # or not) hold at the moment of the write, not just before it.
        # Names compare with Python's str.lower(), the rule resolve_personality_id
        # uses; SQLite's LOWER() folds only ASCII.
        # (py_lower is registered on every pooled connection.)
        async with self.get_connection() as db:
            gid = str(guild_id)
            now = now_iso()
            try:
                cur = await db.execute(
                    """
                    INSERT INTO personality_profiles(guild_id, name, description, system_prompt, model_override, temperature, search_method, enable_search, enable_tools, created_by, created_at, updated_at)
                    SELECT ?, src.name, src.description, src.system_prompt, src.model_override, src.temperature,
                           src.search_method, src.enable_search, src.enable_tools, ?, ?, ?
                    FROM personality_profiles AS src
                    WHERE src.id = ? AND src.guild_id IS NULL AND src.deleted = 0
                      AND NOT EXISTS (
                          SELECT 1 FROM personality_profiles AS dst
                          WHERE dst.guild_id = ? AND py_lower(dst.name) = py_lower(src.name)
                      )
                    """,
                    (gid, str(created_by), now, now, source_id, gid),
                )
            except aiosqlite.IntegrityError:
                return None
            await db.commit()
            if cur.rowcount != 1:
                return None
            return int(cur.lastrowid)

    async def list_personalities(self, guild_id: Optional[int] = None, limit: int = 50, include_deleted: bool = False) -> list[tuple[int, str, Optional[str], str]]:
        """List all personality profiles.

        Args:
            guild_id: Optional guild ID to filter by
            limit: Maximum number of results
            include_deleted: If True, include soft-deleted personalities

        Returns:
            List of (id, name, description, updated_at) tuples
        """
        async with self.get_connection() as db:
            gid = str(guild_id) if guild_id is not None else None
            deleted_filter = "" if include_deleted else "AND deleted = 0"

            if guild_id is not None:
                # Include both guild-specific and global profiles
                async with db.execute(
                    f"""
                    SELECT id, name, description, updated_at
                    FROM personality_profiles
                    WHERE (guild_id = ? OR guild_id IS NULL) {deleted_filter}
                    ORDER BY guild_id DESC, name ASC
                    LIMIT ?
                    """,
                    (gid, limit)
                ) as cur:
                    rows = await cur.fetchall()
            else:
                # Only global profiles
                async with db.execute(
                    f"""
                    SELECT id, name, description, updated_at
                    FROM personality_profiles
                    WHERE guild_id IS NULL {deleted_filter}
                    ORDER BY name ASC
                    LIMIT ?
                    """,
                    (limit,)
                ) as cur:
                    rows = await cur.fetchall()

            result = []
            for row in rows:
                result.append((int(row[0]), str(row[1]), row[2], str(row[3])))
            return result

    async def list_selectable_personalities(
        self, guild_id: Optional[int] = None
    ) -> list[SelectablePersonality]:
        """Personalities a user can pick with /be here, in /be order.

        Position ``n`` (1-based) in this list is what ``/be n`` selects.
        Guild-scoped: global rows plus ``guild_id``'s rows; global only when
        ``guild_id`` is None (DMs).
        """
        sql, params = _selectable_personalities_query(guild_id)
        async with self.get_connection() as db:
            async with db.execute(sql, params) as cur:
                rows = await cur.fetchall()
        return [_selectable_row(r) for r in rows]

    async def list_selectable_personality_prompts(
        self, guild_id: Optional[int] = None
    ) -> list[tuple[int, str, Optional[str]]]:
        """``(id, name, system_prompt)`` for the same list as
        :meth:`list_selectable_personalities`, in the same order."""
        sql, params = _selectable_personalities_query(guild_id, "id, name, system_prompt")
        async with self.get_connection() as db:
            async with db.execute(sql, params) as cur:
                rows = await cur.fetchall()
        return [(int(r[0]), r[1], r[2]) for r in rows]

    async def list_personalities_with_models(
        self, guild_id: Optional[int] = None
    ) -> list[tuple[int, str, Optional[str], Optional[str]]]:
        """List non-deleted personalities with their model overrides.

        Returns:
            List of (id, name, guild_id, model_override) tuples — guild-scoped
            plus global profiles when guild_id is given, global-only otherwise.
        """
        async with self.get_connection() as db:
            if guild_id is not None:
                query = (
                    "SELECT id, name, guild_id, model_override FROM personality_profiles "
                    "WHERE (guild_id = ? OR guild_id IS NULL) AND deleted = 0 "
                    "ORDER BY name"
                )
                params: tuple = (str(guild_id),)
            else:
                query = (
                    "SELECT id, name, guild_id, model_override FROM personality_profiles "
                    "WHERE guild_id IS NULL AND deleted = 0 ORDER BY name"
                )
                params = ()
            async with db.execute(query, params) as cur:
                rows = await cur.fetchall()
            return [(int(r[0]), r[1], r[2], r[3]) for r in rows]

    # -------------------- Multi-LLM Conversation State --------------------
    async def start_multi_llm_conversation(
        self,
        channel_id: int,
        mentioned_personalities: list[str],
        started_by: int,
        max_rounds: Optional[int] = None
    ) -> None:
        """Start a new multi-LLM conversation in a channel."""
        import json
        async with self.get_connection() as db:
            now = now_iso()
            # Get max_rounds from channel settings or use default
            if max_rounds is None:
                settings = await self.get_conversation_settings(channel_id)
                max_rounds = settings.get('max_rounds', 3) if settings else 3

            # Initialize with the starting user
            active_users = json.dumps([str(started_by)])

            await db.execute(
                """
                INSERT INTO multi_llm_conversations(channel_id, active, current_round, max_rounds, mentioned_personalities, active_user_ids, started_by, started_at, last_reply_at)
                VALUES (?, 1, 0, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(channel_id) DO UPDATE SET
                    active=1, current_round=0, max_rounds=excluded.max_rounds,
                    mentioned_personalities=excluded.mentioned_personalities,
                    active_user_ids=excluded.active_user_ids,
                    started_by=excluded.started_by, started_at=excluded.started_at,
                    last_reply_at=excluded.last_reply_at
                """,
                (str(channel_id), max_rounds, json.dumps(mentioned_personalities), active_users, str(started_by), now, now)
            )
            await db.commit()

    async def get_conversation_state(self, channel_id: int) -> Optional[dict]:
        """Get current conversation state for a channel.

        Returns:
            Dict with keys: active, current_round, max_rounds, mentioned_personalities, active_user_ids, started_by, started_at, last_reply_at
        """
        import json
        async with self.get_connection() as db:
            async with db.execute(
                "SELECT active, current_round, max_rounds, mentioned_personalities, active_user_ids, started_by, started_at, last_reply_at FROM multi_llm_conversations WHERE channel_id = ?",
                (str(channel_id),)
            ) as cur:
                row = await cur.fetchone()
                if not row:
                    return None
                return {
                    'active': bool(row[0]),
                    'current_round': int(row[1]),
                    'max_rounds': int(row[2]),
                    'mentioned_personalities': json.loads(row[3]) if row[3] else [],
                    'active_user_ids': json.loads(row[4]) if row[4] else [],
                    'started_by': int(row[5]),
                    'started_at': str(row[6]),
                    'last_reply_at': str(row[7]) if row[7] else None
                }

    async def update_conversation_round(self, channel_id: int) -> None:
        """Increment the conversation round counter."""
        async with self.get_connection() as db:
            now = now_iso()
            await db.execute(
                "UPDATE multi_llm_conversations SET current_round = current_round + 1, last_reply_at = ? WHERE channel_id = ?",
                (now, str(channel_id))
            )
            await db.commit()

    async def add_user_to_conversation(self, channel_id: int, user_id: int) -> None:
        """Add a user to the active users list for a conversation."""
        import json
        async with self.get_connection() as db:
            # Get current active users
            async with db.execute(
                "SELECT active_user_ids FROM multi_llm_conversations WHERE channel_id = ?",
                (str(channel_id),)
            ) as cur:
                row = await cur.fetchone()
                if not row:
                    return

                active_users = json.loads(row[0]) if row[0] else []
                user_id_str = str(user_id)

                # Add user if not already in list
                if user_id_str not in active_users:
                    active_users.append(user_id_str)
                    await db.execute(
                        "UPDATE multi_llm_conversations SET active_user_ids = ? WHERE channel_id = ?",
                        (json.dumps(active_users), str(channel_id))
                    )
                    await db.commit()

    async def forget_conversation_member(self, channel_id: int, user_id: int) -> None:
        """Take a member out of a channel's multi-model conversation row:
        out of its active users, and, if they started it, off the row, which
        is ended. For a write that raced their /privacy delete (PR 119
        review)."""
        import json
        uid = str(int(user_id))
        async with self.get_connection() as db:
            async with db.execute(
                "SELECT active_user_ids, started_by FROM multi_llm_conversations WHERE channel_id = ?",
                (str(channel_id),),
            ) as cur:
                row = await cur.fetchone()
            if not row:
                return
            users = [u for u in (json.loads(row[0]) if row[0] else []) if str(u) != uid]
            if str(row[1]) == uid:
                await db.execute(
                    "UPDATE multi_llm_conversations SET active = 0, active_user_ids = ?, "
                    "started_by = '0' WHERE channel_id = ?",
                    (json.dumps(users), str(channel_id)),
                )
            else:
                await db.execute(
                    "UPDATE multi_llm_conversations SET active_user_ids = ? WHERE channel_id = ?",
                    (json.dumps(users), str(channel_id)),
                )
            await db.commit()

    async def stop_multi_llm_conversation(self, channel_id: int) -> None:
        """Stop the active conversation in a channel."""
        async with self.get_connection() as db:
            await db.execute(
                "UPDATE multi_llm_conversations SET active = 0 WHERE channel_id = ?",
                (str(channel_id),)
            )
            await db.commit()

    async def set_conversation_settings(self, channel_id: int, max_rounds: int, compression_threshold: int) -> None:
        """Set conversation settings for a channel."""
        async with self.get_connection() as db:
            now = now_iso()
            await db.execute(
                """
                INSERT INTO channel_conversation_settings(channel_id, max_rounds, compression_threshold, created_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(channel_id) DO UPDATE SET
                    max_rounds=excluded.max_rounds,
                    compression_threshold=excluded.compression_threshold
                """,
                (str(channel_id), max_rounds, compression_threshold, now)
            )
            await db.commit()

    async def get_conversation_settings(self, channel_id: int) -> Optional[dict]:
        """Get conversation settings for a channel.

        Returns:
            Dict with keys: max_rounds, compression_threshold
        """
        async with self.get_connection() as db:
            async with db.execute(
                "SELECT max_rounds, compression_threshold FROM channel_conversation_settings WHERE channel_id = ?",
                (str(channel_id),)
            ) as cur:
                row = await cur.fetchone()
                if not row:
                    return None
                return {
                    'max_rounds': int(row[0]),
                    'compression_threshold': int(row[1])
                }

    # -------------------- Memory System --------------------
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
        """Store a memory.

        Args:
            user_id: User ID who created or is associated with the memory
            channel_id: Channel where memory was created
            scope_id: Guild ID or 0 for DMs
            content: The memory content
            personality_id: Which bot personality said this (None if user)
            is_explicit: True if user explicitly asked to remember
            memory_type: Type of memory (conversation, fact, preference, instruction)

        Returns:
            Memory ID
        """
        async with self.get_connection() as db:
            now = now_iso()
            cur = await db.execute(
                """
                INSERT INTO memories(user_id, personality_id, channel_id, scope_id, content, is_explicit, memory_type, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(user_id),
                    int(personality_id) if personality_id is not None else None,
                    str(channel_id),
                    str(scope_id),
                    content,
                    1 if is_explicit else 0,
                    memory_type,
                    now
                )
            )
            await db.commit()
            return int(cur.lastrowid)

    async def get_memories_for_user(
        self,
        user_id: int,
        limit: int = 100,
        explicit_only: bool = False
    ) -> list[tuple[int, Optional[int], str, str, str, bool, str, str]]:
        """Get memories for a user.

        Returns:
            List of (id, personality_id, channel_id, scope_id, content, is_explicit, memory_type, created_at)
        """
        async with self.get_connection() as db:
            if explicit_only:
                query = """
                    SELECT id, personality_id, channel_id, scope_id, content, is_explicit, memory_type, created_at
                    FROM memories
                    WHERE user_id = ? AND is_explicit = 1
                    ORDER BY created_at DESC
                    LIMIT ?
                """
            else:
                query = """
                    SELECT id, personality_id, channel_id, scope_id, content, is_explicit, memory_type, created_at
                    FROM memories
                    WHERE user_id = ?
                    ORDER BY created_at DESC
                    LIMIT ?
                """
            async with db.execute(query, (str(user_id), limit)) as cur:
                rows = await cur.fetchall()
                return [
                    (
                        int(r[0]),
                        int(r[1]) if r[1] is not None else None,
                        str(r[2]),
                        str(r[3]),
                        str(r[4]),
                        bool(r[5]),
                        str(r[6]),
                        str(r[7])
                    )
                    for r in rows
                ]

    async def get_all_memories(
        self,
        limit: int = 100,
        user_id: Optional[int] = None,
        personality_id: Optional[int] = None
    ) -> list[tuple[int, int, Optional[int], str, str, str, bool, str, str]]:
        """Get all memories, optionally filtered by user or personality.

        Returns:
            List of (id, user_id, personality_id, channel_id, scope_id, content, is_explicit, memory_type, created_at)
        """
        async with self.get_connection() as db:
            conditions = []
            params = []

            if user_id is not None:
                conditions.append("user_id = ?")
                params.append(str(user_id))

            if personality_id is not None:
                conditions.append("personality_id = ?")
                params.append(int(personality_id))

            where_clause = " AND ".join(conditions) if conditions else "1=1"
            query = f"""
                SELECT id, user_id, personality_id, channel_id, scope_id, content, is_explicit, memory_type, created_at
                FROM memories
                WHERE {where_clause}
                ORDER BY created_at DESC
                LIMIT ?
            """
            params.append(limit)

            async with db.execute(query, params) as cur:
                rows = await cur.fetchall()
                return [
                    (
                        int(r[0]),
                        int(r[1]),
                        int(r[2]) if r[2] is not None else None,
                        str(r[3]),
                        str(r[4]),
                        str(r[5]),
                        bool(r[6]),
                        str(r[7]),
                        str(r[8])
                    )
                    for r in rows
                ]

    async def delete_memory(self, memory_id: int, user_id: int) -> bool:
        """Delete a specific memory (only if owned by user).

        Returns:
            True if deleted, False if not found or not owned by user
        """
        async with self.get_connection() as db:
            cur = await db.execute(
                "DELETE FROM memories WHERE id = ? AND user_id = ?",
                (int(memory_id), str(user_id))
            )
            await db.commit()
            return cur.rowcount > 0

    async def delete_all_memories(self, user_id: int) -> int:
        """Delete all memories for a user.

        Returns:
            Number of memories deleted
        """
        async with self.get_connection() as db:
            cur = await db.execute(
                "DELETE FROM memories WHERE user_id = ?",
                (str(user_id),)
            )
            await db.commit()
            return cur.rowcount

    async def get_memory_stats(self, user_id: int) -> tuple[int, int]:
        """Get memory statistics for a user.

        Returns:
            (total_memories, explicit_memories)
        """
        async with self.get_connection() as db:
            async with db.execute(
                "SELECT COUNT(*), COALESCE(SUM(CASE WHEN is_explicit = 1 THEN 1 ELSE 0 END), 0) FROM memories WHERE user_id = ?",
                (str(user_id),)
            ) as cur:
                row = await cur.fetchone()
                if not row:
                    return 0, 0
                return int(row[0] or 0), int(row[1] or 0)

    async def log_cache_stats(
        self,
        user_id: int,
        cache_size_kb: float,
        num_memories: int,
        session_start: str,
        session_end: Optional[str] = None
    ) -> int:
        """Log memory cache statistics.

        Returns:
            Log entry ID
        """
        async with self.get_connection() as db:
            now = now_iso()
            cur = await db.execute(
                """
                INSERT INTO memory_cache_stats(user_id, cache_size_kb, num_memories, session_start, session_end, logged_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (str(user_id), cache_size_kb, num_memories, session_start, session_end, now)
            )
            await db.commit()
            return int(cur.lastrowid)

    async def get_cache_stats(self, user_id: Optional[int] = None, limit: int = 50) -> list[tuple[int, int, float, int, str, Optional[str], str]]:
        """Get cache statistics.

        Returns:
            List of (id, user_id, cache_size_kb, num_memories, session_start, session_end, logged_at)
        """
        async with self.get_connection() as db:
            if user_id is not None:
                query = """
                    SELECT id, CAST(user_id AS INTEGER), cache_size_kb, num_memories, session_start, session_end, logged_at
                    FROM memory_cache_stats
                    WHERE user_id = ?
                    ORDER BY logged_at DESC
                    LIMIT ?
                """
                params = (str(user_id), limit)
            else:
                query = """
                    SELECT id, CAST(user_id AS INTEGER), cache_size_kb, num_memories, session_start, session_end, logged_at
                    FROM memory_cache_stats
                    ORDER BY logged_at DESC
                    LIMIT ?
                """
                params = (limit,)

            async with db.execute(query, params) as cur:
                rows = await cur.fetchall()
                return [
                    (int(r[0]), int(r[1]), float(r[2]), int(r[3]), str(r[4]), r[5], str(r[6]))
                    for r in rows
                ]

    # -------------------- User Preferences --------------------
    async def store_preference(
        self,
        user_id: int,
        scope_id: int,
        preference_key: str,
        preference_value: str
    ) -> int:
        """Store or update a user preference (upsert).

        Args:
            user_id: User ID
            scope_id: Guild ID or 0 for global
            preference_key: Key like 'name', 'pronouns', etc.
            preference_value: The preference value

        Returns:
            Preference ID, or None when not stored: a chat turn whose member
            ran /privacy delete after it began (ops #182).
        """
        async with privacy_gate.turn_write_allowed(user_id) as allowed:
            if not allowed:
                return None
            return await self._store_preference(
                user_id, scope_id, preference_key, preference_value)

    async def _store_preference(
        self, user_id: int, scope_id: int, preference_key: str, preference_value: str,
    ) -> int:
        async with self.get_connection() as db:
            now = now_iso()
            cur = await db.execute(
                """
                INSERT INTO user_preferences(user_id, scope_id, preference_key, preference_value, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(user_id, scope_id, preference_key) DO UPDATE SET
                    preference_value = excluded.preference_value,
                    updated_at = excluded.updated_at
                """,
                (str(user_id), str(scope_id), preference_key, preference_value, now, now)
            )
            await db.commit()
            return int(cur.lastrowid)

    async def get_user_preferences(
        self,
        user_id: int,
        scope_id: Optional[int] = None
    ) -> list[tuple[int, str, str, str, str]]:
        """Get preferences for a user.

        Args:
            user_id: User ID
            scope_id: Guild ID to filter by, or None for all scopes

        Returns:
            List of (id, preference_key, preference_value, created_at, updated_at)
        """
        async with self.get_connection() as db:
            if scope_id is not None:
                query = """
                    SELECT id, preference_key, preference_value, created_at, updated_at
                    FROM user_preferences
                    WHERE user_id = ? AND scope_id = ?
                    ORDER BY preference_key
                """
                params = (str(user_id), str(scope_id))
            else:
                query = """
                    SELECT id, preference_key, preference_value, created_at, updated_at
                    FROM user_preferences
                    WHERE user_id = ?
                    ORDER BY scope_id, preference_key
                """
                params = (str(user_id),)

            async with db.execute(query, params) as cur:
                rows = await cur.fetchall()
                return [
                    (int(r[0]), str(r[1]), str(r[2]), str(r[3]), str(r[4]))
                    for r in rows
                ]

    async def get_preference(
        self,
        user_id: int,
        scope_id: int,
        preference_key: str
    ) -> Optional[str]:
        """Get a specific preference value.

        Returns:
            The preference value or None if not found
        """
        async with self.get_connection() as db:
            async with db.execute(
                """
                SELECT preference_value FROM user_preferences
                WHERE user_id = ? AND scope_id = ? AND preference_key = ?
                """,
                (str(user_id), str(scope_id), preference_key)
            ) as cur:
                row = await cur.fetchone()
                return str(row[0]) if row else None

    async def delete_preference(self, preference_id: int, user_id: int) -> bool:
        """Delete a specific preference (only if owned by user).

        Returns:
            True if deleted, False if not found or not owned by user
        """
        async with self.get_connection() as db:
            cur = await db.execute(
                "DELETE FROM user_preferences WHERE id = ? AND user_id = ?",
                (int(preference_id), str(user_id))
            )
            await db.commit()
            return cur.rowcount > 0

    async def delete_all_preferences(self, user_id: int) -> int:
        """Delete all preferences for a user.

        Returns:
            Number of preferences deleted
        """
        async with self.get_connection() as db:
            cur = await db.execute(
                "DELETE FROM user_preferences WHERE user_id = ?",
                (str(user_id),)
            )
            await db.commit()
            return cur.rowcount

    async def get_preference_context(self, user_id: int, scope_id: int) -> str:
        """Get formatted preference context for LLM injection.

        Returns a string like:
        "User prefers to be called 'Alex'. Pronouns: they/them."
        """
        prefs = await self.get_user_preferences(user_id, scope_id)
        if not prefs:
            return ""

        parts = []
        for _, key, value, _, _ in prefs:
            if key == 'name':
                parts.append(f"User prefers to be called '{value}'.")
            elif key == 'pronouns':
                parts.append(f"User's pronouns: {value}.")
            else:
                parts.append(f"User preference - {key}: {value}.")

        return " ".join(parts)

    # ========== BBS Features: User Plans ==========
    async def set_user_plan(self, user_id: int, guild_id: int, plan_text: str) -> bool:
        """Gated: a turn whose member ran /privacy delete meanwhile stores
        nothing and returns False (PR 119 council)."""
        async with privacy_gate.turn_write_allowed(user_id) as allowed:
            if not allowed:
                return False
            await self._set_user_plan(user_id, guild_id, plan_text)
            return True

    async def _set_user_plan(self, user_id: int, guild_id: int, plan_text: str):
        """Set a user's plan (Unix-style .plan file)."""
        async with self.get_connection() as db:
            now = now_iso()
            await db.execute(
                """
                INSERT INTO user_plans (user_id, guild_id, plan_text, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(user_id, guild_id) DO UPDATE SET plan_text=excluded.plan_text, updated_at=excluded.updated_at
                """,
                (str(user_id), str(guild_id), plan_text, now),
            )
            await db.commit()

    async def get_user_plan(self, user_id: int, guild_id: int) -> tuple[str, str] | None:
        """Get a user's plan. Returns (plan_text, updated_at) or None."""
        async with self.get_connection() as db:
            async with db.execute(
                "SELECT plan_text, updated_at FROM user_plans WHERE user_id = ? AND guild_id = ?",
                (str(user_id), str(guild_id)),
            ) as cur:
                row = await cur.fetchone()
                return (str(row[0]), str(row[1])) if row else None

    async def get_all_plans(self, guild_id: int) -> list[tuple[int, str, str]]:
        """Get all user plans for a guild. Returns list of (user_id, plan_text, updated_at)."""
        async with self.get_connection() as db:
            async with db.execute(
                "SELECT user_id, plan_text, updated_at FROM user_plans WHERE guild_id = ? ORDER BY updated_at DESC",
                (str(guild_id),),
            ) as cur:
                rows = await cur.fetchall()
                return [(int(r[0]), str(r[1]), str(r[2])) for r in rows]

    async def delete_user_plan(self, user_id: int, guild_id: int):
        """Delete a user's plan."""
        async with self.get_connection() as db:
            await db.execute(
                "DELETE FROM user_plans WHERE user_id = ? AND guild_id = ?",
                (str(user_id), str(guild_id)),
            )
            await db.commit()

    # ========== BBS Features: Away Status ==========
    async def set_away(self, user_id: int, guild_id: int, away_message: str | None) -> bool:
        """Gated: a turn whose member ran /privacy delete meanwhile stores
        nothing and returns False (PR 119 council)."""
        async with privacy_gate.turn_write_allowed(user_id) as allowed:
            if not allowed:
                return False
            await self._set_away(user_id, guild_id, away_message)
            return True

    async def _set_away(self, user_id: int, guild_id: int, away_message: str | None):
        """Set user's away status."""
        async with self.get_connection() as db:
            now = now_iso()
            await db.execute(
                """
                INSERT INTO user_away (user_id, guild_id, away_message, set_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(user_id, guild_id) DO UPDATE SET away_message=excluded.away_message, set_at=excluded.set_at
                """,
                (str(user_id), str(guild_id), away_message, now),
            )
            await db.commit()

    async def get_away(self, user_id: int, guild_id: int) -> tuple[str | None, str] | None:
        """Get user's away status. Returns (away_message, set_at) or None."""
        async with self.get_connection() as db:
            async with db.execute(
                "SELECT away_message, set_at FROM user_away WHERE user_id = ? AND guild_id = ?",
                (str(user_id), str(guild_id)),
            ) as cur:
                row = await cur.fetchone()
                return (row[0], str(row[1])) if row else None

    async def clear_away(self, user_id: int, guild_id: int):
        """Clear user's away status."""
        async with self.get_connection() as db:
            await db.execute(
                "DELETE FROM user_away WHERE user_id = ? AND guild_id = ?",
                (str(user_id), str(guild_id)),
            )
            await db.commit()

    async def get_all_away(self, guild_id: int) -> list[tuple[int, str | None, str]]:
        """Get all away users for a guild. Returns list of (user_id, away_message, set_at)."""
        async with self.get_connection() as db:
            async with db.execute(
                "SELECT user_id, away_message, set_at FROM user_away WHERE guild_id = ?",
                (str(guild_id),),
            ) as cur:
                rows = await cur.fetchall()
                return [(int(r[0]), r[1], str(r[2])) for r in rows]

    # ========== BBS Features: User Pages ==========
    async def add_page(self, from_user_id: int, to_user_id: int, guild_id: int, message: str) -> int:
        """Add a page from one user to another. Returns page ID."""
        async with self.get_connection() as db:
            now = now_iso()
            cur = await db.execute(
                """
                INSERT INTO user_pages (from_user_id, to_user_id, guild_id, message, timestamp, read)
                VALUES (?, ?, ?, ?, ?, 0)
                """,
                (str(from_user_id), str(to_user_id), str(guild_id), message, now),
            )
            await db.commit()
            return int(cur.lastrowid)

    async def get_unread_pages(self, user_id: int, guild_id: int) -> list[tuple[int, int, str, str]]:
        """Get unread pages for a user. Returns list of (page_id, from_user_id, message, timestamp)."""
        async with self.get_connection() as db:
            async with db.execute(
                """
                SELECT id, from_user_id, message, timestamp
                FROM user_pages
                WHERE to_user_id = ? AND guild_id = ? AND read = 0
                ORDER BY timestamp ASC
                """,
                (str(user_id), str(guild_id)),
            ) as cur:
                rows = await cur.fetchall()
                return [(int(r[0]), int(r[1]), str(r[2]), str(r[3])) for r in rows]

    async def get_last_pager(self, user_id: int, guild_id: int) -> int | None:
        """Get the user_id of the last person who paged this user."""
        async with self.get_connection() as db:
            async with db.execute(
                """
                SELECT from_user_id FROM user_pages
                WHERE to_user_id = ? AND guild_id = ?
                ORDER BY timestamp DESC
                LIMIT 1
                """,
                (str(user_id), str(guild_id)),
            ) as cur:
                row = await cur.fetchone()
                return int(row[0]) if row else None

    async def mark_page_read(self, page_id: int):
        """Mark a page as read."""
        async with self.get_connection() as db:
            await db.execute(
                "UPDATE user_pages SET read = 1 WHERE id = ?",
                (page_id,),
            )
            await db.commit()

    # Whisper message queue methods
    async def add_whisper(self, from_user_id: int, to_user_id: int, guild_id: int | None, message: str) -> int:
        """Add a whisper to the queue. Returns whisper ID."""
        async with self.get_connection() as db:
            now = now_iso()
            cur = await db.execute(
                """
                INSERT INTO whispers (from_user_id, to_user_id, guild_id, message, created_at, notified)
                VALUES (?, ?, ?, ?, ?, 0)
                """,
                (str(from_user_id), str(to_user_id), str(guild_id) if guild_id else None, message, now),
            )
            await db.commit()
            return int(cur.lastrowid)

    async def get_unread_whispers(self, user_id: int) -> list[tuple[int, int, str, str, str, int | None]]:
        """Get unread whispers for a user. Returns list of (id, from_user_id, message, created_at, guild_name, guild_id)."""
        async with self.get_connection() as db:
            async with db.execute(
                """
                SELECT id, from_user_id, message, created_at, guild_id
                FROM whispers
                WHERE to_user_id = ? AND read_at IS NULL
                ORDER BY created_at ASC
                """,
                (str(user_id),),
            ) as cur:
                rows = await cur.fetchall()
                return [(int(r[0]), int(r[1]), str(r[2]), str(r[3]), int(r[4]) if r[4] else None) for r in rows]

    async def mark_whisper_read(self, whisper_id: int):
        """Mark a whisper as read."""
        async with self.get_connection() as db:
            now = now_iso()
            await db.execute(
                "UPDATE whispers SET read_at = ? WHERE id = ?",
                (now, whisper_id),
            )
            await db.commit()

    async def mark_all_whispers_read(self, user_id: int):
        """Mark all whispers for a user as read."""
        async with self.get_connection() as db:
            now = now_iso()
            await db.execute(
                "UPDATE whispers SET read_at = ? WHERE to_user_id = ? AND read_at IS NULL",
                (now, str(user_id)),
            )
            await db.commit()

    async def get_unnotified_whispers(self, user_id: int) -> list[int]:
        """Get IDs of whispers that haven't been notified yet."""
        async with self.get_connection() as db:
            async with db.execute(
                """
                SELECT id FROM whispers
                WHERE to_user_id = ? AND notified = 0 AND read_at IS NULL
                """,
                (str(user_id),),
            ) as cur:
                rows = await cur.fetchall()
                return [int(r[0]) for r in rows]

    async def get_unnotified_whispers_detail(self, user_id: int) -> list[tuple[int, int, str, str]]:
        """Get details of whispers that haven't been notified yet.
        Returns list of (id, from_user_id, message, created_at)."""
        async with self.get_connection() as db:
            async with db.execute(
                """
                SELECT id, from_user_id, message, created_at FROM whispers
                WHERE to_user_id = ? AND notified = 0 AND read_at IS NULL
                ORDER BY created_at ASC
                """,
                (str(user_id),),
            ) as cur:
                rows = await cur.fetchall()
                return [(int(r[0]), int(r[1]), str(r[2]), str(r[3])) for r in rows]

    async def mark_whispers_notified(self, whisper_ids: list[int]):
        """Mark whispers as notified."""
        if not whisper_ids:
            return
        async with self.get_connection() as db:
            placeholders = ','.join(['?' for _ in whisper_ids])
            await db.execute(
                f"UPDATE whispers SET notified = 1 WHERE id IN ({placeholders})",
                whisper_ids,
            )
            await db.commit()

    async def count_unread_whispers(self, user_id: int) -> int:
        """Count unread whispers for a user."""
        async with self.get_connection() as db:
            async with db.execute(
                "SELECT COUNT(*) FROM whispers WHERE to_user_id = ? AND read_at IS NULL",
                (str(user_id),),
            ) as cur:
                row = await cur.fetchone()
                return int(row[0]) if row else 0

    async def get_sent_whispers(self, user_id: int) -> list[tuple[int, int, str, str, str | None, int | None]]:
        """Get whispers sent by a user. Returns list of (id, to_user_id, message, created_at, read_at, guild_id)."""
        async with self.get_connection() as db:
            async with db.execute(
                """
                SELECT id, to_user_id, message, created_at, read_at, guild_id
                FROM whispers
                WHERE from_user_id = ?
                ORDER BY created_at DESC
                LIMIT 50
                """,
                (str(user_id),),
            ) as cur:
                rows = await cur.fetchall()
                return [(int(r[0]), int(r[1]), str(r[2]), str(r[3]), str(r[4]) if r[4] else None, int(r[5]) if r[5] else None) for r in rows]

    # ========== BBS Features: MOTD Cache ==========
    async def get_motd(self, guild_id: int) -> tuple[str, str] | None:
        """Get cached MOTD for a guild. Returns (content, generated_date) or None."""
        async with self.get_connection() as db:
            async with db.execute(
                "SELECT content, generated_date FROM motd_cache WHERE guild_id = ?",
                (str(guild_id),),
            ) as cur:
                row = await cur.fetchone()
                return (str(row[0]), str(row[1])) if row else None

    async def set_motd(self, guild_id: int, content: str):
        """Set MOTD for a guild with today's date."""
        async with self.get_connection() as db:
            today = utcnow().date().isoformat()
            await db.execute(
                """
                INSERT INTO motd_cache (guild_id, content, generated_date)
                VALUES (?, ?, ?)
                ON CONFLICT(guild_id) DO UPDATE SET content=excluded.content, generated_date=excluded.generated_date
                """,
                (str(guild_id), content, today),
            )
            await db.commit()

    # ========== BBS Features: News ==========
    async def add_news(self, guild_id: int, title: str, content: str, posted_by: int) -> int:
        """Add a news item. Returns news ID."""
        async with self.get_connection() as db:
            now = now_iso()
            cur = await db.execute(
                """
                INSERT INTO news_items (guild_id, title, content, posted_by, posted_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (str(guild_id), title, content, str(posted_by), now),
            )
            await db.commit()
            return int(cur.lastrowid)

    async def get_recent_news(self, guild_id: int, limit: int = 5) -> list[tuple[int, str, str, int, str]]:
        """Get recent news items. Returns list of (id, title, content, posted_by, posted_at)."""
        async with self.get_connection() as db:
            async with db.execute(
                """
                SELECT id, title, content, posted_by, posted_at
                FROM news_items
                WHERE guild_id = ?
                ORDER BY posted_at DESC
                LIMIT ?
                """,
                (str(guild_id), limit),
            ) as cur:
                rows = await cur.fetchall()
                return [(int(r[0]), str(r[1]), str(r[2]), int(r[3]), str(r[4])) for r in rows]

    async def get_news_item(self, news_id: int, *, guild_id: int) -> tuple[int, str, str, int, str] | None:
        """Get one of this server's news items. Returns (id, title, content,
        posted_by, posted_at), or None when the id is not this server's."""
        async with self.get_connection() as db:
            async with db.execute(
                "SELECT id, title, content, posted_by, posted_at FROM news_items WHERE id = ? AND guild_id = ?",
                (news_id, guild_id),
            ) as cur:
                row = await cur.fetchone()
                return (int(row[0]), str(row[1]), str(row[2]), int(row[3]), str(row[4])) if row else None

    async def update_news(self, news_id: int, title: str, content: str, *, guild_id: int) -> bool:
        """Update one of this server's news items. Returns True if it changed one."""
        async with self.get_connection() as db:
            cur = await db.execute(
                """
                UPDATE news_items
                SET title = ?, content = ?
                WHERE id = ? AND guild_id = ?
                """,
                (title, content, news_id, guild_id),
            )
            await db.commit()
            return cur.rowcount > 0

    async def delete_news(self, news_id: int, *, guild_id: int) -> bool:
        """Delete one of this server's news items. Returns True if it deleted one."""
        async with self.get_connection() as db:
            cur = await db.execute(
                "DELETE FROM news_items WHERE id = ? AND guild_id = ?",
                (news_id, guild_id),
            )
            await db.commit()
            return cur.rowcount > 0

    async def get_all_news(self, guild_id: int) -> list[tuple[int, str, str, int, str]]:
        """Get all news items for a guild. Returns list of (id, title, content, posted_by, posted_at)."""
        async with self.get_connection() as db:
            async with db.execute(
                """
                SELECT id, title, content, posted_by, posted_at
                FROM news_items
                WHERE guild_id = ?
                ORDER BY posted_at DESC
                """,
                (str(guild_id),),
            ) as cur:
                rows = await cur.fetchall()
                return [(int(r[0]), str(r[1]), str(r[2]), int(r[3]), str(r[4])) for r in rows]

    # ========== BBS Features: Fortune Cache ==========
    async def get_todays_fortune(self, user_id: int, guild_id: int) -> str | None:
        """Get today's fortune for a specific user in a guild if it exists."""
        async with self.get_connection() as db:
            today = utcnow().date().isoformat()
            async with db.execute(
                "SELECT fortune_text FROM fortune_cache WHERE user_id = ? AND guild_id = ? AND DATE(created_at) = ?",
                (str(user_id), str(guild_id), today),
            ) as cur:
                row = await cur.fetchone()
                return str(row[0]) if row else None

    async def set_todays_fortune(self, user_id: int, guild_id: int, fortune_text: str):
        """Set today's fortune for a specific user in a guild."""
        async with self.get_connection() as db:
            now = now_iso()
            await db.execute(
                "INSERT INTO fortune_cache (user_id, guild_id, fortune_text, created_at) VALUES (?, ?, ?, ?)",
                (str(user_id), str(guild_id), fortune_text, now),
            )
            await db.commit()

    # ========== BBS Features: Board Subscriptions ==========
    async def subscribe_to_board(self, user_id: int, guild_id: int, channel_id: int):
        """Subscribe user to board notifications."""
        async with self.get_connection() as db:
            now = now_iso()
            await db.execute(
                """
                INSERT INTO board_subscriptions (user_id, guild_id, channel_id, subscribed_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(user_id, guild_id, channel_id) DO NOTHING
                """,
                (str(user_id), str(guild_id), str(channel_id), now),
            )
            await db.commit()

    async def unsubscribe_from_board(self, user_id: int, guild_id: int, channel_id: int):
        """Unsubscribe user from board notifications."""
        async with self.get_connection() as db:
            await db.execute(
                "DELETE FROM board_subscriptions WHERE user_id = ? AND guild_id = ? AND channel_id = ?",
                (str(user_id), str(guild_id), str(channel_id)),
            )
            await db.commit()

    async def get_user_board_subscriptions(self, user_id: int, guild_id: int) -> list[int]:
        """Get list of channel IDs user is subscribed to."""
        async with self.get_connection() as db:
            async with db.execute(
                "SELECT channel_id FROM board_subscriptions WHERE user_id = ? AND guild_id = ?",
                (str(user_id), str(guild_id)),
            ) as cur:
                rows = await cur.fetchall()
                return [int(r[0]) for r in rows]

    async def get_board_subscribers(self, guild_id: int, channel_id: int) -> list[int]:
        """Get list of user IDs subscribed to a board."""
        async with self.get_connection() as db:
            async with db.execute(
                "SELECT user_id FROM board_subscriptions WHERE guild_id = ? AND channel_id = ?",
                (str(guild_id), str(channel_id)),
            ) as cur:
                rows = await cur.fetchall()
                return [int(r[0]) for r in rows]

            return cur.rowcount > 0

    # -------------------- BBS Stats & Leaderboard --------------------
    async def record_bbs_stat(self, user_id: int, guild_id: int | None, channel_id: int | None, command: str, bot_name: str | None = "ChatMaster"):
        """Record a command usage statistic."""
        async with self.get_connection() as db:
            now = now_iso()
            gid = str(guild_id) if guild_id is not None else None
            cid = str(channel_id) if channel_id is not None else None
            await db.execute(
                "INSERT INTO bbs_stats(user_id, guild_id, channel_id, command, bot_name, timestamp) VALUES (?, ?, ?, ?, ?, ?)",
                (str(user_id), gid, cid, command, bot_name, now)
            )
            await db.commit()

    async def get_bbs_leaderboard_users(
        self,
        guild_id: int | None,
        limit: int = 10,
        exclude_user_ids: list[int] | None = None
    ) -> list[tuple[int, int]]:
        """Get top users by command count. Returns [(user_id, count)].

        Args:
            guild_id: Guild ID (None for global)
            limit: Max results
            exclude_user_ids: User IDs to exclude (e.g., admins/mods)
        """
        async with self.get_connection() as db:
            gid = str(guild_id) if guild_id is not None else None
            where_parts = []
            params: list = []

            if gid:
                where_parts.append("guild_id = ?")
                params.append(gid)

            if exclude_user_ids:
                placeholders = ",".join("?" * len(exclude_user_ids))
                where_parts.append(f"user_id NOT IN ({placeholders})")
                params.extend([str(uid) for uid in exclude_user_ids])

            where_clause = f"WHERE {' AND '.join(where_parts)}" if where_parts else ""
            params.append(limit)

            sql = f"SELECT user_id, COUNT(*) as cnt FROM bbs_stats {where_clause} GROUP BY user_id ORDER BY cnt DESC LIMIT ?"
            async with db.execute(sql, params) as cur:
                rows = await cur.fetchall()
                return [(int(r[0]), int(r[1])) for r in rows]

    async def get_bbs_leaderboard_commands(self, guild_id: int | None, limit: int = 10) -> list[tuple[str, int]]:
        """Get top commands by usage. Returns [(command_name, count)]."""
        async with self.get_connection() as db:
            gid = str(guild_id) if guild_id is not None else None
            where_clause = "WHERE guild_id = ?" if gid else ""
            params = (gid,) if gid else ()
            sql = f"SELECT command, COUNT(*) as cnt FROM bbs_stats {where_clause} GROUP BY command ORDER BY cnt DESC LIMIT ?"
            async with db.execute(sql, params + (limit,)) as cur:
                rows = await cur.fetchall()
                return [(str(r[0]), int(r[1])) for r in rows]

    async def get_bbs_leaderboard_channels(self, guild_id: int | None, limit: int = 10) -> list[tuple[int, int]]:
        """Get top channels by usage. Returns [(channel_id, count)]."""
        async with self.get_connection() as db:
            gid = str(guild_id) if guild_id is not None else None
            where_clause = "WHERE guild_id = ?" if gid else ""
            params = (gid,) if gid else ()
            sql = f"SELECT channel_id, COUNT(*) as cnt FROM bbs_stats {where_clause} AND channel_id IS NOT NULL GROUP BY channel_id ORDER BY cnt DESC LIMIT ?"
            async with db.execute(sql, params + (limit,)) as cur:
                rows = await cur.fetchall()
                return [(int(r[0]), int(r[1])) for r in rows]

    async def get_bbs_leaderboard_bots(self, guild_id: int | None, limit: int = 10) -> list[tuple[str, int]]:
        """Get top bots by usage. Returns [(bot_name, count)]."""
        async with self.get_connection() as db:
            gid = str(guild_id) if guild_id is not None else None
            where_clause = "WHERE guild_id = ?" if gid else ""
            params = (gid,) if gid else ()
            sql = f"SELECT bot_name, COUNT(*) as cnt FROM bbs_stats {where_clause} AND bot_name IS NOT NULL GROUP BY bot_name ORDER BY cnt DESC LIMIT ?"
            async with db.execute(sql, params + (limit,)) as cur:
                rows = await cur.fetchall()
                return [(str(r[0]), int(r[1])) for r in rows]

    async def get_bbs_leaderboard_commands_with_users(
        self,
        guild_id: int | None,
        limit: int = 10,
        exclude_user_ids: list[int] | None = None
    ) -> list[tuple[str, int, int]]:
        """Get top commands with their top user. Returns [(command_name, count, top_user_id)]."""
        async with self.get_connection() as db:
            gid = str(guild_id) if guild_id is not None else None

            # Build WHERE clause with exclusion
            where_parts = []
            params: list = []
            if gid:
                where_parts.append("guild_id = ?")
                params.append(gid)
            if exclude_user_ids:
                placeholders = ",".join("?" * len(exclude_user_ids))
                where_parts.append(f"user_id NOT IN ({placeholders})")
                params.extend([str(uid) for uid in exclude_user_ids])

            where_clause = f"WHERE {' AND '.join(where_parts)}" if where_parts else ""

            # Get top commands (excluding admin/mod activity)
            sql = f"SELECT command, COUNT(*) as cnt FROM bbs_stats {where_clause} GROUP BY command ORDER BY cnt DESC LIMIT ?"
            async with db.execute(sql, params + [limit]) as cur:
                commands = await cur.fetchall()

            results = []
            for cmd, cnt in commands:
                # Get top user for this command (excluding admins/mods)
                user_where_parts = ["command = ?"]
                user_params: list = [cmd]
                if gid:
                    user_where_parts.insert(0, "guild_id = ?")
                    user_params.insert(0, gid)
                if exclude_user_ids:
                    placeholders = ",".join("?" * len(exclude_user_ids))
                    user_where_parts.append(f"user_id NOT IN ({placeholders})")
                    user_params.extend([str(uid) for uid in exclude_user_ids])

                user_sql = f"SELECT user_id, COUNT(*) as ucnt FROM bbs_stats WHERE {' AND '.join(user_where_parts)} GROUP BY user_id ORDER BY ucnt DESC LIMIT 1"
                async with db.execute(user_sql, user_params) as cur:
                    row = await cur.fetchone()
                    top_user = int(row[0]) if row else 0
                results.append((str(cmd), int(cnt), top_user))
            return results

    async def get_bbs_leaderboard_channels_with_users(
        self,
        guild_id: int | None,
        limit: int = 10,
        exclude_user_ids: list[int] | None = None
    ) -> list[tuple[int, int, int]]:
        """Get top channels with their top user. Returns [(channel_id, count, top_user_id)]."""
        async with self.get_connection() as db:
            gid = str(guild_id) if guild_id is not None else None

            # Build WHERE clause with exclusion
            where_parts = ["channel_id IS NOT NULL"]
            params: list = []
            if gid:
                where_parts.insert(0, "guild_id = ?")
                params.append(gid)
            if exclude_user_ids:
                placeholders = ",".join("?" * len(exclude_user_ids))
                where_parts.append(f"user_id NOT IN ({placeholders})")
                params.extend([str(uid) for uid in exclude_user_ids])

            where_clause = f"WHERE {' AND '.join(where_parts)}"

            # Get top channels (excluding admin/mod activity)
            sql = f"SELECT channel_id, COUNT(*) as cnt FROM bbs_stats {where_clause} GROUP BY channel_id ORDER BY cnt DESC LIMIT ?"
            async with db.execute(sql, params + [limit]) as cur:
                channels = await cur.fetchall()

            results = []
            for cid, cnt in channels:
                # Get top user for this channel (excluding admins/mods)
                user_where_parts = ["channel_id = ?"]
                user_params: list = [cid]
                if gid:
                    user_where_parts.insert(0, "guild_id = ?")
                    user_params.insert(0, gid)
                if exclude_user_ids:
                    placeholders = ",".join("?" * len(exclude_user_ids))
                    user_where_parts.append(f"user_id NOT IN ({placeholders})")
                    user_params.extend([str(uid) for uid in exclude_user_ids])

                user_sql = f"SELECT user_id, COUNT(*) as ucnt FROM bbs_stats WHERE {' AND '.join(user_where_parts)} GROUP BY user_id ORDER BY ucnt DESC LIMIT 1"
                async with db.execute(user_sql, user_params) as cur:
                    row = await cur.fetchone()
                    top_user = int(row[0]) if row else 0
                results.append((int(cid), int(cnt), top_user))
            return results

    async def get_bbs_leaderboard_bots_with_users(
        self,
        guild_id: int | None,
        limit: int = 10,
        exclude_user_ids: list[int] | None = None
    ) -> list[tuple[str, int, int]]:
        """Get top bots with their top user. Returns [(bot_name, count, top_user_id)]."""
        async with self.get_connection() as db:
            gid = str(guild_id) if guild_id is not None else None

            # Build WHERE clause with exclusion
            where_parts = ["bot_name IS NOT NULL"]
            params: list = []
            if gid:
                where_parts.insert(0, "guild_id = ?")
                params.append(gid)
            if exclude_user_ids:
                placeholders = ",".join("?" * len(exclude_user_ids))
                where_parts.append(f"user_id NOT IN ({placeholders})")
                params.extend([str(uid) for uid in exclude_user_ids])

            where_clause = f"WHERE {' AND '.join(where_parts)}"

            # Get top bots (excluding admin/mod activity)
            sql = f"SELECT bot_name, COUNT(*) as cnt FROM bbs_stats {where_clause} GROUP BY bot_name ORDER BY cnt DESC LIMIT ?"
            async with db.execute(sql, params + [limit]) as cur:
                bots = await cur.fetchall()

            results = []
            for bot, cnt in bots:
                # Get top user for this bot (excluding admins/mods)
                user_where_parts = ["bot_name = ?"]
                user_params: list = [bot]
                if gid:
                    user_where_parts.insert(0, "guild_id = ?")
                    user_params.insert(0, gid)
                if exclude_user_ids:
                    placeholders = ",".join("?" * len(exclude_user_ids))
                    user_where_parts.append(f"user_id NOT IN ({placeholders})")
                    user_params.extend([str(uid) for uid in exclude_user_ids])

                user_sql = f"SELECT user_id, COUNT(*) as ucnt FROM bbs_stats WHERE {' AND '.join(user_where_parts)} GROUP BY user_id ORDER BY ucnt DESC LIMIT 1"
                async with db.execute(user_sql, user_params) as cur:
                    row = await cur.fetchone()
                    top_user = int(row[0]) if row else 0
                results.append((str(bot), int(cnt), top_user))
            return results

    async def get_bbs_user_rank(self, guild_id: int | None, user_id: int) -> tuple[int, int]:
        """Get user's rank and command count. Returns (rank, count). Rank is 0 if not found."""
        async with self.get_connection() as db:
            gid = str(guild_id) if guild_id is not None else None
            uid = str(user_id)
            where_clause = "WHERE guild_id = ?" if gid else ""
            params = (gid,) if gid else ()

            # Get all users ranked
            sql = f"SELECT user_id, COUNT(*) as cnt FROM bbs_stats {where_clause} GROUP BY user_id ORDER BY cnt DESC"
            async with db.execute(sql, params) as cur:
                rows = await cur.fetchall()

            for rank, (rid, cnt) in enumerate(rows, 1):
                if str(rid) == uid:
                    return (rank, int(cnt))
            return (0, 0)

    # -------------------- User Options --------------------
    async def set_user_option(self, user_id: int, option_key: str, option_value: str, guild_id: int | None = None):
        """Set a user option (per-guild or global if guild_id is None)."""
        async with self.get_connection() as db:
            gid = str(guild_id) if guild_id is not None else ""
            await db.execute(
                """INSERT INTO user_options(user_id, guild_id, option_key, option_value, updated_at)
                   VALUES (?, ?, ?, ?, ?)
                   ON CONFLICT(user_id, guild_id, option_key)
                   DO UPDATE SET option_value = excluded.option_value, updated_at = excluded.updated_at""",
                (str(user_id), gid, option_key, option_value, now_iso())
            )
            await db.commit()

    async def get_user_option(self, user_id: int, option_key: str, guild_id: int | None = None) -> str | None:
        """Get a user option. Returns None if not set."""
        async with self.get_connection() as db:
            gid = str(guild_id) if guild_id is not None else ""
            async with db.execute(
                "SELECT option_value FROM user_options WHERE user_id = ? AND guild_id = ? AND option_key = ?",
                (str(user_id), gid, option_key)
            ) as cur:
                row = await cur.fetchone()
                return row[0] if row else None

    async def get_user_options(self, user_id: int, guild_id: int | None = None) -> dict[str, str]:
        """Get all user options as a dict."""
        async with self.get_connection() as db:
            gid = str(guild_id) if guild_id is not None else ""
            async with db.execute(
                "SELECT option_key, option_value FROM user_options WHERE user_id = ? AND guild_id = ?",
                (str(user_id), gid)
            ) as cur:
                rows = await cur.fetchall()
                return {r[0]: r[1] for r in rows}

    async def delete_user_option(self, user_id: int, option_key: str, guild_id: int | None = None) -> bool:
        """Delete a user option. Returns True if deleted."""
        async with self.get_connection() as db:
            gid = str(guild_id) if guild_id is not None else ""
            cur = await db.execute(
                "DELETE FROM user_options WHERE user_id = ? AND guild_id = ? AND option_key = ?",
                (str(user_id), gid, option_key)
            )
            await db.commit()
            return cur.rowcount > 0

    # -------------------- Contest System --------------------

    # Goal type constants
    GOAL_TYPE_TOTAL = "total"           # Traditional: most commands wins
    GOAL_TYPE_ALL_COMMANDS = "all"      # First to use all user-level commands
    GOAL_TYPE_GROUP = "group"           # First to use all commands in a specific group
    GOAL_TYPE_FIRST_COUNT = "count"     # First to reach N total commands

    async def create_contest(
        self,
        guild_id: int,
        title: str,
        description: str,
        start_date: str,
        end_date: str | None,
        created_by: int,
        prizes: str | None = None,
        goal_type: str | None = None,
        goal_target: str | None = None
    ) -> int:
        async with self.get_connection() as db:
            now = now_iso()
            cur = await db.execute(
                "INSERT INTO contest_events(guild_id, title, description, start_date, end_date, prizes, created_by, created_at, goal_type, goal_target) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (str(guild_id), title, description, start_date, end_date, prizes, str(created_by), now, goal_type, goal_target)
            )
            await db.commit()
            return int(cur.lastrowid)

    async def get_active_contests(self, guild_id: int | None) -> list[tuple[int, str, str, str, str | None, str | None, str | None, str | None]]:
        """Get active contests. Returns [(id, title, description, start_date, end_date, prizes, goal_type, goal_target)].

        Sorted by end_date ascending (soonest ending first), with NULL end_dates (BBS Quests) last.
        """
        async with self.get_connection() as db:
            gid = str(guild_id) if guild_id is not None else None
            now = now_iso()
            where = "is_active = 1 AND (end_date IS NULL OR end_date > ?)"
            params = [now]
            if gid:
                where += " AND guild_id = ?"
                params.append(gid)

            # Sort by: end_date IS NULL (0 for dates, 1 for NULL) then by end_date ASC
            # This puts timed contests first (by end date), then BBS Quests (NULL) last
            sql = f"SELECT id, title, description, start_date, end_date, prizes, goal_type, goal_target FROM contest_events WHERE {where} ORDER BY (end_date IS NULL), end_date ASC, start_date DESC"
            async with db.execute(sql, params) as cur:
                rows = await cur.fetchall()
                return [(int(r[0]), str(r[1]), str(r[2]), str(r[3]), r[4], r[5], r[6], r[7]) for r in rows]

    async def get_contest(self, contest_id: int) -> tuple[int, str, str, str, str, str | None, str | None, bool, str, str, str | None, str | None, str | None, str | None] | None:
        """Get full contest details.

        Returns (id, guild_id, title, description, start_date, end_date, prizes, is_active,
                 created_by, created_at, goal_type, goal_target, winner_id, completed_at).
        """
        async with self.get_connection() as db:
            async with db.execute(
                "SELECT id, guild_id, title, description, start_date, end_date, prizes, is_active, "
                "created_by, created_at, goal_type, goal_target, winner_id, completed_at FROM contest_events WHERE id = ?",
                (contest_id,)
            ) as cur:
                row = await cur.fetchone()
                if not row:
                    return None
                return (
                    int(row[0]), str(row[1]), str(row[2]), str(row[3]), str(row[4]),
                    row[5], row[6], bool(row[7]), str(row[8]), str(row[9]),
                    row[10], row[11], row[12], row[13]
                )

    async def update_contest(self, contest_id: int, title: str | None = None, description: str | None = None, end_date: str | None = None, prizes: str | None = None) -> bool:
        """Update contest fields. Only non-None fields are updated. Returns True if contest exists."""
        async with self.get_connection() as db:
            # Build dynamic update
            updates = []
            params = []
            if title is not None:
                updates.append("title = ?")
                params.append(title)
            if description is not None:
                updates.append("description = ?")
                params.append(description)
            if end_date is not None:
                updates.append("end_date = ?")
                params.append(end_date if end_date != "" else None)
            if prizes is not None:
                updates.append("prizes = ?")
                params.append(prizes if prizes != "" else None)

            if not updates:
                return True  # Nothing to update

            params.append(contest_id)
            sql = f"UPDATE contest_events SET {', '.join(updates)} WHERE id = ?"
            cur = await db.execute(sql, params)
            await db.commit()
            return cur.rowcount > 0

    async def update_contest_status(self, contest_id: int, is_active: bool):
        async with self.get_connection() as db:
            await db.execute(
                "UPDATE contest_events SET is_active = ? WHERE id = ?",
                (1 if is_active else 0, contest_id)
            )
            await db.commit()

    async def get_contest_by_title(self, guild_id: int, title: str) -> tuple[int, str, str, str, str, str | None, str | None, bool, str, str, str | None, str | None, str | None, str | None] | None:
        """Get contest by title (case-insensitive). Returns same tuple as get_contest."""
        async with self.get_connection() as db:
            async with db.execute(
                "SELECT id, guild_id, title, description, start_date, end_date, prizes, is_active, "
                "created_by, created_at, goal_type, goal_target, winner_id, completed_at "
                "FROM contest_events WHERE guild_id = ? AND LOWER(title) = LOWER(?) ORDER BY created_at DESC LIMIT 1",
                (str(guild_id), title)
            ) as cur:
                row = await cur.fetchone()
                if not row:
                    return None
                return (
                    int(row[0]), str(row[1]), str(row[2]), str(row[3]), str(row[4]),
                    row[5], row[6], bool(row[7]), str(row[8]), str(row[9]),
                    row[10], row[11], row[12], row[13]
                )

    async def resolve_contest(self, guild_id: int, ref: str, *, prefer_id: bool = False) -> tuple[int, str, str, str, str, str | None, str | None, bool, str, str, str | None, str | None, str | None, str | None] | None:
        """Find one of this guild's contests from what a user typed or picked.

        Accepts a title, an ID ("2" or "#2"), or the label the autocomplete
        list shows ("Title (#2)"): Discord sends that label as typed text when
        the entry is not picked from the list. An ID only matches a contest
        of this guild. Returns the same tuple as get_contest, or None.

        Order, first match wins:
        1. "#N" as an ID: the value the autocomplete list sends for a picked
           entry, so a pick always names its own contest. With ``prefer_id``
           a bare number too (contest_view, whose list names IDs);
        2. the text as typed as an exact title, then with outer spaces removed;
        3. a label's ID, then the label's title part;
        4. a bare number as an ID.
        """
        raw = ref or ""
        text = raw.strip()
        if not text:
            return None

        async def by_id(number: str):
            # SQLite holds signed 64-bit integers; anything larger is no ID.
            if not number.isascii() or not number.isdigit() or len(number) > 19:
                return None
            if int(number) > 2**63 - 1:
                return None
            row = await self.get_contest(int(number))
            # get_contest is not guild-scoped: never hand back another guild's.
            return row if row and row[1] == str(guild_id) else None

        if text.startswith("#") or prefer_id:
            found = await by_id(text.removeprefix("#"))
            if found:
                return found

        for title in dict.fromkeys((raw, text)):
            found = await self.get_contest_by_title(guild_id, title)
            if found:
                return found

        label = re.fullmatch(r"(.*\S)\s*\(#(\d+)\)", text, flags=re.DOTALL)
        if label:
            return await by_id(label.group(2)) or await self.get_contest_by_title(guild_id, label.group(1))
        return await by_id(text)

    async def get_all_contests_for_guild(self, guild_id: int, active_only: bool = True) -> list[tuple[int, str, bool]]:
        """Get all contests for autocomplete. Returns [(id, title, is_active)]."""
        async with self.get_connection() as db:
            where = "WHERE guild_id = ?" if not active_only else "WHERE guild_id = ? AND is_active = 1"
            async with db.execute(
                f"SELECT id, title, is_active FROM contest_events {where} ORDER BY created_at DESC",
                (str(guild_id),)
            ) as cur:
                rows = await cur.fetchall()
                return [(int(r[0]), str(r[1]), bool(r[2])) for r in rows]

    async def get_contest_winners(
        self,
        guild_id: int,
        start_date: str,
        end_date: str,
        exclude_user_ids: list[int] | None = None,
        limit: int = 10,
        exclude_mod_admin_commands: bool = True
    ) -> list[tuple[int, int]]:
        """Get top users by command count within date range.

        Args:
            guild_id: Guild ID
            start_date: Start date (YYYY-MM-DD), inclusive from 00:00:00
            end_date: End date (YYYY-MM-DD), inclusive until 23:59:59
            exclude_user_ids: User IDs to exclude (admins/mods)
            limit: Max number of results
            exclude_mod_admin_commands: Exclude mod/admin-only commands from count

        Returns:
            [(user_id, count)] sorted by count descending
        """
        async with self.get_connection() as db:
            gid = str(guild_id)
            # Make dates inclusive: start at 00:00:00, end at 23:59:59
            start_ts = f"{start_date[:10]}T00:00:00"
            end_ts = f"{end_date[:10]}T23:59:59"

            # Build exclusion clauses
            exclude_clause = ""
            params: list = [gid, start_ts, end_ts]
            if exclude_user_ids:
                placeholders = ",".join("?" * len(exclude_user_ids))
                exclude_clause = f" AND user_id NOT IN ({placeholders})"
                params.extend([str(uid) for uid in exclude_user_ids])

            # Exclude mod/admin-only commands from contest stats
            if exclude_mod_admin_commands and MOD_ADMIN_ONLY_COMMANDS:
                cmd_placeholders = ",".join("?" * len(MOD_ADMIN_ONLY_COMMANDS))
                exclude_clause += f" AND command NOT IN ({cmd_placeholders})"
                params.extend(list(MOD_ADMIN_ONLY_COMMANDS))

            params.append(limit)
            sql = f"""
                SELECT user_id, COUNT(*) as cnt
                FROM bbs_stats
                WHERE guild_id = ? AND timestamp >= ? AND timestamp <= ?{exclude_clause}
                GROUP BY user_id
                ORDER BY cnt DESC
                LIMIT ?
            """
            async with db.execute(sql, params) as cur:
                rows = await cur.fetchall()
                return [(int(r[0]), int(r[1])) for r in rows]

    async def get_user_contest_standing(
        self,
        guild_id: int,
        user_id: int,
        start_date: str,
        end_date: str,
        exclude_user_ids: list[int] | None = None,
        exclude_mod_admin_commands: bool = True
    ) -> dict | None:
        """Get a user's standing in a contest (rank, count, gap to next).

        Args:
            guild_id: Guild ID
            user_id: User to get standing for
            start_date: Start date (YYYY-MM-DD), inclusive
            end_date: End date (YYYY-MM-DD), inclusive
            exclude_user_ids: User IDs to exclude from rankings (admins/mods)
            exclude_mod_admin_commands: Exclude mod/admin-only commands from count

        Returns:
            dict with rank, command_count, total_participants, gap_to_next, next_rank_user_id
            or None if user has no commands in the period
        """
        async with self.get_connection() as db:
            gid = str(guild_id)
            uid = str(user_id)
            start_ts = f"{start_date[:10]}T00:00:00"
            end_ts = f"{end_date[:10]}T23:59:59"

            # Build exclusion clause
            exclude_clause = ""
            params: list = [gid, start_ts, end_ts]
            if exclude_user_ids:
                placeholders = ",".join("?" * len(exclude_user_ids))
                exclude_clause = f" AND user_id NOT IN ({placeholders})"
                params.extend([str(eid) for eid in exclude_user_ids])

            # Exclude mod/admin-only commands from contest stats
            if exclude_mod_admin_commands and MOD_ADMIN_ONLY_COMMANDS:
                cmd_placeholders = ",".join("?" * len(MOD_ADMIN_ONLY_COMMANDS))
                exclude_clause += f" AND command NOT IN ({cmd_placeholders})"
                params.extend(list(MOD_ADMIN_ONLY_COMMANDS))

            # Get all participants ranked
            sql = f"""
                SELECT user_id, COUNT(*) as cnt
                FROM bbs_stats
                WHERE guild_id = ? AND timestamp >= ? AND timestamp <= ?{exclude_clause}
                GROUP BY user_id
                ORDER BY cnt DESC
            """
            async with db.execute(sql, params) as cur:
                rows = await cur.fetchall()

            if not rows:
                return None

            # Find user's position
            standings = [(r[0], int(r[1])) for r in rows]
            user_rank = None
            user_count = 0
            for i, (sid, cnt) in enumerate(standings, 1):
                if sid == uid:
                    user_rank = i
                    user_count = cnt
                    break

            if user_rank is None:
                # User has no commands in this period
                return {
                    "rank": len(standings) + 1,
                    "command_count": 0,
                    "total_participants": len(standings),
                    "gap_to_next": standings[-1][1] if standings else 0,
                    "next_rank_user_id": None,
                    "is_participating": False
                }

            # Find gap to next rank (person ahead)
            gap_to_next = None
            next_rank_user_id = None
            if user_rank > 1:
                next_rank_user_id = int(standings[user_rank - 2][0])
                gap_to_next = standings[user_rank - 2][1] - user_count

            return {
                "rank": user_rank,
                "command_count": user_count,
                "total_participants": len(standings),
                "gap_to_next": gap_to_next,
                "next_rank_user_id": next_rank_user_id,
                "is_participating": True
            }

    async def get_all_contest_standings(
        self,
        guild_id: int,
        start_date: str,
        end_date: str,
        exclude_user_ids: list[int] | None = None,
        limit: int | None = None,
        exclude_mod_admin_commands: bool = True
    ) -> list[tuple[int, int, int]]:
        """Get all participants in a contest with their ranks.

        Args:
            guild_id: Guild ID
            start_date: Start date (YYYY-MM-DD), inclusive
            end_date: End date (YYYY-MM-DD), inclusive
            exclude_user_ids: User IDs to exclude (admins/mods)
            limit: Max results (None for all)
            exclude_mod_admin_commands: Exclude mod/admin-only commands from count

        Returns:
            [(user_id, command_count, rank)] sorted by rank ascending
        """
        async with self.get_connection() as db:
            gid = str(guild_id)
            start_ts = f"{start_date[:10]}T00:00:00"
            end_ts = f"{end_date[:10]}T23:59:59"

            exclude_clause = ""
            params: list = [gid, start_ts, end_ts]
            if exclude_user_ids:
                placeholders = ",".join("?" * len(exclude_user_ids))
                exclude_clause = f" AND user_id NOT IN ({placeholders})"
                params.extend([str(eid) for eid in exclude_user_ids])

            # Exclude mod/admin-only commands from contest stats
            if exclude_mod_admin_commands and MOD_ADMIN_ONLY_COMMANDS:
                cmd_placeholders = ",".join("?" * len(MOD_ADMIN_ONLY_COMMANDS))
                exclude_clause += f" AND command NOT IN ({cmd_placeholders})"
                params.extend(list(MOD_ADMIN_ONLY_COMMANDS))

            sql = f"""
                SELECT user_id, COUNT(*) as cnt
                FROM bbs_stats
                WHERE guild_id = ? AND timestamp >= ? AND timestamp <= ?{exclude_clause}
                GROUP BY user_id
                ORDER BY cnt DESC
            """
            if limit:
                sql += f" LIMIT {limit}"

            async with db.execute(sql, params) as cur:
                rows = await cur.fetchall()

            # Add rank to each result
            return [(int(r[0]), int(r[1]), i) for i, r in enumerate(rows, 1)]

    # -------------------- Goal-Based Contest Functions --------------------

    def get_user_commands_in_group(self, group_name: str) -> set[str]:
        """Get the set of command names in a specific group (user-level only)."""
        group_commands = COMMAND_GROUPS.get(group_name, [])
        # Filter out mod/admin-only commands
        return {cmd for cmd in group_commands if cmd not in MOD_ADMIN_ONLY_COMMANDS}

    def get_all_user_commands(self) -> set[str]:
        """Get all user-level commands (excluding mod/admin-only)."""
        all_commands = set()
        for group_cmds in COMMAND_GROUPS.values():
            for cmd in group_cmds:
                if cmd not in MOD_ADMIN_ONLY_COMMANDS:
                    all_commands.add(cmd)
        return all_commands

    async def get_user_unique_commands(
        self,
        guild_id: int,
        user_id: int,
        start_date: str,
        end_date: str | None = None
    ) -> set[str]:
        """Get the set of unique commands a user has used in a date range."""
        async with self.get_connection() as db:
            gid = str(guild_id)
            uid = str(user_id)
            start_ts = f"{start_date[:10]}T00:00:00"

            params: list = [uid, gid, start_ts]
            end_clause = ""
            if end_date:
                end_ts = f"{end_date[:10]}T23:59:59"
                end_clause = " AND timestamp <= ?"
                params.append(end_ts)

            sql = f"""
                SELECT DISTINCT command
                FROM bbs_stats
                WHERE user_id = ? AND guild_id = ? AND timestamp >= ?{end_clause}
            """
            async with db.execute(sql, params) as cur:
                rows = await cur.fetchall()
                return {r[0] for r in rows}

    async def check_goal_achieved(
        self,
        guild_id: int,
        user_id: int,
        goal_type: str,
        goal_target: str | None,
        start_date: str,
        end_date: str | None = None
    ) -> bool:
        """Check if a user has achieved a contest goal.

        Args:
            guild_id: Guild ID
            user_id: User ID
            goal_type: One of 'all', 'group', 'count'
            goal_target: Group name for 'group', count for 'count', None for 'all'
            start_date: Start date of contest
            end_date: End date (or None for open-ended)

        Returns:
            True if goal achieved, False otherwise
        """
        if goal_type == self.GOAL_TYPE_ALL_COMMANDS:
            # First to use all user-level commands
            required = self.get_all_user_commands()
            used = await self.get_user_unique_commands(guild_id, user_id, start_date, end_date)
            return required.issubset(used)

        elif goal_type == self.GOAL_TYPE_GROUP:
            # First to use all commands in a group
            if not goal_target:
                return False
            required = self.get_user_commands_in_group(goal_target)
            if not required:
                return False
            used = await self.get_user_unique_commands(guild_id, user_id, start_date, end_date)
            return required.issubset(used)

        elif goal_type == self.GOAL_TYPE_FIRST_COUNT:
            # First to reach N total commands
            if not goal_target:
                return False
            try:
                target_count = int(goal_target)
            except ValueError:
                return False

            async with self.get_connection() as db:
                gid = str(guild_id)
                uid = str(user_id)
                start_ts = f"{start_date[:10]}T00:00:00"
                params: list = [uid, gid, start_ts]

                end_clause = ""
                if end_date:
                    end_ts = f"{end_date[:10]}T23:59:59"
                    end_clause = " AND timestamp <= ?"
                    params.append(end_ts)

                sql = f"""
                    SELECT COUNT(*) FROM bbs_stats
                    WHERE user_id = ? AND guild_id = ? AND timestamp >= ?{end_clause}
                """
                async with db.execute(sql, params) as cur:
                    row = await cur.fetchone()
                    return row[0] >= target_count if row else False

        return False

    async def get_goal_progress(
        self,
        guild_id: int,
        user_id: int,
        goal_type: str,
        goal_target: str | None,
        start_date: str,
        end_date: str | None = None
    ) -> dict:
        """Get user's progress toward a contest goal.

        Returns dict with: completed, required, missing (commands), progress_pct
        """
        if goal_type == self.GOAL_TYPE_ALL_COMMANDS:
            required = self.get_all_user_commands()
            used = await self.get_user_unique_commands(guild_id, user_id, start_date, end_date)
            missing = required - used
            return {
                "completed": len(used & required),
                "required": len(required),
                "missing": sorted(missing),
                "progress_pct": round(len(used & required) / len(required) * 100, 1) if required else 100,
                "goal_description": "Use all user-level commands"
            }

        elif goal_type == self.GOAL_TYPE_GROUP:
            if not goal_target:
                return {"completed": 0, "required": 0, "missing": [], "progress_pct": 0, "goal_description": "Invalid group"}
            required = self.get_user_commands_in_group(goal_target)
            if not required:
                return {"completed": 0, "required": 0, "missing": [], "progress_pct": 0, "goal_description": f"Unknown group: {goal_target}"}
            used = await self.get_user_unique_commands(guild_id, user_id, start_date, end_date)
            missing = required - used
            return {
                "completed": len(used & required),
                "required": len(required),
                "missing": sorted(missing),
                "progress_pct": round(len(used & required) / len(required) * 100, 1) if required else 100,
                "goal_description": f"Use all {goal_target} commands"
            }

        elif goal_type == self.GOAL_TYPE_FIRST_COUNT:
            if not goal_target:
                return {"completed": 0, "required": 0, "missing": [], "progress_pct": 0, "goal_description": "Invalid count"}
            try:
                target_count = int(goal_target)
            except ValueError:
                return {"completed": 0, "required": target_count, "missing": [], "progress_pct": 0, "goal_description": "Invalid count target"}

            async with self.get_connection() as db:
                gid = str(guild_id)
                uid = str(user_id)
                start_ts = f"{start_date[:10]}T00:00:00"
                params: list = [uid, gid, start_ts]

                end_clause = ""
                if end_date:
                    end_ts = f"{end_date[:10]}T23:59:59"
                    end_clause = " AND timestamp <= ?"
                    params.append(end_ts)

                sql = f"SELECT COUNT(*) FROM bbs_stats WHERE user_id = ? AND guild_id = ? AND timestamp >= ?{end_clause}"
                async with db.execute(sql, params) as cur:
                    row = await cur.fetchone()
                    current = row[0] if row else 0
                    return {
                        "completed": current,
                        "required": target_count,
                        "missing": [],
                        "progress_pct": round(current / target_count * 100, 1) if target_count else 100,
                        "goal_description": f"Use {target_count} commands"
                    }

        return {"completed": 0, "required": 0, "missing": [], "progress_pct": 0, "goal_description": "Traditional contest"}

    async def complete_goal_contest(
        self,
        contest_id: int,
        winner_id: int
    ) -> bool:
        """Mark a goal-based contest as completed with a winner."""
        async with self.get_connection() as db:
            now = now_iso()
            cur = await db.execute(
                "UPDATE contest_events SET is_active = 0, winner_id = ?, completed_at = ? WHERE id = ? AND is_active = 1",
                (str(winner_id), now, contest_id)
            )
            await db.commit()
            return cur.rowcount > 0

    async def get_active_goal_contests(self, guild_id: int) -> list[tuple]:
        """Get active goal-based contests for checking completion.

        Returns [(id, title, start_date, end_date, goal_type, goal_target)].
        """
        async with self.get_connection() as db:
            gid = str(guild_id)
            now = now_iso()
            sql = """
                SELECT id, title, start_date, end_date, goal_type, goal_target
                FROM contest_events
                WHERE guild_id = ? AND is_active = 1 AND goal_type IS NOT NULL
                  AND (end_date IS NULL OR end_date > ?)
            """
            async with db.execute(sql, (gid, now)) as cur:
                rows = await cur.fetchall()
                return [(int(r[0]), r[1], r[2], r[3], r[4], r[5]) for r in rows]

    # ═══════════════════════════════════════════════════════════════════════
    # STREAKS & ACHIEVEMENTS
    # ═══════════════════════════════════════════════════════════════════════

    async def update_user_streak(
        self,
        user_id: int,
        guild_id: int
    ) -> dict:
        """Update user's streak based on today's activity.

        Returns dict with: current_streak, longest_streak, is_new_day, new_milestones
        """
        async with self.get_connection() as db:
            uid = str(user_id)
            gid = str(guild_id)
            today = utcnow().strftime("%Y-%m-%d")
            now = now_iso()

            # Get current streak data
            async with db.execute(
                "SELECT current_streak, longest_streak, last_active_date, total_active_days FROM user_streaks WHERE user_id = ? AND guild_id = ?",
                (uid, gid)
            ) as cur:
                row = await cur.fetchone()

            if row:
                current, longest, last_date, total_days = row
                current = current or 0
                longest = longest or 0
                total_days = total_days or 0
            else:
                current, longest, last_date, total_days = 0, 0, None, 0

            is_new_day = last_date != today
            new_milestones = []

            if is_new_day:
                if last_date:
                    # Check if yesterday
                    try:
                        last_dt = datetime.strptime(last_date, "%Y-%m-%d")
                        today_dt = datetime.strptime(today, "%Y-%m-%d")
                        diff = (today_dt - last_dt).days
                        if diff == 1:
                            # Consecutive day - extend streak
                            current += 1
                        elif diff > 1:
                            # Streak broken - reset
                            current = 1
                        # diff == 0 shouldn't happen since is_new_day
                    except ValueError:
                        current = 1
                else:
                    # First activity ever
                    current = 1

                total_days += 1

                # Update longest if needed
                if current > longest:
                    longest = current

                # Check for new milestones
                for milestone in STREAK_MILESTONES:
                    if current == milestone:
                        new_milestones.append(milestone)

                # Upsert streak data
                await db.execute(
                    """INSERT INTO user_streaks(user_id, guild_id, current_streak, longest_streak, last_active_date, total_active_days, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?)
                       ON CONFLICT(user_id, guild_id)
                       DO UPDATE SET current_streak = ?, longest_streak = ?, last_active_date = ?, total_active_days = ?, updated_at = ?""",
                    (uid, gid, current, longest, today, total_days, now,
                     current, longest, today, total_days, now)
                )
                await db.commit()

            return {
                "current_streak": current,
                "longest_streak": longest,
                "is_new_day": is_new_day,
                "new_milestones": new_milestones,
                "total_active_days": total_days
            }

    async def get_user_streak(self, user_id: int, guild_id: int) -> dict | None:
        """Get user's current streak data."""
        async with self.get_connection() as db:
            async with db.execute(
                "SELECT current_streak, longest_streak, last_active_date, total_active_days FROM user_streaks WHERE user_id = ? AND guild_id = ?",
                (str(user_id), str(guild_id))
            ) as cur:
                row = await cur.fetchone()
                if row:
                    return {
                        "current_streak": row[0] or 0,
                        "longest_streak": row[1] or 0,
                        "last_active_date": row[2],
                        "total_active_days": row[3] or 0
                    }
                return None

    async def get_streak_leaderboard(
        self,
        guild_id: int,
        limit: int = 10
    ) -> list[tuple[int, int, int]]:
        """Get top users by current streak.

        Returns: [(user_id, current_streak, longest_streak)]
        """
        async with self.get_connection() as db:
            async with db.execute(
                """SELECT user_id, current_streak, longest_streak FROM user_streaks
                   WHERE guild_id = ? AND current_streak > 0
                   ORDER BY current_streak DESC, longest_streak DESC
                   LIMIT ?""",
                (str(guild_id), limit)
            ) as cur:
                rows = await cur.fetchall()
                return [(int(r[0]), r[1], r[2]) for r in rows]

    async def award_achievement(
        self,
        user_id: int,
        guild_id: int,
        achievement_type: str,
        achievement_name: str,
        achievement_value: int | None = None
    ) -> bool:
        """Award an achievement to a user. Returns True if newly awarded, False if already had."""
        async with self.get_connection() as db:
            try:
                await db.execute(
                    """INSERT INTO user_achievements(user_id, guild_id, achievement_type, achievement_name, achievement_value, earned_at)
                       VALUES (?, ?, ?, ?, ?, ?)""",
                    (str(user_id), str(guild_id), achievement_type, achievement_name, achievement_value, now_iso())
                )
                await db.commit()
                return True
            except Exception:
                # Already exists (unique constraint)
                return False

    async def get_user_achievements(
        self,
        user_id: int,
        guild_id: int,
        achievement_type: str | None = None
    ) -> list[dict]:
        """Get user's achievements, optionally filtered by type."""
        async with self.get_connection() as db:
            if achievement_type:
                sql = "SELECT achievement_type, achievement_name, achievement_value, earned_at FROM user_achievements WHERE user_id = ? AND guild_id = ? AND achievement_type = ? ORDER BY earned_at DESC"
                params = (str(user_id), str(guild_id), achievement_type)
            else:
                sql = "SELECT achievement_type, achievement_name, achievement_value, earned_at FROM user_achievements WHERE user_id = ? AND guild_id = ? ORDER BY earned_at DESC"
                params = (str(user_id), str(guild_id))

            async with db.execute(sql, params) as cur:
                rows = await cur.fetchall()
                return [
                    {"type": r[0], "name": r[1], "value": r[2], "earned_at": r[3]}
                    for r in rows
                ]

    async def check_and_award_milestones(
        self,
        user_id: int,
        guild_id: int
    ) -> list[dict]:
        """Check user's command count and award any new milestone achievements.

        Returns list of newly awarded milestones.
        """
        async with self.get_connection() as db:
            # Get user's total command count
            async with db.execute(
                "SELECT COUNT(*) FROM bbs_stats WHERE user_id = ? AND guild_id = ?",
                (str(user_id), str(guild_id))
            ) as cur:
                row = await cur.fetchone()
                total_commands = row[0] if row else 0

            new_awards = []
            for threshold in MILESTONE_THRESHOLDS:
                if total_commands >= threshold:
                    if await self.award_achievement(
                        user_id, guild_id,
                        "milestone",
                        f"commands_{threshold}",
                        threshold
                    ):
                        new_awards.append({
                            "type": "milestone",
                            "name": f"commands_{threshold}",
                            "value": threshold,
                            "total": total_commands
                        })

            return new_awards

    # ═══════════════════════════════════════════════════════════════════════
    # CATEGORY LEADERBOARDS
    # ═══════════════════════════════════════════════════════════════════════

    async def get_category_leaderboard(
        self,
        guild_id: int,
        category: str,
        exclude_user_ids: list[int] | None = None,
        limit: int = 10
    ) -> list[tuple[int, int, int]]:
        """Get leaderboard for a specific command category.

        Args:
            guild_id: Guild ID
            category: Category name (from COMMAND_GROUPS)
            exclude_user_ids: User IDs to exclude
            limit: Max results

        Returns: [(user_id, command_count, rank)]
        """
        commands = COMMAND_GROUPS.get(category, [])
        if not commands:
            return []

        async with self.get_connection() as db:
            placeholders = ",".join("?" * len(commands))
            exclude_clause = ""
            params: list = [str(guild_id)] + commands

            if exclude_user_ids:
                exclude_placeholders = ",".join("?" * len(exclude_user_ids))
                exclude_clause = f" AND user_id NOT IN ({exclude_placeholders})"
                params.extend([str(uid) for uid in exclude_user_ids])

            params.append(limit)

            sql = f"""
                SELECT user_id, COUNT(*) as cnt
                FROM bbs_stats
                WHERE guild_id = ? AND command IN ({placeholders}){exclude_clause}
                GROUP BY user_id
                ORDER BY cnt DESC
                LIMIT ?
            """
            async with db.execute(sql, params) as cur:
                rows = await cur.fetchall()
                return [(int(r[0]), int(r[1]), i) for i, r in enumerate(rows, 1)]

    async def get_user_category_stats(
        self,
        user_id: int,
        guild_id: int
    ) -> dict[str, int]:
        """Get user's command count per category.

        Returns: {category_name: command_count}
        """
        async with self.get_connection() as db:
            result = {}
            for category, commands in COMMAND_GROUPS.items():
                placeholders = ",".join("?" * len(commands))
                async with db.execute(
                    f"SELECT COUNT(*) FROM bbs_stats WHERE user_id = ? AND guild_id = ? AND command IN ({placeholders})",
                    [str(user_id), str(guild_id)] + commands
                ) as cur:
                    row = await cur.fetchone()
                    result[category] = row[0] if row else 0
            return result

    async def get_category_masters(
        self,
        guild_id: int,
        exclude_user_ids: list[int] | None = None
    ) -> dict[str, tuple[int, int]]:
        """Get the top user for each category.

        Returns: {category_name: (user_id, count)}
        """
        result = {}
        for category in COMMAND_GROUPS.keys():
            leaders = await self.get_category_leaderboard(
                guild_id, category, exclude_user_ids, limit=1
            )
            if leaders:
                uid, count, _ = leaders[0]
                result[category] = (uid, count)
        return result

    # ═══════════════════════════════════════════════════════════════════════
    # RECURRING CONTESTS
    # ═══════════════════════════════════════════════════════════════════════

    async def create_recurring_contest(
        self,
        guild_id: int,
        title_template: str,
        description_template: str,
        frequency: str,
        created_by: int,
        prizes: str | None = None
    ) -> int:
        """Create a recurring contest configuration.

        Args:
            title_template: Template with {week}, {month}, {year} placeholders
            description_template: Template with placeholders
            frequency: 'weekly' or 'monthly'
            prizes: Optional prize description

        Returns: Recurring contest ID
        """
        async with self.get_connection() as db:
            now = now_iso()
            # Calculate next run based on frequency
            today = utcnow()
            if frequency == "weekly":
                # Next Monday
                days_until_monday = (7 - today.weekday()) % 7
                if days_until_monday == 0:
                    days_until_monday = 7
                next_run = (today + timedelta(days=days_until_monday)).strftime("%Y-%m-%d")
            else:  # monthly
                # First of next month
                if today.month == 12:
                    next_run = f"{today.year + 1}-01-01"
                else:
                    next_run = f"{today.year}-{today.month + 1:02d}-01"

            cur = await db.execute(
                """INSERT INTO recurring_contests(guild_id, title_template, description_template, frequency, prizes, next_run_at, created_by, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (str(guild_id), title_template, description_template, frequency, prizes, next_run, str(created_by), now)
            )
            await db.commit()
            return cur.lastrowid

    async def get_active_recurring_contests(self, guild_id: int) -> list[dict]:
        """Get all active recurring contests for a guild."""
        async with self.get_connection() as db:
            async with db.execute(
                """SELECT id, title_template, description_template, frequency, prizes, last_created_at, next_run_at
                   FROM recurring_contests WHERE guild_id = ? AND is_active = 1""",
                (str(guild_id),)
            ) as cur:
                rows = await cur.fetchall()
                return [
                    {
                        "id": r[0],
                        "title_template": r[1],
                        "description_template": r[2],
                        "frequency": r[3],
                        "prizes": r[4],
                        "last_created_at": r[5],
                        "next_run_at": r[6]
                    }
                    for r in rows
                ]

    async def get_due_recurring_contests(self) -> list[dict]:
        """Get all recurring contests that are due to run (next_run_at <= today)."""
        async with self.get_connection() as db:
            today = utcnow().strftime("%Y-%m-%d")
            async with db.execute(
                """SELECT id, guild_id, title_template, description_template, frequency, prizes, last_created_at
                   FROM recurring_contests WHERE is_active = 1 AND next_run_at <= ?""",
                (today,)
            ) as cur:
                rows = await cur.fetchall()
                return [
                    {
                        "id": r[0],
                        "guild_id": int(r[1]),
                        "title_template": r[2],
                        "description_template": r[3],
                        "frequency": r[4],
                        "prizes": r[5],
                        "last_created_at": r[6]
                    }
                    for r in rows
                ]

    async def update_recurring_contest_run(self, recurring_id: int, contest_id: int) -> None:
        """Update recurring contest after creating a new contest instance."""
        async with self.get_connection() as db:
            now = now_iso()
            today = utcnow()

            # Get frequency
            async with db.execute(
                "SELECT frequency FROM recurring_contests WHERE id = ?",
                (recurring_id,)
            ) as cur:
                row = await cur.fetchone()
                frequency = row[0] if row else "weekly"

            # Calculate next run
            if frequency == "weekly":
                next_run = (today + timedelta(days=7)).strftime("%Y-%m-%d")
            else:  # monthly
                if today.month == 12:
                    next_run = f"{today.year + 1}-01-01"
                else:
                    next_run = f"{today.year}-{today.month + 1:02d}-01"

            await db.execute(
                "UPDATE recurring_contests SET last_created_at = ?, next_run_at = ? WHERE id = ?",
                (now, next_run, recurring_id)
            )
            await db.commit()

    async def deactivate_recurring_contest(self, recurring_id: int) -> bool:
        """Deactivate a recurring contest."""
        async with self.get_connection() as db:
            cur = await db.execute(
                "UPDATE recurring_contests SET is_active = 0 WHERE id = ?",
                (recurring_id,)
            )
            await db.commit()
            return cur.rowcount > 0

    async def get_recurring_contest(self, recurring_id: int) -> dict | None:
        """Get a specific recurring contest."""
        async with self.get_connection() as db:
            async with db.execute(
                """SELECT id, guild_id, title_template, description_template, frequency, prizes,
                          is_active, last_created_at, next_run_at, created_by, created_at
                   FROM recurring_contests WHERE id = ?""",
                (recurring_id,)
            ) as cur:
                row = await cur.fetchone()
                if row:
                    return {
                        "id": row[0],
                        "guild_id": int(row[1]),
                        "title_template": row[2],
                        "description_template": row[3],
                        "frequency": row[4],
                        "prizes": row[5],
                        "is_active": bool(row[6]),
                        "last_created_at": row[7],
                        "next_run_at": row[8],
                        "created_by": int(row[9]),
                        "created_at": row[10]
                    }
                return None

    # ═══════════════════════════════════════════════════════════════════════
    # DATA RETENTION & PRIVACY (Phase 2 Compliance)
    # ═══════════════════════════════════════════════════════════════════════

    # ----------------------------------------------- model usage (issue 10)
    _LLM_USAGE_GROUPS = {
        "user": "user_id",
        "model": "model",
        "channel": "channel_id",
        "feature": "feature",
        "day": "substr(created_at, 1, 10)",
    }

    async def record_llm_usage(
        self, *, scope_id: int, channel_id: int, user_id: int, feature: str, provider: str,
        model: str, prompt_tokens: int, completion_tokens: int, cached_tokens: int = 0,
        reasoning_tokens: int = 0, total_tokens: int = 0, cost_usd: float | None = None,
        price_source: str | None = None,
    ) -> None:
        """Store one model call's token counts and cost. No content."""
        async with self.get_connection() as db:
            await db.execute(
                """
                INSERT INTO llm_usage(created_at, scope_id, channel_id, user_id, feature, provider, model,
                    prompt_tokens, completion_tokens, cached_tokens, reasoning_tokens, total_tokens,
                    cost_usd, price_source)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    usage_stamp(utcnow()), str(scope_id or 0), str(channel_id or 0), str(user_id or 0), feature,
                    provider or None, model, int(prompt_tokens), int(completion_tokens),
                    int(cached_tokens), int(reasoning_tokens), int(total_tokens), cost_usd, price_source,
                ),
            )
            await db.commit()

    @staticmethod
    def _llm_usage_filter(
        scope_id: int | None, start: str | None, end: str | None,
        user_id: int | None = None, model: str | None = None,
    ) -> tuple[str, list]:
        """WHERE clause for usage reads. ``scope_id`` None reads every server
        and is for a bot administrator only; every other read is one scope."""
        clauses, params = [], []
        if scope_id is not None:
            clauses.append("scope_id = ?")
            params.append(str(scope_id))
        if start:
            clauses.append("created_at >= ?")
            params.append(start)
        if end:
            clauses.append("created_at < ?")
            params.append(end)
        if user_id is not None:
            clauses.append("user_id = ?")
            params.append(str(user_id))
        if model:
            clauses.append("model = ?")
            params.append(model)
        return (" WHERE " + " AND ".join(clauses)) if clauses else "", params

    async def llm_usage_summary(
        self, *, scope_id: int | None, group_by: str = "model", start: str | None = None,
        end: str | None = None, user_id: int | None = None, model: str | None = None,
        limit: int = 25,
    ) -> list[tuple]:
        """Usage grouped by user, model, channel, feature or day, largest
        cost first: (key, calls, prompt, completion, total, cost, unpriced
        calls). Cost is None when no call of the group had a price."""
        column = self._LLM_USAGE_GROUPS.get(group_by)
        if column is None:
            raise ValueError(f"Unknown grouping: {group_by}")
        where, params = self._llm_usage_filter(scope_id, start, end, user_id, model)
        order = "k DESC" if group_by == "day" else "COALESCE(SUM(cost_usd), 0) DESC, SUM(total_tokens) DESC"
        async with self.get_connection() as db:
            cur = await db.execute(
                f"""
                SELECT {column} AS k, COUNT(*), SUM(prompt_tokens), SUM(completion_tokens),
                       SUM(total_tokens), SUM(cost_usd),
                       SUM(CASE WHEN cost_usd IS NULL THEN 1 ELSE 0 END)
                FROM llm_usage{where}
                GROUP BY k ORDER BY {order} LIMIT ?
                """,
                (*params, max(1, int(limit))),
            )
            return [tuple(r) for r in await cur.fetchall()]

    async def llm_usage_totals(
        self, *, scope_id: int | None, start: str | None = None, end: str | None = None,
        user_id: int | None = None, model: str | None = None,
    ) -> tuple:
        """(calls, prompt, completion, total, cost, unpriced calls)."""
        where, params = self._llm_usage_filter(scope_id, start, end, user_id, model)
        async with self.get_connection() as db:
            cur = await db.execute(
                f"""
                SELECT COUNT(*), COALESCE(SUM(prompt_tokens), 0), COALESCE(SUM(completion_tokens), 0),
                       COALESCE(SUM(total_tokens), 0), SUM(cost_usd),
                       COALESCE(SUM(CASE WHEN cost_usd IS NULL THEN 1 ELSE 0 END), 0)
                FROM llm_usage{where}
                """,
                params,
            )
            return tuple(await cur.fetchone())

    async def llm_usage_rows(
        self, *, scope_id: int | None, start: str | None = None, end: str | None = None,
        user_id: int | None = None, model: str | None = None, limit: int = 5000,
    ) -> list[tuple]:
        """One row per call, newest first, for the CSV export."""
        where, params = self._llm_usage_filter(scope_id, start, end, user_id, model)
        async with self.get_connection() as db:
            cur = await db.execute(
                f"""
                SELECT created_at, scope_id, channel_id, user_id, feature, provider, model,
                       prompt_tokens, completion_tokens, cached_tokens, reasoning_tokens,
                       total_tokens, cost_usd, price_source
                FROM llm_usage{where}
                ORDER BY created_at DESC, id DESC LIMIT ?
                """,
                (*params, max(1, int(limit))),
            )
            return [tuple(r) for r in await cur.fetchall()]

    async def purge_old_llm_usage(self, retention_days: int) -> int:
        """Delete usage rows older than ``retention_days``."""
        cutoff = usage_stamp(utcnow() - timedelta(days=retention_days))
        async with self.get_connection() as db:
            cur = await db.execute("DELETE FROM llm_usage WHERE created_at < ?", (cutoff,))
            await db.commit()
            return cur.rowcount

    async def anonymize_llm_usage_user(self, user_id: int) -> int:
        """Detach a user's usage rows from them (privacy delete): totals per
        server and model stay correct, nothing points at the person."""
        async with self.get_connection() as db:
            cur = await db.execute(
                "UPDATE llm_usage SET user_id = '0', channel_id = '0' WHERE user_id = ?", (str(user_id),)
            )
            await db.commit()
            return cur.rowcount

    @staticmethod
    async def _purge_backup_rows(db, table: str, where: str, params: tuple) -> None:
        """Apply a retention purge to a startup backup table too, when it
        exists, and schedule the nightly cleanup for what it removed."""
        try:
            async with db.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
            ) as cur:
                if await cur.fetchone() is None:
                    return
            cur = await db.execute(f"DELETE FROM {table} WHERE {where}", params)
            if cur.rowcount and cur.rowcount > 0:
                await mark_compaction_pending(db)
            await db.commit()
        except Exception:
            log.warning("Could not purge old rows from %s", table, exc_info=True)
            try:
                await db.rollback()
            except Exception:
                pass

    async def purge_old_messages(self, retention_days: int = 30) -> int:
        """Delete LLM messages older than retention_days.

        Implements GDPR/CCPA data retention requirements.

        Args:
            retention_days: Number of days to retain messages (default 30)

        Returns:
            Number of messages deleted
        """
        cutoff_date = (utcnow() - timedelta(days=retention_days)).isoformat()
        async with self.get_connection() as db:
            cur = await db.execute(
                "DELETE FROM llm_messages WHERE created_at < ?",
                (cutoff_date,)
            )
            await db.commit()
            deleted_count = cur.rowcount
            # The startup copy keeps the same 30 days (ops #183).
            await self._purge_backup_rows(
                db, "llm_messages_backup", "created_at < ?", (cutoff_date,))
            # Vectors of purged (or otherwise removed) messages (ops #182).
            try:
                if await delete_orphan_embeddings(db):
                    await db.commit()
            except Exception:
                log.warning("Could not remove orphaned search vectors", exc_info=True)

            # Log purge operation for compliance
            if deleted_count > 0:
                now = now_iso()
                await db.execute(
                    """
                    INSERT INTO compliance_metrics(metric_type, metric_value, period_start, period_end, metadata, recorded_at)
                    VALUES ('data_purge', ?, ?, ?, ?, ?)
                    """,
                    (
                        deleted_count,
                        cutoff_date,
                        now,
                        f'{{"table": "llm_messages", "retention_days": {retention_days}}}',
                        now
                    )
                )
                await db.commit()

            return deleted_count

    async def purge_old_interactions(self, retention_days: int = 30) -> int:
        """Delete bot interaction logs older than retention_days.

        Args:
            retention_days: Number of days to retain logs (default 30)

        Returns:
            Number of records deleted
        """
        cutoff_date = (utcnow() - timedelta(days=retention_days)).isoformat()
        async with self.get_connection() as db:
            cur = await db.execute(
                "DELETE FROM bot_interactions WHERE created_at < ?",
                (cutoff_date,)
            )
            await db.commit()
            deleted_count = cur.rowcount

            # Log purge operation
            if deleted_count > 0:
                now = now_iso()
                await db.execute(
                    """
                    INSERT INTO compliance_metrics(metric_type, metric_value, period_start, period_end, metadata, recorded_at)
                    VALUES ('data_purge', ?, ?, ?, ?, ?)
                    """,
                    (
                        deleted_count,
                        cutoff_date,
                        now,
                        f'{{"table": "bot_interactions", "retention_days": {retention_days}}}',
                        now
                    )
                )
                await db.commit()

            return deleted_count

    async def purge_old_sessions(self, retention_days: int = 30) -> int:
        """Delete ended LLM sessions older than retention_days.

        Args:
            retention_days: Number of days to retain sessions (default 30)

        Returns:
            Number of sessions deleted
        """
        cutoff_date = (utcnow() - timedelta(days=retention_days)).isoformat()
        async with self.get_connection() as db:
            # Only delete ended sessions
            cur = await db.execute(
                "DELETE FROM llm_sessions WHERE ended_at IS NOT NULL AND ended_at < ?",
                (cutoff_date,)
            )
            await db.commit()
            deleted_count = cur.rowcount
            # By start time: the copy of a session open at startup never gets
            # its end time, and an ended one goes with its start too.
            await self._purge_backup_rows(
                db, "llm_sessions_backup", "started_at < ?", (cutoff_date,))

            # Log purge operation
            if deleted_count > 0:
                now = now_iso()
                await db.execute(
                    """
                    INSERT INTO compliance_metrics(metric_type, metric_value, period_start, period_end, metadata, recorded_at)
                    VALUES ('data_purge', ?, ?, ?, ?, ?)
                    """,
                    (
                        deleted_count,
                        cutoff_date,
                        now,
                        f'{{"table": "llm_sessions", "retention_days": {retention_days}}}',
                        now
                    )
                )
                await db.commit()

            return deleted_count

    async def anonymize_old_crisis_events(self, anonymization_days: int = 7) -> int:
        """Anonymize personal data in crisis events older than anonymization_days.

        Removes message content while keeping statistical data.

        Args:
            anonymization_days: Number of days before anonymizing (default 7)

        Returns:
            Number of records anonymized
        """
        cutoff_date = (utcnow() - timedelta(days=anonymization_days)).isoformat()
        async with self.get_connection() as db:
            cur = await db.execute(
                """
                UPDATE crisis_events
                SET message_content = '[ANONYMIZED]'
                WHERE detected_at < ? AND message_content IS NOT NULL AND message_content != '[ANONYMIZED]'
                """,
                (cutoff_date,)
            )
            if cur.rowcount and cur.rowcount > 0:
                # The old text's pages stay in the write log until the
                # nightly cleanup's checkpoint (ops #183).
                await mark_compaction_pending(db)
            await db.commit()
            return cur.rowcount

    async def run_full_data_retention_cleanup(self, retention_days: int = 30, anonymization_days: int = 7) -> dict:
        """Run complete data retention cleanup process.

        This is the main method called by the scheduled task.

        Args:
            retention_days: Days to retain messages/sessions/interactions
            anonymization_days: Days before anonymizing crisis event details

        Returns:
            Dict with cleanup statistics
        """
        results = {
            'messages_deleted': 0,
            'interactions_deleted': 0,
            'sessions_deleted': 0,
            'crisis_events_anonymized': 0,
            'timestamp': now_iso()
        }

        try:
            results['messages_deleted'] = await self.purge_old_messages(retention_days)
            results['interactions_deleted'] = await self.purge_old_interactions(retention_days)
            results['sessions_deleted'] = await self.purge_old_sessions(retention_days)
            results['crisis_events_anonymized'] = await self.anonymize_old_crisis_events(anonymization_days)
        except Exception as e:
            results['error'] = str(e)

        return results

    async def get_data_retention_stats(self) -> dict:
        """Get statistics about data retention compliance.

        Returns:
            Dict with current data age statistics
        """
        async with self.get_connection() as db:
            stats = {}

            # Messages age distribution
            async with db.execute("""
                SELECT
                    COUNT(*) as total,
                    MIN(created_at) as oldest,
                    MAX(created_at) as newest
                FROM llm_messages
            """) as cur:
                row = await cur.fetchone()
                if row:
                    stats['messages'] = {
                        'total': row[0],
                        'oldest': row[1],
                        'newest': row[2]
                    }

            # Sessions age distribution
            async with db.execute("""
                SELECT
                    COUNT(*) as total,
                    MIN(started_at) as oldest,
                    MAX(started_at) as newest
                FROM llm_sessions
                WHERE """ + _NOT_ROUTE_END_MARKER + """
            """) as cur:
                row = await cur.fetchone()
                if row:
                    stats['sessions'] = {
                        'total': row[0],
                        'oldest': row[1],
                        'newest': row[2]
                    }

            # Last purge operation
            async with db.execute("""
                SELECT period_end, metric_value, metadata
                FROM compliance_metrics
                WHERE metric_type = 'data_purge'
                ORDER BY period_end DESC
                LIMIT 1
            """) as cur:
                row = await cur.fetchone()
                if row:
                    stats['last_purge'] = {
                        'timestamp': row[0],
                        'records_deleted': row[1],
                        'metadata': row[2]
                    }

            return stats

    # ========================================================================
    # Repository Management
    # ========================================================================

    async def get_repo_knowledge(self):
        """Get the shared RepositoryKnowledge instance for repository operations.

        The instance (and its dedicated database connection) is created once,
        reused across calls, and closed by close_all_connections().

        Returns:
            RepositoryKnowledge instance with database connection
        """
        from app.repo_knowledge import RepositoryKnowledge
        from app.repo_cache import RepoCacheManager
        import os

        if self._repo_knowledge is not None:
            return self._repo_knowledge

        async with self._pool_lock:
            if self._repo_knowledge is None:
                # Get cache manager configuration
                cache_dir = os.getenv("REPO_CACHE_DIR", ".repo_cache")
                cache_ttl = int(os.getenv("REPO_CACHE_TTL_SECONDS", "3600"))
                cache_manager = RepoCacheManager(cache_dir=cache_dir, default_ttl_seconds=cache_ttl)

                # Dedicated connection with the standard pragmas; owned by Storage
                db = await self._create_connection()
                self._repo_knowledge = RepositoryKnowledge(db=db, cache_manager=cache_manager)
        return self._repo_knowledge

    async def list_indexed_repositories(self, guild_id: Optional[str] = None) -> list:
        """List the repositories indexed for one guild, or the global ones.

        Args:
            guild_id: Guild ID; None lists only the global rows (guild_id IS NULL)

        Returns:
            List of repository dictionaries with metadata
        """
        # None lists only the global rows (a DM). It must never mean "every
        # server": that showed one server's repositories to another's users.
        scope = str(guild_id) if guild_id else None
        async with self.get_connection() as db:
            query = """
                SELECT id, guild_id, repo_url, repo_owner, repo_name, commit_sha,
                       indexed_at, last_updated, is_private, access_level, indexing_mode,
                       file_count, symbol_count, metadata_json
                FROM repo_index
                WHERE guild_id IS ?
                ORDER BY indexed_at DESC
            """
            async with db.execute(query, (scope,)) as cur:
                rows = await cur.fetchall()

            from app.repo_metadata import parse_metadata_json
            results = []
            for row in rows:
                results.append({
                    'id': row[0],
                    'guild_id': row[1],
                    'repo_url': row[2],
                    'repo_owner': row[3],
                    'repo_name': row[4],
                    'commit_sha': row[5],
                    'indexed_at': row[6],
                    'last_updated': row[7],
                    'is_private': bool(row[8]),
                    'access_level': row[9],
                    'indexing_mode': row[10],
                    'file_count': row[11],
                    'symbol_count': row[12],
                    'metadata': parse_metadata_json(row[13]),
                })
            return results

    async def list_indexed_repositories_every_server(self) -> list:
        """Every repo_index row, in every server and the global ones, in the
        shape list_indexed_repositories returns.

        A deliberate cross-guild read (see Docs/Instructions/db-schema.md),
        only for screening a report filed from a direct message when the
        reporter's servers cannot be told (the member cache is not ready):
        the caller keeps the rows in memory and uses them only to answer
        whether a report names a restricted repository. Never show, list or
        return them to anyone."""
        async with self.get_connection() as db:
            async with db.execute("SELECT DISTINCT guild_id FROM repo_index") as cur:
                scopes = [r[0] for r in await cur.fetchall()]
        rows: list = []
        for scope in scopes:
            rows.extend(await self.list_indexed_repositories(scope))
        return rows

    async def get_repository_by_id(self, repo_id: int) -> Optional[dict]:
        """One repo_index row by its id, in the shape get_repository_by_url
        returns, or None."""
        async with self.get_connection() as db:
            async with db.execute(
                """
                SELECT id, guild_id, repo_url, repo_owner, repo_name, commit_sha,
                       indexed_at, last_updated, is_private, access_level, indexing_mode,
                       file_count, symbol_count, metadata_json
                FROM repo_index WHERE id = ?
                """,
                (int(repo_id),),
            ) as cur:
                row = await cur.fetchone()
        if not row:
            return None
        from app.repo_metadata import parse_metadata_json
        return {
            'id': row[0], 'guild_id': row[1], 'repo_url': row[2],
            'repo_owner': row[3], 'repo_name': row[4], 'commit_sha': row[5],
            'indexed_at': row[6], 'last_updated': row[7], 'is_private': bool(row[8]),
            'access_level': row[9], 'indexing_mode': row[10], 'file_count': row[11],
            'symbol_count': row[12], 'metadata': parse_metadata_json(row[13]),
        }

    async def get_repository_by_url(self, repo_url: str, guild_id: Optional[str] = None) -> Optional[dict]:
        """Get repository information by URL.

        Args:
            repo_url: Repository URL
            guild_id: Guild ID (None for global)

        Returns:
            Repository dictionary or None if not found
        """
        # Accept 'owner/repo' and URL variants (trailing slash, .git) by
        # normalizing to the stored 'https://github.com/owner/repo' form.
        from app.tools import ToolExecutionError, validate_repo_url

        candidate = repo_url.strip()
        # Only a whole repository reference: validate_repo_url accepts a URL
        # by its owner/repo prefix, so a subpage (".../tree/main") would
        # otherwise find the repository's row (#128 review).
        if re.fullmatch(
            r"(?:https?://github\.com/)?[^/\s]+/[^/\s]+/?", candidate, re.IGNORECASE
        ):
            try:
                # validate_repo_url takes 'owner/repo' without a trailing
                # slash; the full URL form allows one.
                owner, name = validate_repo_url(candidate.rstrip("/"))
                repo_url = f"https://github.com/{owner}/{name}"
            except ToolExecutionError:
                pass  # unparseable input: look it up as given (no match)

        async with self.get_connection() as db:
            query = """
                SELECT id, guild_id, repo_url, repo_owner, repo_name, commit_sha,
                       indexed_at, last_updated, is_private, access_level, indexing_mode,
                       file_count, symbol_count, metadata_json
                FROM repo_index
                WHERE repo_url = ? AND guild_id IS ?
            """
            async with db.execute(query, (repo_url, guild_id)) as cur:
                row = await cur.fetchone()
            if not row:
                # GitHub names are case-insensitive: a reference spelled
                # differently from the stored URL finds the row in the same
                # guild, but only when exactly one row matches. With several
                # (legacy rows differing only in case) none is guessed for an
                # access change: the exact stored spelling is required
                # (#132 review).
                ci_query = query.replace(
                    "WHERE repo_url = ?", "WHERE lower(repo_url) = lower(?)"
                ) + " LIMIT 2"
                async with db.execute(ci_query, (repo_url, guild_id)) as cur:
                    rows = await cur.fetchall()
                if len(rows) != 1:
                    return None
                row = rows[0]

            from app.repo_metadata import parse_metadata_json
            return {
                'id': row[0],
                'guild_id': row[1],
                'repo_url': row[2],
                'repo_owner': row[3],
                'repo_name': row[4],
                'commit_sha': row[5],
                'indexed_at': row[6],
                'last_updated': row[7],
                'is_private': bool(row[8]),
                'access_level': row[9],
                'indexing_mode': row[10],
                'file_count': row[11],
                'symbol_count': row[12],
                'metadata': parse_metadata_json(row[13]),
            }

    # ─────────────────────────────────────────────────────────────────────
    # Repository Security Methods
    # ─────────────────────────────────────────────────────────────────────

    async def log_repo_access(
        self,
        repo_id: int,
        user_id: str,
        guild_id: Optional[str],
        query_text: str,
        query_type: str,
        blocked: bool = False,
        block_reason: Optional[str] = None,
        results_count: int = 0,
        repo_url: Optional[str] = None,
        repo_github_id: Optional[int] = None,
    ):
        """Log repository access to audit log.

        Args:
            repo_id: Repository database ID
            user_id: Discord user ID
            guild_id: Discord guild ID (None for DMs)
            query_text: The query or request
            query_type: Type of query ('search', 'file_fetch', 'symbol_lookup')
            blocked: Whether the query was blocked
            block_reason: Reason for blocking (if blocked)
            results_count: Number of results returned
            repo_url: The repository the access was decided for; omitted,
                the index row's URL now is recorded
            repo_github_id: Its GitHub repository id; omitted (or not a
                valid id), the index row's stored id is recorded
        """
        from app.time_utils import now_iso

        if not _valid_github_id(repo_github_id):
            repo_github_id = None
        async with self.get_connection() as db:
            await db.execute(
                REPO_AUDIT_INSERT_SQL,
                (
                    repo_id, user_id, guild_id, query_text, query_type, int(blocked),
                    block_reason, results_count, now_iso(),
                    repo_url, repo_id, repo_github_id, repo_id,
                ),
            )
            await db.commit()

    @staticmethod
    def _repo_audit_filter(
        repo_id: Optional[int],
        user_id: Optional[str],
        guild_id: Optional[str],
        global_only: bool,
        repo_url: Optional[str],
        repo_github_id: Optional[int],
    ) -> Tuple[str, list]:
        """WHERE clause and parameters shared by the audit log readers."""
        conditions: list = []
        params: list = []
        if repo_id is not None:
            conditions.append("a.repo_id = ?")
            params.append(repo_id)
        if repo_url is not None:
            # The recorded repository: still found after its index is gone,
            # and not confused with another repository the index id was
            # later bound to (#72). A renamed repository keeps its GitHub id.
            if _valid_github_id(repo_github_id):
                # The id decides when a row has one, so another repository
                # that once had this name is left out; the URL only for rows
                # with no recorded id (PR 99 council, item 2).
                conditions.append(
                    "(a.repo_github_id = ? OR (a.repo_github_id IS NULL "
                    "AND a.repo_url = ? COLLATE NOCASE))"
                )
                params += [repo_github_id, repo_url]
            else:
                conditions.append("a.repo_url = ? COLLATE NOCASE")
                params.append(repo_url)
        if user_id is not None:
            conditions.append("a.user_id = ?")
            params.append(user_id)
        if guild_id is not None:
            conditions.append("a.guild_id = ?")
            params.append(guild_id)
        elif global_only:
            conditions.append("a.guild_id IS NULL")
        where_clause = "WHERE " + " AND ".join(conditions) if conditions else ""
        return where_clause, params

    async def get_repo_audit_log(
        self,
        repo_id: Optional[int] = None,
        user_id: Optional[str] = None,
        guild_id: Optional[str] = None,
        limit: int = 100,
        global_only: bool = False,
        *,
        offset: int = 0,
        repo_url: Optional[str] = None,
        repo_github_id: Optional[int] = None,
    ) -> List[dict]:
        """Get audit log entries, newest first.

        Args:
            repo_id: Filter by repository index ID (None for all)
            user_id: Filter by user ID (None for all)
            guild_id: Filter by guild ID (None for all)
            limit: Maximum number of entries to return
            global_only: Only rows with no guild (direct-message reads of
                global repositories). A caller with no guild must pass it,
                or the query spans every server.
            offset: Entries to skip (paging)
            repo_url: Filter by the repository recorded on each row
                ('https://github.com/owner/name', any case)
            repo_github_id: With repo_url, also match rows recorded with
                this GitHub repository id (the repository renamed)

        Returns:
            List of audit log entries
        """
        where_clause, params = self._repo_audit_filter(
            repo_id, user_id, guild_id, global_only, repo_url, repo_github_id
        )
        params += [limit, max(0, offset)]
        query = f"""
            SELECT a.id, a.repo_id, a.user_id, a.guild_id, a.query_text, a.query_type,
                   a.blocked, a.block_reason, a.results_count, a.timestamp,
                   COALESCE(a.repo_url, r.repo_url), a.repo_github_id
            FROM repo_audit_log a
            LEFT JOIN repo_index r ON r.id = a.repo_id
                AND (r.guild_id IS NULL OR r.guild_id IS a.guild_id)
            {where_clause}
            ORDER BY a.timestamp DESC, a.id DESC
            LIMIT ? OFFSET ?
        """
        async with self.get_connection() as db:
            async with db.execute(query, params) as cur:
                rows = await cur.fetchall()
        return [
            {
                'id': row[0],
                'repo_id': row[1],
                'user_id': row[2],
                'guild_id': row[3],
                'query_text': row[4],
                'query_type': row[5],
                'blocked': bool(row[6]),
                'block_reason': row[7],
                'results_count': row[8],
                'timestamp': row[9],
                # The repository recorded when the row was written; for a
                # row that has none, the index's URL now.
                'repo_url': row[10],
                'repo_github_id': row[11],
            }
            for row in rows
        ]

    async def count_repo_audit_log(
        self,
        repo_id: Optional[int] = None,
        user_id: Optional[str] = None,
        guild_id: Optional[str] = None,
        global_only: bool = False,
        *,
        repo_url: Optional[str] = None,
        repo_github_id: Optional[int] = None,
    ) -> int:
        """Number of audit log entries get_repo_audit_log can page through
        with the same filters."""
        where_clause, params = self._repo_audit_filter(
            repo_id, user_id, guild_id, global_only, repo_url, repo_github_id
        )
        async with self.get_connection() as db:
            async with db.execute(
                f"SELECT COUNT(*) FROM repo_audit_log a {where_clause}", params
            ) as cur:
                return (await cur.fetchone())[0]

    async def set_repo_access(
        self,
        repo_id: int,
        user_id: str,
        access_level: str,
        granted_by: str,
        expires_at: Optional[str] = None,
        expected_github_id: Any = _UNSET,
        only_if_absent: bool = False,
    ) -> bool:
        """Set user access level for a repository.

        With ``only_if_absent`` an entry the principal already holds is left
        as it is and False is returned: an automatic grant must never replace
        an explicit one, even one saved a moment earlier.

        Args:
            repo_id: Repository database ID
            user_id: Discord user ID
            access_level: Access level ('none', 'filtered', 'full')
            granted_by: User ID of admin who granted access
            expires_at: Optional expiration timestamp (ISO format)
            expected_github_id: The GitHub repository id (metadata ``id``)
                of the row the admin acted on. When given, the grant is
                written only if the row still holds that numeric id, in the
                same statement: a visibility check that moved the row to
                another repository meanwhile makes the grant fail instead of
                authorizing the replacement (#128 review). A missing or
                non-numeric id (an index whose repository was never
                confirmed) is never granted, nor is a row marked
                ``identity_cleanup_pending``. Omitted, the row must still
                hold a numeric id (any value).

        Returns:
            True when the grant was written.
        """
        from app.time_utils import now_iso

        params: List[Any] = [repo_id, user_id, access_level, granted_by, now_iso(), expires_at, repo_id]
        # Never for a row whose GitHub identity changed and whose old content
        # is not cleaned up yet (repo_knowledge.IDENTITY_CLEANUP_PENDING_KEY).
        guard = (
            " AND (CASE WHEN json_valid(metadata_json) "
            "THEN json_extract(metadata_json, '$.identity_cleanup_pending') END) IS NULL"
        )
        # The row's stored GitHub id (NULL unless it is a positive JSON integer).
        stored_id = _STORED_GITHUB_ID_SQL
        if expected_github_id is not _UNSET:
            if not _valid_github_id(expected_github_id):
                # No confirmed GitHub id: the indexed content may belong to
                # any repository the name pointed at (#128 review).
                return False
            guard += f" AND {stored_id} = ?"
            params.append(expected_github_id)
        else:
            # No expected id given: the row must still hold a confirmed
            # numeric id, or the grant could not say which repository it
            # was for (#132 review).
            guard += f" AND {stored_id} IS NOT NULL"
        on_conflict = "DO NOTHING" if only_if_absent else (
            "DO UPDATE SET access_level = excluded.access_level, "
            "granted_by = excluded.granted_by, granted_at = excluded.granted_at, "
            "expires_at = excluded.expires_at"
        )
        async with self.get_connection() as db:
            cur = await db.execute(
                f"""
                INSERT INTO repo_access_control (repo_id, user_id, access_level, granted_by, granted_at, expires_at)
                SELECT ?, ?, ?, ?, ?, ? FROM repo_index WHERE id = ?{guard}
                ON CONFLICT(repo_id, user_id) {on_conflict}
                """,
                params,
            )
            written = cur.rowcount > 0
            await db.commit()
        return written

    async def get_repo_access(
        self, repo_id: int, user_id: str, expected_github_id: Any = _UNSET
    ) -> Optional[dict]:
        """Get user's access level for a repository.

        Args:
            repo_id: Repository database ID
            user_id: Discord user ID
            expected_github_id: The GitHub repository id the caller is about
                to read (metadata ``id`` of the row it holds). When given,
                the entry is returned only while the row still holds that
                numeric id, in the same SELECT. An identity change drops the
                row's grants in the transaction that changes the id, so a
                grant read this way was issued for that repository, not for
                a replacement the row was rebound to after the caller read
                it (#132 review). A missing or non-numeric id returns None.

        Returns:
            Access control entry or None if not found
        """
        sql = (
            "SELECT id, repo_id, user_id, access_level, granted_by, granted_at, expires_at "
            "FROM repo_access_control WHERE repo_id = ? AND user_id = ?"
        )
        params: List[Any] = [repo_id, user_id]
        if expected_github_id is not _UNSET:
            if not _valid_github_id(expected_github_id):
                return None
            sql += (
                " AND EXISTS (SELECT 1 FROM repo_index WHERE id = ? AND "
                f"{_STORED_GITHUB_ID_SQL} = ?)"
            )
            params += [repo_id, expected_github_id]
        async with self.get_connection() as db:
            async with db.execute(sql, params) as cur:
                row = await cur.fetchone()
                if not row:
                    return None

                return {
                    'id': row[0],
                    'repo_id': row[1],
                    'user_id': row[2],
                    'access_level': row[3],
                    'granted_by': row[4],
                    'granted_at': row[5],
                    'expires_at': row[6]
                }

    async def get_repo_access_entries(
        self, repo_id: int, principal_keys: List[str], expected_github_id: Any = _UNSET
    ) -> List[dict]:
        """Every access entry of one repository row held by any of the given
        principals (a user id, ``role:<id>`` or ``channel:<id>``; see
        app/repo_access.py). ``expected_github_id`` works as in
        get_repo_access: entries are returned only while the row still holds
        that numeric GitHub id."""
        keys = [str(k) for k in principal_keys]
        if not keys:
            return []
        marks = ",".join("?" for _ in keys)
        sql = (
            "SELECT id, repo_id, user_id, access_level, granted_by, granted_at, expires_at "
            f"FROM repo_access_control WHERE repo_id = ? AND user_id IN ({marks})"
        )
        params: List[Any] = [repo_id, *keys]
        if expected_github_id is not _UNSET:
            if not _valid_github_id(expected_github_id):
                return []
            sql += (
                " AND EXISTS (SELECT 1 FROM repo_index WHERE id = ? AND "
                f"{_STORED_GITHUB_ID_SQL} = ?)"
            )
            params += [repo_id, expected_github_id]
        async with self.get_connection() as db:
            async with db.execute(sql, params) as cur:
                rows = await cur.fetchall()
        return [
            {
                'id': row[0], 'repo_id': row[1], 'user_id': row[2], 'access_level': row[3],
                'granted_by': row[4], 'granted_at': row[5], 'expires_at': row[6],
            }
            for row in rows
        ]

    async def revoke_repo_access(
        self, repo_id: int, user_id: str, expected_github_id: Any = _UNSET
    ) -> bool:
        """Revoke user's access to a repository.

        Args:
            repo_id: Repository database ID
            user_id: Discord user ID
            expected_github_id: The GitHub repository id (metadata ``id``)
                of the row the admin acted on (None for a row without one).
                When given, the grant is deleted only while the row still
                names that repository, in the same statement: a visibility
                check that rebound the row to a replacement meanwhile (and
                a new grant for it) is left alone (#132 review).

        Returns:
            False when ``expected_github_id`` was given and the row no longer
            names that repository (nothing was deleted); True otherwise,
            whether or not a grant existed.
        """
        if expected_github_id is _UNSET:
            async with self.get_connection() as db:
                await db.execute(
                    "DELETE FROM repo_access_control WHERE repo_id = ? AND user_id = ?",
                    (repo_id, user_id)
                )
                await db.commit()
            return True
        valid_id = _valid_github_id(expected_github_id)
        row_id = _STORED_GITHUB_ID_SQL
        # A row without a valid id matches only while it still has none.
        same_repo = f"{row_id} = ?" if valid_id else f"{row_id} IS NULL"
        same_params: List[Any] = [expected_github_id] if valid_id else []
        async with self.get_connection() as db:
            await db.execute(
                "DELETE FROM repo_access_control WHERE repo_id = ? AND user_id = ? "
                f"AND EXISTS (SELECT 1 FROM repo_index WHERE id = ? AND {same_repo})",
                [repo_id, user_id, repo_id, *same_params],
            )
            async with db.execute(
                f"SELECT 1 FROM repo_index WHERE id = ? AND {same_repo}",
                [repo_id, *same_params],
            ) as cur:
                matched = await cur.fetchone() is not None
            await db.commit()
        return matched

    async def list_repo_access(self, repo_id: int) -> List[dict]:
        """List all users with access to a repository.

        Args:
            repo_id: Repository database ID

        Returns:
            List of access control entries
        """
        async with self.get_connection() as db:
            async with db.execute(
                """
                SELECT id, repo_id, user_id, access_level, granted_by, granted_at, expires_at
                FROM repo_access_control
                WHERE repo_id = ?
                ORDER BY granted_at DESC
                """,
                (repo_id,)
            ) as cur:
                rows = await cur.fetchall()
                return [
                    {
                        'id': row[0],
                        'repo_id': row[1],
                        'user_id': row[2],
                        'access_level': row[3],
                        'granted_by': row[4],
                        'granted_at': row[5],
                        'expires_at': row[6]
                    }
                    for row in rows
                ]

    # ─────────────────────────────────────────────────────────────────────
    # GitHub Authentication Methods
    # ─────────────────────────────────────────────────────────────────────

    async def store_github_token(self, user_id: str, encrypted_token: str):
        """Store encrypted GitHub token for a user.

        Args:
            user_id: Discord user ID
            encrypted_token: Encrypted token string
        """
        from app.time_utils import now_iso
        now = now_iso()
        async with self.get_connection() as db:
            await db.execute(
                """
                INSERT INTO github_tokens (user_id, encrypted_token, created_at, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    encrypted_token = excluded.encrypted_token,
                    updated_at = excluded.updated_at
                """,
                (user_id, encrypted_token, now, now)
            )
            await db.commit()

    async def get_github_token(self, user_id: str) -> Optional[str]:
        """Get encrypted GitHub token for a user.

        Args:
            user_id: Discord user ID

        Returns:
            Encrypted token or None if not found
        """
        async with self.get_connection() as db:
            async with db.execute(
                "SELECT encrypted_token FROM github_tokens WHERE user_id = ?",
                (user_id,)
            ) as cur:
                row = await cur.fetchone()
                return row[0] if row else None

    async def delete_github_token(self, user_id: str) -> bool:
        """Delete GitHub token for a user.

        Args:
            user_id: Discord user ID

        Returns:
            True if deleted, False if not found
        """
        async with self.get_connection() as db:
            cur = await db.execute(
                "DELETE FROM github_tokens WHERE user_id = ?",
                (user_id,)
            )
            await db.commit()
            return cur.rowcount > 0

    # ========== Multi-Guild Data Export ==========
    async def export_guild_data(self, guild_id: int) -> dict:
        """Export all data for a specific guild for backup or transfer."""
        data = {"guild_id": str(guild_id), "exported_at": now_iso(), "tables": {}}

        async with self.get_connection() as db:
            # Tables with guild_id column
            guild_tables = [
                ("profiles", "guild_id"),
                ("settings", "guild_id"),
                ("user_keys", "guild_id"),
                ("suspicious_offenses", "guild_id"),
                ("user_plans", "guild_id"),
                ("user_away", "guild_id"),
                ("user_pages", "guild_id"),
                ("motd_cache", "guild_id"),
                ("news_items", "guild_id"),
                ("fortune_cache", "guild_id"),
                ("board_subscriptions", "guild_id"),
                ("assets", "guild_id"),
                ("reports", "guild_id"),
                ("whispers", "guild_id"),
                ("personality_profiles", "guild_id"),
                ("user_personalities", "guild_id"),
                ("guild_personality_override", "guild_id"),
                ("ai_disclosures", "guild_id"),
                ("crisis_events", "guild_id"),
                ("minor_warnings", "guild_id"),
                ("repo_index", "guild_id"),
                ("repo_audit_log", "guild_id"),
                ("bbs_stats", "guild_id"),
                ("contest_events", "guild_id"),
                ("user_options", "guild_id"),
                ("user_streaks", "guild_id"),
                ("user_achievements", "guild_id"),
                ("recurring_contests", "guild_id"),
                ("rate_limits", "guild_id"),
            ]

            # Tables with scope_id (used as guild_id)
            scope_tables = [
                ("llm_sessions", "scope_id"),
                ("llm_messages", "scope_id"),
                ("bot_interactions", "scope_id"),
                ("memories", "scope_id"),
                ("user_preferences", "scope_id"),
                ("llm_usage", "scope_id"),
            ]

            for table, col in guild_tables + scope_tables:
                try:
                    async with db.execute(f"SELECT * FROM {table} WHERE {col} = ?", (str(guild_id),)) as cur:
                        # Get column names
                        columns = [desc[0] for desc in cur.description]
                        rows = await cur.fetchall()
                        data["tables"][table] = {
                            "columns": columns,
                            "rows": [list(row) for row in rows],
                            "count": len(rows),
                        }
                except Exception as e:
                    log.warning("Guild export could not read table %s", table, exc_info=True)
                    data["tables"][table] = {"error": type(e).__name__, "count": 0}

        return data

    async def get_guild_stats(self, guild_id: int) -> dict:
        """Get statistics for a guild's data usage."""
        stats = {"guild_id": str(guild_id)}

        async with self.get_connection() as db:
            # Count records in key tables
            tables = [
                ("profiles", "guild_id"),
                ("llm_messages", "scope_id"),
                ("bot_interactions", "scope_id"),
                ("bbs_stats", "guild_id"),
                ("memories", "scope_id"),
            ]

            for table, col in tables:
                try:
                    async with db.execute(
                        f"SELECT COUNT(*) FROM {table} WHERE {col} = ?",
                        (str(guild_id),)
                    ) as cur:
                        row = await cur.fetchone()
                        stats[table] = row[0] if row else 0
                except Exception:
                    stats[table] = 0

        return stats

    # =========== Self-Assignable Roles ===========

    async def add_self_assignable_role(
        self, guild_id: int, role_id: int, role_name: str, added_by: int, description: str | None = None
    ) -> bool:
        """Add a role to the self-assignable list for a guild."""
        async with self.get_connection() as db:
            try:
                await db.execute(
                    """
                    INSERT OR REPLACE INTO self_assignable_roles (guild_id, role_id, role_name, description, added_by, created_at)
                    VALUES (?, ?, ?, ?, ?, datetime('now'))
                    """,
                    (str(guild_id), str(role_id), role_name, description, str(added_by)),
                )
                await db.commit()
                return True
            except Exception:
                return False

    async def remove_self_assignable_role(self, guild_id: int, role_id: int) -> bool:
        """Remove a role from the self-assignable list."""
        async with self.get_connection() as db:
            result = await db.execute(
                "DELETE FROM self_assignable_roles WHERE guild_id = ? AND role_id = ?",
                (str(guild_id), str(role_id)),
            )
            await db.commit()
            return result.rowcount > 0

    async def list_self_assignable_roles(self, guild_id: int) -> list[dict]:
        """List all self-assignable roles for a guild."""
        async with self.get_connection() as db:
            async with db.execute(
                """
                SELECT role_id, role_name, description, added_by, created_at
                FROM self_assignable_roles
                WHERE guild_id = ?
                ORDER BY role_name
                """,
                (str(guild_id),),
            ) as cur:
                rows = await cur.fetchall()
                return [
                    {
                        "role_id": int(row[0]),
                        "role_name": row[1],
                        "description": row[2],
                        "added_by": int(row[3]) if row[3] else None,
                        "created_at": row[4],
                    }
                    for row in rows
                ]

    async def is_self_assignable(self, guild_id: int, role_id: int) -> bool:
        """Check if a role is self-assignable."""
        async with self.get_connection() as db:
            async with db.execute(
                "SELECT 1 FROM self_assignable_roles WHERE guild_id = ? AND role_id = ?",
                (str(guild_id), str(role_id)),
            ) as cur:
                return await cur.fetchone() is not None

    # ==================== Poll System ====================

    async def create_poll(
        self,
        guild_id: int,
        channel_id: int,
        creator_id: int,
        title: str,
        options: list[str],
        description: str | None = None,
        poll_type: str = "single",
        allow_change: bool = False,
        anonymous: bool = False,
        show_results: str = "after_vote",
        max_choices: int = 1,
        allowed_roles: list[int] | None = None,
        ends_at: str | None = None,
    ) -> int:
        """Create a new poll in draft status. Returns poll ID."""
        import json
        async with self.get_connection() as db:
            async with db.execute(
                """
                INSERT INTO polls (
                    guild_id, channel_id, creator_id, title, description,
                    poll_type, allow_change, anonymous, show_results,
                    max_choices, allowed_roles, created_at, ends_at, status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'draft')
                """,
                (
                    str(guild_id),
                    str(channel_id),
                    str(creator_id),
                    title,
                    description,
                    poll_type,
                    1 if allow_change else 0,
                    1 if anonymous else 0,
                    show_results,
                    max_choices,
                    json.dumps([str(r) for r in allowed_roles]) if allowed_roles else None,
                    now_iso(),
                    ends_at,
                ),
            ) as cur:
                poll_id = cur.lastrowid

            # Add options
            for i, option_text in enumerate(options, 1):
                await db.execute(
                    """
                    INSERT INTO poll_options (poll_id, option_number, option_text)
                    VALUES (?, ?, ?)
                    """,
                    (poll_id, i, option_text),
                )
            await db.commit()
            return poll_id

    async def get_poll(self, poll_id: int) -> dict | None:
        """Get poll by ID with all its options."""
        import json
        async with self.get_connection() as db:
            async with db.execute(
                """
                SELECT id, guild_id, channel_id, message_id, creator_id, title,
                       description, poll_type, allow_change, anonymous, show_results,
                       min_choices, max_choices, allowed_roles, created_at, ends_at,
                       closed_at, is_active, status
                FROM polls WHERE id = ?
                """,
                (poll_id,),
            ) as cur:
                row = await cur.fetchone()
                if not row:
                    return None

                poll = {
                    "id": row[0],
                    "guild_id": int(row[1]),
                    "channel_id": int(row[2]),
                    "message_id": int(row[3]) if row[3] else None,
                    "creator_id": int(row[4]),
                    "title": row[5],
                    "description": row[6],
                    "poll_type": row[7],
                    "allow_change": bool(row[8]),
                    "anonymous": bool(row[9]),
                    "show_results": row[10],
                    "min_choices": row[11],
                    "max_choices": row[12],
                    "allowed_roles": json.loads(row[13]) if row[13] else None,
                    "created_at": row[14],
                    "ends_at": row[15],
                    "closed_at": row[16],
                    "is_active": bool(row[17]),
                    "status": row[18],
                }

            # Get options
            async with db.execute(
                """
                SELECT id, option_number, option_text, emoji, image_url
                FROM poll_options WHERE poll_id = ? ORDER BY option_number
                """,
                (poll_id,),
            ) as cur:
                poll["options"] = [
                    {
                        "id": r[0],
                        "number": r[1],
                        "text": r[2],
                        "emoji": r[3],
                        "image_url": r[4],
                    }
                    for r in await cur.fetchall()
                ]

            return poll

    async def get_polls_for_guild(
        self,
        guild_id: int,
        status: str | None = None,
        active_only: bool = True,
    ) -> list[dict]:
        """Get all polls for a guild, optionally filtered by status."""
        conditions = ["guild_id = ?"]
        params: list = [str(guild_id)]

        if status:
            conditions.append("status = ?")
            params.append(status)
        if active_only:
            conditions.append("is_active = 1")

        where = " AND ".join(conditions)

        async with self.get_connection() as db:
            async with db.execute(
                f"""
                SELECT id, title, poll_type, status, ends_at, created_at, creator_id
                FROM polls WHERE {where}
                ORDER BY created_at DESC
                """,
                params,
            ) as cur:
                return [
                    {
                        "id": r[0],
                        "title": r[1],
                        "poll_type": r[2],
                        "status": r[3],
                        "ends_at": r[4],
                        "created_at": r[5],
                        "creator_id": int(r[6]),
                    }
                    for r in await cur.fetchall()
                ]

    async def get_published_polls_for_guild(self, guild_id: int) -> list[dict]:
        """Get all published (votable) polls for a guild."""
        return await self.get_polls_for_guild(guild_id, status="published", active_only=True)

    async def update_poll_option_image(
        self,
        poll_id: int,
        option_number: int,
        image_data: bytes | None,
        image_filename: str | None,
    ) -> bool:
        """Store image data for a poll option (during draft phase)."""
        async with self.get_connection() as db:
            async with db.execute(
                """
                UPDATE poll_options
                SET image_data = ?, image_filename = ?
                WHERE poll_id = ? AND option_number = ?
                """,
                (image_data, image_filename, poll_id, option_number),
            ) as cur:
                await db.commit()
                return cur.rowcount > 0

    async def get_poll_option_image(self, poll_id: int, option_number: int) -> tuple[bytes, str] | None:
        """Get stored image data for a poll option."""
        async with self.get_connection() as db:
            async with db.execute(
                """
                SELECT image_data, image_filename
                FROM poll_options
                WHERE poll_id = ? AND option_number = ? AND image_data IS NOT NULL
                """,
                (poll_id, option_number),
            ) as cur:
                row = await cur.fetchone()
                if row and row[0]:
                    return (row[0], row[1])
                return None

    async def set_poll_option_url(self, poll_id: int, option_number: int, image_url: str) -> bool:
        """Set the Discord CDN URL for a poll option after publishing."""
        async with self.get_connection() as db:
            await db.execute(
                """
                UPDATE poll_options
                SET image_url = ?, image_data = NULL
                WHERE poll_id = ? AND option_number = ?
                """,
                (image_url, poll_id, option_number),
            )
            await db.commit()
            return True

    async def publish_poll(self, poll_id: int, message_id: int) -> bool:
        """Publish a draft poll and store the announcement message ID."""
        async with self.get_connection() as db:
            async with db.execute(
                """
                UPDATE polls
                SET status = 'published', message_id = ?
                WHERE id = ? AND status = 'draft'
                """,
                (str(message_id), poll_id),
            ) as cur:
                await db.commit()
                return cur.rowcount > 0

    async def close_poll(self, poll_id: int) -> bool:
        """Close a poll (no more voting)."""
        async with self.get_connection() as db:
            async with db.execute(
                """
                UPDATE polls
                SET status = 'closed', closed_at = ?, is_active = 0
                WHERE id = ? AND status = 'published'
                """,
                (now_iso(), poll_id),
            ) as cur:
                await db.commit()
                return cur.rowcount > 0

    async def delete_poll(self, poll_id: int) -> bool:
        """Delete a poll and all associated data."""
        async with self.get_connection() as db:
            await db.execute("DELETE FROM poll_votes WHERE poll_id = ?", (poll_id,))
            await db.execute("DELETE FROM poll_options WHERE poll_id = ?", (poll_id,))
            async with db.execute("DELETE FROM polls WHERE id = ?", (poll_id,)) as cur:
                await db.commit()
                return cur.rowcount > 0

    async def cast_vote(
        self,
        poll_id: int,
        option_id: int,
        voter_id: int,
        guild_id: int,
        rank: int | None = None,
    ) -> tuple[bool, str]:
        """Cast a vote. Returns (success, message)."""
        async with self.get_connection() as db:
            # Check if poll exists and is votable
            async with db.execute(
                "SELECT status, allow_change, poll_type, max_choices FROM polls WHERE id = ?",
                (poll_id,),
            ) as cur:
                poll = await cur.fetchone()
                if not poll:
                    return False, "Poll not found"
                if poll[0] != "published":
                    return False, "Poll is not open for voting"

            poll_type = poll[2]
            max_choices = poll[3]

            # Check existing votes for this user
            async with db.execute(
                "SELECT COUNT(*) FROM poll_votes WHERE poll_id = ? AND voter_id = ?",
                (poll_id, str(voter_id)),
            ) as cur:
                vote_count = (await cur.fetchone())[0]

            # For single choice, only allow one vote
            if poll_type == "single" and vote_count >= 1:
                return False, "You have already voted. Use /vote change if allowed."

            # For multiple choice, check max_choices
            if poll_type == "multiple" and vote_count >= max_choices:
                return False, f"You have already cast {max_choices} vote(s)"

            # Check if already voted for this specific option
            async with db.execute(
                "SELECT 1 FROM poll_votes WHERE poll_id = ? AND option_id = ? AND voter_id = ?",
                (poll_id, option_id, str(voter_id)),
            ) as cur:
                if await cur.fetchone():
                    return False, "You have already voted for this option"

            # Cast the vote
            await db.execute(
                """
                INSERT INTO poll_votes (poll_id, option_id, voter_id, rank, voted_at, guild_id)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (poll_id, option_id, str(voter_id), rank, now_iso(), str(guild_id)),
            )
            await db.commit()
            return True, "Vote recorded!"

    async def change_vote(
        self,
        poll_id: int,
        old_option_id: int,
        new_option_id: int,
        voter_id: int,
    ) -> tuple[bool, str]:
        """Change a vote. Returns (success, message)."""
        async with self.get_connection() as db:
            # Check if poll allows changes
            async with db.execute(
                "SELECT allow_change, status FROM polls WHERE id = ?",
                (poll_id,),
            ) as cur:
                poll = await cur.fetchone()
                if not poll:
                    return False, "Poll not found"
                if poll[1] != "published":
                    return False, "Poll is not open for voting"
                if not poll[0]:
                    return False, "This poll does not allow changing votes"

            # Update the vote
            async with db.execute(
                """
                UPDATE poll_votes
                SET option_id = ?, changed_at = ?
                WHERE poll_id = ? AND option_id = ? AND voter_id = ?
                """,
                (new_option_id, now_iso(), poll_id, old_option_id, str(voter_id)),
            ) as cur:
                await db.commit()
                if cur.rowcount == 0:
                    return False, "Could not find your original vote"
                return True, "Vote changed!"

    async def get_user_votes(self, poll_id: int, voter_id: int) -> list[dict]:
        """Get all votes a user has cast on a poll."""
        async with self.get_connection() as db:
            async with db.execute(
                """
                SELECT pv.option_id, pv.rank, pv.voted_at, pv.changed_at, po.option_text
                FROM poll_votes pv
                JOIN poll_options po ON pv.option_id = po.id
                WHERE pv.poll_id = ? AND pv.voter_id = ?
                ORDER BY pv.rank, pv.voted_at
                """,
                (poll_id, str(voter_id)),
            ) as cur:
                return [
                    {
                        "option_id": r[0],
                        "rank": r[1],
                        "voted_at": r[2],
                        "changed_at": r[3],
                        "option_text": r[4],
                    }
                    for r in await cur.fetchall()
                ]

    async def get_poll_results(self, poll_id: int, poll_type: str | None = None) -> dict:
        """Get poll results with vote counts per option.

        For ranked choice polls, also runs Instant Runoff Voting (IRV) tallying.
        """
        async with self.get_connection() as db:
            # Get poll type if not provided
            if poll_type is None:
                async with db.execute(
                    "SELECT poll_type FROM polls WHERE id = ?", (poll_id,)
                ) as cur:
                    row = await cur.fetchone()
                    poll_type = row[0] if row else "single"

            # Get total votes and unique voters
            async with db.execute(
                """
                SELECT COUNT(*), COUNT(DISTINCT voter_id)
                FROM poll_votes WHERE poll_id = ?
                """,
                (poll_id,),
            ) as cur:
                row = await cur.fetchone()
                total_votes = row[0]
                unique_voters = row[1]

            # Get votes per option (first-choice votes for ranked)
            async with db.execute(
                """
                SELECT po.id, po.option_number, po.option_text, po.image_url,
                       COUNT(CASE WHEN pv.rank = 1 OR pv.rank IS NULL THEN pv.id END) as vote_count
                FROM poll_options po
                LEFT JOIN poll_votes pv ON po.id = pv.option_id
                WHERE po.poll_id = ?
                GROUP BY po.id
                ORDER BY vote_count DESC, po.option_number
                """,
                (poll_id,),
            ) as cur:
                options = [
                    {
                        "id": r[0],
                        "number": r[1],
                        "text": r[2],
                        "image_url": r[3],
                        "votes": r[4],
                        "percentage": round(r[4] / unique_voters * 100, 1) if unique_voters > 0 else 0,
                    }
                    for r in await cur.fetchall()
                ]

            result = {
                "total_votes": total_votes,
                "unique_voters": unique_voters,
                "options": options,
            }

            # For ranked choice polls, run IRV tallying
            if poll_type == "ranked":
                # Get all votes with ranks
                async with db.execute(
                    """
                    SELECT pv.voter_id, pv.option_id, pv.rank
                    FROM poll_votes pv
                    WHERE pv.poll_id = ?
                    ORDER BY pv.voter_id, pv.rank
                    """,
                    (poll_id,),
                ) as cur:
                    votes = [
                        {"voter_id": r[0], "option_id": r[1], "rank": r[2]}
                        for r in await cur.fetchall()
                    ]

                # Get options list for tallying
                async with db.execute(
                    """
                    SELECT id, option_text FROM poll_options WHERE poll_id = ?
                    """,
                    (poll_id,),
                ) as cur:
                    options_for_tally = [
                        {"id": r[0], "option_text": r[1]}
                        for r in await cur.fetchall()
                    ]

                # Run IRV tallying
                from app.poll_utils import tally_ranked_choice
                result["ranked_results"] = tally_ranked_choice(votes, options_for_tally)

            return result

    async def get_poll_voters(self, poll_id: int, option_id: int | None = None) -> list[int]:
        """Get list of voter IDs. Optionally filter by option."""
        async with self.get_connection() as db:
            if option_id:
                sql = "SELECT DISTINCT voter_id FROM poll_votes WHERE poll_id = ? AND option_id = ?"
                params = (poll_id, option_id)
            else:
                sql = "SELECT DISTINCT voter_id FROM poll_votes WHERE poll_id = ?"
                params = (poll_id,)

            async with db.execute(sql, params) as cur:
                return [int(r[0]) for r in await cur.fetchall()]

    async def get_expired_polls(self) -> list[dict]:
        """Get polls that have passed their end date but are still published."""
        async with self.get_connection() as db:
            async with db.execute(
                """
                SELECT id, guild_id, channel_id, title
                FROM polls
                WHERE status = 'published' AND ends_at IS NOT NULL AND ends_at < ?
                """,
                (now_iso(),),
            ) as cur:
                return [
                    {
                        "id": r[0],
                        "guild_id": int(r[1]),
                        "channel_id": int(r[2]),
                        "title": r[3],
                    }
                    for r in await cur.fetchall()
                ]

    async def update_poll(
        self,
        poll_id: int,
        title: str | None = None,
        description: str | None = None,
        ends_at: str | None = None,
        allow_change: bool | None = None,
    ) -> bool:
        """Update poll settings. Only works on draft or published polls."""
        updates = []
        params = []

        if title is not None:
            updates.append("title = ?")
            params.append(title)
        if description is not None:
            updates.append("description = ?")
            params.append(description)
        if ends_at is not None:
            updates.append("ends_at = ?")
            params.append(ends_at)
        if allow_change is not None:
            updates.append("allow_change = ?")
            params.append(1 if allow_change else 0)

        if not updates:
            return False

        params.append(poll_id)

        async with self.get_connection() as db:
            async with db.execute(
                f"""
                UPDATE polls SET {', '.join(updates)}
                WHERE id = ? AND status IN ('draft', 'published')
                """,
                params,
            ) as cur:
                await db.commit()
                return cur.rowcount > 0

    async def get_poll_by_title(self, guild_id: int, title: str) -> dict | None:
        """Find a poll by title (case-insensitive partial match)."""
        async with self.get_connection() as db:
            async with db.execute(
                """
                SELECT id FROM polls
                WHERE guild_id = ? AND LOWER(title) LIKE LOWER(?)
                ORDER BY created_at DESC LIMIT 1
                """,
                (str(guild_id), f"%{title}%"),
            ) as cur:
                row = await cur.fetchone()
                if row:
                    return await self.get_poll(row[0])
                return None

    # ── Support Bot Modernization: CRUD helpers ─────────────────────────

    async def store_support_thread(
        self,
        thread_id: str,
        channel_id: str,
        guild_id: str,
        author_id: str,
        thread_type: str = 'question',
        status: str = 'open',
        summary: Optional[str] = None,
        suspected_project: Optional[str] = None,
    ) -> int:
        """Insert a new support thread record.

        Returns:
            Row ID of the inserted thread.
        """
        async with self.get_connection() as db:
            now = now_iso()
            cur = await db.execute(
                """
                INSERT INTO support_threads(
                    thread_id, channel_id, guild_id, author_id,
                    thread_type, status, summary, suspected_project,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(thread_id), str(channel_id), str(guild_id), str(author_id),
                    thread_type, status, summary, suspected_project,
                    now, now,
                ),
            )
            await db.commit()
            return int(cur.lastrowid)

    async def get_support_thread(self, thread_id: str) -> Optional[Dict[str, Any]]:
        """Get a support thread by its Discord thread ID."""
        async with self.get_connection() as db:
            async with db.execute(
                """
                SELECT id, thread_id, channel_id, guild_id, author_id,
                       thread_type, status, summary, suspected_project,
                       linked_report_id, linked_github_url,
                       created_at, updated_at
                FROM support_threads WHERE thread_id = ?
                """,
                (str(thread_id),),
            ) as cur:
                row = await cur.fetchone()
                if not row:
                    return None
                return {
                    "id": row[0],
                    "thread_id": row[1],
                    "channel_id": row[2],
                    "guild_id": row[3],
                    "author_id": row[4],
                    "thread_type": row[5],
                    "status": row[6],
                    "summary": row[7],
                    "suspected_project": row[8],
                    "linked_report_id": row[9],
                    "linked_github_url": row[10],
                    "created_at": row[11],
                    "updated_at": row[12],
                }

    async def update_support_thread(self, thread_id: str, **kwargs) -> bool:
        """Update specific fields on a support thread.

        Accepted keyword arguments match column names:
            status, summary, suspected_project, thread_type,
            linked_report_id, linked_github_url.

        Returns:
            True if a row was updated.
        """
        allowed = {
            "status", "summary", "suspected_project", "thread_type",
            "linked_report_id", "linked_github_url",
        }
        updates = {k: v for k, v in kwargs.items() if k in allowed}
        if not updates:
            return False
        updates["updated_at"] = now_iso()
        set_clause = ", ".join(f"{k} = ?" for k in updates)
        params = list(updates.values()) + [str(thread_id)]
        async with self.get_connection() as db:
            async with db.execute(
                f"UPDATE support_threads SET {set_clause} WHERE thread_id = ?",
                params,
            ) as cur:
                await db.commit()
                return cur.rowcount > 0

    async def get_support_threads_by_guild(
        self,
        guild_id: str,
        status: Optional[str] = None,
        limit: int = 50,
    ) -> List[Dict[str, Any]]:
        """Get support threads for a guild, optionally filtered by status."""
        async with self.get_connection() as db:
            if status:
                sql = """
                    SELECT id, thread_id, channel_id, guild_id, author_id,
                           thread_type, status, summary, suspected_project,
                           linked_report_id, linked_github_url,
                           created_at, updated_at
                    FROM support_threads
                    WHERE guild_id = ? AND status = ?
                    ORDER BY updated_at DESC LIMIT ?
                """
                params = (str(guild_id), status, limit)
            else:
                sql = """
                    SELECT id, thread_id, channel_id, guild_id, author_id,
                           thread_type, status, summary, suspected_project,
                           linked_report_id, linked_github_url,
                           created_at, updated_at
                    FROM support_threads
                    WHERE guild_id = ?
                    ORDER BY updated_at DESC LIMIT ?
                """
                params = (str(guild_id), limit)
            async with db.execute(sql, params) as cur:
                rows = await cur.fetchall()
                return [
                    {
                        "id": r[0],
                        "thread_id": r[1],
                        "channel_id": r[2],
                        "guild_id": r[3],
                        "author_id": r[4],
                        "thread_type": r[5],
                        "status": r[6],
                        "summary": r[7],
                        "suspected_project": r[8],
                        "linked_report_id": r[9],
                        "linked_github_url": r[10],
                        "created_at": r[11],
                        "updated_at": r[12],
                    }
                    for r in rows
                ]

    async def store_thread_summary(
        self,
        thread_id: str,
        summary_type: str = 'rolling',
        problem: Optional[str] = None,
        current_understanding: Optional[str] = None,
        attempted_fixes: Optional[str] = None,
        next_step: Optional[str] = None,
        resolution: Optional[str] = None,
    ) -> int:
        """Insert or replace a thread summary (latest wins per thread+type).

        Returns:
            Row ID of the inserted summary.
        """
        async with self.get_connection() as db:
            now = now_iso()
            cur = await db.execute(
                """
                INSERT INTO thread_summaries(
                    thread_id, summary_type, problem, current_understanding,
                    attempted_fixes, next_step, resolution,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(thread_id), summary_type, problem,
                    current_understanding, attempted_fixes,
                    next_step, resolution, now, now,
                ),
            )
            await db.commit()
            return int(cur.lastrowid)

    async def get_thread_summary(self, thread_id: str) -> Optional[Dict[str, Any]]:
        """Get the most recent summary for a thread."""
        async with self.get_connection() as db:
            async with db.execute(
                """
                SELECT id, thread_id, summary_type, problem,
                       current_understanding, attempted_fixes,
                       next_step, resolution, created_at, updated_at
                FROM thread_summaries
                WHERE thread_id = ?
                ORDER BY updated_at DESC LIMIT 1
                """,
                (str(thread_id),),
            ) as cur:
                row = await cur.fetchone()
                if not row:
                    return None
                return {
                    "id": row[0],
                    "thread_id": row[1],
                    "summary_type": row[2],
                    "problem": row[3],
                    "current_understanding": row[4],
                    "attempted_fixes": row[5],
                    "next_step": row[6],
                    "resolution": row[7],
                    "created_at": row[8],
                    "updated_at": row[9],
                }

    async def index_message(
        self,
        discord_message_id: str,
        guild_id: str,
        channel_id: str,
        thread_id: Optional[str],
        author_id: str,
        content: str,
        timestamp: str,
        jump_url: Optional[str] = None,
        attachment_metadata: Optional[str] = None,
        tags: Optional[str] = None,
    ) -> Optional[int]:
        """Index a Discord message for later retrieval. Ignores duplicates.

        Returns:
            Row ID if inserted, None if duplicate, or None without a write
            for a turn whose author ran /privacy delete after it began
            (checked and written under the author's lock, ops #182).
        """
        async with privacy_gate.turn_write_allowed(author_id) as allowed:
            if not allowed:
                return None
            return await self._insert_message_index(
                discord_message_id, guild_id, channel_id, thread_id, author_id,
                content, timestamp, jump_url, attachment_metadata, tags,
            )

    async def _insert_message_index(
        self, discord_message_id, guild_id, channel_id, thread_id, author_id,
        content, timestamp, jump_url, attachment_metadata, tags,
    ) -> Optional[int]:
        async with self.get_connection() as db:
            now = now_iso()
            cur = await db.execute(
                """
                INSERT OR IGNORE INTO message_index(
                    discord_message_id, guild_id, channel_id, thread_id,
                    author_id, content, timestamp, jump_url,
                    attachment_metadata, tags, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(discord_message_id), str(guild_id), str(channel_id),
                    str(thread_id) if thread_id else None,
                    str(author_id), content, timestamp,
                    jump_url, attachment_metadata, tags, now,
                ),
            )
            await db.commit()
            if cur.lastrowid and cur.rowcount > 0:
                return int(cur.lastrowid)
            return None

    async def search_message_index(
        self,
        query: str,
        guild_id: str,
        channel_id: Optional[str] = None,
        thread_id: Optional[str] = None,
        limit: int = 10,
    ) -> List[Dict[str, Any]]:
        """Search indexed messages via FTS5 with optional scope filters.

        Args:
            query: FTS5 search query string.
            guild_id: Required guild scope.
            channel_id: Optional channel filter.
            thread_id: Optional thread filter.
            limit: Max results.

        Returns:
            List of matching message dicts ordered by relevance.
        """
        async with self.get_connection() as db:
            conditions = ["mi.guild_id = ?"]
            params: list[Any] = [str(guild_id)]

            if channel_id:
                conditions.append("mi.channel_id = ?")
                params.append(str(channel_id))
            if thread_id:
                conditions.append("mi.thread_id = ?")
                params.append(str(thread_id))

            where = " AND ".join(conditions)
            params.append(query)
            params.append(limit)

            sql = f"""
                SELECT mi.id, mi.discord_message_id, mi.guild_id,
                       mi.channel_id, mi.thread_id, mi.author_id,
                       mi.content, mi.timestamp, mi.jump_url,
                       mi.attachment_metadata, mi.tags
                FROM message_index mi
                JOIN message_index_fts fts ON mi.id = fts.rowid
                WHERE {where}
                  AND fts.message_index_fts MATCH ?
                ORDER BY fts.rank
                LIMIT ?
            """
            import sqlite3
            try:
                async with db.execute(sql, params) as cur:
                    rows = await cur.fetchall()
            except sqlite3.OperationalError:
                # Fallback: escape quotes and wrap in quotes for a literal phrase match
                safe_query = f'"{query.replace(chr(34), chr(34)+chr(34))}"'
                params[-2] = safe_query
                async with db.execute(sql, params) as cur:
                    rows = await cur.fetchall()

            return [
                {
                        "id": r[0],
                        "discord_message_id": r[1],
                        "guild_id": r[2],
                        "channel_id": r[3],
                        "thread_id": r[4],
                        "author_id": r[5],
                        "content": r[6],
                        "timestamp": r[7],
                        "jump_url": r[8],
                        "attachment_metadata": r[9],
                        "tags": r[10],
                    }
                    for r in rows
                ]

    async def list_thread_messages(
        self,
        thread_id: str,
        guild_id: Optional[str] = None,
        limit: int = 200,
    ) -> List[Dict[str, Any]]:
        """List all indexed messages for a thread in chronological order.

        Args:
            thread_id: Required thread scope.
            guild_id: Optional guild filter (thread IDs are globally unique).
            limit: Max results.

        Returns:
            List of message dicts ordered by timestamp ascending.
        """
        async with self.get_connection() as db:
            conditions = ["thread_id = ?"]
            params: list[Any] = [str(thread_id)]
            if guild_id:
                conditions.append("guild_id = ?")
                params.append(str(guild_id))
            params.append(limit)

            sql = f"""
                SELECT id, discord_message_id, guild_id, channel_id, thread_id,
                       author_id, content, timestamp, jump_url,
                       attachment_metadata, tags
                FROM message_index
                WHERE {' AND '.join(conditions)}
                ORDER BY timestamp ASC
                LIMIT ?
            """
            async with db.execute(sql, params) as cur:
                rows = await cur.fetchall()

            return [
                {
                    "id": r[0],
                    "discord_message_id": r[1],
                    "guild_id": r[2],
                    "channel_id": r[3],
                    "thread_id": r[4],
                    "author_id": r[5],
                    "content": r[6],
                    "timestamp": r[7],
                    "jump_url": r[8],
                    "attachment_metadata": r[9],
                    "tags": r[10],
                }
                for r in rows
            ]

    async def store_duplicate_link(
        self,
        thread_id: str,
        similar_thread_id: str,
        similarity_score: Optional[float] = None,
        link_type: str = 'similar',
    ) -> int:
        """Store a duplicate/similarity link between two threads.

        Returns:
            Row ID of the inserted link.
        """
        async with self.get_connection() as db:
            now = now_iso()
            cur = await db.execute(
                """
                INSERT INTO duplicate_links(
                    thread_id, similar_thread_id, similarity_score,
                    link_type, created_at
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (
                    str(thread_id), str(similar_thread_id),
                    similarity_score, link_type, now,
                ),
            )
            await db.commit()
            return int(cur.lastrowid)

    async def get_similar_threads(self, thread_id: str) -> List[Dict[str, Any]]:
        """Get all similarity links for a thread (both directions).

        Returns:
            List of dicts with link metadata.
        """
        async with self.get_connection() as db:
            async with db.execute(
                """
                SELECT id, thread_id, similar_thread_id,
                       similarity_score, link_type, created_at
                FROM duplicate_links
                WHERE thread_id = ? OR similar_thread_id = ?
                ORDER BY similarity_score DESC
                """,
                (str(thread_id), str(thread_id)),
            ) as cur:
                rows = await cur.fetchall()
                return [
                    {
                        "id": r[0],
                        "thread_id": r[1],
                        "similar_thread_id": r[2],
                        "similarity_score": r[3],
                        "link_type": r[4],
                        "created_at": r[5],
                    }
                    for r in rows
                ]

