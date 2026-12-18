"""Suspicious-poster wiring in the bot (#22): fakes for Discord and Jev."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

from app.decision_model import DecisionModelError
from app.discord_client import BBSBot, SuspiciousPosterView
from app.storage import Storage

GUILD = 1
ALERT = 500
SCAMMY = {"solicitation": .95, "scam": .9, "avoids_engagement": .2, "bot_like": .2}
_ids = iter(range(1000, 100000))


class FakeModel:
    is_configured = True

    def __init__(self, answers=None, error=None):
        self.answers = answers or SCAMMY
        self.error = error
        self.calls = 0

    async def decide(self, state, questions):
        self.calls += 1
        if self.error:
            raise self.error
        return dict(self.answers)


class FakeChannel:
    def __init__(self, cid):
        self.id = cid
        self.sent = []

    async def send(self, **kw):
        self.sent.append(kw)
        return SimpleNamespace(id=next(_ids))


def _member(uid=10, *, timed_out=False, timeout_exc=None, kick_exc=None):
    m = SimpleNamespace(id=uid, bot=False, guild_permissions=None)
    m.is_timed_out = lambda: timed_out
    m.timeout = AsyncMock(side_effect=timeout_exc)
    m.kick = AsyncMock(side_effect=kick_exc)
    return m


def _guild(members):
    g = SimpleNamespace(id=GUILD)
    g.get_member = lambda uid: members.get(uid)

    async def fetch_member(uid):
        raise discord.NotFound(MagicMock(status=404), "gone")
    g.fetch_member = fetch_member
    return g


@pytest.fixture
async def bot(tmp_path):
    b = object.__new__(BBSBot)
    b._connection = SimpleNamespace(user=SimpleNamespace(id=999))
    b.storage = Storage(str(tmp_path / "t.sqlite3"))
    await b.storage.init()
    b.cfg = SimpleNamespace(
        llm=SimpleNamespace(admin_user_ids=[42]),
        anti_spam=SimpleNamespace(trusted_bot_ids=[], alert_channel_id=0),
    )
    b.decision_model = FakeModel()
    b.alert = FakeChannel(ALERT)
    b.get_channel = lambda cid: b.alert if cid == ALERT else None
    b._safe_fetch_channel = AsyncMock(return_value=None)
    await b.storage.set_setting(GUILD, "anti_spam_alert_channel", str(ALERT))
    await b.storage.set_setting(GUILD, "suspicious_enabled", "on")
    return b


def _msg(guild, author, text, *, at=None, channel=7):
    mid = next(_ids)
    return SimpleNamespace(
        id=mid, guild=guild, author=author, content=text, channel=SimpleNamespace(id=channel),
        created_at=at or datetime.now(timezone.utc), reference=None, mentions=[],
        jump_url=f"https://discord.com/channels/{GUILD}/{channel}/{mid}")


async def _post(bot, guild, author, text, **kw):
    await bot._check_suspicious_poster(_msg(guild, author, text, **kw))


async def test_disabled_server_never_calls_jev(bot):
    await bot.storage.set_setting(GUILD, "suspicious_enabled", "off")
    await _post(bot, _guild({}), _member(), "Looking for developers, DM me")
    assert bot.decision_model.calls == 0 and bot.alert.sent == []


async def test_plain_chat_never_calls_jev(bot):
    await _post(bot, _guild({}), _member(), "hello everyone, nice weather")
    assert bot.decision_model.calls == 0


async def test_jev_error_logs_and_does_not_flag(bot, caplog):
    bot.decision_model = FakeModel(error=DecisionModelError("timed out"))
    await _post(bot, _guild({}), _member(), "Looking for developers, DM me")
    assert bot.alert.sent == []
    assert await bot.storage.count_suspicious_offenses(GUILD, 10) == 0
    assert "decision model gave no answer" in caplog.text


async def test_flag_creates_offense_and_posts_alert(bot):
    await _post(bot, _guild({10: _member()}), _member(), "Looking for developers, DM me")
    assert await bot.storage.count_suspicious_offenses(GUILD, 10) == 1
    sent = bot.alert.sent[0]
    assert isinstance(sent["view"], SuspiciousPosterView)
    assert "<@10>" in sent["embed"].description
    assert "scam" in sent["embed"].description


async def test_not_flagged_when_jev_says_fine(bot):
    bot.decision_model = FakeModel({"solicitation": .9, "scam": .1, "avoids_engagement": .1, "bot_like": .1})
    await _post(bot, _guild({}), _member(), "Hiring a junior dev, see our careers page")
    assert bot.alert.sent == []


async def test_third_offense_times_out_when_action_timeout(bot):
    await bot.storage.set_setting(GUILD, "suspicious_action", "timeout")
    await bot.storage.set_setting(GUILD, "suspicious_duration_hours", "48")
    m = _member()
    g = _guild({10: m})
    for i, text in enumerate(["Looking for developers", "Need a partner in the US", "hiring, DM me now"]):
        await _post(bot, g, m, text)
    m.timeout.assert_awaited_once()
    assert m.timeout.await_args.args[0] == timedelta(hours=48)
    last = bot.alert.sent[-1]
    assert last["view"] is None and "automatically" in last["embed"].description
    assert bot.alert.sent[0]["view"] is not None


async def test_kick_forbidden_is_logged_and_alert_still_posts(bot, caplog):
    await bot.storage.set_setting(GUILD, "suspicious_action", "kick")
    await bot.storage.set_setting(GUILD, "suspicious_offenses", "1")
    m = _member(kick_exc=discord.Forbidden(MagicMock(status=403), "nope"))
    await _post(bot, _guild({10: m}), m, "Looking for developers, DM me")
    desc = bot.alert.sent[0]["embed"].description
    assert "Automatic kick failed" in desc and "Kick Members" in desc
    assert isinstance(bot.alert.sent[0]["view"], SuspiciousPosterView)
    assert "no permission to kick" in caplog.text


async def test_member_gone_skips_action(bot):
    await bot.storage.set_setting(GUILD, "suspicious_action", "timeout")
    await bot.storage.set_setting(GUILD, "suspicious_offenses", "1")
    await _post(bot, _guild({}), _member(), "Looking for developers, DM me")
    assert "no longer in the server" in bot.alert.sent[0]["embed"].description


async def test_already_timed_out_member_is_skipped(bot):
    await bot.storage.set_setting(GUILD, "suspicious_action", "timeout")
    await bot.storage.set_setting(GUILD, "suspicious_offenses", "1")
    m = _member(timed_out=True)
    await _post(bot, _guild({10: m}), m, "Looking for developers, DM me")
    m.timeout.assert_not_awaited()
    assert "already timed out" in bot.alert.sent[0]["embed"].description


async def test_same_fingerprint_not_flagged_twice_in_24h(bot):
    g, m = _guild({}), _member()
    await _post(bot, g, m, "Looking for developers, DM me")
    await _post(bot, g, m, "Looking for developers, DM me", channel=8)
    assert bot.decision_model.calls == 1 and len(bot.alert.sent) == 1


async def test_exempt_member_not_checked(bot):
    await _post(bot, _guild({}), _member(uid=42), "Looking for developers, DM me")
    assert bot.decision_model.calls == 0


async def test_repeat_after_an_hour_is_checked_without_keywords(bot):
    g, m = _guild({}), _member()
    t = datetime.now(timezone.utc)
    await _post(bot, g, m, "great project opportunity for you all", at=t - timedelta(hours=2))
    assert bot.decision_model.calls == 0
    await _post(bot, g, m, "great project opportunity for you all", at=t)
    assert bot.decision_model.calls == 1


async def test_replies_count_as_engagement(bot):
    g = _guild({})
    poster, other = _member(uid=10), _member(uid=11)
    first = _msg(g, poster, "hello")
    await bot._check_suspicious_poster(first)
    reply = _msg(g, other, "what's the project?")
    reply.reference = SimpleNamespace(resolved=SimpleNamespace(author=poster))
    await bot._check_suspicious_poster(reply)
    assert bot._suspicious_state()["tracker"].engagement(GUILD, 10) == (1, 0)


async def test_view_custom_ids_are_persistent(bot):
    view = SuspiciousPosterView(bot, 7)
    assert view.timeout is None
    assert {c.custom_id for c in view.children} == {
        "suspicious:dismiss:7", "suspicious:timeout:7", "suspicious:kick:7"}
