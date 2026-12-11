#!/usr/bin/env python3
"""
Set up the ChatMaster personality and configure default alias.

This script:
- Creates the "ChatMaster" personality (ID 2) with enhanced 90s prompt
- Configures "default" (ID 1) to be an alias that points to ChatMaster (ID 2)
- Stores the default_personality_id setting
"""
import asyncio
import os
import sys
from datetime import datetime

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import aiosqlite
from app.time_utils import utcnow, now_iso


async def setup_chatmaster(db_path: str = "bbs_app.sqlite3", guild_id: str = None):
    """Create ChatMaster personality and set up default alias."""
    now = now_iso()
    creator = "system"

    async with aiosqlite.connect(db_path) as db:
        print(f"Connected to {db_path}\n")

        # Create or update ChatMaster personality (ID 2)
        chatmaster_name = "ChatMaster"
        chatmaster_desc = "Enhanced 90s-themed Discord assistant - helpful, concise, with retro BBS vibes"
        chatmaster_prompt = (
            "You are ChatMaster, a helpful Discord assistant from the golden age of BBSs and the 90s internet. "
            "Be concise and friendly. When appropriate, reference retro computing culture, "
            "but stay practical and helpful. You're here to assist users with a touch of nostalgia."
        )

        # Check if ChatMaster exists
        cursor = await db.execute(
            "SELECT id FROM personality_profiles WHERE guild_id IS NULL AND name = ?",
            (chatmaster_name,),
        )
        row = await cursor.fetchone()

        if row:
            chatmaster_id = row[0]
            # Update existing
            await db.execute(
                """
                UPDATE personality_profiles
                SET description = ?, system_prompt = ?, updated_at = ?
                WHERE id = ?
                """,
                (chatmaster_desc, chatmaster_prompt, now, chatmaster_id),
            )
            print(f"✓ Updated ChatMaster personality (id={chatmaster_id})")
        else:
            # Insert with explicit ID 2
            await db.execute(
                """
                INSERT INTO personality_profiles
                (id, guild_id, name, description, system_prompt, created_by, created_at, updated_at)
                VALUES (2, NULL, ?, ?, ?, ?, ?, ?)
                """,
                (chatmaster_name, chatmaster_desc, chatmaster_prompt, creator, now, now),
            )
            chatmaster_id = 2
            print(f"+ Created ChatMaster personality (id={chatmaster_id})")

        # Link appropriate traits to ChatMaster
        trait_names = ["Helpful", "Concise", "Nostalgic"]

        for trait_name in trait_names:
            cursor = await db.execute(
                "SELECT id FROM personality_traits WHERE guild_id IS NULL AND name = ?",
                (trait_name,),
            )
            trait_row = await cursor.fetchone()
            if not trait_row:
                print(f"  ⚠ Warning: Trait '{trait_name}' not found")
                continue

            trait_id = trait_row[0]

            # Check if link exists
            cursor = await db.execute(
                "SELECT 1 FROM profile_trait_links WHERE profile_id = ? AND trait_id = ?",
                (chatmaster_id, trait_id),
            )
            if await cursor.fetchone():
                print(f"  ✓ Trait '{trait_name}' already linked")
            else:
                await db.execute(
                    "INSERT INTO profile_trait_links (profile_id, trait_id) VALUES (?, ?)",
                    (chatmaster_id, trait_id),
                )
                print(f"  + Linked trait '{trait_name}' to ChatMaster")

        # Set default_personality_id in settings table
        # Use guild_id if provided, otherwise NULL for global default
        cursor = await db.execute(
            "SELECT value FROM settings WHERE guild_id IS ? AND key = 'default_personality_id'",
            (guild_id,),
        )
        existing = await cursor.fetchone()

        if existing:
            await db.execute(
                "UPDATE settings SET value = ? WHERE guild_id IS ? AND key = 'default_personality_id'",
                (str(chatmaster_id), guild_id),
            )
            print(f"\n✓ Updated default_personality_id to {chatmaster_id}")
        else:
            await db.execute(
                "INSERT INTO settings (guild_id, key, value) VALUES (?, 'default_personality_id', ?)",
                (guild_id, str(chatmaster_id)),
            )
            print(f"\n+ Set default_personality_id to {chatmaster_id}")

        await db.commit()
        print("\n✅ Setup complete!")
        print(f"\nThe 'default' alias now points to ChatMaster (ID {chatmaster_id})")


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Setup ChatMaster personality and default alias")
    parser.add_argument(
        "--db",
        default="bbs_app.sqlite3",
        help="Path to SQLite database (default: bbs_app.sqlite3)",
    )
    parser.add_argument(
        "--guild-id",
        default=None,
        help="Guild ID for settings (default: NULL for global)",
    )
    args = parser.parse_args()

    asyncio.run(setup_chatmaster(args.db, args.guild_id))