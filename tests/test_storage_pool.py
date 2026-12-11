"""Connection pool saturation/shutdown tests plus migration and
thread-listing regression coverage for app.storage."""

import aiosqlite
import pytest

from app.storage import Storage


@pytest.fixture
async def store(tmp_path):
    s = Storage(str(tmp_path / "test.sqlite3"))
    await s.init()
    yield s
    await s.close_all_connections()


@pytest.mark.asyncio
async def test_connection_pragmas(store):
    async with store.get_connection() as db:
        async with db.execute("PRAGMA foreign_keys") as cur:
            assert (await cur.fetchone())[0] == 1
        async with db.execute("PRAGMA busy_timeout") as cur:
            assert (await cur.fetchone())[0] == 30000


@pytest.mark.asyncio
async def test_pool_saturation_uses_overflow_connections(store):
    n_overflow = 3
    total = store._pool_size + n_overflow
    ctxs = [store.get_connection() for _ in range(total)]
    conns = [await ctx.__aenter__() for ctx in ctxs]

    # Counted connections cap at the pool size; extras are overflow
    assert store._active_connections == store._pool_size

    # Every connection (pooled and overflow) is usable
    for conn in conns:
        async with conn.execute("SELECT 1") as cur:
            assert (await cur.fetchone())[0] == 1

    for ctx in reversed(ctxs):
        await ctx.__aexit__(None, None, None)

    assert store._active_connections == 0
    assert len(store._pool) <= store._pool_size

    # Overflow connections are closed on release, never pooled
    for conn in conns[store._pool_size:]:
        assert conn not in store._pool
        with pytest.raises(Exception):
            await conn.execute("SELECT 1")


@pytest.mark.asyncio
async def test_pool_reuses_released_connections(store):
    async with store.get_connection() as db1:
        pass
    pooled = len(store._pool)
    assert pooled >= 1
    async with store.get_connection() as db2:
        assert db2 is db1
        assert len(store._pool) == pooled - 1
    assert len(store._pool) == pooled


@pytest.mark.asyncio
async def test_shutdown_closes_all_connections(store):
    async with store.get_connection():
        pass
    assert store._pool

    pooled = list(store._pool)
    await store.close_all_connections()

    assert store._pool == []
    assert store._active_connections == 0
    for conn in pooled:
        with pytest.raises(Exception):
            await conn.execute("SELECT 1")


@pytest.mark.asyncio
async def test_repo_knowledge_shared_and_closed_on_shutdown(store, tmp_path, monkeypatch):
    monkeypatch.setenv("REPO_CACHE_DIR", str(tmp_path / "repo_cache"))

    rk1 = await store.get_repo_knowledge()
    rk2 = await store.get_repo_knowledge()
    assert rk1 is rk2

    db = rk1.db
    async with db.execute("PRAGMA foreign_keys") as cur:
        assert (await cur.fetchone())[0] == 1

    await store.close_all_connections()
    assert store._repo_knowledge is None
    with pytest.raises(Exception):
        await db.execute("SELECT 1")


@pytest.mark.asyncio
async def test_user_keys_migration_preserves_rows(tmp_path):
    db_path = str(tmp_path / "old.sqlite3")
    async with aiosqlite.connect(db_path) as db:
        await db.execute(
            """
            CREATE TABLE user_keys (
                user_id TEXT,
                key TEXT,
                uses_remaining INTEGER,
                expires_at TEXT,
                created_at TEXT,
                PRIMARY KEY (user_id, key)
            )
            """
        )
        await db.execute(
            "INSERT INTO user_keys VALUES ('1', 'abc', 3, NULL, '2026-01-01T00:00:00')"
        )
        await db.execute(
            "INSERT INTO user_keys VALUES ('2', 'def', 1, NULL, '2026-01-02T00:00:00')"
        )
        await db.commit()

    store = Storage(db_path)
    await store.init()
    try:
        async with store.get_connection() as db:
            async with db.execute(
                "SELECT user_id, guild_id, key, uses_remaining FROM user_keys ORDER BY user_id"
            ) as cur:
                rows = await cur.fetchall()
            assert [tuple(r) for r in rows] == [("1", "0", "abc", 3), ("2", "0", "def", 1)]

            # Old table was dropped after a validated copy
            async with db.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='user_keys_old'"
            ) as cur:
                assert await cur.fetchone() is None
    finally:
        await store.close_all_connections()


@pytest.mark.asyncio
async def test_list_thread_messages_returns_thread_in_order(store):
    await store.index_message(
        discord_message_id="101",
        guild_id="g1",
        channel_id="c1",
        thread_id="t1",
        author_id="u1",
        content="second message",
        timestamp="2026-01-01T00:00:02",
    )
    await store.index_message(
        discord_message_id="100",
        guild_id="g1",
        channel_id="c1",
        thread_id="t1",
        author_id="u1",
        content="first message",
        timestamp="2026-01-01T00:00:01",
    )
    await store.index_message(
        discord_message_id="200",
        guild_id="g1",
        channel_id="c1",
        thread_id="t2",
        author_id="u2",
        content="other thread",
        timestamp="2026-01-01T00:00:00",
    )

    rows = await store.list_thread_messages("t1")
    assert [r["content"] for r in rows] == ["first message", "second message"]
    assert all(r["thread_id"] == "t1" for r in rows)

    assert await store.list_thread_messages("t1", guild_id="other") == []
    assert len(await store.list_thread_messages("t1", guild_id="g1")) == 2
