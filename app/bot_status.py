"""Text for the bot's Discord status (its "Watching ..." activity).

A bot has one presence that every server it is in sees, and the chat count
spans every server, so the text never names a server or a brand.
"""
from __future__ import annotations


def bot_status_text(active_chats: int) -> str:
    """The status text for ``active_chats`` chats active in the last 10 minutes."""
    if active_chats <= 0:
        return "for @mentions"
    if active_chats == 1:
        return "1 active chat"
    return f"{active_chats} active chats"
