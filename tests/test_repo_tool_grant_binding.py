"""#132 review round 33: a grant authorizes only the GitHub repository it was
issued for, and a refused stale-public read says whether the row changed."""
from __future__ import annotations

import json
from datetime import timedelta

import pytest

import app.tools as tools_mod
from app.storage import Storage
from app.time_utils import utcnow
from app.tools import ToolExecutionError, authorize_indexed_repo, usable_indexed_repos


async def _insert(storage: Storage, *, gh_id=4242, private=True) -> int:
    async with storage.get_connection() as db:
        cur = await db.execute(
            "INSERT INTO repo_index (guild_id, repo_url, repo_owner, repo_name, indexed_at, "
            "is_private, access_level, metadata_json) VALUES (NULL, ?, 'owner', 'priv', ?, ?, ?, ?)",
            (
                "https://github.com/owner/priv", utcnow().isoformat(), int(private),
                "private_filtered" if private else "public", json.dumps({"id": gh_id}),
            ),
        )
        await db.commit()
        return cur.lastrowid


async def _set_id(storage: Storage, repo_id: int, gh_id: int) -> None:
    async with storage.get_connection() as db:
        await db.execute(
            "UPDATE repo_index SET metadata_json = ? WHERE id = ?",
            (json.dumps({"id": gh_id}), repo_id),
        )
        await db.commit()


@pytest.fixture
async def db(tmp_path, monkeypatch):
    path = str(tmp_path / "grant_binding.sqlite3")
    monkeypatch.setenv("DB_PATH", path)
    storage = Storage(path)
    await storage.init()
    yield storage
    await storage.close_all_connections()


async def _grant(storage: Storage, repo_id: int, gh_id: int) -> None:
    future = (utcnow() + timedelta(days=1)).isoformat()
    assert await storage.set_repo_access(
        repo_id, "42", "full", granted_by="1", expires_at=future, expected_github_id=gh_id
    )


class TestGetRepoAccessBinding:
    @pytest.mark.asyncio
    async def test_matching_id_returns_the_grant(self, db):
        repo_id = await _insert(db)
        await _grant(db, repo_id, 4242)
        entry = await db.get_repo_access(repo_id, "42", expected_github_id=4242)
        assert entry and entry["access_level"] == "full"

    @pytest.mark.asyncio
    async def test_rebound_row_returns_nothing(self, db):
        repo_id = await _insert(db)
        await _grant(db, repo_id, 4242)
        await _set_id(db, repo_id, 9999)
        assert await db.get_repo_access(repo_id, "42", expected_github_id=4242) is None
        # Without an expected id the lookup is unchanged.
        assert await db.get_repo_access(repo_id, "42") is not None

    @pytest.mark.asyncio
    @pytest.mark.parametrize("bad", [None, "4242", True, 4242.0])
    async def test_invalid_expected_id_returns_nothing(self, db, bad):
        repo_id = await _insert(db)
        await _grant(db, repo_id, 4242)
        assert await db.get_repo_access(repo_id, "42", expected_github_id=bad) is None


class TestToolsUseTheReadId:
    @pytest.mark.asyncio
    async def test_grant_for_a_replacement_does_not_authorize_the_old_id(self, db, monkeypatch):
        """The tool reads the row (id 4242); before it reads the grant the row
        is rebound to 9999 and a grant for 9999 exists. The old id must not
        be read under that grant."""
        repo_id = await _insert(db)
        real = Storage.get_repository_by_url

        async def read_then_rebind(self, url, guild_id=None):
            row = await real(self, url, guild_id=guild_id)
            if row is not None:
                await _set_id(db, repo_id, 9999)
                await _grant(db, repo_id, 9999)
            return row

        monkeypatch.setattr(Storage, "get_repository_by_url", read_then_rebind)
        with pytest.raises(ToolExecutionError, match="do not have access"):
            await authorize_indexed_repo("owner/priv", guild_id="1", user_id="42")

    @pytest.mark.asyncio
    async def test_current_grant_still_authorizes(self, db):
        repo_id = await _insert(db)
        await _grant(db, repo_id, 4242)
        info = await authorize_indexed_repo("owner/priv", guild_id="1", user_id="42")
        assert info["github_id"] == 4242

    @pytest.mark.asyncio
    async def test_listing_skips_a_row_read_before_it_was_rebound(self, db):
        repo_id = await _insert(db)
        stale = await db.get_repository_by_url("https://github.com/owner/priv", guild_id=None)
        await _set_id(db, repo_id, 9999)
        await _grant(db, repo_id, 9999)
        assert await usable_indexed_repos(db, [stale], "42") == []
        fresh = await db.get_repository_by_url("https://github.com/owner/priv", guild_id=None)
        assert [r["id"] for r in await usable_indexed_repos(db, [fresh], "42")] == [repo_id]


class TestStalePublicMessage:
    @pytest.mark.asyncio
    async def test_confirmed_demotion_says_private(self, db):
        repo_id = await _insert(db, private=False)
        info = await db.get_repository_by_url("https://github.com/owner/priv", guild_id=None)
        assert info["id"] == repo_id
        with pytest.raises(ToolExecutionError, match="now treated as private"):
            await tools_mod._deny_stale_public(info, "owner", "priv")

    @pytest.mark.asyncio
    async def test_unmatched_demotion_does_not_claim_a_change(self, db):
        await _insert(db, private=False)
        info = await db.get_repository_by_url("https://github.com/owner/priv", guild_id=None)
        info = dict(info, commit_sha="0" * 40)  # a row version that no longer exists
        with pytest.raises(ToolExecutionError) as exc:
            await tools_mod._deny_stale_public(info, "owner", "priv")
        message = str(exc.value)
        assert "now treated as private" not in message
        assert "not confirmed as changed" in message

    @pytest.mark.asyncio
    async def test_failed_demotion_does_not_claim_a_change(self, db, monkeypatch):
        await _insert(db, private=False)
        info = await db.get_repository_by_url("https://github.com/owner/priv", guild_id=None)
        monkeypatch.setattr(tools_mod, "_DEMOTE_PUBLIC_ROW_SQL", "UPDATE no_such_table SET x = 1")
        with pytest.raises(ToolExecutionError) as exc:
            await tools_mod._deny_stale_public(info, "owner", "priv")
        assert "not confirmed as changed" in str(exc.value)


class TestRound34Tools:
    @pytest.mark.asyncio
    async def test_unconfirmed_demotion_points_at_a_rebuild(self, db):
        await _insert(db, private=False)
        info = await db.get_repository_by_url("https://github.com/owner/priv", guild_id=None)
        info = dict(info, commit_sha="0" * 40)
        with pytest.raises(ToolExecutionError) as exc:
            await tools_mod._deny_stale_public(info, "owner", "priv")
        # A plain re-index returns a verified public row as stored; only a
        # rebuild re-checks it on GitHub (#132 review).
        assert "rebuild:True" in str(exc.value)

    @pytest.mark.asyncio
    async def test_symbol_listing_closes_storage_on_an_empty_result(
        self, db, monkeypatch, tmp_path
    ):
        import app.repo_knowledge as rk

        await _insert(db, private=False)
        # The real get_repo_knowledge builds its cache and clone folders:
        # keep both under tmp_path, never the developer's .repo_cache
        # (#132 review).
        cache_dir = tmp_path / "repo_cache"
        clone_dir = tmp_path / "clones"
        monkeypatch.setenv("REPO_CACHE_DIR", str(cache_dir))
        real_init = rk.RepositoryKnowledge.__init__

        def init(self, *args, **kwargs):
            kwargs["clone_dir"] = str(clone_dir)
            real_init(self, *args, **kwargs)

        monkeypatch.setattr(rk.RepositoryKnowledge, "__init__", init)
        opened, closed, checkpoints = [], [], []
        real_knowledge = Storage.get_repo_knowledge
        real_close = Storage.close_all_connections

        async def knowledge(self):
            opened.append(self)
            return await real_knowledge(self)

        async def close(self, checkpoint=True):
            closed.append(self)
            checkpoints.append(checkpoint)
            return await real_close(self, checkpoint=checkpoint)

        monkeypatch.setattr(Storage, "get_repo_knowledge", knowledge)
        monkeypatch.setattr(Storage, "close_all_connections", close)
        out = await tools_mod.list_repository_symbols(
            "owner/priv", guild_id="1", user_id="42"
        )
        assert out.startswith("No symbols found")
        assert opened and all(any(s is o for s in closed) for o in opened)
        assert cache_dir.is_dir() and clone_dir.is_dir()
        # No close on the listing path (authorization included) forces a
        # database-wide WAL checkpoint (#132 review).
        assert checkpoints and not any(checkpoints)

    @pytest.mark.asyncio
    async def test_symbol_listing_closes_storage_on_an_error(self, db, monkeypatch):
        await _insert(db, private=False)
        closed, checkpoints = [], []
        real_close = Storage.close_all_connections

        async def boom(self):
            raise RuntimeError("knowledge unavailable")

        async def close(self, checkpoint=True):
            closed.append(self)
            checkpoints.append(checkpoint)
            return await real_close(self, checkpoint=checkpoint)

        monkeypatch.setattr(Storage, "get_repo_knowledge", boom)
        monkeypatch.setattr(Storage, "close_all_connections", close)
        with pytest.raises(ToolExecutionError, match="Failed to list symbols"):
            await tools_mod.list_repository_symbols("owner/priv", guild_id="1", user_id="42")
        assert len(closed) >= 2  # the authorization read's and the listing's
        assert not any(checkpoints)
