"""PR 119 review (Greptile): /privacy delete removes the member's unfiled
report drafts and their first-message log entries, and a chat turn in
flight during the delete cannot store a new draft or entry for them."""
from __future__ import annotations

import asyncio
import inspect

import pytest

from app import privacy_gate
from app.discord_client import BBSBot
from app.storage import (
    UNFILED_DRAFT_EVENTS_DELETE_SQL,
    UNFILED_DRAFTS_DELETE_SQL,
    MemberDataDeleted,
    Storage,
)

MEMBER, OTHER = 3, 7


def _delete(member: int) -> None:
    privacy_gate.DELETE_GEN[member] = privacy_gate.DELETE_GEN.get(member, 0) + 1


async def _store(tmp_path):
    st = Storage(str(tmp_path / "d.db"))
    await st.init()
    return st


async def _event(st, draft_id, user_id, text="first"):
    return await st.create_report_start_event(
        draft_id=draft_id, guild_id=1, user_id=user_id, channel_id=2,
        thread_id=None, project=None, category="bug", first_message=text,
        relevance="software",
    )


async def _rows(st, sql, *args):
    async with st.get_connection() as db:
        cur = await db.execute(sql, args)
        return [tuple(r) for r in await cur.fetchall()]


def test_privacy_delete_runs_the_draft_deletes():
    src = inspect.getsource(BBSBot)
    assert "UNFILED_DRAFT_EVENTS_DELETE_SQL" in src
    assert "UNFILED_DRAFTS_DELETE_SQL" in src
    # Entries first: they find their drafts by the member's unfiled drafts.
    assert src.index("execute(UNFILED_DRAFT_EVENTS_DELETE_SQL") < src.index(
        "execute(UNFILED_DRAFTS_DELETE_SQL")
    assert "unfiled report drafts deleted" in src


async def test_the_deletes_take_unfiled_drafts_and_keep_filed_and_others(tmp_path):
    st = await _store(tmp_path)
    try:
        active = await st.create_report_draft(1, MEMBER, 2, description="my words")
        filed = await st.create_report_draft(1, MEMBER, 2, title="t", description="d", closed=True)
        elsewhere = await st.create_report_draft(9, MEMBER, 8, description="other server")
        theirs = await st.create_report_draft(1, OTHER, 2, description="theirs")
        for d, u in ((active, MEMBER), (filed, MEMBER), (elsewhere, MEMBER), (theirs, OTHER)):
            await _event(st, d, u)
        async with st.get_connection() as db:
            await db.execute(UNFILED_DRAFT_EVENTS_DELETE_SQL, (str(MEMBER),))
            await db.execute(UNFILED_DRAFTS_DELETE_SQL, (str(MEMBER),))
            await db.commit()
        left = {r[0] for r in await _rows(st, "SELECT id FROM report_drafts")}
        assert left == {filed, theirs}
        events = {r[0] for r in await _rows(st, "SELECT draft_id FROM report_start_events")}
        assert events == {filed, theirs}
    finally:
        await st.close_all_connections(checkpoint=False)


async def test_a_turn_cannot_store_a_draft_or_entry_after_the_delete(tmp_path):
    st = await _store(tmp_path)
    try:
        async def _turn():
            privacy_gate.start_turn(MEMBER)
            before = await st.create_report_draft(1, MEMBER, 2, description="before")
            _delete(MEMBER)
            # The delete removed the draft under the member's lock.
            async with st.get_connection() as db:
                await db.execute(UNFILED_DRAFT_EVENTS_DELETE_SQL, (str(MEMBER),))
                await db.execute(UNFILED_DRAFTS_DELETE_SQL, (str(MEMBER),))
                await db.commit()
            with pytest.raises(MemberDataDeleted):
                await st.create_report_draft(1, MEMBER, 2, description="after")
            await _event(st, before, MEMBER, "late entry")
            updated = await st.update_report_draft(before, description="late answer")
            # Another member's draft in the same turn is not held back.
            theirs = await st.create_report_draft(1, OTHER, 2, description="theirs")
            return updated, theirs

        updated, theirs = await asyncio.create_task(_turn())
        assert not updated
        assert await _rows(st, "SELECT user_id, description FROM report_drafts") == [
            (str(OTHER), "theirs")]
        assert await _rows(st, "SELECT draft_id FROM report_start_events") == []
        assert theirs
    finally:
        await st.close_all_connections(checkpoint=False)
