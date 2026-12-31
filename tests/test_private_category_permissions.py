"""/private category, set_category and transfer check permission in their
callbacks: a server can widen a command's default permission in
Integrations, so the callback must not rely on it."""
from __future__ import annotations

import inspect
import re
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import app.discord_client as dc

BOT_ADMIN = 1001
COMMANDS = sorted(dc.PRIVATE_AREA_MANAGE_COMMANDS)


def _bot(emulation=None):
    bot = object.__new__(dc.BBSBot)
    bot.cfg = SimpleNamespace(llm=SimpleNamespace(admin_user_ids=[BOT_ADMIN]))
    bot.emulation_state = emulation or {}
    return bot


def _user(user_id=5, **perms):
    base = dict(administrator=False, manage_channels=False, manage_roles=False, manage_guild=False)
    base.update(perms)
    return SimpleNamespace(id=user_id, guild_permissions=SimpleNamespace(**base))


def _interaction(user):
    return SimpleNamespace(user=user, response=SimpleNamespace(send_message=AsyncMock()))


ALLOWED = [_user(user_id=BOT_ADMIN), _user(administrator=True), _user(manage_channels=True)]
ALLOWED_IDS = ["bot admin", "Administrator", "Manage Channels"]
REFUSED = [_user(), _user(manage_roles=True), _user(manage_guild=True), SimpleNamespace(id=6)]
REFUSED_IDS = ["no permission", "Manage Roles only", "Manage Server only", "no member"]


@pytest.mark.parametrize("user", ALLOWED, ids=ALLOWED_IDS)
async def test_allowed_users_are_not_refused(user):
    interaction = _interaction(user)
    assert await dc.BBSBot._refuse_unless_private_manager(_bot(), interaction, "x") is False
    interaction.response.send_message.assert_not_awaited()


@pytest.mark.parametrize("user", REFUSED, ids=REFUSED_IDS)
async def test_other_users_are_refused_with_the_permission_named(user):
    """Includes a member a server allowed through Integrations who has
    neither permission: Discord let them in, the callback does not."""
    interaction = _interaction(user)
    refused = await dc.BBSBot._refuse_unless_private_manager(_bot(), interaction, "set the private category")
    assert refused is True
    text = interaction.response.send_message.await_args.args[0]
    assert "Manage Channels" in text and "set the private category" in text
    assert interaction.response.send_message.await_args.kwargs["ephemeral"] is True


def test_emulating_a_plain_user_is_refused():
    bot = _bot(emulation={BOT_ADMIN: {"mode": "user", "guild_id": None}})
    assert dc.BBSBot._user_may_manage_private_area(bot, _user(user_id=BOT_ADMIN)) is False


def test_emulating_a_moderator_is_allowed():
    bot = _bot(emulation={BOT_ADMIN: {"mode": "moderator", "guild_id": None}})
    assert dc.BBSBot._user_may_manage_private_area(bot, _user(user_id=BOT_ADMIN)) is True


def _callback_source(name: str) -> str:
    src = inspect.getsource(dc.BBSBot.setup_hook)
    start = src.index(f"async def {name}(")
    end = src.index("_add_help(", start)
    return src[start:end]


@pytest.mark.parametrize("name, action, first_effect", [
    ("set_private_category", "set the private category", "check_bot_permissions("),
    ("get_private_category", "view the private category", "self.storage.get_setting("),
    ("reclaim", "transfer a private channel", "check_bot_permissions("),
])
def test_each_callback_refuses_and_returns_before_doing_anything(name, action, first_effect):
    body = _callback_source(name)
    guard = f'if await self._refuse_unless_private_manager(interaction, "{action}"):\n                return\n'
    assert guard in body
    assert body.index(guard) < body.index(first_effect)


def _help_entry(source: str, name: str) -> str:
    m = re.search(r'_add_help\(\s*name="' + re.escape(name) + r'",(.*?)\n\s*\)(?!,)', source, re.S)
    assert m, name
    return m.group(1)


@pytest.mark.parametrize("name", COMMANDS)
def test_help_entries_carry_manage_channels_only(name):
    import Scripts.generate_help_docs as gen

    for source in (inspect.getsource(dc.BBSBot.setup_hook), inspect.getsource(gen)):
        entry = _help_entry(source, name)
        assert "requires_manage_channels=True" in entry
        assert "requires_administrator" not in entry
        assert "requires_manage_roles" not in entry


@pytest.mark.parametrize("user, listed", [
    (ALLOWED[0], True), (ALLOWED[1], True), (ALLOWED[2], True), (REFUSED[1], False), (REFUSED[0], False),
], ids=["bot admin", "Administrator", "Manage Channels", "Manage Roles only", "no permission"])
@pytest.mark.parametrize("name", COMMANDS)
def test_help_lists_them_for_exactly_who_may_run_them(name, user, listed):
    """The real /help filter uses the same rule as the callbacks."""
    entry = {"name": name, "requires_guild": True, "requires_manage_channels": True}
    visible = dc.BBSBot._entry_visible_for_user(_bot(), entry, user=user, guild=object())
    assert visible is listed


# ── /private transfer acts only on the bot's private channels ────────

def _channel(cid, guild_id, hidden=True):
    return SimpleNamespace(
        id=cid, guild=SimpleNamespace(id=guild_id), mention=f"<#{cid}>",
        permissions_for=lambda role: SimpleNamespace(view_channel=not hidden),
    )


def _bot_with_owners(owners):
    bot = _bot()

    async def get_private_owner(channel_id):
        return owners.get(channel_id)

    bot.storage = SimpleNamespace(get_private_owner=get_private_owner)
    return bot


GUILD = SimpleNamespace(id=77, default_role=object())


async def test_a_recorded_private_channel_of_this_server_may_be_transferred():
    bot = _bot_with_owners({10: 5})
    assert await dc.BBSBot._is_private_channel_of(bot, GUILD, _channel(10, 77)) is True


async def test_a_public_channel_is_refused():
    bot = _bot_with_owners({10: 5})
    assert await dc.BBSBot._is_private_channel_of(bot, GUILD, _channel(11, 77)) is False


async def test_a_recorded_channel_everyone_can_see_is_refused():
    """A row an older version wrote for a public channel is not enough."""
    bot = _bot_with_owners({13: 5})
    assert await dc.BBSBot._is_private_channel_of(bot, GUILD, _channel(13, 77, hidden=False)) is False


async def test_another_servers_channel_is_refused_even_if_recorded():
    bot = _bot_with_owners({12: 5})
    assert await dc.BBSBot._is_private_channel_of(bot, GUILD, _channel(12, 88)) is False


def test_transfer_checks_the_channel_before_changing_anything():
    body = _callback_source("reclaim")
    check = body.index("if not await self._is_private_channel_of(guild, channel):")
    assert check < body.index("channel.set_permissions(")
    assert check < body.index("self.storage.record_private_channel(")


@pytest.mark.parametrize("state, allowed", [
    ({"mode": "specific_user", "emulated_is_moderator": True, "emulated_may_manage_private": False}, False),
    ({"mode": "specific_user", "emulated_is_moderator": True, "emulated_may_manage_private": True}, True),
    ({"mode": "specific_user", "emulated_is_moderator": True}, False),  # older state: admin flag only
], ids=["Manage Roles-only target", "Manage Channels target", "state without the flag"])
def test_emulating_a_member_gets_that_members_answer(state, allowed):
    bot = _bot(emulation={BOT_ADMIN: {**state, "guild_id": None}})
    assert dc.BBSBot._user_may_manage_private_area(bot, _user(user_id=BOT_ADMIN)) is allowed
