"""The bot's Discord status: text that names no server, sent only when it changes."""
import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.bot_status import BotStatusPublisher, bot_status_text
from app.discord_client import BBSBot


def test_idle_status():
    assert bot_status_text(0) == "for @mentions"


def test_negative_count_reads_as_idle():
    assert bot_status_text(-1) == "for @mentions"


def test_one_chat():
    assert bot_status_text(1) == "1 active chat"


def test_many_chats():
    assert bot_status_text(3) == "3 active chats"


def test_no_server_name_in_any_status():
    for n in (0, 1, 2, 50):
        assert "Chameleon Labs" not in bot_status_text(n)


# --- BotStatusPublisher: skip unchanged text, throttle chat-path changes ---

class _Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def _publisher():
    clock = _Clock()
    sent: list[str] = []

    async def send(text):
        sent.append(text)

    return BotStatusPublisher(min_interval=15.0, clock=clock), clock, sent, send


async def test_same_text_twice_sends_once():
    pub, clock, sent, send = _publisher()
    assert await pub.publish(bot_status_text(2), send)
    clock.t += 600
    assert not await pub.publish(bot_status_text(2), send)
    assert not await pub.publish(bot_status_text(2), send, throttled=True)
    assert sent == ["2 active chats"]


async def test_two_chat_changes_within_interval_send_once():
    pub, clock, sent, send = _publisher()
    assert await pub.publish(bot_status_text(1), send, throttled=True)
    clock.t += 5
    assert not await pub.publish(bot_status_text(2), send, throttled=True)
    assert sent == ["1 active chat"]
    clock.t += 11  # 16 s after the first send
    assert await pub.publish(bot_status_text(2), send, throttled=True)
    assert sent == ["1 active chat", "2 active chats"]


async def test_unthrottled_change_is_not_held_back():
    pub, clock, sent, send = _publisher()
    await pub.publish(bot_status_text(1), send, throttled=True)
    clock.t += 1
    assert await pub.publish(bot_status_text(0), send)
    assert sent == ["1 active chat", "for @mentions"]


async def test_failed_send_is_retried_next_time():
    pub, clock, sent, send = _publisher()
    calls = []

    async def failing(text):
        calls.append(text)
        raise ConnectionError("gateway closed")

    with pytest.raises(ConnectionError):
        await pub.publish(bot_status_text(1), failing, throttled=True)
    assert pub.last_text is None
    # No interval applies after a failed send.
    assert await pub.publish(bot_status_text(1), send, throttled=True)
    assert calls == ["1 active chat"]
    assert sent == ["1 active chat"]


async def test_reset_sends_same_text_again():
    pub, clock, sent, send = _publisher()
    await pub.publish(bot_status_text(0), send)
    pub.reset()
    assert await pub.publish(bot_status_text(0), send)
    assert sent == ["for @mentions", "for @mentions"]


# --- BBSBot wiring: the chat path never awaits change_presence ---

def _bot(active_sessions: int):
    bot = object.__new__(BBSBot)
    now = time.monotonic()
    bot._sessions = {i: SimpleNamespace(last_active=now) for i in range(active_sessions)}
    bot._bot_status = BotStatusPublisher()
    bot._bot_status_task = None
    bot._connection_error_logged = False
    bot.is_ready = lambda: True
    bot.change_presence = AsyncMock()
    return bot


async def test_update_twice_with_same_count_calls_discord_once(monkeypatch):
    bot = _bot(2)
    monkeypatch.setattr(BBSBot, "ws", SimpleNamespace(socket=object()), raising=False)
    await bot._update_bot_status()
    await bot._update_bot_status()
    assert bot.change_presence.await_count == 1
    assert bot.change_presence.await_args.kwargs["activity"].name == "2 active chats"


async def test_failed_presence_change_is_retried(monkeypatch):
    bot = _bot(1)
    monkeypatch.setattr(BBSBot, "ws", SimpleNamespace(socket=object()), raising=False)
    bot.change_presence = AsyncMock(side_effect=[ConnectionError("closed"), None])
    await bot._update_bot_status(throttled=True)
    await bot._update_bot_status(throttled=True)
    assert bot.change_presence.await_count == 2


async def test_schedule_runs_one_update_at_a_time():
    bot = _bot(1)
    gate = asyncio.Event()
    calls = []

    async def slow_update(*, throttled=False):
        calls.append(throttled)
        await gate.wait()

    bot._update_bot_status = slow_update
    bot._schedule_bot_status_update()
    bot._schedule_bot_status_update()
    await asyncio.sleep(0)
    gate.set()
    await bot._bot_status_task
    assert calls == [True]
