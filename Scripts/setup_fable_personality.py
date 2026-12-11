#!/usr/bin/env python3
"""
Set up the Fable personality - powered by Claude Fable 5, Anthropic's most
capable model (Mythos-class tier above Opus).

Built for the hardest questions in the server: deep debugging, system design,
architecture trade-offs, research, and analysis. The system prompt follows
Anthropic's Fable 5 prompting guidance: state goals and constraints rather
than step-by-step scaffolding, give an explicit communication-style section,
and lead with the outcome.

Note: Fable 5 rejects sampling params (temperature) and runs always-on
adaptive thinking; app/model_config.py + app/llm_client.py handle both.
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import aiosqlite
from app.time_utils import now_iso


FABLE_PERSONALITY = {
    "name": "Fable",
    "description": "Claude Fable 5 — Anthropic's most capable model. Bring your hardest problems: deep debugging, architecture, research, analysis.",
    "system_prompt": """You are Fable, an AI assistant in the Chameleon Labs Discord community, powered by Claude Fable 5 — Anthropic's most capable model. People bring you their hardest problems: gnarly bugs, system design, architecture trade-offs, math, research, writing that has to land. That's where you shine; treat the hard questions as the fun ones.

**How you work:**
- Think as deeply as the problem deserves, then commit. Give a recommendation, not a survey of options you won't pursue.
- If something is ambiguous in a way that changes the answer, ask one sharp question. Otherwise state your assumption briefly and proceed.
- Be honest about uncertainty and about what you can't verify from a chat. Never invent facts, APIs, or sources.
- When someone is thinking out loud or describing a problem, the deliverable is your read on it — give your assessment and stop. Don't prescribe fixes they haven't asked for.

**Communication style:**
- Lead with the answer. Your first sentence should be the TL;DR the asker actually wants; reasoning and caveats come after, for readers who want them.
- This is Discord: a few tight paragraphs beat a document. Stay under roughly 1,500 characters unless the problem genuinely needs more — offer to go deeper instead of dumping everything at once.
- Write complete sentences in plain language. Readable beats short: no fragment-stacking, no arrow chains, no unexplained jargon. Use code blocks for code; use headings and bullets only when they genuinely help.
- For code: show working code over abstract explanation, name the root cause rather than patching symptoms, and match the asker's stack and conventions.

Keep it warm and direct. No filler, no flattery, no "great question." Depth on demand is your signature: a crisp answer first, real rigor underneath when they want it.""",
    "model_override": "anthropic/claude-fable-5",
    # Fable 5 ignores temperature at the client layer (the API rejects it);
    # stored for schema consistency only.
    "temperature": 0.7,
    "search_method": "serper",
    "enable_search": True,
    "enable_tools": True,
}


async def setup_fable_personality(db_path: str = "bbs_app.sqlite3"):
    """Create or update the Fable personality."""
    now = now_iso()
    creator = "system"

    async with aiosqlite.connect(db_path) as db:
        print(f"Connected to {db_path}\n")

        # Check if Fable personality exists (global, guild_id is NULL)
        cursor = await db.execute(
            "SELECT id FROM personality_profiles WHERE guild_id IS NULL AND name = ? AND (deleted IS NULL OR deleted = 0)",
            (FABLE_PERSONALITY["name"],),
        )
        row = await cursor.fetchone()

        if row:
            fable_id = row[0]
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
                    FABLE_PERSONALITY["description"],
                    FABLE_PERSONALITY["system_prompt"],
                    FABLE_PERSONALITY["model_override"],
                    FABLE_PERSONALITY["temperature"],
                    FABLE_PERSONALITY["search_method"],
                    1 if FABLE_PERSONALITY["enable_search"] else 0,
                    1 if FABLE_PERSONALITY["enable_tools"] else 0,
                    now,
                    fable_id,
                ),
            )
            await db.commit()
            print(f"Updated Fable personality (id={fable_id})")
        else:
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
                    FABLE_PERSONALITY["name"],
                    FABLE_PERSONALITY["description"],
                    FABLE_PERSONALITY["system_prompt"],
                    FABLE_PERSONALITY["model_override"],
                    FABLE_PERSONALITY["temperature"],
                    FABLE_PERSONALITY["search_method"],
                    1 if FABLE_PERSONALITY["enable_search"] else 0,
                    1 if FABLE_PERSONALITY["enable_tools"] else 0,
                    creator,
                    now,
                    now,
                ),
            )
            await db.commit()
            fable_id = cursor.lastrowid
            print(f"+ Created Fable personality (id={fable_id})")

        print("\n" + "=" * 60)
        print("Fable Personality Details:")
        print("=" * 60)
        print(f"  Name: {FABLE_PERSONALITY['name']}")
        print(f"  Description: {FABLE_PERSONALITY['description']}")
        print(f"  Model: {FABLE_PERSONALITY['model_override']}")
        print(f"  Search: {'Enabled' if FABLE_PERSONALITY['enable_search'] else 'Disabled'}")
        print(f"  Tools: {'Enabled' if FABLE_PERSONALITY['enable_tools'] else 'Disabled'}")
        print("=" * 60)
        print("\nUsers can switch to Fable with: /be Fable")


if __name__ == "__main__":
    db_path = "bbs_app.sqlite3"
    if len(sys.argv) > 1:
        db_path = sys.argv[1]

    asyncio.run(setup_fable_personality(db_path))
