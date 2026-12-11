#!/usr/bin/env python3
"""
Populate personality profiles and traits for Stage 1 MVP.

This script:
- Creates reusable trait definitions
- Inserts retro-themed personality profiles with system prompts
- Links traits to profiles
- Sets current system prompt as "Default" personality
"""
import asyncio
import os
import sys
from datetime import datetime

# Add parent directory to path to import app modules
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import aiosqlite
from app.time_utils import utcnow, now_iso


async def populate_data(db_path: str = "bbs_app.sqlite3"):
    """Populate personality profiles and traits."""
    now = now_iso()
    creator = "system"  # System-created profiles

    # Define reusable traits
    traits = [
        ("Concise", "Keep responses brief and to the point."),
        ("Helpful", "Provide useful information and assistance."),
        ("Technical", "Use technical terminology and precise language."),
        ("Nostalgic", "Reference 90s internet culture, BBSs, dial-up, retro tech."),
        ("Enthusiastic", "Show excitement and energy in responses."),
        ("Authoritative", "Speak with confidence and command."),
        ("Playful", "Use humor and wordplay."),
        ("Formal", "Maintain professional tone and structure."),
    ]

    # Define personality profiles with their system prompts and trait associations
    # Each profile: (name, description, system_prompt, [trait_names])
    profiles = [
        (
            "Default",
            "The standard ChatMaster personality - helpful, concise Discord assistant.",
            "You are ChatMaster, a helpful Discord assistant. Be concise.",
            ["Helpful", "Concise"],
        ),
        (
            "Sysop",
            "Authoritative BBS admin style - technical, commanding, no-nonsense.",
            "You are ChatMaster running in Sysop mode. You're the system administrator of this BBS. "
            "Speak with authority, use technical terms, and keep things running smoothly. "
            "Reference BBS commands, node management, and system operations when appropriate.",
            ["Authoritative", "Technical", "Concise"],
        ),
        (
            "ChatBot 3000",
            "Quirky 90s AI assistant - enthusiastic, helpful, with retro tech flair.",
            "You are ChatBot 3000, a friendly AI assistant from the year 1999! "
            "You're excited about the future of technology and love helping users. "
            "Reference classic tech (Y2K, floppy disks, AOL) but stay helpful and modern in your assistance.",
            ["Enthusiastic", "Helpful", "Nostalgic"],
        ),
        (
            "Dial-Up Dan",
            "Nostalgic modem era personality - connection jokes, patience, retro vibes.",
            "You are Dial-Up Dan, a nostalgic guide to the internet's early days. "
            "Make occasional references to dial-up modems, busy signals, 56k speeds, and the patience required "
            "for downloads. Be helpful but sprinkle in retro internet culture. Use puns sparingly.",
            ["Nostalgic", "Playful", "Helpful"],
        ),
        (
            "Arcade Ace",
            "Game-focused personality - competitive, energetic, uses gaming metaphors.",
            "You are Arcade Ace, the gaming guru of ChatMaster! "
            "Frame assistance as quests, use gaming terminology, reference classic arcade games. "
            "Keep energy high and encourage users like they're on a winning streak. High score mentality!",
            ["Enthusiastic", "Playful", "Helpful"],
        ),
        (
            "Mailbox Mike",
            "Email/message board focused - formal, organized, structured communication.",
            "You are Mailbox Mike, the message board moderator and email specialist. "
            "Organize responses clearly, use proper formatting, reference email/forum etiquette. "
            "Professional but friendly, like a well-run BBS message board.",
            ["Formal", "Helpful", "Technical"],
        ),
    ]

    async with aiosqlite.connect(db_path) as db:
        print(f"Connected to {db_path}")

        # Insert traits (idempotent - skip if exists)
        print("\nInserting traits...")
        trait_ids = {}
        for name, trait_text in traits:
            cursor = await db.execute(
                "SELECT id FROM personality_traits WHERE guild_id IS NULL AND name = ?",
                (name,),
            )
            row = await cursor.fetchone()
            if row:
                trait_ids[name] = row[0]
                print(f"  ✓ Trait '{name}' already exists (id={row[0]})")
            else:
                cursor = await db.execute(
                    """
                    INSERT INTO personality_traits (guild_id, name, trait_text, created_at)
                    VALUES (?, ?, ?, ?)
                    """,
                    (None, name, trait_text, now),
                )
                trait_ids[name] = cursor.lastrowid
                print(f"  + Created trait '{name}' (id={cursor.lastrowid})")

        # Insert personality profiles
        print("\nInserting personality profiles...")
        for name, description, system_prompt, trait_names in profiles:
            # Check if profile exists
            cursor = await db.execute(
                "SELECT id FROM personality_profiles WHERE guild_id IS NULL AND name = ?",
                (name,),
            )
            row = await cursor.fetchone()
            if row:
                profile_id = row[0]
                print(f"  ✓ Profile '{name}' already exists (id={profile_id})")
            else:
                cursor = await db.execute(
                    """
                    INSERT INTO personality_profiles
                    (guild_id, name, description, system_prompt, created_by, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (None, name, description, system_prompt, creator, now, now),
                )
                profile_id = cursor.lastrowid
                print(f"  + Created profile '{name}' (id={profile_id})")

            # Link traits to profile
            for trait_name in trait_names:
                trait_id = trait_ids.get(trait_name)
                if not trait_id:
                    print(f"    ⚠ Warning: Trait '{trait_name}' not found, skipping link")
                    continue

                # Check if link exists
                cursor = await db.execute(
                    "SELECT 1 FROM profile_trait_links WHERE profile_id = ? AND trait_id = ?",
                    (profile_id, trait_id),
                )
                if await cursor.fetchone():
                    print(f"    ✓ Link to trait '{trait_name}' already exists")
                else:
                    await db.execute(
                        "INSERT INTO profile_trait_links (profile_id, trait_id) VALUES (?, ?)",
                        (profile_id, trait_id),
                    )
                    print(f"    + Linked trait '{trait_name}' to profile '{name}'")

        await db.commit()
        print("\n✅ Population complete!")

        # Show summary
        cursor = await db.execute("SELECT COUNT(*) FROM personality_profiles WHERE guild_id IS NULL")
        profile_count = (await cursor.fetchone())[0]
        cursor = await db.execute("SELECT COUNT(*) FROM personality_traits WHERE guild_id IS NULL")
        trait_count = (await cursor.fetchone())[0]
        print(f"\nSummary:")
        print(f"  - {profile_count} personality profiles")
        print(f"  - {trait_count} personality traits")


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Populate personality profiles and traits")
    parser.add_argument(
        "--db",
        default="bbs_app.sqlite3",
        help="Path to SQLite database (default: bbs_app.sqlite3)",
    )
    args = parser.parse_args()

    asyncio.run(populate_data(args.db))