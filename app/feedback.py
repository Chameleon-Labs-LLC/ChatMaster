"""/feedback → ChameleonLabs VOC pipeline: classification and delivery.

Design doc: Plans/Feedback_VOC_Integration.md
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import aiohttp

log = logging.getLogger("chatmaster.feedback")

FEEDBACK_PRODUCTS = ["chatmaster", "quickstock", "realtyshield", "healthcheck", "chameleonlabs", "general"]
FEEDBACK_TYPES = ["feature", "improvement", "bug", "praise", "complaint", "other"]
_SENTIMENTS = ["positive", "neutral", "negative"]

BACKOFF_SECONDS = [60, 300, 1800, 7200]   # 1m, 5m, 30m, 2h …
MAX_BACKOFF = 21600                        # … capped at 6h
MAX_ATTEMPTS = 50

CLASSIFY_SYSTEM_PROMPT = """You classify user feedback for the ChameleonLabs product family.
Products: chatmaster (this Discord bot), quickstock (inventory app), realtyshield (real estate app),
healthcheck (health app), chameleonlabs (the website), general (anything else or multiple products).
Respond with ONLY a JSON object — no markdown fences, no commentary:
{"product": "<one of the products>",
 "type": "feature|improvement|bug|praise|complaint|other",
 "sentiment": "positive|neutral|negative",
 "title": "<concise summary title, 5-200 characters>",
 "looks_like_repo_bug": true|false,
 "matched_project": "<a name copied verbatim from the registered-projects list, or null>"}
Set looks_like_repo_bug=true ONLY when the text describes a software defect AND it clearly
concerns one of the registered projects listed in the user message."""


@dataclass
class FeedbackClassification:
    product: str = "general"
    feedback_type: str = "other"
    sentiment: str = "neutral"
    title: str = ""
    looks_like_repo_bug: bool = False
    matched_project: str | None = None


def _default_title(text: str) -> str:
    first = text.strip().splitlines()[0][:80].strip() if text.strip() else ""
    return first if len(first) >= 5 else "User feedback"


def _clamp_title(title: str, text: str) -> str:
    title = (title or "").strip()[:200]
    return title if len(title) >= 5 else _default_title(text)


def _strip_fence(raw: str) -> str:
    raw = raw.strip()
    if raw.startswith("```"):
        raw = raw[3:]
        if raw.rstrip().endswith("```"):
            raw = raw.rstrip()[:-3]
        # Drop an optional language tag ("json"), fenced with or without newlines
        raw = raw.lstrip()
        if raw[:4].lower() == "json":
            raw = raw[4:]
    return raw.strip()


async def classify_feedback(llm_client, model: str, text: str, project_names: list[str]) -> FeedbackClassification:
    """Classify free-form feedback. NEVER raises — falls back to safe defaults."""
    fallback = FeedbackClassification(title=_default_title(text))
    try:
        raw = await llm_client.chat_simple(
            system_prompt=CLASSIFY_SYSTEM_PROMPT,
            user_message=(
                f"Registered projects: {', '.join(project_names) if project_names else '(none)'}\n\n"
                f"Feedback text:\n{text}"
            ),
            model=model,
            max_tokens=300,
        )
    except Exception:
        log.warning("feedback classification LLM call failed; using defaults", exc_info=True)
        return fallback

    try:
        data = json.loads(_strip_fence(raw))
        if not isinstance(data, dict):
            return fallback
    except (ValueError, TypeError):
        log.warning("feedback classification returned unparseable JSON; using defaults")
        return fallback

    product = data.get("product")
    ftype = data.get("type")
    sentiment = data.get("sentiment")
    matched = data.get("matched_project")
    matched = matched if isinstance(matched, str) and matched in project_names else None
    return FeedbackClassification(
        product=product if product in FEEDBACK_PRODUCTS else "general",
        feedback_type=ftype if ftype in FEEDBACK_TYPES else "other",
        sentiment=sentiment if sentiment in _SENTIMENTS else "neutral",
        title=_clamp_title(str(data.get("title") or ""), text),
        looks_like_repo_bug=bool(data.get("looks_like_repo_bug")) and matched is not None,
        matched_project=matched,
    )


def next_backoff(attempts: int) -> int:
    """Seconds to wait before the next attempt, given attempts made so far."""
    if attempts < len(BACKOFF_SECONDS):
        return BACKOFF_SECONDS[attempts]
    return MAX_BACKOFF


def _ingest_payload(row: dict) -> dict:
    payload = {
        "product": row["product"],
        "suggestionType": row["feedback_type"],
        "title": row["title"],
        "description": row["body"],
        "name": row["display_name"],
        "sentiment": row["sentiment"],
        "discordUserId": row["user_id"],
        "discordGuildId": row["guild_id"],
    }
    # CL's Zod schema accepts absent optionals but rejects nulls — omit, don't null.
    return {k: v for k, v in payload.items() if v is not None}


async def _schedule_retry_or_fail(storage, row: dict) -> None:
    """Bump a row to its next attempt, or mark failed at the attempt cap."""
    attempts_after = row["attempts"] + 1
    if attempts_after >= MAX_ATTEMPTS:
        log.error("feedback %s exceeded %s delivery attempts — marking failed",
                  row["id"], MAX_ATTEMPTS)
        await storage.mark_feedback_failed(row["id"])
    else:
        # Same 'Z'-suffixed format as now_iso(), so next_attempt_at stays
        # lexicographically comparable in get_due_feedback.
        next_at = (datetime.now(timezone.utc)
                   + timedelta(seconds=next_backoff(row["attempts"]))
                   ).isoformat().replace("+00:00", "Z")
        await storage.mark_feedback_retry(row["id"], next_at)


async def deliver_due_feedback(storage, ingest_url: str, secret: str,
                               session_factory=aiohttp.ClientSession) -> int:
    """Deliver due outbox rows to the CL ingest API. Returns delivered count."""
    delivered = 0
    rows = await storage.get_due_feedback(limit=10)
    if not rows:
        return 0
    try:
        async with session_factory() as session:
            for row in rows:
                outcome = "retry"
                try:
                    async with session.post(
                        ingest_url,
                        json=_ingest_payload(row),
                        headers={"X-Ingest-Secret": secret},
                        timeout=aiohttp.ClientTimeout(total=30),
                    ) as resp:
                        if resp.status == 200:
                            data = await resp.json()
                            await storage.mark_feedback_delivered(row["id"], str(data.get("id", "")))
                            delivered += 1
                            outcome = "delivered"
                        elif 400 <= resp.status < 500 and resp.status != 429:
                            log.error("feedback %s rejected by ingest API (HTTP %s) — marking failed",
                                      row["id"], resp.status)
                            await storage.mark_feedback_failed(row["id"])
                            outcome = "failed"
                        else:
                            log.warning("feedback %s delivery got HTTP %s — will retry",
                                        row["id"], resp.status)
                except Exception:
                    log.warning("feedback %s delivery error — will retry", row["id"], exc_info=True)

                if outcome == "retry":
                    await _schedule_retry_or_fail(storage, row)
    except Exception:
        # Session itself failed to open — retry the whole batch.
        log.warning("feedback delivery session error — will retry batch", exc_info=True)
        for row in rows:
            await _schedule_retry_or_fail(storage, row)
    return delivered
