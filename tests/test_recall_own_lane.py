"""Recall ("remember", "earlier") reads only the requester's own lane (#55).

A channel lane's route (``guild:channel:thread:user``) names its user, and each
session adds ``#<instance>``. ``Storage.get_llm_messages_for_channel`` with
``route_id`` must return that route's rows from every session, and no other
user's rows in the same channel.
"""

import pytest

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


async def test_no_route_keeps_the_old_channel_wide_read(store):
    await _log(store, "mine", f"{MINE}#aaa")
    await _log(store, "theirs", f"{OTHER}#ccc", user_id=4)
    assert await _recall(store, None) == {"mine", "theirs"}
