"""Who a repository access grant is for, and which grant applies.

A grant in ``repo_access_control`` names one principal in its ``user_id``
column: a Discord user (the bare numeric id), a role (``role:<id>``) or a
channel (``channel:<id>``). Discord ids are digits only, so the prefixed
forms can never collide with a user. Keeping all three in the one table means
every rule that already protects user grants (the GitHub-id guard on writes
and reads, the drop of all grants when a row starts naming a different GitHub
repository, the cascade on removal) covers role and channel grants too.

Both permission paths (``app.tools.authorize_indexed_repo`` and
``RepositoryKnowledge.check_access``) pick the effective grant with
``best_grant`` so they cannot drift (ChatMaster-ops issue 140).
"""
from __future__ import annotations

import contextvars
import json
import logging
from dataclasses import dataclass
from typing import Any, Iterable, Optional

from app.time_utils import parse_stored_timestamp, utcnow

log = logging.getLogger(__name__)

ROLE_PREFIX = "role:"
CHANNEL_PREFIX = "channel:"
_LEVEL_RANK = {"filtered": 1, "full": 2}


def role_key(role_id: Any) -> str:
    return f"{ROLE_PREFIX}{int(role_id)}"


def channel_key(channel_id: Any) -> str:
    return f"{CHANNEL_PREFIX}{int(channel_id)}"


def parse_principal(key: Any) -> tuple[str, str]:
    """``(type, id)`` of a stored principal key; type is user, role or channel."""
    text = str(key)
    if text.startswith(ROLE_PREFIX):
        return "role", text[len(ROLE_PREFIX):]
    if text.startswith(CHANNEL_PREFIX):
        return "channel", text[len(CHANNEL_PREFIX):]
    return "user", text


def principal_mention(key: Any) -> str:
    kind, ident = parse_principal(key)
    if not ident.isdigit():
        return "unknown"
    return {"user": f"<@{ident}>", "role": f"<@&{ident}>", "channel": f"<#{ident}>"}[kind]


@dataclass(frozen=True)
class RepoRequester:
    """The live Discord facts a repository request is checked against.

    ``guild_id`` is the guild the roles and channels were read from. Role and
    channel grants apply only to a repository that guild owns. Empty roles and
    channels mean they could not be resolved, so only a user grant can match.
    """

    user_id: Optional[str]
    guild_id: Optional[str] = None
    role_ids: frozenset = frozenset()
    channel_ids: tuple = ()

    def principal_keys(self, repo_guild_id: Any) -> list[str]:
        keys: list[str] = []
        if self.user_id is not None and str(self.user_id).isdigit():
            keys.append(str(self.user_id))
        if (
            repo_guild_id is not None
            and self.guild_id is not None
            and str(repo_guild_id) == str(self.guild_id)
        ):
            keys += [role_key(r) for r in sorted(self.role_ids)]
            keys += [channel_key(c) for c in self.channel_ids]
        return keys


def entry_current(entry: dict) -> bool:
    """True when a grant has not expired (no expiry means current)."""
    expires_at = entry.get("expires_at")
    if not expires_at:
        return True
    expiry = parse_stored_timestamp(expires_at)
    return expiry is not None and expiry > utcnow()


def best_grant(entries: Iterable[dict]) -> tuple[Optional[str], str]:
    """The highest current level among ``entries`` and why, if none.

    Returns ``(level, reason)``: level is ``full`` or ``filtered`` with reason
    ``""``, or None with reason ``none`` (no usable entry), ``revoked`` (only
    entries of level none) or ``expired`` (a grant existed and ran out).
    An entry of level ``none`` is ignored: it does not override another grant.
    """
    best = 0
    saw_expired = saw_revoked = False
    for entry in entries:
        level = (entry.get("access_level") or "none").lower()
        rank = _LEVEL_RANK.get(level, 0)
        if rank == 0:
            saw_revoked = True
            continue
        if not entry_current(entry):
            saw_expired = True
            continue
        best = max(best, rank)
    if best:
        return ("full" if best == 2 else "filtered"), ""
    if saw_expired:
        return None, "expired"
    return None, ("revoked" if saw_revoked else "none")


async def requester_from_channel(discord_channel: Any, user_id: Any) -> RepoRequester:
    """Read the requester's current roles and the channel lineage from Discord.

    Roles come from the member cache the gateway keeps up to date, and from
    a fetch only when the member is not cached.

    Fails closed: without a guild channel or a resolvable member, the result
    carries no roles and no channels, so only a user grant can match. A
    thread counts as its parent channel as well as itself. The @everyone
    role (its id is the guild id) is never included.
    """
    uid = str(user_id) if user_id is not None else None
    guild = getattr(discord_channel, "guild", None)
    if guild is None or user_id is None:
        return RepoRequester(user_id=uid)
    member = None
    try:
        member = guild.get_member(int(user_id))
        if member is None:
            member = await guild.fetch_member(int(user_id))
    except Exception as exc:
        # Fails closed: only a user grant can match. Logged so a Discord
        # outage is not mistaken for a missing grant.
        log.warning("Could not resolve member %s in guild %s for repository access: %s",
                    user_id, getattr(guild, "id", None), type(exc).__name__)
        member = None
    if member is None:
        return RepoRequester(user_id=uid, guild_id=str(guild.id))
    roles = frozenset(
        int(r.id) for r in (getattr(member, "roles", None) or [])
        if int(r.id) != int(guild.id)
    )
    channels: list[int] = []
    for cid in (getattr(discord_channel, "id", None), getattr(discord_channel, "parent_id", None)):
        if isinstance(cid, int) and not isinstance(cid, bool) and cid not in channels:
            channels.append(cid)
    return RepoRequester(
        user_id=uid, guild_id=str(guild.id), role_ids=roles, channel_ids=tuple(channels),
    )


# --- Marks on stored replies (issue 42) ------------------------------------
#
# A reply stored in llm_messages after a restricted repository was read in its
# session carries marks: one (repo_index row id, GitHub id, level) per
# repository. /llm history and /llm export show a marked reply only to a
# viewer who could read every repository it names at that level.

# Issue 42: while a chat turn runs, the set here receives one (repo_index row
# id, GitHub id, level) for every restricted repository whose content can
# reach the reply: each read a tool was allowed to make, and the marks of
# every stored message that is read back into the prompt (history reload,
# recall, search). The turn sets it to its session's set at its start and
# readers only add to it (never set() inside a reader), so it survives a
# task boundary. Marking on access rather than on returned content
# over-marks slightly, which is the safe direction.
_restricted_reads: contextvars.ContextVar[Optional[set]] = contextvars.ContextVar(
    "restricted_reads", default=None)


def note_restricted_marks(stored: Any) -> None:
    """Add the marks of stored rows to this turn's set, if a turn is
    tracking. ``stored`` is an iterable of stored marks texts (None or "" for
    an unmarked row)."""
    used = _restricted_reads.get()
    if used is None:
        return
    for text in stored:
        used.update(decode_restricted_marks(text) or ())


# A mark that could not be read back. No viewer passes it but a bot admin.
UNKNOWN_MARK: tuple = (0, 0, "full")


def encode_restricted_marks(marks: Any) -> Optional[str]:
    """The JSON stored for ``marks`` (an iterable of (repo_id, github_id,
    level)), or None when there are none."""
    if not marks:
        return None
    items = sorted({(int(r), int(g), str(lv)) for r, g, lv in marks})
    return json.dumps(
        [{"repo_id": r, "github_id": g, "level": lv} for r, g, lv in items],
        separators=(",", ":"),
    )


def decode_restricted_marks(text: Any) -> frozenset:
    """The marks stored in ``text``. Empty for an unmarked row; a value that
    cannot be read gives UNKNOWN_MARK, so the row stays hidden (fail closed)."""
    if text is None or text == "":
        return frozenset()
    try:
        items = json.loads(text)
        out = set()
        for item in items:
            repo_id, gh_id, level = item["repo_id"], item["github_id"], item["level"]
            if (
                not isinstance(repo_id, int) or isinstance(repo_id, bool)
                or not isinstance(gh_id, int) or isinstance(gh_id, bool)
                or level not in _LEVEL_RANK
            ):
                return frozenset({UNKNOWN_MARK})
            out.add((repo_id, gh_id, level))
        return frozenset(out) if out else frozenset({UNKNOWN_MARK})
    except Exception:
        return frozenset({UNKNOWN_MARK})


def level_covers(held: Optional[str], needed: str) -> bool:
    """True when a grant at ``held`` may read content produced under ``needed``."""
    return _LEVEL_RANK.get(held or "", 0) >= _LEVEL_RANK.get(needed, 3)


def viewer_requester(member: Any, guild: Any) -> RepoRequester:
    """The facts a history viewer is checked against: their user id and roles
    only. A channel grant is left out on purpose: running the command in a
    granted channel must not open another member's private answers (#42)."""
    uid = str(getattr(member, "id", "")) or None
    if guild is None:
        return RepoRequester(user_id=uid)
    roles = frozenset(
        int(r.id) for r in (getattr(member, "roles", None) or [])
        if int(r.id) != int(guild.id)
    )
    return RepoRequester(user_id=uid, guild_id=str(guild.id), role_ids=roles)
