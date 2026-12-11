#!/usr/bin/env python3
"""Rebuild bloated SQLite DB by copying clean data to a new file.

Drops orphan tables (message_topics, *_backup) and compacts the DB.

Usage: python3 Scripts/rebuild_db.py <source_db> [output_db]
"""

import sqlite3
import sys
import os

def qident(name: str) -> str:
    """SQLite identifier quoting: wrap in double quotes, double any inside.
    Table and column names come from the source file's sqlite_master, which
    the operator does not control if the file came from elsewhere."""
    return '"' + str(name).replace('"', '""') + '"'


SKIP_TABLES = {
    "message_topics",
    "llm_messages_backup",
    "llm_sessions_backup",
    "user_keys_backup",
    "private_channels_backup",
}

def main():
    if len(sys.argv) < 2:
        print(f"Usage: {sys.argv[0]} <source_db> [output_db]")
        sys.exit(1)

    source = sys.argv[1]
    output = sys.argv[2] if len(sys.argv) > 2 else "bbs_app_clean.sqlite3"

    if not os.path.exists(source):
        print(f"ERROR: Source DB not found: {source}")
        sys.exit(1)

    if os.path.exists(output):
        print(f"ERROR: Output file already exists: {output}")
        sys.exit(1)

    source_size = os.path.getsize(source) / (1024 * 1024)
    print(f"Source: {source} ({source_size:.1f} MB)")
    print(f"Output: {output}")
    print()

    src = sqlite3.connect(source)
    src.execute("PRAGMA busy_timeout = 30000")

    # Get all tables
    tables = [row[0] for row in src.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
    ).fetchall()]

    export_tables = []
    for t in tables:
        if t in SKIP_TABLES:
            count = src.execute(f'SELECT COUNT(*) FROM {qident(t)}').fetchone()[0]
            print(f"  SKIPPING: {t} ({count:,} rows)")
        else:
            export_tables.append(t)

    print(f"\nExporting {len(export_tables)} tables to {output}...")

    # Create new DB and attach source
    dst = sqlite3.connect(output)
    dst.execute("PRAGMA journal_mode = WAL")
    dst.execute("PRAGMA busy_timeout = 30000")

    # FTS internal tables are auto-created by the virtual table, skip them
    fts_internal_suffixes = ("_config", "_data", "_docsize", "_idx", "_content")
    fts_internal_tables = set()
    for t in export_tables:
        if any(t.endswith(s) for s in fts_internal_suffixes):
            fts_internal_tables.add(t)

    # Get and execute schema for each table (skip FTS internals)
    for t in export_tables:
        if t in fts_internal_tables:
            continue
        schema = src.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (t,)
        ).fetchone()
        if schema and schema[0]:
            try:
                dst.execute(schema[0])
            except sqlite3.OperationalError as e:
                print(f"  Schema warning for {t}: {e}")

    # Copy data table by table (skip FTS internals — they auto-populate)
    for i, t in enumerate(export_tables, 1):
        if t in fts_internal_tables:
            continue
        count = src.execute(f'SELECT COUNT(*) FROM {qident(t)}').fetchone()[0]
        if count == 0:
            continue
        print(f"  [{i}/{len(export_tables)}] {t}: {count:,} rows...", end=" ", flush=True)

        # Get column names
        cols = [row[1] for row in src.execute(f'PRAGMA table_info({qident(t)})').fetchall()]
        placeholders = ", ".join(["?"] * len(cols))
        col_names = ", ".join(qident(c) for c in cols)

        # Batch insert
        batch_size = 5000
        offset = 0
        while True:
            rows = src.execute(
                f'SELECT {col_names} FROM {qident(t)} LIMIT {int(batch_size)} OFFSET {int(offset)}'
            ).fetchall()
            if not rows:
                break
            dst.executemany(f'INSERT INTO {qident(t)} ({col_names}) VALUES ({placeholders})', rows)
            offset += len(rows)
        dst.commit()
        print("done")

    # Copy indexes, triggers, views
    print("\nCopying indexes and triggers...")
    for row in src.execute(
        "SELECT sql FROM sqlite_master WHERE type IN ('index', 'trigger', 'view') "
        "AND sql IS NOT NULL AND name NOT LIKE 'sqlite_%'"
    ).fetchall():
        if row[0]:
            # Skip indexes for skipped tables
            skip = False
            for st in SKIP_TABLES:
                if st in row[0]:
                    skip = True
                    break
            if not skip:
                try:
                    dst.execute(row[0])
                except sqlite3.OperationalError as e:
                    print(f"  Warning: {e}")

    dst.commit()

    # Final integrity check
    print("\nRunning integrity check...")
    result = dst.execute("PRAGMA integrity_check").fetchone()
    print(f"  Integrity: {result[0]}")

    src.close()
    dst.close()

    output_size = os.path.getsize(output) / (1024 * 1024)
    print(f"\nResults:")
    print(f"  Source: {source_size:.1f} MB")
    print(f"  Output: {output_size:.1f} MB")
    print(f"  Reduction: {(1 - output_size / source_size) * 100:.1f}%")
    print()
    print("Next steps:")
    print("  1. Verify the clean DB: python3 -c \"import sqlite3; db=sqlite3.connect('" + output + "'); print([r for r in db.execute('SELECT name FROM sqlite_master WHERE type=\\'table\\'')])\"")
    print("  2. Stop the bot on the server: ssh <your-host> 'sudo systemctl stop chatmaster'")
    print("  3. Back up the old DB there: ssh <your-host> 'mv bbs_app.sqlite3 bbs_app.sqlite3.bloated'")
    print(f"  4. Upload: scp {output} <your-host>:<bot-dir>/bbs_app.sqlite3")
    print("  5. Restart: ssh <your-host> 'sudo systemctl start chatmaster'")


if __name__ == "__main__":
    main()
