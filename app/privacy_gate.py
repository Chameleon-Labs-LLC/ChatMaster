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
from contextlib import asynccontextmanager, contextmanager
from typing import Any, AsyncIterator

# How many times each member has run /privacy delete in this process.
DELETE_GEN: dict[int, int] = {}
# Members whose /privacy delete is running now (under their lock).
DELETING: set[int] = set()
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
    """Called by /privacy delete while it holds the member's lock; pair it
    with finish_delete."""
    m = int(member)
    DELETE_GEN[m] = DELETE_GEN.get(m, 0) + 1
    DELETING.add(m)


def finish_delete(member: int) -> None:
    DELETING.discard(int(member))


def turn_gen(member: Any) -> int:
    """The member's deletion generation as this task's turn recorded it,
    or the current one outside a turn: work a turn schedules (a retried
    write) is held to the turn's start, not to when it was scheduled."""
    m = int(member or 0)
    seen = _TURN.get()
    if seen and m in seen:
        return seen[m]
    return DELETE_GEN.get(m, 0)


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


@contextmanager
def turn_for(*members: Any):
    """A turn for background work done on members' behalf (an idle
    session's end marker), restored afterwards: its writes for them stop
    once they delete their data (PR 119 council)."""
    seen: dict[int, int] = {}
    for m in members:
        try:
            m = int(m or 0)
        except (TypeError, ValueError):
            continue
        if m:
            # Background work that begins while the member's delete runs
            # holds data from before it: it writes nothing (PR 119 council).
            seen[m] = -1 if m in DELETING else DELETE_GEN.get(m, 0)
    token = _TURN.set(seen or None)
    try:
        yield
    finally:
        _TURN.reset(token)


def join_turn(member: Any, gen: int | None = None) -> None:
    """Add a member to the current task's turn, at their present
    generation (a bridged command run for a requester), or at ``gen``, the
    one recorded when their words were taken (a queued interjection)."""
    try:
        m = int(member or 0)
    except (TypeError, ValueError):
        return
    if not m:
        return
    seen = dict(_TURN.get() or {})
    seen.setdefault(m, DELETE_GEN.get(m, 0) if gen is None else int(gen))
    _TURN.set(seen)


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


def turn_member_deleted() -> bool:
    """Whether any member this task's turn recorded has run /privacy
    delete since it began."""
    seen = _TURN.get()
    return bool(seen) and any(DELETE_GEN.get(m, 0) != g for m, g in seen.items())


class TurnDeletedFilter:
    """A logging filter: a turn whose member ran /privacy delete meanwhile
    writes nothing more to the interaction log about them (PR 119
    council). Logging calls run in the turn's own task, so the check sees
    its generations."""

    def filter(self, record) -> bool:  # noqa: D401 - logging.Filter API
        return not turn_member_deleted()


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
