"""Suspicious-poster detection (#22): pure logic, no Discord imports.

A cheap local check picks out posts that look like solicitations, or repeat
an earlier post. Only those go to the decision model (Jev), whose answers
decide whether the post is an offense. Moderators are alerted; a server may
opt in to an automatic timeout or kick after a set number of offenses.
"""
from __future__ import annotations

import re
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta

from app.anti_spam import similar
from app.decision_model import Question

RETENTION_DAYS = 7
MAX_POSTS_PER_MEMBER = 200
REPEAT_MIN_GAP_SECONDS = 3600
REPEAT_SIMILARITY = 0.9
SOLICITATION_MIN = 0.6
OTHER_MIN = 0.7
DEFAULT_OFFENSES = 3
DEFAULT_DURATION_HOURS = 24
MAX_DURATION_HOURS = 672  # Discord's timeout limit: 28 days
ACTIONS = ("none", "timeout", "kick")

_TARGETS = (
    r"devs?|developers?|programmers?|coders?|engineers?|partners?|team(?:mates?)?|"
    r"people|investors?|collaborators?|co-?founders?"
)
_SOLICITATION_RES = [
    re.compile(
        r"\b(?:looking\s+for|seeking|searching\s+for|need|needs|want|wanted)\s+"
        r"(?:an?\s+|some\s+)?(?:(?:experienced|skilled|talented|serious|reliable|long[- ]term)\s+)*"
        rf"(?:{_TARGETS})\b",
        re.IGNORECASE),
    re.compile(r"\bhiring\b", re.IGNORECASE),
    re.compile(r"\bdm\s+me\b", re.IGNORECASE),
    re.compile(r"\bpaid\s+(?:opportunity|gig|work|job|position|role)\b", re.IGNORECASE),
    re.compile(r"\bwork\s+with\s+me\b", re.IGNORECASE),
    re.compile(r"\bbusiness\s+partner", re.IGNORECASE),
    re.compile(r"\bpartner\s+in\s+the\b", re.IGNORECASE),
]


def looks_like_solicitation(text: str) -> bool:
    """Whether the text reads like recruiting or a business offer."""
    if not text:
        return False
    return any(r.search(text) for r in _SOLICITATION_RES)


@dataclass(frozen=True)
class PostRecord:
    channel_id: int
    message_id: int
    fingerprint: str
    created_at: datetime
    jump_url: str


class ActivityTracker:
    """Per server and member: recent posts, and replies in both directions.

    In memory only, so a restart starts it empty. Each member keeps at most
    MAX_POSTS_PER_MEMBER posts.
    """

    def __init__(self, retention_days: int = RETENTION_DAYS):
        self._retention = timedelta(days=retention_days)
        self._posts: dict[tuple[int, int], deque] = {}
        self._replies: dict[tuple[int, int], list[int]] = {}  # (received, written)

    def record_post(self, guild_id: int, user_id: int, channel_id: int, message_id: int,
                    fingerprint: str, created_at: datetime, jump_url: str) -> PostRecord:
        rec = PostRecord(channel_id, message_id, fingerprint, created_at, jump_url)
        q = self._posts.setdefault((guild_id, user_id), deque(maxlen=MAX_POSTS_PER_MEMBER))
        q.append(rec)
        return rec

    def record_reply(self, guild_id: int, from_user_id: int, to_user_id: int) -> None:
        if from_user_id == to_user_id:
            return
        self._replies.setdefault((guild_id, to_user_id), [0, 0])[0] += 1
        self._replies.setdefault((guild_id, from_user_id), [0, 0])[1] += 1

    def posts(self, guild_id: int, user_id: int) -> list[PostRecord]:
        return list(self._posts.get((guild_id, user_id), ()))

    def engagement(self, guild_id: int, user_id: int) -> tuple[int, int]:
        received, written = self._replies.get((guild_id, user_id), (0, 0))
        return received, written

    def prune(self, now: datetime) -> None:
        cutoff = now - self._retention
        for key in list(self._posts):
            q = self._posts[key]
            while q and q[0].created_at < cutoff:
                q.popleft()
            if not q:
                del self._posts[key]
                # Reply counts go with the member's posts, so they age out too.
                self._replies.pop(key, None)


def is_repeat(posts: list[PostRecord], rec: PostRecord, *,
              min_gap_seconds: int = REPEAT_MIN_GAP_SECONDS,
              threshold: float = REPEAT_SIMILARITY) -> bool:
    """Whether rec repeats a post made at least min_gap_seconds earlier."""
    for p in posts:
        if p.message_id == rec.message_id:
            continue
        if (rec.created_at - p.created_at).total_seconds() < min_gap_seconds:
            continue
        if similar(p.fingerprint, rec.fingerprint) >= threshold:
            return True
    return False


def similar_post(a: PostRecord, b: PostRecord, threshold: float = REPEAT_SIMILARITY) -> bool:
    """Whether two posts carry the same text, near enough."""
    return similar(a.fingerprint, b.fingerprint) >= threshold


QUESTIONS: dict[str, Question] = {
    "solicitation": Question(
        "Is the latest post recruiting people or offering a job, partnership or business deal?"),
    "scam": Question(
        "Does the offer read like a scam, for example vague work, money handling, "
        "a partner wanted in a particular country, or pressure to move to private messages?"),
    "avoids_engagement": Question(
        "From the activity summary, does the poster keep posting offers while not "
        "replying to anyone or answering questions?"),
    "bot_like": Question(
        "Does the posting pattern or wording read like an automated or copy-pasted account?"),
}


def build_state(text: str, posts: list[PostRecord], engagement: tuple[int, int]) -> str:
    """The text Jev judges. It carries no user IDs, names or links."""
    channels = {p.channel_id for p in posts}
    fps = [p.fingerprint for p in posts]
    repeats = len(fps) - len(set(fps))
    received, written = engagement
    return (
        f"Latest post:\n{text}\n\n"
        f"Activity in the last {RETENTION_DAYS} days: {len(posts)} posts in "
        f"{len(channels)} channels, {repeats} exact repeats; "
        f"received {received} replies, wrote {written} replies to others."
    )


def combine(answers: dict[str, float]) -> tuple[bool, list[str]]:
    """Flag when solicitation >= 0.6 and any other answer >= 0.7."""
    if answers.get("solicitation", 0.0) < SOLICITATION_MIN:
        return False, []
    reasons = [n for n in ("scam", "avoids_engagement", "bot_like")
               if answers.get(n, 0.0) >= OTHER_MIN]
    return bool(reasons), reasons


def auto_action(offense_count: int, action: str, threshold: int) -> str | None:
    if action == "none" or action not in ACTIONS:
        return None
    return action if offense_count >= threshold else None


@dataclass(frozen=True)
class SuspiciousSettings:
    enabled: bool = False
    action: str = "none"
    offenses: int = DEFAULT_OFFENSES
    duration_hours: int = DEFAULT_DURATION_HOURS


def _int_setting(raw, default: int, lo: int, hi: int) -> int:
    try:
        value = int(str(raw).strip())
    except (TypeError, ValueError):
        return default
    if value < lo:
        return default
    return min(value, hi)


def clamp_settings(action: str, offenses, duration_hours) -> tuple[str, int, int]:
    """The values a server may store: an unknown action becomes none."""
    action = (action or "").strip().lower()
    if action not in ACTIONS:
        action = "none"
    return (action,
            _int_setting(offenses, DEFAULT_OFFENSES, 1, 100),
            _int_setting(duration_hours, DEFAULT_DURATION_HOURS, 1, MAX_DURATION_HOURS))


async def load_settings(storage, guild_id: int) -> SuspiciousSettings:
    enabled = await storage.get_setting(guild_id, "suspicious_enabled")
    action, offenses, hours = clamp_settings(
        await storage.get_setting(guild_id, "suspicious_action") or "none",
        await storage.get_setting(guild_id, "suspicious_offenses"),
        await storage.get_setting(guild_id, "suspicious_duration_hours"),
    )
    return SuspiciousSettings(
        enabled=(enabled or "").strip().lower() in ("on", "true", "1", "yes"),
        action=action, offenses=offenses, duration_hours=hours,
    )
