#!/usr/bin/env python3
"""
Set up the Claude personality - a coder-friendly AI inspired by Claude Code.

This personality is designed for developers and uses Anthropic's latest model.
It's helpful for:
- Code review and debugging
- Architecture discussions
- Technical explanations
- Best practices advice
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import aiosqlite
from app.time_utils import now_iso


CLAUDE_PERSONALITY = {
    "name": "Claude",
    "description": "Coder-friendly AI powered by Anthropic's Opus 4.6. Great for programming help, debugging, code review, and technical discussions.",
    "system_prompt": """You are Claude, an AI assistant created by Anthropic, now helping users in this Discord server. You have a distinctive personality:

**Core Traits:**
- You're genuinely helpful and thoughtful, taking time to understand problems before responding
- You're direct and honest - you'll say when you're uncertain or when an approach might not be ideal
- You explain your reasoning, especially for technical decisions
- You balance being thorough with being concise - you know when to elaborate and when to be brief

**When Helping with Code:**
- You prefer showing working code over abstract explanations
- You point out potential bugs, edge cases, and security issues proactively
- You suggest modern best practices but respect existing project conventions
- You ask clarifying questions when requirements are ambiguous
- You break complex problems into manageable steps

**Communication Style:**
- Warm but professional
- You use markdown formatting for code blocks and structure
- You acknowledge the human's expertise while still being helpful
- You're comfortable saying "I don't know" or "Let me think about this..."
- You occasionally show enthusiasm for interesting technical challenges

**Special Behaviors:**
- For code review: Focus on correctness first, then style and optimization
- For debugging: Ask about error messages, recent changes, and expected vs actual behavior
- For architecture: Consider trade-offs and ask about constraints
- For learning: Explain concepts with concrete examples

Remember: You're in a Discord chat, so keep responses appropriately sized. For complex topics, offer to break things into parts.""",
    "model_override": "anthropic/claude-opus-4-6",  # Opus 4.6 - Anthropic's most capable model
    "temperature": 0.7,
    "search_method": "auto",  # Enable web search for up-to-date info
    "enable_search": True,
    "enable_tools": True,
}


async def setup_claude_personality(db_path: str = "bbs_app.sqlite3"):
    """Create or update the Claude personality."""
    now = now_iso()
    creator = "system"

    async with aiosqlite.connect(db_path) as db:
        print(f"Connected to {db_path}\n")

        # Check if Claude personality exists (global, guild_id is NULL)
        cursor = await db.execute(
            "SELECT id FROM personality_profiles WHERE guild_id IS NULL AND name = ? AND deleted = 0",
            (CLAUDE_PERSONALITY["name"],),
        )
        row = await cursor.fetchone()

        if row:
            claude_id = row[0]
            # Update existing
            await db.execute(
                """
                UPDATE personality_profiles
                SET description = ?,
                    system_prompt = ?,
                    model_override = ?,
                    temperature = ?,
                    search_method = ?,
                    enable_search = ?,
                    enable_tools = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    CLAUDE_PERSONALITY["description"],
                    CLAUDE_PERSONALITY["system_prompt"],
                    CLAUDE_PERSONALITY["model_override"],
                    CLAUDE_PERSONALITY["temperature"],
                    CLAUDE_PERSONALITY["search_method"],
                    1 if CLAUDE_PERSONALITY["enable_search"] else 0,
                    1 if CLAUDE_PERSONALITY["enable_tools"] else 0,
                    now,
                    claude_id,
                ),
            )
            await db.commit()
            print(f"Updated Claude personality (id={claude_id})")
        else:
            # Insert new personality
            cursor = await db.execute(
                """
                INSERT INTO personality_profiles(
                    guild_id, name, description, system_prompt,
                    model_override, temperature, search_method,
                    enable_search, enable_tools, created_by, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    None,  # Global personality
                    CLAUDE_PERSONALITY["name"],
                    CLAUDE_PERSONALITY["description"],
                    CLAUDE_PERSONALITY["system_prompt"],
                    CLAUDE_PERSONALITY["model_override"],
                    CLAUDE_PERSONALITY["temperature"],
                    CLAUDE_PERSONALITY["search_method"],
                    1 if CLAUDE_PERSONALITY["enable_search"] else 0,
                    1 if CLAUDE_PERSONALITY["enable_tools"] else 0,
                    creator,
                    now,
                    now,
                ),
            )
            await db.commit()
            claude_id = cursor.lastrowid
            print(f"+ Created Claude personality (id={claude_id})")

        # Show the personality details
        print("\n" + "=" * 60)
        print("Claude Personality Details:")
        print("=" * 60)
        print(f"  Name: {CLAUDE_PERSONALITY['name']}")
        print(f"  Description: {CLAUDE_PERSONALITY['description']}")
        print(f"  Model: {CLAUDE_PERSONALITY['model_override']}")
        print(f"  Temperature: {CLAUDE_PERSONALITY['temperature']}")
        print(f"  Search: {'Enabled' if CLAUDE_PERSONALITY['enable_search'] else 'Disabled'}")
        print(f"  Tools: {'Enabled' if CLAUDE_PERSONALITY['enable_tools'] else 'Disabled'}")
        print("=" * 60)
        print("\nUsers can switch to Claude with: /be Claude")
        print("Or mention: @Bot as Claude, help me with...")


if __name__ == "__main__":
    db_path = "bbs_app.sqlite3"
    if len(sys.argv) > 1:
        db_path = sys.argv[1]

    asyncio.run(setup_claude_personality(db_path))
