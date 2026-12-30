"""Ops #183: /privacy delete clears the member's rows in the startup backup
tables, and the nightly compaction leaves no deleted text in the database
file."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.storage import (
    COMPACTION_VACUUMED_KEY,
    Storage,
    compaction_due,
    compaction_now,
    delete_member_backup_rows,
)

WORD = "zebraquuxlorem"


async def _add_message(st, user_id, content):
    async with st.get_connection() as db:
        await db.execute(
            "INSERT INTO llm_messages(scope_id, channel_id, user_id, role, content, created_at) "
            "VALUES ('1', '2', ?, 'user', ?, '2026-12-30T00:00:00')",
            (str(user_id), content),
        )
        await db.execute(
            "INSERT INTO llm_sessions(scope_id, channel_id, user_id, started_at) "
            "VALUES ('1', '2', ?, '2026-12-30T00:00:00')",
            (str(user_id),),
        )
        await db.commit()


@pytest.fixture
async def st(tmp_path):
    storage = Storage(str(tmp_path / "c.db"))
    await storage.init()
    try:
        yield storage
    finally:
        await storage.close_all_connections(checkpoint=False)


async def test_privacy_delete_clears_the_members_backup_rows(st):
    await _add_message(st, 200, "mine")
    await _add_message(st, 300, "theirs")
    async with st.get_connection() as db:
        await st._backup_tables(db, ["llm_messages", "llm_sessions"])
        await delete_member_backup_rows(db, 200)
        await db.commit()
        for table in ("llm_messages_backup", "llm_sessions_backup"):
            async with db.execute(f"SELECT user_id FROM {table}") as cur:
                assert [r[0] for r in await cur.fetchall()] == ["300"], table


async def test_backup_rows_delete_without_backup_tables(st):
    async with st.get_connection() as db:
        assert await delete_member_backup_rows(db, 200) == 0


async def test_connections_overwrite_deleted_content(st):
    async with st.get_connection() as db:
        async with db.execute("PRAGMA secure_delete") as cur:
            assert (await cur.fetchone())[0] == 1


async def test_compaction_leaves_no_deleted_words_in_the_file(st):
    # Older deletions left free pages before secure_delete was on: the
    # one-time VACUUM clears them, and optimize drops the index entries.
    await _add_message(st, 200, f"my secret word is {WORD}")
    async with st.get_connection() as db:
        await db.execute("PRAGMA secure_delete = OFF")
        await db.execute("DELETE FROM llm_messages WHERE user_id = '200'")
        await db.commit()
        await db.execute("PRAGMA secure_delete = ON")
        await db.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    def file_has_word():
        data = open(st.db_path, "rb").read()
        try:
            data += open(st.db_path + "-wal", "rb").read()
        except FileNotFoundError:
            pass
        return WORD.encode() in data

    assert file_has_word()
    result = await st.compact_deleted_text()
    assert "llm_messages_fts" in result["optimized"]
    assert result["vacuumed"] is True
    assert not file_has_word()
    assert await st.get_runtime_kv(COMPACTION_VACUUMED_KEY)

    # Later runs only merge the indexes; secure_delete covers new deletions.
    await _add_message(st, 200, f"again {WORD}")
    async with st.get_connection() as db:
        await db.execute("DELETE FROM llm_messages WHERE user_id = '200'")
        await db.commit()
    result = await st.compact_deleted_text()
    assert result["vacuumed"] is False
    assert not file_has_word()


async def test_vacuum_waits_for_disk_room(st, monkeypatch):
    monkeypatch.setattr(st, "_vacuum_room_problem", lambda: "10 MB free, 300 MB needed")
    result = await st.compact_deleted_text()
    assert result == {"optimized": result["optimized"], "vacuumed": False,
                      "vacuum_skipped": "10 MB free, 300 MB needed"}
    assert await st.get_runtime_kv(COMPACTION_VACUUMED_KEY) is None


def test_compaction_runs_once_after_each_local_midnight():
    tz = timezone(timedelta(hours=-6))
    now = datetime(2026, 12, 30, 9, 0, tzinfo=tz)
    assert compaction_due(None, now)
    assert compaction_due("not a time", now)
    # Ran before today's midnight: due (a missed night is caught up).
    assert compaction_due(datetime(2026, 12, 29, 23, 59, tzinfo=tz).isoformat(), now)
    assert compaction_due("2026-12-28T12:00:00+00:00", now)
    # Ran after midnight: not due until the next one.
    assert not compaction_due(datetime(2026, 12, 30, 0, 5, tzinfo=tz).isoformat(), now)
    # A naive stored time is read as UTC: 06:30 UTC is 00:30 here.
    assert not compaction_due("2026-12-30T06:30:00", now)


async def test_privacy_delete_command_path_clears_backups(tmp_path):
    from app.config import AppConfig
    from app.discord_client import BBSBot

    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(
        "discord:\n  token: x\n  guild_id: 1\n"
        "app:\n  theme: {font_mono: a, base_bg: b, base_fg: c, accent1: d, accent2: e}\n"
        "llm: {}\n",
        encoding="utf-8",
    )
    storage = Storage(str(tmp_path / "b.db"))
    await storage.init()
    try:
        await _add_message(storage, 200, "mine")
        await _add_message(storage, 300, "theirs")
        async with storage.get_connection() as db:
            await storage._backup_tables(db, ["llm_messages", "llm_sessions"])
            await db.commit()
        bot = BBSBot(AppConfig.load(str(cfg_file)), storage)
        await bot._delete_member_data(200)
        async with storage.get_connection() as db:
            async with db.execute("SELECT user_id FROM llm_messages_backup") as cur:
                assert [r[0] for r in await cur.fetchall()] == ["300"]
    finally:
        await storage.close_all_connections(checkpoint=False)


def test_compaction_time_zone_setting():
    from app.config import AppConfig  # noqa: F401  (config parsing below)
    assert compaction_now("America/Chicago").utcoffset() in (
        timedelta(hours=-6), timedelta(hours=-5))
    assert compaction_now("").tzinfo is not None
    assert compaction_now("Not/AZone").tzinfo is not None


def test_config_reads_compaction_timezone(tmp_path):
    from app.config import AppConfig
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(
        "discord:\n  token: x\n  guild_id: 1\n"
        "app:\n  theme: {font_mono: a, base_bg: b, base_fg: c, accent1: d, accent2: e}\n"
        "llm: {}\n"
        "compliance:\n  enabled: true\n  privacy:\n    compaction_timezone: America/Chicago\n",
        encoding="utf-8",
    )
    assert AppConfig.load(str(cfg_file)).compliance.privacy.compaction_timezone == "America/Chicago"
