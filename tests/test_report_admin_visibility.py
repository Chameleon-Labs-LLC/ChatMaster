"""Admin controls for public report targets, startup checks and `by:me`.

The real /report_admin add_repo, /report_admin edit_repo and /reports list
callbacks are driven: the command groups are harvested once by running
BBSBot.setup_hook on a bare bot with a recording command tree (as in
tests/test_report_project_visibility.py). GitHub is faked at the aiohttp layer
and storage is a real Storage.
"""
from __future__ import annotations

import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from discord import app_commands

from app import github_issues
from app.config import GitHubIssuesSettings
from app.storage import Storage

GUILD = 4242
OTHER_GUILD = 5151
ADMIN_ID = 7
USER_ID = 1001
OTHER_USER_ID = 1002
PUBLIC_REPO = "your-org/your-bot"
PRIVATE_REPO = "your-org/your-bot-private"
NAME = "Proj"


# --- harvesting the real commands -------------------------------------------

_HARVEST: dict = {}


async def _commands():
    if _HARVEST:
        return _HARVEST["bot"], _HARVEST["admin"], _HARVEST["list"]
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
    admin = next(c for c in tree.added if getattr(c, "name", None) == "report_admin")
    reports = next(c for c in tree.added if getattr(c, "name", None) == "reports")
    _HARVEST.update(
        bot=bot,
        admin={c.name: c for c in admin.commands},
        list=next(c for c in reports.commands if c.name == "list"),
    )
    return bot, _HARVEST["admin"], _HARVEST["list"]


# --- a fake GitHub ------------------------------------------------------------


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


class FakeGitHub:
    """``private`` maps owner/repo to True (private), False (public) or None
    (GitHub does not answer). ``issues`` maps owner/repo to the list endpoint's
    items; ``search`` is what the search endpoint returns."""

    def __init__(self):
        self.private: dict[str, bool | None] = {PUBLIC_REPO: False, PRIVATE_REPO: True}
        self.issues: dict[str, list[dict]] = {}
        self.search: list[dict] = []
        self.gets: list[str] = []
        self.no_token: set[str] = set()

    def session_class(self):
        outer = self

        class Session:
            def __init__(self, *a, **k):
                pass

            def get(self, url, params=None, headers=None):
                outer.gets.append(url)
                if url.endswith("/search/issues"):
                    return _Resp(200, {"items": outer.search})
                path = url.split("https://api.github.com/repos/")[1]
                if path.endswith("/issues"):
                    return _Resp(200, outer.issues.get(path[: -len("/issues")], []))
                state = outer.private.get(path)
                if state is None:
                    return _Resp(500, {})
                if state == "internal":
                    return _Resp(200, {"private": True, "visibility": "internal"})
                return _Resp(200, {"private": state})

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

        return Session

    def visibility_gets(self) -> list[str]:
        return [u for u in self.gets if "/issues" not in u and "/search" not in u]


def gh_issue(number, repo=PUBLIC_REPO, title="t", body_user="bot"):
    return {
        "number": number, "title": title, "state": "open", "state_reason": None,
        "html_url": f"https://github.com/{repo}/issues/{number}",
        # GitHub sends this on every issue; search results are kept by it.
        "repository_url": f"https://api.github.com/repos/{repo}",
        "user": {"login": body_user}, "created_at": "2026-12-01T00:00:00Z",
        "updated_at": "2026-12-02T00:00:00Z", "labels": [{"name": "bug"}],
    }


# --- interaction helpers ------------------------------------------------------


def make_interaction(user_id=ADMIN_ID, guild_id=GUILD):
    sent: list[str] = []

    async def send_message(content=None, **kwargs):
        sent.append(content)

    async def followup_send(content=None, **kwargs):
        sent.append(content)

    interaction = SimpleNamespace(
        user=SimpleNamespace(id=user_id),
        guild=SimpleNamespace(id=guild_id),
        response=SimpleNamespace(
            defer=AsyncMock(), send_message=AsyncMock(side_effect=send_message),
        ),
        followup=SimpleNamespace(send=AsyncMock(side_effect=followup_send)),
        sent=sent,
    )
    return interaction


def text_of(interaction) -> str:
    assert len(interaction.sent) == 1, interaction.sent
    return interaction.sent[0]


@pytest.fixture
async def env(tmp_path, monkeypatch):
    store = Storage(str(tmp_path / "t.sqlite3"))
    await store.init()
    bot, admin, list_cmd = await _commands()
    gh = FakeGitHub()
    monkeypatch.setattr(
        github_issues, "resolve_github_token",
        lambda repo: None if repo in gh.no_token else "t",
    )
    monkeypatch.setattr(github_issues.aiohttp, "ClientSession", gh.session_class())
    monkeypatch.setattr(bot, "get_effective_permissions", lambda uid, i, **_kw: (uid == ADMIN_ID, False), raising=False)
    bot.storage = store
    bot.decision_model = None
    bot.cfg = SimpleNamespace(github_issues=None)
    bot.github_issues = None
    bot._public_target_without_model_warned = set()

    async def add(**kwargs):
        interaction = make_interaction(kwargs.pop("user_id", ADMIN_ID))
        kwargs.setdefault("name", NAME)
        kwargs.setdefault("repo", PUBLIC_REPO)
        await admin["add_repo"].callback(interaction, **kwargs)
        return interaction

    async def edit(**kwargs):
        interaction = make_interaction(kwargs.pop("user_id", ADMIN_ID))
        kwargs.setdefault("name", NAME)
        await admin["edit_repo"].callback(interaction, **kwargs)
        return interaction

    yield SimpleNamespace(
        bot=bot, store=store, gh=gh, add=add, edit=edit, list_cmd=list_cmd,
        monkeypatch=monkeypatch, bot_admin=admin,
    )
    await store.close_all_connections()


async def stored(store, name=NAME):
    return await store.get_report_repo_visibility(GUILD, name)


# --- /report_admin add_repo ---------------------------------------------------


async def test_add_repo_public_requires_private_repo(env):
    interaction = await env.add(public=True)
    text = text_of(interaction)
    assert PUBLIC_REPO in text and "private repository" in text
    assert await env.store.get_report_repo(GUILD, NAME) is None
    assert env.gh.gets == []


async def test_add_repo_public_refused_when_github_says_private(env):
    env.gh.private[PUBLIC_REPO] = True
    interaction = await env.add(public=True, private_repo=PRIVATE_REPO)
    text = text_of(interaction)
    assert PUBLIC_REPO in text and "not public on GitHub" in text
    assert await env.store.get_report_repo(GUILD, NAME) is None


async def test_add_repo_private_repo_refused_when_github_says_public(env):
    env.gh.private[PRIVATE_REPO] = False
    interaction = await env.add(public=True, private_repo=PRIVATE_REPO)
    text = text_of(interaction)
    assert PRIVATE_REPO in text and "is public on GitHub" in text
    assert await env.store.get_report_repo(GUILD, NAME) is None


@pytest.mark.parametrize("unknown_repo", [PUBLIC_REPO, PRIVATE_REPO])
async def test_add_repo_refused_when_visibility_unknown(env, unknown_repo):
    env.gh.private[unknown_repo] = None
    interaction = await env.add(public=True, private_repo=PRIVATE_REPO)
    text = text_of(interaction)
    assert unknown_repo in text and "try again" in text
    assert await env.store.get_report_repo(GUILD, NAME) is None


async def test_add_repo_public_ok(env):
    interaction = await env.add(public=True, private_repo=f"  {PRIVATE_REPO}  ")
    assert await stored(env.store) == (True, PRIVATE_REPO)
    text = text_of(interaction)
    assert "posted publicly in redacted form" in text
    assert "after the reporter agrees" in text
    assert PRIVATE_REPO in text
    # Ephemeral, as these commands always are.
    for call in (*interaction.response.send_message.await_args_list,
                 *interaction.followup.send.await_args_list):
        assert call.kwargs.get("ephemeral") is True


async def test_add_repo_without_new_options_is_unchanged(env):
    interaction = await env.add()
    assert "Added repo" in text_of(interaction)
    assert await stored(env.store) == (False, None)
    assert env.gh.gets == []


async def test_add_repo_private_repo_same_as_repo_refused_ignoring_case(env):
    interaction = await env.add(public=True, private_repo=PUBLIC_REPO.upper())
    text = text_of(interaction)
    assert PUBLIC_REPO in text and "differ" in text
    assert await env.store.get_report_repo(GUILD, NAME) is None


@pytest.mark.parametrize("public", [True, None])
async def test_add_repo_whitespace_private_repo_refused(env, public):
    interaction = await env.add(public=public, private_repo="   ")
    assert PUBLIC_REPO in text_of(interaction)
    assert await env.store.get_report_repo(GUILD, NAME) is None


@pytest.mark.parametrize("bad", ["justaname", "a/b/c", "o/ x", "/x", "o/"])
async def test_add_repo_private_repo_shape_refused(env, bad):
    interaction = await env.add(public=True, private_repo=bad)
    assert "owner/name" in text_of(interaction)
    assert await env.store.get_report_repo(GUILD, NAME) is None


@pytest.mark.parametrize("missing", [PUBLIC_REPO, PRIVATE_REPO])
async def test_add_repo_missing_token_names_the_repository(env, missing):
    env.gh.no_token.add(missing)
    interaction = await env.add(public=True, private_repo=PRIVATE_REPO)
    text = text_of(interaction)
    assert missing in text and "token is not configured" in text
    assert "GITHUB_TOKEN" in text
    assert await env.store.get_report_repo(GUILD, NAME) is None


async def test_add_repo_private_repo_without_public_is_stored_and_checked(env):
    interaction = await env.add(private_repo=PRIVATE_REPO)
    assert await stored(env.store) == (False, PRIVATE_REPO)
    assert "Added repo" in text_of(interaction)
    assert env.gh.visibility_gets() == [f"https://api.github.com/repos/{PRIVATE_REPO}"]


async def test_add_repo_private_repo_without_public_refused_when_public_on_github(env):
    env.gh.private[PRIVATE_REPO] = False
    interaction = await env.add(private_repo=PRIVATE_REPO)
    assert "is public on GitHub" in text_of(interaction)
    assert await env.store.get_report_repo(GUILD, NAME) is None


async def test_add_repo_readd_keeps_stored_public_and_rechecks_it(env):
    await env.add(public=True, private_repo=PRIVATE_REPO)
    # Re-adding with the repository the private one points at is refused.
    interaction = await env.add(repo=PRIVATE_REPO)
    assert "differ" in text_of(interaction)
    assert await stored(env.store) == (True, PRIVATE_REPO)


async def test_non_admin_cannot_add_or_edit(env):
    await env.store.add_report_repo(guild_id=GUILD, name=NAME, repo=PUBLIC_REPO)
    add = await env.add(user_id=USER_ID, public=True, private_repo=PRIVATE_REPO, name="Other")
    edit = await env.edit(user_id=USER_ID, public=True, private_repo=PRIVATE_REPO)
    assert text_of(add).endswith("Admin only.")
    assert text_of(edit).endswith("Admin only.")
    assert await env.store.get_report_repo(GUILD, "Other") is None
    assert await stored(env.store) == (False, None)
    assert env.gh.gets == []


# --- /report_admin edit_repo --------------------------------------------------


async def test_edit_repo_can_turn_public_off_and_keeps_private_repo(env):
    await env.add(public=True, private_repo=PRIVATE_REPO)
    interaction = await env.edit(public=False)
    assert "Updated repo" in text_of(interaction)
    assert await stored(env.store) == (False, PRIVATE_REPO)


async def test_edit_repo_can_turn_public_on_with_stored_private_repo(env):
    await env.add(private_repo=PRIVATE_REPO)
    interaction = await env.edit(public=True)
    assert await stored(env.store) == (True, PRIVATE_REPO)
    text = text_of(interaction)
    assert "posted publicly in redacted form" in text and PRIVATE_REPO in text


async def test_edit_repo_public_on_with_no_stored_private_repo_refused(env):
    await env.add()
    interaction = await env.edit(public=True)
    assert "private repository" in text_of(interaction)
    assert await stored(env.store) == (False, None)


async def test_edit_repo_public_on_with_unusable_stored_private_repo_refused(env):
    # A row written before the rules (or by hand) whose private repo is the
    # main repository itself.
    await env.store.add_report_repo(
        guild_id=GUILD, name=NAME, repo=PUBLIC_REPO, private_repo=PUBLIC_REPO.upper(),
    )
    interaction = await env.edit(public=True)
    assert "differ" in text_of(interaction)
    assert await stored(env.store) == (False, PUBLIC_REPO.upper())


async def test_edit_repo_private_repo_same_as_repo_refused(env):
    await env.add()
    interaction = await env.edit(private_repo=PUBLIC_REPO.title())
    assert "differ" in text_of(interaction)
    assert await stored(env.store) == (False, None)


async def test_edit_repo_new_repo_equal_to_stored_private_repo_refused(env):
    await env.add(public=True, private_repo=PRIVATE_REPO)
    env.gh.private[PRIVATE_REPO] = False  # would pass the "is public" check
    interaction = await env.edit(repo=PRIVATE_REPO)
    assert "differ" in text_of(interaction)
    row = await env.store.get_report_repo(GUILD, NAME)
    assert row[2] == PUBLIC_REPO


async def test_edit_repo_public_on_refused_when_github_says_private(env):
    await env.add(private_repo=PRIVATE_REPO)
    env.gh.private[PUBLIC_REPO] = True
    interaction = await env.edit(public=True)
    assert "not public on GitHub" in text_of(interaction)
    assert await stored(env.store) == (False, PRIVATE_REPO)


async def test_edit_repo_clearing_private_repo_while_public_is_refused(env):
    await env.add(public=True, private_repo=PRIVATE_REPO)
    interaction = await env.edit(private_repo="none")
    text = text_of(interaction)
    assert PUBLIC_REPO in text and "public" in text
    assert await stored(env.store) == (True, PRIVATE_REPO)


# Adversarial pass (N): clearing the private repository makes the target the
# plain one, filing full reports in its repository. These two tests used to
# clear it on a repository GitHub says is public (and asserted that it saved).


async def test_edit_repo_clearing_private_repo_on_a_public_github_repo_is_refused(env):
    await env.add(private_repo=PRIVATE_REPO)
    interaction = await env.edit(private_repo="none")
    text = text_of(interaction)
    assert "Not saved" in text and "public on GitHub" in text
    assert await stored(env.store) == (False, PRIVATE_REPO)


async def test_edit_repo_turning_public_off_and_clearing_on_a_public_github_repo_is_refused(env):
    await env.add(public=True, private_repo=PRIVATE_REPO)
    interaction = await env.edit(public=False, private_repo="none")
    assert "public on GitHub" in text_of(interaction)
    assert await stored(env.store) == (True, PRIVATE_REPO)


async def test_edit_repo_can_clear_private_repo_when_repo_is_private_on_github(env):
    await env.add(private_repo=PRIVATE_REPO)
    env.gh.private[PUBLIC_REPO] = True
    interaction = await env.edit(private_repo="none")
    assert "Updated repo" in text_of(interaction)
    assert await stored(env.store) == (False, None)


async def test_edit_repo_can_turn_public_off_and_clear_together_on_a_private_github_repo(env):
    await env.add(public=True, private_repo=PRIVATE_REPO)
    env.gh.private[PUBLIC_REPO] = True
    interaction = await env.edit(public=False, private_repo="none")
    assert "Updated repo" in text_of(interaction)
    assert await stored(env.store) == (False, None)


async def test_rollback_command_points_target_at_its_private_repo_in_one_step(env):
    # Docs/Instructions/env-and-discord-setup.md, "Before rolling back":
    # /report_admin edit_repo name:<name> repo:<private repo> public:False private_repo:none
    await env.add(public=True, private_repo=PRIVATE_REPO)
    refusal = await env.bot._report_target_refusal(
        name=NAME, repo=PRIVATE_REPO, public=False, stored_private=PRIVATE_REPO,
        private_repo="none", clear_private=True,
    )
    assert refusal is None
    interaction = await env.edit(repo=PRIVATE_REPO, public=False, private_repo="none")
    assert "Updated repo" in text_of(interaction)
    row = await env.store.get_report_repo(GUILD, NAME)
    assert row[2] == PRIVATE_REPO
    assert await stored(env.store) == (False, None)


async def test_edit_repo_other_fields_do_not_touch_github(env):
    await env.add(public=True, private_repo=PRIVATE_REPO)
    env.gh.gets.clear()
    interaction = await env.edit(categories="error")
    assert "Updated repo" in text_of(interaction)
    assert env.gh.gets == []
    assert await stored(env.store) == (True, PRIVATE_REPO)


async def test_other_is_refused_as_a_project_category(env):
    await env.add(public=True, private_repo=PRIVATE_REPO)
    interaction = await env.edit(categories="error,other")
    assert "Invalid categories: other" in text_of(interaction)


async def test_a_stored_other_category_is_read_as_suggestion(env):
    await env.add(public=True, private_repo=PRIVATE_REPO)
    async with env.store.get_connection() as db:
        await db.execute("UPDATE report_repos SET categories = ?", ('["error", "other"]',))
        await db.commit()
    rows = await env.store.list_report_repos(GUILD)
    assert rows[0][3] == ["error", "suggestion"]
    row = await env.store.get_report_repo(GUILD, rows[0][1])
    assert row[3] == ["error", "suggestion"]
    # The filing path reads its categories from this snapshot.
    targets = await env.store.list_report_target_rows(GUILD)
    assert targets[0][3] == ["error", "suggestion"]
    assert "suggestion" in targets[0][3]


def test_config_reads_a_retired_other_category_as_suggestion():
    from app.config import _report_categories

    assert _report_categories(["error", "other"]) == ["error", "suggestion"]
    assert _report_categories(["other", "suggestion"]) == ["suggestion"]
    assert _report_categories("other") == []


def test_draft_without_a_category_is_labelled_as_filed():
    from app.report_interview import format_draft_preview
    from app.report_visibility import build_public_body_for_draft

    for category in (None, "", "other"):
        draft = {"title": "T", "description": "D", "category": category, "fields": {}}
        assert "**Category**: Feature Request" in build_public_body_for_draft(report_id=1, draft=draft)
        assert "**Category:** Feature Request" in format_draft_preview(draft)


# --- startup checks -----------------------------------------------------------


def _bot_with_config(*, public=True, private_repo=PRIVATE_REPO, max_probability=0.2, model=None):
    from app.discord_client import BBSBot

    bot = object.__new__(BBSBot)
    bot.cfg = SimpleNamespace(github_issues=GitHubIssuesSettings(
        enabled=True, repo=PUBLIC_REPO, create_for_categories=["error"],
        public=public, private_repo=private_repo, public_max_probability=max_probability,
    ))
    bot.decision_model = model
    return bot


def _records(caplog, level):
    return [r for r in caplog.records if r.levelno == level]


async def test_startup_warns_public_target_without_decision_model(caplog):
    bot = _bot_with_config(model=None)
    with caplog.at_level(logging.INFO, logger="discord"):
        bot._log_report_target_config()
    warnings = _records(caplog, logging.WARNING)
    assert len(warnings) == 1
    message = warnings[0].getMessage()
    assert "public report target configured without a decision model" in message
    assert "privately" in message
    assert _records(caplog, logging.ERROR) == []


async def test_startup_warns_when_decision_model_has_no_key(caplog):
    bot = _bot_with_config(model=SimpleNamespace(is_configured=False))
    with caplog.at_level(logging.INFO, logger="discord"):
        bot._log_report_target_config()
    assert any("without a decision model" in r.getMessage() for r in _records(caplog, logging.WARNING))


async def test_startup_quiet_when_public_target_has_a_usable_model(caplog):
    bot = _bot_with_config(model=SimpleNamespace(is_configured=True))
    with caplog.at_level(logging.INFO, logger="discord"):
        bot._log_report_target_config()
    assert _records(caplog, logging.WARNING) == []
    assert _records(caplog, logging.ERROR) == []


async def test_startup_quiet_when_nothing_is_public(caplog):
    bot = _bot_with_config(public=False, private_repo="")
    with caplog.at_level(logging.INFO, logger="discord"):
        bot._log_report_target_config()
    assert _records(caplog, logging.WARNING) == []
    assert _records(caplog, logging.ERROR) == []


@pytest.mark.parametrize("private_repo", ["", "   ", PUBLIC_REPO.upper()])
async def test_startup_error_config_public_without_private_repo(caplog, private_repo):
    bot = _bot_with_config(private_repo=private_repo, model=SimpleNamespace(is_configured=True))
    with caplog.at_level(logging.INFO, logger="discord"):
        bot._log_report_target_config()
    errors = _records(caplog, logging.ERROR)
    assert len(errors) == 1
    message = errors[0].getMessage()
    assert PUBLIC_REPO in message and "saved and not posted" in message
    target = bot._config_report_target()
    assert target.is_public is False and target.public is True


@pytest.mark.parametrize("value", [0.0, -0.1, 1.5, float("nan"), float("inf")])
async def test_startup_error_for_bad_threshold(caplog, value):
    bot = _bot_with_config(max_probability=value, model=SimpleNamespace(is_configured=True))
    with caplog.at_level(logging.INFO, logger="discord"):
        bot._log_report_target_config()
    errors = _records(caplog, logging.ERROR)
    assert len(errors) == 1 and "public_max_probability" in errors[0].getMessage()
    assert "privately" in errors[0].getMessage()


@pytest.mark.parametrize("raw", ["true", "false", '"low"', "null", "[]"])
async def test_startup_error_for_non_numeric_threshold_in_config(tmp_path, caplog, raw):
    from app.config import AppConfig
    from app.discord_client import BBSBot
    from tests.test_config import _MINIMAL

    cfg_path = tmp_path / "cfg.yaml"
    cfg_path.write_text(
        _MINIMAL + "\n"
        f"github_issues:\n  enabled: true\n  repo: {PUBLIC_REPO}\n  public_max_probability: {raw}\n",
        encoding="utf-8",
    )
    bot = object.__new__(BBSBot)
    bot.cfg = AppConfig.load(str(cfg_path))  # never raises for a bad threshold
    bot.decision_model = None
    with caplog.at_level(logging.INFO, logger="discord"):
        bot._log_report_target_config()
    errors = _records(caplog, logging.ERROR)
    assert len(errors) == 1 and "public_max_probability" in errors[0].getMessage()


@pytest.mark.parametrize("value", [True, False, "0.2"])
async def test_startup_error_for_bool_or_string_threshold(caplog, value):
    bot = _bot_with_config(max_probability=value, model=SimpleNamespace(is_configured=True))
    with caplog.at_level(logging.INFO, logger="discord"):
        bot._log_report_target_config()
    errors = _records(caplog, logging.ERROR)
    assert len(errors) == 1 and "public_max_probability" in errors[0].getMessage()


async def test_startup_accepts_threshold_of_one(caplog):
    bot = _bot_with_config(max_probability=1.0, model=SimpleNamespace(is_configured=True))
    with caplog.at_level(logging.INFO, logger="discord"):
        bot._log_report_target_config()
    assert _records(caplog, logging.ERROR) == []


@pytest.mark.parametrize("state, level", [
    (True, None), (False, logging.ERROR), (None, logging.WARNING),
])
async def test_config_private_repo_check_logs_the_outcome(env, caplog, state, level):
    bot = _bot_with_config(model=SimpleNamespace(is_configured=True))
    env.gh.private[PRIVATE_REPO] = state
    with caplog.at_level(logging.INFO, logger="discord"):
        await bot._verify_config_private_repo()
    problems = [r for r in caplog.records if r.name == "discord" and r.levelno >= logging.WARNING]
    if level is None:
        assert problems == []
    else:
        assert [r.levelno for r in problems] == [level]
        assert PRIVATE_REPO in problems[0].getMessage()


async def test_config_private_repo_check_without_token_is_an_error(env, caplog):
    bot = _bot_with_config(model=SimpleNamespace(is_configured=True))
    env.gh.no_token.add(PRIVATE_REPO)
    with caplog.at_level(logging.INFO, logger="discord"):
        await bot._verify_config_private_repo()
    assert [r.levelno for r in caplog.records
            if r.name == "discord" and r.levelno >= logging.WARNING] == [logging.ERROR]
    assert env.gh.gets == []


@pytest.mark.parametrize("private_repo", ["", "   "])
async def test_config_private_repo_check_skipped_only_without_a_private_repo(env, caplog, private_repo):
    bot = _bot_with_config(public=False, private_repo=private_repo)
    await bot._verify_config_private_repo()
    assert env.gh.gets == []


@pytest.mark.parametrize("state, level", [
    (True, None), (False, logging.ERROR), (None, logging.WARNING),
])
async def test_config_private_repo_checked_when_not_public(env, caplog, state, level):
    bot = _bot_with_config(public=False)
    env.gh.private[PRIVATE_REPO] = state
    with caplog.at_level(logging.INFO, logger="discord"):
        await bot._verify_config_private_repo()
    assert env.gh.gets != []
    problems = [r for r in caplog.records if r.name == "discord" and r.levelno >= logging.WARNING]
    if level is None:
        assert problems == []
    else:
        assert [r.levelno for r in problems] == [level]
        assert PRIVATE_REPO in problems[0].getMessage()


async def test_config_private_repo_without_token_is_an_error_when_not_public(env, caplog):
    bot = _bot_with_config(public=False)
    env.gh.no_token.add(PRIVATE_REPO)
    with caplog.at_level(logging.INFO, logger="discord"):
        await bot._verify_config_private_repo()
    assert [r.levelno for r in caplog.records
            if r.name == "discord" and r.levelno >= logging.WARNING] == [logging.ERROR]


@pytest.mark.parametrize("public", [False, True])
@pytest.mark.parametrize("private_repo", [PUBLIC_REPO.upper(), "not-a-repo", "a/b/c"])
async def test_startup_error_for_invalid_config_private_repo(env, caplog, public, private_repo):
    bot = _bot_with_config(public=public, private_repo=private_repo,
                           model=SimpleNamespace(is_configured=True))
    with caplog.at_level(logging.INFO, logger="discord"):
        bot._log_report_target_config()
        await bot._verify_config_private_repo()
    errors = _records(caplog, logging.ERROR)
    assert len(errors) == 1
    message = errors[0].getMessage()
    assert PUBLIC_REPO in message and "saved and not posted" in message
    assert bot._config_report_target().blocked == "private_repo_invalid"
    assert env.gh.gets == []


async def test_startup_quiet_for_usable_private_repo_when_not_public(caplog):
    bot = _bot_with_config(public=False)
    with caplog.at_level(logging.INFO, logger="discord"):
        bot._log_report_target_config()
    assert _records(caplog, logging.WARNING) == [] and _records(caplog, logging.ERROR) == []


# --- the lazy warning for guild targets ---------------------------------------


async def test_lazy_warning_once_per_guild_project_not_per_report(env, caplog):
    await env.store.add_report_repo(
        guild_id=GUILD, name=NAME, repo=PUBLIC_REPO, public=True, private_repo=PRIVATE_REPO,
    )
    await env.store.add_report_repo(
        guild_id=GUILD, name="Second", repo=PUBLIC_REPO, public=True, private_repo=PRIVATE_REPO,
    )
    await env.store.add_report_repo(
        guild_id=OTHER_GUILD, name=NAME, repo=PUBLIC_REPO, public=True, private_repo=PRIVATE_REPO,
    )
    with caplog.at_level(logging.INFO, logger="discord"):
        await env.bot._report_target(GUILD, NAME)
        await env.bot._report_target(GUILD, NAME)
        warnings = [r for r in _records(caplog, logging.WARNING)
                    if "without a decision model" in r.getMessage()]
        assert len(warnings) == 1
        assert str(GUILD) in warnings[0].getMessage() and NAME in warnings[0].getMessage()
        await env.bot._report_target(GUILD, "Second")
        await env.bot._report_target(OTHER_GUILD, NAME)
        warnings = [r for r in _records(caplog, logging.WARNING)
                    if "without a decision model" in r.getMessage()]
        assert len(warnings) == 3


async def test_lazy_warning_not_logged_for_private_target_or_usable_model(env, caplog):
    # Another repository: a target naming the public target's repository is
    # bound by that target's policy (council review), so it would be public.
    await env.store.add_report_repo(guild_id=GUILD, name=NAME, repo="your-org/plain-repo")
    await env.store.add_report_repo(
        guild_id=GUILD, name="Second", repo=PUBLIC_REPO, public=True, private_repo=PRIVATE_REPO,
    )
    with caplog.at_level(logging.INFO, logger="discord"):
        await env.bot._report_target(GUILD, NAME)
        env.bot.decision_model = SimpleNamespace(is_configured=True)
        await env.bot._report_target(GUILD, "Second")
    assert _records(caplog, logging.WARNING) == []


# --- by:me --------------------------------------------------------------------


async def run_list(env, *, user_id=USER_ID, guild_id=GUILD, by="me"):
    interaction = make_interaction(user_id, guild_id)
    await env.list_cmd.callback(interaction, project=None, state=None, label=None, limit=25, by=by)
    return interaction


def listed_numbers(interaction) -> list[int]:
    embeds = [c.kwargs["embed"] for c in interaction.followup.send.await_args_list if "embed" in c.kwargs]
    numbers: list[int] = []
    for embed in embeds:
        for field in embed.fields:
            numbers.append(int(field.name.split("#")[1].split()[0]))
    return sorted(numbers)


async def report_with_url(env, *, user_id, guild_id, url):
    rid = await env.store.create_report(
        guild_id=guild_id, user_id=user_id, category="error", title="t", details=None,
    )
    await env.store.update_report_github_url(rid, url)
    return rid


async def test_by_me_includes_issues_from_reports_table(env):
    await env.store.add_report_repo(guild_id=GUILD, name=NAME, repo=PUBLIC_REPO)
    # Issue 1 has the user ID in its body (found by search); issue 2 is a
    # redacted public issue whose URL is recorded for this user only.
    env.gh.search = [gh_issue(1)]
    env.gh.issues[PUBLIC_REPO] = [gh_issue(1), gh_issue(2), gh_issue(3)]
    await report_with_url(env, user_id=USER_ID, guild_id=GUILD,
                          url=f"https://github.com/{PUBLIC_REPO}/issues/2/")
    interaction = await run_list(env)
    assert listed_numbers(interaction) == [1, 2]


async def test_by_me_never_lists_another_users_or_guilds_issues(env):
    await env.store.add_report_repo(guild_id=GUILD, name=NAME, repo=PUBLIC_REPO)
    env.gh.issues[PUBLIC_REPO] = [gh_issue(2), gh_issue(3), gh_issue(4)]
    await report_with_url(env, user_id=USER_ID, guild_id=GUILD,
                          url=f"https://github.com/{PUBLIC_REPO}/issues/2")
    await report_with_url(env, user_id=OTHER_USER_ID, guild_id=GUILD,
                          url=f"https://github.com/{PUBLIC_REPO}/issues/3")
    await report_with_url(env, user_id=USER_ID, guild_id=OTHER_GUILD,
                          url=f"https://github.com/{PUBLIC_REPO}/issues/4")
    interaction = await run_list(env)
    assert listed_numbers(interaction) == [2]


async def test_by_me_matches_urls_exactly(env):
    await env.store.add_report_repo(guild_id=GUILD, name=NAME, repo=PUBLIC_REPO)
    env.gh.issues[PUBLIC_REPO] = [gh_issue(2), gh_issue(20)]
    await report_with_url(env, user_id=USER_ID, guild_id=GUILD,
                          url=f"https://github.com/{PUBLIC_REPO}/issues/2")
    interaction = await run_list(env)
    assert listed_numbers(interaction) == [2]


async def test_by_me_without_recorded_reports_does_not_list_the_repository(env):
    await env.store.add_report_repo(guild_id=GUILD, name=NAME, repo=PUBLIC_REPO)
    env.gh.issues[PUBLIC_REPO] = [gh_issue(2)]
    interaction = await run_list(env)
    assert listed_numbers(interaction) == []
    assert "No open issues found by you" in text_of(interaction)
    assert not any("/repos/" in u and u.endswith("/issues") for u in env.gh.gets)


async def test_by_other_user_still_uses_the_body_search_only(env):
    await env.store.add_report_repo(guild_id=GUILD, name=NAME, repo=PUBLIC_REPO)
    env.gh.search = [gh_issue(5)]
    env.gh.issues[PUBLIC_REPO] = [gh_issue(2)]
    await report_with_url(env, user_id=OTHER_USER_ID, guild_id=GUILD,
                          url=f"https://github.com/{PUBLIC_REPO}/issues/2")
    interaction = await run_list(env, by=str(OTHER_USER_ID))
    assert listed_numbers(interaction) == [5]


# --- third council pass: raw config types -------------------------------------


def _bot_from_yaml(tmp_path, extra: str):
    from app.config import AppConfig
    from app.discord_client import BBSBot
    from tests.test_config import _MINIMAL

    cfg_path = tmp_path / "cfg.yaml"
    cfg_path.write_text(
        _MINIMAL + f"\ngithub_issues:\n  enabled: true\n  repo: {PUBLIC_REPO}\n" + extra,
        encoding="utf-8",
    )
    bot = object.__new__(BBSBot)
    bot.cfg = SimpleNamespace(github_issues=AppConfig.load(str(cfg_path)).github_issues)
    bot.decision_model = SimpleNamespace(is_configured=True)
    return bot


@pytest.mark.parametrize("extra, reason", [
    ("  private_repo: false\n", "private_repo_invalid"),
    ("  private_repo: 0\n", "private_repo_invalid"),
    ("  private_repo: []\n", "private_repo_invalid"),
    ("  private_repo: {}\n", "private_repo_invalid"),
    ('  public: "false"\n', "public_flag_invalid"),
    ("  public: 1\n", "public_flag_invalid"),
    ('  public: "yes"\n', "public_flag_invalid"),
])
async def test_startup_error_and_blocked_target_for_raw_config_types(env, tmp_path, caplog, extra, reason):
    bot = _bot_from_yaml(tmp_path, extra)
    with caplog.at_level(logging.INFO, logger="discord"):
        bot._log_report_target_config()
        await bot._verify_config_private_repo()
    errors = _records(caplog, logging.ERROR)
    assert len(errors) == 1
    message = errors[0].getMessage()
    assert PUBLIC_REPO in message and "saved and not posted" in message
    assert bot._config_report_target().blocked == reason
    assert env.gh.gets == []


async def test_startup_quiet_for_absent_or_null_config_values(tmp_path, caplog):
    bot = _bot_from_yaml(tmp_path, "  public: null\n  private_repo: null\n")
    with caplog.at_level(logging.INFO, logger="discord"):
        bot._log_report_target_config()
    assert _records(caplog, logging.ERROR) == [] and _records(caplog, logging.WARNING) == []
    target = bot._config_report_target()
    assert (target.public, target.private_repo, target.blocked) == (False, None, None)


async def test_edit_refused_when_stored_values_have_the_wrong_type(env):
    await env.store.add_report_repo(guild_id=GUILD, name=NAME, repo=PUBLIC_REPO)
    async with env.store.get_connection() as db:
        await db.execute("UPDATE report_repos SET private_repo = ? WHERE name = ?", (b"o/p", NAME))
        await db.commit()
    interaction = await env.edit(public=True)
    assert "stored private repository" in text_of(interaction)
    assert env.gh.gets == []


# --- adversarial pass ----------------------------------------------------------
# N: a command whose result is the plain target (full reports filed in the
# repository itself) and that takes protection away needs GitHub to say the
# repository is private; a plain target for a repository another server
# protects is refused without naming that server.


async def test_clearing_private_repo_refused_when_github_does_not_answer(env):
    await env.add(private_repo=PRIVATE_REPO)
    env.gh.private[PUBLIC_REPO] = None
    interaction = await env.edit(private_repo="none")
    assert "could not check" in text_of(interaction)
    assert await stored(env.store) == (False, PRIVATE_REPO)


async def test_clearing_private_repo_refused_without_a_token(env):
    await env.add(private_repo=PRIVATE_REPO)
    env.gh.no_token.add(PUBLIC_REPO)
    interaction = await env.edit(private_repo="none")
    assert "Not saved" in text_of(interaction)
    assert await stored(env.store) == (False, PRIVATE_REPO)


async def test_turning_public_off_without_private_repo_needs_a_private_github_repo(env):
    # A row stored public with no private repository (blocked today).
    await env.add()
    await env.store.update_report_repo(GUILD, NAME, public=True)
    interaction = await env.edit(public=False)
    assert "public on GitHub" in text_of(interaction)
    assert await stored(env.store) == (True, None)
    env.gh.private[PUBLIC_REPO] = True
    interaction = await env.edit(public=False)
    assert "Updated repo" in text_of(interaction)
    assert await stored(env.store) == (False, None)


async def test_moving_a_protected_row_onto_a_public_repo_and_clearing_is_refused(env):
    await env.add(public=True, private_repo=PRIVATE_REPO)
    env.gh.private["your-org/other-public"] = False
    interaction = await env.edit(repo="your-org/other-public", public=False, private_repo="none")
    assert "public on GitHub" in text_of(interaction)
    row = await env.store.get_report_repo(GUILD, NAME)
    assert row[2] == PUBLIC_REPO
    assert await stored(env.store) == (True, PRIVATE_REPO)


async def test_new_plain_row_is_not_checked_on_github(env):
    interaction = await env.add()
    assert "Added repo" in text_of(interaction)
    assert env.gh.visibility_gets() == []
    assert await stored(env.store) == (False, None)


async def test_plain_row_editing_categories_is_not_checked(env):
    await env.add()
    env.gh.gets.clear()
    interaction = await env.edit(categories="error")
    assert "Updated repo" in text_of(interaction)
    assert env.gh.gets == []


async def _protect_elsewhere(store, repo=PUBLIC_REPO):
    await store.add_report_repo(
        guild_id=OTHER_GUILD, name="Theirs", repo=repo, categories=["error"],
        public=True, private_repo="their-org/their-private",
    )


async def test_add_plain_row_for_a_repo_protected_elsewhere_is_refused(env):
    await _protect_elsewhere(env.store, repo="Your-Org/Your-Bot")
    interaction = await env.add()
    text = text_of(interaction)
    assert "set up for public reports elsewhere" in text
    assert "their-org" not in text and "Theirs" not in text and str(OTHER_GUILD) not in text
    assert await env.store.get_report_repo(GUILD, NAME) is None


async def test_add_row_with_private_repo_for_a_repo_protected_elsewhere_is_allowed(env):
    await _protect_elsewhere(env.store)
    interaction = await env.add(private_repo=PRIVATE_REPO)
    assert "Added repo" in text_of(interaction)
    assert await stored(env.store) == (False, PRIVATE_REPO)


async def test_edit_onto_a_repo_protected_elsewhere_as_plain_is_refused(env):
    await env.add(repo="your-org/elsewhere")
    await _protect_elsewhere(env.store)
    interaction = await env.edit(repo=PUBLIC_REPO)
    assert "set up for public reports elsewhere" in text_of(interaction)
    row = await env.store.get_report_repo(GUILD, NAME)
    assert row[2] == "your-org/elsewhere"


async def test_own_protected_row_does_not_count_as_elsewhere(env):
    # The rollback command on this server's own row: its own protection is
    # not "elsewhere" (that row binds the others of this server anyway).
    await env.add(public=True, private_repo=PRIVATE_REPO)
    env.gh.private[PUBLIC_REPO] = True
    interaction = await env.edit(public=False, private_repo="none")
    assert "Updated repo" in text_of(interaction)


async def test_protected_anywhere_can_leave_out_one_server(env):
    await _protect_elsewhere(env.store)
    assert await env.store.report_repo_protected_anywhere(PUBLIC_REPO)
    assert not await env.store.report_repo_protected_anywhere(PUBLIC_REPO, exclude_guild_id=OTHER_GUILD)
    assert await env.store.report_repo_protected_anywhere(PUBLIC_REPO, exclude_guild_id=GUILD)


# S: a stored public flag that is not a bool is flagged, never called public.


async def _set_raw_public(store, value):
    async with store.get_connection() as db:
        await db.execute(
            "UPDATE report_repos SET public = ? WHERE guild_id = ? AND name = ?",
            (value, str(GUILD), NAME),
        )
        await db.commit()


async def test_edit_warns_when_stored_public_flag_is_invalid(env, caplog):
    await env.add(private_repo=PRIVATE_REPO)
    await _set_raw_public(env.store, "yes")
    with caplog.at_level(logging.WARNING):
        interaction = await env.edit(categories="error")
    text = text_of(interaction)
    assert "Updated repo" in text and "not valid" in text
    assert "full reports go" not in text  # never the public-target note
    assert any("invalid stored public flag" in r.getMessage() for r in caplog.records)


async def test_refusal_ignores_a_stored_private_repo_that_is_not_text(env):
    refusal = await env.bot._report_target_refusal(
        name=NAME, repo=PUBLIC_REPO, public=False, stored_private=12345,
        private_repo=PRIVATE_REPO,
    )
    assert refusal is None


# U: list_repos says, per project, how reports are filed.


async def test_list_repos_shows_each_projects_visibility(env):
    await env.add(name="Pub", public=True, private_repo=PRIVATE_REPO)
    await env.add(name="PrivOnly", repo="your-org/priv-only", private_repo=PRIVATE_REPO)
    await env.add(name="Plain", repo="your-org/plain")
    await env.add(name="Broken", repo="your-org/broken")
    await _set_raw_public_named(env.store, "Broken", "yes")
    interaction = make_interaction()
    await env.bot_admin["list_repos"].callback(interaction)
    text = text_of(interaction)
    interaction.response.defer.assert_awaited_once()
    assert interaction.response.defer.await_args.kwargs.get("ephemeral") is True
    assert interaction.followup.send.await_args.kwargs.get("ephemeral") is True
    blocks = {line.split("**")[1]: line for line in text.split("• ")[1:]}
    assert "public:" in blocks["Pub"] and PRIVATE_REPO in blocks["Pub"]
    assert "private-only" in blocks["PrivOnly"] and PRIVATE_REPO in blocks["PrivOnly"]
    assert "plain" in blocks["Plain"]
    assert "blocked" in blocks["Broken"]


async def _set_raw_public_named(store, name, value):
    async with store.get_connection() as db:
        await db.execute(
            "UPDATE report_repos SET public = ? WHERE guild_id = ? AND name = ?",
            (value, str(GUILD), name),
        )
        await db.commit()


# V(4): the admin commands always defer before taking the report target lock.


async def test_admin_target_commands_always_defer(env):
    interaction = await env.add()
    interaction.response.defer.assert_awaited()
    interaction = await env.edit(categories="error")
    interaction.response.defer.assert_awaited()
    interaction = make_interaction()
    await env.bot_admin["remove_repo"].callback(interaction, name=NAME)
    interaction.response.defer.assert_awaited()
    assert "Removed repo" in text_of(interaction)


# --- CodeRabbit round 1: internal repositories are not private ------------------


async def test_internal_private_repo_is_refused(env):
    env.gh.private[PRIVATE_REPO] = "internal"
    interaction = await env.add(public=True, private_repo=PRIVATE_REPO)
    text = text_of(interaction)
    assert "internal" in text and "enterprise" in text
    assert await env.store.get_report_repo(GUILD, NAME) is None


async def test_internal_public_repo_is_refused(env):
    env.gh.private[PUBLIC_REPO] = "internal"
    interaction = await env.add(public=True, private_repo=PRIVATE_REPO)
    text = text_of(interaction)
    assert "internal" in text and "not public" in text
    assert await env.store.get_report_repo(GUILD, NAME) is None


async def test_clearing_private_repo_onto_an_internal_repo_is_refused(env):
    await env.add(private_repo=PRIVATE_REPO)
    env.gh.private[PUBLIC_REPO] = "internal"
    interaction = await env.edit(private_repo="none")
    text = text_of(interaction)
    assert "internal" in text and "enterprise" in text
    assert await stored(env.store) == (False, PRIVATE_REPO)


async def test_config_private_repo_that_is_internal_is_an_error(env, caplog):
    bot = _bot_with_config(model=SimpleNamespace(is_configured=True))
    env.gh.private[PRIVATE_REPO] = "internal"
    with caplog.at_level(logging.INFO, logger="discord"):
        await bot._verify_config_private_repo()
    problems = [r for r in caplog.records if r.name == "discord" and r.levelno >= logging.WARNING]
    assert [r.levelno for r in problems] == [logging.ERROR]
    assert PRIVATE_REPO in problems[0].getMessage() and "internal" in problems[0].getMessage()


# --- CodeRabbit round 1: list_repos shows the effective policy, in pages -------


async def _list_text(env) -> list[str]:
    interaction = make_interaction()
    await env.bot_admin["list_repos"].callback(interaction)
    return interaction.sent


def _blocks(pages) -> dict:
    text = "\n".join(pages)
    return {line.split("**")[1]: line for line in text.split("• ")[1:]}


async def test_list_repos_shows_a_plain_alias_bound_by_another_project(env):
    await env.add(name="Pub", public=True, private_repo=PRIVATE_REPO)
    await env.store.add_report_repo(guild_id=GUILD, name="Alias", repo=PUBLIC_REPO, categories=["error"])
    blocks = _blocks(await _list_text(env))
    assert "public:" in blocks["Alias"] and PRIVATE_REPO in blocks["Alias"]
    assert "from project **Pub**" in blocks["Alias"]
    assert "set here: plain" in blocks["Alias"]


async def test_list_repos_shows_a_repo_protected_in_another_server(env):
    await env.store.add_report_repo(
        guild_id=OTHER_GUILD, name="Theirs", repo="your-org/shared", categories=["error"],
        private_repo="their-org/their-private",
    )
    await env.store.add_report_repo(guild_id=GUILD, name="Mine", repo="your-org/shared", categories=["error"])
    pages = await _list_text(env)
    blocks = _blocks(pages)
    assert "protected in another server" in blocks["Mine"]
    text = "\n".join(pages)
    assert "Theirs" not in text and "their-private" not in text and str(OTHER_GUILD) not in text


async def test_list_repos_shows_a_disabled_public_project_files_nothing(env):
    await env.add(name="Pub", public=True, private_repo=PRIVATE_REPO)
    await env.store.update_report_repo(GUILD, "Pub", enabled=False)
    blocks = _blocks(await _list_text(env))
    assert "public (disabled: nothing is filed)" in blocks["Pub"]


async def test_list_repos_splits_long_lists_at_project_boundaries(env):
    for i in range(40):
        await env.store.add_report_repo(
            guild_id=GUILD, name=f"Project{i:02d}", repo=f"your-org/repository-number-{i:02d}",
            categories=["error", "suggestion", "other"],
        )
    interaction = make_interaction()
    await env.bot_admin["list_repos"].callback(interaction)
    pages = interaction.sent
    assert len(pages) >= 2
    assert all(len(page) <= 2000 for page in pages)
    for call in interaction.followup.send.await_args_list:
        assert call.kwargs.get("ephemeral") is True
    interaction.response.send_message.assert_not_awaited()
    # Every project appears once, whole, on one page.
    for i in range(40):
        name = f"**Project{i:02d}**"
        assert sum(page.count(name) for page in pages) == 1
        (page,) = [p for p in pages if name in p]
        assert f"your-org/repository-number-{i:02d}" in page


# --- CodeRabbit round 1 (A1): removing or moving the last protection -----------


async def _remove(env, name=NAME):
    interaction = make_interaction()
    await env.bot_admin["remove_repo"].callback(interaction, name=name)
    return interaction


async def _protected_row(env, name=NAME, repo=PUBLIC_REPO):
    await env.store.add_report_repo(
        guild_id=GUILD, name=name, repo=repo, categories=["error"], public=True,
        private_repo=PRIVATE_REPO,
    )


async def test_remove_with_a_same_server_alias_on_a_public_repo_is_refused(env):
    await _protected_row(env)
    await env.store.add_report_repo(guild_id=GUILD, name="Alias", repo=PUBLIC_REPO, categories=["error"])
    interaction = await _remove(env)
    reply = text_of(interaction)
    assert "Not saved" in reply and "**Alias**" in reply
    assert await env.store.get_report_repo(GUILD, NAME) is not None


async def test_remove_with_the_fallback_on_the_same_repo_is_refused(env):
    await _protected_row(env)
    env.bot.cfg = SimpleNamespace(github_issues=SimpleNamespace(
        enabled=True, repo=PUBLIC_REPO, public=False, private_repo="", create_for_categories=["error"],
    ))
    interaction = await _remove(env)
    reply = text_of(interaction)
    assert "Not saved" in reply and "the default report target" in reply
    assert await env.store.get_report_repo(GUILD, NAME) is not None


async def test_remove_with_no_other_route_asks_github_nothing(env):
    await _protected_row(env)
    interaction = await _remove(env)
    assert "Removed repo" in text_of(interaction)
    assert env.gh.visibility_gets() == []
    assert await env.store.get_report_repo(GUILD, NAME) is None


async def test_remove_with_another_route_on_a_private_repo_is_allowed(env):
    repo = "your-org/closed"
    env.gh.private[repo] = True
    await _protected_row(env, repo=repo)
    await env.store.add_report_repo(guild_id=GUILD, name="Alias", repo=repo, categories=["error"])
    interaction = await _remove(env)
    assert "Removed repo" in text_of(interaction)
    assert env.gh.visibility_gets() == [f"https://api.github.com/repos/{repo}"]


async def test_remove_with_another_servers_plain_row_is_refused_without_naming_it(env, caplog):
    await _protected_row(env)
    await env.store.add_report_repo(
        guild_id=OTHER_GUILD, name="TheirSecretProject", repo=PUBLIC_REPO, categories=["error"],
    )
    with caplog.at_level(logging.DEBUG):
        interaction = await _remove(env)
    reply = text_of(interaction)
    assert "Not saved" in reply and "another route" in reply
    for text in [reply] + [r.getMessage() for r in caplog.records]:
        assert "TheirSecretProject" not in text and str(OTHER_GUILD) not in text
    assert await env.store.get_report_repo(GUILD, NAME) is not None


async def test_remove_of_a_plain_row_is_not_checked(env):
    await env.store.add_report_repo(guild_id=GUILD, name=NAME, repo=PUBLIC_REPO, categories=["error"])
    await env.store.add_report_repo(guild_id=GUILD, name="Alias", repo=PUBLIC_REPO, categories=["error"])
    interaction = await _remove(env)
    assert "Removed repo" in text_of(interaction)
    assert env.gh.visibility_gets() == []


async def test_moving_a_protected_row_away_from_a_public_repo_with_an_alias_is_refused(env):
    await _protected_row(env)
    await env.store.add_report_repo(guild_id=GUILD, name="Alias", repo=PUBLIC_REPO, categories=["error"])
    env.gh.private["your-org/elsewhere"] = False
    interaction = await env.edit(repo="your-org/elsewhere")
    reply = text_of(interaction)
    assert "Not saved" in reply and "**Alias**" in reply
    assert (await env.store.get_report_repo(GUILD, NAME))[2] == PUBLIC_REPO


async def test_moving_a_protected_row_with_no_other_route_is_unchanged(env):
    await _protected_row(env)
    env.gh.private["your-org/elsewhere"] = False
    interaction = await env.edit(repo="your-org/elsewhere")
    assert "Updated repo" in text_of(interaction)
    assert (await env.store.get_report_repo(GUILD, NAME))[2] == "your-org/elsewhere"


# --- CodeRabbit round 1 follow-up: only routes left unprotected count ----------


async def test_remove_with_a_fallback_that_has_its_own_private_repo_asks_nothing(env):
    # (a) The canonical setup: github_issues names the public repository and
    # has its own private repository, so nothing is exposed.
    await _protected_row(env)
    env.bot.cfg = SimpleNamespace(github_issues=SimpleNamespace(
        enabled=True, repo=PUBLIC_REPO, public=True, private_repo="your-org/fallback-private",
        create_for_categories=["error"],
    ))
    interaction = await _remove(env)
    assert "Removed repo" in text_of(interaction)
    assert env.gh.visibility_gets() == []


async def test_remove_with_another_servers_public_project_asks_nothing(env):
    # (b) Another server still protects the repository.
    await _protected_row(env)
    await env.store.add_report_repo(
        guild_id=OTHER_GUILD, name="Theirs", repo=PUBLIC_REPO, categories=["error"],
        public=True, private_repo="their-org/their-private",
    )
    interaction = await _remove(env)
    assert "Removed repo" in text_of(interaction)
    assert env.gh.visibility_gets() == []


async def test_remove_with_a_sibling_that_has_its_own_private_repo_asks_nothing(env):
    # (c) A sibling project here on the same repository keeps it protected.
    await _protected_row(env)
    await env.store.add_report_repo(
        guild_id=GUILD, name="Sibling", repo=PUBLIC_REPO, categories=["error"],
        private_repo="your-org/sibling-private",
    )
    await env.store.add_report_repo(guild_id=GUILD, name="Alias", repo=PUBLIC_REPO, categories=["error"])
    interaction = await _remove(env)
    assert "Removed repo" in text_of(interaction)
    assert env.gh.visibility_gets() == []


async def test_moving_away_with_a_protected_sibling_asks_nothing_about_the_old_repo(env):
    await _protected_row(env)
    await env.store.add_report_repo(
        guild_id=GUILD, name="Sibling", repo=PUBLIC_REPO, categories=["error"],
        private_repo="your-org/sibling-private",
    )
    env.gh.private["your-org/elsewhere"] = False
    interaction = await env.edit(repo="your-org/elsewhere")
    assert "Updated repo" in text_of(interaction)
    assert f"https://api.github.com/repos/{PUBLIC_REPO}" not in env.gh.visibility_gets()


async def test_remove_with_a_blocked_sibling_asks_nothing(env):
    # A blocked route files nothing, and it keeps the repository protected.
    await _protected_row(env)
    await env.store.add_report_repo(
        guild_id=GUILD, name="Broken", repo=PUBLIC_REPO, categories=["error"],
        private_repo="not a repo",
    )
    # CodeRabbit round 2: a plain alias that the blocked sibling still binds.
    await env.store.add_report_repo(guild_id=GUILD, name="Alias", repo=PUBLIC_REPO, categories=["error"])
    interaction = await _remove(env)
    assert "Removed repo" in text_of(interaction)
    assert env.gh.visibility_gets() == []


async def test_refusal_names_only_the_routes_left_exposed(env):
    await _protected_row(env)
    await env.store.add_report_repo(guild_id=GUILD, name="Alias", repo=PUBLIC_REPO, categories=["error"])
    env.bot.cfg = SimpleNamespace(github_issues=SimpleNamespace(
        enabled=False, repo=PUBLIC_REPO, public=False, private_repo="", create_for_categories=["error"],
    ))
    reply = text_of(await _remove(env))
    assert "**Alias**" in reply and "default report target" not in reply


async def test_remove_with_a_disabled_plain_alias_is_still_refused(env):
    # A disabled plain project still files /report project reports, as before.
    await _protected_row(env)
    await env.store.add_report_repo(guild_id=GUILD, name="Alias", repo=PUBLIC_REPO, categories=["error"])
    await env.store.update_report_repo(GUILD, "Alias", enabled=False)
    reply = text_of(await _remove(env))
    assert "Not saved" in reply and "**Alias**" in reply


# --- CodeRabbit round 2 (R2): add_repo over an existing project ------------------


async def test_re_adding_a_protected_project_on_another_repo_checks_the_old_one(env):
    await _protected_row(env)
    await env.store.add_report_repo(guild_id=GUILD, name="Alias", repo=PUBLIC_REPO, categories=["error"])
    env.gh.private["your-org/elsewhere"] = False
    interaction = await env.add(repo="your-org/elsewhere")
    reply = text_of(interaction)
    assert "Not saved" in reply and "**Alias**" in reply
    assert (await env.store.get_report_repo(GUILD, NAME))[2] == PUBLIC_REPO


async def test_re_adding_a_protected_project_with_no_other_route_is_saved(env):
    await _protected_row(env)
    env.gh.private["your-org/elsewhere"] = False
    interaction = await env.add(repo="your-org/elsewhere")
    assert "Added repo" in text_of(interaction)
    assert (await env.store.get_report_repo(GUILD, NAME))[2] == "your-org/elsewhere"
    assert f"https://api.github.com/repos/{PUBLIC_REPO}" not in env.gh.visibility_gets()


async def test_re_add_refused_when_the_repo_changed_while_checking(env):
    await _protected_row(env)
    env.gh.private["your-org/elsewhere"] = False
    lock = env.bot._report_target_guard()
    real_acquire = lock.acquire

    async def acquire():
        await env.store.update_report_repo(GUILD, NAME, repo="your-org/third")
        return await real_acquire()

    env.monkeypatch.setattr(lock, "acquire", acquire)
    interaction = await env.add(repo="your-org/elsewhere")
    assert "changed by someone else" in text_of(interaction)
    assert (await env.store.get_report_repo(GUILD, NAME))[2] == "your-org/third"


# --- issue 16: one repository, two roles in the same server ---------------------

OTHER_NAME = "Other"
THIRD_REPO = "your-org/other-private"


async def test_add_repo_refuses_a_private_repo_that_is_another_projects_public_repo(env):
    await env.add(public=True, private_repo=PRIVATE_REPO)
    env.gh.private[THIRD_REPO] = True
    # GitHub would not stop this: asked about PUBLIC_REPO as a private
    # repository it says "public", but the clash is named first and by project.
    interaction = await env.add(name=OTHER_NAME, repo=THIRD_REPO, private_repo=PUBLIC_REPO.upper())
    text = text_of(interaction)
    assert "Not saved" in text and f"**{NAME}**" in text and "public repository" in text
    assert await env.store.get_report_repo(GUILD, OTHER_NAME) is None


async def test_add_repo_refuses_public_on_another_projects_private_repo(env):
    await env.add(private_repo=PRIVATE_REPO)
    env.gh.private[PRIVATE_REPO] = False  # public on GitHub by now
    env.gh.private[THIRD_REPO] = True
    interaction = await env.add(
        name=OTHER_NAME, repo=PRIVATE_REPO, public=True, private_repo=THIRD_REPO,
    )
    text = text_of(interaction)
    assert "Not saved" in text and f"**{NAME}**" in text and "private repository of project" in text
    assert await env.store.get_report_repo(GUILD, OTHER_NAME) is None


async def test_edit_repo_refuses_both_directions(env):
    await env.add(public=True, private_repo=PRIVATE_REPO)
    env.gh.private[THIRD_REPO] = True
    await env.add(name=OTHER_NAME, repo=THIRD_REPO)

    interaction = await env.edit(name=OTHER_NAME, private_repo=PUBLIC_REPO)
    assert "public repository of project" in text_of(interaction)
    assert await stored(env.store, OTHER_NAME) == (False, None)

    # The reverse: the first project's private repository made public elsewhere.
    env.gh.private[PRIVATE_REPO] = False
    interaction = await env.edit(
        name=OTHER_NAME, repo=PRIVATE_REPO, public=True, private_repo=THIRD_REPO,
    )
    assert "private repository of project" in text_of(interaction)
    assert (await env.store.get_report_repo(GUILD, OTHER_NAME))[2] == THIRD_REPO


async def test_two_projects_may_share_a_private_repo_and_other_servers_do_not_count(env):
    await env.add(public=True, private_repo=PRIVATE_REPO)
    env.gh.private[THIRD_REPO] = False
    interaction = await env.add(name=OTHER_NAME, repo=THIRD_REPO, public=True, private_repo=PRIVATE_REPO)
    assert "Added repo" in text_of(interaction)

    # Another server's project is never read for this check.
    assert await env.bot._report_role_conflict(
        guild_id=OTHER_GUILD, name="X", repo="a/b", public=False, private=PUBLIC_REPO,
    ) is None


async def test_edit_repo_other_fields_are_not_refused_by_an_existing_clash(env):
    # A clash stored by an earlier build does not block unrelated edits.
    await env.add(public=True, private_repo=PRIVATE_REPO)
    env.gh.private[THIRD_REPO] = True
    await env.add(name=OTHER_NAME, repo=THIRD_REPO)
    async with env.store.get_connection() as db:
        await db.execute(
            "UPDATE report_repos SET private_repo = ? WHERE guild_id = ? AND name = ?",
            (PUBLIC_REPO, str(GUILD), OTHER_NAME),
        )
        await db.commit()
    interaction = await env.edit(name=OTHER_NAME, categories="error")
    assert "Updated repo" in text_of(interaction)


async def test_a_project_whose_name_differs_only_by_case_is_another_project(env):
    await env.add(public=True, private_repo=PRIVATE_REPO)
    env.gh.private[THIRD_REPO] = True
    interaction = await env.add(name=NAME.lower(), repo=THIRD_REPO, private_repo=PUBLIC_REPO)
    assert "public repository of project" in text_of(interaction)
    assert await env.store.get_report_repo(GUILD, NAME.lower()) is None


# --- ops #193: values that are not owner/name are never repeated --------------

SECRET_REPO = "ghp_SECRETvalue@github.com/x"


async def test_add_repo_refuses_a_repo_that_is_not_owner_name_without_repeating_it(env):
    interaction = await env.add(repo=SECRET_REPO)
    text = text_of(interaction)
    assert "owner/repo format" in text and "ghp_SECRET" not in text
    assert await env.store.get_report_repo(GUILD, NAME) is None


async def test_edit_repo_refuses_a_repo_that_is_not_owner_name_without_repeating_it(env):
    await env.add()
    interaction = await env.edit(repo=SECRET_REPO)
    text = text_of(interaction)
    assert "owner/repo format" in text and "ghp_SECRET" not in text
    assert (await env.store.get_report_repo(GUILD, NAME))[2] == PUBLIC_REPO


async def test_an_invalid_private_repo_is_refused_without_repeating_it(env):
    interaction = await env.add(public=True, private_repo="ghp_SECRETvalue@github.com")
    text = text_of(interaction)
    assert "not in owner/name format" in text and "ghp_SECRET" not in text
    assert await env.store.get_report_repo(GUILD, NAME) is None


async def test_add_repo_reply_names_the_trimmed_repo(env):
    interaction = await env.add(repo=f"  {PUBLIC_REPO}  ")
    assert f"(`{PUBLIC_REPO}`)" in text_of(interaction)


async def test_add_and_edit_refuse_a_git_suffix_and_dot_segments(env):
    for bad in ("your-org/your-bot.git", "../x", "your-org/.."):
        interaction = await env.add(repo=bad)
        assert "owner/repo format" in text_of(interaction), bad
        assert await env.store.get_report_repo(GUILD, NAME) is None
    await env.add()
    for bad in ("your-org/your-bot.GIT", "./x"):
        interaction = await env.edit(repo=bad)
        assert "owner/repo format" in text_of(interaction), bad
        assert (await env.store.get_report_repo(GUILD, NAME))[2] == PUBLIC_REPO


async def test_a_private_repo_with_a_git_suffix_or_dot_segment_is_refused(env):
    for bad in ("your-org/your-bot-private.git", "your-org/.."):
        interaction = await env.add(public=True, private_repo=bad)
        assert "not in owner/name format" in text_of(interaction), bad
        assert await env.store.get_report_repo(GUILD, NAME) is None


async def test_an_old_stored_private_repo_is_named_as_stored_not_given(env):
    # Ops #194: a value saved before the owner/name check blocks an unrelated
    # edit; the refusal says it is the stored value and how to replace it.
    await env.add(public=True, private_repo=PRIVATE_REPO)
    await env.store.update_report_repo(GUILD, NAME, private_repo="https://ghp_SECRETold@github.com/o/r")
    # An edit that does not touch the target still succeeds, and its reply
    # does not repeat the stored value.
    interaction = await env.edit(enabled=False)
    text = text_of(interaction)
    assert "Updated repo" in text and "ghp_SECRET" not in text, text
    assert "private_repo:owner/name" in text, text
    # An edit of the target is refused, naming the stored value as stored.
    interaction = await env.edit(repo="your-org/your-bot-two")
    text = text_of(interaction)
    assert "Not saved" in text, text
    assert "stored private repository" in text and "private_repo:owner/name" in text, text
    assert "ghp_SECRET" not in text and "given" not in text, text
    assert (await env.store.get_report_repo(GUILD, NAME))[2] == PUBLIC_REPO
