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
