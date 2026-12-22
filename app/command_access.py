"""Per-server slash command access, as Discord applies it (issue #112).

A server owner can limit any of the bot's commands in Server Settings →
Integrations: per role, per member and per channel, on one command or on
the whole app. Commands a member cannot use must never reach the model's
context, so the chat prompt, the reply filter and /help ask this module.

The rules follow Discord's documentation:

- Members with the Administrator permission can use every command.
- App-level settings (the entry whose id is the application id) apply only
  to a command with no settings of its own ("the permissions apply to all
  commands that do not contain explicit overwrites"). A command with any
  setting of its own uses only those.
- An app-level allow never grants more than the command's default member
  permissions: the docs don't say it can, so this reads the narrower way.
- A channel setting for the channel (a thread takes its parent's) beats the
  "All Channels" setting (id ``guild_id - 1``). A deny there hides the
  command whatever the member's roles.
- For the member: a member setting beats role settings, and role settings
  beat the ``@everyone`` setting (id ``guild_id``). Among the member's
  roles, one that allows the command is enough.
- With no setting that applies, the command's default member permissions
  decide.

The settings are read from Discord in the background (at startup, on
joining a server, and on Discord's permission-update event) and kept here.
The chat path only reads this cache and never waits on Discord.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Optional

log = logging.getLogger(__name__)

PERM_ROLE = 1
PERM_USER = 2
PERM_CHANNEL = 3

# After a failed read, wait this long before a chat turn asks for another.
RETRY_AFTER_SECONDS = 600.0
# Reads of one server's settings before giving up while updates keep arriving.
READ_ATTEMPTS = 3

# (target id, type, allowed)
Override = tuple[int, int, bool]


def _root(name: str) -> str:
    return (name or "").strip().lstrip("/").split(" ", 1)[0].lower()


def _parse_permissions(perms: Iterable[Any]) -> list[Override]:
    """Accept raw API dicts or discord.py ``AppCommandPermissions`` objects."""
    out: list[Override] = []
    for p in perms or ():
        if isinstance(p, dict):
            out.append((int(p["id"]), int(p["type"]), bool(p["permission"])))
            continue
        target_id = getattr(p, "id", None)
        if target_id is None:
            target_id = getattr(getattr(p, "target", None), "id", None)
        if target_id is None:
            continue  # nothing to apply it to
        ptype = getattr(p, "type", None)
        ptype = int(getattr(ptype, "value", ptype))
        out.append((int(target_id), ptype, bool(getattr(p, "permission", False))))
    return out


def _decide_channel(overrides: list[Override], channel_ids: list[int], all_channels: int) -> Optional[bool]:
    by_id = {oid: allowed for oid, t, allowed in overrides if t == PERM_CHANNEL}
    for cid in channel_ids:
        if cid in by_id:
            return by_id[cid]
    if all_channels in by_id:
        return by_id[all_channels]
    return None


def _decide_member(overrides: list[Override], member_id: int, role_ids: set[int], everyone: int) -> Optional[bool]:
    for oid, t, allowed in overrides:
        if t == PERM_USER and oid == member_id:
            return allowed
    role_hits = [allowed for oid, t, allowed in overrides
                 if t == PERM_ROLE and oid != everyone and oid in role_ids]
    if role_hits:
        return any(role_hits)
    for oid, t, allowed in overrides:
        if t == PERM_ROLE and oid == everyone:
            return allowed
    return None


def command_usable(
    *,
    guild_id: int,
    app_id: int,
    command_id: Optional[int],
    default_permissions: Optional[int],
    overrides: dict[int, list[Override]],
    member_id: int,
    role_ids: Iterable[int],
    member_permissions: int,
    is_administrator: bool,
    channel_ids: Iterable[int] = (),
) -> bool:
    """Whether a member may use one command in a channel, by Discord's rules.

    ``channel_ids`` is the channel, then its parent for a thread.
    ``default_permissions`` is the command's default member permissions
    bit field, or None when it has none.
    """
    if is_administrator:
        return True
    own = overrides.get(command_id) or [] if command_id is not None else []
    from_app = not own
    level = own or overrides.get(app_id) or []
    channels = [int(c) for c in channel_ids if c is not None]
    if _decide_channel(level, channels, guild_id - 1) is False:
        return False
    decided = _decide_member(level, member_id, {int(r) for r in role_ids}, guild_id)
    if decided is False:
        return False
    if decided is True and not from_app:
        return True
    if default_permissions is None:
        return True
    if default_permissions == 0:
        return False
    return (int(member_permissions) & int(default_permissions)) == int(default_permissions)


@dataclass
class _GuildState:
    overrides: dict[int, list[Override]] = field(default_factory=dict)
    loaded: bool = False
    failed_at: float = 0.0


class CommandAccessCache:
    """The bot's registered commands and each server's command settings."""

    def __init__(self) -> None:
        # root command name -> (command id, default member permissions or None)
        self._commands: dict[str, tuple[int, Optional[int]]] = {}
        self._guilds: dict[int, _GuildState] = {}
        self._update_counts: dict[int, int] = {}
        self.app_id: Optional[int] = None

    # --- filling the cache ------------------------------------------------

    def set_commands(self, app_commands: Iterable[Any]) -> None:
        """Record commands as Discord returned them from a sync or fetch."""
        commands: dict[str, tuple[int, Optional[int]]] = {}
        for cmd in app_commands or ():
            name = _root(getattr(cmd, "name", "") or "")
            cid = getattr(cmd, "id", None)
            if not name or cid is None:
                continue
            perms = getattr(cmd, "default_member_permissions", None)
            value = getattr(perms, "value", perms)
            commands[name] = (int(cid), None if value is None else int(value))
        self._commands = commands

    def set_guild_permissions(self, guild_id: int, entries: Iterable[Any]) -> None:
        """Replace a server's settings with a full read from Discord.

        ``entries`` is the API's list of {id, permissions: [...]}, one per
        command (or the app), as ``get_guild_application_command_permissions``
        returns it."""
        state = _GuildState(loaded=True)
        for entry in entries or ():
            target = int(entry["id"] if isinstance(entry, dict) else getattr(entry, "id"))
            perms = entry["permissions"] if isinstance(entry, dict) else getattr(entry, "permissions", [])
            state.overrides[target] = _parse_permissions(perms)
        self._guilds[int(guild_id)] = state

    def update_target(self, guild_id: int, target_id: int, permissions: Iterable[Any]) -> None:
        """Apply Discord's permission-update event for one command or the app."""
        self._update_counts[int(guild_id)] = self.update_count(guild_id) + 1
        state = self._guilds.get(int(guild_id))
        if state is None or not state.loaded:
            # A partial update can't stand in for a full read; keep asking.
            return
        parsed = _parse_permissions(permissions)
        if parsed:
            state.overrides[int(target_id)] = parsed
        else:
            state.overrides.pop(int(target_id), None)

    def update_count(self, guild_id: int) -> int:
        """How many permission updates have arrived for a server; a read
        that overlaps one is repeated."""
        return self._update_counts.get(int(guild_id), 0)

    def mark_failed(self, guild_id: int) -> None:
        state = self._guilds.setdefault(int(guild_id), _GuildState())
        state.failed_at = time.monotonic()

    def forget_guild(self, guild_id: int) -> None:
        self._guilds.pop(int(guild_id), None)

    def is_loaded(self, guild_id: int) -> bool:
        state = self._guilds.get(int(guild_id))
        return bool(state and state.loaded)

    def needs_load(self, guild_id: int, now: Optional[float] = None) -> bool:
        """True when no read has succeeded and none failed recently."""
        state = self._guilds.get(int(guild_id))
        if state is None:
            return True
        if state.loaded:
            return False
        now = time.monotonic() if now is None else now
        return now - state.failed_at >= RETRY_AFTER_SECONDS

    # --- answering --------------------------------------------------------

    def usable_for(self, member: Any, channel: Any) -> Optional[Callable[[str], bool]]:
        """A check ``usable(command name) -> bool`` for this member here.

        Returns None when there is nothing to check: no server (a direct
        message) or no registered commands known. Before a server's settings
        are read, only each command's default member permissions apply."""
        guild = getattr(member, "guild", None)
        if guild is None or not self._commands:
            return None
        guild_id = int(guild.id)
        app_id = int(self.app_id) if self.app_id is not None else None
        state = self._guilds.get(guild_id)
        overrides = state.overrides if state and state.loaded else {}
        perms = getattr(member, "guild_permissions", None)
        perm_value = int(getattr(perms, "value", 0) or 0)
        is_admin = bool(getattr(perms, "administrator", False))
        role_ids = [int(r.id) for r in getattr(member, "roles", []) or []]
        channel_ids: list[int] = []
        if channel is not None and getattr(channel, "id", None) is not None:
            channel_ids.append(int(channel.id))
            parent_id = getattr(channel, "parent_id", None)
            if parent_id is not None and getattr(channel, "guild", None) is not None \
                    and hasattr(channel, "archived"):  # threads only
                channel_ids.append(int(parent_id))
        commands = self._commands
        member_id = int(member.id)
        memo: dict[str, bool] = {}

        def usable(name: str) -> bool:
            root = _root(name)
            if root in memo:
                return memo[root]
            known = commands.get(root)
            if known is None:
                result = True  # not a registered command; the fixed lists decide
            else:
                cid, default = known
                result = command_usable(
                    guild_id=guild_id,
                    app_id=app_id if app_id is not None else -1,
                    command_id=cid,
                    default_permissions=default,
                    overrides=overrides,
                    member_id=member_id,
                    role_ids=role_ids,
                    member_permissions=perm_value,
                    is_administrator=is_admin,
                    channel_ids=channel_ids,
                )
            memo[root] = result
            return result

        return usable

    def hidden_roots(self, usable: Optional[Callable[[str], bool]]) -> set[str]:
        """The registered top-level commands this check rules out."""
        if usable is None:
            return set()
        return {name for name in self._commands if not usable(name)}


async def load_guild_permissions(cache: CommandAccessCache, http: Any, app_id: int, guild_id: int) -> bool:
    """Read one server's command settings from Discord into the cache.

    Errors are logged, and the server is retried later. A read that overlaps
    a permission-update event may predate it, so it is repeated."""
    for _attempt in range(READ_ATTEMPTS):
        seen = cache.update_count(guild_id)
        try:
            entries = await http.get_guild_application_command_permissions(app_id, guild_id)
        except Exception as e:
            if getattr(e, "status", None) == 404:
                entries = []  # no settings stored for this server
            else:
                cache.mark_failed(guild_id)
                log.warning("Could not read command permissions for guild %s: %s", guild_id, e)
                return False
        if cache.update_count(guild_id) == seen:
            cache.set_guild_permissions(guild_id, entries or [])
            return True
    cache.mark_failed(guild_id)
    log.warning("Command permissions for guild %s kept changing during the read; retrying later", guild_id)
    return False
