"""The real /llm cost and /llm cost_export callbacks (issue 10).

The `llm` group is harvested by running BBSBot.setup_hook on a bare bot with a
recording command tree (as in tests/test_report_admin_visibility.py). Storage is
a real Storage, so the server scoping is the query's own.
"""
from __future__ import annotations

import asyncio
import csv
import io
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from discord import app_commands

from app.storage import Storage

GUILD = 4242
OTHER_GUILD = 5151
BOT_ADMIN = 7
SERVER_ADMIN = 8
VIEWER = 9
ROLE_VIEWER = 10
MEMBER = 1001
VIEWER_ROLE = 777

_HARVEST: dict = {}


async def _commands():
    if _HARVEST:
        return _HARVEST["bot"], _HARVEST["llm"]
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
    group = next(c for c in tree.added if getattr(c, "name", None) == "llm")
    privacy = next(c for c in tree.added if getattr(c, "name", None) == "privacy")
    _HARVEST.update(bot=bot, llm={c.name: c for c in group.commands},
                    privacy={c.name: c for c in privacy.commands})
    return bot, _HARVEST["llm"]


@pytest.fixture
async def env(tmp_path):
    bot, commands = await _commands()
    storage = Storage(str(tmp_path / "cost.sqlite3"))
    await storage.init()
    bot.storage = storage
    bot.cfg.llm.cost_audit_enabled = True
    bot.cfg.llm.cost_audit_viewer_user_ids = []
    bot.cfg.llm.cost_audit_viewer_user_ids_by_server = {GUILD: [VIEWER]}
    bot.cfg.llm.cost_audit_viewer_role_ids = [VIEWER_ROLE]
    bot.get_effective_permissions = lambda user_id, interaction=None, **_kw: (user_id == BOT_ADMIN, False)
    bot.emulation_state = {}  # the harvested bot is shared between tests
    for scope, user, model, cost in (
        (GUILD, MEMBER, "gpt-test", 0.25),
        (GUILD, SERVER_ADMIN, "gpt-test", 0.5),
        (GUILD, MEMBER, "mystery-model", None),
        (OTHER_GUILD, MEMBER, "other-model", 4.0),
    ):
        await storage.record_llm_usage(
            scope_id=scope, channel_id=55, user_id=user, feature="chat", provider="test",
            model=model, prompt_tokens=100, completion_tokens=50, total_tokens=150,
            cost_usd=cost, price_source="litellm" if cost is not None else None,
        )
    yield SimpleNamespace(bot=bot, cost=commands["cost"], export=commands["cost_export"], storage=storage)
    await storage.close_all_connections()


def _interaction(user_id, *, guild=GUILD, discord_admin=False, roles=()):
    response = SimpleNamespace(send_message=AsyncMock(), defer=AsyncMock(), is_done=lambda: False)
    user = SimpleNamespace(
        id=user_id,
        guild_permissions=SimpleNamespace(administrator=discord_admin),
        roles=[SimpleNamespace(id=r) for r in roles],
    )
    return SimpleNamespace(
        user=user, guild=SimpleNamespace(id=guild) if guild else None, guild_id=guild,
        channel_id=55, response=response, followup=SimpleNamespace(send=AsyncMock()),
    )


def _sent(interaction):
    call = interaction.response.send_message.await_args
    return call.args, call.kwargs


def _followed(interaction):
    """What the export sent after deferring."""
    interaction.response.defer.assert_awaited_once()
    call = interaction.followup.send.await_args
    return call.args, call.kwargs


async def _audit_rows(storage):
    async with storage.get_connection() as db:
        cur = await db.execute("SELECT user_id, scope_id, command, options_json FROM bot_interactions")
        return await cur.fetchall()


async def test_member_without_rights_is_refused_and_nothing_is_read(env):
    inter = _interaction(MEMBER)
    await env.cost.callback(inter)
    args, kwargs = _sent(inter)
    assert "Requires administrator" in args[0]
    assert kwargs["ephemeral"] is True
    assert await _audit_rows(env.storage) == []

    inter = _interaction(MEMBER)
    await env.export.callback(inter)
    args, kwargs = _sent(inter)
    assert "Requires administrator" in args[0]
    assert "file" not in kwargs


@pytest.mark.parametrize("user_id,kwargs", [
    (BOT_ADMIN, {}),
    (SERVER_ADMIN, {"discord_admin": True}),
    (VIEWER, {}),
    (ROLE_VIEWER, {"roles": (VIEWER_ROLE,)}),
])
async def test_admins_and_viewers_see_this_server_only(env, user_id, kwargs):
    inter = _interaction(user_id, **kwargs)
    await env.cost.callback(inter)
    _, sent = _followed(inter)
    assert sent["ephemeral"] is True
    emb = sent["embed"]
    assert "other-model" not in emb.description
    assert "gpt-test" in emb.description
    fields = {f.name: f.value for f in emb.fields}
    assert fields["Calls"] == "3"
    assert fields["Estimated cost"] == "$0.75"
    assert "this server" in emb.footer.text
    assert "1 calls used a model with no known price" in emb.footer.text


@pytest.mark.parametrize("state", [
    {"mode": "user", "guild_id": GUILD},
    {"mode": "moderator", "guild_id": GUILD},
    {"mode": "specific_user", "target_user_id": MEMBER, "guild_id": GUILD},
])
async def test_an_admin_under_emulate_is_refused_like_the_emulated_member(env, state):
    """/emulate changes who the cost commands see (council review of 9b5803d)."""
    member = SimpleNamespace(id=MEMBER, guild_permissions=SimpleNamespace(administrator=False), roles=[])
    env.bot.emulation_state = {SERVER_ADMIN: state}
    inter = _interaction(SERVER_ADMIN, discord_admin=True, roles=(VIEWER_ROLE,))
    inter.guild.get_member = lambda uid: member if uid == MEMBER else None
    await env.cost.callback(inter)
    args, _ = _sent(inter)
    assert "Requires administrator" in args[0]


async def test_emulating_a_cost_viewer_is_allowed(env):
    viewer = SimpleNamespace(id=VIEWER, guild_permissions=SimpleNamespace(administrator=False), roles=[])
    env.bot.emulation_state = {SERVER_ADMIN: {"mode": "specific_user", "target_user_id": VIEWER, "guild_id": GUILD}}
    inter = _interaction(SERVER_ADMIN, discord_admin=True)
    inter.guild.get_member = lambda uid: viewer if uid == VIEWER else None
    await env.cost.callback(inter)
    _, sent = _followed(inter)
    assert "gpt-test" in sent["embed"].description


async def test_emulating_a_cost_viewer_does_not_widen_access(env):
    """Emulation only narrows (ops 199): a member who may not read costs
    gains nothing by emulating one who may."""
    viewer = SimpleNamespace(id=VIEWER, guild_permissions=SimpleNamespace(administrator=False), roles=[])
    env.bot.emulation_state = {MEMBER: {"mode": "specific_user", "target_user_id": VIEWER, "guild_id": GUILD}}
    inter = _interaction(MEMBER)
    inter.guild.get_member = lambda uid: viewer if uid == VIEWER else None
    await env.cost.callback(inter)
    args, _ = _sent(inter)
    assert "Requires administrator" in args[0]


async def test_dm_needs_bot_admin_and_then_covers_all_servers(env):
    inter = _interaction(VIEWER, guild=None)
    await env.cost.callback(inter)
    args, _ = _sent(inter)
    assert "bot admin" in args[0]

    inter = _interaction(BOT_ADMIN, guild=None)
    await env.cost.callback(inter)
    _, sent = _followed(inter)
    assert "other-model" in sent["embed"].description
    assert "all servers" in sent["embed"].footer.text
    rows = await _audit_rows(env.storage)
    assert len(rows) == 1
    assert json.loads(rows[0][3])["cross_scope"] is True


async def test_turned_off_refuses_everyone(env):
    env.bot.cfg.llm.cost_audit_enabled = False
    inter = _interaction(BOT_ADMIN)
    await env.cost.callback(inter)
    args, _ = _sent(inter)
    assert "turned off" in args[0]


async def test_read_is_audit_logged_with_its_filters(env):
    inter = _interaction(SERVER_ADMIN, discord_admin=True)
    await env.cost.callback(inter, group_by="user", user=SimpleNamespace(id=MEMBER))
    _, sent = _followed(inter)
    assert f"<@{MEMBER}>" in sent["embed"].description
    assert f"<@{SERVER_ADMIN}>" not in sent["embed"].description
    rows = await _audit_rows(env.storage)
    assert [(str(r[0]), str(r[1]), r[2]) for r in rows] == [(str(SERVER_ADMIN), str(GUILD), "llm cost")]
    options = json.loads(rows[0][3])
    assert options["group_by"] == "user" and options["user"] == MEMBER and options["cross_scope"] is False


async def test_export_detail_holds_this_servers_calls_and_no_other(env):
    inter = _interaction(VIEWER)
    await env.export.callback(inter, detail=True)
    _, sent = _followed(inter)
    assert sent["ephemeral"] is True
    assert sent["file"].filename == "llm_cost_calls.csv"
    rows = list(csv.DictReader(io.StringIO(sent["file"].fp.read().decode("utf-8-sig"))))
    assert len(rows) == 3
    assert {r["server_id"] for r in rows} == {str(GUILD)}
    assert {r["model"] for r in rows} == {"gpt-test", "mystery-model"}
    audit = await _audit_rows(env.storage)
    assert audit[0][2] == "llm cost_export" and json.loads(audit[0][3])["rows"] == 3


async def test_export_totals_group_and_empty_period(env):
    inter = _interaction(BOT_ADMIN)
    await env.export.callback(inter, group_by="user")
    _, sent = _followed(inter)
    assert sent["file"].filename == "llm_cost_by_user.csv"
    rows = list(csv.DictReader(io.StringIO(sent["file"].fp.read().decode("utf-8-sig"))))
    assert {r["user"]: r["calls"] for r in rows} == {str(MEMBER): "2", str(SERVER_ADMIN): "1"}

    inter = _interaction(BOT_ADMIN)
    await env.export.callback(inter, start="2001-01-01", end="2001-01-31")
    args, sent = _followed(inter)
    assert "No model usage recorded" in args[0]
    assert "file" not in sent


async def test_a_server_listed_viewer_reads_only_that_server(env):
    # VIEWER is listed for GUILD only; in OTHER_GUILD they are an ordinary member.
    inter = _interaction(VIEWER, guild=OTHER_GUILD)
    await env.cost.callback(inter)
    args, _ = _sent(inter)
    assert "Requires administrator" in args[0]


async def test_a_date_it_cannot_read_is_refused_not_dropped(env):
    inter = _interaction(BOT_ADMIN)
    await env.cost.callback(inter, start="2026-13-01", end="2026-12-31")
    args, _ = _followed(inter)
    assert "2026-12-01" in args[0]
    assert await _audit_rows(env.storage) == []


@pytest.mark.parametrize("which", ["cost", "export"])
async def test_an_end_date_past_the_calendar_is_refused(env, which):
    inter = _interaction(BOT_ADMIN)
    await getattr(env, which).callback(inter, end="9999-12-31")
    args, _ = _followed(inter)
    assert "too far in the future" in args[0]
    assert await _audit_rows(env.storage) == []


async def test_slash_commands_are_attributed_to_who_ran_them():
    from app import cost_audit
    from app.discord_client import BBSBot

    bot = object.__new__(BBSBot)
    bot.cfg = SimpleNamespace(llm=SimpleNamespace(cost_audit_enabled=True))
    bot.llm_client = object()
    bot.storage = object()
    seen = {}

    async def original_check(interaction):
        seen["scope"] = cost_audit.current_scope()
        return True

    tree = SimpleNamespace(interaction_check=original_check)
    bot._BotBase__tree = tree
    saved = cost_audit.install
    cost_audit.install = lambda storage: True
    try:
        bot._install_cost_audit()
    finally:
        cost_audit.install = saved
    interaction = SimpleNamespace(guild_id=GUILD, channel_id=55, user=SimpleNamespace(id=MEMBER))

    async def run_command():
        assert await tree.interaction_check(interaction) is True
        return cost_audit.current_scope()  # what the command's model calls see

    scope = await asyncio.create_task(run_command())
    assert scope == cost_audit.UsageScope(GUILD, 55, MEMBER, "command") == seen["scope"]



# --- /privacy wiring for the usage record (council review of 9b5803d) ---

def _privacy(name):
    return _HARVEST["privacy"][name]


async def test_privacy_export_includes_the_members_usage_only(env):
    inter = _interaction(MEMBER)
    await _privacy("export").callback(inter)
    call = inter.followup.send.await_args
    assert "Model usage tied to you" in call.args[0]
    data = json.loads(call.kwargs["file"].fp.read().decode("utf-8"))
    usage = data["data"]["model_usage"]
    assert sorted(u["model"] for u in usage) == ["gpt-test", "mystery-model", "other-model"]
    assert set(usage[0]) == {"timestamp", "server_id", "feature", "model", "tokens", "estimated_cost_usd"}


async def test_privacy_export_still_sends_the_rest_when_usage_cannot_be_read(env):
    async with env.storage.get_connection() as db:
        await db.execute("ALTER TABLE llm_usage RENAME TO llm_usage_gone")
        await db.commit()
    try:
        inter = _interaction(MEMBER)
        await _privacy("export").callback(inter)
        call = inter.followup.send.await_args
        data = json.loads(call.kwargs["file"].fp.read().decode("utf-8"))
        assert data["data"]["model_usage"].startswith("unavailable")
        assert "messages" in data["data"]
    finally:
        async with env.storage.get_connection() as db:
            await db.execute("ALTER TABLE llm_usage_gone RENAME TO llm_usage")
            await db.commit()


async def test_privacy_delete_detaches_old_rows_and_later_use_is_attributed(env):
    import app.cost_audit as CA

    inter = _interaction(MEMBER)
    await _privacy("delete").callback(inter)
    assert "no longer name you" in inter.followup.send.await_args.args[0]
    rows = await env.storage.llm_usage_rows(scope_id=GUILD)
    assert str(MEMBER) not in {r[3] for r in rows}

    recorder = CA.make_recorder(env.storage)
    usage = {"usage": {"prompt_tokens": 5, "completion_tokens": 2, "total_tokens": 7}}
    with CA.usage_scope(scope_id=GUILD, channel_id=56, user_id=MEMBER, feature="chat"):
        await recorder.async_log_success_event({"model": "after"}, usage, None, None)
    rows = await env.storage.llm_usage_rows(scope_id=GUILD)
    assert [(r[2], r[3]) for r in rows if r[3] == str(MEMBER)] == [("56", str(MEMBER))]


@pytest.mark.parametrize("enabled", [True, False])
async def test_privacy_info_states_the_usage_record_and_its_retention(env, enabled):
    env.bot.cfg.llm.cost_audit_enabled = enabled
    env.bot.cfg.llm.cost_audit_retention_days = 90
    env.bot._dpo_email = lambda: None
    inter = _interaction(MEMBER)
    await _privacy("info").callback(inter)
    fields = {f.name: f.value for f in inter.response.send_message.await_args.kwargs["embed"].fields}
    record = fields.get("🤖 Model Usage Record")
    assert "**90 days**" in record and "/privacy delete" in record
    assert "direct messages" in record and "download" in record
    assert ("Not collected now" in record) is (not enabled)


async def test_daily_cleanup_purges_usage_with_the_configured_retention(env):
    from app.discord_client import BBSBot

    bot = env.bot
    bot.cfg.llm.cost_audit_retention_days = 45
    seen = []

    async def purge(days):
        seen.append(days)
        return 0

    storage = SimpleNamespace(
        run_full_data_retention_cleanup=AsyncMock(return_value={
            "messages_deleted": 0, "interactions_deleted": 0, "sessions_deleted": 0,
            "crisis_events_anonymized": 0}),
        purge_old_llm_usage=purge,
    )
    saved = bot.storage
    bot.storage = storage
    import app.model_prices as model_prices
    refreshed = []

    async def refresh():
        refreshed.append(True)
        return True

    monkey = pytest.MonkeyPatch()
    monkey.setattr(model_prices, "refresh", refresh)
    try:
        await BBSBot._data_retention_cleanup.coro(bot)
    finally:
        bot.storage = saved
        monkey.undo()
    assert seen == [45]
    assert refreshed == [True]  # the daily job also refreshes registry prices


# --- Discovery for server administrators and cost viewers (CodeRabbit on PR 81) ---

def test_chat_guidance_offers_cost_commands_to_viewers_only():
    from app.command_validator import (
        build_command_context, filter_unauthorized_commands, get_command_awareness_prompt,
    )

    reply = "Run `/llm cost days:7` for the totals.\nOther line."
    assert filter_unauthorized_commands(reply) == "Other line."
    assert filter_unauthorized_commands(reply, can_view_costs=True) == reply
    plain = get_command_awareness_prompt()
    viewer = get_command_awareness_prompt(can_view_costs=True)
    assert "/llm cost" in plain.split("FORBIDDEN")[1]
    assert "FORBIDDEN" not in viewer or "/llm cost" not in viewer.split("FORBIDDEN")[1]
    assert "/llm cost_export" in viewer.split("FORBIDDEN")[0]
    entries = {"llm cost": {"description": "Show cost", "long": "Totals.", "usages": ["/llm cost"]}}
    assert build_command_context("how do i use /llm cost", entries) == ""
    assert "llm cost" in build_command_context("how do i use /llm cost", entries, can_view_costs=True)


@pytest.mark.parametrize("user_id,kwargs,visible", [
    (VIEWER, {}, True),
    (ROLE_VIEWER, {"roles": (VIEWER_ROLE,)}, True),
    (SERVER_ADMIN, {"discord_admin": True}, True),
    (MEMBER, {}, False),
])
async def test_help_lists_cost_commands_for_those_who_may_run_them(env, user_id, kwargs, visible):
    from app.discord_client import BBSBot

    inter = _interaction(user_id, **kwargs)
    entry = {"name": "llm cost", "requires_administrator": True, "requires_guild": False}
    env.bot.emulation_state = {}
    assert BBSBot._entry_visible_for_user(
        env.bot, entry, user=inter.user, guild=inter.guild, interaction=inter) is visible
    other = {"name": "key grant", "requires_administrator": True}
    assert BBSBot._entry_visible_for_user(
        env.bot, other, user=inter.user, guild=inter.guild, interaction=inter) is False



async def test_a_read_is_refused_when_its_audit_record_cannot_be_saved(env, monkeypatch):
    async def broken(**kwargs):
        raise RuntimeError("disk full")

    monkeypatch.setattr(env.storage, "log_bot_interaction", broken)
    for command in (env.cost, env.export):
        inter = _interaction(BOT_ADMIN)
        await command.callback(inter)
        call = inter.followup.send.await_args
        assert "audit log" in call.args[0]
        assert "embed" not in call.kwargs and "file" not in call.kwargs


async def test_privacy_info_says_when_deleted_text_is_cleaned_up(env):
    # Ops #183: the text says what the nightly compaction guarantees, and
    # that messages still in Discord channels stay there.
    env.bot._dpo_email = lambda: None
    inter = _interaction(MEMBER)
    await _privacy("info").callback(inter)
    fields = {f.name: f.value for f in inter.response.send_message.await_args.kwargs["embed"].fields}
    retention = fields["⏰ Data Retention"]
    assert "nightly cleanup removes" in retention and "older copies" in retention
    assert "nightly cleanup" in retention and "later night" in retention
    assert "Discord channels are not removed" in retention
    assert len(retention) <= 1024
    assert "backup" not in retention.lower() and "compacted later" not in retention


def test_help_lists_cost_for_a_bot_admin_emulating_a_cost_viewer(env):
    """/help matches the command (ops 199 round 2): a bot admin who emulates
    a cost viewer sees /llm cost listed."""
    env.bot.cfg.llm.admin_user_ids = [MEMBER]
    viewer = SimpleNamespace(id=VIEWER, guild_permissions=SimpleNamespace(administrator=False), roles=[])
    env.bot.emulation_state = {MEMBER: {"mode": "specific_user", "target_user_id": VIEWER, "guild_id": GUILD}}
    guild = SimpleNamespace(id=GUILD, get_member=lambda uid: viewer if uid == VIEWER else None)
    user = SimpleNamespace(id=MEMBER, guild=guild,
                           guild_permissions=SimpleNamespace(administrator=False), roles=[])
    assert env.bot._may_view_costs(user, guild, False,
                                   real_is_bot_admin=env.bot._is_admin_user_real(user)) is True
    assert env.bot._may_view_costs(user, guild, False) is False
