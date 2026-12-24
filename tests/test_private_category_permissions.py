"""/private category and /private set_category check permission in their
callbacks: a server can widen a command's default permission in
Integrations, so the callback must not rely on it."""
from __future__ import annotations

import inspect
import re
from types import SimpleNamespace

import pytest

import app.discord_client as dc

BOT_ADMIN = 1001


def _bot():
    bot = object.__new__(dc.BBSBot)
    bot.cfg = SimpleNamespace(llm=SimpleNamespace(admin_user_ids=[BOT_ADMIN]))
    return bot


def _interaction(user_id=5, **perms):
    base = dict(administrator=False, manage_channels=False, manage_roles=False, manage_guild=False)
    base.update(perms)
    return SimpleNamespace(user=SimpleNamespace(id=user_id, guild_permissions=SimpleNamespace(**base)))


@pytest.mark.parametrize("interaction", [
    _interaction(user_id=BOT_ADMIN),
    _interaction(administrator=True),
    _interaction(manage_channels=True),
], ids=["bot admin", "Administrator", "Manage Channels"])
def test_allowed(interaction):
    assert dc.BBSBot._may_manage_private_category(_bot(), interaction) is True


@pytest.mark.parametrize("interaction", [
    _interaction(),
    _interaction(manage_roles=True),
    _interaction(manage_guild=True),
    SimpleNamespace(user=SimpleNamespace(id=6)),  # no guild permissions (a DM)
], ids=["no permission", "Manage Roles only", "Manage Server only", "no member"])
def test_refused(interaction):
    """Includes a member a server allowed through Integrations who has
    neither permission: Discord let them in, the callback does not."""
    assert dc.BBSBot._may_manage_private_category(_bot(), interaction) is False


def _callback_source(name: str) -> str:
    src = inspect.getsource(dc.BBSBot.setup_hook)
    start = src.index(f"async def {name}(")
    end = src.index("_add_help(", start)
    return src[start:end]


@pytest.mark.parametrize("name, storage_call", [
    ("set_private_category", "check_bot_permissions("),
    ("get_private_category", "self.storage.get_setting("),
])
def test_callback_checks_before_doing_anything(name, storage_call):
    body = _callback_source(name)
    check = body.index("self._may_manage_private_category(interaction)")
    assert check < body.index(storage_call)
    assert "Manage Channels" in body  # the refusal names the permission needed


def _help_entry(source: str, name: str) -> str:
    m = re.search(r'_add_help\(\s*name="' + re.escape(name) + r'",(.*?)\n\s*\)', source, re.S)
    assert m, name
    return m.group(1)


@pytest.mark.parametrize("name", ["private category", "private set_category"])
def test_help_entries_match_who_can_run_it(name):
    """Listed for Manage Channels holders, not only for bot admins."""
    import Scripts.generate_help_docs as gen

    for source in (inspect.getsource(dc.BBSBot.setup_hook), inspect.getsource(gen)):
        entry = _help_entry(source, name)
        assert "requires_manage_channels=True" in entry
        assert "requires_administrator" not in entry
        assert "requires_manage_roles" not in entry
