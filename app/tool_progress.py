"""Compact tool progress: one progress-message line for all of a reply's lookups.

Used when ``llm.show_tool_progress`` is false. Instead of a "Tool call" and a
"Tool result" line per tool call, the progress message keeps a single line
that is rewritten in place with a running count. Pure; used by
``BBSBot.on_message``.
"""
from __future__ import annotations

from typing import List, Optional


def tool_progress_summary(count: int) -> str:
    """The summary line after ``count`` lookups (count >= 1)."""
    if count <= 1:
        return "🔎 Looking things up"
    return f"🔎 Looking things up ({count} lookups)"


def record_tool_lookup(entries: List[str], index: Optional[int], count: int) -> int:
    """Put the summary for ``count`` lookups into ``entries``.

    The first call appends the line; later calls rewrite it at ``index``, so
    lines other steps add meanwhile keep their places. Returns the line's index
    for the next call."""
    summary = tool_progress_summary(count)
    if index is None or not 0 <= index < len(entries):
        entries.append(summary)
        return len(entries) - 1
    entries[index] = summary
    return index
