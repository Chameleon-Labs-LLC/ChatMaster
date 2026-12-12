"""Daily caps on GitHub issues filed from reports, and the per-repo
investigation toggle (issue #88 parts 2 and 3).

Every bot-filed issue can start an automatic investigation run, so issue
volume is agent-run volume. Each path that files an issue from a report
(``/report project``, the ``create_report`` LLM tool and its quick-report
fallback, and interview submit) goes through ``create_capped_issue``:

* a per-user cap and a per-guild cap over a rolling 24 hours, both
  admin-configurable per guild (``/report_admin caps``);
* when a cap is full, no issue is filed and the caller tells the user that
  the report was saved locally for review;
* if the repo's ``investigate`` flag is off, the issue carries
  ``[skip-agent]`` so the investigation pipeline leaves it alone.

The report row itself is always written before this runs, so a capped report
is never lost.
"""

from __future__ import annotations

import asyncio
import copy
import logging
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # pragma: no cover
    from app.github_issues import GitHubIssueClient
    from app.storage import Storage

log = logging.getLogger(__name__)

DEFAULT_USER_DAILY_CAP = 5
DEFAULT_GUILD_DAILY_CAP = 25
SETTING_USER_CAP = "report_issue_cap_user"
SETTING_GUILD_CAP = "report_issue_cap_guild"
CAPPED_DETAILS_PREFIX = (
    "No GitHub issue was filed (daily cap reached). The issue would have read:\n\n"
)


def _parse_cap(raw: str | None, default: int) -> int:
    if raw is None:
        return default
    try:
        return max(0, int(raw))
    except (TypeError, ValueError):
        return default


async def get_report_caps(storage: "Storage", guild_id: int | None) -> tuple[int, int]:
    """Return ``(user_cap, guild_cap)`` for a guild. 0 means unlimited.

    DMs (no guild) get the default per-user cap and no shared cap: a
    server-wide pool across every DM user would let a few users block
    everyone else, and no admin could tune it.
    """
    if not guild_id:
        return DEFAULT_USER_DAILY_CAP, 0
    user_raw = await storage.get_setting(guild_id, SETTING_USER_CAP)
    guild_raw = await storage.get_setting(guild_id, SETTING_GUILD_CAP)
    return (
        _parse_cap(user_raw, DEFAULT_USER_DAILY_CAP),
        _parse_cap(guild_raw, DEFAULT_GUILD_DAILY_CAP),
    )


async def set_report_caps(
    storage: "Storage",
    guild_id: int,
    *,
    user_cap: int | None = None,
    guild_cap: int | None = None,
) -> None:
    """Store new caps for a guild. Negative values are clamped to 0 (unlimited)."""
    if user_cap is not None:
        await storage.set_setting(guild_id, SETTING_USER_CAP, str(max(0, int(user_cap))))
    if guild_cap is not None:
        await storage.set_setting(guild_id, SETTING_GUILD_CAP, str(max(0, int(guild_cap))))


def format_cap(cap: int) -> str:
    return "unlimited" if cap <= 0 else str(cap)


def cap_hit_notice(which: str, user_cap: int, guild_cap: int, *, in_guild: bool = True) -> str:
    """The message a user sees when a cap stops their GitHub issue.

    In a server, the report paths DM admins subscribed to report alerts
    (``_notify_admins_mods_report``), which is how capped reports reach them.
    Delivery is best-effort, so the wording does not promise it.
    """
    if which == "user":
        reason = f"you've reached today's limit of {user_cap} GitHub issues"
    else:
        reason = f"this server has reached today's limit of {guild_cap} GitHub issues"
    where = (
        "Your report is saved, and the bot will try to DM it to admins who follow report alerts."
        if in_guild else "Your report is saved."
    )
    return f"⏸️ No GitHub issue was filed because {reason}. {where}"


async def create_capped_issue(
    storage: "Storage",
    client: "GitHubIssueClient",
    *,
    guild_id: int | None,
    user_id: int,
    report_id: int | None = None,
    investigate_repo: str | None = None,
    force_skip_agent: bool = False,
    outcome: dict | None = None,
    **issue_kwargs: Any,
) -> tuple[str | None, str | None]:
    """File a GitHub issue if the caps allow it.

    Returns ``(issue_url, notice)``. ``notice`` is set only when a cap stopped
    the issue; the caller shows it to the user. ``issue_url`` is None when a
    cap stopped it or the GitHub call failed.

    When a cap stops the issue and ``report_id`` is given, the full issue body
    (structured fields, S3 attachment paths) replaces the report's details,
    so the saved report carries everything the issue would have.

    The skip-agent marker is added when ``investigate`` is off for the
    client's repo (the one receiving the issue) or, when given, for
    ``investigate_repo`` too; the cap slot is always recorded against
    ``client.repo``. ``force_skip_agent`` adds the marker
    whatever that lookup says. ``outcome``, when given, receives the GitHub
    call's outcome under "outcome" (see ``GitHubIssueClient.last_create_outcome``)
    and the URL under "url", as soon as GitHub has answered; an
    ``asyncio.Event`` under "answered" is then set. When a cap stops the
    issue, "capped" is set and so is "answered" (nothing will be posted).

    A cancellation while the slot is being reserved never leaks it: the
    reservation finishes and its slot is released.
    """
    user_cap, guild_cap = await get_report_caps(storage, guild_id)
    reserving = asyncio.ensure_future(storage.reserve_report_issue_slot(
        guild_id=guild_id,
        user_id=user_id,
        repo=client.repo,
        user_cap=user_cap,
        guild_cap=guild_cap,
    ))
    try:
        slot_id, full = await asyncio.shield(reserving)
    except asyncio.CancelledError:
        reserving.add_done_callback(lambda done: _release_abandoned_slot(storage, done))
        raise
    if slot_id is None:
        log.info(
            "Report issue cap hit (%s) for user %s in guild %s, repo %s",
            full, user_id, guild_id, client.repo,
        )
        if outcome is not None:
            # Nothing will be posted: the caller may stop holding its lock and
            # must let the save below finish (its failure is the caller's).
            outcome["capped"] = True
            answered = outcome.get("answered")
            if answered is not None:
                answered.set()
        if report_id is not None:
            # Let a failure propagate: the caller must not report success (or
            # mark an interview draft submitted) if the full text was not saved.
            body = issue_kwargs.get("body") or ""
            saved = await storage.update_report_details(report_id, CAPPED_DETAILS_PREFIX + body)
            if not saved:
                raise RuntimeError(f"Report {report_id} not found; capped issue text not saved")
        return None, cap_hit_notice(
            full or "user", user_cap, guild_cap, in_guild=bool(guild_id),
        )

    # Work on a per-call copy: create_issue records its outcome on the
    # instance, and a shared client must not let one report's result
    # overwrite another's while both are in flight.
    client = copy.copy(client)
    url: str | None = None
    sent = False
    try:
        # The receiving repository's opt-out always counts (as before);
        # ``investigate_repo``'s counts too.
        investigable = await storage.is_report_repo_investigable(guild_id, client.repo)
        if investigable and investigate_repo and investigate_repo.lower() != client.repo.lower():
            investigable = await storage.is_report_repo_investigable(guild_id, investigate_repo)
        sent = True
        if outcome is not None:
            outcome["sending"] = True  # from here GitHub may create the issue
        url = await client.create_issue(
            skip_agent=force_skip_agent or not investigable, **issue_kwargs,
        )
        if outcome is not None:
            # Set with no await after GitHub's answer: from here on the
            # caller lets the bookkeeping below finish rather than cancel it.
            outcome["outcome"] = client.last_create_outcome
            outcome["url"] = url
            answered = outcome.get("answered")
            if answered is not None:
                answered.set()
    finally:
        if outcome is not None and sent and "outcome" not in outcome:
            # create_issue raised: what it knew of GitHub's answer.
            outcome["outcome"] = client.last_create_outcome
        if url:
            try:
                await storage.complete_report_issue_slot(slot_id, url)
            except Exception:
                # Keep returning the URL so the report row still gets its link.
                log.exception("Failed to record issue %s on cap slot %s", url, slot_id)
        elif _definitely_not_filed(client, sent):
            # The issue was never filed, so it should not use up the quota.
            await storage.release_report_issue_slot(slot_id)
        else:
            # GitHub may have created the issue (lost or unreadable response),
            # so the slot stays claimed rather than undercount the cap.
            log.warning(
                "Uncertain GitHub issue result for %s; keeping cap slot %s", client.repo, slot_id,
            )
    return url, None


def _release_abandoned_slot(storage: "Storage", done: "asyncio.Future") -> None:
    """Release a slot whose reservation finished after its filing was
    cancelled: no issue was sent for it."""
    if done.cancelled() or done.exception() is not None:
        return
    slot_id, _full = done.result()
    if slot_id is None:
        return

    async def release() -> None:
        try:
            await storage.release_report_issue_slot(slot_id)
        except Exception:
            log.exception("Could not release abandoned cap slot %s", slot_id)

    asyncio.ensure_future(release())


def _definitely_not_filed(client: "GitHubIssueClient", sent: bool) -> bool:
    """True only when we know no issue exists: never sent, or GitHub said 4xx."""
    if not sent:
        return True
    return getattr(client, "last_create_outcome", "uncertain") in ("not_sent", "rejected")
