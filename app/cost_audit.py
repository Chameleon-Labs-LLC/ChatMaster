"""Token and cost auditing for every model call (issue 10).

One litellm callback sees every completion and embedding call the bot
makes, wherever it is made, and stores one ``llm_usage`` row per call:
who and where it was for, the model, the token counts and litellm's cost
estimate. No message content is stored.

Who a call is for travels in a context variable set at the start of a chat
turn (``usage_scope``); a task started from that turn inherits it. A call
made outside any scope is stored as unattributed (scope 0, user 0).

A failed write is logged and never reaches the reply.
"""
from __future__ import annotations

import contextvars
import csv
import io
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


def make_recorder(storage):
    """A litellm callback that stores one row per successful model call."""
    from litellm.integrations.custom_logger import CustomLogger

    class UsageRecorder(CustomLogger):
        async def async_log_success_event(self, kwargs, response_obj, start_time, end_time):
            try:
                row = usage_row(kwargs or {}, response_obj)
                if row is not None:
                    await storage.record_llm_usage(**row)
            except Exception:
                log.warning("Could not record model usage", exc_info=True)

    return UsageRecorder()


_installed: Any = None


def install(storage) -> bool:
    """Register the recorder with litellm once. False when litellm is not
    importable (the chatbot is disabled then, so there is nothing to count)."""
    global _installed
    try:
        import litellm
    except Exception:
        return False
    if _installed is not None:
        callbacks = [c for c in (litellm.callbacks or []) if c is not _installed]
    else:
        callbacks = list(litellm.callbacks or [])
    _installed = make_recorder(storage)
    callbacks.append(_installed)
    litellm.callbacks = callbacks
    return True


def uninstall() -> None:
    global _installed
    if _installed is None:
        return
    try:
        import litellm
        litellm.callbacks = [c for c in (litellm.callbacks or []) if c is not _installed]
    except Exception:
        log.debug("litellm not importable while removing the usage recorder", exc_info=True)
    _installed = None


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
