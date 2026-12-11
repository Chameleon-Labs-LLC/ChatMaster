#!/usr/bin/env python3
"""
Import/export key templates for common access patterns.

Useful for setting up consistent key configurations across servers.
"""
import asyncio
import argparse
import json
import sys
import os
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

try:
    import yaml
except ImportError:
    yaml = None

YAML_AVAILABLE = yaml is not None

from app.storage import Storage
from app.time_utils import utcnow, now_iso


async def import_templates(
    file_path: str,
    db_path: str = "bbs_app.sqlite3",
    guild_id: int | None = None,
    user_id: int | None = None,
    created_by: int = 0
) -> None:
    """Import key templates and optionally grant to a user.

    Args:
        file_path: Path to JSON or YAML file
        db_path: Path to SQLite database
        guild_id: Guild ID for guild-specific keys
        user_id: If provided, grant all keys to this user
        created_by: User ID who is importing
    """
    storage = Storage(db_path)
    await storage.init()

    # Load file
    path = Path(file_path)
    if not path.exists():
        print(f"❌ File not found: {file_path}")
        return

    ext = path.suffix.lower()
    if ext in ['.yaml', '.yml']:
        if yaml is None:
            print("❌ YAML files require PyYAML")
            return
        with open(path, 'r', encoding='utf-8') as f:
            data = yaml.safe_load(f)
    elif ext == '.json':
        with open(path, 'r', encoding='utf-8') as f:
            data = json.load(f)
    else:
        print(f"❌ Unsupported file format: {ext}")
        return

    if isinstance(data, list):
        templates = data
        meta: dict = {}
    else:
        templates = data.get('templates', [])
        meta = data

    print(f"📋 Key Templates: {meta.get('name', 'Unknown')}")
    if 'description' in meta:
        print(f"   {meta['description']}")
    print()

    # Display templates
    for i, template in enumerate(templates, 1):
        key = template.get('key')
        desc = template.get('description', 'No description')
        uses = template.get('uses', 0)
        minutes = template.get('minutes', 0)
        is_global = template.get('global', False)

        scope = "Global" if is_global else f"Guild {guild_id}" if guild_id else "Local"
        usage = f"{uses} uses" if uses > 0 else "Unlimited uses"
        expiry = f", {minutes} minutes" if minutes > 0 else ", No expiry"

        print(f"  {i}. {key} [{scope}]")
        print(f"     {desc}")
        print(f"     {usage}{expiry}")

    if not user_id:
        print("\nℹ️  To grant these keys to a user, use --user <user_id>")
        await storage.close_all_connections()
        return

    print(f"\n🔑 Granting keys to user {user_id}...")
    granted = 0
    errors = 0

    for template in templates:
        key = None
        try:
            key = template.get('key')
            uses = template.get('uses', 0)
            minutes = template.get('minutes', 0)
            is_global = template.get('global', False)

            # Calculate expiry
            expires_at = None
            if minutes > 0:
                from datetime import timedelta
                expires_at = (utcnow() + timedelta(minutes=minutes)).isoformat()

            # Grant key
            target_guild = None if is_global else guild_id
            await storage.grant_key(user_id, key, uses, expires_at, target_guild)
            print(f"  ✅ Granted '{key}'")
            granted += 1

        except Exception as e:
            print(f"  ❌ Error granting '{key}': {e}")
            errors += 1

    print(f"\n📊 Summary: {granted} granted, {errors} errors")
    await storage.close_all_connections()


async def export_templates(
    output_path: str,
    db_path: str = "bbs_app.sqlite3",
    format: str = 'json',
    name: str | None = None,
    description: str | None = None
) -> None:
    """Export common key templates.

    Note: This exports key *definitions* only, not actual user keys.
    """
    # Predefined templates
    templates = [
        {
            'key': 'private_multi',
            'description': 'Allows creating multiple private channels',
            'uses': 0,
            'minutes': 0,
            'global': False
        },
        {
            'key': 'no_private',
            'description': 'Blocks private channel creation',
            'uses': 0,
            'minutes': 0,
            'global': False
        },
        {
            'key': 'invite_all',
            'description': 'Allows inviting to any channel',
            'uses': 0,
            'minutes': 0,
            'global': False
        },
        {
            'key': 'ansi',
            'description': 'Allows uploading ANSI art',
            'uses': 0,
            'minutes': 0,
            'global': False
        },
        {
            'key': 'premium_llm',
            'description': 'Access to premium multi-LLM channels',
            'uses': 0,
            'minutes': 0,
            'global': False
        },
        {
            'key': 'vip',
            'description': 'VIP access key (temporary)',
            'uses': 0,
            'minutes': 10080,  # 1 week
            'global': False
        }
    ]

    output = {
        'name': name or 'ChatMaster Key Templates',
        'description': description or 'Common key definitions for ChatMaster',
        'version': '1.0',
        'templates': templates
    }

    path = Path(output_path)
    if format == 'yaml':
        if yaml is None:
            print("❌ YAML export requires PyYAML")
            return
        with open(path, 'w', encoding='utf-8') as f:
            yaml.dump(output, f, default_flow_style=False, sort_keys=False)
    else:
        with open(path, 'w', encoding='utf-8') as f:
            json.dump(output, f, indent=2)

    print(f"✅ Exported {len(templates)} key templates to {output_path}")


def main():
    parser = argparse.ArgumentParser(
        description='Import/export key templates',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Export default key templates
  python import_key_templates.py export key_templates.json

  # Import and display templates
  python import_key_templates.py import key_templates.json

  # Import and grant to user
  python import_key_templates.py import key_templates.json --user 123456789 --guild 987654321
        """
    )

    parser.add_argument('action', choices=['import', 'export'])
    parser.add_argument('file', help='File path')
    parser.add_argument('--db', default='bbs_app.sqlite3')
    parser.add_argument('--format', choices=['json', 'yaml'], default='json')
    parser.add_argument('--user', type=int, help='User ID to grant keys to (import only)')
    parser.add_argument('--guild', type=int, help='Guild ID for guild-specific keys')
    parser.add_argument('--name', help='Name for export')
    parser.add_argument('--description', help='Description for export')

    args = parser.parse_args()

    # Auto-detect format
    ext = Path(args.file).suffix.lower()
    if ext in ['.yaml', '.yml']:
        args.format = 'yaml'

    if args.action == 'export':
        asyncio.run(export_templates(
            output_path=args.file,
            format=args.format,
            name=args.name,
            description=args.description
        ))
    else:
        asyncio.run(import_templates(
            file_path=args.file,
            db_path=args.db,
            guild_id=args.guild,
            user_id=args.user
        ))


if __name__ == '__main__':
    main()
