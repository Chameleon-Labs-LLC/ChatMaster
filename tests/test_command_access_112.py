"""#112: commands a server's own settings keep from a member stay out of the
model's context, the reply and /help."""

import asyncio
from types import SimpleNamespace

import pytest

from app import command_access as ca
from app.command_access import (
    PERM_CHANNEL,
    PERM_ROLE,
    PERM_USER,
    CommandAccessCache,
    command_usable,
    load_guild_permissions,
)
from app.command_validator import (
    build_command_context,
    filter_unauthorized_commands,
    get_command_awareness_prompt,
)

GUILD = 1000
APP = 50
CMD = 70
MEMBER = 7
ROLE_MOD = 300
ROLE_FAN = 301
CHAN = 900
THREAD = 901

MANAGE_MESSAGES = 1 << 13
MANAGE_GUILD = 1 << 5


def usable(overrides=None, *, roles=(), perms=0, admin=False, channels=(CHAN,), default=None,
           command_id=CMD):
    return command_usable(
        guild_id=GUILD, app_id=APP, command_id=command_id, default_permissions=default,
        overrides=overrides or {}, member_id=MEMBER, role_ids=roles,
        member_permissions=perms, is_administrator=admin, channel_ids=channels,
    )


# --- Discord's rules ---------------------------------------------------------

def test_no_settings_and_no_default_is_usable():
    assert usable() is True


def test_admin_only_override_hides_from_members():
    ovs = {CMD: [(GUILD, PERM_ROLE, False), (ROLE_MOD, PERM_ROLE, True)]}
    assert usable(ovs) is False
    assert usable(ovs, roles=[ROLE_MOD]) is True


def test_administrator_can_use_every_command():
    ovs = {CMD: [(GUILD, PERM_ROLE, False), (MEMBER, PERM_USER, False), (CHAN, PERM_CHANNEL, False)]}
    assert usable(ovs, admin=True, default=0) is True


def test_member_setting_beats_role_settings():
    ovs = {CMD: [(ROLE_FAN, PERM_ROLE, False), (MEMBER, PERM_USER, True)]}
    assert usable(ovs, roles=[ROLE_FAN]) is True
    ovs = {CMD: [(ROLE_FAN, PERM_ROLE, True), (MEMBER, PERM_USER, False)]}
    assert usable(ovs, roles=[ROLE_FAN]) is False


def test_one_allowing_role_is_enough():
    ovs = {CMD: [(ROLE_FAN, PERM_ROLE, False), (ROLE_MOD, PERM_ROLE, True)]}
    assert usable(ovs, roles=[ROLE_FAN, ROLE_MOD]) is True
    assert usable(ovs, roles=[ROLE_FAN]) is False


def test_role_setting_beats_everyone():
    ovs = {CMD: [(GUILD, PERM_ROLE, True), (ROLE_FAN, PERM_ROLE, False)]}
    assert usable(ovs, roles=[ROLE_FAN]) is False
    assert usable(ovs) is True


def test_channel_deny_hides_whatever_the_roles():
    ovs = {CMD: [(CHAN, PERM_CHANNEL, False), (ROLE_MOD, PERM_ROLE, True)]}
    assert usable(ovs, roles=[ROLE_MOD]) is False
    assert usable(ovs, roles=[ROLE_MOD], channels=(901234,)) is True


def test_all_channels_deny_with_one_channel_allowed():
    ovs = {CMD: [(GUILD - 1, PERM_CHANNEL, False), (CHAN, PERM_CHANNEL, True)]}
    assert usable(ovs) is True
    assert usable(ovs, channels=(555,)) is False


def test_thread_takes_its_parents_channel_setting():
    ovs = {CMD: [(CHAN, PERM_CHANNEL, False)]}
    assert usable(ovs, channels=(THREAD, CHAN)) is False


def test_app_level_setting_applies_without_a_command_setting():
    ovs = {APP: [(GUILD, PERM_ROLE, False)]}
    assert usable(ovs) is False


def test_command_setting_overrides_app_level():
    ovs = {APP: [(GUILD, PERM_ROLE, False)], CMD: [(GUILD, PERM_ROLE, True)]}
    assert usable(ovs) is True
    ovs = {APP: [(CHAN, PERM_CHANNEL, True)], CMD: [(CHAN, PERM_CHANNEL, False)]}
    assert usable(ovs) is False


def test_default_member_permissions():
    assert usable(default=0) is False
    assert usable(default=MANAGE_MESSAGES) is False
    assert usable(default=MANAGE_MESSAGES, perms=MANAGE_MESSAGES | MANAGE_GUILD) is True
    # A role setting grants past the default.
    assert usable({CMD: [(ROLE_FAN, PERM_ROLE, True)]}, roles=[ROLE_FAN], default=MANAGE_MESSAGES) is True


# --- the cache ---------------------------------------------------------------

def _cmd(name, cid, default=None):
    perms = None if default is None else SimpleNamespace(value=default)
    return SimpleNamespace(name=name, id=cid, default_member_permissions=perms)


def _member(*, roles=(), admin=False, perms=0, guild_id=GUILD, member_id=MEMBER):
    guild = SimpleNamespace(id=guild_id)
    return SimpleNamespace(
        id=member_id, guild=guild,
        roles=[SimpleNamespace(id=r) for r in (GUILD, *roles)],
        guild_permissions=SimpleNamespace(value=perms, administrator=admin, manage_roles=False,
                                          manage_channels=False, manage_messages=False),
    )


def _cache():
    c = CommandAccessCache()
    c.app_id = APP
    c.set_commands([_cmd("report", 71), _cmd("poll", 72), _cmd("wall", 73, MANAGE_MESSAGES)])
    return c


def test_cache_hides_admin_only_command_for_members():
    c = _cache()
    c.set_guild_permissions(GUILD, [
        {"id": "71", "application_id": str(APP), "guild_id": str(GUILD),
         "permissions": [{"id": str(GUILD), "type": PERM_ROLE, "permission": False}]},
    ])
    check = c.usable_for(_member(), SimpleNamespace(id=CHAN))
    assert check("report from-thread") is False
    assert check("poll") is True
    assert c.hidden_roots(check) == {"report", "wall"}
    admin_check = c.usable_for(_member(admin=True), SimpleNamespace(id=CHAN))
    assert c.hidden_roots(admin_check) == set()


def test_cache_before_a_read_applies_only_defaults():
    c = _cache()
    check = c.usable_for(_member(), SimpleNamespace(id=CHAN))
    assert c.hidden_roots(check) == {"wall"}
    assert c.needs_load(GUILD) is True


def test_cache_thread_uses_parent_channel():
    c = _cache()
    c.set_guild_permissions(GUILD, [
        {"id": 72, "permissions": [{"id": CHAN, "type": PERM_CHANNEL, "permission": False}]},
    ])
    thread = SimpleNamespace(id=THREAD, parent_id=CHAN, guild=SimpleNamespace(id=GUILD), archived=False)
    assert c.usable_for(_member(), thread)("poll") is False


def test_cache_no_check_in_direct_messages_or_without_commands():
    c = _cache()
    assert c.usable_for(SimpleNamespace(id=MEMBER), None) is None
    assert CommandAccessCache().usable_for(_member(), None) is None
    assert c.hidden_roots(None) == set()


def test_permission_update_event_applies_and_clears():
    c = _cache()
    c.set_guild_permissions(GUILD, [])
    c.update_target(GUILD, 72, [{"id": GUILD, "type": PERM_ROLE, "permission": False}])
    assert c.usable_for(_member(), None)("poll") is False
    c.update_target(GUILD, 72, [])
    assert c.usable_for(_member(), None)("poll") is True


def test_update_before_a_full_read_is_not_taken_as_complete():
    c = _cache()
    c.update_target(GUILD, 72, [{"id": GUILD, "type": PERM_ROLE, "permission": False}])
    assert c.is_loaded(GUILD) is False


def test_failed_read_is_retried_after_a_while():
    c = _cache()
    c.mark_failed(GUILD)
    assert c.needs_load(GUILD) is False
    assert c.needs_load(GUILD, now=10**9) is True


async def test_load_guild_permissions():
    c = _cache()

    class Http:
        def __init__(self, result):
            self.result = result

        async def get_guild_application_command_permissions(self, app_id, guild_id):
            assert (app_id, guild_id) == (APP, GUILD)
            if isinstance(self.result, Exception):
                raise self.result
            return self.result

    entry = {"id": "72", "permissions": [{"id": str(GUILD), "type": 1, "permission": False}]}
    assert await load_guild_permissions(c, Http([entry]), APP, GUILD) is True
    assert c.is_loaded(GUILD) and c.usable_for(_member(), None)("poll") is False

    not_found = RuntimeError("404")
    not_found.status = 404
    c2 = _cache()
    assert await load_guild_permissions(c2, Http(not_found), APP, GUILD) is True
    assert c2.is_loaded(GUILD)

    c3 = _cache()
    assert await load_guild_permissions(c3, Http(RuntimeError("down")), APP, GUILD) is False
    assert not c3.is_loaded(GUILD) and c3.needs_load(GUILD) is False


# --- prompt, context and reply ------------------------------------------------

def _names(text):
    import re
    return set(re.findall(r"/([\w-]+(?: [\w-]+)?)", text))


def test_awareness_prompt_leaves_out_hidden_commands():
    text = get_command_awareness_prompt(hidden={"report"})
    allowed = _names(text.split("exact list:", 1)[1].split("\n", 1)[0])
    assert not any(n == "report" or n.startswith("report ") for n in allowed)
    assert "reports" in allowed and "roll" in allowed
    assert "/report" in text.split("FORBIDDEN", 1)[1]
    plain = _names(get_command_awareness_prompt().split("exact list:", 1)[1].split("\n", 1)[0])
    assert any(n == "report" or n.startswith("report ") for n in plain)


def test_command_context_skips_hidden_commands():
    entries = {
        "report": {"description": "File a report", "long": "Long help", "usages": []},
        "roll": {"description": "Roll dice", "long": "Roll help", "usages": []},
    }
    assert build_command_context("how do I use /report", entries, hidden={"report"}) == ""
    assert "Roll help" in build_command_context("how do I use /roll", entries, hidden={"report"})
    assert "Long help" in build_command_context("how do I use /report", entries)


def test_reply_filter_removes_hidden_command_mentions_only():
    reply = "Use /report to file one.\nOr try `report from-thread`.\nWrite a short report first.\nUse /poll too."
    out = filter_unauthorized_commands(reply, hidden={"report"})
    assert "/report" not in out and "from-thread" not in out
    assert "Write a short report first." in out and "/poll" in out
    assert filter_unauthorized_commands("Use /report_admin x", hidden={"report"}) == "Use /report_admin x"


# --- the bot ------------------------------------------------------------------

def test_bot_without_cache_hides_nothing():
    from app.discord_client import BBSBot

    bot = BBSBot.__new__(BBSBot)
    assert bot._hidden_commands(_member(), None) == set()


async def test_bot_hides_and_reads_in_background():
    from app.discord_client import BBSBot

    bot = BBSBot.__new__(BBSBot)
    bot.command_access = _cache()
    bot._command_access_loads = set()
    started = []

    async def fake_load(guild_ids, spacing=1.0):
        started.append(guild_ids)

    bot._load_command_access = fake_load
    assert bot._hidden_commands(_member(), None) == {"wall"}
    await asyncio.sleep(0)
    assert started == [[GUILD]]


async def test_bot_applies_permission_update_event():
    from app.discord_client import BBSBot

    bot = BBSBot.__new__(BBSBot)
    bot.command_access = _cache()
    bot.command_access.set_guild_permissions(GUILD, [])
    payload = SimpleNamespace(application_id=APP, target_id=72, guild=SimpleNamespace(id=GUILD),
                              permissions=[{"id": GUILD, "type": 1, "permission": False}])
    await bot.on_raw_app_command_permissions_update(payload)
    assert bot._hidden_commands(_member(), None) == {"poll", "wall"}
    other_app = SimpleNamespace(application_id=APP + 1, target_id=73, guild=SimpleNamespace(id=GUILD),
                                permissions=[{"id": GUILD, "type": 1, "permission": False}])
    await bot.on_raw_app_command_permissions_update(other_app)
    assert bot._hidden_commands(_member(), None) == {"poll", "wall"}


async def test_bot_loads_each_guild_and_marks_failures():
    from app.discord_client import BBSBot

    bot = BBSBot.__new__(BBSBot)
    bot.command_access = _cache()
    bot._command_access_loads = set()

    class Http:
        async def get_guild_application_command_permissions(self, app_id, guild_id):
            if guild_id == 2:
                raise RuntimeError("down")
            return []

    bot.http = Http()
    await bot._load_command_access([GUILD, 2], spacing=0)
    assert bot.command_access.is_loaded(GUILD)
    assert not bot.command_access.is_loaded(2)
    assert bot._command_access_loads == set()


def test_help_listing_respects_server_settings():
    from app.discord_client import BBSBot

    bot = BBSBot.__new__(BBSBot)
    bot.command_access = _cache()
    bot._command_access_loads = set()
    bot.command_access.set_guild_permissions(GUILD, [
        {"id": 71, "permissions": [{"id": GUILD, "type": 1, "permission": False}]},
    ])
    bot.cfg = SimpleNamespace(llm=SimpleNamespace(admin_user_ids=[]))
    member = _member()
    entry = {"name": "report", "requires_guild": True}
    assert bot._entry_visible_for_user(entry, user=member, guild=member.guild) is False
    assert bot._entry_visible_for_user({"name": "poll"}, user=member, guild=member.guild) is True


def test_synced_commands_are_recorded():
    from app.discord_client import _record_synced_commands

    bot = SimpleNamespace(command_access=CommandAccessCache())
    _record_synced_commands(bot, [_cmd("wall", 73, MANAGE_MESSAGES), _cmd("roll", 74)])
    bot.command_access.app_id = APP
    assert bot.command_access.hidden_roots(bot.command_access.usable_for(_member(), None)) == {"wall"}
    _record_synced_commands(SimpleNamespace(), [])  # a bot without the cache is left alone
