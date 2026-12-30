"""A bare "ping" addressed to the bot is answered "pong" with no model call."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.discord_client import _is_bare_ping
from tests.test_discord_client_regressions import DummyChannel, make_bot


class SendingChannel(DummyChannel):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.send = AsyncMock()


@pytest.mark.parametrize(
    "content",
    ["<@999> ping", "<@!999> ping", "ping <@999>", "<@999>   PING!", "<@999> Ping?", "ping", " ping. "],
)
def test_is_bare_ping_accepts_only_ping(content):
    assert _is_bare_ping(content, 999)


@pytest.mark.parametrize(
    "content",
    ["<@999> ping me later", "<@999> pinging", "<@999> what is ping", "<@999> pong", "<@123> ping", "", "<@999>"],
)
def test_is_bare_ping_rejects_other_text(content):
    assert not _is_bare_ping(content, 999)


def test_is_bare_ping_needs_a_bot_id():
    assert not _is_bare_ping("ping", 0)


def _message(content, *, author_id=555, bot=False, mentions=(), guild=None):
    return SimpleNamespace(
        author=SimpleNamespace(id=author_id, bot=bot, name="u", display_name="u"),
        mentions=list(mentions),
        guild=guild,
        channel=SendingChannel(),
        content=content,
    )


def _no_model(bot):
    # Any step past the shortcut would reach these; they must not run.
    bot._extract_mentioned_personalities = AsyncMock(side_effect=AssertionError("model path reached"))
    bot._record_and_detect_spam = AsyncMock(return_value=False)
    bot._spawn_suspicious_check = lambda message: None


@pytest.mark.asyncio
async def test_mention_ping_from_allowlisted_bot_gets_pong():
    bot = make_bot()
    _no_model(bot)
    message = _message("<@999> ping", author_id=123, bot=True, mentions=[SimpleNamespace(id=999)], guild=SimpleNamespace(id=42))

    await bot.on_message(message)

    message.channel.send.assert_awaited_once()
    assert message.channel.send.await_args.args == ("pong",)


@pytest.mark.asyncio
async def test_dm_ping_gets_pong():
    bot = make_bot()
    _no_model(bot)
    message = _message("ping")

    await bot.on_message(message)

    message.channel.send.assert_awaited_once()
    assert message.channel.send.await_args.args == ("pong",)


@pytest.mark.asyncio
async def test_unaddressed_ping_in_a_server_is_not_answered():
    bot = make_bot()
    bot._record_and_detect_spam = AsyncMock(return_value=False)
    bot._spawn_suspicious_check = lambda message: None
    bot.is_channel_excluded = None
    message = _message("ping", guild=SimpleNamespace(id=42))
    # Stop right after the shortcut would have run.
    bot.storage.is_channel_excluded = AsyncMock(side_effect=RuntimeError("stop"))
    bot.llm_client = None

    await bot.on_message(message)

    message.channel.send.assert_not_awaited()


@pytest.mark.asyncio
async def test_ping_from_bot_outside_allowlist_is_ignored():
    bot = make_bot()
    _no_model(bot)
    message = _message("<@999> ping", author_id=4242, bot=True, mentions=[SimpleNamespace(id=999)], guild=SimpleNamespace(id=42))

    await bot.on_message(message)

    message.channel.send.assert_not_awaited()


@pytest.mark.asyncio
async def test_ping_with_an_attachment_is_not_answered_pong():
    bot = make_bot()
    bot._record_and_detect_spam = AsyncMock(return_value=False)
    bot._spawn_suspicious_check = lambda message: None
    message = _message("ping")
    message.attachments = [SimpleNamespace(filename="notes.txt")]
    # Stop where the normal chat path starts.
    bot.storage.is_channel_excluded = AsyncMock(side_effect=RuntimeError("stop"))
    bot._extract_mentioned_personalities = AsyncMock(side_effect=RuntimeError("stop"))

    # Past the shortcut the chat path needs more setup; stopping there is fine.
    try:
        await bot.on_message(message)
    except Exception:
        pass

    assert ("pong",) not in [c.args for c in message.channel.send.await_args_list]


@pytest.mark.asyncio
async def test_ping_that_anti_spam_removed_is_not_answered():
    bot = make_bot()
    bot._record_and_detect_spam = AsyncMock(return_value=True)
    bot._spawn_suspicious_check = lambda message: None
    message = _message("ping")
    bot.storage.is_channel_excluded = AsyncMock(side_effect=RuntimeError("stop"))
    bot._extract_mentioned_personalities = AsyncMock(side_effect=RuntimeError("stop"))

    # Past the shortcut the chat path needs more setup; stopping there is fine.
    try:
        await bot.on_message(message)
    except Exception:
        pass

    assert ("pong",) not in [c.args for c in message.channel.send.await_args_list]
