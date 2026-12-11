"""Regression: the current user message must reach the LLM exactly once.

on_message stores the incoming message in llm_messages, then reads history
back from the DB and appends the live message itself. The DB read used to
include the just-stored row, so the model got the same user turn twice in a
row; Anthropic and Gemini merge consecutive user turns, and users saw the bot
report their messages "doubled" ("now?now?"). The read now excludes the
stored row by its primary key (Storage.log_llm_message returns it).
"""

from types import SimpleNamespace

import pytest

from app.discord_client import BBSBot
from app.storage import Storage
from tests.test_fresh_chat_isolation import _builder_fake

SCOPE, CHANNEL, TRACK = 1, 123, "1:123:0:3#abc"


@pytest.fixture
async def store(tmp_path):
    s = Storage(str(tmp_path / "t.sqlite3"))
    await s.init()
    return s


async def _log(store, role, content, user_id=3, conversation_id=TRACK, report=False):
    return await store.log_llm_message(
        None, user_id, SCOPE, CHANNEL, role, content,
        is_report_context=report, conversation_id=conversation_id,
    )


async def test_exclude_id_leaves_out_the_current_message(store):
    await _log(store, "user", "ping")
    await _log(store, "assistant", "Pong!")
    current_id = await _log(store, "user", "now?")

    rows = await store.get_llm_messages_for_channel(
        SCOPE, CHANNEL, limit=50, conversation_id=TRACK, exclude_id=current_id
    )
    assert [(r[1], r[2]) for r in rows] == [("assistant", "Pong!"), ("user", "ping")]


async def test_exclude_id_is_exact_when_another_user_writes_in_between(store):
    # Channel-wide recall: another user's row lands after ours but before the read
    await _log(store, "user", "older", conversation_id=None)
    current_id = await _log(store, "user", "now?", conversation_id=None)
    await _log(store, "user", "someone else", user_id=4, conversation_id=None)

    rows = await store.get_llm_messages_for_channel(
        SCOPE, CHANNEL, limit=10, exclude_id=current_id
    )
    assert [r[2] for r in rows] == ["someone else", "older"]


async def test_exclude_id_never_drops_an_earlier_identical_turn(store):
    # A user really sending the same text twice keeps the earlier turn
    await _log(store, "user", "now?")
    current_id = await _log(store, "user", "now?")

    rows = await store.get_llm_messages_for_channel(
        SCOPE, CHANNEL, limit=10, conversation_id=TRACK, exclude_id=current_id
    )
    assert [(r[1], r[2]) for r in rows] == [("user", "now?")]


async def test_report_rows_stay_filtered_with_exclude_id(store):
    await _log(store, "user", "normal")
    await _log(store, "user", "report draft", report=True)
    current_id = await _log(store, "user", "now?")

    rows = await store.get_llm_messages_for_channel(
        SCOPE, CHANNEL, limit=10, conversation_id=TRACK, exclude_id=current_id
    )
    assert [r[2] for r in rows] == ["normal"]


async def test_no_exclude_id_keeps_previous_behaviour(store):
    await _log(store, "user", "ping")
    await _log(store, "user", "now?")
    rows = await store.get_llm_messages_for_channel(SCOPE, CHANNEL, conversation_id=TRACK)
    assert [r[2] for r in rows] == ["now?", "ping"]


async def test_db_track_builder_passes_the_current_row_id():
    fake, channel = _builder_fake(db_messages=[("t", "assistant", "Pong!")])
    current = SimpleNamespace(guild=SimpleNamespace(id=SCOPE), channel=SimpleNamespace(id=CHANNEL))
    await BBSBot._build_conversation_from_channel(
        fake,
        channel=channel,
        current_message=current,
        model_name="gpt-4o",
        conversation_id=TRACK,
        current_msg_db_id=42,
    )
    kwargs = fake.storage.get_llm_messages_for_channel.await_args.kwargs
    assert kwargs["exclude_id"] == 42
