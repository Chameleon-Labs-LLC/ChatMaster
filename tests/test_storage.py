import sqlite3

import pytest

from app.storage import Storage


@pytest.mark.asyncio
async def test_set_and_get_location(tmp_path):
    db = tmp_path / "test.sqlite3"
    store = Storage(str(db))
    await store.init()

    await store.set_location(123, 42, "Paris")
    assert await store.get_location(123, 42) == "Paris"

    # Update existing user
    await store.set_location(123, 42, "Berlin")
    assert await store.get_location(123, 42) == "Berlin"

    # Locations are isolated per guild
    await store.set_location(123, 99, "Tokyo")
    assert await store.get_location(123, 42) == "Berlin"
    assert await store.get_location(123, 99) == "Tokyo"


@pytest.mark.asyncio
async def test_bind_and_list_boards(tmp_path):
    db = tmp_path / "test.sqlite3"
    store = Storage(str(db))
    await store.init()

    await store.bind_board(11)
    await store.bind_board(22)
    # Duplicate should not create another row
    await store.bind_board(11)

    ids = await store.list_boards()
    assert set(ids) == {11, 22}


@pytest.mark.asyncio
async def test_list_personalities_with_models(tmp_path):
    db = tmp_path / "test.sqlite3"
    store = Storage(str(db))
    await store.init()

    await store.create_personality(
        name="Claude", system_prompt="x", created_by=1, guild_id=42,
        model_override="anthropic/claude-opus-4-6",
    )
    await store.create_personality(
        name="Globalbot", system_prompt="x", created_by=1, guild_id=None,
    )
    await store.create_personality(
        name="OtherGuild", system_prompt="x", created_by=1, guild_id=99,
        model_override="gpt-4o",
    )
    gone_id = await store.create_personality(
        name="Gone", system_prompt="x", created_by=1, guild_id=42,
    )
    await store.delete_personality(gone_id, guild_id=42)

    rows = await store.list_personalities_with_models(guild_id=42)
    by_name = {r[1]: r for r in rows}
    # Guild 42 + global; excludes other guilds and soft-deleted
    assert set(by_name) == {"Claude", "Globalbot"}
    assert by_name["Claude"][3] == "anthropic/claude-opus-4-6"
    assert by_name["Globalbot"][3] is None
    assert isinstance(by_name["Claude"][0], int)
    assert by_name["Claude"][2] == "42"  # guild_id stored as TEXT

    # Global-only when no guild given (DMs)
    rows = await store.list_personalities_with_models(guild_id=None)
    assert {r[1] for r in rows} == {"Globalbot"}



# ---------------------------------------------------------------------------
# report visibility (public targets, report outcome, draft origin)
# ---------------------------------------------------------------------------

class TestReportVisibility:

    @pytest.fixture
    async def storage(self, tmp_path):
        s = Storage(str(tmp_path / "vis.sqlite3"))
        await s.init()
        return s

    @pytest.mark.asyncio
    async def test_migration_adds_visibility_columns(self, tmp_path):
        import aiosqlite

        path = str(tmp_path / "old.sqlite3")
        async with aiosqlite.connect(path) as db:
            await db.executescript(
                """
                CREATE TABLE reports (id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id TEXT,
                    user_id TEXT NOT NULL, category TEXT NOT NULL, title TEXT NOT NULL,
                    details TEXT, status TEXT NOT NULL DEFAULT 'open', duplicate_of INTEGER,
                    github_issue_url TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
                CREATE TABLE report_repos (id INTEGER PRIMARY KEY AUTOINCREMENT,
                    guild_id TEXT NOT NULL, name TEXT NOT NULL, repo TEXT NOT NULL,
                    categories TEXT NOT NULL, enabled INTEGER DEFAULT 1, created_at TEXT NOT NULL,
                    investigate INTEGER DEFAULT 1, UNIQUE(guild_id, name));
                CREATE TABLE report_drafts (id INTEGER PRIMARY KEY AUTOINCREMENT,
                    guild_id TEXT NOT NULL, user_id TEXT NOT NULL, channel_id TEXT, thread_id TEXT,
                    project TEXT, category TEXT, title TEXT, description TEXT, fields JSON,
                    attachments JSON DEFAULT '[]', contributors JSON DEFAULT '[]',
                    status TEXT DEFAULT 'active', messages_count INTEGER DEFAULT 0,
                    last_extraction JSON, missing_fields JSON,
                    created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
                INSERT INTO reports(guild_id, user_id, category, title, created_at, updated_at)
                    VALUES ('1', '2', 'error', 't', 'x', 'x');
                INSERT INTO report_repos(guild_id, name, repo, categories, created_at)
                    VALUES ('1', 'CM', 'o/r', '[]', 'x');
                INSERT INTO report_drafts(guild_id, user_id, created_at, updated_at)
                    VALUES ('1', '2', 'x', 'x');
                INSERT INTO report_drafts(guild_id, user_id, contributors, created_at, updated_at)
                    VALUES ('9', '2', '[{"display_name": "Bob"}]', 'x', 'x');
                """
            )
            await db.commit()
        s = Storage(path)
        await s.init()
        async with aiosqlite.connect(path) as db:
            async def cols(table):
                async with db.execute(f"PRAGMA table_info({table})") as cur:
                    return {r[1]: r for r in await cur.fetchall()}
            rr, rp, rd = await cols("report_repos"), await cols("reports"), await cols("report_drafts")
            assert "public" in rr and "private_repo" in rr
            assert "visibility" in rp and "visibility_reason" in rp
            assert "from_thread" in rd
            async with db.execute("SELECT public, private_repo FROM report_repos") as cur:
                assert await cur.fetchone() == (0, None)
            async with db.execute("SELECT visibility, visibility_reason FROM reports") as cur:
                assert await cur.fetchone() == (None, None)
            # Origin unknown for the plain old draft (NULL, read as from a
            # thread); the one with contributors came from /report from-thread.
            async with db.execute("SELECT from_thread FROM report_drafts ORDER BY id") as cur:
                assert await cur.fetchall() == [(None,), (1,)]
        assert (await s.get_report_draft(1))["from_thread"] is True
        assert (await s.get_report_draft(2))["from_thread"] is True
        new_id = await s.create_report_draft(guild_id=1, user_id=2)
        assert (await s.get_report_draft(new_id))["from_thread"] is False
        await s.close_all_connections()

    @pytest.mark.asyncio
    async def test_migrations_are_idempotent(self, tmp_path):
        path = str(tmp_path / "twice.sqlite3")
        await Storage(path).init()
        await Storage(path).init()

    @pytest.mark.asyncio
    async def test_repo_visibility_roundtrip(self, storage):
        await storage.add_report_repo(guild_id=1, name="CM", repo="o/pub", public=True, private_repo="o/priv")
        assert await storage.get_report_repo_visibility(1, "CM") == (True, "o/priv")

    @pytest.mark.asyncio
    async def test_repo_visibility_default(self, storage):
        await storage.add_report_repo(guild_id=1, name="CM", repo="o/r")
        assert await storage.get_report_repo_visibility(1, "CM") == (False, None)
        assert await storage.get_report_repo_visibility(1, "missing") == (False, None)

    @pytest.mark.asyncio
    async def test_re_adding_repo_keeps_visibility(self, storage):
        await storage.add_report_repo(guild_id=1, name="CM", repo="o/pub", public=True, private_repo="o/priv")
        await storage.add_report_repo(guild_id=1, name="CM", repo="o/pub", categories=["error"])
        assert await storage.get_report_repo_visibility(1, "CM") == (True, "o/priv")
        await storage.add_report_repo(guild_id=1, name="CM", repo="o/pub", public=False)
        assert await storage.get_report_repo_visibility(1, "CM") == (False, "o/priv")

    @pytest.mark.asyncio
    async def test_repo_visibility_is_guild_scoped(self, storage):
        await storage.add_report_repo(guild_id=1, name="CM", repo="o/pub", public=True, private_repo="o/priv")
        assert await storage.get_report_repo_visibility(2, "CM") == (False, None)

    @pytest.mark.asyncio
    async def test_list_report_target_rows_reads_every_target_at_once(self, storage):
        await storage.add_report_repo(
            guild_id=1, name="CM", repo="o/pub", categories=["error"], public=True, private_repo="o/priv",
        )
        await storage.update_report_repo(1, "CM", enabled=False)
        await storage.add_report_repo(guild_id=1, name="Plain", repo="o/r")
        await storage.add_report_repo(guild_id=2, name="Elsewhere", repo="o/pub", private_repo="o/p3")
        assert await storage.list_report_target_rows(1) == [
            ("CM", "o/pub", False, ["error"], True, "o/priv"),
            ("Plain", "o/r", True, ["error", "suggestion"], False, None),
        ]
        assert await storage.list_report_target_rows(3) == []  # guild-scoped

    @pytest.mark.asyncio
    async def test_list_report_target_rows_never_converts_wrongly_typed_values(self, storage):
        await storage.add_report_repo(guild_id=1, name="A", repo="o/a")
        await storage.add_report_repo(guild_id=1, name="B", repo="o/b")
        async with storage.get_connection() as db:
            await db.execute("UPDATE report_repos SET private_repo = ? WHERE name = 'A'", (b"o/p",))
            await db.execute("UPDATE report_repos SET public = 'false' WHERE name = 'B'")
            await db.commit()
        rows = {r[0]: r for r in await storage.list_report_target_rows(1)}
        assert rows["A"][5] == b"o/p" and rows["A"][4] is False
        assert rows["B"][4] == "false" and rows["B"][5] is None
        assert await storage.get_report_repo_visibility_or_none(1, "A") == (False, b"o/p")
        assert await storage.get_report_repo_visibility_or_none(1, "B") == ("false", None)
        assert await storage.report_repo_protected_anywhere("o/b") is True

    @pytest.mark.asyncio
    async def test_from_thread_backfill_is_idempotent_and_per_row(self, storage):
        thread_id = await storage.create_report_draft(guild_id=1, user_id=2)
        plain_id = await storage.create_report_draft(guild_id=1, user_id=2)
        async with storage.get_connection() as db:
            await db.execute(
                "UPDATE report_drafts SET contributors = '[{\"display_name\": \"Bob\"}]' WHERE id = ?",
                (thread_id,),
            )
            await db.commit()
        for _ in range(2):
            async with storage.get_connection() as db:
                await storage._migrate_report_drafts_from_thread(db)
            assert (await storage.get_report_draft(thread_id))["from_thread"] is True
            assert (await storage.get_report_draft(plain_id))["from_thread"] is False

    @pytest.mark.asyncio
    async def test_report_repo_protected_anywhere_answers_only_yes_or_no(self, storage):
        await storage.add_report_repo(guild_id=1, name="Plain", repo="org/plain")
        await storage.add_report_repo(guild_id=1, name="Blank", repo="org/blank", private_repo="   ")
        await storage.add_report_repo(guild_id=2, name="Pub", repo=" Org/Pub ", public=True, private_repo="o/p")
        await storage.add_report_repo(guild_id=3, name="Priv", repo="org/priv-only", private_repo="o/p2")
        assert await storage.report_repo_protected_anywhere("ORG/PUB") is True
        assert await storage.report_repo_protected_anywhere("org/priv-only") is True
        assert await storage.report_repo_protected_anywhere("org/plain") is False
        assert await storage.report_repo_protected_anywhere("org/blank") is False
        assert await storage.report_repo_protected_anywhere("org/none") is False
        assert await storage.report_repo_protected_anywhere("") is False

    @pytest.mark.asyncio
    async def test_tuples_stay_five_items(self, storage):
        await storage.add_report_repo(guild_id=1, name="CM", repo="o/r", public=True)
        assert len(await storage.get_report_repo(1, "CM")) == 5
        assert all(len(r) == 5 for r in await storage.list_report_repos(1))

    @pytest.mark.asyncio
    async def test_update_report_repo_sets_and_clears_private_repo(self, storage):
        await storage.add_report_repo(guild_id=1, name="CM", repo="o/pub")
        assert await storage.update_report_repo(1, "CM", public=True, private_repo="o/priv")
        assert await storage.get_report_repo_visibility(1, "CM") == (True, "o/priv")
        assert await storage.update_report_repo(1, "CM", clear_private_repo=True)
        assert await storage.get_report_repo_visibility(1, "CM") == (True, None)
        assert await storage.update_report_repo(1, "CM", public=False)
        assert await storage.get_report_repo_visibility(1, "CM") == (False, None)

    @pytest.mark.asyncio
    async def test_set_report_visibility(self, storage):
        rid = await storage.create_report(
            guild_id=1, user_id=2, category="error", title="t", details="d"
        )
        await storage.set_report_visibility(rid, "private", "model_flagged")
        async with storage.get_connection() as db:
            async with db.execute(
                "SELECT visibility, visibility_reason FROM reports WHERE id = ?", (rid,)
            ) as cur:
                assert await cur.fetchone() == ("private", "model_flagged")

    @pytest.mark.asyncio
    async def test_list_user_report_issue_urls(self, storage):
        a = await storage.create_report(guild_id=1, user_id=2, category="error", title="a", details=None)
        b = await storage.create_report(guild_id=1, user_id=2, category="error", title="b", details=None)
        await storage.create_report(guild_id=1, user_id=2, category="error", title="no url", details=None)
        c = await storage.create_report(guild_id=2, user_id=2, category="error", title="other guild", details=None)
        d = await storage.create_report(guild_id=1, user_id=3, category="error", title="other user", details=None)
        await storage.update_report_github_url(a, "https://github.com/o/r/issues/1")
        await storage.update_report_github_url(b, "https://github.com/o/r/issues/2")
        await storage.update_report_github_url(c, "https://github.com/o/r/issues/3")
        await storage.update_report_github_url(d, "https://github.com/o/r/issues/4")
        assert await storage.list_user_report_issue_urls(1, 2) == [
            "https://github.com/o/r/issues/1",
            "https://github.com/o/r/issues/2",
        ]

    @pytest.mark.asyncio
    async def test_draft_held_by_submit_is_found_only_on_request(self, storage):
        """#53: a message sent while Submit holds the draft still reaches it."""
        did = await storage.create_report_draft(guild_id=1, user_id=2, project="p")
        assert await storage.transition_draft_status(did, "active", "submitting")
        assert await storage.get_active_draft_for_user(1, 2) is None
        assert (await storage.get_active_draft_for_user(1, 2, include_submitting=True))["id"] == did
        assert (await storage.get_active_draft_for_user(1, 2, "p", include_submitting=True))["id"] == did
        assert await storage.get_active_draft_for_user(1, 3, include_submitting=True) is None
        assert await storage.get_active_draft_for_user(9, 2, include_submitting=True) is None
        # An active draft comes first.
        other = await storage.create_report_draft(guild_id=1, user_id=2, project="p")
        assert (await storage.get_active_draft_for_user(1, 2, include_submitting=True))["id"] == other

    @pytest.mark.asyncio
    async def test_draft_writes_can_be_tied_to_a_version(self, storage):
        """#53: a replayed edit lands only on the version it checked."""
        did = await storage.create_report_draft(guild_id=1, user_id=2)
        seen = (await storage.get_report_draft(did))["updated_at"]
        assert await storage.update_report_draft(did, title="Newer")  # a later correction
        assert not await storage.update_report_draft(did, title="Older", if_updated_at=seen)
        assert not await storage.add_draft_attachment(
            did, filename="a.png", url="u", discord_url="u", if_updated_at=seen,
        )
        draft = await storage.get_report_draft(did)
        assert draft["title"] == "Newer" and draft["attachments"] == []
        now = draft["updated_at"]
        assert await storage.add_draft_attachment(
            did, filename="a.png", url="u", discord_url="u", if_updated_at=now,
        )
        now = (await storage.get_report_draft(did))["updated_at"]
        assert await storage.update_report_draft(did, title="Latest", if_updated_at=now)

    @pytest.mark.asyncio
    async def test_draft_from_thread_flag(self, storage):
        did = await storage.create_report_draft(guild_id=1, user_id=2)
        assert (await storage.get_report_draft(did))["from_thread"] is False
        assert await storage.update_report_draft(did, from_thread=True)
        assert (await storage.get_report_draft(did))["from_thread"] is True
        assert (await storage.get_active_draft_for_user(1, 2))["from_thread"] is True
        assert (await storage.list_user_drafts(1, 2))[0]["from_thread"] is True


# --- adversarial pass (P): the visibility migrations fail loudly -----------------

_OLD_REPORT_SCHEMA = """
CREATE TABLE reports (id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id TEXT,
    user_id TEXT NOT NULL, category TEXT NOT NULL, title TEXT NOT NULL,
    details TEXT, status TEXT NOT NULL DEFAULT 'open', duplicate_of INTEGER,
    github_issue_url TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE report_repos (id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id TEXT NOT NULL, name TEXT NOT NULL, repo TEXT NOT NULL,
    categories TEXT NOT NULL, enabled INTEGER DEFAULT 1, created_at TEXT NOT NULL,
    investigate INTEGER DEFAULT 1, UNIQUE(guild_id, name));
CREATE TABLE report_drafts (id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id TEXT NOT NULL, user_id TEXT NOT NULL, channel_id TEXT, thread_id TEXT,
    project TEXT, category TEXT, title TEXT, description TEXT, fields JSON,
    attachments JSON DEFAULT '[]', contributors JSON DEFAULT '[]',
    status TEXT DEFAULT 'active', messages_count INTEGER DEFAULT 0,
    last_extraction JSON, missing_fields JSON,
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
INSERT INTO report_drafts(guild_id, user_id, contributors, created_at, updated_at)
    VALUES ('1', '2', '[{"display_name": "Bob"}]', 'x', 'x');
INSERT INTO report_drafts(guild_id, user_id, contributors, created_at, updated_at)
    VALUES ('9', '2', '[{"display_name": "Eve"}]', 'x', 'x');
"""


async def _old_db(path):
    import aiosqlite

    async with aiosqlite.connect(path) as db:
        await db.executescript(_OLD_REPORT_SCHEMA)
        await db.commit()


class _FailingDb:
    """A connection that raises on the statements ``fails`` picks."""

    def __init__(self, db, fails):
        self._db = db
        self._fails = fails
        self.rolled_back = False
        self.changes_before_failure = None

    def execute(self, sql, *args):
        if self._fails(sql, args):
            return self._fail()
        return self._db.execute(sql, *args)

    async def _fail(self):
        import sqlite3

        # Rows this connection changed before the injected failure.
        async with self._db.execute("SELECT total_changes()") as cur:
            self.changes_before_failure = (await cur.fetchone())[0]
        raise sqlite3.OperationalError("injected failure")

    async def commit(self):
        await self._db.commit()

    async def rollback(self):
        self.rolled_back = True
        await self._db.rollback()


async def _from_thread_values(path):
    import aiosqlite

    async with aiosqlite.connect(path) as db:
        async with db.execute("SELECT guild_id, from_thread FROM report_drafts ORDER BY id") as cur:
            return await cur.fetchall()


@pytest.mark.asyncio
async def test_init_fails_when_the_from_thread_backfill_fails(tmp_path, monkeypatch):
    import app.storage as storage_module

    path = str(tmp_path / "old.sqlite3")
    await _old_db(path)
    monkeypatch.setattr(storage_module, "_HAS_CONTRIBUTORS_SQL", "no_such_function(contributors)")
    with pytest.raises(Exception):
        await Storage(path).init()
    # The column may exist, but no draft was half backfilled.
    assert await _from_thread_values(path) == [("1", None), ("9", None)]


@pytest.mark.asyncio
async def test_a_failure_part_way_through_the_backfill_leaves_nothing_backfilled(tmp_path):
    import aiosqlite

    path = str(tmp_path / "part.sqlite3")
    await _old_db(path)
    async with aiosqlite.connect(path) as db:
        await db.execute("ALTER TABLE report_drafts ADD COLUMN from_thread INTEGER")
        await db.execute("UPDATE report_drafts SET from_thread = 0")
        await db.commit()
    storage = Storage(path)
    async with aiosqlite.connect(path) as raw:
        failing = _FailingDb(
            raw, lambda sql, args: sql.startswith("UPDATE report_drafts") and args and args[0] == ("9",),
        )
        with pytest.raises(sqlite3.OperationalError, match="injected failure"):
            await storage._migrate_report_drafts_from_thread(failing)
        assert failing.changes_before_failure == 1  # guild 1's draft was updated first
        assert failing.rolled_back
    assert await _from_thread_values(path) == [("1", 0), ("9", 0)]


@pytest.mark.asyncio
@pytest.mark.parametrize("migration", ["_migrate_report_repos_visibility", "_migrate_reports_visibility"])
async def test_a_failing_visibility_alter_raises(tmp_path, migration):
    import aiosqlite

    path = str(tmp_path / "alter.sqlite3")
    await _old_db(path)
    storage = Storage(path)
    async with aiosqlite.connect(path) as raw:
        failing = _FailingDb(raw, lambda sql, args: sql.lstrip().upper().startswith("ALTER"))
        with pytest.raises(sqlite3.OperationalError, match="injected failure"):
            await getattr(storage, migration)(failing)
        assert failing.rolled_back


# --- CodeRabbit round 1 (A4): conditional draft claim ----------------------------


@pytest.mark.asyncio
async def test_draft_claim_is_conditional_on_updated_at(tmp_path):
    storage = Storage(str(tmp_path / "claim.sqlite3"))
    await storage.init()
    try:
        draft_id = await storage.create_report_draft(
            guild_id=1, user_id=2, channel_id=3, project="P", category="error",
        )
        seen = (await storage.get_report_draft(draft_id))["updated_at"]
        # Every draft writer moves updated_at, even within one clock tick.
        await storage.add_draft_attachment(draft_id, filename="a.png", url="u", discord_url="u")
        after_attachment = (await storage.get_report_draft(draft_id))["updated_at"]
        assert after_attachment != seen
        await storage.update_report_draft(draft_id, title="T")
        after_title = (await storage.get_report_draft(draft_id))["updated_at"]
        assert after_title not in (seen, after_attachment)

        assert not await storage.claim_draft_if_unchanged(draft_id, seen)
        assert (await storage.get_report_draft(draft_id))["status"] == "active"
        assert await storage.claim_draft_if_unchanged(draft_id, after_title)
        assert (await storage.get_report_draft(draft_id))["status"] == "submitting"
        assert not await storage.claim_draft_if_unchanged(draft_id, after_title)
    finally:
        await storage.close_all_connections()


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["submitting", "submitted", "abandoned"])
async def test_draft_writers_refuse_a_draft_that_is_not_active(tmp_path, status):
    # Issue #14: an edit that lands after Submit claimed the draft would be
    # saved but never filed, so the writers refuse it and say so.
    storage = Storage(str(tmp_path / "late.sqlite3"))
    await storage.init()
    try:
        draft_id = await storage.create_report_draft(
            guild_id=1, user_id=2, channel_id=3, project="p", category="error",
        )
        assert await storage.update_report_draft(draft_id, title="T", fields={"a": 1})
        assert await storage.add_draft_attachment(draft_id, filename="a.png", url="u", discord_url="u")
        await storage.update_draft_status(draft_id, status)
        before = await storage.get_report_draft(draft_id)

        assert not await storage.update_report_draft(
            draft_id, title="late", fields={"b": 2}, increment_messages=True,
            contributors=[{"display_name": "Late"}],
        )
        assert not await storage.add_draft_attachment(
            draft_id, filename="late.png", url="u2", discord_url="u2",
        )
        after = await storage.get_report_draft(draft_id)
        assert after == before
        assert after["title"] == "T" and after["fields"] == {"a": 1}
        assert [a["filename"] for a in after["attachments"]] == ["a.png"]
    finally:
        await storage.close_all_connections()


@pytest.mark.asyncio
async def test_update_report_draft_saves_contributors_on_an_active_draft(tmp_path):
    storage = Storage(str(tmp_path / "contrib.sqlite3"))
    await storage.init()
    try:
        draft_id = await storage.create_report_draft(guild_id=1, user_id=2)
        people = [{"display_name": "Bob"}]
        assert await storage.update_report_draft(draft_id, from_thread=True, contributors=people)
        assert (await storage.get_report_draft(draft_id))["contributors"] == people
    finally:
        await storage.close_all_connections()


@pytest.mark.asyncio
async def test_a_closed_draft_is_created_filled_and_never_active(tmp_path):
    # The audit record of a report filed from chat: nobody can abandon or
    # claim it before its summary is written.
    storage = Storage(str(tmp_path / "closed.sqlite3"))
    await storage.init()
    try:
        draft_id = await storage.create_report_draft(
            guild_id=1, user_id=2, channel_id=3, project="p", category="error",
            title="T", description="D", closed=True,
        )
        draft = await storage.get_report_draft(draft_id)
        assert (draft["status"], draft["title"], draft["description"]) == ("submitted", "T", "D")
        assert draft["messages_count"] == 1
        assert await storage.get_active_draft_for_user(1, 2) is None
    finally:
        await storage.close_all_connections()


@pytest.mark.asyncio
async def test_a_draft_made_from_known_content_is_never_active_and_empty(tmp_path):
    # A seed text or a thread synthesis is stored by the insert itself, so a
    # Submit that claims the draft at once still finds its content.
    storage = Storage(str(tmp_path / "seeded.sqlite3"))
    await storage.init()
    try:
        people = [{"display_name": "A", "contribution_summary": "x"}]
        draft_id = await storage.create_report_draft(
            guild_id=1, user_id=2, channel_id=3, thread_id=4, project="p", category="error",
            title="T", description="D", fields={"steps": "s"}, contributors=people,
            from_thread=True, messages_count=1,
        )
        assert await storage.transition_draft_status(draft_id, "active", "submitting")
        draft = await storage.get_report_draft(draft_id)
        assert (draft["title"], draft["description"], draft["fields"]) == ("T", "D", {"steps": "s"})
        assert draft["contributors"] == people and draft["from_thread"] is True
        assert draft["messages_count"] == 1

        plain = await storage.get_report_draft(await storage.create_report_draft(guild_id=1, user_id=5))
        assert (plain["fields"], plain["contributors"], plain["from_thread"]) == ({}, [], False)
        assert plain["messages_count"] == 0 and plain["status"] == "active"
    finally:
        await storage.close_all_connections()


@pytest.mark.asyncio
async def test_bind_draft_thread_survives_a_submit_that_is_released(tmp_path):
    storage = Storage(str(tmp_path / "bind.sqlite3"))
    await storage.init()
    try:
        draft_id = await storage.create_report_draft(guild_id=1, user_id=2, channel_id=3)
        await storage.update_draft_status(draft_id, "submitting")
        assert await storage.bind_draft_thread(draft_id, 88)
        assert await storage.bind_draft_thread(draft_id, 77)  # the last write wins
        assert await storage.release_submitting_draft(draft_id)
        draft = await storage.get_report_draft(draft_id)
        assert (draft["status"], str(draft["thread_id"])) == ("active", "77")

        closed = await storage.create_report_draft(guild_id=1, user_id=5, channel_id=3)
        for status in ("submitted", "abandoned"):
            await storage.update_draft_status(closed, status)
            assert not await storage.bind_draft_thread(closed, 99)
    finally:
        await storage.close_all_connections()


@pytest.mark.asyncio
async def test_add_draft_attachment_reports_a_missing_draft(tmp_path):
    storage = Storage(str(tmp_path / "gone.sqlite3"))
    await storage.init()
    try:
        assert not await storage.add_draft_attachment(999, filename="a.png", url="u", discord_url="u")
    finally:
        await storage.close_all_connections()


@pytest.mark.asyncio
async def test_report_repo_named_elsewhere_can_count_only_unprotected_targets(tmp_path):
    storage = Storage(str(tmp_path / "named.sqlite3"))
    await storage.init()
    try:
        await storage.add_report_repo(guild_id=1, name="Mine", repo="o/r", categories=["error"])
        await storage.add_report_repo(
            guild_id=2, name="Theirs", repo=" O/R ", categories=["error"], private_repo="o/p",
        )
        assert await storage.report_repo_named_elsewhere("o/r", exclude_guild_id=1)
        assert not await storage.report_repo_named_elsewhere(
            "o/r", exclude_guild_id=1, unprotected_only=True,
        )
        await storage.add_report_repo(guild_id=3, name="Plain", repo="o/r", categories=["error"])
        assert await storage.report_repo_named_elsewhere(
            "o/r", exclude_guild_id=1, unprotected_only=True,
        )
        # Guild 1's own plain row counts from guild 3's view.
        assert await storage.report_repo_named_elsewhere(
            "o/r", exclude_guild_id=3, unprotected_only=True,
        )
    finally:
        await storage.close_all_connections()
