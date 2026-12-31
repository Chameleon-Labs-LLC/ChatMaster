"""rb-0161: the startup backup tables are dropped, by exact name, once every
migration has committed; a failed migration keeps them for that run."""
from __future__ import annotations

import pytest

from app.storage import STARTUP_BACKUP_TABLES, Storage


async def _tables(st) -> set[str]:
    async with st.get_connection() as db:
        async with db.execute("SELECT name FROM sqlite_master WHERE type = 'table'") as cur:
            return {r[0] for r in await cur.fetchall()}


async def _seed(st):
    async with st.get_connection() as db:
        await db.execute(
            "INSERT INTO llm_messages(scope_id, channel_id, user_id, role, content, created_at) "
            "VALUES ('1', '2', '200', 'user', 'hello', '2026-12-30T00:00:00')")
        await db.execute(
            "INSERT INTO llm_sessions(scope_id, channel_id, user_id, started_at) "
            "VALUES ('1', '2', '200', '2026-12-30T00:00:00')")
        # An unrelated table whose name also ends in _backup.
        await db.execute("CREATE TABLE notes_backup (id INTEGER)")
        await db.execute("INSERT INTO notes_backup VALUES (1)")
        await db.commit()


@pytest.fixture
async def db_path(tmp_path):
    path = str(tmp_path / "b.db")
    st = Storage(path)
    await st.init()
    await _seed(st)
    await st.close_all_connections(checkpoint=True)
    return path


async def test_a_successful_start_drops_exactly_the_four_copies(db_path):
    st = Storage(db_path)
    await st.init()
    try:
        tables = await _tables(st)
        assert not tables & set(STARTUP_BACKUP_TABLES)
        assert {"notes_backup", "llm_messages", "llm_sessions",
                "user_keys", "private_channels"} <= tables
        async with st.get_connection() as db:
            async with db.execute("SELECT COUNT(*) FROM llm_messages") as cur:
                assert (await cur.fetchone())[0] == 1
            async with db.execute("SELECT COUNT(*) FROM notes_backup") as cur:
                assert (await cur.fetchone())[0] == 1
            # The freed pages are reclaimed by the nightly cleanup.
            async with db.execute(
                "SELECT value FROM runtime_kv WHERE key = 'privacy_compaction:pending'"
            ) as cur:
                assert (await cur.fetchone())[0] == "1"
    finally:
        await st.close_all_connections(checkpoint=False)


async def test_a_failed_migration_keeps_the_copies(db_path, monkeypatch):
    async def boom(self, db):
        raise RuntimeError("migration failed")

    monkeypatch.setattr(Storage, "_migrate_repo_audit_log_identity", boom)
    st = Storage(db_path)
    with pytest.raises(RuntimeError):
        await st.init()
    st2 = Storage(db_path)
    try:
        assert set(STARTUP_BACKUP_TABLES) <= await _tables(st2)
    finally:
        await st2.close_all_connections(checkpoint=False)


def test_the_list_names_exactly_four_tables():
    assert STARTUP_BACKUP_TABLES == (
        "user_keys_backup", "private_channels_backup",
        "llm_sessions_backup", "llm_messages_backup",
    )


async def test_a_migration_that_logs_a_failure_keeps_the_copies(db_path, monkeypatch):
    import logging

    async def quiet_failure(self, db):
        logging.getLogger("app.storage").warning("migration step failed; carrying on")

    monkeypatch.setattr(Storage, "_migrate_repo_audit_log_identity", quiet_failure)
    st = Storage(db_path)
    await st.init()
    try:
        assert set(STARTUP_BACKUP_TABLES) <= await _tables(st)
    finally:
        await st.close_all_connections(checkpoint=False)


async def test_a_copy_this_start_could_not_remake_is_kept(db_path, monkeypatch):
    """Only the copies this start made are dropped."""
    real = Storage._backup_tables

    async def partial(self, db, tables):
        await real(self, db, tables)
        self._backups_made.discard("user_keys_backup")

    monkeypatch.setattr(Storage, "_backup_tables", partial)
    st = Storage(db_path)
    await st.init()
    try:
        tables = await _tables(st)
        assert "user_keys_backup" in tables
        assert not tables & (set(STARTUP_BACKUP_TABLES) - {"user_keys_backup"})
    finally:
        await st.close_all_connections(checkpoint=False)


async def test_a_failed_drop_does_not_fail_the_start(db_path, monkeypatch):
    async def boom(self, **kw):
        raise RuntimeError("disk full")

    monkeypatch.setattr(Storage, "_drop_startup_backups", boom)
    st = Storage(db_path)
    await st.init()
    await st.close_all_connections(checkpoint=False)


async def test_a_failed_report_context_column_keeps_the_copies(db_path, monkeypatch):
    """That migration swallowed its error silently before; it now logs it."""
    async def fail(self, db):
        try:
            raise RuntimeError("database is locked")
        except Exception:
            import logging
            logging.getLogger("app.storage").warning("Adding llm_messages.is_report_context failed", exc_info=True)

    st = Storage(db_path)
    real = Storage._migrate_llm_messages_report_context
    src = __import__("inspect").getsource(real)
    assert "log.warning" in src and "pass  # Table might not exist" not in src
    monkeypatch.setattr(Storage, "_migrate_llm_messages_report_context", fail)
    await st.init()
    try:
        assert set(STARTUP_BACKUP_TABLES) <= await _tables(st)
    finally:
        await st.close_all_connections(checkpoint=False)
