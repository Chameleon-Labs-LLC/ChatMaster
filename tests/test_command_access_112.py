"""#112: commands a server's own settings keep from a member stay out of the
model's context, the reply and /help."""

import asyncio
import time
import inspect
from types import SimpleNamespace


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
    # A limited command is never named, not even as forbidden (PR 115 review).
    import re
    assert not re.search(r"/report(?![\w-])", text)
    assert "Use /help" in text
    no_help = get_command_awareness_prompt(hidden={"help"})
    assert "/help" not in no_help.split("exact list:", 1)[1].split("\n", 1)[1]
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
    other_app = SimpleNamespace(application_id=APP + 1, target_id=71, guild=SimpleNamespace(id=GUILD),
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


# --- the command bridge fails closed (PR 115 review) -------------------------

def _bridge_message(guild, author):
    from unittest.mock import AsyncMock
    channel = SimpleNamespace(id=CHAN, name="ops", send=AsyncMock())
    return SimpleNamespace(
        author=author, mentions=[SimpleNamespace(id=999)], guild=guild, channel=channel,
        content="<@999> cmd ping", reply=AsyncMock(),
    )


def _bridge_bot(cache):
    from tests.test_discord_client_regressions import make_bot

    bot = make_bot()
    bot.command_access = cache
    bot._command_access_loads = set()
    bot._load_command_access = lambda *a, **k: asyncio.sleep(0)
    return bot


def _bridge_author(guild):
    author = _member(member_id=123)
    author.guild = guild
    author.bot = True
    author.name = author.display_name = "Hermes"
    author.mention = "<@123>"
    return author


async def _run_bridge(cache):
    guild = SimpleNamespace(id=GUILD, name="Test", member_count=3)
    bot = _bridge_bot(cache)
    message = _bridge_message(guild, _bridge_author(guild))
    assert await bot._maybe_handle_bot_command_bridge(message) is True
    return message.reply.await_args.args[0]


def _with_ping(cache):
    cache.set_commands([_cmd("ping", 75), _cmd("report", 71)])
    return cache


async def test_bridge_refuses_while_settings_are_unread():
    reply = await _run_bridge(_with_ping(_cache()))
    assert "aren't available" in reply and "pong" not in reply


async def test_bridge_refuses_after_a_failed_read():
    cache = _with_ping(_cache())
    cache.mark_failed(GUILD)
    reply = await _run_bridge(cache)
    assert "aren't available" in reply and "pong" not in reply


async def test_bridge_refuses_when_the_check_raises():
    cache = _with_ping(_cache())
    cache.set_guild_permissions(GUILD, [])

    def boom(*a, **k):
        raise RuntimeError("broken")

    cache.usable_for = boom
    reply = await _run_bridge(cache)
    assert "aren't available" in reply and "pong" not in reply


async def test_bridge_refuses_with_no_registered_commands():
    cache = CommandAccessCache()
    cache.app_id = APP
    cache.set_guild_permissions(GUILD, [])
    reply = await _run_bridge(cache)
    assert "aren't available" in reply and "pong" not in reply


async def test_bridge_refuses_a_requester_outside_the_server():
    cache = _with_ping(_cache())
    cache.set_guild_permissions(GUILD, [])
    bot = _bridge_bot(cache)
    assert bot._bridge_settings_unknown(SimpleNamespace(id=5), SimpleNamespace(id=GUILD)) is True


async def test_bridge_runs_once_settings_are_read():
    cache = _with_ping(_cache())
    cache.set_guild_permissions(GUILD, [])
    reply = await _run_bridge(cache)
    assert "pong" in reply


async def test_bridge_still_applies_an_owner_limit_once_read():
    cache = _with_ping(_cache())
    cache.set_guild_permissions(GUILD, [
        {"id": 75, "permissions": [{"id": GUILD, "type": PERM_ROLE, "permission": False}]},
    ])
    reply = await _run_bridge(cache)
    assert "Access denied" in reply and "pong" not in reply


def test_bridge_check_is_skipped_in_direct_messages():
    bot = _bridge_bot(_cache())
    assert bot._bridge_settings_unknown(_member(), None) is False


# --- PR 115 review --------------------------------------------------------------

def test_app_level_settings_skip_a_command_with_its_own():
    ovs = {APP: [(GUILD - 1, PERM_CHANNEL, False)], CMD: [(GUILD, PERM_ROLE, True)]}
    assert usable(ovs) is True
    assert usable({APP: [(GUILD - 1, PERM_CHANNEL, False)]}) is False


def test_an_app_level_allow_does_not_lift_default_permissions():
    ovs = {APP: [(GUILD, PERM_ROLE, False), (ROLE_FAN, PERM_ROLE, True)]}
    assert usable(ovs, roles=[ROLE_FAN], default=MANAGE_MESSAGES) is False
    assert usable(ovs, roles=[ROLE_FAN], default=MANAGE_MESSAGES, perms=MANAGE_MESSAGES) is True
    assert usable(ovs, roles=[ROLE_FAN]) is True
    assert usable(ovs) is False


def test_a_command_level_allow_lifts_default_permissions():
    assert usable({CMD: [(ROLE_FAN, PERM_ROLE, True)]}, roles=[ROLE_FAN], default=0) is True


def test_parse_reads_the_permission_id_and_skips_unknown_targets():
    from enum import IntEnum

    class T(IntEnum):
        role = 1

    good = SimpleNamespace(id=5, type=T.role, permission=True)
    unknown = SimpleNamespace(type=T.role, permission=False, target=None)
    assert ca._parse_permissions([good, unknown]) == [(5, 1, True)]


def test_bridged_help_uses_the_message_channel():
    from app.discord_client import BBSBot
    bot = BBSBot.__new__(BBSBot)
    bot.command_access = _cache()
    bot._command_access_loads = set()
    bot.command_access.set_guild_permissions(GUILD, [
        {"id": 71, "permissions": [{"id": GUILD - 1, "type": PERM_CHANNEL, "permission": False},
                                   {"id": CHAN, "type": PERM_CHANNEL, "permission": True}]},
    ])
    bot.cfg = SimpleNamespace(llm=SimpleNamespace(admin_user_ids=[]))
    bot.help_entries = {"report": {"name": "report", "description": "File a report", "usages": []}}
    member = _member()
    text = bot._render_help_bridge_text(user=member, guild=member.guild, command="report",
                                        channel=SimpleNamespace(id=CHAN))
    assert text.startswith("/report")
    assert bot._render_help_bridge_text(user=member, guild=member.guild, command="report",
                                        channel=SimpleNamespace(id=CHAN + 5)) == "Unknown or unavailable command."
    import inspect
    src = inspect.getsource(BBSBot._bridge_command_help) + inspect.getsource(BBSBot._bridge_command_help_inline)
    assert src.count('channel=getattr(message, "channel", None)') == 2


def test_admin_override_still_filters_server_limited_commands():
    import inspect
    from app.discord_client import BBSBot
    src = inspect.getsource(BBSBot)
    at = src.index("if not has_admin_override:\n                        reply = filter_unauthorized_commands(")
    assert "elif hidden_commands:" in src[at:at + 700]


def test_each_on_ready_reads_command_settings_again():
    import inspect
    from app.discord_client import BBSBot
    assert "self._command_access_task is None or self._command_access_task.done()" in inspect.getsource(BBSBot)

# --- PR 115 review ---------------------------------------------------------------

async def test_an_update_during_a_read_is_applied_on_top_of_it():
    c = _cache()

    class Http:
        async def get_guild_application_command_permissions(self, app_id, guild_id):
            # The owner changes /poll while the read is in flight; the read's
            # answer predates the change.
            c.update_target(GUILD, 72, [{"id": GUILD, "type": PERM_ROLE, "permission": False}])
            return []

    assert await load_guild_permissions(c, Http(), APP, GUILD) is True
    assert c.usable_for(_member(), None)("poll") is False


async def test_a_read_retired_by_removal_or_a_newer_read_is_dropped():
    c = _cache()
    gate = asyncio.Event()

    class Http:
        async def get_guild_application_command_permissions(self, app_id, guild_id):
            await gate.wait()
            return [{"id": 72, "permissions": [{"id": GUILD, "type": 1, "permission": False}]}]

    old = asyncio.ensure_future(load_guild_permissions(c, Http(), APP, GUILD))
    await asyncio.sleep(0)
    c.forget_guild(GUILD)
    gate.set()
    assert await old is False
    assert not c.is_loaded(GUILD)

    # A rejoin reads again; the older read in flight is dropped.
    gate2 = asyncio.Event()

    class Slow:
        async def get_guild_application_command_permissions(self, app_id, guild_id):
            await gate2.wait()
            return [{"id": 72, "permissions": [{"id": GUILD, "type": 1, "permission": False}]}]

    class Fast:
        async def get_guild_application_command_permissions(self, app_id, guild_id):
            return []

    stale = asyncio.ensure_future(load_guild_permissions(c, Slow(), APP, GUILD))
    await asyncio.sleep(0)
    assert await load_guild_permissions(c, Fast(), APP, GUILD) is True
    gate2.set()
    assert await stale is False
    assert c.usable_for(_member(), None)("poll") is True


async def test_rejoin_reads_even_with_a_read_in_flight():
    from app.discord_client import BBSBot

    bot = BBSBot.__new__(BBSBot)
    bot.command_access = _cache()
    bot._command_access_loads = {GUILD}
    seen = []

    class Http:
        async def get_guild_application_command_permissions(self, app_id, guild_id):
            seen.append(guild_id)
            return []

    bot.http = Http()
    await bot.on_guild_join(SimpleNamespace(id=GUILD))
    assert seen == [GUILD]


def test_a_channel_that_denies_application_commands_hides_them_all():
    c = _cache()
    c.set_guild_permissions(GUILD, [])

    def perms(admin):
        return SimpleNamespace(value=0, administrator=admin, use_application_commands=False)

    channel = SimpleNamespace(id=CHAN, permissions_for=lambda m: perms(False))
    # Every command is ruled out, so no slash command at all may be named
    # there (PR 128).
    assert c.hidden_roots(c.usable_for(_member(), channel)) == {"report", "poll", "wall", "*"}
    admin_channel = SimpleNamespace(id=CHAN, permissions_for=lambda m: perms(True))
    assert c.hidden_roots(c.usable_for(_member(), admin_channel)) == set()


def test_help_text_that_names_a_limited_command_stays_out():
    entries = {
        "report_admin add_repo": {"description": "Add a GitHub repo for /report", "long": "x", "usages": []},
        "roll": {"description": "Roll dice", "long": "Roll help", "usages": []},
    }
    out = build_command_context("/report_admin add_repo and /roll", entries, is_admin=True, hidden={"report"})
    assert "/report " not in out and "for /report" not in out and "/roll" in out


def test_admin_override_still_applies_server_limits():
    from app.discord_client import BBSBot

    src = inspect.getsource(BBSBot)
    at = src.index("elif hidden_commands:")
    assert "filter_unauthorized_commands(" in src[at:at + 400]


async def test_bridge_help_follows_the_bridge_channel():
    from app.discord_client import BBSBot

    bot = BBSBot.__new__(BBSBot)
    bot.command_access = _cache()
    bot._command_access_loads = set()
    bot.command_access.set_guild_permissions(GUILD, [
        {"id": 72, "permissions": [{"id": CHAN, "type": PERM_CHANNEL, "permission": False}]},
    ])
    bot.cfg = SimpleNamespace(llm=SimpleNamespace(admin_user_ids=[]))
    bot.help_entries = {
        "poll": {"name": "poll", "description": "Poll", "category": "Fun", "usages": []},
        "report": {"name": "report", "description": "Report", "category": "Fun", "usages": []},
    }
    member = _member()
    here = SimpleNamespace(author=member, guild=member.guild, channel=SimpleNamespace(id=CHAN))
    elsewhere = SimpleNamespace(author=member, guild=member.guild, channel=SimpleNamespace(id=CHAN + 5))

    assert "poll" not in await bot._bridge_command_help(here, {"category": "Fun"})
    assert "poll" in await bot._bridge_command_help(elsewhere, {"category": "Fun"})
    assert "poll" not in await bot._bridge_command_help_inline(here, {})
    assert "poll" in await bot._bridge_command_help_inline(elsewhere, {})


async def test_a_failed_refresh_makes_the_bridge_refuse_and_retries():
    """PR 115 Greptile review: a refresh that fails after a good read keeps
    the listings but leaves the bridge closed until a read succeeds."""
    cache = _with_ping(_cache())
    cache.set_guild_permissions(GUILD, [])
    assert "pong" in await _run_bridge(cache)
    cache.mark_failed(GUILD)
    assert cache.is_loaded(GUILD) and not cache.is_current(GUILD)
    assert "aren't available" in await _run_bridge(cache)
    assert cache.needs_load(GUILD) is False
    assert cache.needs_load(GUILD, now=time.monotonic() + ca.RETRY_AFTER_SECONDS + 1) is True
    cache.set_guild_permissions(GUILD, [])
    assert cache.is_current(GUILD)
    assert "pong" in await _run_bridge(cache)

