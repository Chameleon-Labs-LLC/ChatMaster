"""Public-safe filing for the interview, thread-conversion and AI chat paths.

The real view and command callbacks are driven: the /report group is harvested
once by running BBSBot.setup_hook on a bare bot with a recording command tree,
as in tests/test_report_project_visibility.py. GitHub is faked at the aiohttp
layer and Storage is real.
"""
from __future__ import annotations

import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from discord import app_commands

import app.discord_client as dc
import app.report_interview as report_interview
from app import github_issues
from app.conversation_router import ConversationRouter
from app.github_issues import SKIP_AGENT_MARKER
from app.report_interview import format_draft_for_github
from app.report_notes import PRIVATE_LINK_NOTE
from app.report_visibility import (
    REPORT_QUESTIONS,
    build_public_body_for_draft,
    screening_text_for_draft,
)
from app.storage import Storage
from app.tools import ReportCreationRequest
from tests.test_report_project_visibility import (
    CHOSE_PRIVATE_SENTENCE,
    FLAGGED_SENTENCE,
    GUILD,
    PRIVATE_REPO,
    PROJECT,
    PUBLIC_REPO,
    SERVER,
    USER_ID,
    FakeModel,
    assert_no_private_repo,
    consent_messages,
    make_interaction,
    make_session,
    reply,
)

TITLE = "Settings page crashes"
DETAILS = "Pressing Save on the settings page closes the app."
PRIVATE_URL = f"https://github.com/{PRIVATE_REPO}/issues/9"
PUBLIC_URL = f"https://github.com/{PUBLIC_REPO}/issues/9"
FIELDS = {"steps_to_reproduce": ["Open settings", "Press Save"], "frequency": "Always"}
GUILD_OBJ = SimpleNamespace(id=GUILD, name=SERVER)


# --- harvesting the real /report group ---------------------------------------

_HARVEST: dict = {}


async def _report_group():
    if _HARVEST:
        return _HARVEST["bot"], _HARVEST["group"]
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
    _HARVEST.update(bot=bot, group=group)
    return bot, group


def _command(group, name):
    return next(c for c in group.commands if c.name == name)


# --- environment -------------------------------------------------------------

_INSTANCE_ATTRS = (
    "_notify_admins_mods_report", "get_guild", "_log_chat_report_notification",
)


@pytest.fixture
async def env(tmp_path, monkeypatch):
    store = Storage(str(tmp_path / "t.sqlite3"))
    await store.init()
    bot, group = await _report_group()
    monkeypatch.setattr(github_issues, "resolve_github_token", lambda repo: "t")
    session = make_session()
    monkeypatch.setattr(github_issues.aiohttp, "ClientSession", session)
    monkeypatch.setattr(dc, "upload_report_asset", AsyncMock(return_value=(None, None)))

    issue_calls: list = []
    real_create_issue = github_issues.GitHubIssueClient.create_issue

    async def spy_create_issue(self, **kwargs):
        issue_calls.append((self.repo, kwargs))
        return await real_create_issue(self, **kwargs)

    monkeypatch.setattr(github_issues.GitHubIssueClient, "create_issue", spy_create_issue)

    bot.storage = store
    bot.llm_client = None
    bot.github_issues = None
    bot.decision_model = None
    bot.cfg = SimpleNamespace(github_issues=None, llm=SimpleNamespace(admin_user_ids=[]))
    bot.conversation_router = ConversationRouter()
    bot._sessions = {}
    bot._notify_admins_mods_report = AsyncMock()
    bot._log_chat_report_notification = AsyncMock()
    bot.get_guild = lambda gid: GUILD_OBJ if gid == GUILD else None

    yield SimpleNamespace(
        bot=bot, group=group, store=store, session=session, issue_calls=issue_calls,
        monkeypatch=monkeypatch,
    )
    for name in _INSTANCE_ATTRS:
        bot.__dict__.pop(name, None)
    await store.close_all_connections()


async def add_target(store, *, public: bool, categories=("error", "suggestion")):
    if public:
        await store.add_report_repo(
            guild_id=GUILD, name=PROJECT, repo=PUBLIC_REPO, categories=list(categories),
            public=True, private_repo=PRIVATE_REPO,
        )
    else:
        await store.add_report_repo(
            guild_id=GUILD, name=PROJECT, repo=PRIVATE_REPO, categories=list(categories),
        )


async def make_draft(store, *, title=TITLE, description=DETAILS, fields=None,
                     category="error", attachment=False) -> dict:
    draft_id = await store.create_report_draft(
        guild_id=GUILD, user_id=USER_ID, channel_id=100, project=PROJECT, category=category,
    )
    await store.update_report_draft(
        draft_id, title=title, description=description, fields=dict(FIELDS if fields is None else fields),
    )
    if attachment:
        await store.add_draft_attachment(
            draft_id, filename="shot.png", url="https://cdn.example/shot.png",
            discord_url="https://cdn.example/shot.png",
        )
    return await store.get_report_draft(draft_id)


async def press_preview_submit(env, draft, interaction):
    """Show the interview's channel preview and press its Submit button."""
    message = SimpleNamespace(reply=AsyncMock())
    await env.bot._show_interview_submit_preview(message, draft)
    view = message.reply.await_args.kwargs["view"]
    submit = next(item for item in view.children if getattr(item, "label", None) == "Submit")
    await submit.callback(interaction)
    return view


async def suggest_and_submit(env, interaction, *, title=TITLE, description=DETAILS, fields=None):
    """Run /report suggest with text, then press Submit on its ephemeral draft."""

    async def extract(text, draft, llm):
        return {"title": title, "description": description, **(fields or {})}

    env.monkeypatch.setattr(dc, "extract_from_message", extract)
    starter = make_interaction()
    starter.channel_id = 100
    await _command(env.group, "suggest").callback(starter, text="please add this", project=PROJECT)
    (sent,) = starter.sent
    view = sent.kwargs["view"]
    submit = next(item for item in view.children if getattr(item, "label", None) == "Submit")
    await submit.callback(interaction)
    return await env.store.get_report_draft(1), view


async def convert_thread(env, *, contributors=True) -> dict:
    """Run /report from-thread on a two-message thread; return the stored draft."""
    synthesis = {
        "title": TITLE, "description": DETAILS, "category": "error", "fields": dict(FIELDS),
        "contributors": (
            [{"display_name": "Bob", "contribution_summary": "Confirmed it"}] if contributors else []
        ),
    }
    env.monkeypatch.setattr(report_interview, "synthesize_thread", AsyncMock(return_value=synthesis))

    async def history(limit=100, oldest_first=True):
        for author, content in (("Alice", "It crashes"), ("Bob", "Same here")):
            yield SimpleNamespace(
                author=SimpleNamespace(id=hash(author) % 1000, bot=False, display_name=author),
                content=content,
                created_at=SimpleNamespace(isoformat=lambda: "2026-12-12T00:00:00"),
            )

    thread = SimpleNamespace(id=777, name="crash-thread", history=history)
    interaction = make_interaction()
    interaction.channel_id = 100
    await _command(env.group, "from-thread").callback(interaction, project=PROJECT, thread=thread)
    return await env.store.get_report_draft(1)


def chat_message(user):
    return SimpleNamespace(
        id=5001, author=user, guild=SimpleNamespace(id=GUILD),
        channel=SimpleNamespace(id=100, name="general"),
        content="file a bug for Proj", attachments=[],
        reply=AsyncMock(return_value=SimpleNamespace(delete=AsyncMock())),
    )


def chat_user():
    return make_interaction().user


async def chat_direct(env):
    user = chat_user()
    return await env.bot._execute_report_creation(
        ReportCreationRequest(PROJECT, "error", TITLE, DETAILS),
        GUILD_OBJ, user, message=chat_message(user), skip_confirmation=True,
    )


async def chat_confirmed(env):
    user = chat_user()
    message = chat_message(user)
    result = await env.bot._execute_report_creation(
        ReportCreationRequest(PROJECT, "error", TITLE, DETAILS), GUILD_OBJ, user, message=message,
    )
    assert result == ""
    view = message.reply.await_args.kwargs["view"]
    confirm = next(item for item in view.children if getattr(item, "label", None) == "Confirm")
    interaction = make_interaction()
    interaction.response.edit_message = AsyncMock()
    await confirm.callback(interaction)
    return interaction


async def report_rows(store):
    async with store.get_connection() as db:
        async with db.execute(
            "SELECT id, github_issue_url, visibility, visibility_reason FROM reports ORDER BY id"
        ) as cur:
            return await cur.fetchall()


def private_issue_kwargs(draft, *, category="error") -> dict:
    return {
        "title": draft["title"],
        "body": format_draft_for_github(draft, "Alice Full", "alice_the_reporter"),
        "category": category,
        "reporter": "alice_the_reporter",
        "reporter_display_name": "Alice Full",
        "reporter_user_id": USER_ID,
        "server": SERVER,
        "skip_agent": False,
    }


def chat_issue_kwargs() -> dict:
    return {
        "title": TITLE,
        "body": f"**Reported by:** Alice Full (`alice_the_reporter`)\n\n{DETAILS}",
        "category": "error",
        "reporter": "alice_the_reporter",
        "reporter_display_name": "Alice Full",
        "reporter_user_id": USER_ID,
        "server": SERVER,
        "extra_labels": None,
        "skip_agent": False,
    }


def notified(env) -> dict:
    env.bot._notify_admins_mods_report.assert_awaited_once()
    return env.bot._notify_admins_mods_report.await_args.kwargs


def channel_note(interaction) -> str:
    interaction.channel.send.assert_awaited_once()
    return interaction.channel.send.await_args.args[0]


# --- regression: a target that is not public behaves exactly as before -------


@pytest.mark.parametrize("path", ["preview", "suggest"])
async def test_interview_private_target_unchanged(env, path):
    await add_target(env.store, public=False)
    model = FakeModel()
    env.bot.decision_model = model
    interaction = make_interaction()
    if path == "preview":
        draft = await make_draft(env.store)
        await press_preview_submit(env, draft, interaction)
        category = "error"
    else:
        draft, _ = await suggest_and_submit(env, interaction)
        category = "suggestion"

    assert consent_messages(interaction) == []
    assert model.calls == []
    assert env.issue_calls == [(PRIVATE_REPO, private_issue_kwargs(draft, category=category))]
    (url, payload), = env.session.posts
    assert url == f"https://api.github.com/repos/{PRIVATE_REPO}/issues"
    assert reply(interaction) == f"✅ Created report **#1** for **{PROJECT}**\n🔗 {PRIVATE_URL}"
    note = channel_note(interaction)
    assert "https://github.com" not in note and f"<@{USER_ID}>" in note
    kwargs = notified(env)
    assert kwargs["github_url"] == PRIVATE_URL and kwargs["full_text"] is None
    assert kwargs.get("reporter_sees_link", True) is True
    rows = await report_rows(env.store)
    assert [r[:2] for r in rows] == [(1, PRIVATE_URL)]
    assert (await env.store.get_report_draft(draft["id"]))["status"] == "submitted"


async def test_thread_conversion_private_target_unchanged(env):
    await add_target(env.store, public=False)
    model = FakeModel()
    env.bot.decision_model = model
    draft = await convert_thread(env)
    interaction = make_interaction()
    await press_preview_submit(env, draft, interaction)

    assert consent_messages(interaction) == []
    assert model.calls == []
    assert env.issue_calls == [(PRIVATE_REPO, private_issue_kwargs(draft))]
    assert "Discussion Participants" in env.issue_calls[0][1]["body"]
    assert reply(interaction) == f"✅ Created report **#1** for **{PROJECT}**\n🔗 {PRIVATE_URL}"
    assert notified(env)["github_url"] == PRIVATE_URL


async def test_chat_direct_private_target_unchanged(env):
    await add_target(env.store, public=False)
    model = FakeModel()
    env.bot.decision_model = model
    result = await chat_direct(env)

    assert model.calls == []
    assert env.issue_calls == [(PRIVATE_REPO, chat_issue_kwargs())]
    assert result == f"✅ Created report **#1** for **{PROJECT}**\n{PRIVATE_LINK_NOTE}"
    kwargs = notified(env)
    assert kwargs["github_url"] == PRIVATE_URL
    assert kwargs.get("reporter_sees_link", True) is True
    rows = await report_rows(env.store)
    assert [r[:2] for r in rows] == [(1, PRIVATE_URL)]


async def test_chat_confirmed_private_target_unchanged(env):
    await add_target(env.store, public=False)
    model = FakeModel()
    env.bot.decision_model = model
    interaction = await chat_confirmed(env)

    assert model.calls == []
    assert env.issue_calls == [(PRIVATE_REPO, chat_issue_kwargs())]
    assert reply(interaction) == (
        f"✅ Created report **#1** for **{PROJECT}**\n🔗 GitHub issue: {PRIVATE_URL}"
    )
    note = channel_note(interaction)
    assert "https://github.com" not in note and f"<@{USER_ID}>" in note
    kwargs = notified(env)
    assert kwargs["github_url"] == PRIVATE_URL
    assert kwargs.get("reporter_sees_link", True) is True


async def test_only_owner_can_submit_still_holds(env):
    await add_target(env.store, public=True)
    env.bot.decision_model = FakeModel()
    draft = await make_draft(env.store)
    other = make_interaction(consent="public")
    other.user = SimpleNamespace(id=USER_ID + 1, display_name="Mallory", name="mallory",
                                 discriminator="0", mention="<@1002>")
    await press_preview_submit(env, draft, other)

    assert "Only the person" in reply(other)
    assert consent_messages(other) == []
    assert env.session.posts == []
    assert await report_rows(env.store) == []
    assert (await env.store.get_report_draft(draft["id"]))["status"] == "active"


# --- interview on a public target --------------------------------------------


@pytest.mark.parametrize("path", ["preview", "suggest"])
async def test_interview_eligible_asks_then_posts_publicly(env, path, caplog):
    await add_target(env.store, public=True)
    model = FakeModel()
    env.bot.decision_model = model
    interaction = make_interaction(consent="public")
    with caplog.at_level(logging.INFO):
        if path == "preview":
            draft = await make_draft(env.store)
            await press_preview_submit(env, draft, interaction)
            category = "error"
        else:
            draft, _ = await suggest_and_submit(env, interaction)
            category = "suggestion"

    assert model.calls == [screening_text_for_draft(draft)]
    (consent,) = consent_messages(interaction)
    assert consent.kwargs["ephemeral"] is True
    mentions = consent.kwargs["allowed_mentions"]
    assert not (mentions.everyone or mentions.users or mentions.roles)
    public_body = build_public_body_for_draft(report_id=1, draft=draft)
    # The preview has no report number yet; the posted body differs only there.
    assert DETAILS in consent.content and "Report #(assigned on filing)" in consent.content
    assert "Report #1" not in consent.content

    (url, payload), = env.session.posts
    assert url == f"https://api.github.com/repos/{PUBLIC_REPO}/issues"
    assert payload["body"] == public_body + f"\n{SKIP_AGENT_MARKER}\n"
    assert payload["title"] == f"[{category.capitalize()}] {draft['title']}"
    for private in ("Alice Full", "alice_the_reporter", SERVER, str(USER_ID)):
        assert private not in payload["body"] and private not in payload["title"]

    text = reply(interaction)
    assert PUBLIC_URL in text and FLAGGED_SENTENCE not in text
    rows = await report_rows(env.store)
    assert rows == [(1, PUBLIC_URL, "public", "consented")]
    kwargs = notified(env)
    assert kwargs["github_url"] == PUBLIC_URL and kwargs["reporter_sees_link"] is True
    note = channel_note(interaction)
    assert PUBLIC_URL in note and f"<@{USER_ID}>" not in note
    assert (await env.store.get_report_draft(draft["id"]))["status"] == "submitted"

    decision_lines = [r for r in caplog.records if "visibility decision" in r.getMessage()]
    assert len(decision_lines) == 1 and decision_lines[0].levelno == logging.INFO
    assert TITLE not in caplog.text and DETAILS not in caplog.text


@pytest.mark.parametrize("path", ["preview", "suggest"])
async def test_interview_consent_private_files_in_private_repo(env, path):
    await add_target(env.store, public=True)
    env.bot.decision_model = FakeModel()
    interaction = make_interaction(consent="private")
    if path == "preview":
        draft = await make_draft(env.store)
        await press_preview_submit(env, draft, interaction)
    else:
        draft, _ = await suggest_and_submit(env, interaction)

    assert len(consent_messages(interaction)) == 1
    (url, payload), = env.session.posts
    assert url == f"https://api.github.com/repos/{PRIVATE_REPO}/issues"
    assert payload["body"].startswith("## Discord Report by Alice Full")
    text = reply(interaction)
    assert text == f"✅ Created report **#1** for **{PROJECT}**\n{CHOSE_PRIVATE_SENTENCE}"
    assert_no_private_repo(text)
    assert await report_rows(env.store) == [(1, PRIVATE_URL, "private", "reporter_choice")]
    kwargs = notified(env)
    assert kwargs["github_url"] == PRIVATE_URL and kwargs["reporter_sees_link"] is False
    note = channel_note(interaction)
    assert_no_private_repo(note)
    assert f"<@{USER_ID}>" in note


@pytest.mark.parametrize("path", ["preview", "suggest"])
@pytest.mark.parametrize("answer", ["cancel", "timeout", "raise"])
async def test_interview_consent_declined_keeps_draft_open(env, path, answer):
    await add_target(env.store, public=True)
    model = FakeModel()
    env.bot.decision_model = model
    interaction = make_interaction(consent=answer)
    if path == "preview":
        draft = await make_draft(env.store)
        view = await press_preview_submit(env, draft, interaction)
    else:
        draft, view = await suggest_and_submit(env, interaction)

    assert env.session.posts == [] and env.session.gets == []
    assert reply(interaction) == dc.INTERVIEW_KEPT_OPEN_NOTE
    assert await report_rows(env.store) == []
    assert (await env.store.get_report_draft(draft["id"]))["status"] == "active"
    env.bot._notify_admins_mods_report.assert_not_awaited()
    interaction.channel.send.assert_not_awaited()
    assert not view.is_finished()  # the Submit button still works
    if answer == "timeout":
        (consent,) = consent_messages(interaction)
        consent.message.edit.assert_awaited_once_with(view=None)

    # Submitting again and posting publicly files once, with one report row.
    again = make_interaction(consent="public")
    submit = next(item for item in view.children if getattr(item, "label", None) == "Submit")
    await submit.callback(again)
    assert len(consent_messages(again)) == 1
    assert len(model.calls) == 2  # one decision per submit
    (url, payload), = env.session.posts
    assert url == f"https://api.github.com/repos/{PUBLIC_REPO}/issues"
    stored = await env.store.get_report_draft(draft["id"])
    assert payload["body"] == (
        build_public_body_for_draft(report_id=1, draft=stored) + f"\n{SKIP_AGENT_MARKER}\n"
    )
    assert await report_rows(env.store) == [(1, PUBLIC_URL, "public", "consented")]
    assert stored["status"] == "submitted"
    assert view.is_finished()


async def test_nothing_is_saved_during_the_consent_wait(env):
    """A restart while the reporter decides loses nothing: the draft is still
    open and no report row exists."""
    await add_target(env.store, public=True)
    env.bot.decision_model = FakeModel()
    draft = await make_draft(env.store)
    seen: dict = {}
    interaction = make_interaction(consent="public")
    real_send = interaction.followup.send.side_effect

    async def send(content=None, **kwargs):
        if kwargs.get("view") is not None:
            seen["rows"] = await report_rows(env.store)
            seen["status"] = (await env.store.get_report_draft(draft["id"]))["status"]
        return await real_send(content, **kwargs)

    interaction.followup.send = AsyncMock(side_effect=send)
    await env.bot._submit_interview_with_consent(interaction, draft)
    assert seen == {"rows": [], "status": "active"}
    assert await report_rows(env.store) == [(1, PUBLIC_URL, "public", "consented")]


async def test_draft_edited_during_the_wait_is_not_filed(env):
    await add_target(env.store, public=True)
    env.bot.decision_model = FakeModel()
    draft = await make_draft(env.store)
    interaction = make_interaction(consent="public")
    real_send = interaction.followup.send.side_effect

    async def send(content=None, **kwargs):
        if kwargs.get("view") is not None:
            await env.store.update_report_draft(draft["id"], description="It also breaks on Load")
        return await real_send(content, **kwargs)

    interaction.followup.send = AsyncMock(side_effect=send)
    result = await env.bot._submit_interview_with_consent(interaction, draft)

    assert result == dc.INTERVIEW_DRAFT_CHANGED_NOTE
    assert env.session.posts == []
    assert await report_rows(env.store) == []
    assert (await env.store.get_report_draft(draft["id"]))["status"] == "active"


async def test_double_press_while_waiting_files_once(env):
    await add_target(env.store, public=True)
    model = FakeModel()
    env.bot.decision_model = model
    draft = await make_draft(env.store)
    first = make_interaction(consent="public")
    second = make_interaction(consent="public")
    real_send = first.followup.send.side_effect
    seen: dict = {}

    async def send(content=None, **kwargs):
        if kwargs.get("view") is not None:
            seen["second"] = await env.bot._submit_interview_with_consent(second, draft)
        return await real_send(content, **kwargs)

    first.followup.send = AsyncMock(side_effect=send)
    await env.bot._submit_interview_with_consent(first, draft)

    assert seen["second"] == dc.INTERVIEW_SUBMIT_PENDING_NOTE
    assert consent_messages(second) == []
    assert len(model.calls) == 1
    assert len(env.session.posts) == 1
    assert await report_rows(env.store) == [(1, PUBLIC_URL, "public", "consented")]
    assert env.bot._pending_interview_submits == set()


async def test_secret_in_structured_field_is_private(env):
    await add_target(env.store, public=True)
    model = FakeModel()
    env.bot.decision_model = model
    token = "ghp_" + "a" * 36
    draft = await make_draft(env.store, fields={"error_messages": f"Auth failed with {token}"})
    interaction = make_interaction(consent="public")
    await press_preview_submit(env, draft, interaction)

    assert model.calls == []
    assert consent_messages(interaction) == []
    (url, _), = env.session.posts
    assert url == f"https://api.github.com/repos/{PRIVATE_REPO}/issues"
    text = reply(interaction)
    assert FLAGGED_SENTENCE in text
    assert_no_private_repo(text)
    assert await report_rows(env.store) == [(1, PRIVATE_URL, "private", "secret_pattern")]
    assert notified(env)["reporter_sees_link"] is False


async def test_model_flagged_draft_is_private(env):
    await add_target(env.store, public=True)
    model = FakeModel({**{name: 0.01 for name in REPORT_QUESTIONS}, "personal_data": 0.9})
    env.bot.decision_model = model
    draft = await make_draft(env.store)
    interaction = make_interaction(consent="public")
    await press_preview_submit(env, draft, interaction)

    assert model.calls == [screening_text_for_draft(draft)]
    assert consent_messages(interaction) == []
    (url, _), = env.session.posts
    assert url == f"https://api.github.com/repos/{PRIVATE_REPO}/issues"
    text = reply(interaction)
    assert FLAGGED_SENTENCE in text
    assert_no_private_repo(text)
    assert await report_rows(env.store) == [(1, PRIVATE_URL, "private", "model_flagged")]


async def test_interview_with_attachment_is_private(env):
    await add_target(env.store, public=True)
    model = FakeModel()
    env.bot.decision_model = model
    draft = await make_draft(env.store, attachment=True)
    interaction = make_interaction(consent="public")
    await press_preview_submit(env, draft, interaction)

    assert model.calls == []
    assert consent_messages(interaction) == []
    posts = [p for p in env.session.posts if "/issues" in p[0]]
    (url, _), = posts
    assert url == f"https://api.github.com/repos/{PRIVATE_REPO}/issues"
    assert FLAGGED_SENTENCE in reply(interaction)
    assert await report_rows(env.store) == [(1, PRIVATE_URL, "private", "has_attachment")]


# --- thread conversion -------------------------------------------------------


@pytest.mark.parametrize("contributors", [True, False])
async def test_thread_conversion_is_private(env, contributors):
    await add_target(env.store, public=True)
    model = FakeModel()
    env.bot.decision_model = model
    draft = await convert_thread(env, contributors=contributors)
    assert draft["from_thread"] is True
    interaction = make_interaction(consent="public")
    await press_preview_submit(env, draft, interaction)

    assert model.calls == []
    assert consent_messages(interaction) == []
    (url, payload), = env.session.posts
    assert url == f"https://api.github.com/repos/{PRIVATE_REPO}/issues"
    assert payload["body"].startswith("## Discord Report by Alice Full")
    text = reply(interaction)
    assert text == f"✅ Created report **#1** for **{PROJECT}**\n{CHOSE_PRIVATE_SENTENCE}"
    assert_no_private_repo(text)
    assert await report_rows(env.store) == [(1, PRIVATE_URL, "private", "thread_source")]
    kwargs = notified(env)
    assert kwargs["github_url"] == PRIVATE_URL and kwargs["reporter_sees_link"] is False
    note = channel_note(interaction)
    assert_no_private_repo(note)


async def test_thread_flag_is_read_from_storage(env):
    """A stale draft snapshot without the flag still files a thread draft privately."""
    await add_target(env.store, public=True)
    model = FakeModel()
    env.bot.decision_model = model
    draft = await convert_thread(env)
    stale = dict(draft, from_thread=False)
    interaction = make_interaction(consent="public")
    await env.bot._submit_interview_with_consent(interaction, stale)

    assert model.calls == []
    assert consent_messages(interaction) == []
    assert await report_rows(env.store) == [(1, PRIVATE_URL, "private", "thread_source")]


# --- AI chat tool ------------------------------------------------------------


async def test_chat_tool_confirmed_branch_is_private_on_public_target(env):
    await add_target(env.store, public=True)
    model = FakeModel()
    env.bot.decision_model = model
    interaction = await chat_confirmed(env)

    assert model.calls == []
    assert consent_messages(interaction) == []
    assert env.issue_calls == [(PRIVATE_REPO, chat_issue_kwargs())]
    text = reply(interaction)
    assert text.startswith(f"✅ Created report **#1** for **{PROJECT}**")
    assert text.endswith(f"\n{CHOSE_PRIVATE_SENTENCE}")
    assert_no_private_repo(text)
    assert await report_rows(env.store) == [(1, PRIVATE_URL, "private", "no_consent")]
    kwargs = notified(env)
    assert kwargs["github_url"] == PRIVATE_URL and kwargs["reporter_sees_link"] is False
    note = channel_note(interaction)
    assert_no_private_repo(note)
    assert f"<@{USER_ID}>" in note


async def test_chat_tool_direct_branch_is_private_on_public_target(env):
    await add_target(env.store, public=True)
    model = FakeModel()
    env.bot.decision_model = model
    result = await chat_direct(env)

    assert model.calls == []
    assert env.issue_calls == [(PRIVATE_REPO, chat_issue_kwargs())]
    assert result.startswith(f"✅ Created report **#1** for **{PROJECT}**")
    assert f"\n{CHOSE_PRIVATE_SENTENCE}" in result
    assert_no_private_repo(result)
    assert PRIVATE_LINK_NOTE not in result  # it promises the reporter the link
    assert await report_rows(env.store) == [(1, PRIVATE_URL, "private", "no_consent")]
    kwargs = notified(env)
    assert kwargs["github_url"] == PRIVATE_URL and kwargs["reporter_sees_link"] is False


async def test_chat_tool_unsafe_private_repo_files_nothing(env):
    await add_target(env.store, public=True)
    env.monkeypatch.setattr(
        github_issues.aiohttp, "ClientSession", make_session(private_repo_is_private=False),
    )
    result = await chat_direct(env)

    assert "could not be posted to GitHub" in result
    assert "creating the GitHub issue failed" not in result
    assert_no_private_repo(result)
    assert await report_rows(env.store) == [(1, None, "private", "private_repo_unsafe")]
