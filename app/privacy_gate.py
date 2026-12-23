"""Keeps a member's stored data deleted once /privacy delete has run (ops #182).

Each member has a deletion generation and a write lock. /privacy delete
holds the lock while it bumps the generation and deletes. A chat turn
records the generations of the members it writes for when it starts
(``start_turn``). Each of its writes that names such a member then runs
under that member's lock and is skipped once a delete has run since the
turn began (``turn_write_allowed``). A turn already in flight can then no
longer store the member's words or id after the delete removed them, the
way a row-end job could before (PR 117).

The turn's generations live in a context variable. Every task the turn
starts inherits them, so a background write it starts is held to the same
check. Code that takes the lock itself (row-end jobs) calls ``leave_turn``
first: the lock is not reentrant.
"""

from __future__ import annotations

import asyncio
import contextvars
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator

# How many times each member has run /privacy delete in this process.
DELETE_GEN: dict[int, int] = {}
# When each member last ran it (time.time()), for work that did not start
# as a chat turn: a slash command's completion log (PR 119 council).
DELETED_AT: dict[int, float] = {}
_LOCKS: dict[tuple[Any, int], asyncio.Lock] = {}
_TURN: contextvars.ContextVar[dict[int, int] | None] = contextvars.ContextVar(
    "privacy_turn", default=None
)


def write_lock(member: int) -> asyncio.Lock:
    """One lock per member and event loop."""
    k = (asyncio.get_running_loop(), int(member))
    lock = _LOCKS.get(k)
    if lock is None:
        lock = _LOCKS[k] = asyncio.Lock()
    return lock


def mark_deleted(member: int) -> None:
    """Called by /privacy delete while it holds the member's lock."""
    import time

    m = int(member)
    DELETE_GEN[m] = DELETE_GEN.get(m, 0) + 1
    DELETED_AT[m] = time.time()


def began_before_delete(member: Any, started_at: float | None) -> bool:
    """Whether work for the member that started at ``started_at`` (a unix
    time) began before their latest /privacy delete in this process."""
    try:
        m = int(member or 0)
    except (TypeError, ValueError):
        return False
    at = DELETED_AT.get(m)
    return at is not None and started_at is not None and float(started_at) <= at


def start_turn(*members: Any) -> None:
    """Record, for the current task and the tasks it starts, the deletion
    generation of each member this turn writes for."""
    seen: dict[int, int] = {}
    for m in members:
        try:
            m = int(m or 0)
        except (TypeError, ValueError):
            continue
        if m:
            seen[m] = DELETE_GEN.get(m, 0)
    _TURN.set(seen or None)


def leave_turn() -> None:
    """Stop holding the current task's writes to a turn's generations."""
    _TURN.set(None)


def deleted_since_turn(member: Any) -> bool:
    """Whether the member ran /privacy delete after this task's turn began.
    No lock: for a check whose write is settled by the delete itself."""
    seen = _TURN.get()
    try:
        m = int(member or 0)
    except (TypeError, ValueError):
        return False
    return bool(seen) and m in seen and DELETE_GEN.get(m, 0) != seen[m]


@asynccontextmanager
async def turn_write_allowed(member: Any) -> AsyncIterator[bool]:
    """Yields whether a write naming ``member`` may go ahead. Outside a
    turn, or for a member the turn did not record, it always may. Inside,
    the write runs under the member's lock, so it lands wholly before a
    delete (which then removes it) or sees the delete and is skipped."""
    seen = _TURN.get()
    try:
        m = int(member or 0)
    except (TypeError, ValueError):
        m = 0
    if not seen or m not in seen:
        yield True
        return
    async with write_lock(m):
        yield DELETE_GEN.get(m, 0) == seen[m]
