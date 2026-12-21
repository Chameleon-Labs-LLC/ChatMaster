"""The bot must never ping @everyone or @here (ops #174)."""

import io
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import discord.abc
import discord.channel
import discord.http
import discord.interactions
import discord.message
import discord.webhook.async_
import discord.webhook.sync
import pytest

from app import mention_guard
from app.mention_guard import ZWSP, neutralize_mass_mentions

mention_guard.install()


def _parse(params):
    if params.payload is not None:
        return params.payload
    part = next(p for p in params.multipart if p["name"] == "payload_json")
    return json.loads(part["value"])


# --- text neutralization -------------------------------------------------

@pytest.mark.parametrize("raw", [
    "@everyone", "@here", "hi @everyone!", "@EVERYONE", "@Here now",
    "x@everyone", "@everyonefoo", "@here\n@everyone",
])
def test_neutralize_breaks_mass_mentions(raw):
    out = neutralize_mass_mentions(raw)
    assert "@everyone" not in out.lower()
    assert "@here" not in out.lower()
    # Reads the same once the zero-width space is removed.
    assert out.replace(ZWSP, "") == raw


def test_neutralize_leaves_other_text_alone():
    text = "<@123456789012345678> said hi to <@&987654321098765432> at user@example.com"
    assert neutralize_mass_mentions(text) == text
    assert neutralize_mass_mentions(None) is None
    assert neutralize_mass_mentions(5) == 5


def test_neutralize_is_idempotent():
    once = neutralize_mass_mentions("@everyone @here")
    assert neutralize_mass_mentions(once) == once


# --- installation --------------------------------------------------------

def test_install_patches_every_module_reference():
    assert mention_guard.is_installed()
    for mod in (discord.http, discord.abc, discord.message, discord.channel,
                discord.webhook.async_, discord.webhook.sync):
        assert getattr(mod.handle_message_parameters, "__chatmaster_mention_guard__", False), mod
    assert getattr(discord.interactions.interaction_message_response_params,
                   "__chatmaster_mention_guard__", False)


def test_install_is_idempotent():
    before = discord.abc.handle_message_parameters
    mention_guard.install()
    assert discord.abc.handle_message_parameters is before


def test_client_default_blocks_everyone_and_roles():
    am = mention_guard.SAFE_ALLOWED_MENTIONS.to_dict()
    assert "everyone" not in am["parse"]
    assert "roles" not in am["parse"]
    assert "users" in am["parse"]


# --- payload builders ----------------------------------------------------

def test_content_and_embed_text_neutralized():
    embed = discord.Embed(title="@here title", description="ping @everyone")
    embed.add_field(name="@everyone", value="@here")
    embed.set_footer(text="@everyone")
    embed.set_author(name="@here")
    with discord.http.handle_message_parameters(content="hey @everyone", embed=embed) as params:
        payload = _parse(params)
    blob = json.dumps(payload)
    assert "@everyone" not in blob and "@here" not in blob
    assert payload["content"] == f"hey @{ZWSP}everyone"
    # The caller's embed object is untouched.
    assert embed.description == "ping @everyone"


def test_explicit_everyone_true_is_overridden():
    with discord.abc.handle_message_parameters(
        content="@everyone",
        allowed_mentions=discord.AllowedMentions(everyone=True),
    ) as params:
        payload = _parse(params)
    assert "everyone" not in payload["allowed_mentions"]["parse"]


def test_merge_with_client_default_keeps_everyone_off():
    with discord.message.handle_message_parameters(
        content="x",
        allowed_mentions=discord.AllowedMentions(users=[SimpleNamespace(id=1)]),
        previous_allowed_mentions=mention_guard.SAFE_ALLOWED_MENTIONS,
    ) as params:
        payload = _parse(params)
    am = payload["allowed_mentions"]
    assert "everyone" not in am.get("parse", [])
    assert "roles" not in am.get("parse", [])


def test_missing_allowed_mentions_gets_users_only():
    # A bare webhook (no client state) sends no allowed_mentions, which
    # Discord reads as "parse everything".
    with discord.webhook.async_.handle_message_parameters(content="hello") as params:
        payload = _parse(params)
    assert payload["allowed_mentions"]["parse"] == ["users"]


def test_multipart_payload_hardened():
    file = discord.File(io.BytesIO(b"data"), filename="a.txt")
    with discord.http.handle_message_parameters(
        content="@here with file",
        file=file,
        allowed_mentions=discord.AllowedMentions(everyone=True),
    ) as params:
        assert params.payload is None
        payload = _parse(params)
    assert "@here" not in payload["content"]
    assert "everyone" not in payload["allowed_mentions"]["parse"]
    assert payload["attachments"][0]["filename"] == "a.txt"


def test_thread_starter_message_hardened():
    with discord.channel.handle_message_parameters(
        content="@everyone look",
        allowed_mentions=discord.AllowedMentions(everyone=True),
        channel_payload={"name": "@here thread", "type": 11},
    ) as params:
        payload = _parse(params)
    assert "@everyone" not in payload["message"]["content"]
    assert "@here" not in payload["name"]
    assert "everyone" not in payload["message"]["allowed_mentions"]["parse"]
    assert payload["type"] == 11


def test_interaction_response_hardened():
    params = discord.interactions.interaction_message_response_params(
        type=4,
        content="@everyone hi",
        embed=discord.Embed(description="@here"),
        allowed_mentions=discord.AllowedMentions(everyone=True),
    )
    payload = _parse(params)
    data = payload["data"]
    assert "@everyone" not in data["content"]
    assert "@here" not in data["embeds"][0]["description"]
    assert "everyone" not in data["allowed_mentions"]["parse"]
    assert payload["type"] == 4


def test_urls_and_ids_not_rewritten():
    embed = discord.Embed(description="ok", url="https://example.com/@everyone")
    with discord.http.handle_message_parameters(content="ok", embed=embed) as params:
        payload = _parse(params)
    assert payload["embeds"][0]["url"] == "https://example.com/@everyone"


def test_neutralizing_logs_a_warning(caplog):
    with caplog.at_level("WARNING", logger="app.mention_guard"):
        with discord.http.handle_message_parameters(content="@everyone"):
            pass
    assert any("Mention guard" in r.getMessage() for r in caplog.records)


# --- end to end through Messageable.send ---------------------------------

async def test_channel_send_end_to_end():
    captured = {}

    async def fake_send_message(channel_id, *, params):
        captured["payload"] = params.payload
        raise RuntimeError("stop before building a Message")

    state = MagicMock()
    state.allowed_mentions = None  # worst case: no client default at all
    state.http.send_message = AsyncMock(side_effect=fake_send_message)

    class FakeChannel(discord.abc.Messageable):
        _state = state

        async def _get_channel(self):
            return SimpleNamespace(id=42)

    with pytest.raises(RuntimeError):
        await FakeChannel().send("@everyone free nitro",
                                 allowed_mentions=discord.AllowedMentions(everyone=True))
    payload = captured["payload"]
    assert "@everyone" not in payload["content"]
    assert "everyone" not in payload["allowed_mentions"]["parse"]
