"""Token and cost auditing for every model call (issue 10).

One litellm callback sees every completion and embedding call the bot
makes, wherever it is made, and stores one ``llm_usage`` row per call:
who and where it was for, the model, the token counts and litellm's cost
estimate. No message content is stored. It is a best-effort estimate:
litellm runs callbacks from a bounded background queue, so rows can be
dropped under heavy load or at shutdown, and a call made only inside a
button callback is stored as unattributed. Calls that do not go through
litellm, such as the report decision model's own HTTP API, are not counted.

Who a call is for travels in a context variable set at the start of a chat
turn (``usage_scope``); a task started from that turn inherits it. A call
made outside any scope is stored as unattributed (scope 0, user 0).

A failed write is logged and never reaches the reply.
"""
from __future__ import annotations

import contextvars
import csv
import io
import asyncio
import weakref
import logging
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Iterable, Optional

log = logging.getLogger(__name__)

GROUPINGS = ("user", "model", "channel", "feature", "day")

# Leading characters a spreadsheet reads as a formula.
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


@dataclass(frozen=True)
class UsageScope:
    """Who and what a model call is for."""
    scope_id: int = 0
    channel_id: int = 0
    user_id: int = 0
    feature: str = "background"


_UNATTRIBUTED = UsageScope()
_scope: contextvars.ContextVar[UsageScope] = contextvars.ContextVar("llm_usage_scope", default=_UNATTRIBUTED)


def current_scope() -> UsageScope:
    return _scope.get()


def set_usage_scope(*, scope_id: int | None, channel_id: int | None, user_id: int | None,
                    feature: str = "chat") -> contextvars.Token:
    """Attribute the model calls of the current task (and tasks it starts)."""
    return _scope.set(UsageScope(int(scope_id or 0), int(channel_id or 0), int(user_id or 0), feature))


def set_usage_feature(feature: str) -> contextvars.Token:
    """Change only the feature of the current scope (for example ``report``)."""
    now = _scope.get()
    return _scope.set(UsageScope(now.scope_id, now.channel_id, now.user_id, feature))


def set_background_scope() -> contextvars.Token:
    """Mark the current task's calls as unattributed. For a long-lived
    worker that a command or chat turn may start: without this it would
    inherit that one server's scope and bill other servers' work to it."""
    return _scope.set(_UNATTRIBUTED)


@contextmanager
def usage_scope(*, scope_id: int | None, channel_id: int | None, user_id: int | None, feature: str = "chat"):
    token = set_usage_scope(scope_id=scope_id, channel_id=channel_id, user_id=user_id, feature=feature)
    try:
        yield
    finally:
        _scope.reset(token)


def _int(value: Any) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def _get(obj: Any, key: str) -> Any:
    if obj is None:
        return None
    if isinstance(obj, dict):
        return obj.get(key)
    return getattr(obj, key, None)


def usage_row(kwargs: dict, response: Any, scope: UsageScope | None = None) -> dict | None:
    """The ``llm_usage`` values for one finished litellm call, or None when
    the response carries no usage at all (nothing to count)."""
    usage = _get(response, "usage")
    prompt = _int(_get(usage, "prompt_tokens"))
    completion = _int(_get(usage, "completion_tokens"))
    total = _int(_get(usage, "total_tokens")) or prompt + completion
    if usage is None or not (prompt or completion or total):
        return None
    cached = _int(_get(_get(usage, "prompt_tokens_details"), "cached_tokens")) or _int(
        _get(usage, "cache_read_input_tokens"))
    reasoning = _int(_get(_get(usage, "completion_tokens_details"), "reasoning_tokens"))
    cost = kwargs.get("response_cost")
    try:
        cost = None if cost is None else float(cost)
    except (TypeError, ValueError):
        cost = None
    if cost is not None and cost < 0:
        cost = None
    scope = scope or current_scope()
    call_type = str(kwargs.get("call_type") or "")
    feature = "embedding" if "embedding" in call_type else scope.feature
    provider = str(kwargs.get("custom_llm_provider") or "")
    model = str(kwargs.get("model") or _get(response, "model") or "unknown")
    return {
        "scope_id": scope.scope_id,
        "channel_id": scope.channel_id,
        "user_id": scope.user_id,
        "feature": feature,
        "provider": provider[:64],
        "model": model[:200],
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "cached_tokens": cached,
        "reasoning_tokens": reasoning,
        "total_tokens": total,
        "cost_usd": cost,
        "price_source": "litellm" if cost is not None else None,
    }


# Members who ran /privacy delete while this process runs. A call already in
# flight when the deletion committed still carries their id in its scope;
# its row is written without the user and channel (CodeRabbit on PR 81).
# In memory only: a restart ends every call that was in flight.
_forgotten: set[int] = set()


def forget_user(user_id: int) -> None:
    """From now on, usage rows never name ``user_id`` or its channel."""
    _forgotten.add(int(user_id))


# Held across the recorder's check and write, and across a deletion's mark
# and anonymise step, so no row checked before a deletion lands after it.
# One per event loop (the bot runs one; tests start several).
_write_locks: "weakref.WeakKeyDictionary" = weakref.WeakKeyDictionary()


def _lock() -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    lock = _write_locks.get(loop)
    if lock is None:
        lock = _write_locks[loop] = asyncio.Lock()
    return lock


async def forget_and_anonymize(storage, user_id: int) -> None:
    """For /privacy delete: mark ``user_id`` and detach their stored rows,
    with no usage write in between."""
    async with _lock():
        forget_user(user_id)
        await storage.anonymize_llm_usage_user(user_id)


def _without_forgotten(row: dict) -> dict:
    if row.get("user_id") and int(row["user_id"]) in _forgotten:
        return {**row, "user_id": 0, "channel_id": 0}
    return row


def make_recorder(storage):
    """A litellm callback that stores one row per successful model call."""
    from litellm.integrations.custom_logger import CustomLogger

    class UsageRecorder(CustomLogger):
        async def async_log_success_event(self, kwargs, response_obj, start_time, end_time):
            try:
                row = usage_row(kwargs or {}, response_obj)
                if row is not None:
                    async with _lock():
                        await storage.record_llm_usage(**_without_forgotten(row))
            except Exception:
                log.warning("Could not record model usage", exc_info=True)

    return UsageRecorder()


_installed: Any = None


# litellm copies an entry of ``litellm.callbacks`` into these lists on the
# first call it makes, so removing a recorder means removing it from all.
_CALLBACK_LISTS = (
    "callbacks", "success_callback", "_async_success_callback",
    "failure_callback", "_async_failure_callback", "input_callback",
)


def _remove_everywhere(litellm, recorder) -> None:
    for name in _CALLBACK_LISTS:
        current = getattr(litellm, name, None)
        if isinstance(current, list) and any(c is recorder for c in current):
            setattr(litellm, name, [c for c in current if c is not recorder])


def install(storage) -> bool:
    """Register the recorder with litellm once. False when litellm is not
    importable (the chatbot is disabled then, so there is nothing to count).
    A second install replaces the first, so no call is counted twice."""
    global _installed
    try:
        import litellm
    except Exception:
        return False
    if _installed is not None:
        _remove_everywhere(litellm, _installed)
    _installed = make_recorder(storage)
    litellm.callbacks = [*(litellm.callbacks or []), _installed]
    return True


def uninstall() -> None:
    global _installed
    if _installed is None:
        return
    try:
        import litellm
        _remove_everywhere(litellm, _installed)
    except Exception:
        log.debug("litellm not importable while removing the usage recorder", exc_info=True)
    _installed = None


def viewer_ids_for(guild_id: int | None, everywhere: Iterable[int],
                   by_server: dict | None) -> list[int]:
    """Configured cost viewers for one server: the server's own list plus
    any listed for every server."""
    ids = [int(u) for u in (everywhere or [])]
    if guild_id is not None and by_server:
        ids.extend(int(u) for u in by_server.get(int(guild_id), []) or [])
    return ids


def stamp(value) -> str:
    """The fixed-width UTC text ``llm_usage.created_at`` is stored and
    compared in: always microseconds and a ``Z``, so text order is time
    order (a row at a whole second never sorts after a fractional bound)."""
    from datetime import timezone
    if value.tzinfo is not None:
        value = value.astimezone(timezone.utc).replace(tzinfo=None)
    return value.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


class PeriodError(ValueError):
    """A date the cost commands cannot read."""


def parse_period(start: str | None, end: str | None, days: int, now) -> tuple[str | None, str | None, str]:
    """ISO bounds (UTC, the stored form) and a label for a cost read.

    A date is ``YYYY-MM-DD`` or an ISO date-time; one with an offset is
    turned into UTC. ``end`` given as a date covers that whole day. A date
    that cannot be read raises PeriodError rather than being dropped."""
    from datetime import datetime, timedelta, timezone

    def _parse(text: str | None, name: str):
        if text is None or not text.strip():
            return None
        try:
            value = datetime.fromisoformat(text.strip().replace("Z", "+00:00"))
        except ValueError:
            raise PeriodError(f"`{name}` must be a date like 2026-12-01 (UTC)") from None
        if value.tzinfo is not None:
            value = value.astimezone(timezone.utc).replace(tzinfo=None)
        return value

    start_dt, end_dt = _parse(start, "start"), _parse(end, "end")
    if end_dt is not None and len(end.strip()) == 10:
        try:
            end_dt = end_dt + timedelta(days=1)
        except OverflowError:
            raise PeriodError("`end` is too far in the future") from None
    if start_dt is not None and end_dt is not None and start_dt >= end_dt:
        raise PeriodError("`start` must be before `end`")
    if start_dt is None and end_dt is None:
        days = max(1, min(3650, int(days)))
        start_dt = now.replace(tzinfo=None) - timedelta(days=days)
        label = f"last {days} day{'s' if days != 1 else ''}"
    else:
        # Built from the parsed values, never the typed text: a label goes in
        # an embed title and replies (council review of PR 81).
        def _show(value, text, fallback):
            if value is None:
                return fallback
            if len(text.strip()) == 10:
                return text.strip()
            return value.strftime("%Y-%m-%d %H:%M UTC")
        label = (f"{_show(start_dt, start or '', 'the beginning')} to "
                 f"{_show(_parse(end, 'end'), end or '', 'now')}")

    def _iso(value):
        return stamp(value) if value is not None else None

    return _iso(start_dt), _iso(end_dt), label


def safe_label(text) -> str:
    """A name for inline code in an embed: no backticks to break it."""
    return str(text).replace("`", "'")


def can_view_costs(*, is_bot_admin: bool, is_discord_admin: bool, user_id: int,
                   role_ids: Iterable[int], viewer_user_ids: Iterable[int],
                   viewer_role_ids: Iterable[int]) -> bool:
    """Bot admins, server administrators and the configured users and roles."""
    if is_bot_admin or is_discord_admin:
        return True
    if int(user_id) in {int(u) for u in viewer_user_ids}:
        return True
    return bool({int(r) for r in role_ids} & {int(r) for r in viewer_role_ids})


def csv_cell(value: Any) -> Any:
    """A cell that a spreadsheet will not run as a formula."""
    if isinstance(value, str) and value.startswith(_FORMULA_PREFIXES):
        return "'" + value
    return value


def to_csv(header: list[str], rows: Iterable[Iterable[Any]]) -> bytes:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(header)
    for row in rows:
        writer.writerow(["" if v is None else csv_cell(v) for v in row])
    return buf.getvalue().encode("utf-8")


def format_cost(cost: Optional[float]) -> str:
    if cost is None:
        return "unpriced"
    if cost and cost < 0.01:
        return f"${cost:.4f}"
    return f"${cost:,.2f}"


def format_tokens(n: int) -> str:
    return f"{int(n or 0):,}"
