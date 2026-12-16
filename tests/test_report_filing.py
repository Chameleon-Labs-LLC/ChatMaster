"""Tests for filing a report in the public or the private repository."""

import logging

import pytest

from app import github_issues
from app.github_issues import SKIP_AGENT_MARKER
from app.report_caps import set_report_caps
from app.report_filing import FilingResult, file_report_issue
from app.report_visibility import ReportTarget
from app.storage import Storage

GUILD = 111
PUBLIC = "Org/Public"
PRIVATE = "Org/Private"
SERVER_NAME = "Secret Guild Name"
REPORTER = "alice_the_reporter"


@pytest.fixture
async def store(tmp_path):
    s = Storage(str(tmp_path / "t.sqlite3"))
    await s.init()
    yield s
    await s.close_all_connections()


class _Resp:
    def __init__(self, status, data):
        self.status = status
        self._data = data

    async def json(self):
        return self._data

    async def text(self):
        return ""

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


def make_session(visibility_status=200, private_flag=True):
    """A fake aiohttp.ClientSession class with its own record of requests."""

    class Session:
        posts = []
        gets = []

        def __init__(self, *a, **k):
            pass

        def post(self, url, json=None, headers=None):
            Session.posts.append((url, json))
            return _Resp(201, {"html_url": f"https://github.com/{url.split('/repos/')[1].rsplit('/issues', 1)[0]}/issues/9", "number": 9})

        def get(self, url, headers=None):
            Session.gets.append(url)
            if url.endswith(PRIVATE) and visibility_status != 200:
                return _Resp(visibility_status, {})
            return _Resp(200, {"private": private_flag})

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

    return Session


@pytest.fixture(autouse=True)
def _token(monkeypatch):
    monkeypatch.setattr(github_issues, "resolve_github_token", lambda repo: "t")


def _kwargs(**extra):
    kw = dict(
        title="Private title", body="Full private details", category="error",
        reporter=REPORTER, reporter_display_name="Alice Full", reporter_user_id=42,
        server=SERVER_NAME, extra_labels=None,
    )
    kw.update(extra)
    return kw


async def _file(store, target, visibility, reason="r", report_id=7, **over):
    args = dict(
        target=target, visibility=visibility, reason=reason, guild_id=GUILD, user_id=1,
        report_id=report_id, private_issue_kwargs=_kwargs(),
        public_title="Public title", public_body="## Report #7\n\nRedacted text\n",
        category="error", extra_labels=["security"],
    )
    args.update(over)
    return await file_report_issue(store, **args)


class Recorder:
    def __init__(self):
        self.calls = []

    async def __call__(self, report_id, visibility, reason):
        self.calls.append((report_id, visibility, reason))


@pytest.fixture
def recorded(store, monkeypatch):
    rec = Recorder()
    monkeypatch.setattr(store, "set_report_visibility", rec)
    return rec


PUB_TARGET = ReportTarget(repo=PUBLIC, public=True, private_repo=PRIVATE)
PRIV_TARGET = ReportTarget(repo=PRIVATE, public=False, private_repo=None)


async def test_public_filing_uses_redacted_body_and_skip_agent(store, monkeypatch, recorded):
    S = make_session()
    monkeypatch.setattr(github_issues.aiohttp, "ClientSession", S)
    res = await _file(store, PUB_TARGET, "public")
    assert isinstance(res, FilingResult)
    assert res.filed_in == "public" and res.url
    (url, payload), = S.posts
    assert url.endswith(f"/repos/{PUBLIC}/issues")
    assert payload["body"] == "## Report #7\n\nRedacted text\n" + f"\n{SKIP_AGENT_MARKER}\n"
    assert "Reporter" not in payload["body"] and SERVER_NAME not in payload["body"]
    assert REPORTER not in payload["body"] and "Alice Full" not in payload["body"]
    assert "security" in payload["labels"]
    assert payload["title"] == "[Error] Public title"


async def test_private_filing_on_public_target_goes_to_private_repo(store, monkeypatch, recorded):
    S = make_session()
    monkeypatch.setattr(github_issues.aiohttp, "ClientSession", S)
    res = await _file(store, PUB_TARGET, "private")
    assert res.filed_in == "private" and res.client.repo == PRIVATE
    (url, payload), = S.posts
    assert url.endswith(f"/repos/{PRIVATE}/issues")
    assert "Alice Full" in payload["body"] and SERVER_NAME in payload["body"]
    assert S.gets and S.gets[0].endswith(f"/repos/{PRIVATE}")


async def test_private_repo_that_is_public_files_nothing(store, monkeypatch, recorded, caplog):
    S = make_session(private_flag=False)
    monkeypatch.setattr(github_issues.aiohttp, "ClientSession", S)
    with caplog.at_level(logging.ERROR):
        res = await _file(store, PUB_TARGET, "private")
    assert res == FilingResult(url=None, cap_notice=None, filed_in="none", client=None)
    assert S.posts == []
    assert recorded.calls == [(7, "private", "private_repo_unsafe")]
    errors = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert errors and PRIVATE in errors[0].getMessage()
    assert "Full private details" not in caplog.text


async def test_internal_private_repo_files_nothing(store, monkeypatch, recorded, caplog):
    class S(make_session()):
        def get(self, url, headers=None):
            S.gets.append(url)
            return _Resp(200, {"private": True, "visibility": "internal"})

    monkeypatch.setattr(github_issues.aiohttp, "ClientSession", S)
    with caplog.at_level(logging.ERROR):
        res = await _file(store, PUB_TARGET, "private")
    assert res.filed_in == "none" and res.url is None
    assert S.posts == []
    assert recorded.calls == [(7, "private", "private_repo_unsafe")]
    assert "internal" in caplog.text


async def test_private_repo_unknown_files_nothing(store, monkeypatch, recorded):
    S = make_session(visibility_status=500)
    monkeypatch.setattr(github_issues.aiohttp, "ClientSession", S)
    res = await _file(store, PUB_TARGET, "private")
    assert res.filed_in == "none" and res.url is None and res.client is None
    assert S.posts == []
    assert recorded.calls == [(7, "private", "private_repo_unsafe")]


async def test_private_filing_inherits_target_investigate(store, monkeypatch, recorded):
    S = make_session()
    monkeypatch.setattr(github_issues.aiohttp, "ClientSession", S)

    async def lookup(guild_id, repo):
        return repo != PUBLIC  # target row has investigate=0; the private repo has no row

    monkeypatch.setattr(store, "is_report_repo_investigable", lookup)
    await _file(store, PUB_TARGET, "private")
    assert SKIP_AGENT_MARKER in S.posts[0][1]["body"]


async def test_private_target_is_unchanged(store, monkeypatch, recorded):
    S = make_session()
    monkeypatch.setattr(github_issues.aiohttp, "ClientSession", S)
    seen = []

    async def lookup(guild_id, repo):
        seen.append(repo)
        return True

    monkeypatch.setattr(store, "is_report_repo_investigable", lookup)
    res = await _file(store, PRIV_TARGET, "private")
    assert res.filed_in == "private" and res.client.repo == PRIVATE
    assert seen == [PRIVATE]
    assert S.gets == []  # no extra visibility check for a private-only target
    (url, payload), = S.posts
    assert url.endswith(f"/repos/{PRIVATE}/issues")
    assert SKIP_AGENT_MARKER not in payload["body"]
    assert "Alice Full" in payload["body"]


async def test_public_visibility_on_private_target_raises(store, monkeypatch, recorded):
    S = make_session()
    monkeypatch.setattr(github_issues.aiohttp, "ClientSession", S)
    with pytest.raises(ValueError):
        await _file(store, PRIV_TARGET, "public")
    assert S.posts == [] and recorded.calls == []


async def test_visibility_recorded(store, monkeypatch, recorded):
    monkeypatch.setattr(github_issues.aiohttp, "ClientSession", make_session())
    await _file(store, PUB_TARGET, "public", reason="clean", report_id=11)
    await _file(store, PUB_TARGET, "private", reason="personal_data", report_id=12)
    assert recorded.calls == [(11, "public", "clean"), (12, "private", "personal_data")]


async def test_visibility_record_failure_still_returns_result(store, monkeypatch):
    monkeypatch.setattr(github_issues.aiohttp, "ClientSession", make_session())

    async def boom(*a):
        raise RuntimeError("db down")

    monkeypatch.setattr(store, "set_report_visibility", boom)
    res = await _file(store, PUB_TARGET, "public")
    assert res.filed_in == "public" and res.url


async def test_cap_hit_returns_notice_and_files_nothing(store, monkeypatch, recorded):
    S = make_session()
    monkeypatch.setattr(github_issues.aiohttp, "ClientSession", S)
    await set_report_caps(store, GUILD, user_cap=1)
    first = await _file(store, PUB_TARGET, "public")
    assert first.url
    rid = await store.create_report(
        guild_id=GUILD, user_id=1, category="error", title="t", details="orig",
    )
    res = await _file(store, PUB_TARGET, "public", report_id=rid)
    assert res.url is None and res.cap_notice and res.filed_in == "none"
    assert len(S.posts) == 1
    assert recorded.calls[-1] == (rid, "public", "r")


@pytest.mark.parametrize("status,data,expected", [
    (200, {"private": False}, "public"),
    (200, {"private": True}, "private"),
    (200, {}, "unknown"),
    (200, {"private": "no"}, "unknown"),
    (404, {}, "unknown"),
    # CodeRabbit round 1: GitHub's visibility field wins over the boolean;
    # an internal repository (private: true) is not private.
    (200, {"private": True, "visibility": "internal"}, "internal"),
    (200, {"private": True, "visibility": "private"}, "private"),
    (200, {"private": False, "visibility": "public"}, "public"),
    (200, {"private": True, "visibility": "something-new"}, "unknown"),
    # CodeRabbit round 2: a present but null visibility is not understood.
    (200, {"private": True, "visibility": None}, "unknown"),
])
async def test_repo_visibility_outcomes(monkeypatch, status, data, expected):
    class S(make_session()):
        def get(self, url, headers=None):
            return _Resp(status, data)

    monkeypatch.setattr(github_issues.aiohttp, "ClientSession", S)
    client = github_issues.GitHubIssueClient(repo=PRIVATE)
    assert await client.repo_visibility() == expected
    assert await client.is_public_repo() is (expected == "public")


async def test_repo_visibility_exception_and_unconfigured(monkeypatch):
    class S(make_session()):
        def get(self, url, headers=None):
            raise OSError("down")

    monkeypatch.setattr(github_issues.aiohttp, "ClientSession", S)
    assert await github_issues.GitHubIssueClient(repo=PRIVATE).repo_visibility() == "unknown"
    monkeypatch.setattr(github_issues, "resolve_github_token", lambda repo: None)
    assert await github_issues.GitHubIssueClient(repo=PRIVATE).repo_visibility() == "unknown"


async def test_public_cap_hit_keeps_full_text_on_report(store, monkeypatch):
    from app.report_caps import CAPPED_DETAILS_PREFIX

    S = make_session()
    monkeypatch.setattr(github_issues.aiohttp, "ClientSession", S)
    await set_report_caps(store, GUILD, user_cap=1)
    await _file(store, PUB_TARGET, "public", report_id=100)  # uses the slot
    rid = await store.create_report(
        guild_id=GUILD, user_id=1, category="error", title="t", details="orig",
    )
    res = await _file(store, PUB_TARGET, "public", report_id=rid)
    assert res.url is None and res.cap_notice
    details = (await store.get_report(rid))[5]
    assert details == CAPPED_DETAILS_PREFIX + "Full private details"
    assert "Redacted text" not in details
    assert len(S.posts) == 1


async def test_public_cap_hit_unsaved_text_raises(store, monkeypatch, recorded):
    monkeypatch.setattr(github_issues.aiohttp, "ClientSession", make_session())
    await set_report_caps(store, GUILD, user_cap=1)
    await _file(store, PUB_TARGET, "public")
    with pytest.raises(RuntimeError):
        await _file(store, PUB_TARGET, "public", report_id=999999)
    assert recorded.calls[-1] == (999999, "public", "r")


async def test_public_target_without_private_repo_files_nothing(store, monkeypatch, recorded, caplog):
    S = make_session()
    monkeypatch.setattr(github_issues.aiohttp, "ClientSession", S)
    bad = ReportTarget(repo=PUBLIC, public=True, private_repo=None)
    for vis in ("private", "public"):
        recorded.calls.clear()
        with caplog.at_level(logging.ERROR):
            res = await _file(store, bad, vis)
        assert res == FilingResult(url=None, cap_notice=None, filed_in="none", client=None)
        assert recorded.calls == [(7, "private", "public_without_private_repo")]
    assert S.posts == [] and S.gets == []
    assert PUBLIC in caplog.text and "Full private details" not in caplog.text
    empty = ReportTarget(repo=PUBLIC, public=True, private_repo="")
    assert (await _file(store, empty, "private")).filed_in == "none"


# A configured private repository is binding for full reports, whatever the
# public flag says (council review: public=False routed them to the public repo).
PRIVATE_ONLY_TARGET = ReportTarget(repo=PUBLIC, public=False, private_repo=PRIVATE)


async def test_private_repo_is_binding_when_public_is_off(store, monkeypatch, recorded):
    S = make_session()
    monkeypatch.setattr(github_issues.aiohttp, "ClientSession", S)
    res = await _file(store, PRIVATE_ONLY_TARGET, "private")
    assert res.filed_in == "private" and res.client.repo == PRIVATE
    (url, payload), = S.posts
    assert url.endswith(f"/repos/{PRIVATE}/issues")
    assert not any(u.endswith(f"/repos/{PUBLIC}/issues") for u, _ in S.posts)
    assert "Alice Full" in payload["body"] and SERVER_NAME in payload["body"]
    assert S.gets and S.gets[0].endswith(f"/repos/{PRIVATE}")
    assert recorded.calls == [(7, "private", "r")]


@pytest.mark.parametrize("session_kw", [{"private_flag": False}, {"visibility_status": 500}])
async def test_private_repo_binding_unverified_files_nothing(store, monkeypatch, recorded, session_kw):
    S = make_session(**session_kw)
    monkeypatch.setattr(github_issues.aiohttp, "ClientSession", S)
    res = await _file(store, PRIVATE_ONLY_TARGET, "private")
    assert res == FilingResult(url=None, cap_notice=None, filed_in="none", client=None)
    assert S.posts == []
    assert recorded.calls == [(7, "private", "private_repo_unsafe")]


async def test_private_repo_binding_without_token_files_nothing(store, monkeypatch, recorded):
    S = make_session()
    monkeypatch.setattr(github_issues.aiohttp, "ClientSession", S)
    monkeypatch.setattr(
        github_issues, "resolve_github_token", lambda repo: None if repo == PRIVATE else "t",
    )
    res = await _file(store, PRIVATE_ONLY_TARGET, "private")
    assert res.filed_in == "none" and S.posts == []
    assert recorded.calls == [(7, "private", "private_repo_unsafe")]


async def test_public_visibility_on_private_only_target_raises(store, monkeypatch, recorded):
    S = make_session()
    monkeypatch.setattr(github_issues.aiohttp, "ClientSession", S)
    with pytest.raises(ValueError):
        await _file(store, PRIVATE_ONLY_TARGET, "public")
    assert S.posts == []


async def test_target_without_private_repo_files_todays_payload(store, monkeypatch, recorded):
    S = make_session()
    monkeypatch.setattr(github_issues.aiohttp, "ClientSession", S)
    plain = ReportTarget(repo="Org/Plain", public=False, private_repo=None)
    res = await _file(store, plain, "private")
    assert res.filed_in == "private" and res.client.repo == "Org/Plain"
    assert S.gets == []
    (url, payload), = S.posts
    assert url == "https://api.github.com/repos/Org/Plain/issues"
    assert payload == {
        "title": "[Error] Private title",
        "body": (
            "## Discord Report by Alice Full (42)\n\n"
            f"**Reporter**: {REPORTER}\n"
            "**Category**: Error\n"
            f"**Server**: {SERVER_NAME}\n\n"
            "### Details\n\n"
            "Full private details\n\n"
            "---\n"
            "*Auto-created via ChatMaster `/report` command*\n"
        ),
        "labels": ["bug", "from-discord"],
    }


@pytest.mark.parametrize("vis", ["public", "private"])
async def test_visibility_recorded_when_filing_raises(store, monkeypatch, recorded, vis):
    monkeypatch.setattr(github_issues.aiohttp, "ClientSession", make_session())

    async def boom(*a, **k):
        raise KeyError("filing blew up")

    monkeypatch.setattr("app.report_filing.create_capped_issue", boom)
    with pytest.raises(KeyError):
        await _file(store, PUB_TARGET, vis, reason="why", report_id=5)
    assert recorded.calls == [(5, vis, "why")]


async def test_unconfigured_private_repo_logs_distinct_error(store, monkeypatch, recorded, caplog):
    S = make_session()
    monkeypatch.setattr(github_issues.aiohttp, "ClientSession", S)
    monkeypatch.setattr(github_issues, "resolve_github_token", lambda repo: None)
    with caplog.at_level(logging.ERROR):
        res = await _file(store, PUB_TARGET, "private")
    assert res.filed_in == "none" and S.posts == [] and S.gets == []
    assert recorded.calls == [(7, "private", "private_repo_unsafe")]
    assert "No GitHub token" in caplog.text and PRIVATE in caplog.text
    assert "not verified private" not in caplog.text


async def test_public_title_prefix_uses_whitelisted_category(store, monkeypatch, recorded):
    S = make_session()
    monkeypatch.setattr(github_issues.aiohttp, "ClientSession", S)
    await _file(store, PUB_TARGET, "public", category="@everyone")
    (_, payload), = S.posts
    assert payload["title"] == "[Other] Public title"


async def test_public_title_prefix_keeps_known_category(store, monkeypatch, recorded):
    S = make_session()
    monkeypatch.setattr(github_issues.aiohttp, "ClientSession", S)
    await _file(store, PUB_TARGET, "public", category="error")
    (_, payload), = S.posts
    assert payload["title"] == "[Error] Public title"


async def test_private_title_prefix_unchanged(store, monkeypatch, recorded):
    S = make_session()
    monkeypatch.setattr(github_issues.aiohttp, "ClientSession", S)
    await _file(store, PRIV_TARGET, "private")
    (_, payload), = S.posts
    assert payload["title"] == "[Error] Private title"


# --- second council pass ------------------------------------------------------


@pytest.mark.parametrize("reason", ["private_repo_invalid", "target_protected_elsewhere"])
@pytest.mark.parametrize("vis", ["private", "public"])
async def test_blocked_target_files_nothing_whatever_it_says(store, monkeypatch, recorded, caplog, reason, vis):
    S = make_session()
    monkeypatch.setattr(github_issues.aiohttp, "ClientSession", S)
    blocked = ReportTarget(repo=PUBLIC, public=False, private_repo=None, blocked=reason)
    assert blocked.is_public is False
    with caplog.at_level(logging.ERROR):
        res = await _file(store, blocked, vis)
    assert res == FilingResult(url=None, cap_notice=None, filed_in="none", client=None)
    assert S.posts == [] and S.gets == []
    assert recorded.calls == [(7, "private", reason)]
    errors = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert len(errors) == 1 and PUBLIC in errors[0].getMessage()
    assert "Full private details" not in caplog.text and "Private title" not in caplog.text


async def test_public_filing_without_main_repo_token_files_nothing(store, monkeypatch, recorded, caplog):
    S = make_session()
    monkeypatch.setattr(github_issues.aiohttp, "ClientSession", S)
    monkeypatch.setattr(
        github_issues, "resolve_github_token", lambda repo: "t" if repo == PRIVATE else None,
    )
    with caplog.at_level(logging.ERROR):
        res = await _file(store, PUB_TARGET, "public")
    assert res == FilingResult(url=None, cap_notice=None, filed_in="none", client=None)
    assert S.posts == [] and S.gets == []
    assert recorded.calls == [(7, "private", "repo_token_missing")]
    assert PUBLIC in caplog.text


# --- CodeRabbit round 1 ---------------------------------------------------------


@pytest.mark.parametrize("status, expected", [(422, "rejected"), (502, "timeout"), (201, "created_no_link")])
async def test_a_stalled_body_keeps_a_known_rejection(store, monkeypatch, status, expected):
    # A 4xx is a known rejection even when its error body then times out:
    # the cap slot is released. A 201 whose body stalls did create the issue (#15); any other stalled body is a timeout.
    import asyncio

    from app.report_caps import create_capped_issue

    class _Stalled(_Resp):
        async def text(self):
            raise asyncio.TimeoutError()

        async def json(self):
            raise asyncio.TimeoutError()

    class S(make_session()):
        def post(self, url, json=None, headers=None):
            return _Stalled(status, {})

    monkeypatch.setattr(github_issues.aiohttp, "ClientSession", S)
    client = github_issues.GitHubIssueClient(repo=PRIVATE)
    outcome: dict = {}
    url, _ = await create_capped_issue(
        store, client, guild_id=GUILD, user_id=1, outcome=outcome,
        title="t", body="b", category="error", reporter="r",
        reporter_display_name="R", reporter_user_id=1, server="s",
    )
    assert url is None and outcome["outcome"] == expected
    assert await store.count_report_issues(GUILD) == (0 if expected == "rejected" else 1)


# --- CodeRabbit pass 3 (F2): the receiving repository's opt-out counts --------


async def test_private_filing_honours_the_receiving_repos_opt_out(store, monkeypatch, recorded):
    # The main repository investigates; a same-server row naming the private
    # repository has investigate off: as on origin/main, that opt-out wins.
    S = make_session()
    monkeypatch.setattr(github_issues.aiohttp, "ClientSession", S)
    await store.add_report_repo(guild_id=GUILD, name="Main", repo=PUBLIC, categories=["error"])
    await store.add_report_repo(guild_id=GUILD, name="Priv", repo=PRIVATE, categories=["error"])
    await store.update_report_repo(GUILD, "Priv", investigate=False)
    await _file(store, PUB_TARGET, "private")
    assert S.posts[0][0].endswith(f"/repos/{PRIVATE}/issues")
    assert SKIP_AGENT_MARKER in S.posts[0][1]["body"]


async def test_private_filing_without_opt_out_has_no_marker(store, monkeypatch, recorded):
    S = make_session()
    monkeypatch.setattr(github_issues.aiohttp, "ClientSession", S)
    seen = []

    async def lookup(guild_id, repo):
        seen.append(repo)
        return True

    monkeypatch.setattr(store, "is_report_repo_investigable", lookup)
    await _file(store, PUB_TARGET, "private")
    assert SKIP_AGENT_MARKER not in S.posts[0][1]["body"]
    assert sorted(seen) == sorted([PRIVATE, PUBLIC])


@pytest.mark.parametrize("url", [None, ""])
def test_a_created_issue_with_no_usable_link_counts_as_created_without_link(url):
    # A 201 whose body holds an empty link has no link either.
    from app.report_filing import _created_without_link

    assert _created_without_link(url, {"outcome": "created_no_link"}) is True
    assert _created_without_link("https://github.com/o/r/issues/1", {"outcome": "created"}) is False
    assert _created_without_link(url, {"outcome": "timeout"}) is False
