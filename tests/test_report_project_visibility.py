"""/report project: public-safe filing (decide, ask the reporter, file).

The real command callback is driven: the /report group is harvested once by
running BBSBot.setup_hook on a bare bot with a recording command tree, as in
tests/test_repo_visibility_round36.py. GitHub is faked at the aiohttp layer.
"""
from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from discord import app_commands

import app.discord_client as dc
from app import github_issues
from app.config import GitHubIssuesSettings
from app.github_issues import SKIP_AGENT_MARKER, GitHubIssueClient
from app.report_consent import ReportConsentView
from app.report_visibility import REPORT_QUESTIONS, build_public_body, report_model_state, screening_text
from app.storage import Storage

GUILD = 4242
PROJECT = "Proj"
PUBLIC_REPO = "Org/PublicRepo"
PRIVATE_REPO = "Org/PrivateRepo"
SERVER = "Secret Guild Name"
TITLE = "Bot stops answering"
DETAILS = "After I switch personality with /be, the bot stops replying."
USER_ID = 1001
LEGACY_REPO = "Org/LegacyRepo"
FLAGGED_SENTENCE = (
    "Your report was filed privately because it may contain personal or sensitive details."
)
CHOSE_PRIVATE_SENTENCE = "Your report was filed privately."


# --- harvesting the real /report project command -----------------------------

_HARVEST: dict = {}


async def _report_project_cmd():
    if _HARVEST:
        return _HARVEST["bot"], _HARVEST["cmd"]
    import app.llm_models as llm_models
    import app.model_registry as model_registry
    from app.discord_client import BBSBot

    class _Stop(Exception):
        pass

    class _Tree:
        def __init__(self):
            self.added = []

        def add_command(self, command, guild=None):
            self.added.append(command)

        async def sync(self, *args, **kwargs):
            raise _Stop()

        def command(self, *args, **kwargs):
            keep = {k: v for k, v in kwargs.items() if k in ("name", "description")}
            return app_commands.command(**keep)

        def __getattr__(self, name):
            return MagicMock()

    saved = (llm_models.ensure_loaded, model_registry.get_registry)
    llm_models.ensure_loaded = lambda: None
    model_registry.get_registry = lambda: None
    try:
        bot = object.__new__(BBSBot)
        tree = _Tree()
        bot._BotBase__tree = tree
        bot.cfg = MagicMock()
        bot.cfg.discord.command_scope = "global"
        bot.cfg.discord.guild_id = None
        bot.cfg.llm.admin_user_ids = []
        bot.llm_client = None
        try:
            await bot.setup_hook()
        except _Stop:
            pass
    finally:
        llm_models.ensure_loaded, model_registry.get_registry = saved
    group = next(c for c in tree.added if getattr(c, "name", None) == "report")
    cmd = next(c for c in group.commands if c.name == "project")
    _HARVEST.update(bot=bot, cmd=cmd)
    return bot, cmd


# --- fakes -------------------------------------------------------------------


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


def make_session(private_repo_is_private: bool = True, post_status: int = 201):
    """A fake aiohttp.ClientSession class with its own record of requests."""

    class Session:
        posts: list = []
        gets: list = []

        def __init__(self, *a, **k):
            pass

        def post(self, url, json=None, headers=None):
            Session.posts.append((url, json))
            repo = url.split("/repos/")[1].rsplit("/issues", 1)[0]
            if post_status != 201:
                return _Resp(post_status, {})
            return _Resp(201, {"html_url": f"https://github.com/{repo}/issues/9", "number": 9})

        def get(self, url, headers=None):
            Session.gets.append(url)
            repo = url.split("/repos/")[1]
            if repo == PRIVATE_REPO:
                return _Resp(200, {"private": private_repo_is_private})
            return _Resp(200, {"private": repo != PUBLIC_REPO})

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

    return Session


class FakeModel:
    def __init__(self, probabilities: dict[str, float] | None = None):
        self.calls: list[str] = []
        self.probabilities = probabilities or {name: 0.01 for name in REPORT_QUESTIONS}

    async def decide(self, state, questions):
        self.calls.append(state)
        return dict(self.probabilities)


def make_interaction(*, consent: str | None = None):
    """A fake interaction. ``consent`` is how the reporter answers the consent
    message: "public", "private", "cancel", "timeout" or "raise" (the send fails).
    With no ``consent``, a consent message fails the test at once (it would
    otherwise wait for an answer that never comes)."""
    sent: list = []

    async def followup_send(content=None, **kwargs):
        view = kwargs.get("view")
        if isinstance(view, ReportConsentView) and consent == "raise":
            raise RuntimeError("send failed")
        if isinstance(view, ReportConsentView) and consent is None:
            pytest.fail("a consent message opened, but this test gave no consent answer")
        message = SimpleNamespace(edit=AsyncMock())
        sent.append(SimpleNamespace(content=content, kwargs=kwargs, message=message))
        if isinstance(view, ReportConsentView):
            if consent == "timeout":
                await view.on_timeout()
            elif consent is not None:
                view.choice = consent
                view._done.set()
                view.stop()
        return message

    user = SimpleNamespace(
        id=USER_ID, display_name="Alice Full", name="alice_the_reporter",
        discriminator="0", mention=f"<@{USER_ID}>",
    )
    return SimpleNamespace(
        user=user,
        guild=SimpleNamespace(id=GUILD, name=SERVER),
        channel=SimpleNamespace(send=AsyncMock()),
        response=SimpleNamespace(defer=AsyncMock(), send_message=AsyncMock()),
        followup=SimpleNamespace(send=AsyncMock(side_effect=followup_send)),
        sent=sent,
    )


def consent_messages(interaction):
    return [s for s in interaction.sent if isinstance(s.kwargs.get("view"), ReportConsentView)]


def reply(interaction) -> str:
    replies = [s for s in interaction.sent if not isinstance(s.kwargs.get("view"), ReportConsentView)]
    assert len(replies) == 1, replies
    return replies[0].content


def assert_no_private_repo(text: str) -> None:
    assert "https://github.com" not in text
    assert "🔗" not in text
    assert PRIVATE_REPO not in text and PRIVATE_REPO.split("/")[1] not in text


def note(interaction) -> str:
    interaction.channel.send.assert_awaited_once()
    return interaction.channel.send.await_args.args[0]


async def report_row(store, report_id=1):
    async with store.get_connection() as db:
        async with db.execute(
            "SELECT github_issue_url, visibility, visibility_reason FROM reports WHERE id = ?",
            (report_id,),
        ) as cur:
            return await cur.fetchone()


@pytest.fixture
async def env(tmp_path, monkeypatch):
    store = Storage(str(tmp_path / "t.sqlite3"))
    await store.init()
    bot, cmd = await _report_project_cmd()
    monkeypatch.setattr(github_issues, "resolve_github_token", lambda repo: "t")
    session = make_session()
    monkeypatch.setattr(github_issues.aiohttp, "ClientSession", session)
    monkeypatch.setattr(dc, "upload_report_asset", AsyncMock(return_value=(None, None)))
    bot.storage = store
    bot.llm_client = None
    bot.github_issues = None
    bot.decision_model = None
    bot.cfg = SimpleNamespace(github_issues=None)
    bot._notify_admins_mods_report = AsyncMock()

    async def run(interaction, *, category="error", title=TITLE, details=DETAILS,
                  label=None, visibility=None, screenshot=None):
        kwargs = dict(
            project=PROJECT,
            category=app_commands.Choice(name=category.capitalize(), value=category),
            title=title, details=details, screenshot=screenshot,
            label=app_commands.Choice(name=label, value=label) if label else None,
        )
        if visibility is not None:
            kwargs["visibility"] = app_commands.Choice(name=visibility.capitalize(), value=visibility)
        await cmd.callback(interaction, **kwargs)

    yield SimpleNamespace(bot=bot, store=store, session=session, run=run, monkeypatch=monkeypatch, cmd=cmd)
    for name in ("_notify_admins_mods_report", "fetch_user"):
        bot.__dict__.pop(name, None)
    await store.close_all_connections()


def notified_url(env):
    env.bot._notify_admins_mods_report.assert_awaited_once()
    return env.bot._notify_admins_mods_report.await_args.kwargs["github_url"]


async def add_public_target(store, categories=("error",)):
    await store.add_report_repo(
        guild_id=GUILD, name=PROJECT, repo=PUBLIC_REPO, categories=list(categories),
        public=True, private_repo=PRIVATE_REPO,
    )


def private_body(*, label_line: str = "") -> str:
    return (
        f"## Discord Report by Alice Full ({USER_ID})\n\n"
        "**Reporter**: alice_the_reporter\n"
        "**Category**: Error\n"
        f"**Server**: {SERVER}\n\n"
        "### Details\n\n"
        f"**Reported by:** Alice Full (`alice_the_reporter`)\n\n{DETAILS}\n\n"
        "---\n"
        "*Auto-created via ChatMaster `/report` command*\n"
    )


# --- regression: a target that is not public behaves exactly as before -------


async def test_private_target_flow_unchanged(env):
    await env.store.add_report_repo(
        guild_id=GUILD, name=PROJECT, repo=PRIVATE_REPO, categories=["error"],
    )
    model = FakeModel()
    env.bot.decision_model = model
    interaction = make_interaction()
    await env.run(interaction, label="P1: High")

    assert consent_messages(interaction) == []
    assert model.calls == []
    (url, payload), = env.session.posts
    assert url == f"https://api.github.com/repos/{PRIVATE_REPO}/issues"
    assert payload == {
        "title": f"[Error] {TITLE}",
        "body": private_body(),
        "labels": ["bug", "from-discord", "P1: High"],
    }
    assert reply(interaction) == (
        f"✅ Created report #1 for **{PROJECT}**\n"
        f"🔗 GitHub issue: https://github.com/{PRIVATE_REPO}/issues/9"
    )
    assert "https://github.com" not in note(interaction)
    assert f"<@{USER_ID}>" in note(interaction)
    row = await report_row(env.store)
    assert row[0] == f"https://github.com/{PRIVATE_REPO}/issues/9"
    assert notified_url(env) == f"https://github.com/{PRIVATE_REPO}/issues/9"


async def test_private_config_fallback_flow_unchanged(env):
    env.bot.cfg = SimpleNamespace(github_issues=GitHubIssuesSettings(
        enabled=True, repo=PRIVATE_REPO, create_for_categories=["error"],
    ))
    env.bot.github_issues = GitHubIssueClient(repo=PRIVATE_REPO)
    model = FakeModel()
    env.bot.decision_model = model
    interaction = make_interaction()
    await env.run(interaction)

    assert consent_messages(interaction) == []
    assert model.calls == []
    (url, payload), = env.session.posts
    assert url == f"https://api.github.com/repos/{PRIVATE_REPO}/issues"
    assert payload == {
        "title": f"[Error] {TITLE}",
        "body": private_body(),
        "labels": ["bug", "from-discord"],
    }
    assert reply(interaction) == (
        f"✅ Created report #1\n🔗 GitHub issue: https://github.com/{PRIVATE_REPO}/issues/9"
    )


# --- a public target ---------------------------------------------------------


async def test_eligible_report_asks_then_posts_publicly(env, caplog):
    await add_public_target(env.store)
    model = FakeModel()
    env.bot.decision_model = model
    interaction = make_interaction(consent="public")
    with caplog.at_level(logging.INFO):
        await env.run(interaction)

    assert model.calls == [report_model_state(screening_text(TITLE, DETAILS))]
    (consent,) = consent_messages(interaction)
    assert consent.kwargs["ephemeral"] is True
    assert "PUBLICLY" in consent.content and DETAILS in consent.content
    mentions = consent.kwargs["allowed_mentions"]
    assert not (mentions.everyone or mentions.users or mentions.roles)

    (url, payload), = env.session.posts
    assert url == f"https://api.github.com/repos/{PUBLIC_REPO}/issues"
    assert payload["body"] == (
        build_public_body(report_id=1, category="error", details=DETAILS)
        + f"\n{SKIP_AGENT_MARKER}\n"
    )
    for private in ("Alice Full", "alice_the_reporter", SERVER, str(USER_ID)):
        assert private not in payload["body"] and private not in payload["title"]

    public_url = f"https://github.com/{PUBLIC_REPO}/issues/9"
    assert public_url in reply(interaction)
    assert FLAGGED_SENTENCE not in reply(interaction)
    assert await report_row(env.store) == (public_url, "public", "consented")
    assert notified_url(env) == public_url

    decision_lines = [r for r in caplog.records if "visibility decision" in r.getMessage()]
    assert len(decision_lines) == 1 and decision_lines[0].levelno == logging.INFO
    line = decision_lines[0].getMessage()
    assert "Report 1 " in line and "public" in line and "consented" in line and "personal_data" in line
    assert TITLE not in caplog.text and DETAILS not in caplog.text


async def test_consent_private_files_in_private_repo(env):
    await add_public_target(env.store)
    env.bot.decision_model = FakeModel()
    interaction = make_interaction(consent="private")
    await env.run(interaction)

    assert len(consent_messages(interaction)) == 1
    (url, payload), = env.session.posts
    assert url == f"https://api.github.com/repos/{PRIVATE_REPO}/issues"
    assert payload["body"].startswith("## Discord Report by Alice Full")
    assert any(g.endswith(f"/repos/{PRIVATE_REPO}") for g in env.session.gets)
    private_url = f"https://github.com/{PRIVATE_REPO}/issues/9"
    text = reply(interaction)
    assert text == f"✅ Created report #1 for **{PROJECT}**\n{CHOSE_PRIVATE_SENTENCE}"
    assert_no_private_repo(text)
    assert await report_row(env.store) == (private_url, "private", "reporter_choice")
    assert notified_url(env) == private_url  # admins still get the private link
    # A private filing on a public target never shows the link in the channel.
    assert "https://github.com" not in note(interaction)
    assert f"<@{USER_ID}>" in note(interaction)


@pytest.mark.parametrize("answer", ["cancel", "timeout", "raise"])
async def test_consent_declined_files_nothing(env, answer):
    await add_public_target(env.store)
    env.bot.decision_model = FakeModel()
    interaction = make_interaction(consent=answer)
    await env.run(interaction)

    assert env.session.posts == []
    text = reply(interaction)
    assert "#1" in text and "not posted to GitHub" in text
    assert "https://github.com" not in text
    assert await report_row(env.store) == (None, "private", "consent_declined")
    assert notified_url(env) is None
    # Declined: the channel is told nothing either (CodeRabbit, #51).
    interaction.channel.send.assert_not_awaited()
    if answer == "timeout":
        (consent,) = consent_messages(interaction)
        consent.message.edit.assert_awaited_once_with(view=None)


async def test_consent_cancel_files_nothing(env):
    await add_public_target(env.store)
    env.bot.decision_model = FakeModel()
    interaction = make_interaction(consent="cancel")
    await env.run(interaction)
    assert env.session.posts == []
    assert "saved" in reply(interaction) and "not posted to GitHub" in reply(interaction)
    row = await env.store.get_report(1)
    assert row[4] == TITLE


async def test_consent_timeout_files_nothing(env):
    await add_public_target(env.store)
    env.bot.decision_model = FakeModel()
    interaction = make_interaction(consent="timeout")
    await env.run(interaction)
    assert env.session.posts == []
    assert await report_row(env.store) == (None, "private", "consent_declined")


async def test_visibility_private_option_stays_private(env):
    await add_public_target(env.store)
    model = FakeModel()
    env.bot.decision_model = model
    interaction = make_interaction()
    await env.run(interaction, visibility="private")

    assert len(model.calls) == 1  # Jev evaluates every report
    assert consent_messages(interaction) == []
    (url, _payload), = env.session.posts
    assert url == f"https://api.github.com/repos/{PRIVATE_REPO}/issues"
    assert CHOSE_PRIVATE_SENTENCE in reply(interaction)
    assert FLAGGED_SENTENCE not in reply(interaction)
    assert_no_private_repo(reply(interaction))
    assert (await report_row(env.store))[1:] == ("private", "reporter_choice")


async def test_security_label_forces_private(env):
    await add_public_target(env.store)
    model = FakeModel()
    env.bot.decision_model = model
    interaction = make_interaction()
    await env.run(interaction, label="security")

    assert len(model.calls) == 1  # Jev evaluates every report
    assert consent_messages(interaction) == []
    (url, payload), = env.session.posts
    assert url == f"https://api.github.com/repos/{PRIVATE_REPO}/issues"
    assert "security" in payload["labels"]
    assert FLAGGED_SENTENCE in reply(interaction)
    assert_no_private_repo(reply(interaction))
    assert (await report_row(env.store))[1:] == ("private", "security_label")


async def test_screenshot_forces_private(env):
    await add_public_target(env.store)
    model = FakeModel()
    env.bot.decision_model = model
    shot = SimpleNamespace(
        content_type="image/png", filename="shot.png", size=100,
        url="https://cdn.discordapp.com/attachments/1/2/shot.png",
        read=AsyncMock(return_value=b"png"),
    )
    interaction = make_interaction()
    await env.run(interaction, screenshot=shot)

    assert len(model.calls) == 1  # Jev evaluates every report
    assert consent_messages(interaction) == []
    (url, _payload), = env.session.posts
    assert url == f"https://api.github.com/repos/{PRIVATE_REPO}/issues"
    assert FLAGGED_SENTENCE in reply(interaction)
    assert (await report_row(env.store))[1:] == ("private", "has_attachment")


async def test_flagged_report_reply(env):
    await add_public_target(env.store)
    probabilities = {name: 0.01 for name in REPORT_QUESTIONS}
    probabilities["personal_data"] = 0.9
    env.bot.decision_model = FakeModel(probabilities)
    interaction = make_interaction()
    await env.run(interaction)

    assert consent_messages(interaction) == []
    (url, _payload), = env.session.posts
    assert url == f"https://api.github.com/repos/{PRIVATE_REPO}/issues"
    text = reply(interaction)
    assert text == f"✅ Created report #1 for **{PROJECT}**\n{FLAGGED_SENTENCE}"
    assert "model_flagged" not in text
    assert_no_private_repo(text)
    assert (await report_row(env.store))[1:] == ("private", "model_flagged")


async def test_unsafe_private_repo_reply(env):
    env.monkeypatch.setattr(
        github_issues.aiohttp, "ClientSession", make_session(private_repo_is_private=False),
    )
    await add_public_target(env.store)
    env.bot.decision_model = FakeModel()
    interaction = make_interaction(consent="private")
    await env.run(interaction)
    text = reply(interaction)
    assert "#1" in text and "could not be posted to GitHub" in text
    assert (await report_row(env.store))[1:] == ("private", "private_repo_unsafe")


async def test_category_not_filed_skips_consent_and_model(env):
    await add_public_target(env.store, categories=["error"])
    model = FakeModel()
    env.bot.decision_model = model
    interaction = make_interaction(consent="public")
    await env.run(interaction, category="suggestion")

    assert model.calls == []
    assert consent_messages(interaction) == []
    assert env.session.posts == []
    assert reply(interaction) == f"✅ Created report #1 for **{PROJECT}**"
    assert await report_row(env.store) == (None, None, None)


async def test_public_note_does_not_name_reporter(env):
    await add_public_target(env.store)
    env.bot.decision_model = FakeModel()
    interaction = make_interaction(consent="public")
    await env.run(interaction)

    text = note(interaction)
    assert f"<@{USER_ID}>" not in text and "Alice" not in text
    assert f"https://github.com/{PUBLIC_REPO}/issues/9" in text
    kwargs = interaction.channel.send.await_args.kwargs
    assert kwargs["suppress_embeds"] is False


async def test_config_fallback_target_can_be_public(env):
    env.bot.cfg = SimpleNamespace(github_issues=GitHubIssuesSettings(
        enabled=True, repo=PUBLIC_REPO, create_for_categories=["error"],
        public=True, private_repo=PRIVATE_REPO, public_max_probability=0.5,
    ))
    env.bot.github_issues = GitHubIssueClient(repo=PUBLIC_REPO)
    # Above the default 0.2 but below this deployment's 0.5: still eligible.
    env.bot.decision_model = FakeModel({name: 0.3 for name in REPORT_QUESTIONS})
    interaction = make_interaction(consent="public")
    await env.run(interaction)

    assert len(consent_messages(interaction)) == 1
    (url, _payload), = env.session.posts
    assert url == f"https://api.github.com/repos/{PUBLIC_REPO}/issues"
    assert (await report_row(env.store))[1:] == ("public", "consented")


async def test_public_target_without_model_files_privately(env):
    await add_public_target(env.store)
    interaction = make_interaction(consent="public")
    await env.run(interaction)
    assert consent_messages(interaction) == []
    (url, _payload), = env.session.posts
    assert url == f"https://api.github.com/repos/{PRIVATE_REPO}/issues"
    assert FLAGGED_SENTENCE in reply(interaction)
    assert (await report_row(env.store))[1:] == ("private", "model_unavailable")


# --- _report_target ------------------------------------------------------------


@pytest.mark.parametrize("private_repo, expected", [
    (PRIVATE_REPO, PRIVATE_REPO),
    (f"  {PRIVATE_REPO}  ", PRIVATE_REPO),
    ("", None),
    ("   ", None),
    (PUBLIC_REPO.upper(), None),
])
async def test_report_target_normalises_private_repo(env, private_repo, expected):
    await env.store.add_report_repo(
        guild_id=GUILD, name=PROJECT, repo=PUBLIC_REPO, categories=["error"],
        public=True, private_repo=private_repo,
    )
    target = await env.bot._report_target(GUILD, PROJECT)
    assert (target.repo, target.public, target.private_repo) == (PUBLIC_REPO, True, expected)

    env.bot.cfg = SimpleNamespace(github_issues=GitHubIssuesSettings(
        enabled=True, repo=PUBLIC_REPO, create_for_categories=["error"],
        public=True, private_repo=private_repo,
    ))
    target = await env.bot._report_target(None, None)
    assert (target.repo, target.public, target.private_repo) == (PUBLIC_REPO, True, expected)


async def test_report_target_without_any_config(env):
    target = await env.bot._report_target(GUILD, "Nope")
    assert target.is_public is False and target.public is False


# --- review round 1 ----------------------------------------------------------


@pytest.mark.parametrize("choice", ["private", None])
async def test_private_filing_failed_at_github_says_not_posted(env, choice):
    # A confirmed rejection (4xx); a 5xx may have created the issue (R4).
    env.monkeypatch.setattr(
        github_issues.aiohttp, "ClientSession", make_session(post_status=422),
    )
    await add_public_target(env.store)
    probabilities = {name: 0.01 for name in REPORT_QUESTIONS}
    probabilities["secret"] = 0.9
    env.bot.decision_model = FakeModel(probabilities)
    interaction = make_interaction()
    await env.run(interaction, visibility=choice)

    text = reply(interaction)
    assert "#1" in text and "could not be posted to GitHub" in text
    assert "filed privately" not in text
    assert_no_private_repo(text)


async def test_private_filing_cap_hit_keeps_cap_wording(env):
    await add_public_target(env.store)
    env.bot.decision_model = FakeModel()
    env.monkeypatch.setattr(
        env.store, "reserve_report_issue_slot", AsyncMock(return_value=(None, "user")),
    )
    interaction = make_interaction()
    await env.run(interaction, visibility="private")

    text = reply(interaction)
    assert "No GitHub issue was filed" in text
    assert "filed privately" not in text and "could not be posted" not in text
    assert_no_private_repo(text)


def legacy_config(*, public=False, private_repo=""):
    return SimpleNamespace(github_issues=GitHubIssuesSettings(
        enabled=True, repo=LEGACY_REPO, create_for_categories=["error"],
        public=public, private_repo=private_repo,
    ))


async def test_guild_row_excluding_category_falls_back_to_config(env):
    await env.store.add_report_repo(
        guild_id=GUILD, name=PROJECT, repo=PRIVATE_REPO, categories=["suggestion"],
    )
    env.bot.cfg = legacy_config()
    env.bot.github_issues = GitHubIssueClient(repo=LEGACY_REPO)
    model = FakeModel()
    env.bot.decision_model = model
    interaction = make_interaction()
    await env.run(interaction)

    assert model.calls == [] and consent_messages(interaction) == []
    (url, payload), = env.session.posts
    assert url == f"https://api.github.com/repos/{LEGACY_REPO}/issues"
    assert payload == {
        "title": f"[Error] {TITLE}",
        "body": private_body(),
        "labels": ["bug", "from-discord"],
    }
    assert reply(interaction) == (
        f"✅ Created report #1 for **{PROJECT}**\n"
        f"🔗 GitHub issue: https://github.com/{LEGACY_REPO}/issues/9"
    )


async def test_guild_row_excluding_category_uses_public_config_target(env):
    await env.store.add_report_repo(
        guild_id=GUILD, name=PROJECT, repo=PRIVATE_REPO, categories=["suggestion"],
    )
    env.bot.cfg = legacy_config(public=True, private_repo=PRIVATE_REPO)
    env.bot.github_issues = GitHubIssueClient(repo=LEGACY_REPO)
    env.bot.decision_model = FakeModel()
    interaction = make_interaction(consent="public")
    await env.run(interaction)

    assert len(consent_messages(interaction)) == 1
    (url, payload), = env.session.posts
    assert url == f"https://api.github.com/repos/{LEGACY_REPO}/issues"
    assert payload["body"].startswith("## Report #1")
    assert (await report_row(env.store))[1:] == ("public", "consented")


async def test_disabled_public_project_files_nothing(env):
    await add_public_target(env.store)
    await env.store.update_report_repo(GUILD, PROJECT, enabled=False)
    model = FakeModel()
    env.bot.decision_model = model
    interaction = make_interaction(consent="public")
    await env.run(interaction)

    assert model.calls == [] and consent_messages(interaction) == []
    assert env.session.posts == []
    text = reply(interaction)
    assert "#1" in text and "not posted to GitHub" in text
    assert await report_row(env.store) == (None, "private", "target_disabled")


async def test_disabled_private_project_files_as_today(env):
    await env.store.add_report_repo(
        guild_id=GUILD, name=PROJECT, repo=PRIVATE_REPO, categories=["error"],
    )
    await env.store.update_report_repo(GUILD, PROJECT, enabled=False)
    interaction = make_interaction()
    await env.run(interaction)

    (url, payload), = env.session.posts
    assert url == f"https://api.github.com/repos/{PRIVATE_REPO}/issues"
    assert payload["body"] == private_body()
    assert reply(interaction) == (
        f"✅ Created report #1 for **{PROJECT}**\n"
        f"🔗 GitHub issue: https://github.com/{PRIVATE_REPO}/issues/9"
    )


async def test_report_target_uses_prefetched_row(env):
    await add_public_target(env.store)
    row = await env.store.get_report_repo(GUILD, PROJECT)
    spy = AsyncMock(side_effect=AssertionError("row looked up twice"))
    env.monkeypatch.setattr(env.store, "get_report_repo", spy)
    target = await env.bot._report_target(GUILD, PROJECT, row=row)
    assert (target.repo, target.public, target.private_repo) == (PUBLIC_REPO, True, PRIVATE_REPO)


# --- review round 2 ----------------------------------------------------------


async def test_public_filing_rejected_by_github_says_not_posted(env):
    rejecting = make_session(post_status=422)
    env.monkeypatch.setattr(github_issues.aiohttp, "ClientSession", rejecting)
    await add_public_target(env.store)
    env.bot.decision_model = FakeModel()
    interaction = make_interaction(consent="public")
    await env.run(interaction)

    (url, _payload), = rejecting.posts
    assert url == f"https://api.github.com/repos/{PUBLIC_REPO}/issues"
    text = reply(interaction)
    assert text == (
        f"✅ Created report #1 for **{PROJECT}**\n"
        "Report #1 was saved here but could not be posted to GitHub."
    )


ADMIN_ID = 2002


def use_real_notifier(env, interaction):
    """Run the real _notify_admins_mods_report with a fake guild: the reporter
    and one administrator, each with a recording DM."""
    del env.bot._notify_admins_mods_report
    env.bot.cfg.llm = SimpleNamespace(admin_user_ids=[])
    interaction.user.bot = False
    interaction.user.send = AsyncMock()
    admin = SimpleNamespace(
        id=ADMIN_ID, bot=False, send=AsyncMock(),
        guild_permissions=SimpleNamespace(administrator=True, manage_roles=False, manage_channels=False),
    )
    interaction.guild.members = [interaction.user, admin]
    env.bot.fetch_user = AsyncMock(return_value=admin)
    return admin


def dm_text(send_mock) -> str:
    send_mock.assert_awaited_once()
    return str(send_mock.await_args.kwargs["embed"].to_dict())


async def test_reporter_dm_hides_private_link_on_public_target(env):
    await add_public_target(env.store)
    env.bot.decision_model = FakeModel()
    interaction = make_interaction(consent="private")
    admin = use_real_notifier(env, interaction)
    await env.run(interaction)

    private_url = f"https://github.com/{PRIVATE_REPO}/issues/9"
    reporter_dm = dm_text(interaction.user.send)
    assert "Report Submitted" in reporter_dm and "#1" in reporter_dm
    assert "github.com" not in reporter_dm and "GitHub Issue" not in reporter_dm
    assert PRIVATE_REPO not in reporter_dm and PRIVATE_REPO.split("/")[1] not in reporter_dm
    assert private_url in dm_text(admin.send)


async def test_reporter_dm_unchanged_on_private_target(env):
    await env.store.add_report_repo(
        guild_id=GUILD, name=PROJECT, repo=PRIVATE_REPO, categories=["error"],
    )
    interaction = make_interaction()
    admin = use_real_notifier(env, interaction)
    await env.run(interaction)

    private_url = f"https://github.com/{PRIVATE_REPO}/issues/9"
    embed = interaction.user.send.await_args.kwargs["embed"]
    interaction.user.send.assert_awaited_once()
    assert [(f.name, f.value) for f in embed.fields] == [
        ("Report ID", "#1"),
        ("Category", "Error"),
        ("Title", TITLE),
        ("GitHub Issue", f"[View Issue]({private_url})"),
    ]
    assert embed.footer.text == f"Server: {SERVER}"
    assert private_url in dm_text(admin.send)


# --- final review ------------------------------------------------------------


async def test_report_target_row_vanishing_files_nothing(env, caplog):
    row = (1, PROJECT, PUBLIC_REPO, ["error"], True)
    await env.store.add_report_repo(
        guild_id=GUILD, name=PROJECT, repo=PUBLIC_REPO, categories=["error"],
        public=True, private_repo=PRIVATE_REPO,
    )
    # The row is passed in, but is gone when its visibility is read.
    await env.store.remove_report_repo(GUILD, PROJECT)
    with caplog.at_level(logging.WARNING):
        target = await env.bot._report_target(GUILD, PROJECT, row=row)
    assert (target.repo, target.public, target.private_repo) == (PUBLIC_REPO, True, None)
    assert target.is_public is False
    assert any(str(GUILD) in r.getMessage() and PROJECT in r.getMessage() for r in caplog.records)


async def test_report_target_normal_case_unchanged(env):
    await env.store.add_report_repo(
        guild_id=GUILD, name=PROJECT, repo=PUBLIC_REPO, categories=["error"],
        public=True, private_repo=PRIVATE_REPO,
    )
    target = await env.bot._report_target(GUILD, PROJECT)
    assert (target.public, target.private_repo) == (True, PRIVATE_REPO)


# --- council review: the config fallback and stale rows ---------------------


def config_naming_public_repo(**extra):
    """github_issues names the public target's repository (in another case)
    with no public flag and no private repository, and files suggestions."""
    return SimpleNamespace(github_issues=GitHubIssuesSettings(
        enabled=True, repo=PUBLIC_REPO.lower(), create_for_categories=["error", "suggestion"],
        **extra,
    ))


def use_config(env, cfg):
    env.bot.cfg = cfg
    env.bot.github_issues = GitHubIssueClient(repo=cfg.github_issues.repo)


def posts_to(env, repo):
    return [p for p in env.session.posts if p[0].endswith(f"/repos/{repo}/issues")]


async def test_fallback_to_config_naming_the_rows_repo_applies_the_rows_policy(env):
    await add_public_target(env.store, categories=["error"])
    use_config(env, config_naming_public_repo())
    model = FakeModel()
    env.bot.decision_model = model
    interaction = make_interaction(consent="private")
    await env.run(interaction, category="suggestion")

    assert len(model.calls) == 1  # the decision ran: the row's policy applies
    assert len(consent_messages(interaction)) == 1
    (url, payload), = env.session.posts
    assert url == f"https://api.github.com/repos/{PRIVATE_REPO}/issues"
    assert payload["body"].startswith("## Discord Report by Alice Full")
    assert posts_to(env, PUBLIC_REPO) == [] and posts_to(env, PUBLIC_REPO.lower()) == []
    assert (await report_row(env.store))[1:] == ("private", "reporter_choice")


async def test_fallback_to_config_naming_the_rows_repo_without_model_files_privately(env):
    await add_public_target(env.store, categories=["error"])
    use_config(env, config_naming_public_repo())
    interaction = make_interaction(consent="public")
    await env.run(interaction, category="suggestion")

    assert consent_messages(interaction) == []
    (url, _payload), = env.session.posts
    assert url == f"https://api.github.com/repos/{PRIVATE_REPO}/issues"
    assert (await report_row(env.store))[1:] == ("private", "model_unavailable")


async def test_fallback_to_config_applies_another_rows_policy_for_that_repo(env):
    # The project's own row names another repository; a second row names the
    # config's repository with a private repository: that policy binds.
    await env.store.add_report_repo(
        guild_id=GUILD, name=PROJECT, repo=LEGACY_REPO, categories=["error"],
    )
    await env.store.add_report_repo(
        guild_id=GUILD, name="Other", repo=PUBLIC_REPO, categories=["error"],
        public=True, private_repo=PRIVATE_REPO,
    )
    use_config(env, config_naming_public_repo())
    interaction = make_interaction()
    await env.run(interaction, category="suggestion")

    (url, _payload), = env.session.posts
    assert url == f"https://api.github.com/repos/{PRIVATE_REPO}/issues"
    assert (await report_row(env.store))[1:] == ("private", "model_unavailable")


def edit_row_before_decision(env, **changes):
    """Edit (or, with remove=True, delete) the project's row after the command
    read it and before the target is resolved (during the similar-report search)."""
    real_search = env.store.search_reports

    async def search(*args, **kwargs):
        if changes.pop("remove", False):
            await env.store.remove_report_repo(GUILD, PROJECT)
        elif changes:
            await env.store.update_report_repo(GUILD, PROJECT, **changes)
        return await real_search(*args, **kwargs)

    env.monkeypatch.setattr(env.store, "search_reports", search)


def edit_row_during_consent(env, interaction, **changes):
    """Edit (or, with remove=True, delete) the project's row while the consent
    question is open."""
    real_send = interaction.followup.send.side_effect

    async def send(content=None, **kwargs):
        if isinstance(kwargs.get("view"), ReportConsentView):
            if changes.pop("remove", False):
                await env.store.remove_report_repo(GUILD, PROJECT)
            elif changes:
                await env.store.update_report_repo(GUILD, PROJECT, **changes)
        return await real_send(content, **kwargs)

    interaction.followup.send = AsyncMock(side_effect=send)


async def test_row_moved_to_another_repo_before_decision_never_files_to_the_old_one(env):
    await add_public_target(env.store)
    env.bot.decision_model = FakeModel()
    edit_row_before_decision(env, repo=LEGACY_REPO, public=False, clear_private_repo=True)
    interaction = make_interaction(consent="public")
    await env.run(interaction)

    assert consent_messages(interaction) == []  # (B, not public) is decided private
    assert posts_to(env, PUBLIC_REPO) == [] and posts_to(env, PRIVATE_REPO) == []
    (url, payload), = env.session.posts
    assert url == f"https://api.github.com/repos/{LEGACY_REPO}/issues"
    assert payload["body"] == private_body()
    assert (await report_row(env.store))[1:] == ("private", "target_private")


async def test_row_moved_to_another_repo_during_consent_never_files_to_the_old_one(env, caplog):
    # Adversarial pass (O): decided for a protected target, the report is
    # never downgraded in flight onto the plain one: nothing is filed.
    await add_public_target(env.store)
    env.bot.decision_model = FakeModel()
    interaction = make_interaction(consent="public")
    edit_row_during_consent(env, interaction, repo=LEGACY_REPO, public=False, clear_private_repo=True)
    with caplog.at_level(logging.WARNING):
        await env.run(interaction)

    assert len(consent_messages(interaction)) == 1
    assert env.session.posts == []
    assert (await report_row(env.store))[1:] == ("private", "target_changed")
    assert NOT_POSTED in reply(interaction)
    assert TITLE not in caplog.text and DETAILS not in caplog.text


async def test_public_turned_off_during_consent_files_to_the_private_repo(env):
    await add_public_target(env.store)
    env.bot.decision_model = FakeModel()
    interaction = make_interaction(consent="public")
    edit_row_during_consent(env, interaction, public=False)
    await env.run(interaction)

    assert posts_to(env, PUBLIC_REPO) == []
    (url, payload), = env.session.posts
    assert url == f"https://api.github.com/repos/{PRIVATE_REPO}/issues"
    assert payload["body"].startswith("## Discord Report by Alice Full")


@pytest.mark.parametrize("when", ["before_decision", "during_consent"])
async def test_row_deleted_files_nothing(env, caplog, when):
    await add_public_target(env.store)
    env.bot.decision_model = FakeModel()
    interaction = make_interaction(consent="public")
    if when == "before_decision":
        edit_row_before_decision(env, remove=True)
    else:
        edit_row_during_consent(env, interaction, remove=True)
    with caplog.at_level(logging.WARNING):
        await env.run(interaction)

    assert env.session.posts == []
    text = reply(interaction)
    assert "Report #1 was saved here" in text and "posted to GitHub" in text
    assert "https://github.com" not in text
    row = await report_row(env.store)
    assert row == (None, "private", "target_changed")
    assert (await env.store.get_report(1))[4] == TITLE  # the report stays saved
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert any(str(GUILD) in r.getMessage() and PROJECT in r.getMessage() for r in warnings)
    assert TITLE not in caplog.text and DETAILS not in caplog.text


async def test_unchanged_row_during_consent_posts_publicly_as_before(env):
    await add_public_target(env.store)
    env.bot.decision_model = FakeModel()
    interaction = make_interaction(consent="public")
    edit_row_during_consent(env, interaction)  # no change
    await env.run(interaction)

    (url, _payload), = env.session.posts
    assert url == f"https://api.github.com/repos/{PUBLIC_REPO}/issues"
    assert (await report_row(env.store))[1:] == ("public", "consented")


async def test_private_only_target_files_to_private_repo_and_hides_link_in_channel(env):
    # public off with a private repository kept: a private-only project.
    await add_public_target(env.store)
    await env.store.update_report_repo(GUILD, PROJECT, public=False)
    model = FakeModel()
    env.bot.decision_model = model
    interaction = make_interaction(consent="public")
    await env.run(interaction)

    assert model.calls == [] and consent_messages(interaction) == []
    (url, payload), = env.session.posts
    assert url == f"https://api.github.com/repos/{PRIVATE_REPO}/issues"
    assert payload["body"] == private_body()
    private_url = f"https://github.com/{PRIVATE_REPO}/issues/9"
    # The reporter sees the issue link, as for any private project.
    assert reply(interaction) == (
        f"✅ Created report #1 for **{PROJECT}**\n🔗 GitHub issue: {private_url}"
    )
    # The channel note is judged by the repository filed in (private): no link.
    assert "https://github.com" not in note(interaction)
    assert f"<@{USER_ID}>" in note(interaction)


async def test_plain_row_naming_a_repo_with_a_private_repo_is_bound_by_it(env):
    # Two projects name the same repository; one configures its private
    # repository. A full report for the other never goes to that repository.
    await env.store.add_report_repo(
        guild_id=GUILD, name=PROJECT, repo=PUBLIC_REPO.upper(), categories=["error"],
    )
    await env.store.add_report_repo(
        guild_id=GUILD, name="Other", repo=PUBLIC_REPO, categories=["error"],
        public=True, private_repo=PRIVATE_REPO,
    )
    interaction = make_interaction()
    await env.run(interaction)

    (url, payload), = env.session.posts
    assert url == f"https://api.github.com/repos/{PRIVATE_REPO}/issues"
    assert payload["body"] == private_body()
    assert (await report_row(env.store))[1:] == ("private", "model_unavailable")


async def test_plain_rows_sharing_a_repo_file_as_before(env):
    await env.store.add_report_repo(
        guild_id=GUILD, name=PROJECT, repo=PRIVATE_REPO, categories=["error"],
    )
    await env.store.add_report_repo(guild_id=GUILD, name="Other", repo=PRIVATE_REPO.lower())
    interaction = make_interaction()
    await env.run(interaction)

    (url, payload), = env.session.posts
    assert url == f"https://api.github.com/repos/{PRIVATE_REPO}/issues"
    assert payload["body"] == private_body()


# --- second council pass -----------------------------------------------------

NOT_POSTED = "Report #1 was saved here but could not be posted to GitHub."
OTHER_GUILD = 5151


@pytest.mark.parametrize("private_repo, blocked, kept", [
    (None, None, None),
    ("", None, None),
    ("   ", None, None),
    (PRIVATE_REPO, None, PRIVATE_REPO),
    (f"  {PRIVATE_REPO} ", None, PRIVATE_REPO),
    (LEGACY_REPO.upper(), "private_repo_invalid", None),
    ("not a repository", "private_repo_invalid", None),
    ("owner/name/extra", "private_repo_invalid", None),
])
def test_normalised_target_keeps_absent_and_invalid_apart(private_repo, blocked, kept):
    target = dc._normalised_report_target(LEGACY_REPO, False, private_repo)
    assert (target.repo, target.public, target.private_repo, target.blocked) == (
        LEGACY_REPO, False, kept, blocked,
    )
    assert target.is_public is False


@pytest.mark.parametrize("bad", [LEGACY_REPO.lower(), "not-a-repo"])
async def test_config_with_invalid_private_repo_files_nothing(env, caplog, bad):
    use_config(env, legacy_config(public=False, private_repo=bad))
    interaction = make_interaction()
    with caplog.at_level(logging.ERROR):
        await env.run(interaction)

    assert env.session.posts == [] and env.session.gets == []
    assert reply(interaction) == f"✅ Created report #1\n{NOT_POSTED}"
    assert await report_row(env.store) == (None, "private", "private_repo_invalid")
    errors = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
    assert any(LEGACY_REPO in m for m in errors)
    assert TITLE not in caplog.text and DETAILS not in caplog.text


@pytest.mark.parametrize("bad", [PRIVATE_REPO.upper(), "nonsense"])
async def test_row_with_invalid_private_repo_files_nothing(env, bad):
    # Written straight to storage: /report_admin would refuse it.
    await env.store.add_report_repo(
        guild_id=GUILD, name=PROJECT, repo=PRIVATE_REPO, categories=["error"], private_repo=bad,
    )
    interaction = make_interaction()
    await env.run(interaction)

    assert env.session.posts == [] and env.session.gets == []
    assert reply(interaction) == f"✅ Created report #1 for **{PROJECT}**\n{NOT_POSTED}"
    assert await report_row(env.store) == (None, "private", "private_repo_invalid")


async def test_target_resolution_reads_one_snapshot(env):
    await add_public_target(env.store)
    calls: list = []
    real = env.store.list_report_target_rows

    async def snapshot(guild_id):
        calls.append(guild_id)
        return await real(guild_id)

    env.monkeypatch.setattr(env.store, "list_report_target_rows", snapshot)
    target, enabled = await env.bot._resolve_report_target(GUILD, PROJECT, category="error")
    assert calls == [GUILD]
    assert (target.repo, target.public, target.private_repo, enabled) == (
        PUBLIC_REPO, True, PRIVATE_REPO, True,
    )


async def test_public_off_before_the_filing_time_read_stops_a_consented_public_filing(env):
    await add_public_target(env.store)
    env.bot.decision_model = FakeModel()
    interaction = make_interaction(consent="public")
    calls: list = []
    real = env.store.list_report_target_rows

    async def snapshot(guild_id):
        calls.append(guild_id)
        if len(calls) == 2:  # the filing-time read, after the reporter agreed
            await env.store.update_report_repo(GUILD, PROJECT, public=False)
        return await real(guild_id)

    env.monkeypatch.setattr(env.store, "list_report_target_rows", snapshot)
    await env.run(interaction)

    assert len(consent_messages(interaction)) == 1 and len(calls) == 2
    assert posts_to(env, PUBLIC_REPO) == []
    (url, payload), = env.session.posts
    assert url == f"https://api.github.com/repos/{PRIVATE_REPO}/issues"
    assert payload["body"] == private_body()


def tokens_for(env, *repos):
    env.monkeypatch.setattr(
        github_issues, "resolve_github_token", lambda repo: "t" if repo in repos else None,
    )


async def private_only_target(store):
    await add_public_target(store)
    await store.update_report_repo(GUILD, PROJECT, public=False)


async def test_private_only_target_without_main_repo_token_files_to_private_repo(env):
    await private_only_target(env.store)
    tokens_for(env, PRIVATE_REPO)
    interaction = make_interaction()
    await env.run(interaction)

    (url, payload), = env.session.posts
    assert url == f"https://api.github.com/repos/{PRIVATE_REPO}/issues"
    assert payload["body"] == private_body()
    assert reply(interaction) == (
        f"✅ Created report #1 for **{PROJECT}**\n"
        f"🔗 GitHub issue: https://github.com/{PRIVATE_REPO}/issues/9"
    )


async def test_private_only_target_without_any_token_is_saved_not_posted(env):
    await private_only_target(env.store)
    tokens_for(env)
    interaction = make_interaction()
    await env.run(interaction)

    assert env.session.posts == [] and env.session.gets == []
    assert reply(interaction) == f"✅ Created report #1 for **{PROJECT}**\n{NOT_POSTED}"
    assert await report_row(env.store) == (None, "private", "private_repo_unsafe")


async def test_legacy_target_without_token_behaves_as_before(env):
    await env.store.add_report_repo(
        guild_id=GUILD, name=PROJECT, repo=PRIVATE_REPO, categories=["error"],
    )
    tokens_for(env)
    interaction = make_interaction()
    await env.run(interaction)

    assert env.session.posts == [] and env.session.gets == []
    assert reply(interaction) == f"✅ Created report #1 for **{PROJECT}**"
    assert await report_row(env.store) == (None, None, None)


def in_dm(interaction):
    interaction.guild = None
    return interaction


def dm_body() -> str:
    return private_body().replace(f"**Server**: {SERVER}", "**Server**: DM")


async def protect_elsewhere(store, repo=LEGACY_REPO.lower()):
    """Another server marks the config's repository public with a private repository."""
    await store.add_report_repo(
        guild_id=OTHER_GUILD, name="Theirs", repo=repo, categories=["error"],
        public=True, private_repo=PRIVATE_REPO,
    )


async def test_dm_report_to_a_repo_protected_elsewhere_files_nothing(env, caplog):
    await protect_elsewhere(env.store)
    use_config(env, legacy_config())
    interaction = in_dm(make_interaction())
    with caplog.at_level(logging.WARNING):
        await env.run(interaction)

    assert env.session.posts == [] and env.session.gets == []
    assert reply(interaction) == f"✅ Created report #1\n{NOT_POSTED}"
    assert await report_row(env.store) == (None, "private", "target_protected_elsewhere")
    assert PRIVATE_REPO not in caplog.text  # another server's settings are not echoed
    assert TITLE not in caplog.text and DETAILS not in caplog.text


async def test_dm_report_with_config_private_repo_files_there(env):
    await protect_elsewhere(env.store)
    use_config(env, legacy_config(private_repo="Org/ConfigPrivate"))
    interaction = in_dm(make_interaction())
    await env.run(interaction)

    (url, payload), = env.session.posts
    assert url == "https://api.github.com/repos/Org/ConfigPrivate/issues"
    assert payload["body"] == dm_body()
    assert posts_to(env, LEGACY_REPO) == []


async def test_dm_report_with_nothing_protected_files_as_before(env):
    await env.store.add_report_repo(
        guild_id=OTHER_GUILD, name="Theirs", repo=LEGACY_REPO, categories=["error"],
    )
    use_config(env, legacy_config())
    interaction = in_dm(make_interaction())
    await env.run(interaction)

    (url, payload), = env.session.posts
    assert url == f"https://api.github.com/repos/{LEGACY_REPO}/issues"
    assert payload["body"] == dm_body()
    assert reply(interaction) == (
        f"✅ Created report #1\n🔗 GitHub issue: https://github.com/{LEGACY_REPO}/issues/9"
    )


async def test_server_falling_back_to_a_repo_another_server_protected_files_nothing(env):
    await protect_elsewhere(env.store)
    use_config(env, legacy_config())
    interaction = make_interaction()
    await env.run(interaction)

    assert env.session.posts == [] and env.session.gets == []
    assert reply(interaction) == f"✅ Created report #1\n{NOT_POSTED}"
    assert await report_row(env.store) == (None, "private", "target_protected_elsewhere")


# --- third council pass -------------------------------------------------------

CONFIG_PRIVATE = "Org/ConfigPrivate"


def config_private_url() -> str:
    return f"https://api.github.com/repos/{CONFIG_PRIVATE}/issues"


# H: the config fallback is resolved before any main-repository token check.


async def test_dm_fallback_files_to_config_private_repo_without_main_token(env):
    tokens_for(env, CONFIG_PRIVATE)
    use_config(env, legacy_config(private_repo=CONFIG_PRIVATE))
    interaction = in_dm(make_interaction())
    await env.run(interaction)

    (url, payload), = env.session.posts
    assert url == config_private_url()
    assert payload["body"] == dm_body()
    assert posts_to(env, LEGACY_REPO) == []


async def test_server_without_rows_files_to_config_private_repo_without_main_token(env):
    tokens_for(env, CONFIG_PRIVATE)
    use_config(env, legacy_config(private_repo=CONFIG_PRIVATE))
    interaction = make_interaction()
    await env.run(interaction)

    (url, payload), = env.session.posts
    assert url == config_private_url()
    assert payload["body"] == private_body()
    assert posts_to(env, LEGACY_REPO) == []


async def test_excluded_category_fallback_files_to_config_private_repo_without_main_token(env):
    await env.store.add_report_repo(
        guild_id=GUILD, name=PROJECT, repo=PRIVATE_REPO, categories=["suggestion"],
    )
    tokens_for(env, CONFIG_PRIVATE)
    use_config(env, legacy_config(private_repo=CONFIG_PRIVATE))
    interaction = make_interaction()
    await env.run(interaction)

    (url, payload), = env.session.posts
    assert url == config_private_url()
    assert payload["body"] == private_body()
    assert posts_to(env, LEGACY_REPO) == [] and posts_to(env, PRIVATE_REPO) == []


async def test_public_config_without_main_token_records_why_and_says_not_posted(env):
    tokens_for(env, PRIVATE_REPO)
    use_config(env, legacy_config(public=True, private_repo=PRIVATE_REPO))
    env.bot.decision_model = FakeModel()
    interaction = make_interaction(consent="public")
    await env.run(interaction)

    assert len(consent_messages(interaction)) == 1
    assert env.session.posts == []
    assert reply(interaction) == f"✅ Created report #1\n{NOT_POSTED}"
    assert await report_row(env.store) == (None, "private", "repo_token_missing")


async def test_invalid_config_without_main_token_records_why_and_says_not_posted(env):
    tokens_for(env)
    use_config(env, legacy_config(private_repo="not-a-repo"))
    interaction = make_interaction()
    await env.run(interaction)

    assert env.session.posts == [] and env.session.gets == []
    assert reply(interaction) == f"✅ Created report #1\n{NOT_POSTED}"
    assert await report_row(env.store) == (None, "private", "private_repo_invalid")


async def test_legacy_config_without_main_token_files_nothing_as_before(env):
    tokens_for(env)
    use_config(env, legacy_config())
    interaction = make_interaction()
    await env.run(interaction)

    assert env.session.posts == [] and env.session.gets == []
    assert reply(interaction) == "✅ Created report #1"
    assert await report_row(env.store) == (None, None, None)


# G: raw config types reach a blocked target on the report path.


@pytest.mark.parametrize("field, reason", [
    ("private_repo_invalid", "private_repo_invalid"), ("public_invalid", "public_flag_invalid"),
])
async def test_config_with_a_wrongly_typed_value_files_nothing(env, field, reason):
    cfg = legacy_config()
    setattr(cfg.github_issues, field, True)
    use_config(env, cfg)
    interaction = in_dm(make_interaction())
    await env.run(interaction)

    assert env.session.posts == [] and env.session.gets == []
    assert reply(interaction) == f"✅ Created report #1\n{NOT_POSTED}"
    assert await report_row(env.store) == (None, "private", reason)


@pytest.mark.parametrize("public, private_repo, blocked", [
    (True, 7, "private_repo_invalid"),
    (False, b"Org/Private", "private_repo_invalid"),
    ("false", None, "public_flag_invalid"),
    (2, None, "public_flag_invalid"),
    (1.0, None, "public_flag_invalid"),
    (None, None, None),
    (1, "Org/Private", None),
])
def test_normalised_target_rejects_wrongly_typed_values(public, private_repo, blocked):
    target = dc._normalised_report_target("Org/Main", public, private_repo)
    assert target.blocked == blocked


# I: a fallback adopting a disabled public row's policy never posts publicly.


async def disabled_public_row(store):
    await add_public_target(store, categories=["error"])
    await store.update_report_repo(GUILD, PROJECT, enabled=False)


async def test_fallback_adopting_a_disabled_public_row_files_nothing(env):
    await disabled_public_row(env.store)
    use_config(env, config_naming_public_repo())
    model = FakeModel()
    env.bot.decision_model = model
    interaction = make_interaction(consent="public")
    await env.run(interaction, category="suggestion")

    assert model.calls == [] and consent_messages(interaction) == []
    assert env.session.posts == []
    assert "not posted to GitHub" in reply(interaction)
    assert await report_row(env.store) == (None, "private", "target_disabled")
    target, enabled = await env.bot._resolve_report_target(GUILD, PROJECT, category="suggestion")
    assert (target.public, target.private_repo, enabled) == (True, PRIVATE_REPO, False)


async def test_fallback_row_disabled_during_consent_never_posts_publicly(env):
    await add_public_target(env.store, categories=["error"])
    use_config(env, config_naming_public_repo())
    env.bot.decision_model = FakeModel()
    interaction = make_interaction(consent="public")
    edit_row_during_consent(env, interaction, enabled=False)
    await env.run(interaction, category="suggestion")

    assert len(consent_messages(interaction)) == 1
    assert env.session.posts == []
    assert "not be posted to GitHub" in reply(interaction)
    assert await report_row(env.store) == (None, "private", "target_disabled")


async def test_interview_target_adopting_a_disabled_public_row_is_blocked(env):
    await disabled_public_row(env.store)
    await env.store.add_report_repo(
        guild_id=GUILD, name="Other", repo=PUBLIC_REPO, categories=["error"],
    )
    target = await env.bot._report_target(GUILD, "Other")
    assert target.blocked == "target_disabled" and not target.is_public


async def test_enabled_public_row_through_the_fallback_still_asks(env):
    await add_public_target(env.store, categories=["error"])
    use_config(env, config_naming_public_repo())
    target, enabled = await env.bot._resolve_report_target(GUILD, PROJECT, category="suggestion")
    assert target.is_public and enabled is True


# --- fourth council pass ------------------------------------------------------
# K: report target writes and filing are serialised by one lock.


def shared_lock(env) -> tuple[asyncio.Lock, asyncio.Event]:
    """A fresh lock for this test's loop on the report bot; the returned event
    is set whenever someone has to wait for it."""
    lock = asyncio.Lock()
    waiting = asyncio.Event()
    real_acquire = lock.acquire

    async def acquire():
        if lock.locked():
            waiting.set()
        return await real_acquire()

    lock.acquire = acquire
    env.monkeypatch.setitem(env.bot.__dict__, "_report_target_lock", lock)
    return lock, waiting


async def admin_commands(env, lock):
    """The real /report_admin commands on a bot sharing this test's storage and lock."""
    from tests.test_report_admin_visibility import ADMIN_ID, _commands
    from tests.test_report_admin_visibility import make_interaction as admin_interaction

    admin_bot, admin, _list = await _commands()
    env.monkeypatch.setattr(admin_bot, "storage", env.store, raising=False)
    env.monkeypatch.setattr(admin_bot, "cfg", SimpleNamespace(github_issues=None), raising=False)
    env.monkeypatch.setattr(
        admin_bot, "get_effective_permissions", lambda uid, i: (uid == ADMIN_ID, False), raising=False,
    )
    env.monkeypatch.setitem(admin_bot.__dict__, "_report_target_lock", lock)

    async def edit(**kwargs):
        interaction = admin_interaction(ADMIN_ID, GUILD)
        await admin["edit_repo"].callback(interaction, name=PROJECT, **kwargs)
        return interaction

    return edit


DEADLINE = 5.0


async def milestone(event: asyncio.Event, *workers, what: str) -> None:
    """Wait (bounded) for ``event``; a worker that ends first surfaces its
    exception, or fails the test."""
    waiter = asyncio.ensure_future(event.wait())
    try:
        await asyncio.wait({waiter, *workers}, timeout=DEADLINE, return_when=asyncio.FIRST_COMPLETED)
    finally:
        waiter.cancel()
    if event.is_set():
        return
    for worker in workers:
        if worker.done():
            worker.result()
            pytest.fail(f"a worker finished before {what}")
    pytest.fail(f"timed out waiting for {what}")


async def finish(*tasks, barriers=()) -> None:
    """Release every barrier, then cancel and await whatever is still running."""
    for barrier in barriers:
        barrier.set()
    for task in tasks:
        if not task.done():
            task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


async def plain_public_repo_row(store):
    """A legacy target naming the repository that will be made public."""
    await store.add_report_repo(guild_id=GUILD, name=PROJECT, repo=PUBLIC_REPO, categories=["error"])


async def test_admin_edit_during_filing_lands_after_the_filing(env):
    from app import report_filing

    await plain_public_repo_row(env.store)
    lock, waiting = shared_lock(env)
    edit = await admin_commands(env, lock)
    entered, release = asyncio.Event(), asyncio.Event()
    real_capped = report_filing.create_capped_issue

    async def held(*args, **kwargs):
        entered.set()
        await release.wait()
        return await real_capped(*args, **kwargs)

    env.monkeypatch.setattr(report_filing, "create_capped_issue", held)
    writes: list = []
    real_update = env.store.update_report_repo

    async def update(*args, **kwargs):
        writes.append(len(env.session.posts))
        return await real_update(*args, **kwargs)

    env.monkeypatch.setattr(env.store, "update_report_repo", update)
    interaction = make_interaction()
    filing = asyncio.create_task(env.run(interaction))
    editing = None
    try:
        await milestone(entered, filing, what="the filing to reach its POST")  # after the final resolve
        editing = asyncio.create_task(edit(public=True, private_repo=PRIVATE_REPO))
        # The edit passed its GitHub checks and waits for the lock.
        await milestone(waiting, filing, editing, what="the edit to wait for the lock")
        assert writes == [] and lock.locked()
        release.set()
        await asyncio.wait_for(filing, DEADLINE)
        admin_reply = await asyncio.wait_for(editing, DEADLINE)
    finally:
        await finish(filing, *([editing] if editing else []), barriers=(release,))

    assert writes == [1]  # stored only after the filing's POST
    (url, payload), = env.session.posts
    assert url == f"https://api.github.com/repos/{PUBLIC_REPO}/issues"
    assert payload["body"] == private_body()
    assert "Updated repo" in admin_reply.sent[0]
    assert await env.store.get_report_repo_visibility(GUILD, PROJECT) == (True, PRIVATE_REPO)


async def test_filing_waiting_for_an_admin_write_uses_the_new_target(env):
    await plain_public_repo_row(env.store)
    lock, waiting = shared_lock(env)
    edit = await admin_commands(env, lock)
    writing, release = asyncio.Event(), asyncio.Event()
    real_update = env.store.update_report_repo

    async def update(*args, **kwargs):
        writing.set()
        await release.wait()
        return await real_update(*args, **kwargs)

    env.monkeypatch.setattr(env.store, "update_report_repo", update)
    editing = asyncio.create_task(edit(public=True, private_repo=PRIVATE_REPO))
    filing = None
    try:
        await milestone(writing, editing, what="the admin write")  # it holds the lock, mid-write
        interaction = make_interaction(consent="public")
        env.bot.decision_model = FakeModel()
        filing = asyncio.create_task(env.run(interaction))
        # Decided for the old target; its filing waits for the lock.
        await milestone(waiting, editing, filing, what="the filing to wait for the lock")
        assert env.session.posts == []
        release.set()
        await asyncio.wait_for(editing, DEADLINE)
        await asyncio.wait_for(filing, DEADLINE)
    finally:
        await finish(editing, *([filing] if filing else []), barriers=(release,))

    assert consent_messages(interaction) == []  # decided for the legacy target
    assert posts_to(env, PUBLIC_REPO) == []
    (url, payload), = env.session.posts
    assert url == f"https://api.github.com/repos/{PRIVATE_REPO}/issues"
    assert payload["body"] == private_body()


async def test_lock_is_not_held_while_the_reporter_decides(env):
    await add_public_target(env.store)
    lock, _waiting = shared_lock(env)
    env.bot.decision_model = FakeModel()
    interaction = make_interaction(consent="public")
    seen: list = []
    real_send = interaction.followup.send.side_effect

    async def send(content=None, **kwargs):
        if isinstance(kwargs.get("view"), ReportConsentView):
            seen.append(lock.locked())
        return await real_send(content, **kwargs)

    interaction.followup.send = AsyncMock(side_effect=send)
    await env.run(interaction)

    assert seen == [False]
    assert posts_to(env, PUBLIC_REPO) != [] and not lock.locked()


async def test_legacy_filing_under_the_lock_is_unchanged(env):
    await env.store.add_report_repo(
        guild_id=GUILD, name=PROJECT, repo=PRIVATE_REPO, categories=["error"],
    )
    lock, waiting = shared_lock(env)
    interaction = make_interaction()
    await env.run(interaction)

    (url, payload), = env.session.posts
    assert url == f"https://api.github.com/repos/{PRIVATE_REPO}/issues"
    assert payload == {
        "title": f"[Error] {TITLE}", "body": private_body(), "labels": ["bug", "from-discord"],
    }
    assert reply(interaction) == (
        f"✅ Created report #1 for **{PROJECT}**\n"
        f"🔗 GitHub issue: https://github.com/{PRIVATE_REPO}/issues/9"
    )
    assert not lock.locked() and not waiting.is_set()


async def test_filing_that_runs_too_long_files_nothing_further(env, caplog):
    from app import report_filing

    await plain_public_repo_row(env.store)
    shared_lock(env)
    env.monkeypatch.setattr(dc, "_REPORT_FILING_LOCK_TIMEOUT", 0.01)
    never = asyncio.Event()

    async def stuck(*args, **kwargs):
        await never.wait()

    env.monkeypatch.setattr(report_filing, "create_capped_issue", stuck)
    locked_at_write: list = []
    real_set = env.bot._set_report_visibility_safely

    async def record_lock(*args, **kwargs):
        locked_at_write.append((args[-1], env.bot._report_target_guard().locked()))
        return await real_set(*args, **kwargs)

    env.monkeypatch.setattr(env.bot, "_set_report_visibility_safely", record_lock, raising=False)
    interaction = make_interaction()
    with caplog.at_level(logging.ERROR):
        await env.run(interaction)
    # CodeRabbit round 1: the filing_timeout write runs after the lock is released.
    assert ("filing_timeout", False) in locked_at_write

    assert env.session.posts == []
    # Adversarial pass (V): a distinct reason, and a reply that says the
    # report may or may not have reached GitHub.
    assert reply(interaction) == (
        f"✅ Created report #1 for **{PROJECT}**\n"
        "Report #1 was saved here, but posting it to GitHub timed out: "
        "it may or may not have reached GitHub."
    )
    assert (await report_row(env.store))[2] == "filing_timeout"
    assert any("did not finish" in r.getMessage() for r in caplog.records if r.levelno == logging.ERROR)
    assert not env.bot._report_target_guard().locked()


async def test_admin_edit_refused_when_the_target_changed_while_checking(env):
    await plain_public_repo_row(env.store)
    lock, _waiting = shared_lock(env)
    edit = await admin_commands(env, lock)
    real_acquire = lock.acquire

    async def acquire():
        # Another admin's change lands between the GitHub check and the write.
        await env.store.update_report_repo(GUILD, PROJECT, private_repo="Org/Other")
        return await real_acquire()

    lock.acquire = acquire
    interaction = await edit(public=True, private_repo=PRIVATE_REPO)

    assert "changed by someone else" in interaction.sent[0]
    assert await env.store.get_report_repo_visibility(GUILD, PROJECT) == (False, "Org/Other")


async def test_remove_repo_waits_for_the_lock(env):
    from tests.test_report_admin_visibility import ADMIN_ID, _commands
    from tests.test_report_admin_visibility import make_interaction as admin_interaction

    await plain_public_repo_row(env.store)
    lock, waiting = shared_lock(env)
    await admin_commands(env, lock)
    _bot, admin, _list = await _commands()
    await lock.acquire()
    interaction = admin_interaction(ADMIN_ID, GUILD)
    removing = asyncio.create_task(admin["remove_repo"].callback(interaction, name=PROJECT))
    try:
        await milestone(waiting, removing, what="remove_repo to wait for the lock")
        assert await env.store.get_report_repo(GUILD, PROJECT) is not None
        interaction.response.defer.assert_awaited_once()
        lock.release()
        await asyncio.wait_for(removing, DEADLINE)
    finally:
        if lock.locked() and not removing.done():
            lock.release()
        await finish(removing)
    assert await env.store.get_report_repo(GUILD, PROJECT) is None
    assert "Removed repo" in interaction.sent[0]


# --- adversarial pass ----------------------------------------------------------

SHARED_REPO = "Org/SharedRepo"


async def plain_shared_row(store):
    """This server's own plain row on a repository another server may protect."""
    await store.add_report_repo(guild_id=GUILD, name=PROJECT, repo=SHARED_REPO, categories=["error"])


async def test_own_plain_row_on_a_repo_protected_elsewhere_files_nothing(env, caplog):
    # M: the shared resolver blocks every resolved legacy target whose
    # repository another server protects, rows as well as the fallback.
    await plain_shared_row(env.store)
    await protect_elsewhere(env.store, repo=SHARED_REPO.lower())
    interaction = make_interaction()
    with caplog.at_level(logging.INFO):
        await env.run(interaction)

    assert env.session.posts == [] and env.session.gets == []
    assert reply(interaction) == f"✅ Created report #1 for **{PROJECT}**\n{NOT_POSTED}"
    assert await report_row(env.store) == (None, "private", "target_protected_elsewhere")
    assert PRIVATE_REPO not in caplog.text and str(OTHER_GUILD) not in caplog.text


async def test_own_plain_row_with_nothing_protected_files_the_exact_legacy_payload(env):
    await plain_shared_row(env.store)
    await env.store.add_report_repo(
        guild_id=OTHER_GUILD, name="Theirs", repo=SHARED_REPO, categories=["error"],
    )
    interaction = make_interaction()
    await env.run(interaction)

    (url, payload), = env.session.posts
    assert url == f"https://api.github.com/repos/{SHARED_REPO}/issues"
    assert payload == {
        "title": f"[Error] {TITLE}", "body": private_body(), "labels": ["bug", "from-discord"],
    }
    assert reply(interaction) == (
        f"✅ Created report #1 for **{PROJECT}**\n"
        f"🔗 GitHub issue: https://github.com/{SHARED_REPO}/issues/9"
    )


async def test_protected_target_changed_to_another_protected_one_is_redecided(env):
    # O: a change between protected targets keeps the re-decision (private).
    await add_public_target(env.store)
    env.bot.decision_model = FakeModel()
    interaction = make_interaction(consent="public")
    edit_row_during_consent(env, interaction, public=False)
    await env.run(interaction)

    (url, payload), = env.session.posts
    assert url == f"https://api.github.com/repos/{PRIVATE_REPO}/issues"
    assert payload["body"] == private_body()
    assert (await report_row(env.store))[1] == "private"


async def test_protected_target_downgraded_before_filing_files_nothing(env):
    # O: the filing-time read itself sees the downgrade (no consent wait).
    await add_public_target(env.store)
    env.bot.decision_model = FakeModel()
    real_resolver = env.bot._report_target_resolver

    def resolver(*args, **kwargs):
        resolve = real_resolver(*args, **kwargs)

        async def downgraded():
            await env.store.update_report_repo(
                GUILD, PROJECT, repo=LEGACY_REPO, public=False, clear_private_repo=True,
            )
            return await resolve()

        return downgraded

    env.monkeypatch.setattr(env.bot, "_report_target_resolver", resolver, raising=False)
    interaction = make_interaction(consent="private")
    await env.run(interaction)

    assert env.session.posts == []
    assert (await report_row(env.store))[1:] == ("private", "target_changed")


async def test_public_title_is_one_line_in_consent_and_issue(env):
    # R: the public title is public_report_title(title) in the consent
    # message and the public issue; screening keeps the title as given.
    await add_public_target(env.store)
    model = FakeModel()
    env.bot.decision_model = model
    raw_title = "Settings\rcrash on save"
    interaction = make_interaction(consent="public")
    await env.run(interaction, title=raw_title)

    assert model.calls == [report_model_state(screening_text(raw_title, DETAILS))]
    (consent,) = consent_messages(interaction)
    assert "Settings crash on save" in consent.content and "\r" not in consent.content
    (url, payload), = env.session.posts
    assert url == f"https://api.github.com/repos/{PUBLIC_REPO}/issues"
    assert payload["title"] == "[Error] Settings crash on save"
    # CodeRabbit round 1: the preview is the posted title and body exactly
    # (category prefix and automation marker line included).
    title_line = consent.content.split("\nTitle: ", 1)[1].split("\n", 1)[0]
    assert title_line == payload["title"]
    body = consent.content.split("```\n", 1)[1].rsplit("\n```", 1)[0]
    assert body.rstrip("\n") == payload["body"].rstrip("\n")


async def test_filing_that_got_its_url_keeps_it_past_the_time_limit(env):
    # V(1), CodeRabbit round 1: once GitHub has answered, the lock is
    # released and the bookkeeping runs outside it; however slow, it is let
    # finish, so the URL is stored and shown, never reported as a timeout.
    # The time limit is driven by signals, not by wall-clock budgets.
    await plain_public_repo_row(env.store)
    lock, _waiting = shared_lock(env)
    edit = await admin_commands(env, lock)
    bookkeeping, proceed = asyncio.Event(), asyncio.Event()
    real_complete = env.store.complete_report_issue_slot

    async def slow_complete(*args, **kwargs):
        bookkeeping.set()  # after the fake POST returned
        await proceed.wait()
        return await real_complete(*args, **kwargs)

    env.monkeypatch.setattr(env.store, "complete_report_issue_slot", slow_complete)
    interaction = make_interaction()
    filing = asyncio.create_task(env.run(interaction))
    try:
        await milestone(bookkeeping, filing, what="the bookkeeping after the POST")
        # The lock is free: an admin write lands while the bookkeeping waits.
        admin_reply = await asyncio.wait_for(edit(categories="error"), DEADLINE)
        assert "Updated repo" in admin_reply.sent[0]
        # The time limit runs out now, after GitHub answered: nothing changes.
        env.monkeypatch.setattr(dc, "_REPORT_FILING_LOCK_TIMEOUT", 0)
        proceed.set()
        await asyncio.wait_for(filing, DEADLINE)
    finally:
        await finish(filing, barriers=(proceed,))

    issue_url = f"https://github.com/{PUBLIC_REPO}/issues/9"
    assert reply(interaction) == f"✅ Created report #1 for **{PROJECT}**\n🔗 GitHub issue: {issue_url}"
    row = await report_row(env.store)
    assert row[0] == issue_url and row[2] != "filing_timeout"
    assert not lock.locked()


async def test_external_cancel_after_github_answered_keeps_the_url(env):
    # CodeRabbit round 1 (A3): a filing cancelled from outside after GitHub
    # accepted the issue still stores the issue's link on the saved report.
    await plain_public_repo_row(env.store)
    shared_lock(env)
    bookkeeping, proceed = asyncio.Event(), asyncio.Event()
    real_complete = env.store.complete_report_issue_slot
    children: list = []

    async def slow_complete(*args, **kwargs):
        children.append(asyncio.current_task())  # the bot's shielded filing task
        bookkeeping.set()
        await proceed.wait()
        return await real_complete(*args, **kwargs)

    env.monkeypatch.setattr(env.store, "complete_report_issue_slot", slow_complete)
    filing = asyncio.create_task(env.run(make_interaction()))
    try:
        await milestone(bookkeeping, filing, what="the bookkeeping after the POST")
        filing.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(filing, DEADLINE)
    finally:
        await finish(filing, barriers=(proceed,))
        # The filing task finishes its bookkeeping in the background: join it.
        if children:
            await asyncio.wait_for(asyncio.gather(*children, return_exceptions=True), DEADLINE)
    assert (await report_row(env.store))[0] == f"https://github.com/{PUBLIC_REPO}/issues/9"


async def test_github_not_answering_in_time_records_filing_timeout(env):
    # V(2): the request's own time limit (no answer from GitHub).
    import aiohttp

    await plain_public_repo_row(env.store)

    class _NoAnswer:
        def __init__(self, *a, **k):
            pass

        def post(self, *a, **k):
            raise aiohttp.ServerTimeoutError()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

    env.monkeypatch.setattr(github_issues.aiohttp, "ClientSession", _NoAnswer)
    interaction = make_interaction()
    await env.run(interaction)

    assert reply(interaction) == (
        f"✅ Created report #1 for **{PROJECT}**\n"
        "Report #1 was saved here, but posting it to GitHub timed out: "
        "it may or may not have reached GitHub."
    )
    assert (await report_row(env.store))[2] == "filing_timeout"


# --- CodeRabbit round 1: an unlisted category on a disabled or blocked row -------


async def _row_with_unlisted_category(store, *, repo, enabled=True, **visibility):
    await store.add_report_repo(
        guild_id=GUILD, name=PROJECT, repo=repo, categories=["suggestion"], **visibility,
    )
    if not enabled:
        await store.update_report_repo(GUILD, PROJECT, enabled=False)


async def test_blocked_row_on_the_fallback_repo_blocks_the_fallback(env):
    # (a) Same repository: the row's policy applies, even when the config
    # has a private repository of its own.
    await _row_with_unlisted_category(env.store, repo=LEGACY_REPO)
    async with env.store.get_connection() as db:
        await db.execute("UPDATE report_repos SET private_repo = 'not a repo' WHERE name = ?", (PROJECT,))
        await db.commit()
    use_config(env, legacy_config(private_repo=CONFIG_PRIVATE))
    interaction = make_interaction()
    await env.run(interaction)

    assert env.session.posts == []
    assert await report_row(env.store) == (None, "private", "private_repo_invalid")


async def test_disabled_public_row_on_the_fallback_repo_files_nothing(env):
    # (a) Same repository: the disabled public row's policy (with its
    # enabled flag) applies, so nothing is filed.
    await _row_with_unlisted_category(
        env.store, repo=LEGACY_REPO, enabled=False, public=True, private_repo=PRIVATE_REPO,
    )
    use_config(env, legacy_config())
    interaction = make_interaction()
    await env.run(interaction)

    assert env.session.posts == []
    assert await report_row(env.store) == (None, "private", "target_disabled")


async def test_disabled_row_on_another_repo_leaves_the_fallback_to_its_own_policy(env):
    # (b) A different repository: the config target under its own policy.
    await _row_with_unlisted_category(
        env.store, repo=PUBLIC_REPO, enabled=False, public=True, private_repo=PRIVATE_REPO,
    )
    use_config(env, legacy_config())
    interaction = make_interaction()
    await env.run(interaction)

    (url, payload), = env.session.posts
    assert url == f"https://api.github.com/repos/{LEGACY_REPO}/issues"
    assert payload["body"] == private_body()


# --- CodeRabbit round 1 (A2): an uncertain public filing never names the reporter


def _post_fails(env, exc_factory):
    real_post = env.session.post

    def post(self, url, json=None, headers=None):
        env.session.posts.append((url, json))
        raise exc_factory()

    env.monkeypatch.setattr(env.session, "post", post)
    return real_post


@pytest.mark.parametrize("failure", ["timeout", "uncertain"])
async def test_uncertain_public_filing_note_does_not_name_reporter(env, failure):
    import aiohttp

    await add_public_target(env.store)
    env.bot.decision_model = FakeModel()
    _post_fails(
        env,
        aiohttp.ServerTimeoutError if failure == "timeout"
        else (lambda: aiohttp.ClientConnectionError("connection reset")),
    )
    interaction = make_interaction(consent="public")
    await env.run(interaction)

    assert posts_to(env, PUBLIC_REPO) != []
    text = note(interaction)
    assert f"<@{USER_ID}>" not in text and "Alice" not in text
    assert "https://github.com" not in text


async def test_public_filing_rejected_by_github_still_names_reporter(env):
    # Confirmed non-creation (GitHub said no): the note is as before.
    env.monkeypatch.setattr(github_issues.aiohttp, "ClientSession", make_session(post_status=422))
    env.session = github_issues.aiohttp.ClientSession
    await add_public_target(env.store)
    env.bot.decision_model = FakeModel()
    interaction = make_interaction(consent="public")
    await env.run(interaction)

    assert f"<@{USER_ID}>" in note(interaction)


async def test_public_filing_past_the_time_limit_note_does_not_name_reporter(env):
    from app import report_filing

    await add_public_target(env.store)
    env.bot.decision_model = FakeModel()
    shared_lock(env)
    never = asyncio.Event()
    started = asyncio.Event()

    async def stuck(*args, **kwargs):
        started.set()
        await never.wait()

    env.monkeypatch.setattr(report_filing, "create_capped_issue", stuck)
    env.monkeypatch.setattr(dc, "_REPORT_FILING_LOCK_TIMEOUT", 0.01)
    interaction = make_interaction(consent="public")
    await env.run(interaction)

    # Whether or not the POST had begun, the decision was public: the note
    # is anonymous (fail closed).
    assert (await report_row(env.store))[2] == "filing_timeout"
    text = note(interaction)
    assert f"<@{USER_ID}>" not in text and "Alice" not in text


# --- CodeRabbit round 2 (R1): a disabled github_issues never files ------------


def disabled_config():
    return SimpleNamespace(github_issues=GitHubIssuesSettings(
        enabled=False, repo=LEGACY_REPO, create_for_categories=["error"],
    ))


async def test_disabled_fallback_files_nothing_as_before(env):
    # As on origin/main: github_issues.enabled false means no fallback
    # client, so a report with no project row is saved and nothing is posted,
    # even with a token in the environment.
    env.bot.cfg = disabled_config()
    interaction = make_interaction()
    await env.run(interaction)

    assert env.session.posts == [] and env.session.gets == []
    assert reply(interaction) == "✅ Created report #1"
    assert await report_row(env.store) == (None, None, None)


async def test_disabled_fallback_for_an_unlisted_category_files_nothing(env):
    await env.store.add_report_repo(
        guild_id=GUILD, name=PROJECT, repo=PRIVATE_REPO, categories=["suggestion"],
    )
    env.bot.cfg = disabled_config()
    interaction = make_interaction()
    await env.run(interaction)

    assert env.session.posts == []
    assert reply(interaction) == f"✅ Created report #1 for **{PROJECT}**"


async def test_guild_row_files_whatever_the_fallback_flag(env):
    await env.store.add_report_repo(
        guild_id=GUILD, name=PROJECT, repo=PRIVATE_REPO, categories=["error"],
    )
    env.bot.cfg = disabled_config()
    interaction = make_interaction()
    await env.run(interaction)

    (url, _payload), = env.session.posts
    assert url == f"https://api.github.com/repos/{PRIVATE_REPO}/issues"


async def test_disabled_fallback_files_nothing_on_the_interview_path(env):
    env.bot.cfg = disabled_config()
    target = await env.bot._report_target(GUILD, None)
    assert not dc._report_target_fileable(target)


async def test_lost_answer_on_a_public_report_is_uncertain(env):
    # R4 on /report project: no URL, outcome uncertain.
    await add_public_target(env.store)
    env.bot.decision_model = FakeModel()

    async def lost(self, **kwargs):
        self.last_create_outcome = "uncertain"
        return None

    env.monkeypatch.setattr(github_issues.GitHubIssueClient, "create_issue", lost)
    interaction = make_interaction(consent="public")
    await env.run(interaction)

    text = reply(interaction)
    assert "may or may not have reached GitHub" in text and "could not be posted" not in text


async def test_rejected_public_report_stays_could_not_be_posted(env):
    env.monkeypatch.setattr(github_issues.aiohttp, "ClientSession", make_session(post_status=422))
    await add_public_target(env.store)
    env.bot.decision_model = FakeModel()
    interaction = make_interaction(consent="public")
    await env.run(interaction)

    assert "could not be posted" in reply(interaction)


async def test_public_filing_answered_5xx_is_uncertain(env):
    # R4: GitHub's 5xx does not say the issue was not created.
    env.monkeypatch.setattr(github_issues.aiohttp, "ClientSession", make_session(post_status=500))
    await add_public_target(env.store)
    env.bot.decision_model = FakeModel()
    interaction = make_interaction(consent="public")
    await env.run(interaction)

    text = reply(interaction)
    assert "may or may not have reached GitHub" in text
    assert f"<@{USER_ID}>" not in note(interaction)


async def test_suggestion_is_filed_to_a_project_that_stored_the_retired_other(env):
    """A project saved with ["error", "other"] takes a suggestion itself.
    There is no config fallback here (``github_issues`` is None), so a
    project that refused the category would give no target at all."""
    await env.store.add_report_repo(guild_id=GUILD, name=PROJECT, repo=PRIVATE_REPO)
    async with env.store.get_connection() as db:
        await db.execute("UPDATE report_repos SET categories = ?", ('["error", "other"]',))
        await db.commit()
    assert env.bot.cfg.github_issues is None
    target, enabled = await env.bot._resolve_report_target(GUILD, PROJECT, category="suggestion")
    assert target is not None and enabled
    assert target.repo == PRIVATE_REPO and target.is_legacy


# --- the bot command bridge: no buttons --------------------------------------


def bridge_interaction(*, as_itself: bool):
    """A bot-bridge interaction (no buttons can be pressed). ``as_itself``:
    the allowlisted bot reports as itself; otherwise a requester_id named a
    person and the bot reports on their behalf."""
    interaction = make_interaction()
    bot_author = SimpleNamespace(id=999, bot=True)
    interaction.message = SimpleNamespace(author=bot_author)
    interaction._bridge_invocation = True
    if as_itself:
        interaction.user = SimpleNamespace(
            id=999, bot=True, display_name="TestBot", name="testbot",
            discriminator="0", mention="<@999>",
        )
    return interaction


async def test_bridge_bot_reporting_as_itself_files_publicly_on_visibility_public(env):
    await add_public_target(env.store)
    env.bot.decision_model = FakeModel()
    interaction = bridge_interaction(as_itself=True)
    await env.run(interaction, visibility="public")

    assert consent_messages(interaction) == []
    (url, payload), = env.session.posts
    assert url == f"https://api.github.com/repos/{PUBLIC_REPO}/issues"
    assert "testbot" not in payload["body"] and "TestBot" not in payload["body"]
    assert (await report_row(env.store))[1:] == ("public", "consented")


async def test_bridge_bot_without_visibility_public_files_privately_without_waiting(env):
    await add_public_target(env.store)
    env.bot.decision_model = FakeModel()
    interaction = bridge_interaction(as_itself=True)
    await env.run(interaction)

    assert consent_messages(interaction) == []
    (url, _payload), = env.session.posts
    assert url == f"https://api.github.com/repos/{PRIVATE_REPO}/issues"
    assert (await report_row(env.store))[1:] == ("private", "no_consent")


async def test_bridge_report_for_a_person_never_files_publicly(env):
    await add_public_target(env.store)
    env.bot.decision_model = FakeModel()
    interaction = bridge_interaction(as_itself=False)
    await env.run(interaction, visibility="public")

    assert consent_messages(interaction) == []
    (url, _payload), = env.session.posts
    assert url == f"https://api.github.com/repos/{PRIVATE_REPO}/issues"
    assert (await report_row(env.store))[1:] == ("private", "no_consent")


async def test_bridge_arguments_become_choices_and_a_similar_report_does_not_block(env):
    """The bridge passes text; the command's Choice parameters get Choices.
    A similar existing report would open a picker nobody can press, so a
    bridged report is filed as a new one."""
    await add_public_target(env.store, categories=("error", "suggestion"))
    await env.store.create_report(guild_id=GUILD, user_id=1, category="suggestion", title=TITLE, details=DETAILS)
    env.bot.decision_model = FakeModel()
    cmd = env.cmd
    kwargs = env.bot._build_bridge_command_kwargs(
        cmd,
        named_args={"project": PROJECT, "category": "Suggestion", "title": TITLE,
                    "details": DETAILS, "visibility": "public"},
        positional_args=[],
    )
    assert kwargs["category"].value == "suggestion" and kwargs["visibility"].value == "public"
    with pytest.raises(ValueError, match="Use one of"):
        env.bot._build_bridge_command_kwargs(
            cmd, named_args={"project": PROJECT, "category": "other", "title": "t"}, positional_args=[],
        )
    interaction = bridge_interaction(as_itself=True)
    await cmd.callback(interaction, **kwargs)

    (url, _payload), = env.session.posts
    assert url == f"https://api.github.com/repos/{PUBLIC_REPO}/issues"
    assert (await report_row(env.store, report_id=2))[1:] == ("public", "consented")


# --- issue 15: GitHub answered 201 but the body with the link was unreadable --


def _created_but_body_unreadable(env, exc_factory):
    def post(self, url, json=None, headers=None):
        env.session.posts.append((url, json))

        class R(_Resp):
            async def json(self):
                raise exc_factory()

        return R(201, {})

    env.monkeypatch.setattr(env.session, "post", post)


@pytest.mark.parametrize("exc_factory", [asyncio.TimeoutError, lambda: ValueError("truncated")])
async def test_public_report_created_without_a_readable_link_says_created(env, exc_factory):
    await add_public_target(env.store)
    env.bot.decision_model = FakeModel()
    _created_but_body_unreadable(env, exc_factory)
    interaction = make_interaction(consent="public")
    await env.run(interaction)

    assert posts_to(env, PUBLIC_REPO) != []
    text = reply(interaction)
    assert "the issue was created on GitHub" in text and "do not submit it again" in text
    assert "may or may not" not in text and "could not be posted" not in text
    # A public issue exists: the channel note stays anonymous.
    assert f"<@{USER_ID}>" not in note(interaction)


@pytest.mark.parametrize("exc_factory", [asyncio.TimeoutError, lambda: ValueError("truncated")])
async def test_private_report_created_without_a_readable_link_says_created(env, exc_factory):
    await env.store.add_report_repo(
        guild_id=GUILD, name=PROJECT, repo=PRIVATE_REPO, categories=["error"],
    )
    _created_but_body_unreadable(env, exc_factory)
    interaction = make_interaction()
    await env.run(interaction)

    text = reply(interaction)
    assert "the issue was created on GitHub" in text and "do not submit it again" in text
    assert "may or may not" not in text and "could not be posted" not in text
    assert "failed" not in text.lower()


async def test_filing_deadline_after_a_201_says_the_issue_was_created(env):
    # CodeRabbit on the 0.26.6 PR: GitHub answered 201 and only the body was
    # cut off by the filing deadline. The issue exists, so the reply must not
    # say it "may or may not" have reached GitHub.
    from app import report_filing

    await plain_public_repo_row(env.store)
    shared_lock(env)
    env.monkeypatch.setattr(dc, "_REPORT_FILING_LOCK_TIMEOUT", 0.01)
    never = asyncio.Event()

    async def stuck_after_201(*args, outcome=None, **kwargs):
        outcome["sending"] = True
        try:
            await never.wait()
        finally:
            # What create_capped_issue records when create_issue is cancelled
            # after the 201 status line.
            outcome["outcome"] = "created_no_link"

    env.monkeypatch.setattr(report_filing, "create_capped_issue", stuck_after_201)
    interaction = make_interaction()
    await env.run(interaction)

    text = reply(interaction)
    assert "the issue was created on GitHub" in text
    assert "please do not submit it again" in text
    assert "may or may not" not in text
    assert (await report_row(env.store))[2] == "filing_timeout"
