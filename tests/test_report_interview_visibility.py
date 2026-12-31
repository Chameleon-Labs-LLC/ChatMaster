"""Public-safe filing for the interview, thread-conversion and AI chat paths.

The real view and command callbacks are driven: the /report group is harvested
once by running BBSBot.setup_hook on a bare bot with a recording command tree,
as in tests/test_report_project_visibility.py. GitHub is faked at the aiohttp
layer and Storage is real.
"""
from __future__ import annotations

import logging
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.discord_client import REPORT_SHARED_CONTEXT_NOTE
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
    report_model_state,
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
    "_pending_interview_submits",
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
    bot._pending_interview_submits = set()  # BBSBot.__init__ does not run here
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


async def show_preview(env, draft):
    """Show the interview's channel preview; return its view."""
    message = SimpleNamespace(reply=AsyncMock())
    await env.bot._show_interview_submit_preview(message, draft)
    return message.reply.await_args.kwargs["view"]


async def press_submit(view, interaction):
    submit = next(item for item in view.children if getattr(item, "label", None) == "Submit")
    await submit.callback(interaction)


async def press_preview_submit(env, draft, interaction):
    """Show the interview's channel preview and press its Submit button."""
    view = await show_preview(env, draft)
    await press_submit(view, interaction)
    return view


def editing_during_wait(env, interaction, **changes):
    """Make ``interaction`` edit the stored draft while the consent question
    is open (``attachment=True`` adds an attachment)."""
    real_send = interaction.followup.send.side_effect

    async def send(content=None, **kwargs):
        if kwargs.get("view") is not None:
            draft_id = 1
            if changes.pop("attachment", False):
                await env.store.add_draft_attachment(
                    draft_id, filename="late.png", url="https://cdn.example/late.png",
                    discord_url="https://cdn.example/late.png",
                )
            if changes:
                await env.store.update_report_draft(draft_id, **changes)
        return await real_send(content, **kwargs)

    interaction.followup.send = AsyncMock(side_effect=send)
    return interaction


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


def image_attachment():
    return SimpleNamespace(
        id=6001, filename="shot.png", url="https://cdn.example/shot.png", size=1024,
        content_type="image/png", read=AsyncMock(return_value=b"png"),
    )


def chat_message(user, attachments=(), in_thread=False):
    channel = (
        SimpleNamespace(id=300, name="bug-thread", parent_id=100) if in_thread
        else SimpleNamespace(id=100, name="general")
    )
    return SimpleNamespace(
        id=5001, author=user, guild=SimpleNamespace(id=GUILD),
        channel=channel,
        content="file a bug for Proj", attachments=list(attachments),
        reply=AsyncMock(return_value=SimpleNamespace(delete=AsyncMock())),
    )


def chat_user():
    return make_interaction().user


async def chat_direct(env, attachments=()):
    user = chat_user()
    return await env.bot._execute_report_creation(
        ReportCreationRequest(PROJECT, "error", TITLE, DETAILS),
        GUILD_OBJ, user, message=chat_message(user, attachments), skip_confirmation=True,
    )


async def chat_confirmed(env, attachments=(), consent=None, in_thread=False, shared_context=False, details=DETAILS,
                         label="Confirm"):
    user = chat_user()
    message = chat_message(user, attachments, in_thread=in_thread)
    # shared_context=False: drafted in report turns with no tool that reads
    # other people's content (the on_message caller decides this).
    result = await env.bot._execute_report_creation(
        ReportCreationRequest(PROJECT, "error", TITLE, details), GUILD_OBJ, user, message=message,
        shared_context=shared_context,
    )
    assert result == ""
    view = message.reply.await_args.kwargs["view"]
    confirm = next(item for item in view.children if getattr(item, "label", None) == label)
    interaction = make_interaction(consent=consent)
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

    assert model.calls == [report_model_state(screening_text_for_draft(draft))]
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
    result = await env.bot._submit_interview_with_consent(interaction, draft)
    assert result.draft_open is False
    assert seen == {"rows": [], "status": "active"}
    assert await report_rows(env.store) == [(1, PUBLIC_URL, "public", "consented")]


@pytest.mark.parametrize("change", [
    {"description": "It also breaks on Load"},
    {"title": "Settings and profile pages crash"},
    {"attachment": True},
])
async def test_draft_edited_during_the_wait_is_not_filed(env, change):
    await add_target(env.store, public=True)
    env.bot.decision_model = FakeModel()
    draft = await make_draft(env.store)
    interaction = editing_during_wait(env, make_interaction(consent="public"), **change)
    result = await env.bot._submit_interview_with_consent(interaction, draft)

    assert result == dc.InterviewSubmitResult(dc.INTERVIEW_DRAFT_CHANGED_NOTE, True)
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

    assert seen["second"] == dc.InterviewSubmitResult(dc.INTERVIEW_SUBMIT_PENDING_NOTE, True)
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

    assert model.calls == [report_model_state(screening_text_for_draft(draft))]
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

    assert len(model.calls) == 1  # Jev evaluates every report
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

    assert len(model.calls) == 0  # other people's words are never sent out
    assert consent_messages(interaction) == []
    (url, payload), = env.session.posts
    assert url == f"https://api.github.com/repos/{PRIVATE_REPO}/issues"
    assert payload["body"].startswith("## Discord Report by Alice Full")
    text = reply(interaction)
    assert text == f"✅ Created report **#1** for **{PROJECT}**\n{REPORT_SHARED_CONTEXT_NOTE}"
    assert_no_private_repo(text)
    assert await report_rows(env.store) == [(1, PRIVATE_URL, "private", "shared_context")]
    kwargs = notified(env)
    assert kwargs["github_url"] == PRIVATE_URL and kwargs["reporter_sees_link"] is False
    note = channel_note(interaction)
    assert_no_private_repo(note)


async def test_private_target_edit_during_the_claim_keeps_the_draft_open(env):
    """#53: the claim is conditional on every target, so an edit that lands
    between the read and the claim leaves the draft open."""
    await add_target(env.store, public=False)
    env.bot.decision_model = FakeModel()
    draft = await make_draft(env.store)
    real_claim = env.store.claim_draft_if_unchanged

    async def claim(*args, **kwargs):
        await env.store.update_report_draft(draft["id"], description="Landed mid-submit")
        return await real_claim(*args, **kwargs)

    env.store.claim_draft_if_unchanged = claim
    result = await env.bot._submit_interview_with_consent(make_interaction(), draft)

    assert result == dc.InterviewSubmitResult(dc.INTERVIEW_DRAFT_CHANGED_NOTE, True)
    assert env.issue_calls == []
    assert (await env.store.get_report_draft(draft["id"]))["status"] == "active"


async def test_thread_flag_is_read_from_storage(env):
    """A stale draft snapshot without the flag still files a thread draft privately."""
    await add_target(env.store, public=True)
    model = FakeModel()
    env.bot.decision_model = model
    draft = await convert_thread(env)
    stale = dict(draft, from_thread=False)
    interaction = make_interaction(consent="public")
    await env.bot._submit_interview_with_consent(interaction, stale)

    assert len(model.calls) == 0  # other people's words are never sent out
    assert consent_messages(interaction) == []
    assert await report_rows(env.store) == [(1, PRIVATE_URL, "private", "shared_context")]


# --- AI chat tool ------------------------------------------------------------


async def test_chat_tool_confirmed_branch_reporter_files_privately_on_public_target(env):
    """Issue #44: Confirm is the reporter's own press, so the model screens
    the report and the reporter is asked; choosing private files it there."""
    await add_target(env.store, public=True)
    model = FakeModel()
    env.bot.decision_model = model
    interaction = await chat_confirmed(env, consent="private")

    assert len(model.calls) == 1
    assert len(consent_messages(interaction)) == 1
    assert env.issue_calls == [(PRIVATE_REPO, chat_issue_kwargs())]
    text = reply(interaction)
    assert text.startswith(f"✅ Created report **#1** for **{PROJECT}**")
    assert text.endswith(f"\n{CHOSE_PRIVATE_SENTENCE}")
    assert_no_private_repo(text)
    assert await report_rows(env.store) == [(1, PRIVATE_URL, "private", "reporter_choice")]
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

    assert len(model.calls) == 0  # other people's words are never sent out
    assert env.issue_calls == [(PRIVATE_REPO, chat_issue_kwargs())]
    assert result.startswith(f"✅ Created report **#1** for **{PROJECT}**")
    assert result.endswith(f"\n{REPORT_SHARED_CONTEXT_NOTE}")
    assert_no_private_repo(result)
    assert PRIVATE_LINK_NOTE not in result  # it promises the reporter the link
    assert await report_rows(env.store) == [(1, PRIVATE_URL, "private", "shared_context")]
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


@pytest.mark.parametrize("branch", ["confirmed", "direct"])
async def test_chat_tool_private_sentence_is_the_last_line(env, branch):
    """With attachments, the attachment count still comes before the sentence."""
    await add_target(env.store, public=True)
    env.bot.decision_model = FakeModel()
    if branch == "confirmed":
        text = reply(await chat_confirmed(env, attachments=[image_attachment()]))
    else:
        text = await chat_direct(env, attachments=[image_attachment()])

    assert "\n📎 1 attachment(s) included\n" in text
    # The confirmed branch is screened (#44): an attachment is a content
    # reason, so its sentence says the report may hold sensitive details.
    # The direct branch is filed from a draft that may hold other people's
    # words, so it says so.
    expected = FLAGGED_SENTENCE if branch == "confirmed" else REPORT_SHARED_CONTEXT_NOTE
    assert text.endswith(f"\n{expected}")
    assert_no_private_repo(text)
    (url, _), = [p for p in env.session.posts if "/issues" in p[0]]
    assert url == f"https://api.github.com/repos/{PRIVATE_REPO}/issues"
    reason = "has_attachment" if branch == "confirmed" else "shared_context"
    assert await report_rows(env.store) == [(1, PRIVATE_URL, "private", reason)]


async def test_chat_tool_confirmed_branch_can_post_publicly_with_consent(env):
    """Issue #44: an eligible confirmed chat report is posted publicly in
    redacted form once the reporter agrees; the channel note does not name them."""
    await add_target(env.store, public=True)
    model = FakeModel()
    env.bot.decision_model = model
    interaction = await chat_confirmed(env, consent="public")

    assert len(model.calls) == 1
    assert len(consent_messages(interaction)) == 1
    (url, payload), = [p for p in env.session.posts if "/issues" in p[0]]
    assert url == f"https://api.github.com/repos/{PUBLIC_REPO}/issues"
    for private in ("Alice Full", "alice_the_reporter", str(USER_ID)):
        assert private not in payload["body"] and private not in payload["title"]
    rows = await report_rows(env.store)
    assert [r[2:] for r in rows] == [("public", "consented")]
    assert f"<@{USER_ID}>" not in channel_note(interaction)


async def test_confirm_without_images_files_none_and_can_be_public(env):
    """Confirm without images leaves out the images the preview listed: no
    attachment is stored, uploaded or counted, so the report is screened
    like one without images and can be public with consent."""
    await add_target(env.store, public=True)
    model = FakeModel()
    env.bot.decision_model = model
    interaction = await chat_confirmed(env, attachments=[image_attachment()], consent="public",
                                       label="Confirm without images")

    assert len(model.calls) == 1
    (url, payload), = [p for p in env.session.posts if "/issues" in p[0]]
    assert url == f"https://api.github.com/repos/{PUBLIC_REPO}/issues"
    assert "Attachments" not in payload["body"]
    assert "attachment(s) included" not in reply(interaction)
    assert [r[2:] for r in await report_rows(env.store)] == [("public", "consented")]
    async with env.store.get_connection() as db:
        async with db.execute("SELECT COUNT(*) FROM report_attachments") as cur:
            assert (await cur.fetchone())[0] == 0
    dc.upload_report_asset.assert_not_awaited()


async def test_confirm_with_images_keeps_them(env):
    await add_target(env.store, public=True)
    env.bot.decision_model = FakeModel()
    text = reply(await chat_confirmed(env, attachments=[image_attachment()]))
    assert "\n📎 1 attachment(s) included\n" in text
    assert await report_rows(env.store) == [(1, PRIVATE_URL, "private", "has_attachment")]


@pytest.mark.parametrize("attachments, shown", [((), False), ("image", True)])
async def test_without_images_button_only_when_images_are_listed(env, attachments, shown):
    await add_target(env.store, public=True)
    user = chat_user()
    atts = [image_attachment()] if attachments == "image" else []
    message = chat_message(user, atts)
    await env.bot._execute_report_creation(
        ReportCreationRequest(PROJECT, "error", TITLE, DETAILS), GUILD_OBJ, user, message=message,
    )
    view = message.reply.await_args.kwargs["view"]
    labels = [getattr(item, "label", None) for item in view.children]
    assert ("Confirm without images" in labels) is shown
    assert "Confirm" in labels and "Cancel" in labels


async def test_chat_tool_confirmed_in_a_thread_is_screened(env):
    """A thread's draft is screened by the decision model and offered to the
    reporter, who approves the exact public text, instead of being private
    without screening."""
    await add_target(env.store, public=True)
    model = FakeModel()
    env.bot.decision_model = model
    interaction = await chat_confirmed(env, in_thread=True, consent="public")

    assert len(model.calls) == 1 and len(consent_messages(interaction)) == 1
    (url, _), = [p for p in env.session.posts if "/issues" in p[0]]
    assert url == f"https://api.github.com/repos/{PUBLIC_REPO}/issues"
    rows = await report_rows(env.store)
    assert [r[2:] for r in rows] == [("public", "consented")]


async def test_chat_tool_in_a_thread_flagged_by_the_model_stays_private(env):
    await add_target(env.store, public=True)
    env.bot.decision_model = FakeModel({"personal_data": 0.01, "secret": 0.01, "others_content": 0.5, "security_issue": 0.01})
    interaction = await chat_confirmed(env, in_thread=True)

    assert consent_messages(interaction) == []
    (url, _), = [p for p in env.session.posts if "/issues" in p[0]]
    assert url == f"https://api.github.com/repos/{PRIVATE_REPO}/issues"
    rows = await report_rows(env.store)
    assert [r[2:] for r in rows] == [("private", "model_flagged")]


async def test_chat_tool_confirmed_in_a_group_context_channel_is_screened(env):
    """A channel with group context on does not make a report private by
    itself: when no other member's messages reached the draft, the model
    screens it and the reporter is asked."""
    await add_target(env.store, public=True)
    await env.store.set_group_context_channel(GUILD, 100, True)
    model = FakeModel()
    env.bot.decision_model = model
    interaction = await chat_confirmed(env, consent="public")

    assert len(model.calls) == 1 and len(consent_messages(interaction)) == 1
    (url, _), = [p for p in env.session.posts if "/issues" in p[0]]
    assert url == f"https://api.github.com/repos/{PUBLIC_REPO}/issues"
    rows = await report_rows(env.store)
    assert [r[2:] for r in rows] == [("public", "consented")]


async def test_chat_tool_global_group_context_is_screened(env):
    await add_target(env.store, public=True)
    env.bot.decision_model = FakeModel()
    env.bot.cfg.llm.group_context_enabled = True
    interaction = await chat_confirmed(env, consent="public")

    assert len(consent_messages(interaction)) == 1
    rows = await report_rows(env.store)
    assert [r[2:] for r in rows] == [("public", "consented")]


async def test_chat_tool_in_a_thread_with_shared_context_stays_private(env):
    """Another member's turn in the thread marks the report shared: private,
    and the decision model never sees it."""
    await add_target(env.store, public=True)
    model = FakeModel()
    env.bot.decision_model = model
    interaction = await chat_confirmed(env, in_thread=True, shared_context=True)

    assert len(model.calls) == 0  # other people's words are never sent out
    assert consent_messages(interaction) == []
    (url, _), = [p for p in env.session.posts if "/issues" in p[0]]
    assert url == f"https://api.github.com/repos/{PRIVATE_REPO}/issues"
    rows = await report_rows(env.store)
    assert [r[2:] for r in rows] == [("private", "shared_context")]


async def test_chat_tool_consent_timeout_files_nothing(env):
    await add_target(env.store, public=True)
    env.bot.decision_model = FakeModel()
    interaction = await chat_confirmed(env, consent="timeout")

    assert [p for p in env.session.posts if "/issues" in p[0]] == []
    rows = await report_rows(env.store)
    assert [r[1:] for r in rows] == [(None, "private", "consent_declined")]
    interaction.channel.send.assert_not_awaited()


async def test_chat_tool_shared_context_stays_private(env):
    """A draft that may hold other people's content (a non-report turn, or a
    tool such as a channel search) is never public; that is also the
    default when a caller does not say (cl-pr-reviewer, #51)."""
    await add_target(env.store, public=True)
    model = FakeModel()
    env.bot.decision_model = model
    interaction = await chat_confirmed(env, shared_context=True)

    assert len(model.calls) == 0  # other people's words are never sent out
    assert consent_messages(interaction) == []
    rows = await report_rows(env.store)
    assert [r[2:] for r in rows] == [("private", "shared_context")]


async def test_chat_tool_declined_consent_posts_no_channel_note(env):
    """Cancel at the consent question: the report stays saved, and the
    channel is told nothing about it (CodeRabbit, #51)."""
    await add_target(env.store, public=True)
    env.bot.decision_model = FakeModel()
    interaction = await chat_confirmed(env, consent="cancel")

    assert [p for p in env.session.posts if "/issues" in p[0]] == []
    rows = await report_rows(env.store)
    assert [r[1:] for r in rows] == [(None, "private", "consent_declined")]
    interaction.channel.send.assert_not_awaited()
    text = interaction.followup.send.await_args.args[0]
    assert "#1" in text and "not posted to GitHub" in text


# --- review round 1: the stored draft is what a public target files ----------


NEW_DETAILS = "Pressing Load on the profile page also closes the app."


def assert_files_new_details(env, interaction, model):
    """The consent text, the screened text and the posted body carry
    NEW_DETAILS, never the view's older DETAILS."""
    (consent,) = consent_messages(interaction)
    assert NEW_DETAILS in consent.content and DETAILS not in consent.content
    assert NEW_DETAILS in model.calls[-1] and DETAILS not in model.calls[-1]
    (url, payload), = env.session.posts
    assert url == f"https://api.github.com/repos/{PUBLIC_REPO}/issues"
    assert NEW_DETAILS in payload["body"] and DETAILS not in payload["body"]


@pytest.mark.parametrize("path", ["preview", "suggest"])
async def test_resubmit_after_cancel_files_the_edited_draft(env, path):
    await add_target(env.store, public=True)
    model = FakeModel()
    env.bot.decision_model = model
    first = make_interaction(consent="cancel")
    if path == "preview":
        draft = await make_draft(env.store)
        view = await press_preview_submit(env, draft, first)
    else:
        draft, view = await suggest_and_submit(env, first)
    assert reply(first) == dc.INTERVIEW_KEPT_OPEN_NOTE

    await env.store.update_report_draft(draft["id"], description=NEW_DETAILS)
    again = make_interaction(consent="public")
    await press_submit(view, again)

    assert_files_new_details(env, again, model)
    stored = await env.store.get_report_draft(draft["id"])
    (_, payload), = env.session.posts
    assert payload["body"] == (
        build_public_body_for_draft(report_id=1, draft=stored) + f"\n{SKIP_AGENT_MARKER}\n"
    )
    assert await report_rows(env.store) == [(1, PUBLIC_URL, "public", "consented")]
    assert view.is_finished()


async def test_resubmit_after_draft_changed_files_the_edited_draft(env):
    await add_target(env.store, public=True)
    model = FakeModel()
    env.bot.decision_model = model
    draft = await make_draft(env.store)
    view = await show_preview(env, draft)
    first = editing_during_wait(env, make_interaction(consent="public"), description=NEW_DETAILS)
    await press_submit(view, first)
    assert reply(first) == dc.INTERVIEW_DRAFT_CHANGED_NOTE
    assert env.session.posts == [] and not view.is_finished()

    again = make_interaction(consent="public")
    await press_submit(view, again)

    assert_files_new_details(env, again, model)
    assert await report_rows(env.store) == [(1, PUBLIC_URL, "public", "consented")]


async def test_private_target_files_the_stored_draft_not_the_view_snapshot(env):
    """#53: an edit saved after the preview is filed on a target that is not
    public too, as on a public one."""
    await add_target(env.store, public=False)
    draft = await make_draft(env.store)
    view = await show_preview(env, draft)
    await env.store.update_report_draft(draft["id"], description=NEW_DETAILS)
    interaction = make_interaction()
    await press_submit(view, interaction)

    (repo, kwargs), = env.issue_calls
    assert repo == PRIVATE_REPO
    assert NEW_DETAILS in kwargs["body"] and DETAILS not in kwargs["body"]


async def test_attachment_added_during_the_wait_then_resubmit_is_private(env):
    await add_target(env.store, public=True)
    model = FakeModel()
    env.bot.decision_model = model
    draft = await make_draft(env.store)
    view = await show_preview(env, draft)
    first = editing_during_wait(env, make_interaction(consent="public"), attachment=True)
    await press_submit(view, first)
    assert reply(first) == dc.INTERVIEW_DRAFT_CHANGED_NOTE
    assert env.session.posts == [] and await report_rows(env.store) == []

    again = make_interaction(consent="public")
    await press_submit(view, again)
    assert consent_messages(again) == []  # an attachment is never asked
    (url, _), = [p for p in env.session.posts if "/issues" in p[0]]
    assert url == f"https://api.github.com/repos/{PRIVATE_REPO}/issues"
    assert await report_rows(env.store) == [(1, PRIVATE_URL, "private", "has_attachment")]


# --- review round 1: a failure while deciding --------------------------------


@pytest.mark.parametrize("failing", ["_report_target", "_decide_report"])
async def test_failure_while_deciding_keeps_the_draft_open(env, failing, caplog):
    await add_target(env.store, public=True)
    env.bot.decision_model = FakeModel()
    draft = await make_draft(env.store)
    view = await show_preview(env, draft)
    interaction = make_interaction(consent="public")
    with pytest.MonkeyPatch.context() as mp, caplog.at_level(logging.INFO):
        mp.setattr(env.bot, failing, AsyncMock(side_effect=RuntimeError("boom")))
        await press_submit(view, interaction)

    assert reply(interaction) == dc.INTERVIEW_NOT_SUBMITTED_NOTE
    assert "/report resume" in dc.INTERVIEW_NOT_SUBMITTED_NOTE
    assert not view.is_finished()
    assert env.bot._pending_interview_submits == set()  # the guard is released
    assert env.session.posts == [] and env.issue_calls == []
    assert await report_rows(env.store) == []
    assert (await env.store.get_report_draft(draft["id"]))["status"] == "active"
    (error,) = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert f"draft {draft['id']}" in error.getMessage() and error.exc_info is not None
    assert TITLE not in caplog.text and DETAILS not in caplog.text

    # The draft still files once the failure clears.
    again = make_interaction(consent="public")
    await press_submit(view, again)
    assert await report_rows(env.store) == [(1, PUBLIC_URL, "public", "consented")]


def test_pending_guard_is_created_in_init():
    import inspect
    assert "self._pending_interview_submits" in inspect.getsource(dc.BBSBot.__init__)


async def test_kept_open_notes_name_the_reopen_command():
    for text in (dc.INTERVIEW_KEPT_OPEN_NOTE, dc.INTERVIEW_DRAFT_CHANGED_NOTE,
                 dc.INTERVIEW_NOT_SUBMITTED_NOTE):
        assert "/report resume" in text and "`done`" in text


# --- council review: targets are resolved fresh, a private repo is binding ---

LEGACY_REPO = "Org/LegacyRepo"


async def chat_confirmed_after(env, change, again=True):
    """The AI chat tool's confirmation flow, with ``change`` (an async callable)
    run after the preview was shown and before Confirm is pressed."""
    user = chat_user()
    message = chat_message(user)
    result = await env.bot._execute_report_creation(
        ReportCreationRequest(PROJECT, "error", TITLE, DETAILS), GUILD_OBJ, user, message=message,
        shared_context=False,
    )
    assert result == ""
    await change()
    view = message.reply.await_args.kwargs["view"]
    confirm = next(item for item in view.children if getattr(item, "label", None) == "Confirm")
    interaction = make_interaction()
    interaction.response.edit_message = AsyncMock()
    interaction.edit_original_response = AsyncMock()
    await confirm.callback(interaction)
    if interaction.edit_original_response.await_count and again:
        # Issue #18: the destination changed, so the first press only asked
        # again. Nothing was saved or filed; the second press files.
        assert env.issue_calls == [] and await report_rows(env.store) == []
        assert all(not item.disabled for item in view.children)
        await confirm.callback(interaction)
    interaction.view = view
    return interaction


def posted_repos(env):
    return [repo for repo, _ in env.issue_calls]


async def test_chat_confirm_after_row_moved_never_files_to_the_old_repo(env):
    await add_target(env.store, public=True)

    async def move():
        await env.store.update_report_repo(
            GUILD, PROJECT, repo=LEGACY_REPO, public=False, clear_private_repo=True,
        )

    interaction = await chat_confirmed_after(env, move)
    assert posted_repos(env) == [LEGACY_REPO]
    assert env.issue_calls[0][1]["body"] == chat_issue_kwargs()["body"]
    assert f"https://github.com/{LEGACY_REPO}/issues/9" in reply(interaction)


async def test_chat_confirm_after_row_deleted_files_nothing(env, caplog):
    await add_target(env.store, public=True)

    async def remove():
        await env.store.remove_report_repo(GUILD, PROJECT)

    with caplog.at_level(logging.WARNING):
        interaction = await chat_confirmed_after(env, remove)
    assert env.issue_calls == [] and env.session.posts == []
    text = reply(interaction)
    assert "#1" in text and "posted to GitHub" in text
    assert await report_rows(env.store) == [(1, None, "private", "target_changed")]
    assert any(
        str(GUILD) in r.getMessage() and PROJECT in r.getMessage()
        for r in caplog.records if r.levelno == logging.WARNING
    )


async def test_chat_private_only_target_files_to_private_repo(env):
    await add_target(env.store, public=True)
    await env.store.update_report_repo(GUILD, PROJECT, public=False)
    result = await chat_direct(env)

    assert posted_repos(env) == [PRIVATE_REPO]
    # The channel reply is judged by the repository filed in (private).
    assert result == f"✅ Created report **#1** for **{PROJECT}**\n{PRIVATE_LINK_NOTE}"
    assert notified(env)["github_url"] == PRIVATE_URL


async def test_chat_confirmed_private_only_target_note_has_no_link(env):
    await add_target(env.store, public=True)
    await env.store.update_report_repo(GUILD, PROJECT, public=False)
    interaction = await chat_confirmed(env)

    assert posted_repos(env) == [PRIVATE_REPO]
    assert reply(interaction) == (
        f"✅ Created report **#1** for **{PROJECT}**\n🔗 GitHub issue: {PRIVATE_URL}"
    )
    assert "https://github.com" not in channel_note(interaction)


async def test_interview_private_only_target_files_to_private_repo(env):
    await add_target(env.store, public=True)
    await env.store.update_report_repo(GUILD, PROJECT, public=False)
    env.bot.decision_model = FakeModel()
    draft = await make_draft(env.store)
    interaction = make_interaction(consent="public")
    await press_preview_submit(env, draft, interaction)

    assert consent_messages(interaction) == []
    assert env.issue_calls == [(PRIVATE_REPO, private_issue_kwargs(draft))]
    assert reply(interaction) == f"✅ Created report **#1** for **{PROJECT}**\n🔗 {PRIVATE_URL}"
    assert "https://github.com" not in channel_note(interaction)


async def test_interview_target_moved_during_the_wait_never_files_to_the_old_repo(env):
    await add_target(env.store, public=True)
    env.bot.decision_model = FakeModel()
    draft = await make_draft(env.store)
    interaction = make_interaction(consent="public")
    real_send = interaction.followup.send.side_effect

    async def send(content=None, **kwargs):
        if kwargs.get("view") is not None:
            await env.store.update_report_repo(
                GUILD, PROJECT, repo=LEGACY_REPO, public=False, clear_private_repo=True,
            )
        return await real_send(content, **kwargs)

    interaction.followup.send = AsyncMock(side_effect=send)
    await press_preview_submit(env, draft, interaction)

    # Adversarial pass (O): decided for a protected target, never downgraded
    # in flight onto the plain one: nothing is filed.
    assert posted_repos(env) == [] and env.issue_calls == []
    assert await report_rows(env.store) == [(1, None, "private", "target_changed")]
    assert "https://github.com" not in reply(interaction)


async def test_interview_target_deleted_before_filing_files_nothing(env, caplog):
    await add_target(env.store, public=True)
    env.bot.decision_model = FakeModel()
    draft = await make_draft(env.store)
    interaction = make_interaction(consent="public")
    # Remove the row once the report row exists (after the draft is claimed).
    real_create = env.store.create_report

    async def create_then_remove(**kwargs):
        rid = await real_create(**kwargs)
        await env.store.remove_report_repo(GUILD, PROJECT)
        return rid

    env.monkeypatch.setattr(env.store, "create_report", create_then_remove)
    with caplog.at_level(logging.WARNING):
        await press_preview_submit(env, draft, interaction)

    assert env.issue_calls == [] and env.session.posts == []
    assert await report_rows(env.store) == [(1, None, "private", "target_changed")]
    assert "https://github.com" not in reply(interaction)


# --- second council pass -----------------------------------------------------


def tokens_for(env, *repos):
    env.monkeypatch.setattr(
        github_issues, "resolve_github_token", lambda repo: "t" if repo in repos else None,
    )


async def private_only_target(store):
    await add_target(store, public=True)
    await store.update_report_repo(GUILD, PROJECT, public=False)


async def test_interview_private_only_target_without_main_token_files_to_private_repo(env):
    await private_only_target(env.store)
    tokens_for(env, PRIVATE_REPO)
    draft = await make_draft(env.store)
    interaction = make_interaction()
    await press_preview_submit(env, draft, interaction)

    assert env.issue_calls == [(PRIVATE_REPO, private_issue_kwargs(draft))]
    assert reply(interaction) == f"✅ Created report **#1** for **{PROJECT}**\n🔗 {PRIVATE_URL}"


async def test_interview_private_only_target_without_any_token_is_saved_not_posted(env):
    await private_only_target(env.store)
    tokens_for(env)
    draft = await make_draft(env.store)
    interaction = make_interaction()
    await press_preview_submit(env, draft, interaction)

    assert env.issue_calls == [] and env.session.posts == []
    assert "#1" in reply(interaction) and "could not be posted to GitHub" in reply(interaction)
    assert await report_rows(env.store) == [(1, None, "private", "private_repo_unsafe")]


async def test_chat_direct_private_only_target_without_main_token_files_to_private_repo(env):
    await private_only_target(env.store)
    tokens_for(env, PRIVATE_REPO)
    await chat_direct(env)
    assert posted_repos(env) == [PRIVATE_REPO]


async def test_chat_confirmed_private_only_target_without_main_token_files_to_private_repo(env):
    await private_only_target(env.store)
    tokens_for(env, PRIVATE_REPO)
    interaction = await chat_confirmed(env)
    assert posted_repos(env) == [PRIVATE_REPO]
    assert PRIVATE_URL in reply(interaction)


async def test_chat_confirm_checks_the_target_read_at_confirm_time(env):
    # At preview time the project's repository has no token; while the
    # confirmation waits an admin gives it a private repository that has one.
    await env.store.add_report_repo(
        guild_id=GUILD, name=PROJECT, repo=LEGACY_REPO, categories=["error", "suggestion"],
    )
    tokens_for(env, PRIVATE_REPO)

    async def add_private_repo():
        await env.store.update_report_repo(GUILD, PROJECT, private_repo=PRIVATE_REPO)

    interaction = await chat_confirmed_after(env, add_private_repo)
    assert posted_repos(env) == [PRIVATE_REPO]
    assert "not set up" not in reply(interaction)


async def test_chat_confirm_asks_again_when_the_destination_changed(env):
    """Issue #18: a project moved while the preview was open is not filed to
    the new repository on the first Confirm."""
    await add_target(env.store, public=True)

    async def move():
        await env.store.update_report_repo(
            GUILD, PROJECT, repo=LEGACY_REPO, public=False, clear_private_repo=True,
        )

    interaction = await chat_confirmed_after(env, move, again=False)
    assert env.issue_calls == [] and env.session.posts == []
    assert await report_rows(env.store) == []
    assert interaction.sent == []
    kwargs = interaction.edit_original_response.await_args.kwargs
    notice = kwargs["embeds"][-1]
    assert "changed where reports" in notice.description and PROJECT in notice.description
    # The new repository is not named to the requester.
    assert LEGACY_REPO not in notice.description and PRIVATE_REPO not in notice.description
    assert all(not item.disabled for item in interaction.view.children)

    # Pressing Confirm again files to the destination just announced.
    confirm = next(i for i in interaction.view.children if getattr(i, "label", None) == "Confirm")
    await confirm.callback(interaction)
    assert posted_repos(env) == [LEGACY_REPO]
    assert interaction.edit_original_response.await_count == 1


async def test_chat_confirm_never_files_to_a_destination_set_after_confirm(env, monkeypatch):
    """The destination agreed at Confirm is enforced at the final read under
    the report target lock: a move after the last check files nothing."""
    await add_target(env.store, public=True)
    real = env.bot._report_target_resolver

    def moving_resolver(*args, **kwargs):
        read = real(*args, **kwargs)

        async def resolve():
            await env.store.update_report_repo(
                GUILD, PROJECT, repo=LEGACY_REPO, public=False, clear_private_repo=True,
            )
            return await read()

        return resolve

    monkeypatch.setattr(env.bot, "_report_target_resolver", moving_resolver)

    async def nothing():
        return None

    interaction = await chat_confirmed_after(env, nothing)
    assert env.issue_calls == [] and env.session.posts == []
    assert "posted to GitHub" in reply(interaction)
    assert await report_rows(env.store) == [(1, None, "private", "target_changed")]


async def test_chat_confirm_does_not_ask_again_when_the_destination_is_the_same(env):
    await add_target(env.store, public=True)

    async def unrelated_change():
        await env.store.update_report_repo(GUILD, PROJECT, public=False)

    interaction = await chat_confirmed_after(env, unrelated_change, again=False)
    assert interaction.edit_original_response.await_count == 0
    assert posted_repos(env) == [PRIVATE_REPO]


async def test_chat_confirm_does_not_file_when_the_destination_moves_during_filing(env, monkeypatch):
    """A second move between the check and the filing: the report is saved,
    nothing goes to a repository the requester did not agree to."""
    await add_target(env.store, public=True)
    real = env.bot._report_target
    calls = {"n": 0}

    async def moving_target(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 3:  # preview, Confirm check, then the read that files
            await env.store.update_report_repo(
                GUILD, PROJECT, repo=LEGACY_REPO, public=False, clear_private_repo=True,
            )
        return await real(*args, **kwargs)

    monkeypatch.setattr(env.bot, "_report_target", moving_target)

    async def nothing():
        return None

    interaction = await chat_confirmed_after(env, nothing)
    assert env.issue_calls == [] and env.session.posts == []
    assert "changed again" in reply(interaction) and "#1" in reply(interaction)
    assert len(await report_rows(env.store)) == 1


LONG_TITLE = "A" * 100 + "\n" + "B" * 139  # 240 characters with a line break
PUBLIC_LONG_TITLE = ("A" * 100 + " " + "B" * 139)[:200]


async def test_interview_public_title_is_the_same_capped_line_in_consent_and_issue(env):
    await add_target(env.store, public=True)
    model = FakeModel()
    env.bot.decision_model = model
    draft = await make_draft(env.store, title=LONG_TITLE)
    interaction = make_interaction(consent="public")
    await press_preview_submit(env, draft, interaction)

    assert len(LONG_TITLE) == 240 and len(PUBLIC_LONG_TITLE) == 200
    assert model.calls == [report_model_state(screening_text_for_draft(draft))]  # the full title is screened
    (consent,) = consent_messages(interaction)
    # CodeRabbit round 1: the preview shows the title exactly as posted.
    assert f"Title: [Error] {PUBLIC_LONG_TITLE}\n" in consent.content
    (url, payload), = env.session.posts
    assert url == f"https://api.github.com/repos/{PUBLIC_REPO}/issues"
    assert payload["title"] == f"[Error] {PUBLIC_LONG_TITLE}"
    assert consent_title(consent) == payload["title"]
    assert consent_body(consent).rstrip("\n") == payload["body"].rstrip("\n").replace(
        "## Report #1", "## Report #(assigned on filing)", 1,
    )


async def test_interview_private_filing_keeps_the_full_title(env):
    await add_target(env.store, public=True)
    env.bot.decision_model = FakeModel()
    draft = await make_draft(env.store, title=LONG_TITLE)
    interaction = make_interaction(consent="private")
    await press_preview_submit(env, draft, interaction)

    assert env.issue_calls == [(PRIVATE_REPO, private_issue_kwargs(draft))]
    assert env.issue_calls[0][1]["title"] == LONG_TITLE


# --- third council pass: thread drafts made before the from_thread flag ------


async def _set_from_thread(store, draft_id, value):
    async with store.get_connection() as db:
        await db.execute("UPDATE report_drafts SET from_thread = ? WHERE id = ?", (value, draft_id))
        await db.commit()


async def test_old_thread_draft_with_flag_zero_files_privately(env):
    """A /report from-thread draft stored with 0 by an earlier build: its
    contributors still mark it as from a thread."""
    await add_target(env.store, public=True)
    model = FakeModel()
    env.bot.decision_model = model
    draft = await convert_thread(env, contributors=True)
    await _set_from_thread(env.store, draft["id"], 0)
    draft = await env.store.get_report_draft(draft["id"])
    assert draft["from_thread"] is False and draft["contributors"]
    interaction = make_interaction(consent="public")
    await press_preview_submit(env, draft, interaction)

    assert len(model.calls) == 0  # other people's words are never sent out
    assert consent_messages(interaction) == []
    (url, _), = env.session.posts
    assert url == f"https://api.github.com/repos/{PRIVATE_REPO}/issues"
    assert await report_rows(env.store) == [(1, PRIVATE_URL, "private", "shared_context")]


async def test_draft_of_unknown_origin_files_privately(env):
    """A draft made before the column (NULL, no contributors) may be a thread
    draft: it is never public."""
    await add_target(env.store, public=True)
    model = FakeModel()
    env.bot.decision_model = model
    draft = await make_draft(env.store)
    await _set_from_thread(env.store, draft["id"], None)
    draft = await env.store.get_report_draft(draft["id"])
    assert draft["from_thread"] is True
    interaction = make_interaction(consent="public")
    await press_preview_submit(env, draft, interaction)

    assert len(model.calls) == 0  # other people's words are never sent out
    assert consent_messages(interaction) == []
    assert await report_rows(env.store) == [(1, PRIVATE_URL, "private", "shared_context")]


async def test_new_ordinary_draft_can_still_be_public(env):
    await add_target(env.store, public=True)
    env.bot.decision_model = FakeModel()
    draft = await make_draft(env.store)
    assert draft["from_thread"] is False
    interaction = make_interaction(consent="public")
    await press_preview_submit(env, draft, interaction)

    assert len(consent_messages(interaction)) == 1
    (url, _), = env.session.posts
    assert url == f"https://api.github.com/repos/{PUBLIC_REPO}/issues"
    assert (await report_rows(env.store))[0][2:] == ("public", "consented")


# --- fourth council pass: a row disabled before filing records target_disabled -


async def test_interview_target_disabled_before_filing_records_target_disabled(env):
    await add_target(env.store, public=True)
    env.bot.decision_model = FakeModel()
    draft = await make_draft(env.store)
    interaction = make_interaction(consent="public")
    real_create = env.store.create_report

    async def create_then_disable(**kwargs):
        rid = await real_create(**kwargs)
        await env.store.update_report_repo(GUILD, PROJECT, enabled=False)
        return rid

    env.monkeypatch.setattr(env.store, "create_report", create_then_disable)
    await press_preview_submit(env, draft, interaction)

    assert env.issue_calls == [] and env.session.posts == []
    assert await report_rows(env.store) == [(1, None, "private", "target_disabled")]
    assert "https://github.com" not in reply(interaction)


async def test_chat_confirm_after_row_disabled_records_target_disabled(env):
    await add_target(env.store, public=True)

    async def disable():
        await env.store.update_report_repo(GUILD, PROJECT, enabled=False)

    interaction = await chat_confirmed_after(env, disable)
    assert env.issue_calls == [] and env.session.posts == []
    assert "posted to GitHub" in reply(interaction)
    assert await report_rows(env.store) == [(1, None, "private", "target_disabled")]


async def test_resolver_returns_the_blocked_disabled_target(env):
    await add_target(env.store, public=True)
    await env.store.update_report_repo(GUILD, PROJECT, enabled=False)
    resolve = env.bot._report_target_resolver(GUILD, PROJECT)
    target = await resolve()
    assert target is not None and target.blocked == "target_disabled"


# --- adversarial pass ----------------------------------------------------------

SHARED_REPO = "Org/SharedRepo"
OTHER_GUILD = 5151


async def shared_plain_row(store, *, protected_elsewhere: bool):
    """This server's plain row on SHARED_REPO; another server names the same
    repository (in another case), protected or not."""
    await store.add_report_repo(
        guild_id=GUILD, name=PROJECT, repo=SHARED_REPO, categories=["error", "suggestion"],
    )
    extra = {"public": True, "private_repo": "their-org/their-private"} if protected_elsewhere else {}
    await store.add_report_repo(
        guild_id=OTHER_GUILD, name="Theirs", repo=SHARED_REPO.lower(), categories=["error"], **extra,
    )


async def _run_path(env, path):
    """File through one entry path; return (interaction or None, draft or None)."""
    if path == "interview":
        draft = await make_draft(env.store)
        interaction = make_interaction()
        await press_preview_submit(env, draft, interaction)
        return interaction, draft
    if path == "thread":
        draft = await convert_thread(env)
        interaction = make_interaction()
        await press_preview_submit(env, draft, interaction)
        return interaction, draft
    if path == "chat_direct":
        await chat_direct(env)
        return None, None
    return await chat_confirmed(env), None


@pytest.mark.parametrize("path", ["interview", "thread", "chat_direct", "chat_confirmed"])
async def test_own_plain_row_on_a_repo_protected_elsewhere_files_nothing(env, path, caplog):
    await shared_plain_row(env.store, protected_elsewhere=True)
    with caplog.at_level(logging.INFO):
        interaction, _ = await _run_path(env, path)

    assert env.issue_calls == [] and env.session.posts == []
    assert await report_rows(env.store) == [(1, None, "private", "target_protected_elsewhere")]
    assert "their-org" not in caplog.text and str(OTHER_GUILD) not in caplog.text
    if interaction is not None:
        assert "https://github.com" not in reply(interaction)


@pytest.mark.parametrize("path", ["interview", "thread", "chat_direct", "chat_confirmed"])
async def test_own_plain_row_with_nothing_protected_files_the_exact_legacy_payload(env, path):
    await shared_plain_row(env.store, protected_elsewhere=False)
    _, draft = await _run_path(env, path)

    expected = private_issue_kwargs(draft) if draft is not None else chat_issue_kwargs()
    assert env.issue_calls == [(SHARED_REPO, expected)]


async def test_interview_protected_target_changed_to_private_only_is_redecided(env):
    # O: a change between protected targets keeps the re-decision.
    await add_target(env.store, public=True)
    env.bot.decision_model = FakeModel()
    draft = await make_draft(env.store)
    interaction = make_interaction(consent="public")
    real_send = interaction.followup.send.side_effect

    async def send(content=None, **kwargs):
        if kwargs.get("view") is not None:
            await env.store.update_report_repo(GUILD, PROJECT, public=False)
        return await real_send(content, **kwargs)

    interaction.followup.send = AsyncMock(side_effect=send)
    await press_preview_submit(env, draft, interaction)

    assert env.issue_calls == [(PRIVATE_REPO, private_issue_kwargs(draft))]
    assert (await report_rows(env.store))[0][2] == "private"


def consent_title(consent) -> str:
    return consent.content.split("\nTitle: ", 1)[1].split("\n", 1)[0]


def consent_body(consent) -> str:
    return consent.content.split("```\n", 1)[1].rsplit("\n```", 1)[0]


# --- CodeRabbit round 1 (A4): the claim needs the draft unchanged --------------


@pytest.mark.parametrize("public", [True, False])
async def test_attachment_added_before_the_claim_submits_nothing(env, public):
    await add_target(env.store, public=public)
    env.bot.decision_model = FakeModel()
    draft = await make_draft(env.store)
    view = await show_preview(env, draft)
    interaction = make_interaction(consent="public")
    real_claim = env.store.claim_draft_if_unchanged

    async def claim(draft_id, updated_at):
        # An attachment lands after the last re-read, just before the claim.
        await env.store.add_draft_attachment(
            draft_id, filename="late.png", url="https://cdn.example/late.png",
            discord_url="https://cdn.example/late.png",
        )
        return await real_claim(draft_id, updated_at)

    env.monkeypatch.setattr(env.store, "claim_draft_if_unchanged", claim)
    await press_submit(view, interaction)

    assert reply(interaction) == dc.INTERVIEW_DRAFT_CHANGED_NOTE
    assert env.session.posts == [] and await report_rows(env.store) == []
    assert (await env.store.get_report_draft(draft["id"]))["status"] == "active"
    assert not view.is_finished()


# --- CodeRabbit round 1 (A3): an uncertain filing never reopens the draft -------


@pytest.mark.parametrize("public", [True, False])
async def test_failure_after_github_was_asked_keeps_the_draft_submitted(env, public):
    await add_target(env.store, public=public)
    env.bot.decision_model = FakeModel()
    draft = await make_draft(env.store)
    view = await show_preview(env, draft)
    interaction = make_interaction(consent="public")

    async def dropped(self, **kwargs):
        self.last_create_outcome = "uncertain"
        raise RuntimeError("connection dropped after the request was sent")

    env.monkeypatch.setattr(github_issues.GitHubIssueClient, "create_issue", dropped)
    await press_submit(view, interaction)

    text = reply(interaction)
    assert "may or may not have reached GitHub" in text and "Report #1" in text
    assert (await env.store.get_report_draft(draft["id"]))["status"] == "submitted"
    assert len(await report_rows(env.store)) == 1  # the report stays saved


@pytest.mark.parametrize("outcome", ["not_sent", "rejected"])
async def test_confirmed_non_creation_still_hands_the_draft_back(env, outcome):
    await add_target(env.store, public=False)
    draft = await make_draft(env.store)
    view = await show_preview(env, draft)
    interaction = make_interaction()

    async def refused(self, **kwargs):
        self.last_create_outcome = outcome
        raise RuntimeError("refused")

    env.monkeypatch.setattr(github_issues.GitHubIssueClient, "create_issue", refused)
    await press_submit(view, interaction)
    assert reply(interaction) == dc.INTERVIEW_FILING_FAILED_NOTE  # pass 3 (F1)
    assert (await env.store.get_report_draft(draft["id"]))["status"] == "active"


# --- CodeRabbit round 1 follow-up: a known URL that could not be stored --------


@pytest.mark.parametrize("public", [True, False])
async def test_known_issue_url_that_could_not_be_stored_is_reported_as_created(env, public):
    await add_target(env.store, public=public)
    env.bot.decision_model = FakeModel()
    draft = await make_draft(env.store)
    view = await show_preview(env, draft)
    interaction = make_interaction(consent="public")
    env.monkeypatch.setattr(
        env.store, "update_report_github_url", AsyncMock(side_effect=RuntimeError("db locked")),
    )
    await press_submit(view, interaction)

    text = reply(interaction)
    assert "may or may not" not in text
    assert "was created on GitHub" in text
    assert (PUBLIC_URL if public else PRIVATE_URL) in text
    assert (await env.store.get_report_draft(draft["id"]))["status"] == "submitted"


async def test_known_private_link_of_a_public_target_stays_hidden(env):
    await add_target(env.store, public=True)
    env.bot.decision_model = FakeModel()
    draft = await make_draft(env.store)
    view = await show_preview(env, draft)
    interaction = make_interaction(consent="private")
    env.monkeypatch.setattr(
        env.store, "update_report_github_url", AsyncMock(side_effect=RuntimeError("db locked")),
    )
    await press_submit(view, interaction)

    text = reply(interaction)
    assert "was created on GitHub" in text and "https://github.com" not in text


# --- CodeRabbit round 2 (R3, R4) -------------------------------------------------


async def test_capped_save_failure_after_the_deadline_reopens_the_draft(env):
    # R3: the cap stops the issue (no POST); the full text's save then
    # fails. It runs after the report target lock is released, so the
    # filing deadline (which only bounds the locked part) never cuts it
    # short or turns it into a GitHub timeout: the failure reaches draft
    # recovery, as before the deadline existed.
    await add_target(env.store, public=False)
    draft = await make_draft(env.store)
    view = await show_preview(env, draft)
    env.monkeypatch.setattr(
        env.store, "reserve_report_issue_slot", AsyncMock(return_value=(None, "user")),
    )
    lock_held: list = []

    async def slow_failing_save(report_id, details):
        import asyncio

        # A slow save: the lock is let go while it runs (bounded wait).
        guard = env.bot._report_target_guard()
        for _ in range(200):
            if not guard.locked():
                break
            await asyncio.sleep(0.01)
        lock_held.append(guard.locked())
        raise RuntimeError("disk full")

    env.monkeypatch.setattr(env.store, "update_report_details", slow_failing_save)
    interaction = make_interaction()
    await press_submit(view, interaction)

    assert reply(interaction) == dc.INTERVIEW_FILING_FAILED_NOTE
    assert lock_held == [False]
    assert env.session.posts == []
    assert (await env.store.get_report_draft(draft["id"]))["status"] == "active"


async def test_stall_before_any_post_reopens_the_draft(env):
    import asyncio

    from app import report_filing

    await add_target(env.store, public=False)
    draft = await make_draft(env.store)
    view = await show_preview(env, draft)
    env.monkeypatch.setattr(dc, "_REPORT_FILING_LOCK_TIMEOUT", 0.01)
    never = asyncio.Event()

    async def stuck(*args, **kwargs):
        await never.wait()

    env.monkeypatch.setattr(report_filing, "create_capped_issue", stuck)
    interaction = make_interaction()
    await press_submit(view, interaction)
    # Pass 3 (F1): a reply, the draft open and its Submit button still live.
    assert reply(interaction) == dc.INTERVIEW_FILING_FAILED_NOTE
    assert (await env.store.get_report_draft(draft["id"]))["status"] == "active"
    assert not view.is_finished()


async def test_lost_answer_on_a_consented_public_report_is_uncertain(env):
    # R4: create_issue returned no URL with an uncertain outcome.
    await add_target(env.store, public=True)
    env.bot.decision_model = FakeModel()
    draft = await make_draft(env.store)
    view = await show_preview(env, draft)
    interaction = make_interaction(consent="public")

    async def lost(self, **kwargs):
        self.last_create_outcome = "uncertain"
        return None

    env.monkeypatch.setattr(github_issues.GitHubIssueClient, "create_issue", lost)
    await press_submit(view, interaction)

    text = reply(interaction)
    assert "may or may not have reached GitHub" in text and "could not be posted" not in text
    assert (await env.store.get_report_draft(draft["id"]))["status"] == "submitted"


# --- CodeRabbit pass 3 (F1) ----------------------------------------------------


def test_filing_failed_note_does_not_claim_nothing_was_saved():
    note = dc.INTERVIEW_FILING_FAILED_NOTE
    assert "Nothing was posted to GitHub" in note and "Nothing was saved" not in note


async def test_cancel_during_submit_still_propagates(env):
    import asyncio

    await add_target(env.store, public=False)
    draft = await make_draft(env.store)
    view = await show_preview(env, draft)

    async def cancelled(*args, **kwargs):
        raise asyncio.CancelledError()

    env.monkeypatch.setattr(env.bot, "_submit_interview_draft", cancelled)
    with pytest.raises(asyncio.CancelledError):
        await press_submit(view, make_interaction())


async def test_failed_submit_with_the_draft_not_reopened_says_so(env):
    # The owner started another draft meanwhile: the failed one is not handed
    # back, so the reply does not say it is still open.
    await add_target(env.store, public=False)
    draft = await make_draft(env.store)
    view = await show_preview(env, draft)

    async def failing(d, *args, **kwargs):
        await env.store.update_draft_status(d["id"], "abandoned")
        raise RuntimeError("boom")

    env.monkeypatch.setattr(env.bot, "_submit_interview_draft", failing)
    interaction = make_interaction()
    await press_submit(view, interaction)
    assert reply(interaction) == dc.INTERVIEW_FILING_STOPPED_NOTE
    assert view.is_finished()


async def test_failure_after_filing_does_not_say_nothing_was_posted(env):
    # The issue is filed, then the channel note fails: the draft is submitted
    # and the reply makes no claim about GitHub.
    await add_target(env.store, public=False)
    draft = await make_draft(env.store)
    view = await show_preview(env, draft)
    env.monkeypatch.setattr(
        env.bot, "_post_public_report_note", AsyncMock(side_effect=RuntimeError("note")),
    )
    interaction = make_interaction()
    await press_submit(view, interaction)

    text = reply(interaction)
    assert text == dc.INTERVIEW_FILING_STOPPED_NOTE and "Nothing was posted" not in text
    assert len(env.session.posts) == 1
    assert (await env.store.get_report_draft(draft["id"]))["status"] == "submitted"


async def test_interview_report_created_without_a_link_says_created(env):
    # Issue 15: GitHub answered 201; only the body with the link was lost.
    await add_target(env.store, public=True)
    env.bot.decision_model = FakeModel()
    draft = await make_draft(env.store)
    view = await show_preview(env, draft)
    interaction = make_interaction(consent="public")

    async def created_no_link(self, **kwargs):
        self.last_create_outcome = "created_no_link"
        return None

    env.monkeypatch.setattr(github_issues.GitHubIssueClient, "create_issue", created_no_link)
    await press_submit(view, interaction)

    text = reply(interaction)
    assert "the issue was created on GitHub" in text and "do not submit it again" in text
    assert "may or may not" not in text and "could not be posted" not in text
    # Never offered for a second submit.
    assert (await env.store.get_report_draft(draft["id"]))["status"] == "submitted"


async def test_retry_after_a_pre_post_stall_leaves_one_report_row(env):
    # Issue 17: the row of the attempt that filed nothing must not stay
    # beside the row of the retry.
    import asyncio

    from app import report_filing

    await add_target(env.store, public=False)
    draft = await make_draft(env.store)
    view = await show_preview(env, draft)
    env.monkeypatch.setattr(dc, "_REPORT_FILING_LOCK_TIMEOUT", 0.01)
    never = asyncio.Event()
    real_create = report_filing.create_capped_issue

    async def stuck(*args, **kwargs):
        await never.wait()

    env.monkeypatch.setattr(report_filing, "create_capped_issue", stuck)
    await press_submit(view, make_interaction())
    assert (await env.store.get_report_draft(draft["id"]))["status"] == "active"
    assert await report_rows(env.store) == []

    env.monkeypatch.setattr(report_filing, "create_capped_issue", real_create)
    env.monkeypatch.setattr(dc, "_REPORT_FILING_LOCK_TIMEOUT", 60.0)
    await press_submit(view, make_interaction())
    rows = await report_rows(env.store)
    assert len(rows) == 1 and rows[0][1]  # one row, with its issue link
    assert (await env.store.get_report_draft(draft["id"]))["status"] == "submitted"


async def _active_draft(env) -> int:
    return (await make_draft(env.store))["id"]


async def _unfiled(env, title="T") -> int:
    return await env.store.create_report(guild_id=GUILD, user_id=1, category="error", title=title, details="d")


async def test_delete_unfiled_report_keeps_a_filed_one(env):
    draft_id = await _active_draft(env)
    filed = await _unfiled(env, "Filed")
    await env.store.update_report_github_url(filed, "https://github.com/o/r/issues/1")
    unfiled = await _unfiled(env, "Unfiled")

    assert await env.store.delete_unfiled_report(filed, draft_id) is False
    assert await env.store.delete_unfiled_report(unfiled, draft_id) is True
    assert await env.store.delete_unfiled_report(unfiled, draft_id) is False
    assert [r[0] for r in await report_rows(env.store)] == [filed]


# --- CodeRabbit rounds on the 0.26.6 PR -----------------------------------------


@pytest.mark.parametrize("kind", ["support", "own support", "comment", "own comment"])
async def test_delete_unfiled_report_keeps_a_row_with_a_contribution(env, kind):
    # A stored support or comment was confirmed to a user, the owner
    # included: it is never deleted with the row.
    draft_id = await _active_draft(env)
    rid = await _unfiled(env)
    who = 1 if kind.startswith("own") else 2
    if kind.endswith("support"):
        assert await env.store.add_report_support(rid, who) is True
    else:
        await env.store.add_report_comment(rid, who, "me too")
    assert await env.store.delete_unfiled_report(rid, draft_id) is False
    assert [r[0] for r in await report_rows(env.store)] == [rid]


@pytest.mark.parametrize("status", ["submitting", "submitted", "abandoned"])
async def test_delete_unfiled_report_needs_the_draft_active_again(env, status):
    # Checked inside the DELETE: a draft that cannot be retried keeps its row.
    draft_id = await _active_draft(env)
    rid = await _unfiled(env)
    await env.store.update_draft_status(draft_id, status)
    assert await env.store.delete_unfiled_report(rid, draft_id) is False
    assert await env.store.delete_unfiled_report(rid, draft_id + 999) is False
    await env.store.update_draft_status(draft_id, "active")
    assert await env.store.delete_unfiled_report(rid, draft_id) is True


async def test_support_of_a_missing_report_is_not_confirmed(env):
    rid = await env.store.create_report(guild_id=GUILD, user_id=1, category="error", title="T", details="d")
    assert await env.store.add_report_support(rid, 2) is True
    assert await env.store.add_report_support(rid, 2) is True  # already stored
    assert await env.store.add_report_support(rid + 999, 2) is False


async def test_failed_submit_keeps_the_row_when_the_draft_cannot_be_retried(env):
    # The owner opened another draft while Submit ran: the original is
    # abandoned, not handed back, so there is no retry to recreate its row.
    import asyncio

    from app import report_filing

    await add_target(env.store, public=False)
    draft = await make_draft(env.store)
    view = await show_preview(env, draft)
    # Long enough to reach the GitHub step on a slow disk (the test failed on
    # Windows at 0.01 s); the write below also finishes if the timeout fires.
    env.monkeypatch.setattr(dc, "_REPORT_FILING_LOCK_TIMEOUT", 0.5)
    never = asyncio.Event()

    async def stuck(*args, **kwargs):
        write = asyncio.ensure_future(env.store.create_report_draft(
            guild_id=draft["guild_id"], user_id=draft["user_id"],
            channel_id=draft["channel_id"], project=draft["project"], category="error",
        ))
        try:
            await asyncio.shield(write)
        except asyncio.CancelledError:
            await write
            raise
        await never.wait()

    env.monkeypatch.setattr(report_filing, "create_capped_issue", stuck)
    await press_submit(view, make_interaction())
    assert (await env.store.get_report_draft(draft["id"]))["status"] == "abandoned"
    assert len(await report_rows(env.store)) == 1


async def test_comment_on_a_missing_report_is_refused(env):
    rid = await env.store.create_report(guild_id=GUILD, user_id=1, category="error", title="T", details="d")
    assert isinstance(await env.store.add_report_comment(rid, 1, "detail"), int)
    assert await env.store.add_report_comment(rid + 999, 1, "lost") is None
    async with env.store.get_connection() as db:
        cur = await db.execute("SELECT report_id, comment FROM report_comments")
        assert [tuple(r) for r in await cur.fetchall()] == [(rid, "detail")]


async def test_failed_submit_keeps_the_row_of_a_capped_report(env):
    # A cap hit posts nothing but saves the full report on this row, possibly
    # late: the row is the report, not a leftover to clean up.
    import asyncio

    from app import report_filing

    await add_target(env.store, public=False)
    draft = await make_draft(env.store)
    view = await show_preview(env, draft)
    # Long enough to reach the GitHub step on a slow disk (see above).
    env.monkeypatch.setattr(dc, "_REPORT_FILING_LOCK_TIMEOUT", 0.5)
    never = asyncio.Event()

    async def capped_then_stuck(*args, outcome=None, **kwargs):
        outcome["capped"] = True
        await never.wait()

    env.monkeypatch.setattr(report_filing, "create_capped_issue", capped_then_stuck)
    await press_submit(view, make_interaction())
    assert (await env.store.get_report_draft(draft["id"]))["status"] == "active"
    assert len(await report_rows(env.store)) == 1


# --- council review: Confirm presses during or before a re-ask ---------------


async def _preview(env):
    user = chat_user()
    message = chat_message(user)
    assert await env.bot._execute_report_creation(
        ReportCreationRequest(PROJECT, "error", TITLE, DETAILS), GUILD_OBJ, user, message=message,
        shared_context=False,
    ) == ""
    view = message.reply.await_args.kwargs["view"]
    confirm = next(item for item in view.children if getattr(item, "label", None) == "Confirm")
    return view, confirm


def _press(created_at=None):
    interaction = make_interaction()
    interaction.response.edit_message = AsyncMock()
    interaction.edit_original_response = AsyncMock()
    if created_at is not None:
        interaction.created_at = created_at
    return interaction


async def test_press_made_before_the_reask_is_refused(env):
    import datetime as _dt

    await add_target(env.store, public=False)
    view, confirm = await _preview(env)
    await env.store.update_report_repo(GUILD, PROJECT, repo=LEGACY_REPO)
    tokens_for(env, LEGACY_REPO)
    before = _dt.datetime.now(_dt.timezone.utc) - _dt.timedelta(seconds=5)
    first = _press(created_at=before + _dt.timedelta(seconds=1))
    await confirm.callback(first)
    first.edit_original_response.assert_awaited()  # asked again
    assert view.reasked_at is not None and not view.busy

    queued = _press(created_at=before + _dt.timedelta(seconds=2))  # pressed before the re-ask
    await confirm.callback(queued)
    queued.response.send_message.assert_awaited_once()
    assert "changed after you pressed Confirm" in queued.response.send_message.await_args.args[0]
    assert env.issue_calls == [] and await report_rows(env.store) == []

    later = _press(created_at=_dt.datetime.now(_dt.timezone.utc) + _dt.timedelta(seconds=1))
    await confirm.callback(later)
    assert posted_repos(env) == [LEGACY_REPO]


async def test_press_made_while_the_notice_is_drawn_is_refused(env):
    """The cutoff is taken again once the notice is on screen: a press made
    while the notice edit was in flight never saw it (CodeRabbit, #51)."""
    import datetime as _dt

    await add_target(env.store, public=False)
    view, confirm = await _preview(env)
    await env.store.update_report_repo(GUILD, PROJECT, repo=LEGACY_REPO)
    tokens_for(env, LEGACY_REPO)
    stamps = []
    first = _press(created_at=_dt.datetime.now(_dt.timezone.utc) - _dt.timedelta(seconds=5))

    async def slow_edit(**_kwargs):
        # A press lands while the edit is on its way to Discord.
        stamps.append(_dt.datetime.now(_dt.timezone.utc))

    first.edit_original_response = AsyncMock(side_effect=slow_edit)
    await confirm.callback(first)
    (mid_edit,) = stamps
    assert view.reasked_at >= mid_edit

    during = _press(created_at=mid_edit)
    await confirm.callback(during)
    assert "changed after you pressed Confirm" in during.response.send_message.await_args.args[0]
    assert env.issue_calls == [] and await report_rows(env.store) == []


async def test_failed_notice_edit_asks_again_on_the_next_press(env):
    """The new destination is taken only once the notice is shown: when that
    edit fails, the next press asks again instead of filing (cl-pr-reviewer)."""
    await add_target(env.store, public=False)
    view, confirm = await _preview(env)
    before = view.destination
    await env.store.update_report_repo(GUILD, PROJECT, repo=LEGACY_REPO)
    tokens_for(env, LEGACY_REPO)
    first = _press()
    first.edit_original_response = AsyncMock(side_effect=[RuntimeError("edit"), None])
    await confirm.callback(first)
    assert view.destination == before and not view.busy
    assert "Couldn't check" in first.followup.send.await_args.args[0]

    import datetime as _dt
    second = _press(created_at=_dt.datetime.now(_dt.timezone.utc) + _dt.timedelta(seconds=1))
    await confirm.callback(second)
    assert env.issue_calls == [] and await report_rows(env.store) == []
    second.edit_original_response.assert_awaited()  # the notice, this time
    assert view.destination != before


async def test_cancel_refuses_a_later_confirm(env):
    """Cancel claims the preview, so a Confirm handled after it files nothing."""
    await add_target(env.store, public=False)
    view, confirm = await _preview(env)
    cancel = next(item for item in view.children if getattr(item, "label", None) == "Cancel")
    await cancel.callback(_press())
    late = _press()
    await confirm.callback(late)
    assert "was cancelled" in late.response.send_message.await_args.args[0]
    assert env.issue_calls == [] and await report_rows(env.store) == []
    again = _press()
    await cancel.callback(again)
    assert "was cancelled" in again.response.send_message.await_args.args[0]


async def test_presses_while_a_confirm_is_handled_are_refused(env):
    """A real Confirm is held mid-way (its target read stalls); a second
    Confirm and a Cancel arriving meanwhile are refused, and the first files."""
    import asyncio

    await add_target(env.store, public=False)
    view, confirm = await _preview(env)
    cancel = next(item for item in view.children if getattr(item, "label", None) == "Cancel")
    gate = asyncio.Event()
    real_target = env.bot._report_target

    async def slow_target(*a, **k):
        await gate.wait()
        return await real_target(*a, **k)

    env.monkeypatch.setattr(env.bot, "_report_target", slow_target)
    first = _press()
    task = asyncio.create_task(confirm.callback(first))
    await asyncio.sleep(0)
    assert view.busy

    second, cancelling = _press(), _press()
    await confirm.callback(second)
    await cancel.callback(cancelling)
    for refused in (second, cancelling):
        refused.response.send_message.assert_awaited_once()
        assert "already being filed" in refused.response.send_message.await_args.args[0]

    gate.set()
    await task
    assert posted_repos(env) == [PRIVATE_REPO]


async def test_failed_acknowledgement_releases_the_guard(env):
    await add_target(env.store, public=False)
    view, confirm = await _preview(env)
    press = _press()
    press.response.edit_message = AsyncMock(side_effect=RuntimeError("discord down"))
    with pytest.raises(RuntimeError):
        await confirm.callback(press)
    assert not view.busy


async def test_view_timer_stops_before_the_consent_wait(env):
    """#44: once Confirm is accepted the 120 s view timer is stopped, so it
    cannot fire during the (up to 5 minute) consent prompt."""
    await add_target(env.store, public=True)
    env.bot.decision_model = FakeModel()
    view, confirm = await _preview(env)
    seen: list[bool] = []
    real_ask = env.bot._ask_report_consent

    async def ask(*a, **k):
        seen.append(view.is_finished())
        return await real_ask(*a, **k)

    env.monkeypatch.setattr(env.bot, "_ask_report_consent", ask)
    press = make_interaction(consent="private")
    press.response.edit_message = AsyncMock()
    await confirm.callback(press)
    assert seen == [True]


# --- #26: a draft from a turn that outlived /llm reset ---

async def test_late_report_dialog_leaves_a_replacement_session_alone(env):
    """The turn's own session was reset and replaced before its draft arrived.
    Cancel must not clear the replacement session's history."""
    await add_target(env.store, public=True)
    user = chat_user()
    message = chat_message(user)
    key = env.bot.conversation_router.get_key(message)
    old = SimpleNamespace(report_start_turn=None, history=["old turn"], in_report=True,
                          end_report=MagicMock())
    new = SimpleNamespace(report_start_turn=None, history=["new chat"], in_report=False,
                          end_report=MagicMock())
    env.bot._sessions[key] = new  # /llm reset, then a new chat, already happened
    result = await env.bot._execute_report_creation(
        ReportCreationRequest(PROJECT, "error", TITLE, DETAILS), GUILD_OBJ, user,
        message=message, origin_session=old,
    )
    assert result == ""
    view = message.reply.await_args.kwargs["view"]
    cancel = next(item for item in view.children if getattr(item, "label", None) == "Cancel")
    interaction = make_interaction()
    await cancel.callback(interaction)
    assert new.history == ["new chat"]
    new.end_report.assert_not_called()


async def test_report_dialog_still_clears_its_own_session(env):
    await add_target(env.store, public=True)
    user = chat_user()
    message = chat_message(user)
    key = env.bot.conversation_router.get_key(message)
    own = SimpleNamespace(report_start_turn=None, history=["report talk"], in_report=True,
                          end_report=MagicMock())
    env.bot._sessions[key] = own
    await env.bot._execute_report_creation(
        ReportCreationRequest(PROJECT, "error", TITLE, DETAILS), GUILD_OBJ, user,
        message=message, origin_session=own,
    )
    view = message.reply.await_args.kwargs["view"]
    cancel = next(item for item in view.children if getattr(item, "label", None) == "Cancel")
    await cancel.callback(make_interaction())
    assert own.history == []
    own.end_report.assert_called_once()


@pytest.mark.parametrize("name", ["Alice Full", "alice_the_reporter", "ALICE_THE_REPORTER"])
async def test_chat_draft_naming_the_reporter_stays_private(env, name):
    """An AI draft can carry the chat turn's "[Name]: " prefix into its
    details; a report that names its reporter is never posted publicly
    (cl-pr-reviewer, #51)."""
    await add_target(env.store, public=True)
    model = FakeModel()
    env.bot.decision_model = model
    interaction = await chat_confirmed(env, details=f"{name} reports that export fails on save.")

    assert model.calls == []
    assert consent_messages(interaction) == []
    rows = await report_rows(env.store)
    assert [r[2:] for r in rows] == [("private", "reporter_name")]


# ---- ops #65: a proofread preview files the corrected text unless the
# reporter asks for their own wording ------------------------------------


class _Proofreader:
    def __init__(self, title, details):
        self.answer = json.dumps({"title": title, "details": details})

    async def query(self, prompt, max_tokens=50, system_prompt=None):
        return self.answer


async def _proofread_preview(env):
    env.bot.llm_classifier = _Proofreader(TITLE + ".", DETAILS + ".")
    user = chat_user()
    message = chat_message(user)
    await env.bot._execute_report_creation(
        ReportCreationRequest(PROJECT, "error", TITLE, DETAILS), GUILD_OBJ, user, message=message,
        shared_context=False,
    )
    embed = message.reply.await_args.kwargs["embed"]
    view = message.reply.await_args.kwargs["view"]
    return message, embed, view


async def _press_label(view, label):
    button = next(item for item in view.children if getattr(item, "label", None) == label)
    interaction = make_interaction()
    interaction.response.edit_message = AsyncMock()
    await button.callback(interaction)
    return interaction


async def test_proofread_preview_files_the_corrected_text(env):
    await add_target(env.store, public=False)
    env.bot.decision_model = FakeModel()
    _, embed, view = await _proofread_preview(env)
    assert embed.fields[0].value == TITLE + "."
    assert any(f.name == "✏️ Proofread" for f in embed.fields)
    assert "Use my wording" in [getattr(i, "label", None) for i in view.children]
    await _press_label(view, "Confirm")
    (_, kwargs), = env.issue_calls
    assert kwargs["title"] == TITLE + "." and kwargs["body"].endswith(DETAILS + ".")


async def test_use_my_wording_files_the_original(env):
    await add_target(env.store, public=False)
    env.bot.decision_model = FakeModel()
    message, _, view = await _proofread_preview(env)
    view.message = SimpleNamespace(embeds=[message.reply.await_args.kwargs["embed"]], edit=AsyncMock())
    await _press_label(view, "Use my wording")
    assert "Use my wording" not in [getattr(i, "label", None) for i in view.children]
    edited, = view.message.edit.await_args.kwargs["embeds"]
    assert edited.fields[0].value == TITLE
    await _press_label(view, "Confirm")
    (_, kwargs), = env.issue_calls
    assert kwargs["title"] == TITLE and kwargs["body"].endswith(DETAILS)
    # The finished preview is no longer kept for "orig".
    assert env.bot._proofread_previews == {}


async def test_use_my_wording_updates_the_preview_a_reask_shows(env):
    """PR 101 review: a destination re-ask (#18) shows the preview embed
    again; after "Use my wording" it carries the original, and a notice
    already on screen stays."""
    await add_target(env.store, public=False)
    message, embed, view = await _proofread_preview(env)
    notice = SimpleNamespace(title="Report destination changed")
    # The re-ask edits through the interaction, so view.message still holds
    # the first preview only; the view keeps the notice itself.
    view.message = SimpleNamespace(embeds=[embed], edit=AsyncMock())
    view.notice = notice
    assert await view.use_original()
    shown = view.message.edit.await_args.kwargs["embeds"]
    assert shown[0] is embed and shown[1] is notice
    assert embed.fields[0].value == TITLE and embed.fields[3].value == DETAILS
    assert all(f.value != "Spelling and grammar were corrected. Press **Use my wording** "
               "(or type `orig`) to file it exactly as you wrote it." for f in embed.fields)


async def test_a_proofread_that_drops_the_reporters_name_stays_private(env):
    """PR 101 review: the screen reads the reporter's own words too, so a
    proofread that changes their name cannot open a public filing."""
    await add_target(env.store, public=True)
    model = FakeModel()
    env.bot.decision_model = model
    env.bot.llm_classifier = _Proofreader(TITLE, "Someone reports that export fails on save.")
    user = chat_user()
    message = chat_message(user)
    await env.bot._execute_report_creation(
        ReportCreationRequest(
            PROJECT, "error", TITLE, "Alice Full reports that export fails on save."),
        GUILD_OBJ, user, message=message, shared_context=False,
    )
    view = message.reply.await_args.kwargs["view"]
    interaction = await _press_label(view, "Confirm")
    assert model.calls == []
    assert consent_messages(interaction) == []
    rows = await report_rows(env.store)
    assert [r[2:] for r in rows] == [("private", "reporter_name")]


async def test_a_timed_out_preview_is_not_kept(env):
    await add_target(env.store, public=False)
    _, _, view = await _proofread_preview(env)
    assert list(env.bot._proofread_previews.values()) == [view]
    await view.on_timeout()
    assert env.bot._proofread_previews == {}


async def test_no_proofread_no_button(env):
    await add_target(env.store, public=False)
    env.bot.llm_classifier = _Proofreader(TITLE, DETAILS)  # nothing to fix
    user = chat_user()
    message = chat_message(user)
    await env.bot._execute_report_creation(
        ReportCreationRequest(PROJECT, "error", TITLE, DETAILS), GUILD_OBJ, user, message=message,
        shared_context=False,
    )
    view = message.reply.await_args.kwargs["view"]
    assert "Use my wording" not in [getattr(i, "label", None) for i in view.children]


async def test_use_my_wording_answers_first_and_holds_presses_during_the_edit(env):
    """Council review: the press is answered before the preview edit, and a
    Confirm during that edit is refused rather than interleaved."""
    await add_target(env.store, public=False)
    _, embed, view = await _proofread_preview(env)
    seen = []

    async def slow_edit(**kwargs):
        seen.append(view.busy)

    view.message = SimpleNamespace(embeds=[embed], edit=AsyncMock(side_effect=slow_edit))
    interaction = await _press_label(view, "Use my wording")
    interaction.response.send_message.assert_awaited()
    assert seen == [True] and view.busy is False


async def test_a_refused_orig_keeps_the_preview_reachable(env):
    """Council review: orig typed while a Confirm is being handled leaves
    the preview where a later orig finds it."""
    await add_target(env.store, public=False)
    _, _, view = await _proofread_preview(env)
    view.busy = True
    assert not await view.use_original()
    assert list(env.bot._proofread_previews.values()) == [view]
    view.busy = False
    view.message = None
    assert await view.use_original()
    assert env.bot._proofread_previews == {}


async def test_confirm_during_the_wording_acknowledgement_is_refused(env):
    """CodeRabbit review: the view is busy from the switch until the
    redraw, and the claim it releases is its own."""
    await add_target(env.store, public=False)
    _, embed, view = await _proofread_preview(env)
    view.message = SimpleNamespace(embeds=[embed], edit=AsyncMock())
    states = []

    async def acknowledge():
        states.append(view.busy)

    assert await view.use_original(acknowledge)
    assert states == [True] and view.busy is False


async def test_a_failed_acknowledgement_still_redraws_the_preview(env):
    """Ops #178: the switch to the reporter's words is made, so the preview
    is redrawn even when answering the press fails, and the view is free."""
    await add_target(env.store, public=False)
    message, embed, view = await _proofread_preview(env)
    view.message = SimpleNamespace(embeds=[embed], edit=AsyncMock())

    async def acknowledge():
        raise RuntimeError("interaction expired")

    assert await view.use_original(acknowledge)
    edited, = view.message.edit.await_args.kwargs["embeds"]
    assert edited.fields[0].value == TITLE
    assert not view.busy


async def test_a_confirm_pressed_before_the_switch_files_nothing(env):
    """Ops #178: a Confirm pressed on the corrected preview but handled after
    "Use my wording" is refused; the next press files the original."""
    import datetime

    await add_target(env.store, public=False)
    env.bot.decision_model = FakeModel()
    message, embed, view = await _proofread_preview(env)
    view.message = SimpleNamespace(embeds=[embed], edit=AsyncMock())
    pressed = dc.discord.utils.utcnow() - datetime.timedelta(seconds=1)
    assert await view.use_original()
    confirm = next(i for i in view.children if getattr(i, "label", None) == "Confirm")
    early = make_interaction()
    early.created_at = pressed
    await confirm.callback(early)
    assert env.issue_calls == []
    assert "own wording" in early.response.send_message.await_args.args[0]
    later = make_interaction()
    later.created_at = dc.discord.utils.utcnow() + datetime.timedelta(seconds=1)
    later.response.edit_message = AsyncMock()
    await confirm.callback(later)
    (_, kwargs), = env.issue_calls
    assert kwargs["title"] == TITLE and kwargs["body"].endswith(DETAILS)


async def test_a_press_from_before_the_switch_hears_about_it_while_redrawing(env):
    """PR 109 review: while the switch's redraw holds busy, a Confirm from
    before the switch is told about the switch, not that it is being filed."""
    import datetime

    await add_target(env.store, public=False)
    message, embed, view = await _proofread_preview(env)
    view.message = SimpleNamespace(embeds=[embed], edit=AsyncMock())
    pressed = dc.discord.utils.utcnow() - datetime.timedelta(seconds=1)
    assert view.switch_to_original()
    view.busy = True   # the redraw is still running
    confirm = next(i for i in view.children if getattr(i, "label", None) == "Confirm")
    early = make_interaction()
    early.created_at = pressed
    await confirm.callback(early)
    assert env.issue_calls == []
    assert "own wording" in early.response.send_message.await_args.args[0]


async def test_a_press_during_the_redraw_is_refused_once_it_ends(env):
    """PR 109 review: a Confirm pressed while the preview was being redrawn,
    but handled after, saw the corrected text and is asked again."""
    await add_target(env.store, public=False)
    env.bot.decision_model = FakeModel()
    message, embed, view = await _proofread_preview(env)
    during = []

    async def slow_edit(**kwargs):
        during.append(dc.discord.utils.utcnow())

    view.message = SimpleNamespace(embeds=[embed], edit=slow_edit)
    assert await view.use_original()
    confirm = next(i for i in view.children if getattr(i, "label", None) == "Confirm")
    pressed = make_interaction()
    pressed.created_at = during[0]
    await confirm.callback(pressed)
    assert env.issue_calls == []
    assert "own wording" in pressed.response.send_message.await_args.args[0]


async def test_a_press_handled_during_the_redraw_is_asked_again(env):
    """PR 109 review: a Confirm or Cancel handled while "Use my wording" is
    still redrawing is told the preview is switching, never that the
    report is being filed, and nothing is filed or cancelled."""
    await add_target(env.store, public=False)
    env.bot.decision_model = FakeModel()
    message, embed, view = await _proofread_preview(env)
    confirm = next(i for i in view.children if getattr(i, "label", None) == "Confirm")
    cancel = next(i for i in view.children if getattr(i, "label", None) == "Cancel")
    pressed, cancelled = make_interaction(), make_interaction()

    original = next(i for i in view.children if getattr(i, "label", None) == "Use my wording")
    again = make_interaction()

    async def edit_while_pressed(**kwargs):
        pressed.created_at = dc.discord.utils.utcnow()
        await confirm.callback(pressed)
        await cancel.callback(cancelled)
        await original.callback(again)

    view.message = SimpleNamespace(embeds=[embed], edit=edit_while_pressed)
    assert await view.use_original()
    assert "already switching" in again.response.send_message.await_args.args[0]
    assert env.issue_calls == []
    assert "own wording" in pressed.response.send_message.await_args.args[0]
    assert "being filed" not in pressed.response.send_message.await_args.args[0]
    assert "switching" in cancelled.response.send_message.await_args.args[0]
    assert not view.cancelled and not view.busy and not view.switching
