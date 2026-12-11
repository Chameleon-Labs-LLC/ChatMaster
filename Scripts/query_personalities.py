#!/usr/bin/env python3
"""Query personality profiles and traits from the database and output to markdown."""
import asyncio
import sys
import os

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import aiosqlite


async def generate_markdown(db_path: str = "bbs_app.sqlite3", output_file: str = "personalities.md"):
    """Generate markdown documentation for personality profiles and traits."""
    lines = []

    async with aiosqlite.connect(db_path) as db:
        lines.append("# ChatMaster Personality Profiles\n")
        lines.append(
            "A snapshot of the personality profiles in one ChatMaster database, exported by "
            "`Scripts/query_personalities.py`. It is an example, not a list every server has: "
            "admins create, edit and delete personalities, and the numbers here are database IDs, "
            "not `/be` numbers. Run `/be` to see the personalities your server actually has.\n"
        )

        # Get profiles with their linked traits
        async with db.execute('''
            SELECT pp.id, pp.name, pp.description, pp.system_prompt
            FROM personality_profiles pp
            ORDER BY pp.id
        ''') as cursor:
            profiles = await cursor.fetchall()

        # Get traits for each profile
        profile_traits = {}
        async with db.execute('''
            SELECT ptl.profile_id, pt.name
            FROM profile_trait_links ptl
            JOIN personality_traits pt ON ptl.trait_id = pt.id
            ORDER BY ptl.profile_id, pt.name
        ''') as cursor:
            async for row in cursor:
                profile_id = row[0]
                trait_name = row[1]
                if profile_id not in profile_traits:
                    profile_traits[profile_id] = []
                profile_traits[profile_id].append(trait_name)

        # Output profiles
        lines.append("## Available Personalities\n")
        for profile in profiles:
            profile_id, name, description, system_prompt = profile
            lines.append(f"### `{profile_id})` {name}\n")
            lines.append(f"**ID:** {profile_id}\n")
            lines.append(f"**Description:** {description}\n")

            # Add traits if available
            if profile_id in profile_traits:
                traits_str = ", ".join(profile_traits[profile_id])
                lines.append(f"**Traits:** {traits_str}\n")

            lines.append(f"**System Prompt:**\n```\n{system_prompt}\n```\n")

        # Output trait definitions
        lines.append("---\n")
        lines.append("## Personality Traits\n")
        lines.append("Reusable traits that can be combined across different personalities.\n")

        async with db.execute('SELECT name, trait_text FROM personality_traits ORDER BY name') as cursor:
            async for row in cursor:
                trait_name, trait_text = row
                lines.append(f"- **{trait_name}**: {trait_text}\n")

        # Footer
        lines.append("\n---\n")
        lines.append("*Use `/be <personality>` to switch personalities*\n")

    # Write to file
    content = "\n".join(lines)
    with open(output_file, 'w', encoding='utf-8') as f:
        f.write(content)

    print(f"✅ Generated {output_file}")
    return content


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Generate personality profiles markdown")
    parser.add_argument(
        "--db",
        default="bbs_app.sqlite3",
        help="Path to SQLite database (default: bbs_app.sqlite3)",
    )
    parser.add_argument(
        "--output",
        default="personalities.md",
        help="Output markdown file (default: personalities.md)",
    )
    args = parser.parse_args()

    asyncio.run(generate_markdown(args.db, args.output))