"""#112 follow-up: where a server turns the bot's commands off, nothing the
bot says in chat names one: fixed replies (the hush reply among them),
model replies outside the main chat path, and the model's command guidance."""

import re
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.command_access import PERM_CHANNEL, CommandAccessCache
from app.command_validator import get_command_awareness_prompt, strip_hidden_commands

GUILD = 1000
APP = 50
MEMBER = 7
CHAN = 900


def _cache(*names):
    c = CommandAccessCache()
    c.app_id = APP
    c.set_commands([SimpleNamespace(name=n, id=70 + i, default_member_permissions=None)
                    for i, n in enumerate(names)])
    c.set_guild_permissions(GUILD, [])
    return c


def _member(*, app_commands=True):
    perms = SimpleNamespace(value=0, administrator=False, use_application_commands=app_commands)
    guild = SimpleNamespace(id=GUILD)
    member = SimpleNamespace(id=MEMBER, guild=guild, roles=[SimpleNamespace(id=GUILD)],
                             guild_permissions=perms)
    guild.get_member = lambda _id: member
    return member


def _channel(app_commands=True):
    perms = SimpleNamespace(value=0, administrator=False, use_application_commands=app_commands)
    return SimpleNamespace(id=CHAN, permissions_for=lambda _m: perms)


def _bot(cache):
    from app.discord_client import BBSBot

    bot = BBSBot.__new__(BBSBot)
    bot.command_access = cache
    bot._command_access_loads = set()
    return bot


def _message(member, channel):
    return SimpleNamespace(id=1, author=member, guild=member.guild, channel=channel,
                           reply=AsyncMock(), add_reaction=AsyncMock())


# --- the text filter ----------------------------------------------------------

def test_strip_removes_command_lines_and_their_empty_lead_in():
    text = ("💾 **Draft Saved!**\n\nYour draft has been saved. You can:\n"
            "• `/report resume` - Continue\n• `/report abandon` - Delete\n\n"
            "Your draft will be kept.")
    out = strip_hidden_commands(text, {"report"})
    assert "/report" not in out and "You can:" not in out
    assert out.startswith("💾 **Draft Saved!**") and out.endswith("Your draft will be kept.")


def test_strip_keeps_a_lead_in_with_a_surviving_line():
    text = "Try these:\n• `/poll` - vote\n• `/report` - file"
    assert strip_hidden_commands(text, {"report"}) == "Try these:\n• `/poll` - vote"


def test_strip_leaves_text_alone_when_nothing_is_hidden_or_named():
    text = "Use /hush or say hush.\n\nThat's it:"
    assert strip_hidden_commands(text, set()) == text
    assert strip_hidden_commands("Just say hush.", {"hush"}) == "Just say hush."


def test_awareness_prompt_names_no_command_when_all_are_hidden():
    from app.command_validator import ADMIN_COMMANDS, MODERATOR_COMMANDS, USER_COMMANDS

    every = {c.split(" ", 1)[0] for c in ADMIN_COMMANDS | MODERATOR_COMMANDS | USER_COMMANDS}
    for kwargs in ({}, {"is_moderator": True}, {"is_admin": True}):
        text = get_command_awareness_prompt(hidden=every, **kwargs)
        assert not re.search(r"/[a-z]", text), text
        assert "No slash commands are available" in text


# --- the bot ------------------------------------------------------------------

@pytest.mark.asyncio
async def test_hush_reply_names_no_command_where_commands_are_off():
    from app.discord_client import BBSBot

    bot = _bot(_cache("hush", "report"))
    bot._hush_user_sessions = lambda *a: []
    bot.conversation_router = SimpleNamespace(get_key=lambda m: None)
    bot._remove_chatting_role = AsyncMock()
    member = _member()
    member.guild.fetch_member = AsyncMock(return_value=member)
    msg = _message(member, _channel(app_commands=False))

    await BBSBot._handle_hush_request(bot, msg)

    text = msg.reply.await_args.args[0]
    assert "/hush" not in text and "quiet" in text


@pytest.mark.asyncio
async def test_hush_reply_still_offers_the_command_where_it_works():
    from app.discord_client import BBSBot

    bot = _bot(_cache("hush", "report"))
    bot._hush_user_sessions = lambda *a: []
    bot.conversation_router = SimpleNamespace(get_key=lambda m: None)
    bot._remove_chatting_role = AsyncMock()
    member = _member()
    member.guild.fetch_member = AsyncMock(return_value=member)
    msg = _message(member, _channel())

    await BBSBot._handle_hush_request(bot, msg)

    assert "/hush" in msg.reply.await_args.args[0]


def test_one_command_turned_off_in_a_channel_is_dropped_alone():
    bot = _bot(_cache("hush", "poll"))
    bot.command_access.set_guild_permissions(GUILD, [
        {"id": 70, "permissions": [{"id": CHAN, "type": PERM_CHANNEL, "permission": False}]},
    ])
    msg = _message(_member(), _channel())
    out = bot._without_hidden_commands(msg, "Use `/hush`.\nOr `/poll`.")
    assert out == "Or `/poll`."


def test_direct_messages_and_check_failures_change_nothing():
    bot = _bot(_cache("hush"))
    dm = SimpleNamespace(id=1, guild=None, author=SimpleNamespace(id=MEMBER), channel=None)
    assert bot._without_hidden_commands(dm, "Use /hush") == "Use /hush"

    def boom(*_a):
        raise RuntimeError("no")

    bot._hidden_commands = boom
    msg = _message(_member(), _channel(app_commands=False))
    assert bot._without_hidden_commands(msg, "Use /hush") == "Use /hush"
