"""ANSI playback by editing one message (ops #198).

The parser is checked directly; /bbs ansi_play is harvested by running
BBSBot.setup_hook on a bare bot with a recording command tree (as in
tests/test_cost_commands.py) and called with a fake interaction.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
from discord import app_commands

from app import ansi_player
from app.ansi_player import analyze, decode_cp437, framed, report_text, strip_sauce

ESC = "\x1b"


def _bytes(text: str) -> bytes:
    return text.encode("cp437")


# ---- parser -------------------------------------------------------------

def test_clear_screen_and_home_split_frames():
    data = _bytes(f"{ESC}[2J{ESC}[31mone{ESC}[H{ESC}[32mtwo{ESC}[2J{ESC}[1;34mthree")
    report = analyze(data)
    assert report.blockers == []
    assert len(report.frames) == 3
    assert "one" in report.frames[0] and "two" in report.frames[1] and "three" in report.frames[2]
    assert "\x1b[0;31m" in report.frames[0]
    assert "\x1b[0;1;34m" in report.frames[2]


def test_a_still_picture_is_one_frame():
    report = analyze(_bytes(f"{ESC}[33mhello\r\nworld"))
    assert len(report.frames) == 1
    assert not report.animated


def test_cp437_glyphs_and_sauce_are_handled():
    assert decode_cp437(bytes([0xDB, 0xB0, 0x01])) == "█░☺"
    body = _bytes("art")
    sauce = b"SAUCE00" + b" " * (128 - 7)
    sauce = bytearray(sauce)
    sauce[94] = 1  # DataType character
    sauce[96:98] = (40).to_bytes(2, "little")  # TInfo1: width
    stripped, width = strip_sauce(body + b"\x1a" + bytes(sauce))
    assert stripped == body
    assert width == 40


def test_wide_lines_and_unsupported_colours_warn():
    wide = "x" * 70
    report = analyze(_bytes(f"{ESC}[91m{wide}{ESC}[5mz{ESC}[38;5;200mq"))
    text = " ".join(report.warnings)
    assert report.blockers == []
    assert "phone" in text.lower() or str(ansi_player.MOBILE_WIDTH) in text
    assert report.warnings, report


def test_frames_faster_than_one_a_second_are_blocked():
    report = analyze(_bytes(f"a{ESC}[2Jb"), 0.5)
    assert any("image" in b for b in report.blockers)


def test_a_frame_over_the_message_limit_is_blocked():
    rows = "\r\n".join(f"{ESC}[3{i % 8}m" + "#" * 79 for i in range(40))
    report = analyze(_bytes(rows))
    assert any("2000" in b or "2,000" in b for b in report.blockers)


def test_empty_and_oversized_files_are_blocked():
    assert analyze(b"").blockers
    assert analyze(b"x" * (ansi_player.MAX_FILE_BYTES + 1)).blockers


def test_framed_output_fits_and_report_mentions_frames():
    report = analyze(_bytes(f"one{ESC}[2Jtwo"))
    for frame in report.frames:
        assert len(framed(frame)) <= ansi_player.DISCORD_MESSAGE_LIMIT
        assert framed(frame).startswith("```ansi\n")
    assert "2" in report_text(report, 1.0)


# ---- council round one (PR 167) ------------------------------------------

def test_a_hostile_file_stays_small_and_fast():
    """Huge SAUCE width, far cursor moves and a flood of frames are capped
    before anything is allocated (finding 1)."""
    import time
    body = _bytes(f"{ESC}[200;65535Hx" + f"{ESC}[H" * 150_000)
    sauce = bytearray(b"SAUCE00" + b" " * 121)
    sauce[94] = 1
    sauce[96:98] = (65535).to_bytes(2, "little")
    start = time.monotonic()
    report = analyze(body + bytes(sauce))
    assert time.monotonic() - start < 5.0
    assert report.width == ansi_player.MAX_WIDTH
    assert len(report.frames) <= ansi_player.MAX_FRAMES + 1
    assert any(str(ansi_player.MAX_FRAMES) in b for b in report.blockers)


def test_huge_csi_parameters_dont_crash_or_overflow_the_report():
    """A parameter of thousands of digits is clamped, and quoted escape text
    is cut, so the report fits in a message (finding 2)."""
    digits = "9" * 5000
    junk = "".join(f"{ESC}[{i}{digits}Z" for i in range(20))
    report = analyze(_bytes(f"{ESC}[{digits}mhi{ESC}[{digits};{digits}H{junk}x"))
    text = report_text(report, 1.0)
    assert len(text) + len("\n\nPlay it anyway?") <= ansi_player.DISCORD_MESSAGE_LIMIT
    assert digits not in text


def test_seconds_per_frame_has_an_upper_limit():
    """Finding 5: a huge or non-finite pause is refused."""
    data = _bytes(f"a{ESC}[2Jb")
    assert any("at most" in b for b in analyze(data, 1e9).blockers)
    assert analyze(data, float("inf")).blockers
    assert analyze(data, float("nan")).blockers
    assert analyze(data, ansi_player.MAX_INTERVAL_SECONDS).blockers == []


def test_coloured_background_rows_are_kept():
    """Finding 6: block art made of coloured spaces isn't dropped."""
    frame = analyze(_bytes(f"top\r\n{ESC}[44m    {ESC}[0m")).frames[0]
    assert frame.count("\n") == 1 and "\x1b[0;37;44m    " in frame


def test_backticks_in_the_art_cant_close_the_block():
    """Finding 7."""
    frame = analyze(_bytes("a```b")).frames[0]
    assert "```" not in frame


def test_erase_line_modes():
    """Finding 9: ESC[1K erases to the cursor, ESC[2K the whole line."""
    to_cursor = analyze(_bytes(f"abcdef{ESC}[3D{ESC}[1K")).frames[0]
    assert "abc" not in to_cursor and "ef" in to_cursor
    whole = analyze(_bytes(f"abcdef\r\nkeep{ESC}[1A{ESC}[2K")).frames[0]
    assert "abc" not in whole and "keep" in whole


# ---- playback -----------------------------------------------------------

async def test_playback_edits_one_message_and_stops_when_deleted():
    from app.discord_client import play_ansi_frames

    msg = SimpleNamespace(edit=AsyncMock())
    channel = SimpleNamespace(send=AsyncMock(return_value=msg))
    sleep = AsyncMock()
    shown = await play_ansi_frames(channel, ["a", "b", "c"], 2.0, sleep=sleep)
    assert shown == 3
    assert channel.send.await_count == 1
    assert msg.edit.await_count == 2
    assert sleep.await_args.args == (2.0,)
    sent = channel.send.await_args
    assert sent.kwargs["allowed_mentions"].everyone is False
    assert "a" in sent.args[0]

    gone = SimpleNamespace(edit=AsyncMock(side_effect=discord.NotFound(MagicMock(status=404), "gone")))
    channel = SimpleNamespace(send=AsyncMock(return_value=gone))
    assert await play_ansi_frames(channel, ["a", "b", "c"], 1.0, sleep=AsyncMock()) == 1


# ---- the command --------------------------------------------------------

_HARVEST: dict = {}


async def _bbs():
    if _HARVEST:
        return _HARVEST["bot"], _HARVEST["bbs"]
    import app.llm_models as llm_models
    import app.model_registry as model_registry
    from app.discord_client import BBSBot

    class _Stop(Exception):
        pass

    class _Tree:
        def __init__(self):
            self.added = []

        def add_command(self, command, guild=None):
            self.added.append(command)

        async def sync(self, *args, **kwargs):
            raise _Stop()

        def command(self, *args, **kwargs):
            keep = {k: v for k, v in kwargs.items() if k in ("name", "description")}
            return app_commands.command(**keep)

        def __getattr__(self, name):
            return MagicMock()

    saved = (llm_models.ensure_loaded, model_registry.get_registry)
    llm_models.ensure_loaded = lambda: None
    model_registry.get_registry = lambda: None
    try:
        bot = object.__new__(BBSBot)
        tree = _Tree()
        bot._BotBase__tree = tree
        bot.cfg = MagicMock()
        bot.cfg.discord.command_scope = "global"
        bot.cfg.discord.guild_id = None
        bot.cfg.llm.admin_user_ids = []
        bot.llm_client = None
        try:
            await bot.setup_hook()
        except _Stop:
            pass
    finally:
        llm_models.ensure_loaded, model_registry.get_registry = saved
    group = next(c for c in tree.added if getattr(c, "name", None) == "bbs")
    _HARVEST.update(bot=bot, bbs={c.name: c for c in group.commands})
    return bot, _HARVEST["bbs"]


def _attachment(data: bytes):
    return SimpleNamespace(size=len(data), read=AsyncMock(return_value=data), filename="a.ans")


def _interaction(*, moderator: bool, channel=None):
    user = SimpleNamespace(
        id=1001,
        guild_permissions=SimpleNamespace(administrator=False, manage_roles=False, manage_channels=moderator),
    )
    return SimpleNamespace(
        user=user,
        guild=SimpleNamespace(id=4242),
        channel=channel,
        response=SimpleNamespace(send_message=AsyncMock(), defer=AsyncMock()),
        followup=SimpleNamespace(send=AsyncMock()),
    )


@pytest.fixture
async def bbs():
    bot, commands = await _bbs()
    bot._ansi_playbacks = {}
    bot.storage = SimpleNamespace(has_key=AsyncMock(return_value=False))
    return SimpleNamespace(bot=bot, play=commands["ansi_play"])


async def test_ansi_play_is_refused_without_moderator_or_key(bbs):
    channel = SimpleNamespace(id=55, send=AsyncMock())
    inter = _interaction(moderator=False, channel=channel)
    await bbs.play.callback(inter, _attachment(b"hi"), 1.0)
    assert "ANSI key" in inter.response.send_message.await_args.args[0]
    channel.send.assert_not_awaited()


async def test_ansi_play_shows_blockers_without_playing(bbs):
    channel = SimpleNamespace(id=55, send=AsyncMock())
    inter = _interaction(moderator=True, channel=channel)
    await bbs.play.callback(inter, _attachment(_bytes(f"a{ESC}[2Jb")), 0.25)
    assert "image" in inter.followup.send.await_args.args[0]
    assert 55 not in bbs.bot._ansi_playbacks
    channel.send.assert_not_awaited()


async def test_ansi_play_plays_after_continue(bbs, monkeypatch):
    import app.discord_client as dc

    class _Yes:
        def __init__(self, author_id):
            self.choice = None

        async def wait(self):
            self.choice = True

    monkeypatch.setattr(dc, "AnsiConfirmView", _Yes)
    msg = SimpleNamespace(edit=AsyncMock())
    channel = SimpleNamespace(id=55, send=AsyncMock(return_value=msg))
    inter = _interaction(moderator=True, channel=channel)
    data = _bytes(f"{ESC}[2J{ESC}[91m{'x' * 70}{ESC}[2Jdone")  # wide + bright: warnings
    await bbs.play.callback(inter, _attachment(data), 1.0)
    assert "Play it anyway?" in inter.followup.send.await_args.args[0]
    task = bbs.bot._ansi_playbacks[55].task
    assert await asyncio.wait_for(task, 5) == 2
    assert "done" in msg.edit.await_args.kwargs["content"]
    await asyncio.sleep(0)
    assert 55 not in bbs.bot._ansi_playbacks  # a finished playback frees the channel


async def test_ansi_play_does_nothing_after_cancel(bbs, monkeypatch):
    import app.discord_client as dc

    class _No:
        def __init__(self, author_id):
            self.choice = None

        async def wait(self):
            self.choice = False

    monkeypatch.setattr(dc, "AnsiConfirmView", _No)
    channel = SimpleNamespace(id=55, send=AsyncMock())
    inter = _interaction(moderator=True, channel=channel)
    await bbs.play.callback(inter, _attachment(_bytes(f"{ESC}[91m{'x' * 70}")), 1.0)
    channel.send.assert_not_awaited()


async def test_ansi_play_refuses_a_second_playback_in_a_channel(bbs):
    from app.discord_client import AnsiPlayback
    msg = SimpleNamespace(id=9)
    channel = SimpleNamespace(id=55, send=AsyncMock(), fetch_message=AsyncMock(return_value=msg))
    running = asyncio.get_running_loop().create_future()
    bbs.bot._ansi_playbacks[55] = AnsiPlayback(running, msg)
    inter = _interaction(moderator=True, channel=channel)
    await bbs.play.callback(inter, _attachment(b"hi"), 1.0)
    assert "already playing" in inter.response.send_message.await_args.args[0]
    running.cancel()


async def test_a_deleted_playback_message_frees_the_channel(bbs):
    """Finding 4: when the playing message is gone, the old playback is
    stopped and a new one may start."""
    from app.discord_client import AnsiPlayback
    gone = discord.NotFound(MagicMock(status=404), "gone")
    sent = SimpleNamespace(id=10, edit=AsyncMock())
    channel = SimpleNamespace(id=55, send=AsyncMock(return_value=sent),
                              fetch_message=AsyncMock(side_effect=gone))
    running = asyncio.get_running_loop().create_future()
    bbs.bot._ansi_playbacks[55] = AnsiPlayback(running, SimpleNamespace(id=9))
    inter = _interaction(moderator=True, channel=channel)
    await bbs.play.callback(inter, _attachment(b"hi"), 1.0)
    assert running.cancelled()
    await asyncio.wait_for(bbs.bot._ansi_playbacks[55].task, 5)
    channel.send.assert_awaited_once()


async def test_a_failed_playback_is_logged_and_close_cancels(bbs, caplog):
    """Finding 3: errors are logged, finished entries removed, close() cancels."""
    boom = SimpleNamespace(id=56, send=AsyncMock(side_effect=discord.HTTPException(MagicMock(status=500), "x")))
    bbs.bot._start_ansi_playback(boom, ["a"], 1.0)
    task = bbs.bot._ansi_playbacks[56].task
    with pytest.raises(discord.HTTPException):
        await task
    await asyncio.sleep(0)
    assert 56 not in bbs.bot._ansi_playbacks
    assert "playback in channel 56 failed" in caplog.text

    slow = SimpleNamespace(id=57, send=AsyncMock(return_value=SimpleNamespace(id=1, edit=AsyncMock())))
    bbs.bot._start_ansi_playback(slow, ["a", "b"], 10.0)
    task = bbs.bot._ansi_playbacks[57].task
    for playback in list(bbs.bot._ansi_playbacks.values()):  # what close() does
        playback.task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
