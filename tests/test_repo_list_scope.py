"""Repository listings stay inside one scope (ChatMaster-ops issue 143).

A listing with no guild (a DM) returns only the global rows, never every
server's.
"""
import aiosqlite
import pytest

from app.repo_knowledge import RepositoryKnowledge
from app.storage import Storage
from app.time_utils import utcnow


@pytest.fixture
async def db(tmp_path, monkeypatch):
    db_path = str(tmp_path / "scope.sqlite3")
    monkeypatch.setenv("DB_PATH", db_path)
    storage = Storage(db_path)
    try:
        await storage.init()
        for guild_id, name in (("1", "alpha"), ("2", "beta"), (None, "shared")):
            async with storage.get_connection() as conn:
                await conn.execute(
                    """
                    INSERT INTO repo_index (
                        guild_id, repo_url, repo_owner, repo_name, commit_sha,
                        indexed_at, is_private, access_level, metadata_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (guild_id, f"https://github.com/o/{name}", "o", name, "deadbeef",
                     utcnow().isoformat(), 0, "public", "{}"),
                )
                await conn.commit()
        yield storage
    finally:
        await storage.close_all_connections()


async def test_storage_listing_is_scoped(db):
    assert [r["repo_name"] for r in await db.list_indexed_repositories("1")] == ["alpha"]
    assert [r["repo_name"] for r in await db.list_indexed_repositories("2")] == ["beta"]


async def test_storage_listing_without_a_guild_returns_only_global_rows(db):
    for no_guild in (None, ""):
        repos = await db.list_indexed_repositories(no_guild)
        assert [r["repo_name"] for r in repos] == ["shared"]
        assert all(r["guild_id"] is None for r in repos)


async def test_knowledge_listing_without_a_guild_returns_only_global_rows(db):
    async with aiosqlite.connect(db.db_path) as conn:
        knowledge = RepositoryKnowledge(db=conn, cache_manager=None, clone_dir="unused")
        assert [r.repo_name for r in await knowledge.list_repositories(None)] == ["shared"]
        assert [r.repo_name for r in await knowledge.list_repositories("2")] == ["beta"]
