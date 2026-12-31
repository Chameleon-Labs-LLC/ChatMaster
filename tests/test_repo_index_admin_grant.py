"""Ops issue 140: a bot administrator who indexes a private repository gets
access at once; a moderator does not; everyone is told who can use it."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from app.discord_client import BBSBot
from app.storage import Storage
from app.time_utils import utcnow


@pytest.fixture
async def db(tmp_path, monkeypatch):
    path = str(tmp_path / "admin_grant.sqlite3")
    monkeypatch.setenv("DB_PATH", path)
    storage = Storage(path)
    await storage.init()
    yield storage
    await storage.close_all_connections()


async def _insert(storage: Storage, *, guild_id="1", metadata=None, private=True) -> SimpleNamespace:
    metadata = {"id": 4242} if metadata is None else metadata
    async with storage.get_connection() as db:
        cur = await db.execute(
            "INSERT INTO repo_index (guild_id, repo_url, repo_owner, repo_name, indexed_at, "
            "is_private, access_level, metadata_json) VALUES (?, ?, 'owner', 'priv', ?, ?, ?, ?)",
            (
                guild_id, "https://github.com/owner/priv", utcnow().isoformat(), int(private),
                "private_filtered" if private else "public", json.dumps(metadata),
            ),
        )
        await db.commit()
    return SimpleNamespace(
        id=cur.lastrowid, is_private=private,
        access_level="private_filtered" if private else "public", metadata=metadata,
    )


def _bot(storage, admins):
    return SimpleNamespace(
        storage=storage,
        get_effective_permissions=lambda user_id, _i, **_kw: (user_id in admins, False),
    )


async def _note(storage, repo, user_id, admins=(7,)):
    return await BBSBot._grant_indexing_admin(
        _bot(storage, set(admins)), SimpleNamespace(id=user_id), repo
    )


@pytest.mark.asyncio
async def test_admin_indexer_is_granted_full_access(db):
    repo = await _insert(db)
    note = await _note(db, repo, 7)
    assert "You now have full access" in note
    entry = await db.get_repo_access(repo.id, "7", expected_github_id=4242)
    assert entry["access_level"] == "full" and entry["granted_by"] == "7"
    assert entry["expires_at"] is None


@pytest.mark.asyncio
async def test_moderator_indexer_gets_no_grant_and_is_told(db):
    repo = await _insert(db)
    note = await _note(db, repo, 8)
    assert "indexing gave you none" in note
    assert await db.get_repo_access(repo.id, "8") is None


@pytest.mark.asyncio
async def test_public_repository_needs_no_note_and_no_grant(db):
    repo = await _insert(db, private=False)
    assert await _note(db, repo, 7) is None
    assert await db.get_repo_access(repo.id, "7") is None


@pytest.mark.asyncio
async def test_unconfirmed_repository_is_not_granted(db):
    repo = await _insert(db, metadata={})
    note = await _note(db, repo, 7)
    assert "could not be granted" in note
    assert await db.get_repo_access(repo.id, "7") is None


@pytest.mark.asyncio
async def test_grant_stays_on_the_indexed_row(db):
    """Two servers index the same repository: the grant is for one row."""
    mine = await _insert(db, guild_id="1")
    other = await _insert(db, guild_id="2")
    await _note(db, mine, 7)
    assert await db.get_repo_access(mine.id, "7") is not None
    assert await db.get_repo_access(other.id, "7") is None


@pytest.mark.asyncio
async def test_failed_permission_lookup_grants_nothing(db):
    repo = await _insert(db)

    def boom(*_a, **_kw):
        raise RuntimeError("no config")

    bot = SimpleNamespace(storage=db, get_effective_permissions=boom)
    note = await BBSBot._grant_indexing_admin(bot, SimpleNamespace(id=7), repo)
    assert "indexing gave you none" in note
    assert await db.get_repo_access(repo.id, "7") is None


@pytest.mark.asyncio
async def test_existing_grant_is_never_replaced(db):
    """Indexing again must not turn a filtered or expiring grant into full."""
    repo = await _insert(db)
    assert await db.set_repo_access(
        repo.id, "7", "filtered", granted_by="1",
        expires_at="2099-01-01T00:00:00+00:00", expected_github_id=4242,
    )
    note = await _note(db, repo, 7)
    assert "`filtered` access grant is unchanged" in note
    entry = await db.get_repo_access(repo.id, "7")
    assert entry["access_level"] == "filtered" and entry["granted_by"] == "1"
    assert entry["expires_at"] == "2099-01-01T00:00:00+00:00"


@pytest.mark.asyncio
async def test_note_never_claims_nobody_else_has_access(db):
    repo = await _insert(db)
    assert await db.set_repo_access(repo.id, "99", "full", granted_by="1", expected_github_id=4242)
    for user_id in (7, 8):
        assert "Nobody" not in await _note(db, repo, user_id)
    assert (await db.get_repo_access(repo.id, "99"))["access_level"] == "full"


async def test_only_if_absent_never_replaces_an_existing_grant(db):
    """CodeRabbit on PR 40: an explicit grant saved between the automatic
    grant's read and its write must survive."""
    repo = await _insert(db)
    assert await db.set_repo_access(repo.id, "7", "filtered", granted_by="1", expected_github_id=4242)
    assert not await db.set_repo_access(
        repo.id, "7", "full", granted_by="7", expected_github_id=4242, only_if_absent=True)
    assert (await db.get_repo_access(repo.id, "7"))["access_level"] == "filtered"
    assert await db.set_repo_access(
        repo.id, "8", "full", granted_by="8", expected_github_id=4242, only_if_absent=True)
    assert (await db.get_repo_access(repo.id, "8"))["access_level"] == "full"
