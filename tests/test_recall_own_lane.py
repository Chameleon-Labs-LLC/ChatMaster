"""Recall ("remember", "earlier") reads only the requester's own lane (#55).

A channel lane's route (``guild:channel:thread:user``) names its user, and each
session adds ``#<instance>``. ``Storage.get_llm_messages_for_channel`` with
``route_id`` must return that route's rows from every session, and no other
user's rows in the same channel.
"""

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
import pytest

from app.discord_client import BBSBot
from app.storage import Storage

SCOPE, CHANNEL = 1, 123
MINE = "1:123:0:3"
OTHER = "1:123:0:4"
NEAR_MISS = "1:123:0:33"  # starts with MINE's text but is another user


@pytest.fixture
async def store(tmp_path):
    s = Storage(str(tmp_path / "t.sqlite3"))
    await s.init()
    return s


async def _log(store, content, conversation_id, user_id=3):
    await store.log_llm_message(
        None, user_id, SCOPE, CHANNEL, "user", content, conversation_id=conversation_id,
    )


async def _recall(store, route_id):
    rows = await store.get_llm_messages_for_channel(SCOPE, CHANNEL, limit=50, route_id=route_id)
    return {content for _ts, _role, content in rows}


async def test_recall_reads_every_session_of_my_route(store):
    await _log(store, "old session", f"{MINE}#aaa")
    await _log(store, "new session", f"{MINE}#bbb")
    await _log(store, "bare route", MINE)
    assert await _recall(store, MINE) == {"old session", "new session", "bare route"}


async def test_recall_leaves_out_other_users_in_the_channel(store):
    await _log(store, "mine", f"{MINE}#aaa")
    await _log(store, "theirs", f"{OTHER}#ccc", user_id=4)
    await _log(store, "near miss", f"{NEAR_MISS}#ddd", user_id=33)
    assert await _recall(store, MINE) == {"mine"}


async def test_recall_leaves_out_rows_with_no_conversation(store):
    await _log(store, "mine", f"{MINE}#aaa")
    await _log(store, "untracked", None)
    assert await _recall(store, MINE) == {"mine"}


async def test_route_with_exclude_id_and_timestamp(store):
    """The exact parameters the recall call passes: route, the current row
    left out, and a timestamp bound (parameter order is positional SQL)."""
    await _log(store, "mine", f"{MINE}#aaa")
    await _log(store, "theirs", f"{OTHER}#ccc", user_id=4)
    current = await store.log_llm_message(
        None, 3, SCOPE, CHANNEL, "user", "now", conversation_id=f"{MINE}#bbb",
    )
    rows = await store.get_llm_messages_for_channel(
        SCOPE, CHANNEL, limit=50, route_id=MINE, exclude_id=current,
        before_timestamp="9999-12-31 00:00:00",
    )
    assert {content for _ts, _role, content in rows} == {"mine"}


async def test_no_route_keeps_the_old_channel_wide_read(store):
    await _log(store, "mine", f"{MINE}#aaa")
    await _log(store, "theirs", f"{OTHER}#ccc", user_id=4)
    assert await _recall(store, None) == {"mine", "theirs"}


# --- the live-history fallback on a fresh session (council, #55) ------------

BOT, ME, THEM = 999, 3, 4


def _m(mid, author, content, reply_to=None):
    ref = None if reply_to is None else SimpleNamespace(message_id=reply_to, resolved=None)
    return SimpleNamespace(
        id=mid, author=SimpleNamespace(id=author, name=f"u{author}", display_name=f"u{author}"),
        content=content, attachments=[], type=discord.MessageType.default, reference=ref,
        created_at=datetime(2026, 12, 1, 12, 0, mid, tzinfo=timezone.utc),
    )


def _channel(messages):
    class Channel:
        id = CHANNEL

        async def history(self, limit=None, before=None):
            for msg in messages:  # newest first, like discord.py
                yield msg

    return Channel()


async def _fallback(messages, filter_user_id, marks_lookup=None, marks_into=None):
    fake = SimpleNamespace(
        storage=SimpleNamespace(
            get_llm_messages_for_channel=AsyncMock(return_value=[]),
            get_channel_reply_marks_since=marks_lookup or AsyncMock(
                return_value=([], "2000-01-01T00:00:00.000000Z")),
        ),
        cfg=SimpleNamespace(llm=SimpleNamespace(channel_history_fetch_limit=150)),
        user=SimpleNamespace(id=BOT),
    )
    current = SimpleNamespace(guild=SimpleNamespace(id=SCOPE), channel=SimpleNamespace(id=CHANNEL))
    result = await BBSBot._build_conversation_from_channel(
        fake, channel=_channel(messages), current_message=current, model_name="gpt-4o",
        conversation_id=f"{MINE}#new", filter_user_id=filter_user_id, allow_channel_fallback=True,
        marks_into=marks_into,
    )
    return [r["content"] for r in result]


HISTORY = [  # newest first
    _m(6, BOT, "your shipping address is noted", reply_to=5),
    _m(5, THEM, "my address is 1 Main St"),
    _m(4, BOT, "status update"),  # not a reply
    _m(2, BOT, "the export bug is fixed", reply_to=1),
    _m(1, ME, "is the export bug fixed?"),
]


async def test_lane_fallback_keeps_only_replies_to_the_requester():
    contents = await _fallback(HISTORY, filter_user_id=ME)
    assert contents == ["[u3]: is the export bug fixed?", "the export bug is fixed"]


async def test_thread_fallback_is_unfiltered():
    contents = await _fallback(HISTORY, filter_user_id=None)
    assert "your shipping address is noted" in contents and len(contents) == 5


# --- the fallback keeps private repository marks (#42) ----------------------

async def test_fallback_takes_the_marks_of_replies_stored_over_the_span_read():
    from app.repo_access import encode_restricted_marks
    from app.tools import _restricted_reads, track_restricted_reads

    mark = (5, 77, "full")
    lookup = AsyncMock(return_value=([encode_restricted_marks({mark})], "2000-01-01T00:00:00.000000Z"))
    turn: set = set()
    into: set = set()
    token = track_restricted_reads(turn)
    try:
        out = await _fallback(HISTORY, None, marks_lookup=lookup, marks_into=into)
    finally:
        _restricted_reads.reset(token)
    assert "the export bug is fixed" in out
    assert turn == {mark} and into == {mark}
    scope, channel, since = lookup.await_args.args
    assert (scope, channel) == (SCOPE, CHANNEL)
    assert since < "2026-12-01T12:00:02" and since.endswith("Z")


async def test_fallback_drops_the_bots_answers_when_marks_cannot_be_read():
    lookup = AsyncMock(side_effect=RuntimeError("db gone"))
    out = await _fallback(HISTORY, None, marks_lookup=lookup)
    assert out and all(not c.startswith(("your shipping", "status update", "the export")) for c in out)


async def test_fallback_drops_answers_older_than_any_stored_reply():
    """Retention may have removed an old answer's row, so its marks are
    unknown: only answers from when replies are still stored are kept."""
    # HISTORY's bot answers are sent at 12:00:06, :04 and :02. The oldest
    # stored reply is from 12:00:05, so the :04 and :02 answers may have lost
    # their rows (a row is stored after its answer is sent): left out.
    lookup = AsyncMock(return_value=([], "2026-12-01T12:00:05.000000Z"))
    out = await _fallback(HISTORY, None, marks_lookup=lookup)
    assert "your shipping address is noted" in out
    assert "status update" not in out and "the export bug is fixed" not in out
    # A row deleted within seconds of the oldest one left: no tolerance, so
    # an answer sent a moment before the oldest stored reply is left out.
    lookup = AsyncMock(return_value=([], "2026-12-01T12:00:06.000001Z"))
    out = await _fallback(HISTORY, None, marks_lookup=lookup)
    assert "your shipping address is noted" not in out
    no_rows = AsyncMock(return_value=([], None))
    out = await _fallback(HISTORY, None, marks_lookup=no_rows)
    assert not any(c in out for c in ("your shipping address is noted", "status update"))


async def test_channel_reply_marks_since_reads_only_this_channels_marked_replies(store):
    from app.repo_access import encode_restricted_marks
    mark = {(5, 77, "full")}
    await store.log_llm_message(None, 3, SCOPE, CHANNEL, "assistant", "a", restricted_repos=mark)
    await store.log_llm_message(None, 3, SCOPE, CHANNEL, "assistant", "b")
    await store.log_llm_message(None, 3, SCOPE, 456, "assistant", "c", restricted_repos={(6, 1, "full")})
    await store.log_llm_message(None, 3, 2, CHANNEL, "assistant", "d", restricted_repos={(7, 1, "full")})
    got, earliest = await store.get_channel_reply_marks_since(SCOPE, CHANNEL, "2000-01-01T00:00:00Z")
    assert got == [encode_restricted_marks(mark)]
    assert earliest and earliest.startswith("20")
    got, _ = await store.get_channel_reply_marks_since(SCOPE, CHANNEL, "9999-01-01T00:00:00Z")
    assert got == []
    assert (await store.get_channel_reply_marks_since(SCOPE, 789, "2000-01-01T00:00:00Z")) == ([], None)
