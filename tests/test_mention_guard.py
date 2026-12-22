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
from app.mention_guard import SAFE_AT, neutralize_mass_mentions

# The guard is installed for the whole run by a session fixture in
# tests/conftest.py, not at import time here (ops #175).


def _parse(params):
    if params.payload is not None:
        return params.payload
    part = next(p for p in params.multipart if p["name"] == "payload_json")
    return json.loads(part["value"])


# --- text neutralization -------------------------------------------------

@pytest.mark.parametrize("raw", [
    "@everyone", "@here", "hi @everyone!", "@EVERYONE", "@Here now",
    "@here\n@everyone", "(@everyone)", "**@here**", "@here's the news",
])
def test_neutralize_breaks_mass_mentions(raw):
    out = neutralize_mass_mentions(raw)
    assert "@everyone" not in out.lower()
    assert "@here" not in out.lower()
    assert len(out) == len(raw)
    assert out.replace(SAFE_AT, "@") == raw


@pytest.mark.parametrize("text", [
    "https://www.youtube.com/@HereTV",
    "https://medium.com/@heretic",
    "bob@hereford.co.uk",
    "mail me at team@everyone.example",
    "see https://x.com/@here",
    "@heretic", "@everyoneelse",
    # Left alone on purpose: not a mention to Discord either, and the text
    # rewrite is cosmetic (allowed_mentions is the control) (ops #175).
    "@everyone_x", "@here_",
    # "@" inside a link after a separator the lookbehind does not list.
    "https://example.com/search?q=@here",
    "https://example.com/page#@everyone",
    "https://example.com/a-@here",
    "http://example.com/?x=1&y=@everyone",
])
def test_links_emails_and_longer_words_untouched(text):
    assert neutralize_mass_mentions(text) == text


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
    # Scans every loaded discord.* module, so a builder a future discord.py
    # imports somewhere new is caught here.
    assert mention_guard.unpatched_references() == []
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
    assert payload["content"] == f"hey {SAFE_AT}everyone"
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


def test_webhook_avatar_url_not_rewritten():
    with discord.webhook.async_.handle_message_parameters(
        content="ok", avatar_url="https://cdn.example.com/@everyone/avatar.png",
    ) as params:
        payload = _parse(params)
    assert payload["avatar_url"] == "https://cdn.example.com/@everyone/avatar.png"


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


# --- review follow-ups ---------------------------------------------------

def test_full_length_message_stays_within_limit():
    content = ("@here " * 400)[:2000]
    assert len(content) == 2000
    with discord.http.handle_message_parameters(content=content) as params:
        payload = _parse(params)
    assert len(payload["content"]) == 2000
    assert "@here" not in payload["content"]


def test_embed_lengths_unchanged():
    embed = discord.Embed(title=("@here" * 52)[:256], description="@everyone " * 409)
    embed.add_field(name="f", value=("@here " * 200)[:1024])
    with discord.http.handle_message_parameters(embed=embed) as params:
        e = _parse(params)["embeds"][0]
    assert len(e["title"]) == 256
    assert len(e["fields"][0]["value"]) == 1024
    assert len(e["description"]) == len("@everyone " * 409)


def test_select_option_value_kept_but_label_and_field_value_rewritten():
    view = discord.ui.View()
    view.add_item(discord.ui.Select(custom_id="s", options=[
        discord.SelectOption(label="@here label", value="@here"),
    ]))
    embed = discord.Embed().add_field(name="n", value="@here")
    with discord.http.handle_message_parameters(content="x", view=view, embed=embed) as params:
        payload = _parse(params)
    option = payload["components"][0]["components"][0]["options"][0]
    assert option["value"] == "@here"
    assert option["label"] == f"{SAFE_AT}here label"
    assert payload["embeds"][0]["fields"][0]["value"] == f"{SAFE_AT}here"


def test_log_names_the_scope_and_flags_explicit_everyone(caplog):
    from app import cost_audit
    with cost_audit.usage_scope(scope_id=11, channel_id=22, user_id=33, feature="chat"):
        with caplog.at_level("WARNING", logger="app.mention_guard"):
            with discord.http.handle_message_parameters(
                content="hi", allowed_mentions=discord.AllowedMentions(everyone=True),
            ):
                pass
    messages = [r.getMessage() for r in caplog.records]
    assert any("blocked a message that allowed" in m and "guild=11 channel=22 user=33" in m
               for m in messages)


def test_guard_failure_still_hardens_allowed_mentions(monkeypatch, caplog):
    def boom(*_a, **_k):
        raise ValueError("boom")
    monkeypatch.setattr(mention_guard, "_neutralize_tree", boom)
    with caplog.at_level("ERROR", logger="app.mention_guard"):
        with discord.http.handle_message_parameters(
            content="@everyone", allowed_mentions=discord.AllowedMentions(everyone=True),
        ) as params:
            payload = _parse(params)
    assert "everyone" not in payload["allowed_mentions"]["parse"]
    assert any("Mention guard failed" in r.getMessage() for r in caplog.records)


async def test_message_edit_end_to_end():
    captured = {}

    async def fake_edit_message(channel_id, message_id, *, params):
        captured["payload"] = params.payload
        raise RuntimeError("stop")

    state = MagicMock()
    state.allowed_mentions = None
    state.http.edit_message = AsyncMock(side_effect=fake_edit_message)
    channel = discord.PartialMessageable(state=state, id=1)
    msg = discord.PartialMessage(channel=channel, id=2)
    with pytest.raises(RuntimeError):
        await msg.edit(content="@everyone edited",
                       allowed_mentions=discord.AllowedMentions(everyone=True))
    payload = captured["payload"]
    assert "@everyone" not in payload["content"]
    assert "everyone" not in payload["allowed_mentions"]["parse"]


async def test_webhook_send_end_to_end():
    captured = {}

    async def fake_execute(*args, **kwargs):
        captured["payload"] = kwargs.get("payload")
        raise RuntimeError("stop")

    adapter = MagicMock()
    adapter.execute_webhook = AsyncMock(side_effect=fake_execute)
    token = discord.webhook.async_.async_context.set(adapter)
    try:
        hook = discord.Webhook.partial(1, "token", session=MagicMock())
        with pytest.raises(RuntimeError):
            await hook.send("@here from a webhook")
    finally:
        discord.webhook.async_.async_context.reset(token)
    payload = captured["payload"]
    assert "@here" not in payload["content"]
    assert payload["allowed_mentions"]["parse"] == ["users"]


# --- ops #175 follow-ups ---------------------------------------------------

def test_text_after_a_link_is_still_neutralized():
    out = neutralize_mass_mentions("https://example.com/?q=@here then @everyone")
    assert out == f"https://example.com/?q=@here then {SAFE_AT}everyone"


def test_install_fixture_ran():
    # Installed by the session fixture in conftest.py, whatever runs first.
    assert mention_guard.is_installed()


def test_role_pings_by_parse_are_stripped():
    with discord.http.handle_message_parameters(
        content="<@&5> hello",
        allowed_mentions=discord.AllowedMentions(everyone=False, roles=True, users=True),
    ) as params:
        payload = _parse(params)
    assert payload["allowed_mentions"]["parse"] == ["users"]


def test_explicit_role_id_list_still_allowed():
    with discord.http.handle_message_parameters(
        content="<@&5> hello",
        allowed_mentions=discord.AllowedMentions(everyone=False, roles=[discord.Object(5)]),
    ) as params:
        payload = _parse(params)
    am = payload["allowed_mentions"]
    assert am["roles"] == [5]
    assert "roles" not in am.get("parse", [])


def test_role_pings_logged_as_blocked(caplog):
    with caplog.at_level("WARNING", logger="app.mention_guard"):
        with discord.http.handle_message_parameters(
            content="hi", allowed_mentions=discord.AllowedMentions(everyone=False, roles=True),
        ):
            pass
    assert any("blocked a message that allowed" in r.getMessage() for r in caplog.records)


def test_interaction_without_a_client_default_gets_users_only():
    # No previous_allowed_mentions (no client default) and no per-call
    # setting: the guard still adds a safe allowed_mentions.
    params = discord.interactions.interaction_message_response_params(
        type=4, content="@here hi", previous_allowed_mentions=None,
    )
    data = _parse(params)["data"]
    assert data["allowed_mentions"]["parse"] == ["users"]
    assert "@here" not in data["content"]


@pytest.mark.parametrize("key", ["url", "avatar_url"])
def test_skip_keys_matter(key, monkeypatch):
    # A value the text rule would change if the key were not skipped.
    value = "@everyone"
    payload = {"content": "x", key: value}
    mention_guard.harden_payload(payload)
    assert payload[key] == value
    monkeypatch.setattr(mention_guard, "_SKIP_KEYS", mention_guard._SKIP_KEYS - {key})
    payload = {"content": "x", key: value}
    mention_guard.harden_payload(payload)
    assert payload[key] != value


def test_flags_only_edit_gets_no_allowed_mentions():
    with discord.http.handle_message_parameters(
        flags=discord.MessageFlags(suppress_embeds=True),
    ) as params:
        payload = _parse(params)
    assert "allowed_mentions" not in payload
    assert payload["flags"] == 4
