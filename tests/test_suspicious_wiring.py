"""Suspicious-poster wiring in the bot (#22): fakes for Discord and Jev."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import asyncio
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


class FakeSent:
    def __init__(self, channel, kw):
        self.id = next(_ids)
        self.kw = kw
        self.channel = channel

    async def edit(self, **kw):
        self.kw.update(kw)


class FakeChannel:
    def __init__(self, cid, guild_id=GUILD):
        self.id = cid
        self.guild = SimpleNamespace(id=guild_id)
        self.sent = []

    async def send(self, **kw):
        self.sent.append(kw)
        return FakeSent(self, kw)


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
    b._SUSPICIOUS_MEMBER_CALL_SECONDS = 0  # the per-member cap has its own test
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


def _policy(action, offenses=3, hours=24):
    from app.suspicious import policy_value
    return policy_value(action, offenses, hours)


async def test_third_offense_times_out_when_action_timeout(bot):
    await bot.storage.set_setting(GUILD, "suspicious_policy", _policy("timeout", 3, 48))
    m = _member()
    g = _guild({10: m})
    for i, text in enumerate(["Looking for developers", "Need a partner in the US", "hiring, DM me now"]):
        await _post(bot, g, m, text)
    m.timeout.assert_awaited_once()
    assert m.timeout.await_args.args[0] == timedelta(hours=48)
    last = bot.alert.sent[-1]
    assert "automatically" in last["embed"].description
    # Dismiss stays live after an automatic action; Timeout and Kick do not.
    assert not last["view"].dismiss_btn.disabled and last["view"].kick_btn.disabled
    assert not bot.alert.sent[0]["view"].kick_btn.disabled


async def test_kick_forbidden_is_logged_and_alert_still_posts(bot, caplog):
    await bot.storage.set_setting(GUILD, "suspicious_policy", _policy("kick", 1))
    m = _member(kick_exc=discord.Forbidden(MagicMock(status=403), "nope"))
    await _post(bot, _guild({10: m}), m, "Looking for developers, DM me")
    desc = bot.alert.sent[0]["embed"].description
    assert "Automatic kick failed" in desc and "Kick Members" in desc
    assert not bot.alert.sent[0]["view"].kick_btn.disabled  # still open for a moderator
    assert "no permission to kick" in caplog.text


async def test_member_gone_skips_action(bot):
    await bot.storage.set_setting(GUILD, "suspicious_policy", _policy("timeout", 1))
    await _post(bot, _guild({}), _member(), "Looking for developers, DM me")
    assert "no longer in the server" in bot.alert.sent[0]["embed"].description


async def test_already_timed_out_member_is_skipped(bot):
    await bot.storage.set_setting(GUILD, "suspicious_policy", _policy("timeout", 1))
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
    mention = _msg(g, poster, "hey <@11> check this out")
    mention.mentions = [other]
    await bot._check_suspicious_poster(mention)
    # A mention is not a reply: a spam post can mention anyone.
    assert bot._suspicious_state()["tracker"].engagement(GUILD, 11) == (0, 1)


async def test_view_custom_ids_are_persistent(bot):
    view = SuspiciousPosterView(bot, 7)
    assert view.timeout is None
    assert {c.custom_id for c in view.children} == {
        "suspicious:dismiss:7", "suspicious:timeout:7", "suspicious:kick:7"}


# --- council findings ---------------------------------------------------------

async def test_alert_channel_in_another_server_is_never_used(bot, caplog):
    bot.alert = FakeChannel(ALERT, guild_id=2)  # the bot-wide fallback, say
    await bot.storage.set_setting(GUILD, "suspicious_policy", _policy("kick", 1))
    m = _member()
    await _post(bot, _guild({10: m}), m, "Looking for developers, DM me")
    assert bot.alert.sent == []
    m.kick.assert_not_awaited()  # unseen offenses neither count nor act
    assert await bot.storage.count_suspicious_offenses(GUILD, 10) == 0
    assert "not in guild" in caplog.text


async def test_failed_alert_neither_counts_nor_acts(bot):
    async def boom(**kw):
        raise discord.HTTPException(MagicMock(status=500), "down")
    bot.alert.send = boom
    await bot.storage.set_setting(GUILD, "suspicious_policy", _policy("kick", 1))
    m = _member()
    await _post(bot, _guild({10: m}), m, "Looking for developers, DM me")
    m.kick.assert_not_awaited()
    assert await bot.storage.count_suspicious_offenses(GUILD, 10) == 0


async def test_policy_is_reread_after_the_model_answers(bot):
    await bot.storage.set_setting(GUILD, "suspicious_policy", _policy("kick", 1))
    m = _member()
    model = bot.decision_model

    async def decide(state, questions):
        # A moderator turns automatic action off while the model is thinking.
        await bot.storage.set_setting(GUILD, "suspicious_policy", _policy("none"))
        return dict(SCAMMY)
    model.decide = decide
    await bot._suspicious_settings(GUILD)  # cached with the old policy
    await _post(bot, _guild({10: m}), m, "Looking for developers, DM me")
    m.kick.assert_not_awaited()
    assert len(bot.alert.sent) == 1


async def test_exempt_target_is_never_actioned(bot):
    m = _member(uid=42)  # a bot admin
    done, detail = await bot._apply_suspicious_action(_guild({42: m}), 42, "kick", 24, reason="x")
    assert not done and "moderator" in detail
    m.kick.assert_not_awaited()


async def test_member_call_cap(bot):
    bot._SUSPICIOUS_MEMBER_CALL_SECONDS = 300
    g, m = _guild({}), _member()
    await _post(bot, g, m, "Looking for developers, DM me")
    await _post(bot, g, m, "Need a partner in the US for business")
    assert bot.decision_model.calls == 1


async def test_guild_call_cap(bot):
    bot.cfg.anti_spam.suspicious_calls_per_hour = 2
    g = _guild({})
    for uid in (10, 11, 12):
        await _post(bot, g, _member(uid=uid), "Looking for developers, DM me")
    assert bot.decision_model.calls == 2


async def test_guild_call_cap_defaults_to_60_without_config(bot):
    assert bot._suspicious_guild_calls_per_hour() == 60


async def test_guild_call_cap_zero_means_no_limit(bot):
    bot.cfg.anti_spam.suspicious_calls_per_hour = 0
    g = _guild({})
    for uid in range(100, 170):  # 42 is a bot admin and is never checked
        await _post(bot, g, _member(uid=uid), "Looking for developers, DM me")
    assert bot.decision_model.calls == 70


async def test_bot_wide_switch_off_checks_nothing(bot):
    bot.cfg.anti_spam.suspicious_enabled = False
    g = _guild({})
    await _post(bot, g, _member(uid=10), "Looking for developers, DM me")
    assert bot.decision_model.calls == 0
    msg = SimpleNamespace(guild=g, author=_member(uid=11), content="x")
    bot._spawn_suspicious_check(msg)
    assert not bot._suspicious_state()["tasks"]


async def test_daily_offense_purge_runs_with_checks_off(bot):
    bot.cfg.anti_spam.suspicious_enabled = False
    bot._prune_suspicious_offenses = AsyncMock()
    st = bot._suspicious_state()
    st["last_db_prune"] -= 86401
    bot._spawn_suspicious_check(SimpleNamespace(guild=_guild({}), author=_member(), content="hi"))
    await asyncio.gather(*list(st["tasks"]))
    bot._prune_suspicious_offenses.assert_awaited_once()
    bot._spawn_suspicious_check(SimpleNamespace(guild=_guild({}), author=_member(), content="hi"))
    assert bot._prune_suspicious_offenses.await_count == 1  # once a day


async def test_model_error_lets_a_later_copy_be_checked(bot):
    bot.decision_model = FakeModel(error=DecisionModelError("down"))
    g, m = _guild({}), _member()
    await _post(bot, g, m, "Looking for developers, DM me")
    bot.decision_model = FakeModel()
    await _post(bot, g, m, "Looking for developers, DM me")
    assert bot.decision_model.calls == 1 and len(bot.alert.sent) == 1


async def test_two_posts_at_once_act_only_once(bot):
    import asyncio
    await bot.storage.set_setting(GUILD, "suspicious_policy", _policy("timeout", 1))
    m = _member()
    timed_out = []
    m.is_timed_out = lambda: bool(timed_out)

    async def timeout(*a, **kw):
        await asyncio.sleep(0)
        timed_out.append(1)
    m.timeout = AsyncMock(side_effect=timeout)
    g = _guild({10: m})
    await asyncio.gather(_post(bot, g, m, "Looking for developers, DM me"),
                         _post(bot, g, m, "Need a partner in the US for business"))
    assert m.timeout.await_count == 1


# --- the buttons ----------------------------------------------------------------

def _interaction(guild, *, guild_id=GUILD, kick=True, moderate=True, uid=77, top_role=10):
    perms = SimpleNamespace(kick_members=kick, moderate_members=moderate, administrator=False)
    return SimpleNamespace(
        guild=guild, guild_id=guild_id,
        user=SimpleNamespace(id=uid, mention=f"<@{uid}>", guild_permissions=perms, top_role=top_role),
        response=SimpleNamespace(defer=AsyncMock(), send_message=AsyncMock()),
        followup=SimpleNamespace(send=AsyncMock()),
        edit_original_response=AsyncMock(),
    )


async def _alerted_offense(bot, m):
    await _post(bot, _guild({10: m}), m, "Looking for developers, DM me")
    view = bot.alert.sent[-1]["view"]
    return view, view.offense_id


async def test_kick_button_acts_and_leaves_dismiss(bot):
    m = _member()
    view, oid = await _alerted_offense(bot, m)
    inter = _interaction(_guild({10: m}))
    await view.kick_btn.callback(inter)
    m.kick.assert_awaited_once()
    assert (await bot.storage.get_suspicious_offense(oid, GUILD))["status"] == "actioned"
    assert view.kick_btn.disabled and not view.dismiss_btn.disabled
    await view.dismiss_btn.callback(_interaction(_guild({10: m})))
    assert (await bot.storage.get_suspicious_offense(oid, GUILD))["status"] == "dismissed"
    assert await bot.storage.count_suspicious_offenses(GUILD, 10) == 0


async def test_second_press_does_not_act_again(bot):
    m = _member()
    view, oid = await _alerted_offense(bot, m)
    await view.kick_btn.callback(_interaction(_guild({10: m})))
    late = _interaction(_guild({10: m}))
    await view.timeout_btn.callback(late)
    m.timeout.assert_not_awaited()
    assert "already handled" in late.followup.send.await_args.args[0]


async def test_dismiss_then_kick_does_not_kick(bot):
    m = _member()
    view, oid = await _alerted_offense(bot, m)
    await view.dismiss_btn.callback(_interaction(_guild({10: m})))
    await view.kick_btn.callback(_interaction(_guild({10: m})))
    m.kick.assert_not_awaited()


async def test_button_in_another_server_is_refused(bot):
    m = _member()
    view, oid = await _alerted_offense(bot, m)
    inter = _interaction(_guild({10: m}), guild_id=2)
    await view.kick_btn.callback(inter)
    m.kick.assert_not_awaited()
    assert "another server" in inter.followup.send.await_args.args[0]
    assert (await bot.storage.get_suspicious_offense(oid, GUILD))["status"] == "open"


async def test_moderator_without_kick_permission_is_refused(bot):
    m = _member()
    view, oid = await _alerted_offense(bot, m)
    inter = _interaction(_guild({10: m}), kick=False)
    await view.kick_btn.callback(inter)
    m.kick.assert_not_awaited()
    assert "Kick Members" in inter.followup.send.await_args.args[0]


async def test_failed_manual_action_reopens_the_offense(bot):
    m = _member(kick_exc=discord.Forbidden(MagicMock(status=403), "nope"))
    view, oid = await _alerted_offense(bot, m)
    inter = _interaction(_guild({10: m}))
    await view.kick_btn.callback(inter)
    assert (await bot.storage.get_suspicious_offense(oid, GUILD))["status"] == "open"
    assert "Could not kick" in inter.followup.send.await_args.args[0]


async def test_close_cancels_running_checks(bot):
    import asyncio
    started = asyncio.Event()

    async def slow(state, questions):
        started.set()
        await asyncio.sleep(60)
    bot.decision_model.decide = slow
    bot._spawn_suspicious_check(_msg(_guild({}), _member(), "Looking for developers, DM me"))
    await asyncio.wait_for(started.wait(), 5)
    await bot._stop_suspicious_checks()
    assert not [t for t in bot._suspicious_state()["tasks"] if not t.done()]


# --- CodeRabbit findings ----------------------------------------------------------

async def test_moderator_cannot_kick_someone_ranked_at_or_above_them(bot):
    m = _member()
    m.top_role = 10
    view, oid = await _alerted_offense(bot, m)
    inter = _interaction(_guild({10: m}), top_role=10)
    await view.kick_btn.callback(inter)
    m.kick.assert_not_awaited()
    assert "not below yours" in inter.followup.send.await_args.args[0]
    assert (await bot.storage.get_suspicious_offense(oid, GUILD))["status"] == "open"


async def test_excluded_channel_is_never_checked(bot):
    await bot.storage.exclude_channel(GUILD, 7)
    await _post(bot, _guild({}), _member(), "Looking for developers, DM me", channel=7)
    assert bot.decision_model.calls == 0


async def test_same_post_after_a_restart_is_not_flagged_again(bot):
    g, m = _guild({}), _member()
    await _post(bot, g, m, "Looking for developers, DM me")
    bot.__dict__.pop("_suspicious")  # what a restart forgets
    await _post(bot, g, m, "Looking for developers, DM me")
    assert bot.decision_model.calls == 1 and len(bot.alert.sent) == 1


async def test_alerts_turned_off_while_scoring_post_nothing(bot):
    async def decide(state, questions):
        await bot.storage.set_setting(GUILD, "suspicious_enabled", "off")
        bot._forget_suspicious_settings(GUILD)
        return dict(SCAMMY)
    bot.decision_model.decide = decide
    await _post(bot, _guild({}), _member(), "Looking for developers, DM me")
    assert bot.alert.sent == []
    assert await bot.storage.count_suspicious_offenses(GUILD, 10) == 0


async def test_a_read_overlapping_a_change_does_not_cache_old_values(bot):
    import asyncio
    from app import suspicious as sm
    real = sm.load_settings
    gate = asyncio.Event()

    async def slow_load(storage, gid):
        result = await real(storage, gid)  # reads "on"
        await gate.wait()
        return result
    sm.load_settings = slow_load
    try:
        reader = asyncio.create_task(bot._suspicious_settings(GUILD))
        await asyncio.sleep(0.05)
        await bot.storage.set_setting(GUILD, "suspicious_enabled", "off")
        bot._forget_suspicious_settings(GUILD)
        gate.set()
        await reader
    finally:
        sm.load_settings = real
    assert (await bot._suspicious_settings(GUILD)).enabled is False


async def test_dismiss_during_the_alert_lowers_the_count_used_for_action(bot):
    await bot.storage.set_setting(GUILD, "suspicious_policy", _policy("kick", 2))
    m = _member()
    g = _guild({10: m})
    await _post(bot, g, m, "Looking for developers, DM me")
    first_view = bot.alert.sent[0]["view"]
    real_send = bot.alert.send

    async def send_and_dismiss(**kw):
        sent = await real_send(**kw)
        # A moderator dismisses the first offense while the second alert posts.
        await bot.storage.transition_suspicious_offense(
            first_view.offense_id, GUILD, ("open",), "dismissed", 77)
        return sent
    bot.alert.send = send_and_dismiss
    await _post(bot, g, m, "Need a partner in the US for business")
    m.kick.assert_not_awaited()


async def test_unrecordable_alert_is_removed(bot):
    import app.discord_client as dc
    sent_msgs = []
    real_send = bot.alert.send

    async def send(**kw):
        msg = await real_send(**kw)
        msg.delete = AsyncMock()
        sent_msgs.append(msg)
        return msg
    bot.alert.send = send
    bot.storage.set_suspicious_alert_message = AsyncMock(side_effect=RuntimeError("disk"))
    real_sleep = dc.asyncio.sleep
    dc.asyncio.sleep = AsyncMock()
    try:
        await _post(bot, _guild({}), _member(), "Looking for developers, DM me")
    finally:
        dc.asyncio.sleep = real_sleep
    sent_msgs[0].delete.assert_awaited_once()
    assert bot.storage.set_suspicious_alert_message.await_count == 3


async def test_export_includes_this_guilds_offenses_only(bot):
    await _post(bot, _guild({}), _member(), "Looking for developers, DM me")
    await bot.storage.create_suspicious_offense(
        guild_id=2, user_id=10, fingerprint="x", score=.9, reasons=["scam"], jump_urls=[], snippet="s")
    data = await bot.storage.export_guild_data(GUILD)
    assert data["tables"]["suspicious_offenses"]["count"] == 1


# --- CodeRabbit follow-ups -------------------------------------------------------

async def test_unknown_outcome_is_never_reopened(bot):
    m = _member(kick_exc=discord.HTTPException(MagicMock(status=503), "unavailable"))
    view, oid = await _alerted_offense(bot, m)
    inter = _interaction(_guild({10: m}))
    await view.kick_btn.callback(inter)
    assert (await bot.storage.get_suspicious_offense(oid, GUILD))["status"] == "actioned"
    assert view.kick_btn.disabled and not view.dismiss_btn.disabled
    await view.kick_btn.callback(_interaction(_guild({10: m})))
    assert m.kick.await_count == 1


async def test_cancelled_action_leaves_a_dismissable_offense(bot):
    import asyncio
    m = _member(kick_exc=asyncio.CancelledError())
    view, oid = await _alerted_offense(bot, m)
    with pytest.raises(asyncio.CancelledError):
        await view.kick_btn.callback(_interaction(_guild({10: m})))
    assert (await bot.storage.get_suspicious_offense(oid, GUILD))["status"] == "actioned"
    await view.dismiss_btn.callback(_interaction(_guild({10: m})))
    assert (await bot.storage.get_suspicious_offense(oid, GUILD))["status"] == "dismissed"


async def test_unremovable_unrecorded_alert_logs_its_ids(bot, caplog):
    import app.discord_client as dc
    sent_msgs = []
    real_send = bot.alert.send

    async def send(**kw):
        msg = await real_send(**kw)
        msg.delete = AsyncMock(side_effect=discord.HTTPException(MagicMock(status=500), "no"))
        sent_msgs.append(msg)
        return msg
    bot.alert.send = send
    bot.storage.set_suspicious_alert_message = AsyncMock(side_effect=RuntimeError("disk"))
    real_sleep = dc.asyncio.sleep
    dc.asyncio.sleep = AsyncMock()
    try:
        await _post(bot, _guild({}), _member(), "Looking for developers, DM me")
    finally:
        dc.asyncio.sleep = real_sleep
    assert f"channel {ALERT}, message {sent_msgs[0].id}" in caplog.text


async def test_cancel_during_finalisation_still_records_the_outcome(bot):
    import asyncio
    m = _member()
    view, oid = await _alerted_offense(bot, m)
    real = bot.storage.transition_suspicious_offense
    writing = asyncio.Event()

    async def slow(offense_id, guild_id, from_statuses, to_status, by):
        if from_statuses == ("acting",):
            writing.set()
            await asyncio.sleep(0.2)
        return await real(offense_id, guild_id, from_statuses, to_status, by)
    bot.storage.transition_suspicious_offense = slow
    task = asyncio.create_task(view.kick_btn.callback(_interaction(_guild({10: m}))))
    await asyncio.wait_for(writing.wait(), 5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.sleep(0.5)  # the shielded write finishes on its own
    assert (await real.__self__.get_suspicious_offense(oid, GUILD))["status"] == "actioned"
    m.kick.assert_awaited_once()


# --- cl-pr-reviewer findings on #75 ----------------------------------------------

def _perms(**kw):
    return SimpleNamespace(**{"administrator": False, "kick_members": False,
                              "moderate_members": False, **kw})


async def _set_policy(bot, perms, action):
    bot._is_moderator = lambda i: True
    inter = _interaction(_guild({}))
    inter.user.guild_permissions = perms
    await bot._set_suspicious_policy(inter, action, 1, 24)
    return inter.response.send_message.await_args.args[0]


@pytest.mark.parametrize("action,held,label", [
    ("kick", {"moderate_members": True}, "Kick Members"),
    ("timeout", {"kick_members": True}, "Moderate Members"),
])
async def test_automatic_action_needs_the_callers_own_permission(bot, action, held, label):
    reply = await _set_policy(bot, _perms(**held), action)
    assert f"You need the {label} permission" in reply
    assert await bot.storage.get_setting(GUILD, "suspicious_policy") is None


@pytest.mark.parametrize("action,held", [
    ("kick", {"kick_members": True}), ("timeout", {"moderate_members": True}),
    ("kick", {"administrator": True}), ("none", {}),
])
async def test_automatic_action_is_set_with_the_permission(bot, action, held):
    await _set_policy(bot, _perms(**held), action)
    assert (await bot._suspicious_settings(GUILD, fresh=True)).action == action


async def test_enable_warns_when_the_alert_channel_is_in_another_server(bot):
    bot._is_moderator = lambda i: True
    bot.alert = FakeChannel(ALERT, guild_id=2)
    inter = _interaction(_guild({}))
    await bot._set_suspicious_enabled(inter, "on")
    assert "Set an alert channel" in inter.response.send_message.await_args.args[0]
    bot.alert = FakeChannel(ALERT)
    await bot._set_suspicious_enabled(inter, "on")
    assert "Set an alert channel" not in inter.response.send_message.await_args.args[0]


async def test_enable_reply_names_the_bot_wide_switch_once(bot):
    bot._is_moderator = lambda i: True
    bot.cfg.anti_spam.suspicious_enabled = False
    bot.alert = FakeChannel(ALERT, guild_id=2)  # no usable channel either
    inter = _interaction(_guild({}))
    await bot._set_suspicious_enabled(inter, "on")
    reply = inter.response.send_message.await_args.args[0]
    assert "turned off for the whole bot" in reply
    assert "Set an alert channel" not in reply
    assert reply.count("nothing is checked") == 1


async def test_no_usable_alert_channel_means_no_paid_call(bot):
    bot.alert = FakeChannel(ALERT, guild_id=2)
    g, m = _guild({}), _member()
    await _post(bot, g, m, "Looking for developers, DM me")
    assert bot.decision_model.calls == 0
    bot.alert = FakeChannel(ALERT)  # once a channel is set, a later copy is checked
    await _post(bot, g, m, "Looking for developers, DM me")
    assert bot.decision_model.calls == 1


async def test_silence_right_after_a_restart_is_not_an_offense(bot):
    silent = {"solicitation": .95, "scam": .1, "avoids_engagement": .95, "bot_like": .1}
    bot.decision_model = FakeModel(silent)
    g = _guild({})
    await _post(bot, g, _member(), "We are hiring, DM me")
    assert bot.decision_model.calls == 1 and bot.alert.sent == []
    tracker = bot._suspicious_state()["tracker"]
    tracker._since[GUILD] -= timedelta(hours=25)  # watched for a day now
    await _post(bot, g, _member(uid=11), "We are hiring, DM me")
    assert len(bot.alert.sent) == 1


async def test_reply_without_its_original_still_counts(bot):
    g, m = _guild({}), _member()
    reply = _msg(g, m, "sure, here are the details")
    reply.reference = SimpleNamespace(resolved=None)
    reply.type = discord.MessageType.reply
    await bot._check_suspicious_poster(reply)
    forward = _msg(g, m, "look at this")
    forward.reference = SimpleNamespace(resolved=None)
    forward.type = discord.MessageType.default
    await bot._check_suspicious_poster(forward)
    assert bot._suspicious_state()["tracker"].engagement(GUILD, 10) == (0, 1)


async def test_no_task_when_the_feature_is_known_to_be_off(bot):
    await bot.storage.set_setting(GUILD, "suspicious_enabled", "off")
    await bot._suspicious_settings(GUILD)
    bot._spawn_suspicious_check(_msg(_guild({}), _member(), "Looking for developers"))
    assert not bot._suspicious_state()["tasks"]


@pytest.mark.parametrize("acted", [True, False])
async def test_a_post_anti_spam_acted_on_is_not_checked_again(bot, acted):
    bot.cfg.anti_spam.enabled = True
    bot._spam_exempt_ids = set()
    bot._spam_buffer = MagicMock()
    bot._spam_detector = MagicMock()
    bot._spam_detector.evaluate.return_value = object() if acted else None
    bot._handle_spam_detection = AsyncMock(side_effect=RuntimeError("partly done"))
    msg = _msg(_guild({}), _member(), "Looking for developers, DM me")
    msg.attachments = []
    assert await bot._record_and_detect_spam(msg) is acted


async def test_idle_locks_are_dropped(bot):
    import gc
    async with bot._suspicious_lock(GUILD, 10):
        assert bot._suspicious_lock(GUILD, 10).locked()
    gc.collect()
    assert len(bot._suspicious_state()["locks"]) == 0


async def test_startup_re_adds_live_alerts_and_prunes_old_ones(bot):
    _, oid = await _alerted_offense(bot, _member())
    _, old_id = await _alerted_offense(bot, _member(uid=11))
    old = (datetime.now(timezone.utc) - timedelta(days=91)).isoformat().replace("+00:00", "Z")
    async with bot.storage.get_connection() as db:
        await db.execute("UPDATE suspicious_offenses SET created_at=? WHERE id=?", (old, old_id))
        await db.commit()
    bot.add_view = MagicMock()
    await bot._register_pending_spam_views()
    views = [c.args[0] for c in bot.add_view.call_args_list if isinstance(c.args[0], SuspiciousPosterView)]
    assert [v.offense_id for v in views] == [oid]


# --- #83 follow-ups ----------------------------------------------------------

async def test_an_alert_that_never_posted_does_not_hide_the_next_copy(bot):
    real_send = bot.alert.send
    fails = {"n": 1}

    async def flaky(**kw):
        if fails["n"]:
            fails["n"] -= 1
            raise discord.HTTPException(MagicMock(status=500), "down")
        return await real_send(**kw)
    bot.alert.send = flaky
    g, m = _guild({}), _member()
    await _post(bot, g, m, "Looking for developers, DM me")
    assert bot.alert.sent == []
    await _post(bot, g, m, "Looking for developers, DM me", channel=8)
    assert bot.decision_model.calls == 2 and len(bot.alert.sent) == 1


async def test_an_unposted_offense_does_not_suppress_after_a_restart(bot):
    real_send = bot.alert.send

    async def boom(**kw):
        raise discord.HTTPException(MagicMock(status=500), "down")
    bot.alert.send = boom
    g, m = _guild({}), _member()
    await _post(bot, g, m, "Looking for developers, DM me")
    bot.__dict__.pop("_suspicious")  # a restart
    bot.alert.send = real_send
    await _post(bot, g, m, "Looking for developers, DM me")
    assert len(bot.alert.sent) == 1


async def test_call_cap_warning_is_logged_once_an_hour(bot, caplog):
    bot.cfg.anti_spam.suspicious_calls_per_hour = 1
    g = _guild({})
    for uid in (10, 11, 12, 13):
        await _post(bot, g, _member(uid=uid), "Looking for developers, DM me")
    assert caplog.text.count("decision-model calls this hour") == 1


async def test_missing_channel_warning_is_logged_once_an_hour(bot, caplog):
    bot.get_channel = lambda cid: None
    g = _guild({})
    for uid in (10, 11, 12):
        await _post(bot, g, _member(uid=uid), "Looking for developers, DM me")
    assert caplog.text.count("no usable alert channel") == 1
    assert bot.decision_model.calls == 0


async def test_spawned_check_runs_and_posts_the_alert(bot):
    import asyncio

    m = _member()
    bot._spawn_suspicious_check(_msg(_guild({10: m}), m, "Looking for developers, DM me"))
    tasks = list(bot._suspicious_state()["tasks"])
    assert len(tasks) == 1
    await asyncio.gather(*tasks)
    assert len(bot.alert.sent) == 1
    assert await bot.storage.count_suspicious_offenses(GUILD, 10) == 1
