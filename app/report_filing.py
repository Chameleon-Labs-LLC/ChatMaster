"""File one report's GitHub issue in the public or the private repository.

A public filing carries only the redacted body. A private filing on a public
target goes to the private repository, and only after GitHub confirms that
repository is private. Anything short of that confirmation files nothing.
Log lines in this module never contain report text.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from app.github_issues import GitHubIssueClient
from app.report_caps import create_capped_issue

if TYPE_CHECKING:  # pragma: no cover
    from app.report_visibility import ReportTarget
    from app.storage import Storage

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class FilingResult:
    url: str | None
    cap_notice: str | None
    filed_in: Literal["public", "private", "none"]
    client: GitHubIssueClient | None  # the client used, for the channel note


async def _record_visibility(
    storage: "Storage", report_id: int, visibility: str, reason: str,
) -> None:
    """Record the decision; a failure is logged, never raised, because the
    issue (if any) is already filed and must not be reported as a failure."""
    try:
        await storage.set_report_visibility(report_id, visibility, reason)
    except Exception:
        logger.exception("Could not record visibility for report %s", report_id)


async def file_report_issue(
    storage: "Storage",
    *,
    target: "ReportTarget",
    visibility: Literal["public", "private"],
    reason: str,
    guild_id: int | None,
    user_id: int,
    report_id: int,
    private_issue_kwargs: dict[str, Any],
    public_title: str,
    public_body: str,
    category: str,
    extra_labels: list[str] | None,
) -> FilingResult:
    """File the report where ``visibility`` says, and record that decision."""
    if visibility == "public" and not target.is_public:
        raise ValueError("a public filing needs a target with a private repository")

    if visibility == "public":
        client = GitHubIssueClient(repo=target.repo)
        # No reporter, server or user id reaches a public issue: the redacted
        # body is used as is. report_id is withheld so a cap hit never
        # overwrites the report's full text with the redacted body.
        url, notice = await create_capped_issue(
            storage, client,
            guild_id=guild_id, user_id=user_id, report_id=None,
            force_skip_agent=True,
            title=public_title, body=public_body, category=category,
            reporter="", reporter_display_name="", reporter_user_id=0, server="",
            extra_labels=extra_labels, redacted=True,
        )
        filed_in: Literal["public", "private", "none"] = "public" if url else "none"
        await _record_visibility(storage, report_id, visibility, reason)
        return FilingResult(url=url, cap_notice=notice, filed_in=filed_in, client=client)

    # visibility == "private"
    if target.is_public:
        client = GitHubIssueClient(repo=target.private_repo)
        try:
            repo_state = await client.repo_visibility()
        except Exception:
            logger.exception("Visibility check for private repository %s failed", target.private_repo)
            repo_state = "unknown"
        if repo_state != "private":
            logger.error(
                "Private repository %s is not verified private (GitHub says %s); "
                "filing nothing for report %s",
                target.private_repo, repo_state, report_id,
            )
            await _record_visibility(storage, report_id, "private", "private_repo_unsafe")
            return FilingResult(url=None, cap_notice=None, filed_in="none", client=None)
        investigate_repo: str | None = target.repo
    else:
        client = GitHubIssueClient(repo=target.repo)
        investigate_repo = None

    url, notice = await create_capped_issue(
        storage, client,
        guild_id=guild_id, user_id=user_id, report_id=report_id,
        investigate_repo=investigate_repo,
        **private_issue_kwargs,
    )
    await _record_visibility(storage, report_id, visibility, reason)
    return FilingResult(
        url=url, cap_notice=notice, filed_in="private" if url else "none", client=client,
    )
