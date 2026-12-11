"""
Help documentation generator for ChatMaster.

Generates pre-built documentation files for different access levels:
- chatmaster-user.md, chatmaster-user.html: Commands available to all users
- chatmaster-moderator.md, chatmaster-moderator.html: Commands requiring Manage Roles/Channels
- chatmaster-admin.md, chatmaster-admin.html: Commands requiring Administrator or config admin_user_ids

Files are generated at bot startup and hosted at docs.chameleonlabs.ai.
"""

from typing import Dict, List
from pathlib import Path
import logging

from app.interactive_docs import (
    DocCategory, DocItem, escape_html, markdown_to_html, render_interactive_page,
)

log = logging.getLogger(__name__)


class HelpGenerator:
    """Generates help documentation files for different access levels."""

    def __init__(self, help_entries: Dict[str, dict], admin_only_names: set[str],
                 user_command_names: set[str] | None = None,
                 mod_command_names: set[str] | None = None,
                 output_dir: str = "Docs/generated"):
        """
        Initialize the help generator.

        Args:
            help_entries: Dictionary of command help entries from discord_client
            admin_only_names: Set of command names that require config admin_user_ids
            user_command_names: Set of command names accessible to regular users
            mod_command_names: Set of command names accessible to moderators (superset of user)
            output_dir: Directory to write generated files (default: Docs/generated)
        """
        self.help_entries = help_entries
        self.admin_only_names = admin_only_names
        self.user_command_names = user_command_names or set()
        self.mod_command_names = mod_command_names or set()
        self.output_dir = Path(output_dir)
        self.output_dir.mkdir(parents=True, exist_ok=True)

    def categorize_commands(self) -> tuple[List[dict], List[dict], List[dict]]:
        """
        Categorize commands by access level using command_validator sets as
        the primary source of truth, with _add_help flags as fallback.

        Returns:
            (user_commands, moderator_commands, admin_commands)
        """
        user_cmds = []
        moderator_cmds = []
        admin_cmds = []

        for entry in self.help_entries.values():
            name = entry["name"]

            # If command_validator sets are available, use them as primary source
            if self.user_command_names or self.mod_command_names:
                if name in self.user_command_names:
                    user_cmds.append(entry)
                elif name in self.mod_command_names:
                    moderator_cmds.append(entry)
                else:
                    # Not in user or mod sets → admin
                    admin_cmds.append(entry)
            else:
                # Fallback: use _add_help flags only
                if name in self.admin_only_names or entry.get("requires_administrator"):
                    admin_cmds.append(entry)
                elif (entry.get("requires_manage_roles") or entry.get("requires_manage_channels")
                      or entry.get("requires_moderator")):
                    moderator_cmds.append(entry)
                else:
                    user_cmds.append(entry)

        return user_cmds, moderator_cmds, admin_cmds

    def generate_markdown(self, commands: List[dict], title: str, filename: str,
                          access_note: str = "", header_note: str = ""):
        """
        Generate a markdown file for a set of commands.

        Args:
            commands: List of command entries
            title: Title for the document
            filename: Output filename (e.g., "user.md")
            access_note: Optional access requirements note to display at the top
            header_note: Optional branding/intro note shown at the very top
        """
        lines = [f"# {title}\n"]

        if header_note:
            lines.append(f"\n{header_note}\n")

        if access_note:
            lines.append(f"\n{access_note}\n")

        if header_note or access_note:
            lines.append("\n---\n")

        # Group by category
        cats_order = ["AI", "AI-Multi", "General", "Private Area", "BBS", "Invites", "Keys", "Assets", "Reports", "Games", "Moderation", "Administration", "Privacy", "Alert API", "Repository", "Search"]
        by_cat: Dict[str, List[dict]] = {c: [] for c in cats_order}

        for cmd in sorted(commands, key=lambda x: x["name"]):
            by_cat.setdefault(cmd["category"], []).append(cmd)

        # Generate content for each category
        for cat in cats_order:
            items = by_cat.get(cat, [])
            if not items:
                continue

            lines.append(f"\n## {cat}\n")

            for cmd in items:
                lines.append(f"### `/{cmd['name']}`\n")
                lines.append(f"{cmd['description']}\n")

                if cmd.get("long"):
                    lines.append(f"\n{cmd['long']}\n")

                # Permission badges
                perms = []
                if cmd["name"] in self.admin_only_names:
                    perms.append("🔐 **Admin**")
                if cmd.get("requires_administrator"):
                    perms.append("🔐 **Administrator**")
                if cmd.get("requires_manage_channels"):
                    perms.append("🔧 **Manage Channels**")
                if cmd.get("requires_manage_roles"):
                    perms.append("👥 **Manage Roles**")

                if perms:
                    lines.append(f"\n**Required Permissions:** {', '.join(perms)}\n")

                # Usage examples
                if cmd.get("usages"):
                    lines.append("\n**Examples:**\n")
                    for usage in cmd["usages"]:
                        lines.append(f"- `{usage}`\n")

                lines.append("\n---\n")

        output_path = self.output_dir / filename
        output_path.write_text("\n".join(lines), encoding="utf-8")
        log.info(f"Generated markdown: {output_path}")

    def generate_html_interactive(self, commands: List[dict], title: str, filename: str,
                                   access_note: str = "", header_note: str = ""):
        """
        Generate an interactive HTML file with theme toggle, search, sidebar nav, and collapsible sections.

        Args:
            commands: List of command entries
            title: Title for the document
            filename: Output filename (e.g., "user.html")
            access_note: Optional access requirements note to display at the top
            header_note: Optional branding/intro note shown at the very top
        """
        # Group by category
        cats_order = ["AI", "AI-Multi", "General", "Private Area", "BBS", "Invites", "Keys", "Assets", "Reports", "Games", "Moderation", "Administration", "Privacy", "Alert API", "Repository", "Search"]
        by_cat: Dict[str, List[dict]] = {c: [] for c in cats_order}

        for cmd in sorted(commands, key=lambda x: x["name"]):
            by_cat.setdefault(cmd["category"], []).append(cmd)

        categories = []
        for cat in cats_order:
            items = by_cat.get(cat, [])
            if not items:
                continue
            doc_items = [
                DocItem(
                    id=cmd["name"].replace(" ", "-"),
                    title=f"/{cmd['name']}",
                    brief=cmd["description"],
                    details_html=self._command_details_html(cmd),
                )
                for cmd in items
            ]
            categories.append(DocCategory(name=cat, items=doc_items))

        html = render_interactive_page(
            title=title,
            categories=categories,
            labels=("Categories", "Commands", "Full Details"),
            header_note=header_note,
            access_note=access_note,
            search_placeholder="Search commands...",
        )

        output_path = self.output_dir / filename
        output_path.write_text(html, encoding="utf-8")
        log.info(f"Generated interactive HTML: {output_path}")

    def _command_details_html(self, cmd: dict) -> str:
        """Build the expanded-details HTML for one command (escaped here)."""
        parts = []
        if cmd.get("long"):
            parts.append(f"<div class='item-long'>{markdown_to_html(cmd['long'])}</div>")
        badges = []
        if cmd["name"] in self.admin_only_names:
            badges.append("<span class='badge admin'>🔐 Admin</span>")
        if cmd.get("requires_administrator"):
            badges.append("<span class='badge admin'>🔐 Administrator</span>")
        if cmd.get("requires_manage_channels"):
            badges.append("<span class='badge'>🔧 Manage Channels</span>")
        if cmd.get("requires_manage_roles"):
            badges.append("<span class='badge'>👥 Manage Roles</span>")
        if badges:
            parts.append("<div class='badges'>" + "".join(badges) + "</div>")
        if cmd.get("usages"):
            examples = "".join(f"<div class='example'>{escape_html(u)}</div>" for u in cmd["usages"])
            parts.append(f"<div class='examples'><h4>Examples:</h4>{examples}</div>")
        return "".join(parts)

    def generate_html_dark(self, commands: List[dict], title: str, filename: str):
        """
        Generate a dark-themed HTML file for a set of commands.

        Args:
            commands: List of command entries
            title: Title for the document
            filename: Output filename (e.g., "user.html")
        """
        html_parts = [
            "<!DOCTYPE html>",
            "<html lang='en'>",
            "<head>",
            "  <meta charset='UTF-8'>",
            "  <meta name='viewport' content='width=device-width, initial-scale=1.0'>",
            f"  <title>{title}</title>",
            "  <style>",
            "    body {",
            "      font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Oxygen, Ubuntu, Cantarell, sans-serif;",
            "      background: linear-gradient(135deg, #0b0b0b 0%, #1a1a2e 100%);",
            "      color: #c7f0f7;",
            "      line-height: 1.6;",
            "      margin: 0;",
            "      padding: 20px;",
            "      min-height: 100vh;",
            "    }",
            "    .container {",
            "      max-width: 900px;",
            "      margin: 0 auto;",
            "      background: rgba(15, 15, 30, 0.85);",
            "      border-radius: 12px;",
            "      padding: 40px;",
            "      box-shadow: 0 8px 32px rgba(0, 255, 255, 0.1);",
            "      border: 1px solid rgba(0, 255, 255, 0.2);",
            "    }",
            "    h1 {",
            "      color: #00ffff;",
            "      text-align: center;",
            "      margin-bottom: 40px;",
            "      font-size: 2.5em;",
            "      text-shadow: 0 0 20px rgba(0, 255, 255, 0.5);",
            "    }",
            "    h2 {",
            "      color: #ff00ff;",
            "      margin-top: 40px;",
            "      margin-bottom: 20px;",
            "      padding-bottom: 10px;",
            "      border-bottom: 2px solid rgba(255, 0, 255, 0.3);",
            "      font-size: 1.8em;",
            "    }",
            "    .command {",
            "      background: rgba(0, 0, 0, 0.3);",
            "      border-left: 4px solid #00ffff;",
            "      padding: 20px;",
            "      margin: 20px 0;",
            "      border-radius: 6px;",
            "    }",
            "    .command-name {",
            "      color: #00ffff;",
            "      font-size: 1.4em;",
            "      font-family: 'Cascadia Mono', 'Consolas', monospace;",
            "      margin-bottom: 10px;",
            "    }",
            "    .command-desc {",
            "      color: #c7f0f7;",
            "      margin-bottom: 15px;",
            "    }",
            "    .command-long {",
            "      color: #a0d0d7;",
            "      margin: 15px 0;",
            "      padding: 15px;",
            "      background: rgba(0, 0, 0, 0.2);",
            "      border-radius: 4px;",
            "    }",
            "    .badges {",
            "      margin: 15px 0;",
            "    }",
            "    .badge {",
            "      display: inline-block;",
            "      background: rgba(255, 0, 255, 0.2);",
            "      color: #ff00ff;",
            "      padding: 5px 12px;",
            "      border-radius: 12px;",
            "      font-size: 0.85em;",
            "      margin-right: 8px;",
            "      border: 1px solid rgba(255, 0, 255, 0.3);",
            "    }",
            "    .badge.admin {",
            "      background: rgba(255, 100, 100, 0.2);",
            "      color: #ff6464;",
            "      border-color: rgba(255, 100, 100, 0.3);",
            "    }",
            "    .examples {",
            "      margin-top: 15px;",
            "    }",
            "    .examples h4 {",
            "      color: #00ffff;",
            "      font-size: 1em;",
            "      margin-bottom: 10px;",
            "    }",
            "    .example {",
            "      background: rgba(0, 0, 0, 0.4);",
            "      padding: 10px 15px;",
            "      margin: 5px 0;",
            "      border-radius: 4px;",
            "      font-family: 'Cascadia Mono', 'Consolas', monospace;",
            "      color: #00ff88;",
            "      font-size: 0.95em;",
            "    }",
            "    code {",
            "      background: rgba(0, 0, 0, 0.4);",
            "      padding: 2px 6px;",
            "      border-radius: 3px;",
            "      font-family: 'Cascadia Mono', 'Consolas', monospace;",
            "      color: #00ff88;",
            "    }",
            "    a {",
            "      color: #00ffff;",
            "      text-decoration: none;",
            "    }",
            "    a:hover {",
            "      text-decoration: underline;",
            "    }",
            "    .help-list {",
            "      margin: 10px 0 10px 20px;",
            "      padding: 0;",
            "      list-style-type: disc;",
            "    }",
            "    .help-list li {",
            "      margin: 6px 0;",
            "      padding-left: 5px;",
            "      color: #a0d0d7;",
            "    }",
            "    .command-long p {",
            "      margin: 8px 0;",
            "    }",
            "    .command-long strong {",
            "      color: #00ffff;",
            "    }",
            "  </style>",
            "</head>",
            "<body>",
            "  <div class='container'>",
            f"    <h1>{title}</h1>",
        ]

        # Group by category
        cats_order = ["AI", "AI-Multi", "General", "Private Area", "BBS", "Invites", "Keys", "Assets", "Reports", "Games", "Moderation", "Administration", "Privacy", "Alert API", "Repository", "Search"]
        by_cat: Dict[str, List[dict]] = {c: [] for c in cats_order}

        for cmd in sorted(commands, key=lambda x: x["name"]):
            by_cat.setdefault(cmd["category"], []).append(cmd)

        # Generate content for each category
        for cat in cats_order:
            items = by_cat.get(cat, [])
            if not items:
                continue

            html_parts.append(f"    <h2>{cat}</h2>")

            for cmd in items:
                html_parts.append("    <div class='command'>")
                html_parts.append(f"      <div class='command-name'>/{cmd['name']}</div>")
                html_parts.append(f"      <div class='command-desc'>{self._escape_html(cmd['description'])}</div>")

                if cmd.get("long"):
                    html_parts.append(f"      <div class='command-long'>{self._escape_html(cmd['long'])}</div>")

                # Permission badges
                perms = []
                if cmd["name"] in self.admin_only_names:
                    perms.append(("<span class='badge admin'>🔐 Admin</span>", "admin"))
                if cmd.get("requires_administrator"):
                    perms.append(("<span class='badge admin'>🔐 Administrator</span>", "admin"))
                if cmd.get("requires_manage_channels"):
                    perms.append(("<span class='badge'>🔧 Manage Channels</span>", ""))
                if cmd.get("requires_manage_roles"):
                    perms.append(("<span class='badge'>👥 Manage Roles</span>", ""))

                if perms:
                    html_parts.append("      <div class='badges'>")
                    for badge, _ in perms:
                        html_parts.append(f"        {badge}")
                    html_parts.append("      </div>")

                # Usage examples
                if cmd.get("usages"):
                    html_parts.append("      <div class='examples'>")
                    html_parts.append("        <h4>Examples:</h4>")
                    for usage in cmd["usages"]:
                        html_parts.append(f"        <div class='example'>{self._escape_html(usage)}</div>")
                    html_parts.append("      </div>")

                html_parts.append("    </div>")

        html_parts.extend([
            "  </div>",
            "</body>",
            "</html>",
        ])

        output_path = self.output_dir / filename
        output_path.write_text("\n".join(html_parts), encoding="utf-8")
        log.info(f"Generated dark HTML: {output_path}")

    def generate_html_light(self, commands: List[dict], title: str, filename: str):
        """
        Generate a light-themed HTML file for a set of commands (for multi_llm_guide).

        Args:
            commands: List of command entries
            title: Title for the document
            filename: Output filename (e.g., "multi_llm_guide.html")
        """
        html_parts = [
            "<!DOCTYPE html>",
            "<html lang='en'>",
            "<head>",
            "  <meta charset='UTF-8'>",
            "  <meta name='viewport' content='width=device-width, initial-scale=1.0'>",
            f"  <title>{title}</title>",
            "  <style>",
            "    body {",
            "      font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Oxygen, Ubuntu, Cantarell, sans-serif;",
            "      background: linear-gradient(135deg, #f5f7fa 0%, #c3cfe2 100%);",
            "      color: #2d3748;",
            "      line-height: 1.6;",
            "      margin: 0;",
            "      padding: 20px;",
            "      min-height: 100vh;",
            "    }",
            "    .container {",
            "      max-width: 900px;",
            "      margin: 0 auto;",
            "      background: white;",
            "      border-radius: 12px;",
            "      padding: 40px;",
            "      box-shadow: 0 8px 32px rgba(0, 0, 0, 0.1);",
            "    }",
            "    h1 {",
            "      color: #2b6cb0;",
            "      text-align: center;",
            "      margin-bottom: 40px;",
            "      font-size: 2.5em;",
            "    }",
            "    h2 {",
            "      color: #805ad5;",
            "      margin-top: 40px;",
            "      margin-bottom: 20px;",
            "      padding-bottom: 10px;",
            "      border-bottom: 2px solid #e2e8f0;",
            "      font-size: 1.8em;",
            "    }",
            "    .command {",
            "      background: #f7fafc;",
            "      border-left: 4px solid #4299e1;",
            "      padding: 20px;",
            "      margin: 20px 0;",
            "      border-radius: 6px;",
            "    }",
            "    .command-name {",
            "      color: #2b6cb0;",
            "      font-size: 1.4em;",
            "      font-family: 'Cascadia Mono', 'Consolas', monospace;",
            "      margin-bottom: 10px;",
            "    }",
            "    .command-desc {",
            "      color: #4a5568;",
            "      margin-bottom: 15px;",
            "    }",
            "    .command-long {",
            "      color: #2d3748;",
            "      margin: 15px 0;",
            "      padding: 15px;",
            "      background: #edf2f7;",
            "      border-radius: 4px;",
            "    }",
            "    .badges {",
            "      margin: 15px 0;",
            "    }",
            "    .badge {",
            "      display: inline-block;",
            "      background: #bee3f8;",
            "      color: #2c5282;",
            "      padding: 5px 12px;",
            "      border-radius: 12px;",
            "      font-size: 0.85em;",
            "      margin-right: 8px;",
            "    }",
            "    .badge.admin {",
            "      background: #fed7d7;",
            "      color: #c53030;",
            "    }",
            "    .examples {",
            "      margin-top: 15px;",
            "    }",
            "    .examples h4 {",
            "      color: #2b6cb0;",
            "      font-size: 1em;",
            "      margin-bottom: 10px;",
            "    }",
            "    .example {",
            "      background: #edf2f7;",
            "      padding: 10px 15px;",
            "      margin: 5px 0;",
            "      border-radius: 4px;",
            "      font-family: 'Cascadia Mono', 'Consolas', monospace;",
            "      color: #276749;",
            "      font-size: 0.95em;",
            "    }",
            "    code {",
            "      background: #edf2f7;",
            "      padding: 2px 6px;",
            "      border-radius: 3px;",
            "      font-family: 'Cascadia Mono', 'Consolas', monospace;",
            "      color: #276749;",
            "    }",
            "    a {",
            "      color: #2b6cb0;",
            "      text-decoration: none;",
            "    }",
            "    a:hover {",
            "      text-decoration: underline;",
            "    }",
            "    .help-list {",
            "      margin: 10px 0 10px 20px;",
            "      padding: 0;",
            "      list-style-type: disc;",
            "    }",
            "    .help-list li {",
            "      margin: 6px 0;",
            "      padding-left: 5px;",
            "      color: #4a5568;",
            "    }",
            "    .command-long p {",
            "      margin: 8px 0;",
            "    }",
            "    .command-long strong {",
            "      color: #2b6cb0;",
            "    }",
            "  </style>",
            "</head>",
            "<body>",
            "  <div class='container'>",
            f"    <h1>{title}</h1>",
        ]

        # Group by category
        cats_order = ["AI", "AI-Multi", "General", "Private Area", "BBS", "Invites", "Keys", "Assets", "Reports", "Games", "Moderation", "Administration", "Privacy", "Alert API", "Repository", "Search"]
        by_cat: Dict[str, List[dict]] = {c: [] for c in cats_order}

        for cmd in sorted(commands, key=lambda x: x["name"]):
            by_cat.setdefault(cmd["category"], []).append(cmd)

        # Generate content for each category
        for cat in cats_order:
            items = by_cat.get(cat, [])
            if not items:
                continue

            html_parts.append(f"    <h2>{cat}</h2>")

            for cmd in items:
                html_parts.append("    <div class='command'>")
                html_parts.append(f"      <div class='command-name'>/{cmd['name']}</div>")
                html_parts.append(f"      <div class='command-desc'>{self._escape_html(cmd['description'])}</div>")

                if cmd.get("long"):
                    html_parts.append(f"      <div class='command-long'>{self._escape_html(cmd['long'])}</div>")

                # Permission badges
                perms = []
                if cmd["name"] in self.admin_only_names:
                    perms.append("<span class='badge admin'>🔐 Admin</span>")
                if cmd.get("requires_administrator"):
                    perms.append("<span class='badge admin'>🔐 Administrator</span>")
                if cmd.get("requires_manage_channels"):
                    perms.append("<span class='badge'>🔧 Manage Channels</span>")
                if cmd.get("requires_manage_roles"):
                    perms.append("<span class='badge'>👥 Manage Roles</span>")

                if perms:
                    html_parts.append("      <div class='badges'>")
                    for badge in perms:
                        html_parts.append(f"        {badge}")
                    html_parts.append("      </div>")

                # Usage examples
                if cmd.get("usages"):
                    html_parts.append("      <div class='examples'>")
                    html_parts.append("        <h4>Examples:</h4>")
                    for usage in cmd["usages"]:
                        html_parts.append(f"        <div class='example'>{self._escape_html(usage)}</div>")
                    html_parts.append("      </div>")

                html_parts.append("    </div>")

        html_parts.extend([
            "  </div>",
            "</body>",
            "</html>",
        ])

        output_path = self.output_dir / filename
        output_path.write_text("\n".join(html_parts), encoding="utf-8")
        log.info(f"Generated light HTML: {output_path}")

    def _escape_html(self, text: str) -> str:
        """Escape HTML special characters and convert markdown to HTML.

        Delegates to the shared interactive_docs.markdown_to_html so every
        generator renders markdown identically.
        """
        return markdown_to_html(text)

    def generate_all(self):
        """Generate all documentation files (MD + HTML for each access level)."""
        user_cmds, mod_cmds, admin_cmds = self.categorize_commands()

        log.info("Generating help documentation files...")

        # Branding header (markdown version)
        header_note_md = (
            "**Chameleon Labs Discord Help** | "
            "Join us: [discord.gg/chameleonlabs](https://discord.gg/chameleonlabs)\n\n"
            "Mention **@ChatMaster** in any channel to start a free AI conversation "
            "powered by leading models from OpenAI, Anthropic, and Google."
        )

        # Branding header (HTML version - raw HTML, not escaped)
        header_note_html = (
            "<strong>Chameleon Labs Discord Help</strong> | "
            "Join us: <a href='https://discord.gg/chameleonlabs' target='_blank'>discord.gg/chameleonlabs</a>"
            "<br>"
            "Mention <strong>@ChatMaster</strong> in any channel to start a free AI conversation "
            "powered by leading models from OpenAI, Anthropic, and Google."
        )

        # Access requirement notices
        mod_access_note = (
            "**Access Required:** These commands require **Manage Roles** and/or "
            "**Manage Channels** permissions on your Discord server. The specific "
            "permission needed is listed with each command below. Available permissions "
            "vary by guild/server configuration."
        )
        admin_access_note = (
            "**Access Required:** These commands require the **Administrator** permission "
            "on your Discord server. Server owners and users with the Administrator "
            "permission can use these commands. Available permissions vary by guild/server "
            "configuration."
        )

        # Generate user docs
        self.generate_markdown(
            user_cmds, "Chameleon Labs Help - User Commands", "chatmaster-user.md",
            header_note=header_note_md)
        self.generate_html_interactive(
            user_cmds, "Chameleon Labs Help - User Commands", "chatmaster-user.html",
            header_note=header_note_html)

        # Generate moderator docs
        self.generate_markdown(
            mod_cmds, "Chameleon Labs Help - Moderator Commands", "chatmaster-moderator.md",
            access_note=mod_access_note, header_note=header_note_md)
        self.generate_html_interactive(
            mod_cmds, "Chameleon Labs Help - Moderator Commands", "chatmaster-moderator.html",
            access_note=mod_access_note, header_note=header_note_html)

        # Generate admin docs
        self.generate_markdown(
            admin_cmds, "Chameleon Labs Help - Administrator Commands", "chatmaster-admin.md",
            access_note=admin_access_note, header_note=header_note_md)
        self.generate_html_interactive(
            admin_cmds, "Chameleon Labs Help - Administrator Commands", "chatmaster-admin.html",
            access_note=admin_access_note, header_note=header_note_html)

        log.info(f"Help documentation generated in {self.output_dir}")


def generate_help_docs(help_entries: Dict[str, dict], admin_only_names: set[str],
                       user_command_names: set[str] | None = None,
                       mod_command_names: set[str] | None = None,
                       output_dir: str = "Docs/generated"):
    """
    Convenience function to generate all help documentation.

    Args:
        help_entries: Dictionary of command help entries from discord_client
        admin_only_names: Set of command names that require config admin_user_ids
        user_command_names: Set of command names accessible to regular users
        mod_command_names: Set of command names accessible to moderators
        output_dir: Directory to write generated files (default: Docs/generated)
    """
    generator = HelpGenerator(help_entries, admin_only_names,
                              user_command_names=user_command_names,
                              mod_command_names=mod_command_names,
                              output_dir=output_dir)
    generator.generate_all()


# Pages hosted at docs.chameleonlabs.ai — update this list when adding new pages.
_DOCS_PAGES = [
    {
        "filename": "chatmaster-user.html",
        "title": "User Commands",
        "description": "Complete reference for all user-facing ChatMaster slash commands.",
        "icon": "👤",
    },
    {
        "filename": "chatmaster-moderator.html",
        "title": "Moderator Commands",
        "description": "Commands available to server moderators for managing members and content.",
        "icon": "🛡️",
    },
    {
        "filename": "chatmaster-admin.html",
        "title": "Admin Commands",
        "description": "Administrative commands for configuring ChatMaster on your server.",
        "icon": "⚙️",
    },
    {
        "filename": "multi-llm-guide.html",
        "title": "Multi-LLM Guide",
        "description": "How to run multi-participant AI conversations with multiple LLM models simultaneously.",
        "icon": "🤖",
    },
]


def generate_index_html(output_dir: Path) -> None:
    """Generate index.html — the default landing page for docs.chameleonlabs.ai."""
    from datetime import datetime, timezone

    generated_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

    cards_html = ""
    for page in _DOCS_PAGES:
        cards_html += f"""
      <a class='doc-card' href='{page["filename"]}'>
        <span class='card-icon'>{page["icon"]}</span>
        <div class='card-body'>
          <div class='card-title'>{page["title"]}</div>
          <div class='card-desc'>{page["description"]}</div>
        </div>
        <span class='card-arrow'>→</span>
      </a>"""

    html = f"""<!DOCTYPE html>
<html lang='en'>
<head>
  <meta charset='UTF-8'>
  <meta name='viewport' content='width=device-width, initial-scale=1.0'>
  <title>Chameleon Labs — Documentation</title>
  <style>
    :root {{
      --bg-primary: #0b0b0b;
      --bg-secondary: #1a1a2e;
      --bg-tertiary: rgba(15, 15, 30, 0.85);
      --bg-card: rgba(0, 255, 255, 0.06);
      --bg-card-hover: rgba(0, 255, 255, 0.13);
      --text-primary: #c7f0f7;
      --text-secondary: #a0d0d7;
      --accent-primary: #00ffff;
      --accent-secondary: #ff00ff;
      --border-color: rgba(0, 255, 255, 0.25);
      --shadow-color: rgba(0, 255, 255, 0.15);
    }}
    [data-theme='light'] {{
      --bg-primary: #f5f7fa;
      --bg-secondary: #c3cfe2;
      --bg-tertiary: white;
      --bg-card: #f7fafc;
      --bg-card-hover: rgba(66, 153, 225, 0.1);
      --text-primary: #2d3748;
      --text-secondary: #4a5568;
      --accent-primary: #2b6cb0;
      --accent-secondary: #805ad5;
      --border-color: #e2e8f0;
      --shadow-color: rgba(0, 0, 0, 0.1);
    }}
    * {{ margin: 0; padding: 0; box-sizing: border-box; }}
    body {{
      font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Oxygen, Ubuntu, Cantarell, sans-serif;
      background: linear-gradient(135deg, var(--bg-primary) 0%, var(--bg-secondary) 100%);
      color: var(--text-primary);
      line-height: 1.6;
      min-height: 100vh;
      transition: background 0.3s ease, color 0.3s ease;
      display: flex;
      flex-direction: column;
      align-items: center;
    }}
    .top-bar {{
      width: 100%;
      display: flex;
      justify-content: flex-end;
      padding: 16px 24px 0;
    }}
    .theme-toggle {{
      background: var(--accent-primary);
      color: var(--bg-primary);
      border: none;
      padding: 8px 18px;
      border-radius: 6px;
      cursor: pointer;
      font-size: 0.85em;
      font-weight: 600;
      transition: opacity 0.2s;
    }}
    .theme-toggle:hover {{ opacity: 0.8; }}
    .hero {{
      text-align: center;
      padding: 60px 24px 40px;
      max-width: 700px;
    }}
    .hero-logo {{
      font-size: 3em;
      margin-bottom: 12px;
    }}
    .hero h1 {{
      font-size: 2.2em;
      color: var(--accent-primary);
      letter-spacing: 0.02em;
      margin-bottom: 10px;
    }}
    .hero p {{
      color: var(--text-secondary);
      font-size: 1.05em;
    }}
    .hero a {{
      color: var(--accent-primary);
      text-decoration: none;
    }}
    .hero a:hover {{ text-decoration: underline; }}
    .card-grid {{
      display: flex;
      flex-direction: column;
      gap: 14px;
      width: 100%;
      max-width: 680px;
      padding: 0 24px 60px;
    }}
    .doc-card {{
      display: flex;
      align-items: center;
      gap: 18px;
      background: var(--bg-card);
      border: 1px solid var(--border-color);
      border-radius: 10px;
      padding: 20px 22px;
      text-decoration: none;
      color: inherit;
      transition: background 0.2s, box-shadow 0.2s, transform 0.15s;
      box-shadow: 0 2px 8px var(--shadow-color);
    }}
    .doc-card:hover {{
      background: var(--bg-card-hover);
      box-shadow: 0 4px 16px var(--shadow-color);
      transform: translateY(-2px);
    }}
    .card-icon {{
      font-size: 2em;
      flex-shrink: 0;
      width: 48px;
      text-align: center;
    }}
    .card-body {{ flex: 1; }}
    .card-title {{
      font-size: 1.1em;
      font-weight: 700;
      color: var(--accent-primary);
      margin-bottom: 3px;
    }}
    .card-desc {{ color: var(--text-secondary); font-size: 0.92em; }}
    .card-arrow {{
      font-size: 1.3em;
      color: var(--accent-primary);
      opacity: 0.7;
      flex-shrink: 0;
    }}
    footer {{
      margin-top: auto;
      padding-bottom: 24px;
      color: var(--text-secondary);
      font-size: 0.8em;
      text-align: center;
    }}
    footer a {{ color: var(--accent-secondary); text-decoration: none; }}
    footer a:hover {{ text-decoration: underline; }}
  </style>
</head>
<body>
  <div class='top-bar'>
    <button class='theme-toggle' onclick='toggleTheme()' id='theme-btn'>☀️ Light Mode</button>
  </div>
  <div class='hero'>
    <div class='hero-logo'>🦎</div>
    <h1>ChatMaster Documentation</h1>
    <p>
      Command reference and guides for the
      <a href='https://discord.gg/chameleonlabs' target='_blank'>Chameleon Labs</a>
      ChatMaster Discord bot.
    </p>
  </div>
  <div class='card-grid'>{cards_html}
  </div>
  <footer>Generated {generated_at} &nbsp;·&nbsp; <a href='https://discord.gg/chameleonlabs' target='_blank'>discord.gg/chameleonlabs</a></footer>
  <script>
    const saved = localStorage.getItem('theme');
    if (saved === 'light') {{
      document.documentElement.setAttribute('data-theme', 'light');
      document.getElementById('theme-btn').textContent = '🌙 Dark Mode';
    }}
    function toggleTheme() {{
      const isLight = document.documentElement.getAttribute('data-theme') === 'light';
      if (isLight) {{
        document.documentElement.removeAttribute('data-theme');
        document.getElementById('theme-btn').textContent = '☀️ Light Mode';
        localStorage.setItem('theme', 'dark');
      }} else {{
        document.documentElement.setAttribute('data-theme', 'light');
        document.getElementById('theme-btn').textContent = '🌙 Dark Mode';
        localStorage.setItem('theme', 'light');
      }}
    }}
  </script>
</body>
</html>"""

    output_path = output_dir / "index.html"
    output_path.write_text(html, encoding="utf-8")
    log.info(f"Generated docs index: {output_path}")
