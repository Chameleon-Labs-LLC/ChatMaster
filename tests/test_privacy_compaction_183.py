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
                      "vacuum_skipped": "10 MB free, 300 MB needed", "checkpoint_busy": False}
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


def _zone(name):
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(name)
    except Exception:
        pytest.skip("no IANA time zone data here (Windows needs the tzdata package)")


def test_compaction_time_zone_setting():
    chicago = _zone("America/Chicago")
    assert compaction_now("America/Chicago").tzinfo == chicago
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


async def _pending(st):
    from app.storage import COMPACTION_PENDING_KEY
    return await st.get_runtime_kv(COMPACTION_PENDING_KEY) is not None


async def test_deleting_or_rewriting_indexed_text_marks_compaction_pending(st):
    from app.storage import COMPACTION_PENDING_KEY
    await _add_message(st, 200, "hello")
    assert not await _pending(st)  # an insert leaves nothing behind
    cases = [
        "UPDATE llm_messages SET created_at = 'x'",  # no text changed
        "UPDATE llm_messages SET content = 'changed'",
        "DELETE FROM llm_messages",
    ]
    expected = [False, True, True]
    for sql, want in zip(cases, expected):
        async with st.get_connection() as db:
            await db.execute("DELETE FROM runtime_kv WHERE key = ?", (COMPACTION_PENDING_KEY,))
            await db.execute(sql)
            await db.commit()
        assert await _pending(st) is want, sql


async def test_memories_and_message_index_deletes_mark_pending(st):
    from app.storage import COMPACTION_PENDING_KEY
    async with st.get_connection() as db:
        for table in ("memories", "message_index"):
            async with db.execute(f"PRAGMA table_info({table})") as cur:
                cols = [(r[1], r[2], r[3], r[4]) for r in await cur.fetchall()]
            names = [c[0] for c in cols if c[0] != "id" and c[2] and c[3] is None]
            values = ["1" for _ in names]
            if "content" not in names:
                names.append("content")
                values.append("text")
            await db.execute(
                f"INSERT INTO {table}({', '.join(names)}) VALUES ({', '.join('?' for _ in names)})",
                values,
            )
            await db.execute("DELETE FROM runtime_kv WHERE key = ?", (COMPACTION_PENDING_KEY,))
            await db.execute(f"DELETE FROM {table}")
            await db.commit()
            async with db.execute("SELECT 1 FROM runtime_kv WHERE key = ?",
                                  (COMPACTION_PENDING_KEY,)) as cur:
                assert await cur.fetchone() is not None, table


async def test_compaction_needed_and_cleared(st):
    # A new database still owes the one-time VACUUM.
    assert await st.compaction_needed()
    await st.compact_deleted_text()
    assert not await st.compaction_needed()
    await _add_message(st, 200, "x")
    async with st.get_connection() as db:
        await db.execute("DELETE FROM llm_messages")
        await db.commit()
    assert await st.compaction_needed()
    await st.compact_deleted_text()
    assert not await st.compaction_needed()


async def test_nightly_run_skips_a_night_with_nothing_deleted(tmp_path, monkeypatch):
    from app.config import AppConfig
    from app.discord_client import BBSBot
    from app.storage import COMPACTION_LAST_RUN_KEY

    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(
        "discord:\n  token: x\n  guild_id: 1\n"
        "app:\n  theme: {font_mono: a, base_bg: b, base_fg: c, accent1: d, accent2: e}\n"
        "llm: {}\n",
        encoding="utf-8",
    )
    storage = Storage(str(tmp_path / "n.db"))
    await storage.init()
    try:
        await storage.compact_deleted_text()  # the one-time VACUUM is done
        await storage.set_runtime_kv(COMPACTION_LAST_RUN_KEY, "2020-01-01T00:00:00+00:00")
        bot = BBSBot(AppConfig.load(str(cfg_file)), storage)
        ran = []

        async def fake_compact():
            ran.append(1)
            return {"optimized": [], "vacuumed": False, "vacuum_skipped": None}

        monkeypatch.setattr(storage, "compact_deleted_text", fake_compact)
        await bot._privacy_compaction.coro(bot)
        assert ran == []
        assert await storage.get_runtime_kv(COMPACTION_LAST_RUN_KEY) != "2020-01-01T00:00:00+00:00"

        # A deletion marks the next night; it runs once that night is due.
        await _add_message(storage, 200, "x")
        async with storage.get_connection() as db:
            await db.execute("DELETE FROM llm_messages")
            await db.commit()
        await bot._privacy_compaction.coro(bot)
        assert ran == []  # already ran tonight
        await storage.set_runtime_kv(COMPACTION_LAST_RUN_KEY, "2020-01-01T00:00:00+00:00")
        await bot._privacy_compaction.coro(bot)
        assert ran == [1]
    finally:
        await storage.close_all_connections(checkpoint=False)


def test_compaction_due_on_dst_days():
    chicago = _zone("America/Chicago")
    # Spring forward (2:00 skipped) and fall back (1:00-2:00 twice): one run
    # per calendar day either way.
    for day in (datetime(2026, 3, 8), datetime(2026, 11, 1)):
        ran = day.replace(hour=0, minute=10, tzinfo=chicago)
        for hour in (1, 2, 3, 12, 23):
            later = day.replace(hour=hour, minute=30, tzinfo=chicago)
            assert not compaction_due(ran.isoformat(), later)
        next_day = (day + timedelta(days=1)).replace(hour=0, minute=5, tzinfo=chicago)
        assert compaction_due(ran.isoformat(), next_day)
    # A run in the repeated hour, stored in UTC, still counts for that day.
    repeated = datetime(2026, 11, 1, 7, 30, tzinfo=timezone.utc)  # 01:30 CST
    assert not compaction_due(repeated.isoformat(),
                              datetime(2026, 11, 1, 23, 0, tzinfo=chicago))


async def _pending_value(st):
    async with st.get_connection() as db:
        async with db.execute(
            "SELECT value FROM runtime_kv WHERE key = 'privacy_compaction:pending'"
        ) as cur:
            row = await cur.fetchone()
    return row[0] if row else None


async def test_failed_compaction_keeps_the_pending_flag(st, monkeypatch):
    await st.compact_deleted_text()  # the one-time VACUUM
    await _add_message(st, 300, "secret words")
    async with st.get_connection() as db:
        await db.execute("DELETE FROM llm_messages")
        await db.commit()
    assert await _pending_value(st) == "1"

    def boom():
        raise RuntimeError("disk gone")
    real = st.get_connection

    class Failing:
        def __init__(self):
            self.cm = real()

        async def __aenter__(self):
            db = await self.cm.__aenter__()
            orig = db.execute

            def execute(sql, *a, **k):
                if "wal_checkpoint" in sql:
                    boom()
                return orig(sql, *a, **k)
            db.execute = execute
            self.db, self.orig = db, orig
            return db

        async def __aexit__(self, *exc):
            # The connection may be pooled: give it back unpatched.
            self.db.execute = self.orig
            return await self.cm.__aexit__(*exc)

    monkeypatch.setattr(st, "get_connection", Failing)
    with pytest.raises(RuntimeError):
        await st.compact_deleted_text()
    monkeypatch.setattr(st, "get_connection", real)
    # Still set (as "running"), so the next night runs again.
    assert await _pending_value(st) is not None
    assert await st.compaction_needed()
    await st.compact_deleted_text()
    assert await _pending_value(st) is None


async def test_deletion_during_a_run_marks_the_next_night(st):
    await st.compact_deleted_text()
    async with st.get_connection() as db:
        await db.execute(
            "INSERT INTO runtime_kv(key, value, updated_at) "
            "VALUES ('privacy_compaction:pending', 'running', 'x')"
        )
        await db.commit()
    await _add_message(st, 301, "more words")
    async with st.get_connection() as db:
        await db.execute("DELETE FROM llm_messages")
        await db.commit()
    # The trigger turned "running" back into "1": a finishing run leaves it.
    assert await _pending_value(st) == "1"


async def test_failed_vacuum_still_checkpoints(st, monkeypatch):
    real = st.get_connection

    class NoVacuum:
        def __init__(self):
            self.cm = real()

        async def __aenter__(self):
            db = await self.cm.__aenter__()
            orig = db.execute

            def execute(sql, *a, **k):
                if sql.strip().upper() == "VACUUM":
                    raise RuntimeError("database is locked")
                return orig(sql, *a, **k)
            db.execute = execute
            self.db, self.orig = db, orig
            return db

        async def __aexit__(self, *exc):
            # The connection may be pooled: give it back unpatched.
            self.db.execute = self.orig
            return await self.cm.__aexit__(*exc)

    monkeypatch.setattr(st, "_vacuum_room_problem", lambda: None)
    monkeypatch.setattr(st, "get_connection", NoVacuum)
    result = await st.compact_deleted_text()
    assert result["vacuumed"] is False
    assert result["vacuum_skipped"] == "VACUUM failed (RuntimeError)"
    assert result["checkpoint_busy"] is False
    monkeypatch.setattr(st, "get_connection", real)
    assert await st.get_runtime_kv(COMPACTION_VACUUMED_KEY) is None


async def test_backup_deletes_schedule_the_cleanup(st):
    await st.compact_deleted_text()
    await _add_message(st, 200, "mine")
    async with st.get_connection() as db:
        await st._backup_tables(db, ["llm_messages", "llm_sessions"])
        await db.execute("DELETE FROM runtime_kv WHERE key = 'privacy_compaction:pending'")
        await db.commit()
    assert not await st.compaction_needed()
    async with st.get_connection() as db:
        assert await delete_member_backup_rows(db, 200) >= 1
        await db.commit()
    assert await st.compaction_needed()


async def test_retention_purge_also_clears_backup_rows(st):
    async with st.get_connection() as db:
        await db.execute(
            "INSERT INTO llm_messages(scope_id, channel_id, user_id, role, content, created_at) "
            "VALUES ('1', '2', '7', 'user', 'old words', '2020-01-01T00:00:00')"
        )
        await db.commit()
        await st._backup_tables(db, ["llm_messages", "llm_sessions"])
        await db.commit()
    async with st.get_connection() as db:
        # Only the backup delete may set it: the live row is gone already.
        await db.execute("DELETE FROM llm_messages")
        await db.execute("DELETE FROM runtime_kv WHERE key = 'privacy_compaction:pending'")
        await db.commit()
    await st.purge_old_messages(30)
    async with st.get_connection() as db:
        async with db.execute("SELECT COUNT(*) FROM llm_messages_backup") as cur:
            assert (await cur.fetchone())[0] == 0
    assert await _pending_value(st) == "1"


async def test_busy_checkpoint_marks_the_next_night(st, monkeypatch):
    real = st.get_connection

    class BusyCheckpoint:
        def __init__(self):
            self.cm = real()

        async def __aenter__(self):
            db = await self.cm.__aenter__()
            orig = db.execute

            def execute(sql, *a, **k):
                if "wal_checkpoint" in sql:
                    return orig("SELECT 1, 0, 0", *a, **k)
                return orig(sql, *a, **k)
            db.execute = execute
            self.db, self.orig = db, orig
            return db

        async def __aexit__(self, *exc):
            self.db.execute = self.orig
            return await self.cm.__aexit__(*exc)

    monkeypatch.setattr(st, "_vacuum_room_problem", lambda: None)
    monkeypatch.setattr(st, "get_connection", BusyCheckpoint)
    # The first run: no flag, only the VACUUM owed.
    result = await st.compact_deleted_text()
    monkeypatch.setattr(st, "get_connection", real)
    assert result["vacuumed"] and result["checkpoint_busy"]
    assert await _pending_value(st) == "1"
    assert await st.compaction_needed()


def test_compaction_due_uses_the_given_offset_unless_system_local():
    utc = timezone.utc
    now = datetime(2026, 12, 30, 0, 30, tzinfo=utc)
    ran = datetime(2026, 12, 29, 23, 50, tzinfo=utc).isoformat()
    # Explicit UTC: a different calendar day, so due, whatever the host's zone.
    assert compaction_due(ran, now)
    assert not compaction_due(datetime(2026, 12, 30, 0, 10, tzinfo=utc).isoformat(), now)


async def test_shutdown_does_not_wait_for_a_sleeping_loop():
    import asyncio
    import time
    from types import SimpleNamespace
    from app.discord_client import BBSBot

    # The hourly loop is asleep (its own task never finishes): shutdown
    # cancels it and returns at once.
    loop_task = asyncio.ensure_future(asyncio.sleep(3600))
    cancelled = []
    loop = SimpleNamespace(is_running=lambda: not loop_task.done(),
                           cancel=lambda: (cancelled.append(1), loop_task.cancel()),
                           get_task=lambda: loop_task)
    bot = SimpleNamespace(_privacy_compaction=loop, _compaction_job=None)
    start = time.monotonic()
    await BBSBot._finish_privacy_compaction(bot, timeout=5)
    assert time.monotonic() - start < 1
    assert cancelled


async def test_shutdown_waits_once_for_a_run_in_progress():
    import asyncio
    import time
    from types import SimpleNamespace
    from app.discord_client import BBSBot

    async def slow():
        await asyncio.sleep(0.2)
        return {}
    bot = SimpleNamespace(_privacy_compaction=None, _compaction_job=asyncio.ensure_future(slow()))
    await BBSBot._finish_privacy_compaction(bot, timeout=5)
    assert bot._compaction_job.done()

    # A run longer than the budget: one bounded wait, and a second call
    # (close() after an admin restart) does not wait again.
    bot = SimpleNamespace(_privacy_compaction=None,
                          _compaction_job=asyncio.ensure_future(asyncio.sleep(3600)))
    start = time.monotonic()
    await BBSBot._finish_privacy_compaction(bot, timeout=0.2)
    await BBSBot._finish_privacy_compaction(bot, timeout=5)
    assert time.monotonic() - start < 1
    bot._compaction_job.cancel()


async def test_first_run_leaves_a_flag_until_its_checkpoint(st, monkeypatch):
    real = st.get_connection

    class DiesAtCheckpoint:
        def __init__(self):
            self.cm = real()

        async def __aenter__(self):
            db = await self.cm.__aenter__()
            orig = db.execute

            def execute(sql, *a, **k):
                if "wal_checkpoint" in sql:
                    raise RuntimeError("process died")
                return orig(sql, *a, **k)
            db.execute = execute
            self.db, self.orig = db, orig
            return db

        async def __aexit__(self, *exc):
            self.db.execute = self.orig
            return await self.cm.__aexit__(*exc)

    monkeypatch.setattr(st, "_vacuum_room_problem", lambda: None)
    monkeypatch.setattr(st, "get_connection", DiesAtCheckpoint)
    with pytest.raises(RuntimeError):
        await st.compact_deleted_text()
    monkeypatch.setattr(st, "get_connection", real)
    # The VACUUM is recorded, but the run never finished: still owed.
    assert await st.get_runtime_kv(COMPACTION_VACUUMED_KEY) is not None
    assert await _pending_value(st) == "running"
    assert await st.compaction_needed()


async def test_session_backup_retention_uses_the_start_time(st):
    async with st.get_connection() as db:
        await db.execute(
            "INSERT INTO llm_sessions(scope_id, channel_id, user_id, started_at, ended_at) "
            "VALUES ('1', '2', '7', '2020-01-01T00:00:00', NULL), "
            "('1', '2', '8', '2020-01-01T00:00:00', '2099-01-01T00:00:00')"
        )
        await db.commit()
        await st._backup_tables(db, ["llm_messages", "llm_sessions"])
        await db.execute("DELETE FROM runtime_kv WHERE key = 'privacy_compaction:pending'")
        await db.commit()
    await st.purge_old_sessions(30)
    async with st.get_connection() as db:
        async with db.execute("SELECT COUNT(*) FROM llm_sessions_backup") as cur:
            assert (await cur.fetchone())[0] == 0
    assert await _pending_value(st) == "1"


async def test_crisis_anonymization_schedules_the_cleanup(st):
    await st.compact_deleted_text()
    async with st.get_connection() as db:
        async with db.execute("PRAGMA table_info(crisis_events)") as cur:
            cols = {r[1]: r for r in await cur.fetchall()}
    needed = {c: ("x" if c != "detected_at" else "2020-01-01T00:00:00")
              for c, r in cols.items() if r[3] and r[4] is None and not r[5]}
    needed["message_content"] = "private words"
    needed["detected_at"] = "2020-01-01T00:00:00"
    async with st.get_connection() as db:
        await db.execute(
            f"INSERT INTO crisis_events({', '.join(needed)}) VALUES ({', '.join('?' * len(needed))})",
            tuple(needed.values()),
        )
        await db.commit()
    assert await st.anonymize_old_crisis_events(7) == 1
    assert await _pending_value(st) == "1"


async def test_shutdown_interrupts_a_run_that_outlasts_the_wait():
    import asyncio
    from types import SimpleNamespace
    from app.discord_client import BBSBot

    interrupted = []
    job = asyncio.ensure_future(asyncio.sleep(3600))

    async def interrupt():
        interrupted.append(1)
        job.cancel()  # what SQLite's interrupt does to the run: it ends
    bot = SimpleNamespace(_privacy_compaction=None, _compaction_job=job,
                          storage=SimpleNamespace(interrupt_compaction=interrupt))
    await BBSBot._finish_privacy_compaction(bot, timeout=0.1)
    assert interrupted and job.done()


async def test_interrupt_compaction_without_a_run_is_harmless(st):
    await st.interrupt_compaction()


async def test_a_stop_between_steps_ends_the_run_before_the_checkpoint(st, monkeypatch):
    from app.storage import CompactionStopped
    real = st._vacuum_room_problem
    checkpoints = []
    real_conn = st.get_connection

    def room():
        # Shutdown arrives while no statement runs (the disk check).
        st._compaction_stop = True
        return real()

    class Watch:
        def __init__(self):
            self.cm = real_conn()

        async def __aenter__(self):
            db = await self.cm.__aenter__()
            orig = db.execute

            def execute(sql, *a, **k):
                if "wal_checkpoint" in sql or sql.strip().upper() == "VACUUM":
                    checkpoints.append(sql)
                return orig(sql, *a, **k)
            db.execute = execute
            self.db, self.orig = db, orig
            return db

        async def __aexit__(self, *exc):
            self.db.execute = self.orig
            return await self.cm.__aexit__(*exc)

    monkeypatch.setattr(st, "_vacuum_room_problem", room)
    monkeypatch.setattr(st, "get_connection", Watch)
    with pytest.raises(CompactionStopped):
        await st.compact_deleted_text()
    monkeypatch.setattr(st, "get_connection", real_conn)
    assert checkpoints == []  # no VACUUM, no checkpoint after the stop
    assert await _pending_value(st) == "running"


async def test_an_interrupted_vacuum_ends_the_run(st, monkeypatch):
    from app.storage import CompactionStopped
    real_conn = st.get_connection
    seen = []

    class InterruptedVacuum:
        def __init__(self):
            self.cm = real_conn()

        async def __aenter__(self):
            db = await self.cm.__aenter__()
            orig = db.execute

            def execute(sql, *a, **k):
                if sql.strip().upper() == "VACUUM":
                    st._compaction_stop = True
                    import sqlite3
                    raise sqlite3.OperationalError("interrupted")
                if "wal_checkpoint" in sql:
                    seen.append(sql)
                return orig(sql, *a, **k)
            db.execute = execute
            self.db, self.orig = db, orig
            return db

        async def __aexit__(self, *exc):
            self.db.execute = self.orig
            return await self.cm.__aexit__(*exc)

    monkeypatch.setattr(st, "_vacuum_room_problem", lambda: None)
    monkeypatch.setattr(st, "get_connection", InterruptedVacuum)
    with pytest.raises(CompactionStopped):
        await st.compact_deleted_text()
    monkeypatch.setattr(st, "get_connection", real_conn)
    assert seen == []
    assert await _pending_value(st) == "running"
