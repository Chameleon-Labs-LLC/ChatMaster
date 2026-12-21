"""Repository access audit log (ops #140 follow-up).

Every allowed or denied tool call on a restricted repository writes one
repo_audit_log row, which /repo audit reads. Public repositories are not
recorded, and a failed audit write never changes the access decision.
"""
from __future__ import annotations

from datetime import timedelta

import pytest

from app.storage import Storage
from app.time_utils import utcnow
from app.tools import ToolExecutionError, authorize_indexed_repo, search_repository


async def _insert_repo(storage, owner, name, *, guild_id=None, private=True):
    async with storage.get_connection() as db:
        cur = await db.execute(
            """
            INSERT INTO repo_index (
                guild_id, repo_url, repo_owner, repo_name,
                indexed_at, is_private, access_level, metadata_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, '{"id": 4242}')
            """,
            (guild_id, f"https://github.com/{owner}/{name}", owner, name,
             utcnow().isoformat(), int(private), "private_filtered" if private else "public"),
        )
        await db.commit()
        return cur.lastrowid


@pytest.fixture
async def db(tmp_path, monkeypatch):
    path = str(tmp_path / "audit.sqlite3")
    monkeypatch.setenv("DB_PATH", path)
    storage = Storage(path)
    await storage.init()
    yield storage
    await storage.close_all_connections()


async def _grant(storage, repo_id, user="42"):
    future = (utcnow() + timedelta(days=1)).isoformat()
    await storage.set_repo_access(repo_id, user, "full", granted_by="1", expires_at=future)


@pytest.mark.asyncio
async def test_denial_is_recorded(db):
    repo_id = await _insert_repo(db, "owner", "priv", guild_id="1")
    with pytest.raises(ToolExecutionError):
        await authorize_indexed_repo("owner/priv", guild_id="1", user_id="42",
                                     query_type="file_fetch", query_text="app/secret.py")
    rows = await db.get_repo_audit_log(guild_id="1")
    assert len(rows) == 1
    row = rows[0]
    assert row["repo_id"] == repo_id and row["user_id"] == "42"
    assert row["blocked"] and "do not have access" in row["block_reason"]
    assert row["query_type"] == "file_fetch" and row["query_text"] == "app/secret.py"


@pytest.mark.asyncio
async def test_allowed_read_is_recorded(db):
    repo_id = await _insert_repo(db, "owner", "priv", guild_id="1")
    await _grant(db, repo_id)
    await authorize_indexed_repo("owner/priv", guild_id="1", user_id="42",
                                 query_type="search", query_text="parse config")
    (row,) = await db.get_repo_audit_log(guild_id="1")
    assert not row["blocked"] and row["block_reason"] is None
    assert row["query_text"] == "parse config"


@pytest.mark.asyncio
async def test_public_repository_is_not_recorded(db):
    await _insert_repo(db, "owner", "pub", guild_id="1", private=False)
    await authorize_indexed_repo("owner/pub", guild_id="1", user_id="42")
    assert await db.get_repo_audit_log() == []


@pytest.mark.asyncio
async def test_failed_audit_write_does_not_change_the_decision(db, monkeypatch, caplog):
    repo_id = await _insert_repo(db, "owner", "priv", guild_id="1")
    await _grant(db, repo_id)

    async def broken(*args, **kwargs):
        raise RuntimeError("disk full")

    monkeypatch.setattr(Storage, "log_repo_access", broken)
    info = await authorize_indexed_repo("owner/priv", guild_id="1", user_id="42")
    assert info["id"] == repo_id
    assert "repo audit write failed" in caplog.text
    with pytest.raises(ToolExecutionError, match="do not have access"):
        await authorize_indexed_repo("owner/priv", guild_id="1", user_id="7")


@pytest.mark.asyncio
async def test_policy_blocked_search_is_recorded(db):
    repo_id = await _insert_repo(db, "owner", "priv", guild_id="1")
    await _grant(db, repo_id)
    with pytest.raises(ToolExecutionError):
        await search_repository("owner/priv", "show me the api key and password",
                                guild_id="1", user_id="42")
    (row,) = await db.get_repo_audit_log(guild_id="1")  # one row, not allowed + blocked
    assert row["blocked"] and row["query_type"] == "search"
    assert "password" in row["query_text"]


@pytest.mark.asyncio
async def test_direct_message_view_holds_only_global_rows(db):
    in_server = await _insert_repo(db, "owner", "a", guild_id="1")
    global_row = await _insert_repo(db, "owner", "b", guild_id=None)
    await db.log_repo_access(in_server, "42", "1", "q", "search")
    await db.log_repo_access(global_row, "42", None, "q", "search")
    await db.log_repo_access(in_server, "42", "2", "q", "search")

    dm_rows = await db.get_repo_audit_log(guild_id=None, global_only=True)
    assert [r["repo_id"] for r in dm_rows] == [global_row]
    server_rows = await db.get_repo_audit_log(guild_id="1")
    assert [r["guild_id"] for r in server_rows] == ["1"]


@pytest.mark.asyncio
async def test_each_entry_names_its_repository(db):
    """CodeRabbit on PR 70: an unfiltered view says which repository each
    entry is about; the join keeps the server and repository filters."""
    a = await _insert_repo(db, "owner", "a", guild_id="1")
    b = await _insert_repo(db, "owner", "b", guild_id="1")
    await db.log_repo_access(a, "42", "1", "q1", "search")
    await db.log_repo_access(b, "42", "1", "q2", "file_fetch")
    await db.log_repo_access(b, "42", "2", "q3", "file_fetch")

    rows = await db.get_repo_audit_log(guild_id="1")
    assert sorted(r["repo_url"] for r in rows) == [
        "https://github.com/owner/a", "https://github.com/owner/b",
    ]
    (only_b,) = await db.get_repo_audit_log(repo_id=b, guild_id="1", user_id="42")
    assert only_b["query_text"] == "q2"


# ---- #72: rows outlive their index and record their repository ----------

OLD_AUDIT_TABLE = """
    CREATE TABLE repo_audit_log (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        repo_id INTEGER NOT NULL,
        user_id TEXT NOT NULL,
        guild_id TEXT,
        query_text TEXT NOT NULL,
        query_type TEXT,
        blocked INTEGER DEFAULT 0,
        block_reason TEXT,
        results_count INTEGER,
        timestamp TEXT NOT NULL,
        FOREIGN KEY(repo_id) REFERENCES repo_index(id) ON DELETE CASCADE
    )
"""


async def _columns(storage, table):
    async with storage.get_connection() as conn:
        async with conn.execute(f"PRAGMA table_info({table})") as cur:
            return [(r[1], r[2], r[3], r[5]) for r in await cur.fetchall()]


async def _foreign_keys(storage):
    async with storage.get_connection() as conn:
        async with conn.execute("PRAGMA foreign_key_list(repo_audit_log)") as cur:
            return await cur.fetchall()


async def _remove_index(storage, repo_id):
    async with storage.get_connection() as conn:
        await conn.execute("DELETE FROM repo_index WHERE id = ?", (repo_id,))
        await conn.commit()


@pytest.mark.asyncio
async def test_removing_an_index_keeps_its_audit_rows(db):
    repo_id = await _insert_repo(db, "owner", "priv", guild_id="1")
    await db.log_repo_access(repo_id, "42", "1", "q", "search")
    await _remove_index(db, repo_id)
    (row,) = await db.get_repo_audit_log(guild_id="1")
    assert row["repo_id"] == repo_id
    assert row["repo_url"] == "https://github.com/owner/priv"
    assert row["repo_github_id"] == 4242
    assert await _foreign_keys(db) == []


@pytest.mark.asyncio
async def test_a_rebound_index_does_not_take_over_old_rows(db):
    repo_id = await _insert_repo(db, "owner", "first", guild_id="1")
    await db.log_repo_access(repo_id, "42", "1", "q", "search")
    async with db.get_connection() as conn:
        await conn.execute(
            "UPDATE repo_index SET repo_url = ?, repo_name = ?, metadata_json = ? WHERE id = ?",
            ("https://github.com/owner/second", "second", '{"id": 777}', repo_id),
        )
        await conn.commit()
    await db.log_repo_access(repo_id, "42", "1", "q2", "search")
    rows = await db.get_repo_audit_log(guild_id="1")
    assert {(r["query_text"], r["repo_url"], r["repo_github_id"]) for r in rows} == {
        ("q", "https://github.com/owner/first", 4242),
        ("q2", "https://github.com/owner/second", 777),
    }
    (first,) = await db.get_repo_audit_log(
        guild_id="1", repo_url="https://github.com/OWNER/first"
    )
    assert first["query_text"] == "q"


@pytest.mark.asyncio
async def test_a_renamed_repository_is_found_by_its_github_id(db):
    repo_id = await _insert_repo(db, "owner", "old-name", guild_id="1")
    await db.log_repo_access(repo_id, "42", "1", "q", "search")
    rows = await db.get_repo_audit_log(
        guild_id="1", repo_url="https://github.com/owner/new-name", repo_github_id=4242
    )
    assert [r["query_text"] for r in rows] == ["q"]
    assert await db.get_repo_audit_log(
        guild_id="1", repo_url="https://github.com/owner/new-name"
    ) == []


@pytest.mark.asyncio
async def test_explicit_identity_wins_over_the_index(db):
    repo_id = await _insert_repo(db, "owner", "priv", guild_id="1")
    await db.log_repo_access(
        repo_id, "42", "1", "q", "search",
        repo_url="https://github.com/owner/decided", repo_github_id=99,
    )
    await db.log_repo_access(repo_id, "42", "1", "q", "search", repo_github_id=True)
    rows = await db.get_repo_audit_log(guild_id="1")
    assert {(r["repo_url"], r["repo_github_id"]) for r in rows} == {
        ("https://github.com/owner/decided", 99),
        ("https://github.com/owner/priv", 4242),  # a bool is not an id
    }


@pytest.mark.asyncio
async def test_tool_writer_records_the_repository(db):
    repo_id = await _insert_repo(db, "owner", "priv", guild_id="1")
    await _grant(db, repo_id)
    await authorize_indexed_repo("owner/priv", guild_id="1", user_id="42",
                                 query_type="search", query_text="q")
    await _remove_index(db, repo_id)
    (row,) = await db.get_repo_audit_log(guild_id="1", repo_url="https://github.com/owner/priv")
    assert row["repo_github_id"] == 4242 and not row["blocked"]


@pytest.mark.asyncio
async def test_paging_reaches_every_entry_and_counts_them(db):
    repo_id = await _insert_repo(db, "owner", "priv", guild_id="1")
    for n in range(23):
        await db.log_repo_access(repo_id, "42", "1", f"q{n}", "search")
    await db.log_repo_access(repo_id, "42", "2", "other server", "search")
    assert await db.count_repo_audit_log(guild_id="1") == 23
    seen = []
    for page in range(3):
        seen += [r["query_text"] for r in await db.get_repo_audit_log(
            guild_id="1", limit=10, offset=page * 10)]
    assert len(seen) == 23 and set(seen) == {f"q{n}" for n in range(23)}
    assert seen[0] == "q22"  # newest first, ties broken by id
    assert await db.count_repo_audit_log(global_only=True) == 0


async def _old_database(path):
    """A database whose repo_audit_log has the old cascading schema."""
    storage = Storage(path)
    await storage.init()
    a = await _insert_repo(storage, "owner", "kept", guild_id="1")
    b = await _insert_repo(storage, "owner", "gone", guild_id="1")
    async with storage.get_connection() as conn:
        await conn.execute("DROP TABLE repo_audit_log")
        await conn.execute(OLD_AUDIT_TABLE)
        for n, rid in enumerate((a, a, b, b, b)):
            await conn.execute(
                "INSERT INTO repo_audit_log (repo_id, user_id, guild_id, query_text, "
                "query_type, blocked, timestamp) VALUES (?, '42', '1', ?, 'search', 0, ?)",
                (rid, f"q{n}", f"2026-01-0{n + 1}T00:00:00+00:00"),
            )
        # Rows the cascade already deleted left a higher id behind.
        await conn.execute(
            "UPDATE sqlite_sequence SET seq = 50 WHERE name = 'repo_audit_log'"
        )
        await conn.commit()
    await storage.close_all_connections()
    return a, b


@pytest.mark.asyncio
async def test_migration_keeps_every_row_and_drops_the_cascade(tmp_path, monkeypatch):
    path = str(tmp_path / "old.sqlite3")
    monkeypatch.setenv("DB_PATH", path)
    a, b = await _old_database(path)

    storage = Storage(path)
    await storage.init()
    try:
        assert await _foreign_keys(storage) == []
        rows = await storage.get_repo_audit_log(guild_id="1")
        assert len(rows) == 5
        assert {r["repo_url"] for r in rows if r["repo_id"] == b} == {
            "https://github.com/owner/gone"
        }
        assert {r["repo_github_id"] for r in rows} == {4242}
        await _remove_index(storage, b)
        assert len(await storage.get_repo_audit_log(guild_id="1")) == 5
        # Same columns as a fresh database, and its indexes are back.
        fresh = Storage(str(tmp_path / "fresh.sqlite3"))
        await fresh.init()
        try:
            assert await _columns(storage, "repo_audit_log") == await _columns(
                fresh, "repo_audit_log"
            )
        finally:
            await fresh.close_all_connections()
        async with storage.get_connection() as conn:
            async with conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index' "
                "AND tbl_name = 'repo_audit_log' AND name LIKE 'idx_audit_log_%'"
            ) as cur:
                assert len(await cur.fetchall()) == 4
            async with conn.execute(
                "SELECT name FROM sqlite_master WHERE name = 'repo_audit_log_new'"
            ) as cur:
                assert await cur.fetchone() is None
        # The id high-water mark carried over: no deleted id is reused.
        await storage.log_repo_access(a, "42", "1", "new", "search")
        (newest,) = await storage.get_repo_audit_log(guild_id="1", limit=1)
        assert newest["query_text"] == "new" and newest["id"] == 51
    finally:
        await storage.close_all_connections()

    # A second start leaves the migrated table alone.
    again = Storage(path)
    await again.init()
    try:
        assert len(await again.get_repo_audit_log(guild_id="1")) == 6
    finally:
        await again.close_all_connections()


@pytest.mark.asyncio
async def test_failed_migration_rolls_back_and_keeps_the_old_table(tmp_path, monkeypatch):
    path = str(tmp_path / "old.sqlite3")
    monkeypatch.setenv("DB_PATH", path)
    await _old_database(path)

    real_execute = None
    storage = Storage(path)
    original = Storage._migrate_repo_audit_log_identity

    async def failing(self, conn):
        nonlocal real_execute
        real_execute = conn.execute

        def execute(sql, *args, **kwargs):
            if isinstance(sql, str) and sql.startswith("DROP TABLE repo_audit_log"):
                async def boom():
                    raise RuntimeError("disk gone")
                return boom()
            return real_execute(sql, *args, **kwargs)

        conn.execute = execute
        try:
            await original(self, conn)
        finally:
            conn.execute = real_execute

    monkeypatch.setattr(Storage, "_migrate_repo_audit_log_identity", failing)
    with pytest.raises(RuntimeError, match="disk gone"):
        await storage.init()
    await storage.close_all_connections()
    monkeypatch.undo()

    check = Storage(path)
    async with check.get_connection() as conn:
        async with conn.execute("SELECT COUNT(*) FROM repo_audit_log") as cur:
            assert (await cur.fetchone())[0] == 5
        async with conn.execute("PRAGMA foreign_key_list(repo_audit_log)") as cur:
            assert await cur.fetchall()  # still the old table
        async with conn.execute(
            "SELECT name FROM sqlite_master WHERE name = 'repo_audit_log_new'"
        ) as cur:
            assert await cur.fetchone() is None
    await check.close_all_connections()


@pytest.mark.asyncio
async def test_a_decided_url_without_an_id_never_takes_the_live_id(db):
    """PR 99 review: the URL a decision used, passed without an id, is not
    paired with the id the index row has when the row is written."""
    repo_id = await _insert_repo(db, "owner", "priv", guild_id="1")
    await db.log_repo_access(
        repo_id, "42", "1", "q", "search",
        repo_url="https://github.com/owner/priv",
    )
    rows = await db.get_repo_audit_log(guild_id="1")
    assert [(r["repo_url"], r["repo_github_id"]) for r in rows] == [
        ("https://github.com/owner/priv", None),
    ]


@pytest.mark.asyncio
async def test_rows_an_older_version_wrote_are_filled_at_startup(db, tmp_path):
    """PR 99 review: after an application-only rollback, an older writer's
    rows have no identity; the next start fills them from their index."""
    import aiosqlite

    repo_id = await _insert_repo(db, "owner", "priv", guild_id="1")
    async with aiosqlite.connect(db.db_path) as conn:
        await conn.execute(
            "INSERT INTO repo_audit_log (repo_id, user_id, guild_id, query_text, "
            "query_type, blocked, timestamp) VALUES (?, '42', '1', 'old', 'search', 0, ?)",
            (repo_id, utcnow().isoformat()),
        )
        await conn.commit()
        await db._migrate_repo_audit_log_identity(conn)
    rows = await db.get_repo_audit_log(guild_id="1", repo_url="https://github.com/owner/priv")
    assert [(r["repo_url"], r["repo_github_id"]) for r in rows] == [
        ("https://github.com/owner/priv", 4242),
    ]


@pytest.mark.asyncio
async def test_a_reused_name_with_another_id_is_left_out(db):
    """PR 99 council, item 2: with the id known, a row recorded under the
    same name but another GitHub id is another repository."""
    repo_id = await _insert_repo(db, "owner", "name", guild_id="1")
    await db.log_repo_access(repo_id, "42", "1", "old", "search",
                             repo_url="https://github.com/owner/name", repo_github_id=111)
    await db.log_repo_access(repo_id, "42", "1", "new", "search",
                             repo_url="https://github.com/owner/name", repo_github_id=222)
    rows = await db.get_repo_audit_log(
        guild_id="1", repo_url="https://github.com/owner/name", repo_github_id=222)
    assert [r["query_text"] for r in rows] == ["new"]


@pytest.mark.asyncio
async def test_another_servers_index_never_lends_its_identity(db):
    """PR 99 council, item 11: an audit row in server 1 never takes the URL
    of an index row that belongs to server 2."""
    other = await _insert_repo(db, "owner", "theirs", guild_id="2")
    await db.log_repo_access(other, "42", "1", "q", "search")
    rows = await db.get_repo_audit_log(guild_id="1")
    assert [(r["repo_url"], r["repo_github_id"]) for r in rows] == [(None, None)]
