"""Tests for report issue caps and the per-repo investigation toggle (#88 parts 2-3)."""

import asyncio
from datetime import timedelta

import aiosqlite
import pytest

from app import github_issues
from app.github_issues import SKIP_AGENT_MARKER, GitHubIssueClient
from app.report_caps import (
    DEFAULT_GUILD_DAILY_CAP,
    DEFAULT_USER_DAILY_CAP,
    cap_hit_notice,
    create_capped_issue,
    get_report_caps,
    set_report_caps,
)
from app.storage import Storage
from app.time_utils import utcnow

GUILD = 111
OTHER_GUILD = 222


@pytest.fixture
async def store(tmp_path):
    s = Storage(str(tmp_path / "t.sqlite3"))
    await s.init()
    yield s
    await s.close_all_connections()


class FakeClient:
    """Stands in for GitHubIssueClient; records what create_issue received."""

    def __init__(self, repo="Org/Repo", url="https://github.com/Org/Repo/issues/1", exc=None,
                 outcome=None):
        self.repo = repo
        self.url = url
        self.exc = exc
        self.outcome = outcome or ("created" if url else "rejected")
        self.last_create_outcome = "not_sent"
        self.calls = []

    async def create_issue(self, **kwargs):
        self.calls.append(kwargs)
        self.last_create_outcome = "uncertain"
        if self.exc:
            raise self.exc
        self.last_create_outcome = self.outcome
        return self.url


def _issue_kwargs(**extra):
    kw = dict(
        title="t", body="b", category="error", reporter="u",
        reporter_display_name="U", reporter_user_id=1, server="S",
    )
    kw.update(extra)
    return kw


# -------------------- caps config --------------------

async def test_default_caps(store):
    assert await get_report_caps(store, GUILD) == (DEFAULT_USER_DAILY_CAP, DEFAULT_GUILD_DAILY_CAP)
    assert (DEFAULT_USER_DAILY_CAP, DEFAULT_GUILD_DAILY_CAP) == (5, 25)


async def test_set_caps_is_per_guild(store):
    await set_report_caps(store, GUILD, user_cap=2, guild_cap=10)
    assert await get_report_caps(store, GUILD) == (2, 10)
    assert await get_report_caps(store, OTHER_GUILD) == (5, 25)


async def test_set_one_cap_keeps_other(store):
    await set_report_caps(store, GUILD, guild_cap=40)
    assert await get_report_caps(store, GUILD) == (5, 40)


async def test_negative_cap_clamped_and_garbage_falls_back(store):
    await set_report_caps(store, GUILD, user_cap=-3)
    assert (await get_report_caps(store, GUILD))[0] == 0
    await store.set_setting(GUILD, "report_issue_cap_guild", "lots")
    assert (await get_report_caps(store, GUILD))[1] == DEFAULT_GUILD_DAILY_CAP


async def test_dm_has_user_cap_only(store):
    assert await get_report_caps(store, None) == (5, 0)


# -------------------- slot reservation --------------------

async def test_user_cap_blocks_after_limit(store):
    for _ in range(3):
        slot, full = await store.reserve_report_issue_slot(
            guild_id=GUILD, user_id=1, repo="o/r", user_cap=3, guild_cap=100)
        assert slot and full is None
    slot, full = await store.reserve_report_issue_slot(
        guild_id=GUILD, user_id=1, repo="o/r", user_cap=3, guild_cap=100)
    assert slot is None and full == "user"
    # Another user in the same guild is unaffected
    slot, full = await store.reserve_report_issue_slot(
        guild_id=GUILD, user_id=2, repo="o/r", user_cap=3, guild_cap=100)
    assert slot and full is None


async def test_guild_cap_blocks_all_users(store):
    for uid in range(4):
        slot, _ = await store.reserve_report_issue_slot(
            guild_id=GUILD, user_id=uid, repo="o/r", user_cap=5, guild_cap=4)
        assert slot
    slot, full = await store.reserve_report_issue_slot(
        guild_id=GUILD, user_id=99, repo="o/r", user_cap=5, guild_cap=4)
    assert slot is None and full == "guild"


async def test_caps_are_guild_isolated(store):
    for _ in range(2):
        await store.reserve_report_issue_slot(
            guild_id=GUILD, user_id=1, repo="o/r", user_cap=2, guild_cap=2)
    slot, full = await store.reserve_report_issue_slot(
        guild_id=OTHER_GUILD, user_id=1, repo="o/r", user_cap=2, guild_cap=2)
    assert slot and full is None


async def test_zero_cap_is_unlimited(store):
    for _ in range(30):
        slot, _ = await store.reserve_report_issue_slot(
            guild_id=GUILD, user_id=1, repo="o/r", user_cap=0, guild_cap=0)
        assert slot


async def test_old_rows_fall_out_of_window(store):
    old = (utcnow() - timedelta(hours=25)).isoformat()
    async with store.get_connection() as db:
        for _ in range(5):
            await db.execute(
                "INSERT INTO report_issue_log(guild_id, user_id, repo, issue_url, created_at) "
                "VALUES (?, ?, ?, ?, ?)", (str(GUILD), "1", "o/r", "u", old))
        await db.commit()
    slot, full = await store.reserve_report_issue_slot(
        guild_id=GUILD, user_id=1, repo="o/r", user_cap=5, guild_cap=25)
    assert slot and full is None
    assert await store.count_report_issues(GUILD, user_id=1) == 1


async def test_release_frees_slot(store):
    slot, _ = await store.reserve_report_issue_slot(
        guild_id=GUILD, user_id=1, repo="o/r", user_cap=1, guild_cap=10)
    await store.release_report_issue_slot(slot)
    slot2, full = await store.reserve_report_issue_slot(
        guild_id=GUILD, user_id=1, repo="o/r", user_cap=1, guild_cap=10)
    assert slot2 and full is None


async def test_release_never_deletes_completed_slot(store):
    slot, _ = await store.reserve_report_issue_slot(
        guild_id=GUILD, user_id=1, repo="o/r", user_cap=5, guild_cap=10)
    await store.complete_report_issue_slot(slot, "https://x/1")
    await store.release_report_issue_slot(slot)
    assert await store.count_report_issues(GUILD) == 1


async def test_concurrent_reservations_respect_cap(store):
    results = await asyncio.gather(*[
        store.reserve_report_issue_slot(
            guild_id=GUILD, user_id=1, repo="o/r", user_cap=3, guild_cap=100)
        for _ in range(10)
    ])
    granted = [s for s, _ in results if s]
    assert len(granted) == 3


# -------------------- investigate toggle --------------------

async def test_investigate_defaults_on(store):
    await store.add_report_repo(guild_id=GUILD, name="Proj", repo="Org/Proj")
    assert await store.is_report_repo_investigable(GUILD, "Org/Proj") is True
    assert await store.list_report_repos_not_investigable(GUILD) == set()


async def test_investigate_toggle_is_guild_scoped(store):
    await store.add_report_repo(guild_id=GUILD, name="Proj", repo="Org/Proj")
    await store.add_report_repo(guild_id=OTHER_GUILD, name="Proj", repo="Org/Proj")
    assert await store.update_report_repo(GUILD, "Proj", investigate=False)
    assert await store.is_report_repo_investigable(GUILD, "org/proj") is False
    assert await store.is_report_repo_investigable(OTHER_GUILD, "Org/Proj") is True
    assert await store.list_report_repos_not_investigable(GUILD) == {"Proj"}


async def test_shared_repo_names_all_listed_when_off(store):
    await store.add_report_repo(guild_id=GUILD, name="App", repo="Org/Repo")
    await store.add_report_repo(guild_id=GUILD, name="App Bugs", repo="org/repo")
    await store.add_report_repo(guild_id=GUILD, name="Other", repo="Org/Other")
    await store.update_report_repo(GUILD, "App", investigate=False)
    assert await store.list_report_repos_not_investigable(GUILD) == {"App", "App Bugs"}


async def test_unregistered_repo_is_investigable(store):
    assert await store.is_report_repo_investigable(GUILD, "Org/Legacy") is True
    assert await store.is_report_repo_investigable(None, "Org/Legacy") is True


async def test_list_report_repos_shape_unchanged(store):
    await store.add_report_repo(guild_id=GUILD, name="Proj", repo="Org/Proj")
    await store.update_report_repo(GUILD, "Proj", investigate=False)
    (row,) = await store.list_report_repos(GUILD)
    assert len(row) == 5


async def test_migration_adds_investigate_column(tmp_path):
    path = str(tmp_path / "old.sqlite3")
    async with aiosqlite.connect(path) as db:
        await db.execute(
            """CREATE TABLE report_repos (
                id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id TEXT NOT NULL,
                name TEXT NOT NULL, repo TEXT NOT NULL, categories TEXT NOT NULL,
                enabled INTEGER DEFAULT 1, created_at TEXT NOT NULL,
                UNIQUE(guild_id, name))""")
        await db.execute(
            "INSERT INTO report_repos(guild_id, name, repo, categories, created_at) "
            "VALUES ('111', 'Proj', 'Org/Proj', '[\"error\"]', '2026-01-01')")
        await db.commit()
    s = Storage(path)
    await s.init()
    try:
        assert await s.is_report_repo_investigable(GUILD, "Org/Proj") is True
        assert await s.update_report_repo(GUILD, "Proj", investigate=False)
        assert await s.is_report_repo_investigable(GUILD, "Org/Proj") is False
    finally:
        await s.close_all_connections()


# -------------------- create_capped_issue --------------------

async def test_create_capped_issue_files_and_records(store):
    client = FakeClient()
    url, notice = await create_capped_issue(
        store, client, guild_id=GUILD, user_id=1, **_issue_kwargs())
    assert url == client.url and notice is None
    assert client.calls[0]["skip_agent"] is False
    assert client.calls[0]["title"] == "t"
    assert await store.count_report_issues(GUILD, user_id=1) == 1


async def test_create_capped_issue_adds_skip_agent_when_off(store):
    await store.add_report_repo(guild_id=GUILD, name="Proj", repo="Org/Repo")
    await store.update_report_repo(GUILD, "Proj", investigate=False)
    client = FakeClient()
    await create_capped_issue(store, client, guild_id=GUILD, user_id=1, **_issue_kwargs())
    assert client.calls[0]["skip_agent"] is True


async def test_cap_hit_returns_notice_without_calling_github(store):
    await set_report_caps(store, GUILD, user_cap=1)
    client = FakeClient()
    await create_capped_issue(store, client, guild_id=GUILD, user_id=1, **_issue_kwargs())
    url, notice = await create_capped_issue(
        store, client, guild_id=GUILD, user_id=1, **_issue_kwargs())
    assert url is None
    assert notice == cap_hit_notice("user", 1, 25)
    assert "report alerts" in notice
    assert "saved" in notice
    assert len(client.calls) == 1


async def test_guild_cap_notice(store):
    await set_report_caps(store, GUILD, user_cap=5, guild_cap=1)
    await create_capped_issue(store, FakeClient(), guild_id=GUILD, user_id=1, **_issue_kwargs())
    _, notice = await create_capped_issue(
        store, FakeClient(), guild_id=GUILD, user_id=2, **_issue_kwargs())
    assert "this server" in notice


async def test_failed_issue_does_not_use_quota(store):
    await set_report_caps(store, GUILD, user_cap=1)
    url, notice = await create_capped_issue(
        store, FakeClient(url=None), guild_id=GUILD, user_id=1, **_issue_kwargs())
    assert url is None and notice is None
    assert await store.count_report_issues(GUILD) == 0
    url, _ = await create_capped_issue(
        store, FakeClient(), guild_id=GUILD, user_id=1, **_issue_kwargs())
    assert url


async def test_exception_during_send_keeps_slot_and_propagates(store):
    # The request may have reached GitHub, so the slot is not given back
    with pytest.raises(RuntimeError):
        await create_capped_issue(
            store, FakeClient(exc=RuntimeError("boom")), guild_id=GUILD, user_id=1,
            **_issue_kwargs())
    assert await store.count_report_issues(GUILD) == 1


async def test_dm_reports_are_capped_too(store):
    for _ in range(DEFAULT_USER_DAILY_CAP):
        url, _ = await create_capped_issue(
            store, FakeClient(), guild_id=None, user_id=1, **_issue_kwargs())
        assert url
    url, notice = await create_capped_issue(
        store, FakeClient(), guild_id=None, user_id=1, **_issue_kwargs())
    assert url is None and notice


# -------------------- GitHub issue body --------------------

class _Resp:
    status = 201

    async def json(self):
        return {"html_url": "https://github.com/o/r/issues/7", "number": 7}

    async def text(self):
        return ""

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


class _Session:
    sent = []

    def __init__(self, *a, **k):
        pass

    def post(self, url, json=None, headers=None):
        _Session.sent.append(json)
        return _Resp()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


@pytest.mark.parametrize("skip", [True, False])
async def test_issue_body_skip_agent_marker(monkeypatch, skip):
    _Session.sent = []
    monkeypatch.setattr(github_issues.aiohttp, "ClientSession", _Session)
    client = GitHubIssueClient(repo="o/r", token="t")
    url = await client.create_issue(skip_agent=skip, **_issue_kwargs())
    assert url == "https://github.com/o/r/issues/7"
    assert (SKIP_AGENT_MARKER in _Session.sent[0]["body"]) is skip


async def test_uncertain_result_keeps_slot(store):
    await set_report_caps(store, GUILD, user_cap=1)
    url, notice = await create_capped_issue(
        store, FakeClient(url=None, outcome="uncertain"), guild_id=GUILD, user_id=1,
        **_issue_kwargs())
    assert url is None and notice is None
    # GitHub may have created it, so the slot still counts
    assert await store.count_report_issues(GUILD) == 1
    _, notice = await create_capped_issue(
        store, FakeClient(), guild_id=GUILD, user_id=1, **_issue_kwargs())
    assert notice


async def test_lookup_failure_before_send_releases_slot(store, monkeypatch):
    async def boom(*a, **k):
        raise RuntimeError("db")
    monkeypatch.setattr(store, "is_report_repo_investigable", boom)
    client = FakeClient()
    with pytest.raises(RuntimeError):
        await create_capped_issue(store, client, guild_id=GUILD, user_id=1, **_issue_kwargs())
    assert client.calls == []
    assert await store.count_report_issues(GUILD) == 0


async def test_completion_write_failure_still_returns_url(store, monkeypatch):
    async def boom(*a, **k):
        raise RuntimeError("db")
    monkeypatch.setattr(store, "complete_report_issue_slot", boom)
    client = FakeClient()
    url, notice = await create_capped_issue(
        store, client, guild_id=GUILD, user_id=1, **_issue_kwargs())
    assert url == client.url and notice is None


class _Resp4xx(_Resp):
    status = 422


class _Session4xx(_Session):
    def post(self, url, json=None, headers=None):
        return _Resp4xx()


class _SessionBadBody(_Session):
    def post(self, url, json=None, headers=None):
        class R(_Resp):
            async def json(self):
                raise ValueError("truncated body")
        return R()


class _SessionBodyTimeout(_Session):
    def post(self, url, json=None, headers=None):
        class R(_Resp):
            async def json(self):
                raise asyncio.TimeoutError()
        return R()


class _SessionNoLink(_Session):
    def post(self, url, json=None, headers=None):
        class R(_Resp):
            async def json(self):
                return {"number": 7}
        return R()


def _session_with_link(link):
    class _SessionLink(_Session):
        def post(self, url, json=None, headers=None):
            class R(_Resp):
                async def json(self):
                    return {"html_url": link, "number": 7}
            return R()
    return _SessionLink


class _Session5xx(_Session):
    def post(self, url, json=None, headers=None):
        class R(_Resp):
            status = 502
        return R()


@pytest.mark.parametrize("session,outcome,url", [
    (_Session, "created", "https://github.com/o/r/issues/7"),
    (_Session4xx, "rejected", None),
    # A 201 means the issue exists, whatever happens to the body (issue 15).
    (_SessionBadBody, "created_no_link", None),
    (_SessionBodyTimeout, "created_no_link", None),
    (_SessionNoLink, "created_no_link", None),
    # A link nobody can use is no link: blank, not a web address, not text.
    (_session_with_link("   "), "created_no_link", None),
    (_session_with_link("issues/7"), "created_no_link", None),
    (_session_with_link(7), "created_no_link", None),
    (_session_with_link("https://"), "created_no_link", None),
    (_session_with_link("https:///o/r/issues/7"), "created_no_link", None),
    (_session_with_link("ftp://github.com/o/r/issues/7"), "created_no_link", None),
    (_session_with_link("https://[bad"), "created_no_link", None),
    (_session_with_link(" https://github.com/o/r/issues/7 "), "created", "https://github.com/o/r/issues/7"),
    (_Session5xx, "uncertain", None),
])
async def test_client_records_create_outcome(monkeypatch, session, outcome, url):
    monkeypatch.setattr(github_issues.aiohttp, "ClientSession", session)
    client = GitHubIssueClient(repo="o/r", token="t")
    assert await client.create_issue(**_issue_kwargs()) == url
    assert client.last_create_outcome == outcome


async def test_capped_report_keeps_full_body_in_details(store):
    from app.report_caps import CAPPED_DETAILS_PREFIX
    await set_report_caps(store, GUILD, user_cap=1)
    await create_capped_issue(store, FakeClient(), guild_id=GUILD, user_id=1, **_issue_kwargs())
    rid = await store.create_report(guild_id=GUILD, user_id=1, category="error", title="t", details="d")
    body = "### Steps\n1. x\n### Attachments\n- s3://bucket/a.png"
    url, notice = await create_capped_issue(
        store, FakeClient(), guild_id=GUILD, user_id=1, report_id=rid, **_issue_kwargs(body=body))
    assert url is None and notice
    async with store.get_connection() as db:
        async with db.execute("SELECT details FROM reports WHERE id = ?", (rid,)) as cur:
            row = await cur.fetchone()
    assert row[0] == CAPPED_DETAILS_PREFIX + body


async def test_details_untouched_when_issue_filed(store):
    rid = await store.create_report(guild_id=GUILD, user_id=1, category="error", title="t", details="d")
    await create_capped_issue(store, FakeClient(), guild_id=GUILD, user_id=1, report_id=rid, **_issue_kwargs())
    async with store.get_connection() as db:
        async with db.execute("SELECT details FROM reports WHERE id = ?", (rid,)) as cur:
            assert (await cur.fetchone())[0] == "d"


async def test_capped_details_write_failure_propagates(store, monkeypatch):
    await set_report_caps(store, GUILD, user_cap=1)
    await create_capped_issue(store, FakeClient(), guild_id=GUILD, user_id=1, **_issue_kwargs())

    async def boom(*a, **k):
        raise RuntimeError("db")
    monkeypatch.setattr(store, "update_report_details", boom)
    with pytest.raises(RuntimeError):
        await create_capped_issue(
            store, FakeClient(), guild_id=GUILD, user_id=1, report_id=5, **_issue_kwargs())
    assert await store.count_report_issues(GUILD) == 1



async def test_shared_client_outcomes_do_not_cross(store, monkeypatch):
    """An unreadable 201 must keep its slot even if a concurrent 4xx finishes
    on the same client object while it is in flight."""
    gate = asyncio.Event()

    class Shared:
        repo = "Org/Repo"
        last_create_outcome = "not_sent"

        async def create_issue(self, **kw):
            self.last_create_outcome = "uncertain"
            if kw["title"] == "slow":
                await gate.wait()          # 201 arrived, body read fails later
                return None
            self.last_create_outcome = "rejected"   # fast 4xx
            gate.set()
            return None

    shared = Shared()
    await asyncio.gather(
        create_capped_issue(store, shared, guild_id=GUILD, user_id=1, **_issue_kwargs(title="slow")),
        create_capped_issue(store, shared, guild_id=GUILD, user_id=2, **_issue_kwargs(title="fast")),
    )
    assert await store.count_report_issues(GUILD, user_id=1) == 1   # uncertain kept
    assert await store.count_report_issues(GUILD, user_id=2) == 0   # rejected released


async def test_capped_details_missing_report_raises(store):
    await set_report_caps(store, GUILD, user_cap=1)
    await create_capped_issue(store, FakeClient(), guild_id=GUILD, user_id=1, **_issue_kwargs())
    with pytest.raises(RuntimeError):
        await create_capped_issue(
            store, FakeClient(), guild_id=GUILD, user_id=1, report_id=99999, **_issue_kwargs())


async def test_dm_notice_does_not_promise_admins(store):
    for _ in range(DEFAULT_USER_DAILY_CAP):
        await create_capped_issue(store, FakeClient(), guild_id=None, user_id=1, **_issue_kwargs())
    _, notice = await create_capped_issue(
        store, FakeClient(), guild_id=None, user_id=1, **_issue_kwargs())
    assert notice and "admins" not in notice


async def test_dm_users_do_not_share_a_pool(store):
    for uid in range(30):
        url, notice = await create_capped_issue(
            store, FakeClient(), guild_id=None, user_id=uid, **_issue_kwargs())
        assert url and notice is None


async def test_window_counts_from_filing_time(store):
    slot, _ = await store.reserve_report_issue_slot(
        guild_id=GUILD, user_id=1, repo="o/r", user_cap=5, guild_cap=25)
    old = (utcnow() - timedelta(hours=30)).isoformat()
    async with store.get_connection() as db:
        await db.execute("UPDATE report_issue_log SET created_at = ? WHERE id = ?", (old, slot))
        await db.commit()
    await store.complete_report_issue_slot(slot, "https://x/1")
    assert await store.count_report_issues(GUILD) == 1


async def test_create_issue_body_unchanged_without_redacted(monkeypatch):
    """Guards 'byte for byte': the default body is exactly today's template."""
    _Session.sent = []
    monkeypatch.setattr(github_issues.aiohttp, "ClientSession", _Session)
    client = GitHubIssueClient(repo="o/r", token="t")
    await client.create_issue(
        title="Crash", body="It broke.", category="error", reporter="alice",
        reporter_display_name="Alice A", reporter_user_id=42, server="Guild One",
    )
    expected = (
        "## Discord Report by Alice A (42)\n\n"
        "**Reporter**: alice\n"
        "**Category**: Error\n"
        "**Server**: Guild One\n\n"
        "### Details\n\n"
        "It broke.\n\n"
        "---\n"
        "*Auto-created via ChatMaster `/report` command*\n"
    )
    assert _Session.sent[0]["body"] == expected
    await client.create_issue(
        title="Crash", body="It broke.", category="error", reporter="alice",
        reporter_display_name="Alice A", reporter_user_id=42, server="Guild One",
        skip_agent=True,
    )
    assert _Session.sent[1]["body"] == expected + f"\n{SKIP_AGENT_MARKER}\n"


# --- adversarial pass (V3): a cancel during slot reservation never leaks it -----


async def test_cancel_during_slot_reservation_releases_the_slot(store, monkeypatch):
    real_reserve = store.reserve_report_issue_slot
    entered = asyncio.Event()
    proceed = asyncio.Event()
    reserved = asyncio.Event()
    slots: list = []

    async def slow_reserve(**kwargs):
        # Like aiosqlite: the work runs elsewhere (its thread) and finishes
        # even when the awaiting caller is cancelled.
        answer = asyncio.get_running_loop().create_future()

        async def worker():
            await proceed.wait()
            result = await real_reserve(**kwargs)
            slots.append(result[0])
            reserved.set()
            if not answer.cancelled():
                answer.set_result(result)

        asyncio.ensure_future(worker())
        entered.set()
        return await answer

    monkeypatch.setattr(store, "reserve_report_issue_slot", slow_reserve)
    client = FakeClient()
    task = asyncio.ensure_future(create_capped_issue(
        store, client, guild_id=GUILD, user_id=1,
        title="t", body="b", category="error", reporter="r",
        reporter_display_name="R", reporter_user_id=1, server="s",
    ))
    await asyncio.wait_for(entered.wait(), 5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 5)
    proceed.set()
    # The reservation really took a slot (after the cancel) ...
    await asyncio.wait_for(reserved.wait(), 5)
    assert slots and slots[0] is not None
    # ... and the clean-up released it.
    async def released():
        while await store.count_report_issues(GUILD) != 0:
            await asyncio.sleep(0.01)

    await asyncio.wait_for(released(), 5)
    assert client.calls == []


async def test_create_capped_issue_reports_the_github_outcome(store):
    client = FakeClient()
    outcome: dict = {}
    url, _ = await create_capped_issue(
        store, client, guild_id=GUILD, user_id=1, outcome=outcome,
        title="t", body="b", category="error", reporter="r",
        reporter_display_name="R", reporter_user_id=1, server="s",
    )
    # CodeRabbit round 1: "sending" marks that the POST was sent.
    assert outcome == {"sending": True, "outcome": "created", "url": url}
