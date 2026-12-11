#!/usr/bin/env python3
"""
Import/export multi-LLM channel configurations.

Allows sharing channel setups across servers or backing up configurations.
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
    YAML_AVAILABLE = True
except ImportError:
    YAML_AVAILABLE = False

from app.storage import Storage


async def import_configs(
    file_path: str,
    db_path: str = "bbs_app.sqlite3",
    channel_mapping: dict[str, int] | None = None,
    created_by: int = 0,
    skip_existing: bool = False
) -> None:
    """Import multi-LLM configurations from file.

    Args:
        file_path: Path to JSON or YAML file
        db_path: Path to SQLite database
        channel_mapping: Optional dict mapping channel names to IDs
        created_by: User ID who is importing
        skip_existing: If True, skip channels that already have configs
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
        if not YAML_AVAILABLE:
            print("❌ YAML files require PyYAML. Install with: pip install pyyaml")
            return
        with open(path, 'r', encoding='utf-8') as f:
            data = yaml.safe_load(f)
    elif ext == '.json':
        with open(path, 'r', encoding='utf-8') as f:
            data = json.load(f)
    else:
        print(f"❌ Unsupported file format: {ext}")
        return

    # Get configurations
    configs = data if isinstance(data, list) else data.get('configurations', [])

    imported = 0
    skipped = 0
    errors = 0

    for config in configs:
        try:
            channel_name = config.get('channel_name')
            channel_id = config.get('channel_id')

            # Resolve channel ID from mapping if provided
            if channel_mapping and channel_name and channel_name in channel_mapping:
                channel_id = channel_mapping[channel_name]

            if not channel_id:
                print(f"⚠ Skipping '{channel_name or 'unknown'}': No channel ID")
                errors += 1
                continue

            channel_id = int(channel_id)
            models = config.get('models', [])

            if not models:
                print(f"⚠ Skipping channel {channel_id}: No models configured")
                errors += 1
                continue

            # Check if already configured
            existing = await storage.get_multi_llm_config(channel_id)
            if existing and skip_existing:
                print(f"⏭ Skipped channel {channel_id} (already configured)")
                skipped += 1
                continue

            # Import configuration
            await storage.set_multi_llm_config(channel_id, models, created_by)
            print(f"✅ Imported config for channel {channel_id}: {len(models)} models")
            imported += 1

        except Exception as e:
            print(f"❌ Error importing config: {e}")
            errors += 1

    print(f"\n📊 Import Summary:")
    print(f"   ✅ Imported: {imported}")
    if skipped > 0:
        print(f"   ⏭ Skipped:  {skipped}")
    if errors > 0:
        print(f"   ❌ Errors:   {errors}")

    await storage.close_all_connections()


async def export_configs(
    output_path: str,
    db_path: str = "bbs_app.sqlite3",
    format: str = 'json',
    include_channel_names: bool = False
) -> None:
    """Export multi-LLM configurations to file.

    Args:
        output_path: Output file path
        db_path: Path to SQLite database
        format: Output format ('json' or 'yaml')
        include_channel_names: If True, include placeholder channel names
    """
    storage = Storage(db_path)
    await storage.init()

    # Fetch all multi-LLM configurations
    channels = await storage.list_multi_llm_channels()

    configurations = []
    for channel_id, models in channels:
        config = {
            'channel_id': channel_id,
            'models': models
        }
        if include_channel_names:
            config['channel_name'] = f"channel_{channel_id}"  # Placeholder
        configurations.append(config)

    # Prepare output
    output = {
        'name': 'Multi-LLM Channel Configurations',
        'description': f'Exported {len(configurations)} multi-LLM channel configs',
        'version': '1.0',
        'configurations': configurations
    }

    # Write file
    path = Path(output_path)
    if format == 'yaml':
        if not YAML_AVAILABLE:
            print("❌ YAML export requires PyYAML")
            return
        with open(path, 'w', encoding='utf-8') as f:
            yaml.dump(output, f, default_flow_style=False, sort_keys=False)
    else:
        with open(path, 'w', encoding='utf-8') as f:
            json.dump(output, f, indent=2)

    print(f"✅ Exported {len(configurations)} configurations to {output_path}")
    await storage.close_all_connections()


def main():
    parser = argparse.ArgumentParser(
        description='Import/export multi-LLM channel configurations',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Export configurations
  python import_multi_llm_configs.py export configs.json

  # Import configurations
  python import_multi_llm_configs.py import configs.json

  # Import with channel mapping (JSON format: {"channel_name": channel_id})
  python import_multi_llm_configs.py import configs.json --mapping mapping.json
        """
    )

    parser.add_argument('action', choices=['import', 'export'])
    parser.add_argument('file', help='File path')
    parser.add_argument('--db', default='bbs_app.sqlite3')
    parser.add_argument('--format', choices=['json', 'yaml'], default='json')
    parser.add_argument('--mapping', help='JSON file with channel name to ID mapping')
    parser.add_argument('--created-by', type=int, default=0)
    parser.add_argument('--skip', action='store_true', help='Skip existing configurations')
    parser.add_argument('--include-names', action='store_true', help='Include channel name placeholders in export')

    args = parser.parse_args()

    # Auto-detect format from extension
    ext = Path(args.file).suffix.lower()
    if ext in ['.yaml', '.yml']:
        args.format = 'yaml'

    if args.action == 'export':
        asyncio.run(export_configs(
            output_path=args.file,
            db_path=args.db,
            format=args.format,
            include_channel_names=args.include_names
        ))
    else:
        # Load channel mapping if provided
        channel_mapping = None
        if args.mapping:
            with open(args.mapping, 'r') as f:
                channel_mapping = json.load(f)

        asyncio.run(import_configs(
            file_path=args.file,
            db_path=args.db,
            channel_mapping=channel_mapping,
            created_by=args.created_by,
            skip_existing=args.skip
        ))


if __name__ == '__main__':
    main()
