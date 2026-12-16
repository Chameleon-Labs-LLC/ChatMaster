"""In-memory spam-burst detection for ChatMaster.

Pure logic (no Discord imports) so it is unit-testable in isolation.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Callable, Optional

from app.time_utils import parse_stored_timestamp, to_discord_timestamp

_WS_RE = re.compile(r"\s+")


@dataclass
class MsgRecord:
    author_id: int
    channel_id: int
    message_id: int
    created_at: datetime
    fingerprint: str
    jump_url: str
    snippet: str


def normalize_text(text: str) -> str:
    """Lowercase, collapse whitespace, strip."""
    return _WS_RE.sub(" ", (text or "").strip().lower())


def fingerprint_parts(text: str, attachment_names: list[str], urls: list[str]) -> str:
    """Return a comparable fingerprint for a message.

    Uses normalized text when present; otherwise a stable hash of the sorted
    attachment names + urls (link/image-only raids). Empty string if nothing.
    """
    norm = normalize_text(text)
    if norm:
        return norm
    parts = sorted([*(attachment_names or []), *(urls or [])])
    if not parts:
        return ""
    digest = hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()
    return f"h:{digest}"


def similar(a: str, b: str) -> float:
    """Similarity ratio in [0, 1]. Hash fingerprints match only when equal."""
    if not a or not b:
        return 0.0
    if a.startswith("h:") or b.startswith("h:"):
        return 1.0 if a == b else 0.0
    from difflib import SequenceMatcher
    return SequenceMatcher(None, a, b).ratio()


class MessageBuffer:
    """In-memory rolling log of recent messages, keyed (guild_id, author_id)."""

    def __init__(self, retention_minutes: int = 10):
        self._retention = timedelta(minutes=retention_minutes)
        self._data: dict[int, dict[int, list[MsgRecord]]] = {}

    def add(self, guild_id: int, rec: "MsgRecord") -> None:
        by_author = self._data.setdefault(guild_id, {})
        recs = by_author.setdefault(rec.author_id, [])
        recs.append(rec)
        cutoff = rec.created_at - self._retention
        by_author[rec.author_id] = [r for r in recs if r.created_at >= cutoff]

    def recent(self, guild_id: int, author_id: int) -> list["MsgRecord"]:
        return list(self._data.get(guild_id, {}).get(author_id, []))

    def authors(self, guild_id: int) -> list[int]:
        return list(self._data.get(guild_id, {}).keys())

    def discard(self, guild_id: int, author_id: int, message_ids: set[int]) -> None:
        """Drop handled records so they cannot count toward a later detection."""
        by_author = self._data.get(guild_id, {})
        if author_id in by_author:
            by_author[author_id] = [r for r in by_author[author_id] if r.message_id not in message_ids]


@dataclass
class DetectorConfig:
    window_seconds: int  # single-channel flood window (kept tight to limit false positives)
    cross_channel_min_channels: int
    single_channel_min_messages: int
    similarity_threshold: float
    coordination_window_seconds: int
    # Cross-channel raid window. Wider than window_seconds so *paced* raids
    # (same message dripped across channels every few seconds) still trip.
    cross_channel_window_seconds: int = 30


@dataclass
class Detection:
    trigger_type: str  # 'cross_channel' | 'single_channel'
    fingerprint: str
    accounts: dict  # author_id -> list[MsgRecord]


class SpamDetector:
    def __init__(self, buffer: "MessageBuffer", config: "DetectorConfig",
                 is_exempt: "Callable[[int], bool]"):
        self.buffer = buffer
        self.cfg = config
        self.is_exempt = is_exempt
        # active burst keys (guild_id, author_id, fingerprint) already reported
        self._active: set[tuple] = set()

    def _matching_in_window(self, guild_id: int, author_id: int, rec: "MsgRecord",
                            window_seconds: int) -> list["MsgRecord"]:
        lo = rec.created_at - timedelta(seconds=window_seconds)
        out = []
        for r in self.buffer.recent(guild_id, author_id):
            if r.created_at < lo or r.created_at > rec.created_at:
                continue
            if similar(r.fingerprint, rec.fingerprint) >= self.cfg.similarity_threshold:
                out.append(r)
        return out

    def _trips(self, guild_id: int, author_id: int, rec: "MsgRecord"):
        """Return (trigger_type, matched_records) if author trips, else None."""
        # Cross-channel raids use the wider window: a paced raid posts the same
        # message to many channels seconds apart, never enough inside a tight
        # window but obviously a raid over ~30s.
        cross = self._matching_in_window(
            guild_id, author_id, rec, self.cfg.cross_channel_window_seconds)
        if len({r.channel_id for r in cross}) >= self.cfg.cross_channel_min_channels:
            return ("cross_channel", cross)
        # Single-channel floods use the tight window to keep false positives low
        # (an innocent user repeating themselves shouldn't eat an auto-timeout).
        single = self._matching_in_window(
            guild_id, author_id, rec, self.cfg.window_seconds)
        by_ch: dict[int, list] = {}
        for r in single:
            by_ch.setdefault(r.channel_id, []).append(r)
        for in_ch in by_ch.values():
            if len(in_ch) >= self.cfg.single_channel_min_messages:
                return ("single_channel", in_ch)
        return None

    def evaluate(self, guild_id: int, rec: "MsgRecord") -> "Optional[Detection]":
        if not rec.fingerprint or self.is_exempt(rec.author_id):
            return None
        key = (guild_id, rec.author_id, rec.fingerprint)
        if key in self._active:
            return None
        trip = self._trips(guild_id, rec.author_id, rec)
        if trip is None:
            return None
        trigger_type, matched = trip
        accounts: dict = {rec.author_id: matched}
        # Coordinated grouping: other non-exempt authors tripping the same fp
        lo = rec.created_at - timedelta(seconds=self.cfg.coordination_window_seconds)
        for other in self.buffer.authors(guild_id):
            if other == rec.author_id or self.is_exempt(other):
                continue
            if (guild_id, other, rec.fingerprint) in self._active:
                continue
            recs = [r for r in self.buffer.recent(guild_id, other)
                    if r.created_at >= lo
                    and similar(r.fingerprint, rec.fingerprint) >= self.cfg.similarity_threshold]
            if not recs:
                continue
            newest = max(recs, key=lambda r: r.created_at)
            otrip = self._trips(guild_id, other, newest)
            if otrip is not None:
                accounts[other] = otrip[1]
        for uid in accounts:
            self._active.add((guild_id, uid, rec.fingerprint))
        return Detection(trigger_type=trigger_type, fingerprint=rec.fingerprint, accounts=accounts)

    def clear(self, guild_id: int, author_id: int, fingerprint: str) -> None:
        self._active.discard((guild_id, author_id, fingerprint))


OTHER_MESSAGES_CAP = 10


def pick_representative(detection) -> Optional[MsgRecord]:
    """First buffered record of the first account that has any, else None.

    All burst messages share the same fingerprint, so any one is a valid
    sample to forward as evidence.
    """
    for recs in detection.accounts.values():
        if recs:
            return recs[0]
    return None


def build_trigger_summary(trigger_type: str, n_channels: int, n_messages: int,
                          cross_window_seconds: int, single_window_seconds: int) -> str:
    """Human-readable one-liner explaining why detection fired."""
    if trigger_type == "cross_channel":
        return (f"Cross-channel raid: identical content across "
                f"{n_channels} channel(s) within {cross_window_seconds}s")
    return (f"Single-channel flood: {n_messages} message(s) "
            f"within {single_window_seconds}s")


_LINK_TEXT_SAFE = str.maketrans(
    {"[": "⟦", "]": "⟧", "(": "❨", ")": "❩", "\r": " ", "\n": " "})


def _link_text(text: str) -> str:
    """Text safe inside the label of a masked link: brackets, parentheses and
    line breaks from a spammer's message cannot end the label or swap the
    link's target."""
    return text.translate(_LINK_TEXT_SAFE)


def build_proposal_payload(detection, account_meta, other_messages,
                           timeout_expires_at, sanitize,
                           trigger_summary: str = "",
                           sample_caption: str = "") -> dict:
    n = len(detection.accounts)
    title = f"🚨 Spam burst contained — {n} account{'s' if n != 1 else ''}"
    lines: list[str] = []
    if trigger_summary:
        lines.append(trigger_summary)
    for uid in detection.accounts:
        meta = account_meta.get(uid, {})
        chan_names = meta.get("channel_names") or []
        chan_display = (": " + ", ".join(f"#{sanitize(str(c))}" for c in chan_names)) if chan_names else ""
        lines.append(
            f"**{meta.get('mention', f'<@{uid}>')}** — joined {meta.get('created_display', '?')}, "
            f"{meta.get('channels_hit', 0)} channel(s){chan_display}, "
            f"{meta.get('deleted_count', 0)} message(s) deleted"
        )
        others = other_messages.get(uid, []) or []
        shown = others[:OTHER_MESSAGES_CAP]
        for o in shown:
            snip = _link_text(sanitize(str(o.get("snippet", "")))[:60])
            lines.append(f"• [#{_link_text(str(o.get('channel_name', '?')))} · {snip}]({o.get('jump_url', '')})")
        if len(others) > OTHER_MESSAGES_CAP:
            lines.append(f"• …and {len(others) - OTHER_MESSAGES_CAP} more")
    if sample_caption:
        lines.append(sample_caption)
    footer = (
        f"Timeout expires: {to_discord_timestamp(timeout_expires_at, 'F')} "
        f"({to_discord_timestamp(timeout_expires_at, 'R')}). "
        f"Ignoring this leaves the timeout in place; it expires automatically."
    )
    return {"title": title, "lines": lines, "footer": footer}


def build_backfill_payload(incident: dict, sanitize, timeout_expires_at=None) -> dict:
    """Review text for a stored incident that was never reported, because no
    alert channel was usable when it happened. Built from the saved row only:
    the live detection (member join dates, forwarded sample) is gone."""
    ids = incident.get("account_ids") or []
    n = len(ids)
    title = f"🚨 Unreviewed spam burst — {n} account{'s' if n != 1 else ''}"
    kind = ("Cross-channel raid" if incident.get("trigger_type") == "cross_channel"
            else "Single-channel flood")
    channels = incident.get("channels_hit") or []
    lines = [
        f"{kind}: {int(incident.get('deleted_message_count') or 0)} message(s) deleted "
        f"across {len(channels)} channel(s).",
        "No usable alert channel was set when this happened, so it is shown now.",
    ]
    happened = parse_stored_timestamp(incident.get("created_at")) if incident.get("created_at") else None
    if happened is not None:
        lines.append(f"Caught: {to_discord_timestamp(happened, 'F')} ({to_discord_timestamp(happened, 'R')}).")
    if channels:
        lines.append("Channels: " + ", ".join(f"<#{int(c)}>" for c in channels[:10]))
    others_by_uid = incident.get("other_messages") or {}
    for uid in ids:
        lines.append(f"**<@{int(uid)}>**")
        others = others_by_uid.get(str(uid), []) or []
        for o in others[:OTHER_MESSAGES_CAP]:
            snip = _link_text(sanitize(str(o.get("snippet", "")))[:60])
            lines.append(f"• [#{_link_text(sanitize(str(o.get('channel_name', '?'))))} · {snip}]({o.get('jump_url', '')})")
        if len(others) > OTHER_MESSAGES_CAP:
            lines.append(f"• …and {len(others) - OTHER_MESSAGES_CAP} more")
    sample = sanitize(str(incident.get("sample_content") or "")).replace("`", "'").strip()
    if sample:
        lines.append(f"Matched content (normalised): `{sample[:200]}`")
    if timeout_expires_at is not None:
        footer = (
            f"Timeout expires: {to_discord_timestamp(timeout_expires_at, 'F')} "
            f"({to_discord_timestamp(timeout_expires_at, 'R')}). "
            f"Ignoring this leaves the timeout in place; it expires automatically."
        )
    else:
        footer = "Ignoring this leaves the timeout in place; it expires automatically."
    return {"title": title, "lines": lines, "footer": footer}
