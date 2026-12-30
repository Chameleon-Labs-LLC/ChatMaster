"""ChatMaster stays quiet where it may not post (#120)."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import discord

from app.discord_client import BBSBot


def _channel(**perms):
    me = object()
    return SimpleNamespace(
        guild=SimpleNamespace(me=me),
        permissions_for=lambda member: SimpleNamespace(**perms),
    )


def test_channel_without_send_permission():
    assert BBSBot._can_reply_in(_channel(send_messages=False)) is False


def test_channel_with_send_permission():
    assert BBSBot._can_reply_in(_channel(send_messages=True)) is True


def test_thread_uses_thread_permission():
    perms = SimpleNamespace(send_messages=True, send_messages_in_threads=False)

    class _Thread(discord.Thread):
        guild = SimpleNamespace(me=object())

        def permissions_for(self, member):
            return perms

    thread = object.__new__(_Thread)
    assert BBSBot._can_reply_in(thread) is False


def test_dm_and_unknown_channels_default_to_yes():
    assert BBSBot._can_reply_in(SimpleNamespace(guild=None)) is True
    assert BBSBot._can_reply_in(SimpleNamespace()) is True

    def boom(member):
        raise RuntimeError("no cache")

    assert BBSBot._can_reply_in(SimpleNamespace(guild=SimpleNamespace(me=object()), permissions_for=boom)) is True


def test_cannot_reply_to_logs_and_skips(caplog):
    import logging

    bot = object.__new__(BBSBot)
    message = SimpleNamespace(channel=_channel(send_messages=False), author=SimpleNamespace(id=7))
    with caplog.at_level(logging.INFO):
        assert bot._cannot_reply_to(message) is True
    assert "No permission to post" in caplog.text
    ok = SimpleNamespace(channel=_channel(send_messages=True), author=SimpleNamespace(id=7))
    assert bot._cannot_reply_to(ok) is False


def test_gate_runs_before_reply_work_in_on_message():
    """The gate sits before search, interview capture and attachment work,
    and on the compare: and multi-LLM paths (council review of #120)."""
    import inspect

    src = inspect.getsource(BBSBot.on_message)
    gate = src.index("if self._cannot_reply_to(message):\n            return\n\n")
    for later in ("AUTO-THREADING", "REPORT INTERVIEW", "detect_search_intent", "attachment_data = []"):
        assert later in src[gate:], later
    assert src.index("self._handle_personality_comparison") > src.index("_cannot_reply_to")
    # The bare-ping shortcut, compare:, multi-LLM and the main reply path.
    assert src.count("self._cannot_reply_to(message)") == 4


def test_forbidden_is_handled_quietly_at_every_send_boundary():
    """Search results, the LLM turn and the final send each catch
    discord.Forbidden before their generic handler (CodeRabbit on #124)."""
    import inspect

    src = inspect.getsource(BBSBot.on_message)
    assert src.count("except discord.Forbidden as e:") == 5
    for marker in ("Natural language search failed", "LLM error for user", "Fallback: split long messages"):
        generic = src.index(marker)
        assert src.rfind("except discord.Forbidden as e:", 0, generic) != -1, marker
    welcome = src.index("welcome_key not in self._welcomed_users")
    assert "self._can_reply_in(message.channel)" in src[welcome:welcome + 120]


def _forbidden():
    return discord.Forbidden(SimpleNamespace(status=403, reason="Forbidden"), "Missing Access")


def _file(name):
    return SimpleNamespace(filename=name, content="x", description=None)


@pytest.mark.asyncio
async def test_generated_files_stop_quietly_when_permission_is_lost(caplog):
    import logging

    bot = object.__new__(BBSBot)
    channel = SimpleNamespace(id=5, send=AsyncMock(side_effect=_forbidden()))
    message = SimpleNamespace(channel=channel, author=SimpleNamespace(id=7))
    with caplog.at_level(logging.INFO):
        await bot._send_generated_files(message, [_file("a.txt"), _file("b.txt")])
    # one attempt, no "Failed to send file" notice, no second file, no ERROR
    assert channel.send.await_count == 1
    assert "Lost permission to send file a.txt" in caplog.text
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]


@pytest.mark.asyncio
async def test_generated_file_other_failure_still_gets_a_notice():
    bot = object.__new__(BBSBot)
    channel = SimpleNamespace(id=5, send=AsyncMock(side_effect=[RuntimeError("too big"), None, None]))
    message = SimpleNamespace(channel=channel, author=SimpleNamespace(id=7))
    await bot._send_generated_files(message, [_file("a.txt"), _file("b.txt")])
    assert channel.send.await_count == 3
    calls = channel.send.await_args_list
    assert "Failed to send file: a.txt" in calls[1].args[0]
    # delivery continues with the next file after a non-permission failure
    assert calls[2].kwargs["file"].filename == "b.txt"


def test_lost_permission_logs_and_leaves_report_mode(caplog, monkeypatch):
    import logging

    left = []
    monkeypatch.setattr(BBSBot, "_leave_report_mode_after_llm_failure",
                        staticmethod(lambda s, user_id: left.append((s, user_id))))
    bot = object.__new__(BBSBot)
    message = SimpleNamespace(channel=SimpleNamespace(id=5), author=SimpleNamespace(id=7))
    session = object()
    with caplog.at_level(logging.INFO):
        bot._note_lost_send_permission(message, session, _forbidden())
    assert left == [(session, 7)]
    assert "Lost permission to reply in channel 5" in caplog.text

