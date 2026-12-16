"""File one report's GitHub issue in the public or the private repository.

A public filing carries only the redacted body. A target's private repository,
once set, is binding: every private (full-identity) filing for that target goes
there, whatever the target's public flag says, and only after GitHub confirms
that repository is private. Anything short of that confirmation files nothing.
Only the legacy target (no private repository, not marked public, not
blocked) files the full report into its main repository, as before. A blocked
target (an unusable private repository, or a repository another server
protects) files nothing.
Log lines in this module never contain report text.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from app.github_issues import GitHubIssueClient
from app.report_caps import CAPPED_DETAILS_PREFIX, create_capped_issue
from app.report_visibility import public_category_key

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
    # GitHub did not answer in time: the issue may or may not exist, and
    # ``filing_timeout`` was recorded.
    timed_out: bool = False
    # A public post was attempted and GitHub did not confirm it was not
    # created (it was, or the answer was lost or late): notes shown next to
    # it must not name the reporter.
    may_be_public: bool = False
    # GitHub confirmed the issue (201) but its link could not be read: the
    # issue exists and ``url`` is None.
    created_without_link: bool = False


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
    progress: dict | None = None,
) -> FilingResult:
    """File the report where ``visibility`` says, and record that decision.

    ``progress``, when given, is filled in once GitHub has answered the
    issue POST (see ``create_capped_issue``'s ``outcome``), so a caller with
    a time limit can tell a filing still waiting on GitHub from one only
    finishing its bookkeeping.

    ``public``: the redacted body goes to ``target.repo`` (only for a target
    with a private repository and marked public). ``private``: the full body
    goes to ``target.private_repo`` when one is set, after GitHub confirms it
    is private (else nothing is filed, ``private_repo_unsafe``); to
    ``target.repo`` only when the target has no private repository and is not
    marked public. A target marked public with no private repository files
    nothing (``public_without_private_repo``). A blocked target files
    nothing (its ``blocked`` reason), checked before anything else. A public
    filing whose repository has no GitHub token files nothing
    (``repo_token_missing``).
    """
    if target.blocked:
        logger.error(
            "Report target %s cannot be filed to (%s); filing nothing for report %s",
            target.repo, target.blocked, report_id,
        )
        await _record_visibility(storage, report_id, "private", target.blocked)
        return FilingResult(url=None, cap_notice=None, filed_in="none", client=None)

    if target.public and not target.private_repo:
        # An admin declared the repository public but gave no private one to
        # hold the full text: the full-identity report has nowhere safe to go.
        logger.error(
            "Repository %s is marked public but has no private repository; "
            "filing nothing for report %s",
            target.repo, report_id,
        )
        await _record_visibility(storage, report_id, "private", "public_without_private_repo")
        return FilingResult(url=None, cap_notice=None, filed_in="none", client=None)

    if visibility == "public" and not target.is_public:
        raise ValueError("a public filing needs a target with a private repository")

    if visibility == "public":
        client = GitHubIssueClient(repo=target.repo)
        if not client.is_configured:
            logger.error(
                "No GitHub token is configured for repository %s; filing nothing for report %s",
                target.repo, report_id,
            )
            await _record_visibility(storage, report_id, "private", "repo_token_missing")
            return FilingResult(url=None, cap_notice=None, filed_in="none", client=None)
        url: str | None = None
        notice: str | None = None
        outcome: dict = progress if progress is not None else {}
        try:
            # No reporter, server or user id reaches a public issue: the
            # redacted body is used as is. report_id is withheld so the
            # redacted body is never stored as the report's details.
            url, notice = await create_capped_issue(
                storage, client,
                guild_id=guild_id, user_id=user_id, report_id=None,
                force_skip_agent=True, outcome=outcome,
                title=public_title, body=public_body, category=public_category_key(category),
                reporter="", reporter_display_name="", reporter_user_id=0, server="",
                extra_labels=extra_labels, redacted=True,
            )
            if notice is not None:
                # Same guarantee as a private cap hit: keep the full text
                # (with attachment paths) on the report, and fail if unsaved.
                full_body = private_issue_kwargs.get("body") or ""
                saved = await storage.update_report_details(
                    report_id, CAPPED_DETAILS_PREFIX + full_body,
                )
                if not saved:
                    raise RuntimeError(
                        f"Report {report_id} not found; capped issue text not saved"
                    )
        finally:
            await _record_visibility(storage, report_id, visibility, _recorded_reason(url, outcome, reason))
        return FilingResult(
            url=url, cap_notice=notice, filed_in="public" if url else "none", client=client,
            timed_out=_timed_out(url, outcome),
            may_be_public=bool(url) or outcome.get("outcome") in _UNCERTAIN_OUTCOMES,
            created_without_link=_created_without_link(url, outcome),
        )

    # visibility == "private": a configured private repository is binding,
    # whatever the public flag says. Route by private_repo, never by is_public.
    if target.private_repo:
        client = GitHubIssueClient(repo=target.private_repo)
        if not client.is_configured:
            logger.error(
                "No GitHub token is configured for private repository %s; "
                "filing nothing for report %s",
                target.private_repo, report_id,
            )
            await _record_visibility(storage, report_id, "private", "private_repo_unsafe")
            return FilingResult(url=None, cap_notice=None, filed_in="none", client=None)
        try:
            repo_state = await client.repo_visibility()
        except Exception:
            logger.exception("Visibility check for private repository %s failed", target.private_repo)
            repo_state = "unknown"
        if repo_state != "private":
            # "internal" too: every member of the enterprise can read it.
            logger.error(
                "Private repository %s is not verified private (GitHub says %s); "
                "filing nothing for report %s",
                target.private_repo, repo_state, report_id,
            )
            await _record_visibility(storage, report_id, "private", "private_repo_unsafe")
            return FilingResult(url=None, cap_notice=None, filed_in="none", client=None)
        investigate_repo: str | None = target.repo
    else:
        # The legacy target (no private repository, not public, not
        # blocked; all checked above): as before.
        client = GitHubIssueClient(repo=target.repo)
        investigate_repo = None

    url = None
    notice = None
    outcome = progress if progress is not None else {}
    try:
        url, notice = await create_capped_issue(
            storage, client,
            guild_id=guild_id, user_id=user_id, report_id=report_id,
            investigate_repo=investigate_repo, outcome=outcome,
            **private_issue_kwargs,
        )
    finally:
        await _record_visibility(storage, report_id, visibility, _recorded_reason(url, outcome, reason))
    return FilingResult(
        url=url, cap_notice=notice, filed_in="private" if url else "none", client=client,
        timed_out=_timed_out(url, outcome),
        created_without_link=_created_without_link(url, outcome),
    )


# create_issue outcomes after which the issue exists or may exist.
_UNCERTAIN_OUTCOMES = ("created", "created_no_link", "uncertain", "timeout")


def _created_without_link(url: str | None, outcome: dict) -> bool:
    # ``not url``: a 201 whose body holds an empty link has no link either.
    return not url and outcome.get("outcome") == "created_no_link"


def _timed_out(url: str | None, outcome: dict) -> bool:
    return url is None and outcome.get("outcome") == "timeout"


def _recorded_reason(url: str | None, outcome: dict, reason: str) -> str:
    """The decided reason, or ``filing_timeout`` when GitHub did not answer
    in time (the issue may or may not exist)."""
    return "filing_timeout" if _timed_out(url, outcome) else reason
