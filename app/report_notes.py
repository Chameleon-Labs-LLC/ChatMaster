"""Public channel notes posted after a report is filed (issues #90, #48).

The reporter's own confirmation stays ephemeral. Everyone in the channel
then sees a short public note that a report was filed. The title and GitHub
link are included only when the issue is on a public repo, so a private
repo's title and issue URL never reach the channel.
"""
from __future__ import annotations

import logging
from typing import Any

log = logging.getLogger(__name__)

_CATEGORY_EMOJI = {"error": "🐛", "suggestion": "💡", "other": "📝"}
_CATEGORY_PHRASE = {"error": "an error report", "suggestion": "a suggestion"}
_TITLE_LIMIT = 150

PRIVATE_LINK_NOTE = "🔒 Private repo: the issue link goes to the reporter and admins by DM."


def github_filing_note(
    *,
    wanted: bool,
    configured: bool,
    github_url: str | None,
    cap_notice: str | None,
    report_id: int | None = None,
    repo_name: str = "",
) -> str | None:
    """Say so when a report that should reach GitHub did not (#115).

    ``wanted`` is whether the category files to GitHub. Returns None when
    there is nothing to warn about: filing was not wanted, it worked, or the
    per-user cap already explained it. The text names no repo detail beyond
    what the reporter already sees. Logs the failure at error level.
    """
    if not wanted or github_url or cap_notice:
        return None
    if not configured:
        log.error("Report #%s for %s not sent to GitHub: no token configured", report_id, repo_name)
        return "⚠️ Saved in ChatMaster only: GitHub filing is not set up here, so an admin has to file it."
    log.error("Report #%s for %s: creating the GitHub issue failed", report_id, repo_name)
    return "⚠️ Saved in ChatMaster, but creating the GitHub issue failed, so an admin has to file it."


def _clean_title(title: str | None) -> str:
    """One line, trimmed, with backticks and mention syntax defused."""
    text = " ".join((title or "").split())
    if not text:
        return "Untitled report"
    if len(text) > _TITLE_LIMIT:
        text = text[: _TITLE_LIMIT - 1].rstrip() + "…"
    # Break @everyone/@here and user/role mention syntax; the note is sent
    # with no allowed mentions anyway, this keeps the text readable.
    text = text.replace("@", "@\u200b").replace("`", "'")
    for ch in ("\\", "*", "_", "~", "|", "[", "]", "<", ">"):
        text = text.replace(ch, "\\" + ch)
    return text


def format_public_report_note(
    *,
    reporter_mention: str,
    repo_name: str,
    category: str | None,
    title: str | None,
    report_id: int | None = None,
    github_url: str | None = None,
    repo_is_public: bool = False,
    name_reporter: bool = True,
) -> str:
    """Build the public note announcing a filed report.

    ``name_reporter=False`` leaves the reporter's mention out.

    The title and GitHub link appear only for an issue on a public repo.
    """
    cat = (category or "other").lower()
    emoji = _CATEGORY_EMOJI.get(cat, "📋")
    ref = f" #{report_id}" if report_id is not None else ""
    who = f"{reporter_mention} filed" if name_reporter else "Filed"
    note = (
        f"{emoji} {who} {_CATEGORY_PHRASE.get(cat, 'a report')}{ref} for "
        f"**{repo_name}**"
    )
    # Title and link only when the issue is on a public repo: they are public
    # there anyway. A private repo's title may hold details the reporter
    # meant for the maintainers, so the channel only learns a report exists.
    if github_url and repo_is_public:
        note += f": *{_clean_title(title)}*\n🔗 {github_url}"
    return note


async def repo_is_public(client: Any) -> bool:
    """Whether a GitHubIssueClient's repo is public. False on any doubt."""
    if client is None or not getattr(client, "is_configured", False):
        return False
    try:
        return bool(await client.is_public_repo())
    except Exception:
        log.warning("Could not check repo visibility; treating it as private", exc_info=True)
        return False
