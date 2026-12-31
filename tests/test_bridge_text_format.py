"""Bridge reply text: code-fence safety and embed rendering."""
from datetime import datetime, timezone
from types import SimpleNamespace

import discord

from app.discord_client import BBSBot

_bot = SimpleNamespace()


def _sanitize(text, **kw):
    return BBSBot._sanitize_bridge_text(_bot, text, **kw)


def test_backtick_runs_cannot_close_the_relay_block():
    out = _sanitize("before ```\nafter ````` end")
    assert "```" not in out
    assert "before ˋˋˋ" in out and "ˋˋˋˋˋ end" in out


def test_single_backticks_are_kept():
    assert _sanitize("use `code` here") == "use `code` here"


def test_embed_timestamp_is_rendered_in_utc():
    embed = discord.Embed(title="News", description="Body")
    embed.timestamp = datetime(2026, 12, 31, 13, 5, tzinfo=timezone.utc)
    text = BBSBot._embed_to_text(_bot, embed)
    assert text.splitlines() == ["News", "Body", "Time: 2026-12-31 13:05 UTC"]


def test_embed_without_timestamp_has_no_time_line():
    text = BBSBot._embed_to_text(_bot, discord.Embed(title="T"))
    assert "Time:" not in text
