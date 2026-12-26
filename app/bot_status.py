"""Text for the bot's Discord status (its "Watching ..." activity), and when to send it.

A bot has one presence that every server it is in sees, and the chat count
spans every server, so the text never names a server or a brand.

Discord throttles presence updates, and discord.py's gateway rate limiter can
sleep inside ``change_presence``. ``BotStatusPublisher`` skips a send when the
text is unchanged, and limits changes that come from the chat path to one per
``min_interval`` seconds; the periodic cleanup loop catches up the count.
Sends are serialized, so the remembered text is the last one Discord got, and
``reset()`` wins over a send that was already in flight.
"""
from __future__ import annotations

import asyncio
import time
from typing import Awaitable, Callable, Optional

# Least time between two status changes started by chat messages.
CHAT_STATUS_MIN_INTERVAL = 15.0


def bot_status_text(active_chats: int) -> str:
    """The status text for ``active_chats`` chats active in the last 10 minutes."""
    if active_chats <= 0:
        return "for @mentions"
    if active_chats == 1:
        return "1 active chat"
    return f"{active_chats} active chats"


class BotStatusPublisher:
    """Sends a status text only when it changed, and throttles chat-path changes."""

    def __init__(self, min_interval: float = CHAT_STATUS_MIN_INTERVAL,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.min_interval = min_interval
        self._clock = clock
        self.last_text: Optional[str] = None
        self._last_sent_at: Optional[float] = None
        self._lock = asyncio.Lock()
        # Bumped by reset(); a send started before a reset records nothing.
        self._generation = 0

    def should_send(self, text: str, *, throttled: bool) -> bool:
        """True if ``text`` needs sending now."""
        if text == self.last_text:
            return False
        if (throttled and self._last_sent_at is not None
                and self._clock() - self._last_sent_at < self.min_interval):
            return False
        return True

    async def publish(self, text: str, send: Callable[[str], Awaitable[None]],
                      *, throttled: bool = False) -> bool:
        """Send ``text`` with ``send`` if needed; True if it was sent.

        Calls run one at a time. The text is remembered only after ``send``
        returns, so a failed send is retried on the next call, and only if no
        ``reset()`` happened meanwhile. Exceptions from ``send`` propagate.
        """
        async with self._lock:
            if not self.should_send(text, throttled=throttled):
                return False
            generation = self._generation
            await send(text)
            if generation == self._generation:
                self.last_text = text
                self._last_sent_at = self._clock()
            return True

    def reset(self) -> None:
        """Forget the last text, so the next call sends (after a reconnect).

        A send already in flight will not record its text.
        """
        self._generation += 1
        self.last_text = None
        self._last_sent_at = None
