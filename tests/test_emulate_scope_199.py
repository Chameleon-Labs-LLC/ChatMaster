"""/emulate applies only in the server (or direct messages) where it was
started, and only narrows access (ops 199)."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from discord import app_commands

import app.discord_client as dc

BOT_ADMIN = 1001
MOD = 2002
TARGET = 3003
GUILD_A = 111
GUILD_B = 222


def _bot(emulation=None, admins=(BOT_ADMIN,)):
    bot = object.__new__(dc.BBSBot)
    bot.cfg = SimpleNamespace(
        llm=SimpleNamespace(admin_user_ids=list(admins)),
        discord=SimpleNamespace(help_moderator_role_id=None),
    )
    bot.emulation_state = emulation or {}
    return bot


def _perms(**kw):
    base = dict(administrator=False, manage_roles=False, manage_channels=False,
                manage_messages=False, manage_guild=False, moderate_members=False,
                kick_members=False, ban_members=False)
    base.update(kw)
    return SimpleNamespace(**base)


def _member(user_id, guild_id, **perms):
    return SimpleNamespace(id=user_id, guild=SimpleNamespace(id=guild_id),
                           guild_permissions=_perms(**perms), roles=[])


def _interaction(user, guild_id):
    return SimpleNamespace(
        user=user, guild_id=guild_id,
        guild=SimpleNamespace(id=guild_id, get_member=lambda uid: None) if guild_id else None,
        response=SimpleNamespace(send_message=AsyncMock()),
    )


# ── get_effective_permissions ────────────────────────────────────────────

def test_state_from_another_server_gives_real_permissions():
    bot = _bot({BOT_ADMIN: {"mode": "user", "guild_id": GUILD_A}})
    admin = _member(BOT_ADMIN, GUILD_B)
    assert bot.get_effective_permissions(BOT_ADMIN, _interaction(admin, GUILD_B)) == (True, True)
    admin_a = _member(BOT_ADMIN, GUILD_A)
    assert bot.get_effective_permissions(BOT_ADMIN, _interaction(admin_a, GUILD_A)) == (False, False)


def test_state_from_direct_messages_does_not_apply_in_a_server():
    bot = _bot({BOT_ADMIN: {"mode": "user", "guild_id": None}})
    assert bot.get_effective_permissions(
        BOT_ADMIN, _interaction(_member(BOT_ADMIN, GUILD_A), GUILD_A)) == (True, True)
    dm_user = SimpleNamespace(id=BOT_ADMIN)
    assert bot.get_effective_permissions(BOT_ADMIN, _interaction(dm_user, None)) == (False, False)


def test_a_moderator_emulating_a_user_in_one_server_is_still_a_moderator_in_another():
    bot = _bot({MOD: {"mode": "user", "guild_id": GUILD_A}})
    in_a = _interaction(_member(MOD, GUILD_A, manage_channels=True), GUILD_A)
    in_b = _interaction(_member(MOD, GUILD_B, manage_channels=True), GUILD_B)
    assert bot.get_effective_permissions(MOD, in_a) == (False, False)
    assert bot.get_effective_permissions(MOD, in_b)[1] is True
    assert bot._is_moderator(in_b) is True


def test_emulation_only_narrows():
    """A state claiming moderator rights gives none to someone who has none."""
    plain = 4004
    bot = _bot({plain: {"mode": "specific_user", "guild_id": GUILD_A, "target_user_id": TARGET,
                        "emulated_is_admin": True, "emulated_is_moderator": True}})
    inter = _interaction(_member(plain, GUILD_A), GUILD_A)
    assert bot.get_effective_permissions(plain, inter) == (False, False)
    bot.emulation_state = {plain: {"mode": "moderator", "guild_id": GUILD_A}}
    assert bot.get_effective_permissions(plain, inter) == (False, False)


def test_state_without_a_recorded_server_never_applies():
    bot = _bot({BOT_ADMIN: {"mode": "user"}})
    inter = _interaction(_member(BOT_ADMIN, GUILD_A), GUILD_A)
    assert bot.get_effective_permissions(BOT_ADMIN, inter) == (True, True)
    assert bot.get_effective_permissions(BOT_ADMIN, None, guild_id=GUILD_A) == (True, True)


def test_without_an_interaction_the_server_must_be_named():
    bot = _bot({BOT_ADMIN: {"mode": "user", "guild_id": GUILD_A}})
    assert bot.get_effective_permissions(BOT_ADMIN, None) == (True, True)
    assert bot.get_effective_permissions(BOT_ADMIN, None, guild_id=GUILD_A) == (False, False)
    assert bot.get_effective_permissions(BOT_ADMIN, None, guild_id=GUILD_B) == (True, True)
    assert bot.get_effective_permissions(BOT_ADMIN, None, guild_id=None) == (True, True)


# ── other readers ────────────────────────────────────────────────────────

def test_help_doc_links_ignore_state_from_another_server():
    bot = _bot({BOT_ADMIN: {"mode": "user", "guild_id": GUILD_A}})
    admin_b = _member(BOT_ADMIN, GUILD_B, administrator=True)
    assert bot._elevated_help_docs_visibility(admin_b) == (True, True)
    admin_a = _member(BOT_ADMIN, GUILD_A, administrator=True)
    assert bot._elevated_help_docs_visibility(admin_a) == (False, False)


def test_help_doc_links_never_show_more_than_the_real_policy():
    """A bot owner who isn't a server Administrator sees no elevated links,
    whatever they emulate."""
    for state in ({"mode": "moderator"},
                  {"mode": "specific_user", "emulated_is_admin": True, "emulated_is_moderator": True}):
        bot = _bot({BOT_ADMIN: {**state, "guild_id": GUILD_A}})
        assert bot._elevated_help_docs_visibility(_member(BOT_ADMIN, GUILD_A)) == (False, False)


def test_private_area_rule_ignores_state_from_another_server_and_only_narrows():
    bot = _bot({MOD: {"mode": "user", "guild_id": GUILD_A}})
    assert bot._user_may_manage_private_area(_member(MOD, GUILD_B, manage_channels=True)) is True
    assert bot._user_may_manage_private_area(_member(MOD, GUILD_A, manage_channels=True)) is False
    plain = 4004
    bot = _bot({plain: {"mode": "specific_user", "guild_id": GUILD_A,
                        "emulated_may_manage_private": True}})
    assert bot._user_may_manage_private_area(_member(plain, GUILD_A)) is False


async def test_leaving_the_server_clears_the_emulators_own_state_there():
    bot = _bot({
        BOT_ADMIN: {"mode": "user", "guild_id": GUILD_A},
        MOD: {"mode": "user", "guild_id": GUILD_B},
    })
    await bot.on_member_remove(_member(BOT_ADMIN, GUILD_A))
    await bot.on_member_remove(_member(MOD, GUILD_A))
    assert BOT_ADMIN not in bot.emulation_state
    assert MOD in bot.emulation_state


# ── /emulate itself and ANSI access ─────────────────────────────────────

_HARVEST: dict = {}


async def _commands():
    if _HARVEST:
        return _HARVEST["bot"], _HARVEST["top"], _HARVEST["bbs"]
    import app.llm_models as llm_models
    import app.model_registry as model_registry

    class _Stop(Exception):
        pass

    top: dict = {}

    class _Tree:
        def __init__(self):
            self.added = []

        def add_command(self, command, guild=None):
            self.added.append(command)

        async def sync(self, *args, **kwargs):
            raise _Stop()

        def command(self, *args, **kwargs):
            keep = {k: v for k, v in kwargs.items() if k in ("name", "description")}
            deco = app_commands.command(**keep)

            def record(fn):
                cmd = deco(fn)
                top[cmd.name] = cmd
                return cmd
            return record

        def __getattr__(self, name):
            return MagicMock()

    saved = (llm_models.ensure_loaded, model_registry.get_registry)
    llm_models.ensure_loaded = lambda: None
    model_registry.get_registry = lambda: None
    try:
        bot = object.__new__(dc.BBSBot)
        tree = _Tree()
        bot._BotBase__tree = tree
        bot.cfg = MagicMock()
        bot.cfg.discord.command_scope = "global"
        bot.cfg.discord.guild_id = None
        bot.cfg.llm.admin_user_ids = [BOT_ADMIN]
        bot.llm_client = None
        try:
            await bot.setup_hook()
        except _Stop:
            pass
    finally:
        llm_models.ensure_loaded, model_registry.get_registry = saved
    group = next(c for c in tree.added if getattr(c, "name", None) == "bbs")
    _HARVEST.update(bot=bot, top=top, bbs={c.name: c for c in group.commands})
    return bot, top, _HARVEST["bbs"]


@pytest.fixture
async def env():
    bot, top, bbs = await _commands()
    bot.emulation_state = {}
    bot._maybe_mirror_for_hermes = AsyncMock()
    bot._ansi_playbacks = {}
    bot._ansi_notes = set()
    bot.storage = SimpleNamespace(has_key=AsyncMock(return_value=False))
    return SimpleNamespace(bot=bot, emulate=top["emulate"], play=bbs["ansi_play"],
                           upload=top["asset_upload"])


async def test_emulate_records_the_server_and_status_says_where(env):
    admin = _member(BOT_ADMIN, GUILD_A, administrator=True)
    await env.emulate.callback(_interaction(admin, GUILD_A), "user", None)
    assert env.bot.emulation_state[BOT_ADMIN]["guild_id"] == GUILD_A

    inter_b = _interaction(_member(BOT_ADMIN, GUILD_B, administrator=True), GUILD_B)
    await env.emulate.callback(inter_b, "status", None)
    assert "doesn't apply here" in inter_b.response.send_message.await_args.args[0]

    inter_a = _interaction(admin, GUILD_A)
    await env.emulate.callback(inter_a, "status", None)
    assert "this server only" in inter_a.response.send_message.await_args.args[0]

    # /emulate off ends it from anywhere.
    await env.emulate.callback(_interaction(_member(BOT_ADMIN, GUILD_B), GUILD_B), "off", None)
    assert BOT_ADMIN not in env.bot.emulation_state


def _play_interaction(user, guild_id):
    return SimpleNamespace(
        user=user, guild=SimpleNamespace(id=guild_id), guild_id=guild_id,
        channel=SimpleNamespace(id=61, send=AsyncMock()),
        response=SimpleNamespace(send_message=AsyncMock(), defer=AsyncMock()),
        followup=SimpleNamespace(send=AsyncMock()),
    )


def _attachment(data: bytes):
    return SimpleNamespace(size=len(data), read=AsyncMock(return_value=data), filename="a.ans")


async def test_ansi_play_uses_the_emulated_members_key(env):
    """An admin with the key who emulates a member without one is refused;
    emulating a member who holds it is allowed."""
    holders = {BOT_ADMIN}
    env.bot.storage.has_key = AsyncMock(side_effect=lambda uid, *a, **k: uid in holders)
    user = _member(BOT_ADMIN, GUILD_A)  # no moderator rights, holds the key
    env.bot.emulation_state = {BOT_ADMIN: {"mode": "specific_user", "guild_id": GUILD_A,
                                           "target_user_id": TARGET}}
    inter = _play_interaction(user, GUILD_A)
    await env.play.callback(inter, _attachment(b"hi"), 1.0)
    assert "ANSI key" in inter.response.send_message.await_args.args[0]
    inter.response.defer.assert_not_awaited()

    holders.add(TARGET)
    inter = _play_interaction(user, GUILD_A)
    await env.play.callback(inter, _attachment(b"hi"), 1.0)
    inter.response.defer.assert_awaited()


async def test_ansi_play_ignores_emulation_from_another_server(env):
    env.bot.storage.has_key = AsyncMock(return_value=True)
    env.bot.emulation_state = {BOT_ADMIN: {"mode": "user", "guild_id": GUILD_A}}
    inter = _play_interaction(_member(BOT_ADMIN, GUILD_B), GUILD_B)
    await env.play.callback(inter, _attachment(b"hi"), 1.0)
    inter.response.defer.assert_awaited()


async def test_asset_upload_is_refused_to_a_moderator_emulating_a_user_here_only(env):
    attachment = SimpleNamespace(read=AsyncMock(side_effect=RuntimeError("stop")),
                                 content_type="text/plain", filename="a.ans")
    env.bot.emulation_state = {MOD: {"mode": "user", "guild_id": GUILD_A}}
    inter = _play_interaction(_member(MOD, GUILD_A, manage_channels=True), GUILD_A)
    await env.upload.callback(inter, "x", attachment, None, None)
    assert "Requires admin/mod" in inter.response.send_message.await_args.args[0]

    inter = _play_interaction(_member(MOD, GUILD_B, manage_channels=True), GUILD_B)
    await env.upload.callback(inter, "x", attachment, None, None)
    assert "Couldn't read" in inter.response.send_message.await_args.args[0]


async def test_a_target_leaving_another_server_keeps_the_emulation():
    bot = _bot({BOT_ADMIN: {"mode": "specific_user", "guild_id": GUILD_A,
                            "target_user_id": TARGET}})
    await bot.on_member_remove(_member(TARGET, GUILD_B))
    assert BOT_ADMIN in bot.emulation_state
    await bot.on_member_remove(_member(TARGET, GUILD_A))
    assert BOT_ADMIN not in bot.emulation_state


async def test_a_server_moderator_ends_and_checks_emulation_from_anywhere(env):
    """Not a bot admin: a moderator in server A only. Off and status work in
    server B, in a direct message, and after losing the role in A."""
    for where in (GUILD_B, None, GUILD_A):
        env.bot.emulation_state = {MOD: {"mode": "user", "guild_id": GUILD_A}}
        user = _member(MOD, where) if where else SimpleNamespace(id=MOD)
        inter = _interaction(user, where)
        await env.emulate.callback(inter, "status", None)
        assert "Currently emulating" in inter.response.send_message.await_args.args[0]
        await env.emulate.callback(_interaction(user, where), "off", None)
        assert MOD not in env.bot.emulation_state


async def test_without_state_a_member_still_cannot_use_emulate(env):
    inter = _interaction(_member(MOD, GUILD_B), GUILD_B)
    await env.emulate.callback(inter, "off", None)
    assert "requires admin or moderator" in inter.response.send_message.await_args.args[0]


async def test_ansi_play_refuses_a_member_without_access_emulating_a_key_holder(env):
    plain = 4004
    env.bot.storage.has_key = AsyncMock(side_effect=lambda uid, *a, **k: uid == TARGET)
    env.bot.emulation_state = {plain: {"mode": "specific_user", "guild_id": GUILD_A,
                                       "target_user_id": TARGET}}
    inter = _play_interaction(_member(plain, GUILD_A), GUILD_A)
    await env.play.callback(inter, _attachment(b"hi"), 1.0)
    assert "ANSI key" in inter.response.send_message.await_args.args[0]
    inter.response.defer.assert_not_awaited()


async def test_an_uncached_member_leaving_still_clears_the_emulation():
    bot = _bot({BOT_ADMIN: {"mode": "specific_user", "guild_id": GUILD_A,
                            "target_user_id": TARGET}})
    await bot.on_raw_member_remove(SimpleNamespace(guild_id=GUILD_B, user=SimpleNamespace(id=TARGET)))
    assert BOT_ADMIN in bot.emulation_state
    await bot.on_raw_member_remove(SimpleNamespace(guild_id=GUILD_A, user=SimpleNamespace(id=TARGET)))
    assert BOT_ADMIN not in bot.emulation_state


def test_moderator_emulation_keeps_a_server_admins_private_area_rights():
    """Not a bot admin: a server administrator emulating a moderator keeps
    the right to manage private areas; emulating a regular user loses it."""
    plain = 4004
    admin = _member(plain, GUILD_A, administrator=True)
    bot = _bot({plain: {"mode": "moderator", "guild_id": GUILD_A}})
    assert bot._user_may_manage_private_area(admin) is True
    bot.emulation_state = {plain: {"mode": "user", "guild_id": GUILD_A}}
    assert bot._user_may_manage_private_area(admin) is False
