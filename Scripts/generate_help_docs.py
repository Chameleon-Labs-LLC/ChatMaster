#!/usr/bin/env python3
"""
Pre-generate help documentation files.

This script generates help documentation (MD, HTML) for all access levels
without running the full Discord bot. Used during deployment to ensure
help docs are up-to-date.

Usage:
    python Scripts/generate_help_docs.py
"""

import sys
from pathlib import Path

# Add project root to path
project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root))

from app.help_generator import HelpGenerator, generate_help_docs, generate_index_html


def build_help_entries() -> tuple[dict, set]:
    """
    Build help entries dictionary from command definitions.

    This extracts command metadata that would normally be registered
    during bot initialization.

    Returns:
        (help_entries dict, admin_only_names set)
    """
    help_entries = {}
    admin_only_names = set()

    def _add_help(
        name: str,
        description: str,
        long: str = "",
        usages: list[str] | None = None,
        category: str = "General",
        requires_manage_channels: bool = False,
        requires_manage_roles: bool = False,
        requires_administrator: bool = False,
        requires_moderator: bool = False,
        ephemeral: bool = False,
        is_llm: bool = False,
        requires_guild: bool = True,
    ):
        """Register a help entry."""
        help_entries[name] = {
            "name": name,
            "description": description,
            "long": long,
            "usages": usages or [],
            "category": category,
            "requires_manage_channels": requires_manage_channels,
            "requires_manage_roles": requires_manage_roles,
            "requires_administrator": requires_administrator,
            "requires_moderator": requires_moderator,
            "ephemeral": ephemeral,
            "is_llm": is_llm,
            "requires_guild": requires_guild,
        }
        # Track admin-only based on config admin_user_ids check
        if requires_administrator:
            admin_only_names.add(name)

    # ==================== GENERAL ====================
    _add_help(
        name="help",
        description="Show available commands or detailed help.",
        long="Without arguments, lists commands you can use. Select category first to filter the command list, then pick a command for details.",
        usages=["/help", "/help category:BBS", "/help category:BBS command:search"],
        category="General",
        requires_guild=False,
        ephemeral=True,
    )

    _add_help(
        name="help_inline",
        description="Show full inline help overview in Discord.",
        long="Displays the full command list as Discord embeds, grouped by category and filtered by your permissions. For online documentation, use `/help`.",
        usages=["/help_inline"],
        category="General",
        requires_guild=False,
    )

    _add_help(
        name="ping",
        description="Check bot latency and status.",
        long="Returns the bot's current response time and basic status information.",
        usages=["/ping"],
        category="General",
        ephemeral=True,
    )

    _add_help(
        name="context",
        description="Show the current Discord server/channel/thread context.",
        long=(
            "Displays the Discord context ChatMaster can currently see, including the server, "
            "current channel or thread, parent/category details when available, and requester metadata."
        ),
        usages=["/context", "@ChatMaster cmd context"],
        category="General",
        requires_guild=False,
    )

    _add_help(
        name="stats",
        description="Show your personal statistics.",
        long="Display your activity statistics including messages, commands used, and more.",
        usages=["/stats"],
        category="General",
        ephemeral=True,
    )

    _add_help(
        name="time",
        description="Show server time, uptime and version.",
        long="Displays current server time, how long the bot has been running, and the ChatMaster version running.",
        usages=["/time"],
        category="General",
        ephemeral=True,
    )

    _add_help(
        name="motd",
        description="Show message of the day.",
        long="Displays the server's message of the day if configured.",
        usages=["/motd"],
        category="General",
        ephemeral=True,
    )

    _add_help(
        name="options",
        description="View or change your display options.",
        long="Configure your personal preferences for bot interactions.",
        usages=["/options"],
        category="General",
        ephemeral=True,
    )

    # ==================== AI ====================
    _add_help(
        name="be",
        description="List or set bot personality (shortcut for /personality select).",
        long="List all available bot personalities, or set one for your conversations.\n\n**Usage:**\n- `/be` - List all available personalities\n- `/be <name or number>` - Set a personality for yourself\n\n*This is a shortcut for `/personality select`. Both commands do the same thing.*\n\n**What are personalities?**\nPersonalities are different speaking styles and perspectives the bot can adopt.\n\n**Which personalities are available?**\nThe list varies by server: admins can create, edit and delete them. Run `/be` to see the personalities this server actually has, numbered in the order `/be <number>` uses.",
        usages=["/be", "/be <name>", "/be 1"],
        category="AI",
        is_llm=True,
    )

    _add_help(
        name="hush",
        description="Stop the assistant from replying until next mention.",
        long="Silences follow-up replies in the current session. Mention the bot again to resume.\n\n**Chatting with the Bot:**\n- Mention @ChatMaster in any message to start a conversation\n- The bot maintains conversation context\n- Attach files (images, PDFs, code) to ask questions about them",
        usages=["/hush"],
        category="AI",
        is_llm=True,
    )

    _add_help(
        name="llm stats",
        description="Show LLM chat stats (your own; mods can see all).",
        long="Displays total chats and replies for you. Moderators and admins can supply a user to inspect or see a global summary.",
        usages=["/llm stats", "/llm stats user:@someone"],
        category="AI",
        ephemeral=True,
        is_llm=True,
    )

    _add_help(
        name="llm reset",
        description="Reset your conversation with the bot in this channel.",
        long="Clears the bot's active chat session for this channel (or the shared session in a thread) so your next message starts a brand-new conversation. Previous messages are no longer used as context.",
        usages=["/llm reset"],
        category="AI",
        requires_guild=False,
        ephemeral=True,
        is_llm=True,
    )

    _add_help(
        name="llm history",
        description="Show LLM message history for a user (mods only).",
        long="Moderators and admins can view recent LLM prompts and replies for a specific user with optional date filters. A reply built from a private repository is hidden unless you are a bot admin or hold a grant on that repository yourself or through a role (a channel grant does not count).",
        usages=["/llm history user:@someone", "/llm history user:@someone limit:100"],
        category="AI",
        requires_manage_roles=True,
        ephemeral=True,
        is_llm=True,
    )

    _add_help(
        name="llm export",
        description="Export LLM history for a user to CSV (mods only).",
        long="Exports a CSV containing LLM prompts and replies for the selected user, with optional date filters. A reply built from a private repository is hidden unless you are a bot admin or hold a grant on that repository yourself or through a role (a channel grant does not count).",
        usages=["/llm export user:@someone", "/llm export user:@someone limit:500"],
        category="AI",
        requires_manage_roles=True,
        ephemeral=True,
        is_llm=True,
    )

    _add_help(
        name="llm cost",
        description="Show token use and estimated cost of model calls (admins and cost viewers).",
        long="Shows how many tokens the bot's model calls used and what they cost, grouped by model, user, channel, feature or day, for the last 30 days or a date range. Covers every model call, including background ones. Costs are estimates from public list prices; a model with no known price is shown as unpriced. In a server it covers that server only; a bot admin can run it in a DM for all servers. Open to bot admins, server administrators and the users and roles listed under llm.cost_audit in the configuration. Every read is audit-logged. The reply is only visible to you.",
        usages=["/llm cost", "/llm cost group_by:user days:7", "/llm cost group_by:day start:2026-12-01 end:2026-12-31", "/llm cost user:@someone"],
        category="AI",
        requires_guild=False,
        requires_administrator=True,
        ephemeral=True,
        is_llm=True,
    )

    _add_help(
        name="llm cost_export",
        description="Export token use and estimated cost to a CSV file (admins and cost viewers).",
        long="Sends a CSV of the bot's model usage: totals per model, user, channel, feature or day, or with detail:True one row per model call (time, channel, user, feature, model, token counts, estimated cost). Filter by date range, member or model. No message content is included. In a server it covers that server only; a bot admin can run it in a DM for all servers. Open to bot admins, server administrators and the users and roles listed under llm.cost_audit in the configuration. Every export is audit-logged. The reply is only visible to you.",
        usages=["/llm cost_export", "/llm cost_export detail:True days:7", "/llm cost_export group_by:user start:2026-12-01 end:2026-12-31"],
        category="AI",
        requires_guild=False,
        requires_administrator=True,
        ephemeral=True,
        is_llm=True,
    )

    _add_help(
        name="llm models",
        description="List available LLM models with capabilities.",
        long="Shows all configured LLM models with their providers and capabilities (vision, extended thinking, etc.).",
        usages=["/llm models", "/llm models provider:anthropic"],
        category="AI",
        ephemeral=True,
        is_llm=True,
    )

    _add_help(
        name="claude",
        description="Configure Claude Code-inspired thinking messages.",
        long=(
            "Toggle the whimsical thinking messages that appear while the bot processes LLM requests.\n\n"
            "**Options:**\n"
            "• `enabled` - Turn thinking messages on or off\n"
            "• `delay` - Pause before the answer appears (0-10 seconds)\n\n"
            "Until you choose, the bot-wide default set by the bot's operator applies."
        ),
        usages=["/claude", "/claude enabled:on", "/claude enabled:off", "/claude delay:2"],
        category="AI",
        ephemeral=True,
        is_llm=True,
    )

    _add_help(
        name="chat_export",
        description="Export chat history from this channel.",
        long="Downloads all chat messages from the current channel as a file. A message built from a private repository you cannot read is hidden; your own messages are always shown.\n\n**Formats:**\n- **HTML** (default): Styled webpage with timestamps and user colors\n- **Markdown**: Plain text markdown format\n- **JSON**: Machine-readable data format",
        usages=["/chat_export", "/chat_export limit:1000", "/chat_export format:html"],
        category="AI",
        ephemeral=True,
        is_llm=True,
    )

    _add_help(
        name="quote",
        description="Get a famous quote generated by AI.",
        long="Receive an AI-generated inspirational or thought-provoking quote.",
        usages=["/quote", "/quote criteria:motivational"],
        category="AI",
        is_llm=True,
    )

    _add_help(
        name="memory list",
        description="View your stored memories.",
        long="List all memories the bot has stored about you from conversations.",
        usages=["/memory list"],
        category="AI",
        ephemeral=True,
        is_llm=True,
    )

    _add_help(
        name="memory delete",
        description="Delete a specific memory by its ID.",
        long="Remove a single memory from your stored memories. Use /memory list to find memory IDs.",
        usages=["/memory delete memory_id:123"],
        category="AI",
        ephemeral=True,
        is_llm=True,
    )

    _add_help(
        name="memory export",
        description="Export your memories as a file.",
        long="Downloads all your stored memories as a file including content, timestamps, and metadata.",
        usages=["/memory export", "/memory export format:json"],
        category="AI",
        ephemeral=True,
        is_llm=True,
    )

    # ==================== AI-MULTI ====================
    _add_help(
        name="multi_llm guide",
        description="Show the Multi-LLM conversation guide.",
        long="Displays a comprehensive guide on how to use multi-personality AI conversations.",
        usages=["/multi_llm guide"],
        category="AI-Multi",
        ephemeral=True,
        is_llm=True,
    )

    _add_help(
        name="multi_llm add",
        description="[Admin] Add a personality to multi-LLM channel.",
        long="Configure a channel for multi-personality conversations by adding AI personalities that can participate.",
        usages=["/multi_llm add personality:Claude"],
        category="AI-Multi",
        requires_administrator=True,
        ephemeral=True,
        is_llm=True,
    )

    _add_help(
        name="multi_llm remove",
        description="[Admin] Remove a personality from multi-LLM channel.",
        long="Remove an AI personality from a multi-LLM channel configuration.",
        usages=["/multi_llm remove personality:Claude"],
        category="AI-Multi",
        requires_administrator=True,
        ephemeral=True,
        is_llm=True,
    )

    _add_help(
        name="multi_llm list",
        description="List multi-LLM models for a channel.",
        long="Shows which AI personalities are configured for multi-LLM conversations in a channel.",
        usages=["/multi_llm list", "/multi_llm list channel:#general"],
        category="AI-Multi",
        ephemeral=True,
        is_llm=True,
    )

    _add_help(
        name="multi_llm clear",
        description="[Admin] Remove multi-LLM config from channel.",
        long="Clear all multi-LLM personality configurations from a channel.",
        usages=["/multi_llm clear", "/multi_llm clear channel:#general"],
        category="AI-Multi",
        requires_administrator=True,
        ephemeral=True,
        is_llm=True,
    )

    _add_help(
        name="multi_llm channels",
        description="List all multi-LLM channels.",
        long="Shows all channels that have multi-LLM configurations set up.",
        usages=["/multi_llm channels"],
        category="AI-Multi",
        ephemeral=True,
        is_llm=True,
    )

    _add_help(
        name="multi_llm continue",
        description="Continue an active multi-LLM conversation.",
        long="Extend the current multi-personality conversation for additional rounds.",
        usages=["/multi_llm continue", "/multi_llm continue rounds:5"],
        category="AI-Multi",
        is_llm=True,
    )

    _add_help(
        name="multi_llm stop",
        description="Stop the active multi-LLM conversation.",
        long="End the current multi-personality conversation in this channel.",
        usages=["/multi_llm stop"],
        category="AI-Multi",
        is_llm=True,
    )

    _add_help(
        name="personalities",
        description="Show available AI personalities in this channel.",
        long="Lists all AI personalities available in the current channel for multi-LLM conversations.",
        usages=["/personalities"],
        category="AI-Multi",
        ephemeral=True,
        is_llm=True,
    )

    _add_help(
        name="personality show",
        description="Show full details of a personality.",
        long="Displays complete information about an AI personality including its system prompt.",
        usages=["/personality show name:Claude"],
        category="AI",
        ephemeral=True,
        is_llm=True,
    )

    _add_help(
        name="personality select",
        description="List or set bot personality.",
        long="List all available bot personalities, or set one for your conversations. `/be` is also available as a quick shortcut.\n\n**Which personalities are available?**\nThe list varies by server: admins can create, edit and delete them. Run `/personality select` (or `/be`) to see the personalities this server actually has.",
        usages=["/personality select", "/personality select personality:<name>"],
        category="AI",
        ephemeral=True,
        is_llm=True,
    )

    _add_help(
        name="personality create",
        description="[Admin] Create a new AI personality.",
        long="Create a custom AI personality with specific system prompts and behaviors.",
        usages=["/personality create"],
        category="Administration",
        requires_administrator=True,
        ephemeral=True,
        is_llm=True,
    )

    _add_help(
        name="personality edit",
        description="[Mod] Edit one of this server's personalities.",
        long="Modify an existing AI personality's configuration.\n\nModerators can edit only this server's personalities. Shared personalities, which every server uses, can be edited only by the bot owner. If you pick a shared one, the bot offers to copy it into this server so you can edit your server's copy.",
        usages=["/personality edit personality:Helper temperature:0.9"],
        category="Administration",
        requires_manage_roles=True,
        ephemeral=True,
        is_llm=True,
    )

    _add_help(
        name="personality delete",
        description="[Mod] Delete one of this server's personalities.",
        long="Soft-delete an AI personality; `/personality restore` brings it back.\n\nModerators can delete only this server's personalities. Shared personalities, which every server uses, can be deleted only by the bot owner.",
        usages=["/personality delete personality:MyBot"],
        category="Administration",
        requires_manage_roles=True,
        ephemeral=True,
        is_llm=True,
    )

    _add_help(
        name="personality restore",
        description="[Mod] Restore one of this server's deleted personalities.",
        long="Restore a previously deleted AI personality by the ID the deletion message showed.\n\nModerators can restore only this server's personalities. Shared personalities, which every server uses, can be restored only by the bot owner.",
        usages=["/personality restore personality_id:42"],
        category="Administration",
        requires_manage_roles=True,
        ephemeral=True,
        is_llm=True,
    )

    _add_help(
        name="personality default",
        description="[Admin] Set default personality for the server.",
        long="Configure which AI personality is used by default in this server.",
        usages=["/personality default name:ChatMaster"],
        category="Administration",
        requires_administrator=True,
        ephemeral=True,
        is_llm=True,
    )

    # ==================== BBS ====================
    _add_help(
        name="bbs location",
        description="Set your BBS location.",
        long="Set where you're from or where you're located. Max 80 characters.",
        usages=["/bbs location text:New York"],
        category="BBS",
    )

    _add_help(
        name="bbs where",
        description="Show stored location for yourself or another user.",
        long="Display the BBS location set for a user.",
        usages=["/bbs where", "/bbs where user:@someone"],
        category="BBS",
        ephemeral=True,
    )

    _add_help(
        name="bbs post",
        description="Post a titled message to any channel.",
        long="Create a formatted post with a title to a channel.",
        usages=["/bbs post title:Announcement body:Hello everyone!"],
        category="BBS",
    )

    _add_help(
        name="bbs ansi_play",
        description="[Mod] Play an ANSI art file or animation by editing one message.",
        long=(
            "Attach an .ans or text file with ANSI escape codes. Each clear-screen or "
            "cursor-home code starts a new frame, and the bot edits one message to show "
            "each frame in turn (1 to 10 seconds apart), leaving the last frame in place. "
            "It first checks the file and warns about lines that wrap on phones, colours "
            "Discord can't show and codes it skips, with Continue and Cancel buttons. A frame "
            "longer than one Discord message, or frames faster than one a second, can't be "
            "played. Moderators and holders of the ANSI key can use it."
        ),
        usages=["/bbs ansi_play file:[attach anim.ans]", "/bbs ansi_play file:[attach anim.ans] seconds_per_frame:2"],
        category="BBS",
        ephemeral=True,
    )

    _add_help(
        name="bbs leaders",
        description="Show BBS leaderboards.",
        long="Display activity leaderboards. Admins/mods are excluded by default.",
        usages=["/bbs leaders", "/bbs leaders type:weekly", "/bbs leaders include_admins:true"],
        category="BBS",
        ephemeral=True,
    )

    _add_help(
        name="bbs contest_list",
        description="List active contests and Goal Quests.",
        long="Shows all currently running contests and goal-based challenges.",
        usages=["/bbs contest_list"],
        category="BBS",
        ephemeral=True,
    )

    _add_help(
        name="bbs contest_view",
        description="View contest details (by ID or title).",
        long="Display detailed information about a specific contest.",
        usages=["/bbs contest_view id:1", "/bbs contest_view title:Summer Challenge"],
        category="BBS",
        ephemeral=True,
    )

    _add_help(
        name="bbs contest_standing",
        description="View your or another user's standing in a contest.",
        long="Check contest rankings and scores.",
        usages=["/bbs contest_standing contest:1", "/bbs contest_standing contest:1 user:@someone"],
        category="BBS",
        ephemeral=True,
    )

    _add_help(
        name="bbs contest_progress",
        description="Check your progress in a goal-based contest.",
        long="Shows missing commands needed to complete a goal-based contest.",
        usages=["/bbs contest_progress contest:1"],
        category="BBS",
        ephemeral=True,
    )

    _add_help(
        name="bbs streaks",
        description="Show daily streak leaderboard.",
        long="Display the leaderboard for consecutive daily activity streaks.",
        usages=["/bbs streaks"],
        category="BBS",
        ephemeral=True,
    )

    _add_help(
        name="bbs category",
        description="Show leaderboard for a command category.",
        long="Display activity rankings for a specific command category (bbs, social, games, etc.).",
        usages=["/bbs category group:bbs", "/bbs category group:games"],
        category="BBS",
        ephemeral=True,
    )

    _add_help(
        name="bbs badges",
        description="Show your or another user's earned badges.",
        long="Display achievement badges earned through activity.",
        usages=["/bbs badges", "/bbs badges user:@someone"],
        category="BBS",
        ephemeral=True,
    )

    _add_help(
        name="who",
        description="List all online users (BBS-style).",
        long="Show a BBS-style listing of who's currently online.",
        usages=["/who"],
        category="BBS",
    )

    _add_help(
        name="finger",
        description="Show detailed user info (BBS-style).",
        long="Display detailed information about a user in classic BBS format.",
        usages=["/finger user:@someone"],
        category="BBS",
    )

    _add_help(
        name="profile",
        description="View extended user profile.",
        long="Display a user's complete profile information.",
        usages=["/profile user:@someone"],
        category="BBS",
        ephemeral=True,
    )

    _add_help(
        name="plan",
        description="Set what you're currently working on.",
        long="Update your status to show what you're working on.",
        usages=["/plan text:Working on the new feature"],
        category="BBS",
    )

    _add_help(
        name="plans",
        description="Show everyone's current plans.",
        long="Display what everyone has set as their current activity.",
        usages=["/plans"],
        category="BBS",
        ephemeral=True,
    )

    _add_help(
        name="away",
        description="Set or clear your away status.",
        long="Mark yourself as away with an optional message.",
        usages=["/away", "/away message:Back in 30 minutes"],
        category="BBS",
    )

    _add_help(
        name="page",
        description="Send a page/notification to another user.",
        long="Send a notification to another user.",
        usages=["/page user:@someone", "/page user:@someone message:Check this out!"],
        category="BBS",
    )

    _add_help(
        name="reply",
        description="Reply to the last person who paged you.",
        long="Send a response to whoever last paged you.",
        usages=["/reply", "/reply message:Got it, thanks!"],
        category="BBS",
    )

    _add_help(
        name="tell",
        description="Send a private message to another user.",
        long="Send a private message visible only in the current channel context.",
        usages=["/tell user:@someone message:Hello!"],
        category="BBS",
    )

    _add_help(
        name="whisper",
        description="Send a direct message (DM) to another user.",
        long="Send a direct message to another user's DMs.",
        usages=["/whisper user:@someone message:Secret message"],
        category="BBS",
    )

    _add_help(
        name="whispers",
        description="Read your private whisper messages.",
        long="View whisper messages you've received.",
        usages=["/whispers"],
        category="BBS",
        ephemeral=True,
    )

    _add_help(
        name="wall",
        description="[Mod] Broadcast message to all online users.",
        long="Send a broadcast message visible to all online users.",
        usages=["/wall message:Server maintenance in 10 minutes!"],
        category="Moderation",
        requires_manage_roles=True,
    )

    _add_help(
        name="search",
        description="Search messages across channels.",
        long="Search for messages by content. Use scope:current for current channel only, scope:all for all accessible channels.",
        usages=["/search query:test", "/search query:bug scope:all", "/search query:help from_user:@someone"],
        category="Search",
        ephemeral=True,
    )

    # ==================== GAMES ====================
    _add_help(
        name="fortune",
        description="Get a random fortune cookie.",
        long="Receive a random fortune cookie message.",
        usages=["/fortune"],
        category="Games",
    )

    _add_help(
        name="roll",
        description="Roll dice (BBS door game style).",
        long="Roll dice with various formats. Default is 1d6.",
        usages=["/roll", "/roll dice:2d6", "/roll dice:1d20"],
        category="Games",
    )

    _add_help(
        name="eightball",
        description="Ask the Magic 8-Ball a question.",
        long="Ask a yes/no question and receive a Magic 8-Ball response.",
        usages=["/eightball question:Will it rain tomorrow?"],
        category="Games",
    )

    # ==================== PRIVATE AREA ====================
    _add_help(
        name="private create",
        description="Create or view your private channel.",
        long="Create a new private channel for yourself or view your existing one.",
        usages=["/private create", "/private create name:my-channel"],
        category="Private Area",
    )

    _add_help(
        name="private set_category",
        description="[Mod] Set default category for private channels.",
        long=("Configure which category new private channels are created in. "
              "For bot admins and members with Manage Channels or Administrator."),
        usages=["/private set_category category:#Private"],
        category="Administration",
        requires_manage_channels=True,
        ephemeral=True,
    )

    _add_help(
        name="private category",
        description="[Mod] Show current private category.",
        long=("Display which category is currently set for private channels. "
              "For bot admins and members with Manage Channels or Administrator."),
        usages=["/private category"],
        category="Administration",
        requires_manage_channels=True,
        ephemeral=True,
    )

    _add_help(
        name="private transfer",
        description="[Mod] Transfer channel ownership.",
        long=("Transfer ownership of a private channel to another user. "
              "For bot admins and members with Manage Channels or Administrator."),
        usages=["/private transfer channel:#channel new_owner:@someone"],
        category="Administration",
        requires_manage_channels=True,
        ephemeral=True,
    )

    _add_help(
        name="toggleaccess",
        description="Toggle access role visibility.",
        long="Show or hide your access roles.",
        usages=["/toggleaccess"],
        category="Private Area",
        ephemeral=True,
    )

    # ==================== INVITES ====================
    _add_help(
        name="invite_server",
        description="Get the server invite link.",
        long="Generate an invite link for the server.",
        usages=["/invite_server"],
        category="Invites",
        ephemeral=True,
    )

    _add_help(
        name="invite_channel",
        description="[Mod] Directly grant member access to private channel.",
        long="Grant a user access to a private channel.",
        usages=["/invite_channel user:@someone", "/invite_channel user:@someone channel:#private"],
        category="Invites",
        requires_manage_channels=True,
        ephemeral=True,
    )

    _add_help(
        name="uninvite_channel",
        description="[Mod] Remove member's access from private channel.",
        long="Revoke a user's access to a private channel.",
        usages=["/uninvite_channel user:@someone", "/uninvite_channel user:@someone channel:#private"],
        category="Invites",
        requires_manage_channels=True,
        ephemeral=True,
    )

    # ==================== KEYS ====================
    _add_help(
        name="key grant",
        description="[Mod] Grant temporary capability key to a user.",
        long="Give a user a temporary access key with optional expiration.",
        usages=["/key grant user:@someone key:vip", "/key grant user:@someone key:beta uses:5 minutes:60"],
        category="Keys",
        requires_manage_roles=True,
        ephemeral=True,
    )

    _add_help(
        name="key revoke",
        description="[Mod] Revoke key from a user.",
        long="Remove an access key from a user.",
        usages=["/key revoke user:@someone key:vip"],
        category="Keys",
        requires_manage_roles=True,
        ephemeral=True,
    )

    _add_help(
        name="key list",
        description="[Mod] List user's keys.",
        long="Display all access keys held by a user.",
        usages=["/key list user:@someone"],
        category="Keys",
        requires_manage_roles=True,
        ephemeral=True,
    )

    _add_help(
        name="key mine",
        description="Show your own keys.",
        long="Display your personal access keys.",
        usages=["/key mine"],
        category="Keys",
        ephemeral=True,
    )

    _add_help(
        name="channel join",
        description="Join a key-protected channel.",
        long="Use an access key to join a protected channel.",
        usages=["/channel join channel:#vip-lounge key:vip123"],
        category="Keys",
        ephemeral=True,
    )

    _add_help(
        name="channel check",
        description="[Mod] Check if you have access to a channel.",
        long="Verify your access permissions for a channel.",
        usages=["/channel check channel:#private"],
        category="Moderation",
        requires_manage_channels=True,
        ephemeral=True,
    )

    _add_help(
        name="channel require_key",
        description="[Mod] Show or set key requirement for a channel.",
        long="Configure a channel to require an access key.",
        usages=["/channel require_key channel:#vip", "/channel require_key channel:#vip key:secret123"],
        category="Moderation",
        requires_manage_channels=True,
        ephemeral=True,
    )

    _add_help(
        name="channel remove_key",
        description="[Mod] Remove key requirement from a channel.",
        long="Remove the key requirement from a protected channel.",
        usages=["/channel remove_key channel:#vip"],
        category="Moderation",
        requires_manage_channels=True,
        ephemeral=True,
    )

    _add_help(
        name="channel exclude",
        description="[Mod] Exclude a channel from bot responses.",
        long="Prevent the bot from responding to messages in a channel.",
        usages=["/channel exclude channel:#quiet-zone"],
        category="Moderation",
        requires_manage_channels=True,
        ephemeral=True,
    )

    _add_help(
        name="channel include",
        description="[Mod] Re-enable bot responses in a channel.",
        long="Allow the bot to respond to messages in a previously excluded channel.",
        usages=["/channel include channel:#quiet-zone"],
        category="Moderation",
        requires_manage_channels=True,
        ephemeral=True,
    )

    _add_help(
        name="channel group_context",
        description="[Mod] Let the bot follow the whole group conversation in a channel.",
        long=(
            "Normally each person in a channel has a separate conversation with the bot. With group context on, "
            "the bot also sees the last few minutes of what other people in the channel said, so it can follow "
            "cross-references and answer as part of the group. Threads already share one conversation and don't need this. "
            "Use mode:status to check a channel."
        ),
        usages=["/channel group_context mode:on", "/channel group_context mode:off channel:#general", "/channel group_context mode:status"],
        category="Moderation",
        requires_manage_channels=True,
        ephemeral=True,
    )

    _add_help(
        name="channel list_excluded",
        description="[Admin] Show all excluded channels.",
        long="List all channels where bot responses are disabled.",
        usages=["/channel list_excluded"],
        category="Administration",
        requires_administrator=True,
        ephemeral=True,
    )

    _add_help(
        name="channel list_included",
        description="[Admin] Show all LLM-enabled channels.",
        long="List all channels where LLM responses are enabled.",
        usages=["/channel list_included"],
        category="Administration",
        requires_administrator=True,
        ephemeral=True,
    )

    _add_help(
        name="channel guide",
        description="Show this server's channel guide.",
        long=(
            "Displays the server's channel directory — every public channel with a "
            "brief AI-generated description, grouped by category — plus a link to the "
            "full interactive HTML guide. Only you see the reply. Admins refresh it "
            "with `/channel guide_generate`."
        ),
        usages=["/channel guide"],
        category="General",
        ephemeral=True,
    )

    _add_help(
        name="channel guide_generate",
        description="Rebuild the channel guide (admin only).",
        long=(
            "Collects all channels visible to @everyone, asks the AI for a one-line "
            "description of each, and rebuilds both the inline guide (shown by "
            "`/channel guide`) and the hosted interactive HTML guide. "
            "**Admin only command.**"
        ),
        usages=["/channel guide_generate"],
        category="Administration",
        requires_administrator=True,
        ephemeral=True,
    )

    # ==================== ASSETS ====================
    _add_help(
        name="asset_upload",
        description="[Mod] Upload a new asset.",
        long="Upload a file as a shareable asset.",
        usages=["/asset_upload"],
        category="Assets",
        requires_manage_channels=True,
        ephemeral=True,
    )

    _add_help(
        name="asset_send",
        description="Send an asset to a user.",
        long="Share an uploaded asset with another user.",
        usages=["/asset_send user:@someone asset:welcome-guide"],
        category="Assets",
        ephemeral=True,
    )

    _add_help(
        name="asset_info",
        description="[Mod] Show asset details.",
        long="Display detailed information about an asset.",
        usages=["/asset_info asset:welcome-guide"],
        category="Assets",
        requires_manage_roles=True,
        ephemeral=True,
    )

    # ==================== REPORTS ====================
    _add_help(
        name="report",
        description="Report an error or suggest a feature.",
        long="Submit bug reports and suggestions to admins. To report in chat, mention the bot in at least three sentences: the type and project, a title, then the details. For example: `@ChatMaster suggest for ChatMaster. Dark mode for /help. The help page is too bright at night; add a dark theme toggle at the top of the page.` (also `new bug for …` or `bug in …`). Say where in the app a feature should go. Add a label in words or codes: `label low priority` = `label P3`, `label critical` = `label P0`. `/report labels` lists them all.",
        usages=["/report project", "/report start", "/report user"],
        category="Reports",
    )

    _add_help(
        name="report project",
        description="Report an error or suggest a feature for a project.",
        long="Submit a bug report or feature suggestion for a specific project. Includes optional screenshot attachment and label/priority. The channel gets a short public note that you filed it. For a public repo the note also shows the title and GitHub link; for a private repo it shows neither. Your own confirmation is private. The Security label always files the report privately. Some projects post reports publicly in redacted form: only the title, category, description and fields are posted, with no name, user ID, server, attachments or screenshot links. You are shown exactly what would be posted and choose Post publicly, File privately or Cancel (Cancel keeps the report saved here and posts nothing). Set visibility:Private to skip the question. Reports with attachments, from DMs, or that may contain personal or sensitive details are always filed privately.",
        usages=[
            "/report project",
            "/report project category:Error title:Login broken details:Can't log in",
            "/report project project:ImageAI category:Error title:'Crash' details:'…' label:P1",
            "/report project project:ImageAI category:Error title:'Crash' details:'…' visibility:Private",
        ],
        category="Reports",
    )

    _add_help(
        name="report start",
        description="Start an AI-guided report interview.",
        long="Begin an interactive interview that walks you through creating a detailed report. Choose the category up front; the project is optional.",
        usages=["/report start category:Error", "/report start category:Suggestion project:ChatMaster"],
        category="Reports",
    )

    _add_help(
        name="report resume",
        description="Continue your active report draft.",
        long="Resume a paused report interview from where you left off.",
        usages=["/report resume"],
        category="Reports",
    )

    _add_help(
        name="report preview",
        description="Preview your current report draft.",
        long="See what your report will look like before submitting it.",
        usages=["/report preview"],
        category="Reports",
        ephemeral=True,
    )

    _add_help(
        name="report pause",
        description="Save your draft and pause the interview.",
        long="Pause the current report interview. You can resume later with `/report resume`.",
        usages=["/report pause"],
        category="Reports",
    )

    _add_help(
        name="report drafts",
        description="List your saved report drafts.",
        long="View all your in-progress report drafts with their IDs.",
        usages=["/report drafts"],
        category="Reports",
        ephemeral=True,
    )

    _add_help(
        name="report abandon",
        description="Abandon a report draft.",
        long="Discard a report draft. Optionally specify a draft ID from `/report drafts`.",
        usages=["/report abandon", "/report abandon draft_id:42"],
        category="Reports",
    )

    _add_help(
        name="report from-thread",
        description="[Mod] Convert a thread discussion to a report.",
        long="Convert a Discord thread into a formal report for a project. Defaults to the current thread if none specified.",
        usages=["/report from-thread project:ChatMaster"],
        category="Reports",
        requires_moderator=True,
    )

    _add_help(
        name="report labels",
        description="Show available labels for reports.",
        long="Display all labels you can apply to reports, including priority shortcuts (P0-P3).",
        usages=["/report labels"],
        category="Reports",
    )

    _add_help(
        name="report user",
        description="Report a user for inappropriate behavior.",
        long="Submit a report about a user. Choose a reason category and optionally provide details.",
        usages=["/report user user:@someone reason:Spam"],
        category="Reports",
    )

    _add_help(
        name="report suggest",
        description="Suggest a feature or improvement (report wizard with the Suggestion category preset).",
        long=("Shortcut into the report wizard with the category locked to Suggestion. With text, the AI "
              "drafts the suggestion from it and shows a submit preview; without text you get the guided "
              "interview. Files a GitHub issue with the 'enhancement' label, exactly like /report start."),
        usages=["/report suggest", "/report suggest text:'Dark mode for the dashboard' project:QuickStock"],
        category="Reports",
        requires_guild=False,
        ephemeral=True,
    )
    _add_help(
        name="suggest",
        description="Suggest a feature or improvement — shortcut for /report suggest.",
        long=("Top-level alias of /report suggest: the report wizard with category preset to Suggestion. "
              "Output is unchanged — a GitHub issue with the 'enhancement' label via the project registry."),
        usages=["/suggest", "/suggest text:'Add CSV export' project:ImageAI"],
        category="Reports",
        requires_guild=False,
        ephemeral=True,
    )

    _add_help(
        name="feedback",
        description="Send feedback about ChatMaster or any ChameleonLabs product.",
        long=("Share feedback about anything — this bot, QuickStock, RealtyShield, HealthCheck, or the "
              "website. AI routes it to the right team; you preview and confirm before anything is sent. "
              "If it looks like a bug for a registered project, you'll be offered the bug-report flow instead."),
        usages=["/feedback", "/feedback text:The QS import flow takes too many clicks"],
        category="Reports",
        requires_guild=False,
        ephemeral=True,
    )

    _add_help(
        name="reports",
        description="View and manage GitHub issues.",
        long="Parent command for listing, searching, exporting, and resolving reports.",
        usages=["/reports list", "/reports search query:bug"],
        category="Reports",
        ephemeral=True,
    )

    _add_help(
        name="reports list",
        description="List GitHub issues.",
        long="View GitHub issues with optional filters for project, state, label, and reporter.",
        usages=[
            "/reports list",
            "/reports list state:Open label:Bug",
            "/reports list by:me limit:10",
        ],
        category="Reports",
        ephemeral=True,
    )

    _add_help(
        name="reports search",
        description="Search GitHub issues.",
        long="Search GitHub issues by keyword with optional project and state filters.",
        usages=["/reports search query:login error", "/reports search query:crash state:Open"],
        category="Reports",
        ephemeral=True,
    )

    _add_help(
        name="reports export",
        description="[Mod] Export GitHub issues to a document.",
        long="Export filtered GitHub issues as a downloadable document.",
        usages=["/reports export", "/reports export state:Open label:Bug limit:50"],
        category="Reports",
        requires_manage_roles=True,
        ephemeral=True,
    )

    _add_help(
        name="reports resolve",
        description="[Admin] Resolve or reopen a GitHub issue.",
        long="Close or reopen a GitHub issue with a resolution reason and optional comment.",
        usages=[
            "/reports resolve issue_number:42 resolution:Completed",
            "/reports resolve issue_number:42 resolution:Reopen comment:Needs more work",
        ],
        category="Reports",
        requires_administrator=True,
        ephemeral=True,
    )

    _add_help(
        name="reports alerts",
        description="[Mod] Manage report notification DM alerts.",
        long="Subscribe or unsubscribe from DM notifications for project reports and user reports.",
        usages=[
            "/reports alerts project_reports:Subscribe",
            "/reports alerts user_reports:Unsubscribe",
        ],
        category="Reports",
        requires_moderator=True,
        ephemeral=True,
    )

    _add_help(
        name="report_admin add_repo",
        description="[Admin] Add a GitHub repo for reports.",
        long=(
            "Configure a GitHub repository to receive reports. Specify display name, owner/repo, and optional categories. "
            "public:true with private_repo:owner/name marks the repo as public: with the reporter's agreement a report may be "
            "posted there in redacted form (no name, user ID, server, attachments or screenshot links), and everything else goes to "
            "the private repository. Both repositories are checked against GitHub before anything is saved: the repo must be public, "
            "the private repo must be private and different from it. Without a working decision model every report files privately."
        ),
        usages=[
            "/report_admin add_repo name:ImageAI repo:lelandg/ImageAI",
            "/report_admin add_repo name:QuickStock repo:Chameleon-Labs-LLC/QuickStock categories:error,suggestion",
            "/report_admin add_repo name:MyBot repo:your-org/your-bot public:true private_repo:your-org/your-bot-private",
        ],
        category="Reports",
        requires_administrator=True,
        ephemeral=True,
    )

    _add_help(
        name="report_admin remove_repo",
        description="[Admin] Remove a GitHub repo from reports.",
        long=(
            "Remove a previously configured repository from the reports system. "
            "A project that is public or has a private repository protects other routes to "
            "its repository; when removing it would leave one of them filing full reports "
            "there unprotected (another project here, the default report target, or a project "
            "in another server), it is saved only when GitHub says the repository is private."
        ),
        usages=["/report_admin remove_repo name:ImageAI"],
        category="Reports",
        requires_administrator=True,
        ephemeral=True,
    )

    _add_help(
        name="report_admin list_repos",
        description="[Admin] List configured GitHub repos for reports.",
        long=(
            "Show all GitHub repositories configured to receive reports in this server, and for "
            "each one how full reports in the categories it lists are filed now: public "
            "(redacted posts, full reports in its private repository), private-only, plain, or "
            "blocked. When a project takes its policy from another project of this server or "
            "from the default report target on the same repository, the reply says so and "
            "shows the project's own setting. A repository protected in another server shows "
            "as blocked, without naming that server; a disabled public project files nothing. "
            "Long lists come in several messages. Only you see the reply."
        ),
        usages=["/report_admin list_repos"],
        category="Reports",
        requires_administrator=True,
        ephemeral=True,
    )

    _add_help(
        name="report_admin edit_repo",
        description="[Admin] Edit a GitHub repo configuration.",
        long=(
            "Modify the settings of a configured report repository (name, repo as owner/name, categories, enabled state). "
            "investigate:false marks new GitHub issues for that repo with [skip-agent] so automatic "
            "investigation ignores them (default on). Every project name pointing at the same repo is affected. "
            "public:true lets reports be posted publicly in redacted form after the reporter agrees; it needs a "
            "private_repo, given now or already stored, and both repositories are checked against GitHub first. "
            "Within one server a repository cannot be one project's public repo and another project's private_repo; such a command is refused and names the other project. "
            "public:false turns that off and keeps the private repo, so every report then goes to the private repo. "
            "private_repo:none clears the private repo, which is refused while the repo is public; full reports then "
            "go to the main repo, so clear it only if the main repo is private."
        ),
        usages=[
            "/report_admin edit_repo name:ImageAI new_name:ImageAI-v2",
            "/report_admin edit_repo name:ImageAI enabled:false",
            "/report_admin edit_repo name:ImageAI investigate:false",
            "/report_admin edit_repo name:MyBot public:true private_repo:your-org/your-bot-private",
            "/report_admin edit_repo name:MyBot public:false",
        ],
        category="Reports",
        requires_administrator=True,
        ephemeral=True,
    )

    _add_help(
        name="report_admin caps",
        description="[Admin] View or set daily GitHub issue caps for reports.",
        long=(
            "Limit how many GitHub issues reports can file per rolling 24 hours, per user and per server "
            "(defaults 5 and 25). Applies to /report project, chat reports and interview reports. "
            "Over the cap, the report is still saved and in a server the bot tries to DM admins who follow report alerts, but no GitHub issue is filed. "
            "0 means unlimited. Reports sent in DMs have only the per-user cap."
        ),
        usages=[
            "/report_admin caps",
            "/report_admin caps per_user:3",
            "/report_admin caps per_user:5 per_server:50",
        ],
        category="Reports",
        requires_administrator=True,
        ephemeral=True,
    )

    _add_help(
        name="report_admin user_list",
        description="[Mod] List user reports.",
        long="View user reports with optional status and user filters.",
        usages=["/report_admin user_list", "/report_admin user_list status:Open"],
        category="Reports",
        requires_moderator=True,
        ephemeral=True,
    )

    _add_help(
        name="report_admin user_view",
        description="[Mod] View a user report's details.",
        long="See the full details of a specific user report by ID.",
        usages=["/report_admin user_view report_id:5"],
        category="Reports",
        requires_moderator=True,
        ephemeral=True,
    )

    _add_help(
        name="report_admin user_resolve",
        description="[Mod] Resolve a user report.",
        long="Close a user report with a resolution action and optional notes.",
        usages=[
            "/report_admin user_resolve report_id:5 action:Reviewed",
            "/report_admin user_resolve report_id:5 action:Actioned notes:User warned",
        ],
        category="Reports",
        requires_moderator=True,
        ephemeral=True,
    )

    # ==================== PRIVACY ====================
    _add_help(
        name="privacy info",
        description="View privacy policy and data retention information.",
        long="Learn about how your data is handled and stored, including the record of AI model calls made for you when cost auditing is on (server, channel, time, model, tokens; no message text), kept 365 days unless the bot's settings say otherwise. A nightly cleanup removes what is left of deleted messages in the database file (search indexes and older copies). When a report screening service is set up, a report's title and details go to TypeSafe as written to judge whether it is safe to post publicly (your Discord identity and the server name are not added).",
        usages=["/privacy info"],
        category="Privacy",
        ephemeral=True,
    )

    _add_help(
        name="privacy export",
        description="Export your personal data (GDPR).",
        long="Download all personal data stored about you.",
        usages=["/privacy export"],
        category="Privacy",
        ephemeral=True,
    )

    _add_help(
        name="privacy delete",
        description="Request deletion of your personal data (GDPR).",
        long="Deletes your personal data from the bot's stored data. This cannot be undone. Words from the deleted messages are removed from search indexes and the database's write log by a nightly cleanup: normally that night, or at the bot's next start if it was offline. Messages you posted in Discord channels are not deleted.",
        usages=["/privacy delete"],
        category="Privacy",
        ephemeral=True,
    )

    _add_help(
        name="privacy compliance",
        description="View safety and compliance measures.",
        long="Learn about the safety features and compliance measures in place.",
        usages=["/privacy compliance"],
        category="Privacy",
        ephemeral=True,
    )

    # ==================== REPOSITORY ====================
    _add_help(
        name="repo index",
        description="[Mod] Index a GitHub repository for code search.",
        long=(
            "Add a GitHub repository to the searchable codebase. Running it again on an "
            "indexed repository keeps its indexing mode: a repository whose visibility is "
            "already verified is returned as stored, without a new GitHub check, and one "
            "whose visibility is unverified is re-checked. An `indexing_mode` different "
            "from the current one rebuilds the index in that mode. `rebuild:True` "
            "re-clones the repository, re-checks its visibility and rebuilds its index "
            "from the current content (for example after a force-push left the indexed "
            "commit unreachable, or after the repository was made private)."
        ),
        usages=[
            "/repo index repo_url:https://github.com/user/repo",
            "/repo index repo_url:user/repo indexing_mode:docs_only",
            "/repo index repo_url:user/repo rebuild:True",
        ],
        category="Repository",
        requires_manage_channels=True,
    )

    _add_help(
        name="repo list",
        description="List all indexed repositories.",
        long="Show all GitHub repositories that have been indexed.",
        usages=["/repo list"],
        category="Repository",
        ephemeral=True,
    )

    _add_help(
        name="repo status",
        description="Show repository indexing status.",
        long="Check the current status of repository indexing.",
        usages=["/repo status"],
        category="Repository",
        ephemeral=True,
    )

    _add_help(
        name="repo remove",
        description="[Admin] Remove a repository from the index.",
        long="Delete a repository from the searchable index.",
        usages=["/repo remove repo:user/repo"],
        category="Repository",
        requires_administrator=True,
        ephemeral=True,
    )

    _add_help(
        name="repo access",
        description="[Admin] Manage repository access.",
        long="Grant or revoke access to an indexed private repository for one target: a member (`user`), a role (`role`: every member who holds it, checked each time they ask) or a channel (`channel`: everyone who can post in it or in its threads). `access_level:none` removes that target's grant. `@everyone` cannot be granted. A role or channel can be granted only in the server that indexed the repository. When several grants apply to a request, the highest level wins.",
        usages=["/repo access repo_url:owner/repo access_level:filtered user:@someone",
                "/repo access repo_url:owner/repo access_level:full role:@Developers",
                "/repo access repo_url:owner/repo access_level:filtered channel:#dev",
                "/repo access repo_url:owner/repo access_level:none role:@Developers"],
        category="Repository",
        requires_administrator=True,
        ephemeral=True,
    )

    _add_help(
        name="repo audit",
        description="[Admin] View repository access audit logs.",
        long="Review the audit log of access decisions on private repositories, newest first, 10 per page. Entries are kept when a repository's index is removed, and each records the repository it was written for, so `repo_url` also finds a removed repository's entries. `page` reaches older entries.",
        usages=["/repo audit", "/repo audit repo_url:owner/repo user:@someone", "/repo audit repo_url:owner/repo page:2"],
        category="Repository",
        requires_administrator=True,
        ephemeral=True,
    )

    # ==================== NEWS ====================
    _add_help(
        name="news view",
        description="Show recent server news/announcements.",
        long="View the latest news and announcements.",
        usages=["/news view", "/news view count:10"],
        category="General",
        ephemeral=True,
    )

    _add_help(
        name="news edit",
        description="[Admin] Add or edit a news item.",
        long="Create or modify a news item.",
        usages=["/news edit", "/news edit id:1"],
        category="Administration",
        requires_administrator=True,
        ephemeral=True,
    )

    _add_help(
        name="news delete",
        description="[Admin] Delete a news item.",
        long="Remove a news item.",
        usages=["/news delete id:1"],
        category="Administration",
        requires_administrator=True,
        ephemeral=True,
    )

    _add_help(
        name="news list",
        description="[Admin] List all news items with IDs.",
        long="View all news items with their IDs for management.",
        usages=["/news list"],
        category="Administration",
        requires_administrator=True,
        ephemeral=True,
    )

    # ==================== MODERATION ====================
    _add_help(
        name="emulate",
        description="[Mod] Test help as different permission levels.",
        long=("Temporarily view help and commands as a regular user or a moderator. Emulation applies "
              "only in the server (or direct messages) where you started it, and it can only take "
              "access away. `/emulate off` ends it from anywhere."),
        usages=["/emulate mode:user", "/emulate mode:moderator", "/emulate mode:status", "/emulate mode:off"],
        category="Moderation",
        requires_manage_roles=True,
        ephemeral=True,
    )

    # ==================== ANTI-SPAM ====================
    _add_help("antispam status", "Show anti-spam status for this server",
              "Displays whether anti-spam is enabled, the alert channel, the trigger "
              "thresholds, and warns about any missing bot permissions.",
              usages=["/antispam status"], category="Moderation", requires_moderator=True, ephemeral=True)
    _add_help("antispam enabled", "Enable or disable anti-spam for this server",
              "Turns the automatic spam-burst detection on or off for this guild.",
              usages=["/antispam enabled state:on", "/antispam enabled state:off"],
              category="Moderation", requires_moderator=True, ephemeral=True)
    _add_help("antispam channel", "Set the anti-spam alert channel",
              "Sets the channel where ban proposals are posted when a spam burst is detected. "
              "Spam incidents that happened while no usable alert channel was set are posted "
              "there too (up to 10 per run), so they can be banned or dismissed.",
              usages=["/antispam channel channel:#mod-alerts"],
              category="Moderation", requires_moderator=True, ephemeral=True)

    _add_help("antispam suspicious", "Alert moderators about suspicious recruiting posts",
              "Turns suspicious-poster alerts on or off. When on, posts that look like recruiting "
              "or business offers, or repeat an earlier post, are scored by the decision model. A "
              "post that reads like a scam, comes from someone who never answers anyone, or looks "
              "automated is an offense: the alert channel gets a notice with Dismiss, Timeout and "
              "Kick buttons. The poster is never told. Off by default.",
              usages=["/antispam suspicious state:on", "/antispam suspicious state:off"],
              category="Moderation", requires_moderator=True, ephemeral=True)
    _add_help("antispam suspicious_action", "Act automatically after repeated suspicious posts",
              "Sets what happens when a member reaches a number of suspicious-poster offenses in "
              "30 days: none (alert only, the default), timeout (temporary; ends on its own) or "
              "kick (removes them; they can rejoin with an invite). Dismissed flags do not count. Once "
              "a member is at the number, each further offense acts again. Setting timeout or kick "
              "needs your own Moderate Members or Kick Members permission.",
              usages=["/antispam suspicious_action action:timeout offenses:3 duration_hours:24",
                      "/antispam suspicious_action action:kick offenses:5",
                      "/antispam suspicious_action action:none"],
              category="Moderation", requires_moderator=True, ephemeral=True)

    # ==================== BBS ADMIN ====================
    _add_help(
        name="bbs_admin contest_create",
        description="[Mod] Create a contest.",
        long="Create a new BBS contest with optional goal type.",
        usages=["/bbs_admin contest_create"],
        category="BBS",
        requires_manage_roles=True,
        ephemeral=True,
    )

    _add_help(
        name="bbs_admin contest_edit",
        description="[Mod] Edit a contest.",
        long="Modify an existing contest's settings.",
        usages=["/bbs_admin contest_edit contest:1"],
        category="BBS",
        requires_manage_roles=True,
        ephemeral=True,
    )

    _add_help(
        name="bbs_admin contest_end",
        description="[Mod] End a contest and announce winners.",
        long="Close a contest and publish the results.",
        usages=["/bbs_admin contest_end contest:1"],
        category="BBS",
        requires_manage_roles=True,
        ephemeral=True,
    )

    _add_help(
        name="bbs_admin contest_create_goal",
        description="[Mod] Create a goal-based contest.",
        long=(
            "Create a contest with a specific goal: first to complete all commands "
            "in a group, or first to reach N total commands. Target is the group "
            "name (for group goals) or the count (for count goals)."
        ),
        usages=[
            "/bbs_admin contest_create_goal title:'Social Butterfly' description:'Master all social commands!' goal:'First to complete a group' target:social",
            "/bbs_admin contest_create_goal title:'Speed Run' description:'First to 100 commands!' goal:'First to reach N commands' target:100",
        ],
        category="BBS",
        requires_manage_roles=True,
        ephemeral=True,
    )

    _add_help(
        name="bbs_admin recurring_create",
        description="[Mod] Create an auto-recurring contest.",
        long=(
            "Create a contest that re-creates itself automatically on a weekly or "
            "monthly schedule. Title/description templates may use {week}, {month}, "
            "and {year} placeholders."
        ),
        usages=[
            "/bbs_admin recurring_create title_template:'Week {week} Challenge' description_template:'Most active user wins!' frequency:Weekly",
        ],
        category="BBS",
        requires_manage_roles=True,
        ephemeral=True,
    )

    _add_help(
        name="bbs_admin recurring_list",
        description="[Mod] List active recurring contests.",
        long="Show all recurring contest schedules configured for this server.",
        usages=["/bbs_admin recurring_list"],
        category="BBS",
        requires_manage_roles=True,
        ephemeral=True,
    )

    _add_help(
        name="bbs_admin recurring_delete",
        description="[Mod] Delete a recurring contest.",
        long="Remove a recurring contest schedule. Use `/bbs_admin recurring_list` to find the ID.",
        usages=["/bbs_admin recurring_delete recurring_id:1"],
        category="BBS",
        requires_manage_roles=True,
        ephemeral=True,
    )

    _add_help(
        name="bbs_admin petscii_install",
        description="[Admin] Preview, then add PETSCII tile emoji to this server.",
        long=(
            "Add Commodore 64 PETSCII graphic tiles to this server as custom emoji, so members can use them too. Nothing is created until you press Install: first you see the tiles, their emoji names, what is skipped and how many of the server's emoji slots it uses.\n\n**codes:** hex codes or ranges, separated by spaces or commas: `a0`, `0xA0`, `$A0`, `a0-af`, `0xa0-0xaf`. Add `s` for the lower case set (`a9s`), or use `all`.\n**mode:** which character set codes without `s` use: unshifted (default), shifted, or both.\n\nThe full set is 68 tiles; a server without boosts has 50 emoji slots, so pick the ones you need. If there aren't enough free slots, only the first tiles that fit are created. Duplicate codes (`c0-df`, `e0-ff`) count as the tile they repeat. Needs the Create Expressions permission for the bot. Admins only (Administrator or Manage Expressions). ChatMaster always has its own copy of every tile for drawing."
        ),
        usages=["/bbs_admin petscii_install codes:a0-af", "/bbs_admin petscii_install codes:0x7b 0x7d a9s", "/bbs_admin petscii_install codes:all mode:both"],
        category="Administration",
        requires_administrator=True,
        ephemeral=True,
    )

    _add_help(
        name="bbs_admin petscii_list",
        description="[Admin] List the PETSCII tile emoji this server has.",
        long="Shows which PETSCII tiles are installed here as emoji, in code order. ChatMaster also has its own set it draws with in every server.",
        usages=["/bbs_admin petscii_list"],
        category="Administration",
        requires_administrator=True,
        ephemeral=True,
    )

    _add_help(
        name="register",
        description="Register as a ChameleonLabs customer.",
        long="Register your email to become a verified customer and receive special access.",
        usages=["/register email:user@example.com"],
        category="General",
        ephemeral=True,
    )

    # ==================== ADMINISTRATION ====================
    _add_help(
        name="admin_restart",
        description="Restart the ChatMaster process (admin only).",
        long="Performs a self-restart by re-execing the Python process after closing connections.",
        usages=["/admin_restart"],
        category="Administration",
    )

    _add_help(
        name="admin_fast_restart",
        description="Immediate restart without graceful shutdown (admin only).",
        long="Exits the process about a second and a half later, without a graceful shutdown. In supervised mode, exits with code 101 to trigger an instant restart.",
        usages=["/admin_fast_restart"],
        category="Administration",
    )

    _add_help(
        name="admin_shutdown",
        description="Stop the ChatMaster process (admin only).",
        long="Closes Discord and storage, then exits the process.",
        usages=["/admin_shutdown"],
        category="Administration",
    )

    _add_help(
        name="admin_resync_commands",
        description="Re-publish bot commands in the configured scope (admin only).",
        long=(
            "Re-publishes the bot's commands in the configured scope. "
            "Use this to fix duplicate commands or sync issues.\n\n"
            "**What it does:**\n"
            "1. Syncs every command to the configured scope (this server, or every server)\n"
            "2. Removes the bot's commands from the other scope, where duplicates come from\n\n"
            "Commands stay available throughout. With server scope and no server id "
            "set, it stops with an error instead of publishing to every server."
        ),
        usages=["/admin_resync_commands"],
        category="Administration",
    )

    _add_help(
        name="relay",
        description="Enable or disable Hermes relay for approved slash commands (admin only).",
        long=(
            "Controls whether approved slash-command outputs are mirrored into Hermes's allowed test thread.\n\n"
            "`/relay mode:on` enables relay only for the admin who ran it.\n"
            "`/relay mode:on audience:all` enables relay for all users.\n"
            "`/relay mode:off` disables relay for everyone."
        ),
        usages=["/relay mode:on", "/relay mode:on audience:all", "/relay mode:off"],
        category="Administration",
        requires_administrator=True,
    )

    _add_help(
        name="semantic status",
        description="[Admin] Show semantic search indexing statistics.",
        long="Displays model info, indexed message count, worker status, and coverage percentage.",
        usages=["/semantic status"],
        category="Administration",
        requires_administrator=True,
    )

    _add_help(
        name="semantic reindex",
        description="[Admin] Trigger full reindex of messages for semantic search.",
        long="Generates embeddings for all unindexed messages in this guild. May take a while for large message histories.",
        usages=["/semantic reindex"],
        category="Administration",
        requires_administrator=True,
    )

    _add_help(
        name="semantic toggle",
        description="[Admin] Enable or disable semantic search.",
        long="Toggles semantic search on/off. When disabled, the bot uses keyword-only (FTS5) search.",
        usages=["/semantic toggle enabled:true", "/semantic toggle enabled:false"],
        category="Administration",
        requires_administrator=True,
    )

    _add_help(
        name="toolconfig",
        description="Configure the tool pipeline iteration limit (admin only).",
        long=(
            "Adjust the tool-call pipeline setting for this server.\n\n"
            "**Parameter (optional):**\n"
            "* `max_iterations` - Maximum tool-call rounds per reply (1-20)\n\n"
            "Replies and tool calls have no time limit. When the round limit is "
            "reached, the assistant answers from what its tools found so far.\n\n"
            "When called with no parameters, displays the current value.\n"
            "The setting is stored per-guild and overrides the config.yaml default."
        ),
        usages=["/toolconfig", "/toolconfig max_iterations:10"],
        category="Administration",
    )

    # ==================== BBS CONSOLIDATED ====================
    _add_help(
        name="bbs",
        description="BBS user features (location, where, post, leaders, contests).",
        long=(
            "Classic BBS (Bulletin Board System) features for user profiles and contests.\n\n"
            "**Subcommands:**\n"
            "* `/bbs location <text>` - Set your location (e.g., 'Seattle, WA')\n"
            "* `/bbs where [user]` - Show location for yourself or another user\n"
            "* `/bbs post <title> <body> [channel]` - Post a titled message to a channel\n"
            "* `/bbs leaders [type] [include_admins]` - Show leaderboards (users, commands, bots, channels)\n"
            "* `/bbs contest_list` - Show active contests and Goal Quests\n"
            "* `/bbs contest_view <id>` - View contest details (by ID or title)\n"
            "* `/bbs contest_standing <contest> [user]` - Check your rank in a contest\n"
            "* `/bbs contest_progress <contest>` - Check your progress in a goal-based contest\n\n"
            "**Contest Types:**\n"
            "* **Traditional** - Most commands during the period wins\n"
            "* **Goal Quest (All)** - First to use ALL user-level commands wins\n"
            "* **Goal Quest (Group)** - First to use all commands in a category\n"
            "* **Goal Quest (Count)** - First to reach N total commands wins\n\n"
            "**Leaderboard Options:**\n"
            "* Admin/mod commands are hidden by default. Use `show_all:True` to include them.\n"
            "* Admins/mods are **excluded from user rankings** by default (not eligible for contest prizes).\n"
            "* Use `include_admins:True` to show all users (note: they still won't win contests).\n\n"
            "**Tip:** Use `/search` for cross-channel message search. Use `/options full_width:True` for full names in leaderboards."
        ),
        usages=[
            "/bbs location text:'Seattle, WA'",
            "/bbs where user:@username",
            "/bbs post title:'News' body:'Important update!' channel:#announcements",
            "/bbs leaders type:users",
            "/bbs leaders type:users include_admins:True",
            "/bbs contest_list",
            "/bbs contest_view id:1",
            "/bbs contest_progress contest:'First to Social'"
        ],
        category="BBS",
    )

    _add_help(
        name="bbs_admin",
        description="BBS administration commands (admin/mod only).",
        long=(
            "Administrative commands for BBS contest management. Requires moderator or admin permissions.\n\n"
            "**Subcommands:**\n"
            "* `/bbs_admin contest_create <title> <desc> [end] [prizes] [goal]` - Create a contest\n"
            "* `/bbs_admin contest_create_goal <title> <desc> <goal> <target>` - Create goal-based contest\n"
            "* `/bbs_admin contest_edit <contest> [fields...]` - Edit a contest (by title or ID)\n"
            "* `/bbs_admin contest_end <contest>` - End a contest and announce winners\n"
            "* `/bbs_admin recurring_create <title> <desc> <frequency>` - Create an auto-recurring contest\n"
            "* `/bbs_admin recurring_list` - List active recurring contests\n"
            "* `/bbs_admin recurring_delete <id>` - Delete a recurring contest\n"
            "* `/bbs_admin petscii_install <codes> [mode]` - Preview, then add PETSCII tile emoji (admin only)\n"
            "* `/bbs_admin petscii_list` - List this server's PETSCII tile emoji (admin only)\n\n"
            "**Contest Goal Types:**\n"
            "* **Traditional** - Most commands wins (default)\n"
            "* **First to ALL** - First to use all user-level commands (auto-wins!)\n"
            "* **First to Group** - First to complete all commands in a category\n"
            "* **First to Count** - First to reach N total commands\n\n"
            "**Available Command Groups:** bbs, social, games, private, channel, llm, personality, memory, privacy, repo, utility, news, keys\n\n"
            "**Creating Goal-Based Contests:**\n"
            "1. Use `/bbs_admin contest_create` with `goal:` to select type\n"
            "2. For group/count goals, use `/bbs_admin contest_create_goal` with `target:`\n"
            "3. Goal quests auto-complete when someone achieves the goal!\n\n"
            "**Contest Scoring:**\n"
            "* Only **user-level commands** count (mod/admin commands excluded)\n"
            "* Admins and moderators are **excluded** from rankings\n"
            "* Goal quests announce winner automatically when achieved\n\n"
            "**Tips:**\n"
            "* Use contest title or ID (with autocomplete) for editing\n"
            "* Leave prizes empty for 'Bragging rights'\n"
            "* Use 'clear' to remove end_date or prizes"
        ),
        usages=[
            "/bbs_admin contest_create title:'Weekly Challenge' description:'Most active user wins!' end_date:'2025-12-01'",
            "/bbs_admin contest_create title:'Command Master' description:'First to use all commands!' goal:'First to use ALL commands'",
            "/bbs_admin contest_create_goal title:'Social Butterfly' description:'Master all social commands!' goal:'First to complete a group' target:'social'",
            "/bbs_admin contest_create_goal title:'Speed Run' description:'First to 100 commands!' goal:'First to reach N commands' target:'100'",
            "/bbs_admin contest_end contest:'Art Comp'"
        ],
        category="BBS",
        requires_manage_roles=True,
    )

    # ==================== POLLS ====================
    _add_help(
        name="poll create",
        description="Create a new poll (draft mode by default).",
        long="Create a poll with multiple options. Polls start in draft mode so you can add images before publishing. Use /poll publish to make it live.",
        usages=[
            "/poll create title:'Favorite color?' options:'Red, Blue, Green'",
            "/poll create title:'Best feature?' options:'A, B, C' poll_type:multiple max_choices:2",
            "/poll create title:'Quick vote' options:'Yes, No' hours:24 publish:true",
        ],
        category="BBS",
        requires_moderator=True,
    )

    _add_help(
        name="poll add_image",
        description="Add an image to a poll option (for image voting).",
        long="Attach an image to a poll option. Only works on draft polls. Images are stored temporarily until the poll is published.",
        usages=["/poll add_image poll:1 option_number:1 image:<upload>"],
        category="BBS",
        requires_moderator=True,
    )

    _add_help(
        name="poll remove_image",
        description="Remove an image from a poll option.",
        long="Remove a previously added image from a draft poll option.",
        usages=["/poll remove_image poll:1 option_number:2"],
        category="BBS",
        requires_moderator=True,
    )

    _add_help(
        name="poll publish",
        description="Publish a draft poll to open voting.",
        long="Publishes a draft poll, posting the announcement message and opening it for voting.",
        usages=["/poll publish poll:1"],
        category="BBS",
        requires_moderator=True,
    )

    _add_help(
        name="poll close",
        description="Close a poll and optionally announce results.",
        long="Closes a published poll, preventing further votes. Can optionally announce final results.",
        usages=["/poll close poll:1", "/poll close poll:1 announce:false"],
        category="BBS",
        requires_moderator=True,
    )

    _add_help(
        name="poll results",
        description="View poll results (respects visibility settings).",
        long="View current poll results. Visibility depends on poll settings: always, after voting, or after close.",
        usages=["/poll results poll:1"],
        category="BBS",
        requires_moderator=True,
    )

    _add_help(
        name="poll list",
        description="List all polls in the server.",
        long="View all polls with their status, type, and end dates.",
        usages=["/poll list", "/poll list status:draft"],
        category="BBS",
        requires_moderator=True,
    )

    _add_help(
        name="poll delete",
        description="Permanently delete a poll.",
        long="Delete a poll and all its votes. Cannot be undone.",
        usages=["/poll delete poll:1"],
        category="BBS",
        requires_moderator=True,
    )

    _add_help(
        name="poll edit",
        description="Edit poll title, description, or end date.",
        long="Modify poll settings. Works on draft and published polls.",
        usages=["/poll edit poll:1 title:'New Question?'", "/poll edit poll:1 hours:48"],
        category="BBS",
        requires_moderator=True,
    )

    _add_help(
        name="vote",
        description="Vote in a poll.",
        long="Cast your vote in an active poll. Use option number or text to select your choice.",
        usages=["/vote poll:1 option:2", "/vote poll:'Favorite color' option:'Blue'"],
        category="BBS",
    )

    _add_help(
        name="polls",
        description="List active polls you can vote in.",
        long="View all currently open polls in the server.",
        usages=["/polls"],
        category="BBS",
    )

    # ==================== ROLES ====================
    _add_help(
        name="role list",
        description="List self-assignable roles.",
        long="Shows all roles you can self-assign in this server.",
        usages=["/role list"],
        category="General",
    )

    _add_help(
        name="role join",
        description="Join a self-assignable role.",
        long="Add yourself to a role that admins have marked as self-assignable. Use `/role list` to see available roles.",
        usages=["/role join role:AI Coding", "/role join role:Art or Music"],
        category="General",
    )

    _add_help(
        name="role leave",
        description="Leave a self-assignable role.",
        long="Remove yourself from a role you previously joined. Use `/role list` to see your current roles.",
        usages=["/role leave role:AI Coding"],
        category="General",
    )

    _add_help(
        name="role add",
        description="Make a role self-assignable (admin).",
        long="Adds a role to the list users can self-assign. Cannot add roles with admin permissions. The bot's role must be higher than the target role.",
        usages=["/role add role:AI Coding", "/role add role:Art or Music description:For creative people"],
        category="Administration",
        requires_manage_roles=True,
    )

    _add_help(
        name="role remove",
        description="Remove a role from self-assignable list (admin).",
        long="Removes a role from the self-assignable list. Users who already have the role will keep it.",
        usages=["/role remove role:AI Coding"],
        category="Administration",
        requires_manage_roles=True,
    )

    # ==================== DATA ADMIN ====================
    _add_help(
        name="data_admin guild_stats",
        description="[Admin] Show data statistics for this guild.",
        long="Shows counts of records stored for this guild across major tables.",
        usages=["/data_admin guild_stats"],
        category="Administration",
    )

    _add_help(
        name="data_admin export_guild",
        description="[Admin] Export all data for this guild to JSON.",
        long="Exports all guild-specific data to a JSON file for backup or transfer.",
        usages=["/data_admin export_guild"],
        category="Administration",
    )

    # ==================== LLM (additional) ====================
    _add_help(
        name="llm models_search",
        description="Search models by name.",
        long="Search the available LLM models by model ID and display name. The text is matched anywhere in the name, ignoring case. Use * to match any run of characters, ^ to match only at the start and $ only at the end. Useful for finding specific model versions or families.",
        usages=["/llm models_search pattern:gpt*5", "/llm models_search pattern:claude provider:anthropic", "/llm models_search pattern:^gemini*flash"],
        category="AI",
        requires_guild=False,
    )

    _add_help(
        name="llm models_capabilities",
        description="Show LLM capabilities reference.",
        long="Displays a reference table explaining what each LLM capability means (thinking, vision, multimodal, function calling, etc.) and lists models that have each capability.",
        usages=["/llm models_capabilities"],
        category="AI",
        requires_guild=False,
    )

    _add_help(
        name="llm models_refresh",
        description="Refresh model list from the model registry (admin/mod only).",
        long="Syncs the model catalog from the ChameleonLabs model registry, which publishes current model IDs and per-model capabilities (vision, thinking, max output tokens) for each provider (OpenAI, Anthropic, Google). Results are saved to data/llm_models.json. The catalog also auto-syncs when older than 24 hours.",
        usages=["/llm models_refresh"],
        category="AI",
        requires_guild=False,
        requires_manage_roles=True,
    )

    _add_help(
        name="llm upgrade",
        description="Upgrade stored models to track the latest releases (admin/mod only).",
        long="Scans personalities and multi-LLM channel configs for pinned model IDs and migrates them to registry family references (e.g. claude-sonnet-4-5 becomes anthropic/sonnet), which always resolve to the latest published model at request time. Runs as a dry-run preview by default; pass apply:True to write the changes. Also reports stale model IDs the registry no longer knows. Moderators upgrade only this server's personalities; shared personalities are left to the bot owner.",
        usages=["/llm upgrade", "/llm upgrade apply:True"],
        category="AI",
        requires_guild=False,
        requires_manage_roles=True,
    )

    # ==================== REPOSITORY CONSOLIDATED ====================
    _add_help(
        name="repo",
        description="GitHub repository management commands (index, list, status, remove, access, audit).",
        long=(
            "Manage GitHub repositories for code search and LLM-assisted code understanding.\n\n"
            "**Subcommands:**\n"
            "* `/repo index <repo_url> [mode] [rebuild]` - Index a repository for code search; `rebuild:True` re-clones it from its current content (admin/mod only)\n"
            "* `/repo list` - Show all indexed repositories\n"
            "* `/repo status <repo_url>` - Show detailed status for a repository\n"
            "* `/repo remove <repo_url> [delete_clone]` - Remove a repository from index (admin)\n"
            "* `/repo access <repo_url> <level> user|role|channel` - Grant/revoke access to a private repo for a member, a role or a channel (admin)\n"
            "* `/repo audit [repo_url] [user] [page] [limit]` - View repository access audit logs, 10 per page (admin)\n\n"
            "**Indexing Modes:**\n"
            "* `full` - Index all code, documentation, and symbols (default for a new repository; a re-index keeps the current mode unless you name another, which rebuilds the index in that mode)\n"
            "* `docs_only` - Index only README and documentation files\n"
            "* `structure_only` - Index file structure and function signatures only\n\n"
            "**Access Levels (for private repos):**\n"
            "* `none` - Revoke access\n"
            "* `filtered` - Access with trade secret filtering\n"
            "* `full` - Unrestricted access\n\n**Private repositories:** nobody can search one until access is granted. A bot administrator who indexes it gets `full` access automatically, unless they already have a grant, which is kept; a moderator does not, and a bot administrator grants access with `/repo access` to a member, a role or a channel."
        ),
        usages=[
            "/repo index repo_url:owner/repo",
            "/repo index repo_url:https://github.com/owner/repo indexing_mode:docs_only",
            "/repo index repo_url:owner/repo rebuild:True",
            "/repo list",
            "/repo status repo_url:owner/repo",
            "/repo remove repo_url:owner/repo",
            "/repo access repo_url:owner/repo access_level:filtered user:@User",
                "/repo access repo_url:owner/repo access_level:full role:@Developers",
            "/repo audit",
            "/repo audit repo_url:owner/repo user:@User page:2"
        ],
        category="Repository",
    )

    return help_entries, admin_only_names


def validate_help_coverage(help_entries: dict) -> list[str]:
    """
    Compare help entries against AVAILABLE_COMMANDS from command_validator.

    Returns a list of warning strings for mismatches.
    """
    from app.command_validator import AVAILABLE_COMMANDS

    warnings = []

    help_names = set(help_entries.keys())

    # Commands in AVAILABLE_COMMANDS but missing from help entries
    missing_from_help = AVAILABLE_COMMANDS - help_names
    if missing_from_help:
        for cmd in sorted(missing_from_help):
            warnings.append(f"  MISSING from help: {cmd}")

    # Commands in help entries but not in AVAILABLE_COMMANDS
    extra_in_help = help_names - AVAILABLE_COMMANDS
    if extra_in_help:
        for cmd in sorted(extra_in_help):
            warnings.append(f"  EXTRA in help (not in AVAILABLE_COMMANDS): {cmd}")

    return warnings


def main():
    """Generate help documentation files."""
    print("Building help entries...")
    help_entries, admin_only_names = build_help_entries()
    print(f"Registered {len(help_entries)} commands")
    print(f"Admin-only commands: {len(admin_only_names)}")

    # Validate help coverage against command_validator
    print("\nValidating help coverage...")
    from app.command_validator import USER_COMMANDS, MODERATOR_COMMANDS
    warnings = validate_help_coverage(help_entries)
    if warnings:
        print("Coverage warnings:")
        for w in warnings:
            print(w)
    else:
        print("All commands covered!")

    print("\nGenerating help documentation...")
    generate_help_docs(
        help_entries,
        admin_only_names,
        user_command_names=USER_COMMANDS,
        mod_command_names=MODERATOR_COMMANDS,
    )

    # Generate multi-LLM guide
    print("\nGenerating multi-LLM guide...")
    output_dir = Path("Docs/generated")
    from app.html_guide_generator import generate_multi_llm_guide_html
    html = generate_multi_llm_guide_html()
    (output_dir / "multi-llm-guide.html").write_text(html, encoding="utf-8")

    # Generate docs index page (default landing for docs.chameleonlabs.ai)
    print("\nGenerating docs index page...")
    generate_index_html(output_dir)

    # Verify files were created
    expected_files = ["chatmaster-user.md", "chatmaster-user.html",
                     "chatmaster-moderator.md", "chatmaster-moderator.html",
                     "chatmaster-admin.md", "chatmaster-admin.html",
                     "multi-llm-guide.html", "index.html"]

    print("\nGenerated files:")
    for filename in expected_files:
        path = output_dir / filename
        if path.exists():
            size = path.stat().st_size
            print(f"  {filename}: {size:,} bytes")
        else:
            print(f"  {filename}: MISSING")

    print("\nDone!")


if __name__ == "__main__":
    main()
