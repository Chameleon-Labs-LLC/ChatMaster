#!/usr/bin/env python3
"""
Import personality profiles from JSON or YAML files.

Supports both single personality files and bulk import files.
"""
import asyncio
import argparse
import json
import sys
import os
from pathlib import Path
from typing import NamedTuple

# Add parent directory to path
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

try:
    import yaml
except ImportError:
    yaml = None
    print("⚠ PyYAML not installed. YAML import not available. Install with: pip install pyyaml")

YAML_AVAILABLE = yaml is not None

from app.storage import Storage


class PersonalityRecord(NamedTuple):
    """Row shape returned by Storage.get_personality / get_personality_by_name."""
    id: int
    name: str
    description: str | None
    system_prompt: str
    model_override: str | None
    temperature: float
    search_method: str
    enable_search: bool
    enable_tools: bool
    created_at: str
    updated_at: str


async def import_personalities(
    file_path: str,
    db_path: str = "bbs_app.sqlite3",
    guild_id: int | None = None,
    created_by: int = 0,
    skip_existing: bool = False,
    update_existing: bool = False
) -> None:
    """Import personalities from JSON or YAML file.

    Args:
        file_path: Path to JSON or YAML file
        db_path: Path to SQLite database
        guild_id: Optional guild ID for guild-specific personalities
        created_by: User ID who is importing (default: 0 = system)
        skip_existing: If True, skip personalities that already exist
        update_existing: If True, update existing personalities instead of skipping
    """
    storage = Storage(db_path)
    await storage.init()

    # Load file
    path = Path(file_path)
    if not path.exists():
        print(f"❌ File not found: {file_path}")
        return

    # Determine format from extension
    ext = path.suffix.lower()
    if ext in ['.yaml', '.yml']:
        if yaml is None:
            print("❌ YAML files require PyYAML. Install with: pip install pyyaml")
            return
        with open(path, 'r', encoding='utf-8') as f:
            data = yaml.safe_load(f)
    elif ext == '.json':
        with open(path, 'r', encoding='utf-8') as f:
            data = json.load(f)
    else:
        print(f"❌ Unsupported file format: {ext}. Use .json, .yaml, or .yml")
        return

    # Handle both single personality and bulk format
    if isinstance(data, dict):
        if 'personalities' in data:
            # Bulk format with metadata
            personalities = data['personalities']
            print(f"📦 Bulk import file: {data.get('name', 'Unknown')}")
            if 'description' in data:
                print(f"   {data['description']}")
        elif 'name' in data and 'system_prompt' in data:
            # Single personality
            personalities = [data]
        else:
            print("❌ Invalid format. File must contain either a single personality or a 'personalities' list.")
            return
    elif isinstance(data, list):
        # List of personalities
        personalities = data
    else:
        print("❌ Invalid format. Expected dict or list.")
        return

    # Import personalities
    imported = 0
    skipped = 0
    updated = 0
    errors = 0

    for i, personality in enumerate(personalities, 1):
        try:
            # Validate required fields
            name = personality.get('name')
            system_prompt = personality.get('system_prompt')

            if not name or not system_prompt:
                print(f"⚠ Skipping entry {i}: Missing required field 'name' or 'system_prompt'")
                errors += 1
                continue

            # Check if personality exists in the import's own scope: a --guild
            # import matches only that server's rows (a same-name global row
            # is left alone and a server copy is created); a global import
            # matches global rows (issue #130). owner_scope is the row's owner.
            found = await storage.find_personality_for_write(
                name, guild_id, include_global=guild_id is None
            )
            existing, owner_scope = found if found else (None, None)

            if existing:
                if skip_existing:
                    print(f"⏭ Skipped '{name}' (already exists)")
                    skipped += 1
                    continue
                elif update_existing:
                    # Update existing personality
                    profile_id = PersonalityRecord(*existing).id
                    applied = await storage.update_personality(
                        personality_id=profile_id,
                        guild_id=owner_scope,
                        name=personality.get('name'),
                        description=personality.get('description'),
                        system_prompt=personality.get('system_prompt'),
                        model_override=personality.get('model_override'),
                        temperature=personality.get('temperature'),
                        search_method=personality.get('search_method'),
                        enable_search=personality.get('enable_search'),
                        enable_tools=personality.get('enable_tools')
                    )
                    if not applied:
                        # Deleted (or moved) between the lookup and the write:
                        # a conflict for the operator, not a silent success.
                        print(f"❌ Not updated '{name}' (id={profile_id}): it was deleted or changed "
                              f"during the import. Check it, restore it if wanted, and re-run.")
                        errors += 1
                        continue
                    print(f"🔄 Updated '{name}' (id={profile_id})")
                    updated += 1
                    continue
                else:
                    print(f"⚠ Skipped '{name}' (already exists, use --update or --skip)")
                    skipped += 1
                    continue

            # Create new personality
            profile_id = await storage.create_personality(
                name=name,
                system_prompt=system_prompt,
                created_by=created_by,
                guild_id=guild_id,
                description=personality.get('description'),
                model_override=personality.get('model_override'),
                temperature=personality.get('temperature', 0.7),
                search_method=personality.get('search_method', 'none'),
                enable_search=bool(personality.get('enable_search', False)),
                enable_tools=bool(personality.get('enable_tools', True))
            )
            print(f"✅ Imported '{name}' (id={profile_id})")
            imported += 1

        except Exception as e:
            print(f"❌ Error importing personality {i}: {e}")
            errors += 1

    # Summary
    print(f"\n📊 Import Summary:")
    print(f"   ✅ Imported: {imported}")
    if updated > 0:
        print(f"   🔄 Updated:  {updated}")
    if skipped > 0:
        print(f"   ⏭ Skipped:  {skipped}")
    if errors > 0:
        print(f"   ❌ Errors:   {errors}")

    await storage.close_all_connections()


async def export_personalities(
    output_path: str,
    db_path: str = "bbs_app.sqlite3",
    guild_id: int | None = None,
    format: str = 'json',
    name: str | None = None,
    description: str | None = None
) -> None:
    """Export personalities to JSON or YAML file.

    Args:
        output_path: Output file path
        db_path: Path to SQLite database
        guild_id: Optional guild ID to filter by
        format: Output format ('json' or 'yaml')
        name: Optional name for the export collection
        description: Optional description for the export collection
    """
    storage = Storage(db_path)
    await storage.init()

    # Fetch personalities
    profiles = await storage.list_personalities(guild_id=guild_id, limit=1000, include_deleted=False)

    personalities = []
    for profile_id, pname, pdesc, updated_at in profiles:
        # Get full personality details
        full = await storage.get_personality(profile_id)
        if full:
            record = PersonalityRecord(*full)
            personalities.append({
                'name': record.name,
                'description': record.description,
                'system_prompt': record.system_prompt,
                'model_override': record.model_override,
                'temperature': record.temperature,
                'search_method': record.search_method,
                'enable_search': record.enable_search,
                'enable_tools': record.enable_tools
            })

    # Prepare output
    output = {
        'name': name or 'ChatMaster Personality Export',
        'description': description or f'Exported {len(personalities)} personalities',
        'version': '1.0',
        'personalities': personalities
    }

    # Write file
    path = Path(output_path)
    if format == 'yaml':
        if yaml is None:
            print("❌ YAML export requires PyYAML. Install with: pip install pyyaml")
            return
        with open(path, 'w', encoding='utf-8') as f:
            yaml.dump(output, f, default_flow_style=False, sort_keys=False, allow_unicode=True)
    else:  # json
        with open(path, 'w', encoding='utf-8') as f:
            json.dump(output, f, indent=2, ensure_ascii=False)

    print(f"✅ Exported {len(personalities)} personalities to {output_path}")
    await storage.close_all_connections()


def main():
    parser = argparse.ArgumentParser(
        description='Import/export personality profiles',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Import from JSON file
  python import_personalities.py import personalities.json

  # Import with guild ID
  python import_personalities.py import personalities.json --guild 123456789

  # Import and skip existing
  python import_personalities.py import personalities.json --skip

  # Import and update existing
  python import_personalities.py import personalities.json --update

  # Export to JSON
  python import_personalities.py export output.json

  # Export to YAML
  python import_personalities.py export output.yaml --format yaml

  # Export guild-specific
  python import_personalities.py export guild_personalities.json --guild 123456789
        """
    )

    parser.add_argument(
        'action',
        choices=['import', 'export'],
        help='Action to perform'
    )
    parser.add_argument(
        'file',
        help='File path to import from or export to'
    )
    parser.add_argument(
        '--db',
        default='bbs_app.sqlite3',
        help='Path to SQLite database (default: bbs_app.sqlite3)'
    )
    parser.add_argument(
        '--guild',
        type=int,
        help='Guild ID for guild-specific personalities'
    )
    parser.add_argument(
        '--created-by',
        type=int,
        default=0,
        help='User ID for created_by field (default: 0 = system)'
    )
    parser.add_argument(
        '--skip',
        action='store_true',
        help='Skip existing personalities during import'
    )
    parser.add_argument(
        '--update',
        action='store_true',
        help='Update existing personalities during import'
    )
    parser.add_argument(
        '--format',
        choices=['json', 'yaml'],
        default='json',
        help='Export format (default: json, inferred from extension)'
    )
    parser.add_argument(
        '--name',
        help='Name for export collection'
    )
    parser.add_argument(
        '--description',
        help='Description for export collection'
    )

    args = parser.parse_args()

    # Auto-detect format from file extension for export
    if args.action == 'export':
        ext = Path(args.file).suffix.lower()
        if ext in ['.yaml', '.yml']:
            args.format = 'yaml'

    if args.action == 'import':
        asyncio.run(import_personalities(
            file_path=args.file,
            db_path=args.db,
            guild_id=args.guild,
            created_by=args.created_by,
            skip_existing=args.skip,
            update_existing=args.update
        ))
    else:  # export
        asyncio.run(export_personalities(
            output_path=args.file,
            db_path=args.db,
            guild_id=args.guild,
            format=args.format,
            name=args.name,
            description=args.description
        ))


if __name__ == '__main__':
    main()
