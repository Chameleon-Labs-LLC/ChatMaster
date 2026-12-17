"""Resolve whether to show thinking messages, and the pause before the answer.

A user's own ``/claude`` choice wins. Otherwise the bot-wide default from the
``llm`` section of ``config.yaml`` applies (``thinking_messages_enabled`` and
``thinking_delay_seconds``). Kept free of Discord and storage so it can be
unit-tested on its own.
"""

from __future__ import annotations

import math
from typing import Any, Mapping

BUILT_IN_ENABLED = True
BUILT_IN_DELAY = 1.0
MIN_DELAY = 0.0
MAX_DELAY = 10.0


def clamp_delay(delay: float) -> float:
    """Clamp a delay to the allowed range (0-10 seconds)."""
    return max(MIN_DELAY, min(float(delay), MAX_DELAY))


def _parse_delay(raw: Any) -> float | None:
    """Return ``raw`` as a finite float, or None when it is missing or unusable."""
    if raw is None or raw == "":
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(value):
        return None
    return value


def default_thinking(cfg_llm: Any) -> tuple[bool, float]:
    """The bot-wide default from config, or the built-in values without one."""
    enabled = getattr(cfg_llm, "thinking_messages_enabled", BUILT_IN_ENABLED)
    delay = _parse_delay(getattr(cfg_llm, "thinking_delay_seconds", BUILT_IN_DELAY))
    if delay is None:
        delay = BUILT_IN_DELAY
    return bool(enabled), clamp_delay(delay)


def resolve_thinking(
    user_opts: Mapping[str, Any] | None, cfg_llm: Any
) -> tuple[bool, float]:
    """Return ``(enabled, delay_seconds)`` for one user.

    ``user_opts`` is the user's option map from ``Storage.get_user_options``
    (values are strings: ``thinking_enabled`` is "1" or "0"). A missing or
    unreadable user value falls back to the config default.
    """
    default_enabled, default_delay = default_thinking(cfg_llm)
    opts = user_opts or {}

    raw_enabled = opts.get("thinking_enabled")
    if raw_enabled == "1":
        enabled = True
    elif raw_enabled == "0":
        enabled = False
    else:
        enabled = default_enabled

    delay = _parse_delay(opts.get("thinking_delay"))
    delay = default_delay if delay is None else clamp_delay(delay)
    return enabled, delay
