"""Command hallucination prevention and validation."""
import re
from typing import Set

# Define all real Discord commands that exist in the bot
AVAILABLE_COMMANDS: Set[str] = {
    # General
    "help", "help_inline", "ping",
    # BBS Features (grouped)
    "bbs location", "bbs where", "bbs post", "bbs leaders",
    "bbs contest_list", "bbs contest_view", "bbs contest_progress", "bbs contest_standing",
    "bbs", "bbs badges", "bbs category", "bbs streaks", "bbs ansi_play",
    "bbs_admin",
    "bbs_admin contest_create", "bbs_admin contest_edit", "bbs_admin contest_end",
    "bbs_admin contest_create_goal", "bbs_admin recurring_create",
    "bbs_admin recurring_list", "bbs_admin recurring_delete",
    "bbs_admin petscii_install", "bbs_admin petscii_list",
    # Misc
    "quote", "be", "search", "claude", "register", "context",
    # Polls & Voting
    "vote", "polls", "poll list",
    "poll create", "poll add_image", "poll remove_image", "poll publish",
    "poll close", "poll delete", "poll results", "poll edit",
    # Roles
    "role list", "role join", "role leave", "role add", "role remove",
    # Social/User Directory
    "who", "profile", "plan", "plans", "finger", "away", "page", "reply", "tell", "whisper", "whispers", "wall",
    # Private Access (grouped)
    "toggleaccess", "private create", "private set_category",
    "private category", "private transfer",
    "invite_server", "invite_channel", "uninvite_channel",
    # Channel Management (grouped)
    "channel require_key", "channel remove_key", "channel check", "channel join",
    "channel exclude", "channel include", "channel list_excluded", "channel list_included",
    "channel group_context",
    "channel guide", "channel guide_generate",
    # Keys (grouped)
    "key grant", "key revoke", "key list", "key mine",
    # Assets
    "asset_upload", "asset_send", "asset_info",
    # LLM (grouped)
    "hush", "be", "llm reset", "llm stats", "llm history", "llm export",
    "llm models", "llm models_search", "llm models_capabilities", "llm models_refresh", "llm upgrade",
    "llm cost", "llm cost_export",
    # Reports (user)
    "report", "report project", "report start", "report resume", "report preview",
    "report pause", "report drafts", "report abandon", "report from-thread", "report labels", "report user",
    "report suggest", "suggest", "feedback",
    "reports", "reports list", "reports search",
    "reports alerts", "reports export", "reports resolve",
    # Report Admin (mod/admin)
    "report_admin add_repo", "report_admin remove_repo", "report_admin list_repos",
    "report_admin edit_repo", "report_admin caps",
    "report_admin user_list", "report_admin user_view", "report_admin user_resolve",
    # Memory (grouped)
    "memory list", "memory delete", "memory export",
    # Multi-LLM (grouped)
    "multi_llm add", "multi_llm remove", "multi_llm list", "multi_llm guide",
    "multi_llm channels", "multi_llm clear",
    "multi_llm continue", "multi_llm stop", "personalities",
    # Personality Management (grouped)
    "personality create", "personality edit", "personality delete", "personality restore",
    "personality show", "personality default", "personality select",
    # Privacy (grouped)
    "privacy info", "privacy export", "privacy delete", "privacy compliance",
    # News (grouped)
    "news view", "news edit", "news delete", "news list",
    # Repository (grouped)
    "repo", "repo index", "repo list", "repo remove", "repo status", "repo access", "repo audit",
    # Data Admin
    "data_admin guild_stats", "data_admin export_guild",
    # Games/Misc
    "fortune", "stats", "time", "motd", "roll", "eightball", "options", "chat_export",
    # Admin Commands
    "admin_restart", "admin_fast_restart", "admin_shutdown", "admin_resync_commands", "emulate",
    "toolconfig", "relay",
    # Semantic Search Admin (grouped)
    "semantic status", "semantic reindex", "semantic toggle",
    # Anti-Spam / Anti-Raid
    "antispam status", "antispam enabled", "antispam channel", "antispam suspicious", "antispam suspicious_action",
}

# Commands available to regular users (non-admin/non-moderator)
USER_COMMANDS: Set[str] = {
    # General
    "help", "help_inline", "ping", "search", "claude", "register", "context",
    # BBS Features (grouped)
    "bbs", "bbs location", "bbs where", "bbs post", "bbs leaders",
    "bbs contest_list", "bbs contest_view", "bbs contest_progress", "bbs contest_standing",
    "bbs badges", "bbs category", "bbs streaks",
    # Polls & Voting (user participation)
    "vote", "polls",
    # Roles (self-service)
    "role list", "role join", "role leave",
    # Social/User Directory
    "who", "profile", "plan", "plans", "finger", "away", "page", "reply", "tell", "whisper", "whispers",
    # Private Access (grouped)
    "toggleaccess", "private create", "invite_server", "channel join", "channel guide",
    # Keys
    "key list", "key mine",
    # Assets (view only)
    "asset_send", "asset_info",
    # LLM/Personality
    "hush", "be", "llm reset", "llm stats", "llm models", "llm models_search",
    "llm models_capabilities", "personality show", "personality select",
    # Reports (user submission and viewing)
    "report", "report project", "report start", "report resume", "report preview",
    "report pause", "report drafts", "report abandon", "report from-thread", "report labels", "report user",
    "report suggest", "suggest", "feedback",
    "reports", "reports list", "reports search",
    # Memory (grouped)
    "memory list", "memory delete", "memory export",
    # Multi-LLM (user participation)
    "multi_llm guide", "multi_llm list", "multi_llm channels",
    "multi_llm continue", "multi_llm stop", "personalities",
    # Privacy (grouped)
    "privacy info", "privacy export", "privacy delete", "privacy compliance",
    # News (grouped)
    "news view",
    # Repo (view only)
    "repo", "repo list", "repo status",
    # Games/Misc
    "fortune", "stats", "time", "motd", "roll", "eightball", "quote", "options", "chat_export",
}

# Commands for moderators (includes all user commands)
MODERATOR_COMMANDS: Set[str] = USER_COMMANDS | {
    "private category", "private set_category", "private transfer", "invite_channel", "uninvite_channel",
    "llm history", "llm export", "llm models_refresh", "llm upgrade",
    "wall", "channel check",
    # BBS Admin commands
    "bbs_admin",
    "bbs_admin contest_create", "bbs_admin contest_edit", "bbs_admin contest_end",
    "bbs_admin contest_create_goal", "bbs_admin recurring_create",
    "bbs_admin recurring_list", "bbs_admin recurring_delete",
    # Channel management
    "channel exclude", "channel include", "channel require_key", "channel remove_key",
    "channel group_context",
    # Polls (moderator management)
    "poll create", "poll add_image", "poll remove_image", "poll publish",
    "poll close", "poll delete", "poll results", "poll edit", "poll list",
    # Reports (moderator review)
    "reports alerts", "reports export",
    "report_admin user_list", "report_admin user_view", "report_admin user_resolve",
    # Assets (upload), and ANSI playback for the same people (ops #198)
    "asset_upload", "bbs ansi_play",
    # Personality editing
    "personality edit", "personality delete", "personality restore",
    # Roles (management)
    "role add", "role remove",
    # Key management
    "key grant", "key revoke",
    # Repo moderation
    "repo index",
    # Permission testing
    "emulate",
    # Anti-Spam / Anti-Raid
    "antispam status", "antispam enabled", "antispam channel", "antispam suspicious", "antispam suspicious_action",
}

# Commands for admins (includes all commands)
ADMIN_COMMANDS: Set[str] = AVAILABLE_COMMANDS


def filter_hallucinated_commands(content: str) -> str:
    """Remove or mark hallucinated command references from LLM response.

    Args:
        content: The LLM-generated response text

    Returns:
        Filtered content with hallucinated commands removed or marked
    """
    # Pattern to match command-like syntax: /command or !command, optionally
    # followed by a subcommand token (grouped commands like "/llm stats")
    # Only match at word boundaries (start of line or after whitespace)
    # Don't match slashes in URLs (after : or /)
    pattern = (
        r'(?<![:/])(?:^|(?<=\s))(?P<prefix>[/!`])'
        r'(?P<cmd>[a-zA-Z_][a-zA-Z0-9_]*)'
        # Not a path such as /usr/bin or /notes.txt (PR 128 council).
        r'(?![\w/\\-]|\.\w)'
        r'(?: (?P<sub>[a-zA-Z_][a-zA-Z0-9_-]*))?'
    )

    def replace_invalid(match):
        prefix = match.group('prefix')
        cmd = match.group('cmd')
        sub = match.group('sub')

        # Skip if in code block (backtick)
        if prefix == '`':
            return match.group(0)
        # A path word ("logs go to /tmp") or a tone tag ("/s") is not a
        # command (#129).
        if prefix == '/' and (len(cmd) == 1 or cmd.lower() in _PATH_WORDS):
            return match.group(0)

        # Check grouped command first ("llm stats"), then the root alone
        if sub and f"{cmd} {sub}".lower() in AVAILABLE_COMMANDS:
            return match.group(0)
        if cmd.lower() in AVAILABLE_COMMANDS:
            return match.group(0)  # Keep valid commands

        # Invalid command - remove the slash/exclamation prefix to neutralize it
        return f"{cmd} {sub}" if sub else cmd

    if not content:
        return content
    # Fenced code is left alone: "cd /tmp" there is a path (#129).
    lines = content.split("\n")
    in_code = _fenced_lines(lines)
    return "\n".join(line if in_code[i] else re.sub(pattern, replace_invalid, line)
                     for i, line in enumerate(lines))


# Admin commands that server administrators and configured cost viewers may
# also run (issue 10); the chat guidance offers them to those members too.
COST_COMMANDS = ("llm cost", "llm cost_export")


# In a hidden set, every command at all is hidden: the member can use none of
# the bot's commands here, as in a channel where the server turned them off.
# Then no slash command may be named, registered or not (PR 128 council).
ALL_COMMANDS_HIDDEN = "*"

# A slash command as a reply would name one: "/name" or "`/name`", at the start
# of a line or after a space, bracket, quote (straight or curly) or Discord
# markdown mark (*, _, `, ||, ~~), or a colon after a word. Not part of a word, a path, a URL or code
# ("a/b", "and/or", "https://x/y", "/usr/bin", "/notes.txt", "~/projects",
# "</div>", "C++/Python", "#/settings"). A sentence's full stop after it
# still counts.
# A Discord spoiler is two pipes, as strikethrough is two tildes: one pipe is
# a table cell or a sed separator (|Route|/health|, s|old|/new|), and an
# underscore after a letter or slash is part of a name (/foo_/bar), not an
# italic mark (#129). A command right after a colon counts when at least two
# letters come before it ("Try this:/report"), so a drive path (C:/x) and a
# URL (https://x) stay.
_COMMAND_START = (r"(?:^|(?<=[\s(\[{\"'`*\u2018\u2019\u201c\u201d\u00ab\u00bb])|(?<=~~)|(?<=\|\|)"
                  r"|(?<=_)(?<![^\W_]_)(?<![/\\]_)|(?<=[^\W\d_]{2}:))")
# An underscore ends the name only when markdown closes on it (_/report_,
# __/report__); /report_admin, /foo_/bar and /foo_.txt go on (PR 128).
_COMMAND_END = r"(?![^\W_]|[/\\-]|\.\w|_+(?=[^\W_]|[/\\-]|\.\w))"
# A Discord command mention, </name sub:id>, which Discord shows as a
# clickable command (PR 128 council).
_COMMAND_MENTION = r"</{name}(?: [a-z0-9_-]+)*:\d+>"
_ANY_COMMAND_MENTION = re.compile(_COMMAND_MENTION.format(name=r"[a-z_][a-z0-9_-]*"))
_ANY_SLASH_COMMAND = re.compile(
    _COMMAND_START + r"/(?P<name>[a-z_][a-z0-9_-]*)" + _COMMAND_END)


def _hidden_roots(hidden) -> set:
    """Top-level command names a server's own settings keep from this member
    (#112); see ``app/command_access.py``."""
    return {str(h).strip().lstrip("/").split(" ", 1)[0].lower() for h in (hidden or ()) if str(h).strip()}


def _in_hidden(name: str, roots: set) -> bool:
    if not roots:
        return False
    return ALL_COMMANDS_HIDDEN in roots or name.split(" ", 1)[0].lower() in roots


def command_hidden(name: str, hidden) -> bool:
    """Whether command ``name`` is one ``hidden`` (from
    ``BBSBot._hidden_commands``) keeps from the member."""
    return _in_hidden(name, _hidden_roots(hidden))


# A URL: a real scheme, not part of a word or path, up to the first space,
# bracket, quote, backtick, pipe or comma, so a command glued to a URL in a
# table cell, list or JSON is still seen (PR 130 council).
_URL_TOKEN = re.compile(
    r"(?<![\w/])[a-z][a-z0-9+.-]*://"
    r"[^\s<>()\[\]{}\"'`|,\u2018\u2019\u201c\u201d\u00ab\u00bb]*")
# Where one of the bot's own command names can start: one pipe counts too,
# for a compact table cell such as |/report| (#129).
_ROOT_START = r"(?:" + _COMMAND_START + r"|(?<=\|))"
# The first word of every command the bot has, such as "report" for
# "report start".
_REGISTERED_ROOTS = frozenset(name.split()[0] for name in AVAILABLE_COMMANDS)
# Top-level folders and URL roots that a reply names as paths, not commands:
# "logs go to /tmp", "call /api" (PR 128 review). A command the bot has is
# never on this list.
_PATH_WORDS = frozenset({
    "api", "app", "bin", "boot", "data", "dev", "etc", "home", "lib", "mnt",
    "opt", "proc", "root", "sbin", "src", "srv", "sys", "tmp", "users", "usr",
    "var", "v1", "v2",
}) - _REGISTERED_ROOTS


def _is_loose_command(match) -> bool:
    """An unregistered ``/word`` that reads as a command, not as a path or
    a tone tag such as ``/s``."""
    name = match.group("name")
    return len(name) > 1 and name not in _PATH_WORDS


def _mentions_hidden(line_lower: str, roots: set, in_code: bool = False) -> bool:
    """A line that names a hidden command as a command: ``/name`` or
    backticked ``name``. Bare words are left alone, since names such as
    "report" or "poll" are everyday words.

    With every command hidden, every command the bot has counts, and so do
    a Discord command mention and any other ``/word`` that reads as a
    command, such as an invented ``/mute``. In a fenced code block
    (``in_code``) only the bot's own commands count, so ``cd /tmp`` and
    ``fetch("/api")`` stay (PR 128 review)."""
    # A URL is never a command, even where its query holds "path:/report"
    # after a colon (#129).
    line_lower = _URL_TOKEN.sub(" ", line_lower)
    if ALL_COMMANDS_HIDDEN in roots:
        if _ANY_COMMAND_MENTION.search(line_lower):
            return True
        if not in_code and any(_is_loose_command(m) for m in _ANY_SLASH_COMMAND.finditer(line_lower)):
            return True
        roots = set(roots) | _REGISTERED_ROOTS
    for root in roots:
        if root == ALL_COMMANDS_HIDDEN:
            continue
        # The same edges as _ANY_SLASH_COMMAND: a path, URL, tag or file
        # name that happens to contain the name is not the command (PR 128).
        # One pipe also starts the bot's own names, so a compact table cell
        # "|/report|" still counts while "|Route|/health|" stays (#129).
        if re.search(_ROOT_START + "/" + re.escape(root) + _COMMAND_END, line_lower) or \
                re.search("`/?" + re.escape(root) + _COMMAND_END, line_lower) or \
                re.search(_COMMAND_MENTION.format(name=re.escape(root)), line_lower):
            return True
    return False


def filter_unauthorized_commands(content: str, is_admin: bool = False, is_moderator: bool = False,
                                 can_view_costs: bool = False, hidden=None) -> str:
    """Filter out admin/moderator commands from bot responses based on user permissions.

    Args:
        content: The LLM-generated response text
        is_admin: Whether user has admin permissions
        is_moderator: Whether user has moderator permissions
        can_view_costs: Whether user may run /llm cost (a server administrator
            or configured cost viewer who is not a bot admin)
        hidden: Top-level commands this server's command settings keep from
            the member (#112); lines naming one are removed too

    Returns:
        Content with unauthorized commands and sentences mentioning them removed
    """
    forbidden = []
    hidden_roots = _hidden_roots(hidden)

    # Only forbid admin commands if user is not an admin
    if not is_admin:
        forbidden.extend([
            "personality create", "personality edit", "personality delete", "personality restore",
            "personality default",
            "key grant", "key revoke", "asset_upload", "llm cost", "llm cost_export",
            "multi_llm add", "multi_llm remove",
            "multi_llm channels", "multi_llm clear", "news edit", "news delete", "news list",
            "channel list_excluded", "channel list_included", "channel guide_generate",
            "repo remove", "repo access", "repo audit",
            "admin_restart", "admin_fast_restart", "admin_shutdown", "admin_resync_commands",
        ])
        if can_view_costs:
            forbidden = [c for c in forbidden if c not in COST_COMMANDS]

    # Only forbid moderator commands if user is not a moderator or admin
    if not is_moderator and not is_admin:
        forbidden.extend([
            "llm history", "llm export", "llm upgrade",
            "private category", "private set_category", "private transfer", "invite_channel", "uninvite_channel",
            "wall", "channel check", "channel exclude", "channel include",
            "channel require_key", "channel remove_key", "channel group_context", "repo index",
        ])

    if not forbidden and not hidden_roots:
        return content

    # Split content into lines
    lines = content.split('\n')
    in_code = _fenced_lines(lines)
    filtered_lines = []

    for idx, line in enumerate(lines):
        # Check if this line mentions any forbidden command (with or without slash)
        line_lower = line.lower()
        contains_forbidden = False

        for cmd in forbidden:
            # Check for /command or just command name
            if f"/{cmd}" in line_lower or f" {cmd}" in line_lower or f"`{cmd}" in line_lower:
                contains_forbidden = True
                break
        if not contains_forbidden and _mentions_hidden(line_lower, hidden_roots, in_code[idx]):
            contains_forbidden = True

        # Only keep lines that don't mention forbidden commands
        if not contains_forbidden:
            filtered_lines.append(line)
        else:
            # Log what we filtered out for debugging
            import logging
            log = logging.getLogger("discord")
            log.debug(f"Filtered out line mentioning forbidden command: {line[:100]}")

    # Rejoin the filtered lines
    filtered_content = '\n'.join(filtered_lines)

    # Clean up any resulting double newlines or trailing whitespace
    filtered_content = re.sub(r'\n{3,}', '\n\n', filtered_content)
    filtered_content = filtered_content.strip()

    return filtered_content


def _commonmark_code(lines: list) -> list:
    """Code lines as CommonMark reads them: a fence starts a line with
    three or more backticks and no backtick after them; the block closes on
    a line of at least as many backticks with nothing else after them. Any
    indent is allowed, for a block inside a list item; the Discord reading
    still has to agree (PR 130 council)."""
    out, open_len = [], 0
    for line in lines:
        bare = line.lstrip()
        run = re.match(r"`{3,}", bare)
        if open_len:
            out.append(True)
            if run and len(run.group()) >= open_len and not bare[run.end():].strip():
                open_len = 0
        elif run and "`" not in bare[run.end():]:
            open_len = len(run.group())
            out.append(True)
        else:
            out.append(False)
    return out


# A one-line inline code span opened and closed by one or two backticks.
_INLINE_CODE = re.compile(r"(?<!`)(`{1,2})(?!`)[^\n]*?(?<!`)\1(?!`)")


def _discord_code(lines: list) -> list:
    """Code lines as Discord reads them, which closes a block on the next
    ``` wherever it is and whatever its length, and shows an unclosed ```
    as text. A line counts only when all of it is inside a block."""
    text = "\n".join(lines)
    # An escaped backtick (\`) or an inline code span (`` ``` ``) shows
    # backticks and opens no block; blank them, keeping their length, so
    # they can't flip which ``` opens and which closes (PR 130 council).
    text = re.sub(r"\\`", "  ", text)
    text = _INLINE_CODE.sub(lambda m: " " * len(m.group()), text)
    spans, opened = [], None
    for fence in re.finditer("```", text):
        if opened is None:
            opened = fence.start()
        else:
            spans.append((opened, fence.end()))
            opened = None
    out, pos = [], 0
    for line in lines:
        end = pos + len(line)
        out.append(any(a <= pos and end <= b for a, b in spans))
        pos = end + 1
    return out


def _fenced_lines(lines: list) -> list:
    """For each line, whether it is part of a fenced code block, the fence
    lines included. CommonMark and Discord draw blocks differently (Discord
    closes on the first ```), and a reply is filtered for what a member
    sees, so a line counts as code only where both agree. Anywhere they
    differ it is treated as prose, so no command stays visible (PR 130
    review)."""
    return [a and b for a, b in zip(_commonmark_code(lines), _discord_code(lines))]


def _is_lead_in(line: str) -> bool:
    """A line that only introduces what follows, such as ``You can:`` or
    ``**Example:**``."""
    bare = line.strip().strip("*_").strip()
    return bool(bare) and bare.endswith(":")


def strip_hidden_commands(content: str, hidden) -> str:
    """Remove every line of ``content`` that names a command ``hidden`` keeps
    from the member (#112), for text the bot writes itself, not only model
    replies. A lead-in line such as ``You can:`` that loses everything after
    it goes too, so no empty list is left behind. Text with no such line is
    returned unchanged."""
    roots = _hidden_roots(hidden)
    if not content or not roots:
        return content
    lines = content.split("\n")
    in_code = _fenced_lines(lines)
    dropped = [_mentions_hidden(line.lower(), roots, in_code[i]) for i, line in enumerate(lines)]
    if not any(dropped):
        return content
    kept: list[str] = []
    for i, line in enumerate(lines):
        if dropped[i]:
            continue
        if _is_lead_in(line):
            # Keep it only if a line it introduces survives. The list may
            # start after a blank line (CodeRabbit, PR 128).
            j = i + 1
            while j < len(lines) and not lines[j].strip():
                j += 1
            followers = []
            while j < len(lines) and lines[j].strip() and not _is_lead_in(lines[j]):
                followers.append(not dropped[j])
                j += 1
            if followers and not any(followers):
                continue
        kept.append(line)
    out = re.sub(r"\n{3,}", "\n\n", "\n".join(kept)).strip()
    return out


def get_command_list_for_prompt(is_admin: bool = False, is_moderator: bool = False) -> str:
    """Generate comma-separated list of valid commands for system prompt based on permissions.

    Args:
        is_admin: Whether user has admin permissions
        is_moderator: Whether user has moderator permissions

    Returns:
        Comma-separated list of commands appropriate for the user's permission level
    """
    if is_admin:
        commands = ADMIN_COMMANDS
    elif is_moderator:
        commands = MODERATOR_COMMANDS
    else:
        commands = USER_COMMANDS

    sorted_commands = sorted(commands)
    return ", ".join(f"/{cmd}" for cmd in sorted_commands)


def get_command_awareness_prompt(is_admin: bool = False, is_moderator: bool = False,
                                 can_view_costs: bool = False, hidden=None) -> str:
    """Generate command awareness prompt filtered by user permissions.

    Args:
        is_admin: Whether user has admin permissions
        is_moderator: Whether user has moderator permissions
        hidden: Top-level commands this server's command settings keep from
            the member (#112): left out of the list and named as forbidden

    Returns:
        Command awareness prompt with only commands the user can access
    """
    hidden_roots = _hidden_roots(hidden)
    # Get command list based on permissions
    if is_admin:
        # Admins can see all commands
        commands = ADMIN_COMMANDS
    elif is_moderator:
        # Moderators can see moderator commands
        commands = MODERATOR_COMMANDS
    else:
        # Regular users only see user commands
        commands = USER_COMMANDS
    if can_view_costs and not is_admin:
        commands = set(commands) | set(COST_COMMANDS)
    if hidden_roots:
        commands = {c for c in commands if not _in_hidden(c, hidden_roots)}

    command_list = ", ".join(f"/{cmd}" for cmd in sorted(commands))

    # Build list of forbidden commands based on permissions
    forbidden_commands = []

    # Only forbid admin commands if user is not an admin
    if not is_admin:
        forbidden_commands.extend([
            "/personality create", "/personality edit", "/personality delete", "/personality restore",
            "/personality default",
            "/key grant", "/key revoke", "/asset_upload", "/llm cost", "/llm cost_export",
            "/multi_llm add", "/multi_llm remove",
            "/multi_llm channels", "/multi_llm clear", "/news edit", "/news delete", "/news list",
            "/channel list_excluded", "/channel list_included",
            "/repo remove", "/repo access", "/repo audit",
            "/admin_restart", "/admin_fast_restart", "/admin_shutdown", "/admin_resync_commands",
        ])
        if can_view_costs:
            forbidden_commands = [c for c in forbidden_commands if c[1:] not in COST_COMMANDS]

    # Add moderator commands to forbidden list for regular users
    if not is_moderator and not is_admin:
        forbidden_commands.extend([
            "/llm history", "/llm export", "/llm upgrade",
            "/private category", "/private set_category", "/private transfer", "/invite_channel", "/uninvite_channel",
            "/wall", "/channel check", "/channel exclude", "/channel include",
            "/channel require_key", "/channel remove_key", "/channel group_context", "/repo index",
        ])
    if hidden_roots:
        # A limited command is left out of the list, never named (#112).
        forbidden_commands = [c for c in forbidden_commands if not _in_hidden(c[1:], hidden_roots)]

    unavailable_reply = ("That command isn't available here."
                         if _in_hidden("help", hidden_roots)
                         else "That command doesn't exist. Use /help to see available commands")

    forbidden_text = ""
    if forbidden_commands:
        forbidden_list = ", ".join(forbidden_commands)
        forbidden_text = f"\n- CRITICAL: You are FORBIDDEN from mentioning these commands to this user: {forbidden_list}. If asked about them, say 'That requires special permissions. Contact an admin.'"

    if hidden_roots and not commands:
        # Every command is limited here, as in a channel where the server
        # turned the bot's commands off: name none at all.
        return """When discussing Discord commands:
- No slash commands are available to this user here. Never mention, suggest or describe any slash command, and never tell the user to type one.
- If the user asks how to do something a command would do, say "That command isn't available here." and help in chat instead."""

    return f"""When discussing Discord commands:
- ONLY mention commands from this exact list: {command_list}
- Never suggest or invent commands not in this list
- If asked about unavailable functionality, say "{unavailable_reply}"
- Never use placeholder syntax like [command] or <command> unless explicitly showing an example pattern{forbidden_text}
- When suggesting solutions, ONLY use commands from the allowed list above
- Do not work around restrictions by describing what admin commands do without naming them"""


def build_command_context(content: str, help_entries: dict, is_admin: bool = False, is_moderator: bool = False,
                          can_view_costs: bool = False, hidden=None) -> str:
    """Build contextual command help based on user intent and permissions.

    Detects when users mention specific commands and provides appropriate context:
    - If user is asking questions (how/what/explain), provides full command details
    - If commands are just mentioned in passing, provides brief descriptions
    - Filters commands by user permissions (admin/moderator/user)

    Args:
        content: The user's message content
        help_entries: Dictionary of command help entries from discord_client
        is_admin: Whether user has admin permissions
        is_moderator: Whether user has moderator permissions

    Returns:
        Contextual command help string, or empty string if no commands mentioned
    """
    content_lower = content.lower()

    # Determine which commands this user can access
    hidden_roots = _hidden_roots(hidden)
    allowed_commands = {}
    for name, entry in help_entries.items():
        # A command this server's settings keep from the member (#112), or
        # help text that names one (PR 115 review)
        if _in_hidden(name, hidden_roots):
            continue
        if hidden_roots and _mentions_hidden(
                " ".join([str(entry.get("description", "")), str(entry.get("long", "")),
                          " ".join(map(str, entry.get("usages") or []))]).lower(),
                hidden_roots):
            continue
        # Admin can access all commands
        if is_admin:
            allowed_commands[name] = entry
        # Moderator can access moderator commands
        elif is_moderator and name in MODERATOR_COMMANDS:
            allowed_commands[name] = entry
        # Regular users can only access user commands
        elif name in USER_COMMANDS:
            allowed_commands[name] = entry
        # Server administrators and configured cost viewers run the cost commands
        elif can_view_costs and name in COST_COMMANDS:
            allowed_commands[name] = entry

    # Check if user is asking about how to use commands
    help_intents = ["how do i", "how to", "how can i", "how does", "what does", "what is", "explain", "tell me about", "what's"]
    is_asking_about_commands = any(intent in content_lower for intent in help_intents)

    # Detect mentioned commands (both /command and "command" patterns)
    mentioned = []
    for cmd_name in allowed_commands.keys():
        # Match patterns: /command, " command ", "command " (at start), " command" (at end)
        patterns = [
            f"/{cmd_name}",  # Explicit command syntax
            f" {cmd_name} ",  # Surrounded by spaces
            f" {cmd_name}?",  # End with question mark
            f" {cmd_name}.",  # End with period
        ]
        # Also check if message starts with command name
        if content_lower.startswith(f"{cmd_name} ") or content_lower.startswith(f"{cmd_name}?"):
            mentioned.append(cmd_name)
        elif any(pattern in f" {content_lower} " for pattern in patterns):
            mentioned.append(cmd_name)

    if not mentioned:
        return ""  # No commands mentioned, base awareness already in system prompt

    # Build context based on intent
    context_parts = []

    if is_asking_about_commands and mentioned:
        # User is explicitly asking - provide full details
        context_parts.append("📋 **Command Reference:**")
        for cmd_name in mentioned[:3]:  # Limit to 3 to avoid token bloat
            entry = allowed_commands[cmd_name]
            context_parts.append(
                f"\n**/{cmd_name}**: {entry['description']}\n{entry['long']}"
            )
            if entry.get('usages'):
                context_parts.append(f"**Usage**: {', '.join(entry['usages'])}")
    else:
        # Commands just mentioned in passing - brief reminder
        context_parts.append("💡 **Quick Reference**: ")
        brief_refs = []
        for cmd_name in mentioned[:5]:  # More lenient limit for brief descriptions
            entry = allowed_commands[cmd_name]
            brief_refs.append(f"/{cmd_name} - {entry['description']}")
        context_parts.append("; ".join(brief_refs))

    return "\n".join(context_parts)
