"""Token and cost auditing for every model call (issue 10).

One litellm callback sees every completion and embedding call the bot
makes, wherever it is made, and stores one ``llm_usage`` row per call:
who and where it was for, the model, the token counts and an estimated
cost, from the model registry's published prices (``app/model_prices``) or,
for a model the registry does not price, litellm's estimate. No message content is stored. It is a best-effort estimate:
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
from dataclasses import dataclass, replace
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
    # How many /privacy delete runs had finished when the scope was set. A
    # deletion blanks only rows whose scope is older than it (council review
    # of 9b5803d): a call the member starts afterwards is theirs again.
    epoch: int = 0


_UNATTRIBUTED = UsageScope()
_scope: contextvars.ContextVar[UsageScope] = contextvars.ContextVar("llm_usage_scope", default=_UNATTRIBUTED)


def current_scope() -> UsageScope:
    return _scope.get()


def set_usage_scope(*, scope_id: int | None, channel_id: int | None, user_id: int | None,
                    feature: str = "chat") -> contextvars.Token:
    """Attribute the model calls of the current task (and tasks it starts)."""
    return _scope.set(UsageScope(int(scope_id or 0), int(channel_id or 0), int(user_id or 0), feature,
                                 _deletions))


def set_usage_feature(feature: str) -> contextvars.Token:
    """Change only the feature of the current scope (for example ``report``)."""
    return _scope.set(replace(_scope.get(), feature=feature))


def set_usage_channel(channel_id: int | None) -> contextvars.Token:
    """Change only the channel of the current scope, as when a reply moves
    into a thread. The deletion epoch is kept (CodeRabbit on PR 81)."""
    return _scope.set(replace(_scope.get(), channel_id=int(channel_id or 0)))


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
    scope = scope or current_scope()
    call_type = str(kwargs.get("call_type") or "")
    feature = "embedding" if "embedding" in call_type else scope.feature
    provider = str(kwargs.get("custom_llm_provider") or "")
    model = str(kwargs.get("model") or _get(response, "model") or "unknown")
    # The model registry's published prices first (Leland, PR 81); litellm's
    # own estimate only for a model the registry has no price for.
    from app import model_prices
    price = model_prices.lookup(model) or model_prices.lookup(str(_get(response, "model") or ""))
    if price is not None:
        cost, source = price.cost(prompt, completion, cached), model_prices.PRICE_SOURCE
    else:
        cost, source = kwargs.get("response_cost"), "litellm"
        try:
            cost = None if cost is None else float(cost)
        except (TypeError, ValueError):
            cost = None
        if cost is not None and cost < 0:
            cost = None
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
        "price_source": source if cost is not None else None,
    }


# Members who ran /privacy delete while this process runs, each with the
# deletion count when theirs finished. A call already in flight then still
# carries their id in a scope set before it; its row is written without the
# user and channel (CodeRabbit on PR 81). A scope set after the deletion is
# newer, so the member's later calls are attributed as usual. In memory only:
# a restart ends every call that was in flight.
_deletions: int = 0
_forgotten: dict[int, int] = {}


def forget_user(user_id: int) -> None:
    """Rows from scopes set before now never name ``user_id`` or its channel."""
    global _deletions
    _deletions += 1
    _forgotten[int(user_id)] = _deletions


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


def _without_forgotten(row: dict, scope: UsageScope) -> dict:
    user = int(row.get("user_id") or 0)
    if user and scope.epoch < _forgotten.get(user, 0):
        return {**row, "user_id": 0, "channel_id": 0}
    return row


def make_recorder(storage):
    """A litellm callback that stores one row per successful model call."""
    from litellm.integrations.custom_logger import CustomLogger

    class UsageRecorder(CustomLogger):
        # Set by ``shutdown`` under the write lock: a callback litellm had
        # already queued must not reopen storage once it is closed.
        closed = False

        async def async_log_success_event(self, kwargs, response_obj, start_time, end_time):
            try:
                scope = current_scope()
                row = usage_row(kwargs or {}, response_obj, scope)
                if row is not None:
                    async with _lock():
                        if self.closed:
                            return
                        await storage.record_llm_usage(**_without_forgotten(row, scope))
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


async def shutdown(timeout: float = 5.0) -> None:
    """Remove the recorder and wait for a write in progress, so storage can
    close. Later callbacks see ``closed`` under the lock and write nothing.
    The wait is bounded: shutdown never hangs on a slow write."""
    recorder = _installed
    uninstall()
    if recorder is None:
        return
    lock = _lock()
    try:
        await asyncio.wait_for(lock.acquire(), timeout)
    except asyncio.TimeoutError:
        recorder.closed = True
        log.warning("A model usage write was still running at shutdown")
        return
    try:
        recorder.closed = True
    finally:
        lock.release()


def uninstall() -> None:
    global _installed
    if _installed is None:
        return
    _installed.closed = True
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
    # The year by hand: strftime("%Y") does not zero-pad years below 1000
    # on Linux, which would break the text order (council review of 9b5803d).
    return f"{value.year:04d}" + value.strftime("-%m-%dT%H:%M:%S.%fZ")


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
            try:
                value = value.astimezone(timezone.utc).replace(tzinfo=None)
            except OverflowError:
                # 0001-01-01T00:00+14:00 is before the first day in UTC.
                raise PeriodError(f"`{name}` is outside the calendar in UTC") from None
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
